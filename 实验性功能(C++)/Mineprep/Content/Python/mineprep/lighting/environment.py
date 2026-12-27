"""Read the active sky setup and edit standalone native environment actors."""
from math import atan2, degrees, hypot

from ..utils import unreal
from . import _Field, _Settings, _boolean, _color, _number, _positive_or_zero, _unique, sky
from .lights import light
from .subject import _viewpoint


class _EnvironmentActor(_Settings):
    def _source(self):
        self._check()
        return self.target.root_component

    def _apply(self, source, changes):
        with self._edit((source,)):
            source.set_editor_properties(changes)


class Fog(_EnvironmentActor):
    density = _Field('fog_density', _positive_or_zero)
    height_falloff = _Field('fog_height_falloff', _positive_or_zero)
    start_distance = _Field('start_distance', _positive_or_zero)
    color = _Field('fog_inscattering_luminance', _color)
    volumetric = _Field('enable_volumetric_fog', _boolean)
    volumetric_end = _Field('volumetric_fog_distance', _positive_or_zero)
    volumetric_anisotropy = _Field('volumetric_fog_scattering_distribution')


class Cloud(_EnvironmentActor):
    visible = _Field('visible', _boolean)


class Atmosphere(_EnvironmentActor):
    sky_luminance_factor = _Field('sky_luminance_factor', _color)


def _sun_rotation(azimuth, elevation, camera=None, target=None):
    azimuth, elevation = _number(azimuth), _number(elevation)
    if not -90 <= elevation <= 90:
        raise ValueError('elevation 范围为 [-90, 90] 度')
    if target is not None:
        dx, dy = camera[0] - target[0], camera[1] - target[1]
        if hypot(dx, dy) < 1e-4:
            raise ValueError('相机和目标需要水平间距')
        azimuth = degrees(atan2(dy, dx)) - azimuth
    # UE +X follows the incident rays, opposite to the direction toward the sun.
    return -elevation, azimuth % 360 - 180


def _root_yaw(root_yaw, forward, ray_yaw):
    x, y, _ = forward
    if hypot(x, y) < .001:
        raise ValueError('太阳接近天顶或天底，请先调整 hour')
    return (root_yaw + ray_yaw - degrees(atan2(y, x)) + 180) % 360 - 180


class Environment:
    def __init__(self, actors):
        self.mc = sky()
        suns = [a for a in actors if isinstance(a, unreal.DirectionalLight)]
        primary = [a for a in suns if a.light_component.atmosphere_sun_light
                   and a.light_component.atmosphere_sun_light_index == 0]
        self._suns = primary or [a for a in suns if not a.light_component.atmosphere_sun_light]
        self._skies = [a for a in actors if isinstance(a, unreal.SkyLight)]
        self._fog = [a for a in actors if isinstance(a, unreal.ExponentialHeightFog)]
        self._atmospheres = [a for a in actors if isinstance(a, unreal.SkyAtmosphere)]
        self._clouds = [a for a in actors if isinstance(a, unreal.VolumetricCloud)]
        native = bool(suns or self._skies or self._fog or self._atmospheres or self._clouds)
        if self.mc:
            self.mode = 'mixed' if native else 'mc'
        else:
            self.mode = 'native' if native else 'none'

    @property
    def sun(self):
        return light(_unique(self._suns, '原生太阳')) if self._suns else None

    @property
    def skylight(self):
        return light(_unique(self._skies, '原生天空光')) if self._skies else None

    @property
    def fog(self):
        return Fog(_unique(self._fog, '高度雾')) if self._fog else None

    @property
    def atmosphere(self):
        return Atmosphere(_unique(self._atmospheres, '天空大气')) if self._atmospheres else None

    @property
    def cloud(self):
        return Cloud(_unique(self._clouds, '体积云')) if self._clouds else None

    def aim_sun(self, azimuth, elevation=None, *, target=None, camera=None):
        """按世界或镜头方位设置太阳。MC天空用时间控制高度，只转 SunRoot 本地 Z。"""
        if self.mode == 'mixed':
            raise ValueError('混合环境请明确指定灯或 MC天空')
        if camera is not None and target is None:
            raise ValueError('相对机位设置太阳需要指定 target')
        view = _viewpoint(camera) if target is not None else None
        point = _viewpoint(target) if target is not None else None
        if self.mc:
            if elevation is not None:
                raise ValueError('MC天空请用 env.mc.hour 控制高度，省略 elevation')
            _, yaw = _sun_rotation(azimuth, 0, view, point)
            actor = self.mc._source()
            root = actor.sun_root_component
            if root.get_up_vector().z < .999999:
                raise ValueError('SunRoot 或父级有倾斜，不能只靠本地 Z 对齐')
            direction = actor.sun_component.get_forward_vector()
            if direction.z == 0 and actor.moon_component.get_forward_vector().z == 0:
                raise ValueError('请等待 DaySequence 完成日月求值')
            self.mc.sun_yaw = _root_yaw(self.mc.sun_yaw, direction.to_tuple(), yaw)
            return self.mc
        sun = self.sun
        if sun is None:
            raise ValueError('没有独立的太阳定向光')
        if elevation is None:
            elevation = -sun.target.get_actor_rotation().pitch
        pitch, yaw = _sun_rotation(azimuth, elevation, view, point)
        with sun._edit((sun._source(),)):
            if not sun.target.set_actor_rotation(unreal.Rotator(pitch=pitch, yaw=yaw, roll=0), True):
                raise RuntimeError('未能旋转太阳，请检查灯光移动性')
        return sun


def environment():
    """查找 MC天空与独立环境 Actor，无创建或自动捕获。"""
    return Environment(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors())
