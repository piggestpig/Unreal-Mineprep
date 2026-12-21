# Sparse Motion Textures (`SparseMotion`)

`mineprep.SparseMotion` encodes variable-length, multi-instance GPU animation curves into a single `UTexture2DArray` (`PF_A32B32G32R32F` / `TC_HDR_F32`) shared by **Niagara GPU emitters**, **ISM WPO materials (including stacked VAT)**, and **`LowPolyModel`**.

Modules:
- `mineprep/motion_data.py` — pure NumPy core (`SparseMotion`, `LayerTrack`, `squash_scale`, adaptive curve fitting, DX10 `.dds` read/write, CPU 1:1 `sample()`, HLSL snippets). No Unreal dependency.
- `mineprep/motion.py` — UE bridge (`save_motion_texture`, `import_motion_dds`, `configure_motion_texture_array`).

## Quick start

```python
import numpy as np
import mineprep

m = mineprep.SparseMotion(total_duration=2.4, chunk_duration=1.0)
t = np.linspace(0.0, 2.4, 241)

# 1) Parabola (auto-fits to 1 Hermite segment = 3 texels/layer)
p0, v0, g = np.array([0., 0., 50.]), np.array([150., 0., 520.]), np.array([0., 0., -980.])
m.add_sampled(t, p0 + v0 * t[:, None] + 0.5 * g * (t[:, None] ** 2), pos_tol=0.5)

# 2) Bounce + volume-preserving slime squash + pop-kill
z = np.where(t < 0.4, 200. - 1250. * t**2, np.maximum(0., 380. * (t - 0.4) - 490. * (t - 0.4)**2))
sq = 1.0 - 0.45 * np.exp(-((t - 0.4) / 0.08) ** 2)
m.add_sampled(t, np.column_stack((80. * t, np.full_like(t, 120.), z)),
              scales=mineprep.squash_scale(1.0, sq), alive=(t < 1.5),
              rotators=np.column_stack((np.zeros_like(t), 360. * t, np.zeros_like(t))),
              custom=np.column_stack((t / 2.4, 1. - t / 2.4, np.full_like(t, 0.5), np.ones_like(t))))

# 3) Static pose (1 texel/layer; identical tracks auto-deduplicate)
m.add_static([200., 0., 50.], scale=(1.5, 0.75), custom=[[0.2, 0.8, 0.9, 1.0]])

# Export directly as single self-contained UTexture2DArray via DX10 DDS
tex_array = m.save_asset('/Game/mc/motion/TA_MyAnim')
```

## Editing & lossless `.dds` roundtrip

DX10 `R32G32B32A32_FLOAT` `.dds` stores uncompressed raw `float32` slices (`148`-byte header + `(Slices, H, W, 4)` `<f4`):
- `m.to_dds(path)` / `SparseMotion.from_dds(path)` round-trips bit-for-bit without Unreal.
- Edit a single instance without touching others via `m.set_sampled(motion_id, ...)` or `m.set_layer_track(motion_id, layer_idx, track)`, then re-import in place via `m.save_asset(asset_path)` (`replace_existing=True` preserves Material/Niagara references).
- `m.pack_layers()` returns compact per-layer `(H_k, W, 4)` arrays (decoupled from uniform `Texture2DArray` padding); `m.pack_array()` pads to uniform height for `Texture2DArray`.
- `m.sample(motion_id, time, loop=False)` evaluates on CPU with exact 1:1 parity against GPU HLSL; `m.stats()` reports dimensions, VRAM, and deduplication savings.

## Encoding contract (`sparse-motion-f32-1`)

- **Texture settings**: `TC_HDR_F32` (`PF_A32B32G32R32F`), `srgb=False`, `TMGS_NO_MIPMAPS`, `TF_NEAREST`, `TA_CLAMP`, `never_stream=True`, `compression_no_alpha=False`, `PowerOfTwoMode=None`.
- **Dimensions**: `Width` is power-of-two (`256..8192`); **`Width * Height <= 16,777,216`** (`2^24`, keeping all FP32 integer addresses exact); `2 <= ArraySize <= 512`. Short 1-layer clips (`TotalDuration <= ChunkDuration`) pad 1 zero slice so UE imports the DX10 `.dds` as `UTexture2DArray` rather than `UTexture2D`, and shaders mask it via `ActiveLayers`.
- **Single-layer layout** (linear `Addr = y * Width + x`, Actor-local absolute coordinates):
  - `Addr 0` — **Header**: `(TotalDuration, ChunkDuration, float(InstanceCount), float(VersionFlags))`.
  - `Addr 1 + MotionID` — **Metadata**: monotonic half-open `(R, G, B, A)` covering Translation `[R, G)`, Rotation `[G, B)`, Custom `[B, A)`. Cast directly with **`(uint4)MetaRaw`** (never `+ 0.5`, which rounds odd addresses above `2^23`!). Hidden layer = `(0, 0, 0, 0)`.
  - **Translation `[R, G)`**: `0` = hidden, `1` = static `[P0]`, `2M + 1` = `[P0, V01, P1, ..., PM]` uniform Hermite segments across `LayerDuration = min(ChunkDuration, TotalDuration - LayerStart)`.
    - `Pn.xyz` = `fp32` position (cm); `Pn.w` = `Half2` `(ScaleXY, ScaleZ)` with `+ 0x00800000u` bias. Negative `ScaleXY` at `S0.x < 0` (or `Alpha >= 1 && S1.x < 0`) signals dead/kill; alive segments interpolate `lerp(S0, abs(S1), Alpha)` so objects don't prematurely shrink before pop-kill.
    - `V_seg` = `Half4x2` `(V0_leave, V1_arrive)` where `V.xyz * V.w` is physical velocity (`cm/s`) using power-of-2 multiplier `2^clip(ceil(log2(m)), -14, 15)` (fallback `65504`) to prevent float16 underflow/NaN.
  - **Rotation `[G, B)`**: independent `RotLen = B - G` segments (`0` = identity). Each texel packs `Half4x2` `(Q0, Q1)` pre-aligned (`dot >= 0`), auto-subdivided `<= 150°/seg`, interpolated with **SLERP**.
  - **Custom `[B, A)`**: `0` = none, `1` = constant `float4`, `N >= 2` = `N - 1` linear `float4` segments.

## Quick preview via `LowPolyModel`

`LowPolyModel.textures` accepts `UTexture2DArray` directly (via `TextureCollection` + `GetSRVFromHeap(Texture2DArray, ...)`). Use `mineprep.lowpoly_motion_vertex_shader()` with `custom=[motion_id, time_offset, play_rate, loop_flag]` and raise `bounds_scale` on ISM components when WPO moves instances far from origin:

```python
m_vis = mineprep.LowPolyModel('MotionPreview')
m_vis.textures = [tex_array]
m_vis.vertex_shader = mineprep.lowpoly_motion_vertex_shader(tex_index=0)
for mid in range(len(m)):
    m_vis.box((0, 0, 0), color=(0.2, 0.8, 0.4), custom=[float(mid), 0.0, 1.0, 1.0])
actor = m_vis.spawn(position=(0, 0, 2))
```

## Hard pitfalls

- **Never cast Metadata with `(uint)(MetaRaw + 0.5)`**: above `8,388,608` (`2^23`), FP32 ULP is `1.0` and `+ 0.5` rounds odd addresses up by 1 texel. Always use `(uint4)MetaRaw` and `(uint)Header.z`.
- **Never assemble `Texture2DArray` from mismatched-size `Texture2D`s**: UE's `UpdateSourceFromSourceTextures` bilinear-resizes mismatched slices and corrupts bit-packed floats. Always export via DX10 `.dds` (`save_asset` / `to_dds`).
- **Niagara CustomHLSL vs Material Custom HLSL**: Niagara `UNiagaraDataInterface2DArrayTexture` is **GPU Sim only** and must be called directly inside the CustomHLSL node body (`MotionTex.LoadTexture(x, y, layer, 0, outVal)` / `MotionTex.TextureDimensions(dims)`), not passed into a nested `struct`. Material Custom nodes take a `TextureObject` (`Texture2DArray`) and work with `SPARSE_MOTION_HLSL`'s `struct SparseMotionSampler`.
- **ISM `MotionID` & RT shadows**: always pass `MotionID` through `PerInstanceCustomData` (never `InstanceId` / `SV_InstanceID`, which changes under frustum culling), raise `bounds_scale` for large WPO displacement, and enable `evaluate_world_position_offset_in_ray_tracing` (`bEvaluateWorldPositionOffsetInRayTracing`) on the ISM component so Ray Tracing / Lumen shadows follow WPO (`LowPolyModel` enables it automatically when `vertex_shader` is set).
