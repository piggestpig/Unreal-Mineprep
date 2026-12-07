"""Retarget legacy Mineprep AnimSequences (Mannequin-named) onto the built-in UE 5.8 Mob Library skeletons."""
from __future__ import annotations

from dataclasses import dataclass
import math

from mineprep.model import validate_game_path
from .library_builder import DEFAULT_LIBRARY_ROOT, core_skeleton_paths

MIGRATION_VERSION = '1'
MIGRATION_SOURCE_TAG = 'Mineprep.AnimMigration.Source'
MIGRATION_PROFILE_TAG = 'Mineprep.AnimMigration.Profile'
MIGRATION_YAW_TAG = 'Mineprep.AnimMigration.YawFixDeg'
MIGRATION_VERSION_TAG = 'Mineprep.AnimMigration.Version'

DEFAULT_LEGACY_ANIM_ROOT = '/Game/Mineprep/生物模型rigs/动画库'
DEFAULT_NEW_ANIM_ROOT = '/Game/Mineprep/生物模型rigs/Anim'

# Component-space delta rotation maps: target_bone -> legacy source bone.
# Unmapped overlay/helper/miter bones keep their target local reference pose.
BONE_MAPS: dict[str, dict[str, str]] = {
    'biped_rigid': {
        'pelvis': 'pelvis',
        'body': 'spine_03',
        'head': 'head',
        'left_arm': 'upperarm_l',
        'right_arm': 'upperarm_r',
        'left_leg': 'thigh_l',
        'right_leg': 'thigh_r',
    },
    'biped_bend': {
        'pelvis': 'pelvis',
        'body': 'spine_01',
        'upper_body': 'spine_03',
        'head': 'head',
        'left_arm': 'upperarm_l',
        'left_forearm': 'lowerarm_l',
        'right_arm': 'upperarm_r',
        'right_forearm': 'lowerarm_r',
        'left_leg': 'thigh_l',
        'left_shin': 'calf_l',
        'right_leg': 'thigh_r',
        'right_shin': 'calf_r',
    },
    'quadruped': {
        'pelvis': 'pelvis',
        'body': 'spine_02',
        'head': 'head',
        'left_front_leg': 'upperarm_l',
        'right_front_leg': 'upperarm_r',
        'left_hind_leg': 'thigh_l',
        'right_hind_leg': 'thigh_r',
    },
    'cat': {
        'pelvis': 'pelvis',
        'body': 'spine_02',
        'head': 'head',
        'left_front_leg': 'upperarm_l',
        'right_front_leg': 'upperarm_r',
        'left_hind_leg': 'thigh_l',
        'right_hind_leg': 'thigh_r',
    },
    'horse': {
        'pelvis': 'pelvis',
        'body': 'spine_02',
        # In vanilla SKM_horse, head/ears/mane/upper_mouth are rigid siblings under head_parts sharing one pivot.
        'head_parts': 'head',
        'left_front_leg': 'upperarm_l',
        'right_front_leg': 'upperarm_r',
        'left_hind_leg': 'thigh_l',
        'right_hind_leg': 'thigh_r',
    },
    'wolf': {
        'pelvis': 'pelvis',
        'body': 'spine_02',
        'head': 'head',
        'left_front_leg': 'upperarm_l',
        'right_front_leg': 'upperarm_r',
        'left_hind_leg': 'thigh_l',
        'right_hind_leg': 'thigh_r',
    },
}

# Optional species-specific bone mappings applied whenever both source and target bones exist
# (e.g. cat/wolf/horse tail chains on species skeletons).
OPTIONAL_BONE_MAPS: dict[str, dict[str, str]] = {
    'cat': {
        'tail1': 'tail_02',
        'tail2': 'tail_03',
    },
    'wolf': {
        'tail': 'tail_01',
        'real_tail': 'tail_03',
    },
    'horse': {
        'tail': 'tail_02',
    },
}

# Rest-pose pitch alignment (degrees, applied in target component space before legacy delta_cs)
# for species bones whose vanilla model geometry hangs downward in rest pose while legacy
# Mannequin-style animal skeletons have horizontal (0 deg) reference tails.
BONE_REF_ALIGN_PITCH_DEG: dict[str, dict[str, float]] = {
    'cat': {
        'tail1': -39.8,
        'tail2': -82.9,
    },
    'wolf': {
        'tail': -54.0,
        'real_tail': -54.0,
    },
}

# Reference hip/pelvis bone pair used to compute proportional pelvis translation scale (dst / src).
_SCALE_REF_BONES: dict[str, tuple[str, str]] = {
    'biped_rigid': ('thigh_l', 'left_leg'),
    'biped_bend': ('thigh_l', 'left_leg'),
    'quadruped': ('pelvis', 'pelvis'),
    'cat': ('pelvis', 'pelvis'),
    'horse': ('pelvis', 'pelvis'),
    'wolf': ('pelvis', 'pelvis'),
}

# Optional child bones whose local translation relative to pelvis is also retargeted
# (all independent quadruped skeletons use ANIMATION_RELATIVE on non-root bones).
_TRANSLATED_OPTIONAL_BONES: dict[str, dict[str, str]] = {
    'cat': {
        'tail1': 'tail_01',
    },
}

# Rigid leg box bottom corners (in bone local cm) used for per-frame ground-contact lift on single-segment rigs.
_HORSE_LEG_CORNERS: dict[str, tuple[tuple[float, float, float], ...]] = {
    'left_front_leg': ((-14.0, -6.5, -68.7), (13.0, -6.5, -68.7), (-14.0, 20.0, -68.7), (13.0, 20.0, -68.7)),
    'right_front_leg': ((-14.0, -20.0, -68.7), (13.0, -20.0, -68.7), (-14.0, 6.5, -68.7), (13.0, 6.5, -68.7)),
    'left_hind_leg': ((-20.0, -6.5, -68.7), (6.5, -6.5, -68.7), (-20.0, 20.0, -68.7), (6.5, 20.0, -68.7)),
    'right_hind_leg': ((-20.0, -20.0, -68.7), (6.5, -20.0, -68.7), (-20.0, 6.5, -68.7), (6.5, 6.5, -68.7)),
}

# Cat lying-pose clearance margin (cm): half torso/head/leg thickness when rolled onto side.
_CAT_LYING_MIN_PELVIS_Z = 12.8


def profile_skeleton_path(profile: str, library_root: str = DEFAULT_LIBRARY_ROOT) -> str:
    core = core_skeleton_paths(library_root)
    if profile in core:
        return core[profile]
    root = validate_game_path(library_root)
    if profile == 'quadruped':
        return f'{root}/Quadruped/pig/SK_pig'
    if profile == 'cat':
        return f'{root}/Quadruped/cat/SK_cat'
    if profile == 'horse':
        return f'{root}/Quadruped/horse/SK_horse'
    if profile == 'wolf':
        return f'{root}/Quadruped/wolf/SK_wolf'
    raise ValueError(f'Unknown migration profile: {profile!r}')


@dataclass(frozen=True)
class MigrationSpec:
    id: str
    source_rel: str
    profile: str
    yaw_fix_deg: float = 0.0
    target_rel: str | None = None


# The 6 pilot animations covering vanilla rigid, +Y mocap walk (Smooth & Segment),
# +Y turn-in-place, and quadruped vanilla walk.
PILOT_MIGRATIONS: tuple[MigrationSpec, ...] = (
    MigrationSpec('mc_idle', 'Core/MC_原版_idle', 'biped_rigid', 0.0),
    MigrationSpec('mc_walk', 'Core/MC_原版_walk', 'biped_rigid', 0.0),
    MigrationSpec('mc_run', 'Core/MC_原版_run', 'biped_rigid', 0.0),
    MigrationSpec('mocap_walk', '动捕/M_Neutral_Walk_Loop_F', 'biped_bend', -90.0),
    MigrationSpec('mocap_turn90', '动捕/leftturn90', 'biped_bend', -90.0),
    MigrationSpec('pig_walk', '原版/猪_原版_walk', 'quadruped', 0.0),
)


def _quat_inv(q):
    import unreal

    qn = unreal.Quat(q.x, q.y, q.z, q.w)
    qn.normalize()
    return unreal.Quat(-qn.x, -qn.y, -qn.z, qn.w)


def _quat_scale(q, alpha: float):
    import unreal

    qn = unreal.Quat(q.x, q.y, q.z, q.w)
    qn.normalize()
    if qn.w < 0.0:
        qn = unreal.Quat(-qn.x, -qn.y, -qn.z, -qn.w)
    half = math.acos(min(1.0, max(-1.0, qn.w)))
    if half < 1e-6:
        return unreal.Quat(0.0, 0.0, 0.0, 1.0)
    s = math.sin(half * alpha) / math.sin(half)
    out = unreal.Quat(qn.x * s, qn.y * s, qn.z * s, math.cos(half * alpha))
    out.normalize()
    return out


def _make_transform(pos, quat, scale=None):
    import unreal

    t = unreal.Transform()
    t.translation = pos
    t.rotation = quat
    t.scale3d = scale if scale is not None else unreal.Vector(1.0, 1.0, 1.0)
    return t


def _read_skeleton_hierarchy(skeleton, anim_seq):
    """Return `(ordered_bone_names, parent_map, local_ref_map, cs_ref_map)` from `USkeleton`."""
    import unreal

    rp = skeleton.get_reference_pose()
    bone_names = [str(n) for n in (rp.get_bone_names() or ())]
    bone_set = set(bone_names)

    parent_map: dict[str, str | None] = {}
    local_ref: dict[str, object] = {}
    cs_ref: dict[str, object] = {}

    for bn in bone_names:
        local_ref[bn] = rp.get_bone_pose(bn, unreal.AnimPoseSpaces.LOCAL)
        cs_ref[bn] = rp.get_bone_pose(bn, unreal.AnimPoseSpaces.WORLD)
        path = [str(n) for n in (unreal.AnimationLibrary.find_bone_path_to_root(anim_seq, bn) or ())]
        # find_bone_path_to_root returns [bn, parent, ..., root]
        parent = path[1] if len(path) >= 2 and path[1] in bone_set else None
        parent_map[bn] = parent

    # Ensure strict parent-before-child topological ordering.
    ordered: list[str] = []
    visited: set[str] = set()

    def visit(name: str):
        if name in visited:
            return
        par = parent_map.get(name)
        if par is not None and par not in visited:
            visit(par)
        visited.add(name)
        ordered.append(name)

    for bn in bone_names:
        visit(bn)

    return ordered, parent_map, local_ref, cs_ref


def _extract_source_float_curves(src_anim, frame_count: int) -> dict[str, list[float]]:
    import unreal

    dm = unreal.load_object(None, src_anim.get_editor_property('data_model_interface').get_path_name())
    rate = dm.get_frame_rate()
    fps = rate.numerator / rate.denominator if rate.denominator > 0 else 30.0
    opts = unreal.AnimPoseEvaluationOptions()
    opts.extract_root_motion = False
    opts.evaluate_curves = True

    pose0 = unreal.AnimPoseExtensions.get_anim_pose_at_frame(src_anim, 0, opts)
    curve_names = [str(c) for c in (pose0.get_curve_names() or ()) if not str(c).startswith('_mc_')]
    if not curve_names:
        return {}

    result: dict[str, list[float]] = {c: [] for c in curve_names}
    for f in range(frame_count + 1):
        pose = pose0 if f == 0 else unreal.AnimPoseExtensions.get_anim_pose_at_frame(src_anim, f, opts)
        for cname in curve_names:
            result[cname].append(float(pose.get_curve_weight(cname)))
    return result


def migrate_animation(
    source_anim_path: str,
    target_anim_path: str,
    *,
    profile: str,
    yaw_fix_deg: float = 0.0,
    target_skeleton_path: str | None = None,
    library_root: str = DEFAULT_LIBRARY_ROOT,
    scale_root_motion: bool = False,
) -> dict:
    """Retarget a legacy AnimSequence onto a built-in Mob Library skeleton via component-space delta rotations."""
    import unreal
    from mineprep.animation import write_anim_tracks

    if profile not in BONE_MAPS:
        raise ValueError(f'Unknown migration profile: {profile!r} (expected {sorted(BONE_MAPS)})')

    lib = unreal.EditorAssetLibrary
    src_path = source_anim_path.split('.')[0]
    dst_path = target_anim_path.split('.')[0]
    dst_folder, dst_name = dst_path.rsplit('/', 1)
    validate_game_path(dst_folder)

    src_anim = unreal.load_asset(src_path)
    if not isinstance(src_anim, unreal.AnimSequence):
        raise ValueError(f'Source asset is not an AnimSequence: {src_path}')
    src_skel = src_anim.get_skeleton()
    if src_skel is None:
        raise ValueError(f'Source AnimSequence has no Skeleton: {src_path}')

    skel_path = target_skeleton_path or profile_skeleton_path(profile, library_root)
    dst_skel = unreal.load_asset(skel_path)
    if not isinstance(dst_skel, unreal.Skeleton):
        raise ValueError(f'Target Skeleton not found: {skel_path}')

    base_map = BONE_MAPS[profile]
    src_rp = src_skel.get_reference_pose()
    src_bone_set = {str(n) for n in (src_rp.get_bone_names() or ())}
    missing_src = sorted({sb for sb in base_map.values() if sb not in src_bone_set})
    if missing_src:
        raise ValueError(f'Source skeleton {src_skel.get_name()} missing mapped bones: {missing_src}')

    bone_map = dict(base_map)
    for dst_b, src_b in OPTIONAL_BONE_MAPS.get(profile, {}).items():
        if src_b in src_bone_set:
            bone_map[dst_b] = src_b

    # Read source timing & root motion metadata before creating destination so DataModel
    # and PlatformTargetFrameRate initialize to exact `src_rate` (prevents UE compression SubFrame assert).
    src_dm = unreal.load_object(None, src_anim.get_editor_property('data_model_interface').get_path_name())
    frame_count = max(1, int(src_dm.get_number_of_frames()))
    src_rate = src_dm.get_frame_rate()
    src_rate_tuple = (int(src_rate.numerator), int(src_rate.denominator))

    # Create or reuse destination AnimSequence with strict ownership & frame-rate checks
    # (never hijack untagged foreign assets or delete-and-recreate in place).
    from mineprep import sequencer_tools

    created = False
    if lib.does_asset_exist(dst_path):
        dst_anim = unreal.load_asset(dst_path)
        if not isinstance(dst_anim, unreal.AnimSequence):
            raise ValueError(f'Destination is not an AnimSequence: {dst_path}')
        existing_src = str(lib.get_metadata_tag(dst_anim, MIGRATION_SOURCE_TAG) or '')
        if existing_src != src_path:
            raise ValueError(
                f'Foreign or differently-sourced AnimSequence at {dst_path} '
                f'(existing {MIGRATION_SOURCE_TAG}={existing_src!r}, expected={src_path!r})'
            )
        if dst_anim.get_skeleton() != dst_skel:
            raise ValueError(
                f'Existing AnimSequence skeleton mismatch at {dst_path}: '
                f'{dst_anim.get_skeleton().get_path_name()} != {dst_skel.get_path_name()}'
            )
        dm_cur = unreal.load_object(None, dst_anim.get_editor_property('data_model_interface').get_path_name())
        cur_dm_rate = (int(dm_cur.get_frame_rate().numerator), int(dm_cur.get_frame_rate().denominator))
        ptfr = dst_anim.get_editor_property('platform_target_frame_rate').get_editor_property('default')
        cur_ptfr = (int(ptfr.numerator), int(ptfr.denominator))
        if cur_dm_rate != src_rate_tuple or cur_ptfr != src_rate_tuple:
            raise ValueError(
                f'Existing AnimSequence frame rate mismatch at {dst_path}: '
                f'existing data={cur_dm_rate} platform={cur_ptfr}, expected={src_rate_tuple}; '
                f'export to a new path and replace explicitly after review'
            )
    else:
        dst_anim = sequencer_tools._create_anim_sequence(
            dst_path,
            dst_skel,
            rate=src_rate,
            preview_mesh=dst_skel.get_skeleton_preview_mesh(),
        )
        if not isinstance(dst_anim, unreal.AnimSequence):
            raise RuntimeError(f'Failed to create AnimSequence: {dst_path}')
        created = True

    dst_order, dst_parents, dst_local_ref, dst_cs_ref = _read_skeleton_hierarchy(dst_skel, dst_anim)

    trans_opt_map = {
        dst_b: src_b
        for dst_b, src_b in _TRANSLATED_OPTIONAL_BONES.get(profile, {}).items()
        if dst_b in dst_local_ref and src_b in src_bone_set
    }

    # Source reference pose in Component Space (already faces +X on legacy MC_Skeleton & 猪_Body_Skeleton).
    src_ref_cs = {
        b: src_rp.get_bone_pose(b, unreal.AnimPoseSpaces.WORLD)
        for b in ({'root'} | set(bone_map.values()) | set(trans_opt_map.values()) | {_SCALE_REF_BONES[profile][0]})
        if b in src_bone_set
    }
    src_ref_inv = {b: _quat_inv(t.rotation) for b, t in src_ref_cs.items()}

    # Compute hip height ratio (dst / src) for proportional pelvis displacement without foot floating.
    src_scale_bone, dst_scale_bone = _SCALE_REF_BONES[profile]
    src_hip_z = float(src_ref_cs[src_scale_bone].translation.z) if src_scale_bone in src_ref_cs else 0.0
    dst_hip_z = float(dst_cs_ref[dst_scale_bone].translation.z) if dst_scale_bone in dst_cs_ref else 0.0
    pelvis_scale = (dst_hip_z / src_hip_z) if (src_hip_z > 1.0 and dst_hip_z > 1.0) else 1.0
    root_scale = pelvis_scale if scale_root_motion else 1.0

    q_fix = unreal.Rotator(0.0, 0.0, float(yaw_fix_deg)).quaternion()
    ref_align_q = {
        bn: unreal.Rotator(pitch=float(deg), yaw=0.0, roll=0.0).quaternion()
        for bn, deg in BONE_REF_ALIGN_PITCH_DEG.get(profile, {}).items()
    }
    src_root_ref_pos = src_ref_cs['root'].translation
    src_pelvis_ref_rel = src_ref_cs['pelvis'].translation - src_root_ref_pos
    dst_pelvis_ref_local = dst_local_ref['pelvis'].translation
    horse_leg_corner_vecs = (
        {
            bn: [unreal.Vector(x, y, z) for (x, y, z) in corners]
            for bn, corners in _HORSE_LEG_CORNERS.items()
            if bn in dst_local_ref
        }
        if profile == 'horse'
        else {}
    )

    eval_opts = unreal.AnimPoseEvaluationOptions()
    eval_opts.extract_root_motion = False
    eval_opts.evaluate_curves = False

    # Smooth cyclic 1st-harmonic Fourier helper for jitter-free looping vertical arcs.
    def _cyclic_smooth_1h(vals: list[float]) -> list[float]:
        n = len(vals) - 1
        if n <= 2:
            return list(vals)
        a0 = sum(vals[:n]) / n
        a1 = (2.0 / n) * sum(vals[i] * math.cos(2.0 * math.pi * i / n) for i in range(n))
        b1 = (2.0 / n) * sum(vals[i] * math.sin(2.0 * math.pi * i / n) for i in range(n))
        return [
            a0 + a1 * math.cos(2.0 * math.pi * i / n) + b1 * math.sin(2.0 * math.pi * i / n)
            for i in range(n + 1)
        ]

    # Preserve gentle, smooth source aerial suspension height (capped at +4.5 cm) for rigid-leg horses.
    horse_target_hoof_z: list[float] = []
    horse_damping = 1.0
    if horse_leg_corner_vecs:
        src_hoof_bones = [b for b in ('hand_l', 'hand_r', 'foot_l', 'foot_r') if b in src_bone_set]
        if src_hoof_bones:
            src_min_zs = []
            for f in range(frame_count + 1):
                pf = unreal.AnimPoseExtensions.get_anim_pose_at_frame(src_anim, f, eval_opts)
                src_min_zs.append(
                    min(float(pf.get_bone_pose(b, unreal.AnimPoseSpaces.WORLD).translation.z) for b in src_hoof_bones)
                )
            stance_z = min(src_min_zs)
            span_z = max(src_min_zs) - stance_z
            if span_z > 12.0:
                # Gallop clip (e.g. 马_run): softly damp rigid-body pitch & smooth the aerial wave to avoid choppy bounce.
                horse_damping = 0.55
                scaled_lift = [min(5.0, max(0.0, (z - stance_z - 5.0) * pelvis_scale * 0.45)) for z in src_min_zs]
                horse_target_hoof_z = [max(0.0, v) for v in _cyclic_smooth_1h(scaled_lift)]
            else:
                horse_target_hoof_z = [0.0] * (frame_count + 1)

    animated_tracks: dict[str, list] = {bn: [] for bn in dst_order}
    horse_frame_min_hoof_z: list[float] = []
    horse_pelvis_z_raw: list[float] = []
    horse_root_rot_invs: list = []

    for frame in range(frame_count + 1):
        pose = unreal.AnimPoseExtensions.get_anim_pose_at_frame(src_anim, frame, eval_opts)

        # 1. Root track: global yaw_fix applied to both root translation and root orientation delta.
        src_root = pose.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD)
        dst_root_pos = q_fix.rotate_vector(src_root.translation - src_root_ref_pos) * root_scale
        dst_root_rot = q_fix * src_root.rotation * src_ref_inv['root']
        dst_root_rot.normalize()
        dst_root_rot_inv = _quat_inv(dst_root_rot)

        cs_rot: dict[str, object] = {'root': dst_root_rot}
        cs_pos: dict[str, object] = {'root': dst_root_pos}
        animated_tracks['root'].append(_make_transform(dst_root_pos, dst_root_rot))

        # 2. Pelvis track: world-space hip offset relative to root, converted into target root space.
        src_pelvis = pose.get_bone_pose('pelvis', unreal.AnimPoseSpaces.WORLD)
        pelvis_delta_world = q_fix.rotate_vector(src_pelvis.translation - src_root.translation) - src_pelvis_ref_rel
        dst_pelvis_local_pos = dst_pelvis_ref_local + dst_root_rot_inv.rotate_vector(
            pelvis_delta_world * pelvis_scale
        )
        pelvis_delta_q = q_fix * src_pelvis.rotation * src_ref_inv['pelvis']
        if horse_damping < 0.999:
            pelvis_delta_q = _quat_scale(pelvis_delta_q, horse_damping)
        dst_pelvis_cs_rot = pelvis_delta_q * dst_cs_ref['pelvis'].rotation
        dst_pelvis_cs_rot.normalize()
        dst_pelvis_local_rot = dst_root_rot_inv * dst_pelvis_cs_rot
        dst_pelvis_local_rot.normalize()
        dst_pelvis_cs_pos = dst_root_pos + dst_root_rot.rotate_vector(dst_pelvis_local_pos)

        # Keep cat lying poses flush on top of Z=0 (avoid sinking rolled torso/head/tail underground).
        if profile == 'cat' and abs(dst_pelvis_cs_rot.rotator().roll) > 45.0:
            if dst_pelvis_cs_pos.z < _CAT_LYING_MIN_PELVIS_Z:
                lift_z = _CAT_LYING_MIN_PELVIS_Z - dst_pelvis_cs_pos.z
                dst_pelvis_local_pos = dst_pelvis_local_pos + dst_root_rot_inv.rotate_vector(
                    unreal.Vector(0.0, 0.0, lift_z)
                )
                dst_pelvis_cs_pos = dst_root_pos + dst_root_rot.rotate_vector(dst_pelvis_local_pos)

        cs_rot['pelvis'] = dst_pelvis_cs_rot
        cs_pos['pelvis'] = dst_pelvis_cs_pos
        pelvis_cs_inv = _quat_inv(dst_pelvis_cs_rot)
        animated_tracks['pelvis'].append(_make_transform(dst_pelvis_local_pos, dst_pelvis_local_rot))

        # 3. Remaining bones in parent-before-child topological order.
        for bn in dst_order:
            if bn in ('root', 'pelvis'):
                continue
            par = dst_parents[bn]
            par_cs = cs_rot[par]
            local_pos = dst_local_ref[bn].translation
            src_pos_b = trans_opt_map.get(bn)
            if src_pos_b is not None and par == 'pelvis':
                src_pt = pose.get_bone_pose(src_pos_b, unreal.AnimPoseSpaces.WORLD).translation
                rel_pose_pelvis = pelvis_cs_inv.rotate_vector(q_fix.rotate_vector(src_pt - src_pelvis.translation))
                rel_ref_pelvis = src_ref_cs[src_pos_b].translation - src_ref_cs['pelvis'].translation
                local_pos = local_pos + (rel_pose_pelvis - rel_ref_pelvis) * pelvis_scale
            cs_pos[bn] = cs_pos[par] + par_cs.rotate_vector(local_pos)

            src_b = bone_map.get(bn)
            if src_b is not None:
                src_t = pose.get_bone_pose(src_b, unreal.AnimPoseSpaces.WORLD)
                delta_cs = q_fix * src_t.rotation * src_ref_inv[src_b]
                if horse_damping < 0.999 and bn == 'body':
                    delta_cs = _quat_scale(delta_cs, horse_damping)
                q_align = ref_align_q.get(bn)
                ref_rot = (q_align * dst_cs_ref[bn].rotation) if q_align is not None else dst_cs_ref[bn].rotation
                target_cs = delta_cs * ref_rot
                target_cs.normalize()
                local_q = _quat_inv(par_cs) * target_cs
                local_q.normalize()
                cs_rot[bn] = target_cs
                animated_tracks[bn].append(_make_transform(local_pos, local_q))
            else:
                local_ref_t = dst_local_ref[bn]
                target_cs = par_cs * local_ref_t.rotation
                target_cs.normalize()
                cs_rot[bn] = target_cs
                animated_tracks[bn].append(_make_transform(local_pos, local_ref_t.rotation))

        # 4. Record lowest rigid-horse hoof height for smooth cyclic ground-contact pass below.
        if horse_leg_corner_vecs:
            min_hoof_z = min(
                (cs_pos[leg] + cs_rot[leg].rotate_vector(corner)).z
                for leg, corners in horse_leg_corner_vecs.items()
                for corner in corners
            )
            horse_frame_min_hoof_z.append(float(min_hoof_z))
            horse_pelvis_z_raw.append(float(dst_pelvis_cs_pos.z))
            horse_root_rot_invs.append(dst_root_rot_inv)

    # Apply silky-smooth cyclic vertical lift for single-segment rigid horses (eliminates choppy frame jumps).
    if horse_leg_corner_vecs and horse_frame_min_hoof_z:
        raw_lifts = [
            max(0.0, (horse_target_hoof_z[f] if f < len(horse_target_hoof_z) else 0.0) - horse_frame_min_hoof_z[f])
            for f in range(frame_count + 1)
        ]
        target_pelvis_z = [horse_pelvis_z_raw[f] + raw_lifts[f] for f in range(frame_count + 1)]
        smooth_pelvis_z = _cyclic_smooth_1h(target_pelvis_z) if horse_damping < 0.999 else target_pelvis_z
        # Ensure smoothed curve never lets any stance hoof sink more than 1.5 cm below Z=0.
        worst_dip = min(
            horse_frame_min_hoof_z[f] + (smooth_pelvis_z[f] - horse_pelvis_z_raw[f])
            for f in range(frame_count + 1)
        )
        bias = max(0.0, -worst_dip - 1.0)
        for f in range(frame_count + 1):
            dz = (smooth_pelvis_z[f] - horse_pelvis_z_raw[f]) + bias
            if abs(dz) > 1e-4:
                cur_t = animated_tracks['pelvis'][f]
                new_pos = cur_t.translation + horse_root_rot_invs[f].rotate_vector(unreal.Vector(0.0, 0.0, dz))
                animated_tracks['pelvis'][f] = _make_transform(new_pos, cur_t.rotation)

    # Preserve source float curves if any exist.
    float_curves = _extract_source_float_curves(src_anim, frame_count)

    reference = {bn: {'local': dst_local_ref[bn]} for bn in dst_order}
    write_anim_tracks(dst_anim, reference, animated_tracks, frame_count, float_curves=float_curves, save=False)

    # Copy all AnimNotify / AnimNotifyState tracks & events idempotently (preserves trigger time, duration, Pose Search & foley).
    src_notify_count = len(unreal.AnimationLibrary.get_animation_notify_events(src_anim) or ())
    if src_notify_count > 0:
        unreal.AnimationLibrary.copy_anim_notifies_from_sequence(src_anim, dst_anim, delete_existing_notifies=True)
    else:
        unreal.AnimationLibrary.remove_all_animation_notify_tracks(dst_anim)
    dst_notify_count = len(unreal.AnimationLibrary.get_animation_notify_events(dst_anim) or ())

    # Copy root-motion and interpolation settings cleanly.
    for prop in ('enable_root_motion', 'root_motion_root_lock', 'force_root_lock', 'interpolation'):
        try:
            dst_anim.set_editor_property(prop, src_anim.get_editor_property(prop))
        except Exception:
            pass

    lib.set_metadata_tag(dst_anim, MIGRATION_SOURCE_TAG, src_path)
    lib.set_metadata_tag(dst_anim, MIGRATION_PROFILE_TAG, profile)
    lib.set_metadata_tag(dst_anim, MIGRATION_YAW_TAG, f'{float(yaw_fix_deg):.4g}')
    lib.set_metadata_tag(dst_anim, MIGRATION_VERSION_TAG, MIGRATION_VERSION)
    if not lib.save_loaded_asset(dst_anim):
        raise RuntimeError(f'Failed to save migrated AnimSequence: {dst_path}')

    return {
        'source': src_path,
        'target': dst_path,
        'skeleton': skel_path,
        'profile': profile,
        'yaw_fix_deg': float(yaw_fix_deg),
        'frames': frame_count,
        'fps': f'{src_rate.numerator}/{src_rate.denominator}',
        'pelvis_scale': round(pelvis_scale, 4),
        'created': created,
        'curves': sorted(float_curves.keys()),
        'notifies': dst_notify_count,
    }


def migrate_pilot_animations(
    *,
    specs=PILOT_MIGRATIONS,
    legacy_root: str = DEFAULT_LEGACY_ANIM_ROOT,
    new_root: str = DEFAULT_NEW_ANIM_ROOT,
    library_root: str = DEFAULT_LIBRARY_ROOT,
) -> dict:
    """Run the 6-clip pilot animation migration into `new_root` (default `/Game/Mineprep/生物模型rigs/Anim`)."""
    results = {}
    errors = {}
    for spec in specs:
        src = f'{legacy_root.rstrip("/")}/{spec.source_rel}'
        dst = f'{new_root.rstrip("/")}/{spec.target_rel or spec.source_rel}'
        try:
            results[spec.id] = migrate_animation(
                src,
                dst,
                profile=spec.profile,
                yaw_fix_deg=spec.yaw_fix_deg,
                library_root=library_root,
            )
        except Exception as exc:
            errors[spec.id] = str(exc)
    return {'migrated': results, 'errors': errors}


_LEGACY_SKEL_DEFAULT_PROFILE = {
    'MC_Skeleton': 'biped_auto',
    '铁傀儡_Body_Skeleton': 'biped_auto',
    '骷髅_Body_Skeleton': 'biped_rigid',
    '猪_Body_Skeleton': 'quadruped',
    '猫_Body_Skeleton': 'cat',
    '马_Body_Skeleton': 'horse',
    '狼_Body_Skeleton': 'wolf',
}

# Source folders whose animations were authored in +Y-forward UEFN/Mixamo space (including Reface_Start pivots).
_PLUS_Y_FOLDERS = frozenset({'动捕', 'Mixamo'})

# Legacy clips excluded from the default migrated library (defective source motion or superseded by authored clips).
_EXCLUDED_LEGACY_RELS: dict[str, str] = {
    '猪_idle': 'redundant_with_vanilla_pig_idle',
    '猪_walk': 'defective_legacy_source_torso_roll',
    '猪_jog': 'defective_legacy_source_torso_roll',
    '猪_run': 'defective_legacy_source_torso_roll',
    '原版/猫_原版_坐idle': 'superseded_by_authored_clip',
    '原版/铁傀儡_原版_walk': 'superseded_by_authored_clip',
}


def _quat_angle_deg(q1, q2) -> float:
    dot = abs(q1.x * q2.x + q1.y * q2.y + q1.z * q2.z + q1.w * q2.w)
    return math.degrees(2.0 * math.acos(min(1.0, max(0.0, dot))))


def classify_legacy_animations(legacy_root: str = DEFAULT_LEGACY_ANIM_ROOT) -> tuple[list[MigrationSpec], dict[str, str]]:
    """Scan `legacy_root` and return `(migratable_specs, skipped_reasons)`."""
    import unreal

    lib = unreal.EditorAssetLibrary
    root = legacy_root.rstrip('/')
    assets = sorted(lib.list_assets(root, recursive=True))
    opts = unreal.AnimPoseEvaluationOptions()
    opts.extract_root_motion = False

    specs: list[MigrationSpec] = []
    skipped: dict[str, str] = {}
    skel_cache: dict[str, tuple[set[str], float, dict]] = {}

    for asset_path in assets:
        ad = lib.find_asset_data(asset_path)
        if str(ad.asset_class_path.asset_name) != 'AnimSequence':
            continue
        pkg = asset_path.split('.')[0]
        rel = pkg.replace(root + '/', '')

        if rel in _EXCLUDED_LEGACY_RELS:
            skipped[rel] = _EXCLUDED_LEGACY_RELS[rel]
            continue

        sk_tag = str(ad.get_tag_value('Skeleton') or '').strip()
        sk_pkg = sk_tag.split("'")[-2].split('.')[0] if "'" in sk_tag else sk_tag.split('.')[0]
        if not sk_pkg or sk_pkg == 'None' or not lib.does_asset_exist(sk_pkg):
            skipped[rel] = 'missing_skeleton'
            continue

        seq = unreal.load_asset(pkg)
        sk = seq.get_skeleton() if isinstance(seq, unreal.AnimSequence) else None
        if sk is None:
            skipped[rel] = 'missing_skeleton'
            continue

        sk_name = sk.get_name()
        base_profile = _LEGACY_SKEL_DEFAULT_PROFILE.get(sk_name)
        if base_profile is None:
            skipped[rel] = f'unsupported_legacy_skeleton:{sk_name}'
            continue

        if sk_name not in skel_cache:
            rp = sk.get_reference_pose()
            bset = {str(n) for n in (rp.get_bone_names() or ())}
            ref_ry = float(rp.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD).rotation.rotator().yaw)
            ref_loc = {
                b: rp.get_bone_pose(b, unreal.AnimPoseSpaces.LOCAL).rotation
                for b in ('lowerarm_l', 'lowerarm_r', 'calf_l', 'calf_r', 'spine_02', 'spine_03')
                if b in bset
            }
            skel_cache[sk_name] = (bset, ref_ry, ref_loc)

        bset, ref_ry, ref_loc = skel_cache[sk_name]
        dm = unreal.load_object(None, seq.get_editor_property('data_model_interface').get_path_name())
        nf = int(dm.get_number_of_frames()) if dm else 0
        if nf <= 0:
            skipped[rel] = 'empty_animation'
            continue

        # Determine profile (rigid vs bend for biped_auto) by actual elbow/knee/upper-spine flexion.
        if base_profile == 'biped_auto':
            max_bend = 0.0
            step = max(1, nf // 12)
            for f in range(0, nf + 1, step):
                pf = unreal.AnimPoseExtensions.get_anim_pose_at_frame(seq, f, opts)
                for b, rq in ref_loc.items():
                    max_bend = max(max_bend, _quat_angle_deg(pf.get_bone_pose(b, unreal.AnimPoseSpaces.LOCAL).rotation, rq))
            profile = 'biped_bend' if max_bend > 2.0 else 'biped_rigid'
        else:
            profile = base_profile

        # Determine per-source yaw calibration without guessing from velocity.
        top_folder = rel.split('/')[0] if '/' in rel else ''
        if top_folder in _PLUS_Y_FOLDERS:
            yaw_fix = -90.0
        else:
            p0 = unreal.AnimPoseExtensions.get_anim_pose_at_frame(seq, 0, opts)
            ry0 = float(p0.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD).rotation.rotator().yaw)
            dyaw = ((ry0 - ref_ry + 180.0) % 360.0) - 180.0
            if abs(dyaw) <= 20.0:
                yaw_fix = 0.0
            elif abs(dyaw - 90.0) <= 30.0:
                yaw_fix = -90.0
            else:
                skipped[rel] = f'unusual_root_yaw_offset:{dyaw:.1f}deg'
                continue

        specs.append(MigrationSpec(id=rel, source_rel=rel, profile=profile, yaw_fix_deg=yaw_fix))

    return specs, skipped


def migrate_all_legacy_animations(
    *,
    legacy_root: str = DEFAULT_LEGACY_ANIM_ROOT,
    new_root: str = DEFAULT_NEW_ANIM_ROOT,
    library_root: str = DEFAULT_LIBRARY_ROOT,
    only_rels=None,
) -> dict:
    """Batch-migrate all supported legacy animations into `new_root`, cleanly skipping broken/unsupported clips."""
    import gc
    import unreal

    specs, skipped = classify_legacy_animations(legacy_root=legacy_root)
    if only_rels is not None:
        wanted = set(only_rels)
        specs = [s for s in specs if s.source_rel in wanted]

    migrated = {}
    errors = {}
    for idx, spec in enumerate(specs, 1):
        src = f'{legacy_root.rstrip("/")}/{spec.source_rel}'
        dst = f'{new_root.rstrip("/")}/{spec.target_rel or spec.source_rel}'
        try:
            migrated[spec.source_rel] = migrate_animation(
                src,
                dst,
                profile=spec.profile,
                yaw_fix_deg=spec.yaw_fix_deg,
                library_root=library_root,
            )
        except Exception as exc:
            errors[spec.source_rel] = str(exc)
        if idx % 25 == 0:
            gc.collect()
            unreal.SystemLibrary.collect_garbage()

    return {
        'new_root': new_root,
        'migrated_count': len(migrated),
        'skipped_count': len(skipped),
        'error_count': len(errors),
        'migrated': migrated,
        'skipped': skipped,
        'errors': errors,
    }


def _facing_deg_from_lr(left_pos, right_pos) -> float:
    """Compute horizontal facing yaw in UE (+X=0°, +Y=+90°, -Y=-90°) from Left->Right hip vector."""
    rx = float(right_pos.x - left_pos.x)
    ry = float(right_pos.y - left_pos.y)
    return math.degrees(math.atan2(-rx, ry))


def audit_migrated_animation(source_path: str, target_path: str, *, yaw_fix_deg: float = 0.0) -> dict:
    """Compare source (with expected yaw_fix) vs migrated AnimSequence across all frames."""
    import unreal

    src_anim = unreal.load_asset(source_path.split('.')[0])
    dst_anim = unreal.load_asset(target_path.split('.')[0])
    src_dm = unreal.load_object(None, src_anim.get_editor_property('data_model_interface').get_path_name())
    dst_dm = unreal.load_object(None, dst_anim.get_editor_property('data_model_interface').get_path_name())
    nf = int(dst_dm.get_number_of_frames())
    assert nf == int(src_dm.get_number_of_frames()), 'Frame count mismatch'

    opts = unreal.AnimPoseEvaluationOptions()
    opts.extract_root_motion = False

    q_fix = unreal.Rotator(0.0, 0.0, float(yaw_fix_deg)).quaternion()
    src_rp = src_anim.get_skeleton().get_reference_pose()
    src_r0_ref = src_rp.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD).translation

    dst_bones = {str(n) for n in dst_anim.get_skeleton().get_reference_pose().get_bone_names()}
    l_hip = 'left_leg' if 'left_leg' in dst_bones else 'left_hind_leg'
    r_hip = 'right_leg' if 'right_leg' in dst_bones else 'right_hind_leg'
    foot_bones = [b for b in ('left_foot', 'right_foot') if b in dst_bones]

    max_root_pos_err = 0.0
    min_foot_z = float('inf')
    max_foot_z = float('-inf')
    src_facing_0 = dst_facing_0 = src_facing_n = dst_facing_n = 0.0
    dst_droot = (0.0, 0.0, 0.0)
    src_droot_rot = (0.0, 0.0, 0.0)

    r_dst_0 = None
    r_src_0 = None
    for f in range(nf + 1):
        ps = unreal.AnimPoseExtensions.get_anim_pose_at_frame(src_anim, f, opts)
        pd = unreal.AnimPoseExtensions.get_anim_pose_at_frame(dst_anim, f, opts)
        sr = q_fix.rotate_vector(ps.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD).translation - src_r0_ref)
        dr = pd.get_bone_pose('root', unreal.AnimPoseSpaces.WORLD).translation
        err = math.sqrt((sr.x - dr.x) ** 2 + (sr.y - dr.y) ** 2 + (sr.z - dr.z) ** 2)
        if err > max_root_pos_err:
            max_root_pos_err = err

        if f == 0:
            r_src_0, r_dst_0 = sr, dr
            sl = q_fix.rotate_vector(ps.get_bone_pose('thigh_l', unreal.AnimPoseSpaces.WORLD).translation)
            sr_h = q_fix.rotate_vector(ps.get_bone_pose('thigh_r', unreal.AnimPoseSpaces.WORLD).translation)
            src_facing_0 = _facing_deg_from_lr(sl, sr_h)
            dst_facing_0 = _facing_deg_from_lr(
                pd.get_bone_pose(l_hip, unreal.AnimPoseSpaces.WORLD).translation,
                pd.get_bone_pose(r_hip, unreal.AnimPoseSpaces.WORLD).translation,
            )
        if f == nf:
            dst_droot = (round(dr.x - r_dst_0.x, 2), round(dr.y - r_dst_0.y, 2), round(dr.z - r_dst_0.z, 2))
            src_droot_rot = (round(sr.x - r_src_0.x, 2), round(sr.y - r_src_0.y, 2), round(sr.z - r_src_0.z, 2))
            sl = q_fix.rotate_vector(ps.get_bone_pose('thigh_l', unreal.AnimPoseSpaces.WORLD).translation)
            sr_h = q_fix.rotate_vector(ps.get_bone_pose('thigh_r', unreal.AnimPoseSpaces.WORLD).translation)
            src_facing_n = _facing_deg_from_lr(sl, sr_h)
            dst_facing_n = _facing_deg_from_lr(
                pd.get_bone_pose(l_hip, unreal.AnimPoseSpaces.WORLD).translation,
                pd.get_bone_pose(r_hip, unreal.AnimPoseSpaces.WORLD).translation,
            )
        for fb in foot_bones:
            fz = float(pd.get_bone_pose(fb, unreal.AnimPoseSpaces.WORLD).translation.z)
            min_foot_z = min(min_foot_z, fz)
            max_foot_z = max(max_foot_z, fz)

    return {
        'frames': nf,
        'max_root_pos_err_cm': round(max_root_pos_err, 4),
        'expected_droot': src_droot_rot,
        'actual_droot': dst_droot,
        'src_facing_fixed': (round(src_facing_0, 1), round(src_facing_n, 1)),
        'dst_facing': (round(dst_facing_0, 1), round(dst_facing_n, 1)),
        'foot_z_range_cm': (round(min_foot_z, 2), round(max_foot_z, 2)) if foot_bones else None,
    }
