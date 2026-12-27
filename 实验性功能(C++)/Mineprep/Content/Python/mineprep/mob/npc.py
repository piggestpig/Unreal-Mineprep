"""通用 NPC 装配、共享动作集构建与按需动画导出。

纯 Python 体检/配置/序列化逻辑可在 UE 外直接离线单元测试；
UE 侧装配接口负责读取骨骼网格体、创建/复用 ``PDA_NPCAnimSet`` 资产、
按需以精简 30 fps 导出特殊生物动作并放置 ``通用NPC`` 实例。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import re

NPC_BP_PATH = '/Game/Mineprep/生物模型rigs/Core/通用NPC'
SPLIT_NPC_BP_PATH = '/Game/Mineprep/生物模型rigs/Core/通用头身分离NPC'
ANIM_BP_PATH = '/Game/Mineprep/生物模型rigs/Core/ABP_MC_NPC'
ANIM_SET_CLASS_PATH = '/Game/Mineprep/生物模型rigs/Core/PDA_NPCAnimSet'
ANIM_SET_DIR = '/Game/Mineprep/生物模型rigs/Anim/AnimSets'
BUILTIN_MOB_ROOT = '/Game/Mineprep/生物模型rigs/Mob'
BUILTIN_NPC_BP_DIR = '/Game/Mineprep/生物模型rigs/NPC'
BUILTIN_NPC_PRESETS: tuple[tuple[str, str], ...] = (
    ('pig', '猪_NPC'),
    ('cow', '牛_NPC'),
    ('sheep', '羊_NPC'),
    ('horse', '马_NPC'),
    ('chicken', '鸡_NPC'),
    ('villager', '村民_NPC'),
)
BUILTIN_ANIM_DIR = '/Game/Mineprep/生物模型rigs/Anim'
BUILTIN_VANILLA_ANIM_DIR = f'{BUILTIN_ANIM_DIR}/原版'
DEFAULT_NPC_EXPORT_FPS = 30
DEFAULT_BLINK_INTERVAL = 6.0
BABY_BODY_SCALE = 0.5
BABY_HEAD_RELATIVE_SCALE = 1.5
# UE 5.8 Mover FloorQueryUtils keeps walkable capsule bottoms floating in [1.9, 2.4] cm (midpoint 2.15 cm).
MOVER_FLOOR_HOVER_CM = 2.15

# Blueprint UserDefinedEnum `NPC动画模式` member names (verified in UE 5.8).
STYLE_ENUM_MAP: dict[str, str] = {
    'default': 'NEW_ENUMERATOR7',
    '默认': 'NEW_ENUMERATOR7',
    '默认动画': 'NEW_ENUMERATOR7',
    'vanilla': 'NEW_ENUMERATOR0',
    '原版': 'NEW_ENUMERATOR0',
    'trailer': 'NEW_ENUMERATOR5',
    '宣传片': 'NEW_ENUMERATOR5',
    'mocap': 'NEW_ENUMERATOR6',
    '动捕': 'NEW_ENUMERATOR6',
}

# Blueprint UserDefinedEnum `动画类型` inside `状态机一组动画结构体`.
STATE_ENUM_MAP: dict[str, str] = {
    'ground': 'NewEnumerator0',
    'crouch': 'NewEnumerator6',
    'swim': 'NewEnumerator7',
    'fly': 'NewEnumerator8',
}
ALL_STATES: tuple[str, ...] = ('ground', 'crouch', 'swim', 'fly')

# Exact UE UserDefinedStruct GUID field names (`状态机动画数组结构体` & `状态机一组动画结构体`).
_F_ARRAY = '动画数组_26_2DB51BEC407CADD361583E8343B0496C'
_F_TYPE = '动画类型_26_3EF1914E4269695509BFB6AA84AFBA1F'
_F_WEIGHT = '随机挑选额外权重_66_E56EC628425D565597E3D0B130ABABAC'
_F_IDLE = '0静止待机_61_BD5D0486415C5C1DB410338DB60C2A3B'
_F_WALK = '1慢速走路_60_7770D6404976F5873BF11BBF198C8800'
_F_RUN = '2中速跑步_59_606CDE664A6CB5E8579568B26A14D047'
_F_SPRINT = '3快速冲刺_58_13C78C4B49322609632EF587453031B0'
_F_RATES = '03播放速度_57_719BB810493E0130DC2D468C00745EBE'
_F_CURVE = '移动速度->动画索引03_62_ADACD75D43F59F6E1FFDA5BA180F9428'

# V2 三结构体成员显示名（直接通过 UE Python `StructBase.set_editor_properties` 读写，不依赖 GUID 或字符串拼接）。
# 1. `S_MC移动配置`（挂在 `Mover角色模板.移动配置`）
_M_MOVE_MODE = '移动模式'
_M_WALK = '行走速度'
_M_RUN = '奔跑速度'
_M_CROUCH = '潜行速度'
_M_TURN = '转向速度'
_M_JUMP_BLOCKS = '最大跳跃高度_格'
_M_GRAVITY = '重力覆盖'
# 2. `S_MC障碍处理`（挂在 `Mover角色模板.障碍处理`）
_O_ENABLE = '启用障碍处理'
_O_AUTO_JUMP = '自动跳跃'
_O_AVOID_CLIFF = '避免跌落'
_O_MAX_DROP = '最大跌落高度_格'
_O_DETOUR = '允许局部绕行'
_O_STUCK = '卡住超时'
_O_JUMP_CD = '跳跃冷却'
# 3. `S_MC_NPC行为`（挂在 `通用NPC.NPC行为配置`）
_N_DEFAULT = '默认行为'
_N_NAV = '导航模式'
_N_RADIUS = '活动半径'
_N_IDLE_PROB = '待机概率'
_N_IDLE_DUR = '待机时长范围'
_N_WANDER_DUR = '游荡时长范围'
_N_PITCH = '立体游荡俯仰角'

_BEND_SUFFIX_RE = re.compile(r'_(smooth|sharp|segment)$', re.IGNORECASE)
_EXPORT_SUFFIX_RE = re.compile(r'_(2d|3d|raw|extrude\w*|bevel\d+(?:_\d+)?)$', re.IGNORECASE)
_BODY_SUFFIX_RE = re.compile(r'_body$', re.IGNORECASE)
_BABY_SUFFIX_RE = re.compile(r'_baby$', re.IGNORECASE)

_BIPED_CORE_SKELS = frozenset({'SK_MC_Biped_Rigid', 'SK_MC_Biped_Bend'})
_QUADRUPED_HUB_SKEL = 'SK_pig'

# Species aliases for built-in shared AnimSets & Java clip lookup.
SPECIES_TO_BUILTIN_SET: dict[str, str] = {
    'player': 'player',
    'player_slim': 'player',
    'steve': 'player',
    'alex': 'player',
    'villager': 'player',
    'wandering_trader': 'player',
    'witch': 'player',
    'evoker': 'player',
    'vindicator': 'player',
    'illusioner': 'player',
    'pillager': 'player',
    'piglin': 'player',
    'piglin_brute': 'player',
    'enderman': 'player',
    'copper_golem': 'player',
    'zombie': 'zombie',
    'husk': 'zombie',
    'drowned': 'zombie',
    'zombie_villager': 'zombie',
    'zombified_piglin': 'zombie',
    'skeleton': 'skeleton',
    'stray': 'skeleton',
    'bogged': 'skeleton',
    'parched': 'skeleton',
    'wither_skeleton': 'skeleton',
    'iron_golem': 'iron_golem',
    'pig': 'quadruped',
    'cow': 'quadruped',
    'sheep': 'quadruped',
    'mooshroom': 'quadruped',
    'wolf': 'quadruped',
    'cat': 'quadruped',
    'ocelot': 'quadruped',
    'fox': 'quadruped',
    'goat': 'quadruped',
    'hoglin': 'quadruped',
    'zoglin': 'quadruped',
    'polar_bear': 'quadruped',
    'panda': 'quadruped',
    'llama': 'quadruped',
    'trader_llama': 'quadruped',
    'camel': 'quadruped',
    'horse': 'quadruped',
    'donkey': 'quadruped',
    'mule': 'quadruped',
    'skeleton_horse': 'quadruped',
    'zombie_horse': 'quadruped',
    'armadillo': 'quadruped',
    'ravager': 'quadruped',
    'turtle': 'quadruped',
}

JAVA_CLIP_SPECIES_ALIASES: dict[str, str] = {
    'cave_spider': 'spider',
    'glow_squid': 'squid',
    'stray': 'skeleton',
    'bogged': 'skeleton',
    'parched': 'skeleton',
    'husk': 'zombie',
    'drowned': 'zombie',
    'mooshroom': 'cow',
    'donkey': 'horse',
    'mule': 'horse',
    'skeleton_horse': 'horse',
    'zombie_horse': 'horse',
    'trader_llama': 'llama',
    'elder_guardian': 'guardian',
    'magma_cube': 'slime',
    'zombie_nautilus': 'nautilus',
    'ghastling': 'happy_ghast',
}

_LOCOMOTION_SPECIES_SPEEDS: dict[str, tuple[float, float, float]] = {
    'creeper': (80.0, 150.0, 270.0),
    'spider': (100.0, 220.0, 390.0),
    'cave_spider': (100.0, 220.0, 390.0),
    'chicken': (80.0, 160.0, 300.0),
    'creaking': (45.0, 70.0, 480.0),
    'sniffer': (35.0, 50.0, 175.0),
    'frog': (60.0, 110.0, 240.0),
    'strider': (60.0, 120.0, 240.0),
    'axolotl': (60.0, 100.0, 220.0),
    'silverfish': (80.0, 150.0, 260.0),
    'endermite': (80.0, 150.0, 260.0),
    'warden': (70.0, 100.0, 380.0),
    'iron_golem': (70.0, 100.0, 220.0),
    'rabbit': (80.0, 140.0, 360.0),
    'snow_golem': (80.0, 140.0, 260.0),
    'blaze': (100.0, 180.0, 320.0),
    'breeze': (120.0, 220.0, 420.0),
    # Flyers (calibrated to MC Java LivingEntity.travelFlying / travelInAir)
    'allay': (100.0, 210.0, 450.0),
    'parrot': (90.0, 175.0, 350.0),
    'bee': (90.0, 170.0, 300.0),
    'bat': (100.0, 200.0, 360.0),
    'vex': (100.0, 200.0, 400.0),
    'phantom': (120.0, 240.0, 420.0),
    'ghast': (80.0, 160.0, 260.0),
    'happy_ghast': (70.0, 140.0, 220.0),
    'ghastling': (60.0, 120.0, 200.0),
    'ender_dragon': (150.0, 300.0, 500.0),
    'wither': (120.0, 180.0, 420.0),
    # Swimmers (3D MOVE_Flying in UE Mover, calibrated to MC Java AbstractFish ~137 cm/s)
    'cod': (70.0, 140.0, 240.0),
    'salmon': (70.0, 140.0, 240.0),
    'pufferfish_small': (70.0, 140.0, 220.0),
    'tropical_fish': (70.0, 140.0, 240.0),
    'dolphin': (100.0, 200.0, 380.0),
    'squid': (70.0, 130.0, 260.0),
    'glow_squid': (70.0, 130.0, 260.0),
    'guardian': (80.0, 160.0, 260.0),
    'elder_guardian': (60.0, 120.0, 200.0),
    'tadpole': (60.0, 120.0, 220.0),
    'nautilus': (70.0, 140.0, 240.0),
    'zombie_nautilus': (70.0, 140.0, 240.0),
}


@dataclass(frozen=True)
class NPCBehaviorProfile:
    """`Mover角色模板` / `通用NPC` 的 V2 三结构体物种预设（移动配置 / 障碍处理 / NPC行为配置）。"""

    name: str
    movement_mode: str | None = None
    turning_rate: float | None = None
    max_jump_height_blocks: float | None = None
    gravity_override: tuple[float, float, float] | None = None
    enable_obstacle: bool | None = None
    auto_jump: bool | None = None
    avoid_cliff: bool | None = None
    max_drop_height_blocks: float | None = None
    allow_detour: bool | None = None
    default_behavior: str | None = None  # E_MC行为模式 显示名（如 '游荡' / '待机'）
    nav_mode: str | None = None          # E_MC导航模式 显示名（如 '自动' / '直接移动' / '导航网格'）
    wander_radius: float | None = None
    idle_chance: float | None = None
    idle_duration: tuple[float, float] | None = None
    wander_duration: tuple[float, float] | None = None
    wander_pitch_deg: float | None = None


BEHAVIOR_PROFILES: dict[str, NPCBehaviorProfile] = {
    # 小型灵动飞行生物（悦灵 / 鹦鹉 / 蜜蜂 / 蝙蝠 / 恼鬼 / 幻翼）
    'flyer_agile': NPCBehaviorProfile(
        name='flyer_agile',
        movement_mode='MOVE_FLYING',
        turning_rate=300.0,
        auto_jump=False,
        avoid_cliff=False,
        allow_detour=True,
        nav_mode='直接移动',
        wander_radius=2400.0,
        idle_chance=0.0,
        wander_duration=(5.0, 10.0),
        wander_pitch_deg=30.0,
    ),
    # 大型漂浮飞行生物（恶魂 / 快乐恶魂 / 小恶魂 / 末影龙）
    'flyer_float': NPCBehaviorProfile(
        name='flyer_float',
        movement_mode='MOVE_FLYING',
        turning_rate=180.0,
        auto_jump=False,
        avoid_cliff=False,
        allow_detour=True,
        nav_mode='直接移动',
        wander_radius=3000.0,
        idle_chance=0.0,
        wander_duration=(7.0, 14.0),
        wander_pitch_deg=25.0,
    ),
    # 悬停 Boss（凋灵：可空中待机）
    'flyer_hover': NPCBehaviorProfile(
        name='flyer_hover',
        movement_mode='MOVE_FLYING',
        turning_rate=220.0,
        auto_jump=False,
        avoid_cliff=False,
        allow_detour=True,
        nav_mode='直接移动',
        wander_radius=2400.0,
        idle_chance=0.25,
        wander_duration=(6.0, 12.0),
        wander_pitch_deg=25.0,
    ),
    # 鱼类/水生 3D 游动生物（鲑鱼 / 鳕鱼 / 热带鱼 / 海豚 / 鱿鱼 / 守卫者）
    'swimmer': NPCBehaviorProfile(
        name='swimmer',
        movement_mode='MOVE_FLYING',
        turning_rate=270.0,
        auto_jump=False,
        avoid_cliff=False,
        allow_detour=True,
        nav_mode='直接移动',
        wander_radius=2400.0,
        idle_chance=0.0,
        wander_duration=(6.0, 12.0),
        wander_pitch_deg=20.0,
    ),
    # 攀爬/高跳生物（蜘蛛 / 洞穴蜘蛛：更高跨越能力，不畏常规落差）
    'climber': NPCBehaviorProfile(
        name='climber',
        turning_rate=300.0,
        max_jump_height_blocks=2.0,
        auto_jump=True,
        avoid_cliff=False,
    ),
    # 低重力漂浮陆地生物（烈焰人 / 旋风人）
    'low_gravity': NPCBehaviorProfile(
        name='low_gravity',
        max_jump_height_blocks=1.5,
        gravity_override=(0.0, 0.0, -200.0),
        avoid_cliff=False,
    ),
}

SPECIES_BEHAVIOR_PROFILE: dict[str, str] = {
    'allay': 'flyer_agile',
    'parrot': 'flyer_agile',
    'bee': 'flyer_agile',
    'bat': 'flyer_agile',
    'vex': 'flyer_agile',
    'phantom': 'flyer_agile',
    'ghast': 'flyer_float',
    'happy_ghast': 'flyer_float',
    'ghastling': 'flyer_float',
    'ender_dragon': 'flyer_float',
    'wither': 'flyer_hover',
    'cod': 'swimmer',
    'salmon': 'swimmer',
    'pufferfish_small': 'swimmer',
    'tropical_fish': 'swimmer',
    'dolphin': 'swimmer',
    'squid': 'swimmer',
    'glow_squid': 'swimmer',
    'guardian': 'swimmer',
    'elder_guardian': 'swimmer',
    'tadpole': 'swimmer',
    'nautilus': 'swimmer',
    'zombie_nautilus': 'swimmer',
    'spider': 'climber',
    'cave_spider': 'climber',
    'blaze': 'low_gravity',
    'breeze': 'low_gravity',
}


def get_behavior_profile(mob_id: str) -> NPCBehaviorProfile | None:
    """返回指定物种的 `NPC行为` 预设；普通陆地生物返回 `None`（沿用蓝图默认值）。"""
    key = str(mob_id or '').strip().casefold()
    profile_key = SPECIES_BEHAVIOR_PROFILE.get(key)
    return BEHAVIOR_PROFILES.get(profile_key) if profile_key else None


def resolve_enum_by_display_name(enum_cls, target: str):
    """按显示名（`get_display_name()`，如 `'避障'` / `'攀爬'`）或成员名解析蓝图枚举值。"""
    wanted = str(target or '').strip()
    if not wanted:
        raise ValueError('枚举目标名称不能为空')
    upper = wanted.upper()
    if hasattr(enum_cls, upper):
        return getattr(enum_cls, upper)
    for attr in dir(enum_cls):
        if attr.startswith('_'):
            continue
        val = getattr(enum_cls, attr, None)
        if val is None or not hasattr(val, 'get_display_name'):
            continue
        if str(val.get_display_name()).strip() == wanted:
            return val
    raise ValueError(f'枚举 {getattr(enum_cls, "__name__", enum_cls)} 中找不到成员: {target!r}')


def build_npc_config_updates(
    profile: NPCBehaviorProfile | None,
    *,
    speeds: tuple[float, float, float] | None = None,
    movement_enum_cls=None,
    behavior_enum_cls=None,
    nav_enum_cls=None,
    vec3_cls=None,
    vec2_cls=None,
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    """将 ``NPCBehaviorProfile`` 与物种速度转为 V2 三结构体属性字典：``(移动配置, 障碍处理, NPC行为配置)``。"""
    move_upd: dict[str, object] = {}
    obs_upd: dict[str, object] = {}
    beh_upd: dict[str, object] = {}

    if speeds is not None:
        crouch_spd, walk_spd, run_spd = (float(s) for s in speeds)
        move_upd[_M_CROUCH] = crouch_spd
        move_upd[_M_WALK] = walk_spd
        move_upd[_M_RUN] = run_spd

    if profile is None:
        return move_upd, obs_upd, beh_upd

    if profile.movement_mode is not None:
        move_upd[_M_MOVE_MODE] = (
            getattr(movement_enum_cls, profile.movement_mode.upper())
            if movement_enum_cls is not None
            else profile.movement_mode
        )
    if profile.turning_rate is not None:
        move_upd[_M_TURN] = float(profile.turning_rate)
    if profile.max_jump_height_blocks is not None:
        move_upd[_M_JUMP_BLOCKS] = float(profile.max_jump_height_blocks)
    if profile.gravity_override is not None:
        move_upd[_M_GRAVITY] = vec3_cls(*profile.gravity_override) if vec3_cls else tuple(profile.gravity_override)

    if profile.enable_obstacle is not None:
        obs_upd[_O_ENABLE] = bool(profile.enable_obstacle)
    if profile.auto_jump is not None:
        obs_upd[_O_AUTO_JUMP] = bool(profile.auto_jump)
    if profile.avoid_cliff is not None:
        obs_upd[_O_AVOID_CLIFF] = bool(profile.avoid_cliff)
    if profile.max_drop_height_blocks is not None:
        obs_upd[_O_MAX_DROP] = float(profile.max_drop_height_blocks)
    if profile.allow_detour is not None:
        obs_upd[_O_DETOUR] = bool(profile.allow_detour)

    if profile.default_behavior is not None:
        beh_upd[_N_DEFAULT] = (
            resolve_enum_by_display_name(behavior_enum_cls, profile.default_behavior)
            if behavior_enum_cls is not None
            else profile.default_behavior
        )
    if profile.nav_mode is not None:
        beh_upd[_N_NAV] = (
            resolve_enum_by_display_name(nav_enum_cls, profile.nav_mode)
            if nav_enum_cls is not None
            else profile.nav_mode
        )
    if profile.wander_radius is not None:
        beh_upd[_N_RADIUS] = float(profile.wander_radius)
    if profile.idle_chance is not None:
        beh_upd[_N_IDLE_PROB] = float(profile.idle_chance)
    if profile.idle_duration is not None:
        beh_upd[_N_IDLE_DUR] = vec2_cls(*profile.idle_duration) if vec2_cls else tuple(profile.idle_duration)
    if profile.wander_duration is not None:
        beh_upd[_N_WANDER_DUR] = vec2_cls(*profile.wander_duration) if vec2_cls else tuple(profile.wander_duration)
    if profile.wander_pitch_deg is not None:
        beh_upd[_N_PITCH] = float(profile.wander_pitch_deg)

    return move_upd, obs_upd, beh_upd


@dataclass(frozen=True)
class MobAnatomy:
    """从 SkeletalMesh 自动体检得出的碰撞、接地、步频与骨骼能力画像。"""

    mob_id: str
    mesh_path: str
    skeleton_name: str
    capsule_radius: float
    capsule_half_height: float
    mesh_rel_x: float
    mesh_rel_z: float
    leg_height: float
    has_head: bool
    has_face2d: bool
    has_right_arm: bool
    has_physics: bool
    is_biped: bool
    is_quadruped: bool
    is_baby: bool


@dataclass(frozen=True)
class AnimGroupSpec:
    """状态机单个移动状态（常规/潜行/游泳/飞行）的 4 槽动画配置。"""

    state: str = 'ground'
    idle: str | None = None
    walk: str | None = None
    run: str | None = None
    sprint: str | None = None
    rates: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.5)
    speed_curve: tuple[tuple[float, float], ...] = ()
    extra_weight: int = 0


@dataclass(frozen=True)
class AnimSetSpec:
    """共享动作集 DataAsset（PDA_NPCAnimSet）的声明式规格。"""

    name: str
    styles: Mapping[str, Sequence[AnimGroupSpec]]
    speeds: tuple[float, float, float] = (150.0, 180.0, 480.0)
    ref_leg_height: float = 75.0
    allow_getup: bool = False
    forward_getup: str | None = None
    backward_getup: str | None = None


def infer_mob_id(mesh_name: str, mesh_path: str = '') -> tuple[str, bool]:
    """从网格名称（如 ``SKM_zombie`` / ``SKM_pig_baby`` / ``SKM_camel_2D`` / ``SKM_player_Smooth``）解析 `(mob_id, is_baby)`。"""
    stem = str(mesh_name or '').strip()
    if not stem and mesh_path:
        stem = str(mesh_path).split('.')[0].rsplit('/', 1)[-1]
    if stem.casefold().startswith('skm_'):
        stem = stem[4:]
    while True:
        prev = stem
        stem = _EXPORT_SUFFIX_RE.sub('', stem)
        stem = _BEND_SUFFIX_RE.sub('', stem)
        stem = _BODY_SUFFIX_RE.sub('', stem)
        if stem == prev:
            break
    is_baby = bool(_BABY_SUFFIX_RE.search(stem))
    if is_baby:
        stem = _BABY_SUFFIX_RE.sub('', stem)
    mob_id = stem.strip('_').casefold()
    return mob_id, is_baby


def compute_capsule_and_offset(
    origin_x: float,
    origin_z: float,
    extent_x: float,
    extent_y: float,
    extent_z: float,
    *,
    is_quadruped: bool = False,
    min_radius: float = 14.0,
    max_radius: float = 120.0,
) -> tuple[float, float, float, float]:
    """由网格包围盒计算 `(capsule_radius, capsule_half_height, mesh_rel_x, mesh_rel_z)`。

    - 保证 `capsule_half_height >= capsule_radius >= min_radius`（满足 UE CapsuleComponent 约束）。
    - 直立/方正生物按较大水平半轴 `0.68` 取半径；长条四足（`ex > ey * 1.6`）按几何均值 `sqrt(ex * ey) * 0.95`
      取半径（对齐 MC 原版马/猪宽度，避免胶囊体过细）。
    - 当模型前端（头/嘴）明显超出胶囊体半径时，将网格受控后移 `mesh_rel_x <= 0`（上限 `0.40 * ex`），
      等效把胶囊体前移至前胸/肩部保护头部防穿墙，同时保持自然转身不甩尾。
    - 脚底对齐 `mesh_rel_z = -half_height - bottom_z`，对尾巴下垂的四足（如猫/豹猫）自动忽略 `Z < -5 cm` 尾尖。
    """
    ox = float(origin_x)
    ex = max(1.0, abs(float(extent_x)))
    ey = max(1.0, abs(float(extent_y)))
    ez = max(1.0, abs(float(extent_z)))
    bottom_z = float(origin_z) - ez

    effective_bottom = 0.0 if (is_quadruped and bottom_z < -5.0) else bottom_z
    effective_top = float(origin_z) + ez
    effective_half_h = max(min_radius, (effective_top - effective_bottom) * 0.5)

    if ex > ey * 1.6:
        raw_r = math.sqrt(ex * ey) * 0.95
        raw_r = max(raw_r, ey * 0.9)
        radius = max(min_radius, min(raw_r, effective_half_h * 0.95, max_radius))
    else:
        raw_r = max(ex, ey) * 0.68
        radius = max(min_radius, min(raw_r, effective_half_h, max_radius))

    half_height = max(radius, effective_half_h)

    front_x = ox + ex
    overhang = front_x - radius
    if overhang > radius * 0.15 and ex > ey * 1.6:
        shift_back = min(overhang, ex * 0.40)
        mesh_rel_x = -shift_back
    else:
        mesh_rel_x = 0.0

    mesh_rel_z = -half_height - effective_bottom
    return round(radius, 2), round(half_height, 2), round(mesh_rel_x, 2), round(mesh_rel_z, 2)


def compute_stride_rate(
    leg_height: float,
    ref_leg_height: float = 75.0,
    *,
    min_rate: float = 0.5,
    max_rate: float = 2.2,
) -> float:
    """按腿长比例计算步频倍率：幼体/短腿自动加快步频，巨型生物（铁傀儡）放慢步频。"""
    if not math.isfinite(leg_height) or leg_height <= 1e-3:
        return 1.0
    if not math.isfinite(ref_leg_height) or ref_leg_height <= 1e-3:
        return 1.0
    ratio = float(ref_leg_height) / float(leg_height)
    return round(max(min_rate, min(max_rate, ratio)), 3)


def normalize_style_key(style: str) -> str:
    key = str(style or 'default').strip().casefold()
    if key in STYLE_ENUM_MAP:
        return STYLE_ENUM_MAP[key]
    upper = key.upper()
    if upper in STYLE_ENUM_MAP.values():
        return upper
    raise ValueError(f'未知的动画风格: {style!r}（支持 default/vanilla/trailer/mocap）')


def fill_anim_group_gaps(
    group: AnimGroupSpec,
    *,
    walk_speed: float = 180.0,
    run_speed: float = 480.0,
) -> AnimGroupSpec:
    """为不完整动作集补齐 4 槽（避免 BlendSpace 加速时跌回参考姿势）。

    规则：
    - `0静止(idle)` 允许保持 `None`（UE 输出参考姿势，起步时免费获得原版迈腿淡入）。
    - `1走路(walk)` 缺失而 `2跑步(run)` 存在时，以 `0.75x` 速率借用 `run`。
    - `2跑步(run)` 缺失而 `1走路(walk)` 存在时，以 `1.45x` 速率借用 `walk`。
    - `3冲刺(sprint)` 缺失时，以 `1.35x` 借用 `run`（或 `1.85x` 借用 `walk`）。
    """
    idle = group.idle
    walk = group.walk
    run = group.run
    sprint = group.sprint
    r0, r1, r2, r3 = (float(x) for x in group.rates)

    if walk is None and run is not None:
        walk = run
        r1 = round(r2 * 0.75, 3)
    if run is None and walk is not None:
        run = walk
        r2 = round(r1 * 1.45, 3)
    if sprint is None:
        if run is not None:
            sprint = run
            r3 = round(r2 * 1.35, 3) if group.run is not None else round(r1 * 1.85, 3)
        elif walk is not None:
            sprint = walk
            r3 = round(r1 * 1.85, 3)

    curve = tuple(group.speed_curve)
    if not curve:
        w = max(10.0, float(walk_speed))
        r = max(w + 20.0, float(run_speed))
        curve = ((0.0, 0.0), (w, 1.0), (r, 2.0))

    return AnimGroupSpec(
        state=group.state,
        idle=idle,
        walk=walk,
        run=run,
        sprint=sprint,
        rates=(r0, r1, r2, r3),
        speed_curve=curve,
        extra_weight=int(group.extra_weight),
    )


def fill_style_state_fallbacks(
    groups: Sequence[AnimGroupSpec],
    *,
    walk_speed: float = 180.0,
    run_speed: float = 480.0,
) -> tuple[AnimGroupSpec, ...]:
    """补齐同一风格下缺失的 4 状态（潜行/游泳/飞行缺省回退至常规移动）。"""
    filled = [fill_anim_group_gaps(g, walk_speed=walk_speed, run_speed=run_speed) for g in groups]
    by_state: dict[str, list[AnimGroupSpec]] = {}
    for g in filled:
        if g.state not in STATE_ENUM_MAP:
            raise ValueError(f'不支持的状态类型: {g.state!r}')
        by_state.setdefault(g.state, []).append(g)

    base = by_state.get('ground', [filled[0]] if filled else [])
    result = list(filled)
    if base:
        template = base[0]
        for state in ALL_STATES:
            if state not in by_state:
                result.append(AnimGroupSpec(
                    state=state,
                    idle=template.idle,
                    walk=template.walk,
                    run=template.run,
                    sprint=template.sprint,
                    rates=template.rates,
                    speed_curve=template.speed_curve,
                    extra_weight=template.extra_weight,
                ))
    return tuple(result)


def _ue_anim_ref(asset_path: str | None) -> str:
    if not asset_path:
        return 'None'
    clean = str(asset_path).strip().strip('"').strip("'")
    if clean.startswith('/Script/Engine.AnimSequence'):
        return f'"{clean}"'
    pkg = clean.split('.')[0]
    name = pkg.rsplit('/', 1)[-1]
    return f'"/Script/Engine.AnimSequence\'{pkg}.{name}\'"'


def format_anim_group_text(group: AnimGroupSpec) -> str:
    """将 ``AnimGroupSpec`` 格式化为 UE ``状态机一组动画结构体`` 的 `import_text` 字符串。"""
    enum_tok = STATE_ENUM_MAP[group.state]
    r0, r1, r2, r3 = group.rates
    key_parts = []
    for t, v in group.speed_curve:
        if abs(t) < 1e-6 and abs(v) < 1e-6:
            key_parts.append('()')
        else:
            key_parts.append(f'(Time={float(t):.6f},Value={float(v):.6f})')
    keys_str = f"({','.join(key_parts)})" if key_parts else ''
    parts = [
        f'{_F_TYPE}={enum_tok}',
        f'{_F_WEIGHT}={int(group.extra_weight)}',
        f'{_F_IDLE}={_ue_anim_ref(group.idle)}',
        f'{_F_WALK}={_ue_anim_ref(group.walk)}',
        f'{_F_RUN}={_ue_anim_ref(group.run)}',
        f'{_F_SPRINT}={_ue_anim_ref(group.sprint)}',
        f'{_F_RATES}=(X={r0:.6f},Y={r1:.6f},Z={r2:.6f},W={r3:.6f})',
        f'{_F_CURVE}=(EditorCurveData=(Keys={keys_str}),ExternalCurve=None)',
    ]
    return '(' + ','.join(parts) + ')'


def format_anim_array_text(groups: Sequence[AnimGroupSpec]) -> str:
    """将状态列表格式化为 UE ``状态机动画数组结构体`` 的 `import_text` 字符串。"""
    inner = ','.join(format_anim_group_text(g) for g in groups)
    return f'({_F_ARRAY}=({inner}))'


# ---------------------------------------------------------------------------
# Built-in shared AnimSet recipes (100% new `/Game/Mineprep/生物模型rigs/Anim/` paths)
# ---------------------------------------------------------------------------
_BIPED_CROUCH = AnimGroupSpec(
    state='crouch',
    idle=f'{BUILTIN_VANILLA_ANIM_DIR}/MC_原版_潜行idle',
    walk=f'{BUILTIN_VANILLA_ANIM_DIR}/MC_原版_潜行walk',
    run=f'{BUILTIN_VANILLA_ANIM_DIR}/MC_原版_潜行run',
    sprint=f'{BUILTIN_VANILLA_ANIM_DIR}/MC_原版_潜行run',
    rates=(1.0, 1.0, 1.0, 1.4),
    speed_curve=((0.0, 0.0), (120.0, 1.0), (300.0, 2.0)),
)

_PLAYER_VANILLA_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_ANIM_DIR}/Core/MC_原版_idle',
    walk=f'{BUILTIN_ANIM_DIR}/Core/MC_原版_walk',
    run=f'{BUILTIN_ANIM_DIR}/Core/MC_原版_run',
    sprint=f'{BUILTIN_ANIM_DIR}/Core/MC_原版_run',
    rates=(1.0, 1.0, 1.0, 1.5),
    speed_curve=((0.0, 0.0), (180.0, 1.0), (480.0, 2.0)),
)

_PLAYER_TRAILER_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_ANIM_DIR}/Core/MC_原版_idle',
    walk=f'{BUILTIN_ANIM_DIR}/宣传片/MC_宣传片_走路',
    run=f'{BUILTIN_ANIM_DIR}/宣传片/MC_宣传片_跑步',
    sprint=f'{BUILTIN_ANIM_DIR}/宣传片/MC_宣传片_跑步',
    rates=(1.0, 1.0, 1.0, 1.4),
    speed_curve=((0.0, 0.0), (180.0, 1.0), (480.0, 2.0)),
)

_PLAYER_MOCAP_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_ANIM_DIR}/动捕/idle',
    walk=f'{BUILTIN_ANIM_DIR}/动捕/walking',
    run=f'{BUILTIN_ANIM_DIR}/动捕/running',
    sprint=f'{BUILTIN_ANIM_DIR}/动捕/running',
    rates=(1.0, 1.0, 1.0, 1.35),
    speed_curve=((0.0, 0.0), (180.0, 1.0), (480.0, 2.0)),
)

_ZOMBIE_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_VANILLA_ANIM_DIR}/僵尸_原版_idle',
    walk=f'{BUILTIN_VANILLA_ANIM_DIR}/僵尸_原版_walk',
    run=f'{BUILTIN_VANILLA_ANIM_DIR}/僵尸_原版_run',
    sprint=f'{BUILTIN_VANILLA_ANIM_DIR}/僵尸_原版_run',
    rates=(1.0, 1.0, 1.0, 1.5),
    speed_curve=((0.0, 0.0), (180.0, 1.0), (380.0, 2.0)),
)

_IRON_GOLEM_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_VANILLA_ANIM_DIR}/铁傀儡_原版_idle',
    walk=f'{BUILTIN_VANILLA_ANIM_DIR}/铁傀儡_原版_walk',
    run=f'{BUILTIN_VANILLA_ANIM_DIR}/铁傀儡_原版_run',
    sprint=f'{BUILTIN_VANILLA_ANIM_DIR}/铁傀儡_原版_run',
    rates=(1.0, 1.0, 1.0, 1.35),
    speed_curve=((0.0, 0.0), (100.0, 1.0), (220.0, 2.0)),
)

_QUADRUPED_GROUND = AnimGroupSpec(
    state='ground',
    idle=f'{BUILTIN_VANILLA_ANIM_DIR}/猪_原版_idle',
    walk=f'{BUILTIN_VANILLA_ANIM_DIR}/猪_原版_walk',
    run=f'{BUILTIN_VANILLA_ANIM_DIR}/猪_原版_run',
    sprint=f'{BUILTIN_VANILLA_ANIM_DIR}/猪_原版_run',
    rates=(1.0, 1.0, 1.0, 1.45),
    speed_curve=((0.0, 0.0), (125.0, 1.0), (380.0, 2.0)),
)

BUILTIN_ANIM_SETS: dict[str, AnimSetSpec] = {
    'player': AnimSetSpec(
        name='Player',
        styles={
            'default': (_PLAYER_VANILLA_GROUND, _BIPED_CROUCH),
            'vanilla': (_PLAYER_VANILLA_GROUND, _BIPED_CROUCH),
            'trailer': (_PLAYER_TRAILER_GROUND, _BIPED_CROUCH),
            'mocap': (_PLAYER_MOCAP_GROUND, _BIPED_CROUCH),
        },
        speeds=(130.0, 180.0, 480.0),
        ref_leg_height=75.0,
        allow_getup=True,
        forward_getup=f'{BUILTIN_ANIM_DIR}/Forward_Get_Up',
        backward_getup=f'{BUILTIN_ANIM_DIR}/Backward_Get_Up',
    ),
    'zombie': AnimSetSpec(
        name='Zombie',
        styles={
            'default': (_ZOMBIE_GROUND, _BIPED_CROUCH),
            'vanilla': (_ZOMBIE_GROUND, _BIPED_CROUCH),
            'trailer': (_PLAYER_TRAILER_GROUND, _BIPED_CROUCH),
        },
        speeds=(110.0, 180.0, 380.0),
        ref_leg_height=75.0,
        allow_getup=True,
        forward_getup=f'{BUILTIN_ANIM_DIR}/Forward_Get_Up',
        backward_getup=f'{BUILTIN_ANIM_DIR}/Backward_Get_Up',
    ),
    'skeleton': AnimSetSpec(
        name='Skeleton',
        styles={
            'default': (_PLAYER_VANILLA_GROUND, _BIPED_CROUCH),
            'vanilla': (_PLAYER_VANILLA_GROUND, _BIPED_CROUCH),
            'trailer': (_PLAYER_TRAILER_GROUND, _BIPED_CROUCH),
        },
        speeds=(110.0, 180.0, 400.0),
        ref_leg_height=75.0,
        allow_getup=True,
        forward_getup=f'{BUILTIN_ANIM_DIR}/Forward_Get_Up',
        backward_getup=f'{BUILTIN_ANIM_DIR}/Backward_Get_Up',
    ),
    'iron_golem': AnimSetSpec(
        name='IronGolem',
        styles={
            'default': (_IRON_GOLEM_GROUND,),
            'vanilla': (_IRON_GOLEM_GROUND,),
        },
        speeds=(70.0, 100.0, 220.0),
        ref_leg_height=81.25,
        allow_getup=False,
    ),
    'quadruped': AnimSetSpec(
        name='Quadruped',
        styles={
            'default': (_QUADRUPED_GROUND,),
            'vanilla': (_QUADRUPED_GROUND,),
        },
        speeds=(65.0, 125.0, 380.0),
        ref_leg_height=37.5,
        allow_getup=False,
    ),
}


# ---------------------------------------------------------------------------
# Java clip index lookup for special skeletons (Creeper, Spider, Ghast, etc.)
# ---------------------------------------------------------------------------
def _default_java_index_path() -> Path:
    return Path(__file__).resolve().parents[2] / 'mods' / 'MCAnimConverter' / 'Anim' / 'vanilla' / 'index.json'


@lru_cache(maxsize=4)
def load_java_clip_index(index_path: str | None = None) -> tuple[dict, ...]:
    path = Path(index_path) if index_path else _default_java_index_path()
    if not path.is_file():
        return ()
    data = json.loads(path.read_text(encoding='utf-8'))
    return tuple(data) if isinstance(data, list) else ()


def _skeleton_species(skel_tag: str) -> str:
    s = str(skel_tag or '').strip().casefold()
    if s.startswith('minecraft:'):
        s = s[len('minecraft:'):]
    if '#' in s:
        s = s.split('#', 1)[0]
    return s


def find_java_clip_candidates(
    mob_id: str,
    index: Sequence[Mapping] | None = None,
) -> dict[str, dict]:
    """在 MCAnimConverter 原版 Java 动作索引中为指定物种匹配最合适的移动/待机片段。

    返回角色键字典（如 ``{'walk': entry, 'idle': entry, 'fly': entry, 'swim': entry}``），
    同一角色优先选择 `loop=True` 或名称含 `Loop` 的无缝循环片段。
    """
    entries = load_java_clip_index() if index is None else index
    key = str(mob_id or '').strip().casefold()
    lookup_id = JAVA_CLIP_SPECIES_ALIASES.get(key, key)
    if not lookup_id:
        return {}

    matched = [
        dict(e) for e in entries
        if str(e.get('file', '')).startswith('Java/')
        and _skeleton_species(e.get('skeleton', '')) == lookup_id
    ]
    if not matched:
        return {}

    role_patterns: tuple[tuple[str, tuple[str, ...]], ...] = (
        ('walk', ('walk', 'crawl', 'slither', 'gallop', 'hop')),
        ('run', ('run', 'dash', 'sprint', 'charge')),
        ('fly', ('fly', 'hover', 'float', 'orbit', 'glide')),
        ('swim', ('swim',)),
        ('idle', ('idle', 'rest', 'look')),
    )

    def _score(entry: dict, tokens: tuple[str, ...]) -> tuple[int, int, int, int]:
        clip = str(entry.get('clip', '')).casefold()
        is_loop = 1 if entry.get('loop') else 0
        has_loop_word = 1 if 'loop' in clip else 0
        is_baby_clip = 1 if 'baby' in clip else 0
        # Prefer primary locomotion keywords over secondary actions (e.g. CarryHover / WaterIdle / SlideBack).
        is_secondary = 1 if any(w in clip for w in ('carry', 'water', 'listen', 'sit', 'crouch', 'playdead', 'back')) else 0
        token_rank = min((i for i, tok in enumerate(tokens) if tok in clip), default=99)
        return (-is_baby_clip, -is_secondary, is_loop, has_loop_word, -token_rank)

    chosen: dict[str, dict] = {}
    for role, tokens in role_patterns:
        cands = [e for e in matched if any(tok in str(e.get('clip', '')).casefold() for tok in tokens)]
        if cands:
            cands.sort(key=lambda e: _score(e, tokens), reverse=True)
            chosen[role] = cands[0]

    # For flyers/swimmers/hoverers that have no ground walk clip, promote fly/swim/idle as primary walk slot.
    if 'walk' not in chosen:
        for alt in ('fly', 'swim', 'idle'):
            if alt in chosen:
                chosen['walk'] = chosen[alt]
                break
    return chosen


def resolve_anim_export_dir(mesh_path: str, mob_id: str) -> str:
    """决定按需导出动画的目标目录：内置生物入共享 `Anim/原版/<mob_id>`，自定义模型入模型旁 `Anim/`。"""
    clean = str(mesh_path or '').split('.')[0]
    if clean.startswith(BUILTIN_MOB_ROOT + '/'):
        folder_id = JAVA_CLIP_SPECIES_ALIASES.get(mob_id, mob_id) or 'custom'
        return f'{BUILTIN_VANILLA_ANIM_DIR}/{folder_id}'
    if '/' in clean:
        return clean.rsplit('/', 1)[0] + '/Anim'
    return f'{BUILTIN_VANILLA_ANIM_DIR}/{mob_id or "custom"}'


def resolve_anim_set_asset_path(set_name: str, *, mesh_path: str = '') -> str:
    """决定 `DA_AnimSet_<Name>` 资产存放路径。"""
    safe = re.sub(r'[^\w]+', '_', str(set_name or 'Custom')).strip('_') or 'Custom'
    clean = str(mesh_path or '').split('.')[0]
    if not clean or clean.startswith(BUILTIN_MOB_ROOT + '/'):
        return f'{ANIM_SET_DIR}/DA_AnimSet_{safe}'
    parent = clean.rsplit('/', 1)[0] if '/' in clean else ANIM_SET_DIR
    return f'{parent}/DA_AnimSet_{safe}'


def _default_java_manifest_path() -> Path:
    return Path(__file__).resolve().parents[2] / 'mods' / 'VanillaMobLoader' / 'java_models.json'


@lru_cache(maxsize=2)
def load_java_mob_manifest(manifest_path: str | None = None) -> dict[str, str]:
    """加载 VanillaMobLoader 的活体生物 Java GLB 映射表（119 项均为活体生物/幼体，不含盔甲/载具/方块实体）。"""
    path = Path(manifest_path) if manifest_path else _default_java_manifest_path()
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    models = data.get('models') if isinstance(data, dict) else None
    return dict(models) if isinstance(models, dict) else {}


def resolve_java_mob_for_catalog_key(catalog_key: str, *, manifest: Mapping[str, str] | None = None) -> tuple[str, bool] | None:
    """若目录条目的 key 对应活体生物 Java GLB，返回 `(base_mob_id, is_baby)`；非生物实体返回 `None`。"""
    table = load_java_mob_manifest() if manifest is None else manifest
    filename = table.get(str(catalog_key or ''))
    if not filename:
        return None
    stem = Path(str(filename)).stem
    return infer_mob_id(stem)


def expected_packaged_anim_set_path(mob_id: str) -> tuple[str, str]:
    """返回物种对应的内置共享动作集 `(set_name, asset_path)`（不访问 UE）。"""
    key = str(mob_id or '').strip().casefold()
    builtin_key = SPECIES_TO_BUILTIN_SET.get(key)
    if builtin_key and builtin_key in BUILTIN_ANIM_SETS:
        name = BUILTIN_ANIM_SETS[builtin_key].name
        return name, resolve_anim_set_asset_path(name)
    canonical = JAVA_CLIP_SPECIES_ALIASES.get(key, key) or 'custom'
    title = ''.join(part.capitalize() for part in canonical.split('_'))
    return title, resolve_anim_set_asset_path(title)


def packaged_styles(set_name: str) -> tuple[str, ...]:
    """Use the same recipes as the AnimSet builder without loading clips while browsing."""
    for spec in BUILTIN_ANIM_SETS.values():
        if spec.name == set_name:
            return tuple(spec.styles)
    return ('default', 'vanilla')


def check_catalog_npc_support(
    entries: Sequence,
    *,
    prefer_java: bool = True,
    java_root: str | Path | None = None,
    require_anim: bool = True,
    manifest: Mapping[str, str] | None = None,
    asset_exists=None,
) -> tuple[bool, str, str | None]:
    """预检 VanillaMobLoader 选中的目录条目是否允许作为 NPC 放置。

    返回 `(ok, message_or_set_name, anim_set_path)`：
    - 拒绝多选组合模型、非生物实体（盔甲/鞘翅/披风/三叉戟/船/矿车/方块实体等）；
    - 拒绝未启用 Java 层级骨架的模型；
    - 拒绝项目中无已打包 `DA_AnimSet_*` 的生物（不依赖仅本地存在的 Java 动画库）。
    """
    items = list(entries or ())
    if not items:
        return False, 'none_selected', None
    if len(items) > 1:
        return False, 'multi_select', None
    entry = items[0]
    key = getattr(entry, 'key', entry)
    resolved = resolve_java_mob_for_catalog_key(str(key), manifest=manifest)
    if resolved is None:
        return False, 'non_mob', None
    if not prefer_java:
        return False, 'need_java_rig', None
    if java_root is not None:
        table = load_java_mob_manifest() if manifest is None else manifest
        model = Path(java_root) / table[str(key)]
        if not model.is_absolute() or not model.is_file():
            return False, 'missing_glb', None
    mob_id, _is_baby = resolved
    set_name, anim_set_path = expected_packaged_anim_set_path(mob_id)
    checker = asset_exists
    if checker is None:
        try:
            import unreal
            checker = unreal.EditorAssetLibrary.does_asset_exist
        except Exception:
            checker = lambda _p: True
    if not checker(anim_set_path):
        if not require_anim:
            return True, set_name, None
        return False, 'missing_anim', None
    return True, set_name, anim_set_path


def build_species_anim_set_spec(
    mob_id: str,
    exported_clips: Mapping[str, str],
    *,
    leg_height: float = 50.0,
) -> AnimSetSpec:
    """根据按需导出的单物种片段字典构建完整的 `AnimSetSpec`（自动补齐 4 槽与 4 状态）。"""
    speeds = _LOCOMOTION_SPECIES_SPEEDS.get(mob_id, (100.0, 160.0, 320.0))
    walk_spd, run_spd = speeds[1], speeds[2]
    behavior = get_behavior_profile(mob_id)
    is_flying_mode = behavior is not None and str(behavior.movement_mode or '').upper() == 'MOVE_FLYING'

    # 飞行/水生/持续悬停生物在静止槽位也保持悬停/游动循环，避免停步时僵成静止参考姿势。
    primary_loop = (
        exported_clips.get('fly')
        or exported_clips.get('swim')
        or exported_clips.get('walk')
        or exported_clips.get('idle')
    )
    if is_flying_mode:
        ground_idle = primary_loop
        ground_walk = primary_loop
        ground_run = exported_clips.get('run') or primary_loop
        ground_sprint = exported_clips.get('sprint') or ground_run
        ground_rates = (
            (1.0, 1.0, 1.8, 2.0)
            if behavior.name == 'flyer_agile'
            else (1.0, 1.0, 1.35, 1.6)
        )
    else:
        ground_idle = exported_clips.get('idle') or (
            exported_clips.get('walk') if mob_id in ('blaze', 'breeze') else None
        )
        ground_walk = exported_clips.get('walk') or ground_idle
        ground_run = exported_clips.get('run')
        ground_sprint = exported_clips.get('sprint')
        ground_rates = (1.0, 1.0, 1.0, 1.45)

    groups: list[AnimGroupSpec] = [
        AnimGroupSpec(
            state='ground',
            idle=ground_idle,
            walk=ground_walk,
            run=ground_run,
            sprint=ground_sprint,
            rates=ground_rates,
            speed_curve=((0.0, 0.0), (walk_spd, 1.0), (run_spd, 2.0)),
        ),
    ]
    if 'swim' in exported_clips and exported_clips['swim'] != ground_walk:
        groups.append(AnimGroupSpec(
            state='swim',
            idle=exported_clips['swim'],
            walk=exported_clips['swim'],
            rates=(1.0, 1.0, 1.35, 1.6),
            speed_curve=((0.0, 0.0), (walk_spd, 1.0), (run_spd, 2.0)),
        ))
    if 'fly' in exported_clips and exported_clips['fly'] != ground_walk:
        groups.append(AnimGroupSpec(
            state='fly',
            idle=exported_clips['fly'],
            walk=exported_clips['fly'],
            rates=(1.0, 1.0, 1.8, 2.0),
            speed_curve=((0.0, 0.0), (walk_spd, 1.0), (run_spd, 2.0)),
        ))

    canonical = JAVA_CLIP_SPECIES_ALIASES.get(mob_id, mob_id) or 'custom'
    title = ''.join(part.capitalize() for part in canonical.split('_'))
    return AnimSetSpec(
        name=title,
        styles={'default': tuple(groups), 'vanilla': tuple(groups)},
        speeds=speeds,
        ref_leg_height=round(max(12.0, float(leg_height)), 1),
        allow_getup=False,
    )


# ---------------------------------------------------------------------------
# UE 5.8 Editor / Runtime helpers
# ---------------------------------------------------------------------------
def _load_mesh(mesh_or_path, *, baby: bool = False):
    import unreal

    if isinstance(mesh_or_path, unreal.SkeletalMesh):
        return mesh_or_path
    text = str(mesh_or_path or '').strip()
    if not text:
        raise ValueError('必须提供生物 ID 或 SkeletalMesh 资产路径')
    if text.startswith('/'):
        asset = unreal.load_asset(text)
        if not isinstance(asset, unreal.SkeletalMesh):
            raise ValueError(f'找不到骨骼网格体: {text}')
        return asset
    from mineprep import inventory

    asset_path, _entry, _fell_back = inventory.resolve_mob_asset(text, baby=bool(baby))
    if not asset_path:
        raise ValueError(f'生物库中找不到目标生物: {text!r}')
    asset = unreal.load_asset(asset_path)
    if not isinstance(asset, unreal.SkeletalMesh):
        raise ValueError(f'无法加载骨骼网格体: {asset_path}')
    return asset


def _skeleton_compatible_with(skeleton, target_skel_name: str) -> bool:
    if skeleton is None:
        return False
    if skeleton.get_name() == target_skel_name:
        return True
    compat = skeleton.get_editor_property('compatible_skeletons') or ()
    for item in compat:
        if item is None:
            continue
        ref_name = str(item.get_path_name() if hasattr(item, 'get_path_name') else item).split('.')[-1].strip("'")
        if ref_name == target_skel_name:
            return True
    return False


def combine_body_head_bounds(
    body_origin: tuple[float, float, float],
    body_extent: tuple[float, float, float],
    head_pivot: tuple[float, float, float],
    head_origin: tuple[float, float, float],
    head_extent: tuple[float, float, float],
    *,
    head_scale: float = 1.0,
) -> tuple[float, float, float, float, float]:
    """合并身体与挂接头部（含头缩放）的包围盒，返回 `(origin_x, origin_z, extent_x, extent_y, extent_z)`。"""
    hs = max(0.05, float(head_scale))
    bx, by, bz = (float(v) for v in body_origin)
    bex, bey, bez = (abs(float(v)) for v in body_extent)
    px, py, pz = (float(v) for v in head_pivot)
    hx, hy, hz = (float(v) for v in head_origin)
    hex_, hey, hez = (abs(float(v)) for v in head_extent)

    min_x = min(bx - bex, px + (hx - hex_) * hs)
    max_x = max(bx + bex, px + (hx + hex_) * hs)
    min_y = min(by - bey, py + (hy - hey) * hs)
    max_y = max(by + bey, py + (hy + hey) * hs)
    min_z = min(bz - bez, pz + (hz - hez) * hs)
    max_z = max(bz + bez, pz + (hz + hez) * hs)
    return (
        (min_x + max_x) * 0.5,
        (min_z + max_z) * 0.5,
        (max_x - min_x) * 0.5,
        (max_y - min_y) * 0.5,
        (max_z - min_z) * 0.5,
    )


def _clear_mesh_material_overrides(comp) -> None:
    """仅当组件存在残留覆写材质时清空，避免无谓写入 `[None]` 占位。"""
    overrides = list(comp.get_editor_property('override_materials') or ())
    if any(m is not None for m in overrides):
        for i in range(len(overrides)):
            if overrides[i] is not None:
                comp.set_material(i, None)


def _find_npc_mesh_components(actor):
    """区分返回 `(body_skm, head_skm)`，避免多骨骼网格体 Actor 误把 `Head` 当作身体组件。"""
    import unreal

    skms = list(actor.get_components_by_class(unreal.SkeletalMeshComponent) or ())
    head = next((c for c in skms if c.get_name() == 'Head'), None)
    body = next((c for c in skms if c.get_name() == 'SkeletalMesh'), None)
    if body is None:
        body = next((c for c in skms if c is not head), None)
    return body, head


def inspect_mob_mesh(
    mesh_or_path,
    *,
    mob_id: str | None = None,
    baby: bool = False,
    head_mesh=None,
    head_scale: float = 1.0,
) -> MobAnatomy:
    """对任意 UE `SkeletalMesh`（可选配套头身分离 `head_mesh`）进行自动体检。"""
    import unreal

    mesh = _load_mesh(mesh_or_path, baby=baby)
    resolved_head = _load_mesh(head_mesh) if head_mesh is not None else None
    mesh_path = mesh.get_path_name().split('.')[0]
    mob_id, inferred_baby = infer_mob_id(mob_id or mesh.get_name(), mesh_path)
    is_baby = bool(baby or inferred_baby)

    skel = mesh.skeleton
    skel_name = skel.get_name() if skel else ''
    # A shared USkeleton includes other species' bones. Read this mesh's actual
    # bind pose without evaluating animation or depending on MCAnimConverter.
    from mineprep.rig import describe_skeleton
    component = unreal.SkeletalMeshComponent()
    component.set_skeletal_mesh_asset(mesh)
    mesh_ref = describe_skeleton(component)
    bset = mesh_ref.keys()

    is_biped = any(_skeleton_compatible_with(skel, name) for name in _BIPED_CORE_SKELS)
    is_quadruped = (not is_biped) and (
        _skeleton_compatible_with(skel, _QUADRUPED_HUB_SKEL)
        or '/Quadruped/' in mesh_path
        or all(b in bset for b in ('leg0', 'leg1', 'leg2', 'leg3'))
    )

    bounds = mesh.get_bounds()
    ox, oz = float(bounds.origin.x), float(bounds.origin.z)
    ex, ey, ez = float(bounds.box_extent.x), float(bounds.box_extent.y), float(bounds.box_extent.z)
    if resolved_head is not None:
        head_pivot = None
        for head_bone in ('head', 'head_parts'):
            if head_bone in mesh_ref:
                p = mesh_ref[head_bone]['pivot']
                head_pivot = (float(p.x), float(p.y), float(p.z))
                break
        if head_pivot is None:
            head_pivot = (ox, float(bounds.origin.y), oz + ez)
        hb = resolved_head.get_bounds()
        ox, oz, ex, ey, ez = combine_body_head_bounds(
            (ox, float(bounds.origin.y), oz),
            (ex, ey, ez),
            head_pivot,
            (float(hb.origin.x), float(hb.origin.y), float(hb.origin.z)),
            (float(hb.box_extent.x), float(hb.box_extent.y), float(hb.box_extent.z)),
            head_scale=head_scale,
        )

    cap_r, cap_h, mesh_rel_x, mesh_rel_z = compute_capsule_and_offset(
        ox,
        oz,
        ex,
        ey,
        ez,
        is_quadruped=is_quadruped,
    )

    # Estimate mesh-specific leg height (reads mesh ref pose so shared skeletons like Enderman / Iron Golem / babies stay accurate).
    leg_height = 0.0
    leg_candidates = ('pelvis', 'left_leg', 'right_leg', 'right_front_leg', 'left_front_leg', 'leg0', 'left_hind_leg', 'body')
    for bone_candidate in leg_candidates:
        if bone_candidate in mesh_ref:
            z = float(mesh_ref[bone_candidate]['pivot'].z)
            if z > 5.0:
                leg_height = z
                break
    if leg_height <= 5.0:
        leg_height = max(12.0, float(bounds.box_extent.z) * 0.75)

    mats = [str(m.material_slot_name) for m in (mesh.get_editor_property('materials') or ())]
    if resolved_head is not None:
        mats.extend(str(m.material_slot_name) for m in (resolved_head.get_editor_property('materials') or ()))
    has_face2d = any('face2d' in m.casefold() or 'face3d' in m.casefold() for m in mats)

    return MobAnatomy(
        mob_id=mob_id,
        mesh_path=mesh_path,
        skeleton_name=skel_name,
        capsule_radius=cap_r,
        capsule_half_height=cap_h,
        mesh_rel_x=mesh_rel_x,
        mesh_rel_z=mesh_rel_z,
        leg_height=round(leg_height, 2),
        has_head='head' in bset,
        has_face2d=has_face2d,
        has_right_arm='right_arm' in bset,
        has_physics=mesh.get_editor_property('physics_asset') is not None,
        is_biped=is_biped,
        is_quadruped=is_quadruped,
        is_baby=is_baby,
    )


def _get_style_enum_type():
    import unreal

    npc_cls = unreal.load_class(None, f'{NPC_BP_PATH}.{NPC_BP_PATH.rsplit("/", 1)[-1]}_C')
    if npc_cls is None:
        raise RuntimeError(f'找不到通用 NPC 蓝图: {NPC_BP_PATH}')
    cdo = unreal.get_default_object(npc_cls)
    return type(cdo.get_editor_property('动画风格'))


def create_or_update_anim_set(asset_path: str, spec: AnimSetSpec, *, save: bool = True):
    """创建或更新一个 ``PDA_NPCAnimSet`` 资产，自动执行 4 槽/4 状态缺省补齐并批量写入属性。"""
    import unreal

    clean_path = str(asset_path).split('.')[0]
    pda_cls = unreal.load_class(None, f'{ANIM_SET_CLASS_PATH}.{ANIM_SET_CLASS_PATH.rsplit("/", 1)[-1]}_C')
    if pda_cls is None:
        raise RuntimeError(f'找不到动作集父类蓝图: {ANIM_SET_CLASS_PATH}')

    if unreal.EditorAssetLibrary.does_asset_exist(clean_path):
        asset = unreal.load_asset(clean_path)
        if asset is None:
            raise RuntimeError(f'无法加载已有动作集资产: {clean_path}')
    else:
        folder, name = clean_path.rsplit('/', 1)
        unreal.EditorAssetLibrary.make_directory(folder)
        factory = unreal.DataAssetFactory()
        factory.set_editor_property('data_asset_class', pda_cls)
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, pda_cls, factory)
        if asset is None:
            raise RuntimeError(f'创建 PDA_NPCAnimSet 资产失败: {clean_path}')

    enum_type = _get_style_enum_type()
    sm_map = asset.get_editor_property('状态机动画')
    sm_map.clear()

    walk_spd, run_spd = spec.speeds[1], spec.speeds[2]
    for style_key, groups in spec.styles.items():
        enum_name = normalize_style_key(style_key)
        enum_val = getattr(enum_type, enum_name)
        complete_groups = fill_style_state_fallbacks(groups, walk_speed=walk_spd, run_speed=run_spd)
        struct_val = sm_map.setdefault(enum_val)
        struct_val.import_text(format_anim_array_text(complete_groups))
        sm_map[enum_val] = struct_val

    fwd_anim = unreal.load_asset(spec.forward_getup) if spec.forward_getup else None
    bwd_anim = unreal.load_asset(spec.backward_getup) if spec.backward_getup else None

    asset.modify()
    asset.set_editor_properties({
        '状态机动画': sm_map,
        '潜行走路跑步速度': unreal.Vector(float(spec.speeds[0]), float(spec.speeds[1]), float(spec.speeds[2])),
        '参考腿高': float(spec.ref_leg_height),
        '允许起身动画': bool(spec.allow_getup),
        '正面起身动画': fwd_anim,
        '背面起身动画': bwd_anim,
    })

    if save and not unreal.EditorAssetLibrary.save_loaded_asset(asset, only_if_is_dirty=False):
        raise RuntimeError(f'保存动作集资产失败: {clean_path}')
    return asset


def ensure_builtin_anim_sets(*names: str, save: bool = True) -> dict[str, object]:
    """批量生成或更新内置共享动作集（默认全部：`player`, `zombie`, `skeleton`, `iron_golem`, `quadruped`）。"""
    targets = tuple(names) if names else tuple(BUILTIN_ANIM_SETS.keys())
    results = {}
    for key in targets:
        if key not in BUILTIN_ANIM_SETS:
            raise ValueError(f'未知的内置动作集: {key!r}（可选: {", ".join(BUILTIN_ANIM_SETS)}）')
        spec = BUILTIN_ANIM_SETS[key]
        path = resolve_anim_set_asset_path(spec.name)
        results[key] = create_or_update_anim_set(path, spec, save=save)
    return results


def _export_java_clips_for_mesh(
    mesh,
    mob_id: str,
    *,
    fps: int = DEFAULT_NPC_EXPORT_FPS,
    prune_static_tracks: bool = True,
    save: bool = True,
) -> dict[str, str]:
    import unreal
    from mods.MCAnimConverter import ops as anim_ops

    candidates = find_java_clip_candidates(mob_id)
    if not candidates:
        return {}

    anim_root = Path(__file__).resolve().parents[2] / 'mods' / 'MCAnimConverter' / 'Anim' / 'vanilla'
    out_dir = resolve_anim_export_dir(mesh.get_path_name().split('.')[0], mob_id)
    exported: dict[str, str] = {}
    cache_by_clip: dict[str, str] = {}

    for role, entry in candidates.items():
        clip_name = str(entry['clip'])
        if clip_name in cache_by_clip:
            exported[role] = cache_by_clip[clip_name]
            continue
        src_file = anim_root / str(entry['file'])
        if not src_file.is_file():
            continue
        out_path = f'{out_dir}/AS_{clip_name}'
        if not unreal.EditorAssetLibrary.does_asset_exist(out_path):
            anim_ops.export_anim_sequence(
                str(src_file),
                mesh,
                out_path,
                clip=clip_name,
                fps=fps,
                save=save,
                prune_static_tracks=prune_static_tracks,
            )
        cache_by_clip[clip_name] = out_path
        exported[role] = out_path
    return exported


def ensure_anim_set_for_mesh(
    mesh_or_path,
    *,
    mob_id: str | None = None,
    anatomy: MobAnatomy | None = None,
    auto_export_anims: bool = False,
    fps: int = DEFAULT_NPC_EXPORT_FPS,
    prune_static_tracks: bool = True,
    rebuild: bool = False,
    save: bool = True,
):
    """为任意骨骼网格体匹配或按需构建共享 `PDA_NPCAnimSet`。

    优先级：
    1. 物种命中内置共享动作集且骨架兼容（如僵尸/猪/牛/羊/玩家/铁傀儡）→ 直接复用或生成对应内置 `DA_AnimSet_*`。
    2. 特殊骨架命中 MCAnimConverter Java 动作库（如苦力怕/蜘蛛/恶魂/悦灵等）→ 以 30 fps 精简骨轨按需导出并生成 `DA_AnimSet_<Species>`。
    3. 通用双足/四足自定义模型 → 复用 `DA_AnimSet_Player` 或 `DA_AnimSet_Quadruped`。
    4. 0 动画特殊模型 → 返回 `None`（允许静态/程序兜底 NPC，不报错阻断）。
    """
    import unreal

    mesh = _load_mesh(mesh_or_path)
    info = anatomy or inspect_mob_mesh(mesh)
    eff_mob_id = str(mob_id or info.mob_id).strip().casefold()

    # 1. Explicit built-in shared set match (verify skeleton compatibility).
    builtin_key = SPECIES_TO_BUILTIN_SET.get(eff_mob_id)
    if builtin_key:
        if (builtin_key in ('player', 'zombie', 'skeleton', 'iron_golem') and info.is_biped) or (
            builtin_key == 'quadruped' and info.is_quadruped
        ):
            spec = BUILTIN_ANIM_SETS[builtin_key]
            path = resolve_anim_set_asset_path(spec.name)
            if not rebuild and unreal.EditorAssetLibrary.does_asset_exist(path):
                return unreal.load_asset(path), {'source': 'builtin_cached', 'key': builtin_key, 'path': path}
            if auto_export_anims or rebuild:
                asset = create_or_update_anim_set(path, spec, save=save)
                return asset, {'source': 'builtin_created', 'key': builtin_key, 'path': path}

    # 2. Check existing packaged per-species AnimSet (works without local Java clips!) or export on demand when enabled.
    canonical = JAVA_CLIP_SPECIES_ALIASES.get(eff_mob_id, eff_mob_id)
    if canonical:
        title = ''.join(part.capitalize() for part in canonical.split('_'))
        packaged_path = resolve_anim_set_asset_path(title)
        species_path = resolve_anim_set_asset_path(title, mesh_path=info.mesh_path)
        for cand_path in dict.fromkeys((packaged_path, species_path)):
            if not rebuild and unreal.EditorAssetLibrary.does_asset_exist(cand_path):
                return unreal.load_asset(cand_path), {'source': 'species_cached', 'key': canonical, 'path': cand_path}
        if auto_export_anims:
            exported = _export_java_clips_for_mesh(
                mesh, eff_mob_id, fps=fps, prune_static_tracks=prune_static_tracks, save=save,
            )
            if exported:
                spec = build_species_anim_set_spec(eff_mob_id, exported, leg_height=info.leg_height)
                asset = create_or_update_anim_set(species_path, spec, save=save)
                return asset, {
                    'source': 'species_exported',
                    'key': canonical,
                    'path': species_path,
                    'clips': exported,
                }

    # 3. Fallback to shared Biped / Quadruped AnimSet for custom GLBs using compatible skeletons.
    fallback_key = 'player' if info.is_biped else ('quadruped' if info.is_quadruped else None)
    if fallback_key:
        spec = BUILTIN_ANIM_SETS[fallback_key]
        path = resolve_anim_set_asset_path(spec.name)
        if not rebuild and unreal.EditorAssetLibrary.does_asset_exist(path):
            return unreal.load_asset(path), {'source': 'family_fallback_cached', 'key': fallback_key, 'path': path}
        if auto_export_anims or rebuild:
            asset = create_or_update_anim_set(path, spec, save=save)
            return asset, {'source': 'family_fallback_created', 'key': fallback_key, 'path': path}

    return None, {'source': 'none', 'key': eff_mob_id, 'path': None}


def _npc_v2_struct_settings(
    actor,
    profile: NPCBehaviorProfile | None,
    *,
    speeds: tuple[float, float, float] | None = None,
) -> dict[str, object]:
    """在副本上配置 V2 三结构体（`移动配置` / `障碍处理` / `NPC行为配置`），随其他 Actor 属性一次写入。"""
    import unreal

    beh_sample = actor.get_editor_property('NPC行为配置')
    behavior_enum_cls = type(beh_sample.get_editor_property(_N_DEFAULT)) if (profile and profile.default_behavior) else None
    nav_enum_cls = type(beh_sample.get_editor_property(_N_NAV)) if (profile and profile.nav_mode) else None
    move_upd, obs_upd, beh_upd = build_npc_config_updates(
        profile,
        speeds=speeds,
        movement_enum_cls=unreal.MovementMode,
        behavior_enum_cls=behavior_enum_cls,
        nav_enum_cls=nav_enum_cls,
        vec3_cls=unreal.Vector,
        vec2_cls=unreal.Vector2D,
    )
    out = {}
    for field, updates in (('移动配置', move_upd), ('障碍处理', obs_upd), ('NPC行为配置', beh_upd)):
        value = (beh_sample if field == 'NPC行为配置' else actor.get_editor_property(field)).copy()
        if updates:
            value.set_editor_properties(updates)
        out[field] = value
    return out


def compute_floor_hover_offset(
    profile: NPCBehaviorProfile | None,
    *,
    scale_z: float = 1.0,
) -> tuple[float, float]:
    """返回 `(world_hover_cm, local_mesh_z_shift_cm)`，补偿 UE Mover 地面悬浮间距（2.15 cm）。

    - 飞行/水下 `MOVE_Flying` 生物不启用地面悬浮补偿（返回 `(0.0, 0.0)`）。
    - 地面行走生物将网格体下沉 `2.15 / scale_z`（世界空间固定 `2.15 cm`），放置位置抬升 `2.15 cm`，
      确保编辑器静止与 PIE 运行时脚底均精确贴地（0.0 cm）且首帧无跳变。
    """
    if profile is not None and str(profile.movement_mode or '').upper() == 'MOVE_FLYING':
        return 0.0, 0.0
    sz = max(0.05, abs(float(scale_z)))
    return MOVER_FLOOR_HOVER_CM, round(MOVER_FLOOR_HOVER_CM / sz, 3)


def fit_npc_collision(
    actor,
    *,
    mesh=None,
    anatomy: MobAnatomy | None = None,
    floor_hover: float = 0.0,
    scale_z: float | None = None,
) -> MobAnatomy:
    """根据当前或指定 `SkeletalMesh` 自动调整 `通用NPC` 的胶囊体尺寸与脚底接地偏移。"""
    import unreal

    skm, _ = _find_npc_mesh_components(actor)
    cap = actor.get_component_by_class(unreal.CapsuleComponent)
    if skm is None or cap is None:
        raise ValueError('目标 Actor 缺少 SkeletalMeshComponent 或 CapsuleComponent')
    target_mesh = _load_mesh(mesh) if mesh is not None else skm.get_skeletal_mesh_asset()
    if target_mesh is None:
        raise ValueError('Actor 当前未分配 SkeletalMesh')
    info = anatomy or inspect_mob_mesh(target_mesh)
    eff_sz = max(0.05, abs(float(scale_z if scale_z is not None else actor.get_actor_scale3d().z)))
    hover_local = float(floor_hover) / eff_sz if floor_hover else 0.0
    cap.set_capsule_size(float(info.capsule_radius), float(info.capsule_half_height), False)
    skm.set_relative_location(
        unreal.Vector(float(info.mesh_rel_x), 0.0, round(float(info.mesh_rel_z) - hover_local, 3)),
        False,
        False,
    )
    return info


_STYLE_SUFFIX_MAP: dict[str, str] = {
    'default': '',
    '默认': '',
    '默认动画': '',
    'vanilla': 'Vanilla',
    '原版': 'Vanilla',
    'trailer': 'Trailer',
    '宣传片': 'Trailer',
    'mocap': 'Mocap',
    '动捕': 'Mocap',
}


def npc_blueprint_suffix_tokens(
    *,
    face_mode: str = 'none',
    bend_mode: str = 'none',
    bevel: float = 0.0,
    extrude_mode: str = 'none',
    raw_rig: bool = False,
    split_head: bool = False,
    style: str = 'default',
    baby: bool = False,
) -> list[str]:
    """按 VanillaMobLoader 骨骼网格体命名规范生成语义后缀列表（供 NPC 蓝图命名与冲突消解复用）。"""
    tokens: list[str] = []
    bend_key = str(bend_mode or 'none').strip().lower()
    if bend_key in ('smooth', 'sharp', 'segment'):
        tokens.append(bend_key.capitalize())
    face_key = str(face_mode or 'none').strip().lower()
    if face_key in ('2d', '3d'):
        tokens.append(face_key.upper())
    if float(bevel or 0.0) > 0.0:
        tokens.append('Bevel')
    ext_key = str(extrude_mode or 'none').strip().lower()
    if ext_key == 'all':
        tokens.append('Extrude')
    elif ext_key == 'head':
        tokens.append('ExtrudeHead')
    elif ext_key == 'body':
        tokens.append('ExtrudeBody')
    if raw_rig:
        tokens.append('Raw')
    if split_head:
        tokens.append('Split')
    if baby:
        tokens.append('Baby')
    style_tok = _STYLE_SUFFIX_MAP.get(str(style or 'default').strip().lower(), '')
    if style_tok:
        tokens.append(style_tok)
    return tokens


def _strip_bp_npc_affixes(name: str) -> str:
    stem = str(name or '').strip()
    if stem.startswith(('SKM_', 'BP_')):
        stem = stem.split('_', 1)[1]
    if stem.endswith('_NPC'):
        stem = stem[:-4]
    return stem.strip('_') or 'Mob'


def resolve_unique_npc_blueprint_path(
    folder: str,
    base_name: str,
    *,
    exists_fn,
    overwrite: bool = False,
    use_bp_prefix: bool = True,
    face_mode: str = 'none',
    bend_mode: str = 'none',
    bevel: float = 0.0,
    extrude_mode: str = 'none',
    raw_rig: bool = False,
    split_head: bool = False,
    style: str = 'default',
    baby: bool = False,
) -> tuple[str, str]:
    """解析 NPC 蓝图资产名与路径；`overwrite=False` 时遇同名冲突优先追加骨骼网格体规范语义后缀，仍冲突再追加数字后缀。"""
    clean_folder = str(folder or '').rstrip('/')
    if not clean_folder:
        raise ValueError('必须提供有效的蓝图保存目录')

    if use_bp_prefix:
        stem = _strip_bp_npc_affixes(base_name)
        def _fmt(s: str) -> str:
            return f'BP_{s}_NPC'
    else:
        stem = str(base_name or '').strip() or 'Mob_NPC'
        def _fmt(s: str) -> str:
            return s

    primary_name = _fmt(stem)
    primary_path = f'{clean_folder}/{primary_name}'
    if overwrite or not exists_fn(primary_path):
        return primary_name, primary_path

    # 冲突时按 VanillaMobLoader 网格命名规则依次追加缺失的语义后缀（bend/face/bevel/extrude/raw/split/baby/style）
    existing_parts = {p.casefold() for p in stem.split('_') if p}
    extra_tokens = [
        tok for tok in npc_blueprint_suffix_tokens(
            face_mode=face_mode,
            bend_mode=bend_mode,
            bevel=bevel,
            extrude_mode=extrude_mode,
            raw_rig=raw_rig,
            split_head=split_head,
            style=style,
            baby=baby,
        )
        if tok.casefold() not in existing_parts
    ]

    candidate_stem = stem
    if extra_tokens:
        if use_bp_prefix:
            candidate_stem = f'{stem}_{"_".join(extra_tokens)}'
        elif stem.endswith('_NPC'):
            candidate_stem = f'{stem[:-4]}_{"_".join(extra_tokens)}_NPC'
        else:
            candidate_stem = f'{stem}_{"_".join(extra_tokens)}'
        cand_name = _fmt(candidate_stem)
        cand_path = f'{clean_folder}/{cand_name}'
        if not exists_fn(cand_path):
            return cand_name, cand_path

    # 语义后缀完全一致且仍存在时，按皮肤命名规则追加 _1, _2, ...
    idx = 1
    while True:
        if use_bp_prefix:
            num_name = f'BP_{candidate_stem}_NPC_{idx}'
        else:
            num_name = f'{candidate_stem}_{idx}'
        num_path = f'{clean_folder}/{num_name}'
        if not exists_fn(num_path):
            return num_name, num_path
        idx += 1


def _resolve_npc_assembly(
    target,
    *,
    mob_id: str | None = None,
    head_mesh=None,
    scale=None,
    baby: bool = False,
    anim_set=None,
    style: str = 'default',
    enable_look_at: bool | None = None,
    blink_interval: float | None = None,
    stride_rate: float | None = None,
    head_scale: float | None = None,
    auto_export_anims: bool = False,
    require_anim: bool = True,
    fps: int = DEFAULT_NPC_EXPORT_FPS,
):
    """解析 `place_npc` 与 `create_npc_blueprint` 共享的网格、动作集、尺寸与参数字典。"""
    import unreal
    from mineprep import editor_tools

    mesh = _load_mesh(target, baby=baby)
    resolved_head = _load_mesh(head_mesh) if head_mesh is not None else None
    eff_head_scale = (
        float(head_scale)
        if (head_scale is not None and math.isfinite(float(head_scale)) and float(head_scale) > 0.0)
        else 1.0
    )
    anatomy = inspect_mob_mesh(mesh, mob_id=mob_id, baby=baby, head_mesh=resolved_head, head_scale=eff_head_scale)

    if isinstance(anim_set, str):
        resolved_anim_set = unreal.load_asset(anim_set)
        if resolved_anim_set is None:
            raise ValueError(f'找不到指定动作集: {anim_set}')
    elif anim_set is not None:
        resolved_anim_set = anim_set
    else:
        resolved_anim_set, _meta = ensure_anim_set_for_mesh(
            mesh,
            anatomy=anatomy,
            auto_export_anims=auto_export_anims,
            fps=fps,
        )

    if require_anim and resolved_anim_set is None:
        raise ValueError(f'{anatomy.mob_id or mesh.get_name()}: 当前生物暂无可用 NPC 动画，无法作为 NPC 装配')

    bp_path = SPLIT_NPC_BP_PATH if resolved_head is not None else NPC_BP_PATH
    npc_cls = unreal.load_class(None, f'{bp_path}.{bp_path.rsplit("/", 1)[-1]}_C')
    if npc_cls is None:
        raise RuntimeError(f'找不到通用 NPC 蓝图: {bp_path}')

    behavior_profile = get_behavior_profile(anatomy.mob_id)
    scale_vec = editor_tools._as_vector(scale, default=unreal.Vector(1.0, 1.0, 1.0))
    floor_hover_world, floor_hover_local = compute_floor_hover_offset(behavior_profile, scale_z=scale_vec.z)

    enum_type = type(unreal.get_default_object(npc_cls).get_editor_property('动画风格'))
    style_enum = getattr(enum_type, normalize_style_key(style))

    ref_leg = 75.0
    if resolved_anim_set is not None:
        try:
            ref_leg = float(resolved_anim_set.get_editor_property('参考腿高') or 75.0)
        except Exception:
            ref_leg = 75.0
    eff_leg_height = anatomy.leg_height * max(0.05, float(scale_vec.z))
    eff_stride = (
        float(stride_rate)
        if stride_rate is not None
        else compute_stride_rate(eff_leg_height, ref_leg)
    )
    eff_look_at = anatomy.has_head if enable_look_at is None else bool(enable_look_at)
    if blink_interval is None:
        eff_blink_interval = DEFAULT_BLINK_INTERVAL if anatomy.has_face2d else 0.0
    else:
        eff_blink_interval = max(0.0, float(blink_interval))

    anim_speeds: tuple[float, float, float] | None = None
    if resolved_anim_set is not None:
        try:
            sv = resolved_anim_set.get_editor_property('潜行走路跑步速度')
            if sv is not None and float(sv.y) > 1.0:
                anim_speeds = (float(sv.x), float(sv.y), float(sv.z))
        except Exception:
            anim_speeds = None

    return {
        'mesh': mesh,
        'head_mesh': resolved_head,
        'head_scale': eff_head_scale,
        'anatomy': anatomy,
        'anim_set': resolved_anim_set,
        'parent_bp_path': bp_path,
        'parent_cls': npc_cls,
        'behavior_profile': behavior_profile,
        'scale_vec': scale_vec,
        'floor_hover_world': floor_hover_world,
        'floor_hover_local': floor_hover_local,
        'style_enum': style_enum,
        'stride_rate': eff_stride,
        'enable_look_at': eff_look_at,
        'blink_interval': eff_blink_interval,
        'anim_speeds': anim_speeds,
    }


def _build_npc_actor_settings(target_obj, assembly: dict) -> dict[str, object]:
    """构造写入 `通用NPC` 实例或子蓝图 CDO 的全部属性字典。"""
    resolved_anim_set = assembly['anim_set']
    settings: dict[str, object] = {
        '动作集': resolved_anim_set,
        '动画风格': assembly['style_enum'],
        '启用注视': assembly['enable_look_at'],
        '自动眨眼间隔': assembly['blink_interval'],
        '步频倍率': assembly['stride_rate'],
    }
    settings.update(_npc_v2_struct_settings(
        target_obj,
        assembly['behavior_profile'],
        speeds=assembly['anim_speeds'],
    ))
    if resolved_anim_set is not None:
        try:
            fwd_g = resolved_anim_set.get_editor_property('正面起身动画')
            bwd_g = resolved_anim_set.get_editor_property('背面起身动画')
            if fwd_g is not None:
                settings['俯卧起身动画'] = fwd_g
            if bwd_g is not None:
                settings['仰卧起身动画'] = bwd_g
        except Exception:
            pass
    return settings


def _find_blueprint_own_components(bp) -> dict[str, object]:
    """通过 `SubobjectDataSubsystem` 解析子蓝图自身的组件模板（不触碰父类模板）。"""
    import unreal

    sub = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    lib = unreal.SubobjectDataBlueprintFunctionLibrary
    cls_name = bp.generated_class().get_name()
    found: dict[str, object] = {}
    for handle in sub.k2_gather_subobject_data_for_blueprint(bp):
        data = sub.k2_find_subobject_data_from_handle(handle)
        comp = lib.get_object_for_blueprint(data, bp)
        if comp is None:
            continue
        outer = comp.get_outer().get_name()
        if outer not in (cls_name, 'Default__' + cls_name):
            continue
        var_name = str(lib.get_variable_name(data))
        if var_name and var_name != 'None' and var_name not in found:
            found[var_name] = comp
    return found


def create_npc_blueprint(
    target,
    *,
    folder: str,
    bp_name: str | None = None,
    use_bp_prefix: bool = True,
    mob_id: str | None = None,
    head_mesh=None,
    scale=None,
    baby: bool = False,
    anim_set=None,
    style: str = 'default',
    enable_look_at: bool | None = None,
    blink_interval: float | None = None,
    stride_rate: float | None = None,
    head_scale: float | None = None,
    auto_export_anims: bool = False,
    require_anim: bool = True,
    fps: int = DEFAULT_NPC_EXPORT_FPS,
    overwrite: bool = False,
    save: bool = True,
    sync_browser: bool = False,
    face_mode: str = 'none',
    bend_mode: str = 'none',
    bevel: float = 0.0,
    extrude_mode: str = 'none',
    raw_rig: bool = False,
    display_name: str | None = None,
) -> dict[str, object]:
    """生成轻量纯数据 NPC 子蓝图资产（继承自 `通用NPC` 或 `通用头身分离NPC`，可直接拖入场景与 PCG 散布器）。

    默认 `overwrite=False`：同名冲突时不覆盖，优先按 VanillaMobLoader 网格命名规范追加语义后缀，仍冲突再追加数字后缀。
    """
    import unreal
    from mineprep import editor_tools

    if unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world() is not None:
        raise RuntimeError('PIE 运行期间无法创建或编译 NPC 蓝图，请先停止播放')

    asm = _resolve_npc_assembly(
        target,
        mob_id=mob_id,
        head_mesh=head_mesh,
        scale=scale,
        baby=baby,
        anim_set=anim_set,
        style=style,
        enable_look_at=enable_look_at,
        blink_interval=blink_interval,
        stride_rate=stride_rate,
        head_scale=head_scale,
        auto_export_anims=auto_export_anims,
        require_anim=require_anim,
        fps=fps,
    )
    mesh = asm['mesh']
    resolved_head = asm['head_mesh']
    anatomy: MobAnatomy = asm['anatomy']
    scale_vec = asm['scale_vec']
    eff_head_scale = asm['head_scale']
    parent_cls = asm['parent_cls']
    parent_bp_path = asm['parent_bp_path']

    eal = unreal.EditorAssetLibrary
    bel = unreal.BlueprintEditorLibrary
    raw_name = str(bp_name or mesh.get_name())
    final_name, asset_path = resolve_unique_npc_blueprint_path(
        folder,
        raw_name,
        exists_fn=eal.does_asset_exist,
        overwrite=overwrite,
        use_bp_prefix=use_bp_prefix,
        face_mode=face_mode,
        bend_mode=bend_mode,
        bevel=bevel,
        extrude_mode=extrude_mode,
        raw_rig=raw_rig,
        split_head=resolved_head is not None,
        style=style,
        baby=baby,
    )
    clean_folder = str(folder).rstrip('/')

    created = False
    if eal.does_asset_exist(asset_path):
        bp = eal.load_asset(asset_path)
        if not isinstance(bp, unreal.Blueprint):
            raise ValueError(f'目标路径已被非蓝图资产占用: {asset_path}')
        cur_parent = bel.get_blueprint_parent_class(bp)
        if cur_parent != parent_cls:
            bel.reparent_blueprint(bp, parent_cls)
    else:
        factory = unreal.BlueprintFactory()
        factory.set_editor_property('parent_class', parent_cls)
        bp = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            final_name, clean_folder, unreal.Blueprint, factory,
        )
        if not isinstance(bp, unreal.Blueprint):
            raise RuntimeError(f'创建 NPC 蓝图失败: {asset_path}')
        created = True

    def _apply_templates_and_cdo():
        comps = _find_blueprint_own_components(bp)
        cap = comps.get('Capsule')
        skm = comps.get('SkeletalMesh')
        head_comp = comps.get('Head')
        if skm is None or cap is None:
            raise RuntimeError(f'无法获取子蓝图自有组件模板: {asset_path}')

        cap.modify()
        cap.set_capsule_size(float(anatomy.capsule_radius), float(anatomy.capsule_half_height), False)
        cap.set_editor_property('relative_scale3d', scale_vec)

        skm.modify()
        _clear_mesh_material_overrides(skm)
        skm.set_skeletal_mesh_asset(mesh)
        skm.set_editor_property(
            'relative_location',
            unreal.Vector(
                float(anatomy.mesh_rel_x),
                0.0,
                round(float(anatomy.mesh_rel_z) - float(asm['floor_hover_local']), 3),
            ),
        )

        if resolved_head is not None:
            if head_comp is None:
                raise RuntimeError(f'头身分离 NPC 子蓝图缺少 Head 组件模板: {asset_path}')
            head_comp.modify()
            _clear_mesh_material_overrides(head_comp)
            head_comp.set_skeletal_mesh_asset(resolved_head)
            head_comp.set_editor_property('relative_location', unreal.Vector(0.0, 0.0, 0.0))
            head_comp.set_editor_property('relative_rotation', unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0))
            head_comp.set_editor_property('relative_scale3d', unreal.Vector(eff_head_scale, eff_head_scale, eff_head_scale))
            editor_tools._apply_slim_head_materials(head_comp, resolved_head, anatomy.mesh_path)

        cdo = unreal.get_default_object(bp.generated_class())
        cdo.modify()
        cdo.set_editor_properties(defaults)

    # Regenerate from the parent, including fields the new species does not override.
    parent_cdo = unreal.get_default_object(parent_cls)
    defaults = _build_npc_actor_settings(parent_cdo, asm)
    for field in ('俯卧起身动画', '仰卧起身动画'):
        if field not in defaults:
            defaults[field] = parent_cdo.get_editor_property(field)
    _apply_templates_and_cdo()
    bel.compile_blueprint(bp)

    # 编译可能重建 CDO 并回退刚写入的默认值：读回核对，有丢失则补写（无需二次重编译）
    cdo_after = unreal.get_default_object(bp.generated_class())
    expected_set = asm['anim_set']
    if cdo_after.get_editor_property('动作集') != expected_set:
        cdo_after.modify()
        cdo_after.set_editor_properties(defaults)

    if anatomy.mob_id:
        eal.set_metadata_tag(bp, 'Mineprep.NPCMobId', anatomy.mob_id)
    eal.set_metadata_tag(bp, 'Mineprep.NPCStyle', str(style or 'default'))
    if display_name:
        eal.set_metadata_tag(bp, 'VanillaMobLoader.Name', str(display_name))

    saved = eal.save_loaded_asset(bp, False) if save else False
    if save and not saved:
        raise RuntimeError(f'NPC 蓝图保存失败: {asset_path}')
    if sync_browser:
        eal.sync_browser_to_objects([asset_path])

    return {
        'blueprint': bp,
        'path': asset_path,
        'name': final_name,
        'parent': parent_bp_path,
        'mob_id': anatomy.mob_id,
        'created': created,
        'saved': saved,
    }


def build_builtin_npc_blueprints(
    *,
    presets: Sequence[tuple[str, str]] = BUILTIN_NPC_PRESETS,
    folder: str = BUILTIN_NPC_BP_DIR,
    overwrite: bool = True,
    save: bool = True,
) -> list[dict[str, object]]:
    """批量生成内置轻量纯数据 NPC 子蓝图（供 `背景生物散布器` 与内容浏览器直接拖拽使用）。"""
    results: list[dict[str, object]] = []
    for mob_id, bp_name in presets:
        res = create_npc_blueprint(
            mob_id,
            folder=folder,
            bp_name=bp_name,
            use_bp_prefix=False,
            mob_id=mob_id,
            overwrite=overwrite,
            save=save,
        )
        results.append(res)
    return results


def place_npc(
    target,
    *,
    mob_id: str | None = None,
    head_mesh=None,
    loc=None,
    placement=None,
    rot=None,
    scale=None,
    baby: bool = False,
    label: str | None = None,
    anim_set=None,
    style: str = 'default',
    enable_look_at: bool | None = None,
    blink_interval: float | None = None,
    stride_rate: float | None = None,
    head_scale: float | None = None,
    auto_export_anims: bool = False,
    require_anim: bool = True,
    fps: int = DEFAULT_NPC_EXPORT_FPS,
    select: bool = False,
):
    """通用 NPC 一键装配与放置入口（传入 `head_mesh` 时自动选用 `通用头身分离NPC`）。

    直接写入组件 `SkeletalMesh` 与 `PDA_NPCAnimSet` 动作集，兼容细节面板修改与重启持久化。
    默认发布安全模式（`auto_export_anims=False, require_anim=True`）：优先复用已打包的
    `/Game/Mineprep/生物模型rigs/Anim/AnimSets/DA_AnimSet_*`，若找不到可用动画则拒绝放置。
    """
    import unreal
    from mineprep import editor_tools

    asm = _resolve_npc_assembly(
        target,
        mob_id=mob_id,
        head_mesh=head_mesh,
        scale=scale,
        baby=baby,
        anim_set=anim_set,
        style=style,
        enable_look_at=enable_look_at,
        blink_interval=blink_interval,
        stride_rate=stride_rate,
        head_scale=head_scale,
        auto_export_anims=auto_export_anims,
        require_anim=require_anim,
        fps=fps,
    )
    mesh = asm['mesh']
    resolved_head = asm['head_mesh']
    eff_head_scale = asm['head_scale']
    anatomy: MobAnatomy = asm['anatomy']
    npc_cls = asm['parent_cls']
    scale_vec = asm['scale_vec']
    floor_hover_world = asm['floor_hover_world']

    rot_val = editor_tools._as_rotator(rot)
    if loc is not None:
        position, grounded = editor_tools._as_vector(loc), True
    else:
        position, grounded = placement or editor_tools._mob_placement_target()
    if grounded:
        position = position + unreal.Vector(0, 0, anatomy.capsule_half_height * scale_vec.z + floor_hover_world)

    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    with unreal.ScopedEditorTransaction('放置通用 NPC'):
        actor = eas.spawn_actor_from_class(npc_cls, position, rot_val)
        if actor is None:
            raise RuntimeError('生成 通用NPC Actor 失败')
        try:
            skm, head_comp = _find_npc_mesh_components(actor)
            if skm is None:
                raise RuntimeError('通用NPC 缺少 SkeletalMeshComponent')
            _clear_mesh_material_overrides(skm)
            skm.set_skeletal_mesh_asset(mesh)
            if resolved_head is not None:
                if head_comp is None:
                    raise RuntimeError('通用头身分离NPC 缺少 Head 组件')
                _clear_mesh_material_overrides(head_comp)
                head_comp.set_skeletal_mesh_asset(resolved_head)
                head_comp.set_relative_transform(unreal.Transform(scale=[eff_head_scale] * 3), False, False)
                editor_tools._apply_slim_head_materials(head_comp, resolved_head, anatomy.mesh_path)
            if scale is not None:
                actor.set_actor_scale3d(scale_vec)
            fit_npc_collision(
                actor,
                mesh=mesh,
                anatomy=anatomy,
                floor_hover=floor_hover_world,
                scale_z=scale_vec.z,
            )

            actor.set_editor_properties(_build_npc_actor_settings(actor, asm))
            from mineprep.mob.aux_collision import sync_actor_aux_collision
            if not sync_actor_aux_collision(actor, force=True):
                try:
                    if actor.get_editor_property('辅助碰撞箱'):
                        actor.set_editor_property('辅助碰撞箱', {})
                except Exception:
                    pass
            actor.set_actor_label(str(label) if label else f'{anatomy.mob_id}_NPC')
            actor.call_method('UserConstructionScript')
        except Exception:
            eas.destroy_actor(actor)
            raise
        if select:
            eas.set_selected_level_actors([actor])
    return actor
