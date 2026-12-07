"""多生物模板合并、自动命名、配方标识与骨骼映射。"""
from collections import Counter
from dataclasses import replace
import hashlib
import json
import math
from mineprep.model import clean_asset_name as clean_name, model_destination as destination
from .geometry import MeshData, build_geometry
from .skin import alpha_reader
from . import names

DEFAULT_SAVE_PATH = '/Game/mc/entity/'


def automatic_name(entries, face_mode='none', bend_mode='none', bevel=0.0, extrude_mode='none'):
    seen, words = set(), []
    for entry in entries:
        for word in clean_name(entry.id).split('_'):
            words.append('' if word in seen else word)
            seen.add(word)
    base = '_'.join(words).strip('_')[:90]
    if base and len(entries) == 1:
        suffixes = []
        if bend_mode in ('smooth', 'sharp', 'segment'):
            suffixes.append(bend_mode.capitalize())
        if face_mode in ('2d', '3d'):
            suffixes.append(face_mode.upper())
        if float(bevel or 0.0) > 0.0:
            suffixes.append('Bevel')
        if extrude_mode == 'all':
            suffixes.append('Extrude')
        elif extrude_mode == 'head':
            suffixes.append('ExtrudeHead')
        elif extrude_mode == 'body':
            suffixes.append('ExtrudeBody')
        if suffixes:
            return base + '_' + '_'.join(suffixes)
    return base


def recipe(entries, expansion, random_scale=0., bevel=0.0):
    if not math.isfinite(expansion) or expansion < 0:
        raise ValueError('Invalid expansion')
    if not math.isfinite(random_scale) or random_scale < 0:
        raise ValueError('Invalid random scale')
    bevel = round(float(bevel or 0.0), 4)
    if len(entries) == 1 and random_scale == 0 and bevel == 0.0:
        return entries[0].key
    payload = {'entries':[e.key for e in entries], 'expansion':round(expansion,8)}
    if random_scale:
        payload['random'] = round(random_scale, 8)
    if bevel > 0.0:
        payload['bevel'] = bevel
    return json.dumps(payload, separators=(',',':'))


def aggregate_entry(entries, name, expansion, random_scale=0., bevel=0.0):
    display = ' + '.join(e.name for e in entries)
    return replace(entries[0], id=name, name=display,
                   key=recipe(entries, expansion, random_scale, bevel), model=' + '.join(e.model for e in entries),
                   translations=names.translations(display),
                   search_text=names.normalize(name + ' ' + ' '.join(e.search_text for e in entries)))


def combine(entries, models, skins, expansion, random_scale=0.):
    """按选择顺序合并多个生物模板的几何与骨骼；同名骨骼优先保留首个模板的定义，并返回冲突列表。"""
    if not entries or len(entries) != len(models) or len(entries) != len(skins):
        raise ValueError('Composition requires one model and skin per selection')
    out, conflicts, bones, slots = MeshData(), [], {}, {}
    for source, (entry,model,raw) in enumerate(zip(entries,models,skins)):
        geo = build_geometry(model, alpha_reader(raw) if raw else None, source*expansion, random_scale)
        counts = Counter(p['name'].casefold() for p in geo.parts)
        paths, occurrences, remap = {}, {}, {}
        for i,part in enumerate(geo.parts):
            parent = remap.get(part['parent'], -1)
            leaf = part['name'].casefold()
            path = paths.get(part['parent'], ()) + (leaf,)
            paths[i] = path
            # 同一模板内若存在同名部位，按完整层级路径与出现次序区分
            identity = ('name',leaf) if counts[leaf] == 1 else ('path',path)
            occurrence = occurrences.get(identity, 0)
            occurrences[identity] = occurrence+1
            identity = (identity,occurrence)
            if identity in bones:
                target = bones[identity]
                canonical = out.parts[target]
                same_matrix = all(abs(a-b)<1e-5 for ar,br in zip(canonical['matrix'],part['matrix']) for a,b in zip(ar,br))
                if parent != canonical['parent'] or not same_matrix:
                    conflicts.append(entry.name+': '+part['name'])
            else:
                target = len(out.parts)
                bones[identity] = target
                out.parts.append(dict(part, parent=parent))
            remap[i] = target
        digest = hashlib.sha256(raw).hexdigest() if raw else 'neutral'
        material_key = digest
        if material_key not in slots:
            slots[material_key] = len(out.materials)
            out.materials.append(dict(source=source, digest=digest))
        slot = slots[material_key]
        base = len(out.vertices)
        out.vertices.extend(geo.vertices)
        out.uv.extend(geo.uv)
        out.normals.extend(geo.normals)
        out.vertex_parts.extend(remap[p] for p in geo.vertex_parts)
        out.triangles.extend(tuple(base+i for i in tri) for tri in geo.triangles)
        out.groups.extend(remap[p] for p in geo.groups)
        out.triangle_materials.extend([slot]*len(geo.triangles))
        out.warnings.extend(geo.warnings)
    out.warnings = list(dict.fromkeys(out.warnings))
    return out, list(dict.fromkeys(conflicts))
