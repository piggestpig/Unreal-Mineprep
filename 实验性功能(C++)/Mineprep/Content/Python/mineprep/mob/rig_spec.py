"""Shared master paths, channel contracts and bone names. No editor or builder imports."""
from __future__ import annotations


BODY_RIG_DIR = '/Game/Mineprep/生物模型rigs/Rig'
BIPED_RIG_PATH = f'{BODY_RIG_DIR}/CR_MC_Biped'
QUADRUPED_RIG_PATH = f'{BODY_RIG_DIR}/CR_MC_Quadruped'
BODY_VERSION_TAG = 'Mineprep.BodyRigVersion'
BODY_VERSION = '9'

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


PHYSICS_RIG_PATH = BODY_RIG_DIR + '/CR_MC_PhysicsOverlay'
PHYSICS_VERSION_TAG = 'Mineprep.PhysicsRigVersion'
PHYSICS_VERSION = '4'

PHYSICS_DEFAULTS = {
    'Physics_Alpha': 1.0, 'Ragdoll': False, 'Follow_Amount': 0.5,
    'Follow_Legs': False, 'Collision_Mode': 0, 'Follow_Strength': 0.5, 'Damping': 0.5,
    'Gravity_Scale': 1.0, 'Recovery_Time': 0.35, 'Recover_In_Place': True,
    'Impulse': (0.0, 0.0, 0.0), 'Impulse_Target': 0, 'Impulse_Trigger': 0,
}
COLLISION_MODES = {'auto': 0, 'off': 1, 'static': 2}
IMPULSE_TARGETS = {'all': 0, 'body': 1, 'head': 2, 'pelvis': 3, 'arms': 4, 'legs': 5}


LOCOMOTOR_RIG_PATH = BODY_RIG_DIR + '/CR_MC_Locomotor_Biped'
QUADRUPED_LOCOMOTOR_PATH = BODY_RIG_DIR + '/CR_MC_Locomotor_Quadruped'
SPIDER_LOCOMOTOR_PATH = BODY_RIG_DIR + '/CR_MC_Locomotor_Spider'
SNIFFER_LOCOMOTOR_PATH = BODY_RIG_DIR + '/CR_MC_Locomotor_Sniffer'
GENERIC_LOCOMOTOR_PATH = BODY_RIG_DIR + '/CR_MC_Locomotor_Generic'
RIG_PATHS = {'biped': LOCOMOTOR_RIG_PATH, 'quadruped': QUADRUPED_LOCOMOTOR_PATH,
             'spider': SPIDER_LOCOMOTOR_PATH, 'sniffer': SNIFFER_LOCOMOTOR_PATH,
             'generic': GENERIC_LOCOMOTOR_PATH}
LOCOMOTOR_TAG = 'Mineprep.LocomotorVersion'
SIDES = ('left', 'right')
PAIRS = ('front', 'hind')
QUAD_LEGS = tuple(f'{side}_{pair}_leg' for pair in PAIRS for side in SIDES)
SNIFFER_LEGS = tuple(f'{side}_{pair}_leg' for pair in ('front', 'mid', 'hind') for side in SIDES)
SPIDER_LEGS = tuple(f'{side}_{pair}_leg' for pair in ('front', 'middle_front', 'middle_hind', 'hind')
                    for side in SIDES)


# Avoid `/`, `()`, `°`, `:` in Control Rig DisplayName: UE sanitizes punctuation to `_`
# and splits `/` as a namespace separator (truncating everything before `/`).
GENERIC_CHANNELS = {
    'Speed': ('移动速度 Speed cm每秒', 150., 0., 1500.),
    'TurnSpeed': ('转向速度 Turn 度每秒', 240., 0., 1080.),
    'Smoothing': ('跟随缓冲 Smoothing 秒', 0.12, 0., 2.),
    'HoverHeight': ('悬浮高度 Hover cm', 0., 0., 1000.),
    'HeightTolerance': ('高度容差 Tolerance cm', 0., 0., 1000.),
    'MaxPitch': ('最大坡角 Pitch 度', 0., 0., 75.),
    'Ramp': ('台阶平滑 Ramp', 1., 0., 1.),
    'Sway': ('移动摇摆 Sway 度', 0., 0., 30.),
    'Float': ('漂浮幅度 Float cm', 0., 0., 100.),
    'Frequency': ('起伏频率 Frequency', 0.6, 0., 5.),
    'Phase': ('相位 Phase', 0., 0., 256.),
}


LOCOMOTOR_VERSIONS = {'biped': '8', 'quadruped': '7', 'spider': '7', 'sniffer': '3', 'generic': '8'}


BEND_SOLVER_CR_PATH = '/Game/Mineprep/生物模型rigs/Core/CR_MineprepBendSolver'
BEND_POST_ABP_PATH = '/Game/Mineprep/生物模型rigs/Core/ABP_MineprepBendSolver'
BEND_FACE3D_POST_ABP_PATH = '/Game/Mineprep/生物模型rigs/Core/ABP_MineprepFace3DBend'
BEND_SOLVER_VERSION = '4'
MAX_SHARP_BEND_DEG = 90.0
BEND_SOLVER_VERSION_TAG = 'Mineprep.BendSolverVersion'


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


HAIR_DYNAMICS_DIR = '/Game/Mineprep/生物模型rigs/Core'
HAIR_DYNAMICS_CR_PATH = f'{HAIR_DYNAMICS_DIR}/CR_MineprepHairDynamics'
HAIR_DYNAMICS_ABP_PATH = f'{HAIR_DYNAMICS_DIR}/ABP_MineprepHairDynamics'
HAIR_DYNAMICS_VERSION_TAG = 'Mineprep.HairDynamicsVersion'
HAIR_DYNAMICS_VERSION = '4'
