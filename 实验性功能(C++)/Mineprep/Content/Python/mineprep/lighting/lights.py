"""Edit standalone UE lights and place local lights in the editor."""
from ..handles import actor
from ..utils import unreal, _lookat_rotation
from . import _EnumField, _Field, _Settings, _boolean, _color, _integer, _number, _positive_or_zero, _unique


def _positive(value):
    value = _number(value)
    if value <= 0:
        raise ValueError('需要正数')
    return value


def _priority(value):
    if not 0 <= _integer(value) <= 2147483647:
        raise ValueError('priority 需要非负 int32')
    return value


def _specular(value):
    if _positive_or_zero(value) > 1:
        raise ValueError('specular_scale 范围为 0 到 1')
    return float(value)


def _barn_angle(value):
    if _positive_or_zero(value) > 90:
        raise ValueError('barn_door_angle 范围为 0 到 90 度')
    return float(value)


def _light_color(value):
    color = _color(value)
    if not all(0 <= v <= 1 for v in color.to_tuple()):
        raise ValueError('灯光颜色各通道范围为 0 到 1，亮度请用 intensity 控制')
    return color.to_color(use_srgb=True)


def _linear_color(source):
    color = unreal.LinearColor()
    color.set_from_srgb(source.get_editor_property('light_color'))
    return color


class _LightColor(_Field):
    def __get__(self, obj, owner):
        return self if obj is None else _linear_color(obj._source())


class Light(_Settings):
    """独立灯光 Actor。属性操作灯光组件，变换仍使用 Actor 接口。"""
    intensity = _Field('intensity', _positive_or_zero)
    color = _LightColor('light_color', _light_color)
    cast_shadows = _Field('cast_shadows', _boolean)
    visible = _Field('visible', _boolean)
    indirect = _Field('indirect_lighting_intensity', _positive_or_zero)
    scattering = _Field('volumetric_scattering_intensity', _positive_or_zero)

    def _source(self):
        self._check()
        return self.target.light_component

    def _apply(self, source, changes):
        with self._edit((source,)):
            source.set_editor_properties(changes)


class SkyLight(Light):
    kind = 'sky'
    units = 'multiplier'


class _DirectLight(Light):
    shadow_method = _EnumField('mega_lights_shadow_method', 'MegaLightsShadowMethod',
                               ('default', 'ray_tracing', 'virtual_shadow_map'))
    ray_traced_shadows = _EnumField('cast_raytraced_shadow', 'CastRayTracedShadow',
                                    ('use_project_setting', 'disabled', 'enabled'))
    specular_scale = _Field('specular_scale', _specular)
    allow_mega_lights = _Field('allow_mega_lights', _boolean)
    temperature = _Field('temperature', _positive)
    use_temperature = _Field('use_temperature', _boolean)

    @classmethod
    def _prepare(cls, source, params):
        changes = super()._prepare(source, params)
        if 'temperature' in changes:
            changes.setdefault('use_temperature', True)
        return changes


class DirectionalLight(_DirectLight):
    kind = 'directional'
    units = 'lux'
    angle = _Field('light_source_angle', _positive_or_zero)
    priority = _Field('forward_shading_priority', _priority)


class _LocalLight(_DirectLight):
    intensity = _Field('intensity', _number)
    attenuation_radius = _Field('attenuation_radius', _positive)

    @classmethod
    def _prepare(cls, source, params):
        changes = super()._prepare(source, params)
        if changes.get('intensity', 0) < 0 and source.intensity_units != unreal.LightUnits.EV:
            raise ValueError('只有 EV 灯光可设置负强度')
        return changes

    @property
    def units(self):
        return self._source().intensity_units.name.lower()


class RectLight(_LocalLight):
    kind = 'rect'
    width = _Field('source_width', _positive)
    height = _Field('source_height', _positive)
    barn_door_angle = _Field('barn_door_angle', _barn_angle)
    barn_door_length = _Field('barn_door_length', _positive_or_zero)


class PointLight(_LocalLight):
    kind = 'point'
    source_radius = _Field('source_radius', _positive_or_zero)
    source_length = _Field('source_length', _positive_or_zero)


def _check_cone(inner, outer):
    if not 0 <= inner < outer <= 88.9:
        raise ValueError('聚光灯需要 0 ≤ inner_cone < outer_cone ≤ 88.9°')


class SpotLight(PointLight):
    kind = 'spot'
    inner_cone = _Field('inner_cone_angle', _positive_or_zero)
    outer_cone = _Field('outer_cone_angle', _positive)

    @classmethod
    def _prepare(cls, source, params):
        changes = super()._prepare(source, params)
        if 'inner_cone' in params or 'outer_cone' in params:
            _check_cone(changes.get('inner_cone_angle', source.inner_cone_angle),
                        changes.get('outer_cone_angle', source.outer_cone_angle))
        return changes


_LOCAL = {cls.kind: cls for cls in (RectLight, PointLight, SpotLight)}


def _named(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError('需要非空 Actor 标签')
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    return _unique([a for a in subsystem.get_all_level_actors() if a.get_actor_label() == name], name)


def light(target):
    """按精确标签查找独立灯光，未找到返回 None。也可传 Actor 或单个 Actor 句柄。"""
    if isinstance(target, str):
        target = _named(target)
        if target is None:
            return None
    if isinstance(target, actor):
        target = target.target
    for cls in (SpotLight, PointLight, RectLight, DirectionalLight, SkyLight):
        if isinstance(target, getattr(unreal, cls.__name__)):
            return cls(target)
    raise TypeError('需要独立灯光 Actor，MC天空的日月和环境光请用 sky() 调整')


def spawn_light(kind, name, *, location, intensity, aim_at=None, rotation=None,
                units='candelas', **params):
    """创建可移动的 rect、point 或 spot 局部灯。位置以厘米计，默认强度单位为坎德拉。"""
    if kind not in _LOCAL:
        raise ValueError('只创建 rect、point、spot 局部灯，已有日光和天空光请用 light() 或 sky()')
    if units not in ('candelas', 'lumens'):
        raise ValueError('units 需要 candelas 或 lumens')
    if _named(name) is not None:
        raise ValueError(f'已有同名 Actor {name!r}，请用 light() 调整已有灯或另取名称')
    if isinstance(location, unreal.Vector):
        location = location.to_tuple()
    if not isinstance(location, (tuple, list)) or len(location) != 3:
        raise TypeError('location 需要世界坐标 Vector 或三元组')
    location = unreal.Vector(*map(_number, location))
    cls = _LOCAL[kind]
    actor_class = getattr(unreal, cls.__name__)
    default = unreal.get_default_object(actor_class)
    if aim_at is not None:
        if kind == 'point' or rotation is not None:
            raise ValueError('aim_at 用于矩形灯和聚光灯，不能同时指定 rotation')
        rotation = _lookat_rotation(default, aim_at, origin=location)
    elif rotation is None:
        rotation = unreal.Rotator()
    elif not isinstance(rotation, unreal.Rotator):
        raise TypeError('rotation 需要 unreal.Rotator')
    changes = cls._prepare(default.light_component, dict(intensity=_positive_or_zero(intensity), **params))
    changes['intensity_units'] = getattr(unreal.LightUnits, units.upper())
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    with unreal.ScopedEditorTransaction('Mineprep: Spawn ' + cls.__name__):
        obj = subsystem.spawn_actor_from_class(actor_class, location, rotation)
        if obj is None:
            raise RuntimeError(f'无法创建 {kind} 灯光')
        try:
            obj.set_actor_label(name)
            component = obj.light_component
            component.modify()
            component.set_mobility(unreal.ComponentMobility.MOVABLE)
            component.set_editor_properties(changes)
            return cls(obj)
        except Exception:
            subsystem.destroy_actor(obj)
            raise
