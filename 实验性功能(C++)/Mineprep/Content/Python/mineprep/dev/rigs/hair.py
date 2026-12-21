from __future__ import annotations

import unreal

from ...mob.rig_spec import (
    HAIR_DYNAMICS_ABP_PATH,
    HAIR_DYNAMICS_CR_PATH,
    HAIR_DYNAMICS_VERSION,
    HAIR_DYNAMICS_VERSION_TAG,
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
    from .physics import PhysicsGraph

    controller = asset.get_controller()
    nodes = list(asset.get_default_model().get_nodes())
    if nodes:
        controller.remove_nodes(nodes, setup_undo_redo=False)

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
    from .graph import _find_animgraph_node_entry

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
