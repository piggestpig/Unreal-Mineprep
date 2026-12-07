"""Shared pure-Python recipe primitives for LowPolyModel and SkeletalModel."""

from __future__ import annotations

from dataclasses import dataclass

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

_DEFAULTS = np.array([1, 1, 1, 1, 0, .5, .65, 0], dtype=np.float32) if np is not None else None


def _ue():
    if unreal is None:
        raise RuntimeError('LowPolyModel placement requires Unreal Editor')
    return unreal


def _numbers(value, label):
    result = np.asarray(value, dtype=np.float64)
    if not np.isfinite(result).all():
        raise ValueError(f'{label} must contain finite numbers')
    return result


def _xyz(value, label, *, positive=False):
    result = np.broadcast_to(_numbers(value, label), (3,)).copy()
    if positive and np.any(result <= 0):
        raise ValueError(f'{label} must be positive')
    return result


def _array(value, shape, label, *, positive=False):
    result = np.broadcast_to(_numbers(value, label), shape).copy()
    if positive and np.any(result <= 0):
        raise ValueError(f'{label} must be positive')
    return result


def _appearance(count, color, metallic, specular, roughness, emissive, custom=None, instance_data=None):
    if instance_data is not None:
        if any(v is not None for v in (color, metallic, specular, roughness, emissive, custom)):
            raise ValueError('instance_data is exclusive with color/surface/custom overrides')
        raw = _numbers(instance_data, 'instance_data')
        if raw.ndim == 0:
            raw = raw.reshape(1, 1)
        elif raw.ndim == 1:
            if len(raw) == count and count > 12:
                raw = raw.reshape(count, 1)
            else:
                raw = raw.reshape(1, -1)
        elif raw.ndim != 2:
            raise ValueError('instance_data requires [K] or [N,K] with 1..12 channels')
        width = raw.shape[-1]
        if not 1 <= width <= 12:
            raise ValueError('instance_data supports 1..12 channels')
        values = np.broadcast_to(raw, (count, width)).astype(np.float32, copy=True)
        if not np.isfinite(values).all():
            raise ValueError('instance_data exceeds float32 range')
        return values

    values = np.broadcast_to(_DEFAULTS, (count, 8)).copy()
    if color is not None:
        if isinstance(color, str):
            text = color.removeprefix('#')
            if len(text) not in (6, 8):
                raise ValueError('color requires #RRGGBB or #RRGGBBAA')
            color = [int(text[i:i+2], 16) / 255 for i in range(0, len(text), 2)]
        rgb = _numbers(color, 'color')
        if rgb.ndim == 0 or rgb.shape[-1] not in (3, 4) or np.any((rgb < 0) | (rgb > 1)):
            raise ValueError('color requires sRGB(A) values in 0..1')
        width = rgb.shape[-1]
        values[:, :width] = np.broadcast_to(rgb, (count, width))
        srgb = values[:, :3]
        values[:, :3] = np.where(srgb <= .04045, srgb / 12.92, ((srgb + .055) / 1.055) ** 2.4)
    for index, label, value in ((4, 'metallic', metallic), (5, 'specular', specular),
                                (6, 'roughness', roughness), (7, 'emissive', emissive)):
        if value is not None:
            data = _array(value, (count,), label)
            if np.any(data < 0) or (index != 7 and np.any(data > 1)):
                raise ValueError(f'{label} is outside its supported range')
            values[:, index] = data
    if custom is not None:
        extra = _numbers(custom, 'custom')
        if extra.ndim == 0:
            extra = extra.reshape(1, 1)
        elif extra.ndim == 1:
            if len(extra) == count and count > 4:
                extra = extra.reshape(count, 1)
            else:
                extra = extra.reshape(1, -1)
        elif extra.ndim != 2:
            raise ValueError('custom requires scalar, [1..4], or [N,1..4]')
        ewidth = extra.shape[-1]
        if not 1 <= ewidth <= 4:
            raise ValueError('custom supports 1..4 channels (D2.xyzw)')
        padded = np.zeros((count, 12), dtype=np.float32)
        padded[:, :8] = values
        padded[:, 8:8 + ewidth] = np.broadcast_to(extra, (count, ewidth))
        values = padded
    if not np.isfinite(values).all():
        raise ValueError('appearance exceeds float32 range')
    return values


def _model_rotation(angles):
    pitch, yaw, roll = np.radians(angles)
    cp, cy, cr = np.cos((pitch, yaw, roll))
    sp, sy, sr = np.sin((pitch, yaw, roll))
    return np.array(((cy*cp, cy*sp*sr-sy*cr, -cy*sp*cr-sy*sr),
                     (sy*cp, sy*sp*sr+cy*cr, -sy*sp*cr+cy*sr),
                     (sp, -cp*sr, cp*cr)))


def _model_angles(matrix):
    horizontal = np.hypot(matrix[0, 0], matrix[1, 0])
    pitch = np.arctan2(matrix[2, 0], horizontal)
    if horizontal > 1e-10:
        yaw = np.arctan2(matrix[1, 0], matrix[0, 0])
        roll = np.arctan2(-matrix[2, 1], matrix[2, 2])
    else:
        yaw, roll = np.arctan2(-matrix[0, 1], matrix[1, 1]), 0.
    return tuple(map(float, np.degrees((pitch, yaw, roll))))


def _box_geometry(position, size, bounds):
    if bounds is not None:
        if position is not None or size is not None:
            raise ValueError('bounds is exclusive with position/size')
        low, high = _array(bounds, (2, 3), 'bounds')
        position, size = (low+high)/2, high-low
    else:
        position = (0, 0, 0) if position is None else position
        size = 1 if size is None else size
    return position, _xyz(size, 'size', positive=True)


@dataclass(frozen=True)
class _Source:
    kind: str
    value: object


@dataclass
class _Part:
    source: _Source
    positions: np.ndarray
    angles: np.ndarray                 # pitch, yaw, roll; degrees
    scales: np.ndarray
    values: np.ndarray                 # linear RGBA, metallic, specular, roughness, emissive (+ optional D2)
    material: object
    colored: bool


class _Group:
    def __init__(self, name='Model', pivot=(0, 0, 0), *, pitch=0, yaw=0, roll=0, scale=1):
        if np is None:
            raise ModuleNotFoundError('LowPolyModel requires NumPy')
        self.name = str(name)
        if not self.name or '/' in self.name:
            raise ValueError('group names must be nonempty and cannot contain /')
        self.pivot = tuple(_xyz(pivot, 'pivot'))
        self.pitch, self.yaw, self.roll = map(float, _numbers((pitch, yaw, roll), 'rotation'))
        self.scale = tuple(_xyz(scale, 'scale', positive=True))
        self.groups = {}
        self._parts = []

    def group(self, name, pivot=(0, 0, 0), *, pitch=0, yaw=0, roll=0, scale=1):
        """Create a named child; its pivot is in this group's local coordinates."""
        name = str(name)
        if name in self.groups:
            raise ValueError(f'duplicate group: {name}')
        child = _Group(name, pivot, pitch=pitch, yaw=yaw, roll=roll, scale=scale)
        self.groups[child.name] = child
        return child

    def clear(self):
        """Clear this group's recipe, without touching any placed output."""
        self._parts.clear()
        self.groups.clear()
        return self

    def add(self, source, position=(0, 0, 0), *, scale=1, pitch=0, yaw=0, roll=0,
            color=None, material=None, metallic=None, specular=None, roughness=None, emissive=None,
            custom=None, instance_data=None, pivot=None):
        """Add an asset or MC model at its original pivot. Scale is dimensionless."""
        return self.add_many(source, [_xyz(position, 'position')], scale=scale,
                             pitch=pitch, yaw=yaw, roll=roll, color=color, material=material,
                             metallic=metallic, specular=specular, roughness=roughness, emissive=emissive,
                             custom=custom, instance_data=instance_data, pivot=pivot)

    def add_many(self, source, positions, *, scale=1, pitch=0, yaw=0, roll=0,
                 color=None, material=None, metallic=None, specular=None, roughness=None, emissive=None,
                 custom=None, instance_data=None, pivot=None):
        """Append numeric arrays; positions [N,3], scale scalar/XYZ/[N,3], angles scalar/[N]."""
        points = _numbers(positions, 'positions')
        if points.ndim != 2 or points.shape[1] != 3:
            raise ValueError('positions requires [N,3], including for empty input')
        count = len(points)
        scales = _array(scale, (count, 3), 'scale', positive=True)
        angles = np.column_stack([_array(v, (count,), k) for k, v in
                                  (('pitch', pitch), ('yaw', yaw), ('roll', roll))])
        if pivot is not None:
            origin = _array(pivot, (count, 3), 'pivot')
            # UE Rotator quaternion, vectorized; scaling stays about each mesh's origin.
            sp, sy, sr = np.sin(np.radians(angles / 2)).T
            cp, cy, cr = np.cos(np.radians(angles / 2)).T
            q = np.column_stack((cr*sp*sy-sr*cp*cy, -cr*sp*cy-sr*cp*sy,
                                 cr*cp*sy-sr*sp*cy))
            w = cr*cp*cy+sr*sp*sy
            delta = points-origin
            cross = 2*np.cross(q, delta)
            points = origin+delta+w[:, None]*cross+np.cross(q, cross)
        colored = any(v is not None for v in (color, metallic, specular, roughness, emissive, custom, instance_data))
        if material is not None and colored:
            raise ValueError('material and color/surface overrides are mutually exclusive')
        values = _appearance(count, color, metallic, specular, roughness, emissive,
                             custom=custom, instance_data=instance_data)
        source = source if isinstance(source, _Source) else _Source('asset', source)
        if count:
            self._parts.append(_Part(source, points.copy(), angles, scales, values, material, colored))
        return self

    def box(self, position=None, size=None, *, bounds=None, **options):
        """Centered solid box; size is a length or XYZ lengths in model units."""
        position, size = _box_geometry(position, size, bounds)
        if options.get('material') is None and options.get('instance_data') is None:
            options.setdefault('color', '#ffffff')
        return self.add(_Source('box', 0), position, scale=size, **options)

    def cylinder(self, position=(0, 0, 0), radius=.5, height=1, segments=8, **options):
        return self._round('cylinder', position, radius, height, segments, options)

    def cone(self, position=(0, 0, 0), radius=.5, height=1, segments=8, **options):
        return self._round('cone', position, radius, height, segments, options)

    def frustum(self, position=(0, 0, 0), radius=.5, top_radius=.25, height=1, segments=8, **options):
        """Centered capped frustum; radius is the bottom radius, top may be zero."""
        top = float(_numbers(top_radius, 'top_radius'))
        if top < 0:
            raise ValueError('top_radius must be nonnegative')
        return self._round('frustum', position, radius, height, segments, options, top)

    def _round(self, kind, position, radius, height, segments, options, top=None):
        if type(segments) is not int or not 3 <= segments <= 256:
            raise ValueError('segments must be an integer in 3..256')
        size = _xyz((2 * radius, 2 * radius, height), 'dimensions', positive=True)
        if options.get('material') is None and options.get('instance_data') is None:
            options.setdefault('color', '#ffffff')
        value = segments if top is None else (segments, float(top / radius).hex())
        return self.add(_Source(kind, value), position, scale=size, **options)

    def _walk(self, path=''):
        yield path, self
        for name, child in self.groups.items():
            yield from child._walk(f'{path}/{name}' if path else name)
