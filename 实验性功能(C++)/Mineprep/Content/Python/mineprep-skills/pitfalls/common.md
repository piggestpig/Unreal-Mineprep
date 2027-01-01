# Pitfalls (common)

Failures that show up across tasks. Prefer these fixes before inventing new plumbing.

Module-specific references (read the relevant topic):

| File | When |
|------|------|
| [ui.md](ui.md) | Layout, PropertyGroup, UMG Geometry, paint RT |
| [structure.md](structure.md) | spawn helpers, stairs/fence/roof, MC↔UE axes |
| [anim.md](anim.md) | Control Rig, AnimSequence bone tracks |
| [mesh.md](mesh.md) | `merge_skm`, Geometry Script |
| [vat.md](vat.md) | VAT Tools bake / DA copy |
| [../remote.md](../remote.md) | RE Unicode, screenshots, panel DebugMode |
| [../parallel.md](../parallel.md) | `delay` / `tick` / `asynctask` / `thread` / `asyncthread` / `until` |

## Reload / class identity

| Symptom | Cause | Fix |
|---------|--------|-----|
| `KeyError` / wrong Layout after edit | `importlib.reload` duplicated `Layout`/`PropertyGroup` | `mineprep.reload()` (in-place; do not `importlib.reload`) |
| A separately imported function stays old after reload | `from mineprep import screenshot` keeps its own binding | Re-import `screenshot`, or use `mineprep.screenshot`; assigning the module return value does not refresh the function binding |
| MCP `run` still calls old `mineprep.structure` after `reload()` | Shared snippet namespace kept the pre-reload module; another agent in this editor sees it too | `import mineprep.structure` again in that snippet, or call `mineprep.*`. [../remote.md](../remote.md) |
| Panel shows old fields / ops use old names | Registration alone does not reload code; open panels retain objects | Full `mineprep.reload()` clears reloadable Mod submodules; reopen the panel. Other lifecycles: [../mods.md](../mods.md) |
| Props attrs empty in ops | Read class attrs or passed class not instance | Instantiate `Props()` in the UI; pass its values to core operations. [Callable operations](../mods.md#callable-operations) |
| Re-import JSON but mesh unchanged | `import_block` skips existing asset | `reload=True` when the source changed; no asset deletion is needed |
| `ValueError` on an existing block mesh (`MineprepModelFrame`) | Tag is not `cell-center-1` | `reload=True` or clear the mesh. Item meshes are not checked. [../structure.md](../structure.md) |
| `unreal.mineprep.panel` missing | C++ BFL ≠ Python module | `import mineprep` then `mineprep.panel`; experimental C++: [../cpp.md](../cpp.md) |
| `spawn_block` / `spawn_item` / `spawn_preset` / `attach` logs `不存在` after `reload()`; actor still appears; `loc=` ignored | Blueprint wrote `mineprep.ActorCache`; handshake is `mcvars.ActorCache` (`spawn_mob` is pure Python and unaffected) | Assign `mcvars.ActorCache` (and spawn name/id caches). Restart also works until the next reload. [../api.md](../api.md#spawn) |

## Instantiation / redraw

| Symptom | Cause | Fix |
|---------|--------|-----|
| Details empty / errors | `layout.prop(MyProps)` class | `layout.prop(MyProps())` |
| `super().__init__` then create props | `draw()` already ran | Instantiate PGs **before** `super().__init__` |
| Infinite panel rebuild | `redraw()` inside `draw()` | Never; use `Layout.hide` / partial updates |

SoftObjectPath, named `prop` arrays, fill, hide-column, `save`/`load` (`/Game` strings vs assets): [ui.md](ui.md) / [../ui.md](../ui.md).

## Rotator

A user-supplied triple is **roll, pitch, yaw**, the same order as the details panel (横滚, 俯仰, 偏转) and as `Rotator` positional arguments. Write keywords: `(0, -11, -30)` → `Rotator(roll=0, pitch=-11, yaw=-30)`.

`unreal.Rotator(0, 90, 0)` is therefore Pitch 90 (fence rails stand vertical), not Yaw 90.

Level Sequence transform channels store the same order: `Rotation.X` roll, `Rotation.Y` pitch, `Rotation.Z` yaw.

MC structure facing / uvlock / roofs: [structure.md](structure.md). Character Control Rig axes: [anim.md](anim.md).

## UE 5.8 Python / Asset Quirks

| Symptom | Cause | Fix |
|---------|--------|-----|
| Slow object scans | An unfiltered iterator visits unrelated objects | Pass the target class to `unreal.ObjectIterator(cls)` when known. For PhysicsAsset bodies use `mineprep.mob.rig_assets.iter_skeletal_body_setups(pa)`. |
| `AttributeError: 'Quat' object has no attribute 'inverse'` | UE 5.8 Python does not bind `FQuat::Inverse` | For unit quaternions use the conjugate: `unreal.Quat(-q.x, -q.y, -q.z, q.w)` |
| Extruded `import_item` mesh spawns upside-down in hand | `mineprep.import_item` (`100×100×6.25 cm` for a default 16×16 image) maps `+X` right, **`-Y` image top (`+Y` bottom)**, `+Z` front normal | Account for `-Y = top` when authoring handheld/prop rotations |
| `DeprecationWarning` on `EditorLevelLibrary` actor calls | `EditorLevelLibrary` is deprecated in UE 5.8 | Use `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)` for actor listing, selection, spawning, and deletion |

## Generator panel errors

For missing widget caches, unknown mob names or uncertain spawn outcomes, follow
[placement recovery](../api.md#recover-a-failed-placement). Use `spawn_structure`
for supplied structure files or composed cells; see [structure.md](../structure.md).

## Textures / RT

| Symptom | Cause | Fix |
|---------|--------|-----|
| First sample / bake **all black**; second run OK | May be unfinished source Texture2D compilation or invalid platform data | Follow completion guidance below; do not use `modify()` / Landmass force-update as an asynchronous-build wait |
| Canvas RT goes **white / empty** after load, save, or `force_update` | `force_update_texture(rt)` → `UpdateResource()` rebuilds GPU from **clear color** | Never `force_update` a **painted** canvas RT. Only after **create / resize**, and **before** blit or paint |
| Exported PNG / saved skin **much darker** than the paint view | `RTF_RGBA8` is linear; PNG writer dumps U8 bytes | `RTF_RGBA8_SRGB`. Do **not** also set `target_gamma=2.2` on an sRGB RT |

### Source Texture2D completion

- **Source `Texture2D` vs painted `RenderTarget2D`**: imported `Texture2D` assets may compile asynchronously on the GPU, whereas painted canvas RTs hold live GPU drawing state.
- For pixel-art settings + build completion on a `Texture2D`, call `mineprep.prep_texture(tex)`. To finish a `Texture2D`'s async build without changing filter/compression settings, call `unreal.mineprep.finish_build_texture(tex)` on the game thread when available.
- **Never** call `force_update_texture` on a painted canvas RT after drawing—it recreates the GPU resource from clear color and wipes the canvas. See [../ui.md](../ui.md#sketch-rt) and [ui.md](ui.md). VAT bake DA: [vat.md](vat.md).

## Materials / Custom HLSL

| Symptom | Cause | Fix |
|---------|--------|-----|
| `WorldPositionOffset` wired to a Custom node `AdditionalOutput` stays `0` while `VertexInterpolator` outputs still run | UE 5.8 WPO translation reads the 0-initialized `inout` local without invoking the side-effect `CustomExpression` | Wire `WorldPositionOffset` to the Custom node's main **`return` pin (`OutputIndex = 0`, `CMOT_Float3`)**, keeping extra outputs like `Normal` in `AdditionalOutputs` |
| Pixel-art surfaces show bright white/grey seam dots even in Unlit / TSR-off / NoMipmaps | Feeding stepped `PointSampledUVs` into implicit-derivative `Texture2DSample` with an anisotropic/linear sampler spikes `ddx`/`ddy` on every texel edge | Pass continuous UVs; compute `ddx`/`ddy` outside `[branch]`, sample Mip 0 via `Texture2DSampleLevel(..., 0)` when `mip <= 0`, and use `Texture2DSampleGrad` when `mip > 0` |
| Emissive color turns greyscale on a Custom node | `AdditionalOutput` defaulted to `CMOT_Float1` | Explicitly set `OutputType = CMOT_Float3` for RGB outputs (`BaseColor`, `EmissiveColor`, `Normal`, `WPO`) |
| Inline material edits disappear on rebuild or Undo | A rebuilt component may lose its MID, or the editor may lack parameter GUIDs | [Create an independent inline material](../api.md) with `mineprep.create_inline_material(component, source, parameters=...)` and bind it in the edit transaction. |

## warn

```python
mineprep.warn(f'导入方块失败: {source}', exc)  # Exception → full traceback
```

Pass the exception object, not only `str(exc)`.

## Threads / tickers

Full decorator rules: [../parallel.md](../parallel.md).

| Symptom | Cause | Fix |
|---------|--------|-----|
| Editor hang / `@thread` callback never runs | `register_ticker_callback(delay=0)` busy-loop holds the GIL so the worker cannot `set_result` | Use the provided `@thread` (Slate poll) or `@asynctask`; never ticker `delay=0` returning `True` to wait on a `Future` |
| `accessed from a thread that is not the game thread` | `unreal.*` / `prints` inside `@thread` / `@asyncthread` | Stdlib / numpy only in the worker; UE work in `callback` or `@asynctask` |
| `@asyncthread` function never runs | Wrapper is a generator; `work()` alone does not start the thread | `yield from work()` inside `@asynctask`, or use `@thread` for fire-and-forget |
| `ValueError: generator already executing` from `@asynctask` | UE work inside a step re-entered Slate post-tick → nested `next()` | Current runners skip nested ticks. Do not roll a custom ticker that `next()`s the same gen. [../parallel.md](../parallel.md#re-entrancy-same-thread) |
