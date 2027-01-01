---
name: mineprep
description: >-
  Use for the Mineprep Unreal Editor plugin: Python scripting, UI panels and
  mods, Minecraft structures, animation, and plugin development. Also use for
  Mineprep API or skill reviews and product introductions. Unreal remote
  execution guidance applies when working on Mineprep editor tasks.
---

# Mineprep

> **⚠️ DEPENDENCY POLICY:** Use only Python's standard library, Unreal APIs, and Python packages supplied by the engine or enabled engine plugins (e.g. NumPy, cv2, Pillow). **Do not install, vendor, or introduce additional third-party dependencies.**

Plugin Python lives in `Plugins/Mineprep/Content/Python/`; entry: `import mineprep`.
Prefer public `mineprep.*` wrappers, and use `unreal.*` for engine operations without one.
`unreal.mineprep` is an **optional** C++ plugin (users may skip installing it when engine versions differ) — use it when available with a clean Python fallback or clear warning; see [cpp.md](cpp.md).

Mineprep is pre-1.0: prioritize clear, direct designs — refactoring within the task scope is welcome rather than preserving dead shims or piling up defensive branches.

## Scope

- Use a console snippet or `mineprep.ui` for one-shot work; use a `Mod` for a kept tool.
- Personal panels and mods can use ordinary strings; localization is optional ([localization.md](localization.md)). Preserve existing localization when editing localized tools.

## Route

Read only the sections relevant to the task, then inspect source as needed.

| Task | Reference | Key entry / boundary |
|------|-----------|----------------------|
| Overview / installation | [intro.md](intro.md) | Product overview, links, and live GitHub facts |
| Core API / handles / prep / reload | [api.md](api.md) | Handles, spawn, `merge_skm`, textures, prep, reload |
| Inspect scene / new map / lighting / sky / MegaLights | [lighting.md](lighting.md) | `inspect_all()`, `new_map()`, `lighting.inspect(target=...)`, `lighting.environment()`, `light_subject()`, `light_strip()`, `lighting.check_placement()`, `sky()`, `post_process()` |
| Stylized Shading / 风格化光影渲染 | [Lighting presets](lighting.md#lighting-presets) | `lighting.presets()`, `lighting.preset('sunset', preview=True)`, `mods.StylizedShading.api.capture()`, `api.save_json()` |
| Sequencer / Control Rig / `play_anim` | [sequencer.md](sequencer.md), [pitfalls/anim.md](pitfalls/anim.md) | Sequences, cameras, keyframes, `Rig`, face/body/physics rigs |
| Creature physics / Ragdoll / baking | [physics.md](physics.md) | Native PA overlay controls, collision requirements, baking |
| Character placement and animation | [api.md](api.md#place-one-mob-item-or-block), [sequencer.md](sequencer.md) | Start with a basic skeletal mob for precise posing and timing. Mover NPCs suit autonomous background action. |
| Character motion / Bedrock clips | [anim-biped.md](anim-biped.md), [MCAnimConverter README](../mods/MCAnimConverter/README.md) | Author motion, browse clips, convert or apply animations |
| Vanilla mobs / bending / bevel / 3D extrude | [VanillaMobLoader README](../mods/VanillaMobLoader/README.md) | `api.spawn(...)`, `face`, `bend`, `bevel`, `extrude`, `aux_collision` |
| Skins, wardrobe and handheld items | [Skin_Editor README](../mods/Skin_Editor/README.md) | `show('wardrobe')`, `show('items')`, hair physics, skin layers and equipment |
| Pixel titles / cover logos / .mctitle | [TitleGenerator README](../mods/TitleGenerator/README.md) | `ops.preview`, `ops.generate`, `ops.build`, `ops.read_from_actor`, `ops.update` |
| UI / persistence / paint | [ui.md](ui.md), [pitfalls/ui.md](pitfalls/ui.md) | `ui()`, `Layout`, `PropertyGroup`; UI shots in `mods/Showcase/image/` |
| PropertyGroup metadata / native conditions | [property-metadata.md](property-metadata.md) | Metadata keys and Python declaration limits |
| Multilingual UI / translation | [localization.md](localization.md) | Optional `i18n`, PropertyGroup translations and offline inspection |
| NBT / schematic / procedural blocks / bake | [structure.md](structure.md), [pitfalls/structure.md](pitfalls/structure.md) | `Blocks`, `spawn_structure`, `Blocks.bake`, coordinates |
| Sparse GPU animation textures (`Texture2DArray`) | [motion.md](motion.md) | `SparseMotion` v2 (`sparse-motion-f32-2`), `add_batch`, `error_scale`, relative clips, BRT-RS, Niagara GPU |
| Low-poly and skeletal box modeling | [modelling.md](modelling.md) | `LowPolyModel`, `SkeletalModel`, groups, skinning, PNG UVs, GLB |
| Terrain / biomes / composed buildings | [worldgenerator.md](worldgenerator.md) | WorldGenerator public API, batch building, grounding & placement |
| Kept tool / callable Mod operations | [mods.md](mods.md) | Start from `mods/minimal.py` or `mods/template.py`; split as needed |
| Images / video | [RenderPanel API](api.md#rendering-renderpanel), [RenderPanel README](../mods/RenderPanel/README.md), [viewport capture](remote.md#viewport-screenshot-agent-can-read-the-png) | Render a shot or capture the current view |
| Mesh merge / generated mesh import | [api.md](api.md#merge_skm), [pitfalls/mesh.md](pitfalls/mesh.md) | `merge_skm`, Geometry Script, Interchange GLB import |
| Texture import / black sample / render target | [pitfalls/common.md](pitfalls/common.md#textures--rt) | Source Texture2D completion vs painted RenderTarget lifecycle |
| VAT Tools | [pitfalls/vat.md](pitfalls/vat.md) | VAT bake / DA copy rules (specific to `mods/VAT_Tools/`) |
| Delay / tick / worker threads | [parallel.md](parallel.md) | Game-thread callbacks, `retriggerable_delay`, avoid busy polling |
| Connect / execute / inspect editor | [remote.md](remote.md) | MCP bridge (`run(loglevel=0)`), RE, UI debug, screenshots |
| Blueprint CDO / structs / enums / components | [blueprint-editing.md](../../../docs/blueprint-editing.md) | Child component templates, `UserDefinedStruct`/`Enum` access, CDO compile quirks, reparenting |
| Optional C++ (`unreal.mineprep`) | [cpp.md](cpp.md) | Optional C++ helpers and Python fallback policy |

## Hard editor boundaries

- **Game thread**: Unreal APIs and Slate widgets run on the game thread. Yield across frames via `@asynctask` / `delay` rather than blocking with `time.sleep` or busy-polling. Inside async callbacks holding short-lived UE structs (e.g. MRQ `MoviePipelineOutputData`), copy needed paths/flags to plain Python immediately.
- **UI & `PropertyGroup`**: instantiate `PropertyGroup` before `layout.prop` and before `Mod`'s `super().__init__` calls `draw()`. Use `Layout.hide` instead of calling `redraw()` inside `draw()`. Keep `ui()` script strings self-contained (imports inside the string); `_autosave_` stores `.json` under `__pycache__`.
- **Reload**: use `mineprep.reload()` in place rather than `importlib.reload(mineprep)`. If leftover mod windows fail to close, ask the user to close them manually ([mods.md](mods.md#reload-workflow)).
- **Rotator & coordinates**: always construct `unreal.Rotator` with keyword arguments (`pitch=`, `yaw=`, `roll=`), because positional order is `(roll, pitch, yaw)`. Structures use cell-center pivots and `center=False` by default ([structure.md](structure.md)).
- **Textures & RenderTargets**: never call `force_update_texture` on a painted canvas RT (it wipes GPU contents to clear color). Data textures like BPT/BRT require linear color, nearest filtering, no mipmaps, and `never_stream=True` ([pitfalls/common.md](pitfalls/common.md#textures--rt)).

## Engineering & verification

- Keep localized UI labels as `unreal.Text` through `.format(...)` so they update on language changes. Use `obj.set_editor_properties({...})` for related edits on one UObject when a single pre/post edit notification pair is sufficient.
- Keep implementations clean and direct. Validate real external boundaries (user input, files, optional `unreal.mineprep` bindings, nullable UE assets), and avoid speculative multi-signature probing or defensive fallback layers for stable UE 5.8 APIs.
- Prefer live verification in the running UE editor via MCP for scene, asset, material, Sequencer, Control Rig, physics, and UI work — using task-owned temporary assets/actors and restoring the user's editor state afterward. Keep offline tests strictly for pure-Python logic (parsing, indexing, math/curves, GLB/UV geometry) without building fake Unreal runtimes.
- For visual or animation changes, inspect actual rendered/playback results rather than relying only on numeric checks.

## Implementation and docs

- Start at `mineprep/__init__.py` for public exports. The editor bridge is in `mcptools.py`, optional C++ helpers in `Source/Mineprep/`.
- Load shipped rigs and master materials through `mineprep.mob.rig_assets`. Only developer tools ([rigs](../mineprep/dev/rigs/README.md), [materials](../mineprep/dev/materials/README.md)) rebuild them. Keep `mineprep.dev` out of normal imports.
- Keep reusable workflows and pitfalls here. Put implementation details in code, mod usage in the mod README, and handoff notes in project docs. Leave change history to Git.
