"""Load shipped masters and inspect the physics bodies owned by a rig."""
from . import rig_spec as spec
from .face import protocol as face


CONTROL_RIGS = {
    spec.BIPED_RIG_PATH: (spec.BODY_VERSION_TAG, spec.BODY_VERSION),
    spec.QUADRUPED_RIG_PATH: (spec.BODY_VERSION_TAG, spec.BODY_VERSION),
    spec.PHYSICS_RIG_PATH: (spec.PHYSICS_VERSION_TAG, spec.PHYSICS_VERSION),
    face.FACE_RIG_CR_PATH: (face.FACE_RIG_VERSION_TAG, face.FACE_RIG_VERSION),
    **{path: (spec.LOCOMOTOR_TAG, spec.LOCOMOTOR_VERSIONS[k]) for k, path in spec.RIG_PATHS.items()},
    face.FACE3D_SOLVER_CR_PATH: (face.FACE_SOLVER_VERSION_TAG, face.FACE3D_SOLVER_VERSION),
    spec.BEND_SOLVER_CR_PATH: (spec.BEND_SOLVER_VERSION_TAG, spec.BEND_SOLVER_VERSION),
    spec.HAIR_DYNAMICS_CR_PATH: (spec.HAIR_DYNAMICS_VERSION_TAG, spec.HAIR_DYNAMICS_VERSION),
}
ANIM_BLUEPRINTS = {
    face.FACE3D_POST_ABP_PATH: CONTROL_RIGS[face.FACE3D_SOLVER_CR_PATH],
    spec.BEND_POST_ABP_PATH: CONTROL_RIGS[spec.BEND_SOLVER_CR_PATH],
    spec.BEND_FACE3D_POST_ABP_PATH: CONTROL_RIGS[spec.BEND_SOLVER_CR_PATH],
    spec.HAIR_DYNAMICS_ABP_PATH: CONTROL_RIGS[spec.HAIR_DYNAMICS_CR_PATH],
}
MATERIALS = {
    face.FACE2D_CORE_MATERIAL: (face.FACE_MAT_VERSION_TAG, face.FACE2D_MATERIAL_VERSION),
    face.FACE3D_CORE_MATERIAL: (face.FACE_MAT_VERSION_TAG, face.FACE3D_MATERIAL_VERSION),
}


def iter_skeletal_body_setups(physics_asset):
    """仅将 SkeletalBodySetup 实例交给 Python，并限定在指定物理资产内。"""
    import unreal

    if physics_asset is None:
        return
    # UE 5.8 的 Python 模块未直接导出 SkeletalBodySetup。
    cls = unreal.load_class(None, '/Script/Engine.SkeletalBodySetup')
    if cls is None:
        raise RuntimeError('无法加载 /Script/Engine.SkeletalBodySetup')
    for body in unreal.ObjectIterator(cls):
        if body.get_outer() == physics_asset:
            yield body


def _load(path, expected_type, versions, *, label='内置绑定', require_class=True):
    import unreal

    lib = unreal.EditorAssetLibrary
    asset = unreal.load_asset(path) if lib.does_asset_exist(path) else None
    if not isinstance(asset, expected_type) or (require_class and not asset.generated_class()):
        raise RuntimeError(f'{label}缺失或无效，请检查 Mineprep 资源：{path}')
    if path in versions:
        tag, expected = versions[path]
        actual = str(lib.get_metadata_tag(asset, tag) or '').strip()
        if actual != expected:
            unreal.log_warning(f'{path} 版本为 {actual or "未标记"}，建议更新至 v{expected}。')
    return asset


def load_control_rig(path):
    import unreal
    return _load(path, unreal.ControlRigBlueprint, CONTROL_RIGS)


def load_anim_blueprint(path):
    import unreal
    return _load(path, unreal.AnimBlueprint, ANIM_BLUEPRINTS)


def load_material(path):
    import unreal
    return _load(path, unreal.Material, MATERIALS, label='内置母材质', require_class=False)
