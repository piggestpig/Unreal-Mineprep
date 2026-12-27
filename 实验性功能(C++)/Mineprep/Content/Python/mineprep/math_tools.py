"""不依赖 Unreal 的数学工具：波形采样、四元数旋转、实例坐标转换与 GPU 类型分组。

实例旋转统一以单位四元数 (x, y, z, w) 表示，支持任意 3D 朝向，与 UE FQuat/FRotator 约定一致。
"""
import math
import operator
from numbers import Integral, Real

import numpy as np

BLOCK_SIZE = 100.0
MODEL_FRAME = 'cell-center-1'
MAX_PACKED_SCALE = 65535.0
PACKED_EXPONENT_BIAS = np.uint32(0x00800000)
IDENTITY_QUATERNION = (0.0, 0.0, 0.0, 1.0)
_AXIS_ALIGN_TOL = 1e-4
TYPE_GROUP_VERSION = 'type-groups-2'


def _rotation_axes(axes):
    if not isinstance(axes, str):
        raise ValueError('旋转轴须为 r/p/y 字母组合')
    axes = axes.strip().casefold()
    if not axes or any(axis not in 'rpy' for axis in axes):
        raise ValueError('旋转轴须为 r/p/y 字母组合')
    return ''.join(dict.fromkeys(axes))


def unwrap_angles(values):
    """连续化角度列表；首值不变，恰好半圈保留相邻原始差的方向。"""
    result = []
    previous = None
    for value in values:
        if not isinstance(value, Real) or not math.isfinite(value):
            raise ValueError('角度必须为有限数值')
        value = float(value)
        if previous is None:
            result.append(value)
        else:
            delta = math.fmod(value - previous, 360.0)
            if delta > 180.0:
                delta -= 360.0
            elif delta < -180.0:
                delta += 360.0
            result.append(result[-1] + delta)
        previous = value
    return result


def wave(times, *, period, amplitude=1.0, offset=0.0, phase=0.0, shape='sine'):
    """返回周期波采样列表；time/period 同单位，phase 为度，不进行帧率换算。"""
    if not all(isinstance(v, Real) and math.isfinite(v) for v in (period, amplitude, offset, phase)):
        raise ValueError('波形参数必须为有限数值')
    if period <= 0:
        raise ValueError('period 必须大于零')
    shapes = {
        'sine': lambda u: math.sin(math.tau * u),
        'triangle': lambda u: 1.0 - 4.0 * abs((u + .25) % 1.0 - .5),
        'square': lambda u: 1.0 if u < .5 else -1.0,
        'saw': lambda u: 2.0 * u - 1.0,
    }
    name = shape.strip().casefold() if isinstance(shape, str) else None
    if name not in shapes:
        raise ValueError(f'未知波形: {shape!r}')
    sample = shapes[name]
    period, amplitude, offset, phase = map(float, (period, amplitude, offset, phase))
    result = []
    for time in times:
        if not isinstance(time, Real) or not math.isfinite(time):
            raise ValueError('波形时间必须为有限数值')
        u = (float(time) / period + phase / 360.0) % 1.0
        result.append(offset + amplitude * sample(u))
    return result


def _sample_progress(samples):
    if isinstance(samples, Integral):
        if isinstance(samples, bool) or samples < 0:
            raise ValueError('采样数量必须为非负整数')
        return np.linspace(0.0, 1.0, samples)
    times = list(samples)
    if not all(isinstance(time, Real) and math.isfinite(time) for time in times):
        raise ValueError('采样时间必须为有限数值')
    times = [int(time) if isinstance(time, Integral) else float(time) for time in times]
    if any(end <= start for start, end in zip(times, times[1:])):
        raise ValueError('采样时间必须严格递增')
    if len(times) < 2:
        return np.zeros(len(times))
    first, last = times[0], times[-1]
    span = last - first
    if not math.isfinite(span):
        times = [time / 2 for time in times]
        first, last = times[0], times[-1]
        span = last - first
    return np.array([(time - first) / span for time in times])


def _path_numbers(value, count, name):
    try:
        numbers = tuple(value)
    except TypeError:
        raise ValueError(f'{name} 必须包含 {count} 个有限数值') from None
    if len(numbers) != count or not all(isinstance(n, Real) and math.isfinite(n) for n in numbers):
        raise ValueError(f'{name} 必须包含 {count} 个有限数值')
    return tuple(map(float, numbers))


def orbit(center, samples, *, radius, height=0, turns=1, start_angle=0, roll=0, duration=None):
    """返回坐标、以度计的旋转，以及可选的每秒速度。"""
    center = _path_numbers(center, 3, 'center')
    if isinstance(radius, Real):
        radius = (radius, radius)
    if isinstance(height, Real):
        height = (height, height)
    r0, r1 = _path_numbers(radius, 2, 'radius')
    h0, h1 = _path_numbers(height, 2, 'height')
    if min(r0, r1) <= 0:
        raise ValueError('radius 必须大于零')
    turns, start_angle, roll = _path_numbers((turns, start_angle, roll), 3, '环绕角度')
    if duration is not None:
        if not isinstance(duration, Real) or not math.isfinite(duration) or duration <= 0:
            raise ValueError('duration 须为有限正数（秒）')
        radial_speed = (r1 - r0) / duration
        vertical_speed = (h1 - h0) / duration
        angular_speed = math.tau * turns / duration
    positions, rotations, velocities = [], [], []
    for progress in _sample_progress(samples).tolist():
        r = (1.0 - progress) * r0 + progress * r1
        h = (1.0 - progress) * h0 + progress * h1
        angle = start_angle + 360.0 * turns * progress
        radians = math.radians(angle)
        cosine, sine = math.cos(radians), math.sin(radians)
        positions.append((center[0] + r * cosine, center[1] + r * sine, center[2] + h))
        rotations.append((math.degrees(math.atan2(-h, r)), angle + 180.0, roll))
        if duration is not None:
            orbit_speed = r * angular_speed
            velocities.append((radial_speed * cosine - orbit_speed * sine,
                               radial_speed * sine + orbit_speed * cosine, vertical_speed))
    if duration is not None:
        return positions, rotations, velocities
    return positions, rotations


def spline(points, samples, *, closed=False, uniform_speed=False, tangents=False, duration=None):
    """采样向心 Catmull–Rom 样条，可按弦长近似重参数化。"""
    if duration is not None:
        if tangents:
            raise ValueError('tangents 与 duration 互斥')
        if not isinstance(duration, Real) or not math.isfinite(duration) or duration <= 0:
            raise ValueError('duration 须为有限正数（秒）')
    points = [_path_numbers(point, 3, '航点') for point in points]
    if closed and len(points) > 1 and points[0] == points[-1]:
        points.pop()
    if closed and len(set(points)) < 3:
        raise ValueError('闭合样条至少需要三个不同航点')
    if len(points) < 2:
        raise ValueError('开放样条至少需要两个航点')

    path = np.array(points + [points[0]] if closed else points)
    chords = np.diff(path, axis=0)
    steps = np.sqrt(np.hypot(np.hypot(chords[:, 0], chords[:, 1]), chords[:, 2]))
    if np.any(steps == 0):
        raise ValueError('相邻航点不能重合')
    progress = _sample_progress(samples)
    if not len(progress):
        return ([], []) if tangents or duration is not None else []

    knots = np.concatenate(([0.0], np.cumsum(steps)))
    slopes = chords / steps[:, None]
    # Mirrored ghost points on an open path have the same secants as the end segments.
    first, last = (-1, 0) if closed else (0, -1)
    padded_steps = np.concatenate(([steps[first]], steps, [steps[last]]))
    padded_slopes = np.vstack((slopes[first], slopes, slopes[last]))
    before, after = padded_steps[:-1, None], padded_steps[1:, None]
    node_tangents = (after * padded_slopes[:-1] + before * padded_slopes[1:]) / (before + after)
    c1 = node_tangents[:-1] * steps[:, None]
    end_tangents = node_tangents[1:] * steps[:, None]
    c2 = 3 * chords - 2 * c1 - end_tangents
    c3 = -2 * chords + c1 + end_tangents

    def evaluate(parameters):
        indices = np.minimum(np.searchsorted(knots, parameters, side='right') - 1, len(steps) - 1)
        u = ((parameters - knots[indices]) / steps[indices])[:, None]
        u[parameters == knots[-1]] = 1.0
        positions = path[indices] + u * (c1[indices] + u * (c2[indices] + u * c3[indices]))
        positions[parameters == knots[-1]] = path[-1]
        return positions, indices, u

    parameters = progress * knots[-1]
    if uniform_speed:
        subdivisions = np.arange(32) / 32.0
        table = (knots[:-1, None] + steps[:, None] * subdivisions).ravel()
        table = np.concatenate((table, knots[-1:]))
        table_positions, _, _ = evaluate(table)
        distances = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(table_positions, axis=0), axis=1))))
        parameters = np.interp(progress * distances[-1], distances, table)
        parameters[progress == 0] = 0.0
    positions, indices, u = evaluate(parameters)
    if not tangents and duration is None:
        return positions.tolist()

    derivative = c1[indices] + u * (2 * c2[indices] + 3 * u * c3[indices])
    if duration is not None and not uniform_speed:
        velocities = derivative * (knots[-1] / (steps[indices, None] * duration))
        return positions.tolist(), velocities.tolist()
    lengths = np.linalg.norm(derivative, axis=1, keepdims=True)
    directions = np.divide(derivative, lengths, out=np.zeros_like(derivative), where=lengths != 0)
    if duration is not None:
        directions *= distances[-1] / duration
    return positions.tolist(), directions.tolist()


def partition_types(names, counts, groups=1, *, max_types=None):
    """按实例数量对方块类型分组，最小化 Niagara 渲染代价 sum(每组类型数 * 每组实例总数)。

    返回 ((原始类型索引, ...), 该组实例总数) 元组，组内保持原调色板顺序。
    将类型按实例数降序排列后，最优划分必为连续区间，使用分治动态规划求解。
    max_types 可限制每组的最大类型数（例如单 Actor 最多 256 种模型），超出时自动增加分组数。
    """
    if type(groups) is not int or groups < 1:
        raise ValueError('groups must be a positive integer')
    if max_types is not None and (type(max_types) is not int or max_types < 1):
        raise ValueError('max_types must be a positive integer or None')
    names, counts = tuple(names), tuple(counts)
    if len(names) != len(counts) or any(not isinstance(n, str) for n in names):
        raise ValueError('names and counts must have equal length; names must be strings')
    weights = []
    for count in counts:
        try:
            if isinstance(count, (bool, np.bool_)):
                raise TypeError
            value = operator.index(count)
        except TypeError:
            raise ValueError('counts must be nonnegative integers') from None
        if value < 0:
            raise ValueError('counts must be nonnegative integers')
        weights.append(int(value))
    total = sum(weights)
    if not total:
        return ()
    if groups == 1 and (max_types is None or len(names) <= max_types):
        return ((tuple(range(len(names))), total),)
    order = sorted((i for i, w in enumerate(weights) if w),
                   key=lambda i: (-weights[i], names[i], i))
    size = len(order)
    capacity = size if max_types is None else max_types
    k = min(size, max(groups, (size + capacity - 1) // capacity))
    if k == size:
        return tuple(((i,), weights[i]) for i in order)
    prefix = [0]
    for i in order:
        prefix.append(prefix[-1] + weights[i])
    infinity = size * total + 1
    previous = [j * prefix[j] if j <= capacity else infinity for j in range(size + 1)]
    parents = [[0] * (size + 1)]
    for g in range(2, k + 1):
        current = [infinity] * (size + 1)
        parent = [-1] * (size + 1)

        def solve(left, right, opt_left, opt_right):
            if left > right:
                return
            j = (left + right) // 2
            best, split = infinity, -1
            for i in range(max(opt_left, j - capacity), min(opt_right, j - 1) + 1):
                cost = previous[i] + (j - i) * (prefix[j] - prefix[i])
                if cost < best:  # 代价相同时优先取靠前的切分点
                    best, split = cost, i
            current[j], parent[j] = best, split
            solve(left, j - 1, opt_left, split)
            solve(j + 1, right, split, opt_right)

        solve(g, min(size, g * capacity), g - 1, size - 1)
        previous = current
        parents.append(parent)
    result, end = [], size
    for g in range(k - 1, -1, -1):
        start = parents[g][end]
        result.append((tuple(sorted(order[start:end])), prefix[end] - prefix[start]))
        end = start
    return tuple(reversed(result))

def rotator_quaternion(pitch, yaw, roll):
    """将 UE 欧拉角 (pitch, yaw, roll) 转为单位四元数 (x, y, z, w)。"""
    try:
        pitch, yaw, roll = float(pitch), float(yaw), float(roll)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('rotation: finite numeric pitch/yaw/roll required') from exc
    if not all(math.isfinite(v) for v in (pitch, yaw, roll)):
        raise ValueError(f'non-finite rotation ({pitch}, {yaw}, {roll})')

    def sc(deg):
        half = math.radians(deg) * 0.5
        return math.sin(half), math.cos(half)

    sp, cp = sc(pitch)
    sy, cy = sc(yaw)
    sr, cr = sc(roll)
    return (
        cr * sp * sy - sr * cp * cy,
        -cr * sp * cy - sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
        cr * cp * cy + sr * sp * sy,
    )


def _normalize_axis(deg):
    angle = math.fmod(deg, 360.0)
    if angle < 0.0:
        angle += 360.0
    if angle > 180.0:
        angle -= 360.0
    return angle


def quaternion_to_rotator(x, y, z, w):
    """将四元数 (x, y, z, w) 转为 UE 欧拉角 (pitch, yaw, roll)，与 UE FQuat::Rotator() 一致。"""
    try:
        x, y, z, w = float(x), float(y), float(z), float(w)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('quaternion: finite numeric x/y/z/w required') from exc
    if not all(math.isfinite(v) for v in (x, y, z, w)):
        raise ValueError(f'non-finite quaternion ({x}, {y}, {z}, {w})')
    norm = math.sqrt(x * x + y * y + z * z + w * w)
    if not math.isfinite(norm) or norm == 0.0:
        raise ValueError('quaternion must be non-zero')
    x, y, z, w = x / norm, y / norm, z / norm, w / norm

    singularity_test = z * x - w * y
    yaw_y = 2.0 * (w * z + x * y)
    yaw_x = 1.0 - 2.0 * (y * y + z * z)
    singularity_threshold = 0.4999995
    rad_to_deg = 180.0 / math.pi

    if singularity_test < -singularity_threshold:
        pitch = -90.0
        yaw = _normalize_axis(-2.0 * math.atan2(x, w) * rad_to_deg)
        roll = 0.0
    elif singularity_test > singularity_threshold:
        pitch = 90.0
        yaw = _normalize_axis(2.0 * math.atan2(x, w) * rad_to_deg)
        roll = 0.0
    else:
        pitch = math.asin(max(-1.0, min(1.0, 2.0 * singularity_test))) * rad_to_deg
        yaw = math.atan2(yaw_y, yaw_x) * rad_to_deg
        roll = math.atan2(-2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y)) * rad_to_deg
    return (pitch, yaw, roll)


def rotators_to_quaternions(angles):
    """批量将 UE 欧拉角 (pitch, yaw, roll) 或 [N, 3] 转为连续 float32 [N, 4] 单位四元数。"""
    arr = _numbers(angles, 'rot')
    if arr.shape == (3,):
        arr = arr[None, :]
    if arr.ndim != 2 or arr.shape[1] != 3:
        raise ValueError('rot: euler angles need shape (3,) or [N, 3]')
    half = np.deg2rad(arr.astype(np.float64, copy=False)) * 0.5
    sp, cp = np.sin(half[:, 0]), np.cos(half[:, 0])
    sy, cy = np.sin(half[:, 1]), np.cos(half[:, 1])
    sr, cr = np.sin(half[:, 2]), np.cos(half[:, 2])
    out = np.column_stack((
        cr * sp * sy - sr * cp * cy,
        -cr * sp * cy - sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
        cr * cp * cy + sr * sp * sy,
    ))
    return np.ascontiguousarray(out, dtype=np.float32)


def normalize_quaternions(rot, count=None):
    """校验并归一化四元数数组：接受 [N, 4]（count 不为 None 时也接受单四元数 (4,) 广播）。"""
    arr = _numbers(rot, 'rot').astype(np.float64, copy=False)
    if count is not None and arr.shape == (4,):
        arr = np.broadcast_to(arr, (count, 4))
    if arr.ndim != 2 or arr.shape[1] != 4:
        raise ValueError('rot: needs [N, 4] quaternion array')
    if count is not None and arr.shape[0] != count:
        raise ValueError('rot: needs (4,) or [N, 4] array matching instance count')
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    if np.any(~np.isfinite(norms)) or np.any(norms == 0.0):
        raise ValueError('rot: quaternions must be finite and non-zero')
    out = arr / norms
    with np.errstate(over='ignore', invalid='ignore'):
        result = np.ascontiguousarray(out, dtype=np.float32)
    if not np.isfinite(result).all():
        raise ValueError('rot: quaternions exceed float32 range')
    return result


def clear_neg_zero(values):
    """将浮点数组中的 -0.0 统一规范为 +0.0，避免二进制去重误判。"""
    arr = np.array(values, copy=True)
    if arr.dtype.kind == 'f':
        arr[arr == 0.0] = 0.0
    return arr


def canonicalize_quaternions(rot, *, sequence=False, eps=1e-7):
    """归一化并规范四元数符号，消除 Q 与 -Q 及 -0.0 的重复表示。

    按 (w, z, y, x) 顺序取首个 |c| > eps 的分量使其为正（妥善处理 qw == 0）。
    sequence=True 时仅规范首帧，后续帧沿时间轴做最短弧连续符号对齐 (dot >= 0)。
    """
    q = normalize_quaternions(rot, count=None).astype(np.float64, copy=True)
    n = len(q)
    if n == 0:
        return np.empty((0, 4), dtype=np.float32)

    def _canon_sign(vec):
        for idx in (3, 2, 1, 0):
            if abs(vec[idx]) > eps:
                return -vec if vec[idx] < 0.0 else vec
        return vec

    if sequence:
        q[0] = _canon_sign(q[0])
        for i in range(1, n):
            if float(np.dot(q[i - 1], q[i])) < 0.0:
                q[i] = -q[i]
    else:
        for i in range(n):
            q[i] = _canon_sign(q[i])
    return clear_neg_zero(np.ascontiguousarray(q, dtype=np.float32))


def pack_rotation_scale(rot, scale, *, allow_zero_scale=False, canonicalize=False, sequence=False):
    """将单位四元数 [N, 4] 与三轴缩放 [N, 3] 打包为 RGBA float32 [N, 4]（BRT v4 与 SparseMotion v2 共享）。

    高 16 位存四元数分量 (half4)，低 16 位前 3 通道存缩放基底 (half3)，
    第 4 通道低 16 位存 uint16 三轴 5-bit 大数整数补偿 (0..31)，整体加 0x00800000u 偏置。
    """
    q = canonicalize_quaternions(rot, sequence=sequence) if canonicalize else normalize_quaternions(rot, count=None)
    s = np.asarray(scale, dtype=np.float32)
    if s.ndim != 2 or s.shape != (len(q), 3):
        raise ValueError('scale: needs [N, 3] array matching rot')
    min_bad = np.any(s < 0.0) if allow_zero_scale else np.any(s <= 0.0)
    if not np.isfinite(s).all() or min_bad or np.any(s > MAX_PACKED_SCALE):
        lo_str = '[0' if allow_zero_scale else '(0'
        raise ValueError(f'scale: needs finite values in {lo_str}, {int(MAX_PACKED_SCALE)}]')
    if not len(q):
        return np.empty((0, 4), dtype=np.float32)

    q_h = clear_neg_zero(q.astype(np.float16))
    q_h16 = q_h.view(np.uint16).astype(np.uint32)

    s_clamped = np.minimum(s, np.float32(65504.0))
    base_h = clear_neg_zero(s_clamped.astype(np.float16))
    base_u16 = base_h.view(np.uint16).copy()
    large = s > np.float32(2048.0)
    over = large & (base_h.astype(np.float32) > s)
    base_u16[over] -= np.uint16(1)
    base_f32 = base_u16.view(np.float16).astype(np.float32)

    rem = np.zeros(s.shape, dtype=np.uint32)
    if np.any(large):
        rem_large = np.rint(s[large] - base_f32[large]).astype(np.int64)
        rem[large] = np.clip(rem_large, 0, 31).astype(np.uint32)
    comp = rem[:, 0] | (rem[:, 1] << np.uint32(5)) | (rem[:, 2] << np.uint32(10))

    low = np.column_stack((base_u16.astype(np.uint32), comp))
    packed = (low | (q_h16 << np.uint32(16))) + PACKED_EXPONENT_BIAS
    return np.ascontiguousarray(packed.view(np.float32))


def unpack_rotation_scale(packed, *, bgra=False):
    """按与 PCG / Niagara / 材质 HLSL 完全一致的规则解包旋转缩放像素，返回 (quat[..., 4], scale[..., 3])。"""
    arr = np.asarray(packed, dtype=np.float32)
    if arr.ndim < 1 or arr.shape[-1] != 4:
        raise ValueError('packed: last dimension must be 4')
    if bgra:
        arr = arr[..., [2, 1, 0, 3]]
    bits = np.ascontiguousarray(arr).view(np.uint32) - PACKED_EXPONENT_BIAS
    q = (bits >> np.uint32(16)).astype(np.uint16).view(np.float16).astype(np.float32)
    norms = np.linalg.norm(q, axis=-1, keepdims=True)
    quat = np.divide(q, norms, out=np.zeros_like(q), where=norms != 0)
    low_xyz = (bits[..., :3] & np.uint32(0xFFFF)).astype(np.uint16).view(np.float16).astype(np.float32)
    comp = bits[..., 3] & np.uint32(0xFFFF)
    rem = np.stack((
        (comp & np.uint32(31)).astype(np.float32),
        ((comp >> np.uint32(5)) & np.uint32(31)).astype(np.float32),
        ((comp >> np.uint32(10)) & np.uint32(31)).astype(np.float32),
    ), axis=-1)
    return quat, low_xyz + rem


def quaternion_matrices(quats):
    """批量将 [N, 4] 单位四元数转为 [N, 3, 3] 旋转矩阵（列向量为局部 X/Y/Z 轴的世界方向）。"""
    q = np.asarray(quats, dtype=np.float64).reshape(-1, 4)
    x, y, z, w = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    mats = np.empty((len(q), 3, 3), dtype=np.float64)
    mats[:, 0, 0] = 1.0 - 2.0 * (yy + zz)
    mats[:, 0, 1] = 2.0 * (xy - wz)
    mats[:, 0, 2] = 2.0 * (xz + wy)
    mats[:, 1, 0] = 2.0 * (xy + wz)
    mats[:, 1, 1] = 1.0 - 2.0 * (xx + zz)
    mats[:, 1, 2] = 2.0 * (yz - wx)
    mats[:, 2, 0] = 2.0 * (xz - wy)
    mats[:, 2, 1] = 2.0 * (yz + wx)
    mats[:, 2, 2] = 1.0 - 2.0 * (xx + yy)
    return mats


def _rotate(q, v):
    x, y, z, w = q
    cx = y * v[2] - z * v[1]
    cy = z * v[0] - x * v[2]
    cz = x * v[1] - y * v[0]
    tx, ty, tz = 2.0 * cx, 2.0 * cy, 2.0 * cz
    return (
        v[0] + w * tx + (y * tz - z * ty),
        v[1] + w * ty + (z * tx - x * tz),
        v[2] + w * tz + (x * ty - y * tx),
    )


def _numbers(value, name):
    try:
        array = np.asarray(value)
        if array.dtype.kind not in 'iuf':
            raise ValueError('numeric values required')
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'{name}: finite numeric values required') from exc
    if not np.isfinite(array).all():
        raise ValueError(f'{name}: non-finite values')
    return array


def _block_size(value):
    array = _numbers(value, 'block_size')
    if array.ndim != 0 or array <= 0:
        raise ValueError('block_size: positive scalar required')
    return float(array)


def _points(value, name):
    array = _numbers(value, name)
    if array.shape == (3,):
        array = array[None, :]
    if array.ndim != 2 or array.shape[1] != 3:
        raise ValueError(f'{name}: needs a triple or [N,3] array')
    return array.astype(np.float64, copy=False)


def model_vertices_to_ue(points, *, block_size=BLOCK_SIZE):
    """将 MC JSON 模型顶点坐标 (0~16) 转换为以格子中心为原点的 UE 厘米坐标。"""
    vertices = _points(points, 'model vertices')
    return (vertices[:, (0, 2, 1)] - 8.0) * (_block_size(block_size) / 16.0)


def _coerce_box_quaternions(rot, count):
    if rot is None:
        return np.broadcast_to(np.asarray(IDENTITY_QUATERNION, np.float32), (count, 4)).copy()
    arr = _numbers(rot, 'rot')
    if arr.shape == (3,) or (arr.ndim == 2 and arr.shape[1] == 3):
        quats = rotators_to_quaternions(arr)
        if arr.shape == (3,):
            return np.broadcast_to(quats[0], (count, 4)).copy()
        if quats.shape[0] != count:
            raise ValueError('rot: euler array length must match coords')
        return quats
    if arr.shape == (4,) or (arr.ndim == 2 and arr.shape[1] == 4):
        if arr.shape == (4,):
            unit = normalize_quaternions(arr[None, :])[0]
            return np.broadcast_to(unit, (count, 4)).copy()
        return normalize_quaternions(arr, count=count)
    raise ValueError('rot: needs None, (pitch,yaw,roll), [N,3] euler, (x,y,z,w), or [N,4] quaternion')


def validate_packed(payload):
    """校验打包后的实例数据，返回连续的 float32 格式 pos[N,3]/rot[N,4]/scale[N,3] 数组。"""
    if not isinstance(payload, dict) or not {'pos', 'rot'} <= payload.keys():
        raise ValueError('packed payload: pos and rot required')
    pos = _numbers(payload['pos'], 'pos')
    if pos.ndim != 2 or pos.shape[1] != 3:
        raise ValueError('pos: needs [N,3] array')
    count = len(pos)
    rot = normalize_quaternions(payload['rot'], count=None)
    if rot.shape[0] != count:
        raise ValueError('packed rot: needs [N,4] quaternion array')
    scale = _numbers(payload['scale'] if 'scale' in payload else np.ones((count, 3), np.float32), 'scale')
    if scale.shape != (count, 3) or np.any(scale <= 0) or np.any(scale > MAX_PACKED_SCALE):
        raise ValueError(f'scale: needs [N,3] array in (0, {int(MAX_PACKED_SCALE)}]')
    with np.errstate(over='ignore', invalid='ignore'):
        pos_f32 = np.ascontiguousarray(pos, dtype=np.float32)
        scale_f32 = np.ascontiguousarray(scale, dtype=np.float32)
    if not (np.isfinite(pos_f32).all() and np.isfinite(scale_f32).all()):
        raise ValueError('packed payload: values exceed float32 range')
    if np.any(scale_f32 <= 0) or np.any(scale_f32 > MAX_PACKED_SCALE):
        raise ValueError(f'packed payload: scale out of (0, {int(MAX_PACKED_SCALE)}]')
    return {'pos': pos_f32, 'rot': rot, 'scale': scale_f32}


def boxes_to_packed(coords, sizes=1, rot=None, *, origin=(0, 0, 0), block_size=BLOCK_SIZE):
    """将 MC 方块格点坐标与尺寸批量转换为 UE 实例中心坐标、四元数旋转与局部缩放。

    coords: 单个 (x, y, z) 或 [N, 3] 数组（MC 坐标，表示方块或合并盒的最小角）。
    sizes: 标量、(sx, sy, sz) 或 [N, 3] 数组（沿 MC 各轴跨越的格数）。
    rot: None（单位四元数）、UE 欧拉角 (pitch, yaw, roll) / [N, 3]，或四元数 (x, y, z, w) / [N, 4]。
         非直角旋转仅支持等边立方体尺寸（如默认 sizes=1）。
    origin: UE 坐标系下的整体偏移量（厘米）。
    返回包含连续 float32 数组 pos[N,3]、rot[N,4]、scale[N,3] 的字典。
    """
    coords = _points(coords, 'coords')
    count = len(coords)
    size = _numbers(sizes, 'sizes').astype(np.float64, copy=False)
    if size.ndim == 0 or size.shape == (3,):
        if np.any(size <= 0):
            raise ValueError('sizes: positive extents required')
        size = np.broadcast_to(size, (count, 3))
    if size.shape != (count, 3) or np.any(size <= 0):
        raise ValueError('sizes: needs positive scalar, triple or [N,3] array')
    origin = _numbers(origin, 'origin')
    if origin.shape != (3,):
        raise ValueError('origin: needs a UE XYZ triple in cm')
    block_size = _block_size(block_size)
    quats = _coerce_box_quaternions(rot, count)

    world_size = size[:, (0, 2, 1)]
    scale = world_size.copy()
    if count:
        anisotropic = (world_size[:, 0] != world_size[:, 1]) | (world_size[:, 1] != world_size[:, 2])
        if np.any(anisotropic):
            mats = quaternion_matrices(quats[anisotropic])
            abs_m = np.abs(mats)
            col_max = abs_m.max(axis=1)
            col_sum = abs_m.sum(axis=1)
            if np.any(col_max < 1.0 - _AXIS_ALIGN_TOL) or np.any(col_sum - col_max > 2.0 * _AXIS_ALIGN_TOL):
                raise ValueError('non-right-angle rotation: only uniform box extents are supported')
            perm = np.argmax(abs_m, axis=1)
            scale[anisotropic] = np.take_along_axis(world_size[anisotropic], perm, axis=1)

    with np.errstate(over='ignore', invalid='ignore'):
        pos = (coords[:, (0, 2, 1)] + world_size * 0.5) * block_size + origin
    return validate_packed(dict(pos=pos, rot=quats, scale=scale))
