"""材质、纹理和渲染目标工具。"""
import os
import struct
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import numpy as np

try:
    import unreal
except ModuleNotFoundError:
    from mineprep.utils import Lazy as unreal
from mineprep.utils import Lazy, world, warn, List, iscollection

CLEAR = unreal.LinearColor(0, 0, 0, 0)
MASK = unreal.LinearColor(1, 1, 1, 1)
OPAQUE = unreal.BlendMode.BLEND_OPAQUE
FORMAT = unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
NEAREST = unreal.TextureFilter.TF_NEAREST
CLAMP = unreal.TextureAddress.TA_CLAMP
BIOME_TEX_COLLECTION = '/Game/Mineprep/材质/Core/生物群系纹理集合'

# format_key -> (ue_enum_attr, numpy_dtype_name, channels, is_u8_bgra, srgb)
_FORMAT_SPECS = {
    'r8':         ('RTF_R8',         'uint8',   1, False, False),
    'rg8':        ('RTF_RG8',        'uint8',   2, False, False),
    'rgba8':      ('RTF_RGBA8',      'uint8',   4, True,  False),
    'rgba8_srgb': ('RTF_RGBA8_SRGB', 'uint8',   4, True,  True),
    'r16f':       ('RTF_R16F',       'float16', 1, False, False),
    'rg16f':      ('RTF_RG16F',      'float16', 2, False, False),
    'rgba16f':    ('RTF_RGBA16F',    'float16', 4, False, False),
    'r32f':       ('RTF_R32F',       'float32', 1, False, False),
    'rg32f':      ('RTF_RG32F',      'float32', 2, False, False),
    'rgba32f':    ('RTF_RGBA32F',    'float32', 4, False, False),
}
_U8_FORMAT_KEYS = frozenset({'r8', 'rg8', 'rgba8', 'rgba8_srgb'})


def to_linear(c):
    if isinstance(c, unreal.LinearColor):
        return c
    if isinstance(c, unreal.Color):
        return unreal.LinearColor(
            c.r / 255.0, c.g / 255.0, c.b / 255.0, c.a / 255.0)
    c = (c, c, c, 1) if isinstance(c, (int, float)) else c
    c = (c[0], c[1], c[2], 1) if len(c) == 3 else c
    return unreal.LinearColor(*c)


def material_parameter_type(material, name):
    """按声明查找参数类型；不存在返回 None，同名多类型要求调用者消除歧义。"""
    library = unreal.MaterialEditingLibrary
    kinds = [kind for kind in ('scalar', 'vector', 'texture')
             if str(name).casefold() in {str(n).casefold() for n in
                 getattr(library, 'get_' + kind + '_parameter_names')(material)}]
    if len(kinds) > 1:
        raise ValueError('材质参数名称对应多个类型: ' + str(name))
    return kinds[0] if kinds else None


def get_material_param(material, name):
    """读取真实类型的材质参数，支持 Material、MIC 和 MID；缺失返回 None。"""
    if not material or not name:
        return None
    kind = material_parameter_type(material, name)
    if kind is None:
        return None
    if isinstance(material, unreal.MaterialInstance):
        return getattr(material, 'get_' + kind + '_parameter_value')(name)
    return getattr(unreal.MaterialEditingLibrary, 'get_material_default_' + kind + '_parameter_value')(material, name)


def set_material_param(material, name, value):
    """设置实例参数，MID 直接调用运行时接口，MIC 使用编辑器接口。"""
    if not isinstance(material, unreal.MaterialInstance):
        raise TypeError('参数写入需要 MaterialInstanceConstant 或 MaterialInstanceDynamic')
    kind = material_parameter_type(material, name)
    if kind is None:
        raise ValueError('材质没有参数: ' + str(name))
    return _set_material_param(material, name, value, kind)


def _set_material_param(material, name, value, kind):
    """写入已解析类型的实例参数，供批量准备复用模板元数据。"""
    if kind == 'scalar':
        value = float(value)
    elif kind == 'vector':
        value = to_linear(value)
    if isinstance(material, unreal.MaterialInstanceDynamic):
        getattr(material, 'set_' + kind + '_parameter_value')(name, value)
    else:
        getattr(unreal.MaterialEditingLibrary, 'set_material_instance_' + kind + '_parameter_value')(material, name, value)
    return material


def _is_color_like(c):
    if isinstance(c, (unreal.LinearColor, unreal.Color, int, float)):
        return True
    if isinstance(c, (list, tuple)) and 3 <= len(c) <= 4:
        return all(isinstance(x, (int, float)) for x in c)
    return False


class ColorList(List):
    """二维 [y][x] 或一维像素列表。赋值为数字或 RGB 元组时存成 LinearColor。
    浮点下标是 UV（0~1），由 List 处理：grid[:0.5, :] 为上半，grid[:, 0.5:] 为右半。"""

    def __init__(self, *args):
        if len(args) == 1:
            arg = args[0]
            items = (arg,) if _is_color_like(arg) or not iscollection(arg) else arg
        else:
            items = args
        super().__init__(self._item(v) for v in items)

    @classmethod
    def from_rows(cls, rows):
        """按行创建二维颜色表，每个元素作为像素转换，保留各行长度。"""
        if not iscollection(rows):
            raise TypeError('rows must be an iterable of pixel rows')
        result = cls()
        for row in rows:
            if not iscollection(row):
                raise TypeError('each row must be an iterable of pixels')
            result.append(cls(to_linear(pixel) for pixel in row))
        return result

    @staticmethod
    def _item(v):
        if isinstance(v, ColorList):
            return v
        if _is_color_like(v):
            return to_linear(v)
        if iscollection(v):
            return ColorList(v)
        return to_linear(v)

    def __setitem__(self, index, value):
        super().__setitem__(index, self._item(value))

    def append(self, value):
        super().append(self._item(value))

    def insert(self, i, value):
        super().insert(i, self._item(value))

    def extend(self, values):
        super().extend(self._item(v) for v in values)


def get_tex_size(tex):
    if isinstance(tex, unreal.TextureRenderTarget2D):
        return max(int(tex.size_x), 1), max(int(tex.size_y), 1)
    return max(int(tex.blueprint_get_size_x()), 1), max(int(tex.blueprint_get_size_y()), 1)


def _force_update(tex):
    unreal.LandmassBlueprintFunctionLibrary.force_update_texture(tex)


def _mp_cpp(fn_name):
    if unreal is Lazy or isinstance(unreal, Lazy):
        return None
    mp = getattr(unreal, 'mineprep', None)
    return getattr(mp, fn_name, None) if mp is not None else None


def _ue_rt_format(format_key: str):
    return getattr(unreal.TextureRenderTargetFormat, _FORMAT_SPECS[format_key][0])


def _normalize_format_key(fmt) -> str:
    if isinstance(fmt, str):
        key = fmt.strip().lower()
        if key.startswith('rtf_'):
            key = key[4:]
        if key in _FORMAT_SPECS:
            return key
        raise ValueError(f'不支持的纹理格式: {fmt!r}')
    for key, (enum_attr, *_rest) in _FORMAT_SPECS.items():
        if fmt == getattr(unreal.TextureRenderTargetFormat, enum_attr):
            return key
    name = getattr(fmt, 'name', None)
    if isinstance(name, str):
        return _normalize_format_key(name)
    raise ValueError(f'不支持的纹理格式: {fmt!r}')


def _infer_format_key(arr: np.ndarray, *, srgb: bool | None = None) -> str:
    channels = 1 if arr.ndim == 2 else int(arr.shape[2])
    dt = np.dtype(arr.dtype)
    if dt == np.uint8:
        if channels == 1:
            return 'r8'
        if channels == 2:
            return 'rg8'
        return 'rgba8_srgb' if srgb is not False else 'rgba8'
    if dt == np.float16:
        if channels == 1:
            return 'r16f'
        if channels == 2:
            return 'rg16f'
        return 'rgba16f'
    if dt == np.float32:
        if channels == 1:
            return 'r32f'
        if channels == 2:
            return 'rg32f'
        return 'rgba32f'
    raise TypeError(f'不支持的数组数据类型: {arr.dtype}')


def _is_color(c):
    return isinstance(c, (unreal.LinearColor, unreal.Color))


def _to_u8(value):
    return max(0, min(255, int(round(float(value) * 255.0))))


def _rgba_u8(c):
    if isinstance(c, unreal.Color):
        return int(c.r), int(c.g), int(c.b), int(c.a)
    r, g, b, a = float(c.r), float(c.g), float(c.b), float(c.a)
    if max(r, g, b, a) > 1.0:
        return (
            max(0, min(255, int(round(r)))),
            max(0, min(255, int(round(g)))),
            max(0, min(255, int(round(b)))),
            max(0, min(255, int(round(a)))),
        )
    return _to_u8(r), _to_u8(g), _to_u8(b), _to_u8(a)


def _flatten_colors(colors, width=0):
    if not colors:
        return None, 0, 0
    first = colors[0]
    if _is_color(first):
        flat = list(colors)
        n = len(flat)
        if width > 0:
            if n % width:
                warn(f'color_to_tex 长度 {n} 不是宽度 {width} 的整数倍')
                return None, 0, 0
            return flat, width, n // width
        side = int(n ** 0.5)
        if side * side == n:
            return flat, side, side
        return flat, n, 1
    h = len(colors)
    w = len(first)
    flat = []
    for row in colors:
        if len(row) != w:
            warn('color_to_tex 每一行长度必须相同')
            return None, 0, 0
        flat.extend(row)
    return flat, w, h


def _colors_to_rgba_array(colors, width=0) -> np.ndarray | None:
    colors = colors if isinstance(colors, ColorList) else ColorList(colors)
    flat, w, h = _flatten_colors(colors, width)
    if not flat or w <= 0 or h <= 0:
        return None
    buf = bytearray(w * h * 4)
    for idx, c in enumerate(flat):
        r, g, b, a = _rgba_u8(c)
        off = idx * 4
        buf[off] = r
        buf[off + 1] = g
        buf[off + 2] = b
        buf[off + 3] = a
    return np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4)).copy()


def _image_to_array(image, *, bgr: bool = False) -> tuple[np.ndarray, bool]:
    """将 NumPy / OpenCV / Pillow / ColorList 统一为 2D 或 3D ndarray，并返回是否为 BGR(A) 顺序。"""
    if isinstance(image, ColorList):
        arr = _colors_to_rgba_array(image)
        if arr is None:
            raise ValueError('空的 ColorList 无法转换为像素数组')
        return arr, False

    if hasattr(image, 'mode') and hasattr(image, 'size') and hasattr(image, 'tobytes'):
        mode = image.mode
        if mode == 'L':
            arr = np.asarray(image, dtype=np.uint8)
        elif mode == 'F':
            arr = np.asarray(image, dtype=np.float32)
        elif mode in ('RGB', 'RGBA'):
            arr = np.asarray(image, dtype=np.uint8)
        else:
            arr = np.asarray(image.convert('RGBA'), dtype=np.uint8)
        return arr, False

    if isinstance(image, np.ndarray):
        arr = image
    else:
        raise TypeError(f'期望 numpy.ndarray、PIL.Image 或 ColorList，实际是 {type(image)!r}')

    if arr.ndim not in (2, 3):
        raise ValueError(f'像素数组必须是二维 (H, W) 或三维 (H, W, C)，实际形状为 {arr.shape}')
    if arr.shape[0] <= 0 or arr.shape[1] <= 0:
        raise ValueError(f'像素数组尺寸必须大于 0，实际形状为 {arr.shape}')
    if arr.ndim == 3:
        channels = int(arr.shape[2])
        if channels not in (1, 2, 3, 4):
            raise ValueError(f'像素数组通道数仅支持 1/2/3/4，实际为 {channels}')
        if channels == 1:
            arr = arr[:, :, 0]

    dt = np.dtype(arr.dtype)
    if dt == np.float64:
        arr = arr.astype(np.float32)
    elif dt not in (np.uint8, np.float16, np.float32):
        raise TypeError(f'像素数组仅支持 uint8 / float16 / float32 / float64，实际为 {arr.dtype}')
    return arr, bool(bgr)


def _uv_to_rect(tex_w: int, tex_h: int, uv) -> tuple[int, int, int, int]:
    if not isinstance(uv, (tuple, list)) or len(uv) != 4:
        raise ValueError('uv 需要四元组 (u0, v0, u1, v1)')
    u0, v0, u1, v1 = (float(v) for v in uv)
    if not (0.0 <= u0 < u1 <= 1.0 and 0.0 <= v0 < v1 <= 1.0):
        raise ValueError(f'uv 范围必须满足 0 <= u0 < u1 <= 1 且 0 <= v0 < v1 <= 1，实际为 {uv!r}')
    x0 = min(max(int(round(u0 * tex_w)), 0), tex_w - 1)
    y0 = min(max(int(round(v0 * tex_h)), 0), tex_h - 1)
    x1 = min(max(int(round(u1 * tex_w)), x0 + 1), tex_w)
    y1 = min(max(int(round(v1 * tex_h)), y0 + 1), tex_h)
    return x0, y0, x1 - x0, y1 - y0


def _resolve_write_region(
    tex_w: int,
    tex_h: int,
    src_w: int,
    src_h: int,
    *,
    rect=None,
    uv=None,
) -> tuple[int, int, int, int]:
    if rect is not None and uv is not None:
        raise ValueError('rect 与 uv 不能同时指定')
    if rect is None and uv is None:
        return 0, 0, tex_w, tex_h
    if rect is not None:
        if not isinstance(rect, (tuple, list)) or len(rect) not in (2, 4):
            raise ValueError('rect 需要二元组 (x, y) 或四元组 (x, y, w, h)')
        if len(rect) == 2:
            x, y = int(rect[0]), int(rect[1])
            w, h = src_w, src_h
        else:
            x, y, w, h = (int(v) for v in rect)
    else:
        if not isinstance(uv, (tuple, list)) or len(uv) not in (2, 4):
            raise ValueError('uv 需要二元组 (u, v) 或四元组 (u0, v0, u1, v1)')
        if len(uv) == 2:
            u, v = float(uv[0]), float(uv[1])
            if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
                raise ValueError(f'uv 偏移必须在 [0, 1] 范围内，实际为 {uv!r}')
            x, y = int(round(u * tex_w)), int(round(v * tex_h))
            w, h = src_w, src_h
        else:
            x, y, w, h = _uv_to_rect(tex_w, tex_h, uv)

    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > tex_w or y + h > tex_h:
        raise ValueError(
            f'目标区域 ({x}, {y}, {w}, {h}) 超出纹理尺寸 ({tex_w}, {tex_h})'
        )
    return x, y, w, h


def _resolve_read_region(
    tex_w: int,
    tex_h: int,
    *,
    rect=None,
    uv=None,
) -> tuple[int, int, int, int]:
    if rect is not None and uv is not None:
        raise ValueError('rect 与 uv 不能同时指定')
    if rect is None and uv is None:
        return 0, 0, tex_w, tex_h
    if rect is not None:
        if not isinstance(rect, (tuple, list)) or len(rect) != 4:
            raise ValueError('读取 rect 需要四元组 (x, y, w, h)')
        x, y, w, h = (int(v) for v in rect)
    else:
        x, y, w, h = _uv_to_rect(tex_w, tex_h, uv)
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > tex_w or y + h > tex_h:
        raise ValueError(
            f'读取区域 ({x}, {y}, {w}, {h}) 超出纹理尺寸 ({tex_w}, {tex_h})'
        )
    return x, y, w, h


def _resize_array(arr: np.ndarray, dst_w: int, dst_h: int, *, nearest: bool = True) -> np.ndarray:
    src_h, src_w = int(arr.shape[0]), int(arr.shape[1])
    if src_w == dst_w and src_h == dst_h:
        return arr
    try:
        import cv2
    except ImportError:
        cv2 = None
    if cv2 is not None:
        interp = cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR
        if arr.dtype == np.float16:
            resized = cv2.resize(arr.astype(np.float32), (dst_w, dst_h), interpolation=interp)
            return resized.astype(np.float16)
        return cv2.resize(arr, (dst_w, dst_h), interpolation=interp)

    ys = np.minimum((np.arange(dst_h, dtype=np.int64) * src_h) // dst_h, src_h - 1)
    xs = np.minimum((np.arange(dst_w, dtype=np.int64) * src_w) // dst_w, src_w - 1)
    return np.ascontiguousarray(arr[np.ix_(ys, xs)])


def _is_row_contiguous(arr: np.ndarray) -> bool:
    item = arr.itemsize
    if arr.ndim == 2:
        return arr.strides[1] == item and arr.strides[0] >= arr.shape[1] * item
    c = arr.shape[2]
    return (
        arr.strides[2] == item
        and arr.strides[1] == c * item
        and arr.strides[0] >= arr.shape[1] * c * item
    )


def _prepare_upload_array(
    arr: np.ndarray,
    *,
    is_bgr: bool,
    format_key: str,
) -> tuple[np.ndarray, bool, int, int]:
    """将数组适配到目标像素格式，返回 (upload_arr, swap_rb, src_pitch, byte_size)。"""
    _, dtype_name, target_ch, is_u8_bgra, _ = _FORMAT_SPECS[format_key]
    target_dtype = np.dtype(dtype_name)
    h, w = int(arr.shape[0]), int(arr.shape[1])
    src_ch = 1 if arr.ndim == 2 else int(arr.shape[2])

    # 1. 类型转换
    work = arr
    if work.dtype != target_dtype:
        if target_dtype == np.uint8:
            work = np.clip(np.rint(work.astype(np.float32) * 255.0), 0.0, 255.0).astype(np.uint8)
        elif work.dtype == np.uint8:
            work = (work.astype(np.float32) * (1.0 / 255.0)).astype(target_dtype)
        else:
            work = work.astype(target_dtype)

    # 2. 通道适配
    swap_rb = False
    if target_ch == 1:
        if src_ch != 1:
            raise ValueError(f'目标格式 {format_key} 需要单通道数组，实际通道数为 {src_ch}')
        if work.ndim == 3:
            work = work[:, :, 0]
    elif target_ch == 2:
        if src_ch != 2:
            raise ValueError(f'目标格式 {format_key} 需要双通道数组，实际通道数为 {src_ch}')
    elif target_ch == 4:
        alpha_val = 255 if target_dtype == np.uint8 else 1.0
        if src_ch == 1:
            gray = work if work.ndim == 2 else work[:, :, 0]
            out = np.empty((h, w, 4), dtype=target_dtype)
            out[:, :, 0] = gray
            out[:, :, 1] = gray
            out[:, :, 2] = gray
            out[:, :, 3] = alpha_val
            work = out
            swap_rb = False
        elif src_ch == 3:
            out = np.empty((h, w, 4), dtype=target_dtype)
            out[:, :, :3] = work
            out[:, :, 3] = alpha_val
            work = out
            swap_rb = (not is_bgr) if is_u8_bgra else bool(is_bgr)
        elif src_ch == 4:
            swap_rb = (not is_bgr) if is_u8_bgra else bool(is_bgr)
        else:
            raise ValueError(f'无法将 {src_ch} 通道数组转换为四通道格式 {format_key}')

    # 3. 保持行连续：支持零拷贝二维切片，否则转为 C 连续
    if not _is_row_contiguous(work):
        work = np.ascontiguousarray(work)
    row_bytes = w * target_ch * work.itemsize
    src_pitch = int(work.strides[0])
    byte_size = (h - 1) * src_pitch + row_bytes
    return work, swap_rb, src_pitch, byte_size


def _encode_bmp32_from_bgra(bgra: np.ndarray) -> bytes:
    h, w = int(bgra.shape[0]), int(bgra.shape[1])
    flipped = np.ascontiguousarray(bgra[::-1, :, :])
    raw = flipped.tobytes()
    pixel_off = 54
    header = b'BM' + struct.pack('<IHHI', pixel_off + len(raw), 0, 0, pixel_off)
    header += struct.pack(
        '<IiiHHIIiiII', 40, w, h, 1, 32, 0, len(raw), 0, 0, 0, 0)
    return header + raw


def _encode_fallback_buffer(upload_arr: np.ndarray, *, swap_rb: bool, format_key: str) -> bytes:
    """无可选 C++ 时的回退编码：U8 优先 PNG（减少 Python 逐字节封送体积），浮点走 EXR。"""
    _, dtype_name, target_ch, is_u8_bgra, _ = _FORMAT_SPECS[format_key]
    if dtype_name != 'uint8':
        os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
        import cv2
        f32 = upload_arr.astype(np.float32, copy=False)
        if target_ch == 1:
            exr_src = f32
        elif target_ch == 2:
            exr_src = np.zeros((f32.shape[0], f32.shape[1], 3), dtype=np.float32)
            # OpenCV EXR 三通道为 BGR；写入 R=ch0, G=ch1
            exr_src[:, :, 2] = f32[:, :, 0]
            exr_src[:, :, 1] = f32[:, :, 1]
        else:
            # 此时若 swap_rb=True，upload_arr 为 BGRA；否则为 RGBA，转为 OpenCV BGRA
            exr_src = f32 if swap_rb else f32[:, :, [2, 1, 0, 3]]
        ok, encoded = cv2.imencode('.exr', exr_src)
        if not ok:
            raise RuntimeError(f'浮点回退 EXR 编码失败 ({format_key})')
        return encoded.tobytes()

    # U8 格式转为 BGRA8 用于 PNG/BMP 编码
    h, w = int(upload_arr.shape[0]), int(upload_arr.shape[1])
    if target_ch == 1:
        bgra = np.empty((h, w, 4), dtype=np.uint8)
        bgra[:, :, 0] = upload_arr
        bgra[:, :, 1] = upload_arr
        bgra[:, :, 2] = upload_arr
        bgra[:, :, 3] = 255
    elif target_ch == 2:
        bgra = np.zeros((h, w, 4), dtype=np.uint8)
        bgra[:, :, 2] = upload_arr[:, :, 0]
        bgra[:, :, 1] = upload_arr[:, :, 1]
        bgra[:, :, 3] = 255
    else:
        bgra = upload_arr[:, :, [2, 1, 0, 3]] if (is_u8_bgra and swap_rb) else upload_arr

    try:
        import cv2
        ok, encoded = cv2.imencode('.png', bgra)
        if ok:
            return encoded.tobytes()
    except ImportError:
        pass
    try:
        from io import BytesIO
        from PIL import Image
        rgba = bgra[:, :, [2, 1, 0, 3]]
        bio = BytesIO()
        Image.fromarray(rgba, mode='RGBA').save(bio, format='PNG')
        return bio.getvalue()
    except ImportError:
        pass
    return _encode_bmp32_from_bgra(bgra)


def _query_texture_format_key(tex) -> str | None:
    if isinstance(tex, unreal.TextureRenderTarget2D):
        return _normalize_format_key(tex.get_editor_property('render_target_format'))
    query_fn = _mp_cpp('get_texture_pixel_format')
    if query_fn is None:
        return None
    ue_fmt = query_fn(tex)
    if ue_fmt is None:
        return None
    try:
        return _normalize_format_key(ue_fmt)
    except ValueError:
        return None


def _is_transient_texture(tex) -> bool:
    try:
        return str(tex.get_path_name()).startswith('/Engine/Transient')
    except Exception:
        return False


def _texture_uses_nearest(tex) -> bool:
    try:
        return tex.get_editor_property('filter') == NEAREST
    except Exception:
        return True


def _create_transient_texture(
    upload_arr: np.ndarray,
    *,
    swap_rb: bool,
    src_pitch: int,
    byte_size: int,
    format_key: str,
    filter=NEAREST,
    address=CLAMP,
) -> unreal.Texture2D:
    h, w = int(upload_arr.shape[0]), int(upload_arr.shape[1])
    create_fn = _mp_cpp('create_transient_texture2d')
    if create_fn is not None:
        tex = create_fn(
            w,
            h,
            _ue_rt_format(format_key),
            filter,
            address,
            int(upload_arr.ctypes.data),
            int(byte_size),
            int(src_pitch),
            bool(swap_rb),
        )
        if tex is None:
            raise RuntimeError(f'CreateTransientTexture2D 失败 ({w}x{h}, {format_key})')
        return tex

    buf = _encode_fallback_buffer(upload_arr, swap_rb=swap_rb, format_key=format_key)
    tex = unreal.RenderingLibrary.import_buffer_as_texture2d(world(), buf)
    if tex is None:
        raise RuntimeError(f'import_buffer_as_texture2d 失败 ({w}x{h}, {format_key})')
    srgb_flag = _FORMAT_SPECS[format_key][4]
    tex.set_editor_properties(dict(
        srgb=srgb_flag,
        filter=filter,
        address_x=address,
        address_y=address,
    ))
    _force_update(tex)
    return tex


def update_texture(
    target: unreal.Texture2D | unreal.TextureRenderTarget2D | None,
    image,
    *,
    rect: tuple[int, ...] | None = None,
    uv: tuple[float, ...] | None = None,
    bgr: bool = False,
    format=None,
    srgb: bool | None = None,
    filter=NEAREST,
    address=CLAMP,
    resize: bool = True,
    flush: bool = False,
):
    """用 NumPy / OpenCV / Pillow 图像或 ColorList 创建或原地更新 Texture2D / TextureRenderTarget2D。

    - target 为 None 时创建并返回新的瞬态 Texture2D。
    - target 为 TextureRenderTarget2D 或 Texture2D 时，优先走可选 C++ (unreal.mineprep.update_texture_pixels)
      直接原地写入 GPU RHI Mip 0（开启 bAutoGenerateMips 的多级 Mip RT 会自动重算 Mip 链；
      对带 TextureSource 的持久资产仅作临时 GPU 预览更新，不改写 TextureSource），未安装 C++ 时自动回退到引擎原生路径。
    - rect=(x, y) / (x, y, w, h) 或 uv=(u, v) / (u0, v0, u1, v1) 支持局部区域更新；
      图像尺寸与目标区域不一致时自动缩放（全图更新且 resize=True 时原地 resize RT 或重建瞬态 Texture2D）。
    - OpenCV BGR/BGRA 数组传 bgr=True 可零重排直传 BGRA8；始终返回最终可用的纹理对象。
    """
    arr, is_bgr = _image_to_array(image, bgr=bgr)
    src_h, src_w = int(arr.shape[0]), int(arr.shape[1])
    is_partial = (rect is not None) or (uv is not None)

    if target is None:
        if is_partial:
            raise ValueError('target 为 None 时不能指定局部区域 rect 或 uv')
        fmt_key = _normalize_format_key(format) if format is not None else _infer_format_key(arr, srgb=srgb)
        upload_arr, swap_rb, src_pitch, byte_size = _prepare_upload_array(
            arr, is_bgr=is_bgr, format_key=fmt_key
        )
        return _create_transient_texture(
            upload_arr,
            swap_rb=swap_rb,
            src_pitch=src_pitch,
            byte_size=byte_size,
            format_key=fmt_key,
            filter=filter,
            address=address,
        )

    is_rt = isinstance(target, unreal.TextureRenderTarget2D)
    is_tex2d = isinstance(target, (unreal.Texture2D, unreal.Texture2DDynamic))
    if not (is_rt or is_tex2d):
        raise TypeError(
            f'target 需要 Texture2D、TextureRenderTarget2D 或 None，实际是 {type(target)!r}'
        )

    tex_w, tex_h = get_tex_size(target)
    actual_fmt = _query_texture_format_key(target)
    if is_rt:
        fmt_key = actual_fmt
    elif format is not None:
        fmt_key = _normalize_format_key(format)
    elif actual_fmt is not None:
        fmt_key = actual_fmt
    else:
        tex_srgb = bool(target.get_editor_property('srgb')) if srgb is None else bool(srgb)
        fmt_key = _infer_format_key(arr, srgb=tex_srgb)

    # 全图更新时的尺寸或格式变化处理
    fmt_changed = is_tex2d and (actual_fmt is not None) and (actual_fmt != fmt_key)
    if not is_partial and (src_w != tex_w or src_h != tex_h or fmt_changed):
        if not resize:
            if fmt_changed:
                raise ValueError(
                    f'输入格式 {fmt_key} 与目标纹理格式 {actual_fmt} 不一致（设置 resize=True 可自动重建）'
                )
            raise ValueError(
                f'输入尺寸 ({src_w}, {src_h}) 与目标纹理尺寸 ({tex_w}, {tex_h}) 不一致（设置 resize=True 可自动调整）'
            )
        if is_rt:
            unreal.RenderingLibrary.resize_render_target2d(target, src_w, src_h)
            tex_w, tex_h = src_w, src_h
        elif _is_transient_texture(target):
            new_fmt_key = _normalize_format_key(format) if format is not None else _infer_format_key(arr, srgb=srgb)
            upload_arr, swap_rb, src_pitch, byte_size = _prepare_upload_array(
                arr, is_bgr=is_bgr, format_key=new_fmt_key
            )
            return _create_transient_texture(
                upload_arr,
                swap_rb=swap_rb,
                src_pitch=src_pitch,
                byte_size=byte_size,
                format_key=new_fmt_key,
                filter=target.get_editor_property('filter'),
                address=target.get_editor_property('address_x') if isinstance(target, unreal.Texture2D) else address,
            )
        else:
            raise ValueError(
                f'持久资产纹理不能自动改变尺寸：输入 ({src_w}, {src_h}) != 目标 ({tex_w}, {tex_h})'
            )

    dest_x, dest_y, dst_w, dst_h = _resolve_write_region(
        tex_w, tex_h, src_w, src_h, rect=rect, uv=uv
    )
    work = _resize_array(arr, dst_w, dst_h, nearest=_texture_uses_nearest(target))
    upload_arr, swap_rb, src_pitch, byte_size = _prepare_upload_array(
        work, is_bgr=is_bgr, format_key=fmt_key
    )

    update_fn = _mp_cpp('update_texture_pixels')
    if update_fn is not None:
        ok = update_fn(
            target,
            int(upload_arr.ctypes.data),
            int(byte_size),
            _ue_rt_format(fmt_key),
            int(src_pitch),
            int(dest_x),
            int(dest_y),
            int(dst_w),
            int(dst_h),
            bool(swap_rb),
            bool(flush),
        )
        if ok:
            return target
        # 全图更新瞬态 Texture2D 时若因格式不匹配失败，允许按新格式重建
        if is_tex2d and not is_partial and resize and _is_transient_texture(target):
            new_fmt_key = _normalize_format_key(format) if format is not None else _infer_format_key(work, srgb=srgb)
            upload_arr, swap_rb, src_pitch, byte_size = _prepare_upload_array(
                work, is_bgr=is_bgr, format_key=new_fmt_key
            )
            return _create_transient_texture(
                upload_arr,
                swap_rb=swap_rb,
                src_pitch=src_pitch,
                byte_size=byte_size,
                format_key=new_fmt_key,
                filter=target.get_editor_property('filter'),
                address=target.get_editor_property('address_x') if isinstance(target, unreal.Texture2D) else address,
            )
        raise RuntimeError(
            f'原地更新纹理失败：{target.get_name()}（请确认目标为未压缩单块格式、非虚拟纹理且非 MSAA 渲染目标）'
        )

    # 无可选 C++ 时的纯 Python 回退
    if is_rt:
        ctx_world = world()
        buf = _encode_fallback_buffer(upload_arr, swap_rb=swap_rb, format_key=fmt_key)
        staging = unreal.RenderingLibrary.import_buffer_as_texture2d(ctx_world, buf)
        if staging is None:
            raise RuntimeError('回退路径 import_buffer_as_texture2d 失败')
        staging.set_editor_properties(dict(
            srgb=_FORMAT_SPECS[fmt_key][4],
            filter=NEAREST,
            address_x=CLAMP,
            address_y=CLAMP,
        ))
        _force_update(staging)
        canvas, _, ctx = unreal.RenderingLibrary.begin_draw_canvas_to_render_target(ctx_world, target)
        try:
            canvas.draw_texture(
                staging,
                unreal.Vector2D(float(dest_x), float(dest_y)),
                unreal.Vector2D(float(dst_w), float(dst_h)),
                unreal.Vector2D(0.0, 0.0),
                unreal.Vector2D(1.0, 1.0),
                MASK,
                OPAQUE,
            )
        finally:
            unreal.RenderingLibrary.end_draw_canvas_to_render_target(ctx_world, ctx)
        return target

    if is_partial:
        raise RuntimeError('未安装 Mineprep 可选 C++ 插件，无法对 Texture2D 执行局部更新（请改用 TextureRenderTarget2D）')
    if not _is_transient_texture(target):
        raise RuntimeError('未安装 Mineprep 可选 C++ 插件，无法原地更新持久资产 Texture2D')
    return _create_transient_texture(
        upload_arr,
        swap_rb=swap_rb,
        src_pitch=src_pitch,
        byte_size=byte_size,
        format_key=fmt_key,
        filter=target.get_editor_property('filter'),
        address=target.get_editor_property('address_x') if isinstance(target, unreal.Texture2D) else address,
    )


def _select_read_format_key(tex, *, dtype=None, format=None) -> str:
    if format is not None:
        return _normalize_format_key(format)

    native_key = _query_texture_format_key(tex)
    if native_key is None:
        native_key = 'rgba8_srgb' if bool(tex.get_editor_property('srgb')) else 'rgba8'

    if dtype is None:
        return native_key

    req_dt = np.dtype(dtype)
    _, _, native_ch, _, native_srgb = _FORMAT_SPECS[native_key]
    if req_dt == np.uint8:
        if native_ch == 1:
            return 'r8'
        if native_ch == 2:
            return 'rg8'
        return 'rgba8_srgb' if native_srgb else 'rgba8'
    if req_dt == np.float16:
        if native_ch == 1:
            return 'r16f'
        if native_ch == 2:
            return 'rg16f'
        return 'rgba16f'
    if req_dt == np.float32:
        if native_ch == 1:
            return 'r32f'
        if native_ch == 2:
            return 'rg32f'
        return 'rgba32f'
    raise TypeError(f'tex_to_array 仅支持 uint8 / float16 / float32，实际为 {dtype!r}')


def _rt_fallback_read_array(rt, format_key: str, rect: tuple[int, int, int, int], *, bgr: bool) -> np.ndarray:
    w, h = get_tex_size(rt)
    src_x, src_y, read_w, read_h = rect
    _, dtype_name, ch, is_u8_bgra, _ = _FORMAT_SPECS[format_key]
    target_dtype = np.dtype(dtype_name)
    rt_key = _normalize_format_key(rt.get_editor_property('render_target_format'))
    is_rt_u8 = rt_key in _U8_FORMAT_KEYS

    if target_dtype == np.uint8 and is_rt_u8:
        raw = unreal.RenderingLibrary.read_render_target(world(), rt, normalize=False)
        if not raw or len(raw) != w * h:
            raise RuntimeError('read_render_target 失败')
        full = np.empty((h, w, 4), dtype=np.uint8)
        flat = full.reshape(-1, 4)
        for i, c in enumerate(raw):
            flat[i] = (c.r, c.g, c.b, c.a)
        sub = full[src_y:src_y + read_h, src_x:src_x + read_w]
    else:
        raw = unreal.RenderingLibrary.read_render_target_raw(world(), rt, normalize=False)
        if not raw or len(raw) != w * h:
            raise RuntimeError('read_render_target_raw 失败')
        full = np.empty((h, w, 4), dtype=np.float32)
        flat = full.reshape(-1, 4)
        scale = (1.0 / 255.0) if is_rt_u8 else 1.0
        for i, c in enumerate(raw):
            flat[i] = (c.r * scale, c.g * scale, c.b * scale, c.a * scale)
        sub = full[src_y:src_y + read_h, src_x:src_x + read_w]
        if target_dtype == np.uint8:
            sub = np.clip(np.rint(sub * 255.0), 0.0, 255.0).astype(np.uint8)
        elif target_dtype != np.float32:
            sub = sub.astype(target_dtype)

    if ch == 1:
        return np.ascontiguousarray(sub[:, :, 0])
    if ch == 2:
        return np.ascontiguousarray(sub[:, :, :2])
    if bgr:
        return np.ascontiguousarray(sub[:, :, [2, 1, 0, 3]])
    return np.ascontiguousarray(sub)


def tex_to_array(
    tex: unreal.Texture2D | unreal.TextureRenderTarget2D,
    *,
    rect: tuple[int, ...] | None = None,
    uv: tuple[float, ...] | None = None,
    bgr: bool = False,
    dtype=None,
    format=None,
) -> np.ndarray:
    """将 Texture2D 或 TextureRenderTarget2D 读取为 NumPy 数组（支持局部 rect / uv）。

    有可选 C++ (unreal.mineprep.read_texture_pixels) 时直接内存读回：
    带 TextureSource 的持久资产贴图直读 CPU TextureSource（支持压缩贴图且无临时 RT，不反映临时 RHI 覆写）；
    RT 与无 TextureSource 的瞬态纹理走 RHI 读回。未安装 C++ 时自动回退到 RenderingLibrary 路径。
    默认输出 RGB(A) 顺序；传入 bgr=True 直接返回 OpenCV BGR(A) 顺序。
    """
    if not isinstance(tex, (unreal.Texture2D, unreal.TextureRenderTarget2D, unreal.Texture2DDynamic)):
        raise TypeError(
            f'tex_to_array 需要 Texture2D 或 TextureRenderTarget2D，实际是 {type(tex)!r}'
        )
    tex_w, tex_h = get_tex_size(tex)
    src_x, src_y, read_w, read_h = _resolve_read_region(tex_w, tex_h, rect=rect, uv=uv)
    fmt_key = _select_read_format_key(tex, dtype=dtype, format=format)
    _, dtype_name, ch, is_u8_bgra, _ = _FORMAT_SPECS[fmt_key]
    np_dtype = np.dtype(dtype_name)

    read_fn = _mp_cpp('read_texture_pixels')
    if read_fn is not None:
        shape = (read_h, read_w) if ch == 1 else (read_h, read_w, ch)
        out = np.empty(shape, dtype=np_dtype)
        if ch == 4:
            swap_rb = (not bgr) if is_u8_bgra else bool(bgr)
        else:
            swap_rb = False
        ok = read_fn(
            tex,
            int(out.ctypes.data),
            int(out.nbytes),
            _ue_rt_format(fmt_key),
            int(src_x),
            int(src_y),
            int(read_w),
            int(read_h),
            bool(swap_rb),
        )
        if not ok:
            raise RuntimeError(f'ReadTexturePixels 失败：{tex.get_name()} ({fmt_key})')
        return out

    # 无可选 C++ 回退
    if isinstance(tex, unreal.TextureRenderTarget2D):
        return _rt_fallback_read_array(tex, fmt_key, (src_x, src_y, read_w, read_h), bgr=bgr)
    rt = _blit_texture(tex, tex_w, tex_h)
    try:
        return _rt_fallback_read_array(rt, fmt_key, (src_x, src_y, read_w, read_h), bgr=bgr)
    finally:
        unreal.RenderingLibrary.release_render_target2d(rt)


def _blit_texture(tex, w, h):
    ctx_world = world()
    rt = unreal.RenderingLibrary.create_render_target2d(
        ctx_world, w, h, FORMAT, CLEAR)
    rt.set_editor_properties(dict(
        clear_color=CLEAR,
        filter=NEAREST,
        address_x=CLAMP,
        address_y=CLAMP,
        render_target_format=FORMAT,
        srgb=True,
    ))
    _force_update(rt)
    _force_update(tex)
    canvas, size, ctx = unreal.RenderingLibrary.begin_draw_canvas_to_render_target(
        ctx_world, rt)
    if size.x < 1 or size.y < 1:
        size = unreal.Vector2D(w, h)
    canvas.draw_texture(
        tex, unreal.Vector2D(0, 0), size,
        unreal.Vector2D(0, 0), unreal.Vector2D(1, 1), MASK, OPAQUE)
    unreal.RenderingLibrary.end_draw_canvas_to_render_target(ctx_world, ctx)
    return rt


def tex_to_color(tex: unreal.Texture2D | unreal.TextureRenderTarget2D) -> ColorList:
    """将 Texture2D 或 TextureRenderTarget2D 读取为二维 [y][x] 的 LinearColor (0~1) 颜色表。"""
    if not isinstance(tex, (unreal.Texture2D, unreal.TextureRenderTarget2D)):
        warn(f'tex_to_color 需要 Texture2D 或 TextureRenderTarget2D，实际是 {type(tex)!r}')
        return ColorList()
    try:
        if isinstance(tex, unreal.TextureRenderTarget2D):
            rt_key = _normalize_format_key(tex.get_editor_property('render_target_format'))
            if rt_key in _U8_FORMAT_KEYS:
                arr = tex_to_array(tex, format='rgba8_srgb' if rt_key == 'rgba8_srgb' else 'rgba8')
                rows = (arr.astype(np.float32) * (1.0 / 255.0)).tolist()
            else:
                arr = tex_to_array(tex, format='rgba32f')
                rows = arr.tolist()
        else:
            fmt_key = 'rgba8_srgb' if bool(tex.get_editor_property('srgb')) else 'rgba8'
            arr = tex_to_array(tex, format=fmt_key)
            rows = (arr.astype(np.float32) * (1.0 / 255.0)).tolist()
    except Exception as exc:
        warn('tex_to_color 失败', exc)
        return ColorList()
    return ColorList(
        ColorList(unreal.LinearColor(*px) for px in row)
        for row in rows
    )


###########################################################################


def color_to_tex(colors, width: int = 0, target=None) -> unreal.Texture2D | unreal.TextureRenderTarget2D | None:
    """用一维或二维 LinearColor/Color 数组生成临时 Texture2D（传入 target 时可原地更新）。"""
    arr = _colors_to_rgba_array(colors, width)
    if arr is None:
        if not colors:
            warn('color_to_tex 需要非空的颜色数组')
        return None
    try:
        return update_texture(target, arr, format='rgba8_srgb', filter=NEAREST)
    except Exception as exc:
        warn('color_to_tex 失败', exc)
        return None


def _same_biome_tex(slot, source) -> bool:
    if not slot or not source:
        return False
    return slot == source or slot.get_path_name() == source.get_path_name()


def _biome_collection(action):
    collection = unreal.load_asset(BIOME_TEX_COLLECTION)
    if not isinstance(collection, unreal.TextureCollection):
        warn(f'{action}找不到纹理集合: {BIOME_TEX_COLLECTION}')
        return None
    return collection


def _store_biome_slots(collection, slots, action):
    collection.set_editor_property('textures', slots)
    if not unreal.EditorAssetLibrary.save_loaded_asset(collection):
        warn(f'{action}保存失败: {BIOME_TEX_COLLECTION}')


def _biome_slot_keys(slots):
    return tuple(tex.get_path_name() if tex else None for tex in slots)


def register_biome_tex(source: unreal.Texture=None) -> int:
    """返回 source 在生物群系纹理集合中的索引；没有则优先写入空槽，否则追加到末尾。失败返回 -1。"""
    if not isinstance(source, unreal.Texture):
        return -1
    collection = _biome_collection('register_biome_tex ')
    if collection is None:
        return -1
    slots = list(collection.get_editor_property('textures') or [])
    for index, tex in enumerate(slots):
        if _same_biome_tex(tex, source):
            return index
    for index, tex in enumerate(slots):
        if not tex:
            slots[index] = source
            _store_biome_slots(collection, slots, 'register_biome_tex ')
            return index
    slots.append(source)
    _store_biome_slots(collection, slots, 'register_biome_tex ')
    return len(slots) - 1


def clear_biome_tex(target=None) -> bool:
    """整理生物群系纹理集合。默认去掉空槽和重复纹理。
    传入整数把该槽设为 None；传入纹理把匹配项设为 None；
    传入 True 只保留前两张，其余删除。有变更时保存并返回 True。"""
    collection = _biome_collection('clear_biome_tex ')
    if collection is None:
        return False
    slots = list(collection.get_editor_property('textures') or [])
    updated = _cleared_biome_slots(slots, target)
    if updated is None or _biome_slot_keys(updated) == _biome_slot_keys(slots):
        return False
    _store_biome_slots(collection, updated, 'clear_biome_tex ')
    return True


def _cleared_biome_slots(slots, target):
    if target is None:
        seen = set()
        updated = []
        for tex in slots:
            if not tex:
                continue
            path = tex.get_path_name()
            if path in seen:
                continue
            seen.add(path)
            updated.append(tex)
        return updated
    if target is True:
        return list(slots[:2])
    if isinstance(target, bool):
        warn(f'clear_biome_tex 不能把 {target!r} 当作槽位')
        return None
    if isinstance(target, int):
        index = target + len(slots) if target < 0 else target
        if index < 0 or index >= len(slots):
            warn(f'clear_biome_tex 槽位越界: {target}')
            return None
        updated = list(slots)
        updated[index] = None
        return updated
    if isinstance(target, unreal.Texture):
        updated = list(slots)
        for index, tex in enumerate(updated):
            if _same_biome_tex(tex, target):
                updated[index] = None
        return updated
    warn(f'clear_biome_tex 需要 None、整数、Texture 或 True，实际是 {type(target)!r}')
    return None


def tex_source_files(texture: unreal.Texture2D) -> tuple[Path, ...]:
    """获取 Texture2D 导入时记录的源文件绝对路径列表（需在主线程调用）。"""
    if not isinstance(texture, unreal.Texture2D):
        raise TypeError('tex_source_files 需要 Texture2D')

    data = texture.get_editor_property('asset_import_data')
    if data is None:
        return ()

    return tuple(dict.fromkeys(
        Path(name).expanduser().resolve()
        for name in data.extract_filenames() if name
    ))


def export_tex_cache(texture: unreal.Texture2D, path='') -> Path:
    """将 Texture2D 的源数据导出到缓存目录（.png 或 .exr），同名且源数据未变时直接复用缓存文件。"""
    if not isinstance(texture, unreal.Texture2D):
        raise TypeError('export_tex_cache 需要 Texture2D')

    source_id = texture.blueprint_get_texture_source_id_string()
    if not source_id:
        raise ValueError('纹理没有有效TextureSource，不能使用资产导出器')
    if texture.get_editor_property('virtual_texture_streaming'):
        raise ValueError('export_tex_cache 暂不支持虚拟纹理')

    # 直接读取纹理的真实源数据格式 (SourceFormat)
    data = unreal.AssetRegistryHelpers.create_asset_data(texture)
    source_format = data.get_tag_value('SourceFormat') or ''
    source_format = source_format.replace(' ', '').replace('_', '').upper()

    formats = {
        'TSFG8': '.png',
        'TSFG16': '.png',
        'TSFBGRA8': '.png',
        'TSFRGBA16': '.png',
        'TSFBGRE8': '.exr',
        'TSFR16F': '.exr',
        'TSFR32F': '.exr',
        'TSFRGBA16F': '.exr',
        'TSFRGBA32F': '.exr',
    }
    extension = formats.get(source_format)
    if extension is None:
        raise ValueError(f'无法识别纹理源格式：{source_format!r}')

    project = Path(unreal.Paths.project_dir())
    directory = Path(path).expanduser() if path != '' else project / 'cache'
    if not directory.is_absolute():
        directory = project / directory
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)

    identity = (
        f'export_tex_cache:v1|{texture.get_path_name()}|'
        f'{source_id}|{extension}'
    )
    key = sha256(identity.encode('utf-8')).hexdigest()
    for length in range(8, len(key) + 1, 4):
        output = directory / f'{texture.get_name()[:32]}_{key[:length]}{extension}'
        record = output.with_suffix(extension + '.key')
        try:
            owner = record.read_text(encoding='ascii').strip()
        except (OSError, UnicodeError):
            owner = None
        if owner == key:
            if output.is_file() and output.stat().st_size > 0:
                if texture.blueprint_get_texture_source_id_string() != source_id:
                    raise RuntimeError('查询期间纹理源数据发生变化')
                return output
            if not output.exists() or output.is_file():
                break  # 若 .key 匹配但图片缺失或为空，则原地重新导出
        elif not output.exists() and not record.exists():
            break
    else:
        raise FileExistsError('纹理缓存短名已被其他内容占用')

    temporary = output.with_name(
        f'{output.stem}_{uuid4().hex[:8]}{output.suffix}'
    )
    temporary_record = temporary.with_suffix(extension + '.key')
    try:
        task = unreal.AssetExportTask()
        task.set_editor_properties(dict(
            object=texture,
            filename=str(temporary),
            automated=True,
            prompt=False,
            replace_identical=True,
            write_empty_files=False,
        ))

        # 由引擎根据目标后缀自动选择对应的导出器
        if not unreal.Exporter.run_asset_export_task(task):
            errors = '; '.join(task.get_editor_property('errors'))
            raise RuntimeError(errors or '纹理源数据导出失败')

        if texture.blueprint_get_texture_source_id_string() != source_id:
            raise RuntimeError('导出期间纹理源数据发生变化')
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError('导出未产生有效文件')

        temporary_record.write_text(key, encoding='ascii')
        temporary.replace(output)
        temporary_record.replace(record)  # 最后替换 .key 文件，确保缓存命中时图片已完整写入
        return output
    finally:
        temporary.unlink(missing_ok=True)
        temporary_record.unlink(missing_ok=True)


def import_data_tex(path) -> unreal.Texture2D:
    """从 PNG 或 EXR 文件导入线性色彩、最近邻采样的临时数据纹理 (Texture2D)。"""
    source = Path(path).expanduser().resolve()
    if source.suffix.lower() not in ('.png', '.exr'):
        raise ValueError('数据纹理输入须为PNG或EXR')
    if not source.is_file():
        raise FileNotFoundError(source)

    texture = unreal.RenderingLibrary.import_file_as_texture2d(
        world(), str(source)
    )
    if texture is None:
        raise RuntimeError(f'数据纹理导入失败：{source}')

    texture.set_editor_properties(dict(
        srgb=False,
        filter=NEAREST,
        address_x=CLAMP,
        address_y=CLAMP,
    ))
    _force_update(texture)
    return texture
