"""TitleGenerator v3 图集合成引擎（预制图集 / 长条 / 平铺 / 多色段渐变 / 本地图片 / 叠加层 / Update 暗底阴影）。

纯 Python + NumPy + OpenCV，不依赖 Unreal。
"""
import math
from pathlib import Path

import cv2
import numpy as np

from . import catalog, font_sheet


def hex_to_rgb(value):
    s = str(value or '#FFFFFF').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(ch * 2 for ch in s)
    if len(s) != 6:
        raise ValueError(f'颜色格式无效：{value}（应为 #RRGGBB）')
    return np.array([int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4)], dtype=np.float32)


def write_png(path, rgba):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, data = cv2.imencode('.png', cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
    if not ok:
        raise OSError(f'无法编码 PNG：{path}')
    data.tofile(str(path))
    return path


def _blend_rgb(base, over, mode):
    if mode in ('source-over', 'normal'):
        return over
    if mode == 'multiply':
        return base * over
    if mode == 'screen':
        return 1.0 - (1.0 - base) * (1.0 - over)
    if mode == 'overlay':
        return np.where(base <= 0.5, 2.0 * base * over, 1.0 - 2.0 * (1.0 - base) * (1.0 - over))
    if mode == 'soft-light':
        return np.where(
            over <= 0.5,
            base - (1.0 - 2.0 * over) * base * (1.0 - base),
            base + (2.0 * over - 1.0) * (np.sqrt(np.clip(base, 0.0, 1.0)) - base),
        )
    if mode in ('lighter', 'add'):
        return np.clip(base + over, 0.0, 1.0)
    if mode == 'difference':
        return np.abs(base - over)
    return over


def _composite_rgba(dst, src, blend='source-over', opacity=1.0, preserve_alpha=True):
    """将 src (float32 RGBA 0..1) 混合到 dst (float32 RGBA 0..1)。"""
    a = np.clip(src[..., 3:4] * float(opacity), 0.0, 1.0)
    blended = _blend_rgb(dst[..., :3], src[..., :3], blend)
    out = dst.copy()
    out[..., :3] = dst[..., :3] * (1.0 - a) + blended * a
    if not preserve_alpha:
        out[..., 3:4] = np.clip(dst[..., 3:4] + a * (1.0 - dst[..., 3:4]), 0.0, 1.0)
    return out


def _apply_hsv_and_tint(rgba, word):
    """应用色相/饱和度/亮度/对比度调整与整体染色。"""
    rgb = rgba[..., :3].astype(np.float32) / 255.0
    alpha = rgba[..., 3:4].astype(np.float32) / 255.0

    hue = float(word.hue) % 360.0
    sat = float(word.saturation) / 100.0
    bri = float(word.brightness) / 100.0
    con = float(word.contrast) / 100.0

    if abs(hue) > 1e-3 or abs(sat - 1.0) > 1e-3:
        bgr8 = np.rint(np.clip(rgb[..., ::-1], 0.0, 1.0) * 255.0).astype(np.uint8)
        hsv = cv2.cvtColor(bgr8, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[..., 0] = (hsv[..., 0] + hue * 0.5) % 180.0
        hsv[..., 1] = np.clip(hsv[..., 1] * sat, 0.0, 255.0)
        bgr_out = cv2.cvtColor(np.rint(hsv).astype(np.uint8), cv2.COLOR_HSV2BGR)
        rgb = bgr_out[..., ::-1].astype(np.float32) / 255.0

    if abs(bri - 1.0) > 1e-3:
        rgb = rgb * bri
    if abs(con - 1.0) > 1e-3:
        rgb = (rgb - 0.5) * con + 0.5
    rgb = np.clip(rgb, 0.0, 1.0)

    tint_hex = (word.tint or '#FFFFFF').upper()
    t_op = max(0.0, min(1.0, float(word.tint_opacity) / 100.0))
    if t_op > 0 and not (word.tint_blend == 'multiply' and tint_hex in ('#FFFFFF', '#FFF')):
        tc = hex_to_rgb(tint_hex)[None, None, :]
        mixed = _blend_rgb(rgb, np.broadcast_to(tc, rgb.shape), word.tint_blend)
        rgb = rgb * (1.0 - t_op) + mixed * t_op

    out = np.concatenate([np.clip(rgb, 0.0, 1.0), alpha], axis=2)
    return np.rint(out * 255.0).astype(np.uint8)


def _eval_gradient_stops(t, stops):
    """对 0..1 的坐标矩阵 t 计算多色段线性插值 RGB (..., 3)。"""
    ordered = sorted(stops or [{'colour': '#FFFFFF', 'position': 0}, {'colour': '#888888', 'position': 100}],
                     key=lambda s: float(s.get('position', 0)))
    pos = np.array([float(s.get('position', 0)) / 100.0 for s in ordered], dtype=np.float32)
    cols = np.array([hex_to_rgb(s.get('colour', '#FFFFFF')) for s in ordered], dtype=np.float32)
    if len(pos) == 1:
        return np.broadcast_to(cols[0], t.shape + (3,)).copy()
    tc = np.clip(t, pos[0], pos[-1])
    out = np.zeros(t.shape + (3,), dtype=np.float32)
    for c in range(3):
        out[..., c] = np.interp(tc, pos, cols[:, c])
    return out


def _recolor_overlay(ov_rgba, colours):
    """对多色叠加层按上游规则重着色（单色保留亮度着色，多色按源图色板映射）。"""
    if not colours:
        return ov_rgba
    rgb = ov_rgba[..., :3].astype(np.float32) / 255.0
    a = ov_rgba[..., 3:4]
    if len(colours) == 1:
        c = hex_to_rgb(colours[0])[None, None, :]
        lum = (rgb[..., 0:1] * 0.299 + rgb[..., 1:2] * 0.587 + rgb[..., 2:3] * 0.114)
        # 白色/浅灰叠加图直接乘目标色
        out_rgb = np.where(lum > 0.01, c * np.clip(lum / max(float(lum.max()), 1e-3), 0.35, 1.0), c)
        return np.concatenate([np.rint(np.clip(out_rgb, 0, 1) * 255).astype(np.uint8), a], axis=2)
    # 多色：按灰度分桶映射
    lum = (rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114)
    out_rgb = np.zeros_like(rgb)
    n = len(colours)
    idx = np.clip((lum * n).astype(np.int32), 0, n - 1)
    pal = np.array([hex_to_rgb(c) for c in colours], dtype=np.float32)
    out_rgb[:] = pal[idx]
    return np.concatenate([np.rint(np.clip(out_rgb, 0, 1) * 255).astype(np.uint8), a], axis=2)


def _font_strip_range(pfont):
    """按上游 strips.js 计算字体自带 type='strip' 贴图的 (depth, top, bottom)。"""
    cap = int(pfont.cap_height)
    glyphs = [g for g in pfont.glyphs.values() if g.width > 0]
    top = max([cap] + [g.bottom + g.height for g in glyphs])
    bottom = min([0] + [g.bottom for g in glyphs])
    return max(1, int(pfont.depth)), top, bottom


def _paint_premade_word(canvas, density, built_word, tex_info, cache=None):
    """从字体预制图集（支持多密度、多层展开及字体内 type='strip' 竖条贴图）拷入紧凑 word_sheet。"""
    sheet = built_word.sheet
    pfont = built_word.parsed_font
    src_raw = font_sheet.read_rgba(tex_info['path'])
    sw, sh = pfont.sheet_size
    raw_h, raw_w = src_raw.shape[:2]

    # 字体目录内声明的 type='strip' 竖向条纹贴图（如 minecraft-five-bold/edition.png = 1x39 等 105 个贴图）
    is_full_sheet = (raw_w >= sw and raw_w % sw == 0 and raw_h >= sh and raw_h % sh == 0)
    if tex_info.get('type') == 'strip' and not is_full_sheet:
        s_depth, s_top, s_bottom = _font_strip_range(pfont)
        _paint_strip_rgba(
            canvas, density, built_word, src_raw,
            s_depth=s_depth, s_top=s_top, s_bottom=s_bottom,
            per_char=bool(built_word.word.strip_per_char) or (tex_info.get('tiling') == 'character'),
            stretch=bool(tex_info.get('stretch', False)),
        )
        return

    layer_imgs = font_sheet.expand_layered_texture(src_raw, pfont)
    src_h, src_w = layer_imgs[0].shape[:2]
    src_dens = max(1, round(src_w / max(1, sw)))
    band_h = sheet['band_height']

    for li, layer_img in enumerate(layer_imgs):
        if li >= sheet['num_layers']:
            break
        lh, lw = layer_img.shape[:2]
        for entry in sheet['entries']:
            g = entry['glyph']
            src_g = entry['source']
            pos = pfont.sheet_positions.get(src_g.char)
            if pos is None:
                # Unifont 回退字形（如中文）不在原字体预制图集中：从首字符主色带垂直采样填充，避免透空
                ref_pair = next(((ch, p) for ch, p in pfont.sheet_positions.items() if ch in pfont.glyphs), None)
                if ref_pair is None:
                    continue
                ref_ch, ref_pos = ref_pair
                ref_g = pfont.glyphs[ref_ch]
                dst_x = entry['x'] * density
                dst_w = entry['width'] * density
                dst_top = (entry['top'] + li * band_h) * density
                dst_h = entry['height'] * density
                ref_x = ref_pos['x'] * src_dens
                ref_w = max(1, ref_g.width * src_dens)
                ref_top = ref_pos['top'] * src_dens
                ref_h = max(1, ref_g.height * src_dens)
                ref_crop = layer_img[ref_top:ref_top + ref_h, ref_x:ref_x + ref_w]
                if ref_crop.size > 0 and dst_w > 0 and dst_h > 0:
                    canvas[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w] = cv2.resize(
                        ref_crop, (dst_w, dst_h), interpolation=cv2.INTER_NEAREST
                    )
                    font_depth = pfont.depth
                    for r_key, h_key, dst_k in (('up', 'up_height', 'up'), ('down', 'down_height', 'down')):
                        dh_u = entry[h_key]
                        if dh_u <= 0 or font_depth <= 0:
                            continue
                        ry0 = ref_pos[r_key] * src_dens
                        rh0 = font_depth * src_dens
                        ec = layer_img[ry0:ry0 + rh0, ref_x:ref_x + ref_w]
                        if ec.size > 0:
                            dy0 = (entry[dst_k] + li * band_h) * density
                            canvas[dy0:dy0 + dh_u * density, dst_x:dst_x + dst_w] = cv2.resize(
                                ec, (dst_w, dh_u * density), interpolation=cv2.INTER_NEAREST
                            )
                continue
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            src_x = pos['x'] * src_dens
            src_w_px = src_g.width * src_dens
            if src_w_px <= 0 or dst_w <= 0:
                continue

            # 正面（若字形经 Arc 拉伸则按 arc['map'] 逐行重映射）
            dst_top = (entry['top'] + li * band_h) * density
            src_top = pos['top'] * src_dens
            src_h_px = src_g.height * src_dens
            crop = layer_img[src_top:src_top + src_h_px, src_x:src_x + src_w_px]
            if crop.size == 0:
                continue
            if g.arc and g.arc.get('map'):
                row_map = g.arc['map']
                # g.mask row 0 是底部，图集 top 是顶部，所以反向索引
                mapped_rows = []
                for r_from_top in range(g.height):
                    src_from_bot = row_map[g.height - 1 - r_from_top]
                    src_r = max(0, min(src_g.height - 1, src_g.height - 1 - src_from_bot))
                    band = crop[src_r * src_dens:(src_r + 1) * src_dens, :]
                    if band.shape[0] != density or band.shape[1] != dst_w:
                        band = cv2.resize(band, (dst_w, density), interpolation=cv2.INTER_NEAREST)
                    mapped_rows.append(band)
                face_img = np.vstack(mapped_rows)
            else:
                dst_h = entry['height'] * density
                face_img = cv2.resize(crop, (dst_w, dst_h), interpolation=cv2.INTER_NEAREST) if crop.shape[:2] != (dst_h, dst_w) else crop
            canvas[dst_top:dst_top + face_img.shape[0], dst_x:dst_x + dst_w] = face_img

            # 上/下边缘条带（支持 depth 与字体默认 depth 不同的拉伸）
            font_depth = pfont.depth
            for src_band_y, dst_band_y, dst_bh in (
                (pos['up'] * src_dens, (entry['up'] + li * band_h) * density, entry['up_height'] * density),
                (pos['down'] * src_dens, (entry['down'] + li * band_h) * density, entry['down_height'] * density),
            ):
                scrop = layer_img[src_band_y:src_band_y + font_depth * src_dens, src_x:src_x + src_w_px]
                if scrop.size == 0 or dst_bh <= 0:
                    continue
                resized = cv2.resize(scrop, (dst_w, dst_bh), interpolation=cv2.INTER_NEAREST)
                canvas[dst_band_y:dst_band_y + dst_bh, dst_x:dst_x + dst_w] = resized


def _paint_strip_rgba(canvas, density, built_word, img, *, s_depth, s_top, s_bottom, per_char=False, stretch=False):
    """通用长条贴图绘制（统一服务 strips/ 共享长条与字体自带 type='strip' 竖条，对齐上游 strips.js）。"""
    sheet = built_word.sheet
    ih, iw = img.shape[:2]
    face_units = max(1, int(s_top - s_bottom))
    total_units = s_depth + face_units + s_depth
    # 支持 0.5x 低倍率长条（如 46px 高的 grass.png、39px 高的 edition.png），不能钳制到 >= 1.0！
    s_dens = max(0.125, ih / float(total_units))

    up_end = max(1, round(s_depth * s_dens))
    face_end = max(up_end + 1, min(ih - 1, round((s_depth + face_units) * s_dens)))
    up_strip = img[:up_end, :]
    face_strip = img[up_end:face_end, :]
    down_strip = img[face_end:, :] if face_end < ih else face_strip[-up_end:, :]

    band_h = sheet['band_height']
    cap_h = max(1, int(sheet.get('cap_height', 40)))

    def tile_x(src_band, dst_w, dst_h, x_off_units):
        sh_b, sw_b = src_band.shape[:2]
        scaled_w = max(1, round(sw_b * (density / s_dens)))
        resized = cv2.resize(src_band, (scaled_w, max(1, dst_h)), interpolation=cv2.INTER_NEAREST)
        off_px = int(round(x_off_units * density)) % scaled_w
        rolled = np.roll(resized, -off_px, axis=1)
        reps = (dst_w + scaled_w - 1) // scaled_w
        return np.tile(rolled, (1, reps, 1))[:, :dst_w]

    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            dst_h = entry['height'] * density
            x_off = 0.0 if per_char else entry['line_x']

            # 正面：按 [s_bottom, s_top] 与字形 [bottom, top] 对齐或拉伸
            dst_top = (entry['top'] + li * band_h) * density
            if stretch or abs(s_top - cap_h) > 16:
                canvas[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w] = tile_x(face_strip, dst_w, dst_h, x_off)
            else:
                g = entry['glyph']
                full_face_h = max(1, round(face_units * density))
                tiled_full = tile_x(face_strip, dst_w, full_face_h, x_off)
                rows = []
                for r_from_top in range(dst_h):
                    y_unit = g.top - (r_from_top + 0.5) / density
                    sy = int(math.floor((s_top - y_unit) * density))
                    sy = max(0, min(full_face_h - 1, sy))
                    rows.append(sy)
                canvas[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w] = tiled_full[rows, :]

            # 上/下边缘
            up_y = (entry['up'] + li * band_h) * density
            up_h = entry['up_height'] * density
            dn_y = (entry['down'] + li * band_h) * density
            dn_h = entry['down_height'] * density
            canvas[up_y:up_y + up_h, dst_x:dst_x + dst_w] = tile_x(up_strip, dst_w, up_h, x_off)
            canvas[dn_y:dn_y + dn_h, dst_x:dst_x + dst_w] = tile_x(down_strip, dst_w, dn_h, x_off)


def _paint_strip_word(canvas, density, built_word, strip_info):
    """用跨字体长条纹理填充词图集（支持上/正面/下三段与水平重复）。"""
    img = font_sheet.read_rgba(strip_info['path'])
    s_depth = max(1, int(strip_info.get('depth', 22)))
    s_height = max(1, int(strip_info.get('height', 40)))
    s_base = max(s_depth, int(strip_info.get('baseline', 30)))
    below = max(0, s_base - s_depth)
    _paint_strip_rgba(
        canvas, density, built_word, img,
        s_depth=s_depth, s_top=s_height, s_bottom=-below,
        per_char=bool(built_word.word.strip_per_char) or (strip_info.get('tiling') == 'character'),
        stretch=bool(strip_info.get('stretch', False)),
    )


def _paint_tileable_word(canvas, density, built_word, tile_rgba):
    """用无缝平铺贴图填充正面与上/下边缘。"""
    sheet = built_word.sheet
    word = built_word.word
    th, tw = tile_rgba.shape[:2]
    scale = max(0.25, float(word.tileable_scale))
    scaled_w = max(1, round(tw * scale * density * 0.5))
    scaled_h = max(1, round(th * scale * density * 0.5))
    tile = cv2.resize(tile_rgba, (scaled_w, scaled_h), interpolation=cv2.INTER_NEAREST)
    ox = int(round(word.tileable_x_offset * density)) % scaled_w
    oy = int(round(word.tileable_y_offset * density)) % scaled_h
    tile = np.roll(np.roll(tile, -ox, axis=1), -oy, axis=0)
    rng = np.random.default_rng(42)

    band_h = sheet['band_height']
    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            t = tile
            if word.tileable_random_rot:
                t = np.rot90(t, int(rng.integers(0, 4)))
            if word.tileable_random_mirror and bool(rng.integers(0, 2)):
                t = np.fliplr(t)
            t_h, t_w = t.shape[:2]
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            for dst_y, dst_h in (
                ((entry['top'] + li * band_h) * density, entry['height'] * density),
                ((entry['up'] + li * band_h) * density, entry['up_height'] * density),
                ((entry['down'] + li * band_h) * density, entry['down_height'] * density),
            ):
                if dst_h <= 0 or dst_w <= 0:
                    continue
                rx = (dst_w + t_w - 1) // t_w
                ry = (dst_h + t_h - 1) // t_h
                canvas[dst_y:dst_y + dst_h, dst_x:dst_x + dst_w] = np.tile(t, (ry, rx, 1))[:dst_h, :dst_w]


def _paint_gradient_word(canvas, density, built_word):
    """用多色段线性渐变（支持角度）填充词图集。"""
    sheet = built_word.sheet
    word = built_word.word
    rad = math.radians(float(word.gradient_angle))
    dx, dy = math.sin(rad), math.cos(rad)
    cap_h = max(1.0, float(sheet.get('cap_height', 40)))
    word_w = max(1.0, float(sheet.get('word_width', 40)))
    edge_mul = max(0.0, min(1.5, float(word.edge_brightness) / 100.0))
    band_h = sheet['band_height']

    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            g = entry['glyph']
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            dst_h = entry['height'] * density
            dst_top = (entry['top'] + li * band_h) * density

            # 归一化坐标 u ∈ [0, 1]（词宽），v ∈ [0, 1]（顶到底）
            xs = (entry['word_x'] + (np.arange(dst_w, dtype=np.float32) + 0.5) / density) / word_w - 0.5
            ys = (cap_h - (g.top - (np.arange(dst_h, dtype=np.float32) + 0.5) / density)) / cap_h - 0.5
            t = 0.5 + xs[None, :] * dx + ys[:, None] * dy
            rgb = _eval_gradient_stops(t, word.stops)
            face = np.ones((dst_h, dst_w, 4), dtype=np.float32)
            face[..., :3] = rgb
            canvas[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w] = np.rint(face * 255.0).astype(np.uint8)

            # 上/下边缘使用顶部/底部渐变色并乘侧面亮度
            up_t = 0.5 + xs[None, :] * dx - 0.5 * dy
            dn_t = 0.5 + xs[None, :] * dx + 0.5 * dy
            for dst_y, dst_bh, edge_t in (
                ((entry['up'] + li * band_h) * density, entry['up_height'] * density, up_t),
                ((entry['down'] + li * band_h) * density, entry['down_height'] * density, dn_t),
            ):
                if dst_bh <= 0:
                    continue
                ec = np.clip(_eval_gradient_stops(edge_t, word.stops) * edge_mul, 0.0, 1.0)
                band = np.ones((dst_bh, dst_w, 4), dtype=np.float32)
                band[..., :3] = np.broadcast_to(ec, (dst_bh, dst_w, 3))
                canvas[dst_y:dst_y + dst_bh, dst_x:dst_x + dst_w] = np.rint(band * 255.0).astype(np.uint8)


def _apply_depth_fade_and_edge_color(canvas, density, built_word):
    """实现 Update Text 的深色立体边缘渐变阴影与自定义侧边颜色。"""
    sheet = built_word.sheet
    word = built_word.word
    if not (word.fade or word.custom_edge):
        return
    band_h = sheet['band_height']
    fade_strength = max(0.0, min(1.0, float(word.outer_fade) / 100.0))
    edge_col = hex_to_rgb(word.edge_color) if word.custom_edge else np.array([0.0, 0.0, 0.0], dtype=np.float32)

    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            for is_up, dst_y, dst_bh in (
                (True, (entry['up'] + li * band_h) * density, entry['up_height'] * density),
                (False, (entry['down'] + li * band_h) * density, entry['down_height'] * density),
            ):
                if dst_bh <= 0:
                    continue
                region = canvas[dst_y:dst_y + dst_bh, dst_x:dst_x + dst_w].astype(np.float32) / 255.0
                if word.custom_edge:
                    # 保留明暗纹理细节同时着色到自定义边缘色
                    lum = region[..., 0:1] * 0.299 + region[..., 1:2] * 0.587 + region[..., 2:3] * 0.114
                    region[..., :3] = edge_col[None, None, :] * np.clip(0.55 + lum * 0.7, 0.0, 1.2)
                if word.fade and fade_strength > 0:
                    # 越靠近背面（up 顶部 y=0，down 底部 y=dst_bh-1）越暗
                    t = np.linspace(1.0, 0.0, dst_bh, dtype=np.float32) if is_up else np.linspace(0.0, 1.0, dst_bh, dtype=np.float32)
                    dark = np.clip((t ** 1.2) * fade_strength * 1.45, 0.0, 0.92)[:, None, None]
                    region[..., :3] = region[..., :3] * (1.0 - dark)
                canvas[dst_y:dst_y + dst_bh, dst_x:dst_x + dst_w] = np.rint(np.clip(region, 0.0, 1.0) * 255.0).astype(np.uint8)


def _apply_procedural_overlay(canvas, density, built_word, ov_spec):
    """生成上游程序化叠加层（highlights_top / highlights_bottom / edge_*）。"""
    kind = ov_spec.get('overlay', '')
    blend = ov_spec.get('blend', 'source-over')
    opacity = max(0.0, min(1.0, float(ov_spec.get('opacity', 100.0)) / 100.0))
    colours = ov_spec.get('colours') or []
    col = hex_to_rgb(colours[0]) if colours else np.array([1.0, 1.0, 1.0], dtype=np.float32)

    sheet = built_word.sheet
    band_h = sheet['band_height']
    ov_layer = np.zeros((canvas.shape[0], canvas.shape[1], 4), dtype=np.float32)

    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            g = entry['glyph']
            dst_x = entry['x'] * density
            dst_w = entry['width'] * density
            dst_h = entry['height'] * density
            dst_top = (entry['top'] + li * band_h) * density

            if kind == 'outline':
                # 1px 字形内轮廓亮边（上游 grass / podzol / mycelium 等材质的默认高光效果）
                mask = g.mask[::-1, :]
                padded = np.pad(mask, 1, mode='constant', constant_values=0)
                eroded = (padded[:-2, 1:-1] & padded[2:, 1:-1] & padded[1:-1, :-2] & padded[1:-1, 2:])
                edge = ((mask != 0) & (eroded == 0)).astype(np.float32)
                edge_big = cv2.resize(edge, (dst_w, dst_h), interpolation=cv2.INTER_NEAREST)
                sub = ov_layer[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w]
                sub[..., :3] = col[None, None, :]
                sub[..., 3] = edge_big
            elif kind in ('highlights_top', 'highlights_bottom'):
                # 顶部/底部沿字形轮廓外露边缘加 1 字体单位亮边
                mask = g.mask[::-1, :]  # top-down (H, W)
                edge = np.zeros_like(mask, dtype=np.float32)
                if kind == 'highlights_top':
                    above = np.vstack([np.zeros((1, mask.shape[1]), dtype=np.uint8), mask[:-1, :]])
                    edge = ((mask != 0) & (above == 0)).astype(np.float32)
                else:
                    below = np.vstack([mask[1:, :], np.zeros((1, mask.shape[1]), dtype=np.uint8)])
                    edge = ((mask != 0) & (below == 0)).astype(np.float32)
                edge_big = cv2.resize(edge, (dst_w, dst_h), interpolation=cv2.INTER_NEAREST)
                sub = ov_layer[dst_top:dst_top + dst_h, dst_x:dst_x + dst_w]
                sub[..., :3] = col[None, None, :]
                sub[..., 3] = edge_big
            elif kind in ('edge_outline', 'edge_front', 'edge_outline_fade', 'edge_rounded'):
                t_px = max(1, density)
                for is_up, dst_y, dst_bh in (
                    (True, (entry['up'] + li * band_h) * density, entry['up_height'] * density),
                    (False, (entry['down'] + li * band_h) * density, entry['down_height'] * density),
                ):
                    if dst_bh <= 0:
                        continue
                    sub = ov_layer[dst_y:dst_y + dst_bh, dst_x:dst_x + dst_w]
                    sub[..., :3] = col[None, None, :]
                    if kind == 'edge_front':
                        if is_up:
                            sub[-t_px:, :, 3] = 1.0
                        else:
                            sub[:t_px, :, 3] = 1.0
                    elif kind == 'edge_outline':
                        sub[:t_px, :, 3] = 1.0
                        sub[-t_px:, :, 3] = 1.0
                        sub[:, :t_px, 3] = 1.0
                        sub[:, -t_px:, 3] = 1.0
                    elif kind == 'edge_outline_fade':
                        ramp = np.linspace(1.0, 0.0, dst_bh, dtype=np.float32) if is_up else np.linspace(0.0, 1.0, dst_bh, dtype=np.float32)
                        sub[:, :t_px, 3] = ramp[:, None]
                        sub[:, -t_px:, 3] = ramp[:, None]
                        if is_up:
                            sub[:t_px, :, 3] = 1.0
                        else:
                            sub[-t_px:, :, 3] = 1.0
                    else:
                        sub[:t_px, :t_px, 3] = 0.7
                        sub[:t_px, -t_px:, 3] = 0.7

    dst_f = canvas.astype(np.float32) / 255.0
    out_f = _composite_rgba(dst_f, ov_layer, blend=blend, opacity=opacity, preserve_alpha=True)
    canvas[:] = np.rint(np.clip(out_f, 0.0, 1.0) * 255.0).astype(np.uint8)


def _apply_png_overlay(canvas, density, built_word, ov_path, ov_spec):
    """将字体专属 PNG 叠加层映射到 word_sheet 并混合。"""
    colours = ov_spec.get('colours') or []
    temp = np.zeros_like(canvas)
    _paint_premade_word(temp, density, built_word, {'path': ov_path})
    if colours:
        temp = _recolor_overlay(temp, colours)
    blend = ov_spec.get('blend', 'source-over')
    opacity = max(0.0, min(1.0, float(ov_spec.get('opacity', 100.0)) / 100.0))
    dst_f = canvas.astype(np.float32) / 255.0
    src_f = temp.astype(np.float32) / 255.0
    out_f = _composite_rgba(dst_f, src_f, blend=blend, opacity=opacity, preserve_alpha=True)
    canvas[:] = np.rint(np.clip(out_f, 0.0, 1.0) * 255.0).astype(np.uint8)


def _compose_model_shape(built_word, cache=None):
    """合成 model 类型形状（cube / heart / dungeons-skull）的贴图（含底部 4px 描边色块）。"""
    word = built_word.word
    sinfo = built_word.shape_info
    sheet = built_word.sheet
    stexs = catalog.shape_textures(sinfo['id'], cache)
    tex_info = stexs.get(word.texture) or stexs.get('flat') or next(iter(stexs.values()), None)
    if tex_info and tex_info['path'].is_file():
        rgba = font_sheet.read_rgba(tex_info['path'])
    else:
        rgba = np.full((sheet['tex_height'], sheet['tex_width'], 4), 255, dtype=np.uint8)
    rgba = _apply_hsv_and_tint(rgba, word)
    border_hex = word.border_color if word.custom_border else (tex_info['border'] if tex_info else '#000000')
    if sheet.get('with_swatch'):
        h, w = rgba.shape[:2]
        out = np.zeros((h + 4, w, 4), dtype=np.uint8)
        out[:h, :w] = rgba
        bc = np.rint(hex_to_rgb(border_hex) * 255.0).astype(np.uint8)
        out[h:, :, :3] = bc
        out[h:, :, 3] = 255
        return out
    return rgba


def compose_word_atlas(built_word, *, cache=None, max_density=2):
    """为单个 BuiltWord 合成完整的 RGBA uint8 贴图（供 UE 与 2D 预览共用）。"""
    sheet = built_word.sheet
    if sheet.get('kind') == 'model_shape':
        return _compose_model_shape(built_word, cache=cache)

    word = built_word.word
    pfont = built_word.parsed_font
    default_border = '#000000'
    default_overlays = []

    # 决定图集密度（保留高分辨率贴图锐利度，同时控制显存）
    density = 1
    tex_info = None
    strip_info = None
    if word.texture_source == 'premade':
        if sheet.get('kind') == 'png_shape':
            texs = catalog.shape_textures(sheet['shape_id'], cache)
        else:
            texs = catalog.font_textures(built_word.font_id, cache)
        tex_info = texs.get(word.texture) or texs.get('flat') or next(iter(texs.values()), None)
        if tex_info:
            density = max(1, min(max_density, int(tex_info.get('density', 1))))
            default_border = tex_info.get('border') or '#000000'
            default_overlays = list(tex_info.get('overlays') or [])
    elif word.texture_source == 'strip':
        strip_info = catalog.resolve_strip(word.strip, built_word.font_id, cache)
        if strip_info:
            default_border = strip_info.get('border') or '#000000'
            default_overlays = list(strip_info.get('overlays') or [])
            density = min(max_density, 2)
    elif word.texture_source in ('tileable', 'local'):
        density = min(max_density, 2)

    cw = sheet['width'] * density
    ch = sheet['height'] * density
    # 透明背景，避免字形槽间隔隙渗出白边
    canvas = np.zeros((ch, cw, 4), dtype=np.uint8)

    if word.texture_source == 'premade' and tex_info is not None:
        _paint_premade_word(canvas, density, built_word, tex_info, cache)
    elif word.texture_source == 'strip' and strip_info is not None:
        _paint_strip_word(canvas, density, built_word, strip_info)
    elif word.texture_source == 'tileable':
        tinfo = catalog.tileables(cache).get(word.tileable)
        if tinfo and tinfo['path'].is_file():
            _paint_tileable_word(canvas, density, built_word, font_sheet.read_rgba(tinfo['path']))
    elif word.texture_source == 'local' and word.local_file and Path(word.local_file).is_file():
        local_rgba = font_sheet.read_rgba(word.local_file)
        _paint_tileable_word(canvas, density, built_word, local_rgba)
    else:
        _paint_gradient_word(canvas, density, built_word)

    # 非预制纹理且字体带 forced-overlay.png 时自动叠加（除非用户禁用）
    if word.texture_source != 'premade' and not word.disable_font_overlay and pfont and pfont.forced_overlay_path:
        _apply_png_overlay(canvas, density, built_word, pfont.forced_overlay_path, {'blend': 'source-over', 'opacity': 100.0})

    # 色彩调节（HSV + 染色）
    canvas = _apply_hsv_and_tint(canvas, word)

    # 立体侧面/边缘阴影渐变（Update Text 经典深色底边）
    _apply_depth_fade_and_edge_color(canvas, density, built_word)

    # 叠加层（default 使用纹理内置默认叠加，custom 使用用户列表，off 关闭）
    active_overlays = []
    if word.overlay_mode == 'default':
        active_overlays = default_overlays
    elif word.overlay_mode == 'custom':
        active_overlays = list(word.overlays or [])

    if active_overlays:
        avail_ovs = (catalog.shape_overlays(sheet['shape_id'], cache) if sheet.get('kind') == 'png_shape'
                     else catalog.font_overlays(built_word.font_id, cache))
        for ov in active_overlays:
            oid = ov.get('overlay', '')
            if not oid:
                continue
            oinfo = avail_ovs.get(oid)
            if oinfo and not oinfo.get('procedural') and oinfo.get('path') and oinfo['path'].is_file():
                _apply_png_overlay(canvas, density, built_word, oinfo['path'], ov)
            elif oid in catalog.PROCEDURAL_OVERLAYS:
                _apply_procedural_overlay(canvas, density, built_word, ov)

    # 合成每个字形的左右侧面专用暗化条带（side_x）：支持 custom_side 纯色、edge_brightness 与深度渐暗
    band_h = sheet['band_height']
    edge_mul = max(0.0, min(1.5, float(word.edge_brightness) / 100.0)) if word.texture_source == 'gradient' else 0.58
    fade_strength = (max(0.0, min(1.0, float(word.side_fade) / 100.0)) if word.fade_sides else 0.0) if word.custom_side else (
        max(0.0, min(1.0, float(word.outer_fade) / 100.0)) if word.fade else 0.0
    )
    side_override = hex_to_rgb(word.side_color) if word.custom_side else None
    edge_col = hex_to_rgb(word.edge_color) if word.custom_edge else None
    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            sx = entry.get('side_x')
            sw_u = entry.get('side_width', 0)
            if sx is None or sw_u <= 0:
                continue
            dst_sx = sx * density
            dst_sw = sw_u * density
            dst_top = (entry['top'] + li * band_h) * density
            dst_h = entry['height'] * density
            src_x = entry['x'] * density
            src_w = entry['width'] * density
            if dst_h <= 0 or src_w <= 0:
                continue
            if side_override is not None:
                row_col = np.broadcast_to(side_override[None, :], (dst_h, 3)).copy()
            else:
                face_roi = canvas[dst_top:dst_top + dst_h, src_x:src_x + src_w].astype(np.float32) / 255.0
                row_col = face_roi[..., :3].mean(axis=1)  # (dst_h, 3)
                if edge_col is not None:
                    lum = (row_col[:, 0:1] * 0.299 + row_col[:, 1:2] * 0.587 + row_col[:, 2:3] * 0.114)
                    row_col = edge_col[None, :] * np.clip(0.55 + lum * 0.7, 0.0, 1.2)
                else:
                    row_col = row_col * edge_mul
            side_patch = np.broadcast_to(row_col[:, None, :], (dst_h, dst_sw, 3)).copy()
            if fade_strength > 0:
                t = np.linspace(1.0, 0.0, dst_sw, dtype=np.float32)
                dark = np.clip((t ** 1.2) * fade_strength * 1.45, 0.0, 0.92)[None, :, None]
                side_patch *= (1.0 - dark)
            out_side = np.ones((dst_h, dst_sw, 4), dtype=np.float32)
            out_side[..., :3] = np.clip(side_patch, 0.0, 1.0)
            canvas[dst_top:dst_top + dst_h, dst_sx:dst_sx + dst_sw] = np.rint(out_side * 255.0).astype(np.uint8)

    # 对每个字形区域四周做 1px 边缘像素外扩（bleed），彻底杜绝 UE 与预览在接缝处采样到缝隙透明像素
    for li in range(sheet['num_layers']):
        for entry in sheet['entries']:
            x0 = entry['x'] * density
            x1 = x0 + entry['width'] * density
            regions = [
                (x0, x1, (entry['top'] + li * band_h) * density, entry['height'] * density),
                (x0, x1, (entry['up'] + li * band_h) * density, entry['up_height'] * density),
                (x0, x1, (entry['down'] + li * band_h) * density, entry['down_height'] * density),
            ]
            if entry.get('side_x') is not None:
                sx0 = entry['side_x'] * density
                sx1 = sx0 + entry['side_width'] * density
                regions.append((sx0, sx1, (entry['top'] + li * band_h) * density, entry['height'] * density))
            for rx0, rx1, ry, rh in regions:
                y0, y1 = ry, ry + rh
                if y1 <= y0 or rx1 <= rx0:
                    continue
                if y0 > 0:
                    canvas[y0 - 1, rx0:rx1] = canvas[y0, rx0:rx1]
                if y1 < ch:
                    canvas[y1, rx0:rx1] = canvas[y1 - 1, rx0:rx1]
                if rx0 > 0:
                    canvas[max(0, y0 - 1):min(ch, y1 + 1), rx0 - 1] = canvas[max(0, y0 - 1):min(ch, y1 + 1), rx0]
                if rx1 < cw:
                    canvas[max(0, y0 - 1):min(ch, y1 + 1), rx1] = canvas[max(0, y0 - 1):min(ch, y1 + 1), rx1 - 1]

    # 写入描边色块到 swatch 位置（供槽 1 描边外壳与孔洞填充采样）
    border_hex = word.border_color if word.custom_border else default_border
    bc = np.rint(hex_to_rgb(border_hex) * 255.0).astype(np.uint8)
    sx, sy = sheet['swatch']
    sy0, sx0 = sy * density, sx * density
    canvas[sy0:sy0 + 2 * density, sx0:sx0 + 2 * density, :3] = bc
    canvas[sy0:sy0 + 2 * density, sx0:sx0 + 2 * density, 3] = 255

    # 写入像素投影色块到 shadow_swatch 位置（供同网格投影层采样）
    if 'shadow_swatch' in sheet:
        sc = np.rint(hex_to_rgb(sheet.get('shadow_color') or '#3F3F00') * 255.0).astype(np.uint8)
        shx, shy = sheet['shadow_swatch']
        shy0, shx0 = shy * density, shx * density
        canvas[shy0:shy0 + 2 * density, shx0:shx0 + 2 * density, :3] = sc
        canvas[shy0:shy0 + 2 * density, shx0:shx0 + 2 * density, 3] = 255

    # 写入自定义内壁色块（供 customInternal=True 时字形内部凹槽上/下壁采样）
    if 'internal_swatch' in sheet:
        ic = np.rint(hex_to_rgb(word.internal_color if word.custom_internal else border_hex) * 255.0).astype(np.uint8)
        ix, iy = sheet['internal_swatch']
        iy0, ix0 = iy * density, ix * density
        canvas[iy0:iy0 + 2 * density, ix0:ix0 + 2 * density, :3] = ic
        canvas[iy0:iy0 + 2 * density, ix0:ix0 + 2 * density, 3] = 255

    return canvas
