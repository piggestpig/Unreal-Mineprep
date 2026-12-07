"""SkeletalModel rigid-box recipe, per-face PNG UV layout, GLB export, and UE bake."""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

from ._recipe import (
    _DEFAULTS,
    _Group,
    _box_geometry,
    _model_angles,
    _model_rotation,
    _numbers,
    _ue,
)
from .glb import (
    RigidMesh,
    _inverse_rigid,
    cache_model_source,
    encode_rigid_glb,
    model_destination,
)

_FACES = ('-X', '+X', '-Y', '+Y', '-Z', '+Z')
_MIRROR_Y = (1, -1, 1)


@dataclass(frozen=True)
class _BoxUV:
    faces: dict
    flip_u: bool = False

    def mirror(self):
        opposite = {'-Y': '+Y', '+Y': '-Y'}
        faces = {face: self.faces[opposite.get(face, face)] for face in _FACES}
        return _BoxUV(faces, not self.flip_u)


def _check_bone_name(name, used):
    if (not re.fullmatch(r'[A-Za-z0-9_]{1,80}', name)
            or name.casefold() == 'none' or name.casefold() in used):
        raise ValueError(f'Invalid or duplicate bone name: {name}')


def _mirrored_bone_name(name):
    for side, other in (('left', 'right'), ('right', 'left')):
        if name.startswith(side+'_'):
            return other+name[len(side):]
        if name.endswith('_'+side):
            return name[:-len(side)]+other
    return name+'_mirror'


def _face_axes(index):
    axis, sign = index//2, 2*(index%2)-1
    normal = np.eye(3, dtype=int)[axis]*sign
    up = np.eye(3, dtype=int)[0 if axis == 2 else 2]
    return normal, up, np.cross(up, normal)


def _box_uv(uv, size, pixels_per_unit):
    anchor = _numbers(uv, 'Box UV origin')
    if anchor.shape != (2,) or np.any(anchor < 0) or np.any(anchor != np.floor(anchor)):
        raise ValueError('Box UV origin must contain two nonnegative integer pixel offsets')
    density = _numbers(pixels_per_unit, 'pixels_per_unit')
    if density.ndim != 0 or density <= 0:
        raise ValueError('pixels_per_unit must be a positive number')
    u, v = map(int, anchor)
    depth, width, height = (max(1, int(n+.5)) for n in _numbers(size*density, 'Box UV dimensions'))
    return {
        '+Z': (u+depth, v, width, depth),
        '-Z': (u+depth+width, v, width, depth),
        '-Y': (u, v+depth, depth, height),
        '+X': (u+depth, v+depth, width, height),
        '+Y': (u+depth+width, v+depth, depth, height),
        '-X': (u+2*depth+width, v+depth, width, height),
    }


class _SkeletalBone:
    def __init__(self, name, parent, pose):
        self._name = name
        self._parent = parent
        self._pose = pose
        self._face_uvs = []

    @property
    def name(self):
        return self._name

    def box(self, position=None, size=None, *, bounds=None, color=None, uv=None,
            pitch=0, yaw=0, roll=0, pivot=None, pixels_per_unit=16):
        """Add a box rigidly attached to this bone."""
        if uv is not None:
            if color is not None:
                raise ValueError(f'{self.name}: UV and colour are mutually exclusive')
            if not isinstance(uv, Mapping):
                position, size = _box_geometry(position, size, bounds)
                bounds = None
                uv = _box_uv(uv, size, pixels_per_unit)
            if set(uv) != set(_FACES):
                raise ValueError(f'{self.name}: UV requires six face rectangles and no colour')
            rectangles = {}
            for face in _FACES:
                rect = _numbers(uv[face], f'{self.name} {face} UV')
                if (rect.shape != (4,) or np.any(rect[:2] < 0) or np.any(rect[2:] <= 0)
                        or np.any(rect != np.floor(rect))):
                    raise ValueError(f'{self.name} {face}: expected integer pixel offsets and positive sizes')
                rectangles[face] = tuple(map(int, rect))
            uv = _BoxUV(rectangles)
        self._pose.box(position, size, bounds=bounds, color='#ffffff' if color is None else color,
                       pitch=pitch, yaw=yaw, roll=roll, pivot=pivot)
        self._face_uvs.append(uv)
        return self


class SkeletalModel:
    """Editable rigid box recipe with explicit reference bones and optional PNG skin."""

    def __init__(self, name='Model'):
        self.name = str(name)
        self.root = _SkeletalBone('root', None, _Group('root'))
        self._bones = {'root': self.root}
        self._skin = None
        self._skin_size = None

    def bone(self, name, parent='root', pivot=(0, 0, 0), *, pitch=0, yaw=0, roll=0, scale=1):
        name = str(name)
        _check_bone_name(name, self._bones)
        ancestor = self._find(parent)
        pose = _Group(name, pivot, pitch=pitch, yaw=yaw, roll=roll, scale=scale)
        if len(set(pose.scale)) != 1:
            raise ValueError(f'{name}: skeletal bones require uniform scale')
        bone = _SkeletalBone(name, ancestor, pose)
        self._bones[name.casefold()] = bone
        return bone

    def _find(self, name):
        bone = self._bones.get(str(name).casefold())
        if bone is None:
            raise ValueError(f'Unknown bone: {name}')
        return bone

    def uv_layout(self):
        """Return the minimum PNG size, local face axes, and each textured box's rectangles."""
        boxes = []
        width, height = 0, 0
        for bone in self._bones.values():
            for index, uv in enumerate(bone._face_uvs):
                if uv is None:
                    continue
                boxes.append(dict(bone=bone.name, box=index, faces=dict(uv.faces), flip_u=uv.flip_u))
                for u, v, w, h in uv.faces.values():
                    width, height = max(width, u+w), max(height, v+h)

        def direction(vector):
            axis = int(np.flatnonzero(vector)[0])
            return _FACES[2*axis+int(vector[axis] > 0)]

        axes = {}
        for index, face in enumerate(_FACES):
            _, up, right = _face_axes(index)
            axes[face] = dict(up=direction(up), right=direction(right))
        return dict(size=(width, height), face_axes=axes, boxes=boxes)

    def set_skin(self, png):
        from io import BytesIO
        from PIL import Image

        data = bytes(png) if isinstance(png, (bytes, bytearray, memoryview)) else Path(png).read_bytes()
        with Image.open(BytesIO(data)) as image:
            if image.format != 'PNG':
                raise ValueError('Skin must be a PNG')
            image.load()
            self._skin_size = image.size
        self._skin = data
        return self

    def _worlds(self):
        children = {bone: [] for bone in self._bones.values()}
        for bone in self._bones.values():
            if bone._parent is not None:
                children[bone._parent].append(bone)
        worlds = {}
        pending = [self.root]
        while pending:
            bone = pending.pop()
            pose = bone._pose
            world, scale = np.eye(4), 1.
            if bone._parent is not None:
                parent, scale = worlds[bone._parent]
                local = np.eye(4)
                local[:3, :3] = _model_rotation((pose.pitch, pose.yaw, pose.roll))
                local[:3, 3] = np.asarray(pose.pivot) * scale * 100
                world = parent @ local
                scale *= pose.scale[0]
            worlds[bone] = world, scale
            pending.extend(reversed(children[bone]))
        return worlds

    def describe(self):
        return {b.name: dict(parent=b._parent.name if b._parent else None,
                             pivot=b._pose.pivot, rotation=(b._pose.pitch, b._pose.yaw, b._pose.roll),
                             scale=b._pose.scale[0], model_pivot=tuple(float(x)/100 for x in world[:3, 3]),
                             boxes=sum(len(p.positions) for p in b._pose._parts))
                for b, (world, _) in self._worlds().items()}

    def reparent(self, name, parent):
        bone, target = self._find(name), self._find(parent)
        ancestor = target
        while ancestor is not None:
            if ancestor is bone:
                raise ValueError(f'{name}: reparenting would create a cycle')
            ancestor = ancestor._parent
        if bone is self.root:
            raise ValueError('Cannot reparent the root bone')
        if target is bone._parent:
            return self
        if any(b._parent is target and b._pose.name == bone._pose.name for b in self._bones.values()):
            raise ValueError(f'{name}: the destination already has group {bone._pose.name}')
        worlds = self._worlds()
        world, scale = worlds[bone]
        parent_world, parent_scale = worlds[target]
        local = np.asarray(_inverse_rigid(parent_world)) @ world
        pose = bone._pose
        pose.pivot = tuple(local[:3, 3] / (100 * parent_scale))
        pose.scale = (scale / parent_scale,) * 3
        pose.pitch, pose.yaw, pose.roll = _model_angles(local)
        bone._parent = target
        return self

    def mirror_bone(self, name, new_name, *, parent=None):
        """Copy a branch across the model's XZ plane and return its new root bone."""
        source = self._find(name)
        if source is self.root:
            raise ValueError('Cannot mirror the root bone')
        target = source._parent if parent is None else self._find(parent)
        new_name = str(new_name)
        worlds = self._worlds()
        world, scale = worlds[source]
        parent_world, parent_scale = worlds[target]
        reflection = np.diag((*_MIRROR_Y, 1))
        local = np.asarray(_inverse_rigid(parent_world)) @ reflection @ world @ reflection
        mirrored, used = {}, set(self._bones)
        for bone in worlds:
            pose = bone._pose
            if bone is source:
                clone_parent, clone_name = target, new_name
                pivot = local[:3, 3] / (100 * parent_scale)
                angles = _model_angles(local)
                local_scale = scale / parent_scale
            elif bone._parent in mirrored:
                clone_parent, clone_name = mirrored[bone._parent], _mirrored_bone_name(bone.name)
                pivot = np.asarray(pose.pivot) * _MIRROR_Y
                angles = (pose.pitch, -pose.yaw, -pose.roll)
                local_scale = pose.scale[0]
            else:
                continue
            _check_bone_name(clone_name, used)
            used.add(clone_name.casefold())
            pitch, yaw, roll = angles
            clone_pose = _Group(clone_name, pivot, pitch=pitch, yaw=yaw, roll=roll, scale=local_scale)
            clone_pose._parts = deepcopy(pose._parts)
            for part in clone_pose._parts:
                part.positions *= _MIRROR_Y
                part.angles *= (1, -1, -1)
            clone = _SkeletalBone(clone_name, clone_parent, clone_pose)
            clone._face_uvs = [uv.mirror() if uv is not None else None for uv in bone._face_uvs]
            mirrored[bone] = clone
        self._bones.update((bone.name.casefold(), bone) for bone in mirrored.values())
        return mirrored[source]

    @classmethod
    def from_lowpoly(cls, model):
        from .lowpoly import LowPolyModel
        from .shaders import _normalize_shader, _normalize_texture_entries
        if not isinstance(model, LowPolyModel):
            raise TypeError('Expected a LowPolyModel')
        if _normalize_shader(model.pixel_shader) is not None or _normalize_shader(model.vertex_shader) is not None:
            raise ValueError('skeletal conversion cannot preserve custom HLSL shaders')
        if _normalize_texture_entries(model.textures):
            raise ValueError('skeletal conversion cannot preserve LowPolyModel texture collections')
        result = cls(model.name)
        by_path = {'': result.root}
        for path, group in model._walk():
            bone = result.root
            if path:
                if len(set(group.scale)) != 1:
                    raise ValueError(f'{path}: skeletal conversion requires uniform group scale')
                base = re.sub(r'[^a-zA-Z0-9_]', '_', path)[:76].strip('_') or 'part'
                name, index = base, 1
                while name.casefold() == 'none' or name.casefold() in result._bones:
                    name = f'{base}_{index}'
                    index += 1
                bone = result.bone(name, by_path[path.rpartition('/')[0]].name, group.pivot,
                                   pitch=group.pitch, yaw=group.yaw, roll=group.roll, scale=group.scale)
                bone._pose.name = group.name
                by_path[path] = bone
            label = path or 'root'
            copied_parts = []
            for part in group._parts:
                if part.source.kind != 'box' or part.material is not None:
                    raise ValueError(f'{label}: skeletal conversion requires coloured boxes')
                width = part.values.shape[1]
                if width < 4:
                    raise ValueError(f'{label}: skeletal conversion requires at least 4 RGBA channels')
                pbr_end = min(width, 8)
                if not np.all(part.values[:, 4:pbr_end] == _DEFAULTS[4:pbr_end]):
                    raise ValueError(f'{label}: skeletal conversion requires default PBR parameters')
                if width > 8 and not np.all(part.values[:, 8:] == 0):
                    raise ValueError(f'{label}: skeletal conversion cannot preserve non-zero custom instance data')
                cloned = deepcopy(part)
                if width != 8:
                    norm = np.broadcast_to(_DEFAULTS, (len(part.values), 8)).copy()
                    norm[:, :pbr_end] = part.values[:, :pbr_end]
                    cloned.values = norm
                copied_parts.append(cloned)
            bone._pose._parts = copied_parts
            bone._face_uvs = [None] * len(copied_parts)
        return result

    def to_lowpoly(self):
        from .lowpoly import LowPolyModel
        result = LowPolyModel(self.name)
        groups = {self.root: result}
        for bone in self._worlds():
            if any(uv is not None for uv in bone._face_uvs):
                raise ValueError(f'{bone.name}: LowPolyModel cannot preserve per-face skin UVs')
            pose = bone._pose
            if bone._parent is not None:
                groups[bone] = groups[bone._parent].group(
                    pose.name, pose.pivot, pitch=pose.pitch, yaw=pose.yaw, roll=pose.roll, scale=pose.scale)
            groups[bone]._parts = deepcopy(pose._parts)
        return result

    def to_glb(self, *, bevel=0.0, normal_mode='smooth'):
        return self._encode(self.name, bevel=bevel, normal_mode=normal_mode)

    def _encode(self, name, *, bevel=0.0, normal_mode='smooth'):
        mesh, surfaces = _skeletal_recipe(self)
        data = encode_rigid_glb(mesh, name, surfaces)
        if bevel:
            from .bevel import bevel_glb
            data = bevel_glb(data, bevel_px=bevel, normal_mode=normal_mode)
        return data

    def bake(self, name=None, *, destination_path='/Game/mc/entity', reload=False, bevel=0.0, normal_mode='smooth'):
        """Save a new mesh, or explicitly update a prior bake with the same reference skeleton."""
        from .assets import COMPLETE, RECIPE, SOURCE, publish_skinned_glb

        ue = _ue()
        lib = ue.EditorAssetLibrary
        folder, asset_name = model_destination(destination_path, self.name if name is None else name)
        destination = folder + '/SKM_' + asset_name
        owner = {SOURCE: 'skeletal_model', RECIPE: 'skeletal_model:' + folder}
        existing = None
        if reload and lib.does_asset_exist(destination):
            existing = ue.load_asset(destination)
            if (not isinstance(existing, ue.SkeletalMesh)
                    or lib.get_metadata_tag(existing, COMPLETE) != '1'
                    or not existing.skeleton
                    or any(lib.get_metadata_tag(asset, tag) != value
                           for asset in (existing, existing.skeleton) for tag, value in owner.items())):
                raise ValueError(f'Cannot update a foreign or incomplete SkeletalModel bake: {destination}')
        elif lib.does_directory_have_assets(folder):
            raise ValueError(f'Asset folder is occupied. Choose a different name: {folder}')
        data = self._encode(asset_name, bevel=bevel, normal_mode=normal_mode)
        cache = Path(ue.Paths.project_dir()) / 'Intermediate' / 'MineprepModels'
        path = cache_model_source(cache, asset_name + '.glb', data)
        return publish_skinned_glb((folder, asset_name, existing), path, owner=owner)


def _palette_png(palette):
    from io import BytesIO
    from PIL import Image

    width = min(256, len(palette))
    height = (len(palette)+width-1)//width
    width, height = (1 << (n-1).bit_length() for n in (width, height))
    image = Image.new('RGBA', (width, height))
    for rgba, index in palette.items():
        image.putpixel((index%width, index//width), rgba)
    out = BytesIO()
    image.save(out, format='PNG')
    return out.getvalue(), width, height


def _skeletal_recipe(model):
    mesh = RigidMesh()
    indices, palette, palette_vertices = {}, {}, []
    surfaces = {}
    face_axes = tuple(_face_axes(i) for i in range(len(_FACES)))
    for bone, (matrix, scale) in model._worlds().items():
        joint = len(mesh.bones)
        indices[bone] = joint
        mesh.bones.append((bone.name, indices.get(bone._parent, -1), matrix))
        for part, face_uv in zip(bone._pose._parts, bone._face_uvs):
            if face_uv is not None:
                if model._skin_size is None:
                    raise ValueError(f'{bone.name}: set a PNG skin before exporting UV boxes')
                width, height = model._skin_size
                for face, (u, v, w, h) in face_uv.faces.items():
                    if u+w > width or v+h > height:
                        raise ValueError(f'{bone.name} {face}: UV exceeds the skin dimensions')
                surfaces['Skin'] = model._skin
            for point, angles, size, values in zip(part.positions, part.angles, part.scales, part.values):
                if face_uv is None:
                    rgb = values[:3]
                    srgb = np.where(rgb <= .0031308, rgb*12.92, 1.055*rgb**(1/2.4)-.055)
                    rgba = tuple(np.rint(np.clip([*srgb, values[3]], 0, 1)*255).astype(int))
                    color = palette.setdefault(rgba, len(palette))
                basis = matrix[:3, :3] @ _model_rotation(angles)
                origin = matrix[:3, :3] @ (point*scale*100) + matrix[:3, 3]
                for face, (normal, up, right) in zip(_FACES, face_axes):
                    start = len(mesh.positions)
                    if face_uv is not None:
                        u, v, w, h = face_uv.faces[face]
                    for s, t in ((-1,-1), (1,-1), (1,1), (-1,1)):
                        corner = normal + s*right + t*up
                        mesh.positions.append(origin + basis @ (corner*size*scale*50))
                        mesh.normals.append(basis @ normal)
                        if face_uv is None:
                            palette_vertices.append((len(mesh.uv), color))
                            mesh.uv.append(None)
                        else:
                            use_right = (s > 0) != face_uv.flip_u
                            mesh.uv.append(((u + (w if use_right else 0))/width,
                                            (v + (h if t < 0 else 0))/height))
                    mesh.joints.extend([joint]*4)
                    mesh.triangles.extend(((start,start+1,start+2), (start,start+2,start+3)))
                    mesh.triangle_materials.extend(['Skin' if face_uv is not None else 'Palette']*2)
    if not mesh.positions:
        raise ValueError('Skeletal model requires at least one box')
    if palette:
        surfaces['Palette'], width, height = _palette_png(palette)
        for vertex, color in palette_vertices:
            mesh.uv[vertex] = ((color%width+.5)/width, (color//width+.5)/height)
    return mesh, surfaces
