"""Pure-Python universal pre-sliced 3D extruded overlay layers for VanillaMobLoader Java GLBs.

Replaces hollow zero-thickness overlay shells (`hat`, `jacket`, `left_sleeve`, `right_sleeve`,
`left_pants`, `right_pants`) with pre-sliced single-sided pixel-boundary quads (~2,160 tris total
for a full 64x64 player). Paired with `TwoSided = False` override on the Masked skin material
instance, swapping or painting ANY 64x64 skin texture updates real 3D extruded hair, glasses,
collars, cuffs, and hems instantaneously with zero re-import and zero custom HLSL shaders.
"""
from __future__ import annotations

import copy
from io import BytesIO
import math
import struct

from mineprep.bevel import (
    DEFAULT_OVERLAY_BONES,
    MC_PIXEL_METERS,
    _decode_rows,
    _vcross,
    _vdot,
    _vlen,
    _vnorm,
    _vsub,
)
from mineprep.model import pack_glb, read_glb

EXTRUDE_MODES = ('none', 'all', 'head', 'body')
EXTRUDE_META_MODE = 'Mineprep.ExtrudeMode'

HEAD_OVERLAY_BONES = frozenset({'hat'})
BODY_OVERLAY_BONES = frozenset({'jacket', 'left_sleeve', 'right_sleeve', 'left_pants', 'right_pants'})
ALL_OVERLAY_BONES = HEAD_OVERLAY_BONES | BODY_OVERLAY_BONES

OVERLAY_TO_INNER: dict[str, str] = {
    'hat': 'head',
    'jacket': 'body',
    'left_sleeve': 'left_arm',
    'right_sleeve': 'right_arm',
    'left_pants': 'left_leg',
    'right_pants': 'right_leg',
}

DEFAULT_FALLBACK_THICKNESS_PX: dict[str, float] = {
    'hat': 0.50,
    'jacket': 0.25,
    'left_sleeve': 0.25,
    'right_sleeve': 0.25,
    'left_pants': 0.25,
    'right_pants': 0.25,
}


def normalize_extrude_mode(value) -> str:
    """Normalize UI/API extrude option to one of 'none' | 'all' | 'head' | 'body'."""
    if value is None or value is False:
        return 'none'
    if value is True:
        return 'all'
    key = str(value).strip().lower()
    if key in ('', 'none', 'off', 'false', '0'):
        return 'none'
    if key in ('all', 'both', 'full', 'true', '1'):
        return 'all'
    if key in ('head', 'hat'):
        return 'head'
    if key in ('body', 'limbs', 'clothes'):
        return 'body'
    raise ValueError(f"extrude must be one of ('none', 'all', 'head', 'body'), got {value!r}")


def overlay_bones_for_mode(mode: str) -> frozenset[str]:
    mode = normalize_extrude_mode(mode)
    if mode == 'all':
        return ALL_OVERLAY_BONES
    if mode == 'head':
        return HEAD_OVERLAY_BONES
    if mode == 'body':
        return BODY_OVERLAY_BONES
    return frozenset()


def glb_has_overlay_bones(data: bytes, mode: str) -> bool:
    """Return True if the GLB skin contains at least one overlay bone targeted by `mode`."""
    target = overlay_bones_for_mode(mode)
    if not target:
        return False
    doc, _blob = read_glb(data)
    skins = doc.get('skins') or []
    nodes = doc.get('nodes') or []
    if not skins:
        return False
    joints = skins[0].get('joints') or []
    names = {str(nodes[j].get('name', '')).lower() for j in joints if j < len(nodes)}
    return bool(names & target)


def _prim_tex_size(doc: dict, blob: bytes, prim: dict) -> tuple[int, int]:
    """Read (width, height) of a primitive's baseColorTexture PNG if embedded, else (64, 64)."""
    try:
        mat_idx = prim.get('material')
        if mat_idx is None:
            return (64, 64)
        mat = doc['materials'][mat_idx]
        tex_idx = mat.get('pbrMetallicRoughness', {}).get('baseColorTexture', {}).get('index')
        if tex_idx is None:
            return (64, 64)
        img = doc['images'][doc['textures'][tex_idx]['source']]
        bv = doc['bufferViews'][img['bufferView']]
        start = bv.get('byteOffset', 0)
        end = start + bv['byteLength']
        from PIL import Image
        with Image.open(BytesIO(blob[start:end])) as im:
            return (int(im.width), int(im.height))
    except Exception:
        return (64, 64)


def _vadd(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vmul(a, s: float):
    return (a[0] * s, a[1] * s, a[2] * s)


def _lerp2(a, b, t: float):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _lerp3(a, b, t: float):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _bilerp(c00, c10, c11, c01, s: float, t: float):
    lo = _lerp3(c00, c10, s) if len(c00) == 3 else _lerp2(c00, c10, s)
    hi = _lerp3(c01, c11, s) if len(c01) == 3 else _lerp2(c01, c11, s)
    return _lerp3(lo, hi, t) if len(c00) == 3 else _lerp2(lo, hi, t)


def _extract_box_faces(tris, positions, normals, uvs):
    """Extract the 6 rectangular face quads of a 12-triangle axis-aligned box."""
    if len(tris) != 12:
        return None
    by_dir: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    for a, b, c in tris:
        n = _vnorm(_vcross(_vsub(positions[b], positions[a]), _vsub(positions[c], positions[a])))
        if _vlen(n) < 1e-6:
            return None
        ax = max(range(3), key=lambda k: abs(n[k]))
        if abs(n[ax]) < 0.99:
            return None
        sgn = 1 if n[ax] > 0 else -1
        by_dir.setdefault((ax, sgn), []).append((a, b, c))
    if len(by_dir) != 6 or any(len(v) != 2 for v in by_dir.values()):
        return None

    faces = {}
    for (axis, sign), ftris in by_dir.items():
        unique = {}
        for tri in ftris:
            for vi in tri:
                p = positions[vi]
                key = (round(p[0], 5), round(p[1], 5), round(p[2], 5))
                unique.setdefault(key, (p, uvs[vi]))
        if len(unique) != 4:
            return None
        corners = list(unique.values())
        other = [k for k in range(3) if k != axis]
        t1, t2 = other[0], other[1]
        n_vec = [0.0, 0.0, 0.0]
        n_vec[axis] = float(sign)
        e1 = [0.0, 0.0, 0.0]
        e1[t1] = 1.0
        e2 = [0.0, 0.0, 0.0]
        e2[t2] = 1.0
        if _vdot(_vcross(tuple(e1), tuple(e2)), tuple(n_vec)) < 0:
            t1, t2 = t2, t1

        c1_vals = sorted(c[0][t1] for c in corners)
        c2_vals = sorted(c[0][t2] for c in corners)
        mid1 = 0.5 * (c1_vals[0] + c1_vals[-1])
        mid2 = 0.5 * (c2_vals[0] + c2_vals[-1])
        grid = {}
        for p, uv in corners:
            i1 = 1 if p[t1] >= mid1 else 0
            i2 = 1 if p[t2] >= mid2 else 0
            grid[(i1, i2)] = (p, uv)
        if len(grid) != 4:
            return None
        p00, uv00 = grid[(0, 0)]
        p10, uv10 = grid[(1, 0)]
        p11, uv11 = grid[(1, 1)]
        p01, uv01 = grid[(0, 1)]
        faces[(axis, sign)] = (p00, p10, p11, p01, uv00, uv10, uv11, uv01, tuple(n_vec))
    return faces


def _emit_quad(out_pos, out_nrm, out_uv, out_idx, pts, uvs, normal):
    base = len(out_pos)
    for p, uv in zip(pts, uvs):
        out_pos.append(p)
        out_nrm.append(normal)
        out_uv.append(uv)
    out_idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))


def extrude_overlay_box(
    faces: dict,
    *,
    tex_size: tuple[int, int] = (64, 64),
    thickness_by_face: dict[tuple[int, int], float],
    embed_m: float = 0.04 * MC_PIXEL_METERS,
    include_inner_backface: bool = True,
    avoid_mid_y_plane: float | None = None,
) -> tuple[list, list, list, list]:
    """Generate universal single-sided pre-sliced 3D voxel extrusion quads for a 6-face overlay box.

    When `avoid_mid_y_plane` is provided (for bendable limbs/torso), any horizontal slice landing
    coplanar with that Y bend plane is nudged slightly toward its owning pixel side (`+-0.002`) so
    `bend.py`'s `*_miter` bone never captures a flat horizontal pixel wall and stretches it out of
    the elbow/knee crease.
    """
    tw, th = int(tex_size[0]), int(tex_size[1])
    out_pos: list[tuple[float, float, float]] = []
    out_nrm: list[tuple[float, float, float]] = []
    out_uv: list[tuple[float, float]] = []
    out_idx: list[int] = []

    for (axis, sign), (p00, p10, p11, p01, uv00, uv10, uv11, uv01, n_vec) in faces.items():
        du_s = (uv10[0] - uv00[0]) * tw
        dv_s = (uv10[1] - uv00[1]) * th
        du_t = (uv01[0] - uv00[0]) * tw
        dv_t = (uv01[1] - uv00[1]) * th
        cols = max(1, int(round(math.hypot(du_s, dv_s))))
        rows = max(1, int(round(math.hypot(du_t, dv_t))))

        # Subtle axis-ranked offset so orthogonal cube faces NEVER coplanar Z-fight at the 12 edges
        shift_n = 0.00015 * axis
        inset_t = 0.00012 * (axis + 1)

        t_u = _vnorm(_vsub(p10, p00))
        t_v = _vnorm(_vsub(p01, p00))
        c00 = _vadd(_vadd(_vadd(p00, _vmul(n_vec, shift_n)), _vmul(t_u, inset_t)), _vmul(t_v, inset_t))
        c10 = _vadd(_vadd(_vadd(p10, _vmul(n_vec, shift_n)), _vmul(t_u, -inset_t)), _vmul(t_v, inset_t))
        c11 = _vadd(_vadd(_vadd(p11, _vmul(n_vec, shift_n)), _vmul(t_u, -inset_t)), _vmul(t_v, -inset_t))
        c01 = _vadd(_vadd(_vadd(p01, _vmul(n_vec, shift_n)), _vmul(t_u, inset_t)), _vmul(t_v, -inset_t))

        thick = max(0.002, float(thickness_by_face[(axis, sign)]) + float(embed_m))
        in_offset = _vmul(n_vec, -thick)

        def p_out(s: float, t: float):
            return _bilerp(c00, c10, c11, c01, s, t)

        def p_in(s: float, t: float):
            return _vadd(_bilerp(c00, c10, c11, c01, s, t), in_offset)

        def uv_at(s: float, t: float):
            return _bilerp(uv00, uv10, uv11, uv01, s, t)

        neg_n = _vmul(n_vec, -1.0)
        neg_tu = _vmul(t_u, -1.0)
        neg_tv = _vmul(t_v, -1.0)

        # 1) Outer face (+N)
        _emit_quad(
            out_pos, out_nrm, out_uv, out_idx,
            (c00, c10, c11, c01),
            (uv00, uv10, uv11, uv01),
            n_vec,
        )
        # 2) Inner backing face (-N) so overhanging bangs/cuffs stay solid from underneath
        if include_inner_backface:
            _emit_quad(
                out_pos, out_nrm, out_uv, out_idx,
                (p_in(0.0, 0.0), p_in(0.0, 1.0), p_in(1.0, 1.0), p_in(1.0, 0.0)),
                (uv00, uv01, uv11, uv10),
                neg_n,
            )

        def _nudge_if_mid_y(param: float, towards_center: float, is_u_axis: bool) -> float:
            if avoid_mid_y_plane is None:
                return param
            # Only horizontal walls whose normal aligns with glTF +Y/-Y can be coplanar with `y = mid`
            dir_vec = t_u if is_u_axis else t_v
            if abs(dir_vec[1]) < 0.9:
                return param
            sample = p_out(param, 0.5) if is_u_axis else p_out(0.5, param)
            if abs(sample[1] - avoid_mid_y_plane) < 0.0015:
                step = 0.003 * (1.0 if towards_center > param else -1.0)
                return param + step
            return param

        # 3) Column side-wall slice pairs (+T_u and -T_u)
        for i in range(cols):
            s_mid = (i + 0.5) / cols
            s_l = _nudge_if_mid_y(i / cols, s_mid, True)
            s_r = _nudge_if_mid_y((i + 1) / cols, s_mid, True)
            uv_b = uv_at(s_mid, 0.0)
            uv_t = uv_at(s_mid, 1.0)
            _emit_quad(
                out_pos, out_nrm, out_uv, out_idx,
                (p_out(s_r, 0.0), p_in(s_r, 0.0), p_in(s_r, 1.0), p_out(s_r, 1.0)),
                (uv_b, uv_b, uv_t, uv_t),
                t_u,
            )
            _emit_quad(
                out_pos, out_nrm, out_uv, out_idx,
                (p_in(s_l, 0.0), p_out(s_l, 0.0), p_out(s_l, 1.0), p_in(s_l, 1.0)),
                (uv_b, uv_b, uv_t, uv_t),
                neg_tu,
            )

        # 4) Row side-wall slice pairs (+T_v and -T_v)
        for j in range(rows):
            t_mid = (j + 0.5) / rows
            t_b = _nudge_if_mid_y(j / rows, t_mid, False)
            t_t = _nudge_if_mid_y((j + 1) / rows, t_mid, False)
            uv_l = uv_at(0.0, t_mid)
            uv_r = uv_at(1.0, t_mid)
            _emit_quad(
                out_pos, out_nrm, out_uv, out_idx,
                (p_in(0.0, t_t), p_out(0.0, t_t), p_out(1.0, t_t), p_in(1.0, t_t)),
                (uv_l, uv_l, uv_r, uv_r),
                t_v,
            )
            _emit_quad(
                out_pos, out_nrm, out_uv, out_idx,
                (p_out(0.0, t_b), p_in(0.0, t_b), p_in(1.0, t_b), p_out(1.0, t_b)),
                (uv_l, uv_l, uv_r, uv_r),
                neg_tv,
            )

    return out_pos, out_nrm, out_uv, out_idx


def extrude_overlay_glb(
    data: bytes,
    *,
    mode: str = 'all',
    overlay_bones=None,
    embed_px: float = 0.04,
    include_inner_backface: bool = True,
) -> bytes:
    """Replace hollow 6-face overlay boxes in a skinned GLB with universal pre-sliced 3D voxel geometry."""
    target_bones = (
        frozenset(str(b).lower() for b in overlay_bones)
        if overlay_bones is not None
        else overlay_bones_for_mode(mode)
    )
    if not target_bones:
        return data

    doc, old_blob = read_glb(data)
    skins = doc.get('skins') or []
    meshes = doc.get('meshes') or []
    if not skins or not meshes:
        return data

    nodes = doc.get('nodes') or []
    joints = skins[0].get('joints') or []
    jnames = [str(nodes[j].get('name', '')) for j in joints]
    embed_m = float(embed_px) * MC_PIXEL_METERS

    new_doc = copy.deepcopy(doc)
    blob = bytearray(old_blob)
    views = new_doc.setdefault('bufferViews', [])
    accessors = new_doc.setdefault('accessors', [])

    def append_accessor(rows, fmt: str, component_type: int, acc_type: str, *, with_bounds: bool = False):
        if len(blob) % 4:
            blob.extend(b'\0' * (4 - (len(blob) % 4)))
        flat = [v for row in rows for v in (row if isinstance(row, (tuple, list)) else (row,))]
        raw = struct.pack(f'<{len(flat)}{fmt}', *flat)
        bv_idx = len(views)
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(raw)})
        blob.extend(raw)
        acc = {
            'bufferView': bv_idx,
            'componentType': component_type,
            'count': len(rows),
            'type': acc_type,
        }
        if with_bounds and rows:
            acc['min'] = [float(min(c)) for c in zip(*rows)]
            acc['max'] = [float(max(c)) for c in zip(*rows)]
        acc_idx = len(accessors)
        accessors.append(acc)
        return acc_idx

    changed = False
    for mi, mesh in enumerate(meshes):
        for pi, prim in enumerate(mesh.get('primitives') or []):
            attrs = prim.get('attributes') or {}
            if 'POSITION' not in attrs or 'TEXCOORD_0' not in attrs or 'JOINTS_0' not in attrs or 'indices' not in prim:
                continue
            pos = _decode_rows(doc, old_blob, attrs['POSITION'])
            nrm = _decode_rows(doc, old_blob, attrs['NORMAL']) if 'NORMAL' in attrs else [(0.0, 1.0, 0.0)] * len(pos)
            uvs = _decode_rows(doc, old_blob, attrs['TEXCOORD_0'])
            jts = _decode_rows(doc, old_blob, attrs['JOINTS_0'])
            wts = _decode_rows(doc, old_blob, attrs['WEIGHTS_0']) if 'WEIGHTS_0' in attrs else [(1.0, 0.0, 0.0, 0.0)] * len(pos)
            vcol = _decode_rows(doc, old_blob, attrs['COLOR_0']) if 'COLOR_0' in attrs else None
            idx = _decode_rows(doc, old_blob, prim['indices'])
            tex_size = _prim_tex_size(doc, old_blob, prim)

            tris_by_bone: dict[int, list[tuple[int, int, int]]] = {}
            inner_aabb: dict[str, tuple[list[float], list[float]]] = {}
            for k in range(0, len(idx), 3):
                a, b, c = int(idx[k]), int(idx[k + 1]), int(idx[k + 2])
                ji = int(jts[a][0])
                tris_by_bone.setdefault(ji, []).append((a, b, c))

            for ji, btris in tris_by_bone.items():
                bn = jnames[ji].lower() if ji < len(jnames) else ''
                if bn in OVERLAY_TO_INNER.values():
                    pts = [pos[v] for tri in btris for v in tri]
                    if pts:
                        inner_aabb[bn] = (
                            [min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts)],
                            [max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts)],
                        )

            out_pos = list(pos)
            out_nrm = list(nrm)
            out_uv = list(uvs)
            out_jts = list(jts)
            out_wts = list(wts)
            out_col = list(vcol) if vcol is not None else None
            out_idx: list[int] = []
            prim_changed = False

            for ji, btris in tris_by_bone.items():
                bn = jnames[ji].lower() if ji < len(jnames) else ''
                if bn not in target_bones:
                    for a, b, c in btris:
                        out_idx.extend((a, b, c))
                    continue

                faces = _extract_box_faces(btris, pos, nrm, uvs)
                if faces is None:
                    for a, b, c in btris:
                        out_idx.extend((a, b, c))
                    continue

                inner_bn = OVERLAY_TO_INNER.get(bn)
                in_box = inner_aabb.get(inner_bn) if inner_bn else None
                fallback_m = DEFAULT_FALLBACK_THICKNESS_PX.get(bn, 0.25) * MC_PIXEL_METERS
                thick_map = {}
                for (axis, sign), (p00, *_rest) in faces.items():
                    if in_box is not None:
                        outer_coord = p00[axis]
                        inner_coord = in_box[1][axis] if sign > 0 else in_box[0][axis]
                        dist = abs(outer_coord - inner_coord)
                        thick_map[(axis, sign)] = dist if 0.002 <= dist <= 0.12 else fallback_m
                    else:
                        thick_map[(axis, sign)] = fallback_m

                avoid_mid_y = None
                if bn in BODY_OVERLAY_BONES and in_box is not None:
                    avoid_mid_y = 0.5 * (in_box[0][1] + in_box[1][1])

                ep, en, euv, eidx = extrude_overlay_box(
                    faces,
                    tex_size=tex_size,
                    thickness_by_face=thick_map,
                    embed_m=embed_m,
                    include_inner_backface=include_inner_backface,
                    avoid_mid_y_plane=avoid_mid_y,
                )
                vbase = len(out_pos)
                out_pos.extend(ep)
                out_nrm.extend(en)
                out_uv.extend(euv)
                out_jts.extend([(ji, 0, 0, 0)] * len(ep))
                out_wts.extend([(1.0, 0.0, 0.0, 0.0)] * len(ep))
                if out_col is not None:
                    c_row = vcol[btris[0][0]]
                    out_col.extend([c_row] * len(ep))
                out_idx.extend(vbase + i for i in eidx)
                prim_changed = True

            if not prim_changed:
                continue

            changed = True
            new_prim = new_doc['meshes'][mi]['primitives'][pi]
            # Rebuild attributes dict cleanly so stale streams with old vertex counts (e.g. TANGENT,
            # TEXCOORD_1, JOINTS_1) are never left mismatched against the extruded vertex buffer.
            rebuilt_attrs = {
                'POSITION': append_accessor(out_pos, 'f', 5126, 'VEC3', with_bounds=True),
                'NORMAL': append_accessor(out_nrm, 'f', 5126, 'VEC3'),
                'TEXCOORD_0': append_accessor(out_uv, 'f', 5126, 'VEC2'),
                'JOINTS_0': append_accessor(out_jts, 'H', 5123, 'VEC4'),
                'WEIGHTS_0': append_accessor(out_wts, 'f', 5126, 'VEC4'),
            }
            if out_col is not None:
                acc_t = 'VEC4' if len(out_col[0]) == 4 else 'VEC3'
                rebuilt_attrs['COLOR_0'] = append_accessor(out_col, 'f', 5126, acc_t)
            new_prim['attributes'] = rebuilt_attrs
            new_prim.pop('targets', None)
            new_prim['indices'] = append_accessor(out_idx, 'I', 5125, 'SCALAR')

    if not changed:
        return data
    new_doc['buffers'][0]['byteLength'] = len(blob)
    return pack_glb(new_doc, bytes(blob))


def apply_two_sided_override(mesh, two_sided: bool = False) -> bool:
    """在网格的皮肤材质实例上设置 base_property_overrides.two_sided（无需修改主材质）。"""
    import unreal

    if mesh is None:
        return False
    lib = unreal.EditorAssetLibrary
    mel = unreal.MaterialEditingLibrary
    updated = False
    seen = set()
    for slot in mesh.materials:
        slot_name = str(slot.material_slot_name).lower()
        if slot_name == 'face2d':
            continue
        mi = slot.material_interface
        if not isinstance(mi, unreal.MaterialInstanceConstant):
            continue
        path = mi.get_path_name()
        if path in seen:
            continue
        seen.add(path)
        bpo = mi.get_editor_property('base_property_overrides')
        need = (not bool(bpo.get_editor_property('override_two_sided'))) or (
            bool(bpo.get_editor_property('two_sided')) != bool(two_sided)
        )
        if need:
            mi.modify()
            bpo.set_editor_property('override_two_sided', True)
            bpo.set_editor_property('two_sided', bool(two_sided))
            mi.set_editor_property('base_property_overrides', bpo)
            mel.update_material_instance(mi)
            lib.save_loaded_asset(mi)
            updated = True
    return updated
