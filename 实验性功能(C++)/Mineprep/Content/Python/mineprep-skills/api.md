# Mineprep API reference

Facade: `Plugins/Mineprep/Content/Python/mineprep/__init__.py`.
Prefer `mineprep.*`; use `obj.help()` / `mineprep.help()` for on-screen tips, and the [UE5 Python API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/) for unwrapped `unreal.*` calls.

```python
import mineprep
# After editing mineprep/ or a ReloadWithMineprep mod:
# mineprep.reload()
```

The public API version is the string `mineprep.API_VERSION` (currently `"3.0"`). It is independent of engine and mod versions.
Outside Unreal, public modules substitute `mineprep.utils.Lazy` for `unreal` so pure-Python helpers and tests can import offline.

## Quick map

| Area | API / Reference |
|------|-----------------|
| Help | `mineprep.help()`, handle `.help()` |
| Inspection, maps and lighting | [lighting.md](lighting.md) covers `inspect_all()`, `new_map()`, `lighting.inspect()`, `lighting.environment()`, `lighting.check_placement()`, `light_subject()`, `light_strip()`, `light()`, `spawn_light()`, `sky()`, `post_process()` |
| World | `actor` / `actors`, `selected`, `camera`, `spawn_camera`, `component` / `components`, `materials`, `.lookat` / `.lookat_rotation` |
| Sequencer & Rigs | [sequencer.md](sequencer.md): `new_sequence`, `sequencer`, `actor(...).play_anim`, `keyframe`, `keyframes`, `orbit`, `spline`, `Rig`, `add_ik_rig`, `add_face_rig`, `add_physics_rig`, `bake_*` |
| Rendering | `mods.RenderPanel.ops.render_preset(...)` — [Rendering](#rendering-renderpanel) |
| Plugin UI | `panel`, `toolbar`, `hotkey` |
| Editor UI & Mods | [ui.md](ui.md) (`Layout`, `ui`, `PropertyGroup`), [mods.md](mods.md) (`Mod`, `mods`) |
| Localization | [localization.md](localization.md): `i18n`, `I18N`, `join_text`, `collect_i18n`, `check_i18n` |
| Spawn & Structures | `spawn_block/item/mob/preset`, `attach`, `spawn_blocks`, `spawn_structure`, `Blocks`, `structure_parts`, `get_all_blocks` ([structure.md](structure.md)), `mods.VanillaMobLoader.api.spawn` |
| Modelling & Mesh | `LowPolyModel`, `SkeletalModel` ([modelling.md](modelling.md)), `merge_skm`, `Blocks.bake` |
| Facial | `mineprep.mob.face` (`FACE_CURVES`, `describe_actor_capabilities`, `supported_face_curves`, `upgrade_face_glb`, `create_face2d_material`, `create_face3d_material`) |
| Assets & Config | `uasset`, `uclass`, `construct`, `copy`, `config`, `paths` |
| Material parameter collections | `mpc()` (animation), `mpc('color')`, `mpc('global')`, `mpc('blur')` or pass an asset/path |
| Blueprint libs | `BPLib`, `EditorBPLib`, `BPLibCaller` — call Blueprint function libraries (not `unreal.mineprep`) |
| Utils | `prints`, `warn`, `throw`, `panic`, `dialog`, `undo`, `world`, `cast`, `enum`, `startfile`, `set_actor_label`, `select_actors`, `show_editor_task`, file dialogs, `send2trash`, `screenshot` |
| Mouse state | `left_mouse_down()`, `middle_mouse_down()`, `right_mouse_down()` → `bool` or `None` ([ui.md](ui.md#border--mouse)) |
| Parallel | [parallel.md](parallel.md): `delay`, `retriggerable_delay`, `tick`, `asynctask`, `thread`, `asyncthread`, `until` |
| Prep & Textures | `create_inline_material`, `prepare_materials`, `replace_materials`, `prepare_scene`, `prep_from_panel`, `prepare_assets`, `prep_from_browser`, `prep_texture`, `apply_mc_material_defaults`, `identify_mc_texture`, `resolve_mc_texture`, `update_texture`, `tex_to_array`, `tex_to_color`, `color_to_tex`, `ColorList`, `tex_source_files`, `export_tex_cache`, `import_data_tex`, `register_biome_tex`, `clear_biome_tex` |
| Optional C++ | `unreal.mineprep.*` — [cpp.md](cpp.md) |

## UE classes and type filters

`mineprep.uclass(value)` returns an `unreal.Class` or `None`. It accepts a UE Python
type, an existing UClass, a UObject, a single-object handle, a Blueprint, or a
package/object path (including generated class and native class paths). A Blueprint
resolves to its generated class. Missing assets and collection handles return `None`.

```python
import mineprep as mp
import unreal

cls = mp.uclass('/Game/Mineprep/MC_Blueprint/Core/天空/MC天空')
if cls is not None:
    skies = mp.actors(cls)
    suns = skies.comps(mp.uclass(unreal.DirectionalLightComponent))
    assert mp.cast(cls, unreal.Actor) is cls
```

Pass UE Python types or UClasses to `actor`, `actors`, `selected`, `.comp()`, `.comps()`
and `.mats()`. Strings still filter labels/names. Resolve asset paths first and
check for `None` before using them as filters, especially because `.comp(None)`
means the root component. Classes from the wrong hierarchy raise `TypeError`.

`mp.cast(value, target)` returns the original input on an instance/subclass match,
otherwise `None`. A Blueprint asset supplied as the value is itself a Blueprint;
use `mp.cast(mp.uclass(bp), unreal.Actor)` to check its generated class.

Migration from `bpclass` (removed): use `mp.uclass(value)` for spawning, construction
and filtering. Use `obj.get_class()` to inspect an asset's own UE class and
`type(obj)` for the Python wrapper type. Use `mp.cast` with UClasses instead of
passing them as the second argument to Python's `isinstance`.

## Handles (actors / components / materials)

Use `mineprep.is_valid(obj)` for a UObject, single-object handle or Layout held across frames.
It returns False for None, destroyed Actors and stale wrappers after GC. A live component may
have been replaced on its owner. Resolve it again after a construction script rebuild.

Call form returns a **handle** (unknown attrs forward to `.target`). Class subscripts return a **raw UObject or `List`**; instance subscripts select handles.

```python
a = mineprep.actor('MyActor')                  # label / wildcard / type / callable → handle
raw = mineprep.actor['Steve']                  # raw UObject (.target)
mineprep.actors('Cube*').set('hidden', True)   # collections broadcast
a.comp(unreal.StaticMeshComponent)             # by type; same as a.component(...)
a.comp('Body*')                                # by component object name / wildcard
a.comp()                                       # root component; a.comps() for all
a.mats()
a.get('prop'); a.set('prop', value)            # int may coerce to enum
a.key('prop', value, time)                     # int=frame, float=seconds; not Control Rig
a.rig()                                        # Control Rig on default SKM; a.rig('Head') for named SKM
sel = mineprep.selected()                      # selected actors handle
mineprep.selected[0]                           # first selected actor (raw UObject)
mineprep.selected(0)                           # actor handle; -1 last, 0.5 proportional
mineprep.selected(unreal.SkeletalMeshActor)    # filter selection only
```

- `actor('Name')` / `a.comp('Name')` prefer exact names among wildcard candidates; `None` returns an empty handle.
- **Collections**: `items[i]` returns a single handle; `items[:3]` / `items[mask]` preserve collection handle type and provenance. Iterating a collection handle yields raw `.target` elements; `items(fn, *args)` runs `fn` on each target; scalar comparisons on `List` return boolean masks; float indices use `0..1` UV ratio.
- **Look at**: `lookat(target, pitch=True, roll=0)` rotates in place (+X toward target); `lookat_rotation(target, pitch=True, roll=0, origin=None)` returns a read-only `Rotator`. Supported on `actor`, `actors`, `camera`, `component`, `components`.

### Minecraft filters

Use `including` / `excluding` on actors, selected actors, components or materials. One call matches any listed category, texture ID or wildcard. Chain calls to narrow the result.

```python
scene = mineprep.actors()
flowers = scene.including('cross').including('plants')
solids = scene.excluding('water', 'plants')
oak = scene.mats().including('minecraft:block/oak_leaves')
foliage = scene.mats().including('plants', 'leaves')
job = mineprep.prepare_materials(foliage, parameters={'sss': (.3, .6, .12, .2)})
```

Categories: `plants`, `leaves`, `water`, `lava`, `glass`, `emissive`, `cross` (crossed planes including cobwebs), `billboards` (also crops and seagrass). `*_leaves` matches texture names. Actors and components match if any ordinary slot matches. Filter **after** `.mats()` to edit only matching slots, including on mixed meshes. Re-query after replacing materials. Direct `.set()` can edit shared assets.

## `copy`

```python
mineprep.copy(actor, (x, y, z))          # duplicate an actor to a location
mineprep.copy('/Game/Mineprep/Render/MC关卡序列', '/Game/demo')
```

Asset `target` is a package path (auto-suffixed `_2`, `_3` if taken; omit to duplicate beside source). Actor copy takes a location tuple/`Vector`.

## Sequencer & Control Rig

Full reference (sequences, cameras, keyframes, waves/orbit/spline, tangents, `play_anim`, `Rig`, facial/body/physics rigs): **[sequencer.md](sequencer.md)**.

## Plugin chrome (`panel` / `toolbar` / `hotkey`)

Talks to Mineprep's editor widgets and hotkey Blueprint (not arbitrary UMG). `hotkey()` lists all shortcuts; `hotkey(name)` runs the Editor Shortcuts mod (`execute_shortcut`, falling back to `/Mineprep/Mineprep自定义快捷键`).

```python
w = mineprep.panel('生成器子面板.放置方块选项')
mineprep.toolbar('SomeToolbarButton')
mineprep.hotkey('放置空物体')
mineprep.panel('生成MC天空_可右键').click(-1)  # -1 = left click
```

`panel` reads `WidgetsCache` (`public=True` or `mcvars.DebugMode`; exact path lookup — see [remote.md](remote.md#remote-debug-ui-panels)).

## Rendering (RenderPanel)

Fixed-resolution PNG/MP4 output via preset filename, ID, or name (no panel needs to be open). Default quick presets: `quick_image` (1920×1080 PNG) and `quick_video` (1280×720, 30 fps MP4).

```python
from mods.RenderPanel import ops
task = ops.render_preset('quick_image', viewport=True, name='AgentPreview/Still', notify=False)
# On a later call after task.done: inspect task.error, task.result['success'], task.result['output_dir']
```

- Pass `viewport=True` for the current view or `sequence='/Game/MySequence'` for authored animation. Optional `width`, `height`, `warmup`, and `fps` override that call only; submit one render at a time.
- Rendering runs MRQ in PIE via a private queue (preserving the editor MRQ queue) and saves dirty packages. Full options & HDR: [RenderPanel README](../mods/RenderPanel/README.md).

## Spawn

### Place one mob, item or block

For hand-authored animation, start with a basic skeletal mob (`npc=False`, the default). Pose it with [Control Rig or animation tracks](sequencer.md). Choose `npc=True` for autonomous movement.

```python
import mineprep
spawned = mineprep.spawn_mob('Blaze')  # English, Chinese, or Steve/Alex; optional loc=, rot=, scale=, baby=, select=False
# Built-in split-head players (player / player_slim + Rigid/Segment/Sharp/Smooth body + shared /Head/ rig):
# head: 'auto' (2D split for players, silent unified fallback for other mobs) | 'plain' | '2d' | '3d' | 'big_eyes_2d' | 'big_eyes_3d' | '/Game/.../SKM_...'
steve_3d = mineprep.spawn_mob('player_smooth', head='3d')
alex_be = mineprep.spawn_mob('player_slim_smooth', head='big_eyes_3d')
meshes = mineprep.mob.resolve_meshes(steve_3d)
skin_component = meshes.head or meshes.body
print(mineprep.mob.inspect(steve_3d))  # component roles, skeletons, collision, equipment
```

Use `meshes.body` for the visible model, `head` for an optional separate head and `parts` for display meshes without wardrobe. `driver` normally matches the body. On motion-matching characters it is the hidden source for animation and physics. Resolve again after construction scripts rebuild components. `mineprep.mob.restore_wardrobe_attachments(actor)` returns False if the actor lacks the hook.

For example, `mineprep.spawn_mob('pig', npc=True)` places a Mover NPC using packaged animations. With VanillaMobLoader enabled, `baby=True` tries a local Java baby GLB before scaling an adult. For a custom import use `mods.VanillaMobLoader.api.spawn('zombie', npc=True, try_split_head=True)` (returns a job). NPCs default to a single mesh. The panel remembers split-head preferences separately for NPCs and ordinary mobs.

Other helpers: `spawn_block('stone')`, `spawn_item('diamond')`, `spawn_mob('zombie', baby=True, select=True)`, `spawn_preset(name)`, `attach(name)`.
Built-in split parts live in `/Game/Mineprep/生物模型rigs/Head/` (`SKM_Head`, `SKM_Head_Face2D`, `SKM_Head_Face3D`, `SKM_Head_BigEyes_2D`, `SKM_Head_BigEyes_3D`, sharing `SK_MC_Head`/`SK_MC_Head_3D`/`PA_MC_Head`) and `Mob/Biped/{player,player_slim}/Body/` (`SKM_*_Body*`, filtered out of `search_mobs()`).

### Recover a failed placement

1. **Missing generator panel / cache** (`spawn_block` / `spawn_item` / `spawn_preset` / `attach`): call `mineprep.open_main_panel()`, wait ~1s across calls (never `time.sleep()`), then retry. (`spawn_mob` runs directly in Python and does not require the panel.)
2. **Verify before retrying**: if `spawn_*` warns `不存在` after a reload, check the level before retrying (`mcvars.ActorCache` handshake — see [pitfalls/common.md](pitfalls/common.md#reload--class-identity)).
3. **Unknown mob name**: query `mineprep.inventory.search_mobs(query)` for built-in rigs, or use `mods.VanillaMobLoader` ([README](../mods/VanillaMobLoader/README.md)) directly across separate editor calls:

```python
# 1. Submit catalog lookup, build, and placement in one job
from mods.VanillaMobLoader import api as mob_api
mob_job = mob_api.spawn(
    'nautilus',
    face='2d',      # 'none' | '2d' | '3d'
    bend='none',    # 'none' | 'sharp' | 'smooth' | 'segment'
    bevel=0.0,      # 0.0..0.4 MC px
    extrude='none', # 'none' | 'all' | 'head' | 'body'
    physics=True,
)
```

```python
# 2. On a later call when mob_job.state == 'completed':
placed_mob = mob_job.result['actor']
```

For interactive search or multi-part composition, use `mob_api.load_catalog()` → `catalog.search(...)` → `mob_api.build_entity(catalog, keys)` → `mob_importer.place(res['mesh'], head_mesh=res['head_mesh'])`.

### Structures and repeated blocks

```python
mineprep.spawn_blocks(mesh, transforms, loc=(0, 0, 0), rot=(0, 0, 0))
mineprep.spawn_structure(
    source, loc=(0, 0, 0), rot=(0, 0, 0),
    gpu=0, cull=0, merge=0, reload=False, name='', center=False, groups=1,
    repair_trapdoors=False)
mineprep.import_block(path, asset_name='oak_stairs', reload=False, fluid_level=0, bevel=0.0)
mineprep.import_item(path)
mineprep.resolve_block_json_path('oak_stairs')
mineprep.get_all_blocks(r'^(campfire|cobblestone)$')
```

- Full options (`gpu=0` ISM / `1` PCG / `2` Niagara, `cull`, `merge`, `groups`, `center`, `Blocks.bake`, `connect`, `rotate`, `mirror`): **[structure.md](structure.md)**.
- Terrain, biomes and buildings composed with terrain: **[worldgenerator.md](worldgenerator.md)**.

Example procedural oak via `Blocks` (`b.spawn(...)` is shorthand for `spawn_structure(b, ...)`):

```python
import mineprep

b = mineprep.Blocks(name='oak')
for y in range(5):
    b.add('oak_log', 0, y, 0, axis='y')
for y, r in ((3, 2), (4, 2), (5, 1), (6, 1)):
    for x in range(-r, r + 1):
        for z in range(-r, r + 1):
            if (x == 0 and z == 0 and y < 5) or (abs(x) == r and abs(z) == r):
                continue
            b.add('oak_leaves', x, y, z)
out = b.spawn(loc=(0, 0, 0), gpu=0)
```

For oriented blocks (stairs, fences, panes, doors, logs), pass vanilla blockstate properties on `Blocks.add` and call `b.connect()` instead of guessing yaw.

## `merge_skm`

```python
mineprep.merge_skm(root, save_path=None, name=None,
                   merge_mat=True, skm=True, sm=True, overwrite=False)
```

- `skm` / `sm`: keep skeletal / static children (still requires root SKM for bones when `skm=False, sm=True`).
- `overwrite=False` warns and returns `None` if destination exists; `overwrite=True` updates in place. Geometry Script traps: [pitfalls/mesh.md](pitfalls/mesh.md).

## Texture utilities (`mineprep/material_tools.py`)

```python
# Create or update Texture2D / TextureRenderTarget2D directly from NumPy, OpenCV, Pillow, or ColorList:
tex = mineprep.update_texture(self._tex, frame_rgba)                          # None → transient Texture2D; reuses in place with C++
if tex is not self._tex:
    self._tex = tex
    img_widget.set_brush_resource_object(tex)
mineprep.update_texture(rt, patch_bgra, uv=(0.25, 0.25, 0.75, 0.75), bgr=True)  # partial pixel rect=() or 0..1 uv=()
rgba = mineprep.tex_to_array(tex)                                             # NumPy array; supports rect=/uv=/bgr=/dtype=/format=

# Legacy ColorList helpers (accelerated via update_texture / tex_to_array):
grid = mineprep.tex_to_color(tex)            # 2D ColorList [y][x] of LinearColor (0..1)
grid = mineprep.ColorList.from_rows([[0, 0, 0, 1], [1, 0, 0, 1]])
grid[0, 1] = (0, 1, 0)                       # supports slices, masks & 0..1 UV float indices
tex = mineprep.color_to_tex(grid)            # transient nearest-filtered sRGB Texture2D (optional target=)
```

- `update_texture(target, image, *, rect=None, uv=None, bgr=False, format=None, srgb=None, filter=TF_NEAREST, address=TA_CLAMP, resize=True, flush=False)` and `tex_to_array(tex, *, rect=None, uv=None, bgr=False, dtype=None, format=None)` automatically prefer optional `unreal.mineprep` C++ memory bindings (zero PNG/BMP encode/decode, zero `TArray<uint8>` marshaling) and fall back cleanly to `RenderingLibrary` when absent. `format` accepts `unreal.TextureRenderTargetFormat` or short names (`'rgba8_srgb'`, `'rgba8'`, `'r8'`, `'rg8'`, `'r16f'`, `'rg16f'`, `'rgba16f'`, `'r32f'`, `'rg32f'`, `'rgba32f'`). Note: `update_texture` is intended for transient textures and RenderTargets (writing to a persistent `Texture2D` asset only updates its live GPU RHI Mip 0 without modifying `TextureSource`, whereas `tex_to_array` reads CPU `TextureSource` on persistent assets).
- `mineprep.tex_source_files(texture)` → `tuple[Path, ...]` recorded on a `Texture2D`.
- `mineprep.export_tex_cache(texture, path='')` → exports `TextureSource` to `.png`/`.exr` (reusing cache when unchanged).
- `mineprep.import_data_tex(path)` → transient linear (`srgb=False`), `TF_NEAREST`, `TA_CLAMP` `Texture2D` (caller keeps a reference).
- `mineprep.register_biome_tex(source) -> int` / `mineprep.clear_biome_tex(target=None) -> bool`: manage `/Game/Mineprep/材质/Core/生物群系纹理集合`.

## Material parameter collections

For [Sequencer animation](sequencer.md#material-parameter-collections), use `mineprep.mpc().keyframes('MPC1', [0, 60], [0, 1], interp='linear')`.

`m = mineprep.mpc()` opens the animation collection (MPC1–4). `m.get()` reads the current world, `m.get('MPC1')` reads one value and `m.defaults()` reads asset defaults. `m.set('MPC1', 2.5)` or `m.set({'MPC1': 2.5, 'MPC2': 0})` changes only the world instance. Pass `world=` to target a specific world. Vectors are raw RGBA tuples or LinearColor. Blueprints can overwrite global and blur values. RenderPanel controls color during rendering.

## Material & scene preparation (`mineprep/prep.py`)

Leaves and Mineways billboards exported without back faces default to two-sided LabPBR. Override with `two_sided=True` or `False`. Panel prep reads the current 水材质. Direct calls use the Blueprint default (`water=True`) or a supplied material asset/path. Clear the picker or pass `water=False` to prepare the mesh's own material. Explicit keep/skip policies take precedence.

`prepare_scene(collision='auto')` disables collision on static mesh components made entirely of plants or water and enables it elsewhere. `True` / `False` force on/off. `None` preserves collision.

Use `prep_texture(tex, role='base')` for color, `'normal'` or `'specular'` for LabPBR maps, and `'auto'` to infer from `_n` / `_s`. For linear data, omit `role` and pass the required `compression=` explicitly. Omitting compression selects Editor Icon for a short side ≤ 64 pixels and BC7 otherwise.

Formal preparation edits shared texture assets in place. Check `job.result['prepared_textures']` (under `['materials']` for scene jobs). Browser sharpening prefers material bindings over filenames and reports skipped data or ambiguous textures in `skipped`.

Low-level helpers: `materials(mat).get(name)` / `.set(name, value)`, `apply_mc_material_defaults(material, texture_source)`, `identify_mc_texture(target)`, `resolve_mc_texture(texture_id, resource_pack)`.

For a local edit, `create_inline_material` synchronously creates an independent MID with the source overrides and inline editor metadata. Use declared scalar, vector or texture parameter names. Bind it to a component to keep it with the actor. The caller controls undo and saving.

```python
with unreal.ScopedEditorTransaction('Change skin'):
    mid = mineprep.create_inline_material(component, component.get_material(0),
                                          parameters={'纹理贴图': texture})
    component.modify()
    component.set_material(0, mid)
```

High-level prep calls share one active `AsyncTaskRunner` slot (concurrent calls return the running job; cancel via `job.destroy()`). `targets` accepts an Actor, MeshComponent, iterable, or handle:

| Function | Key options | Purpose |
|---|---|---|
| `prepare_materials(targets, *, level=None, parameters=None, scope=None, effect=None, two_sided=None, water=True, save=False)` | `level=1..4`, `scope` (`'static'`/`'skeletal'`/`'overlay'`), `effect` (`'enchant'`/`'disenchant'`/`'wind'`/`'translucent'`/`'emissive'`/`'interpolate'`) | Bind persistent actor-owned MIDs. Also accepts slot selections from `.mats()` |
| `replace_materials(targets, resource_pack, *, level=None, parameters=None, scope=None, two_sided=None)` | `resource_pack` path | Resolve texture IDs in `resource_pack`, import into `<mesh_folder>/<pack_name>/`, and update MIDs + `.mcmeta` |
| `prepare_scene(targets, *, collision=None, complex_collision=None, flat_shading=False, ray_tracing_wpo=True, level=None, parameters=None, scope=None, two_sided=None, water=True, save=True)` | Mesh collision/normals + materials | Update mesh collision/flat shading and component flags, then run `prepare_materials` |
| `prep_from_panel(action='prepare', *, import_format=None)` | Panel actions / `'import_world'` | World import defaults to `flat_shading='auto'` for Mineways/jmc2obj OBJ sources. Format 0 also uses auto. Format 1 or a checked flat shading box forces flat normals. |
| `prepare_assets(assets, *, action='sharpen', resource_pack=None, save=True)` | `'sharpen'` / `'replace_textures'` | Normalize base/normal/specular project Texture2Ds (`prep_texture` rules) or replace textures on Content Browser MICs (`prep_from_browser` snapshots current selection) |

For a per-slot LabPBR material, try `job = mineprep.prepare_materials(component, parameters={'sss': (.5, .5, .5, .2)})`. RGB is linear scatter color and strength. A controls Substrate SSS Phase Anisotropy. The `sss` shorthand accepts RGB to keep A, or RGBA with `None` for unchanged channels. After the first job finishes, try `parameters={'sss': (None, None, None, .36)}`. Use `(0, 0, 0)` to reset RGB. Read the actual vector with `mineprep.materials(mid).get('次表面颜色RGB+透射A')`. The shorthand applies to component prep, including `replace_materials` and `prepare_scene`. Direct material setters still use the full name.

Supported animation strips and active SSS require at least tier 2, even with `level=1`. Pack swaps resolve the destination image and its Java animation metadata before selecting the parent. Look for `requested_level`, `target_level` and `level_reasons` on upgraded rows of `job.result['changed']`. Incompatible protected parents stay unchanged. Check `skipped` for the reason.

Note: `save=True` runs `save_dirty_packages(True, True)` (saving all loaded dirty packages). Material policies (`Mineprep.MaterialPolicy`: `auto`/`skip`/`keep`), core asset protection (`/Game/Mineprep/.../*Core/`), and full return schemas: [scene-preparation.md](../../../docs/scene-preparation.md).

## Reload

`mineprep.reload()` updates `mineprep` in place and re-registers `ReloadWithMineprep=True` mods. Avoid `importlib.reload(mineprep)`. Re-import separate `from mineprep import ...` bindings and submodule aliases after reload; Blueprint handshake state lives on `mcvars`. Mod lifecycle: [mods.md](mods.md#reload-workflow).

## Warn / errors

`mineprep.warn(msg, exc)` (pass Exception for traceback), `mineprep.throw(msg)`, `mineprep.panic(title, msg='', default=False)`, `mineprep.dialog(title, msg='', default=False)`. MCP `run` (and inherited `@asynctask`/`@delay` frames) auto-answers `panic`/`dialog` and engine `FMessageDialog::Open` via `mineprep.suppress_dialogs` ([remote.md](remote.md#non-interactive-mineprep--engine-dialogs)).

## Utilities, undo, parallel & localization

- `askopenfilename`, `askopenfilenames`, `askdirectory` and `asksaveasfilename` accept `initialdir=` (str or Path). Missing directories use the dialog default. Cancellation returns `''` or `()` for multiple files.
- `mineprep.atomic_write(path, data)` replaces a single file with UTF-8 text or bytes. It creates parent directories and works offline or on a worker. Serialize data before calling.
- **Undo**: `@mineprep.undo` / `undo('Name')`.
- **Scheduling & threads**: `delay`, `retriggerable_delay`, `tick`, `asynctask`, `thread`, `asyncthread`, `until` — [parallel.md](parallel.md).
- **Localization**: optional `i18n` / `I18N` — [localization.md](localization.md).
