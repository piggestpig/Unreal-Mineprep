"""Mount, inspect and record the native physics overlay on a Sequencer component."""
from __future__ import annotations

import math
import uuid
import unreal
from contextlib import contextmanager

from mineprep import sequencer_tools as seq
from mineprep.rig import Rig, _resolve_skm, describe_skeleton
from mineprep.utils import warn as _warn, world
from . import physics_solver as solver
from .body_solver import VERSION_TAG as BODY_VERSION_TAG, BIPED_LIMBS
from .face.protocol import FACE_RIG_VERSION_TAG

_MESH_TAG = 'Mineprep.PhysicsMesh'
_BAKED_FK_TAG = 'Mineprep.BakedPhysicsFK'
_POST_PHYSICS_BODY_TAG = 'Mineprep.PostPhysicsBody'


def _body_collision_map(asset):
    mod = getattr(unreal, 'mineprep', None)
    if mod is not None and hasattr(mod, 'inspect_physics_asset'):
        info, err = mod.inspect_physics_asset(asset)
        if err:
            raise RuntimeError(f'无法读取物理资产 {asset.get_path_name()}: {err}')
        return {str(b.bone_name): bool(b.collision_enabled) for b in info.bodies}
    # Fallback when the C++ helper is unavailable: scan instanced subobjects owned by this PA.
    cls = unreal.load_class(None, '/Script/Engine.SkeletalBodySetup')
    return {
        str(o.get_editor_property('bone_name')): (
            o.get_editor_property('collision_reponse') == unreal.BodyCollisionResponse.BODY_COLLISION_ENABLED
        )
        for o in unreal.ObjectIterator(cls) if o.get_outer() == asset
    }


def _describe(target, physics_asset=None):
    component = _resolve_skm(target)
    mesh = component.get_skeletal_mesh_asset()
    if not mesh or (component.get_name() == 'Head' and str(component.get_attach_socket_name()) == 'head'):
        raise ValueError('请选择生物的主身体骨骼网格体')
    asset = (unreal.load_asset(physics_asset) if isinstance(physics_asset, str) else physics_asset)
    asset = asset or component.get_editor_property('physics_asset_override') or mesh.get_editor_property('physics_asset')
    if not isinstance(asset, unreal.PhysicsAsset):
        raise ValueError('当前生物没有 PhysicsAsset，请先生成物理资产')
    reference = describe_skeleton(component)
    body_collisions = _body_collision_map(asset)
    # Only actual body/limb bones participate. Facial detail remains in the post-process rig.
    ignored = {'root', 'nose', 'jaw', 'ear_l', 'ear_r', 'pupil_l', 'pupil_r', 'brow_l', 'brow_r'}
    bodies = tuple(n for n in reference if n in body_collisions and n not in ignored
                   and not n.endswith('_miter') and not n.startswith('face_'))
    quadruped = any('_front_leg' in n or '_hind_leg' in n for n in reference)
    anchor = next((n for n in (('body', 'pelvis') if quadruped else ('pelvis', 'body')) if n in bodies), None)
    if not anchor and bodies:
        def _depth(bone):
            depth, cur = 0, reference[bone]['parent']
            while cur and cur in reference:
                depth += 1
                cur = reference[cur]['parent']
            return depth
        anchor = min(bodies, key=_depth)
    if not anchor:
        raise ValueError('物理资产没有与当前骨架匹配的可模拟刚体')
    leg_bones = []
    for name in bodies:
        parent = name
        while parent:
            if parent.endswith('_leg') or parent.endswith('_shin') or parent.endswith('_foot'):
                leg_bones.append(name)
                break
            parent = reference[parent]['parent']
    collision_bones = tuple(n for n in bodies if body_collisions[n])
    return component, asset, reference, bodies, anchor, tuple(leg_bones), collision_bones


def _read_bool_var(instance, name, default=True):
    try:
        return bool(instance.get_editor_property(name))
    except Exception:
        return default


def describe_physics_rig(target):
    """Describe the current mesh's actual physics coverage; does not mount a track."""
    component = _resolve_skm(target)
    sequence = seq.resolve_sequence()
    binding = seq._find_binding_for_object(sequence, component) if sequence else None
    override = None
    scene_collision, self_collision = True, True
    if binding:
        tracks = list(binding.get_tracks())
        for proxy in unreal.ControlRigSequencerLibrary.get_control_rigs(sequence):
            if proxy.track in tracks and _role(proxy.control_rig) == 'physics':
                override = proxy.control_rig.get_editor_property('PhysicsAsset')
                scene_collision = _read_bool_var(proxy.control_rig, 'EnableWorldCollision', True)
                self_collision = _read_bool_var(proxy.control_rig, 'SelfCollision', True)
                break
    component, asset, reference, bodies, anchor, legs, collision = _describe(component, override)
    return dict(mesh=component.get_skeletal_mesh_asset().get_path_name(), physics_asset=asset.get_path_name(),
                anchor=anchor, bodies=bodies, leg_bones=legs, collision_bones=collision,
                scene_collision=scene_collision, self_collision=self_collision,
                uncovered=tuple(n for n in reference if n not in bodies), asset_path=solver.PHYSICS_RIG_PATH)


def _role(instance):
    if isinstance(instance, unreal.FKControlRig):
        mode = unreal.ControlRigSequencerLibrary.get_fk_control_rig_apply_mode(instance)
        return 'source' if mode == unreal.ControlRigFKRigExecuteMode.REPLACE else 'unknown'
    blueprint = unreal.load_asset(instance.get_class().get_path_name().removesuffix('_C'))
    if blueprint:
        for role, tag in (('body', BODY_VERSION_TAG), ('physics', solver.VERSION_TAG), ('face', FACE_RIG_VERSION_TAG)):
            if unreal.EditorAssetLibrary.get_metadata_tag(blueprint, tag):
                return role
    return 'unknown'


def component_tracks(sequence, component):
    """Classify and validate the absolute evaluation pipeline before changing it."""
    from .body_rig import _active_sections, _boundary_tick, _section_ticks
    bindings = [seq._find_binding_for_object(sequence, obj) for obj in (component, component.get_owner())]
    bound_tracks = {t.get_path_name(): t for b in bindings if b for t in b.get_tracks()}
    groups = {name: [] for name in ('source', 'body', 'physics', 'baked_fk', 'post_body', 'face')}
    first = _boundary_tick(sequence, sequence.get_playback_start())
    end = _boundary_tick(sequence, sequence.get_playback_end())
    for proxy in unreal.ControlRigSequencerLibrary.get_control_rigs(sequence):
        track, instance = proxy.track, proxy.control_rig
        if not track or not instance or track.get_path_name() not in bound_tracks:
            continue
        active = _active_sections(track, first, end)
        role = _role(instance)
        if role == 'source' and unreal.EditorAssetLibrary.get_metadata_tag(track, _BAKED_FK_TAG):
            role = 'baked_fk'
        elif role == 'body' and unreal.EditorAssetLibrary.get_metadata_tag(track, _POST_PHYSICS_BODY_TAG):
            role = 'post_body'
        if not active:
            if role == 'physics':
                groups[role].append(track)
            continue
        # Additive / Layered rigs always evaluate after all Absolute rigs in UE
        # ControlRigLayerInstanceProxy (e.g. MCAnimConverter layered face/blink tracks).
        if unreal.ControlRigSequencerLibrary.is_layered_control_rig(instance):
            continue
        if role == 'unknown':
            raise ValueError(f'无法安全排列身体叠加轨: {track.get_display_name()}')
        if role in ('body', 'post_body', 'physics'):
            for i, section in enumerate(active):
                lo, hi = _section_ticks(section)
                for other in active[i + 1:]:
                    a, b = _section_ticks(other)
                    if (lo is None or b is None or lo < b) and (a is None or hi is None or a < hi):
                        raise ValueError(f'身体 Section 重叠: {track.get_display_name()}')
        groups[role].append(track)
    if any(len(groups[k]) > 1 for k in ('source', 'body', 'physics', 'baked_fk', 'post_body')):
        raise ValueError('同一组件存在重复的身体源轨、身体绑定或物理绑定')
    return groups


def order_component_tracks(sequence, component):
    groups = component_tracks(sequence, component)
    lib = unreal.ControlRigSequencerLibrary
    source_orders = [lib.get_control_rig_priority_order(t) for t in groups['source']]
    order = min(100, min(source_orders) - 1) if source_orders else 100
    for role in ('body', 'physics', 'baked_fk', 'post_body', 'face'):
        for track in groups[role]:
            if lib.get_control_rig_priority_order(track) != order:
                track.modify()
                lib.set_control_rig_priority_order(track, order)
        if groups[role]:
            order -= 1
    return groups


def _array(values):
    return '(' + ','.join(v.export_text() if hasattr(v, 'export_text') else '"' + str(v) + '"' for v in values) + ')'


def _hinges(reference, bodies):
    """Use the same physical hinge axes as the body IK, centered at 62.5 degrees."""
    names, data = [], []
    for spec in BIPED_LIMBS:
        upper, lower, tip = spec['bones']
        if not {upper, lower} <= set(bodies) or tip not in reference:
            continue
        lower_local = reference[lower]['local']
        rest_tip = lower_local.rotation.rotate_vector(reference[tip]['local'].translation)
        local_flex = reference[upper]['reference'].rotation.unrotate_vector(unreal.Vector(*spec['flex']))
        axis = reference[upper]['reference'].rotation.rotate_vector(local_flex.cross(rest_tip).normal())
        frame = unreal.Transform(location=reference[lower]['pivot'], rotation=unreal.MathLibrary.make_rot_from_x(axis))
        parent = frame.make_relative(reference[upper]['reference'])
        child = frame.make_relative(reference[lower]['reference'])
        parent.rotation = parent.rotation * unreal.Rotator(roll=62.5).quaternion()
        joint = unreal.RigPhysicsJointData()
        joint.set_editor_property('bAutoCalculateParentOffset', False)
        joint.set_editor_property('bAutoCalculateChildOffset', False)
        joint.set_editor_property('ExtraParentOffset', parent)
        joint.set_editor_property('ExtraChildOffset', child)
        cone = joint.get_editor_property('ConeConstraint')
        cone.set_editor_property('Swing1Motion', unreal.AngularConstraintMotion.ACM_LOCKED)
        cone.set_editor_property('Swing2Motion', unreal.AngularConstraintMotion.ACM_LOCKED)
        cone.set_editor_property('bSoftConstraint', False)
        joint.set_editor_property('ConeConstraint', cone)
        twist = joint.get_editor_property('TwistConstraint')
        twist.set_editor_property('TwistMotion', unreal.AngularConstraintMotion.ACM_LIMITED)
        twist.set_editor_property('TwistLimitDegrees', 62.5)
        twist.set_editor_property('bSoftConstraint', False)
        joint.set_editor_property('TwistConstraint', twist)
        names.append(lower)
        data.append(joint)
    return names, data


def _no_collision_pairs(reference, bodies, *, self_collision=True):
    if not self_collision:
        ordered = sorted(bodies)
        return [(ordered[i], ordered[j]) for i in range(len(ordered)) for j in range(i + 1, len(ordered))]
    parents = []
    for name in bodies:
        parent = reference[name]['parent']
        while parent and parent not in bodies:
            parent = reference[parent]['parent']
        parents.append(parent or name)
    neighbours = {name: set() for name in bodies}
    for child, parent in zip(bodies, parents):
        if child != parent:
            neighbours[child].add(parent)
            neighbours[parent].add(child)
    pair_set = set()
    for name in bodies:
        near = neighbours[name] | set().union(*(neighbours[n] for n in neighbours[name]))
        for other in near:
            if other != name:
                pair_set.add(tuple(sorted((name, other))))
    return sorted(pair_set)


def _impulse_groups(bodies, anchor):
    body_bones = [n for n in bodies if n in ('body', 'upper_body', 'torso', 'chest') or 'body' in n.lower()]
    head_bones = [n for n in bodies if n in ('head', 'real_head', 'head_parts', 'neck')
                  or 'head' in n.lower() or 'neck' in n.lower()]
    pelvis_bones = [n for n in bodies if n == 'pelvis' or 'pelvis' in n.lower()]
    arm_bones = [n for n in bodies if n.lower() == 'arms'
                 or any(tok in n.lower() for tok in ('_arm', '_forearm', '_hand', '_wing'))]
    return (
        body_bones or [anchor],
        head_bones or [anchor],
        pelvis_bones or [anchor],
        arm_bones or [anchor],
    )


def _mesh_top_z(component, reference):
    mesh = component.get_skeletal_mesh_asset()
    if mesh is not None and hasattr(mesh, 'get_bounds'):
        try:
            bounds = mesh.get_bounds()
            top = float(bounds.origin.z) + float(bounds.box_extent.z)
            if math.isfinite(top) and top > 1.0:
                return top
        except Exception:
            pass
    return max((float(entry['reference'].translation.z) for entry in reference.values()), default=180.0)


def _root_bone(reference, anchor):
    cur = anchor
    while cur in reference and reference[cur]['parent'] and reference[cur]['parent'] in reference:
        cur = reference[cur]['parent']
    return cur


def add_physics_rig(target, *, physics_asset=None, follow_legs=False, world_collision='auto',
                    scene_collision=None, self_collision=None):
    """Add/reuse the shared physics overlay; existing user animation keys are preserved."""
    if world_collision not in solver.COLLISION_MODES:
        raise ValueError('world_collision 必须为 auto、off 或 static')
    component = _resolve_skm(target)
    sequence = seq._get_active_sequence()
    groups = component_tracks(sequence, component)
    blueprint = solver.ensure_physics_rig()
    rig = Rig(component, blueprint, layered=False) if groups['physics'] else None
    if rig and physics_asset is None:
        physics_asset = rig.target.get_editor_property('PhysicsAsset')
    component, asset, reference, bodies, anchor, legs, collision = _describe(component, physics_asset)
    cur_scene = _read_bool_var(rig.target, 'EnableWorldCollision', True) if rig else True
    cur_self = _read_bool_var(rig.target, 'SelfCollision', True) if rig else True
    want_scene = cur_scene if scene_collision is None else bool(scene_collision)
    want_self = cur_self if self_collision is None else bool(self_collision)
    if rig:
        configured = rig.target.get_editor_property('PhysicsAsset')
        if configured and configured != asset:
            raise ValueError('现有物理轨使用其他 PhysicsAsset，请移除该轨后重新挂载')
        bound_mesh = unreal.EditorAssetLibrary.get_metadata_tag(rig.track, _MESH_TAG)
        mesh_path = component.get_skeletal_mesh_asset().get_path_name()
        if bound_mesh and bound_mesh != mesh_path:
            raise ValueError('绑定网格已改变，请移除旧物理轨后重新挂载')
        if not bound_mesh:
            unreal.EditorAssetLibrary.set_metadata_tag(rig.track, _MESH_TAG, mesh_path)
        has_pairs = (len(bodies) < 2) or bool(rig.target.get_editor_property('NoCollisionA'))
        has_impulse_groups = True
        try:
            has_impulse_groups = bool(rig.target.get_editor_property('BodyImpulseBones'))
        except Exception:
            has_impulse_groups = False
        same_collision = (want_scene == cur_scene and want_self == cur_self)
        if configured and rig.target.get_editor_property('Bodies') and has_pairs and has_impulse_groups and same_collision:
            order_component_tracks(sequence, component)
            return rig
    names, data = _hinges(reference, bodies)
    sorted_pairs = _no_collision_pairs(reference, bodies, self_collision=want_self)
    no_col_a = [a for a, _ in sorted_pairs]
    no_col_b = [b for _, b in sorted_pairs]
    body_imp, head_imp, pelvis_imp, arm_imp = _impulse_groups(bodies, anchor)
    root_name = _root_bone(reference, anchor)
    top_z = _mesh_top_z(component, reference)
    settings_offset = f'(X=0.000000,Y=0.000000,Z={max(top_z + 35.0, 60.0):.6f})'
    settings = dict(PhysicsAsset=asset.get_path_name(),
                    BodyMask=_array([unreal.RigElementKey(type=unreal.RigElementType.BONE, name=n) for n in bodies]),
                    AnchorBones=_array([anchor]),
                    RootBone=f'(Type=Bone,Name="{root_name}")',
                    AnchorKey=f'(Type=Bone,Name="{anchor}")',
                    LegBones=_array(legs), CollisionBones=_array(collision),
                    BodyImpulseBones=_array(body_imp), HeadImpulseBones=_array(head_imp),
                    PelvisImpulseBones=_array(pelvis_imp), ArmImpulseBones=_array(arm_imp),
                    NoCollisionA=_array(no_col_a), NoCollisionB=_array(no_col_b),
                    LegMask=_array([unreal.RigElementKey(type=unreal.RigElementType.BONE, name=n) for n in legs]),
                    HingeBones=_array(names), HingeData=_array(data),
                    EnableWorldCollision='True' if want_scene else 'False',
                    SelfCollision='True' if want_self else 'False',
                    SettingsOffset=settings_offset)
    with unreal.ScopedEditorTransaction('Add Mineprep Physics Rig'):
        created = rig is None
        rig = rig or Rig(component, blueprint, layered=False)
        try:
            try:
                ok = unreal.ControlRigSequencerLibrary.recreate_control_rig_with_new_settings(rig.track, settings)
            except RuntimeError as exc:
                if not created and 'Invalid Settings' in str(exc):
                    raise ValueError('现有物理轨来自旧版母版（参数结构已升级），请移除旧物理轨后重新挂载') from exc
                raise
            if not ok:
                raise RuntimeError('无法保存物理绑定实例设置')
            rig = Rig(component, blueprint, layered=False)  # Recreate replaces the runtime instance.
            # UE 5.8 can retain the override bag while initializing the editor
            # instance from CDO defaults. Initialize its serialized variables too;
            # PIE copies use the track overrides, cold editor loads use this state.
            rig.target.modify()
            for name, value in settings.items():
                if not rig.target.set_variable_from_string(name, value):
                    raise RuntimeError('无法初始化物理绑定设置: ' + name)
            if not rig.target.execute('Construction') or not rig.target.get_editor_property('Bodies'):
                raise RuntimeError('物理绑定没有生成刚体，请检查绑定骨架与 PhysicsAsset')
            unreal.EditorAssetLibrary.set_metadata_tag(rig.track, _MESH_TAG,
                                                       component.get_skeletal_mesh_asset().get_path_name())
            if created:
                section = rig.sections()[0]
                section.set_range(sequence.get_playback_start(), sequence.get_playback_end())
                for channel in section.get_all_channels():
                    name = str(channel.channel_name)
                    if name in solver.DEFAULTS and not isinstance(solver.DEFAULTS[name], tuple):
                        value = (bool(follow_legs) if name == 'Follow_Legs' else
                                 solver.COLLISION_MODES[world_collision] if name == 'Collision_Mode' else solver.DEFAULTS[name])
                        channel.set_default(value)
            order_component_tracks(sequence, component)
        except Exception:
            if created:
                rig.binding.remove_track(rig.track)
            seq._refresh_sequencer()
            raise
    seq._refresh_sequencer()
    return rig


def reset_physics(target):
    """Reset to the current animated pose without replacing track settings or keys."""
    component = _resolve_skm(target)
    sequence = seq._get_active_sequence()
    if not component_tracks(sequence, component)['physics']:
        raise ValueError('当前组件没有物理绑定')
    rig = add_physics_rig(component)
    value = rig.target.get_editor_property('ResetSerial')
    rig.target.set_editor_property('ResetSerial', float(value) + 1)
    seq._refresh_sequencer()
    return rig


def apply_physics_impulse(target, impulse, *, time=None, part='all'):
    """Key a one-shot world-space VelocityChange impulse (cm/s) on `part` at `time` (or playhead)."""
    if isinstance(impulse, unreal.Vector):
        vec = unreal.Vector(float(impulse.x), float(impulse.y), float(impulse.z))
    elif isinstance(impulse, (tuple, list)) and len(impulse) == 3:
        vec = unreal.Vector(*(float(v) for v in impulse))
    else:
        raise TypeError('impulse 必须为 unreal.Vector 或长度 3 的 (x, y, z) 元组')
    if not all(math.isfinite(v) for v in (vec.x, vec.y, vec.z)):
        raise ValueError('impulse 分量必须为有限数值')
    if isinstance(part, str):
        key = part.strip().lower()
        if key not in solver.IMPULSE_TARGETS:
            raise ValueError('part 必须为 all、body、head、pelvis、arms 或 legs')
        target_id = solver.IMPULSE_TARGETS[key]
    elif isinstance(part, int) and not isinstance(part, bool) and 0 <= part <= 5:
        target_id = int(part)
    else:
        raise ValueError('part 必须为 all/body/head/pelvis/arms/legs 或 0..5')
    component = _resolve_skm(target)
    sequence = seq._get_active_sequence()
    if not component_tracks(sequence, component)['physics']:
        raise ValueError('当前组件没有物理绑定，请先挂载物理绑定')
    rig = add_physics_rig(component)
    frame = (seq._resolve_frame(time, sequence) if time is not None
             else int(unreal.LevelSequenceEditorBlueprintLibrary.get_local_position().frame.frame_number.value))
    sections = rig.sections()
    if len(sections) != 1:
        raise ValueError('施加冲量需要单 Section 物理轨')
    trigger_ch = next((ch for ch in sections[0].get_all_channels() if str(ch.channel_name) == 'Impulse_Trigger'), None)
    if trigger_ch is None:
        raise ValueError('现有物理轨来自旧版母版（缺少 Impulse_Trigger），请移除旧物理轨后重新挂载')
    existing_keys = list(trigger_ch.get_keys())
    max_trigger = max((int(k.get_value()) for k in existing_keys), default=0)
    cur_trigger = int(rig.get('Impulse_Trigger', time=frame) or 0)
    next_trigger = max(max_trigger, cur_trigger) + 1
    pose = {'Impulse': vec, 'Impulse_Trigger': next_trigger}
    if any(str(ch.channel_name) == 'Impulse_Target' for ch in sections[0].get_all_channels()):
        pose['Impulse_Target'] = target_id
    poses = {frame: pose}
    first = sections[0].get_start_frame() if sections[0].has_start_frame() else sequence.get_playback_start()
    if not existing_keys and frame > first:
        poses[frame - 1] = {'Impulse_Trigger': 0}
    rig.poses(poses, interp='constant')
    return rig


@contextmanager
def suspend_physics(sequence, component):
    """Capture base body animation without feeding simulated output back into itself."""
    sections = [s for t in component_tracks(sequence, component)['physics'] for s in t.get_sections() if s.is_active()]
    try:
        for section in sections:
            section.set_is_active(False)
        seq._refresh_sequencer()
        yield
    finally:
        for section in sections:
            section.set_is_active(True)
        if sections:
            reset_physics(component)


def cancel_physics_bakes():
    """Retained for reload compatibility; physics baking is now synchronous."""
    return None


def _components(body):
    result = {'body': body}
    for component in body.get_owner().get_components_by_class(unreal.SkeletalMeshComponent):
        if (component != body and component.get_attach_parent() == body
                and component.get_name() == 'Head' and str(component.get_attach_socket_name()) == 'head'
                and component.get_skeletal_mesh_asset()):
            result['head'] = component
    return result


def _make_export_options(sequence, start, end):
    options = unreal.AnimSeqExportOption()
    options.export_transforms = True
    options.export_morph_targets = True
    options.export_attribute_curves = True
    options.export_material_curves = True
    options.record_in_world_space = False
    options.evaluate_all_skeletal_mesh_components = False
    options.transact_recording = False
    options.use_custom_time_range = True
    options.custom_display_rate = sequence.get_display_rate()
    options.custom_start_frame = unreal.FrameNumber(start)
    options.custom_end_frame = unreal.FrameNumber(end)
    return options


def _strip_internal_curves(animation):
    """Remove internal `_mc_*` post-process corrective curves so Face3D recomputes them cleanly."""
    al = unreal.AnimationLibrary
    names = list(al.get_animation_curve_names(animation, unreal.RawCurveTrackTypes.RCT_FLOAT) or ())
    for cname in names:
        if str(cname).startswith('_mc_'):
            al.remove_curve(animation, cname, False)


def _finalize_half_open_anim(animation, skip, keep_frames, *, sampled_single_extra=False):
    """Trim leading `skip` warmup frames and enforce half-open `[start, end)` closing key = `end - 1`."""
    ctrl = animation.controller
    dm = ctrl.get_model_interface()
    al = unreal.AnimationLibrary
    bone_names = list(dm.get_bone_track_names())
    total_keys = int(dm.get_number_of_keys())
    rate = dm.get_frame_rate()
    fps = float(rate.numerator) / float(rate.denominator) if rate.denominator else 60.0

    # Collect exact display-frame poses for [start .. end - 1], then duplicate `end - 1` as closing key.
    pos_by_bone = [[] for _ in bone_names]
    rot_by_bone = [[] for _ in bone_names]
    scale_by_bone = [[] for _ in bone_names]
    if bone_names:
        sample_end = min(skip + keep_frames, total_keys)
        for f in range(skip, sample_end):
            poses = al.get_bone_poses_for_frame(animation, bone_names, f, False)
            for idx, tf in enumerate(poses):
                pos_by_bone[idx].append(tf.translation)
                rot_by_bone[idx].append(tf.rotation)
                scale_by_bone[idx].append(tf.scale3d)
        for idx in range(len(bone_names)):
            if pos_by_bone[idx]:
                pos_by_bone[idx].append(pos_by_bone[idx][-1])
                rot_by_bone[idx].append(rot_by_bone[idx][-1])
                scale_by_bone[idx].append(scale_by_bone[idx][-1])

    # Snapshot float curve values at frame `start` when collapsing a 1-frame [start, start + 1) bake.
    single_curves = {}
    if keep_frames == 1:
        t_sample = float(skip) / fps
        for cname in list(al.get_animation_curve_names(animation, unreal.RawCurveTrackTypes.RCT_FLOAT) or ()):
            if str(cname).startswith('_mc_'):
                continue
            try:
                times, values = al.get_float_keys(animation, cname)
            except Exception:
                continue
            val = 0.0
            if times and values:
                # Pick nearest sample at or before t_sample (exact frame key for exported animations).
                best_i = min(range(len(times)), key=lambda i: abs(float(times[i]) - t_sample))
                val = float(values[best_i])
            single_curves[cname] = val

    ctrl.open_bracket('Finalize half-open physics animation', False)
    try:
        if keep_frames == 1:
            ctrl.set_number_of_frames(unreal.FrameNumber(1), False)
            for cname, val in single_curves.items():
                cid = unreal.AnimationCurveIdentifier(cname, unreal.RawCurveTrackTypes.RCT_FLOAT)
                ctrl.set_curve_keys(cid, [
                    unreal.RichCurveKey(0.0, val),
                    unreal.RichCurveKey(1.0 / fps, val),
                ], False)
        else:
            if skip > 0:
                # Exported [first, end - 1] has (skip + keep_frames - 1) frames; remove leading [0, skip)
                # so curves align at t=0..((keep_frames - 1) / fps) = frames [start .. end - 1].
                ctrl.resize_in_frames(
                    unreal.FrameNumber(keep_frames - 1),
                    unreal.FrameNumber(0),
                    unreal.FrameNumber(skip),
                    False,
                )
            # Extend play length by 1 frame (from keep_frames - 1 to keep_frames) without shifting curves,
            # so float curves hold their `end - 1` value cleanly across the final frame interval.
            ctrl.set_number_of_frames(unreal.FrameNumber(keep_frames), False)
        for idx, name in enumerate(bone_names):
            if pos_by_bone[idx]:
                ctrl.set_bone_track_keys(name, pos_by_bone[idx], rot_by_bone[idx], scale_by_bone[idx], False)
    finally:
        ctrl.close_bracket(False)


def _export_half_open_anim(sequence, body, comp, animation, first, start, end):
    """Synchronously export `[first, end)` with warmup and strictly half-open `[start, end)` closing key."""
    binding = seq._ensure_binding(sequence, comp)
    keep_frames = end - start
    skip = start - first
    # UE SequencerTools.export_anim_sequence evaluates inclusive [custom_start, custom_end].
    # Stop at `end - 1` whenever possible so frame `end` is never evaluated or leaked into the tail key.
    if end - 1 > first:
        export_end = end - 1
        single_extra = False
    else:
        # Degenerate 1-frame bake with first == start and end == start + 1: export [start, start + 1]
        # and immediately discard frame `start + 1` in _finalize_half_open_anim.
        export_end = start + 1
        single_extra = True
    options = _make_export_options(sequence, first, export_end)
    reset_physics(body)
    if not unreal.SequencerTools.export_anim_sequence(world(), sequence, animation, options, binding, False):
        raise RuntimeError('同步导出物理动画失败: ' + animation.get_path_name())
    _finalize_half_open_anim(animation, skip, keep_frames, sampled_single_extra=single_extra)
    _strip_internal_curves(animation)


def _collect_conflict_plan(sequence, body, start, end, *, head_comp=None, exclude_tracks=None, include_anim=False):
    """Classify overlapping active sections against `[start, end)` and detect unsafe continuations."""
    from .body_rig import _boundary_tick, _section_ticks
    lib = unreal.ControlRigSequencerLibrary
    span_lo, span_hi = _boundary_tick(sequence, start), _boundary_tick(sequence, end)
    pb_start, pb_end = int(sequence.get_playback_start()), int(sequence.get_playback_end())
    excluded = {t.get_path_name() for t in (exclude_tracks or ()) if t}

    targets = [body, body.get_owner()]
    if head_comp is not None:
        targets.append(head_comp)
    bound_tracks = {}
    for obj in targets:
        binding = seq._find_binding_for_object(sequence, obj)
        if binding:
            for track in binding.get_tracks():
                bound_tracks[track.get_path_name()] = track

    conflicts = []
    seen = set()
    for proxy in lib.get_control_rigs(sequence):
        track, instance = proxy.track, proxy.control_rig
        if not track or not instance:
            continue
        tpath = track.get_path_name()
        if tpath not in bound_tracks or tpath in seen or tpath in excluded:
            continue
        seen.add(tpath)
        is_layered = bool(lib.is_layered_control_rig(instance))
        role = _role(instance)
        # Keep Absolute CR_MC_Face active: it writes only face_* curves with zero double-counting.
        if role == 'face' and not is_layered:
            continue
        if is_layered or role in ('source', 'body', 'physics', 'unknown'):
            conflicts.append((track, role))
    if include_anim:
        for tpath, track in bound_tracks.items():
            if tpath in seen or tpath in excluded:
                continue
            if isinstance(track, unreal.MovieSceneSkeletalAnimationTrack):
                conflicts.append((track, 'anim'))

    plan = []
    unsafe = []
    for track, role in conflicts:
        label = str(track.get_display_name())
        for section in list(track.get_sections()):
            if not section.is_active():
                continue
            lo, hi = _section_ticks(section)
            if not ((lo is None or lo < span_hi) and (hi is None or hi > span_lo)):
                continue
            eff_lo = int(section.get_start_frame()) if section.has_start_frame() else min(pb_start, start)
            eff_hi = int(section.get_end_frame()) if section.has_end_frame() else max(pb_end, end)
            if start <= eff_lo and end >= eff_hi:
                kind = 'full'
            elif eff_lo < start and end >= eff_hi:
                kind = 'suffix'
            elif start <= eff_lo and end < eff_hi:
                kind = 'prefix'
            else:
                kind = 'interior'
            item = (track, role, label, section, kind)
            plan.append(item)
            if kind == 'interior' or (kind == 'prefix' and role in ('physics', 'anim')):
                unsafe.append(item)
    return plan, unsafe


def _execute_conflict_plan(plan, start, end):
    """Apply safe disable/trim adjustments to overlapping sections inside an active transaction."""
    adjusted = []
    for _track, role, label, section, kind in plan:
        if kind == 'full':
            section.set_is_active(False)
            adjusted.append({'track': label, 'role': role, 'action': 'disabled'})
        elif kind == 'suffix':
            section.modify()
            section.set_end_frame_bounded(True)
            section.set_end_frame(start)
            adjusted.append({'track': label, 'role': role, 'action': 'trimmed_end'})
        elif kind == 'prefix':
            if role == 'anim':
                # Never left-trim SkeletalAnimationSection without advancing its clip start offset.
                continue
            section.modify()
            section.set_start_frame_bounded(True)
            section.set_start_frame(end)
            adjusted.append({'track': label, 'role': role, 'action': 'trimmed_start'})
    return adjusted


def _apply_baked_physics_to_sequence(sequence, body, components, outputs, start, end):
    """Place baked AnimSequences on [start, end) when safe; preserve tracks on unsafe sub-ranges."""
    head_comp = components.get('head') if outputs.get('head') is not None else None
    plan, unsafe = _collect_conflict_plan(
        sequence, body, start, end, head_comp=head_comp, include_anim=True,
    )
    if unsafe:
        names = ', '.join(dict.fromkeys(label for _, _, label, _, _ in unsafe))
        msg = (
            f'子区间 [{start}, {end}) 后方仍有未烘焙的轨道（{names}），'
            '已仅导出动画资产并保留原轨，避免影响区间外动作或时间偏移（烘焙全段或尾段时才会自动落轨）'
        )
        _warn(msg)
        return {'sections': None, 'adjusted': [], 'warnings': [msg], 'track_skipped': True}

    with unreal.ScopedEditorTransaction('Apply Baked Physics to Sequencer'):
        adjusted = _execute_conflict_plan(plan, start, end)
        if head_comp is not None and outputs.get('head') is not None:
            placed = seq.add_skeletal_animation_pair(
                body, outputs['body'], head_comp, outputs['head'],
                start=start, end=end, sequence=sequence, crossfade=False, ease=None,
            )
        else:
            body_sec = seq.add_skeletal_animation(
                body, outputs['body'],
                start=start, end=end, sequence=sequence, crossfade=False, ease=None,
            )
            placed = {'body': body_sec, 'head': None}
    seq._refresh_sequencer()
    return {'sections': placed, 'adjusted': adjusted, 'warnings': [], 'track_skipped': False}


def _resolve_physics_bake_span(sequence, body, start, end, sim_start):
    groups = component_tracks(sequence, body)
    if not groups['physics']:
        raise ValueError('当前组件没有物理绑定')
    start = sequence.get_playback_start() if start is None else seq._resolve_frame(start, sequence)
    end = sequence.get_playback_end() if end is None else seq._resolve_frame(end, sequence)
    if start >= end:
        raise ValueError('物理烘焙需要非空的 [start, end) 区间')
    sections = groups['physics'][0].get_sections()
    from .body_rig import _boundary_tick, _section_ticks
    span = _boundary_tick(sequence, start), _boundary_tick(sequence, end)
    covering = [
        s for s in sections
        if s.is_active()
        and (_section_ticks(s)[0] is None or _section_ticks(s)[0] <= span[0])
        and (_section_ticks(s)[1] is None or _section_ticks(s)[1] >= span[1])
    ]
    if len(covering) != 1:
        raise ValueError('烘焙区间需要由一个启用的物理 Section 完整覆盖')
    section_starts = [s.get_start_frame() for s in sections if s.is_active() and s.has_start_frame()]
    first = min(section_starts) if section_starts else sequence.get_playback_start()
    first = first if sim_start is None else seq._resolve_frame(sim_start, sequence)
    if first > start:
        raise ValueError('sim_start 必须不晚于 start')
    return groups, first, start, end


def bake_physics(target, output_path, *, start=None, end=None, sim_start=None, apply_to_track=False):
    """Synchronously bake forward physics simulation to body/Head AnimSequences over [start, end)."""
    body = _resolve_skm(target)
    sequence = seq._get_active_sequence()
    groups, first, start, end = _resolve_physics_bake_span(sequence, body, start, end, sim_start)

    components = _components(body)
    paths = {key: str(output_path) + ('_Head' if key == 'head' else '') for key in components}
    for path in paths.values():
        if not path.startswith('/') or '.' in path.rsplit('/', 1)[-1]:
            raise ValueError('请提供完整的 UE 资产路径，例如 /Game/Animations/AN_Physics')
        if unreal.EditorAssetLibrary.does_asset_exist(path):
            raise ValueError('输出资产已存在，请更换路径: ' + path)

    editor = unreal.LevelSequenceEditorBlueprintLibrary
    ticks = unreal.MovieSceneTimeUnit.TICK_RESOLUTION
    previous_position = editor.get_local_position(ticks)
    playing = editor.is_playing()
    selection = list(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_selected_level_actors())
    outputs = {}
    completed = False
    try:
        editor.pause()
        for key, comp in components.items():
            animation = seq._create_anim_sequence(
                paths[key], comp.get_skeletal_mesh_asset().skeleton,
                rate=sequence.get_display_rate(), preview_mesh=comp.get_skeletal_mesh_asset(),
            )
            if not isinstance(animation, unreal.AnimSequence):
                raise RuntimeError('无法创建动画: ' + paths[key])
            outputs[key] = animation
            _export_half_open_anim(sequence, body, comp, animation, first, start, end)
        for animation in outputs.values():
            if not unreal.EditorAssetLibrary.save_loaded_asset(animation):
                raise RuntimeError('无法保存物理动画: ' + animation.get_path_name())
        result = {'body': outputs['body'], 'head': outputs.get('head')}
        if apply_to_track:
            result.update(_apply_baked_physics_to_sequence(
                sequence, body, components, outputs, start, end,
            ))
        completed = True
        return result
    finally:
        if not completed:
            for animation in outputs.values():
                unreal.EditorAssetLibrary.delete_loaded_asset(animation)
        editor.set_local_position(previous_position, ticks)
        if any(s.is_active() for s in groups['physics'][0].get_sections()):
            reset_physics(body)
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).set_selected_level_actors(selection)
        seq._refresh_sequencer()
        if playing:
            editor.play()


def _find_baked_fk_track(sequence, component):
    """Find the dedicated physics-baked FKControlRig result track (never matches ordinary source FK tracks)."""
    binding = seq._find_binding_for_object(sequence, component)
    if not binding:
        return None
    tracks = {t.get_path_name(): t for t in binding.get_tracks()}
    for proxy in unreal.ControlRigSequencerLibrary.get_control_rigs(sequence):
        if (proxy.track and proxy.track.get_path_name() in tracks
                and isinstance(proxy.control_rig, unreal.FKControlRig)
                and not unreal.ControlRigSequencerLibrary.is_layered_control_rig(proxy.control_rig)
                and unreal.EditorAssetLibrary.get_metadata_tag(proxy.track, _BAKED_FK_TAG)):
            return proxy.track
    return None


def _find_any_component_fk_track(sequence, component):
    binding = seq._find_binding_for_object(sequence, component)
    if not binding:
        return None
    tracks = {t.get_path_name(): t for t in binding.get_tracks()}
    for proxy in unreal.ControlRigSequencerLibrary.get_control_rigs(sequence):
        if proxy.track and proxy.track.get_path_name() in tracks and isinstance(proxy.control_rig, unreal.FKControlRig):
            return proxy.track
    return None


def _create_baked_fk_track(sequence, body):
    """Create a dedicated non-layered FKControlRig result track on `body`, independent of any source FK track."""
    lib = unreal.ControlRigSequencerLibrary
    owner = body.get_owner()
    if owner:
        seq._ensure_binding(sequence, owner)
    body_binding = seq._ensure_binding(sequence, body)
    existing_any = _find_any_component_fk_track(sequence, body)
    if existing_any is None:
        track = lib.find_or_create_control_rig_track(world(), sequence, unreal.FKControlRig, body_binding, False)
        if not track:
            raise RuntimeError('无法创建物理烘焙 FKControlRig 轨道')
    else:
        # Clone an independent FKControlRig track on the same component binding so source FK stays untouched.
        sub = unreal.get_editor_subsystem(unreal.LevelSequenceEditorSubsystem)
        exported = sub.copy_tracks([existing_any])
        params = unreal.MovieScenePasteTracksParams(sequence=sequence, bindings=[body_binding])
        pasted = sub.paste_tracks(exported, params) or ()
        if not pasted:
            raise RuntimeError('无法复制独立的物理烘焙 FKControlRig 轨道')
        track = pasted[0]
        secs = list(track.get_sections())
        if not secs:
            secs = [track.add_section()]
        for extra_sec in secs[1:]:
            track.remove_section(extra_sec)
        for ch in secs[0].get_all_channels():
            for key in list(ch.get_keys()):
                ch.remove_key(key)
        seq._refresh_sequencer()
        inst = next((p.control_rig for p in lib.get_control_rigs(sequence) if p.track == track), None)
        if inst is not None and lib.is_layered_control_rig(inst):
            lib.set_control_rig_layered_mode(track, False)
            seq._refresh_sequencer()
    track.modify()
    track.set_display_name('FKControlRig (Physics)')
    unreal.EditorAssetLibrary.set_metadata_tag(track, _BAKED_FK_TAG, '1')
    return Rig(body, unreal.FKControlRig, layered=False, track=track)


def bake_physics_to_fk(target, *, start=None, end=None, sim_start=None, reduce_keys=False, tolerance=0.01):
    """Synchronously bake physics over `[start, end)` into a dedicated component `FKControlRig` result section."""
    from .body_rig import _active_sections, _boundary_tick

    body = _resolve_skm(target)
    sequence = seq._get_active_sequence()
    groups, first, start, end = _resolve_physics_bake_span(sequence, body, start, end, sim_start)

    existing_baked_fk = _find_baked_fk_track(sequence, body)
    fk_overlap_actions = []
    if existing_baked_fk is not None:
        span_lo, span_hi = _boundary_tick(sequence, start), _boundary_tick(sequence, end)
        pb_start, pb_end = int(sequence.get_playback_start()), int(sequence.get_playback_end())
        for sec in _active_sections(existing_baked_fk, span_lo, span_hi):
            eff_lo = int(sec.get_start_frame()) if sec.has_start_frame() else min(pb_start, start)
            eff_hi = int(sec.get_end_frame()) if sec.has_end_frame() else max(pb_end, end)
            if end < eff_hi:
                raise ValueError('物理烘焙 FK 结果轨在所选区间已有向后延续的重叠 Section，请先关闭它或烘焙到区间末尾')
            fk_overlap_actions.append((sec, 'full' if start <= eff_lo else 'suffix'))

    temp_path = '/Game/Temp/MineprepPhysFKBake_' + uuid.uuid4().hex[:12]
    animation = seq._create_anim_sequence(
        temp_path, body.get_skeletal_mesh_asset().skeleton,
        rate=sequence.get_display_rate(), preview_mesh=body.get_skeletal_mesh_asset(),
    )
    if not isinstance(animation, unreal.AnimSequence):
        raise RuntimeError('无法创建临时物理 FK 采样资产')

    editor = unreal.LevelSequenceEditorBlueprintLibrary
    ticks = unreal.MovieSceneTimeUnit.TICK_RESOLUTION
    previous_position = editor.get_local_position(ticks)
    playing = editor.is_playing()
    selection = list(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_selected_level_actors())
    try:
        editor.pause()
        _export_half_open_anim(sequence, body, body, animation, first, start, end)

        plan, unsafe = _collect_conflict_plan(
            sequence, body, start, end, exclude_tracks=[existing_baked_fk], include_anim=True,
        )
        # SkeletalAnimationTrack evaluates BEFORE Replace FKControlRig: leaving prefix/interior anim
        # sections untouched avoids any playback-offset drift while still letting safe Control Rig
        # conflicts (e.g. a fully covered [0, 60) physics section) be disabled cleanly.
        cr_unsafe = [item for item in unsafe if item[1] != 'anim']
        safe_plan = [item for item in plan if not (item[1] == 'anim' and item[4] in ('prefix', 'interior'))]

        lib = unreal.ControlRigSequencerLibrary
        frame = unreal.FrameNumber
        count = end - start

        with unreal.ScopedEditorTransaction('Bake Physics to FK Control Rig'):
            created_track = existing_baked_fk is None
            if created_track:
                rig = _create_baked_fk_track(sequence, body)
                section = rig.sections()[0]
            else:
                rig = Rig(body, unreal.FKControlRig, layered=False, track=existing_baked_fk)
                section = rig.track.add_section()
            try:
                section.set_blend_type(unreal.MovieSceneBlendType.ABSOLUTE)
                section.set_start_frame_bounded(False)
                section.set_end_frame_bounded(False)
                tick = lambda index: rig._key_tick(frame(index))
                offset = tick(start) - tick(sequence.get_playback_start())
                if not lib.load_anim_sequence_into_control_rig_section_with_range(
                    section, animation, body, frame(offset), True, frame(0), frame(count - 1),
                    time_unit=ticks, key_reduce=bool(reduce_keys), tolerance=float(tolerance),
                    interpolation=unreal.MovieSceneKeyInterpolation.LINEAR, reset_controls=True,
                ):
                    raise RuntimeError('无法将物理采样结果写入 FK 绑定 Section')

                # Snap exact display-frame ticks when unreduced and clamp any stray keys outside [start, end).
                lo_tick, hi_tick = tick(start), tick(end)
                timestamps = [tick(i) for i in range(start, end)]
                for channel in section.get_all_channels():
                    keys = list(channel.get_keys())
                    if not keys:
                        continue
                    if not reduce_keys and len(keys) == count:
                        for key, ts in zip(keys, timestamps, strict=True):
                            if key.get_time(time_unit=ticks).frame_number.value != ts:
                                key.set_time(frame(ts), time_unit=ticks)
                    else:
                        for key in keys:
                            kt = key.get_time(time_unit=ticks).frame_number.value
                            if kt < lo_tick or kt >= hi_tick:
                                channel.remove_key(key)
                section.set_range(start, end)
            except Exception:
                if created_track:
                    rig.binding.remove_track(rig.track)
                else:
                    rig.track.remove_section(section)
                seq._refresh_sequencer()
                raise

            for sec, kind in fk_overlap_actions:
                if kind == 'full':
                    sec.set_is_active(False)
                else:
                    sec.modify()
                    sec.set_end_frame_bounded(True)
                    sec.set_end_frame(start)

            if not cr_unsafe:
                _execute_conflict_plan(safe_plan, start, end)
            order_component_tracks(sequence, body)

            rig.section = section
            rig.track.set_section_to_key(section)
            seq._refresh_sequencer()
            return rig
    finally:
        unreal.EditorAssetLibrary.delete_asset(temp_path)
        editor.set_local_position(previous_position, ticks)
        if any(s.is_active() for s in groups['physics'][0].get_sections()):
            reset_physics(body)
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).set_selected_level_actors(selection)
        seq._refresh_sequencer()
        if playing:
            editor.play()
