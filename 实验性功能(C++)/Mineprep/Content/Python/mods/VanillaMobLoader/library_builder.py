"""Build and incrementally maintain Mineprep's built-in UE 5.8 Mob Asset Library."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from mineprep.model import model_destination, validate_game_path
from . import java_models
from .assets import CACHE

DEFAULT_LIBRARY_ROOT = '/Game/Mineprep/生物模型rigs/Mob'
LIBRARY_SOURCE = 'mob_library'
LIBRARY_VERSION = '1'
MOB_ID_TAG = 'Mineprep.MobLibrary.MobId'
VARIANT_TAG = 'Mineprep.MobLibrary.Variant'

PLAYER_BEND_VARIANTS = (
    ('Smooth', 'smooth'),
    ('Sharp', 'sharp'),
    ('Segment', 'segment'),
)

# Canonical quadruped skeleton hub: every quadruped has its own independent SK_<mob>
# (root=ANIMATION, all other bones=ANIMATION_RELATIVE so species translation poses stay intact),
# while non-pig quadrupeds add SK_pig to CompatibleSkeletons to share rotation-only quadruped walks.
QUADRUPED_HUB_ID = 'pig'

_TRANSLUCENT_BASE_MATERIAL = '/Game/Mineprep/材质/半透明Core/LabPBR半透明1'
_GLOBAL_TIME_FUNCTION = '/Game/Mineprep/材质/Core/材质函数/全局时间材质函数'
# Per-slot translucent U-scroll speed (UV/s) matching Java RenderLayer offsets.
# Dedicated parent materials are created co-located next to the mob mesh (e.g. `M_breeze_Wind`).
SURFACE_U_SCROLL_SPEEDS: dict[tuple[str, str], float] = {
    ('breeze', 'breeze_Wind'): 0.4,  # BreezeWindLayer: ageInTicks * 0.02 @ 20 ticks/s
}

# Pilot batch covering rigid biped (2D + faceless), bent biped (Smooth/Sharp/Segment),
# quadruped hub + compatible quadrupeds (2D nose promotion + multi-surface sheep + wolf).
PILOT_ENTRIES = (
    'player',
    'player_Smooth',
    'player_Sharp',
    'player_Segment',
    'zombie',
    'enderman',
    'pig',
    'cow',
    'wolf',
    'sheep',
)

# Fixed canonical seed spec for each shared family skeleton so partial/empty builds always
# establish the exact same reference pose (e.g. Steve 75 cm pelvis, never Enderman 181.25 cm).
FAMILY_SEEDS = {
    'biped_rigid': 'player',
    'biped_bend': 'player_Smooth',
}

_SEED_PRIORITY = {
    'player': 0,
    'player_Smooth': 1,
    'player_Sharp': 2,
    'player_Segment': 3,
    'player_slim': 4,
    'player_slim_Smooth': 5,
    'player_slim_Sharp': 6,
    'player_slim_Segment': 7,
    'pig': 20,
}

_CATEGORY_ORDER = {'Biped': 0, 'Quadruped': 1, 'Other': 2}


@dataclass(frozen=True)
class MobLibrarySpec:
    id: str
    mob_id: str
    glb_path: Path
    category: str
    rig_profile: str | None
    bend_mode: str
    folder: str
    asset_name: str
    surface_base: str
    family: str | None
    target_skeleton: str | None


def _resolve_glb_root(glb_root=None) -> Path:
    if glb_root is not None:
        root = Path(glb_root)
    else:
        import mineprep
        root = Path(mineprep.paths.glb)
    if not root.is_dir():
        raise FileNotFoundError(f'Java GLB directory not found: {root}')
    return root


def core_skeleton_paths(library_root: str = DEFAULT_LIBRARY_ROOT) -> dict[str, str]:
    root = validate_game_path(library_root)
    return {
        'biped_rigid': f'{root}/Core/SK_MC_Biped_Rigid',
        'biped_bend': f'{root}/Core/SK_MC_Biped_Bend',
    }


def quadruped_hub_skeleton_path(library_root: str = DEFAULT_LIBRARY_ROOT) -> str:
    root = validate_game_path(library_root)
    return f'{root}/Quadruped/{QUADRUPED_HUB_ID}/SK_{QUADRUPED_HUB_ID}'


def list_library_specs(
    library_root: str = DEFAULT_LIBRARY_ROOT,
    glb_root=None,
) -> list[MobLibrarySpec]:
    """Enumerate all adult Java GLBs (+ Steve/Alex bend variants) in deterministic seed order."""
    root = validate_game_path(library_root)
    core_skels = core_skeleton_paths(root)
    glb_dir = _resolve_glb_root(glb_root)
    specs: list[MobLibrarySpec] = []

    for glb_path in sorted(glb_dir.glob('*.glb')):
        mob_id = glb_path.stem
        if mob_id.endswith('_baby'):
            continue
        profile = java_models.edit_profile(glb_path.name)
        if profile == 'biped':
            category = 'Biped'
            family = 'biped_rigid'
            target_skel = core_skels['biped_rigid']
        elif profile == 'quadruped_edit':
            category = 'Quadruped'
            family = None
            target_skel = None
        else:
            category = 'Other'
            family = None
            target_skel = None

        mob_folder, asset_name = model_destination(f'{root}/{category}/{mob_id}', mob_id, append_name=False)
        specs.append(MobLibrarySpec(
            id=mob_id,
            mob_id=mob_id,
            glb_path=glb_path,
            category=category,
            rig_profile=profile,
            bend_mode='none',
            folder=mob_folder,
            asset_name=asset_name,
            surface_base=mob_id,
            family=family,
            target_skeleton=target_skel,
        ))

        if mob_id in ('player', 'player_slim'):
            for label, bend_mode in PLAYER_BEND_VARIANTS:
                var_id = f'{mob_id}_{label}'
                var_folder, var_name = model_destination(mob_folder, var_id, append_name=False)
                specs.append(MobLibrarySpec(
                    id=var_id,
                    mob_id=mob_id,
                    glb_path=glb_path,
                    category='Biped',
                    rig_profile='biped',
                    bend_mode=bend_mode,
                    folder=var_folder,
                    asset_name=var_name,
                    surface_base=mob_id,
                    family='biped_bend',
                    target_skeleton=core_skels['biped_bend'],
                ))

    specs.sort(key=lambda s: (_SEED_PRIORITY.get(s.id, 100), _CATEGORY_ORDER[s.category], s.id))
    return specs


def _apply_skeleton_retargeting(
    skeleton,
    *,
    retarget_policy: str = 'relative',
    all_relative: bool = False,
) -> bool:
    """Configure baseline BoneTranslationRetargetingMode directly on a USkeleton.

    - Shared biped master skeletons (`all_relative=False`): `root=ANIMATION`,
      `pelvis/body/upper_body=ANIMATION_RELATIVE` (or `SCALED`), limbs=`SKELETON`.
      `nose=ANIMATION_RELATIVE` preserves the witch's held-item nose translation.
    - Independent compatible quadruped skeletons (`all_relative=True`): `root=ANIMATION`,
      all other bones=`ANIMATION_RELATIVE` so species-authored leg/tail translation tracks
      play 1:1 while rotation-only shared walks from `SK_pig` preserve each species' limb lengths.
    """
    import unreal

    mode_enum = unreal.BoneTranslationRetargetingMode
    body_mode = mode_enum.ANIMATION_SCALED if retarget_policy == 'scaled' else mode_enum.ANIMATION_RELATIVE
    bone_tree = skeleton.get_editor_property('bone_tree')
    if not bone_tree:
        return False

    bone_names = [str(n) for n in (skeleton.get_reference_pose().get_bone_names() or ())]
    changed = False
    for idx in range(len(bone_tree)):
        bname = bone_names[idx] if idx < len(bone_names) else ''
        if idx == 0 or bname == 'root':
            want = mode_enum.ANIMATION
        elif bname == 'nose':
            want = mode_enum.ANIMATION_RELATIVE
        elif all_relative or bname in ('pelvis', 'body', 'upper_body'):
            want = mode_enum.ANIMATION_RELATIVE if all_relative else body_mode
        else:
            want = mode_enum.SKELETON
        node = bone_tree[idx]
        if node.get_editor_property('translation_retargeting_mode') != want:
            node.set_editor_property('translation_retargeting_mode', want)
            # UE Python returns struct elements by value; writing back updates the live BoneTree array.
            bone_tree[idx] = node
            changed = True

    if changed:
        skeleton.modify()
    return changed


def _soft_asset_path(item) -> str:
    if hasattr(item, 'get_path_name'):
        return str(item.get_path_name()).split('.')[0]
    return str(item).strip().strip('"').split('.')[0]


def _ensure_compatible_skeleton(src, dst) -> bool:
    existing_compat = {
        _soft_asset_path(s)
        for s in (src.get_editor_property('compatible_skeletons') or ())
        if s is not None
    }
    dst_path = dst.get_path_name().split('.')[0]
    if dst_path in existing_compat:
        return False
    src.modify()
    src.add_compatible_skeleton(dst)
    return True


def sync_skeleton_retargeting(
    library_root: str = DEFAULT_LIBRARY_ROOT,
    *,
    retarget_policy: str = 'relative',
) -> dict:
    """Link compatible master/quadruped skeletons and persist baseline translation retargeting modes."""
    import unreal

    lib = unreal.EditorAssetLibrary
    root = validate_game_path(library_root)
    core = core_skeleton_paths(root)
    loaded = {}
    for key, path in core.items():
        if lib.does_asset_exist(path):
            asset = unreal.load_asset(path)
            if isinstance(asset, unreal.Skeleton):
                loaded[key] = asset

    linked: list[str] = []
    saved: list[str] = []
    dirty: set = set()

    rigid = loaded.get('biped_rigid')
    bend = loaded.get('biped_bend')
    if rigid is not None and bend is not None:
        for src, dst, tag in (
            (rigid, bend, 'biped_rigid->biped_bend'),
            (bend, rigid, 'biped_bend->biped_rigid'),
        ):
            if _ensure_compatible_skeleton(src, dst):
                dirty.add(src)
                linked.append(tag)

    for skel in loaded.values():
        if _apply_skeleton_retargeting(skel, retarget_policy=retarget_policy, all_relative=False):
            dirty.add(skel)

    # All independent quadruped skeletons use root=ANIMATION + rest=ANIMATION_RELATIVE
    # and link SK_pig in CompatibleSkeletons so rotation-only quadruped walks share cleanly.
    hub_path = quadruped_hub_skeleton_path(root)
    hub_skel = unreal.load_asset(hub_path) if lib.does_asset_exist(hub_path) else None
    if not isinstance(hub_skel, unreal.Skeleton):
        hub_skel = None

    quad_dir = f'{root}/Quadruped'
    if lib.does_directory_exist(quad_dir):
        ar = unreal.AssetRegistryHelpers.get_asset_registry()
        for ad in ar.get_assets_by_path(quad_dir, recursive=True):
            if str(ad.asset_class_path.asset_name) != 'Skeleton':
                continue
            qskel = ad.get_asset()
            if not isinstance(qskel, unreal.Skeleton):
                continue
            if _apply_skeleton_retargeting(qskel, retarget_policy=retarget_policy, all_relative=True):
                dirty.add(qskel)
            if hub_skel is not None and qskel != hub_skel:
                if _ensure_compatible_skeleton(qskel, hub_skel):
                    dirty.add(qskel)
                    linked.append(f'{qskel.get_name()}->{hub_skel.get_name()}')

    for skel in dirty:
        if lib.save_loaded_asset(skel):
            saved.append(skel.get_path_name().split('.')[0])

    return {
        'linked': linked,
        'saved': saved,
        'policy': retarget_policy,
    }


def split_shared_quadruped_skeletons(
    library_root: str = DEFAULT_LIBRARY_ROOT,
    *,
    glb_root=None,
    cache=CACHE,
) -> dict:
    """Rebind existing Quadruped SkeletalMeshes from shared Core/SK_MC_Quadruped to independent SK_<mob>."""
    import gc
    from uuid import uuid4
    import unreal
    from mineprep.mob.face import setup_face_skeleton
    from mineprep.model.assets import COMPLETE, RECIPE, SOURCE, import_glb, pipeline

    lib = unreal.EditorAssetLibrary
    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    specs = [s for s in list_library_specs(library_root=library_root, glb_root=glb_root) if s.category == 'Quadruped']

    def _pkg_asset_data(pkg_path: str):
        items = registry.get_assets_by_package_name(pkg_path, include_only_on_disk_assets=False) or []
        return items[0] if items else None

    migrated: list[str] = []
    skipped: list[str] = []
    errors: dict[str, str] = {}

    for idx, spec in enumerate(specs, 1):
        mesh_path = f'{spec.folder}/SKM_{spec.asset_name}'
        skel_path = f'{spec.folder}/SK_{spec.asset_name}'
        tmp_path = f'{spec.folder}/SKM_{spec.asset_name}__rebind'

        # Crash recovery: if a previous run stopped between consolidate_assets and rename_asset,
        # tmp_path holds the live consolidated mesh while mesh_path is missing or a redirector.
        ad_tmp = _pkg_asset_data(tmp_path)
        ad_mesh = _pkg_asset_data(mesh_path)
        if ad_tmp is not None:
            if ad_tmp.is_redirector():
                lib.delete_asset(tmp_path)
            elif ad_mesh is None or ad_mesh.is_redirector():
                if ad_mesh is not None:
                    lib.delete_asset(mesh_path)
                if not lib.rename_asset(tmp_path, mesh_path):
                    errors[spec.id] = f'Could not recover interrupted rebind {tmp_path} -> {mesh_path}'
                    continue
                ad_leftover = _pkg_asset_data(tmp_path)
                if ad_leftover is not None and ad_leftover.is_redirector():
                    lib.delete_asset(tmp_path)
            else:
                refs = [
                    str(r) for r in (lib.find_package_referencers_for_asset(tmp_path, load_assets_to_confirm=False) or [])
                    if str(r) != tmp_path
                ]
                if refs:
                    errors[spec.id] = f'Refusing to delete referenced staging asset {tmp_path}: {refs[:5]}'
                    continue
                lib.delete_asset(tmp_path)

        if not lib.does_asset_exist(mesh_path):
            skipped.append(f'{spec.id}:missing_mesh')
            continue
        mesh = unreal.load_asset(mesh_path)
        if not isinstance(mesh, unreal.SkeletalMesh):
            errors[spec.id] = f'Not a SkeletalMesh: {mesh_path}'
            continue
        cur_sk_path = mesh.skeleton.get_path_name().split('.')[0] if mesh.skeleton else ''
        if cur_sk_path == skel_path:
            skipped.append(f'{spec.id}:already_independent')
            continue

        stage = f'/Game/mc/entity/__split_sk_{uuid4().hex}'
        try:
            face_spec = java_models.face_spec_for(spec.glb_path)
            effective_face = '2d' if face_spec is not None else 'none'
            generated_glb = java_models.import_source(
                spec.glb_path,
                cache,
                spec.rig_profile,
                face_mode=effective_face,
                face_spec=face_spec if effective_face != 'none' else None,
                bend_mode=spec.bend_mode,
                bevel=0.0,
                extrude_mode='none',
            )

            if lib.does_asset_exist(skel_path):
                new_sk = unreal.load_asset(skel_path)
                if not isinstance(new_sk, unreal.Skeleton):
                    raise ValueError(f'Path occupied by non-Skeleton: {skel_path}')
            else:
                objects = import_glb(stage, generated_glb, pipeline(combine_by_skeleton=True))
                skeletons = [o for o in objects if isinstance(o, unreal.Skeleton)]
                if len(skeletons) != 1:
                    raise RuntimeError(f'Expected 1 staged Skeleton for {spec.id}, got {len(skeletons)}')
                if not lib.rename_asset(skeletons[0].get_path_name(), skel_path):
                    raise RuntimeError(f'Could not publish Skeleton to {skel_path}')
                new_sk = unreal.load_asset(skel_path)

            # Stage-import a fresh SkeletalMesh bound to independent SK_<mob>, preserve materials & PhysicsAsset,
            # then consolidate & rename onto SKM_<mob> so level/PA/Sequencer references stay intact.
            saved_mats = {str(s.material_slot_name): s.material_interface for s in list(mesh.materials)}
            saved_pa = mesh.get_editor_property('physics_asset')
            p = pipeline(combine_by_skeleton=True)
            p.common_skeletal_meshes_and_animations_properties.skeleton = new_sk
            p.mesh_pipeline.update_skeleton_reference_pose = False
            objs = import_glb(stage, generated_glb, p)
            staged_meshes = [o for o in objs if isinstance(o, unreal.SkeletalMesh)]
            if len(staged_meshes) != 1:
                raise RuntimeError(f'Expected 1 staged SkeletalMesh for {spec.id}, got {len(staged_meshes)}')
            if not lib.rename_asset(staged_meshes[0].get_path_name(), tmp_path):
                raise RuntimeError(f'Could not stage rebind mesh at {tmp_path}')
            new_mesh = unreal.load_asset(tmp_path)
            slots = list(new_mesh.materials)
            for slot in slots:
                mat = saved_mats.get(str(slot.material_slot_name))
                if mat is not None:
                    slot.material_interface = mat
            new_mesh.set_editor_property('materials', slots)
            if saved_pa is not None:
                new_mesh.set_editor_property('physics_asset', saved_pa)

            setup_face_skeleton(
                new_sk,
                None if effective_face != 'none' else (),
                mesh=new_mesh,
                spec=face_spec if effective_face != 'none' else None,
                mode=effective_face,
            )

            recipe_hash = _compute_recipe_hash(
                spec, generated_glb, effective_face=effective_face, face_spec=face_spec,
            )
            owner = {
                SOURCE: LIBRARY_SOURCE,
                RECIPE: recipe_hash,
                MOB_ID_TAG: spec.mob_id,
                VARIANT_TAG: spec.id,
            }
            for k, v in owner.items():
                lib.set_metadata_tag(new_sk, k, v)
                lib.set_metadata_tag(new_mesh, k, v)
            lib.set_metadata_tag(new_mesh, COMPLETE, '1')
            lib.save_loaded_asset(new_mesh)

            if not lib.consolidate_assets(new_mesh, [mesh]):
                raise RuntimeError(f'Failed to consolidate {mesh_path} onto {tmp_path}')
            mesh = None
            gc.collect()
            ad_old = lib.find_asset_data(mesh_path)
            if ad_old.is_valid() and ad_old.is_redirector():
                lib.delete_asset(mesh_path)
            if not lib.rename_asset(tmp_path, mesh_path):
                raise RuntimeError(f'Failed to rename {tmp_path} back to {mesh_path}')
            ad_tmp = lib.find_asset_data(tmp_path)
            if ad_tmp.is_valid() and ad_tmp.is_redirector():
                lib.delete_asset(tmp_path)

            final_mesh = unreal.load_asset(mesh_path)
            if not isinstance(final_mesh, unreal.SkeletalMesh) or final_mesh.skeleton != new_sk:
                raise RuntimeError(f'Rebind readback failed for {mesh_path}')
            new_sk.modify()
            new_sk.set_skeleton_preview_mesh(final_mesh)

            if not lib.save_loaded_asset(new_sk) or not lib.save_loaded_asset(final_mesh):
                raise RuntimeError(f'Failed to save {skel_path} or {mesh_path}')
            migrated.append(spec.id)
        except Exception as exc:
            errors[spec.id] = str(exc)
        finally:
            if lib.does_directory_exist(stage):
                lib.delete_directory(stage)
            if idx % 4 == 0:
                gc.collect()
                unreal.SystemLibrary.collect_garbage()

    retargeting = sync_skeleton_retargeting(library_root=library_root)
    return {
        'migrated': migrated,
        'skipped': skipped,
        'errors': errors,
        'retargeting': retargeting,
    }


def _ensure_u_scroll_material(material_path: str, default_texture=None, default_speed: float = 0.0):
    """Create or load a co-located two-sided translucent U-scroll Material next to a mob asset."""
    import unreal

    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(material_path):
        existing = unreal.load_asset(material_path)
        if isinstance(existing, unreal.Material):
            return existing
        raise ValueError(f'Path occupied by non-Material: {material_path}')

    mel = unreal.MaterialEditingLibrary
    mat = lib.duplicate_asset(_TRANSLUCENT_BASE_MATERIAL, material_path)
    if not isinstance(mat, unreal.Material):
        raise RuntimeError(f'Failed to create U-scroll material from {_TRANSLUCENT_BASE_MATERIAL} at {material_path}')

    mat.set_editor_property('two_sided', True)
    labpbr_call = next(
        e for e in mel.get_material_expressions(mat)
        if isinstance(e, unreal.MaterialExpressionMaterialFunctionCall)
    )
    tc = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, 3700, 720)
    gt = mel.create_material_expression(mat, unreal.MaterialExpressionMaterialFunctionCall, 3700, 860)
    gt.set_editor_property('material_function', unreal.load_asset(_GLOBAL_TIME_FUNCTION))

    speed = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, 3700, 1000)
    speed.set_editor_property('parameter_name', 'U滚动速度')
    speed.set_editor_property('default_value', float(default_speed))

    mul = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, 3920, 920)
    zero = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 3920, 1040)
    zero.set_editor_property('r', 0.0)
    offset = mel.create_material_expression(mat, unreal.MaterialExpressionAppendVector, 4080, 920)
    add = mel.create_material_expression(mat, unreal.MaterialExpressionAdd, 4220, 760)

    tex = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, 4380, 760)
    tex.set_editor_property('parameter_name', '纹理贴图')
    tex.set_editor_property('sampler_source', unreal.SamplerSourceMode.SSM_FROM_TEXTURE_ASSET)
    if isinstance(default_texture, unreal.Texture2D):
        tex.set_editor_property('texture', default_texture)

    rgba = mel.create_material_expression(mat, unreal.MaterialExpressionAppendVector, 4640, 760)

    mel.connect_material_expressions(speed, '', mul, 'A')
    mel.connect_material_expressions(gt, 'Time', mul, 'B')
    mel.connect_material_expressions(mul, '', offset, 'A')
    mel.connect_material_expressions(zero, '', offset, 'B')
    mel.connect_material_expressions(tc, '', add, 'A')
    mel.connect_material_expressions(offset, '', add, 'B')
    mel.connect_material_expressions(add, '', tex, 'UVs')
    mel.connect_material_expressions(tex, 'RGB', rgba, 'A')
    mel.connect_material_expressions(tex, 'A', rgba, 'B')
    mel.connect_material_expressions(rgba, '', labpbr_call, '重载纹理贴图')

    mel.recompile_material(mat)
    lib.save_loaded_asset(mat)
    return mat


def _apply_mob_material_overrides(spec: MobLibrarySpec, mesh) -> None:
    """Apply per-mob material customizations (e.g. Breeze wind U-scroll) idempotently."""
    import unreal

    lib = unreal.EditorAssetLibrary
    mel = unreal.MaterialEditingLibrary
    for slot in list(mesh.materials):
        slot_name = str(slot.material_slot_name)
        speed = SURFACE_U_SCROLL_SPEEDS.get((spec.mob_id, slot_name))
        if speed is None:
            continue
        mi = slot.material_interface
        if not isinstance(mi, unreal.MaterialInstanceConstant):
            continue
        mi_name = mi.get_name()
        mat_name = f'M_{mi_name[3:]}' if mi_name.startswith('MI_') else f'M_{slot_name}'
        mat_path = f'{spec.folder}/{mat_name}'
        tex = mel.get_material_instance_texture_parameter_value(mi, '纹理贴图')
        scroll_parent = _ensure_u_scroll_material(mat_path, default_texture=tex, default_speed=speed)
        cur_speed = mel.get_material_instance_scalar_parameter_value(mi, 'U滚动速度')
        needs_parent = mi.parent != scroll_parent
        needs_speed = abs(float(cur_speed) - float(speed)) > 1e-4
        has_uvlock = 'uvlock' in [str(n) for n in mel.get_static_switch_parameter_names(mi)]
        needs_uvlock = has_uvlock and bool(mel.get_material_instance_static_switch_parameter_value(mi, 'uvlock'))
        if needs_parent or needs_speed or needs_uvlock:
            mi.modify()
            if needs_parent:
                mel.set_material_instance_parent(mi, scroll_parent)
            mel.set_material_instance_scalar_parameter_value(mi, 'U滚动速度', float(speed))
            if has_uvlock:
                mel.set_material_instance_static_switch_parameter_value(mi, 'uvlock', False)
            mel.update_material_instance(mi)
            lib.save_loaded_asset(mi)


def _compute_recipe_hash(
    spec: MobLibrarySpec,
    generated_glb: Path,
    *,
    effective_face: str,
    face_spec: dict | None,
) -> str:
    from mineprep.mob.face import FACE2D_MATERIAL_VERSION, FACE3D_MATERIAL_VERSION

    glb_sha = hashlib.sha256(generated_glb.read_bytes()).hexdigest()
    payload = {
        'v': LIBRARY_VERSION,
        'id': spec.id,
        'mob_id': spec.mob_id,
        'rig_profile': spec.rig_profile,
        'bend_mode': spec.bend_mode,
        'target_skeleton': spec.target_skeleton,
        'face_mode': effective_face,
        'face_mat_v': (
            FACE2D_MATERIAL_VERSION if effective_face == '2d'
            else (FACE3D_MATERIAL_VERSION if effective_face == '3d' else 0)
        ),
        'face_spec': face_spec if effective_face != 'none' else None,
        'glb_sha256': glb_sha,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def build_mob_library(
    names=None,
    *,
    library_root: str = DEFAULT_LIBRARY_ROOT,
    glb_root=None,
    rebuild_physics: bool = False,
    allow_skeleton_upgrade: bool = False,
    face_override: dict[str, str] | None = None,
    retarget_policy: str = 'relative',
    cache=CACHE,
) -> dict:
    """Build or incrementally update built-in Mob Library assets in UE 5.8.

    Args:
        names: Optional iterable of spec IDs (e.g. `PILOT_ENTRIES` or `['pig']`). `None` builds all 89 meshes.
        library_root: UE root folder (default `/Game/Mineprep/生物模型rigs/Mob`).
        glb_root: Local Java GLB folder (defaults to `mineprep.paths.glb`).
        rebuild_physics: When True, regenerates PhysicsAssets in place.
        allow_skeleton_upgrade: When True, permits in-place reimport when strictly adding new leaf bones.
        face_override: Optional mapping `{spec_id_or_mob_id: 'none'|'2d'|'3d'}` (defaults to `'2d'` when templated).
        retarget_policy: `'relative'` (default) or `'scaled'` for pelvis/body retargeting on master skeletons.
    """
    import unreal
    from mineprep.mob.face import normalize_face_mode
    from mineprep.model.assets import COMPLETE, FAMILY, RECIPE, SOURCE, publish_skinned_glb
    from . import bend_solver, physics

    all_specs = list_library_specs(library_root=library_root, glb_root=glb_root)
    spec_by_id = {s.id: s for s in all_specs}
    lib = unreal.EditorAssetLibrary
    auto_seeds: list[str] = []
    if names is not None:
        wanted = [names] if isinstance(names, str) else list(names)
        unknown = [n for n in wanted if n not in spec_by_id]
        if unknown:
            raise ValueError(f'Unknown mob library spec(s): {unknown}')
        wanted_set = set(wanted)
        # Auto-prepend canonical family seeds when a shared master skeleton does not exist yet.
        for sid in list(wanted_set):
            sp = spec_by_id[sid]
            seed_id = FAMILY_SEEDS.get(sp.family)
            if (
                seed_id
                and seed_id not in wanted_set
                and sp.target_skeleton
                and not lib.does_asset_exist(sp.target_skeleton)
            ):
                wanted_set.add(seed_id)
                auto_seeds.append(seed_id)
        # Preserve canonical seed ordering (e.g. `player` before `zombie`, `pig` before `cow`).
        selected = [s for s in all_specs if s.id in wanted_set]
    else:
        selected = all_specs

    overrides = face_override or {}
    report = {
        'library_root': validate_game_path(library_root),
        'auto_seeded': auto_seeds,
        'created': [],
        'updated': [],
        'reused': [],
        'skeleton_upgraded': {},
        'needs_skeleton_upgrade': {},
        'errors': {},
        'warnings': [],
        'assets': {},
    }

    for spec in selected:
        mesh_path = f'{spec.folder}/SKM_{spec.asset_name}'
        try:
            face_spec = java_models.face_spec_for(spec.glb_path)
            raw_override = overrides.get(spec.id, overrides.get(spec.mob_id))
            if raw_override is not None:
                effective_face = normalize_face_mode(raw_override)
                if effective_face != 'none' and face_spec is None:
                    raise ValueError(f'{spec.mob_id} has no facial template for face={effective_face!r}')
            else:
                effective_face = '2d' if face_spec is not None else 'none'

            generated_glb = java_models.import_source(
                spec.glb_path,
                cache,
                spec.rig_profile,
                face_mode=effective_face,
                face_spec=face_spec if effective_face != 'none' else None,
                bend_mode=spec.bend_mode,
                bevel=0.0,
                extrude_mode='none',
            )
            recipe_hash = _compute_recipe_hash(
                spec, generated_glb, effective_face=effective_face, face_spec=face_spec,
            )

            existing = unreal.load_asset(mesh_path) if lib.does_asset_exist(mesh_path) else None
            if existing is not None:
                if not isinstance(existing, unreal.SkeletalMesh):
                    raise ValueError(f'Destination is occupied by non-SkeletalMesh: {mesh_path}')
                if (
                    str(lib.get_metadata_tag(existing, SOURCE) or '') != LIBRARY_SOURCE
                    or str(lib.get_metadata_tag(existing, MOB_ID_TAG) or '') != spec.mob_id
                    or str(lib.get_metadata_tag(existing, VARIANT_TAG) or '') != spec.id
                ):
                    raise ValueError(
                        f'Foreign or mismatched SkeletalMesh at {mesh_path} '
                        f'(expected {LIBRARY_SOURCE}/{spec.mob_id}/{spec.id})'
                    )

            expected_skel = None
            if spec.target_skeleton and lib.does_asset_exist(spec.target_skeleton):
                expected_skel = unreal.load_asset(spec.target_skeleton)
                if not isinstance(expected_skel, unreal.Skeleton):
                    raise ValueError(f'Target skeleton path is not a Skeleton: {spec.target_skeleton}')
                if (
                    str(lib.get_metadata_tag(expected_skel, SOURCE) or '') != LIBRARY_SOURCE
                    or str(lib.get_metadata_tag(expected_skel, FAMILY) or '') != str(spec.family)
                ):
                    raise ValueError(
                        f'Foreign or mismatched family Skeleton at {spec.target_skeleton} '
                        f'(expected {LIBRARY_SOURCE}/{spec.family})'
                    )

            # Fast path: reuse untouched asset when recipe and skeleton already match.
            if (
                existing is not None
                and lib.get_metadata_tag(existing, COMPLETE) == '1'
                and lib.get_metadata_tag(existing, RECIPE) == recipe_hash
                and (expected_skel is None or existing.skeleton == expected_skel)
            ):
                _apply_mob_material_overrides(spec, existing)
                bend_solver.attach_bend_post_process(existing, bend_mode=spec.bend_mode)
                phys_info = physics.ensure_entity_physics(
                    existing,
                    asset_name=spec.asset_name,
                    folder=spec.folder,
                    rig_profile=spec.rig_profile,
                    physics=True,
                    rebuild_physics=rebuild_physics,
                    save=True,
                )
                report['warnings'].extend(phys_info['warnings'])
                report['reused'].append(spec.id)
                report['assets'][spec.id] = {
                    'mesh': existing.get_path_name().split('.')[0],
                    'skeleton': existing.skeleton.get_path_name().split('.')[0] if existing.skeleton else None,
                    'physics_asset': (
                        phys_info['physics_asset'].get_path_name().split('.')[0]
                        if phys_info['physics_asset'] else None
                    ),
                    'face_mode': effective_face,
                }
                continue

            pre_pa = existing.get_editor_property('physics_asset') if existing is not None else None
            owner = {
                SOURCE: LIBRARY_SOURCE,
                RECIPE: recipe_hash,
                MOB_ID_TAG: spec.mob_id,
                VARIANT_TAG: spec.id,
            }
            skel_owner = (
                {SOURCE: LIBRARY_SOURCE, FAMILY: spec.family}
                if spec.family is not None else owner
            )
            surf_owner = {
                SOURCE: LIBRARY_SOURCE,
                RECIPE: f'surface:{spec.surface_base}',
            }
            meta = {
                'VanillaMobLoader.Model': spec.glb_path.name,
                'VanillaMobLoader.Name': spec.mob_id,
                'Mineprep.MobLibrary.Category': spec.category,
                'Mineprep.MobLibrary.BendMode': spec.bend_mode,
            }

            upgrade_report: dict = {}
            mesh = publish_skinned_glb(
                (spec.folder, spec.asset_name, existing),
                generated_glb,
                owner=owner,
                metadata=meta,
                allow_pose_change=True,
                face_spec=face_spec if effective_face != 'none' else None,
                target_skeleton=spec.target_skeleton,
                skeleton_owner=skel_owner,
                clean_surface_names=True,
                surface_base_name=spec.surface_base,
                surface_owner=surf_owner,
                allow_additive_leaf_bones=allow_skeleton_upgrade,
                upgrade_report=upgrade_report,
            )

            # Verify skeleton binding strictly by readback.
            if spec.target_skeleton is not None:
                actual_skel = mesh.skeleton.get_path_name().split('.')[0] if mesh.skeleton else None
                if actual_skel != spec.target_skeleton:
                    raise RuntimeError(
                        f'Skeleton readback mismatch for {spec.id}: expected {spec.target_skeleton}, got {actual_skel}'
                    )

            _apply_mob_material_overrides(spec, mesh)

            bend_solver.attach_bend_post_process(mesh, bend_mode=spec.bend_mode)
            phys_info = physics.ensure_entity_physics(
                mesh,
                asset_name=spec.asset_name,
                folder=spec.folder,
                rig_profile=spec.rig_profile,
                physics=True,
                rebuild_physics=rebuild_physics,
                save=True,
                pre_reload_snapshot={'main_pa': pre_pa} if pre_pa is not None else None,
            )
            report['warnings'].extend(phys_info['warnings'])

            added_bones = upgrade_report.get('added_bones') or []
            if existing is None:
                report['created'].append(spec.id)
            elif added_bones:
                report['skeleton_upgraded'][spec.id] = added_bones
            else:
                report['updated'].append(spec.id)

            report['assets'][spec.id] = {
                'mesh': mesh.get_path_name().split('.')[0],
                'skeleton': mesh.skeleton.get_path_name().split('.')[0] if mesh.skeleton else None,
                'physics_asset': (
                    phys_info['physics_asset'].get_path_name().split('.')[0]
                    if phys_info['physics_asset'] else None
                ),
                'face_mode': effective_face,
            }
        except Exception as exc:
            msg = str(exc)
            if 'Added bones (' in msg and not allow_skeleton_upgrade:
                report['needs_skeleton_upgrade'][spec.id] = msg
            else:
                report['errors'][spec.id] = msg

    report['retargeting'] = sync_skeleton_retargeting(
        library_root=library_root,
        retarget_policy=retarget_policy,
    )
    return report
