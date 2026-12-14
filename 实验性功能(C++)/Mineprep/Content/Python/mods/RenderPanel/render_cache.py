"""RenderPanel owns only short task directories under these four roots."""
import json
from pathlib import Path
import re
from secrets import token_hex
import shutil


FOLDERS = ('RenderPanelVideo', 'RenderPanelImages', 'RenderPanelStill', 'RenderPanelHDR')


def new_path(project, folder):
    root = Path(project) / 'cache' / folder
    while True:
        path = root / token_hex(4)
        if not path.exists() and not path.is_symlink():
            return path


def jobs(project):
    root = Path(project).resolve() / 'cache'
    if root.resolve() != root:
        return
    for folder in FOLDERS:
        parent = root / folder
        if not parent.is_dir() or parent.resolve() != parent:
            continue
        for path in parent.iterdir():
            if re.fullmatch('[0-9a-f]{8}', path.name) and path.is_dir() and path.resolve() == path:
                yield path


def clear(project, selected):
    # Recheck ownership after confirmation, and leave newly created jobs alone.
    for path in set(selected).intersection(jobs(project)):
        shutil.rmtree(path)


def size(path):
    return sum(file.stat().st_size for file in path.rglob('*') if file.is_file() and not file.is_symlink())


def video_name(path):
    if path.parent.name != 'RenderPanelVideo':
        return ''
    try:
        source = json.loads((path / 'source.json').read_text(encoding='utf-8'))
        return Path(source['name']).name
    except (OSError, ValueError, TypeError, KeyError):
        # Even an interrupted metadata write must leave the directory accessible.
        return ''


def display_size(n):
    if n >= 1024**3:
        return f'{n / 1024**3:.2f} GiB'
    if n >= 1024**2:
        return f'{n / 1024**2:.1f} MiB'
    return f'{(n + 1023) // 1024} KiB'
