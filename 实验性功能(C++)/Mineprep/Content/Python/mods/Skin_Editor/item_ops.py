"""手持物品业务层：握姿预设、三来源解析（资源包/本地图片/UE 资产）、装备/替换/左右互换与最近记录。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
import hashlib
import json
from pathlib import Path
import re

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from . import wardrobe_ops as wops
from .wardrobe_catalog import (
    HAND_SLOTS,
    WARDROBE_TAG_ANCHOR,
    WARDROBE_TAG_ANCHOR_OFFSET,
    WARDROBE_TAG_BASE_ROT,
    WARDROBE_TAG_BASE_SCALE,
    WARDROBE_TAG_GRIP,
    WARDROBE_TAG_HOST,
    WARDROBE_TAG_ID,
    WARDROBE_TAG_LABEL,
    WARDROBE_TAG_LOGIC_ANCHOR,
    WARDROBE_TAG_SLOT,
    WARDROBE_TAG_SOURCE,
)

GRIP_KEYS = ('tool', 'bow', 'generic', 'custom')

COMMON_ITEM_IDS: tuple[str, ...] = (
    'minecraft:iron_sword',
    'minecraft:diamond_sword',
    'minecraft:iron_pickaxe',
    'minecraft:bow',
    'minecraft:golden_axe',
    'minecraft:fishing_rod',
    'minecraft:apple',
    'minecraft:golden_apple',
    'minecraft:book',
    'minecraft:carrot',
    'minecraft:ender_pearl',
    'minecraft:stick',
)

HISTORY_FILE = Path(__file__).resolve().parent / '__pycache__' / 'item_history.json'
CUSTOM_ITEM_DEST_ROOT = '/Game/mc/item_c'

_TOOL_PATTERNS = (
    'sword', '_axe', 'pickaxe', 'shovel', '_hoe', 'fishing_rod',
    'on_a_stick', 'blaze_rod', 'breeze_rod', 'trident', 'mace',
    'brush', 'spyglass', 'shears', 'flint_and_steel', 'torch', 'lantern',
)
_SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9_]+')

# 握姿基础变换（相对手腕/手臂末端原点，单位 cm / 度 / 倍率；左右手均用正缩放，绝不镜像负缩放）
# `import_item` 网格为 100×100×6.25 cm，+X 为图右、-Y 为图顶（+Y 为图底）、+Z 为正面法线：
# 剑柄在 (-28,+28,0) / 剑尖在 (+40,-40,0)；弓木弧在 (-16,-16,0) / 弓弦在 (+9,+9,0)；苹果蒂在 (0,-37,0)。
# 角色手骨局部系：+X 朝前、+Y 朝右、+Z 朝上；拳头握持区约在 (+6~+12.5, 0, +6)。
_GRIP_PRESET_TABLE: dict[str, dict[str, tuple[tuple[float, float, float], tuple[float, float, float], float]]] = {
    'tool': {
        'r': ((34.0, 0.0, 21.0), (-15.0, 0.0, 90.0), 0.65),
        'l': ((34.0, 0.0, 21.0), (-15.0, 0.0, 90.0), 0.65),
    },
    'bow': {
        'r': ((11.0, 0.0, 8.0), (45.0, 180.0, 90.0), 0.65),
        'l': ((11.0, 0.0, 8.0), (45.0, 180.0, 90.0), 0.65),
    },
    'generic': {
        'r': ((16.0, 0.0, 8.0), (0.0, -25.0, 90.0), 0.42),
        'l': ((16.0, 0.0, 8.0), (0.0, 25.0, 90.0), 0.42),
    },
    'custom': {
        'r': ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 1.0),
        'l': ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 1.0),
    },
}


def normalize_hand_slot(hand: str) -> str:
    h = str(hand or '').strip().lower()
    if h in ('l', 'left', 'hand_l'):
        return 'hand_l'
    if h in ('r', 'right', 'hand_r'):
        return 'hand_r'
    raise ValueError(f'Invalid hand slot: {hand!r}')


def hand_side_code(hand: str) -> str:
    return 'l' if normalize_hand_slot(hand) == 'hand_l' else 'r'


def classify_grip_preset(item_id_or_name: str, *, is_ue_asset: bool = False) -> str:
    """按物品 ID 或资产名推导默认握姿预设：'tool' | 'bow' | 'generic' | 'custom'（纯 Python）。"""
    raw = str(item_id_or_name or '').strip()
    if is_ue_asset and not raw.startswith('▣'):
        return 'custom'
    stem = raw.split(':', 1)[-1].lstrip('▣').strip().lower()
    if not stem:
        return 'generic'
    if stem == 'bow' or stem.endswith('_bow') or stem == 'crossbow':
        return 'bow'
    if stem == 'stick' or any(tok in stem for tok in _TOOL_PATTERNS):
        return 'tool'
    return 'generic'


def grip_base_transform(
    grip: str,
    hand: str,
) -> tuple[tuple[float, float, float], tuple[float, float, float], float]:
    """返回指定握姿预设与手位的 `(offset_xyz, rot_pyr, scale)` 基础变换（纯 Python）。"""
    key = grip if grip in _GRIP_PRESET_TABLE else 'generic'
    side = hand_side_code(hand)
    return _GRIP_PRESET_TABLE[key][side]


def custom_image_destination(
    image_path: str | Path,
    *,
    content_bytes: bytes | None = None,
    root: str = CUSTOM_ITEM_DEST_ROOT,
) -> tuple[str, str, str]:
    """为本地图片计算 8 位内容哈希隔离路径，返回 `(destination_path, asset_name, digest8)`（纯 Python）。

    `mineprep.import_item` 会在 `destination_path/item/{tex,mat}` 下写入同名贴图与材质，
    独立目录可防止同名文件覆盖默认资源包或不同图片互相污染。
    """
    p = Path(image_path)
    data = content_bytes if content_bytes is not None else p.read_bytes()
    digest8 = hashlib.sha256(data).hexdigest()[:8]
    safe_stem = _SAFE_NAME_RE.sub('_', p.stem).strip('_') or 'item'
    dest_dir = f'{root.rstrip("/")}/{digest8}'
    asset_name = f'{safe_stem}_{digest8}'
    return dest_dir, asset_name, digest8


def expected_pack_mesh_path(item_id: str, destination_path: str = '/Game/mc') -> str:
    """按 `mineprep.importer.import_item` 规则推算资源包物品的预期 StaticMesh 资产路径（纯 Python）。"""
    raw = str(item_id or '').strip()
    if ':' in raw:
        namespace, relative = raw.split(':', 1)
    else:
        namespace, relative = 'minecraft', raw
    name = relative.replace('/', '_')
    dest = destination_path.rstrip('/')
    if namespace and namespace != 'minecraft':
        name = f'{namespace}_{name}'
        ns_folder = namespace.replace('_', '__').replace('-', '_h').replace('.', '_d')
        dest = f'{dest}/{ns_folder}'
    if not dest.endswith('/item'):
        dest = f'{dest}/item'
    safe = _SAFE_NAME_RE.sub('_', name).strip('_') or 'GeneratedAsset'
    return f'{dest}/▣{safe}'


def resolve_pack_item_png(item_id: str, assets_dir: str | Path | None = None) -> Path | None:
    """定位当前资源包中某物品 ID 对应的 PNG 贴图路径。"""
    raw = str(item_id or '').strip()
    if not raw:
        return None
    if ':' in raw:
        namespace, relative = raw.split(':', 1)
    else:
        namespace, relative = 'minecraft', raw
    if assets_dir is None:
        from mineprep.settings import paths
        base = Path(str(paths.assets or '').strip())
    else:
        base = Path(assets_dir)
    if not str(base):
        return None
    cand = base / namespace / 'textures' / 'item' / f'{relative}.png'
    return cand if cand.is_file() else None


def load_recent_items(path: str | Path = HISTORY_FILE, *, max_items: int = 12) -> list[str]:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
        if isinstance(data, list):
            seen: set[str] = set()
            out: list[str] = []
            for entry in data:
                s = str(entry or '').strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
                    if len(out) >= max_items:
                        break
            return out
    except (OSError, ValueError):
        pass
    return []


def record_recent_item(item_id: str, path: str | Path = HISTORY_FILE, *, max_items: int = 12) -> list[str]:
    target = str(item_id or '').strip()
    items = load_recent_items(path, max_items=max_items)
    if not target:
        return items
    items = [target] + [x for x in items if x != target]
    items = items[:max_items]
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass
    return items


def pack_mesh_exists(item_id: str, destination_path: str = '/Game/mc') -> bool:
    if unreal is None or not item_id:
        return False
    return bool(unreal.EditorAssetLibrary.does_asset_exist(expected_pack_mesh_path(item_id, destination_path)))


def import_pack_item_mesh(item_id: str, *, destination_path: str = '/Game/mc', reload: bool = False):
    """按资源包物品 ID 复用或生成 StaticMesh（装备时才调用，预览期不调用）。"""
    import mineprep
    return mineprep.import_item(item_id, destination_path=destination_path, reload=reload)


def _webp_to_png(source: Path, dest: Path) -> Path:
    """import_item 不接受 WebP。保留原图分辨率和透明度，供 UE 后续重导。"""
    from PIL import Image
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        image.convert('RGBA').save(dest, format='PNG')
    return dest


def import_local_image_mesh(image_path: str | Path, *, reload: bool = False):
    """按本地图片内容哈希隔离路径导入或复用 StaticMesh。"""
    import mineprep
    p = Path(image_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f'找不到本地图片: {p}')
    dest_dir, asset_name, digest = custom_image_destination(p)
    if p.suffix.lower() == '.webp':
        intermediate = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_intermediate_dir()))
        png = intermediate / 'Mineprep' / 'Items' / digest / f'{asset_name}.png'
        p = _webp_to_png(p, png) if reload or not png.is_file() else png
    return mineprep.import_item(str(p), destination_path=dest_dir, asset_name=asset_name, reload=reload)


def _component_mesh_asset(comp):
    if comp is None:
        return None
    if isinstance(comp, unreal.StaticMeshComponent):
        return comp.get_editor_property('static_mesh')
    if isinstance(comp, unreal.SkeletalMeshComponent):
        return comp.get_skeletal_mesh_asset()
    return None


@dataclass(frozen=True)
class HandSlotState:
    slot: str
    comp: object | None
    mesh: object | None
    item_id: str
    label: str
    source: str
    grip: str
    anchor_bone: str
    is_custom_bone: bool
    user_offset: tuple[float, float, float]
    user_rotation: tuple[float, float, float]
    user_scale: float


def read_hand_slot_state(actor, hand: str) -> HandSlotState | None:
    """读取角色指定手槽的当前装备信息与用户微调参数。"""
    if unreal is None or actor is None:
        return None
    slot = normalize_hand_slot(hand)
    comp = wops.list_wardrobe_components(actor, include_hands=True).get(slot)
    if comp is None:
        return None
    mesh = _component_mesh_asset(comp)
    off = wops.get_component_offset(comp)
    rot = wops.get_component_user_rotation(comp)
    scl = wops.get_component_user_scale(comp)
    anchor_bone = wops.component_anchor(comp)
    auto_spec = wops.resolve_host_spec(actor, slot, prefer_head_host=False)
    is_custom_bone = bool(anchor_bone and (not auto_spec.valid or auto_spec.bone.casefold() != anchor_bone.casefold()))
    return HandSlotState(
        slot=slot,
        comp=comp,
        mesh=mesh,
        item_id=wops.component_item_id(comp),
        label=wops.component_label(comp) or wops.component_item_id(comp) or (mesh.get_name() if mesh else comp.get_name()),
        source=wops.component_source(comp),
        grip=wops.component_grip(comp) or 'custom',
        anchor_bone=anchor_bone,
        is_custom_bone=is_custom_bone,
        user_offset=(float(off.x), float(off.y), float(off.z)),
        user_rotation=(float(rot.pitch), float(rot.yaw), float(rot.roll)),
        user_scale=float(scl),
    )


def _pose_values(offset, rotation, scale):
    pos, rot = tuple(map(float, offset)), tuple(map(float, rotation))
    size = float(scale)
    if len(pos) != 3 or len(rot) != 3 or not all(map(math.isfinite, (*pos, *rot, size))):
        raise ValueError('握姿需要三维偏移、三维旋转及有限缩放值')
    return pos, rot, max(0.01, size)


@contextmanager
def _hand_transaction(actor, title, slots):
    """UE 事务只记录撤销。校验失败时还需恢复旧组件，不能要求用户手动撤销。"""
    if actor.get_world() != unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world():
        raise RuntimeError('仅可在编辑器关卡中修改手持物品')
    with unreal.ScopedEditorTransaction(title):
        worn = wops.list_wardrobe_components(actor)
        saved = [(c, list(c.component_tags), c.get_relative_transform(), _component_mesh_asset(c), c.is_visible())
                 for slot, c in worn.items() if slot in slots]
        try:
            yield
        except Exception:
            for c in actor.get_components_by_class(unreal.MeshComponent):
                if wops.component_slot(c) in slots and all(c != old[0] for old in saved):
                    wops._remove_child_component(actor, c)
            for c, tags, transform, mesh, visible in saved:
                c.component_tags = tags
                if _component_mesh_asset(c) != mesh:
                    if isinstance(c, unreal.StaticMeshComponent):
                        c.set_static_mesh(mesh)
                    else:
                        c.set_skeletal_mesh_asset(mesh)
                c.set_relative_transform(transform, False, True)
                c.set_visibility(visible)
            wops.apply_wardrobe_attachment(actor)
            raise


def _apply_handheld_in_tx(
    actor,
    slot: str,
    mesh_asset,
    *,
    item_id: str,
    label: str,
    source_tag: str,
    grip: str,
    offset: tuple[float, float, float],
    rotation: tuple[float, float, float],
    scale: float,
    bone_override: str = '',
    moving=None,
):
    is_skm = isinstance(mesh_asset, unreal.SkeletalMesh)
    is_sm = isinstance(mesh_asset, unreal.StaticMesh)
    if not (is_sm or is_skm):
        raise TypeError('手持资产仅支持 StaticMesh 或 SkeletalMesh')

    user_loc, user_rot, user_scl = _pose_values(offset, rotation, scale)
    spec = wops.resolve_host_spec(actor, slot, prefer_head_host=False, bone_override=bone_override)
    if not spec.valid:
        raise RuntimeError(spec.reason or f'{actor.get_actor_label()} 缺少可用手部挂点')

    target_cls = unreal.SkeletalMeshComponent if is_skm else unreal.StaticMeshComponent
    comp = moving or wops.list_wardrobe_components(actor).get(slot)
    replaced = None
    if comp is not None and not isinstance(comp, target_cls):
        replaced = comp
        replaced.modify()
        wops._remove_tag(replaced, WARDROBE_TAG_SLOT)
        comp = None
    if comp is None:
        comp = wops._add_child_component(actor, spec.comp, target_cls, f'Wardrobe_{slot}', slot=slot)
        # 新增组件可能触发蓝图 RerunConstructionScripts 重建 SCS，重新解析活体宿主
        spec = wops.resolve_host_spec(actor, slot, prefer_head_host=False, bone_override=bone_override)
        if not spec.valid:
            raise RuntimeError(f'{actor.get_actor_label()} 重建宿主后找不到手部挂点')

    grip_key = grip if grip in _GRIP_PRESET_TABLE else 'custom'
    grip_off, grip_rot, grip_scl = grip_base_transform(grip_key, slot)
    total_base_off = (
        spec.base_offset[0] + grip_off[0],
        spec.base_offset[1] + grip_off[1],
        spec.base_offset[2] + grip_off[2],
    )

    comp.modify()
    if _component_mesh_asset(comp) != mesh_asset:
        if is_sm:
            comp.set_static_mesh(mesh_asset)
        else:
            comp.set_skeletal_mesh_asset(mesh_asset)
    comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    comp.set_simulate_physics(False)
    comp.set_visibility(True)

    wops._write_tag(comp, WARDROBE_TAG_SLOT, slot)
    wops._write_tag(comp, WARDROBE_TAG_ID, item_id or mesh_asset.get_name())
    wops._write_tag(comp, WARDROBE_TAG_ANCHOR, spec.bone)
    wops._write_tag(comp, WARDROBE_TAG_LOGIC_ANCHOR, slot)
    wops._remove_tag(comp, WARDROBE_TAG_HOST)
    wops._write_tag(comp, WARDROBE_TAG_ANCHOR_OFFSET, wops._format_vec3(total_base_off))
    wops._write_tag(comp, WARDROBE_TAG_BASE_ROT, wops._format_vec3(grip_rot))
    wops._write_tag(comp, WARDROBE_TAG_BASE_SCALE, f'{grip_scl:.4f}'.rstrip('0').rstrip('.') or '1')
    wops._write_tag(comp, WARDROBE_TAG_GRIP, grip_key)
    wops._write_tag(comp, WARDROBE_TAG_SOURCE, source_tag)
    wops._write_tag(comp, WARDROBE_TAG_LABEL, label or item_id or mesh_asset.get_name())

    comp.set_relative_location(
        unreal.Vector(
            total_base_off[0] + user_loc[0],
            total_base_off[1] + user_loc[1],
            total_base_off[2] + user_loc[2],
        ),
        False,
        True,
    )
    comp.set_relative_rotation(wops._combine_rotations(grip_rot, user_rot), False, True)
    final_scl = grip_scl * user_scl
    comp.set_relative_scale3d(unreal.Vector(final_scl, final_scl, final_scl))

    wops.apply_wardrobe_attachment(actor)
    if not wops.is_component_attached_validly(actor, comp) or _component_mesh_asset(comp) != mesh_asset:
        raise RuntimeError(f'{actor.get_actor_label()} 手持挂接校验失败（{spec.bone}）')
    if replaced is not None and not wops._remove_child_component(actor, replaced):
        raise RuntimeError('无法移除原手持组件')
    return comp


def equip_handheld(
    actor,
    hand: str,
    mesh_asset,
    *,
    item_id: str = '',
    label: str = '',
    source_tag: str = '',
    grip: str | None = None,
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    scale: float = 1.0,
    bone_override: str = '',
):
    """为角色左手或右手装备 StaticMesh / SkeletalMesh 手持物（单事务可撤销）。"""
    if unreal is None or actor is None:
        raise RuntimeError('equip_handheld requires Unreal Editor and a valid actor')
    slot = normalize_hand_slot(hand)
    resolved_grip = grip or classify_grip_preset(
        item_id or (mesh_asset.get_name() if mesh_asset else ''),
        is_ue_asset=source_tag.startswith('asset:'),
    )
    tx_name = f'装备手持物品: {label or item_id or slot}'
    with _hand_transaction(actor, tx_name, (slot,)):
        return _apply_handheld_in_tx(
            actor,
            slot,
            mesh_asset,
            item_id=item_id,
            label=label,
            source_tag=source_tag,
            grip=resolved_grip,
            offset=offset,
            rotation=rotation,
            scale=scale,
            bone_override=bone_override,
        )


def update_handheld_pose(
    actor,
    hand: str,
    *,
    grip: str | None = None,
    offset: tuple[float, float, float] | None = None,
    rotation: tuple[float, float, float] | None = None,
    scale: float | None = None,
    bone_override: str | None = None,
) -> bool:
    """更新已装备手持物的握姿预设、挂点骨骼或用户微调（不重导资产，单事务可撤销）。"""
    if unreal is None or actor is None:
        return False
    slot = normalize_hand_slot(hand)
    state = read_hand_slot_state(actor, slot)
    if state is None or state.mesh is None:
        return False
    new_grip = state.grip if grip is None else grip
    new_off = state.user_offset if offset is None else offset
    new_rot = state.user_rotation if rotation is None else rotation
    new_scl = state.user_scale if scale is None else scale
    if bone_override is None:
        new_bone = state.anchor_bone if state.is_custom_bone else ''
    else:
        new_bone = str(bone_override).strip()
    with _hand_transaction(actor, '调整手持握姿', (slot,)):
        _apply_handheld_in_tx(
            actor,
            slot,
            state.mesh,
            item_id=state.item_id,
            label=state.label,
            source_tag=state.source,
            grip=new_grip,
            offset=new_off,
            rotation=new_rot,
            scale=new_scl,
            bone_override=new_bone,
        )
    return True


def swap_hands(actor) -> bool:
    """互换角色左右手装备（单事务可撤销，按目标手位重算骨骼与握姿，绝不镜像负缩放）。"""
    if unreal is None or actor is None:
        return False
    left = read_hand_slot_state(actor, 'hand_l')
    right = read_hand_slot_state(actor, 'hand_r')
    if left is None and right is None:
        return False
    # 校验目标手位是否可用（若有自定义骨骼则沿用）
    if left is not None:
        s_r = wops.resolve_host_spec(actor, 'hand_r', prefer_head_host=False, bone_override=left.anchor_bone if left.is_custom_bone else '')
        if not s_r.valid:
            raise RuntimeError(s_r.reason or '右手不可用，无法互换')
    if right is not None:
        s_l = wops.resolve_host_spec(actor, 'hand_l', prefer_head_host=False, bone_override=right.anchor_bone if right.is_custom_bone else '')
        if not s_l.valid:
            raise RuntimeError(s_l.reason or '左手不可用，无法互换')

    with _hand_transaction(actor, '互换左右手物品', HAND_SLOTS):
        # 在原组件上换槽位，保留组件引用、材质覆盖和动画实例。
        for state in (left, right):
            if state:
                if state.mesh is None:
                    raise RuntimeError('手持组件缺少网格体')
                state.comp.modify()
                wops._remove_tag(state.comp, WARDROBE_TAG_SLOT)
        for state, dest in ((left, 'hand_r'), (right, 'hand_l')):
            if state is None:
                continue
            _apply_handheld_in_tx(
                actor, dest, state.mesh, moving=state.comp,
                item_id=state.item_id, label=state.label, source_tag=state.source,
                grip=state.grip, offset=state.user_offset, rotation=state.user_rotation,
                scale=state.user_scale, bone_override=state.anchor_bone if state.is_custom_bone else '',
            )
    return True
