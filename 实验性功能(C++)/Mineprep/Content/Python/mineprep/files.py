"""File operations usable offline and on workers without loading Unreal."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_write(path: str | os.PathLike, data: str | bytes) -> None:
    """Replace one file after writing it completely. Text uses UTF-8 and preserves line endings."""
    if isinstance(data, str):
        data = data.encode('utf-8')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=path.parent, prefix='', suffix='.tmp', delete=False)
    try:
        with temp:
            temp.write(data)
        os.replace(temp.name, path)
    except BaseException:
        Path(temp.name).unlink(missing_ok=True)
        raise
