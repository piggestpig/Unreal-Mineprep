"""装扮物理系统：UE 5.8 原生 ControlRigDynamics 共享解算器、PostProcess ABP 与三档互斥切换。"""
from __future__ import annotations

import hashlib
import json

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from .wardrobe_catalog import VALID_PHYSICS_MODES, WARDROBE_META_SOURCE_HASH

HAIR_DYNAMICS_DIR = '/Game/Mineprep/生物模型rigs/Core'
HAIR_DYNAMICS_CR_PATH = f'{HAIR_DYNAMICS_DIR}/CR_MineprepHairDynamics'
HAIR_DYNAMICS_ABP_PATH = f'{HAIR_DYNAMICS_DIR}/ABP_MineprepHairDynamics'
HAIR_DYNAMICS_VERSION_TAG = 'Mineprep.HairDynamicsVersion'
HAIR_DYNAMICS_VERSION = '4'
WARDROBE_PA_VERSION_TAG = 'Mineprep.WardrobePAVersion'
WARDROBE_PA_INPUT_HASH_TAG = 'Mineprep.WardrobePAInputHash'
WARDROBE_PA_VERSION = '11'

# 长发碰撞通道（修复旧 Hair.py 错把移动头发设为 WorldStatic 的问题，改为动态 PhysicsBody）
_COLLISION_BLOCK_CHANNELS = (
    'ECC_WORLD_STATIC',
    'ECC_WORLD_DYNAMIC',
    'ECC_PHYSICS_BODY',
    'ECC_PAWN',
    'ECC_VEHICLE',
    'ECC_DESTRUCTIBLE',
)


def _warn(msg: str) -> None:
    try:
        import mineprep
        mineprep.warn(msg)
    except Exception:
        if unreal is not None:
            unreal.log_warning(msg)


def has_control_rig_dynamics() -> bool:
    if unreal is None:
        return False
    return unreal.find_object(None, '/Script/ControlRigDynamics') is not None


def _build_hair_dynamics_rig(asset) -> None:
    """构建骨架无关的 ControlRigDynamics 头发解算图：

    - `PrepareForExecution`：导入当前骨骼网格骨架，在 `root` 挂接世界空间动力学求解器；
      遍历 `root` 的全部直接子骨，凡拥有子骨链的分支（即动态发束，跳过单叶装饰骨/固定帽体），
      将分支根骨设为 `Kinematic`（锚定头皮并朝向子粒旋转）、其所有后代骨设为 `Simulated`。
    - `BeginExecution`：以 `Alpha` 推进求解器，`bReadBoneOrientations=True` 写回平滑骨旋转。
    """
    from mineprep.mob.physics_solver import PhysicsGraph

    controller = asset.get_controller()
    nodes = list(asset.get_default_model().get_nodes())
    if nodes:
        controller.remove_nodes(nodes)

    hierarchy = asset.get_hierarchy_controller()
    for key in reversed(asset.get_hierarchy().get_all_keys()):
        hierarchy.remove_element(key, setup_undo=False)

    for var in asset.get_member_variables():
        if not asset.remove_member_variable(var.name):
            raise RuntimeError('无法移除旧头发动力学变量: ' + str(var.name))

    variables = (
        ('SolverKey', '/Script/ControlRig.RigComponentKey', False, ''),
        ('Alpha', 'float', True, '1.0'),
        ('Strength', 'float', True, '4.2'),
        ('DampingRatio', 'float', True, '0.55'),
        ('AngleLimit', 'float', True, '22.0'),
        ('GravityMultiplier', 'float', True, '0.22'),
    )
    for name, cpp_path, public, default in variables:
        if str(asset.add_member_variable(name, cpp_path, public, False, default)) != name:
            raise RuntimeError('无法创建头发动力学变量: ' + name)

    class DynamicsGraph(PhysicsGraph):
        def dynamics(self, unit, **inputs):
            node = self.node('RigUnit_' + unit, 'ControlRigDynamics', _is_exec=True, **inputs)
            self.wire(node, 'ExecuteContext', self.event)
            self.event = node, 'ExecuteContext'
            return node

    g = DynamicsGraph(asset)

    # ---- Construction Event: PrepareForExecution ----
    g.start('PrepareForExecution', y=0)
    g.execute('HierarchyImportFromSkeleton', bIncludeCurves=True, bIncludeVirtualBones=False)

    # Guard against empty preview hierarchy when opening CR_MineprepHairDynamics standalone
    # so the Control Rig compiles cleanly with 0 errors even without a preview mesh assigned.
    root_exists = g.node('RigUnit_ItemExists', 'ControlRig', Item='(Type=Bone,Name="root")')
    g.branch((root_exists, 'Exists'))

    spawn_solver = g.dynamics(
        'SpawnDynamicsSolver1',
        Owner='(Type=Bone,Name="root")',
        Settings__SimulationSpace='World',
        Settings__Gravity='(X=0.0,Y=0.0,Z=-981.0)',
        Settings__MaxTimeStep=1.0 / 30.0,
        Settings__MaxNumSteps=4,
        Settings__NumIterations=2,
        Settings__NumConstraintSubIterations=2,
        Settings__bReadBoneOrientations=True,
        Settings__bReadBonePositions=False,
    )
    solver_key = (spawn_solver, 'DynamicsSolverComponentKey')
    g.variable('SolverKey', solver_key)

    # Iterate direct children of `root`; only children with >= 1 descendant form dynamic hair chains.
    direct_children = g.node(
        'RigUnit_HierarchyGetChildren', 'ControlRig',
        Parent='(Type=Bone,Name="root")',
        bIncludeParent=False,
        bRecursive=False,
    )
    rig_key_struct = unreal.RigElementKey.static_struct()
    chain_loop = g.array('ITERATOR', (direct_children, 'Children.Keys'),
                         type_name='FRigElementKey', type_object=rig_key_struct)

    descendants = g.node(
        'RigUnit_HierarchyGetChildren', 'ControlRig',
        Parent=(chain_loop, 'Element'),
        bIncludeParent=False,
        bRecursive=True,
    )
    desc_num = g.array('GET_NUM', (descendants, 'Children.Keys'),
                       type_name='FRigElementKey', type_object=rig_key_struct)
    g.branch(g.math('IntGreater', A=(desc_num, 'Num'), B=0))

    # Anchor chain root as Kinematic (position stays locked on scalp, orientation tracks simulated child!)
    g.dynamics(
        'SpawnDynamicsParticle',
        Owner=(chain_loop, 'Element'),
        DynamicsSolverComponentKey=solver_key,
        ParticleProperties__MovementType='Kinematic',
        ParticleProperties__Radius=2.0,
        ParticleProperties__bCollideWithColliders=False,
    )

    # Spawn Simulated particles on every descendant along this hair chain.
    desc_loop = g.array('ITERATOR', (descendants, 'Children.Keys'),
                        type_name='FRigElementKey', type_object=rig_key_struct)
    g.dynamics(
        'SpawnDynamicsParticle',
        Owner=(desc_loop, 'Element'),
        DynamicsSolverComponentKey=solver_key,
        ParticleProperties__MovementType='Simulated',
        ParticleProperties__Radius=2.0,
        ParticleProperties__Mass=0.25,
        ParticleProperties__GravityMultiplier=g.variable('GravityMultiplier'),
        ParticleProperties__Strength=g.variable('Strength'),
        ParticleProperties__DampingRatio=g.variable('DampingRatio'),
        ParticleProperties__TargetVelocityInfluence=0.25,
        ParticleProperties__TargetMode=1.0,
        ParticleProperties__AngleLimit=g.variable('AngleLimit'),
        ParticleProperties__AngleLimitStrength=20.0,
        ParticleProperties__Damping=1.2,
        ParticleProperties__bCollideWithColliders=False,
    )

    # ---- Forward Solve: BeginExecution ----
    g.start('BeginExecution', y=900)
    root_exists_run = g.node('RigUnit_ItemExists', 'ControlRig', Item='(Type=Bone,Name="root")')
    g.branch((root_exists_run, 'Exists'))
    g.dynamics(
        'StepDynamicsSolver',
        DynamicsSolverComponentKey=g.variable('SolverKey'),
        Alpha=g.math('FloatClamp', Value=g.variable('Alpha'), Minimum=0.0, Maximum=1.0),
        bTrackVelocitiesDuringPassThrough=True,
    )


def ensure_hair_dynamics_rig(destination: str = HAIR_DYNAMICS_CR_PATH, *, rebuild: bool = False):
    """确保共享骨架无关 `CR_MineprepHairDynamics` 已创建并编译。"""
    if unreal is None:
        raise RuntimeError('ensure_hair_dynamics_rig requires Unreal Editor')
    if not has_control_rig_dynamics():
        raise RuntimeError('ControlRigDynamics 插件未启用或尚未重启加载，无法构建头发轻量飘动解算器')

    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(destination) and not rebuild:
        loaded = unreal.load_asset(destination)
        if isinstance(loaded, unreal.ControlRigBlueprint):
            actual = str(lib.get_metadata_tag(loaded, HAIR_DYNAMICS_VERSION_TAG) or '').strip()
            if actual != HAIR_DYNAMICS_VERSION:
                _warn(
                    f'头发动力学绑定 {destination} 版本为 {actual or "未标记"}（当前推荐 v{HAIR_DYNAMICS_VERSION}），'
                    '未自动覆盖，如需重建请传 rebuild=True。'
                )
            return loaded

    folder, _ = destination.rsplit('/', 1)
    lib.make_directory(folder)
    if lib.does_asset_exist(destination):
        cr_bp = unreal.load_asset(destination)
    else:
        cr_bp = unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(destination)
    if not isinstance(cr_bp, unreal.ControlRigBlueprint):
        raise RuntimeError('无法创建头发动力学 ControlRig: ' + destination)

    aes = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    aes.close_all_editors_for_asset(cr_bp)

    cr_bp.set_auto_vm_recompile(False)
    try:
        _build_hair_dynamics_rig(cr_bp)
    finally:
        cr_bp.set_auto_vm_recompile(True)

    cr_bp.recompile_vm()
    lib.set_metadata_tag(cr_bp, HAIR_DYNAMICS_VERSION_TAG, HAIR_DYNAMICS_VERSION)
    if not lib.save_loaded_asset(cr_bp):
        raise RuntimeError('保存头发动力学 ControlRig 失败: ' + destination)
    return cr_bp


def ensure_hair_dynamics_abp(destination: str = HAIR_DYNAMICS_ABP_PATH, *, rebuild: bool = False):
    """确保共享骨架无关模板后处理动画蓝图 `ABP_MineprepHairDynamics` 就绪。"""
    if unreal is None:
        raise RuntimeError('ensure_hair_dynamics_abp requires Unreal Editor')
    from mineprep.mob.face.solver import _find_animgraph_node_entry

    lib = unreal.EditorAssetLibrary
    cr_bp = ensure_hair_dynamics_rig(HAIR_DYNAMICS_CR_PATH, rebuild=rebuild)

    if lib.does_asset_exist(destination) and not rebuild:
        loaded = unreal.load_asset(destination)
        if isinstance(loaded, unreal.AnimBlueprint):
            actual = str(lib.get_metadata_tag(loaded, HAIR_DYNAMICS_VERSION_TAG) or '').strip()
            if actual == HAIR_DYNAMICS_VERSION:
                return loaded

    folder, asset_name = destination.rsplit('/', 1)
    lib.make_directory(folder)
    if lib.does_asset_exist(destination):
        abp = unreal.load_asset(destination)
    else:
        abf = unreal.AnimBlueprintFactory()
        abf.set_editor_property('template', True)
        abf.set_editor_property('parent_class', unreal.AnimInstance)
        abp = unreal.AssetToolsHelpers.get_asset_tools().create_asset(asset_name, folder, unreal.AnimBlueprint, abf)
    if not isinstance(abp, unreal.AnimBlueprint):
        raise RuntimeError('无法创建头发动力学后处理动画蓝图: ' + destination)

    ged = unreal.BlueprintGraphEditor.get_graph_editor_by_name(abp, 'AnimGraph')
    all_nodes = list(ged.list_all_nodes())
    root_node = next((n for n in all_nodes if 'Root' in n.get_class().get_name()), None)
    if root_node is None:
        raise RuntimeError(f'{asset_name} 缺少 AnimGraph Root 节点')
    extra_nodes = [n for n in all_nodes if n != root_node]
    if extra_nodes:
        ged.remove_nodes(extra_nodes)

    root_in = unreal.BlueprintEditorLibrary.list_input_pins(root_node)
    in_name = _find_animgraph_node_entry(ged, root_in, ('Input Pose', '输入姿势', 'Linked Input Pose'))
    cr_name = _find_animgraph_node_entry(ged, root_in, ('Control Rig', '绑定控制'))
    if not in_name or not cr_name:
        raise RuntimeError(f'无法定位 AnimGraph 节点: in_pose={in_name!r}, control_rig={cr_name!r}')

    in_pose = ged.create_node_from_name(in_name, unreal.Vector2D(-560, 0), root_in)
    cr_node = ged.create_node_from_name(cr_name, unreal.Vector2D(-280, 0), root_in)
    if not in_pose or not cr_node:
        raise RuntimeError(f'创建 {asset_name} 节点失败')

    cls_path = cr_bp.get_rig_vm_host_class().get_path_name()
    ns = cr_node.get_editor_property('node').copy()
    ns.import_text(
        f'(ControlRigAssetReference=(BlueprintRigClass="{cls_path}"),'
        f'DefaultControlRigAssetReference=(BlueprintRigClass="{cls_path}"),'
        f'bResetInputPoseToInitial=False,bTransferInputPose=True,bTransferInputCurves=False)'
    )
    cr_node.set_editor_property('node', ns)

    in_out = unreal.BlueprintEditorLibrary.list_output_pins(in_pose)[0]
    cr_ins = unreal.BlueprintEditorLibrary.list_input_pins(cr_node)
    cr_out = unreal.BlueprintEditorLibrary.list_output_pins(cr_node)[0]
    cr_src = next(p for p in cr_ins if str(unreal.BlueprintGraphPinLibrary.get_pin_name(p)) == 'Source')
    if not unreal.BlueprintGraphPinLibrary.try_create_connection(in_out, cr_src):
        raise RuntimeError(f'连接 {asset_name} ControlRig 输入引脚失败')
    if not unreal.BlueprintGraphPinLibrary.try_create_connection(cr_out, root_in[0]):
        raise RuntimeError(f'连接 {asset_name} ControlRig 输出引脚失败')

    unreal.BlueprintEditorLibrary.compile_blueprint(abp)
    errs = ged.list_nodes_with_errors()
    if errs:
        raise RuntimeError(f'编译 {asset_name} 失败: ' + ', '.join(n.get_name() for n in errs))

    lib.set_metadata_tag(abp, HAIR_DYNAMICS_VERSION_TAG, HAIR_DYNAMICS_VERSION)
    if not lib.save_loaded_asset(abp):
        raise RuntimeError(f'保存 {asset_name} 失败: ' + destination)
    return abp


def _set_parent_aux_collision(actor, enabled: bool) -> None:
    if actor is None:
        return
    try:
        actor.set_editor_property('启用辅助碰撞箱', bool(enabled))
    except Exception:
        pass


def validate_dynamics_topology(bone_parents: dict[str, str | None], entry=None) -> list[str]:
    """校验骨架层级是否符合 CR_MineprepHairDynamics 拓扑规则（纯 Python，离线可用）。

    规则：
    - 顶层根骨为 `root`（大小写不敏感）；
    - 动态发链须以 `root` 的直接子骨起头且长度 >= 2，逐级父子相连；
    - 除 `root` 外，清单中标记为 `fixed_bones` 的骨不应拥有子骨（否则解算器会将其子树纳入模拟）。
    """
    issues: list[str] = []
    lower_to_name = {str(k).lower(): str(k) for k in bone_parents}
    root_name = lower_to_name.get('root')
    if root_name is None:
        return ['骨架缺少顶层根骨 `root`，无法被 CR_MineprepHairDynamics 驱动']

    children: dict[str, list[str]] = {str(k): [] for k in bone_parents}
    for bone, parent in bone_parents.items():
        if parent is not None and str(parent) in children:
            children[str(parent)].append(str(bone))

    if entry is None:
        return issues

    fixed_lower = {str(b).lower() for b in getattr(entry, 'fixed_bones', ()) or ()}
    for fb in getattr(entry, 'fixed_bones', ()) or ():
        actual = lower_to_name.get(str(fb).lower())
        if actual is None:
            issues.append(f'fixed_bones 中的骨骼 `{fb}` 在骨架中不存在')
        elif actual.lower() != 'root' and children.get(actual):
            issues.append(
                f'固定骨 `{actual}` 下挂有子骨 {children[actual]}，当前共享解算器会自动模拟 `root` 下所有带子骨的分支'
            )

    declared_roots: set[str] = set()
    for chain in getattr(entry, 'dynamic_chains', ()) or ():
        if len(chain) < 2:
            issues.append(f'dynamic_chains 条目 {chain!r} 长度不足 2 节骨')
            continue
        first = lower_to_name.get(str(chain[0]).lower())
        if first is None:
            issues.append(f'发链首骨 `{chain[0]}` 在骨架中不存在')
            continue
        p0 = bone_parents.get(first)
        if p0 is None or str(p0).lower() != 'root':
            issues.append(f'发链首骨 `{first}` 的父骨为 `{p0}`，需直接挂在 `root` 下')
        declared_roots.add(first.lower())
        prev = first
        for bn in chain[1:]:
            cur = lower_to_name.get(str(bn).lower())
            if cur is None:
                issues.append(f'发链骨骼 `{bn}` 在骨架中不存在')
                break
            if str(bone_parents.get(cur) or '').lower() != prev.lower():
                issues.append(f'发链骨骼 `{cur}` 的父骨为 `{bone_parents.get(cur)}`，预期为 `{prev}`')
            prev = cur

    if declared_roots:
        for child in children.get(root_name, ()):
            if children.get(child) and child.lower() not in declared_roots and child.lower() not in fixed_lower:
                issues.append(f'`root` 下的多节骨分支 `{child}` 未在清单 dynamic_chains 中声明，但会被解算器自动模拟')

    return issues


def leaf_bone_has_forward_mesh(
    local_min: tuple[float, float, float] | None,
    local_max: tuple[float, float, float] | None,
    *,
    min_extent_cm: float = 8.0,
) -> bool:
    """判断末梢叶骨在关节前方（+Z）是否实际覆盖足够长度的网格顶点（纯 Python，离线可用）。

    对于放置在发尾边缘的 `*_tip` 标记骨（顶点几乎全在负向 `z <= 0`），返回 False，
    构建 PhysicsAsset 时不再为其生成伸出模型之外的悬空胶囊体（让叶骨随父刚体刚性跟随即可）。
    """
    if local_min is None or local_max is None:
        return False
    return float(local_max[2]) >= float(min_extent_cm)


def compute_bone_capsule_spec(
    local_min: tuple[float, float, float] | None,
    local_max: tuple[float, float, float] | None,
    child_offset: tuple[float, float, float] | None = None,
    *,
    parent_seg_len: float = 8.0,
) -> tuple[tuple[float, float, float], tuple[float, float, float], float, float]:
    """根据骨骼链朝向与蒙皮截面尺寸推导贴合发束/发幕实体的胶囊体参数（纯 Python，离线可用）。

    要点：
    - 胶囊体严格约束在 `[0, seg_len]`（当前骨到子骨）之间，不向负向翻折也不超出模型末端悬空；
    - 胶囊半径按蒙皮截面厚度自适应（约 `0.30 × thin_span`，落在 `[1.5, 4.2] cm`），既避免第 0 帧与头部碰撞箱穿插，
      又能阻止体素发片在碰到头部碰撞箱前先穿模；
    - 当单根骨骼驱动一整片宽发幕或整束马尾时（横向跨度 >= 14 cm 且 >= 1.6 × 厚度），
      生成覆盖发幕约 85% 全宽（上限 48 cm）的横向宽胶囊体。

    返回 `(center_xyz, rotation_pyr, radius_cm, length_cm)`，其中 `length_cm` 为不含两端半球的圆柱长度。
    """
    def _rot_for_axis(axis_idx: int) -> tuple[float, float, float]:
        if axis_idx == 0:
            return (90.0, 0.0, 0.0)
        if axis_idx == 1:
            return (0.0, 0.0, 90.0)
        return (0.0, 0.0, 0.0)

    def _cross_extents(bone_axis: int) -> tuple[int, float, float] | None:
        if local_min is None or local_max is None:
            return None
        ext = (
            max(0.5, float(local_max[0]) - float(local_min[0])),
            max(0.5, float(local_max[1]) - float(local_min[1])),
            max(0.5, float(local_max[2]) - float(local_min[2])),
        )
        cross_axes = [i for i in range(3) if i != bone_axis]
        a0, a1 = cross_axes[0], cross_axes[1]
        wide_axis = a0 if ext[a0] >= ext[a1] else a1
        thin_axis = a1 if wide_axis == a0 else a0
        return wide_axis, ext[wide_axis], ext[thin_axis]

    def _adaptive_radius(thin_span: float | None, *, wide: bool = False) -> float:
        if thin_span is None:
            return 1.8
        cap = 4.2 if wide else 3.0
        floor = 2.0 if wide else 1.5
        return round(max(floor, min(cap, 0.30 * thin_span)), 2)

    def _wide_curtain_capsule(
        ctr: tuple[float, float, float],
        bone_axis: int,
    ) -> tuple[tuple[float, float, float], tuple[float, float, float], float, float] | None:
        info = _cross_extents(bone_axis)
        if info is None:
            return None
        wide_axis, wide_span, thin_span = info
        if wide_span >= 14.0 and wide_span >= 1.6 * thin_span:
            rad = _adaptive_radius(thin_span, wide=True)
            total_w = min(48.0, 0.85 * wide_span)
            cyl = max(0.5, total_w - 2.0 * rad)
            return (ctr, _rot_for_axis(wide_axis), rad, cyl)
        return None

    if child_offset is not None:
        ox, oy, oz = (float(v) for v in child_offset)
        ax = (abs(ox), abs(oy), abs(oz))
        seg_len = max(ax)
        if seg_len >= 1.0:
            axis = ax.index(seg_len)
            # Keep capsule centered at 0.45 * seg_len with 0.72 * seg_len height so it stays comfortably
            # inside curved/subdivided hair tips without poking out the bottom face!
            ctr = (0.45 * ox, 0.45 * oy, 0.45 * oz)
            curtain = _wide_curtain_capsule(ctr, axis)
            if curtain is not None:
                return curtain
            info = _cross_extents(axis)
            radius = _adaptive_radius(info[2] if info is not None else None, wide=False)
            cyl_len = max(0.2, 0.72 * seg_len - 2.0 * radius)
            return (ctr, _rot_for_axis(axis), radius, cyl_len)

    # Leaf bone with substantial forward mesh (e.g. long ponytail tip): clamp strictly inside `[0, 0.75 * local_max.z]`!
    pos_z = max(2.0, 0.75 * float(local_max[2])) if (local_min is not None and local_max is not None) else max(2.0, min(6.0, 0.45 * float(parent_seg_len or 8.0)))
    ctr_tip = (0.0, 0.0, 0.5 * pos_z)
    curtain_tip = _wide_curtain_capsule(ctr_tip, 2)
    if curtain_tip is not None:
        return curtain_tip
    info_tip = _cross_extents(2)
    radius_tip = _adaptive_radius(info_tip[2] if info_tip is not None else None, wide=False)
    cyl_len = max(0.2, pos_z - 2.0 * radius_tip)
    return (ctr_tip, (0.0, 0.0, 0.0), radius_tip, cyl_len)


def is_chain_cantilevered(delta_xyz: tuple[float, float, float] | None) -> bool:
    """判断发链首段在组件空间中是否呈水平/上拱悬臂（如高马尾后拱），而非自然竖直下垂（纯 Python，离线可用）。"""
    if delta_xyz is None:
        return True
    dx, dy, dz = (float(v) for v in delta_xyz)
    horiz = (dx * dx + dy * dy) ** 0.5
    if dz >= -1e-4:
        return True
    return horiz > 0.65 * abs(dz)


def compute_chain_joint_limits(
    joint_idx: int,
    num_joints: int,
    *,
    cantilevered: bool | None = None,
) -> tuple[float, float, float]:
    """按链节深度生成「根紧梢松」的渐进角限位 `(swing1, swing2, twist)`（纯 Python，离线可用）。

    - 悬臂发链（高马尾等）：首模拟节收紧至 ~9°（稳住上拱防折膝），越靠近发梢逐节放宽至 ~26°；
    - 竖直下垂发链（胸前长发、直垂长发等）：首模拟节放宽至 ~16°（让上半段紧接锁骨/头皮即可顺畅摆动），
      逐节过渡到 ~28°；
    - 单节短链（如 2 骨前刘海）：保留 20°/10°/4° 灵动摆幅。
    """
    if num_joints <= 1:
        return (20.0, 10.0, 4.0)
    u = max(0.0, min(1.0, float(joint_idx) / float(num_joints - 1)))
    if cantilevered is False:
        swing1 = round(16.0 + 12.0 * u, 1)
        swing2 = round(10.0 + 6.0 * u, 1)
        twist = round(4.0 + 3.0 * u, 1)
        return (swing1, swing2, twist)
    swing1 = round(9.0 + 17.0 * u, 1)
    swing2 = round(6.0 + 6.0 * u, 1)
    twist = round(3.0 + 2.0 * u, 1)
    return (swing1, swing2, twist)


def compute_chain_angular_drive(
    joint_idx: int,
    num_joints: int,
    *,
    cantilevered: bool | None = None,
) -> tuple[float, float]:
    """按发链类型与悬臂剩余节数推导 SLERP 角度弹性驱动 `(position_strength, velocity_strength)`（纯 Python，离线可用）。

    - 长悬臂发链（`cantilevered=True` 且 `num_joints >= 3`，如高马尾 `pt_1..pt_tip`）：根部需承托整束拱起弧度，
      回复刚度按 `18 × remaining^1.35` 递增，既在 100% 重力下撑起饱满弧度，又在跑动时保持发尾弹跳；
    - 竖直下垂长链（`cantilevered=False`）与短垂挂发链（`num_joints <= 2`）：重力本身已使其自然下垂，
      使用轻盈回弹（`5 × remaining`），避免上半段发僵、保留从发根到发尾的柔和流动感。
    """
    remaining = max(1, int(num_joints) - max(0, int(joint_idx)))
    use_strong = (int(num_joints) >= 3) if cantilevered is None else (bool(cantilevered) and int(num_joints) >= 3)
    if use_strong:
        pos_strength = round(18.0 * (float(remaining) ** 1.35), 1)
        vel_strength = round(max(1.0, 0.14 * pos_strength), 2)
    else:
        pos_strength = round(5.0 * float(remaining), 1)
        vel_strength = round(max(0.5, 0.12 * pos_strength), 2)
    return (pos_strength, vel_strength)


def discover_dynamic_chains(bone_parents: dict[str, str | None]) -> tuple[tuple[str, ...], ...]:
    """从 `骨名 -> 父骨名` 映射自动推导 `root` 下的多节发束链（纯 Python，离线可用）。"""
    lower_to_name = {str(k).lower(): str(k) for k in bone_parents}
    root_name = lower_to_name.get('root')
    if root_name is None:
        return ()
    children: dict[str, list[str]] = {str(k): [] for k in bone_parents}
    for bone, parent in bone_parents.items():
        if parent is not None and str(parent) in children:
            children[str(parent)].append(str(bone))

    chains: list[tuple[str, ...]] = []
    for top in children.get(root_name, ()):
        if not children.get(top):
            continue
        # Walk each linear strand (DFS if a branch forks)
        stack: list[list[str]] = [[top]]
        while stack:
            path = stack.pop()
            kids = children.get(path[-1], ())
            if not kids:
                if len(path) >= 2:
                    chains.append(tuple(path))
            else:
                for kid in reversed(kids):
                    stack.append(path + [kid])
    return tuple(chains)


def _pa_has_constraints(pa) -> bool:
    if pa is None:
        return False
    mp = getattr(unreal, 'mineprep', None) if unreal is not None else None
    if mp is not None and hasattr(mp, 'inspect_physics_asset'):
        try:
            res = mp.inspect_physics_asset(pa)
            info = res[0] if isinstance(res, tuple) else res
            return len(info.bodies) > 0 and len(info.joints) > 0
        except Exception:
            pass
    if hasattr(pa, 'get_constraints'):
        for args in ((True,), (False,), ()):
            try:
                return len(pa.get_constraints(*args)) > 0
            except TypeError:
                continue
            except Exception:
                break
    return False


def compute_pa_input_digest(
    source_hash: str,
    chains: tuple[tuple[str, ...], ...] | list,
    *,
    version: str = WARDROBE_PA_VERSION,
) -> str:
    """计算装扮物理资产的输入摘要（版本 + 源 GLB 内容摘要 + 实际发链配置，纯 Python 离线可用）。"""
    payload = {
        'v': str(version or ''),
        'src': str(source_hash or '').strip(),
        'chains': [[str(b) for b in chain] for chain in (chains or ())],
    }
    raw = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def should_reuse_wardrobe_pa(
    *,
    existing_ver: str,
    existing_input_hash: str,
    expected_input_hash: str,
    has_constraints: bool,
    rebuild: bool,
) -> bool:
    """仅当版本、输入摘要（源 GLB 与发链配置）完全匹配且存在有效约束时复用既有 PA（纯 Python 离线可用）。"""
    if rebuild or not has_constraints:
        return False
    return (
        str(existing_ver or '').strip() == WARDROBE_PA_VERSION
        and bool(existing_input_hash)
        and str(existing_input_hash).strip() == str(expected_input_hash).strip()
    )


def ensure_wardrobe_physics_asset(mesh, entry=None, *, rebuild: bool = False, source_hash: str = ''):
    """为含动态发链的装扮 SkeletalMesh 自动构建无自碰撞胶囊体基础 PhysicsAsset。

    设计要点：
    - 每条发链首骨设 `KINEMATIC` 且关闭碰撞（锚定头皮，避免与头部碰撞箱初始穿插）；
    - 发链其余子骨设 `SIMULATED` 且启用碰撞，使用贴合骨骼主轴的 `KSphylElem` 胶囊体；
    - 禁用全部发束刚体两两之间的碰撞（零自碰撞），仅与角色辅助碰撞箱和场景发生碰撞；
    - 通过 `WARDROBE_PA_VERSION` + `WARDROBE_PA_INPUT_HASH_TAG`（源 GLB 摘要 + 实际发链）精确判定复用。
    """
    if unreal is None or mesh is None:
        return None
    mp = getattr(unreal, 'mineprep', None)
    if mp is None or not hasattr(mp, 'build_box_physics_asset') or not hasattr(mp, 'get_bone_local_bounds'):
        return None

    lib = unreal.EditorAssetLibrary
    existing_pa = None
    try:
        existing_pa = mesh.get_editor_property('physics_asset')
    except Exception:
        existing_pa = None

    resolved_src_hash = str(source_hash or lib.get_metadata_tag(mesh, WARDROBE_META_SOURCE_HASH) or '').strip()
    declared_chains = tuple(getattr(entry, 'dynamic_chains', ()) or ()) if entry is not None else ()

    if existing_pa is not None and not rebuild and declared_chains:
        ver = str(lib.get_metadata_tag(existing_pa, WARDROBE_PA_VERSION_TAG) or '').strip()
        ex_input = str(lib.get_metadata_tag(existing_pa, WARDROBE_PA_INPUT_HASH_TAG) or '').strip()
        expected_input = compute_pa_input_digest(resolved_src_hash, declared_chains)
        if should_reuse_wardrobe_pa(
            existing_ver=ver,
            existing_input_hash=ex_input,
            expected_input_hash=expected_input,
            has_constraints=_pa_has_constraints(existing_pa),
            rebuild=False,
        ):
            return existing_pa

    res = mp.get_bone_local_bounds(mesh, 0, True)
    bounds, bnd_err = res if isinstance(res, tuple) else (res, '')
    if not bounds:
        if bnd_err:
            _warn(f'无法读取装扮骨骼包围盒（{mesh.get_name()}）：{bnd_err}')
        return existing_pa

    bnd_map = {str(b.bone_name): b for b in bounds}
    bone_parents = {
        str(b.bone_name): (None if (not str(b.parent_bone_name) or str(b.parent_bone_name) == 'None') else str(b.parent_bone_name))
        for b in bounds
    }
    children_map: dict[str, list] = {}
    for b in bounds:
        p = bone_parents.get(str(b.bone_name))
        if p:
            children_map.setdefault(p, []).append(b)

    chains = declared_chains or discover_dynamic_chains(bone_parents)
    if not chains:
        return existing_pa

    expected_input_hash = compute_pa_input_digest(resolved_src_hash, chains)
    if existing_pa is not None and not rebuild and not declared_chains:
        ver = str(lib.get_metadata_tag(existing_pa, WARDROBE_PA_VERSION_TAG) or '').strip()
        ex_input = str(lib.get_metadata_tag(existing_pa, WARDROBE_PA_INPUT_HASH_TAG) or '').strip()
        if should_reuse_wardrobe_pa(
            existing_ver=ver,
            existing_input_hash=ex_input,
            expected_input_hash=expected_input_hash,
            has_constraints=_pa_has_constraints(existing_pa),
            rebuild=False,
        ):
            return existing_pa

    boxes = []
    joints = []
    body_names: list[str] = []
    seen_bodies: set[str] = set()
    capsule_specs: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], float, float]] = {}
    joint_drives: dict[tuple[str, str], tuple[float, float]] = {}

    def _add_body(
        bn_str: str,
        ctr,
        rot_pyr,
        radius: float,
        cyl_len: float,
        *,
        kinematic: bool,
        consider_bounds: bool = True,
        angular_damping: float = 6.0,
    ) -> None:
        if bn_str in seen_bodies:
            return
        seen_bodies.add(bn_str)
        capsule_specs[bn_str] = (ctr, rot_pyr, radius, cyl_len)
        pb = unreal.MineprepPhysicsBox()
        pb.set_editor_property('bone_name', bn_str)
        pb.set_editor_property('center', unreal.Vector(*ctr))
        pb.set_editor_property('rotation', unreal.Rotator(pitch=rot_pyr[0], yaw=rot_pyr[1], roll=rot_pyr[2]))
        pb.set_editor_property('size', unreal.Vector(2.0 * radius, 2.0 * radius, cyl_len + 2.0 * radius))
        pb.set_editor_property(
            'physics_mode',
            unreal.MineprepBodyPhysicsMode.KINEMATIC if kinematic else unreal.MineprepBodyPhysicsMode.SIMULATED,
        )
        pb.set_editor_property('collision_enabled', not kinematic)
        pb.set_editor_property('consider_for_bounds', consider_bounds)
        pb.set_editor_property('mass_override_kg', 0.05)
        pb.set_editor_property('linear_damping', 2.5)
        pb.set_editor_property('angular_damping', float(angular_damping))
        boxes.append(pb)
        body_names.append(bn_str)

    def _add_joint(
        child_bn: str,
        parent_bn: str,
        *,
        joint_idx: int = 0,
        num_joints: int = 1,
        cantilevered: bool | None = None,
    ) -> None:
        s1, s2, tw = compute_chain_joint_limits(joint_idx, num_joints, cantilevered=cantilevered)
        pj = unreal.MineprepPhysicsJoint()
        pj.set_editor_property('child_bone', child_bn)
        pj.set_editor_property('parent_bone', parent_bn)
        pj.set_editor_property('swing1_motion', unreal.MineprepAngularMotion.LIMITED)
        pj.set_editor_property('swing1_limit_degrees', s1)
        pj.set_editor_property('swing2_motion', unreal.MineprepAngularMotion.LIMITED)
        pj.set_editor_property('swing2_limit_degrees', s2)
        pj.set_editor_property('twist_motion', unreal.MineprepAngularMotion.LIMITED)
        pj.set_editor_property('twist_limit_degrees', tw)
        pj.set_editor_property('disable_collision', True)
        pj.set_editor_property('enable_projection', True)
        joints.append(pj)
        joint_drives[(parent_bn, child_bn)] = compute_chain_angular_drive(
            joint_idx, num_joints, cantilevered=cantilevered,
        )

    root_key = next((k for k in bnd_map if k.lower() == 'root'), None)

    for chain in chains:
        if len(chain) < 2:
            continue

        # 判断末梢叶骨是否仅为发尾标记骨（无前向延伸网格）：若是则不生成超出模型的悬空胶囊体！
        last_bn = str(chain[-1])
        last_b = bnd_map.get(last_bn)
        last_lmin = (float(last_b.local_min.x), float(last_b.local_min.y), float(last_b.local_min.z)) if (last_b and last_b.has_bounds) else None
        last_lmax = (float(last_b.local_max.x), float(last_b.local_max.y), float(last_b.local_max.z)) if (last_b and last_b.has_bounds) else None
        include_leaf = leaf_bone_has_forward_mesh(last_lmin, last_lmax)
        active_chain = list(chain) if include_leaf else list(chain[:-1])

        # 2 节短链去掉末端标记骨后仅剩 1 根活跃发骨：改用 `root` 作为共享 Kinematic 锚点，
        # 让该发骨从自身枢轴起模拟，胶囊体严格包裹 `[b_1 -> b_tip]` 内部而不探出模型之外！
        anchor_on_root = (len(active_chain) == 1 and root_key is not None)
        if anchor_on_root:
            _add_body(root_key, (0.0, 0.0, 25.0), (0.0, 0.0, 0.0), 1.0, 1.0, kinematic=True, consider_bounds=False)

        num_sim_joints = 1 if anchor_on_root else max(1, len(active_chain) - 1)
        # Check component-space direction of the chain's root segment (`chain[0] -> chain[1]`):
        # cantilevered arches (e.g. high ponytail) keep strong arch support, whereas vertically
        # hanging strands (`hair_front`, `hair_long_2`, back curtains) stay light and fluid.
        chain_cantilevered = True
        if len(chain) >= 2 and str(chain[0]) in bnd_map and str(chain[1]) in bnd_map:
            try:
                xf0 = bnd_map[str(chain[0])].local_transform
                xf1 = bnd_map[str(chain[1])].local_transform
                p0 = xf0.translation
                p1 = xf0.transform_location(xf1.translation)
                chain_cantilevered = is_chain_cantilevered((
                    float(p1.x - p0.x),
                    float(p1.y - p0.y),
                    float(p1.z - p0.z),
                ))
            except Exception:
                chain_cantilevered = True
        prev_seg_len = 8.0
        for idx, bn in enumerate(active_chain):
            bn_str = str(bn)
            b = bnd_map.get(bn_str)
            if b is None:
                continue
            is_kinematic = (idx == 0) and (not anchor_on_root)
            j_idx = 0 if anchor_on_root else max(0, idx - 1)
            u_depth = (float(j_idx) / float(num_sim_joints - 1)) if num_sim_joints > 1 else 0.5
            ang_damp = 8.5 - 4.0 * u_depth
            ch_off = None
            orig_idx = idx
            if orig_idx + 1 < len(chain) and str(chain[orig_idx + 1]) in bnd_map:
                t = bnd_map[str(chain[orig_idx + 1])].local_transform.translation
                ch_off = (float(t.x), float(t.y), float(t.z))
                prev_seg_len = max(abs(ch_off[0]), abs(ch_off[1]), abs(ch_off[2]), 4.0)
            else:
                ch_list = children_map.get(bn_str, ())
                if ch_list:
                    t = ch_list[0].local_transform.translation
                    ch_off = (float(t.x), float(t.y), float(t.z))
                    prev_seg_len = max(abs(ch_off[0]), abs(ch_off[1]), abs(ch_off[2]), 4.0)
            lmin = (float(b.local_min.x), float(b.local_min.y), float(b.local_min.z)) if b.has_bounds else None
            lmax = (float(b.local_max.x), float(b.local_max.y), float(b.local_max.z)) if b.has_bounds else None
            # 当该骨是活跃链末节且其末梢 `*_tip` 标记骨已被省略时，合并末梢叶骨的截面跨度，
            # 让诸如 2 节前刘海（`front_l_1` 等）能按完整横向宽度生成水平胶囊体，而非退化为单根竖柱。
            if (not include_leaf) and idx == len(active_chain) - 1 and orig_idx + 1 < len(chain):
                tip_b = bnd_map.get(str(chain[orig_idx + 1]))
                if tip_b is not None and tip_b.has_bounds:
                    tx, ty, tz = ch_off if ch_off is not None else (0.0, 0.0, 0.0)
                    tmin = (float(tip_b.local_min.x) + tx, float(tip_b.local_min.y) + ty, float(tip_b.local_min.z) + tz)
                    tmax = (float(tip_b.local_max.x) + tx, float(tip_b.local_max.y) + ty, float(tip_b.local_max.z) + tz)
                    if lmin is None or lmax is None:
                        lmin, lmax = tmin, tmax
                    else:
                        lmin = (min(lmin[0], tmin[0]), min(lmin[1], tmin[1]), min(lmin[2], tmin[2]))
                        lmax = (max(lmax[0], tmax[0]), max(lmax[1], tmax[1]), max(lmax[2], tmax[2]))
            ctr, rot_pyr, radius, cyl_len = compute_bone_capsule_spec(
                lmin, lmax, ch_off, parent_seg_len=prev_seg_len
            )
            _add_body(
                bn_str, ctr, rot_pyr, radius, cyl_len,
                kinematic=is_kinematic, consider_bounds=True, angular_damping=ang_damp,
            )

            if anchor_on_root and idx == 0:
                _add_joint(bn_str, root_key, joint_idx=0, num_joints=1, cantilevered=chain_cantilevered)
            elif idx > 0 and str(active_chain[idx - 1]) in seen_bodies:
                _add_joint(
                    bn_str,
                    str(active_chain[idx - 1]),
                    joint_idx=j_idx,
                    num_joints=num_sim_joints,
                    cantilevered=chain_cantilevered,
                )

    if not boxes or not joints:
        return existing_pa

    # Disable collision between ALL pairs of hair bodies (zero self-collision).
    disabled_pairs = []
    n_bodies = len(body_names)
    for i in range(n_bodies):
        ba = body_names[i]
        for j in range(i + 1, n_bodies):
            pair = unreal.MineprepDisabledBodyPair()
            pair.set_editor_property('body_a', ba)
            pair.set_editor_property('body_b', body_names[j])
            disabled_pairs.append(pair)

    pkg_path = mesh.get_outer().get_name()
    folder, mesh_name = pkg_path.rsplit('/', 1)
    pa_base = mesh_name[4:] if mesh_name.startswith('SKM_') else mesh_name
    pa_path = f'{folder}/PA_{pa_base}'

    build_res = mp.build_box_physics_asset(mesh, pa_path, boxes, joints, disabled_pairs, True)
    pa, build_err = build_res if isinstance(build_res, tuple) else (build_res, '')
    if pa is None:
        _warn(f'构建装扮胶囊体物理资产失败（{pa_path}）：{build_err}')
        return existing_pa

    # Replace placeholder box shapes with smooth KSphylElem capsules.
    for obj in unreal.ObjectIterator():
        if obj.get_outer() == pa and obj.get_class().get_name() == 'SkeletalBodySetup':
            bn_str = str(obj.get_editor_property('bone_name'))
            spec = capsule_specs.get(bn_str)
            if spec is None:
                continue
            ctr, rot_pyr, radius, cyl_len = spec
            sp = unreal.KSphylElem()
            sp.set_editor_property('center', unreal.Vector(*ctr))
            sp.set_editor_property('rotation', unreal.Rotator(pitch=rot_pyr[0], yaw=rot_pyr[1], roll=rot_pyr[2]))
            sp.set_editor_property('radius', float(radius))
            sp.set_editor_property('length', float(cyl_len))
            agg = obj.get_editor_property('agg_geom')
            agg.set_editor_property('box_elems', [])
            agg.set_editor_property('sphyl_elems', [sp])
            obj.set_editor_property('agg_geom', agg)

    # Enable graded SLERP angular orientation + velocity drive on all hair joints so arched hairstyles
    # (like high ponytails) keep their plump volume under gravity while staying bouncy on impact.
    # Only write completion tags when SLERP drive configuration succeeds so partial PAs are never cached as up-to-date.
    drive_ok = True
    cibl = getattr(unreal, 'ConstraintInstanceBlueprintLibrary', None)
    if cibl is not None and hasattr(pa, 'get_constraints'):
        try:
            for acc in pa.get_constraints(True):
                acc, b1, b2 = cibl.get_attached_body_names(acc)
                drv = joint_drives.get((str(b1), str(b2))) or joint_drives.get((str(b2), str(b1)))
                if drv is None:
                    drv = compute_chain_angular_drive(0, 1)
                pos_str, vel_str = drv
                acc = cibl.set_angular_drive_mode(acc, unreal.AngularDriveMode.SLERP)
                acc = cibl.set_orientation_drive_slerp(acc, True)
                acc = cibl.set_angular_velocity_drive_slerp(acc, True)
                cibl.set_angular_drive_params(acc, float(pos_str), float(vel_str), 0.0)
        except Exception as exc:
            drive_ok = False
            _warn(f'配置装扮物理资产 SLERP 弹簧驱动失败（{pa_path}）：{exc}')
    else:
        drive_ok = False
        _warn(f'当前环境缺少 ConstraintInstanceBlueprintLibrary，未能配置 SLERP 弹簧驱动（{pa_path}）')

    if drive_ok:
        lib.set_metadata_tag(pa, WARDROBE_PA_VERSION_TAG, WARDROBE_PA_VERSION)
        lib.set_metadata_tag(pa, WARDROBE_PA_INPUT_HASH_TAG, expected_input_hash)
    else:
        lib.remove_metadata_tag(pa, WARDROBE_PA_VERSION_TAG)
        lib.remove_metadata_tag(pa, WARDROBE_PA_INPUT_HASH_TAG)
    lib.save_loaded_asset(pa)

    mesh.modify()
    mesh.set_editor_property('physics_asset', pa)
    lib.save_loaded_asset(mesh)
    return pa


def has_valid_physics_asset(comp) -> bool:
    """检查装扮组件或网格是否配置了包含有效约束/刚体链的 PhysicsAsset。"""
    if unreal is None or comp is None:
        return False
    pa = None
    try:
        pa = comp.get_editor_property('physics_asset_override')
    except Exception:
        pa = None
    if pa is None:
        mesh = comp.get_skeletal_mesh_asset()
        if mesh is not None:
            try:
                pa = mesh.get_editor_property('physics_asset')
            except Exception:
                pa = None
    return _pa_has_constraints(pa)


def has_dynamic_chains(comp, entry=None) -> bool:
    """判断装扮是否具备可供 ControlRigDynamics 驱动的多节发链（`root` 下至少有 1 个含子骨的分支）。"""
    if entry is not None and getattr(entry, 'dynamic_chains', ()):
        return True
    if unreal is None or comp is None:
        return False
    num = comp.get_num_bones()
    if num < 3:
        return False
    root_idx = -1
    for i in range(num):
        if str(comp.get_bone_name(i)).lower() == 'root':
            root_idx = i
            break
    if root_idx < 0:
        return False
    direct_under_root = set()
    parents = {}
    for i in range(num):
        bn = comp.get_bone_name(i)
        pn = comp.get_parent_bone(bn)
        p_str = str(pn) if pn and str(pn) != 'None' else ''
        parents[str(bn).lower()] = p_str.lower()
        if p_str.lower() == 'root':
            direct_under_root.add(str(bn).lower())
    return any(p in direct_under_root for p in parents.values())


def supported_physics_modes(comp, entry=None) -> tuple[str, ...]:
    """返回当前装扮组件实际可用的物理模式元组。"""
    modes = ['static']
    if comp is not None and has_control_rig_dynamics() and has_dynamic_chains(comp, entry):
        modes.append('dynamics')
    if comp is not None and has_valid_physics_asset(comp):
        modes.append('collision')
    return tuple(modes)


def apply_physics_mode(actor, comp, mode: str, *, entry=None, aux_collision: bool | None = None) -> str:
    """互斥切换装扮组件的物理驱动模式：'static' | 'dynamics' | 'collision'，返回实际生效的模式。"""
    if unreal is None or comp is None:
        return 'static'
    mode = str(mode or 'static').strip().lower()
    if mode not in VALID_PHYSICS_MODES:
        mode = 'static'

    mesh = comp.get_skeletal_mesh_asset()
    comp.modify()

    if mode == 'dynamics':
        if has_control_rig_dynamics() and mesh is not None and has_dynamic_chains(comp, entry):
            abp = ensure_hair_dynamics_abp()
            abp_cls = abp.generated_class()
            comp.set_simulate_physics(False)
            if hasattr(comp, 'set_physics_blend_weight'):
                comp.set_physics_blend_weight(0.0)
            comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
            # 直接设置可序列化的 Animation Blueprint 模式与动画类（在编辑器、PIE、Sequencer 与 MRQ 渲染中均稳定生效）
            comp.set_animation_mode(unreal.AnimationMode.ANIMATION_BLUEPRINT)
            comp.set_anim_instance_class(abp_cls)
            if hasattr(comp, 'set_update_animation_in_editor'):
                comp.set_update_animation_in_editor(True)
            return 'dynamics'
        else:
            _warn('当前装扮不支持轻量飘动或 ControlRigDynamics 未就绪，已回退为静态模式')
            mode = 'static'

    if mode == 'collision':
        if not has_valid_physics_asset(comp):
            _warn('当前装扮缺少有效的 PhysicsAsset 刚体链，无法启用物理碰撞，已回退为静态模式')
            mode = 'static'
        else:
            # 清除轻量飘动动画类，避免与 PhysicsAsset Chaos 模拟抢控制权
            comp.set_anim_instance_class(None)
            try:
                comp.set_editor_property(
                    'physics_transform_update_mode',
                    unreal.PhysicsTransformUpdateMode.COMPONENT_TRANSFORM_IS_KINEMATIC,
                )
            except Exception:
                pass
            comp.set_collision_enabled(unreal.CollisionEnabled.QUERY_AND_PHYSICS)
            comp.set_collision_object_type(unreal.CollisionChannel.ECC_PHYSICS_BODY)
            comp.set_collision_response_to_all_channels(unreal.CollisionResponseType.ECR_IGNORE)
            block = unreal.CollisionResponseType.ECR_BLOCK
            for ch_name in _COLLISION_BLOCK_CHANNELS:
                ch = getattr(unreal.CollisionChannel, ch_name, None)
                if ch is not None:
                    comp.set_collision_response_to_channel(ch, block)
            # 恢复物理资产逐刚体配置（Kinematic 根骨锁定头皮、Simulated 子骨参与 Chaos 碰撞模拟）
            comp.set_simulate_physics(False)
            if hasattr(comp, 'reset_all_bodies_simulate_physics'):
                comp.reset_all_bodies_simulate_physics()
            if hasattr(comp, 'set_physics_blend_weight'):
                comp.set_physics_blend_weight(1.0)
            if aux_collision is not None:
                _set_parent_aux_collision(actor, aux_collision)
            return 'collision'

    # mode == 'static'
    comp.set_simulate_physics(False)
    if hasattr(comp, 'set_physics_blend_weight'):
        comp.set_physics_blend_weight(0.0)
    comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    comp.set_anim_instance_class(None)
    return 'static'
