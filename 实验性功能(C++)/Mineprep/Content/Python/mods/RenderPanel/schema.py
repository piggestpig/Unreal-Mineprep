"""RenderPanel 统一参数模型、画面模式映射、自动命名与持久化（纯 Python，不依赖 Unreal）。"""
from copy import deepcopy
import json
import math
import re
import sys
from pathlib import Path
from secrets import token_hex

from . import encoding

if 'unreal' in sys.modules:
    import unreal
    from mineprep import i18n

    def join_text(*parts, sep=' · '):
        """Preserve each FText's localization history when composing a label."""
        return unreal.Text(sep.join('{' + str(i) + '}' for i in range(len(parts)))).format(*parts)
else:
    def i18n(source, *texts, **languages):
        return source

    def join_text(*parts, sep=' · '):
        return sep.join(parts)

DEFAULT_GAME_MODE = '/Script/MovieRenderPipelineCore.MoviePipelineGameMode'

# 与旧蓝图控件保持完全一致的底层键 + 扩展的全景 / 超分 / Filmic HDR 键
LEGACY_KEYS = (
    'image_formats', 'width', 'height', 'custom_fps', 'fps_value',
    'spatial', 'temporal', 'warmup', 'warmup_type', 'color', 'hdr',
    'vr', 'stereo', 'stereo_format', 'audio', 'layers', 'video',
    'delete_source', 'codec', 'container', 'hardware', 'chroma',
    'image_transcode', 'quality', 'name', 'background_encode',
    'game_mode', 'actor_layers', 'data_layers', 'main_pass',
    'default_layer', 'dlss_mask', 'map', 'sequence', 'sequence_fallback',
)

WARMUP_KEYS = ('engine_warmup', 'render_warmup', 'render_warmup_frames', 'mrg_warmup', 'emulate_motion_blur')


def warmup_values(s):
    """Translate legacy panel values only when no backend-specific value was supplied."""
    n, mode = int(s.get('warmup', 40)), int(s.get('warmup_type', 1))
    defaults = (0 if mode == 1 else n, n if mode == 1 else int(mode == 2 and n > 0),
                mode == 2, n, mode == 1)
    return {key: s[key] if s.get(key) is not None else default
            for key, default in zip(WARMUP_KEYS, defaults)}


EXTENDED_DEFAULTS = {
    **dict.fromkeys(WARMUP_KEYS),
    'first_frame': 'keep',
    'pano_projection': 'equirect360',
    'pano_layout': 'cubemap',
    'pano_face_fov': 96.0,
    'pano_front_scale': 1.0,
    'pano_h_steps': 5,
    'pano_v_steps': 3,
    'pano_hfov': 0.0,
    'pano_vfov': 0.0,
    'pano_eye_separation': 6.4,
    'pano_convergence': 1000000000.0,
    'pano_pole_merge': False,
    'pano_pole_start': 50.0,
    'pano_pole_end': 75.0,
    'pano_lon_min': -180.0,
    'pano_lon_max': 180.0,
    'pano_lat_min': -90.0,
    'pano_lat_max': 90.0,
    'pano_fisheye_fov': 180.0,
    'pano_diagnostic': 'none',
    'upscaler': 'director',          # director | dlss | fsr | tsr_low_vram | tsr_native
    'upscaler_quality': 'quality',   # dlaa | quality | balanced | performance | ultra_performance
    'tsr_vram_opt': False,           # 显式开启 TSR 低显存控制台变量优化
    'color_mode': '',                # infer from legacy fields when unset
    'filmic_peak_nits': 1000.0,
    'filmic_paper_white': 203.0,
}

DEFAULT_SETTINGS = {
    'image_formats': 1,
    'width': 1920.0,
    'height': 1080.0,
    'custom_fps': 0,
    'fps_value': 60.0,
    'spatial': 1.0,
    'temporal': 1.0,
    'warmup': 40.0,
    'warmup_type': 1,
    'color': 0,
    'hdr': 0,
    'vr': 0,
    'stereo': 0,
    'stereo_format': 0,
    'audio': 0,
    'layers': 0,
    'video': 1,
    'background_encode': 1,
    'delete_source': 1,
    'codec': 1,
    'container': 'mp4',
    'hardware': 'auto',
    'chroma': '10bit420',
    'image_transcode': 'No',
    'quality': 2,
    'name': 'MC',
    'game_mode': DEFAULT_GAME_MODE,
    'actor_layers': [],
    'data_layers': [],
    'main_pass': False,
    'default_layer': False,
    'dlss_mask': 1,
    'map': '',
    'sequence': '',
    'sequence_fallback': '',
    **EXTENDED_DEFAULTS,
}

ALL_SETTING_KEYS = frozenset(DEFAULT_SETTINGS)

PROJECTION_OPTIONS = (
    ('equirect360', 'Equirectangular360'),
    ('equirect180', 'Equirectangular180'),
    ('equirect_custom', 'EquirectangularCustom'),
    ('fisheye_equidistant', 'FisheyeEquidistant'),
    ('fisheye_equisolid', 'FisheyeEquisolid'),
    ('eac_face', 'EquiangularCubemapFace'),
    ('cylindrical', 'CentralCylindrical'),
    ('mirror_ball', 'MirrorBall'),
)
PROJECTION_TO_CPP = dict(PROJECTION_OPTIONS)

LAYOUT_TO_CPP = {
    'pane_grid': 'PaneGrid',
    'cubemap': 'Cubemap',
}

DIAGNOSTIC_TO_CPP = {
    'none': 'None',
    'dominant_pane': 'DominantPane',
    'total_weight': 'TotalWeight',
    'seam_diff': 'SeamDifference',
}

UPSCALER_QUALITIES = (
    ('dlaa', 100.0),
    ('quality', 66.7),
    ('balanced', 58.0),
    ('performance', 50.0),
    ('ultra_performance', 33.3),
)
UPSCALER_QUALITY_FALLBACK_SP = dict(UPSCALER_QUALITIES)

# 常用分辨率快捷档
RESOLUTION_PRESETS = {
    '720p': (1280, 720),
    '1080p': (1920, 1080),
    '2k': (2560, 1440),
    '4k': (3840, 2160),
    'portrait': (1080, 1920),
    'vr180_4k': (2048, 2048),
    'vr180_8k': (4096, 4096),
    'vr360_4k': (4096, 2048),
    'vr360_8k': (8192, 4096),
}


def merge_main_panel(raw, previous):
    """Main panel owns shared fields. Keep detailed projection when the same mode is re-enabled."""
    s = normalize_settings(raw)
    for key in EXTENDED_DEFAULTS.keys() - set(WARMUP_KEYS):
        if key not in ('color_mode', 'pano_projection', 'pano_layout', 'pano_pole_merge') and key in previous:
            s[key] = previous[key]
    if previous.get('vr') == 1:
        s['last_panorama'] = {k: previous.get(k, DEFAULT_SETTINGS[k]) for k in ('pano_projection', 'pano_layout', 'pano_pole_merge', 'stereo')}
    elif 'last_panorama' in previous:
        s['last_panorama'] = previous['last_panorama']
    if s['vr'] == 1 and s.get('last_panorama', {}).get('stereo') == s['stereo']:
        s.update(s['last_panorama'])
    return s


def graph_steps(s):
    return max(8, int(s.get('pano_h_steps', 8))), max(3, int(s.get('pano_v_steps', 3)))


COLOR_MODES = {
    'srgb': (0, 0), 'filmic_hdr': (0, 1), 'ocio_hdr': (1, 1), 'acescg': (2, 0), 'linear': (3, 0),
}


def effective_color_mode(s):
    explicit = str(s.get('color_mode') or '').strip().lower()
    if explicit in COLOR_MODES:
        return explicit
    return {1: 'ocio_hdr', 2: 'acescg', 3: 'linear'}.get(int(s.get('color', 0)), 'srgb')


def apply_color_mode(s, mode):
    mode = str(mode or 'srgb').strip().lower()
    if mode not in COLOR_MODES:
        raise ValueError(f'Unknown color_mode: {mode}')
    s['color_mode'] = mode
    s['color'], s['hdr'] = COLOR_MODES[mode]
    return s


def view_mode_of(s):
    """将底层 vr / stereo / pano_projection / pano_layout 折叠为易理解的画面模式。"""
    vr = int(s.get('vr', 0))
    stereo = int(s.get('stereo', 0))
    if vr == 0 and stereo == 0:
        return 'flat_2d'
    if stereo == 1 and vr in (0, -1):
        return 'flat_3d'
    proj = str(s.get('pano_projection') or 'equirect360')
    if proj in ('fisheye_equidistant', 'fisheye_equisolid', 'equirect_custom', 'eac_face', 'cylindrical', 'mirror_ball'):
        return 'fisheye_custom'
    if stereo == 1:
        return 'vr180_stereo' if proj == 'equirect180' else 'pano360_stereo'
    return 'pano360_mono'


def apply_view_mode(s, mode):
    """切换高层画面模式时自动赋予最合理的默认 C++ 几何参数。"""
    if mode == 'flat_2d':
        s['vr'] = 0
        s['stereo'] = 0
    elif mode == 'flat_3d':
        s['vr'] = -1
        s['stereo'] = 1
        s['pano_layout'] = 'pane_grid'
        s['pano_pole_merge'] = False
    elif mode == 'pano360_mono':
        s['vr'] = 1
        s['stereo'] = 0
        s['pano_projection'] = 'equirect360'
        s['pano_layout'] = 'cubemap'
        s.setdefault('pano_face_fov', 96.0)
    elif mode == 'vr180_stereo':
        s['vr'] = 1
        s['stereo'] = 1
        s['pano_projection'] = 'equirect180'
        s['pano_layout'] = 'cubemap'
        s.setdefault('pano_face_fov', 96.0)
        s.setdefault('pano_eye_separation', 6.4)
    elif mode == 'pano360_stereo':
        s['vr'] = 1
        s['stereo'] = 1
        s['pano_projection'] = 'equirect360'
        s['pano_layout'] = 'pane_grid'
        if int(s.get('pano_h_steps', 5)) < 5:
            s['pano_h_steps'] = 5
        s['pano_v_steps'] = max(3, int(s.get('pano_v_steps', 3)))
        s['pano_hfov'] = float(s.get('pano_hfov', 0.0) or 120.0)
        s['pano_pole_merge'] = True
        s.setdefault('pano_eye_separation', 6.4)
    elif mode == 'fisheye_custom':
        s['vr'] = 1
        if s.get('pano_projection') in ('', 'equirect360', 'equirect180'):
            s['pano_projection'] = 'fisheye_equidistant'
        s['pano_layout'] = 'cubemap'
        s.setdefault('pano_face_fov', 96.0)
        s.setdefault('pano_fisheye_fov', 180.0)
    else:
        raise ValueError(f'Unknown view_mode: {mode}')
    return s


def normalize_settings(raw):
    """补全缺失的默认字段（保留旧 JSON 语义不破坏兼容）。"""
    s = deepcopy(DEFAULT_SETTINGS)
    has_pano_layout = 'pano_layout' in raw
    has_pano_proj = 'pano_projection' in raw
    s.update(deepcopy(raw))
    # 兼容旧 360 立体预设：未显式指定布局与投影时，沿用旧 PaneGrid ODS 行为
    if int(s.get('vr', 0)) == 1 and int(s.get('stereo', 0)) == 1 and not has_pano_layout and not has_pano_proj:
        s['pano_layout'] = 'pane_grid'
        s['pano_hfov'] = 120.0
    if not s.get('color_mode'):
        s['color_mode'] = effective_color_mode(s)
    if str(s.get('upscaler') or '').lower() == 'tsr_low_vram':
        s['tsr_vram_opt'] = True
    return s


# Cubemap 单面纹理尺寸保护：>4096 提示显存压力，>8192 直接拒绝提交防止触发 DX12 OOM / 超出 RHI 上限
WARN_CUBEMAP_FACE_PX = 4096
MAX_CUBEMAP_FACE_PX = 8192


def estimate_cubemap_face(s, *, max_face_px=MAX_CUBEMAP_FACE_PX, warn_face_px=WARN_CUBEMAP_FACE_PX):
    """按 C++ MoviePipelinePanoramicPass::GetPaneResolution 同口径估算 Cubemap 单面像素与可行跨度。"""
    vr = int(s.get('vr', 0))
    layout = str(s.get('pano_layout', 'cubemap'))
    if vr != 1 or layout != 'cubemap':
        return dict(applicable=False, faces_per_eye=0, total_faces=0, face_px=0,
                    max_face_px=max_face_px, warn_face_px=warn_face_px,
                    exceeds_limit=False, warn=False, min_lon_span_deg=0.0, min_lat_span_deg=0.0, error='')

    w = max(2, int(s.get('width', 1920)))
    h = max(2, int(s.get('height', 1080)))
    stereo = int(s.get('stereo', 0)) == 1
    eyes = 2 if stereo else 1
    proj = str(s.get('pano_projection', 'equirect360'))
    fov = max(90.0, min(130.0, float(s.get('pano_face_fov', 96.0))))
    tan_half = math.tan(math.radians(fov * 0.5))
    min_lon_span = 0.0
    min_lat_span = 0.0
    error = ''

    if proj == 'equirect180':
        faces_per_eye = 5
        central90 = max(w * (90.0 / 180.0), h * (90.0 / 180.0))
    elif proj == 'eac_face':
        faces_per_eye = 1
        central90 = float(max(w, h))
    elif proj in ('fisheye_equidistant', 'fisheye_equisolid'):
        ffov = max(10.0, min(360.0, float(s.get('pano_fisheye_fov', 180.0))))
        faces_per_eye = 1 if ffov < 90.0 else 5 if ffov < 250.5 else 6
        central90 = min(w, h) * (90.0 / ffov)
    elif proj in ('equirect_custom', 'cylindrical'):
        lon_min = float(s.get('pano_lon_min', -180.0))
        lon_max = float(s.get('pano_lon_max', 180.0))
        lat_min = float(s.get('pano_lat_min', -90.0))
        lat_max = float(s.get('pano_lat_max', 90.0))
        lon_span = lon_max - lon_min
        lat_span = lat_max - lat_min
        if lon_span <= 0.0 or lat_span <= 0.0:
            error = str(i18n('经度/纬度范围无效：上限必须大于下限'))
            return dict(applicable=True, faces_per_eye=6, total_faces=6 * eyes, face_px=max_face_px + 1,
                        max_face_px=max_face_px, warn_face_px=warn_face_px,
                        exceeds_limit=True, warn=True, min_lon_span_deg=0.0, min_lat_span_deg=0.0, error=error)
        faces_per_eye = 6
        central90 = max(w * (90.0 / lon_span), h * (90.0 / lat_span))
        min_lon_span = min(360.0, math.ceil((w * 90.0 * tan_half / max_face_px) * 10.0) / 10.0)
        min_lat_span = min(180.0, math.ceil((h * 90.0 * tan_half / max_face_px) * 10.0) / 10.0)
    else:
        faces_per_eye = 6
        central90 = max(w * (90.0 / 360.0), h * (90.0 / 180.0))

    face_px = max(64, int(math.ceil(central90 * tan_half)))
    scale = max(1., min(2., float(s.get('pano_front_scale', 1)))) if proj == 'equirect180' else 1.
    front_px = math.ceil(face_px * scale)
    exceeds = front_px > max_face_px
    warn = front_px > warn_face_px
    if exceeds:
        if proj in ('equirect_custom', 'cylindrical'):
            error = str(i18n(
                '当前经纬范围将请求 {face}×{face} 单面纹理（超过上限 {limit}）；'
                '请将经度跨度增至 ≥ {lon}°、纬度跨度增至 ≥ {lat}°，或降低输出分辨率。'
            ).format(face=face_px, limit=max_face_px, lon=f'{min_lon_span:g}', lat=f'{min_lat_span:g}'))
        else:
            error = str(i18n(
                '当前配置将请求 {face}×{face} 单面纹理（超过上限 {limit}），请降低输出分辨率或单面 FOV。'
            ).format(face=front_px, limit=max_face_px))
    return dict(applicable=True, faces_per_eye=faces_per_eye, total_faces=faces_per_eye * eyes,
                face_px=face_px, front_px=front_px, max_face_px=max_face_px, warn_face_px=warn_face_px,
                exceeds_limit=exceeds, warn=warn, min_lon_span_deg=min_lon_span,
                min_lat_span_deg=min_lat_span, error=error)


def capture_error(s, backend='MRQ'):
    if s.get('vr') != 1:
        return ''
    if s.get('pano_layout', 'pane_grid') == 'cubemap':
        return estimate_cubemap_face(s)['error']
    if backend == 'MRG':
        return ''
    proj = s.get('pano_projection', 'equirect360')
    span = 180 if proj == 'equirect180' else 360
    if proj in ('equirect_custom', 'cylindrical'):
        span = s.get('pano_lon_max', 180) - s.get('pano_lon_min', -180)
        if span <= 0 or s.get('pano_lat_max', 90) <= s.get('pano_lat_min', -90):
            return str(i18n('经纬度上限必须大于下限'))
    elif proj.startswith('fisheye'):
        span = max(10, min(360, s.get('pano_fisheye_fov', 180)))
    elif proj == 'eac_face':
        span = 90
    cols, rows = int(s.get('pano_h_steps', 5)), int(s.get('pano_v_steps', 3))
    hfov = float(s.get('pano_hfov', 120)) or (120 if cols == 4 and proj == 'equirect360' else 90)
    vfov = float(s.get('pano_vfov', 0)) or 90
    if not (0 < hfov < 180 and 0 < vfov < 180):
        return str(i18n('视场角须在 0° 与 180° 之间'))
    w = float(s['width']) * hfov / max(1, span)
    h = w * math.tan(math.radians(vfov / 2)) / math.tan(math.radians(hfov / 2))
    if max(w, h) > MAX_CUBEMAP_FACE_PX:
        return str(i18n('网格单面 {w}×{h} 超过 8192，请扩大经度范围或降低分辨率').format(w=math.ceil(w), h=math.ceil(h)))
    yaw_range = 360 if proj.startswith('fisheye') and span > 180 else span
    if cols * hfov <= yaw_range or rows < 3 or vfov <= max(70, 110 / (rows - 1)):
        return str(i18n('视角覆盖不足，请增加网格步数或视场角，垂直至少 3 步'))
    return ''


def job_error(s, backend, kind):
    if kind == 'hdr':
        return hdr_gainmap_unsupported_reason(s)
    if backend == 'MRG':
        reason = mrg_unsupported_reason(s, kind=kind)
        if reason:
            return reason
    return capture_error(s, backend)


def mrg_unsupported_reason(s, *, kind='animation'):
    """返回当前参数组合无法由 MRG 忠实执行的原因；空字符串表示 MRG 可用。"""
    if kind == 'hdr':
        return str(i18n('HDR JPG 增益图使用独立渲染路径，请在任务类型中选择并由系统自动调度'))
    if int(s.get('stereo', 0)) == 1:
        return str(i18n('MRG 不支持 3D 立体渲染，请使用 MRQ'))
    if int(s.get('layers', 0)) == 1:
        return str(i18n('MRG 不支持分层渲染，请使用 MRQ'))
    if effective_color_mode(s) == 'filmic_hdr':
        return str(i18n('MRG 动画路径不支持 Filmic HDR，请使用 MRQ'))
    if int(s.get('vr', 0)) == 1:
        proj = str(s.get('pano_projection') or 'equirect360')
        layout = str(s.get('pano_layout') or '')
        if proj != 'equirect360':
            return str(i18n('MRG 不支持鱼眼 / VR180 / 自定义投影，请使用 MRQ'))
        if layout == 'cubemap':
            return str(i18n('MRG 不支持 Cubemap 捕获布局，请使用 MRQ 或改选 PaneGrid'))
    up = str(s.get('upscaler') or 'director').strip().lower()
    if up not in ('', 'director'):
        return str(i18n('MRG 不支持显式超分档位（TSR / DLSS / FSR），请使用 MRQ 或改为默认（跟随导播台）'))
    if bool(s.get('tsr_vram_opt', False)):
        return str(i18n('MRG 不支持低显存 TSR 变量优化，请使用 MRQ 或关闭显存优化'))
    return ''


def hdr_gainmap_unsupported_reason(s):
    """HDR JPG 增益图目前仅支持普通平面 (2D)；返回拒绝原因或空字符串。"""
    if int(s.get('vr', 0)) != 0 or int(s.get('stereo', 0)) != 0:
        return str(i18n('HDR JPG 增益图目前仅支持普通平面 (2D)，不支持全景或 3D 立体'))
    return ''


def tsr_vram_cvars(s, *, includes_alpha=None):
    """返回低显存 TSR 优化开启时要注入的控制台变量字典（显式 DLSS/FSR 接管时不注入）。"""
    up = str(s.get('upscaler') or 'director').strip().lower()
    if up in ('dlss', 'fsr'):
        return {}
    if not (bool(s.get('tsr_vram_opt', False)) or up == 'tsr_low_vram'):
        return {}
    if includes_alpha is None:
        includes_alpha = (float(s.get('spatial', 1)) + float(s.get('temporal', 1))) >= 3.0
    cvars = {
        'r.TSR.History.ScreenPercentage': 100.0,
        'r.TSR.Resurrection': 0.0,
        'r.TSR.History.R11G11B10': 1.0,
    }
    if not includes_alpha:
        cvars['r.TSR.AlphaChannel'] = 0.0
    return cvars


def build_output_name(s, title, fps):
    """根据纯字典参数生成规范输出名，保留已有子目录前缀。"""
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(i18n('帧率必须是大于 0 的有限数值'))
    mode = effective_color_mode(s)
    suffix = {
        'srgb': '',
        'filmic_hdr': '_FilmicHDR',
        'ocio_hdr': '_HDR',
        'acescg': '_ACES',
        'linear': '_Linear',
    }[mode]
    vmode = view_mode_of(s)
    if vmode == 'vr180_stereo':
        suffix += '_VR180'
    elif vmode in ('pano360_mono', 'pano360_stereo'):
        suffix += '_360'
    elif vmode == 'fisheye_custom':
        proj = str(s.get('pano_projection', ''))
        suffix += '_Fisheye' if proj.startswith('fisheye') else '_Pano'
    if int(s.get('stereo', 0)) == 1:
        fmt_idx = max(0, min(3, int(s.get('stereo_format', 0))))
        suffix += ('_3D', '_3D(FSBS)', '_3D(FTB)', '_3D(Anaglyph)')[fmt_idx]
    stem = f"{title}_{int(s['width'])}x{int(s['height'])}_{fps:.6g}fps{suffix}"
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f{}]', '_', stem).rstrip(' .')
    folder = str(s.get('name', '')).replace('\\', '/').strip().rpartition('/')[0]
    result = f'{folder}/{stem}' if folder else stem
    encoding.output_name(result)
    return result


def summarize_settings(s, fps, kind='animation'):
    """生成围绕最终交付物的清晰摘要文本（用于主操作区独立摘要行与队列说明）。"""
    w, h = int(s['width']), int(s['height'])
    if kind == 'hdr':
        return join_text(f'{w}×{h}', i18n('平面 2D'), i18n('HDR JPG 增益图'))

    formats = '/'.join(label for bit, label in ((1, 'PNG'), (2, 'JPG'), (12, 'EXR')) if int(s.get('image_formats', 0)) & bit)
    if kind == 'animation' and int(s.get('video', 0)) == 1:
        formats = encoding.CODECS[int(s.get('codec', 0))] + ' ' + str(s.get('container', 'mp4')).upper()
    elif not formats:
        formats = 'EXR' if effective_color_mode(s) == 'filmic_hdr' else 'PNG'

    stereo = int(s.get('stereo', 0)) == 1
    sfmt = max(0, min(3, int(s.get('stereo_format', 0))))
    if stereo:
        if sfmt == 0:
            size_part = join_text(i18n('每眼'), f'{w}×{h}', sep=' ')
            stereo_part = i18n('独立 L/R')
        elif sfmt == 1:
            size_part = join_text(i18n('每眼'), f'{w}×{h} ({w * 2}×{h})', sep=' ')
            stereo_part = i18n('左右 SBS')
        elif sfmt == 2:
            size_part = join_text(i18n('每眼'), f'{w}×{h} ({w}×{h * 2})', sep=' ')
            stereo_part = i18n('上下 TB')
        else:
            size_part = f"{w}×{h}"
            stereo_part = i18n('红青立体')
    else:
        size_part = f"{w}×{h}"
        stereo_part = ''

    parts = [size_part]
    if kind == 'animation':
        parts.append(f"{fps:g} fps")
    if stereo_part:
        parts.append(stereo_part)

    vmode = view_mode_of(s)
    vlabel = {
        'flat_2d': '',
        'flat_3d': i18n('平面 3D'),
        'pano360_mono': '360°',
        'vr180_stereo': 'VR180',
        'pano360_stereo': '360° ODS' if s.get('pano_layout') == 'pane_grid' else '360° Cubemap',
        'fisheye_custom': i18n('鱼眼/全景'),
    }[vmode]
    if vlabel:
        parts.append(vlabel)

    cmode = effective_color_mode(s)
    if cmode == 'filmic_hdr':
        parts.append('Filmic HDR')
    elif cmode == 'ocio_hdr':
        parts.append('HDR')
    elif cmode == 'acescg':
        parts.append('ACEScg')
    elif cmode == 'linear':
        parts.append('Linear')

    up = str(s.get('upscaler', 'director')).strip().lower()
    if up == 'dlss':
        parts.append('DLSS')
    elif up == 'fsr':
        parts.append('FSR')
    elif up in ('tsr_low_vram', 'tsr_native'):
        parts.append('TSR')
    if up not in ('dlss', 'fsr') and (bool(s.get('tsr_vram_opt', False)) or up == 'tsr_low_vram'):
        parts.append(i18n('低显存'))

    parts.append(formats)
    return join_text(*parts)


def load_last_settings(project_dir):
    path = Path(project_dir) / 'Saved/Mineprep/RenderPanel/last_settings.json'
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(data, dict) and isinstance(data.get('settings'), dict):
            return data
    except (OSError, ValueError):
        return None
    return None


def save_last_settings(project_dir, settings, *, kind='animation', backend='MRQ'):
    path = Path(project_dir) / 'Saved/Mineprep/RenderPanel/last_settings.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(schema_version=1, kind=kind, backend=backend, settings=deepcopy(settings))
    tmp = path.with_name(path.name + '.' + token_hex(4) + '.tmp')
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
