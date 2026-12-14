"""使用 Pillow 生成实时渲染画幅、全景投影与 3D 拼接示意图（纯 Python，不依赖 Unreal）。"""
import io
import math
from pathlib import Path

from . import schema

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except Exception:
    HAS_PIL = False

# 配色表（深色 UE 风格）
BG = (20, 22, 27, 255)
GRID_DOT = (42, 46, 56, 255)
HEADER_BG = (28, 31, 39, 255)
FOOTER_BG = (25, 28, 35, 255)
BORDER_SUBTLE = (56, 62, 76, 255)
FRAME_BG = (30, 35, 46, 255)
FRAME_OUTSIDE = (14, 15, 19, 255)
EYE_L_FILL = (28, 46, 66, 255)
EYE_R_FILL = (56, 38, 34, 255)
EYE_L_BORDER = (72, 168, 255, 255)
EYE_R_BORDER = (255, 148, 86, 255)
MONO_BORDER = (102, 186, 255, 255)
GRID_LINE = (82, 102, 130, 180)
HORIZON_LINE = (130, 185, 240, 210)
CUBE_FACE_LINE = (118, 214, 168, 220)
POLE_CAP_FILL = (152, 118, 232, 95)
POLE_BAND_FILL = (152, 118, 232, 45)
POLE_LINE = (182, 148, 255, 220)
TEXT_MAIN = (232, 236, 244, 255)
TEXT_MUTED = (154, 164, 182, 255)
BADGE_HDR = (245, 178, 66, 255)
BADGE_BLUE = (72, 168, 255, 255)
BADGE_CYAN = (78, 206, 176, 255)
BADGE_ERR = (255, 108, 98, 255)

_FONT_CACHE = {}


def _get_font(size):
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    candidates = (
        r'C:\Windows\Fonts\msyh.ttc',
        r'C:\Windows\Fonts\msyhbd.ttc',
        r'C:\Windows\Fonts\simhei.ttf',
        r'C:\Windows\Fonts\segoeui.ttf',
        '/System/Library/Fonts/PingFang.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    )
    font = None
    for path in candidates:
        if Path(path).is_file():
            try:
                font = ImageFont.truetype(path, size)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[size] = font
    return font


def _gcd(a, b):
    a, b = max(1, int(a)), max(1, int(b))
    return math.gcd(a, b)


def _aspect_text(w, h):
    w, h = max(1, int(w)), max(1, int(h))
    g = _gcd(w, h)
    rw, rh = w // g, h // g
    if rw <= 32 and rh <= 32:
        return f'{rw}:{rh}'
    return f'{w / h:.2f}:1'


def capture_info(s, *, kind='animation'):
    tr, join = schema.i18n, schema.join_text
    if kind == 'hdr':
        return 'SDR + HDR (PQ) → Ultra HDR JPG', 'ok'
    if s.get('vr') != 1:
        if s.get('stereo'):
            return f"IPD {s['pano_eye_separation']:g} cm", 'ok'
        return _aspect_text(int(s['width']), int(s['height'])), 'ok'
    stereo = s.get('stereo') == 1
    ipd = f"  ·  IPD {s.get('pano_eye_separation', 6.4):g} cm" if stereo else ''
    if s.get('pano_layout') == 'cubemap':
        info = schema.estimate_cubemap_face(s)
        if info['error']:
            return tr('单面尺寸超限', 'Face size exceeds limit'), 'error'
        base, front = info['face_px'], info['front_px']
        size = join(tr('单面', 'Face'), f' {base}²', sep='')
        if front != base:
            cost = ((front / base)**2 - 1) / info['faces_per_eye']
            size = join(tr('正面', 'Front'), f' {front}²  ·  ', tr('其余', 'Others'),
                        f' {base}²  ·  +{cost:.0%}', sep='')
        count = tr('{n} 面', '{n} faces').format(n=info['total_faces'])
        return join(count, size, f"{s.get('pano_face_fov', 96):g}°{ipd}", sep='  ·  '), 'warn' if info['warn'] else 'ok'
    h, v = s['pano_h_steps'], s['pano_v_steps']
    pole = stereo and s.get('pano_pole_merge')
    caps = tr('  ·  极点合并', '  ·  Pole merge') if pole else ''
    return join(f'{h} × {v}', caps, ipd, sep=''), 'ok'


def _draw_eye_content(draw, box, s, eye_tag, border_color, fill_color):
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    vmode = schema.view_mode_of(s)
    proj = str(s.get('pano_projection', 'equirect360'))
    layout = str(s.get('pano_layout', 'cubemap'))
    is_pano = int(s.get('vr', 0)) == 1

    draw.rectangle(box, fill=fill_color, outline=border_color, width=4)

    if not is_pano:
        # 平面三分构图网格 + 中心准星
        for t in (1 / 3, 2 / 3):
            gx = int(x0 + bw * t)
            gy = int(y0 + bh * t)
            draw.line((gx, y0 + 2, gx, y1 - 2), fill=GRID_LINE, width=2)
            draw.line((x0 + 2, gy, x1 - 2, gy), fill=GRID_LINE, width=2)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        arm = max(5, min(bw, bh) // 12)
        draw.line((cx - arm, cy, cx + arm, cy), fill=HORIZON_LINE, width=2)
        draw.line((cx, cy - arm, cx, cy + arm), fill=HORIZON_LINE, width=2)
        if eye_tag == 'A':
            # 红青立体双偏框示意
            draw.rectangle((x0 + 4, y0 + 4, x1 - 7, y1 - 4), outline=(255, 86, 86, 200), width=2)
            draw.rectangle((x0 + 7, y0 + 4, x1 - 4, y1 - 4), outline=(72, 224, 240, 200), width=2)
    elif proj in ('fisheye_equidistant', 'fisheye_equisolid', 'mirror_ball'):
        # 圆形鱼眼 / 镜面球：暗色外部 + 亮色内切圆 + 同心等角圈
        draw.rectangle((x0 + 2, y0 + 2, x1 - 2, y1 - 2), fill=FRAME_OUTSIDE)
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        rad = min(bw, bh) * 0.47
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=fill_color, outline=border_color, width=4)
        for frac in (0.33, 0.66):
            r = rad * frac
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=GRID_LINE, width=2)
        draw.line((cx - rad, cy, cx + rad, cy), fill=HORIZON_LINE, width=2)
        draw.line((cx, cy - rad, cx, cy + rad), fill=GRID_LINE, width=2)
    else:
        # 球面经纬网格（360 / VR180 / 自定义 / 柱面 / EAC）
        is_180 = (proj == 'equirect180')
        # 极点合并高亮带（ODS 立体）
        if int(s.get('stereo', 0)) == 1 and layout == 'pane_grid' and bool(s.get('pano_pole_merge', False)):
            ps = max(0.0, min(89.0, float(s.get('pano_pole_start', 50.0))))
            pe = max(ps + 0.5, min(90.0, float(s.get('pano_pole_end', 75.0))))
            y_start_top = int(y0 + bh * (90.0 - ps) / 180.0)
            y_end_top = int(y0 + bh * (90.0 - pe) / 180.0)
            y_start_bot = int(y0 + bh * (90.0 + ps) / 180.0)
            y_end_bot = int(y0 + bh * (90.0 + pe) / 180.0)
            # 过渡带 + 严格零眼距 Cap 带
            draw.rectangle((x0 + 2, y0 + 2, x1 - 2, max(y0 + 3, y_end_top)), fill=POLE_CAP_FILL)
            draw.rectangle((x0 + 2, max(y0 + 3, y_end_top), x1 - 2, max(y0 + 3, y_start_top)), fill=POLE_BAND_FILL)
            draw.rectangle((x0 + 2, min(y1 - 3, y_end_bot), x1 - 2, y1 - 2), fill=POLE_CAP_FILL)
            draw.rectangle((x0 + 2, min(y1 - 3, y_start_bot), x1 - 2, min(y1 - 3, y_end_bot)), fill=POLE_BAND_FILL)
            draw.line((x0 + 2, y_end_top, x1 - 2, y_end_top), fill=POLE_LINE, width=2)
            draw.line((x0 + 2, y_end_bot, x1 - 2, y_end_bot), fill=POLE_LINE, width=2)

        # 经线与纬线
        v_divs = 4 if is_180 else 8 if proj == 'equirect360' else 4
        for i in range(1, v_divs):
            gx = int(x0 + bw * i / v_divs)
            draw.line((gx, y0 + 2, gx, y1 - 2), fill=GRID_LINE, width=2)
        for frac in (0.25, 0.5, 0.75):
            gy = int(y0 + bh * frac)
            draw.line((x0 + 2, gy, x1 - 2, gy), fill=HORIZON_LINE if frac == 0.5 else GRID_LINE, width=2)

        # Cubemap 面板交界曲线示意（画正前面 90° 与上下顶底边界弧线）
        if layout == 'cubemap' and proj in ('equirect360', 'equirect180'):
            lon_span = 180.0 if is_180 else 360.0
            lon_min = -90.0 if is_180 else -180.0
            # 画 45° / -45° / ±135° 垂直面界线及上下纬度边界 atan(max(|cos|,|sin|))
            for bound_lon in (-135.0, -45.0, 45.0, 135.0):
                if lon_min < bound_lon < lon_min + lon_span:
                    fx = int(x0 + bw * (bound_lon - lon_min) / lon_span)
                    y_top_45 = int(y0 + bh * (90.0 - 35.26) / 180.0)
                    y_bot_45 = int(y0 + bh * (90.0 + 35.26) / 180.0)
                    draw.line((fx, y_top_45, fx, y_bot_45), fill=CUBE_FACE_LINE, width=2)
            pts_up, pts_dn = [], []
            steps = max(24, bw // 4)
            for k in range(steps + 1):
                u = k / steps
                lon = math.radians(lon_min + u * lon_span)
                lat_deg = math.degrees(math.atan(max(abs(math.cos(lon)), abs(math.sin(lon)))))
                px = x0 + u * bw
                pts_up.append((px, y0 + bh * (90.0 - lat_deg) / 180.0))
                pts_dn.append((px, y0 + bh * (90.0 + lat_deg) / 180.0))
            if is_180:
                front = [(x, y) for x, y in pts_up if x0 + bw / 4 <= x <= x0 + 3 * bw / 4]
                bottom = [(x, y0 + y1 - y) for x, y in reversed(front)]
                draw.polygon(front + bottom, fill=tuple(min(255, c + 17) for c in fill_color))
                cx, cy = x0 + bw // 2, y0 + bh // 2
                draw.line((cx - 11, cy, cx + 11, cy), fill=TEXT_MAIN, width=2)
                draw.line((cx, cy - 11, cx, cy + 11), fill=TEXT_MAIN, width=2)
            draw.line(pts_up, fill=CUBE_FACE_LINE, width=2)
            draw.line(pts_dn, fill=CUBE_FACE_LINE, width=2)

    # 角落眼标（L / R / 2D）
    if eye_tag:
        font_tag = _get_font(26)
        tag_text = {'L': 'L', 'R': 'R', 'A': 'L+R', 'M': _aspect_text(s.get('width', 1920), s.get('height', 1080))}.get(eye_tag, eye_tag)
        tb = draw.textbbox((0, 0), tag_text, font=font_tag)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x, pad_y = 11, 7
        px0, py0 = x0 + 12, y0 + 12
        if px0 + tw + pad_x * 2 < x1 - 4 and py0 + th + pad_y * 2 < y1 - 4:
            draw.rounded_rectangle((px0, py0, px0 + tw + pad_x * 2, py0 + th + pad_y * 2),
                                   radius=4, fill=(16, 18, 24, 210), outline=border_color, width=2)
            draw.text((px0 + pad_x - tb[0], py0 + pad_y - tb[1]), tag_text, fill=TEXT_MAIN, font=font_tag)


def render_diagram_image(s, width=640, height=340, *, kind='animation'):
    """返回渲染好的 Pillow RGBA Image；缺失 Pillow 时返回 None。"""
    if not HAS_PIL:
        return None
    if kind == 'hdr':
        s = dict(s, vr=0, stereo=0)
    img = Image.new('RGBA', (width, height), BG)
    draw = ImageDraw.Draw(img, 'RGBA')

    w = max(2, int(s.get('width', 1920)))
    h = max(2, int(s.get('height', 1080)))
    vmode = schema.view_mode_of(s)
    stereo = int(s.get('stereo', 0)) == 1
    sfmt = int(s.get('stereo_format', 0))
    stage_x0, stage_y0 = 18, 12
    stage_x1, stage_y1 = width - 18, height - 12
    stage_w, stage_h = stage_x1 - stage_x0, stage_y1 - stage_y0
    aspect = w / h

    def fit_rect(target_aspect, max_w, max_h):
        if max_w / max_h >= target_aspect:
            rh = max_h
            rw = rh * target_aspect
        else:
            rw = max_w
            rh = rw / target_aspect
        return max(24, int(round(rw))), max(24, int(round(rh)))

    if not stereo:
        rw, rh = fit_rect(aspect, stage_w, stage_h)
        cx, cy = (stage_x0 + stage_x1) // 2, (stage_y0 + stage_y1) // 2
        _draw_eye_content(draw, (cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2),
                          s, 'M', MONO_BORDER, FRAME_BG)
    elif sfmt == 0:
        # 两组独立 L / R 卡片
        gap = 18
        rw, rh = fit_rect(aspect, (stage_w - gap) // 2, stage_h)
        total_w = rw * 2 + gap
        sx = (stage_x0 + stage_x1 - total_w) // 2
        sy = (stage_y0 + stage_y1 - rh) // 2
        _draw_eye_content(draw, (sx, sy, sx + rw, sy + rh), s, 'L', EYE_L_BORDER, EYE_L_FILL)
        _draw_eye_content(draw, (sx + rw + gap, sy, sx + rw * 2 + gap, sy + rh), s, 'R', EYE_R_BORDER, EYE_R_FILL)
    elif sfmt == 1:
        # 左右并排 SBS（一张 2W×H 大图）
        rw, rh = fit_rect(aspect * 2.0, stage_w, stage_h)
        half = rw // 2
        sx = (stage_x0 + stage_x1 - half * 2) // 2
        sy = (stage_y0 + stage_y1 - rh) // 2
        _draw_eye_content(draw, (sx, sy, sx + half, sy + rh), s, 'L', EYE_L_BORDER, EYE_L_FILL)
        _draw_eye_content(draw, (sx + half, sy, sx + half * 2, sy + rh), s, 'R', EYE_R_BORDER, EYE_R_FILL)
        draw.rectangle((sx, sy, sx + half * 2, sy + rh), outline=TEXT_MAIN, width=1)
    elif sfmt == 2:
        # 上下并排 TB（一张 W×2H 大图）
        rw, rh = fit_rect(aspect * 0.5, stage_w, stage_h)
        half = rh // 2
        sx = (stage_x0 + stage_x1 - rw) // 2
        sy = (stage_y0 + stage_y1 - half * 2) // 2
        _draw_eye_content(draw, (sx, sy, sx + rw, sy + half), s, 'L', EYE_L_BORDER, EYE_L_FILL)
        _draw_eye_content(draw, (sx, sy + half, sx + rw, sy + half * 2), s, 'R', EYE_R_BORDER, EYE_R_FILL)
        draw.rectangle((sx, sy, sx + rw, sy + half * 2), outline=TEXT_MAIN, width=1)
    else:
        # 红青立体 Anaglyph
        rw, rh = fit_rect(aspect, stage_w, stage_h)
        cx, cy = (stage_x0 + stage_x1) // 2, (stage_y0 + stage_y1) // 2
        _draw_eye_content(draw, (cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2),
                          s, 'A', BADGE_CYAN, FRAME_BG)

    return img


def render_png_bytes(s, width=640, height=340, *, kind='animation'):
    img = render_diagram_image(s, width=width, height=height, kind=kind)
    if img is None:
        return None
    buf = io.BytesIO()
    img.save(buf, format='PNG', compress_level=1)
    return buf.getvalue()


def diagram_signature(s, *, kind='animation'):
    """Only geometry goes into the texture. Labels are native widgets."""
    size = (int(s['width']), int(s['height']))
    if kind == 'hdr':
        return size
    stereo = s.get('stereo') == 1
    pano = s.get('vr') == 1
    grid = pano and s.get('pano_layout') == 'pane_grid'
    poles = grid and stereo and s.get('pano_pole_merge')
    return (size, stereo, s.get('stereo_format') if stereo else None,
            s.get('pano_projection') if pano else None, grid,
            (s.get('pano_pole_start'), s.get('pano_pole_end')) if poles else None)
