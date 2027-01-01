"""TitleGenerator v3 文档模型、内置起步预设与 .mctitle 双向编解码（不依赖 Unreal）。"""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
import time
import uuid

from mineprep import atomic_write
from . import catalog

DOC_VERSION = 3
MCTITLE_FORMAT = 'minecraft-title'
MCTITLE_VERSION = 11

CLASSIC_GRADIENTS = {
    'update_gold': ('金红更新', 'Update Gold', [{'colour': '#FFCF76', 'position': 0}, {'colour': '#DA371E', 'position': 100}]),
    'caves_copper': ('洞穴赤铜', 'Caves Copper', [{'colour': '#F6B27A', 'position': 0}, {'colour': '#B85D3B', 'position': 100}]),
    'cliffs_ice': ('山崖冰雪', 'Cliffs Ice', [{'colour': '#FFFFFF', 'position': 0}, {'colour': '#8EB8D9', 'position': 100}]),
    'amethyst': ('紫水晶', 'Amethyst', [{'colour': '#E69DFB', 'position': 0}, {'colour': '#7E3FD6', 'position': 100}]),
    'emerald': ('翡翠绿', 'Emerald', [{'colour': '#7CFF8D', 'position': 0}, {'colour': '#169C4F', 'position': 100}]),
    'splash_yellow': ('标语亮黄', 'Splash Yellow', [{'colour': '#FFFF55', 'position': 0}, {'colour': '#FFD000', 'position': 100}]),
    'edition_silver': ('版本银灰', 'Edition Silver', [{'colour': '#E0E0E0', 'position': 0}, {'colour': '#8A8A8A', 'position': 100}]),
    'nether_fire': ('下界烈焰', 'Nether Fire', [{'colour': '#FFE066', 'position': 0}, {'colour': '#FF5511', 'position': 55}, {'colour': '#7A1111', 'position': 100}]),
    'deep_ocean': ('深海青蓝', 'Deep Ocean', [{'colour': '#6CE5FF', 'position': 0}, {'colour': '#1B5FC7', 'position': 100}]),
}


def _short_id():
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# 上游 Three.js 坐标系（+X 右 / +Y 上 / +Z 前）与 Mineprep UE 符号之间的纯数学换算
# ---------------------------------------------------------------------------

TYPE_ROTATIONS_THREE = {'top': 0.0, 'bottom': 90.0, 'small': -0.4, 'splash': 0.0}


def _mat3_mul(a, b):
    return tuple(
        tuple(a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c] for c in range(3))
        for r in range(3)
    )


def mat3_vec(m, v):
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def mat3_t_vec(m, v):
    return (
        m[0][0] * v[0] + m[1][0] * v[1] + m[2][0] * v[2],
        m[0][1] * v[0] + m[1][1] * v[1] + m[2][1] * v[2],
        m[0][2] * v[0] + m[1][2] * v[1] + m[2][2] * v[2],
    )


def three_rx(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))


def three_euler_xyz(rx_deg, ry_deg, rz_deg):
    """Three.js THREE.Euler(rx, ry, rz, 'XYZ') = Rx(rx) * Ry(ry) * Rz(rz)。"""
    cx, sx = math.cos(math.radians(rx_deg)), math.sin(math.radians(rx_deg))
    cy, sy = math.cos(math.radians(ry_deg)), math.sin(math.radians(ry_deg))
    cz, sz = math.cos(math.radians(rz_deg)), math.sin(math.radians(rz_deg))
    rx = ((1.0, 0.0, 0.0), (0.0, cx, -sx), (0.0, sx, cx))
    ry = ((cy, 0.0, sy), (0.0, 1.0, 0.0), (-sy, 0.0, cy))
    rz = ((cz, -sz, 0.0), (sz, cz, 0.0), (0.0, 0.0, 1.0))
    return _mat3_mul(_mat3_mul(rx, ry), rz)


def line_orientation_three(line_type, rot_x_ue, rot_y_ue, rot_z_ue):
    """将 Mineprep 行级 UE 旋转角转为上游 Three.js 复合姿态 R_euler(-rx, -ry, +rz) * Rx(placement)。"""
    r_user = three_euler_xyz(-float(rot_x_ue), -float(rot_y_ue), float(rot_z_ue))
    r_place = three_rx(TYPE_ROTATIONS_THREE.get(line_type, 0.0))
    return _mat3_mul(r_user, r_place)


def _snap_zero(val, tol=1e-12):
    """内部状态保留完整 IEEE-754 浮点精度，仅清理 -0.0 与极小数值噪声。"""
    v = float(val)
    return 0.0 if abs(v) < tol else v


def _export_num(val, digits=9, tol=1e-9):
    """导出旋转和行位移时清理浮点误差，默认保留最多九位小数。"""
    v = float(val)
    if abs(v) < tol:
        return 0.0
    r = round(v, digits)
    return 0.0 if r == 0 else r


@dataclass
class OverlaySpec:
    overlay: str = ''
    blend: str = 'source-over'
    opacity: float = 100.0        # 0..100
    colours: list[str] = field(default_factory=list)


@dataclass
class TitleWord:
    id: str = field(default_factory=_short_id)
    text: str = 'Minecraft'
    space_before: bool = True
    font: str = ''                 # 空串表示继承所属行的 font
    texture_source: str = 'premade'  # premade | strip | tileable | gradient | local
    texture: str = 'flat'
    strip: str = 'minecraft-ten/grass'
    strip_per_char: bool = False
    tileable: str = 'checkerboard'
    tileable_scale: float = 2.0
    tileable_x_offset: float = 0.0
    tileable_y_offset: float = 0.0
    tileable_random_rot: bool = False
    tileable_random_mirror: bool = False
    local_file: str = ''
    stops: list[dict] = field(default_factory=lambda: [
        {'colour': '#FFCF76', 'position': 0},
        {'colour': '#DA371E', 'position': 100},
    ])
    gradient_angle: float = 0.0
    # 色彩与叠加
    hue: float = 0.0               # -180..180
    saturation: float = 100.0      # 0..200
    brightness: float = 100.0      # 0..200
    contrast: float = 100.0        # 0..200
    tint: str = '#FFFFFF'
    tint_blend: str = 'multiply'
    tint_opacity: float = 100.0
    overlay_mode: str = 'default'  # default | custom | off
    overlays: list[dict] = field(default_factory=list)  # list of OverlaySpec dicts
    disable_font_overlay: bool = False
    # 描边与立体侧面/内壁着色
    custom_border: bool = False
    border_color: str = '#000000'
    fade: bool = False
    outer_fade: float = 50.0
    edge_brightness: float = 35.0
    custom_edge: bool = False
    edge_color: str = '#000000'
    internal_faces: bool = False
    fade_internal: bool = True
    internal_fade: float = 75.0
    custom_internal: bool = False
    internal_color: str = '#000000'
    side_faces: bool = False
    fade_sides: bool = True
    side_fade: float = 75.0
    custom_side: bool = False
    side_color: str = '#000000'
    # 替换字形（如 {'Creeper A': True}）
    alternates: dict[str, bool] = field(default_factory=dict)
    # 词级偏移/旋转/缩放与 UE 光照覆写（旋转与行级一致沿用 UE Pitch/Yaw/Roll 符号）
    scale_x: float = 1.0
    scale_y: float = 1.0
    scale_z: float = 1.0
    offset_x: float = 0.0          # 字体单位：水平微调（右为正）
    offset_y: float = 0.0          # 字体单位：垂直微调（上为正）
    offset_z: float = 0.0          # 字体单位：前后微调（前为正）
    rotation_x: float = 0.0        # UE Pitch 仰俯（度）
    rotation_y: float = 0.0        # UE Yaw 偏航（度）
    rotation_z: float = 0.0        # UE Roll 倾斜（度）
    lighting: str = 'inherit'      # inherit | unlit | lit
    emissive: float = -1.0         # <0 表示继承行/全局；>=0 覆写自发光倍率
    bypass_filmic: str = 'inherit' # inherit | off | on | holdout（准确原色模式）


@dataclass
class TitleLine:
    id: str = field(default_factory=_short_id)
    kind: str = 'text'             # text | shape
    line_type: str = 'top'         # top | bottom | small | splash
    font: str = catalog.DEFAULT_FONT
    shape: str = ''                # 当 kind == 'shape' 时有效（如 cube / heart / dungeons-skull / minecraft-ten-blank）
    words: list[TitleWord] = field(default_factory=lambda: [TitleWord()])
    hidden: bool = False
    # 排版与几何
    depth: float | None = None     # None 表示按字体与 line_type 自动取默认深度
    depth_anchor: str = ''         # '' 跟随行类型默认 | front | middle | back
    thickness: float = 1.0         # 厚度倍率
    border: float | None = None    # None 表示按字体与 line_type 自动取默认描边宽度
    clip_holes: bool | None = None
    # 像素投影（MC 原版标语风格：同网格内偏移暗色投影层，可复用到任意行）
    drop_shadow: bool = False
    shadow_color: str = '#2E2E00'
    shadow_offset_x: float = 1.0   # 以字体像素块为单位（+1.0 = 向右 1 像素）
    shadow_offset_y: float = -1.0  # 以字体像素块为单位（-1.0 = 向下 1 像素）
    shadow_depth_gap: float = 0.6  # 投影层相对主字背面的前后微距（字体单位，防 Z-fighting）
    spacing: float | None = None   # 额外字距（字体单位）
    space_width: float | None = None
    kerning: bool = True
    terminators: bool = False
    # 自动对齐宽度
    match_width: str = ''          # 参考行 line.id（空串为不自动对齐）
    match_scale_y: bool = True     # True 等比缩放不变形；False 仅水平缩放
    # 弧形弯曲（Arc）
    arc_mode: str = 'stretch'      # stretch | move
    arc_top: float = 0.0           # -1.0..1.0（负值中间拱起，正值两端翘起）
    arc_bottom: float = 0.0
    arc_move: float = 0.0          # move 模式垂直弧度幅度
    arc_centre: float = 50.0       # 0..100 弧心位置百分比
    arc_marked: bool = True
    # 行级变换（在 UE 中作为行空物体相对变换：单位为字体基准像素/度）
    scale_x: float = 1.0
    scale_y: float = 1.0
    scale_z: float = 1.0
    offset_x: float = 0.0          # 左右偏移（字体单位，右为正）
    offset_y: float = 0.0          # 上下偏移（字体单位，上为正）
    offset_z: float = 0.0          # 前后偏移（字体单位，前为正）
    rotation_x: float = 0.0        # Pitch 仰俯（度）
    rotation_y: float = 0.0        # Yaw 偏航（度）
    rotation_z: float = 0.0        # Roll 平面倾斜（度，正值如 +20 对应标语右上斜）
    row_spacing: float = 0.0
    row: int | None = None         # 可选显式上游行号（0 / 正负整数；None 时按同类行顺序自动排布）
    # UE 行级光照与准确原色覆写
    lighting: str = 'inherit'      # inherit | unlit | lit
    emissive: float = -1.0         # <0 继承全局
    bypass_filmic: str = 'inherit' # inherit | off | on | holdout


@dataclass
class TitleDocument:
    version: int = DOC_VERSION
    name: str = ''
    lines: list[TitleLine] = field(default_factory=lambda: [TitleLine()])
    height_cm: float = 100.0
    lighting: str = 'unlit'        # 全局默认：unlit | lit
    emissive: float = 0.0          # 全局默认受光自发光增益
    bypass_filmic: str = 'off'     # 全局原色模式：off | on（原色材质）| holdout（HoldoutComposite）
    output_mode: str = 'words'     # actors | words | merged | ism | pcg | niagara
    location: tuple[float, float, float] = (0.0, 0.0, 0.0)

    def to_dict(self):
        data = asdict(self)
        data['location'] = list(self.location)
        return data

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict):
            raise ValueError('无效的标题文档数据。')
        lines = []
        for lraw in raw.get('lines') or ():
            words = []
            for wraw in lraw.get('words') or ():
                w = TitleWord(**{k: deepcopy(v) for k, v in wraw.items() if k in TitleWord.__dataclass_fields__})
                words.append(w)
            if not words:
                words = [TitleWord()]
            lkwargs = {k: deepcopy(v) for k, v in lraw.items() if k in TitleLine.__dataclass_fields__ and k != 'words'}
            lines.append(TitleLine(words=words, **lkwargs))
        if not lines:
            lines = [TitleLine()]
        loc = raw.get('location') or (0.0, 0.0, 0.0)
        dkwargs = {k: deepcopy(v) for k, v in raw.items() if k in cls.__dataclass_fields__ and k not in ('lines', 'location')}
        bf = dkwargs.get('bypass_filmic', 'off')
        if isinstance(bf, bool):
            dkwargs['bypass_filmic'] = 'on' if bf else 'off'
        elif bf not in ('off', 'on', 'holdout'):
            dkwargs['bypass_filmic'] = 'off'
        return cls(lines=lines, location=(float(loc[0]), float(loc[1]), float(loc[2])), **dkwargs)

    def clone(self):
        return TitleDocument.from_dict(self.to_dict())

    def line_by_id(self, line_id):
        for line in self.lines:
            if line.id == line_id:
                return line
        return None

    def find_word(self, line_id, word_id):
        line = self.line_by_id(line_id)
        if line is None:
            return None, None
        for w in line.words:
            if w.id == word_id:
                return line, w
        return line, (line.words[0] if line.words else None)

    def summary_label(self):
        if self.name.strip():
            return self.name.strip()
        for line in self.lines:
            if line.hidden:
                continue
            if line.kind == 'shape':
                return line.shape or 'Shape'
            txt = line_text(line)
            if txt:
                return txt[:20]
        return 'Title'


def line_text(line):
    """按词的 space_before 拼接整行可读文本（如 mine+c+raft -> minecraft）。"""
    parts = []
    for w in line.words:
        t = w.text.strip()
        if not t:
            continue
        if parts and w.space_before:
            parts.append(' ')
        parts.append(t)
    return ''.join(parts)


def apply_line_type_defaults(line, line_type=None, cache=None):
    """按 top / bottom / small / splash 套用经典默认样式（深度、描边、投影、抵消 Filmic 等）。"""
    lt = line_type or line.line_type
    line.line_type = lt
    tdef = catalog.TYPE_DEFAULTS.get(lt, catalog.TYPE_DEFAULTS['top'])
    line.depth = None
    line.border = None
    line.spacing = None
    line.clip_holes = tdef['clip_holes']
    line.drop_shadow = bool(tdef.get('drop_shadow', False))
    line.shadow_color = str(tdef.get('shadow_color', '#2E2E00'))
    line.shadow_offset_x = float(tdef.get('shadow_offset_x', 1.0))
    line.shadow_offset_y = float(tdef.get('shadow_offset_y', -1.0))
    line.shadow_depth_gap = float(tdef.get('shadow_depth_gap', 0.6))
    line.bypass_filmic = str(tdef.get('bypass_filmic', 'inherit'))
    for w in line.words:
        w.fade = tdef['fade']
        w.outer_fade = float(tdef['outer_fade'])
        w.internal_faces = tdef['internal_faces']
        w.fade_internal = tdef['fade_internal']
        w.internal_fade = float(tdef['internal_fade'])
        w.side_faces = tdef['side_faces']
        w.fade_sides = tdef['fade_sides']
        w.side_fade = float(tdef['side_fade'])
        if lt == 'splash':
            w.texture_source = 'gradient'
            w.stops = deepcopy(tdef['stops'])
            w.custom_border = False
        elif w.texture_source == 'gradient':
            w.stops = deepcopy(tdef['stops'])
    return line


def make_line(line_type='top', text='MINECRAFT', *, font=catalog.DEFAULT_FONT, cache=None):
    if line_type == 'splash':
        return make_splash_line(text, cache=cache)
    tex = catalog.default_texture(font, line_type, cache) if catalog.is_ready(cache) else 'flat'
    word = TitleWord(text=text, texture_source='premade', texture=tex)
    line = TitleLine(kind='text', line_type=line_type, font=font, words=[word])
    return apply_line_type_defaults(line, line_type, cache)


def make_splash_line(text='0.7-pre1!', *, cache=None):
    """创建原版 Minecraft 黄色平面标语（Mojangles/minecraft-seven + 1px 暗黄投影 + 抵消 Filmic）。"""
    avail = catalog.fonts(cache) if catalog.is_ready(cache) else {}
    if not avail or 'minecraft-seven' in avail:
        font = 'minecraft-seven'
    elif 'minecraft-five-bold' in avail:
        font = 'minecraft-five-bold'
    else:
        font = catalog.DEFAULT_FONT
    word = TitleWord(
        text=text,
        texture_source='gradient',
        stops=[{'colour': '#FFFF00', 'position': 0}, {'colour': '#FFFF00', 'position': 100}],
    )
    line = TitleLine(
        kind='text',
        line_type='splash',
        font=font,
        words=[word],
        offset_x=96.0,
        offset_y=-24.0,
        offset_z=24.0,
        rotation_z=20.0,
    )
    return apply_line_type_defaults(line, 'splash', cache)


def make_shape_line(shape_id='heart', *, cache=None):
    tex = 'flat'
    if catalog.is_ready(cache):
        stexs = catalog.shape_textures(shape_id, cache)
        if 'flat' not in stexs and stexs:
            tex = next(iter(stexs))
    word = TitleWord(text='', texture_source='premade', texture=tex)
    return TitleLine(kind='shape', line_type='top', shape=shape_id, words=[word], border=2.0)


def split_line_words_by_space(line, word_id=None):
    """按空格拆分为独立可配色的词（保留原样式）；指定 word_id 时仅拆分该词。"""
    new_words = []
    for w in line.words:
        if word_id is not None and w.id != word_id:
            new_words.append(w)
            continue
        parts = [p for p in w.text.split(' ') if p]
        if len(parts) <= 1:
            new_words.append(w)
            continue
        for idx, part in enumerate(parts):
            clone = deepcopy(w)
            clone.id = w.id if idx == 0 else _short_id()
            clone.text = part
            clone.space_before = w.space_before if idx == 0 else True
            new_words.append(clone)
    line.words = new_words or [TitleWord()]
    return line


BUILTIN_PRESET_ORDER = ('minecraft_java_edition', 'unreal_mineprep')
BUILTIN_PRESET_LABELS = {
    'minecraft_java_edition': ('Minecraft Java版', 'Minecraft: Java Edition'),
    'unreal_mineprep': ('Unreal Mineprep 封面', 'Unreal Mineprep Cover'),
}


def builtin_presets_dir():
    """返回随模组跟踪的内置 .mctitle 预设目录。"""
    return Path(__file__).resolve().parent / 'presets'


def user_presets_dir():
    """返回用户自定义 .mctitle 预设目录（位于工程 Saved/Mineprep/TitleGenerator/presets，不污染 Git）。"""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if any(parent.glob('*.uproject')):
            return parent / 'Saved' / 'Mineprep' / 'TitleGenerator' / 'presets'
    return catalog.cache_dir() / 'presets'


def list_presets(*, builtin_dir=None, user_dir=None):
    """纯文件驱动扫描内置 presets/*.mctitle 与用户 Saved/Mineprep/TitleGenerator/presets/*.mctitle。"""
    bdir = Path(builtin_dir) if builtin_dir is not None else builtin_presets_dir()
    udir = Path(user_dir) if user_dir is not None else user_presets_dir()
    items = []
    seen_builtin = set()

    if bdir.is_dir():
        for pid in BUILTIN_PRESET_ORDER:
            p = bdir / f'{pid}.mctitle'
            if not p.is_file():
                continue
            zh, en = BUILTIN_PRESET_LABELS[pid]
            items.append({
                'id': pid,
                'label_zh': zh,
                'label_en': en,
                'path': p,
                'builtin': True,
            })
            seen_builtin.add(pid.casefold())

        for p in sorted(bdir.glob('*.mctitle'), key=lambda f: f.stem.casefold()):
            if p.stem.casefold() in seen_builtin:
                continue
            seen_builtin.add(p.stem.casefold())
            items.append({
                'id': f'builtin:{p.stem}',
                'label_zh': p.stem,
                'label_en': p.stem,
                'path': p,
                'builtin': True,
            })

    used_ids = {it['id'].casefold() for it in items}
    if udir.is_dir():
        for p in sorted(udir.glob('*.mctitle'), key=lambda f: f.stem.casefold()):
            pid = f'user:{p.stem}'
            if pid.casefold() in used_ids:
                continue
            used_ids.add(pid.casefold())
            items.append({
                'id': pid,
                'label_zh': p.stem,
                'label_en': p.stem,
                'path': p,
                'builtin': False,
            })
    return items


def load_preset(preset_id, *, cache=None, builtin_dir=None, user_dir=None):
    """按预设 ID 从对应 .mctitle 文件加载 (TitleDocument, warnings)。"""
    entries = list_presets(builtin_dir=builtin_dir, user_dir=user_dir)
    target = next((e for e in entries if e['id'] == preset_id), None)
    if target is None:
        target = next((e for e in entries if e['id'].casefold() == str(preset_id).casefold()), None)
    if target is not None and target['path'] is not None and target['path'].is_file():
        raw = json.loads(target['path'].read_text(encoding='utf-8'))
        return load_mctitle(raw, cache=cache)
    raise FileNotFoundError(f'找不到标题预设：{preset_id}')


def starter_preset(preset_id='minecraft_java_edition', *, cache=None, builtin_dir=None):
    """按内置预设 ID 加载 presets/<id>.mctitle（纯文件驱动）。"""
    bdir = Path(builtin_dir) if builtin_dir is not None else builtin_presets_dir()
    p = bdir / f'{preset_id}.mctitle'
    if not p.is_file():
        avail = [e['id'] for e in list_presets(builtin_dir=bdir, user_dir=Path('')) if e['builtin']]
        raise ValueError(f'找不到内置预设：{preset_id}（可用：{", ".join(avail) or "无"}）')
    raw = json.loads(p.read_text(encoding='utf-8'))
    doc, _ = load_mctitle(raw, cache=cache)
    return doc


def default_document(*, cache=None, builtin_dir=None, user_dir=None):
    """返回面板无草稿时的初始文档与对应预设 ID；若预设目录为空则创建普通 MINECRAFT 主标题。"""
    for entry in list_presets(builtin_dir=builtin_dir, user_dir=user_dir):
        if entry['path'] is not None and entry['path'].is_file():
            try:
                raw = json.loads(entry['path'].read_text(encoding='utf-8'))
                doc, _ = load_mctitle(raw, cache=cache)
                return doc, entry['id']
            except Exception:
                continue
    return TitleDocument(lines=[make_line('top', 'MINECRAFT', cache=cache)]), ''


def line_asset_hash(doc, line, resolved_match_scale=1.0):
    """计算单行的网格+贴图资产指纹（忽略纯行空物体位移/旋转，但包含 match_scale 和所有文字/字体/纹理参数）。"""
    ld = asdict(line)
    for k in ('offset_x', 'offset_y', 'offset_z', 'rotation_x', 'rotation_y', 'rotation_z'):
        ld.pop(k, None)
    payload = {
        'line': ld,
        'match_scale': round(float(resolved_match_scale), 4),
        'height_cm': doc.height_cm,
        'global_lighting': doc.lighting,
        'global_emissive': doc.emissive,
        'global_bypass_filmic': doc.bypass_filmic,
        'output_mode': doc.output_mode,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode('utf-8')
    return hashlib.sha1(blob).hexdigest()[:12]


# ---------------------------------------------------------------------------
# .mctitle 双向编解码（与 mctitlegenerator.com 互通）
# ---------------------------------------------------------------------------

# 只为网页格式无法表达的设置添加扩展。文字、颜色和变换仍以标准字段为准。
_SCENE_KEYS = ('lighting', 'emissive', 'bypass_filmic')
_DOC_KEYS = (*_SCENE_KEYS, 'name', 'height_cm', 'output_mode', 'location')
_LINE_KEYS = (*_SCENE_KEYS, 'thickness', 'drop_shadow', 'shadow_color', 'shadow_offset_x',
              'shadow_offset_y', 'shadow_depth_gap')
_WORD_KEYS = (*_SCENE_KEYS, 'strip_per_char')


def _extras(obj, keys):
    return {k: getattr(obj, k) for k in keys if getattr(obj, k) != obj.__dataclass_fields__[k].default}


def _read_extras(obj, data, keys):
    if not isinstance(data, dict):
        return
    for key in keys:
        if key not in data:
            continue
        cur = getattr(obj, key)
        val = data[key]
        if isinstance(cur, tuple) and key == 'location' and isinstance(val, (list, tuple)):
            setattr(obj, key, tuple(float(v) for v in val))
        else:
            setattr(obj, key, type(cur)(val))


def _decode_mctitle_word(wdata, base_line, line_type, font_id, warnings, cache=None):
    merged = {**base_line, **wdata}
    tdef = catalog.TYPE_DEFAULTS.get(line_type, catalog.TYPE_DEFAULTS['top'])
    avail_fonts = catalog.fonts(cache) if catalog.is_ready(cache) else {}
    w_font = str(merged.get('font') or font_id)
    if avail_fonts and w_font not in avail_fonts:
        warnings.append(f'找不到字体 {w_font}，已改用 {font_id}。')
        w_font = font_id
    word = TitleWord(
        text=str(merged.get('text', '')),
        space_before=bool(merged.get('spaceBefore', True)),
        font='' if w_font == font_id else w_font,
        hue=float(merged.get('hue', 0.0)),
        saturation=float(merged.get('saturation', 100.0)),
        brightness=float(merged.get('brightness', 100.0)),
        contrast=float(merged.get('contrast', 100.0)),
        tint=str(merged.get('colour', '#FFFFFF')).upper(),
        tint_blend=str(merged.get('blend', 'multiply')),
        tint_opacity=float(merged.get('colourOpacity', 100.0)),
        custom_border=bool(merged.get('customBorder', False)),
        border_color=str(merged.get('borderColour', '#000000')).upper(),
        fade=bool(merged.get('fade', tdef['fade'])),
        outer_fade=float(merged.get('outerFade', tdef['outer_fade'])),
        edge_brightness=float(merged.get('edgeBrightness', 35.0)),
        custom_edge=bool(merged.get('customEdge', False)),
        edge_color=str(merged.get('edgeColour', '#000000')).upper(),
        internal_faces=bool(merged.get('internalFaces', tdef['internal_faces'])),
        fade_internal=bool(merged.get('fadeInternal', tdef['fade_internal'])),
        internal_fade=float(merged.get('internalFade', tdef['internal_fade'])),
        custom_internal=bool(merged.get('customInternal', False)),
        internal_color=str(merged.get('internalColour', '#000000')).upper(),
        side_faces=bool(merged.get('sideFaces', tdef['side_faces'])),
        fade_sides=bool(merged.get('fadeSides', tdef['fade_sides'])),
        side_fade=float(merged.get('sideFade', tdef['side_fade'])),
        custom_side=bool(merged.get('customSide', False)),
        side_color=str(merged.get('sideColour', '#000000')).upper(),
        disable_font_overlay=bool(merged.get('disableFontOverlay', False)),
        scale_x=float(merged.get('wordScaleX', 1.0)),
        scale_y=float(merged.get('wordScaleY', 1.0)),
        scale_z=float(merged.get('wordScaleZ', 1.0)),
        offset_x=float(merged.get('wordTranslateX', 0.0)),
        offset_y=float(merged.get('wordTranslateY', 0.0)),
        offset_z=float(merged.get('wordTranslateZ', 0.0)),
        rotation_x=_snap_zero(-float(merged.get('wordRotationX', 0.0))),
        rotation_y=_snap_zero(-float(merged.get('wordRotationY', 0.0))),
        rotation_z=_snap_zero(float(merged.get('wordRotationZ', 0.0))),
    )
    if isinstance(merged.get('alternates'), dict):
        word.alternates = {str(k): bool(v) for k, v in merged['alternates'].items()}

    src = str(merged.get('textureSource', 'premade'))
    if src == 'gradient':
        word.texture_source = 'gradient'
        raw_stops = merged.get('stops')
        if isinstance(raw_stops, list) and len(raw_stops) >= 2:
            word.stops = [
                {'colour': str(s.get('colour', '#FFFFFF')).upper(), 'position': float(s.get('position', 0))}
                for s in raw_stops if isinstance(s, dict)
            ]
        else:
            word.stops = deepcopy(tdef['stops'])
        word.gradient_angle = float(merged.get('gradientAngle', 0.0))
    elif src == 'tileable':
        tsrc = merged.get('tileableSource', 'premade')
        if tsrc == 'minecraft':
            warnings.append(f'{word.text} 的方块贴图不可用，已改用圆石纹理。')
            word.texture_source = 'tileable'
            word.tileable = 'classic_cobblestone'
        else:
            word.texture_source = 'tileable'
            tid = str(merged.get('tileableVariant') or merged.get('tileable') or 'checkerboard')
            word.tileable = tid
        word.tileable_scale = float(merged.get('tileableScale', 2.0))
        word.tileable_x_offset = float(merged.get('tileableXOffset', 0.0))
        word.tileable_y_offset = float(merged.get('tileableYOffset', 0.0))
        word.tileable_random_rot = bool(merged.get('tileableRandomRotations', False))
        word.tileable_random_mirror = bool(merged.get('tileableRandomMirroring', False))
    elif src == 'custom':
        ct = merged.get('customTexture')
        if isinstance(ct, str) and ct.startswith('data:image/'):
            warnings.append(f'{word.text} 的内嵌图片已替换为渐变，可重新选择本地图片。')
            word.texture_source = 'gradient'
            word.stops = deepcopy(tdef['stops'])
        else:
            word.texture_source = 'local'
            word.local_file = str(ct or '')
    else:
        # premade：可能是字体专属 texture，也可能是 strips 里的长条纹理！
        tex_id = str(merged.get('textureVariant') or merged.get('texture') or '')
        eff_font = word.font or font_id
        if not tex_id:
            tex_id = catalog.default_texture(eff_font, line_type, cache) if catalog.is_ready(cache) else 'flat'
        if merged.get('shape'):
            word.texture = tex_id
        elif catalog.is_ready(cache):
            ftexs = catalog.font_textures(eff_font, cache) if eff_font in catalog.fonts(cache) else {}
            if tex_id in ftexs:
                word.texture_source = 'premade'
                word.texture = tex_id
            else:
                sinfo = catalog.resolve_strip(tex_id, eff_font, cache)
                if sinfo is not None:
                    word.texture_source = 'strip'
                    word.strip = sinfo['key']
                else:
                    warnings.append(f'字体 {eff_font} 没有纹理 {tex_id}，已改用 flat。')
                    word.texture_source = 'premade'
                    word.texture = 'flat'
        else:
            word.texture_source = 'premade'
            word.texture = tex_id

    # 叠加层
    omode = str(merged.get('overlayMode', 'default'))
    word.overlay_mode = omode if omode in ('default', 'custom', 'off') else 'default'
    if isinstance(merged.get('overlays'), list):
        ov_list = []
        for ov in merged['overlays']:
            if not isinstance(ov, dict) or not ov.get('overlay'):
                continue
            ov_list.append({
                'overlay': str(ov['overlay']),
                'blend': str(ov.get('blend', 'source-over')),
                'opacity': float(ov.get('opacity', 100.0)),
                'colours': [str(c).upper() for c in (ov.get('colours') or [])],
            })
        word.overlays = ov_list

    return word


def load_mctitle(source, *, cache=None):
    """从 .mctitle 文件路径或已解析的 JSON 字典导入为 (TitleDocument, warnings)。"""
    if isinstance(source, (str, Path)):
        p = Path(source)
        raw = json.loads(p.read_text(encoding='utf-8'))
        default_name = p.stem
    elif isinstance(source, dict):
        raw = source
        default_name = str(raw.get('name') or '')
    else:
        raise TypeError('load_mctitle 需要文件路径或字典。')

    if not isinstance(raw, dict):
        raise ValueError('标题文件需要一个 JSON 对象。')
    if raw.get('format') not in (None, MCTITLE_FORMAT):
        raise ValueError(f'不支持的文件格式：{raw.get("format")}')
    raw_lines = raw.get('lines')
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValueError('.mctitle 文件中没有有效的行数据。')

    warnings = []
    version = raw.get('version')
    if version is not None and version != MCTITLE_VERSION:
        warnings.append(f'文件版本为 {version}，按版本 {MCTITLE_VERSION} 读取，部分效果可能有差异。')
    if raw.get('camera'):
        warnings.append('标题文件中的相机设置不会应用到关卡。')
    avail_fonts = catalog.fonts(cache) if catalog.is_ready(cache) else {}
    avail_shapes = catalog.shapes(cache) if catalog.is_ready(cache) else {}

    lines = []
    match_indices = []
    for idx, item in enumerate(raw_lines):
        if not isinstance(item, dict):
            raise ValueError(f'第 {idx + 1} 行格式不正确。')
        extra = item.get('mineprep', {})
        ltype = str(item.get('type', 'top'))
        if extra.get('splash') and ltype == 'small':
            ltype = 'splash'
        elif ltype not in ('top', 'bottom', 'small'):
            warnings.append(f'第 {idx + 1} 行的类型 {ltype} 暂不支持，已改用主标题。')
            ltype = 'top'

        shape_id = item.get('shape')
        if shape_id is not None and avail_shapes and shape_id not in avail_shapes:
            warnings.append(f'找不到形状 {shape_id}，已改用立方体。')
            shape_id = 'cube'

        font_id = str(item.get('font') or catalog.DEFAULT_FONT)
        if item.get('customFont') or (avail_fonts and font_id not in avail_fonts):
            warnings.append(f'找不到字体 {font_id}，已改用 {catalog.DEFAULT_FONT}。')
            font_id = catalog.DEFAULT_FONT

        raw_words = item.get('words') if isinstance(item.get('words'), list) and item.get('words') else [item]
        if not all(isinstance(w, dict) for w in raw_words):
            raise ValueError(f'第 {idx + 1} 行的词格式不正确。')
        base_line = {k: v for k, v in item.items() if k != 'words'}
        base_line['font'] = font_id
        words = [_decode_mctitle_word(w, base_line, ltype, font_id, warnings, cache) for w in raw_words]
        for word, raw_word, settings in zip(words, raw_words, extra.get('words', ())):
            _read_extras(word, settings, _WORD_KEYS)
            raw_src = str(raw_word.get('textureSource') or item.get('textureSource') or 'premade')
            # 标准字段明确指定 gradient / tileable / custom 时，优先遵循标准字段，忽略残留扩展纹理字段
            if settings.get('local_file') and raw_src == 'premade' and word.texture_source == 'premade':
                word.texture_source = 'local'
                word.local_file = settings['local_file']
                if not Path(word.local_file).is_file():
                    warnings.append(f'找不到本地图片 {word.local_file}，请重新选择。')
            if settings.get('strip'):
                strip_id = str(settings['strip'])
                strip_short = strip_id.split('/')[-1]
                if word.texture_source == 'strip' and word.strip.split('/')[-1] == strip_short:
                    word.strip = strip_id
                elif raw_src == 'premade' and word.texture_source == 'premade' and word.texture == strip_short:
                    word.texture_source = 'strip'
                    word.strip = strip_id
        tdef = catalog.TYPE_DEFAULTS[ltype]

        rot_x = _snap_zero(-float(item.get('rotationX', 0.0)))
        rot_y = _snap_zero(-float(item.get('rotationY', 0.0)))
        rot_z = _snap_zero(float(item.get('rotationZ', 0.0)))
        raw_t = (
            float(item.get('translateX', 0.0)),
            float(item.get('translateY', 0.0)),
            float(item.get('translateZ', 0.0)),
        )
        if any(abs(v) > 1e-12 for v in raw_t):
            r_tot = line_orientation_three(ltype, rot_x, rot_y, rot_z)
            off_x, off_y, off_z = (_snap_zero(v) for v in mat3_vec(r_tot, raw_t))
        else:
            off_x, off_y, off_z = 0.0, 0.0, 0.0
        raw_row = item.get('row')
        row_val = int(raw_row) if isinstance(raw_row, int) and not isinstance(raw_row, bool) else None

        line = TitleLine(
            kind='shape' if shape_id is not None else 'text',
            shape=shape_id or '',
            line_type=ltype,
            font=font_id,
            words=words,
            hidden=bool(item.get('hidden', False)),
            depth=float(item['depth']) if item.get('depth') is not None else None,
            depth_anchor=str(item['depthAnchor']) if item.get('depthAnchor') in ('front', 'middle', 'back') else '',
            border=float(item['border']) if item.get('border') is not None else None,
            clip_holes=bool(item['clipHoles']) if 'clipHoles' in item else tdef['clip_holes'],
            spacing=float(item['spacing']) if item.get('spacing') is not None else None,
            space_width=float(item['spaceWidth']) if item.get('spaceWidth') is not None else None,
            kerning=bool(item.get('kerning', True)),
            terminators=bool(item.get('terminators', False)),
            match_scale_y=bool(item.get('matchScaleY', False)),
            arc_mode=str(item.get('arcMode', 'stretch')),
            arc_top=float(item.get('arcTop', 0.0)),
            arc_bottom=float(item.get('arcBottom', 0.0)),
            arc_move=float(item.get('arcMove', 0.0)),
            arc_centre=float(item.get('arcCentre', 50.0)),
            arc_marked=bool(item.get('arcMarked', True)),
            scale_x=float(item.get('scaleX', 1.0)),
            scale_y=float(item.get('scaleY', 1.0)),
            scale_z=float(item.get('scaleZ', 1.0)),
            offset_x=off_x,
            offset_y=off_y,
            offset_z=off_z,
            rotation_x=rot_x,
            rotation_y=rot_y,
            rotation_z=rot_z,
            row_spacing=float(item.get('rowSpacing', 0.0)),
            row=row_val,
        )
        _read_extras(line, extra, _LINE_KEYS)
        if any(obj.get(k) for obj in [item, *raw_words] for k in ('twistRibbon', 'twistDoor', 'twistFan', 'layerSettings')):
            warnings.append(f'第 {idx + 1} 行的扭转或分层样式暂不支持。')
        lines.append(line)
        match_indices.append(item.get('matchWidth'))

    # 绑定 matchWidth 引用（避免自引用/越界）
    for idx, ref in enumerate(match_indices):
        if type(ref) is int and 0 <= ref < len(lines) and ref != idx:
            lines[idx].match_width = lines[ref].id
        elif ref is not None:
            warnings.append(f'第 {idx + 1} 行的宽度参照无效，已取消对齐。')

    doc = TitleDocument(name=default_name, lines=lines)
    _read_extras(doc, raw.get('mineprep', {}), _DOC_KEYS)
    if doc.output_mode not in ('words', 'actors', 'merged', 'ism', 'pcg', 'niagara') or len(doc.location) != 3:
        raise ValueError('标题的输出模式或位置无效。')
    return doc, warnings


def _encode_texture(wd, word, line):
    if word.texture_source == 'tileable':
        key, ident = 'tileable', word.tileable
        info = catalog.tileables().get(ident)
    else:
        key = 'texture'
        font = word.font or line.font
        if word.texture_source == 'strip':
            ident = word.strip.split('/')[-1]
            info = catalog.resolve_strip(word.strip, font)
        else:
            ident = word.texture
            info = (catalog.shape_textures(line.shape) if line.kind == 'shape' else
                    catalog.font_textures(font) if font in catalog.fonts() else {}).get(ident)
    if info and info.get('parent_id'):
        wd[key] = info['parent_id']
        wd[key + 'Variant'] = ident
    else:
        wd[key] = ident


def export_mctitle(doc, path=None):
    """将 TitleDocument 导出为上游兼容的 .mctitle JSON 字典（若传入 path 则同时写盘）。"""
    id_to_index = {line.id: i for i, line in enumerate(doc.lines)}
    out_lines = []
    for line in doc.lines:
        base = {}
        extra = _extras(line, _LINE_KEYS)
        if line.line_type == 'splash':
            extra['splash'] = True
        word_extras = []
        for word in line.words:
            settings = _extras(word, _WORD_KEYS)
            if word.texture_source == 'local':
                settings['local_file'] = word.local_file
            elif word.texture_source == 'strip':
                settings['strip'] = word.strip
            word_extras.append(settings)
        if any(word_extras):
            extra['words'] = word_extras
        if extra:
            base['mineprep'] = extra
        if line.line_type != 'top':
            base['type'] = 'small' if line.line_type == 'splash' else line.line_type
        if line.hidden:
            base['hidden'] = True
        if line.kind == 'shape':
            base['shape'] = line.shape or 'cube'
        else:
            if line.font and line.font != catalog.DEFAULT_FONT:
                base['font'] = line.font
            if line.spacing is not None:
                base['spacing'] = line.spacing
            if line.space_width is not None:
                base['spaceWidth'] = line.space_width
            if not line.kerning:
                base['kerning'] = False
            if line.terminators:
                base['terminators'] = True
            if line.arc_top:
                base['arcTop'] = line.arc_top
            if line.arc_bottom:
                base['arcBottom'] = line.arc_bottom
            if line.arc_move:
                base['arcMove'] = line.arc_move
            if line.arc_mode != 'stretch':
                base['arcMode'] = line.arc_mode
            if line.arc_centre != 50.0:
                base['arcCentre'] = line.arc_centre
            if not line.arc_marked:
                base['arcMarked'] = False

        if line.depth is not None:
            base['depth'] = line.depth
        if line.depth_anchor in ('front', 'middle', 'back'):
            base['depthAnchor'] = line.depth_anchor
        if line.border is not None:
            base['border'] = line.border
        if line.clip_holes is not None:
            base['clipHoles'] = line.clip_holes
        if line.match_width and line.match_width in id_to_index:
            base['matchWidth'] = id_to_index[line.match_width]
        if line.match_scale_y:
            base['matchScaleY'] = True
        if line.row is not None:
            base['row'] = int(line.row)
        for attr, key, default in (
            ('scale_x', 'scaleX', 1.0), ('scale_y', 'scaleY', 1.0), ('scale_z', 'scaleZ', 1.0),
            ('row_spacing', 'rowSpacing', 0.0),
        ):
            val = getattr(line, attr)
            if abs(val - default) > 1e-6:
                base[key] = val
        # 行级世界偏移 -> 上游 Three.js 旋转后局部轴 translateX/Y/Z
        if any(abs(v) > 1e-9 for v in (line.offset_x, line.offset_y, line.offset_z)):
            r_tot = line_orientation_three(line.line_type, line.rotation_x, line.rotation_y, line.rotation_z)
            local_t = mat3_t_vec(r_tot, (line.offset_x, line.offset_y, line.offset_z))
            for key, val in zip(('translateX', 'translateY', 'translateZ'), local_t):
                cv = _export_num(val)
                if abs(cv) > 1e-9:
                    base[key] = cv
        # 行级 UE 旋转角 -> 上游 Three.js 符号 rotationX/Y/Z
        for key, val in (
            ('rotationX', _export_num(-line.rotation_x)),
            ('rotationY', _export_num(-line.rotation_y)),
            ('rotationZ', _export_num(line.rotation_z)),
        ):
            if abs(val) > 1e-9:
                base[key] = val

        encoded_words = []
        defaults = catalog.TYPE_DEFAULTS[base.get('type', 'top')]
        for idx, w in enumerate(line.words):
            wd = {} if line.kind == 'shape' else {'text': w.text}
            if idx > 0 and not w.space_before:
                wd['spaceBefore'] = False
            if w.font and w.font != line.font:
                wd['font'] = w.font
            if w.texture_source == 'gradient':
                wd['textureSource'] = 'gradient'
                wd['stops'] = deepcopy(w.stops)
                if w.gradient_angle:
                    wd['gradientAngle'] = w.gradient_angle
            elif w.texture_source == 'tileable':
                wd['textureSource'] = 'tileable'
                _encode_texture(wd, w, line)
                if w.tileable_scale != 2.0:
                    wd['tileableScale'] = w.tileable_scale
                if w.tileable_x_offset:
                    wd['tileableXOffset'] = w.tileable_x_offset
                if w.tileable_y_offset:
                    wd['tileableYOffset'] = w.tileable_y_offset
                if w.tileable_random_rot:
                    wd['tileableRandomRotations'] = True
                if w.tileable_random_mirror:
                    wd['tileableRandomMirroring'] = True
            elif w.texture_source in ('strip', 'premade'):
                _encode_texture(wd, w, line)
            for attr, key in (
                ('fade', 'fade'), ('outer_fade', 'outerFade'), ('internal_faces', 'internalFaces'),
                ('fade_internal', 'fadeInternal'), ('internal_fade', 'internalFade'),
                ('side_faces', 'sideFaces'), ('fade_sides', 'fadeSides'), ('side_fade', 'sideFade'),
                ('edge_brightness', 'edgeBrightness'), ('disable_font_overlay', 'disableFontOverlay'),
                ('scale_x', 'wordScaleX'), ('scale_y', 'wordScaleY'), ('scale_z', 'wordScaleZ'),
                ('offset_x', 'wordTranslateX'), ('offset_y', 'wordTranslateY'), ('offset_z', 'wordTranslateZ'),
            ):
                value = getattr(w, attr)
                if value != defaults.get(attr, TitleWord.__dataclass_fields__[attr].default):
                    wd[key] = value
            for key, val in (
                ('wordRotationX', _export_num(-w.rotation_x)),
                ('wordRotationY', _export_num(-w.rotation_y)),
                ('wordRotationZ', _export_num(w.rotation_z)),
            ):
                if abs(val) > 1e-9:
                    wd[key] = val
            if w.hue:
                wd['hue'] = w.hue
            if w.saturation != 100.0:
                wd['saturation'] = w.saturation
            if w.brightness != 100.0:
                wd['brightness'] = w.brightness
            if w.contrast != 100.0:
                wd['contrast'] = w.contrast
            if w.tint.upper() != '#FFFFFF' or w.tint_blend != 'multiply' or w.tint_opacity != 100:
                wd['colour'] = w.tint.lower()
                wd['blend'] = w.tint_blend
                wd['colourOpacity'] = w.tint_opacity
            if w.custom_border:
                wd['customBorder'] = True
                wd['borderColour'] = w.border_color.lower()
            if w.custom_edge:
                wd['customEdge'] = True
                wd['edgeColour'] = w.edge_color.lower()
            if w.custom_internal:
                wd['customInternal'] = True
                wd['internalColour'] = w.internal_color.lower()
            if w.custom_side:
                wd['customSide'] = True
                wd['sideColour'] = w.side_color.lower()
            if w.overlay_mode != 'default':
                wd['overlayMode'] = w.overlay_mode
            if w.overlay_mode == 'custom' and w.overlays:
                wd['overlays'] = deepcopy(w.overlays)
            if w.alternates:
                wd['alternates'] = dict(w.alternates)
            encoded_words.append(wd)

        if len(encoded_words) == 1:
            base.update(encoded_words[0])
        else:
            base['words'] = encoded_words
        out_lines.append(base)

    payload = {'format': MCTITLE_FORMAT, 'version': MCTITLE_VERSION, 'lines': out_lines}
    settings = _extras(doc, _DOC_KEYS)
    if settings:
        payload['mineprep'] = settings
    if path is not None:
        atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False) + '\n')
    return payload


class TitleHistory:
    """轻量文档快照撤销/恢复栈，支持连续拖动与打字按标签与时间窗自动合并。"""

    def __init__(self, initial_state, *, max_steps=50, merge_window=0.6):
        self._stack = [deepcopy(initial_state)]
        self._index = 0
        self._max_steps = max(2, int(max_steps))
        self._merge_window = float(merge_window)
        self._last_merge_key = None
        self._last_time = 0.0

    @property
    def can_undo(self):
        return self._index > 0

    @property
    def can_redo(self):
        return self._index < len(self._stack) - 1

    @property
    def current(self):
        return self._stack[self._index]

    def update_meta(self, **fields):
        """仅更新当前栈顶的附加元数据（如焦点行/词、关联 Actor 路径），不产生新历史记录。"""
        self._stack[self._index].update(fields)

    @staticmethod
    def _state_key(state):
        return (
            state.get('doc'),
            state.get('linked_root_path', ''),
            state.get('linked_title_id', ''),
        )

    def push(self, state, *, merge_key=None, now=None):
        """记录新快照；文档与关联标题均未变化时跳过；同 merge_key 在时间窗内合并替换当前步。"""
        cur = self._stack[self._index]
        if self._state_key(state) == self._state_key(cur):
            return False
        t = time.monotonic() if now is None else float(now)
        if self._index < len(self._stack) - 1:
            del self._stack[self._index + 1:]
            self._last_merge_key = None
        if (
            merge_key is not None
            and merge_key == self._last_merge_key
            and self._index > 0
            and (t - self._last_time) <= self._merge_window
        ):
            if self._state_key(state) == self._state_key(self._stack[self._index - 1]):
                self._stack.pop()
                self._index -= 1
                self._last_merge_key = None
                return True
            self._stack[self._index] = deepcopy(state)
            self._last_time = t
            return True
        self._stack.append(deepcopy(state))
        if len(self._stack) > self._max_steps:
            del self._stack[0]
        self._index = len(self._stack) - 1
        self._last_merge_key = merge_key
        self._last_time = t
        return True

    def undo(self):
        if not self.can_undo:
            return None
        self._index -= 1
        self._last_merge_key = None
        return deepcopy(self._stack[self._index])

    def redo(self):
        if not self.can_redo:
            return None
        self._index += 1
        self._last_merge_key = None
        return deepcopy(self._stack[self._index])
