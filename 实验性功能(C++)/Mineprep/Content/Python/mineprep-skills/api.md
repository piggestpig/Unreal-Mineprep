# Mineprep API reference

Facade: `Plugins/Mineprep/Content/Python/mineprep/__init__.py`
Prefer `mineprep.*`. Use `obj.help()` / `mineprep.help()` for on-screen tips.
`unreal.*` class/method names: [UE5 Python API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/) for the installed version. If a call fails or the skill is silent, read the matching source.

```python
import mineprep
# After editing the mineprep package or a ReloadWithMineprep mod:
# mineprep.reload()
```

Outside Unreal, the public modules use `mineprep.utils.Lazy` as an `unreal` placeholder and skip editor config loading so pure-Python helpers and tests can import them offline. Functions that touch Unreal still require the editor runtime.

## Quick map

| Area | API |
|------|-----|
| Help | `mineprep.help()`, handle `.help()` |
| World | `actor` / `actors`, `selected`, `camera`, `spawn_camera`, `component` / `components`, `materials`, `.lookat` / `.lookat_rotation` |
| Sequencer | `new_sequence`, `sequencer`, `bindings`, `tracks`, `sections`, `channels`, `keys`, `keyframe`, `keyframes`, `orbit`, `spline`, `wave`, `unwrap_angles` / `unwrap_rotations`, `Rig` / `actor.rig` |
| Rendering | RenderPanel `ops.render_preset(...)` — [images and videos](#rendering-renderpanel) |
| Plugin UI | `panel`, `toolbar`, `hotkey` |
| Editor UI | `Layout`, `ui(...)`, `PropertyGroup`, `save` / `load`, `_autosave_` |
| Mods | `Mod`, `mods.register` / `unregister` / `register_all` |
| Optional localization | [localization.md](localization.md): `i18n`, `I18N`, `collect_i18n`, `check_i18n` |
| Spawn | `spawn_block/item/mob/preset`, `attach`, `spawn_blocks`, `spawn_structure`, `Blocks`, `structure_parts`, `get_all_blocks` |
| Mesh | `merge_skm`, `Blocks.bake` |
| Facial | `mineprep.mob.face` (`FACE_CURVES`, `describe_actor_capabilities`, `supported_face_curves`, `upgrade_face_glb`, `ensure_face2d_material`, `ensure_face3d_material`, `ensure_face3d_post_process_abp`); presets/blink via `mods.MCAnimConverter.ops.apply_face_preset` / `apply_auto_blink`. The `mineprep.face` public imports remain available. |
| Modelling | `LowPolyModel` for primitives and instancing, `SkeletalModel` for rigidly skinned boxes and GLB output. [Contracts](modelling.md) |
| Assets & Config | `uasset`, `uclass`, `bpclass`, `construct`, `copy`, `config`, `paths` |
| Blueprint libs | `BPLib`, `EditorBPLib`, `BPLibCaller` — call a Blueprint function library by function, attribute, or subscript. Not `unreal.mineprep` |
| Utils | `prints`, `warn`, `throw`, `panic`, `undo`, `world`, `cast`, `enum`, `startfile`, `dialog`, file dialogs, `send2trash`, `screenshot` |
| Mouse state | `left_mouse_down()`, `middle_mouse_down()`, `right_mouse_down()` → `bool` or unavailable `None`; current state, UI main thread; [drag usage](ui.md#border--mouse) |
| Parallel | `delay`, `tick`, `asynctask`, `thread`, `asyncthread`, `until` — [parallel.md](parallel.md) |
| Prep & Textures | `prepare_scene`, `prepare_materials`, `replace_materials`, `prep_from_panel`, `prep_texture`, `colorize_material`, `load_mcprep_data`, `apply_mc_material_defaults`, `identify_mc_texture`, `resolve_mc_texture`, `tex_to_color`, `color_to_tex`, `ColorList`, `tex_source_files`, `export_tex_cache`, `import_data_tex`, `register_biome_tex`, `clear_biome_tex` |
| Experimental C++ | `unreal.mineprep.*` — last resort after `mineprep.*`; [cpp.md](cpp.md) |

## Handles (actors / components / materials)

Call form returns a **handle** (unknown attrs forward to `.target`). Class
subscripts return a **raw UObject or List**, and instance subscripts select handles.

```python
a = mineprep.actor('MyActor')           # label / wildcard / type / callable → handle
raw = mineprep.actor['Steve']           # same lookup, .target (UObject)
mineprep.actors('Cube*').set('hidden', True)   # collections broadcast
a.comp(unreal.StaticMeshComponent)      # by type; same as a.component(...)
a.comp('Body*')                         # by component object name / wildcard
a.comp()                                # root component
a.comps()                               # all components
a.mats()
a.get('prop'); a.set('prop', value)     # int may coerce to enum
a.key('prop', value, time)             # int=display-rate frame, float=seconds; not Control Rig
a.rig()                                 # Control Rig on default SKM; a.rig('Head') for a named SKM
sel = mineprep.selected()                      # selected actors, same actors handle
mineprep.selected[0]                           # first selected actor (raw UObject)
mineprep.selected(0)                           # actor handle; -1 last, 0.5 proportional
mineprep.actors(0.5)                           # actor handle from the default actor collection
mineprep.selected(unreal.SkeletalMeshActor)    # type / label / callable, selection only
```

`actor('Name')` and `a.comp('Name')` prefer exact names among wildcard
candidates. `actor(None)` and `actors(None)` return empty handles. Omit the
argument for the default actor query.

`selected()` and `selected(unreal.Actor)` are the current editor selection. A class, label wildcard, or callable filters that selection and does not search the rest of the level. `selected(0)`, `selected(-1)`, and `selected(0.5)` return an `actor` handle at that index; `actors(n)` does the same for the default actor collection, and `components(n)` returns a `component`. Class subscript `[0]` stays the raw object. Call it on the game thread. An empty selection is an empty `actors` handle; a numeric call on an empty collection wraps `None`.

- Subscript class filter: `mineprep.actor[unreal.StaticMeshActor]`
### Collections & batch calls

```python
raw = mineprep.actors[0]              # native UObject for a UE API
first = mineprep.actors()[0]          # actor handle (numeric index -> element handle)
subset = mineprep.actors()[:3]        # actors handle (slice / mask -> collection handle)
marked = mineprep.actors[lambda a: a.actor_has_tag('camera')]  # raw List
```

- **Instance subscripts** (`items[i]`, `items[:3]`, `items[mask]`) return handles: numeric indices on `actors`/`components` return a single `actor`/`component` handle; slices and masks preserve collection type and provenance (e.g. `seq.tracks()[:2].sections()`).
- **Class subscripts** (`mineprep.actors[0]`, `mineprep.actors[[0, 2]]`) return raw UObjects or a raw `List`. Float indices use a `0..1` UV ratio (`floor((u % 1) * n)`).
- **Truthiness & iteration**: `if items` checks non-empty collection or `handle.target is not None` (`len()` is only supported on collection handles). Iterating a collection handle yields raw `.target` elements.
- **Batch calls**: `items(fn, *args)` runs `fn(item, *args)` on each target; attribute access and method calls broadcast across targets. Scalar comparisons on `List` return boolean masks.

### Look at (`lookat` / `lookat_rotation`)

```python
steve = mineprep.actor('Steve')
cam = mineprep.actor('Camera')
steve.lookat(cam, pitch=False)                         # rotate in place (+X toward target), return handle
rot = steve.lookat_rotation(cam, pitch=False, roll=0)  # read-only Rotator (no scene edit)

# Sample along a path without moving the camera first:
rotations = [cam.lookat_rotation(steve, origin=pos) for pos in positions]
cam.keyframes('Rotation', times, rotations, interp='linear', unwrap=True)
```

- Supported on `actor`, `actors`, `camera`, `component`, `components`. `target` accepts an Actor, SceneComponent, single-object handle, world `unreal.Vector`, or `(x, y, z)` in UE cm.
- `pitch=False` zeroes world pitch (horizontal-only yaw); `roll` sets world-view tilt in degrees.
- Actor results use world `Rotation`; component results convert to parent/socket-relative rotation (using current parent transform). `origin=` overrides the source world position in `lookat_rotation()` only.

## `copy`

```python
mineprep.copy(actor, (x, y, z))          # duplicate an actor; target is a location
mineprep.copy('/Game/Mineprep/Render/MC关卡序列', '/Game/demo')
```

Assets: `target` is a package path (auto-suffixed `_2`, `_3` if taken; omit `target` to duplicate beside source). Actor copy takes a location tuple/Vector.

## Sequencer (Level Sequence)

Chain: `sequencer` → `bindings` → `tracks` → `sections` → `channels` → `keys`.
Animation examples use a 60 fps sequence.

### Create sequences, cameras and cuts

```python
seq = mineprep.new_sequence('Seagull_Orbit', fps=60, duration=5.0, open=True)
cam = mineprep.spawn_camera('OrbitCam', location=(1500, 0, 600), fov=70, aperture=22.0)
cam.lookat((0, 0, 330)).fov(70).focus(1200.0).aperture(2.8)
seq.set_frame(0).camera_cut(cam, start=0, end=300, lock_viewport=True)

horizontal_degrees = cam.fov()
f_stop = cam.aperture()
```

- **`new_sequence(name='Sequence', *, fps=60, duration=5.0, open=False)`**: creates a Level Sequence and returns a `sequencer` handle. Short names go under `/Game/Cinematics` (or pass a `/Game/...` path); existing names auto-suffix `_2`, `_3`. `duration` (and all Sequencer time args) treats `int` as display-rate frames and `float` as seconds.
- **`spawn_camera(name='CineCamera', *, location=None, rotation=None, fov=70.0, aperture=22.0, focus_distance=1000.0)`**: spawns a `CineCameraActor` (tagged `'camera'`, 36×20.25 mm filmback, aperture range `f/0.01–f/22`) at the given pose or current viewport, returning a `camera` handle.
- **`mineprep.camera(target)`** wraps an existing `CineCameraActor`. Name and callback searches only consider movie cameras. Name lookup prefers an exact label, then falls back to wildcard matches.
- **`camera` lens methods**:
  - `cam.fov(degrees=None)` / `cam.aperture(f_stop=None)` read the current float with no argument or set it and return `cam`. The default `f/22` generally reduces blur. The amount also depends on focal length, focus distance and subject distance. With manual physical exposure, changing the aperture can affect brightness.
  - `cam.focus(target)`: manual distance in `cm` (`int`/`float`), tracking (Actor, Actor handle or label), or `None` to disable DOF (`CameraFocusMethod.DISABLE`).
- **`sequencer` controls**:
  - `seq.set_range(start, end, *, fps=None)`: sets playback `[start, end)` (changing `fps` keeps key times in seconds).
  - `seq.set_frame(frame)`, `seq.play()`, `seq.pause()`: require `seq` to be the focused sequence. Read playhead via `mineprep.sequencer.frame()` / `.time()`.
  - `seq.camera_cut(camera, *, start=None, end=None, lock_viewport=False)`: accepts any Actor with a `CameraComponent` (including `CineCameraActor` and `MC摄像机` Blueprint Actors). Defaults `start` to current frame (requires focused sequence if omitted) and `end` to playback end. Exact `[start, end)` updates in place; disjoint ranges add a cut; partial overlaps raise `ValueError`.
- **`bindings.actor()`**: `mineprep.sequencer(seq).bindings('MC摄像机').actor()` returns the bound level Actor when the sequence is open/focused and the filter matches a single resolved binding (right after `open_level_sequence`, wait with `until` — [parallel.md](parallel.md)).

### Interpolation and batch keys (Actor / SceneComponent)

```python
mineprep.actor('Steve').key('Location', unreal.Vector(0, 0, 100), 8, interp='linear')
written = mineprep.actor('Steve').keyframes(
    'Location.Z', times=[0, 8, 16], values=[0., 100., 0.], interp='auto')
```

- **Entry points**: `handle.key(prop='', value=None, time=None, *, interp='auto', sequence=None, relative=False)` (or `mineprep.keyframe(...)`) keys the property at one time and returns `bool` for a single target. `handle.keyframes(prop, times, values, *, interp='auto', sequence=None, relative=False, unwrap=False)` (or `mineprep.keyframes(...)`) returns a `mineprep.keys` handle. Pass explicit times when writing to a non-focused sequence.
- **Properties & axes**: `prop=''` or `'Transform'` writes all 9 channels; `'Location'`, `'Rotation'`, `'Scale'` write 3 channels; `'Location.X'`, `'Rotation.X'` (`roll`), `'Rotation.Y'` (`pitch`), `'Rotation.Z'` (`yaw`), `'Scale.X'` write 1 channel. Location and Scale groups accept a Vector or `(x, y, z)`. Actor Location is world cm; Component Location is parent-relative cm. Ordinary properties require their native UE property name (e.g. `'CurrentFocalLength'`, not Python snake_case `'current_focal_length'`).
- **Snapshots & defaults**: a batch captures the starting pose/property once per object; `None` samples write that starting snapshot. Newly created Transform/property sections initialize all channel defaults from the starting pose so single-axis edits preserve other axes.
- **`interp` modes**: `'constant'` (`0`), `'linear'` (`1`), `'auto'` (`2`, default), `'smart_auto'` (`3`), `'user'` (`4`), `'break'` (`5`), or `MovieSceneKeyInterpolation` / `RichCurveInterpMode`.

### Relative keys

```python
wing.keyframes('Rotation.X', [0, 12, 24], [-15., 30., -15.], relative=True)
wing.key('Scale.X', 0.2, 12, relative=True)  # channel default + 0.2 (additive)
```

With `relative=True`, explicit Float/Double values write **channel default + input delta** (including `Scale`, where `0.0` keeps the default; `None` still writes the starting snapshot). Since deltas add to the stored channel default rather than the current pose, re-running a script never accumulates offsets. Full `unreal.Transform` and discrete channels (`bool`/`int`/`str`) do not support `relative=True`.

### Rotation continuity (explicit unwrap)

```python
angles = mineprep.unwrap_angles([178., -178., -170.])  # [178.0, 182.0, 190.0]
continuous = mineprep.unwrap_rotations(rotations, axes='py')
cam.keyframes('Rotation', times, rotations, unwrap=True, interp='linear')
wing.keyframes('Rotation.X', times, rolls, unwrap='r')
```

- Batch `keyframes(..., unwrap=...)` accepts `False` (default: preserves authored multi-turn values like `0 -> 360 -> 720`), `True` (unwrap yaw `'y'`), or any `'r'`/`'p'`/`'y'` combination (single-axis `Rotation.X/Y/Z` accepts only its matching letter `'r'`/`'p'`/`'y'`). Requires strictly increasing display frames.
- `unwrap_angles(values)` and `unwrap_rotations(rotations, *, axes='y')` are pure helpers that remove `±180°` wrap jumps by choosing shortest adjacent angle deltas.

### Wave samples

```python
times = list(range(0, 121, 6))  # 2 seconds at 60 fps
values = mineprep.wave(times, period=60, amplitude=15, offset=0.0, phase=0.0, shape='sine')
wing.keyframes('Rotation.X', times, values, relative=True, interp='auto')
wing.channels('Rotation.X').loop('cycle')
```

`wave(times, *, period, amplitude=1.0, offset=0.0, phase=0.0, shape='sine')` is a pure-math helper returning `list[float]`. `times` and `period` share the **same unit** (both frames or both seconds — no `int`/`float` conversion); `phase` is in degrees. Supported `shape` values: `'sine'`, `'triangle'` (starts at 0, rising), `'square'` (`+1` then `-1`, use `interp='constant'`), and `'saw'` (`-1` to `+1`).

### Orbit and spline paths

```python
# Sparse keys + analytical velocity tangents (smooth circular/spiral arc with few keys):
times = list(range(0, 241, 30))  # 0..4s at 60 fps
positions, rotations, velocities = mineprep.orbit(
    (0, 0, 150), times, radius=(1400, 950), height=(300, 500), turns=1, duration=4.0)
cam.keyframes('Location', times, positions).tangents(velocities)
cam.keyframes('Rotation', times, rotations, interp='linear')

# Alternative shot with Catmull-Rom position and velocity samples:
waypoints = [(1200, -600, 400), (600, -800, 360), (-500, -600, 280)]
positions, velocities = mineprep.spline(waypoints, times, uniform_speed=True, duration=4.0)
cam.keyframes('Location', times, positions).tangents(velocities)
```

- **`orbit(center, samples, *, radius, height=0, turns=1, start_angle=0, roll=0, duration=None)`**: returns `(positions, rotations)` looking at `center` (or `(positions, rotations, velocities)` in `cm/s` when `duration` in seconds is given). `radius` (`> 0`) and `height` (relative to `center.z`) accept a scalar or `(start, end)` pair. Starts on `+X` at `0°`; positive `turns` move toward `+Y`; yaw is already continuous.
- **`spline(points, samples, *, closed=False, uniform_speed=False, tangents=False, duration=None)`**: centripetal Catmull–Rom curve through `points` (`>=2` for open, `>=3` distinct for closed; `uniform_speed=True` reparameterizes by arc length). Returns `positions`, `(positions, unit_directions)` when `tangents=True`, or `(positions, velocities_cm_per_s)` when `duration` (seconds) is passed.
- `samples` can be an integer count (`>=0`) or a strictly increasing iterable of times (normalized from first to last). Match `duration` to the actual key span in seconds. Choose either `tangents=True` or `duration` for spline output.

### Select and edit existing keys & tangents

```python
ks = mineprep.actor('Steve').channels('Location.Z').keys()
ks[ks.value < 0] = 0.0                  # scalar assignment on masked keys
ks[ks.time > 10] += 100                 # in-place +=, -=, *=, /= on key values
ks[ks.frame < 24] >> 6                  # shift later by 6 display frames
ks[ks.time > 12] << 0.5                 # shift earlier by 0.5 seconds
ks[ks.frame == 0].remove()              # delete selected keys from their channels

ks.tangents(120.0)                      # User mode: set both arrive & leave slopes (units/sec)
ks[ks.frame == 24].tangents(leave=0.0)  # Break mode: set arrive and/or leave slopes (units/sec)
slopes = ks.arrive_tangent              # read arrive_tangent / leave_tangent (List in units/sec)
ks.tangents(arrive=20.0, leave=-10.0, arrive_weight=0.4, leave_weight=0.6)
weights = ks.arrive_tangent_weight      # leave_tangent_weight also available
modes = ks.tangent_weight_mode         # List: none / arrive / leave / both
ks.tangents(weight_mode='none')         # disable weights, retain stored lengths and slopes
```

- **Properties**: `ks.value` (native values), `ks.frame` (`int` display frames), `ks.time` (`float` seconds), `ks.arrive_tangent` and `ks.leave_tangent` (`float` units/sec) all return `List` objects supporting mask comparisons (`ks[ks.time > 3]`).
- **Tangents (`ks.tangents(slopes=None, *, arrive=None, leave=None)`)**: accepts channel units per second (internally converted to per-tick slopes and set to cubic `USER` or `BREAK` mode). Pass a scalar, a 1D sequence matching `len(ks)`, or a sequence of `unreal.Vector` / `unreal.Rotator` matching a 3-axis `Location` / `Rotation` key batch.
  For vector or rotator samples, use the complete XYZ groups returned by `keyframes()`, in sample order. A channel query can return keys grouped by axis.

- **Weighted tangents**: `tangents(..., arrive_weight=None, leave_weight=None, weight_mode=None)` accepts scalar weights or 1D arrays matching the selection. Weights must be finite, nonnegative numbers (zero is allowed). `weight_mode` accepts `none`, `arrive`, `leave`, `both`, or a matching array of these strings. Supplying a weight enables that side and preserves the other side's enabled state; an explicit mode overrides this inference. Slope-only edits preserve weights and their modes. Weight edits use Cubic/BREAK; a mode-only edit changes only the weight mode. All inputs are checked before the edit transaction.
- Weights are UE's native handle lengths in the **seconds / channel-value plane**, without tick-rate conversion. For a Bezier handle offset `(delta_seconds, delta_value)`, use `slope = delta_value / delta_seconds` and `weight = math.hypot(delta_seconds, delta_value)` (`import math`). Arrive offsets point left (negative time); leave offsets point right. A vertical handle with nonzero value offset cannot be represented by a finite slope. Read `arrive_tangent_weight`, `leave_tangent_weight`, and `tangent_weight_mode` alongside the slopes to reconstruct the handles. Lengths remain readable when weighting is disabled.

### Channel loops and retiming

```python
curve = wing.channels('Rotation.X', sequence=None)
curve.loop('cycle').retime(offset=6, scale=0.5, pivot=0)
curve.clear()                           # remove all keys, keep channel defaults & sections
merged = mineprep.channels([curves_a, curves_b])  # deduplicated with section ownership
```

- **`actor/component.channels(prop='', *, sequence=None)`**: read-only query of existing channels (retains section ownership across sequences without creating tracks).
- **`channels.loop(mode='cycle', *, before=False, after=True)`**: sets pre/post-infinity extrapolation on Float/Double channels. Modes: `'cycle'`, `'cycle_with_offset'` / `'offset'`, `'oscillate'` / `'pingpong'`, `'linear'`, `'constant'`, `'none'`, or `RichCurveExtrapolation`.
  The section and sequence playback range must cover the frames where you want to see the loop.
- **`channels.retime(offset=0, scale=1.0, pivot=0)`**: maps key times to `pivot + (old - pivot) * scale + offset` (`int` frames / `float` seconds; `scale > 0`).
- **`channels.clear()`**: deletes all keys on the selected channels while preserving channel defaults and extrapolation settings.

### Playing AnimSequence (`play_anim`)

```python
handle = mineprep.actor(actor)
s0 = handle.play_anim(walk_anim, start=0, end=120, rate=1.5, clip_start=0.2, clip_end=0.8, fade_in=0.2, sequence=seq)
s1 = handle.play_anim(run_anim, start=105, end=180, reverse=True, fade_out=0.3, ease='linear', sequence=seq)
# Split-head actors can pass bake_animation()'s {'body', 'head'} dict or head=... directly:
pair = handle.play_anim(assets, start=0, end=180, rate=1.2, sequence=seq)
# Post-edit existing skeletal sections (supports positional args and {'body', 'head'} dicts):
mineprep.sections(pair).set_clip(1.5, 0.1, 0.9).fade(0.25, 0.25, ease='cubic_in_out')
# Or target Head individually:
handle.play_anim(head_anim, start=0, end=180, sequence=seq, target='Head')
```

- `start=0`, `end=None`, `clip_start=0`, `clip_end=None`, `clip_offset=0`, `fade_in=None`, `fade_out=None`: `int` values are display-rate frames (converted via sequence tick resolution for source/easing offsets) and `float` values are seconds; `[start, end)` and source crop `[clip_start, clip_end)` are half-open. Omitting `end` covers one effective cropped/retimed cycle `(clip_len - clip_offset) / (rate * anim.rate_scale)`; extending `end` beyond one cycle loops the cropped source window (`clip_offset` applies to the first cycle only).
- **Speed & direction (`rate=1.0, reverse=False`)**: `rate > 0` scales clip playback speed; `reverse=True` plays the `[clip_start, clip_end)` window backward (internally encoded with signed `play_rate` so cropped reverse and `clip_offset` behave identically across UE 5.8).
- **Fades & overlaps (`fade_in=None, fade_out=None, crossfade=True, ease=None`)**: when `crossfade=True`, placing an overlapping section on the same row sets symmetric manual ease-out / ease-in durations across the `[overlap_start, overlap_end)` span and bumps overlap priority on the newer section (`fade_in`/`fade_out` explicit values override that side). `ease` accepts a `MovieSceneBuiltInEasing` member/name string (e.g. `'linear'`, `'cubic_in_out'`, `'sin_in_out'`) or `(ease_in, ease_out)` 2-tuple. It also sets the matching neighbor side: incoming ease-in sets the preceding section's ease-out; outgoing ease-out sets the following section's ease-in. Invalid fade spans are rejected before adding sections, including either side of a body/head pair.
- **Standalone empty-track fades**: Mineprep keeps the component's `animation_mode` unchanged and logs a `[mc_play_anim]` tip when an open (non-overlapped) `fade_in`/`fade_out` targets a component not currently running an `AnimationBlueprint` (`MC基础动画蓝图_C`, which auto-enables on `BeginPlay`/render); overlapping `A -> B` crossfades blend smoothly in both `AnimationBlueprint` and `CustomMode`.
- **Post-edit handles**: `mineprep.sections(target)` accepts a section, section list, or `{'body', 'head'}` mapping; `.set_clip(rate=None, clip_start=None, clip_end=None, clip_offset=None, reverse=None, start=None, end=None)` and `.fade(fade_in=None, fade_out=None, crossfade=None, ease=None)` accept positional or keyword arguments (`fade(1.0, 1.0)`).
- Passing a `{'body': ..., 'head': ...}` mapping (from `bake_animation`) or `head=head_anim` plays both components with identical bounds, timing, and easing in one transaction and returns `{'body': section, 'head': section | None}` (skipping `Head` cleanly if `'head'` is `None`).
- `target` selects the body `SkeletalMeshComponent` (default first SKM); `head_target='Head'` selects the attached split-head component.

**Not AnimSequence bone tracks.** Listing / clearing skeletal animation curves is engine API — [pitfalls/anim.md](pitfalls/anim.md).

**Not Control Rig.** `keyframe()` does not write CR channels. Use `actor.rig` below.

## Control Rig

Needs an **open** Level Sequence (`throw` if none). The track hangs on the **SkeletalMeshComponent** possessable, not the Actor. `rig_class=None` → `FKControlRig`. Existing tracks keep their layered flag; **new** tracks are layered.

```python
r = mineprep.actor('Steve').rig()                 # first SKM → FK
r = mineprep.actor('Steve').rig(layered=False)    # create a non-layered FK track
r = mineprep.actor('Steve').rig('Head')           # named SKM
r = mineprep.actor('Steve').rig(
    rig_class='/Game/Path/MC_IK绑定')             # custom IK — keyword, not positional
r.names()
r.set('head', unreal.Rotator(pitch=0, yaw=0, roll=30))
r.key('head', unreal.Rotator(pitch=28, yaw=0, roll=0), 8)  # int=frame, float=seconds
```

After creating a fresh rig, let the editor process a frame before the first
batch. In a later console/MCP call, write a 60 fps movement:

```python
r.keyframes('head', [0, 30, 60], [
    unreal.Rotator(yaw=-20),
    unreal.Rotator(yaw=20),
    unreal.Rotator(yaw=-20),
])
# Write multiple controls by pose in one undo transaction.
r.poses({
    0: {'head': unreal.Rotator(), 'rightArm': unreal.Rotator()},
    24: {'head': unreal.Rotator(yaw=20)},
    48: {'rightArm': unreal.Rotator(pitch=45)},
}, interp='linear')
head_keys = r.keys('head')
# r.clear('head') removes only head keys. r.clear() removes all track keys.
```

`key(name, value=None, time=None)` and `keyframes(name, times, values)` return
the keys written by that call, in sample order (XYZ within each group).
`keyframes` uses one transaction and refresh. Integer times are display frames;
float times are seconds rounded to the sequence's tick resolution, preserving
sub-display-frame times such as `0.37` seconds.
After undo or reloading a package, query keys again: UE may rebuild the native
channel/key handles.
The batch reads original values at each target frame before writing. For FK
EulerTransform controls, Rotator values keep that frame's location and scale,
and Vector values keep its rotation and scale. Each `None` keys the original
value at its target frame. Full EulerTransform values write directly.
Position and Scale controls also accept `(x, y, z)`.
Explicit Euler angles preserve multi-turn values.

`poses({time: {control: value}})` and `poses([(time, {control: value}), ...])`
use the same selectors and time rules. They return the Rig, write only the listed controls,
and use one transaction and refresh for the batch.

`key()`, `keyframes()` and `poses()` default to `interp=None` (UE's current
behavior) and require a single-section track; empty `times` / `poses` remain no-ops.
Pass `'constant'`, `'linear'` or `'auto'` to set interpolation on the continuous
keys at the written frames. `r.channels(name='')`, `r.keys(name='')`, and
`r.clear(name='')` still query or clear across sections. Pass a control name, a
group such as `leg1.Rotation`, or one axis such as `leg1.Rotation.Y` (Pitch).
Location and Scale support the same group and XYZ selectors. Rotation also
accepts Roll, Pitch, and Yaw.

`key()`, `keyframes()` and `poses()` also accept write selectors. Whole-control
writes retain the native batch path, and selectors write only the selected
channels. `Location`/`Scale` groups accept Vector or XYZ
tuples/lists; `Rotation` takes Rotator. Scalar axes take finite numbers or `None`
(snapshot the pre-write value at that exact time). Standalone Position/Scale/
Rotator controls accept `.X/.Y/.Z`, and Vector2D accepts `.X/.Y`.
Duplicate writes to the same axis at the same tick are rejected before editing,
including aliases; mixing whole-control and axis writes at different times works.

```python
written = r.keyframes('head.Rotation', [0.0, 0.37, 1.0], [
    unreal.Rotator(), unreal.Rotator(pitch=25), unreal.Rotator(),
])
written.tangents([unreal.Rotator()] * 3)
r.key('head.Rotation.Pitch', 15.0, 30)
```

Writing or retaining enabled tangent weights automatically calls the optional
`unreal.mineprep.sync_key_tick_resolution()` once per tangent edit transaction.
It synchronizes the owning Float/Double channels without opening Curve Editor.
If that C++ binding is unavailable, weighted edits fail before writing; disabling
weights and ordinary Cubic/Linear/Step edits remain available. MCAnimConverter's
scalar curve preparation offers an explicit nonweighted fitting fallback.

```python
pitch_keys = r.keys('leg1.Rotation.Y')      # on a pig rig
pitch_keys += 5                            # pitch values in degrees
pitch_keys.tangents(0.0)                   # scalar slope in degrees per second
r.clear('waist.Location')                  # on a player rig
```

- `actor.rig(target=SKM, rig_class=None, *, layered=None, section=None)` forwards to the SKM component's `rig()`.
  `layered` selects the mode when creating a track (`None` keeps the layered default); `section` selects an anim-layer section index/object when a track has multiple sections. `r.clear(name='', *, all_sections=False)` also requires `section=` on multi-section tracks unless `all_sections=True`.
- Names: full path, last segment, `parent.Channel` for Control Animation Channels (e.g. `gaze_ctrl.Pupil_Scale`, `gaze_ctrl.Eye_Overflow_X`, `gaze_ctrl.Eye_Overflow_Y`, `face_panel_ctrl.Pupil_Rest_Mode`, `face_panel_ctrl.Show_Brows`), strip `_CONTROL` / `_CURVE_CONTROL`, case-insensitive; `VISUAL_CUE` controls are excluded from `names()` by default; ambiguous → throw
- Controls accept native UE values plus `(x, y)` tuples for `Vector2D` and `(x, y, z)` tuples for `Position` / `Scale`; FK bones are `EulerTransform` (`Rotator` / `Vector` / `Transform` / `EulerTransform`).
- Stacking & workflows: `r.priority` gets/sets `ControlRigSequencerLibrary` track priority order (in UE 5.8 `ControlRigLayerInstanceProxy`, **smaller** numbers evaluate later / on top of larger numbers, with UE default `100`, e.g. Body `100` → Face `99`); `r.sections()` lists track sections; `Rig.bake_from_anim(target, rig_class, ...)` bakes active sequence animation onto a Control Rig via Backwards Solve (note: UE disables the component's `SkeletalAnimationTrack`); `r.set_space(...)` / `r.bake_space(...)` switch and bake spaces (`None`/`'world'` or bone/control name); `r.constrain_to(...)` / `r.bake_constraint(...)` manage Sequencer constraints.
- Shared facial rig: `mineprep.ensure_face_control_rig()` ensures `/Game/Mineprep/生物模型rigs/Rig/CR_MC_Face` (v6: cross-species anchor chain `root → pelvis → body → upper_body → neck → head_parts → head → real_head` so unified bendable torsos carry the panel cleanly, pure-`W` viewport controls driving all 15 canonical `face_*` curves: `eye_both_ctrl` 2D wide/blink/squint, down-only `eye_l/r_ctrl` blink, `gaze_ctrl` `[-1, 1]` 2D look with `Pupil_Scale` / `Eye_Overflow_X` (`0.5`) / `Eye_Overflow_Y` (`1.0`) / `Eye_Cross`, `face_panel_ctrl` species metadata `Pupil_Rest_Mode` (`-1` inner / `0` center / `+1` outer) + per-direction head margins `Eye_Margin_In` / `Eye_Margin_Out` / `Pupil_Scale_Shift` (keeping 3D pupils flush inside the head boundary even under `Pupil_Scale > 0` while allowing edge-flush full-eye mobs like Chicken/Bee to look inward), `brow_l/r_ctrl` 2D height+tilt, `mouth_ctrl` `"Mouth (Open / Shift)"` / `mouth_expr_ctrl` `"Mouth (Smile / Wide)"`, and continuous branch-free Backwards Solve with exact round-trip within reachable control limits; warns on version mismatch without overwriting user edits unless `rebuild=True`).
- One-call attachment & face-only bake:
  - `mineprep.add_face_rig(target)` (or `actor.face_rig()` / `component.face_rig()`) accepts a whole mob `Actor` or `SkeletalMeshComponent`, checks `describe_actor_capabilities(target)` (metadata first, fallback scanning + `pupil_rest_mode` / `eye_bounds` inference for existing/legacy meshes), warns and returns `None` when unsupported or no Level Sequence is open, otherwise attaches `CR_MC_Face` (`layered=False` for exact WYSIWYG values with zero additive double-counting while passing body bones through unchanged, `priority = min(others) - 1`, default `99`) and auto-configures `Pupil_Rest_Mode`, `Eye_Margin_In/Out`, `Pupil_Scale_Shift`, `Eye_Overflow_X/Y`, `Show_Brows`, and `Show_Mouth` via channel defaults.
  - `mineprep.bake_face_to_rig(target, *, start=None, end=None, step=1)` (or `actor.bake_face_rig()` / `component.bake_face_rig()`) synchronously evaluates underlying `face_*` curves via `SequencerTools.export_anim_sequence` using exact recorded key timestamps (preserving mid-shot section starts and inactive gaps as `0.0`) and bakes them into `CR_MC_Face` **without** disabling unified mobs' body `SkeletalAnimationTrack`. When `CR_MC_Face` is already mounted on a target, `MCAnimConverter.ops.apply_face_preset`, `apply_auto_blink`, and single-eye `face_look_x_l/r` clips automatically write only the affected `CR_MC_Face` controls/sub-channels directly, preserving unrelated hand edits and the untouched eye's existing keyframes without spawning an extra `FKControlRig`.

### Creature body controls

With the shot open in Sequencer, pass an Actor or its main SkeletalMeshComponent (or use the `actor` / `component` handle shortcuts `actor.ik_rig()`, `actor.body_rig()`, `actor.bake_body_rig(start=..., end=...)`, `actor.switch_ik_fk(...)`):

```python
import mineprep

capabilities = mineprep.describe_body_rig(actor)
# Recommended one-call entry (checks mesh DefaultAnimatingRig first, else auto-detects biped/quadruped; warns & returns None on unsupported mobs):
rig = mineprep.add_ik_rig(actor)
# Direct body rig mount (all limbs default to IK on new shots):
# rig = mineprep.add_body_rig(actor)
# For a shot with source animation, bake a display-frame range instead:
# rig = mineprep.bake_body_to_rig(actor, start=24, end=72)

if capabilities['limbs'].get('left_leg', {}).get('mode') in ('ik_1bone', 'ik_2bone'):
    mineprep.switch_body_ik_fk(actor, 'left_leg', mode='ik', frame=36)
```

- `mineprep.add_ik_rig(target)` mirrors `mineprep.add_face_rig(target)` for Blueprint Details-panel buttons: it first inspects `SkeletalMeshComponent.get_default_animating_rig()` (`默认动画Rig` / component override) to mount custom rigs (e.g. Spider, Dragon), otherwise falls back to Mineprep's fixed shared masters `/Game/Mineprep/生物模型rigs/Rig/CR_MC_Biped` (all 31 rigid/smooth/sharp/folded-arm bipeds) and `/Game/Mineprep/生物模型rigs/Rig/CR_MC_Quadruped` (all 37 `quadruped_edit` quadrupeds). Both carry non-destructive `Mineprep.BodyRigVersion` tags (v5; call `mineprep.ensure_body_rig('biped'|'quadruped', rebuild=True)` to rebuild explicitly).
- Unified 1-bone & 2-bone IK: every limb (`ik_2bone` bendable or `ik_1bone` rigid vanilla biped/quadruped) defaults to `Use IK = True` on new shots and supports `<limb>_ik` (chunky `Box_Thick` cuff), `<limb>_use_ik`, leg `<limb>_foot_roll` (pivoting in the IK control's local forward/right frame so it works at any yaw), and universal `FK ↔ IK` snapping via `switch_body_ik_fk()`. 2-bone limbs additionally expose `<limb>_pole` (`Sphere_Solid` 3D ball, clamped cleanly at `<= 125°` bend) and single-axis Pitch-only `<lower>_fk` hinges; 1-bone limbs use fixed-length singularity-free Aim-IK and auto-hide poles.
- All `<limb>_ik` and `<limb>_pole` controls are parented under `root_fk`, cubic `RoundedSquare_Thick` / `Square_Thick` / `Box_Thick` shapes match Minecraft geometry and auto-scale to leg height, left/right controls are color-coded, and `Use IK` automatically hides inactive FK/IK Gizmos.
- Baking writes a new FK section over `[start, end)` and retains the source tracks. Physics is suspended during base-body sampling. Unknown Layered/Additive body tracks require resolving their order first. Disable the new section to return to the source motion. MCAnimConverter's **Body Rig** controls support both biped and quadruped limbs and use the Sequencer selection range for baking.
- `Rig.key()` uses the same write path as the batch methods.
- `r.describe()` reads the mesh's reference skeleton, keyed by bone name.
  Each record contains `parent` (or `None`), parent-local `local` and
  component-space `reference` transforms, and the component-space `pivot`
  and unit `axes` (x, y, z). The result is independent of the playhead pose.

### Creature physics

MCAnimConverter's **Control Rig** tab mounts the shared native overlay (`CR_MC_PhysicsOverlay` v4), edits its controls (including `Gravity_Scale`, `Recovery_Time`, `Recover_In_Place`, `Impulse` / `Impulse_Target` trigger, and `scene_collision`/`self_collision`), keys the current frame, resets simulation, and synchronously bakes the selection range (or full playback range when unselected) to `AnimSequence` or `FKControlRig`. See [physics.md](physics.md) for defaults and playback rules.

```python
info = mineprep.describe_physics_rig(actor)
physics = mineprep.add_physics_rig(actor, follow_legs=True, world_collision='auto',
                                   scene_collision=True, self_collision=True)
physics.key('Follow_Legs', False, time=0)  # Legs retain the animated pose in Follow.
physics.key('Ragdoll', True, time=60)      # Ragdoll always includes the legs.
mineprep.apply_physics_impulse(actor, (-450, 0, 260), time=60, part='head')  # Localized knockback.
result = mineprep.bake_physics(actor, '/Game/Animations/AN_Physics', start=24, end=120,
                               apply_to_track=True)  # Synchronous dict {'body', 'head', 'sections', ...}
# Or bake synchronously onto an editable FKControlRig:
# fk_rig = mineprep.bake_physics_to_fk(actor, start=24, end=120)
```

`r.get(name, time=None)` returns the control value through the same name resolution and time conversion as `set` / `key`: integer = frame, float = seconds at the sequence display rate, omitted / `None` = current local playhead. It does not call setters or add keys.

Axes, retiming, split Body/Head SKMs: [pitfalls/anim.md](pitfalls/anim.md).

## Plugin chrome (`panel` / `toolbar` / `hotkey`)

`panel` and `toolbar` talk to Mineprep's editor widgets / hotkey Blueprint, not to arbitrary UMG. `hotkey()` with no name prints every shortcut (chord, tooltip). `hotkey(name)` runs the Editor Shortcuts mod (`execute_shortcut`): saved Python when that shortcut has code, otherwise the same-named function on `/Mineprep/Mineprep自定义快捷键`.

```python
mineprep.panel()                         # print cached widget paths (avoid under RE)
w = mineprep.panel('生成器子面板.放置方块选项')
mineprep.toolbar('SomeToolbarButton')
mineprep.hotkey()                        # print every shortcut
mineprep.hotkey('放置空物体')
```

`panel` reads `WidgetsCache` (`public=True`, or `mcvars.DebugMode`). Lookup is exact; a miss warns with substring candidates. Remote Mod / `ui` tabs: [remote.md](remote.md) § panel. `click(-1)` is left click.

```python
mineprep.panel('生成MC天空_可右键').click(-1)
```

Sky blueprint: `/Game/Mineprep/MC_Blueprint/Core/天空/MC天空`. The button keeps a single
actor of that class; selection alone does not prove creation. Allow an editor
frame for Blueprint-created objects before using them.

## Rendering (RenderPanel)

Pass a preset filename (with or without `.json`), ID or name for fixed-resolution output, or as an alternative when
MCP scene capture fails. Neither the RenderPanel nor the legacy panel needs to be open.

| Preset | Default output |
|--------|----------------|
| `quick_image` | 1920×1080 PNG |
| `quick_video` | 1280×720, 30 fps, native MP4 |

```python
from mods.RenderPanel import ops
task = ops.render_preset('quick_image', viewport=True, name='AgentPreview/Still', notify=False)
task
```

Video is a separate call, after the previous task finishes:

```python
from mods.RenderPanel import ops
task = ops.render_preset('quick_video', viewport=True, name='AgentPreview/Video', notify=False)
task
```

`viewport=True` uses the temporary sequence aligned to the current view; video
uses that sequence's playback range. For authored animation, omit it and use
`sequence='/Game/MySequence'`. Optional `width`, `height`, `warmup` and integer
`fps` override this call only. Choose a fresh output name under `Saved/MovieRenders/`.

Submit one render at a time. Check `task.done` on a later MCP call; once done,
check `task.error` before reading `task.result['success']` and the files in
`task.result['output_dir']`. Rendering runs MRQ in PIE, saves dirty packages and
replaces the editor MRQ queue. Full options and HDR workflows:
[RenderPanel README](../mods/RenderPanel/README.md).

## Spawn

### Place one mob, item or block

Call the matching helper directly (English or Chinese names both work):

```python
import mineprep

spawned = mineprep.spawn_mob('Blaze')  # or '烈焰人'
```

Without `loc`, the generator places in front of the editor camera; pass `loc`, `rot`, or `scale` for explicit placement. Other helpers: `spawn_block('stone')`, `spawn_item('diamond')`, `spawn_mob('zombie', baby=True)`, `spawn_preset(name)`, `attach(name)` (attaches to current selection).

### Recover a failed placement

1. **Missing generator panel / cache**: call `mineprep.open_main_panel()`, let the editor run ~1s in a separate call (do not block UE with `time.sleep()`), then verify the widget is cached.
2. **Verify before retrying**: a `None` return or `不存在` warning can still happen if a Blueprint wrote `mineprep.ActorCache` instead of `mcvars.ActorCache`. Check the level before calling `spawn_*` again.
3. **Unknown mob name**: once the generator is ready, query `mineprep.panel('生成器子面板.放置生物选项').get(list)`. If the species is not in that list and no actor was created, fall back to `mods.VanillaMobLoader` ([README](../mods/VanillaMobLoader/README.md)) across separate editor calls:

```python
# 1. Start catalog job
from mods.VanillaMobLoader import api as mob_api, importer as mob_importer
mob_catalog_job = mob_api.load_catalog()
```

```python
# 2. When mob_catalog_job.state == 'completed', search by English name
mob_catalog = mob_catalog_job.result['catalog']
mob_matches = mob_catalog.search(category='ALL', query='nautilus')
[(e.key, e.id, e.name) for e in mob_matches]
```

```python
# 3. Build the chosen entry
assert len(mob_matches) == 1, 'Select the intended entry from the matches first'
mob_build_job = mob_api.build_entity(mob_catalog, [mob_matches[0].key])
```

```python
# 4. When mob_build_job.state == 'completed', place once (pass target=(loc, False) for explicit position)
placed_mob = mob_importer.place(mob_build_job.result['mesh'])
placed_mob
```

If the cached catalog has no match, try `mob_api.load_catalog(refresh=True)` once. Never busy-wait on running jobs.

### Structures and repeated blocks

```python
mineprep.spawn_blocks(mesh, transforms, loc=(0, 0, 0), rot=(0, 0, 0))
mineprep.spawn_structure(
    r'C:\path\file.nbt', loc=(0, 0, 0), rot=(0, 0, 0),
    gpu=0, cull=0, merge=0, reload=False, name='', center=False, groups=1,
    repair_trapdoors=False)
# source: file path or Blocks (not filepath=)
# gpu=0 ISM instances, 1=PCG actor, 2=Niagara actor
# groups: PCG balances type counts; Niagara optimizes rendering cost
# GPU palettes cap at 256 types/actor; groups increases automatically with warn
# see structure.md for per-group texture naming/overwrite behavior
# cull=0 off, 1=per-type, 2=opaque + same-type transparent interior,
# 3=2+AABB sides&bottom (keep top); water keeps its same-fluid interior rule
# merge=0 off, 1=1D runs, 2=2D quads, 3=3D boxes (full cubes only; after cull)
# reload=True re-imports JSON meshes that already exist under /Game/mc/...
# name overrides the source name used for actor labels/folders and GPU textures
# center=False: files and Blocks both preserve grid coordinates
# center=True: anchor original grid bounds at their bottom-center before cull/merge
# Blocks also offers b.spawn(gpu=1, merge=3), returning the same Actor list
# repair_trapdoors=True opts into neighbour-based repair for faulty file exports
mineprep.import_block(path, asset_name='oak_stairs', reload=False)
mineprep.import_item(path)
mineprep.resolve_block_json_path('oak_stairs')  # models/block/*.json
mineprep.get_all_blocks()                      # sorted stems in models/block
mineprep.get_all_blocks(r'^(campfire|cobblestone)$')  # re.search; '' = all
```

`get_all_blocks` lists **model JSON stems**, not NBT. Vanilla cell names (`lilac` + `half=lower`, `oak_fence` + NESW) still go through `structure_parts` → stems like `lilac_bottom` / `oak_fence_post`. JSON exists ≠ it was placed.

NBT→mesh details (coords, stairs/fence multipart, uvlock): [structure.md](structure.md).
`blocks.bake(...)` creates one reusable StaticMesh without placing Actors;
see [baking options, cell-center pivot and asset reuse](structure.md#blocksbake-one-reusable-model).

Pure batch math is available offline as `mineprep.math_tools.boxes_to_packed(coords, sizes=1,
rot=0, origin=(0,0,0))`; editor alias: `mineprep.boxes_to_packed`. It returns a
float32 dict of instance **centers**, encoded rotation and local scale. The
fixed model pivot is MC `(8,8,8)`, not each model's actual bounds center.
See the [offline example](structure.md#offline-batch-math).

For procedural structures, use a supplied file or `Blocks` → `spawn_structure(source=...)`; do not assume a matching tree/house NBT is bundled. Terrain, biomes and buildings composed with terrain use [WorldGenerator](worldgenerator.md); its presets are not file sources for `spawn_structure`.

Example oak — two 5×5 canopy layers (corners off) plus two 5-leaf cross layers on top (`r=1` also skips corners). This is one composition example, not a required starting shape for other structures. Execute only when editor work is requested; otherwise provide the snippet (Output Log, console = **Python**):

```python
import mineprep

loc = (0, 0, 0)
gpu = 0  # 0=ISM, 1=PCG, 2=Niagara
h = 5

b = mineprep.Blocks(name='oak')
for y in range(h):
    b.add('oak_log', 0, y, 0, axis='y')
for y, r in ((h - 2, 2), (h - 1, 2), (h, 1), (h + 1, 1)):
    for x in range(-r, r + 1):
        for z in range(-r, r + 1):
            if x == 0 and z == 0 and y < h:
                continue
            if abs(x) == r and abs(z) == r:
                continue
            b.add('oak_leaves', x, y, z)
out = mineprep.spawn_structure(b, loc=loc, gpu=gpu)
print('ACTORS', len(out))  # actor count, not block count or proof all models imported
```

ISM-only alternative: `for mesh, transforms in b.types(): mineprep.spawn_blocks(mesh, transforms, loc=loc)`. GPU (`gpu=1|2`) must use `spawn_structure`, not `types()`.

Houses / wells can use `Blocks` + loops; choose geometry for the requested design. Oriented blocks below; roof example in [structure.md](structure.md). Use a visual reference if it helps resolve the design.

**Oriented blocks** (stairs, fence, pane, door, logs): vanilla properties on `Blocks.add`. Do not guess yaw. Logs and the other column blocks (`axis` / Bedrock `pillar_axis`) keep their end grain: `y` upright, `z` along UE Y, `x` along UE X. Standing signs, banners and heads use `rotation` 0–15 as a 22.5° yaw (0 faces south).

```python
b.add('oak_stairs', 0, 0, 0, facing='east', shape='straight', half='bottom')
b.add('oak_fence', 1, 0, 0)
b.connect()  # fences/panes/bars/walls, gate in_wall and stair corners
```

User-supplied `.nbt` → `spawn_structure(source=path)` (or `Blocks.from_file`).
For `b.bounds()`, `b.source_size`, `b.connect(families=..., positions=...)`, and in-place `b.rotate()` / `b.mirror()`, see [structure.md](structure.md).


## `merge_skm`

Exported as `mineprep.merge_skm` (implemented in `mineprep/mesh.py`).

```python
mineprep.merge_skm(root, save_path=None, name=None,
                   merge_mat=True, skm=True, sm=True, overwrite=False)
```

| Flag | Meaning |
|------|---------|
| `skm` / `sm` | Keep skeletal / static children (and root body when `skm`) |
| `skm=False, sm=True` | Items only on skeleton — still needs root SKM for bones |
| `overwrite=False` | Dest exists → `warn` + `None` |
| `overwrite=True` | Update existing SKM via `copy_mesh_to_skeletal_mesh` (no delete) |

Geometry Script traps (mat IDs, compact, vertex color, transforms): [pitfalls/mesh.md](pitfalls/mesh.md).

## Texture utilities (`mineprep/material_tools.py`)

### `tex_to_color` / `color_to_tex` / `ColorList`

`mineprep.tex_to_color(tex)` reads a `Texture2D` or `TextureRenderTarget2D` into a 2D `ColorList` (`[y][x]` of `LinearColor` in `0..1`). `mineprep.color_to_tex(colors, width=0)` converts a 1D or 2D color sequence into a transient nearest-filtered sRGB `Texture2D` (2D uses row length as width; 1D uses `width=` if given, else a square or single row).

Use `ColorList.from_rows(rows)` for a manually constructed 2D pixel table so 3- or 4-element grayscale rows are not treated as a single RGB/RGBA tuple:

```python
import mineprep

grid = mineprep.ColorList.from_rows([
    [0, 0, 0, 1],
    [1, 0, 0, 1],
])
grid[0, 1] = (0, 1, 0)  # RGB pixel
```

`ColorList` supports `List` indexing: `grid[y, x]`, slices, boolean masks, and UV float indices (`grid[:0.5, :]` top half, `grid[:, 0.5:]` right half; integer `-1` is the last item, while float `-1.0` wraps to `0.0`).

```python
grid = mineprep.tex_to_color(tex)  # ColorList of ColorList
grid[y, x] = (1, 0, 0)             # assign gray, RGB/RGBA tuple, Color, or LinearColor
grid[:, 0.5:] = (1, 0, 0)          # broadcast across a slice
tex = mineprep.color_to_tex(grid)
tex = mineprep.color_to_tex(flat, width=64)
```

### Source and data texture helpers

Run these on the editor game thread (`mineprep/material_tools.py`):

| Function | Purpose & return value | Scope / notes |
|----------|------------------------|---------------|
| `mineprep.tex_source_files(texture)` | Returns `tuple[Path, ...]` of absolute source file paths recorded on a `Texture2D` (`()` if none) | Keeps recorded paths even if the file is missing on disk |
| `mineprep.export_tex_cache(texture, path='')` | Exports a `Texture2D`'s source data to `.png` or `.exr` (default `<project>/cache/`) and returns its `Path` | Reuses the cached file when source data is unchanged; requires valid `TextureSource` (no virtual textures) |
| `mineprep.import_data_tex(path)` | Imports a `.png` or `.exr` file as a transient `Texture2D` | Configured as linear (`srgb=False`), `TF_NEAREST`, `TA_CLAMP`; caller must retain a strong reference |

### `register_biome_tex` / `clear_biome_tex`

- `mineprep.register_biome_tex(source) -> int`: looks up `source` (`unreal.Texture`) in `/Game/Mineprep/材质/Core/生物群系纹理集合` and returns its slot index. If absent, writes into the first `None` slot or appends to the end, then saves the asset. Returns `-1` on invalid input or missing collection.
- `mineprep.clear_biome_tex(target=None) -> bool`: cleans up the biome texture collection and saves if changed:
  - `None`: removes empty slots and duplicates (keeps first occurrence).
  - `int`: sets that slot index to `None` (`-1` = last slot) without shrinking.
  - `Texture`: sets all matching slots to `None`.
  - `True`: keeps only the first two slots (`False` is rejected).

## Localization

Localization is optional. For multilingual text, property translations, catalog
files and offline tools, read [localization.md](localization.md).

## Reload

Use after editing the `mineprep/` package or a `ReloadWithMineprep` mod.

```python
mineprep.reload()
```

- Updates the existing `mineprep` module object in place (console `mineprep.reload()` is enough) and re-registers mods with `ReloadWithMineprep=True`
- Prefer this over `importlib.reload(mineprep)` — duplicate `Layout`/`PropertyGroup` class objects cause `KeyError` / stale Props
- Mod submodule removal, re-registration and panel cleanup: [Reload workflow](mods.md#reload-workflow).
- `from mineprep import func` leaves a separate binding: re-import it after reload, or use `mineprep.func`. Assigning the return value to `mineprep` does not refresh that separate binding.
- MCP `run` keeps one namespace for the editor process. Re-import submodule aliases such as `from mineprep import widgets` after reload.
- Full reload clears the Props registry; `_unique_` does not preserve state or
  migrate objects/callbacks. Follow the panel cleanup rules linked above.
- Store Blueprint handshake state on `mcvars`, which survives full reload. The reloader preserves the existing `mineprep.widgets.WidgetsCache` dictionary and refreshes the public API on the original package object.

## Warn / errors

```python
mineprep.warn('simple message')
mineprep.warn(f'导入方块失败: {path}', exc)         # Exception → full traceback in log
mineprep.throw('fatal')                             # on-screen error, then raise
mineprep.panic('title', 'message', default=False)   # Yes → continue; No → throw
mineprep.dialog('title', 'message', default=True)   # Yes/No bool
```

- `panic(title, message='', *, default=False)` and `dialog(title, message='', *, default=True)` localize built-in titles/prompts.
- When `mcvars.PyUseDialogDefaults=True` (enabled automatically during synchronous MCP `mcptools.PythonTools.run` calls), both skip the modal window, log a warning, and use `default` (`panic` raises on `False`; `dialog` returns `default`). Native `unreal.EditorDialog` and file pickers remain interactive.

## File dialogs

`askopenfilename`, `askopenfilenames` (returns `tuple[str, ...]`, or `()` on cancel), `askdirectory`, and `asksaveasfilename` use localized default titles when `title=None`.

## Undo

`@mineprep.undo` / `undo('Transaction Name')` wraps editor transactions. Many handle mutators already use it.

## Delay / tick / thread

`delay`, `tick`, `asynctask`, `thread`, `asyncthread`, `until` live in `mineprep/parallel.py`. Choose a decorator and the game-thread rules: [parallel.md](parallel.md). `until` is the `yield from` wait inside `@asynctask`.

```python
@mineprep.delay(0.5)
def later():
    mineprep.prints('0.5s')

@mineprep.asynctask
def task():
    yield 0.5
    return 'done'
```

Do not call `unreal.*` or `mineprep.prints` from `@thread` / `@asyncthread` workers. Do not poll a `Future` with ticker `delay=0`.

## Minecraft material & scene preparation (`mineprep/prep.py`)

### Low-level material & texture helpers

- **`materials(mat).get(name)` / `.set(name, value)`**: reads/writes declared `scalar`, `vector` (accepts RGB/RGBA tuples or `LinearColor`), or `texture` parameters on `Material` (read-only default), `MIC`, and `MID`. Missing parameters return `None` on `get` and raise `ValueError` on `set`.
- **`apply_mc_material_defaults(material, texture_source)`**: applies MCprep desaturated tint, default emission (`0.1`), and `.png.mcmeta` vertical strip animation (`1` col, or `2` for water/lava flow) to declared `MIC`/`MID` parameters, resetting stale auto-values from previous textures. Apply explicit user overrides after this call.
- **`identify_mc_texture(target)`**: resolves a canonical ID (`'minecraft:block/stone'`) or `None` from a `MaterialInterface`, `Texture2D`, or path (`纹理贴图` → `Mineprep.TextureID` metadata → `tex_source_files` → MCprep name table).
- **`resolve_mc_texture(texture_id, resource_pack)`**: exact lookup returning `{'id', 'base', 'normal', 'specular', 'mcmeta'}` (`Path` or `None`; raises `FileNotFoundError` if `base` is missing).

```python
mat = unreal.load_asset('/Game/YourMaterial')
tex_id = mineprep.identify_mc_texture(mat)
files = mineprep.resolve_mc_texture(tex_id, 'E:/ResourcePacks/Example')
mineprep.apply_mc_material_defaults(mat, files['base'])
mineprep.materials(mat).set('发光亮度', 0.5)
```

### Component materials, resource packs, and scene preparation

All high-level prep calls share one active `AsyncTaskRunner` slot (concurrent calls log a warning and return the running job; cancel via `job.destroy()` or the editor task notification). `targets` accepts an `Actor`, `MeshComponent`, iterable, or handle (Actors expand to all `MeshComponent`s including `Body`/`Head` and `ISM`/`HISM`).

| Function | Signature & key options | Behavior & `job.result` |
|---|---|---|
| `prepare_materials` | `(targets, *, level=None, parameters=None, scope=None, effect=None, save=False)` | Binds persistent component-owned LabPBR `MID`s (`MID_<tex>_<slot>`) without mutating shared `MIC`/mesh assets. Ordinary `Material`/`MIC`/`MID` graphs auto-convert by extracting the first upstream `BaseColor` `Texture2D`, simple `Multiply` RGB/VertexColor factors, and scalar opacity. `level` (`1–4` or `None`) switches within the LabPBR family (1 basic, 2 anim, 3 enchant/wind, 4 parallax; `0` is invalid). `parameters` maps shader param names to values (`(r, g, b, a)` tuples may use `None` to keep individual channels). `result`: `{components, modified_slots, converted_slots, imported_assets, changed, skipped, component_changes, saved}`. |
| `replace_materials` | `(targets, resource_pack, *, level=None, parameters=None, scope=None)` | Resolves each slot's canonical texture ID in `resource_pack`, imports readable ID-based names into `<mesh_folder>/<pack_name>/`, and updates component `MID`s and `.mcmeta` animation. Vanilla blocks use `T_oak_planks`; other categories/namespaces retain their path, e.g. `T_entity_chest_normal`, `T_item_oak`, `T_example_block_stone`. Normal/specular append `_n`/`_s` and use linear RGBA BC7; missing auxiliaries bind LabPBR defaults. Slots with unknown IDs or missing base textures remain untouched. |
| `prepare_scene` | `(targets, *, collision=None, complex_collision=None, flat_shading=False, ray_tracing_wpo=True, level=None, parameters=None, scope=None, save=True)` | Deduplicates static meshes for `complex_collision` (`True`=`ComplexAsSimple`, `False`=`SimpleAndComplex`, `None`=keep; skipped if `collision=False`) and `flat_shading` (per-face normals + rebuilt tangents on single-LOD non-Nanite static meshes), updates component `collision` (`BlockAll`/`NoCollision`) and `ray_tracing_wpo`, then runs `prepare_materials`. `save=True` runs `save_dirty_packages(True, True)` on completion. `result`: `{meshes, components, materials, skipped, warnings, saved}`. |
| `prep_from_panel` | `(action='prepare', *, import_format=None)` | Snapshots the legacy panel and selected level Actors. Actions: `prepare/replace/scene`, effects `enchant/wind/translucent/emissive`, double-clicks `collision/complex_collision/flat_shading/interpolate`, or `import_world`. Ordinary actions require viewport selection mode. `import_world` ignores selection-mode/category toggles and the quality slider: static normal slots, level 1, format `1` (jmc2obj) forces flat shading; other formats use the checkbox. Collision/complexity and checked parameter rows still apply; import preparation saves all dirty content on success. |

- **`scope`**: `None` (all slots), or any combination of `'static'` (`StaticMeshComponent` normal slots), `'skeletal'` (`SkeletalMeshComponent` normal slots), and `'overlay'` (global and per-slot overlays on all mesh components).
- **Conversion source**: an instance's `纹理贴图` parameter bound to a Texture2D takes priority, preserving explicit overrides without inspecting the shader graph. Otherwise extraction follows Texture Samples upstream of BaseColor; it does not expand material functions or inspect Front Material. `no_base_texture` means neither route found a usable texture. Auto conversion uses LabPBR templates; use `keep` to preserve a custom shader.
- **Material policy**: `Mineprep.MaterialPolicy` metadata accepts `auto`, `skip`, or `keep`. Walk from the bound material up its parent chain: each level checks metadata first, then legacy `-` (skip) / `+` (keep; ignores `◉`) name prefixes. The nearest declaration wins; no declaration means auto. Explicit auto overrides that level's prefix and ancestors; removing the tag restores prefix/parent lookup. Invalid nonempty values raise.
- `skip` blocks that material's preparation, effects, replacement, and texture collection through the material. Direct texture selection is not locked. `keep` uses the original Material/MIC shader, reuses component MIDs, ignores requested levels, preserves existing values without MC default resets, and writes only declared parameters. Unsupported effects (including translucency on opaque shaders) skip the slot; replacement requires the existing MC texture parameter convention. Collision/normals still run. Material `changed/skipped` records include `material_policy/policy_source/policy_origin`.
- **Saving/cancellation**: `save=True` saves **all loaded dirty assets and maps, including unrelated edits**. Replacement overwrites and immediately saves same-name textures but does not save maps. Cancellation stops subsequent steps and keeps completed changes; it does not roll back already saved textures. Shared mesh normals/collision affect all mesh references; ISM changes apply to the whole component.
- **`effect` modes** (silent, `save=False` by default):
  - `'enchant'`: raises level to `>=3`; `'disenchant'` keeps level and zeroes `附魔颜色` Alpha.
  - `'wind'`: raises level to `>=3` and enables ray-tracing WPO on processed static components.
  - `'translucent'`: switches to single-sided translucent template and sets `不透明R~G+B*A` to `(0, 1, B, A)`.
  - `'emissive'`: enables `emissive_light_source` on processed components.
  - `'interpolate'`: raises level to `>=2`; pass `parameters={'动画速度/步长/列数/渐变': (None, None, None, 1)}` to enable interpolation. Only the panel action reads the checkbox automatically.

```python
import mineprep

targets = mineprep.selected()
job = mineprep.prepare_materials(targets, level=2, parameters={
    '金属/高光/粗糙/孔隙率': (None, None, 0.7, None),
})
# In a later call after completion:
job = mineprep.replace_materials(targets, 'E:/ResourcePacks/Example')
# In another call, after replacement completes:
job = mineprep.prepare_scene(targets, collision=True, flat_shading=True, level=2)
```

### Content Browser assets

- **`prepare_assets(assets, *, action='sharpen', resource_pack=None, save=True)`**: accepts explicit assets/iterables/handles without reading UI. `sharpen` deduplicates project Texture2Ds used by selected textures, Material/MICs, static/skeletal meshes (including slot overlays), and only changes filtering to nearest. Engine/runtime textures are skipped. `replace_textures` updates selected project MICs declaring the MC base/normal/specular texture parameters in place; `resource_pack` is required. Parent, sidedness and non-texture overrides stay unchanged; animation layout follows the new source. Missing base/unknown IDs leave the MIC untouched; missing auxiliaries use defaults. Textures go into `<MIC_folder>/<pack_name>/` with existing readable names and overwrite behavior.
- **`prep_from_browser(action='sharpen', *, resource_pack=None, save=True)`**: snapshots selected assets once; no folder recursion or scene selection. With `replace_textures` and no path, asks for a resource pack; cancelling returns `None` without changing settings. A confirmed path updates the remembered pack path, not the panel's processing-mode toggles.
- Both return the shared mutually exclusive `AsyncTaskRunner`, use cancellable notifications and short transactions. `result` contains `changed/skipped/imported_assets/saved`. Default `save=True` saves **all dirty assets and maps, including unrelated edits**. Cancelled/failed tasks skip the final save; already imported textures remain saved. `save=False` disables only the final full save.
- Asset preparation skips `/Game/Mineprep/材质/Core/` recursively, including core materials/textures encountered through mesh/material references; `skipped[].reason` is `protected_core_asset`. Core templates/default textures remain readable for ordinary component preparation and replacement bindings. The full-save policy is unchanged.
- Selection and material scope: [scene and asset preparation](../../../docs/scene-preparation.md).

```python
job = mineprep.prepare_assets([unreal.load_asset('/Game/YourTexture')], save=False)
# Run the next operation only after the previous job finishes:
job = mineprep.prep_from_browser('replace_textures')
```

## Live editor (MCP / Remote Execution)

Authoring never requires a live connection for Q&A. Arbitrary in-editor Python: MCP `mcptools.PythonTools.run` ([remote.md](remote.md)). Viewport capture: [remote.md](remote.md) § screenshot. Open Mod / `ui` tabs: [remote.md](remote.md) § panel.
