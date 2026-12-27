"""Creation defaults shared by editor scripts and the Mineprep widget."""
from contextlib import contextmanager

from ..utils import unreal
from . import _POST_TAG, _SKY_CLASS, _boolean, _override, _world, post_process


def _post_settings(auto_exposure):
    # 其他功能子面板 → 生成后期处理体积. Keep checked fields even at UE defaults.
    values = dict(
        color_contrast=unreal.Vector4(1.05, 1.05, 1.05, 1),
        bloom_method=unreal.BloomMethod.BM_SOG,
        bloom_intensity=.675, bloom_threshold=-1, bloom_size_scale=4,
        bloom_convolution_pre_filter_min=7, bloom_convolution_pre_filter_mult=15,
        lumen_ray_lighting_mode=unreal.LumenRayLightingModeOverride.HIT_LIGHTING,
        lumen_scene_detail=2, lumen_diffuse_color_boost=1, lumen_skylight_leaking=0,
        lumen_skylight_leaking_tint=unreal.LinearColor(1, 1, 1, 1),
        lumen_full_skylight_leaking_distance=1000,
        lumen_front_layer_translucency_reflections=True,
        lumen_max_reflection_bounces=3, lumen_max_refraction_bounces=1,
        mega_lights=False,
        auto_exposure_min_brightness=-3, auto_exposure_max_brightness=.5,
        auto_exposure_speed_up=4, auto_exposure_speed_down=4,
        local_exposure_highlight_contrast_scale=.8, local_exposure_shadow_contrast_scale=.8,
        vignette_intensity=.2, sharpen=.1,
        ambient_occlusion_intensity=.5, ambient_occlusion_radius=20,
        motion_blur_amount=.5, motion_blur_max=5, motion_blur_target_fps=30,
        translucency_type=unreal.TranslucencyType.RASTER,
        ray_tracing_translucency_use_ray_traced_refraction=True,
    )
    if auto_exposure:
        values.update(auto_exposure_method=unreal.AutoExposureMethod.AEM_HISTOGRAM,
                      auto_exposure_bias=1.)
    else:
        values.update(auto_exposure_method=unreal.AutoExposureMethod.AEM_MANUAL,
                      auto_exposure_apply_physical_camera_exposure=False, auto_exposure_bias=0.)
    settings = unreal.PostProcessSettings()
    settings.set_editor_properties({**values, **{_override(k): True for k in values}})
    return settings


@contextmanager
def _spawn(cls, label, z):
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    selected = list(subsystem.get_selected_level_actors())
    with unreal.ScopedEditorTransaction('Mineprep: ' + label):
        obj = None
        try:
            obj = subsystem.spawn_actor_from_class(cls, unreal.Vector(0, 0, z))
            if obj is None:
                raise RuntimeError(f'无法创建 {label}')
            obj.set_actor_label(label)
            yield obj
        except Exception:
            if obj is not None:
                subsystem.destroy_actor(obj)
            raise
        finally:
            subsystem.set_selected_level_actors(selected)


def create_post_process(auto_exposure):
    settings = _post_settings(auto_exposure)
    with _spawn(unreal.PostProcessVolume, _POST_TAG, 100) as obj:
        obj.set_editor_properties(dict(unbound=True, priority=9, tags=[*obj.tags, _POST_TAG],
                                       settings=settings))
        return obj


def widget_post_process(auto_exposure=True, *, enabled=True):
    """工具蓝图入口。enabled 是导播台保存的开关，新建地图时本次请求优先。"""
    from ..maps import _widget_policy
    _boolean(auto_exposure)
    _boolean(enabled)
    world = _world()
    if world is None:
        return None
    mode = _widget_policy(world, auto_exposure if enabled else None)
    if mode is None:
        return None
    existing = post_process()
    if existing is not None:
        return existing.target
    return create_post_process(mode)


def create_sky():
    from .environment import environment
    if environment().mode != 'none':
        raise ValueError('场景已有环境光或天空，请先明确处理原有环境')
    cls = unreal.load_class(None, _SKY_CLASS)
    if cls is None:
        raise RuntimeError(f'无法加载 {_SKY_CLASS}')
    language = unreal.InternationalizationLibrary.get_current_language()
    with _spawn(cls, 'MC天空' if language.startswith('zh') else 'MC Sky', 0) as obj:
        return obj
