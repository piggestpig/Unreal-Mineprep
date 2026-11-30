"""装扮 GLB/uasset 导入、内容哈希缓存、骨架拓扑校验与自动物理资产挂载。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .wardrobe_catalog import (
    DEFAULT_WARDROBE_DEST,
    WARDROBE_ASSET_VERSION,
    WARDROBE_META_CHAINS,
    WARDROBE_META_ID,
    WARDROBE_META_SOURCE_HASH,
    WARDROBE_META_VERSION,
    WardrobeEntry,
)


def glb_source_digest(glb_bytes: bytes) -> str:
    """计算外部装扮 GLB 内容摘要，用于判断网格/贴图/权重变更后是否需要自动重导。"""
    return hashlib.sha256(glb_bytes).hexdigest()[:16]


def normalize_bone_parents(bone_parents) -> dict[str, str | None]:
    """规范化 `骨名 -> 父骨名` 映射（将空串与 `'None'` 统一为 `None`）。"""
    out: dict[str, str | None] = {}
    for bone, parent in (bone_parents or {}).items():
        bname = str(bone)
        if parent is None:
            pname = None
        else:
            p_str = str(parent).strip()
            pname = None if (not p_str or p_str == 'None') else p_str
        out[bname] = pname
    return out


def skeleton_parents_match(existing_parents, target_parents) -> bool:
    """严格比对完整 `骨名 -> 父骨名` 层级映射（与 `publish_skinned_glb._check_reimport` 保持一致）。"""
    if not existing_parents or not target_parents:
        return False
    return normalize_bone_parents(existing_parents) == normalize_bone_parents(target_parents)


def skeleton_topology_tag(bone_parents) -> str:
    """根据完整骨架父子层级生成确定性 6 位拓扑哈希标签（骨架拓扑变化时用于路由到独立资产路径）。"""
    norm = normalize_bone_parents(bone_parents)
    sig = json.dumps(sorted(norm.items()), ensure_ascii=False)
    return hashlib.sha1(sig.encode('utf-8')).hexdigest()[:6]


def resolve_wardrobe_asset_name(entry_id: str, existing_bone_parents, incoming_bone_parents) -> str:
    """当已有资产骨架拓扑与新 GLB 不一致时，转向带拓扑哈希后缀的独立资产名，避免删除原目录。"""
    if not incoming_bone_parents or skeleton_parents_match(existing_bone_parents, incoming_bone_parents):
        return entry_id
    return f'{entry_id}_{skeleton_topology_tag(incoming_bone_parents)}'


def should_reuse_glb_mesh(*, existing_ver: str, existing_hash: str, source_hash: str, reload: bool = False) -> bool:
    """仅当非强制重载、版本一致且源 GLB 内容摘要未变化时复用已有 UE SkeletalMesh。"""
    if reload:
        return False
    return (
        str(existing_ver or '').strip() == WARDROBE_ASSET_VERSION
        and bool(source_hash)
        and str(existing_hash or '').strip() == str(source_hash).strip()
    )


def extract_glb_bone_parents(glb_bytes: bytes) -> dict[str, str | None]:
    """从 GLB 皮肤节点提取完整 `骨名 -> 父骨名` 映射（纯 Python，离线可用）。"""
    from mineprep.model import read_glb

    doc, _blob = read_glb(glb_bytes)
    skins = doc.get('skins') or []
    if not skins:
        return {}
    nodes = doc.get('nodes') or []
    joints = set(skins[0].get('joints') or [])
    parent_of: dict[int, int] = {}
    for ni, node in enumerate(nodes):
        for ch in node.get('children') or ():
            parent_of[int(ch)] = ni
    return {
        str(nodes[j].get('name', f'joint_{j}')): (
            str(nodes[parent_of[j]].get('name', f'joint_{parent_of[j]}'))
            if parent_of.get(j) in joints else None
        )
        for j in joints
    }


def _ue_mesh_bone_parents(mesh) -> dict[str, str | None]:
    import unreal

    try:
        skel = mesh.get_editor_property('skeleton')
    except Exception:
        skel = None
    if skel is None:
        return {}
    try:
        probe = unreal.SkeletalMeshComponent()
        probe.set_skeletal_mesh_asset(mesh)
        parents: dict[str, str | None] = {}
        for i in range(probe.get_num_bones()):
            bn = probe.get_bone_name(i)
            pn = probe.get_parent_bone(bn)
            p_str = str(pn) if pn and str(pn) != 'None' else None
            parents[str(bn)] = p_str
        return parents
    except Exception:
        return {}


def ensure_wardrobe_mesh(entry: WardrobeEntry, *, destination_root: str = DEFAULT_WARDROBE_DEST, reload: bool = False):
    """确保装扮对应的 UE SkeletalMesh 与无自碰撞胶囊体 PhysicsAsset 已就绪并返回。"""
    import unreal
    from mineprep.model_assets import RECIPE, SOURCE, publish_skinned_glb
    from . import wardrobe_physics

    lib = unreal.EditorAssetLibrary
    if entry.source == 'uasset':
        mesh = unreal.load_asset(entry.asset_path)
        if not isinstance(mesh, unreal.SkeletalMesh):
            raise RuntimeError(f'找不到兼容装扮资产: {entry.asset_path}')
        return mesh

    if entry.source != 'glb':
        raise ValueError(f'Unsupported wardrobe source: {entry.source!r}')

    glb_path = Path(entry.asset_path)
    if not glb_path.is_file():
        raise FileNotFoundError(f'找不到外部装扮 GLB: {glb_path}')
    glb_bytes = glb_path.read_bytes()
    source_hash = glb_source_digest(glb_bytes)

    bone_parents: dict[str, str | None] = {}
    try:
        bone_parents = extract_glb_bone_parents(glb_bytes)
        if bone_parents:
            for issue in wardrobe_physics.validate_dynamics_topology(bone_parents, entry):
                wardrobe_physics._warn(f'装扮 `{entry.id}` 骨架提示：{issue}')
    except Exception as exc:
        wardrobe_physics._warn(f'装扮 `{entry.id}` 骨架拓扑校验跳过：{exc}')

    asset_name = entry.id
    folder = f'{destination_root.rstrip("/")}/{asset_name}'
    dest = f'{folder}/SKM_{asset_name}'
    existing = unreal.load_asset(dest) if lib.does_asset_exist(dest) else None

    # 若已有资产骨架拓扑变化，绝不递归强删旧目录（保护其他关卡/镜头引用与撤销历史），
    # 直接转向带拓扑哈希后缀的独立路径，旧资产留给显式清理。
    if existing is not None and isinstance(existing, unreal.SkeletalMesh) and bone_parents:
        resolved_name = resolve_wardrobe_asset_name(entry.id, _ue_mesh_bone_parents(existing), bone_parents)
        if resolved_name != asset_name:
            asset_name = resolved_name
            folder = f'{destination_root.rstrip("/")}/{asset_name}'
            dest = f'{folder}/SKM_{asset_name}'
            existing = unreal.load_asset(dest) if lib.does_asset_exist(dest) else None

    if existing is not None and isinstance(existing, unreal.SkeletalMesh):
        ver = str(lib.get_metadata_tag(existing, WARDROBE_META_VERSION) or '').strip()
        ex_hash = str(lib.get_metadata_tag(existing, WARDROBE_META_SOURCE_HASH) or '').strip()
        has_valid_skel = (not bone_parents) or skeleton_parents_match(_ue_mesh_bone_parents(existing), bone_parents)
        if has_valid_skel and should_reuse_glb_mesh(
            existing_ver=ver, existing_hash=ex_hash, source_hash=source_hash, reload=reload
        ):
            wardrobe_physics.ensure_wardrobe_physics_asset(existing, entry, rebuild=False, source_hash=source_hash)
            return existing

    target = (folder, asset_name, existing if isinstance(existing, unreal.SkeletalMesh) else None)
    owner = {SOURCE: 'wardrobe_glb', RECIPE: f'wardrobe:{entry.id}'}
    meta = {
        WARDROBE_META_ID: entry.id,
        WARDROBE_META_VERSION: WARDROBE_ASSET_VERSION,
        WARDROBE_META_CHAINS: json.dumps(entry.dynamic_chains),
        WARDROBE_META_SOURCE_HASH: source_hash,
    }
    mesh = publish_skinned_glb(target, glb_path, owner=owner, metadata=meta, allow_pose_change=True)
    if mesh is None:
        raise RuntimeError(f'烘焙装扮网格失败: {entry.id}')

    lib.set_metadata_tag(mesh, WARDROBE_META_ID, entry.id)
    lib.set_metadata_tag(mesh, WARDROBE_META_VERSION, WARDROBE_ASSET_VERSION)
    lib.set_metadata_tag(mesh, WARDROBE_META_CHAINS, json.dumps(entry.dynamic_chains))
    lib.set_metadata_tag(mesh, WARDROBE_META_SOURCE_HASH, source_hash)
    lib.save_loaded_asset(mesh)

    wardrobe_physics.ensure_wardrobe_physics_asset(mesh, entry, rebuild=reload, source_hash=source_hash)
    return mesh
