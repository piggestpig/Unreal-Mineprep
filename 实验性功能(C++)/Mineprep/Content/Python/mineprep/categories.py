"""Minecraft surface categories shared by handle filters and scene preparation."""
from fnmatch import fnmatchcase
from functools import lru_cache
import json
from pathlib import Path
import re


_NAMES = frozenset(('plants', 'leaves', 'water', 'lava', 'glass', 'emissive', 'billboards', 'cross'))
_CROSS = {'cross', 'tinted_cross', 'cross_emissive'}
_BILLBOARDS = _CROSS | {'crop', 'template_seagrass'}
WATER_IDS = frozenset('minecraft:block/' + name for name in ('water', 'flowing_water', 'water_still', 'water_flow'))
_NON_PLANTS = {'cobweb', 'amethyst_cluster', 'ice_crystal'}
_MODEL_ALIASES = {'bamboo_stage0': 'bamboo_sapling', 'firefly_bush_emissive': 'firefly_bush',
                  'open_eyeblossom_emissive': 'open_eyeblossom'}
# Texture names whose block models carry a stage or a count suffix.
_PLANTS = {
    'melon_stem', 'attached_melon_stem', 'pumpkin_stem', 'attached_pumpkin_stem',
    'pink_petals', 'pink_petals_stem', 'wildflowers', 'wildflowers_stem',
    'sunflower_top', 'sunflower_front', 'sunflower_back', 'firefly_bush_emissive',
    'open_eyeblossom_emissive', 'vine', 'glow_lichen',
}


@lru_cache(maxsize=4096)
def _parent(name, models):
    name = _MODEL_ALIASES.get(name, name)
    if not re.fullmatch(r'[a-z0-9_-]+', name):
        return ''
    try:
        data = json.loads((Path(models) / (name + '.json')).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return ''
    parent = data.get('parent') if isinstance(data, dict) else None
    if not isinstance(parent, str):
        return ''
    return parent.removeprefix('minecraft:').removeprefix('block/')


def is_leaves(identity):
    if not identity or not identity.startswith('minecraft:block/'):
        return False
    name = identity.rsplit('/', 1)[-1]
    return name == 'leaves' or name.endswith('_leaves')


def is_billboard(identity, models):
    return bool(identity and identity.startswith('minecraft:block/')
                and _parent(identity.split('/', 1)[1], models) in _BILLBOARDS)


def classify(identity, models, emit=()):
    """Classify an MC texture ID. Model shape alone does not imply plant collision."""
    if not identity or not identity.startswith('minecraft:block/'):
        return frozenset()
    name = identity.split('/', 1)[1]
    found = set()
    if is_leaves(identity):
        found.add('leaves')
    if identity in WATER_IDS:
        found.add('water')
    if name in ('lava', 'flowing_lava', 'lava_still', 'lava_flow'):
        found.add('lava')
    if name in ('glass', 'glass_pane', 'glass_pane_top', 'tinted_glass') or name.endswith(
            ('_stained_glass', '_stained_glass_pane', '_stained_glass_pane_top')):
        found.add('glass')
    parent = _parent(name, models)
    if parent in _CROSS:
        found.add('cross')
    if parent in _BILLBOARDS:
        found.add('billboards')
        if name not in _NON_PLANTS and not name.endswith(('_amethyst_bud', '_coral')):
            found.add('plants')
    if name in _PLANTS or name.startswith('pitcher_crop_'):
        found.add('plants')
    if name in ('glow_lichen', 'firefly_bush', 'open_eyeblossom') or name.endswith('_emissive') or name in emit or any(
            fnmatchcase(name, pattern) for pattern in emit if '*' in pattern or '?' in pattern):
        found.add('emissive')
    return frozenset(found)


def matcher(patterns):
    """One call is a union. Reject misspelled groups even on empty selections."""
    if not patterns:
        raise ValueError('Expected at least one Minecraft category or texture ID')
    groups, ids = set(), []
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError(f'Invalid Minecraft filter: {pattern!r}')
        key = pattern.strip().lower()
        if key in _NAMES:
            groups.add(key)
        elif any(ch in key for ch in '*?') or re.fullmatch(r'[\w.-]+:[\w./-]+', key):
            ids.append(key)
        else:
            raise ValueError(f'Unknown Minecraft category {key!r}. Available: {sorted(_NAMES)}')

    def matches(identity, categories):
        return bool(groups.intersection(categories) or (identity and any(
            fnmatchcase(identity if ':' in pattern else identity.rsplit('/', 1)[-1], pattern)
            for pattern in ids)))

    return matches
