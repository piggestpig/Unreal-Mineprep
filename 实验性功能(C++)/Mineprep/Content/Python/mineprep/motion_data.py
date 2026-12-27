"""稀疏动画纹理核心数据结构、编解码、自适应/批量拟合与 DX10 DDS 读写（不依赖 Unreal）。

编码协议：SparseMotion v2（sparse-motion-f32-2）
- 纹理格式：RGBA32F（DXGI_FORMAT_R32G32B32A32_FLOAT），无压缩无滤波。
- 单层自包含布局（宽 W 为 2 的幂，W * H <= 16,777,216）：
  - Addr 0：Header (TotalDuration, ChunkDuration, float(MotionCount),
                    float(Version | (ActiveLayers << 8) | (Flags << 18)))
  - Addr 1..MotionCount：独立三轨道 Metadata
      R = PosAddr, G = RSAddr, B = ±CustomAddr (+线性 / -阶跃),
      A = float(PosLen | (RSLen << 8) | (CustomLen << 16))
  - 数据共享池（三轨独立去重）：
      - Position：P (fp32 xyz + 双 12-bit 生命周期)、V (half4x2 2^exp 乘数双切线速度)
      - RotationScale：与 BRT v4 完全统一的 [half4 Q | half3 Scale + 3×5-bit Comp] (+0x00800000u)
      - Custom：float4 常量 / 线性 / 阶跃（支持跨插值模式像素共享）
"""

from __future__ import annotations

import math
import struct
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mineprep.math_tools import (
    IDENTITY_QUATERNION,
    MAX_PACKED_SCALE,
    PACKED_EXPONENT_BIAS,
    canonicalize_quaternions,
    clear_neg_zero,
    normalize_quaternions,
    pack_rotation_scale,
    quaternion_matrices,
    rotators_to_quaternions,
    unpack_rotation_scale,
)


ENCODING_VERSION = 'sparse-motion-f32-2'
VERSION_NUMBER = 2
EXPONENT_BIAS = PACKED_EXPONENT_BIAS
MAX_TEXELS_PER_LAYER = 16_777_216  # 2^24，精确 FP32 整数上限
MAX_ARRAY_SLICES = 512             # UE 5.8 UTexture2DArray MAX_ARRAY_SLICES
MAX_TRACK_LEN = 255                # 8-bit 轨道像素长度上限
MAX_POS_SEGMENTS = 127             # 2 * 127 + 1 = 255
MAX_RS_SEGMENTS = 254              # 254 + 1 = 255
MAX_CUSTOM_KEYFRAMES = 255
MAX_HALF = 65504.0
MAX_VELOCITY = MAX_HALF * MAX_HALF
VALID_WIDTHS = (256, 512, 1024, 2048, 4096, 8192)

LIFE_MAX_TICK = 4094
LIFE_CLOSED_END = 4095
LIFE_HIDDEN = 0
LIFE_FULL = LIFE_CLOSED_END << 12  # Start=0, End=4095 (闭区间包含 Alpha==1.0)

HEADER_FLAG_RELATIVE = 1 << 18
BOUNDARY_EPS = 1e-3  # 统一 FP32 离散时间边界防下溢容差（兼容 60/120 FPS 至 500s）

DEFAULT_POS_TOL = 1.0
DEFAULT_ROT_TOL_DEG = 1.0
DEFAULT_SCALE_TOL = 0.01
DEFAULT_CUSTOM_TOL = 0.01

DEFAULT_STATIC_POS_TOL = 1e-3
DEFAULT_STATIC_ROT_TOL_DEG = 1e-2
DEFAULT_STATIC_SCALE_TOL = 1e-3
DEFAULT_STATIC_CUSTOM_TOL = 1e-4
DEFAULT_STEP_TIME_TOL = 1e-3
DEFAULT_MAX_SEGMENTS = 60

_DEFAULT_POS_CANDIDATES = (
    1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 16, 20, 24, 30,
    32, 40, 48, 60, 64, 80, 96, 120, 127,
)
_DEFAULT_RS_CANDIDATES = (
    1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 16, 20, 24, 30,
    32, 40, 48, 60, 64, 80, 96, 120, 160, 200, 254,
)
_DEFAULT_CUSTOM_LINEAR_CANDIDATES = (
    2, 3, 4, 5, 6, 7, 9, 11, 13, 16, 17, 21, 25, 31,
    33, 41, 49, 61, 65, 81, 97, 121, 161, 201, 255,
)
_DEFAULT_CUSTOM_STEP_CANDIDATES = (
    2, 3, 4, 5, 6, 8, 10, 12, 15, 16, 20, 24, 30,
    32, 40, 48, 60, 64, 80, 96, 120, 160, 200, 255,
)

_DDS_MAGIC = b'DDS '
_DX10_FOURCC = b'DX10'
_DXGI_FORMAT_R32G32B32A32_FLOAT = 2
_DDS_RESOURCE_DIM_TEXTURE2D = 3
_DDS_HEADER_SIZE = 124
_DDS_PF_SIZE = 32
_DDS_HEADER_TOTAL_BYTES = 148  # 4 + 124 + 20
_DDSD_FLAGS = 0x1 | 0x2 | 0x4 | 0x8 | 0x1000
_DDPF_FOURCC = 0x4
_DDSCAPS_COMPLEX_TEXTURE = 0x8 | 0x1000

_IDENTITY_Q = np.array(IDENTITY_QUATERNION, dtype=np.float32)
_UNIT_SCALE = np.array([1.0, 1.0, 1.0], dtype=np.float32)


# ---------------------------------------------------------------------------
# 精确 24-bit 整数封装（Header / Metadata / 双 12-bit 生命周期，零位偏置）
# ---------------------------------------------------------------------------

def pack_header_flags(version, active_layers, *, relative=False, extra_flags=0):
    """打包 Header.A 精确 24-bit 整数：Version(8b) | ActiveLayers(10b) | SpaceBit(1b) | Reserved(5b)。"""
    v = int(version)
    layers = int(active_layers)
    extra = int(extra_flags)
    if not (0 <= v <= 255):
        raise ValueError(f'version out of [0, 255]: {v}')
    if not (1 <= layers <= MAX_ARRAY_SLICES):
        raise ValueError(f'active_layers out of [1, {MAX_ARRAY_SLICES}]: {layers}')
    if not (0 <= extra <= 31):
        raise ValueError(f'extra_flags out of [0, 31]: {extra}')
    packed = v | (layers << 8) | ((1 if relative else 0) << 18) | (extra << 19)
    return np.float32(packed)


def unpack_header_flags(value):
    """解包 Header.A，返回 (version, active_layers, relative, extra_flags)。"""
    bits = int(np.uint32(np.float32(value)))
    version = bits & 0xFF
    active_layers = (bits >> 8) & 0x3FF
    relative = bool((bits >> 18) & 1)
    extra_flags = (bits >> 19) & 0x1F
    return version, active_layers, relative, extra_flags


def pack_metadata_lengths(pos_len, rs_len, custom_len):
    """打包 Metadata.A 精确 24-bit 整数：PosLen(8b) | RSLen(8b) | CustomLen(8b)。"""
    p, r, c = int(pos_len), int(rs_len), int(custom_len)
    if not (0 <= p <= MAX_TRACK_LEN and 0 <= r <= MAX_TRACK_LEN and 0 <= c <= MAX_TRACK_LEN):
        raise ValueError(f'Track lengths out of [0, {MAX_TRACK_LEN}]: pos={p}, rs={r}, custom={c}')
    return np.float32(p | (r << 8) | (c << 16))


def unpack_metadata_lengths(value):
    """解包 Metadata.A，返回 (pos_len, rs_len, custom_len)。"""
    bits = int(np.uint32(np.float32(value)))
    return bits & 0xFF, (bits >> 8) & 0xFF, (bits >> 16) & 0xFF


def pack_lifetime(start_tick, end_tick):
    """将双 12-bit 生命周期区间 (Start12 ∈ [0..4094], End12 ∈ [0..4095]) 编码为精确 FP32 整数。"""
    s = int(start_tick)
    e = int(end_tick)
    if not (0 <= s <= LIFE_MAX_TICK):
        raise ValueError(f'lifetime start_tick out of [0, {LIFE_MAX_TICK}]: {s}')
    if not (0 <= e <= LIFE_CLOSED_END):
        raise ValueError(f'lifetime end_tick out of [0, {LIFE_CLOSED_END}]: {e}')
    return np.float32(s | (e << 12))


def unpack_lifetime(value):
    """解包 P.w 双 12-bit 生命周期，返回 (start_tick, end_tick)。"""
    bits = int(np.uint32(np.float32(value)))
    return bits & 0xFFF, (bits >> 12) & 0xFFF


def _alpha_to_tick_f32(alpha):
    """与 GPU 1:1 一致的归一化时间到 0..4094 tick 映射。"""
    a = np.clip(np.asarray(alpha, dtype=np.float32), np.float32(0.0), np.float32(1.0))
    tick = np.floor(a * np.float32(LIFE_MAX_TICK) + np.float32(BOUNDARY_EPS)).astype(np.int64)
    return np.minimum(tick, LIFE_MAX_TICK)


def _step_index_f32(local_time, length):
    """与 GPU 1:1 一致的阶跃索引映射（防 FP32 精确帧下溢）。"""
    lt = np.clip(np.asarray(local_time, dtype=np.float32), np.float32(0.0), np.float32(1.0))
    idx = np.floor(lt * np.float32(length) + np.float32(BOUNDARY_EPS)).astype(np.int64)
    return np.minimum(idx, int(length) - 1)


# ---------------------------------------------------------------------------
# 低层位打包与速度/缩放/四元数编解码（+ 0x00800000u IEEE 754 安全协议）
# ---------------------------------------------------------------------------

def _to_finite_half_u16(values, name='value'):
    arr = np.asarray(values, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f'{name} contains non-finite values')
    if np.any(np.abs(arr) > MAX_HALF):
        raise ValueError(f'{name} exceeds finite float16 range [-{MAX_HALF}, {MAX_HALF}]')
    h = clear_neg_zero(arr.astype(np.float16))
    if not np.all(np.isfinite(h)):
        raise ValueError(f'{name} overflowed float16 to Inf/NaN')
    return h.view(np.uint16).astype(np.uint32)


def pack_half2(low, high):
    """将两个有限 half 打包为一个无损 float32（Low16=low, High16=high，+0x00800000u）。"""
    is_scalar = np.ndim(low) == 0 and np.ndim(high) == 0
    lo = _to_finite_half_u16(low, 'low')
    hi = _to_finite_half_u16(high, 'high')
    lo, hi = np.broadcast_arrays(lo, hi)
    bits = (lo | (hi << np.uint32(16))) + EXPONENT_BIAS
    out = np.ascontiguousarray(bits, dtype=np.uint32).view(np.float32)
    return out.reshape(())[()] if is_scalar else out


def unpack_half2(packed):
    """解包由 pack_half2 生成的 float32，返回 (low_f32, high_f32)。"""
    is_scalar = np.ndim(packed) == 0
    arr = np.ascontiguousarray(packed, dtype=np.float32)
    bits = arr.view(np.uint32) - EXPONENT_BIAS
    lo = (bits & np.uint32(0xFFFF)).astype(np.uint16).view(np.float16).astype(np.float32)
    hi = (bits >> np.uint32(16)).astype(np.uint16).view(np.float16).astype(np.float32)
    if is_scalar:
        return lo.reshape(())[()], hi.reshape(())[()]
    return lo, hi


def pack_half4_pair(low, high):
    """将两组 float4 打包为单个 RGBA32F 像素（每通道 Low16=low, High16=high）。"""
    lo = np.asarray(low, dtype=np.float64)
    hi = np.asarray(high, dtype=np.float64)
    if lo.shape[-1] != 4 or hi.shape[-1] != 4:
        raise ValueError('pack_half4_pair requires trailing dimension 4')
    return pack_half2(lo, hi)


def unpack_half4_pair(packed):
    """解包 RGBA32F 的 Half4x2 像素，返回 (low_f32, high_f32)。"""
    arr = np.asarray(packed, dtype=np.float32)
    if arr.shape[-1] != 4:
        raise ValueError('unpack_half4_pair requires trailing dimension 4')
    return unpack_half2(arr)


def squash_scale(uniform_scale, squash_z):
    """将体积守恒 (UniformScale, SquashZ) 转为三维缩放 (ScaleX, ScaleY, ScaleZ)。"""
    u = np.asarray(uniform_scale, dtype=np.float64)
    s = np.maximum(np.asarray(squash_z, dtype=np.float64), 1e-6)
    sxy = u / np.sqrt(s)
    sz = u * s
    sxy, sz = np.broadcast_arrays(sxy, sz)
    return np.stack((sxy, sxy, sz), axis=-1).astype(np.float32)


def encode_velocity(vel):
    """将物理速度 (..., 3) cm/s 编码为 half4 (dir.xyz, mul)，使用 2 的整数次幂乘数防下溢除零。"""
    v = np.asarray(vel, dtype=np.float64)
    if v.shape[-1] != 3:
        raise ValueError('velocity must have trailing dimension 3')
    if not np.all(np.isfinite(v)):
        raise ValueError('Non-finite velocity')

    m = np.max(np.abs(v), axis=-1)
    if np.any(m > MAX_VELOCITY):
        raise ValueError(f'Velocity exceeds max encodable range {MAX_VELOCITY:.3e} cm/s')

    out = np.zeros((*v.shape[:-1], 4), dtype=np.float16)
    nz = m > 0.0
    if np.any(nz):
        m_nz = m[nz]
        v_nz = v[nz]
        exp = np.clip(np.ceil(np.log2(m_nz)), -14.0, 15.0).astype(np.int32)
        mul = np.ldexp(1.0, exp)
        mul = np.where(m_nz / mul > MAX_HALF, MAX_HALF, mul)
        dir_v = np.clip(v_nz / mul[:, None], -MAX_HALF, MAX_HALF)
        out[nz, :3] = clear_neg_zero(dir_v.astype(np.float16))
        out[nz, 3] = mul.astype(np.float16)
    return out


def decode_velocity(encoded):
    """将 encode_velocity 的 half4 (..., 4) 解码回 float32 速度 (..., 3) cm/s。"""
    arr = np.asarray(encoded, dtype=np.float32)
    return arr[..., :3] * arr[..., 3:4]


# ---------------------------------------------------------------------------
# 数学求值与 CPU 1:1 参考采样（与参考 HLSL 严格逐行对齐）
# ---------------------------------------------------------------------------

def eval_hermite(p0, p1, vel0, vel1, dt, t):
    """三次 Hermite 曲线求值，返回 (pos, vel, acc)。"""
    p0 = np.asarray(p0, dtype=np.float32)
    p1 = np.asarray(p1, dtype=np.float32)
    vel0 = np.asarray(vel0, dtype=np.float32)
    vel1 = np.asarray(vel1, dtype=np.float32)
    dt_f = np.asarray(dt, dtype=np.float32)
    t_f = np.asarray(t, dtype=np.float32)

    m0 = vel0 * dt_f
    m1 = vel1 * dt_f
    d = p1 - p0
    a = m0 + m1 - np.float32(2.0) * d
    b = np.float32(3.0) * d - np.float32(2.0) * m0 - m1
    inv_dt = np.float32(1.0) / np.maximum(dt_f, np.float32(1e-6))

    pos = p0 + t_f * (m0 + t_f * (b + t_f * a))
    vel = (m0 + t_f * (np.float32(2.0) * b + np.float32(3.0) * t_f * a)) * inv_dt
    acc = (np.float32(2.0) * b + np.float32(6.0) * t_f * a) * (inv_dt * inv_dt)
    return pos, vel, acc


def _norm_quat1(q):
    arr = np.asarray(q, dtype=np.float64).reshape(4)
    n = float(np.linalg.norm(arr))
    if n <= 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    return arr / n


def quat_slerp(q0, q1, t):
    """四元数球面线性插值（大点积回退 NLERP），与 HLSL QuatSlerp 1:1 对齐。"""
    a = _norm_quat1(q0)
    b = _norm_quat1(q1)
    cos_t = float(np.dot(a, b))
    if cos_t < 0.0:
        b = -b
        cos_t = -cos_t
    t_f = float(t)
    if cos_t > 0.9995:
        out = a * (1.0 - t_f) + b * t_f
        return (out / np.linalg.norm(out)).astype(np.float32)
    theta = math.acos(max(-1.0, min(1.0, cos_t)))
    inv_sin = 1.0 / math.sin(theta)
    w0 = math.sin((1.0 - t_f) * theta) * inv_sin
    w1 = math.sin(t_f * theta) * inv_sin
    out = a * w0 + b * w1
    return (out / np.linalg.norm(out)).astype(np.float32)


def _quat_slerp_batch(q0, q1, t):
    """批量四元数 SLERP（q0, q1: (K, 4), t: (K,) -> (K, 4) float32）。"""
    a = np.asarray(q0, dtype=np.float64)
    b = np.asarray(q1, dtype=np.float64).copy()
    tf = np.asarray(t, dtype=np.float64)
    dots = np.sum(a * b, axis=-1)
    flip = dots < 0.0
    b[flip] = -b[flip]
    dots = np.abs(dots)

    out = np.empty_like(a)
    near = dots > 0.9995
    if np.any(near):
        u = tf[near, None]
        v = a[near] * (1.0 - u) + b[near] * u
        out[near] = v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)
    far = ~near
    if np.any(far):
        theta = np.arccos(np.clip(dots[far], -1.0, 1.0))
        inv_sin = 1.0 / np.sin(theta)
        u = tf[far]
        w0 = (np.sin((1.0 - u) * theta) * inv_sin)[:, None]
        w1 = (np.sin(u * theta) * inv_sin)[:, None]
        v = a[far] * w0 + b[far] * w1
        out[far] = v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)
    return out.astype(np.float32)


def quat_mul(a, b):
    """Hamilton 四元数乘积 QuatMul(A, B)：先应用 B，再应用 A。"""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    ax, ay, az, aw = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    bx, by, bz, bw = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    return np.stack((
        aw * bx + bw * ax + ay * bz - az * by,
        aw * by + bw * ay + az * bx - ax * bz,
        aw * bz + bw * az + ax * by - ay * bx,
        aw * bw - (ax * bx + ay * by + az * bz),
    ), axis=-1).astype(np.float32)


def rotate_vec_by_quat(v, q):
    """用单位四元数 q=(x,y,z,w) 旋转向量 v=(...,3)，与 UE FQuat::RotateVector 一致。"""
    v = np.asarray(v, dtype=np.float64)
    q = np.asarray(q, dtype=np.float64)
    qxyz = q[..., :3]
    qw = q[..., 3:4]
    t = 2.0 * np.cross(qxyz, v)
    return (v + qw * t + np.cross(qxyz, t)).astype(np.float32)


def compose_motion_transform(
    sample,
    *,
    base_pos=(0.0, 0.0, 0.0),
    base_rot=IDENTITY_QUATERNION,
    base_scale=(1.0, 1.0, 1.0),
    play_rate=1.0,
    amplitude=1.0,
    space_mode='auto',
    instance_local_relative=False,
    clamped_out=False,
    sample_time=None,
    total_duration=None,
    loop=False,
):
    """按消费端契约将 SparseMotion 采样结果与实例 BaseTransform 组合。

    space_mode: 'auto' (遵循 sample['is_relative']) | 'absolute' | 'relative'
    clamped_out 或 (not loop 且 sample_time 超出 [0, total_duration]) 时将消费端速度与加速度归零。
    """
    bp = np.asarray(base_pos, dtype=np.float32).reshape(3)
    bq = normalize_quaternions(np.asarray(base_rot, dtype=np.float64).reshape(1, 4))[0]
    bs = np.asarray(base_scale, dtype=np.float32).reshape(3)
    pr = float(play_rate)
    amp = float(amplitude)

    mode = str(space_mode).strip().lower()
    if mode == 'auto':
        is_rel = bool(sample.get('is_relative', False))
    elif mode == 'absolute':
        is_rel = False
    elif mode == 'relative':
        is_rel = True
    else:
        raise ValueError(f'Unknown space_mode: {space_mode!r}')

    if not sample.get('active', False):
        return dict(
            active=False,
            is_relative=is_rel,
            pos=bp.copy(),
            rot=bq.copy(),
            scale=np.zeros(3, dtype=np.float32),
            vel=np.zeros(3, dtype=np.float32),
            acc=np.zeros(3, dtype=np.float32),
            custom=np.zeros(4, dtype=np.float32),
        )

    is_clamped = bool(clamped_out)
    if (not is_clamped) and (not loop) and sample_time is not None and total_duration is not None:
        st_f = float(np.float32(sample_time))
        td_f = float(np.float32(max(float(total_duration), 1e-6)))
        is_clamped = (st_f < 0.0) or (st_f > td_f)

    p = np.asarray(sample['pos'], dtype=np.float32)
    q = np.asarray(sample['rot'], dtype=np.float32)
    s = np.asarray(sample['scale'], dtype=np.float32)
    if is_clamped:
        vel = np.zeros(3, dtype=np.float32)
        acc = np.zeros(3, dtype=np.float32)
    else:
        vel = np.asarray(sample['vel'], dtype=np.float32) * np.float32(pr)
        acc = np.asarray(sample['acc'], dtype=np.float32) * np.float32(pr * pr)

    final_scale = (bs * s).astype(np.float32)
    if not is_rel:
        final_pos = p.copy()
        final_rot = q.copy()
        final_vel = vel
        final_acc = acc
    elif instance_local_relative:
        final_pos = (bp + rotate_vec_by_quat(p * np.float32(amp), bq)).astype(np.float32)
        final_rot = quat_mul(bq, q)
        final_vel = rotate_vec_by_quat(vel * np.float32(amp), bq)
        final_acc = rotate_vec_by_quat(acc * np.float32(amp), bq)
    else:
        final_pos = (bp + p * np.float32(amp)).astype(np.float32)
        final_rot = quat_mul(q, bq)
        final_vel = (vel * np.float32(amp)).astype(np.float32)
        final_acc = (acc * np.float32(amp)).astype(np.float32)

    return dict(
        active=True,
        is_relative=is_rel,
        pos=final_pos,
        rot=final_rot,
        scale=final_scale,
        vel=final_vel,
        acc=final_acc,
        custom=np.asarray(sample['custom'], dtype=np.float32).copy(),
    )


def _map_times_to_layer_f32(times, total_duration, chunk_duration, active_layers, *, loop=False):
    """与参考 HLSL / CPU sample_layers() 1:1 比特一致的 FP32 时间→层映射。

    返回 (layer_idx: ndarray[int64], local_time: ndarray[float32], layer_duration: ndarray[float32], play_time: ndarray[float32])。
    """
    td = np.float32(max(float(total_duration), 1e-6))
    cd = np.float32(max(float(chunk_duration), 1e-6))
    n_layers = int(active_layers)
    t_arr = np.asarray(times, dtype=np.float32)

    if loop:
        q = np.floor(t_arr / td).astype(np.float32)
        pt = (t_arr - q * td).astype(np.float32)
        pt = np.where((pt >= td) | (pt < np.float32(0.0)), np.float32(0.0), pt).astype(np.float32)
    else:
        pt = np.clip(t_arr, np.float32(0.0), td).astype(np.float32)

    li = np.clip(np.floor(pt / cd).astype(np.int64), 0, n_layers - 1)
    next_start = (li + 1).astype(np.float32) * cd
    li = np.where((li + 1 < n_layers) & (pt >= next_start), li + 1, li)
    cur_start = li.astype(np.float32) * cd
    li = np.where((li > 0) & (pt < cur_start), li - 1, li)

    l_start = li.astype(np.float32) * cd
    l_end = np.where(li + 1 == n_layers, td, (li + 1).astype(np.float32) * cd).astype(np.float32)
    l_dur = np.maximum((l_end - l_start).astype(np.float32), np.float32(1e-6)).astype(np.float32)
    u = np.clip(((pt - l_start).astype(np.float32) / l_dur).astype(np.float32), np.float32(0.0), np.float32(1.0)).astype(np.float32)
    return li, u, l_dur, pt


def _layer_local_time_f32(times, t0, t1):
    """按与 HLSL/sample_layers 相同的 FP32 舍入顺序计算单层局部归一化时间 u ∈ [0, 1]。"""
    t32 = np.asarray(times, dtype=np.float32)
    s32 = np.float32(t0)
    e32 = np.float32(t1)
    d32 = np.float32(max(float(e32 - s32), 1e-6))
    return np.clip(((t32 - s32).astype(np.float32) / d32).astype(np.float32), np.float32(0.0), np.float32(1.0)).astype(np.float32)


def _load_layer_texel(layer_img, addr):
    h, w, _ = layer_img.shape
    mask = w - 1
    shift = w.bit_length() - 1
    x = addr & mask
    y = addr >> shift
    if y >= h:
        raise IndexError(f'Address {addr} out of bounds for layer {w}x{h}')
    return layer_img[y, x]


def sample_layers(layers, motion_id, time, *, loop=False):
    """用与参考 HLSL 1:1 相同的 float32 逻辑对打包好的层数据采样（兼容 list[ndarray] 或 4D ndarray）。"""
    layer_count = len(layers)
    out = dict(
        active=False,
        is_relative=False,
        pos=np.zeros(3, dtype=np.float32),
        rot=_IDENTITY_Q.copy(),
        scale=_UNIT_SCALE.copy(),
        vel=np.zeros(3, dtype=np.float32),
        acc=np.zeros(3, dtype=np.float32),
        custom=np.zeros(4, dtype=np.float32),
        layer=0,
        local_time=0.0,
    )
    if layer_count == 0:
        return out

    header = layers[0][0, 0]
    total_duration = np.float32(max(float(header[0]), 1e-6))
    chunk_duration = np.float32(max(float(header[1]), 1e-6))
    motion_count = int(np.uint32(header[2]))
    version, raw_active_layers, is_relative, _ = unpack_header_flags(header[3])
    out['is_relative'] = is_relative
    if version != VERSION_NUMBER or raw_active_layers == 0 or raw_active_layers > layer_count:
        return out

    mid = int(motion_id)
    if mid < 0 or mid >= motion_count:
        return out

    active_layers = raw_active_layers
    li_arr, u_arr, dur_arr, _ = _map_times_to_layer_f32(
        np.array([time], dtype=np.float32),
        total_duration, chunk_duration, active_layers, loop=loop,
    )
    layer_idx = int(li_arr[0])
    local_time = np.float32(u_arr[0])
    layer_duration = np.float32(dur_arr[0])
    out['layer'] = layer_idx
    out['local_time'] = float(local_time)

    layer_img = layers[layer_idx]
    meta_raw = _load_layer_texel(layer_img, 1 + mid)
    packed_lens = int(np.uint32(meta_raw[3]))
    if packed_lens == 0:
        return out

    pos_addr = int(np.uint32(abs(float(meta_raw[0]))))
    rs_addr = int(np.uint32(abs(float(meta_raw[1]))))
    custom_step = float(meta_raw[2]) < 0.0
    custom_addr = int(np.uint32(abs(float(meta_raw[2]))))
    pos_len = packed_lens & 0xFF
    rs_len = (packed_lens >> 8) & 0xFF
    custom_len = (packed_lens >> 16) & 0xFF

    # 4. Position + 双 12-bit Lifetime
    if pos_len == 0:
        out['active'] = True
    elif pos_len == 1:
        p0_tex = _load_layer_texel(layer_img, pos_addr)
        start_tick, end_tick = unpack_lifetime(p0_tex[3])
        tick = int(_alpha_to_tick_f32(local_time))
        if tick < start_tick or tick >= end_tick:
            return out
        out['active'] = True
        out['pos'] = p0_tex[:3].astype(np.float32).copy()
    else:
        seg_count = (pos_len - 1) >> 1
        frame = np.float32(local_time * np.float32(seg_count))
        seg_i = min(int(math.floor(float(frame))), seg_count - 1)
        alpha = np.float32(max(0.0, min(1.0, float(frame - np.float32(seg_i)))))

        p0_tex = _load_layer_texel(layer_img, pos_addr + seg_i * 2)
        start_tick, end_tick = unpack_lifetime(p0_tex[3])
        tick = int(_alpha_to_tick_f32(alpha))
        if tick < start_tick or tick >= end_tick:
            return out

        out['active'] = True
        pv_tex = _load_layer_texel(layer_img, pos_addr + seg_i * 2 + 1)
        p1_tex = _load_layer_texel(layer_img, pos_addr + seg_i * 2 + 2)

        active_start = np.float32(np.float32(start_tick) / np.float32(LIFE_MAX_TICK))
        active_end = np.float32(np.float32(min(end_tick, LIFE_MAX_TICK)) / np.float32(LIFE_MAX_TICK))
        active_span = np.float32(active_end - active_start)
        if float(active_span) <= 1e-6:
            out['pos'] = (p1_tex[:3] if start_tick >= LIFE_MAX_TICK else p0_tex[:3]).astype(np.float32).copy()
        else:
            v0, v1 = unpack_half4_pair(pv_tex)
            vel0 = v0[:3] * v0[3]
            vel1 = v1[:3] * v1[3]
            active_alpha = np.float32(max(0.0, min(1.0, float((alpha - active_start) / active_span))))
            active_dt = np.float32((layer_duration / np.float32(seg_count)) * active_span)
            pos, vel, acc = eval_hermite(p0_tex[:3], p1_tex[:3], vel0, vel1, active_dt, active_alpha)
            out['pos'] = pos
            out['vel'] = vel
            out['acc'] = acc

    # 5. RotationScale (统一 BRT v4 格式)
    if rs_len == 1:
        rs0 = _load_layer_texel(layer_img, rs_addr)
        q0, s0 = unpack_rotation_scale(rs0)
        out['rot'] = q0
        out['scale'] = s0
    elif rs_len >= 2:
        rs_seg = rs_len - 1
        rs_frame = np.float32(local_time * np.float32(rs_seg))
        rs_i = min(int(math.floor(float(rs_frame))), rs_seg - 1)
        rs_alpha = np.float32(max(0.0, min(1.0, float(rs_frame - np.float32(rs_i)))))
        rs0 = _load_layer_texel(layer_img, rs_addr + rs_i)
        rs1 = _load_layer_texel(layer_img, rs_addr + rs_i + 1)
        q0, s0 = unpack_rotation_scale(rs0)
        q1, s1 = unpack_rotation_scale(rs1)
        out['rot'] = quat_slerp(q0, q1, float(rs_alpha))
        out['scale'] = (s0 * (np.float32(1.0) - rs_alpha) + s1 * rs_alpha).astype(np.float32)

    # 6. Custom (0=无, 1=常量, N>=2 线性/阶跃)
    if custom_len == 1:
        out['custom'] = _load_layer_texel(layer_img, custom_addr).astype(np.float32).copy()
    elif custom_len >= 2:
        if custom_step:
            ci = int(_step_index_f32(local_time, custom_len))
            out['custom'] = _load_layer_texel(layer_img, custom_addr + ci).astype(np.float32).copy()
        else:
            c_seg = custom_len - 1
            c_frame = np.float32(local_time * np.float32(c_seg))
            ci = min(int(math.floor(float(c_frame))), c_seg - 1)
            c_alpha = np.float32(max(0.0, min(1.0, float(c_frame - np.float32(ci)))))
            c0 = _load_layer_texel(layer_img, custom_addr + ci)
            c1 = _load_layer_texel(layer_img, custom_addr + ci + 1)
            out['custom'] = (c0 * (np.float32(1.0) - c_alpha) + c1 * c_alpha).astype(np.float32)

    return out


# ---------------------------------------------------------------------------
# 单层轨道数据结构（三轨独立去重）
# ---------------------------------------------------------------------------

def _empty_pixels():
    return np.zeros((0, 4), dtype=np.float32)


def _normalize_scale3(scale, count=None):
    """规范化缩放输入为 (3,) 或 (count, 3) float64，允许 >= 0 且 <= 65535。"""
    arr = np.asarray(scale, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        raise ValueError('scale contains non-finite values')
    if arr.ndim == 0:
        v = float(arr)
        out = np.array([v, v, v], dtype=np.float64)
        out = np.broadcast_to(out, (count, 3)).copy() if count is not None else out
    elif arr.ndim == 1:
        if len(arr) == 3 and (count is None or count != 3):
            out = np.broadcast_to(arr, (count, 3)).copy() if count is not None else arr.copy()
        elif count is not None and len(arr) == count:
            if len(arr) == 3:
                # 长度为 3 且与 count 相等时优先视作 (sx, sy, sz) 常量（逐帧标量请传 (F, 1)）
                out = np.broadcast_to(arr, (count, 3)).copy()
            else:
                out = np.repeat(arr[:, None], 3, axis=1)
        elif len(arr) == 3:
            out = np.broadcast_to(arr, (count, 3)).copy() if count is not None else arr.copy()
        else:
            raise ValueError(f'Unsupported 1D scale shape {arr.shape} (expected scalar, (3,), or (F,))')
    elif arr.ndim == 2:
        if arr.shape[1] == 3:
            out = arr.copy()
        elif arr.shape[1] == 1:
            out = np.repeat(arr, 3, axis=1)
        else:
            raise ValueError(f'Unsupported 2D scale shape {arr.shape} (expected (F, 3) or (F, 1))')
        if count is not None and len(out) != count:
            if len(out) == 1:
                out = np.broadcast_to(out, (count, 3)).copy()
            else:
                raise ValueError(f'scale length {len(out)} does not match frame count {count}')
    else:
        raise ValueError(f'Unsupported scale shape {arr.shape}')

    if np.any(out < 0.0) or np.any(out > MAX_PACKED_SCALE):
        raise ValueError(f'scale values must be in [0, {int(MAX_PACKED_SCALE)}]')
    return out


def _make_static_pos_tex(pos, start_tick=0, end_tick=LIFE_CLOSED_END):
    p = clear_neg_zero(np.asarray(pos, dtype=np.float32).reshape(3))
    out = np.empty((1, 4), dtype=np.float32)
    out[0, :3] = p
    out[0, 3] = pack_lifetime(start_tick, end_tick)
    return out


_SHARED_ZERO_POS = _make_static_pos_tex((0.0, 0.0, 0.0), 0, LIFE_CLOSED_END)


@dataclass
class LayerTrack:
    """单个轨道组在单层内的已编码三轨像素（支持无损读写、零位移快路径与三轨独立去重）。"""
    pos: np.ndarray
    rs: np.ndarray
    custom: np.ndarray
    custom_step: bool = False

    def __post_init__(self):
        self.pos = clear_neg_zero(np.ascontiguousarray(self.pos, dtype=np.float32).reshape(-1, 4))
        self.rs = clear_neg_zero(np.ascontiguousarray(self.rs, dtype=np.float32).reshape(-1, 4))
        self.custom = clear_neg_zero(np.ascontiguousarray(self.custom, dtype=np.float32).reshape(-1, 4))
        self.custom_step = bool(self.custom_step) if len(self.custom) >= 2 else False

        np_len = len(self.pos)
        if np_len not in (0, 1) and (np_len < 3 or (np_len % 2) == 0):
            raise ValueError(f'Invalid position pixel count {np_len}: must be 0, 1, or odd >= 3')
        if np_len > MAX_TRACK_LEN:
            raise ValueError(f'Position pixel count {np_len} exceeds {MAX_TRACK_LEN}')
        if len(self.rs) > MAX_TRACK_LEN:
            raise ValueError(f'RS pixel count {len(self.rs)} exceeds {MAX_TRACK_LEN}')
        if len(self.custom) > MAX_TRACK_LEN:
            raise ValueError(f'Custom pixel count {len(self.custom)} exceeds {MAX_TRACK_LEN}')

    @classmethod
    def hidden(cls):
        return cls(_empty_pixels(), _empty_pixels(), _empty_pixels(), False)

    @classmethod
    def static(
        cls,
        pos=(0.0, 0.0, 0.0),
        *,
        rot=None,
        scale=(1.0, 1.0, 1.0),
        custom=None,
        custom_step=False,
        lifetime=(0, LIFE_CLOSED_END),
    ):
        p = np.asarray(pos, dtype=np.float32).reshape(3)
        if not np.all(np.isfinite(p)):
            raise ValueError('pos contains non-finite values')
        s = _normalize_scale3(scale).reshape(1, 3)
        st, et = int(lifetime[0]), int(lifetime[1])
        if st >= et:
            return cls.hidden()

        # RS 轨道：仅当非单位旋转或非单位缩放时写入
        if rot is None:
            q = np.array([IDENTITY_QUATERNION], dtype=np.float64)
        else:
            q = normalize_quaternions(np.asarray(rot, dtype=np.float64).reshape(1, 4)).astype(np.float64)
        is_id_rot = _quat_angle_deg_single(q[0], IDENTITY_QUATERNION) <= 1e-4
        is_unit_scale = bool(np.max(np.abs(s[0] - 1.0)) <= 1e-5)
        if is_id_rot and is_unit_scale:
            rs_tex = _empty_pixels()
        else:
            rs_tex = pack_rotation_scale(q, s, allow_zero_scale=True, canonicalize=True)

        if custom is None:
            custom_tex = _empty_pixels()
        else:
            custom_tex = np.asarray(custom, dtype=np.float32).reshape(-1, 4)
            if not np.all(np.isfinite(custom_tex)):
                raise ValueError('custom contains non-finite values')

        full_life = (st == 0 and et == LIFE_CLOSED_END)
        is_zero_pos = bool(np.all(p == 0.0))
        if full_life and is_zero_pos and (len(rs_tex) > 0 or len(custom_tex) > 0):
            # 零位移激活快路径：省去 Position Load
            pos_tex = _empty_pixels()
        else:
            pos_tex = _make_static_pos_tex(p, st, et)

        return cls(pos_tex, rs_tex, custom_tex, custom_step=bool(custom_step))

    @classmethod
    def from_keyframes(
        cls,
        positions,
        vel_leave=None,
        vel_arrive=None,
        *,
        lifetimes=None,
        rotations=None,
        scales=None,
        custom=None,
        custom_step=False,
    ):
        """从显式关键帧与双切线速度直接组装单层轨道（零拟合损耗）。"""
        pos = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
        if not np.all(np.isfinite(pos)):
            raise ValueError('positions contains non-finite values')
        m = len(pos) - 1
        if m < 0:
            return cls.hidden()
        if m > MAX_POS_SEGMENTS:
            raise ValueError(f'Position segment count {m} exceeds {MAX_POS_SEGMENTS}')

        if m == 0:
            st, et = (0, LIFE_CLOSED_END) if lifetimes is None else (int(lifetimes[0][0]), int(lifetimes[0][1]))
            if st >= et:
                return cls.hidden()
            p_tex = _make_static_pos_tex(pos[0], st, et)
        else:
            if vel_leave is None or vel_arrive is None:
                raise ValueError('vel_leave and vel_arrive are required when len(positions) >= 2')
            vl = np.asarray(vel_leave, dtype=np.float64).reshape(m, 3)
            va = np.asarray(vel_arrive, dtype=np.float64).reshape(m, 3)
            v0_h = encode_velocity(vl)
            v1_h = encode_velocity(va)
            v_tex = pack_half4_pair(v0_h, v1_h)

            if lifetimes is None:
                life_arr = np.full(m + 1, np.float32(LIFE_FULL), dtype=np.float32)
            else:
                if len(lifetimes) == m:
                    life_arr = np.array([pack_lifetime(a, b) for a, b in lifetimes] + [np.float32(LIFE_FULL)], dtype=np.float32)
                elif len(lifetimes) == m + 1:
                    life_arr = np.array([pack_lifetime(a, b) for a, b in lifetimes], dtype=np.float32)
                else:
                    raise ValueError(f'lifetimes length must be {m} or {m + 1}, got {len(lifetimes)}')

            p_tex = np.empty((2 * m + 1, 4), dtype=np.float32)
            p_tex[0::2, :3] = clear_neg_zero(pos)
            p_tex[0::2, 3] = life_arr
            p_tex[1::2] = v_tex

        if rotations is None and scales is None:
            rs_tex = _empty_pixels()
        else:
            if rotations is not None and scales is not None:
                q_arr = np.asarray(rotations, dtype=np.float64).reshape(-1, 4)
                s_arr = _normalize_scale3(scales, count=len(q_arr))
            elif rotations is not None:
                q_arr = np.asarray(rotations, dtype=np.float64).reshape(-1, 4)
                s_arr = np.ones((len(q_arr), 3), dtype=np.float64)
            else:
                s_arr = _normalize_scale3(scales)
                if s_arr.ndim == 1:
                    s_arr = s_arr.reshape(1, 3)
                q_arr = np.broadcast_to(np.asarray(IDENTITY_QUATERNION, dtype=np.float64), (len(s_arr), 4))
            rs_tex = pack_rotation_scale(q_arr, s_arr, allow_zero_scale=True, canonicalize=True, sequence=True)

        if custom is None or len(custom) == 0:
            custom_tex = _empty_pixels()
        else:
            custom_tex = np.asarray(custom, dtype=np.float32).reshape(-1, 4)
            if not np.all(np.isfinite(custom_tex)):
                raise ValueError('custom contains non-finite values')

        return cls(p_tex, rs_tex, custom_tex, custom_step=bool(custom_step))

    def is_hidden(self):
        return len(self.pos) == 0 and len(self.rs) == 0 and len(self.custom) == 0

    def pos_key(self):
        return (len(self.pos), self.pos.tobytes()) if len(self.pos) else None

    def rs_key(self):
        return (len(self.rs), self.rs.tobytes()) if len(self.rs) else None

    def custom_key(self):
        # 故意不包含 custom_step：内容相同时线性与阶跃轨道可共享同一物理地址
        return (len(self.custom), self.custom.tobytes()) if len(self.custom) else None


# ---------------------------------------------------------------------------
# 自适应分段拟合（三轨独立 + 存活子区间 Hermite + 事件对齐候选 + 慢速防跳变）
# ---------------------------------------------------------------------------

def _quat_angle_deg_single(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if float(np.dot(a, b)) < 0.0:
        b = -b
    return math.degrees(4.0 * math.atan2(float(np.linalg.norm(a - b)), float(np.linalg.norm(a + b))))


def _quat_angle_deg_batch(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    sign = np.where(np.sum(a * b, axis=-1, keepdims=True) < 0.0, -1.0, 1.0)
    bs = b * sign
    return np.degrees(4.0 * np.arctan2(np.linalg.norm(a - bs, axis=-1), np.linalg.norm(a + bs, axis=-1)))


def _interp_vec(times, values, query_t):
    q = np.asarray(query_t, dtype=np.float64)
    out = np.empty((*q.shape, values.shape[1]), dtype=np.float64)
    for c in range(values.shape[1]):
        out[..., c] = np.interp(q, times, values[:, c])
    return out


def _interp_quats(times, quats, query_t):
    q_arr = np.asarray(query_t, dtype=np.float64)
    if len(times) == 1:
        return np.broadcast_to(quats[0], (len(q_arr), 4)).copy()
    idx = np.searchsorted(times, q_arr, side='right') - 1
    idx = np.clip(idx, 0, len(times) - 2)
    t0 = times[idx]
    t1 = times[idx + 1]
    span = t1 - t0
    u = np.where(span > 0.0, np.clip((q_arr - t0) / np.where(span > 0.0, span, 1.0), 0.0, 1.0), 0.0)
    u = np.where(q_arr <= times[0], 0.0, np.where(q_arr >= times[-1], 1.0, u))
    return _quat_slerp_batch(quats[idx], quats[idx + 1], u).astype(np.float64)


def _interp_alive(times, alive, query_t):
    q = np.asarray(query_t, dtype=np.float64)
    idx = np.searchsorted(times, q, side='right') - 1
    idx = np.clip(idx, 0, len(times) - 1)
    return alive[idx]


def _interp_step_vec(times, values, query_t):
    q = np.asarray(query_t, dtype=np.float64)
    idx = np.searchsorted(times, q, side='right') - 1
    idx = np.clip(idx, 0, len(times) - 1)
    return values[idx]


def _interp_in_run(t_run, val_run, query_t, *, v_run=None):
    """在单个连续存活区间 (t_run, val_run) 内插值/微外推，绝不跨越死亡间隙。"""
    q = np.asarray(query_t, dtype=np.float64)
    scalar = (q.ndim == 0)
    q1 = np.atleast_1d(q)
    d = val_run.shape[1]
    if len(t_run) == 1:
        out = np.broadcast_to(val_run[0], (len(q1), d)).copy()
        return out[0] if scalar else out

    out = _interp_vec(t_run, val_run, q1)
    # 仅使用本存活区间的首尾切线/斜率做小步外推，严禁借用其他生命周期的样本
    lo_mask = q1 < t_run[0]
    if np.any(lo_mask):
        if v_run is not None:
            slope = v_run[0]
        else:
            dt0 = float(t_run[1] - t_run[0])
            slope = (val_run[1] - val_run[0]) / dt0 if dt0 > 1e-9 else np.zeros(d, dtype=np.float64)
        out[lo_mask] = val_run[0] + (q1[lo_mask] - t_run[0])[:, None] * slope[None, :]

    hi_mask = q1 > t_run[-1]
    if np.any(hi_mask):
        if v_run is not None:
            slope = v_run[-1]
        else:
            dt1 = float(t_run[-1] - t_run[-2])
            slope = (val_run[-1] - val_run[-2]) / dt1 if dt1 > 1e-9 else np.zeros(d, dtype=np.float64)
        out[hi_mask] = val_run[-1] + (q1[hi_mask] - t_run[-1])[:, None] * slope[None, :]

    return out[0] if scalar else out


def _interp_vec_alive_isolated(times, values, alive, query_t):
    """按存活区间独立插值，确保合成层边界时不跨越死亡间隙混入其他生命周期坐标。"""
    q = np.atleast_1d(np.asarray(query_t, dtype=np.float64))
    if np.all(alive):
        return _interp_vec(times, values, q)
    runs = _find_alive_runs(alive)
    out = _interp_vec(times, values, q)
    idx_left = np.clip(np.searchsorted(times, q, side='right') - 1, 0, len(times) - 1)
    for k, qt in enumerate(q):
        il = int(idx_left[k])
        if alive[il]:
            for lo, hi in runs:
                if lo <= il <= hi:
                    out[k] = _interp_in_run(times[lo:hi + 1], values[lo:hi + 1], float(qt))
                    break
    return out


def _layer_samples(times, t0, t1, *, open_right=False):
    """仅合并在播放端真正舍入为同一 FP32 时间的边界样本。"""
    time32 = times.astype(np.float32, copy=False)
    start = time32.searchsorted(np.float32(t0))
    stop = time32.searchsorted(np.float32(t1), side='left' if open_right else 'right')
    indices = slice(start, stop)
    local = times[indices].copy()
    need_head = not len(local) or time32[start] != np.float32(t0)
    need_tail = not open_right and (not len(local) or time32[stop - 1] != np.float32(t1))
    if not need_head:
        local[0] = t0
    if not open_right and not need_tail:
        local[-1] = t1
    return indices, local, need_head, need_tail


def _extract_layer_slice(times, arr_dict, alive, t0, t1, *, step_keys=(), open_right_step=False):
    """按播放时间切层。只为缺失端点插值，隐藏占位值不能参与存活段的合成。"""
    indices, t_sub, head, tail = _layer_samples(times, t0, t1, open_right=open_right_step)
    a_sub = alive[indices].copy()
    out = {k: v[indices] for k, v in arr_dict.items()}
    if not (head or tail):
        return t_sub, out, a_sub

    edges = np.array(([t0] if head else []) + ([t1] if tail else []))
    left = np.clip(np.searchsorted(times, edges, side='right') - 1, 0, len(times) - 1)
    right = np.minimum(left + 1, len(times) - 1)
    hold = alive[left] & ~alive[right]

    def with_edges(values, boundary):
        return np.concatenate((boundary[:int(head)], values, boundary[int(head):]))

    for k, v in arr_dict.items():
        if k == 'quats':
            boundary = _interp_quats(times, v, edges)
        elif k in step_keys:
            boundary = v[left]
        elif k == 'vel_pair':
            boundary = np.stack([_interp_vec_alive_isolated(times, side, alive, edges)
                                 for side in (v[:, 0], v[:, 1])], axis=1)
        elif k in ('pos', 'vel'):
            boundary = _interp_vec_alive_isolated(times, v, alive, edges)
        else:
            boundary = _interp_vec(times, v, edges)
        if k in ('quats', 'scales', 'custom') and np.any(hold):
            boundary[hold] = v[left[hold]]
        out[k] = with_edges(out[k], boundary)
    return with_edges(t_sub, edges), out, with_edges(a_sub, alive[left])


def _extend_across_dead(values, alive):
    """将隐藏期占位数据平滑外延自最近存活样本，防止死亡期脏值干扰 RS/Custom 分段拟合。"""
    if np.all(alive) or not np.any(alive):
        return values
    out = values.copy()
    alive_idx = np.flatnonzero(alive)
    first = alive_idx[0]
    out[:first] = out[first]
    last_good = first
    for i in range(first + 1, len(alive)):
        if alive[i]:
            last_good = i
        else:
            out[i] = out[last_good]
    return out


def _find_alive_runs(alive_mask):
    """返回连续存活区间列表 [(lo_idx, hi_idx_inclusive), ...]。"""
    a = np.asarray(alive_mask, dtype=bool)
    if not np.any(a):
        return []
    padded = np.concatenate(([False], a, [False]))
    diff = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1) - 1
    return list(zip(starts.tolist(), ends.tolist()))


def _quantize_interval_ticks(t_seg, a_seg, s0, s1, *, is_last_seg, alphas_f32=None):
    """在区间 [s0, s1] 内将存活掩码量化为 (start_tick, end_tick, lost_events, max_time_err)。

    严格与 GPU tick = min(floor(alpha * 4094 + BOUNDARY_EPS), 4094) 对齐，
    确保所有离散采样帧的显隐状态尽可能 100% 匹配，且非空事件永不量化丢失。
    """
    seg_dur = max(float(s1 - s0), 1e-6)
    runs = _find_alive_runs(a_seg)
    if not runs:
        return 0, 0, 0, 0.0

    lost_events = max(0, len(runs) - 1)
    # 多脉冲时优先保留跨度最长的主脉冲（候选择优会优先找 lost_events==0 的更高分段）
    lo, hi = max(runs, key=lambda r: (t_seg[r[1]] - t_seg[r[0]], r[1] - r[0]))
    if alphas_f32 is not None:
        alphas = np.asarray(alphas_f32, dtype=np.float32)
    else:
        alphas = np.clip((t_seg - s0) / seg_dur, 0.0, 1.0).astype(np.float32)
    ticks = _alpha_to_tick_f32(alphas)

    # Start tick
    if lo == 0 and a_seg[0]:
        start_tick = 0
        start_err = 0.0
    else:
        t_first = float(alphas[lo])
        tk_first = int(ticks[lo])
        tk_prev = int(ticks[lo - 1]) if lo > 0 else -1
        # start_tick 必须 <= tk_first 且 > tk_prev，确保 lo 帧存活且 lo-1 帧隐藏
        if tk_first > tk_prev:
            ideal = int(round(t_first * LIFE_MAX_TICK))
            start_tick = max(tk_prev + 1, min(tk_first, ideal))
        else:
            start_tick = tk_first
        start_tick = max(0, min(LIFE_MAX_TICK, start_tick))
        start_err = abs((start_tick / LIFE_MAX_TICK) - t_first) * seg_dur

    # End tick
    at_end_alive = (hi == len(a_seg) - 1) and a_seg[-1]
    if at_end_alive:
        end_tick = LIFE_CLOSED_END
        end_err = 0.0
    else:
        tk_last = int(ticks[hi])
        if hi + 1 < len(a_seg):
            t_dead = float(alphas[hi + 1])
            tk_dead = int(ticks[hi + 1])
            if tk_dead > tk_last:
                ideal_e = int(round(t_dead * LIFE_MAX_TICK))
                end_tick = max(tk_last + 1, min(tk_dead, ideal_e))
            else:
                end_tick = min(LIFE_CLOSED_END, tk_last + 1)
            end_err = abs((min(end_tick, LIFE_MAX_TICK) / LIFE_MAX_TICK) - t_dead) * seg_dur
        else:
            end_tick = min(LIFE_CLOSED_END, tk_last + 1)
            end_err = 0.0

    # 末帧非闭区间保护：若本段末样本死亡且落在 tick=4094 边界，确保 end_tick <= 4094
    if not a_seg[-1] and (is_last_seg or int(ticks[-1]) >= LIFE_MAX_TICK):
        end_tick = min(end_tick, LIFE_MAX_TICK)
        if end_tick <= start_tick:
            start_tick = max(0, end_tick - 1)

    if end_tick <= start_tick:
        end_tick = min(LIFE_CLOSED_END, start_tick + 1)
    return int(start_tick), int(end_tick), int(lost_events), max(start_err, end_err)


def _event_aligned_candidates(base_cands, max_seg, t_sub, p_sub, a_sub, t0, t1, *, v_sub=None, vp_sub=None):
    """基于基础候选序列 + 输入突变/显隐/显式速度拐点时间戳动态补充对齐分段数。"""
    max_s = max(1, int(max_seg))
    cands = {m for m in base_cands if m <= max_s}
    cands.add(max_s)

    layer_dur = max(float(t1 - t0), 1e-6)
    event_us = []

    # 1. 显隐跳变时刻
    if len(a_sub) >= 2:
        tr = np.flatnonzero(a_sub[:-1] != a_sub[1:])
        for idx in tr[:8]:
            u = (0.5 * (t_sub[idx] + t_sub[idx + 1]) - t0) / layer_dur
            if 0.01 < u < 0.99:
                event_us.append(float(u))
            u_next = (t_sub[idx + 1] - t0) / layer_dur
            if 0.01 < u_next < 0.99:
                event_us.append(float(u_next))

    # 2. 速度尖锐拐点（反弹/碰撞）
    if p_sub is not None and len(t_sub) >= 4:
        dt = np.diff(t_sub)
        valid = (dt > 1e-7) & a_sub[:-1] & a_sub[1:]
        if np.sum(valid) >= 3:
            vel = np.zeros((len(dt), 3), dtype=np.float64)
            vel[valid] = np.diff(p_sub, axis=0)[valid] / dt[valid, None]
            both = valid[:-1] & valid[1:]
            if np.any(both):
                dv = np.zeros(len(both), dtype=np.float64)
                dv[both] = np.linalg.norm(vel[1:][both] - vel[:-1][both], axis=-1)
                med = float(np.median(dv[both]))
                thresh = max(30.0, 4.0 * med)
                peaks = np.flatnonzero(dv > thresh)
                if len(peaks):
                    top_p = peaks[np.argsort(dv[peaks])[::-1][:4]]
                    for idx in top_p:
                        u = (t_sub[idx + 1] - t0) / layer_dur
                        if 0.01 < u < 0.99:
                            event_us.append(float(u))

    # 3. 显式传入速度的内部关键帧 / 碰撞双切线突变点
    if vp_sub is not None and len(t_sub) >= 2:
        disc = np.linalg.norm(vp_sub[:, 0, :] - vp_sub[:, 1, :], axis=-1)
        for idx in np.flatnonzero(disc > 1.0)[:8]:
            u = (t_sub[idx] - t0) / layer_dur
            if 0.01 < u < 0.99:
                event_us.append(float(u))
    if v_sub is not None and len(t_sub) >= 3:
        if len(t_sub) <= 16:
            for ti in t_sub[1:-1]:
                u = (ti - t0) / layer_dur
                if 0.01 < u < 0.99:
                    event_us.append(float(u))
        else:
            dv = np.linalg.norm(np.diff(v_sub, axis=0), axis=-1)
            med = float(np.median(dv))
            for idx in np.flatnonzero(dv > max(30.0, 4.0 * med))[:6]:
                u = (t_sub[idx + 1] - t0) / layer_dur
                if 0.01 < u < 0.99:
                    event_us.append(float(u))

    scan_limit = min(max_s, 60)
    for u in event_us:
        added = 0
        for d in range(2, scan_limit + 1):
            if abs(u * d - round(u * d)) <= 2e-3:
                cands.add(d)
                added += 1
                if added >= 2:
                    break
    return tuple(sorted(cands))


def _fit_hermite_segment(t_fit, p_fit, s0, s1, p0, p1, v0_hint=None, v1_hint=None):
    """对区间 [s0, s1] 求解出射/入射速度 (vel0, vel1) cm/s。

    若显式提供了 (v0_hint, v1_hint)，直接尊重显式切线约束；否则闭式最小二乘拟合。
    """
    if v0_hint is not None and v1_hint is not None:
        return np.asarray(v0_hint, dtype=np.float64), np.asarray(v1_hint, dtype=np.float64)

    dt = max(float(s1 - s0), 1e-6)
    mask = (t_fit > s0 + 1e-9) & (t_fit < s1 - 1e-9)
    t_in = t_fit[mask]
    p_in = p_fit[mask]

    if len(t_in) >= 2:
        u = (t_in - s0) / dt
        u2 = u * u
        u3 = u2 * u
        h00 = 2.0 * u3 - 3.0 * u2 + 1.0
        h01 = -2.0 * u3 + 3.0 * u2
        h10 = u3 - 2.0 * u2 + u
        h11 = u3 - u2
        res = p_in - h00[:, None] * p0 - h01[:, None] * p1

        a = float(np.dot(h10, h10))
        b = float(np.dot(h10, h11))
        c = float(np.dot(h11, h11))
        det = a * c - b * b
        trace = a + c
        if det > 1e-12 and (trace * trace) <= 1e6 * det:
            rhs0 = h10 @ res
            rhs1 = h11 @ res
            m0 = (c * rhs0 - b * rhs1) / det
            m1 = (-b * rhs0 + a * rhs1) / det
            return m0 / dt, m1 / dt

    if len(t_in) == 1:
        u = float((t_in[0] - s0) / dt)
        if 0.05 < u < 0.95:
            d = p1 - p0
            half_acc = ((p_in[0] - p0) - u * d) / (u * (u - 1.0))
            m0 = d - half_acc
            m1 = d + half_acc
            return m0 / dt, m1 / dt

    chord = (p1 - p0) / dt
    return chord, chord


def _fit_position_layer(
    times,
    positions,
    alive,
    velocities,
    t0,
    t1,
    *,
    pos_tol=DEFAULT_POS_TOL,
    static_pos_tol=DEFAULT_STATIC_POS_TOL,
    max_segments=DEFAULT_MAX_SEGMENTS,
    is_last_layer=True,
):
    """拟合单层 [t0, t1] 的 Position + 双 12-bit 生命周期轨道。

    - 按独立存活区间（run）隔离位置/速度插值，绝不跨死亡间隙受下一次重生坐标污染。
    - 校验与分段归属使用与 GPU/CPU sample_layers() 1:1 相同的 FP32 时间映射。
    返回 (pos_pixels, all_dead, diag_dict)。
    """
    layer_dur = max(float(np.float32(t1) - np.float32(t0)), 1e-6)
    arr_dict = {'pos': positions}
    if velocities is not None:
        arr_dict['vel_pair' if velocities.ndim == 3 else 'vel'] = velocities
    t_sub, sub, a_sub = _extract_layer_slice(times, arr_dict, alive, t0, t1)
    p_sub = sub['pos']
    v_sub = sub.get('vel')
    vp_sub = sub.get('vel_pair')

    empty_diag = dict(
        pos_err=0.0, pos_sq_sum=0.0, pos_count=0, pos_exceeded=False,
        worst_time=t0, segments=0,
        alive_time_err=0.0, lost_events=0, alive_mismatches=0, knot_conflicts=0,
    )

    # 非末层的右边界样本 t1 在运行时路由至 layer+1：仅用于曲线连续端，不制造虚假本层显隐事件
    if (not is_last_layer) and len(t_sub) >= 2 and np.float32(t_sub[-1]) >= np.float32(t1):
        eval_mask = np.ones(len(t_sub), dtype=bool)
        eval_mask[-1] = False
        if (not a_sub[-2]) and a_sub[-1]:
            a_sub = a_sub.copy()
            a_sub[-1] = False
    else:
        eval_mask = np.ones(len(t_sub), dtype=bool)

    if not np.any(a_sub):
        return _empty_pixels(), True, empty_diag

    u_sub_f32 = _layer_local_time_f32(t_sub, t0, t1)
    runs = _find_alive_runs(a_sub)
    has_explicit_vel = (v_sub is not None) or (vp_sub is not None)

    # 1. 静态压缩检查（仅当 <= 1 个存活区间，且同时满足内部容差 + 严格首尾端点连续性 + 显式速度静止检查）
    if len(runs) == 1:
        alive_p = p_sub[a_sub]
        p_ref = alive_p[0]
        diffs = np.linalg.norm(alive_p - p_ref, axis=-1)
        pos_span = float(np.max(diffs))
        end_drift = float(np.linalg.norm(alive_p[-1] - p_ref))
        vel_static_ok = True
        if v_sub is not None:
            max_v = float(np.max(np.linalg.norm(v_sub[a_sub], axis=-1)))
            vel_static_ok = (max_v * layer_dur) <= static_pos_tol
        elif vp_sub is not None:
            max_v = float(np.max(np.linalg.norm(vp_sub[a_sub], axis=-1)))
            vel_static_ok = (max_v * layer_dur) <= static_pos_tol

        if pos_span <= pos_tol and end_drift <= static_pos_tol and vel_static_ok:
            st, et, lost_ev, life_err = _quantize_interval_ticks(
                t_sub, a_sub, t0, t1, is_last_seg=True, alphas_f32=u_sub_f32,
            )
            ticks = _alpha_to_tick_f32(u_sub_f32)
            pred_a = (ticks >= st) & (ticks < et)
            if np.array_equal(pred_a[eval_mask], a_sub[eval_mask]) and lost_ev == 0:
                p_tex = _make_static_pos_tex(p_ref, st, et)
                pred_err = np.linalg.norm(p_tex[0, :3].astype(np.float64) - alive_p, axis=-1)
                max_err = float(np.max(pred_err))
                worst_idx = int(np.argmax(pred_err))
                diag = dict(
                    pos_err=max_err,
                    pos_sq_sum=float(np.sum(pred_err * pred_err)),
                    pos_count=int(len(pred_err)),
                    pos_exceeded=(max_err > pos_tol),
                    worst_time=float(t_sub[a_sub][worst_idx]),
                    segments=0,
                    alive_time_err=float(life_err),
                    lost_events=0,
                    alive_mismatches=0,
                    knot_conflicts=0,
                )
                return p_tex, False, diag

    # 2. 动态 Hermite 候选自适应拟合（事件对齐候选 + 存活区间独立插值 + 共享节点冲突隔离）
    max_m = max(1, min(int(max_segments), MAX_POS_SEGMENTS))
    cands = _event_aligned_candidates(
        _DEFAULT_POS_CANDIDATES, max_m, t_sub, p_sub, a_sub, t0, t1,
        v_sub=v_sub, vp_sub=vp_sub,
    )

    # 预构建每个连续存活区间的切片，避免段循环中重复切片
    run_slices = []
    for r_lo, r_hi in runs:
        t_r = t_sub[r_lo:r_hi + 1]
        p_r = p_sub[r_lo:r_hi + 1]
        v_r = None if v_sub is None else v_sub[r_lo:r_hi + 1]
        vp_r = None if vp_sub is None else vp_sub[r_lo:r_hi + 1]
        run_slices.append((r_lo, r_hi, t_r, p_r, v_r, vp_r))

    best_key = None
    best_result = None

    for m in cands:
        knots = np.linspace(t0, t1, m + 1)
        seg_dur = layer_dur / float(m)

        # 按与 GPU/CPU sample_layers 完全一致的 FP32 分段归属与局部 Alpha
        frame_f32 = (u_sub_f32 * np.float32(m)).astype(np.float32)
        seg_owner = np.minimum(np.floor(frame_f32).astype(np.int64), m - 1)
        alpha_sub_f32 = np.clip(frame_f32 - seg_owner.astype(np.float32), np.float32(0.0), np.float32(1.0)).astype(np.float32)

        starts = np.zeros(m, dtype=np.int64)
        ends = np.zeros(m, dtype=np.int64)
        seg_active = np.zeros(m, dtype=bool)
        seg_p_start = np.zeros((m, 3), dtype=np.float64)
        seg_p_end = np.zeros((m, 3), dtype=np.float64)
        seg_t_act0 = np.zeros(m, dtype=np.float64)
        seg_t_act1 = np.zeros(m, dtype=np.float64)
        seg_run_idx = [-1] * m

        total_lost_events = 0
        max_life_err = 0.0

        for i in range(m):
            s0, s1 = knots[i], knots[i + 1]
            # 优先使用实际路由到本段的样本及其精确 FP32 alpha，确保 tick 量化与回读 1:1 一致
            own = np.flatnonzero(seg_owner == i)
            if len(own) >= 2:
                ti = t_sub[own]
                ai = a_sub[own]
                al_i = alpha_sub_f32[own]
                # 仅在首端未触及 s0 且需要跨段衔接时补充 s0；严禁覆盖已由 FP32 路由到本段的边界样本
                if float(al_i[0]) > 1e-4:
                    ti = np.concatenate(([s0], ti))
                    ai = np.concatenate((_interp_alive(times, alive, [s0]), ai))
                    al_i = np.concatenate((np.array([0.0], dtype=np.float32), al_i))
                if i < m - 1 and float(al_i[-1]) < 1.0 - 1e-4:
                    # 非末段右端点若无落在 1.0 附近的样本，查看 s1 的显隐仅用于决定是否保持全闭区间
                    a_right = _interp_alive(times, alive, [s1])
                    if bool(ai[-1]) and bool(a_right[0]):
                        ti = np.concatenate((ti, [s1]))
                        ai = np.concatenate((ai, a_right))
                        al_i = np.concatenate((al_i, np.array([1.0], dtype=np.float32)))
            else:
                in_closed = np.flatnonzero((t_sub >= s0 - 1e-9) & (t_sub <= s1 + 1e-9))
                if len(in_closed) >= 2:
                    ti = t_sub[in_closed]
                    ai = a_sub[in_closed]
                else:
                    ti = np.array([s0, s1], dtype=np.float64)
                    ai = _interp_alive(times, alive, ti)
                if ti[0] > s0 + 1e-9:
                    ti = np.concatenate(([s0], ti))
                    ai = np.concatenate((_interp_alive(times, alive, [s0]), ai))
                if ti[-1] < s1 - 1e-9:
                    ti = np.concatenate((ti, [s1]))
                    ai = np.concatenate((ai, _interp_alive(times, alive, [s1])))
                al_i = np.clip((ti - s0) / max(seg_dur, 1e-6), 0.0, 1.0).astype(np.float32)

            st, et, lost_i, err_i = _quantize_interval_ticks(
                ti, ai, s0, s1, is_last_seg=(i == m - 1), alphas_f32=al_i,
            )
            starts[i] = st
            ends[i] = et
            total_lost_events += lost_i
            if err_i > max_life_err:
                max_life_err = err_i

            if st < et:
                seg_active[i] = True
                act_u0 = st / float(LIFE_MAX_TICK)
                act_u1 = min(et, LIFE_MAX_TICK) / float(LIFE_MAX_TICK)
                at0 = s0 + seg_dur * act_u0
                at1 = s0 + seg_dur * act_u1
                seg_t_act0[i] = at0
                seg_t_act1[i] = at1

                # 选择本段对应的单一连续存活区间（run），绝不跨死亡间隙混入其他生命周期
                best_r = -1
                best_overlap = -1.0
                for r_i, (r_lo, r_hi, t_r, _p_r, _v_r, _vp_r) in enumerate(run_slices):
                    ov = min(float(t_r[-1]), s1) - max(float(t_r[0]), s0)
                    has_own = len(own) > 0 and bool(np.any((own >= r_lo) & (own <= r_hi)))
                    score_ov = (1.0 if has_own else 0.0) * 1e6 + ov
                    if (ov >= -1e-9 or has_own) and score_ov > best_overlap:
                        best_overlap = score_ov
                        best_r = r_i
                if best_r < 0:
                    mid_t = 0.5 * (at0 + at1)
                    best_r = min(
                        range(len(run_slices)),
                        key=lambda r_i: min(abs(mid_t - float(run_slices[r_i][2][0])), abs(mid_t - float(run_slices[r_i][2][-1]))),
                    )
                seg_run_idx[i] = best_r
                _, _, t_r, p_r, v_r, vp_r = run_slices[best_r]
                v_ext = v_r if v_r is not None else (vp_r[:, 1, :] if vp_r is not None else None)
                seg_p_start[i] = _interp_in_run(t_r, p_r, at0, v_run=v_ext)
                seg_p_end[i] = _interp_in_run(t_r, p_r, at1, v_run=v_ext)

        # 组装共享位置节点 kp[0..m] 并检查任意相邻存活段端点冲突
        kp = np.zeros((m + 1, 3), dtype=np.float64)
        knot_conflicts = 0
        if seg_active[0]:
            kp[0] = seg_p_start[0]
        if seg_active[m - 1]:
            kp[m] = seg_p_end[m - 1]
        for k in range(1, m):
            left_on = bool(seg_active[k - 1])
            right_on = bool(seg_active[k])
            if left_on and right_on:
                gap = float(np.linalg.norm(seg_p_end[k - 1] - seg_p_start[k]))
                if gap > pos_tol:
                    knot_conflicts += 1
                kp[k] = 0.5 * (seg_p_end[k - 1] + seg_p_start[k])
            elif left_on:
                kp[k] = seg_p_end[k - 1]
            elif right_on:
                kp[k] = seg_p_start[k]

        # 对每个存活段仅使用所属单一存活区间的数据拟合双切线速度
        vel_leave = np.zeros((m, 3), dtype=np.float64)
        vel_arrive = np.zeros((m, 3), dtype=np.float64)
        for i in range(m):
            if not seg_active[i]:
                continue
            at0, at1 = seg_t_act0[i], seg_t_act1[i]
            if at1 - at0 <= 1e-6:
                continue
            _, _, t_r, p_r, v_r, vp_r = run_slices[seg_run_idx[i]]
            v0_h = v1_h = None
            if v_r is not None:
                v0_h = _interp_in_run(t_r, v_r, at0)
                v1_h = _interp_in_run(t_r, v_r, at1)
            elif vp_r is not None:
                v0_h = _interp_in_run(t_r, vp_r[:, 0, :], at0)
                v1_h = _interp_in_run(t_r, vp_r[:, 1, :], at1)

            in_act = (t_r >= at0 - 1e-9) & (t_r <= at1 + 1e-9)
            vl, va = _fit_hermite_segment(
                t_r[in_act], p_r[in_act], at0, at1, kp[i], kp[i + 1], v0_h, v1_h,
            )
            vel_leave[i] = vl
            vel_arrive[i] = va

        # 量化打包并按 1:1 GPU 解码公式评估真实误差
        v0_q = encode_velocity(vel_leave)
        v1_q = encode_velocity(vel_arrive)
        pv_tex = pack_half4_pair(v0_q, v1_q)

        p_tex = np.empty((2 * m + 1, 4), dtype=np.float32)
        p_tex[0::2, :3] = clear_neg_zero(kp.astype(np.float32))
        for i in range(m):
            p_tex[i * 2, 3] = pack_lifetime(starts[i], ends[i])
        p_tex[m * 2, 3] = np.float32(LIFE_FULL)
        p_tex[1::2] = pv_tex

        # 向量化 1:1 解码校验（严格使用 FP32 alpha_sub_f32）
        dec_v0, dec_v1 = unpack_half4_pair(pv_tex)
        dec_vel0 = dec_v0[:, :3] * dec_v0[:, 3:4]
        dec_vel1 = dec_v1[:, :3] * dec_v1[:, 3:4]
        ticks = _alpha_to_tick_f32(alpha_sub_f32)
        pred_alive = (ticks >= starts[seg_owner]) & (ticks < ends[seg_owner])
        alive_mismatches = int(np.sum((pred_alive != a_sub) & eval_mask))

        both_alive = pred_alive & a_sub & eval_mask
        vel_ok = True
        vel_err_norm = 0.0
        v_err = v_tol = 0.0
        v_time = t0
        if np.any(both_alive):
            bi = seg_owner[both_alive]
            ba = alpha_sub_f32[both_alive]
            st_b = starts[bi].astype(np.float32) / np.float32(LIFE_MAX_TICK)
            en_b = np.minimum(ends[bi], LIFE_MAX_TICK).astype(np.float32) / np.float32(LIFE_MAX_TICK)
            span_b = en_b - st_b
            zero_span = span_b <= np.float32(1e-6)
            safe_span = np.where(zero_span, np.float32(1.0), span_b)
            act_a = np.clip((ba - st_b) / safe_span, np.float32(0.0), np.float32(1.0))[:, None]
            act_dt = (np.float32(layer_dur) / np.float32(m) * safe_span)[:, None]

            p0_b = p_tex[0::2, :3][bi]
            p1_b = p_tex[0::2, :3][bi + 1]
            pred_pos, pred_vel, _ = eval_hermite(p0_b, p1_b, dec_vel0[bi], dec_vel1[bi], act_dt, act_a)
            if np.any(zero_span):
                pred_pos[zero_span] = np.where(
                    (starts[bi[zero_span]] >= LIFE_MAX_TICK)[:, None],
                    p1_b[zero_span],
                    p0_b[zero_span],
                )
                pred_vel[zero_span] = 0.0
            errs = np.linalg.norm(pred_pos.astype(np.float64) - p_sub[both_alive], axis=-1)
            pos_err = float(np.max(errs))
            pos_sq_sum = float(np.sum(errs * errs))
            pos_cnt = int(len(errs))
            worst_t = float(t_sub[both_alive][int(np.argmax(errs))])

            # 若用户显式提供了速度，校验解码速度是否满足显式切线约束（防零位移+非零速度被误折叠）
            if has_explicit_vel:
                pv_f64 = pred_vel.astype(np.float64)
                if v_sub is not None:
                    tgt_v = v_sub[both_alive]
                    v_errs = np.linalg.norm(pv_f64 - tgt_v, axis=-1)
                    max_spd = float(np.max(np.linalg.norm(tgt_v, axis=-1)))
                else:
                    vl_t = vp_sub[both_alive, 0, :]
                    va_t = vp_sub[both_alive, 1, :]
                    # 段首匹配出射速度，段尾匹配入射速度，段内取较近端
                    e_l = np.linalg.norm(pv_f64 - vl_t, axis=-1)
                    e_a = np.linalg.norm(pv_f64 - va_t, axis=-1)
                    aa = act_a[:, 0]
                    v_errs = np.where(aa < 1e-4, e_l, np.where(aa > 1.0 - 1e-4, e_a, np.minimum(e_l, e_a)))
                    max_spd = float(max(np.max(np.linalg.norm(vl_t, axis=-1)), np.max(np.linalg.norm(va_t, axis=-1))))
                v_tol = max(2.0, 0.02 * max_spd, pos_tol / max(seg_dur, 1e-3))
                v_idx = int(np.argmax(v_errs))
                v_err = float(v_errs[v_idx])
                v_time = float(t_sub[both_alive][v_idx])
                vel_ok = (v_err <= v_tol)
                vel_err_norm = v_err / max(v_tol, 1e-9)
        else:
            pos_err = 0.0
            pos_sq_sum = 0.0
            pos_cnt = 0
            worst_t = float(t0)

        passed = (
            total_lost_events == 0
            and knot_conflicts == 0
            and alive_mismatches == 0
            and pos_err <= pos_tol
            and vel_ok
        )
        diag = dict(
            pos_err=pos_err,
            pos_sq_sum=pos_sq_sum,
            pos_count=pos_cnt,
            pos_exceeded=(pos_err > pos_tol),
            vel_err=v_err, vel_tol=v_tol, vel_exceeded=not vel_ok, vel_time=v_time,
            worst_time=worst_t,
            segments=m,
            alive_time_err=float(max_life_err),
            lost_events=int(total_lost_events + (1 if (alive_mismatches > 0 and not np.any(pred_alive[eval_mask])) else 0)),
            alive_mismatches=int(alive_mismatches),
            knot_conflicts=int(knot_conflicts),
        )
        if passed:
            return p_tex, False, diag

        # 候选择优：保事件与无节点冲突优先 -> 少显隐失配 -> 满足显式速度 -> 归一化误差小 -> 段数少
        score = (
            diag['lost_events'] + knot_conflicts,
            alive_mismatches,
            0 if vel_ok else 1,
            round(max(pos_err / max(pos_tol, 1e-9), vel_err_norm), 4),
            m,
        )
        if best_key is None or score < best_key:
            best_key = score
            best_result = (p_tex, False, diag)

    return best_result


def _fit_rs_layer(
    times,
    quats,
    scales,
    alive,
    t0,
    t1,
    *,
    rot_tol_deg=DEFAULT_ROT_TOL_DEG,
    scale_tol=DEFAULT_SCALE_TOL,
    static_rot_tol_deg=DEFAULT_STATIC_ROT_TOL_DEG,
    static_scale_tol=DEFAULT_STATIC_SCALE_TOL,
    max_seg_angle_deg=150.0,
    max_segments=DEFAULT_MAX_SEGMENTS,
):
    """拟合单层 [t0, t1] 的统一 BRT-RS 轨道（XYZ 缩放 + 四元数 SLERP + 反混叠 + 慢速防跳变）。"""
    empty_diag = dict(
        rot_err_deg=0.0, rot_exceeded=False,
        scale_err=0.0, scale_exceeded=False,
        worst_time=t0, segments=0,
    )
    if quats is None and scales is None:
        return _empty_pixels(), empty_diag

    layer_dur = max(float(t1 - t0), 1e-6)
    arr_dict = {}
    if quats is not None:
        arr_dict['quats'] = quats
    if scales is not None:
        arr_dict['scales'] = scales
    t_sub, sub, a_sub = _extract_layer_slice(times, arr_dict, alive, t0, t1)

    if not np.any(a_sub):
        return _empty_pixels(), empty_diag

    n_sub = len(t_sub)
    q_sub = _extend_across_dead(sub['quats'], a_sub) if 'quats' in sub else np.broadcast_to(
        np.asarray(IDENTITY_QUATERNION, dtype=np.float64), (n_sub, 4)
    ).copy()
    s_sub = _extend_across_dead(sub['scales'], a_sub) if 'scales' in sub else np.ones((n_sub, 3), dtype=np.float64)

    alive_q = q_sub[a_sub]
    alive_s = s_sub[a_sub]

    # 1. 零轨道快路径（整层单位四元数 + 单位缩放，且首尾无慢速漂移）
    rot_from_id = _quat_angle_deg_batch(alive_q, IDENTITY_QUATERNION)
    max_rot_id = float(np.max(rot_from_id))
    scale_from_one = np.max(np.abs(alive_s - 1.0), axis=-1)
    max_scale_one = float(np.max(scale_from_one))
    rot_drift = _quat_angle_deg_single(alive_q[0], alive_q[-1])
    scale_drift = float(np.max(np.abs(alive_s[0] - alive_s[-1])))
    end_rot_id = max(
        _quat_angle_deg_single(alive_q[0], IDENTITY_QUATERNION),
        _quat_angle_deg_single(alive_q[-1], IDENTITY_QUATERNION),
    )
    end_scale_one = max(
        float(np.max(np.abs(alive_s[0] - 1.0))),
        float(np.max(np.abs(alive_s[-1] - 1.0))),
    )
    if (
        max_rot_id <= rot_tol_deg
        and max_scale_one <= scale_tol
        and rot_drift <= static_rot_tol_deg
        and scale_drift <= static_scale_tol
        and end_rot_id <= max(static_rot_tol_deg, 0.05)
        and end_scale_one <= max(static_scale_tol, 1e-3)
    ):
        return _empty_pixels(), dict(
            rot_err_deg=max_rot_id, rot_exceeded=False,
            scale_err=max_scale_one, scale_exceeded=False,
            worst_time=float(t_sub[a_sub][int(np.argmax(rot_from_id))]),
            segments=0,
        )

    # 2. 静态 RS（RSLen = 1，1 次 Load）
    rot_span = float(np.max(_quat_angle_deg_batch(alive_q, alive_q[0])))
    scale_span = float(np.max(np.abs(alive_s - alive_s[0])))
    if (
        rot_span <= rot_tol_deg
        and scale_span <= scale_tol
        and rot_drift <= static_rot_tol_deg
        and scale_drift <= static_scale_tol
    ):
        rs_tex = pack_rotation_scale(alive_q[0:1], alive_s[0:1], allow_zero_scale=True, canonicalize=True)
        dq, ds = unpack_rotation_scale(rs_tex)
        r_errs = _quat_angle_deg_batch(dq[0], alive_q)
        s_errs = np.max(np.abs(ds[0].astype(np.float64) - alive_s), axis=-1)
        r_err = float(np.max(r_errs))
        s_err = float(np.max(s_errs))
        if r_err <= rot_tol_deg and s_err <= scale_tol:
            return rs_tex, dict(
                rot_err_deg=r_err, rot_exceeded=False,
                scale_err=s_err, scale_exceeded=False,
                worst_time=float(t_sub[a_sub][int(np.argmax(r_errs))]),
                segments=0,
            )

    # 3. 动态 RS（RSLen = seg_count + 1 >= 2，2 次相邻 Load）
    step_angles = _quat_angle_deg_batch(q_sub[:-1], q_sub[1:]) if len(q_sub) >= 2 else np.zeros(0)
    cum_angles = np.concatenate(([0.0], np.cumsum(step_angles)))

    max_m = max(1, min(int(max_segments), MAX_RS_SEGMENTS))
    cands = _event_aligned_candidates(_DEFAULT_RS_CANDIDATES, max_m, t_sub, s_sub * 100.0, a_sub, t0, t1)

    t_alive = t_sub[a_sub]
    u_alive = _layer_local_time_f32(t_alive, t0, t1)

    best_key = None
    best_result = None

    for m in cands:
        knots = np.linspace(t0, t1, m + 1)
        kq = _interp_quats(t_sub, q_sub, knots)
        ks = _interp_vec(t_sub, s_sub, knots)
        ks = np.clip(ks, 0.0, MAX_PACKED_SCALE)

        # 反高速旋转混叠检查
        cum_at_knots = np.interp(knots, t_sub, cum_angles)
        seg_cum = np.diff(cum_at_knots)
        alias_bad = int(float(np.max(seg_cum)) > max_seg_angle_deg)

        rs_tex = pack_rotation_scale(kq, ks, allow_zero_scale=True, canonicalize=True, sequence=True)
        dq, ds = unpack_rotation_scale(rs_tex)

        frame = u_alive * np.float32(m)
        idx = np.minimum(np.floor(frame).astype(np.int64), m - 1)
        alpha = np.clip(frame - idx.astype(np.float32), np.float32(0.0), np.float32(1.0))

        pred_q = _quat_slerp_batch(dq[idx], dq[idx + 1], alpha)
        pred_s = ds[idx] * (np.float32(1.0) - alpha[:, None]) + ds[idx + 1] * alpha[:, None]

        r_errs = _quat_angle_deg_batch(pred_q, alive_q)
        s_errs = np.max(np.abs(pred_s.astype(np.float64) - alive_s), axis=-1)
        r_err = float(np.max(r_errs))
        s_err = float(np.max(s_errs))
        worst_idx = int(np.argmax(np.maximum(r_errs / max(rot_tol_deg, 1e-9), s_errs / max(scale_tol, 1e-9))))

        diag = dict(
            rot_err_deg=r_err,
            rot_exceeded=(r_err > rot_tol_deg) or bool(alias_bad),
            scale_err=s_err,
            scale_exceeded=(s_err > scale_tol),
            worst_time=float(t_alive[worst_idx]),
            segments=m,
        )
        if alias_bad == 0 and r_err <= rot_tol_deg and s_err <= scale_tol:
            return rs_tex, diag

        norm_err = max(r_err / max(rot_tol_deg, 1e-9), s_err / max(scale_tol, 1e-9))
        score = (alias_bad, round(norm_err, 4), m)
        if best_key is None or score < best_key:
            best_key = score
            best_result = (rs_tex, diag)

    return best_result


def _fit_custom_layer(
    times,
    custom,
    alive,
    t0,
    t1,
    *,
    custom_interp='linear',
    custom_tol=DEFAULT_CUSTOM_TOL,
    static_custom_tol=DEFAULT_STATIC_CUSTOM_TOL,
    step_time_tol=DEFAULT_STEP_TIME_TOL,
    max_segments=DEFAULT_MAX_SEGMENTS,
    is_last_layer=True,
):
    """拟合单层 [t0, t1] 的 Custom float4 轨道（支持 'linear' 与严格离散 'step' 双模式）。"""
    empty_diag = dict(
        custom_err=0.0, custom_exceeded=False,
        custom_time_err=0.0, lost_transitions=0,
        worst_time=t0, segments=0,
    )
    if custom is None:
        return _empty_pixels(), False, empty_diag

    interp = str(custom_interp).strip().lower()
    if interp not in ('linear', 'step'):
        raise ValueError(f"custom_interp must be 'linear' or 'step', got {custom_interp!r}")

    layer_dur = max(float(np.float32(t1) - np.float32(t0)), 1e-6)
    step_keys = ('custom',) if interp == 'step' else ()
    t_sub, sub, a_sub = _extract_layer_slice(
        times, {'custom': custom}, alive, t0, t1,
        step_keys=step_keys,
        open_right_step=(interp == 'step' and not is_last_layer),
    )
    if not np.any(a_sub):
        return _empty_pixels(), False, empty_diag

    c_sub = _extend_across_dead(sub['custom'], a_sub)
    alive_c = c_sub[a_sub]
    t_alive = t_sub[a_sub]
    u_alive = _layer_local_time_f32(t_alive, t0, t1)

    if interp == 'linear':
        span = float(np.max(np.abs(alive_c - alive_c[0])))
        end_drift = float(np.max(np.abs(alive_c[-1] - alive_c[0])))
        if span <= custom_tol and end_drift <= static_custom_tol:
            c0 = clear_neg_zero(alive_c[0:1].astype(np.float32))
            err = float(np.max(np.abs(c0.astype(np.float64) - alive_c)))
            return c0, False, dict(
                custom_err=err, custom_exceeded=(err > custom_tol),
                custom_time_err=0.0, lost_transitions=0,
                worst_time=float(t_alive[int(np.argmax(np.max(np.abs(c0 - alive_c), axis=-1)))]),
                segments=0,
            )

        max_kf = max(2, min(int(max_segments) + 1, MAX_CUSTOM_KEYFRAMES))
        cands = [n for n in _DEFAULT_CUSTOM_LINEAR_CANDIDATES if n <= max_kf]
        if not cands or cands[-1] < max_kf:
            cands.append(max_kf)

        best_key = None
        best_result = None
        for n in cands:
            knots = np.linspace(t0, t1, n)
            kc = clear_neg_zero(_interp_vec(t_sub, c_sub, knots).astype(np.float32))
            c_seg = n - 1
            frame = u_alive * np.float32(c_seg)
            ci = np.minimum(np.floor(frame).astype(np.int64), c_seg - 1)
            ca = np.clip(frame - ci.astype(np.float32), np.float32(0.0), np.float32(1.0))[:, None]
            pred = kc[ci] * (np.float32(1.0) - ca) + kc[ci + 1] * ca
            errs = np.max(np.abs(pred.astype(np.float64) - alive_c), axis=-1)
            err = float(np.max(errs))
            diag = dict(
                custom_err=err, custom_exceeded=(err > custom_tol),
                custom_time_err=0.0, lost_transitions=0,
                worst_time=float(t_alive[int(np.argmax(errs))]),
                segments=c_seg,
            )
            if err <= custom_tol:
                return kc, False, diag
            score = (round(err / max(custom_tol, 1e-9), 4), n)
            if best_key is None or score < best_key:
                best_key = score
                best_result = (kc, False, diag)
        return best_result

    # ------------------------------------------------------------------
    # 严格离散阶跃拟合（custom_interp == 'step'）：绝不用 custom_tol 合并状态
    # ------------------------------------------------------------------
    c_sub_f32 = clear_neg_zero(c_sub.astype(np.float32))
    alive_c_f32 = c_sub_f32[a_sub]

    if np.all(alive_c_f32 == alive_c_f32[0]):
        return alive_c_f32[0:1], False, empty_diag

    # 检测原始状态跳变序列
    diffs = np.any(alive_c_f32[1:] != alive_c_f32[:-1], axis=-1)
    tr_idx = np.flatnonzero(diffs)
    orig_seq = [alive_c_f32[0]] + [alive_c_f32[i + 1] for i in tr_idx]
    tr_times = t_alive[tr_idx + 1]

    # 检测是否仅在末帧瞬间跳变（等分区间无法表达零时长末帧独立态）
    final_instant_only = (
        len(tr_idx) > 0
        and tr_idx[-1] == len(alive_c_f32) - 2
        and abs(float(t_alive[-1]) - t1) <= 1e-7
    )

    max_len = max(2, min(int(max_segments), MAX_CUSTOM_KEYFRAMES))
    s_tol = max(0.0, float(step_time_tol))
    cands_set = {n for n in _DEFAULT_CUSTOM_STEP_CANDIDATES if n <= max_len}
    cands_set.add(max_len)
    for tt in tr_times[:12]:
        u = (float(tt) - t0) / layer_dur
        if 0.002 < u < 0.998:
            added = 0
            best_d = None
            best_d_err = float('inf')
            for d in range(2, min(max_len, 128) + 1):
                t_err_d = abs(u - round(u * d) / float(d)) * layer_dur
                if t_err_d < best_d_err:
                    best_d_err = t_err_d
                    best_d = d
                if t_err_d <= max(s_tol, 1e-4):
                    cands_set.add(d)
                    added += 1
                    if added >= 3:
                        break
            if added == 0 and best_d is not None:
                cands_set.add(best_d)
    cands = tuple(sorted(cands_set))

    best_key = None
    best_result = None

    for n in cands:
        # 每个均匀区间 [b/n, (b+1)/n) 取该区间内代表状态（优先取落在区间内的多数态，否则左连续查询）
        bin_idx_alive = _step_index_f32(u_alive, n)
        centers = t0 + ((np.arange(n, dtype=np.float64) + 0.5) / float(n)) * layer_dur
        bins = clear_neg_zero(_interp_step_vec(t_sub, c_sub_f32, centers).astype(np.float32))
        for b in range(n):
            in_b = np.flatnonzero(bin_idx_alive == b)
            if len(in_b) > 0:
                vals = alive_c_f32[in_b]
                if len(in_b) == 1 or np.all(vals == vals[0]):
                    bins[b] = vals[0]
                else:
                    uniq, counts = np.unique(vals, axis=0, return_counts=True)
                    bins[b] = uniq[int(np.argmax(counts))]

        pred = bins[bin_idx_alive]
        mismatch_mask = np.any(pred != alive_c_f32, axis=-1)
        mismatches = int(np.sum(mismatch_mask))

        # 统计编码后的实际 bin 切换序列及其真实切换时刻 t0 + (b / n) * layer_dur
        bin_diffs = np.any(bins[1:] != bins[:-1], axis=-1)
        bin_tr_idx = np.flatnonzero(bin_diffs)
        enc_seq = [bins[0]] + [bins[i + 1] for i in bin_tr_idx]
        enc_tr_times = [t0 + ((int(i) + 1) / float(n)) * layer_dur for i in bin_tr_idx]

        # 检查有序状态序列匹配与实际切换时刻误差（防稀疏关键帧提前数百毫秒切换）
        e_cur = 0
        got = 0
        matched_enc_indices = []
        for state in orig_seq:
            while e_cur < len(enc_seq) and not np.array_equal(enc_seq[e_cur], state):
                e_cur += 1
            if e_cur < len(enc_seq):
                got += 1
                matched_enc_indices.append(e_cur)
                e_cur += 1
        lost_tr = max(0, len(orig_seq) - got)
        extra_tr = max(0, len(enc_seq) - len(orig_seq)) if lost_tr == 0 else 0

        if final_instant_only and not np.array_equal(pred[-1], alive_c_f32[-1]):
            lost_tr = max(lost_tr, 1)

        # 计算实际切换时间误差（同时涵盖采样点失配与稀疏关键帧的真实 bin 边界切换偏差）
        max_time_err = 0.0
        worst_t = float(t0)
        if lost_tr == 0 and len(tr_times) > 0:
            for k_tr, src_t in enumerate(tr_times):
                enc_pos = matched_enc_indices[k_tr + 1] - 1
                if 0 <= enc_pos < len(enc_tr_times):
                    d_t = abs(float(enc_tr_times[enc_pos]) - float(src_t))
                    if d_t > max_time_err:
                        max_time_err = d_t
                        worst_t = float(src_t)
        if mismatches > 0:
            for m_i in np.flatnonzero(mismatch_mask):
                if len(tr_times):
                    d_t = float(np.min(np.abs(float(t_alive[m_i]) - tr_times)))
                else:
                    d_t = layer_dur
                if d_t >= max_time_err:
                    max_time_err = d_t
                    worst_t = float(t_alive[m_i])

        time_exceeded = (max_time_err > s_tol + 1e-9)
        diag = dict(
            custom_err=float(np.max(np.abs(pred - alive_c_f32))) if mismatches > 0 else 0.0,
            custom_exceeded=(mismatches > 0 or lost_tr > 0 or extra_tr > 0 or time_exceeded),
            custom_time_err=float(max_time_err),
            lost_transitions=int(lost_tr),
            worst_time=worst_t,
            segments=n,
        )
        if mismatches == 0 and lost_tr == 0 and extra_tr == 0 and not time_exceeded:
            return bins, True, diag

        score = (lost_tr + extra_tr, mismatches, round(max_time_err / max(s_tol, 1e-9), 4), n)
        if best_key is None or score < best_key:
            best_key = score
            best_result = (bins, True, diag)

    return best_result


# ---------------------------------------------------------------------------
# 拟合诊断聚合器（低内存增量汇总 + 有界 top-K 最差案例）
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _FitTotals:
    """同一组统计用于单条动画和全局汇总，局部编辑时可重新合并。"""
    pos_max_err: float = 0.
    pos_sq_sum: float = 0.
    pos_count: int = 0
    pos_exceeded: int = 0
    vel_max_err: float = 0.
    vel_exceeded: int = 0
    rot_max_err: float = 0.
    rot_exceeded: int = 0
    scale_max_err: float = 0.
    scale_exceeded: int = 0
    life_max_time_err: float = 0.
    lost_events: int = 0
    alive_mismatches: int = 0
    knot_conflicts: int = 0
    custom_max_err: float = 0.
    custom_max_time_err: float = 0.
    lost_transitions: int = 0
    custom_exceeded: int = 0
    failed_tracks: int = 0

    def include(self, other):
        self.pos_max_err = max(self.pos_max_err, other.pos_max_err)
        self.pos_sq_sum += other.pos_sq_sum
        self.pos_count += other.pos_count
        self.pos_exceeded += other.pos_exceeded
        self.vel_max_err = max(self.vel_max_err, other.vel_max_err)
        self.vel_exceeded += other.vel_exceeded
        self.rot_max_err = max(self.rot_max_err, other.rot_max_err)
        self.rot_exceeded += other.rot_exceeded
        self.scale_max_err = max(self.scale_max_err, other.scale_max_err)
        self.scale_exceeded += other.scale_exceeded
        self.life_max_time_err = max(self.life_max_time_err, other.life_max_time_err)
        self.lost_events += other.lost_events
        self.alive_mismatches += other.alive_mismatches
        self.knot_conflicts += other.knot_conflicts
        self.custom_max_err = max(self.custom_max_err, other.custom_max_err)
        self.custom_max_time_err = max(self.custom_max_time_err, other.custom_max_time_err)
        self.lost_transitions += other.lost_transitions
        self.custom_exceeded += other.custom_exceeded
        self.failed_tracks += other.failed_tracks


class _FitAccumulator(_FitTotals):
    def __init__(self, *, max_worst=64):
        super().__init__()
        self.available = True
        self.unavail_reason = ''
        self.max_worst = int(max_worst)
        self._worst: list[tuple] = []
        self._by_motion: dict[int, _FitTotals] = {}
        self._worst_by_motion: dict[int, list[tuple]] = {}

    def _push_worst(self, severity, entry, motion_id=None):
        # severity: 2=事件/状态丢失、显隐失配或节点冲突, 1=误差/时间超限
        item = (severity, entry['error'] / max(entry['tol'], 1e-9), entry)
        if motion_id is not None:
            self._worst_by_motion.setdefault(int(motion_id), []).append(item)
        if len(self._worst) < self.max_worst:
            self._worst.append(item)
            self._worst.sort(key=lambda x: (x[0], x[1]), reverse=True)
        elif (item[0], item[1]) > (self._worst[-1][0], self._worst[-1][1]):
            self._worst[-1] = item
            self._worst.sort(key=lambda x: (x[0], x[1]), reverse=True)

    def record(
        self,
        motion_id,
        layer_idx,
        pos_diag,
        rs_diag,
        custom_diag,
        *,
        pos_tol,
        rot_tol_deg,
        scale_tol,
        custom_tol,
        step_time_tol=DEFAULT_STEP_TIME_TOL,
    ):
        current = _FitTotals()
        if pos_diag:
            current.pos_max_err = pos_diag['pos_err']
            current.pos_sq_sum = pos_diag['pos_sq_sum']
            current.pos_count = pos_diag['pos_count']
            current.pos_exceeded = int(pos_diag['pos_exceeded'])
            current.vel_max_err = pos_diag.get('vel_err', 0.)
            current.vel_exceeded = int(pos_diag.get('vel_exceeded', False))
            current.life_max_time_err = pos_diag['alive_time_err']
            current.lost_events = pos_diag['lost_events']
            current.alive_mismatches = pos_diag.get('alive_mismatches', 0)
            current.knot_conflicts = pos_diag['knot_conflicts']
        if rs_diag:
            current.rot_max_err = rs_diag['rot_err_deg']
            current.scale_max_err = rs_diag['scale_err']
            current.rot_exceeded = int(rs_diag['rot_exceeded'])
            current.scale_exceeded = int(rs_diag['scale_exceeded'])
        if custom_diag:
            current.custom_max_err = custom_diag['custom_err']
            current.custom_max_time_err = custom_diag['custom_time_err']
            current.lost_transitions = custom_diag['lost_transitions']
            current.custom_exceeded = int(custom_diag['custom_exceeded'] and not current.lost_transitions)

        if (current.lost_events or current.alive_mismatches or current.knot_conflicts
                or current.pos_exceeded or current.vel_exceeded or current.rot_exceeded
                or current.scale_exceeded or current.lost_transitions or current.custom_exceeded):
            current.failed_tracks = 1

            def report(track, diag, error, tol, *, detail=None, time=None, severity=1):
                entry = dict(motion_id=motion_id, layer=layer_idx, track=track,
                             time=round(diag['worst_time'] if time is None else time, 6),
                             error=float(error), tol=tol, segments=diag['segments'])
                if detail:
                    entry['detail'] = detail
                self._push_worst(severity, entry, motion_id)

            for key in ('lost_events', 'alive_mismatches', 'knot_conflicts'):
                count = getattr(current, key)
                if count:
                    report('lifetime', pos_diag, count, 0., detail=key, severity=2)
            if current.pos_exceeded:
                report('position', pos_diag, current.pos_max_err, pos_tol)
            if current.vel_exceeded:
                report('velocity', pos_diag, current.vel_max_err, pos_diag['vel_tol'], time=pos_diag['vel_time'])
            if current.rot_exceeded:
                report('rotation', rs_diag, current.rot_max_err, rot_tol_deg)
            if current.scale_exceeded:
                report('scale', rs_diag, current.scale_max_err, scale_tol)
            if current.lost_transitions:
                report('custom', custom_diag, current.lost_transitions, 0., detail='lost_transitions', severity=2)
            elif current.custom_exceeded:
                if current.custom_max_err == 0. and current.custom_max_time_err > 0.:
                    report('custom', custom_diag, current.custom_max_time_err, step_time_tol, detail='step_time_exceeded')
                else:
                    report('custom', custom_diag, current.custom_max_err, custom_tol)

        self.include(current)
        if motion_id in self._by_motion:
            self._by_motion[motion_id].include(current)
        else:
            self._by_motion[motion_id] = current

    def merge(self, other: '_FitAccumulator'):
        """追加批次的 MotionID 与当前集合不相交。"""
        self.available = self.available and other.available
        self.include(other)
        self._by_motion.update(other._by_motion)
        self._worst_by_motion.update(other._worst_by_motion)
        for sev, _, entry in other._worst:
            self._push_worst(sev, entry)

    def replace_motion(self, motion_id, other: '_FitAccumulator'):
        if not self.available:
            return
        self._by_motion.pop(motion_id, None)
        self._worst_by_motion.pop(motion_id, None)
        self._by_motion.update(other._by_motion)
        self._worst_by_motion.update(other._worst_by_motion)
        super().__init__()
        for totals in self._by_motion.values():
            self.include(totals)
        self._worst.clear()
        for items in self._worst_by_motion.values():
            for severity, _, entry in items:
                self._push_worst(severity, entry)

    def mark_unavailable(self, reason):
        self.available = False
        self.unavail_reason = str(reason)

    def has_issues(self):
        return (
            self.failed_tracks > 0
            or self.lost_events > 0
            or self.alive_mismatches > 0
            or self.knot_conflicts > 0
            or self.lost_transitions > 0
        )

    def summary_message(self, *, top=3):
        parts = []
        if self.lost_events:
            parts.append(f'lost_events={self.lost_events}')
        if self.alive_mismatches:
            parts.append(f'mismatched_samples={self.alive_mismatches}')
        if self.knot_conflicts:
            parts.append(f'knot_conflicts={self.knot_conflicts}')
        if self.lost_transitions:
            parts.append(f'lost_transitions={self.lost_transitions}')
        if self.pos_exceeded:
            parts.append(f'pos_exceeded={self.pos_exceeded} (max={self.pos_max_err:.3f} cm)')
        if self.vel_exceeded:
            parts.append(f'velocity_exceeded={self.vel_exceeded} (max={self.vel_max_err:.3f} cm/s)')
        if self.rot_exceeded:
            parts.append(f'rot_exceeded={self.rot_exceeded} (max={self.rot_max_err:.3f} deg)')
        if self.scale_exceeded:
            parts.append(f'scale_exceeded={self.scale_exceeded} (max={self.scale_max_err:.4f})')
        if self.custom_exceeded:
            if self.custom_max_err == 0.0 and self.custom_max_time_err > 0.0:
                parts.append(f'custom_exceeded={self.custom_exceeded} (max_time_err={self.custom_max_time_err:.4f} s)')
            else:
                parts.append(f'custom_exceeded={self.custom_exceeded} (max={self.custom_max_err:.4f})')
        worst_items = [item[2] for item in self._worst[:top]]
        return f'SparseMotion fit warnings ({", ".join(parts)}); worst={worst_items}'

    def to_dict(self, *, motions, layers, top=10):
        if not self.available:
            return dict(
                available=False,
                ok=None,
                motions=int(motions),
                layers=int(layers),
                message=self.unavail_reason,
            )
        rms = math.sqrt(self.pos_sq_sum / self.pos_count) if self.pos_count > 0 else 0.0
        return dict(
            available=True,
            ok=not self.has_issues(),
            motions=int(motions),
            layers=int(layers),
            failed_tracks=int(self.failed_tracks),
            lost_events=int(self.lost_events),
            position=dict(
                max_error=float(self.pos_max_err),
                rms_error=float(rms),
                exceeded=int(self.pos_exceeded),
            ),
            velocity=dict(max_error=float(self.vel_max_err), exceeded=int(self.vel_exceeded)),
            rotation=dict(
                max_error_deg=float(self.rot_max_err),
                exceeded=int(self.rot_exceeded),
            ),
            scale=dict(
                max_error=float(self.scale_max_err),
                exceeded=int(self.scale_exceeded),
            ),
            lifetime=dict(
                max_time_error=float(self.life_max_time_err),
                lost_events=int(self.lost_events),
                mismatched_samples=int(self.alive_mismatches),
                knot_conflicts=int(self.knot_conflicts),
            ),
            custom=dict(
                max_error=float(self.custom_max_err),
                max_time_error=float(self.custom_max_time_err),
                lost_transitions=int(self.lost_transitions),
                exceeded=int(self.custom_exceeded),
            ),
            worst=[dict(item[2]) for item in self._worst[:max(0, int(top))]],
        )


# ---------------------------------------------------------------------------
# DX10 多层 RGBA32F DDS 读写器（148 字节文件头，直导 UE UTexture2DArray）
# ---------------------------------------------------------------------------

def write_dds(path, array):
    """将 (ArraySize, Height, Width, 4) float32 数组写为 DX10 RGBA32F DDS 文件。"""
    arr = np.ascontiguousarray(array, dtype='<f4')
    if arr.ndim != 4 or arr.shape[3] != 4:
        raise ValueError(f'Expected 4D array (Slices, H, W, 4), got {arr.shape}')
    slices, height, width, _ = arr.shape
    if slices < 1 or slices > MAX_ARRAY_SLICES:
        raise ValueError(f'ArraySize {slices} out of valid range [1, {MAX_ARRAY_SLICES}]')
    if width * height > MAX_TEXELS_PER_LAYER:
        raise ValueError(f'Layer texel count {width}x{height} exceeds {MAX_TEXELS_PER_LAYER}')

    header = struct.pack(
        '<4s7I11I2I4s5I5I',
        _DDS_MAGIC,
        _DDS_HEADER_SIZE,
        _DDSD_FLAGS,
        height,
        width,
        width * 16,
        1,
        1,
        *(0,) * 11,
        _DDS_PF_SIZE,
        _DDPF_FOURCC,
        _DX10_FOURCC,
        0, 0, 0, 0, 0,
        _DDSCAPS_COMPLEX_TEXTURE,
        0, 0, 0, 0,
    )
    dx10 = struct.pack(
        '<5I',
        _DXGI_FORMAT_R32G32B32A32_FLOAT,
        _DDS_RESOURCE_DIM_TEXTURE2D,
        0,
        slices,
        0,
    )
    assert len(header) + len(dx10) == _DDS_HEADER_TOTAL_BYTES

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open('wb') as f:
        f.write(header)
        f.write(dx10)
        f.write(arr.tobytes())
    return out_path


def read_dds(path):
    """读取 DX10 RGBA32F DDS 文件，返回 (ArraySize, Height, Width, 4) float32 数组。"""
    raw = Path(path).read_bytes()
    if len(raw) < _DDS_HEADER_TOTAL_BYTES:
        raise ValueError(f'File too small to be a DX10 DDS: {path}')
    magic = raw[:4]
    if magic != _DDS_MAGIC:
        raise ValueError(f'Not a DDS file (magic={magic!r}): {path}')

    size, _flags, height, width, _pitch, _depth, _mips = struct.unpack_from('<7I', raw, 4)
    if size != _DDS_HEADER_SIZE:
        raise ValueError(f'Unexpected DDS header size {size}')
    pf_flags, fourcc = struct.unpack_from('<I4s', raw, 80)
    if not (pf_flags & _DDPF_FOURCC) or fourcc != _DX10_FOURCC:
        raise ValueError(f'Expected DX10 DDS header, got fourcc={fourcc!r}')

    dxgi_fmt, res_dim, _misc, array_size, _misc2 = struct.unpack_from('<5I', raw, 128)
    if dxgi_fmt != _DXGI_FORMAT_R32G32B32A32_FLOAT:
        raise ValueError(f'Unsupported DXGI format {dxgi_fmt}, expected R32G32B32A32_FLOAT (2)')
    if res_dim != _DDS_RESOURCE_DIM_TEXTURE2D:
        raise ValueError(f'Unsupported DDS resource dimension {res_dim}, expected Texture2D (3)')

    expected_bytes = array_size * height * width * 16
    payload = raw[_DDS_HEADER_TOTAL_BYTES:]
    if len(payload) < expected_bytes:
        raise ValueError(f'Truncated DDS payload: got {len(payload)}, expected {expected_bytes}')
    return np.frombuffer(payload[:expected_bytes], dtype='<f4').reshape(array_size, height, width, 4).copy()


def choose_layer_width(max_texels, preferred_width=None):
    """为单层像素总数选择最小的合法 2 的幂宽度，并校验 W*H <= 16,777,216。"""
    if preferred_width is not None:
        w = int(preferred_width)
        if w not in VALID_WIDTHS:
            raise ValueError(f'width must be one of {VALID_WIDTHS}, got {w}')
        h = max(1, int(math.ceil(max_texels / w)))
        if w * h > MAX_TEXELS_PER_LAYER:
            raise ValueError(f'Layer {w}x{h} exceeds MAX_TEXELS_PER_LAYER ({MAX_TEXELS_PER_LAYER})')
        return w

    target = math.sqrt(max(1, max_texels))
    for w in VALID_WIDTHS:
        if w >= target:
            h = max(1, int(math.ceil(max_texels / w)))
            if w * h <= MAX_TEXELS_PER_LAYER:
                return w
    for w in reversed(VALID_WIDTHS):
        h = max(1, int(math.ceil(max_texels / w)))
        if w * h <= MAX_TEXELS_PER_LAYER:
            return w
    raise ValueError(f'Required texels {max_texels} exceeds single-layer limit {MAX_TEXELS_PER_LAYER}')


# ---------------------------------------------------------------------------
# 批量广播校验（消除 N == F 歧义）与解析 Hermite 极值
# ---------------------------------------------------------------------------

def _as_numeric_view(value):
    """保留原始浮点精度视图（如 float32），延迟到分块后再转 float64，避免超大批量全量翻倍拷贝。"""
    arr = np.asarray(value)
    if arr.dtype.kind not in ('f', 'i', 'u'):
        arr = np.asarray(value, dtype=np.float64)
    return arr


def _broadcast_batch_vec(value, n, f, d, name):
    """标准化批量向量输入为 (N, F, D) 广播视图（延迟 dtype 转换）。

    严格规则（避免 N == F 歧义）：
    - 3D: (N, F, D), (N, 1, D), (1, F, D), (1, 1, D)
    - 2D: 始终表示共享时间序列 (F, D)；逐实例常量请显式传入 (N, 1, D)
    - 1D: 全局常量 (D,)
    """
    arr = _as_numeric_view(value)
    if arr.ndim == 1 and arr.shape == (d,):
        return np.broadcast_to(arr.reshape(1, 1, d), (n, f, d))
    if arr.ndim == 2 and arr.shape == (f, d):
        return np.broadcast_to(arr.reshape(1, f, d), (n, f, d))
    if arr.ndim == 3 and arr.shape[2] == d:
        if arr.shape[0] in (1, n) and arr.shape[1] in (1, f):
            return np.broadcast_to(arr, (n, f, d))
    raise ValueError(
        f'{name} shape {arr.shape} cannot broadcast to ({n}, {f}, {d}); '
        f'use ({f}, {d}) for shared time series or ({n}, 1, {d}) for per-instance constant'
    )


def _broadcast_batch_scales(value, n, f):
    arr = _as_numeric_view(value)
    if arr.ndim == 0:
        return np.broadcast_to(arr.reshape(1, 1, 1), (n, f, 3))
    if arr.ndim == 1 and arr.shape == (3,):
        return np.broadcast_to(arr.reshape(1, 1, 3), (n, f, 3))
    if arr.ndim == 2 and arr.shape in ((f, 3), (f, 1)):
        return np.broadcast_to(arr.reshape(1, f, arr.shape[1]), (n, f, 3))
    if arr.ndim == 3 and arr.shape[0] in (1, n) and arr.shape[1] in (1, f) and arr.shape[2] in (1, 3):
        return np.broadcast_to(arr, (n, f, 3))
    raise ValueError(
        f'scales shape {arr.shape} cannot broadcast to ({n}, {f}, 3); '
        f'use scalar, (3,), ({f}, 3), or ({n}, 1, 3)'
    )


def _broadcast_batch_alive(value, n, f):
    arr = np.asarray(value, dtype=bool)
    if arr.ndim == 0:
        return np.broadcast_to(arr.reshape(1, 1), (n, f))
    if arr.ndim == 1 and arr.shape == (f,):
        return np.broadcast_to(arr.reshape(1, f), (n, f))
    if arr.ndim == 2 and arr.shape[0] in (1, n) and arr.shape[1] in (1, f):
        return np.broadcast_to(arr, (n, f))
    raise ValueError(f'alive shape {arr.shape} cannot broadcast to ({n}, {f})')


def _broadcast_batch_velocities(value, n, f):
    """标准化批量速度输入，彻底消除 N == F == 2 时的 3D 形状歧义。

    规则：
    - 4D: (N, F, 2, 3) / (1, F, 2, 3) / (N, 1, 2, 3) / (1, 1, 2, 3) 表示双切线 (leave, arrive)
    - 3D / 2D / 1D: 始终表示普通单速度向量（绝不隐式解释为 (F, 2, 3)）
    """
    arr = _as_numeric_view(value)
    if arr.ndim == 4 and arr.shape[2:] == (2, 3) and arr.shape[0] in (1, n) and arr.shape[1] in (1, f):
        return np.broadcast_to(arr, (n, f, 2, 3))
    return _broadcast_batch_vec(arr, n, f, 3, 'velocities')


def _canonicalize_quaternions_batch(quats_chunk):
    """向量化归一化并沿时间轴对齐一批四元数序列 (M, F, 4) -> float64 (M, F, 4)。"""
    q = np.asarray(quats_chunk, dtype=np.float64)
    m_cnt, f_cnt, _ = q.shape
    norms = np.linalg.norm(q, axis=-1, keepdims=True)
    bad = norms <= 1e-12
    q = np.where(bad, np.asarray(IDENTITY_QUATERNION, dtype=np.float64), q / np.where(bad, 1.0, norms))
    # 首帧按确定性字典序 (w, z, y, x) 正规化符号，保证跨实例去重一致
    q0 = q[:, 0, :]
    neg0 = np.zeros(m_cnt, dtype=bool)
    decided = np.zeros(m_cnt, dtype=bool)
    for comp in (3, 2, 1, 0):
        v = q0[:, comp]
        nz = np.abs(v) > 1e-7
        take = (~decided) & nz
        neg0 |= take & (v < 0.0)
        decided |= take
    q[:, 0, :] = np.where(neg0[:, None], -q0, q0)
    if f_cnt > 1:
        dots = np.sum(q[:, :-1, :] * q[:, 1:, :], axis=-1)  # (M, F-1)
        flips = np.cumsum(dots < 0.0, axis=1) & 1
        q[:, 1:, :] = np.where(flips[:, :, None] != 0, -q[:, 1:, :], q[:, 1:, :])
    return clear_neg_zero(q.astype(np.float32)).astype(np.float64)


def _hermite_segment_abs_max(p0, p1, vel0, vel1, dt):
    """解析求解三次 Hermite 段在 u ∈ [0, 1] 内的精确三轴最大绝对坐标 (3,)。"""
    p0 = np.asarray(p0, dtype=np.float64)
    p1 = np.asarray(p1, dtype=np.float64)
    m0 = np.asarray(vel0, dtype=np.float64) * float(dt)
    m1 = np.asarray(vel1, dtype=np.float64) * float(dt)
    d = p1 - p0
    a = m0 + m1 - 2.0 * d
    b = 3.0 * d - 2.0 * m0 - m1

    max_abs = np.maximum(np.abs(p0), np.abs(p1))
    for c in range(3):
        ac, bc, mc = float(a[c]), float(b[c]), float(m0[c])
        roots = []
        if abs(ac) > 1e-12:
            disc = bc * bc - 3.0 * ac * mc
            if disc >= 0.0:
                sq = math.sqrt(disc)
                roots.append((-bc - sq) / (3.0 * ac))
                roots.append((-bc + sq) / (3.0 * ac))
        elif abs(bc) > 1e-12:
            roots.append(-mc / (2.0 * bc))
        for u in roots:
            if 0.0 < u < 1.0:
                val = p0[c] + u * (mc + u * (bc + u * ac))
                if abs(val) > max_abs[c]:
                    max_abs[c] = abs(val)
    return max_abs


# ---------------------------------------------------------------------------
# SparseMotion v2 可编辑容器
# ---------------------------------------------------------------------------

class SparseMotion:
    """稀疏动画纹理可编辑容器（SparseMotion v2 / sparse-motion-f32-2）。

    支持：
    - 绝对 / 相对空间标志（Header 内置，支持 MotionID 片段库复用）
    - 统一 error_scale 整体误差倍率 + 单项容差覆写
    - 单实例采样拟合（add_sampled / set_sampled / add_callable / add_static）
    - 向量化分块批量拟合（add_batch）与增量拟合诊断报告（fit_report）
    - 三轨独立去重打包（pack_layers / pack_array / to_dds / from_dds）
    - CPU 1:1 参考采样（sample）与消费端变换组合（compose_motion_transform）
    """

    def __init__(
        self,
        total_duration,
        *,
        chunk_duration=1.0,
        space='absolute',
        error_scale=1.0,
        step_time_tol=DEFAULT_STEP_TIME_TOL,
        strict=False,
        _active_layers=None,
    ):
        total = float(total_duration)
        chunk = float(chunk_duration)
        if total <= 0.0 or not math.isfinite(total):
            raise ValueError(f'total_duration must be finite and > 0, got {total_duration}')
        if chunk <= 0.0 or not math.isfinite(chunk):
            raise ValueError(f'chunk_duration must be finite and > 0, got {chunk_duration}')

        sp = str(space).strip().lower()
        if sp not in ('absolute', 'relative'):
            raise ValueError(f"space must be 'absolute' or 'relative', got {space!r}")

        es = float(error_scale)
        if not math.isfinite(es) or es <= 0.0:
            raise ValueError(f'error_scale must be finite and > 0, got {error_scale}')
        st_tol = float(step_time_tol)
        if not math.isfinite(st_tol) or st_tol < 0.0:
            raise ValueError(f'step_time_tol must be finite and >= 0, got {step_time_tol}')

        if _active_layers is not None:
            n_layers = int(_active_layers)
        else:
            n_layers = max(1, int(math.ceil(total / chunk - 1e-5)))
            if abs(total - n_layers * chunk) < 1e-5:
                total = n_layers * chunk
        if not (1 <= n_layers <= MAX_ARRAY_SLICES):
            raise ValueError(f'Active layer count {n_layers} out of [1, {MAX_ARRAY_SLICES}]')

        # 统一按 float32 量化存储，使 CPU layer_bounds 与 GPU Header 1:1 对齐
        self.total_duration = float(np.float32(total))
        self.chunk_duration = float(np.float32(chunk))
        self.space = sp
        self.error_scale = es
        self.step_time_tol = st_tol
        self.strict = bool(strict)
        self._active_layers = n_layers
        self._motions: list[list[LayerTrack]] = []
        self._cached_layers = None
        self._diag = _FitAccumulator()

    @property
    def is_relative(self):
        return self.space == 'relative'

    @property
    def active_layers(self):
        return self._active_layers

    @property
    def layer_bounds(self):
        """返回每个有效层的 float32 对齐时间区间 [(t0, t1), ...]，末层铺满剩余时长。"""
        bounds = []
        c32 = np.float32(self.chunk_duration)
        tot32 = np.float32(self.total_duration)
        for idx in range(self._active_layers):
            t0 = float(np.float32(idx) * c32)
            t1 = float(tot32) if (idx + 1 == self._active_layers) else float(np.float32(idx + 1) * c32)
            bounds.append((t0, max(t1, t0 + 1e-6)))
        return bounds

    @property
    def motion_count(self):
        return len(self._motions)

    @property
    def instance_count(self):
        """兼容别名，等同 motion_count。"""
        return len(self._motions)

    def __len__(self):
        return len(self._motions)

    def _invalidate(self):
        self._cached_layers = None

    def _resolve_tolerances(
        self,
        *,
        error_scale=None,
        pos_tol=None,
        rot_tol_deg=None,
        scale_tol=None,
        custom_tol=None,
        step_time_tol=None,
        static_pos_tol=DEFAULT_STATIC_POS_TOL,
        static_rot_tol_deg=DEFAULT_STATIC_ROT_TOL_DEG,
        static_scale_tol=DEFAULT_STATIC_SCALE_TOL,
        static_custom_tol=DEFAULT_STATIC_CUSTOM_TOL,
    ):
        """按优先级解析拟合容差：显式单项 > 本次调用 error_scale > 构造 error_scale > 默认基准。"""
        if error_scale is not None:
            es = float(error_scale)
            if not math.isfinite(es) or es <= 0.0:
                raise ValueError(f'error_scale must be finite and > 0, got {error_scale}')
        else:
            es = self.error_scale

        def _pick(explicit, base):
            val = float(explicit) if explicit is not None else base * es
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f'Tolerance must be finite and >= 0, got {val}')
            return val

        st_tol = self.step_time_tol if step_time_tol is None else float(step_time_tol)
        if not math.isfinite(st_tol) or st_tol < 0.0:
            raise ValueError(f'step_time_tol must be finite and >= 0, got {step_time_tol}')

        return dict(
            pos_tol=_pick(pos_tol, DEFAULT_POS_TOL),
            rot_tol_deg=_pick(rot_tol_deg, DEFAULT_ROT_TOL_DEG),
            scale_tol=_pick(scale_tol, DEFAULT_SCALE_TOL),
            custom_tol=_pick(custom_tol, DEFAULT_CUSTOM_TOL),
            step_time_tol=st_tol,
            static_pos_tol=float(static_pos_tol),
            static_rot_tol_deg=float(static_rot_tol_deg),
            static_scale_tol=float(static_scale_tol),
            static_custom_tol=float(static_custom_tol),
        )

    def _handle_batch_diag(self, batch_diag, strict_flag):
        if batch_diag.has_issues():
            msg = batch_diag.summary_message()
            if strict_flag:
                raise ValueError(msg)
            warnings.warn(msg, UserWarning, stacklevel=3)

    def add_layer_tracks(self, tracks):
        """直接追加一个轨道组的完整各层 LayerTrack 列表，返回分配的 motion_id。"""
        items = list(tracks)
        if len(items) != self._active_layers:
            raise ValueError(f'Expected {self._active_layers} layer tracks, got {len(items)}')
        motion_id = len(self._motions)
        self._motions.append(items)
        self._invalidate()
        return motion_id

    def set_layer_track(self, motion_id, layer_idx, track):
        """替换单个轨道组在某一层的轨道（局部直写像素，会令历史拟合报告失效以避免误报）。"""
        if not isinstance(track, LayerTrack):
            raise TypeError('track must be a LayerTrack')
        self._motions[int(motion_id)][int(layer_idx)] = track
        self._diag.mark_unavailable(
            'Fit report unavailable after direct set_layer_track() edits without source samples.'
        )
        self._invalidate()

    def get_layer_track(self, motion_id, layer_idx):
        return self._motions[int(motion_id)][int(layer_idx)]

    def add_static(
        self,
        pos=(0.0, 0.0, 0.0),
        *,
        rot=None,
        scale=(1.0, 1.0, 1.0),
        custom=None,
        custom_step=False,
    ):
        """添加一个全程静止的轨道组（自动应用零位移快路径与三轨独立去重）。"""
        track = LayerTrack.static(pos, rot=rot, scale=scale, custom=custom, custom_step=custom_step)
        return self.add_layer_tracks([track for _ in range(self._active_layers)])

    def _finalize_layer_track(self, pos_tex, rs_tex, custom_tex, custom_step, all_dead):
        """执行零位移激活快路径与‘存活全默认态共享零位置像素’防误判规则。"""
        if all_dead:
            return LayerTrack.hidden()
        # 仅当 Position 是整层持续存活静态零点，且 RS 或 Custom 非空时，才省略 Position 走零位移快路径
        if len(pos_tex) == 1:
            st, et = unpack_lifetime(pos_tex[0, 3])
            is_zero = bool(np.all(pos_tex[0, :3] == 0.0))
            if st == 0 and et == LIFE_CLOSED_END and is_zero and (len(rs_tex) > 0 or len(custom_tex) > 0):
                pos_tex = _empty_pixels()
        if len(pos_tex) == 0 and len(rs_tex) == 0 and len(custom_tex) == 0:
            # 存活但三轨均默认：写入全层共享静态零位置像素，避免 Meta.a==0 误判隐藏
            pos_tex = _SHARED_ZERO_POS
        return LayerTrack(pos_tex, rs_tex, custom_tex, custom_step=custom_step)

    def _fit_single_tracks(
        self,
        motion_id,
        t,
        pos,
        *,
        quats=None,
        scales=None,
        velocities=None,
        alive=None,
        custom=None,
        custom_interp='linear',
        tols=None,
        max_trans_segments=DEFAULT_MAX_SEGMENTS,
        max_rs_segments=DEFAULT_MAX_SEGMENTS,
        max_seg_angle_deg=150.0,
        max_custom_segments=DEFAULT_MAX_SEGMENTS,
        diag_acc=None,
    ):
        bounds = self.layer_bounds
        tracks = []
        for layer_idx, (t0, t1) in enumerate(bounds):
            is_last = (layer_idx == self._active_layers - 1)
            pos_tex, all_dead, pos_diag = _fit_position_layer(
                t, pos, alive, velocities, t0, t1,
                pos_tol=tols['pos_tol'],
                static_pos_tol=tols['static_pos_tol'],
                max_segments=max_trans_segments,
                is_last_layer=is_last,
            )
            if all_dead:
                tracks.append(LayerTrack.hidden())
                continue

            rs_tex, rs_diag = _fit_rs_layer(
                t, quats, scales, alive, t0, t1,
                rot_tol_deg=tols['rot_tol_deg'],
                scale_tol=tols['scale_tol'],
                static_rot_tol_deg=tols['static_rot_tol_deg'],
                static_scale_tol=tols['static_scale_tol'],
                max_seg_angle_deg=max_seg_angle_deg,
                max_segments=max_rs_segments,
            )
            custom_tex, custom_step, custom_diag = _fit_custom_layer(
                t, custom, alive, t0, t1,
                custom_interp=custom_interp,
                custom_tol=tols['custom_tol'],
                static_custom_tol=tols['static_custom_tol'],
                step_time_tol=tols['step_time_tol'],
                max_segments=max_custom_segments,
                is_last_layer=is_last,
            )
            if diag_acc is not None:
                diag_acc.record(
                    motion_id, layer_idx, pos_diag, rs_diag, custom_diag,
                    pos_tol=tols['pos_tol'],
                    rot_tol_deg=tols['rot_tol_deg'],
                    scale_tol=tols['scale_tol'],
                    custom_tol=tols['custom_tol'],
                    step_time_tol=tols['step_time_tol'],
                )
            tracks.append(self._finalize_layer_track(pos_tex, rs_tex, custom_tex, custom_step, False))
        return tracks

    def _prepare_single_inputs(self, times, positions, *, rotations, rotators, scales, velocities, alive, custom):
        t = np.asarray(times, dtype=np.float64).reshape(-1)
        if len(t) == 0 or not np.all(np.isfinite(t)) or np.any(np.diff(t) < 0.0):
            raise ValueError('times must be a non-empty finite non-decreasing 1D sequence')
        k = len(t)
        pos = np.asarray(positions, dtype=np.float64).reshape(k, 3)
        if not np.all(np.isfinite(pos)):
            raise ValueError('positions contains non-finite values')

        sc = _normalize_scale3(scales, count=k) if scales is not None else None
        al = np.ones(k, dtype=bool) if alive is None else np.asarray(alive, dtype=bool).reshape(k)

        vel = None
        if velocities is not None:
            v_arr = np.asarray(velocities, dtype=np.float64)
            if not np.all(np.isfinite(v_arr)):
                raise ValueError('velocities contains non-finite values')
            if v_arr.shape in ((k, 3), (k, 2, 3)):
                vel = v_arr
            else:
                raise ValueError(f'velocities must have shape ({k}, 3) or ({k}, 2, 3), got {v_arr.shape}')

        if rotations is not None and rotators is not None:
            raise ValueError('Specify either rotations (quaternions) or rotators (pitch,yaw,roll), not both')
        quats = None
        if rotations is not None:
            quats = canonicalize_quaternions(
                np.asarray(rotations, dtype=np.float64).reshape(k, 4), sequence=True,
            ).astype(np.float64)
        elif rotators is not None:
            r_arr = np.asarray(rotators, dtype=np.float64).reshape(k, 3)
            quats = canonicalize_quaternions(rotators_to_quaternions(r_arr), sequence=True).astype(np.float64)

        cust = None
        if custom is not None:
            cust = np.asarray(custom, dtype=np.float64).reshape(k, 4)
            if not np.all(np.isfinite(cust)):
                raise ValueError('custom contains non-finite values')

        return t, pos, quats, sc, vel, al, cust

    def add_sampled(
        self,
        times,
        positions,
        *,
        rotations=None,
        rotators=None,
        scales=None,
        velocities=None,
        alive=None,
        custom=None,
        custom_interp='linear',
        error_scale=None,
        pos_tol=None,
        rot_tol_deg=None,
        scale_tol=None,
        custom_tol=None,
        step_time_tol=None,
        static_pos_tol=DEFAULT_STATIC_POS_TOL,
        static_rot_tol_deg=DEFAULT_STATIC_ROT_TOL_DEG,
        static_scale_tol=DEFAULT_STATIC_SCALE_TOL,
        static_custom_tol=DEFAULT_STATIC_CUSTOM_TOL,
        max_trans_segments=DEFAULT_MAX_SEGMENTS,
        max_rs_segments=DEFAULT_MAX_SEGMENTS,
        max_seg_angle_deg=150.0,
        max_custom_segments=DEFAULT_MAX_SEGMENTS,
        strict=None,
    ):
        """从离散采样序列自适应拟合单条轨道组并追加，返回 motion_id。"""
        tols = self._resolve_tolerances(
            error_scale=error_scale,
            pos_tol=pos_tol, rot_tol_deg=rot_tol_deg,
            scale_tol=scale_tol, custom_tol=custom_tol,
            step_time_tol=step_time_tol,
            static_pos_tol=static_pos_tol, static_rot_tol_deg=static_rot_tol_deg,
            static_scale_tol=static_scale_tol, static_custom_tol=static_custom_tol,
        )
        t, pos, quats, sc, vel, al, cust = self._prepare_single_inputs(
            times, positions,
            rotations=rotations, rotators=rotators, scales=scales,
            velocities=velocities, alive=alive, custom=custom,
        )
        mid = len(self._motions)
        local_diag = _FitAccumulator()
        tracks = self._fit_single_tracks(
            mid, t, pos,
            quats=quats, scales=sc, velocities=vel, alive=al,
            custom=cust, custom_interp=custom_interp, tols=tols,
            max_trans_segments=max_trans_segments,
            max_rs_segments=max_rs_segments,
            max_seg_angle_deg=max_seg_angle_deg,
            max_custom_segments=max_custom_segments,
            diag_acc=local_diag,
        )
        strict_flag = self.strict if strict is None else bool(strict)
        self._handle_batch_diag(local_diag, strict_flag)
        self._diag.merge(local_diag)
        return self.add_layer_tracks(tracks)

    def set_sampled(self, motion_id, times, positions, **kwargs):
        """从离散采样序列重新拟合并替换指定 motion_id 的轨道组（strict 失败时不覆盖原轨道，成功时同步替换该轨道诊断）。"""
        mid = int(motion_id)
        if mid < 0 or mid > len(self._motions):
            raise IndexError(f'motion_id {mid} out of range [0, {len(self._motions)}]')
        if mid == len(self._motions):
            return self.add_sampled(times, positions, **kwargs)

        tols = self._resolve_tolerances(
            error_scale=kwargs.get('error_scale'),
            pos_tol=kwargs.get('pos_tol'),
            rot_tol_deg=kwargs.get('rot_tol_deg'),
            scale_tol=kwargs.get('scale_tol'),
            custom_tol=kwargs.get('custom_tol'),
            step_time_tol=kwargs.get('step_time_tol'),
            static_pos_tol=kwargs.get('static_pos_tol', DEFAULT_STATIC_POS_TOL),
            static_rot_tol_deg=kwargs.get('static_rot_tol_deg', DEFAULT_STATIC_ROT_TOL_DEG),
            static_scale_tol=kwargs.get('static_scale_tol', DEFAULT_STATIC_SCALE_TOL),
            static_custom_tol=kwargs.get('static_custom_tol', DEFAULT_STATIC_CUSTOM_TOL),
        )
        t, pos, quats, sc, vel, al, cust = self._prepare_single_inputs(
            times, positions,
            rotations=kwargs.get('rotations'),
            rotators=kwargs.get('rotators'),
            scales=kwargs.get('scales'),
            velocities=kwargs.get('velocities'),
            alive=kwargs.get('alive'),
            custom=kwargs.get('custom'),
        )
        local_diag = _FitAccumulator()
        tracks = self._fit_single_tracks(
            mid, t, pos,
            quats=quats, scales=sc, velocities=vel, alive=al,
            custom=cust,
            custom_interp=kwargs.get('custom_interp', 'linear'),
            tols=tols,
            max_trans_segments=kwargs.get('max_trans_segments', DEFAULT_MAX_SEGMENTS),
            max_rs_segments=kwargs.get('max_rs_segments', DEFAULT_MAX_SEGMENTS),
            max_seg_angle_deg=kwargs.get('max_seg_angle_deg', 150.0),
            max_custom_segments=kwargs.get('max_custom_segments', DEFAULT_MAX_SEGMENTS),
            diag_acc=local_diag,
        )
        strict_flag = self.strict if kwargs.get('strict') is None else bool(kwargs.get('strict'))
        self._handle_batch_diag(local_diag, strict_flag)
        self._diag.replace_motion(mid, local_diag)
        self._motions[mid] = tracks
        self._invalidate()
        return mid

    def add_batch(
        self,
        times,
        positions,
        *,
        rotations=None,
        rotators=None,
        scales=None,
        velocities=None,
        alive=None,
        custom=None,
        custom_interp='linear',
        error_scale=None,
        pos_tol=None,
        rot_tol_deg=None,
        scale_tol=None,
        custom_tol=None,
        step_time_tol=None,
        static_pos_tol=DEFAULT_STATIC_POS_TOL,
        static_rot_tol_deg=DEFAULT_STATIC_ROT_TOL_DEG,
        static_scale_tol=DEFAULT_STATIC_SCALE_TOL,
        static_custom_tol=DEFAULT_STATIC_CUSTOM_TOL,
        max_trans_segments=DEFAULT_MAX_SEGMENTS,
        max_rs_segments=DEFAULT_MAX_SEGMENTS,
        max_seg_angle_deg=150.0,
        max_custom_segments=DEFAULT_MAX_SEGMENTS,
        batch_size=4096,
        strict=None,
    ):
        """向量化分块批量拟合 N 条轨道组，返回连续 int64 MotionID 数组。

        广播规则（无 N == F 歧义）：
        - positions: (N, F, 3) 或 (N, 1, 3)（分块前保持原始 dtype 视图，减少十万级峰值内存）
        - 可选数组二维 (F, D) 始终表示所有实例共享的时间序列；逐实例常量请传 (N, 1, D)
        - 批量双切线速度必须显式使用 4D (N, F, 2, 3) 或 (1, F, 2, 3)；3D 始终表示普通速度
        - strict=True 失败时原子回滚，不残留任何半成品轨道组
        """
        t = np.asarray(times, dtype=np.float64).reshape(-1)
        if len(t) == 0 or not np.all(np.isfinite(t)) or np.any(np.diff(t) < 0.0):
            raise ValueError('times must be a non-empty finite non-decreasing 1D sequence')
        f = len(t)

        pos_raw = _as_numeric_view(positions)
        if pos_raw.ndim != 3 or pos_raw.shape[2] != 3 or pos_raw.shape[1] not in (1, f):
            raise ValueError(f'positions must have shape (N, {f}, 3) or (N, 1, 3), got {pos_raw.shape}')
        n = int(pos_raw.shape[0])
        if n == 0:
            return np.empty(0, dtype=np.int64)
        pos_b = np.broadcast_to(pos_raw, (n, f, 3))

        if rotations is not None and rotators is not None:
            raise ValueError('Specify either rotations or rotators, not both')
        rot_b = _broadcast_batch_vec(rotations, n, f, 4, 'rotations') if rotations is not None else None
        eul_b = _broadcast_batch_vec(rotators, n, f, 3, 'rotators') if rotators is not None else None
        scale_b = _broadcast_batch_scales(scales, n, f) if scales is not None else None
        vel_b = _broadcast_batch_velocities(velocities, n, f) if velocities is not None else None
        alive_b = _broadcast_batch_alive(alive, n, f) if alive is not None else None
        custom_b = _broadcast_batch_vec(custom, n, f, 4, 'custom') if custom is not None else None

        interp = str(custom_interp).strip().lower()
        if interp not in ('linear', 'step'):
            raise ValueError(f"custom_interp must be 'linear' or 'step', got {custom_interp!r}")

        tols = self._resolve_tolerances(
            error_scale=error_scale,
            pos_tol=pos_tol, rot_tol_deg=rot_tol_deg,
            scale_tol=scale_tol, custom_tol=custom_tol,
            step_time_tol=step_time_tol,
            static_pos_tol=static_pos_tol, static_rot_tol_deg=static_rot_tol_deg,
            static_scale_tol=static_scale_tol, static_custom_tol=static_custom_tol,
        )
        strict_flag = self.strict if strict is None else bool(strict)
        chunk_sz = max(1, int(batch_size))

        base_id = len(self._motions)
        bounds = self.layer_bounds
        new_motions = [[None] * self._active_layers for _ in range(n)]
        batch_diag = _FitAccumulator()

        # 共享轴快路径检测：若 rotations/scales/custom 在实例维度上为共享广播，避免重复拟合
        rot_shared = rot_b is not None and rot_b.strides[0] == 0
        eul_shared = eul_b is not None and eul_b.strides[0] == 0
        scale_shared = scale_b is not None and scale_b.strides[0] == 0
        custom_shared = custom_b is not None and custom_b.strides[0] == 0
        shared_q_full = None
        if rot_shared:
            r0 = np.ascontiguousarray(rot_b[0], dtype=np.float64)
            if not np.all(np.isfinite(r0)):
                raise ValueError('rotations contains non-finite values')
            shared_q_full = canonicalize_quaternions(r0, sequence=True).astype(np.float64)
        elif eul_shared:
            e0 = np.ascontiguousarray(eul_b[0], dtype=np.float64)
            if not np.all(np.isfinite(e0)):
                raise ValueError('rotators contains non-finite values')
            shared_q_full = canonicalize_quaternions(
                rotators_to_quaternions(e0), sequence=True,
            ).astype(np.float64)
        if scale_shared:
            s0_chk = np.asarray(scale_b[0], dtype=np.float64)
            if not np.all(np.isfinite(s0_chk)):
                raise ValueError('scales contains non-finite values')
            if np.any(s0_chk < 0.0) or np.any(s0_chk > MAX_PACKED_SCALE):
                raise ValueError(f'scales values must be in [0, {int(MAX_PACKED_SCALE)}]')
        if custom_shared:
            c0_chk = np.asarray(custom_b[0], dtype=np.float64)
            if not np.all(np.isfinite(c0_chk)):
                raise ValueError('custom contains non-finite values')

        rs_shared_cache = {}
        custom_shared_cache = {}
        id_q64 = np.asarray(IDENTITY_QUATERNION, dtype=np.float64)

        # 按 chunk_sz 分块处理，分块后再转 float64 并校验，大幅降低十万级峰值内存
        for c_start in range(0, n, chunk_sz):
            c_end = min(n, c_start + chunk_sz)
            m_cnt = c_end - c_start

            pos_c = np.ascontiguousarray(pos_b[c_start:c_end], dtype=np.float64)
            if not np.all(np.isfinite(pos_c)):
                raise ValueError('positions contains non-finite values')

            al_c = np.ones((m_cnt, f), dtype=bool) if alive_b is None else np.ascontiguousarray(alive_b[c_start:c_end], dtype=bool)

            sc_c = None
            if scale_b is not None:
                if scale_shared:
                    sc_c = np.broadcast_to(np.ascontiguousarray(scale_b[0], dtype=np.float64)[None, :, :], (m_cnt, f, 3))
                else:
                    sc_c = np.ascontiguousarray(scale_b[c_start:c_end], dtype=np.float64)
                    if not np.all(np.isfinite(sc_c)):
                        raise ValueError('scales contains non-finite values')
                    if np.any(sc_c < 0.0) or np.any(sc_c > MAX_PACKED_SCALE):
                        raise ValueError(f'scales values must be in [0, {int(MAX_PACKED_SCALE)}]')

            vel_c = None
            if vel_b is not None:
                vel_c = np.ascontiguousarray(vel_b[c_start:c_end], dtype=np.float64)
                if not np.all(np.isfinite(vel_c)):
                    raise ValueError('velocities contains non-finite values')

            cust_c = None
            if custom_b is not None:
                if custom_shared:
                    cust_c = np.broadcast_to(np.ascontiguousarray(custom_b[0], dtype=np.float64)[None, :, :], (m_cnt, f, 4))
                else:
                    cust_c = np.ascontiguousarray(custom_b[c_start:c_end], dtype=np.float64)
                    if not np.all(np.isfinite(cust_c)):
                        raise ValueError('custom contains non-finite values')

            q_c = None
            if shared_q_full is not None:
                q_c = np.broadcast_to(shared_q_full[None, :, :], (m_cnt, f, 4))
            elif rot_b is not None:
                raw_q = np.ascontiguousarray(rot_b[c_start:c_end], dtype=np.float64)
                if not np.all(np.isfinite(raw_q)):
                    raise ValueError('rotations contains non-finite values')
                q_c = _canonicalize_quaternions_batch(raw_q)
            elif eul_b is not None:
                raw_e = np.ascontiguousarray(eul_b[c_start:c_end], dtype=np.float64)
                if not np.all(np.isfinite(raw_e)):
                    raise ValueError('rotators contains non-finite values')
                flat_q = rotators_to_quaternions(raw_e.reshape(-1, 3)).reshape(m_cnt, f, 4)
                q_c = _canonicalize_quaternions_batch(flat_q)

            # 按时间层批处理向量化快路径
            for layer_idx, (t0, t1) in enumerate(bounds):
                is_last_layer = (layer_idx == self._active_layers - 1)
                layer_dur = max(float(np.float32(t1) - np.float32(t0)), 1e-6)
                indices, t_l, head, tail = _layer_samples(t, t0, t1)
                exact_slice = not (head or tail)
                p_l = pos_c[:, indices, :]
                a_l = al_c[:, indices]
                if exact_slice:
                    q_l_all = None if q_c is None else q_c[:, indices, :]
                    s_l_all = None if sc_c is None else sc_c[:, indices, :]
                    c_l_all = None if cust_c is None else cust_c[:, indices, :]
                else:
                    # 只插值缺失端点，保留层内原始样本（包括已对齐到 FP32 层边界的帧）。
                    edges = np.array(([t0] if head else []) + ([t1] if tail else []))
                    left = np.clip(t.searchsorted(edges, side='right') - 1, 0, f - 1)
                    right = np.minimum(left + 1, f - 1)
                    dt = t[right] - t[left]
                    w = np.clip((edges - t[left]) / np.where(dt > 0, dt, 1.), 0., 1.)[None, :, None]
                    p_edge = pos_c[:, left] * (1. - w) + pos_c[:, right] * w
                    a_edge = al_c[:, left]
                    split = int(head)
                    t_l = np.concatenate((edges[:split], t_l, edges[split:]))
                    p_l = np.concatenate((p_edge[:, :split], p_l, p_edge[:, split:]), axis=1)
                    a_l = np.concatenate((a_edge[:, :split], a_l, a_edge[:, split:]), axis=1)

                u_l_f32 = _layer_local_time_f32(t_l, t0, t1)
                any_alive = np.any(a_l, axis=1)
                all_alive = np.all(a_l, axis=1)
                if not exact_slice and alive_b is not None:
                    # 补点跨越死亡边界时，按单条轨道隔离生命周期，禁用全存活缓存。
                    all_alive &= np.all(al_c[:, right], axis=1)

                pos_results = [None] * m_cnt
                pos_diags = [None] * m_cnt

                # 1) 全层隐藏
                for ii in np.flatnonzero(~any_alive):
                    new_motions[c_start + int(ii)][layer_idx] = LayerTrack.hidden()

                # 2) 全层存活 -> 批量静态判断 + 批量 1 段 Hermite 快路径（无显式速度时启用）
                alive_full_ids = np.flatnonzero(all_alive)
                remaining_pos = []
                if len(alive_full_ids) > 0:
                    p_af = p_l[alive_full_ids]  # (K, L, 3)
                    p_span = np.max(np.linalg.norm(p_af - p_af[:, 0:1, :], axis=-1), axis=1)
                    p_drift = np.linalg.norm(p_af[:, -1, :] - p_af[:, 0, :], axis=-1)
                    can_static = (p_span <= tols['pos_tol']) & (p_drift <= tols['static_pos_tol']) & (vel_c is None)
                    for local_k in np.flatnonzero(can_static):
                        ii = int(alive_full_ids[local_k])
                        p_ref = p_af[local_k, 0]
                        p_tex = _make_static_pos_tex(p_ref, 0, LIFE_CLOSED_END)
                        errs = np.linalg.norm(p_tex[0, :3].astype(np.float64) - p_af[local_k], axis=-1)
                        max_err = float(np.max(errs))
                        pos_results[ii] = p_tex
                        pos_diags[ii] = dict(
                            pos_err=max_err,
                            pos_sq_sum=float(np.sum(errs * errs)),
                            pos_count=int(len(errs)),
                            pos_exceeded=(max_err > tols['pos_tol']),
                            worst_time=float(t_l[int(np.argmax(errs))]),
                            segments=0, alive_time_err=0.0, lost_events=0,
                            alive_mismatches=0, knot_conflicts=0,
                        )

                    # 批量 1 段 Hermite 快路径（覆盖全部抛物线 / 匀速 / 平滑三次曲线！）
                    dyn_idx = alive_full_ids[~can_static]
                    if len(dyn_idx) > 0 and vel_c is None and len(t_l) >= 4:
                        p_d = p_l[dyn_idx]  # (D, L, 3)
                        p0_d = p_d[:, 0, :]
                        p1_d = p_d[:, -1, :]
                        interior = (t_l > t0 + 1e-9) & (t_l < t1 - 1e-9)
                        t_int = t_l[interior]
                        u = (t_int - t0) / layer_dur
                        u2 = u * u
                        u3 = u2 * u
                        h00 = 2.0 * u3 - 3.0 * u2 + 1.0
                        h01 = -2.0 * u3 + 3.0 * u2
                        h10 = u3 - 2.0 * u2 + u
                        h11 = u3 - u2
                        a_m = float(np.dot(h10, h10))
                        b_m = float(np.dot(h10, h11))
                        c_m = float(np.dot(h11, h11))
                        det = a_m * c_m - b_m * b_m
                        if det > 1e-12 and (a_m + c_m) ** 2 <= 1e6 * det:
                            res = p_d[:, interior, :] - h00[None, :, None] * p0_d[:, None, :] - h01[None, :, None] * p1_d[:, None, :]
                            rhs0 = np.tensordot(res, h10, axes=([1], [0]))  # (D, 3)
                            rhs1 = np.tensordot(res, h11, axes=([1], [0]))  # (D, 3)
                            vel0_d = ((c_m * rhs0 - b_m * rhs1) / det) / layer_dur
                            vel1_d = ((-b_m * rhs0 + a_m * rhs1) / det) / layer_dur
                            v0_q = encode_velocity(vel0_d)
                            v1_q = encode_velocity(vel1_d)
                            pv_batch = pack_half4_pair(v0_q, v1_q)  # (D, 4)
                            dv0, dv1 = unpack_half4_pair(pv_batch)
                            dvel0 = dv0[:, :3] * dv0[:, 3:4]
                            dvel1 = dv1[:, :3] * dv1[:, 3:4]
                            p0_f32 = clear_neg_zero(p0_d.astype(np.float32))
                            p1_f32 = clear_neg_zero(p1_d.astype(np.float32))
                            pred_all, _, _ = eval_hermite(
                                p0_f32[:, None, :], p1_f32[:, None, :],
                                dvel0[:, None, :], dvel1[:, None, :],
                                np.float32(layer_dur), u_l_f32[None, :, None],
                            )
                            errs_all = np.linalg.norm(pred_all.astype(np.float64) - p_d, axis=-1)
                            max_errs = np.max(errs_all, axis=1)
                            ok1 = max_errs <= tols['pos_tol']
                            for lk in np.flatnonzero(ok1):
                                ii = int(dyn_idx[lk])
                                pt = np.empty((3, 4), dtype=np.float32)
                                pt[0, :3] = p0_f32[lk]
                                pt[0, 3] = np.float32(LIFE_FULL)
                                pt[1] = pv_batch[lk]
                                pt[2, :3] = p1_f32[lk]
                                pt[2, 3] = np.float32(LIFE_FULL)
                                pos_results[ii] = pt
                                pos_diags[ii] = dict(
                                    pos_err=float(max_errs[lk]),
                                    pos_sq_sum=float(np.sum(errs_all[lk] ** 2)),
                                    pos_count=int(len(t_l)),
                                    pos_exceeded=False,
                                    worst_time=float(t_l[int(np.argmax(errs_all[lk]))]),
                                    segments=1, alive_time_err=0.0, lost_events=0,
                                    alive_mismatches=0, knot_conflicts=0,
                                )
                            remaining_pos.extend(dyn_idx[~ok1].tolist())
                        else:
                            remaining_pos.extend(dyn_idx.tolist())
                    else:
                        remaining_pos.extend(dyn_idx.tolist())

                # 部分存活实例加入精准单条拟合队列
                partial_ids = np.flatnonzero(any_alive & (~all_alive))
                remaining_pos.extend(partial_ids.tolist())

                for ii in remaining_pos:
                    p_tex, all_dead_i, p_diag = _fit_position_layer(
                        t, pos_c[ii], al_c[ii], None if vel_c is None else vel_c[ii], t0, t1,
                        pos_tol=tols['pos_tol'],
                        static_pos_tol=tols['static_pos_tol'],
                        max_segments=max_trans_segments,
                        is_last_layer=is_last_layer,
                    )
                    if all_dead_i:
                        new_motions[c_start + ii][layer_idx] = LayerTrack.hidden()
                    else:
                        pos_results[ii] = p_tex
                        pos_diags[ii] = p_diag

                # 3) 向量化独立 RS 快路径（覆盖：全单位、逐实例静态 RS、逐实例单段 RS）
                can_cache_rs = (q_c is None or shared_q_full is not None) and (sc_c is None or scale_shared)
                can_cache_custom = (cust_c is None or custom_shared)
                rs_results = [None] * m_cnt
                rs_diags = [None] * m_cnt
                cust_results = [None] * m_cnt
                cust_steps = [False] * m_cnt
                cust_diags = [None] * m_cnt

                if (not can_cache_rs) and exact_slice and len(alive_full_ids) > 0:
                    k_af = len(alive_full_ids)
                    l_af = len(t_l)
                    q_af = (
                        np.broadcast_to(id_q64[None, None, :], (k_af, l_af, 4))
                        if q_l_all is None else q_l_all[alive_full_ids]
                    )
                    s_af = (
                        np.ones((k_af, l_af, 3), dtype=np.float64)
                        if s_l_all is None else s_l_all[alive_full_ids]
                    )
                    # 3a) 零轨道（单位四元数 + 单位缩放）
                    r_id = _quat_angle_deg_batch(q_af, id_q64)  # (K, L)
                    max_r_id = np.max(r_id, axis=1)
                    s_one = np.max(np.abs(s_af - 1.0), axis=-1)  # (K, L)
                    max_s_one = np.max(s_one, axis=1)
                    r_drift = _quat_angle_deg_batch(q_af[:, 0, :], q_af[:, -1, :])
                    s_drift = np.max(np.abs(s_af[:, 0, :] - s_af[:, -1, :]), axis=-1)
                    end_r_id = np.maximum(r_id[:, 0], r_id[:, -1])
                    end_s_one = np.maximum(s_one[:, 0], s_one[:, -1])

                    is_zero_rs = (
                        (max_r_id <= tols['rot_tol_deg'])
                        & (max_s_one <= tols['scale_tol'])
                        & (r_drift <= tols['static_rot_tol_deg'])
                        & (s_drift <= tols['static_scale_tol'])
                        & (end_r_id <= max(tols['static_rot_tol_deg'], 0.05))
                        & (end_s_one <= max(tols['static_scale_tol'], 1e-3))
                    )
                    for lk in np.flatnonzero(is_zero_rs):
                        ii = int(alive_full_ids[lk])
                        rs_results[ii] = _empty_pixels()
                        rs_diags[ii] = dict(
                            rot_err_deg=float(max_r_id[lk]), rot_exceeded=False,
                            scale_err=float(max_s_one[lk]), scale_exceeded=False,
                            worst_time=float(t_l[int(np.argmax(r_id[lk]))]),
                            segments=0,
                        )

                    # 3b) 逐实例静态 RS（RSLen == 1）
                    rem1_mask = ~is_zero_rs
                    rem1_lks = np.flatnonzero(rem1_mask)
                    if len(rem1_lks) > 0:
                        q_r1 = q_af[rem1_lks]
                        s_r1 = s_af[rem1_lks]
                        r_span = np.max(_quat_angle_deg_batch(q_r1, q_r1[:, 0:1, :]), axis=1)
                        s_span = np.max(np.abs(s_r1 - s_r1[:, 0:1, :]), axis=(1, 2))
                        can_st_rs = (
                            (r_span <= tols['rot_tol_deg'])
                            & (s_span <= tols['scale_tol'])
                            & (r_drift[rem1_lks] <= tols['static_rot_tol_deg'])
                            & (s_drift[rem1_lks] <= tols['static_scale_tol'])
                        )
                        st_pos = np.flatnonzero(can_st_rs)
                        st_accepted = np.zeros(len(rem1_lks), dtype=bool)
                        if len(st_pos) > 0:
                            q0_st = q_r1[st_pos, 0, :]
                            s0_st = s_r1[st_pos, 0, :]
                            packed_st = pack_rotation_scale(q0_st, s0_st, allow_zero_scale=True, canonicalize=True)
                            dq_st, ds_st = unpack_rotation_scale(packed_st)
                            r_err_st = _quat_angle_deg_batch(dq_st[:, None, :], q_r1[st_pos])  # (S, L)
                            s_err_st = np.max(np.abs(ds_st[:, None, :].astype(np.float64) - s_r1[st_pos]), axis=-1)
                            rmax_st = np.max(r_err_st, axis=1)
                            smax_st = np.max(s_err_st, axis=1)
                            ok_st = (rmax_st <= tols['rot_tol_deg']) & (smax_st <= tols['scale_tol'])
                            for j in np.flatnonzero(ok_st):
                                pos_in_r1 = int(st_pos[j])
                                st_accepted[pos_in_r1] = True
                                ii = int(alive_full_ids[rem1_lks[pos_in_r1]])
                                rs_results[ii] = packed_st[j:j + 1]
                                rs_diags[ii] = dict(
                                    rot_err_deg=float(rmax_st[j]), rot_exceeded=False,
                                    scale_err=float(smax_st[j]), scale_exceeded=False,
                                    worst_time=float(t_l[int(np.argmax(r_err_st[j]))]),
                                    segments=0,
                                )

                        # 3c) 逐实例单段动态 RS（RSLen == 2，总转角 <= max_seg_angle_deg）
                        dyn_rs_lks = rem1_lks[~st_accepted]
                        if len(dyn_rs_lks) > 0 and max_rs_segments >= 1:
                            q_dr = q_af[dyn_rs_lks]  # (D, L, 4)
                            s_dr = s_af[dyn_rs_lks]  # (D, L, 3)
                            step_ang = _quat_angle_deg_batch(q_dr[:, :-1, :], q_dr[:, 1:, :])  # (D, L-1)
                            tot_ang = np.sum(step_ang, axis=1)
                            ok_ang = np.flatnonzero(tot_ang <= max_seg_angle_deg)
                            if len(ok_ang) > 0:
                                q_c2 = q_dr[ok_ang]
                                s_c2 = np.clip(s_dr[ok_ang], 0.0, MAX_PACKED_SCALE)
                                d_cnt = len(ok_ang)
                                q0_c = canonicalize_quaternions(q_c2[:, 0, :], sequence=False)
                                q1_raw = canonicalize_quaternions(q_c2[:, -1, :], sequence=False)
                                flip1 = np.sum(q0_c * q1_raw, axis=-1, keepdims=True) < 0.0
                                q1_c = np.where(flip1, -q1_raw, q1_raw)
                                q_pair = np.empty((d_cnt * 2, 4), dtype=np.float64)
                                q_pair[0::2] = q0_c
                                q_pair[1::2] = q1_c
                                s_pair = np.empty((d_cnt * 2, 3), dtype=np.float64)
                                s_pair[0::2] = s_c2[:, 0, :]
                                s_pair[1::2] = s_c2[:, -1, :]
                                packed_d2 = pack_rotation_scale(q_pair, s_pair, allow_zero_scale=True, canonicalize=False)
                                dq_d2, ds_d2 = unpack_rotation_scale(packed_d2)
                                dq0 = dq_d2[0::2].astype(np.float64)  # (D, 4)
                                dq1 = dq_d2[1::2].astype(np.float64)
                                ds0 = ds_d2[0::2]  # (D, 3) float32
                                ds1 = ds_d2[1::2]
                                # 向量化 SLERP (D, L, 4)
                                dots = np.sum(dq0 * dq1, axis=-1)  # (D,)
                                neg_d = dots < 0.0
                                dq1 = np.where(neg_d[:, None], -dq1, dq1)
                                dots = np.where(neg_d, -dots, dots)
                                u_row = u_l_f32.astype(np.float64)[None, :]  # (1, L)
                                pred_q = np.empty((d_cnt, l_af, 4), dtype=np.float64)
                                near = dots > 0.9995
                                if np.any(near):
                                    v_n = dq0[near, None, :] * (1.0 - u_row[:, :, None]) + dq1[near, None, :] * u_row[:, :, None]
                                    pred_q[near] = v_n / np.maximum(np.linalg.norm(v_n, axis=-1, keepdims=True), 1e-12)
                                far = ~near
                                if np.any(far):
                                    th = np.arccos(np.clip(dots[far], -1.0, 1.0))[:, None]  # (F, 1)
                                    inv_s = 1.0 / np.sin(th)
                                    w0 = (np.sin((1.0 - u_row) * th) * inv_s)[:, :, None]
                                    w1 = (np.sin(u_row * th) * inv_s)[:, :, None]
                                    v_f = dq0[far, None, :] * w0 + dq1[far, None, :] * w1
                                    pred_q[far] = v_f / np.maximum(np.linalg.norm(v_f, axis=-1, keepdims=True), 1e-12)
                                pred_s = ds0[:, None, :] * (np.float32(1.0) - u_l_f32[None, :, None]) + ds1[:, None, :] * u_l_f32[None, :, None]
                                r_err2 = _quat_angle_deg_batch(pred_q.astype(np.float32), q_c2)
                                s_err2 = np.max(np.abs(pred_s.astype(np.float64) - s_c2), axis=-1)
                                rmax2 = np.max(r_err2, axis=1)
                                smax2 = np.max(s_err2, axis=1)
                                ok2 = (rmax2 <= tols['rot_tol_deg']) & (smax2 <= tols['scale_tol'])
                                for j in np.flatnonzero(ok2):
                                    ii = int(alive_full_ids[dyn_rs_lks[int(ok_ang[j])]])
                                    rs_results[ii] = packed_d2[2 * j:2 * j + 2]
                                    norm_e = np.maximum(r_err2[j] / max(tols['rot_tol_deg'], 1e-9), s_err2[j] / max(tols['scale_tol'], 1e-9))
                                    rs_diags[ii] = dict(
                                        rot_err_deg=float(rmax2[j]), rot_exceeded=False,
                                        scale_err=float(smax2[j]), scale_exceeded=False,
                                        worst_time=float(t_l[int(np.argmax(norm_e))]),
                                        segments=1,
                                    )

                # 4) 向量化独立常量 Custom 快路径（linear / step 均支持）
                if (not can_cache_custom) and (cust_c is not None) and exact_slice and len(alive_full_ids) > 0:
                    c_af = c_l_all[alive_full_ids]  # (K, L, 4)
                    if interp == 'step':
                        if not is_last_layer:
                            c_step_af = clear_neg_zero(c_af[:, :-1, :].astype(np.float32))
                        else:
                            c_step_af = clear_neg_zero(c_af.astype(np.float32))
                        if c_step_af.shape[1] > 0:
                            is_const_c = np.all(c_step_af == c_step_af[:, 0:1, :], axis=(1, 2))
                            for lk in np.flatnonzero(is_const_c):
                                ii = int(alive_full_ids[lk])
                                cust_results[ii] = c_step_af[lk, 0:1, :].copy()
                                cust_steps[ii] = False
                                cust_diags[ii] = dict(
                                    custom_err=0.0, custom_exceeded=False,
                                    custom_time_err=0.0, lost_transitions=0,
                                    worst_time=float(t0), segments=0,
                                )
                    else:
                        c_span = np.max(np.abs(c_af - c_af[:, 0:1, :]), axis=(1, 2))
                        c_drift = np.max(np.abs(c_af[:, -1, :] - c_af[:, 0, :]), axis=-1)
                        can_st_c = (c_span <= tols['custom_tol']) & (c_drift <= tols['static_custom_tol'])
                        for lk in np.flatnonzero(can_st_c):
                            ii = int(alive_full_ids[lk])
                            c0 = clear_neg_zero(c_af[lk, 0:1, :].astype(np.float32))
                            errs_c = np.max(np.abs(c0.astype(np.float64) - c_af[lk]), axis=-1)
                            cerr = float(np.max(errs_c))
                            cust_results[ii] = c0
                            cust_steps[ii] = False
                            cust_diags[ii] = dict(
                                custom_err=cerr, custom_exceeded=(cerr > tols['custom_tol']),
                                custom_time_err=0.0, lost_transitions=0,
                                worst_time=float(t_l[int(np.argmax(errs_c))]), segments=0,
                            )

                # 5) 汇总每实例 RS & Custom（命中快路径/共享缓存直接复用，仅剩余复杂轨调用逐条拟合）
                for ii in np.flatnonzero(any_alive):
                    ii = int(ii)
                    if new_motions[c_start + ii][layer_idx] is not None:
                        continue
                    mid = base_id + c_start + ii
                    is_full_al = bool(all_alive[ii])

                    if rs_results[ii] is not None:
                        rs_tex, rs_diag = rs_results[ii], rs_diags[ii]
                    elif can_cache_rs and is_full_al and layer_idx in rs_shared_cache:
                        rs_tex, rs_diag = rs_shared_cache[layer_idx]
                    else:
                        rs_tex, rs_diag = _fit_rs_layer(
                            t,
                            None if q_c is None else q_c[ii],
                            None if sc_c is None else sc_c[ii],
                            al_c[ii], t0, t1,
                            rot_tol_deg=tols['rot_tol_deg'],
                            scale_tol=tols['scale_tol'],
                            static_rot_tol_deg=tols['static_rot_tol_deg'],
                            static_scale_tol=tols['static_scale_tol'],
                            max_seg_angle_deg=max_seg_angle_deg,
                            max_segments=max_rs_segments,
                        )
                        if can_cache_rs and is_full_al:
                            rs_shared_cache[layer_idx] = rs_tex, rs_diag

                    if cust_results[ii] is not None:
                        cust_tex, cust_step, cust_diag = cust_results[ii], cust_steps[ii], cust_diags[ii]
                    elif can_cache_custom and is_full_al and layer_idx in custom_shared_cache:
                        cust_tex, cust_step, cust_diag = custom_shared_cache[layer_idx]
                    else:
                        cust_tex, cust_step, cust_diag = _fit_custom_layer(
                            t,
                            None if cust_c is None else cust_c[ii],
                            al_c[ii], t0, t1,
                            custom_interp=interp,
                            custom_tol=tols['custom_tol'],
                            static_custom_tol=tols['static_custom_tol'],
                            step_time_tol=tols['step_time_tol'],
                            max_segments=max_custom_segments,
                            is_last_layer=is_last_layer,
                        )
                        if can_cache_custom and is_full_al:
                            custom_shared_cache[layer_idx] = cust_tex, cust_step, cust_diag

                    batch_diag.record(
                        mid, layer_idx, pos_diags[ii], rs_diag, cust_diag,
                        pos_tol=tols['pos_tol'],
                        rot_tol_deg=tols['rot_tol_deg'],
                        scale_tol=tols['scale_tol'],
                        custom_tol=tols['custom_tol'],
                        step_time_tol=tols['step_time_tol'],
                    )
                    new_motions[c_start + ii][layer_idx] = self._finalize_layer_track(
                        pos_results[ii], rs_tex, cust_tex, cust_step, False,
                    )

        # 原子提交：strict=True 抛异常时不修改 self._motions
        self._handle_batch_diag(batch_diag, strict_flag)
        self._diag.merge(batch_diag)
        self._motions.extend(new_motions)
        self._invalidate()
        return np.arange(base_id, base_id + n, dtype=np.int64)

    def add_callable(self, fn, *, sample_fps=60.0, **fit_kwargs):
        """通过回调函数 fn(t) 采样并自适应拟合轨道组。

        fn(t) 接收 1D 时间数组 t，返回 dict：必须含 'pos'，可选 'rot'/'rotator'/'scale'/'vel'/'alive'/'custom'。
        """
        n_samples = max(2, int(math.ceil(self.total_duration * float(sample_fps))) + 1)
        t = np.linspace(0.0, self.total_duration, n_samples, dtype=np.float64)
        knots = np.array([b[0] for b in self.layer_bounds] + [self.total_duration], dtype=np.float64)
        t = np.unique(np.concatenate((t, knots)))

        try:
            data = fn(t)
            if not isinstance(data, dict) or 'pos' not in data:
                raise TypeError('callable must return a dict containing "pos"')
            if np.asarray(data['pos']).shape[0] != len(t):
                raise ValueError('batch shape mismatch')
        except Exception:
            rows = [fn(float(ti)) for ti in t]
            keys = rows[0].keys()
            data = {k: np.asarray([r[k] for r in rows]) for k in keys}

        return self.add_sampled(
            t,
            data['pos'],
            rotations=data.get('rot'),
            rotators=data.get('rotator'),
            scales=data.get('scale'),
            velocities=data.get('vel'),
            alive=data.get('alive'),
            custom=data.get('custom'),
            **fit_kwargs,
        )

    def _pack_layer_flat(self, layer_idx, *, deduplicate=True):
        """将单层按三轨独立去重打平为一维 (TexelCount, 4) float32 数组。"""
        n_m = len(self._motions)
        if 1 + n_m > MAX_TEXELS_PER_LAYER:
            raise ValueError(f'MotionCount {n_m} exceeds single-layer address capacity {MAX_TEXELS_PER_LAYER - 1}')

        header_a = pack_header_flags(VERSION_NUMBER, self._active_layers, relative=self.is_relative)
        header = np.array(
            [[self.total_duration, self.chunk_duration, float(n_m), float(header_a)]],
            dtype=np.float32,
        )
        meta = np.zeros((n_m, 4), dtype=np.float32)
        chunks = [header, meta]
        cursor = 1 + n_m

        pos_cache = {}
        rs_cache = {}
        custom_cache = {}
        saved = dict(pos=0, rs=0, custom=0)

        def _alloc(pixels, key, cache, bucket_name):
            nonlocal cursor
            plen = len(pixels)
            if plen == 0:
                return 0
            if deduplicate:
                addr = cache.get(key)
                if addr is not None:
                    saved[bucket_name] += plen
                    return addr
            addr = cursor
            end = addr + plen
            if end > MAX_TEXELS_PER_LAYER:
                raise ValueError(
                    f'Layer {layer_idx} end address {end} exceeds MAX_TEXELS_PER_LAYER ({MAX_TEXELS_PER_LAYER})'
                )
            chunks.append(pixels)
            cursor = end
            if deduplicate:
                cache[key] = addr
            return addr

        for mid in range(n_m):
            track = self._motions[mid][layer_idx]
            if track.is_hidden():
                continue
            p_addr = _alloc(track.pos, track.pos_key(), pos_cache, 'pos')
            rs_addr = _alloc(track.rs, track.rs_key(), rs_cache, 'rs')
            c_addr = _alloc(track.custom, track.custom_key(), custom_cache, 'custom')
            signed_c = -float(c_addr) if (track.custom_step and len(track.custom) >= 2 and c_addr > 0) else float(c_addr)
            meta[mid] = (
                float(p_addr),
                float(rs_addr),
                signed_c,
                float(pack_metadata_lengths(len(track.pos), len(track.rs), len(track.custom))),
            )

        return np.vstack(chunks), saved

    def pack_layers(self, *, width=None, deduplicate=True):
        """将每个有效层各自打成最紧凑的 (H_k, W, 4) float32 图像列表（与容器形态解耦）。"""
        flats = [self._pack_layer_flat(idx, deduplicate=deduplicate)[0] for idx in range(self._active_layers)]
        max_texels = max((len(f) for f in flats), default=1)
        w = choose_layer_width(max_texels, preferred_width=width)

        layers = []
        for flat in flats:
            h = max(1, int(math.ceil(len(flat) / w)))
            if w * h > MAX_TEXELS_PER_LAYER:
                raise ValueError(f'Layer {w}x{h} exceeds MAX_TEXELS_PER_LAYER ({MAX_TEXELS_PER_LAYER})')
            img = np.zeros((h * w, 4), dtype=np.float32)
            img[:len(flat)] = flat
            layers.append(img.reshape(h, w, 4))
        return layers

    def pack_array(self, *, width=None, deduplicate=True, min_slices=2):
        """打包为统一尺寸的 (ArraySize, max_H, W, 4) float32 数组，供 Texture2DArray / DDS 使用。"""
        compact = self.pack_layers(width=width, deduplicate=deduplicate)
        w = compact[0].shape[1]
        max_h = max(layer.shape[0] for layer in compact)
        if w * max_h > MAX_TEXELS_PER_LAYER:
            raise ValueError(f'Uniform layer {w}x{max_h} exceeds MAX_TEXELS_PER_LAYER ({MAX_TEXELS_PER_LAYER})')

        slices = max(len(compact), int(min_slices))
        if slices > MAX_ARRAY_SLICES:
            raise ValueError(f'ArraySize {slices} exceeds MAX_ARRAY_SLICES ({MAX_ARRAY_SLICES})')

        out = np.zeros((slices, max_h, w, 4), dtype=np.float32)
        for idx, layer in enumerate(compact):
            out[idx, :layer.shape[0], :, :] = layer
        return out

    def to_dds(self, path, *, width=None, deduplicate=True):
        """打包并写入 DX10 多层 RGBA32F `.dds` 文件。"""
        arr = self.pack_array(width=width, deduplicate=deduplicate, min_slices=2)
        return write_dds(path, arr)

    def save_asset(self, asset_path, *, dds_path=None, width=None, deduplicate=True, save=True):
        """导出并导入为 UE `UTexture2DArray` 资产（惰性加载 mineprep.motion）。"""
        from mineprep.motion import save_motion_texture
        return save_motion_texture(
            self, asset_path, dds_path=dds_path, width=width, deduplicate=deduplicate, save=save,
        )

    @classmethod
    def from_array(cls, array):
        """从已打包的 (Slices, H, W, 4) float32 数组无损重建可编辑轨道像素与采样曲线（重打包时若未指定 width 可能重选布局）。"""
        arr = np.asarray(array, dtype=np.float32)
        if arr.ndim != 4 or arr.shape[3] != 4:
            raise ValueError(f'Expected 4D array (Slices, H, W, 4), got {arr.shape}')
        header = arr[0, 0, 0]
        if not np.all(np.isfinite(header)):
            raise ValueError('SparseMotion header contains non-finite values')
        total_duration = float(header[0])
        chunk_duration = float(header[1])
        if header[2] < 0.0:
            raise ValueError(f'Invalid negative MotionCount in header: {header[2]}')
        motion_count = int(np.uint32(header[2]))
        version, active_layers, is_relative, _ = unpack_header_flags(header[3])
        if version != VERSION_NUMBER:
            raise ValueError(f'Unsupported SparseMotion version {version}, expected {VERSION_NUMBER}')
        if arr.shape[0] < active_layers:
            raise ValueError(f'Array has {arr.shape[0]} slices, fewer than active_layers {active_layers}')

        motion = cls(
            total_duration,
            chunk_duration=chunk_duration,
            space='relative' if is_relative else 'absolute',
            _active_layers=active_layers,
        )
        motion._diag.mark_unavailable(
            'Fit report unavailable for motions reloaded from DDS/array without source samples.'
        )

        flats = [arr[idx].reshape(-1, 4) for idx in range(active_layers)]
        flat_len = int(arr.shape[1] * arr.shape[2])
        if 1 + motion_count > flat_len:
            raise ValueError(f'Header MotionCount {motion_count} exceeds layer capacity {flat_len - 1}')

        def _slice_checked(flat_layer, addr, length, mid_i, l_i, name):
            if length == 0:
                return _empty_pixels()
            if addr < 0 or addr + length > flat_len:
                raise ValueError(
                    f'Motion {mid_i} layer {l_i} {name} slice [{addr}:{addr + length}] '
                    f'out of bounds for layer texels {flat_len}'
                )
            return flat_layer[addr:addr + length].copy()

        for mid in range(motion_count):
            tracks = []
            for idx in range(active_layers):
                flat = flats[idx]
                mr = flat[1 + mid]
                if not np.all(np.isfinite(mr)):
                    raise ValueError(f'Motion {mid} layer {idx} metadata contains non-finite values')
                pos_len, rs_len, custom_len = unpack_metadata_lengths(mr[3])
                if pos_len == 0 and rs_len == 0 and custom_len == 0:
                    tracks.append(LayerTrack.hidden())
                    continue
                if pos_len not in (0, 1) and (pos_len < 3 or pos_len % 2 == 0):
                    raise ValueError(f'Motion {mid} layer {idx} invalid pos_len={pos_len}')
                p_addr = int(np.uint32(abs(float(mr[0]))))
                rs_addr = int(np.uint32(abs(float(mr[1]))))
                c_step = float(mr[2]) < 0.0
                c_addr = int(np.uint32(abs(float(mr[2]))))
                tracks.append(LayerTrack(
                    _slice_checked(flat, p_addr, pos_len, mid, idx, 'position'),
                    _slice_checked(flat, rs_addr, rs_len, mid, idx, 'rs'),
                    _slice_checked(flat, c_addr, custom_len, mid, idx, 'custom'),
                    custom_step=c_step,
                ))
            motion._motions.append(tracks)
        return motion

    @classmethod
    def from_dds(cls, path):
        """从 DX10 RGBA32F `.dds` 文件无损读回编码像素与采样曲线，重建可编辑 SparseMotion v2。"""
        return cls.from_array(read_dds(path))

    def sample(self, motion_id, time, *, loop=False):
        """在 CPU 上按与参考 HLSL 1:1 相同的逻辑采样指定轨道组。"""
        if self._cached_layers is None:
            self._cached_layers = self.pack_layers(deduplicate=True)
        return sample_layers(self._cached_layers, motion_id, time, loop=loop)

    def fit_report(self, *, top=10):
        """返回结构化拟合诊断报告（最大误差、RMS、超限数、事件丢失数与 top 最差条目）。"""
        return self._diag.to_dict(motions=self.motion_count, layers=self._active_layers, top=top)

    def max_displacement(
        self,
        *,
        mesh_half_extent=50.0,
        padding=20.0,
        max_amplitude=1.0,
        max_base_scale=1.0,
    ):
        """计算保守的 WPO 单轴最大位移上界（cm），对 Hermite 三次曲线求解析极值。"""
        ext = np.asarray(mesh_half_extent, dtype=np.float64)
        if ext.ndim == 0:
            half_ext = np.array([float(ext)] * 3, dtype=np.float64)
        else:
            half_ext = ext.reshape(3)
        half_ext = np.maximum(half_ext, 0.0)

        bs = np.asarray(max_base_scale, dtype=np.float64)
        base_scale = np.array([float(bs)] * 3, dtype=np.float64) if bs.ndim == 0 else bs.reshape(3)
        base_scale = np.maximum(base_scale, 0.0)
        amp = max(0.0, float(max_amplitude))

        bounds = self.layer_bounds
        max_disp = 0.0
        has_active = False

        for tracks in self._motions:
            for layer_idx, track in enumerate(tracks):
                if track.is_hidden():
                    continue
                t0, t1 = bounds[layer_idx]
                layer_dur = max(t1 - t0, 1e-6)

                # 1. Position 解析最大绝对位移
                pos_max = np.zeros(3, dtype=np.float64)
                track_active = False
                n_pos = len(track.pos)
                if n_pos == 0:
                    track_active = True
                elif n_pos == 1:
                    st, et = unpack_lifetime(track.pos[0, 3])
                    if st < et:
                        track_active = True
                        pos_max = np.abs(track.pos[0, :3].astype(np.float64))
                else:
                    seg_count = (n_pos - 1) >> 1
                    seg_dur = layer_dur / float(seg_count)
                    for seg in range(seg_count):
                        p0_tex = track.pos[seg * 2]
                        st, et = unpack_lifetime(p0_tex[3])
                        if st >= et:
                            continue
                        track_active = True
                        p1_tex = track.pos[seg * 2 + 2]
                        act_span = (min(et, LIFE_MAX_TICK) - st) / float(LIFE_MAX_TICK)
                        if act_span <= 1e-6:
                            pt = p1_tex[:3] if st >= LIFE_MAX_TICK else p0_tex[:3]
                            pos_max = np.maximum(pos_max, np.abs(pt.astype(np.float64)))
                        else:
                            pv_tex = track.pos[seg * 2 + 1]
                            v0_e, v1_e = unpack_half4_pair(pv_tex)
                            v0 = v0_e[:3].astype(np.float64) * float(v0_e[3])
                            v1 = v1_e[:3].astype(np.float64) * float(v1_e[3])
                            seg_max = _hermite_segment_abs_max(
                                p0_tex[:3], p1_tex[:3], v0, v1, seg_dur * act_span,
                            )
                            pos_max = np.maximum(pos_max, seg_max)

                if not track_active:
                    continue
                has_active = True

                # 2. Rotation + Scale 顶点位移保守上界
                if len(track.rs) == 0:
                    s_eff = base_scale
                    rs_extra = np.abs(s_eff - 1.0) * half_ext
                else:
                    qs, ss = unpack_rotation_scale(track.rs)
                    s_eff_all = ss.astype(np.float64) * base_scale[None, :]
                    if len(track.rs) == 1:
                        mat = quaternion_matrices(qs[0:1])[0] * s_eff_all[0][None, :] - np.eye(3)
                        rs_extra = np.abs(mat) @ half_ext
                    else:
                        all_id = bool(np.max(_quat_angle_deg_batch(qs, IDENTITY_QUATERNION)) <= 1e-3)
                        s_max = np.max(s_eff_all, axis=0)
                        if all_id:
                            s_min = np.min(s_eff_all, axis=0)
                            rs_extra = np.maximum(np.abs(s_max - 1.0), np.abs(s_min - 1.0)) * half_ext
                        else:
                            radius = float(np.linalg.norm(s_max * half_ext))
                            rs_extra = radius + half_ext

                # 相对模式下基础旋转可能把位移转到任意轴，取 3D 向量范数作保守上界
                if self.is_relative:
                    pos_term = float(np.linalg.norm(pos_max)) * amp
                    track_max = float(np.max(pos_term + rs_extra))
                else:
                    track_max = float(np.max(pos_max * amp + rs_extra))
                if track_max > max_disp:
                    max_disp = track_max

        if not has_active:
            return 0.0
        return float(math.ceil(max_disp + max(0.0, float(padding))))

    def stats(self, *, width=None, deduplicate=True):
        """返回打包尺寸、显存、填充浪费率、峰值层、分轨去重节省与拟合摘要。"""
        packed = [self._pack_layer_flat(idx, deduplicate=deduplicate) for idx in range(self._active_layers)]
        flats = [f for f, _ in packed]
        pos_saved = sum(s['pos'] for _, s in packed)
        rs_saved = sum(s['rs'] for _, s in packed)
        custom_saved = sum(s['custom'] for _, s in packed)
        dedup_saved = pos_saved + rs_saved + custom_saved

        layer_texels = [len(f) for f in flats]
        max_texels = max(layer_texels, default=1)
        peak_layer = int(np.argmax(layer_texels)) if layer_texels else 0
        w = choose_layer_width(max_texels, preferred_width=width)
        heights = [max(1, int(math.ceil(n / w))) for n in layer_texels]
        max_h = max(heights) if heights else 1
        array_slices = max(len(flats), 2)

        total_used = sum(layer_texels)
        allocated_texels = array_slices * max_h * w
        padding_ratio = (allocated_texels - total_used) / float(allocated_texels) if allocated_texels > 0 else 0.0
        vram_bytes = allocated_texels * 16
        compact_bytes = sum(h * w * 16 for h in heights)
        denom = max(1, self.motion_count * self._active_layers)

        report = self.fit_report(top=0)
        return dict(
            version=ENCODING_VERSION,
            space=self.space,
            motions=self.motion_count,
            instances=self.motion_count,
            total_duration=self.total_duration,
            chunk_duration=self.chunk_duration,
            active_layers=self._active_layers,
            array_slices=array_slices,
            width=w,
            height=max_h,
            layer_heights=heights,
            peak_layer=peak_layer,
            used_texels=total_used,
            allocated_texels=allocated_texels,
            padding_ratio=padding_ratio,
            avg_texels_per_motion_layer=total_used / denom,
            pos_saved_texels=pos_saved,
            rs_saved_texels=rs_saved,
            custom_saved_texels=custom_saved,
            dedup_saved_texels=dedup_saved,
            vram_mb=vram_bytes / (1024.0 * 1024.0),
            compact_mb=compact_bytes / (1024.0 * 1024.0),
            fit_ok=report['ok'],
            failed_tracks=report.get('failed_tracks', 0),
            lost_events=report.get('lost_events', 0),
        )


# ---------------------------------------------------------------------------
# 参考 HLSL（核心解码器 + Niagara GPU v2 双模式 + LowPolyModel 轻量测试）
# ---------------------------------------------------------------------------

SPARSE_MOTION_HLSL = """struct SparseMotionSampler {
    float4 LoadTexel(Texture2DArray Atlas, uint Addr, uint Layer, uint WidthMask, uint WidthShift) {
        return Atlas.Load(int4(Addr & WidthMask, Addr >> WidthShift, Layer, 0));
    }
    void UnpackHalf4Pair(float4 Packed, out float4 Low, out float4 High) {
        uint4 p = asuint(Packed) - 0x00800000u;
        Low  = f16tof32(p & 0xFFFFu);
        High = f16tof32(p >> 16u);
    }
    void UnpackRotationScale(float4 Packed, out float4 OutQuat, out float3 OutScale) {
        uint4 Bits = asuint(Packed) - 0x00800000u;
        OutQuat = normalize(f16tof32(Bits >> 16u));
        uint Comp = Bits.w & 0xFFFFu;
        OutScale = f16tof32(Bits.xyz & 0xFFFFu) + float3(
            float( Comp         & 31u),
            float((Comp >>  5u) & 31u),
            float((Comp >> 10u) & 31u)
        );
    }
    void EvalHermite(float3 P0, float3 P1, float3 Vel0, float3 Vel1, float Dt, float T,
                     out float3 OutPos, out float3 OutVel, out float3 OutAcc) {
        float3 M0    = Vel0 * Dt;
        float3 M1    = Vel1 * Dt;
        float3 D     = P1 - P0;
        float3 A     = M0 + M1 - 2.0 * D;
        float3 B     = 3.0 * D - 2.0 * M0 - M1;
        float  InvDt = rcp(max(Dt, 1e-6));
        OutPos = P0 + T * (M0 + T * (B + T * A));
        OutVel = (M0 + T * (2.0 * B + 3.0 * T * A)) * InvDt;
        OutAcc = (2.0 * B + 6.0 * T * A) * (InvDt * InvDt);
    }
    float4 QuatSlerp(float4 Q0, float4 Q1, float T) {
        float CosTheta = dot(Q0, Q1);
        if (CosTheta < 0.0) { Q1 = -Q1; CosTheta = -CosTheta; }
        if (CosTheta > 0.9995) { return normalize(lerp(Q0, Q1, T)); }
        float Theta  = acos(clamp(CosTheta, -1.0, 1.0));
        float InvSin = rcp(sin(Theta));
        return normalize(Q0 * (sin((1.0 - T) * Theta) * InvSin)
                       + Q1 * (sin(T * Theta) * InvSin));
    }
    float4 QuatMul(float4 A, float4 B) {
        return float4(
            A.w * B.xyz + B.w * A.xyz + cross(A.xyz, B.xyz),
            A.w * B.w - dot(A.xyz, B.xyz)
        );
    }
    float3 RotateByQuat(float3 V, float4 Q) {
        float3 T = 2.0 * cross(Q.xyz, V);
        return V + Q.w * T + cross(Q.xyz, T);
    }
    void Sample(
        Texture2DArray Atlas,
        uint MotionID,
        float Time,
        bool bLoop,
        out bool   OutActive,
        out bool   OutIsRelative,
        out float3 OutPos,
        out float4 OutRot,
        out float3 OutScale,
        out float3 OutVel,
        out float3 OutAcc,
        out float4 OutCustom)
    {
        OutActive     = false;
        OutIsRelative = false;
        OutPos        = 0.0;
        OutRot        = float4(0.0, 0.0, 0.0, 1.0);
        OutScale      = float3(1.0, 1.0, 1.0);
        OutVel        = 0.0;
        OutAcc        = 0.0;
        OutCustom     = 0.0;

        uint W, H, LayerCount;
        Atlas.GetDimensions(W, H, LayerCount);
        if (W == 0u || LayerCount == 0u) return;

        uint WidthMask  = W - 1u;
        uint WidthShift = firstbithigh(W);

        float4 Header        = Atlas.Load(int4(0, 0, 0, 0));
        float  TotalDuration = max(Header.x, 1e-6);
        float  ChunkDuration = max(Header.y, 1e-6);
        uint   MotionCount   = (uint)Header.z;
        uint   HeaderA       = (uint)Header.w;
        uint   Version       = HeaderA & 255u;
        uint   ActiveLayers  = (HeaderA >> 8u) & 1023u;
        OutIsRelative        = ((HeaderA >> 18u) & 1u) != 0u;
        if (Version != 2u || ActiveLayers == 0u || ActiveLayers > LayerCount) return;
        if (MotionID >= MotionCount) return;

        float PlayTime;
        if (bLoop) {
            PlayTime = Time - floor(Time / TotalDuration) * TotalDuration;
            if (PlayTime >= TotalDuration || PlayTime < 0.0) PlayTime = 0.0;
        } else {
            PlayTime = clamp(Time, 0.0, TotalDuration);
        }

        uint Layer = min((uint)floor(PlayTime / ChunkDuration), ActiveLayers - 1u);
        if (Layer + 1u < ActiveLayers && PlayTime >= float(Layer + 1u) * ChunkDuration) Layer += 1u;
        if (Layer > 0u && PlayTime < float(Layer) * ChunkDuration) Layer -= 1u;

        float LayerStart    = float(Layer) * ChunkDuration;
        float LayerEnd      = (Layer + 1u == ActiveLayers) ? TotalDuration : (float(Layer + 1u) * ChunkDuration);
        float LayerDuration = max(LayerEnd - LayerStart, 1e-6);
        float LocalTime     = saturate((PlayTime - LayerStart) / LayerDuration);

        float4 MetaRaw    = LoadTexel(Atlas, 1u + MotionID, Layer, WidthMask, WidthShift);
        uint   PackedLens = (uint)MetaRaw.w;
        if (PackedLens == 0u) return;

        uint PosAddr     = (uint)abs(MetaRaw.x);
        uint RSAddr      = (uint)abs(MetaRaw.y);
        bool bCustomStep = (MetaRaw.z < 0.0);
        uint CustomAddr  = (uint)abs(MetaRaw.z);
        uint PosLen      =  PackedLens         & 255u;
        uint RSLen       = (PackedLens >>  8u) & 255u;
        uint CustomLen   = (PackedLens >> 16u) & 255u;

        if (PosLen == 0u) {
            OutActive = true;
        } else if (PosLen == 1u) {
            float4 P0Tex = LoadTexel(Atlas, PosAddr, Layer, WidthMask, WidthShift);
            uint Life    = (uint)P0Tex.w;
            uint Start   = Life & 4095u;
            uint End     = (Life >> 12u) & 4095u;
            uint Tick    = min((uint)floor(LocalTime * 4094.0 + 1e-3), 4094u);
            if (Tick < Start || Tick >= End) return;
            OutActive = true;
            OutPos    = P0Tex.xyz;
        } else {
            uint  SegCount = (PosLen - 1u) >> 1u;
            float Frame    = LocalTime * float(SegCount);
            uint  I        = min((uint)floor(Frame), SegCount - 1u);
            float Alpha    = saturate(Frame - float(I));

            float4 P0Tex = LoadTexel(Atlas, PosAddr + I * 2u, Layer, WidthMask, WidthShift);
            uint   Life  = (uint)P0Tex.w;
            uint   Start = Life & 4095u;
            uint   End   = (Life >> 12u) & 4095u;
            uint   Tick  = min((uint)floor(Alpha * 4094.0 + 1e-3), 4094u);
            if (Tick < Start || Tick >= End) return;

            OutActive = true;
            float4 PVTex = LoadTexel(Atlas, PosAddr + I * 2u + 1u, Layer, WidthMask, WidthShift);
            float4 P1Tex = LoadTexel(Atlas, PosAddr + I * 2u + 2u, Layer, WidthMask, WidthShift);

            float ActiveStart = float(Start) / 4094.0;
            float ActiveEnd   = float(min(End, 4094u)) / 4094.0;
            float ActiveSpan  = ActiveEnd - ActiveStart;
            if (ActiveSpan <= 1e-6) {
                OutPos = (Start >= 4094u) ? P1Tex.xyz : P0Tex.xyz;
            } else {
                float4 V0, V1;
                UnpackHalf4Pair(PVTex, V0, V1);
                float ActiveAlpha = saturate((Alpha - ActiveStart) / ActiveSpan);
                float ActiveDt    = (LayerDuration / float(SegCount)) * ActiveSpan;
                EvalHermite(P0Tex.xyz, P1Tex.xyz, V0.xyz * V0.w, V1.xyz * V1.w,
                            ActiveDt, ActiveAlpha, OutPos, OutVel, OutAcc);
            }
        }

        if (RSLen == 1u) {
            float4 RS0 = LoadTexel(Atlas, RSAddr, Layer, WidthMask, WidthShift);
            UnpackRotationScale(RS0, OutRot, OutScale);
        } else if (RSLen >= 2u) {
            uint  RSSeg   = RSLen - 1u;
            float RSFrame = LocalTime * float(RSSeg);
            uint  RSI     = min((uint)floor(RSFrame), RSSeg - 1u);
            float RSAlpha = saturate(RSFrame - float(RSI));
            float4 RS0    = LoadTexel(Atlas, RSAddr + RSI,      Layer, WidthMask, WidthShift);
            float4 RS1    = LoadTexel(Atlas, RSAddr + RSI + 1u, Layer, WidthMask, WidthShift);
            float4 Q0, Q1;
            float3 S0, S1;
            UnpackRotationScale(RS0, Q0, S0);
            UnpackRotationScale(RS1, Q1, S1);
            OutRot   = QuatSlerp(Q0, Q1, RSAlpha);
            OutScale = lerp(S0, S1, RSAlpha);
        }

        if (CustomLen == 1u) {
            OutCustom = LoadTexel(Atlas, CustomAddr, Layer, WidthMask, WidthShift);
        } else if (CustomLen >= 2u) {
            if (bCustomStep) {
                uint CI = min((uint)floor(LocalTime * float(CustomLen) + 1e-3), CustomLen - 1u);
                OutCustom = LoadTexel(Atlas, CustomAddr + CI, Layer, WidthMask, WidthShift);
            } else {
                uint  CSeg   = CustomLen - 1u;
                float CFrame = LocalTime * float(CSeg);
                uint  CI     = min((uint)floor(CFrame), CSeg - 1u);
                float CAlpha = saturate(CFrame - float(CI));
                float4 C0    = LoadTexel(Atlas, CustomAddr + CI,      Layer, WidthMask, WidthShift);
                float4 C1    = LoadTexel(Atlas, CustomAddr + CI + 1u, Layer, WidthMask, WidthShift);
                OutCustom    = lerp(C0, C1, CAlpha);
            }
        }
    }
};
SparseMotionSampler sparseMotion;
"""


SPARSE_MOTION_NIAGARA_HLSL = """// SparseMotion v2 (sparse-motion-f32-2) — Niagara GPU Dual-Mode (Exact Replay + Physics Follow / Auto Critical Damping)
// Inputs:
//   TexArray (Texture2DArray), MotionID (int, <0 skips & keeps In/PreviousActive),
//   Time (float), TimeOffset (float), PlayRate (float, 0=pause), Amplitude (float, default 1.0),
//   bLoop (bool), SpaceMode (int: 0=Auto, 1=Abs, 2=RelActor, 3=RelLocal),
//   BasePos (Vector, Local), BaseRot (Quat, Local), BaseScale (Vector),
//   InPos (Vector, Local), InVel (Vector, Local), InRot (Quat, Local), InScale (Vector), PreviousActive (bool),
//   bPhysicsFollow (bool), Stiffness (float), Damping (float, <0 auto critical damping), FollowWeight (float), DeltaTime (float)
// Outputs:
//   OutActive (bool, wire to Particles.VisibilityTag e.g. OutActive ? 0 : -1; do NOT wire to Particles.Alive!),
//   OutResetPrev (bool, true on hidden->visible wakeup or exact-replay loop wrap: overwrite Particles.Previous.Position/MeshOrientation/Scale to cut Precise motion-blur streaks),
//   OutIsRelative (bool), OutPos (Vector), OutVel (Vector), OutRot (Quat), OutScale (Vector), OutCustom (Vector4)

OutActive     = PreviousActive;
OutResetPrev  = false;
OutIsRelative = false;
OutPos        = InPos;
OutVel        = InVel;
OutRot        = InRot;
OutScale      = InScale;
OutCustom     = float4(0.0, 0.0, 0.0, 0.0);

#if GPU_SIMULATION
float3 Dims;
TexArray.TextureDimensions(Dims);
int W          = (int)Dims.x;
int LayerCount = (int)Dims.z;

if (W > 0 && LayerCount > 0 && MotionID >= 0)
{
    int WidthMask  = W - 1;
    int WidthShift = (int)firstbithigh((uint)W);

    // 1. Header (Addr 0) + 版本与有效层数安全校验
    float4 Header;
    TexArray.LoadTexture(0, 0, 0, 0, Header);
    float TotalDuration = max(Header.x, 1e-6);
    float ChunkDuration = max(Header.y, 1e-6);
    int   MotionCount   = (int)Header.z;
    int   HeaderA       = (int)Header.w;
    int   Version       = HeaderA & 255;
    int   ActiveLayers  = (HeaderA >> 8) & 1023;
    bool  bHeaderRel    = ((HeaderA >> 18) & 1) != 0;

    OutIsRelative = bHeaderRel;

    if (Version == 2 && ActiveLayers > 0 && ActiveLayers <= LayerCount && MotionID < MotionCount)
    {
        bool   bActive   = false;
        bool   bHasRS    = false;
        float3 AnimPos   = float3(0.0, 0.0, 0.0);
        float3 AnimVel   = float3(0.0, 0.0, 0.0);
        float4 AnimRot   = float4(0.0, 0.0, 0.0, 1.0);
        float3 AnimScale = float3(1.0, 1.0, 1.0);
        float4 AnimCust  = float4(0.0, 0.0, 0.0, 0.0);

        // 2. 统一采样时间与确定性分层映射
        float SampleTime  = Time * PlayRate + TimeOffset;
        float PlayTime;
        bool  bLoopWrap   = false;
        bool  bClampedOut = false;
        if (bLoop)
        {
            float PrevSampleTime = SampleTime - PlayRate * DeltaTime;
            bLoopWrap = (DeltaTime > 0.0) && (floor(SampleTime / TotalDuration) != floor(PrevSampleTime / TotalDuration));
            PlayTime  = SampleTime - floor(SampleTime / TotalDuration) * TotalDuration;
            if (PlayTime >= TotalDuration || PlayTime < 0.0) { PlayTime = 0.0; }
        }
        else
        {
            bClampedOut = (SampleTime < 0.0) || (SampleTime > TotalDuration);
            PlayTime    = clamp(SampleTime, 0.0, TotalDuration);
        }

        int Layer = clamp((int)floor(PlayTime / ChunkDuration), 0, ActiveLayers - 1);
        if (Layer + 1 < ActiveLayers && PlayTime >= float(Layer + 1) * ChunkDuration) { Layer += 1; }
        if (Layer > 0 && PlayTime < float(Layer) * ChunkDuration) { Layer -= 1; }

        float LayerStart    = float(Layer) * ChunkDuration;
        float LayerEnd      = (Layer + 1 == ActiveLayers) ? TotalDuration : (float(Layer + 1) * ChunkDuration);
        float LayerDuration = max(LayerEnd - LayerStart, 1e-6);
        float LocalTime     = saturate((PlayTime - LayerStart) / LayerDuration);

        // 3. 独立三轨道 Metadata (Addr = 1 + MotionID；严禁 + 0.5)
        int    MetaAddr = 1 + MotionID;
        float4 MetaRaw;
        TexArray.LoadTexture(MetaAddr & WidthMask, MetaAddr >> WidthShift, Layer, 0, MetaRaw);
        int PackedLens = (int)MetaRaw.w;

        if (PackedLens > 0)
        {
            int  PosAddr     = (int)abs(MetaRaw.x);
            int  RSAddr      = (int)abs(MetaRaw.y);
            bool bCustomStep = (MetaRaw.z < 0.0);
            int  CustomAddr  = (int)abs(MetaRaw.z);
            int  PosLen      =  PackedLens        & 255;
            int  RSLen       = (PackedLens >>  8) & 255;
            int  CustomLen   = (PackedLens >> 16) & 255;
            bHasRS = (RSLen > 0);

            // 4. Position + 双 12-bit Lifetime（隐藏段早退）
            if (PosLen == 0)
            {
                bActive = true;
            }
            else if (PosLen == 1)
            {
                float4 P0Tex;
                TexArray.LoadTexture(PosAddr & WidthMask, PosAddr >> WidthShift, Layer, 0, P0Tex);
                int Life  = (int)P0Tex.w;
                int Start = Life & 4095;
                int End   = (Life >> 12) & 4095;
                int Tick  = clamp((int)floor(LocalTime * 4094.0 + 1e-3), 0, 4094);
                if (Tick >= Start && Tick < End)
                {
                    bActive = true;
                    AnimPos = P0Tex.xyz;
                }
            }
            else if (PosLen >= 3)
            {
                int   SegCount = (PosLen - 1) >> 1;
                float Frame    = LocalTime * float(SegCount);
                int   I        = clamp((int)floor(Frame), 0, SegCount - 1);
                float Alpha    = saturate(Frame - float(I));

                int a0 = PosAddr + I * 2;
                float4 P0Tex;
                TexArray.LoadTexture(a0 & WidthMask, a0 >> WidthShift, Layer, 0, P0Tex);
                int Life  = (int)P0Tex.w;
                int Start = Life & 4095;
                int End   = (Life >> 12) & 4095;
                int Tick  = clamp((int)floor(Alpha * 4094.0 + 1e-3), 0, 4094);

                if (Tick >= Start && Tick < End)
                {
                    bActive = true;
                    int av = a0 + 1;
                    int a1 = a0 + 2;
                    float4 PVTex, P1Tex;
                    TexArray.LoadTexture(av & WidthMask, av >> WidthShift, Layer, 0, PVTex);
                    TexArray.LoadTexture(a1 & WidthMask, a1 >> WidthShift, Layer, 0, P1Tex);

                    float ActiveStart = float(Start) / 4094.0;
                    float ActiveEnd   = float(min(End, 4094)) / 4094.0;
                    float ActiveSpan  = ActiveEnd - ActiveStart;
                    if (ActiveSpan <= 1e-6)
                    {
                        AnimPos = (Start >= 4094) ? P1Tex.xyz : P0Tex.xyz;
                    }
                    else
                    {
                        uint4  pV          = asuint(PVTex) - 0x00800000u;
                        float4 V0          = f16tof32(pV & 0xFFFFu);
                        float4 V1          = f16tof32(pV >> 16u);
                        float  ActiveAlpha = saturate((Alpha - ActiveStart) / ActiveSpan);
                        float  ActiveDt    = (LayerDuration / float(SegCount)) * ActiveSpan;
                        float3 M0          = (V0.xyz * V0.w) * ActiveDt;
                        float3 M1          = (V1.xyz * V1.w) * ActiveDt;
                        float3 D           = P1Tex.xyz - P0Tex.xyz;
                        float3 cA          = M0 + M1 - 2.0 * D;
                        float3 cB          = 3.0 * D - 2.0 * M0 - M1;
                        float  InvD        = rcp(max(ActiveDt, 1e-6));
                        AnimPos = P0Tex.xyz + ActiveAlpha * (M0 + ActiveAlpha * (cB + ActiveAlpha * cA));
                        AnimVel = (M0 + ActiveAlpha * (2.0 * cB + 3.0 * ActiveAlpha * cA)) * InvD;
                    }
                }
            }

            // 5. RotationScale & Custom（仅激活时采样）
            if (bActive)
            {
                if (RSLen == 1)
                {
                    float4 RS0;
                    TexArray.LoadTexture(RSAddr & WidthMask, RSAddr >> WidthShift, Layer, 0, RS0);
                    uint4 b0  = asuint(RS0) - 0x00800000u;
                    AnimRot   = normalize(f16tof32(b0 >> 16u));
                    uint c0   = b0.w & 0xFFFFu;
                    AnimScale = f16tof32(b0.xyz & 0xFFFFu) + float3(float(c0 & 31u), float((c0 >> 5u) & 31u), float((c0 >> 10u) & 31u));
                }
                else if (RSLen >= 2)
                {
                    int   RSSeg   = RSLen - 1;
                    float RSFrame = LocalTime * float(RSSeg);
                    int   RSI     = clamp((int)floor(RSFrame), 0, RSSeg - 1);
                    float RSAlpha = saturate(RSFrame - float(RSI));
                    int   ar0     = RSAddr + RSI;
                    int   ar1     = ar0 + 1;
                    float4 RS0, RS1;
                    TexArray.LoadTexture(ar0 & WidthMask, ar0 >> WidthShift, Layer, 0, RS0);
                    TexArray.LoadTexture(ar1 & WidthMask, ar1 >> WidthShift, Layer, 0, RS1);

                    uint4  b0 = asuint(RS0) - 0x00800000u;
                    uint4  b1 = asuint(RS1) - 0x00800000u;
                    float4 Q0 = normalize(f16tof32(b0 >> 16u));
                    float4 Q1 = normalize(f16tof32(b1 >> 16u));
                    uint   c0 = b0.w & 0xFFFFu;
                    uint   c1 = b1.w & 0xFFFFu;
                    float3 S0 = f16tof32(b0.xyz & 0xFFFFu) + float3(float(c0 & 31u), float((c0 >> 5u) & 31u), float((c0 >> 10u) & 31u));
                    float3 S1 = f16tof32(b1.xyz & 0xFFFFu) + float3(float(c1 & 31u), float((c1 >> 5u) & 31u), float((c1 >> 10u) & 31u));

                    float CosT = dot(Q0, Q1);
                    if (CosT < 0.0) { Q1 = -Q1; CosT = -CosT; }
                    if (CosT > 0.9995)
                    {
                        AnimRot = normalize(lerp(Q0, Q1, RSAlpha));
                    }
                    else
                    {
                        float Th = acos(clamp(CosT, -1.0, 1.0));
                        float Is = rcp(sin(Th));
                        AnimRot = normalize(Q0 * (sin((1.0 - RSAlpha) * Th) * Is)
                                          + Q1 * (sin(RSAlpha * Th) * Is));
                    }
                    AnimScale = lerp(S0, S1, RSAlpha);
                }

                if (CustomLen == 1)
                {
                    TexArray.LoadTexture(CustomAddr & WidthMask, CustomAddr >> WidthShift, Layer, 0, AnimCust);
                }
                else if (CustomLen >= 2)
                {
                    if (bCustomStep)
                    {
                        int CI = clamp((int)floor(LocalTime * float(CustomLen) + 1e-3), 0, CustomLen - 1);
                        int ac = CustomAddr + CI;
                        TexArray.LoadTexture(ac & WidthMask, ac >> WidthShift, Layer, 0, AnimCust);
                    }
                    else
                    {
                        int   CSeg   = CustomLen - 1;
                        float CFrame = LocalTime * float(CSeg);
                        int   CI     = clamp((int)floor(CFrame), 0, CSeg - 1);
                        float CAlpha = saturate(CFrame - float(CI));
                        int   ac0    = CustomAddr + CI;
                        int   ac1    = ac0 + 1;
                        float4 C0, C1;
                        TexArray.LoadTexture(ac0 & WidthMask, ac0 >> WidthShift, Layer, 0, C0);
                        TexArray.LoadTexture(ac1 & WidthMask, ac1 >> WidthShift, Layer, 0, C1);
                        AnimCust = lerp(C0, C1, CAlpha);
                    }
                }
            }
        }

        // 6. 消费端空间组合（Auto / Absolute / Relative Actor轴 / Relative 自身轴）
        OutActive = bActive;
        OutCustom = AnimCust;

        if (!bActive)
        {
            // 由 VisibilityTag 剔除渲染，不将 OutScale 清零以免显现首帧触发缩放爆炸动态模糊；仅归零速度防漂移
            OutVel = float3(0.0, 0.0, 0.0);
        }
        else
        {
            bool bUseRel   = (SpaceMode == 0) ? bHeaderRel : (SpaceMode >= 2);
            bool bLocalRel = (SpaceMode == 3);

            float3 ScaledVel   = bClampedOut ? float3(0.0, 0.0, 0.0) : (AnimVel * PlayRate);
            float3 TargetPos   = AnimPos;
            float3 TargetVel   = ScaledVel;
            float4 TargetRot   = AnimRot;
            float3 TargetScale = BaseScale * AnimScale;

            if (bUseRel)
            {
                float BaseQLenSq = dot(BaseRot, BaseRot);
                float4 BQ = (BaseQLenSq > 1e-6) ? (BaseRot * rsqrt(BaseQLenSq)) : float4(0.0, 0.0, 0.0, 1.0);
                float3 RelPos = AnimPos * Amplitude;
                float3 RelVel = ScaledVel * Amplitude;
                if (bLocalRel)
                {
                    float3 Tp = 2.0 * cross(BQ.xyz, RelPos);
                    TargetPos = BasePos + RelPos + BQ.w * Tp + cross(BQ.xyz, Tp);
                    float3 Tv = 2.0 * cross(BQ.xyz, RelVel);
                    TargetVel = RelVel + BQ.w * Tv + cross(BQ.xyz, Tv);
                    TargetRot = float4(
                        BQ.w * AnimRot.xyz + AnimRot.w * BQ.xyz + cross(BQ.xyz, AnimRot.xyz),
                        BQ.w * AnimRot.w - dot(BQ.xyz, AnimRot.xyz)
                    );
                }
                else
                {
                    TargetPos = BasePos + RelPos;
                    TargetVel = RelVel;
                    TargetRot = float4(
                        AnimRot.w * BQ.xyz + BQ.w * AnimRot.xyz + cross(AnimRot.xyz, BQ.xyz),
                        AnimRot.w * BQ.w - dot(AnimRot.xyz, BQ.xyz)
                    );
                }
            }

            // 7. 输出模式：精确回放 vs 物理追随（Damping < 0 自动解析临界阻尼）
            bool bJustWoke = !PreviousActive;
            if (!bPhysicsFollow)
            {
                OutResetPrev = bJustWoke || bLoopWrap;
                OutPos       = TargetPos;
                OutVel       = TargetVel;
                OutRot       = TargetRot;
                OutScale     = TargetScale;
            }
            else
            {
                float dt = clamp(DeltaTime, 0.0, 0.05);
                float w  = saturate(FollowWeight);

                if (w > 0.01 && bJustWoke)
                {
                    OutResetPrev = true;
                    OutPos       = TargetPos;
                    OutVel       = TargetVel;
                    OutRot       = (bHasRS || bUseRel) ? TargetRot : InRot;
                    OutScale     = TargetScale;
                }
                else
                {
                    OutPos = InPos;
                    float VelBlend;
                    if (Damping < 0.0)
                    {
                        // 解析临界阻尼推进（较显式弹簧更平滑，实际收敛取决于外部积分顺序与步长）
                        float Omega = sqrt(max(Stiffness, 0.0)) * w;
                        if (Omega <= 1e-4 || dt <= 1e-5)
                        {
                            OutVel   = InVel;
                            VelBlend = 0.0;
                        }
                        else
                        {
                            float  ExpTerm = exp(-Omega * dt);
                            float3 X0      = InPos - TargetPos;
                            float3 V0      = InVel - TargetVel;
                            float3 XNext   = ExpTerm * (X0 + (V0 + Omega * X0) * dt);
                            float3 NextPos = TargetPos + TargetVel * dt + XNext;
                            OutVel         = (NextPos - InPos) * rcp(dt);
                            VelBlend       = 1.0 - ExpTerm;
                        }
                    }
                    else
                    {
                        VelBlend     = 1.0 - exp(-max(Damping, 0.0) * w * dt);
                        float3 NewV  = lerp(InVel, TargetVel, VelBlend);
                        float  PGain = min(max(Stiffness, 0.0) * w * dt, 0.5 * rcp(max(dt, 1e-4)));
                        OutVel       = NewV + (TargetPos - InPos) * PGain;
                    }

                    // 旋转平滑追随（无 RS 轨且非相对模式时保留粒子自由物理旋转）
                    if (bHasRS || bUseRel)
                    {
                        float InRLenSq = dot(InRot, InRot);
                        if (InRLenSq < 1e-6)
                        {
                            OutRot = TargetRot;
                        }
                        else
                        {
                            float4 CurQ = InRot * rsqrt(InRLenSq);
                            float4 TgtQ = TargetRot;
                            float  c    = dot(CurQ, TgtQ);
                            if (c < 0.0) { TgtQ = -TgtQ; c = -c; }
                            if (c > 0.9995)
                            {
                                OutRot = normalize(lerp(CurQ, TgtQ, VelBlend));
                            }
                            else
                            {
                                float th = acos(clamp(c, -1.0, 1.0));
                                float is = rcp(sin(th));
                                OutRot = normalize(CurQ * (sin((1.0 - VelBlend) * th) * is)
                                                 + TgtQ * (sin(VelBlend * th) * is));
                            }
                        }
                    }
                    else
                    {
                        OutRot = InRot;
                    }

                    OutScale = lerp(InScale, TargetScale, VelBlend);
                }
            }
        }
    }
}
#endif
"""


def lowpoly_motion_custom(motion_id, *, time_offset=0.0, play_rate=1.0, loop=True):
    """生成配合 lowpoly_motion_vertex_shader 使用的实例 custom=[MotionID, TimeOffset, PlayRate, Loop]。"""
    return [float(motion_id), float(time_offset), float(play_rate), 1.0 if loop else 0.0]


def lowpoly_motion_vertex_shader(*, tex_index=0, use_mpc_time=False):
    """生成配合 LowPolyModel.vertex_shader 使用的轻量 SparseMotion v2 测试着色器。

    D2 约定：D2.x = MotionID (<0 跳过保持静止), D2.y = TimeOffset, D2.z = PlayRate (0=暂停, 推荐用 lowpoly_motion_custom 设置 1.0), D2.w = Loop (>0.5 循环)。
    """
    time_expr = 'MPC.x' if use_mpc_time else 'Time'
    idx = int(tex_index)
    return SPARSE_MOTION_HLSL + f"""if (D2.x < -0.5) {{
    WPONormal = BaseNormal;
    return float3(0.0, 0.0, 0.0);
}}
uint MotionID    = (uint)round(D2.x);
float SampleTime = ({time_expr}) * D2.z + D2.y;
bool bLoop       = D2.w > 0.5;

bool Active      = false;
bool bIsRelative = false;
float3 AnimPos   = 0.0;
float4 AnimRot   = float4(0.0, 0.0, 0.0, 1.0);
float3 AnimScale = float3(1.0, 1.0, 1.0);
float3 AnimVel   = 0.0;
float3 AnimAcc   = 0.0;
float4 AnimCustom = 0.0;

if (TexCount > {idx}.5) {{
    uint ResIdx = GetResourceIndexFromResourceCollection(TexCollection, {idx}u);
    #if (RAYCALLABLESHADER || RAYHITGROUPSHADER || RAYGENSHADER || RAYMISSSHADER)
        Texture2DArray MotionTex = GetSRVFromHeap(Texture2DArray, ResIdx);
    #else
        Texture2DArray MotionTex = GetSRVFromHeap(Texture2DArray, NonUniformResourceIndex(ResIdx));
    #endif
    sparseMotion.Sample(MotionTex, MotionID, SampleTime, bLoop,
                        Active, bIsRelative, AnimPos, AnimRot, AnimScale, AnimVel, AnimAcc, AnimCustom);
}}

if (!Active) {{
    WPONormal = BaseNormal;
    return -LocalPos;
}}

float3 ScaledLocal = LocalPos * AnimScale;
float3 RotLocal    = sparseMotion.RotateByQuat(ScaledLocal, AnimRot);
float3 SafeInvS    = float3(
    abs(AnimScale.x) > 1e-4 ? rcp(AnimScale.x) : 0.0,
    abs(AnimScale.y) > 1e-4 ? rcp(AnimScale.y) : 0.0,
    abs(AnimScale.z) > 1e-4 ? rcp(AnimScale.z) : 0.0
);
float3 NrmScaled = BaseNormal * SafeInvS;
WPONormal = (dot(NrmScaled, NrmScaled) > 1e-12)
          ? normalize(sparseMotion.RotateByQuat(NrmScaled, AnimRot))
          : sparseMotion.RotateByQuat(BaseNormal, AnimRot);
return (RotLocal + AnimPos) - LocalPos;
"""
