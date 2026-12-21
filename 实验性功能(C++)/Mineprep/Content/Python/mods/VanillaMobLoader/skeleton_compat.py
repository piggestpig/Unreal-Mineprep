"""Shared skeleton compatibility linking and BoneTranslationRetargetingMode setup.

Used by both the built-in Mob Library builder (`library_builder.py`) and
`VanillaMobLoader` entity imports (`api.py`) so independent entity skeletons
(`SK_<name>`) seamlessly discover and play built-in animations without ever
mutating built-in plugin Skeleton assets.
"""
from __future__ import annotations

import math
import re

from mineprep.mob.face.protocol import FACE_BONES_ADVANCED, FACE_BONES_STANDARD
from mineprep.model import validate_game_path

DEFAULT_LIBRARY_ROOT = '/Game/Mineprep/生物模型rigs/Mob'
DEFAULT_HEAD_ROOT = '/Game/Mineprep/生物模型rigs/Head'
QUADRUPED_HUB_ID = 'pig'

BIPED_BODY_TRANSLATION_BONES = frozenset(('pelvis', 'body', 'upper_body'))
FACE_RELATIVE_BONES = frozenset(FACE_BONES_STANDARD) | frozenset(FACE_BONES_ADVANCED)
_ROTATED_SUBPIVOT_RE = re.compile(r'_r\d+$')


def core_skeleton_paths(library_root: str = DEFAULT_LIBRARY_ROOT) -> dict[str, str]:
    root = validate_game_path(library_root)
    return {
        'biped_rigid': f'{root}/Core/SK_MC_Biped_Rigid',
        'biped_bend': f'{root}/Core/SK_MC_Biped_Bend',
    }


def quadruped_hub_skeleton_path(library_root: str = DEFAULT_LIBRARY_ROOT) -> str:
    root = validate_game_path(library_root)
    return f'{root}/Quadruped/{QUADRUPED_HUB_ID}/SK_{QUADRUPED_HUB_ID}'


def head_skeleton_paths(head_root: str = DEFAULT_HEAD_ROOT) -> dict[str, str]:
    root = validate_game_path(head_root)
    return {
        'head': f'{root}/SK_MC_Head',
        'head_3d': f'{root}/SK_MC_Head_3D',
    }


def _quat_angle_deg(q1: tuple[float, float, float, float], q2: tuple[float, float, float, float]) -> float:
    dot = abs(q1[0] * q2[0] + q1[1] * q2[1] + q1[2] * q2[2] + q1[3] * q2[3])
    return math.degrees(2.0 * math.acos(min(1.0, max(0.0, dot))))


def desired_retarget_mode(
    bone_name: str,
    bone_index: int,
    *,
    rig_profile: str | None = None,
    part: str = 'full',
    is_baby: bool = False,
    retarget_policy: str | None = None,
    all_relative: bool | None = None,
) -> str:
    """Return the target `BoneTranslationRetargetingMode` enum member name for one bone.

    - Root bone (`idx == 0` or `'root'`): `ANIMATION` (absolute root motion).
    - Non-root bones: `ANIMATION_RELATIVE` across biped, quadruped, other, and split-head
      skeletons so rotation-only shared animations preserve every species' limb lengths while
      species-specific local translations (e.g. Witch `nose`, Enderman `head`/`hat`, Copper
      Golem arms/head, Piglin dance, Player crouch, 3D face bones) play faithfully.
    - Biped baby (`is_baby=True`) or explicit `retarget_policy='scaled'`: `pelvis`/`body`/`upper_body`
      use `ANIMATION_SCALED` to scale root-height drops proportionally.
    """
    if bone_index == 0 or bone_name == 'root':
        return 'ANIMATION'
    use_all_relative = (part == 'head' or rig_profile != 'biped') if all_relative is None else bool(all_relative)
    if not use_all_relative and bone_name in BIPED_BODY_TRANSLATION_BONES:
        policy = retarget_policy if retarget_policy in ('relative', 'scaled') else ('scaled' if is_baby else 'relative')
        if policy == 'scaled':
            return 'ANIMATION_SCALED'
    return 'ANIMATION_RELATIVE'


def planned_compatible_skeleton_paths(
    *,
    mob_id: str,
    rig_profile: str | None,
    part: str = 'full',
    face_mode: str = 'none',
    library_root: str = DEFAULT_LIBRARY_ROOT,
    head_root: str = DEFAULT_HEAD_ROOT,
) -> list[tuple[str, bool]]:
    """Return ordered `(skeleton_asset_path, require_hierarchy_check)` candidates for a Java GLB rig."""
    candidates: list[tuple[str, bool]] = []
    seen: set[str] = set()

    def _add(path: str, require_check: bool = False):
        if path and path not in seen:
            seen.add(path)
            candidates.append((path, require_check))

    if part == 'head':
        heads = head_skeleton_paths(head_root)
        if face_mode == '3d':
            _add(heads['head_3d'], False)
        _add(heads['head'], False)
        return candidates

    root = validate_game_path(library_root)
    is_baby = mob_id.endswith('_baby')
    base_id = mob_id[:-5] if is_baby else mob_id

    if rig_profile == 'biped':
        core = core_skeleton_paths(root)
        _add(core['biped_rigid'], False)
        _add(core['biped_bend'], False)
        return candidates

    if rig_profile == 'quadruped_edit':
        hub = quadruped_hub_skeleton_path(root)
        species = f'{root}/Quadruped/{base_id}/SK_{base_id}'
        if species != hub:
            _add(species, is_baby)
        _add(hub, False)
        return candidates

    _add(f'{root}/Other/{base_id}/SK_{base_id}', is_baby)
    return candidates


def skeletons_hierarchically_compatible(
    child_bones: dict[str, tuple[str | None, tuple[float, float, float, float]]],
    target_bones: dict[str, tuple[str | None, tuple[float, float, float, float]]],
    *,
    rot_tol_deg: float = 5.0,
) -> bool:
    """Verify a baby skeleton shares parent topology and bind rotations with an adult species skeleton.

    Each bone dict maps `bone_name -> (parent_name_or_None, (qx, qy, qz, qw))`.
    """
    if not child_bones or not target_bones:
        return False

    identity = (0.0, 0.0, 0.0, 1.0)
    shared = set(child_bones) & set(target_bones)
    if not shared or len(shared - {'root'}) == 0:
        return False

    # 1. Every shared bone must have identical parent and matching local bind rotation.
    for name in shared:
        c_parent, c_rot = child_bones[name]
        t_parent, t_rot = target_bones[name]
        if c_parent != t_parent:
            return False
        if _quat_angle_deg(c_rot, t_rot) > rot_tol_deg:
            return False

    # 2. Any adult structural parent whose subtree still appears in `child_bones` must exist in `child_bones`
    #    (entire omitted adult subtrees like `chicken`'s `head -> beak/red_thing` on `chicken_baby` are
    #    harmlessly ignored by UE animation retargeting).
    for name in shared:
        anc = target_bones[name][0]
        while anc is not None:
            if anc not in FACE_RELATIVE_BONES and anc not in child_bones:
                return False
            anc = target_bones.get(anc, (None, identity))[0]

    # 3. Reject babies that introduce Blockbench rotated sub-pivots (`*_r1`) or rotated extra bones
    #    under a shared parent (e.g. `axolotl_baby` `right_leg_r1`, `rabbit_baby` `*_r1`, `wolf_baby` `tail_r1`).
    for name in set(child_bones) - set(target_bones):
        if name in FACE_RELATIVE_BONES:
            continue
        c_parent, c_rot = child_bones[name]
        if c_parent in shared and (
            _ROTATED_SUBPIVOT_RE.search(name) is not None
            or _quat_angle_deg(c_rot, identity) > rot_tol_deg
        ):
            return False

    return True


def _soft_asset_path(item) -> str:
    if hasattr(item, 'get_path_name'):
        return str(item.get_path_name()).split('.')[0]
    return str(item).strip().strip('"').split('.')[0]


def ensure_compatible_skeleton(src, dst) -> bool:
    """Idempotently add `dst` to `src.compatible_skeletons`. Returns True if modified."""
    if src is None or dst is None:
        return False
    src_path = _soft_asset_path(src)
    dst_path = _soft_asset_path(dst)
    if not dst_path or src_path == dst_path:
        return False
    existing_compat = {
        _soft_asset_path(s)
        for s in (src.get_editor_property('compatible_skeletons') or ())
        if s is not None
    }
    if dst_path in existing_compat:
        return False
    src.modify()
    src.add_compatible_skeleton(dst)
    return True


def apply_skeleton_retargeting(
    skeleton,
    *,
    rig_profile: str | None = None,
    part: str = 'full',
    is_baby: bool = False,
    retarget_policy: str | None = None,
    all_relative: bool | None = None,
) -> bool:
    """Configure `BoneTranslationRetargetingMode` directly on a `USkeleton`. Returns True if modified."""
    import unreal

    if skeleton is None:
        return False
    mode_enum = unreal.BoneTranslationRetargetingMode
    bone_tree = skeleton.get_editor_property('bone_tree')
    if not bone_tree:
        return False

    bone_names = [str(n) for n in (skeleton.get_reference_pose().get_bone_names() or ())]
    changed = False
    for idx in range(len(bone_tree)):
        bname = bone_names[idx] if idx < len(bone_names) else ''
        mode_name = desired_retarget_mode(
            bname,
            idx,
            rig_profile=rig_profile,
            part=part,
            is_baby=is_baby,
            retarget_policy=retarget_policy,
            all_relative=all_relative,
        )
        want = getattr(mode_enum, mode_name)
        node = bone_tree[idx]
        if node.get_editor_property('translation_retargeting_mode') != want:
            node.set_editor_property('translation_retargeting_mode', want)
            # UE Python returns struct elements by value; writing back updates the live BoneTree array.
            bone_tree[idx] = node
            changed = True

    if changed:
        skeleton.modify()
    return changed


def _read_ue_skeleton_bones(skeleton, mesh=None) -> dict[str, tuple[str | None, tuple[float, float, float, float]]]:
    """Read `{bone_name: (parent_name_or_None, (qx, qy, qz, qw))}` from a live UE Skeleton."""
    import unreal

    if skeleton is None:
        return {}
    ref_mesh = mesh if isinstance(mesh, unreal.SkeletalMesh) else skeleton.get_skeleton_preview_mesh()
    if ref_mesh is None:
        skel_path = _soft_asset_path(skeleton)
        folder, _, stem = skel_path.rpartition('/')
        if stem.startswith('SK_'):
            candidate = f'{folder}/SKM_{stem[3:]}'
            if unreal.EditorAssetLibrary.does_asset_exist(candidate):
                loaded = unreal.load_asset(candidate)
                if isinstance(loaded, unreal.SkeletalMesh):
                    ref_mesh = loaded
    if ref_mesh is None:
        return {}

    pose = skeleton.get_reference_pose()
    bone_names = [str(n) for n in (pose.get_bone_names() or ())]
    out: dict[str, tuple[str | None, tuple[float, float, float, float]]] = {}
    for bname in bone_names:
        raw_parent = str(ref_mesh.get_bone_parent(bname))
        parent = None if raw_parent.casefold() in ('', 'none') else raw_parent
        tf = pose.get_bone_pose(bname, space=unreal.AnimPoseSpaces.LOCAL)
        q = tf.rotation
        out[bname] = (parent, (float(q.x), float(q.y), float(q.z), float(q.w)))
    return out


def configure_entity_skeleton(
    mesh,
    *,
    mob_id: str,
    rig_profile: str | None,
    part: str = 'full',
    face_mode: str = 'none',
    library_root: str = DEFAULT_LIBRARY_ROOT,
    head_root: str = DEFAULT_HEAD_ROOT,
    save: bool = True,
) -> dict:
    """Idempotently link compatible built-in skeletons and set translation retargeting on an entity mesh."""
    import unreal

    if mesh is None or not isinstance(mesh, unreal.SkeletalMesh):
        return {'linked': [], 'skipped': [], 'retargeting_changed': False, 'saved': False}
    skeleton = mesh.skeleton
    if skeleton is None:
        return {'linked': [], 'skipped': [], 'retargeting_changed': False, 'saved': False}

    lib = unreal.EditorAssetLibrary
    is_baby = mob_id.endswith('_baby')
    candidates = planned_compatible_skeleton_paths(
        mob_id=mob_id,
        rig_profile=rig_profile,
        part=part,
        face_mode=face_mode,
        library_root=library_root,
        head_root=head_root,
    )

    linked: list[str] = []
    skipped: list[str] = []
    dirty = False
    child_bones_cache = None

    for target_path, require_check in candidates:
        if not lib.does_asset_exist(target_path):
            skipped.append(f'{target_path}:missing')
            continue
        target_skel = unreal.load_asset(target_path)
        if not isinstance(target_skel, unreal.Skeleton):
            skipped.append(f'{target_path}:not_skeleton')
            continue
        if require_check:
            if child_bones_cache is None:
                child_bones_cache = _read_ue_skeleton_bones(skeleton, mesh=mesh)
            target_bones = _read_ue_skeleton_bones(target_skel)
            if not skeletons_hierarchically_compatible(child_bones_cache, target_bones):
                skipped.append(f'{target_path}:incompatible_hierarchy')
                continue
        if ensure_compatible_skeleton(skeleton, target_skel):
            linked.append(target_path)
            dirty = True

    retargeting_changed = apply_skeleton_retargeting(
        skeleton,
        rig_profile=rig_profile,
        part=part,
        is_baby=is_baby,
    )
    if retargeting_changed:
        dirty = True

    saved = False
    if dirty and save:
        saved = bool(lib.save_loaded_asset(skeleton))

    return {
        'linked': linked,
        'skipped': skipped,
        'retargeting_changed': retargeting_changed,
        'saved': saved,
    }
