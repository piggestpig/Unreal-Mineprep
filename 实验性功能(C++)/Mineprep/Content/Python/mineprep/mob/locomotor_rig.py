"""Select a shared locomotor from the target skeleton and configure new tracks."""
from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from zlib import crc32

from .rig_assets import load_control_rig
from .rig_spec import GENERIC_CHANNELS, QUAD_LEGS, RIG_PATHS, SNIFFER_LEGS, SPIDER_LEGS, LOCOMOTOR_TAG

_SUFFIX_RE = re.compile(r'_(?:body|raw|smooth|sharp|segment|2d|3d|extrude\w*|bevel(?:\d+(?:_\d+)?)?)$', re.IGNORECASE)
_PATH_TO_PROFILE = {path: profile for profile, path in RIG_PATHS.items()}
# Only retain paths for the latest attachment frame, never references to UE assets.
_new_layers = {}


# Speed, hover, height tolerance, slope limit, moving roll, idle float, frequency.
_GENERIC_PRESETS = {
    'silverfish': (150, 0, 0, 45, 0, 0, 1.0),
    'endermite': (150, 0, 0, 40, 0, 0, 1.0),
    'blaze': (180, 35, 15, 0, 0, 7, 0.45),
    'breeze': (220, 25, 10, 0, 0, 5, 0.8),
    'bee': (170, 150, 80, 0, 4, 5, 0.85),
    'allay': (210, 130, 60, 0, 5, 9, 0.7),
    'bat': (200, 180, 100, 15, 8, 12, 1.3),
    'ghast': (160, 350, 150, 0, 2, 18, 0.25),
}


def _generic_species(mesh):
    try:
        import unreal
        tag = str(unreal.EditorAssetLibrary.get_metadata_tag(mesh, 'VanillaMobLoader.Name') or '').strip()
    except Exception:
        tag = ''
    name = (tag or mesh.get_name()).strip().lower().replace(' ', '_').removeprefix('skm_')
    while True:
        stripped = _SUFFIX_RE.sub('', name)
        if stripped == name:
            return name
        name = stripped


def _generic_settings(component):
    species = _generic_species(component.get_skeletal_mesh_asset())
    preset = _GENERIC_PRESETS.get(species, (150, 0, 0, 0, 0, 0, 0.6))
    names = ('Speed', 'HoverHeight', 'HeightTolerance', 'MaxPitch', 'Sway', 'Float', 'Frequency')
    # Store the phase on the section so it survives actor renames and MRQ respawns.
    phase = crc32(component.get_path_name().encode()) % 65536 / 256.
    values = {key: spec[1] for key, spec in GENERIC_CHANNELS.items()}
    values.update(zip(names, preset), Phase=phase)
    return values


def _loop_clip_offset(saved_position, play_length, *, reverse=False):
    length = float(play_length)
    pos = float(saved_position) % length
    offset = (length - pos) % length if reverse else pos
    return 0.0 if offset >= length - 1e-4 else offset


def _copy_actor_loop(component, sequence):
    """Sequencer takes over the single-node instance when a layered rig is bound."""
    import unreal
    from mineprep import sequencer_tools as seq

    if component.get_animation_mode() != unreal.AnimationMode.ANIMATION_SINGLE_NODE:
        return
    data = component.get_editor_property('animation_data')
    clip = data.anim_to_play
    if not (isinstance(clip, unreal.AnimSequence) and data.saved_looping and data.saved_playing
            and data.saved_play_rate and clip.get_play_length() > 0):
        return
    reverse = data.saved_play_rate < 0
    offset = _loop_clip_offset(data.saved_position, clip.get_play_length(), reverse=reverse)
    seq.add_skeletal_animation(component, clip, sequence=sequence, start=sequence.get_playback_start(),
                               end=sequence.get_playback_end(), rate=abs(data.saved_play_rate),
                               reverse=reverse, clip_offset=offset)


def _vec3(x, y, z):
    return SimpleNamespace(x=float(x), y=float(y), z=float(z))


def _box_bounds(mn, mx):
    return SimpleNamespace(local_min=_vec3(*mn), local_max=_vec3(*mx))


def _bounds_from_glb(mesh, required_bones=None):
    from mineprep.model import glb_bone_bounds

    try:
        imp = mesh.get_editor_property('asset_import_data')
        sources = imp.extract_filenames() if imp is not None else ()
    except Exception:
        sources = ()
    req = set(required_bones or ())
    for src in sources:
        path = Path(str(src))
        if path.suffix.lower() != '.glb' or not path.is_file():
            continue
        try:
            records = glb_bone_bounds(path, dominant_weight_only=True)
        except Exception:
            continue
        bounds = {
            str(r['bone_name']): _box_bounds(r['local_min'], r['local_max'])
            for r in records
            if r.get('has_bounds')
        }
        if bounds and (not req or req <= bounds.keys()):
            return bounds
    return {}


def _bounds_from_physics_asset(mesh, required_bones=None):
    import unreal

    try:
        pa = mesh.get_editor_property('physics_asset')
    except Exception:
        pa = None
    if pa is None:
        return {}
    disabled = getattr(unreal.BodyCollisionResponse, 'BODY_COLLISION_DISABLED', None)
    bounds = {}
    for obj in unreal.ObjectIterator():
        if obj.get_outer() != pa or obj.get_class().get_name() != 'SkeletalBodySetup':
            continue
        try:
            if disabled is not None and obj.get_editor_property('collision_reponse') == disabled:
                continue
        except Exception:
            pass
        bone_name = str(obj.get_editor_property('bone_name'))
        agg = obj.get_editor_property('agg_geom')
        pts = []
        for box in agg.get_editor_property('box_elems'):
            hx = float(box.get_editor_property('x')) * 0.5
            hy = float(box.get_editor_property('y')) * 0.5
            hz = float(box.get_editor_property('z')) * 0.5
            center = box.get_editor_property('center')
            quat = box.get_editor_property('rotation').quaternion()
            for sx in (-hx, hx):
                for sy in (-hy, hy):
                    for sz in (-hz, hz):
                        p = quat.rotate_vector(unreal.Vector(sx, sy, sz)) + center
                        pts.append((float(p.x), float(p.y), float(p.z)))
        for cap in agg.get_editor_property('sphyl_elems'):
            r = float(cap.get_editor_property('radius'))
            hl = float(cap.get_editor_property('length')) * 0.5 + r
            center = cap.get_editor_property('center')
            quat = cap.get_editor_property('rotation').quaternion()
            for sx in (-r, r):
                for sy in (-r, r):
                    for sz in (-hl, hl):
                        p = quat.rotate_vector(unreal.Vector(sx, sy, sz)) + center
                        pts.append((float(p.x), float(p.y), float(p.z)))
        for sph in agg.get_editor_property('sphere_elems'):
            r = float(sph.get_editor_property('radius'))
            center = sph.get_editor_property('center')
            pts.extend((
                (float(center.x) - r, float(center.y) - r, float(center.z) - r),
                (float(center.x) + r, float(center.y) + r, float(center.z) + r),
            ))
        if pts:
            bounds[bone_name] = _box_bounds(
                (min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts)),
                (max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts)),
            )
    req = set(required_bones or ())
    return bounds if bounds and (not req or req <= bounds.keys()) else {}


def _bone_local_bounds(mesh, required_bones=None):
    """Query per-bone local bounds: optional C++ -> linked GLB -> PhysicsAsset."""
    import unreal

    if mesh is None:
        return {}
    get_bounds = getattr(getattr(unreal, 'mineprep', None), 'get_bone_local_bounds', None)
    if get_bounds is not None:
        try:
            raw, err = get_bounds(mesh)
            if not err and raw:
                return {str(b.bone_name): b for b in raw if b.has_bounds}
        except Exception:
            pass
    return _bounds_from_glb(mesh, required_bones) or _bounds_from_physics_asset(mesh, required_bones)


def _quad_settings(mesh_name, style, bounds):
    name = mesh_name.lower()
    values = dict(Lively=float(style == 'mojang'))
    if 'horse' in name:
        values.update(Stride=1.08, Nod=1.35)
    if 'wolf' in name:
        values.update(Speed=1.15, Nod=0.55)
    if 'creeper' in name:
        values.update(Stride=0.82, Sway=0.35)
    if all(n in bounds for n in QUAD_LEGS):
        front, hind = bounds['left_front_leg'], bounds['left_hind_leg']
        values.update(FrontDepth=(front.local_max.x - front.local_min.x) / 2,
                      FrontOffset=(front.local_max.x + front.local_min.x) / 2,
                      HindDepth=(hind.local_max.x - hind.local_min.x) / 2,
                      HindOffset=(hind.local_max.x + hind.local_min.x) / 2,
                      HalfWidth=(front.local_max.y - front.local_min.y) / 2,
                      Inset=(front.local_max.y + front.local_min.y) / 2)
    return values


def _settings(mesh_name, style, bounds, hip_z):
    values = {'Lively': float(style == 'mojang')}
    name = mesh_name.lower()
    if any(s in name for s in ('zombie', 'husk', 'drowned')):
        values.update(Reach=0.92, Swing=0.18)
    if 'enderman' in name:
        values.update(SoleDepth=6.25, SoleDrop=6.25, Swing=0.58)
    # Rigid legs have one bone from hip to sole. Smooth calf bounds include clothing.
    if 'left_shin' not in bounds and 'left_leg' in bounds:
        leg = bounds['left_leg']
        values['SoleDepth'] = max(abs(leg.local_min.x), abs(leg.local_max.x))
        values['SoleDrop'] = -leg.local_min.z - hip_z
    return values


def _profile(reference):
    if all(n in reference for n in SNIFFER_LEGS) and {
            'root', 'bone', 'body', 'head', 'left_ear', 'right_ear', 'nose'} <= reference.keys():
        return 'sniffer'
    if all(n in reference for n in SPIDER_LEGS) and {'root', 'body0', 'body1', 'head'} <= reference.keys():
        return 'spider'
    if all(n in reference for n in QUAD_LEGS):
        if not {'root', 'body', 'head'} <= reference.keys() or any(
                n.endswith(('_shin', '_mid_leg', '_middle_front_leg')) for n in reference):
            raise ValueError('四足运动绑定需要四条刚性腿')
        return 'quadruped'
    if {'root', 'pelvis', 'body', 'left_leg', 'right_leg'} <= reference.keys():
        return 'biped'
    if 'root' in reference:
        return 'generic'
    raise ValueError('运动绑定需要带 root 骨骼的主身体组件')


def _is_detached_head(component):
    return component.get_name() == 'Head' and str(component.get_attach_socket_name()) == 'head'


def _resolve_body_skm(target):
    import unreal
    from mineprep.rig import _resolve_skm
    from mineprep.sequencer_tools import _unwrap_target

    raw = _unwrap_target(target)
    if isinstance(raw, unreal.Actor):
        skms = [c for c in raw.get_components_by_class(unreal.SkeletalMeshComponent)
                if c and not _is_detached_head(c)]
        component = next((c for c in skms if c.get_skeletal_mesh_asset()), None) or (skms[0] if skms else _resolve_skm(raw))
    else:
        component = _resolve_skm(raw)
    if not component.get_skeletal_mesh_asset() or _is_detached_head(component):
        raise ValueError('请选择生物的主身体骨骼网格体')
    return component


def _active_locomotors(sequence, component, start=None, end=None):
    """Return active locomotor tracks on `component` (including layered Generic)."""
    import unreal
    from . import body_rig
    from mineprep import sequencer_tools as seq

    if sequence is None:
        return []
    bindings = [seq._find_binding_for_object(sequence, obj) for obj in (component, component.get_owner())]
    bound = {t.get_path_name() for b in bindings if b for t in b.get_tracks()}
    if not bound:
        return []
    lo = sequence.get_playback_start() if start is None else start
    hi = sequence.get_playback_end() if end is None else end
    span = body_rig._boundary_tick(sequence, lo), body_rig._boundary_tick(sequence, hi)
    lib = unreal.ControlRigSequencerLibrary
    found = []
    for proxy in lib.get_control_rigs(sequence):
        track, instance = proxy.track, proxy.control_rig
        if not track or not instance or track.get_path_name() not in bound:
            continue
        sections = body_rig._active_sections(track, *span)
        if not sections:
            continue
        pkg = body_rig._asset_of(instance).split('.')[0]
        blueprint = unreal.load_asset(pkg) if not isinstance(instance, unreal.FKControlRig) else None
        if (isinstance(blueprint, unreal.ControlRigBlueprint)
                and unreal.EditorAssetLibrary.get_metadata_tag(blueprint, LOCOMOTOR_TAG)):
            found.append({
                'track': track,
                'instance': instance,
                'sections': sections,
                'asset_path': pkg,
                'profile': _PATH_TO_PROFILE.get(pkg, 'generic' if lib.is_layered_control_rig(instance) else 'biped'),
                'layered': bool(lib.is_layered_control_rig(instance)),
                'display_name': str(track.get_display_name()),
            })
    return found


def _other_locomotor(sequence, component, asset_path, start, end):
    """Find any other active locomotor track on this component, including layered Generic."""
    for item in _active_locomotors(sequence, component, start, end):
        if item['asset_path'] != asset_path:
            return item['track']
    return None


def _channel_default(section, name):
    for channel in section.get_all_channels():
        if str(channel.channel_name) == name:
            try:
                return channel.get_default()
            except Exception:
                return None
    return None


def _update_section_defaults(section, updates):
    changed = False
    for channel in section.get_all_channels():
        name = str(channel.channel_name)
        if name not in updates or channel.get_keys():
            continue
        if not changed:
            section.modify()
            changed = True
        channel.set_default(updates[name])
    return changed


def describe_locomotor_rig(target):
    """Inspect a creature's auto-detected locomotor profile, generic preset, and active track state."""
    from . import body_rig
    from mineprep import sequencer_tools as seq
    from mineprep.rig import describe_skeleton

    component = _resolve_body_skm(target)
    reference = describe_skeleton(component)
    profile = _profile(reference)
    mesh = component.get_skeletal_mesh_asset()
    species = _generic_species(mesh) if mesh else ''
    try:
        body_rig.describe_body_rig(component)
        has_body_rig = True
    except Exception:
        has_body_rig = False

    active = None
    try:
        sequence = seq.resolve_sequence()
    except Exception:
        sequence = None
    items = _active_locomotors(sequence, component) if sequence is not None else []
    if items:
        cur = items[0]
        sec = cur['sections'][0]
        terrain_val = _channel_default(sec, 'Terrain')
        lively_val = _channel_default(sec, 'Lively')
        active = {
            'profile': cur['profile'],
            'layered': cur['layered'],
            'asset_path': cur['asset_path'],
            'display_name': cur['display_name'],
            'terrain': bool(terrain_val) if terrain_val is not None else cur['layered'],
            'style': ('vanilla' if (lively_val is not None and float(lively_val) < 0.5) else 'mojang'),
        }

    return {
        'profile': profile,
        'asset_path': RIG_PATHS[profile],
        'species': species,
        'generic_preset': species if species in _GENERIC_PRESETS else None,
        'default_terrain': profile == 'generic',
        'has_body_rig': has_body_rig,
        'active': active,
    }


def add_locomotor_rig(target, *, style=None, terrain=None, generic=False, from_ui=False):
    """Select the walk by skeleton. Reusing a track preserves edits.

    When `from_ui=True` (Blueprint Details button / panel entry), holding Shift forces
    layered `generic=True` mode and errors are surfaced via `mineprep.warn` returning `None`.
    """
    import unreal
    from . import body_rig
    from mineprep import sequencer_tools as seq
    from mineprep.rig import Rig, describe_skeleton

    def _fail(exc):
        if from_ui:
            body_rig._warn(str(exc))
            return None
        raise exc

    resolved_style = 'mojang' if style is None else style
    if resolved_style not in ('mojang', 'vanilla'):
        return _fail(ValueError("style 须为 'mojang' 或 'vanilla'"))
    try:
        sequence = seq._get_active_sequence()
    except Exception as exc:
        return _fail(RuntimeError('请先打开一个 Level Sequence 再挂载运动绑定') if from_ui else exc)
    try:
        component = _resolve_body_skm(target)
        reference = describe_skeleton(component)
        use_generic = bool(generic) or (bool(from_ui) and body_rig._is_shift_held())
        profile = 'generic' if use_generic else _profile(reference)
        layered = profile == 'generic'
        if layered and 'root' not in reference:
            raise ValueError('通用运动绑定需要 root 骨骼')
        path = RIG_PATHS[profile]
        start, end = sequence.get_playback_start(), sequence.get_playback_end()
        other = _other_locomotor(sequence, component, path, start, end)
        if other is not None:
            raise ValueError(f'已有运动绑定 {other.get_display_name()}，请先移除或停用后再切换')
        _, track, source, faces = body_rig._tracks(sequence, component, path, start, end)
    except (ValueError, RuntimeError) as exc:
        return _fail(exc)

    if track:
        rig = Rig(component, path, track=track)
        updates = {}
        if terrain is not None:
            updates['Terrain'] = bool(terrain)
        if style is not None and not layered:
            updates['Lively'] = float(resolved_style == 'mojang')
        if updates and rig.sections():
            with unreal.ScopedEditorTransaction('Update Mineprep Locomotor'):
                if _update_section_defaults(rig.sections()[0], updates):
                    seq._refresh_sequencer()
        return rig
    if source and not layered:
        msg = (
            '已有身体动画，无法直接挂载专用运动绑定；请先停用源轨，或按住 Shift 点击改用通用分层模式'
            if from_ui else
            '已有身体动画，请先停用源轨或在空序列中添加运动绑定'
        )
        return _fail(ValueError(msg))
    if layered:
        values = _generic_settings(component)
    elif profile in ('spider', 'sniffer'):
        values = {'Lively': float(resolved_style == 'mojang')}
    else:
        mesh = component.get_skeletal_mesh_asset()
        required = QUAD_LEGS if profile == 'quadruped' else (('left_leg',) if 'left_shin' not in reference else ())
        bounds = _bone_local_bounds(mesh, required)
        values = (_quad_settings(mesh.get_name(), resolved_style, bounds) if profile == 'quadruped' else
                  _settings(mesh.get_name(), resolved_style, bounds, reference['pelvis']['local'].translation.z))
    try:
        asset = load_control_rig(path)
        if terrain is None:
            terrain = layered
        if terrain:
            if not any(str(k.name) == 'Terrain' for k in asset.get_hierarchy().get_all_keys()):
                raise ValueError(f'请更新内置运动绑定资源：{path}')
            values['Terrain'] = True
    except (ValueError, RuntimeError) as exc:
        return _fail(exc)
    with unreal.ScopedEditorTransaction('Add Mineprep Locomotor'):
        if layered and not source:
            _copy_actor_loop(component, sequence)
        rig = Rig(component, asset, layered=layered)
        section = rig.sections()[0]
        section.modify()
        for channel in section.get_all_channels():
            name = str(channel.channel_name)
            if name in values:
                channel.set_default(values[name])
        body_rig._priorities(rig, source, faces)
        seq._refresh_sequencer()
        if layered:
            frame = unreal.SystemLibrary.get_frame_count()
            if frame not in _new_layers:
                _new_layers.clear()
            _new_layers.setdefault(frame, set()).add(section.get_path_name())
    return rig


def _collect_live_spans(track, sequence):
    """Return merged active section tick spans `(lo, hi)` on `track`."""
    from . import body_rig

    if track is None:
        return []
    pb_lo = body_rig._boundary_tick(sequence, sequence.get_playback_start())
    pb_hi = body_rig._boundary_tick(sequence, sequence.get_playback_end())
    raw = []
    for sec in track.get_sections():
        if not sec.is_active():
            continue
        lo, hi = body_rig._section_ticks(sec)
        s_lo = pb_lo if lo is None else lo
        s_hi = pb_hi if hi is None else hi
        if s_lo < s_hi:
            raw.append((s_lo, s_hi))
    if not raw:
        return []
    raw.sort()
    merged = [raw[0]]
    for s_lo, s_hi in raw[1:]:
        p_lo, p_hi = merged[-1]
        if s_lo <= p_hi:
            merged[-1] = (p_lo, max(p_hi, s_hi))
        else:
            merged.append((s_lo, s_hi))
    return merged


def _spans_to_mask_keys(spans):
    if not spans:
        return {}
    keys = {spans[0][0] - 1: False}
    for s_lo, s_hi in spans:
        keys[s_lo] = True
        keys[s_hi] = False
    return keys


class _MotionBake:
    """Keep pursuit live while the absolute rig owns the baked root in [start, end)."""

    def __init__(self, sequence, sections, start, end, *, result_track=None):
        import unreal
        from . import body_rig

        if len(sections) != 1:
            raise ValueError('请在一段连续的通用运动绑定内选择烘焙区间')
        self.section = sec = sections[0]
        # force_update cannot initialise a newly attached layer's animation proxy.
        if sec.get_path_name() in _new_layers.get(unreal.SystemLibrary.get_frame_count(), ()):
            raise ValueError('通用运动绑定尚未完成首次求值，请在下一帧再烘焙')
        self.first = sec.get_start_frame() if sec.has_start_frame() else min(sequence.get_playback_start(), start)
        if start < self.first or (sec.has_end_frame() and end > sec.get_end_frame()):
            raise ValueError('烘焙区间超出通用运动绑定范围')
        sec_end = sec.get_end_frame() if sec.has_end_frame() else max(sequence.get_playback_end(), end)
        if self.first + 1 < end:
            self.probe_frame = self.first + 1
        elif self.first + 1 < sec_end and self.first + 1 <= sequence.get_playback_end():
            self.probe_frame = self.first + 1
        else:
            self.probe_frame = None
        self.lo = body_rig._boundary_tick(sequence, start)
        self.hi = body_rig._boundary_tick(sequence, end)
        self.unit = body_rig._ticks()
        self.used_reference = False
        self.reference_gaps = []
        clock = self.channel('SequenceTime')
        if clock.get_num_keys() and not all(key.get_value() for key in clock.get_keys()):
            raise ValueError('烘焙前请清除“锁定序列时间”的开关键，或将其全部设为开启')
        ch = self.channel('BakedMotion')
        keys = sorted((k.get_time(time_unit=self.unit).frame_number.value, k.get_value()) for k in ch.get_keys())
        self.result_track = result_track
        self._original_baked_keys = dict(keys)
        self._original_baked_default = ch.get_default() if ch.has_default() else None
        live = _collect_live_spans(result_track, sequence)
        if any(lo < self.hi and hi > self.lo for lo, hi in live):
            raise ValueError('选区内已有身体或 FK 片段，请先停用或删除对应片段再重烘')
        # Ordinary body edits share this track. Only existing masked portions
        # of surviving sections represent baked motion.
        spans = [(self.lo, self.hi)]
        for lo, hi in live:
            on = keys[0][1] if keys else self._original_baked_default
            for t, value in keys:
                if t >= hi:
                    break
                if on and lo < t:
                    spans.append((lo, t))
                lo, on = max(lo, t), value
            if on:
                spans.append((lo, hi))
        self.output_keys = _spans_to_mask_keys(sorted(spans))

    def _replace_baked_keys(self, key_map, default_val=False):
        import unreal

        self.section.modify()
        ch = self.channel('BakedMotion')
        for key in list(ch.get_keys()):
            ch.remove_key(key)
        if default_val is None:
            ch.remove_default()
        else:
            ch.set_default(bool(default_val))
        for t, value in sorted(key_map.items()):
            ch.add_key(unreal.FrameNumber(t), bool(value), time_unit=self.unit)

    @contextmanager
    def sampling_base(self, sequence, binding, component, animation, reference, end):
        from mineprep import sequencer_tools as seq

        clock = self.channel('SequenceTime')
        original_clock = clock.get_default() if clock.has_default() else None
        muted_results = []
        had_mask = bool(self._original_baked_keys or self._original_baked_default)
        try:
            if self.result_track is not None:
                for sec in self.result_track.get_sections():
                    if sec.is_active():
                        sec.set_is_active(False)
                        muted_results.append(sec)
            if had_mask:
                self._replace_baked_keys({}, False)
            clock.set_default(True)
            seq._refresh_sequencer()
            with self._reference_gaps(sequence, binding, component, animation, reference, end):
                yield
        finally:
            clock = self.channel('SequenceTime')
            if original_clock is None:
                clock.remove_default()
            else:
                clock.set_default(original_clock)
            if had_mask:
                self._replace_baked_keys(self._original_baked_keys, self._original_baked_default)
            for sec in muted_results:
                sec.set_is_active(True)
            seq._refresh_sequencer()

    @contextmanager
    def _reference_gaps(self, sequence, binding, component, animation, reference, end):
        """Sequencer ticks a layer synchronously only where there is a skeletal clip."""
        import unreal
        from mineprep import sequencer_tools as seq
        from mineprep.animation import write_anim_tracks

        gaps = [(self.first, end)]
        for b in (binding, seq._find_binding_for_object(sequence, component.get_owner())):
            for track in b.get_tracks() if b else ():
                if not isinstance(track, unreal.MovieSceneSkeletalAnimationTrack):
                    continue
                for s in track.get_sections():
                    if not s.is_active() or not s.params.animation:
                        continue
                    lo = s.get_start_frame() if s.has_start_frame() else self.first
                    hi = s.get_end_frame() if s.has_end_frame() else end
                    gaps = [(a, b) for x, y in gaps for a, b in ((x, min(y, lo)), (max(x, hi), y)) if a < b]
        if not gaps:
            yield
            return
        self.reference_gaps = gaps
        # Reuse the scratch asset before writing the sampled poses into it.
        write_anim_tracks(animation, reference, {}, 1, save=False)
        track = binding.add_track(unreal.MovieSceneSkeletalAnimationTrack)
        self.used_reference = True
        try:
            for lo, hi in gaps:
                section = track.add_section()
                section.set_range(lo, hi)
                params = section.params
                params.animation = animation
                section.params = params
            seq._refresh_sequencer()
            yield
        finally:
            for section in list(track.get_sections()):
                params = section.params
                params.animation = None
                section.params = params
                track.remove_section(section)
            binding.remove_track(track)
            seq._refresh_sequencer()

    def channel(self, name):
        for ch in self.section.get_all_channels():
            if str(ch.channel_name) == name:
                return ch
        raise ValueError(f'通用运动绑定缺少 {name} 通道，请更新母版并重新挂载')

    def mask_output(self):
        # Commit the repair only after the new section has been written, in its transaction.
        try:
            self._replace_baked_keys(self.output_keys)
        except Exception:
            self._replace_baked_keys(self._original_baked_keys, self._original_baked_default)
            raise


def _dedicated_export_start(sequence, sections, start):
    """Return the start frame to preroll a dedicated locomotor from during native export."""
    pb_start = int(sequence.get_playback_start())
    if len(sections) == 1:
        sec = sections[0]
        first = int(sec.get_start_frame()) if sec.has_start_frame() else min(pb_start, start)
    else:
        first = min(pb_start, start)
    return min(first, start)


def bake_locomotor(target, *, start, end):
    """Bake `[start, end)` from a locomotor track to `CR_MC_Biped`/`Quadruped` or generic `FKControlRig`."""
    import unreal
    from . import body_rig
    from .physics_rig import order_component_tracks, suspend_physics
    from mineprep import sequencer_tools as seq
    from mineprep.rig import Rig, describe_skeleton

    component = _resolve_body_skm(target)
    sequence = seq._get_active_sequence()
    start, end = (seq._resolve_frame(value, sequence) for value in (start, end))
    if start >= end:
        raise ValueError('烘焙区间必须为非空的 [start, end)')
    locomotors = _active_locomotors(sequence, component, start, end)
    if not locomotors:
        raise ValueError('所选区间内没有可烘焙的运动绑定')
    if len(locomotors) > 1:
        raise ValueError('请一次选择一条运动绑定的区间')
    loc = locomotors[0]
    if not loc['layered']:
        body_rig._require_possessable(sequence, seq._find_binding_for_object(sequence, component))
    try:
        body_info = body_rig.describe_body_rig(component)
        supports_body = True
    except ValueError:
        body_info = None
        supports_body = False

    if supports_body:
        _, body_track, _, _ = body_rig._tracks(sequence, component, body_info['asset_path'], start, end)
        motion = _MotionBake(sequence, loc['sections'], start, end, result_track=body_track) if loc['layered'] else None
        export_start = None if loc['layered'] else _dedicated_export_start(sequence, loc['sections'], start)
        return body_rig._bake_body_to_rig(component, start=start, end=end, motion=motion, export_start=export_start)

    reference = describe_skeleton(component)
    binding, _, _, faces = body_rig._tracks(sequence, component, '', start, end)
    if not binding:
        raise ValueError('所选区间内没有可烘焙的运动动画')

    existing_fk = None
    lib = unreal.ControlRigSequencerLibrary
    bound_tracks = {t.get_path_name() for t in binding.get_tracks()}
    for proxy in lib.get_control_rigs(sequence):
        if (proxy.track and proxy.track.get_path_name() in bound_tracks
                and isinstance(proxy.control_rig, unreal.FKControlRig)
                and not lib.is_layered_control_rig(proxy.control_rig)):
            existing_fk = proxy.track
            break
    if existing_fk is not None and body_rig._active_sections(
            existing_fk, body_rig._boundary_tick(sequence, start), body_rig._boundary_tick(sequence, end)):
        raise ValueError('FK 绑定在所选区间已有重叠 Section，请先关闭它或选择其他区间')

    motion = _MotionBake(sequence, loc['sections'], start, end, result_track=existing_fk) if loc['layered'] else None
    export_start = None if loc['layered'] else _dedicated_export_start(sequence, loc['sections'], start)

    temp_path = '/Game/Temp/MineprepLocBake_' + uuid.uuid4().hex[:8]
    animation = seq._create_anim_sequence(
        temp_path, component.get_skeletal_mesh_asset().skeleton, rate=sequence.get_display_rate(),
    )
    if animation is None:
        raise RuntimeError('无法创建临时运动采样资产')
    try:
        with suspend_physics(sequence, component):
            source_offset = body_rig._record(
                sequence, binding, animation, start, end,
                component=component, reference=reference, motion=motion, export_start=export_start,
            )

        ticks = body_rig._ticks()
        frame = unreal.FrameNumber
        count = end - start
        src_start = int(source_offset)
        if int(unreal.AnimationLibrary.get_num_keys(animation)) < src_start + count:
            raise RuntimeError('源动画采样未覆盖所选区间')

        with unreal.ScopedEditorTransaction('Bake Mineprep Locomotor to FK'):
            rig = Rig(component, unreal.FKControlRig, layered=None if existing_fk is not None else False, track=existing_fk)
            section = rig.track.add_section() if existing_fk is not None else rig.sections()[0]
            try:
                section.set_blend_type(unreal.MovieSceneBlendType.ABSOLUTE)
                section.set_start_frame_bounded(False)
                section.set_end_frame_bounded(False)
                tick = lambda index: rig._key_tick(frame(index))
                offset = tick(start) - tick(sequence.get_playback_start())
                if not lib.load_anim_sequence_into_control_rig_section_with_range(
                    section, animation, component, frame(offset), True, frame(src_start), frame(src_start + count - 1),
                    time_unit=ticks, key_reduce=False, interpolation=unreal.MovieSceneKeyInterpolation.LINEAR,
                    reset_controls=True,
                ):
                    raise RuntimeError('无法将采样结果写入 FK 绑定')
                timestamps = [tick(i) for i in range(start, end)]
                for channel in section.get_all_channels():
                    keys = list(channel.get_keys())
                    if len(keys) == count:
                        for key, ts in zip(keys, timestamps, strict=True):
                            if key.get_time(time_unit=ticks).frame_number.value != ts:
                                key.set_time(frame(ts), time_unit=ticks)
                section.set_range(start, end)
                if motion is not None:
                    order_component_tracks(sequence, component)
                    motion.mask_output()
                else:
                    # Dedicated motion evaluates before FK and then Face.
                    target_order = min(100, lib.get_control_rig_priority_order(loc['track']) - 1)
                    if rig.priority != target_order:
                        rig.priority = target_order
                    for face in faces:
                        if lib.get_control_rig_priority_order(face) >= target_order:
                            face.modify()
                            lib.set_control_rig_priority_order(face, target_order - 1)
            except Exception:
                if existing_fk is None:
                    rig.binding.remove_track(rig.track)
                else:
                    rig.track.remove_section(section)
                seq._refresh_sequencer()
                raise

            rig.section = section
            rig.track.set_section_to_key(section)
            seq._refresh_sequencer()
            return rig
    finally:
        body_rig._release_recording(temp_path, motion)
