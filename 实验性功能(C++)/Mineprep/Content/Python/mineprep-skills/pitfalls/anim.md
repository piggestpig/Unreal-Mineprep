# Pitfalls — Control Rig / AnimSequence / MCAnimConverter

Sequencer & Control Rig API: [../sequencer.md](../sequencer.md) · Character motion craft & Bedrock axes: [../anim-biped.md](../anim-biped.md) · `Rotator` keywords: [common.md](common.md#rotator).

Mineprep `sequencer` / `keyframe` / `Rig` edit **Level Sequence**. Skeletal bone tracks on an `AnimSequence` asset use engine APIs (or `mineprep.animation.write_anim_tracks`), not `actor.rig`.

## AnimSequence bone tracks (≠ Level Sequence)

After IK retargeting between skeletons, inspect the root and pelvis orientation in the target preview pose and during playback. Different local axes can tilt the entire character even in an idle clip.

| Goal | Do | Do not |
|------|----|--------|
| List track names | `unreal.AnimationLibrary.get_animation_track_names(anim)` | |
| Clip key count | `unreal.AnimationLibrary.get_num_keys(anim)` (whole clip, not per-bone) | |
| Delete a bone track | `unreal.AnimationLibrary.remove_bone_animation(anim, bone_name=..., include_children=False, finalize=True)` | |
| Clear keys but keep CONTROL channels / defaults | Remove keys on MovieScene channels; if `not ch.has_default()`, `ch.set_default(keys[0].get_value())` | `remove_bone_animation` — drops track and defaults |
| Read poses / keys on `AnimationSequencerDataModel` | Evaluate poses (`AnimationLibrary` / `AnimPoseExtensions`) or inspect section channels `"{bone}_CONTROL.*"` | Assume raw rotation-key arrays are populated |

Zero-key channels can still hold a constant pose (`ch.has_default()` / `ch.get_default()`):

```python
asd = unreal.load_object(None, anim.data_model_interface.get_path_name())
section = list(asd.get_tracks()[0].get_sections())[0]
for ch in section.get_all_channels():
    if ch.get_num_keys() == 0 and ch.has_default():
        val = ch.get_default()
```

## Control Rig (Level Sequence)

Hang Control Rig tracks on the **SKM** possessable (an Actor-level track yields an empty hierarchy). For split characters, target `actor.rig('Head')` vs the body SKM. Pass custom rigs as a keyword (`rig(rig_class=...)`) — a positional string is a component filter. Inspect local axes with `rig.describe()` when onboarding a new skeleton or when a rotation behaves unexpectedly.

| Symptom | Cause | Fix |
|---------|--------|-----|
| Pose changed, `get_num_keys()==0` | Fresh CR track not ready in its creation tick | Yield an editor frame after creating the track before `key()` / `keyframes()` / `poses()` |
| `未打开 Level Sequence` | No focused Level Sequence | Open / focus a Level Sequence first |
| `NCTRL 0` / missing `head_CONTROL` | Track created on Actor instead of SKM | Use `actor.rig('Head')` or `component.rig()` |
| Path treated as component name | `rig('/Game/.../IK')` fills `target` | `rig(rig_class='/Game/.../IK')` |
| Head “yaw” nods or tilts | Bone/control local axes differ from world Z-up | Check `rig.describe()` or the control's local axes |
| Retimed clip hits old extremes | Leftover keys on the channel | `rig.clear('bone')` or remove keys before re-keying |
| `replace_span` shifts range with `TICK_RESOLUTION` | Tuple `(start, end)` double-converts frames → ticks | Pass `slice(start_tick, end_tick)` with `TICK_RESOLUTION` |
| Python-created CR shows limit boxes, no solid shapes | `ControlRigBlueprintFactory` skips `CDO->ShapeLibraries` and `Proxy.ShapeVisibility` defaults to `BasedOnSelection` | Set `Proxy=(bIsProxy=False,ShapeVisibility=UserDefined)`, and open/compile/close the Blueprint via `AssetEditorSubsystem` before saving |
| Multi-skeleton CR drops intermediate offsets (e.g. `head_parts`) | Ref-skeleton sync only updates static `ERigBoneType::Imported` bones declared on the rig | Declare the full lightweight `Imported` anchor chain (`root → pelvis → body → upper_body → neck → head_parts → head → real_head`) |
| Crash rebuilding an existing Control Rig | `suspend_notifications(True)` leaves dangling `URigVMEdGraph` node pointers | Use `set_auto_vm_recompile(False)` alone and close open CR editors before rebuilding |
| Slow Control Rig rebuilds | Per-node undo and large flat graphs | Use `setup_undo_redo=False` / `setup_undo=False` and asset-local RigVM functions for repeated subgraphs |
| Control `DisplayName` truncated (e.g. `s_`, `Y_`, `Open_`) or underscores (`_cm_`, `___`) | UE `RigHierarchy` sanitizes punctuation (`()`, `°`, `:`, `[]`, `·`) to `_`, then AnimDetails treats `/` as a namespace separator and strips text before `/` (colliding labels like `cm/s` and `°/s` merge into one `多个值` row) | Never include `/` or punctuation (`()`, `°`, `:`, `[]`, `·`) in control `DisplayName`; use plain words/spaces/digits (e.g. `移动速度 Speed cm每秒`, `Mouth_Position`) |
| Higher-priority CR runs *before* lower-priority, or Layered CR double-counts defaults | In UE 5.8, additive (`layered=True`) runs after absolute, and **smaller** `PriorityOrder` evaluates **later / on top**; additive rigs add onto `Backwards Solve` | Mount absolute/curve rigs like `CR_MC_Face` with `layered=False` and `priority = min(others) - 1` |
| `Rig.key()` raises `KeyError` after `export_anim_sequence` | Sequencer evaluation cache is stale | Call `sequencer_tools._refresh_sequencer()` after `export_anim_sequence`; pass `section=` on multi-section tracks |
| `BakeToControlRig` disables body walk track on unified mobs | Native bake disables the component's `SkeletalAnimationTrack` | Use `mineprep.bake_face_to_rig(actor)` for face-only baking |

## Facial curves, Post-Process Control Rig & morph targets

See [../sequencer.md](../sequencer.md#facial-body-ik--physics-rigs-mineprepmob) for `CR_MC_Face` and `mineprep.describe_actor_capabilities(target)`.

| Symptom | Cause | Fix |
|---------|--------|-----|
| Corrective `_mc_*` morph evaluates to 0 | Lost `bMorphTarget=True` curve flag on Skeleton | Let Interchange register GLB morph curves as `bMorphTarget=True`; never overwrite `_mc_*` flags to material-only |
| `AnimNode_ControlRig` fails to bind in Python | Deprecated `control_rig_class` property | Set `ControlRigAssetReference` on the AnimGraph Control Rig node |
| Facial curve missing or duplicated on unrelated mob | `UFKControlRig` appends `_CURVE_CONTROL`, or unsupported curves were auto-registered | Strip `_CURVE_CONTROL` / `_CONTROL`; keep `register_missing_curves=False` default so unsupported curves report in `unsupported_curves` |
| Moving morph rim pins to static neighbor / 45° chamfer | UE Interchange welds coincident 3D `POSITION`s into one `FVertexID` | Offset moving seam verts (e.g. `-0.025 cm` along `-normal`); see [mesh.md](mesh.md#generated-meshes-and-skeletal-import) |
| Flat morph face flips light/dark when rotated (e.g. 3D brow box) | UE Interchange averages rotated side-wall `TangentZDelta` onto co-located front corners via shared `FVertexID` | Micro-separate orthogonal faces (`>= 5e-5 m`, well above `threshold_position 2e-5 cm`) so each face keeps independent `FVertexID`s |

## MCAnimConverter gotchas

Full API, custom clip library, and headless `export_anim_sequence` docs: **[MCAnimConverter README](../../mods/MCAnimConverter/README.md)** · **[QUICKSTART](../../mods/MCAnimConverter/QUICKSTART.md)**.

- **Dict input**: multi-clip `animations` dicts and single animation-body dicts (with `bones` and no `animations`) require an explicit `clip=...`.
- **Bedrock `skeleton_mode` never auto-falls back**: indexed `quadruped` entries default to `'quadruped'`; external files and raw dicts default to `'biped'`. Pass `skeleton_mode='quadruped'` or `'local'` explicitly when needed. `ignore_missing_bones=True` skips extra source bones only after target skeleton validation passes.
- **`.bbmodel` Catmull-Rom**: interval endpoints with dual `pre/post` values are rejected at preflight (switch those intervals to Linear/Bezier or bake first).
- **Face presets**: use `ops.apply_face_preset(..., reset_others=None)` (`None` follows the preset's JSON `reset_scope`, defaulting to `'emotion'` so gaze & auto-blink stay intact; do **not** pass `reset_scope=` as a kwarg).
- **Time & baking**: `start_time` / `bake_animation(..., start=, end=)` treat `int` as frames and `float` as seconds (half-open `[start, end)`), and `time_scale` is a duration multiplier (`2.0` = 2× longer / 0.5× speed).
