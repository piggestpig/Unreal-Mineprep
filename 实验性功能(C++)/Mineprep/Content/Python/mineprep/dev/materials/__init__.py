"""Explicit editor-only material master rebuilds. Each operation saves the requested master in place."""


def build_face2d(destination=None):
    from .face import ensure_face2d_material
    from ...mob.face.protocol import FACE2D_CORE_MATERIAL
    return ensure_face2d_material(destination or FACE2D_CORE_MATERIAL, rebuild=True)


def build_face3d(destination=None):
    from .face import ensure_face3d_material
    from ...mob.face.protocol import FACE3D_CORE_MATERIAL
    return ensure_face3d_material(destination or FACE3D_CORE_MATERIAL, rebuild=True)


def build_cloud_mesh(destination=None, **kwargs):
    from .cloud import CLOUD_MESH_PATH, build_cloud_mesh as _build
    return _build(destination or CLOUD_MESH_PATH, **kwargs)


def build_cloud_material(destination=None, **kwargs):
    from .cloud import CLOUD_MATERIAL_PATH, build_cloud_material as _build
    return _build(destination or CLOUD_MATERIAL_PATH, **kwargs)


def build_cloud(**kwargs):
    from .cloud import build_cloud as _build
    return _build(**kwargs)


def build_all():
    """Rebuild all shipped master materials managed by mineprep.dev.materials."""
    return build_face2d(), build_face3d(), build_cloud_material()
