"""Body controls and scoped Sequencer baking for Mineprep creatures (fixed `CR_MC_Biped` & `CR_MC_Quadruped`)."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import uuid

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from . import rig_spec
from .rig_assets import load_control_rig
from .face.protocol import FACE_RIG_VERSION_TAG
from mineprep import sequencer_tools as seq
from mineprep.rig import Rig, _resolve_skm, describe_skeleton
from mineprep.utils import world

BIPED_RIG_PATH = rig_spec.BIPED_RIG_PATH
QUADRUPED_RIG_PATH = rig_spec.QUADRUPED_RIG_PATH

_BIPED_LIMB_MAP = {spec['name']: spec for spec in rig_spec.BIPED_LIMBS}
_QUADRUPED_LIMB_MAP = {spec['name']: spec for spec in rig_spec.QUADRUPED_LIMBS}
_BODY_BONES = (
    'root', 'pelvis', 'body', 'upper_body', 'neck', 'head_parts', 'head',
    'arms', 'tail', 'tail1', 'tail2', 'real_tail',
)


def _ticks():
    return unreal.MovieSceneTimeUnit.TICK_RESOLUTION


def _warn(msg: str) -> None:
    try:
        import mineprep
        mineprep.warn(msg)
    except Exception:
        if unreal is not None:
            unreal.log_warning(msg)


def _is_ik_mode(mode: str) -> bool:
    return mode in ('ik_1bone', 'ik_2bone', 'ik')


def _describe(target):
    component = _resolve_skm(target)
    if (not component.get_skeletal_mesh_asset()
            or (component.get_name() == 'Head' and str(component.get_attach_socket_name()) == 'head')):
        raise ValueError('请选择生物的主身体骨骼网格体')
    reference = describe_skeleton(component)
    if not {'root', 'pelvis', 'body'} <= reference.keys():
        raise ValueError('身体绑定需要 Mineprep 的 biped 或 quadruped_edit 编辑骨架')
    quadruped = any(name in reference for name in _QUADRUPED_LIMB_MAP)
    limb_map = _QUADRUPED_LIMB_MAP if quadruped else _BIPED_LIMB_MAP
    if not any(name in reference for name in limb_map) and (quadruped or 'arms' not in reference):
        raise ValueError('当前骨骼网格体没有受支持的身体肢体')

    driven = {n for n in _BODY_BONES if n in reference}
    limbs: dict[str, dict] = {}
    for name, spec in limb_map.items():
        upper, lower, tip = spec['bones']
        if upper not in reference:
            limbs[name] = dict(mode='missing', bones=(), kind=spec['kind'], foot_roll=spec['foot_roll'])
            continue
        driven.add(upper)
        valid_lower = lower in reference and reference[lower]['parent'] == upper
        if valid_lower:
            driven.add(lower)
        has_2bone = (
            valid_lower
            and tip in reference
            and reference[tip]['parent'] == lower
            and reference[upper]['parent'] is not None
            and min(reference[n]['local'].translation.length() for n in (lower, tip)) > 1e-4
        )
        flex = unreal.Vector(*spec['flex'])
        if has_2bone:
            limbs[name] = dict(
                mode='ik_2bone', bones=(upper, lower, tip),
                kind=spec['kind'], foot_roll=spec['foot_roll'], flex=flex,
            )
        else:
            limbs[name] = dict(
                mode='ik_1bone', bones=(upper,),
                kind=spec['kind'], foot_roll=spec['foot_roll'], flex=flex,
            )
    if not quadruped and 'arms' in reference:
        limbs['arms'] = dict(mode='fk', bones=('arms',), kind='arm', foot_roll=False)

    bones = {name: True for name in reference if name in driven}
    profile = 'quadruped' if quadruped else 'biped'
    path = rig_spec.rig_path_for(profile)
    return component, reference, bones, limbs, profile, path


def describe_body_rig(target):
    """Report supported bones, per-limb 1-bone/2-bone IK capabilities, and the fixed master Rig path."""
    _, _, bones, limbs, profile, path = _describe(target)
    return dict(
        profile=profile,
        asset_path=path,
        bones=tuple(bones),
        limbs={
            name: {k: v for k, v in spec.items() if k != 'flex'}
            for name, spec in limbs.items()
        },
    )


def _boundary_tick(sequence, frame):
    return unreal.TimeManagementLibrary.transform_time(
        unreal.FrameTime(unreal.FrameNumber(frame)), sequence.get_display_rate(), sequence.get_tick_resolution(),
    ).frame_number.value


def _section_ticks(section):
    lo_kind, lo, hi_kind, hi = section.get_editor_property('section_range').export_text().split(':')
    return (None if lo_kind == 'Open' else int(lo) + (lo_kind == 'Exclusive'),
            None if hi_kind == 'Open' else int(hi) + (hi_kind == 'Inclusive'))


def _active_sections(track, first_tick, last_tick):
    sections = []
    for section in track.get_sections():
        if section.is_active():
            lo, hi = _section_ticks(section)
            if (lo is None or lo < last_tick) and (hi is None or hi > first_tick):
                sections.append(section)
    return sections


def _asset_of(control_rig):
    return str(control_rig.get_class().get_path_name()).removesuffix('_C')


def _tracks(sequence, component, asset_path, start, end):
    binding = seq._find_binding_for_object(sequence, component)
    owner_binding = seq._find_binding_for_object(sequence, component.get_owner())
    library = unreal.ControlRigSequencerLibrary
    rig_by_track = {
        proxy.track.get_path_name(): proxy.control_rig
        for proxy in library.get_control_rigs(sequence)
        if proxy.track and proxy.control_rig
    }
    body = None
    source = []
    faces = []
    span = _boundary_tick(sequence, start), _boundary_tick(sequence, end)
    for binding_proxy in (binding, owner_binding):
        if not binding_proxy:
            continue
        for track in binding_proxy.get_tracks():
            if isinstance(track, unreal.MovieSceneSkeletalAnimationTrack):
                if _active_sections(track, *span):
                    source.append(track)
                continue
            if not isinstance(track, unreal.MovieSceneControlRigParameterTrack):
                continue
            instance = rig_by_track.get(track.get_path_name())
            if instance and _asset_of(instance).split('.')[0] == asset_path:
                body = track
                continue
            if not _active_sections(track, *span):
                continue
            # Additive / Layered rigs always evaluate after Absolute rigs (e.g. layered face/blink tracks).
            if instance and library.is_layered_control_rig(instance):
                continue
            blueprint = (unreal.load_asset(_asset_of(instance))
                         if instance and not isinstance(instance, unreal.FKControlRig) else None)
            if (isinstance(blueprint, unreal.ControlRigBlueprint)
                    and unreal.EditorAssetLibrary.get_metadata_tag(blueprint, FACE_RIG_VERSION_TAG)):
                faces.append(track)
                continue
            if (isinstance(blueprint, unreal.ControlRigBlueprint)
                    and unreal.EditorAssetLibrary.get_metadata_tag(blueprint, 'Mineprep.PhysicsRigVersion')):
                continue
            if (isinstance(blueprint, unreal.ControlRigBlueprint)
                    and (unreal.EditorAssetLibrary.get_metadata_tag(blueprint, 'Mineprep.LocomotorVersion')
                         or unreal.EditorAssetLibrary.get_metadata_tag(blueprint, rig_spec.BODY_VERSION_TAG))):
                if binding_proxy == owner_binding:
                    raise ValueError(f'请将源 Control Rig 绑定到主身体组件: {track.get_display_name()}')
                source.append(track)
                continue
            if (isinstance(instance, unreal.FKControlRig)
                    and library.get_fk_control_rig_apply_mode(instance) == unreal.ControlRigFKRigExecuteMode.REPLACE):
                if binding_proxy == owner_binding:
                    raise ValueError(f'请将源 Control Rig 绑定到主身体组件: {track.get_display_name()}')
                source.append(track)
                continue
            raise ValueError(f'无法识别身体轨道: {track.get_display_name()}')
    fk_sources = [t for t in source if isinstance(t, unreal.MovieSceneControlRigParameterTrack)]
    baked_fk_sources = [t for t in fk_sources if unreal.EditorAssetLibrary.get_metadata_tag(t, 'Mineprep.BakedPhysicsFK')]
    if baked_fk_sources:
        # A physics-baked FK result track takes precedence over any underlying pre-physics source FK track.
        source = [t for t in source if t not in fk_sources] + baked_fk_sources
        fk_sources = baked_fk_sources
    if len(fk_sources) > 1:
        raise ValueError('区间内有多个身体 FK Replace 轨，请先确定源轨')
    return binding, body, source, faces


def _is_shift_held() -> bool:
    try:
        state = unreal.InputLibrary.get_modifier_keys_state()
        return bool(unreal.InputLibrary.modifier_keys_state_is_shift_down(state))
    except Exception:
        return False


def _resolve_layered(layered, *, has_source: bool, force: bool = False, check_shift: bool = False) -> tuple[bool, bool]:
    """Resolve `layered` ('auto'|True|False) -> `(want_layered, explicit_layered_request)`."""
    if layered not in ('auto', True, False):
        raise ValueError("layered 须为 'auto'、True 或 False")
    if layered is True:
        return True, True
    if layered is False:
        return False, False
    if check_shift and _is_shift_held():
        return True, True
    return (bool(has_source) and not force), False


def _mount(data, *, layered: bool | None = False, track=None):
    component, _, _, _, profile, path = data
    asset = load_control_rig(path)
    return Rig(component, asset, layered=layered, track=track)


def _set_section_channel_default(section, channel_name: str, value) -> None:
    for ch in section.get_all_channels():
        if str(ch.channel_name) == channel_name:
            ch.set_default(value)
            return
    # UE omits bool controls when a second section is initially created as an
    # additive section. Populate its species/mode channel before setting a default.
    section.add_bool_parameter_key(channel_name, unreal.FrameNumber(0), bool(value))
    channel = next(ch for ch in section.get_all_channels() if str(ch.channel_name) == channel_name)
    for key in list(channel.get_keys()):
        channel.remove_key(key)
    channel.set_default(value)


def _apply_section_defaults(section, profile: str, reference: dict, limbs: dict, *, default_ik: bool) -> None:
    if profile == 'quadruped':
        _set_section_channel_default(section, 'has_real_tail', 'real_tail' in reference)
    for name, spec in limbs.items():
        if not _is_ik_mode(spec['mode']):
            continue
        _set_section_channel_default(section, rig_spec.mode_control(name), bool(default_ik))


def _priorities(rig, source, faces):
    asset_pkg = _asset_of(rig.target).split('.')[0]
    blueprint = unreal.load_asset(asset_pkg) if not isinstance(rig.target, unreal.FKControlRig) else None
    is_locomotor = (
        isinstance(blueprint, unreal.ControlRigBlueprint)
        and bool(unreal.EditorAssetLibrary.get_metadata_tag(blueprint, 'Mineprep.LocomotorVersion'))
    )
    if asset_pkg in (BIPED_RIG_PATH, QUADRUPED_RIG_PATH) or (
            is_locomotor and not unreal.ControlRigSequencerLibrary.is_layered_control_rig(rig.target)):
        from .physics_rig import order_component_tracks
        order_component_tracks(rig.sequence, rig.skm)
        return
    lib = unreal.ControlRigSequencerLibrary
    source_order = [
        lib.get_control_rig_priority_order(t)
        for t in source
        if isinstance(t, unreal.MovieSceneControlRigParameterTrack)
    ]
    order = min(100, min(source_order) - 1) if source_order else 100
    if rig.priority != order:
        rig.priority = order
    for face in faces:
        if lib.get_control_rig_priority_order(face) >= order:
            face.modify()
            lib.set_control_rig_priority_order(face, order - 1)


def _resolve_default_animating_rig(component):
    """Return the component's or SkeletalMesh's explicit `DefaultAnimatingRig` asset/class if set, else None."""
    raw = None
    if hasattr(component, 'get_default_animating_rig'):
        raw = component.get_default_animating_rig()
    if raw is None:
        mesh = component.get_skeletal_mesh_asset()
        if mesh is not None and hasattr(mesh, 'get_default_animating_rig'):
            raw = mesh.get_default_animating_rig()
    if raw is None:
        return None
    if isinstance(raw, (unreal.Blueprint, unreal.Class, unreal.ControlRig)):
        return raw
    if isinstance(raw, unreal.SoftObjectPath):
        path = str(raw.asset_path_name).strip() if hasattr(raw, 'asset_path_name') else str(raw).strip()
        return unreal.load_asset(path) if path and path != 'None' else None
    text = str(raw).strip()
    if not text or text == 'None':
        return None
    return unreal.load_asset(text)


def add_body_rig(
    target,
    *,
    default_ik: bool = True,
    layered: bool | str = 'auto',
    force: bool = False,
    _check_shift: bool = False,
):
    """Mount fixed `CR_MC_Biped` / `CR_MC_Quadruped` controls for a shot (all limbs default to IK).

    - `layered='auto'` (default): automatically mounts as Layered (`layered=True`) when active source
      animation tracks exist (or when Shift is held on button click), and Absolute (`layered=False`)
      when no source animation exists (compatible with pre-physics `CR_MC_PhysicsOverlay`).
    - `layered=True`: force Layered overlay (works with or without underlying animation tracks).
    - `layered=False`: force Absolute takeover (requires `force=True` if active source tracks exist).
    """
    data = _describe(target)
    component, reference, _, limbs, profile, path = data
    sequence = seq._get_active_sequence()
    _, track, source, faces = _tracks(
        sequence, component, path, sequence.get_playback_start(), sequence.get_playback_end(),
    )
    want_layered, explicit_layered = _resolve_layered(
        layered, has_source=bool(source), force=force, check_shift=_check_shift,
    )
    if track is not None:
        rig = _mount(data, layered=None, track=track)
        lib = unreal.ControlRigSequencerLibrary
        if not lib.is_layered_control_rig(rig.target):
            if explicit_layered:
                with unreal.ScopedEditorTransaction('Switch Mineprep Body Rig To Layered'):
                    lib.set_control_rig_layered_mode(track, True)
                    seq._refresh_sequencer()
                rig = _mount(data, layered=None, track=track)
            elif source and layered == 'auto':
                _warn('当前已有绝对模式身体绑定，自动模式保持原样；如需切换为分层模式请传 layered=True 或按住 Shift 点击')
        return rig
    if source and not want_layered and not force:
        raise ValueError('身体已有源动画。请使用分层模式 layered=True、选择区间烘焙，或传 force=True 强制替换挂载')
    with unreal.ScopedEditorTransaction('Add Mineprep Body Rig'):
        rig = _mount(data, layered=want_layered)
        sections = rig.sections()
        if sections:
            _apply_section_defaults(sections[0], profile, reference, limbs, default_ik=default_ik)
        _priorities(rig, source, faces)
        seq._refresh_sequencer()
    return rig


def add_ik_rig(
    target,
    *,
    default_ik: bool = True,
    layered: bool | str = 'auto',
    force: bool = False,
):
    """Unified Blueprint-button & script entry for IK/body rig attachment (mirrors `add_face_rig`).

    1. Checks the component/SkeletalMesh `DefaultAnimatingRig` (`默认动画Rig`) first; if a custom rig is
       assigned (e.g. Spider, Dragon, modded mob), mounts it directly while keeping `CR_MC_Face` on top.
    2. Otherwise auto-detects Mineprep `biped` / `quadruped_edit` skeletons and mounts fixed
       `CR_MC_Biped` / `CR_MC_Quadruped` (all limbs default to IK).
    3. When `layered='auto'`, active source animations automatically mount as Layered (`layered=True`);
       holding `Shift` while clicking the button forces Layered mode even without an animation track
       (and upgrades an existing non-layered body rig track to Layered in place).
    4. Emits a friendly screen `warn` and returns `None` when no sequence is open or skeleton is unsupported.
    """
    try:
        sequence = seq._get_active_sequence()
    except Exception:
        _warn('请先打开一个 Level Sequence 再挂载 IK 绑定。')
        return None
    try:
        component = _resolve_skm(target)
    except Exception as exc:
        _warn(str(exc))
        return None
    if (not component.get_skeletal_mesh_asset()
            or (component.get_name() == 'Head' and str(component.get_attach_socket_name()) == 'head')):
        _warn('请选择生物的主身体骨骼网格体再挂载 IK 绑定。')
        return None

    check_shift = (layered == 'auto')
    custom_rig = _resolve_default_animating_rig(component)
    if custom_rig is not None:
        custom_pkg = str(custom_rig.get_path_name()).split('.')[0]
        if custom_pkg not in (BIPED_RIG_PATH, QUADRUPED_RIG_PATH):
            try:
                _, track, source, faces = _tracks(
                    sequence, component, custom_pkg, sequence.get_playback_start(), sequence.get_playback_end(),
                )
                want_layered, explicit_layered = _resolve_layered(
                    layered, has_source=bool(source), force=force, check_shift=check_shift,
                )
                if track is not None:
                    rig = Rig(component, custom_rig, layered=None, track=track)
                    lib = unreal.ControlRigSequencerLibrary
                    if explicit_layered and not lib.is_layered_control_rig(rig.target):
                        with unreal.ScopedEditorTransaction('Switch Default Animating Rig To Layered'):
                            lib.set_control_rig_layered_mode(track, True)
                            seq._refresh_sequencer()
                        rig = Rig(component, custom_rig, layered=None, track=track)
                    return rig
                if source and not want_layered and not force:
                    _warn('身体已有源动画，请使用分层模式或关闭源轨后再挂载默认动画 Rig。')
                    return None
                with unreal.ScopedEditorTransaction('Add Default Animating Rig'):
                    rig = Rig(component, custom_rig, layered=want_layered)
                    _priorities(rig, source, faces)
                    seq._refresh_sequencer()
                return rig
            except Exception as exc:
                _warn(f'挂载默认动画 Rig 失败: {exc}')
                return None

    try:
        return add_body_rig(
            component, default_ik=default_ik, layered=layered, force=force, _check_shift=check_shift,
        )
    except ValueError as exc:
        _warn(str(exc))
        return None


def _key(kind, name):
    return unreal.RigElementKey(type=getattr(unreal.RigElementType, kind), name=name)


def _euler(transform):
    return unreal.EulerTransform(
        location=transform.translation,
        rotation=transform.rotation.rotator(),
        scale=transform.scale3d,
    )


def _project(vector, axis):
    return vector - axis * vector.dot(axis)


def _control_local_from_global(hierarchy, control_name: str, target_global: unreal.Transform) -> unreal.EulerTransform:
    offset_global = hierarchy.get_global_control_offset_transform(_key('CONTROL', control_name))
    return _euler(target_global.make_relative(offset_global))


def _virtual_tip_rest_local(reference: dict, upper: str, kind: str) -> unreal.Vector:
    upper_pivot = reference[upper]['pivot']
    if kind == 'leg':
        tip_ref = unreal.Vector(upper_pivot.x, upper_pivot.y, reference['root']['pivot'].z)
    else:
        pelvis_z = reference['pelvis']['pivot'].z
        drop = max(upper_pivot.z - pelvis_z, 0.35 * upper_pivot.z)
        tip_ref = unreal.Vector(upper_pivot.x, upper_pivot.y, upper_pivot.z - drop)
    return reference[upper]['reference'].inverse_transform_location(tip_ref)


def _snap_ik(rig, reference, limb, spec, pose):
    hierarchy = rig.target.get_hierarchy()
    ik_name = rig_spec.ik_control(limb)
    values = {}

    if spec['mode'] == 'ik_1bone':
        upper = spec['bones'][0]
        rest_dir_local = _virtual_tip_rest_local(reference, upper, spec['kind'])
        tip_world = pose[upper].transform_location(rest_dir_local)
        goal_global = unreal.Transform(location=tip_world, rotation=pose[upper].rotation.rotator())
        values[ik_name] = _control_local_from_global(hierarchy, ik_name, goal_global)
        if spec['foot_roll']:
            values[rig_spec.roll_control(limb)] = 0.0
        return values

    # Recover the physical hinge axis, retaining the binding elbow's lateral
    # offset. The elbow-to-chord projection includes that offset and is not a
    # reliable pole direction for a single-axis limb.
    upper, lower, tip = spec['bones']
    parent = reference[upper]['parent']
    a, c = pose[upper].translation, pose[tip].translation
    expected = [reference[n]['local'].translation for n in (lower, tip)]
    total_len = sum(v.length() for v in expected)

    parent_delta = pose[parent].rotation * reference[parent]['reference'].rotation.inversed()
    axis = (
        (c - a).normal(1e-12)
        if (c - a).length() > 0.001
        else parent_delta.rotate_vector((reference[tip]['pivot'] - reference[upper]['pivot']).normal())
    )
    flex = _project(parent_delta.rotate_vector(spec['flex']), axis)
    if flex.length() <= 0.01:
        flex = _project(parent_delta.rotate_vector(unreal.Vector(0, 1, 0)), axis)
    flex_dir = flex.normal(1e-12)

    rest_tip = reference[lower]['local'].rotation.rotate_vector(expected[1])
    local_flex = reference[upper]['reference'].rotation.unrotate_vector(spec['flex'])
    hinge_local = local_flex.cross(rest_tip).normal(1e-12)
    hinge_world = pose[upper].rotation.rotate_vector(hinge_local)
    offset = axis.cross(hinge_world)
    if offset.length() > 0.001:
        if spec['kind'] == 'leg' and offset.dot(flex_dir) < -0.05 * offset.length():
            _warn(f'{limb} 当前姿势存在反向折弯，已就近吸附到正向 IK 平面')
            direction = flex_dir
        else:
            direction = offset.normal(1e-12)
    else:
        direction = flex_dir

    goal_global = unreal.Transform(location=c, rotation=pose[lower].rotation.rotator())
    pole_pos = a + direction * (total_len * 0.75)
    pole_name = rig_spec.pole_control(limb)
    pole_offset = hierarchy.get_global_control_offset_transform(_key('CONTROL', pole_name))
    pole_global = unreal.Transform(location=pole_pos, rotation=pole_offset.rotation.rotator())

    values[ik_name] = _control_local_from_global(hierarchy, ik_name, goal_global)
    values[pole_name] = _control_local_from_global(hierarchy, pole_name, pole_global)
    if spec['foot_roll']:
        values[rig_spec.roll_control(limb)] = 0.0
    return values


def _evaluate(frame, rig=None):
    editor = unreal.LevelSequenceEditorBlueprintLibrary
    editor.refresh_current_level_sequence()
    editor.set_local_position(unreal.MovieSceneSequencePlaybackParams(
        frame=unreal.FrameTime(unreal.FrameNumber(frame)),
        update_method=unreal.UpdatePositionMethod.JUMP,
    ))
    editor.force_update()
    if rig is not None and rig.target is not None:
        rig.target.execute('Forwards Solve')


def switch_body_ik_fk(target, limb, *, mode, frame=None):
    """Match the evaluated limb (1-bone rigid OR 2-bone bendable) and key a clean FK/IK switch."""
    if mode not in ('fk', 'ik'):
        raise ValueError("mode 须为 'fk' 或 'ik'")
    data = _describe(target)
    component, reference, _, limbs, _, path = data
    spec = limbs.get(limb, {})
    if not _is_ik_mode(spec.get('mode', 'missing')):
        raise ValueError(f'{limb} 不支持 FK/IK 切换')
    sequence = seq._get_active_sequence()
    frame = seq._resolve_frame(frame, sequence)
    _, track, _, _ = _tracks(sequence, component, path, frame, frame + 1)
    tick = _boundary_tick(sequence, frame)
    sections = _active_sections(track, tick, tick + 1) if track is not None else []
    if len(sections) != 1:
        raise ValueError('切换帧需要一个启用的身体绑定 Section')
    rig = _mount(data, layered=None, track=track)
    rig.section = sections[0]
    flag = rig_spec.mode_control(limb)
    editor = unreal.LevelSequenceEditorBlueprintLibrary
    ticks = _ticks()
    previous = editor.get_local_position(ticks)
    try:
        _evaluate(frame, rig)
        current = bool(rig.get(flag, frame))
        if current == (mode == 'ik'):
            return rig
        hierarchy = rig.target.get_hierarchy()
        upper = spec['bones'][0]
        pose_bones = (reference[upper]['parent'], *spec['bones'])
        pose = {name: hierarchy.get_global_transform(_key('BONE', name)) for name in pose_bones}
        if mode == 'ik':
            values = _snap_ik(rig, reference, limb, spec, pose)
        else:
            fk_bones = spec['bones'][:2] if spec['mode'] == 'ik_2bone' else (upper,)
            values = {
                rig_spec.fk_control(name): _euler(
                    pose[name].make_relative(pose[reference[name]['parent']]).make_relative(reference[name]['local'])
                )
                for name in fk_bones
            }
        values[flag] = mode == 'ik'
        channel = next(ch for ch in sections[0].get_all_channels() if str(ch.channel_name) == flag)
        poses = {frame: values}
        first, _ = _section_ticks(sections[0])
        if not channel.get_num_keys() and (first is None or first < tick):
            poses[frame - 1] = {flag: current}
        rig.poses(poses)
        return rig
    finally:
        editor.set_local_position(previous, ticks)
        seq._refresh_sequencer()


@contextmanager
def _suspend_layered_locomotor(sequence, component):
    """Temporarily mute layered locomotor tracks (e.g. Generic) while sampling base body poses."""
    bindings = [seq._find_binding_for_object(sequence, obj) for obj in (component, component.get_owner())]
    bound = {t.get_path_name() for b in bindings if b for t in b.get_tracks()}
    lib = unreal.ControlRigSequencerLibrary
    sections = []
    for proxy in lib.get_control_rigs(sequence):
        track, instance = proxy.track, proxy.control_rig
        if not track or not instance or track.get_path_name() not in bound:
            continue
        if not lib.is_layered_control_rig(instance):
            continue
        blueprint = (unreal.load_asset(_asset_of(instance).split('.')[0])
                     if not isinstance(instance, unreal.FKControlRig) else None)
        if (isinstance(blueprint, unreal.ControlRigBlueprint)
                and unreal.EditorAssetLibrary.get_metadata_tag(blueprint, 'Mineprep.LocomotorVersion')):
            sections.extend(s for s in track.get_sections() if s.is_active())
    try:
        if sections:
            for section in sections:
                section.set_is_active(False)
            seq._refresh_sequencer()
        yield
    finally:
        if sections:
            for section in sections:
                section.set_is_active(True)
            seq._refresh_sequencer()


def _require_possessable(sequence, binding):
    if not binding or not sequence.locate_bound_objects(binding, world()):
        raise ValueError('专属运动绑定需要场景角色。请在 Sequencer 中右键角色，将 Spawnable 转为 Possessable 后再烘焙。')


def _record_frames(sequence, binding, component, reference, start, end, *, preroll=None, probe_frame=None,
                   reference_gaps=()):
    """Sequential sampler for Spawnables and history-dependent motion layers."""
    editor = unreal.LevelSequenceEditorBlueprintLibrary
    binding_id = sequence.get_binding_id(binding)
    bone_names = list(reference.keys())
    tracks = {name: [] for name in bone_names}

    def seek(frame, method):
        editor.set_local_position(unreal.MovieSceneSequencePlaybackParams(
            frame=unreal.FrameTime(unreal.FrameNumber(frame)),
            update_method=method,
        ))
        editor.force_update()

    first = start if preroll is None else preroll
    if preroll is not None:
        probe = probe_frame if probe_frame is not None else (first + 1 if first + 1 < end else None)
        if probe is not None and probe > first:
            # Force a locked-clock rewind even when the cursor is already at `first` or baking 1 frame.
            seek(probe, unreal.UpdatePositionMethod.JUMP)
    for frame in range(first, end):
        seek(frame, unreal.UpdatePositionMethod.JUMP if frame == first else unreal.UpdatePositionMethod.PLAY)
        if frame < start:
            continue
        # Only the scratch reference clip needs another flush. On a real clip
        # a second evaluation can replace the layered root with the source pose.
        if any(lo <= frame < hi for lo, hi in reference_gaps):
            editor.force_update()
        bound = editor.get_bound_objects(binding_id)
        skm = next((obj for obj in (bound or ()) if isinstance(obj, unreal.SkeletalMeshComponent)), component)
        if skm is None or not unreal.SystemLibrary.is_valid(skm):
            raise RuntimeError(f'无法在第 {frame} 帧解析骨骼网格体组件')
        comp_pose = {
            name: skm.get_socket_transform(name, unreal.RelativeTransformSpace.RTS_COMPONENT)
            for name in bone_names
        }
        for name in bone_names:
            parent = reference[name]['parent']
            local_t = comp_pose[name] if not parent or parent not in comp_pose else comp_pose[name].make_relative(comp_pose[parent])
            tracks[name].append(local_t)

    count = end - start
    if count == 1:
        for name in bone_names:
            tracks[name].append(tracks[name][0])
        nframes = 1
    else:
        nframes = count - 1
    return tracks, nframes


def _release_recording(path, motion):
    if motion is not None and motion.used_reference:
        # Deleting while Sequencer still holds this frame's evaluation state closes the editor.
        from mineprep import delay

        @delay(0.35)
        def release():
            unreal.EditorAssetLibrary.delete_asset(path)

        release()
    else:
        unreal.EditorAssetLibrary.delete_asset(path)


def _record(sequence, binding, animation, start, end, *, component=None, reference=None, motion=None, export_start=None):
    editor = unreal.LevelSequenceEditorBlueprintLibrary
    ticks = _ticks()
    previous = editor.get_local_position(ticks)
    actual_start = start if export_start is None else min(int(export_start), int(start))
    options = unreal.AnimSeqExportOption()
    options.export_transforms = True
    options.export_morph_targets = False
    options.export_attribute_curves = False
    options.export_material_curves = False
    options.record_in_world_space = False
    options.evaluate_all_skeletal_mesh_components = False
    options.transact_recording = False
    options.use_custom_time_range = True
    options.custom_display_rate = sequence.get_display_rate()
    options.custom_start_frame = unreal.FrameNumber(actual_start)
    options.custom_end_frame = unreal.FrameNumber(end)
    try:
        if motion is None and sequence.locate_bound_objects(binding, world()):
            if not unreal.SequencerTools.export_anim_sequence(world(), sequence, animation, options, binding, False):
                raise RuntimeError('无法从 Sequencer 采样身体姿势')
            return start - actual_start
        elif reference is not None:
            if motion is None and export_start is not None:
                _require_possessable(sequence, binding)
            from mineprep.animation import write_anim_tracks
            base = (motion.sampling_base(sequence, binding, component, animation, reference, end)
                    if motion is not None else nullcontext())
            with base:
                tracks, nframes = _record_frames(
                    sequence, binding, component, reference, start, end,
                    preroll=motion.first if motion is not None else None,
                    probe_frame=motion.probe_frame if motion is not None else None,
                    reference_gaps=motion.reference_gaps if motion is not None else (),
                )
            write_anim_tracks(animation, reference, tracks, nframes, save=False)
            return 0
        else:
            raise RuntimeError('无法从 Sequencer 采样身体姿势')
    finally:
        editor.set_local_position(previous, ticks)
        seq._refresh_sequencer()


def _load_section(rig, section, animation, start, end, bones, *, source_offset=0):
    lib = unreal.ControlRigSequencerLibrary
    frame = unreal.FrameNumber
    ticks = _ticks()
    tick = lambda index: rig._key_tick(frame(index))
    count = end - start
    src_start = int(source_offset)
    if int(unreal.AnimationLibrary.get_num_keys(animation)) < src_start + count:
        raise RuntimeError('源动画采样未覆盖所选区间')
    offset = tick(start) - tick(rig.sequence.get_playback_start())
    section.set_start_frame_bounded(False)
    section.set_end_frame_bounded(False)
    if not lib.load_anim_sequence_into_control_rig_section_with_range(
        section, animation, rig.skm, frame(offset), True, frame(src_start), frame(src_start + count - 1),
        time_unit=ticks, key_reduce=False, interpolation=unreal.MovieSceneKeyInterpolation.LINEAR,
    ):
        raise RuntimeError('无法将采样结果反解到身体绑定')

    timestamps = [tick(i) for i in range(start, end)]
    prefixes = tuple(rig_spec.fk_control(n) + '.' for n, driven in bones.items() if driven)
    for channel in section.get_all_channels():
        keys = list(channel.get_keys())
        if not str(channel.channel_name).startswith(prefixes):
            for key in keys:
                channel.remove_key(key)
            continue
        if len(keys) != count:
            raise RuntimeError(f'身体通道采样数量不匹配: {channel.channel_name}')
        for key, time in zip(keys, timestamps, strict=True):
            if key.get_time(time_unit=ticks).frame_number.value != time:
                key.set_time(frame(time), time_unit=ticks)


def bake_body_to_rig(target, *, start, end):
    """Bake [start, end) display frames to a new FK section on the fixed master Rig, preserving source tracks."""
    return _bake_body_to_rig(target, start=start, end=end)


def _bake_body_to_rig(target, *, start, end, motion=None, export_start=None):
    data = _describe(target)
    component, reference, bones, limbs, profile, path = data
    sequence = seq._get_active_sequence()
    start, end = (seq._resolve_frame(value, sequence) for value in (start, end))
    if start >= end:
        raise ValueError('身体烘焙区间必须为非空的 [start, end)')
    binding, track, source, faces = _tracks(sequence, component, path, start, end)
    if track is not None and _active_sections(track, _boundary_tick(sequence, start), _boundary_tick(sequence, end)):
        raise ValueError('身体绑定已有重叠 Section。请先关闭它或选择其他区间')
    if not binding or (not source and motion is None):
        raise ValueError('所选区间内没有可烘焙的身体动画')
    if motion is None and export_start is None:
        from .locomotor_rig import _active_locomotors, _dedicated_export_start
        for loc in _active_locomotors(sequence, component, start, end):
            if not loc['layered']:
                _require_possessable(sequence, binding)
                export_start = _dedicated_export_start(sequence, loc['sections'], start)
                break
    baked_fk_source = next(
        (t for t in source
         if isinstance(t, unreal.MovieSceneControlRigParameterTrack)
         and unreal.EditorAssetLibrary.get_metadata_tag(t, 'Mineprep.BakedPhysicsFK')),
        None,
    )
    span_lo, span_hi = _boundary_tick(sequence, start), _boundary_tick(sequence, end)
    from .physics_rig import _POST_PHYSICS_BODY_TAG, component_tracks, suspend_physics
    phys_groups = component_tracks(sequence, component)
    has_active_phys_overlap = any(
        _active_sections(t, span_lo, span_hi) for t in phys_groups.get('physics', ())
    )
    if baked_fk_source is not None and has_active_phys_overlap and track is not None:
        # Check if existing body track already has active sections driving physics outside [start, end).
        pb_lo = _boundary_tick(sequence, sequence.get_playback_start())
        pb_hi = _boundary_tick(sequence, sequence.get_playback_end())
        other_body_secs = _active_sections(track, pb_lo, pb_hi)
        if other_body_secs and not unreal.EditorAssetLibrary.get_metadata_tag(track, _POST_PHYSICS_BODY_TAG):
            raise ValueError(
                '身体绑定在区间外已有驱动物理的 Section，无法同时位于物理前后；请先烘焙或停用物理绑定后再转身体精修'
            )

    temp_path = '/Game/Temp/MineprepBodyBake_' + uuid.uuid4().hex[:8]
    animation = seq._create_anim_sequence(
        temp_path, component.get_skeletal_mesh_asset().skeleton, rate=sequence.get_display_rate(),
    )
    if animation is None:
        raise RuntimeError('无法创建临时身体采样资产')
    try:
        layer = _suspend_layered_locomotor(sequence, component) if motion is None else nullcontext()
        with suspend_physics(sequence, component), layer:
            source_offset = _record(
                sequence, binding, animation, start, end,
                component=component, reference=reference, motion=motion, export_start=export_start,
            )
        with unreal.ScopedEditorTransaction('Bake Mineprep Body Rig'):
            rig = _mount(data, layered=None if track is not None else False, track=track)
            section = rig.track.add_section() if track is not None else rig.sections()[0]
            try:
                section.set_blend_type(unreal.MovieSceneBlendType.ABSOLUTE)
                _load_section(rig, section, animation, start, end, bones, source_offset=source_offset)
                _apply_section_defaults(section, profile, reference, limbs, default_ik=False)
                # Adding a missing bool channel creates a temporary frame-zero key.
                # Bound the new section only after those defaults are in place.
                section.set_range(start, end)
                if baked_fk_source is not None:
                    # Hand off [start, end) ownership from BakedPhysicsFK to the body rig and keep body
                    # ordered after physics & baked_fk (before CR_MC_Face) so edits immediately take effect.
                    pb_start, pb_end = int(sequence.get_playback_start()), int(sequence.get_playback_end())
                    for fk_sec in _active_sections(baked_fk_source, span_lo, span_hi):
                        eff_lo = int(fk_sec.get_start_frame()) if fk_sec.has_start_frame() else min(pb_start, start)
                        eff_hi = int(fk_sec.get_end_frame()) if fk_sec.has_end_frame() else max(pb_end, end)
                        if start <= eff_lo and end >= eff_hi:
                            fk_sec.set_is_active(False)
                        elif eff_lo < start and end >= eff_hi:
                            fk_sec.modify()
                            fk_sec.set_end_frame_bounded(True)
                            fk_sec.set_end_frame(start)
                        elif start <= eff_lo and end < eff_hi:
                            fk_sec.modify()
                            fk_sec.set_start_frame_bounded(True)
                            fk_sec.set_start_frame(end)
                    unreal.EditorAssetLibrary.set_metadata_tag(rig.track, _POST_PHYSICS_BODY_TAG, '1')
                _priorities(rig, source, faces)
                if motion is not None:
                    motion.mask_output()
            except Exception:
                if track is None:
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
        _release_recording(temp_path, motion)
