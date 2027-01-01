"""TitleGenerator v3 2D 旋转投影实时预览渲染器（纯 Python + NumPy + OpenCV，直接供 mineprep.update_texture 使用）。

以像素锐利的 2D 精灵为基础，结合仰俯/偏航/倾斜角做简洁的平面透视投影与分层厚度投影：
既避免伪 3D 软光栅的锯齿与闪烁，又让倾倒副标题、仰角草地底边与倾斜标语呈现自然的比例透视，不再产生纵向拉伸错觉。
"""
import json
import math

import cv2
import numpy as np

from . import catalog, font_sheet, geometry, texture

BG_COLOR = (34, 38, 46, 255)
BORDER_FRAME = (58, 64, 76, 255)
SELECT_LINE_COLOR = (130, 178, 232, 170)

# 预览亮度提亮查找表（模拟 UE 视口曝光提亮观感，同时保持纯黑描边不发灰）
_X = np.linspace(0.0, 1.0, 256, dtype=np.float32)
_PREVIEW_LUT = np.rint(np.clip(((_X ** (1.0 / 1.18)) * 1.12) * 255.0, 0.0, 255.0)).astype(np.uint8)
# 暗部纯黑描边（<=16）维持深黑不泛白
_PREVIEW_LUT[:12] = np.arange(12, dtype=np.uint8)


def _brighten_preview_rgba(img):
    """对预览前景施加温和提亮，使 2D 预览观感与 UE 视口色调映射后的明快亮度一致。"""
    out = img.copy()
    m = out[..., 3] > 0
    out[m, :3] = _PREVIEW_LUT[out[m, :3]]
    return out


def _rotate_rgba(img, angle_deg):
    """按中心旋转 RGBA 图像（正角度对应右上倾，与 UE 正 roll 一致），预乘平滑抗锯齿且自动扩大画布。"""
    if abs(angle_deg) < 0.1:
        return img
    h, w = img.shape[:2]
    cx, cy = w * 0.5, h * 0.5
    M = cv2.getRotationMatrix2D((cx, cy), float(angle_deg), 1.0)
    cos = abs(M[0, 0])
    sin = abs(M[0, 1])
    nw = max(1, int(math.ceil(h * sin + w * cos)))
    nh = max(1, int(math.ceil(h * cos + w * sin)))
    M[0, 2] += nw * 0.5 - cx
    M[1, 2] += nh * 0.5 - cy
    return _warp_premul(img, M, (nw, nh), affine=True)


def _warp_premul(img, M, dsize, *, affine=False):
    """预乘 Alpha 后双线性变换再反预乘，消除锯齿同时杜绝边缘黑边/白边渗色。"""
    f = img.astype(np.float32)
    a = f[..., 3:4] / 255.0
    premul = np.empty_like(f)
    premul[..., :3] = f[..., :3] * a
    premul[..., 3:4] = f[..., 3:4]
    if affine:
        warped = cv2.warpAffine(
            premul, M, dsize, flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0),
        )
    else:
        warped = cv2.warpPerspective(
            premul, M, dsize, flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0),
        )
    wa = warped[..., 3:4]
    out = np.zeros_like(warped)
    nz = wa > 1.0
    out[..., :3] = np.where(nz, np.clip(warped[..., :3] * (255.0 / np.maximum(wa, 1.0)), 0.0, 255.0), 0.0)
    out[..., 3:4] = np.clip(wa, 0.0, 255.0)
    return np.rint(out).astype(np.uint8)


def _resize_rgba_smooth(img, dw, dh):
    """带预乘 Alpha 的高质量缩放：放大保像素锐利，缩小/非整数倍用 INTER_AREA 抗锯齿。"""
    sh, sw = img.shape[:2]
    if sw == dw and sh == dh:
        return img
    if dw > sw and dh > sh and (dw % sw == 0) and (dh % sh == 0):
        return cv2.resize(img, (dw, dh), interpolation=cv2.INTER_NEAREST)
    f = img.astype(np.float32)
    a = f[..., 3:4] / 255.0
    premul = np.empty_like(f)
    premul[..., :3] = f[..., :3] * a
    premul[..., 3:4] = f[..., 3:4]
    interp = cv2.INTER_AREA if (dw < sw or dh < sh) else cv2.INTER_LINEAR
    res = cv2.resize(premul, (dw, dh), interpolation=interp)
    wa = res[..., 3:4]
    out = np.zeros_like(res)
    nz = wa > 1.0
    out[..., :3] = np.where(nz, np.clip(res[..., :3] * (255.0 / np.maximum(wa, 1.0)), 0.0, 255.0), 0.0)
    out[..., 3:4] = np.clip(wa, 0.0, 255.0)
    return np.rint(out).astype(np.uint8)


def _alpha_blit(dst, src, x0, y0):
    dh, dw = dst.shape[:2]
    sh, sw = src.shape[:2]
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(dw, x0 + sw), min(dh, y0 + sh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx0, sy0 = dx0 - x0, dy0 - y0
    sx1, sy1 = sx0 + (dx1 - dx0), sy0 + (dy1 - dy0)
    patch = src[sy0:sy1, sx0:sx1]
    a = patch[..., 3:4].astype(np.float32) / 255.0
    roi = dst[dy0:dy1, dx0:dx1]
    out_rgb = roi[..., :3].astype(np.float32) * (1.0 - a) + patch[..., :3].astype(np.float32) * a
    roi[..., :3] = np.rint(np.clip(out_rgb, 0.0, 255.0)).astype(np.uint8)
    roi[..., 3] = np.maximum(roi[..., 3], patch[..., 3])


def _fill_mask_holes(mask_u8):
    """填充二值掩码中的封闭孔洞（用于 Top/Update 字体内部黑底）。"""
    h, w = mask_u8.shape
    padded = np.pad(mask_u8, 1, mode='constant', constant_values=0)
    ff_mask = np.zeros((h + 4, w + 4), dtype=np.uint8)
    inv = (padded == 0).astype(np.uint8) * 255
    cv2.floodFill(inv, ff_mask, (0, 0), 128)
    holes = (inv[1:-1, 1:-1] == 255)
    return ((mask_u8 != 0) | holes).astype(np.uint8)


def _view_tilt(pitch_deg):
    """从封面预设的 -48° 到躺平的 -90°，平滑增加 0 到 28° 的预览仰角。"""
    t = min(1.0, max(0.0, (-pitch_deg - 48.0) / 42.0))
    return 28.0 * t * t * (3.0 - 2.0 * t)


def _project_2d_rotated(front_rgba, depth_rgba, border_rgba, *, pitch_deg=0.0, yaw_deg=0.0, roll_deg=0.0,
                        depth_px=0.0, center_offset=(0.0, 0.0)):
    """同时投影行图像和逐词变换引起的画布中心偏移。输入偏移以屏幕右、下为正。"""
    dx, dy = center_offset
    r_rad = math.radians(float(roll_deg))
    cr, sr = math.cos(r_rad), math.sin(r_rad)
    ox, oy = dx * cr + dy * sr, -dx * sr + dy * cr
    if abs(pitch_deg) < 0.5 and abs(yaw_deg) < 0.5:
        return _brighten_preview_rgba(_rotate_rgba(front_rgba, roll_deg)), (ox, oy)

    h, w = front_rgba.shape[:2]
    # 限制极端角度，防止完全侧成 0 像素线看不到文字
    p_rad = math.radians(max(-76.0, min(76.0, float(pitch_deg))))
    y_rad = math.radians(max(-65.0, min(65.0, float(yaw_deg))))
    cp, sp = math.cos(p_rad), math.sin(p_rad)
    cy, sy = math.cos(y_rad), math.sin(y_rad)
    # 与 project_corners 使用相同的 Roll → Pitch → Yaw，偏移向量不受焦距影响。
    offset = (ox * cy + oy * sp * sy, oy * cp)

    # 焦距设得温和，保留自然透视梯形而不过度畸变
    focal = max(float(w), float(h), 80.0) * 2.4
    d_eff = max(0.0, min(float(depth_px), max(w, h) * 0.35))

    def project_corners(z_val):
        # 输入图像四角（中心为原点，y 向上）-> 旋转 -> 弱透视投影到屏幕坐标 (sx, sy 向下)
        pts = [(-w * 0.5, h * 0.5), (w * 0.5, h * 0.5), (w * 0.5, -h * 0.5), (-w * 0.5, -h * 0.5)]
        out = []
        for x0, y0 in pts:
            # Roll (正角度逆时针右上倾)
            xr = x0 * cr - y0 * sr
            yr = x0 * sr + y0 * cr
            # Pitch (与 UE 一致：+pitch 露底边往下延伸，-pitch 露顶边往上延伸)
            yp = yr * cp + z_val * sp
            zp = -yr * sp + z_val * cp
            # Yaw
            xy = xr * cy + zp * sy
            zy = -xr * sy + zp * cy
            scale = focal / max(focal * 0.25, focal - zy)
            out.append((xy * scale, -yp * scale))
        return np.array(out, dtype=np.float32)

    front_dst = project_corners(0.0)
    back_dst = project_corners(-d_eff) if d_eff > 1.0 else front_dst
    all_pts = np.vstack([front_dst, back_dst])

    min_x = float(all_pts[:, 0].min()) - 4.0
    max_x = float(all_pts[:, 0].max()) + 4.0
    min_y = float(all_pts[:, 1].min()) - 4.0
    max_y = float(all_pts[:, 1].max()) + 4.0
    out_w = max(4, min(2600, int(math.ceil(max_x - min_x))))
    out_h = max(4, min(1400, int(math.ceil(max_y - min_y))))
    shift = np.array([-min_x, -min_y], dtype=np.float32)

    src_quad = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    canvas = np.zeros((out_h, out_w, 4), dtype=np.uint8)

    def warp_layer(img, dst_pts, *, smooth=True):
        H = cv2.getPerspectiveTransform(src_quad, dst_pts + shift)
        if smooth:
            return _warp_premul(img, H, (out_w, out_h), affine=False)
        return cv2.warpPerspective(
            img, H, (out_w, out_h),
            flags=cv2.INTER_NEAREST,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0, 0),
        )

    # 先铺设全套背面描边外框，再铺设顶/底厚度色（避免前层描边盖住后层泥土/顶面颜色），最后盖上抗锯齿正面
    if d_eff > 1.5 and (depth_rgba is not None or border_rgba is not None):
        span_px = float(np.linalg.norm(front_dst - back_dst, axis=1).max())
        steps = max(3, min(18, int(math.ceil(span_px / 2.2))))
        if border_rgba is not None:
            for s in range(steps, 0, -1):
                t = s / float(steps)
                pts_t = project_corners(-d_eff * t)
                layer = warp_layer(border_rgba, pts_t, smooth=(s == steps))
                if s == steps:
                    _alpha_blit(canvas, layer, 0, 0)
                else:
                    m = layer[..., 3] >= 128
                    canvas[m] = layer[m]
        if depth_rgba is not None:
            for s in range(steps, 0, -1):
                t = s / float(steps)
                pts_t = project_corners(-d_eff * t)
                layer = warp_layer(depth_rgba, pts_t, smooth=False)
                m = layer[..., 3] >= 128
                canvas[m] = layer[m]

    front_warped = warp_layer(front_rgba, front_dst, smooth=True)
    _alpha_blit(canvas, front_warped, 0, 0)
    return _brighten_preview_rgba(canvas), offset


def _render_model_shape_2d(bw, atlas):
    """提取 model 类型形状（cube / heart / dungeons-skull）的正面 2D 像素块。"""
    sinfo = bw.shape_info
    model = json.loads(sinfo['model_path'].read_text(encoding='utf-8'))
    first = (model.get('elements') or [None])[0]
    if not first or 'north' not in (first.get('faces') or {}):
        return atlas
    ih, iw = atlas.shape[:2]
    tex_h = ih - 4 if bw.sheet.get('with_swatch') else ih
    nuv = first['faces']['north']['uv']
    x0 = max(0, min(iw, round(min(nuv[0], nuv[2]) * iw / 16.0)))
    x1 = max(x0 + 1, min(iw, round(max(nuv[0], nuv[2]) * iw / 16.0)))
    y0 = max(0, min(tex_h, round(min(nuv[1], nuv[3]) * tex_h / 16.0)))
    y1 = max(y0 + 1, min(tex_h, round(max(nuv[1], nuv[3]) * tex_h / 16.0)))
    crop = atlas[y0:y1, x0:x1].copy()
    if nuv[0] > nuv[2]:
        crop = crop[:, ::-1].copy()
    b = 2
    out = np.zeros((crop.shape[0] + b * 2, crop.shape[1] + b * 2, 4), dtype=np.uint8)
    mask = (crop[..., 3] >= 128).astype(np.uint8)
    padded_m = np.pad(mask, b, mode='constant', constant_values=0)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (b * 2 + 1, b * 2 + 1))
    dil = cv2.dilate(padded_m, k)
    bc = atlas[-2, 0, :3] if bw.sheet.get('with_swatch') else np.array([0, 0, 0], dtype=np.uint8)
    out[dil > 0, :3] = bc
    out[dil > 0, 3] = 255
    _alpha_blit(out, crop, b, b)
    return out


def _paint_word_buffers(items, min_x, max_y, w_px, h_px, pad, line, border, clip_holes,
                        sh_dx_px, sh_dy_px, use_down_edge):
    """将单个词（或整行）的字形绘制到 (front, depth_layer, border_only) 三个局部缓冲。"""
    front = np.zeros((h_px, w_px, 4), dtype=np.uint8)
    border_only = np.zeros((h_px, w_px, 4), dtype=np.uint8)
    depth_layer = np.zeros((h_px, w_px, 4), dtype=np.uint8)

    # 若启用像素投影（如黄色标语），先绘制右下偏移暗色投影层
    if line.drop_shadow:
        sc = np.rint(texture.hex_to_rgb(line.shadow_color) * 255.0).astype(np.uint8)
        for _, _, _, _, entry, x0, y0 in items:
            g = entry['glyph']
            dx = x0 - int(min_x) + pad + sh_dx_px
            dy_top = int(max_y) - (y0 + g.height) + pad + sh_dy_px
            m_td = g.mask[::-1, :]
            y_end = min(h_px, dy_top + g.height)
            x_end = min(w_px, dx + g.width)
            y_st, x_st = max(0, dy_top), max(0, dx)
            if y_end > y_st and x_end > x_st:
                sub_m = m_td[y_st - dy_top:y_end - dy_top, x_st - dx:x_end - dx]
                roi = front[y_st:y_end, x_st:x_end]
                roi[sub_m != 0, :3] = sc
                roi[sub_m != 0, 3] = 255

    # 按词绘制 2D 像素描边 + 实心外包背景（与 3D frameRects 一致，补齐 U/V/M/C/E 内部黑底）
    if border > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (border * 2 + 1, border * 2 + 1))
        by_word = {}
        for item in items:
            by_word.setdefault(item[0].word_id, []).append(item)
        for w_items in by_word.values():
            bc = w_items[0][3]
            wmask = np.zeros((h_px, w_px), dtype=np.uint8)
            for bw, _, _, _, entry, x0, y0 in w_items:
                g = entry['glyph']
                dx = x0 - int(min_x) + pad
                dy_top = int(max_y) - (y0 + g.height) + pad
                m_topdown = g.mask[::-1, :]
                use_frame = bool(clip_holes or (bw.parsed_font and bw.parsed_font.meta.get('autoBorder')))
                if use_frame:
                    boxes = geometry.boxes_for(g.mask, 0, 0)
                    for rx0, ry0, rx1, ry1 in geometry._frame_rects(boxes):
                        ix0, ix1 = int(round(rx0)), int(round(rx1))
                        iy0, iy1 = g.height - int(round(ry1)), g.height - int(round(ry0))
                        wmask[dy_top + max(0, iy0):dy_top + min(g.height, iy1), dx + max(0, ix0):dx + min(g.width, ix1)] = 1
                else:
                    wmask[dy_top:dy_top + g.height, dx:dx + g.width] |= m_topdown
            dil = cv2.dilate(wmask, kernel)
            if clip_holes:
                dil = _fill_mask_holes(dil)
            front[dil > 0, :3] = bc
            front[dil > 0, 3] = 255
            border_only[dil > 0, :3] = bc
            border_only[dil > 0, 3] = 255

    for bw, sheet, atlas, _, entry, x0, y0 in items:
        g = entry['glyph']
        dx = x0 - int(min_x) + pad
        dy_top = int(max_y) - (y0 + g.height) + pad
        band_h = sheet['band_height']
        n_layers = sheet['num_layers']
        mask_td = g.mask[::-1, :]

        if n_layers > 1 and g.depths is not None:
            depth_td = g.depths[::-1, :]
            for li in range(n_layers - 1, -1, -1):
                ry = entry['top'] + li * band_h
                crop = atlas[ry:ry + g.height, entry['x']:entry['x'] + g.width]
                sel = (mask_td != 0) & (depth_td == li) & (crop[..., 3] >= 128)
                roi = front[dy_top:dy_top + g.height, dx:dx + g.width]
                roi[sel] = crop[sel]
        else:
            ry = entry['top']
            crop = atlas[ry:ry + g.height, entry['x']:entry['x'] + g.width]
            sel = (mask_td != 0) & (crop[..., 3] >= 128)
            roi = front[dy_top:dy_top + g.height, dx:dx + g.width]
            roi[sel] = crop[sel]

        edge_y = entry['down'] if use_down_edge else entry['up']
        edge_h = entry['down_height'] if use_down_edge else entry['up_height']
        if edge_h > 0:
            er = atlas[edge_y:edge_y + edge_h, entry['x']:entry['x'] + g.width]
            mid0 = max(0, edge_h // 3)
            mid1 = max(mid0 + 1, (edge_h * 5) // 6)
            col_rgb = er[mid0:mid1, :, :3].mean(axis=0).astype(np.uint8)
            d_roi = depth_layer[dy_top:dy_top + g.height, dx:dx + g.width]
            col_tile = np.broadcast_to(col_rgb[None, :, :], (g.height, g.width, 3))
            if bw.word.internal_faces:
                edge_mask = (mask_td != 0)
            else:
                edge_mask = np.zeros_like(mask_td, dtype=bool)
                if use_down_edge:
                    edge_mask[-1, :] = (mask_td[-1, :] != 0)
                    for r in range(max(0, g.height - 3), g.height):
                        edge_mask[r, :] |= (mask_td[r, :] != 0) & (mask_td[-1, :] != 0)
                else:
                    edge_mask[0, :] = (mask_td[0, :] != 0)
                    for r in range(0, min(g.height, 3)):
                        edge_mask[r, :] |= (mask_td[r, :] != 0) & (mask_td[0, :] != 0)
            d_roi[edge_mask, :3] = col_tile[edge_mask]
            d_roi[edge_mask, 3] = 255

    return front, depth_layer, border_only


def _render_line_sprite(bl, atlases, cache=None):
    """将单行渲染为带简单旋转透视投影的 2D RGBA 精灵图（支持 arcMove、逐词真实包围盒旋转缩放与厚度投影）。"""
    line = bl.line
    if not bl.words:
        return None, (0.0, 0.0)

    eff_pitch, eff_yaw, eff_roll = bl.line_rotation_deg
    preview_pitch = min(62.0, eff_pitch + _view_tilt(eff_pitch))
    if len(bl.words) == 1 and bl.words[0].sheet.get('kind') == 'model_shape':
        bw = bl.words[0]
        sprite = _render_model_shape_2d(bw, atlases[(bl.line_id, bw.word_id)])
        th = max(8, round(float(bw.shape_info.get('height') or 40.0) * bl.type_scale * abs(line.scale_y)))
        tw = max(8, round(sprite.shape[1] * (th / max(1, sprite.shape[0])) * bl.match_scale * abs(line.scale_x) / max(0.01, abs(line.scale_y))))
        sprite = cv2.resize(sprite, (tw, th), interpolation=cv2.INTER_NEAREST)
        return _project_2d_rotated(
            sprite, None, None,
            pitch_deg=preview_pitch, yaw_deg=eff_yaw, roll_deg=eff_roll,
        )

    base_font = bl.words[0].parsed_font
    border = int(round(float(line.border) if line.border is not None else float(catalog.default_border(line.line_type, base_font.meta if base_font else None))))
    clip_holes = line.clip_holes if line.clip_holes is not None else bool(catalog.TYPE_DEFAULTS[line.line_type]['clip_holes'])
    px_step = font_sheet.glyph_pixel_size(base_font) if line.drop_shadow else 0.0
    sh_dx_px = int(round(float(line.shadow_offset_x) * px_step)) if line.drop_shadow else 0
    sh_dy_px = int(round(-float(line.shadow_offset_y) * px_step)) if line.drop_shadow else 0  # 图像 Y 向下

    use_down_edge = (preview_pitch > 0.5)

    # 收集逐词未施加 wordMatrix 前的原始字形（含 arcMove 的 entry['lift']）
    pre_min_x, pre_max_x = float('inf'), float('-inf')
    pre_min_y, pre_max_y = float('inf'), float('-inf')
    word_groups = []
    has_word_affine = False
    for bw in bl.words:
        sheet = bw.sheet
        atlas = atlases[(bl.line_id, bw.word_id)]
        sx_sw, sy_sw = sheet['swatch']
        bc = atlas[min(atlas.shape[0] - 1, sy_sw), min(atlas.shape[1] - 1, sx_sw), :3]
        w = bw.word
        if (
            abs(w.scale_x - 1.0) > 1e-4 or abs(w.scale_y - 1.0) > 1e-4
            or abs(w.rotation_z) > 1e-4
            or abs(w.offset_x) > 1e-4 or abs(w.offset_y) > 1e-4
        ):
            has_word_affine = True
        items = []
        for entry in sheet['entries']:
            g = entry['glyph']
            x0 = int(round(entry['glyph_x']))
            y0 = int(round(g.bottom + entry.get('lift', 0.0)))
            x1 = x0 + g.width
            y1 = y0 + g.height
            pre_min_x, pre_max_x = min(pre_min_x, x0), max(pre_max_x, x1)
            pre_min_y, pre_max_y = min(pre_min_y, y0), max(pre_max_y, y1)
            items.append((bw, sheet, atlas, bc, entry, x0, y0))
        if items:
            word_groups.append((bw, items))

    if not word_groups or pre_max_x <= pre_min_x or pre_max_y <= pre_min_y:
        return None, (0.0, 0.0)

    pad = max(1, border, abs(sh_dx_px), abs(sh_dy_px)) + 2
    pre_cx_u = 0.5 * (pre_min_x + pre_max_x)
    pre_cy_u = 0.5 * (pre_min_y + pre_max_y)

    if not has_word_affine:
        all_items = [it for _, its in word_groups for it in its]
        w_px = int(pre_max_x - pre_min_x) + pad * 2
        h_px = int(pre_max_y - pre_min_y) + pad * 2
        front, depth_layer, border_only = _paint_word_buffers(
            all_items, pre_min_x, pre_max_y, w_px, h_px, pad,
            line, border, clip_holes, sh_dx_px, sh_dy_px, use_down_edge,
        )
        dcx_u, dcy_u = 0.0, 0.0
    else:
        # 逐词独立绘制 -> 精确变换四角求真实并集包围盒 -> 无裁切无串词合成
        ay_mode, _ = geometry._LINE_ANCHORS.get(line.line_type, ('middle', 'middle'))
        word_layers = []
        u_min_x, u_max_x = float('inf'), float('-inf')
        u_min_y, u_max_y = float('inf'), float('-inf')
        for bw, items in word_groups:
            w = bw.word
            wx0 = min(it[5] for it in items)
            wx1 = max(it[5] + it[4]['glyph'].width for it in items)
            wy0 = min(it[6] for it in items)
            wy1 = max(it[6] + it[4]['glyph'].height for it in items)
            lw = int(wx1 - wx0) + pad * 2
            lh = int(wy1 - wy0) + pad * 2
            wf, wd, wb = _paint_word_buffers(
                items, wx0, wy1, lw, lh, pad,
                line, border, clip_holes, sh_dx_px, sh_dy_px, use_down_edge,
            )
            # 在统一的行像素坐标系（X 向右、Y 向下，原点在 (0, 0)）构建该词的精确仿射矩阵
            # 局部缓冲点 (lx, ly) 对应行坐标 (lx + wx0 - pad, ly - wy1 - pad)
            bx0, by0 = float(wx0 - pad), float(-wy1 - pad)
            cx = 0.5 * (wx0 + wx1)
            cy = -0.5 * (wy0 + wy1)
            ay = float(-wy0 if ay_mode == 'bottom' else (-wy1 if ay_mode == 'top' else cy))
            sx_w, sy_w = float(w.scale_x), float(w.scale_y)
            cy_s = ay + sy_w * (cy - ay)
            ang = math.radians(-float(w.rotation_z))
            ca, sa = math.cos(ang), math.sin(ang)
            dy0 = sy_w * ay + (cy_s - ay)
            # 行坐标 (rx, ry) -> 变换后行坐标 (rx', ry')
            a00, a01 = ca * sx_w, -sa * sy_w
            a10, a11 = sa * sx_w, ca * sy_w
            b0 = cx - a00 * cx + sa * dy0 + float(w.offset_x)
            b1 = cy_s - a10 * cx - ca * dy0 - float(w.offset_y)
            # 合成局部缓冲 -> 变换后行坐标：rx = lx + bx0, ry = ly + by0
            M_world = np.array([
                [a00, a01, a00 * bx0 + a01 * by0 + b0],
                [a10, a11, a10 * bx0 + a11 * by0 + b1],
            ], dtype=np.float64)
            corners = np.array([[0.0, 0.0, 1.0], [lw, 0.0, 1.0], [lw, lh, 1.0], [0.0, lh, 1.0]], dtype=np.float64)
            tc = corners @ M_world.T
            u_min_x = min(u_min_x, float(tc[:, 0].min()))
            u_max_x = max(u_max_x, float(tc[:, 0].max()))
            u_min_y = min(u_min_y, float(tc[:, 1].min()))
            u_max_y = max(u_max_y, float(tc[:, 1].max()))
            word_layers.append((wf, wd, wb, M_world))

        ox0 = math.floor(u_min_x) - 2
        oy0 = math.floor(u_min_y) - 2
        w_px = max(4, int(math.ceil(u_max_x)) - ox0 + 2)
        h_px = max(4, int(math.ceil(u_max_y)) - oy0 + 2)
        front = np.zeros((h_px, w_px, 4), dtype=np.uint8)
        depth_layer = np.zeros((h_px, w_px, 4), dtype=np.uint8)
        border_only = np.zeros((h_px, w_px, 4), dtype=np.uint8)
        for wf, wd, wb, M_world in word_layers:
            M_dst = M_world.astype(np.float32).copy()
            M_dst[0, 2] -= ox0
            M_dst[1, 2] -= oy0
            for src_buf, dst_buf in ((wf, front), (wd, depth_layer), (wb, border_only)):
                warped = _warp_premul(src_buf, M_dst, (w_px, h_px), affine=True)
                _alpha_blit(dst_buf, warped, 0, 0)
        # 计算并集画布中心相对原始行中心的偏移（用于保持单/多词平移的相对位置）
        cur_cx_u = ox0 + w_px * 0.5
        cur_cy_u = -(oy0 + h_px * 0.5)
        dcx_u = cur_cx_u - pre_cx_u
        dcy_u = -(cur_cy_u - pre_cy_u)  # 图像 Y 向下

    tsx, tsy, tsz = bl.type_scale_xyz
    sx_f = tsx * bl.match_scale * max(0.1, abs(line.scale_x))
    sy_f = tsy * (bl.match_scale if line.match_scale_y else 1.0) * max(0.1, abs(line.scale_y))
    sz_f = tsz * max(0.1, abs(line.scale_z))
    # 3x 像素块超采样：既保留方正像素质感又让 1200x420 旋转斜边丝滑抗锯齿，同时保持实时流畅
    base_scale = 3.0
    tw = max(4, int(round(w_px * sx_f * base_scale)))
    th = max(4, int(round(h_px * sy_f * base_scale)))

    front_s = cv2.resize(front, (tw, th), interpolation=cv2.INTER_NEAREST)
    depth_s = cv2.resize(depth_layer, (tw, th), interpolation=cv2.INTER_NEAREST)
    border_s = cv2.resize(border_only, (tw, th), interpolation=cv2.INTER_NEAREST) if border > 0 else None

    depth_units = float(line.depth) if line.depth is not None else float(catalog.type_depth(line.line_type, base_font.meta if base_font else None))
    depth_px = max(0.0, depth_units * line.thickness * sz_f * base_scale * 0.72)

    return _project_2d_rotated(
        front_s, depth_s, border_s,
        pitch_deg=preview_pitch,
        yaw_deg=eff_yaw,
        roll_deg=eff_roll,
        depth_px=depth_px,
        center_offset=(dcx_u * sx_f * base_scale, dcy_u * sy_f * base_scale),
    )


def _draw_axis_gizmo(canvas):
    """在预览图左下角绘制轻量 XYZ 方向指示（X 向右、Y 向上、Z 朝向屏幕外，对应偏移与缩放通道）。"""
    h, w = canvas.shape[:2]
    if w < 180 or h < 120:
        return
    s = max(0.55, min(1.2, h / 420.0))
    ox = int(round(48 * s))
    oy = h - int(round(36 * s))
    arm = int(round(32 * s))
    zx = int(round(18 * s))
    zy = int(round(14 * s))

    overlay = canvas.copy()
    thick = max(1, int(round(2.0 * s)))
    fscale = 0.44 * s
    fthick = max(1, int(round(1.3 * s)))
    font = cv2.FONT_HERSHEY_SIMPLEX

    axes = (
        ((ox - zx, oy + zy), (96, 172, 244, 255), 'Z', (ox - zx - int(round(15 * s)), oy + zy + int(round(5 * s)))),
        ((ox + arm, oy), (228, 94, 94, 255), 'X', (ox + arm + int(round(6 * s)), oy + int(round(5 * s)))),
        ((ox, oy - arm), (102, 208, 120, 255), 'Y', (ox - int(round(5 * s)), oy - arm - int(round(7 * s)))),
    )
    # 先画微暗底衬增强可读性，再画 RGB 箭头与字母
    bg_stroke = (20, 22, 27, 255)
    for tip, _, label, lpos in axes:
        cv2.arrowedLine(overlay, (ox, oy), tip, bg_stroke, thick + 2, cv2.LINE_AA, tipLength=0.28)
        cv2.putText(overlay, label, lpos, font, fscale, bg_stroke, fthick + 2, cv2.LINE_AA)
    for tip, col, label, lpos in axes:
        cv2.arrowedLine(overlay, (ox, oy), tip, col, thick, cv2.LINE_AA, tipLength=0.28)
        cv2.putText(overlay, label, lpos, font, fscale, col, fthick, cv2.LINE_AA)
    cv2.circle(overlay, (ox, oy), max(2, int(round(2.5 * s))), (210, 214, 222, 255), -1, cv2.LINE_AA)
    cv2.addWeighted(overlay, 0.88, canvas, 0.12, 0.0, dst=canvas)


def render_frame(doc, *, width=1200, height=420, cache=None, sprites_by_id=None):
    """计算未选中的预览和各行命中区域。面板只保留上一帧的行缓存。"""
    canvas = np.empty((height, width, 4), dtype=np.uint8)
    canvas[:] = BG_COLOR
    cv2.rectangle(canvas, (0, 0), (width - 1, height - 1), BORDER_FRAME, 2)

    built_lines = geometry.build_document(doc, cache=cache)
    stamp = catalog._manifest_stamp(cache)
    next_cache = {}
    sprites = []
    for bl in built_lines:
        # doc 是工作线程独占的快照，不能缓存面板中可编辑的行对象。
        key = (stamp, bl.line, bl.match_scale, doc.height_cm)
        old = (sprites_by_id or {}).get(bl.line_id)
        if old and old[0] == key and not any(w.texture_source == 'local' for w in bl.line.words):
            sprite = old[1]
        else:
            atlases = {(bl.line_id, bw.word_id): texture.compose_word_atlas(bw, cache=cache, max_density=1)
                       for bw in bl.words}
            sprite = _render_line_sprite(bl, atlases, cache=cache)
        next_cache[bl.line_id] = (key, sprite)
        sp, (ox, oy) = sprite
        if sp is not None:
            sprites.append((bl, sp, ox, oy))
    if not sprites:
        _draw_axis_gizmo(canvas)
        return canvas, {}, next_cache

    # 直接投影 geometry.build_document() 的真实三维世界中心，统一行堆叠、显式 row、弧形留白、matchWidth 与偏移
    unit_cm = max(1e-4, float(doc.height_cm) / geometry.BASE_UNIT_HEIGHT)
    px_per_cm = 3.0 / unit_cm
    placed = []
    for bl, sp, dcx, dcy in sprites:
        sh, sw = sp.shape[:2]
        cx_cm, cy_cm, cz_cm = bl.center_3d_t_cm
        tilt = math.radians(_view_tilt(bl.line_rotation_deg[0]))
        cx = cx_cm * px_per_cm + dcx
        cy_proj = cy_cm * math.cos(tilt) + cz_cm * math.sin(tilt)
        cy = -cy_proj * px_per_cm + dcy
        placed.append((bl, sp, cx, cy, sw, sh, cz_cm))

    x0_all = min(cx - sw * 0.5 for _, _, cx, _, sw, _, _ in placed)
    x1_all = max(cx + sw * 0.5 for _, _, cx, _, sw, _, _ in placed)
    y0_all = min(cy - sh * 0.5 for _, _, _, cy, _, sh, _ in placed)
    y1_all = max(cy + sh * 0.5 for _, _, _, cy, _, sh, _ in placed)

    pad = max(16.0, min(width, height) * 0.065)
    fit = min(
        (width - 2 * pad) / max(1.0, x1_all - x0_all),
        (height - 2 * pad) / max(1.0, y1_all - y0_all),
        1.25,
    )
    mid_x = (x0_all + x1_all) * 0.5
    mid_y = (y0_all + y1_all) * 0.5

    draw_order = sorted(range(len(placed)), key=lambda i: (placed[i][6], i))
    regions = {}
    for i in draw_order:
        bl, sp, cx, cy, sw, sh, _ = placed[i]
        dw = max(2, int(round(sw * fit)))
        dh = max(2, int(round(sh * fit)))
        resized = _resize_rgba_smooth(sp, dw, dh)
        dx = int(round(width * 0.5 + (cx - mid_x) * fit - dw * 0.5))
        dy = int(round(height * 0.5 + (cy - mid_y) * fit - dh * 0.5))
        _alpha_blit(canvas, resized, dx, dy)
        regions[bl.line_id] = (dx, dy, resized[..., 3].copy())
    _draw_axis_gizmo(canvas)
    return canvas, regions, next_cache


def hit_line(regions, x, y):
    for lid in reversed(regions):
        dx, dy, alpha = regions[lid]
        if 0 <= x - dx < alpha.shape[1] and 0 <= y - dy < alpha.shape[0] and alpha[y - dy, x - dx] > 32:
            return lid


def highlight(canvas, regions, selected_line_id):
    if selected_line_id in regions:
        height, width = canvas.shape[:2]
        rx0, ry0, alpha = regions[selected_line_id]
        rx1, ry1 = rx0 + alpha.shape[1], ry0 + alpha.shape[0]
        rx0, ry0 = max(4, rx0 - 6), max(4, ry0 - 5)
        rx1, ry1 = min(width - 5, rx1 + 6), min(height - 5, ry1 + 5)
        overlay = canvas.copy()
        thick = 2 if width >= 900 else 1
        cv2.rectangle(overlay, (rx0, ry0), (rx1, ry1), (*SELECT_LINE_COLOR[:3], 255), thick, cv2.LINE_AA)
        a = SELECT_LINE_COLOR[3] / 255.0
        return cv2.addWeighted(canvas, 1.0 - a, overlay, a, 0)
    return canvas


def render_preview(doc, *, width=1200, height=420, selected_line_id=None, cache=None):
    canvas, regions, _ = render_frame(doc, width=width, height=height, cache=cache)
    return highlight(canvas, regions, selected_line_id)
