"""Attach the shipped bend post-process to imported meshes."""
from __future__ import annotations

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from mineprep.mob.face.protocol import FACE3D_POST_ABP_PATH
from mineprep.mob.rig_assets import load_anim_blueprint
from mineprep.mob.rig_spec import BEND_FACE3D_POST_ABP_PATH, BEND_POST_ABP_PATH
from .bend import BEND_META_MODE, MITER_BONE_PAIRS, normalize_bend_mode


def attach_bend_post_process(mesh, *, bend_mode: str) -> None:
    """Tag `Mineprep.BendMode` and attach `ABP_MineprepBendSolver` (or combined Face3D+Bend ABP) for sharp bend."""
    if unreal is None or mesh is None:
        return
    mode = normalize_bend_mode(bend_mode)
    lib = unreal.EditorAssetLibrary
    dirty = False
    if str(lib.get_metadata_tag(mesh, BEND_META_MODE) or '').strip() != mode:
        lib.set_metadata_tag(mesh, BEND_META_MODE, mode)
        dirty = True

    existing_pp = None
    try:
        existing_pp = mesh.get_editor_property('post_process_anim_blueprint')
    except Exception:
        existing_pp = None
    existing_name = str(existing_pp.get_name()) if existing_pp is not None else ''

    if mode != 'sharp':
        if 'ABP_MineprepFace3DBend' in existing_name:
            face_abp = load_anim_blueprint(FACE3D_POST_ABP_PATH)
            mesh.modify()
            mesh.set_editor_property('post_process_anim_blueprint', face_abp.generated_class())
            dirty = True
        elif 'ABP_MineprepBendSolver' in existing_name:
            mesh.modify()
            mesh.set_editor_property('post_process_anim_blueprint', None)
            dirty = True
        if dirty:
            lib.save_loaded_asset(mesh)
        return

    # Verify the mesh actually has at least one `*_miter` bone before assigning the solver.
    comp = unreal.SkeletalMeshComponent()
    comp.set_skeletal_mesh_asset(mesh)
    bone_names = {str(comp.get_bone_name(i)) for i in range(comp.get_num_bones())}
    if not any(miter in bone_names for _, _, miter in MITER_BONE_PAIRS):
        if dirty:
            lib.save_loaded_asset(mesh)
        return

    has_face3d = 'ABP_MineprepFace3D' in existing_name
    abp = load_anim_blueprint(BEND_FACE3D_POST_ABP_PATH if has_face3d else BEND_POST_ABP_PATH)
    abp_cls = abp.generated_class()
    if existing_pp != abp_cls:
        mesh.modify()
        mesh.set_editor_property('post_process_anim_blueprint', abp_cls)
        dirty = True
    if dirty:
        lib.save_loaded_asset(mesh)
