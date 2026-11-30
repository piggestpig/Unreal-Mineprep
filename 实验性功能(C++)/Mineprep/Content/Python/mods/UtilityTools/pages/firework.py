"""用数据表记录烟花粒子形状。

表格沿用 ``/Game/table/示例结构表`` 的行结构。一个表最多四种烟花。
第一行 ``不同种类起始行数`` 的 Coord 四个分量是每种烟花的起始行号，用不到的分量写 0。
后面每一行是一个粒子，Coord 的 xyz 是坐标，Z 轴向上。
"""
import json

import cv2
import numpy as np
import unreal
import mineprep
from mineprep import i18n

ID = 'firework'
ORDER = 3
LABEL = i18n('烟花', 'Firework')

SOURCE = '/Game/table/示例结构表'
META_NAME = '不同种类起始行数'
DEFAULT_PATH = '/Game/Mineprep/MC_Blueprint/Niagara/烟花/🎆烟花结构表'
_KIND = 'ABCD'
_ZERO = {'X': 0, 'Y': 0, 'Z': 0, 'W': 0}

_SPHERE = """\
# 球形
count = 386
radius = 1.0
seed = 0
golden = np.pi * (3 - np.sqrt(5))
i = np.arange(count)
z = 1 - (2 * i + 1) / count
ring = np.sqrt(np.maximum(0, 1 - z * z))
theta = golden * i + seed
x = np.cos(theta) * ring * radius
y = np.sin(theta) * ring * radius
z *= radius
points = [(float(a), float(b), float(c)) for a, b, c in zip(x, y, z)]
rng = np.random.default_rng(seed)
rng.shuffle(points)
"""

_STAR = """\
# 星形
speed = 0.5
spread = 0.34
angle = 0.0
shape = np.array([
    [0.0, 1.0],
    [0.3455, 0.309],
    [0.9511, 0.309],
    [0.3795918367346939, -0.12653061224489795],
    [0.6122448979591837, -0.8040816326530612],
    [0.0, -0.35918367346938773],
])
samples = [(1 - t) * shape[c - 1] + t * shape[c]
           for c in range(1, len(shape)) for t in (0.25, 0.5, 0.75, 1.0)]
samples = np.asarray(samples)
pi = np.float32(np.pi)
angles = np.array([angle + float(np.float32(i) * pi) * spread for i in range(3)])
px = samples[:, 0] * speed
pz = samples[:, 1] * speed
x = px[None, :] * np.cos(angles)[:, None]
y = px[None, :] * np.sin(angles)[:, None]
z = np.broadcast_to(pz, x.shape)
flip = np.array([-1.0, 1.0])
cloud = np.stack((
    x[:, :, None] * flip,
    y[:, :, None] * flip,
    np.broadcast_to(z[:, :, None], x.shape + (2,)),
), axis=-1).reshape(-1, 3)
seed = np.array([[shape[0, 0] * speed, 0.0, shape[0, 1] * speed]])
points = [(float(a), float(b), float(c)) for a, b, c in np.vstack((seed, cloud))]
"""

_CREEPER = """\
# 苦力怕
speed = 0.5
spread = 0.034
angle = 0.0
shape = np.array([
    [0.0, 0.2], [0.2, 0.2], [0.2, 0.6], [0.6, 0.6], [0.6, 0.2], [0.2, 0.2],
    [0.2, 0.0], [0.4, 0.0], [0.4, -0.6], [0.2, -0.6], [0.2, -0.4], [0.0, -0.4],
])
samples = [(1 - t) * shape[c - 1] + t * shape[c]
           for c in range(1, len(shape)) for t in (0.25, 0.5, 0.75, 1.0)]
samples = np.asarray(samples)
pi = np.float32(np.pi)
angles = np.array([angle + float(np.float32(i) * pi) * spread for i in range(3)])
px = samples[:, 0] * speed
pz = samples[:, 1] * speed
x = px[None, :] * np.cos(angles)[:, None]
y = px[None, :] * np.sin(angles)[:, None]
z = np.broadcast_to(pz, x.shape)
flip = np.array([-1.0, 1.0])
cloud = np.stack((
    x[:, :, None] * flip,
    y[:, :, None] * flip,
    np.broadcast_to(z[:, :, None], x.shape + (2,)),
), axis=-1).reshape(-1, 3)
seed = np.array([[shape[0, 0] * speed, 0.0, shape[0, 1] * speed]])
points = [(float(a), float(b), float(c)) for a, b, c in np.vstack((seed, cloud))]
"""

_BURST = """\
# 喷发
seed = 0
count = 70
rocket = np.array([0.0, 0.0, 0.0])
rng = np.random.default_rng(seed)
off_x = float(rng.normal() * 0.05)
off_y = float(rng.normal() * 0.05)
x = rocket[0] * 0.5 + rng.normal(size=count) * 0.15 + off_x
y = rocket[1] * 0.5 + rng.normal(size=count) * 0.15 + off_y
z = rocket[2] * 0.5 + rng.random(count) * 0.5
points = [(float(a), float(b), float(c)) for a, b, c in zip(x, y, z)]
"""

_COLORS = ((80, 170, 255), (90, 210, 120), (255, 170, 70), (200, 120, 255))
_MISSING = (-1.0, 0.0, 0.0, 0.0)
_PALETTE = (
    unreal.LinearColor(1.000000, 0.048369, 0.044277, 1.000000),
    unreal.LinearColor(1.000000, 0.353587, 0.032013, 1.000000),
    unreal.LinearColor(1.000000, 0.919622, 0.019145, 1.000000),
    unreal.LinearColor(0.005416, 1.000000, 0.114657, 1.000000),
    unreal.LinearColor(0.024460, 1.000000, 0.752924, 1.000000),
    unreal.LinearColor(0.025406, 0.394839, 1.000000, 1.000000),
    unreal.LinearColor(0.644263, 0.022980, 1.000000, 1.000000),
)


_PREVIEW_FIELDS = frozenset({
    'Colors', 'A', 'B', 'C', 'D',
    'RotationA', 'RotationB', 'RotationC', 'RotationD',
})
_PREVIEW_DELAY = 0.1


class FireworkProps(mineprep.PropertyGroup):
    _autosave_ = True
    Path: str = (DEFAULT_PATH, {'DisplayName': '表格路径', 'Category': '烟花'})
    AutoUpdate: bool = (True, {'DisplayName': '自动更新预览图', 'Category': '烟花'})
    Colors: list[unreal.LinearColor] = (list(_PALETTE), {'DisplayName': '颜色', 'Category': '烟花'})
    RotationA: unreal.Rotator = (unreal.Rotator(pitch=0, yaw=0, roll=0), {'DisplayName': 'A旋转', 'Category': '烟花'})
    RotationB: unreal.Rotator = (unreal.Rotator(pitch=0, yaw=0, roll=0), {'DisplayName': 'B旋转', 'Category': '烟花'})
    RotationC: unreal.Rotator = (unreal.Rotator(pitch=0, yaw=0, roll=0), {'DisplayName': 'C旋转', 'Category': '烟花'})
    RotationD: unreal.Rotator = (unreal.Rotator(pitch=0, yaw=0, roll=0), {'DisplayName': 'D旋转', 'Category': '烟花'})
    A: str = (_SPHERE, {'DisplayName': 'A', 'Category': '烟花', 'MultiLine': True})
    B: str = (_STAR, {'DisplayName': 'B', 'Category': '烟花', 'MultiLine': True})
    C: str = (_CREEPER, {'DisplayName': 'C', 'Category': '烟花', 'MultiLine': True})
    D: str = (_BURST, {'DisplayName': 'D', 'Category': '烟花', 'MultiLine': True})


def _srgb_byte(value):
    value = max(0.0, min(1.0, float(value)))
    if value <= 0.0031308:
        encoded = value * 12.92
    else:
        encoded = 1.055 * (value ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, int(round(encoded * 255.0))))


def _rotate_rows(rows, rotator):
    """绕原点旋转粒子。原点是烟花中心，旋转为零时原样返回。"""
    if not rows or rotator is None:
        return rows
    if float(rotator.pitch) == 0.0 and float(rotator.yaw) == 0.0 and float(rotator.roll) == 0.0:
        return rows
    forward = rotator.get_forward_vector()
    right = rotator.get_right_vector()
    up = rotator.get_up_vector()
    basis = np.array([
        [forward.x, forward.y, forward.z],
        [right.x, right.y, right.z],
        [up.x, up.y, up.z],
    ], np.float64)
    xyz = np.asarray([item[:3] for item in rows], np.float64) @ basis
    rotated = []
    for point, item in zip(xyz, rows):
        kind = tuple(item[3:7]) if len(item) >= 7 else _MISSING
        rotated.append((float(point[0]), float(point[1]), float(point[2]), *kind))
    return rotated


def _palette_bgr(colors):
    return [(_srgb_byte(color.b), _srgb_byte(color.g), _srgb_byte(color.r)) for color in colors or ()]


def _is_number(value):
    return isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool)


def _type_value(value):
    """一个数是颜色索引；1 到 4 个分量按顺序填进 Type。"""
    if _is_number(value):
        return (float(value), 0.0, 0.0, 0.0)
    if isinstance(value, (str, bytes)):
        raise TypeError(str(i18n(
            'color 和 params 的每一项应是数字，或 1 到 4 个分量',
            'Each color or params entry must be a number, or 1 to 4 components',
        )))
    try:
        parts = list(value)
    except TypeError:
        parts = None
    if not parts or len(parts) > 4 or not all(_is_number(part) for part in parts):
        raise TypeError(str(i18n(
            'color 和 params 的每一项应是数字，或 1 到 4 个分量',
            'Each color or params entry must be a number, or 1 to 4 components',
        )))
    numbers = [float(part) for part in parts]
    numbers.extend([0.0] * (4 - len(numbers)))
    return tuple(numbers)


def _particle_rows(points, color, params):
    default = _MISSING if color is None else _type_value(color)
    if params is None:
        chosen = []
    else:
        try:
            chosen = list(params)
        except TypeError:
            raise TypeError(str(i18n(
                'params 应是与 points 对齐的序列',
                'params must be a sequence aligned with points',
            ))) from None
    if len(chosen) > len(points):
        mineprep.warn(i18n(
            'params 比 points 长，多出的项已忽略',
            'params is longer than points; extra entries were ignored',
        ))
        chosen = chosen[:len(points)]
    rows = []
    for index, point in enumerate(points):
        x, y, z = point
        kind = _type_value(chosen[index]) if index < len(chosen) else default
        rows.append((float(x), float(y), float(z), *kind))
    return rows


def render_preview(groups, colors=(), size=512):
    """四宫格示意图。X 向右，Z 向上，点的亮度表示 Y。"""
    slots = [list(group) for group in list(groups)[:4]]
    while len(slots) < 4:
        slots.append([])
    if not any(slots):
        return None
    palette = _palette_bgr(colors)
    cell = size // 2
    image = np.full((size, size, 3), 22, np.uint8)
    for index, group in enumerate(slots):
        col, row = index % 2, index // 2
        tile = _kind_tile(group, _COLORS[index], _KIND[index], cell, palette)
        y0, x0 = row * cell, col * cell
        image[y0:y0 + cell, x0:x0 + cell] = tile
    image[:, cell - 1:cell + 1] = (48, 48, 48)
    image[cell - 1:cell + 1, :] = (48, 48, 48)
    _draw_axes(image)
    return image


def _kind_tile(group, color, label, cell, palette):
    tile = np.full((cell, cell, 3), 28, np.uint8)
    rows = np.asarray(list(group) or np.zeros((0, 7)), np.float64)
    if rows.ndim == 1:
        rows = rows.reshape(0, 7)
    if len(rows):
        flat = rows[:, [0, 2]]
        center = (flat.min(axis=0) + flat.max(axis=0)) / 2
        span = float(max(np.max(flat.max(axis=0) - flat.min(axis=0)), 1e-6))
        scale = (cell * 0.72) / span
        depth = rows[:, 1]
        spread = float(depth.max()) - float(depth.min())
        if spread < 1e-6:
            nearness = np.ones(len(depth))
        else:
            nearness = (depth - float(depth.min())) / spread
        bases = _indexed_colors(rows[:, 3], color, palette)
        for i in np.argsort(nearness):
            shade = 0.22 + 0.78 * float(nearness[i])
            paint = tuple(int(v) for v in np.clip(bases[i] * shade, 0, 255))
            x = int(round((flat[i, 0] - center[0]) * scale + cell / 2))
            y = int(round(cell / 2 - (flat[i, 1] - center[1]) * scale))
            cv2.circle(tile, (x, y), 3, paint, -1, cv2.LINE_AA)
    tone = (200, 200, 200) if len(rows) else (78, 78, 78)
    origin = (14, 32)
    cv2.putText(tile, label, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.7, (16, 16, 16), 3, cv2.LINE_AA)
    cv2.putText(tile, label, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.7, tone, 1, cv2.LINE_AA)
    return tile


def _draw_axes(tile):
    """整张图左下角的世界坐标：X 向右，Z 向上，Y 朝向观察者。"""
    height = tile.shape[0]
    origin = (22, height - 22)
    length = 30
    depth = 16
    axes = (
        ((depth, -depth), (70, 210, 70), 'Y'),
        ((length, 0), (50, 50, 255), 'X'),
        ((0, -length), (255, 90, 50), 'Z'),
    )
    font = cv2.FONT_HERSHEY_SIMPLEX
    for (dx, dy), color, name in axes:
        tip = (origin[0] + dx, origin[1] + dy)
        cv2.arrowedLine(tile, origin, tip, color, 1, cv2.LINE_AA, tipLength=0.28)
        label_at = (tip[0] + (3 if dx >= 0 else -10), tip[1] + (10 if dy >= 0 else -3))
        cv2.putText(tile, name, label_at, font, 0.38, (16, 16, 16), 2, cv2.LINE_AA)
        cv2.putText(tile, name, label_at, font, 0.38, color, 1, cv2.LINE_AA)


def _indexed_colors(indices, fallback, palette):
    bases = np.tile(np.asarray(fallback, np.float64), (len(indices), 1))
    missed = []
    for index, value in enumerate(indices):
        if value < 0:
            continue
        slot = int(round(float(value)))
        if abs(float(value) - slot) > 1e-4 or slot >= len(palette):
            missed.append(slot)
            continue
        bases[index] = palette[slot]
    if missed:
        mineprep.warn(i18n(
            '颜色索引超出范围: {index}',
            'Color index out of range: {index}',
        ).format(index=', '.join(str(item) for item in sorted(set(missed)))))
    return bases


def _preview_texture(picture):
    ok, encoded = cv2.imencode('.png', picture)
    if not ok:
        return None
    tex = unreal.RenderingLibrary.import_buffer_as_texture2d(mineprep.world(), encoded.tobytes())
    if tex is None:
        return None
    tex.set_editor_properties({
        'srgb': True,
        'filter': unreal.TextureFilter.TF_BILINEAR,
    })
    unreal.LandmassBlueprintFunctionLibrary.force_update_texture(tex)
    return tex


def draw(mod, layout):
    FireworkProps.localize(i18n)
    props = FireworkProps()

    split = layout.splitter(ratio=0.62, fill=1, limits=(0.3, 0.85))
    box = split.first.scalebox(fill=1, align=(0, 0))
    box.target.set_editor_property('Stretch', unreal.Stretch.SCALE_TO_FIT)
    box.target.set_editor_property('StretchDirection', unreal.StretchDirection.BOTH)
    image = box.image(align=(2, 1))
    image.hide(True)

    side = split.second.col(fill=1, align=(0, 0), padding=4)

    def show(groups):
        picture = render_preview(groups, props.Colors)
        if picture is None:
            image.hide(True)
            return
        tex = _preview_texture(picture)
        if tex is None:
            image.hide(True)
            return
        image.set_brush_from_texture(tex, False)
        image.set_desired_size_override(unreal.Vector2D(tex.blueprint_get_size_x(), tex.blueprint_get_size_y()))
        image.hide(False)

    def collect():
        groups = []
        for index, name in enumerate(_KIND):
            source = str(getattr(props, name)).strip()
            if not source:
                groups.append([])
                continue
            try:
                groups.append(_rotate_rows(run_script(source), getattr(props, f'Rotation{name}')))
            except Exception as exc:
                mineprep.warn(i18n(
                    '{kind} 执行失败',
                    '{kind} failed',
                ).format(kind=_KIND[index]), exc)
                return None
        return groups

    def preview():
        groups = collect()
        if groups is not None:
            show(groups)

    pending = {'runner': None}

    def cancel_preview():
        runner = pending['runner']
        if runner is not None:
            runner.destroy()
            pending['runner'] = None

    def schedule_preview(name):
        if name == 'AutoUpdate':
            if not props.AutoUpdate:
                cancel_preview()
            return
        if not props.AutoUpdate or name not in _PREVIEW_FIELDS:
            return
        cancel_preview()

        @mineprep.delay(_PREVIEW_DELAY)
        def refresh():
            pending['runner'] = None
            if props.AutoUpdate:
                preview()

        pending['runner'] = refresh()

    def generate():
        groups = collect()
        if groups is None:
            return
        show(groups)
        table = write_table(str(props.Path).strip(), groups)
        if table:
            mineprep.prints(table.get_path_name())

    side.button(i18n('预览图', 'Preview'), on_clicked=preview, padding=3)
    side.button(i18n('生成表格', 'Generate Table'), on_clicked=generate, padding=3)
    side.prop(props, fill=1, align=(0, 0), padding=3,
              on_property_changed=schedule_preview, pass_rootname=True)


def run_script(source):
    """执行一段生成代码。代码需要给 ``points`` 赋值，元素是 xyz。

    可选 ``color`` 作为整组 Type，可选 ``params`` 按点覆盖。没写时 Type 为 (-1, 0, 0, 0)。
    """
    namespace = {'np': np, 'sphere': sphere}
    exec(source, namespace)
    if 'points' not in namespace:
        raise ValueError(str(i18n('代码需要给 points 赋值', 'The script must assign points')))
    return _particle_rows(
        list(namespace['points']),
        namespace.get('color', None),
        namespace.get('params', None),
    )


def sphere(count, radius=1.0, seed=None):
    """用斐波那契格点在球面上均匀取点，返回 ``[(x, y, z), ...]``。极点在 Z 轴，seed 只旋转整组点。"""
    count = int(count)
    if count < 1:
        raise ValueError('点数至少为 1')
    golden = np.pi * (3.0 - np.sqrt(5.0))
    index = np.arange(count, dtype=np.float64)
    z = 1.0 - (2.0 * index + 1.0) / count
    ring = np.sqrt(np.maximum(0.0, 1.0 - z * z))
    theta = golden * index + (0.0 if seed is None else float(seed))
    radius = float(radius)
    points = np.stack((np.cos(theta) * ring, np.sin(theta) * ring, z), axis=1) * radius
    return [(float(x), float(y), float(z)) for x, y, z in points]


def build_rows(groups):
    """把最多四组坐标收成数据表的 JSON 行。空组会被跳过。"""
    points = []
    for group in groups:
        rows = []
        for item in group:
            x, y, z = item[:3]
            kind = tuple(item[3:7]) if len(item) >= 7 else _MISSING
            rows.append((float(x), float(y), float(z), *kind))
        if rows:
            points.append(rows)
    if not points:
        raise ValueError('至少要有一种烟花')
    if len(points) > 4:
        raise ValueError('一个表格最多四种烟花')
    starts = []
    cursor = 1
    for group in points:
        starts.append(cursor)
        cursor += len(group)
    starts.extend([0] * (4 - len(starts)))
    rows = [{
        'Name': META_NAME,
        'Coord': {'X': starts[0], 'Y': starts[1], 'Z': starts[2], 'W': starts[3]},
        'Type': dict(_ZERO),
    }]
    for kind, group in enumerate(points):
        for index, (x, y, z, type_x, type_y, type_z, type_w) in enumerate(group):
            rows.append({
                'Name': f'{_KIND[kind]}{index}',
                'Coord': {'X': x, 'Y': y, 'Z': z, 'W': 0},
                'Type': {'X': type_x, 'Y': type_y, 'Z': type_z, 'W': type_w},
            })
    return rows


def write_table(path, groups, source=SOURCE):
    """把粒子写入数据表。路径已存在就覆盖行，否则从示例表复制行结构。失败时返回 None。"""
    path = (path or '').strip().replace('\\', '/')
    if path.endswith('/'):
        path = path.rstrip('/')
    try:
        rows = build_rows(groups)
    except ValueError as exc:
        mineprep.warn(str(exc))
        return None
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        table = unreal.load_asset(path)
    else:
        table = mineprep.copy(source, path)
    if not isinstance(table, unreal.DataTable):
        mineprep.warn(i18n('无法创建烟花表: {path}', 'Cannot create firework table: {path}').format(path=path))
        return None
    text = json.dumps(rows, ensure_ascii=False)
    if not table.fill_from_json_string(text, table.get_row_struct()):
        mineprep.warn(i18n('无法写入烟花表: {path}', 'Cannot write firework table: {path}').format(path=path))
        return None
    unreal.EditorAssetLibrary.save_loaded_asset(table)
    return table
