"""稀疏动画纹理核心数据结构、编解码、自适应拟合与 DX10 DDS 读写（不依赖 Unreal）。

编码协议：SparseMotion v1（sparse-motion-f32-1）
- 纹理格式：RGBA32F（DXGI_FORMAT_R32G32B32A32_FLOAT），无压缩无滤波。
- 单层自包含布局（宽 W 为 2 的幂，W * H <= 16,777,216）：
  - Addr 0：Header (TotalDuration, ChunkDuration, float(InstanceCount), float(VersionFlags))
  - Addr 1 .. N：Metadata [R, G) Translation、[G, B) Rotation、[B, A) Custom（精确整数，直接 uint4 强转）
  - 数据区：P (fp32 xyz + half2 ScaleXY/ScaleZ)、V (half4x2 Leave/Arrive + 2^exp 乘数)、
            Q (half4x2 Q0/Q1 SLERP)、Custom (float4 常量/线性曲线)。
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mineprep.math_tools import IDENTITY_QUATERNION, normalize_quaternions, rotator_quaternion


ENCODING_VERSION = 'sparse-motion-f32-1'
VERSION_NUMBER = 1
EXPONENT_BIAS = np.uint32(0x00800000)
MAX_TEXELS_PER_LAYER = 16_777_216  # 2^24，保证 FP32 整数地址与半开结束地址 100% 精确
MAX_ARRAY_SLICES = 512  # UE 5.8 UTexture2DArray MAX_ARRAY_SLICES
MAX_HALF = 65504.0
MAX_VELOCITY = MAX_HALF * MAX_HALF
VALID_WIDTHS = (256, 512, 1024, 2048, 4096, 8192)

_DDS_MAGIC = b'DDS '
_DX10_FOURCC = b'DX10'
_DXGI_FORMAT_R32G32B32A32_FLOAT = 2
_DDS_RESOURCE_DIM_TEXTURE2D = 3
_DDS_HEADER_SIZE = 124
_DDS_PF_SIZE = 32
_DDS_HEADER_TOTAL_BYTES = 148  # 4 + 124 + 20
_DDSD_FLAGS = 0x1 | 0x2 | 0x4 | 0x8 | 0x1000  # CAPS | HEIGHT | WIDTH | PITCH | PIXELFORMAT
_DDPF_FOURCC = 0x4
_DDSCAPS_COMPLEX_TEXTURE = 0x8 | 0x1000

_DEFAULT_SEG_CANDIDATES = (1, 2, 3, 4, 6, 8, 12, 16, 24, 30)
_DEFAULT_CUSTOM_CANDIDATES = (2, 3, 5, 9, 17, 31)
_KILL_EPS = 1e-3


# ---------------------------------------------------------------------------
# 低层位打包与速度/缩放/四元数编解码（+ 0x00800000u IEEE 754 安全协议）
# ---------------------------------------------------------------------------

def _to_finite_half_u16(values, name='value'):
    arr = np.asarray(values, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f'{name} contains non-finite values')
    if np.any(np.abs(arr) > MAX_HALF):
        raise ValueError(f'{name} exceeds finite float16 range [-{MAX_HALF}, {MAX_HALF}]')
    h = arr.astype(np.float16)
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
    """将体积守恒 (UniformScale, SquashZ) 转为底层存储的 (ScaleXY, ScaleZ)。"""
    u = np.asarray(uniform_scale, dtype=np.float64)
    s = np.maximum(np.asarray(squash_z, dtype=np.float64), 1e-6)
    sxy = u / np.sqrt(s)
    sz = u * s
    sxy, sz = np.broadcast_arrays(sxy, sz)
    return np.stack((sxy, sz), axis=-1).astype(np.float32)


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
        out[nz, :3] = dir_v.astype(np.float16)
        out[nz, 3] = mul.astype(np.float16)
    return out


def decode_velocity(encoded):
    """将 encode_velocity 的 half4 (..., 4) 解码回 float32 速度 (..., 3) cm/s。"""
    arr = np.asarray(encoded, dtype=np.float32)
    return arr[..., :3] * arr[..., 3:4]


def _norm_quat1(q):
    arr = np.asarray(q, dtype=np.float64).reshape(4)
    n = float(np.linalg.norm(arr))
    if n <= 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    return arr / n


def encode_quat_segments(q0, q1):
    """将段首尾四元数 (..., 4) 归一化、最短弧预对齐并打包为 Half4x2 RGBA32F。"""
    a_in = np.asarray(q0, dtype=np.float64)
    b_in = np.asarray(q1, dtype=np.float64)
    a_in, b_in = np.broadcast_arrays(a_in, b_in)
    orig_shape = a_in.shape
    a = normalize_quaternions(a_in.reshape(-1, 4)).astype(np.float64).copy()
    b = normalize_quaternions(b_in.reshape(-1, 4)).astype(np.float64).copy()
    dots = np.sum(a * b, axis=-1)
    flip = dots < 0.0
    b[flip] = -b[flip]
    return pack_half4_pair(a, b).reshape(orig_shape)


def decode_quat_segments(packed):
    """解包旋转段像素，返回归一化后的 (q0, q1) float32。"""
    q0, q1 = unpack_half4_pair(packed)
    orig_shape = q0.shape
    return (
        normalize_quaternions(q0.reshape(-1, 4)).reshape(orig_shape),
        normalize_quaternions(q1.reshape(-1, 4)).reshape(orig_shape),
    )


# ---------------------------------------------------------------------------
# CPU 参考求值（与规范第 5 节 HLSL 1:1 严格对齐）
# ---------------------------------------------------------------------------

def eval_hermite(p0, p1, vel0, vel1, dt, t):
    """三次 Hermite 曲线求值，返回 (pos, vel, acc)。"""
    p0 = np.asarray(p0, dtype=np.float32)
    p1 = np.asarray(p1, dtype=np.float32)
    vel0 = np.asarray(vel0, dtype=np.float32)
    vel1 = np.asarray(vel1, dtype=np.float32)
    dt_f = float(dt)
    t_f = np.asarray(t, dtype=np.float32)

    m0 = vel0 * dt_f
    m1 = vel1 * dt_f
    d = p1 - p0
    a = m0 + m1 - 2.0 * d
    b = 3.0 * d - 2.0 * m0 - m1
    inv_dt = 1.0 / max(dt_f, 1e-6)

    pos = p0 + t_f * (m0 + t_f * (b + t_f * a))
    vel = (m0 + t_f * (2.0 * b + 3.0 * t_f * a)) * inv_dt
    acc = (2.0 * b + 6.0 * t_f * a) * (inv_dt * inv_dt)
    return pos, vel, acc


def quat_slerp(q0, q1, t):
    """四元数球面线性插值（大点积回退 NLERP），与 HLSL QuatSlerp 对齐。"""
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


def _load_layer_texel(layer_img, addr):
    h, w, _ = layer_img.shape
    mask = w - 1
    shift = w.bit_length() - 1
    x = addr & mask
    y = addr >> shift
    if y >= h:
        raise IndexError(f'Address {addr} out of bounds for layer {w}x{h}')
    return layer_img[y, x]


_IDENTITY_Q = np.array(IDENTITY_QUATERNION, dtype=np.float32)


def sample_layers(layers, motion_id, time, *, loop=False):
    """用与参考 HLSL 1:1 相同的逻辑对打包好的层数据采样（兼容 list[ndarray] 或 4D ndarray）。"""
    layer_count = len(layers)
    out = dict(
        alive=False,
        pos=np.zeros(3, dtype=np.float32),
        rot=_IDENTITY_Q.copy(),
        scale=np.zeros(3, dtype=np.float32),
        vel=np.zeros(3, dtype=np.float32),
        acc=np.zeros(3, dtype=np.float32),
        custom=np.zeros(4, dtype=np.float32),
        layer=0,
        local_time=0.0,
    )
    if layer_count == 0:
        return out

    header = layers[0][0, 0]
    total_duration = max(float(header[0]), 1e-6)
    chunk_duration = max(float(header[1]), 1e-6)
    instance_count = int(np.uint32(header[2]))
    mid = int(motion_id)
    if mid < 0 or mid >= instance_count:
        return out

    active_layers = min(layer_count, max(1, int(math.ceil(total_duration / chunk_duration - 1e-5))))
    t_in = float(np.float32(time))
    if loop:
        play_time = float(np.float32(t_in - math.floor(t_in / total_duration) * total_duration))
        if play_time >= total_duration or play_time < 0.0:
            play_time = 0.0
    else:
        play_time = max(0.0, min(t_in, total_duration))

    layer_idx = min(int(math.floor(play_time / chunk_duration)), active_layers - 1)
    layer_start = float(layer_idx) * chunk_duration
    layer_duration = max(min(chunk_duration, total_duration - layer_start), 1e-6)
    local_time = max(0.0, min(1.0, (play_time - layer_start) / layer_duration))
    out['layer'] = layer_idx
    out['local_time'] = local_time

    layer_img = layers[layer_idx]
    meta_raw = _load_layer_texel(layer_img, 1 + mid)
    r, g, b, a = (int(np.uint32(v)) for v in meta_raw)
    trans_len = g - r if g >= r else 0
    rot_len = b - g if b >= g else 0
    custom_len = a - b if a >= b else 0

    if trans_len == 0:
        return out

    if trans_len == 1:
        p0_tex = _load_layer_texel(layer_img, r)
        s0_x, s0_y = unpack_half2(p0_tex[3])
        if float(s0_x) < 0.0:
            return out
        out['alive'] = True
        out['pos'] = p0_tex[:3].astype(np.float32).copy()
        out['scale'] = np.array([float(s0_x), float(s0_x), max(float(s0_y), 0.0)], dtype=np.float32)
    else:
        seg_count = (trans_len - 1) >> 1
        frame = local_time * float(seg_count)
        i = min(int(math.floor(frame)), seg_count - 1)
        alpha = max(0.0, min(1.0, frame - float(i)))

        p0_tex = _load_layer_texel(layer_img, r + i * 2)
        pv_tex = _load_layer_texel(layer_img, r + i * 2 + 1)
        p1_tex = _load_layer_texel(layer_img, r + i * 2 + 2)

        s0_x, s0_y = unpack_half2(p0_tex[3])
        s1_x, s1_y = unpack_half2(p1_tex[3])
        if float(s0_x) < 0.0 or (alpha >= 1.0 and float(s1_x) < 0.0):
            return out

        out['alive'] = True
        sx = float(s0_x) * (1.0 - alpha) + abs(float(s1_x)) * alpha
        sy = float(s0_y) * (1.0 - alpha) + abs(float(s1_y)) * alpha
        out['scale'] = np.array([max(sx, 0.0), max(sx, 0.0), max(sy, 0.0)], dtype=np.float32)

        v0, v1 = unpack_half4_pair(pv_tex)
        vel0 = v0[:3] * v0[3]
        vel1 = v1[:3] * v1[3]
        dt = layer_duration / float(seg_count)
        pos, vel, acc = eval_hermite(p0_tex[:3], p1_tex[:3], vel0, vel1, dt, alpha)
        out['pos'] = pos
        out['vel'] = vel
        out['acc'] = acc

    if rot_len > 0:
        rot_frame = local_time * float(rot_len)
        rot_i = min(int(math.floor(rot_frame)), rot_len - 1)
        rot_alpha = max(0.0, min(1.0, rot_frame - float(rot_i)))
        pq_tex = _load_layer_texel(layer_img, g + rot_i)
        q0, q1 = unpack_half4_pair(pq_tex)
        out['rot'] = quat_slerp(q0, q1, rot_alpha)

    if custom_len == 1:
        out['custom'] = _load_layer_texel(layer_img, b).astype(np.float32).copy()
    elif custom_len >= 2:
        c_seg = custom_len - 1
        c_frame = local_time * float(c_seg)
        ci = min(int(math.floor(c_frame)), c_seg - 1)
        c_alpha = max(0.0, min(1.0, c_frame - float(ci)))
        c0 = _load_layer_texel(layer_img, b + ci)
        c1 = _load_layer_texel(layer_img, b + ci + 1)
        out['custom'] = (c0 * (1.0 - c_alpha) + c1 * c_alpha).astype(np.float32)

    return out


# ---------------------------------------------------------------------------
# 单层轨道数据结构
# ---------------------------------------------------------------------------

def _empty_pixels():
    return np.zeros((0, 4), dtype=np.float32)


def _normalize_scale2(scale, count=None):
    """规范化缩放输入为 (..., 2) 的 (ScaleXY, ScaleZ)。"""
    arr = np.asarray(scale, dtype=np.float64)
    if arr.ndim == 0:
        out = np.array([float(arr), float(arr)], dtype=np.float64)
        return np.broadcast_to(out, (count, 2)).copy() if count is not None else out
    if arr.ndim == 1:
        if count is not None and len(arr) == count and (count != 2 or len(arr) != 2):
            return np.column_stack((arr, arr))
        if len(arr) == 2:
            if count is not None:
                return np.broadcast_to(arr, (count, 2)).copy()
            return arr.copy()
        if len(arr) == 3:
            s2 = np.array([0.5 * (arr[0] + arr[1]), arr[2]], dtype=np.float64)
            return np.broadcast_to(s2, (count, 2)).copy() if count is not None else s2
        if count is not None and len(arr) == count:
            return np.column_stack((arr, arr))
        raise ValueError(f'Unsupported 1D scale shape {arr.shape}')
    if arr.ndim == 2:
        if arr.shape[1] == 2:
            return arr.copy()
        if arr.shape[1] == 3:
            return np.column_stack((0.5 * (arr[:, 0] + arr[:, 1]), arr[:, 2]))
        if arr.shape[1] == 1:
            return np.repeat(arr, 2, axis=1)
    raise ValueError(f'Unsupported scale shape {arr.shape}')


@dataclass
class LayerTrack:
    """单个实例在单层内的已编码像素段（支持无损读写与去重打包）。"""
    trans: np.ndarray
    rot: np.ndarray
    custom: np.ndarray

    def __post_init__(self):
        self.trans = np.ascontiguousarray(self.trans, dtype=np.float32).reshape(-1, 4)
        self.rot = np.ascontiguousarray(self.rot, dtype=np.float32).reshape(-1, 4)
        self.custom = np.ascontiguousarray(self.custom, dtype=np.float32).reshape(-1, 4)
        n = len(self.trans)
        if n not in (0, 1) and (n < 3 or (n % 2) == 0):
            raise ValueError(f'Invalid translation pixel count {n}: must be 0, 1, or odd >= 3')

    @classmethod
    def hidden(cls):
        return cls(_empty_pixels(), _empty_pixels(), _empty_pixels())

    @classmethod
    def static(cls, pos, *, scale=(1.0, 1.0), rot=None, custom=None):
        p = np.asarray(pos, dtype=np.float32).reshape(3)
        s = _normalize_scale2(scale)
        p_tex = np.empty((1, 4), dtype=np.float32)
        p_tex[0, :3] = p
        p_tex[0, 3] = pack_half2(s[0], s[1])

        if rot is None:
            rot_tex = _empty_pixels()
        else:
            q = normalize_quaternions(np.asarray(rot, dtype=np.float64).reshape(1, 4))
            if _quat_angle_deg_single(q[0], IDENTITY_QUATERNION) <= 1e-4:
                rot_tex = _empty_pixels()
            else:
                rot_tex = encode_quat_segments(q, q)

        if custom is None:
            custom_tex = _empty_pixels()
        else:
            custom_tex = np.asarray(custom, dtype=np.float32).reshape(-1, 4)

        return cls(p_tex, rot_tex, custom_tex)

    @classmethod
    def from_keyframes(cls, positions, vel_leave, vel_arrive, *, scales=None, rot_q0=None, rot_q1=None, custom=None):
        """从显式关键帧与双切线速度直接组装单层轨道。"""
        pos = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
        m = len(pos) - 1
        if m < 0:
            return cls.hidden()
        if scales is None:
            sc = np.ones((len(pos), 2), dtype=np.float64)
        else:
            sc = _normalize_scale2(scales, count=len(pos))
        if m == 0:
            p_tex = np.empty((1, 4), dtype=np.float32)
            p_tex[0, :3] = pos[0]
            p_tex[0, 3] = pack_half2(sc[0, 0], sc[0, 1])
        else:
            vl = np.asarray(vel_leave, dtype=np.float64).reshape(m, 3)
            va = np.asarray(vel_arrive, dtype=np.float64).reshape(m, 3)
            v0_h = encode_velocity(vl)
            v1_h = encode_velocity(va)
            v_tex = pack_half4_pair(v0_h, v1_h)

            p_tex = np.empty((2 * m + 1, 4), dtype=np.float32)
            p_tex[0::2, :3] = pos
            p_tex[0::2, 3] = pack_half2(sc[:, 0], sc[:, 1])
            p_tex[1::2] = v_tex

        if rot_q0 is None or rot_q1 is None or len(rot_q0) == 0:
            rot_tex = _empty_pixels()
        else:
            rot_tex = encode_quat_segments(
                np.asarray(rot_q0, dtype=np.float64).reshape(-1, 4),
                np.asarray(rot_q1, dtype=np.float64).reshape(-1, 4),
            )

        if custom is None or len(custom) == 0:
            custom_tex = _empty_pixels()
        else:
            custom_tex = np.asarray(custom, dtype=np.float32).reshape(-1, 4)

        return cls(p_tex, rot_tex, custom_tex)

    def is_hidden(self):
        return len(self.trans) == 0

    def payload_key(self):
        """去重哈希键：(TransLen, RotLen, CustomLen, 合并像素字节)。"""
        return (
            len(self.trans),
            len(self.rot),
            len(self.custom),
            self.trans.tobytes() + self.rot.tobytes() + self.custom.tobytes(),
        )


# ---------------------------------------------------------------------------
# 自适应分段拟合（2x2 闭式最小二乘 Hermite + SLERP 反混叠）
# ---------------------------------------------------------------------------

def _quat_angle_deg_single(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if np.dot(a, b) < 0.0:
        b = -b
    # Unit quaternion 4D angle is half of 3D rotation angle: ||a-b||=2sin(theta/4), ||a+b||=2cos(theta/4)
    return math.degrees(4.0 * math.atan2(np.linalg.norm(a - b), np.linalg.norm(a + b)))


def _quat_angle_deg_batch(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    sign = np.where(np.sum(a * b, axis=-1, keepdims=True) < 0.0, -1.0, 1.0)
    bs = b * sign
    return np.degrees(4.0 * np.arctan2(np.linalg.norm(a - bs, axis=-1), np.linalg.norm(a + bs, axis=-1)))


def _interp_vec(times, values, query_t):
    """按 1D 时间序列对 (K, D) 向量数组做分段线性插值。"""
    q = np.asarray(query_t, dtype=np.float64)
    out = np.empty((*q.shape, values.shape[1]), dtype=np.float64)
    for c in range(values.shape[1]):
        out[..., c] = np.interp(q, times, values[:, c])
    return out


def _interp_quats(times, quats, query_t):
    """按时间序列对已连续对齐的四元数数组做 SLERP 采样。"""
    q_arr = np.asarray(query_t, dtype=np.float64)
    out = np.empty((len(q_arr), 4), dtype=np.float64)
    idx = np.searchsorted(times, q_arr, side='right') - 1
    idx = np.clip(idx, 0, max(0, len(times) - 2))
    for k, qt in enumerate(q_arr):
        if len(times) == 1 or qt <= times[0]:
            out[k] = quats[0]
            continue
        if qt >= times[-1]:
            out[k] = quats[-1]
            continue
        i = int(idx[k])
        t0, t1 = times[i], times[i + 1]
        u = 0.0 if t1 <= t0 else (qt - t0) / (t1 - t0)
        out[k] = quat_slerp(quats[i], quats[i + 1], u)
    return out


def _interp_alive(times, alive, query_t):
    """按最近左邻居 / 阶跃语义查询布尔存活状态。"""
    q = np.asarray(query_t, dtype=np.float64)
    idx = np.searchsorted(times, q, side='right') - 1
    idx = np.clip(idx, 0, len(times) - 1)
    return alive[idx]


def _seg_candidates(max_seg, defaults=_DEFAULT_SEG_CANDIDATES):
    cands = [m for m in defaults if m <= max_seg]
    if not cands or cands[-1] < max_seg:
        cands.append(max_seg)
    return tuple(cands)


def _fit_hermite_segment(t_seg, p_seg, s0, s1, p0, p1, v0_hint=None, v1_hint=None):
    """对区间 [s0, s1] 拟合最优出射/入射速度 (vel0, vel1) cm/s。"""
    dt = max(float(s1 - s0), 1e-6)
    mask = (t_seg > s0 + 1e-9) & (t_seg < s1 - 1e-9)
    t_in = t_seg[mask]
    p_in = p_seg[mask]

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

    if v0_hint is not None and v1_hint is not None:
        return np.asarray(v0_hint, dtype=np.float64), np.asarray(v1_hint, dtype=np.float64)

    chord = (p1 - p0) / dt
    return chord, chord


def _fit_translation_layer(
    times,
    positions,
    scales,
    alive,
    velocities,
    t0,
    t1,
    *,
    pos_tol=1.0,
    scale_tol=0.01,
    alive_tol=0.05,
    max_segments=30,
):
    """拟合单层 [t0, t1] 的位移与缩放轨道，返回 (trans_pixels, all_dead)。"""
    layer_dur = max(float(t1 - t0), 1e-6)
    in_mask = (times >= t0 - 1e-9) & (times <= t1 + 1e-9)
    t_sub = times[in_mask]
    p_sub = positions[in_mask]
    s_sub = scales[in_mask]
    a_sub = alive[in_mask]

    # 补充层首尾精确采样点
    b_t = np.array([t0, t1], dtype=np.float64)
    b_p = _interp_vec(times, positions, b_t)
    b_s = _interp_vec(times, scales, b_t)
    b_a = _interp_alive(times, alive, b_t)
    if len(t_sub) == 0:
        t_sub, p_sub, s_sub, a_sub = b_t, b_p, b_s, b_a
    else:
        if t_sub[0] > t0 + 1e-9:
            t_sub = np.concatenate(([t0], t_sub))
            p_sub = np.vstack((b_p[0:1], p_sub))
            s_sub = np.vstack((b_s[0:1], s_sub))
            a_sub = np.concatenate((b_a[0:1], a_sub))
        if t_sub[-1] < t1 - 1e-9:
            t_sub = np.concatenate((t_sub, [t1]))
            p_sub = np.vstack((p_sub, b_p[1:2]))
            s_sub = np.vstack((s_sub, b_s[1:2]))
            a_sub = np.concatenate((a_sub, b_a[1:2]))

    # 整层死亡/隐藏 -> 0 数据像素
    if not np.any(a_sub):
        return _empty_pixels(), True

    all_alive = bool(np.all(a_sub))
    if all_alive:
        pos_span = np.max(np.linalg.norm(p_sub - p_sub[0], axis=-1))
        scale_span = np.max(np.abs(s_sub - s_sub[0]))
        if pos_span <= pos_tol and scale_span <= scale_tol:
            p0_tex = np.empty((1, 4), dtype=np.float32)
            p0_tex[0, :3] = p_sub[0].astype(np.float32)
            p0_tex[0, 3] = pack_half2(s_sub[0, 0], s_sub[0, 1])
            return p0_tex, False

    has_vel = velocities is not None
    vel_is_pair = has_vel and velocities.ndim == 3
    best_tex = None

    for m in _seg_candidates(max(1, int(max_segments))):
        knots = np.linspace(t0, t1, m + 1)
        kp = _interp_vec(times, positions, knots)
        ks = _interp_vec(times, scales, knots)
        ka = _interp_alive(times, alive, knots)

        # 编码各关键帧缩放（负 ScaleXY = 死亡；若上一段存活、本点死亡，保留 -max(sxy, 1e-3) 避免插值误缩）
        ks_enc = ks.copy()
        for k in range(m + 1):
            if not ka[k]:
                prev_sxy = ks[k, 0]
                if k > 0 and ka[k - 1]:
                    # 尽量取死亡前瞬间的缩放，保持平滑过渡至死亡点
                    prev_mask = (t_sub >= knots[k - 1] - 1e-9) & (t_sub <= knots[k] + 1e-9) & a_sub
                    if np.any(prev_mask):
                        prev_sxy = float(s_sub[prev_mask][-1, 0])
                        ks_enc[k, 1] = float(s_sub[prev_mask][-1, 1])
                ks_enc[k, 0] = -max(abs(prev_sxy), _KILL_EPS)
            else:
                ks_enc[k, 0] = max(ks_enc[k, 0], 0.0)
                ks_enc[k, 1] = max(ks_enc[k, 1], 0.0)

        vel_leave = np.zeros((m, 3), dtype=np.float64)
        vel_arrive = np.zeros((m, 3), dtype=np.float64)
        for i in range(m):
            s0, s1 = knots[i], knots[i + 1]
            v0_h = v1_h = None
            if has_vel:
                if vel_is_pair:
                    v0_h = _interp_vec(times, velocities[:, 0, :], [s0])[0]
                    v1_h = _interp_vec(times, velocities[:, 1, :], [s1])[0]
                else:
                    v0_h = _interp_vec(times, velocities, [s0])[0]
                    v1_h = _interp_vec(times, velocities, [s1])[0]
            # 仅用本段内的存活点拟合切线（避免隐藏点的占位坐标干扰）
            seg_alive = (t_sub >= s0 - 1e-9) & (t_sub <= s1 + 1e-9) & a_sub
            t_fit = t_sub[seg_alive]
            p_fit = p_sub[seg_alive]
            vl, va = _fit_hermite_segment(t_fit, p_fit, s0, s1, kp[i], kp[i + 1], v0_h, v1_h)
            vel_leave[i] = vl
            vel_arrive[i] = va

        # 量化打包并按量化后数据检验真实误差
        v0_q = encode_velocity(vel_leave)
        v1_q = encode_velocity(vel_arrive)
        pv_tex = pack_half4_pair(v0_q, v1_q)
        p_tex = np.empty((2 * m + 1, 4), dtype=np.float32)
        p_tex[0::2, :3] = kp.astype(np.float32)
        p_tex[0::2, 3] = pack_half2(ks_enc[:, 0], ks_enc[:, 1])
        p_tex[1::2] = pv_tex
        best_tex = p_tex

        # 评估当前段数在 t_sub 上的真实解码误差
        dec_v0, dec_v1 = unpack_half4_pair(pv_tex)
        dec_vel0 = dec_v0[:, :3] * dec_v0[:, 3:4]
        dec_vel1 = dec_v1[:, :3] * dec_v1[:, 3:4]
        dec_sx, dec_sy = unpack_half2(p_tex[0::2, 3])
        dt = layer_dur / float(m)

        local_u = np.clip((t_sub - t0) / layer_dur, 0.0, 1.0)
        frame = local_u * float(m)
        seg_i = np.minimum(np.floor(frame).astype(np.int64), m - 1)
        alpha = np.clip(frame - seg_i, 0.0, 1.0)

        s0x = dec_sx[seg_i]
        s0y = dec_sy[seg_i]
        s1x = dec_sx[seg_i + 1]
        s1y = dec_sy[seg_i + 1]
        pred_alive = ~((s0x < 0.0) | ((alpha >= 1.0) & (s1x < 0.0)))

        # 存活状态错配检查（允许在跳变边界 alive_tol 容差内）
        alive_ok = True
        if not np.array_equal(pred_alive, a_sub):
            mismatch_t = t_sub[pred_alive != a_sub]
            transitions = t_sub[:-1][a_sub[:-1] != a_sub[1:]]
            if len(transitions) == 0:
                alive_ok = False
            else:
                dists = np.min(np.abs(mismatch_t[:, None] - transitions[None, :]), axis=1)
                if float(np.max(dists)) > alive_tol:
                    alive_ok = False
        if not alive_ok:
            continue

        both_alive = pred_alive & a_sub
        if not np.any(both_alive):
            return p_tex, False

        bi = seg_i[both_alive]
        ba = alpha[both_alive].astype(np.float32)[:, None]
        p0_b = p_tex[0::2, :3][bi]
        p1_b = p_tex[0::2, :3][bi + 1]
        pred_pos, _, _ = eval_hermite(p0_b, p1_b, dec_vel0[bi], dec_vel1[bi], dt, ba)
        pos_err = float(np.max(np.linalg.norm(pred_pos - p_sub[both_alive], axis=-1)))
        if pos_err > pos_tol:
            continue

        psx = s0x[both_alive] * (1.0 - alpha[both_alive]) + np.abs(s1x[both_alive]) * alpha[both_alive]
        psy = s0y[both_alive] * (1.0 - alpha[both_alive]) + np.abs(s1y[both_alive]) * alpha[both_alive]
        scale_err = max(
            float(np.max(np.abs(psx - s_sub[both_alive, 0]))),
            float(np.max(np.abs(psy - s_sub[both_alive, 1]))),
        )
        if scale_err <= scale_tol:
            return p_tex, False

    return best_tex, False


def _fit_rotation_layer(
    times,
    quats,
    alive,
    t0,
    t1,
    *,
    rot_tol_deg=0.5,
    max_seg_angle_deg=150.0,
    max_segments=30,
):
    """拟合单层 [t0, t1] 的独立旋转轨道（反高速混叠 + 量化后 SLERP 校验）。"""
    layer_dur = max(float(t1 - t0), 1e-6)
    in_mask = (times >= t0 - 1e-9) & (times <= t1 + 1e-9)
    t_sub = times[in_mask]
    q_sub = quats[in_mask]
    a_sub = alive[in_mask]

    b_t = np.array([t0, t1], dtype=np.float64)
    b_q = _interp_quats(times, quats, b_t)
    b_a = _interp_alive(times, alive, b_t)
    if len(t_sub) == 0:
        t_sub, q_sub, a_sub = b_t, b_q, b_a
    else:
        if t_sub[0] > t0 + 1e-9:
            t_sub = np.concatenate(([t0], t_sub))
            q_sub = np.vstack((b_q[0:1], q_sub))
            a_sub = np.concatenate((b_a[0:1], a_sub))
        if t_sub[-1] < t1 - 1e-9:
            t_sub = np.concatenate((t_sub, [t1]))
            q_sub = np.vstack((q_sub, b_q[1:2]))
            a_sub = np.concatenate((a_sub, b_a[1:2]))

    alive_q = q_sub[a_sub] if np.any(a_sub) else q_sub
    if float(np.max(_quat_angle_deg_batch(alive_q, IDENTITY_QUATERNION))) <= rot_tol_deg:
        return _empty_pixels()

    # 预计算相邻采样步进角度，用于检测单段内累计旋转是否超 150°（防止 360° 整圈混叠）
    step_angles = _quat_angle_deg_batch(q_sub[:-1], q_sub[1:]) if len(q_sub) >= 2 else np.zeros(0)
    cum_angles = np.concatenate(([0.0], np.cumsum(step_angles)))

    best_tex = None
    for m in _seg_candidates(max(1, int(max_segments))):
        knots = np.linspace(t0, t1, m + 1)
        kq = _interp_quats(times, quats, knots)
        rot_tex = encode_quat_segments(kq[:-1], kq[1:])
        best_tex = rot_tex

        # 1. 反混叠检查：任意单段累计转角必须 <= max_seg_angle_deg
        cum_at_knots = np.interp(knots, t_sub, cum_angles)
        seg_cum = np.diff(cum_at_knots)
        if float(np.max(seg_cum)) > max_seg_angle_deg:
            continue

        # 2. 按量化解码后的四元数校验 SLERP 误差
        dq0, dq1 = decode_quat_segments(rot_tex)
        max_err = 0.0
        for idx_s in np.flatnonzero(a_sub):
            u_all = max(0.0, min(1.0, (t_sub[idx_s] - t0) / layer_dur))
            frame = u_all * float(m)
            i = min(int(math.floor(frame)), m - 1)
            alpha = max(0.0, min(1.0, frame - float(i)))
            pred_q = quat_slerp(dq0[i], dq1[i], alpha)
            err = _quat_angle_deg_single(pred_q, q_sub[idx_s])
            if err > max_err:
                max_err = err
                if max_err > rot_tol_deg:
                    break
        if max_err <= rot_tol_deg:
            return rot_tex

    return best_tex


def _fit_custom_layer(times, custom, alive, t0, t1, *, custom_tol=0.005, max_keyframes=31):
    """拟合单层 [t0, t1] 的 Custom float4 曲线（0 空 / 1 常量 / N>=2 线性插值）。"""
    layer_dur = max(float(t1 - t0), 1e-6)
    in_mask = (times >= t0 - 1e-9) & (times <= t1 + 1e-9)
    t_sub = times[in_mask]
    c_sub = custom[in_mask]
    a_sub = alive[in_mask]

    b_t = np.array([t0, t1], dtype=np.float64)
    b_c = _interp_vec(times, custom, b_t)
    b_a = _interp_alive(times, alive, b_t)
    if len(t_sub) == 0:
        t_sub, c_sub, a_sub = b_t, b_c, b_a
    else:
        if t_sub[0] > t0 + 1e-9:
            t_sub = np.concatenate(([t0], t_sub))
            c_sub = np.vstack((b_c[0:1], c_sub))
            a_sub = np.concatenate((b_a[0:1], a_sub))
        if t_sub[-1] < t1 - 1e-9:
            t_sub = np.concatenate((t_sub, [t1]))
            c_sub = np.vstack((c_sub, b_c[1:2]))
            a_sub = np.concatenate((a_sub, b_a[1:2]))

    alive_c = c_sub[a_sub] if np.any(a_sub) else c_sub
    if float(np.max(np.abs(alive_c - alive_c[0]))) <= custom_tol:
        return alive_c[0:1].astype(np.float32)

    cands = [n for n in _DEFAULT_CUSTOM_CANDIDATES if n <= max_keyframes]
    if not cands or cands[-1] < max_keyframes:
        cands.append(max(2, int(max_keyframes)))

    best = None
    for n in cands:
        knots = np.linspace(t0, t1, n)
        kc = _interp_vec(times, custom, knots).astype(np.float32)
        best = kc
        c_seg = n - 1
        u = np.clip((t_sub[a_sub] - t0) / layer_dur, 0.0, 1.0)
        frame = u * float(c_seg)
        ci = np.minimum(np.floor(frame).astype(np.int64), c_seg - 1)
        ca = np.clip(frame - ci, 0.0, 1.0)[:, None]
        pred = kc[ci] * (1.0 - ca) + kc[ci + 1] * ca
        if float(np.max(np.abs(pred - c_sub[a_sub]))) <= custom_tol:
            return kc
    return best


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


# ---------------------------------------------------------------------------
# SparseMotion 可编辑容器
# ---------------------------------------------------------------------------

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

    # 尽量接近正方形以减少高宽比失衡与末行浪费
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


class SparseMotion:
    """稀疏动画纹理可编辑容器（SparseMotion v1 / sparse-motion-f32-1）。

    内部按 [motion_id][layer_idx] 存储各层 LayerTrack，支持：
    - 采样曲线自适应拟合（add_sampled / set_sampled / add_callable / add_static）
    - 单实例单层精细编辑（set_layer_track / get_layer_track）
    - 容器解耦打包（pack_layers 返回紧凑每层，pack_array / to_dds 生成 Texture2DArray）
    - 从 .dds 100% 无损读回（from_dds）与 CPU 1:1 参考求值（sample）
    """

    def __init__(self, total_duration, *, chunk_duration=1.0):
        total = float(total_duration)
        chunk = float(chunk_duration)
        if total <= 0.0 or not math.isfinite(total):
            raise ValueError(f'total_duration must be finite and > 0, got {total_duration}')
        if chunk <= 0.0 or not math.isfinite(chunk):
            raise ValueError(f'chunk_duration must be finite and > 0, got {chunk_duration}')

        n_layers = max(1, int(math.ceil(total / chunk - 1e-5)))
        # 避免浮点微残差（如 60/30.0000001）产生极短幽灵尾层
        if abs(total - n_layers * chunk) < 1e-5:
            total = n_layers * chunk
        if n_layers > MAX_ARRAY_SLICES:
            raise ValueError(f'Active layer count {n_layers} exceeds MAX_ARRAY_SLICES ({MAX_ARRAY_SLICES})')

        self.total_duration = total
        self.chunk_duration = chunk
        self._active_layers = n_layers
        self._instances: list[list[LayerTrack]] = []
        self._cached_layers = None

    @property
    def active_layers(self):
        return self._active_layers

    @property
    def layer_bounds(self):
        """返回每个有效层的时间区间 [(t0, t1), ...]，末层使用实际剩余时长。"""
        bounds = []
        for idx in range(self._active_layers):
            t0 = idx * self.chunk_duration
            t1 = min(self.total_duration, (idx + 1) * self.chunk_duration)
            bounds.append((t0, t1))
        return bounds

    @property
    def instance_count(self):
        return len(self._instances)

    def __len__(self):
        return len(self._instances)

    def _invalidate(self):
        self._cached_layers = None

    def add_layer_tracks(self, tracks):
        """直接追加一个实例的完整各层 LayerTrack 列表，返回分配的 motion_id。"""
        items = list(tracks)
        if len(items) != self._active_layers:
            raise ValueError(f'Expected {self._active_layers} layer tracks, got {len(items)}')
        motion_id = len(self._instances)
        self._instances.append(items)
        self._invalidate()
        return motion_id

    def set_layer_track(self, motion_id, layer_idx, track):
        """替换单个实例在某一层的轨道（局部编辑）。"""
        if not isinstance(track, LayerTrack):
            raise TypeError('track must be a LayerTrack')
        self._instances[int(motion_id)][int(layer_idx)] = track
        self._invalidate()

    def get_layer_track(self, motion_id, layer_idx):
        return self._instances[int(motion_id)][int(layer_idx)]

    def add_static(self, pos, *, rot=None, scale=(1.0, 1.0), custom=None):
        """添加一个全程静止的实例（每层仅占 1 像素，同位姿实例自动去重）。"""
        track = LayerTrack.static(pos, rot=rot, scale=scale, custom=custom)
        return self.add_layer_tracks([track for _ in range(self._active_layers)])

    def _fit_all_layers(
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
        pos_tol=1.0,
        rot_tol_deg=0.5,
        scale_tol=0.01,
        alive_tol=0.05,
        custom_tol=0.005,
        max_trans_segments=30,
        max_rot_segments=30,
        max_seg_angle_deg=150.0,
        max_custom_keyframes=31,
    ):
        t = np.asarray(times, dtype=np.float64).reshape(-1)
        if len(t) == 0 or np.any(np.diff(t) < 0.0):
            raise ValueError('times must be a non-empty non-decreasing 1D sequence')
        k = len(t)
        pos = np.asarray(positions, dtype=np.float64).reshape(k, 3)

        if scales is None:
            sc = np.ones((k, 2), dtype=np.float64)
        else:
            sc = _normalize_scale2(scales, count=k)

        if alive is None:
            al = np.ones(k, dtype=bool)
        else:
            al = np.asarray(alive, dtype=bool).reshape(k)

        vel = None
        if velocities is not None:
            v_arr = np.asarray(velocities, dtype=np.float64)
            if v_arr.shape == (k, 3) or v_arr.shape == (k, 2, 3):
                vel = v_arr
            else:
                raise ValueError(f'velocities must have shape ({k}, 3) or ({k}, 2, 3), got {v_arr.shape}')

        quats = None
        if rotations is not None and rotators is not None:
            raise ValueError('Specify either rotations (quaternions) or rotators (pitch,yaw,roll), not both')
        if rotations is not None:
            quats = normalize_quaternions(np.asarray(rotations, dtype=np.float64).reshape(k, 4)).astype(np.float64)
        elif rotators is not None:
            r_arr = np.asarray(rotators, dtype=np.float64).reshape(k, 3)
            quats = np.array([rotator_quaternion(p, y, r) for p, y, r in r_arr], dtype=np.float64)
        if quats is not None and k >= 2:
            # 沿时间轴做符号连续化，保证采样点间无多余翻转
            for i in range(1, k):
                if np.dot(quats[i - 1], quats[i]) < 0.0:
                    quats[i] = -quats[i]

        cust = None
        if custom is not None:
            cust = np.asarray(custom, dtype=np.float64).reshape(k, 4)

        tracks = []
        for t0, t1 in self.layer_bounds:
            trans_tex, all_dead = _fit_translation_layer(
                t, pos, sc, al, vel, t0, t1,
                pos_tol=pos_tol,
                scale_tol=scale_tol,
                alive_tol=alive_tol,
                max_segments=max_trans_segments,
            )
            if all_dead:
                tracks.append(LayerTrack.hidden())
                continue

            if quats is None:
                rot_tex = _empty_pixels()
            else:
                rot_tex = _fit_rotation_layer(
                    t, quats, al, t0, t1,
                    rot_tol_deg=rot_tol_deg,
                    max_seg_angle_deg=max_seg_angle_deg,
                    max_segments=max_rot_segments,
                )

            if cust is None:
                custom_tex = _empty_pixels()
            else:
                custom_tex = _fit_custom_layer(
                    t, cust, al, t0, t1,
                    custom_tol=custom_tol,
                    max_keyframes=max_custom_keyframes,
                )

            tracks.append(LayerTrack(trans_tex, rot_tex, custom_tex))
        return tracks

    def add_sampled(self, times, positions, **kwargs):
        """从离散采样序列自适应拟合轨道并追加，返回 motion_id。"""
        tracks = self._fit_all_layers(times, positions, **kwargs)
        return self.add_layer_tracks(tracks)

    def set_sampled(self, motion_id, times, positions, **kwargs):
        """从离散采样序列重新拟合并替换指定 motion_id 的轨道。"""
        mid = int(motion_id)
        tracks = self._fit_all_layers(times, positions, **kwargs)
        if mid == len(self._instances):
            self._instances.append(tracks)
        else:
            self._instances[mid] = tracks
        self._invalidate()
        return mid

    def add_callable(self, fn, *, sample_fps=60.0, **fit_kwargs):
        """通过回调函数 fn(t) 采样并自适应拟合轨道。

        fn(t) 接收 1D 时间数组 t，返回 dict：必须含 'pos'，可选 'rot'/'rotator'/'scale'/'vel'/'alive'/'custom'。
        若传入只接受标量 float 的函数，自动回退逐点调用。
        """
        n_samples = max(2, int(math.ceil(self.total_duration * float(sample_fps))) + 1)
        t = np.linspace(0.0, self.total_duration, n_samples, dtype=np.float64)
        # 确保每个层边界都精确落在采样点上，保证跨层 C0/C1 衔接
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
        """将单层打平为一维 (TexelCount, 4) float32 数组，返回 (flat, dedup_saved)。"""
        n_inst = len(self._instances)
        header = np.array(
            [[self.total_duration, self.chunk_duration, float(n_inst), float(VERSION_NUMBER)]],
            dtype=np.float32,
        )
        meta = np.zeros((n_inst, 4), dtype=np.float32)
        chunks = [header, meta]
        cursor = 1 + n_inst
        cache = {}
        saved = 0

        for mid in range(n_inst):
            track = self._instances[mid][layer_idx]
            if track.is_hidden():
                # 整层隐藏：meta=(0,0,0,0)，占 0 数据像素
                continue

            t_len = len(track.trans)
            r_len = len(track.rot)
            c_len = len(track.custom)
            total_len = t_len + r_len + c_len

            if deduplicate:
                key = track.payload_key()
                cached = cache.get(key)
                if cached is not None:
                    meta[mid] = cached
                    saved += total_len
                    continue

            r = cursor
            g = r + t_len
            b = g + r_len
            a = b + c_len
            if a > MAX_TEXELS_PER_LAYER:
                raise ValueError(
                    f'Layer {layer_idx} end address {a} exceeds MAX_TEXELS_PER_LAYER ({MAX_TEXELS_PER_LAYER})'
                )
            entry = (float(r), float(g), float(b), float(a))
            meta[mid] = entry
            if deduplicate:
                cache[key] = entry

            chunks.append(track.trans)
            if r_len:
                chunks.append(track.rot)
            if c_len:
                chunks.append(track.custom)
            cursor = a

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
        """打包为统一尺寸的 (ArraySize, max_H, W, 4) float32 数组，供 Texture2DArray / DDS 使用。

        当有效层仅 1 层且 min_slices=2 时，自动补 1 层全零占位切片以满足 UE DX10 DDS 直导为 Texture2DArray。
        """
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
        """从已打包的 (Slices, H, W, 4) float32 数组 100% 无损重建可编辑 SparseMotion。"""
        arr = np.asarray(array, dtype=np.float32)
        if arr.ndim != 4 or arr.shape[3] != 4:
            raise ValueError(f'Expected 4D array (Slices, H, W, 4), got {arr.shape}')
        header = arr[0, 0, 0]
        total_duration = float(header[0])
        chunk_duration = float(header[1])
        instance_count = int(np.uint32(header[2]))
        version = int(np.uint32(header[3])) & 0xFF
        if version != VERSION_NUMBER:
            raise ValueError(f'Unsupported SparseMotion version {version}, expected {VERSION_NUMBER}')

        motion = cls(total_duration, chunk_duration=chunk_duration)
        if arr.shape[0] < motion.active_layers:
            raise ValueError(f'Array has {arr.shape[0]} slices, fewer than active_layers {motion.active_layers}')

        flats = [arr[idx].reshape(-1, 4) for idx in range(motion.active_layers)]
        for mid in range(instance_count):
            tracks = []
            for idx in range(motion.active_layers):
                flat = flats[idx]
                r, g, b, a = (int(np.uint32(v)) for v in flat[1 + mid])
                if g <= r:
                    tracks.append(LayerTrack.hidden())
                else:
                    tracks.append(LayerTrack(
                        flat[r:g].copy(),
                        flat[g:b].copy() if b > g else _empty_pixels(),
                        flat[b:a].copy() if a > b else _empty_pixels(),
                    ))
            motion._instances.append(tracks)
        return motion

    @classmethod
    def from_dds(cls, path):
        """从 DX10 RGBA32F `.dds` 文件 100% 无损读回可编辑 SparseMotion。"""
        return cls.from_array(read_dds(path))

    def sample(self, motion_id, time, *, loop=False):
        """在 CPU 上按参考 HLSL 完全一致的算法采样指定实例。"""
        if self._cached_layers is None:
            self._cached_layers = self.pack_layers(deduplicate=True)
        return sample_layers(self._cached_layers, motion_id, time, loop=loop)

    def max_displacement(self, *, mesh_half_extent=50.0, padding=20.0):
        """估算适合写入材质 MaxWorldPositionOffsetDisplacement 的最大位移（cm）。

        扫描全部存活关键帧与 Hermite 曲线段采样点，并计入最大缩放与旋转对角扩展。
        """
        max_pos = 0.0
        max_scale = 0.0
        has_alive = False
        bounds = self.layer_bounds
        sample_ts = np.array([0.0, 0.25, 0.5, 0.75, 1.0], dtype=np.float64)[:, None]

        for tracks in self._instances:
            for layer_idx, track in enumerate(tracks):
                trans = track.trans
                n_tex = len(trans)
                if n_tex == 0:
                    continue
                if n_tex == 1:
                    sx, sy = unpack_half2(trans[0, 3])
                    if float(sx) < 0.0:
                        continue
                    has_alive = True
                    max_pos = max(max_pos, float(np.max(np.abs(trans[0, :3]))))
                    max_scale = max(max_scale, float(sx), max(float(sy), 0.0))
                else:
                    seg_count = (n_tex - 1) >> 1
                    t0, t1 = bounds[layer_idx]
                    dt = max(t1 - t0, 1e-6) / float(seg_count)
                    for seg in range(seg_count):
                        p0_tex = trans[seg * 2]
                        pv_tex = trans[seg * 2 + 1]
                        p1_tex = trans[seg * 2 + 2]
                        s0x, s0y = unpack_half2(p0_tex[3])
                        if float(s0x) < 0.0:
                            continue
                        has_alive = True
                        s1x, s1y = unpack_half2(p1_tex[3])
                        max_scale = max(
                            max_scale,
                            float(s0x),
                            max(float(s0y), 0.0),
                            abs(float(s1x)),
                            abs(float(s1y)),
                        )
                        v0_enc, v1_enc = unpack_half4_pair(pv_tex)
                        v0 = v0_enc[:3].astype(np.float64) * float(v0_enc[3])
                        v1 = v1_enc[:3].astype(np.float64) * float(v1_enc[3])
                        pts, _, _ = eval_hermite(
                            p0_tex[:3].astype(np.float64),
                            p1_tex[:3].astype(np.float64),
                            v0,
                            v1,
                            dt,
                            sample_ts,
                        )
                        max_pos = max(max_pos, float(np.max(np.abs(pts))))

        if not has_alive:
            return 0.0
        half_ext = max(0.0, float(mesh_half_extent))
        pad = max(0.0, float(padding))
        # 考虑旋转（对角线 sqrt(3)）与放大相对原始包围盒的额外增量
        rot_scale_extra = max(0.0, math.sqrt(3.0) * max_scale - 1.0) * half_ext
        return float(math.ceil(max_pos + rot_scale_extra + pad))

    def stats(self, *, width=None, deduplicate=True):
        """返回打包尺寸、显存占用、平均每实例像素数与去重节省统计。"""
        flats_and_saved = [self._pack_layer_flat(idx, deduplicate=deduplicate) for idx in range(self._active_layers)]
        flats = [f for f, _ in flats_and_saved]
        dedup_saved = sum(s for _, s in flats_and_saved)
        max_texels = max((len(f) for f in flats), default=1)
        w = choose_layer_width(max_texels, preferred_width=width)
        heights = [max(1, int(math.ceil(len(f) / w))) for f in flats]
        max_h = max(heights) if heights else 1
        array_slices = max(len(flats), 2)
        total_used = sum(len(f) for f in flats)
        vram_bytes = array_slices * max_h * w * 16
        compact_bytes = sum(h * w * 16 for h in heights)
        denom = max(1, self.instance_count * self._active_layers)
        return dict(
            version=ENCODING_VERSION,
            instances=self.instance_count,
            total_duration=self.total_duration,
            chunk_duration=self.chunk_duration,
            active_layers=self._active_layers,
            array_slices=array_slices,
            width=w,
            height=max_h,
            layer_heights=heights,
            used_texels=total_used,
            avg_texels_per_instance_layer=total_used / denom,
            dedup_saved_texels=dedup_saved,
            vram_mb=vram_bytes / (1024.0 * 1024.0),
            compact_mb=compact_bytes / (1024.0 * 1024.0),
        )


# ---------------------------------------------------------------------------
# 参考 HLSL 片段（同时兼容 Material Custom 节点与 Niagara Custom HLSL）
# ---------------------------------------------------------------------------

SPARSE_MOTION_HLSL = """struct SparseMotionSampler {
    float4 LoadTexel(Texture2DArray Atlas, uint Addr, uint Layer, uint WidthMask, uint WidthShift) {
        return Atlas.Load(int4(Addr & WidthMask, Addr >> WidthShift, Layer, 0));
    }
    float2 UnpackHalf2(float Packed) {
        uint p = asuint(Packed) - 0x00800000u;
        return float2(f16tof32(p & 0xFFFFu), f16tof32(p >> 16));
    }
    void UnpackHalf4Pair(float4 Packed, out float4 Low, out float4 High) {
        uint4 p = asuint(Packed) - 0x00800000u;
        Low  = f16tof32(p & 0xFFFFu);
        High = f16tof32(p >> 16);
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
        Q0 = normalize(Q0);
        Q1 = normalize(Q1);
        float CosTheta = dot(Q0, Q1);
        if (CosTheta < 0.0) { Q1 = -Q1; CosTheta = -CosTheta; }
        if (CosTheta > 0.9995) { return normalize(lerp(Q0, Q1, T)); }
        float Theta  = acos(clamp(CosTheta, -1.0, 1.0));
        float InvSin = rcp(sin(Theta));
        return normalize(Q0 * (sin((1.0 - T) * Theta) * InvSin)
                       + Q1 * (sin(T * Theta) * InvSin));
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
        out bool   OutAlive,
        out float3 OutPos,
        out float4 OutRot,
        out float3 OutScale,
        out float3 OutVel,
        out float3 OutAcc,
        out float4 OutCustom)
    {
        OutAlive  = false;
        OutPos    = 0.0;
        OutRot    = float4(0.0, 0.0, 0.0, 1.0);
        OutScale  = 0.0;
        OutVel    = 0.0;
        OutAcc    = 0.0;
        OutCustom = 0.0;

        uint W, H, LayerCount;
        Atlas.GetDimensions(W, H, LayerCount);
        if (W == 0u || LayerCount == 0u) return;

        uint WidthMask  = W - 1u;
        uint WidthShift = firstbithigh(W);

        float4 Header        = Atlas.Load(int4(0, 0, 0, 0));
        float  TotalDuration = max(Header.x, 1e-6);
        float  ChunkDuration = max(Header.y, 1e-6);
        uint   InstanceCount = (uint)Header.z;
        if (MotionID >= InstanceCount) return;

        uint  ActiveLayers = min(LayerCount, max(1u, (uint)ceil(TotalDuration / ChunkDuration - 1e-5)));
        float PlayTime;
        if (bLoop) {
            PlayTime = Time - floor(Time / TotalDuration) * TotalDuration;
            if (PlayTime >= TotalDuration) PlayTime = 0.0;
        } else {
            PlayTime = clamp(Time, 0.0, TotalDuration);
        }

        uint  Layer         = min((uint)floor(PlayTime / ChunkDuration), ActiveLayers - 1u);
        float LayerStart    = float(Layer) * ChunkDuration;
        float LayerDuration = max(min(ChunkDuration, TotalDuration - LayerStart), 1e-6);
        float LocalTime     = saturate((PlayTime - LayerStart) / LayerDuration);

        uint4 Meta = (uint4)LoadTexel(Atlas, 1u + MotionID, Layer, WidthMask, WidthShift);
        uint  R = Meta.x;
        uint  G = Meta.y;
        uint  B = Meta.z;
        uint  A = Meta.w;

        uint TransLen  = (G >= R) ? (G - R) : 0u;
        uint RotLen    = (B >= G) ? (B - G) : 0u;
        uint CustomLen = (A >= B) ? (A - B) : 0u;

        if (TransLen == 0u) return;

        if (TransLen == 1u) {
            float4 P0Tex = LoadTexel(Atlas, R, Layer, WidthMask, WidthShift);
            float2 S0    = UnpackHalf2(P0Tex.w);
            if (S0.x < 0.0) return;
            OutAlive = true;
            OutPos   = P0Tex.xyz;
            OutScale = float3(S0.x, S0.x, max(S0.y, 0.0));
        } else {
            uint  SegCount = (TransLen - 1u) >> 1u;
            float Frame    = LocalTime * float(SegCount);
            uint  I        = min((uint)floor(Frame), SegCount - 1u);
            float Alpha    = saturate(Frame - float(I));

            float4 P0Tex = LoadTexel(Atlas, R + I * 2u,      Layer, WidthMask, WidthShift);
            float4 PVTex = LoadTexel(Atlas, R + I * 2u + 1u, Layer, WidthMask, WidthShift);
            float4 P1Tex = LoadTexel(Atlas, R + I * 2u + 2u, Layer, WidthMask, WidthShift);

            float2 S0 = UnpackHalf2(P0Tex.w);
            float2 S1 = UnpackHalf2(P1Tex.w);
            if (S0.x < 0.0 || (Alpha >= 1.0 && S1.x < 0.0)) return;

            OutAlive = true;
            float2 S = lerp(S0, abs(S1), Alpha);
            OutScale = float3(max(S.x, 0.0), max(S.x, 0.0), max(S.y, 0.0));

            float4 V0, V1;
            UnpackHalf4Pair(PVTex, V0, V1);
            float Dt = LayerDuration / float(SegCount);
            EvalHermite(P0Tex.xyz, P1Tex.xyz, V0.xyz * V0.w, V1.xyz * V1.w, Dt, Alpha, OutPos, OutVel, OutAcc);
        }

        if (RotLen > 0u) {
            float RotFrame = LocalTime * float(RotLen);
            uint  RotI     = min((uint)floor(RotFrame), RotLen - 1u);
            float RotAlpha = saturate(RotFrame - float(RotI));

            float4 PQTex = LoadTexel(Atlas, G + RotI, Layer, WidthMask, WidthShift);
            float4 Q0, Q1;
            UnpackHalf4Pair(PQTex, Q0, Q1);
            OutRot = QuatSlerp(Q0, Q1, RotAlpha);
        }

        if (CustomLen == 1u) {
            OutCustom = LoadTexel(Atlas, B, Layer, WidthMask, WidthShift);
        } else if (CustomLen >= 2u) {
            uint  CSeg   = CustomLen - 1u;
            float CFrame = LocalTime * float(CSeg);
            uint  CI     = min((uint)floor(CFrame), CSeg - 1u);
            float CAlpha = saturate(CFrame - float(CI));

            float4 C0 = LoadTexel(Atlas, B + CI,      Layer, WidthMask, WidthShift);
            float4 C1 = LoadTexel(Atlas, B + CI + 1u, Layer, WidthMask, WidthShift);
            OutCustom = lerp(C0, C1, CAlpha);
        }
    }
};
SparseMotionSampler sparseMotion;
"""


def lowpoly_motion_vertex_shader(*, tex_index=0, use_mpc_time=False):
    """生成配合 LowPolyModel.vertex_shader 使用的 SparseMotion WPO 着色器代码。

    D2 约定：D2.x = MotionID, D2.y = TimeOffset, D2.z = PlayRate (0 视为 1.0), D2.w = Loop (>0.5 循环)。
    """
    time_expr = 'MPC.x' if use_mpc_time else 'Time'
    return SPARSE_MOTION_HLSL + f"""uint MotionID = (uint)max(0.0, round(D2.x));
float PlayRate = abs(D2.z) > 1e-4 ? D2.z : 1.0;
float SampleTime = ({time_expr} + D2.y) * PlayRate;
bool bLoop = D2.w > 0.5;

bool Alive = false;
float3 AnimPos = 0.0;
float4 AnimRot = float4(0.0, 0.0, 0.0, 1.0);
float3 AnimScale = 0.0;
float3 AnimVel = 0.0;
float3 AnimAcc = 0.0;
float4 AnimCustom = 0.0;

if (TexCount > {int(tex_index)}.5) {{
    uint ResIdx = GetResourceIndexFromResourceCollection(TexCollection, {int(tex_index)}u);
    Texture2DArray MotionTex = GetSRVFromHeap(Texture2DArray, NonUniformResourceIndex(ResIdx));
    sparseMotion.Sample(MotionTex, MotionID, SampleTime, bLoop,
                        Alive, AnimPos, AnimRot, AnimScale, AnimVel, AnimAcc, AnimCustom);
}}

if (!Alive) {{
    WPONormal = BaseNormal;
    return -LocalPos;
}}

float3 ScaledLocal = LocalPos * AnimScale;
float3 RotLocal = sparseMotion.RotateByQuat(ScaledLocal, AnimRot);
float3 InvScale = rcp(max(AnimScale, 1e-4));
WPONormal = normalize(sparseMotion.RotateByQuat(BaseNormal * InvScale, AnimRot));
return (RotLocal + AnimPos) - LocalPos;
"""
