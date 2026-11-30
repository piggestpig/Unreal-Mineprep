# Creature physics overlay

Implementation: `mineprep/mob/physics_solver.py` builds the shared
`/Game/Mineprep/生物模型rigs/Rig/CR_MC_PhysicsOverlay`; `physics_rig.py` mounts and
records it. Per-frame work runs in native ControlRigPhysics, with no Python tick.
An existing PhysicsAsset is required. Original mesh/PA assets are not rewritten.

## Controls

| Control | Default | Meaning |
|---|---|---|
| `Physics_Alpha` | 1 | Overall weight; 0 passes animation through and tracks its velocity |
| `Ragdoll` | false | Release the body anchor and animation drives |
| `Follow_Amount` | 0.5 | Follow-mode output weight; Ragdoll uses full output |
| `Follow_Legs` | false | false pins legs to incoming animation in Follow; Ragdoll includes them |
| `Collision_Mode` | 0 | 0 auto, 1 off, 2 static scene; auto enables contact during Ragdoll and Recovery |
| `Follow_Strength` | 0.5 | Follow drive-strength multiplier |
| `Damping` | 0.5 | Follow damping-ratio multiplier |
| `Gravity_Scale` | 1 | Per-body gravity multiplier (`0` weightless, `< 1` underwater/slow-mo, `< 0` levitation, `> 1` heavy) |
| `Recovery_Time` | 0.35 | Seconds to smoothly drive back into animation when exiting Ragdoll (`0` = instant hard reset) |
| `Recover_In_Place` | true | Keep the ragdoll's horizontal XY landing offset when exiting Ragdoll so the character stands up in place |
| `Impulse` | `(0, 0, 0)` | World-space one-shot `VelocityChange` (cm/s, mass- and framerate-independent, scale-compensated) |
| `Impulse_Target` | 0 | Body group receiving impulse: `0` All, `1` Body, `2` Head, `3` Pelvis, `4` Arms, `5` Legs |
| `Impulse_Trigger` | 0 | Discrete integer trigger; incrementing fires `Impulse` once on that advancing frame |

All numeric channels define explicit `minimum_value`/`maximum_value` UI drag ranges for UE 5.8 AnimDetails (with hard `limit_enabled` only where physically bounded).
Bool and integer controls use discrete keys. Use `Rig.key()` or `apply_physics_impulse()` for animation.
MCAnimConverter's **Control Rig** tab exposes Body, Face, and Physics controls, collision switches, a current-frame key button, and an impulse trigger button.
Changing panel values alone does not overwrite track animation.

Follow anchors the biped pelvis, quadruped body, or the highest PA bone near
the skeleton root for generic mobs. The auxiliary root remains animated.
Imported PA angular limits are retained, with single-axis 0–125 degree
elbow/knee overrides derived from the mesh reference pose. Follow uses simulation-
space controls and the native articulation angular drives. Ragdoll disables all
drives and retains PA linear locks and angular limits. Exiting Ragdoll with
`Recovery_Time > 0` keeps all bodies simulated while smoothly ramping drives
(`0.25x → 1.0x`) and blending weights (`1.0 → target`) via cubic smoothstep so
the character pulls back into animation without a 1-frame snap; when
`Recover_In_Place=True`, the horizontal XY landing delta is applied to the
skeleton root before sampling inputs so the character rises right where it fell.
Adjacent and next-nearest bodies are filtered via
`RigUnit_HierarchyDisableCollisionBetween` (`NoCollisionA`/`B`) when
`self_collision=True` (or all pairs when `self_collision=False`). Existing PA
collision exclusions are retained. The `physics_settings` control is offset
above the mesh's actual top bounding-box height (`SettingsOffset`) so it never
hides inside the head.

## API and sequencing

- `describe_physics_rig(target)` reports actual mesh, PA, anchor, physical bones,
  leg bones, collision-enabled bones, `scene_collision`, `self_collision`, and
  uncovered bones (reads `UPhysicsAsset` via `unreal.mineprep.inspect_physics_asset`
  when available, with an `ObjectIterator` fallback).
- `add_physics_rig(target, *, physics_asset=None, follow_legs=False,
  world_collision='auto', scene_collision=None, self_collision=None)` returns a
  `Rig`. Repeated mounting preserves existing settings and keys; explicitly
  changing `scene_collision` or `self_collision` updates the construction-time
  instance settings in place while keeping animation keys. An explicit PA
  override must match an existing track. The mesh is recorded on the track;
  changing it requires remounting. Mounting also repairs older tracks whose
  editor instance lost its physics configuration.
- `apply_physics_impulse(target, impulse, *, time=None, part='all')` keys
  `Impulse`, `Impulse_Target` (`'all'|'body'|'head'|'pelvis'|'arms'|'legs'` or
  `0..5`), and an incremented discrete `Impulse_Trigger` at `time` (or playhead)
  with constant interpolation, working both in Follow mode (hit flinch) and on
  the exact frame `Ragdoll` turns on (knockback launch, queued after the two
  `Alpha=0` velocity-tracking passes so native force clearing does not drop it).
- `reset_physics(target)` resets to the current input animation without replacing
  the track or its keys. Disabling Ragdoll with `Recovery_Time = 0` also returns
  immediately to input animation.
- `ensure_physics_rig(rebuild=True)` explicitly regenerates the master asset.
  Ordinary mounting never overwrites an existing master.

Supported order is source animation → body Rig → physics Rig → face Rig → mesh
post-process. Additive/Layered Control Rigs (such as MCAnimConverter's layered
face/blink tracks) coexist cleanly and evaluate after all Absolute rigs. Unknown
Absolute body layers and overlapping body/physics sections are reported before
mounting. Split Head components keep their head-socket attachment. Base-body
baking temporarily suspends the physics sections.

Static-world collision (`scene_collision=True`) and self-collision pair filtering
(`self_collision=True/False`) are configured at Construction time due to UE 5.8
`ControlRigPhysics` constraints (`WorldCollisionType` and `DisableCollisionBetween`
are setup-only); runtime per-frame toggling is controlled by `Collision_Mode`.
Static-world collision collection remains active during Follow when
`scene_collision=True`, even when contacts are off. Alpha 0 bypasses simulation
but retains some velocity-tracking work. Newly encountered geometry and cold
Ragdoll starts need initialization; first-frame contact is not guaranteed. Static
meshes and ISMs must keep `Project Default` / `Simple And Complex` (or
`Use Simple Collision As Complex`) with valid simple shapes; `Use Complex Collision
As Simple` falls back to a non-colliding placeholder in UE 5.8 ImmediatePhysics.
Dynamic-object interaction is outside this overlay.
For ISMs in UE 5.8, enable `multi_body_overlap` so world overlap results carry
the instance index. Without it the native collector can receive `INDEX_NONE`
and skip the ISM's per-instance body despite a successful line trace. `import_block`
gives full 6-face cubes a single simple Box collision (`CTF_USE_SIMPLE_AND_COMPLEX`)
tagged `Mineprep.CollisionPolicy=SimpleAndComplex`; `prepare_scene` skips ISMs and
tagged meshes when applying `complex_collision` and enables `multi_body_overlap` on
ISMs (`spawn_structure` also enables it on ISM blocks).

## Baking and replay

`bake_physics(target, output_path, *, start=None, end=None, sim_start=None, apply_to_track=False)`
runs **synchronously** via `SequencerTools.export_anim_sequence` (world-collision
collection runs immediately on the editor game thread in UE 5.8). Omitting
`start`/`end` defaults to the sequence's playback range; integers are display
frames and floats are seconds. The active physics section must cover
`[start, end)`. Simulation begins at its start unless `sim_start` is supplied.
Export stops at `end - 1` (never evaluating frame `end` into the tail pose),
trims any leading warmup frames (`sim_start < start`) across both bone tracks
and curves, and duplicates `end - 1` as the closing key to preserve strict
half-open `[start, end)` semantics.

It exports local bone transforms and float curves (stripping internal `_mc_*`
post-process corrective curves via `AnimationLibrary.remove_curve`) at the
sequence display rate for both body and split Head (`_Head` suffix). Existing
output assets are rejected (the MCAnimConverter panel auto-increments `_1`,
`_2`, ...). Returns `{'body': AnimSequence, 'head': AnimSequence or None}`.

When `apply_to_track=True` (enabled by default in the MCAnimConverter panel),
baking saves the assets and pre-checks overlapping conflicting tracks
(`source`, `body`, `physics`, `Layered` Control Rigs, and `SkeletalAnimation`
tracks on body/Head; Absolute `CR_MC_Face` tracks always stay active). For safe
full-range or suffix bakes (where no conflicting section spans strictly past
both ends and no active physics or skeletal-animation section continues past
`end`), it places the baked `AnimSequence` pair on `[start, end)`
(`crossfade=False`) and disables or trims the covered source sections in a
single undoable transaction. For interior or prefix sub-ranges where mutating
tracks would break physics continuity or shift remaining animation playback
offsets past `end`, it exports the animation assets only, leaves existing
tracks intact, emits a warning, and sets `track_skipped=True`.

`bake_physics_to_fk(target, *, start=None, end=None, sim_start=None, reduce_keys=False, tolerance=0.01)`
synchronously exports `[start, end)` (with `sim_start` warmup and strict
half-open `[start, end)` closing-key semantics) and loads it into a dedicated
component-level `FKControlRig (Physics)` track tagged `Mineprep.BakedPhysicsFK`
via `ControlRigSequencerLibrary.load_anim_sequence_into_control_rig_section_with_range`.
It stays separate from any ordinary source `FKControlRig` track and never
deletes existing body, physics, or face Control Rig tracks: full/suffix bakes
non-destructively disable/trim safe overlapping sections (leaving prefix/interior
`SkeletalAnimation` sections untouched so post-range timing never shifts, and
keeping Absolute `CR_MC_Face` active), while interior/prefix sub-ranges preserve
existing tracks on both sides and order `FKControlRig (Physics)` after physics
and before `CR_MC_Face`. Calling `bake_body_to_rig(target, start=..., end=...)`
over that baked FK range hands `[start, end)` ownership from `BakedPhysicsFK`
to `CR_MC_Biped`/`CR_MC_Quadruped` (tagged `Mineprep.PostPhysicsBody`) so body
IK/FK edits immediately take effect while outside physics remains intact.

Live physics depends on history. Repeated evaluation at the same time only
reblends the cached physical pose; backward seeks, jumps and resets start from
input animation. Bake before judging reverse playback or arbitrary scrubbing.

## UE 5.8 generator constraints

- `ControlRigBlueprint.add_member_variable` takes reflected type paths, e.g.
  `/Script/Engine.PhysicsAsset`, rather than `UPhysicsAsset*`. The latter can assert
  inside RigVM type validation.
- Read actual Blueprint members with `get_member_variables()` when rebuilding.
  `list_member_variable_names()` can include stale declarations; verify created
  names instead of accepting suffixed duplicates.
- Never suspend RigVM notifications during rebuild. Use the existing auto-compile
  batching and editor-open/recompile/save flow.
- Articulation uses native joint-drive units, avoiding the World-space conversion
  of parent-space control targets in this engine version. Do not substitute
  continuously driven linear springs for PA joints in Ragdoll.
- A zero-delta Step still updates native counters. Same-time evaluation must avoid
  stepping the solver to preserve velocity history.
- Persist both the track's settings overrides and the editor Rig's public
  variables. In UE 5.8, recreating from overrides alone can leave the editor
  instance at CDO defaults. Run Construction and verify actual body components;
  checking only the PA property or closing/reopening the tab is insufficient.
