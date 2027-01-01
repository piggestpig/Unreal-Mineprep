"""装扮挂载、槽位管理、皮肤头顶发色吸取与材质染色逻辑。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from mineprep.mob import is_wardrobe_component, resolve_meshes, restore_wardrobe_attachments
from .wardrobe_catalog import (
    ANCHOR_BONE_ALIASES,
    DEFAULT_WARDROBE_DEST,
    HAND_SLOTS,
    VALID_MATERIAL_MODES,
    VALID_PHYSICS_MODES,
    WARDROBE_TAG_ANCHOR,
    WARDROBE_TAG_ANCHOR_OFFSET,
    WARDROBE_TAG_BASE_ROT,
    WARDROBE_TAG_BASE_SCALE,
    WARDROBE_TAG_GRIP,
    WARDROBE_TAG_HOST,
    WARDROBE_TAG_ID,
    WARDROBE_TAG_LABEL,
    WARDROBE_TAG_LOGIC_ANCHOR,
    WARDROBE_TAG_MATERIAL,
    WARDROBE_TAG_PHYSICS,
    WARDROBE_TAG_PREFIX,
    WARDROBE_TAG_SLOT,
    WARDROBE_TAG_SOURCE,
    WardrobeEntry,
)


def srgb_to_linear_channel(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def sample_head_hair_color_from_rgba(rgba_pixels, width: int, height: int) -> tuple[float, float, float]:
    """从标准 MC 皮肤（64x64/128x128 等）头顶区域 (8..16, 0..8) 吸取稳健中位数线性 RGB 发色。

    同时兼顾外层帽顶 (40..48, 0..8) 中不透明像素优先于内层头顶的习惯：若外层帽顶不透明像素 >= 16%，
    则优先取外层帽顶颜色，否则取内层头顶 (8..16, 0..8)。
    """
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return (0.25, 0.14, 0.07)

    sx = w / 64.0
    sy = h / (64.0 if h >= w else 32.0)

    def _collect(u0: int, v0: int, u1: int, v1: int):
        x0 = max(0, min(w - 1, int(round(u0 * sx))))
        x1 = max(x0 + 1, min(w, int(round(u1 * sx))))
        y0 = max(0, min(h - 1, int(round(v0 * sy))))
        y1 = max(y0 + 1, min(h, int(round(v1 * sy))))
        cols = []
        total = max(1, (x1 - x0) * (y1 - y0))
        for y in range(y0, y1):
            row_off = y * w
            for x in range(x0, x1):
                r, g, b, a = rgba_pixels[row_off + x]
                if a >= 180:
                    cols.append((r, g, b))
        return cols, len(cols) / total

    outer_cols, outer_cov = _collect(40, 0, 48, 8)
    inner_cols, _ = _collect(8, 0, 16, 8)
    chosen = outer_cols if (outer_cov >= 0.20 and outer_cols) else (inner_cols or outer_cols)
    if not chosen:
        return (0.25, 0.14, 0.07)

    rs = sorted(c[0] for c in chosen)
    gs = sorted(c[1] for c in chosen)
    bs = sorted(c[2] for c in chosen)
    mid = len(chosen) // 2
    return (
        srgb_to_linear_channel(rs[mid] / 255.0),
        srgb_to_linear_channel(gs[mid] / 255.0),
        srgb_to_linear_channel(bs[mid] / 255.0),
    )


def sample_head_hair_color_from_png(png_bytes: bytes) -> tuple[float, float, float]:
    from io import BytesIO
    from PIL import Image

    with Image.open(BytesIO(png_bytes)) as img:
        rgba = img.convert('RGBA')
        return sample_head_hair_color_from_rgba(list(rgba.getdata()), rgba.width, rgba.height)


def resolve_anchor_bone_name(bone_names, anchor: str) -> str | None:
    """按别名回退链在可用骨骼名列表中解析实际挂载骨（不区分大小写，返回真实骨名）。"""
    by_lower = {str(b).casefold(): str(b) for b in bone_names}
    aliases = ANCHOR_BONE_ALIASES.get(anchor, (anchor,))
    for cand in aliases:
        hit = by_lower.get(cand.casefold())
        if hit is not None:
            return hit
    return None


def _read_tag(comp, prefix: str) -> str:
    try:
        tags = comp.component_tags
    except Exception:
        return ''
    for t in (tags or ()):
        s = str(t)
        if s.startswith(prefix):
            return s[len(prefix):]
    return ''


def _remove_tag(comp, prefix: str) -> None:
    tags = [t for t in (comp.component_tags or ()) if not str(t).startswith(prefix)]
    comp.component_tags = tags


def _write_tag(comp, prefix: str, value: str) -> None:
    tags = [t for t in (comp.component_tags or ()) if not str(t).startswith(prefix)]
    if value is not None and str(value) != '':
        tags.append(prefix + str(value))
    comp.component_tags = tags


def _parse_vec3_tag(comp, prefix: str, default=(0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    value = _read_tag(comp, prefix)
    if not value:
        return tuple(float(v) for v in default)
    parts = value.split(',')
    if len(parts) != 3:
        return tuple(float(v) for v in default)
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError:
        return tuple(float(v) for v in default)


def _format_vec3(values) -> str:
    return ','.join(f'{float(v):.4f}'.rstrip('0').rstrip('.') or '0' for v in values)


def component_slot(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_SLOT)


def component_item_id(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_ID)


def component_anchor(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_ANCHOR)


def component_logic_anchor(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_LOGIC_ANCHOR) or component_anchor(comp)


def component_host_mode(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_HOST)


def component_grip(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_GRIP)


def component_source(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_SOURCE)


def component_label(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_LABEL)


def component_physics_mode(comp) -> str:
    mode = _read_tag(comp, WARDROBE_TAG_PHYSICS)
    return mode if mode in VALID_PHYSICS_MODES else 'static'


def component_material_mode(comp) -> str:
    mode = _read_tag(comp, WARDROBE_TAG_MATERIAL)
    return mode if mode in VALID_MATERIAL_MODES else ''


def list_wardrobe_components(actor, *, include_hands: bool = True) -> dict[str, object]:
    """返回角色 Actor 上当前所有已穿戴装扮/手持组件（同时涵盖 SKM 与 SM），按槽位名映射。"""
    if unreal is None or actor is None:
        return {}
    result = {}
    for comp in actor.get_components_by_class(unreal.MeshComponent):
        if not unreal.SystemLibrary.is_valid(comp):
            continue
        if is_wardrobe_component(comp):
            slot = component_slot(comp)
            if slot and (include_hands or slot not in HAND_SLOTS):
                result[slot] = comp
    return result


@dataclass(frozen=True)
class HostSpec:
    """单次挂点解析结果（绝不跨构造缓存组件引用）。"""

    comp: object
    bone: str | None
    host_mode: str = ''          # 'Head' 表示直接挂独立头组件原点（空 Socket），否则空串表示挂身体骨骼
    socket_name: str = ''        # 实际挂接 Socket；host_mode=='Head' 时为空串
    base_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    is_arm_tip: bool = False
    reason: str = ''

    @property
    def valid(self) -> bool:
        return self.comp is not None and bool(self.bone)


def compute_arm_tip_offset(
    local_min: tuple[float, float, float] | None,
    local_max: tuple[float, float, float] | None,
    *,
    side: str = 'r',
) -> tuple[float, float, float]:
    """根据直臂骨骼的局部顶点包围盒推导手臂末端握点偏移（纯 Python，离线可用）。

    - 兼容宽臂（Steve/僵尸）、细臂（Alex）、骷髅细骨与幼体缩放；
    - 缺包围盒时回退标准新版 MC Z-up 直臂末端 `(0, ±6.25, -62.5)`。
    """
    if local_min is None or local_max is None:
        return (0.0, 6.25 if side == 'r' else -6.25, -62.5)
    min_x, min_y, min_z = (float(v) for v in local_min)
    max_x, max_y, max_z = (float(v) for v in local_max)
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    cz = 0.5 * (min_z + max_z)
    # 沿远离枢轴的最长伸展方向取末端中心（MC 标准人形手臂沿 -Z 下垂）
    extents = [
        (abs(min_z), (cx, cy, min_z)),
        (abs(max_z), (cx, cy, max_z)),
        (abs(max_x), (max_x, cy, cz)),
        (abs(min_x), (min_x, cy, cz)),
    ]
    best_len, best_pt = max(extents, key=lambda item: item[0])
    if best_len < 1.0:
        return (0.0, 6.25 if side == 'r' else -6.25, -62.5)
    return (round(best_pt[0], 3), round(best_pt[1], 3), round(best_pt[2], 3))


def _query_bone_local_bounds(comp, bone_name: str):
    """查询指定骨骼的局部包围盒 `(min_xyz, max_xyz)`：优先 C++ 顶点盒，回退 PhysicsAsset 盒体。"""
    if unreal is None or comp is None or not bone_name:
        return None, None
    mesh = comp.get_skeletal_mesh_asset()
    if mesh is None:
        return None, None

    mp = getattr(unreal, 'mineprep', None)
    if mp is not None and hasattr(mp, 'get_bone_local_bounds'):
        try:
            res = mp.get_bone_local_bounds(mesh, 0, True)
            bounds = res[0] if isinstance(res, tuple) else res
            target_low = bone_name.casefold()
            for b in (bounds or ()):
                if str(b.bone_name).casefold() == target_low and b.has_bounds:
                    return (
                        (float(b.local_min.x), float(b.local_min.y), float(b.local_min.z)),
                        (float(b.local_max.x), float(b.local_max.y), float(b.local_max.z)),
                    )
        except Exception:
            pass

    # Pure-Python fallback via PhysicsAsset SkeletalBodySetup
    try:
        pa = mesh.get_editor_property('physics_asset')
    except Exception:
        pa = None
    if pa is not None:
        from mineprep.mob.rig_assets import iter_skeletal_body_setups
        target_low = bone_name.casefold()
        for obj in iter_skeletal_body_setups(pa):
            if str(obj.get_editor_property('bone_name')).casefold() != target_low:
                continue
            agg = obj.get_editor_property('agg_geom')
            bxs = list(agg.get_editor_property('box_elems'))
            if bxs:
                b0 = bxs[0]
                c = b0.get_editor_property('center')
                hx = float(b0.get_editor_property('x')) * 0.5
                hy = float(b0.get_editor_property('y')) * 0.5
                hz = float(b0.get_editor_property('z')) * 0.5
                return (
                    (float(c.x) - hx, float(c.y) - hy, float(c.z) - hz),
                    (float(c.x) + hx, float(c.y) + hy, float(c.z) + hz),
                )
    return None, None


def _is_valid_split_head_host(body, head, body_head_bone: str | None) -> bool:
    """确认独立头组件属于当前显示身体且原点与头骨一致（兼容头部缩放）。"""
    if head is None or head is body or not head.get_skeletal_mesh_asset():
        return False
    if body_head_bone is None:
        return True
    parent = head.get_attach_parent()
    if parent != body:
        return False
    sock = str(head.get_attach_socket_name() or '')
    if sock.casefold() != body_head_bone.casefold():
        return False
    try:
        rloc = head.get_editor_property('relative_location')
        if rloc.length() > 1.0:
            return False
    except Exception:
        pass
    return True


def _available_socket_and_bone_names(comp) -> list[str]:
    names = [str(comp.get_bone_name(i)) for i in range(comp.get_num_bones())]
    seen = {n.casefold() for n in names}
    if hasattr(comp, 'get_all_socket_names'):
        try:
            for s in (comp.get_all_socket_names() or ()):
                sn = str(s)
                if sn and sn.casefold() not in seen:
                    names.append(sn)
                    seen.add(sn.casefold())
        except Exception:
            pass
    return names


def list_host_bones(actor) -> list[str]:
    """返回角色显示身体可用的全部骨骼与插槽名（用于自定义挂点下拉）。"""
    if unreal is None or actor is None:
        return []
    main = resolve_meshes(actor).body
    if main is None or not main.get_skeletal_mesh_asset():
        return []
    return _available_socket_and_bone_names(main)


def resolve_host_spec(
    actor,
    anchor: str,
    *,
    prefer_head_host: bool = True,
    bone_override: str = '',
) -> HostSpec:
    """统一解析装扮/手持物的宿主组件、骨骼名、`Host=Head` 策略与基础偏移。"""
    if actor is None:
        return HostSpec(None, None, reason='未选中 Actor')
    meshes = resolve_meshes(actor)
    main = meshes.body
    if main is None:
        return HostSpec(None, None, reason='选中的 Actor 缺少骨骼网格体组件')
    names = _available_socket_and_bone_names(main)

    # 显式指定自定义挂点骨骼（如狐狸嘴/任意骨骼），始终挂在显示身体上
    override = str(bone_override or '').strip()
    if override:
        by_lower = {n.casefold(): n for n in names}
        matched = by_lower.get(override.casefold())
        if matched is None:
            return HostSpec(main, None, reason=f'未找到自定义骨骼 {override}')
        return HostSpec(main, matched, host_mode='', socket_name=matched)

    # 头饰/面饰/后发：头身分离角色默认直挂独立 Head 组件原点（Host=Head，空 Socket），自动跟随大头缩放
    if anchor == 'head':
        head = meshes.head
        body_head_bone = resolve_anchor_bone_name(names, 'head')
        if prefer_head_host and _is_valid_split_head_host(main, head, body_head_bone):
            anchor_tag = body_head_bone or 'head'
            return HostSpec(head, anchor_tag, host_mode='Head', socket_name='')
        if body_head_bone is not None:
            return HostSpec(main, body_head_bone, host_mode='', socket_name=body_head_bone)
        if head is not None and head.get_skeletal_mesh_asset():
            h_bone = resolve_anchor_bone_name(_available_socket_and_bone_names(head), 'head')
            if h_bone is not None:
                return HostSpec(head, h_bone, host_mode='Head', socket_name='')
        return HostSpec(main, None, reason='未找到可用的头部挂点骨骼')

    # 手持物：优先专用手骨/插槽，再回退直臂并自动计算臂端握点偏移
    if anchor in ('hand_r', 'hand_l'):
        side = 'r' if anchor == 'hand_r' else 'l'
        bone = resolve_anchor_bone_name(names, anchor)
        if bone is None:
            return HostSpec(main, None, reason='未找到可用握点')
        is_arm_tip = bone.casefold() in ('right_arm', 'left_arm', 'arm_r', 'arm_l')
        base_off = (0.0, 0.0, 0.0)
        if is_arm_tip:
            lmin, lmax = _query_bone_local_bounds(main, bone)
            base_off = compute_arm_tip_offset(lmin, lmax, side=side)
        return HostSpec(main, bone, host_mode='', socket_name=bone, base_offset=base_off, is_arm_tip=is_arm_tip)

    # 胸前发/躯干/背部等：直接挂显示身体骨骼
    bone = resolve_anchor_bone_name(names, anchor)
    if bone is None:
        return HostSpec(main, None, reason=f'未找到 {anchor} 对应骨骼')
    off_vec = resolve_anchor_offset(main, anchor, bone)
    return HostSpec(
        main,
        bone,
        host_mode='',
        socket_name=bone,
        base_offset=(float(off_vec.x), float(off_vec.y), float(off_vec.z)),
    )


def resolve_host_target(actor, anchor: str):
    """兼容接口：返回 `(host_skm_component, bone_name)`。"""
    spec = resolve_host_spec(actor, anchor)
    return spec.comp, spec.bone


def resolve_anchor_offset(host, anchor: str, bone: str):
    """普通人形缺少 upper_body 时，在 body/torso 的参考姿势中补出躯干中点。"""
    if anchor != 'upper_body' or bone.casefold() not in ('body', 'torso'):
        return unreal.Vector()
    from mineprep.rig import describe_skeleton

    reference = describe_skeleton(host)
    head = resolve_anchor_bone_name(reference, 'head')
    if head is None:
        return unreal.Vector()
    return reference[bone]['reference'].inverse_transform_location(reference[head]['pivot']) * 0.5


def _component_anchor_offset(comp):
    return unreal.Vector(*_parse_vec3_tag(comp, WARDROBE_TAG_ANCHOR_OFFSET))


def _component_base_rot(comp) -> tuple[float, float, float]:
    return _parse_vec3_tag(comp, WARDROBE_TAG_BASE_ROT)


def _component_base_scale(comp) -> float:
    raw = _read_tag(comp, WARDROBE_TAG_BASE_SCALE)
    if not raw:
        return 1.0
    try:
        val = float(raw)
        return val if val > 1e-4 else 1.0
    except ValueError:
        return 1.0


def _combine_rotations(base_pyr: tuple[float, float, float], user_pyr: tuple[float, float, float]):
    """组合基础握姿旋转与用户微调旋转（在局部空间先基础后微调，零漂移可逆）。"""
    q_base = unreal.Rotator(pitch=base_pyr[0], yaw=base_pyr[1], roll=base_pyr[2]).quaternion()
    q_user = unreal.Rotator(pitch=user_pyr[0], yaw=user_pyr[1], roll=user_pyr[2]).quaternion()
    return (q_base * q_user).rotator()


def _clean_float(val: float, *, eps: float = 1e-3, digits: int = 3) -> float:
    f = float(val)
    if abs(f) < eps:
        return 0.0
    r = round(f, digits)
    return 0.0 if r == 0.0 else r


def _extract_user_rotation(actual_rot, base_pyr: tuple[float, float, float]):
    if all(abs(v) < 1e-4 for v in base_pyr):
        rot = actual_rot
    else:
        q_base = unreal.Rotator(pitch=base_pyr[0], yaw=base_pyr[1], roll=base_pyr[2]).quaternion()
        q_inv = unreal.Quat(-q_base.x, -q_base.y, -q_base.z, q_base.w)
        q_actual = actual_rot.quaternion()
        rot = (q_inv * q_actual).rotator()
    return unreal.Rotator(
        pitch=_clean_float(rot.pitch),
        yaw=_clean_float(rot.yaw),
        roll=_clean_float(rot.roll),
    )


def get_component_offset(comp):
    """读取用户微调位移，不含已序列化的骨骼挂点/握点补偿；旧组件默认为零补偿。"""
    diff = comp.get_editor_property('relative_location') - _component_anchor_offset(comp)
    return unreal.Vector(_clean_float(diff.x), _clean_float(diff.y), _clean_float(diff.z))


def get_component_user_rotation(comp):
    """读取用户微调旋转（扣除基础握姿旋转）。"""
    actual = comp.get_editor_property('relative_rotation')
    return _extract_user_rotation(actual, _component_base_rot(comp))


def get_component_user_scale(comp) -> float:
    """读取用户微调缩放（扣除基础握姿缩放）。"""
    scl = comp.get_editor_property('relative_scale3d')
    ratio = float(scl.x) / _component_base_scale(comp)
    return 1.0 if abs(ratio - 1.0) < 1e-3 else round(ratio, 4)


def sample_actor_hair_color(actor):
    """读取角色主身体（或分离头）皮肤贴图的头顶发色，返回 `unreal.LinearColor` 或 None。"""
    if unreal is None or actor is None:
        return None
    meshes = resolve_meshes(actor)
    main, head = meshes.body, meshes.head
    tex = None
    mel = unreal.MaterialEditingLibrary
    for comp in (head, main):
        if comp is None:
            continue
        for idx in range(comp.get_num_materials()):
            mat = comp.get_material(idx)
            if isinstance(mat, unreal.MaterialInstanceDynamic):
                t = mat.get_texture_parameter_value('纹理贴图')
            elif isinstance(mat, unreal.MaterialInstanceConstant):
                t = mel.get_material_instance_texture_parameter_value(mat, '纹理贴图')
            else:
                t = None
            if isinstance(t, unreal.Texture2D):
                tex = t
                break
        if tex is not None:
            break
    if tex is None:
        return None

    with tempfile.TemporaryDirectory(prefix='mineprep_hair_col_') as tmpdir:
        out_png = Path(tmpdir) / 'skin.png'
        task = unreal.AssetExportTask()
        task.object = tex
        task.filename = str(out_png)
        task.exporter = unreal.TextureExporterPNG()
        task.automated = True
        task.prompt = False
        task.replace_identical = True
        if not unreal.Exporter.run_asset_export_task(task) or not out_png.is_file():
            return None
        r, g, b = sample_head_hair_color_from_png(out_png.read_bytes())
        return unreal.LinearColor(r, g, b, 1.0)


def reset_component_default_materials(comp) -> bool:
    """将装扮组件材质槽还原为自身 SkeletalMesh 的默认中性可染色材质（从同步身体材质切回染色时避免双重叠色）。"""
    if unreal is None or comp is None:
        return False
    mesh = comp.get_skeletal_mesh_asset()
    if mesh is None:
        return False
    for idx, slot in enumerate(mesh.materials):
        comp.set_material(idx, slot.material_interface)
    return True


def set_component_tint(comp, linear_color) -> bool:
    """通过组件独享的动态材质实例设置装扮的 `纹理颜色` 向量参数（保留发型自身像素贴图 UV）。"""
    if unreal is None or comp is None or linear_color is None:
        return False
    mesh = comp.get_skeletal_mesh_asset()
    if mesh is None:
        return False
    from mineprep import create_inline_material, prep
    mode = component_material_mode(comp)
    if mode == 'sync_body':
        reset_component_default_materials(comp)
    changed = False
    for idx in range(comp.get_num_materials()):
        mat = comp.get_material(idx)
        if mat is None:
            continue
        if mode == 'sample_tint' and prep.is_exclusive_mid(comp, mat):
            mat.modify()
            mat.set_vector_parameter_value('纹理颜色', linear_color)
        else:
            comp.set_material(idx, create_inline_material(comp, mat, parameters={'纹理颜色': linear_color}))
        changed = True
    if changed:
        _write_tag(comp, WARDROBE_TAG_MATERIAL, 'sample_tint')
    return changed


def get_component_tint(comp):
    if unreal is None or comp is None:
        return unreal.LinearColor(1.0, 1.0, 1.0, 1.0) if unreal else None
    mel = unreal.MaterialEditingLibrary
    if comp.get_num_materials() > 0:
        mat = comp.get_material(0)
        if isinstance(mat, unreal.MaterialInstanceDynamic):
            return mat.get_vector_parameter_value('纹理颜色')
        if isinstance(mat, unreal.MaterialInstanceConstant):
            try:
                return mel.get_material_instance_vector_parameter_value(mat, '纹理颜色')
            except Exception:
                pass
    return unreal.LinearColor(1.0, 1.0, 1.0, 1.0)


def sync_body_material(actor, comp) -> bool:
    """将主身体材质槽同步到装扮组件；若身体材质为动态实例则克隆为装扮组件独享实例以隔离后续染色。"""
    if unreal is None or actor is None or comp is None:
        return False
    main = resolve_meshes(actor).body
    if main is None:
        return False
    count = min(main.get_num_materials(), comp.get_num_materials())
    for idx in range(count):
        src = main.get_material(idx)
        if isinstance(src, unreal.MaterialInstanceDynamic):
            from mineprep import create_inline_material
            comp.set_material(idx, create_inline_material(comp, src))
        else:
            comp.set_material(idx, src)
    if count > 0:
        _write_tag(comp, WARDROBE_TAG_MATERIAL, 'sync_body')
    return count > 0


def _add_child_component(actor, parent_comp, comp_class, desired_name: str, *, slot: str = ''):
    """在角色实例上新增 MeshComponent（SKM 或 SM）；注意调用后 SCS 宿主可能已重建，调用方须重新解析。"""
    subsystem = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    library = unreal.SubobjectDataBlueprintFunctionLibrary
    handles = subsystem.k2_gather_subobject_data_for_instance(actor)
    parent_handle = next(
        (h for h in handles if library.get_associated_object(library.get_data(h)) == parent_comp),
        handles[0],
    )
    actor.modify()
    added, reason = subsystem.add_new_subobject(
        unreal.AddNewSubobjectParams(parent_handle=parent_handle, new_class=comp_class)
    )
    comp = library.get_associated_object(library.get_data(added))
    if not isinstance(comp, comp_class):
        raise RuntimeError(str(reason) or f'无法创建装扮组件 {desired_name}')
    comp.modify()
    comp.set_mobility(unreal.ComponentMobility.MOVABLE)
    name, suffix = desired_name, 1
    while (existing := unreal.find_object(comp.get_outer(), name)) is not None and existing != comp:
        name, suffix = f'{desired_name}_{suffix}', suffix + 1
    comp.rename(name)
    if slot:
        _write_tag(comp, WARDROBE_TAG_SLOT, slot)
    return comp


def is_component_attached_validly(actor, comp) -> bool:
    """匹配预期显示组件和挂点。隐藏驱动体也可能有同名骨骼。"""
    if unreal is None or actor is None or comp is None or not unreal.SystemLibrary.is_valid(comp):
        return False
    parent = comp.get_attach_parent()
    if parent is None or not unreal.SystemLibrary.is_valid(parent) or parent.get_owner() != actor:
        return False
    if not isinstance(parent, unreal.SkeletalMeshComponent):
        return False
    cur_sock = str(comp.get_attach_socket_name() or '')
    if cur_sock == 'None':
        cur_sock = ''
    host_mode = component_host_mode(comp)
    anchor_bone = component_anchor(comp)
    meshes = resolve_meshes(actor)
    main = meshes.body
    if host_mode == 'Head':
        head = meshes.head
        if head is not None and head.get_skeletal_mesh_asset():
            return parent == head and not cur_sock
    return bool(parent == main and anchor_bone and cur_sock.casefold() == anchor_bone.casefold()
                and parent.does_socket_exist(anchor_bone))


def _fallback_attach_plain_actor(actor) -> int:
    """仅用于未实现 `恢复装扮挂接` 蓝图函数的普通 SkeletalMeshActor 回退挂接。"""
    rule = unreal.AttachmentRule.KEEP_RELATIVE
    restored = 0
    for comp in list_wardrobe_components(actor).values():
        if is_component_attached_validly(actor, comp):
            continue
        anchor_bone = component_anchor(comp)
        if not anchor_bone:
            continue
        prefer_head = (component_host_mode(comp) == 'Head')
        spec = resolve_host_spec(
            actor,
            'head' if prefer_head else anchor_bone,
            prefer_head_host=prefer_head,
            bone_override='' if prefer_head else anchor_bone,
        )
        if not spec.valid:
            continue
        rloc = comp.get_editor_property('relative_location')
        rrot = comp.get_editor_property('relative_rotation')
        rscl = comp.get_editor_property('relative_scale3d')
        comp.modify()
        comp.attach_to_component(spec.comp, spec.socket_name, rule, rule, rule, False)
        comp.set_relative_location(unreal.Vector(rloc.x, rloc.y, rloc.z), False, True)
        comp.set_relative_rotation(unreal.Rotator(pitch=rrot.pitch, yaw=rrot.yaw, roll=rrot.roll), False, True)
        comp.set_relative_scale3d(unreal.Vector(rscl.x, rscl.y, rscl.z))
        restored += 1
    return restored


def apply_wardrobe_attachment(actor) -> bool:
    """优先调用蓝图共用入口 `恢复装扮挂接`，非 MC 角色回退 Python 挂接。"""
    if unreal is None or actor is None:
        return False
    if restore_wardrobe_attachments(actor):
        return True
    _fallback_attach_plain_actor(actor)
    return True


def _remove_child_component(actor, comp) -> bool:
    subsystem = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    library = unreal.SubobjectDataBlueprintFunctionLibrary
    handles = subsystem.k2_gather_subobject_data_for_instance(actor)
    root_handle = handles[0]
    target_handle = next(
        (h for h in handles if library.get_associated_object(library.get_data(h)) == comp),
        None,
    )
    if target_handle is None:
        return False
    actor.modify()
    deleted = subsystem.delete_subobject(root_handle, target_handle)
    return int(deleted) > 0


def equip_item(
    actor,
    entry: WardrobeEntry,
    *,
    physics_mode: str | None = None,
    color=None,
    offset=None,
    rotation=None,
    scale: float | None = None,
    sync_body: bool = True,
    aux_collision: bool | None = None,
    destination_root: str = DEFAULT_WARDROBE_DEST,
    reload_asset: bool = False,
):
    """在角色 Actor 的对应槽位穿戴或替换装扮组件，返回挂载的 SkeletalMeshComponent。"""
    if unreal is None:
        raise RuntimeError('equip_item requires Unreal Editor')
    from . import wardrobe_models, wardrobe_physics

    spec = resolve_host_spec(actor, entry.anchor)
    if spec.comp is None:
        raise RuntimeError(spec.reason or '选中的 Actor 缺少骨骼网格体组件')
    if not spec.valid:
        aliases = ', '.join(ANCHOR_BONE_ALIASES.get(entry.anchor, (entry.anchor,)))
        raise RuntimeError(f'{actor.get_actor_label()} 缺少挂点骨骼（已尝试: {aliases}）')

    mesh = wardrobe_models.ensure_wardrobe_mesh(entry, destination_root=destination_root, reload=reload_asset)
    mode = str(physics_mode or entry.default_physics).strip().lower()
    if mode not in VALID_PHYSICS_MODES:
        mode = 'static'

    loc = entry.default_offset if offset is None else tuple(float(v) for v in offset)
    rot = entry.default_rotation if rotation is None else tuple(float(v) for v in rotation)
    scl = float(entry.default_scale if scale is None else scale)

    existing_by_slot = list_wardrobe_components(actor)
    comp = existing_by_slot.get(entry.slot)

    with unreal.ScopedEditorTransaction(f'穿戴装扮: {entry.name_zh}'):
        if comp is not None and not isinstance(comp, unreal.SkeletalMeshComponent):
            _remove_child_component(actor, comp)
            comp = None
        if comp is None:
            comp = _add_child_component(
                actor, spec.comp, unreal.SkeletalMeshComponent, f'Wardrobe_{entry.slot}', slot=entry.slot
            )
            # `add_new_subobject` 会在 SCS 蓝图角色上重建宿主组件，丢弃旧引用后重新解析
            spec = resolve_host_spec(actor, entry.anchor)
            if not spec.valid:
                raise RuntimeError(f'{actor.get_actor_label()} 重建宿主组件后找不到挂点骨骼 {entry.anchor}')

        anchor_offset = unreal.Vector(*spec.base_offset)

        comp.modify()
        comp.set_skeletal_mesh_asset(mesh)
        for idx, slot in enumerate(mesh.materials):
            comp.set_material(idx, slot.material_interface)

        _write_tag(comp, WARDROBE_TAG_SLOT, entry.slot)
        _write_tag(comp, WARDROBE_TAG_ID, entry.id)
        _write_tag(comp, WARDROBE_TAG_ANCHOR, spec.bone)
        _write_tag(comp, WARDROBE_TAG_LOGIC_ANCHOR, entry.anchor)
        if spec.host_mode == 'Head':
            _write_tag(comp, WARDROBE_TAG_HOST, 'Head')
        else:
            _remove_tag(comp, WARDROBE_TAG_HOST)
        _write_tag(comp, WARDROBE_TAG_ANCHOR_OFFSET, _format_vec3(spec.base_offset))
        _remove_tag(comp, WARDROBE_TAG_BASE_ROT)
        _remove_tag(comp, WARDROBE_TAG_BASE_SCALE)

        comp.set_relative_location(anchor_offset + unreal.Vector(*loc), False, True)
        comp.set_relative_rotation(unreal.Rotator(pitch=rot[0], yaw=rot[1], roll=rot[2]), False, True)
        comp.set_relative_scale3d(unreal.Vector(scl, scl, scl))
        try:
            comp.set_editor_property('bounds_scale', 1.5)
        except Exception:
            pass

        if sync_body and entry.allow_sync_body_material and sync_body_material(actor, comp):
            pass
        elif color is not None:
            set_component_tint(comp, color)
        elif entry.tintable:
            sampled = sample_actor_hair_color(actor)
            if sampled is not None:
                set_component_tint(comp, sampled)
            else:
                _write_tag(comp, WARDROBE_TAG_MATERIAL, 'sample_tint')
        else:
            _write_tag(comp, WARDROBE_TAG_MATERIAL, 'sample_tint')

        actual_mode = wardrobe_physics.apply_physics_mode(
            actor,
            comp,
            mode,
            entry=entry,
            aux_collision=aux_collision,
        )
        _write_tag(comp, WARDROBE_TAG_PHYSICS, actual_mode)
        apply_wardrobe_attachment(actor)

    result_comp = list_wardrobe_components(actor).get(entry.slot) or comp
    if not is_component_attached_validly(actor, result_comp):
        raise RuntimeError(
            f'{actor.get_actor_label()} 装扮挂接校验失败（目标 {spec.comp.get_name() if spec.comp else None} / {spec.bone}）'
        )
    return result_comp


def unequip_slot(actor, slot: str) -> bool:
    """卸下角色指定槽位的装扮或手持组件（SKM 与 SM 通用）。"""
    if unreal is None or actor is None:
        return False
    comp = list_wardrobe_components(actor).get(str(slot))
    if comp is None:
        return False
    with unreal.ScopedEditorTransaction(f'卸下装扮: {slot}'):
        removed = _remove_child_component(actor, comp)
        if removed:
            apply_wardrobe_attachment(actor)
        return removed


def update_slot_transform(comp, *, location=None, rotation=None, scale=None) -> bool:
    if unreal is None or comp is None:
        return False
    with unreal.ScopedEditorTransaction('微调装扮变换'):
        comp.modify()
        if location is not None:
            comp.set_relative_location(_component_anchor_offset(comp) + unreal.Vector(*location), False, True)
        if rotation is not None:
            combined = _combine_rotations(_component_base_rot(comp), tuple(float(v) for v in rotation))
            comp.set_relative_rotation(combined, False, True)
        if scale is not None:
            s = max(0.01, float(scale)) * _component_base_scale(comp)
            comp.set_relative_scale3d(unreal.Vector(s, s, s))
    return True
