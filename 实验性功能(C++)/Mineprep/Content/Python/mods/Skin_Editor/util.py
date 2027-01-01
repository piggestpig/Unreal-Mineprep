"""角色骨骼网格体组件筛选与辅助函数。"""
import pathlib

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

try:
    import mineprep
except ModuleNotFoundError:
    mineprep = None


def _alive(obj):
    return bool(obj) and (unreal is None or unreal.SystemLibrary.is_valid(obj))


def _has_mesh(comp):
    if comp is None:
        return False
    try:
        return comp.get_skeletal_mesh_asset() is not None
    except Exception:
        return False


def _is_visible(comp):
    if comp is None:
        return False
    try:
        return bool(comp.is_visible())
    except Exception:
        return True


def is_wardrobe_comp(comp):
    if comp is None:
        return False
    try:
        tags = comp.component_tags
    except Exception:
        return False
    return any(str(t).startswith('Mineprep.Wardrobe.') for t in (tags or ()))


def is_head_comp(comp):
    return (not is_wardrobe_comp(comp)) and ('head' in (comp.get_name() or '').lower())


def is_mc_comp(comp):
    return (not is_wardrobe_comp(comp)) and ('MC' in (comp.get_name() or ''))


def _prefer_visible_meshed(comps):
    if not comps:
        return None
    for pred in (
        lambda c: _is_visible(c) and _has_mesh(c),
        lambda c: _has_mesh(c),
        lambda c: _is_visible(c),
    ):
        for comp in comps:
            if pred(comp):
                return comp
    return comps[0]


def pick_main(skms, actor):
    """选择角色的主身体骨骼网格体组件（跳过装扮组件，兼容基础生物、通用 NPC 与 Mover 角色）。"""
    cands = [c for c in skms if not is_wardrobe_comp(c)] or list(skms)
    if not cands:
        return None

    # 优先选择显式 MC 角色网格体（如 Mover 角色在隐藏 UEFN 驱动体下挂载的 `MC角色网格体`）
    mc_comps = [c for c in cands if is_mc_comp(c) and not is_head_comp(c)]
    if mc_comps:
        return _prefer_visible_meshed(mc_comps)

    root = getattr(actor, 'root_component', None)
    if root in cands and (unreal is None or isinstance(root, unreal.SkeletalMeshComponent)):
        return root

    body = [c for c in cands if not is_head_comp(c)]
    try:
        mesh = actor.get_editor_property('mesh')
        if (
            mesh in cands
            and (unreal is None or isinstance(mesh, unreal.SkeletalMeshComponent))
            and (_is_visible(mesh) or not any(_is_visible(c) and _has_mesh(c) for c in body))
        ):
            return mesh
    except Exception:
        pass

    return _prefer_visible_meshed(body) if body else _prefer_visible_meshed(cands)


def pick_head(skms, main):
    cands = [c for c in skms if not is_wardrobe_comp(c)]
    if len(cands) < 2:
        return None
    other_heads = [c for c in cands if c is not main and is_head_comp(c)]
    if other_heads:
        return _prefer_visible_meshed(other_heads)
    any_heads = [c for c in cands if is_head_comp(c)]
    return _prefer_visible_meshed(any_heads) if any_heads else None


def open_mod_script():
    if mineprep is not None:
        mineprep.startfile(str(pathlib.Path(__file__).resolve().parent))
