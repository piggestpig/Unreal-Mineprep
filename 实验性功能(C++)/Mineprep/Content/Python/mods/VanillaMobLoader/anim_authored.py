"""Original MC-style procedural / authored AnimSequences for the built-in Mob Library."""
from __future__ import annotations

import math

from mineprep.model import validate_game_path
from .library_builder import DEFAULT_LIBRARY_ROOT, core_skeleton_paths

AUTHOR_VERSION = '1'
AUTHOR_SOURCE_TAG = 'Mineprep.AnimAuthor.Source'
AUTHOR_VERSION_TAG = 'Mineprep.AnimAuthor.Version'
DEFAULT_ANIM_ROOT = '/Game/Mineprep/生物模型rigs/Anim'
_IRON_GOLEM_WALK_SPEED_CM_S = 200.0


def _quat_inv(q):
    import unreal

    qn = unreal.Quat(q.x, q.y, q.z, q.w)
    qn.normalize()
    return unreal.Quat(-qn.x, -qn.y, -qn.z, qn.w)


def _rot_q(*, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0):
    import unreal

    q = unreal.Rotator(pitch=float(pitch), yaw=float(yaw), roll=float(roll)).quaternion()
    q.normalize()
    return q


def _make_transform(pos, quat, scale=None):
    import unreal

    t = unreal.Transform()
    t.translation = pos
    t.rotation = quat
    t.scale3d = scale if scale is not None else unreal.Vector(1.0, 1.0, 1.0)
    return t


def _read_skeleton_hierarchy(skeleton, anim_seq):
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
        parent_map[bn] = path[1] if len(path) >= 2 and path[1] in bone_set else None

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


def _prepare_authored_sequence(target_path: str, skeleton, *, fps: int, author_id: str):
    import unreal
    from mineprep import sequencer_tools

    lib = unreal.EditorAssetLibrary
    dst_path = target_path.split('.')[0]
    dst_folder = dst_path.rsplit('/', 1)[0]
    validate_game_path(dst_folder)
    rate = unreal.FrameRate(int(fps), 1)
    rate_tuple = (int(fps), 1)

    created = False
    if lib.does_asset_exist(dst_path):
        dst_anim = unreal.load_asset(dst_path)
        if not isinstance(dst_anim, unreal.AnimSequence):
            raise ValueError(f'Destination is not an AnimSequence: {dst_path}')
        existing_author = str(lib.get_metadata_tag(dst_anim, AUTHOR_SOURCE_TAG) or '')
        if existing_author != author_id:
            raise ValueError(
                f'Foreign or non-authored AnimSequence at {dst_path} '
                f'(existing {AUTHOR_SOURCE_TAG}={existing_author!r}, expected={author_id!r})'
            )
        if dst_anim.get_skeleton() != skeleton:
            raise ValueError(
                f'Skeleton mismatch at {dst_path}: '
                f'{dst_anim.get_skeleton().get_path_name()} != {skeleton.get_path_name()}'
            )
        dm = unreal.load_object(None, dst_anim.get_editor_property('data_model_interface').get_path_name())
        cur_dm = (int(dm.get_frame_rate().numerator), int(dm.get_frame_rate().denominator))
        ptfr = dst_anim.get_editor_property('platform_target_frame_rate').get_editor_property('default')
        cur_ptfr = (int(ptfr.numerator), int(ptfr.denominator))
        if cur_dm != rate_tuple or cur_ptfr != rate_tuple:
            raise ValueError(
                f'Frame rate mismatch at {dst_path}: existing data={cur_dm} platform={cur_ptfr}, expected={rate_tuple}'
            )
    else:
        dst_anim = sequencer_tools._create_anim_sequence(
            dst_path,
            skeleton,
            rate=rate,
            preview_mesh=skeleton.get_skeleton_preview_mesh(),
        )
        if not isinstance(dst_anim, unreal.AnimSequence):
            raise RuntimeError(f'Failed to create AnimSequence: {dst_path}')
        created = True
    return dst_anim, dst_path, created


def author_cat_sit_idle(
    target_path: str = f'{DEFAULT_ANIM_ROOT}/原版/猫_原版_坐idle',
    *,
    library_root: str = DEFAULT_LIBRARY_ROOT,
    fps: int = 60,
    frame_count: int = 240,
) -> dict:
    """Author a clean, grounded MC-style sitting cat idle on independent SK_cat.

    Features planted front paws spaced clearly ahead of folded hind paws (matching
    official MC screenshots), seated butt on Z=0, lower-butt tail exit with upturned
    tip, and very slow, subtle 4-second breathing + tail-tip sway.
    """
    import unreal
    from mineprep.animation import write_anim_tracks

    lib = unreal.EditorAssetLibrary
    root = validate_game_path(library_root)
    skel_path = f'{root}/Quadruped/cat/SK_cat'
    skel = unreal.load_asset(skel_path)
    if not isinstance(skel, unreal.Skeleton):
        raise ValueError(f'Cat skeleton not found: {skel_path}')

    author_id = 'authored:cat_sit_idle'
    dst_anim, dst_path, created = _prepare_authored_sequence(target_path, skel, fps=fps, author_id=author_id)
    order, parents, local_ref, _ = _read_skeleton_hierarchy(skel, dst_anim)

    tracks: dict[str, list] = {bn: [] for bn in order}
    pelvis_ref_x = float(local_ref['pelvis'].translation.x)  # -25.0
    front_leg_y = {
        'left_front_leg': float(local_ref['left_front_leg'].translation.y),
        'right_front_leg': float(local_ref['right_front_leg'].translation.y),
    }

    for frame in range(frame_count + 1):
        theta = 2.0 * math.pi * (frame / float(frame_count))
        breath = math.sin(theta)
        tail_wave = math.sin(theta - 0.55)

        cs_pos: dict[str, object] = {}
        cs_rot: dict[str, object] = {}

        # Root stays anchored at origin.
        cs_pos['root'] = unreal.Vector(0.0, 0.0, 0.0)
        cs_rot['root'] = _rot_q()
        tracks['root'].append(_make_transform(cs_pos['root'], cs_rot['root']))

        # Pelvis sits so body rear-bottom rests flush on Z=0 at 42 deg tilt.
        pelvis_pos = unreal.Vector(pelvis_ref_x, 0.0, 20.6)
        pelvis_rot = _rot_q()
        cs_pos['pelvis'] = pelvis_pos
        cs_rot['pelvis'] = pelvis_rot
        tracks['pelvis'].append(_make_transform(pelvis_pos, pelvis_rot))

        for bn in order:
            if bn in ('root', 'pelvis'):
                continue
            par = parents[bn]
            par_pos = cs_pos[par]
            par_rot = cs_rot[par]
            par_rot_inv = _quat_inv(par_rot)

            if bn == 'body':
                target_rot = _rot_q(pitch=42.0 + 0.25 * breath)
                local_pos = local_ref[bn].translation
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = par_pos + par_rot.rotate_vector(local_pos)
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn in ('left_hind_leg', 'right_hind_leg'):
                # Fold 90 deg forward along ground, tucked slightly back so a clean gap separates hind & front paws.
                y_off = float(local_ref[bn].translation.y)
                local_pos = unreal.Vector(1.5, y_off, -5.6)
                target_rot = _rot_q(pitch=90.0)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = par_pos + par_rot.rotate_vector(local_pos)
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn in ('left_front_leg', 'right_front_leg'):
                # Place straight front legs forward under the chest with clear floor separation ahead of hind paws.
                target_rot = _rot_q(pitch=4.0)
                target_world_pos = unreal.Vector(24.5, front_leg_y[bn], 50.5)
                local_pos = par_rot_inv.rotate_vector(target_world_pos - par_pos)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = target_world_pos
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'head':
                # Calm upright gaze with barely perceptible 4-second breathing motion.
                local_pos = unreal.Vector(64.0, 0.0, 13.0)
                target_rot = _rot_q(pitch=2.0 + 0.4 * breath, yaw=0.6 * breath)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = par_pos + par_rot.rotate_vector(local_pos)
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'tail1':
                # Exit cleanly from lower-back butt corner and align SKM_cat's -39.8 deg rest slope to horizontal.
                target_world_pos = unreal.Vector(pelvis_ref_x - 14.0, 0.0, 7.5)
                local_pos = par_rot_inv.rotate_vector(target_world_pos - par_pos)
                target_rot = _rot_q(pitch=-39.8 + 0.5 * breath, yaw=1.2 * breath)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = target_world_pos
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'tail2':
                # Align SKM_cat's -82.9 deg rest slope to horizontal + 28 deg upward curl + slow gentle tail-tip sway.
                local_pos = local_ref[bn].translation
                target_rot = _rot_q(pitch=-110.9 + 1.5 * tail_wave, yaw=4.5 * tail_wave)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_pos[bn] = par_pos + par_rot.rotate_vector(local_pos)
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            else:
                local_pos = local_ref[bn].translation
                local_rot = local_ref[bn].rotation
                cs_pos[bn] = par_pos + par_rot.rotate_vector(local_pos)
                cs_rot[bn] = par_rot * local_rot
                cs_rot[bn].normalize()
                tracks[bn].append(_make_transform(local_pos, local_rot))

    reference = {bn: {'local': local_ref[bn]} for bn in order}
    write_anim_tracks(dst_anim, reference, tracks, frame_count, float_curves={}, save=False)
    unreal.AnimationLibrary.remove_all_animation_notify_tracks(dst_anim)
    cat_mesh = unreal.load_asset(f'{root}/Quadruped/cat/SKM_cat')
    if isinstance(cat_mesh, unreal.SkeletalMesh):
        dst_anim.set_preview_skeletal_mesh(cat_mesh)
    lib.set_metadata_tag(dst_anim, AUTHOR_SOURCE_TAG, author_id)
    lib.set_metadata_tag(dst_anim, AUTHOR_VERSION_TAG, AUTHOR_VERSION)
    if not lib.save_loaded_asset(dst_anim):
        raise RuntimeError(f'Failed to save authored AnimSequence: {dst_path}')

    return {
        'target': dst_path,
        'skeleton': skel_path,
        'author': author_id,
        'frames': frame_count,
        'fps': f'{fps}/1',
        'created': created,
    }


def author_iron_golem_walk(
    target_path: str = f'{DEFAULT_ANIM_ROOT}/原版/铁傀儡_原版_walk',
    *,
    library_root: str = DEFAULT_LIBRARY_ROOT,
    fps: int = 60,
    frame_count: int = 96,
) -> dict:
    """Author a weighty MC-style Iron Golem walk on SK_MC_Biped_Rigid.

    Uses restrained torso sway, weight drop and arm follow-through. Forward root
    motion preserves the legacy walk's approximately 200 cm/s travel speed.
    """
    import unreal
    from mineprep.animation import write_anim_tracks

    lib = unreal.EditorAssetLibrary
    skel_path = core_skeleton_paths(library_root)['biped_rigid']
    skel = unreal.load_asset(skel_path)
    if not isinstance(skel, unreal.Skeleton):
        raise ValueError(f'Biped rigid skeleton not found: {skel_path}')

    author_id = 'authored:iron_golem_walk'
    dst_anim, dst_path, created = _prepare_authored_sequence(target_path, skel, fps=fps, author_id=author_id)
    order, parents, local_ref, _ = _read_skeleton_hierarchy(skel, dst_anim)

    tracks: dict[str, list] = {bn: [] for bn in order}
    pelvis_ref = local_ref['pelvis'].translation

    for frame in range(frame_count + 1):
        theta = 2.0 * math.pi * (frame / float(frame_count))
        s = math.sin(theta)
        s_arm = math.sin(theta - 0.22)  # ~12 deg inertial lag for heavy iron arms
        double_drop = s * s             # peaks at both left & right full stride/contact

        cs_rot: dict[str, object] = {}

        # Move along the library's +X forward axis at the legacy speed.
        cs_rot['root'] = _rot_q()
        root_pos = unreal.Vector(_IRON_GOLEM_WALK_SPEED_CM_S * frame / fps, 0.0, 0.0)
        tracks['root'].append(_make_transform(root_pos, cs_rot['root']))

        # Pelvis carries subtle heavy weight drop (-1.8 cm) + mild roll (-0.7 deg toward stance foot).
        pelvis_pos = unreal.Vector(pelvis_ref.x, pelvis_ref.y, pelvis_ref.z - 1.8 * double_drop)
        pelvis_rot = _rot_q(pitch=0.6 * double_drop, roll=-0.7 * s)
        cs_rot['pelvis'] = pelvis_rot
        tracks['pelvis'].append(_make_transform(pelvis_pos, pelvis_rot))

        for bn in order:
            if bn in ('root', 'pelvis'):
                continue
            par = parents[bn]
            par_rot = cs_rot[par]
            par_rot_inv = _quat_inv(par_rot)
            local_pos = local_ref[bn].translation

            if bn == 'body':
                # Restrained weighty torso roll (+-2.6 deg) + slight shoulder counter-twist.
                target_rot = _rot_q(pitch=1.2 + 0.5 * double_drop, yaw=1.4 * s, roll=-2.6 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'head':
                # Stoic head stays nearly level while walking.
                target_rot = _rot_q(pitch=-0.4 * double_drop, yaw=-0.5 * s, roll=-1.0 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'left_leg':
                # Heavy vertical rigid leg stride (+-28 deg) kept upright in roll.
                target_rot = _rot_q(pitch=28.0 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'right_leg':
                target_rot = _rot_q(pitch=-28.0 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'left_arm':
                # Counter-swinging massive iron arms with subtle outward clearance from torso.
                target_rot = _rot_q(pitch=-22.0 * s_arm, roll=-1.5 - 0.8 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            elif bn == 'right_arm':
                target_rot = _rot_q(pitch=22.0 * s_arm, roll=1.5 - 0.8 * s)
                local_rot = par_rot_inv * target_rot
                local_rot.normalize()
                cs_rot[bn] = target_rot
                tracks[bn].append(_make_transform(local_pos, local_rot))
            else:
                local_rot = local_ref[bn].rotation
                cs_rot[bn] = par_rot * local_rot
                cs_rot[bn].normalize()
                tracks[bn].append(_make_transform(local_pos, local_rot))

    reference = {bn: {'local': local_ref[bn]} for bn in order}
    write_anim_tracks(dst_anim, reference, tracks, frame_count, float_curves={}, save=False)
    unreal.AnimationLibrary.remove_all_animation_notify_tracks(dst_anim)
    golem_mesh = unreal.load_asset(f'{validate_game_path(library_root)}/Biped/iron_golem/SKM_iron_golem')
    if isinstance(golem_mesh, unreal.SkeletalMesh):
        dst_anim.set_preview_skeletal_mesh(golem_mesh)
    dst_anim.set_editor_property('enable_root_motion', True)
    dst_anim.set_editor_property('root_motion_root_lock', unreal.RootMotionRootLock.REF_POSE)
    dst_anim.set_editor_property('force_root_lock', True)
    lib.set_metadata_tag(dst_anim, AUTHOR_SOURCE_TAG, author_id)
    lib.set_metadata_tag(dst_anim, AUTHOR_VERSION_TAG, AUTHOR_VERSION)
    if not lib.save_loaded_asset(dst_anim):
        raise RuntimeError(f'Failed to save authored AnimSequence: {dst_path}')

    return {
        'target': dst_path,
        'skeleton': skel_path,
        'author': author_id,
        'frames': frame_count,
        'fps': f'{fps}/1',
        'created': created,
    }
