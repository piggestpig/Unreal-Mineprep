from __future__ import annotations

import unreal

from ...mob.face.protocol import (
    DEFAULT_EYE_BOUNDS,
    FACE_CURVES,
    FACE_RIG_CR_PATH,
    FACE_RIG_VERSION,
    FACE_RIG_VERSION_TAG,
)
from ...mob.face.face_rig import (
    _CURVE_CLAMP,
    _DEFAULT_OVERFLOW_X,
    _DEFAULT_OVERFLOW_Y,
)
from ...mob.face.materials import _warn_face


# Static Imported anchor chain so UE's SetBoneInitialTransformsFromRefSkeleton & PoseAdapter
# automatically snap `face_panel_root` onto the bound mesh's live head across all MC skeletons:
# - split-head (`head`)
# - unified biped & standard quadrupeds (`root -> pelvis -> body -> head`)
# - horse / horse_baby (`root -> pelvis -> body -> head_parts -> head`)
# - wolf (`root -> pelvis -> body -> head -> real_head`)
# - bee / ghast (`root -> pelvis -> body`)
# - custom rigs with an optional `neck` bone (`... -> body -> neck -> ... -> head`)
# Any bone absent from a target mesh stays at Identity local transform, forwarding its parent's live pose.
_HEAD_ANCHOR_CHAIN = ('root', 'pelvis', 'body', 'upper_body', 'neck', 'head_parts', 'head', 'real_head')


def _quat_str(pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> str:
    q = unreal.Rotator(pitch=pitch, yaw=yaw, roll=roll).quaternion()
    return f'(X={q.x:.6f},Y={q.y:.6f},Z={q.z:.6f},W={q.w:.6f})'


def _tf_str(loc=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)) -> str:
    q = _quat_str(pitch=rot[0], yaw=rot[1], roll=rot[2])
    return (
        f'(Rotation={q},'
        f'Translation=(X={loc[0]:.4f},Y={loc[1]:.4f},Z={loc[2]:.4f}),'
        f'Scale3D=(X={scale[0]:.4f},Y={scale[1]:.4f},Z={scale[2]:.4f}))'
    )


def _key_str(elem_type: str, name: str) -> str:
    return f'(Type={elem_type},Name="{name}")'


def _color_str(r: float, g: float, b: float, a: float = 1.0) -> str:
    return f'(R={r:.4f},G={g:.4f},B={b:.4f},A={a:.4f})'


class _RigBuilder:
    """Thin RigVM graph builder keeping node placement and pin wiring concise."""

    def __init__(self, ctrl):
        self.ctrl = ctrl
        self.v2 = unreal.Vector2D

    def unit(self, struct_path: str, x: float, y: float, name: str = ''):
        return self.ctrl.add_unit_node_from_struct_path(
            struct_path, 'Execute', self.v2(x, y), name, setup_undo_redo=False,
        )

    def set_pin(self, node, pin: str, value: str) -> None:
        self.ctrl.set_pin_default_value(f'{node.get_name()}.{pin}', str(value), True, setup_undo_redo=False)

    def link(self, src_node, src_pin: str, dst_node, dst_pin: str) -> None:
        self.ctrl.add_link(f'{src_node.get_name()}.{src_pin}', f'{dst_node.get_name()}.{dst_pin}', setup_undo_redo=False)

    @staticmethod
    def exec_pin_name(node) -> str:
        for candidate in ('ExecutePin', 'ExecuteContext'):
            if node.find_pin(candidate) is not None:
                return candidate
        raise RuntimeError(f'Node {node.get_name()} has no execute pin')

    def chain(self, prev_node, next_node, *, prev_pin: str | None = None) -> object:
        p_out = prev_pin or self.exec_pin_name(prev_node)
        p_in = self.exec_pin_name(next_node)
        self.link(prev_node, p_out, next_node, p_in)
        return next_node

    def add_null(self, parent_key: str, null_name: str, loc, rot, scale, x: float, y: float, node_name: str):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddNull', x, y, node_name)
        self.set_pin(n, 'Parent', parent_key)
        self.set_pin(n, 'Name', null_name)
        self.set_pin(n, 'Transform', _tf_str(loc, rot, scale))
        self.set_pin(n, 'Space', 'LocalSpace')
        return n

    def add_float_ctrl(self, parent_key: str, ctrl_name: str, *, min_v: float, max_v: float,
                       shape: str, color: tuple[float, float, float], shape_scale: tuple[float, float, float],
                       shape_rot: tuple[float, float, float] = (90.0, 0.0, 0.0),
                       primary_axis: str = 'Z', x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddControlFloat', x, y, f'Add_{ctrl_name}')
        self.set_pin(n, 'Parent', parent_key)
        self.set_pin(n, 'Name', ctrl_name)
        self.set_pin(n, 'OffsetTransform', _tf_str())
        self.set_pin(n, 'OffsetSpace', 'LocalSpace')
        self.set_pin(n, 'InitialValue', '0.0')
        shape_tf = _tf_str((0.0, 0.0, 0.0), shape_rot, shape_scale)
        settings = (
            f'(PrimaryAxis={primary_axis},bIsScale=False,'
            f'Limits=(Limit=(bMinimum=True,bMaximum=True),MinValue={min_v:.4f},MaxValue={max_v:.4f},bDrawLimits=True),'
            f'Shape=(bVisible=True,Name="{shape}",Color={_color_str(*color)},Transform={shape_tf}),'
            f'Proxy=(bIsProxy=False,ShapeVisibility=UserDefined),'
            f'bSelectable=True)'
        )
        self.set_pin(n, 'Settings', settings)
        return n

    def add_v2_ctrl(self, parent_key: str, ctrl_name: str, *, min_xy: tuple[float, float], max_xy: tuple[float, float],
                    shape: str, color: tuple[float, float, float], shape_scale: tuple[float, float, float],
                    shape_rot: tuple[float, float, float] = (90.0, 0.0, 0.0),
                    display_name: str = '', x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddControlVector2D', x, y, f'Add_{ctrl_name}')
        self.set_pin(n, 'Parent', parent_key)
        self.set_pin(n, 'Name', ctrl_name)
        self.set_pin(n, 'OffsetTransform', _tf_str())
        self.set_pin(n, 'OffsetSpace', 'LocalSpace')
        self.set_pin(n, 'InitialValue', '(X=0.0,Y=0.0)')
        shape_tf = _tf_str((0.0, 0.0, 0.0), shape_rot, shape_scale)
        disp_part = f'DisplayName="{display_name}",' if display_name else ''
        settings = (
            f'(PrimaryAxis=X,'
            f'Limits=(LimitX=(bMinimum=True,bMaximum=True),LimitY=(bMinimum=True,bMaximum=True),'
            f'MinValue=(X={min_xy[0]:.4f},Y={min_xy[1]:.4f}),MaxValue=(X={max_xy[0]:.4f},Y={max_xy[1]:.4f}),bDrawLimits=True),'
            f'Shape=(bVisible=True,Name="{shape}",Color={_color_str(*color)},Transform={shape_tf}),'
            f'Proxy=(bIsProxy=False,ShapeVisibility=UserDefined),'
            f'{disp_part}'
            f'bSelectable=True)'
        )
        self.set_pin(n, 'Settings', settings)
        return n

    def add_float_channel(self, parent_ctrl: str, ch_name: str, *, initial: float, min_v: float, max_v: float,
                          x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddAnimationChannelFloat', x, y, f'AddCh_{ch_name}')
        self.set_pin(n, 'Parent', _key_str('Control', parent_ctrl))
        self.set_pin(n, 'Name', ch_name)
        self.set_pin(n, 'InitialValue', f'{initial:.4f}')
        self.set_pin(n, 'MinimumValue', f'{min_v:.4f}')
        self.set_pin(n, 'MaximumValue', f'{max_v:.4f}')
        self.set_pin(n, 'LimitsEnabled', '(Enabled=(bMinimum=True,bMaximum=True))')
        return n

    def add_int_channel(self, parent_ctrl: str, ch_name: str, *, initial: int, min_v: int, max_v: int,
                        x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddAnimationChannelInteger', x, y, f'AddCh_{ch_name}')
        self.set_pin(n, 'Parent', _key_str('Control', parent_ctrl))
        self.set_pin(n, 'Name', ch_name)
        self.set_pin(n, 'InitialValue', str(int(initial)))
        self.set_pin(n, 'MinimumValue', str(int(min_v)))
        self.set_pin(n, 'MaximumValue', str(int(max_v)))
        self.set_pin(n, 'LimitsEnabled', '(Enabled=(bMinimum=True,bMaximum=True))')
        return n

    def add_bool_channel(self, parent_ctrl: str, ch_name: str, *, initial: bool, x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_HierarchyAddAnimationChannelBool', x, y, f'AddCh_{ch_name}')
        self.set_pin(n, 'Parent', _key_str('Control', parent_ctrl))
        self.set_pin(n, 'Name', ch_name)
        self.set_pin(n, 'InitialValue', 'True' if initial else 'False')
        return n

    def set_vis(self, ctrl_name: str, cond_node, cond_pin: str, x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_SetControlVisibility', x, y, f'Vis_{ctrl_name}')
        self.set_pin(n, 'Item', _key_str('Control', ctrl_name))
        self.link(cond_node, cond_pin, n, 'bVisible')
        return n

    # --- Math & read helpers ---

    def get_b(self, ctrl_name: str, x: float, y: float, tag: str = ''):
        n = self.unit('/Script/ControlRig.RigUnit_GetControlBool', x, y, f'GetB_{tag or ctrl_name}')
        self.set_pin(n, 'Control', ctrl_name)
        return n, 'BoolValue'

    def get_i(self, ctrl_name: str, x: float, y: float, tag: str = ''):
        n = self.unit('/Script/ControlRig.RigUnit_GetControlInteger', x, y, f'GetI_{tag or ctrl_name}')
        self.set_pin(n, 'Control', ctrl_name)
        return n, 'IntegerValue'

    def get_f(self, ctrl_name: str, x: float, y: float, tag: str = ''):
        n = self.unit('/Script/ControlRig.RigUnit_GetControlFloat', x, y, f'GetF_{tag or ctrl_name}')
        self.set_pin(n, 'Control', ctrl_name)
        return n, 'FloatValue'

    def get_v2(self, ctrl_name: str, x: float, y: float, tag: str = ''):
        n = self.unit('/Script/ControlRig.RigUnit_GetControlVector2D', x, y, f'GetV2_{tag or ctrl_name}')
        self.set_pin(n, 'Control', ctrl_name)
        return n

    def get_curve(self, curve_name: str, x: float, y: float):
        n = self.unit('/Script/ControlRig.RigUnit_GetCurveValue', x, y, f'GetC_{curve_name}')
        self.set_pin(n, 'Curve', curve_name)
        return n, 'Value'

    def i_op(self, op: str, a, b, x: float, y: float, name: str = ''):
        n = self.unit(f'/Script/RigVM.RigVMFunction_MathInt{op}', x, y, name)
        if isinstance(a, tuple):
            self.link(a[0], a[1], n, 'A')
        else:
            self.set_pin(n, 'A', str(int(a)))
        if isinstance(b, tuple):
            self.link(b[0], b[1], n, 'B')
        else:
            self.set_pin(n, 'B', str(int(b)))
        return n, 'Result'

    def f_op(self, op: str, a, b, x: float, y: float, name: str = ''):
        n = self.unit(f'/Script/RigVM.RigVMFunction_MathFloat{op}', x, y, name)
        if isinstance(a, tuple):
            self.link(a[0], a[1], n, 'A')
        else:
            self.set_pin(n, 'A', f'{a:.6f}')
        if isinstance(b, tuple):
            self.link(b[0], b[1], n, 'B')
        else:
            self.set_pin(n, 'B', f'{b:.6f}')
        return n, 'Result'

    def f_neg(self, val, x: float, y: float, name: str = ''):
        n = self.unit('/Script/RigVM.RigVMFunction_MathFloatNegate', x, y, name)
        self.link(val[0], val[1], n, 'Value')
        return n, 'Result'

    def f_clamp(self, val, lo, hi, x: float, y: float, name: str = ''):
        n = self.unit('/Script/RigVM.RigVMFunction_MathFloatClamp', x, y, name)
        self.link(val[0], val[1], n, 'Value')
        if isinstance(lo, tuple):
            self.link(lo[0], lo[1], n, 'Minimum')
        else:
            self.set_pin(n, 'Minimum', f'{lo:.6f}')
        if isinstance(hi, tuple):
            self.link(hi[0], hi[1], n, 'Maximum')
        else:
            self.set_pin(n, 'Maximum', f'{hi:.6f}')
        return n, 'Result'

    def f_select(self, cond, if_true, if_false, x: float, y: float, name: str = ''):
        n = self.unit('/Script/RigVM.RigVMFunction_MathFloatSelectBool', x, y, name)
        self.link(cond[0], cond[1], n, 'Condition')
        if isinstance(if_true, tuple):
            self.link(if_true[0], if_true[1], n, 'IfTrue')
        else:
            self.set_pin(n, 'IfTrue', f'{if_true:.6f}')
        if isinstance(if_false, tuple):
            self.link(if_false[0], if_false[1], n, 'IfFalse')
        else:
            self.set_pin(n, 'IfFalse', f'{if_false:.6f}')
        return n, 'Result'


def _build_construction_event(b: _RigBuilder) -> None:
    """Spawn pure-W floating viewport controls parented to the cross-species anchor chain."""
    y0 = -1200.0
    prep = b.unit('/Script/ControlRig.RigUnit_PrepareForExecution', 0, y0, 'ConstructionEvent')

    # 1) Anchor face_panel_root on the tail of `_HEAD_ANCHOR_CHAIN` (`real_head`).
    # Any intermediate or tail bone absent on a target mesh stays at Identity local transform,
    # so `real_head` automatically tracks `head` (Steve/split), `head_parts -> head` (Horse),
    # `head -> real_head` (Wolf), or `body` (Bee/Ghast).
    cur = b.chain(prep, b.add_null(
        _key_str('Bone', _HEAD_ANCHOR_CHAIN[-1]), 'face_panel_root',
        (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0),
        340, y0, 'Add_face_panel_root',
    ))

    # 2) Master panel transform control above the head (Z = +68 clears Steve 50cm and Villager 62.5cm).
    panel_z = 68.0
    panel_ctrl = b.unit('/Script/ControlRig.RigUnit_HierarchyAddControlTransform', 700, y0, 'Add_face_panel_ctrl')
    b.set_pin(panel_ctrl, 'Parent', _key_str('Null', 'face_panel_root'))
    b.set_pin(panel_ctrl, 'Name', 'face_panel_ctrl')
    b.set_pin(panel_ctrl, 'OffsetTransform', _tf_str((0.0, 0.0, panel_z)))
    b.set_pin(panel_ctrl, 'OffsetSpace', 'LocalSpace')
    b.set_pin(panel_ctrl, 'InitialValue', _tf_str())
    panel_shape_tf = _tf_str((0.0, 0.0, 0.0), (90.0, 0.0, 0.0), (0.95, 0.95, 0.95))
    b.set_pin(
        panel_ctrl, 'Settings',
        f'(InitialSpace=LocalSpace,'
        f'Shape=(bVisible=True,Name="Hexagon_Solid",Color={_color_str(0.55, 0.25, 1.0)},Transform={panel_shape_tf}),'
        f'Proxy=(bIsProxy=False,ShapeVisibility=UserDefined),'
        f'bSelectable=True)',
    )
    cur = b.chain(cur, panel_ctrl)
    cur = b.chain(cur, b.add_bool_channel('face_panel_ctrl', 'Show_Brows', initial=True, x=1060, y=y0))
    cur = b.chain(cur, b.add_bool_channel('face_panel_ctrl', 'Show_Mouth', initial=True, x=1380, y=y0))
    cur = b.chain(cur, b.add_int_channel(
        'face_panel_ctrl', 'Pupil_Rest_Mode', initial=-1, min_v=-1, max_v=1, x=1700, y=y0,
    ))
    cur = b.chain(cur, b.add_float_channel(
        'face_panel_ctrl', 'Eye_Margin_In', initial=DEFAULT_EYE_BOUNDS['margin_in'], min_v=0.0, max_v=10.0, x=2020, y=y0,
    ))
    cur = b.chain(cur, b.add_float_channel(
        'face_panel_ctrl', 'Eye_Margin_Out', initial=DEFAULT_EYE_BOUNDS['margin_out'], min_v=0.0, max_v=10.0, x=2340, y=y0,
    ))
    cur = b.chain(cur, b.add_float_channel(
        'face_panel_ctrl', 'Pupil_Scale_Shift', initial=DEFAULT_EYE_BOUNDS['scale_shift'], min_v=0.0, max_v=3.0, x=2660, y=y0,
    ))

    # 3) Floating W-only slider & 2D joystick controls around the head perimeter (X = +27 cm).
    panel_key = _key_str('Control', 'face_panel_ctrl')
    face_x = 27.0
    x_pos = 3000.0

    # --- Unified Both-Eye 2D Control (Up = Wide, Down = Blink, Left/Outward +X = Squint) ---
    # Slot Yaw=0 maps Vector2D +X to Head +Y (Viewer Left, outward away from eye_r_ctrl) and +Y to Head +Z (Up).
    cur = b.chain(cur, b.add_null(
        panel_key, 'eye_both_ctrl_slot', (face_x, 53.0, 28.0 - panel_z), (0.0, 0.0, 0.0), (7.0, 7.0, 7.0),
        x_pos, y0, 'Add_eye_both_ctrl_slot',
    ))
    x_pos += 320.0
    cur = b.chain(cur, b.add_v2_ctrl(
        _key_str('Null', 'eye_both_ctrl_slot'), 'eye_both_ctrl',
        min_xy=(0.0, -1.0), max_xy=(1.5, 1.5),
        shape='Diamond_Solid', color=(1.0, 0.85, 0.12), shape_scale=(0.075, 0.075, 0.075),
        shape_rot=(0.0, 0.0, 0.0), x=x_pos, y=y0,
    ))
    x_pos += 340.0

    # --- Individual Eye Blink/Wink Sliders (Down-only [-1, 0], never widens the other eye) ---
    for cname, y_off in (('eye_r_ctrl', 41.0), ('eye_l_ctrl', -41.0)):
        slot = f'{cname}_slot'
        cur = b.chain(cur, b.add_null(
            panel_key, slot, (face_x, y_off, 28.0 - panel_z), (0.0, 0.0, 0.0), (7.0, 7.0, 7.0),
            x_pos, y0, f'Add_{slot}',
        ))
        x_pos += 320.0
        cur = b.chain(cur, b.add_float_ctrl(
            _key_str('Null', slot), cname, min_v=-1.0, max_v=0.0,
            shape='Circle_Solid', color=(0.15, 0.85, 1.0), shape_scale=(0.075, 0.075, 0.075),
            primary_axis='Z', x=x_pos, y=y0,
        ))
        x_pos += 340.0

    # --- 2D Joysticks (Yaw=180 aligns PrimaryAxis=X Vector2D so +X = Viewer Right [-Y], +Y = Up [+Z]) ---
    v2_specs = (
        ('gaze_ctrl',       (face_x,  48.0,  9.0 - panel_z), 6.0, (-1.0, -1.0), (1.0, 1.0), 'Arrow4_Solid',        (1.0, 0.90, 0.15), (0.12, 0.12, 0.12), ''),
        ('brow_r_ctrl',     (face_x,  46.0, 45.0 - panel_z), 5.5, (-1.0, -1.0), (1.0, 1.0), 'RoundedSquare_Solid', (0.20, 0.95, 0.35), (0.07, 0.11, 0.09), ''),
        ('brow_l_ctrl',     (face_x, -46.0, 45.0 - panel_z), 5.5, (-1.0, -1.0), (1.0, 1.0), 'RoundedSquare_Solid', (0.20, 0.95, 0.35), (0.07, 0.11, 0.09), ''),
        ('mouth_ctrl',      (face_x, -44.0,  9.0 - panel_z), 5.5, (-1.0, -1.0), (1.0, 1.0), 'Arrow4_Solid',        (1.0, 0.55, 0.12), (0.12, 0.12, 0.12), 'Mouth_Position'),
        ('mouth_expr_ctrl', (face_x, -60.0,  9.0 - panel_z), 5.5, (-1.0, -1.0), (1.0, 1.0), 'Circle_Solid',        (1.0, 0.35, 0.55), (0.095, 0.095, 0.095), 'Mouth_Shape'),
    )
    for cname, loc, sc, lo_xy, hi_xy, shape, color, sh_sc, disp_name in v2_specs:
        slot = f'{cname}_slot'
        cur = b.chain(cur, b.add_null(panel_key, slot, loc, (0.0, 180.0, 0.0), (sc, sc, sc), x_pos, y0, f'Add_{slot}'))
        x_pos += 320.0
        cur = b.chain(cur, b.add_v2_ctrl(
            _key_str('Null', slot), cname, min_xy=lo_xy, max_xy=hi_xy,
            shape=shape, color=color, shape_scale=sh_sc, display_name=disp_name, x=x_pos, y=y0,
        ))
        x_pos += 340.0

    # Gaze channels: Pupil_Scale, Eye_Overflow_X (0=in-socket, 0.5=half-exit, 1=full), Eye_Overflow_Y (0=locked, 1=full), Eye_Cross.
    cur = b.chain(cur, b.add_float_channel('gaze_ctrl', 'Pupil_Scale', initial=0.0, min_v=-1.5, max_v=1.5, x=x_pos, y=y0))
    x_pos += 320.0
    cur = b.chain(cur, b.add_float_channel('gaze_ctrl', 'Eye_Overflow_X', initial=_DEFAULT_OVERFLOW_X, min_v=0.0, max_v=1.0, x=x_pos, y=y0))
    x_pos += 320.0
    cur = b.chain(cur, b.add_float_channel('gaze_ctrl', 'Eye_Overflow_Y', initial=_DEFAULT_OVERFLOW_Y, min_v=0.0, max_v=1.0, x=x_pos, y=y0))
    x_pos += 320.0
    cur = b.chain(cur, b.add_float_channel('gaze_ctrl', 'Eye_Cross', initial=0.0, min_v=-1.5, max_v=1.5, x=x_pos, y=y0))
    for name, lo in (('Mouth_Smile', -1.0), ('Mouth_Round', 0.0)):
        x_pos += 320.0
        cur = b.chain(cur, b.add_float_channel('mouth_expr_ctrl', name, initial=0.0, min_v=lo, max_v=1.0, x=x_pos, y=y0))


def _wire_pupil_base_bounds(b: _RigBuilder, mode_pin, x: float, y: float, prefix: str):
    """Return `(base_lo_l, base_hi_l, base_lo_r, base_hi_r)` for `Pupil_Rest_Mode` in `{-1, 0, +1}`."""
    is_inner = b.i_op('Less', mode_pin, 0, x, y, f'{prefix}IsInner')
    is_outer = b.i_op('Greater', mode_pin, 0, x, y + 90, f'{prefix}IsOuter')
    base_lo_l = b.f_select(is_outer, -1.0, 0.0, x + 220, y, f'{prefix}BaseLoL')
    base_hi_l = b.f_select(is_inner, 1.0, 0.0, x + 220, y + 80, f'{prefix}BaseHiL')
    base_lo_r = b.f_select(is_inner, -1.0, 0.0, x + 220, y + 160, f'{prefix}BaseLoR')
    base_hi_r = b.f_select(is_outer, 1.0, 0.0, x + 220, y + 240, f'{prefix}BaseHiR')
    return base_lo_l, base_hi_l, base_lo_r, base_hi_r


def _build_forward_solve(b: _RigBuilder) -> None:
    """Map floating viewport controls -> 15 canonical `face_*` curves."""
    y0 = 0.0
    begin = b.unit('/Script/ControlRig.RigUnit_BeginExecution', 0, y0, 'ForwardSolve')

    # Panel flags, species pupil rest mode, and per-direction head-boundary margins
    show_brows = b.get_b('Show_Brows', -1200, -240, 'ShowBrows')
    show_mouth = b.get_b('Show_Mouth', -1200, -140, 'ShowMouth')
    pupil_mode = b.get_i('Pupil_Rest_Mode', -1200, -20, 'PupilMode')
    margin_in = b.get_f('Eye_Margin_In', -1200, 60, 'EyeMarginIn')
    margin_out = b.get_f('Eye_Margin_Out', -1200, 140, 'EyeMarginOut')
    scale_shift = b.get_f('Pupil_Scale_Shift', -1200, 220, 'PupilScaleShift')

    # Eyes: eye_both (X = Squint, +Y = Wide, -Y = Both Blink), eye_l/r (down-only [-1, 0] individual blink)
    eye_both = b.get_v2('eye_both_ctrl', -1200, 320, 'EyeBoth')
    eye_l = b.get_f('eye_l_ctrl', -1200, 440, 'EyeL')
    eye_r = b.get_f('eye_r_ctrl', -1200, 560, 'EyeR')

    both_blink = b.f_op('Max', b.f_neg((eye_both, 'Vector.Y'), -940, 320, 'NegBothY'), 0.0, -720, 320, 'BothBlink')
    indiv_bl = b.f_op('Max', b.f_neg(eye_l, -940, 440, 'NegEyeL'), 0.0, -720, 440, 'IndivBL')
    indiv_br = b.f_op('Max', b.f_neg(eye_r, -940, 560, 'NegEyeR'), 0.0, -720, 560, 'IndivBR')
    man_blink_l = b.f_op('Add', both_blink, indiv_bl, -460, 420, 'ManBlinkL')
    man_blink_r = b.f_op('Add', both_blink, indiv_br, -460, 540, 'ManBlinkR')

    wide_pos = b.f_op('Max', (eye_both, 'Vector.Y'), 0.0, -720, 660, 'WidePos')
    squint_pos = b.f_op('Max', (eye_both, 'Vector.X'), 0.0, -720, 760, 'SquintPos')
    man_eye_wide = b.f_op('Sub', wide_pos, squint_pos, -460, 700, 'ManEyeWide')

    # Gaze (Vector2D [-1, 1]) + channels (Pupil_Scale, Eye_Overflow_X, Eye_Overflow_Y, Eye_Cross)
    gaze = b.get_v2('gaze_ctrl', -1200, 900, 'Gaze')
    pupil_sc = b.get_f('Pupil_Scale', -1200, 1020, 'PupilScale')
    ov_x = b.f_clamp(b.get_f('Eye_Overflow_X', -1200, 1140, 'EyeOvX'), 0.0, 1.0, -940, 1140, 'ClampOvX')
    ov_y = b.f_clamp(b.get_f('Eye_Overflow_Y', -1200, 1260, 'EyeOvY'), 0.0, 1.0, -940, 1260, 'ClampOvY')
    eye_cross = b.get_f('Eye_Cross', -1200, 1380, 'EyeCross')

    # Step 1: socket + Eye_Overflow_X clamp based on Pupil_Rest_Mode
    base_lo_l, base_hi_l, base_lo_r, base_hi_r = _wire_pupil_base_bounds(b, pupil_mode, -960, -140, 'Fwd')
    lo_l = b.f_op('Sub', base_lo_l, ov_x, -520, 900, 'LimLoL')
    hi_l = b.f_op('Add', base_hi_l, ov_x, -520, 980, 'LimHiL')
    lo_r = b.f_op('Sub', base_lo_r, ov_x, -520, 1080, 'LimLoR')
    hi_r = b.f_op('Add', base_hi_r, ov_x, -520, 1160, 'LimHiR')

    raw_x_l = b.f_op('Add', (gaze, 'Vector.X'), eye_cross, -860, 900, 'RawLookXL')
    raw_x_r = b.f_op('Sub', (gaze, 'Vector.X'), eye_cross, -860, 1000, 'RawLookXR')
    step1_l = b.f_clamp(raw_x_l, lo_l, hi_l, -260, 920, 'Step1LookXL')
    step1_r = b.f_clamp(raw_x_r, lo_r, hi_r, -260, 1060, 'Step1LookXR')

    # Step 2: per-direction head-surface safety clamp adjusted for positive Pupil_Scale expansion
    pos_ps = b.f_op('Max', pupil_sc, 0.0, -940, 1020, 'PosPupilScale')
    grow = b.f_op('Mul', pos_ps, scale_shift, -740, 1020, 'PupilGrow')
    neg_m_in = b.f_neg(margin_in, -740, 60, 'NegMarginIn')
    neg_m_out = b.f_neg(margin_out, -740, 140, 'NegMarginOut')

    raw_safe_lo_l = b.f_op('Add', neg_m_in, grow, -520, 60, 'RawSafeLoL')
    raw_safe_hi_l = b.f_op('Sub', margin_out, grow, -520, 140, 'RawSafeHiL')
    mid_l = b.f_op('Mul', b.f_op('Add', raw_safe_lo_l, raw_safe_hi_l, -340, 100, 'SumSafeL'), 0.5, -180, 100, 'MidSafeL')
    safe_lo_l = b.f_op('Min', raw_safe_lo_l, mid_l, -20, 60, 'SafeLoL')
    safe_hi_l = b.f_op('Max', raw_safe_hi_l, mid_l, -20, 140, 'SafeHiL')

    raw_safe_lo_r = b.f_op('Add', neg_m_out, grow, -520, 220, 'RawSafeLoR')
    raw_safe_hi_r = b.f_op('Sub', margin_in, grow, -520, 300, 'RawSafeHiR')
    mid_r = b.f_neg(mid_l, -180, 260, 'MidSafeR')
    safe_lo_r = b.f_op('Min', raw_safe_lo_r, mid_r, -20, 220, 'SafeLoR')
    safe_hi_r = b.f_op('Max', raw_safe_hi_r, mid_r, -20, 300, 'SafeHiR')

    man_look_x_l = b.f_clamp(step1_l, safe_lo_l, safe_hi_l, 40, 920, 'LimLookXL')
    man_look_x_r = b.f_clamp(step1_r, safe_lo_r, safe_hi_r, 40, 1060, 'LimLookXR')

    neg_ov_y = b.f_neg(ov_y, -520, 1260, 'NegOvY')
    man_look_y = b.f_clamp((gaze, 'Vector.Y'), neg_ov_y, ov_y, -200, 1240, 'LimLookY')

    # Eyebrows (Vector2D): Y = height, X = mirror-symmetric tilt (inward toward nose = Angry < 0, outward = Sad > 0)
    brow_l = b.get_v2('brow_l_ctrl', -1200, 1520, 'BrowL')
    brow_r = b.get_v2('brow_r_ctrl', -1200, 1640, 'BrowR')
    man_brow_rot_r = b.f_neg((brow_r, 'Vector.X'), -860, 1640, 'ManBrowRotR')

    # Mouth 2D joysticks
    mouth = b.get_v2('mouth_ctrl', -1200, 1800, 'Mouth')
    mouth_expr = b.get_v2('mouth_expr_ctrl', -1200, 1920, 'MouthExpr')

    curves_out = {
        'face_blink_l': man_blink_l,
        'face_blink_r': man_blink_r,
        'face_eye_wide': man_eye_wide,
        'face_pupil_scale': pupil_sc,
        'face_look_x_l': man_look_x_l,
        'face_look_x_r': man_look_x_r,
        'face_look_y': man_look_y,
        'face_brow_y_l': (brow_l, 'Vector.Y'),
        'face_brow_y_r': (brow_r, 'Vector.Y'),
        'face_brow_rot_l': (brow_l, 'Vector.X'),
        'face_brow_rot_r': man_brow_rot_r,
        'face_mouth_open': (mouth_expr, 'Vector.Y'),
        'face_mouth_wide': (mouth_expr, 'Vector.X'),
        'face_mouth_smile': b.get_f('Mouth_Smile', -1200, 2040),
        'face_mouth_round': b.get_f('Mouth_Round', -1200, 2160),
        'face_mouth_y': (mouth, 'Vector.Y'),
        'face_mouth_x': (mouth, 'Vector.X'),
    }

    cur = begin
    for idx, cname in enumerate(FACE_CURVES):
        row_y = 220.0 + idx * 120.0
        lo, hi = _CURVE_CLAMP[cname]
        clamped = b.f_clamp(curves_out[cname], lo, hi, 260.0, row_y, f'Clamp_{cname}')
        set_c = b.unit('/Script/ControlRig.RigUnit_SetCurveValue', 300.0 + idx * 240.0, y0, f'SetC_{cname}')
        b.set_pin(set_c, 'Curve', cname)
        b.link(clamped[0], clamped[1], set_c, 'Value')
        cur = b.chain(cur, set_c)

    # Apply interactive brow/mouth visibility toggles cleanly in viewport.
    vx = 300.0 + len(FACE_CURVES) * 240.0 + 120.0
    for idx, (cname, flag) in enumerate((
        ('brow_l_ctrl', show_brows),
        ('brow_r_ctrl', show_brows),
        ('mouth_ctrl', show_mouth),
        ('mouth_expr_ctrl', show_mouth),
    )):
        cur = b.chain(cur, b.set_vis(cname, flag[0], flag[1], vx + idx * 280.0, y0))


def _build_backwards_solve(b: _RigBuilder) -> None:
    """Smooth branch-free inverse mapping (exact round-trip within reachable control limits)."""
    y0 = 2300.0
    inv = b.unit('/Script/ControlRig.RigUnit_InverseExecution', 0, y0, 'BackwardsSolve')

    c = {cname: b.get_curve(cname, -1100, y0 + 180 + idx * 110) for idx, cname in enumerate(FACE_CURVES)}
    inv_mode = b.get_i('Pupil_Rest_Mode', -1100, y0 + 40, 'InvPupilMode')

    # --- Eyes: smooth continuous split (blinks ALWAYS on eye_l/r_ctrl; wide/squint on eye_both_ctrl) ---
    # Avoids any jump across `face_eye_wide == 0` when interpolating between frames!
    bl = b.f_clamp(c['face_blink_l'], 0.0, 1.0, -820, y0 + 180, 'InvClampBL')
    br = b.f_clamp(c['face_blink_r'], 0.0, 1.0, -820, y0 + 290, 'InvClampBR')
    ew = b.f_clamp(c['face_eye_wide'], -1.5, 1.5, -820, y0 + 400, 'InvClampEW')

    inv_eb_x = b.f_op('Max', b.f_neg(ew, -580, y0 + 460, 'InvNegEW'), 0.0, -340, y0 + 460, 'InvSquint')
    inv_eb_y = b.f_op('Max', ew, 0.0, -340, y0 + 360, 'InvBothY')
    inv_el = b.f_neg(bl, -340, y0 + 180, 'InvEL')
    inv_er = b.f_neg(br, -340, y0 + 270, 'InvER')

    set_eb = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 320, y0, 'InvSet_EyeBoth')
    b.set_pin(set_eb, 'Control', 'eye_both_ctrl')
    b.link(inv_eb_x[0], inv_eb_x[1], set_eb, 'Vector.X')
    b.link(inv_eb_y[0], inv_eb_y[1], set_eb, 'Vector.Y')
    cur = b.chain(inv, set_eb)

    set_el = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 620, y0, 'InvSet_EyeL')
    b.set_pin(set_el, 'Control', 'eye_l_ctrl')
    b.link(inv_el[0], inv_el[1], set_el, 'FloatValue')
    cur = b.chain(cur, set_el)

    set_er = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 920, y0, 'InvSet_EyeR')
    b.set_pin(set_er, 'Control', 'eye_r_ctrl')
    b.link(inv_er[0], inv_er[1], set_er, 'FloatValue')
    cur = b.chain(cur, set_er)

    # --- Gaze: (gx, ly) clamped to [-1, 1], Pupil_Scale, mode-aware Eye_Overflow_X/Y, Eye_Cross ---
    lx_l, lx_r = c['face_look_x_l'], c['face_look_x_r']
    inv_gx = b.f_clamp(
        b.f_op('Mul', b.f_op('Add', lx_l, lx_r, -820, y0 + 620, 'InvAddLX'), 0.5, -580, y0 + 620, 'InvGazeXRaw'),
        -1.0, 1.0, -340, y0 + 620, 'InvGazeX',
    )
    inv_ly = b.f_clamp(c['face_look_y'], -1.0, 1.0, -340, y0 + 700, 'InvGazeY')
    inv_cx = b.f_clamp(
        b.f_op('Mul', b.f_op('Sub', lx_l, lx_r, -820, y0 + 780, 'InvSubLX'), 0.5, -580, y0 + 780, 'InvCrossXRaw'),
        -1.5, 1.5, -340, y0 + 780, 'InvCrossX',
    )

    b_lo_l, b_hi_l, b_lo_r, b_hi_r = _wire_pupil_base_bounds(b, inv_mode, -880, y0 + 880, 'Inv')
    ov_l = b.f_op(
        'Max',
        b.f_op('Sub', b_lo_l, lx_l, -420, y0 + 880, 'InvOvLLo'),
        b.f_op('Sub', lx_l, b_hi_l, -420, y0 + 960, 'InvOvLHi'),
        -200, y0 + 920, 'InvOvL',
    )
    ov_r = b.f_op(
        'Max',
        b.f_op('Sub', b_lo_r, lx_r, -420, y0 + 1040, 'InvOvRLo'),
        b.f_op('Sub', lx_r, b_hi_r, -420, y0 + 1120, 'InvOvRHi'),
        -200, y0 + 1080, 'InvOvR',
    )
    inv_ov_x = b.f_clamp(
        b.f_op('Max', b.f_op('Max', ov_l, ov_r, 0, y0 + 980, 'InvOvLR'), _DEFAULT_OVERFLOW_X, 180, y0 + 980, 'InvOvFloor'),
        0.0, 1.0, 360, y0 + 980, 'InvOvX',
    )

    set_gaze = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 1240, y0, 'InvSet_Gaze')
    b.set_pin(set_gaze, 'Control', 'gaze_ctrl')
    b.link(inv_gx[0], inv_gx[1], set_gaze, 'Vector.X')
    b.link(inv_ly[0], inv_ly[1], set_gaze, 'Vector.Y')
    cur = b.chain(cur, set_gaze)

    set_ps = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 1540, y0, 'InvSet_PupilScale')
    b.set_pin(set_ps, 'Control', 'Pupil_Scale')
    b.link(c['face_pupil_scale'][0], c['face_pupil_scale'][1], set_ps, 'FloatValue')
    cur = b.chain(cur, set_ps)

    set_ov_x = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 1840, y0, 'InvSet_EyeOvX')
    b.set_pin(set_ov_x, 'Control', 'Eye_Overflow_X')
    b.link(inv_ov_x[0], inv_ov_x[1], set_ov_x, 'FloatValue')
    cur = b.chain(cur, set_ov_x)

    set_ov_y = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 2140, y0, 'InvSet_EyeOvY')
    b.set_pin(set_ov_y, 'Control', 'Eye_Overflow_Y')
    b.set_pin(set_ov_y, 'FloatValue', f'{_DEFAULT_OVERFLOW_Y:.4f}')
    cur = b.chain(cur, set_ov_y)

    set_cx = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 2440, y0, 'InvSet_EyeCross')
    b.set_pin(set_cx, 'Control', 'Eye_Cross')
    b.link(inv_cx[0], inv_cx[1], set_cx, 'FloatValue')
    cur = b.chain(cur, set_cx)

    # --- Eyebrows: brow_l = (rot_l, y_l), brow_r = (-rot_r, y_r) ---
    set_bl = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 2740, y0, 'InvSet_BrowL')
    b.set_pin(set_bl, 'Control', 'brow_l_ctrl')
    b.link(c['face_brow_rot_l'][0], c['face_brow_rot_l'][1], set_bl, 'Vector.X')
    b.link(c['face_brow_y_l'][0], c['face_brow_y_l'][1], set_bl, 'Vector.Y')
    cur = b.chain(cur, set_bl)

    inv_br_x = b.f_neg(c['face_brow_rot_r'], -580, y0 + 1260, 'InvNegBrowRR')
    set_br = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 3040, y0, 'InvSet_BrowR')
    b.set_pin(set_br, 'Control', 'brow_r_ctrl')
    b.link(inv_br_x[0], inv_br_x[1], set_br, 'Vector.X')
    b.link(c['face_brow_y_r'][0], c['face_brow_y_r'][1], set_br, 'Vector.Y')
    cur = b.chain(cur, set_br)

    # Position and shape pads; smile and roundness live on the shape pad.
    set_m = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 3340, y0, 'InvSet_Mouth')
    b.set_pin(set_m, 'Control', 'mouth_ctrl')
    b.link(c['face_mouth_x'][0], c['face_mouth_x'][1], set_m, 'Vector.X')
    b.link(*c['face_mouth_y'], set_m, 'Vector.Y')
    cur = b.chain(cur, set_m)

    set_me = b.unit('/Script/ControlRig.RigUnit_SetControlVector2D', 3640, y0, 'InvSet_MouthExpr')
    b.set_pin(set_me, 'Control', 'mouth_expr_ctrl')
    b.link(c['face_mouth_wide'][0], c['face_mouth_wide'][1], set_me, 'Vector.X')
    b.link(*c['face_mouth_open'], set_me, 'Vector.Y')
    cur = b.chain(cur, set_me)
    for i, (name, curve) in enumerate((('Mouth_Smile', 'face_mouth_smile'), ('Mouth_Round', 'face_mouth_round'))):
        setter = b.unit('/Script/ControlRig.RigUnit_SetControlFloat', 3940 + 300 * i, y0, 'InvSet_' + name)
        b.set_pin(setter, 'Control', name)
        b.link(*c[curve], setter, 'FloatValue')
        cur = b.chain(cur, setter)


def ensure_face_control_rig(destination: str = FACE_RIG_CR_PATH, *, rebuild: bool = False):
    """Ensure shared cross-species facial Control Rig `CR_MC_Face` exists."""
    if unreal is None:
        raise RuntimeError('ensure_face_control_rig requires Unreal Editor')
    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(destination) and not rebuild:
        loaded = unreal.load_asset(destination)
        if isinstance(loaded, unreal.ControlRigBlueprint):
            actual = str(lib.get_metadata_tag(loaded, FACE_RIG_VERSION_TAG) or '').strip()
            if actual != FACE_RIG_VERSION:
                _warn_face(
                    f'面部控制绑定 {destination} 版本为 {actual or "未标记"}（当前推荐版本 v{FACE_RIG_VERSION}）。'
                    '未自动覆盖，如需更新请调用 rebuild=True。'
                )
            return loaded

    folder, _ = destination.rsplit('/', 1)
    lib.make_directory(folder)
    if lib.does_asset_exist(destination):
        cr_bp = unreal.load_asset(destination)
    else:
        cr_bp = unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(destination)
    if not isinstance(cr_bp, unreal.ControlRigBlueprint):
        raise RuntimeError('无法创建面部控制绑定 ControlRig: ' + destination)

    aes = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    aes.close_all_editors_for_asset(cr_bp)

    # Keep notifications enabled during in-place graph rebuild: UE 5.8's `suspend_notifications(True)` skips
    # `URigVMEdGraph` node-cache invalidation on `remove_node`, causing `ResendAllNotifications()` to hit
    # dangling pointers in `URigVMEdGraph::HandleModifiedEvent_Internal` on `suspend_notifications(False)`.
    cr_bp.set_auto_vm_recompile(False)
    try:
        hc = cr_bp.get_hierarchy_controller()
        for elem in list(cr_bp.get_hierarchy().get_all_keys(True)):
            hc.remove_element(elem, setup_undo=False)

        # Declare the Imported cross-species anchor chain at identity so UE auto-syncs `real_head`
        # to every bound split-head / biped / quadruped / horse / wolf / bee / ghast skeleton.
        parent_key = unreal.RigElementKey()
        for bname in _HEAD_ANCHOR_CHAIN:
            parent_key = hc.add_bone(
                bname, parent_key, unreal.Transform(),
                transform_in_global=False, bone_type=unreal.RigBoneType.IMPORTED, setup_undo=False,
            )

        # Declare all 15 canonical facial curves so SetCurveValue / GetCurveValue drive every 2D & 3D species.
        for cname in FACE_CURVES:
            hc.add_curve(cname, 0.0, setup_undo=False)

        ctrl = cr_bp.get_controller()
        existing_nodes = list(cr_bp.get_default_model().get_nodes())
        if existing_nodes:
            ctrl.remove_nodes(existing_nodes, setup_undo_redo=False)

        builder = _RigBuilder(ctrl)
        _build_construction_event(builder)
        _build_forward_solve(builder)
        _build_backwards_solve(builder)
    finally:
        cr_bp.set_auto_vm_recompile(True)

    # Sync Blueprint.ShapeLibraries -> GeneratedClass CDO (UE 5.8 ControlRigEditor.cpp:3427 only copies
    # ShapeLibraries onto the runtime class when opened in the Control Rig editor; without this step,
    # ControlRigShapeActor spawns with no StaticMeshComponent in Sequencer).
    aes.open_editor_for_assets([cr_bp])
    cr_bp.recompile_vm()
    aes.close_all_editors_for_asset(cr_bp)

    lib.set_metadata_tag(cr_bp, FACE_RIG_VERSION_TAG, FACE_RIG_VERSION)
    if not lib.save_loaded_asset(cr_bp):
        raise RuntimeError('保存面部控制绑定失败: ' + destination)
    return cr_bp
