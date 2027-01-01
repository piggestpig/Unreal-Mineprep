# Sparse Motion Textures (`SparseMotion` v2)

`mineprep.SparseMotion` encodes sparse, random-access GPU animation curves into a single `UTexture2DArray` (`PF_A32B32G32R32F` / `TC_HDR_F32`), primarily targeting **Niagara GPU particles** (with optional lightweight `LowPolyModel` WPO testing).

Modules:
- `mineprep/motion_data.py` — pure NumPy core (`SparseMotion`, `LayerTrack`, `squash_scale`, `compose_motion_transform`, DX10 `.dds` IO, CPU 1:1 `sample()`, HLSL snippets). No Unreal dependency.
- `mineprep/motion.py` — UE bridge (`save_motion_texture`, `import_motion_dds`, `configure_motion_texture_array`).

---

## 1. Quick Start

```python
import numpy as np
import mineprep

t = np.linspace(0.0, 2.0, 121)
p = np.column_stack((200.0 * t, np.zeros_like(t), 980.0 * t - 490.0 * t**2))

motion = mineprep.SparseMotion(2.0)
motion.add_sampled(t, p)
tex = motion.save_asset('/Game/mc/motion/TA_Jump')
```

- Default `chunk_duration=1.0` s, `space='absolute'` (Actor-local cm), `error_scale=1.0` (`pos=1.0 cm`, `rot=1.0°`, `scale=0.01`, `custom=0.01`), `strict=False`.
- A quadratic parabola fits into **1 Hermite segment (3 texels/layer)** automatically.

---

## 2. Common Features

### Batch animation (`add_batch`)

Use `add_batch()` to fit many motions at once. This example launches 10,000 instances with different initial velocities.

```python
import numpy as np
import mineprep

t = np.linspace(0.0, 2.0, 121, dtype=np.float32)
n = 10_000
rng = np.random.default_rng(42)
v0 = rng.uniform([-300, -300, 400], [300, 300, 900], size=(n, 3)).astype(np.float32)
pos = v0[:, None, :] * t[None, :, None]
pos[:, :, 2] -= 490.0 * t * t

motion = mineprep.SparseMotion(2.0, error_scale=2.0)
ids = motion.add_batch(t, pos)
tex = motion.save_asset('/Game/mc/motion/TA_Debris')
```

Use `float32` inputs to save memory. The encoder processes up to `batch_size=4096` motions at once, with vectorized paths for static and single-segment transforms and constant Custom data.

| Optional input | Shape for N motions and F frames |
|---|---|
| `rotators` (pitch, yaw, roll) or `rotations` (quaternions) | `(N,F,3)` or `(N,F,4)` |
| `scales` | `(N,F,3)`, `(N,F,1)` or scalar |
| `velocities` (cm/s) | `(N,F,3)` or `(N,F,2,3)` |
| `alive` | `(N,F)`, `(F,)` or `(N,1)` |
| `custom` | `(N,F,4)` |

> **Broadcast rules (unambiguous even when `N == F`)**:
> - 2D `(F, D)` **always** means a shared time series across all `N` instances; pass per-instance constants explicitly as `(N, 1, D)` and global constants as `(D,)`.
> - Dual-tangent `(leave, arrive)` velocities in `add_batch()` **must** be 4D `(N, F, 2, 3)` or `(1, F, 2, 3)`; 3D `(N, F, 3)` always means single-vector velocity.

### Exact Keyframes (`LayerTrack.from_keyframes`)

For deterministic analytical arcs or sharp bounce collisions without curve fitting, construct a layer directly with explicit positions and `(leave, arrive)` tangents:

```python
import mineprep

track = mineprep.LayerTrack.from_keyframes(
    positions=[[0, 0, 200], [100, 0, 0], [200, 0, 150]],
    vel_leave=[[200, 0, 0], [200, 0, 600]],
    vel_arrive=[[200, 0, -800], [200, 0, 0]],
)
motion = mineprep.SparseMotion(1.0)
motion.add_layer_tracks([track])
```

### Full XYZ Scale, Zero Scale & Lifetime

- `scales` supports independent 3-axis XYZ scale in `[0, 65535]` (including `0.0`, e.g. `(0, 0, 0)` or `(1, 0, 1)`), completely decoupled from visibility/lifetime.
- `mineprep.squash_scale(uniform_scale, squash_z)` returns volume-preserving `(ScaleX, ScaleY, ScaleZ)`.
- `alive` (bool mask) encodes exact segment-local visibility windows (`~0.244 ms` resolution per 1s layer), isolating separate lifecycles (no respawn bleed before disappearance) and preserving brief flashes (e.g. 15 ms static flash = 1 texel).

### Custom Track: Linear vs Strict Step

Always specify `custom_interp` explicitly (never inferred from dtype):
- `custom_interp='linear'` (default): continuous `float4` curves (color, emissive, dissolve, weights).
- `custom_interp='step'`: discrete states without blending (VAT clip IDs, material/variant IDs); validates both state equality and actual bin switch time (`step_time_tol=0.001` s, unaffected by `error_scale`) and uses only **1 texture Load** on GPU.

### `.dds` Roundtrip & Local Edits

`motion.to_dds(path)` / `SparseMotion.from_dds(path)` preserves all encoded track pixels and decoded curves bit-for-bit without Unreal (`148`-byte DX10 `R32G32B32A32_FLOAT` header + raw `<f4`; repacking without an explicit `width` may re-select layer width or deduplication layout):

```python
# Continue from Quick Start. Keep a DDS copy for later edits.
path = motion.to_dds('Temp/TA_Jump.dds')
loaded = mineprep.SparseMotion.from_dds(path)
new_positions = p.copy()
new_positions[:, 2] *= 0.75
loaded.set_sampled(0, t, new_positions)
loaded.save_asset('/Game/mc/motion/TA_Jump')  # in-place overwrite preserves UE refs
```

- `motion.sample(motion_id, time, loop=False)` evaluates on CPU with exact 1:1 float32 parity against GPU HLSL (retaining raw curve tangents; consumers zero velocity when clamped past `[0, TotalDuration]`).

---

## 3. Large-Scale Animation, Reuse & Diagnostics

### Relative Space & Motion Library (`MotionID` Reuse)

`MotionID` is a **motion group index** (`MotionCount`), decoupled from particle/instance count. In `space='relative'`, ten or a hundred thousand particles can share a handful of clips with per-instance `BasePos / BaseRot / BaseScale`, `TimeOffset`, `PlayRate`, and `Amplitude`:

```python
import numpy as np
import mineprep

t = np.linspace(0., 2., 121)
zero = np.zeros_like(t)
jump_offset = np.column_stack((zero, zero, 100 * t * (2 - t)))
sway_rot = np.column_stack((zero, zero, 15 * np.sin(np.pi * t)))
spin_rot = np.column_stack((zero, 180 * t, zero))
squash_xyz = mineprep.squash_scale(1., 1. + 0.2 * np.sin(np.pi * t))
lib = mineprep.SparseMotion(2.0, space='relative')
jump_id = lib.add_sampled(t, jump_offset)
sway_id = lib.add_sampled(t, np.zeros_like(jump_offset), rotators=sway_rot)
spin_id = lib.add_sampled(t, np.zeros_like(jump_offset), rotators=spin_rot, scales=squash_xyz)
tex = lib.save_asset('/Game/mc/motion/TA_MotionLibrary')
```

- **Consumer composition contract** (mirrored by `mineprep.compose_motion_transform(...)`):
  - `MotionID < 0` (e.g. `-1`): skip sampling and keep the instance's `BaseTransform` (zero texture loads).
  - `SampleTime = Time * PlayRate + TimeOffset` (`PlayRate = 0` freezes at `TimeOffset`; `-1` reverses; velocity scales by `PlayRate`, acceleration by `PlayRate²`).
  - `Absolute`: `Pos = P`, `Rot = Q`, `Scale = BaseScale * S`.
  - `Relative` (Actor-local axis, default): `Pos = BasePos + P * Amplitude`, `Rot = QuatMul(Q, BaseRot)`, `Scale = BaseScale * S` (`BaseScale` does not scale `P`).
  - `Relative` (Instance-local axis, optional): `Pos = BasePos + Rotate(P * Amplitude, BaseRot)`, `Rot = QuatMul(BaseRot, Q)`, `Scale = BaseScale * S`.
- **Zero-displacement fast path**: active tracks with `(0, 0, 0)` position across the whole layer and non-empty RS/Custom automatically set `PosLen = 0` (saving 1–3 GPU Loads).

### Precision Control (`error_scale`) & Fit Diagnostics

| Tier | `error_scale` | `pos_tol` | `rot_tol_deg` | `scale_tol` | `custom_tol` |
|---|---:|---:|---:|---:|---:|
| Fine | `0.5` | `0.5 cm` | `0.5°` | `0.005` | `0.005` |
| **Default** | **`1.0`** | **`1.0 cm`** | **`1.0°`** | **`0.01`** | **`0.01`** |
| Large-scale | `2.0` | `2.0 cm` | `2.0°` | `0.02` | `0.02` |

- **Priority**: explicit per-channel `*_tol` > call `error_scale` > constructor `error_scale` > default base (multipliers override, never stack). Static endpoint continuity tolerances, lifetime events, step switch timing (`step_time_tol=0.001` s), and `max_seg_angle_deg=150°` are never relaxed by `error_scale`.
- **Diagnostics**: `motion.fit_report(top=10)` reports maximum errors at sampled times, position RMS error, explicit velocity error in cm/s, visibility mismatches, lost events, and the worst affected tracks. `strict=True` rejects a failed fit before modifying any motions. `set_sampled()` replaces the edited motion's diagnostics. `set_layer_track()` and DDS reload mark the report unavailable.
- **Memory & padding inspection**: `motion.stats()` reports `width`, `height`, `active_layers`, `peak_layer`, `used_texels`, `allocated_texels`, `padding_ratio`, `vram_mb`, and per-track dedup savings (`pos_saved_texels`, `rs_saved_texels`, `custom_saved_texels`).

### Lightweight `LowPolyModel` Preview (Testing Only)

For quick agent/script verification without building a Niagara system:

```python
m_vis = mineprep.LowPolyModel('MotionPreview', max_wpo=motion.max_displacement())
m_vis.textures = [tex]
m_vis.vertex_shader = mineprep.lowpoly_motion_vertex_shader(tex_index=0)
for mid in range(len(motion)):
    m_vis.box((0, 0, 0), color=(0.2, 0.8, 0.4), custom=mineprep.lowpoly_motion_custom(mid))
actor = m_vis.spawn(position=(0, 0, 2))
```

- Always use `lowpoly_motion_custom(mid, time_offset=0.0, play_rate=1.0, loop=True)` (since `PlayRate = 0.0` pauses playback).
- For Sequencer time, pass `use_mpc_time=True` to `lowpoly_motion_vertex_shader` and [key MPC1](sequencer.md#material-parameter-collections) in seconds. Use `loop=False` to hold the end pose.

---

## 4. Protocol Reference (`sparse-motion-f32-2`)

- **Texture settings**: `TC_HDR_F32` (`PF_A32B32G32R32F`), `srgb=False`, `TMGS_NO_MIPMAPS`, `TF_NEAREST`, `TA_CLAMP`, `never_stream=True`, `compression_no_alpha=False`, `PowerOfTwoMode=None`.
- **Dimensions**: power-of-two `Width ∈ [256..8192]`; **`Width * Height <= 16,777,216`** (`2^24`); `2 <= ArraySize <= 512` (1-layer clips pad 1 zero slice for DX10 DDS `UTexture2DArray` import).
- **Single-layer layout** (`Addr = y * Width + x`):
  - **`Addr 0` — Header**: `(TotalDuration_f32, ChunkDuration_f32, float(MotionCount), float(Version | (ActiveLayers << 8) | (bRelative << 18)))`. HLSL validates `Version == 2u` and `1 <= ActiveLayers <= LayerCount`.
  - **`Addr 1 + MotionID` — Independent 3-Track Metadata**: `(PosAddr, RSAddr, ±CustomAddr, PosLen | (RSLen << 8) | (CustomLen << 16))` — exact FP32 integers, cast directly via `(uint)abs(...)` and `(uint)MetaRaw.w` (**never `+ 0.5`**). `MetaRaw.z < 0` selects Custom step mode. `Meta.a == 0` = hidden layer (0 data Loads).
  - **Position `[PosAddr, +PosLen)`**: `0` = active zero-offset fast path (when `Meta.a != 0`); `1` = static `[P0]`; `2M + 1` (`M <= 127`) = Hermite `[P0, V01, ..., PM]`.
    - `P_i.w` = exact 24-bit int `Start12 | (End12 << 12)` (`0..4094` = `[0, 1]`, `End12 == 4095` = closed end including `Alpha == 1.0`). Active Hermite segments remap onto `[ActiveStart, ActiveEnd]` (`ActiveAlpha`, `ActiveDt`).
    - `V` = `Half4x2(V0_leave, V1_arrive)` (`+ 0x00800000u`), power-of-2 velocity multiplier (`2^-14..2^15`, fallback `65504`).
  - **RotationScale `[RSAddr, +RSLen)`**: unified **BRT v4** pixel layout (`pack_rotation_scale` / `unpack_rotation_scale`, `+ 0x00800000u`, allowing `scale >= 0` up to `65535`). `0` = identity + `(1,1,1)`; `1` = static (1 Load); `N >= 2` = `N - 1` segments (2 Loads, SLERP + linear XYZ scale).
  - **Custom `[abs(CustomAddr), +CustomLen)`**: `0` = none; `1` = constant `float4`; `N >= 2` = linear (`B > 0`, `N - 1` segs, 2 Loads) or step (`B < 0`, `N` uniform bins, 1 Load). Identical bytes deduplicate even across linear/step modes.
- **Built-in HLSL exports**: `mineprep.SPARSE_MOTION_HLSL` (`struct SparseMotionSampler`) and `mineprep.SPARSE_MOTION_NIAGARA_HLSL` (GPU Compute dual-mode: exact replay + physics follow with analytical critical-damping step when `Damping < 0`, Clamp-end velocity zeroing, and `OutResetPrev` motion-vector reset).

### Hard Pitfalls

- **Never add `+ 0.5` before casting addresses/descriptors**: above `2^23`, `+ 0.5` rounds odd addresses by +1. Use direct `(uint)abs(...)` and `(uint)MetaRaw.w`.
- **Never wire `OutActive` directly to `Particles.Alive` in Niagara**: particles that spawn mid-animation or loop would be permanently killed before their birth time. Prefer wiring `OutActive` to `Particles.VisibilityTag` (e.g. `OutActive ? 0 : -1`, with `PreviousActive = (VisibilityTag == 0)` — culls hidden instances at zero extra attribute cost, keeps `MotionID < 0` free particles visible via `OutActive = PreviousActive`, and cleanly decouples wakeup from valid zero scale). Under `MotionVectorSetting = Precise`, do **not** zero `OutScale` while hidden; use `OutResetPrev` to overwrite `Particles.Previous.Position` (`SimPos - SimVel * DeltaTime`), `Previous.MeshOrientation` (`SimRot`), and `Previous.Scale` (`OutScale`) on wakeup/loop-wrap frames to eliminate motion-blur streaks.
- **Never use `Engine.Emitter.ExecIndex` as a stable particle/motion ID**: `ExecIndex` shifts on particle death (swap-and-pop) and multi-burst spawns; use `Particles.UniqueID` (or a Spawn-stored index), and map any out-of-range/masked particles to `MotionID < 0` before the Custom HLSL node.
- **Niagara GPU Sim only**: `UNiagaraDataInterface2DArrayTexture` requires `GPUCompute Sim` and `#if GPU_SIMULATION ... #endif` around body code so CPU VectorVM pre-compilation succeeds.
- **Never assemble `Texture2DArray` from mismatched-size `Texture2D`s**: always export through DX10 `.dds` (`save_asset` / `to_dds`).
