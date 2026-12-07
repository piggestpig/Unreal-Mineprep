# Creature physics overlay

Implementation: `mineprep/mob/physics_solver.py` builds `/Game/Mineprep/生物模型rigs/Rig/CR_MC_PhysicsOverlay`; `mineprep/mob/physics_rig.py` mounts, controls, and bakes it. Per-frame simulation runs in native `ControlRigPhysics` (requires an existing `PhysicsAsset`; original mesh/PA assets are never rewritten).

## Controls

| Control | Default | Meaning |
|---|---|---|
| `Physics_Alpha` | `1` | Overall weight (`0` passes animation through while tracking velocity) |
| `Ragdoll` | `false` | Release body anchor and animation drives |
| `Follow_Amount` | `0.5` | Follow-mode output weight (Ragdoll uses full output) |
| `Follow_Legs` | `false` | `false` pins legs to incoming animation in Follow; Ragdoll always includes legs |
| `Collision_Mode` | `0` | `0` auto (contacts on during Ragdoll & Recovery), `1` off, `2` static scene |
| `Follow_Strength` | `0.5` | Follow drive-strength multiplier |
| `Damping` | `0.5` | Follow damping-ratio multiplier |
| `Gravity_Scale` | `1` | Per-body gravity multiplier (`0` weightless, `< 1` slow-mo/underwater, `< 0` levitation) |
| `Recovery_Time` | `0.35` | Seconds to smoothly blend back to animation when exiting Ragdoll (`0` = instant reset) |
| `Recover_In_Place` | `true` | Keep horizontal XY landing offset when exiting Ragdoll so the character rises in place |
| `Impulse` | `(0, 0, 0)` | World-space one-shot `VelocityChange` (cm/s, mass- and framerate-independent) |
| `Impulse_Target` | `0` | Body group: `0` All, `1` Body, `2` Head, `3` Pelvis, `4` Arms, `5` Legs |
| `Impulse_Trigger` | `0` | Discrete integer trigger; incrementing fires `Impulse` once on that advancing frame |

Bool and integer controls use discrete keys; animate via `Rig.key()`, `apply_physics_impulse()`, or MCAnimConverter's **Control Rig** tab.

## API and sequencing

- `describe_physics_rig(target)`: reports mesh, PA, anchor, physical/leg/colliding bones, `scene_collision`, `self_collision`, and uncovered bones (uses optional `unreal.mineprep.inspect_physics_asset` with an `ObjectIterator` fallback).
- `add_physics_rig(target, *, physics_asset=None, follow_legs=False, world_collision='auto', scene_collision=None, self_collision=None)` → `Rig`: preserves existing keys on repeat mount; passing `scene_collision` / `self_collision` updates construction settings in place. Changing the underlying mesh or passing a different explicit `physics_asset` requires remounting.
- `apply_physics_impulse(target, impulse, *, time=None, part='all')`: keys `Impulse`, `Impulse_Target` (`'all'|'body'|'head'|'pelvis'|'arms'|'legs'` or `0..5`), and an incremented discrete `Impulse_Trigger` at `time` (or playhead). Works in Follow mode and on the same frame `Ragdoll` turns on.
- `reset_physics(target)`: resets simulation to current input animation without removing keys.
- `ensure_physics_rig(rebuild=True)`: explicitly rebuilds the master asset (ordinary mounting never overwrites it).

**Stacking & collision rules**:
- Supported order: source animation → body Rig → physics Rig → face Rig → mesh post-process. Layered/additive rigs evaluate after Absolute rigs; split `Head` components keep their socket attachment.
- `scene_collision` and `self_collision` are construction-time settings; runtime toggling uses `Collision_Mode`.
- Static meshes and ISMs need `Simple And Complex` (or `Simple As Complex`) collision with valid simple shapes (`Use Complex As Simple` does not collide in UE 5.8 ImmediatePhysics). ISMs also need `multi_body_overlap=True` (`import_block`, `spawn_structure`, and `prepare_scene` configure this automatically for full-cube blocks and ISMs). Dynamic-object interaction is outside this overlay.

## Baking and replay

- `bake_physics(target, output_path, *, start=None, end=None, sim_start=None, apply_to_track=False)`: synchronously exports half-open `[start, end)` (with optional `sim_start` warmup, trimming warmup frames and stripping internal `_mc_*` corrective curves) and returns `{'body': AnimSequence, 'head': AnimSequence or None}`.
  - With `apply_to_track=True`, full-range or suffix bakes place the baked `AnimSequence` pair on `[start, end)` and disable/trim overlapping conflicting tracks (keeping Absolute `CR_MC_Face` active). Interior/prefix sub-ranges export assets only and set `track_skipped=True` to avoid breaking post-range continuity.
- `bake_physics_to_fk(target, *, start=None, end=None, sim_start=None, reduce_keys=False, tolerance=0.01)`: synchronously bakes `[start, end)` into an independent component-level `FKControlRig (Physics)` track (tagged `Mineprep.BakedPhysicsFK`) without deleting existing body, physics, or face rigs. Calling `bake_body_to_rig(target, start=..., end=...)` over that range hands ownership cleanly to `CR_MC_Biped`/`CR_MC_Quadruped` for IK/FK refinement.
- Live physics depends on forward history (backward scrubbing or arbitrary jumps reset from input animation). Bake before reverse playback or random-access scrubbing.
