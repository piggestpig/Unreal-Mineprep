"""Match installed Java models to exact CEM catalog entries."""

import json
from pathlib import Path


HUMANOIDS = frozenset({
    'bogged.glb', 'copper_golem.glb', 'drowned.glb', 'drowned_baby.glb', 'enderman.glb',
    'evoker.glb', 'husk.glb', 'husk_baby.glb', 'illusioner.glb', 'iron_golem.glb',
    'parched.glb', 'piglin.glb', 'piglin_baby.glb', 'piglin_brute.glb',
    'pillager.glb', 'player.glb', 'player_slim.glb', 'skeleton.glb', 'stray.glb',
    'villager.glb', 'villager_baby.glb', 'vindicator.glb', 'wandering_trader.glb',
    'witch.glb', 'wither_skeleton.glb', 'zombie.glb', 'zombie_baby.glb',
    'zombie_villager.glb', 'zombie_villager_baby.glb',
    'zombified_piglin.glb', 'zombified_piglin_baby.glb',
})

QUADRUPEDS = frozenset({
    'armadillo.glb', 'armadillo_baby.glb', 'camel.glb', 'camel_baby.glb',
    'cat.glb', 'cat_baby.glb', 'cow.glb', 'cow_baby.glb',
    'fox.glb', 'fox_baby.glb', 'goat.glb', 'goat_baby.glb',
    'hoglin.glb', 'hoglin_baby.glb', 'horse.glb', 'horse_baby.glb',
    'llama.glb', 'llama_baby.glb', 'mooshroom.glb', 'mooshroom_baby.glb',
    'ocelot.glb', 'ocelot_baby.glb', 'panda.glb', 'panda_baby.glb',
    'pig.glb', 'pig_baby.glb', 'polar_bear.glb', 'polar_bear_baby.glb',
    'ravager.glb', 'sheep.glb', 'sheep_baby.glb',
    'turtle.glb', 'turtle_baby.glb', 'wolf.glb', 'wolf_baby.glb',
    'zoglin.glb', 'zoglin_baby.glb',
})


def edit_profile(filename):
    """Return the editing rig profile name for a Java GLB filename, or None."""
    if filename in HUMANOIDS:
        return 'biped'
    if filename in QUADRUPEDS:
        return 'quadruped_edit'
    return None


def find(entries, root, prefer_java):
    if not prefer_java or not root or len(entries) != 1:
        return None
    manifest = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))
    filename = manifest['models'].get(entries[0].key)
    if filename is None:
        return None
    path = Path(root) / filename
    try:
        if path.is_absolute() and path.is_file():
            return path, manifest['version']
    except OSError:
        return None


def face_spec_for(path: Path):
    """Return the configured facial template (refined against embedded PNG) for a Java GLB, or None."""
    from mineprep.mob.face import get_face_spec
    from mineprep.model import embedded_base_color_surfaces

    base_spec = get_face_spec(path.stem)
    if base_spec is None:
        return None
    raw = path.read_bytes()
    surfs = embedded_base_color_surfaces(raw)
    surf_mat = base_spec.get('surface_material')
    chosen = surfs.get(surf_mat) if surf_mat else None
    if chosen is None and surfs:
        chosen = next(iter(surfs.values()))
    png = bytes(chosen[0]) if chosen else None
    return get_face_spec(path.stem, png)


def import_source(path, cache, profile=None, *, face_mode='none', face_spec=None, face_options=None,
                  bend_mode='none', bevel=0.0, extrude_mode='none'):
    """Keep the imported GLB version available for reimport and later splitting."""
    from mineprep.model.bevel import DEFAULT_OVERLAY_BONES, bevel_glb, normalize_bevel
    from mineprep.mob.face import normalize_face_mode, upgrade_face_glb
    from mineprep.model import cache_model_source, humanoid_edit_glb, quadruped_edit_glb
    from .bend import BEND_PROFILES, bendable_glb, normalize_bend_mode
    from .extrude import extrude_overlay_glb, normalize_extrude_mode

    face_mode = normalize_face_mode(face_mode)
    bend_mode = normalize_bend_mode(bend_mode)
    bevel_px = normalize_bevel(bevel)
    extrude_mode = normalize_extrude_mode(extrude_mode)
    builders = {
        'biped': ('humanoid_edit', humanoid_edit_glb),
        'quadruped_edit': ('quadruped_edit', quadruped_edit_glb),
    }
    try:
        data = path.read_bytes()
        folder = 'java'
        if profile is not None:
            if profile not in builders:
                raise ValueError(f'Unknown edit rig profile: {profile}')
            folder, build = builders[profile]
            data = build(data)
        # Bevel clean solid 6-face boxes BEFORE extrude, face & bend so Face2D/Face3D fit watertightly
        # inside the beveled front quad and bendable_glb slices vertical strips cleanly.
        if bevel_px > 0.0:
            data = bevel_glb(
                data,
                bevel_px=bevel_px,
                exclude_bones=DEFAULT_OVERLAY_BONES,
                skip_transparent_boxes=True,
                normal_mode='smooth',
            )
            folder = f'{folder}_bevel_{int(round(bevel_px * 1000)):03d}'
        if extrude_mode != 'none':
            data = extrude_overlay_glb(data, mode=extrude_mode)
            folder = f'{folder}_extrude_{extrude_mode}'
        # Upgrade face before procedural bend so `upgrade_face_glb` operates on unmodified single-weight quads
        # and never flattens smooth-bend dual bone weights (while `bendable_glb` preserves face morphs/colors).
        if face_mode != 'none' and face_spec is not None:
            data = upgrade_face_glb(data, face_spec, mode=face_mode, options=face_options)
            folder = f'{folder}_face_{face_mode}'
        if bend_mode != 'none' and profile in BEND_PROFILES:
            data = bendable_glb(data, profile=profile, mode=bend_mode)
            folder = f'{folder}_bend_{bend_mode}'
        directory = Path(cache).resolve() / 'resources' / 'generated' / folder
        return cache_model_source(directory, path.name, data)
    except Exception as exc:
        raise ValueError(f'{path}: {exc}') from exc


def split_source(path, cache, *, face_mode='none', face_spec=None, face_options=None,
                 bend_mode='none', bevel=0.0, extrude_mode='none'):
    from mineprep.model.bevel import normalize_bevel
    from mineprep.mob.face import normalize_face_mode, upgrade_face_glb
    from mineprep.model import cache_model_source
    from .bend import normalize_bend_mode
    from .extrude import normalize_extrude_mode
    from .gltf import split_head

    face_mode = normalize_face_mode(face_mode)
    bend_mode = normalize_bend_mode(bend_mode)
    bevel_px = normalize_bevel(bevel)
    extrude_mode = normalize_extrude_mode(extrude_mode)
    parts = split_head(path.read_bytes())
    folder = 'head_split'
    if bevel_px > 0.0:
        folder = f'{folder}_bevel_{int(round(bevel_px * 1000)):03d}'
    if extrude_mode != 'none':
        folder = f'{folder}_extrude_{extrude_mode}'
    if bend_mode != 'none':
        folder = f'{folder}_bend_{bend_mode}'
    if face_mode != 'none' and face_spec is not None:
        parts['head'] = upgrade_face_glb(parts['head'], face_spec, mode=face_mode, options=face_options)
        folder = f'{folder}_face_{face_mode}'
    directory = Path(cache) / 'resources' / 'generated' / folder
    return {part: cache_model_source(directory, path.stem + '_' + part + '.glb', data)
            for part, data in parts.items()}
