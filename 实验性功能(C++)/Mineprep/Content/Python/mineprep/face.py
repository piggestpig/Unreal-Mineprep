"""Public compatibility entry for the Minecraft face tools in mineprep.mob.face."""
from .mob import face as _face
from .mob.face import __all__ as __all__


def __getattr__(name):
    return getattr(_face, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_face)))
