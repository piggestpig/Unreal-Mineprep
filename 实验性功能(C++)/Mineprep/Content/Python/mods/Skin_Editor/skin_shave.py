"""角色头部外层皮肤剃除与还原：另存纹理到 /Game/mc/tex + 准备兼容 InlineMaterialInstance 的持久 MID。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from . import api, i18n

SHAVE_TEX_DIR = '/Game/mc/tex'
SKIN_TEX_PARAM = '纹理贴图'
SHAVE_TAG_PREFIX = 'Mineprep.Skin.Shave'
SHAVE_TAG_MODE = 'Mineprep.Skin.ShaveMode='
SHAVE_TAG_SLOT_PREFIX = 'Mineprep.Skin.ShaveSlot.'


@dataclass(frozen=True)
class ShaveState:
    comp: object | None
    mode: str = ''
    orig_slots: tuple[tuple[int, str], ...] = ()
    can_shave: bool = False

    @property
    def is_shaved(self):
        return bool(self.orig_slots)

    @property
    def keep_front(self):
        return self.mode == 'keep_front'


def _package_path(obj) -> str:
    path = str(obj.get_path_name() or '')
    return path.rsplit('.', 1)[0] if '.' in path else path


def _read_shave_tags(comp):
    mode, slots = '', {}
    for tag in map(str, comp.component_tags):
        if tag.startswith(SHAVE_TAG_MODE):
            mode = tag[len(SHAVE_TAG_MODE):]
        elif tag.startswith(SHAVE_TAG_SLOT_PREFIX):
            idx, _, path = tag[len(SHAVE_TAG_SLOT_PREFIX):].partition('=')
            if idx.isdecimal():
                slots[int(idx)] = path
    return mode, slots


def _supports_player_uv(mesh) -> bool:
    # 一体模型可与僵尸共用骨架。只信任内置头部和加载器标记的玩家模型。
    path = _package_path(mesh)
    if path.startswith('/Game/Mineprep/生物模型rigs/Head/SKM_Head'):
        return True
    if '/Body/' in path or 'Body' in mesh.get_name().split('_'):
        return False
    tag = unreal.EditorAssetLibrary.get_metadata_tag
    mob_id = tag(mesh, 'Mineprep.MobLibrary.MobId') or tag(mesh, 'VanillaMobLoader.Name')
    return str(mob_id).casefold() in ('player', 'player_slim')


def resolve_head_skin_component(actor):
    """优先独立 Head，其次取 MC 显示身体，排除装扮和隐藏人偶。"""
    from mineprep.mob import resolve_meshes

    meshes = resolve_meshes(actor)
    return meshes.head or meshes.body


def _skin_texture(mat):
    from mineprep import material_tools

    try:
        tex = material_tools.get_material_param(mat, SKIN_TEX_PARAM)
    except ValueError:  # 多种参数类型同名，不能确定皮肤纹理。
        return None
    if isinstance(tex, unreal.Texture2D):
        w = tex.blueprint_get_size_x()
        if w >= 64 and w % 64 == 0 and tex.blueprint_get_size_y() == w:
            return tex
    return None


def read_shave_state(actor) -> ShaveState:
    """刷新面板时只检查当前材质，不加载原图或读取像素。"""
    comp = resolve_head_skin_component(actor) if actor else None
    if not comp:
        return ShaveState(None)
    mode, slots = _read_shave_tags(comp)
    mesh = comp.get_skeletal_mesh_asset()
    supported = bool(mesh and _supports_player_uv(mesh))
    can_shave = supported and any(_skin_texture(mat) for mat in comp.get_materials())
    return ShaveState(comp, mode, tuple(sorted(slots.items())), can_shave)


def _output_path(tex, pixels, keep_front):
    name = api.shaved_texture_asset_name(tex.get_name(), pixels.tobytes(), keep_front=keep_front)
    return f'{SHAVE_TEX_DIR}/{name}'


def _save_texture(asset_path, shaved_arr):
    import mineprep
    from PIL import Image

    if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        existing = unreal.load_asset(asset_path)
        if not isinstance(existing, unreal.Texture2D):
            raise RuntimeError(i18n('目标已被其他资产占用：{0}', 'Another asset occupies {0}').format(asset_path))
        return existing

    asset_name = asset_path.rsplit('/', 1)[1]

    if not unreal.EditorAssetLibrary.does_directory_exist(SHAVE_TEX_DIR):
        unreal.EditorAssetLibrary.make_directory(SHAVE_TEX_DIR)

    with tempfile.TemporaryDirectory(prefix='mineprep_shave_') as tmpdir:
        png_path = Path(tmpdir) / f'{asset_name}.png'
        Image.fromarray(shaved_arr, mode='RGBA').save(png_path, format='PNG')
        task = unreal.AssetImportTask()
        task.filename = str(png_path)
        task.destination_path = SHAVE_TEX_DIR
        task.destination_name = asset_name
        task.automated = True
        task.replace_existing = False
        task.save = False
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
        objects = list(task.get_objects() or ())
        if not objects or not isinstance(objects[0], unreal.Texture2D):
            raise RuntimeError(i18n('无法导入皮肤副本：{0}', 'Failed to import skin copy {0}').format(asset_path))
        tex = objects[0]
        tex.set_editor_properties(dict(
            srgb=True,
            compression_no_alpha=False,
            flip_green_channel=False,
            lod_group=unreal.TextureGroup.TEXTUREGROUP_WORLD,
        ))
        mineprep.prep_texture(tex)
        if not unreal.EditorAssetLibrary.save_loaded_asset(tex):
            raise RuntimeError(i18n('无法保存皮肤副本：{0}', 'Failed to save skin copy {0}').format(asset_path))
        return tex


def _expected_paths(tex, pixels, mode):
    """只接受原图或由它生成的对应模式副本，防止覆盖手动换上的皮肤。"""
    keep = mode == 'keep_front'
    result, count = api.shave_head_outer_rgba(pixels, keep_front=keep)
    paths = {_package_path(tex)}
    if count:
        paths.add(_output_path(tex, result, keep))
    # 已保存的旧版副本还清除了顶面两侧的空白区，允许这些副本恢复。
    size = pixels.shape[0] // 8
    corners = (result[:size, 4 * size:5 * size], result[:size, 7 * size:])
    if any(corner.any() for corner in corners):
        for corner in corners:
            corner[:] = 0
        paths.add(_output_path(tex, result, keep))
    return paths


def _preflight(state):
    """检查完所有原槽位再生成资产。相同的原图只读取一次。"""
    import mineprep

    comp = state.comp
    materials = comp.get_materials()
    saved = dict(state.orig_slots)
    slots, sources, expected = {}, {}, {}
    if (saved or state.mode) and (not saved or state.mode not in ('all', 'keep_front')):
        raise RuntimeError(i18n('头部外层恢复记录不完整', 'The skin restore record is incomplete'))
    for idx in saved or range(len(materials)):
        current = _skin_texture(materials[idx]) if idx < len(materials) else None
        if not current:
            if saved:
                raise RuntimeError(i18n('原皮肤材质槽 {0} 缺失或已改变', 'Skin material slot {0} is missing or has changed').format(idx))
            continue
        path = saved[idx] if saved else _package_path(current)
        if path not in sources:
            tex = unreal.load_asset(path) if path and unreal.EditorAssetLibrary.does_asset_exist(path) else None
            if not isinstance(tex, unreal.Texture2D):
                raise RuntimeError(i18n('找不到原皮肤纹理资产：{0}', 'Original skin texture not found at {0}').format(path))
            pixels = mineprep.tex_to_array(tex)
            sources[path] = tex, pixels
            if saved:
                expected[path] = _expected_paths(tex, pixels, state.mode)
        if saved and _package_path(current) not in expected[path]:
            raise RuntimeError(i18n('材质槽 {0} 已更换皮肤，请先确认原贴图：{1}',
                                    'Skin changed in slot {0}. Check the original texture at {1}').format(idx, path))
        slots[idx] = path
    return slots, sources


def _apply(comp, slots, textures, mode):
    """先构建全部材质，再一次提交组件修改。空模式表示清除恢复记录。"""
    from mineprep import create_inline_material

    tags = [t for t in comp.component_tags if not str(t).startswith(SHAVE_TAG_PREFIX)]
    if mode:
        tags.append(SHAVE_TAG_MODE + mode)
        tags.extend(f'{SHAVE_TAG_SLOT_PREFIX}{idx}={path}' for idx, path in slots.items())

    with unreal.ScopedEditorTransaction('剃除头部外层皮肤' if mode else '恢复头部外层皮肤'):
        replacements = {}
        for idx, path in slots.items():
            mat = comp.get_material(idx)
            if _skin_texture(mat) != textures[path]:
                replacements[idx] = create_inline_material(comp, mat, parameters={SKIN_TEX_PARAM: textures[path]})
        comp.modify()
        for idx, mid in replacements.items():
            comp.set_material(idx, mid)
        comp.component_tags = tags


def shave_actor_head_outer(actor, *, keep_front: bool = False) -> dict:
    """另存玩家皮肤的去外层版本。多个材质槽共享的贴图只处理和统计一次。"""
    state = read_shave_state(actor)
    if not state.can_shave:
        raise RuntimeError(i18n('请选择标准玩家模型或内置独立头部', 'Select a standard player model or a built-in head'))
    slots, sources = _preflight(state)
    textures, total = {}, 0
    for path, (tex, pixels) in sources.items():
        result, count = api.shave_head_outer_rgba(pixels, keep_front=keep_front)
        textures[path] = _save_texture(_output_path(tex, result, keep_front), result) if count else tex
        total += count

    mode = ('keep_front' if keep_front else 'all') if total else ''
    changed = bool(total or state.is_shaved)
    if changed:
        _apply(state.comp, slots, textures, mode)
    return {
        'changed': changed,
        'component': state.comp.get_name(),
        'mode': mode,
        'cleared_pixels': total,
        'textures': [_package_path(t) for t in textures.values()] if total else [],
    }


def restore_actor_head_outer(actor) -> bool:
    """所有记录均有效时恢复原贴图。恢复不受新版模型白名单限制。"""
    state = read_shave_state(actor)
    if not state.is_shaved:
        return False
    slots, sources = _preflight(state)
    _apply(state.comp, slots, {path: tex for path, (tex, _) in sources.items()}, '')
    return True
