"""Inject EditorShortcuts custom Python shortcuts & listing into `mineprep.editor_tools`."""
from mineprep.mixin import inject


@inject('editor_tools.list_hotkeys')
def _list_editor_shortcuts(next_call):
    from mods.EditorShortcuts.ops import get_shortcuts

    merged = dict(next_call() or {})
    merged.update(get_shortcuts())
    return merged


@inject('editor_tools.execute_hotkey')
def _execute_editor_shortcut(next_call, name: str):
    from mods.EditorShortcuts.ops import execute_shortcut, get_item

    if get_item(name).get('code', '').strip():
        execute_shortcut(str(name))
        return None
    return next_call(str(name))
