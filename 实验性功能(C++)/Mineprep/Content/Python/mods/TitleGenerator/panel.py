"""像素标题生成器 v3 面板界面（克制深灰配色 + 平面 2D 实时预览 + 原地缩略图选材页）。"""
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import re
from threading import Event
import time

import mineprep
import unreal
from mineprep import i18n

from . import catalog, document, font_sheet, ops, preview


# ---------------------------------------------------------------------------
# 视觉样式（克制低饱和 UE 深灰，仅主操作按钮带沉稳蓝）
# ---------------------------------------------------------------------------

ACCENT_PRIMARY = (
    unreal.LinearColor(0.012, 0.068, 0.120, 0.96),
    unreal.LinearColor(0.020, 0.105, 0.180, 1.0),
    unreal.LinearColor(0.008, 0.046, 0.082, 1.0),
)
CHIP_ACTIVE = (
    unreal.LinearColor(0.032, 0.045, 0.060, 0.96),
    unreal.LinearColor(0.045, 0.062, 0.082, 1.0),
    unreal.LinearColor(0.022, 0.032, 0.044, 1.0),
)
CARD_BG = unreal.LinearColor(0.022, 0.022, 0.024, 0.94)
LINE_SEL_BG = unreal.LinearColor(0.034, 0.036, 0.042, 0.98)
PREVIEW_BG = unreal.LinearColor(0.015, 0.016, 0.019, 0.98)
MUTED = unreal.LinearColor(0.60, 0.62, 0.66, 1.0)
BTN_TEXT = unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
WORD_STEP_COLOR = unreal.LinearColor(0.35, 0.9, 0.45, 1.0)
BTN_TEXT_PAD = (3.0, 2.0, 2.0, 2.0)  # 补偿 DefaultEditorFont 右侧字距留白，让按钮文字视觉居中
SUBTLE_ACCENT = unreal.LinearColor(0.55, 0.78, 0.96, 1.0)
WARN_COLOR = unreal.LinearColor(0.95, 0.65, 0.38, 1.0)
_BOOL_PROP_FIELDS = frozenset({
    'UseMidColor', 'TileRandomRot', 'TileRandomMirror',
    'CustomBorder', 'UpdateFade', 'CustomEdge', 'DropShadow',
})


def _make_key(name):
    key = unreal.Key()
    key.import_text(name)
    return key


_KEY_Z = _make_key('Z')
_KEY_Y = _make_key('Y')


def _set_btn_text(btn, text):
    if btn is not None and btn.first is not None:
        btn.first.set_text(text)


def _format_speed(bps):
    bps = float(bps or 0.0)
    if bps >= 1024 * 1024:
        return f'{bps / (1024 * 1024):.1f} MB/s'
    if bps >= 1024:
        return f'{bps / 1024:.0f} KB/s'
    return ''


def _doc_snapshot(doc):
    return json.dumps(doc.to_dict(), sort_keys=True, ensure_ascii=False)


def _safe_filename_stem(text):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', str(text or '').strip()).strip(' .')
    return stem[:48] or 'TitlePreset'


def _btn(parent, text, on_clicked=None, *, size=9, palette=None, text_padding=BTN_TEXT_PAD, **kwargs):
    """统一创建白字、视觉居中的文本按钮。"""
    return parent.button(
        text, size=size, text_color=BTN_TEXT, text_padding=text_padding,
        on_clicked=on_clicked, bg=palette, **kwargs,
    )


def _icon_btn(parent, text, on_clicked, *, tooltip='', size=10, width=26, height=24,
              padding=(1, 0), palette=None, text_color=BTN_TEXT, text_offset=(0.5, 0.0, 0.0, 0.0)):
    box = parent.sizebox(width, height, padding=padding)
    return box.button(text, size=size, text_color=text_color, text_padding=text_offset,
                      compact=True, bg=palette, tooltip=tooltip, on_clicked=on_clicked, align=(0, 0))


def _inner_scrollbox(parent, **kwargs):
    sb = parent.scrollbox(fill=1, align=(0, 0), clip=True, wheel='always', **kwargs)
    sb.target.set_scroll_bar_visibility(unreal.SlateVisibility.VISIBLE)
    return sb


def _check(parent, label, value, on_changed, **kwargs):
    cb = parent.checkbox(label, size=9, on_check_state_changed=lambda v: on_changed(bool(v)), **kwargs)
    cb.set_is_checked(bool(value))
    return cb


def _linear(hex_color):
    s = str(hex_color or '#FFFFFF').lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    vals = [int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    return unreal.LinearColor(*(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in vals), 1.0)


def _hex(value):
    vals = [max(0.0, min(1.0, float(v))) for v in (value.r, value.g, value.b)]
    return '#' + ''.join(
        f'{round((v * 12.92 if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055) * 255):02X}'
        for v in vals
    )


def _line_number(index):
    return chr(0x2460 + index) if 0 <= index < 20 else f'({index + 1})'


# ---------------------------------------------------------------------------
# PropertyGroup
# ---------------------------------------------------------------------------

class TitleInspectorProps(mineprep.PropertyGroup):
    File: unreal.FilePath = (unreal.FilePath(), {'FilePathFilter': 'png,jpg,jpeg'})
    TopColor: unreal.LinearColor = _linear('#FFCF76')
    UseMidColor: bool = False
    MidColor: unreal.LinearColor = (_linear('#FF5511'), {'EditCondition': 'UseMidColor'})
    BottomColor: unreal.LinearColor = _linear('#DA371E')
    GradientAngle: float = (0.0, {'ClampMin': -180.0, 'ClampMax': 180.0, 'UIMin': -180.0, 'UIMax': 180.0})
    EdgeBrightness: float = (35.0, {'ClampMin': 0.0, 'ClampMax': 150.0, 'UIMin': 0.0, 'UIMax': 100.0})
    TileScale: float = (2.0, {'ClampMin': 0.25, 'ClampMax': 16.0, 'UIMin': 0.5, 'UIMax': 8.0})
    TileOffset: unreal.Vector2D = unreal.Vector2D(0.0, 0.0)
    TileRandomRot: bool = False
    TileRandomMirror: bool = False
    Tint: unreal.LinearColor = _linear('#FFFFFF')
    Hue: float = (0.0, {'ClampMin': -180.0, 'ClampMax': 180.0, 'UIMin': -180.0, 'UIMax': 180.0})
    Saturation: float = (100.0, {'ClampMin': 0.0, 'ClampMax': 200.0, 'UIMin': 0.0, 'UIMax': 200.0})
    Brightness: float = (100.0, {'ClampMin': 0.0, 'ClampMax': 200.0, 'UIMin': 20.0, 'UIMax': 180.0})
    OverlayOpacity: float = (100.0, {'ClampMin': 0.0, 'ClampMax': 100.0, 'UIMin': 0.0, 'UIMax': 100.0})
    OverlayColor: unreal.LinearColor = _linear('#FFFFFF')
    CustomBorder: bool = False
    BorderColor: unreal.LinearColor = (_linear('#000000'), {'EditCondition': 'CustomBorder'})
    UpdateFade: bool = False
    OuterFade: float = (50.0, {'ClampMin': 0.0, 'ClampMax': 100.0, 'UIMin': 0.0, 'UIMax': 100.0, 'EditCondition': 'UpdateFade'})
    CustomEdge: bool = False
    EdgeColor: unreal.LinearColor = (_linear('#000000'), {'EditCondition': 'CustomEdge'})
    DropShadow: bool = False
    ShadowColor: unreal.LinearColor = (_linear('#2E2E00'), {'EditCondition': 'DropShadow'})
    ShadowOffset: unreal.Vector2D = (unreal.Vector2D(1.0, -1.0), {'EditCondition': 'DropShadow'})
    ArcTop: float = (0.0, {'ClampMin': -1.0, 'ClampMax': 1.0, 'UIMin': -0.8, 'UIMax': 0.8})
    ArcBottom: float = (0.0, {'ClampMin': -1.0, 'ClampMax': 1.0, 'UIMin': -0.8, 'UIMax': 0.8})
    ArcMove: float = (0.0, {'ClampMin': -1.5, 'ClampMax': 1.5, 'UIMin': -1.0, 'UIMax': 1.0})
    ArcCentre: float = (50.0, {'ClampMin': 0.0, 'ClampMax': 100.0, 'UIMin': 0.0, 'UIMax': 100.0})
    Thickness: float = (1.0, {'ClampMin': 0.05, 'ClampMax': 5.0, 'UIMin': 0.2, 'UIMax': 3.0})
    LetterSpacing: float = (0.0, {'ClampMin': -10.0, 'ClampMax': 40.0, 'UIMin': -4.0, 'UIMax': 16.0})
    RowSpacing: float = (0.0, {'ClampMin': -30.0, 'ClampMax': 100.0, 'UIMin': -10.0, 'UIMax': 40.0})
    LineOffset: unreal.Vector = unreal.Vector(0.0, 0.0, 0.0)
    LineRotation: unreal.Rotator = unreal.Rotator(0.0, 0.0, 0.0)
    LineScale: unreal.Vector = unreal.Vector(1.0, 1.0, 1.0)
    Height: float = (100.0, {'ClampMin': 1.0, 'UIMin': 10.0, 'UIMax': 500.0})
    GlobalEmissive: float = (0.0, {'ClampMin': 0.0, 'ClampMax': 20.0, 'UIMin': 0.0, 'UIMax': 5.0})
    WordEmissive: float = (-1.0, {'ClampMin': -1.0, 'ClampMax': 20.0, 'UIMin': -1.0, 'UIMax': 5.0})
    Location: unreal.Vector = unreal.Vector(0.0, 0.0, 0.0)


class TitlePanelPrefs(mineprep.PropertyGroup):
    _autosave_ = True
    SplitRatio: float = 0.46


OUTPUT_LABELS = {
    'words': ('按词合并', 'By Word'),
    'actors': ('逐字 Actor', 'Per Letter'),
    'merged': ('按行合并', 'By Line'),
    'ism': ('实例 (CPU)', 'Instances (CPU)'),
    'pcg': ('PCG (GPU)', 'PCG (GPU)'),
    'niagara': ('粒子 (GPU)', 'Particles (GPU)'),
}
OUTPUT_HELP = {
    'words': ('每个词生成一个网格体', 'One mesh per word'),
    'actors': ('每个字母单独生成 Actor', 'One Actor per letter'),
    'merged': ('整行合并为单个多材质网格体', 'One multi-material mesh per line'),
    'ism': ('相同字形共用实例化网格体', 'Instanced Static Meshes'),
    'pcg': ('用 PCG 批量生成实例', 'PCG GPU instancing'),
    'niagara': ('用 Niagara 粒子生成实例', 'Niagara GPU particles'),
}
CUSTOM_PRESET_KEY = '__custom__'
PRESET_LABELS = document.BUILTIN_PRESET_LABELS
SOURCE_LABELS = {
    'premade': ('预制贴图', 'Texture'),
    'strip': ('长条纹理', 'Strip'),
    'tileable': ('平铺纹理', 'Tileable'),
    'gradient': ('渐变', 'Gradient'),
    'local': ('本地图片', 'Local File'),
}
LINE_TYPE_LABELS = {
    'top': ('主标题', 'Top'),
    'bottom': ('副标题', 'Update'),
    'small': ('小字', 'Edition'),
    'splash': ('标语', 'Splash'),
}
BLEND_LABELS = {
    'source-over': ('正常', 'Normal'),
    'overlay': ('叠加', 'Overlay'),
    'soft-light': ('柔光', 'Soft Light'),
    'multiply': ('正片叠底', 'Multiply'),
    'screen': ('滤色', 'Screen'),
    'lighter': ('相加', 'Add'),
}
LIGHTING_LABELS = {
    'unlit': ('无光照', 'Unlit'),
    'lit': ('受光', 'Lit'),
}
OVERRIDE_LIGHT_LABELS = {
    'inherit': ('跟随全局', 'Inherit'),
    'unlit': ('无光照', 'Unlit'),
    'lit': ('受光', 'Lit'),
}
COLOR_MODE_LABELS = {
    'off': ('标准调色', 'Standard'),
    'on': ('原色材质', 'True Color Material'),
    'holdout': ('绕过后期 (Holdout)', 'Bypass Post-processing (Holdout)'),
}

PROP_LABELS = {
    'File': ('图片路径', 'Image File'),
    'TopColor': ('顶部颜色', 'Top Color'),
    'UseMidColor': ('中间过渡色', 'Mid Color'),
    'MidColor': ('中间颜色', 'Mid Color'),
    'BottomColor': ('底部颜色', 'Bottom Color'),
    'GradientAngle': ('渐变角度', 'Angle'),
    'EdgeBrightness': ('侧面亮度 (%)', 'Side Brightness (%)'),
    'TileScale': ('缩放', 'Scale'),
    'TileOffset': ('平铺偏移', 'Tile Offset'),
    'TileRandomRot': ('随机旋转', 'Random Rotation'),
    'TileRandomMirror': ('随机镜像', 'Random Mirror'),
    'Tint': ('整体染色', 'Tint'),
    'Hue': ('色相', 'Hue'),
    'Saturation': ('饱和度 (%)', 'Saturation (%)'),
    'Brightness': ('亮度 (%)', 'Brightness (%)'),
    'OverlayOpacity': ('不透明度 (%)', 'Opacity (%)'),
    'OverlayColor': ('叠加颜色', 'Overlay Color'),
    'CustomBorder': ('自定义描边色', 'Custom Outline'),
    'BorderColor': ('描边颜色', 'Outline Color'),
    'UpdateFade': ('深度暗底', 'Depth Fade'),
    'OuterFade': ('暗底强度 (%)', 'Fade (%)'),
    'CustomEdge': ('自定义侧边色', 'Custom Edge'),
    'EdgeColor': ('侧边颜色', 'Edge Color'),
    'DropShadow': ('像素投影', 'Drop Shadow'),
    'ShadowColor': ('投影颜色', 'Shadow Color'),
    'ShadowOffset': ('投影偏移 (px)', 'Shadow Offset (px)'),
    'ArcTop': ('上缘弧度', 'Top Arc'),
    'ArcBottom': ('下缘弧度', 'Bottom Arc'),
    'ArcMove': ('整字弧度', 'Lift Arc'),
    'ArcCentre': ('弧心 (%)', 'Center (%)'),
    'Thickness': ('厚度倍率', 'Depth'),
    'LetterSpacing': ('字距', 'Spacing'),
    'RowSpacing': ('行距', 'Row Gap'),
    'LineOffset': ('偏移', 'Offset'),
    'LineRotation': ('旋转', 'Rotation'),
    'LineScale': ('缩放', 'Scale'),
    'Height': ('字高 (cm)', 'Height (cm)'),
    'GlobalEmissive': ('自发光', 'Emissive'),
    'WordEmissive': ('自发光覆写', 'Emissive Override'),
    'Location': ('位置', 'Location'),
}


def _prop_label(name):
    pair = PROP_LABELS.get(name)
    return i18n(*pair) if pair else name


def _draft_path():
    return catalog.cache_dir() / 'draft_v3.json'


def _render_async(doc, previous):
    return (yield from mineprep.asyncthread(preview.render_frame)(doc, sprites_by_id=previous))


class TitleGenerator(mineprep.Mod):
    _label_ = i18n('像素标题生成器', 'Pixel Title Generator')
    _unique_ = True

    def __init__(self, context=None):
        self.prefs = TitlePanelPrefs()
        self.props = TitleInspectorProps()
        self._split_ratio = max(0.28, min(0.68, float(self.prefs.SplitRatio)))

        self._doc, initial_preset = self._load_draft()
        self._preset_choice = initial_preset or CUSTOM_PRESET_KEY
        self._preset_entries = []
        self._clean_snapshot = _doc_snapshot(self._doc)
        self._sel_line_id = self._doc.lines[0].id
        self._sel_word_id = self._doc.lines[0].words[0].id
        self._linked_root = None
        self._history = document.TitleHistory(self._capture_history_state())

        self._sections = {}
        self._section_open = {'text': True, 'texture': True, 'overlay': False, 'form': False, 'scene': False}
        self._syncing = False
        self._runner = None
        self._action = ''
        self._refresh_runner = None
        self._refresh_cancel = None
        self._refresh_progress = {}
        self._status_msg = ''

        self._preview_job = None
        self._preview_frame = None
        self._preview_tex = None
        self._preview_dirty_at = 0.0
        self._draft_dirty_at = 0.0
        self._frame_height = None
        self._thumb_cache = {}

        self._picker_kind = None
        self._picker_query = ''
        self._picker_cat = 'ALL'
        self._picker_cards = []
        self._picker_page = None
        self._right_switcher = None

        super().__init__(context)
        self._ticker = mineprep.tick(0.08)(self._watch)()

    # ------------------------------------------------------------------
    # 草稿与当前选中项同步
    # ------------------------------------------------------------------
    def _load_draft(self):
        dp = _draft_path()
        if dp.is_file():
            try:
                return document.TitleDocument.from_dict(json.loads(dp.read_text(encoding='utf-8'))), ''
            except Exception:
                pass
        return document.default_document()

    def _is_doc_dirty(self):
        return _doc_snapshot(self._doc) != self._clean_snapshot

    def _mark_clean(self):
        self._clean_snapshot = _doc_snapshot(self._doc)

    def _save_draft_now(self):
        try:
            mineprep.atomic_write(_draft_path(), json.dumps(self._doc.to_dict(), ensure_ascii=False, indent=2))
        except OSError:
            pass

    def _capture_history_state(self):
        root_path, title_id = '', ''
        if self._is_linked_valid():
            root_path = self._linked_root.get_path_name()
            kind, tid, _ = ops._parse_root_tag(self._linked_root)
            title_id = tid if kind == 'v3' else ''
        return {
            'doc': self._doc.to_dict(),
            'sel_line_id': self._sel_line_id,
            'sel_word_id': self._sel_word_id,
            'preset_choice': self._preset_choice,
            'linked_root_path': root_path,
            'linked_title_id': title_id,
        }

    def _sync_history_buttons(self):
        busy = self._runner is not None
        if hasattr(self, '_btn_undo'):
            self._btn_undo.set_is_enabled((not busy) and self._history.can_undo)
        if hasattr(self, '_btn_redo'):
            self._btn_redo.set_is_enabled((not busy) and self._history.can_redo)

    def _apply_history_state(self, state, *, status_text):
        doc = document.TitleDocument.from_dict(state['doc'])
        self._doc = doc
        self._sel_line_id = state.get('sel_line_id') or doc.lines[0].id
        self._sel_word_id = state.get('sel_word_id') or doc.lines[0].words[0].id
        self._current()  # 兜底确保选中的行与词有效
        self._preset_choice = state.get('preset_choice') or CUSTOM_PRESET_KEY
        root_path = state.get('linked_root_path') or ''
        expected_tid = state.get('linked_title_id') or ''
        restored_root = None
        if root_path:
            try:
                cand = unreal.find_object(None, root_path)
                if mineprep.is_valid(cand):
                    kind, tid, _ = ops._parse_root_tag(cand)
                    if kind == 'v3' and (not expected_tid or tid == expected_tid):
                        restored_root = cand
            except Exception:
                restored_root = None
        self._linked_root = restored_root
        self._picker_kind = None
        self._status_msg = ''
        self._rebuild_preset_combo()
        self._sync_footer_fields()
        self._refresh_controls()
        self._sync_update_button()
        self._sync_history_buttons()
        self._mark_dirty(preview_now=True, record_history=False)
        self._status.set_text(status_text)
        self._status.set_color_and_opacity(unreal.SlateColor(MUTED))

    def _undo(self):
        if self._runner is not None:
            return
        state = self._history.undo()
        if state is not None:
            self._apply_history_state(state, status_text=i18n('已撤销', 'Undone'))

    def _redo(self):
        if self._runner is not None:
            return
        state = self._history.redo()
        if state is not None:
            self._apply_history_state(state, status_text=i18n('已恢复', 'Redone'))

    def on_key_down(self, key):
        same = unreal.InputLibrary.equal_equal_key_key
        mods = unreal.InputLibrary.get_modifier_keys_state()
        ctrl = unreal.InputLibrary.modifier_keys_state_is_control_down(mods)
        shift = unreal.InputLibrary.modifier_keys_state_is_shift_down(mods)
        alt = unreal.InputLibrary.modifier_keys_state_is_alt_down(mods)
        if ctrl and not alt:
            if same(key, _KEY_Z):
                if shift:
                    self._redo()
                else:
                    self._undo()
                return
            if same(key, _KEY_Y) and not shift:
                self._redo()
                return
        super().on_key_down(key)

    def _mark_dirty(self, *, preview_now=False, scene_only=False, record_history=True, merge_key=None):
        now = time.monotonic()
        self._draft_dirty_at = now + 0.4
        if not scene_only:
            self._preview_dirty_at = now if preview_now else (now + 0.06)
        if record_history:
            self._history.push(self._capture_history_state(), merge_key=merge_key, now=now)
            self._sync_history_buttons()
        self._update_badges()

    def _current(self):
        line, word = self._doc.find_word(self._sel_line_id, self._sel_word_id)
        if line is None:
            line = self._doc.lines[0]
            self._sel_line_id = line.id
            word = line.words[0]
            self._sel_word_id = word.id
        elif word is None:
            word = line.words[0]
            self._sel_word_id = word.id
        return line, word

    def _effective_font(self, line, word):
        return word.font or line.font or catalog.DEFAULT_FONT

    def _sync_props_from_selection(self):
        self._syncing = True
        try:
            line, word = self._current()
            p = self.props
            stops = word.stops or [{'colour': '#FFCF76', 'position': 0}, {'colour': '#DA371E', 'position': 100}]
            p.File = unreal.FilePath(file_path=word.local_file or '')
            p.TopColor = _linear(stops[0]['colour'])
            p.BottomColor = _linear(stops[-1]['colour'])
            if len(stops) >= 3:
                p.UseMidColor = True
                p.MidColor = _linear(stops[1]['colour'])
            else:
                p.UseMidColor = False
            p.GradientAngle = float(word.gradient_angle)
            p.EdgeBrightness = float(word.edge_brightness)

            p.TileScale = float(word.tileable_scale)
            p.TileOffset = unreal.Vector2D(float(word.tileable_x_offset), float(word.tileable_y_offset))
            p.TileRandomRot = bool(word.tileable_random_rot)
            p.TileRandomMirror = bool(word.tileable_random_mirror)

            p.Tint = _linear(word.tint)
            p.Hue = float(word.hue)
            p.Saturation = float(word.saturation)
            p.Brightness = float(word.brightness)

            ov0 = word.overlays[0] if word.overlays else {'opacity': 100.0, 'colours': ['#FFFFFF']}
            p.OverlayOpacity = float(ov0.get('opacity', 100.0))
            cols0 = ov0.get('colours') or ['#FFFFFF']
            p.OverlayColor = _linear(cols0[0])
            p.CustomBorder = bool(word.custom_border)
            p.BorderColor = _linear(word.border_color)
            p.UpdateFade = bool(word.fade)
            p.OuterFade = float(word.outer_fade)
            p.CustomEdge = bool(word.custom_edge)
            p.EdgeColor = _linear(word.edge_color)
            p.DropShadow = bool(line.drop_shadow)
            p.ShadowColor = _linear(line.shadow_color)
            p.ShadowOffset = unreal.Vector2D(float(line.shadow_offset_x), float(line.shadow_offset_y))

            p.ArcTop = float(line.arc_top)
            p.ArcBottom = float(line.arc_bottom)
            p.ArcMove = float(line.arc_move)
            p.ArcCentre = float(line.arc_centre)
            p.Thickness = float(line.thickness)
            p.LetterSpacing = float(line.spacing if line.spacing is not None else 0.0)
            p.RowSpacing = float(line.row_spacing)
            p.LineOffset = unreal.Vector(float(line.offset_x), float(line.offset_y), float(line.offset_z))
            p.LineRotation = unreal.Rotator(pitch=float(line.rotation_x), yaw=float(line.rotation_y), roll=float(line.rotation_z))
            p.LineScale = unreal.Vector(float(line.scale_x), float(line.scale_y), float(line.scale_z))

            p.Height = float(self._doc.height_cm)
            p.GlobalEmissive = float(self._doc.emissive)
            p.WordEmissive = float(word.emissive)
            p.Location = unreal.Vector(*self._doc.location)
        finally:
            self._syncing = False

    def _on_prop_changed(self, field, *_):
        if self._syncing:
            return
        line, word = self._current()
        p = self.props
        if field == 'File':
            word.local_file = p.File.file_path
        elif field in ('TopColor', 'MidColor', 'BottomColor', 'UseMidColor'):
            stops = [{'colour': _hex(p.TopColor), 'position': 0}]
            if p.UseMidColor:
                stops.append({'colour': _hex(p.MidColor), 'position': 50})
            stops.append({'colour': _hex(p.BottomColor), 'position': 100})
            word.stops = stops
            if field == 'UseMidColor' and hasattr(self, '_box_mid_color'):
                self._box_mid_color.hide(not p.UseMidColor)
        elif field == 'GradientAngle':
            word.gradient_angle = float(p.GradientAngle)
        elif field == 'EdgeBrightness':
            word.edge_brightness = float(p.EdgeBrightness)
        elif field == 'TileScale':
            word.tileable_scale = float(p.TileScale)
        elif field == 'TileOffset':
            v = p.TileOffset
            word.tileable_x_offset = float(v.x)
            word.tileable_y_offset = float(v.y)
        elif field == 'TileRandomRot':
            word.tileable_random_rot = bool(p.TileRandomRot)
        elif field == 'TileRandomMirror':
            word.tileable_random_mirror = bool(p.TileRandomMirror)
        elif field == 'Tint':
            word.tint = _hex(p.Tint)
        elif field == 'Hue':
            word.hue = float(p.Hue)
        elif field == 'Saturation':
            word.saturation = float(p.Saturation)
        elif field == 'Brightness':
            word.brightness = float(p.Brightness)
        elif field in ('OverlayOpacity', 'OverlayColor'):
            if not word.overlays:
                word.overlays = [{'overlay': 'highlights_top', 'blend': 'screen', 'opacity': 80.0, 'colours': ['#FFFFFF']}]
            word.overlays[0]['opacity'] = float(p.OverlayOpacity)
            word.overlays[0]['colours'] = [_hex(p.OverlayColor)]
        elif field == 'CustomBorder':
            word.custom_border = bool(p.CustomBorder)
            if hasattr(self, '_box_border_color'):
                self._box_border_color.hide(not word.custom_border)
        elif field == 'BorderColor':
            word.border_color = _hex(p.BorderColor)
        elif field == 'UpdateFade':
            word.fade = bool(p.UpdateFade)
            if hasattr(self, '_box_outer_fade'):
                self._box_outer_fade.hide(not word.fade)
        elif field == 'OuterFade':
            word.outer_fade = float(p.OuterFade)
        elif field == 'CustomEdge':
            word.custom_edge = bool(p.CustomEdge)
            if hasattr(self, '_box_edge_color'):
                self._box_edge_color.hide(not word.custom_edge)
        elif field == 'EdgeColor':
            word.edge_color = _hex(p.EdgeColor)
        elif field == 'DropShadow':
            line.drop_shadow = bool(p.DropShadow)
            if hasattr(self, '_box_shadow'):
                self._box_shadow.hide(not line.drop_shadow)
        elif field == 'ShadowColor':
            line.shadow_color = _hex(p.ShadowColor)
        elif field == 'ShadowOffset':
            v = p.ShadowOffset
            line.shadow_offset_x = max(-8.0, min(8.0, float(v.x)))
            line.shadow_offset_y = max(-8.0, min(8.0, float(v.y)))
        elif field == 'ArcTop':
            line.arc_top = float(p.ArcTop)
        elif field == 'ArcBottom':
            line.arc_bottom = float(p.ArcBottom)
        elif field == 'ArcMove':
            line.arc_move = float(p.ArcMove)
        elif field == 'ArcCentre':
            line.arc_centre = float(p.ArcCentre)
        elif field == 'Thickness':
            line.thickness = float(p.Thickness)
        elif field == 'LetterSpacing':
            line.spacing = float(p.LetterSpacing)
        elif field == 'RowSpacing':
            line.row_spacing = float(p.RowSpacing)
        elif field == 'LineOffset':
            v = p.LineOffset
            line.offset_x, line.offset_y, line.offset_z = float(v.x), float(v.y), float(v.z)
        elif field == 'LineRotation':
            r = p.LineRotation
            line.rotation_x, line.rotation_y, line.rotation_z = float(r.pitch), float(r.yaw), float(r.roll)
        elif field == 'LineScale':
            v = p.LineScale
            line.scale_x = max(0.05, float(v.x))
            line.scale_y = max(0.05, float(v.y))
            line.scale_z = max(0.05, float(v.z))
        elif field == 'Height':
            self._doc.height_cm = float(p.Height)
        elif field == 'GlobalEmissive':
            self._doc.emissive = float(p.GlobalEmissive)
        elif field == 'WordEmissive':
            word.emissive = float(p.WordEmissive)
        elif field == 'Location':
            v = p.Location
            self._doc.location = (float(v.x), float(v.y), float(v.z))
        merge_key = None if field in _BOOL_PROP_FIELDS else ('prop', line.id, word.id, field)
        self._mark_dirty(scene_only=field in ('Location', 'GlobalEmissive', 'WordEmissive'), merge_key=merge_key)

    # ------------------------------------------------------------------
    # 缩略图与平面 2D 实时预览（mineprep.update_texture）
    # ------------------------------------------------------------------
    def _load_thumb(self, path, *, kind=None):
        if path is None:
            return None
        key = (str(path), kind or '')
        if key not in self._thumb_cache:
            try:
                if kind in ('strip', 'tileable'):
                    import cv2, numpy as np
                    rgba = font_sheet.read_rgba(path)
                    ih, iw = rgba.shape[:2]
                    if kind == 'strip':
                        y0, y1 = int(ih * 0.22), max(int(ih * 0.22) + 1, int(ih * 0.78))
                        band = rgba[y0:y1, :]
                        sh = 40
                        sw = max(1, round(band.shape[1] * (sh / max(1, band.shape[0]))))
                        resized = cv2.resize(band, (sw, sh), interpolation=cv2.INTER_NEAREST)
                        swatch = np.tile(resized, (1, (120 + sw - 1) // sw, 1))[:, :120]
                    else:
                        sh = 40
                        sw = max(1, round(iw * (sh / max(1, ih))))
                        resized = cv2.resize(rgba, (sw, sh), interpolation=cv2.INTER_NEAREST)
                        swatch = np.tile(resized, (1, (120 + sw - 1) // sw, 1))[:, :120]
                    tex = mineprep.update_texture(None, swatch, format='rgba8_srgb')
                    self._thumb_cache[key] = (tex, 120, 40)
                else:
                    raw = path.read_bytes()
                    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
                    tex = unreal.RenderingLibrary.import_buffer_as_texture2d(world, raw)
                    if tex is None:
                        self._thumb_cache[key] = None
                    else:
                        tex.set_editor_properties({'srgb': True, 'filter': unreal.TextureFilter.TF_NEAREST})
                        self._thumb_cache[key] = (tex, tex.blueprint_get_size_x(), tex.blueprint_get_size_y())
            except Exception:
                self._thumb_cache[key] = None
        return self._thumb_cache[key]

    def _poll_preview(self, now):
        # 只保留一个计算任务。计算期间有新编辑时丢弃旧结果。
        job = self._preview_job
        if job is not None:
            if not job.done:
                return
            self._preview_job = None
            if not self._preview_dirty_at and not job.cancelled:
                if job.error:
                    self._status.set_text(job.error)
                else:
                    self._preview_frame = job.result
                    self._show_preview()
        if self._preview_dirty_at and now >= self._preview_dirty_at and catalog.is_ready():
            self._preview_dirty_at = 0
            previous = self._preview_frame[2] if self._preview_frame else None
            self._preview_job = mineprep.asynctask(_render_async)(self._doc.clone(), previous)

    def _show_preview(self):
        if self._preview_frame is None:
            return
        canvas, regions, _ = self._preview_frame
        rgba = preview.highlight(canvas, regions, self._sel_line_id)
        first = self._preview_tex is None
        self._preview_tex = mineprep.update_texture(self._preview_tex, rgba, format='rgba8_srgb')
        if first:
            self._preview_tex.set_editor_property('filter', unreal.TextureFilter.TF_BILINEAR)
        self._preview_image.set_brush_from_texture(self._preview_tex, match_size=False)
        self._preview_image.set_color_and_opacity(unreal.LinearColor(1, 1, 1, 1))

    def _click_preview(self, _border):
        if self._preview_frame is None or self._preview_dirty_at or self._preview_job:
            return False
        canvas, regions, _ = self._preview_frame
        uv = self._preview_image.get_mouse_uv()
        lid = preview.hit_line(regions, int(uv.x * canvas.shape[1]), int(uv.y * canvas.shape[0]))
        if lid:
            self._select_line(lid)
        return bool(lid)

    # ------------------------------------------------------------------
    # 折叠区
    # ------------------------------------------------------------------
    def _section(self, parent, key, title):
        expanded = self._section_open.get(key, True)
        card = parent.border(color=CARD_BG, padding=(0, 3), clip=True)
        col = card.col(padding=(6, 4, 8, 5), clip=True)
        btn = col.button(on_clicked=partial(self._toggle_section, key), padding=(0, 1))
        head = btn.row(padding=(6, 3))
        arrow = head.text('▼' if expanded else '▶', size=9, color=MUTED, align=(1, 2))
        head.text(title, size=10, align=(1, 2))
        badge = head.text('', size=9, color=MUTED, align=(3, 2), fill=1, clip=True, padding=(8, 0, 4, 0))
        body = col.col(hidden=not expanded, padding=(2, 4, 2, 2), clip=True)
        self._sections[key] = {'arrow': arrow, 'badge': badge, 'body': body}
        return body

    def _toggle_section(self, key):
        sec = self._sections.get(key)
        if not sec:
            return
        show = not sec['body'].is_visible()
        self._section_open[key] = show
        sec['body'].hide(not show)
        sec['arrow'].set_text('▼' if show else '▶')

    def _update_badges(self):
        if not self._sections:
            return
        line, word = self._current()
        if 'text' in self._sections:
            if line.kind == 'shape':
                self._sections['text']['badge'].set_text(line.shape or 'shape')
            else:
                fid = self._effective_font(line, word)
                fname = (catalog.fonts().get(fid) or {}).get('name', fid) if catalog.is_ready() else fid
                self._sections['text']['badge'].set_text(fname)
        if 'texture' in self._sections:
            src_txt = i18n(*SOURCE_LABELS.get(word.texture_source, ('预制贴图', 'Texture')))
            detail = {
                'premade': word.texture,
                'strip': word.strip.split('/')[-1],
                'tileable': word.tileable,
                'gradient': f'{word.stops[0]["colour"]} → {word.stops[-1]["colour"]}' if word.stops else '',
                'local': word.local_file.split('\\')[-1].split('/')[-1] if word.local_file else '',
            }.get(word.texture_source, '')
            self._sections['texture']['badge'].set_text(mineprep.join_text([src_txt, detail], sep='  '))
        if 'overlay' in self._sections:
            ov_txt = i18n('默认', 'Default') if word.overlay_mode == 'default' else (
                i18n('关', 'Off') if word.overlay_mode == 'off' else (word.overlays[0]['overlay'] if word.overlays else '')
            )
            bd_txt = word.border_color if word.custom_border else i18n('自动描边', 'Auto')
            self._sections['overlay']['badge'].set_text(mineprep.join_text([ov_txt, bd_txt], sep='  '))
        if 'form' in self._sections:
            parts = [i18n(*LINE_TYPE_LABELS.get(line.line_type, ('主标题', 'Top')))]
            if line.match_width:
                parts.append(i18n('对齐行宽', 'Match'))
            if line.arc_top or line.arc_bottom or line.arc_move:
                parts.append(i18n('弧形', 'Arc'))
            if abs(line.rotation_x) > 0.1:
                parts.append(f'P {line.rotation_x:g}°')
            if abs(line.rotation_z) > 0.1:
                parts.append(f'{line.rotation_z:g}°')
            self._sections['form']['badge'].set_text(mineprep.join_text(parts, sep='  '))
        if 'scene' in self._sections:
            lit_txt = i18n(*LIGHTING_LABELS.get(self._doc.lighting, ('无光照', 'Unlit')))
            self._sections['scene']['badge'].set_text(mineprep.join_text([lit_txt, f'{self._doc.height_cm:g} cm'], sep='  '))

    # ------------------------------------------------------------------
    # 主绘制
    # ------------------------------------------------------------------
    def draw(self, context=None):
        if hasattr(self, '_splitter'):
            self._split_ratio = self._splitter.get_ratio()
        self._sections = {}
        init_h = self._frame_height if (self._frame_height and self._frame_height > 260) else 620
        self._frame = self.layout.sizebox(height=init_h, align=(0, 0))
        root = self._frame.col(align=(0, 0), padding=(6, 4))

        ready = catalog.is_ready()

        # ---------- 顶部工具栏 ----------
        self._toolbar = top = root.row(padding=(0, 2))
        self._preset_combo = top.sizebox(196).combo(on_selection_changed=self._on_preset_selected)
        self._rebuild_preset_combo()
        _btn(top, i18n('导入', 'Import'), self._import_mctitle, tooltip=i18n('导入 .mctitle 文件', 'Import .mctitle file'), padding=(4, 0, 2, 0))
        _btn(top, i18n('导出', 'Export'), self._export_mctitle, tooltip=i18n('导出 .mctitle（默认保存到预设目录）', 'Export .mctitle (defaults to presets folder)'), padding=(2, 0))
        _btn(top, i18n('读取选中', 'Read'), self._read_selected, tooltip=i18n('读回关卡中选中的标题', 'Load selected title from level'), padding=(4, 0, 2, 0))
        refreshing = self._refresh_runner is not None
        self._refresh_btn = _btn(
            top,
            i18n('取消刷新', 'Cancel') if refreshing else i18n('刷新资源', 'Refresh'),
            self._refresh_assets, padding=(2, 0),
        )

        self._status = top.text(
            '', size=9, color=MUTED, align=(3, 2), fill=1, clip=True, padding=(8, 0, 6, 0),
        )
        self._btn_undo = _icon_btn(
            top, '↶', self._undo,
            tooltip=i18n('撤销 (Ctrl+Z)', 'Undo (Ctrl+Z)'),
            size=12, width=26, height=24, padding=(2, 0, 1, 0),
        )
        self._btn_redo = _icon_btn(
            top, '↷', self._redo,
            tooltip=i18n('恢复 (Ctrl+Shift+Z)', 'Redo (Ctrl+Shift+Z)'),
            size=12, width=26, height=24, padding=(1, 0, 0, 0),
        )
        self._sync_default_status()
        self._sync_history_buttons()

        # ---------- 中部双栏 ----------
        self._body = root.col(fill=1, align=(0, 0))
        self._splitter = self._body.splitter(ratio=self._split_ratio, limits=(0.30, 0.68), fill=1)

        # === 左栏：2D 旋转投影预览 + 行/词列表 ===
        left = self._splitter.first.col(fill=1, align=(0, 0), padding=(0, 2, 4, 2))
        prev_card = left.border(color=PREVIEW_BG, padding=(0, 0, 0, 4), on_mouse_button_down=self._click_preview)
        self._preview_image = prev_card.sizebox(height=196, align=(0, 0), padding=3).scalebox(align=(0, 0)).image(
            size=unreal.Vector2D(600, 210), color=unreal.LinearColor(1, 1, 1, 0), align=2
        )
        if self._preview_tex is not None:
            self._preview_image.set_brush_from_texture(self._preview_tex, match_size=False)
            self._preview_image.set_color_and_opacity(unreal.LinearColor(1, 1, 1, 1))

        add_bar = left.row(padding=(0, 2))
        for lbl, fn in (
            (i18n('+ 主标题', '+ Top'), partial(self._add_line, 'top')),
            (i18n('+ 副标题', '+ Update'), partial(self._add_line, 'bottom')),
            (i18n('+ 小字', '+ Edition'), partial(self._add_line, 'small')),
            (i18n('+ 标语', '+ Splash'), self._add_splash),
            (i18n('+ 形状', '+ Shape'), self._add_shape),
        ):
            _btn(add_bar, lbl, fn, fill=1, padding=(1, 0))

        self._outline = _inner_scrollbox(left, padding=(0, 2)).col(align=(0, 0))

        # === 右栏：参数手风琴 <-> 原地选材页 ===
        right_wrap = self._splitter.second.col(fill=1, align=(0, 0), padding=(4, 2, 0, 2))
        self._right_switcher = right_wrap.switcher(fill=1, align=(0, 0))

        insp_page = self._right_switcher.col(align=(0, 0))
        self._header = insp_page.row(padding=(2, 2, 2, 4))
        self._inspector_scroll = _inner_scrollbox(insp_page)
        self._inspector = self._inspector_scroll.col(align=(0, 0))

        self._picker_page = self._right_switcher.col(align=(0, 0))
        if self._picker_kind is not None:
            self._populate_picker_page()
            self._right_switcher.set_active_widget_index(1)
        else:
            self._right_switcher.set_active_widget_index(0)

        # ---------- 底部固定栏 ----------
        footer = root.col(padding=(0, 4, 0, 0))
        frow1 = footer.row(padding=(0, 2))
        frow1.sizebox(68, align=(1, 2)).text(i18n('输出模式', 'Output'), size=9, color=MUTED)
        self._mode_combo = frow1.sizebox(148).combo(
            {k: i18n(*v) for k, v in OUTPUT_LABELS.items()},
            selected=self._doc.output_mode,
            on_selection_changed=self._on_output_mode_changed,
        )
        self._mode_combo.set_tool_tip_text(i18n(*OUTPUT_HELP[self._doc.output_mode]))
        frow1.sizebox(48, align=(1, 2)).text(i18n('标签', 'Label'), size=9, color=MUTED, padding=(10, 0, 0, 0))
        self._name_box = frow1.textbox(
            self._doc.name,
            hint=i18n('留空自动命名', 'Auto name'),
            on_text_changed=lambda v: self._set_doc_name(str(v)),
            fill=1,
        )

        frow2 = footer.row(padding=(0, 2))
        self._btn_new = _btn(frow2, i18n('新建标题', 'New Title'), self._do_build, size=10, palette=ACCENT_PRIMARY, fill=1, padding=(0, 0, 3, 0))
        self._btn_update = _btn(frow2, i18n('更新标题', 'Update Title'), self._do_update, size=10, fill=1, padding=(3, 0, 0, 0))
        self._btn_new.set_is_enabled(ready)
        self._sync_update_button()
        self._refresh_controls()
        self._preview_dirty_at = time.monotonic()

    def _sync_default_status(self):
        if not hasattr(self, '_status'):
            return
        ready = catalog.is_ready()
        linked = self._is_linked_valid()
        if self._status_msg:
            self._status.set_text(self._status_msg)
            self._status.set_color_and_opacity(unreal.SlateColor(MUTED if ready else WARN_COLOR))
        elif linked:
            self._status.set_text(i18n('场景：{name}', 'Scene: {name}').format(name=self._linked_root.get_actor_label()))
            self._status.set_color_and_opacity(unreal.SlateColor(SUBTLE_ACCENT))
        elif ready:
            self._status.set_text(i18n('就绪', 'Ready'))
            self._status.set_color_and_opacity(unreal.SlateColor(MUTED))
        else:
            self._status.set_text(i18n('请先刷新资源', 'Refresh assets first'))
            self._status.set_color_and_opacity(unreal.SlateColor(WARN_COLOR))

    def _preset_display_label(self, entry, builtin_names):
        if entry['builtin'] and entry['id'] in PRESET_LABELS:
            return i18n(*PRESET_LABELS[entry['id']])
        name = entry['label_zh']
        if not entry['builtin'] and name.casefold() in builtin_names:
            return i18n('{name} (自定义)', '{name} (Custom)').format(name=name)
        return name

    def _rebuild_preset_combo(self):
        if not hasattr(self, '_preset_combo'):
            return
        self._preset_entries = document.list_presets()
        builtin_names = set()
        for entry in self._preset_entries:
            if entry['builtin']:
                builtin_names.add(entry['label_zh'].casefold())
                builtin_names.add(entry['label_en'].casefold())
        options = {}
        valid_ids = [e['id'] for e in self._preset_entries]
        if self._preset_choice not in valid_ids:
            self._preset_choice = CUSTOM_PRESET_KEY
            options[CUSTOM_PRESET_KEY] = i18n('选择预设', 'Presets')
        for entry in self._preset_entries:
            options[entry['id']] = self._preset_display_label(entry, builtin_names)

        self._preset_combo.set_options(options, selected=self._preset_choice, notify=False)

    def _sync_update_button(self):
        linked = self._is_linked_valid()
        self._btn_update.set_is_enabled(linked and self._runner is None and catalog.is_ready())
        label = (i18n('更新 {name}', 'Update {name}').format(name=self._linked_root.get_actor_label())
                 if linked else i18n('更新标题', 'Update Title'))
        _set_btn_text(self._btn_update, label)
        self._btn_update.set_tool_tip_text(
            i18n('只重建有改动的行', 'Rebuild changed lines only') if linked
            else i18n('先新建标题或读取选中的标题', 'Create a title or load the selected title first'))

    def _refresh_outline(self):
        self._word_buttons = {}
        self._split_buttons = {}
        self._outline.target.clear_children()
        for idx, ln in enumerate(self._doc.lines):
            self._draw_line_card(self._outline, idx, ln)

    def _refresh_controls(self):
        # 保留两侧滚动框、预览、分隔条和工具栏，仅替换与选中项相关的内容。
        self._close_picker()
        self._refresh_outline()
        self._header.target.clear_children()
        self._inspector.target.clear_children()
        self._sections.clear()
        self._sync_props_from_selection()
        self._draw_inspector(*self._current(), catalog.is_ready())
        self._update_badges()

    def _line_label(self, idx, line, word=None):
        kind = i18n('形状', 'Shape') if line.kind == 'shape' else i18n(*LINE_TYPE_LABELS[line.line_type])
        detail = (line.shape if line.kind == 'shape' else word.text.strip()[:20]) if word else ''
        return mineprep.join_text([_line_number(idx), kind, detail], sep=' ')

    def _draw_line_card(self, parent, idx, ln):
        is_sel = (ln.id == self._sel_line_id)
        card = parent.border(color=(LINE_SEL_BG if is_sel else CARD_BG), padding=(0, 2))
        col = card.col(padding=(6, 4))

        hrow = col.row()
        _btn(
            hrow, self._line_label(idx, ln), partial(self._select_line, ln.id),
            palette=(CHIP_ACTIVE if is_sel else None), fill=1,
        )

        _icon_btn(hrow, i18n('显示', 'Show') if ln.hidden else i18n('隐藏', 'Hide'),
                  partial(self._toggle_line_hidden, ln.id), width=38, size=8)
        _icon_btn(hrow, '↑', partial(self._move_line, ln.id, -1), tooltip=i18n('上移', 'Move up'), size=9)
        _icon_btn(hrow, '↓', partial(self._move_line, ln.id, 1), tooltip=i18n('下移', 'Move down'), size=9)
        _icon_btn(hrow, i18n('复制', 'Copy'), partial(self._dup_line, ln.id), width=38, size=8)
        if len(self._doc.lines) > 1:
            _icon_btn(hrow, '×', partial(self._del_line, ln.id), tooltip=i18n('删除本行', 'Delete'), size=10)

        if ln.kind == 'text':
            word_bar = col.row(padding=(2, 3, 0, 0))
            wrow = word_bar.wrapbox(inner_padding=3, fill=1, align=(0, 2))
            for w_idx, w in enumerate(ln.words):
                w_sel = is_sel and (w.id == self._sel_word_id)
                wlbl = (w.text.strip()[:20] or f'#{w_idx + 1}')
                wb = _btn(
                    wrow, wlbl, partial(self._select_word, ln.id, w.id),
                    palette=(CHIP_ACTIVE if w_sel else None),
                )
                self._word_buttons[w.id] = wb
            _icon_btn(
                wrow, '+', partial(self._add_word, ln.id),
                tooltip=i18n('末尾加词', 'Add word at end'),
                size=11, width=24, height=24, padding=0,
                text_color=WORD_STEP_COLOR, text_offset=(0.6, 0.0, 0.0, 0.75),
            )
            if len(ln.words) > 1:
                _icon_btn(
                    wrow, '−', partial(self._pop_word, ln.id),
                    tooltip=i18n('删除末尾词', 'Remove last word'),
                    size=11, width=24, height=24, padding=0,
                    text_color=WORD_STEP_COLOR, text_offset=(0.6, 0.0, 0.0, 0.75),
                )

            if is_sel:
                sel_word = next((w for w in ln.words if w.id == self._sel_word_id), ln.words[0])
                act = word_bar.row(align=(3, 2), padding=(4, 0, 0, 0))
                split = _btn(
                    act, i18n('拆词', 'Split'), partial(self._split_words, ln.id, sel_word.id),
                    size=8, palette=CHIP_ACTIVE,
                    tooltip=i18n('按空格拆分当前词', 'Split selected word by spaces'),
                )
                self._split_buttons[ln.id] = split
                split.hide(' ' not in sel_word.text.strip())
                if len(ln.words) > 1:
                    _btn(
                        act, i18n('删词', 'Remove'), partial(self._del_word, ln.id, sel_word.id),
                        size=8, palette=CHIP_ACTIVE,
                        tooltip=i18n('删除当前词', 'Remove selected word'),
                        padding=(3, 0, 0, 0),
                    )

    def _picker_trigger_row(self, parent, label, thumb_path, display_text, kind):
        row = parent.row(padding=(0, 2))
        row.sizebox(68, align=(1, 2)).text(label, size=9, color=MUTED)
        btn = row.button(on_clicked=partial(self._open_picker, kind), fill=1)
        inner = btn.row(padding=(4, 2))
        slot = inner.sizebox(52, 22, align=(1, 2))
        th = self._load_thumb(thumb_path, kind=kind)
        if th is not None:
            tex, tw, th_h = th
            img = slot.scalebox(align=(0, 0)).image(size=unreal.Vector2D(tw, th_h), align=2)
            img.set_brush_from_texture(tex, match_size=True)
        inner.text(display_text, size=9, fill=1, align=(0, 2), clip=True, padding=(6, 0, 0, 0))
        inner.text('▶', size=8, color=MUTED, align=(3, 2))

    def _draw_inspector(self, line, word, ready):
        l_idx = next((i for i, l in enumerate(self._doc.lines) if l.id == line.id), 0)
        hdr = self._header
        self._target_label = hdr.text(self._line_label(l_idx, line, word), size=10, color=SUBTLE_ACCENT, fill=1, align=(0, 2), clip=True)
        if line.kind == 'text' and len(line.words) > 1:
            _btn(hdr, i18n('应用到整行', 'Apply to Line'), self._apply_word_style_to_line, size=8)

        col = self._inspector
        eff_font = self._effective_font(line, word)

        # ---- 1. 文本与字体 ----
        sec_text = self._section(col, 'text', i18n('文本与字体', 'Text & Font'))
        if line.kind == 'shape':
            sinfo = catalog.shapes().get(line.shape) if ready else None
            self._picker_trigger_row(
                sec_text, i18n('形状', 'Shape'),
                catalog.thumbnail_path('shape', line.shape) if ready else None,
                sinfo['name'] if sinfo else (line.shape or 'cube'), 'shape',
            )
        else:
            trow = sec_text.row(padding=(0, 2))
            trow.sizebox(68, align=(1, 2)).text(i18n('文字', 'Text'), size=9, color=MUTED)
            trow.textbox(word.text, hint=i18n('输入文字', 'Enter text'), on_text_changed=self._on_word_text_changed, fill=1)

            if ready:
                fmeta = catalog.fonts().get(eff_font)
                fname = fmeta['name'] if fmeta else eff_font
                self._picker_trigger_row(sec_text, i18n('字体', 'Font'), catalog.thumbnail_path('font', eff_font), fname, 'font')

            flags = sec_text.wrapbox(inner_padding=8, padding=(0, 2))
            w_idx = next((i for i, w in enumerate(line.words) if w.id == word.id), 0)
            if w_idx > 0:
                _check(flags, i18n('词前空格', 'Space Before'), word.space_before, lambda v: self._set_word_flag('space_before', v))
            creeper_on = word.alternates.get('Creeper A', line.line_type == 'top')
            _check(flags, i18n('苦力怕 A', 'Creeper A'), creeper_on, self._set_creeper_a)
            _check(flags, i18n('两端装饰', 'Terminators'), line.terminators, lambda v: self._set_line_flag('terminators', v))
            _check(flags, i18n('字距微调', 'Kerning'), line.kerning, lambda v: self._set_line_flag('kerning', v))

        # ---- 2. 纹理与色彩 ----
        sec_tex = self._section(col, 'texture', i18n('纹理与色彩', 'Texture & Color'))
        if line.kind == 'shape':
            stexs = catalog.shape_textures(line.shape) if ready else {}
            tinfo = stexs.get(word.texture)
            self._picker_trigger_row(
                sec_tex, i18n('贴图', 'Texture'),
                tinfo['thumbnail'] if tinfo else None,
                tinfo['name'] if tinfo else word.texture, 'shape_texture',
            )
        else:
            srow = sec_tex.row(padding=(0, 2))
            srow.sizebox(68, align=(1, 2)).text(i18n('来源', 'Source'), size=9, color=MUTED)
            srow.combo(
                {k: i18n(*v) for k, v in SOURCE_LABELS.items()},
                selected=word.texture_source,
                on_selection_changed=self._on_source_changed,
                fill=1,
            )

            self._box_premade = sec_tex.col(hidden=(word.texture_source != 'premade'))
            if ready:
                tinfo = catalog.font_textures(eff_font).get(word.texture) if eff_font in catalog.fonts() else None
                self._picker_trigger_row(
                    self._box_premade, i18n('贴图', 'Texture'),
                    tinfo['thumbnail'] if tinfo else None,
                    tinfo['name'] if tinfo else word.texture, 'texture',
                )

            self._box_strip = sec_tex.col(hidden=(word.texture_source != 'strip'))
            if ready:
                sinfo = catalog.resolve_strip(word.strip, eff_font)
                self._picker_trigger_row(
                    self._box_strip, i18n('长条', 'Strip'),
                    sinfo['thumbnail'] if sinfo else None,
                    sinfo['name'] if sinfo else word.strip, 'strip',
                )
            _check(self._box_strip, i18n('逐字重置纹理', 'Per-letter tiling'), word.strip_per_char, lambda v: self._set_word_flag('strip_per_char', v), padding=(0, 2))

            self._box_tile = sec_tex.col(hidden=(word.texture_source != 'tileable'))
            if ready:
                tinfo = catalog.tileables().get(word.tileable)
                self._picker_trigger_row(
                    self._box_tile, i18n('平铺', 'Tileable'),
                    tinfo['thumbnail'] if tinfo else None,
                    tinfo['name'] if tinfo else word.tileable, 'tileable',
                )
            for fname in ('TileScale', 'TileOffset', 'TileRandomRot', 'TileRandomMirror'):
                self._box_tile.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

            self._box_grad = sec_tex.col(hidden=(word.texture_source != 'gradient'))
            grow = self._box_grad.row(padding=(0, 2))
            grow.sizebox(68, align=(1, 2)).text(i18n('预设', 'Preset'), size=9, color=MUTED)
            grad_opts = {'_custom': i18n('自定义', 'Custom')}
            grad_opts.update({k: i18n(v[0], v[1]) for k, v in document.CLASSIC_GRADIENTS.items()})
            matched_grad = '_custom'
            cur_cols = [str(s.get('colour', '')).upper() for s in (word.stops or [])]
            for gk, gv in document.CLASSIC_GRADIENTS.items():
                if [str(s.get('colour', '')).upper() for s in gv[2]] == cur_cols:
                    matched_grad = gk
                    break
            grow.combo(
                grad_opts,
                selected=matched_grad,
                on_selection_changed=self._apply_gradient_preset,
                fill=1,
            )
            self._box_grad.prop(self.props, 'TopColor', text=_prop_label('TopColor'), on_property_changed=partial(self._on_prop_changed, 'TopColor'))
            self._box_grad.prop(self.props, 'UseMidColor', text=_prop_label('UseMidColor'), on_property_changed=partial(self._on_prop_changed, 'UseMidColor'))
            self._box_mid_color = self._box_grad.col(hidden=(not self.props.UseMidColor))
            self._box_mid_color.prop(self.props, 'MidColor', text=_prop_label('MidColor'), on_property_changed=partial(self._on_prop_changed, 'MidColor'))
            for fname in ('BottomColor', 'GradientAngle', 'EdgeBrightness'):
                self._box_grad.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

            self._box_local = sec_tex.col(hidden=(word.texture_source != 'local'))
            self._box_local.prop(self.props, 'File', text=_prop_label('File'), on_property_changed=partial(self._on_prop_changed, 'File'))

        for fname in ('Tint', 'Hue', 'Saturation', 'Brightness'):
            sec_tex.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

        # ---- 3. 叠加与描边 ----
        sec_ov = self._section(col, 'overlay', i18n('叠加与描边', 'Overlay & Outline'))
        if line.kind == 'text':
            orow = sec_ov.row(padding=(0, 2))
            orow.sizebox(68, align=(1, 2)).text(i18n('叠加', 'Overlay'), size=9, color=MUTED)
            orow.combo(
                {'default': i18n('跟随纹理', 'Default'), 'custom': i18n('自定义', 'Custom'), 'off': i18n('关闭', 'Off')},
                selected=word.overlay_mode,
                on_selection_changed=self._on_overlay_mode_changed,
                fill=1,
            )
            self._box_ov_custom = sec_ov.col(hidden=(word.overlay_mode != 'custom'))
            cur_ov = word.overlays[0]['overlay'] if word.overlays else 'highlights_top'
            cur_ov_info = catalog.font_overlays(eff_font).get(cur_ov) if (ready and eff_font in catalog.fonts()) else None
            ov_name = cur_ov_info['name'] if cur_ov_info else cur_ov
            self._picker_trigger_row(
                self._box_ov_custom, i18n('图案', 'Pattern'),
                cur_ov_info['thumbnail'] if cur_ov_info else None, ov_name, 'overlay',
            )
            brow = self._box_ov_custom.row(padding=(0, 2))
            brow.sizebox(68, align=(1, 2)).text(i18n('混合', 'Blend'), size=9, color=MUTED)
            cur_blend = word.overlays[0].get('blend', 'screen') if word.overlays else 'screen'
            brow.combo(
                {k: i18n(*v) for k, v in BLEND_LABELS.items()},
                selected=cur_blend if cur_blend in BLEND_LABELS else 'source-over',
                on_selection_changed=self._on_overlay_blend_changed,
                fill=1,
            )
            for fname in ('OverlayOpacity', 'OverlayColor'):
                self._box_ov_custom.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

        sec_ov.prop(self.props, 'CustomBorder', text=_prop_label('CustomBorder'), on_property_changed=partial(self._on_prop_changed, 'CustomBorder'))
        self._box_border_color = sec_ov.col(hidden=(not self.props.CustomBorder))
        self._box_border_color.prop(self.props, 'BorderColor', text=_prop_label('BorderColor'), on_property_changed=partial(self._on_prop_changed, 'BorderColor'))
        sec_ov.prop(self.props, 'UpdateFade', text=_prop_label('UpdateFade'), on_property_changed=partial(self._on_prop_changed, 'UpdateFade'))
        self._box_outer_fade = sec_ov.col(hidden=(not self.props.UpdateFade))
        self._box_outer_fade.prop(self.props, 'OuterFade', text=_prop_label('OuterFade'), on_property_changed=partial(self._on_prop_changed, 'OuterFade'))
        sec_ov.prop(self.props, 'CustomEdge', text=_prop_label('CustomEdge'), on_property_changed=partial(self._on_prop_changed, 'CustomEdge'))
        self._box_edge_color = sec_ov.col(hidden=(not self.props.CustomEdge))
        self._box_edge_color.prop(self.props, 'EdgeColor', text=_prop_label('EdgeColor'), on_property_changed=partial(self._on_prop_changed, 'EdgeColor'))
        sec_ov.prop(self.props, 'DropShadow', text=_prop_label('DropShadow'), on_property_changed=partial(self._on_prop_changed, 'DropShadow'))
        self._box_shadow = sec_ov.col(hidden=(not self.props.DropShadow))
        for fname in ('ShadowColor', 'ShadowOffset'):
            self._box_shadow.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

        # ---- 4. 排版与变换 ----
        sec_form = self._section(col, 'form', i18n('排版与变换', 'Layout & Transform'))
        ltrow = sec_form.row(padding=(0, 2))
        ltrow.sizebox(68, align=(1, 2)).text(i18n('行样式', 'Style'), size=9, color=MUTED)
        ltrow.combo(
            {k: i18n(*v) for k, v in LINE_TYPE_LABELS.items()},
            selected=line.line_type,
            on_selection_changed=self._on_line_type_changed,
            fill=1,
        )

        mw_opts = {'': i18n('无', 'None')}
        for i2, ln2 in enumerate(self._doc.lines):
            if ln2.id != line.id:
                mw_opts[ln2.id] = self._line_label(i2, ln2)
        mwrow = sec_form.row(padding=(0, 2))
        mwrow.sizebox(68, align=(1, 2)).text(i18n('对齐行宽', 'Match'), size=9, color=MUTED)
        mwrow.combo(mw_opts, selected=(line.match_width if line.match_width in mw_opts else ''), on_selection_changed=self._on_match_width_changed, fill=1)
        _check(sec_form, i18n('保持字形比例', 'Keep aspect ratio'), line.match_scale_y, lambda v: self._set_line_flag('match_scale_y', v), padding=(0, 2))

        if line.kind == 'text':
            arow = sec_form.row(padding=(0, 2))
            arow.sizebox(68, align=(1, 2)).text(i18n('弧形', 'Arc'), size=9, color=MUTED)
            arow.combo(
                {'stretch': i18n('像素拉伸', 'Stretch'), 'move': i18n('整字偏移', 'Lift')},
                selected=line.arc_mode,
                on_selection_changed=lambda v: self._set_line_flag('arc_mode', v),
                fill=1,
            )
            for fname in ('ArcTop', 'ArcBottom', 'ArcMove', 'ArcCentre', 'Thickness', 'LetterSpacing', 'RowSpacing'):
                sec_form.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))
        else:
            sec_form.prop(self.props, 'Thickness', text=_prop_label('Thickness'), on_property_changed=partial(self._on_prop_changed, 'Thickness'))

        darow = sec_form.row(padding=(0, 2))
        darow.sizebox(68, align=(1, 2)).text(i18n('深度锚点', 'Depth Anchor'), size=9, color=MUTED)
        darow.combo(
            {'': i18n('默认', 'Default'), 'front': i18n('前齐', 'Front'), 'middle': i18n('居中', 'Middle'), 'back': i18n('后齐', 'Back')},
            selected=(line.depth_anchor if line.depth_anchor in ('front', 'middle', 'back') else ''),
            on_selection_changed=lambda v, *_: self._set_line_flag('depth_anchor', '' if v == 'None' else v),
            fill=1,
        )

        off_node = sec_form.prop(self.props, 'LineOffset', text=_prop_label('LineOffset'), on_property_changed=partial(self._on_prop_changed, 'LineOffset'))
        off_node.set_tool_tip_text(i18n('X 左右 · Y 上下 · Z 前后', 'X horizontal · Y vertical · Z depth'))
        rot_node = sec_form.prop(self.props, 'LineRotation', text=_prop_label('LineRotation'), on_property_changed=partial(self._on_prop_changed, 'LineRotation'))
        rot_node.set_tool_tip_text(i18n('Roll 倾斜 · Pitch 俯仰 · Yaw 偏航', 'Roll tilt · Pitch · Yaw'))
        scl_node = sec_form.prop(self.props, 'LineScale', text=_prop_label('LineScale'), on_property_changed=partial(self._on_prop_changed, 'LineScale'))
        scl_node.set_tool_tip_text(i18n('X 宽 · Y 高 · Z 厚', 'X width · Y height · Z depth'))

        # ---- 5. 光照与场景 ----
        sec_ue = self._section(col, 'scene', i18n('光照与场景', 'Lighting & Scene'))
        glrow = sec_ue.row(padding=(0, 2))
        glrow.sizebox(68, align=(1, 2)).text(i18n('全局光照', 'Global'), size=9, color=MUTED)
        glrow.combo(
            {k: i18n(*v) for k, v in LIGHTING_LABELS.items()},
            selected=self._doc.lighting,
            on_selection_changed=self._on_global_lighting_changed,
            fill=1,
        )
        sec_ue.prop(self.props, 'GlobalEmissive', text=_prop_label('GlobalEmissive'), on_property_changed=partial(self._on_prop_changed, 'GlobalEmissive'))

        wlrow = sec_ue.row(padding=(0, 2))
        wlrow.sizebox(68, align=(1, 2)).text(i18n('本词光照', 'Word'), size=9, color=MUTED)
        wlrow.combo(
            {k: i18n(*v) for k, v in OVERRIDE_LIGHT_LABELS.items()},
            selected=word.lighting,
            on_selection_changed=self._on_word_lighting_changed,
            fill=1,
        )
        we_node = sec_ue.prop(self.props, 'WordEmissive', text=_prop_label('WordEmissive'), on_property_changed=partial(self._on_prop_changed, 'WordEmissive'))
        we_node.set_tool_tip_text(i18n('-1 跟随全局', '-1 inherits global'))

        gbfrow = sec_ue.row(padding=(0, 2))
        gbfrow.sizebox(68, align=(1, 2)).text(i18n('全局原色', 'Global Color'), size=9, color=MUTED)
        gbf_val = self._doc.bypass_filmic if isinstance(self._doc.bypass_filmic, str) else ('on' if self._doc.bypass_filmic else 'off')
        color_opts = {k: i18n(*v) for k, v in COLOR_MODE_LABELS.items()}
        gbfrow.combo(
            color_opts,
            selected=gbf_val if gbf_val in COLOR_MODE_LABELS else 'off',
            on_selection_changed=self._on_global_bypass_filmic_changed,
            fill=1,
        )
        bfrow = sec_ue.row(padding=(0, 2))
        bfrow.sizebox(68, align=(1, 2)).text(i18n('本行原色', 'Line Color'), size=9, color=MUTED)
        line_color_opts = {'inherit': i18n('跟随全局', 'Inherit'), **color_opts}
        bfrow.combo(
            line_color_opts,
            selected=line.bypass_filmic if line.bypass_filmic in line_color_opts else 'inherit',
            on_selection_changed=self._on_line_bypass_filmic_changed,
            fill=1,
        )
        self._holdout_hint = sec_ue.col()
        self._holdout_hint.text(
            i18n('Holdout 适合 sRGB 封面，会自动开启 FXAA。渲染 HDR 或全景时请用原色材质。',
                 'Holdout enables FXAA for sRGB covers. Use True Color Material for HDR or panoramas.'),
            size=8, color=WARN_COLOR, wrap=True, padding=(0, 2),
        )
        self._sync_holdout_hint()
        for fname in ('Height', 'Location'):
            sec_ue.prop(self.props, fname, text=_prop_label(fname), on_property_changed=partial(self._on_prop_changed, fname))

    # ------------------------------------------------------------------
    # 原地缩略图选材页
    # ------------------------------------------------------------------
    def _open_picker(self, kind):
        if not catalog.is_ready():
            self._status.set_text(i18n('请先刷新资源', 'Refresh assets first'))
            return
        self._picker_kind = kind
        self._picker_query = ''
        self._picker_cat = 'ALL'
        self._populate_picker_page()
        self._right_switcher.set_active_widget_index(1)

    def _close_picker(self):
        self._picker_kind = None
        if self._right_switcher is not None:
            self._right_switcher.set_active_widget_index(0)

    def _picker_items(self):
        line, word = self._current()
        eff_font = self._effective_font(line, word)
        kind = self._picker_kind
        items = []
        if kind == 'font':
            for fid, meta in catalog.fonts().items():
                cat = 'Variant' if meta.get('parent_id') else 'Font'
                items.append((fid, meta['name'], cat, catalog.thumbnail_path('font', fid), f"{fid} {meta['name']}"))
        elif kind == 'texture':
            for tid, info in catalog.font_textures(eff_font).items():
                cat = info.get('category') or 'General'
                items.append((tid, info['name'], cat, info['thumbnail'], f"{tid} {info['name']} {cat}"))
        elif kind == 'strip':
            for skey, info in catalog.strips(eff_font).items():
                cat = info.get('group') or 'default'
                items.append((skey, info['name'], cat, info['thumbnail'], f"{skey} {info['id']} {info['name']} {cat}"))
        elif kind == 'tileable':
            for tid, info in catalog.tileables().items():
                cat = info.get('category') or 'Pattern'
                items.append((tid, info['name'], cat, info['thumbnail'], f"{tid} {info['name']} {cat}"))
        elif kind == 'overlay':
            for oid, info in catalog.font_overlays(eff_font).items():
                cat = info.get('category') or ('Procedural' if info.get('procedural') else 'Font')
                items.append((oid, info['name'], cat, info['thumbnail'], f"{oid} {info['name']} {cat}"))
        elif kind == 'shape':
            for sid, info in catalog.shapes().items():
                items.append((sid, info['name'], info['kind'], info['thumbnail'], f"{sid} {info['name']}"))
        elif kind == 'shape_texture':
            for tid, info in catalog.shape_textures(line.shape).items():
                items.append((tid, info['name'], 'Texture', info['thumbnail'], f"{tid} {info['name']}"))
        return items

    def _populate_picker_page(self):
        self._picker_page.target.clear_children()
        self._picker_cards = []
        items = self._picker_items()
        titles = {
            'font': i18n('字体 ({n})', 'Fonts ({n})'),
            'texture': i18n('预制贴图 ({n})', 'Textures ({n})'),
            'strip': i18n('长条纹理 ({n})', 'Strips ({n})'),
            'tileable': i18n('平铺纹理 ({n})', 'Tileables ({n})'),
            'overlay': i18n('叠加层 ({n})', 'Overlays ({n})'),
            'shape': i18n('3D 形状 ({n})', 'Shapes ({n})'),
            'shape_texture': i18n('形状贴图 ({n})', 'Shape Textures ({n})'),
        }
        hdr = self._picker_page.row(padding=(0, 2))
        _btn(hdr, i18n('← 返回', '← Back'), self._close_picker)
        hdr.text(titles.get(self._picker_kind, i18n('选择 ({n})', 'Select ({n})')).format(n=len(items)), size=10, fill=1, align=(0, 2), padding=(8, 0, 0, 0))

        srow = self._picker_page.row(padding=(0, 3))
        srow.textbox(self._picker_query, hint=i18n('搜索名称或 ID', 'Search name or ID'), on_text_changed=self._on_picker_search, fill=1)
        _btn(srow, i18n('清除', 'Clear'), lambda: self._on_picker_search(''), padding=(4, 0, 0, 0))

        cats = ['ALL'] + sorted({it[2] for it in items if it[2]})
        if len(cats) > 2:
            crow = self._picker_page.wrapbox(inner_padding=3, padding=(0, 2))
            for cat in cats[:12]:
                lbl = i18n('全部', 'All') if cat == 'ALL' else cat
                _btn(
                    crow, lbl, partial(self._on_picker_cat, cat), size=8,
                    palette=(CHIP_ACTIVE if cat == self._picker_cat else None),
                )

        line, word = self._current()
        current_val = {
            'font': self._effective_font(line, word),
            'texture': word.texture,
            'strip': word.strip,
            'tileable': word.tileable,
            'overlay': (word.overlays[0]['overlay'] if word.overlays else ''),
            'shape': line.shape,
            'shape_texture': word.texture,
        }.get(self._picker_kind, '')

        grid = _inner_scrollbox(self._picker_page, padding=(0, 2)).wrapbox(inner_padding=6)
        for item_id, name, cat, thumb_path, search_str in items:
            is_cur = (item_id == current_val)
            cell = grid.sizebox(138, 86, clip=True)
            btn = cell.button(on_clicked=partial(self._pick_item, item_id), align=(0, 0), clip=True)
            if is_cur:
                _apply_btn_palette(btn, CHIP_ACTIVE)
            bcol = btn.col(align=(0, 0), padding=4, clip=True)
            img_box = bcol.sizebox(126, 40, align=(2, 2))
            th = self._load_thumb(thumb_path, kind=self._picker_kind)
            if th is not None:
                tex, tw, th_h = th
                im = img_box.scalebox(align=(0, 0)).image(size=unreal.Vector2D(tw, th_h), align=2)
                im.set_brush_from_texture(tex, match_size=True)
            else:
                img_box.text(name[:12], size=9, color=MUTED, align=(2, 2))
            bcol.text(name, size=8, color=BTN_TEXT, align=(2, 2), wrap=True, clip=True)
            cell.set_tool_tip_text(f'{name} ({item_id})')
            self._picker_cards.append((cell, cat, search_str.lower()))
        self._filter_picker_cards()

    def _on_picker_search(self, text):
        self._picker_query = str(text).strip().lower()
        self._filter_picker_cards()

    def _on_picker_cat(self, cat):
        self._picker_cat = cat
        self._populate_picker_page()

    def _filter_picker_cards(self):
        q = self._picker_query
        terms = q.split() if q else []
        for cell, cat, s in self._picker_cards:
            ok_cat = (self._picker_cat == 'ALL' or cat == self._picker_cat)
            ok_q = all(t in s for t in terms)
            cell.hide(not (ok_cat and ok_q))

    def _pick_item(self, item_id):
        line, word = self._current()
        kind = self._picker_kind
        if kind == 'font':
            if len(line.words) == 1:
                line.font = item_id
                word.font = ''
            else:
                word.font = '' if item_id == line.font else item_id
            if word.texture_source == 'premade':
                ftexs = catalog.font_textures(item_id)
                if word.texture not in ftexs:
                    word.texture = catalog.default_texture(item_id, line.line_type)
        elif kind == 'texture':
            word.texture_source = 'premade'
            word.texture = item_id
        elif kind == 'strip':
            word.texture_source = 'strip'
            word.strip = item_id
        elif kind == 'tileable':
            word.texture_source = 'tileable'
            word.tileable = item_id
        elif kind == 'overlay':
            word.overlay_mode = 'custom'
            blend = word.overlays[0].get('blend', 'screen') if word.overlays else 'screen'
            op = word.overlays[0].get('opacity', 85.0) if word.overlays else 85.0
            cols = word.overlays[0].get('colours', ['#FFFFFF']) if word.overlays else ['#FFFFFF']
            word.overlays = [{'overlay': item_id, 'blend': blend, 'opacity': op, 'colours': cols}]
        elif kind == 'shape':
            line.shape = item_id
            stexs = catalog.shape_textures(item_id)
            if word.texture not in stexs and stexs:
                word.texture = 'flat' if 'flat' in stexs else next(iter(stexs))
        elif kind == 'shape_texture':
            word.texture = item_id

        self._picker_kind = None
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    # ------------------------------------------------------------------
    # 行/词交互事件
    # ------------------------------------------------------------------
    def _select_line(self, line_id):
        line = self._doc.line_by_id(line_id)
        if line is not None:
            self._select_word(line_id, line.words[0].id)

    def _select_word(self, line_id, word_id):
        if (line_id, word_id) == (self._sel_line_id, self._sel_word_id):
            self._close_picker()
            return
        changed_line = line_id != self._sel_line_id
        self._sel_line_id, self._sel_word_id = line_id, word_id
        self._history.update_meta(sel_line_id=line_id, sel_word_id=word_id)
        self._refresh_controls()
        if changed_line:
            self._show_preview()

    def _add_line(self, line_type):
        default_text = {'top': 'MINECRAFT', 'bottom': 'UPDATE', 'small': 'EDITION'}.get(line_type, 'TEXT')
        ln = document.make_line(line_type, default_text)
        if line_type == 'bottom' and self._doc.lines:
            ln.match_width = self._doc.lines[0].id
        self._doc.lines.append(ln)
        self._sel_line_id = ln.id
        self._sel_word_id = ln.words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _add_splash(self):
        ln = document.make_splash_line('0.7-pre1!')
        self._doc.lines.append(ln)
        self._sel_line_id = ln.id
        self._sel_word_id = ln.words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _add_shape(self):
        ln = document.make_shape_line('heart')
        self._doc.lines.append(ln)
        self._sel_line_id = ln.id
        self._sel_word_id = ln.words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _toggle_line_hidden(self, line_id):
        ln = self._doc.line_by_id(line_id)
        if ln:
            ln.hidden = not ln.hidden
            self._mark_dirty(preview_now=True)
            self._refresh_outline()

    def _move_line(self, line_id, delta):
        idx = next((i for i, l in enumerate(self._doc.lines) if l.id == line_id), -1)
        nxt = idx + delta
        if 0 <= idx and 0 <= nxt < len(self._doc.lines):
            self._doc.lines[idx], self._doc.lines[nxt] = self._doc.lines[nxt], self._doc.lines[idx]
            self._mark_dirty(preview_now=True)
            self._refresh_controls()

    def _dup_line(self, line_id):
        ln = self._doc.line_by_id(line_id)
        if not ln:
            return
        clone = deepcopy(ln)
        clone.id = document._short_id()
        for w in clone.words:
            w.id = document._short_id()
        idx = self._doc.lines.index(ln)
        self._doc.lines.insert(idx + 1, clone)
        self._sel_line_id = clone.id
        self._sel_word_id = clone.words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _del_line(self, line_id):
        if len(self._doc.lines) <= 1:
            return
        self._doc.lines = [l for l in self._doc.lines if l.id != line_id]
        for l in self._doc.lines:
            if l.match_width == line_id:
                l.match_width = ''
        if self._sel_line_id == line_id:
            self._sel_line_id = self._doc.lines[0].id
            self._sel_word_id = self._doc.lines[0].words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _split_words(self, line_id, word_id=None):
        ln = self._doc.line_by_id(line_id)
        if not ln:
            return
        target_id = word_id or self._sel_word_id
        document.split_line_words_by_space(ln, target_id)
        self._sel_line_id = ln.id
        self._sel_word_id = target_id if any(w.id == target_id for w in ln.words) else ln.words[0].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _add_word(self, line_id):
        ln = self._doc.line_by_id(line_id)
        if not ln:
            return
        template = deepcopy(ln.words[-1]) if ln.words else document.TitleWord()
        template.id = document._short_id()
        template.text = 'TEXT'
        template.space_before = True
        ln.words.append(template)
        self._sel_line_id = ln.id
        self._sel_word_id = template.id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _pop_word(self, line_id):
        ln = self._doc.line_by_id(line_id)
        if not ln or len(ln.words) <= 1:
            return
        removed = ln.words.pop()
        if self._sel_line_id == line_id and self._sel_word_id == removed.id:
            self._sel_word_id = ln.words[-1].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _del_word(self, line_id, word_id):
        ln = self._doc.line_by_id(line_id)
        if not ln or len(ln.words) <= 1:
            return
        idx = next((i for i, w in enumerate(ln.words) if w.id == word_id), -1)
        if idx < 0:
            return
        ln.words.pop(idx)
        self._sel_word_id = ln.words[min(idx, len(ln.words) - 1)].id
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _apply_word_style_to_line(self):
        line, src = self._current()
        skip = {'id', 'text', 'space_before'}
        for w in line.words:
            if w.id == src.id:
                continue
            for k in document.TitleWord.__dataclass_fields__:
                if k not in skip:
                    setattr(w, k, deepcopy(getattr(src, k)))
        self._mark_dirty(preview_now=True)
        self._status.set_text(i18n('已应用到整行', 'Applied to line'))

    def _on_word_text_changed(self, value):
        line, word = self._current()
        word.text = str(value).replace('\r', '').replace('\n', ' ')
        self._target_label.set_text(self._line_label(self._doc.lines.index(line), line, word))
        _set_btn_text(self._word_buttons[word.id], word.text.strip()[:20] or f'#{line.words.index(word) + 1}')
        split_btn = self._split_buttons.get(line.id)
        if split_btn is not None:
            split_btn.hide(' ' not in word.text.strip())
        self._mark_dirty(merge_key=('text', word.id))

    def _set_word_flag(self, attr, value):
        _, word = self._current()
        setattr(word, attr, value)
        self._mark_dirty()

    def _set_creeper_a(self, enabled):
        _, word = self._current()
        word.alternates['Creeper A'] = enabled
        self._mark_dirty()

    def _set_line_flag(self, attr, value):
        line, _ = self._current()
        setattr(line, attr, value)
        self._mark_dirty()

    def _on_source_changed(self, source, *_):
        _, word = self._current()
        word.texture_source = source
        self._box_premade.hide(source != 'premade')
        self._box_strip.hide(source != 'strip')
        self._box_tile.hide(source != 'tileable')
        self._box_grad.hide(source != 'gradient')
        self._box_local.hide(source != 'local')
        self._mark_dirty(preview_now=True)

    def _apply_gradient_preset(self, preset_key, *_):
        if preset_key == '_custom':
            return
        item = document.CLASSIC_GRADIENTS.get(preset_key)
        if not item:
            return
        _, word = self._current()
        word.texture_source = 'gradient'
        word.stops = deepcopy(item[2])
        self._sync_props_from_selection()
        if hasattr(self, '_box_mid_color'):
            self._box_mid_color.hide(not self.props.UseMidColor)
        self._mark_dirty(preview_now=True)

    def _on_overlay_mode_changed(self, mode, *_):
        _, word = self._current()
        word.overlay_mode = mode
        if mode == 'custom' and not word.overlays:
            word.overlays = [{'overlay': 'highlights_top', 'blend': 'screen', 'opacity': 80.0, 'colours': ['#FFFFFF']}]
        self._box_ov_custom.hide(mode != 'custom')
        self._mark_dirty(preview_now=True)

    def _on_overlay_blend_changed(self, blend, *_):
        _, word = self._current()
        if not word.overlays:
            word.overlays = [{'overlay': 'highlights_top', 'blend': blend, 'opacity': 80.0, 'colours': ['#FFFFFF']}]
        else:
            word.overlays[0]['blend'] = blend
        self._mark_dirty()

    def _on_line_type_changed(self, line_type, *_):
        line, _ = self._current()
        document.apply_line_type_defaults(line, line_type)
        self._mark_dirty(preview_now=True)
        self._refresh_controls()

    def _on_match_width_changed(self, ref_id, *_):
        line, _ = self._current()
        line.match_width = ref_id
        self._mark_dirty(preview_now=True)

    def _on_global_lighting_changed(self, val, *_):
        self._doc.lighting = val
        self._mark_dirty(scene_only=True)

    def _on_word_lighting_changed(self, val, *_):
        _, word = self._current()
        word.lighting = val
        self._mark_dirty(scene_only=True)

    def _sync_holdout_hint(self):
        line, _ = self._current()
        mode = self._doc.bypass_filmic if line.bypass_filmic == 'inherit' else line.bypass_filmic
        self._holdout_hint.hide(mode != 'holdout')

    def _on_global_bypass_filmic_changed(self, val, *_):
        self._doc.bypass_filmic = val
        self._sync_holdout_hint()
        self._mark_dirty(scene_only=True)

    def _on_line_bypass_filmic_changed(self, val, *_):
        line, _ = self._current()
        line.bypass_filmic = val
        self._sync_holdout_hint()
        self._mark_dirty(scene_only=True)

    def _on_output_mode_changed(self, mode, *_):
        if self._syncing:
            return
        self._doc.output_mode = mode
        self._mode_combo.set_tool_tip_text(i18n(*OUTPUT_HELP[mode]))
        self._mark_dirty(scene_only=True)

    def _set_doc_name(self, name):
        if self._syncing:
            return
        self._doc.name = name.replace('\r', '').replace('\n', '')
        self._mark_dirty(scene_only=True, merge_key=('doc_name',))

    def _sync_footer_fields(self):
        prev_sync = self._syncing
        self._syncing = True
        try:
            if hasattr(self, '_mode_combo'):
                self._mode_combo.select(self._doc.output_mode, notify=False)
                self._mode_combo.set_tool_tip_text(i18n(*OUTPUT_HELP[self._doc.output_mode]))
            if hasattr(self, '_name_box'):
                self._name_box.target.set_text(unreal.Text(self._doc.name))
        finally:
            self._syncing = prev_sync

    # ------------------------------------------------------------------
    # 预设、.mctitle 与场景操作
    # ------------------------------------------------------------------
    def _on_preset_selected(self, preset_id, reason=None):
        if self._syncing or preset_id == CUSTOM_PRESET_KEY or preset_id == self._preset_choice:
            return
        if reason is not None and reason == unreal.SelectInfo.DIRECT:
            return
        entry = next((e for e in self._preset_entries if e['id'] == preset_id), None)
        if entry is None:
            return
        if self._is_doc_dirty():
            disp = i18n(*PRESET_LABELS[entry['id']]) if entry['id'] in PRESET_LABELS else entry['label_zh']
            confirmed = mineprep.dialog(
                i18n('切换预设', 'Switch Preset'),
                i18n('当前标题有未保存改动，确定切换到 {name} 吗？', 'Current title has unsaved changes. Switch to {name}?').format(name=disp),
                default=False,
            )
            if not confirmed:
                self._rebuild_preset_combo()
                return
        self._apply_preset(preset_id)

    def _apply_preset(self, preset_id=None):
        pid = preset_id or self._preset_choice
        if not pid or pid == CUSTOM_PRESET_KEY:
            return
        try:
            doc, warnings = document.load_preset(pid)
        except Exception as exc:
            self._status.set_text(str(exc))
            self._rebuild_preset_combo()
            return
        self._doc = doc
        self._preset_choice = pid
        self._sel_line_id = self._doc.lines[0].id
        self._sel_word_id = self._doc.lines[0].words[0].id
        self._linked_root = None
        self._picker_kind = None
        if warnings:
            self._status_msg = i18n('预设已载入，在输出日志中查看 {n} 条提示', 'Preset loaded with {n} notes in the output log').format(n=len(warnings))
            for w in warnings:
                mineprep.warn(f'[TitleGenerator] {w}')
        else:
            self._status_msg = ''
        self._mark_clean()
        self._rebuild_preset_combo()
        self._sync_footer_fields()
        self._refresh_controls()
        self._sync_update_button()
        self._sync_default_status()
        self._mark_dirty(preview_now=True)

    def _import_mctitle(self):
        path = mineprep.askopenfilename(
            title=str(i18n('导入 .mctitle', 'Import .mctitle')),
            filetypes=[('Minecraft Title', '*.mctitle *.json'), ('All Files', '*.*')],
        )
        if not path:
            return
        try:
            doc, warnings = ops.load_mctitle(path)
        except Exception as exc:
            self._status.set_text(str(exc))
            return
        self._doc = doc
        self._preset_choice = CUSTOM_PRESET_KEY
        self._sel_line_id = doc.lines[0].id
        self._sel_word_id = doc.lines[0].words[0].id
        self._linked_root = None
        self._picker_kind = None
        if warnings:
            self._status_msg = i18n('导入完成，在输出日志中查看 {n} 条提示', 'Imported with {n} notes in the output log').format(n=len(warnings))
            for w in warnings:
                mineprep.warn(f'[TitleGenerator] {w}')
        else:
            self._status_msg = i18n('已导入：{name}', 'Imported: {name}').format(name=doc.summary_label())
        self._mark_clean()
        self._rebuild_preset_combo()
        self._sync_footer_fields()
        self._refresh_controls()
        self._sync_update_button()
        self._sync_default_status()
        self._mark_dirty(preview_now=True)

    def _export_mctitle(self):
        udir = document.user_presets_dir()
        udir.mkdir(parents=True, exist_ok=True)
        suggested = _safe_filename_stem(self._doc.name.strip() or self._doc.summary_label()) + '.mctitle'
        path = mineprep.asksaveasfilename(
            i18n('导出 .mctitle', 'Export .mctitle'), initialdir=udir, initialfile=suggested,
            defaultextension='.mctitle', filetypes=[('Minecraft Title', '*.mctitle')])
        if not path:
            return
        self._export_mctitle_to(path, user_dir=udir)

    def _export_mctitle_to(self, path, *, user_dir=None):
        udir = Path(user_dir) if user_dir is not None else document.user_presets_dir()
        out_path = Path(path)
        try:
            ops.save_mctitle(self._doc, out_path)
        except Exception as exc:
            self._status.set_text(str(exc))
            return False
        self._mark_clean()
        saved_as_preset = False
        try:
            resolved = out_path.resolve()
            if resolved.parent == udir.resolve():
                self._preset_choice = f'user:{out_path.stem}'
                saved_as_preset = True
            elif resolved.parent == document.builtin_presets_dir().resolve():
                self._preset_choice = out_path.stem if out_path.stem in PRESET_LABELS else f'builtin:{out_path.stem}'
                saved_as_preset = True
        except OSError:
            pass
        if saved_as_preset:
            self._history.update_meta(preset_choice=self._preset_choice)
            self._rebuild_preset_combo()
            self._status_msg = ''
            self._status.set_text(i18n('已保存预设：{name}', 'Saved preset: {name}').format(name=out_path.stem))
        else:
            self._status.set_text(i18n('已导出', 'Exported'))
        return True

    def _is_linked_valid(self):
        return mineprep.is_valid(self._linked_root)

    def _read_selected(self):
        selected = list(mineprep.selected().target)
        if len(selected) != 1:
            self._status.set_text(i18n('请先选中场景中的标题', 'Select a title in the level'))
            return
        try:
            root, doc, _ = ops.read_from_actor(selected[0])
        except Exception as exc:
            self._status.set_text(str(exc))
            return
        self._linked_root = root
        self._doc = doc
        self._preset_choice = CUSTOM_PRESET_KEY
        self._sel_line_id = doc.lines[0].id
        self._sel_word_id = doc.lines[0].words[0].id
        self._picker_kind = None
        self._status_msg = ''
        self._mark_clean()
        self._rebuild_preset_combo()
        self._sync_footer_fields()
        self._refresh_controls()
        self._sync_update_button()
        self._sync_default_status()
        self._mark_dirty(preview_now=True)

    def _begin(self, runner, action):
        self._runner, self._action = runner, action
        self._body.set_is_enabled(False)
        self._refresh_btn.set_is_enabled(False)
        self._btn_new.set_is_enabled(False)
        self._btn_update.set_is_enabled(False)
        self._toolbar.set_is_enabled(False)
        self._status.set_text(i18n('处理中…', 'Working…'))

    def _refresh_assets(self):
        if self._refresh_runner is not None:
            if self._refresh_cancel is not None:
                self._refresh_cancel.set()
            self._status.set_text(i18n('正在取消…', 'Cancelling…'))
            return
        self._refresh_progress = {}
        self._refresh_cancel = Event()
        try:
            self._refresh_runner = ops.refresh_catalog(
                progress=self._refresh_progress, cancel=self._refresh_cancel,
            )
        except Exception as exc:
            self._refresh_cancel = None
            self._status.set_text(str(exc))
            return
        _set_btn_text(self._refresh_btn, i18n('取消刷新', 'Cancel'))
        if not catalog.is_ready():
            self._body.set_is_enabled(False)
        self._status.set_text(i18n('检查更新…', 'Checking updates…'))

    def _do_build(self):
        if self._refresh_runner is not None:
            self._status.set_text(i18n('正在刷新资源，请稍候或取消', 'Refreshing assets, please wait or cancel'))
            return
        self._save_draft_now()
        try:
            self._begin(ops.build(self._doc), 'build')
        except Exception as exc:
            self._status.set_text(str(exc))

    def _do_update(self):
        if self._refresh_runner is not None:
            self._status.set_text(i18n('正在刷新资源，请稍候或取消', 'Refreshing assets, please wait or cancel'))
            return
        self._save_draft_now()
        try:
            if not self._is_linked_valid():
                self._sync_update_button()
                raise ValueError(str(i18n('请重新读取标题', 'Reload the title first')))
            self._begin(ops.update(self._linked_root, self._doc), 'update')
        except Exception as exc:
            self._status.set_text(str(exc))

    # ------------------------------------------------------------------
    # 主线程轮询
    # ------------------------------------------------------------------
    def _watch(self):
        if self._linked_root is not None and not self._is_linked_valid():
            self._linked_root = None
            self._sync_update_button()
            if self._runner is None and self._refresh_runner is None:
                self._status_msg = ''
                self._sync_default_status()
        size = self.layout.get_local_size()
        if size.y > 260 and size.y != self._frame_height:
            self._frame_height = size.y
            self._frame.set_height_override(size.y)

        now = time.monotonic()
        self._poll_preview(now)
        if self._draft_dirty_at and now >= self._draft_dirty_at:
            self._draft_dirty_at = 0.0
            self._save_draft_now()

        # 1) 独立轮询后台资源刷新（不阻塞已有缓存时的编辑与预览，支持随时取消）
        ref = self._refresh_runner
        if ref is not None:
            if not ref.done:
                if self._refresh_cancel is not None and self._refresh_cancel.is_set():
                    self._status.set_text(i18n('正在取消…', 'Cancelling…'))
                else:
                    p = self._refresh_progress
                    stage = p.get('stage')
                    if stage == 'check':
                        self._status.set_text(i18n('检查更新…', 'Checking updates…'))
                    elif stage == 'diff':
                        self._status.set_text(i18n('比对变更…', 'Checking diff…'))
                    elif stage == 'delta':
                        self._status.set_text(i18n('增量更新 {done}/{total}', 'Updating {done}/{total}').format(
                            done=p.get('done', 0), total=p.get('total', 0),
                        ))
                    elif stage == 'download':
                        mb = f"{p.get('downloaded', 0) / 1024 ** 2:.1f}"
                        spd = _format_speed(p.get('speed_bps', 0.0))
                        if spd:
                            self._status.set_text(i18n('已下载 {mb} MB，速度 {speed}', 'Downloaded {mb} MB at {speed}').format(mb=mb, speed=spd))
                        else:
                            self._status.set_text(i18n('下载中 {mb} MB', 'Downloading {mb} MB').format(mb=mb))
                    elif stage == 'cache':
                        self._status.set_text(i18n('写入缓存 {done}/{total}', 'Caching {done}/{total}').format(
                            done=p.get('done', 0), total=p.get('total', 0),
                        ))
            else:
                was_cancelled = self._refresh_cancel is not None and self._refresh_cancel.is_set()
                self._refresh_runner = None
                self._refresh_cancel = None
                ready = catalog.is_ready()
                _set_btn_text(self._refresh_btn, i18n('刷新资源', 'Refresh'))
                if self._runner is None:
                    self._body.set_is_enabled(True)
                    self._btn_new.set_is_enabled(ready)
                    self._sync_update_button()
                if ref.cancelled or (ref.error and (was_cancelled or '已取消' in ref.error)):
                    self._status.set_text(i18n('已取消刷新', 'Refresh cancelled'))
                elif ref.error:
                    self._status.set_text(ref.error)
                else:
                    res = ref.result['resources']
                    if res.get('up_to_date'):
                        msg = i18n('资源已是最新，共 {fonts} 种字体', 'Up to date with {fonts} fonts').format(fonts=res['font_count'])
                        self._status_msg = ''
                        self._rebuild_preset_combo()
                        self._status.set_text(msg)
                    else:
                        self._thumb_cache.clear()
                        changed = int(res.get('changed_files') or 0)
                        if res.get('incremental') and changed > 0:
                            self._status_msg = i18n('已更新 {changed} 个文件，共 {fonts} 种字体', 'Updated {changed} files, {fonts} fonts available').format(
                                changed=changed, fonts=res['font_count'],
                            )
                        else:
                            self._status_msg = i18n('已加载 {fonts} 种字体', 'Loaded {fonts} fonts').format(fonts=res['font_count'])
                        self._rebuild_preset_combo()
                        self._refresh_controls()
                        self._status.set_text(self._status_msg)
                        self._preview_dirty_at = time.monotonic()

        # 2) 轮询标题生成 / 更新任务
        runner = self._runner
        if runner is None or not runner.done:
            return

        self._runner = None
        ready = catalog.is_ready()
        self._body.set_is_enabled(True)
        self._refresh_btn.set_is_enabled(True)
        self._btn_new.set_is_enabled(ready)
        self._toolbar.set_is_enabled(True)
        self._sync_update_button()
        self._sync_history_buttons()

        if runner.cancelled:
            self._sync_default_status()
            return
        if runner.error:
            self._status.set_text(runner.error)
            return

        res = runner.result
        self._linked_root = res['root']
        kind, tid, _ = ops._parse_root_tag(self._linked_root) if self._is_linked_valid() else (None, '', '')
        self._history.update_meta(
            linked_root_path=self._linked_root.get_path_name() if kind == 'v3' else '',
            linked_title_id=tid if kind == 'v3' else '',
        )
        self._mark_clean()
        self._sync_update_button()
        if res['render_state'] == 'pending':
            msg = i18n('已提交 {lines} 行（等待 GPU）', 'Submitted {lines} lines').format(lines=res['line_count'])
        elif res['reused_lines'] > 0:
            msg = i18n('已更新 {rebuilt} 行（复用 {reused} 行）', 'Updated {rebuilt}, reused {reused}').format(
                rebuilt=res['rebuilt_lines'], reused=res['reused_lines']
            )
        else:
            msg = i18n('已生成 {lines} 行（{actors} 个对象）', 'Created {lines} lines ({actors} Actors)').format(
                lines=res['line_count'], actors=len(res['actors'])
            )
        self._status.set_text(msg)
        self._status.set_tool_tip_text(res['asset_path'])

    def destruct(self):
        if hasattr(self, '_ticker') and self._ticker is not None:
            self._ticker.destroy()
        if self._preview_job is not None:
            self._preview_job.destroy()
        self._preview_frame = None
        if self._refresh_cancel is not None:
            self._refresh_cancel.set()
        if self._refresh_runner is not None:
            self._refresh_runner.destroy()
        if self._runner is not None:
            self._runner.destroy()
        self._save_draft_now()
        if hasattr(self, '_preview_image'):
            self._preview_image.set_brush_resource_object(None)
        self._preview_tex = None
        self._thumb_cache.clear()
        if hasattr(self, '_splitter'):
            self.prefs.SplitRatio = self._splitter.get_ratio()
