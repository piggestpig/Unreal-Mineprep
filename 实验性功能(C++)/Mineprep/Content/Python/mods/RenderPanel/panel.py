"""双栏原生渲染工作台：左栏管理任务与分组参数，右栏常驻渲染队列与执行控制。"""
from copy import deepcopy
from pathlib import Path

import mineprep
import unreal
from mineprep import i18n

from . import batch, gpu, hdr, ops, render_cache
from .presets import STATES, name_text

try:
    from . import preview_diagram
except Exception:
    preview_diagram = None

schema = ops.schema
join_text = schema.join_text

# 主按钮蓝色对齐 Mineprep 蓝图面板风格，直接写入 widget_style 避免背景色相乘发灰过亮
ACCENT_BLUE = (
    unreal.LinearColor(0.010, 0.082, 0.148, 0.96),
    unreal.LinearColor(0.020, 0.142, 0.245, 1.0),
    unreal.LinearColor(0.006, 0.052, 0.098, 1.0),
)
ACCENT_EDIT = (
    unreal.LinearColor(0.20, 0.10, 0.012, 0.96),
    unreal.LinearColor(0.30, 0.15, 0.022, 1.0),
    unreal.LinearColor(0.13, 0.065, 0.006, 1.0),
)
CARD_BG = unreal.LinearColor(0.023, 0.023, 0.023, 0.9)
CVAR_BG = unreal.LinearColor(0.02, 0.02, 0.03, 0.85)
BANNER_BG = unreal.LinearColor(0.24, 0.16, 0.04, 0.85)
DIVIDER_BG = unreal.LinearColor(0.15, 0.15, 0.15, 1.0)
MUTED = unreal.LinearColor(0.65, 0.65, 0.65, 1.0)
CVAR_COLOR = unreal.LinearColor(0.55, 0.82, 0.95, 1.0)
WARN = unreal.LinearColor(1.0, 0.65, 0.38, 1.0)


def _apply_button_colors(btn, palette):
    normal, hovered, pressed = palette
    style = btn.get_editor_property('widget_style')
    style.normal.tint_color.specified_color = normal
    style.hovered.tint_color.specified_color = hovered
    style.pressed.tint_color.specified_color = pressed
    btn.set_style(style)

KINDS = {
    'animation': i18n('动画', 'Animation'),
    'still': i18n('静帧', 'Still'),
    'hdr': i18n('HDR JPG', 'HDR JPG'),
}

RES_LABELS = {
    'custom': i18n('自定义', 'Custom'),
    '720p': '720p',
    '1080p': '1080p',
    '2k': '2K',
    '4k': '4K',
    'portrait': i18n('竖屏 9:16', 'Portrait 9:16'),
    'vr180_4k': 'VR180 4K',
    'vr180_8k': 'VR180 8K',
    'vr360_4k': 'VR360 4K',
    'vr360_8k': 'VR360 8K',
}

FIRST_FRAME = {
    'keep': i18n('保留原帧', 'Keep original'),
    'replace': i18n('用第二帧替换', 'Replace with second frame'),
    'skip': i18n('跳过首帧', 'Skip first frame'),
}

STEREO_FORMATS = {
    '0': i18n('左右眼分开输出', 'Separate (L/R)'),
    '1': i18n('左右并排 (SBS)', 'Side by Side (SBS)'),
    '2': i18n('上下并排 (TB)', 'Top / Bottom (TB)'),
    '3': i18n('红青立体 (Anaglyph)', 'Anaglyph (Red-Cyan)'),
}

PANO_PROJECTIONS = {
    'fisheye_equidistant': i18n('等距鱼眼 (Equidistant)', 'Fisheye Equidistant'),
    'fisheye_equisolid': i18n('等积鱼眼 (Equisolid)', 'Fisheye Equisolid'),
    'equirect_custom': i18n('自定义经纬裁切 (ERP)', 'Custom Equirectangular'),
    'eac_face': i18n('等角立方体单面 (EAC)', 'Equiangular Cubemap Face'),
    'cylindrical': i18n('中心柱面 (Cylindrical)', 'Central Cylindrical'),
    'mirror_ball': i18n('镜面球 (Mirror Ball)', 'Mirror Ball'),
}

CODEC_OPTIONS = {str(i): name for i, name in enumerate(ops.encoding.CODECS)}
CONTAINER_OPTIONS = {ext: ext.upper() for ext in ('mp4', 'mov', 'mkv', 'avi', 'webm')}
HARDWARE_OPTIONS = {
    'auto': i18n('自动', 'Auto'),
    '0': i18n('CPU 软件编码', 'CPU'),
    **{str(i): name for i, name in enumerate(gpu.LABELS) if i},
}
CHROMA_OPTIONS = {
    '8bit420': '8-bit 4:2:0',
    '8bit422': '8-bit 4:2:2',
    '8bit444': '8-bit 4:4:4',
    '10bit420': '10-bit 4:2:0',
    '10bit422': '10-bit 4:2:2',
    '10bit444': '10-bit 4:4:4',
    '12bit420': '12-bit 4:2:0',
}
QUALITY_OPTIONS = {
    '0': i18n('低', 'Low'),
    '1': i18n('中', 'Medium'),
    '2': i18n('高', 'High'),
    '3': i18n('极高', 'Ultra'),
}
IMAGE_TRANSCODE_OPTIONS = {
    'No': i18n('不转码', 'None'),
    'png': 'PNG (16-bit)',
    'avif': 'AVIF',
    'webp': 'WebP',
    'jxl': 'JPEG XL (JXL)',
    'gif': 'GIF',
}
GAME_MODE_PRESETS = {
    '/Script/MovieRenderPipelineCore.MoviePipelineGameMode': 'MoviePipelineGameMode',
    '/Game/Mineprep/Render/快速预览渲染模式.快速预览渲染模式_C': i18n('快速预览渲染模式', 'Quick Preview GameMode'),
    '': i18n('不覆写（跟随关卡）', 'None (Level Default)'),
}


class RenderPanelHDRSettings(mineprep.PropertyGroup):
    _autosave_ = True
    SDRQuality: str = '100'
    Quality: str = '98'


class RenderTaskSettings(mineprep.PropertyGroup):
    Sequence: unreal.LevelSequence = (unreal.load_asset(ops._TEMP_SEQUENCE), {'DisplayThumbnail': False})
    Output: str = ''
    Frame: int = 0


class RenderPanel(mineprep.Mod):
    _unique_ = True
    _label_ = i18n('渲染输出面板', 'Render Output Panel')
    _menu_ = 'modules'

    def __init__(self, context=None):
        self.hdr_settings = RenderPanelHDRSettings()
        self.queue_settings = batch.RenderPanelQueueSettings()
        self.task_settings = RenderTaskSettings()
        self._caps = ops.capabilities()
        self._source, self._source_kind = 'current', 'animation'
        self._editing_queue_id = None
        self._snapshot, self._message = None, ''
        self._syncing = False
        self._sections = {}
        self._preview_tex = None
        self._preview_sig = None
        self._cache_busy = False
        self._gpu_key = None
        self._gpu_probe = None
        try:
            self.store = batch.get_store()
        except Exception as exc:
            self.store, self._message = None, str(exc)
        super().__init__(context)
        batch._panels.add(self)
        if self.store is not None:
            try:
                self._init_initial_settings()
            except Exception as exc:
                self._message = str(exc)
        self.refresh_queue()

    def destruct(self):
        self._gpu_probe = None
        self._draw_preview.cancel()
        if self._save_later.pending:
            self._save_later.cancel()
            self._persist_last()
        batch._panels.discard(self)

    @classmethod
    def unregister(cls):
        if ops._batch_owner is not None or ops._active is not None or ops._background:
            raise RuntimeError(i18n('RenderPanel 任务正在运行，请先结束批次再重载；当前任务仍会继续'))
        super().unregister()

    # ------------------------------------------------------------------
    # 能力过滤后的选项构造（缺 C++ 或 DLSS/FSR 时自动屏蔽不可用项）
    # ------------------------------------------------------------------
    def _color_options(self):
        opts = {'srgb': i18n('普通 (sRGB)', 'Standard (sRGB)')}
        if self._caps.get('filmic_hdr'):
            opts['filmic_hdr'] = 'HDR (Filmic, Rec.2100 PQ)'
        opts['ocio_hdr'] = 'HDR (ACES, Rec.2100 PQ)'
        opts['linear'] = i18n('线性 (Linear)', 'Linear')
        opts['acescg'] = 'ACEScg'
        return opts

    def _view_mode_options(self):
        opts = {'flat_2d': i18n('普通平面 (2D)', 'Standard Flat (2D)')}
        if not self._caps.get('pano_pass'):
            return opts
        opts['flat_3d'] = i18n('平面 3D', 'Flat 3D')
        opts['pano360_mono'] = i18n('360° 单目全景', '360° Mono')
        if self._caps.get('pano_v2'):
            opts['vr180_stereo'] = i18n('VR180 立体', 'VR180 Stereo')
            opts['pano360_stereo'] = i18n('360° 立体 (ODS)', '360° Stereo (ODS)')
            opts['fisheye_custom'] = i18n('鱼眼 / 自定义投影', 'Fisheye / Custom')
        else:
            opts['pano360_stereo'] = i18n('360° 立体全景', '360° Stereo')
        return opts

    def _upscaler_tier_options(self):
        opts = {
            'director': i18n('默认（跟随导播台）', 'Default (Director)'),
            'tsr': 'TSR',
        }
        tier_labels = (
            ('dlaa', i18n('原生 (DLAA)', 'Native (DLAA)')),
            ('quality', i18n('质量 (66.7%)', 'Quality (66.7%)')),
            ('balanced', i18n('平衡 (58%)', 'Balanced (58%)')),
            ('performance', i18n('性能 (50%)', 'Performance (50%)')),
            ('ultra_performance', i18n('超级性能 (33.3%)', 'Ultra Performance (33.3%)')),
        )
        if self._caps.get('dlss'):
            for qk, label in tier_labels:
                opts[f'dlss:{qk}'] = join_text('DLSS', label, sep=' ')
        if self._caps.get('fsr'):
            tag = 'FSR 4' if self._caps.get('fsr4') else 'FSR 3'
            for qk, label in tier_labels:
                opts[f'fsr:{qk}'] = join_text(tag, label, sep=' ')
        return opts

    def _upscaler_tier_key_of(self, s):
        up = str(s.get('upscaler') or 'director').lower()
        qk = str(s.get('upscaler_quality') or 'quality').lower()
        if up in ('tsr_native', 'tsr_low_vram'):
            return 'tsr'
        if up in ('dlss', 'fsr'):
            return f'{up}:{qk}'
        return 'director'

    # ------------------------------------------------------------------
    # 布局构建
    # ------------------------------------------------------------------
    def _section(self, parent, key, title, *, expanded=True):
        card = parent.border(color=CARD_BG, padding=(0, 3), clip=True)
        col = card.col(padding=(6, 4, 8, 5), clip=True)
        btn = col.button(on_clicked=lambda: self._toggle_section(key), padding=(0, 1))
        head = btn.row(padding=(6, 3))
        arrow = head.text('▼' if expanded else '▶', size=9, color=MUTED, align=(1, 2))
        head.text(title, size=10, align=(1, 2))
        badge = head.text('', size=9, color=MUTED, align=(3, 2), fill=1, clip=True, padding=(8, 0, 4, 0))
        body = col.col(hidden=not expanded, padding=(2, 4, 2, 2), clip=True)
        self._sections[key] = {'arrow': arrow, 'badge': badge, 'body': body}
        return body

    def _toggle_section(self, key, force=None):
        sec = self._sections.get(key)
        if not sec:
            return
        show = (not sec['body'].is_visible()) if force is None else bool(force)
        sec['body'].hide(not show)
        sec['arrow'].set_text('▼' if show else '▶')
        if key == 'cache' and show:
            self._click(self._refresh_cache)()

    def _row_label(self, row, label, tooltip=None):
        return row.sizebox(width=94, align=(1, 2), padding=(2, 0, 4, 0)).text(
            label, size=10, color=MUTED, align=(1, 2), padding=0, clip=True, tooltip=tooltip)

    def _labeled_row(self, parent, label, tooltip=None):
        row = parent.row(padding=(0, 2), clip=True)
        self._row_label(row, label, tooltip)
        return row

    def draw(self, context=None):
        root = self.layout.col(padding=6)
        split = root.splitter(ratio=0.52, limits=(0.38, 0.68))

        # ========================== 左栏：任务与原生参数 ==========================
        left = split.first.col(padding=(0, 0, 6, 0), clip=True)

        # 顶栏：任务类型 / 预设来源（充裕空间）/ 预设管理
        top = left.row(padding=(0, 2), clip=True)
        top.text(i18n('任务', 'Task'), size=11, align=(1, 2))
        self._kind = top.sizebox(width=102, align=(1, 2)).combo(KINDS, selected='animation', on_selection_changed=self._kind_changed)
        self._sources = top.col(fill=1, align=(0, 2), clip=True)
        top.button(i18n('预设', 'Presets'), size=10, align=(1, 2),
                   on_clicked=lambda: self._manage.hide(self._manage.is_visible()),
                   tooltip=i18n('新建、更新、改名或删除预设；旧蓝图面板点击「更新配置」也会自动同步参数到此面板',
                                'Manage presets. Clicking "Update Config" in the legacy panel also syncs settings here.'))

        # 预设管理条
        self._manage = left.col(hidden=True, padding=(0, 2), clip=True)
        mrow = self._manage.row(clip=True)
        self._preset_name = mrow.textbox(hint=i18n('预设名称', 'Preset name'), fill=1, align=(0, 2))
        mrow.button(i18n('新建', 'New'), size=10, align=(1, 2), on_clicked=self._click(self._save_preset))
        self._preset_actions = mrow.row(align=(1, 2))
        self._preset_actions.button(i18n('更新', 'Update'), size=10, align=(1, 2), on_clicked=self._click(self._save_preset, True),
            tooltip=i18n('更新当前预设参数（队列内已有副本不受影响）', 'Update preset; queued copies stay unchanged.'))
        self._preset_actions.button(i18n('改名', 'Rename'), size=10, align=(1, 2), on_clicked=self._click(self._rename_preset))
        self._preset_actions.button(i18n('删除', 'Delete'), size=10, align=(1, 2), on_clicked=self._click(self._delete_preset))

        # 正在编辑队列项提示横幅
        self._edit_banner = left.border(color=BANNER_BG, padding=(0, 2), hidden=True, clip=True)
        eb_row = self._edit_banner.row(padding=(8, 4), clip=True)
        self._edit_banner_text = eb_row.text('', size=10, fill=1, align=(1, 2), clip=True)
        eb_row.button(i18n('取消编辑', 'Cancel'), size=10, align=(1, 2), on_clicked=self._click(self._cancel_queue_edit))

        # 序列 + 同步当前 / 输出名 + 自动命名 / 静帧帧号 + 光标
        seq_row = left.row(padding=(0, 2), clip=True)
        seq_row.col(fill=1, align=(0, 2), clip=True).prop(self.task_settings, 'Sequence', text=i18n('序列', 'Sequence'),
                                                          on_property_changed=self._on_task_prop_changed)
        seq_row.button(i18n('使用当前序列', 'Sync Seq'), size=10, align=(1, 2),
                       on_clicked=self._click(self._sync_current_sequence),
                       tooltip=i18n('同步当前 Sequencer 中打开的关卡序列', 'Sync currently open Level Sequence'))

        out_row = left.row(padding=(0, 2), clip=True)
        out_row.col(fill=1, align=(0, 2), clip=True).prop(self.task_settings, 'Output', text=i18n('输出名', 'Output'),
                                                          on_property_changed=self._on_task_prop_changed)
        out_row.button(i18n('自动命名', 'Auto Name'), size=10, align=(1, 2),
                       on_clicked=self._click(self._auto_name),
                       tooltip=i18n('按当前序列、分辨率、帧率、全景/3D/HDR 自动生成文件名',
                                    'Generate name from sequence, resolution, FPS and mode'))

        self._frame_row = left.row(hidden=True, padding=(0, 2), clip=True)
        self._frame_row.col(fill=1, align=(0, 2), clip=True).prop(self.task_settings, 'Frame', text=i18n('帧号', 'Frame'),
                                                                  on_property_changed=self._on_task_prop_changed)
        self._frame_row.button(i18n('时间线光标', 'Cursor'), size=10, align=(1, 2), on_clicked=self._click(self._cursor),
                               tooltip=i18n('使用当前时间线光标所在帧', 'Use current timeline cursor frame'))

        # 顶部主操作栏：摘要独占一行完整展示交付规格，按钮右对齐始终首屏可见
        self._summary = left.text('', size=10, color=MUTED, align=(1, 2), wrap=True, padding=(2, 4, 2, 1))
        act_row = left.row(padding=(0, 3), clip=True)
        act_row.spacer(size=(1, 1), fill=1)
        self._render_button = act_row.button(
            i18n('立即渲染', 'Render Now'), size=11, align=(1, 2),
            on_clicked=self._click(self._render_now),
            tooltip=i18n('直接执行当前参数，不入队不改名', 'Run directly without queuing'))
        _apply_button_colors(self._render_button, ACCENT_BLUE)
        self._add_button = act_row.button(i18n('+ 加入队列', '+ Queue'), size=11, align=(1, 2),
                                          on_clicked=self._click(self._enqueue))
        self._save_edit_button = act_row.button(i18n('保存修改', 'Save Changes'), size=11, align=(1, 2), hidden=True,
                                                on_clicked=self._click(self._save_queue_edit))
        _apply_button_colors(self._save_edit_button, ACCENT_EDIT)

        params = left.col(padding=(0, 2), clip=True)

        # -------- 1. 基础渲染（默认展开） --------
        sec_basic = self._section(params, 'basic', i18n('基础设置', 'Basic Output'), expanded=True)

        r = sec_basic.row(padding=(0, 2), clip=True)
        self._size_label = self._row_label(r, '')
        self._res_preset = r.sizebox(width=104, align=(1, 2)).combo(RES_LABELS, selected='1080p',
                                                                    on_selection_changed=self._on_res_preset)
        self._width = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=1920, min=2, max=16384, step=2, digits=0,
                                                                     on_value_changed=self._on_spin_change)
        r.text('x', size=10, color=MUTED, align=(2, 2))
        self._height = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=1080, min=2, max=16384, step=2, digits=0,
                                                                      on_value_changed=self._on_spin_change)

        self._fps_row = self._labeled_row(sec_basic, i18n('帧率', 'Frame Rate'))
        self._custom_fps = self._fps_row.checkbox(
            i18n('自定义', 'Custom'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._fps_value = self._fps_row.sizebox(width=76, align=(1, 2)).spinbox(value=60, min=1, max=240, step=1, digits=0,
                                                                                on_value_changed=self._on_spin_change)
        self._fps_hint = self._fps_row.text('', size=9, color=MUTED, align=(1, 2), fill=1, clip=True)

        r = self._labeled_row(sec_basic, i18n('采样数', 'Samples'))
        r.text(i18n('空间', 'Spatial'), size=10, color=MUTED, align=(1, 2))
        self._spatial = r.sizebox(width=62, align=(1, 2)).spinbox(value=1, min=1, max=64, step=1, digits=0,
                                                                  on_value_changed=self._on_spin_change)
        r.text(i18n('时间', 'Temporal'), size=10, color=MUTED, align=(1, 2))
        self._temporal = r.sizebox(width=62, align=(1, 2)).spinbox(value=1, min=1, max=64, step=1, digits=0,
                                                                   on_value_changed=self._on_spin_change)

        def warmup_box(row):
            return row.sizebox(width=62, align=(1, 2)).spinbox(
                min=0, max=500, uimax=60, step=1, digits=0, on_value_changed=self._on_spin_change)

        self._mrq_warm = r = self._labeled_row(sec_basic, i18n('暖场数', 'Warm-up'))
        r.text(i18n('引擎', 'Engine'), size=10, color=MUTED, align=(1, 2),
               tooltip=i18n('推进世界模拟，让布料和粒子稳定。', 'Tick the world to settle cloth and particles.'))
        self._engine_warm = warmup_box(r)
        r.text(i18n('渲染', 'Render'), size=10, color=MUTED, align=(1, 2),
               tooltip=i18n('重复渲染首帧，积累时序历史。', 'Render repeated samples to build temporal history.'))
        self._render_warm = warmup_box(r)
        self._sync_row = self._labeled_row(sec_basic, '')
        self._sync_warm = self._sync_row.checkbox(
            i18n('引擎暖场时同步渲染', 'Render during engine warm-up'), size=10,
            tooltip=i18n('用于 GPU 粒子。最后一次引擎暖场至少渲染一次。',
                         'For GPU particles. The last engine tick renders at least one sample.'),
            on_check_state_changed=self._on_check_change)
        self._graph_row = r = self._labeled_row(sec_basic, i18n('暖场帧数', 'Warm-up'))
        self._graph_warm = warmup_box(r)
        self._emulate = r.checkbox(
            i18n('模拟首帧运动模糊', 'Emulate first-frame motion blur'), size=10, align=(1, 2),
            tooltip=i18n('勾选后停在首帧暖场，关闭时从镜头开始前逐帧推进。',
                         'Hold the first frame during warm-up. Otherwise play from before the shot.'),
            on_check_state_changed=self._on_check_change)
        self._hdr_warm_row = self._labeled_row(sec_basic, i18n('暖场帧数', 'Warm-up'))
        self._warmup = warmup_box(self._hdr_warm_row)

        self._color_row = self._labeled_row(sec_basic, i18n('色彩 / HDR', 'Color / HDR'))
        self._color_mode = self._color_row.col(fill=1, align=(0, 2), clip=True).combo(
            self._color_options(), selected='srgb', on_selection_changed=self._on_color_mode_changed)

        self._filmic_row = self._labeled_row(sec_basic, i18n('Filmic 目标', 'Filmic Target'))
        self._filmic_row.text(i18n('峰值', 'Peak'), size=10, color=MUTED, align=(1, 2))
        self._filmic_peak = self._filmic_row.sizebox(width=72, align=(1, 2)).spinbox(value=1000, min=203, max=10000, step=50, digits=0,
                                                                                     on_value_changed=self._on_spin_change)
        self._filmic_row.text(i18n('参考白', 'White'), size=10, color=MUTED, align=(1, 2))
        self._filmic_white = self._filmic_row.sizebox(width=64, align=(1, 2)).spinbox(value=203, min=50, max=1000, step=10, digits=0,
                                                                                      on_value_changed=self._on_spin_change)
        self._filmic_row.text('nit', size=9, color=MUTED, align=(1, 2))

        # HDR JPG 质量控制（仅任务=HDR JPG 时可见）
        self._hdr_row = sec_basic.row(hidden=True, padding=(0, 2), clip=True)
        self._quality_boxes = {'SDRQuality': [], 'Quality': []}
        self._draw_quality(self._hdr_row)
        filmic_ready = hdr.has_filmic_mrg()
        self._hdr_row.text(
            i18n('Filmic 单次双分支 · 增益图', 'Filmic single-pass · Gainmap') if filmic_ready
            else i18n('Python 双次渲染 · 增益图', 'Python two-pass · Gainmap'),
            size=9, color=MUTED, align=(1, 2), fill=1, clip=True)

        # -------- 2. 画面与全景 3D --------
        sec_pano = self._section(params, 'pano', i18n('全景与立体', 'View / Panorama & 3D'), expanded=False)

        self._pano_hdr_note = sec_pano.text(
            i18n('HDR JPG 增益图目前仅支持普通平面 (2D)，全景与 3D 选项已自动锁定为平面输出。',
                 'HDR JPG gainmap currently supports Standard Flat (2D) only.'),
            size=9, color=WARN, wrap=True, hidden=True)

        self._view_mode_row = self._labeled_row(sec_pano, i18n('画面模式', 'View Mode'))
        self._view_mode = self._view_mode_row.col(fill=1, align=(0, 2), clip=True).combo(
            self._view_mode_options(), selected='flat_2d', on_selection_changed=self._on_view_mode_changed,
            tooltip=i18n('VR180 适合向前观看，360° 全景可向四周观看。', 'VR180 covers the front hemisphere. 360° covers all directions.'))

        self._cap_pano_note = sec_pano.text('', size=9, color=MUTED, wrap=True, hidden=True)
        if not self._caps.get('pano_pass'):
            self._cap_pano_note.set_text(i18n('未检测到全景渲染插件（MoviePipelineMaskRenderPass），全景与 3D 选项已自动屏蔽。'))
            self._cap_pano_note.hide(False)
        elif not self._caps.get('pano_v2'):
            self._cap_pano_note.set_text(i18n('当前为引擎基础全景插件（未加载 Mineprep 升级版 C++），VR180 / Cubemap / 真极点合并等高级选项已屏蔽。'))
            self._cap_pano_note.hide(False)

        # 立体设置行（3D 格式 / IPD / 会聚）
        self._stereo_box = sec_pano.col(hidden=True, padding=0, clip=True)
        r = self._labeled_row(self._stereo_box, i18n('3D 格式', 'Stereo Format'))
        self._stereo_format = r.col(fill=1, align=(0, 2), clip=True).combo(STEREO_FORMATS, selected='0', on_selection_changed=self._on_combo_change)
        r = self._labeled_row(self._stereo_box, i18n('瞳距 (IPD)', 'Eye IPD'))
        self._eye_sep = r.sizebox(width=72, align=(1, 2)).spinbox(value=6.4, min=0.0, max=50.0, step=0.1, digits=2,
                                                                  on_value_changed=self._on_spin_change)
        r.text('cm', size=9, color=MUTED, align=(1, 2))
        self._conv_wrap = r.row(fill=1, align=(0, 2), padding=(8, 0, 0, 0), clip=True)
        self._conv_wrap.text(i18n('会聚', 'Conv'), size=10, color=MUTED, align=(1, 2))
        self._convergence = self._conv_wrap.col(fill=1, align=(0, 2), clip=True).spinbox(
            value=1000000000.0, min=10.0, max=1000000000.0, step=50.0, digits=0,
            tooltip=i18n('零视差平面距离（cm）；默认 1e9 表示平行光轴（无穷远会聚）',
                         'Zero-parallax distance in cm (1e9 = parallel/infinity)'),
            on_value_changed=self._on_spin_change)

        # 鱼眼 / 自定义投影参数（仅 fisheye_custom 可见）
        self._custom_proj_box = sec_pano.col(hidden=True, padding=0, clip=True)
        r = self._labeled_row(self._custom_proj_box, i18n('投影类型', 'Projection'))
        self._pano_proj = r.col(fill=1, align=(0, 2), clip=True).combo(PANO_PROJECTIONS, selected='fisheye_equidistant',
                                                                       on_selection_changed=self._on_combo_change)
        self._fisheye_row = self._labeled_row(self._custom_proj_box, i18n('鱼眼 FOV', 'Fisheye FOV'))
        self._fisheye_fov = self._fisheye_row.sizebox(width=76, align=(1, 2)).spinbox(value=180.0, min=10.0, max=360.0, step=5.0, digits=1,
                                                                                      on_value_changed=self._on_spin_change)
        self._fisheye_row.text('°', size=10, color=MUTED, align=(1, 2))
        self._bounds_box = self._custom_proj_box.col(hidden=True, padding=0, clip=True)
        r = self._labeled_row(self._bounds_box, i18n('经度范围', 'Longitude'))
        self._lon_min = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=-180.0, min=-180.0, max=180.0, step=5.0, digits=1, on_value_changed=self._on_spin_change)
        r.text('~', size=10, align=(2, 2))
        self._lon_max = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=180.0, min=-180.0, max=180.0, step=5.0, digits=1, on_value_changed=self._on_spin_change)
        r = self._labeled_row(self._bounds_box, i18n('纬度范围', 'Latitude'))
        self._lat_min = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=-90.0, min=-90.0, max=90.0, step=5.0, digits=1, on_value_changed=self._on_spin_change)
        r.text('~', size=10, align=(2, 2))
        self._lat_max = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=90.0, min=-90.0, max=90.0, step=5.0, digits=1, on_value_changed=self._on_spin_change)

        # 全景捕获高级行（Cubemap / PaneGrid ODS / 极点合并）
        self._pano_adv_box = sec_pano.col(hidden=True, padding=0, clip=True)
        r = self._labeled_row(self._pano_adv_box, i18n('捕获方式', 'Capture Layout'))
        self._layout_host = r.col(fill=1, align=(0, 2), clip=True)
        self._build_layout_combo(False, 'cubemap')

        overscan_tip = i18n('建议 96°。角度越大，重叠区域越宽，显存占用也越高。', '96° is recommended. Wider angles increase overlap and memory use.')
        self._cubemap_row = self._labeled_row(self._pano_adv_box, i18n('单面视场角', 'Face FOV'), tooltip=overscan_tip)
        self._face_fov = self._cubemap_row.sizebox(width=76, align=(1, 2)).spinbox(
            value=96.0, min=90.0, max=130.0, step=1.0, digits=1,
            tooltip=overscan_tip, on_value_changed=self._on_spin_change)
        self._cubemap_row.text('°', size=10, color=MUTED, align=(1, 2), tooltip=overscan_tip)
        self._front_row = self._labeled_row(sec_pano, i18n('正面清晰度', 'Front detail'))
        self._front_scale = self._front_row.col(fill=1).combo({
            '1.0': i18n('标准', 'Standard'), '1.27': i18n('增强 1.27×', 'Enhanced 1.27×'),
            '1.5': i18n('高 1.5×', 'High 1.5×'), '2.0': i18n('极高 2×', 'Ultra 2×')},
            selected='1.0', on_selection_changed=self._on_combo_change,
            tooltip=i18n('只提高正前方的采样密度，输出尺寸不变。', 'Increase front sampling without changing output size.'))

        self._grid_box = self._pano_adv_box.col(hidden=True, padding=0, clip=True)
        r = self._labeled_row(self._grid_box, i18n('网格步数', 'Grid steps'))
        r.text(i18n('水平', 'H'), size=10, color=MUTED, align=(1, 2))
        self._h_steps = r.sizebox(width=54, align=(1, 2)).spinbox(value=5, min=1, max=32, step=1, digits=0, on_value_changed=self._on_spin_change)
        r.text(i18n('垂直', 'V'), size=10, color=MUTED, align=(1, 2))
        self._v_steps = r.sizebox(width=54, align=(1, 2)).spinbox(value=3, min=1, max=16, step=1, digits=0, on_value_changed=self._on_spin_change)
        self._hfov_label = r.text('FOV', size=9, color=MUTED, align=(1, 2))
        self._pano_hfov = r.col(fill=1, align=(0, 2), clip=True).spinbox(value=120.0, min=0.0, max=160.0, step=5.0, digits=0, on_value_changed=self._on_spin_change)

        self._pole_row = self._labeled_row(self._grid_box, i18n('极点合并', 'Pole Merge'),
            tooltip=i18n('逐渐减弱头顶和脚下的立体效果，减少重影。', 'Reduce stereo near the poles to limit ghosting.'))
        self._pole_merge = self._pole_row.checkbox(align=(1, 2), on_check_state_changed=self._on_check_change)
        self._pole_row.text(i18n('纬度', 'Lat'), size=10, color=MUTED, align=(1, 2))
        self._pole_start = self._pole_row.sizebox(width=54, align=(1, 2)).spinbox(value=50.0, min=0.0, max=89.0, step=5.0, digits=0, on_value_changed=self._on_spin_change)
        self._pole_row.text('~', size=10, align=(2, 2))
        self._pole_end = self._pole_row.sizebox(width=54, align=(1, 2)).spinbox(value=75.0, min=1.0, max=90.0, step=5.0, digits=0, on_value_changed=self._on_spin_change)
        self._pole_row.text('°', size=9, color=MUTED, align=(1, 2))

        # -------- 3. 超分与显存优化 --------
        sec_up = self._section(params, 'upscaler', i18n('超分辨率', 'Super Resolution'), expanded=False)
        r = self._labeled_row(sec_up, i18n('超分档位', 'Upscaler'))
        self._upscaler_tier = r.col(fill=1, align=(0, 2), clip=True).combo(
            self._upscaler_tier_options(), selected='director',
            tooltip=i18n('默认：继承导播台/项目设置；TSR / DLSS / FSR：显式指定抗锯齿与渲染比例',
                         'Default inherits Director/Project settings; TSR/DLSS/FSR explicitly sets AA & screen percentage.'),
            on_selection_changed=self._on_combo_change)
        self._vram_opt_row = self._labeled_row(sec_up, i18n('显存优化', 'VRAM Opt'))
        self._vram_opt = self._vram_opt_row.checkbox(
            i18n('低显存 TSR 变量优化', 'Low-VRAM TSR CVars'), size=10, align=(1, 2),
            tooltip=i18n('仅对 TSR 生效。选择 DLSS 或 FSR 时保留设置，暂停应用。',
                         'Only affects TSR. DLSS and FSR keep this preference inactive.'),
            on_check_state_changed=self._on_check_change)
        self._cvar_card = sec_up.border(color=CVAR_BG, padding=(0, 3), hidden=True, clip=True)
        self._cvar_text = self._cvar_card.text('', size=9, color=CVAR_COLOR, wrap=True, padding=(8, 5))

        # -------- 4. 输出与视频编码（默认折叠，标题右侧显示当前格式摘要） --------
        sec_out = self._section(params, 'output', i18n('输出与编码', 'Output & Encoding'), expanded=False)
        r = self._labeled_row(sec_out, i18n('图片序列', 'Image Seq'))
        self._fmt_png = r.checkbox(
            'PNG', size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._fmt_jpg = r.checkbox(
            'JPG', size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._fmt_exr = r.checkbox(
            'EXR', size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._fmt_mexr = r.checkbox(
            i18n('多层EXR', 'Multi-EXR'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)

        self._video_flags_row = sec_out.row(padding=(0, 2), clip=True)
        self._video = self._video_flags_row.checkbox(
            i18n('输出视频', 'Video'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._bg_encode = self._video_flags_row.checkbox(
            i18n('后台编码', 'Background'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._delete_source = self._video_flags_row.checkbox(
            i18n('删除原图', 'Delete Src'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._audio = self._video_flags_row.checkbox(
            i18n('音频', 'Audio'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)

        self._video_box = sec_out.col(padding=0, clip=True)
        r = self._labeled_row(self._video_box, i18n('编码 / 封装', 'Codec / Container'))
        self._codec = r.col(fill=1, align=(0, 2), clip=True).combo(CODEC_OPTIONS, selected='1', on_selection_changed=self._on_combo_change)
        self._container = r.sizebox(width=76, align=(1, 2)).combo(CONTAINER_OPTIONS, selected='mp4', on_selection_changed=self._on_combo_change)

        r = self._labeled_row(self._video_box, i18n('硬件 / 质量', 'HW / Quality'))
        self._hardware = r.col(fill=1, align=(0, 2), clip=True).combo(HARDWARE_OPTIONS, selected='auto', on_selection_changed=self._on_combo_change)
        self._gpu_name = r.text('', size=9, color=CVAR_COLOR, align=(1, 2), hidden=True)
        self._gpu_refresh = r.sizebox(width=28, align=(1, 2), hidden=True)
        self._gpu_refresh.button('↻', size=10, padding=0, tooltip=i18n('重新检测编码器', 'Detect encoder again'),
                                 on_clicked=lambda: self._update_gpu(True))
        self._quality = r.sizebox(width=76, align=(1, 2)).combo(QUALITY_OPTIONS, selected='2', on_selection_changed=self._on_combo_change)

        r = self._labeled_row(self._video_box, i18n('色度抽样', 'Chroma'))
        self._chroma = r.col(fill=1, align=(0, 2), clip=True).combo(CHROMA_OPTIONS, selected='10bit420', on_selection_changed=self._on_combo_change)

        self._img_transcode_row = self._labeled_row(sec_out, i18n('图片转码', 'Transcode'))
        self._img_transcode = self._img_transcode_row.col(fill=1, align=(0, 2), clip=True).combo(
            IMAGE_TRANSCODE_OPTIONS, selected='No', on_selection_changed=self._on_combo_change)
        self._first_row = self._labeled_row(sec_out, i18n('首帧处理', 'First frame'))
        self._first_frame = self._first_row.col(fill=1, align=(0, 2)).combo(
            FIRST_FRAME, selected='keep', on_selection_changed=self._on_combo_change,
            tooltip=i18n('仅处理成品开头。替换保持时长，跳过会同步裁剪视频音频。原始图片不变。',
                         'Applies once per output. Replace keeps duration. Skip trims video and audio. Source images stay intact.'))

        # -------- 5. 高级与分层（渲染后端 MRQ/MRG 收纳至此） --------
        sec_adv = self._section(params, 'advanced', i18n('高级与分层', 'Advanced & Layers'), expanded=False)
        r = self._labeled_row(sec_adv, i18n('渲染后端', 'Backend'))
        self._backend = r.col(fill=1, align=(0, 2), clip=True).combo(
            ['MRQ', 'MRG'], selected='MRQ',
            tooltip=i18n('MRQ：全景、立体、Filmic HDR 与分层；MRG：普通动画与单目全景。',
                         'MRQ: panorama, stereo, Filmic HDR & layers. MRG: flat & mono panorama.'),
            on_selection_changed=self._on_backend_changed)
        r = self._labeled_row(sec_adv, i18n('游戏模式', 'GameMode'))
        self._game_mode = r.col(fill=1, align=(0, 2), clip=True).combo(GAME_MODE_PRESETS, selected=schema.DEFAULT_GAME_MODE,
                                                                       on_selection_changed=self._on_combo_change)
        r = sec_adv.row(padding=(0, 2), clip=True)
        self._layers = r.checkbox(
            i18n('分层渲染', 'Layers'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._main_pass = r.checkbox(
            i18n('单独渲染原图', 'Main Pass'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._default_layer = r.checkbox(
            i18n('单独渲染其他Actor', 'Default Layer'), size=10, align=(1, 2),
            on_check_state_changed=self._on_check_change)
        self._layers_note = sec_adv.text('', size=9, color=MUTED, wrap=True)

        # ========================== 右栏：常驻队列与执行控制 ==========================
        right = split.second.col(padding=(6, 0, 0, 0), clip=True)
        qhead = right.row(padding=(0, 3), clip=True)
        self._queue_heading = qhead.text(i18n('渲染队列', 'Render Queue'), size=13, fill=1, align=(1, 2))
        qhead.prop(self.queue_settings, 'RemoveCompleted', text=i18n('自动移除已完成任务', 'Remove on success'),
                   tooltip=i18n('完整成功后自动移除队列项，失败或取消保留', 'Remove completed jobs automatically'))
        self._clear_button = qhead.button(i18n('清除已结束', 'Clear Ended'), size=10,
                                          on_clicked=self._click(batch.edit_queue, 'clear_finished'))

        self._queue_box = right.sizebox(padding=0)
        self._queue_box.set_max_desired_height(380)
        self._queue_scroll = self._queue_box.custom(unreal.EditorUtilityScrollBox, props={
            'always_show_scrollbar': True,
            'scrollbar_thickness': unreal.Vector2D(8, 8),
            'scrollbar_padding': unreal.Margin(0),
            'allow_overscroll': False,
        }, align=(0, 0), padding=0, clip=True)
        self._queue_area = self._queue_scroll.col(padding=0)
        self._empty_queue = right.text(
            i18n('队列为空。点击「加入队列」添加任务。', 'Queue is empty. Click "+ Queue" on the left.'),
            size=10, color=MUTED, wrap=True, padding=(4, 12))

        right.border(color=DIVIDER_BG, padding=(0, 4)).sizebox(height=1)
        foot = right.row(padding=(0, 3), clip=True)
        self._progress = foot.text('', size=10, color=MUTED, fill=1, align=(1, 2), wrap=True)
        self._stop_button = foot.button(
            i18n('本项后停止', 'Stop after job'), size=10, align=(1, 2),
            on_clicked=self._click(batch.stop_after_current),
            tooltip=i18n('立即取消请使用 UE 渲染窗口', 'Use UE render window for immediate cancel'))
        self._start_button = foot.button(i18n('开始队列', 'Run Queue'), size=11, align=(1, 2),
                                         on_clicked=self._click(batch.run_queue))
        _apply_button_colors(self._start_button, ACCENT_BLUE)
        self._notice = right.text('', size=10, wrap=True, color=WARN, padding=(2, 2, 2, 6), hidden=True)

        right.border(color=DIVIDER_BG, padding=(0, 4)).sizebox(height=1)
        has_diagram = bool(preview_diagram and preview_diagram.HAS_PIL)
        self._preview_wrap = right.col(padding=(0, 8, 0, 2), hidden=not has_diagram, clip=True)
        if has_diagram:
            self._preview_title = self._preview_wrap.text('', size=11, wrap=True, padding=(3, 4))
            self._preview_info = self._preview_wrap.text('', size=10, color=MUTED, wrap=True, padding=(3, 5))
            preview_scale = self._preview_wrap.custom(unreal.ScaleBox, props={
                'stretch': unreal.Stretch.SCALE_TO_FIT_X,
                'stretch_direction': unreal.StretchDirection.DOWN_ONLY,
            }, align=(0, 1), padding=0)
            self._preview_img = preview_scale.image(
                None, size=unreal.Vector2D(640, 248), align=(2, 1), padding=0)
        else:
            self._preview_img = None

        self._pano_tip = right.text(
            i18n('全景渲染耗时且占用较多显存，建议在 MC 导播台将影视级画质降至极高。\n若体积雾出现拼接缝，可尝试 PaneGrid，或输入 r.VolumetricFog 0 关闭体积雾。',
                 'Panoramas take longer to render and use more VRAM. Try lowering quality from Cinematic to Epic in MC Director.\nIf fog seams appear, try PaneGrid or disable volumetric fog with r.VolumetricFog 0.'),
            size=10, color=MUTED, wrap=True, padding=(3, 6), hidden=True)

        # 折叠图片工具（Filmic HDR 已并入主色彩选项，仅保留增益图合成工具）
        right.border(color=DIVIDER_BG, padding=(0, 4)).sizebox(height=1)
        cache = self._section(right, 'cache', i18n('渲染缓存', 'Render cache'), expanded=False)
        controls = cache.row(clip=True)
        controls.button(i18n('刷新', 'Refresh'), size=10, on_clicked=self._click(self._refresh_cache))
        self._cache_clear = controls.button(i18n('清空缓存', 'Clear cache'), size=10,
                                           on_clicked=self._click(self._clear_cache))
        self._cache_note = controls.text('', size=9, color=MUTED, align=(1, 2), fill=1, wrap=True)
        box = cache.sizebox(padding=0)
        box.set_max_desired_height(160)
        self._cache_rows = box.scrollbox().col(padding=0)
        self._tools_button = right.button(i18n('▶ 合成HDR JPG图片', '▶ Compose HDR JPG'), size=10,
                                          align=(1, 2), on_clicked=self._toggle_tools)
        self._tools = right.col(hidden=True, padding=(4, 4), clip=True)
        trow = self._tools.row(clip=True)
        self._draw_quality(trow)
        trow.button(i18n('合成已有图片', 'Compose Gainmap'), size=10, align=(1, 2),
                    on_clicked=self._click(self._compose_images),
                    tooltip=i18n('将本地 SDR + HDR (PQ Rec.2020) 合成 Ultra HDR 增益图 JPG',
                                 'Compose local SDR + HDR (PQ Rec.2020) into Ultra HDR gainmap JPG'))

        self._refresh_sources()

    def _draw_quality(self, row):
        for label, field in (('SDR', 'SDRQuality'), ('HDR', 'Quality')):
            row.text(label, size=10, align=(1, 2))
            box = row.sizebox(width=76, align=(1, 2)).spinbox(
                value=float(getattr(self.hdr_settings, field)),
                min=1, max=100, step=1, digits=0,
                on_value_changed=self._quality_callback(field))
            self._quality_boxes[field].append(box)

    def _click(self, fn, *args, **kwargs):
        def clicked():
            try:
                fn(*args, **kwargs)
                self._message = ''
                self._refresh_summary_and_buttons()
            except Exception as exc:
                self._message = exc.args[0] if exc.args and isinstance(exc.args[0], unreal.Text) else str(exc)
                mineprep.warn(str(self._message))
                self._notice.set_text(self._message)
                self._notice.hide(not bool(str(self._message)))
                self._refresh_summary_and_buttons()
        return clicked

    # ------------------------------------------------------------------
    # 初始化、预设加载、旧面板单向导入、队列回载编辑
    # ------------------------------------------------------------------
    def _init_initial_settings(self):
        saved = schema.load_last_settings(Path(unreal.Paths.project_dir()).resolve())
        if saved:
            s = schema.normalize_settings(saved['settings'])
            # 确保当前地图与有效序列
            base = ops.default_settings()
            if not s.get('map') or not unreal.EditorAssetLibrary.does_asset_exist(s['map']):
                s['map'] = base['map']
            if not s.get('sequence') or not unreal.EditorAssetLibrary.does_asset_exist(s['sequence'].split('.')[0]):
                s['sequence'] = base['sequence']
                s['sequence_fallback'] = base['sequence_fallback']
            s['frame'] = ops.current_frame(s)
            self._source = 'current'
            self._source_kind = saved.get('kind', 'animation')
            self._apply_snapshot_to_ui(s, kind=self._source_kind, backend=saved.get('backend', 'MRQ'))
        else:
            s = ops.default_settings()
            s['frame'] = ops.current_frame(s)
            self._source = 'current'
            self._source_kind = 'animation'
            self._apply_snapshot_to_ui(s, kind='animation', backend='MRQ')

    def _refresh_sources(self):
        self._sources.clear_children()
        choices = {'current': i18n('自定义', 'Custom')}
        if self.store:
            choices.update({p['id']: name_text(p) for p in self.store.presets})
        if self._source not in choices:
            self._source = 'current'
        self._sources.combo(choices, selected=self._source, on_selection_changed=self._source_changed)
        self._preset_actions.hide(self._source == 'current')

    def _source_changed(self, key, reason):
        if self._syncing:
            return
        self._source = key
        self._preset_actions.hide(key == 'current')
        if key != 'current':
            self._cancel_queue_edit(reload_source=False)
            self._click(self._load_source)()

    def _load_source(self):
        if self._source == 'current':
            s = deepcopy(self._snapshot) if self._snapshot else ops.default_settings()
            s['frame'] = ops.current_frame(s)
            self._apply_snapshot_to_ui(s, kind=str(self._kind.get_selected_option()),
                                       backend=str(self._backend.get_selected_option()))
            return
        preset = self.store.preset(self._source)
        s = ops._preset_settings(preset, for_editor=True) if preset.get('context') == 'current' else deepcopy(preset['settings'])
        s = schema.normalize_settings(s)
        self._source_kind = preset.get('kind', 'animation')
        self._preset_name.set_text(name_text(preset))
        self.hdr_settings.SDRQuality = str(s.get('sdr_quality', 100))
        self.hdr_settings.Quality = str(s.get('hdr_quality', 98))
        for field in self._quality_boxes:
            self._quality_callback(field)(float(getattr(self.hdr_settings, field)))
        if 'frame' not in s:
            s['frame'] = ops.current_frame(s)
        self._apply_snapshot_to_ui(s, kind=self._source_kind, backend=preset['backend'])

    def import_settings(self, raw_settings):
        """由旧蓝图「更新配置」自动同步参数到当前已打开的 RenderPanel（不回写旧控件）。"""
        if self._editing_queue_id is not None:
            mineprep.warn(i18n('正在编辑队列任务，已保留当前编辑内容。'))
            return
        self._caps = ops.capabilities()
        s = schema.merge_main_panel(raw_settings, self._snapshot or {})
        s['frame'] = ops.current_frame(s)
        self._source = 'current'
        self._refresh_sources()
        self._apply_snapshot_to_ui(s, kind=str(self._kind.get_selected_option()),
                                   backend=str(self._backend.get_selected_option()))
        self._persist_last()

    def _edit_queue_item(self, item_id):
        row = self.store.item(item_id)
        if item_id in batch.get_state()['active_ids']:
            raise RuntimeError(i18n('当前任务正在运行，无法编辑'))
        self._editing_queue_id = item_id
        s = schema.normalize_settings(row['settings'])
        idx = next((i + 1 for i, r in enumerate(self.store.queue) if r['id'] == item_id), 0)
        self._edit_banner_text.set_text(
            i18n('正在编辑队列项 #{idx} · {name}', 'Editing queue #{idx} · {name}').format(
                idx=idx, name=row.get('output_name', s.get('name', ''))))
        self._edit_banner.hide(False)
        self._save_edit_button.hide(False)
        self._add_button.hide(True)
        self._render_button.hide(True)
        self._apply_snapshot_to_ui(s, kind=row.get('kind', 'animation'), backend=row.get('backend', 'MRQ'))

    def _save_queue_edit(self):
        if not self._editing_queue_id:
            return
        kind, backend, s = self._task_data()
        _, stem = ops.encoding.output_name(s['name'])
        folder, _ = ops.encoding.output_name(s['name'])
        out_name = '/'.join(p for p in (folder, stem) if p)
        if kind == 'hdr':
            out_name += '_Gainmap.jpg'
        batch.edit_queue('update_item', self._editing_queue_id,
                         kind=kind, backend=backend, settings=s, output_name=out_name)
        self._cancel_queue_edit(reload_source=False)

    def _cancel_queue_edit(self, reload_source=False):
        self._editing_queue_id = None
        self._edit_banner.hide(True)
        self._save_edit_button.hide(True)
        self._add_button.hide(False)
        self._render_button.hide(False)
        if reload_source:
            self._load_source()

    # ------------------------------------------------------------------
    # 控件 <-> settings 字典双向同步（带能力安全回退）
    # ------------------------------------------------------------------
    def _sanitize_for_caps(self, s):
        notes = []
        ops.resolve_color(s, filmic_available=self._caps.get('filmic_hdr', False))
        vmode = schema.view_mode_of(s)
        if vmode != 'flat_2d' and not self._caps.get('pano_pass'):
            schema.apply_view_mode(s, 'flat_2d')
            notes.append(i18n('未加载全景插件，已回退为普通平面 (2D)'))
        elif vmode in ('vr180_stereo', 'fisheye_custom') and not self._caps.get('pano_v2'):
            schema.apply_view_mode(s, 'pano360_stereo' if int(s.get('stereo', 0)) == 1 else 'pano360_mono')
            notes.append(i18n('当前未加载升级版全景 C++，已回退为基础全景模式'))
        up = str(s.get('upscaler') or 'director')
        if up == 'dlss' and not self._caps.get('dlss'):
            s['upscaler'] = 'tsr_low_vram' if int(s.get('vr', 0)) == 1 else 'director'
            notes.append(i18n('当前环境无可用 DLSS，已自动切换为 {fallback}').format(
                fallback=i18n('调优 TSR') if s['upscaler'] == 'tsr_low_vram' else i18n('跟随导播台')))
        elif up == 'fsr' and not self._caps.get('fsr'):
            s['upscaler'] = 'tsr_low_vram' if int(s.get('vr', 0)) == 1 else 'director'
            notes.append(i18n('当前环境未安装 FSR 插件，已自动切换为备选方案'))
        if notes:
            self._message = join_text(*notes, sep='\n')
            self._notice.set_text(self._message)
            self._notice.hide(False)
        return s

    def _safe_combo_select(self, combo, key, fallback):
        try:
            combo.set_selected_option(str(key))
        except Exception:
            combo.set_selected_option(str(fallback))

    def _apply_snapshot_to_ui(self, s, *, kind='animation', backend='MRQ'):
        self._syncing = True
        try:
            s = self._sanitize_for_caps(schema.normalize_settings(s))
            self._snapshot = s
            self._kind.set_selected_option(kind)
            self._backend.set_selected_option('MRQ' if kind == 'hdr' else backend)
            self.task_settings.Sequence = ops._sequence(s.get('sequence') or ops._TEMP_SEQUENCE)
            self.task_settings.Output = str(s.get('name', 'MC'))
            self.task_settings.Frame = int(s.get('frame', 0))

            w, h = int(s['width']), int(s['height'])
            self._width.set_value(w)
            self._height.set_value(h)
            matched_res = next((k for k, (rw, rh) in schema.RESOLUTION_PRESETS.items() if (rw, rh) == (w, h)), 'custom')
            self._safe_combo_select(self._res_preset, matched_res, 'custom')

            self._custom_fps.set_is_checked(int(s['custom_fps']) == 1)
            self._fps_value.set_value(int(s['fps_value']))
            self._spatial.set_value(int(s['spatial']))
            self._temporal.set_value(int(s['temporal']))
            self._warmup.set_value(int(s['warmup']))
            warm = schema.warmup_values(s)
            self._engine_warm.set_value(warm['engine_warmup'])
            self._render_warm.set_value(warm['render_warmup'])
            self._sync_warm.set_is_checked(warm['render_warmup_frames'])
            self._graph_warm.set_value(warm['mrg_warmup'])
            self._emulate.set_is_checked(warm['emulate_motion_blur'])
            self._safe_combo_select(self._first_frame, s['first_frame'], 'keep')

            cmode = schema.effective_color_mode(s)
            self._safe_combo_select(self._color_mode, cmode, 'srgb')
            self._filmic_peak.set_value(float(s.get('filmic_peak_nits', 1000.0)))
            self._filmic_white.set_value(float(s.get('filmic_paper_white', 203.0)))

            vmode = schema.view_mode_of(s)
            self._safe_combo_select(self._view_mode, vmode, 'flat_2d')
            if vmode != 'flat_2d':
                self._toggle_section('pano', force=True)
            self._safe_combo_select(self._stereo_format, str(int(s.get('stereo_format', 0))), '0')
            self._eye_sep.set_value(float(s.get('pano_eye_separation', 6.4)))
            self._convergence.set_value(float(s.get('pano_convergence', 1000000000.0)))
            proj = str(s.get('pano_projection', 'fisheye_equidistant'))
            if proj in PANO_PROJECTIONS:
                self._safe_combo_select(self._pano_proj, proj, 'fisheye_equidistant')
            self._fisheye_fov.set_value(float(s.get('pano_fisheye_fov', 180.0)))
            self._lon_min.set_value(float(s.get('pano_lon_min', -180.0)))
            self._lon_max.set_value(float(s.get('pano_lon_max', 180.0)))
            self._lat_min.set_value(float(s.get('pano_lat_min', -90.0)))
            self._lat_max.set_value(float(s.get('pano_lat_max', 90.0)))
            self._safe_combo_select(self._pano_layout, str(s.get('pano_layout', 'cubemap')), 'cubemap')
            self._face_fov.set_value(float(s.get('pano_face_fov', 96.0)))
            self._safe_combo_select(self._front_scale, str(float(s.get('pano_front_scale', 1))), '1.0')
            self._h_steps.set_value(int(s.get('pano_h_steps', 5)))
            self._v_steps.set_value(int(s.get('pano_v_steps', 3)))
            self._pano_hfov.set_value(float(s.get('pano_hfov', 0.0)))
            self._pole_merge.set_is_checked(bool(s.get('pano_pole_merge', False)))
            self._pole_start.set_value(float(s.get('pano_pole_start', 50.0)))
            self._pole_end.set_value(float(s.get('pano_pole_end', 75.0)))

            self._safe_combo_select(self._upscaler_tier, self._upscaler_tier_key_of(s), 'director')
            self._vram_opt.set_is_checked(bool(s.get('tsr_vram_opt', False)) or str(s.get('upscaler', '')).lower() == 'tsr_low_vram')

            fmts = int(s.get('image_formats', 1))
            self._fmt_png.set_is_checked(bool(fmts & 1))
            self._fmt_jpg.set_is_checked(bool(fmts & 2))
            self._fmt_exr.set_is_checked(bool(fmts & 4))
            self._fmt_mexr.set_is_checked(bool(fmts & 8))
            self._video.set_is_checked(int(s.get('video', 1)) == 1)
            self._bg_encode.set_is_checked(int(s.get('background_encode', 1)) == 1)
            self._delete_source.set_is_checked(int(s.get('delete_source', 1)) == 1)
            self._audio.set_is_checked(int(s.get('audio', 0)) == 1)
            self._safe_combo_select(self._codec, str(int(s.get('codec', 1))), '1')
            self._safe_combo_select(self._container, str(s.get('container', 'mp4')).lower(), 'mp4')
            self._gpu_key = None
            self._safe_combo_select(self._hardware, str(s.get('hardware', 'auto')), 'auto')
            self._safe_combo_select(self._quality, str(int(s.get('quality', 2))), '2')
            self._safe_combo_select(self._chroma, str(s.get('chroma', '10bit420')), '10bit420')
            self._safe_combo_select(self._img_transcode, str(s.get('image_transcode', 'No')), 'No')

            gm = str(s.get('game_mode', schema.DEFAULT_GAME_MODE))
            self._safe_combo_select(self._game_mode, gm, schema.DEFAULT_GAME_MODE)
            self._layers.set_is_checked(int(s.get('layers', 0)) == 1)
            self._main_pass.set_is_checked(bool(s.get('main_pass', False)))
            self._default_layer.set_is_checked(bool(s.get('default_layer', False)))
        finally:
            self._syncing = False
        self._update_dynamic_visibility()
        self._refresh_summary_and_buttons()

    def _read_widgets_into_snapshot(self):
        if self._snapshot is None:
            self._snapshot = ops.default_settings()
        s = self._snapshot
        s['width'] = float(int(round(self._width.get_value())))
        s['height'] = float(int(round(self._height.get_value())))
        s['custom_fps'] = 1 if self._custom_fps.is_checked() else 0
        s['fps_value'] = float(int(round(self._fps_value.get_value())))
        s['spatial'] = float(int(round(self._spatial.get_value())))
        s['temporal'] = float(int(round(self._temporal.get_value())))
        s['warmup'] = float(int(round(self._warmup.get_value())))
        s.update(engine_warmup=round(self._engine_warm.get_value()),
                 render_warmup=round(self._render_warm.get_value()),
                 render_warmup_frames=self._sync_warm.is_checked(),
                 mrg_warmup=round(self._graph_warm.get_value()),
                 emulate_motion_blur=self._emulate.is_checked(),
                 first_frame=str(self._first_frame.get_selected_option()))

        cmode = str(self._color_mode.get_selected_option()) or 'srgb'
        schema.apply_color_mode(s, cmode)
        s['filmic_peak_nits'] = float(self._filmic_peak.get_value())
        s['filmic_paper_white'] = float(self._filmic_white.get_value())

        vmode = str(self._view_mode.get_selected_option()) or 'flat_2d'
        if vmode == 'flat_2d':
            s['vr'], s['stereo'] = 0, 0
        elif vmode == 'flat_3d':
            s['vr'], s['stereo'] = -1, 1
        elif vmode == 'pano360_mono':
            s['vr'], s['stereo'], s['pano_projection'] = 1, 0, 'equirect360'
        elif vmode == 'vr180_stereo':
            s['vr'], s['stereo'], s['pano_projection'] = 1, 1, 'equirect180'
        elif vmode == 'pano360_stereo':
            s['vr'], s['stereo'], s['pano_projection'] = 1, 1, 'equirect360'
        elif vmode == 'fisheye_custom':
            s['vr'] = 1
            s['pano_projection'] = str(self._pano_proj.get_selected_option()) or 'fisheye_equidistant'

        s['stereo_format'] = int(str(self._stereo_format.get_selected_option()) or '0')
        s['pano_eye_separation'] = float(self._eye_sep.get_value())
        s['pano_convergence'] = float(self._convergence.get_value())
        s['pano_layout'] = str(self._pano_layout.get_selected_option()) or 'cubemap'
        s['pano_face_fov'] = float(self._face_fov.get_value())
        s['pano_front_scale'] = float(str(self._front_scale.get_selected_option()) or '1.0')
        s['pano_h_steps'] = int(round(self._h_steps.get_value()))
        s['pano_v_steps'] = int(round(self._v_steps.get_value()))
        s['pano_hfov'] = float(self._pano_hfov.get_value())
        s['pano_pole_merge'] = bool(self._pole_merge.is_checked())
        s['pano_pole_start'] = float(self._pole_start.get_value())
        s['pano_pole_end'] = float(self._pole_end.get_value())
        s['pano_fisheye_fov'] = float(self._fisheye_fov.get_value())
        s['pano_lon_min'] = float(self._lon_min.get_value())
        s['pano_lon_max'] = float(self._lon_max.get_value())
        s['pano_lat_min'] = float(self._lat_min.get_value())
        s['pano_lat_max'] = float(self._lat_max.get_value())

        tier = str(self._upscaler_tier.get_selected_option()) or 'director'
        vram_opt = bool(self._vram_opt.is_checked())
        s['tsr_vram_opt'] = vram_opt
        if tier == 'tsr':
            s['upscaler'] = 'tsr_low_vram' if vram_opt else 'tsr_native'
        elif ':' in tier:
            prov, qk = tier.split(':', 1)
            s['upscaler'] = prov
            s['upscaler_quality'] = qk
        else:
            s['upscaler'] = 'director'

        fmts = ((1 if self._fmt_png.is_checked() else 0)
                | (2 if self._fmt_jpg.is_checked() else 0)
                | (4 if self._fmt_exr.is_checked() else 0)
                | (8 if self._fmt_mexr.is_checked() else 0))
        s['image_formats'] = fmts
        s['video'] = 1 if self._video.is_checked() else 0
        s['background_encode'] = 1 if self._bg_encode.is_checked() else 0
        s['delete_source'] = 1 if self._delete_source.is_checked() else 0
        s['audio'] = 1 if self._audio.is_checked() else 0
        s['codec'] = int(str(self._codec.get_selected_option()) or '1')
        s['container'] = str(self._container.get_selected_option()) or 'mp4'
        device = str(self._hardware.get_selected_option())
        s['hardware'] = device if device == 'auto' else int(device or '0')
        s['quality'] = int(str(self._quality.get_selected_option()) or '2')
        s['chroma'] = str(self._chroma.get_selected_option()) or '10bit420'
        s['image_transcode'] = str(self._img_transcode.get_selected_option()) or 'No'

        gm_sel = str(self._game_mode.get_selected_option())
        if gm_sel in GAME_MODE_PRESETS:
            s['game_mode'] = gm_sel
        s['layers'] = 1 if self._layers.is_checked() else 0
        s['main_pass'] = bool(self._main_pass.is_checked())
        s['default_layer'] = bool(self._default_layer.is_checked())
        return s

    # ------------------------------------------------------------------
    # 动态控件联动与折叠摘要
    # ------------------------------------------------------------------
    def _on_res_preset(self, key, reason):
        if self._syncing:
            return
        if key in schema.RESOLUTION_PRESETS:
            w, h = schema.RESOLUTION_PRESETS[key]
            self._syncing = True
            try:
                self._width.set_value(w)
                self._height.set_value(h)
            finally:
                self._syncing = False
            self._on_param_change()

    def _on_color_mode_changed(self, key, reason):
        if self._syncing:
            return
        if key in ('filmic_hdr', 'ocio_hdr', 'linear', 'acescg'):
            self._syncing = True
            try:
                if not (self._fmt_exr.is_checked() or self._fmt_mexr.is_checked()):
                    self._fmt_exr.set_is_checked(True)
                    self._fmt_png.set_is_checked(False)
                if key in ('filmic_hdr', 'ocio_hdr') and str(self._chroma.get_selected_option()).startswith('8bit'):
                    self._safe_combo_select(self._chroma, '10bit420', '10bit420')
            finally:
                self._syncing = False
        self._on_param_change()

    def _build_layout_combo(self, stereo, selected):
        self._layout_stereo = stereo
        self._layout_host.clear_children()
        self._pano_layout = self._layout_host.combo(
            {'cubemap': 'Cubemap', 'pane_grid': 'PaneGrid (ODS)' if stereo else 'PaneGrid'},
            selected=selected, on_selection_changed=self._on_combo_change,
            tooltip=i18n('VR180 推荐 Cubemap。PaneGrid 可调整网格密度，单目捕获适合 HDRI，360° 立体捕获使用 ODS。',
                         'Use Cubemap for VR180. PaneGrid offers adjustable grid density, a single viewpoint for HDRIs and ODS for stereo 360°.'))

    def _on_view_mode_changed(self, key, reason):
        if self._syncing:
            return
        if self._snapshot is None:
            self._snapshot = ops.default_settings()
        schema.apply_view_mode(self._snapshot, key)
        # 按画面模式自动建议合理分辨率/布局（仅当用户刚切模式时顺手填入对应几何）
        self._syncing = True
        try:
            self._safe_combo_select(self._pano_layout, self._snapshot.get('pano_layout', 'cubemap'), 'cubemap')
            self._h_steps.set_value(int(self._snapshot.get('pano_h_steps', 5)))
            self._v_steps.set_value(int(self._snapshot.get('pano_v_steps', 3)))
            self._pano_hfov.set_value(float(self._snapshot.get('pano_hfov', 0.0)))
            self._pole_merge.set_is_checked(bool(self._snapshot.get('pano_pole_merge', False)))
            if key in ('vr180_stereo', 'pano360_stereo', 'flat_3d', 'fisheye_custom'):
                self._backend.set_selected_option('MRQ')
        finally:
            self._syncing = False
        self._on_param_change()

    def _kind_changed(self, key, reason):
        if self._syncing:
            return
        if key == 'hdr':
            self._backend.set_selected_option('MRQ')
        self._update_dynamic_visibility()
        self._refresh_summary_and_buttons()
        self._persist_last()

    def _on_backend_changed(self, key, reason):
        if self._syncing:
            return
        self._update_dynamic_visibility()
        self._refresh_summary_and_buttons()
        self._persist_last()

    def _on_task_prop_changed(self, field):
        if self._syncing:
            return
        self._refresh_summary_and_buttons()
        self._save_later()

    @mineprep.retriggerable_delay(0.4)
    def _save_later(self):
        self._persist_last()

    def _on_spin_change(self, value):
        self._on_param_change()

    def _on_check_change(self, checked):
        self._on_param_change()

    def _on_combo_change(self, key, reason):
        self._on_param_change()

    def _on_param_change(self):
        if self._syncing:
            return
        s = self._read_widgets_into_snapshot()
        # 同步分辨率快捷下拉
        w, h = int(s['width']), int(s['height'])
        matched = next((k for k, (rw, rh) in schema.RESOLUTION_PRESETS.items() if (rw, rh) == (w, h)), 'custom')
        self._syncing = True
        try:
            self._safe_combo_select(self._res_preset, matched, 'custom')
        finally:
            self._syncing = False
        self._update_dynamic_visibility()
        self._refresh_summary_and_buttons()
        self._save_later()

    def _update_gpu(self, refresh=False):
        s = self._snapshot
        auto = (s and s.get('hardware') == 'auto' and s['video'] == 1 and
                str(self._kind.get_selected_option()) == 'animation' and
                ops.encoding.routing(dict(s, platform=unreal.GameplayStatics.get_platform_name()))['ffmpeg'])
        self._gpu_name.hide(not auto)
        self._gpu_refresh.hide(not auto)
        if not auto:
            self._gpu_probe = self._gpu_key = None
            return
        key = (s['codec'], s['chroma'])
        if not refresh and key == self._gpu_key:
            return
        self._gpu_key = key
        from . import video
        current = dict(s, **ops._runtime_settings())
        probe = gpu.request(video.ffmpeg_path(current), current, refresh)
        if probe is not self._gpu_probe:
            self._gpu_probe = probe
            self._show_gpu(probe)

    @mineprep.asynctask
    def _show_gpu(self, probe):
        if not probe.done():
            self._gpu_name.set_text(i18n('检测中…', 'Detecting…'))
        while self._gpu_probe is probe and not probe.done():
            yield 0.1
        if self._gpu_probe is probe:
            index = probe.result()
            self._gpu_name.set_text(gpu.LABELS[index] if index is not None else i18n('找不到 FFmpeg', 'FFmpeg missing'))

    def _update_dynamic_visibility(self):
        s = self._snapshot or schema.DEFAULT_SETTINGS
        kind = str(self._kind.get_selected_option())
        is_anim = kind == 'animation'
        is_hdr_jpg = kind == 'hdr'
        cmode = schema.effective_color_mode(s)
        vmode = schema.view_mode_of(s)
        is_stereo = int(s.get('stereo', 0)) == 1
        is_pano = int(s.get('vr', 0)) == 1
        is_v2 = bool(self._caps.get('pano_v2'))
        layout_key = str(s.get('pano_layout', 'cubemap'))

        # 任务级可见性
        self._frame_row.hide(is_anim)
        self._hdr_row.hide(not is_hdr_jpg)
        self._fps_row.hide(not is_anim)
        self._fps_value.set_is_enabled(int(s.get('custom_fps', 0)) == 1)
        self._color_row.hide(is_hdr_jpg)
        self._filmic_row.hide(is_hdr_jpg or cmode != 'filmic_hdr')
        mrg_reason = schema.mrg_unsupported_reason(s, kind=kind)
        self._backend.set_is_enabled(not mrg_reason)
        if mrg_reason:
            if str(self._backend.get_selected_option()) != 'MRQ':
                self._backend.set_selected_option('MRQ')
            self._backend.set_tool_tip_text(mrg_reason)
        else:
            self._backend.set_tool_tip_text(
                i18n('MRQ：全景、立体、Filmic HDR、显式超分与分层；MRG：普通平面动画与基础单目全景。',
                     'MRQ: panorama, stereo, Filmic HDR, explicit upscalers & layers. MRG: flat & basic mono panorama.'))

        # 全景与 3D 可见性（HDR JPG 增益图固定仅支持普通平面 2D）
        self._pano_hdr_note.hide(not is_hdr_jpg)
        self._view_mode_row.hide(is_hdr_jpg)
        self._stereo_box.hide(is_hdr_jpg or not is_stereo)
        self._size_label.set_text(i18n('每眼尺寸', 'Per eye') if is_stereo and not is_hdr_jpg else i18n('分辨率', 'Resolution'))
        self._conv_wrap.hide(is_hdr_jpg or vmode != 'flat_3d')
        graph = str(self._backend.get_selected_option()) == 'MRG'
        self._mrq_warm.hide(graph or is_hdr_jpg)
        self._sync_row.hide(graph or is_hdr_jpg or self._engine_warm.get_value() < 1)
        self._graph_row.hide(not graph or is_hdr_jpg)
        self._hdr_warm_row.hide(not is_hdr_jpg)
        self._first_row.hide(not is_anim or not ops.encoding.supports_first_frame(
            dict(s, platform=unreal.GameplayStatics.get_platform_name(), single_frame=False)))
        self._hfov_label.hide(graph)
        self._pano_hfov.hide(graph)
        self._custom_proj_box.hide(is_hdr_jpg or not (vmode == 'fisheye_custom' and is_v2))
        proj = str(s.get('pano_projection', 'fisheye_equidistant'))
        self._fisheye_row.hide(proj not in ('fisheye_equidistant', 'fisheye_equisolid'))
        self._bounds_box.hide(proj not in ('equirect_custom', 'cylindrical'))
        self._pano_adv_box.hide(is_hdr_jpg or not (is_pano and is_v2))
        self._pano_tip.hide(is_hdr_jpg or not is_pano)
        if is_pano and is_stereo != self._layout_stereo:
            self._build_layout_combo(is_stereo, layout_key)
        self._cubemap_row.hide(layout_key != 'cubemap')
        self._front_row.hide(not (self._caps.get('front_scale') and not is_hdr_jpg and is_pano and proj == 'equirect180' and layout_key == 'cubemap'))
        self._grid_box.hide(layout_key != 'pane_grid')
        if graph and is_pano:
            cols, rows = schema.graph_steps(s)
            if (cols, rows) != (s['pano_h_steps'], s['pano_v_steps']):
                self._syncing = True
                try:
                    self._h_steps.set_value(cols)
                    self._v_steps.set_value(rows)
                    s.update(pano_h_steps=cols, pano_v_steps=rows)
                finally:
                    self._syncing = False
        self._pole_row.hide(not (is_stereo and layout_key == 'pane_grid'))

        # 超分与显存优化 CVar 实时清单
        tier = self._upscaler_tier_key_of(s)
        uses_ai_upscaler = tier.startswith(('dlss:', 'fsr:'))
        self._vram_opt.set_is_enabled(not uses_ai_upscaler)
        vram_opt = schema.tsr_vram_cvars(s)
        cvar_lines = []
        if uses_ai_upscaler:
            _, qk = tier.split(':', 1)
            sp = (self._caps.get('dlss_modes', {}).get(qk, (True, schema.UPSCALER_QUALITY_FALLBACK_SP.get(qk, 66.7)))[1]
                  if tier.startswith('dlss:') else schema.UPSCALER_QUALITY_FALLBACK_SP.get(qk, 66.7))
            cvar_lines.append(f'r.ScreenPercentage = {sp:g}')
        elif tier == 'tsr':
            cvar_lines.extend(['AntiAliasing = TSR (Override)', 'r.ScreenPercentage = 100'])
        cvar_lines.extend(f'{key} = {value:g}' for key, value in vram_opt.items())
        if vram_opt and 'r.TSR.AlphaChannel' not in vram_opt:
            cvar_lines.append(i18n('# r.TSR.AlphaChannel 跳过（当前含 Alpha 通道）'))
        self._cvar_card.hide(not cvar_lines)
        if cvar_lines:
            self._cvar_text.set_text(join_text(*cvar_lines, sep='\n'))

        # 输出与编码可见性
        self._update_gpu()
        self._video_flags_row.hide(not is_anim)
        self._video_box.hide(not (is_anim and int(s.get('video', 1)) == 1))
        self._img_transcode_row.hide(is_hdr_jpg or (is_anim and int(s.get('video', 1)) == 1))

        # 分层状态提示
        al, dl = len(s.get('actor_layers') or ()), len(s.get('data_layers') or ())
        if al or dl:
            self._layers_note.set_text(i18n('已保留分层列表：{al} 个 Actor 层 / {dl} 个数据层。').format(al=al, dl=dl))
        else:
            self._layers_note.set_text(i18n('在主面板设置分层，点击「更新配置」同步。'))

        # 更新各折叠组标题右侧的状态标签
        color = i18n('HDR JPG 增益图') if is_hdr_jpg else self._color_options().get(cmode, cmode)
        self._sections['basic']['badge'].set_text(join_text(f"{int(s['width'])}×{int(s['height'])}", color))
        v_badge = i18n('平面 2D · 增益图') if is_hdr_jpg else self._view_mode_options().get(vmode, vmode)
        if not is_hdr_jpg and is_pano and is_v2:
            v_badge = join_text(v_badge, 'Cubemap' if layout_key == 'cubemap' else 'ODS' if is_stereo else 'PaneGrid')
        self._sections['pano']['badge'].set_text(v_badge)
        up_badge = self._upscaler_tier_options().get(tier, tier)
        if vram_opt:
            up_badge = join_text(up_badge, i18n('低显存'))
        self._sections['upscaler']['badge'].set_text(up_badge)
        if is_anim and int(s.get('video', 1)) == 1:
            out_badge = f"{ops.encoding.CODECS[int(s.get('codec', 1))]} {str(s.get('container', 'mp4')).upper()}"
            if int(s.get('background_encode', 1)) == 1:
                out_badge = join_text(out_badge, i18n('后台'))
        else:
            out_badge = s['image_transcode'] if s.get('image_transcode', 'No') != 'No' else i18n('图片序列')
        self._sections['output']['badge'].set_text(out_badge)
        adv_tag = str(self._backend.get_selected_option())
        if int(s.get('layers', 0)) == 1:
            adv_tag = join_text(adv_tag, i18n('分层'))
        self._sections['advanced']['badge'].set_text(adv_tag)
        if self._preview_img:
            shown = dict(s, vr=0, stereo=0) if is_hdr_jpg else s
            w, h = int(s['width']), int(s['height'])
            fmt = s['stereo_format'] if shown['stereo'] else -1
            dims = f"{w * (2 if fmt == 1 else 1)} × {h * (2 if fmt == 2 else 1)}"
            if fmt == 0:
                dims += ' × 2'
            self._preview_title.set_text(join_text(v_badge, dims, sep='    '))
            info, status = preview_diagram.capture_info(shown, kind=kind)
            if shown['vr'] == 1 and proj == 'equirect180' and w != h:
                info = join_text(info, i18n('建议每眼使用 1:1 画幅', 'Use 1:1 per eye'))
                status = 'warn'
            elif shown['vr'] == 1 and proj == 'equirect360' and w != 2*h:
                info = join_text(info, i18n('建议使用 2:1 画幅', 'Use 2:1'))
                status = 'warn'
            self._preview_info.set_text(info)
            self._preview_info.set_color_and_opacity(unreal.SlateColor(MUTED if status == 'ok' else WARN))
            sig = preview_diagram.diagram_signature(shown, kind=kind)
            if sig != self._preview_sig:
                self._draw_preview(dict(shown), kind, sig)
            else:
                self._draw_preview.cancel()

    @mineprep.retriggerable_delay(0.12)
    def _draw_preview(self, s, kind, sig):
        img = preview_diagram.render_diagram_image(s, width=1280, height=496, kind=kind)
        if img is None:
            return
        try:
            tex = mineprep.update_texture(
                self._preview_tex, img,
                filter=unreal.TextureFilter.TF_BILINEAR,
            )
            if tex:
                self._preview_sig = sig
                if tex is not self._preview_tex:
                    self._preview_tex = tex
                    self._preview_img.target.set_brush_resource_object(tex)
                self._preview_img.target.set_color_and_opacity(unreal.LinearColor(1, 1, 1, 1))
        except Exception as exc:
            mineprep.warn('RenderPanel preview', exc)

    def _persist_last(self):
        if self._snapshot is None or getattr(self, '_editing_queue_id', None) is not None:
            return
        try:
            s = deepcopy(self._snapshot)
            if self.task_settings.Sequence:
                s['sequence'] = self.task_settings.Sequence.get_path_name()
            s['name'] = str(self.task_settings.Output or s.get('name', 'MC'))
            s['frame'] = int(self.task_settings.Frame)
            schema.save_last_settings(
                Path(unreal.Paths.project_dir()).resolve(), s,
                kind=str(self._kind.get_selected_option()),
                backend=str(self._backend.get_selected_option()))
        except Exception:
            pass

    def _sync_current_sequence(self):
        current = unreal.LevelSequenceEditorBlueprintLibrary.get_current_level_sequence()
        if not current:
            raise RuntimeError(i18n('当前 Sequencer 未打开关卡序列'))
        self.task_settings.Sequence = current
        self.task_settings.Frame = ops.current_frame(dict(sequence=current.get_path_name()))
        self._refresh_summary_and_buttons()
        self._persist_last()

    def _auto_name(self):
        s = self._read_widgets_into_snapshot()
        sequence = self.task_settings.Sequence
        title = sequence.get_name() if sequence else ops._map_path().rsplit('/', 1)[-1]
        rate = (sequence or ops._sequence(ops._TEMP_SEQUENCE)).get_display_rate()
        fps = s['fps_value'] if int(s['custom_fps']) == 1 else rate.numerator / rate.denominator
        s['name'] = str(self.task_settings.Output or s.get('name', ''))
        result = schema.build_output_name(s, title, fps)
        self.task_settings.Output = result
        s['name'] = result
        self._persist_last()

    def _cursor(self):
        if self.task_settings.Sequence:
            self.task_settings.Frame = ops.current_frame(dict(sequence=self.task_settings.Sequence.get_path_name()))

    def _refresh_cache(self):
        root = Path(unreal.Paths.project_dir()).resolve()
        self._cache_rows.clear_children()
        kinds = {'RenderPanelVideo': i18n('视频', 'Video'), 'RenderPanelImages': i18n.cache.image_seq('图片序列', 'Image sequence'),
                 'RenderPanelStill': i18n('静帧', 'Still'), 'RenderPanelHDR': 'HDR'}
        self._cache_paths = sorted(render_cache.jobs(root), key=lambda p: p.stat().st_mtime, reverse=True)
        busy = bool(ops._active or ops._background or ops._batch_owner)
        self._cache_busy = busy
        total = 0
        for path in self._cache_paths:
            n = render_cache.size(path)
            total += n
            row = self._cache_rows.row(padding=(0, 1))
            name = render_cache.video_name(path)
            row.text(name or kinds[path.parent.name], size=10, fill=1, align=(1, 2), tooltip=str(path), clip=True)
            row.text(render_cache.display_size(n), size=9, color=MUTED, align=(3, 2), tooltip=path.name)
            row.button(i18n('打开目录', 'Open folder'), size=9, on_clicked=self._click(mineprep.startfile, str(path)))
            if name:
                row.button(i18n('重新编码', 'Re-encode'), size=9, on_clicked=self._click(self._reencode, path),
                           tooltip=i18n('使用左侧编码设置，保留原帧率和缓存。输出到 MovieRenders/Recovered。',
                                        'Use the current encoder settings and original frame rate. Keep the cache and export to MovieRenders/Recovered.')).set_is_enabled(not busy)
            row.button(i18n('清理', 'Clear'), size=9, on_clicked=self._click(self._clear_cache, path)).set_is_enabled(not busy)
        self._cache_clear.set_is_enabled(bool(self._cache_paths) and not busy)
        self._cache_note.set_text(i18n('渲染或编码中，暂不可清理', 'Busy. Cleanup paused.') if busy else
                                  '' if self._cache_paths else i18n('暂无缓存', 'Cache is empty'))
        self._sections['cache']['badge'].set_text(i18n('{count} 项 · {size}', '{count} jobs · {size}').format(
            count=len(self._cache_paths), size=render_cache.display_size(total)))

    def _clear_cache(self, path=None):
        paths = [path] if path else self._cache_paths
        if not mineprep.dialog(i18n('清理渲染缓存', 'Clear render cache'),
                               i18n('删除 {n} 项缓存中的原图和日志？成品不会删除。此操作无法撤销。',
                                    'Delete source frames and logs for {n} jobs? Outputs will be kept. This cannot be undone.').format(n=len(paths)),
                               default=False):
            return
        ops._idle_subsystem()
        if ops._background:
            raise RuntimeError(i18n('请等待后台编码完成。', 'Wait for background encoding to finish.'))
        render_cache.clear(Path(unreal.Paths.project_dir()), paths)
        self._refresh_cache()

    def _reencode(self, path):
        from . import video
        video.reencode(path, self._read_widgets_into_snapshot())
        self._refresh_cache()

    def _toggle_tools(self):
        visible = self._tools.is_visible()
        self._tools.hide(visible)
        self._tools_button.children[0].set_text(
            i18n('▶ 合成HDR JPG图片', '▶ Compose HDR JPG') if visible
            else i18n('▼ 合成HDR JPG图片', '▼ Compose HDR JPG'))

    def _refresh_summary_and_buttons(self):
        s, sequence = self._snapshot, self.task_settings.Sequence
        if s and sequence:
            rate = sequence.get_display_rate()
            seq_fps = rate.numerator / rate.denominator
            fps = int(s['fps_value']) if int(s['custom_fps']) == 1 else seq_fps
            self._fps_hint.set_text(i18n('序列 {fps} fps').format(fps=f'{seq_fps:g}'))
            kind = str(self._kind.get_selected_option())
            summary = schema.summarize_settings(s, seq_fps if kind == 'still' else fps, kind=kind)
            self._summary.set_text(summary)
            self._summary.set_tool_tip_text(unreal.Text('{0}\n{1}: {2}\n{3}: {4}').format(
                summary, i18n('地图'), s.get('map', ''), i18n('序列'), sequence.get_path_name()))
        else:
            self._summary.set_text('')
            self._fps_hint.set_text('')
        if self.store is None:
            return
        state = batch.get_state()
        busy = state['running'] or ops._active is not None
        missing_sequence = bool(self._snapshot) and self.task_settings.Sequence is None
        kind = str(self._kind.get_selected_option())
        face_err = schema.capture_error(s, str(self._backend.get_selected_option())) if s and kind != 'hdr' else ''
        blocked = missing_sequence or bool(face_err)
        self._add_button.set_is_enabled(not blocked)
        self._save_edit_button.set_is_enabled(not blocked)
        self._render_button.set_is_enabled(not busy and ops._batch_owner is None and not blocked)
        notice_text = face_err or self._message or state['error'] or (
            i18n('请选择带相机切换轨道的序列') if missing_sequence else '')
        self._notice.set_text(notice_text)
        self._notice.hide(not bool(str(notice_text)))

    # ------------------------------------------------------------------
    # 任务打包与提交
    # ------------------------------------------------------------------
    def _task_data(self):
        if self._snapshot is None:
            raise ValueError(i18n('请先加载参数或选择预设', 'Load settings or select a preset.'))
        if hasattr(self, '_width'):
            self._read_widgets_into_snapshot()
        s = deepcopy(self._snapshot)
        sequence = self.task_settings.Sequence
        if not sequence:
            raise ValueError(i18n('请选择序列', 'Select a sequence.'))
        path = sequence.get_path_name()
        base = self._snapshot or {}
        s.update(sequence=path, name=self.task_settings.Output,
                 sequence_fallback=base.get('sequence_fallback', '') if path == base.get('sequence') else '')
        if not ops._sequence(s['sequence']).find_tracks_by_type(unreal.MovieSceneCameraCutTrack):
            if (self._source != 'current' and self.store.preset(self._source).get('context') == 'current'
                    and str(self._kind.get_selected_option()) == 'animation'):
                raise ValueError(i18n('指定序列没有相机切换轨道'))
            s.update(sequence=ops._TEMP_SEQUENCE, sequence_fallback='missing_camera_cut')
        frame = self.task_settings.Frame
        if s.get('sequence_fallback'):
            frame = 0
            self.task_settings.Sequence = ops._sequence(s['sequence'])
            self.task_settings.Frame = 0
        kind = str(self._kind.get_selected_option())
        if kind == 'hdr':
            # UI 在 HDR JPG 模式下已锁定为平面 2D，提交时同步清除全景/立体字段
            s['vr'] = 0
            s['stereo'] = 0
            s = hdr.capture_settings(self._hdr_options(), settings=s, frame=frame)
        elif kind == 'still':
            s = ops.still_settings(s, frame)
        ops.encoding.output_name(s['name'])
        backend = 'MRQ' if kind == 'hdr' else str(self._backend.get_selected_option())
        error = schema.job_error(s, backend, kind)
        if error:
            raise ValueError(error)
        self._snapshot = deepcopy(s)
        return kind, backend, s

    def _enqueue(self):
        kind, backend, s = self._task_data()
        self._persist_last()
        label = (str(name_text(self.store.preset(self._source)))
                 if self._source != 'current' else ops.encoding.output_name(s['name'])[1])
        return batch.edit_queue('enqueue_settings', label, backend, s, kind=kind,
                                preset_id=None if self._source == 'current' else self._source)

    def _render_now(self):
        ops._idle_subsystem()
        kind, backend, settings = self._task_data()
        self._persist_last()
        if kind == 'hdr':
            return hdr._start_pair(settings)
        return ops._start_animation(settings, backend, kind=kind)

    def _save_preset(self, overwrite=False):
        kind, backend, s = self._task_data()
        self._source = self.store.save_preset(
            str(self._preset_name.get_text()), backend, s,
            self._source if overwrite and self._source != 'current' else None, kind=kind)
        self._refresh_sources()
        self._load_source()
        self._manage.hide(True)

    def _rename_preset(self):
        self.store.rename_preset(self._source, str(self._preset_name.get_text()))
        self._refresh_sources()

    def _delete_preset(self):
        self.store.delete_preset(self._source)
        self._source = 'current'
        self._refresh_sources()
        self._manage.hide(True)

    def _toggle_item(self, item_id):
        def changed(value):
            self._click(batch.edit_queue, 'update_item', item_id, enabled=bool(value))()
        return changed

    # ------------------------------------------------------------------
    # 右栏队列渲染（仅队列或运行状态变更时触发，编辑参数不再重建队列）
    # ------------------------------------------------------------------
    def refresh_queue(self):
        if (self._sections['cache']['body'].is_visible()
                and self._cache_busy != bool(ops._active or ops._background or ops._batch_owner)):
            self._refresh_cache()
        if self.store is None:
            self._notice.set_text(self._message)
            self._notice.hide(not bool(str(self._message)))
            for button in (self._add_button, self._render_button, self._start_button):
                button.set_is_enabled(False)
            return
        state = batch.get_state()
        busy = state['running'] or ops._active is not None
        pending = sum(item['enabled'] and item['state'] == 'pending' for item in self.store.queue)
        self._queue_heading.set_text(i18n('队列 · {count}', 'Queue · {count}').format(count=len(self.store.queue)))
        self._queue_box.hide(not self.store.queue)
        self._empty_queue.hide(bool(self.store.queue))
        offset = self._queue_scroll.get_scroll_offset()
        self._queue_area.clear_children()
        rates = {}
        for index, item in enumerate(self.store.queue):
            active = item['id'] in state['active_ids']
            s, kind = item['settings'], item.get('kind', 'animation')
            card = self._queue_area.border(color=CARD_BG, padding=(0, 2)).col(padding=(6, 4))
            head = card.row(padding=0)
            check = head.checkbox(align=(1, 2), padding=(0, 0, 4, 0), tooltip=i18n('启用任务', 'Enable job'))
            check.set_is_checked(item['enabled'])
            check.set_is_enabled(not active)
            check.on_check_state_changed.add_callable(self._toggle_item(item['id']))
            output_name = item.get('output_name', s['name'])
            seq_short = s['sequence'].rsplit('/', 1)[-1].split('.')[0]
            title = head.text(f"{index + 1}. {output_name}", size=10, fill=1, align=(1, 2), clip=True,
                              tooltip=join_text(output_name, item['label'], s['sequence'], sep='\n'), padding=0)
            title.set_text_overflow_policy(unreal.TextOverflowPolicy.MIDDLE_ELLIPSIS)
            if kind == 'animation':
                if s['sequence'] not in rates:
                    asset = unreal.load_asset(s['sequence'])
                    rate = asset.get_display_rate() if asset else None
                    rates[s['sequence']] = rate.numerator / rate.denominator if rate else None
                fps = int(s['fps_value']) if int(s['custom_fps']) == 1 else rates[s['sequence']]
                detail = f'{fps:g} fps' if fps is not None else '—'
            else:
                detail = f"F{int(s['frame'])}"
            vmode = schema.view_mode_of(s)
            vtag = {'vr180_stereo': 'VR180', 'pano360_mono': '360°', 'pano360_stereo': '360°3D',
                    'flat_3d': '3D', 'fisheye_custom': i18n('鱼眼/全景')}.get(vmode, '')
            spec = join_text(KINDS[kind], item['backend'], f"{int(s['width'])}×{int(s['height'])}", detail)
            if vtag:
                spec = join_text(spec, vtag)
            encoding_now = any(job.get('queue_id') == item['id'] and job.get('render_released')
                               for job in ops._background.values())
            status_text = i18n('编码中', 'Encoding') if encoding_now else STATES[item['state']]
            retryable = item['state'] not in ('pending', 'running', 'completed')
            head.text(status_text, size=9, align=(3, 2), padding=(6, 0, 2, 0),
                      color=WARN if retryable else CVAR_COLOR if active else MUTED)
            if retryable:
                head.sizebox(width=26, padding=(1, 0)).button(
                    '↻', size=10, padding=0, tooltip=i18n('重试', 'Retry'),
                    on_clicked=self._click(batch.edit_queue, 'requeue', item['id']))
            footer = card.row(padding=(0, 3, 0, 0))
            details = footer.text(spec, size=9, color=MUTED, fill=1, align=(1, 2), padding=(0, 0, 6, 0),
                                  clip=True, tooltip=join_text(seq_short, spec, sep='\n'))
            details.set_text_overflow_policy(unreal.TextOverflowPolicy.ELLIPSIS)
            actions = footer.row(align=(3, 2), padding=0)
            actions.sizebox(width=42, padding=(1, 0)).button(
                i18n('编辑', 'Edit'), size=9, padding=0,
                tooltip=i18n('载入到左栏编辑参数', 'Load into left editor'),
                on_clicked=self._click(self._edit_queue_item, item['id'])).set_is_enabled(not active)
            for label, tip, action, args, allowed, width in (
                ('📋', i18n('复制任务', 'Duplicate'), 'copy_item', (), True, 28),
                ('↑', i18n('上移'), 'move_item', (-1,), not active and index > 0, 26),
                ('↓', i18n('下移'), 'move_item', (1,), not active and index < len(self.store.queue) - 1, 26),
                ('×', i18n('移除'), 'remove_item', (), not active, 26)):
                actions.sizebox(width=width, padding=(1, 0)).button(
                    label, size=9, padding=0, tooltip=tip,
                    on_clicked=self._click(batch.edit_queue, action, item['id'], *args)).set_is_enabled(allowed)
            actions.sizebox(width=28, padding=(1, 0)).button(
                '📁', size=10, padding=0, tooltip=i18n('打开输出目录'),
                on_clicked=self._click(self._open_output, item['id']))
            if item.get('error'):
                error = item['error']
                self._queue_area.text(error.splitlines()[0][:180], size=9, wrap=True, tooltip=error, color=WARN)
        self._queue_scroll.set_scroll_offset(offset)
        self._start_button.set_is_enabled(pending > 0 and not busy and ops._batch_owner is None)
        self._stop_button.hide(not state['running'])
        self._stop_button.set_is_enabled(not state['stopping'])
        self._clear_button.set_is_enabled(any(item['state'] not in ('pending', 'running') for item in self.store.queue))
        if state['running']:
            progress = i18n('第 {index} / {total} 项 · {current}').format(
                index=state['index'], total=state['total'], current=state['current'])
            if state['phase']:
                progress = join_text(progress, state['phase'])
            if state['stopping']:
                progress = join_text(progress, i18n('本项后停止', 'Stop after job'))
        elif ops._active is not None:
            progress = state['phase'] or i18n('正在渲染…')
        else:
            progress = i18n('待渲染 {count} 项', '{count} pending').format(count=pending)
        if state['background_count']:
            progress = join_text(progress, i18n('后台编码 {count}', '{count} background encodes').format(
                count=state['background_count']))
        self._progress.set_text(progress)
        self._refresh_summary_and_buttons()

    def _open_output(self, item_id):
        item = self.store.item(item_id)
        folder = (item.get('result') or {}).get('output_dir')
        if not folder:
            sub, _ = ops.encoding.output_name(item['settings']['name'])
            folder = str(Path(unreal.Paths.project_dir()).resolve() / 'Saved/MovieRenders' / sub)
        if not Path(folder).is_dir():
            raise RuntimeError(i18n('输出目录不存在：{folder}').format(folder=str(folder)))
        mineprep.startfile(folder)

    def _hdr_options(self):
        return {'sdr_quality': int(self.hdr_settings.SDRQuality), 'hdr_quality': int(self.hdr_settings.Quality)}

    def _quality_callback(self, field):
        def changed(value):
            text = str(int(round(value)))
            setattr(self.hdr_settings, field, text)
            for box in self._quality_boxes[field]:
                if int(round(box.get_value())) != int(text):
                    box.set_value(int(text))
        return changed

    def _compose_images(self):
        sdr = mineprep.askopenfilename(title=i18n('选择 SDR 图片'), filetypes=[('SDR', '*.png *.jpg *.jpeg')])
        if not sdr:
            return
        pq = mineprep.askopenfilename(title=i18n('选择已校色的 HDR 图片（PQ / Rec.2020，1000 nit）'),
                                      filetypes=[('HDR', '*.exr *.png *.jpg *.jpeg')])
        if not pq:
            return
        if Path(sdr).resolve() == Path(pq).resolve():
            raise ValueError(i18n('请选择不同的 SDR 和 HDR 图片。', 'Select different SDR and HDR images.'))
        output = Path(sdr).with_name(Path(sdr).stem + '_Gainmap.jpg')
        return hdr.compose_images(sdr, pq, str(output), self._hdr_options())
