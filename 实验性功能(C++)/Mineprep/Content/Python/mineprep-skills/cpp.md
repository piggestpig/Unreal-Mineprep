# Optional C++ (`unreal.mineprep`)

Optional editor helpers from plugin C++. Prefer `import mineprep` / `mineprep.*` where a wrapper exists.

C++ class: `Umineprep` in `Source/Mineprep/Public/MineprepBPLibrary.h` (category `Mineprep|实验性功能(C++)`), exposed in UE Python as **`unreal.mineprep`**.

Mineprep's installer lets users choose whether to install the C++ plugin (and mismatched engine versions usually cannot load it). Keep a clean Python fallback or clear warning whenever calling `unreal.mineprep`.

## Policy

The optional plugin also exposes `unreal.MineprepDetailsView`, a `DetailsView`
subclass for native/flat/custom property layouts and local text overrides. See
[the UI reference](ui.md#optional-c-property-view). Existing standard DetailsViews
receive supplemental post-process key buttons only when they have no native
keyframe handler; Niagara parameter support is retained.

1. Check `mineprep.*` and native `unreal.*` first; use `unreal.mineprep` for capabilities Python cannot perform cleanly (physics asset inspection/box building, bone local bounds, tick-resolution sync, widget screenshots, notification toasts, UI scale, viewport→RT, etc.).
2. Check availability cleanly once (`mp = getattr(unreal, 'mineprep', None); if mp and hasattr(mp, 'fn_name'): ...`) and provide a Python fallback or clear warning when absent. Once a binding's UE 5.8 signature is confirmed in `MineprepBPLibrary.h`, call it directly — do not wrap it in multi-signature trial loops or redundant return-type checks.
3. Do not confuse the C++ class with the Python package:

```python
import mineprep          # Python facade — panel / spawn / ui
unreal.mineprep          # Optional C++ Blueprint Function Library (a class)
# unreal.mineprep.panel  # DOES NOT EXIST — use mineprep.panel(...)
```

`TempBPLibrary` is commented out; ignore it.

## Detect

```python
import unreal

mp = getattr(unreal, 'mineprep', None)
if mp and hasattr(mp, 'show_editor_notification'):
    mp.show_editor_notification('Done', '', unreal.EditorNotificationState.SUCCESS, 3.0, False)
else:
    # clean Python fallback
    pass
```

Inspect `unreal.mineprep.<fn>.__doc__` or `Source/Mineprep/Public/MineprepBPLibrary.h` when checking a signature.

## Call shape

Static methods on the **class**. Out-params become a return tuple.

```python
unreal.mineprep.show_editor_notification(
    'done', '', unreal.EditorNotificationState.SUCCESS, 3.0, False)

scale = unreal.mineprep.set_editor_ui_scale(-1.0)  # <0 → current scale, no change
text, tip = unreal.mineprep.get_widget_text_under_mouse()
```

Check available enums against the installed bindings:

- `unreal.EditorNotificationState`: `NONE`, `PENDING`, `SUCCESS`, `FAIL`
- `unreal.MineprepPostProcessStage`: `SCENE_COLOR_BEFORE_DOF`, `SCENE_COLOR_AFTER_DOF`, `TRANSLUCENCY_AFTER_DOF`, `SSR_INPUT`, `SCENE_COLOR_BEFORE_BLOOM`, `REPLACING_TONEMAPPER`, `SCENE_COLOR_AFTER_TONEMAPPING`
- `unreal.MineprepBodyPhysicsMode`: `DEFAULT`, `KINEMATIC`, `SIMULATED`
- `unreal.MineprepAngularMotion`: `LOCKED`, `LIMITED`, `FREE`

## Functions

| Python | Use when |
|--------|----------|
| `register_polyglot_texts(text_data) -> Array[Text]` | Batch-register `PolyglotTextData` on the game thread. Results preserve input order; invalid entries return empty Text. `Internationalization` detects this optional function and falls back to Python registration on older builds; cached reads do not call it |
| `set_ism_custom_data(component, values, num_floats=8) -> bool` | Optional full-buffer ISM custom-data upload, game thread only. Requires exactly instance-count × stride finite floats; returns false on invalid input before editing. LowPolyModel prefers this binding and falls back to official Python setters when absent. See [eight-channel layout](modelling.md#appearance-fixed-eight-float-layout) |
| `finish_build_texture(texture) -> bool` | Complete an imported source texture's async build, rebuilding invalid platform data synchronously if needed. Optional binding; game thread only. Prefer the preparation entrypoint; see [Texture2D completion](pitfalls/common.md#source-texture2d-completion). Not a painted-RT refresh or a visual correctness test |
| `get_texture_pixel_format(texture) -> TextureRenderTargetFormat \| None` | Query the live uncompressed pixel format of a `Texture2D`, `TextureRenderTarget2D`, or `Texture2DDynamic` on the game thread (returns `None` for compressed or unsupported formats). Used internally by `mineprep.update_texture` / `tex_to_array` without fragile path caching |
| `create_transient_texture2d(width, height, format=RTF_RGBA8_SRGB, filter=TF_NEAREST, address=TA_CLAMP, data_address=0, data_byte_size=0, src_pitch=0, swap_rb=False) -> Texture2D` | Create a single-mip `NeverStream` transient `Texture2D` directly from contiguous memory (`arr.ctypes.data`), bypassing PNG/BMP encoding and Python `TArray<uint8>` element iteration. Game thread only; prefer `mineprep.update_texture(...)` which handles fallback automatically |
| `update_texture_pixels(texture, data_address, data_byte_size, source_format=RTF_RGBA8_SRGB, src_pitch=0, dest_x=0, dest_y=0, width=-1, height=-1, swap_rb=False, flush=False) -> bool` | Update Mip 0 of an existing uncompressed `Texture2D`, non-MSAA `TextureRenderTarget2D` (regenerating mips when `bAutoGenerateMips` is enabled, and auto-recreating a released RT resource), or `Texture2DDynamic` in place via render-thread `RHICmdList.UpdateTexture2D`. Validates `source_format`; for persistent `Texture2D` assets this updates live GPU RHI only and does not modify `TextureSource`. Game thread only; prefer `mineprep.update_texture(...)` |
| `read_texture_pixels(texture, out_data_address, out_byte_size, out_format=RTF_RGBA8_SRGB, src_x=0, src_y=0, width=-1, height=-1, swap_rb=False) -> bool` | Read full or sub-rect pixels from `Texture2D` (CPU `TextureSource` when available — supporting compressed assets without reflecting temporary RHI overrides — else live RHI) or `TextureRenderTarget2D` directly into a caller-allocated buffer (`out.ctypes.data`). Game thread only; prefer `mineprep.tex_to_array(...)` |
| `clear_skeletal_thumbnail_cache() -> bool` | Manually reset default SkeletalMesh/Skeleton thumbnail renderers and run full GC to reclaim their preview worlds. Editor game thread only, outside PIE/SIE, package saving and GC; preserves custom renderers. May briefly stall; does not save assets/config or delete disk caches. No automatic invocation |
| `sync_key_tick_resolution(native_keys) -> bool` | Editor game thread: deduplicates keys' owning sections and synchronizes their Float/Double channel tick resolutions to the owning MovieScene. Prevalidates owners; modifies only changed sections in the caller's transaction. Does not move keys or change tangents/weights, save assets, or open UI. `keys.tangents()` calls it automatically when weights remain enabled. Missing binding: public weighted edits fail before changing keys; the animation converter can fit nonweighted Cubic instead |
| `show_editor_notification(message, sub_text, state=NONE, duration=3.0, use_throbber=False)` | Editor toast. Prefer `mineprep.prints` / `warn` for ordinary script feedback |
| `set_editor_ui_scale(scale) -> float` | Slate UI scale. `scale < 0` returns current without changing |
| `get_widget_text_under_mouse() -> (str, str)` | Widget text + tooltip under the cursor |
| `loc_widget_text_under_mouse(new_text="") -> int` | Empty `new_text` → look up loc table; else set text |
| `draw_viewport_to_render_target(rt, auto_resize=True, block_until_ready=False) -> bool` | Blit viewport into an RT. Screenshot / render choices: [remote.md](remote.md#viewport-screenshot-agent-can-read-the-png) |
| `draw_post_process_stage_to_render_target(rt, stage, auto_resize=True, block_until_ready=False) -> bool` | Same, at a post-process stage |
| `widget_screenshot(widget, path="", delay=0) -> str` | PNG of a UMG widget (required arg; pass `None` for active top-level window). Empty path → `Saved/Screenshots/WidgetScreenshot.png`. `delay` timing: [remote.md](remote.md). Success = saved `.png` path; failure = `WidgetScreenshot: ...` error. Visible capture is attempted first, then offscreen rendering. A PNG does not establish live-tab visibility. Panel shots: [remote.md](remote.md) |
| `get_project_setting(name) -> str` / `set_project_setting(name, value) -> bool` | Project setting by name |
| `open_project_setting(container, category, section)` | Open that Project Settings page |
| `switch_editor_mode(mode_id="EM_ScriptableToolsEditorMode")` | Editor mode |
| `is_editor_mode_active(mode_id="EM_Default") -> bool` | Query mode |
| `activate_scriptable_tool(tool_blueprint) -> bool` | Enter Scriptable Tools mode and start that tool BP |
| `set_global_gravity(vector)` | Chaos gravity |
| `set_tick_run_on_any_thread(object, bool)` | Tick on any thread |
| `get_material_info(track)` / `clean_material(material) -> bool` | Sequencer material track / strip unused material nodes |
| `expose_struct_variables(user_defined_struct) -> bool` | Keyframe buttons on struct vars |
| `gather_property_names(obj, set_enum_key=False) -> (types, keys, source_strings)` | Public BP vars/functions, user-enum values, material/Niagara params. `set_enum_key=True` writes user-enum DisplayName identity (ns `UObjectDisplayNames`, key `{AssetName}.{DisplayNameWithoutSpaces}`) only when namespace/key differ — no `MarkPackageDirty` if already matching |
| `bind_niagara_param(parameter_track, niagara_variable, default_value_data)` | Bind a Niagara parameter track |
| `get_bone_local_bounds(skeletal_mesh, lod_index=0, dominant_weight_only=True) -> (Array[MineprepBoneBounds], str)` | Read-only query of per-bone local vertex bounds and parent-relative `RefSkeleton` transforms on the game thread (`#if WITH_EDITOR`). Does not mutate mesh CPU access flags; returns `([], error)` if unreadable or invalid |
| `build_box_physics_asset(reference_mesh, asset_path, boxes, joints, disabled_pairs, overwrite_existing=True) -> (PhysicsAsset, str)` | Atomically build or overwrite a `UPhysicsAsset` from `MineprepPhysicsBox` / `MineprepPhysicsJoint` / `MineprepDisabledBodyPair` definitions (`#if WITH_EDITOR`, game thread only). Does not mutate `reference_mesh` itself; overwriting an existing asset is non-undoable (`UPhysicsAsset::Modify()` is not called) |
| `inspect_physics_asset(physics_asset) -> (MineprepPhysicsAssetInfo, str)` | Read-only query of `UPhysicsAsset` bodies, joints, and disabled body pairs (`#if WITH_EDITOR`, game thread only). Used by `describe_physics_rig()` and wardrobe PA validation |
| `push_modal_dialog_suppressor(answer_rules) -> int` / `pop_modal_dialog_suppressor() -> Array[MineprepSuppressedDialog]` / `reset_modal_dialog_suppression()` | Nestable game-thread interceptor for `FCoreDelegates::ModalMessageDialog` (off-game-thread calls return safe defaults atomically without touching the stack). Suppresses blocking `FMessageDialog::Open` popups using case-insensitive longest-substring rules; unmatched, ambiguous, or invalid choices fall back to safe defaults (`Ok`/`Cancel`/`No`) and return structured records (`title`, `message`, `message_type`, `options`, `returned`, `matched_preset`). Used automatically by `mineprep.suppress_dialogs()` and `mcptools.PythonTools.run` |

After importing or browsing many skeletal assets, run manually in the Python console:

```python
unreal.mineprep.clear_skeletal_thumbnail_cache()
```

This releases thumbnail preview caches; open asset-editor previews and the current level
remain in use. GC can also reclaim other unreferenced temporary objects. Browsing assets
again recreates thumbnail caches normally; do not call this every frame.

## Other plugin C++ (not this BFL)

Not console APIs. Do not invent Python wrappers. Mention only if the user is in that UI or asked to change plugin C++.

| Code | What it is |
|------|------------|
| `UMineprepSubsystem` | Hotkey register/load. Running one goes through `mineprep.hotkey(...)` → Editor Shortcuts `execute_shortcut` |
| `AddKeyframes` | Details row keyframes for Niagara / color grading |
| `CustomDetailsPanel` | Details customization for `Pawn` (Mover), `SkeletalMeshActor` and ISM/HISM. ISM/HISM show an instance count and a per-component Show/Hide All Instances button. Bulk arrays are created only when shown and removed when hidden; their visibility bypasses the Level Editor's defaults-only filter only for the explicitly shown component. Bulk editing requires single-component selection; viewport single-instance editing and native class-default customization remain available. No CVar is needed |
| `Mineprep.TickInterval` | Console variable for the editor ticker (hotkey BP `Run`) |
| `UMoviePipelineFilmicHDRSetting` / `UMovieGraphFilmicHDRRenderPassNode` | Native Filmic HDR output settings and Movie Render Graph pass node used by `RenderPanel` |

Engine binding crashes still use this machine's Engine install (`Engine/Source` **only if it exists**) — not these plugin files.

## Rebuild

Build the game's Editor target for Mineprep C++ changes. Engine-plugin changes
need a build setup compatible with that engine installation. Moving an Engine
plugin into the project's `Plugins/` directory can violate UBT's dependency
hierarchy; it is not a general repair for missing bindings.
