"""UE 5.8 skeleton-agnostic half-angle miter bend solver (`CR_MineprepBendSolver` & `ABP_MineprepBendSolver`)."""
from __future__ import annotations

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from .bend import (
    BEND_FACE3D_POST_ABP_PATH,
    BEND_META_MODE,
    BEND_POST_ABP_PATH,
    BEND_SOLVER_CR_PATH,
    BEND_SOLVER_VERSION,
    BEND_SOLVER_VERSION_TAG,
    MAX_SHARP_BEND_DEG,
    MITER_BONE_PAIRS,
    normalize_bend_mode,
)

# Canonical Imported bone hierarchy so UE's SetBoneInitialTransformsFromRefSkeleton & FAnimNode_ControlRig
# automatically sync rest offsets and live local rotations across any biped or quadruped skeleton.
_SOLVER_BONE_TREE: tuple[tuple[str, str | None], ...] = (
    ('root', None),
    ('pelvis', 'root'),
    ('body', 'pelvis'),
    ('upper_body', 'body'),
    ('left_arm', 'upper_body'),
    ('left_forearm', 'left_arm'),
    ('left_hand', 'left_forearm'),
    ('left_arm_miter', 'left_arm'),
    ('right_arm', 'upper_body'),
    ('right_forearm', 'right_arm'),
    ('right_hand', 'right_forearm'),
    ('right_arm_miter', 'right_arm'),
    ('left_leg', 'pelvis'),
    ('left_shin', 'left_leg'),
    ('left_foot', 'left_shin'),
    ('left_leg_miter', 'left_leg'),
    ('right_leg', 'pelvis'),
    ('right_shin', 'right_leg'),
    ('right_foot', 'right_shin'),
    ('right_leg_miter', 'right_leg'),
    ('left_front_leg', 'body'),
    ('left_front_shin', 'left_front_leg'),
    ('left_front_foot', 'left_front_shin'),
    ('left_front_leg_miter', 'left_front_leg'),
    ('right_front_leg', 'body'),
    ('right_front_shin', 'right_front_leg'),
    ('right_front_foot', 'right_front_shin'),
    ('right_front_leg_miter', 'right_front_leg'),
    ('left_hind_leg', 'pelvis'),
    ('left_hind_shin', 'left_hind_leg'),
    ('left_hind_foot', 'left_hind_shin'),
    ('left_hind_leg_miter', 'left_hind_leg'),
    ('right_hind_leg', 'pelvis'),
    ('right_hind_shin', 'right_hind_leg'),
    ('right_hind_foot', 'right_hind_shin'),
    ('right_hind_leg_miter', 'right_hind_leg'),
)


def _warn_bend(msg: str) -> None:
    try:
        import mineprep
        mineprep.warn(msg)
    except Exception:
        if unreal is not None:
            unreal.log_warning(msg)


def _key_str(bone_name: str) -> str:
    return f'(Type=Bone,Name="{bone_name}")'


def ensure_bend_solver_rig(destination: str = BEND_SOLVER_CR_PATH, *, rebuild: bool = False):
    """Ensure shared skeleton-agnostic `CR_MineprepBendSolver` exists to drive `*_miter` sharp-bend bones."""
    if unreal is None:
        raise RuntimeError('ensure_bend_solver_rig requires Unreal Editor')
    lib = unreal.EditorAssetLibrary
    if lib.does_asset_exist(destination) and not rebuild:
        loaded = unreal.load_asset(destination)
        if isinstance(loaded, unreal.ControlRigBlueprint):
            actual = str(lib.get_metadata_tag(loaded, BEND_SOLVER_VERSION_TAG) or '').strip()
            if actual != BEND_SOLVER_VERSION:
                _warn_bend(
                    f'硬弯关节解算绑定 {destination} 版本为 {actual or "未标记"}（当前推荐版本 v{BEND_SOLVER_VERSION}）。'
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
        raise RuntimeError('无法创建硬弯关节解算 ControlRig: ' + destination)

    aes = unreal.get_editor_subsystem(unreal.AssetEditorSubsystem)
    aes.close_all_editors_for_asset(cr_bp)

    cr_bp.set_auto_vm_recompile(False)
    try:
        hc = cr_bp.get_hierarchy_controller()
        for elem in list(cr_bp.get_hierarchy().get_all_keys(True)):
            hc.remove_element(elem, setup_undo=False)

        keys: dict[str, object] = {}
        for bname, pname in _SOLVER_BONE_TREE:
            parent_key = keys[pname] if pname else unreal.RigElementKey()
            keys[bname] = hc.add_bone(
                bname, parent_key, unreal.Transform(),
                transform_in_global=False, bone_type=unreal.RigBoneType.IMPORTED, setup_undo=False,
            )

        ctrl = cr_bp.get_controller()
        existing_nodes = list(cr_bp.get_default_model().get_nodes())
        if existing_nodes:
            ctrl.remove_nodes(existing_nodes, setup_undo_redo=False)

        v2 = unreal.Vector2D

        def unit(path: str, x: float, y: float, name: str):
            return ctrl.add_unit_node_from_struct_path(path, 'Execute', v2(x, y), name, setup_undo_redo=False)

        def pin(node, pname: str, val: str) -> None:
            ctrl.set_pin_default_value(f'{node.get_name()}.{pname}', val, True, setup_undo_redo=False)

        def link(src, sp: str, dst, dp: str) -> None:
            ctrl.add_link(f'{src.get_name()}.{sp}', f'{dst.get_name()}.{dp}', setup_undo_redo=False)

        begin = unit('/Script/ControlRig.RigUnit_BeginExecution', 0.0, 0.0, 'BeginExecution')
        prev_exec = begin
        prev_pin = 'ExecuteContext'

        id_quat = '(X=0.0,Y=0.0,Z=0.0,W=1.0)'
        z_axis = '(X=0.0,Y=0.0,Z=1.0)'

        import math
        max_bend_rad = f'{math.radians(MAX_SHARP_BEND_DEG):.7f}'

        for idx, (_, child_bone, miter_bone) in enumerate(MITER_BONE_PAIRS):
            y0 = idx * 460.0
            tag = miter_bone

            # 1) Read driven child live LocalSpace transform (translation gives exact live joint pivot for any skeleton!)
            get_c = unit('/Script/ControlRig.RigUnit_GetTransform', -1420.0, y0, f'GetChild_{tag}')
            pin(get_c, 'Item', _key_str(child_bone))
            pin(get_c, 'Space', 'LocalSpace')
            pin(get_c, 'bInitial', 'False')

            # 2) Swing-Twist decomposition around vertical Z axis (separates pure bend from axial twist)
            st = unit('/Script/RigVM.RigVMFunction_MathQuaternionSwingTwist', -1160.0, y0, f'SwingTwist_{tag}')
            link(get_c, 'Transform.Rotation', st, 'Input')
            pin(st, 'TwistAxis', z_axis)

            # 2b) Clamp sharp bend swing angle to MAX_SHARP_BEND_DEG (90 deg) so over-bent IK/FK poses
            #     cannot fold the rigid lower limb through the upper limb or explode the miter wedge.
            #     Using `Slerp(Identity, Swing, clamp(ang, 0, max_rad) / max(ang, 1e-6))` preserves exact
            #     swing plane and is singularity-free at angle == 0.
            aa = unit('/Script/RigVM.RigVMFunction_MathQuaternionToAxisAndAngle', -920.0, y0 + 210.0, f'AxisAngle_{tag}')
            link(st, 'Swing', aa, 'Value')

            clamp_ang = unit('/Script/RigVM.RigVMFunction_MathFloatClamp', -700.0, y0 + 180.0, f'ClampAng_{tag}')
            link(aa, 'Angle', clamp_ang, 'Value')
            pin(clamp_ang, 'Minimum', '0.0')
            pin(clamp_ang, 'Maximum', max_bend_rad)

            safe_ang = unit('/Script/RigVM.RigVMFunction_MathFloatMax', -700.0, y0 + 275.0, f'SafeAng_{tag}')
            link(aa, 'Angle', safe_ang, 'A')
            pin(safe_ang, 'B', '0.000001')

            clamp_t = unit('/Script/RigVM.RigVMFunction_MathFloatDiv', -520.0, y0 + 225.0, f'ClampT_{tag}')
            link(clamp_ang, 'Result', clamp_t, 'A')
            link(safe_ang, 'Result', clamp_t, 'B')

            clamped_sw = unit('/Script/RigVM.RigVMFunction_MathQuaternionSlerp', -900.0, y0 - 40.0, f'ClampedSwing_{tag}')
            pin(clamped_sw, 'A', id_quat)
            link(st, 'Swing', clamped_sw, 'B')
            link(clamp_t, 'Result', clamped_sw, 'T')

            clamped_child_rot = unit('/Script/RigVM.RigVMFunction_MathQuaternionMul', -660.0, y0 - 150.0, f'ClampedChildRot_{tag}')
            link(clamped_sw, 'Result', clamped_child_rot, 'A')
            link(st, 'Twist', clamped_child_rot, 'B')

            # 3) Half-bend & half-twist rotation from the clamped swing: half_swing * half_twist
            hs = unit('/Script/RigVM.RigVMFunction_MathQuaternionSlerp', -660.0, y0 - 40.0, f'HalfSwing_{tag}')
            pin(hs, 'A', id_quat)
            link(clamped_sw, 'Result', hs, 'B')
            pin(hs, 'T', '0.5')

            ht = unit('/Script/RigVM.RigVMFunction_MathQuaternionSlerp', -660.0, y0 + 80.0, f'HalfTwist_{tag}')
            pin(ht, 'A', id_quat)
            link(st, 'Twist', ht, 'B')
            pin(ht, 'T', '0.5')

            m_rot = unit('/Script/RigVM.RigVMFunction_MathQuaternionMul', -400.0, y0, f'MiterRot_{tag}')
            link(hs, 'Result', m_rot, 'A')
            link(ht, 'Result', m_rot, 'B')

            # 4) Exact guard-ring-locked radial miter scale + perpendicular width tuck past 80 deg:
            #    alpha = 0.5 * clamped_theta (<= 45 deg), s = 1 / max(|cos(alpha)|, |sin(alpha)|) <= sqrt(2).
            ang_d = unit('/Script/RigVM.RigVMFunction_MathFloatToDouble', -360.0, y0 + 210.0, f'AngD_{tag}')
            link(clamp_ang, 'Result', ang_d, 'Value')

            half_a = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', -320.0, y0 + 210.0, f'HalfAng_{tag}')
            link(ang_d, 'Result', half_a, 'A')
            pin(half_a, 'B', '0.5')

            cos_a = unit('/Script/RigVM.RigVMFunction_MathDoubleCos', -160.0, y0 + 180.0, f'CosA_{tag}')
            link(half_a, 'Result', cos_a, 'Value')

            abs_c = unit('/Script/RigVM.RigVMFunction_MathDoubleAbs', 0.0, y0 + 180.0, f'AbsC_{tag}')
            link(cos_a, 'Result', abs_c, 'Value')

            sin_a = unit('/Script/RigVM.RigVMFunction_MathDoubleSin', -160.0, y0 + 245.0, f'SinA_{tag}')
            link(half_a, 'Result', sin_a, 'Value')

            abs_s = unit('/Script/RigVM.RigVMFunction_MathDoubleAbs', 0.0, y0 + 245.0, f'AbsS_{tag}')
            link(sin_a, 'Result', abs_s, 'Value')

            denom = unit('/Script/RigVM.RigVMFunction_MathDoubleMax', 140.0, y0 + 210.0, f'Denom_{tag}')
            link(abs_c, 'Result', denom, 'A')
            link(abs_s, 'Result', denom, 'B')

            sec = unit('/Script/RigVM.RigVMFunction_MathDoubleDiv', 280.0, y0 + 210.0, f'Sec_{tag}')
            pin(sec, 'A', '1.0')
            link(denom, 'Result', sec, 'B')

            sec2 = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 420.0, y0 + 210.0, f'Sec2_{tag}')
            link(sec, 'Result', sec2, 'A')
            link(sec, 'Result', sec2, 'B')

            t2_raw = unit('/Script/RigVM.RigVMFunction_MathDoubleSub', 560.0, y0 + 210.0, f'Tan2Raw_{tag}')
            link(sec2, 'Result', t2_raw, 'A')
            pin(t2_raw, 'B', '1.0')

            tan2 = unit('/Script/RigVM.RigVMFunction_MathDoubleMax', 700.0, y0 + 210.0, f'Tan2_{tag}')
            link(t2_raw, 'Result', tan2, 'A')
            pin(tan2, 'B', '0.0')

            # Width tuck amount: 0.0 for half_a <= 0.70 rad (theta <= 80.2 deg), ramps linearly to 0.04 at 0.85 rad (97.4 deg).
            tuck_num = unit('/Script/RigVM.RigVMFunction_MathDoubleSub', -160.0, y0 + 480.0, f'TuckNum_{tag}')
            link(half_a, 'Result', tuck_num, 'A')
            pin(tuck_num, 'B', '0.70')
            tuck_div = unit('/Script/RigVM.RigVMFunction_MathDoubleDiv', 0.0, y0 + 480.0, f'TuckDiv_{tag}')
            link(tuck_num, 'Result', tuck_div, 'A')
            pin(tuck_div, 'B', '0.15')
            tuck_t = unit('/Script/RigVM.RigVMFunction_MathDoubleClamp', 160.0, y0 + 480.0, f'TuckT_{tag}')
            link(tuck_div, 'Result', tuck_t, 'Value')
            pin(tuck_t, 'Minimum', '0.0')
            pin(tuck_t, 'Maximum', '1.0')
            tuck_amt = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 320.0, y0 + 480.0, f'TuckAmt_{tag}')
            link(tuck_t, 'Result', tuck_amt, 'A')
            pin(tuck_amt, 'B', '0.04')

            ay2 = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', -480.0, y0 + 310.0, f'AY2_{tag}')
            link(aa, 'Axis.Y', ay2, 'A')
            link(aa, 'Axis.Y', ay2, 'B')
            t2_y = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', -260.0, y0 + 310.0, f'Tan2Y_{tag}')
            link(ay2, 'Result', t2_y, 'A')
            link(tan2, 'Result', t2_y, 'B')
            add_x = unit('/Script/RigVM.RigVMFunction_MathDoubleAdd', -80.0, y0 + 310.0, f'AddX_{tag}')
            pin(add_x, 'A', '1.0')
            link(t2_y, 'Result', add_x, 'B')
            sc_x_raw = unit('/Script/RigVM.RigVMFunction_MathDoubleSqrt', 80.0, y0 + 310.0, f'ScXRaw_{tag}')
            link(add_x, 'Result', sc_x_raw, 'Value')

            ax2 = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', -480.0, y0 + 390.0, f'AX2_{tag}')
            link(aa, 'Axis.X', ax2, 'A')
            link(aa, 'Axis.X', ax2, 'B')
            t2_x = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', -260.0, y0 + 390.0, f'Tan2X_{tag}')
            link(ax2, 'Result', t2_x, 'A')
            link(tan2, 'Result', t2_x, 'B')
            add_y = unit('/Script/RigVM.RigVMFunction_MathDoubleAdd', -80.0, y0 + 390.0, f'AddY_{tag}')
            pin(add_y, 'A', '1.0')
            link(t2_x, 'Result', add_y, 'B')
            sc_y_raw = unit('/Script/RigVM.RigVMFunction_MathDoubleSqrt', 80.0, y0 + 390.0, f'ScYRaw_{tag}')
            link(add_y, 'Result', sc_y_raw, 'Value')

            # Apply perpendicular width tuck: sc_x *= (1 - ax2 * tuck_amt), sc_y *= (1 - ay2 * tuck_amt)
            tx_mul = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 260.0, y0 + 310.0, f'TuckXMul_{tag}')
            link(ax2, 'Result', tx_mul, 'A')
            link(tuck_amt, 'Result', tx_mul, 'B')
            tx_sub = unit('/Script/RigVM.RigVMFunction_MathDoubleSub', 420.0, y0 + 310.0, f'TuckXSub_{tag}')
            pin(tx_sub, 'A', '1.0')
            link(tx_mul, 'Result', tx_sub, 'B')
            sc_x = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 580.0, y0 + 310.0, f'ScX_{tag}')
            link(sc_x_raw, 'Result', sc_x, 'A')
            link(tx_sub, 'Result', sc_x, 'B')

            ty_mul = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 260.0, y0 + 390.0, f'TuckYMul_{tag}')
            link(ay2, 'Result', ty_mul, 'A')
            link(tuck_amt, 'Result', ty_mul, 'B')
            ty_sub = unit('/Script/RigVM.RigVMFunction_MathDoubleSub', 420.0, y0 + 390.0, f'TuckYSub_{tag}')
            pin(ty_sub, 'A', '1.0')
            link(ty_mul, 'Result', ty_sub, 'B')
            sc_y = unit('/Script/RigVM.RigVMFunction_MathDoubleMul', 580.0, y0 + 390.0, f'ScY_{tag}')
            link(sc_y_raw, 'Result', sc_y, 'A')
            link(ty_sub, 'Result', sc_y, 'B')

            # 5a) Write clamped child LocalSpace transform (propagating to hand/foot tip children)
            set_c = unit('/Script/ControlRig.RigUnit_SetTransform', 320.0 + idx * 540.0, -140.0, f'SetChild_{tag}')
            pin(set_c, 'Item', _key_str(child_bone))
            pin(set_c, 'Space', 'LocalSpace')
            pin(set_c, 'bInitial', 'False')
            pin(set_c, 'Weight', '1.0')
            pin(set_c, 'bPropagateToChildren', 'True')
            link(get_c, 'Transform.Translation', set_c, 'Value.Translation')
            link(clamped_child_rot, 'Result', set_c, 'Value.Rotation')
            link(get_c, 'Transform.Scale3D', set_c, 'Value.Scale3D')

            # 5b) Write miter leaf bone LocalSpace transform
            set_m = unit('/Script/ControlRig.RigUnit_SetTransform', 580.0 + idx * 540.0, 0.0, f'SetMiter_{tag}')
            pin(set_m, 'Item', _key_str(miter_bone))
            pin(set_m, 'Space', 'LocalSpace')
            pin(set_m, 'bInitial', 'False')
            pin(set_m, 'Weight', '1.0')
            pin(set_m, 'bPropagateToChildren', 'False')
            link(get_c, 'Transform.Translation', set_m, 'Value.Translation')
            link(m_rot, 'Result', set_m, 'Value.Rotation')
            link(sc_x, 'Result', set_m, 'Value.Scale3D.X')
            link(sc_y, 'Result', set_m, 'Value.Scale3D.Y')
            pin(set_m, 'Value.Scale3D.Z', '1.0')

            link(prev_exec, prev_pin, set_c, 'ExecutePin')
            link(set_c, 'ExecutePin', set_m, 'ExecutePin')
            prev_exec = set_m
            prev_pin = 'ExecutePin'
    finally:
        cr_bp.set_auto_vm_recompile(True)

    cr_bp.recompile_vm()
    lib.set_metadata_tag(cr_bp, BEND_SOLVER_VERSION_TAG, BEND_SOLVER_VERSION)
    if not lib.save_loaded_asset(cr_bp):
        raise RuntimeError('保存硬弯关节解算 ControlRig 失败: ' + destination)
    return cr_bp


def ensure_bend_post_process_abp(
    destination: str | None = None,
    *,
    with_face3d: bool = False,
    rebuild: bool = False,
):
    """Ensure shared skeleton-agnostic Template AnimBlueprint for `CR_MineprepBendSolver` (optionally chained with Face3D)."""
    if unreal is None:
        raise RuntimeError('ensure_bend_post_process_abp requires Unreal Editor')
    from mineprep.mob.face.solver import _find_animgraph_node_entry, ensure_face3d_solver_rig

    lib = unreal.EditorAssetLibrary
    dest = destination or (BEND_FACE3D_POST_ABP_PATH if with_face3d else BEND_POST_ABP_PATH)
    bend_cr = ensure_bend_solver_rig(BEND_SOLVER_CR_PATH, rebuild=rebuild)
    face_cr = ensure_face3d_solver_rig(rebuild=rebuild) if with_face3d else None

    if lib.does_asset_exist(dest) and not rebuild:
        loaded = unreal.load_asset(dest)
        if isinstance(loaded, unreal.AnimBlueprint):
            actual = str(lib.get_metadata_tag(loaded, BEND_SOLVER_VERSION_TAG) or '').strip()
            if actual != BEND_SOLVER_VERSION:
                _warn_bend(
                    f'硬弯后处理动画蓝图 {dest} 版本为 {actual or "未标记"}（当前推荐版本 v{BEND_SOLVER_VERSION}）。'
                    '未自动覆盖，如需更新请调用 rebuild=True。'
                )
            return loaded

    folder, asset_name = dest.rsplit('/', 1)
    lib.make_directory(folder)
    if lib.does_asset_exist(dest):
        abp = unreal.load_asset(dest)
    else:
        abf = unreal.AnimBlueprintFactory()
        abf.set_editor_property('template', True)
        abf.set_editor_property('parent_class', unreal.AnimInstance)
        abp = unreal.AssetToolsHelpers.get_asset_tools().create_asset(asset_name, folder, unreal.AnimBlueprint, abf)
    if not isinstance(abp, unreal.AnimBlueprint):
        raise RuntimeError('无法创建硬弯后处理模板动画蓝图: ' + dest)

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
        raise RuntimeError(f'无法定位 AnimGraph 节点名: in_pose={in_name!r}, control_rig={cr_name!r}')

    rig_chain = [face_cr, bend_cr] if face_cr is not None else [bend_cr]
    in_pose = ged.create_node_from_name(in_name, unreal.Vector2D(-280 * (len(rig_chain) + 1), 0), root_in)
    if not in_pose:
        raise RuntimeError(f'创建 {asset_name} Input Pose 节点失败')

    prev_out = unreal.BlueprintEditorLibrary.list_output_pins(in_pose)[0]
    for idx, cr_bp in enumerate(rig_chain):
        x_pos = -280 * (len(rig_chain) - idx)
        cr_node = ged.create_node_from_name(cr_name, unreal.Vector2D(x_pos, 0), root_in)
        if not cr_node:
            raise RuntimeError(f'创建 {asset_name} Control Rig 节点失败')
        cls_path = cr_bp.get_rig_vm_host_class().get_path_name()
        ns = cr_node.get_editor_property('node').copy()
        ns.import_text(
            f'(ControlRigAssetReference=(BlueprintRigClass="{cls_path}"),'
            f'DefaultControlRigAssetReference=(BlueprintRigClass="{cls_path}"),'
            f'bResetInputPoseToInitial=False,bTransferInputPose=True,bTransferInputCurves=True)'
        )
        cr_node.set_editor_property('node', ns)
        cr_ins = unreal.BlueprintEditorLibrary.list_input_pins(cr_node)
        cr_out = unreal.BlueprintEditorLibrary.list_output_pins(cr_node)[0]
        cr_src = next(p for p in cr_ins if str(unreal.BlueprintGraphPinLibrary.get_pin_name(p)) == 'Source')
        if not unreal.BlueprintGraphPinLibrary.try_create_connection(prev_out, cr_src):
            raise RuntimeError(f'连接 {asset_name} Control Rig 输入引脚失败')
        prev_out = cr_out

    if not unreal.BlueprintGraphPinLibrary.try_create_connection(prev_out, root_in[0]):
        raise RuntimeError(f'连接 {asset_name} 输出引脚失败')

    unreal.BlueprintEditorLibrary.compile_blueprint(abp)
    errs = ged.list_nodes_with_errors()
    if errs:
        raise RuntimeError(f'编译 {asset_name} 失败: ' + ', '.join(n.get_name() for n in errs))

    lib.set_metadata_tag(abp, BEND_SOLVER_VERSION_TAG, BEND_SOLVER_VERSION)
    if not lib.save_loaded_asset(abp):
        raise RuntimeError(f'保存 {asset_name} 失败: ' + dest)
    return abp


def attach_bend_post_process(mesh, *, bend_mode: str) -> None:
    """Tag `Mineprep.BendMode` and attach `ABP_MineprepBendSolver` (or combined Face3D+Bend ABP) for sharp bend."""
    if unreal is None or mesh is None:
        return
    mode = normalize_bend_mode(bend_mode)
    lib = unreal.EditorAssetLibrary
    dirty = False
    if str(lib.get_metadata_tag(mesh, BEND_META_MODE) or '').strip() != mode:
        lib.set_metadata_tag(mesh, BEND_META_MODE, mode)
        dirty = True

    existing_pp = None
    try:
        existing_pp = mesh.get_editor_property('post_process_anim_blueprint')
    except Exception:
        existing_pp = None
    existing_name = str(existing_pp.get_name()) if existing_pp is not None else ''

    if mode != 'sharp':
        if 'ABP_MineprepFace3DBend' in existing_name:
            from mineprep.mob.face.solver import ensure_face3d_post_process_abp
            face_abp = ensure_face3d_post_process_abp()
            mesh.modify()
            mesh.set_editor_property('post_process_anim_blueprint', face_abp.generated_class())
            dirty = True
        elif 'ABP_MineprepBendSolver' in existing_name:
            mesh.modify()
            mesh.set_editor_property('post_process_anim_blueprint', None)
            dirty = True
        if dirty:
            lib.save_loaded_asset(mesh)
        return

    # Verify the mesh actually has at least one `*_miter` bone before assigning the solver.
    comp = unreal.SkeletalMeshComponent()
    comp.set_skeletal_mesh_asset(mesh)
    bone_names = {str(comp.get_bone_name(i)) for i in range(comp.get_num_bones())}
    if not any(miter in bone_names for _, _, miter in MITER_BONE_PAIRS):
        if dirty:
            lib.save_loaded_asset(mesh)
        return

    has_face3d = 'ABP_MineprepFace3D' in existing_name
    abp = ensure_bend_post_process_abp(with_face3d=has_face3d)
    abp_cls = abp.generated_class()
    if existing_pp != abp_cls:
        mesh.modify()
        mesh.set_editor_property('post_process_anim_blueprint', abp_cls)
        dirty = True
    if dirty:
        lib.save_loaded_asset(mesh)
