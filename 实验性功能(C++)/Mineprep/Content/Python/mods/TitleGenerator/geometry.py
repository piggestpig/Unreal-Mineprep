"""TitleGenerator v3 3D 几何引擎：贪心矩形切分、多层深度挤出、Arc 弧形、描边外壳、孔洞填充与 Shapes（纯 Python + NumPy）。

UE 局部坐标系约定（与旧版完全一致）：
- 正面朝向 +X，上方为 +Z，阅读方向（左→右）沿 -Y，单位为厘米。
- 三角面采用 UE 左手顺时针法线约定：-cross(p1-p0, p2-p0) 指向面外侧。
"""
from dataclasses import dataclass
import json
import math
import re

import numpy as np

from . import catalog, document, font_sheet

WORD_SHEET_GAP = 2
# 与上游 src/lib/geometry/placement.js 完全对齐的各行类型三轴基准缩放与基准俯仰角（UE Pitch = -ThreeJS RotX）
TYPE_SCALES_3D = {
    'top': (1.0, 1.0, 1.0),
    'bottom': (0.78042, 1.67665, 0.77035),
    'small': (0.39732, 0.43021, 0.33472),
    'splash': (0.42, 0.42, 0.42),
}
TYPE_SCALES = {k: v[0] for k, v in TYPE_SCALES_3D.items()}
TYPE_BASE_PITCH = {'top': 0.0, 'bottom': -90.0, 'small': 0.4, 'splash': 0.0}
BASE_UNIT_HEIGHT = 44.0

# Three.js (+X 右 / +Y 上 / +Z 前) -> UE (+X 前 / +Y 左 / +Z 上) 基底矩阵
_B_T2U = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
_LINE_ANCHORS = {
    'top': ('bottom', 'back'),
    'bottom': ('top', 'front'),
    'small': ('top', 'middle'),
    'splash': ('middle', 'middle'),
}


def _anchor_point(line_type, bmin_t, bmax_t, centre_t):
    """对齐上游 src/render/placement.js anchorOf：返回缩放锚点（Three.js 坐标系）。"""
    ay_mode, az_mode = _LINE_ANCHORS.get(line_type, ('middle', 'middle'))
    ay = bmin_t[1] if ay_mode == 'bottom' else (bmax_t[1] if ay_mode == 'top' else centre_t[1])
    az = bmin_t[2] if az_mode == 'back' else (bmax_t[2] if az_mode == 'front' else centre_t[2])
    return np.array([centre_t[0], ay, az], dtype=np.float64)


def _mat3_to_ue_rot(R_u):
    """将 UE 空间 3x3 纯旋转矩阵精确分解为 FRotator(pitch, yaw, roll)（Roll -> Pitch -> Yaw）。"""
    sp = max(-1.0, min(1.0, float(R_u[2, 0])))
    p = math.asin(sp)
    if abs(math.cos(p)) > 1e-6:
        y = math.atan2(float(R_u[1, 0]), float(R_u[0, 0]))
        r = math.atan2(float(-R_u[2, 1]), float(R_u[2, 2]))
    else:
        r = 0.0
        y = math.atan2(float(-R_u[0, 1]), float(R_u[1, 1]))
    return tuple(0.0 if abs(v) < 1e-12 else v for v in (math.degrees(p), math.degrees(y), math.degrees(r)))


# ---------------------------------------------------------------------------
# 2D 贪心矩形分解（移植自 rectangles.js + boxes.js）
# ---------------------------------------------------------------------------

def _stretches(start, end, is_open):
    runs = []
    for at in range(start, end):
        if not is_open(at):
            continue
        if runs and runs[-1][1] == at:
            runs[-1][1] = at + 1
        else:
            runs.append([at, at + 1])
    return runs


def greedy_rectangles(mask):
    """将 2D 掩码 (H, W) 分解为不重叠的最大水平贪心矩形 [(x, y, w, h), ...]。"""
    h, w = mask.shape
    if h == 0 or w == 0:
        return []
    rem = mask.astype(np.uint8, copy=True)
    rects = []
    for y in range(h):
        x = 0
        while x < w:
            if not rem[y, x]:
                x += 1
                continue
            rw = 1
            while x + rw < w and rem[y, x + rw]:
                rw += 1
            rh = 1
            while y + rh < h and np.all(rem[y + rh, x:x + rw]):
                rh += 1
            rem[y:y + rh, x:x + rw] = 0
            rects.append((x, y, rw, rh))
            x += rw
    return rects


def boxes_for(mask, origin_x=0.0, origin_y=0.0):
    """生成带外露面裁剪的 2D 盒体列表（对齐 boxes.js）。"""
    h, w = mask.shape
    if h == 0 or w == 0:
        return []

    def solid(cx, cy):
        return 0 <= cx < w and 0 <= cy < h and bool(mask[cy, cx])

    out = []
    for rx, ry, rw, rh in greedy_rectangles(mask):
        west = [(a + origin_y, b + origin_y) for a, b in _stretches(ry, ry + rh, lambda row: not solid(rx - 1, row))]
        east = [(a + origin_y, b + origin_y) for a, b in _stretches(ry, ry + rh, lambda row: not solid(rx + rw, row))]
        down = [(a + origin_x, b + origin_x) for a, b in _stretches(rx, rx + rw, lambda col: not solid(col, ry - 1))]
        up = [(a + origin_x, b + origin_x) for a, b in _stretches(rx, rx + rw, lambda col: not solid(col, ry + rh))]
        out.append({
            'from': (origin_x + rx, origin_y + ry),
            'to': (origin_x + rx + rw, origin_y + ry + rh),
            'faces': {'front': True, 'back': True, 'west': west, 'east': east, 'down': down, 'up': up},
            'internal_up': (ry + rh) != h,
            'internal_down': ry != 0,
        })
    return out


# ---------------------------------------------------------------------------
# 文字规范化、替换字形、字距排版与 Arc 弧形拉伸
# ---------------------------------------------------------------------------

def normalize_text(text, multicase=False):
    text = re.sub(r"(\s|^)'", r'\1' + font_sheet.OPENING_QUOTE, str(text))
    text = re.sub(r'(\s|^)"', r'\1' + font_sheet.OPENING_QUOTE * 2, text).replace('"', "''")
    return text if multicase else text.replace('A', font_sheet.CREEPER).lower()


def _apply_alternates(pfont, text, alternates_cfg, line_type):
    if not pfont.alternates:
        return text
    mapping = {}
    for alt in pfont.alternates:
        name = alt['name']
        if name in alternates_cfg:
            on = bool(alternates_cfg[name])
        else:
            on = line_type in alt.get('default', [])
        if on:
            mapping[alt['char']] = alt['key']
    if not mapping:
        return text
    return ''.join(mapping.get(ch, ch) for ch in text)


def resolve_word_chars(pfont, word, line_type):
    """将词文本解析为字形字符序列，支持苦力怕 A 等替换字形开关与标语原版大小写保留。"""
    raw = word.text if ' ' in pfont.glyphs else word.text.strip()
    if line_type == 'splash' and pfont.id == 'minecraft-seven' and font_sheet.has_mojangles():
        return raw
    multicase = bool(pfont.meta.get('multicase'))
    if word.alternates:
        base = normalize_text(raw if multicase else raw.lower(), multicase=True)
        return _apply_alternates(pfont, base, word.alternates, line_type)
    # 先保留显式大写 A -> 苦力怕 A，同时对小写文本套用该行类型的默认 alternates（如 top 行自动启用 Creeper A）
    norm = normalize_text(raw, multicase=multicase)
    return _apply_alternates(pfont, norm, {}, line_type)


def _spread(indices, extra, length):
    added = [0] * length
    if not indices or extra == 0:
        return added
    n = len(indices)
    for i, row_idx in enumerate(indices):
        added[row_idx] = math.floor((i + 1) * extra / n) - math.floor(i * extra / n)
    return added


def stretch_glyph(glyph, raise_px, drop_px, marked=True):
    """按上游 stretch.js 拉伸单个字形以形成像素级清晰弧形。"""
    if raise_px == 0 and drop_px == 0:
        return glyph
    marks = set(glyph.stretch or ()) if marked else None
    low = min([glyph.bottom] + (list(marks) if marks else []))
    high = max([glyph.top] + ([y + 1 for y in marks] if marks else []))
    shift = round((raise_px - drop_px) / 2) if (marks is not None and not marks) else 0
    span = list(range(low, high))

    def inside(y):
        return glyph.bottom <= y < glyph.top

    rows = [i for i, y in enumerate(span) if (y in marks if (marks is not None) else inside(y))]
    if not rows:
        rows = [i for i, y in enumerate(span) if inside(y)]
    added = _spread(rows, raise_px + drop_px, len(span))
    counts = [max(0, 1 + a) for a in added]
    seq = []
    for c, y in zip(counts, span):
        seq.extend([y] * c)
    in_indices = [i for i, y in enumerate(seq) if inside(y)]
    if not in_indices:
        return glyph
    first, last = in_indices[0], in_indices[-1]
    row_map = [y - glyph.bottom for y in seq[first:last + 1]]
    new_h = len(row_map)
    new_mask = np.zeros((new_h, glyph.width), dtype=np.uint8)
    new_depths = np.zeros((new_h, glyph.width), dtype=np.uint8) if glyph.depths is not None else None
    for dst_r, src_r in enumerate(row_map):
        new_mask[dst_r] = glyph.mask[src_r]
        if new_depths is not None:
            new_depths[dst_r] = glyph.depths[src_r]
    bottom = low - drop_px + first + shift
    return font_sheet.Glyph(
        char=glyph.char,
        advance=glyph.advance,
        origin_x=glyph.origin_x,
        bottom=bottom,
        top=bottom + new_h,
        width=glyph.width,
        height=new_h,
        mask=new_mask,
        depths=new_depths,
        stretch=None,
        row=glyph.row,
        column=glyph.column,
        source=glyph,
        arc={'top': raise_px + shift, 'bottom': drop_px - shift, 'map': row_map},
    )


def _arc_strengths(items, centre_pct=50.0):
    if not items:
        return []
    centre = max(0.0, min(1.0, float(centre_pct) / 100.0))
    min_x = min(it['x'] for it in items)
    max_x = max(it['x'] + it['glyph'].width for it in items)
    pivot = min_x * (1.0 - centre) + max_x * centre
    mids = [it['x'] + it['glyph'].width * 0.5 - pivot for it in items]
    reach = max((abs(m) for m in mids), default=0.0)
    return [(m / reach) ** 2 if reach > 1e-6 else 0.0 for m in mids]


def _bend_px(amount, strength, cap_height):
    if not amount:
        return 0
    w = (1.0 - strength) if amount < 0 else strength
    return round(abs(amount) * w * cap_height)


# ---------------------------------------------------------------------------
# UE 法线校验与四边形构建
# ---------------------------------------------------------------------------

def _orient_quad(points, uvs, desired_normal):
    """确保 UE 左手法线 -cross(p1-p0, p2-p0) 与期望外法线同向。"""
    p0, p1, p2 = points[0], points[1], points[2]
    u = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
    v = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
    nx = -(u[1] * v[2] - u[2] * v[1])
    ny = -(u[2] * v[0] - u[0] * v[2])
    nz = -(u[0] * v[1] - u[1] * v[0])
    dot = nx * desired_normal[0] + ny * desired_normal[1] + nz * desired_normal[2]
    if dot < 0.0:
        return [points[0], points[3], points[2], points[1]], [uvs[0], uvs[3], uvs[2], uvs[1]]
    return points, uvs


def _box_quads_for_glyph(boxes, z_back, z_front, glyph, cell, sheet_w, sheet_h,
                         layer_idx=0, layer_band_h=0, *, scale_x=1.0, scale_y=1.0, scale_z=1.0,
                         slot=0, invert=False, swatch_uv=None,
                         border_uv=None, internal_faces=True, side_faces=True, internal_uv=None):
    """将 2D boxes 挤出为 UE 四边形列表 [(points, uvs, slot), ...]。

    与上游 finish.js 对齐：当 side_faces=False 时左右侧壁（west/east）映射至描边暗色槽（slot=1），
    当 internal_faces=False 时字形内部凹槽的顶底面（internal_up / internal_down）同样映射至描边暗色槽，
    从而在字母间隙与凹槽处形成经典的黑/深棕立体阴影。
    """
    quads = []
    gx0 = cell['glyph_x']
    gy0 = glyph.bottom
    gw = max(1, glyph.width)
    gh = max(1, glyph.height)
    cx = cell['x']
    c_top = cell['top'] + layer_idx * layer_band_h
    c_up = cell['up'] + layer_idx * layer_band_h
    c_down = cell['down'] + layer_idx * layer_band_h
    up_h = max(1, cell['up_height'])
    down_h = max(1, cell['down_height'])
    sign = -1.0 if invert else 1.0
    shadow_uv = border_uv if (not invert and border_uv is not None) else None

    def pt(fx, fy, fz):
        return (float(fz * scale_z), float(-fx * scale_x), float(fy * scale_y))

    def uv_front(fx, fy):
        if swatch_uv is not None:
            return swatch_uv
        u = (cx + (fx - gx0)) / sheet_w
        v = (c_top + (glyph.top - fy)) / sheet_h
        return (u, v)

    def uv_up(fx, fz):
        if swatch_uv is not None:
            return swatch_uv
        u = (cx + (fx - gx0)) / sheet_w
        t = (fz - z_back) / max(1e-6, z_front - z_back)
        v = (c_up + t * up_h) / sheet_h
        return (u, v)

    def uv_down(fx, fz):
        if swatch_uv is not None:
            return swatch_uv
        u = (cx + (fx - gx0)) / sheet_w
        t = (z_front - fz) / max(1e-6, z_front - z_back)
        v = (c_down + t * down_h) / sheet_h
        return (u, v)

    def uv_side(fx, fy, fz, is_east):
        if swatch_uv is not None:
            return swatch_uv
        # 左右侧面采样专属暗化侧边槽（紧邻字形右侧或底部暗边），避免渐变/Update Text 侧面发白刺眼
        side_x = cell.get('side_x')
        if side_x is not None:
            t = (fz - z_back) / max(1e-6, z_front - z_back)
            u = (side_x + t * cell.get('side_width', 1)) / sheet_w
            v = (c_top + (glyph.top - fy)) / sheet_h
            return (u, v)
        col = max(0.25, min(gw - 0.25, (fx - gx0) - (0.5 if is_east else -0.5)))
        u = (cx + col) / sheet_w
        v = (c_top + (glyph.top - fy)) / sheet_h
        return (u, v)

    for box in boxes:
        x0, y0 = box['from']
        x1, y1 = box['to']
        faces = box['faces']

        # Front (+X in UE, fz = z_front)
        if faces.get('front'):
            pts = [pt(x1, y1, z_front), pt(x0, y1, z_front), pt(x0, y0, z_front), pt(x1, y0, z_front)]
            uvs = [uv_front(x1, y1), uv_front(x0, y1), uv_front(x0, y0), uv_front(x1, y0)]
            pts, uvs = _orient_quad(pts, uvs, (sign, 0.0, 0.0))
            quads.append((pts, uvs, slot))

        # Back (-X in UE, fz = z_back)
        if faces.get('back'):
            pts = [pt(x0, y1, z_back), pt(x1, y1, z_back), pt(x1, y0, z_back), pt(x0, y0, z_back)]
            uvs = [uv_front(x0, y1), uv_front(x1, y1), uv_front(x1, y0), uv_front(x0, y0)]
            pts, uvs = _orient_quad(pts, uvs, (-sign, 0.0, 0.0))
            quads.append((pts, uvs, slot))

        # Up (+Z in UE, fy = y1)
        is_int_up = bool(box.get('internal_up'))
        up_shadow = (shadow_uv is not None) and (not internal_faces) and is_int_up
        up_custom = (not up_shadow) and (internal_uv is not None) and internal_faces and is_int_up
        for sx0, sx1 in faces.get('up', ()):
            pts = [pt(sx0, y1, z_back), pt(sx1, y1, z_back), pt(sx1, y1, z_front), pt(sx0, y1, z_front)]
            if up_shadow:
                uvs = [shadow_uv] * 4
            elif up_custom:
                uvs = [internal_uv] * 4
            else:
                uvs = [uv_up(sx0, z_back), uv_up(sx1, z_back), uv_up(sx1, z_front), uv_up(sx0, z_front)]
            pts, uvs = _orient_quad(pts, uvs, (0.0, 0.0, sign))
            quads.append((pts, uvs, 1 if up_shadow else slot))

        # Down (-Z in UE, fy = y0)
        is_int_dn = bool(box.get('internal_down'))
        down_shadow = (shadow_uv is not None) and (not internal_faces) and is_int_dn
        down_custom = (not down_shadow) and (internal_uv is not None) and internal_faces and is_int_dn
        for sx0, sx1 in faces.get('down', ()):
            pts = [pt(sx0, y0, z_front), pt(sx1, y0, z_front), pt(sx1, y0, z_back), pt(sx0, y0, z_back)]
            if down_shadow:
                uvs = [shadow_uv] * 4
            elif down_custom:
                uvs = [internal_uv] * 4
            else:
                uvs = [uv_down(sx0, z_front), uv_down(sx1, z_front), uv_down(sx1, z_back), uv_down(sx0, z_back)]
            pts, uvs = _orient_quad(pts, uvs, (0.0, 0.0, -sign))
            quads.append((pts, uvs, 1 if down_shadow else slot))

        # West (fx = x0 -> UE +Y)
        side_shadow = (shadow_uv is not None) and (not side_faces)
        for sy0, sy1 in faces.get('west', ()):
            pts = [pt(x0, sy1, z_front), pt(x0, sy1, z_back), pt(x0, sy0, z_back), pt(x0, sy0, z_front)]
            uvs = [shadow_uv] * 4 if side_shadow else [
                uv_side(x0, sy1, z_front, False), uv_side(x0, sy1, z_back, False),
                uv_side(x0, sy0, z_back, False), uv_side(x0, sy0, z_front, False),
            ]
            pts, uvs = _orient_quad(pts, uvs, (0.0, sign, 0.0))
            quads.append((pts, uvs, 1 if side_shadow else slot))

        # East (fx = x1 -> UE -Y)
        for sy0, sy1 in faces.get('east', ()):
            pts = [pt(x1, sy1, z_back), pt(x1, sy1, z_front), pt(x1, sy0, z_front), pt(x1, sy0, z_back)]
            uvs = [shadow_uv] * 4 if side_shadow else [
                uv_side(x1, sy1, z_back, True), uv_side(x1, sy1, z_front, True),
                uv_side(x1, sy0, z_front, True), uv_side(x1, sy0, z_back, True),
            ]
            pts, uvs = _orient_quad(pts, uvs, (0.0, -sign, 0.0))
            quads.append((pts, uvs, 1 if side_shadow else slot))

    return quads


def _union_boxes_from_rects(rects):
    """将任意浮点矩形集合在坐标网格上求并集并重新生成无内缝盒体（对齐 build.js unionBoxes）。"""
    if not rects:
        return [], [], [], np.zeros((0, 0), dtype=np.uint8)
    xs = sorted({r[0] for r in rects} | {r[2] for r in rects})
    ys = sorted({r[1] for r in rects} | {r[3] for r in rects})
    if len(xs) < 2 or len(ys) < 2:
        return [], xs, ys, np.zeros((0, 0), dtype=np.uint8)
    xi = {v: i for i, v in enumerate(xs)}
    yi = {v: i for i, v in enumerate(ys)}
    w, h = len(xs) - 1, len(ys) - 1
    mask = np.zeros((h, w), dtype=np.uint8)
    for x0, y0, x1, y1 in rects:
        mask[yi[y0]:yi[y1], xi[x0]:xi[x1]] = 1
    raw_boxes = boxes_for(mask, 0, 0)
    mapped = []
    for b in raw_boxes:
        bx0, by0 = int(b['from'][0]), int(b['from'][1])
        bx1, by1 = int(b['to'][0]), int(b['to'][1])
        mapped.append({
            'from': (xs[bx0], ys[by0]),
            'to': (xs[bx1], ys[by1]),
            'faces': {
                'front': True, 'back': True,
                'west': [(ys[int(a)], ys[int(c)]) for a, c in b['faces']['west']],
                'east': [(ys[int(a)], ys[int(c)]) for a, c in b['faces']['east']],
                'down': [(xs[int(a)], xs[int(c)]) for a, c in b['faces']['down']],
                'up': [(xs[int(a)], xs[int(c)]) for a, c in b['faces']['up']],
            },
        })
    return mapped, xs, ys, mask


def _frame_rects(boxes):
    """复刻上游 build.js frameRects：为每个 X 区间合并纵跨范围并桥接字形内部横向空隙（如 U/V/M/N/C/E/S）。"""
    if not boxes:
        return []
    edges = sorted({b['from'][0] for b in boxes} | {b['to'][0] for b in boxes})
    if len(edges) < 2:
        return [(b['from'][0], b['from'][1], b['to'][0], b['to'][1]) for b in boxes]
    spans = []
    for i in range(len(edges) - 1):
        x0, x1 = edges[i], edges[i + 1]
        covering = [b for b in boxes if b['from'][0] <= x0 and b['to'][0] >= x1]
        if covering:
            spans.append({
                'x0': x0, 'x1': x1, 'gap': False,
                'y0': min(b['from'][1] for b in covering),
                'y1': max(b['to'][1] for b in covering),
            })
        else:
            spans.append({'x0': x0, 'x1': x1, 'gap': True, 'y0': 0.0, 'y1': 0.0})
    for i, sp in enumerate(spans):
        if not sp['gap']:
            continue
        left = next((spans[j] for j in range(i - 1, -1, -1) if not spans[j]['gap']), None)
        right = next((spans[j] for j in range(i + 1, len(spans)) if not spans[j]['gap']), None)
        if left is not None and right is not None:
            sp['y0'] = max(left['y0'], right['y0'])
            sp['y1'] = min(left['y1'], right['y1'])
    return [(s['x0'], s['y0'], s['x1'], s['y1']) for s in spans if s['y1'] > s['y0']]


def _outline_and_holes_quads(base_boxes, z_back, z_front, border, clip_holes,
                             swatch_uv, scale_x=1.0, scale_y=1.0, scale_z=1.0, slot=1,
                             use_frame=False):
    """生成反向描边外壳（inverted hull）和封闭孔洞填充片（gridHoles）。"""
    if border <= 0 or not base_boxes:
        return []
    src_rects = (
        _frame_rects(base_boxes)
        if use_frame
        else [(b['from'][0], b['from'][1], b['to'][0], b['to'][1]) for b in base_boxes]
    )
    grown = [(r[0] - border, r[1] - border, r[2] + border, r[3] + border) for r in src_rects]
    union_boxes, xs, ys, grid_mask = _union_boxes_from_rects(grown)
    if not union_boxes:
        return []
    zb = z_back - border
    zf = z_front + border
    dummy_glyph = font_sheet.Glyph(
        char='', advance=0, origin_x=0, bottom=0, top=1, width=1, height=1,
        mask=np.ones((1, 1), dtype=np.uint8), depths=None, stretch=None, row=0, column=0,
    )
    dummy_cell = {'glyph_x': 0, 'x': 0, 'top': 0, 'up': 0, 'down': 0, 'up_height': 1, 'down_height': 1}
    quads = _box_quads_for_glyph(
        union_boxes, zb, zf, dummy_glyph, dummy_cell, 1, 1,
        scale_x=scale_x, scale_y=scale_y, scale_z=scale_z,
        slot=slot, invert=True, swatch_uv=swatch_uv,
    )

    if clip_holes and grid_mask.size > 0:
        h, w = grid_mask.shape
        outside = np.zeros((h, w), dtype=np.uint8)
        stack = []
        for x in range(w):
            if not grid_mask[0, x]:
                outside[0, x] = 1
                stack.append((0, x))
            if not grid_mask[h - 1, x] and not outside[h - 1, x]:
                outside[h - 1, x] = 1
                stack.append((h - 1, x))
        for y in range(h):
            if not grid_mask[y, 0] and not outside[y, 0]:
                outside[y, 0] = 1
                stack.append((y, 0))
            if not grid_mask[y, w - 1] and not outside[y, w - 1]:
                outside[y, w - 1] = 1
                stack.append((y, w - 1))
        while stack:
            cy, cx = stack.pop()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and not grid_mask[ny, nx] and not outside[ny, nx]:
                    outside[ny, nx] = 1
                    stack.append((ny, nx))
        hole_mask = (grid_mask == 0) & (outside == 0)
        if np.any(hole_mask):
            hole_rects = greedy_rectangles(hole_mask.astype(np.uint8))
            z_hole = zb + 0.02
            for rx, ry, rw, rh in hole_rects:
                x0, x1 = xs[rx], xs[rx + rw]
                y0, y1 = ys[ry], ys[ry + rh]
                pts = [
                    (z_hole * scale_z, -x1 * scale_x, y1 * scale_y),
                    (z_hole * scale_z, -x0 * scale_x, y1 * scale_y),
                    (z_hole * scale_z, -x0 * scale_x, y0 * scale_y),
                    (z_hole * scale_z, -x1 * scale_x, y0 * scale_y),
                ]
                uvs = [swatch_uv] * 4
                pts, uvs = _orient_quad(pts, uvs, (1.0, 0.0, 0.0))
                quads.append((pts, uvs, slot))
    return quads


# ---------------------------------------------------------------------------
# 单行 / 整篇文档完整排版与几何构建
# ---------------------------------------------------------------------------

@dataclass
class BuiltWord:
    word_id: str
    word: object                # TitleWord
    font_id: str
    parsed_font: object         # ParsedFont | None (model shape)
    sheet: dict                 # word_sheet metadata for texture.py
    glyphs: list[dict]          # [{char, pivot, quads, word_id, line_id, is_letter, bounds_2d}]
    shape_info: dict | None = None


@dataclass
class BuiltLine:
    line_id: str
    line: object                # TitleLine
    words: list[BuiltWord]
    bounds_2d: tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y) in cm
    depth_cm: float
    match_scale: float
    type_scale: float
    line_pivot_cm: tuple[float, float, float]     # 行空物体在 Root 下的相对位置 (ux, uy, uz)
    line_rotation_deg: tuple[float, float, float] # (pitch, yaw, roll)
    line_scale: tuple[float, float, float]
    type_scale_xyz: tuple[float, float, float] = (1.0, 1.0, 1.0)
    center_3d_t_cm: tuple[float, float, float] = (0.0, 0.0, 0.0)  # 行在 Three.js 空间中的真实世界中心 (cm)


def _build_word_sheet(placed_items, depth, num_layers=1):
    """为单个词分配紧凑的图集布局（每字形含 up / front / down 三个区域，顶部留 1px 描边色块）。"""
    glyphs_map = {}
    x = 0
    band_h = 0
    for idx, item in enumerate(placed_items):
        g = item['glyph']
        key = f'{g.char}\0{idx}'
        top = depth + WORD_SHEET_GAP
        down = top + g.height + WORD_SHEET_GAP
        side_w = max(2, min(8, depth))
        side_x = x + g.width + WORD_SHEET_GAP
        glyphs_map[key] = {
            'key': key,
            'char': g.char,
            'glyph': g,
            'source': g.source or g,
            'glyph_x': item['x'],
            'line_x': item['line_x'],
            'lift': float(item.get('lift', 0.0)),
            'x': x,
            'side_x': side_x,
            'side_width': side_w,
            'top': top,
            'up': 0,
            'up_height': depth,
            'down': down,
            'down_height': depth,
            'width': g.width,
            'height': g.height,
        }
        x = side_x + side_w + WORD_SHEET_GAP
        band_h = max(band_h, down + depth + WORD_SHEET_GAP)
    band_h = max(4, band_h)
    total_h = band_h * max(1, num_layers) + 4
    total_w = max(14, x)
    entries = list(glyphs_map.values())
    word_start = min((e['glyph_x'] for e in entries), default=0.0)
    word_end = max((e['glyph_x'] + e['width'] for e in entries), default=0.0)
    for e in entries:
        e['word_x'] = e['glyph_x'] - word_start
    swatch = (1, total_h - 3)
    shadow_swatch = (5, total_h - 3)
    internal_swatch = (9, total_h - 3)
    return {
        'width': total_w,
        'height': total_h,
        'band_height': band_h,
        'num_layers': max(1, num_layers),
        'depth': depth,
        'glyphs': glyphs_map,
        'entries': entries,
        'word_start': word_start,
        'word_width': max(1.0, word_end - word_start),
        'swatch': swatch,
        'swatch_uv': ((swatch[0] + 0.5) / total_w, (swatch[1] + 0.5) / total_h),
        'shadow_swatch': shadow_swatch,
        'shadow_swatch_uv': ((shadow_swatch[0] + 0.5) / total_w, (shadow_swatch[1] + 0.5) / total_h),
        'internal_swatch': internal_swatch,
        'internal_swatch_uv': ((internal_swatch[0] + 0.5) / total_w, (internal_swatch[1] + 0.5) / total_h),
    }


def _place_text_line_raw(line, cache=None):
    """按词拼排单行字形并应用字距与 Arc 拉伸（返回未居中的 placed 列表和字体信息）。"""
    base_font = font_sheet.load_font(line.font, cache)
    spacing = float(line.spacing) if line.spacing is not None else float(catalog.default_spacing(line.line_type, base_font.meta))
    space_w = float(line.space_width) if line.space_width is not None else float(base_font.space_width)

    raw_chars = []
    word_fonts = {}
    for w_idx, w in enumerate(line.words):
        fid = w.font or line.font
        pf = base_font if fid == line.font else font_sheet.load_font(fid, cache)
        word_fonts[w_idx] = (fid, pf)
        txt = resolve_word_chars(pf, w, line.line_type)
        if not txt:
            continue
        if raw_chars and w.space_before:
            raw_chars.append((' ', w_idx, pf, space_w))
        for ch in txt:
            raw_chars.append((ch, w_idx, pf, space_w))

    if raw_chars and (line.terminators or base_font.meta.get('forcedTerminators')) and base_font.has_terminators:
        first_w, last_w = raw_chars[0][1], raw_chars[-1][1]
        t_gap = base_font.terminator_space_width
        prefix = [(font_sheet.TERMINATOR_OPEN, first_w, base_font, space_w)]
        suffix = [(font_sheet.TERMINATOR_CLOSE, last_w, base_font, space_w)]
        if t_gap > 0:
            prefix.append((' ', first_w, base_font, float(t_gap)))
            suffix.insert(0, (' ', last_w, base_font, float(t_gap)))
        raw_chars = prefix + raw_chars + suffix

    placed = []
    pen = 0.0
    last_ch = None
    last_pf = None
    for ch, w_idx, pf, sp_w in raw_chars:
        use_mojangles = (line.line_type == 'splash' and pf.id == 'minecraft-seven' and font_sheet.has_mojangles())
        if ch == ' ' and (use_mojangles or ' ' not in pf.glyphs):
            eff_sp = (4.0 * font_sheet.glyph_pixel_size(pf)) if (use_mojangles and line.space_width is None) else sp_w
            pen += eff_sp
            last_ch = None
            continue
        g = font_sheet.mojangles_glyph(ch, pf.cap_height) if use_mojangles else None
        if g is None:
            g = pf.glyphs.get(ch)
        if g is None and ch.isascii():
            # 对不支持的 ASCII 尝试大小写回退
            g = pf.glyphs.get(ch.lower()) or pf.glyphs.get(ch.upper())
        if g is None:
            # 缺失的中文 / Unicode 字符自动回退至内置 Unifont 16px 点阵
            g = font_sheet.fallback_glyph(ch, pf.cap_height, space_width=pf.space_width)
            if g is None:
                continue
        if last_ch is not None and line.kerning and last_pf is pf and not use_mojangles:
            pen -= pf.kerning.get(last_ch + ch, 0)
        x = pen + g.origin_x
        if g.width > 0 and g.height > 0:
            placed.append({'glyph': g, 'x': x, 'line_x': x, 'word_idx': w_idx, 'font': pf, 'lift': 0.0})
        pen += g.advance + spacing
        last_ch = ch
        last_pf = pf

    # 应用 Arc 弧形拉伸或位移，并记录上游 shapedLine.js 的上下弧形超出量 (arc_top, arc_bottom)
    arc_top_reach = 0.0
    arc_bottom_reach = 0.0
    if placed and (line.arc_top or line.arc_bottom or (line.arc_mode == 'move' and line.arc_move)):
        strengths = _arc_strengths(placed, line.arc_centre)
        for item, s in zip(placed, strengths):
            cap = item['font'].cap_height
            if line.arc_mode == 'move':
                lift = round(line.arc_move * s * cap)
                item['lift'] = lift
                arc_top_reach = max(arc_top_reach, max(0.0, float(lift)))
                arc_bottom_reach = max(arc_bottom_reach, max(0.0, float(-lift)))
            else:
                r_px = _bend_px(line.arc_top, s, cap)
                d_px = _bend_px(line.arc_bottom, s, cap)
                arc_top_reach = max(arc_top_reach, float(r_px))
                arc_bottom_reach = max(arc_bottom_reach, float(d_px))
                if r_px or d_px:
                    item['glyph'] = stretch_glyph(item['glyph'], r_px, d_px, marked=line.arc_marked)

    return base_font, word_fonts, placed, (arc_top_reach, arc_bottom_reach)


def _measure_line_unscaled_width(line, cache=None):
    """估算单行在字体单位下的宽度（含描边），供 matchWidth 求解。"""
    if line.kind == 'shape':
        info = catalog.shapes(cache).get(line.shape)
        if not info:
            return 40.0
        if info['kind'] == 'png':
            sf = font_sheet.load_shape_font(line.shape, cache)
            g = next(iter(sf.glyphs.values()))
            b = float(line.border) if line.border is not None else 2.0
            return (g.width + 2 * b) * TYPE_SCALES.get(line.line_type, 1.0)
        h = float(info.get('height') or 40.0)
        return h * TYPE_SCALES.get(line.line_type, 1.0)

    base_font, _, placed, _ = _place_text_line_raw(line, cache)
    if not placed:
        return 40.0
    b = float(line.border) if line.border is not None else float(catalog.default_border(line.line_type, base_font.meta))
    min_x = min(it['x'] for it in placed) - b
    max_x = max(it['x'] + it['glyph'].width for it in placed) + b
    return max(1.0, (max_x - min_x) * TYPE_SCALES.get(line.line_type, 1.0))


def _rotate_model_pt(pt, rot):
    if not rot or not rot.get('angle'):
        return pt
    ox, oy, oz = rot.get('origin', (0.0, 0.0, 0.0))
    x, y, z = pt[0] - ox, pt[1] - oy, pt[2] - oz
    rad = math.radians(float(rot['angle']))
    c, s = math.cos(rad), math.sin(rad)
    axis = rot.get('axis', 'y')
    if axis == 'x':
        y, z = y * c - z * s, y * s + z * c
    elif axis == 'y':
        x, z = x * c + z * s, -x * s + z * c
    else:
        x, y = x * c - y * s, x * s + y * c
    return (x + ox, y + oy, z + oz)


def _model_corners(side, f, t):
    x1, y1, z1 = f
    x2, y2, z2 = t
    if side == 'north':
        return [(x2, y2, z1), (x1, y2, z1), (x1, y1, z1), (x2, y1, z1)]
    if side == 'south':
        return [(x1, y2, z2), (x2, y2, z2), (x2, y1, z2), (x1, y1, z2)]
    if side == 'east':
        return [(x2, y2, z2), (x2, y2, z1), (x2, y1, z1), (x2, y1, z2)]
    if side == 'west':
        return [(x1, y2, z1), (x1, y2, z2), (x1, y1, z2), (x1, y1, z1)]
    if side == 'up':
        return [(x1, y2, z1), (x2, y2, z1), (x2, y2, z2), (x1, y2, z2)]
    return [(x1, y1, z2), (x2, y1, z2), (x2, y1, z1), (x1, y1, z1)]


def _build_model_shape_line(line, shape_info, unit_cm, type_scale_xyz, match_scale, cache=None):
    """构建 model 类型 3D 形状（cube / heart / dungeons-skull）。"""
    tsx, tsy, tsz = type_scale_xyz if isinstance(type_scale_xyz, (tuple, list)) else (type_scale_xyz,) * 3
    model = json.loads(shape_info['model_path'].read_text(encoding='utf-8'))
    tex_w, tex_h = model.get('texture_size') or [128, 128]
    raw_quads = []
    all_pts = []
    for elem in model.get('elements') or ():
        f = [float(v) for v in elem['from']]
        t = [float(v) for v in elem['to']]
        rot = elem.get('rotation')
        for side, face in (elem.get('faces') or {}).items():
            if not face:
                continue
            pts = [_rotate_model_pt(p, rot) for p in _model_corners(side, f, t)]
            # 对齐上游 modelShape.js: (-x, y, -z)
            pts = [(-p[0], p[1], -p[2]) for p in pts]
            u1, v1, u2, v2 = [float(v) / 16.0 for v in face['uv']]
            uvs = [(u1, v1), (u2, v1), (u2, v2), (u1, v2)]
            frot = int(face.get('rotation') or 0) // 90
            if frot:
                uvs = [uvs[(i + 4 - frot) % 4] for i in range(4)]
            raw_quads.append((pts, uvs))
            all_pts.extend(pts)

    if not all_pts:
        return [], (0.0, 0.0, 0.0, 0.0), 10.0, {}

    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    zs = [p[2] for p in all_pts]
    cx, min_y, cz = (min(xs) + max(xs)) * 0.5, min(ys), (min(zs) + max(zs)) * 0.5
    raw_h = max(1e-3, max(ys) - min_y)
    target_h = float(shape_info.get('height') or 40.0)
    fit = target_h / raw_h

    sx = unit_cm * tsx * match_scale * fit
    sy = unit_cm * tsy * (match_scale if line.match_scale_y else 1.0) * fit
    sz = unit_cm * tsz * line.thickness * fit

    ue_quads = []
    for pts, uvs in raw_quads:
        # 居中，基线落 0，转 UE (ux=fz, uy=-fx, uz=fy)
        centered = [((p[0] - cx), (p[1] - min_y), (p[2] - cz)) for p in pts]
        e1 = (centered[1][0] - centered[0][0], centered[1][1] - centered[0][1], centered[1][2] - centered[0][2])
        e2 = (centered[3][0] - centered[0][0], centered[3][1] - centered[0][1], centered[3][2] - centered[0][2])
        # corners 顺序为 (TL, TR, BR, BL)，右手外法线为 cross(e2, e1) -> UE 法线 (nz, -nx, ny)
        fnx = e2[1] * e1[2] - e2[2] * e1[1]
        fny = e2[2] * e1[0] - e2[0] * e1[2]
        fnz = e2[0] * e1[1] - e2[1] * e1[0]
        ue_norm = (fnz, -fnx, fny)
        ue_pts = [(p[2] * sz, -p[0] * sx, p[1] * sy) for p in centered]
        ue_pts, uvs = _orient_quad(ue_pts, uvs, ue_norm)
        ue_quads.append((ue_pts, uvs, 0))

    # 模型形状外描边：检测正面贴图是否有镂空透明，镂空模型（如 heart / dungeons-skull）按不透明像素轮廓生成精准描边
    border = float(line.border) if line.border is not None else 2.0
    if border > 0:
        b_u = border / max(fit, 1e-3)
        swatch_uv = (0.5 / max(1, tex_w), (tex_h + 1.5) / (tex_h + 4))
        v_scale = tex_h / (tex_h + 4.0)
        ue_quads = [(pts, [(u, v * v_scale) for u, v in uvs], slot) for pts, uvs, slot in ue_quads]

        # 检查首个 north 面的贴图透明度
        silhouette_boxes = None
        first_elem = (model.get('elements') or [None])[0]
        if first_elem and 'north' in (first_elem.get('faces') or {}):
            word0 = line.words[0] if line.words else None
            stexs = catalog.shape_textures(shape_info['id'], cache)
            tinfo = stexs.get(word0.texture if word0 else 'flat') or stexs.get('flat') or next(iter(stexs.values()), None)
            if tinfo and tinfo['path'].is_file():
                rgba = font_sheet.read_rgba(tinfo['path'])
                ih, iw = rgba.shape[:2]
                nuv = first_elem['faces']['north']['uv']
                px0 = max(0, min(iw, round(min(nuv[0], nuv[2]) * iw / 16.0)))
                px1 = max(0, min(iw, round(max(nuv[0], nuv[2]) * iw / 16.0)))
                py0 = max(0, min(ih, round(min(nuv[1], nuv[3]) * ih / 16.0)))
                py1 = max(0, min(ih, round(max(nuv[1], nuv[3]) * ih / 16.0)))
                if px1 > px0 and py1 > py0:
                    sub_a = rgba[py0:py1, px0:px1, 3]
                    if (sub_a < 128).any() and (sub_a >= 128).any():
                        # 镂空模型：按像素不透明掩码映射到模型局部空间 (x, y) 生成轮廓盒体
                        mask_yup = (sub_a >= 128)[::-1, :].astype(np.uint8)
                        ef, et = [float(v) for v in first_elem['from']], [float(v) for v in first_elem['to']]
                        # 经 (-x, y, -z) 翻转后的 X/Y 范围
                        ex0, ex1 = -et[0] - cx, -ef[0] - cx
                        ey0, ey1 = ef[1] - min_y, et[1] - min_y
                        mh, mw = mask_yup.shape
                        # 若纹理 U 从左到右对应 north 从 +x2 到 +x1（翻转后从 ex0 到 ex1）
                        if nuv[0] > nuv[2]:
                            mask_yup = mask_yup[:, ::-1]
                        rects = greedy_rectangles(mask_yup)
                        silhouette_boxes = []
                        for rx, ry, rw, rh in rects:
                            silhouette_boxes.append({
                                'from': (ex0 + rx / mw * (ex1 - ex0), ey0 + ry / mh * (ey1 - ey0)),
                                'to': (ex0 + (rx + rw) / mw * (ex1 - ex0), ey0 + (ry + rh) / mh * (ey1 - ey0)),
                            })

        if silhouette_boxes:
            ez0, ez1 = min(zs) - cz, max(zs) - cz
            ue_quads.extend(_outline_and_holes_quads(
                silhouette_boxes, ez0, ez1, b_u, True, swatch_uv,
                scale_x=sx, scale_y=sy, scale_z=sz, slot=1,
            ))
        else:
            bx0, bx1 = (min(xs) - cx) - b_u, (max(xs) - cx) + b_u
            by0, by1 = -b_u, (max(ys) - min_y) + b_u
            bz0, bz1 = (min(zs) - cz) - b_u, (max(zs) - cz) + b_u
            for side, norm in (
                ('south', (-1, 0, 0)), ('north', (1, 0, 0)),
                ('up', (0, 0, -1)), ('down', (0, 0, 1)),
                ('east', (0, 1, 0)), ('west', (0, -1, 0)),
            ):
                cpts = _model_corners(side, (bx0, by0, bz0), (bx1, by1, bz1))
                qpts = [(p[2] * sz, -p[0] * sx, p[1] * sy) for p in cpts]
                qpts, quvs = _orient_quad(qpts, [swatch_uv] * 4, norm)
                ue_quads.append((qpts, quvs, 1))

    all_ue = np.array([p for q, _, _ in ue_quads for p in q], dtype=np.float32)
    min_x_cm = float(-all_ue[:, 1].max())
    max_x_cm = float(-all_ue[:, 1].min())
    min_y_cm = float(all_ue[:, 2].min())
    max_y_cm = float(all_ue[:, 2].max())
    min_z_cm = float(all_ue[:, 0].min())
    max_z_cm = float(all_ue[:, 0].max())
    depth_cm = max_z_cm - min_z_cm

    word = line.words[0] if line.words else None
    sheet = {
        'kind': 'model_shape',
        'shape_id': shape_info['id'],
        'tex_width': tex_w,
        'tex_height': tex_h,
        'with_swatch': border > 0,
    }
    bw = BuiltWord(
        word_id=word.id if word else 'shape',
        word=word,
        font_id='',
        parsed_font=None,
        sheet=sheet,
        glyphs=[{
            'char': shape_info['id'],
            'pivot': (0.0, 0.0, 0.0),
            'quads': ue_quads,
            'word_id': word.id if word else 'shape',
            'line_id': line.id,
            'is_letter': True,
        }],
        shape_info=shape_info,
    )
    metrics = {
        'height': float(target_h), 'cap_height': float(target_h),
        'depth': float(max(zs) - min(zs)) * fit * line.thickness,
        'ref_depth': float(max(zs) - min(zs)) * fit,
        'border': float(border),
        'arc_reach': (0.0, 0.0),
        'bounds_3d_t': (
            np.array([min_x_cm, min_y_cm, min_z_cm], dtype=np.float64),
            np.array([max_x_cm, max_y_cm, max_z_cm], dtype=np.float64),
        ),
    }
    return [bw], (min_x_cm, min_y_cm, max_x_cm, max_y_cm), depth_cm, metrics


def _apply_word_matrix_to_quads(raw_glyph_quads, line, word, sx, sy, sz):
    """按上游 src/render/placement.js wordMatrix 以 N×3 批量矩阵对单词所有四边形施加锚点缩放、行缩放补偿旋转与平移。"""
    has_scale = any(abs(v - 1.0) > 1e-6 for v in (word.scale_x, word.scale_y, word.scale_z))
    has_rot = any(abs(v) > 1e-6 for v in (word.rotation_x, word.rotation_y, word.rotation_z))
    has_trans = any(abs(v) > 1e-6 for v in (word.offset_x, word.offset_y, word.offset_z))
    if not (has_scale or has_rot or has_trans):
        return raw_glyph_quads

    body_pts = [p for _, qs in raw_glyph_quads for q, _, slot in qs if slot == 0 for p in q]
    if not body_pts:
        body_pts = [p for _, qs in raw_glyph_quads for q, _, _ in qs for p in q]
    if not body_pts:
        return raw_glyph_quads

    body_u = np.asarray(body_pts, dtype=np.float64)
    body_t = np.column_stack((-body_u[:, 1], body_u[:, 2], body_u[:, 0]))
    w_min = body_t.min(axis=0)
    w_max = body_t.max(axis=0)
    w_centre = 0.5 * (w_min + w_max)
    w_anchor = _anchor_point(line.line_type, w_min, w_max, w_centre)

    sw = np.array([float(word.scale_x), float(word.scale_y), float(word.scale_z)], dtype=np.float64)
    w_centre_s = w_anchor + sw * (w_centre - w_anchor)
    if has_rot:
        r_w = np.array(document.three_euler_xyz(-word.rotation_x, -word.rotation_y, word.rotation_z), dtype=np.float64)
        ls = np.array([
            max(1e-4, abs(float(line.scale_x))),
            max(1e-4, abs(float(line.scale_y))),
            max(1e-4, abs(float(line.scale_z))),
        ], dtype=np.float64)
        r_comp = (1.0 / ls)[:, None] * r_w * ls[None, :]
    else:
        r_comp = None
    w_trans = np.array([float(word.offset_x) * sx, float(word.offset_y) * sy, float(word.offset_z) * sz], dtype=np.float64)

    flat_pts = [p for _, qs in raw_glyph_quads for q, _, _ in qs for p in q]
    arr_u = np.asarray(flat_pts, dtype=np.float64)
    arr_t = np.column_stack((-arr_u[:, 1], arr_u[:, 2], arr_u[:, 0]))
    q_t = w_anchor + sw * (arr_t - w_anchor)
    diff_t = q_t - w_centre_s
    r_t = w_trans + w_centre_s + (diff_t @ r_comp.T if r_comp is not None else diff_t)
    out_u = np.column_stack((r_t[:, 2], -r_t[:, 0], r_t[:, 1]))
    out_tuples = [tuple(row) for row in out_u.tolist()]

    out = []
    pos = 0
    for g, qs in raw_glyph_quads:
        nqs = []
        for q, uvs, slot in qs:
            n = len(q)
            nqs.append((out_tuples[pos:pos + n], uvs, slot))
            pos += n
        out.append((g, nqs))
    return out


def _build_text_or_png_shape_line(line, unit_cm, type_scale_xyz, match_scale, cache=None):
    """构建文字行或 PNG 形状行（如 minecraft-ten-blank），返回 BuiltWord 列表、2D 边界、厚度与排版度量。"""
    tsx, tsy, tsz = type_scale_xyz if isinstance(type_scale_xyz, (tuple, list)) else (type_scale_xyz,) * 3
    arc_reach = (0.0, 0.0)
    if line.kind == 'shape':
        shape_info = catalog.shapes(cache).get(line.shape)
        if not shape_info:
            return [], (0.0, 0.0, 0.0, 0.0), 10.0, {}
        if shape_info['kind'] == 'model':
            return _build_model_shape_line(line, shape_info, unit_cm, (tsx, tsy, tsz), match_scale, cache)
        sf = font_sheet.load_shape_font(line.shape, cache)
        g = next(iter(sf.glyphs.values()))
        base_font = sf
        word_fonts = {0: (line.shape, sf)}
        placed = [{'glyph': g, 'x': 0.0, 'line_x': 0.0, 'word_idx': 0, 'font': sf, 'lift': 0.0}]
    else:
        shape_info = None
        base_font, word_fonts, placed, arc_reach = _place_text_line_raw(line, cache)
        if not placed:
            return [], (0.0, 0.0, 0.0, 0.0), 10.0, {}

    # 水平居中
    min_x = min(it['x'] for it in placed)
    max_x = max(it['x'] + it['glyph'].width for it in placed)
    center_x = (min_x + max_x) * 0.5
    for it in placed:
        it['x'] -= center_x

    ref_depth = float(catalog.type_depth(line.line_type, base_font.meta))
    depth = float(line.depth) if line.depth is not None else ref_depth
    depth = max(0.0, depth * line.thickness)
    border = float(line.border) if line.border is not None else float(catalog.default_border(line.line_type, base_font.meta))
    clip_holes = line.clip_holes if line.clip_holes is not None else bool(catalog.TYPE_DEFAULTS[line.line_type]['clip_holes'])

    sx = unit_cm * tsx * match_scale
    sy = unit_cm * tsy * (match_scale if line.match_scale_y else 1.0)
    sz = unit_cm * tsz

    # 按 word_idx 分组构建每个词的独立图集与字形网格
    by_word = {}
    for it in placed:
        by_word.setdefault(it['word_idx'], []).append(it)

    built_words = []
    min_ux_r, max_ux_r = float('inf'), float('-inf')
    min_uz, max_uz = float('inf'), float('-inf')
    pre_min_t = np.array([float('inf'), float('inf'), float('inf')], dtype=np.float64)
    pre_max_t = np.array([float('-inf'), float('-inf'), float('-inf')], dtype=np.float64)
    depth_cm = (depth + 2.0 * border) * sz

    for w_idx, items in sorted(by_word.items()):
        word = line.words[w_idx]
        fid, pf = word_fonts[w_idx]
        n_layers = len(pf.layers) if pf.layers else 1
        eff_depth = max(1, round(depth)) if depth > 0 else 0
        sheet = _build_word_sheet(items, max(1, eff_depth), num_layers=n_layers)
        sheet['kind'] = 'png_shape' if shape_info else 'text'
        sheet['shape_id'] = shape_info['id'] if shape_info else None
        sheet['cap_height'] = pf.cap_height
        sheet['font_depth'] = pf.depth
        sheet['layers'] = pf.layers
        sheet['independent_layers'] = pf.independent_layers
        sheet['shadow_color'] = line.shadow_color

        px_step = font_sheet.glyph_pixel_size(pf)

        raw_glyph_quads = []
        for idx, it in enumerate(items):
            g = it['glyph']
            key = f'{g.char}\0{idx}'
            cell = sheet['glyphs'][key]
            base_boxes = boxes_for(g.mask, it['x'], g.bottom + it['lift'])
            quads = []

            # 1) 主体网格（depth==0 生成纯平面单面片；depth>0 生成单层/多层立体挤出）
            b_uv = sheet['swatch_uv'] if border > 0 else None
            int_uv = sheet['internal_swatch_uv'] if word.custom_internal else None
            if depth <= 1e-4:
                flat_boxes = [
                    {**b, 'faces': {'front': True, 'back': False, 'west': [], 'east': [], 'up': [], 'down': []}}
                    for b in base_boxes
                ]
                quads.extend(_box_quads_for_glyph(
                    flat_boxes, 0.0, 0.0, g, cell,
                    sheet['width'], sheet['height'], 0, sheet['band_height'],
                    scale_x=sx, scale_y=sy, scale_z=sz, slot=0,
                ))
            elif pf.layers and g.depths is not None:
                step = min(depth, float(pf.depth))
                planes = [depth * 0.5 - (1.0 - v) * step for v in pf.layers]
                present = sorted(set(int(v) for v in g.depths[g.mask != 0]))
                if pf.independent_layers:
                    for li in present:
                        lmask = font_sheet.layer_mask(g, li, True)
                        lboxes = boxes_for(lmask, it['x'], g.bottom + it['lift'])
                        quads.extend(_box_quads_for_glyph(
                            lboxes, -depth * 0.5, planes[li], g, cell,
                            sheet['width'], sheet['height'], li, sheet['band_height'],
                            scale_x=sx, scale_y=sy, scale_z=sz, slot=0,
                            border_uv=b_uv, internal_faces=word.internal_faces, side_faces=word.side_faces,
                            internal_uv=int_uv,
                        ))
                else:
                    for pos_i, li in enumerate(present):
                        nxt = present[pos_i + 1] if pos_i + 1 < len(present) else None
                        near = planes[li]
                        far = -depth * 0.5 if nxt is None else planes[nxt]
                        keep = ((g.mask != 0) & (g.depths <= li)).astype(np.uint8)
                        exposed = ((g.mask != 0) & (g.depths == li)).astype(np.uint8)
                        side_boxes = boxes_for(keep, it['x'], g.bottom + it['lift'])
                        for b in side_boxes:
                            b['faces']['front'] = False
                            b['faces']['back'] = (nxt is None)
                        front_boxes = boxes_for(exposed, it['x'], g.bottom + it['lift'])
                        for b in front_boxes:
                            b['faces'] = {'front': True, 'back': False, 'west': [], 'east': [], 'up': [], 'down': []}
                        quads.extend(_box_quads_for_glyph(
                            side_boxes + front_boxes, far, near, g, cell,
                            sheet['width'], sheet['height'], li, sheet['band_height'],
                            scale_x=sx, scale_y=sy, scale_z=sz, slot=0,
                            border_uv=b_uv, internal_faces=word.internal_faces, side_faces=word.side_faces,
                            internal_uv=int_uv,
                        ))
            else:
                z_front = depth * 0.5
                z_back = -depth * 0.5
                quads.extend(_box_quads_for_glyph(
                    base_boxes, z_back, z_front, g, cell,
                    sheet['width'], sheet['height'], 0, sheet['band_height'],
                    scale_x=sx, scale_y=sy, scale_z=sz, slot=0,
                    border_uv=b_uv, internal_faces=word.internal_faces, side_faces=word.side_faces,
                    internal_uv=int_uv,
                ))

            # 2) 反向描边外壳 + 封闭孔洞填充（slot=1，始终无光照不投影）
            if border > 0:
                use_frame = bool(clip_holes or (pf and pf.meta.get('autoBorder')))
                quads.extend(_outline_and_holes_quads(
                    base_boxes, -depth * 0.5, depth * 0.5, border, clip_holes,
                    sheet['swatch_uv'], scale_x=sx, scale_y=sy, scale_z=sz, slot=1,
                    use_frame=use_frame,
                ))

            # 3) 像素投影层（同网格内位于主字后方微距，零 Z-fighting、无需拆成两个 Actor）
            if line.drop_shadow:
                sh_dx = float(line.shadow_offset_x) * px_step
                sh_dy = float(line.shadow_offset_y) * px_step
                z_sh = -(depth * 0.5) - max(0.25, float(line.shadow_depth_gap))
                sh_uv = sheet['shadow_swatch_uv']
                for b in base_boxes:
                    x0, y0 = b['from'][0] + sh_dx, b['from'][1] + sh_dy
                    x1, y1 = b['to'][0] + sh_dx, b['to'][1] + sh_dy
                    pts = [
                        (float(z_sh * sz), float(-x1 * sx), float(y1 * sy)),
                        (float(z_sh * sz), float(-x0 * sx), float(y1 * sy)),
                        (float(z_sh * sz), float(-x0 * sx), float(y0 * sy)),
                        (float(z_sh * sz), float(-x1 * sx), float(y0 * sy)),
                    ]
                    pts, uvs = _orient_quad(pts, [sh_uv] * 4, (1.0, 0.0, 0.0))
                    quads.append((pts, uvs, 1))

            if quads:
                raw_glyph_quads.append((g, quads))

        # 统计逐词变换前的整行 3D 边界（对齐上游 placement.js lineBounds）
        for _, quads in raw_glyph_quads:
            pts_pre = np.array([p for q, _, _ in quads for p in q], dtype=np.float64)
            t_pre = np.column_stack((-pts_pre[:, 1], pts_pre[:, 2], pts_pre[:, 0]))
            pre_min_t = np.minimum(pre_min_t, t_pre.min(axis=0))
            pre_max_t = np.maximum(pre_max_t, t_pre.max(axis=0))

        # 施加逐词 wordMatrix（锚点缩放 + 行缩放补偿旋转 + 平移）
        xformed = _apply_word_matrix_to_quads(raw_glyph_quads, line, word, sx, sy, sz)

        glyph_records = []
        for g, quads in xformed:
            pts_arr = np.array([p for q, _, _ in quads for p in q], dtype=np.float32)
            # 枢轴置于单字底部中心（与旧版 TitleGenerator 一致，方便逐字动画）
            px = float((pts_arr[:, 0].min() + pts_arr[:, 0].max()) * 0.5)
            py = float((pts_arr[:, 1].min() + pts_arr[:, 1].max()) * 0.5)
            pz = float(pts_arr[:, 2].min())
            pivot = (px, py, pz)
            local_quads = [
                ([(p[0] - px, p[1] - py, p[2] - pz) for p in q], uvs, slot)
                for q, uvs, slot in quads
            ]
            min_ux_r = min(min_ux_r, float(-pts_arr[:, 1].max()))
            max_ux_r = max(max_ux_r, float(-pts_arr[:, 1].min()))
            min_uz = min(min_uz, float(pts_arr[:, 2].min()))
            max_uz = max(max_uz, float(pts_arr[:, 2].max()))

            glyph_records.append({
                'char': g.char,
                'pivot': pivot,
                'quads': local_quads,
                'word_id': word.id,
                'line_id': line.id,
                'is_letter': g.char not in ('', ' ', font_sheet.TERMINATOR_OPEN, font_sheet.TERMINATOR_CLOSE),
            })

        built_words.append(BuiltWord(
            word_id=word.id,
            word=word,
            font_id=fid,
            parsed_font=pf,
            sheet=sheet,
            glyphs=glyph_records,
            shape_info=shape_info,
        ))

    font_cap = float(base_font.cap_height) if base_font else 40.0
    font_h = float(base_font.meta.get('height') or (font_cap + 4.0)) if base_font else BASE_UNIT_HEIGHT
    if not np.isfinite(pre_min_t[0]):
        pre_min_t = np.zeros(3, dtype=np.float64)
        pre_max_t = np.zeros(3, dtype=np.float64)
    metrics = {
        'height': font_h,
        'cap_height': font_cap,
        'depth': depth,
        'ref_depth': ref_depth,
        'border': border,
        'arc_reach': arc_reach,
        'bounds_3d_t': (pre_min_t, pre_max_t),
    }
    if min_ux_r == float('inf'):
        return built_words, (0.0, 0.0, 0.0, 0.0), depth_cm, metrics
    return built_words, (min_ux_r, min_uz, max_ux_r, max_uz), depth_cm, metrics


def _ue_rotate_vec(pitch_deg, yaw_deg, roll_deg, vec):
    """按 UE FRotator(pitch, yaw, roll) 精确旋转向量（Roll -> Pitch -> Yaw）。"""
    x, y, z = float(vec[0]), float(vec[1]), float(vec[2])
    cr, sr = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
    y, z = y * cr + z * sr, -y * sr + z * cr
    cp, sp = math.cos(math.radians(pitch_deg)), math.sin(math.radians(pitch_deg))
    x, z = x * cp - z * sp, x * sp + z * cp
    cy, sy = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    x, y = x * cy - y * sy, x * sy + y * cy
    return (x, y, z)


def _depth_centre(anchor, front, z_scale, depth, ref_depth):
    """与上游 placement.js depthCentre 完全一致的深度锚定计算。"""
    if anchor == 'back':
        return front - z_scale * (ref_depth - depth * 0.5)
    if anchor == 'middle':
        return front - z_scale * ref_depth * 0.5
    return front - z_scale * depth * 0.5


def build_document(doc, *, cache=None):
    """完整构建整篇 TitleDocument 的所有可见行（对齐上游 placement.js 的缩放、倾倒、depthAnchor 与行堆叠）。"""
    unit_cm = float(doc.height_cm) / BASE_UNIT_HEIGHT

    # 1) 预估每行未缩放宽度，求解 matchWidth
    raw_widths = {}
    for line in doc.lines:
        raw_widths[line.id] = _measure_line_unscaled_width(line, cache)

    match_scales = {}
    for line in doc.lines:
        ref_id = line.match_width
        if ref_id and ref_id in raw_widths and ref_id != line.id:
            ref_line = doc.line_by_id(ref_id)
            ref_w = raw_widths[ref_id] * (ref_line.scale_x if ref_line else 1.0)
            cur_w = raw_widths[line.id] * line.scale_x
            ms = max(0.1, min(6.0, ref_w / max(1.0, cur_w)))
            match_scales[line.id] = round(ms, 4)
        else:
            match_scales[line.id] = 1.0

    # 2) 构建每行的局部几何与排版度量
    built_raw = []
    for line in doc.lines:
        if line.hidden:
            continue
        ts_xyz = TYPE_SCALES_3D.get(line.line_type, (1.0, 1.0, 1.0))
        ms = match_scales[line.id]
        words, bounds_2d, depth_cm, metrics = _build_text_or_png_shape_line(line, unit_cm, ts_xyz, ms, cache)
        if not words or not any(w.glyphs for w in words):
            continue
        built_raw.append((line, words, bounds_2d, depth_cm, ms, ts_xyz, metrics))

    # 3) 按上游 rows.js + placement.js 规则计算同类行堆叠（含弧形上下留白与显式 row）
    stack_scales = {'top': (1.0, 1.0), 'bottom': (1.67665, 1.67665), 'small': (0.43021, 1.0), 'splash': (0.42, 1.0)}
    by_type = {'top': [], 'bottom': [], 'small': [], 'splash': []}
    for item in built_raw:
        by_type.setdefault(item[0].line_type, []).append(item)

    row_starts = {}
    for ltype, items in by_type.items():
        if not items:
            continue
        sc_h, sc_sp = stack_scales.get(ltype, (1.0, 1.0))

        def _row_extent(ln, mt, ms):
            cap = mt.get('cap_height', 40.0)
            fh = mt.get('height', BASE_UNIT_HEIGHT)
            arc_top, arc_bot = mt.get('arc_reach', (0.0, 0.0))
            ms_y = ms if ln.match_scale_y else 1.0
            eff_sy = ln.scale_y * ms_y
            pad = 2.0 * mt.get('border', 2.0) * eff_sy
            return sc_h * ((cap + arc_top + arc_bot) * eff_sy + (fh - cap) + pad)

        # 确定每行逻辑 row 号：有显式 row 时遵循上游 row，否则 top 自下而上（末行=0）、其余自上而下（首行=0）
        has_explicit = any(ln.row is not None for ln, *_ in items)
        assigned = {}
        if has_explicit:
            used = {ln.row for ln, *_ in items if ln.row is not None}
            nxt = 0
            for ln, *_ in items:
                if ln.row is not None:
                    assigned[ln.id] = int(ln.row)
                else:
                    while nxt in used:
                        nxt += 1
                    assigned[ln.id] = nxt
                    used.add(nxt)
        else:
            n = len(items)
            for idx, (ln, *_) in enumerate(items):
                assigned[ln.id] = (n - 1 - idx) if ltype == 'top' else idx

        rows_map = {}
        for item in items:
            rows_map.setdefault(assigned[item[0].id], []).append(item)

        def _start_after(ln, end, above):
            return (end + sc_sp * ln.row_spacing) if above else end

        def _start_below(ln, mt, ms, end):
            return end - sc_sp * ln.row_spacing - _row_extent(ln, mt, ms)

        for item in items:
            ln, _, _, _, ms_it, _, mt = item
            r_num = assigned[ln.id]
            if r_num == 0:
                row_starts[ln.id] = 0.0
            elif r_num > 0:
                end = 0.0
                for r in range(0, r_num):
                    group = rows_map.get(r) or [item]
                    end = max(_start_after(g[0], end, r > 0) + _row_extent(g[0], g[6], g[4]) for g in group)
                row_starts[ln.id] = _start_after(ln, end, r_num > 0)
            else:
                end = 0.0
                for r in range(-1, r_num, -1):
                    group = rows_map.get(r) or [item]
                    end = min(_start_below(g[0], g[6], g[4], end) for g in group)
                row_starts[ln.id] = _start_below(ln, mt, ms_it, end)

    built_lines = []
    for line, words, bounds_2d, depth_cm, ms, ts_xyz, mt in built_raw:
        ltype = line.line_type
        tdef = catalog.TYPE_DEFAULTS.get(ltype, catalog.TYPE_DEFAULTS['top'])
        anchor = line.depth_anchor if line.depth_anchor in ('front', 'middle', 'back') else tdef.get('depth_anchor', 'back')
        cap_h = mt.get('cap_height', 40.0)
        font_h = mt.get('height', BASE_UNIT_HEIGHT)
        depth = mt.get('depth', 22.0)
        ref_depth = mt.get('ref_depth', depth)
        arc_top, arc_bot = mt.get('arc_reach', (0.0, 0.0))
        ms_y = float(ms if line.match_scale_y else 1.0)
        start = row_starts.get(line.id, 0.0)

        # 对齐上游 src/lib/geometry/placement.js placementOf（含 lineRoom 弧形上下留白与 matchScale）
        if ltype == 'bottom':
            oy_t = -(0.77035 * (font_h * 2.0 + 18.9862) + start + 1.67665 * arc_top * ms_y)
            oz_t = _depth_centre(anchor, 7.6764, 0.77035, depth, ref_depth)
        elif ltype == 'small':
            oy_t = -(start + 3.6943 + cap_h * 0.43021 + 0.43021 * arc_top * ms_y)
            oz_t = _depth_centre(anchor, 3.0762, 0.33472, depth, ref_depth)
        elif ltype == 'splash':
            oy_t = -start
            oz_t = 0.0
        else:
            oy_t = start + arc_bot * ms_y
            oz_t = _depth_centre(anchor, 11.0, 1.0, depth, ref_depth)

        # 精确分解上游 placementMatrix 为单个 UE Actor 的 (RelativeLocation, FRotator, RelativeScale3D)（零错切）
        r_place = np.array(document.three_rx(document.TYPE_ROTATIONS_THREE.get(ltype, 0.0)), dtype=np.float64)
        r_total_t = np.array(
            document.line_orientation_three(ltype, line.rotation_x, line.rotation_y, line.rotation_z),
            dtype=np.float64,
        )
        r_total_u = _B_T2U @ r_total_t @ _B_T2U.T
        rot_deg = _mat3_to_ue_rot(r_total_u)

        o_cm_t = np.array([0.0, oy_t * unit_cm, oz_t * unit_cm], dtype=np.float64)
        bmin_t, bmax_t = mt.get('bounds_3d_t', (np.zeros(3, dtype=np.float64), np.zeros(3, dtype=np.float64)))
        c_local = 0.5 * (bmin_t + bmax_t)
        a_local = _anchor_point(ltype, bmin_t, bmax_t, c_local)
        s_u = np.array([float(line.scale_x), float(line.scale_y), float(line.scale_z)], dtype=np.float64)
        s_match = np.array([float(ms), ms_y, 1.0], dtype=np.float64)
        c_scaled = r_place @ (s_u * c_local + o_cm_t + (1.0 - s_u * s_match) * (a_local / s_match))
        t_world_t = np.array([
            float(line.offset_x * unit_cm),
            float(line.offset_y * unit_cm),
            float(line.offset_z * unit_cm),
        ], dtype=np.float64)
        center_3d_t = t_world_t + c_scaled
        p_pivot_t = center_3d_t - r_total_t @ (s_u * c_local)
        pivot_cm = tuple(0.0 if abs(v) < 1e-12 else float(v) for v in (p_pivot_t[2], -p_pivot_t[0], p_pivot_t[1]))
        lscale = (float(line.scale_z), float(line.scale_x), float(line.scale_y))
        center_3d_tuple = tuple(0.0 if abs(v) < 1e-12 else float(v) for v in center_3d_t)

        built_lines.append(BuiltLine(
            line_id=line.id,
            line=line,
            words=words,
            bounds_2d=bounds_2d,
            depth_cm=depth_cm,
            match_scale=ms,
            type_scale=ts_xyz[0],
            type_scale_xyz=ts_xyz,
            line_pivot_cm=pivot_cm,
            line_rotation_deg=rot_deg,
            line_scale=lscale,
            center_3d_t_cm=center_3d_tuple,
        ))

    return built_lines
