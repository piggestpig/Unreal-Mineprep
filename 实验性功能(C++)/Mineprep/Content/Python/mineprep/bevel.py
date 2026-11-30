"""Pure-Python watertight box micro-bevel engine for Minecraft GLBs and procedural boxes.

Zero Unreal dependencies: operates directly on 6-face box geometry and glTF 2.0 GLB bytes.
Preserves strictly flat normals on the 6 main faces while sweeping smooth (or flat 45-deg)
normals across narrow edge chamfers and corner caps. Splits every edge strip and corner cap
by parent-face ownership so pixel-art Nearest/mipmapped UVs never cross UV island borders.
"""
from __future__ import annotations

import copy
import math
import struct
from collections import defaultdict
from io import BytesIO

from mineprep.model import (
    _read_glb_accessor,
    embedded_base_color_surfaces,
    pack_glb,
    read_glb,
)

MC_PIXEL_METERS = 0.0625  # 1 Minecraft model pixel = 6.25 cm = 0.0625 m in glTF
VALID_NORMAL_MODES = ('smooth', 'flat')
BEVEL_META_WIDTH = 'Mineprep.BevelWidth'
DEFAULT_OVERLAY_BONES = frozenset({
    'hat', 'jacket', 'left_sleeve', 'right_sleeve', 'left_pants', 'right_pants',
})


def normalize_bevel(value) -> float:
    """Validate and round a bevel width in Minecraft model pixels (0.0 disables bevel)."""
    if value is None or value is False:
        return 0.0
    if value is True:
        return 0.10
    v = float(value)
    if not math.isfinite(v) or v < -1e-5 or v > 0.4 + 1e-5:
        raise ValueError(f'bevel must be within [0.0, 0.4] MC pixels, got {value!r}')
    v = max(0.0, min(0.4, v))
    return round(v, 4)


def _vadd(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vsub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vmul(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _vdot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vcross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vlen(a):
    return math.sqrt(_vdot(a, a))


def _vnorm(a):
    length = _vlen(a)
    if length < 1e-12:
        return (0.0, 1.0, 0.0)
    return (a[0] / length, a[1] / length, a[2] / length)


def _qpos(p, ndigits=5):
    return (round(float(p[0]), ndigits), round(float(p[1]), ndigits), round(float(p[2]), ndigits))


def _qnorm(n):
    return (round(float(n[0]), 3), round(float(n[1]), 3), round(float(n[2]), 3))


def _face_uv_evaluator(center, axes, half_extents, axis, sign, quad_positions, quad_uvs, tex_size, uv_inset_texels):
    """Build a bilinear UV evaluator and safe-clamped bevel UV evaluator for one box face."""
    other = [i for i in range(3) if i != axis]
    t1, t2 = other[0], other[1]
    e_a = _vmul(axes[axis], float(sign))
    if _vdot(_vcross(axes[t1], axes[t2]), e_a) < 0.0:
        t1, t2 = t2, t1
    e1, e2 = axes[t1], axes[t2]
    h1, h2 = max(half_extents[t1], 1e-9), max(half_extents[t2], 1e-9)

    corner_uv = {}
    for p, uv in zip(quad_positions, quad_uvs):
        d = _vsub(p, center)
        s1 = 1 if _vdot(d, e1) >= 0.0 else -1
        s2 = 1 if _vdot(d, e2) >= 0.0 else -1
        corner_uv[(s1, s2)] = (float(uv[0]), float(uv[1]))
    if len(corner_uv) != 4:
        raise ValueError('Box face does not have 4 distinct corners')

    uv_mm = corner_uv[(-1, -1)]
    uv_pm = corner_uv[(1, -1)]
    uv_mp = corner_uv[(-1, 1)]
    uv_pp = corner_uv[(1, 1)]

    tw, th = float(tex_size[0]), float(tex_size[1])
    span1_px = math.hypot((uv_pm[0] - uv_mm[0]) * tw, (uv_pm[1] - uv_mm[1]) * th)
    span2_px = math.hypot((uv_mp[0] - uv_mm[0]) * tw, (uv_mp[1] - uv_mm[1]) * th)

    def _safe_limit(span_px):
        if span_px <= 1e-6 or uv_inset_texels <= 0.0:
            return 1.0
        inset = min(float(uv_inset_texels), 0.25 * span_px)
        return max(0.0, 1.0 - (2.0 * inset) / span_px)

    lim1 = _safe_limit(span1_px)
    lim2 = _safe_limit(span2_px)

    def eval_uv(point, *, clamp_box_axes=()):
        d = _vsub(point, center)
        a1 = max(-1.0, min(1.0, _vdot(d, e1) / h1))
        a2 = max(-1.0, min(1.0, _vdot(d, e2) / h2))
        if t1 in clamp_box_axes:
            a1 = max(-lim1, min(lim1, a1))
        if t2 in clamp_box_axes:
            a2 = max(-lim2, min(lim2, a2))
        u0 = 0.5 * (1.0 - a1)
        u1 = 0.5 * (1.0 + a1)
        v0 = 0.5 * (1.0 - a2)
        v1 = 0.5 * (1.0 + a2)
        u = u0 * v0 * uv_mm[0] + u1 * v0 * uv_pm[0] + u1 * v1 * uv_pp[0] + u0 * v1 * uv_mp[0]
        v = u0 * v0 * uv_mm[1] + u1 * v0 * uv_pm[1] + u1 * v1 * uv_pp[1] + u0 * v1 * uv_mp[1]
        return (u, v)

    return (t1, t2), eval_uv


def bevel_box(
    center,
    axes,
    half_extents,
    face_quads,
    bevel_width,
    *,
    tex_size=(64, 64),
    normal_mode='smooth',
    segments=None,
    uv_inset_texels=0.5,
):
    """Generate a watertight beveled/rounded box from an oriented 6-face box.

    Parameters
    ----------
    center : (float, float, float)
        Box center in model coordinates.
    axes : tuple of 3 unit 3-vectors
        Right-handed orthonormal box axes ``(e0, e1, e2)`` with ``e0 x e1 = e2``.
    half_extents : (float, float, float)
        Positive half-lengths along ``(e0, e1, e2)``.
    face_quads : dict[(axis, sign), (positions_4, uvs_4, extra)]
        Mapping from ``(axis in 0..2, sign in -1/+1)`` to its 4 corner positions, 4 UVs,
        and arbitrary per-face payload (e.g. material slot or face name) preserved on output.
    bevel_width : float
        Fillet radius / chamfer width in the same coordinate units as ``half_extents``.
    tex_size : (int, int)
        Texture pixel dimensions used to compute ``uv_inset_texels``.
    normal_mode : {'smooth', 'flat'}
        ``'smooth'`` generates a cylindrical/spherical rounded fillet with flat main faces
        and exact analytic surface normals; ``'flat'`` generates crisp flat facets.
    segments : int | None
        Subdivisions per half-edge (total arc segments across 90 degrees is ``2 * segments``).
        Defaults to ``2`` (4-segment smooth circular fillet, 300 tris/box) for ``'smooth'``
        and ``1`` (classic 45-degree chamfer, 108 tris/box) for ``'flat'``.
    uv_inset_texels : float
        Minimum pixel inset from UV island edges for bevel & corner strips (anti-bleed).

    Returns
    -------
    dict with keys ``positions``, ``normals``, ``uvs``, ``triangles``, ``triangle_extras``.
    """
    if normal_mode not in VALID_NORMAL_MODES:
        raise ValueError(f'normal_mode must be one of {VALID_NORMAL_MODES}, got {normal_mode!r}')
    if len(face_quads) != 6:
        raise ValueError(f'Expected 6 faces for bevel_box, got {len(face_quads)}')
    segs = (2 if normal_mode == 'smooth' else 1) if segments is None else max(1, int(segments))
    rounded = (normal_mode == 'smooth') or (segs > 1)

    h = tuple(float(v) for v in half_extents)
    min_h = min(h)
    if min_h <= 1e-8:
        raise ValueError('Box has degenerate extent; cannot bevel')
    b = max(0.0, min(float(bevel_width), 0.4 * min_h))
    if b <= 1e-9:
        raise ValueError('bevel_width must be positive')
    r = (h[0] - b, h[1] - b, h[2] - b)

    # Precompute UV evaluators and outward normals for all 6 faces.
    face_eval = {}
    face_tangents = {}
    face_normal = {}
    face_extra = {}
    for axis in range(3):
        for sign in (-1, 1):
            key = (axis, sign)
            q_pos, q_uv, extra = face_quads[key]
            tangents, ev = _face_uv_evaluator(
                center, axes, h, axis, sign, q_pos, q_uv, tex_size, uv_inset_texels
            )
            face_tangents[key] = tangents
            face_eval[key] = ev
            face_normal[key] = _vmul(axes[axis], float(sign))
            face_extra[key] = extra

    def inner_corner(c):
        return _vadd(
            center,
            _vadd(
                _vmul(axes[0], c[0] * r[0]),
                _vadd(_vmul(axes[1], c[1] * r[1]), _vmul(axes[2], c[2] * r[2])),
            ),
        )

    def _sphere_dir(c, w):
        # Sum in canonical axis order (0, 1, 2) so shared seam vertices are bit-for-bit identical.
        return _vnorm(
            _vadd(
                _vmul(face_normal[(0, c[0])], w[0]),
                _vadd(
                    _vmul(face_normal[(1, c[1])], w[1]),
                    _vmul(face_normal[(2, c[2])], w[2]),
                ),
            )
        )

    def corner_pt(c, axis):
        return _vadd(inner_corner(c), _vmul(face_normal[(axis, c[axis])], b))

    def edge_mid_flat(c, a, b_ax):
        return _vmul(_vadd(corner_pt(c, a), corner_pt(c, b_ax)), 0.5)

    def corner_center_flat(c):
        p0, p1, p2 = corner_pt(c, 0), corner_pt(c, 1), corner_pt(c, 2)
        return ((p0[0] + p1[0] + p2[0]) / 3.0,
                (p0[1] + p1[1] + p2[1]) / 3.0,
                (p0[2] + p1[2] + p2[2]) / 3.0)

    positions = []
    normals = []
    uvs = []
    triangles = []
    triangle_extras = []

    def emit_quad(pts, nrms, face_key, outward_hint, *, clamp_box_axes=()):
        # Ensure outward CCW winding against outward_hint.
        geo_n = _vcross(_vsub(pts[1], pts[0]), _vsub(pts[2], pts[0]))
        if _vdot(geo_n, outward_hint) < 0.0:
            pts = (pts[0], pts[3], pts[2], pts[1])
            nrms = (nrms[0], nrms[3], nrms[2], nrms[1])
        ev = face_eval[face_key]
        extra = face_extra[face_key]
        base = len(positions)
        for p, n in zip(pts, nrms):
            positions.append(p)
            normals.append(n)
            uvs.append(ev(p, clamp_box_axes=clamp_box_axes))
        triangles.append((base, base + 1, base + 2))
        triangles.append((base, base + 2, base + 3))
        triangle_extras.append(extra)
        triangle_extras.append(extra)

    # 1) 6 inset flat main faces (12 triangles).
    for axis in range(3):
        for sign in (-1, 1):
            fkey = (axis, sign)
            t1, t2 = face_tangents[fkey]
            n_f = face_normal[fkey]
            pts = []
            for s1, s2 in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                c = [0, 0, 0]
                c[axis] = sign
                c[t1] = s1
                c[t2] = s2
                pts.append(corner_pt(tuple(c), axis))
            emit_quad(tuple(pts), (n_f, n_f, n_f, n_f), fkey, n_f, clamp_box_axes=())

    if rounded:
        ts = [0.0] + [math.tan((math.pi * 0.25) * i / segs) for i in range(1, segs)] + [1.0]

        # 2) 12 edges, each a circular arc split at the 45-degree seam into 2 * segs strips.
        # Clamp ONLY the axis perpendicular to the edge so running-axis pixel rows/columns
        # stay 1:1 aligned with the main face without shifting toward the corner.
        for a in range(3):
            for b_ax in range(a + 1, 3):
                k = 3 - a - b_ax
                for sa in (-1, 1):
                    for sb in (-1, 1):
                        c_lo = [0, 0, 0]
                        c_lo[a], c_lo[b_ax], c_lo[k] = sa, sb, -1
                        c_hi = [0, 0, 0]
                        c_hi[a], c_hi[b_ax], c_hi[k] = sa, sb, 1
                        c_lo, c_hi = tuple(c_lo), tuple(c_hi)
                        o_lo, o_hi = inner_corner(c_lo), inner_corner(c_hi)

                        for primary, secondary, fkey in (
                            (a, b_ax, (a, sa)),
                            (b_ax, a, (b_ax, sb)),
                        ):
                            for i in range(segs):
                                w0 = [0.0, 0.0, 0.0]
                                w0[primary] = 1.0
                                w0[secondary] = ts[i]
                                w1 = [0.0, 0.0, 0.0]
                                w1[primary] = 1.0
                                w1[secondary] = ts[i + 1]
                                n0 = _sphere_dir(c_lo, w0)
                                n1 = _sphere_dir(c_lo, w1)
                                p0_lo = _vadd(o_lo, _vmul(n0, b))
                                p0_hi = _vadd(o_hi, _vmul(n0, b))
                                p1_lo = _vadd(o_lo, _vmul(n1, b))
                                p1_hi = _vadd(o_hi, _vmul(n1, b))
                                nf = _vnorm(_vadd(n0, n1))
                                nrms = (n0, n0, n1, n1) if normal_mode == 'smooth' else (nf, nf, nf, nf)
                                emit_quad((p0_lo, p0_hi, p1_hi, p1_lo), nrms, fkey, nf, clamp_box_axes=(secondary,))

        # 3) 8 corners, each a spherical octant tiled into 3 x (segs x segs) quads.
        for c0 in (-1, 1):
            for c1 in (-1, 1):
                for c2 in (-1, 1):
                    c = (c0, c1, c2)
                    oc = inner_corner(c)
                    for a in range(3):
                        b_ax = (a + 1) % 3
                        d_ax = (a + 2) % 3
                        fa = (a, c[a])
                        grid = []
                        for i in range(segs + 1):
                            row = []
                            for j in range(segs + 1):
                                w = [0.0, 0.0, 0.0]
                                w[a] = 1.0
                                w[b_ax] = ts[i]
                                w[d_ax] = ts[j]
                                n = _sphere_dir(c, w)
                                p = _vadd(oc, _vmul(n, b))
                                row.append((p, n))
                            grid.append(row)
                        for i in range(segs):
                            for j in range(segs):
                                p00, n00 = grid[i][j]
                                p10, n10 = grid[i + 1][j]
                                p11, n11 = grid[i + 1][j + 1]
                                p01, n01 = grid[i][j + 1]
                                nf = _vnorm(_vadd(_vadd(n00, n10), _vadd(n11, n01)))
                                nrms = (n00, n10, n11, n01) if normal_mode == 'smooth' else (nf, nf, nf, nf)
                                emit_quad((p00, p10, p11, p01), nrms, fa, nf, clamp_box_axes=(b_ax, d_ax))
    else:
        # Classic 1-segment flat 45-degree chamfer (108 triangles).
        for a in range(3):
            for b_ax in range(a + 1, 3):
                k = 3 - a - b_ax
                for sa in (-1, 1):
                    for sb in (-1, 1):
                        c_lo = [0, 0, 0]
                        c_lo[a], c_lo[b_ax], c_lo[k] = sa, sb, -1
                        c_hi = [0, 0, 0]
                        c_hi[a], c_hi[b_ax], c_hi[k] = sa, sb, 1
                        c_lo, c_hi = tuple(c_lo), tuple(c_hi)

                        fa, fb = (a, sa), (b_ax, sb)
                        na, nb = face_normal[fa], face_normal[fb]
                        n_mid = _vnorm(_vadd(na, nb))

                        pa_lo, pa_hi = corner_pt(c_lo, a), corner_pt(c_hi, a)
                        pb_lo, pb_hi = corner_pt(c_lo, b_ax), corner_pt(c_hi, b_ax)
                        m_lo, m_hi = edge_mid_flat(c_lo, a, b_ax), edge_mid_flat(c_hi, a, b_ax)

                        nrms = (n_mid, n_mid, n_mid, n_mid)
                        emit_quad((pa_lo, pa_hi, m_hi, m_lo), nrms, fa, n_mid, clamp_box_axes=(b_ax,))
                        emit_quad((m_lo, m_hi, pb_hi, pb_lo), nrms, fb, n_mid, clamp_box_axes=(a,))

        for c0 in (-1, 1):
            for c1 in (-1, 1):
                for c2 in (-1, 1):
                    c = (c0, c1, c2)
                    n0 = face_normal[(0, c0)]
                    n1 = face_normal[(1, c1)]
                    n2 = face_normal[(2, c2)]
                    n_corner = _vnorm(_vadd(n0, _vadd(n1, n2)))
                    k_pt = corner_center_flat(c)
                    nrms = (n_corner, n_corner, n_corner, n_corner)

                    for a in range(3):
                        b_ax = (a + 1) % 3
                        d_ax = (a + 2) % 3
                        fa = (a, c[a])
                        pa = corner_pt(c, a)
                        m_ab = edge_mid_flat(c, a, b_ax)
                        m_ad = edge_mid_flat(c, a, d_ax)
                        emit_quad((pa, m_ab, k_pt, m_ad), nrms, fa, n_corner, clamp_box_axes=(b_ax, d_ax))

    return {
        'positions': positions,
        'normals': normals,
        'uvs': uvs,
        'triangles': triangles,
        'triangle_extras': triangle_extras,
    }


def _extract_box_from_triangles(tri_indices, positions, uvs):
    """If ``tri_indices`` forms a clean 6-face rectangular box (12 tris), return its box spec else None."""
    if len(tri_indices) != 12:
        return None

    # Group triangles by outward geometric normal (6 faces x 2 tris).
    by_normal = defaultdict(list)
    for tri in tri_indices:
        p0, p1, p2 = positions[tri[0]], positions[tri[1]], positions[tri[2]]
        n = _vcross(_vsub(p1, p0), _vsub(p2, p0))
        length = _vlen(n)
        if length < 1e-12:
            return None
        n = _vmul(n, 1.0 / length)
        by_normal[_qnorm(n)].append((tri, n))

    if len(by_normal) != 6 or any(len(v) != 2 for v in by_normal.values()):
        return None

    # Compute averaged unit normals and pair opposite faces into 3 orthogonal axes.
    face_records = []
    for entries in by_normal.values():
        tris = [e[0] for e in entries]
        n = _vnorm(_vadd(entries[0][1], entries[1][1]))
        # Collect the 4 unique corner positions + UVs on this face.
        corners = {}
        for tri in tris:
            for vi in tri:
                key = _qpos(positions[vi])
                if key not in corners:
                    corners[key] = (positions[vi], uvs[vi])
        if len(corners) != 4:
            return None
        face_records.append((n, list(corners.values())))

    used = set()
    axis_pairs = []
    for i in range(6):
        if i in used:
            continue
        ni = face_records[i][0]
        opp = None
        for j in range(i + 1, 6):
            if j in used:
                continue
            if _vdot(ni, face_records[j][0]) < -0.995:
                opp = j
                break
        if opp is None:
            return None
        used.add(i)
        used.add(opp)
        axis_pairs.append((i, opp))

    if len(axis_pairs) != 3:
        return None

    # Build right-handed orthonormal basis (e0, e1, e2).
    e0 = _vnorm(face_records[axis_pairs[0][0]][0])
    e1 = _vnorm(face_records[axis_pairs[1][0]][0])
    e2 = _vnorm(face_records[axis_pairs[2][0]][0])
    if abs(_vdot(e0, e1)) > 0.02 or abs(_vdot(e0, e2)) > 0.02 or abs(_vdot(e1, e2)) > 0.02:
        return None
    if _vdot(_vcross(e0, e1), e2) < 0.0:
        # Swap signs on pair 2 so e0 x e1 = +e2.
        e2 = _vmul(e2, -1.0)
        axis_pairs[2] = (axis_pairs[2][1], axis_pairs[2][0])

    # Orthonormalize cleanly (Gram-Schmidt) against minor float drift.
    e1 = _vnorm(_vsub(e1, _vmul(e0, _vdot(e1, e0))))
    e2 = _vnorm(_vcross(e0, e1))
    axes = (e0, e1, e2)

    all_pts = [pt for _, corners in face_records for pt, _ in corners]
    proj_min = [min(_vdot(p, axes[k]) for p in all_pts) for k in range(3)]
    proj_max = [max(_vdot(p, axes[k]) for p in all_pts) for k in range(3)]
    half_extents = tuple(0.5 * (proj_max[k] - proj_min[k]) for k in range(3))
    if min(half_extents) <= 1e-6:
        return None
    mid = tuple(0.5 * (proj_min[k] + proj_max[k]) for k in range(3))
    center = _vadd(
        _vmul(axes[0], mid[0]),
        _vadd(_vmul(axes[1], mid[1]), _vmul(axes[2], mid[2])),
    )

    face_quads = {}
    for axis, (pos_idx, neg_idx) in enumerate(axis_pairs):
        for sign, rec_idx in ((1, pos_idx), (-1, neg_idx)):
            corners = face_records[rec_idx][1]
            q_pos = [c[0] for c in corners]
            q_uv = [c[1] for c in corners]
            face_quads[(axis, sign)] = (q_pos, q_uv, None)

    return center, axes, half_extents, face_quads


def _embedded_image_rgba(document, binary, material_index):
    """Return ((width, height), PIL RGBA Image or None) for a glTF material's baseColorTexture."""
    materials = document.get('materials') or []
    if material_index is None or not (0 <= material_index < len(materials)):
        return (64, 64), None
    mat = materials[material_index]
    bct = (mat.get('pbrMetallicRoughness') or {}).get('baseColorTexture')
    if bct is None:
        return (64, 64), None
    tex = document['textures'][bct['index']]
    img = document['images'][tex['source']]
    if 'bufferView' not in img:
        return (64, 64), None
    bv = document['bufferViews'][img['bufferView']]
    start = bv.get('byteOffset', 0)
    raw = bytes(binary[start:start + bv['byteLength']])
    size = (64, 64)
    if len(raw) >= 24 and raw[:8] == b'\x89PNG\r\n\x1a\n':
        w, h = struct.unpack('>II', raw[16:24])
        if w > 0 and h > 0:
            size = (int(w), int(h))
    try:
        from PIL import Image
        im = Image.open(BytesIO(raw)).convert('RGBA')
        return (int(im.size[0]), int(im.size[1])), im
    except Exception:
        return size, None


def _box_has_transparent_pixels(face_quads, image_rgba) -> bool:
    """Return True if any face UV rectangle of the box contains alpha-transparent pixels."""
    if image_rgba is None:
        return False
    w, h = image_rgba.size
    alpha = image_rgba.getchannel('A')
    for _pos, q_uv, _extra in face_quads.values():
        us = [uv[0] * w for uv in q_uv]
        vs = [uv[1] * h for uv in q_uv]
        x0 = max(0, min(w - 1, int(math.floor(min(us) + 1e-4))))
        x1 = max(x0 + 1, min(w, int(math.ceil(max(us) - 1e-4))))
        y0 = max(0, min(h - 1, int(math.floor(min(vs) + 1e-4))))
        y1 = max(y0 + 1, min(h, int(math.ceil(max(vs) - 1e-4))))
        lo_alpha, _hi_alpha = alpha.crop((x0, y0, x1, y1)).getextrema()
        if lo_alpha < 250:
            return True
    return False


def _primitive_has_nonzero_morphs(document, binary, prim) -> bool:
    targets = prim.get('targets') or []
    for target in targets:
        pos_idx = target.get('POSITION')
        if pos_idx is None:
            continue
        acc = document['accessors'][pos_idx]
        mn, mx = acc.get('min'), acc.get('max')
        if mn is not None and mx is not None:
            if any(abs(v) > 1e-7 for v in (*mn, *mx)):
                return True
        else:
            rows = _decode_rows(document, binary, pos_idx)
            if any(abs(c) > 1e-7 for row in rows for c in row):
                return True
    return False


def _extract_boxes_from_component(comp_ids, tris, positions, uvs):
    """Decompose a connected triangle component into independent 12-triangle boxes.

    Handles both isolated single boxes (12 tris) and multiple touching/coplanar boxes
    on the same bone (e.g. stacked hair/hat boxes or merged animal snouts/heads).
    Returns ``(extracted_boxes, untouched_tri_ids)``.
    """
    if len(comp_ids) == 12:
        spec = _extract_box_from_triangles([tris[ti] for ti in comp_ids], positions, uvs)
        if spec is not None:
            return [(list(comp_ids), spec)], []
        return [], list(comp_ids)
    if len(comp_ids) < 12:
        return [], list(comp_ids)

    # Pass 1: contiguous 12-triangle box chunks (matches SkeletalModel, Blockbench, Blender, CEM).
    ordered = sorted(comp_ids)
    extracted = []
    remainder = []
    i = 0
    n = len(ordered)
    while i < n:
        if i + 12 <= n:
            chunk = ordered[i:i + 12]
            spec = _extract_box_from_triangles([tris[ti] for ti in chunk], positions, uvs)
            if spec is not None:
                extracted.append((chunk, spec))
                i += 12
                continue
        remainder.append(ordered[i])
        i += 1

    if len(remainder) < 12:
        return extracted, remainder

    # Pass 2: geometric fallback for non-contiguous touching boxes — group coplanar 4-corner
    # quads, then match opposite-normal pairs and their 4 connecting side quads into 6-face boxes.
    quads = []
    used_rem = set()
    by_nrm = defaultdict(list)
    for ti in remainder:
        p0, p1, p2 = positions[tris[ti][0]], positions[tris[ti][1]], positions[tris[ti][2]]
        fn = _vcross(_vsub(p1, p0), _vsub(p2, p0))
        fl = _vlen(fn)
        if fl < 1e-12:
            continue
        fn = _vmul(fn, 1.0 / fl)
        by_nrm[_qnorm(fn)].append((ti, fn, {_qpos(positions[v]) for v in tris[ti]}))

    for entries in by_nrm.values():
        taken = set()
        for a_idx in range(len(entries)):
            if a_idx in taken:
                continue
            ti_a, na, qa = entries[a_idx]
            if len(qa) != 3:
                continue
            for b_idx in range(a_idx + 1, len(entries)):
                if b_idx in taken:
                    continue
                ti_b, nb, qb = entries[b_idx]
                union = qa | qb
                if len(union) == 4 and len(qa & qb) == 2:
                    taken.add(a_idx)
                    taken.add(b_idx)
                    quads.append((ti_a, ti_b, _vnorm(_vadd(na, nb)), union))
                    break

    quad_used = set()
    for qi in range(len(quads)):
        if qi in quad_used:
            continue
        ti_a, ti_b, n_a, corners_a = quads[qi]
        for qj in range(qi + 1, len(quads)):
            if qj in quad_used:
                continue
            tj_a, tj_b, n_b, corners_b = quads[qj]
            if _vdot(n_a, n_b) > -0.995:
                continue
            all8 = corners_a | corners_b
            if len(all8) != 8:
                continue
            sides = [
                qk for qk in range(len(quads))
                if qk not in quad_used and qk != qi and qk != qj and quads[qk][3] <= all8
            ]
            if len(sides) != 4:
                continue
            cand_ids = [ti_a, ti_b, tj_a, tj_b]
            for qk in sides:
                cand_ids.extend((quads[qk][0], quads[qk][1]))
            spec = _extract_box_from_triangles([tris[ti] for ti in cand_ids], positions, uvs)
            if spec is not None:
                extracted.append((cand_ids, spec))
                quad_used.add(qi)
                quad_used.add(qj)
                quad_used.update(sides)
                used_rem.update(cand_ids)
                break

    leftover = [ti for ti in remainder if ti not in used_rem]
    return extracted, leftover


def _decode_rows(document, binary, accessor_index):
    n_comp, flat = _read_glb_accessor(document, binary, accessor_index)
    if n_comp == 1:
        return list(flat)
    return [tuple(flat[i:i + n_comp]) for i in range(0, len(flat), n_comp)]


def _append_accessor(document, blob, rows, fmt, component_type, kind, *, bounds=False):
    blob.extend(b'\0' * (-len(blob) % 4))
    offset = len(blob)
    if kind == 'SCALAR':
        data = struct.pack(f'<{len(rows)}{fmt}', *rows)
    else:
        flat = [v for row in rows for v in row]
        data = struct.pack(f'<{len(flat)}{fmt}', *flat)
    blob.extend(data)
    bv_index = len(document['bufferViews'])
    document['bufferViews'].append({'buffer': 0, 'byteOffset': offset, 'byteLength': len(data)})
    acc = {
        'bufferView': bv_index,
        'componentType': component_type,
        'count': len(rows),
        'type': kind,
    }
    if bounds and rows:
        acc['min'] = [float(min(row[k] for row in rows)) for k in range(len(rows[0]))]
        acc['max'] = [float(max(row[k] for row in rows)) for k in range(len(rows[0]))]
    acc_index = len(document['accessors'])
    document['accessors'].append(acc)
    return acc_index


def bevel_glb(
    data: bytes,
    *,
    bevel_px: float = 0.10,
    include_bones=None,
    exclude_bones=None,
    skip_transparent_boxes: bool = False,
    normal_mode: str = 'smooth',
    segments=None,
    uv_inset_texels: float = 0.5,
    pixel_meters: float = MC_PIXEL_METERS,
) -> bytes:
    """Apply micro-bevels to clean single-bone 6-face boxes inside a skinned glTF 2.0 GLB.

    Non-selected bones, non-box primitives, multi-weight triangles, and primitives with
    active non-zero morph targets are preserved verbatim.
    """
    bevel_px = normalize_bevel(bevel_px)
    if normal_mode not in VALID_NORMAL_MODES:
        raise ValueError(f'normal_mode must be one of {VALID_NORMAL_MODES}, got {normal_mode!r}')
    if bevel_px == 0.0:
        return bytes(data)

    bevel_m = bevel_px * float(pixel_meters)
    document, binary = read_glb(data)
    document = copy.deepcopy(document)
    blob = bytearray(binary)

    nodes = document.get('nodes') or []
    skins = document.get('skins') or []
    skin_joints = [nodes[j].get('name', '') for j in skins[0].get('joints', [])] if skins else []

    inc_set = None if include_bones is None else {str(b) for b in include_bones}
    exc_set = set() if exclude_bones is None else {str(b) for b in exclude_bones}

    def bone_allowed(joint_idx):
        name = skin_joints[joint_idx] if 0 <= joint_idx < len(skin_joints) else ''
        if inc_set is not None and name not in inc_set:
            return False
        if name in exc_set:
            return False
        return True

    modified_any = False

    for mesh in document.get('meshes') or []:
        for prim in mesh.get('primitives') or []:
            # Do not disturb primitives carrying active non-zero morph targets (e.g. Face3D).
            if prim.get('targets') and _primitive_has_nonzero_morphs(document, binary, prim):
                continue
            attrs = prim.get('attributes') or {}
            if 'POSITION' not in attrs or 'TEXCOORD_0' not in attrs or 'indices' not in prim:
                continue

            positions = _decode_rows(document, binary, attrs['POSITION'])
            normals = (_decode_rows(document, binary, attrs['NORMAL'])
                       if 'NORMAL' in attrs else [(0.0, 1.0, 0.0)] * len(positions))
            uvs = _decode_rows(document, binary, attrs['TEXCOORD_0'])
            has_uv1 = 'TEXCOORD_1' in attrs
            uv1s = _decode_rows(document, binary, attrs['TEXCOORD_1']) if has_uv1 else None
            has_skin = 'JOINTS_0' in attrs and 'WEIGHTS_0' in attrs
            joints = _decode_rows(document, binary, attrs['JOINTS_0']) if has_skin else None
            weights = _decode_rows(document, binary, attrs['WEIGHTS_0']) if has_skin else None
            has_color = 'COLOR_0' in attrs
            colors = _decode_rows(document, binary, attrs['COLOR_0']) if has_color else None
            indices = _decode_rows(document, binary, prim['indices'])

            if len(indices) % 3 != 0:
                continue
            tris = [(indices[i], indices[i + 1], indices[i + 2]) for i in range(0, len(indices), 3)]

            # Group rigid single-joint triangles by joint index.
            rigid_tris_by_joint = defaultdict(list)
            untouched_tris = []

            for ti, tri in enumerate(tris):
                if has_skin:
                    j0 = joints[tri[0]][0]
                    is_single = all(
                        joints[vi][0] == j0 and weights[vi][0] >= 0.999
                        for vi in tri
                    )
                    if is_single and bone_allowed(j0):
                        rigid_tris_by_joint[j0].append(ti)
                    else:
                        untouched_tris.append(ti)
                else:
                    if inc_set is None:
                        rigid_tris_by_joint[-1].append(ti)
                    else:
                        untouched_tris.append(ti)

            tex_size, img_rgba = _embedded_image_rgba(document, binary, prim.get('material'))

            # Build connected components per joint by quantized 3D vertex positions.
            beveled_parts = []
            for j_idx, tri_ids in rigid_tris_by_joint.items():
                pos_to_tris = defaultdict(list)
                for ti in tri_ids:
                    for vi in tris[ti]:
                        pos_to_tris[_qpos(positions[vi])].append(ti)

                visited = set()
                for seed in tri_ids:
                    if seed in visited:
                        continue
                    comp = []
                    stack = [seed]
                    visited.add(seed)
                    while stack:
                        cur = stack.pop()
                        comp.append(cur)
                        for vi in tris[cur]:
                            for nb in pos_to_tris[_qpos(positions[vi])]:
                                if nb not in visited:
                                    visited.add(nb)
                                    stack.append(nb)

                    boxes, leftover = _extract_boxes_from_component(comp, tris, positions, uvs)
                    untouched_tris.extend(leftover)
                    for box_ids, spec in boxes:
                        center, axes, half_extents, face_quads = spec
                        if skip_transparent_boxes and _box_has_transparent_pixels(face_quads, img_rgba):
                            untouched_tris.extend(box_ids)
                            continue
                        color_sample = colors[tris[box_ids[0]][0]] if has_color else None
                        bev = bevel_box(
                            center,
                            axes,
                            half_extents,
                            face_quads,
                            bevel_m,
                            tex_size=tex_size,
                            normal_mode=normal_mode,
                            segments=segments,
                            uv_inset_texels=uv_inset_texels,
                        )
                        beveled_parts.append((j_idx, color_sample, bev))

            if not beveled_parts:
                continue

            modified_any = True
            out_pos, out_nrm, out_uv = [], [], []
            out_uv1 = [] if has_uv1 else None
            out_jnt = [] if has_skin else None
            out_wgt = [] if has_skin else None
            out_col = [] if has_color else None
            out_idx = []

            # Copy untouched triangles verbatim (remapping only used vertices).
            remap = {}
            for ti in sorted(untouched_tris):
                new_tri = []
                for vi in tris[ti]:
                    nv = remap.get(vi)
                    if nv is None:
                        nv = len(out_pos)
                        remap[vi] = nv
                        out_pos.append(positions[vi])
                        out_nrm.append(normals[vi])
                        out_uv.append(uvs[vi])
                        if has_uv1:
                            out_uv1.append(uv1s[vi])
                        if has_skin:
                            out_jnt.append(joints[vi])
                            out_wgt.append(weights[vi])
                        if has_color:
                            out_col.append(colors[vi])
                    new_tri.append(nv)
                out_idx.extend(new_tri)

            # Append newly beveled boxes.
            for j_idx, color_sample, bev in beveled_parts:
                base = len(out_pos)
                count = len(bev['positions'])
                out_pos.extend(bev['positions'])
                out_nrm.extend(bev['normals'])
                out_uv.extend(bev['uvs'])
                if has_uv1:
                    out_uv1.extend([(0.0, 0.0)] * count)
                if has_skin:
                    out_jnt.extend([(int(j_idx), 0, 0, 0)] * count)
                    out_wgt.extend([(1.0, 0.0, 0.0, 0.0)] * count)
                if has_color:
                    out_col.extend([color_sample] * count)
                for a, b_i, c_i in bev['triangles']:
                    out_idx.extend((base + a, base + b_i, base + c_i))

            new_attrs = {
                'POSITION': _append_accessor(document, blob, out_pos, 'f', 5126, 'VEC3', bounds=True),
                'NORMAL': _append_accessor(document, blob, out_nrm, 'f', 5126, 'VEC3'),
                'TEXCOORD_0': _append_accessor(document, blob, out_uv, 'f', 5126, 'VEC2'),
            }
            if has_uv1:
                new_attrs['TEXCOORD_1'] = _append_accessor(document, blob, out_uv1, 'f', 5126, 'VEC2')
            if has_skin:
                new_attrs['JOINTS_0'] = _append_accessor(document, blob, out_jnt, 'H', 5123, 'VEC4')
                new_attrs['WEIGHTS_0'] = _append_accessor(document, blob, out_wgt, 'f', 5126, 'VEC4')
            if has_color:
                col_kind = 'VEC4' if len(out_col[0]) == 4 else 'VEC3'
                new_attrs['COLOR_0'] = _append_accessor(document, blob, out_col, 'f', 5126, col_kind)
            prim['attributes'] = new_attrs
            prim['indices'] = _append_accessor(document, blob, out_idx, 'I', 5125, 'SCALAR')
            if prim.get('targets'):
                zero_acc = _append_accessor(
                    document, blob, [(0.0, 0.0, 0.0)] * len(out_pos), 'f', 5126, 'VEC3', bounds=True
                )
                prim['targets'] = [
                    {k: zero_acc for k in target.keys()}
                    for target in prim['targets']
                ]

    if not modified_any:
        return bytes(data)

    document['buffers'][0]['byteLength'] = len(blob)
    return pack_glb(document, blob)
