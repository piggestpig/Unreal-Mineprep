"""Pure-Python procedural GLB limb/torso subdivision, Tier-2 bendable bones, and skin weighting.

Supports two visual styles on Mineprep's zero-bind-rotation `biped` skeleton:
- `'sharp'`: Classic Mojang-trailer / Mine-imator hard miter bend on limbs. Slices a midpoint ring
  plus guard rings at `mid ± R` (`R` = limb half-depth along the bend plane) with canonical 1-column
  quads (`inner-guard <-> outer-miter` hinge diagonals) and binds the mid ring to a sibling leaf
  `*_miter` bone driven by `CR_MineprepBendSolver` (half-angle Swing-Twist + guard-ring-locked
  radial scale -> zero Morph Targets, razor-straight creases, zero sleeve stretch or clothing clipping).
  Torso (`body -> upper_body`) always uses smooth multi-ring bending so wide 8px chests stay clean.
- `'smooth'`: Multi-ring C1 trapezoidal-ramp bend (`0.25px` joint transition rings + `1px` limb rings
  and exact `1px` pixel columns on vertical faces), requiring zero post-process solver.

The core quad-reconstruction & joint-splitting engine is parameterized by axis and direction so
quadruped legs (vertical) and spines (horizontal) can reuse the exact same builder in later stages.
"""
from __future__ import annotations

import copy
import math
import struct

from mineprep.model.glb import (
    _column_major,
    _inverse_rigid,
    _multiply,
    _read_glb_accessor,
    pack_glb,
    read_glb,
)

BEND_MODES = ('none', 'smooth', 'sharp', 'segment')
BEND_META_MODE = 'Mineprep.BendMode'
BEND_SOLVER_CR_PATH = '/Game/Mineprep/生物模型rigs/Core/CR_MineprepBendSolver'
BEND_POST_ABP_PATH = '/Game/Mineprep/生物模型rigs/Core/ABP_MineprepBendSolver'
BEND_FACE3D_POST_ABP_PATH = '/Game/Mineprep/生物模型rigs/Core/ABP_MineprepFace3DBend'
BEND_SOLVER_VERSION = '4'
MAX_SHARP_BEND_DEG = 90.0
BEND_SOLVER_VERSION_TAG = 'Mineprep.BendSolverVersion'

_PX_M = 0.0625  # 1 Minecraft pixel = 6.25 cm = 0.0625 m in glTF
_SEGMENT_HINGE_BIAS = 0.50             # Place elbow/knee hinge 50% toward outer edge (+-1 px on 4px limbs)
_SEGMENT_INSET_M = 0.004 * _PX_M       # ~0.25 mm dual-axis micro-inset on lower segment to avoid coplanar Z-fighting
_SEGMENT_CAP_RECESS_M = 0.003 * _PX_M  # ~0.19 mm recess between upper & lower caps so they never co-planarize at 0°

# Canonical Tier-2 bendable biped specification (glTF axes: 0=+X Forward, 1=+Y Up, 2=+Z Right).
# Torso (`body -> upper_body`) always uses smooth multi-ring bending (even when `mode='sharp'`) so
# side-bends/twists never expand the wide 8px chest into a sharp wedge; arms & legs use guard-ring
# miter bending in `'sharp'` mode or wide linear-ramp bending in `'smooth'` mode.
BIPED_BEND_SPECS: tuple[dict, ...] = (
    {
        'upper': 'body',
        'lower': 'upper_body',
        'tip': None,
        'miter': None,
        'always_smooth': True,
        'smooth_band_up_px': 2.5,
        'smooth_band_down_px': 2.5,
        'smooth_band_frac': 0.38,
        'smooth_ease': 0.25,
        'bend_plane_axis': 0,
        'bend_inner_sign': 1,
        'overlays': ('jacket',),
        'axis': 1,
        'direction': 1,
        'reparent_children': ('head', 'left_arm', 'right_arm', 'arms', 'cape', 'cloak'),
        'min_aspect': 1.2,
    },
    {
        'upper': 'left_arm',
        'lower': 'left_forearm',
        'tip': 'left_hand',
        'miter': 'left_arm_miter',
        'always_smooth': False,
        'smooth_band_up_px': 2.0,
        'smooth_band_down_px': 2.5,
        'smooth_band_frac': 0.36,
        'smooth_ease': 0.20,
        'bend_plane_axis': 0,
        'bend_inner_sign': 1,
        'overlays': ('left_sleeve',),
        'axis': 1,
        'direction': -1,
        'reparent_children': (),
        'min_aspect': 1.8,
    },
    {
        'upper': 'right_arm',
        'lower': 'right_forearm',
        'tip': 'right_hand',
        'miter': 'right_arm_miter',
        'always_smooth': False,
        'smooth_band_up_px': 2.0,
        'smooth_band_down_px': 2.5,
        'smooth_band_frac': 0.36,
        'smooth_ease': 0.20,
        'bend_plane_axis': 0,
        'bend_inner_sign': 1,
        'overlays': ('right_sleeve',),
        'axis': 1,
        'direction': -1,
        'reparent_children': (),
        'min_aspect': 1.8,
    },
    {
        'upper': 'left_leg',
        'lower': 'left_shin',
        'tip': 'left_foot',
        'miter': 'left_leg_miter',
        'always_smooth': False,
        'smooth_band_up_px': 2.25,
        'smooth_band_down_px': 2.25,
        'smooth_band_frac': 0.36,
        'smooth_ease': 0.20,
        'bend_plane_axis': 0,
        'bend_inner_sign': -1,
        'overlays': ('left_pants',),
        'axis': 1,
        'direction': -1,
        'reparent_children': (),
        'min_aspect': 1.8,
    },
    {
        'upper': 'right_leg',
        'lower': 'right_shin',
        'tip': 'right_foot',
        'miter': 'right_leg_miter',
        'always_smooth': False,
        'smooth_band_up_px': 2.25,
        'smooth_band_down_px': 2.25,
        'smooth_band_frac': 0.36,
        'smooth_ease': 0.20,
        'bend_plane_axis': 0,
        'bend_inner_sign': -1,
        'overlays': ('right_pants',),
        'axis': 1,
        'direction': -1,
        'reparent_children': (),
        'min_aspect': 1.8,
    },
)

# All canonical (parent_bone, driven_child_bone, miter_leaf_bone) limb hinge pairs supported by
# CR_MineprepBendSolver (torso is always smooth-bent; covers biped limbs and future quadruped legs).
MITER_BONE_PAIRS: tuple[tuple[str, str, str], ...] = (
    # (parent_bone, child_bone, miter_bone)
    ('left_arm', 'left_forearm', 'left_arm_miter'),
    ('right_arm', 'right_forearm', 'right_arm_miter'),
    ('left_leg', 'left_shin', 'left_leg_miter'),
    ('right_leg', 'right_shin', 'right_leg_miter'),
    ('left_front_leg', 'left_front_shin', 'left_front_leg_miter'),
    ('right_front_leg', 'right_front_shin', 'right_front_leg_miter'),
    ('left_hind_leg', 'left_hind_shin', 'left_hind_leg_miter'),
    ('right_hind_leg', 'right_hind_shin', 'right_hind_leg_miter'),
)

BEND_PROFILES: dict[str, tuple[dict, ...]] = {
    'biped': BIPED_BEND_SPECS,
}


def normalize_bend_mode(mode) -> str:
    if mode is None or mode is False or mode == '':
        return 'none'
    if mode is True:
        return 'sharp'
    text = str(mode).strip().lower()
    if text in ('off', 'rigid'):
        return 'none'
    if text not in BEND_MODES:
        raise ValueError(f"bend 模式须为 'none'、'smooth'、'sharp' 或 'segment'，当前: {mode!r}")
    return text


def _row_major(values):
    return tuple(tuple(float(values[c * 4 + r]) for c in range(4)) for r in range(4))


def _translation_mat(x: float, y: float, z: float):
    return (
        (1.0, 0.0, 0.0, float(x)),
        (0.0, 1.0, 0.0, float(y)),
        (0.0, 0.0, 1.0, float(z)),
        (0.0, 0.0, 0.0, 1.0),
    )


def _read_acc_rows(doc, blob, index):
    n_comp, values = _read_glb_accessor(doc, blob, index)
    return [tuple(values[i:i + n_comp]) for i in range(0, len(values), n_comp)]


def _lerp_tuple(a, b, t: float):
    return tuple(av + (bv - av) * t for av, bv in zip(a, b))


def _sub3(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm3(v):
    ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / ln, v[1] / ln, v[2] / ln) if ln > 1e-12 else (0.0, 0.0, 0.0)


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


class _Vert:
    __slots__ = ('pos', 'nrm', 'uv0', 'uv1', 'color', 'joints', 'weights', 'morphs')

    def __init__(self, pos, nrm, uv0, uv1, color, joints, weights, morphs=None):
        self.pos = (float(pos[0]), float(pos[1]), float(pos[2]))
        self.nrm = (float(nrm[0]), float(nrm[1]), float(nrm[2]))
        self.uv0 = (float(uv0[0]), float(uv0[1]))
        self.uv1 = None if uv1 is None else (float(uv1[0]), float(uv1[1]))
        self.color = None if color is None else tuple(float(c) for c in color)
        self.joints = tuple(int(j) for j in joints)
        self.weights = tuple(float(w) for w in weights)
        self.morphs = dict(morphs) if morphs else {}

    def clone(self) -> _Vert:
        return _Vert(
            self.pos, self.nrm, self.uv0, self.uv1, self.color,
            self.joints, self.weights, self.morphs,
        )

    def primary_joint(self) -> int:
        best_k = max(range(len(self.weights)), key=lambda k: self.weights[k])
        return self.joints[best_k]

    def set_single_weight(self, joint_slot: int) -> None:
        self.joints = (int(joint_slot), 0, 0, 0)
        self.weights = (1.0, 0.0, 0.0, 0.0)

    def set_dual_weight(self, j0: int, w0: float, j1: int, w1: float) -> None:
        if w0 <= 1e-6:
            self.set_single_weight(j1)
            return
        if w1 <= 1e-6:
            self.set_single_weight(j0)
            return
        total = w0 + w1
        self.joints = (int(j0), int(j1), 0, 0)
        self.weights = (float(w0 / total), float(w1 / total), 0.0, 0.0)


def _lerp_vert(a: _Vert, b: _Vert, t: float) -> _Vert:
    pos = _lerp_tuple(a.pos, b.pos, t)
    nrm_raw = _lerp_tuple(a.nrm, b.nrm, t)
    nlen = math.sqrt(_dot(nrm_raw, nrm_raw))
    nrm = tuple(v / nlen for v in nrm_raw) if nlen > 1e-9 else a.nrm
    uv0 = _lerp_tuple(a.uv0, b.uv0, t)
    uv1 = None if (a.uv1 is None or b.uv1 is None) else _lerp_tuple(a.uv1, b.uv1, t)
    color = None if (a.color is None or b.color is None) else _lerp_tuple(a.color, b.color, t)
    morphs = {}
    if a.morphs or b.morphs:
        zero = (0.0, 0.0, 0.0)
        for k in set(a.morphs) | set(b.morphs):
            morphs[k] = _lerp_tuple(a.morphs.get(k, zero), b.morphs.get(k, zero), t)
    return _Vert(pos, nrm, uv0, uv1, color, a.joints, a.weights, morphs)


def _split_poly_at_plane(poly: list[_Vert], axis: int, cut: float, eps: float = 1e-6) -> tuple[list[_Vert], list[_Vert]]:
    """Split a convex polygon by plane `p[axis] == cut` into (below_or_on, above_or_on)."""
    below: list[_Vert] = []
    above: list[_Vert] = []
    n = len(poly)
    for i in range(n):
        cur = poly[i]
        nxt = poly[(i + 1) % n]
        dc = cur.pos[axis] - cut
        dn = nxt.pos[axis] - cut
        if dc <= eps:
            below.append(cur.clone())
        if dc >= -eps:
            above.append(cur.clone())
        if (dc < -eps and dn > eps) or (dc > eps and dn < -eps):
            t = (cut - cur.pos[axis]) / (nxt.pos[axis] - cur.pos[axis])
            mid_v = _lerp_vert(cur, nxt, t)
            # Snap cut axis exactly to `cut` so adjacent slabs match bit-for-bit.
            p_list = list(mid_v.pos)
            p_list[axis] = float(cut)
            mid_v.pos = (p_list[0], p_list[1], p_list[2])
            below.append(mid_v)
            above.append(mid_v.clone())
    return below, above


def _dedup_poly(poly: list[_Vert], tol: float = 1e-6) -> list[_Vert]:
    out: list[_Vert] = []
    for v in poly:
        if out:
            d = _sub3(v.pos, out[-1].pos)
            if _dot(d, d) <= tol * tol:
                continue
        out.append(v)
    if len(out) >= 2:
        d = _sub3(out[0].pos, out[-1].pos)
        if _dot(d, d) <= tol * tol:
            out.pop()
    return out


def _slice_triangle(v0: _Vert, v1: _Vert, v2: _Vert, axis: int, cuts: list[float]) -> list[tuple[_Vert, _Vert, _Vert]]:
    """Slice a single triangle against sorted parallel planes along `axis`."""
    lo = min(v0.pos[axis], v1.pos[axis], v2.pos[axis])
    hi = max(v0.pos[axis], v1.pos[axis], v2.pos[axis])
    active = [c for c in cuts if lo + 1e-5 < c < hi - 1e-5]
    if not active:
        return [(v0, v1, v2)]

    pieces: list[list[_Vert]] = [[v0, v1, v2]]
    for cut in active:
        next_pieces: list[list[_Vert]] = []
        for poly in pieces:
            p_lo = min(v.pos[axis] for v in poly)
            p_hi = max(v.pos[axis] for v in poly)
            if cut <= p_lo + 1e-5 or cut >= p_hi - 1e-5:
                next_pieces.append(poly)
                continue
            b_poly, a_poly = _split_poly_at_plane(poly, axis, cut)
            b_clean = _dedup_poly(b_poly)
            a_clean = _dedup_poly(a_poly)
            if len(b_clean) >= 3:
                next_pieces.append(b_clean)
            if len(a_clean) >= 3:
                next_pieces.append(a_clean)
        pieces = next_pieces

    tris: list[tuple[_Vert, _Vert, _Vert]] = []
    for poly in pieces:
        for k in range(1, len(poly) - 1):
            a, b, c = poly[0], poly[k], poly[k + 1]
            cr = _cross(_sub3(b.pos, a.pos), _sub3(c.pos, a.pos))
            if _dot(cr, cr) > 1e-14:
                tris.append((a.clone(), b.clone(), c.clone()))
    return tris


def _c1_trap_ramp(u: float, ease: float = 0.20) -> float:
    """C1 trapezoidal-velocity ramp on [0, 1]: zero derivative at ends (no tangent kink) + linear middle."""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    e = max(0.0, min(0.49, float(ease)))
    if e <= 1e-6:
        return u
    m = 1.0 / (1.0 - e)
    if u < e:
        return 0.5 * m * (u * u) / e
    if u > 1.0 - e:
        d = 1.0 - u
        return 1.0 - 0.5 * m * (d * d) / e
    return 0.5 * m * e + m * (u - e)


def _smooth_cut_planes(a_min: float, a_max: float, band_lo: float, band_hi: float) -> list[float]:
    """Generate dense 0.25px-scale joint rings inside `[band_lo, band_hi]` plus 1px rings outside."""
    cuts: list[float] = []
    n_band = 16
    span = band_hi - band_lo
    for i in range(n_band + 1):
        c = band_lo + span * (i / float(n_band))
        if a_min + 1e-4 < c < a_max - 1e-4:
            cuts.append(c)
    # 1px grid rings outside the transition band
    step = _PX_M
    k = 1
    while band_lo - k * step > a_min + 1e-3:
        cuts.append(band_lo - k * step)
        k += 1
    k = 1
    while band_hi + k * step < a_max - 1e-3:
        cuts.append(band_hi + k * step)
        k += 1
    cuts.sort()
    dedup: list[float] = []
    for c in cuts:
        if not dedup or c - dedup[-1] > 1e-4:
            dedup.append(c)
    return dedup


def _v_match_key(v: _Vert):
    return (
        v.primary_joint(),
        tuple(round(c, 5) for c in v.pos),
        tuple(round(c, 4) for c in v.nrm),
        tuple(round(c, 5) for c in v.uv0),
    )


def _pair_and_slice_limb_tris(
    tris: list[tuple[_Vert, _Vert, _Vert]],
    axis: int,
    cuts: list[float],
    *,
    bend_axis: int = 0,
    pixel_columns: bool = False,
    sharp_mid: float | None = None,
    bend_inner_sign: int = 1,
) -> list[tuple[_Vert, _Vert, _Vert]]:
    """Reconstruct rectangular cube-face quads before slicing so bands never inherit skewed diagonal cuts.

    - In `smooth` mode (`pixel_columns=True`): splits vertical faces on exact 1px column boundaries so
      vertical Minecraft pixel columns bend cleanly along real mesh edges without affine UV wiggle.
    - In `sharp` mode (`sharp_mid is not None`): emits clean 1-column quads whose hinge diagonals always
      connect `inner-guard <-> outer-miter` (matching `MC_Bent_Body`: crisp straight pixel creases at
      every angle with zero sawtooth wave, collapsing cleanly to 1 undistorted triangle at 90 deg).
    Any non-rectangular/unpaired triangles fall back cleanly to `_slice_triangle`.
    """
    other_axes = [k for k in range(3) if k != axis]
    n_tris = len(tris)
    tri_keys = [[_v_match_key(v) for v in tri] for tri in tris]
    tri_norms = [_norm3(_cross(_sub3(t[1].pos, t[0].pos), _sub3(t[2].pos, t[0].pos))) for t in tris]

    # Map unordered vertex-pair edges -> list of triangle indices sharing that edge
    edge_to_tris: dict[tuple, list[int]] = {}
    for ti, ks in enumerate(tri_keys):
        for a, b in ((ks[0], ks[1]), (ks[1], ks[2]), (ks[2], ks[0])):
            ek = (a, b) if a <= b else (b, a)
            edge_to_tris.setdefault(ek, []).append(ti)

    used = [False] * n_tris
    out_tris: list[tuple[_Vert, _Vert, _Vert]] = []

    for ek, owners in edge_to_tris.items():
        if len(owners) != 2:
            continue
        i, j = owners
        if used[i] or used[j]:
            continue
        if _dot(tri_norms[i], tri_norms[j]) < 0.999:
            continue
        # Collect the 4 distinct vertices of the quad
        v_by_k = {}
        for v, k in zip(tris[i], tri_keys[i]):
            v_by_k[k] = v
        for v, k in zip(tris[j], tri_keys[j]):
            v_by_k[k] = v
        if len(v_by_k) != 4:
            continue
        q_verts = list(v_by_k.values())
        lo = min(v.pos[axis] for v in q_verts)
        hi = max(v.pos[axis] for v in q_verts)
        if hi - lo <= 1e-4:
            continue  # Horizontal cap quad -> no slicing needed

        bots = [v for v in q_verts if abs(v.pos[axis] - lo) <= 1e-4]
        tops = [v for v in q_verts if abs(v.pos[axis] - hi) <= 1e-4]
        if len(bots) != 2 or len(tops) != 2:
            continue

        # Match each bottom vertex to the top vertex directly above it along `axis`
        b0, b1 = bots[0], bots[1]
        d00 = sum((b0.pos[k] - tops[0].pos[k]) ** 2 for k in other_axes)
        d01 = sum((b0.pos[k] - tops[1].pos[k]) ** 2 for k in other_axes)
        if d00 <= d01:
            t0, t1 = tops[0], tops[1]
        else:
            t0, t1 = tops[1], tops[0]
        if (sum((b0.pos[k] - t0.pos[k]) ** 2 for k in other_axes) > 1e-6
                or sum((b1.pos[k] - t1.pos[k]) ** 2 for k in other_axes) > 1e-6):
            continue

        # Preserve exact original face winding
        if _dot(_cross(_sub3(b1.pos, b0.pos), _sub3(t1.pos, b0.pos)), tri_norms[i]) < 0.0:
            b0, b1 = b1, b0
            t0, t1 = t1, t0

        used[i] = used[j] = True
        active = [c for c in cuts if lo + 1e-5 < c < hi - 1e-5]
        ys = [lo] + active + [hi]
        horiz_span = math.sqrt(sum((b1.pos[k] - b0.pos[k]) ** 2 for k in other_axes))
        n_cols = max(1, min(12, int(round(horiz_span / _PX_M)))) if pixel_columns else 1
        spans_bend = abs(b1.pos[bend_axis] - b0.pos[bend_axis]) > 1e-4

        grid: list[list[_Vert]] = []
        inv_h = 1.0 / (hi - lo)
        for yv in ys:
            vf = (yv - lo) * inv_h
            lv = _lerp_vert(b0, t0, vf)
            rv = _lerp_vert(b1, t1, vf)
            lp = list(lv.pos); lp[axis] = float(yv); lv.pos = (lp[0], lp[1], lp[2])
            rp = list(rv.pos); rp[axis] = float(yv); rv.pos = (rp[0], rp[1], rp[2])
            row = [lv, rv] if n_cols == 1 else [_lerp_vert(lv, rv, c / float(n_cols)) for c in range(n_cols + 1)]
            grid.append(row)

        for r in range(len(ys) - 1):
            y_lo, y_hi = ys[r], ys[r + 1]
            for c in range(n_cols):
                q00 = grid[r][c]
                q10 = grid[r][c + 1]
                q11 = grid[r + 1][c + 1]
                q01 = grid[r + 1][c]
                # Choose diagonal connecting `inner-guard <-> outer-miter` on sharp hinge bands
                use_alt_diag = False
                if sharp_mid is not None and spans_bend and n_cols == 1:
                    left_is_inner = (q00.pos[bend_axis] * bend_inner_sign) > (q10.pos[bend_axis] * bend_inner_sign)
                    if abs(y_lo - sharp_mid) < 1e-4:
                        # Upper hinge band [mid -> mid+R]: connect inner-top <-> outer-bot
                        use_alt_diag = left_is_inner
                    elif abs(y_hi - sharp_mid) < 1e-4:
                        # Lower hinge band [mid-R -> mid]: connect inner-bot <-> outer-top
                        use_alt_diag = not left_is_inner
                if use_alt_diag:
                    out_tris.append((q00.clone(), q10.clone(), q01.clone()))
                    out_tris.append((q10.clone(), q11.clone(), q01.clone()))
                else:
                    out_tris.append((q00.clone(), q10.clone(), q11.clone()))
                    out_tris.append((q00.clone(), q11.clone(), q01.clone()))

    # Fallback for horizontal caps and any non-rectangular triangles
    for ti, tri in enumerate(tris):
        if not used[ti]:
            out_tris.extend(_slice_triangle(tri[0], tri[1], tri[2], axis, cuts))
    return out_tris


def _inset_segment_vert(
    vtx: _Vert,
    cross_axes: list[int],
    center_pt: list[float],
    inset: float,
) -> None:
    """Shift a lower-segment vertex slightly inward on both cross-section axes to prevent Z-fighting."""
    p = list(vtx.pos)
    changed = False
    for ax in cross_axes:
        delta = p[ax] - center_pt[ax]
        if abs(delta) > inset:
            p[ax] = p[ax] - inset if delta > 0.0 else p[ax] + inset
            changed = True
    if changed:
        vtx.pos = (p[0], p[1], p[2])


def _build_segment_cap_tris(
    side_tris: list[tuple[_Vert, _Vert, _Vert]],
    *,
    axis: int,
    bend_axis: int,
    outer_sign: int,
    lateral_axis: int,
    cut_y: float,
    cap_y: float,
    outward_sign: int,
    center_pt: list[float],
    joint_slot: int,
) -> list[tuple[_Vert, _Vert, _Vert]]:
    """Build a watertight cut-plane cap with planar parallel-strip UV projection.

    Projects the entire cap polygon (4-sided plain or 8-sided beveled) linearly onto the outer
    face's bordering texel row along `lateral_axis` so pixels continue straight across the joint
    cap as crisp rectangular stripes with zero diagonal-triangle distortion and zero atlas bleed.
    """
    cap_nrm = [0.0, 0.0, 0.0]
    cap_nrm[axis] = float(outward_sign)
    cap_nrm_t = (cap_nrm[0], cap_nrm[1], cap_nrm[2])

    seen_edges: set[tuple[tuple[float, float, float], tuple[float, float, float]]] = set()
    boundary_edges: list[tuple[_Vert, _Vert, _Vert]] = []
    for tri in side_tris:
        on_cut = [v for v in tri if abs(v.pos[axis] - cut_y) <= 1e-4]
        off_cut = [v for v in tri if abs(v.pos[axis] - cut_y) > 1e-4]
        if len(on_cut) != 2 or len(off_cut) != 1:
            continue
        va, vb = on_cut[0], on_cut[1]
        vc = off_cut[0]
        if sum((va.pos[k] - vb.pos[k]) ** 2 for k in range(3)) <= 1e-10:
            continue
        ka = tuple(round(x, 5) for x in va.pos)
        kb = tuple(round(x, 5) for x in vb.pos)
        edge_key = (ka, kb) if ka <= kb else (kb, ka)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        boundary_edges.append((va, vb, vc))

    if not boundary_edges:
        return []

    # Group boundary edges into connected cross-section loops (handles mobs like `parched` where
    # outer tattered cloth and inner bone sit under the same limb bone as nested loops).
    def _vkey(v: _Vert) -> tuple[float, float]:
        return (round(v.pos[bend_axis], 4), round(v.pos[lateral_axis], 4))

    adj: dict[tuple[float, float], list[int]] = {}
    for ei, (va, vb, _vc) in enumerate(boundary_edges):
        adj.setdefault(_vkey(va), []).append(ei)
        adj.setdefault(_vkey(vb), []).append(ei)

    visited: set[int] = set()
    loops: list[list[tuple[_Vert, _Vert, _Vert]]] = []
    for start_ei in range(len(boundary_edges)):
        if start_ei in visited:
            continue
        comp_idx: list[int] = []
        stack = [start_ei]
        visited.add(start_ei)
        while stack:
            cur = stack.pop()
            comp_idx.append(cur)
            va, vb, _ = boundary_edges[cur]
            for vk in (_vkey(va), _vkey(vb)):
                for nxt in adj.get(vk, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        stack.append(nxt)
        loops.append([boundary_edges[i] for i in comp_idx])

    def _loop_area(edges: list[tuple[_Vert, _Vert, _Vert]]) -> float:
        bs = [v.pos[bend_axis] for e in edges for v in (e[0], e[1])]
        ls = [v.pos[lateral_axis] for e in edges for v in (e[0], e[1])]
        return (max(bs) - min(bs)) * (max(ls) - min(ls))

    # Outermost loop first (idx 0); inner nested loops stagger slightly inward to prevent coplanar Z-fighting.
    loops.sort(key=_loop_area, reverse=True)
    loop_step = 0.25 * _SEGMENT_CAP_RECESS_M

    caps: list[tuple[_Vert, _Vert, _Vert]] = []
    for loop_idx, loop_edges in enumerate(loops):
        loop_y = float(cap_y) - float(outward_sign) * loop_idx * loop_step
        loop_center = [float(center_pt[0]), float(center_pt[1]), float(center_pt[2])]
        loop_center[axis] = loop_y
        loop_center_t = (loop_center[0], loop_center[1], loop_center[2])

        # Build a single shared planar UV projection per loop from its outer face's bordering texel row.
        outer_edges = [
            e for e in loop_edges
            if abs(e[0].nrm[bend_axis] - float(outer_sign)) < 0.35
            and abs(e[0].pos[lateral_axis] - e[1].pos[lateral_axis]) > 1e-4
        ]
        ref_edges = outer_edges or [
            max(loop_edges, key=lambda e: abs(e[0].pos[lateral_axis] - e[1].pos[lateral_axis]))
        ]
        ref_verts = [v for e in ref_edges for v in (e[0], e[1])]
        v_lo = min(ref_verts, key=lambda v: v.pos[lateral_axis])
        v_hi = max(ref_verts, key=lambda v: v.pos[lateral_axis])
        lat_lo = v_lo.pos[lateral_axis]
        lat_span = v_hi.pos[lateral_axis] - lat_lo
        if abs(lat_span) <= 1e-6:
            lat_span = 1.0

        ra, rb, rc = ref_edges[0]
        v_same = ra if abs(rc.pos[lateral_axis] - ra.pos[lateral_axis]) <= abs(rc.pos[lateral_axis] - rb.pos[lateral_axis]) else rb
        span_y = max(abs(rc.pos[axis] - cut_y), 1e-5)
        t_in = min(0.35, (0.5 * _PX_M) / span_y)
        dv0 = ((rc.uv0[0] - v_same.uv0[0]) * t_in, (rc.uv0[1] - v_same.uv0[1]) * t_in)
        uv0_lo = (v_lo.uv0[0] + dv0[0], v_lo.uv0[1] + dv0[1])
        uv0_hi = (v_hi.uv0[0] + dv0[0], v_hi.uv0[1] + dv0[1])

        uv1_lo = uv1_hi = None
        if v_lo.uv1 is not None and v_hi.uv1 is not None and rc.uv1 is not None and v_same.uv1 is not None:
            dv1 = ((rc.uv1[0] - v_same.uv1[0]) * t_in, (rc.uv1[1] - v_same.uv1[1]) * t_in)
            uv1_lo = (v_lo.uv1[0] + dv1[0], v_lo.uv1[1] + dv1[1])
            uv1_hi = (v_hi.uv1[0] + dv1[0], v_hi.uv1[1] + dv1[1])

        def _project_uv(pos: tuple[float, float, float], lo: tuple[float, float], hi: tuple[float, float]) -> tuple[float, float]:
            t = (pos[lateral_axis] - lat_lo) / lat_span
            t = max(0.02, min(0.98, t))
            return _lerp_tuple(lo, hi, t)

        for va, vb, _vc in loop_edges:
            a = va.clone()
            b = vb.clone()
            c = va.clone()
            pa = list(a.pos); pa[axis] = loop_y; a.pos = (pa[0], pa[1], pa[2])
            pb = list(b.pos); pb[axis] = loop_y; b.pos = (pb[0], pb[1], pb[2])
            c.pos = loop_center_t
            for vtx in (a, b, c):
                vtx.nrm = cap_nrm_t
                vtx.uv0 = _project_uv(vtx.pos, uv0_lo, uv0_hi)
                if uv1_lo is not None and uv1_hi is not None:
                    vtx.uv1 = _project_uv(vtx.pos, uv1_lo, uv1_hi)
                vtx.set_single_weight(joint_slot)
            if a.color is not None and b.color is not None:
                c.color = _lerp_tuple(a.color, b.color, 0.5)

            if _dot(_cross(_sub3(b.pos, a.pos), _sub3(c.pos, a.pos)), cap_nrm_t) < 0.0:
                a, b = b, a
            caps.append((a, b, c))
    return caps


def bendable_glb(
    data: bytes,
    *,
    profile: str = 'biped',
    mode: str = 'sharp',
) -> bytes:
    """Upgrade a Mineprep edit-rig GLB with procedural joint subdivision, Tier-2 bones, and weights.

    - Leaves untouched bones (e.g. `head`, `hat`, `face_*`) and any limb below `min_aspect` unmodified.
    - Preserves all material slots, embedded textures, UVs, vertex colors, and morph targets.
    """
    mode = normalize_bend_mode(mode)
    if mode == 'none':
        return data
    specs = BEND_PROFILES.get(profile)
    if not specs:
        raise ValueError(f'暂不支持该骨架类型的程序化弯曲: {profile!r}')

    doc, blob = read_glb(data)
    doc = copy.deepcopy(doc)
    nodes = doc['nodes']
    skin = doc['skins'][0]
    joints = list(skin['joints'])
    joint_by_name = {nodes[n]['name']: slot for slot, n in enumerate(joints)}
    parents = {child: idx for idx in joints for child in nodes[idx].get('children', ())}
    worlds: dict[int, tuple] = {}

    def world_of(node_idx: int):
        if node_idx not in worlds:
            local = _row_major(nodes[node_idx]['matrix']) if 'matrix' in nodes[node_idx] else _translation_mat(0.0, 0.0, 0.0)
            worlds[node_idx] = _multiply(world_of(parents[node_idx]), local) if node_idx in parents else local
        return worlds[node_idx]

    for n in joints:
        world_of(n)

    def ensure_joint(name: str, parent_name: str, world_pos: tuple[float, float, float]) -> int:
        if name in joint_by_name:
            return joint_by_name[name]
        parent_slot = joint_by_name[parent_name]
        parent_node = joints[parent_slot]
        w_mat = _translation_mat(*world_pos)
        local_mat = _multiply(_inverse_rigid(world_of(parent_node)), w_mat)
        node_idx = len(nodes)
        nodes.append({'name': name, 'matrix': _column_major(local_mat)})
        nodes[parent_node].setdefault('children', []).append(node_idx)
        parents[node_idx] = parent_node
        worlds[node_idx] = w_mat
        slot = len(joints)
        joints.append(node_idx)
        joint_by_name[name] = slot
        return slot

    def reparent_joint(child_name: str, new_parent_name: str) -> None:
        if child_name not in joint_by_name or new_parent_name not in joint_by_name:
            return
        c_node = joints[joint_by_name[child_name]]
        new_p = joints[joint_by_name[new_parent_name]]
        old_p = parents.get(c_node)
        if old_p == new_p:
            return
        if old_p is not None and c_node in nodes[old_p].get('children', ()):
            nodes[old_p]['children'].remove(c_node)
        nodes[new_p].setdefault('children', []).append(c_node)
        parents[c_node] = new_p
        nodes[c_node]['matrix'] = _column_major(_multiply(_inverse_rigid(world_of(new_p)), world_of(c_node)))

    # Decode all primitives preserving exact material indices, UVs, colors, and morph targets.
    mesh_obj = doc['meshes'][0]
    target_names = list(mesh_obj.get('extras', {}).get('targetNames') or ())
    decoded_prims: list[dict] = []
    for prim in mesh_obj['primitives']:
        attrs = prim['attributes']
        pos_rows = _read_acc_rows(doc, blob, attrs['POSITION'])
        nrm_rows = _read_acc_rows(doc, blob, attrs['NORMAL'])
        uv0_rows = _read_acc_rows(doc, blob, attrs['TEXCOORD_0'])
        uv1_rows = _read_acc_rows(doc, blob, attrs['TEXCOORD_1']) if 'TEXCOORD_1' in attrs else None
        col_rows = _read_acc_rows(doc, blob, attrs['COLOR_0']) if 'COLOR_0' in attrs else None
        j_rows = _read_acc_rows(doc, blob, attrs['JOINTS_0'])
        w_rows = _read_acc_rows(doc, blob, attrs['WEIGHTS_0'])
        idx_rows = [int(r[0]) for r in _read_acc_rows(doc, blob, prim['indices'])]
        morph_rows = {}
        for ti, tgt in enumerate(prim.get('targets', ())):
            tname = target_names[ti] if ti < len(target_names) else f'morph_{ti}'
            morph_rows[tname] = _read_acc_rows(doc, blob, tgt['POSITION'])

        p_verts: list[_Vert] = []
        for vi in range(len(pos_rows)):
            vm = {}
            for tname, rows in morph_rows.items():
                d = rows[vi]
                if abs(d[0]) > 1e-7 or abs(d[1]) > 1e-7 or abs(d[2]) > 1e-7:
                    vm[tname] = (float(d[0]), float(d[1]), float(d[2]))
            p_verts.append(_Vert(
                pos_rows[vi],
                nrm_rows[vi],
                uv0_rows[vi],
                uv1_rows[vi] if uv1_rows is not None else None,
                col_rows[vi] if col_rows is not None else None,
                j_rows[vi],
                w_rows[vi],
                vm,
            ))
        p_tris = [
            (p_verts[idx_rows[k]].clone(), p_verts[idx_rows[k + 1]].clone(), p_verts[idx_rows[k + 2]].clone())
            for k in range(0, len(idx_rows), 3)
        ]
        decoded_prims.append({
            'material': prim.get('material', 0),
            'has_uv1': uv1_rows is not None,
            'has_color': col_rows is not None,
            'has_targets': bool(prim.get('targets')),
            'tris': p_tris,
        })

    # Process each configured bendable limb / torso segment.
    applied_any = False
    for spec in specs:
        upper_name = spec['upper']
        if upper_name not in joint_by_name:
            continue
        upper_slot = joint_by_name[upper_name]
        axis = int(spec['axis'])
        direction = int(spec['direction'])

        # Measure primary limb AABB strictly from `upper` vertices (ignore overlays so joint sits dead-center).
        primary_pts = [
            v.pos
            for dp in decoded_prims
            for tri in dp['tris']
            for v in tri
            if v.primary_joint() == upper_slot
        ]
        if not primary_pts:
            continue

        mins = [min(p[k] for p in primary_pts) for k in range(3)]
        maxs = [max(p[k] for p in primary_pts) for k in range(3)]
        extents = [maxs[k] - mins[k] for k in range(3)]
        length = extents[axis]
        cross_axes = [k for k in range(3) if k != axis]
        thick = min(extents[k] for k in cross_axes)
        if length <= 1e-5 or (length / max(thick, 1e-5)) < float(spec['min_aspect']):
            continue

        mid = 0.5 * (mins[axis] + maxs[axis])
        center_pt = [0.5 * (mins[k] + maxs[k]) for k in range(3)]
        bend_axis = int(spec.get('bend_plane_axis', 0))
        bend_inner_sign = int(spec.get('bend_inner_sign', 1))
        lateral_axis = [k for k in range(3) if k != axis and k != bend_axis][0]
        use_segment = (mode == 'segment') and not bool(spec.get('always_smooth', False))
        use_sharp = (mode == 'sharp') and not bool(spec.get('always_smooth', False)) and bool(spec.get('miter'))

        mid_pt = (center_pt[0], center_pt[1], center_pt[2])
        lower_pt = list(center_pt)
        if use_segment:
            # Place hinge halfway toward the outer edge (+-1 px on 4px limbs): cuts the 90 deg
            # opening in half (2px -> 1px) while preserving 3px lower-limb reach (no curling up).
            outer_edge = mins[bend_axis] if bend_inner_sign > 0 else maxs[bend_axis]
            lower_pt[bend_axis] = center_pt[bend_axis] + _SEGMENT_HINGE_BIAS * (outer_edge - center_pt[bend_axis])
        lower_name = spec['lower']
        lower_slot = ensure_joint(lower_name, upper_name, (lower_pt[0], lower_pt[1], lower_pt[2]))

        tip_name = spec.get('tip')
        if tip_name:
            tip_pt = list(center_pt)
            tip_pt[axis] = mins[axis] if direction < 0 else maxs[axis]
            ensure_joint(tip_name, lower_name, (tip_pt[0], tip_pt[1], tip_pt[2]))

        miter_slot = None
        if use_sharp:
            miter_slot = ensure_joint(spec['miter'], upper_name, mid_pt)

        # Reparent upper children (e.g. head/arms from `body` -> `upper_body`) keeping exact world positions.
        for child_name in spec.get('reparent_children', ()):
            if child_name in joint_by_name:
                c_node = joints[joint_by_name[child_name]]
                if parents.get(c_node) == joints[upper_slot]:
                    reparent_joint(child_name, lower_name)

        # Collect slots belonging to this limb (primary + its overlays like sleeve/pants/jacket).
        limb_slots = {upper_slot}
        for ov_name in spec.get('overlays', ()):
            if ov_name in joint_by_name:
                limb_slots.add(joint_by_name[ov_name])

        if use_segment:
            cuts = [mid]
            band_up = band_down = smooth_ease = 0.0
        elif use_sharp:
            # Guard rings at `mid ± R` (R = limb half-depth along front-back bend plane, e.g. 2px on Steve/Alex)
            # keep upper sleeves (y >= 20px) and lower forearms/shins (y <= 16px) 100% rigid and undistorted
            # while confining the miter deformation strictly to the central elbow/knee hinge zone.
            d_guard = min(0.42 * length, 0.5 * extents[bend_axis])
            cuts = [mid]
            if d_guard > 1e-4:
                if mins[axis] + 1e-4 < mid - d_guard < mid - 1e-4:
                    cuts.append(mid - d_guard)
                if mid + 1e-4 < mid + d_guard < maxs[axis] - 1e-4:
                    cuts.append(mid + d_guard)
                cuts.sort()
            band_up = band_down = smooth_ease = 0.0
        else:
            band_frac = float(spec.get('smooth_band_frac', 0.36))
            band_up = min(band_frac * length, float(spec.get('smooth_band_up_px', 2.0)) * _PX_M)
            band_down = min(band_frac * length, float(spec.get('smooth_band_down_px', 2.0)) * _PX_M)
            smooth_ease = float(spec.get('smooth_ease', 0.20))
            if direction < 0:
                band_lo, band_hi = mid - band_down, mid + band_up
            else:
                band_lo, band_hi = mid - band_up, mid + band_down
            cuts = _smooth_cut_planes(mins[axis], maxs[axis], band_lo, band_hi)

        def assign_weight(vtx: _Vert) -> None:
            s = direction * (vtx.pos[axis] - mid)
            if use_sharp:
                if abs(s) <= 1e-4 and miter_slot is not None:
                    vtx.set_single_weight(miter_slot)
                elif s < 0.0:
                    vtx.set_single_weight(upper_slot)
                else:
                    vtx.set_single_weight(lower_slot)
            else:
                total = band_up + band_down
                u = (s + band_up) / total if total > 1e-6 else (1.0 if s >= 0.0 else 0.0)
                w_low = _c1_trap_ramp(u, smooth_ease)
                vtx.set_dual_weight(upper_slot, 1.0 - w_low, lower_slot, w_low)

        for dp in decoded_prims:
            keep_tris: list[tuple[_Vert, _Vert, _Vert]] = []
            primary_tris: list[tuple[_Vert, _Vert, _Vert]] = []
            overlay_tris: list[tuple[_Vert, _Vert, _Vert]] = []
            for tri in dp['tris']:
                v0, v1, v2 = tri
                j0, j1, j2 = v0.primary_joint(), v1.primary_joint(), v2.primary_joint()
                if j0 == upper_slot and j1 == upper_slot and j2 == upper_slot:
                    primary_tris.append(tri)
                elif j0 in limb_slots and j1 in limb_slots and j2 in limb_slots:
                    overlay_tris.append(tri)
                else:
                    keep_tris.append(tri)

            if use_segment:
                # Extruded 3D overlays (from extrude.py) already have inward backing faces and
                # native horizontal pixel-boundary rim walls at y=mid; only plain 2D overlays need caps.
                is_extruded_overlay = any(
                    abs(t[0].nrm[axis]) < 0.5
                    and sum(
                        t[0].nrm[k] * (((t[0].pos[k] + t[1].pos[k] + t[2].pos[k]) / 3.0) - center_pt[k])
                        for k in cross_axes
                    ) < -1e-4
                    for t in overlay_tris
                )
                upper_primary: list[tuple[_Vert, _Vert, _Vert]] = []
                lower_primary: list[tuple[_Vert, _Vert, _Vert]] = []
                upper_overlay: list[tuple[_Vert, _Vert, _Vert]] = []
                lower_overlay: list[tuple[_Vert, _Vert, _Vert]] = []
                for is_primary, group in ((True, primary_tris), (False, overlay_tris)):
                    if not group:
                        continue
                    sliced = _pair_and_slice_limb_tris(
                        group,
                        axis,
                        cuts,
                        bend_axis=bend_axis,
                        pixel_columns=False,
                        sharp_mid=None,
                        bend_inner_sign=bend_inner_sign,
                    )
                    for sa, sb, sc in sliced:
                        cy = (sa.pos[axis] + sb.pos[axis] + sc.pos[axis]) / 3.0
                        is_lower = (direction * (cy - mid)) >= 0.0
                        slot = lower_slot if is_lower else upper_slot
                        for vtx in (sa, sb, sc):
                            if is_lower:
                                _inset_segment_vert(vtx, cross_axes, center_pt, _SEGMENT_INSET_M)
                            vtx.set_single_weight(slot)
                        keep_tris.append((sa, sb, sc))
                        if is_primary:
                            (lower_primary if is_lower else upper_primary).append((sa, sb, sc))
                        elif not is_extruded_overlay:
                            (lower_overlay if is_lower else upper_overlay).append((sa, sb, sc))
                # Cap cut cross-sections in 4 strictly non-coplanar planes along `direction`:
                # upper_primary (-0.5*recess) < upper_overlay (0) < lower_overlay (+recess) < lower_primary (+1.5*recess)
                half_recess = 0.5 * _SEGMENT_CAP_RECESS_M
                cap_kw = dict(
                    axis=axis,
                    bend_axis=bend_axis,
                    outer_sign=-bend_inner_sign,
                    lateral_axis=lateral_axis,
                    cut_y=mid,
                    center_pt=center_pt,
                )
                if upper_primary:
                    keep_tris.extend(_build_segment_cap_tris(
                        upper_primary,
                        cap_y=mid - direction * half_recess,
                        outward_sign=direction,
                        joint_slot=upper_slot,
                        **cap_kw,
                    ))
                if upper_overlay:
                    keep_tris.extend(_build_segment_cap_tris(
                        upper_overlay,
                        cap_y=mid,
                        outward_sign=direction,
                        joint_slot=upper_slot,
                        **cap_kw,
                    ))
                if lower_overlay:
                    keep_tris.extend(_build_segment_cap_tris(
                        lower_overlay,
                        cap_y=mid + direction * _SEGMENT_CAP_RECESS_M,
                        outward_sign=-direction,
                        joint_slot=lower_slot,
                        **cap_kw,
                    ))
                if lower_primary:
                    keep_tris.extend(_build_segment_cap_tris(
                        lower_primary,
                        cap_y=mid + direction * (_SEGMENT_CAP_RECESS_M + half_recess),
                        outward_sign=-direction,
                        joint_slot=lower_slot,
                        **cap_kw,
                    ))
            else:
                limb_tris = primary_tris + overlay_tris
                sliced = _pair_and_slice_limb_tris(
                    limb_tris,
                    axis,
                    cuts,
                    bend_axis=bend_axis,
                    pixel_columns=not use_sharp,
                    sharp_mid=mid if use_sharp else None,
                    bend_inner_sign=bend_inner_sign,
                )
                for sa, sb, sc in sliced:
                    assign_weight(sa)
                    assign_weight(sb)
                    assign_weight(sc)
                    keep_tris.append((sa, sb, sc))
            dp['tris'] = keep_tris
        applied_any = True

    if not applied_any:
        return data

    return _repack_bend_glb(doc, blob, nodes, joints, worlds, decoded_prims, target_names)


def _repack_bend_glb(doc, old_blob, nodes, joints, worlds, decoded_prims, target_names) -> bytes:
    """Repack modified skeleton and sliced primitives while preserving original images & materials."""
    out_blob = bytearray()
    views: list[dict] = []
    accessors: list[dict] = []

    def add_view(raw_bytes: bytes) -> int:
        out_blob.extend(b'\x00' * (-len(out_blob) % 4))
        idx = len(views)
        views.append({'buffer': 0, 'byteOffset': len(out_blob), 'byteLength': len(raw_bytes)})
        out_blob.extend(raw_bytes)
        return idx

    def add_acc(rows, fmt: str, comp_type: int, kind: str, *, with_bounds: bool = False) -> int:
        rows = list(rows)
        flat = [x for r in rows for x in r]
        v_idx = add_view(struct.pack(f'<{len(flat)}{fmt}', *flat))
        acc = {'bufferView': v_idx, 'componentType': comp_type, 'count': len(rows), 'type': kind}
        if with_bounds and rows:
            acc['min'] = [float(min(col)) for col in zip(*rows)]
            acc['max'] = [float(max(col)) for col in zip(*rows)]
        accessors.append(acc)
        return len(accessors) - 1

    # Preserve embedded images verbatim.
    new_images = []
    for img in doc.get('images', ()):
        entry = copy.deepcopy(img)
        if 'bufferView' in entry:
            bv = doc['bufferViews'][entry['bufferView']]
            off = bv.get('byteOffset', 0)
            raw_img = old_blob[off:off + bv['byteLength']]
            entry['bufferView'] = add_view(bytes(raw_img))
        new_images.append(entry)

    # Pack each primitive deduplicating identical vertices (keeps flat face normals crisp across edges
    # while preserving shared 4-vertex quads on coplanar faces for downstream face upgrades).
    def _vert_key(v: _Vert):
        return (
            tuple(round(x, 6) for x in v.pos),
            tuple(round(x, 5) for x in v.nrm),
            tuple(round(x, 6) for x in v.uv0),
            tuple(round(x, 6) for x in v.uv1) if v.uv1 is not None else None,
            tuple(round(x, 5) for x in v.color) if v.color is not None else None,
            v.joints,
            tuple(round(x, 5) for x in v.weights),
            tuple((k, tuple(round(x, 6) for x in d)) for k, d in sorted(v.morphs.items())) if v.morphs else (),
        )

    out_prims = []
    for dp in decoded_prims:
        tris = dp['tris']
        if not tris:
            continue
        sub_verts: list[_Vert] = []
        vmap: dict = {}
        indices: list[tuple[int]] = []
        for a, b, c in tris:
            for v in (a, b, c):
                vk = _vert_key(v)
                idx = vmap.get(vk)
                if idx is None:
                    idx = len(sub_verts)
                    vmap[vk] = idx
                    sub_verts.append(v)
                indices.append((idx,))

        attrs = {
            'POSITION': add_acc((v.pos for v in sub_verts), 'f', 5126, 'VEC3', with_bounds=True),
            'NORMAL': add_acc((v.nrm for v in sub_verts), 'f', 5126, 'VEC3'),
            'TEXCOORD_0': add_acc((v.uv0 for v in sub_verts), 'f', 5126, 'VEC2'),
        }
        if dp['has_uv1']:
            attrs['TEXCOORD_1'] = add_acc((v.uv1 or v.uv0 for v in sub_verts), 'f', 5126, 'VEC2')
        if dp['has_color']:
            attrs['COLOR_0'] = add_acc((v.color or (1.0, 0.5, 0.5, 1.0) for v in sub_verts), 'f', 5126, 'VEC4')
        attrs['JOINTS_0'] = add_acc((v.joints for v in sub_verts), 'H', 5123, 'VEC4')
        attrs['WEIGHTS_0'] = add_acc((v.weights for v in sub_verts), 'f', 5126, 'VEC4')
        ind_acc = add_acc(indices, 'I', 5125, 'SCALAR')
        prim = {'attributes': attrs, 'indices': ind_acc, 'material': dp['material']}
        if dp['has_targets'] and target_names:
            zero_acc = add_acc(((0.0, 0.0, 0.0) for _ in sub_verts), 'f', 5126, 'VEC3', with_bounds=True)
            targets = []
            for tname in target_names:
                if any(tname in v.morphs for v in sub_verts):
                    pos_acc = add_acc(
                        (v.morphs.get(tname, (0.0, 0.0, 0.0)) for v in sub_verts),
                        'f', 5126, 'VEC3', with_bounds=True,
                    )
                else:
                    pos_acc = zero_acc
                targets.append({'POSITION': pos_acc, 'NORMAL': zero_acc})
            prim['targets'] = targets
        out_prims.append(prim)

    # Rebuild compact joint node list and InverseBindMatrices.
    old_to_new = {old_idx: new_idx for new_idx, old_idx in enumerate(joints)}
    clean_nodes = []
    ibms = []
    for old_idx in joints:
        nd = copy.deepcopy(nodes[old_idx])
        kids = [old_to_new[c] for c in nd.get('children', ()) if c in old_to_new]
        if kids:
            nd['children'] = kids
        else:
            nd.pop('children', None)
        clean_nodes.append(nd)
        ibms.append(_column_major(_inverse_rigid(worlds[old_idx])))

    ibm_acc = add_acc(ibms, 'f', 5126, 'MAT4')
    mesh_name = doc['meshes'][0].get('name', 'Model')
    out_mesh = {'name': mesh_name, 'primitives': out_prims}
    if target_names and any(dp['has_targets'] for dp in decoded_prims):
        out_mesh['extras'] = {'targetNames': list(target_names)}
        out_mesh['weights'] = [0.0] * len(target_names)

    mesh_node_idx = len(clean_nodes)
    clean_nodes.append({'name': mesh_name, 'mesh': 0, 'skin': 0})

    out_doc = {
        'asset': {'version': '2.0', 'generator': 'Mineprep BendBuilder'},
        'scene': 0,
        'scenes': [{'nodes': [0, mesh_node_idx]}],
        'nodes': clean_nodes,
        'skins': [{
            'name': doc['skins'][0].get('name', mesh_name + '_Skeleton'),
            'skeleton': 0,
            'joints': list(range(len(joints))),
            'inverseBindMatrices': ibm_acc,
        }],
        'meshes': [out_mesh],
        'materials': copy.deepcopy(doc.get('materials', ())),
        'textures': copy.deepcopy(doc.get('textures', ())),
        'images': new_images,
        'samplers': copy.deepcopy(doc.get('samplers', [{'magFilter': 9728, 'minFilter': 9728}])),
        'accessors': accessors,
        'bufferViews': views,
        'buffers': [{'byteLength': len(out_blob)}],
    }
    return pack_glb(out_doc, out_blob)
