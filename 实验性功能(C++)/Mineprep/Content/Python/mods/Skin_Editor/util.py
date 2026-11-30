"""角色骨骼网格体组件筛选与辅助函数。"""
import pathlib
import unreal
import mineprep


def _alive(obj):
    return bool(obj) and unreal.SystemLibrary.is_valid(obj)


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


def pick_main(skms, actor):
    skms = [c for c in skms if not is_wardrobe_comp(c)] or list(skms)
    if len(skms) >= 3:
        for comp in skms:
            if is_mc_comp(comp):
                return comp
    root = actor.root_component
    if isinstance(root, unreal.SkeletalMeshComponent) and root in skms:
        return root
    try:
        mesh = actor.get_editor_property('mesh')
        if isinstance(mesh, unreal.SkeletalMeshComponent) and mesh in skms:
            return mesh
    except Exception:
        pass
    body = [c for c in skms if not is_head_comp(c)]
    return (body or skms)[0]


def pick_head(skms, main):
    skms = [c for c in skms if not is_wardrobe_comp(c)]
    if len(skms) < 2:
        return None
    for comp in skms:
        if comp is not main and is_head_comp(comp):
            return comp
    for comp in skms:
        if is_head_comp(comp):
            return comp
    return None


def open_mod_script():
    mineprep.startfile(str(pathlib.Path(__file__).resolve().parent))
