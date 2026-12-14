"""Build the shared native ControlRigPhysics overlay. No Python runs per frame.

UE 5.8 generator constraints (when rebuilding CR_MC_PhysicsOverlay):
- `ControlRigBlueprint.add_member_variable` takes reflected type paths (e.g.
  `/Script/Engine.PhysicsAsset`), not `UPhysicsAsset*`.
- Read actual members via `get_member_variables()` (`list_member_variable_names()`
  can report stale declarations).
- Never call `suspend_notifications(True)` during node removal/rebuild; use
  `set_auto_vm_recompile(False)` and the open/recompile/save flow.
- Keep native PA joint-drive units in Follow and native PA linear locks / angular
  limits in Ragdoll (do not replace PA joints with linear springs).
- Guard zero-delta Step evaluations so repeated same-time evaluation preserves
  velocity history.
- Persist both track settings overrides and editor Rig public variables, then run
  Construction and verify bodies.
"""
from __future__ import annotations

import unreal

from .body_solver import BODY_RIG_DIR, Graph, _add_control

PHYSICS_RIG_PATH = BODY_RIG_DIR + '/CR_MC_PhysicsOverlay'
VERSION_TAG = 'Mineprep.PhysicsRigVersion'
VERSION = '4'

DEFAULTS = {
    'Physics_Alpha': 1.0, 'Ragdoll': False, 'Follow_Amount': 0.5,
    'Follow_Legs': False, 'Collision_Mode': 0, 'Follow_Strength': 0.5, 'Damping': 0.5,
    'Gravity_Scale': 1.0, 'Recovery_Time': 0.35, 'Recover_In_Place': True,
    'Impulse': (0.0, 0.0, 0.0), 'Impulse_Target': 0, 'Impulse_Trigger': 0,
}
COLLISION_MODES = {'auto': 0, 'off': 1, 'static': 2}
IMPULSE_TARGETS = {'all': 0, 'body': 1, 'head': 2, 'pelvis': 3, 'arms': 4, 'legs': 5}

# Concise bilingual display names (avoiding UE-sanitized punctuation like colons/slashes/parens)
# so every parameter is immediately readable in Sequencer and AnimDetails.
_DISPLAY_NAMES = {
    'physics_settings': '物理参数 Physics',
    'Physics_Alpha': '物理权重 Alpha',
    'Ragdoll': '布娃娃 Ragdoll',
    'Follow_Amount': '接管动画幅度 Amount',
    'Follow_Legs': '腿部缓动 Legs',
    'Collision_Mode': '碰撞 Collision 0自动 1关 2静态',
    'Follow_Strength': '强度 Strength',
    'Damping': '阻尼 Damping',
    'Gravity_Scale': '重力倍率 Gravity',
    'Recovery_Time': '起身过渡 Recovery',
    'Recover_In_Place': '原地起身 InPlace Recovery',
    'Impulse': '冲量 Impulse',
    'Impulse_Target': '冲击部位 Target 0全1身2头3盆4臂5腿',
    'Impulse_Trigger': '冲量触发 Trigger',
}

# UE 5.8 AnimDetails reads raw MinimumValue/MaximumValue as UI slider bounds on Animation Channels
# regardless of LimitEnabled. Leaving them at default (0, 0) creates an undraggable zero-width slider.
_FLOAT_RANGES = {
    'Physics_Alpha': (0.0, 1.0, True, True),
    'Follow_Amount': (0.0, 1.0, True, True),
    'Follow_Strength': (0.0, 4.0, True, False),
    'Damping': (0.0, 3.0, True, False),
    'Gravity_Scale': (-2.0, 3.0, False, False),
    'Recovery_Time': (0.0, 2.0, True, False),
}
_INT_RANGES = {
    'Collision_Mode': (0, 2, True, True),
    'Impulse_Target': (0, 5, True, True),
    'Impulse_Trigger': (0, 100, True, False),
}


class PhysicsGraph(Graph):
    def __init__(self, asset):
        super().__init__(asset.get_controller())
        self.variables = {str(v.name): v for v in asset.get_member_variables()}

    def variable(self, name, value=None):
        desc = self.variables[name]
        node = self.controller.add_variable_node(
            name, desc.cpp_type, desc.cpp_type_object, value is None, desc.default_value,
            self._next_pos(is_exec=value is not None), setup_undo_redo=False,
        )
        if value is not None:
            self.wire(node, 'Value', value)
            self.wire(node, 'ExecuteContext', self.event)
            self.event = node, 'ExecuteContext'
        return node, 'Value'

    def vector_channel(self, name):
        return self.node('RigUnit_GetControlVector', Control=name, Space='LocalSpace'), 'Vector'

    def physics(self, unit, **inputs):
        node = self.node('RigUnit_' + unit, 'ControlRigPhysics', _is_exec=True, **inputs)
        self.wire(node, 'ExecuteContext', self.event)
        self.event = node, 'ExecuteContext'
        return node

    def array(self, op, array, *, type_name='FRigComponentKey', type_object=None, **inputs):
        if type_object is None and type_name == 'FRigComponentKey':
            type_object = unreal.RigComponentKey.static_struct()
        node = self.controller.add_array_node(
            getattr(unreal.RigVMOpCode, 'ARRAY_' + op), type_name, type_object,
            self._next_pos(is_exec=op == 'ITERATOR'), setup_undo_redo=False,
        )
        self.wire(node, 'Array', array)
        for pin, value in inputs.items():
            self.wire(node, pin, value)
        if node.find_pin('ExecuteContext') is not None:
            self.wire(node, 'ExecuteContext', self.event)
            self.event = node, 'ExecuteContext'
        return node

    def contains(self, array, name):
        return self.array('FIND', array, type_name='FName', Element=name), 'Success'

    def choice(self, node, pin, condition, yes, no):
        """Select with the destination's exact enum/struct type."""
        target = node.find_pin(pin)
        obj = target.get_cpp_type_object()
        value = self.select(target.get_cpp_type(), obj.get_path_name() if obj else '', condition, yes, no)
        self.wire(node, pin, value)
        return value

    def select(self, cpp_type, path, condition, yes, no):
        select = self.controller.add_if_node(
            cpp_type, path,
            self._next_pos(is_exec=False), setup_undo_redo=False,
        )
        self.wire(select, 'Condition', condition)
        self.wire(select, 'True', yes)
        self.wire(select, 'False', no)
        return select, 'Result'


def _build(asset):
    controller = asset.get_controller()
    nodes = list(asset.get_default_model().get_nodes())
    if nodes:
        controller.remove_nodes(nodes, setup_undo_redo=False)
    hierarchy = asset.get_hierarchy_controller()
    for key in reversed(asset.get_hierarchy().get_all_keys()):
        hierarchy.remove_element(key, setup_undo=False)
    # ListMemberVariableNames also includes stale VM declarations after edits.
    # Remove actual Blueprint members and verify names when recreating them.
    for variable in asset.get_member_variables():
        if not asset.remove_member_variable(variable.name):
            raise RuntimeError('无法移除旧物理绑定变量: ' + str(variable.name))

    # AddMemberVariable expects reflected type paths, not C++ class names.
    variables = (
        ('PhysicsAsset', '/Script/Engine.PhysicsAsset', True, 'None'),
        ('BodyMask', 'TArray</Script/ControlRig.RigElementKey>', True, '()'),
        ('AnchorBones', 'TArray<FName>', True, '()'),
        ('RootBone', '/Script/ControlRig.RigElementKey', True, '(Type=Bone,Name="root")'),
        ('AnchorKey', '/Script/ControlRig.RigElementKey', True, '(Type=Bone,Name="pelvis")'),
        ('LegBones', 'TArray<FName>', True, '()'),
        ('LegMask', 'TArray</Script/ControlRig.RigElementKey>', True, '()'),
        ('BodyImpulseBones', 'TArray<FName>', True, '()'),
        ('HeadImpulseBones', 'TArray<FName>', True, '()'),
        ('PelvisImpulseBones', 'TArray<FName>', True, '()'),
        ('ArmImpulseBones', 'TArray<FName>', True, '()'),
        ('CollisionBones', 'TArray<FName>', True, '()'),
        ('NoCollisionA', 'TArray<FName>', True, '()'),
        ('NoCollisionB', 'TArray<FName>', True, '()'),
        ('HingeBones', 'TArray<FName>', True, '()'),
        ('HingeData', 'TArray</Script/ControlRigPhysics.RigPhysicsJointData>', True, '()'),
        ('EnableWorldCollision', 'bool', True, 'True'),
        ('SelfCollision', 'bool', True, 'True'),
        ('SettingsOffset', '/Script/CoreUObject.Vector', True, '(X=0.000000,Y=0.000000,Z=235.000000)'),
        ('ResetSerial', 'float', True, '0'),
        ('Bodies', 'TArray</Script/ControlRig.RigComponentKey>', False, '()'),
        ('SimControls', 'TArray</Script/ControlRig.RigComponentKey>', False, '()'),
        ('Joints', 'TArray</Script/ControlRig.RigComponentKey>', False, '()'),
        ('LastTime', 'float', False, '-1'),
        ('LastReset', 'float', False, '-1'),
        ('LastRagdoll', 'bool', False, 'False'),
        ('RecoveryElapsed', 'float', False, '-1'),
        ('LandingOffset', '/Script/CoreUObject.Vector', False, '(X=0,Y=0,Z=0)'),
        ('LastImpulseTrigger', 'int32', False, '0'),
        ('Ready', 'bool', False, 'False'),
        ('LegInput', 'TArray</Script/CoreUObject.Transform>', False, '()'),
        ('BodyInput', 'TArray</Script/CoreUObject.Transform>', False, '()'),
        ('LastVisible', 'TArray</Script/CoreUObject.Transform>', False, '()'),
        ('LastWorld', '/Script/CoreUObject.Transform', False, ''),
        ('LastOrigin', '/Script/CoreUObject.Vector', False, '(X=0,Y=0,Z=0)'),
    )
    for name, cpp_path, public, default in variables:
        if str(asset.add_member_variable(name, cpp_path, public, False, default)) != name:
            raise RuntimeError('无法创建物理绑定设置: ' + name)

    root = _add_control(
        hierarchy, 'physics_settings', unreal.RigElementKey(), 'EULER_TRANSFORM', True,
        'Gear_Thick', (0.65, 0.3, 1.0, 1.0), 2.5,
        display=_DISPLAY_NAMES['physics_settings'], channel_kind='position',
    )
    for name, default in DEFAULTS.items():
        disp = _DISPLAY_NAMES.get(name, name.replace('_', ' '))
        if name in _INT_RANGES:
            lo, hi, clamp_lo, clamp_hi = _INT_RANGES[name]
            settings = unreal.RigControlSettings(
                control_type=unreal.RigControlType.INTEGER,
                animation_type=unreal.RigControlAnimationType.ANIMATION_CHANNEL,
                display_name=disp,
                shape_visibility=unreal.RigControlVisibility.USER_DEFINED,
                shape_visible=False, group_with_parent_control=True,
                limit_enabled=[unreal.RigControlLimitEnabled(clamp_lo, clamp_hi)],
                minimum_value=unreal.RigHierarchy.make_control_value_from_int(lo),
                maximum_value=unreal.RigHierarchy.make_control_value_from_int(hi),
            )
            hierarchy.add_control(name, root, settings,
                                  unreal.RigHierarchy.make_control_value_from_int(default), setup_undo=False)
        elif isinstance(default, tuple):
            settings = unreal.RigControlSettings(
                control_type=unreal.RigControlType.POSITION,
                animation_type=unreal.RigControlAnimationType.ANIMATION_CHANNEL,
                display_name=disp,
                shape_visibility=unreal.RigControlVisibility.USER_DEFINED,
                shape_visible=False, group_with_parent_control=True,
                limit_enabled=[unreal.RigControlLimitEnabled(False, False)] * 3,
                minimum_value=unreal.RigHierarchy.make_control_value_from_vector(unreal.Vector(-1000.0, -1000.0, -1000.0)),
                maximum_value=unreal.RigHierarchy.make_control_value_from_vector(unreal.Vector(1000.0, 1000.0, 1000.0)),
            )
            hierarchy.add_control(
                name, root, settings,
                unreal.RigHierarchy.make_control_value_from_vector(unreal.Vector(*default)),
                setup_undo=False,
            )
        elif isinstance(default, bool):
            _add_control(hierarchy, name, root, 'BOOL', False, 'None', (0.65, 0.3, 1.0, 1.0), 1.0,
                         display=disp, default_value=default)
        else:
            lo, hi, clamp_lo, clamp_hi = _FLOAT_RANGES[name]
            settings = unreal.RigControlSettings(
                control_type=unreal.RigControlType.FLOAT,
                animation_type=unreal.RigControlAnimationType.ANIMATION_CHANNEL,
                display_name=disp,
                shape_visibility=unreal.RigControlVisibility.USER_DEFINED,
                shape_visible=False, group_with_parent_control=True,
                limit_enabled=[unreal.RigControlLimitEnabled(clamp_lo, clamp_hi)],
                minimum_value=unreal.RigHierarchy.make_control_value_from_float(lo),
                maximum_value=unreal.RigHierarchy.make_control_value_from_float(hi),
            )
            hierarchy.add_control(name, root, settings,
                                  unreal.RigHierarchy.make_control_value_from_float(float(default)), setup_undo=False)

    g = PhysicsGraph(asset)
    g.start('PrepareForExecution', y=0)
    g.execute('HierarchyImportFromSkeleton', bIncludeCurves=True, bIncludeVirtualBones=False)
    # Position the purple settings gizmo above the character so it never overlaps root_fk at origin.
    g.offset('physics_settings', g.math('TransformMake', Translation=g.variable('SettingsOffset')), local=False)
    owner = '(Type=Control,Name="physics_settings")'
    spawn = g.physics(
        'SpawnPhysicsSolver', Owner=owner,
        SolverSettings__SimulationSpace='World', SolverSettings__CollisionSpace='World',
        SolverSettings__FixedTimeStep=1 / 120,
        SolverSettings__MaxTimeSteps=8,
    )
    g.choice(spawn, 'SolverSettings.WorldCollisionType', g.variable('EnableWorldCollision'), 'Static', 'None')
    solver_key = spawn, 'PhysicsSolverComponentKey'
    # An unconfigured editor preview is valid and must not try to instantiate a null PA.
    count = g.array('GET_NUM', g.variable('AnchorBones'), type_name='FName')
    g.branch(g.math('IntGreater', A=(count, 'Num'), B=0))
    imported = g.physics(
        'HierarchyInstantiateFromPhysicsAsset', PhysicsSolverComponentKey=solver_key,
        PhysicsAsset=g.variable('PhysicsAsset'), BonesToUse=g.variable('BodyMask'),
        bMakeHelperBodies=False, bEnableDrives=False,
        bAddSimSpaceControl=True, bAddParentSpaceControl=False,
        SimSpaceControlData__LinearStrength=4, SimSpaceControlData__AngularStrength=4,
    )
    for var, output in (('Bodies', 'PhysicsBodyComponentKeys'), ('SimControls', 'SimSpaceControlComponentKeys'),
                        ('Joints', 'PhysicsJointComponentKeys')):
        g.variable(var, (imported, output))
    pairs = g.array('ITERATOR', g.variable('NoCollisionA'), type_name='FName')
    other = g.array('GET_AT_INDEX', g.variable('NoCollisionB'), type_name='FName', Index=(pairs, 'Index'))
    g.physics(
        'HierarchyDisableCollisionBetween',
        PhysicsBodyComponentKey1__ElementKey__Name=(pairs, 'Element'),
        PhysicsBodyComponentKey2__ElementKey__Name=(other, 'Element'),
    )
    g.event = pairs, 'Completed'
    joints = g.array('ITERATOR', (imported, 'PhysicsJointComponentKeys'))
    joint_name = joints, 'Element.ElementKey.Name'
    found = g.array('FIND', g.variable('HingeBones'), type_name='FName', Element=joint_name)
    g.branch((found, 'Success'))
    data = g.array('GET_AT_INDEX', g.variable('HingeData'),
                   type_name='FRigPhysicsJointData', type_object=unreal.RigPhysicsJointData.static_struct(),
                   Index=(found, 'Index'))
    g.physics('HierarchySetJointData', PhysicsJointComponentKey=(joints, 'Element'), JointData=(data, 'Element'))
    g.event = joints, 'Completed'
    joints = g.array('ITERATOR', (imported, 'PhysicsJointComponentKeys'))
    original = g.node('RigUnit_HierarchyGetJointData', 'ControlRigPhysics',
                      PhysicsJointComponentKey=(joints, 'Element'))
    adjusted = g.physics('HierarchySetJointData', PhysicsJointComponentKey=(joints, 'Element'))
    # Keep the native PA joints, including their linear locks. Ragdoll must not
    # contain a drive that continuously tries to reposition the articulation.
    for pin in adjusted.find_pin('JointData').get_sub_pins():
        field = pin.get_name()
        if field == 'bDisableCollision':
            g.wire(adjusted, 'JointData.' + field, True)
        else:
            g.wire(adjusted, 'JointData.' + field, (original, 'JointData.' + field))

    g.start('BeginExecution', y=1900)
    ragdoll = g.channel('Bool', 'Ragdoll')
    follow_legs = g.channel('Bool', 'Follow_Legs')
    mode = g.channel('Integer', 'Collision_Mode')
    follow_weight = g.math('FloatClamp', Value=g.channel('Float', 'Follow_Amount'), Minimum=0, Maximum=1)
    strength = g.math('FloatMax', A=g.channel('Float', 'Follow_Strength'), B=0)
    damping = g.math('FloatMax', A=g.channel('Float', 'Damping'), B=0)
    gravity_scale = g.channel('Float', 'Gravity_Scale')
    recovery_dur = g.math('FloatMax', A=g.channel('Float', 'Recovery_Time'), B=0)
    recover_in_place = g.channel('Bool', 'Recover_In_Place')
    impulse = g.vector_channel('Impulse')
    impulse_target = g.channel('Integer', 'Impulse_Target')
    impulse_trigger = g.channel('Integer', 'Impulse_Trigger')
    alpha = g.math('FloatClamp', Value=g.channel('Float', 'Physics_Alpha'), Minimum=0, Maximum=1)

    now = g.node('RigVMFunction_GetAbsoluteTime', 'RigVM'), 'Result'
    elapsed = g.math('FloatSub', A=now, B=g.variable('LastTime'))
    reverse = g.math('FloatLess', A=elapsed, B=-0.00001)
    gap = g.math('FloatGreater', A=elapsed, B=1 / 12)
    reset_changed = g.math('FloatNotEquals', A=g.variable('ResetSerial'), B=g.variable('LastReset'))
    leaving_ragdoll = g.math('BoolAnd', A=g.variable('LastRagdoll'), B=g.math('BoolNot', Value=ragdoll))
    has_recovery = g.math('FloatGreater', A=recovery_dur, B=0.001)
    instant_leave = g.math('BoolAnd', A=leaving_ragdoll, B=g.math('BoolNot', Value=has_recovery))
    smooth_leave = g.math('BoolAnd', A=leaving_ragdoll, B=has_recovery)
    origin = g.node('RigUnit_ToWorldSpace_Location'), 'World'
    travel = g.length(g.vector('Sub', origin, g.variable('LastOrigin')))
    teleport = g.math('FloatGreater', A=travel, B=100)
    reset = g.math('BoolOr', A=g.math('BoolOr', A=reverse, B=gap),
                   B=g.math('BoolOr', A=reset_changed, B=g.math('BoolOr', A=instant_leave, B=teleport)))
    forward = g.math('FloatGreater', A=elapsed, B=0.00001)
    dt = g.math('FloatSelectBool', Condition=reset, IfTrue=1 / 30,
                IfFalse=g.math('FloatSelectBool', Condition=forward, IfTrue=elapsed, IfFalse=-1))
    ready = g.math('BoolAnd', A=g.math('BoolNot', Value=reset),
                   B=g.math('BoolOr', A=g.variable('Ready'), B=forward))
    effective_alpha = g.math('FloatSelectBool', Condition=ready, IfTrue=alpha, IfFalse=0)
    entering = g.math('BoolAnd', A=ready, B=g.math('BoolAnd', A=ragdoll,
                      B=g.math('BoolNot', Value=g.variable('LastRagdoll'))))
    current_world = g.node('RigUnit_ToWorldSpace_Transform'), 'World'

    # In-place recovery: capture horizontal XY delta from input anchor to ragdoll anchor on smooth_leave,
    # then shift RootBone before capturing LegInput/BodyInput so the character rises right where it landed.
    anim_anchor_node = g.node('RigUnit_GetTransform', Item=g.variable('AnchorKey'), Space='GlobalSpace', bInitial=False)
    rag_anchor_node = g.node('RigUnit_HierarchyGetPhysicsBodyTransform', 'ControlRigPhysics',
                             PhysicsBodyComponentKey__ElementKey=g.variable('AnchorKey'))
    raw_delta = g.vector('Sub', (rag_anchor_node, 'Transform.Translation'), (anim_anchor_node, 'Transform.Translation'))
    captured_xy = g.math('VectorMake', X=(raw_delta[0], 'Result.X'), Y=(raw_delta[0], 'Result.Y'), Z=0.0)
    not_ragdoll = g.math('BoolNot', Value=ragdoll)
    not_reset = g.math('BoolNot', Value=reset)
    want_capture = g.math('BoolAnd', A=g.math('BoolAnd', A=recover_in_place, B=smooth_leave),
                          B=g.math('BoolAnd', A=ready, B=not_reset))
    keep_existing = g.math('BoolAnd', A=g.math('BoolAnd', A=recover_in_place, B=not_reset),
                           B=g.math('BoolAnd', A=ready, B=g.math('BoolOr', A=not_ragdoll, B=entering)))
    kept_or_zero = g.math('VectorSelectBool', Condition=keep_existing,
                          IfTrue=g.variable('LandingOffset'), IfFalse='(X=0,Y=0,Z=0)')
    active_offset = g.math('VectorSelectBool', Condition=want_capture, IfTrue=captured_xy, IfFalse=kept_or_zero)
    shift_seq = g.node('RigVMFunction_Sequence', 'RigVM', _is_exec=True)
    g.wire(shift_seq, 'ExecuteContext', g.event)
    g.event = shift_seq, 'A'
    g.branch(g.math('FloatGreater', A=g.length(active_offset), B=0.001))
    root_tf_node = g.node('RigUnit_GetTransform', Item=g.variable('RootBone'), Space='GlobalSpace', bInitial=False)
    shifted_pos = g.vector('Add', (root_tf_node, 'Transform.Translation'), active_offset)
    shifted_root = g.math('TransformMake', Translation=shifted_pos,
                          Rotation=(root_tf_node, 'Transform.Rotation'),
                          Scale=(root_tf_node, 'Transform.Scale3D'))
    g.execute('SetTransform', Item=g.variable('RootBone'), Value=shifted_root,
              Space='GlobalSpace', bPropagateToChildren=True)
    g.event = shift_seq, 'B'

    leg_input = g.node('RigUnit_GetTransformItemArray', Items=g.variable('LegMask'))
    g.variable('LegInput', (leg_input, 'Transforms'))
    body_input = g.node('RigUnit_GetTransformItemArray', Items=g.variable('BodyMask'))
    g.variable('BodyInput', (body_input, 'Transforms'))

    # Smooth powered recovery timer when exiting Ragdoll with Recovery_Time > 0.
    prev_rec = g.variable('RecoveryElapsed')
    in_rec = g.math('FloatGreaterEqual', A=prev_rec, B=0.0)
    advanced_rec = g.math('FloatSelectBool', Condition=forward,
                          IfTrue=g.math('FloatAdd', A=prev_rec, B=elapsed), IfFalse=prev_rec)
    rec_done = g.math('FloatGreaterEqual', A=advanced_rec, B=recovery_dur)
    continued_rec = g.math('FloatSelectBool',
                           Condition=g.math('BoolAnd', A=in_rec, B=g.math('BoolNot', Value=rec_done)),
                           IfTrue=advanced_rec, IfFalse=-1.0)
    started_or_cont = g.math('FloatSelectBool', Condition=smooth_leave, IfTrue=0.0, IfFalse=continued_rec)
    cancel_rec = g.math('BoolOr', A=reset, B=g.math('BoolOr', A=ragdoll, B=g.math('BoolNot', Value=ready)))
    next_rec = g.math('FloatSelectBool', Condition=cancel_rec, IfTrue=-1.0, IfFalse=started_or_cont)
    recovering = g.math('FloatGreaterEqual', A=next_rec, B=0.0)
    safe_dur = g.math('FloatMax', A=recovery_dur, B=0.001)
    rec_u = g.math('FloatClamp', Value=g.math('FloatDiv', A=next_rec, B=safe_dur), Minimum=0.0, Maximum=1.0)
    rec_s = g.math('FloatMul', A=g.math('FloatMul', A=rec_u, B=rec_u),
                   B=g.math('FloatSub', A=3.0, B=g.math('FloatMul', A=2.0, B=rec_u)))

    # Edge-triggered one-shot VelocityChange impulse (immune to linear curve interpolation).
    impulse_changed = g.math('IntNotEquals', A=impulse_trigger, B=g.variable('LastImpulseTrigger'))
    impulse_active = g.math('IntGreater', A=impulse_trigger, B=0)
    impulse_nonzero = g.math('FloatGreater', A=g.length(impulse), B=0.001)
    fire_impulse = g.math(
        'BoolAnd',
        A=g.math('BoolAnd', A=ready, B=not_reset),
        B=g.math('BoolAnd', A=impulse_changed, B=g.math('BoolAnd', A=impulse_active, B=impulse_nonzero)),
    )

    auto = g.math('IntEquals', A=mode, B=0)
    static = g.math('IntEquals', A=mode, B=2)
    contact = g.math('BoolOr', A=static, B=g.math('BoolAnd', A=auto, B=g.math('BoolOr', A=ragdoll, B=recovering)))
    lin_damp = g.math('FloatSelectBool', Condition=ragdoll, IfTrue=0.2,
                      IfFalse=g.math('FloatSelectBool', Condition=recovering,
                                     IfTrue=g.math('FloatLerp', A=0.2, B=0.01, T=rec_s), IfFalse=0.01))
    ang_damp = g.math('FloatSelectBool', Condition=ragdoll, IfTrue=0.5,
                      IfFalse=g.math('FloatSelectBool', Condition=recovering,
                                     IfTrue=g.math('FloatLerp', A=0.5, B=0.01, T=rec_s), IfFalse=0.01))
    not_recovering = g.math('BoolNot', Value=recovering)
    loop = g.array('ITERATOR', g.variable('Bodies'))
    body = loop, 'Element'
    name = loop, 'Element.ElementKey.Name'
    anchored = g.contains(g.variable('AnchorBones'), name)
    is_leg = g.contains(g.variable('LegBones'), name)
    fixed_leg = g.math('BoolAnd', A=is_leg, B=g.math('BoolNot', Value=follow_legs))
    pinned_or_anchor = g.math('BoolOr', A=anchored, B=fixed_leg)
    kinematic = g.math('BoolAnd', A=g.math('BoolAnd', A=not_ragdoll, B=not_recovering), B=pinned_or_anchor)
    movement = g.physics('HierarchySetPhysicsBodyMovementType', PhysicsBodyComponentKey=body)
    g.choice(movement, 'MovementType', kinematic, 'Kinematic', 'Simulated')
    follow_target = g.math('FloatSelectBool', Condition=pinned_or_anchor, IfTrue=0, IfFalse=follow_weight)
    rec_weight = g.math('FloatLerp', A=1.0, B=follow_target, T=rec_s)
    body_weight = g.math('FloatSelectBool', Condition=ragdoll, IfTrue=1.0,
                         IfFalse=g.math('FloatSelectBool', Condition=recovering, IfTrue=rec_weight, IfFalse=follow_target))
    g.physics('HierarchySetPhysicsBodyPhysicsBlendWeight', PhysicsBodyComponentKey=body, PhysicsBlendWeight=body_weight)
    g.physics('HierarchySetPhysicsBodyDamping', PhysicsBodyComponentKey=body,
              LinearDamping=lin_damp, AngularDamping=ang_damp)
    g.physics('HierarchySetPhysicsBodyGravityMultiplier', PhysicsBodyComponentKey=body,
              GravityMultiplier=gravity_scale)
    collision = g.physics('HierarchySetPhysicsBodyCollisionType', PhysicsBodyComponentKey=body)
    allowed = g.math('BoolAnd', A=contact, B=g.contains(g.variable('CollisionBones'), name))
    g.choice(collision, 'CollisionType', allowed, 'PhysicsOnly', 'NoCollision')
    g.event = loop, 'Completed'

    drive_scale = g.math('FloatSelectBool', Condition=recovering,
                         IfTrue=g.math('FloatLerp', A=0.25, B=1.0, T=rec_s), IfFalse=1.0)
    eff_strength = g.math('FloatMul', A=strength, B=drive_scale)
    controls = g.array('ITERATOR', g.variable('SimControls'))
    g.physics('HierarchySetControlData', PhysicsControlComponentKey=(controls, 'Element'),
              ControlData__bEnabled=not_ragdoll,
              ControlData__LinearStrength=g.math('FloatMul', A=eff_strength, B=4),
              ControlData__AngularStrength=g.math('FloatMul', A=eff_strength, B=4),
              ControlData__LinearDampingRatio=damping, ControlData__AngularDampingRatio=damping)
    g.event = controls, 'Completed'
    joints = g.array('ITERATOR', g.variable('Joints'))
    drive = g.node('RigUnit_MakeArticulationDriveData', 'ControlRigPhysics',
                   bEnableAngularDrive=not_ragdoll, AngularDriveMode='TwistAndSwing',
                   AngularStrength=g.math('FloatMul', A=eff_strength, B=8),
                   AngularDampingRatio=damping)
    g.physics('HierarchySetJointDriveData', PhysicsJointComponentKey=(joints, 'Element'),
              DriveData=(drive, 'DriveData'))
    g.event = joints, 'Completed'

    g.lane(900)
    main = g.node('RigVMFunction_Sequence', 'RigVM', _is_exec=True)
    g.wire(main, 'ExecuteContext', g.event)
    g.event = main, 'A'
    advance = g.branch(g.math('BoolOr', A=reset, B=g.math('BoolOr', A=forward, B=entering)))
    sequence = g.node('RigVMFunction_Sequence', 'RigVM', _is_exec=True)
    g.wire(sequence, 'ExecuteContext', g.event)
    g.event = sequence, 'A'
    g.branch(entering)
    # Two tracking-only samples initialize ragdoll from the visible follow pose
    # and its velocity. No physics time is integrated by either sample.
    for previous in (True, False):
        transition = g.array('ITERATOR', g.variable('BodyMask'), type_name='FRigElementKey',
                             type_object=unreal.RigElementKey.static_struct())
        if previous:
            values = g.array('GET_AT_INDEX', g.variable('LastVisible'), type_name='FTransform',
                             type_object=unreal.Transform.static_struct(), Index=(transition, 'Index'))
            pose = values, 'Element'
        else:
            raw = g.node('RigUnit_HierarchyGetPhysicsBodyTransform', 'ControlRigPhysics',
                         PhysicsBodyComponentKey__ElementKey=(transition, 'Element'))
            pose = raw, 'Transform'
        old_world_pose = g.math('TransformMakeAbsolute', 'Global', Local=pose, Parent=g.variable('LastWorld'))
        pose = g.math('TransformMakeRelative', 'Local', Global=old_world_pose, Parent=current_world)
        if not previous:
            values = g.array('GET_AT_INDEX', g.variable('BodyInput'), type_name='FTransform',
                             type_object=unreal.Transform.static_struct(), Index=(transition, 'Index'))
            name = transition, 'Element.Name'
            pinned_leg = g.math('BoolAnd', A=g.contains(g.variable('LegBones'), name),
                                B=g.math('BoolNot', Value=follow_legs))
            fixed = g.math('BoolOr', A=g.contains(g.variable('AnchorBones'), name), B=pinned_leg)
            amount = g.math('FloatSelectBool', Condition=fixed, IfTrue=0,
                            IfFalse=g.math('FloatMul', A=follow_weight, B=alpha))
            pose = g.math('TransformLerp', A=(values, 'Element'), B=pose, T=amount)
        g.execute('SetTransform', Item=(transition, 'Element'), Value=pose, bPropagateToChildren=True)
        g.event = transition, 'Completed'
        g.physics('StepPhysicsSolver1', PhysicsSolverComponentKey=solver_key,
                  DeltaTimeOverride=g.math('FloatClamp', Value=elapsed, Minimum=1 / 120, Maximum=1 / 12),
                  Alpha=0, bTrackVelocitiesDuringPassThrough=True)
    g.event = sequence, 'B'
    # Queue one-shot VelocityChange impulse AFTER Alpha=0 tracking passes (which clear queued forces).
    # Multiply by ComponentTM.Scale3D to cancel UE's InverseTransformVector / TransformVectorNoScale asymmetry.
    pre_step = g.node('RigVMFunction_Sequence', 'RigVM', _is_exec=True)
    g.wire(pre_step, 'ExecuteContext', g.event)
    g.event = pre_step, 'A'
    g.branch(fire_impulse)
    scaled_impulse = g.math('VectorMul', A=impulse, B=(current_world[0], 'World.Scale3D'))
    imp_loop = g.array('ITERATOR', g.variable('Bodies'))
    imp_name = imp_loop, 'Element.ElementKey.Name'
    hit_all = g.math('IntEquals', A=impulse_target, B=0)
    hit_body = g.math('BoolAnd', A=g.math('IntEquals', A=impulse_target, B=1),
                      B=g.contains(g.variable('BodyImpulseBones'), imp_name))
    hit_head = g.math('BoolAnd', A=g.math('IntEquals', A=impulse_target, B=2),
                      B=g.contains(g.variable('HeadImpulseBones'), imp_name))
    hit_pelvis = g.math('BoolAnd', A=g.math('IntEquals', A=impulse_target, B=3),
                        B=g.contains(g.variable('PelvisImpulseBones'), imp_name))
    hit_arms = g.math('BoolAnd', A=g.math('IntEquals', A=impulse_target, B=4),
                      B=g.contains(g.variable('ArmImpulseBones'), imp_name))
    hit_legs = g.math('BoolAnd', A=g.math('IntEquals', A=impulse_target, B=5),
                      B=g.contains(g.variable('LegBones'), imp_name))
    hit_any = g.math(
        'BoolOr',
        A=g.math('BoolOr', A=hit_all, B=g.math('BoolOr', A=hit_body, B=hit_head)),
        B=g.math('BoolOr', A=hit_pelvis, B=g.math('BoolOr', A=hit_arms, B=hit_legs)),
    )
    g.branch(hit_any)
    g.physics(
        'HierarchyAddPhysicsBodyForce',
        PhysicsBodyComponentKey=(imp_loop, 'Element'),
        ForceAndTorque__LocationSpace='Body',
        ForceAndTorque__ForceAndTorqueSpace='World',
        ForceAndTorque__Type='VelocityChange',
        ForceAndTorque__Linear=scaled_impulse,
        Name='MineprepImpulse',
    )
    g.event = imp_loop, 'Completed'
    g.event = pre_step, 'B'
    # Avoid Chaos fixed-step rewind (< FixedTimeStep = 1/120) wiping same-frame impulses on Ragdoll entry.
    entering_dt = g.math('FloatSelectBool', Condition=fire_impulse, IfTrue=dt, IfFalse=1 / 120)
    step_dt = g.math('FloatSelectBool', Condition=entering, IfTrue=entering_dt, IfFalse=dt)
    g.physics('StepPhysicsSolver1', PhysicsSolverComponentKey=solver_key, DeltaTimeOverride=step_dt,
              Alpha=effective_alpha, bTrackVelocitiesDuringPassThrough=g.math('BoolNot', Value=reset))
    # Even a zero-dt Step increments native counters and invalidates velocity
    # history. Re-evaluation at the same time only reblends the cached raw pose.
    g.event = advance, 'False'
    replay = g.array('ITERATOR', g.variable('BodyMask'), type_name='FRigElementKey',
                     type_object=unreal.RigElementKey.static_struct())
    source = g.array('GET_AT_INDEX', g.variable('BodyInput'), type_name='FTransform',
                     type_object=unreal.Transform.static_struct(), Index=(replay, 'Index'))
    raw = g.node('RigUnit_HierarchyGetPhysicsBodyTransform', 'ControlRigPhysics',
                 PhysicsBodyComponentKey__ElementKey=(replay, 'Element'))
    name = replay, 'Element.Name'
    pinned_leg = g.math('BoolAnd', A=g.contains(g.variable('LegBones'), name),
                        B=g.math('BoolNot', Value=follow_legs))
    pinned_or_anchor = g.math('BoolOr', A=g.contains(g.variable('AnchorBones'), name), B=pinned_leg)
    replay_follow = g.math('FloatSelectBool', Condition=pinned_or_anchor, IfTrue=0, IfFalse=follow_weight)
    replay_rec = g.math('FloatLerp', A=1.0, B=replay_follow, T=rec_s)
    replay_weight = g.math('FloatSelectBool', Condition=ragdoll, IfTrue=1.0,
                           IfFalse=g.math('FloatSelectBool', Condition=recovering,
                                          IfTrue=replay_rec, IfFalse=replay_follow))
    amount = g.math('FloatMul', A=replay_weight, B=effective_alpha)
    blended = g.math('TransformLerp', A=(source, 'Element'), B=(raw, 'Transform'), T=amount)
    g.execute('SetTransform', Item=(replay, 'Element'), Value=blended, bPropagateToChildren=True)
    g.event = main, 'B'
    stored_offset = g.math(
        'VectorSelectBool',
        Condition=g.math('BoolAnd', A=g.math('BoolAnd', A=not_ragdoll, B=not_reset), B=recover_in_place),
        IfTrue=active_offset, IfFalse='(X=0,Y=0,Z=0)',
    )
    for var, value in (('LastTime', now), ('LastReset', g.variable('ResetSerial')),
                       ('LastRagdoll', ragdoll), ('RecoveryElapsed', next_rec),
                       ('LandingOffset', stored_offset), ('LastImpulseTrigger', impulse_trigger),
                       ('LastOrigin', origin), ('Ready', ready)):
        g.variable(var, value)
    # Native writeback propagates parent transforms. Restore pinned legs after
    # simulation, including when a simulated quadruped pelvis moved their parent.
    post = g.node('RigVMFunction_Sequence', 'RigVM', _is_exec=True)
    g.wire(post, 'ExecuteContext', g.event)
    g.event = post, 'A'
    g.branch(g.math('BoolAnd', A=g.math('BoolAnd', A=not_ragdoll, B=not_recovering),
                    B=g.math('BoolNot', Value=follow_legs)))
    pinned = g.array('ITERATOR', g.variable('LegMask'), type_name='FRigElementKey',
                     type_object=unreal.RigElementKey.static_struct())
    pose = g.array('GET_AT_INDEX', g.variable('LegInput'), type_name='FTransform',
                   type_object=unreal.Transform.static_struct(), Index=(pinned, 'Index'))
    g.execute('SetTransform', Item=(pinned, 'Element'), Value=(pose, 'Element'), bPropagateToChildren=True)
    g.event = post, 'B'
    visible = g.node('RigUnit_GetTransformItemArray', Items=g.variable('BodyMask'))
    g.variable('LastVisible', (visible, 'Transforms'))
    g.variable('LastWorld', current_world)


def ensure_physics_rig(*, destination=PHYSICS_RIG_PATH, rebuild=False):
    """Create a shared master; rebuilding an existing master is always explicit."""
    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(destination) and not rebuild:
        asset = unreal.load_asset(destination)
        if not isinstance(asset, unreal.ControlRigBlueprint):
            raise ValueError('物理绑定路径已被其他类型资产占用: ' + destination)
        if lib.get_metadata_tag(asset, VERSION_TAG) != VERSION:
            unreal.log_warning('物理绑定母版版本不同，请显式 ensure_physics_rig(rebuild=True) 更新')
        return asset
    lib.make_directory(destination.rsplit('/', 1)[0])
    asset = (unreal.load_asset(destination) if lib.does_asset_exist(destination)
             else unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(destination))
    editors = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    editors.close_all_editors_for_asset(asset)
    asset.set_auto_vm_recompile(False)
    try:
        _build(asset)
    finally:
        asset.set_auto_vm_recompile(True)
    editors.open_editor_for_assets([asset])
    try:
        asset.recompile_vm()
    finally:
        editors.close_all_editors_for_asset(asset)
    lib.set_metadata_tag(asset, VERSION_TAG, VERSION)
    if not lib.save_loaded_asset(asset):
        raise RuntimeError('无法保存物理绑定: ' + destination)
    return asset
