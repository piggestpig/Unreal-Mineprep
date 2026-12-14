"""Fixed master Sequencer body Control Rigs (`CR_MC_Biped` & `CR_MC_Quadruped`) with unified 1-bone/2-bone IK."""
from __future__ import annotations

import math

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

BODY_RIG_DIR = '/Game/Mineprep/生物模型rigs/Rig'
BIPED_RIG_PATH = f'{BODY_RIG_DIR}/CR_MC_Biped'
QUADRUPED_RIG_PATH = f'{BODY_RIG_DIR}/CR_MC_Quadruped'
VERSION_TAG = 'Mineprep.BodyRigVersion'
VERSION = '9'

# Canonical zero-offset static superset hierarchies.
# UE's SetBoneInitialTransformsFromRefSkeleton syncs local RefPose for every existing bone while
# keeping absent optional bones at Identity (0,0,0), so one fixed asset adapts to every variant.
# Never include `*_miter` here — those are driven exclusively by `ABP_MineprepBendSolver`.
BIPED_BONES: tuple[tuple[str, str | None, bool], ...] = (
    # (bone_name, static_parent, mandatory)
    ('root', None, True),
    ('pelvis', 'root', True),
    ('body', 'pelvis', True),
    ('upper_body', 'body', False),
    ('neck', 'upper_body', False),
    ('head_parts', 'neck', False),
    ('head', 'head_parts', True),
    ('arms', 'upper_body', False),
    ('left_arm', 'upper_body', False),
    ('left_forearm', 'left_arm', False),
    ('left_hand', 'left_forearm', False),
    ('right_arm', 'upper_body', False),
    ('right_forearm', 'right_arm', False),
    ('right_hand', 'right_forearm', False),
    ('left_leg', 'pelvis', True),
    ('left_shin', 'left_leg', False),
    ('left_foot', 'left_shin', False),
    ('right_leg', 'pelvis', True),
    ('right_shin', 'right_leg', False),
    ('right_foot', 'right_shin', False),
)

QUADRUPED_BONES: tuple[tuple[str, str | None, bool], ...] = (
    ('root', None, True),
    ('pelvis', 'root', True),
    ('body', 'pelvis', True),
    ('upper_body', 'body', False),
    ('neck', 'body', False),
    ('head_parts', 'neck', False),
    ('head', 'head_parts', True),
    ('tail', 'pelvis', False),
    ('real_tail', 'tail', False),
    ('tail1', 'pelvis', False),
    ('tail2', 'tail1', False),
    ('left_front_leg', 'body', True),
    ('left_front_shin', 'left_front_leg', False),
    ('left_front_foot', 'left_front_shin', False),
    ('right_front_leg', 'body', True),
    ('right_front_shin', 'right_front_leg', False),
    ('right_front_foot', 'right_front_shin', False),
    ('left_hind_leg', 'pelvis', True),
    ('left_hind_shin', 'left_hind_leg', False),
    ('left_hind_foot', 'left_hind_shin', False),
    ('right_hind_leg', 'pelvis', True),
    ('right_hind_shin', 'right_hind_leg', False),
    ('right_hind_foot', 'right_hind_shin', False),
)

# Unified limb specs: every limb supports BOTH 2-bone hinge IK (when lower+tip exist) and
# 1-bone fixed-length Aim-IK (rigid vanilla limbs), sharing the exact same control names.
BIPED_LIMBS: tuple[dict, ...] = (
    dict(name='left_leg', bones=('left_leg', 'left_shin', 'left_foot'), parent='pelvis',
         kind='leg', mandatory=True, foot_roll=True, flex=(1.0, 0.0, 0.0)),
    dict(name='right_leg', bones=('right_leg', 'right_shin', 'right_foot'), parent='pelvis',
         kind='leg', mandatory=True, foot_roll=True, flex=(1.0, 0.0, 0.0)),
    dict(name='left_arm', bones=('left_arm', 'left_forearm', 'left_hand'), parent='upper_body',
         kind='arm', mandatory=False, foot_roll=False, flex=(-1.0, 0.0, 0.0)),
    dict(name='right_arm', bones=('right_arm', 'right_forearm', 'right_hand'), parent='upper_body',
         kind='arm', mandatory=False, foot_roll=False, flex=(-1.0, 0.0, 0.0)),
)

QUADRUPED_LIMBS: tuple[dict, ...] = (
    dict(name='left_front_leg', bones=('left_front_leg', 'left_front_shin', 'left_front_foot'), parent='body',
         kind='leg', mandatory=True, foot_roll=True, flex=(-1.0, 0.0, 0.0)),
    dict(name='right_front_leg', bones=('right_front_leg', 'right_front_shin', 'right_front_foot'), parent='body',
         kind='leg', mandatory=True, foot_roll=True, flex=(-1.0, 0.0, 0.0)),
    dict(name='left_hind_leg', bones=('left_hind_leg', 'left_hind_shin', 'left_hind_foot'), parent='pelvis',
         kind='leg', mandatory=True, foot_roll=True, flex=(1.0, 0.0, 0.0)),
    dict(name='right_hind_leg', bones=('right_hind_leg', 'right_hind_shin', 'right_hind_foot'), parent='pelvis',
         kind='leg', mandatory=True, foot_roll=True, flex=(1.0, 0.0, 0.0)),
)

_CENTER_COLOR = (1.0, 0.80, 0.22, 1.0)
_LEFT_FK_COLOR = (0.22, 0.58, 1.0, 1.0)
_RIGHT_FK_COLOR = (1.0, 0.30, 0.24, 1.0)
_LEFT_IK_COLOR = (0.10, 0.84, 1.0, 1.0)
_RIGHT_IK_COLOR = (1.0, 0.52, 0.14, 1.0)


def rig_path_for(profile: str) -> str:
    if profile == 'quadruped':
        return QUADRUPED_RIG_PATH
    if profile == 'biped':
        return BIPED_RIG_PATH
    raise ValueError(f'不支持的身体绑定类型: {profile!r}')


def fk_control(bone: str) -> str:
    return bone + '_fk'


def ik_control(limb: str) -> str:
    return limb + '_ik'


def pole_control(limb: str) -> str:
    return limb + '_pole'


def mode_control(limb: str) -> str:
    return limb + '_use_ik'


def roll_control(limb: str) -> str:
    return limb + '_foot_roll'


def _warn_body(msg: str) -> None:
    try:
        import mineprep
        mineprep.warn(msg)
    except Exception:
        if unreal is not None:
            unreal.log_warning(msg)


def _vec_str(v: tuple[float, float, float]) -> str:
    return f'(X={float(v[0]):.12g},Y={float(v[1]):.12g},Z={float(v[2]):.12g})'


def _fk_color(bone: str):
    if bone.startswith('left_'):
        return _LEFT_FK_COLOR
    if bone.startswith('right_'):
        return _RIGHT_FK_COLOR
    return _CENTER_COLOR


def _ik_color(limb: str):
    if limb.startswith('left_'):
        return _LEFT_IK_COLOR
    if limb.startswith('right_'):
        return _RIGHT_IK_COLOR
    return _CENTER_COLOR


def _channels(kind: str):
    """Return `FilteredChannels` (visible/editable channels) for each control role."""
    C = unreal.RigControlTransformChannel
    if kind == 'all':
        return []
    if kind == 'hinge':
        return [C.PITCH]
    if kind == 'position':
        return [C.TRANSLATION_X, C.TRANSLATION_Y, C.TRANSLATION_Z]
    return [C.TRANSLATION_X, C.TRANSLATION_Y, C.TRANSLATION_Z, C.ROLL, C.PITCH, C.YAW]


class Graph:
    """Clean horizontal-swimlane RigVM graph builder (exec spine on top row, helper math neatly below)."""

    def __init__(self, controller):
        self.controller = controller
        self.event = None
        self.lane_y = 0.0
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0
        self.initial_reads = {}

    def _next_pos(self, *, is_exec: bool) -> unreal.Vector2D:
        if is_exec:
            pos = unreal.Vector2D(self.exec_x, self.lane_y)
            self.exec_x += 420.0
            self.helper_col = 0
            self.helper_row = 0
            return pos
        # Place pure helper/math nodes neatly in rows below the upcoming exec node
        x = max(0.0, self.exec_x - 320.0) + self.helper_col * 300.0
        y = self.lane_y + 220.0 + self.helper_row * 165.0
        self.helper_row += 1
        if self.helper_row >= 4:
            self.helper_row = 0
            self.helper_col += 1
        return unreal.Vector2D(x, y)

    def lane(self, dy: float = 960.0) -> None:
        """Start a fresh horizontal swimlane below the previous one (e.g. one clean band per limb)."""
        self.lane_y += dy
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0

    def node(self, unit, namespace='ControlRig', *, _is_exec=False, **inputs):
        node = self.controller.add_unit_node_from_struct_path(
            f'/Script/{namespace}.{unit}', 'Execute', self._next_pos(is_exec=_is_exec),
            setup_undo_redo=False,
        )
        if node is None:
            raise RuntimeError(f'无法添加 RigVM 单元 {unit}')
        for pin, value in inputs.items():
            self.wire(node, pin.replace('__', '.'), value)
        return node

    def call(self, fn_def, *, _is_exec=False, **inputs):
        node = self.controller.add_function_reference_node(
            fn_def, self._next_pos(is_exec=_is_exec), setup_undo_redo=False,
        )
        if node is None:
            raise RuntimeError(f'无法添加 RigVM 函数调用 {fn_def.get_name()}')
        if _is_exec:
            self.wire(node, 'ExecuteContext', self.event)
            self.event = node, 'ExecuteContext'
        for pin, value in inputs.items():
            self.wire(node, pin.replace('__', '.'), value)
        return node

    def wire(self, node, pin, value):
        path = f'{node.get_name()}.{pin}'
        if isinstance(value, tuple):
            source, output = value
            if not self.controller.add_link(f'{source.get_name()}.{output}', path, setup_undo_redo=False):
                raise RuntimeError(f'无法连接 RigVM 引脚 {path}')
        else:
            if node.find_pin(pin) is None:
                raise RuntimeError(f'找不到 RigVM 引脚 {path}')
            self.controller.set_pin_default_value(path, str(value), True, setup_undo_redo=False)

    def start(self, event, *, y: float | None = None):
        if y is not None:
            self.lane_y = float(y)
        elif self.event is not None:
            self.lane_y += 1400.0
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0
        self.initial_reads.clear()
        node = self.node('RigUnit_' + event, _is_exec=True)
        self.event = node, 'ExecuteContext' if node.find_pin('ExecuteContext') else 'ExecutePin'

    def branch(self, condition):
        node = self.node('RigVMFunction_ControlFlowBranch', 'RigVM', _is_exec=True, Condition=condition)
        self.wire(node, 'ExecuteContext', self.event)
        self.event = node, 'True'
        return node

    def execute(self, unit, **inputs):
        node = self.node('RigUnit_' + unit, _is_exec=True, **inputs)
        target_pin = 'ExecuteContext' if node.find_pin('ExecuteContext') else 'ExecutePin'
        self.wire(node, target_pin, self.event)
        self.event = node, target_pin

    def math(self, op, output='Result', **inputs):
        return self.node('RigVMFunction_Math' + op, 'RigVM', **inputs), output

    @staticmethod
    def _item_kwargs(kind, name) -> dict:
        if isinstance(name, tuple):
            return {'Item__Type': kind, 'Item__Name': name}
        return {'Item': f'(Type={kind},Name="{name}")'}

    @staticmethod
    def _name_key(name) -> str:
        if isinstance(name, tuple):
            return f'{name[0].get_name()}.{name[1]}'
        return str(name)

    def read(self, kind, name, *, initial=False, local=False):
        key = kind, self._name_key(name), local
        if initial and key in self.initial_reads:
            return self.initial_reads[key]
        result = self.node(
            'RigUnit_GetTransform', **self._item_kwargs(kind, name),
            Space='LocalSpace' if local else 'GlobalSpace', bInitial=initial,
        ), 'Transform'
        if initial:
            self.initial_reads[key] = result
        return result

    def write(self, kind, name, value, *, local=False, weight=1):
        self.execute('SetTransform', **self._item_kwargs(kind, name), Value=value,
                     Space='LocalSpace' if local else 'GlobalSpace', Weight=weight)

    def offset(self, control, transform, *, local=False):
        self.execute('SetControlOffset', Control=control, Offset=transform,
                     Space='LocalSpace' if local else 'GlobalSpace')

    def set_visible(self, control, visible):
        self.execute('SetControlVisibility', **self._item_kwargs('Control', control), bVisible=visible)

    def set_shape(self, control, scale_xyz, scale_factor, offset_xyz=(0.0, 0.0, 0.0)):
        scale_v = self.scale(_vec_str(scale_xyz), scale_factor)
        trans_v = self.scale(_vec_str(offset_xyz), scale_factor)
        tf = self.math('TransformMake', Translation=trans_v, Scale=scale_v)
        self.execute('SetShapeTransform', Control=control, Transform=tf)

    def channel(self, value_type, name):
        return self.node('RigUnit_GetControl' + value_type, Control=name), value_type + 'Value'

    def vector(self, op, a, b):
        return self.math('Vector' + op, A=a, B=b)

    def scale(self, vector, factor):
        return self.math('VectorScale', Value=vector, Factor=factor)

    def unit(self, vector):
        return self.math('VectorUnit', Value=vector)

    def length(self, vector):
        return self.math('VectorLength', Value=vector)

    def plane(self, vector, normal):
        return self.vector('Sub', vector, self.scale(normal, self.vector('Dot', vector, normal)))

    def has_offset(self, bone):
        """Return Bool True when an optional zero-offset static bone exists on the bound mesh."""
        return self.math('FloatGreater', A=self.length(_translation(self.read('Bone', bone, initial=True, local=True))), B=0.1)


def _translation(transform):
    node, pin = transform
    return node, pin + '.Translation'


def _rotation(transform):
    node, pin = transform
    return node, pin + '.Rotation'


def _comp(vec, axis):
    node, pin = vec
    return node, f'{pin}.{axis}'


def _parent_rotation(g, parent):
    now = g.read('Bone', parent)
    rest = g.read('Bone', parent, initial=True)
    inverse = g.math('TransformInverse', Value=rest)
    return g.math('TransformMakeAbsolute', 'Global', Local=inverse, Parent=now)


def _aim(g, origin, end, normal, primary, secondary):
    aim = g.node(
        'RigUnit_AimBoneMath', InputTransform__Translation=origin,
        Primary__Axis=primary, Primary__Target=end,
        Secondary__Axis=secondary, Secondary__Kind='Direction', Secondary__Target=normal,
    )
    return aim, 'Result'


_EXPOSED_TYPES: dict[str, tuple[str, str, str]] = {
    'FName': ('FName', '', 'None'),
    'bool': ('bool', '', 'False'),
    'float': ('float', '', '0.0'),
    'FVector': ('FVector', '/Script/CoreUObject.Vector', '(X=0,Y=0,Z=0)'),
    'FTransform': (
        'FTransform',
        '/Script/CoreUObject.Transform',
        '(Rotation=(X=0,Y=0,Z=0,W=1),Translation=(X=0,Y=0,Z=0),Scale3D=(X=1,Y=1,Z=1))',
    ),
}


def _define_function(asset, lib_ctrl, name: str, *, mutable: bool,
                     inputs: tuple[tuple[str, str, str | None], ...],
                     outputs: tuple[tuple[str, str, str | None], ...] = ()):
    """Create a local RigVM function and return `(fn_node, Graph, entry_pins, return_node)`."""
    fn_node = lib_ctrl.add_function_to_library(
        name, mutable=mutable, node_position=unreal.Vector2D(0.0, 0.0), setup_undo_redo=False,
    )
    if fn_node is None:
        raise RuntimeError(f'无法创建本地 RigVM 函数 {name}')
    fn_graph = fn_node.get_contained_graph()
    fn_ctrl = asset.get_controller(fn_graph)
    entry = fn_graph.get_entry_node()
    ret = fn_graph.get_return_node()
    fn_ctrl.set_node_position(entry, unreal.Vector2D(-420.0, 0.0), setup_undo_redo=False)

    entry_pins: dict[str, tuple] = {}
    for pin_name, type_key, default_override in inputs:
        cpp_type, obj_path, fallback = _EXPOSED_TYPES[type_key]
        fn_ctrl.add_exposed_pin(
            pin_name, unreal.RigVMPinDirection.INPUT, cpp_type, obj_path,
            fallback if default_override is None else default_override,
            setup_undo_redo=False,
        )
        entry_pins[pin_name] = (entry, pin_name)

    for pin_name, type_key, default_override in outputs:
        cpp_type, obj_path, fallback = _EXPOSED_TYPES[type_key]
        fn_ctrl.add_exposed_pin(
            pin_name, unreal.RigVMPinDirection.OUTPUT, cpp_type, obj_path,
            fallback if default_override is None else default_override,
            setup_undo_redo=False,
        )

    fg = Graph(fn_ctrl)
    if mutable:
        fg.event = (entry, 'ExecuteContext')
    return fn_node, fg, entry_pins, ret


def _finish_function(fg: Graph, ret, *, mutable: bool, **out_values) -> None:
    if mutable:
        fg.wire(ret, 'ExecuteContext', fg.event)
    for pin_name, value in out_values.items():
        fg.wire(ret, pin_name, value)
    fg.controller.set_node_position(ret, unreal.Vector2D(max(fg.exec_x, 420.0), fg.lane_y), setup_undo_redo=False)


def _build_fn_set_scaled_shape(asset, lib_ctrl):
    fn, g, p, ret = _define_function(
        asset, lib_ctrl, 'SetScaledShape', mutable=True,
        inputs=(
            ('Control', 'FName', None),
            ('BaseScale', 'FVector', '(X=1,Y=1,Z=1)'),
            ('ScaleFactor', 'float', '1.0'),
            ('BaseOffset', 'FVector', '(X=0,Y=0,Z=0)'),
        ),
    )
    scale_v = g.scale(p['BaseScale'], p['ScaleFactor'])
    trans_v = g.scale(p['BaseOffset'], p['ScaleFactor'])
    tf = g.math('TransformMake', Translation=trans_v, Scale=scale_v)
    g.execute('SetShapeTransform', Control=p['Control'], Transform=tf)
    _finish_function(g, ret, mutable=True)
    return fn


def _build_fn_virtual_tip_rest(asset, lib_ctrl):
    """Pure RigVM function: compute exact initial rest tip position for 2-bone or 1-bone limbs."""
    fn, g, p, ret = _define_function(
        asset, lib_ctrl, 'VirtualTipRest', mutable=False,
        inputs=(
            ('UpperBone', 'FName', None),
            ('LowerBone', 'FName', None),
            ('TipBone', 'FName', None),
            ('IsLeg', 'bool', 'True'),
        ),
        outputs=(
            ('Is2Bone', 'bool', 'False'),
            ('UpperInit', 'FTransform', None),
            ('TipPos', 'FVector', None),
            ('LimbLen', 'float', '1.0'),
        ),
    )
    has_lower = g.has_offset(p['LowerBone'])
    has_tip = g.has_offset(p['TipBone'])
    is_2bone = g.math('BoolAnd', A=has_lower, B=has_tip)

    upper_init = g.read('Bone', p['UpperBone'], initial=True)
    upper_pos = _translation(upper_init)
    tip_2bone_pos = _translation(g.read('Bone', p['TipBone'], initial=True))
    root_z = _comp(_translation(g.read('Bone', 'root', initial=True)), 'Z')
    pelvis_z = _comp(_translation(g.read('Bone', 'pelvis', initial=True)), 'Z')
    upper_x = _comp(upper_pos, 'X')
    upper_y = _comp(upper_pos, 'Y')
    upper_z = _comp(upper_pos, 'Z')

    tip_1bone_leg = g.math('VectorMake', X=upper_x, Y=upper_y, Z=root_z)
    drop = g.math('FloatMax', A=g.math('FloatSub', A=upper_z, B=pelvis_z),
                  B=g.math('FloatMul', A=upper_z, B=0.35))
    tip_1bone_arm = g.math('VectorMake', X=upper_x, Y=upper_y, Z=g.math('FloatSub', A=upper_z, B=drop))
    tip_1bone_pos = g.math('VectorSelectBool', Condition=p['IsLeg'], IfTrue=tip_1bone_leg, IfFalse=tip_1bone_arm)

    tip_pos = g.math('VectorSelectBool', Condition=is_2bone, IfTrue=tip_2bone_pos, IfFalse=tip_1bone_pos)
    limb_len = g.math('FloatMax', A=g.length(g.vector('Sub', tip_pos, upper_pos)), B=1.0)
    _finish_function(g, ret, mutable=False, Is2Bone=is_2bone, UpperInit=upper_init, TipPos=tip_pos, LimbLen=limb_len)
    return fn


def _build_fn_setup_limb(asset, lib_ctrl, fn_virtual_tip, fn_set_shape):
    """Setup one limb's IK/Pole offsets and scaled gizmo shapes during PrepareForExecution."""
    fn, g, p, ret = _define_function(
        asset, lib_ctrl, 'SetupLimb', mutable=True,
        inputs=(
            ('UpperBone', 'FName', None),
            ('LowerBone', 'FName', None),
            ('TipBone', 'FName', None),
            ('IKControl', 'FName', None),
            ('PoleControl', 'FName', None),
            ('IsLeg', 'bool', 'True'),
            ('Flex', 'FVector', '(X=1,Y=0,Z=0)'),
            ('IKScale', 'FVector', '(X=3.4,Y=3.4,Z=3.0)'),
            ('IKOffset', 'FVector', '(X=0,Y=0,Z=15)'),
            ('PoleScale', 'FVector', '(X=0.95,Y=0.95,Z=0.95)'),
            ('ScaleFactor', 'float', '1.0'),
        ),
    )
    vt = g.call(
        fn_virtual_tip,
        UpperBone=p['UpperBone'], LowerBone=p['LowerBone'], TipBone=p['TipBone'], IsLeg=p['IsLeg'],
    )
    is_2bone = (vt, 'Is2Bone')
    upper_init = (vt, 'UpperInit')
    tip_pos = (vt, 'TipPos')
    limb_len = (vt, 'LimbLen')

    ik_offset_tf = g.math('TransformMake', Translation=tip_pos, Rotation=_rotation(upper_init))
    g.offset(p['IKControl'], ik_offset_tf, local=False)

    pole_dist = g.math('FloatMul', A=limb_len, B=0.75)
    upper_pos = _translation(upper_init)
    chord = g.unit(g.vector('Sub', tip_pos, upper_pos))
    knee_delta = g.vector('Sub', _translation(g.read('Bone', p['LowerBone'], initial=True)), upper_pos)
    along_chord = g.scale(chord, g.vector('Dot', knee_delta, chord))
    pole_base = g.vector('Add', upper_pos, along_chord)
    pole_pos = g.vector('Add', pole_base, g.scale(p['Flex'], pole_dist))
    g.offset(p['PoleControl'], g.math('TransformMake', Translation=pole_pos), local=False)

    # Rigid 1-bone arms pivot at the inner shoulder (±5 px), 1 px inward from the arm center (±6 px);
    # shift only the visual box shape outward by 0.2 * upper_y so the solver stays purely vertical.
    is_1bone_arm = g.math('BoolAnd', A=g.math('BoolNot', Value=is_2bone), B=g.math('BoolNot', Value=p['IsLeg']))
    arm_vis_y = g.math('FloatSelectBool', Condition=is_1bone_arm,
                       IfTrue=g.math('FloatMul', A=_comp(upper_pos, 'Y'), B=0.2), IfFalse=0.0)
    ik_shape_offset = g.vector('Add', g.scale(p['IKOffset'], p['ScaleFactor']),
                               g.math('VectorMake', X=0.0, Y=arm_vis_y, Z=0.0))
    ik_shape_tf = g.math('TransformMake', Translation=ik_shape_offset,
                         Scale=g.scale(p['IKScale'], p['ScaleFactor']))
    g.execute('SetShapeTransform', Control=p['IKControl'], Transform=ik_shape_tf)
    g.call(fn_set_shape, _is_exec=True, Control=p['PoleControl'], BaseScale=p['PoleScale'],
           ScaleFactor=p['ScaleFactor'], BaseOffset='(X=0,Y=0,Z=0)')
    _finish_function(g, ret, mutable=True)
    return fn


def _rolled_goal(g, roll, ik_transform, foot_half_depth):
    """Virtual heel/toe roll around the IK control's LIVE local right axis (works at any character yaw)."""
    target = _translation(ik_transform)
    ik_rot = _rotation(ik_transform)
    angle = g.math('FloatClamp', Value=roll, Minimum=-65, Maximum=65)
    radians = g.math('FloatMul', A=angle, B=math.pi / 180)
    sign = g.math('FloatGreaterEqual', A=angle, B=0)
    neg_depth = g.math('FloatMul', A=foot_half_depth, B=-1.0)
    signed_depth = g.math('FloatSelectBool', Condition=sign, IfTrue=neg_depth, IfFalse=foot_half_depth)
    local_fwd = g.math('QuaternionRotateVector', Quaternion=ik_rot, Vector='(X=1,Y=0,Z=0)')
    local_right = g.math('QuaternionRotateVector', Quaternion=ik_rot, Vector='(X=0,Y=1,Z=0)')
    offset = g.scale(local_fwd, signed_depth)
    rotation = g.math('QuaternionFromAxisAndAngle', Axis=local_right, Angle=radians)
    rolled = g.math('QuaternionRotateVector', Quaternion=rotation, Vector=offset)
    return g.vector('Add', target, g.vector('Sub', rolled, offset))


def _build_fn_solve_limb_forward(asset, lib_ctrl, fn_virtual_tip):
    """Unified Forward Solve RigVM function for one limb (2-bone hinge IK / 1-bone Aim-IK + visibility)."""
    fn, g, p, ret = _define_function(
        asset, lib_ctrl, 'SolveLimbForward', mutable=True,
        inputs=(
            ('UpperBone', 'FName', None),
            ('LowerBone', 'FName', None),
            ('TipBone', 'FName', None),
            ('ParentBone', 'FName', None),
            ('UpperFKControl', 'FName', None),
            ('LowerFKControl', 'FName', None),
            ('IKControl', 'FName', None),
            ('PoleControl', 'FName', None),
            ('ModeControl', 'FName', None),
            ('HasUpper', 'bool', 'True'),
            ('IsLeg', 'bool', 'True'),
            ('Flex', 'FVector', '(X=1,Y=0,Z=0)'),
            ('FootRoll', 'float', '0.0'),
        ),
    )
    upper = p['UpperBone']
    lower = p['LowerBone']
    tip = p['TipBone']
    parent = p['ParentBone']
    has_upper = p['HasUpper']
    is_leg = p['IsLeg']
    flex_vec = p['Flex']

    vt = g.call(fn_virtual_tip, UpperBone=upper, LowerBone=lower, TipBone=tip, IsLeg=is_leg)
    is_2bone = (vt, 'Is2Bone')
    upper_ref = (vt, 'UpperInit')
    tip_rest_pos = (vt, 'TipPos')
    limb_len = (vt, 'LimbLen')

    is_2bone_active = g.math('BoolAnd', A=has_upper, B=is_2bone)
    use_ik = g.channel('Bool', p['ModeControl'])
    not_ik = g.math('BoolNot', Value=use_ik)

    # Dynamic Gizmo visibility: FK rings only in FK mode; IK box in IK mode; pole ball only in 2-bone IK mode.
    show_fk_upper = g.math('BoolAnd', A=has_upper, B=not_ik)
    show_ik = g.math('BoolAnd', A=has_upper, B=use_ik)
    show_fk_lower = g.math('BoolAnd', A=is_2bone_active, B=not_ik)
    show_pole = g.math('BoolAnd', A=is_2bone_active, B=use_ik)
    g.set_visible(p['UpperFKControl'], show_fk_upper)
    g.set_visible(p['LowerFKControl'], show_fk_lower)
    g.set_visible(p['IKControl'], show_ik)
    g.set_visible(p['PoleControl'], show_pole)

    enabled_branch = g.branch(show_ik)
    # Use the live limb root position already restored by the FK lane so source-animation
    # shoulder/hip translations are preserved while `fn_virtual_tip` keeps fixed rest lengths.
    root = _translation(g.read('Bone', upper))
    ik_tf = g.read('Control', p['IKControl'])
    ik_rot = _rotation(ik_tf)
    foot_half = g.math('FloatClamp', Value=g.math('FloatDiv', A=limb_len, B=6.0), Minimum=4.0, Maximum=15.0)
    target = _rolled_goal(g, p['FootRoll'], ik_tf, foot_half)

    parent_delta = _parent_rotation(g, parent)
    direction = g.vector('Sub', target, root)
    rest_dir_world = g.vector('Sub', tip_rest_pos, _translation(upper_ref))
    rest_dir_live = g.math('TransformRotateVector', Transform=parent_delta, Vector=rest_dir_world)
    has_direction = g.math('FloatGreater', A=g.length(direction), B=0.001)
    axis = g.unit(g.math('VectorSelectBool', Condition=has_direction, IfTrue=direction, IfFalse=rest_dir_live))
    bone_branch = g.branch(is_2bone_active)
    g.event = bone_branch, 'False'

    # --- Branch A: 1-Bone Fixed-Length Aim-IK (rigid vanilla legs & arms, zero stretch, zero 90-deg kick flip) ---
    upper_inv = g.math('TransformInverse', Value=upper_ref)
    rest_dir_local = g.unit(g.math('TransformRotateVector', Transform=upper_inv, Vector=rest_dir_world))
    side_local = g.unit(g.math('TransformRotateVector', Transform=upper_inv, Vector='(X=0,Y=1,Z=0)'))
    ik_side = g.math('QuaternionRotateVector', Quaternion=ik_rot, Vector='(X=0,Y=1,Z=0)')
    ik_fwd = g.math('QuaternionRotateVector', Quaternion=ik_rot, Vector='(X=1,Y=0,Z=0)')
    side_ok = g.math('FloatGreater', A=g.length(g.vector('Cross', axis, ik_side)), B=0.05)
    aim_sec_dir = g.unit(g.math('VectorSelectBool', Condition=side_ok, IfTrue=ik_side, IfFalse=ik_fwd))
    safe_target_1b = g.vector('Add', root, g.scale(axis, limb_len))
    tf_1bone = _aim(g, root, safe_target_1b, aim_sec_dir, rest_dir_local, side_local)

    g.write('Bone', upper, tf_1bone)

    # --- Branch B: 2-Bone Single-Axis Hinge IK (Smooth/Sharp/Segment limbs, supports eccentric edge hinges) ---
    g.event = bone_branch, 'True'
    lower_rest = g.read('Bone', lower, initial=True, local=True)
    lower_local = _translation(lower_rest)
    tip_local = _translation(g.read('Bone', tip, initial=True, local=True))
    a = g.math('FloatMax', A=g.length(lower_local), B=0.01)
    b = g.math('FloatMax', A=g.length(tip_local), B=0.01)

    flex_local = g.math('TransformRotateVector', Transform=upper_inv, Vector=flex_vec)
    rest_tip = g.math('TransformRotateVector', Transform=lower_rest, Vector=tip_local)
    rest_chord = g.vector('Add', lower_local, rest_tip)
    # Use rest_tip (lower -> tip) first so a lateral shoulder offset on lower_local
    # never tilts the hinge axis out of the sagittal bend plane.
    hinge_tip = g.vector('Cross', flex_local, rest_tip)
    hinge_chord = g.vector('Cross', flex_local, rest_chord)
    hinge_raw = g.math('VectorSelectBool',
                       Condition=g.math('FloatGreater', A=g.length(hinge_tip), B=0.001),
                       IfTrue=hinge_tip, IfFalse=hinge_chord)
    hinge = g.unit(g.math('VectorSelectBool',
                          Condition=g.math('FloatGreater', A=g.length(hinge_raw), B=0.001),
                          IfTrue=hinge_raw, IfFalse='(X=0,Y=1,Z=0)'))
    p1_raw = g.plane(lower_local, hinge)
    p2_raw = g.plane(rest_tip, hinge)
    lateral = g.math('FloatMul', A=g.vector('Dot', lower_local, hinge), B=g.vector('Dot', rest_tip, hinge))
    sagittal = g.math('FloatMul', A=g.length(p1_raw), B=g.length(p2_raw))
    rest_square = g.math('FloatAdd', A=g.math('FloatMul', A=a, B=a), B=g.math('FloatMul', A=b, B=b))
    base = g.math('FloatAdd', A=rest_square, B=g.math('FloatMul', A=lateral, B=2))
    radius = g.math('FloatMax', A=g.math('FloatMul', A=sagittal, B=2), B=0.0001)

    # Signed rest flexion angle between lower_local and rest_tip in the hinge plane
    # (0 rad on collinear smooth/sharp limbs; >0 rad on outer-edge-hinged segment limbs).
    p1 = g.unit(p1_raw)
    p2 = g.unit(p2_raw)
    rest_cos = g.math('FloatClamp', Value=g.vector('Dot', p1, p2), Minimum=-1, Maximum=1)
    rest_sin = g.vector('Dot', g.vector('Cross', p1, p2), hinge)
    rest_mag = g.math('FloatAcos', Value=rest_cos)
    rest_angle = g.math('FloatSelectBool',
                        Condition=g.math('FloatGreaterEqual', A=rest_sin, B=0.0),
                        IfTrue=rest_mag,
                        IfFalse=g.math('FloatMul', A=rest_mag, B=-1.0))

    # Clamp flexion delta smoothly to [0 deg, 125 deg] relative to rest pose (<= 175 deg total).
    max_total_angle = g.math('FloatMin',
                             A=g.math('FloatAdd', A=rest_angle, B=math.radians(125.0)),
                             B=math.radians(175.0))
    min_total_angle = g.math('FloatMax', A=rest_angle, B=0.0)
    min_sq = g.math('FloatMax',
                    A=g.math('FloatAdd', A=base, B=g.math('FloatMul', A=radius, B=g.math('FloatCos', Value=max_total_angle))),
                    B=0.0001)
    max_sq = g.math('FloatMax',
                    A=g.math('FloatAdd', A=base, B=g.math('FloatMul', A=radius, B=g.math('FloatCos', Value=min_total_angle))),
                    B=0.0001)
    min_length = g.math('FloatSqrt', Value=min_sq)
    max_length = g.math('FloatSqrt', Value=max_sq)

    pole = _translation(g.read('Control', p['PoleControl']))
    flex_live = g.math('TransformRotateVector', Transform=parent_delta, Vector=flex_vec)
    reference = g.plane(flex_live, axis)
    alternate = g.math('TransformRotateVector', Transform=parent_delta, Vector='(X=0,Y=1,Z=0)')
    reference = g.unit(g.math('VectorSelectBool',
                              Condition=g.math('FloatGreater', A=g.length(reference), B=0.01),
                              IfTrue=reference, IfFalse=g.plane(alternate, axis)))
    requested = g.plane(g.vector('Sub', pole, root), axis)
    valid_pole = g.math('FloatGreater', A=g.length(requested), B=0.01)
    normal_side = g.math('FloatGreaterEqual', A=g.vector('Dot', requested, reference), B=-0.001)
    leg_side_ok = g.math('BoolOr', A=g.math('BoolNot', Value=is_leg), B=normal_side)
    valid_pole = g.math('BoolAnd', A=valid_pole, B=leg_side_ok)
    offset = g.unit(g.math('VectorSelectBool',
                           Condition=valid_pole,
                           IfTrue=requested, IfFalse=reference))
    normal = g.unit(g.vector('Cross', offset, axis))
    distance = g.math('FloatClamp', Value=g.length(direction), Minimum=min_length, Maximum=max_length)
    effector = g.vector('Add', root, g.scale(axis, distance))
    distance_sq = g.math('FloatMul', A=distance, B=distance)
    cosine = g.math('FloatDiv', A=g.math('FloatSub', A=distance_sq, B=base), B=radius)
    total_angle = g.math('FloatAcos', Value=g.math('FloatClamp', Value=cosine, Minimum=-1, Maximum=1))
    delta_angle = g.math('FloatSub', A=total_angle, B=rest_angle)
    bend = g.math('QuaternionFromAxisAndAngle', Axis=hinge, Angle=delta_angle)
    flexed_tip = g.math('QuaternionRotateVector', Quaternion=bend, Vector=rest_tip)
    # Aim the whole flexed limb, preserving the real outboard elbow offset.
    # The pole specifies the hinge plane. A triangle-only pole would twist the
    # shoulder when the binding elbow is offset laterally from the wrist.
    chord = g.vector('Add', lower_local, flexed_tip)
    upper_axis = g.unit(chord)
    upper_side = g.unit(g.plane(hinge, upper_axis))
    upper_transform = _aim(g, root, effector, normal, upper_axis, upper_side)
    lower_rotation = g.math('QuaternionMul', A=bend, B=_rotation(lower_rest))
    lower_local_tf = g.math('TransformMake', Translation=lower_local, Rotation=lower_rotation)
    lower_transform = g.math('TransformMakeAbsolute', 'Global', Local=lower_local_tf, Parent=upper_transform)
    g.write('Bone', upper, upper_transform)
    g.write('Bone', lower, lower_transform)
    g.event = enabled_branch, 'Completed'
    _finish_function(g, ret, mutable=True)
    return fn


def _build_fn_solve_limb_inverse(asset, lib_ctrl, fn_virtual_tip):
    """Inverse Solve (Backwards Solve) RigVM function for one limb: syncs IK Goal & Pole Vector."""
    fn, g, p, ret = _define_function(
        asset, lib_ctrl, 'SolveLimbInverse', mutable=True,
        inputs=(
            ('UpperBone', 'FName', None),
            ('LowerBone', 'FName', None),
            ('TipBone', 'FName', None),
            ('ParentBone', 'FName', None),
            ('IKControl', 'FName', None),
            ('PoleControl', 'FName', None),
            ('HasUpper', 'bool', 'True'),
            ('IsLeg', 'bool', 'True'),
            ('Flex', 'FVector', '(X=1,Y=0,Z=0)'),
        ),
    )
    upper = p['UpperBone']
    lower = p['LowerBone']
    tip = p['TipBone']
    parent = p['ParentBone']
    is_leg = p['IsLeg']
    flex_vec = p['Flex']

    outer_branch = g.branch(p['HasUpper'])

    vt = g.call(fn_virtual_tip, UpperBone=upper, LowerBone=lower, TipBone=tip, IsLeg=is_leg)
    is_2bone = (vt, 'Is2Bone')
    upper_ref = (vt, 'UpperInit')
    tip_rest_pos = (vt, 'TipPos')
    limb_len = (vt, 'LimbLen')

    upper_tf = g.read('Bone', upper)
    upper_pos = _translation(upper_tf)
    upper_rot = _rotation(upper_tf)
    upper_inv = g.math('TransformInverse', Value=upper_ref)

    bone_branch = g.branch(is_2bone)

    # --- Branch A: 1-Bone rigid limb -> virtual tip position + upper bone rotation ---
    g.event = bone_branch, 'False'
    rest_dir_world = g.vector('Sub', tip_rest_pos, _translation(upper_ref))
    rest_dir_local = g.math('TransformRotateVector', Transform=upper_inv, Vector=rest_dir_world)
    live_dir_1b = g.math('QuaternionRotateVector', Quaternion=upper_rot, Vector=rest_dir_local)
    tip_world_1b = g.vector('Add', upper_pos, live_dir_1b)
    goal_1b = g.math('TransformMake', Translation=tip_world_1b, Rotation=upper_rot)
    g.write('Control', p['IKControl'], goal_1b)

    # --- Branch B: 2-Bone bendable limb -> live tip position, lower rotation, & exact hinge-plane pole ---
    g.event = bone_branch, 'True'
    lower_tf = g.read('Bone', lower)
    tip_tf = g.read('Bone', tip)
    tip_pos = _translation(tip_tf)
    goal_2b = g.math('TransformMake', Translation=tip_pos, Rotation=_rotation(lower_tf))
    g.write('Control', p['IKControl'], goal_2b)

    parent_delta = _parent_rotation(g, parent)
    chord_vec = g.vector('Sub', tip_pos, upper_pos)
    rest_chord_live = g.math('TransformRotateVector', Transform=parent_delta, Vector=rest_dir_world)
    axis = g.unit(g.math('VectorSelectBool',
                         Condition=g.math('FloatGreater', A=g.length(chord_vec), B=0.001),
                         IfTrue=chord_vec, IfFalse=rest_chord_live))
    flex_live = g.math('TransformRotateVector', Transform=parent_delta, Vector=flex_vec)
    flex_proj = g.plane(flex_live, axis)
    alt_live = g.math('TransformRotateVector', Transform=parent_delta, Vector='(X=0,Y=1,Z=0)')
    flex_dir = g.unit(g.math('VectorSelectBool',
                             Condition=g.math('FloatGreater', A=g.length(flex_proj), B=0.01),
                             IfTrue=flex_proj, IfFalse=g.plane(alt_live, axis)))

    lower_rest = g.read('Bone', lower, initial=True, local=True)
    tip_local = _translation(g.read('Bone', tip, initial=True, local=True))
    rest_tip = g.math('TransformRotateVector', Transform=lower_rest, Vector=tip_local)
    flex_local = g.math('TransformRotateVector', Transform=upper_inv, Vector=flex_vec)
    hinge_raw = g.vector('Cross', flex_local, rest_tip)
    hinge_local = g.unit(g.math('VectorSelectBool',
                                Condition=g.math('FloatGreater', A=g.length(hinge_raw), B=0.001),
                                IfTrue=hinge_raw, IfFalse='(X=0,Y=1,Z=0)'))
    hinge_world = g.math('QuaternionRotateVector', Quaternion=upper_rot, Vector=hinge_local)
    offset = g.vector('Cross', axis, hinge_world)
    offset_len = g.length(offset)
    offset_ok = g.math('FloatGreater', A=offset_len, B=0.001)
    min_dot = g.math('FloatMul', A=offset_len, B=-0.05)
    leg_dot_ok = g.math('BoolOr', A=g.math('BoolNot', Value=is_leg),
                        B=g.math('FloatGreaterEqual', A=g.vector('Dot', offset, flex_dir), B=min_dot))
    offset_ok = g.math('BoolAnd', A=offset_ok, B=leg_dot_ok)
    pole_dir = g.unit(g.math('VectorSelectBool', Condition=offset_ok, IfTrue=offset, IfFalse=flex_dir))
    pole_dist = g.math('FloatMul', A=limb_len, B=0.75)
    pole_pos = g.vector('Add', upper_pos, g.scale(pole_dir, pole_dist))
    g.write('Control', p['PoleControl'], g.math('TransformMake', Translation=pole_pos))

    g.event = outer_branch, 'Completed'
    _finish_function(g, ret, mutable=True)
    return fn


def _add_control(hierarchy, name, parent, type_name, visible, shape, color, size,
                 display=None, channel_kind='tr', default_value=None):
    defaults = {
        'EULER_TRANSFORM': (unreal.RigHierarchy.make_control_value_from_euler_transform, unreal.EulerTransform()),
        'BOOL': (unreal.RigHierarchy.make_control_value_from_bool, False),
        'FLOAT': (unreal.RigHierarchy.make_control_value_from_float, 0.0),
    }
    maker, fallback = defaults[type_name]
    init_val = fallback if default_value is None else default_value
    scale_vec = unreal.Vector(*size) if isinstance(size, tuple) else unreal.Vector(size, size, size)
    settings = unreal.RigControlSettings(
        control_type=getattr(unreal.RigControlType, type_name),
        animation_type=(unreal.RigControlAnimationType.ANIMATION_CONTROL if visible else
                        unreal.RigControlAnimationType.ANIMATION_CHANNEL),
        display_name=display or name,
        shape_visible=visible,
        shape_visibility=unreal.RigControlVisibility.USER_DEFINED,
        shape_name=shape,
        shape_color=unreal.LinearColor(*color),
        shape_transform=unreal.Transform(scale=scale_vec),
        group_with_parent_control=not visible,
        filtered_channels=_channels(channel_kind) if type_name == 'EULER_TRANSFORM' else [],
    )
    return hierarchy.add_control(name, parent, settings, maker(init_val), setup_undo=False)


def _shape_spec(profile: str, bone: str) -> tuple[str, tuple[float, float, float], tuple[float, float, float]]:
    """Return `(shape_name, base_scale_xyz, base_offset_xyz)` at canonical scale `S=1.0`.

    Note: UE 5.8 `DefaultGizmoLibraryNormalized` has `base_scale = 0.1` (`1.0` scale = `10 cm`),
    and MC character axes are `+X` Forward (depth), `+Y` Right (width), `+Z` Up.
    Uses cubic squares/rounded-squares/boxes so controls wrap Minecraft blocks cleanly without clipping.
    """
    if bone == 'root':
        return ('Hexagon_Thick', (10.0, 10.0, 10.0), (0.0, 0.0, 1.0))
    if profile == 'quadruped':
        if bone == 'pelvis':
            return ('RoundedSquare_Thick', (4.8, 4.8, 4.8), (0.0, 0.0, 0.0))
        if bone == 'body':
            return ('RoundedSquare_Thick', (6.8, 5.4, 5.4), (0.0, 0.0, 0.0))
        if bone == 'upper_body':
            return ('RoundedSquare_Thick', (5.2, 4.8, 4.8), (0.0, 0.0, 0.0))
        if bone == 'head':
            return ('Box_Thin', (5.4, 5.4, 5.4), (0.0, 0.0, 0.0))
        if bone in ('head_parts', 'neck'):
            return ('RoundedSquare_Thick', (5.2, 5.2, 5.2), (0.0, 0.0, 0.0))
        if 'tail' in bone:
            return ('RoundedSquare_Thick', (2.8, 2.8, 2.8), (0.0, 0.0, 0.0))
        return ('RoundedSquare_Thick', (3.6, 3.6, 3.6), (0.0, 0.0, 0.0))
    # Biped (Steve: 25-28 cm deep x 50-53 cm wide torso, 50-56 cm head cube, 25-28 cm limbs)
    if bone == 'pelvis':
        return ('RoundedSquare_Thick', (4.2, 6.6, 4.2), (0.0, 0.0, 0.0))
    if bone == 'body':
        return ('Square_Thick', (4.0, 6.2, 4.0), (0.0, 0.0, 16.0))
    if bone == 'upper_body':
        return ('RoundedSquare_Thick', (4.0, 6.2, 4.0), (0.0, 0.0, 14.0))
    if bone == 'head':
        return ('Box_Thin', (6.2, 6.2, 6.0), (0.0, 0.0, 26.0))
    if bone in ('neck', 'head_parts'):
        return ('RoundedSquare_Thick', (5.2, 5.2, 5.2), (0.0, 0.0, 0.0))
    if bone == 'arms':
        return ('RoundedSquare_Thick', (4.2, 6.6, 4.2), (0.0, 0.0, 0.0))
    return ('RoundedSquare_Thick', (3.4, 3.4, 3.4), (0.0, 0.0, 0.0))


def _ik_shape_spec(profile: str, kind: str) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Return `(ik_scale, ik_offset, pole_scale)` for `DefaultGizmoLibraryNormalized` (`1.0` = `10 cm`)."""
    if profile == 'quadruped':
        return ((4.0, 4.0, 2.8), (0.0, 0.0, 14.0), (0.95, 0.95, 0.95))
    if kind == 'arm':
        return ((3.2, 3.2, 3.0), (0.0, 0.0, 15.0), (0.95, 0.95, 0.95))
    return ((3.4, 3.4, 3.0), (0.0, 0.0, 15.0), (0.95, 0.95, 0.95))


def _build_master(asset, profile: str) -> None:
    bones_spec = QUADRUPED_BONES if profile == 'quadruped' else BIPED_BONES
    limbs_spec = QUADRUPED_LIMBS if profile == 'quadruped' else BIPED_LIMBS
    tip_bones = {spec['bones'][2] for spec in limbs_spec}
    lower_bones = {spec['bones'][1] for spec in limbs_spec}
    limb_upper_by_bone = {spec['bones'][0]: spec for spec in limbs_spec}
    driven_bones = [(name, parent, mandatory) for name, parent, mandatory in bones_spec if name not in tip_bones]

    h = asset.get_hierarchy_controller()
    existing_keys = list(asset.get_hierarchy().get_all_keys())
    if existing_keys:
        for k in reversed(existing_keys):
            h.remove_element(k, setup_undo=False)

    empty_root = unreal.RigElementKey()
    bone_keys: dict[str, unreal.RigElementKey] = {}
    for name, parent, _ in bones_spec:
        bone_keys[name] = h.add_bone(
            name, bone_keys.get(parent, empty_root), unreal.Transform(),
            transform_in_global=False, bone_type=unreal.RigBoneType.IMPORTED, setup_undo=False,
        )

    # Create FK controls (root_fk at Rig root; every other FK control under its parent bone).
    fk_keys: dict[str, unreal.RigElementKey] = {}
    for name, parent, _ in driven_bones:
        shape_name, base_scale, _ = _shape_spec(profile, name)
        ch_kind = 'all' if name == 'root' else ('hinge' if name in lower_bones else 'tr')
        parent_key = empty_root if name == 'root' else bone_keys[parent]
        fk_keys[name] = _add_control(
            h, fk_control(name), parent_key, 'EULER_TRANSFORM', True,
            shape_name, _fk_color(name), base_scale, channel_kind=ch_kind,
        )

    if profile == 'quadruped':
        _add_control(h, 'has_real_tail', fk_keys['root'], 'BOOL', False, 'None',
                     _CENTER_COLOR, 1.0, display='Has Real Tail', default_value=False)

    # Create IK + Pole controls parented under `root_fk` so moving/turning the character moves all IK goals with it!
    root_ctrl = fk_keys['root']
    for spec in limbs_spec:
        lname = spec['name']
        color = _ik_color(lname)
        ik_scale, _, pole_scale = _ik_shape_spec(profile, spec['kind'])
        goal = _add_control(
            h, ik_control(lname), root_ctrl, 'EULER_TRANSFORM', True,
            'Box_Thick', color, ik_scale, channel_kind='tr',
        )
        _add_control(
            h, pole_control(lname), root_ctrl, 'EULER_TRANSFORM', True,
            'Sphere_Solid', color, pole_scale, channel_kind='position',
        )
        _add_control(h, mode_control(lname), goal, 'BOOL', False, 'None', color, 1.0,
                     display='Use IK', default_value=True)
        if spec['foot_roll']:
            _add_control(h, roll_control(lname), goal, 'FLOAT', False, 'None', color, 1.0,
                         display='Foot Roll', default_value=0.0)

    # Clear main graph first, then rebuild local RigVM Function Library (avoids O(N^2) giant flat graphs).
    controller = asset.get_controller()
    old_nodes = list(asset.get_default_model().get_nodes())
    if old_nodes:
        controller.remove_nodes(old_nodes, setup_undo_redo=False)

    fn_lib = asset.get_or_create_local_function_library()
    lib_ctrl = asset.get_controller(fn_lib)
    for old_fn in reversed(list(fn_lib.get_functions())):
        lib_ctrl.remove_function_from_library(old_fn.get_name(), setup_undo_redo=False)

    fn_set_shape = _build_fn_set_scaled_shape(asset, lib_ctrl)
    fn_virtual_tip = _build_fn_virtual_tip_rest(asset, lib_ctrl)
    fn_setup_limb = _build_fn_setup_limb(asset, lib_ctrl, fn_virtual_tip, fn_set_shape)
    fn_solve_fwd = _build_fn_solve_limb_forward(asset, lib_ctrl, fn_virtual_tip)
    fn_solve_inv = _build_fn_solve_limb_inverse(asset, lib_ctrl, fn_virtual_tip)

    g = Graph(controller)

    # ------------------------------------------------------------------
    # 1. PrepareForExecution (Setup): auto-place offsets & auto-scale Gizmos to bound mesh
    # ------------------------------------------------------------------
    g.start('PrepareForExecution', y=0.0)
    if profile == 'quadruped':
        z0 = g.math('FloatAbs', Value=_comp(_translation(g.read('Bone', 'left_front_leg', initial=True)), 'Z'))
        z1 = g.math('FloatAbs', Value=_comp(_translation(g.read('Bone', 'left_hind_leg', initial=True)), 'Z'))
        ref_h = g.math('FloatMax', A=z0, B=z1)
        scale_f = g.math('FloatClamp', Value=g.math('FloatDiv', A=ref_h, B=62.5), Minimum=0.35, Maximum=1.8)
    else:
        z0 = g.math('FloatAbs', Value=_comp(_translation(g.read('Bone', 'left_leg', initial=True)), 'Z'))
        z1 = g.math('FloatAbs', Value=_comp(_translation(g.read('Bone', 'right_leg', initial=True)), 'Z'))
        ref_h = g.math('FloatMax', A=z0, B=z1)
        scale_f = g.math('FloatClamp', Value=g.math('FloatDiv', A=ref_h, B=75.0), Minimum=0.35, Maximum=1.8)

    for name, _, _ in driven_bones:
        g.offset(fk_control(name), g.read('Bone', name, initial=True, local=True), local=True)
        _, base_scale, base_offset = _shape_spec(profile, name)
        g.call(
            fn_set_shape, _is_exec=True, Control=fk_control(name),
            BaseScale=_vec_str(base_scale), ScaleFactor=scale_f, BaseOffset=_vec_str(base_offset),
        )

    g.lane(720.0)
    for spec in limbs_spec:
        lname = spec['name']
        upper, lower, tip = spec['bones']
        ik_scale, ik_offset, pole_scale = _ik_shape_spec(profile, spec['kind'])
        g.call(
            fn_setup_limb, _is_exec=True,
            UpperBone=upper, LowerBone=lower, TipBone=tip,
            IKControl=ik_control(lname), PoleControl=pole_control(lname),
            IsLeg=spec['kind'] == 'leg', Flex=_vec_str(spec['flex']),
            IKScale=_vec_str(ik_scale), IKOffset=_vec_str(ik_offset),
            PoleScale=_vec_str(pole_scale), ScaleFactor=scale_f,
        )

    # ------------------------------------------------------------------
    # 2. BeginExecution (Forward Solve): FK lane -> 4 modular SolveLimbForward calls
    # ------------------------------------------------------------------
    g.start('BeginExecution', y=1600.0)
    opt_presence: dict[str, tuple] = {}
    for name, _, mandatory in driven_bones:
        if mandatory:
            g.write('Bone', name, g.read('Control', fk_control(name)))
            continue
        if name == 'real_tail':
            present = g.channel('Bool', 'has_real_tail')
        else:
            present = g.has_offset(name)
        opt_presence[name] = present
        w = g.math('FloatSelectBool', Condition=present, IfTrue=1.0, IfFalse=0.0)
        g.write('Bone', name, g.read('Control', fk_control(name)), weight=w)
        # Non-limb optional bones toggle visibility directly from presence.
        if name not in limb_upper_by_bone and name not in lower_bones:
            g.set_visible(fk_control(name), present)

    g.lane(720.0)
    for spec in limbs_spec:
        lname = spec['name']
        upper, lower, tip = spec['bones']
        has_upper = True if spec['mandatory'] else opt_presence[upper]
        roll_val = g.channel('Float', roll_control(lname)) if spec['foot_roll'] else 0.0
        g.call(
            fn_solve_fwd, _is_exec=True,
            UpperBone=upper, LowerBone=lower, TipBone=tip, ParentBone=spec['parent'],
            UpperFKControl=fk_control(upper), LowerFKControl=fk_control(lower),
            IKControl=ik_control(lname), PoleControl=pole_control(lname),
            ModeControl=mode_control(lname),
            HasUpper=has_upper, IsLeg=spec['kind'] == 'leg',
            Flex=_vec_str(spec['flex']), FootRoll=roll_val,
        )

    # ------------------------------------------------------------------
    # 3. InverseExecution (Backwards Solve): lossless bone -> FK + 4 modular SolveLimbInverse calls
    # ------------------------------------------------------------------
    g.start('InverseExecution', y=3200.0)
    for name, _, mandatory in driven_bones:
        # The native animation loader evaluates inverse solve without Sequencer
        # channel defaults. Capture the zero-offset tail even when its species
        # flag is unavailable here. Forward solve still uses that flag.
        if mandatory or name == 'real_tail':
            g.write('Control', fk_control(name), g.read('Bone', name))
        else:
            present = g.has_offset(name)
            w = g.math('FloatSelectBool', Condition=present, IfTrue=1.0, IfFalse=0.0)
            g.write('Control', fk_control(name), g.read('Bone', name), weight=w)

    g.lane(720.0)
    for spec in limbs_spec:
        lname = spec['name']
        upper, lower, tip = spec['bones']
        has_upper = True if spec['mandatory'] else g.has_offset(upper)
        g.call(
            fn_solve_inv, _is_exec=True,
            UpperBone=upper, LowerBone=lower, TipBone=tip, ParentBone=spec['parent'],
            IKControl=ik_control(lname), PoleControl=pole_control(lname),
            HasUpper=has_upper, IsLeg=spec['kind'] == 'leg',
            Flex=_vec_str(spec['flex']),
        )
        if spec['foot_roll']:
            g.execute('SetControlFloat', Control=roll_control(lname), FloatValue=0.0)


def ensure_body_rig(profile: str = 'biped', *, destination: str | None = None, rebuild: bool = False):
    """Ensure fixed shared `CR_MC_Biped` or `CR_MC_Quadruped` master asset exists (non-destructive by default)."""
    if unreal is None:
        raise RuntimeError('ensure_body_rig requires Unreal Editor')
    dst = destination or rig_path_for(profile)
    library = unreal.EditorAssetLibrary
    if library.does_asset_exist(dst) and not rebuild:
        asset = unreal.load_asset(dst)
        if isinstance(asset, unreal.ControlRigBlueprint):
            actual = str(library.get_metadata_tag(asset, VERSION_TAG) or '').strip()
            if actual != VERSION:
                _warn_body(
                    f'身体母版绑定 {dst} 版本为 {actual or "未标记"}（当前推荐版本 v{VERSION}）。'
                    '未自动覆盖，如需更新请调用 ensure_body_rig(..., rebuild=True)。'
                )
            return asset

    library.make_directory(dst.rsplit('/', 1)[0])
    existed = library.does_asset_exist(dst)
    asset = unreal.load_asset(dst) if existed else unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(dst)
    if not isinstance(asset, unreal.ControlRigBlueprint):
        raise RuntimeError(f'无法创建身体绑定母版: {dst}')

    editors = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    editors.close_all_editors_for_asset(asset)
    asset.set_auto_vm_recompile(False)
    try:
        _build_master(asset, profile)
    finally:
        asset.set_auto_vm_recompile(True)
    editors.open_editor_for_assets([asset])
    try:
        asset.recompile_vm()
    finally:
        editors.close_all_editors_for_asset(asset)
    library.set_metadata_tag(asset, VERSION_TAG, VERSION)
    if not library.save_loaded_asset(asset):
        raise RuntimeError(f'无法保存身体绑定母版: {dst}')
    return asset
