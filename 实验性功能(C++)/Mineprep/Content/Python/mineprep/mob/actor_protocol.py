"""MC 蓝图角色接口。组件只在当前构造周期有效。"""
from dataclasses import dataclass

try:
    import unreal
except ModuleNotFoundError:
    unreal = None


@dataclass(frozen=True)
class Meshes:
    """driver 用于源动画和物理。parts 是以 body 开头的显示网格，不含装扮。"""
    driver: object = None
    body: object = None
    head: object = None
    parts: tuple = ()


def is_wardrobe_component(component):
    return bool(component and any(str(tag).startswith('Mineprep.Wardrobe.')
                                  for tag in component.component_tags))


def _actor(value):
    if unreal is not None and isinstance(value, unreal.Actor):
        return value
    return getattr(value, 'target', value)


def _call(actor, name):
    try:
        return actor.call_method(name, ())
    except Exception as exc:
        # UObject.call_method 对找不到函数和执行失败使用同一种异常。
        if f"Failed to find function '{name}'" in str(exc):
            return NotImplemented
        raise


def _usable(comp):
    return (comp is not None and (unreal is None or unreal.SystemLibrary.is_valid(comp))
            and not is_wardrobe_component(comp) and comp.get_skeletal_mesh_asset() is not None)


def _fallback(components, root):
    meshes = [c for c in components if _usable(c)]
    if not meshes:
        return Meshes()
    heads = [c for c in meshes if 'head' in c.get_name().casefold()]
    bodies = [c for c in meshes if c not in heads]
    body = max(bodies or meshes, key=lambda c: (
        c.get_name() == 'MC角色网格体', c == root, c.is_visible()))
    head = next((c for c in heads if c != body), None)
    return Meshes(body, body, head, (body, head) if head else (body,))


def resolve_meshes(actor):
    """读取 Actor 或 mineprep.actor 的驱动、显示身体、可选头部和显示部件。"""
    actor = _actor(actor)
    if actor is None:
        return Meshes()
    result = _call(actor, '获取所有骨骼网格体')
    if result is NotImplemented:
        return _fallback(actor.get_components_by_class(unreal.SkeletalMeshComponent), actor.root_component)
    driver, display = result
    # 按原数组位置解读，缺少身体时不能把头部提升成身体。
    body = display[0] if display and _usable(display[0]) else None
    head = display[1] if len(display) > 1 and display[1] != body and _usable(display[1]) else None
    parts = [body] if body else []
    if head:
        parts.append(head)
    for comp in list(display)[2:]:
        if comp not in parts and _usable(comp):
            parts.append(comp)
    return Meshes(driver if _usable(driver) else body, body, head, tuple(parts))


def restore_wardrobe_attachments(actor):
    """无蓝图接口时返回 False，蓝图执行错误交由调用方处理。"""
    actor = _actor(actor)
    return actor is not None and _call(actor, '恢复装扮挂接') is not NotImplemented


def inspect(actor):
    """返回可直接打印或序列化的角色摘要，不加载其他资产。"""
    actor = _actor(actor)
    if actor is None:
        raise ValueError('需要有效的角色')
    meshes = resolve_meshes(actor)

    def describe(comp):
        if comp is None:
            return None
        mesh = comp.get_skeletal_mesh_asset()
        return dict(component=comp.get_name(), mesh=mesh.get_path_name(),
                    skeleton=mesh.skeleton.get_name() if mesh.skeleton else None,
                    collision=str(comp.get_collision_enabled()),
                    do_not_record=comp.component_has_tag('DoNotRecord'))

    slots = {}
    for comp in actor.get_components_by_class(unreal.MeshComponent):
        for tag in map(str, comp.component_tags):
            if tag.startswith('Mineprep.Wardrobe.Slot='):
                parent = comp.get_attach_parent()
                slots[tag.split('=', 1)[1]] = dict(parent=parent.get_name() if parent else None,
                                                   socket=str(comp.get_attach_socket_name()))
    return dict(actor=actor.get_path_name(), driver=describe(meshes.driver), body=describe(meshes.body),
                head=describe(meshes.head), wardrobe=slots)
