# Inspect the editor and adjust lighting

## First connection

Call the MCP tool `mcptools.PythonTools.inspect_all` with `{}` or use the same API in UE Python:

```python
import mineprep as mp

info = mp.inspect_all()
print(mp.API_VERSION, info['project']['file'], info['scene']['world'])
print(info['lighting'], info['warnings'])
```

Verify the project, map, PIE state and dirty packages before changing a scene. Summary mode reports project paths, engine version, editor Actor and selection counts, dirty counts, MC sky count, post-process volume counts and an estimate of auto exposure. It skips the per-Actor light component scan. A scene with the standard UE sky can have zero MC skies.

Both detail levels include `project.blender_path` only when `mp.config['Settings']['blender_path']` points to an existing file. Use `info['project'].get('blender_path')`. Inspection never launches Blender, changes the setting or tests a Blender MCP connection.

`project.substrate` reads the configured GBuffer mode from `r.Substrate` and `r.Substrate.ProjectGBufferFormat`. Values are `Adaptive`, `Blendable`, `Disabled` or `None` if unknown. A target platform can fall back to Blendable. Check this before tuning [SSS](api.md#material--scene-preparation-minepreppreppy). Blendable does not preserve SSS Phase Anisotropy.

For lighting work, request the verbose report **before adding a light**:

```python
info = mp.inspect_all('verbose')  # MCP arguments {"detail":"verbose"}
print(info['viewport'], info['sequencer'], info['warnings'])
print(info['lighting']['counts'], info['lighting']['directional_lights'])
project_only = mp.inspect_all(sections='project')
light_check = mp.inspect_all('verbose', sections=('lighting',))
all_lights = mp.lighting.inspect()  # full lists, for local filtering
```

The Python `sections` filter accepts project, scene, viewport, sequencer and lighting. Summary selects project, scene and lighting by default. Verbose selects all five, with up to eight examples per category. Check counts and optional `warning_count` for omitted entries. Full lighting inspection returns its own `warnings` and includes component paths. For large scenes, filter that result in Python before sending it over MCP. Actor counts follow EditorActorSubsystem and exclude editor-internal/transient objects. Only loaded scene content is inspected.

## Read the report

- `auto_exposure` is an estimate from project defaults, enabled volumes and the piloted camera. A manual mode or locked brightness range disables adaptation. Unknown local blends, partial weights or tied priorities can yield `None`. Inspect volume rows and their override fields for details. Component post-processing, camera cuts, console or viewport overrides and final blended pixels still need visual confirmation.
- A single MC天空 actor normally contains Sun, Moon and SkyLight. Look at component owners, visibility, intensity and `priority`. Visible, positive-intensity directional lights tied at the **highest** ForwardShadingPriority can compete for translucent, water and fog lighting. Lower-priority ties are fine. Atmosphere light indices are a separate setting.
- For MC天空, `mc_skies` reports the configured cloud mode. `clouds` lists all three cloud components, including hidden ones. Check `visible` to see which one is enabled.
- Reuse the existing sun. Change angle or direction before raising global intensity. To reveal a shaded face or a recessed counter, test a local rect light. In a native UE environment, target the existing Actors and components explicitly.
- Compare from a fixed camera and FOV, holding exposure constant. Give sky capture and GI time to settle across frames. Capture both a clean view and `capture_viewport(show_ui=True)` to check on-screen renderer warnings.
- `counts.local_lights_active` counts visible, world-affecting candidates with positive intensity (any EV value). Verbose samples prefer these lights and still count every light. For the full list call `mp.lighting.inspect()`. Check `directors` for cached volume references and preset choices, `defaults` for current editor CVars, and `volumes` for explicit overrides. MRQ can have different settings and history.

## Diagnose a shot

Start with the shot’s brightest surface, the main shadow direction and a patch of detail you want to keep in shadow. Preserve existing exposure for the first image. Lock it for comparisons. Try sun angle and bounce before adding fill. Keep the shadow under a roof if the subject already reads. See [street, interior and enclosed-set examples](../../../docs/lighting-recipes.md).

```python
report = mp.lighting.inspect(target='Alex', sequence=True, hidden_gi=True)
checks = report['diagnostics']
near = [r for r in checks['local_lights'] if r['editor_visible'] and r['excluded'] is None]
print(near[:6], checks['sequence'], checks['hidden_gi'][:3])
```

These optional arguments add independent entries under `diagnostics`. Return just the relevant rows from MCP. The full base report still describes the editor world. Initial `inspect_all()` stays compact.

- `target` accepts a world point in cm, an exact label, an Actor or a scene component. Actors use the center of visible mesh bounds, falling back to the pivot. For a large merged set, pass a specific point. `excluded` can be `off`, `out_of_range`, `behind_rect`, `outside_cone` or `None`. This checks potential direct lighting at one point. Occlusion, indirect bounce, channels and actual pixel contribution need separate verification.
- `editor_visible` and `hidden_in_game` are reported separately. The base light rows distinguish Actor and component game hiding, indirect intensity, volumetric scattering and shadow settings. Match rows by component path. A positive intensity alone does not prove a light is active in a cut.
- `sequence=True` reports tracks from the focused sequence or `None` if closed. An explicit LevelSequence asset or sequencer handle works without opening it. Check `sequence['tracks']` for lights, MC sky, post process and camera post-process tracks. `active_sections` counts enabled sections across the track. This does not evaluate keys, resolve final visibility, descend into subsequences or move the playhead.
- `hidden_gi=True` scans loaded mesh components for hidden indirect-lighting candidates. Check material emission separately. Invisible collision helpers can have the same flags. Transient actors outside EditorActorSubsystem are excluded.

## New maps

`mp.new_map('Shots/Forest', sky='mc', post_process=True, preview=True)` reports a unique target under `/Game`, current map, requested options and blockers. It does not reserve the name. Simple names, relative folders and full `/Game/...` package paths work. Omit extensions. With no options, the request is for a blank map. Choose `sky=None` or `'mc'`, `post_process=False` or `True`, and optionally `auto_exposure=True` with a volume.

**Removing preview switches the shared editor to a newly saved map.** Coordinate with the user and other agents first. Check pending tasks. The API refuses dirty maps, dirty external level packages, an open sequence, PIE or active MRQ. It never saves the outgoing map. Use the returned `path`. A failure after switching may leave the new map on disk. Wait for widget initialization and re-check `mp.inspect_all()`. The no-volume option requires the [widget integration](../../../docs/scene-initialization.md) if the Mineprep panel auto-creates volumes.

With the updated widget and director Blueprints, the director instance saves its automatic volume creation flag per map. A map created with `post_process=False` stays without a volume when reopened. Deleting a volume alone leaves the flag unchanged.

## Native sky and fog

```python
env = mp.lighting.environment()
if env.mode == 'native':
    if env.sun:
        env.aim_sun(azimuth=-40, elevation=33)
        env.sun.configure(temperature=5600, angle=1.5)
    if env.skylight:
        env.skylight.intensity = 2.4
    if env.fog:
        env.fog.configure(density=.008, height_falloff=.22, color=(.23, .40, .67), volumetric=False)
    if env.atmosphere:
        env.atmosphere.sky_luminance_factor = (1.8, 2.3, 2.9)
```

This is a daylight example. Try changing only `sky_luminance_factor` first if the sky is dark but white surfaces are already bright. `aim_sun` specifies the sun's position in degrees, with world azimuth 0 along +X and 90 along +Y. For a shot-relative angle pass `target=(x, y, z)` or a target Actor. The active viewport supplies the viewpoint unless `camera` is given. Positive relative azimuth moves to camera right.

The snapshot's `mode` is `none`, `native`, `mc`, or `mixed`. Native slots refer to standalone Actors and may be absent. The sun lookup prefers atmosphere index 0, then a unique non-atmosphere directional light. Multiple candidates raise on access. Native fog also supports `start_distance` (cm), `volumetric_end` (UE Volumetric Fog Distance in cm from the volumetric start) and `volumetric_anisotropy`. Use `env.cloud.visible` for a standalone VolumetricCloud and `env.mc.cloud_mode` for MC clouds.

Returning `mp.lighting.environment()` directly from MCP PythonTools.run gives a compact object with mode, mc, sun, skylight, fog, atmosphere and cloud. Each populated slot describes its handle and Actor. Ambiguous native slots report an error. For actual component values, use `mp.lighting.inspect()`.

With MC天空, use `env.mc.configure(hour=8, sun_yaw=158)` for a local root yaw. For an absolute solar azimuth set the hour, wait for DaySequence evaluation, then use `env.aim_sun(azimuth=142)`. This turns only SunRoot's local Z and returns the sky handle. Height follows the hour. A native sun keeps its pitch when elevation is omitted. Mixed setups need an explicit target light or sky handle. Re-query after changing the environment.

## Lighting presets

`mp.lighting.presets()` lists names registered by enabled mods. [StylizedShading](../mods/StylizedShading/README.md) provides eight MC looks and saved `user/…` snapshots. Built-ins need a single MC sky. Snapshots support MC, native sky or post only.

```python
from mods.StylizedShading import api

doc = api.capture()  # JSON-compatible values, no rendering
print(doc['mode'], list(doc['components']), len(doc['post']))
print(api.apply_snapshot(doc, preview=True))
```

Save with `api.save_json(path, doc)`, read with `api.load_json(path)` and apply explicitly with `api.apply_snapshot(doc)`. Capture includes MC SunRoot yaw, selected component properties and portable post overrides. Choose `mode='post'` for grading across sky types, `exposure=False` to omit auto exposure fields or `post=False` for sky only. In mixed scenes specify the same `mode='mc'` or `mode='native'` at capture and apply. Use `volume=label_or_actor` to override automatic tagged or sole volume selection. Review `missing_components` and `post_skipped`. Camera settings, asset references, local lights and post materials are outside the snapshot.

For built-in MC looks:

```python
import mineprep as mp

if 'sunset' in mp.lighting.presets():
    plan = mp.lighting.preset('sunset', strength=.85, preview=True)
    print(plan['changes'], plan['enable_overrides'], plan['post_skipped'])
```

Omit `preview=True` to apply. Start at `strength=1`. Compare .6 and 1.2 at the same camera and exposure. Strength scales haze, scattering, bounce and grading while keeping the preset hour. It ranges from 0 (subdued) to 1.5. The preset leaves SunRoot yaw, local lights, materials, Filmic tone curve and exposure alone. Optional `fixed_exposure=.4` requires a volume and sets manual exposure with +0.4 compensation. Aim the sun separately after the hour settles. Use gaps between branches for `sunset` and a window frame casting shadows across the floor for `window`.

To return to the managed values and override flags before the first change, run `from mods.StylizedShading import api` and `api.restore()` in the same session with the same targets. Save a reusable look with `api.save_preset('Courtyard')`. Material preparation is separate and survives lighting restore.

## Light a subject

For a shaded character in an already lit scene, start with one soft fill. Use the exact Actor label in your scene.

```python
import mineprep as mp

print(mp.light_subject('Alex', preview=True))  # placement and create/update action, no edits
fill = mp.light_subject('Alex')
fill.intensity *= 0.8                         # fine-tune without moving it
```

`light_subject(subject, role='fill', *, name=None, camera=None, size=None, offset=(0, 0, 0), focus=None, strength=None, azimuth=None, elevation=None, distance=None, preview=False, **params)` places one movable rectangular light aimed at the subject. It returns the same kind of handle as `spawn_light('rect', ...)`. Choose the role per call. Check the image before adding a second light.

For a face, try `mp.light_subject('Alex', focus='head', offset=(0, 0, 25), strength=.75, preview=True)`. The head pivot can be at the neck. Adjust the world-space offset in cm for the pose and scale. Focus accepts a bone/socket name or world coordinates. Missing or conflicting sockets raise before placement. Specify a mesh component to disambiguate. Use `strength` to scale the reference intensity or `intensity` for absolute cd.

| Role | Starting position | Reference intensity at 380 cm |
| --- | --- | --- |
| `fill` | Front left, −30° azimuth, 25° up | 12 cd |
| `key` | Front right, +45°, 35° up | 32 cd |
| `rim` | Back left, −135°, 30° up | 22 cd |

The active viewport supplies the camera position. Pass a camera Actor, exact label, component, handle or world position to use a fixed viewpoint. Zero azimuth faces the camera, positive angles move to camera right, and elevation is measured from the horizontal. The calculation uses world up and ignores camera roll. For an overhead shot supply a reference position horizontally offset from the subject.

For Actor labels, Actors or handles, the target is the center of the visible meshes' combined world bounds. A component uses its own bounds. Size defaults to the longest full dimension. All distances and the world-space target offset are in cm. If a single mesh contains a whole set, supply a point, a stable name and a size instead. The following example lights one fox in a merged tea shop scene.

```python
fox = mp.light_subject((0, 160, 160), name='Fox fill', size=200,
                       intensity=20, color=(1, .57, .28))
```

- Repeating a call with the same subject, role and optional name repositions the tagged lamp. For points the name and role identify the lamp, so its target can move. An unrelated lamp with the same label is protected. Use different names for separate setups. Each placement is one undo step.
- Placement is a snapshot. Re-run after moving the camera or subject. Each call recomputes position, direction, width, height, intensity and attenuation radius. Pass any editable rect fields below to override these defaults. Other properties such as tint are preserved on updates unless supplied. Use the returned handle's `configure()` to adjust only specific values.
- The default distance is 1.9 times the size and the reference intensity scales with squared distance. These are starting points. Preview the scale, check for intervening geometry, then compare fixed-exposure screenshots. The helper does not adjust exposure, the sun or the sky.

## Light a street or long counter

```python
strip = dict(start=(-2460, 450, 685), end=(-1030, 450, 685), name='Bridge strip',
             intensity=180, height=104, color=(1, .54, .25), indirect=2,
             scattering=0, attenuation_radius=1220)
print(mp.light_strip(**strip, preview=True))
# After checking the location and existing lights
lamp = mp.light_strip(**strip)
```

`mp.light_strip(start, end, *, intensity, name='Mineprep_Strip', height=10, attenuation_radius=None, preview=False, **params)` places one movable rect. Endpoints are the ends of the **emitter**, in world cm. The center and width follow the segment. Height is the short side in cm. The lamp faces down, tilted perpendicular to a slope. Vertical and zero-length segments need a different orientation. Use `spawn_light` for a wall wash.

Intensity is in cd. The initial radius is 1.25 times length unless supplied. Set it beyond the distance to the farthest intended receiver and greater than half the strip length. Use a distinct name per strip. Repeating a name updates only its tagged light, reapplying geometry, radius and intensity. A preview returns the action and world direction without edits. Check both ends and the center of the road. If the roof brightens before the actor's face, move the strip or add a small targeted fill.

## Place and adjust lights

Start with `mp.inspect_all('verbose')`. For a native UE sky, wrap the existing DirectionalLight and SkyLight by their exact Actor labels. Use `mp.sky()` for the components owned by MC天空. Fix the exposure and the direction of the main shadow before adding local lights.

```python
import mineprep as mp

sun = mp.light('DirectionalLight')
if sun is not None and sun.kind == 'directional':
    print(sun.intensity, sun.units, sun.priority)
    sun.angle = 1.75  # soften the shadow edge
```

Use a **rect** to lift a shaded face or shop window, a **point** beside a lantern, or a **spot** for a narrow pool of light. This example uses the tea shop's centimeter coordinates. Replace both positions for other scenes.

```python
fill = mp.light('Portrait fill')
if fill is None:
    fill = mp.spawn_light(
        'rect', 'Portrait fill', location=(-112, 486, 324), aim_at=(0, 160, 160),
        intensity=20, color=(1, .57, .28), width=222, height=182, attenuation_radius=480,
    )
print(fill.kind, fill.intensity, fill.units)
if fill.kind == 'rect' and fill.units == 'candelas':
    fill.configure(intensity=16, width=200, height=150)
    fill.lookat((0, 160, 160))
```

- `mp.light(target)` accepts an exact label, a raw standalone light Actor, or an Actor handle. A missing label returns `None`. Ambiguous labels and unsupported Actors raise. Labels in inspection can also belong to a Blueprint containing several light components. Inspect the component path before editing those directly.
- `mp.spawn_light(kind, name, *, location, intensity, aim_at=None, rotation=None, units='candelas', **params)` creates a movable local light. An existing label is rejected. Supply a world position in cm. Rect and spot accept an `aim_at` world tuple, Vector, Actor or component, or a world `unreal.Rotator(pitch=..., yaw=..., roll=...)`. Re-aim later with `.lookat()`. Directional and sky lights are edit-only here.
- Read `kind` and `units` before comparing strengths. Local creation accepts `candelas` or `lumens`. Existing lights retain their UE units. Directional intensity is in lux, SkyLight intensity is a multiplier. Color uses linear RGB/RGBA in [0, 1]. UE stores an 8-bit sRGB tint, so readback can differ slightly.
- Set individual properties or batch edits with `configure(...)`. Each operation is undoable. As with other Actor handles, raw `.get()` and `.set()` operate on the Actor. Use `fill.target.light_component` for native component properties.

| Applies to | Editable fields |
| --- | --- |
| All five kinds | `visible`, `intensity`, `color`, `cast_shadows`, `indirect`, `scattering` |
| All except sky | `temperature` (K, enables temperature unless explicitly disabled), `use_temperature`, `specular_scale` (0–1), `allow_mega_lights`, `shadow_method` (MegaLights only, `default`, `ray_tracing`, `virtual_shadow_map`), `ray_traced_shadows` (regular path, `use_project_setting`, `enabled`, `disabled`) |
| Local lights | `attenuation_radius` in cm |
| rect | `width`, `height`, `barn_door_length` in cm, `barn_door_angle` in degrees |
| point and spot | `source_radius`, `source_length` in cm |
| spot | `inner_cone`, `outer_cone` in degrees, 0 ≤ inner < outer ≤ 88.9 |
| directional | `angle` (source diameter in degrees), `priority` (ForwardShadingPriority) |

If the background gets too bright, reduce the attenuation radius or move the lamp closer to the subject. Adjust width and height for shadow softness. Check how much the fill affects nearby surfaces before increasing intensity. `lighting.local_lights` in the verbose report includes placement, tint, size and cone angles for the sampled lamps.

## Check lanterns, torches and other fixtures

```python
report = mp.lighting.check_placement('Bridge lamp', margin=5, aim_at=(0, 250, 340))
print(report['risk'], report['hits'], report['candidates'])
```

Pass a local light, handle or exact label. Optionally pass `fixture=actor`, a component, or `fixture=(ism_component, instance_index)`. This read-only check tests the emitting shape against nearby visible static mesh bounds, including individual ISM/HISM instances. It ignores skeletal geometry. Oblique rectangles and line sources use conservative projections. A hit is a risk, not proof of ray-traced occlusion. Up to eight rows identify components, instance indices and shared shadow scope.

Risk is `inside` for a center in the box, `overlap` for source contact, `near` inside the desired margin, `clear` outside it or `no_match` for an empty search. Candidate world positions and offsets in cm are estimates along six world axes, filtered against nearby boxes. Optional `aim_at` adds a Visibility trace to the target point for each candidate. A hit on the target itself may count as blocked. Check the resulting shot. No light or shadow setting is changed. Avoid disabling shadows on a whole instance batch to fix a single lamp.

Candidates must clear the fixture and shadow casters. `soft_hits` counts nearby non-shadow-casting decorations within the margin. Fewer such contacts are preferred among equally unobstructed choices. Keep shadows on lanterns, torches and plants. Move the source clear of the mesh or adjust source radius first.

## Sky and post-process handles

`mp.sky()` looks up the loaded MC天空 Blueprint class and its subclasses. `mp.post_process()` uses the Actor Tag `Mineprep后期处理体积`. Both return `None` if absent and raise `ValueError` for multiple matches. Neither creates anything. Pass a raw Actor or actor handle to disambiguate. `mp.post_process(existing_volume)` also accepts an ordinary PostProcessVolume without changing its tag.

Use `mp.sky(create=True)` to reuse or spawn MC天空 in an empty environment. It does not delete native sky Actors. Explicit writes to `hour` also update the Blueprint restart cache to keep a deliberate 06:00. Check the direction and shadow flags after DaySequence settles.

Use `mp.post_process('LightLab2_PP')` for an exact label. `mp.post_process(create=True)` reuses the tagged volume or creates an unbound tagged volume only when there are no volumes. If only ordinary volumes exist, choose one explicitly. Creation applies the Mineprep defaults at priority 9 with manual exposure, physical exposure off and bias 0. Pass `auto_exposure=True` for histogram and bias +1. Both leave Filmic tone mapping inherited. Existing volumes retain their settings. Use `post.configure(...)` to change them. On a tagged volume, the director may write GI settings on quality changes.

```python
sky = mp.sky()
if sky is not None:
    print(sky.hour, sky.sun_yaw, sky.cloud_mode)
    sky.sun_angle = 1.75
    sky.configure(hour=8, sun_yaw=158, cloud_mode=1,
                  sun_intensity=6.8, skylight_intensity=3.25,
                  fog_density=0.022, fog_color=(0.055, 0.27, 1.12))

post = mp.post_process()
if post is not None:
    post.configure(exposure_mode='manual', physical_exposure=False, exposure_bias=-0.1)
    print(post.is_overridden('exposure_bias'))
    post.bloom_intensity = 0.5
    post.clear_override('bloom_intensity')  # keep the stored value
```

These are starting values for a small set with 100 cm blocks. Check the camera and existing exposure before reusing them. Each assignment or `configure` call is one undo transaction. Batch related edits with `configure` to merge vector components and send Blueprint inputs together. Invalid field names raise `AttributeError`. Both handles inherit `mp.actor`. Reacquire them after a map change, object replacement or reload.

Use `hour` to control elevation and `sun_yaw` to turn the shared SunRoot around its local Z axis. This preserves the root's X/Y rotation and the Actor transform. Both Sun and Moon follow the root. Read their individual world angles from `directional_lights` when aiming shadows. The Blueprint uses the horizon threshold to switch shadow casting. A light below the horizon can still report `visible=True`. Recheck `cast_shadows` and warnings on a later frame after changing time.

| Sky fields | Meaning |
| --- | --- |
| `hour`, `day` | Local hour in [0, 24), integer day. Use the Blueprint's total-time path for Sequencer animation. |
| `sun_yaw` | Absolute SunRoot relative yaw, in degrees |
| `cloud_mode` | Integer 0 off, 1 方块云, 2 方块体积云, 3 体积云 (VolumetricCloud) |
| `sun_moon_size`, `horizon_threshold` | 方块日月大小 and 日月落山隐藏高度 (compared with forward Z) |
| `sun_intensity`, `moon_intensity`, `skylight_intensity` | Sun and moon in lux, sky multiplier |
| `sun_angle`, `moon_angle` | Angular diameters in degrees |
| `sun_indirect`, `moon_indirect`, `skylight_indirect` | Indirect lighting multipliers |
| `sun_scattering`, `moon_scattering`, `skylight_scattering` | Volumetric scattering multipliers |
| `sun_bloom`, `moon_bloom` | Linear RGB with brightness in alpha. Supply all four values to control brightness. |
| `fog_density`, `fog_height_falloff`, `fog_color` | Exponential height fog. Use a LinearColor or linear RGB/RGBA tuple. Color reads give a copy. |
| `volumetric_fog_start`, `volumetric_fog_end`, `volumetric_fog_fade` | 体积雾开始/结束/淡入距离 in cm |
| `volumetric_fog_anisotropy`, `fog_screen_space_scattering` | Scattering distribution and the Blueprint's screen-space scattering switch (bool) |
| `volumetric_fog_albedo`, `shaft_occlusion`, `holdout` | Fog RGBA bytes (0–255), four sun/moon occlusion and transition values, and the Blueprint holdout switch |

Sky writes target the Blueprint inputs except for `sun_yaw`, which edits SunRoot directly. Construction reapplies the sky parameters. Write exposed Blueprint inputs first, then component-only settings. On a later frame, compare `sky.sun_intensity` with `sky.comp('Sun').get('intensity')` and inspect verbose warnings.

| PostProcess fields | Meaning |
| --- | --- |
| `exposure_mode`, `physical_exposure`, `exposure_bias` | manual/basic/histogram, physical camera switch, compensation |
| `lumen_ray_lighting` | `default`, `surface_cache`, `hit_lighting_for_reflections`, `hit_lighting`. New scripted and widget volumes use full `hit_lighting` for GI and reflections. This can increase GPU cost. Check hardware ray tracing, scalability and director overrides. |
| `min_ev100`, `max_ev100` | Brightness bounds, in EV100 with this project's extended luminance range |
| `highlight_contrast`, `shadow_contrast` | Local exposure contrast scales |
| `bloom_intensity`, `bloom_threshold`, `vignette_intensity`, `motion_blur_amount`, `sharpen`, `tone_curve_amount` | Individual post-process settings |
| `mega_lights`, `mega_lights_front_layer_translucency` | Boolean overrides. Use `clear_override('mega_lights')` to inherit again. Check project support, scalability, tracing, per-light flags and renderer warnings. |
| `expand_gamut`, `blue_correction` | Scalar color controls |
| `saturation`, `contrast`, `shadow_gain`, `midtone_gain`, `highlight_gain` | Accept scalar or RGB (preserve W), or explicit XYZW. Reads return four values. |
| `lumen_diffuse_boost` | Lumen diffuse color boost. Start at 1 and check colored bounce on neutral surfaces as you raise it. |
| `lumen_skylight_leaking`, `lumen_skylight_leaking_tint`, `ao_intensity`, `ao_radius` | Stored GI and AO controls. Verify their contribution in the chosen render path. |

PostProcess reads give the volume's stored values. Writes enable the corresponding override and preserve other settings and Blendables. Use `clear_override(*names)` to relinquish control. A higher priority volume can still override this volume. The short field names apply to Python properties and `configure` only. Raw `get`, `set` and keyframe operations expect actual UE property names.

Verbose volume rows include explicit Lumen mode and bloom threshold overrides and any weighted Blendables. Setting `post.lumen_ray_lighting = 'default'` explicitly selects project default. Use `post.clear_override('lumen_ray_lighting')` to allow lower layers to contribute. Changing the Lumen mode does not enable hardware ray tracing. Check the result after director quality changes.
