"""新版 v2 位图字库 font.png 解析器与版面计算（纯 Python + NumPy，不依赖 Unreal）。

完整移植自上游：sheetParse.js / sheet.js / flatSheet.js / alternates.js / order.js。
"""
from dataclasses import dataclass, field
import io
import math
from pathlib import Path
import struct
import threading

import cv2
import numpy as np

from mineprep import atomic_write
from . import catalog

CREEPER = '\U0001F633'
OPENING_QUOTE = '\U0001F629'
TERMINATOR_OPEN = '┫'
TERMINATOR_CLOSE = '┣'
DEFAULT_ORDER = (
    f"{CREEPER}abcdefghijklmnopqrstuvwxyz0123456789"
    f"&#()[]{{}}/\\?!.:-{OPENING_QUOTE}'+=<>%^*~,;_$£€@"
    f"{TERMINATOR_OPEN}{TERMINATOR_CLOSE}"
)

FIRST_ALT_KEY = 0xF0000
LAST_ALT_KEY = 0xFFFFD
CREEPER_NAME = 'Creeper A'
SHEET_GAP = 2
NOISE = 8

_EMPTY = 0
_GLYPH = 1
_GRID = 2
_BASELINE = 3
_TOPLINE = 4
_KINDS = np.array([_GLYPH, _TOPLINE, _BASELINE, -1, _GRID, -1, -1, _EMPTY], dtype=np.int8)

_LOCK = threading.RLock()
_FONT_CACHE = {}


def clear_font_cache():
    with _LOCK:
        _FONT_CACHE.clear()


def is_alternate_key(ch):
    cp = ord(ch)
    return FIRST_ALT_KEY <= cp <= LAST_ALT_KEY


def alternate_entries(meta):
    raw = meta.get('alternates')
    if raw is not None:
        items = raw
    else:
        order = meta.get('order') or DEFAULT_ORDER
        items = [{'name': CREEPER_NAME, 'char': 'A', 'glyph': CREEPER, 'default': ['top']}] if CREEPER in order else []
    out = []
    nxt = 0
    for item in items:
        key = item.get('glyph')
        if not key:
            key = chr(FIRST_ALT_KEY + nxt)
            nxt += 1
        out.append({**item, 'key': key})
    return out


def full_order(meta):
    order = meta.get('order') or DEFAULT_ORDER
    extra = ''.join(item['key'] for item in alternate_entries(meta) if not item.get('glyph'))
    return order + extra


def depth_shade(depth):
    return round((1.0 - depth) * 255)


def _shade_depth(shade):
    exact = 1.0 - shade / 255.0
    for cand in (round(exact * 8) / 8, round(exact * 100) / 100, round(exact * 1000) / 1000):
        if depth_shade(cand) == shade:
            return cand
    return exact


def _shade_levels(counts):
    groups = []
    for val in range(256):
        if not counts[val]:
            continue
        if groups and val - groups[-1][1] <= NOISE:
            groups[-1][1] = val
        else:
            groups.append([val, val])
    index = np.full(256, -1, dtype=np.int16)
    layers = []
    for at, (start, end) in enumerate(groups):
        best = start
        for v in range(start, end + 1):
            index[v] = at
            if counts[v] > counts[best]:
                best = v
        layers.append(_shade_depth(best))
    return layers, index


def read_rgba(path):
    """读取 8-bit 图像为 RGBA uint8 数组（支持中文路径）。"""
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None or img.dtype != np.uint8:
        raise ValueError(f'无法读取 8-bit 图片：{path}')
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    return cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA)


@dataclass
class Glyph:
    char: str
    advance: int
    origin_x: int
    bottom: int
    top: int
    width: int
    height: int
    mask: np.ndarray           # (height, width) uint8, row 0 = bottom (Y-up)
    depths: np.ndarray | None  # (height, width) uint8 layer index, or None
    stretch: list[int] | None  # sorted Y offsets relative to baseline
    row: int
    column: int
    source: object = None      # optional back-ref for stretched/sliced copies
    arc: dict | None = None    # arc metadata when stretched


@dataclass
class ParsedFont:
    id: str
    name: str
    meta: dict
    glyphs: dict[str, Glyph]
    cells: list[Glyph]
    cap_height: int
    height: int
    depth: int
    border: int
    layers: list[float] | None
    kerning: dict[str, int]
    alternates: list[dict]
    independent_layers: bool
    sheet_positions: dict[str, dict] = field(default_factory=dict)
    sheet_size: tuple[int, int] = (1, 1)
    forced_overlay_path: Path | None = None

    @property
    def space_width(self):
        if ' ' in self.glyphs:
            return self.glyphs[' '].advance
        return int(self.meta.get('spaceWidth') or catalog.DEFAULT_SPACE)

    @property
    def has_terminators(self):
        return TERMINATOR_OPEN in self.glyphs and TERMINATOR_CLOSE in self.glyphs

    @property
    def terminator_space_width(self):
        if not self.meta.get('terminatorSpace'):
            return 0
        if ' ' in self.glyphs:
            return self.space_width
        return int(self.meta.get('terminatorSpaceWidth') or self.space_width)


def parse_mask(rgba, order, gap):
    """向量化解析 font.png（完全对齐上游 sheetParse.js）。"""
    h, w = rgba.shape[:2]
    rgb = rgba[..., :3].astype(np.int16)
    cmax = rgb.max(axis=2)
    cmin = rgb.min(axis=2)
    is_grey = (cmax - cmin) <= NOISE * 2
    grey_val = np.rint(rgb.sum(axis=2) / 3.0).astype(np.uint8)

    bits = ((rgb[..., 0] > 127).astype(np.int8) << 2) | ((rgb[..., 1] > 127).astype(np.int8) << 1) | (rgb[..., 2] > 127).astype(np.int8)
    kind = np.where(is_grey, np.where(grey_val >= 255 - NOISE, _EMPTY, _GLYPH), _KINDS[bits]).astype(np.int8)

    bad = np.argwhere(kind == -1)
    if len(bad):
        y0, x0 = int(bad[0, 0]), int(bad[0, 1])
        raise ValueError(f'font.png 含有非法标记色 ({x0},{y0}): rgb({rgb[y0, x0, 0]}, {rgb[y0, x0, 1]}, {rgb[y0, x0, 2]})')

    glyph_mask_all = kind == _GLYPH
    counts = np.bincount(grey_val[glyph_mask_all], minlength=256)
    layers, shade_idx = _shade_levels(counts)
    layered = len(layers) > 1

    # 水平网格线：整行都是 _GRID
    h_lines = np.flatnonzero(np.all(kind == _GRID, axis=1)).tolist()
    if len(h_lines) < 2:
        raise ValueError('font.png 未检测到水平网格线')

    rows = []
    for i in range(len(h_lines) - 1):
        top = h_lines[i] + 1
        bottom = h_lines[i + 1] - 1
        if bottom < top:
            continue
        band = kind[top:bottom + 1, :]
        col_ok = np.all((band == _GRID) | (band == _BASELINE) | (band == _TOPLINE), axis=0)
        v_lines = np.flatnonzero(col_ok).tolist()
        if len(v_lines) < 2:
            continue
        left_col = kind[top:bottom + 1, 0]
        base_hits = np.flatnonzero(left_col == _BASELINE)
        top_hits = np.flatnonzero(left_col == _TOPLINE)
        baseline = int(top + base_hits[0]) if len(base_hits) else bottom
        topline = int(top + top_hits[0]) if len(top_hits) else top
        cells = []
        for c in range(len(v_lines) - 1):
            x = v_lines[c] + 1
            cw = v_lines[c + 1] - x
            sub = glyph_mask_all[top:bottom + 1, x:x + cw]
            ys, xs = np.nonzero(sub)
            if len(ys):
                box = (int(x + xs.min()), int(top + ys.min()), int(x + xs.max()), int(top + ys.max()))
            else:
                box = None
            cells.append((x, cw, box))
        rows.append((top, bottom, baseline, topline, cells))

    all_chars = list(order)
    alt_keys = [ch for ch in all_chars if is_alternate_key(ch)]
    characters = [ch for ch in all_chars if not is_alternate_key(ch)]
    total_cells = sum(len(r[4]) for r in rows)
    if ''.join(characters) == DEFAULT_ORDER and total_cells == len(all_chars) + 1:
        characters.append(' ')
    characters.extend(alt_keys)

    glyph_list = []
    cap_heights = []
    idx = 0
    for row_idx, (top, bottom, baseline, topline, cells) in enumerate(rows):
        cap_heights.append(baseline - topline + 1)
        for col_idx, (cx, cw, box) in enumerate(cells):
            if idx >= len(characters):
                break
            ch = characters[idx]
            idx += 1
            advance = cw + gap * 2
            if box is None:
                glyph_list.append(Glyph(
                    char=ch, advance=advance, origin_x=0, bottom=0, top=0,
                    width=0, height=0, mask=np.zeros((0, 0), dtype=np.uint8),
                    depths=None, stretch=None, row=row_idx, column=col_idx,
                ))
                continue
            min_x, min_y, max_x, max_y = box
            gw = max_x - min_x + 1
            gh = max_y - min_y + 1
            # Y-up：row 0 对应图像 max_y（底部）
            sub_mask = glyph_mask_all[min_y:max_y + 1, min_x:max_x + 1][::-1, :].astype(np.uint8).copy()
            if layered:
                sub_shades = grey_val[min_y:max_y + 1, min_x:max_x + 1][::-1, :]
                sub_depths = np.where(sub_mask, shade_idx[sub_shades], 0).astype(np.uint8).copy()
            else:
                sub_depths = None
            right_edge = kind[top:bottom + 1, cx + cw]
            st_hits = np.flatnonzero(right_edge == _BASELINE)
            stretch = sorted(int(baseline - (top + int(r))) for r in st_hits) if len(st_hits) else None
            glyph_list.append(Glyph(
                char=ch,
                advance=advance,
                origin_x=min_x - cx + gap,
                bottom=baseline - max_y,
                top=baseline - min_y + 1,
                width=gw,
                height=gh,
                mask=sub_mask,
                depths=sub_depths,
                stretch=stretch,
                row=row_idx,
                column=col_idx,
            ))

    if idx < len(characters):
        raise ValueError(f'font.png 单元格数 ({idx}) 少于字符表 ({len(characters)})')
    cap_height = cap_heights[0]
    return glyph_list, cap_height, (layers if layered else None)


def layer_mask(glyph, layer, independent=False):
    if glyph.depths is None:
        return glyph.mask
    if independent:
        return ((glyph.mask != 0) & (glyph.depths == layer)).astype(np.uint8)
    return ((glyph.mask != 0) & (glyph.depths <= layer)).astype(np.uint8)


def layer_slices(layers, depth, independent=False):
    if independent:
        return [{'from': 0, 'rows': max(1, round(v * depth))} for v in layers]
    out = []
    for idx, val in enumerate(layers):
        nxt = layers[idx + 1] if idx + 1 < len(layers) else 0.0
        low = round(nxt * depth)
        high = round(val * depth)
        if high > low or depth < 1:
            out.append({'from': low, 'rows': high - low})
        else:
            out.append({'from': min(low, depth - 1), 'rows': 1})
    return out


def compute_sheet_layout(cells, cap_height, depth, fit=False):
    """计算预制字体纹理图集中的每个字形定位（对齐上游 sheet.js sheetLayout）。"""
    rows = {}
    for g in sorted((c for c in cells if (c.source or c).width > 0), key=lambda c: (c.row, c.column)):
        rows.setdefault(g.row, []).append(g)
    positions = {}
    band = 0
    max_w = 1
    for row_cells in rows.values():
        shown = [g for g in row_cells if g.height > 0]
        if fit:
            rise = max((g.top for g in shown), default=0)
            drop = min((g.bottom for g in shown), default=0)
        else:
            rise = max([cap_height] + [g.top for g in row_cells])
            drop = min([0] + [g.bottom for g in row_cells])
        x = 0
        for g in row_cells:
            key = g.source.char if g.source is not None else g.char
            positions[key] = {
                'x': x,
                'top': band + depth + rise - g.top,
                'up': band,
                'down': band + depth + rise - drop,
                'width': g.width,
                'height': g.height,
            }
            if g.width > 0:
                max_w = max(max_w, x + g.width)
                x += g.width + SHEET_GAP
        band += depth * 2 + rise - drop + SHEET_GAP
    total_h = max((p['down'] + depth for p in positions.values()), default=1)
    return positions, (max_w, total_h)


def _layer_cell(glyph, layer, independent=False):
    mask = layer_mask(glyph, layer, independent)
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return Glyph(
            char=glyph.char, advance=glyph.advance, origin_x=glyph.origin_x,
            bottom=glyph.top, top=glyph.top, width=0, height=0,
            mask=np.zeros((0, 0), dtype=np.uint8), depths=None, stretch=None,
            row=glyph.row, column=glyph.column, source=glyph,
        )
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    cw, ch = x1 - x0 + 1, y1 - y0 + 1
    sub_mask = mask[y0:y1 + 1, x0:x1 + 1].copy()
    sub_depths = glyph.depths[y0:y1 + 1, x0:x1 + 1].copy() if glyph.depths is not None else None
    g = Glyph(
        char=glyph.char, advance=glyph.advance, origin_x=glyph.origin_x,
        bottom=glyph.bottom + y0, top=glyph.bottom + y1 + 1,
        width=cw, height=ch, mask=sub_mask, depths=sub_depths, stretch=None,
        row=glyph.row, column=glyph.column, source=glyph,
    )
    g._layer_left = x0
    return g


def expand_layered_texture(rgba, parsed_font):
    """将多层字体紧缩条带图展开为逐层标准 sheet 图集（对齐 flatSheet.js expandBands）。

    返回 list[np.ndarray]，第 i 项为第 i 层的 RGBA 图像（与 parsed_font.sheet_positions 对齐）。
    """
    layers = parsed_font.layers
    if not layers or len(layers) < 2:
        return [rgba]

    depth = parsed_font.depth
    cap_height = parsed_font.cap_height
    indep = parsed_font.independent_layers
    full_pos = parsed_font.sheet_positions
    full_w, full_h = parsed_font.sheet_size
    slices = layer_slices(layers, depth, indep)

    # 先检查图像是否本身就是未分层的单层图集尺寸
    img_h, img_w = rgba.shape[:2]
    if img_w % full_w == 0 and img_h == full_h * (img_w // full_w):
        return [rgba for _ in layers]

    bands = []
    offset = 0
    for li, sl in enumerate(slices):
        lcells = [_layer_cell(c, li, indep) for c in parsed_font.cells]
        bpos, (bw, bh) = compute_sheet_layout(lcells, cap_height, sl['rows'], fit=True)
        # 保留每个字形的裁切信息
        cell_map = {c.source.char: c for c in lcells}
        bands.append({'slice': sl, 'pos': bpos, 'cells': cell_map, 'offset': offset, 'width': bw, 'height': bh})
        offset += bh

    compact_w = max(b['width'] for b in bands)
    if compact_w <= 0 or img_w % compact_w != 0:
        return [rgba for _ in layers]
    density = img_w // compact_w
    if img_h != offset * density:
        return [rgba for _ in layers]

    out_layers = []
    wide = full_w * density
    tall = full_h * density
    for b in bands:
        sl = b['slice']
        canvas = np.zeros((tall, wide, 4), dtype=np.uint8)
        for ch, at in full_pos.items():
            lcell = b['cells'].get(ch)
            own = b['pos'].get(ch)
            if lcell is None or own is None or lcell.width == 0:
                continue
            left = getattr(lcell, '_layer_left', 0)
            src_g = lcell.source
            from_x = own['x'] * density
            to_x = (at['x'] + left) * density
            cols = lcell.width * density
            # 正面行
            rise = own['top'] - own['up'] - sl['rows'] + lcell.top
            src_y0 = (b['offset'] + own['up'] + sl['rows']) * density
            dst_y0 = (at['top'] + src_g.top - rise) * density
            face_rows = (own['down'] - own['up'] - sl['rows']) * density
            if face_rows > 0:
                src_slice = rgba[src_y0:src_y0 + face_rows, from_x:from_x + cols]
                h_copy = min(src_slice.shape[0], tall - max(0, dst_y0))
                if dst_y0 >= 0 and h_copy > 0:
                    canvas[dst_y0:dst_y0 + h_copy, to_x:to_x + cols] = src_slice[:h_copy]
            # 上/下边缘条带
            if sl['rows'] > 0:
                for is_up, src_band_y, dst_band_y, place in (
                    (True, b['offset'] + own['up'], at['up'], sl['from']),
                    (False, b['offset'] + own['down'], at['down'], depth - sl['from'] - sl['rows']),
                ):
                    first = src_band_y * density
                    end = (src_band_y + sl['rows']) * density - 1
                    for j in range(depth * density):
                        inside = j - place * density
                        sy = first if inside < 0 else min(end, first + inside)
                        dy = dst_band_y * density + j
                        if 0 <= sy < img_h and 0 <= dy < tall:
                            canvas[dy, to_x:to_x + cols] = rgba[sy, from_x:from_x + cols]
        out_layers.append(canvas)
    return out_layers


def _resolve_alternates(meta, glyphs, base_kerning):
    entries = alternate_entries(meta)
    multicase = bool(meta.get('multicase'))
    found = []
    merged_kern = dict(base_kerning)
    for item in entries:
        key = item['key']
        g = glyphs.get(key)
        if g is None or g.width == 0:
            continue
        ch = item['char'] if multicase else item['char'].lower()
        own_kern = catalog._flatten_kerning(item.get('kerning'))
        found.append({
            'name': item['name'],
            'char': ch,
            'key': key,
            'default': list(item.get('default') or []),
            '_kerning': own_kern,
        })
    if found:
        unslotted = [a for a in found if is_alternate_key(a['key'])]

        def forms(c):
            return [c] + [a['key'] for a in unslotted if a['char'] == c]

        for pair, amt in list(base_kerning.items()):
            if len(pair) != 2:
                continue
            for l in forms(pair[0]):
                for r in forms(pair[1]):
                    merged_kern.setdefault(l + r, amt)
        for a in found:
            def own(c):
                return [a['key']] if c == a['char'] else forms(c)
            for pair, amt in a['_kerning'].items():
                if len(pair) != 2:
                    continue
                for l in own(pair[0]):
                    for r in own(pair[1]):
                        merged_kern[l + r] = amt
    cleaned = [{k: v for k, v in a.items() if k != '_kerning'} for a in found]
    return cleaned, merged_kern


def load_font(font_id, cache=None):
    """加载并缓存解析后的 v2 字体对象。"""
    stamp = catalog._manifest_stamp(cache)
    key = (stamp, 'font', font_id)
    with _LOCK:
        if key in _FONT_CACHE:
            return _FONT_CACHE[key]

    meta = catalog.font_meta(font_id, cache)
    rgba = read_rgba(meta['font_png'])
    border = catalog.default_border('top', meta)
    depth = catalog.default_depth(meta)
    cells, cap_height, layers = parse_mask(rgba, full_order(meta), border)
    glyphs = {g.char: g for g in cells}
    alternates, kerning = _resolve_alternates(meta, glyphs, meta.get('kerning') or {})
    sheet_pos, sheet_sz = compute_sheet_layout(cells, cap_height, depth, fit=False)

    parsed = ParsedFont(
        id=font_id,
        name=meta['name'],
        meta=meta,
        glyphs=glyphs,
        cells=cells,
        cap_height=cap_height,
        height=int(meta.get('height') or (cap_height + border * 2)),
        depth=depth,
        border=border,
        layers=layers,
        kerning=kerning,
        alternates=alternates,
        independent_layers=(meta.get('layerDepth') == 'independent'),
        sheet_positions=sheet_pos,
        sheet_size=sheet_sz,
        forced_overlay_path=meta.get('forced_overlay_png'),
    )
    with _LOCK:
        if len(_FONT_CACHE) > 64:
            _FONT_CACHE.clear()
        _FONT_CACHE[key] = parsed
    return parsed


def load_shape_font(shape_id, cache=None):
    """加载 PNG 类型的形状（如 minecraft-ten-blank），复用完全相同的字形解析器。"""
    stamp = catalog._manifest_stamp(cache)
    key = (stamp, 'shape_font', shape_id)
    with _LOCK:
        if key in _FONT_CACHE:
            return _FONT_CACHE[key]

    info = catalog.shapes(cache).get(shape_id)
    if not info or info['kind'] != 'png' or not info['font_png']:
        raise ValueError(f'形状不是 PNG 字形类型：{shape_id}')
    rgba = read_rgba(info['font_png'])
    border = catalog.default_border('top', info)
    depth = catalog.default_depth(info)
    order = info.get('order') or 'x'
    cells, cap_height, layers = parse_mask(rgba, order, border)
    glyphs = {g.char: g for g in cells}
    sheet_pos, sheet_sz = compute_sheet_layout(cells, cap_height, depth, fit=False)
    parsed = ParsedFont(
        id=shape_id,
        name=info['name'],
        meta=info,
        glyphs=glyphs,
        cells=cells,
        cap_height=cap_height,
        height=int(info.get('height') or (cap_height + border * 2)),
        depth=depth,
        border=border,
        layers=layers,
        kerning={},
        alternates=[],
        independent_layers=False,
        sheet_positions=sheet_pos,
        sheet_size=sheet_sz,
    )
    with _LOCK:
        _FONT_CACHE[key] = parsed
    return parsed


# ---------------------------------------------------------------------------
# 内置点阵字体（Unifont 中文/Unicode 回退 + Mojangles 原版大小写标语）与像素步长推断
# ---------------------------------------------------------------------------

_UNIFONT_LOCK = threading.RLock()
_UNIFONT_PIL = None
_UNIFONT_TRIED = False
_MOJANGLES_PIL = None
_MOJANGLES_TRIED = False
_FALLBACK_GLYPH_CACHE = {}
_MOJANGLES_GLYPH_CACHE = {}


def _find_project_font_uasset(filename, *, glob_pattern=None):
    """定位工程 Content/Mineprep/插件贴图/字体/ 下的内置字体 .uasset（兼容 UE、离线测试与版本改名）。"""
    # 预览与构建都可能在工作线程中首次加载字体，避免调用 unreal.Paths。
    here = Path(__file__).resolve()
    for parent in here.parents:
        folder = parent / 'Content' / 'Mineprep' / '插件贴图' / '字体'
        if not folder.is_dir():
            continue
        exact = folder / filename
        if exact.is_file():
            return exact
        if glob_pattern:
            matches = sorted(folder.glob(glob_pattern), key=lambda p: p.stat().st_mtime, reverse=True)
            if matches:
                return matches[0]
    return None


def _extract_sfnt_from_uasset(uasset_path, *, min_size=1000):
    """从 UE FontFace .uasset 二进制块中安全校验并提取内嵌 OpenType/TrueType SFNT 字体数据。"""
    try:
        raw = Path(uasset_path).read_bytes()
    except OSError:
        return None
    for sig in (b'OTTO', b'\x00\x01\x00\x00'):
        start = 0
        while True:
            pos = raw.find(sig, start)
            if pos < 0 or pos + 12 > len(raw):
                break
            start = pos + 1
            n_tbl, sr, es, rs = struct.unpack_from('>HHHH', raw, pos + 4)
            if not (4 <= n_tbl <= 64) or pos + 12 + n_tbl * 16 > len(raw):
                continue
            if es > 8 or sr != 16 * (1 << es) or rs != n_tbl * 16 - sr:
                continue
            tags = set()
            end = 0
            ok = True
            for i in range(n_tbl):
                t = raw[pos + 12 + i * 16:pos + 12 + i * 16 + 4]
                if not all(32 <= b <= 126 for b in t):
                    ok = False
                    break
                tags.add(t)
                off, ln = struct.unpack_from('>II', raw, pos + 12 + i * 16 + 8)
                end = max(end, off + ln)
            if ok and b'head' in tags and b'cmap' in tags and end >= min_size and pos + end <= len(raw):
                return raw[pos:pos + end]
    return None


def _load_embedded_pil_font(uasset_name, cache_name, pixel_size, *, min_size=1000, glob_pattern=None):
    try:
        from PIL import ImageFont
    except Exception:
        return None
    cache_file = catalog.cache_dir() / cache_name
    uasset = _find_project_font_uasset(uasset_name, glob_pattern=glob_pattern)
    font_bytes = None
    # 若工程内 .uasset 比提取缓存更新（例如用户升级了 unifont.uasset），自动重新提取
    cache_fresh = cache_file.is_file() and cache_file.stat().st_size >= min_size
    if cache_fresh and uasset is not None:
        try:
            if uasset.stat().st_mtime > cache_file.stat().st_mtime + 1.0:
                cache_fresh = False
        except OSError:
            pass
    if cache_fresh:
        try:
            font_bytes = cache_file.read_bytes()
        except OSError:
            font_bytes = None
    if font_bytes is None and uasset is not None:
        font_bytes = _extract_sfnt_from_uasset(uasset, min_size=min_size)
        if font_bytes:
            try:
                atomic_write(cache_file, font_bytes)
            except Exception:
                pass
    if font_bytes:
        try:
            return ImageFont.truetype(io.BytesIO(font_bytes), pixel_size)
        except Exception:
            return None
    return None


def _load_unifont_pil():
    """从 unifont.uasset（兼容 unifont*.uasset）提取内嵌 OpenType 点阵字库并加载 16px Pillow 字体对象。"""
    global _UNIFONT_PIL, _UNIFONT_TRIED
    with _UNIFONT_LOCK:
        if _UNIFONT_TRIED:
            return _UNIFONT_PIL
        _UNIFONT_TRIED = True
        _UNIFONT_PIL = _load_embedded_pil_font(
            'unifont.uasset', 'unifont_fallback.otf', 16, min_size=100000, glob_pattern='unifont*.uasset',
        )
        return _UNIFONT_PIL


def _load_mojangles_pil():
    """从 Minecraft-Seven.uasset 提取内嵌 Mojangles TrueType 并以原生 8px 加载（完整保留大小写）。"""
    global _MOJANGLES_PIL, _MOJANGLES_TRIED
    with _UNIFONT_LOCK:
        if _MOJANGLES_TRIED:
            return _MOJANGLES_PIL
        _MOJANGLES_TRIED = True
        _MOJANGLES_PIL = _load_embedded_pil_font('Minecraft-Seven.uasset', 'minecraft_seven_mojangles.ttf', 8, min_size=10000)
        return _MOJANGLES_PIL


def has_mojangles():
    """检查工程内置 Mojangles 大小写点阵字体（Minecraft-Seven.uasset）是否可用。"""
    return _load_mojangles_pil() is not None


def mojangles_glyph(ch, target_cap_height=42):
    """用内置 Minecraft-Seven.uasset 原生 8px 点阵渲染原版大小写 Mojangles 像素字形（标语专用）。"""
    if not ch or ch.isspace() or not (33 <= ord(ch) <= 126):
        return None
    scale = max(1, int(round(float(target_cap_height) / 7.0)))
    key = (ch, scale)
    with _UNIFONT_LOCK:
        if key in _MOJANGLES_GLYPH_CACHE:
            return _MOJANGLES_GLYPH_CACHE[key]

    pil_font = _load_mojangles_pil()
    if pil_font is None:
        return None
    try:
        from PIL import Image, ImageDraw
        canvas = Image.new('1', (20, 20), 0)
        draw = ImageDraw.Draw(canvas)
        draw.fontmode = '1'
        draw.text((2, 4), ch, font=pil_font, fill=1)
        arr = np.asarray(canvas, dtype=np.uint8)
        ys, xs = np.nonzero(arr)
        if xs.size == 0 or ys.size == 0:
            return None
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        crop_td = (arr[y0:y1, x0:x1] > 0).astype(np.uint8)
        mask_bu = crop_td[::-1, :]
        if scale > 1:
            mask_bu = np.repeat(np.repeat(mask_bu, scale, axis=0), scale, axis=1)
        gh, gw = mask_bu.shape
        # Minecraft-Seven 原生 8px 的 ascent=7, descent=1；绘制起点 y=4 时基线位于 y=11
        baseline_y = 4 + 7
        bottom = int((baseline_y - y1) * scale)
        adv_px = max(x1 - x0 + 1, int(round(pil_font.getlength(ch))))
        glyph = Glyph(
            char=ch,
            advance=int(adv_px * scale),
            origin_x=max(0, (x0 - 2) * scale),
            bottom=bottom,
            top=bottom + gh,
            width=gw,
            height=gh,
            mask=mask_bu,
            depths=None,
            stretch=None,
            row=-1,
            column=-1,
        )
    except Exception:
        return None

    with _UNIFONT_LOCK:
        _MOJANGLES_GLYPH_CACHE[key] = glyph
    return glyph


def fallback_glyph(ch, target_cap_height=42, *, space_width=16):
    """用内置 Unifont 16px 点阵为缺失字符（如中文、全角标点）即时生成像素字形。"""
    if not ch or ch.isspace():
        return None
    scale = max(1, int(round(float(target_cap_height) / 14.0)))
    key = (ch, scale)
    with _UNIFONT_LOCK:
        if key in _FALLBACK_GLYPH_CACHE:
            return _FALLBACK_GLYPH_CACHE[key]

    pil_font = _load_unifont_pil()
    if pil_font is None:
        return None
    try:
        from PIL import Image, ImageDraw
        canvas = Image.new('1', (24, 24), 0)
        draw = ImageDraw.Draw(canvas)
        draw.fontmode = '1'
        draw.text((2, 2), ch, font=pil_font, fill=1)
        arr = np.asarray(canvas, dtype=np.uint8)
        ys, xs = np.nonzero(arr)
        if xs.size == 0 or ys.size == 0:
            return None
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        crop_td = (arr[y0:y1, x0:x1] > 0).astype(np.uint8)
        # 转为自底向上 mask 并按整数倍清晰放大（保留纯粹点阵方格）
        mask_bu = crop_td[::-1, :]
        if scale > 1:
            mask_bu = np.repeat(np.repeat(mask_bu, scale, axis=0), scale, axis=1)
        gh, gw = mask_bu.shape
        # Unifont 16px 的基线约在绘制起点 + 14px 处（y=16 对应基线 0）
        baseline_y = 2 + 14
        bottom_px = max(-3, baseline_y - y1)
        bottom = int(bottom_px * scale)
        # 字符步进宽度：全角/中文按实际像素宽度 + 1 个点阵像素间隔
        adv_raw = int(round(pil_font.getlength(ch)))
        advance = max(gw + scale, int(adv_raw * scale))
        origin_x = max(0, (x0 - 2) * scale)
        glyph = Glyph(
            char=ch,
            advance=advance,
            origin_x=origin_x,
            bottom=bottom,
            top=bottom + gh,
            width=gw,
            height=gh,
            mask=mask_bu,
            depths=None,
            stretch=None,
            row=-1,   # 标记为 Unifont 回退字形（不在原字体预制 PNG 图集中）
            column=-1,
        )
    except Exception:
        return None

    with _UNIFONT_LOCK:
        if len(_FALLBACK_GLYPH_CACHE) > 2048:
            _FALLBACK_GLYPH_CACHE.clear()
        _FALLBACK_GLYPH_CACHE[key] = glyph
    return glyph


def glyph_pixel_size(parsed_font):
    """估算该字体 1 个“像素块”对应的字体单位数（如 minecraft-seven 为 6，minecraft-ten 为 4）。"""
    if parsed_font is None:
        return 4.0
    runs = []
    for ch in ('p', 'e', 'o', 'H', 'E', '0', 'a'):
        g = parsed_font.glyphs.get(ch)
        if g is None or g.mask.size == 0:
            continue
        for row in g.mask:
            cur = 0
            for v in row:
                if v:
                    cur += 1
                elif cur > 0:
                    runs.append(cur)
                    cur = 0
            if cur > 0:
                runs.append(cur)
        if len(runs) >= 24:
            break
    if runs:
        g_val = runs[0]
        for r in runs[1:]:
            g_val = math.gcd(g_val, r)
        if 2 <= g_val <= 12:
            return float(g_val)
    return float(max(1, round(parsed_font.cap_height / 7.0)))
