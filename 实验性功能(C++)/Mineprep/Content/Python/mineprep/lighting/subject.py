"""Reusable rectangular lights placed relative to a subject or a segment."""
from math import cos, dist, hypot, radians, sin

from ..handles import actor, component
from ..utils import unreal, _lookat_rotation
from . import _boolean, _number, _positive_or_zero, _unique, _world
from .lights import RectLight, _named, _positive, spawn_light


# Azimuth toward screen right, elevation, reference cd at 380 cm, width/height ratios.
_ROLES = {
    'fill': (-30, 25, 12, 1.1, .9),
    'key': (45, 35, 32, .8, .8),
    'rim': (-135, 30, 22, .45, 1.1),
}


def _placement(center, camera, size, role, azimuth, elevation, distance):
    angle, tilt, cd, width, height = _ROLES[role]
    azimuth = angle if azimuth is None else _number(azimuth)
    elevation = tilt if elevation is None else _number(elevation)
    if not -90 <= elevation <= 90:
        raise ValueError('elevation 范围为 [-90, 90] 度')
    distance = 1.9 * size if distance is None else _positive(distance)
    x, y, z = center
    dx, dy = camera[0] - x, camera[1] - y
    length = hypot(dx, dy)
    if length < 1e-4:
        raise ValueError('相机与主体处于同一垂线，请指定有水平间距的 camera')
    dx, dy = dx / length, dy / length
    a, e = radians(azimuth), radians(elevation)
    horizontal = distance * cos(e)
    location = (x + horizontal * (dx * cos(a) + dy * sin(a)),
                y + horizontal * (dy * cos(a) - dx * sin(a)),
                z + distance * sin(e))
    return dict(location=location, aim_at=center, width=width * size, height=height * size,
                intensity=cd * (distance / 380) ** 2, attenuation_radius=distance + .6 * size)


def _xyz(value):
    if isinstance(value, unreal.Vector):
        value = value.to_tuple()
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise TypeError('需要三维坐标、Actor 或场景组件')
    return tuple(map(_number, value))


def _resolve(value):
    if isinstance(value, str):
        label = value
        value = _named(label)
        if value is None:
            raise ValueError(f'找不到 Actor {label!r}')
    if isinstance(value, (actor, component)):
        value = value.target
    if isinstance(value, (unreal.Actor, unreal.SceneComponent)):
        if not unreal.SystemLibrary.is_valid(value) or value.get_world() != _world():
            raise ValueError('需要当前编辑器关卡中的有效对象')
        return value
    return _xyz(value)


def _viewpoint(camera):
    if camera is None:
        level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        view = level.get_level_viewport_camera_info(level.get_active_viewport_config_key())
        if not view:
            raise ValueError('没有可用视口，请指定 camera')
        return _xyz(view[0])
    camera = _resolve(camera)
    if isinstance(camera, unreal.CameraActor):
        camera = camera.camera_component
    if isinstance(camera, unreal.SceneComponent):
        return _xyz(camera.get_world_location())
    if isinstance(camera, unreal.Actor):
        return _xyz(camera.get_actor_location())
    return camera


def _bounds(subject):
    # Exclude editor billboards and collision primitives from the subject's size.
    if isinstance(subject, unreal.Actor):
        meshes = [m for m in subject.get_components_by_class(unreal.MeshComponent) if m.is_visible()]
        pivot = subject.get_actor_location()
    else:
        meshes = [subject]
        pivot = subject.get_world_location()
    if not meshes:
        return _xyz(pivot), 0
    corners = []
    for mesh in meshes:
        origin, extent, _ = unreal.SystemLibrary.get_component_bounds(mesh)
        corners.extend(((origin - extent).to_tuple(), (origin + extent).to_tuple()))
    axes = [(min(values), max(values)) for values in zip(*corners)]
    return tuple((a + b) / 2 for a, b in axes), max(b - a for a, b in axes)


def _subject(subject, role, name, size):
    if isinstance(subject, tuple):
        if name is None or size is None:
            raise ValueError('以坐标为主体时请指定 name 和 size（厘米）')
        return subject, _positive(size), name, 'point'
    center, span = _bounds(subject)
    if size is None and span <= 0:
        raise ValueError('主体没有可用的包围盒，请指定 size（厘米）')
    owner = subject if isinstance(subject, unreal.Actor) else subject.get_owner()
    suffix = '' if owner == subject else '_' + subject.get_name()
    label = name if name is not None else f'{owner.get_actor_label()}{suffix}_{role}'
    return center, _positive(span if size is None else size), label, owner.actor_guid.to_string() + suffix


def _focus(subject, focus):
    if not isinstance(focus, str):
        return _xyz(focus)
    if isinstance(subject, tuple):
        raise ValueError('骨骼或插槽定位需要 Actor 或组件')
    parts = (subject.get_components_by_class(unreal.SceneComponent)
             if isinstance(subject, unreal.Actor) else [subject])
    matches = [c.get_socket_location(focus).to_tuple() for c in parts
               if c.is_visible() and c.does_socket_exist(focus)]
    if not matches:
        raise ValueError(f'找不到可见的骨骼或插槽 {focus!r}，请指定世界坐标或使用 offset')
    if any(dist(p, matches[0]) > .1 for p in matches[1:]):
        raise ValueError(f'多个组件的 {focus!r} 位置不一致，请指定具体组件')
    return matches[0]


def light_subject(subject, role='fill', *, name=None, camera=None, size=None, offset=(0, 0, 0),
                  focus=None, strength=None, azimuth=None, elevation=None, distance=None,
                  preview=False, **params):
    """按当前机位为主体放置或更新一盏矩形灯。role 为 fill、key 或 rim，preview=True 只读。

    subject 支持精确标签、Actor、场景组件或世界坐标。坐标需另给 name 和 size。
    方位角 0 朝向相机，正值朝画面右侧。距离、尺寸、世界偏移以厘米计。
    """
    if role not in _ROLES:
        raise ValueError('role 需要 fill、key 或 rim')
    _boolean(preview)
    for field in params:
        RectLight._field(field)
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError('name 需要非空标签')
    subject = _resolve(subject)
    center, size, label, identity = _subject(subject, role, name, size)
    if focus is not None:
        center = _focus(subject, focus)
    center = tuple(a + b for a, b in zip(center, _xyz(offset)))
    plan = _placement(center, _viewpoint(camera), size, role, azimuth, elevation, distance)
    if strength is not None:
        if 'intensity' in params:
            raise ValueError('strength 与 intensity 只需指定一个')
        plan['intensity'] *= _positive_or_zero(strength)
    location, aim = plan.pop('location'), plan.pop('aim_at')
    plan.update(params)
    if _positive(plan['attenuation_radius']) <= dist(location, aim):
        raise ValueError('attenuation_radius 需要大于灯到主体中心的距离')

    tag = f'Mineprep.SubjectLight.{identity}.{role}.{name or ""}'
    rotation = _lookat_rotation(unreal.get_default_object(unreal.RectLight), aim, origin=location)
    return _rect(tag, label, location, rotation, plan, preview, dict(role=role, size=size, aim_at=aim))


def _segment(start, end):
    delta = tuple(b - a for a, b in zip(start, end))
    if hypot(*delta[:2]) < 1e-4:
        raise ValueError('灯带端点需要水平间距，竖直灯带请用 spawn_light 指定朝向')
    center = tuple((a + b) / 2 for a, b in zip(start, end))
    return center, delta, hypot(*delta)


def light_strip(start, end, *, intensity, name='Mineprep_Strip', height=10, attenuation_radius=None,
                preview=False, **params):
    """沿两端点架设朝下的矩形灯，按 name 复用。端点、窄边 height 和影响半径用 cm，强度用 cd。"""
    _boolean(preview)
    if not isinstance(name, str) or not name.strip():
        raise ValueError('name 需要非空标签')
    for field in params:
        RectLight._field(field)
    if 'width' in params:
        raise ValueError('width 由 start 和 end 决定')
    start, end = _xyz(start), _xyz(end)
    center, delta, length = _segment(start, end)
    # UE RectLight emits along +X. Fix its local Y along the strip even on a slope.
    rotation = unreal.MathLibrary.make_rot_from_yx(unreal.Vector(*delta), unreal.Vector(0, 0, -1))
    radius = 1.25 * length if attenuation_radius is None else _positive(attenuation_radius)
    if radius <= length / 2:
        raise ValueError('attenuation_radius 需要大于灯带长度的一半')
    plan = dict(width=length, height=height, intensity=intensity, attenuation_radius=radius, **params)
    return _rect('Mineprep.StripLight.' + name, name, center, rotation, plan, preview,
                 dict(start=start, end=end, direction=rotation.get_forward_vector().to_tuple()))


def _rect(tag, label, location, rotation, plan, preview, details):
    matches = unreal.GameplayStatics.get_all_actors_of_class_with_tag(_world(), unreal.RectLight, tag)
    existing = _unique(matches, label)
    if existing:
        label = existing.get_actor_label()
        lamp = RectLight(existing)
        if lamp.units != 'candelas' or existing.light_component.mobility != unreal.ComponentMobility.MOVABLE:
            raise ValueError('已有矩形灯的单位或移动性已改变，请用 light() 单独调整')
    _positive_or_zero(plan['intensity'])
    if preview:
        if existing is None and _named(label) is not None:
            raise ValueError(f'{label!r} 已被其他 Actor 使用，请更换 name')
        changes = RectLight._prepare(unreal.get_default_object(unreal.RectLight).light_component, plan)
        for key in ('shadow_method', 'ray_traced_shadows'):
            if key in plan:
                field = RectLight._field(key)
                plan[key] = field.read(changes[field.prop])
        if isinstance(plan.get('color'), unreal.LinearColor):
            plan['color'] = plan['color'].to_tuple()
        return dict(name=label, action='update' if existing else 'create',
                    location=location, units='candelas', **details, **plan)

    with unreal.ScopedEditorTransaction('Mineprep: Place rectangular light'):
        if existing:
            lamp.configure(**plan)
            existing.set_actor_location_and_rotation(unreal.Vector(*location), rotation, False, True)
        else:
            subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
            selected = list(subsystem.get_selected_level_actors())
            lamp = None
            try:
                lamp = spawn_light('rect', label, location=location, rotation=rotation, **plan)
                lamp.target.set_editor_property('tags', [*lamp.target.tags, tag])
            except Exception:
                if lamp is not None:
                    subsystem.destroy_actor(lamp.target)
                raise
            finally:
                subsystem.set_selected_level_actors(selected)
        return lamp
