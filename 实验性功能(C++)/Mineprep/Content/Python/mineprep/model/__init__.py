"""Model recipes, GLB codecs, micro-bevel, shader collections, and editor asset output.

Submodules:
  - glb      : Pure-Python GLB 2.0 codecs, rigid mesh encoding, edit-rig helpers, asset paths.
  - bevel    : Pure-Python watertight box/GLB micro-bevel engine.
  - shaders  : LowPolyModel HLSL sampler constants and TextureCollection/MIC material cache.
  - lowpoly  : LowPolyModel recipe and Unreal ISM placement/update.
  - skeletal : SkeletalModel rigid-box recipe, per-face PNG UV layout, GLB export, and bake.
  - assets   : Editor-side skinned GLB import and material publishing (Unreal Editor only).
"""

from .glb import (
    RigidMesh,
    cache_model_source,
    clean_asset_name,
    embedded_base_color_surfaces,
    encode_rigid_glb,
    glb_bone_bounds,
    humanoid_edit_glb,
    model_destination,
    pack_glb,
    quadruped_edit_glb,
    read_glb,
    validate_game_path,
)
from .lowpoly import LowPolyModel
from .shaders import COLOR_MATERIAL
from .skeletal import SkeletalModel

__all__ = [
    'COLOR_MATERIAL',
    'LowPolyModel',
    'RigidMesh',
    'SkeletalModel',
    'cache_model_source',
    'clean_asset_name',
    'embedded_base_color_surfaces',
    'encode_rigid_glb',
    'glb_bone_bounds',
    'humanoid_edit_glb',
    'model_destination',
    'pack_glb',
    'quadruped_edit_glb',
    'read_glb',
    'validate_game_path',
]
