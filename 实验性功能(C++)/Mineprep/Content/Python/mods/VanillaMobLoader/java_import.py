"""Publish a packaged Java GLB with catalog identity."""

import hashlib
import json

from mineprep.model.bevel import BEVEL_META_WIDTH
from mineprep.model.assets import RECIPE, SOURCE, publish_skinned_glb
from .extrude import EXTRUDE_META_MODE, apply_two_sided_override, normalize_extrude_mode
from .importer import ENTRIES

SOURCE_HASH = 'VanillaMobLoader.SourceHash'


def build(entry, keys, target, path, version, *, recipe, shared_materials=None,
          face_spec=None, register_curves=(), face_options=None, bevel=0.0, extrude_mode='none'):
    extrude_mode = normalize_extrude_mode(extrude_mode)
    meta = {
        'VanillaMobLoader.Version': version,
        'VanillaMobLoader.Model': path.name,
        'VanillaMobLoader.Name': entry.name,
        SOURCE_HASH: hashlib.sha256(path.read_bytes()).hexdigest(),
        BEVEL_META_WIDTH: f'{float(bevel):.4g}' if float(bevel or 0.0) > 0.0 else '',
        EXTRUDE_META_MODE: extrude_mode if extrude_mode != 'none' else '',
    }
    mesh = publish_skinned_glb(
        target, path, owner={SOURCE: 'java_glb', RECIPE: recipe, ENTRIES: json.dumps(keys)},
        metadata=meta,
        allow_pose_change=True,
        shared_materials=shared_materials,
        face_spec=face_spec,
        register_curves=register_curves,
        face_options=face_options,
    )
    if mesh is not None and extrude_mode != 'none':
        apply_two_sided_override(mesh, False)
    return mesh
