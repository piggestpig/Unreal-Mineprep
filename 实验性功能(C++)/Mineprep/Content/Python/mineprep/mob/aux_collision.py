"""角色辅助碰撞箱（`辅助碰撞箱` Map）自动生成与对齐，纯 UE Python 优先，C++ 仅作可选补充。

三级回退策略：
1. **纯 UE Python（首选）**：直接读取角色主骨骼网格已有的 `PhysicsAsset`（`SkeletalBodySetup.agg_geom` 中的盒体/胶囊/球体），
   零 C++ 依赖、支持所有内置生物、`VanillaMobLoader` 生物（人形、四足、村民、傀儡等）与自定义资产；
2. **可选 C++ 补充**：当网格缺少 `PhysicsAsset` 且 `unreal.mineprep.get_bone_local_bounds` 可用时，按逐骨顶点包围盒推导；
3. **纯 Python 规则回退**：当两者都不可用时，按标准 Z-up 新版 MC 人形骨骼（`head`/`body`/`upper_body`/四肢）填充精确贴合盒体。
"""
from __future__ import annotations

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

# 跳过面部表情骨、外层衣物壳、折角代理骨和根代理骨
_SKIP_BONE_EXACT = frozenset({
    'root', 'pelvis', 'face_root', 'hat', 'jacket',
    'left_sleeve', 'right_sleeve', 'left_pants', 'right_pants',
    'mouth', 'nose',
})
_SKIP_BONE_PREFIXES = ('eye_', 'pupil_', 'brow_', 'lid_')
_SKIP_BONE_SUFFIXES = ('_miter', '_hand', '_foot')

# 旧版 Mannequin 骨名特征（用于识别未更新的老版蓝图默认 Map）
_LEGACY_MANNEQUIN_KEYS = frozenset({'spine_03', 'spine_02', 'calf_l', 'calf_r', 'lowerarm_l', 'lowerarm_r'})

# 纯 Python 兜底：新版 Z-up MC 人形标准骨骼辅助碰撞箱（单位 cm，Cube 默认 100×100×100 cm）
# 每个条目为 (center_xyz_cm, rot_pyr_deg, size_xyz_cm)
_ZUP_BIPED_FALLBACK_BOXES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = {
    'head':          ((0.0,  0.0,  26.5), (0.0, 0.0, 0.0), (45.0, 45.0, 43.0)),
    'upper_body':    ((0.0,  0.0,  20.5), (0.0, 0.0, 0.0), (24.0, 45.0, 33.5)),
    'body':          ((0.0,  0.0,  18.0), (0.0, 0.0, 0.0), (24.0, 45.0, 35.0)),
    'left_arm':      ((0.0, -3.0,  -3.7), (0.0, 0.0, 0.0), (22.5, 18.0, 31.5)),
    'left_forearm':  ((0.0,  0.0, -21.3), (0.0, 0.0, 0.0), (22.5, 18.0, 31.5)),
    'right_arm':     ((0.0,  3.0,  -3.7), (0.0, 0.0, 0.0), (22.5, 18.0, 31.5)),
    'right_forearm': ((0.0,  0.0, -21.3), (0.0, 0.0, 0.0), (22.5, 18.0, 31.5)),
    'left_leg':      ((0.0, -0.5, -20.4), (0.0, 0.0, 0.0), (22.5, 21.6, 33.0)),
    'left_shin':     ((0.0, -0.5, -22.0), (0.0, 0.0, 0.0), (22.5, 21.6, 33.0)),
    'right_leg':     ((0.0,  0.5, -20.4), (0.0, 0.0, 0.0), (22.5, 21.6, 33.0)),
    'right_shin':    ((0.0,  0.5, -22.0), (0.0, 0.0, 0.0), (22.5, 21.6, 33.0)),
}


def should_skip_aux_bone(bone_name: str) -> bool:
    low = str(bone_name or '').strip().lower()
    if not low or low in _SKIP_BONE_EXACT:
        return True
    if low.startswith(_SKIP_BONE_PREFIXES) or low.endswith(_SKIP_BONE_SUFFIXES):
        return True
    return False


def _strip_aux_key(key: str) -> tuple[str, str]:
    """拆解 `组件名.骨名`（含 `$` / `@` / `#` 修饰前缀），返回 `(component_prefix, bone_lower)`。"""
    raw = str(key or '').strip()
    if '.' in raw:
        comp_part, bone_part = raw.split('.', 1)
        return comp_part.strip(), bone_part.lstrip('$@#').strip().lower()
    return '', raw.lstrip('$@#').strip().lower()


def is_aux_map_stale(
    aux_keys,
    bone_names,
    head_loc_xyz: tuple[float, float, float] | None = None,
    *,
    required_prefix: str = '',
) -> bool:
    """判断 Actor 当前 `辅助碰撞箱` 是否为过期旧版参数（纯 Python，离线可用）。"""
    bones_lower = {str(b).strip().lower() for b in bone_names if str(b).strip()}
    parsed = [_strip_aux_key(k) for k in (aux_keys or ()) if str(k).strip()]
    if not parsed:
        return True

    if required_prefix:
        req_low = required_prefix.strip().lower()
        if any(not comp for comp, _ in parsed) or not any(comp.lower() == req_low for comp, _ in parsed):
            return True

    cleaned_keys = [bone for _, bone in parsed if bone]
    if not cleaned_keys:
        return True

    valid_count = sum(1 for k in cleaned_keys if k in bones_lower)
    if valid_count == 0 or (valid_count / float(len(cleaned_keys))) < 0.5:
        return True

    # 检测旧版 Y-up 头部盒 (0, -25, 0) 错配到新版 Z-up 人形骨架（含 body/upper_body 且无 spine_03）
    has_zup_biped = ('body' in bones_lower or 'upper_body' in bones_lower) and ('spine_03' not in bones_lower)
    if has_zup_biped and head_loc_xyz is not None:
        _hx, hy, hz = head_loc_xyz
        if abs(hy + 25.0) < 3.0 and abs(hz) < 3.0:
            return True

    # 若包含已失效的旧 Mannequin 骨名也视为过期
    if any(k in _LEGACY_MANNEQUIN_KEYS and k not in bones_lower for k in cleaned_keys):
        return True
    return False


def build_fallback_biped_specs(bone_names) -> dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]:
    """Tier 3 纯 Python 兜底：按标准 Z-up 人形骨名映射精确辅助碰撞盒（离线可用）。"""
    by_lower = {str(b).strip().lower(): str(b).strip() for b in bone_names if str(b).strip()}
    out = {}
    for low_key, spec in _ZUP_BIPED_FALLBACK_BOXES.items():
        actual = by_lower.get(low_key)
        if actual is not None:
            out[actual] = spec
    return out


def merge_split_aux_maps(main_map: dict, extra_maps, main_bones) -> dict:
    """将头身分离的附加部件（如 `Head`）辅助碰撞盒合并进主表（仅补充主骨架已存在且尚未覆盖的骨骼）。"""
    merged = dict(main_map or {})
    existing_lower = {str(k).lstrip('$').strip().lower() for k in merged}
    bone_by_lower = {str(b).strip().lower(): str(b).strip() for b in (main_bones or ()) if str(b).strip()}
    for extra in (extra_maps or ()):
        if not extra:
            continue
        for k, tf in extra.items():
            low = str(k).lstrip('$').strip().lower()
            actual = bone_by_lower.get(low)
            if actual is not None and low not in existing_lower:
                merged[actual] = tf
                existing_lower.add(low)
    return merged


def _specs_from_physics_asset(mesh, bone_set: set[str]) -> dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]:
    """Tier 1（纯 UE Python）：直接从骨骼网格的 PhysicsAsset 提取每根骨骼的局部盒体/胶囊包围盒。"""
    if unreal is None or mesh is None:
        return {}
    try:
        pa = mesh.get_editor_property('physics_asset')
    except Exception:
        pa = None
    if pa is None:
        return {}

    out = {}
    disabled_enum = getattr(unreal.BodyCollisionResponse, 'BODY_COLLISION_DISABLED', None)
    from .rig_assets import iter_skeletal_body_setups
    for obj in iter_skeletal_body_setups(pa):
        bn = str(obj.get_editor_property('bone_name'))
        if bn not in bone_set or should_skip_aux_bone(bn):
            continue
        try:
            if disabled_enum is not None and obj.get_editor_property('collision_reponse') == disabled_enum:
                continue
        except Exception:
            pass

        agg = obj.get_editor_property('agg_geom')
        bxs = list(agg.get_editor_property('box_elems'))
        if bxs:
            b0 = bxs[0]
            sx = float(b0.get_editor_property('x'))
            sy = float(b0.get_editor_property('y'))
            sz = float(b0.get_editor_property('z'))
            if max(sx, sy, sz) < 5.0:
                continue
            c = b0.get_editor_property('center')
            r = b0.get_editor_property('rotation')
            out[bn] = (
                (float(c.x), float(c.y), float(c.z)),
                (float(r.pitch), float(r.yaw), float(r.roll)),
                (sx, sy, sz),
            )
            continue

        sps = list(agg.get_editor_property('sphyl_elems'))
        if sps:
            s0 = sps[0]
            rad = float(s0.get_editor_property('radius'))
            length = float(s0.get_editor_property('length'))
            if max(2.0 * rad, length) < 5.0:
                continue
            c = s0.get_editor_property('center')
            r = s0.get_editor_property('rotation')
            out[bn] = (
                (float(c.x), float(c.y), float(c.z)),
                (float(r.pitch), float(r.yaw), float(r.roll)),
                (2.0 * rad, 2.0 * rad, length + 2.0 * rad),
            )
            continue

        sphs = list(agg.get_editor_property('sphere_elems'))
        if sphs:
            sp0 = sphs[0]
            rad = float(sp0.get_editor_property('radius'))
            if 2.0 * rad < 5.0:
                continue
            c = sp0.get_editor_property('center')
            out[bn] = (
                (float(c.x), float(c.y), float(c.z)),
                (0.0, 0.0, 0.0),
                (2.0 * rad, 2.0 * rad, 2.0 * rad),
            )
    return out


def _specs_from_cpp_bone_bounds(mesh, bone_set: set[str]) -> dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]:
    """Tier 2（可选 C++ 补充）：当网格没有 PhysicsAsset 且 unreal.mineprep 可用时按顶点包围盒生成。"""
    if unreal is None or mesh is None:
        return {}
    mp = getattr(unreal, 'mineprep', None)
    if mp is None or not hasattr(mp, 'get_bone_local_bounds'):
        return {}
    try:
        res = mp.get_bone_local_bounds(mesh, 0, True)
        bounds = res[0] if isinstance(res, tuple) else res
    except Exception:
        return {}
    out = {}
    for b in (bounds or ()):
        bn = str(b.bone_name)
        if not b.has_bounds or bn not in bone_set or should_skip_aux_bone(bn):
            continue
        sx = max(0.0, float(b.local_max.x) - float(b.local_min.x)) * 0.94
        sy = max(0.0, float(b.local_max.y) - float(b.local_min.y)) * 0.94
        sz = max(0.0, float(b.local_max.z) - float(b.local_min.z)) * 0.94
        if max(sx, sy, sz) < 5.0:
            continue
        cx = 0.5 * (float(b.local_min.x) + float(b.local_max.x))
        cy = 0.5 * (float(b.local_min.y) + float(b.local_max.y))
        cz = 0.5 * (float(b.local_min.z) + float(b.local_max.z))
        out[bn] = ((cx, cy, cz), (0.0, 0.0, 0.0), (sx, sy, sz))
    return out


def build_aux_collision_map(comp, mesh=None) -> dict:
    """为指定骨骼网格组件构建 `骨名 -> Transform` 辅助碰撞箱字典（Cube 基准 100 cm）。"""
    if unreal is None or comp is None:
        return {}
    mesh = mesh if mesh is not None else comp.get_skeletal_mesh_asset()
    if mesh is None:
        return {}

    bone_names = [str(comp.get_bone_name(i)) for i in range(comp.get_num_bones())]
    bone_set = set(bone_names)

    # 1) Pure UE Python via PhysicsAsset (works for all mobs, zero C++ dependency)
    specs = _specs_from_physics_asset(mesh, bone_set)
    # 2) Optional C++ vertex bounds fallback if mesh has no PhysicsAsset
    if not specs:
        specs = _specs_from_cpp_bone_bounds(mesh, bone_set)
    # 3) Pure Python canonical Z-up MC biped fallback
    if not specs:
        specs = build_fallback_biped_specs(bone_names)

    out = {}
    for bn, (ctr, rot_pyr, size_cm) in specs.items():
        tf = unreal.Transform(
            location=unreal.Vector(*ctr),
            rotation=unreal.Rotator(pitch=rot_pyr[0], yaw=rot_pyr[1], roll=rot_pyr[2]),
            scale=unreal.Vector(
                max(0.05, size_cm[0] / 100.0),
                max(0.05, size_cm[1] / 100.0),
                max(0.05, size_cm[2] / 100.0),
            ),
        )
        out[bn] = tf
    return out


def _needs_component_prefix(actor, main) -> str:
    """当蓝图 `添加辅助碰撞箱` 默认宿主 `SkeletalMesh` 并非当前显示身体（如 Mover 的 `MC角色网格体`）时返回前缀。"""
    if actor is None or main is None:
        return ''
    main_name = main.get_name()
    if main_name == 'SkeletalMesh' or main == actor.root_component:
        return ''
    has_other_default = any(
        c != main and c.get_name() == 'SkeletalMesh'
        for c in actor.get_components_by_class(unreal.SkeletalMeshComponent)
    )
    return main_name if has_other_default else ''


def sync_actor_aux_collision(actor, *, force: bool = False, enable: bool | None = None) -> bool:
    """同步蓝图 Actor（`基础生物模型` / `头身分离绑定基础生物模型` / `通用NPC` / `Mover角色` 等）的 `辅助碰撞箱` Map。

    - 若 Actor 不含 `辅助碰撞箱` 属性则安全跳过并返回 False；
    - 优先通过 `获取所有骨骼网格体` 获取显示身体与独立头，排除隐藏驱动人偶与装扮组件；
    - 当蓝图默认 `SkeletalMesh` 为隐藏驱动体时（如 Mover `MC角色网格体`），自动添加 `组件名.` 前缀；
    - `force=False` 时仅当当前 Map 为空、缺失分离头盒或含过期旧版参数（如 `spine_03` / Y-up `head`）时才自动刷新；
    - `enable` 非 None 时一并更新 `启用辅助碰撞箱` 开关并重建辅助碰撞箱组件。
    """
    if unreal is None or actor is None:
        return False
    try:
        existing_map = actor.get_editor_property('辅助碰撞箱')
    except Exception:
        return False

    from .actor_protocol import resolve_meshes
    meshes = resolve_meshes(actor)
    main = meshes.body
    if main is None:
        return False
    extra_comps = meshes.parts[1:]

    bone_names = [str(main.get_bone_name(i)) for i in range(main.get_num_bones())]
    bones_lower = {b.strip().lower() for b in bone_names if b.strip()}
    comp_prefix = _needs_component_prefix(actor, main)

    head_loc = None
    if existing_map:
        for k, tf in existing_map.items():
            _, bone_low = _strip_aux_key(k)
            if bone_low == 'head':
                head_loc = (float(tf.translation.x), float(tf.translation.y), float(tf.translation.z))
                break

    missing_split_head = bool(extra_comps and 'head' in bones_lower and head_loc is None)
    changes = {}
    if force or missing_split_head or is_aux_map_stale(existing_map.keys(), bone_names, head_loc):
        extra_maps = [build_aux_collision_map(c) for c in extra_comps]
        new_map = merge_split_aux_maps(build_aux_collision_map(main), extra_maps, bone_names)
        if new_map:
            if comp_prefix:
                new_map = {f'{comp_prefix}.{bn}': tf for bn, tf in new_map.items()}
            changes['辅助碰撞箱'] = new_map
    elif comp_prefix and any('.' not in str(k) for k in existing_map):
        # 只缺宿主前缀时保留用户校准的变换。已有显式键优先。
        changes['辅助碰撞箱'] = prefix_body_boxes(existing_map, comp_prefix)

    if enable is not None:
        if bool(actor.get_editor_property('启用辅助碰撞箱')) != bool(enable):
            changes['启用辅助碰撞箱'] = bool(enable)
    if changes:
        actor.modify()
        actor.set_editor_properties(changes)
    return bool(changes)


def prefix_body_boxes(boxes, prefix):
    """补齐裸骨名的组件前缀，保留显式指定的宿主及修饰符。"""
    result = {str(k): v for k, v in boxes.items() if '.' in str(k)}
    existing = {k.casefold() for k in result}
    for key, tf in boxes.items():
        if '.' not in str(key):
            target = f'{prefix}.{key}'
            if target.casefold() not in existing:
                result[target] = tf
    return result
