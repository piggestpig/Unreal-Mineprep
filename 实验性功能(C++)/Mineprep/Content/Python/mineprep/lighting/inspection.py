"""Read editor lighting sources without creating assets or evaluating a render."""
from collections import Counter
from math import cos, hypot, inf, isclose, radians

from ..utils import unreal
from . import _CLOUDS, _POST_TAG, _EnumField, _sky_class, _override, PostProcess, Sky
from .lights import _linear_color


def _overrides(settings, details=True):
    overrides = {}
    fields = ('exposure_mode', 'physical_exposure', 'exposure_bias', 'min_ev100', 'max_ev100')
    if details:
        fields += ('mega_lights', 'mega_lights_front_layer_translucency', 'saturation', 'contrast',
                   'shadow_gain', 'expand_gamut', 'blue_correction', 'tone_curve_amount',
                   'bloom_intensity', 'bloom_threshold', 'lumen_skylight_leaking', 'lumen_ray_lighting')
        blends = settings.weighted_blendables.array
        if blends:
            overrides['blendables'] = [dict(object=b.object.get_path_name() if b.object else None,
                                            weight=b.weight) for b in blends]
    for key in fields:
        field = PostProcess._field(key)
        prop = field.prop
        if settings.get_editor_property(_override(prop)):
            value = settings.get_editor_property(prop)
            if isinstance(field, _EnumField):
                value = field.read(value)
            elif isinstance(value, unreal.Vector4):
                value = list(value.to_tuple())
            overrides[key] = value
    return overrides


def _post(obj, owner, details=True):
    return dict(owner, enabled=obj.get_editor_property('enabled'),
                unbound=obj.get_editor_property('unbound'),
                priority=obj.get_editor_property('priority'),
                blend_weight=obj.get_editor_property('blend_weight'),
                **_overrides(obj.get_editor_property('settings'), details))


def _volume(a, details=True):
    return _post(a, dict(actor=a.get_actor_label(), path=a.get_path_name(),
                         mineprep=a.actor_has_tag(_POST_TAG)), details)


def _pilot_camera(pilot):
    if pilot:
        for c in pilot.get_components_by_class(unreal.CameraComponent):
            if c.is_active():
                return dict(actor=pilot.get_actor_label(), blend_weight=c.post_process_blend_weight,
                            **_overrides(c.post_process_settings))
    return None


def _auto_exposure(volumes, camera, enabled, *, project_manual=False, method_override=-1):
    """Estimate from explicit settings only. Unknown local blends must stay unknown."""
    fields = ('exposure_mode', 'min_ev100', 'max_ev100')
    values = {}
    sources = {}
    priorities = {}
    layers = list(reversed(volumes))
    if camera:
        layers.append(camera)
    for row in layers:
        if not row.get('enabled', True) or row['blend_weight'] <= 0:
            continue
        for field in fields:
            if field not in row:
                continue
            priority = row.get('priority', inf)
            uncertain = (not row.get('unbound', True) or row['blend_weight'] < 1
                         or priorities.get(field) == priority)
            values[field] = None if uncertain else row[field]
            sources[field] = row['actor']
            priorities[field] = priority
    mode = values.get('exposure_mode', 'manual' if project_manual else 'project')
    source = sources.get('exposure_mode', 'project')
    if method_override in (1, 2, 3):
        mode = {1: 'histogram', 2: 'basic', 3: 'manual'}[method_override]
        source = 'r.EyeAdaptation.MethodOverride'
        values['exposure_mode'] = mode
    if mode == 'manual':
        return False, source
    if None in values.values():
        return None, None
    if 'min_ev100' in values and 'max_ev100' in values:
        adapting = values['min_ev100'] < values['max_ev100']
        if not adapting or source == 'project':
            source = sources['max_ev100'] if sources['min_ev100'] == sources['max_ev100'] else 'mixed'
        return adapting, source
    if 'min_ev100' in values or 'max_ev100' in values:
        return None, None
    return enabled, source if enabled else 'project'


def _summary(volumes, sky_count, camera):
    tagged = [v for v in volumes if v['mineprep']]
    warnings = []
    for name, count in (('MC天空', sky_count), (_POST_TAG, len(tagged))):
        if count > 1:
            warnings.append(f'{name}: {count} matches, specify an explicit actor')
    if len(tagged) == 1:
        for other in volumes:
            if (other['enabled'] and other['unbound'] and other['blend_weight'] > 0
                    and other['priority'] > tagged[0]['priority'] and 'exposure_mode' in other):
                warnings.append(f"{other['actor']} overrides exposure mode above {tagged[0]['actor']}")
                break
    get = unreal.SystemLibrary.get_console_variable_int_value
    enabled = bool(get('r.DefaultFeature.AutoExposure'))
    auto, source = _auto_exposure(volumes, camera, enabled,
                                  project_manual=enabled and get('r.DefaultFeature.AutoExposure.Method') == 2,
                                  method_override=get('r.EyeAdaptation.MethodOverride'))
    return dict(mc_sky_count=sky_count, post_process_volumes=len(volumes),
                mineprep_volumes=len(tagged), auto_exposure=auto, exposure_source=source,
                warnings=warnings)


def summary(actors, pilot=None):
    """No per-actor lighting component traversal on initial connection."""
    cls = _sky_class()
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    skies = unreal.GameplayStatics.get_all_actors_of_class(world, cls) if world and cls else ()
    volumes = [_volume(a, False) for a in actors if isinstance(a, unreal.PostProcessVolume)]
    volumes.sort(key=lambda v: v['priority'], reverse=True)
    return _summary(volumes, len(skies), _pilot_camera(pilot))


def _sky_values(a, warnings):
    sky = Sky(a)
    entry = dict(actor=a.get_actor_label(), path=a.get_path_name(), hour=sky.hour, day=sky.day,
                 sun_yaw=sky.sun_yaw, sun_moon_size=sky.sun_moon_size,
                 horizon_threshold=sky.horizon_threshold, cloud_mode=sky.cloud_mode,
                 sun_bloom=list(sky.sun_bloom.to_tuple()), moon_bloom=list(sky.moon_bloom.to_tuple()),
                 fog_screen_space_scattering=sky.fog_screen_space_scattering)
    def compare(field, actual):
        if not isclose(entry[field], actual, rel_tol=1e-5, abs_tol=1e-5):
            warnings.append(f"{entry['actor']}.{field}: configured {entry[field]:g}, component {actual:g}")

    for prefix, component in (('sun', a.sun_component), ('moon', a.moon_component),
                              ('skylight', a.sky_light_component)):
        pairs = [('intensity', 'intensity'), ('indirect', 'indirect_lighting_intensity'),
                 ('scattering', 'volumetric_scattering_intensity')]
        if prefix != 'skylight':
            pairs.append(('angle', 'light_source_angle'))
            # 更新天空参数 compares the light's forward Z with 日月落山隐藏高度.
            expected = component.get_forward_vector().z <= entry['horizon_threshold']
            if component.cast_shadows != expected:
                warnings.append(f"{entry['actor']}.{component.get_name()}.cast_shadows differs from "
                                "horizon threshold, recheck after sky update")
        for suffix, prop in pairs:
            field = prefix + '_' + suffix
            entry[field] = getattr(sky, field)
            compare(field, component.get_editor_property(prop))
    fog = a.exponential_height_fog_component
    for field, prop in (('fog_density', 'fog_density'), ('fog_height_falloff', 'fog_height_falloff'),
                        ('volumetric_fog_start', 'volumetric_fog_start_distance'),
                        ('volumetric_fog_end', 'volumetric_fog_distance'),
                        ('volumetric_fog_fade', 'volumetric_fog_near_fade_in_distance'),
                        ('volumetric_fog_anisotropy', 'volumetric_fog_scattering_distribution')):
        entry[field] = getattr(sky, field)
        compare(field, fog.get_editor_property(prop))
    entry['fog_color'] = list(sky.fog_color.to_tuple())
    if entry['fog_color'] != list(fog.get_editor_property('fog_inscattering_luminance').to_tuple()):
        warnings.append(f"{entry['actor']}.fog_color differs from component")
    return entry


def _warnings(counts, priorities, external_sun):
    warnings = []
    if priorities and len(priorities[max(priorities)]) > 1:
        highest = max(priorities)
        names = priorities[highest]
        warnings.append(f'{len(names)} directional lights share highest ForwardShadingPriority '
                        f'{highest}: ' + ', '.join(names[:6]))
    if counts['mc_skies'] and external_sun:
        warnings.append('MC天空 and a separate atmosphere sun are both present')
    if counts['skylights_active'] > 1:
        warnings.append('Multiple visible SkyLight components')
    return warnings


def _light_values(c):
    return dict(actor_hidden_in_game=c.get_owner().get_editor_property('hidden'),
                component_hidden_in_game=c.get_editor_property('hidden_in_game'),
                indirect=c.get_editor_property('indirect_lighting_intensity'),
                scattering=c.get_editor_property('volumetric_scattering_intensity'))


def _shadow_values(c):
    return dict(allow_mega_lights=c.get_editor_property('allow_mega_lights'),
                shadow_method=c.get_editor_property('mega_lights_shadow_method').name.lower(),
                ray_traced_shadows=c.get_editor_property('cast_raytraced_shadow').name.lower())


def _local_values(c):
    data = dict(_light_values(c), **_shadow_values(c), type=c.get_class().get_name(), units=c.intensity_units.name.lower(),
                specular_scale=c.specular_scale,
                location=list(c.get_world_location().to_tuple()), attenuation_radius=c.attenuation_radius,
                color=list(_linear_color(c).to_tuple()[:3]))
    if c.use_temperature:
        data['temperature'] = c.temperature
    if isinstance(c, (unreal.RectLightComponent, unreal.SpotLightComponent)):
        rot = c.get_world_rotation()
        data.update(pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll, direction=list(c.get_forward_vector().to_tuple()))
    if isinstance(c, unreal.RectLightComponent):
        data.update(width=c.source_width, height=c.source_height, barn_door_angle=c.barn_door_angle,
                    barn_door_length=c.barn_door_length)
    elif isinstance(c, unreal.PointLightComponent):
        data.update(source_radius=c.source_radius, source_length=c.source_length)
        if isinstance(c, unreal.SpotLightComponent):
            data.update(inner_cone=c.inner_cone_angle, outer_cone=c.outer_cone_angle)
    return data


def _director(a):
    volume = a.get_editor_property('Mineprep后期处理体积')
    choices = a.get_editor_property('画质预设选项')
    return dict(actor=a.get_actor_label(), volume=volume.get_actor_label() if unreal.SystemLibrary.is_valid(volume) else None,
                render_quality=a.get_editor_property('使用渲染画质'),
                dlss_fsr=a.get_editor_property('DLSS/FSR'),
                presets={str(k.get_display_name()): str(v.get_display_name()) for k, v in choices.items()})


def collect(actors, *, limit=None, pilot=None):
    """Bound the snapshot, but check conflicts across all actors, including BP components."""
    groups = {key: [] for key in ('mc_skies', 'directional_lights', 'skylights', 'local_lights',
                                  'fog', 'atmospheres', 'clouds', 'volumes', 'post_components')}
    counts = Counter(dict.fromkeys((*groups, 'skylights_active', 'local_lights_active', 'mineprep_volumes'), 0))
    priorities = {}
    warnings = []
    sky_cls = _sky_class()
    director_cls = unreal.find_object(None, '/Game/Mineprep/MC_Blueprint/Core/MC导播台.MC导播台_C', unreal.Class)
    mc_classes = {}
    external_sun = False
    pilot_camera = _pilot_camera(pilot)
    directors = []
    inactive = []

    def add(key, row):
        counts[key] += 1
        if limit is None or len(groups[key]) < limit:
            groups[key].append(row)

    for a in actors:
        cls = a.get_class()
        if director_cls is not None and cls == director_cls:
            try:
                directors.append(_director(a))
            except Exception as exc:
                # A separately updated director Blueprint should not break the whole report.
                warnings.append(f'{a.get_actor_label()} quality settings unavailable: {exc}')
        if cls not in mc_classes:
            mc_classes[cls] = sky_cls is not None and unreal.MathLibrary.class_is_child_of(cls, sky_cls)
        is_mc = mc_classes[cls]
        if is_mc:
            sky = _sky_values(a, warnings)
            add('mc_skies', sky)
        if isinstance(a, unreal.PostProcessVolume):
            volume = _volume(a)
            counts['volumes'] += 1
            groups['volumes'].append(volume)
            if volume['mineprep']:
                counts['mineprep_volumes'] += 1
        for c in a.get_components_by_class(unreal.SceneComponent):
            mc_cloud = is_mc and c.get_name() in _CLOUDS.values()
            if not mc_cloud and not isinstance(c, (unreal.LightComponentBase, unreal.ExponentialHeightFogComponent,
                                                   unreal.SkyAtmosphereComponent, unreal.VolumetricCloudComponent,
                                                   unreal.PostProcessComponent)):
                continue
            visible = c.is_visible() and not a.is_hidden_ed()
            row = dict(actor=a.get_actor_label(), component=c.get_name(), visible=visible)
            if limit is None:
                row['path'] = c.get_path_name()
            if isinstance(c, unreal.PostProcessComponent):
                add('post_components', _post(c, row))
            elif isinstance(c, unreal.ExponentialHeightFogComponent):
                add('fog', dict(row, density=c.get_editor_property('fog_density'),
                                height_falloff=c.get_editor_property('fog_height_falloff'),
                                start_distance=c.get_editor_property('start_distance'),
                                volumetric_end=c.get_editor_property('volumetric_fog_distance'),
                                volumetric_anisotropy=c.get_editor_property('volumetric_fog_scattering_distribution'),
                                volumetric=c.get_editor_property('enable_volumetric_fog'),
                                color=list(c.get_editor_property('fog_inscattering_luminance').to_tuple())))
            elif isinstance(c, unreal.SkyAtmosphereComponent):
                add('atmospheres', dict(row, sky_luminance_factor=list(
                    c.get_editor_property('sky_luminance_factor').to_tuple())))
            elif mc_cloud or isinstance(c, unreal.VolumetricCloudComponent):
                if mc_cloud and c.is_visible() != (row['component'] == _CLOUDS.get(sky['cloud_mode'])):
                    warnings.append(f"{sky['actor']}.{row['component']} visibility differs from cloud_mode={sky['cloud_mode']}")
                add('clouds', row)
            else:
                if not isinstance(c, (unreal.DirectionalLightComponent, unreal.SkyLightComponent,
                                      unreal.LocalLightComponent)):
                    continue
                row.update(intensity=c.intensity, cast_shadows=c.cast_shadows,
                           affects_world=c.get_editor_property('affects_world'))
                active = visible and row['affects_world'] and c.intensity > 0
                if isinstance(c, unreal.DirectionalLightComponent):
                    rot = c.get_world_rotation()
                    row.update(_light_values(c), **_shadow_values(c), priority=c.forward_shading_priority, angle=c.light_source_angle,
                               color=list(_linear_color(c).to_tuple()[:3]),
                               temperature=c.temperature if c.use_temperature else None,
                               pitch=rot.pitch, yaw=rot.yaw, atmosphere_sun=c.atmosphere_sun_light,
                               atmosphere_index=c.atmosphere_sun_light_index)
                    if active:
                        priorities.setdefault(row['priority'], []).append(f"{row['actor']}.{row['component']}")
                        external_sun |= not is_mc and row['atmosphere_sun']
                    add('directional_lights', row)
                elif isinstance(c, unreal.SkyLightComponent):
                    counts['skylights_active'] += int(active)
                    add('skylights', dict(row, **_light_values(c), real_time_capture=c.real_time_capture,
                                          color=list(_linear_color(c).to_tuple()[:3])))
                else:
                    if c.intensity_units == unreal.LightUnits.EV:
                        active = visible and row['affects_world']
                    counts['local_lights_active'] += int(active)
                    counts['local_lights'] += 1
                    if limit is None or len(groups['local_lights']) < limit:
                        if active or limit is None:
                            groups['local_lights'].append(dict(row, **_local_values(c)))
                        elif len(inactive) < limit:
                            inactive.append((row, c))

    if limit is not None:
        slots = limit - len(groups['local_lights'])
        groups['local_lights'].extend(dict(row, **_local_values(c)) for row, c in inactive[:slots])
    counts['directors'] = len(directors)
    volumes = groups['volumes']
    volumes.sort(key=lambda v: v['priority'], reverse=True)
    overview = _summary(volumes, counts['mc_skies'], pilot_camera)
    warnings.extend(overview.pop('warnings'))
    if limit is not None:
        groups['volumes'] = groups['volumes'][:limit]
    warnings = _warnings(counts, priorities, external_sun) + warnings
    get = unreal.SystemLibrary.get_console_variable_float_value
    defaults = {n: get(n) for n in ('r.DefaultFeature.AutoExposure', 'r.DefaultFeature.AutoExposure.Method',
                                    'r.DefaultFeature.AutoExposure.Bias', 'r.EyeAdaptation.MethodOverride',
                                    'r.DynamicGlobalIlluminationMethod', 'r.Shadow.Virtual.Enable',
                                    'r.Lumen.HardwareRayTracing', 'r.Lumen.HardwareRayTracing.LightingMode',
                                    'r.MegaLights.ScreenTraces', 'r.RayTracing.Shadows',
                                    'r.MegaLights.Supported', 'r.MegaLights.EnableForProject', 'r.MegaLights.Allowed',
                                    'r.MegaLights.NumSamplesPerPixel', 'r.MegaLights.DownsampleMode',
                                    'r.RayTracing', 'r.Substrate.OpaqueMaterialRoughRefraction',
                                    'r.AntiAliasingMethod', 'r.ScreenPercentage', 't.MaxFPS',
                                    'sg.GlobalIlluminationQuality', 'sg.ShadowQuality', 'sg.PostProcessQuality')}
    if overview['mineprep_volumes'] and any(not d['volume'] for d in directors):
        warnings.append('MC导播台 has no cached Mineprep volume. Check actual quality CVars.')
    if any(v.get('mega_lights') and v['enabled'] and v['blend_weight'] > 0 for v in volumes):
        if not defaults['r.MegaLights.Supported'] or not defaults['r.MegaLights.Allowed']:
            warnings.append('MegaLights requested by a volume but blocked by project or scalability settings')
        if defaults['r.Substrate.OpaqueMaterialRoughRefraction']:
            warnings.append('MegaLights requested with Substrate opaque rough refraction. Check renderer warnings.')
    return dict(overview, **groups, counts=dict(counts), defaults=defaults, pilot_camera=pilot_camera,
                directors=directors[:limit],
                warnings=warnings)


def _at_point(row, point):
    """Geometric test on a single point, independent of the editor/game visibility flags."""
    delta = tuple(p - q for p, q in zip(point, row['location']))
    distance = hypot(*delta)
    reason = None
    if not row['affects_world'] or (row['units'] != 'ev' and row['intensity'] <= 0):
        reason = 'off'
    elif distance >= row['attenuation_radius']:
        reason = 'out_of_range'
    elif distance and 'direction' in row:
        forward = sum(d * n for d, n in zip(delta, row['direction'])) / distance
        if 'outer_cone' in row:
            if forward < cos(radians(row['outer_cone'])) - 1e-6:
                reason = 'outside_cone'
        elif forward <= 0:
            reason = 'behind_rect'
    return dict(path=row['path'], actor=row['actor'], distance=distance, excluded=reason,
                editor_visible=row['visible'],
                hidden_in_game=row['actor_hidden_in_game'] or row['component_hidden_in_game'])


def _sequence_report(sequence):
    if sequence is True:
        sequence = unreal.LevelSequenceEditorBlueprintLibrary.get_focused_level_sequence()
        if sequence is None:
            return None
    sequence = getattr(sequence, 'target', sequence)
    if not isinstance(sequence, unreal.LevelSequence):
        raise TypeError('sequence 需要 LevelSequence、序列句柄或 True')
    classes = [t.static_class() for t in (unreal.Light, unreal.LightComponentBase, unreal.PostProcessVolume,
                                         unreal.PostProcessComponent, unreal.CameraComponent)]
    sky = _sky_class()
    if sky:
        classes.append(sky)
    tracks = []
    for binding in sequence.get_bindings():
        cls = binding.get_possessed_object_class()
        if not cls or not any(unreal.MathLibrary.class_is_child_of(cls, c) for c in classes):
            continue
        camera = unreal.MathLibrary.class_is_child_of(cls, unreal.CameraComponent.static_class())
        parent = binding.get_parent()
        for track in binding.get_tracks():
            prop = str(track.get_property_path()) if isinstance(track, unreal.MovieScenePropertyTrack) else ''
            if camera and not prop.startswith('PostProcess'):
                continue
            # Keep track rows flat so an entire inspect() response fits the MCP nesting limit.
            tracks.append(dict(binding=str(binding.get_display_name()), type=cls.get_name(),
                               parent=str(parent.get_display_name()) if parent.is_valid() else None,
                               track=track.get_class().get_name(), property=prop,
                               active_sections=sum(s.is_active() for s in track.get_sections())))
    return dict(path=sequence.get_path_name(), tracks=tracks)


def diagnose(actors, report, target, sequence, hidden_gi):
    from .subject import _resolve, _bounds
    result = {}
    if target is not None:
        obj = _resolve(target)
        point = obj if isinstance(obj, tuple) else _bounds(obj)[0]
        rows = [_at_point(row, point) for row in report['local_lights']]
        rows.sort(key=lambda r: (r['excluded'] is not None, not r['editor_visible'], r['distance']))
        result.update(point=point, local_lights=rows)
    if sequence is not None:
        result['sequence'] = _sequence_report(sequence)
    if hidden_gi:
        result['hidden_gi'] = [
            dict(actor=a.get_actor_label(), path=c.get_path_name(),
                 materials=[m.get_name() if m else None for m in c.get_materials()])
            for a in actors for c in a.get_components_by_class(unreal.MeshComponent)
            if c.get_editor_property('affect_indirect_lighting_while_hidden')
            and c.get_editor_property('affect_dynamic_indirect_lighting')
            and (not c.is_visible() or a.is_hidden_ed() or a.get_editor_property('hidden')
                 or c.get_editor_property('hidden_in_game'))]
    return result
