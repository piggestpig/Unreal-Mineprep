"""装扮挂载、槽位管理、皮肤头顶发色吸取与材质染色逻辑。"""
from __future__ import annotations

from pathlib import Path
import tempfile

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from .wardrobe_catalog import (
    ANCHOR_BONE_ALIASES,
    DEFAULT_WARDROBE_DEST,
    VALID_MATERIAL_MODES,
    VALID_PHYSICS_MODES,
    WARDROBE_TAG_ANCHOR,
    WARDROBE_TAG_ANCHOR_OFFSET,
    WARDROBE_TAG_ID,
    WARDROBE_TAG_MATERIAL,
    WARDROBE_TAG_PHYSICS,
    WARDROBE_TAG_PREFIX,
    WARDROBE_TAG_SLOT,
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


def is_wardrobe_component(comp) -> bool:
    if comp is None:
        return False
    try:
        tags = comp.component_tags
    except Exception:
        return False
    return any(str(t).startswith(WARDROBE_TAG_PREFIX) for t in (tags or ()))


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


def _write_tag(comp, prefix: str, value: str) -> None:
    tags = [t for t in (comp.component_tags or ()) if not str(t).startswith(prefix)]
    tags.append(prefix + str(value))
    comp.component_tags = tags


def component_slot(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_SLOT)


def component_item_id(comp) -> str:
    return _read_tag(comp, WARDROBE_TAG_ID)


def component_physics_mode(comp) -> str:
    mode = _read_tag(comp, WARDROBE_TAG_PHYSICS)
    return mode if mode in VALID_PHYSICS_MODES else 'static'


def component_material_mode(comp) -> str:
    mode = _read_tag(comp, WARDROBE_TAG_MATERIAL)
    return mode if mode in VALID_MATERIAL_MODES else ''


def list_wardrobe_components(actor) -> dict[str, object]:
    """返回角色 Actor 上当前所有已穿戴装扮组件，按槽位名映射。"""
    if unreal is None or actor is None:
        return {}
    result = {}
    for comp in actor.get_components_by_class(unreal.SkeletalMeshComponent):
        if is_wardrobe_component(comp):
            slot = component_slot(comp)
            if slot:
                result[slot] = comp
    return result


def resolve_host_target(actor, anchor: str):
    """返回 `(host_skm_component, bone_name)`；自动跳过装扮子组件并兼容一体与头身分离角色。"""
    from . import ops as skin_ops, util as skin_util

    skms = [c for c in skin_ops.actor_skms(actor) if not is_wardrobe_component(c)]
    if not skms:
        return None, None
    main = skin_util.pick_main(skms, actor)
    if main is None or not main.get_skeletal_mesh_asset():
        return None, None
    bone_names = [str(main.get_bone_name(i)) for i in range(main.get_num_bones())]
    bone = resolve_anchor_bone_name(bone_names, anchor)
    if bone is not None:
        return main, bone
    # Fallback: if main lacks the anchor bone, check separated head component (e.g. standalone head).
    head = skin_util.pick_head(skms, main)
    if head is not None and head.get_skeletal_mesh_asset():
        h_bones = [str(head.get_bone_name(i)) for i in range(head.get_num_bones())]
        h_bone = resolve_anchor_bone_name(h_bones, anchor)
        if h_bone is not None:
            return head, h_bone
    return main, None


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
    value = _read_tag(comp, WARDROBE_TAG_ANCHOR_OFFSET)
    return unreal.Vector(*(float(v) for v in value.split(','))) if value else unreal.Vector()


def get_component_offset(comp):
    """读取用户微调位移，不含已序列化的骨骼挂点补偿；旧组件默认为零补偿。"""
    return comp.get_editor_property('relative_location') - _component_anchor_offset(comp)


def sample_actor_hair_color(actor):
    """读取角色主身体（或分离头）皮肤贴图的头顶发色，返回 `unreal.LinearColor` 或 None。"""
    if unreal is None or actor is None:
        return None
    from . import ops as skin_ops, util as skin_util

    skms = [c for c in skin_ops.actor_skms(actor) if not is_wardrobe_component(c)]
    if not skms:
        return None
    main = skin_util.pick_main(skms, actor)
    head = skin_util.pick_head(skms, main)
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


def _ensure_owned_dmi(comp, idx: int, mat):
    """确保装扮组件在槽位 `idx` 拥有独立的 MaterialInstanceDynamic（绝不回写身体或外部共享动态实例）。"""
    if mat is None:
        return None
    if isinstance(mat, unreal.MaterialInstanceDynamic):
        if mat.get_outer() == comp:
            return mat
        parent = mat.get_editor_property('parent') or mat
        dmi = comp.create_dynamic_material_instance(idx, parent)
        if dmi is not None and hasattr(dmi, 'copy_parameter_overrides'):
            try:
                dmi.copy_parameter_overrides(mat)
            except Exception:
                pass
        return dmi
    return comp.create_dynamic_material_instance(idx, mat)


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
    if component_material_mode(comp) == 'sync_body':
        reset_component_default_materials(comp)
    changed = False
    for idx in range(comp.get_num_materials()):
        mat = comp.get_material(idx)
        if mat is None:
            continue
        dmi = _ensure_owned_dmi(comp, idx, mat)
        if dmi is not None:
            dmi.set_vector_parameter_value('纹理颜色', linear_color)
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
    from . import ops as skin_ops, util as skin_util

    skms = [c for c in skin_ops.actor_skms(actor) if not is_wardrobe_component(c)]
    main = skin_util.pick_main(skms, actor) if skms else None
    if main is None:
        return False
    count = min(main.get_num_materials(), comp.get_num_materials())
    for idx in range(count):
        src = main.get_material(idx)
        if isinstance(src, unreal.MaterialInstanceDynamic):
            _ensure_owned_dmi(comp, idx, src)
        else:
            comp.set_material(idx, src)
    if count > 0:
        _write_tag(comp, WARDROBE_TAG_MATERIAL, 'sync_body')
    return count > 0


def _add_child_skm_component(actor, parent_comp, desired_name: str):
    subsystem = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    library = unreal.SubobjectDataBlueprintFunctionLibrary
    handles = subsystem.k2_gather_subobject_data_for_instance(actor)
    parent_handle = next(
        (h for h in handles if library.get_associated_object(library.get_data(h)) == parent_comp),
        handles[0],
    )
    actor.modify()
    added, reason = subsystem.add_new_subobject(
        unreal.AddNewSubobjectParams(parent_handle=parent_handle, new_class=unreal.SkeletalMeshComponent)
    )
    comp = library.get_associated_object(library.get_data(added))
    if not isinstance(comp, unreal.SkeletalMeshComponent):
        raise RuntimeError(str(reason) or f'无法创建装扮组件 {desired_name}')
    comp.modify()
    comp.set_mobility(unreal.ComponentMobility.MOVABLE)
    # Pick a clean unique component name on this actor
    name, suffix = desired_name, 1
    while (existing := unreal.find_object(comp.get_outer(), name)) is not None and existing != comp:
        name, suffix = f'{desired_name}_{suffix}', suffix + 1
    comp.rename(name)
    return comp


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

    host, bone = resolve_host_target(actor, entry.anchor)
    if host is None:
        raise RuntimeError('选中的 Actor 缺少骨骼网格体组件')
    if bone is None:
        aliases = ', '.join(ANCHOR_BONE_ALIASES.get(entry.anchor, (entry.anchor,)))
        raise RuntimeError(f'{actor.get_actor_label()} 缺少挂点骨骼（已尝试: {aliases}）')

    mesh = wardrobe_models.ensure_wardrobe_mesh(entry, destination_root=destination_root, reload=reload_asset)
    mode = str(physics_mode or entry.default_physics).strip().lower()
    if mode not in VALID_PHYSICS_MODES:
        mode = 'static'

    loc = entry.default_offset if offset is None else tuple(float(v) for v in offset)
    anchor_offset = resolve_anchor_offset(host, entry.anchor, bone)
    rot = entry.default_rotation if rotation is None else tuple(float(v) for v in rotation)
    scl = float(entry.default_scale if scale is None else scale)

    existing_by_slot = list_wardrobe_components(actor)
    comp = existing_by_slot.get(entry.slot)
    rule = unreal.AttachmentRule.KEEP_RELATIVE

    with unreal.ScopedEditorTransaction(f'穿戴装扮: {entry.name_zh}'):
        if comp is None:
            comp = _add_child_skm_component(actor, host, f'Wardrobe_{entry.slot}')
        comp.modify()
        # Reset mesh materials back to the new asset's defaults before assigning tint/sync
        comp.set_skeletal_mesh_asset(mesh)
        for idx, slot in enumerate(mesh.materials):
            comp.set_material(idx, slot.material_interface)

        comp.attach_to_component(host, bone, rule, rule, rule, False)
        comp.set_relative_location(anchor_offset + unreal.Vector(*loc), False, True)
        comp.set_relative_rotation(unreal.Rotator(pitch=rot[0], yaw=rot[1], roll=rot[2]), False, True)
        comp.set_relative_scale3d(unreal.Vector(scl, scl, scl))
        try:
            comp.set_editor_property('bounds_scale', 1.5)
        except Exception:
            pass

        _write_tag(comp, WARDROBE_TAG_SLOT, entry.slot)
        _write_tag(comp, WARDROBE_TAG_ID, entry.id)
        _write_tag(comp, WARDROBE_TAG_ANCHOR, bone)
        _write_tag(comp, WARDROBE_TAG_ANCHOR_OFFSET,
                   ','.join(str(v) for v in (anchor_offset.x, anchor_offset.y, anchor_offset.z)))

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

    return comp


def unequip_slot(actor, slot: str) -> bool:
    """卸下角色指定槽位的装扮组件。"""
    if unreal is None or actor is None:
        return False
    comp = list_wardrobe_components(actor).get(str(slot))
    if comp is None:
        return False
    with unreal.ScopedEditorTransaction(f'卸下装扮: {slot}'):
        return _remove_child_component(actor, comp)


def update_slot_transform(comp, *, location=None, rotation=None, scale=None) -> bool:
    if unreal is None or comp is None:
        return False
    with unreal.ScopedEditorTransaction('微调装扮变换'):
        comp.modify()
        if location is not None:
            comp.set_relative_location(_component_anchor_offset(comp) + unreal.Vector(*location), False, True)
        if rotation is not None:
            comp.set_relative_rotation(unreal.Rotator(pitch=rotation[0], yaw=rotation[1], roll=rotation[2]), False, True)
        if scale is not None:
            s = float(scale)
            comp.set_relative_scale3d(unreal.Vector(s, s, s))
    return True
