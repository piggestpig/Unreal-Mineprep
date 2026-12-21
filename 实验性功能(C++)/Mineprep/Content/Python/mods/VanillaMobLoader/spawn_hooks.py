"""Inject VanillaMobLoader local Java GLB baby & missing-mob fallback into `mineprep.editor_tools.spawn_mob`."""
from __future__ import annotations

import mcvars
from mineprep.mixin import inject


def _extract_requested_mob_name(target, combo=None) -> str:
    if isinstance(target, str) and target.strip():
        return target.strip()
    if combo is not None:
        from mineprep import inventory
        selected_id = inventory.get_selected_id('Mobs', combo)
        if selected_id:
            return selected_id
        get_opt = getattr(combo, 'get_selected_option', None)
        if callable(get_opt):
            opt = str(get_opt()).strip()
            if opt:
                return opt
    return ''


def _find_existing_imported_mesh(raw_name: str, *, baby: bool = False) -> str:
    """在 `/Game/mc/entity/` 下查找已导入过的同名骨骼网格体（零导入、零联网）。"""
    import re
    import unreal

    slug = re.sub(r'[^\w]+', '_', str(raw_name or '').strip().casefold()).strip('_')
    if not slug:
        return ''
    if slug.startswith('minecraft_'):
        slug = slug[len('minecraft_'):]
    candidates = []
    bases = [f'{slug}_baby', f'baby_{slug}'] if baby else [slug]
    for base in bases:
        for suffix in ('_2D', '_3D', ''):
            name = f'{base}{suffix}'
            candidates.append(f'/Game/mc/entity/{name}/SKM_{name}')
            candidates.append(f'/Game/mc/entity/{base}/SKM_{name}')
    for path in dict.fromkeys(candidates):
        if unreal.EditorAssetLibrary.does_asset_exist(path):
            return path
    return ''


@inject('editor_tools.spawn_mob')
def spawn_mob_with_vml_fallback(
    next_call,
    target='',
    loc=None,
    rot=None,
    scale=None,
    baby=False,
    id=None,
    *,
    select=False,
    combo=None,
    head=None,
    npc=False,
    anim_style='default',
    require_anim=True,
):
    """在内置库缺失目标或缺少幼崽资产时，尝试通过 VanillaMobLoader 同步导入/复用本地 Java GLB。"""
    def use_builtin():
        return next_call(
            target, loc, rot, scale, baby, id,
            select=select, combo=combo, head=head, npc=npc,
            anim_style=anim_style, require_anim=require_anim,
        )

    if 'mods.VanillaMobLoader' not in mcvars.EnabledMods:
        return use_builtin()
    if isinstance(target, str) and target.strip().startswith('/'):
        return use_builtin()
    # Explicit replacement heads require a corresponding built-in split body.
    if head and str(head).strip().casefold() != 'auto':
        return use_builtin()

    from mineprep import editor_tools, inventory
    from mineprep.mob import npc as npc_mod
    from mineprep.utils import unreal, warn
    from mods.VanillaMobLoader import api as vml_api

    asset_path, entry, fell_back = inventory.resolve_mob_asset(target, baby=bool(baby), id=id, combo=combo)
    if asset_path and not fell_back:
        return use_builtin()

    raw_name = entry.stem if entry is not None else _extract_requested_mob_name(target, combo)
    if not raw_name:
        return use_builtin()

    def place(mesh, label, *, head_mesh=None, real_baby=False, mob_id=None):
        effective_scale = scale
        head_scale = None
        if baby and not real_baby:
            base = editor_tools._as_vector(scale, default=unreal.Vector(1, 1, 1))
            effective_scale = base * npc_mod.BABY_BODY_SCALE
            if head_mesh is not None:
                head_scale = npc_mod.BABY_HEAD_RELATIVE_SCALE
        return editor_tools._place_mob_actor(
            mesh, head_mesh=head_mesh, label=label, loc=loc, rot=rot, scale=effective_scale,
            baby=real_baby, head_scale=head_scale, select=select, npc=npc,
            anim_style=anim_style, require_anim=require_anim, mob_id=mob_id,
        )

    resolved = vml_api.resolve_local_java_key(raw_name, baby=bool(baby))
    if resolved:
        key, filename, real_baby = resolved
        split = bool(baby and not real_baby and head is not False)
        if asset_path and not real_baby:
            body_path = inventory.resolve_split_body_asset(asset_path)
            if not split or (body_path and unreal.EditorAssetLibrary.does_asset_exist(body_path)):
                return use_builtin()
        if split:
            split = vml_api.can_split_local_java(key, filename=filename)
            if asset_path and not split:
                return use_builtin()
        try:
            built = vml_api.build_local_java_sync(key, filename=filename, try_split_head=split, face='auto')
        except Exception as exc:
            warn(f'VanillaMobLoader 同步导入 {raw_name} 失败: {exc}')
        else:
            label = entry.name if entry is not None and not real_baby else built.get('name') or raw_name
            return place(built['mesh'], label, head_mesh=built.get('head_mesh'),
                         real_baby=real_baby, mob_id=built.get('mob_id'))

    if not asset_path:
        existing = _find_existing_imported_mesh(raw_name, baby=bool(baby))
        real_baby = bool(baby and existing)
        if baby and not existing:
            existing = _find_existing_imported_mesh(raw_name)
        if existing:
            mesh = unreal.load_asset(existing)
            if isinstance(mesh, unreal.SkeletalMesh):
                return place(mesh, raw_name, real_baby=real_baby)
    return use_builtin()
