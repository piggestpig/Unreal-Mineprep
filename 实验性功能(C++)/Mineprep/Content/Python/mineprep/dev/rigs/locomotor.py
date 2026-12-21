"""Legged walks use UE Locomotor. The generic layered rig only moves the incoming root."""
from __future__ import annotations


import unreal

from ...mob.rig_spec import (
    BIPED_BONES,
    BODY_RIG_DIR,
    GENERIC_CHANNELS,
    LOCOMOTOR_TAG,
    LOCOMOTOR_VERSIONS,
    QUAD_LEGS,
    RIG_PATHS,
    SIDES,
    SNIFFER_LEGS,
    SPIDER_LEGS,
)
from .graph import (
    Graph,
    _add_control,
    _check_display_name,
    _comp,
    _define_function,
    _finish_function,
    _rotation,
    _translation,
)


PITCH = '(X=0,Y=-1,Z=0)'
ROLL = '(X=1,Y=0,Z=0)'
YAW = '(X=0,Y=0,Z=1)'
TARGET_SIZE = 10.
TARGET_LIFT = 6.
MAX_BACK_SINE = 0.64

# Display name, default, minimum and maximum. Distances are in rig centimetres.
CHANNELS = {
    'Lively': ('宣传片风格 Lively', 1., 0., 1.),
    'Smoothing': ('身体平滑 Smoothing', 1., 0., 1.5),
    'Bob': ('重心起伏 Bob', 1., 0., 1.25),
    'Sway': ('左右摇摆 Sway', 0.6, 0., 1.5),
    'Cushion': ('落地缓冲 Cushion', 1., 0., 1.5),
    'Speed': ('速度 Speed', 1., 0.25, 2.),
    'Stride': ('步幅 Stride', 1., 0.55, 1.25),
    'Lift': ('抬脚 Lift', 1., 0., 1.5),
    'Swing': ('摆臂 Swing', 1., 0., 1.6),
    'Reach': ('手臂前伸 Reach', 0., 0., 1.),
    'SoleDepth': ('脚底半长 Half depth', 12.5, 1., 24.),
    'SoleDrop': ('脚底补偿 Sole', 0., -10., 10.),
}


class _WalkGraph(Graph):
    """Walking only reads animator channels. Share each input across all limbs."""

    def __init__(self, controller):
        super().__init__(controller)
        self.channels = {}

    def channel(self, value_type, name):
        if name not in self.channels:
            self.channels[name] = super().channel(value_type, name)
        return self.channels[name]


def _turn(g, axis, angle):
    return g.math('QuaternionFromAxisAndAngle', Axis=axis, Angle=angle)


def _pose(g, bone, rotation, rise=0.):
    pos = _translation(g.read('Bone', bone, initial=True, local=True))
    if rise:
        pos = g.vector('Add', pos, g.math('VectorMake', Z=rise))
    g.write('Bone', bone, g.math('TransformMake', Translation=pos, Rotation=rotation), local=True)


QUAD_CHANNELS = {
    'Nod': ('点头 Nod', 1., 0., 2.),
    'FrontDepth': ('前脚半长 Front', 12.5, 1., 40.),
    'FrontOffset': ('前脚偏心 Front offset', 0., -20., 20.),
    'HindDepth': ('后脚半长 Hind', 12.5, 1., 40.),
    'HindOffset': ('后脚偏心 Offset', 0., -20., 20.),
    'HalfWidth': ('脚底半宽 Width', 12.5, 1., 40.),
    'Inset': ('脚底内移 Inset', 0., -20., 20.),
}


def _leg_function(asset, controller, quad):
    """Solve in the moving pelvis frame. Keep the lower corner of a box foot on the floor."""
    options = (('Center', 'float', '0'), ('Width', 'float', '12.5'), ('Side', 'float', '0')) if quad else (
        ('Bend', 'bool', None),)
    outputs = ('Pitch', 'Roll', 'Support', 'Clearance', 'Lift')
    if not quad:
        outputs += ('Knee', 'Swing')
    fn, g, p, ret = _define_function(
        asset, controller, 'PlanLeg', mutable=False,
        inputs=(('Foot', 'FTransform', None), ('Hip', 'FVector', None),
                ('Length', 'float', '75'), ('Depth', 'float', '12.5'), ('Lively', 'float', '1'),
                ('Effort', 'float', '0')) + options,
        outputs=tuple((n, 'float', None) for n in outputs),
    )
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    ratio = lambda a, b: g.math('FloatDiv', A=a, B=b)
    clamp = lambda a, v: g.math('FloatClamp', Value=a, Minimum=-v, Maximum=v)
    length = p['Length']
    delta = g.vector('Sub', _translation(p['Foot']), p['Hip'])
    lift = g.math('FloatMax', A=0., B=_comp(delta, 'Z'))
    # Soften the two ends of the native sine lift without flattening its peak.
    u = g.math('FloatMin', A=1., B=ratio(lift, mul(length, 0.12)))
    lift = mul(lift, mul(u, sub(2., u)))
    # Tuck the swinging leg and shorten the stride near a riser.
    lift = mul(lift, add(1., mul(0.55 if quad else 0.85, p['Effort'])))
    # A bent knee shortens the hip-to-ankle chord. Rigid legs tuck into the torso instead.
    relative_lift = ratio(lift, length)
    chord, tuck = length, 0.54
    if not quad:
        half = g.math('FloatSelectBool', Condition=p['Bend'], IfTrue=mul(2.05, relative_lift), IfFalse=0.)
        chord = mul(length, g.math('FloatCos', Value=half))
        tuck = g.math('FloatSelectBool', Condition=p['Bend'], IfTrue=0.21, IfFalse=tuck)
    dx = add(_comp(delta, 'X'), mul(mul(lift, p['Lively']), 0.38))
    dx = mul(dx, sub(1., mul(0.45, p['Effort'])))
    pitch = g.math('FloatAsin', Value=clamp(ratio(dx, chord), 0.74))
    sagittal = mul(chord, g.math('FloatCos', Value=pitch))
    roll = g.math('FloatAsin', Value=clamp(ratio(_comp(delta, 'Y'), sagittal), 0.38))
    sole = pitch if quad else sub(pitch, half)
    sx, sy = (g.math('FloatSin', Value=a) for a in (sole, roll))
    cos_roll = g.math('FloatCos', Value=roll)
    if quad:
        # The horse's rear hoof and the wolf's paws are offset from their pivots.
        sx = mul(sx, cos_roll)
        edge = add(sub(mul(g.math('FloatAbs', Value=sx), p['Depth']), mul(sx, p['Center'])),
                   sub(mul(g.math('FloatAbs', Value=sy), p['Width']), mul(sy, p['Side'])))
    else:
        edge = mul(add(g.math('FloatAbs', Value=sx), g.math('FloatAbs', Value=sy)), p['Depth'])
    height = add(mul(sagittal, cos_roll), edge)
    extra = {}
    if quad:
        height = sub(height, length)  # vertical displacement relative to each leg's own rest height
    else:
        extra = dict(Knee=mul(-2., half), Swing=pitch)
        pitch = add(pitch, half)
    _finish_function(g, ret, mutable=False, Pitch=pitch,
                     Roll=roll, Support=sub(height, lift), Clearance=add(height, mul(lift, tuck)),
                     Lift=relative_lift, **extra)
    return fn


def _controls(asset, profile):
    h = asset.get_hierarchy_controller()
    for k in reversed(asset.get_hierarchy().get_all_keys()):
        h.remove_element(k, setup_undo=False)
    empty = unreal.RigElementKey()
    keys = {}
    for name, parent, _ in (BIPED_BONES if profile == 'biped' else ()):
        keys[name] = h.add_bone(name, keys.get(parent, empty), unreal.Transform(),
                                transform_in_global=False, bone_type=unreal.RigBoneType.IMPORTED, setup_undo=False)
    if profile == 'generic':
        h.add_bone('root', empty, unreal.Transform(), bone_type=unreal.RigBoneType.IMPORTED, setup_undo=False)
    goal = _add_control(h, 'target_ctrl', empty, 'EULER_TRANSFORM', True, 'Circle_Thick',
                        (1., 0.63, 0.04, 1.), TARGET_SIZE, display='行走目标 Target')
    # Lift only the display ring, leaving the keyed transform on the ground.
    shape = unreal.Transform(location=unreal.Vector(0, 0, TARGET_LIFT), scale=unreal.Vector(*([TARGET_SIZE] * 3)))
    asset.get_hierarchy().set_control_shape_transform(goal, shape, initial=True)
    _add_control(h, 'AutoFacing', goal, 'BOOL', False, 'None', (1., 1., 1., 1.), 1.,
                 display='自动朝向 Auto facing', default_value=True)
    _add_control(h, 'Terrain', goal, 'BOOL', False, 'None', (1., 1., 1., 1.), 1.,
                 display='地形适应 Terrain')
    if profile == 'generic':
        _float_channels(h, goal, GENERIC_CHANNELS, layered=True)
        _add_control(h, 'SequenceTime', goal, 'BOOL', False, 'None', (1., 1., 1., 1.), 1.,
                     display='锁定序列时间 Sequence clock')
        _add_control(h, 'BakedMotion', goal, 'BOOL', False, 'None', (1., 1., 1., 1.), 1.,
                     display='使用烘焙位移 Baked motion')
        return
    # Separate internal goal so auto-facing never writes to the animator's keyed control.
    settings = unreal.RigControlSettings(control_type=unreal.RigControlType.EULER_TRANSFORM,
                                         animation_type=unreal.RigControlAnimationType.VISUAL_CUE,
                                         shape_visible=False, shape_name='None')
    h.add_control('walk_goal', empty, settings,
                  unreal.RigHierarchy.make_control_value_from_euler_transform(unreal.EulerTransform()),
                  setup_undo=False)
    channels = CHANNELS.copy()
    if profile != 'biped':
        for name in ('Reach', 'Swing', 'SoleDepth', 'SoleDrop'):
            del channels[name]
    if profile == 'quadruped':
        channels.update(QUAD_CHANNELS)
    elif profile == 'sniffer':
        channels['Nod'] = QUAD_CHANNELS['Nod']
    _float_channels(h, goal, channels)


def _float_channels(h, goal, channels, *, layered=False):
    make = unreal.RigHierarchy.make_control_value_from_float
    for name, (label, value, lo, hi) in channels.items():
        settings = unreal.RigControlSettings(
            control_type=unreal.RigControlType.FLOAT, display_name=_check_display_name(label),
            animation_type=unreal.RigControlAnimationType.ANIMATION_CHANNEL,
            group_with_parent_control=True, shape_visible=False,
            limit_enabled=[unreal.RigControlLimitEnabled(True, True)],
            minimum_value=make(lo), maximum_value=make(hi),
        )
        # A layered float channel adds its section value to the rig default.
        initial = 0. if layered else value
        h.add_control(name, goal, settings, make(initial), setup_undo=False)


def _history(g, name, value=None):
    is_pose = name == 'PreviousPose'
    struct = unreal.Transform if is_pose else unreal.Vector
    node = g.controller.add_variable_node(name, 'FTransform' if is_pose else 'FVector', struct.static_struct(),
                                          value is None, '', g._next_pos(is_exec=value is not None),
                                          setup_undo_redo=False)
    if value is not None:
        g.wire(node, 'Value', value)
        g.wire(node, 'ExecuteContext', g.event)
        g.event = node, 'ExecuteContext'
    return node, 'Value'


def _weight(g, dt, reset, control, half_life):
    # Exponential response in seconds, with a genuine bypass at zero.
    duration = g.math('FloatMul', A=control, B=half_life)
    exponent = g.math('FloatDiv', A=dt, B=g.math('FloatMax', A=duration, B=0.0001))
    alpha = g.math('FloatSub', A=1., B=g.math('FloatPow', A=0.5, B=exponent))
    bypass = g.math('BoolOr', A=reset, B=g.math('FloatLess', A=duration, B=0.0001))
    return g.math('FloatSelectBool', Condition=bypass, IfTrue=1., IfFalse=alpha)


def _floor_at(g, pos, reference, fallback, *, up=155., down=-1000., high_up=None):
    def at(z):
        height = g.math('FloatAdd', A=reference, B=z)
        return g.vector('Add', pos, g.math('VectorMake', Z=height))
    trace = g.node('RigUnit_LineTraceByTraceChannel', Start=at(up), End=at(down))
    low_z = _comp((trace, 'HitLocation'), 'Z')
    if high_up is None:
        return g.math('FloatSelectBool', Condition=(trace, 'bHit'), IfTrue=low_z, IfFalse=fallback)
    # An open-air hit strictly below Start stays underneath low ceilings.
    # Only escalate when Start itself starts inside solid ground or misses.
    start_z = g.math('FloatAdd', A=reference, B=up)
    open_hit = g.math('BoolAnd', A=(trace, 'bHit'),
                      B=g.math('FloatLess', A=low_z, B=g.math('FloatSub', A=start_z, B=0.5)))
    high = g.node('RigUnit_LineTraceByTraceChannel', Start=at(high_up), End=at(down))
    high_z = g.math('FloatSelectBool', Condition=(high, 'bHit'),
                    IfTrue=_comp((high, 'HitLocation'), 'Z'), IfFalse=fallback)
    return g.math('FloatSelectBool', Condition=open_hit, IfTrue=low_z, IfFalse=high_z)


def _profile_function(asset, controller, quad, spider=False):
    """Sample a stair flight at one support point. Distances in rig centimetres."""
    fn, g, p, ret = _define_function(
        asset, controller, 'GroundProfile', mutable=False,
        inputs=(('Position', 'FVector', None), ('Direction', 'FVector', None),
                ('Last', 'float', None), ('Speed', 'float', None), ('Weight', 'float', None))
               + ((('Span', 'float', None), ('Forward', 'bool', None)) if spider else ()),
        outputs=(('Height', 'float', None), ('Effort', 'float', None)))
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    select = lambda test, a, b: g.math('FloatSelectBool', Condition=test, IfTrue=a, IfFalse=b)
    clamp = lambda a: g.math('FloatClamp', Value=a, Minimum=0., Maximum=1.)
    smooth = lambda t: mul(mul(t, t), sub(3., mul(2., t)))
    pos, direction, speed = p['Position'], p['Direction'], p['Speed']
    ground = _floor_at(g, pos, p['Last'], p['Last'])

    def riser(z, reach):
        start = g.vector('Add', pos, g.math('VectorMake', Z=add(ground, z)))
        end = g.vector('Add', start, g.scale(direction, reach))
        hit = g.node('RigUnit_LineTraceByTraceChannel', Start=start, End=end)
        distance = g.length(g.vector('Sub', (hit, 'HitLocation'), start))
        return select((hit, 'bHit'), distance, 1000.)

    if spider:
        forward = p['Forward']
        d = riser(1., select(forward, add(155., mul(speed, 0.25)), -94.))
    else:
        ahead = riser(1., add(94., mul(speed, 0.25)))
        behind = riser(1., -94.)
        forward = g.math('FloatLess', A=ahead, B=behind)
        d = g.math('FloatMin', A=ahead, B=behind)
    sign = select(forward, 1., -1.)
    lip = g.vector('Add', pos, g.scale(direction, mul(sign, add(2., g.math('FloatMin', A=d, B=258.)))))
    delta = sub(_floor_at(g, lip, ground, ground), ground)
    valid = g.math('BoolAnd', A=g.math('FloatLess', A=d, B=260. if spider else 200.),
                   B=g.math('FloatLess', A=delta, B=105.))
    step = select(valid, g.math('FloatMax', A=0., B=delta), 0.)
    # On a 50 x 50 staircase the next rise begins before the previous one
    # finishes. Sum overlapping smooth profiles so changing tread is continuous.
    second = riser(51., mul(sign, 94.))
    half = g.math('FloatLess', A=g.math('FloatAbs', Value=sub(step, 50.)), B=1.)
    # Rigid paws have less forward reach than the human stride.
    half_reach, half_run = (60., 60.) if quad else (85., 70.)
    extra = select(half, mul(50., smooth(clamp(mul(sub(half_reach, second), 1. / half_run)))), 0.)
    jump = clamp(mul(sub(step, 50.), 0.02))
    run = g.math('FloatMax', A=150., B=speed)
    ascent = g.math('FloatLerp', A=half_run, B=mul(run, 0.355), T=jump)
    reach = add(ascent, g.math('FloatLerp', A=half_reach - half_run, B=40., T=jump))
    if spider:
        # Take off before the outer pair reaches the wall.
        reach = add(reach, mul(jump, mul(0.83, p['Span'])))
    blend = smooth(clamp(g.math('FloatDiv', A=sub(reach, d), B=ascent)))
    arch = clamp(g.math('FloatDiv', A=sub(reach, d), B=reach))
    arch = mul(4., mul(arch, sub(1., arch)))
    arch = mul(arch, arch)
    next_arch = clamp(mul(sub(half_reach, second), 1. / half_reach))
    next_arch = mul(4., mul(next_arch, sub(1., next_arch)))
    arch = select(half, g.math('FloatMax', A=arch, B=mul(next_arch, next_arch)), arch)
    # On a full block keep the biped airborne until its trailing foot clears.
    # Quadrupeds ease each pair down in turn to avoid snapping the spine.
    drop = g.math('BoolAnd', A=g.math('BoolNot', Value=forward), B=g.math('FloatGreater', A=step, B=55.))
    rise = add(extra, add(mul(blend, step), mul(mul(arch, jump), 10.)))
    if quad:
        descent = mul(step, smooth(clamp(g.math('FloatDiv', A=sub(add(28., ascent), d), B=ascent))))
    else:
        trail = mul(1.55, p['Span']) if spider else 26.
        descent = select(g.math('FloatLess', A=d, B=trail), step, 0.)
    height = select(drop, descent, mul(p['Weight'], rise))
    effort = select(drop, 0., mul(p['Weight'], mul(arch, clamp(mul(step, 0.02)))))
    _finish_function(g, ret, mutable=False, Height=add(ground, height), Effort=effort)
    return fn


def _place_leg_function(asset, controller):
    """Build the four rigid leg poses with the same moving hip and slope rules."""
    fn, g, p, ret = _define_function(
        asset, controller, 'PlaceLeg', mutable=False,
        inputs=(('Base', 'FTransform', None), ('Incline', 'FTransform', None),
                ('Rest', 'FVector', None), ('Length', 'float', None), ('BodyZ', 'float', None),
                ('Clearance', 'float', None), ('Pitch', 'float', None), ('Roll', 'float', None),
                ('Follow', 'float', None)),
        outputs=(('Pose', 'FTransform', None),))
    rise = g.math('FloatClamp', Value=g.math('FloatSub', A=p['Clearance'], B=p['BodyZ']),
                  Minimum=-4., Maximum=g.math('FloatMul', A=0.18, B=p['Length']))
    hip = g.vector('Add', _translation(p['Incline']),
                   g.math('QuaternionRotateVector', Quaternion=_rotation(p['Incline']), Vector=p['Rest']))
    pivot = g.vector('Add', hip, g.math('VectorMake', Z=g.math('FloatAdd', A=p['BodyZ'], B=rise)))
    pitch = g.math('FloatAdd', A=p['Pitch'], B=p['Follow'])
    rot = g.math('QuaternionMul', A=_turn(g, ROLL, p['Roll']), B=_turn(g, PITCH, pitch))
    local = g.math('TransformMake', Translation=pivot, Rotation=rot)
    pose = g.math('TransformMakeAbsolute', 'Global', Local=local, Parent=p['Base'])
    _finish_function(g, ret, mutable=False, Pose=pose)
    return fn


def _paw_function(asset, controller):
    """Signed vertical displacement to the tread, positive when embedded."""
    fn, g, p, ret = _define_function(
        asset, controller, 'PawContact', mutable=False,
        inputs=(('Pose', 'FTransform', None), ('Length', 'float', None),
                ('Offset', 'float', None), ('Depth', 'float', None), ('Inset', 'float', None),
                ('Probe', 'FVector', None), ('Ascending', 'bool', None)),
        outputs=(('Delta', 'float', None), ('Ahead', 'float', None)))
    pose = p['Pose']
    pos, rot = _translation(pose), _rotation(pose)
    z = g.math('FloatMul', A=-1., B=p['Length'])
    def level(point):
        above = g.vector('Add', point, '(X=0,Y=0,Z=44)')
        below = g.vector('Add', point, '(X=0,Y=0,Z=-95)')
        trace = g.node('RigUnit_LineTraceByTraceChannel', Start=above, End=below)
        dz = g.math('FloatSub', A=_comp((trace, 'HitLocation'), 'Z'), B=_comp(point, 'Z'))
        return g.math('FloatSelectBool', Condition=(trace, 'bHit'), IfTrue=dz, IfFalse=0.)

    ends = []
    for op in ('FloatSub', 'FloatAdd'):
        x = g.math(op, A=p['Offset'], B=p['Depth'])
        corner = g.math('VectorMake', X=x, Y=p['Inset'], Z=z)
        ends.append(g.vector('Add', pos, g.math('QuaternionRotateVector', Quaternion=rot, Vector=corner)))
    contact = g.math('FloatMax', A=level(ends[0]), B=level(ends[1]))
    # Start lifting before the uphill corner crosses the vertical face of a step.
    tip = g.math('VectorSelectBool', Condition=p['Ascending'], IfTrue=ends[1], IfFalse=ends[0])
    ahead = g.vector('Add', tip, p['Probe'])
    edge = g.node('RigUnit_LineTraceByTraceChannel', Start=tip, End=ahead)
    distance = g.length(g.vector('Sub', (edge, 'HitLocation'), tip))
    ramp = g.math('FloatSub', A=level(ahead), B=g.math('FloatMul', A=distance, B=0.85))
    anticipated = g.math('FloatSelectBool', Condition=(edge, 'bHit'), IfTrue=ramp, IfFalse=contact)
    _finish_function(g, ret, mutable=False, Delta=contact, Ahead=anticipated)
    return fn


def _raise_pose(g, pose, amount):
    pos = g.vector('Add', _translation(pose), g.math('VectorMake', Z=amount))
    return g.math('TransformMake', Translation=pos, Rotation=_rotation(pose))


def _ease_contact(g, value, blend):
    # A tread changes the target instantly. Two stages ease both onset and release.
    for _ in range(2):
        value = g.node('RigVMFunction_AccumulateFloatLerp', 'RigVM',
                       InitialValue=value, TargetValue=value, Blend=blend), 'Result'
    return value


def _seat_function(asset, controller):
    fn, g, p, ret = _define_function(
        asset, controller, 'SeatPaw', mutable=False,
        inputs=(('Pose', 'FTransform', None), ('Shift', 'float', None), ('Length', 'float', None),
                ('Delta', 'float', None), ('Ahead', 'float', None), ('Support', 'float', None),
                ('Bite', 'float', None), ('Reset', 'bool', None)),
        outputs=(('Result', 'FTransform', None),))
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    # Give even the loaded paw a head start when its toe approaches a riser.
    free = g.math('FloatClamp', Value=g.math('FloatMul', A=sub(p['Support'], p['Delta']), B=0.1),
                  Minimum=0.75, Maximum=1.)
    predicted = g.math('FloatLerp', A=p['Delta'], B=g.math('FloatMax', A=p['Delta'], B=p['Ahead']), T=free)
    lift = g.math('FloatClamp', Value=sub(sub(predicted, p['Shift']), p['Bite']),
                  Minimum=0., Maximum=g.math('FloatMul', A=0.45, B=p['Length']))
    dt = g.node('RigVMFunction_GetDeltaTime', 'RigVM'), 'Result'
    tuck = _ease_contact(g, lift, _weight(g, dt, p['Reset'], 1., 0.035))
    result = _raise_pose(g, p['Pose'], g.math('FloatAdd', A=p['Shift'], B=tuck))
    _finish_function(g, ret, mutable=False, Result=result)
    return fn


def _ground_paws(g, paw, seat, poses, hips, length, dt, reset, root, base, angle):
    """Move the torso toward the nearest support, then tuck only paws that need it."""
    g.lane()
    enabled = g.branch(g.channel('Bool', 'Terrain'))
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    ahead = g.math('FloatClamp', Value=mul(angle, 65.), Minimum=-20., Maximum=20.)
    probe = g.math('QuaternionRotateVector', Quaternion=_rotation(base), Vector=g.math('VectorMake', X=ahead))
    ascending = g.math('FloatGreater', A=angle, B=0.)
    samples = {}
    for i, (bone, pose) in enumerate(poses.items()):
        pair = 'Front' if i < 2 else 'Hind'
        sample = g.call(paw, Pose=pose, Length=hips[bone], Probe=probe, Ascending=ascending,
                        Offset=g.channel('Float', pair + 'Offset'), Depth=g.channel('Float', pair + 'Depth'),
                        Inset=mul(1. if i % 2 == 0 else -1., g.channel('Float', 'Inset')))
        samples[bone] = sample
    highest = -95.
    for sample in samples.values():
        highest = g.math('FloatMax', A=highest, B=(sample, 'Delta'))
    # Allow a small bite on steps. Preserve the flat-ground pose exactly.
    bite = g.math('FloatMin', A=2.5, B=g.math('FloatAbs', Value=highest))
    desired = g.math('FloatClamp', Value=sub(highest, bite), Minimum=-32., Maximum=6.)
    prior = _history(g, 'PawBalance')
    init = g.math('BoolOr', A=reset, B=g.math('FloatLess', A=_comp(prior, 'Y'), B=0.5))
    # Smooth the shared support change too, or a single toe can jerk the whole torso.
    blend = _weight(g, dt, init, 1., 0.065)
    load = g.math('FloatLerp', A=_comp(prior, 'Z'), B=desired, T=blend)
    shift = g.math('FloatLerp', A=_comp(prior, 'X'), B=load, T=blend)
    _history(g, 'PawBalance', g.math('VectorMake', X=shift, Y=1., Z=load))
    shift = _comp(_history(g, 'PawBalance'), 'X')

    g.write('Bone', 'root', _raise_pose(g, root, shift))
    for bone, pose in poses.items():
        g.lane()
        sample = samples[bone]
        fitted = g.call(seat, Pose=pose, Shift=shift, Length=length, Delta=(sample, 'Delta'),
                        Ahead=(sample, 'Ahead'), Support=highest, Bite=bite, Reset=init)
        g.write('Bone', bone, (fitted, 'Result'))
    g.event = enabled, 'False'
    _history(g, 'PawBalance', '(X=0,Y=0,Z=0)')
    g.write('Bone', 'root', root)
    for bone, pose in poses.items():
        g.write('Bone', bone, pose)
    g.event = enabled, 'Completed'


def _standing_function(asset, controller):
    """A planted paw spanning a riser is supported by the higher tread."""
    fn, g, p, ret = _define_function(
        asset, controller, 'StandingSupport', mutable=False,
        inputs=(('Position', 'FVector', None), ('Heading', 'FVector', None),
                ('Offset', 'float', None), ('Depth', 'float', None), ('Last', 'float', None),
                ('MovingHeight', 'float', None), ('Weight', 'float', None)),
        outputs=(('Height', 'float', None),))
    ends = []
    for op in ('FloatSub', 'FloatAdd'):
        reach = g.math(op, A=p['Offset'], B=p['Depth'])
        point = g.vector('Add', p['Position'], g.scale(p['Heading'], reach))
        ends.append(_floor_at(g, point, p['Last'], p['MovingHeight']))
    planted = g.math('FloatMax', A=ends[0], B=ends[1])
    height = g.math('FloatLerp', A=planted, B=p['MovingHeight'], T=p['Weight'])
    _finish_function(g, ret, mutable=False, Height=height)
    return fn


def _spider_support_function(asset, controller):
    """Separate a flight of stairs from one ledge, independent of the animated feet."""
    fn, g, p, ret = _define_function(
        asset, controller, 'SpiderSupport', mutable=False,
        inputs=(('Position', 'FVector', None), ('Span', 'FVector', None), ('Last', 'float', None)),
        outputs=(('Height', 'float', None), ('Pitch', 'float', None)))
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    maximum = lambda a, b: g.math('FloatMax', A=a, B=b)
    choose = lambda test, yes, no: g.math('FloatSelectBool', Condition=test, IfTrue=yes, IfFalse=no)
    # Keep support under the body. The last interval spans one full tread,
    # so two probes on the same narrow step can't masquerade as a landing.
    spacing = g.scale(p['Span'], 0.8)
    center = _floor_at(g, p['Position'], p['Last'], p['Last'])
    def sample(i):
        pos = g.vector('Add', p['Position'], g.scale(spacing, i))
        return _floor_at(g, pos, p['Last'], center)

    tail, rear, front = (sample(i) for i in (-2., -1., 1.))
    reach = g.vector('Add', spacing, g.scale(g.unit(p['Span']), 50.))
    ahead = _floor_at(g, g.vector('Add', p['Position'], reach), p['Last'], center)
    support = maximum(maximum(tail, rear), maximum(center, front))
    levels = (tail, rear, center, front, ahead)
    tallest = 0.
    for a, b in zip(levels, levels[1:]):
        tallest = maximum(tallest, g.math('FloatAbs', Value=sub(b, a)))
    # A full block is a jump, never a ramp. Only multiple smaller rises
    # with a net gain of at least 80 cm warrant a climbing posture.
    run = sub(ahead, tail)
    stairs = g.math('FloatGreater', A=g.math('FloatAbs', Value=run), B=80.)
    # Anticipate the crest with the front pair. Once on the landing the
    # trailing feet must not pitch the head back up for the last half-step.
    rise = sub(front, maximum(center, rear))
    single = g.math('FloatClamp', Value=g.math('FloatMul', A=rise, B=0.0025),
                    Minimum=-0.13, Maximum=0.13)
    uphill = choose(g.math('FloatGreater', A=sub(ahead, front), B=1.), 0.70, 0.)
    climb = choose(g.math('FloatGreater', A=run, B=0.), uphill, -0.70)
    pitch = choose(g.math('FloatGreater', A=tallest, B=70.), 0., choose(stairs, climb, single))
    _finish_function(g, ret, mutable=False, Height=support, Pitch=pitch)
    return fn


def _terrain(g, xy, reset, dt, profile, axles, spider, target_size):
    """Return tuck, body pitch and elevation in rig space."""
    g.lane()
    enabled = g.branch(g.channel('Bool', 'Terrain'))
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    select = lambda test, a, b: g.math('FloatSelectBool', Condition=test, IfTrue=a, IfFalse=b)
    clamp = lambda a: g.math('FloatClamp', Value=a, Minimum=0., Maximum=1.)
    prev = _history(g, 'TerrainMotion')
    velocity = _history(g, 'TerrainVelocity')
    last = select(reset, 0., _comp(prev, 'Z'))

    travel = g.vector('Sub', xy, _translation(_history(g, 'PreviousPose')))
    stride = g.length(travel)
    direction = g.scale(travel, g.math('FloatDiv', A=1., B=g.math('FloatMax', A=stride, B=0.0001)))
    speed = g.math('FloatDiv', A=stride, B=g.math('FloatMax', A=dt, B=0.0001))
    speed = g.math('FloatLerp', A=_comp(velocity, 'X'), B=g.math('FloatMin', A=speed, B=400.),
                   T=_weight(g, dt, reset, 1., 0.065))
    speed = select(reset, 0., speed)
    approach = clamp(mul(sub(speed, 2.), 1. / 28.))

    def sample(pos, **extra):
        return g.call(profile, Position=pos, Direction=direction, Last=last, Speed=speed, Weight=approach, **extra)

    if axles:
        front_x, hind_x, heading, standing = axles
        span = g.math('FloatMax', A=1., B=sub(front_x, hind_x))
        # At rest use a fixed footprint inside the shortest projected hip span.
        # Otherwise tilt moves a probe across a riser and reverses itself next tick.
        mid = mul(0.5, add(front_x, hind_x))
        projection = g.math('FloatLerp', A=(1. - MAX_BACK_SINE ** 2) ** 0.5,
                            B=g.math('FloatCos', Value=_comp(prev, 'Y')), T=approach)
        half_span = mul(mul(0.5, span), projection)
        def pair_support(pair, x):
            pos = g.vector('Add', xy, g.scale(heading, x))
            moving = sample(pos)
            if not standing:
                return (moving, 'Height'), (moving, 'Effort')
            support = g.call(standing, Position=pos, Heading=heading, Last=last,
                             Offset=g.channel('Float', pair + 'Offset'), Depth=g.channel('Float', pair + 'Depth'),
                             MovingHeight=(moving, 'Height'), Weight=approach)
            return (support, 'Height'), (moving, 'Effort')

        front, front_effort = pair_support('Front', add(mid, half_span))
        hind, hind_effort = pair_support('Hind', sub(mid, half_span))
        # Bound the tilt on short bodies. If the step exceeds the distance between hips,
        # raise the low end instead of stretching the body or detaching limbs.
        ratio = g.math('FloatDiv', A=sub(front, hind), B=span)
        desired = g.math('FloatClamp', Value=ratio, Minimum=-MAX_BACK_SINE, Maximum=MAX_BACK_SINE)
        sine = g.math('FloatLerp', A=g.math('FloatSin', Value=_comp(prev, 'Y')), B=desired,
                      T=_weight(g, dt, reset, 1., 0.025 if standing else 0.075))
        pitch = g.math('FloatAsin', Value=sine)
        dz = mul(0.5, mul(sine, span))
        support = g.math('FloatMax', A=sub(front, dz), B=add(hind, dz))
        if standing:
            effort = g.math('FloatMax', A=front_effort, B=hind_effort)
        else:
            # Settle onto the hind feet while climbing. Keep the beak's
            # longer lookahead independent of the load-bearing footprint.
            support = g.math('FloatMax', A=support, B=(sample(xy), 'Height'))
            pixel = mul(1/41, span)  # 22 px forward, 19 px back
            uphill = g.math('FloatMax', A=sine, B=0.)
            support = sub(support, mul(mul(4., pixel), uphill))
            probe = g.vector('Add', xy, g.scale(heading, mul(46., pixel)))
            floor = _floor_at(g, probe, support, support)
            gap = sub(sub(floor, support), mul(mul(38., pixel), sine))
            lift = g.math('FloatClamp', Value=g.math('FloatDiv', A=gap, B=mul(20., pixel)),
                          Minimum=0., Maximum=0.53)
            effort = _ease_contact(g, lift, _weight(g, dt, reset, 1., 0.095))
    else:
        if spider:
            # The longer launch can overlap the previous landing. The nearest
            # riser alone would mask the next jump until halfway across the gap.
            spider_span, support_fn = spider
            span = g.length(spider_span)
            front = sample(xy, Span=span, Forward=True)
            back = sample(xy, Span=span, Forward=False)
            support = g.math('FloatMax', A=(front, 'Height'), B=(back, 'Height'))
            effort = g.math('FloatMax', A=(front, 'Effort'), B=(back, 'Effort'))
            stance = g.call(support_fn, Position=xy, Span=spider_span, Last=last)
            support = g.math('FloatLerp', A=(stance, 'Height'), B=support, T=approach)
            # Ease into the flight without delaying takeoff or landing.
            blend = _weight(g, dt, reset, g.channel('Float', 'Smoothing'), 0.105)
            pitch = _ease_contact(g, (stance, 'Pitch'), blend)
        else:
            center = sample(xy)
            support, effort, pitch = (center, 'Height'), (center, 'Effort'), 0.
    g.lane()
    falling = g.math('BoolAnd', A=g.math('BoolNot', Value=reset),
                     B=g.math('FloatGreater', A=_comp(velocity, 'Y'), B=0.))
    v = select(falling, _comp(velocity, 'Y'), 0.)
    z = select(falling, _comp(velocity, 'Z'), last)
    raw = sub(z, mul(dt, add(v, mul(490., dt))))
    gap = sub(raw, support)
    dropping = g.math('BoolOr', A=falling, B=g.math('FloatGreater', A=sub(last, support), B=15.))
    dropping = g.math('BoolAnd', A=dropping, B=g.math('BoolNot', Value=reset))
    # Round the last 16 cm into contact without overshoot or a velocity reversal.
    u = clamp(mul(add(gap, 16.), 1. / 32.))
    clearance = select(g.math('FloatGreater', A=gap, B=16.), gap, mul(16., mul(u, u)))
    height = select(dropping, add(support, clearance), support)
    airborne = g.math('BoolAnd', A=dropping, B=g.math('FloatGreater', A=gap, B=-16.))
    state = g.math('VectorMake', X=speed, Y=select(airborne, add(v, mul(980., dt)), 0.), Z=raw)
    motion = g.math('VectorMake', X=effort, Y=pitch, Z=height)
    # Sequencer may evaluate a paused pose again with zero delta and no travel.
    hold = g.math('BoolAnd', A=g.math('BoolNot', Value=reset), B=g.math('FloatLess', A=dt, B=0.00001))
    _history(g, 'TerrainMotion', g.math('VectorSelectBool', Condition=hold, IfTrue=prev, IfFalse=motion))
    _history(g, 'TerrainVelocity', g.math('VectorSelectBool', Condition=hold, IfTrue=velocity, IfFalse=state))
    # Follow the target's floor, not the delayed root. Leave manually raised targets alone.
    goal = _translation(g.read('Control', 'target_ctrl'))
    goal_xy = g.math('VectorMake', X=_comp(goal, 'X'), Y=_comp(goal, 'Y'))
    goal_ref = g.math('FloatMax', A=last, B=_comp(goal, 'Z'))
    offset = g.math('FloatMax', A=0., B=sub(_floor_at(g, goal_xy, goal_ref, last, up=155., high_up=455.), _comp(goal, 'Z')))
    scale = g.math('VectorMake', X=target_size, Y=target_size, Z=target_size)
    shape = g.math('TransformMake', Translation=g.math('VectorMake', Z=add(offset, TARGET_LIFT)), Scale=scale)
    g.execute('SetShapeTransform', Control='target_ctrl', Transform=shape)
    g.event = enabled, 'False'
    flat_shape = g.math('TransformMake', Translation=g.math('VectorMake', Z=TARGET_LIFT), Scale=scale)
    g.execute('SetShapeTransform', Control='target_ctrl', Transform=flat_shape)
    _history(g, 'TerrainMotion', '(X=0,Y=0,Z=0)')
    _history(g, 'TerrainVelocity', '(X=0,Y=0,Z=0)')
    g.event = enabled, 'Completed'
    g.lane()
    return _history(g, 'TerrainMotion')


def _goal(g, rewind):
    target = g.read('Control', 'target_ctrl')
    xy = g.math('VectorMake', X=_comp(_translation(target), 'X'), Y=_comp(_translation(target), 'Y'))
    last = _history(g, 'PreviousPose')
    delta = g.vector('Sub', xy, _translation(last))
    yaw = g.math('FloatAtan2', A=_comp(delta, 'Y'), B=_comp(delta, 'X'))
    facing = g.math('QuaternionSelectBool', Condition=g.math('FloatGreater', A=g.length(delta), B=20.),
                    IfTrue=_turn(g, YAW, yaw), IfFalse=_rotation(last))
    auto = g.math('BoolAnd', A=g.channel('Bool', 'AutoFacing'), B=g.math('BoolNot', Value=rewind))
    rot = g.math('QuaternionSelectBool', Condition=auto,
                 IfTrue=facing, IfFalse=_rotation(target))
    g.write('Control', 'walk_goal', g.math('TransformMake', Translation=xy, Rotation=rot))


def _steps(g, length, drops, lively, rewind, tips=None):
    """Drive virtual soles from pairs of thigh origins, including meshes with no foot bone."""
    driver = 'pelvis' if len(drops) == 2 else 'root'
    sniffer = len(drops) == 6
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    speed = g.channel('Float', 'Speed')
    cadence = g.math('FloatDiv', A=speed, B=g.channel('Float', 'Stride'))
    scale = g.math('FloatMin', A=length, B=110.)
    if driver == 'root' and not sniffer:
        cadence = mul(cadence, 1.65 if tips else 1.32)
    if sniffer:
        speed = mul(speed, 0.68)
        cadence = mul(cadence, 0.74)
    step = g.node('RigUnit_Locomotor', 'Locomotor', _is_exec=True,
                  RootControl='walk_goal', Pelvis__PelvisBone=f'(Type=Bone,Name="{driver}")',
                  Movement__bTeleport=rewind,
                  Pelvis__BobOffset=0., Pelvis__LeadAmount=0.55,
                  Pelvis__OrientToGroundPitch=0., Pelvis__OrientToGroundRoll=0.,
                  Movement__MinimumStepLength=mul(0.08, scale),
                  Movement__SpeedMax=mul(mul(2.55, scale), speed),
                  Movement__SpeedMin=mul(mul(0.9, scale), speed),
                  Movement__Acceleration=mul(7., scale), Movement__Deceleration=mul(6., scale),
                  Movement__PhaseSpeedMin=mul(0.83, cadence), Movement__PhaseSpeedMax=mul(1.43, cadence),
                  Stepping__PercentOfStrideInAir=0.35 if tips else 0.46,
                  Stepping__AirExtensionAtMaxSpeed=0.20 if tips else 0.02,
                  Stepping__StepHeight=mul(mul(scale, g.channel('Float', 'Lift')),
                                           g.math('FloatLerp', A=0.20 if sniffer else 0.08,
                                                  B=0.37 if tips or sniffer else 0.215, T=lively)),
                  Stepping__StepEaseIn=0.1 if tips else 0.55, Stepping__StepEaseOut=0.1 if tips else 0.55,
                  Stepping__bEnableGroundCollision=False, Debug__bDrawDebug=False)
    g.wire(step, 'ExecutePin', g.event)
    g.event = step, 'ExecutePin'
    path = step.get_name() + '.FootSets'
    g.controller.set_array_pin_size(path, len(drops) // 2, setup_undo_redo=False)
    # Locomotor applies this offset to the initial leg transform, just like
    # a rig-only child bone. All eight spider legs share a ground plane.
    for i, (bone, drop) in enumerate(drops.items()):
        pair, side = divmod(i, 2)
        if not side:
            g.controller.set_array_pin_size(f'{path}.{pair}.Feet', 2, setup_undo_redo=False)
        foot = f'FootSets.{pair}.Feet.{side}.'
        g.wire(step, foot + 'AnkleBone', f'(Type=Bone,Name="{bone}")')
        if tips:
            for axis in ('X', 'Y'):
                g.wire(step, foot + 'StaticLocalOffset.' + axis, _comp(tips[i], axis))
        g.wire(step, foot + 'StaticLocalOffset.Z', drop)
        g.wire(step, foot + 'CollisionRadius', 5.)
        g.wire(step, foot + 'MaxHeelPeel', '(X=0,Y=0,Z=0)')
    # Left and right are already half a cycle apart. Offset each successive pair.
    phases = {2: (), 4: (0.75,), 6: (1/3, 2/3), 8: (0.25, 0.5, 0.75)}
    for pair, offset in enumerate(phases[len(drops)], 1):
        g.wire(step, f'FootSets.{pair}.PhaseOffset', offset)
    return step, g.read('Bone', driver)


def _foot(g, step, base, index):
    at = g.controller.add_array_node(unreal.RigVMOpCode.ARRAY_GET_AT_INDEX, 'FTransform',
                                     unreal.Transform.static_struct(), g._next_pos(is_exec=False),
                                     setup_undo_redo=False)
    g.wire(at, 'Array', (step, 'FeetTransforms'))
    g.wire(at, 'Index', index)
    return g.math('TransformMakeRelative', 'Local', Global=(at, 'Element'), Parent=base)


def _spider_tips(g, height):
    # Vanilla spider legs are pre-angled in the mesh. Distal face centres
    # (15 px from each pivot) relative to the 9 px hip height also fit cave spiders.
    tips = []
    for i in range(8):
        x, y, z = (1.17851, 0.83333, -0.83333) if i // 2 in (0, 3) else (0.63781, 1.287, -0.845)
        x = x if i < 4 else -x
        y = y if i % 2 else -y
        tips.append(g.scale(f'(X={x},Y={y},Z={z})', height))
    return tips


def _spider_function(asset, controller):
    """Swing a rigid, splayed leg around its original pivot without changing its length."""
    fn, g, p, ret = _define_function(
        asset, controller, 'SwingSpiderLeg', mutable=True,
        inputs=(('Bone', 'FName', None), ('Tip', 'FVector', None),
                ('Foot', 'FVector', None), ('Bob', 'float', None), ('Base', 'FTransform', None),
                ('Ground', 'float', None), ('Pitch', 'float', None), ('Terrain', 'bool', None),
                ('Blend', 'float', None), ('Inward', 'float', None)))
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    tip = p['Tip']
    hip = _translation(g.read('Bone', p['Bone'], initial=True))
    goal = g.vector('Sub', p['Foot'], hip)
    x, y = _comp(tip, 'X'), _comp(tip, 'Y')
    dx, dy = _comp(goal, 'X'), _comp(goal, 'Y')
    cross = sub(mul(x, dy), mul(y, dx))
    dot = g.math('FloatAdd', A=mul(x, dx), B=mul(y, dy))
    # Soften the extremes instead of holding the leg at a hard angular stop.
    angle = g.math('FloatAtan2', A=cross, B=dot)
    # Give the outer legs room to fan out, compress only the side facing a neighbour.
    inward = g.math('FloatGreater', A=mul(angle, p['Inward']), B=0.)
    narrow = mul(0.145, g.math('FloatAtan', Value=mul(13., angle)))
    wide = mul(0.31, g.math('FloatAtan', Value=mul(5.6, angle)))
    yaw = g.math('FloatSelectBool', Condition=inward, IfTrue=narrow, IfFalse=wide)
    bearing = g.unit(g.math('VectorMake', X=x, Y=y))
    bearing = g.math('QuaternionRotateVector', Quaternion=_turn(g, YAW, yaw), Vector=bearing)
    lift = g.math('FloatMax', A=0., B=_comp(p['Foot'], 'Z'))
    z = add(_comp(tip, 'Z'), sub(lift, p['Bob']))

    def place(vertical):
        radius_sq = sub(g.vector('Dot', tip, tip), mul(vertical, vertical))
        radius = g.math('FloatSqrt', Value=g.math('FloatMax', A=0., B=radius_sq))
        aim = g.vector('Add', g.scale(bearing, radius), g.math('VectorMake', Z=vertical))
        local = g.math('QuaternionRotateVector', Quaternion=_turn(g, PITCH, mul(-1., p['Pitch'])), Vector=aim)
        rot = g.math('QuaternionFromTwoVectors', A=tip, B=local)
        pose = g.math('TransformMake', Translation=hip, Rotation=rot)
        g.write('Bone', p['Bone'], pose, local=True)

    branch = g.branch(p['Terrain'])
    # Trace the nominal horizontal reach, never last frame's adjusted foot.
    # This avoids alternating between treads while parked across a vertical edge.
    reach = g.math('FloatSqrt', Value=add(mul(x, x), mul(y, y)))
    offset = g.vector('Add', hip, g.scale(bearing, mul(0.89, reach)))
    offset = g.math('VectorMake', X=_comp(offset, 'X'), Y=_comp(offset, 'Y'))
    point = g.vector('Add', _translation(p['Base']),
                     g.math('QuaternionRotateVector', Quaternion=_rotation(p['Base']), Vector=offset))
    # The tip retracts toward the pivot as the leg swings down. Sweep across
    # that envelope to clear the upper tread before extending to the lower one.
    above = g.vector('Add', point, g.math('VectorMake', Z=add(p['Ground'], 180.)))
    below = g.vector('Add', point, g.math('VectorMake', Z=sub(p['Ground'], 200.)))
    trace = g.node('RigUnit_SphereTraceByTraceChannel', Start=above, End=below, Radius=mul(0.48, reach))
    floor = g.math('FloatSelectBool', Condition=(trace, 'bHit'),
                   IfTrue=_comp((trace, 'HitLocation'), 'Z'), IfFalse=p['Ground'])
    # Filter the sampled tread, not its distance from the moving body. Otherwise
    # a rapid landing pulls the tips under the floor until the filter catches up.
    floor = _ease_contact(g, floor, p['Blend'])
    delta = sub(sub(floor, p['Ground']), mul(_comp(hip, 'X'), g.math('FloatSin', Value=p['Pitch'])))
    length = _comp(hip, 'Z')
    delta = g.math('FloatClamp', Value=delta, Minimum=mul(-0.48, length), Maximum=length)
    place(add(z, delta))
    g.event = branch, 'False'
    place(z)
    g.event = branch, 'Completed'
    _finish_function(g, ret, mutable=True)
    return fn


def _spider(g, swing, step, base, tips, height, previous, dt, reset, lively, terrain):
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    feet = [_translation(_foot(g, step, base, i)) for i in range(8)]
    lifts = [_comp(foot, 'Z') for foot in feet]
    # Filter the support transfer separately from the motion of the target.
    weight = _weight(g, dt, reset, g.channel('Float', 'Cushion'), 0.045)
    pulse = add(add(lifts[0], lifts[1]), add(lifts[6], lifts[7]))
    bob = g.math('FloatLerp', A=sub(_comp(previous, 'Z'), height),
                 B=mul(mul(pulse, 0.105), g.channel('Float', 'Bob')), T=weight)
    sway = g.math('FloatLerp', A=_comp(previous, 'X'), B=sub(lifts[0], lifts[1]), T=weight)
    twist = mul(mul(g.math('FloatDiv', A=sway, B=height), lively), g.channel('Float', 'Sway'))
    _history(g, 'BodyMotion', g.math('VectorMake', X=sway, Z=add(height, bob)))
    _history(g, 'PreviousPose', base)
    # The lowest corner of each resting foot sits about 0.32 px above the origin.
    pitch, ground = _comp(terrain, 'Y'), _comp(terrain, 'Z')
    pivot = g.math('VectorMake', Z=height)
    incline = _turn(g, PITCH, pitch)
    shift = g.vector('Sub', pivot, g.math('QuaternionRotateVector', Quaternion=incline, Vector=pivot))
    pos = g.vector('Add', shift, g.math('VectorMake', Z=add(ground, sub(bob, mul(0.036, height)))))
    body = g.math('TransformMake', Translation=pos, Rotation=incline)
    g.write('Bone', 'root', g.math('TransformMakeAbsolute', 'Global', Local=body, Parent=base))
    blend = _weight(g, dt, reset, 1., 0.042)
    enabled = g.channel('Bool', 'Terrain')
    for i, bone in enumerate(SPIDER_LEGS):
        if i % 4 == 0:
            g.lane()
        inward = (-1., 1., 1., -1., -1., 1., 1., -1.)[i]
        g.call(swing, _is_exec=True, Bone=bone, Tip=tips[i], Foot=feet[i], Inward=inward,
               Bob=bob, Base=base, Pitch=pitch, Ground=ground, Terrain=enabled, Blend=blend)
    _pose(g, 'body1', _turn(g, ROLL, mul(-0.55, twist)))
    _pose(g, 'head', _turn(g, YAW, mul(0.33, twist)))


def _sniffer_leg_function(asset, controller):
    """Share the stride between translation and rotation of a short, broad foot."""
    fn, g, p, ret = _define_function(
        asset, controller, 'SwingSnifferLeg', mutable=True,
        inputs=(('Bone', 'FName', None), ('Foot', 'FVector', None), ('Length', 'float', None)))
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    rest = _translation(g.read('Bone', p['Bone'], initial=True, local=True))
    delta = g.vector('Sub', p['Foot'], rest)
    length = p['Length']
    dx = g.math('FloatClamp', Value=g.math('FloatDiv', A=_comp(delta, 'X'), B=length),
                Minimum=-0.70, Maximum=0.70)
    pitch = mul(0.64, dx)
    # Keep the lower edge of the 8 px wide foot planted as it rolls over its corner.
    edge = mul(4/9, g.math('FloatAbs', Value=g.math('FloatSin', Value=pitch)))
    drop = g.math('FloatSub', A=1., B=g.math('FloatCos', Value=pitch))
    lift = g.math('FloatMax', A=0., B=_comp(p['Foot'], 'Z'))
    rise = g.math('FloatAdd', A=lift, B=mul(length, g.math('FloatSub', A=edge, B=drop)))
    shift = g.math('VectorMake', X=mul(mul(0.36, dx), length), Z=rise)
    pose = g.math('TransformMake', Translation=g.vector('Add', rest, shift), Rotation=_turn(g, PITCH, pitch))
    g.write('Bone', p['Bone'], pose, local=True)
    _finish_function(g, ret, mutable=True)
    return fn


def _sniffer(g, swing, step, base, length, dt, reset, lively, terrain):
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    feet = [_translation(_foot(g, step, base, i)) for i in range(6)]
    # The body and legs are siblings. Let the shoulders carry the weight
    # without rocking the planted feet or tracing each of the six soles.
    left, right = (g.math('FloatMax', A=0., B=_comp(foot, 'Z')) for foot in feet[:2])
    blend = _weight(g, dt, reset, g.channel('Float', 'Cushion'), 0.065)
    pulse = _ease_contact(g, add(left, right), blend)
    sway = _ease_contact(g, g.math('FloatSub', A=left, B=right), blend)
    _history(g, 'BodyMotion', g.math('VectorMake', Z=length))
    _history(g, 'PreviousPose', base)
    slope = _comp(terrain, 'Y')
    incline = g.math('TransformMake', Translation=g.math('VectorMake', Z=_comp(terrain, 'Z')),
                     Rotation=_turn(g, PITCH, slope))
    g.write('Bone', 'root', g.math('TransformMakeAbsolute', 'Global', Local=incline, Parent=base))
    for i, bone in enumerate(SNIFFER_LEGS):
        g.call(swing, _is_exec=True, Bone=bone, Foot=feet[i], Length=length)
    g.lane()
    weight = g.math('FloatDiv', A=pulse, B=length)
    roll = mul(mul(0.28, g.channel('Float', 'Sway')), g.math('FloatDiv', A=sway, B=length))
    bob = mul(mul(-0.26, pulse), g.channel('Float', 'Bob'))
    _pose(g, 'body', _turn(g, ROLL, roll), bob)
    # Counter the slope on descent so the beak clears the landing.
    nod = mul(mul(-0.43, weight), g.channel('Float', 'Nod'))
    counter = g.math('FloatMax', A=_comp(terrain, 'X'), B=mul(-1.14, slope))
    _pose(g, 'head', _turn(g, PITCH, add(nod, counter)))
    ear = mul(_ease_contact(g, weight, blend), add(0.34, mul(0.25, lively)))
    _pose(g, 'left_ear', _turn(g, ROLL, mul(-1., ear)))
    _pose(g, 'right_ear', _turn(g, ROLL, ear))


def _ramp_height(g, center, front, rear, origin, span):
    """Interpolate across a 50 cm tread. Measure from the low side in either direction."""
    higher = g.math('FloatMax', A=front, B=rear)
    rise = g.math('FloatSub', A=higher, B=center)
    forward = g.math('FloatGreater', A=front, B=rear)
    uphill = g.math('VectorSelectBool', Condition=forward, IfTrue=span, IfFalse=g.scale(span, -1.))
    start = g.vector('Add', origin, g.math('VectorMake', Z=g.math('FloatAdd', A=center, B=1.)))
    edge = g.node('RigUnit_LineTraceByTraceChannel', Start=start, End=g.vector('Add', start, uphill))
    distance = g.length(g.vector('Sub', (edge, 'HitLocation'), start))
    u = g.math('FloatSub', A=1., B=g.math('FloatMul', A=distance, B=0.02))
    # Half-steps share a linear slope. Ease a whole block in one continuous
    # motion instead of holding at half height between the two probe hits.
    block = g.math('FloatGreater', A=rise, B=55.)
    smooth = g.math('FloatMul', A=g.math('FloatMul', A=u, B=u),
                    B=g.math('FloatSub', A=3., B=g.math('FloatMul', A=2., B=u)))
    progress = g.math('FloatSelectBool', Condition=block, IfTrue=smooth, IfFalse=u)
    ramp = g.math('FloatLerp', A=center, B=higher, T=progress)
    stepped = g.math('FloatMax', A=center, B=g.math('FloatMul', A=0.5, B=g.math('FloatAdd', A=front, B=rear)))
    valid = g.math('BoolAnd', A=(edge, 'bHit'), B=g.math('FloatGreater', A=rise, B=0.))
    amount = g.math('FloatSelectBool', Condition=block, IfTrue=1., IfFalse=g.channel('Float', 'Ramp'))
    blend = g.math('FloatSelectBool', Condition=valid, IfTrue=amount, IfFalse=0.)
    return g.math('FloatLerp', A=stepped, B=ramp, T=blend)


def _generic_drop(g, old, center, floor, z, hover, dt, reset):
    """Let a ground follower fall in time, even when the goal keeps moving fast."""
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    select = lambda test, a, b: g.math('FloatSelectBool', Condition=test, IfTrue=a, IfFalse=b)
    state = _history(g, 'TerrainVelocity')
    elapsed = _comp(state, 'X')
    falling = g.math('FloatGreater', A=elapsed, B=0.)
    ledge = g.math('FloatGreater', A=sub(_comp(old, 'Z'), center), B=55.)
    active = g.math('BoolOr', A=ledge, B=falling)
    active = g.math('BoolAnd', A=active, B=g.math('FloatLess', A=hover, B=0.01))
    active = g.math('BoolAnd', A=active, B=g.math('BoolNot', Value=reset))
    start = select(falling, _comp(state, 'Y'), _comp(old, 'X'))
    t = g.math('FloatAdd', A=elapsed, B=dt)
    # Reduced gravity for the small silhouette. Round the last 16 cm into
    # contact, without ever pulling the body down through a new obstacle.
    gap = sub(sub(start, mul(210., mul(t, t))), center)
    u = g.math('FloatClamp', Value=g.math('FloatAdd', A=0.5, B=mul(1/32, gap)), Minimum=0., Maximum=1.)
    clearance = select(g.math('FloatGreater', A=gap, B=16.), gap, mul(16., mul(u, u)))
    height = g.math('FloatMax', A=floor, B=g.math('FloatAdd', A=center, B=clearance))
    airborne = g.math('BoolAnd', A=active, B=g.math('FloatGreater', A=gap, B=-16.))
    return select(active, height, z), g.math('VectorMake', X=select(airborne, t, 0.), Y=start)


def _generic_ground(g, position, heading, dt, reset_ref, snap, goal_pos):
    """Ground offset, pitch and trace reference. A hover band skips small changes in elevation."""
    branch = g.branch(g.channel('Bool', 'Terrain'))
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    old = _history(g, 'TerrainMotion')
    # Only first evaluation or a far rewind resets the trace reference to goal.Z;
    # nearby backward scrubs and paused drags on elevated platforms keep old.Z.
    last = g.math('FloatSelectBool', Condition=reset_ref, IfTrue=_comp(goal_pos, 'Z'), IfFalse=_comp(old, 'Z'))
    xy = g.math('VectorMake', X=_comp(position, 'X'), Y=_comp(position, 'Y'))
    # Keep all three probes on the same 50 cm grid. A small lead compensates
    # for the time it takes the body to respond to a height change.
    max_pitch = g.channel('Float', 'MaxPitch')
    origin = g.vector('Add', xy, g.scale(heading, 10.))
    center = _floor_at(g, origin, last, last, up=155., high_up=455.)
    span = g.scale(heading, 50.)
    front = _floor_at(g, g.vector('Add', origin, span), center, center)
    rear = _floor_at(g, g.vector('Sub', origin, span), center, center)
    # Compare adjacent probes. A continuous staircase also spans 100 cm
    # end-to-end, but only an isolated block has a single rise that high.
    step = g.math('FloatMax', A=g.math('FloatAbs', Value=sub(front, center)),
                  B=g.math('FloatAbs', Value=sub(center, rear)))
    limit = g.math('FloatSelectBool', Condition=g.math('FloatGreater', A=step, B=55.),
                   IfTrue=0., IfFalse=mul(max_pitch, 0.017453293))
    slope = g.math('FloatAtan2', A=sub(front, rear), B=100.)
    slope = g.math('FloatClamp', Value=slope, Minimum=mul(-1., limit), Maximum=limit)
    pitch = g.math('FloatLerp', A=_comp(old, 'Y'), B=slope, T=_weight(g, dt, snap, 1., 0.065))
    floor = _ramp_height(g, center, front, rear, origin, span)
    hover = g.channel('Float', 'HoverHeight')
    # Keep the ledge under the trailing end until the rear probe clears it.
    # Requiring previous support prevents a wall behind us from lifting us.
    trailing = g.math('FloatMin', A=rear, B=last)
    hold = g.math('BoolAnd', A=g.math('FloatLess', A=hover, B=0.01),
                  B=g.math('FloatGreater', A=sub(trailing, center), B=55.))
    support = g.math('FloatSelectBool', Condition=hold, IfTrue=trailing, IfFalse=center)
    floor = g.math('FloatMax', A=floor, B=support)
    band = g.math('FloatMin', A=g.channel('Float', 'HeightTolerance'), B=hover)
    target = g.math('FloatClamp', Value=_comp(old, 'X'), Minimum=sub(floor, band), Maximum=add(floor, band))
    target = g.math('FloatSelectBool', Condition=snap, IfTrue=floor, IfFalse=target)
    rising = g.math('FloatGreater', A=target, B=_comp(old, 'X'))
    response = g.math('FloatSelectBool', Condition=rising, IfTrue=0.055, IfFalse=0.105)
    z = g.math('FloatLerp', A=_comp(old, 'X'), B=target, T=_weight(g, dt, snap, 1., response))
    # A high flyer can coast over a slab, then drift back down once it has clearance.
    z = g.math('FloatLerp', A=z, B=g.math('FloatMin', A=z, B=floor), T=_weight(g, dt, snap, 1., 0.9))
    z, fall = _generic_drop(g, old, support, floor, z, hover, dt, snap)
    _history(g, 'TerrainVelocity', fall)
    _history(g, 'TerrainMotion', g.math('VectorMake', X=z, Y=pitch, Z=support))
    # Place the visible ring at the target's destination floor + hover rather than the lagging root.
    goal_xy = g.math('VectorMake', X=_comp(goal_pos, 'X'), Y=_comp(goal_pos, 'Y'))
    goal_ref = g.math('FloatMax', A=support, B=_comp(goal_pos, 'Z'))
    goal_floor = _floor_at(g, goal_xy, goal_ref, support, up=155., high_up=455.)
    scale = g.math('VectorMake', X=TARGET_SIZE, Y=TARGET_SIZE, Z=TARGET_SIZE)
    ring = g.math('TransformMake', Translation=g.math('VectorMake', Z=add(add(goal_floor, hover), TARGET_LIFT)), Scale=scale)
    g.execute('SetShapeTransform', Control='target_ctrl', Transform=ring)
    g.event = branch, 'False'
    flat_ring = g.math('TransformMake', Translation=g.math('VectorMake', Z=add(hover, TARGET_LIFT)), Scale=scale)
    g.execute('SetShapeTransform', Control='target_ctrl', Transform=flat_ring)
    _history(g, 'TerrainVelocity', '(X=0,Y=0,Z=0)')
    _history(g, 'TerrainMotion', '(X=0,Y=0,Z=0)')
    g.event = branch, 'Completed'
    return _history(g, 'TerrainMotion')


def _generic_motion(g):
    """Drive one additive root without taking ownership of the underlying animation."""
    # The keyed goal is an independent offset. It must not inherit the animated root.
    g.start('InverseExecution')
    g.write('Control', 'target_ctrl', g.math('TransformMake'))
    g.start('BeginExecution')
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    div = lambda a, b: g.math('FloatDiv', A=a, B=g.math('FloatMax', A=b, B=0.0001))
    select = lambda test, a, b: g.math('FloatSelectBool', Condition=test, IfTrue=a, IfFalse=b)
    channel = lambda name: g.channel('Float', name)
    sequence_time = g.node('RigVMFunction_GetAbsoluteTime', 'RigVM'), 'Result'
    tick = g.node('RigVMFunction_GetDeltaTime', 'RigVM'), 'Result'
    locked = g.channel('Bool', 'SequenceTime')
    state = _history(g, 'BodyMotion')
    clock = _history(g, 'ClockState')
    # The viewport keeps ticking even when Sequencer is paused. Seeking changes
    # only the destination. Switching clock modes preserves pose, speed and float phase.
    locked_f = select(locked, 1., 0.)
    was_locked_f = _comp(clock, 'Y')
    was_locked = g.math('FloatGreater', A=was_locked_f, B=0.5)
    switched = g.math('FloatGreater', A=g.math('FloatAbs', Value=sub(locked_f, was_locked_f)), B=0.5)
    elapsed = sub(sequence_time, _comp(clock, 'X'))
    first_eval = g.math('FloatLess', A=_comp(state, 'Z'), B=0.5)
    rewind = g.math('BoolAnd', A=g.math('BoolAnd', A=locked, B=was_locked), B=g.math('FloatLess', A=elapsed, B=0.))
    reset = g.math('BoolOr', A=first_eval, B=rewind)
    live_dt = g.math('FloatClamp', Value=tick, Minimum=0., Maximum=1/15)
    seq_dt = g.math('FloatMax', A=elapsed, B=0.)
    dt = select(reset, 0., select(switched, 0., select(locked, seq_dt, live_dt)))
    now = select(reset, select(locked, sequence_time, 0.), add(_comp(state, 'X'), dt))
    goal = g.read('Control', 'target_ctrl')
    goal_pos = _translation(goal)
    prev_pose = _history(g, 'PreviousPose')
    paused = g.math('FloatLess', A=dt, B=0.000001)
    old = _translation(prev_pose)
    delta = g.vector('Sub', goal_pos, old)
    distance = g.length(delta)
    far_jump = g.math('FloatGreater', A=distance, B=150.)
    reset_ref = g.math('BoolOr', A=first_eval, B=g.math('BoolAnd', A=reset, B=far_jump))
    speed = channel('Speed')
    smooth = channel('Smoothing')
    ease = _weight(g, dt, reset, smooth, 1.)
    # Z encodes 1 + current speed (zero is reserved for uninitialised state).
    # Limit acceleration on departure; the approach half-life brakes near the goal.
    prior_speed = g.math('FloatMax', A=0., B=sub(_comp(state, 'Z'), 1.))
    ramp = g.math('FloatMin', A=1., B=div(dt, smooth))
    cruising = g.math('FloatMin', A=speed, B=add(prior_speed, mul(speed, ramp)))
    travel = g.math('FloatMin', A=mul(distance, ease), B=mul(cruising, dt))
    velocity = select(reset, 0., select(paused, prior_speed, div(travel, dt)))
    pos = g.math('VectorLerp', A=old, B=goal_pos, T=select(reset, 1., div(travel, distance)))
    g.lane()
    auto_facing = g.channel('Bool', 'AutoFacing')
    manual = g.math('QuaternionRotateVector', Quaternion=_rotation(goal), Vector=ROLL)
    prev_manual = g.math('QuaternionRotateVector', Quaternion=_rotation(prev_pose), Vector=ROLL)
    rot_edited = g.length(g.vector('Sub', manual, prev_manual))
    rot_drag = g.math('BoolAnd', A=g.math('BoolNot', Value=auto_facing),
                      B=g.math('BoolAnd', A=paused, B=g.math('FloatGreater', A=rot_edited, B=0.001)))
    snap_rot = g.math('BoolOr', A=reset, B=rot_drag)
    use_travel = g.math('BoolAnd', A=auto_facing, B=g.math('BoolNot', Value=reset))
    direction = g.math('VectorSelectBool', Condition=use_travel, IfTrue=delta, IfFalse=manual)
    x, y = _comp(direction, 'X'), _comp(direction, 'Y')
    prior = select(reset, 0., _comp(state, 'Y'))
    yaw = select(g.math('FloatGreater', A=add(mul(x, x), mul(y, y)), B=0.01),
                 g.math('FloatAtan2', A=y, B=x), prior)
    angle = sub(yaw, prior)
    shortest = g.math('FloatAtan2', A=g.math('FloatSin', Value=angle), B=g.math('FloatCos', Value=angle))
    turn = mul(mul(channel('TurnSpeed'), dt), 0.017453293)
    change = g.math('FloatClamp', Value=shortest, Minimum=mul(-1., turn), Maximum=turn)
    yaw = select(snap_rot, yaw, add(prior, change))
    facing = _turn(g, YAW, yaw)
    heading = g.math('QuaternionRotateVector', Quaternion=facing, Vector=ROLL)
    ground = _generic_ground(g, pos, heading, dt, reset_ref, reset, goal_pos)
    g.lane()
    # Sample a fixed noise field at sequence time. Never integrate random offsets.
    phase = add(channel('Phase'), mul(now, channel('Frequency')))
    noise = g.node('RigVMFunction_NoiseFloat', 'RigVM', Value=phase, Frequency=1., Speed=0.,
                   Minimum=-0.5, Maximum=0.5), 'Result'
    bob = mul(noise, channel('Float'))
    activity = select(g.math('FloatGreater', A=speed, B=0.), g.math('FloatMin', A=1., B=div(velocity, speed)), 0.)
    wave = g.math('FloatSin', Value=mul(6.2831853, phase))
    roll = mul(mul(wave, activity), mul(channel('Sway'), 0.017453293))
    pitch = _turn(g, PITCH, _comp(ground, 'Y'))
    tilt = g.math('QuaternionMul', A=pitch, B=_turn(g, ROLL, roll))
    rot = g.math('QuaternionMul', A=facing, B=tilt)
    height = add(_comp(ground, 'X'), channel('HoverHeight'))
    offset = g.math('VectorMake', Z=add(height, bob))
    motion = g.math('TransformMake', Rotation=rot, Translation=g.vector('Add', pos, offset))
    source = g.read('Bone', 'root')
    # Keep simulating behind a baked FK section. Only gate the final root write.
    driven = g.math('TransformMakeAbsolute', 'Global', Local=source, Parent=motion)
    g.write('Bone', 'root', g.math('TransformLerp', A=driven, B=source,
                                   T=select(g.channel('Bool', 'BakedMotion'), 1., 0.)))
    _history(g, 'PreviousPose', g.math('TransformMake', Translation=pos, Rotation=_rotation(goal)))
    _history(g, 'BodyMotion', g.math('VectorMake', X=now, Y=yaw, Z=add(1., velocity)))
    _history(g, 'ClockState', g.math('VectorMake', X=sequence_time, Y=locked_f, Z=1.))


def _build(asset, kind):
    quad, spider, sniffer = kind == 'quadruped', kind == 'spider', kind == 'sniffer'
    c = asset.get_controller()
    nodes = list(asset.get_default_model().get_nodes())
    if nodes:
        c.remove_nodes(nodes, setup_undo_redo=False)
    lib = asset.get_or_create_local_function_library()
    fc = asset.get_controller(lib)
    for fn in reversed(list(lib.get_functions())):
        fc.remove_function_from_library(fn.get_name(), setup_undo_redo=False)
    _controls(asset, kind)
    if not any(str(v.name) == 'PreviousPose' for v in asset.get_member_variables()):
        asset.add_member_variable('PreviousPose', '/Script/CoreUObject.Transform', False, False, '')
    variables = ['BodyMotion', 'TerrainMotion', 'TerrainVelocity']
    if kind == 'generic':
        variables.append('ClockState')
    if quad:
        variables.append('PawBalance')
    for name in variables:
        if not any(str(v.name) == name for v in asset.get_member_variables()):
            asset.add_member_variable(name, '/Script/CoreUObject.Vector', False, False, '')
    g = _WalkGraph(c)
    if kind == 'generic':
        _generic_motion(g)
        return
    if kind != 'biped':
        # Keep real parent chains, including root-only legs and species-specific head parts.
        g.start('PrepareForExecution')
        g.execute('HierarchyImportFromSkeleton', bIncludeCurves=True, bIncludeVirtualBones=False)
    g.start('BeginExecution')
    # DeltaFromPrevious returns previous minus current time. Forget the old heading on loop.
    now = g.node('RigVMFunction_GetAbsoluteTime', 'RigVM'), 'Result'
    diff = g.node('RigVMFunction_DeltaFromPreviousFloat', 'RigVM', Value=now), 'Delta'
    rewind = g.math('FloatGreater', A=diff, B=0.001)
    _goal(g, rewind)
    g.lane()
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    lively = g.channel('Float', 'Lively')
    bones = {'spider': SPIDER_LEGS, 'sniffer': SNIFFER_LEGS, 'quadruped': QUAD_LEGS,
             'biped': ('left_leg', 'right_leg')}[kind]
    if quad:
        rests = {n: _translation(g.read('Bone', n, initial=True)) for n in bones}
        hips = {n: _comp(pos, 'Z') for n, pos in rests.items()}
        drops = {n: mul(-1., z) for n, z in hips.items()}
        length = g.math('FloatMin', A=hips['left_front_leg'], B=hips['left_hind_leg'])
    else:
        height = _comp(_translation(g.read('Bone', bones[0], initial=True)), 'Z')
        drops = dict.fromkeys(bones, mul(-1., height))
        length = add(height, g.channel('Float', 'SoleDrop')) if kind == 'biped' else height
    length = g.math('FloatMax', A=10., B=length)
    tips = _spider_tips(g, length) if spider else None
    step, pelvis = _steps(g, length, drops, lively, rewind, tips)
    origin = _translation(pelvis)
    flat = g.math('VectorMake', X=_comp(origin, 'X'), Y=_comp(origin, 'Y'))
    dt = g.node('RigVMFunction_GetDeltaTime', 'RigVM'), 'Result'
    previous = _history(g, 'BodyMotion')
    reset = g.math('BoolOr', A=rewind, B=g.math('FloatLess', A=_comp(previous, 'Z'), B=1.))
    smooth = g.channel('Float', 'Smoothing')
    # Keep the feet in rig space. Recompute their reach from the filtered root.
    xy = g.math('VectorLerp', A=_translation(_history(g, 'PreviousPose')), B=flat,
                T=_weight(g, dt, reset, smooth, 0.022))
    base = g.math('TransformMake', Translation=xy, Rotation=_rotation(pelvis))
    profile = _profile_function(asset, fc, quad or sniffer, spider)
    axles = None
    spider_support = None
    if sniffer:
        # The front sole ends at 19 px. Lead it by only 3 px on stairs.
        heading = g.math('QuaternionRotateVector', Quaternion=_rotation(base), Vector=ROLL)
        axles = mul(22/9, length), mul(-19/9, length), heading, None
    elif quad:
        front_x, hind_x = (_comp(rests[n], 'X') for n in ('left_front_leg', 'left_hind_leg'))
        heading = g.math('QuaternionRotateVector', Quaternion=_rotation(base), Vector=ROLL)
        axles = front_x, hind_x, heading, _standing_function(asset, fc)
    elif spider:
        heading = g.math('QuaternionRotateVector', Quaternion=_rotation(base), Vector=ROLL)
        spider_support = g.scale(heading, length), _spider_support_function(asset, fc)
    # Circle_Thick is 10 cm across at unit scale. Fit the visible ring to the
    # rest pose so strides and slopes never resize it or change the keyed goal.
    target_size = TARGET_SIZE
    if quad:
        target_size = g.math('FloatMax', A=TARGET_SIZE, B=mul(0.16, sub(front_x, hind_x)))
    elif spider or sniffer:
        target_size = g.math('FloatMax', A=TARGET_SIZE, B=mul(0.50 if sniffer else 0.43, length))
    terrain = _terrain(g, xy, reset, dt, profile, axles, spider_support, target_size)
    if sniffer:
        _sniffer(g, _sniffer_leg_function(asset, fc), step, base, length, dt, reset, lively, terrain)
        return
    if spider:
        _spider(g, _spider_function(asset, fc), step, base, tips, length, previous, dt, reset, lively, terrain)
        return
    plan = _leg_function(asset, fc, quad)
    legs = []
    for i, bone in enumerate(bones):
        foot = _foot(g, step, base, i)
        if quad:
            hip = g.math('VectorMake', X=_comp(rests[bone], 'X'), Y=_comp(rests[bone], 'Y'))
            legs.append(g.call(plan, Foot=foot, Hip=hip, Lively=lively,
                               Effort=_comp(terrain, 'X'),
                               Length=g.math('FloatMax', A=hips[bone], B=1.),
                               Depth=g.channel('Float', 'FrontDepth' if i < 2 else 'HindDepth'),
                               Center=g.channel('Float', 'FrontOffset' if i < 2 else 'HindOffset'),
                               Width=g.channel('Float', 'HalfWidth'),
                               Side=mul(1. if i % 2 == 0 else -1., g.channel('Float', 'Inset'))))
        else:
            hip = _translation(g.read('Bone', bone, initial=True, local=True))
            legs.append(g.call(plan, Foot=foot, Hip=hip, Bend=g.has_offset(SIDES[i] + '_shin'),
                               Length=length, Depth=g.channel('Float', 'SoleDepth'), Lively=lively,
                               Effort=_comp(terrain, 'X')))
    if quad:
        place = _place_leg_function(asset, fc)
        paw = _paw_function(asset, fc)
        seat = _seat_function(asset, fc)
        _quadruped(g, legs, base, rests, dt, reset, previous, smooth, lively, length, terrain, place, paw, seat, hips)
        return
    left, right = legs
    support = g.math('FloatMax', A=(left, 'Support'), B=(right, 'Support'))
    bob = g.math('FloatLerp', A=length, B=support, T=g.channel('Float', 'Bob'))
    height = g.math('FloatLerp', A=_comp(previous, 'Z'), B=bob,
                    T=_weight(g, dt, reset, g.channel('Float', 'Cushion'), 0.048))
    # Limit delayed descent to the available 2 cm hip travel plus 4 mm sole tolerance.
    height = g.math('FloatMin', A=height, B=add(support, 2.4))
    sway = sub((left, 'Lift'), (right, 'Lift'))
    swing = mul(0.5, sub((left, 'Swing'), (right, 'Swing')))
    weight = _weight(g, dt, reset, smooth, 0.041)
    sway = g.math('FloatLerp', A=_comp(previous, 'X'), B=sway, T=weight)
    swing = g.math('FloatLerp', A=_comp(previous, 'Y'), B=swing, T=weight)
    _history(g, 'BodyMotion', g.math('VectorMake', X=sway, Y=swing, Z=height))
    _history(g, 'PreviousPose', base)
    elevated = g.vector('Add', xy, g.math('VectorMake', Z=_comp(terrain, 'Z')))
    g.write('Bone', 'root', g.math('TransformMake', Translation=elevated, Rotation=_rotation(base)))
    g.write('Bone', 'pelvis', g.math('TransformMake', Translation=g.math('VectorMake', Z=height)), local=True)
    max_rise = mul(add(0.155, mul(0.1, _comp(terrain, 'X'))), length)
    for side, leg in zip(SIDES, legs):
        g.lane()
        rise = g.math('FloatClamp', Value=sub((leg, 'Clearance'), height),
                      Minimum=-2., Maximum=max_rise)
        rot = g.math('QuaternionMul', A=_turn(g, ROLL, (leg, 'Roll')), B=_turn(g, PITCH, (leg, 'Pitch')))
        _pose(g, side + '_leg', rot, rise)
        _pose(g, side + '_shin', _turn(g, PITCH, (leg, 'Knee')))
    g.lane()
    twist = mul(mul(swing, lively), -0.28)
    roll = mul(mul(sway, lively), mul(-0.2, g.channel('Float', 'Sway')))
    effort = mul(_comp(terrain, 'X'), lively)
    lean = g.math('QuaternionMul', A=_turn(g, ROLL, roll), B=_turn(g, PITCH, mul(-0.14, effort)))
    _pose(g, 'body', g.math('QuaternionMul', A=_turn(g, YAW, twist), B=lean))
    counter = g.math('QuaternionMul', A=_turn(g, ROLL, mul(-0.6, roll)),
                     B=_turn(g, YAW, mul(-0.82, twist)))
    _pose(g, 'head', g.math('QuaternionMul', A=counter, B=_turn(g, PITCH, mul(0.1, effort))))
    reach = add(mul(1.47, g.channel('Float', 'Reach')), mul(0.36, effort))
    arm_swing = mul(swing, g.channel('Float', 'Swing'))
    for side, op in zip(SIDES, (sub, add)):
        _pose(g, side + '_arm', _turn(g, PITCH, op(reach, arm_swing)))


def _quadruped(g, legs, base, rests, dt, reset, previous, smooth, lively, length, terrain, place, paw, seat, hips):
    """Pitch the legs partway with the torso, keeping the original stride underneath."""
    add = lambda a, b: g.math('FloatAdd', A=a, B=b)
    sub = lambda a, b: g.math('FloatSub', A=a, B=b)
    mul = lambda a, b: g.math('FloatMul', A=a, B=b)
    g.lane()
    fl, fr, hl, hr = legs
    front = g.math('FloatMax', A=(fl, 'Support'), B=(fr, 'Support'))
    hind = g.math('FloatMax', A=(hl, 'Support'), B=(hr, 'Support'))
    support = g.math('FloatMax', A=front, B=hind)
    bob = mul(mul(0.5, add(front, hind)), g.channel('Float', 'Bob'))
    z = g.math('FloatLerp', A=sub(_comp(previous, 'Z'), length), B=bob,
               T=_weight(g, dt, reset, g.channel('Float', 'Cushion'), 0.045))
    z = g.math('FloatMin', A=z, B=add(support, 2.4))
    side = sub(add((fl, 'Lift'), (hl, 'Lift')), add((fr, 'Lift'), (hr, 'Lift')))
    fore = sub(add((fl, 'Lift'), (fr, 'Lift')), add((hl, 'Lift'), (hr, 'Lift')))
    weight = _weight(g, dt, reset, smooth, 0.045)
    sway = g.math('FloatLerp', A=_comp(previous, 'X'), B=side, T=weight)
    pitch = g.math('FloatLerp', A=_comp(previous, 'Y'), B=fore, T=weight)
    _history(g, 'BodyMotion', g.math('VectorMake', X=sway, Y=pitch, Z=add(z, length)))
    _history(g, 'PreviousPose', base)
    angle = _comp(terrain, 'Y')
    follow = mul(0.34, angle)
    slope = _turn(g, PITCH, angle)
    mid = g.math('VectorLerp', A=rests['left_front_leg'], B=rests['left_hind_leg'], T=0.5)
    shift = g.vector('Sub', mid, g.math('QuaternionRotateVector', Quaternion=slope, Vector=mid))
    # Counter the horizontal displacement of the angled legs at the hips.
    back = mul(-1., mul(length, g.math('FloatSin', Value=follow)))
    shift = g.vector('Add', shift, g.math('VectorMake', X=back, Z=_comp(terrain, 'Z')))
    incline = g.math('TransformMake', Translation=shift, Rotation=slope)
    inclined = g.math('TransformMakeAbsolute', 'Global', Local=incline, Parent=base)
    lean = mul(mul(sway, lively), mul(-0.15, g.channel('Float', 'Sway')))
    rock = mul(mul(pitch, lively), 0.105)
    tilt = g.math('QuaternionMul', A=_turn(g, ROLL, lean), B=_turn(g, PITCH, rock))
    body = g.math('TransformMake', Translation=g.math('VectorMake', Z=z), Rotation=tilt)
    root = g.math('TransformMakeAbsolute', 'Global', Local=body, Parent=inclined)
    poses = {}
    for bone, leg in zip(QUAD_LEGS, legs):
        node = g.call(place, Base=base, Incline=incline, Rest=rests[bone], Length=length,
                      BodyZ=z, Clearance=(leg, 'Clearance'), Pitch=(leg, 'Pitch'),
                      Roll=(leg, 'Roll'), Follow=follow)
        poses[bone] = node, 'Pose'
    _ground_paws(g, paw, seat, poses, hips, length, dt, reset, root, base, angle)
    g.lane()
    nod = mul(mul(g.channel('Float', 'Nod'), lively), g.math('FloatDiv', A=z, B=length))
    counter = g.math('QuaternionMul', A=_turn(g, ROLL, mul(-0.7, lean)),
                     B=_turn(g, PITCH, sub(sub(mul(0.65, nod), rock), mul(0.5, angle))))
    # The horse's head, mane and muzzle are siblings. Move their common parent.
    exists = g.node('RigUnit_ItemExists', Item='(Type=Bone,Name="head_parts")')
    branch = g.branch((exists, 'Exists'))
    for output, bone in (('True', 'head_parts'), ('False', 'head')):
        g.event = branch, output
        rest = g.read('Bone', bone, initial=True, local=True)
        _pose(g, bone, g.math('QuaternionMul', A=counter, B=_rotation(rest)))


def ensure_locomotor_rig(profile='biped', *, rebuild=False):
    """Create the shared walk master on first use. Rebuild only on explicit request."""
    if profile not in RIG_PATHS:
        raise ValueError(f'Unknown locomotor profile: {profile}')
    path = RIG_PATHS[profile]
    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(path):
        asset = unreal.load_asset(path)
        if not rebuild:
            return asset
    else:
        lib.make_directory(BODY_RIG_DIR)
        asset = unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(path)
    editors = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    editors.close_all_editors_for_asset(asset)
    asset.set_auto_vm_recompile(False)
    try:
        _build(asset, profile)
    finally:
        asset.set_auto_vm_recompile(True)
    editors.open_editor_for_assets([asset])
    try:
        asset.recompile_vm()
    finally:
        editors.close_all_editors_for_asset(asset)
    lib.set_metadata_tag(asset, LOCOMOTOR_TAG, LOCOMOTOR_VERSIONS[profile])
    if not lib.save_loaded_asset(asset):
        raise RuntimeError(f'无法保存运动绑定 {path}')
    return asset
