# Authoring Mineprep Mods

Mods live in `Plugins/Mineprep/Content/Python/mods/`.  
Templates: `mods/template.py`, `mods/minimal.py`. Reference package: `mods/VAT_Tools/`.

Every mod declares `mod_info`. Folder mods may add a manifest; the canonical
format and build rules are in [Mod manifest](../mods/ModManager/MANIFEST.md).
Manifest-backed disabled mods are listed without importing their code; enabling
syncs `mod_info` from the manifest.

This file covers kept toolbar / Mod Manager tools. One-shot panels can use `mineprep.ui` — [ui.md](ui.md).

**Sizing:** Use `mineprep.ui` for a one-shot panel and a Mod for a kept tool. Start from `mods/minimal.py` or `mods/template.py`; split into a folder package when complexity warrants it.

## Package shapes

### Callable operations

When a mod has operations useful from scripts as well as UI, share the core implementation between the panel and direct callers:

- **Explicit inputs**: the panel reads its `PropertyGroup` and passes plain arguments/config to the core operation. Core operations must not require a `Mod` instance, live widgets, an open tab, or simulated button clicks.
- **Return useful results**: return created Actors, assets, or job handles. Separate pure-Python computation from `unreal.*` game-thread calls.
- **Async work**: expose completion/result and cancellation behavior (reusing [parallel.md](parallel.md) where suitable).
- **Examples**: [TitleGenerator](../mods/TitleGenerator/README.md) shares layout between preview and generation. [RenderPanel](../mods/RenderPanel/README.md) exposes render presets. Choose the module layout that fits the tool. Keep package imports free of panel-opening side effects.

### Single file (`mods/my_mod.py`) - complete example

```python
import mineprep

mod_info = {
    'Name': 'My Tool',
    'Description': 'Open this mod file.',
    'Version': '1.0',
    'CreatedBy': '',
    'EnabledByDefault': False,
    'ReloadWithMineprep': True,  # re-register on mineprep.reload()
    # 'Priority': 0,  # larger loads first; omit → 0. Mod Manager uses 100
    # 'Advanced': True,  # hide in Mod Manager until "Show Advanced Options"
}

class MyMod(mineprep.Mod):
    _label_ = 'My Tool'
    # _unique_ = True  # one Editor tab; requested ID = class name

    def draw(self, context=None):
        self.layout.button('Open', on_clicked=lambda: mineprep.startfile(__file__))

def register():
    MyMod.register()       # register(True) also opens the panel

def unregister():
    MyMod.unregister()
```

### Folder package (only when the tool has multiple surfaces / ops files)

```
mods/MyMod/
  __init__.py    # mod_info, register/unregister
  panel.py       # Mod subclass + draw
  props.py       # PropertyGroup(s)
  ops.py         # callable operations (or a focused importer/bake module)
  api.py         # optional stable entrypoints across implementation modules
  util.py        # shared helpers, if needed
```

```python
# __init__.py
def register():
    from . import panel
    panel.MyMod.register()

def unregister():
    from . import panel
    panel.MyMod.unregister()
```

Enable via Mod Manager, `EnabledByDefault`, or `mineprep.mods.register(module)`.
`register` / `unregister` also accept a full name such as `"mods.WorldGenerator"`
and return success. `EnabledByDefault` is a startup default; query
`name in mcvars.EnabledMods` for current enabled state. Full `mineprep.reload()`
preserves the currently enabled set.

## Mod class notes

| Member | Role |
|--------|------|
| `_label_` | Tab / menu display name |
| `_public_` | Default `False`. Panel cache only when this is true or `DebugMode` — [remote.md](remote.md#remote-debug-ui-panels) |
| `_menu_` | Toolbar section. Default `'mods'`. `register` and `unregister` both use it |
| `_unique_` | `True` → one Editor tab, requested ID = class name. UE's registered ID differs; see lifecycle below. Default `False` → new random requested ID each open |
| `_root_` | Child widget name on template (default `'Root'`) |
| `_template_` | EUW asset to copy under `/Game/mc/mods/{ClassName}` |
| `self.layout` | Scroll-root `Layout` |
| `draw()` | Build UI (called from `__init__`) |
| `redraw()` | Clear children + `draw` again — **never** from inside `draw` |
| `register(open=False)` | Create/update BP and menu entry; `open=True` opens after mods initialization. During initialization, opening is suppressed unless `open=2` |
| `MyMod.open()` | Open a registered panel and return its instance. With `_unique_ = True`, focus the existing tab. |
| `MyMod.instance()` | Get the newest live instance or `None` without opening a window. |
| `unregister()` | Close the blueprint's registered tab, warn about leftovers, remove registry/menu entry; the Blueprint close event calls `destruct()` |

Panel asset path: `/Game/mc/mods/{ClassName}`. Toolbar under Mineprep main menu. Remember last Details values: PropertyGroup `_autosave_ = True` — [ui.md](ui.md).

Script-only operations need no Mod instance; import their public functions
directly. Minimal UI mods can use `mineprep.ui(...)` in `register()`.

## UI composition patterns

Keep PropertyGroup instances on the Mod, and retain `Layout` nodes when callbacks need to update or toggle visibility (`right.hide(flag)`) without a full `redraw()`. See [ui.md](ui.md#visibility-without-redraw) for two-column forms, sizing, footers, and paint RTs.

**Shortcuts** receive an `unreal.Key` while the panel has focus. Let text fields handle editing shortcuts such as Ctrl+Z. Forward unused keys to retain Pause/Break (open folder) and numpad Add (Showcase screenshot).

```python
def on_key_down(self, key):
    refresh = unreal.Key()
    refresh.import_text('R')
    keys = unreal.InputLibrary
    if keys.equal_equal_key_key(key, refresh) and keys.modifier_keys_state_is_control_down(keys.get_modifier_keys_state()):
        return self.refresh()
    super().on_key_down(key)
```

In `destruct()`, unbind selection callbacks and cancel panel-owned [tasks](parallel.md).

VAT Tools' asset synchronization rules belong in [pitfalls/vat.md](pitfalls/vat.md).

## Localization

Ordinary strings are sufficient for a personal mod. When multilingual support
is needed, see [localization.md](localization.md) for text, key selection,
shared four-language terminology, properties, manifest translations and offline
inspection. Preserve existing translations when editing a mod.

## Function & method injections (`mineprep.mixin`)

Mods can wrap public `mineprep.*` module-level functions (`module.function`) or public class methods (`module.Class.method`, including `@classmethod` and `@staticmethod`) without editing plugin source by declaring relative `.py` files under `Injections` in `mod_manifest.toml`:

```toml
schema_version = 2
Name = "MyMod"
Priority = 100
EnabledByDefault = true
ReloadWithMineprep = true
Injections = ["spawn_hooks.py"]
```

```python
from mineprep.mixin import inject

@inject("editor_tools.spawn_mob")
def tag_spawned_mob(next_call, *args, **kwargs):
    actor = next_call(*args, **kwargs)
    if actor is not None:
        actor.set_actor_label(actor.get_actor_label() + "_tag")
    return actor

# Public class method injection preserves class identity (`isinstance`/`issubclass`):
@inject("model.lowpoly.LowPolyModel.box")
def trace_box(next_call, self, *args, **kwargs):
    return next_call(self, *args, **kwargs)
```

- **Execution order**: higher mod `Priority` wraps outermost (`high before -> low before -> original -> low after -> high after`); ties break by mod name, manifest file order, and declaration order. Inspect active chains with `mineprep.mixin.describe("editor_tools.spawn_mob")` (or `describe()`).
- **Lifecycle**: injection scripts are loaded independently before mods on cold startup and full `mineprep.reload()` (without running the mod's `__init__.py` top-level). Keep injection files lightweight and import mod internals inside hook functions. Enabling/disabling an injection mod takes effect after full `mineprep.reload()`.
- **Scope**: use the defining path. For an existing single-underscore function or method, opt in per hook, e.g. `@inject("prep._material_level", private=True)`. Private signatures may change. Modules and classes must remain public. Missing targets, external definitions, aliases, inherited methods, properties and double-underscore names are rejected.
- **Failure isolation**: syntax/import/target errors roll back the mod's injections and skip enabling it while other mods continue.

## Reload workflow

After editing this mod (or plugin Python), in the Editor console:

```python
mineprep.reload()
```

This full reload closes `ReloadWithMineprep=True` panels through `Mod.unregister()`, removes those modules **and their submodules**, re-imports them, and re-registers previously enabled mods (ordinary `register(True)` does not reopen during reload). If Mineprep warns that leftover panels could not close, ask the user to close them manually and reopen from the Mineprep menu. Never call `reload()` inside `register()` or `draw()`.

`mineprep.mods.register(module)` calls the existing module's registration function; it does **not** read edited Python from disk. Use it to enable a newly imported mod, not as a replacement for reload.

For a custom unload/re-import workflow outside full `mineprep.reload()`, clear affected module entries and cached package attributes, then re-import in dependency order. Some existing mods do this in `unregister`; it is a lifecycle choice, not a requirement of full reload. Removing `sys.modules` entries alone does not update references held by open panels or other consumers.

### Panel lifecycle — UE 5.8

- **Closing & `destruct()`**: `Mod.unregister()` calls `close()` on each open instance (using its saved `tab_id`), and the widget's Blueprint close event pops `mcvars.WidgetModMap` and calls `mod.destruct()`.
- **Cleanup in `destruct()`**: release owned tick/delegate handles and pending tasks in `destruct()`. Any callback that can outlive the panel must guard against destroyed widgets. Note that `mineprep.parallel` handles are not auto-destroyed by `Mod`, and `runner.destroy()` on a `@thread` cancels the game-thread callback/polling without stopping the background worker thread itself.
- **Unclosed windows on reload**: if an instance remains in `WidgetModMap` after `close()`, Mineprep warns and clears its layout best-effort; ask the user to close that leftover window manually and reopen from the Mineprep menu.
