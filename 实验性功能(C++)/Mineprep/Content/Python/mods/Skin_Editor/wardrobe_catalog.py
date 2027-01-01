"""装扮目录、清单契约与外部 GLB 扫描（纯 Python，离线可导入）。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path

DEFAULT_WARDROBE_DEST = '/Game/mc/wardrobe'
WARDROBE_ASSET_VERSION = '4'
WARDROBE_META_VERSION = 'Mineprep.WardrobeVersion'
WARDROBE_META_ID = 'Mineprep.WardrobeId'
WARDROBE_META_CHAINS = 'Mineprep.WardrobeDynamicChains'
WARDROBE_META_SOURCE_HASH = 'Mineprep.WardrobeSourceHash'

WARDROBE_TAG_PREFIX = 'Mineprep.Wardrobe.'
WARDROBE_TAG_SLOT = 'Mineprep.Wardrobe.Slot='
WARDROBE_TAG_ID = 'Mineprep.Wardrobe.Id='
WARDROBE_TAG_PHYSICS = 'Mineprep.Wardrobe.Physics='
WARDROBE_TAG_ANCHOR = 'Mineprep.Wardrobe.Anchor='
WARDROBE_TAG_LOGIC_ANCHOR = 'Mineprep.Wardrobe.LogicAnchor='
WARDROBE_TAG_HOST = 'Mineprep.Wardrobe.Host='
WARDROBE_TAG_ANCHOR_OFFSET = 'Mineprep.Wardrobe.AnchorOffset='
WARDROBE_TAG_BASE_ROT = 'Mineprep.Wardrobe.BaseRot='
WARDROBE_TAG_BASE_SCALE = 'Mineprep.Wardrobe.BaseScale='
WARDROBE_TAG_MATERIAL = 'Mineprep.Wardrobe.Material='
WARDROBE_TAG_GRIP = 'Mineprep.Wardrobe.Grip='
WARDROBE_TAG_SOURCE = 'Mineprep.Wardrobe.Source='
WARDROBE_TAG_LABEL = 'Mineprep.Wardrobe.Label='

VALID_SLOTS = ('hair', 'hair_front', 'hat', 'face_acc', 'back', 'body', 'hand_l', 'hand_r')
HAND_SLOTS = ('hand_l', 'hand_r')
VALID_PHYSICS_MODES = ('static', 'dynamics', 'collision')
VALID_MATERIAL_MODES = ('sync_body', 'sample_tint')

SLOT_LABELS = {
    'all': ('全部', 'All'),
    'hair': ('头发', 'Hair'),
    'hair_front': ('胸前长发', 'Front Hair'),
    'hat': ('帽子', 'Hat'),
    'face_acc': ('面饰', 'Face'),
    'back': ('背部', 'Back'),
    'body': ('服装', 'Body'),
    'hand_l': ('左手', 'Left Hand'),
    'hand_r': ('右手', 'Right Hand'),
}

# 顶部筛选按钮与槽位的一对多分组：独立槽位 `hair_front` 可与 `hair` 自由叠戴，但在面板中同归「头发」分类。
SLOT_FILTER_GROUPS: dict[str, tuple[str, ...]] = {
    'hair': ('hair', 'hair_front'),
}


def slot_matches_filter(slot: str, filter_key: str) -> bool:
    if not filter_key or filter_key == 'all':
        return True
    return slot in SLOT_FILTER_GROUPS.get(filter_key, (filter_key,))


# 头部优先匹配 real_head（狼等动物 head -> real_head 层级），再回退到标准人形 head；
# 上胸优先匹配 upper_body，使胸前发饰随上身俯仰而不会在低头时穿入胸膛；
# 手部优先匹配专用手骨/插槽，再回退到直臂骨骼（由握点解析补出臂端偏移）。
ANCHOR_BONE_ALIASES: dict[str, tuple[str, ...]] = {
    'head': ('real_head', 'head', 'head_parts', 'Head'),
    'upper_body': ('upper_body', 'chest', 'spine_03', 'body', 'torso'),
    'torso': ('body', 'upper_body', 'spine_03', 'chest', 'torso'),
    'back': ('body', 'upper_body', 'spine_03', 'chest'),
    'root': ('root', 'pelvis', 'body'),
    'hand_r': ('right_hand', 'hand_r', 'right_arm', 'arm_r'),
    'hand_l': ('left_hand', 'hand_l', 'left_arm', 'arm_l'),
}

ASSETS_DIR = Path(__file__).resolve().parent / 'wardrobe_assets'


@dataclass(frozen=True)
class WardrobeEntry:
    id: str
    name_zh: str
    name_en: str
    slot: str
    anchor: str = 'head'
    source: str = 'glb'      # 'glb' | 'uasset'
    asset_path: str = ''     # GLB file path (source='glb') or UE asset path (source='uasset')
    tintable: bool = False
    default_physics: str = 'static'
    fixed_bones: tuple[str, ...] = ('root',)
    dynamic_chains: tuple[tuple[str, ...], ...] = ()
    default_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    default_rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)  # pitch, yaw, roll (deg)
    default_scale: float = 1.0
    allow_sync_body_material: bool = False
    thumbnail_path: str = ''
    description_zh: str = ''
    description_en: str = ''
    tags: tuple[str, ...] = field(default_factory=tuple)
    lite_variant: WardrobeEntry | None = None

    def display_name(self, lang: str = 'zh') -> str:
        return self.name_en if lang == 'en' else self.name_zh

    def has_lite(self) -> bool:
        return self.lite_variant is not None

    def resolve_variant(self, use_lite: bool = False) -> WardrobeEntry:
        if use_lite and self.lite_variant is not None:
            return self.lite_variant
        return self


_GLB_STATS_CACHE: dict[tuple[str, int, int], dict[str, int]] = {}


_THUMB_EXTS = ('.jpg', '.jpeg', '.png')


def _resolve_thumbnail_path(
    data: dict | None,
    *,
    base_dir: Path | None = None,
    asset_path: str = '',
    source: str = 'glb',
) -> str:
    """按显式声明 → 同名伴随图片 → 预制目录 thumbnail.(jpg|png) 顺序解析缩略图路径。"""
    candidates: list[Path] = []
    if data:
        raw_thumb = str(data.get('thumbnail') or data.get('thumbnail_path') or '').strip()
        if raw_thumb:
            p = Path(raw_thumb)
            if not p.is_absolute() and base_dir is not None:
                p = base_dir / p
            candidates.append(p)
    if source == 'glb' and asset_path:
        ap = Path(asset_path)
        for ext in _THUMB_EXTS:
            candidates.append(ap.with_suffix(ext))
        if ap.name.lower() == 'model.glb':
            for ext in _THUMB_EXTS:
                candidates.append(ap.parent / f'thumbnail{ext}')
    if base_dir is not None and (base_dir / 'manifest.json').is_file():
        for ext in _THUMB_EXTS:
            candidates.append(base_dir / f'thumbnail{ext}')
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue
    return ''


def key_black_background_jpeg_bytes(raw: bytes, *, threshold: int = 28) -> bytes:
    """利用 OpenCV 从四边泛洪抠除纯黑底 JPEG 的外部黑色背景，输出带透明通道的 PNG 内存字节。

    使用外扩 1px 哨兵边界的单次 `cv2.floodFill` 覆盖全部外缘近黑连通域（抗 JPEG 8x8 DCT 噪点，
    同时不误伤发丝内部暗部阴影）；缺少 `cv2`/`numpy` 时安全回退返回原字节。
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return raw

    bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        return raw

    peak = bgr.max(axis=2)
    pad = np.pad((peak <= int(threshold)).astype(np.uint8), 1, constant_values=1)
    cv2.floodFill(pad, None, (0, 0), 2, flags=4)
    bg = pad[1:-1, 1:-1] == 2

    # Trim 1-px JPEG ringing fringe immediately touching keyed background
    kernel = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], np.uint8)
    bg |= (cv2.dilate(bg.astype(np.uint8), kernel) > 0) & (peak <= int(threshold) + 14)

    bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
    bgra[bg, 3] = 0
    ok, enc = cv2.imencode('.png', bgra, [int(cv2.IMWRITE_PNG_COMPRESSION), 1])
    return enc.tobytes() if ok else raw


def load_thumbnail_buffer(thumb_path: str | Path, *, black_key_threshold: int = 28) -> bytes:
    """读取缩略图文件；若为 JPG/JPEG 则自动抠除黑色背景并返回带透明通道的 PNG 内存字节。"""
    p = Path(thumb_path)
    raw = p.read_bytes()
    if p.suffix.lower() in ('.jpg', '.jpeg'):
        return key_black_background_jpeg_bytes(raw, threshold=black_key_threshold)
    return raw


def inspect_glb_stats(glb_path: str | Path) -> dict[str, int] | None:
    """纯 Python 解析 GLB 顶点数、三角面数与骨骼数，按 `(路径, mtime, 字节数)` 内存缓存。"""
    if not glb_path:
        return None
    p = Path(glb_path)
    try:
        st = p.stat()
    except OSError:
        return None
    cache_key = (str(p.resolve()), int(st.st_mtime_ns), int(st.st_size))
    cached = _GLB_STATS_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    try:
        from mineprep.model import read_glb
        doc, _blob = read_glb(p.read_bytes())
    except Exception:
        return None

    accessors = doc.get('accessors') or []
    verts = 0
    faces = 0
    for mesh in doc.get('meshes') or ():
        for prim in mesh.get('primitives') or ():
            attrs = prim.get('attributes') or {}
            pos_idx = attrs.get('POSITION')
            v_count = int(accessors[pos_idx].get('count', 0)) if isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors) else 0
            verts += v_count
            mode = int(prim.get('mode', 4))
            idx_acc = prim.get('indices')
            if isinstance(idx_acc, int) and 0 <= idx_acc < len(accessors):
                i_count = int(accessors[idx_acc].get('count', 0))
            else:
                i_count = v_count
            if mode == 4:  # TRIANGLES
                faces += i_count // 3
            elif mode in (5, 6):  # TRIANGLE_STRIP / TRIANGLE_FAN
                faces += max(0, i_count - 2)

    skins = doc.get('skins') or []
    bones = len(skins[0].get('joints') or ()) if skins else 0
    stats = {'verts': verts, 'faces': faces, 'bones': bones}
    _GLB_STATS_CACHE[cache_key] = stats
    return dict(stats)


def entry_asset_stats(entry: WardrobeEntry | None) -> dict[str, int] | None:
    if entry is None or entry.source != 'glb' or not entry.asset_path:
        return None
    return inspect_glb_stats(entry.asset_path)


def format_entry_meta_lines(
    entry: WardrobeEntry | None,
    lang: str = 'zh',
    stats: dict[str, int] | None = None,
) -> tuple[str, str]:
    """返回装扮右栏展示的技术信息两行：（资产名+默认挂点，顶点数+面数+骨骼数）。"""
    if entry is None:
        return ('', '')
    asset_name = entry.id
    if lang == 'en':
        line1 = f'Asset: {asset_name} · Anchor: {entry.anchor}'
    else:
        line1 = f'资产：{asset_name} · 默认挂点：{entry.anchor}'

    st = stats if stats is not None else entry_asset_stats(entry)
    if not st:
        return (line1, '')
    if lang == 'en':
        line2 = f"Verts: {st['verts']:,} · Faces: {st['faces']:,} · Bones: {st['bones']}"
    else:
        line2 = f"顶点：{st['verts']:,} · 面数：{st['faces']:,} · 骨骼：{st['bones']}"
    return (line1, line2)


def _normalize_vec3(value, default=(0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    if not value or len(value) != 3:
        return tuple(float(v) for v in default)
    return (float(value[0]), float(value[1]), float(value[2]))


def _normalize_chains(raw) -> tuple[tuple[str, ...], ...]:
    if not raw:
        return ()
    out = []
    for chain in raw:
        if isinstance(chain, (list, tuple)) and len(chain) >= 2:
            cleaned = tuple(str(b).strip() for b in chain if str(b).strip())
            if len(cleaned) >= 2:
                out.append(cleaned)
    return tuple(out)


def entry_from_dict(data: dict, *, base_dir: Path | None = None) -> WardrobeEntry:
    item_id = str(data.get('id') or '').strip()
    if not item_id:
        raise ValueError('Wardrobe manifest entry requires non-empty "id"')
    slot = str(data.get('slot') or 'hair').strip().lower()
    if slot not in VALID_SLOTS:
        raise ValueError(f'{item_id}: invalid slot {slot!r} (expected one of {VALID_SLOTS})')
    physics = str(data.get('default_physics') or 'static').strip().lower()
    if physics not in VALID_PHYSICS_MODES:
        raise ValueError(f'{item_id}: invalid default_physics {physics!r}')
    source = str(data.get('source') or 'glb').strip().lower()
    if source not in ('glb', 'uasset'):
        raise ValueError(f'{item_id}: invalid source {source!r}')

    asset_path = str(data.get('asset_path') or data.get('glb_file') or '').strip()
    if source == 'glb' and asset_path and base_dir is not None:
        p = Path(asset_path)
        if not p.is_absolute():
            asset_path = str((base_dir / p).resolve())

    fixed = tuple(str(b).strip() for b in (data.get('fixed_bones') or ('root',)) if str(b).strip())
    chains = _normalize_chains(data.get('dynamic_chains'))
    thumb_path = _resolve_thumbnail_path(data, base_dir=base_dir, asset_path=asset_path, source=source)

    lite_entry = None
    raw_lite = data.get('lite')
    if isinstance(raw_lite, dict):
        merged_lite = dict(data)
        merged_lite.pop('lite', None)
        merged_lite.pop('asset_path', None)
        merged_lite.pop('glb_file', None)
        merged_lite.update(raw_lite)
        merged_lite['id'] = raw_lite.get('id') or f'{item_id}_lite'
        merged_lite['name_zh'] = raw_lite.get('name_zh') or f"{data.get('name_zh') or data.get('name') or item_id}（精简版）"
        merged_lite['name_en'] = raw_lite.get('name_en') or f"{data.get('name_en') or data.get('name') or item_id} (Lite)"
        if thumb_path and not merged_lite.get('thumbnail') and not merged_lite.get('thumbnail_path'):
            merged_lite['thumbnail_path'] = thumb_path
        lite_entry = entry_from_dict(merged_lite, base_dir=base_dir)

    return WardrobeEntry(
        id=item_id,
        name_zh=str(data.get('name_zh') or data.get('name') or item_id),
        name_en=str(data.get('name_en') or data.get('name') or item_id),
        slot=slot,
        anchor=str(data.get('anchor') or ('head' if slot in ('hair', 'hat', 'face_acc') else 'torso')).strip(),
        source=source,
        asset_path=asset_path,
        tintable=bool(data.get('tintable', slot == 'hair')),
        default_physics=physics,
        fixed_bones=fixed or ('root',),
        dynamic_chains=chains,
        default_offset=_normalize_vec3(data.get('default_offset')),
        default_rotation=_normalize_vec3(data.get('default_rotation')),
        default_scale=float(data.get('default_scale', 1.0)),
        allow_sync_body_material=bool(data.get('allow_sync_body_material', False)),
        thumbnail_path=thumb_path,
        description_zh=str(data.get('description_zh') or ''),
        description_en=str(data.get('description_en') or ''),
        tags=tuple(str(t) for t in (data.get('tags') or ())),
        lite_variant=lite_entry,
    )


def _pair_lite_suffix_entries(entries: dict[str, WardrobeEntry]) -> list[WardrobeEntry]:
    """兼容外部目录中独立的 `<id>_lite` 条目：若同目录存在 `<id>` 且尚未声明 `lite`，自动合并为精简变体。"""
    merged = dict(entries)
    for eid in list(merged.keys()):
        if not eid.endswith('_lite') or eid not in merged:
            continue
        base_id = eid[:-5]
        base = merged.get(base_id)
        if base is not None and base.lite_variant is None:
            lite = merged.pop(eid)
            if not lite.thumbnail_path and base.thumbnail_path:
                lite = replace(lite, thumbnail_path=base.thumbnail_path)
            merged[base_id] = replace(base, lite_variant=lite)
    return list(merged.values())


def scan_directory(directory: Path) -> list[WardrobeEntry]:
    """扫描目录中的 wardrobe_manifest.json、子目录 manifest.json 及独立 .glb（含同名 .json 伴随清单）。"""
    if not directory or not directory.is_dir():
        return []
    entries: dict[str, WardrobeEntry] = {}

    manifest_path = directory / 'wardrobe_manifest.json'
    if manifest_path.is_file():
        payload = json.loads(manifest_path.read_text(encoding='utf-8'))
        items = payload.get('items', payload) if isinstance(payload, dict) else payload
        if isinstance(items, list):
            for raw in items:
                if isinstance(raw, dict):
                    entry = entry_from_dict(raw, base_dir=directory)
                    entries[entry.id] = entry

    # Scan per-preset subdirectories (`<dir>/<preset_id>/manifest.json`)
    for sub in sorted(directory.iterdir()):
        if not sub.is_dir() or sub.name.startswith(('.', '__')):
            continue
        sub_manifest = sub / 'manifest.json'
        if not sub_manifest.is_file():
            continue
        payload = json.loads(sub_manifest.read_text(encoding='utf-8'))
        items = payload.get('items', [payload]) if isinstance(payload, dict) else payload
        if isinstance(items, list):
            for raw in items:
                if isinstance(raw, dict):
                    entry = entry_from_dict(raw, base_dir=sub)
                    entries[entry.id] = entry

    covered_glbs: set[Path] = set()
    for e in entries.values():
        if e.source == 'glb' and e.asset_path:
            covered_glbs.add(Path(e.asset_path).resolve())
        if e.lite_variant is not None and e.lite_variant.source == 'glb' and e.lite_variant.asset_path:
            covered_glbs.add(Path(e.lite_variant.asset_path).resolve())
    for glb in sorted(directory.glob('*.glb')):
        resolved = glb.resolve()
        if resolved in covered_glbs:
            continue
        sidecar = glb.with_suffix('.json')
        if sidecar.is_file():
            raw = json.loads(sidecar.read_text(encoding='utf-8'))
            raw.setdefault('id', glb.stem)
            raw.setdefault('source', 'glb')
            raw.setdefault('asset_path', str(resolved))
            entry = entry_from_dict(raw, base_dir=directory)
        else:
            slot = 'hat' if 'hat' in glb.stem.lower() else 'hair'
            entry = WardrobeEntry(
                id=glb.stem,
                name_zh=glb.stem,
                name_en=glb.stem,
                slot=slot,
                anchor='head',
                source='glb',
                asset_path=str(resolved),
                tintable=(slot == 'hair'),
                default_physics='dynamics' if slot == 'hair' else 'static',
                thumbnail_path=_resolve_thumbnail_path(None, base_dir=directory, asset_path=str(resolved), source='glb'),
            )
        entries[entry.id] = entry

    return _pair_lite_suffix_entries(entries)


def load_catalog(*, extra_dirs=()) -> list[WardrobeEntry]:
    """汇总模组预制目录及用户自定义扩展目录，按 id 去重（后加载覆盖先加载）。"""
    by_id: dict[str, WardrobeEntry] = {}
    dirs = [ASSETS_DIR] + [Path(d) for d in extra_dirs if d]
    for directory in dirs:
        for entry in scan_directory(directory):
            by_id[entry.id] = entry

    return _pair_lite_suffix_entries(by_id)


def iter_all_variants(catalog=None):
    """遍历目录中的全部主条目与精简变体（用于测试与批量校验）。"""
    items = catalog if catalog is not None else load_catalog()
    for entry in items:
        yield entry
        if entry.lite_variant is not None:
            yield entry.lite_variant


def find_base_and_lite(item_id: str, catalog=None) -> tuple[WardrobeEntry | None, bool]:
    """按资产 ID（主版本或精简版）反查 `(主条目, 是否精简版)`。"""
    items = catalog if catalog is not None else load_catalog()
    target = str(item_id or '').strip()
    if not target:
        return (None, False)
    for entry in items:
        if entry.id == target:
            return (entry, False)
        if entry.lite_variant is not None and entry.lite_variant.id == target:
            return (entry, True)
    return (None, False)


def find_entry(item_id: str, catalog=None) -> WardrobeEntry | None:
    """按资产 ID 查找装扮条目（同时兼容主条目与精简变体 ID）。"""
    base, is_lite = find_base_and_lite(item_id, catalog)
    if base is None:
        return None
    return base.resolve_variant(is_lite)
