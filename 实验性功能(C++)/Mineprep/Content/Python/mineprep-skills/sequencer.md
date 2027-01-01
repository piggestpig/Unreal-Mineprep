# Sequencer, Animation & Control Rig

Sources: `mineprep/handles.py`, `mineprep/sequencer_tools.py`, `mineprep/rig.py`, `mineprep/mob/{body_rig,physics_rig,face/}`.
Chain: `sequencer` → `bindings` → `tracks` → `sections` → `channels` → `keys`.
Time args throughout Sequencer & Rig treat **`int` as display-rate frames** and **`float` as seconds**; examples assume 60 fps.

Pitfalls & MCAnimConverter: [pitfalls/anim.md](pitfalls/anim.md) · Physics overlay: [physics.md](physics.md) · Biped craft: [anim-biped.md](anim-biped.md).

## Material parameter collections

`mpc()` targets the animation collection. Keys use a sequence-level track per collection. No actor binding is needed.

```python
anim = mineprep.mpc()
anim.key('MPC2', 0.8, 0)
keys = anim.keyframes('MPC1', [0, 60, 120], [0, 1, 0], interp='linear')
```

Pass `sequence=` and explicit times for a non-focused sequence. Omit the value in `key()` to sample the world. Use `auto`, `linear` or `constant`. Batch results are in sample order, four keys per vector (RGBA). Multiple tracks for one collection or multiple sections are ambiguous. For LowPolyModel, `MPC1` drives `MPC.x` in the shader.

## Recorded takes

For recorded gameplay, UtilityTools can smooth Mover steps and restore camera or effect tracks. Preview changes on the current sequence with:

```python
from mods.UtilityTools import api
report = api.call('take', 'organize', preview=True)
```

`api.show('take')` opens the settings. Applying changes backs up the sequence before updating it. A recorded Mover may animate the hidden driver while the visible body uses live retargeting. Check `mineprep.mob.inspect(actor)` for `do_not_record` when a visible mesh has no track.

## Sequences, cameras and cuts

```python
seq = mineprep.new_sequence('Seagull_Orbit', fps=60, duration=5.0, open=True)
cam = mineprep.spawn_camera('OrbitCam', location=(1500, 0, 600), fov=70, aperture=22.0)
cam.lookat((0, 0, 330)).fov(70).focus(1200.0).aperture(2.8)
seq.set_frame(0).camera_cut(cam, start=0, end=300, lock_viewport=True)

horizontal_degrees = cam.fov()
f_stop = cam.aperture()
```

- **`new_sequence(name='Sequence', *, fps=60, duration=5.0, open=False)`**: creates a Level Sequence (short names go under `/Game/Cinematics`, auto-suffixed `_2`, `_3` if taken) and returns a `sequencer` handle.
- **`spawn_camera(name='CineCamera', *, location=None, rotation=None, fov=70.0, aperture=22.0, focus_distance=1000.0)`**: spawns a `CineCameraActor` (tagged `'camera'`, 36×20.25 mm filmback) at the given pose or current viewport and returns a `camera` handle.
- **`mineprep.camera(target)`**: wraps an existing `CineCameraActor` (exact label first, then wildcard).
- **`camera` lens methods**: `cam.fov(degrees=None)` / `cam.aperture(f_stop=None)` read with no arg or set and return `cam`; `cam.focus(target)` takes distance in cm, an Actor/handle/label to track, or `None` to disable DOF.
- **`sequencer` controls**:
  - `seq.set_range(start, end, *, fps=None)`: sets half-open playback `[start, end)` (changing `fps` keeps key times in seconds).
  - `seq.set_frame(frame)`, `seq.play()`, `seq.pause()`: require `seq` to be the focused sequence. Read playhead via `mineprep.sequencer.frame()` / `.time()`.
  - `seq.camera_cut(camera, *, start=None, end=None, lock_viewport=False)`: accepts any Actor with a `CameraComponent`. Exact `[start, end)` updates in place; disjoint ranges add a cut; partial overlaps raise `ValueError`.
- **`bindings.actor()`**: `mineprep.sequencer(seq).bindings('MC摄像机').actor()` resolves the bound level Actor when the sequence is open (right after opening, wait with `until` — [parallel.md](parallel.md)).

## Keyframes, waves and paths (Actor / SceneComponent)

```python
mineprep.actor('Steve').key('Location', unreal.Vector(0, 0, 100), 8, interp='linear')
written = mineprep.actor('Steve').keyframes(
    'Location.Z', times=[0, 8, 16], values=[0., 100., 0.], interp='auto')
```

- **Entry points**: `handle.key(prop='', value=None, time=None, *, interp='auto', sequence=None, relative=False)` returns `bool` for a single target; `handle.keyframes(prop, times, values, *, interp='auto', sequence=None, relative=False, unwrap=False)` returns a `mineprep.keys` handle. Pass explicit times when writing to a non-focused sequence.
- **Properties & axes**: `''` / `'Transform'` (9 channels), `'Location'` / `'Rotation'` / `'Scale'` (3 channels), or single axis (`'Location.X'`, `'Rotation.X'` roll / `Y` pitch / `Z` yaw, `'Scale.X'`). Actor Location is world cm; Component Location is parent-relative cm. Ordinary properties use native UE names (e.g. `'CurrentFocalLength'`).
- **Snapshots & `interp`**: `None` samples write the pre-batch starting pose/value; new Transform sections seed channel defaults from the starting pose. `interp` accepts `'constant'`, `'linear'`, `'auto'` (default), `'smart_auto'`, `'user'`, `'break'`, or UE enums.
- **Relative keys (`relative=True`)**: Float/Double values write **channel default + delta** (including `Scale`, where `0.0` keeps the default), so re-running scripts never accumulates offsets.
- **Rotation continuity (`unwrap=`)**: `keyframes(..., unwrap=True)` unwraps yaw (`'y'`), or pass any `'r'`/`'p'`/`'y'` combination (requires strictly increasing frames). Pure helpers: `mineprep.unwrap_angles(values)` and `mineprep.unwrap_rotations(rotations, *, axes='y')`.

### Wave, orbit and spline helpers

```python
times = list(range(0, 121, 6))
values = mineprep.wave(times, period=60, amplitude=15, shape='sine')  # sine|triangle|square|saw
wing.keyframes('Rotation.X', times, values, relative=True)
wing.channels('Rotation.X').loop('cycle')

# Smooth circular/spiral arc with analytical velocity tangents:
t_cam = list(range(0, 241, 30))
positions, rotations, velocities = mineprep.orbit(
    (0, 0, 150), t_cam, radius=(1400, 950), height=(300, 500), turns=1, duration=4.0)
cam.keyframes('Location', t_cam, positions).tangents(velocities)
cam.keyframes('Rotation', t_cam, rotations, interp='linear')

# Centripetal Catmull-Rom spline:
waypoints = [(1200, -600, 400), (600, -800, 360), (-500, -600, 280)]
positions, velocities = mineprep.spline(waypoints, t_cam, uniform_speed=True, duration=4.0)
cam.keyframes('Location', t_cam, positions).tangents(velocities)
```

- `wave(times, *, period, amplitude=1.0, offset=0.0, phase=0.0, shape='sine')`: `times` and `period` share the same unit; `phase` in degrees.
- `orbit(center, samples, *, radius, height=0, turns=1, start_angle=0, roll=0, duration=None)`: `radius`/`height` take a scalar or `(start, end)`. Returns `(positions, rotations)` or `(positions, rotations, velocities_cm_s)` when `duration` (seconds) is passed.
- `spline(points, samples, *, closed=False, uniform_speed=False, tangents=False, duration=None)`: returns `positions`, `(positions, unit_dirs)` with `tangents=True`, or `(positions, velocities_cm_s)` with `duration`.

### Editing existing keys, tangents and channels

```python
ks = mineprep.actor('Steve').channels('Location.Z').keys()
ks[ks.value < 0] = 0.0                  # mask assignment; +=, -=, *=, /= supported
ks[ks.frame < 24] >> 6                  # shift later by 6 frames (<< shifts earlier; float=sec)
ks[ks.frame == 0].remove()

ks.tangents(120.0)                      # User mode: arrive & leave slopes (units/sec)
ks[ks.frame == 24].tangents(leave=0.0)  # Break mode
ks.tangents(arrive=20.0, leave=-10.0, arrive_weight=0.4, leave_weight=0.6)
ks.tangents(weight_mode='none')         # 'none' | 'arrive' | 'leave' | 'both'

curve = wing.channels('Rotation.X', sequence=None)
curve.loop('cycle').retime(offset=6, scale=0.5, pivot=0)
curve.clear()                           # remove keys, keep channel defaults & extrapolation
```

- **Key properties**: `ks.value`, `ks.frame`, `ks.time`, `ks.arrive_tangent`, `ks.leave_tangent`, `ks.arrive_tangent_weight`, `ks.leave_tangent_weight`, `ks.tangent_weight_mode` return `List` objects supporting mask comparisons.
- **Tangents**: slopes are in **units/sec** (scalar, 1D sequence matching `len(ks)`, or XYZ `Vector`/`Rotator` sequence on a 3-axis `keyframes()` batch). Weights are UE handle lengths in the seconds/value plane (`math.hypot(dt, dv)`). Enabled weights automatically sync channel tick resolution via optional `unreal.mineprep.sync_key_tick_resolution()` (nonweighted cubic edits remain available without C++).
- **Channel ops**: `channels.loop(mode='cycle', *, before=False, after=True)` accepts `'cycle'`, `'cycle_with_offset'` / `'offset'`, `'oscillate'` / `'pingpong'`, `'linear'`, `'constant'`, `'none'`. Ensure section & playback range cover the looped frames. `channels.retime(offset=0, scale=1.0, pivot=0)` remaps key times.

## Playing `AnimSequence` (`play_anim`)

```python
handle = mineprep.actor(actor)
s0 = handle.play_anim(walk_anim, start=0, end=120, rate=1.5, clip_start=0.2, clip_end=0.8, fade_in=0.2, sequence=seq)
s1 = handle.play_anim(run_anim, start=105, end=180, reverse=True, fade_out=0.3, ease='linear', sequence=seq)
# Split-head actors accept {'body', 'head'} dicts (from bake_animation / export_anim_sequence) or head=...:
pair = handle.play_anim(assets, start=0, end=180, rate=1.2, sequence=seq)
mineprep.sections(pair).set_clip(1.5, 0.1, 0.9).fade(0.25, 0.25, ease='cubic_in_out')
handle.play_anim(head_anim, start=0, end=180, sequence=seq, target='Head')
```

- All timing args (`start`, `end`, `clip_start`, `clip_end`, `clip_offset`, `fade_in`, `fade_out`) accept `int` frames or `float` seconds; `[start, end)` and `[clip_start, clip_end)` are half-open. Omitting `end` plays one effective cycle; extending `end` loops the cropped window.
- `rate > 0` scales speed; `reverse=True` plays the cropped window backward.
- `crossfade=True` automatically applies symmetric manual ease-out/ease-in across overlaps on the same row; `ease` takes a `MovieSceneBuiltInEasing` name/member (e.g. `'linear'`, `'cubic_in_out'`) or `(ease_in, ease_out)` pair and syncs the matching neighbor side.
- `mineprep.sections(target)` supports `.set_clip(...)` and `.fade(...)` on single sections, lists, or `{'body', 'head'}` dicts.

*(For AnimSequence asset bone tracks, use UE's `AnimationController` or `mineprep.animation.write_anim_tracks`; for Control Rig, use `actor.rig` below.)*

## Control Rig

Requires an **open** Level Sequence. Control Rig tracks live on the **SkeletalMeshComponent** possessable, not the Actor. `rig_class=None` mounts `FKControlRig` (new tracks default to layered unless `layered=False`).

```python
r = mineprep.actor('Steve').rig()                 # first SKM → FK
r = mineprep.actor('Steve').rig(layered=False)    # non-layered FK track
r = mineprep.actor('Steve').rig('Head')           # named SKM
r = mineprep.actor('Steve').rig(rig_class='/Game/Path/MC_IK绑定')

r.names()
r.describe()                                      # reference skeleton (parent, local, reference, pivot, axes)
r.get('head', time=0)                             # read without adding keys (None = playhead)
r.set('head', unreal.Rotator(pitch=0, yaw=0, roll=30))
r.key('head', unreal.Rotator(pitch=28, yaw=0, roll=0), 8)
```

After creating a fresh rig, let the editor tick a frame before batch keying:

```python
r.keyframes('head', [0, 30, 60], [
    unreal.Rotator(yaw=-20), unreal.Rotator(yaw=20), unreal.Rotator(yaw=-20),
])
r.poses({
    0: {'head': unreal.Rotator(), 'rightArm': unreal.Rotator()},
    24: {'head': unreal.Rotator(yaw=20)},
    48: {'rightArm': unreal.Rotator(pitch=45)},
}, interp='linear')
r.key('head.Rotation.Pitch', 15.0, 30)            # group/axis selectors: .Location/.Rotation/.Scale + .X/.Y/.Z/.Roll/.Pitch/.Yaw
pitch_keys = r.keys('leg1.Rotation.Y')
pitch_keys += 5
pitch_keys.tangents(0.0)
r.clear('waist.Location')                         # clear one control/channel, or r.clear() for whole track
```

- **Batch semantics**: `key()` / `keyframes()` return written keys in sample order; `poses()` returns the `Rig` in one transaction. Integer times are display frames; floats preserve sub-frame ticks. For `EulerTransform` controls, passing a `Rotator` keeps that frame's location/scale, `Vector` keeps rotation/scale, and `None` snapshots the pre-write value.
- **Multi-section tracks**: `key()` / `keyframes()` / `poses()` require a single-section track unless `section=` (index or section object) is passed on `actor.rig(..., section=...)` / `Rig(...)`. `clear()` also requires `section=` or `all_sections=True` on multi-section tracks.
- **Name resolution**: matches full path, leaf name, or `parent.Channel` (e.g. `gaze_ctrl.Pupil_Scale`), case-insensitively, stripping `_CONTROL` / `_CURVE_CONTROL`.
- **Stacking & utilities**: `r.priority` gets/sets evaluation order (in UE 5.8, **smaller** priority evaluates **later / on top**; default `100`, e.g. Body `100` → Face `99`). Also available: `r.sections()`, `Rig.bake_from_anim(...)`, `r.set_space(...)` / `r.bake_space(...)`, `r.constrain_to(...)` / `r.bake_constraint(...)`.

### Locomotor walks

Open a Level Sequence, keep the actor transform fixed and key `target_ctrl` in rig space. Choose the rig by the source animation:

| Goal | Mount | Bake |
| --- | --- | --- |
| Generate a gait on an empty body track | `mineprep.add_locomotor_rig(actor)` selects biped, quadruped, spider or sniffer by skeleton | Convert Spawnables to Possessables first |
| Move over an existing clip or move any mesh with a `root` bone | Pass `generic=True` or hold Shift on the Blueprint button. Other supported meshes default to Generic. | Generic supports both Spawnables and Possessables |

```python
info = mineprep.describe_locomotor_rig(actor)  # profile, preset and active track
rig = mineprep.add_locomotor_rig(actor, style='mojang', terrain=True)
rig.keyframes('target_ctrl', [0, 12, 90], [
    unreal.Vector(0, 0, 0), unreal.Vector(0, 0, 0), unreal.Vector(350, 90, 0)
], interp='linear')
```

Reattaching preserves keyed channels. Leave time to catch up after the last target key. For terrain, start at ground level on surfaces blocking Visibility. Disable `AutoFacing` to key yaw manually.

#### Generic movement over a looping animation

Generic offsets the incoming root and preserves child animation. Actor location and collision stay fixed. With no source track, the first mount copies a playing, looping AnimSequence from the component to a playback-length section. Edit that section to change the loop.

- Keep viewport realtime on. Even when paused, dragging the ring or seeking in either direction changes the destination and the creature follows. The base clip still follows Sequencer. Enable `SequenceTime` for repeatable forward playback from the start.
- Key XYZ. `Speed` is in cm/s, `TurnSpeed` in degrees/s. `Smoothing` sets acceleration time and approach half-life in seconds.
- Terrain defaults on. `Ramp` blends steps into a slope. `MaxPitch=0` keeps the body upright. `HoverHeight` sets clearance in cm and `HeightTolerance` lets flyers ignore small height changes. Target Z adds lift. Use `terrain=False` for free flight.
- `Sway` controls moving roll. `Float` controls vertical bob even at rest. Adjust `Frequency` and `Phase` for variation.

#### Generated walks

Key XY. Choose `style='mojang'` or `'vanilla'`, or animate `Lively` between 0 (vanilla) and 1 (expressive). Adjust `Speed`, `Stride` and `Lift`. Enable `Terrain` for steps and stairs. Steep edges can cause sliding or clipping. There is no pathfinding or foot locking.

- Bipeds have `Swing`, `Reach`, `Bob`, `Sway` and landing `Cushion`.
- Quadrupeds use four rigid single-bone legs. Mount through the API to fit the feet to mesh bounds. `Nod` controls head movement.
- Spiders and cave spiders use virtual foot tips. Sniffers use three leg pairs and a beak probe. Both assume vanilla proportions.

#### Bake a range

After mounting Generic, allow one editor tick before baking. In a later call:

```python
baked = mineprep.bake_locomotor(actor, start=24, end=90)
```

Motion baking simulates from the section start (playback start if unbounded) and writes only `[start, end)`. Biped and quadruped body rigs receive editable keys. Other meshes use FKControlRig. Bake before rendering or scrubbing for exact poses.

- Generic temporarily uses sequence time. `BakedMotion` prevents double root offsets in baked sections. Re-baking repairs orphaned mask intervals after a section is deleted.
- To edit the underlying body clip while keeping Generic pursuit live, use `mineprep.bake_body_to_rig` instead.

### Facial, Body IK & Physics Rigs (`mineprep.mob.*`)

With a Level Sequence open, pass an Actor or its main `SkeletalMeshComponent` (or use handle shortcuts `actor.face_rig()`, `actor.bake_face_rig()`, `actor.ik_rig()`, `actor.body_rig()`, `actor.bake_body_rig(...)`, `actor.switch_ik_fk(...)`):

```python
# 1. Facial rig (shared master /Game/Mineprep/生物模型rigs/Rig/CR_MC_Face)
caps = mineprep.describe_actor_capabilities(actor)
face = mineprep.add_face_rig(actor)                 # mounts layered=False on top; auto-configures species defaults
mineprep.bake_face_to_rig(actor, start=0, end=120)  # bakes face_* curves without disabling body anim tracks

# 2. Body IK/FK rig (uses mesh DefaultAnimatingRig first, else CR_MC_Biped / CR_MC_Quadruped)
body_caps = mineprep.describe_body_rig(actor)
# layered='auto' (default): Layered when source animation exists, Absolute on an empty shot; pass layered=True to force/upgrade Layered:
body = mineprep.add_ik_rig(actor)                   # or add_body_rig(actor, layered='auto')
mineprep.switch_body_ik_fk(actor, 'left_leg', mode='ik', frame=36)
# Or bake a source animation range directly onto Absolute FK/IK keys:
# body = mineprep.bake_body_to_rig(actor, start=24, end=72)

# 3. Physics overlay rig — full controls, collision & baking rules in physics.md
phys = mineprep.add_physics_rig(actor, follow_legs=False, world_collision='auto',
                                scene_collision=True, self_collision=True)
phys.key('Ragdoll', True, time=60)
mineprep.apply_physics_impulse(actor, (-450, 0, 260), time=60, part='head')
result = mineprep.bake_physics(actor, '/Game/Animations/AN_Physics', start=24, end=120, apply_to_track=True)
# Or bake onto an independent editable FKControlRig (Physics) track:
# fk_rig = mineprep.bake_physics_to_fk(actor, start=24, end=120)
```

- **Face** — `Mouth_Position` moves the mouth. `Mouth_Shape` controls width (X) and opening (Y). Key `mouth_expr_ctrl.Mouth_Smile` and `mouth_expr_ctrl.Mouth_Round` for smile and roundness. Openings default to round in 3D and square in 2D. Old sequences using previous axes need remounting. Reimport older 3D geometry for new morphs. Save older 2D skeletons after mounting to persist newly registered curves.
- **Body** — `add_ik_rig` prefers the mesh's default rig. `add_body_rig` selects the shared biped or quadruped rig. Layer over existing clips for edits, or bake to absolute keys.
- **Stacking** — Source → body → physics → face → mesh post-process. See [physics](physics.md) for collision and baking constraints.
- **Maintainers** — [Rebuild shared masters](../mineprep/dev/rigs/README.md) only when updating shipped assets.
