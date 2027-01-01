"""Editor lighting handles. Lookup never spawns actors or loads sky assets."""
import math
from contextlib import contextmanager

from ..handles import actor
from ..utils import unreal


_SKY_CLASS = '/Game/Mineprep/MC_Blueprint/Core/天空/MC天空.MC天空_C'
_POST_TAG = 'Mineprep后期处理体积'
_CLOUDS = {1: '方块云', 2: '方块体积云', 3: 'VolumetricCloud'}
_PRESETS = {}


def register_presets(names, apply):
    """Register a mod's named lighting presets without importing it from the core."""
    if isinstance(names, str) or not callable(apply):
        raise TypeError('需要预设名列表和可调用的 apply')
    names = tuple(names)
    for name in names:
        if not isinstance(name, str) or not name.strip():
            raise ValueError('预设名不能为空')
        if name in _PRESETS and _PRESETS[name] is not apply:
            raise ValueError(f'光影预设名冲突 {name!r}')
    _PRESETS.update(dict.fromkeys(names, apply))


def unregister_presets(apply):
    """Remove only entries owned by this callback."""
    for name, owner in tuple(_PRESETS.items()):
        if owner is apply:
            del _PRESETS[name]


def presets():
    """List presets from enabled mods without scanning assets."""
    return list(_PRESETS)


def preset(name, *, preview=False, **options):
    """Apply a registered preset or return its proposed changes without writing."""
    _boolean(preview)
    if name not in _PRESETS:
        raise ValueError(f'找不到光影预设 {name!r}，请检查模组是否启用。可用预设 {presets()}')
    return _PRESETS[name](name, preview=preview, **options)


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def _sky_class():
    return unreal.find_object(None, _SKY_CLASS, unreal.Class)


def _unique(matches, label):
    if len(matches) > 1:
        paths = ', '.join(a.get_path_name() for a in matches)
        raise ValueError(f'找到多个{label}，请明确传入目标 Actor: {paths}')
    return matches[0] if matches else None


def sky(target=None, *, create=False):
    """查找 MC天空。显式创建只补空环境，不删除或替换原生天空。"""
    _boolean(create)
    if target is None:
        cls = _sky_class()
        world = _world()
        if world is None:
            if create:
                raise RuntimeError('没有编辑器世界')
            return None
        if cls is not None:
            target = _unique(unreal.GameplayStatics.get_all_actors_of_class(world, cls), 'MC天空')
        if target is None and create:
            from .creation import create_sky
            target = create_sky()
    return Sky(target) if target is not None else None


def post_process(target=None, *, create=False, auto_exposure=False):
    """按标签或指定目标查找。仅在无体积且 create=True 时创建并应用曝光模板。"""
    _boolean(create)
    _boolean(auto_exposure)
    if isinstance(target, str):
        from .lights import _named
        obj = _named(target)
        if obj is None:
            raise ValueError(f'找不到后期体积 {target!r}')
        target = obj
    if target is None:
        world = _world()
        if world is None:
            if create:
                raise RuntimeError('没有编辑器世界')
            return None
        matches = unreal.GameplayStatics.get_all_actors_of_class_with_tag(
            world, unreal.PostProcessVolume, _POST_TAG)
        target = _unique(matches, _POST_TAG)
        if target is None and create:
            others = unreal.GameplayStatics.get_all_actors_of_class(world, unreal.PostProcessVolume)
            if others:
                raise ValueError(f'场景已有普通后期体积，请显式指定，例如 post_process({others[0].get_actor_label()!r})')
            from .creation import create_post_process
            target = create_post_process(auto_exposure)
    return PostProcess(target) if target is not None else None


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'需要有限数值: {value!r}')
    return float(value)


def _positive_or_zero(value):
    value = _number(value)
    if value < 0:
        raise ValueError(f'需要非负数值: {value}')
    return value


def _hour(value):
    value = _number(value)
    if not 0 <= value < 24:
        raise ValueError('hour 范围为 [0, 24)，跨天请同时指定 day')
    return value


def _integer(value):
    if type(value) is not int:
        raise TypeError('需要整数')
    return value


def _cloud_mode(value):
    if _integer(value) != 0 and value not in _CLOUDS:
        raise ValueError('cloud_mode 需要 0 关闭、1 方块云、2 方块体积云或 3 体积云')
    return value


def _boolean(value):
    if type(value) is not bool:
        raise TypeError('需要 bool')
    return value


def _color(value):
    if isinstance(value, unreal.LinearColor):
        value = value.to_tuple()
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        raise TypeError('需要 LinearColor 或线性 RGB/RGBA')
    r, g, b, *alpha = map(_number, value)
    return unreal.LinearColor(r, g, b, alpha[0] if alpha else 1.)


def _byte_color(value):
    if isinstance(value, unreal.Color):
        return value
    if not isinstance(value, (tuple, list)) or len(value) != 4 or any(
            type(x) is not int or not 0 <= x <= 255 for x in value):
        raise ValueError('需要 Color 或 0 到 255 的 RGBA 整数')
    return unreal.Color(*value)


def _vector4(value):
    if isinstance(value, unreal.Vector4):
        return value
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError('需要四个数值')
    return unreal.Vector4(*map(_number, value))


class _Field:
    """一个公开参数对应一个 UE 属性或向量分量。"""
    def __init__(self, prop, convert=_number, axis=None):
        self.prop, self.convert, self.axis = prop, convert, axis

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, obj, owner):
        if obj is None:
            return self
        value = obj._source().get_editor_property(self.prop)
        if self.axis:
            return getattr(value, self.axis)
        return value.copy() if self.convert is _color else value

    def __set__(self, obj, value):
        obj.configure(**{self.name: value})


class _EnumField(_Field):
    """Defer Unreal enum lookup until an editor read or write."""
    def __init__(self, prop, enum, choices, prefix=''):
        super().__init__(prop, self._convert)
        self.enum, self.choices, self.prefix = enum, choices, prefix

    def _convert(self, value):
        if isinstance(value, str):
            if value not in self.choices:
                raise ValueError(f'{self.name} 需要 {", ".join(self.choices)}')
            return getattr(getattr(unreal, self.enum), self.prefix + value.upper())
        if not isinstance(value, getattr(unreal, self.enum)):
            raise TypeError(f'{self.name} 需要字符串或 {self.enum}')
        return value

    def read(self, value):
        return value.name.removeprefix(self.prefix).lower()

    def __get__(self, obj, owner):
        return self if obj is None else self.read(super().__get__(obj, owner))


class _SunYaw(_Field):
    """SunRoot 的本地 Z 旋转，日月共用。"""
    def __get__(self, obj, owner):
        if obj is None:
            return self
        return obj._source().sun_root_component.get_editor_property('relative_rotation').yaw


class _Settings(actor):
    def __init__(self, target):
        if isinstance(target, actor):
            target = target.target
        if not isinstance(target, unreal.Actor) or not unreal.SystemLibrary.is_valid(target):
            raise TypeError('需要有效的 Actor 或单个 Actor 句柄')
        super().__init__(target)
        self._bound = True
        self._check()

    def __setattr__(self, name, value):
        if vars(self).get('_bound'):
            self._field(name)
        super().__setattr__(name, value)

    @classmethod
    def _field(cls, name):
        field = getattr(cls, name, None)
        if not isinstance(field, _Field):
            raise AttributeError(f'{cls.__name__} 不支持写入参数 {name!r}')
        return field

    def _check(self):
        if not unreal.SystemLibrary.is_valid(self.target) or self.target.get_world() != _world():
            raise RuntimeError('灯光句柄已失效，请在当前关卡重新查询')

    @classmethod
    def _prepare(cls, source, params):
        changes = {}
        for name, value in params.items():
            field = cls._field(name)
            value = field.convert(value)
            if field.axis:
                if field.prop not in changes:
                    changes[field.prop] = source.get_editor_property(field.prop).copy()
                setattr(changes[field.prop], field.axis, value)
            else:
                changes[field.prop] = value
        return changes

    def configure(self, **params):
        """先检查全部参数，再合并为一次可撤销的编辑。"""
        source = self._source()
        changes = self._prepare(source, params)
        if changes:
            self._apply(source, changes)
        return self

    @contextmanager
    def _edit(self, components=()):
        with unreal.ScopedEditorTransaction('Mineprep: ' + type(self).__name__):
            self.target.modify()
            for component in components:
                component.modify()
            yield


class Sky(_Settings):
    """MC天空的蓝图输入及 SunRoot 偏航。实际组件值可从 comp('Sun') 等读取。"""
    hour = _Field('时间(小时)', _hour)
    day = _Field('日期(天数)', _integer)
    sun_yaw = _SunYaw('sun_yaw')
    cloud_mode = _Field('云', _cloud_mode)
    sun_moon_size = _Field('方块日月大小', _positive_or_zero)
    horizon_threshold = _Field('日月落山隐藏高度')
    shaft_occlusion = _Field('日/月光束遮挡+过渡', _vector4)
    holdout = _Field('阻隔(渲染为透明)', _boolean)
    sun_intensity = _Field('日光/月光/环境光强度', _positive_or_zero, 'x')
    moon_intensity = _Field('日光/月光/环境光强度', _positive_or_zero, 'y')
    skylight_intensity = _Field('日光/月光/环境光强度', _positive_or_zero, 'z')
    sun_angle = _Field('柔和阴影(日/月)', _positive_or_zero, 'x')
    moon_angle = _Field('柔和阴影(日/月)', _positive_or_zero, 'y')
    sun_indirect = _Field('间接光照(日/月/环境光)', _positive_or_zero, 'x')
    moon_indirect = _Field('间接光照(日/月/环境光)', _positive_or_zero, 'y')
    skylight_indirect = _Field('间接光照(日/月/环境光)', _positive_or_zero, 'z')
    sun_scattering = _Field('体积光效应(日/月/环境光)', _positive_or_zero, 'x')
    moon_scattering = _Field('体积光效应(日/月/环境光)', _positive_or_zero, 'y')
    skylight_scattering = _Field('体积光效应(日/月/环境光)', _positive_or_zero, 'z')
    sun_bloom = _Field('太阳泛光RGB+亮度A', _color)
    moon_bloom = _Field('月亮泛光RGB+亮度A', _color)
    fog_density = _Field('🌫️雾密度/高度衰减', _positive_or_zero, 'x')
    fog_height_falloff = _Field('🌫️雾密度/高度衰减', _positive_or_zero, 'y')
    fog_color = _Field('雾内散射颜色', _color)
    volumetric_fog_start = _Field('体积雾开始/结束/淡入距离', _positive_or_zero, 'x')
    volumetric_fog_end = _Field('体积雾开始/结束/淡入距离', _positive_or_zero, 'y')
    volumetric_fog_fade = _Field('体积雾开始/结束/淡入距离', _positive_or_zero, 'z')
    volumetric_fog_albedo = _Field('体积雾颜色', _byte_color)
    volumetric_fog_anisotropy = _Field('体积雾各向异性')
    fog_screen_space_scattering = _Field('雾屏幕空间散射', _boolean)

    def __init__(self, target):
        super().__init__(target)
        cls = _sky_class()
        if cls is None or not unreal.MathLibrary.class_is_child_of(self.target.get_class(), cls):
            raise TypeError('需要 MC天空 实例')

    def _source(self):
        self._check()
        return self.target

    def _apply(self, source, changes):
        yaw = changes.pop('sun_yaw', None)
        # LiveLink treats 06:00 as a possible editor restart and restores this
        # cache. An explicit hour is already committed, unlike a scrub preview.
        if Sky.hour.prop in changes:
            changes['二级缓存时间'] = changes[Sky.hour.prop]
        root = source.sun_root_component
        # 蓝图通过缓存判断是否批量应用参数。撤销会一起还原缓存，不能靠重新构造同步灯光。
        with self._edit((root, source.sun_component, source.moon_component,
                         source.sky_light_component, source.exponential_height_fog_component)):
            if changes:
                source.set_editor_properties(changes)
            if yaw is not None:
                rotation = root.get_editor_property('relative_rotation').copy()
                rotation.yaw = yaw
                root.set_editor_property('relative_rotation', rotation)


def _override(prop):
    return 'override_b_mega_lights' if prop == 'mega_lights' else 'override_' + prop


def _grade(value):
    if type(value) in (float, int):
        value = (value,) * 3
    if isinstance(value, unreal.Vector4):
        value = value.to_tuple()
    if not isinstance(value, (tuple, list)) or len(value) not in (3, 4):
        raise TypeError('需要数值、RGB 或 XYZW')
    return tuple(map(_positive_or_zero, value))


class _GradeField(_Field):
    def __get__(self, obj, owner):
        return self if obj is None else obj._source().get_editor_property(self.prop).to_tuple()


class PostProcess(_Settings):
    """后期体积的存储值。写入时开启对应覆盖，解除覆盖保留值。"""
    exposure_mode = _EnumField('auto_exposure_method', 'AutoExposureMethod',
                               ('manual', 'basic', 'histogram'), 'AEM_')
    lumen_ray_lighting = _EnumField('lumen_ray_lighting_mode', 'LumenRayLightingModeOverride',
                                    ('default', 'surface_cache', 'hit_lighting_for_reflections', 'hit_lighting'))
    physical_exposure = _Field('auto_exposure_apply_physical_camera_exposure', _boolean)
    exposure_bias = _Field('auto_exposure_bias')
    min_ev100 = _Field('auto_exposure_min_brightness')
    max_ev100 = _Field('auto_exposure_max_brightness')
    highlight_contrast = _Field('local_exposure_highlight_contrast_scale')
    shadow_contrast = _Field('local_exposure_shadow_contrast_scale')
    bloom_intensity = _Field('bloom_intensity', _positive_or_zero)
    bloom_threshold = _Field('bloom_threshold')
    vignette_intensity = _Field('vignette_intensity', _positive_or_zero)
    motion_blur_amount = _Field('motion_blur_amount', _positive_or_zero)
    sharpen = _Field('sharpen')
    tone_curve_amount = _Field('tone_curve_amount')
    mega_lights = _Field('mega_lights', _boolean)
    mega_lights_front_layer_translucency = _Field('mega_lights_front_layer_translucency', _boolean)
    expand_gamut = _Field('expand_gamut')
    blue_correction = _Field('blue_correction')
    saturation = _GradeField('color_saturation', _grade)
    contrast = _GradeField('color_contrast', _grade)
    shadow_gain = _GradeField('color_gain_shadows', _grade)
    highlight_gain = _GradeField('color_gain_highlights', _grade)
    midtone_gain = _GradeField('color_gain_midtones', _grade)
    lumen_diffuse_boost = _Field('lumen_diffuse_color_boost', _positive_or_zero)
    lumen_skylight_leaking = _Field('lumen_skylight_leaking', _positive_or_zero)
    lumen_skylight_leaking_tint = _Field('lumen_skylight_leaking_tint', _color)
    ao_intensity = _Field('ambient_occlusion_intensity', _positive_or_zero)
    ao_radius = _Field('ambient_occlusion_radius', _positive_or_zero)

    def __init__(self, target):
        super().__init__(target)
        if not isinstance(self.target, unreal.PostProcessVolume):
            raise TypeError('需要 PostProcessVolume 实例')

    def _source(self):
        self._check()
        return self.target.get_editor_property('settings')

    def _apply(self, source, changes):
        settings = source.copy()
        for prop, value in changes.items():
            if isinstance(value, tuple):
                w = value[3] if len(value) == 4 else source.get_editor_property(prop).w
                changes[prop] = unreal.Vector4(*value[:3], w)
        settings.set_editor_properties({**changes, **{_override(k): True for k in changes}})
        with self._edit():
            self.target.set_editor_property('settings', settings)

    def is_overridden(self, name):
        return self._source().get_editor_property(_override(self._field(name).prop))

    def clear_override(self, *names):
        flags = {_override(self._field(name).prop): False for name in names}
        if flags:
            settings = self._source().copy()
            settings.set_editor_properties(flags)
            with self._edit():
                self.target.set_editor_property('settings', settings)
        return self


def inspect(*, target=None, sequence=None, hidden_gi=False):
    """完整布光报告。可额外检查目标处局部灯、序列绑定、隐藏间接光候选。"""
    from .inspection import collect, diagnose
    _boolean(hidden_gi)
    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    key = level.get_active_viewport_config_key()
    pilot = level.get_pilot_level_actor(key) if str(key) not in ('', 'None') else None
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
    report = collect(actors, pilot=pilot)
    if target is not None or sequence is not None or hidden_gi:
        report['diagnostics'] = diagnose(actors, report, target, sequence, hidden_gi)
    return report


from .lights import light, spawn_light
from .subject import light_subject, light_strip
from .environment import environment
from .placement import check_placement
from .creation import widget_post_process
