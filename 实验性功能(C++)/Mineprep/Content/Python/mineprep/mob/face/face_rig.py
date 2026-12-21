"""Curve mapping, Sequencer attachment and baking for the shared facial Control Rig."""
from __future__ import annotations

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from ..rig_assets import load_control_rig
from .capabilities import describe_actor_capabilities, setup_face_skeleton
from .materials import _warn_face
from .protocol import (
    DEFAULT_EYE_BOUNDS,
    FACE_CURVES,
    FACE_RIG_CR_PATH,
)

_FACE_CURVE_SET = frozenset(FACE_CURVES)

_CURVE_CLAMP: dict[str, tuple[float, float]] = {
    'face_blink_l': (0.0, 1.0),
    'face_blink_r': (0.0, 1.0),
    'face_eye_wide': (-1.5, 1.5),
    'face_pupil_scale': (-1.5, 1.5),
    'face_look_x_l': (-2.0, 2.0),
    'face_look_x_r': (-2.0, 2.0),
    'face_look_y': (-2.0, 2.0),
    'face_brow_y_l': (-1.0, 1.0),
    'face_brow_y_r': (-1.0, 1.0),
    'face_brow_rot_l': (-1.0, 1.0),
    'face_brow_rot_r': (-1.0, 1.0),
    'face_mouth_open': (-1.0, 1.0),
    'face_mouth_wide': (-1.0, 1.0),
    'face_mouth_smile': (-1.0, 1.0),
    'face_mouth_x': (-1.0, 1.0),
    'face_mouth_y': (-1.0, 1.0),
    'face_mouth_round': (0.0, 1.0),
}


_DEFAULT_OVERFLOW_X = 0.5
_DEFAULT_OVERFLOW_Y = 1.0


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _pupil_base_bounds(pupil_rest_mode: int) -> tuple[tuple[float, float], tuple[float, float]]:
    if pupil_rest_mode < 0:
        return (0.0, 1.0), (-1.0, 0.0)
    if pupil_rest_mode > 0:
        return (-1.0, 0.0), (0.0, 1.0)
    return (0.0, 0.0), (0.0, 0.0)


def _forward_clamp_look_x(
    gx: float,
    cx: float,
    pupil_rest_mode: int,
    ov_x: float,
    pupil_scale: float = 0.0,
    eye_bounds: dict[str, float] | None = None,
) -> tuple[float, float]:
    """Exact Python mirror of `CR_MC_Face` v5 two-step horizontal gaze clamping (socket+overflow, then head+scale)."""
    eb = eye_bounds or DEFAULT_EYE_BOUNDS
    ov = _clamp(float(ov_x), 0.0, 1.0)
    (base_lo_l, base_hi_l), (base_lo_r, base_hi_r) = _pupil_base_bounds(int(pupil_rest_mode))
    step1_l = _clamp(float(gx) + float(cx), base_lo_l - ov, base_hi_l + ov)
    step1_r = _clamp(float(gx) - float(cx), base_lo_r - ov, base_hi_r + ov)

    m_in = max(0.0, float(eb.get('margin_in', DEFAULT_EYE_BOUNDS['margin_in'])))
    m_out = max(0.0, float(eb.get('margin_out', DEFAULT_EYE_BOUNDS['margin_out'])))
    shift = max(0.0, float(eb.get('scale_shift', DEFAULT_EYE_BOUNDS['scale_shift'])))
    grow = max(0.0, float(pupil_scale)) * shift

    raw_lo_l = -m_in + grow
    raw_hi_l = m_out - grow
    mid_l = 0.5 * (raw_lo_l + raw_hi_l)
    safe_lo_l = min(raw_lo_l, mid_l)
    safe_hi_l = max(raw_hi_l, mid_l)

    raw_lo_r = -m_out + grow
    raw_hi_r = m_in - grow
    mid_r = -mid_l
    safe_lo_r = min(raw_lo_r, mid_r)
    safe_hi_r = max(raw_hi_r, mid_r)

    return (
        _clamp(_clamp(step1_l, safe_lo_l, safe_hi_l), -2.0, 2.0),
        _clamp(_clamp(step1_r, safe_lo_r, safe_hi_r), -2.0, 2.0),
    )


def _sample_recorded_float_curve(
    raw_times,
    raw_vals,
    target_times: list[float],
    dt: float,
) -> list[float]:
    """Sample an `AnimationRecorder`-exported float curve at `target_times` (seconds).

    `AnimationRecorder` only emits keys on frames where `bIsCurveValid` was true, saving each key's
    real timestamp. Target times outside `[raw_times[0], raw_times[-1]]` (beyond `0.5 * dt`) or inside
    unrecorded inactive gaps wider than `1.5 * dt` therefore evaluate to `0.0`.
    """
    n = min(len(raw_times), len(raw_vals))
    if n == 0:
        return [0.0] * len(target_times)
    pairs = sorted((float(raw_times[i]), float(raw_vals[i])) for i in range(n))
    ts = [p[0] for p in pairs]
    vs = [p[1] for p in pairs]
    snap_tol = max(1e-5, 0.5 * float(dt))
    gap_tol = max(2e-5, 1.5 * float(dt))

    out: list[float] = []
    for t in target_times:
        tf = float(t)
        if tf < ts[0] - snap_tol or tf > ts[-1] + snap_tol:
            out.append(0.0)
            continue
        if tf <= ts[0]:
            out.append(vs[0])
            continue
        if tf >= ts[-1]:
            out.append(vs[-1])
            continue
        lo, hi = 0, n - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if ts[mid] <= tf:
                lo = mid
            else:
                hi = mid
        span = ts[hi] - ts[lo]
        if span > gap_tol:
            if abs(tf - ts[lo]) <= snap_tol:
                out.append(vs[lo])
            elif abs(tf - ts[hi]) <= snap_tol:
                out.append(vs[hi])
            else:
                out.append(0.0)
        elif span <= 1e-9:
            out.append(vs[lo])
        else:
            frac = (tf - ts[lo]) / span
            out.append(vs[lo] + (vs[hi] - vs[lo]) * frac)
    return out


def _needed_overflow_x(lx_l: float, lx_r: float, pupil_rest_mode: int) -> float:
    (lo_l, hi_l), (lo_r, hi_r) = _pupil_base_bounds(pupil_rest_mode)
    return max(0.0, lo_l - lx_l, lx_l - hi_l, lo_r - lx_r, lx_r - hi_r)


def _eval_piecewise_linear(ticks: list[int], vals: list[float], t: int) -> float:
    if not ticks:
        return 0.0
    if t <= ticks[0]:
        return float(vals[0])
    if t >= ticks[-1]:
        return float(vals[-1])
    lo, hi = 0, len(ticks) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if ticks[mid] <= t:
            lo = mid
        else:
            hi = mid
    if ticks[lo] == t:
        return float(vals[lo])
    if ticks[hi] == t:
        return float(vals[hi])
    frac = (t - ticks[lo]) / float(ticks[hi] - ticks[lo])
    return float(vals[lo]) + (float(vals[hi]) - float(vals[lo])) * frac


def curves_to_face_rig_controls(
    curve_samples: dict[str, list[float]],
    *,
    pupil_rest_mode: int = -1,
    supported_curves: set[str] | frozenset[str] | None = None,
) -> tuple[dict[str, list], float]:
    """Convert dense sampled canonical `face_*` curves into smooth `CR_MC_Face` control tracks.

    Returns `(control_values_by_name, required_overflow_x)`.
    Uses the continuous, branch-free inverse mapping (blinks -> `eye_l/r_ctrl`, wide/squint -> `eye_both_ctrl`)
    so there is never a jump across `face_eye_wide == 0`.
    """
    n = max((len(v) for v in curve_samples.values()), default=0)
    if n == 0:
        return {}, 0.0
    allow = set(FACE_CURVES) if supported_curves is None else set(supported_curves)

    def _series(cname: str) -> list[float]:
        vals = curve_samples.get(cname)
        return [float(x) for x in vals] if vals and len(vals) == n else [0.0] * n

    out: dict[str, list] = {}
    max_need_ov_x = 0.0

    if 'face_eye_wide' in allow:
        ew = _series('face_eye_wide')
        out['eye_both_ctrl'] = [
            (max(0.0, -_clamp(w, -1.5, 1.5)), max(0.0, _clamp(w, -1.5, 1.5)))
            for w in ew
        ]
    if 'face_blink_l' in allow:
        out['eye_l_ctrl'] = [-_clamp(v, 0.0, 1.0) for v in _series('face_blink_l')]
    if 'face_blink_r' in allow:
        out['eye_r_ctrl'] = [-_clamp(v, 0.0, 1.0) for v in _series('face_blink_r')]

    has_lx = ('face_look_x_l' in allow) or ('face_look_x_r' in allow)
    has_ly = 'face_look_y' in allow
    if has_lx or has_ly:
        lx_l = _series('face_look_x_l')
        lx_r = _series('face_look_x_r')
        ly = _series('face_look_y')
        gaze_vals = []
        cross_vals = []
        for a, b, yv in zip(lx_l, lx_r, ly):
            a_c = _clamp(a, -2.0, 2.0)
            b_c = _clamp(b, -2.0, 2.0)
            y_c = _clamp(yv, -1.0, 1.0)
            max_need_ov_x = max(max_need_ov_x, _needed_overflow_x(a_c, b_c, pupil_rest_mode))
            gaze_vals.append((_clamp(0.5 * (a_c + b_c), -1.0, 1.0), y_c))
            cross_vals.append(_clamp(0.5 * (a_c - b_c), -1.5, 1.5))
        out['gaze_ctrl'] = gaze_vals
        if has_lx:
            out['gaze_ctrl.Eye_Cross'] = cross_vals
    if 'face_pupil_scale' in allow:
        out['gaze_ctrl.Pupil_Scale'] = [_clamp(v, -1.5, 1.5) for v in _series('face_pupil_scale')]

    if ('face_brow_y_l' in allow) or ('face_brow_rot_l' in allow):
        by_l, br_l = _series('face_brow_y_l'), _series('face_brow_rot_l')
        out['brow_l_ctrl'] = [(_clamp(r, -1.0, 1.0), _clamp(y, -1.0, 1.0)) for r, y in zip(br_l, by_l)]
    if ('face_brow_y_r' in allow) or ('face_brow_rot_r' in allow):
        by_r, br_r = _series('face_brow_y_r'), _series('face_brow_rot_r')
        out['brow_r_ctrl'] = [(_clamp(-r, -1.0, 1.0), _clamp(y, -1.0, 1.0)) for r, y in zip(br_r, by_r)]

    for ctrl, x, y in (
        ('mouth_ctrl', 'face_mouth_x', 'face_mouth_y'),
        ('mouth_expr_ctrl', 'face_mouth_wide', 'face_mouth_open'),
    ):
        if x in allow or y in allow:
            out[ctrl] = [(_clamp(a, -1.0, 1.0), _clamp(b, -1.0, 1.0)) for a, b in zip(_series(x), _series(y))]
    for name, channel in (('face_mouth_smile', 'Mouth_Smile'), ('face_mouth_round', 'Mouth_Round')):
        if name in allow:
            out['mouth_expr_ctrl.' + channel] = [_clamp(v, *_CURVE_CLAMP[name]) for v in _series(name)]

    return out, min(1.0, max_need_ov_x)


def sparse_curves_to_face_rig_batches(
    sparse_placed: dict[str, tuple[list[int], list[float]]],
    *,
    pupil_rest_mode: int = -1,
    existing_look_x: dict[str, tuple[list[int], list[float]]] | None = None,
    span_ticks: tuple[int, int] | None = None,
) -> tuple[dict[str, tuple[list[int], list[float]]], float]:
    """Map sparse `{curve_name: (ticks, values)}` into minimal `CR_MC_Face` control/sub-channel batches.

    Writes ONLY the controls / sub-channels directly affected by `sparse_placed`, preserving unrelated
    hand-keyed controls (e.g. `apply_auto_blink` touches ONLY `eye_l_ctrl`/`eye_r_ctrl`; emotion presets
    never touch gaze or blinks unless explicitly included).

    When ONLY one horizontal eye curve (`face_look_x_l` or `face_look_x_r`) is supplied and
    `existing_look_x` provides the untouched eye's existing `(ticks, values)`, the untouched eye's
    existing keyframes inside `span_ticks` (or the edited tick range) are merged into the union so
    single-eye edits never zero out or flatten the other eye's performance.
    """
    batches: dict[str, tuple[list[int], list[float]]] = {}
    max_need_ov_x = 0.0

    if 'face_blink_l' in sparse_placed:
        ts, vs = sparse_placed['face_blink_l']
        batches['eye_l_ctrl'] = (list(ts), [-_clamp(v, 0.0, 1.0) for v in vs])
    if 'face_blink_r' in sparse_placed:
        ts, vs = sparse_placed['face_blink_r']
        batches['eye_r_ctrl'] = (list(ts), [-_clamp(v, 0.0, 1.0) for v in vs])
    if 'face_eye_wide' in sparse_placed:
        ts, vs = sparse_placed['face_eye_wide']
        clamped = [_clamp(v, -1.5, 1.5) for v in vs]
        batches['eye_both_ctrl.x'] = (list(ts), [max(0.0, -w) for w in clamped])
        batches['eye_both_ctrl.y'] = (list(ts), [max(0.0, w) for w in clamped])
    if 'face_pupil_scale' in sparse_placed:
        ts, vs = sparse_placed['face_pupil_scale']
        batches['gaze_ctrl.Pupil_Scale'] = (list(ts), [_clamp(v, -1.5, 1.5) for v in vs])

    has_l = 'face_look_x_l' in sparse_placed
    has_r = 'face_look_x_r' in sparse_placed
    if has_l or has_r:
        ts_l, vs_l = sparse_placed['face_look_x_l'] if has_l else ([], [])
        ts_r, vs_r = sparse_placed['face_look_x_r'] if has_r else ([], [])
        if has_l and has_r:
            union_ticks = sorted(set(ts_l) | set(ts_r))
        else:
            present_ts = ts_l if has_l else ts_r
            missing_key = 'face_look_x_r' if has_l else 'face_look_x_l'
            ext_ts, ext_vs = (existing_look_x or {}).get(missing_key, ([], []))
            if has_l:
                ts_r, vs_r = ext_ts, ext_vs
            else:
                ts_l, vs_l = ext_ts, ext_vs
            if span_ticks is not None:
                lo_tk, hi_tk = int(span_ticks[0]), int(span_ticks[1])
                extra = [tk for tk in ext_ts if lo_tk <= tk <= hi_tk]
            elif present_ts:
                lo_tk, hi_tk = min(present_ts), max(present_ts)
                extra = [tk for tk in ext_ts if lo_tk <= tk <= hi_tk]
            else:
                extra = list(ext_ts)
            union_ticks = sorted(set(present_ts) | set(extra))
        gx_vals, cx_vals = [], []
        for tk in union_ticks:
            a = _clamp(_eval_piecewise_linear(ts_l, vs_l, tk), -2.0, 2.0)
            b = _clamp(_eval_piecewise_linear(ts_r, vs_r, tk), -2.0, 2.0)
            max_need_ov_x = max(max_need_ov_x, _needed_overflow_x(a, b, pupil_rest_mode))
            gx_vals.append(_clamp(0.5 * (a + b), -1.0, 1.0))
            cx_vals.append(_clamp(0.5 * (a - b), -1.5, 1.5))
        batches['gaze_ctrl.x'] = (union_ticks, gx_vals)
        batches['gaze_ctrl.Eye_Cross'] = (union_ticks, cx_vals)

    if 'face_look_y' in sparse_placed:
        ts, vs = sparse_placed['face_look_y']
        batches['gaze_ctrl.y'] = (list(ts), [_clamp(v, -1.0, 1.0) for v in vs])

    for cname, selector, sign in (
        ('face_brow_rot_l', 'brow_l_ctrl.x', 1.0),
        ('face_brow_y_l', 'brow_l_ctrl.y', 1.0),
        ('face_brow_rot_r', 'brow_r_ctrl.x', -1.0),
        ('face_brow_y_r', 'brow_r_ctrl.y', 1.0),
        ('face_mouth_x', 'mouth_ctrl.x', 1.0),
        ('face_mouth_y', 'mouth_ctrl.y', 1.0),
        ('face_mouth_wide', 'mouth_expr_ctrl.x', 1.0),
        ('face_mouth_open', 'mouth_expr_ctrl.y', 1.0),
        ('face_mouth_smile', 'mouth_expr_ctrl.Mouth_Smile', 1.0),
    ):
        if cname in sparse_placed:
            ts, vs = sparse_placed[cname]
            batches[selector] = (list(ts), [_clamp(sign * float(v), -1.0, 1.0) for v in vs])

    if 'face_mouth_round' in sparse_placed:
        ts, vs = sparse_placed['face_mouth_round']
        batches['mouth_expr_ctrl.Mouth_Round'] = (list(ts), [_clamp(v, *_CURVE_CLAMP['face_mouth_round']) for v in vs])
    return batches, min(1.0, max_need_ov_x)


def _resolve_face_component(target, face_component_key: str):
    """Map `describe_actor_capabilities`'s `face_component` key back to the live `SkeletalMeshComponent`."""
    if isinstance(target, unreal.SkeletalMeshComponent):
        return target
    if not isinstance(target, unreal.Actor):
        return None
    body = (
        target.skeletal_mesh_component
        if isinstance(target, unreal.SkeletalMeshActor)
        else target.get_component_by_class(unreal.SkeletalMeshComponent)
    )
    if face_component_key == 'body':
        return body
    for comp in (target.get_components_by_class(unreal.SkeletalMeshComponent) or ()):
        if face_component_key == 'head':
            if (comp != body and comp.get_name() == 'Head'
                    and comp.get_attach_parent() == body
                    and str(comp.get_attach_socket_name()) == 'head'):
                return comp
        elif comp.get_name() == face_component_key:
            return comp
    return body


def _set_channel_default(rig, ch_name: str, value) -> None:
    """Persist an Animation Channel default without adding a timeline keyframe."""
    try:
        for ch in rig.channels(ch_name):
            raw = ch.target if hasattr(ch, 'target') else ch
            raw.set_default(value)
        rig.set(ch_name, value)
    except Exception:
        pass


def find_mounted_face_rig(sequence, comp, *, rig_class: str = FACE_RIG_CR_PATH):
    """Return a `Rig` handle if `CR_MC_Face` (or `rig_class`) is already mounted on `comp` in `sequence`, else None."""
    if unreal is None or sequence is None or comp is None:
        return None
    cr_lib = getattr(unreal, 'ControlRigSequencerLibrary', None)
    eal = getattr(unreal, 'EditorAssetLibrary', None)
    ls_lib = getattr(unreal, 'LevelSequenceEditorBlueprintLibrary', None)
    if (
        cr_lib is None or not hasattr(cr_lib, 'get_control_rigs')
        or eal is None or not hasattr(eal, 'does_asset_exist')
        or ls_lib is None or not hasattr(ls_lib, 'get_bound_objects')
    ):
        return None
    import mineprep.rig as rig_mod
    import mineprep.sequencer_tools as seq_mod

    resolve_cls = getattr(rig_mod, '_resolve_rig_class', None)
    binding_id = getattr(seq_mod, '_binding_id', None)
    if resolve_cls is None or binding_id is None:
        return None

    if isinstance(rig_class, str) and not eal.does_asset_exist(rig_class):
        return None
    cls = resolve_cls(rig_class)
    for proxy in cr_lib.get_control_rigs(sequence):
        rig_inst = proxy.control_rig
        if not rig_inst or not proxy.proxy or rig_inst.get_class() != cls:
            continue
        bound_objs = ls_lib.get_bound_objects(binding_id(proxy.proxy))
        if comp in bound_objs:
            return rig_mod.Rig(comp, rig_class, track=proxy.track)
    return None


def read_mounted_face_look_x(
    rig,
    target_ticks: list[int],
    start_tick: int,
    end_tick: int,
    *,
    pupil_rest_mode: int = -1,
    eye_bounds: dict[str, float] | None = None,
) -> dict[str, tuple[list[int], list[float]]]:
    """Reconstruct existing `(face_look_x_l, face_look_x_r)` curves on a mounted `CR_MC_Face` over `[start_tick, end_tick]`."""
    if unreal is None or rig is None:
        return {}
    tick_unit = unreal.MovieSceneTimeUnit.TICK_RESOLUTION
    lo_tk, hi_tk = int(start_tick), max(int(start_tick), int(end_tick))
    sample_ticks = set(int(t) for t in target_ticks)
    for ch_name in ('gaze_ctrl.x', 'gaze_ctrl.Eye_Cross'):
        try:
            for ch in rig.channels(ch_name):
                raw = ch.target if hasattr(ch, 'target') else ch
                for key in (raw.get_keys() or ()):
                    tk = int(key.get_time(tick_unit).frame_number.value)
                    if lo_tk <= tk <= hi_tk:
                        sample_ticks.add(tk)
        except Exception:
            pass
    if not sample_ticks:
        sample_ticks.add(lo_tk)
    ordered = sorted(sample_ticks)

    def _safe_resolve(alias: str) -> str | None:
        try:
            return rig._resolve_name(alias)
        except Exception:
            return None

    eb = dict(eye_bounds) if eye_bounds is not None else dict(DEFAULT_EYE_BOUNDS)
    if eye_bounds is None:
        for ch_name, key in (
            ('face_panel_ctrl.Eye_Margin_In', 'margin_in'),
            ('face_panel_ctrl.Eye_Margin_Out', 'margin_out'),
            ('face_panel_ctrl.Pupil_Scale_Shift', 'scale_shift'),
        ):
            full = _safe_resolve(ch_name)
            if full:
                try:
                    eb[key] = float(rig._read(full, unreal.FrameNumber(ordered[0]), tick_unit))
                except Exception:
                    pass

    gaze_full = _safe_resolve('gaze_ctrl')
    cx_full = _safe_resolve('gaze_ctrl.Eye_Cross')
    ov_full = _safe_resolve('gaze_ctrl.Eye_Overflow_X')
    ps_full = _safe_resolve('gaze_ctrl.Pupil_Scale')

    l_vals: list[float] = []
    r_vals: list[float] = []
    for tk in ordered:
        fn = unreal.FrameNumber(tk)
        try:
            gx = float(rig._read(gaze_full, fn, tick_unit).x) if gaze_full else 0.0
        except Exception:
            gx = 0.0
        try:
            cx = float(rig._read(cx_full, fn, tick_unit)) if cx_full else 0.0
        except Exception:
            cx = 0.0
        try:
            ov = float(rig._read(ov_full, fn, tick_unit)) if ov_full else _DEFAULT_OVERFLOW_X
        except Exception:
            ov = _DEFAULT_OVERFLOW_X
        try:
            ps = float(rig._read(ps_full, fn, tick_unit)) if ps_full else 0.0
        except Exception:
            ps = 0.0
        lx_l, lx_r = _forward_clamp_look_x(gx, cx, pupil_rest_mode, ov, ps, eb)
        l_vals.append(lx_l)
        r_vals.append(lx_r)
    return {
        'face_look_x_l': (ordered, l_vals),
        'face_look_x_r': (ordered, r_vals),
    }


def add_face_rig(
    target,
    *,
    rig_class: str = FACE_RIG_CR_PATH,
    layered: bool = False,
    priority: int | None = None,
    auto_visibility: bool = True,
):
    """Validate facial capabilities and attach `CR_MC_Face` to an Actor or SkeletalMeshComponent.

    Designed for both Blueprint buttons (`mineprep.add_face_rig(this)`) and Python scripting:
    - Accepts an entire mob `Actor` (auto-picks `Head` on split-head mobs or the body SKM on unified mobs)
      or a specific `SkeletalMeshComponent`.
    - Inspects `Mineprep.Face*` asset metadata first, falling back to MorphTarget / material / Skeleton scanning.
    - Emits a clean `mineprep.warn(...)` and returns `None` if no Level Sequence is open or the target does
      not support standard `face_*` facial curves.
    - Defaults to `layered=False` (absolute WYSIWYG facial controls, zero additive offset/double-counting,
      while leaving all skeletal/FK body bones untouched!) and assigns a lower `priority` number than
      existing rigs on the same component (in UE 5.8 `ControlRigLayerInstanceProxy`, smaller priority
      evaluates later / on top of larger priority, e.g. `99` over UE's default `100`).
    - Auto-configures `Pupil_Rest_Mode` (`-1` inner / `0` center / `+1` outer) and auto-hides unsupported
      brow/mouth controls on freshly attached tracks.
    """
    if unreal is None:
        raise RuntimeError('add_face_rig requires Unreal Editor')
    from mineprep.rig import Rig, _resolve_rig_class
    from mineprep.sequencer_tools import _binding_id, _unwrap_target

    obj = _unwrap_target(target)
    if obj is None or not isinstance(obj, (unreal.Actor, unreal.SkeletalMeshComponent)):
        _warn_face('添加表情绑定失败：target 须为骨骼生物 Actor 或 SkeletalMeshComponent。')
        return None

    label = obj.get_actor_label() if isinstance(obj, unreal.Actor) else obj.get_name()
    sequence = unreal.LevelSequenceEditorBlueprintLibrary.get_current_level_sequence()
    if sequence is None:
        _warn_face(f'无法为 {label} 添加表情绑定：当前未打开 Level Sequence，请先在 Sequencer 中打开序列。')
        return None

    caps = describe_actor_capabilities(obj)
    if not caps['has_face_component']:
        _warn_face(f'{label} 当前不支持表情绑定（未检测到 2D/3D 表情元数据、表情 MorphTarget 或表情材质参数）。')
        return None

    curves = set(caps['curves'])
    if not (curves & _FACE_CURVE_SET):
        _warn_face(f'{label} 未检测到标准 face_* 表情曲线，无法挂载表情绑定。')
        return None

    comp = _resolve_face_component(obj, caps['face_component'])
    if comp is None:
        _warn_face(f'{label} 找不到可挂载表情绑定的骨骼网格体组件（{caps["face_component"]}）。')
        return None

    if rig_class == FACE_RIG_CR_PATH:
        load_control_rig(FACE_RIG_CR_PATH)
        if caps['face_mode'] == '2d':
            names = curves.intersection(('face_mouth_y', 'face_mouth_round'))
            if names:
                skeleton = comp.skeletal_mesh_asset.skeleton
                # A shared Skeleton may already drive 3D morphs on another mesh.
                setup_face_skeleton(skeleton, names, preserve_existing=True)
                for name in names:
                    if not skeleton.get_curve_meta_data_material(name):
                        skeleton.modify()
                        skeleton.set_curve_meta_data_material(name, True)

    cls = _resolve_rig_class(rig_class)
    cr_lib = unreal.ControlRigSequencerLibrary
    existing_same_comp = []
    already_attached = False
    for proxy in cr_lib.get_control_rigs(sequence):
        rig_inst = proxy.control_rig
        if not rig_inst or not proxy.proxy:
            continue
        bound_objs = unreal.LevelSequenceEditorBlueprintLibrary.get_bound_objects(_binding_id(proxy.proxy))
        if comp not in bound_objs:
            continue
        if rig_inst.get_class() == cls:
            already_attached = True
        else:
            existing_same_comp.append(proxy.track)

    rig = Rig(comp, rig_class, layered=layered)

    if priority is not None:
        rig.priority = int(priority)
    elif not already_attached:
        # In UE 5.8 ControlRigLayerInstanceProxy::SortControlRigNodes, smaller PriorityOrder evaluates LAST (on top).
        other_min = min((int(cr_lib.get_control_rig_priority_order(t)) for t in existing_same_comp), default=100)
        rig.priority = min(99, other_min - 1)

    if not already_attached and rig_class == FACE_RIG_CR_PATH:
        if caps['face_mode'] == '3d' and 'face_mouth_round' in curves:
            _set_channel_default(rig, 'mouth_expr_ctrl.Mouth_Round', 1.0)
        pupil_mode = int(caps.get('pupil_rest_mode', -1))
        eye_bounds = caps.get('eye_bounds') or DEFAULT_EYE_BOUNDS
        _set_channel_default(rig, 'face_panel_ctrl.Pupil_Rest_Mode', pupil_mode)
        _set_channel_default(rig, 'face_panel_ctrl.Eye_Margin_In', float(eye_bounds.get('margin_in', DEFAULT_EYE_BOUNDS['margin_in'])))
        _set_channel_default(rig, 'face_panel_ctrl.Eye_Margin_Out', float(eye_bounds.get('margin_out', DEFAULT_EYE_BOUNDS['margin_out'])))
        _set_channel_default(rig, 'face_panel_ctrl.Pupil_Scale_Shift', float(eye_bounds.get('scale_shift', DEFAULT_EYE_BOUNDS['scale_shift'])))
        _set_channel_default(rig, 'gaze_ctrl.Eye_Overflow_X', _DEFAULT_OVERFLOW_X)
        _set_channel_default(rig, 'gaze_ctrl.Eye_Overflow_Y', _DEFAULT_OVERFLOW_Y)
        if auto_visibility:
            has_brows = any(c.startswith('face_brow_') for c in curves)
            has_mouth = any(c.startswith('face_mouth_') for c in curves)
            _set_channel_default(rig, 'face_panel_ctrl.Show_Brows', has_brows)
            _set_channel_default(rig, 'face_panel_ctrl.Show_Mouth', has_mouth)

    return rig


def _sample_underlying_face_curves(
    sequence,
    comp,
    ordered_curves: tuple[str, ...],
    first: int,
    last: int,
    step: int,
    existing_rig=None,
) -> tuple[list[int], dict[str, list[float]]]:
    """Synchronously evaluate underlying `face_*` curves over `[first, last]` via SequencerTools.

    Uses the exact same native C++ Sequencer evaluation pipeline as `BakeToControlRig` (handling
    SkeletalAnimationTrack crossfades, play rates, FKControlRig curves, and 2D/3D drivers with zero
    1-frame staleness), while NEVER disabling the component's body animation tracks.
    """
    import uuid
    from mineprep import sequencer_tools as mcseq
    from mineprep.utils import world

    skel = comp.get_skeletal_mesh_asset().skeleton
    binding = mcseq._ensure_binding(sequence, comp)
    orig_start = int(sequence.get_playback_start())
    orig_end = int(sequence.get_playback_end())
    bounds_changed = (first, last) != (orig_start, orig_end)

    saved_section_states: list[tuple[object, bool]] = []
    temp_name = f'_MineprepFaceBakeTmp_{uuid.uuid4().hex[:8]}'
    temp_anim = mcseq._create_anim_sequence('/Game/Temp/' + temp_name, skel, rate=sequence.get_display_rate())
    if temp_anim is None:
        raise RuntimeError('无法创建临时 AnimSequence 用于采样表情曲线')

    try:
        if existing_rig is not None:
            for sec in existing_rig.sections():
                saved_section_states.append((sec, bool(sec.is_active())))
                if sec.is_active():
                    sec.set_is_active(False)
        if bounds_changed:
            if first >= sequence.get_playback_end():
                sequence.set_playback_end(last)
                sequence.set_playback_start(first)
            else:
                sequence.set_playback_start(first)
                sequence.set_playback_end(last)
            mcseq._refresh_sequencer()

        opts = unreal.AnimSeqExportOption()
        opts.export_transforms = False
        opts.export_morph_targets = True
        opts.export_attribute_curves = True
        opts.export_material_curves = True
        opts.record_in_world_space = False

        ok = unreal.SequencerTools.export_anim_sequence(world(), sequence, temp_anim, opts, binding, False)
        if not ok:
            raise RuntimeError('Sequencer 底层表情曲线采样失败')

        disp = sequence.get_display_rate()
        fps = float(disp.numerator) / float(max(1, disp.denominator))
        frame_dt = 1.0 / fps
        total_keys = max(1, int(unreal.AnimationLibrary.get_num_keys(temp_anim) or 0))
        rec_dt = frame_dt
        try:
            dm = temp_anim.get_editor_property('data_model')
            if dm is not None:
                fr_rate = dm.get_frame_rate()
                if fr_rate.numerator > 0 and fr_rate.denominator > 0:
                    rec_dt = float(fr_rate.denominator) / float(fr_rate.numerator)
        except Exception:
            pass
        if abs(rec_dt - frame_dt) <= 1e-6:
            n_disp = total_keys
        else:
            max_t = max(0.0, (total_keys - 1) * rec_dt)
            n_disp = max(1, int(round(max_t / frame_dt)) + 1)

        indices = list(range(0, n_disp, step))
        if indices[-1] != n_disp - 1:
            indices.append(n_disp - 1)
        frames = [first + i for i in indices]
        target_times = [i * frame_dt for i in indices]
        sample_dt = max(frame_dt, rec_dt)

        samples: dict[str, list[float]] = {}
        for cname in ordered_curves:
            if unreal.AnimationLibrary.does_curve_exist(temp_anim, cname, unreal.RawCurveTrackTypes.RCT_FLOAT):
                raw_times, raw_vals = unreal.AnimationLibrary.get_float_keys(temp_anim, cname)
                samples[cname] = _sample_recorded_float_curve(raw_times, raw_vals, target_times, sample_dt)
            else:
                samples[cname] = [0.0] * len(indices)
        return frames, samples
    finally:
        if bounds_changed:
            if orig_start >= sequence.get_playback_end():
                sequence.set_playback_end(orig_end)
                sequence.set_playback_start(orig_start)
            else:
                sequence.set_playback_start(orig_start)
                sequence.set_playback_end(orig_end)
        for sec, was_active in saved_section_states:
            if bool(sec.is_active()) != was_active:
                sec.set_is_active(was_active)
        unreal.EditorAssetLibrary.delete_loaded_asset(temp_anim)
        mcseq._refresh_sequencer()


def bake_face_to_rig(
    target,
    *,
    start=None,
    end=None,
    step: int = 1,
    rig_class: str = FACE_RIG_CR_PATH,
    layered: bool = False,
    priority: int | None = None,
    interp: str = 'linear',
):
    """Bake underlying `face_*` curves into `CR_MC_Face` WITHOUT disabling the body's animation tracks.

    Unlike UE's `BakeToControlRig` (which calls `DisableTrack` on the component's `SkeletalAnimationTrack`
    and therefore freezes body motion on unified mobs such as Horse/Wolf/Pig), this function samples the
    live underlying facial curves across `[start, end]`, converts them cleanly via the continuous inverse
    mapping, and writes them onto `CR_MC_Face` (`layered=False` so baked keys override cleanly without
    additive double-counting) while leaving all skeletal/FK body animation active.
    """
    if unreal is None:
        raise RuntimeError('bake_face_to_rig requires Unreal Editor')
    from mineprep import sequencer_tools as mcseq
    from mineprep.sequencer_tools import _resolve_frame, _unwrap_target

    step = int(step)
    if step < 1:
        raise ValueError('step 须为 >= 1 的整数帧步长')

    obj = _unwrap_target(target)
    if obj is None or not isinstance(obj, (unreal.Actor, unreal.SkeletalMeshComponent)):
        _warn_face('烘焙表情到控制绑定失败：target 须为骨骼生物 Actor 或 SkeletalMeshComponent。')
        return None

    label = obj.get_actor_label() if isinstance(obj, unreal.Actor) else obj.get_name()
    seq_lib = unreal.LevelSequenceEditorBlueprintLibrary
    sequence = seq_lib.get_current_level_sequence()
    if sequence is None:
        _warn_face(f'无法为 {label} 烘焙表情绑定：当前未打开 Level Sequence，请先在 Sequencer 中打开序列。')
        return None

    caps = describe_actor_capabilities(obj)
    if not caps['has_face_component']:
        _warn_face(f'{label} 当前不支持表情绑定（未检测到 2D/3D 表情能力）。')
        return None
    supported = set(caps['curves']) & _FACE_CURVE_SET
    if not supported:
        _warn_face(f'{label} 未检测到标准 face_* 表情曲线，无法烘焙表情绑定。')
        return None

    comp = _resolve_face_component(obj, caps['face_component'])
    if comp is None:
        _warn_face(f'{label} 找不到可挂载表情绑定的骨骼网格体组件（{caps["face_component"]}）。')
        return None

    first = int(sequence.get_playback_start()) if start is None else _resolve_frame(start, sequence)
    last = int(sequence.get_playback_end()) if end is None else _resolve_frame(end, sequence)
    if last <= first:
        raise ValueError('烘焙结束帧必须晚于起始帧')

    existing_rig = find_mounted_face_rig(sequence, comp, rig_class=rig_class)
    ordered_curves = tuple(c for c in FACE_CURVES if c in supported)
    frames, samples = _sample_underlying_face_curves(
        sequence, comp, ordered_curves, first, last, step, existing_rig=existing_rig,
    )

    pupil_mode = int(caps.get('pupil_rest_mode', -1))
    eye_bounds = caps.get('eye_bounds') or DEFAULT_EYE_BOUNDS
    ctrl_series, need_ov_x = curves_to_face_rig_controls(
        samples, pupil_rest_mode=pupil_mode, supported_curves=supported,
    )

    rig = add_face_rig(obj, rig_class=rig_class, layered=layered, priority=priority)
    if rig is None:
        return None

    if rig_class == FACE_RIG_CR_PATH:
        _set_channel_default(rig, 'face_panel_ctrl.Pupil_Rest_Mode', pupil_mode)
        _set_channel_default(rig, 'face_panel_ctrl.Eye_Margin_In', float(eye_bounds.get('margin_in', DEFAULT_EYE_BOUNDS['margin_in'])))
        _set_channel_default(rig, 'face_panel_ctrl.Eye_Margin_Out', float(eye_bounds.get('margin_out', DEFAULT_EYE_BOUNDS['margin_out'])))
        _set_channel_default(rig, 'face_panel_ctrl.Pupil_Scale_Shift', float(eye_bounds.get('scale_shift', DEFAULT_EYE_BOUNDS['scale_shift'])))
        if need_ov_x > _DEFAULT_OVERFLOW_X + 1e-4:
            _set_channel_default(rig, 'gaze_ctrl.Eye_Overflow_X', round(min(1.0, need_ov_x), 4))

    if ctrl_series:
        ticks = [rig._time_tick(f) for f in frames]
        batches = {name: (ticks, vals) for name, vals in ctrl_series.items()}
        span_end = rig._key_tick(unreal.FrameNumber(last + 1))
        rig._key_batches(
            batches,
            interp,
            replace_span=slice(ticks[0], span_end),
            time_unit=unreal.MovieSceneTimeUnit.TICK_RESOLUTION,
        )

    mcseq._refresh_sequencer()
    return rig
