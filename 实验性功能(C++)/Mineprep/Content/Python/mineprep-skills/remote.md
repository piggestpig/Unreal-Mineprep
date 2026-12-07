# Remote Execution

How to run Unreal Editor Python when a task needs the live editor.

## Prefer order

1. **Official Unreal MCP toolsets** (if connected) — Scene / Actor / Object / Material / viewport capture.
2. **`mcptools.PythonTools`** — Mineprep and arbitrary editor Python (`import mineprep` / `unreal`).
3. **Python Remote Execution** — multicast client → editor `remote_execution` listener.
4. **Offline / no editor** — edit files directly; for one-shot `mineprep.ui` or console scripts, give the user the snippet to paste into Output Log (**Python**).

*(Official `ProgrammaticToolset` chains other MCP tools; it is not a general Python executor.)*

## Connect via MCP (`mcptools.PythonTools`)

Implementation: `Plugins/Mineprep/Content/Python/mcptools.py` (registered at startup via `init_unreal.py` → `mcptools.register()`). If missing from `list_toolsets`, run `import mcptools; mcptools.register()` then `ModelContextProtocol.RefreshTools` in UE.

1. Call `list_toolsets` and locate `mcptools.PythonTools`.
2. Verify the connected project matches this workspace before mutating scene/assets:

```json
{
  "toolset_name": "mcptools.PythonTools",
  "tool_name": "run",
  "arguments": {
    "code": "{'project': unreal.Paths.project_dir(), 'plugin': mineprep.__file__}",
    "loglevel": 0
  }
}
```

### Usage notes

- **Session & `loglevel`**: `run(code, loglevel=1)` shares one namespace across the editor process (`unreal` and `mineprep` refresh each call; avoid `reset()` in shared sessions). Use **`loglevel=0`** for routine calls (`0` = Warning/Error/Fatal excluding `LogSlate*`; `1` = adds `LogPython`/`LogTemp`/`LogBlueprintUserMessages`; `2` = drops Slate/HTTP/MCP noise; `3` = unfiltered). Return values via the **last expression** rather than `print()`.
- **Yielding `@asynctask`**: returns `{"pending": true, "name": "<func>"}` immediately and stores the runner in `_async`. Check `_async` in a later call instead of waiting inside `run`.
- **Return format & truncation**: returns `{ok, result, logs, error}` (200k char cap; sequences/maps cap at 80 items with `truncated` / `truncation_details`). UObjects serialize as `{"uobject": "<path>", "label": "..."}` and Mineprep handles as `{"handle": "<class>", "target": ...}`. For >80 items, store plain paths in a variable and slice across calls.
- **Log window fallback**: if `logs` is flagged `log_window_limit`, the 20k-entry in-memory log buffer wrapped before the call's marker.
- **Reload**: after editing `mineprep/` or reloadable mods, call `mineprep.reload()` ([api.md](api.md#reload)). After editing `mcptools.py` itself, run `importlib.reload(mcptools); mcptools.register()` (or restart the editor).
- **Blocking**: never block the game thread with `time.sleep`. Native `unreal.EditorDialog`, file pickers, and async-callback prompts wait until dismissed (synchronous `run` auto-answers `mineprep.panic()` / `dialog()` — see below).

### Non-interactive Mineprep prompts

Synchronous `run` temporarily sets `mcvars.PyUseDialogDefaults = True` (restored in `finally`), so `mineprep.panic()` defaults to No (raises) and `mineprep.dialog()` defaults to Yes (`True`), logging a warning. Check destructive overwrite/uninstall intent before triggering `dialog()`. Async callbacks and native UE file pickers do not inherit this switch. See [api.md](api.md#warn--errors).

### Direct MCP HTTP fallback

Typical local config in `.codex/config.toml` (started via `ModelContextProtocol.StartServer` in UE):

```toml
[mcp_servers.unreal-mcp]
url = "http://127.0.0.1:8000/mcp"
```

When native MCP tools aren't exposed, use the bundled [scripts/mcp_run.py](scripts/mcp_run.py) (reads `.codex/config.toml` or `--url`, verifies project path, UTF-8 safe):

```text
python <skill>/scripts/mcp_run.py --project <project> --code "unreal.SystemLibrary.get_engine_version()"
python <skill>/scripts/mcp_run.py --project <project> --file <snippet.py> --loglevel 0
```

## Python Remote Execution (fallback)

Enable in **Edit → Editor Preferences → Plugins → Python → Python Remote Execution** (defaults: multicast `239.0.0.1:6766`, bind `127.0.0.1`; restart editor). Client module: `<UE_ENGINE_DIR>/Engine/Plugins/Experimental/PythonScriptPlugin/Content/Python/remote_execution.py`.

```python
import os, sys, time
from pathlib import Path

re_py = Path(os.environ['UE_ENGINE_DIR']) / 'Engine/Plugins/Experimental/PythonScriptPlugin/Content/Python'
sys.path.insert(0, str(re_py))
import remote_execution as remote

def ue_run(code: str, *, node_id: str, exec_mode=None, command_port=None):
    cfg = remote.RemoteExecutionConfig()
    if command_port is not None:
        cfg.command_endpoint = ('127.0.0.1', command_port)
    client = remote.RemoteExecution(cfg)
    client.start()
    try:
        for _ in range(15):
            time.sleep(0.3)
            if any(n['node_id'] == node_id for n in client.remote_nodes):
                break
        client.open_command_connection(node_id)
        return client.run_command(code, exec_mode=exec_mode or remote.MODE_EXEC_FILE)
    finally:
        client.stop()
```

- Verify `node_id` matches the target project before mutating assets. On Windows `WinError 10013`, pick a free non-excluded TCP `command_port`.
- Use `MODE_EXEC_FILE` for multi-line scripts; read snippets as UTF-8 from a file (avoid GBK `cmd.exe` stdin issues) and keep printed output concise.

## Remote-debug UI panels

`Layout` joins `WidgetsCache` when `public=True` or `mcvars.DebugMode` is enabled (Mods default `_public_=False`):

1. Set `mcvars.DebugMode = True` before the panel draws (`register(True)` / `ui()` / `redraw`), then restore it in `finally`.
2. Read the cached path from the `已缓存 mineprep.panel('<path>')` log and pass that exact path to `mineprep.panel(...)`. (Avoid empty `mineprep.panel()` under RE.)
3. Capture a visible panel with optional `unreal.mineprep.widget_screenshot(widget, path, delay=0.3)` (saves immediately, then overwrites after `delay` seconds if still visible):

```python
import mineprep, unreal
shot = unreal.Paths.project_saved_dir() + '/Screenshots/panel.png'
saved = unreal.mineprep.widget_screenshot(mineprep.panel['Mineprep'], shot)
```

## Viewport screenshot (agent can Read the png)

| Need | Method |
|------|--------|
| Quick scene view (preferred, saves PNG directly) | MCP `mcptools.PythonTools.capture_viewport` (`show_ui=false`, optional `location`/`rotation`/`output_path`) |
| Fixed-resolution PNG / MP4 | [RenderPanel presets](api.md#rendering-renderpanel) |
| Python viewport PNG | `mcptools.capture_viewport_to_file(...)` (sync) or `mineprep.screenshot(size=(1920, 1080), path=...)` (async) |
| Editor UI | MCP `CaptureEditorImage`, or `unreal.mineprep.widget_screenshot(...)` above |

## Blueprint defaults and components

See [blueprint-editing.md](../../../docs/blueprint-editing.md) for CDO property writes, `SubobjectDataSubsystem` child-template filtering, compile quirks, and reparenting.
