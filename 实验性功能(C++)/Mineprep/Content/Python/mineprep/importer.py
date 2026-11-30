from pathlib import Path
import json
import math
import re
import struct

try:
    import unreal
except ModuleNotFoundError:
    from mineprep.utils import Lazy as unreal
from mineprep.math_tools import MODEL_FRAME, model_vertices_to_ue
from mineprep.prep import prep_texture, apply_mc_material_defaults, _read_png_size, _texture_animation
from mineprep.utils import warn, debug, get_tex_size, throw, dialog
from mineprep.localization import i18n


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tga", ".bmp", ".exr"}
MESH_SUFFIXES = {".fbx", ".obj", ".gltf", ".glb", ".abc", ".usd", ".usda", ".usdc"}
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_]+")
BLOCK_SIZE_CM = 100.0
MC_UNIT_TO_CM = BLOCK_SIZE_CM / 16.0
DEFAULT_GROUP_LAYER = unreal.GeometryScriptGroupLayer()
FACE_NAMES = ("north", "south", "up", "down", "west", "east")
FACE_CORNER_INDICES = {
    "north": [0, 1, 2, 3],
    "south": [5, 4, 7, 6],
    "up": [1, 0, 4, 5],
    "down": [7, 6, 2, 3],
    "west": [4, 0, 3, 7],
    "east": [1, 5, 6, 2],
}
FACE_UV_CORNER_ROLES = {
    "north": ("tl", "tr", "br", "bl"),
    "south": ("tr", "tl", "bl", "br"),
    "up": ("tr", "tl", "bl", "br"),
    "down": ("bl", "br", "tr", "tl"),
    # west/east：MC Z→UE Y 后水平方向相对 MC 观察反向，需水平翻转 U（仅换左右，不颠倒 V）
    "east": ("tr", "tl", "bl", "br"),
    "west": ("tr", "tl", "bl", "br"),
}
DOWN_FACE_UV_CORNER_ROLES = ("tl", "tr", "br", "bl")
FLUID_BLOCK_NAMES = frozenset({
    "water",
    "flowing_water",
    "lava",
    "flowing_lava",
    "bubble_column",
})
FLUID_MODEL_ALIASES = {
    "flowing_water": "water",
    "flowing_lava": "lava",
}
# 旧版方块名 → 现有 models/block 文件名
BLOCK_MODEL_ALIASES = {
    "grass_path": "dirt_path",  # 1.17+ 更名
    "grass": "short_grass",  # 1.20.3+ 短草更名（旧版植物草）
}
FLUID_TEXTURE_BY_BLOCK = {
    "water": "block/water_still",
    "flowing_water": "block/water_still",
    "lava": "block/lava_still",
    "flowing_lava": "block/lava_still",
    "bubble_column": "block/water_still",
}
FLUID_FLOW_TEXTURE_BY_BLOCK = {
    "water": "block/water_flow",
    "flowing_water": "block/water_flow",
    "lava": "block/lava_flow",
    "flowing_lava": "block/lava_flow",
    "bubble_column": "block/water_flow",
}
FLUID_HORIZONTAL_FACES = frozenset({"up", "down"})
# 顶点色 Alpha：区分面轴和顶底面锁向；RGB 保留为白色。
# UE X=东/西, UE Y=南/北(MC Z), UE Z=顶/底(MC Y)
UV_FACE_AXIS_ALPHA = {
    "east": 0.94,
    "west": 0.94,
    "north": 0.96,
    "south": 0.96,
    "up": 0.92,
    "down": 0.92,
}
UV_UNCHANGED = 0
UV_TILED = 1
UV_LOCKED = 2  # 顶底面使用 0.98；侧面与 UV_TILED 相同。
_CUBE_FACE_NAMES = frozenset(FACE_NAMES)
BASE_MATERIAL_INSTANCE_PATH = "/Game/Mineprep/材质/Core/LabPBR单面1_材质实例.LabPBR单面1_材质实例"
ANIMATED_MATERIAL_INSTANCE_PATH = "/Game/Mineprep/材质/Core/LabPBR单面2_材质实例.LabPBR单面2_材质实例"
TWO_SIDED_MATERIAL_INSTANCE_PATH = "/Game/Mineprep/材质/Core/LabPBR1_基础_材质实例.LabPBR1_基础_材质实例"
TWO_SIDED_ANIMATED_MATERIAL_INSTANCE_PATH = "/Game/Mineprep/材质/Core/LabPBR2_动画_材质实例.LabPBR2_动画_材质实例"
BASE_TEXTURE_PARAMETER_NAME = "纹理贴图"

# blockstates 中出现过 uvlock:true 的模型名（不含 .json）缓存
_UVLOCK_MODEL_NAMES_CACHE = None
# 样式 key → 已建碰撞的原型网格路径。仅当前编辑器会话有效。
_MESH_STYLE_VERSION = 4
_MESH_STYLE_CACHE = {}
COLLISION_POLICY_TAG = "Mineprep.CollisionPolicy"
SIMPLE_AND_COMPLEX_POLICY = "SimpleAndComplex"


def _get_mesh_pool():
    """获取可复用 DynamicMesh 对象池"""
    pool = unreal.GeometryScript_MeshPoolUtility.get_global_mesh_pool()
    if pool is None:
        raise RuntimeError("Failed to get global DynamicMeshPool")
    return pool


def _request_dynamic_mesh() -> unreal.DynamicMesh:
    """从对象池取出或新建 DynamicMesh"""
    mesh = _get_mesh_pool().request_mesh()
    if mesh is None:
        raise RuntimeError("DynamicMeshPool.request_mesh() returned None")
    return mesh


def _return_dynamic_mesh(mesh):
    """归还 DynamicMesh 到对象池"""
    if mesh is None:
        return
    try:
        _get_mesh_pool().return_mesh(mesh)
    except Exception:
        pass


def _as_tuple(value):
    """把标量或序列规范为 tuple"""
    if isinstance(value, tuple):
        return value
    if value is None:
        return tuple()
    return (value,)


def _extract_bool(value, default=False) -> bool:
    """从嵌套结构中提取布尔值"""
    for item in _as_tuple(value):
        if isinstance(item, bool):
            return item
    return default


def _extract_first_of_type(value, unreal_type):
    """从嵌套结构中提取首个指定 unreal 类型"""
    for item in _as_tuple(value):
        if isinstance(item, unreal_type):
            return item
    return None


def _extract_list(value):
    """从嵌套结构中提取列表"""
    for item in _as_tuple(value):
        if isinstance(item, list):
            return list(item)
        if isinstance(item, tuple):
            return list(item)
        if hasattr(item, "__iter__") and not isinstance(item, (str, bytes, bytearray)):
            try:
                return list(item)
            except TypeError:
                pass
    return []


def _asset_path(package_path, asset_name) -> str:
    """拼接 package_path 与 asset_name 得到资产路径"""
    return f"{package_path}/{asset_name}"


def _normalize_source_file(filepath) -> Path:
    """规范源文件路径为 Path"""
    source = Path(filepath).expanduser()
    if not source.exists():
        throw(f"Source file not found: {source}")
    return source.resolve()


def _resolve_import_source(filepath, category, destination_path):
    """解析文件路径或默认包中的名称，并隔离自定义命名空间的输出。"""
    source = Path(filepath).expanduser()
    name = source.stem
    if isinstance(filepath, str):
        match = re.fullmatch(r"(?:([a-z0-9_][a-z0-9_.-]*):)?([a-z0-9_-]+(?:/[a-z0-9_-]+)*)", filepath)
        if match and (match[1] or "/" not in filepath) and not source.exists():
            from mineprep.settings import paths
            namespace, relative = match[1] or "minecraft", match[2]
            folder, suffix = ("models/block", ".json") if category == "block" else ("textures/item", ".png")
            source = Path(paths.assets) / namespace / folder / (relative + suffix)
            name = relative.replace("/", "_")
            if namespace != "minecraft":
                name = namespace + "_" + name
                # 转义特殊字符，避免 a-b、a_b 等命名空间共用输出目录。
                namespace_folder = namespace.replace("_", "__").replace("-", "_h").replace(".", "_d")
                destination_path = str(destination_path).rstrip("/") + "/" + namespace_folder
    return _normalize_source_file(source), name, destination_path


def _normalize_package_path(destination_path) -> str:
    """规范 UE 包路径前缀"""
    package_path = str(destination_path).replace("\\", "/").rstrip("/")
    if not package_path.startswith("/Game"):
        raise ValueError(f"destination_path must start with /Game: {package_path}")
    if not unreal.EditorAssetLibrary.does_directory_exist(package_path):
        unreal.EditorAssetLibrary.make_directory(package_path)
    return package_path


def _sanitize_asset_name(name) -> str:
    """清理资产名为合法标识符"""
    cleaned = SAFE_NAME_RE.sub("_", str(name)).strip("_")
    return cleaned or "GeneratedAsset"


def _mc_root_path(destination_path, category) -> str:
    """按 category 得到 /Game/mc/... 根路径"""
    category = str(category).lower()
    if category not in {"block", "item"}:
        raise ValueError(f"Unknown mc category: {category}")

    base = _normalize_package_path(destination_path)
    if base.endswith(f"/{category}"):
        return base
    return _normalize_package_path(f"{base}/{category}")


def _mc_texture_path(destination_path, category) -> str:
    """贴图资产包路径"""
    return _normalize_package_path(f"{_mc_root_path(destination_path, category)}/tex")


def _mc_material_path(destination_path, category) -> str:
    """材质资产包路径"""
    return _normalize_package_path(f"{_mc_root_path(destination_path, category)}/mat")


def _mc_mesh_asset_name(name) -> str:
    """生成带 ▣ 前缀的网格资产名"""
    return f"▣{_sanitize_asset_name(name)}"


def _mc_material_asset_name(name) -> str:
    """生成带 ◉ 前缀的材质资产名"""
    name = name.replace("grass_block_side_overlay", "grass_block_overlay")
    return f"◉{_sanitize_asset_name(name)}"


def _load_asset_if_exists(asset_path, asset_type=None):
    """若资产存在则加载，否则返回 None"""
    if not unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        return None
    asset = unreal.EditorAssetLibrary.load_asset(asset_path)
    if asset is None:
        return None
    if asset_type is not None and not isinstance(asset, asset_type):
        raise RuntimeError(f"Existing asset has unexpected type: {asset_path}")
    return asset


def _make_import_task(source_file, destination_path, asset_name=None, replace_existing=True) -> unreal.AssetImportTask:
    """构造 AssetImportTask"""
    task = unreal.AssetImportTask()
    task.set_editor_property("filename", str(source_file))
    task.set_editor_property("destination_path", destination_path)
    task.set_editor_property("replace_existing", replace_existing)
    task.set_editor_property("replace_existing_settings", replace_existing)
    task.set_editor_property("automated", True)
    task.set_editor_property("save", True)
    if asset_name:
        task.set_editor_property("destination_name", asset_name)
    return task


def _run_import_task(task):
    """执行导入任务并校验结果"""
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    imported = list(task.get_objects())
    if not imported:
        raise RuntimeError(f"Import failed: {task.get_editor_property('filename')}")
    return imported


def _vector3(value) -> unreal.Vector:
    """转为 unreal.Vector"""
    if isinstance(value, unreal.Vector):
        return value
    if len(value) != 3:
        raise ValueError(f"Expected 3 values, got: {value}")
    return unreal.Vector(float(value[0]), float(value[1]), float(value[2]))


def _rotator(value) -> unreal.Rotator:
    """转为 unreal.Rotator"""
    if isinstance(value, unreal.Rotator):
        return value
    if len(value) != 3:
        raise ValueError(f"Expected 3 values, got: {value}")
    return unreal.Rotator(float(value[0]), float(value[1]), float(value[2]))


def _transform(location=(0.0, 0.0, 0.0), rotation=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)) -> unreal.Transform:
    """由 loc/rot/scale 构造 Transform"""
    return unreal.Transform(location=_vector3(location), rotation=_rotator(rotation), scale=_vector3(scale))


def _identity_transform() -> unreal.Transform:
    """单位 Transform"""
    return _transform()


def _new_dynamic_mesh() -> unreal.DynamicMesh:
    """新建空 DynamicMesh"""
    return _request_dynamic_mesh()


def _array_to_index_list(values, index_type):
    """Python 序列转为 Index 列表包装"""
    index_list = unreal.GeometryScriptIndexList()
    try:
        unreal.GeometryScript_List.convert_array_to_index_list(list(values), index_list, index_type)
        return index_list
    except TypeError:
        result = unreal.GeometryScript_List.convert_array_to_index_list(list(values), index_type)
        converted = _extract_first_of_type(result, unreal.GeometryScriptIndexList)
        if converted is None:
            raise RuntimeError("Failed to create GeometryScriptIndexList")
        return converted


def _array_to_uv_list(values):
    """Python UV 序列转为 UE UV 列表"""
    out = unreal.GeometryScriptUVList()
    try:
        result = unreal.GeometryScript_List.convert_array_to_uv_list(list(values), out)
        converted = _extract_first_of_type(result, unreal.GeometryScriptUVList)
        return converted or out
    except TypeError:
        result = unreal.GeometryScript_List.convert_array_to_uv_list(list(values))
        converted = _extract_first_of_type(result, unreal.GeometryScriptUVList)
        if converted is None:
            raise RuntimeError("Failed to create GeometryScriptUVList")
        return converted


def _index_list_to_array(index_list):
    """UE Index 列表转回 Python list"""
    out = []
    try:
        result = unreal.GeometryScript_List.convert_index_list_to_array(index_list, out)
        if out:
            return list(out)
        converted = _extract_list(result)
        if converted:
            return converted
    except TypeError:
        pass
    result = unreal.GeometryScript_List.convert_index_list_to_array(index_list)
    return _extract_list(result)


def _color_list_to_array(color_list):
    """UE Color 列表转回 Python list"""
    out = []
    try:
        result = unreal.GeometryScript_List.convert_color_list_to_array(color_list, out)
        if out:
            return list(out)
        converted = _extract_list(result)
        if converted:
            return converted
    except TypeError:
        pass
    result = unreal.GeometryScript_List.convert_color_list_to_array(color_list)
    return _extract_list(result)


def _is_square_texture(texture_asset) -> bool:
    """判断贴图是否为正方形"""
    width, height = get_tex_size(texture_asset)
    return width == height


def _material_instance_path_for_texture(texture_asset, *, two_sided=False, texture_source=None) -> str:
    """根据贴图是否为正方形选择静态或序列帧母材质（优先读取源 PNG 尺寸，避免受 UE 异步编译占位尺寸影响）。"""
    if texture_source is not None and Path(texture_source).suffix.lower() == '.png':
        width, height = _read_png_size(Path(texture_source))
        if min(width, height) <= 0:
            raise ValueError(f'Invalid PNG dimensions: {texture_source}')
        square = width == height
    else:
        square = _is_square_texture(texture_asset)
    if square:
        return TWO_SIDED_MATERIAL_INSTANCE_PATH if two_sided else BASE_MATERIAL_INSTANCE_PATH
    return TWO_SIDED_ANIMATED_MATERIAL_INSTANCE_PATH if two_sided else ANIMATED_MATERIAL_INSTANCE_PATH


def _sample_texture_alpha_mask(texture_asset, alpha_threshold=0.5, max_resolution=128, *, texture_source=None):
    """采样 alpha；超出建议上限时询问是否保留原分辨率。"""
    if texture_source is not None and Path(texture_source).suffix.lower() == '.png':
        orig_width, orig_height = _read_png_size(Path(texture_source))
    else:
        orig_width, orig_height = get_tex_size(texture_asset)

    # 保持宽高比计算超限采样尺寸；用户可选择保留原分辨率。
    width = orig_width
    height = orig_height
    if width > max_resolution or height > max_resolution:
        if width >= height:
            height = max(1, int(round(orig_height * max_resolution / orig_width)))
            width = max_resolution
        else:
            width = max(1, int(round(orig_width * max_resolution / orig_height)))
            height = max_resolution
        keep_original = dialog(
            i18n.item.resolution.title('物品轮廓分辨率', 'Item Outline Resolution'),
            i18n.item.resolution.message(
                '贴图为 {width} × {height}，超过建议上限 {limit}。\n是否按原分辨率生成模型？\n选择“否”将按 {target_width} × {target_height} 采样轮廓；贴图本身保留原分辨率。',
                'The texture is {width} × {height}, above the recommended limit of {limit}.\nGenerate the mesh at its original resolution?\nChoose No to sample the outline at {target_width} × {target_height}. The texture keeps its original resolution.',
            ).format(width=orig_width, height=orig_height, limit=max_resolution,
                     target_width=width, target_height=height),
            default=False,
        )
        if keep_original:
            width, height = orig_width, orig_height

    sample_uvs = []
    for y_index in range(height):
        for x_index in range(width):
            sample_uvs.append(
                unreal.Vector2D(
                    (float(x_index) + 0.5) / float(width),
                    1.0 - ((float(y_index) + 0.5) / float(height)),
                )
            )

    uv_list = _array_to_uv_list(sample_uvs)
    sample_options = unreal.GeometryScriptSampleTextureOptions(
        sampling_method=unreal.GeometryScriptPixelSamplingMethod.NEAREST,
        wrap=False
    )

    color_list = unreal.GeometryScript_TextureUtils.sample_texture2d_at_uv_positions(
        uv_list,
        texture_asset,
        sample_options,
    )
    colors = _color_list_to_array(color_list)
    if len(colors) < width * height:
        raise RuntimeError(f"Texture sampling returned too few colors: {len(colors)} < {width * height}")

    opaque_mask = []
    color_index = 0
    for _y_index in range(height):
        row = []
        for _x_index in range(width):
            row.append(float(colors[color_index].a) >= float(alpha_threshold))
            color_index += 1
        opaque_mask.append(row)
    return width, height, opaque_mask


def _get_polygroup_ids(mesh):
    """列出 DynamicMesh 全部 polygroup id"""
    polygroup_ids_out = unreal.GeometryScriptIndexList()
    result = unreal.GeometryScript_PolyGroups.get_polygroup_i_ds_in_mesh(mesh, DEFAULT_GROUP_LAYER, polygroup_ids_out)
    extracted = _extract_first_of_type(result, unreal.GeometryScriptIndexList)
    if extracted is not None:
        polygroup_ids_out = extracted
    return _index_list_to_array(polygroup_ids_out)


def _get_all_triangle_ids(mesh):
    """列出全部三角形 id"""
    result = unreal.GeometryScript_MeshQueries.get_all_triangle_i_ds(mesh)
    triangle_id_list = _extract_first_of_type(result, unreal.GeometryScriptIndexList)
    if triangle_id_list is None:
        for item in _as_tuple(result):
            if isinstance(item, unreal.GeometryScriptIndexList):
                triangle_id_list = item
                break
    if triangle_id_list is None:
        raise RuntimeError("Failed to query triangle IDs")
    return _index_list_to_array(triangle_id_list)


def _get_triangles_in_polygroup(mesh, polygroup_id):
    """取某 polygroup 内三角形 id"""
    triangle_ids_out = unreal.GeometryScriptIndexList()
    result = unreal.GeometryScript_PolyGroups.get_triangles_in_polygroup(
        mesh,
        DEFAULT_GROUP_LAYER,
        polygroup_id,
        triangle_ids_out,
    )
    extracted = _extract_first_of_type(result, unreal.GeometryScriptIndexList)
    if extracted is not None:
        triangle_ids_out = extracted
    return _index_list_to_array(triangle_ids_out)


def _get_triangle_normal(mesh, triangle_id) -> unreal.Vector:
    """计算三角形法线"""
    result = unreal.GeometryScript_MeshQueries.get_triangle_face_normal(mesh, triangle_id)
    normal = _extract_first_of_type(result, unreal.Vector)
    if normal is None:
        for item in _as_tuple(result):
            if isinstance(item, unreal.Vector):
                normal = item
                break
    if normal is None:
        raise RuntimeError(f"Failed to query triangle normal: {triangle_id}")
    return normal


def _set_triangle_uvs(mesh, triangle_id, uv_values, uv_set=0):
    """写入三角形 UV"""
    uv_triangle = unreal.GeometryScriptUVTriangle(uv0=uv_values[0], uv1=uv_values[1], uv2=uv_values[2])
    result = unreal.GeometryScript_UVs.set_mesh_triangle_u_vs(mesh, uv_set, triangle_id, uv_triangle)
    if isinstance(result, tuple) and not _extract_bool(result, default=True):
        raise RuntimeError(f"Failed to set triangle UVs: {triangle_id}")


def _set_material_id_on_triangles(mesh, triangle_ids, material_id):
    """批量设置三角形材质槽"""
    if not triangle_ids:
        return
    triangle_list = _array_to_index_list(triangle_ids, unreal.GeometryScriptIndexType.TRIANGLE)
    unreal.GeometryScript_Materials.set_material_id_on_triangles(mesh, triangle_list, int(material_id))


def _delete_triangles(mesh, triangle_ids):
    """删除指定三角形"""
    if not triangle_ids:
        return
    triangle_list = _array_to_index_list(triangle_ids, unreal.GeometryScriptIndexType.TRIANGLE)
    unreal.GeometryScript_MeshEdits.delete_triangles_from_mesh(mesh, triangle_list)


def _pixel_uv_rect(x_index, y_index, width, height) -> tuple[float, float, float, float]:
    """像素格子对应的 UV 矩形"""
    u_min = float(x_index) / float(width)
    u_max = float(x_index + 1) / float(width)
    v_max = 1.0 - (float(y_index) / float(height))
    v_min = 1.0 - (float(y_index + 1) / float(height))
    return u_min, v_min, u_max, v_max


def _read_jpeg_size(source) -> tuple[int, int]:
    """读取 JPEG 宽高"""
    with source.open("rb") as handle:
        if handle.read(2) != b"\xff\xd8":
            raise ValueError("Not a JPEG file")
        while True:
            marker_prefix = handle.read(1)
            if not marker_prefix:
                break
            if marker_prefix != b"\xff":
                continue
            marker = handle.read(1)
            while marker == b"\xff":
                marker = handle.read(1)
            if marker in {b"\xc0", b"\xc1", b"\xc2", b"\xc3", b"\xc5", b"\xc6", b"\xc7", b"\xc9", b"\xca", b"\xcb", b"\xcd", b"\xce", b"\xcf"}:
                handle.read(3)
                height, width = struct.unpack(">HH", handle.read(4))
                return int(width), int(height)
            length = struct.unpack(">H", handle.read(2))[0]
            handle.seek(length - 2, 1)
    raise ValueError("Could not read JPEG size")


def _image_size(source) -> tuple[int, int]:
    """按后缀读取图片宽高"""
    suffix = source.suffix.lower()
    try:
        if suffix == ".png":
            return _read_png_size(source)
        if suffix in {".jpg", ".jpeg"}:
            return _read_jpeg_size(source)
    except Exception:
        pass
    return 16, 16


def _import_texture_asset(source, texture_package_path, asset_name=None) -> unreal.Texture:
    """导入贴图资产并返回 UTexture"""
    texture_name = _sanitize_asset_name(asset_name or source.stem)
    imported = _run_import_task(_make_import_task(source, texture_package_path, texture_name))
    texture_asset = imported[0]
    prep_texture(texture_asset, detect_normal=True)
    return texture_asset


def _create_texture_material(texture_asset, destination_path, asset_name, *, two_sided=False, texture_source=None, reload=False) -> unreal.MaterialInstanceConstant:
    """为贴图创建/更新材质实例"""
    material_name = _mc_material_asset_name(asset_name)
    material_path = _asset_path(destination_path, material_name)
    material = _load_asset_if_exists(material_path, unreal.MaterialInstanceConstant)
    created = material is None
    if not created and not reload:
        return material
    base_material_path = _material_instance_path_for_texture(
        texture_asset, two_sided=two_sided, texture_source=texture_source)
    if material is None:
        material = unreal.EditorAssetLibrary.duplicate_asset(base_material_path, material_path)
        if not material:
            raise RuntimeError(f"Failed to duplicate material instance asset: {material_path}")
    else:
        parent = unreal.load_asset(base_material_path)
        if parent is None:
            raise RuntimeError(f'Failed to load material parent: {base_material_path}')
        unreal.MaterialEditingLibrary.set_material_instance_parent(material, parent)

    material = unreal.MaterialInstanceConstant.cast(material)
    if material is None:
        raise RuntimeError(f"Duplicated asset is not a MaterialInstanceConstant: {material_path}")

    unreal.MaterialEditingLibrary.set_material_instance_texture_parameter_value(
        material,
        BASE_TEXTURE_PARAMETER_NAME,
        texture_asset,
    )

    apply_mc_material_defaults(material, texture_source)
    unreal.EditorAssetLibrary.save_loaded_asset(material)
    return material


def _create_static_mesh_asset(dynamic_mesh, asset_path, materials=None, *, preserve_normals=False) -> unreal.StaticMesh:
    """由 DynamicMesh 生成 StaticMesh 资产"""
    static_mesh = _load_asset_if_exists(asset_path, unreal.StaticMesh)
    if static_mesh is None:
        create_options = unreal.GeometryScriptCreateNewStaticMeshAssetOptions()
        static_mesh, _ = unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(
            dynamic_mesh,
            asset_path,
            create_options,
        )
        if static_mesh is None:
            raise RuntimeError(f"Failed to create Static Mesh asset: {asset_path}")

    if preserve_normals:
        try:
            sm_sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
            build_settings = sm_sub.get_lod_build_settings(static_mesh, 0)
            build_settings.recompute_normals = False
            sm_sub.set_lod_build_settings(static_mesh, 0, build_settings)
        except Exception:
            pass

    copy_options = unreal.GeometryScriptCopyMeshToAssetOptions(
        replace_materials = True if materials else False,
        new_materials = list(materials) if materials else None,
        emit_transaction = False,
    )

    write_lod = unreal.GeometryScriptMeshWriteLOD()
    unreal.GeometryScript_AssetUtils.copy_mesh_to_static_mesh(dynamic_mesh, static_mesh, copy_options, write_lod)
    return static_mesh


def _infer_face_direction(mesh, polygroup_id) -> str:
    """根据法线推断 MC 方块面朝向名"""
    triangle_ids = _get_triangles_in_polygroup(mesh, polygroup_id)
    if not triangle_ids:
        raise RuntimeError(f"Polygroup has no triangles: {polygroup_id}")

    normal = _get_triangle_normal(mesh, triangle_ids[0])
    ax = abs(normal.x)
    ay = abs(normal.y)
    az = abs(normal.z)

    if az >= ax and az >= ay:
        return "up" if normal.z >= 0.0 else "down"
    if ax >= ay:
        return "east" if normal.x >= 0.0 else "west"
    return "south" if normal.y >= 0.0 else "north"


def _rotate_uv(u_value, v_value, rotation_deg) -> tuple[float, float]:
    """旋转 UV 坐标（度）"""
    turns = (int(rotation_deg) // 90) % 4
    for _ in range(turns):
        u_value, v_value = v_value, 1.0 - u_value
    return u_value, v_value


def _resolve_face_uv_rect(face_name, face_uv, bounds_from, bounds_to):
    """解析模型 face.uv 为 UV 矩形"""
    if face_uv is not None:
        return [float(face_uv[0]), float(face_uv[1]), float(face_uv[2]), float(face_uv[3])]

    if face_name in {"north", "south"}:
        return [bounds_from[0], 16 - bounds_to[1], bounds_to[0], 16 - bounds_from[1]]
    if face_name in {"west", "east"}:
        return [bounds_from[2], 16 - bounds_to[1], bounds_to[2], 16 - bounds_from[1]]
    if face_name in {"up", "down"}:
        return [bounds_from[0], bounds_from[2], bounds_to[0], bounds_to[2]]
    return [0.0, 0.0, 16.0, 16.0]


def _compute_face_uv_corners(face_name, face_uv, bounds_from, bounds_to, uv_rotation_deg=0, use_down_winding=False):
    """计算面四个角的 UV 坐标"""
    u_min, v_min, u_max, v_max = _resolve_face_uv_rect(face_name, face_uv, bounds_from, bounds_to)

    # MC 与 UE 均使用 V=0 在贴图顶部的约定，直接按角点映射，无需 Blender 镜像。
    corner_uvs = {
        "tl": unreal.Vector2D(u_min / 16.0, v_min / 16.0),
        "tr": unreal.Vector2D(u_max / 16.0, v_min / 16.0),
        "br": unreal.Vector2D(u_max / 16.0, v_max / 16.0),
        "bl": unreal.Vector2D(u_min / 16.0, v_max / 16.0),
    }

    if use_down_winding:
        role_order = DOWN_FACE_UV_CORNER_ROLES
    else:
        role_order = FACE_UV_CORNER_ROLES[face_name]

    uv_turn = (int(uv_rotation_deg) // 90) % 4
    return [corner_uvs[role_order[(index + uv_turn) % 4]] for index in range(4)]


def _position_key(position, precision=4) -> tuple[float, float, float]:
    """顶点位置量化为可哈希键"""
    return (
        round(float(position.x), precision),
        round(float(position.y), precision),
        round(float(position.z), precision),
    )


def _get_triangle_positions(mesh, triangle_id):
    """读取三角形三个顶点坐标"""
    result = unreal.GeometryScript_MeshQueries.get_triangle_positions(mesh, triangle_id)
    positions = [item for item in _as_tuple(result) if isinstance(item, unreal.Vector)]
    if len(positions) != 3:
        raise RuntimeError(f"Failed to query triangle positions: {triangle_id}")
    return positions


def _set_uv_corners_on_triangles(mesh, triangle_ids, vertices, uv_corners):
    """按角点映射给三角形写 UV"""
    uv_by_position = {}
    for vertex, uv_value in zip(vertices, uv_corners):
        uv_by_position[_position_key(vertex)] = uv_value

    for triangle_id in triangle_ids:
        triangle_positions = _get_triangle_positions(mesh, triangle_id)
        triangle_uvs = []
        for position in triangle_positions:
            uv_value = uv_by_position.get(_position_key(position))
            if uv_value is None:
                raise RuntimeError(f"Failed to match triangle UV for triangle {triangle_id}")
            triangle_uvs.append(uv_value)
        _set_triangle_uvs(mesh, triangle_id, triangle_uvs)


def _append_quad_with_uvs(mesh, vertices, uv_corners, material_id=0):
    """追加四边形并设置 UV；返回新三角形 id 列表"""
    existing_triangle_ids = set(_get_all_triangle_ids(mesh))

    primitive_options = unreal.GeometryScriptPrimitiveOptions()
    primitive_options.polygroup_mode = unreal.GeometryScriptPrimitivePolygroupMode.PER_FACE
    primitive_options.material_id = int(material_id)
    primitive_options.uv_mode = unreal.GeometryScriptPrimitiveUVMode.UNIFORM

    unreal.GeometryScript_Primitives.append_triangulated_polygon3d(
        mesh,
        primitive_options,
        _identity_transform(),
        list(vertices),
    )

    triangle_ids = [triangle_id for triangle_id in _get_all_triangle_ids(mesh) if triangle_id not in existing_triangle_ids]
    if not triangle_ids:
        raise RuntimeError("Failed to identify appended quad triangles")

    unreal.GeometryScript_UVs.set_num_uv_sets(mesh, 1)
    _set_uv_corners_on_triangles(mesh, triangle_ids, vertices, uv_corners)
    if int(material_id) > 0:
        _set_material_id_on_triangles(mesh, triangle_ids, material_id)
    return triangle_ids


def _blockstates_dir(models_dir=None) -> Path:
    """由 models/block 推导同级 blockstates 目录"""
    if models_dir is None:
        from mineprep.settings import paths
        configured = getattr(paths, "blockstates", None)
        if configured:
            return Path(configured)
        models_dir = Path(paths.blocks)
    models_dir = Path(models_dir)
    # .../models/block → .../blockstates
    if models_dir.name == "block" and models_dir.parent.name == "models":
        return models_dir.parent.parent / "blockstates"
    return models_dir.parent / "blockstates"


def _model_stem_from_blockstate_ref(model_ref) -> str:
    """minecraft:block/oak_stairs → oak_stairs"""
    ref = str(model_ref).replace("\\", "/")
    if ":" in ref:
        ref = ref.split(":", 1)[1]
    return Path(ref).name


def _collect_uvlock_model_names(blockstates_dir) -> frozenset:
    """扫描 blockstates：任意变体 uvlock:true 所引用的模型名集合"""
    names = set()
    root = Path(blockstates_dir)
    if not root.is_dir():
        return frozenset()

    def walk(node):
        if isinstance(node, dict):
            if node.get("uvlock") is True and "model" in node:
                names.add(_model_stem_from_blockstate_ref(node["model"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for path in root.glob("*.json"):
        try:
            with path.open("r", encoding="utf-8-sig") as handle:
                walk(json.load(handle))
        except (OSError, json.JSONDecodeError):
            continue
    return frozenset(names)


def _get_uvlock_model_names() -> frozenset:
    """懒加载并缓存有 uvlock 的模型名"""
    global _UVLOCK_MODEL_NAMES_CACHE
    if _UVLOCK_MODEL_NAMES_CACHE is None:
        _UVLOCK_MODEL_NAMES_CACHE = _collect_uvlock_model_names(_blockstates_dir())
        unreal.log(f"uvlock models cached: {len(_UVLOCK_MODEL_NAMES_CACHE)}")
    return _UVLOCK_MODEL_NAMES_CACHE


def _model_uses_uvlock(model_name) -> bool:
    """该模型是否在任一 blockstate 变体中使用 uvlock"""
    stem = _sanitize_asset_name(str(model_name).lower().replace("minecraft:", ""))
    if stem.endswith(".json"):
        stem = stem[:-5]
    return stem in _get_uvlock_model_names()


def _is_leaves_model(model_name) -> bool:
    """树叶补偿缩放，但顶底面方向随模型。"""
    stem = _sanitize_asset_name(str(model_name).lower().replace("minecraft:", ""))
    if stem.endswith(".json"):
        stem = stem[:-5]
    return stem.endswith("_leaves") or stem == "leaves"


def _element_is_full_cube(element) -> bool:
    """单个 element 是否为 0~16 且含六面的完整正方体"""
    if float((element.get("rotation") or {}).get("angle", 0)) != 0:
        return False
    frm = element.get("from")
    to = element.get("to")
    if not frm or not to or len(frm) != 3 or len(to) != 3:
        return False
    try:
        if any(abs(float(frm[i]) - 0.0) > 1e-6 for i in range(3)):
            return False
        if any(abs(float(to[i]) - 16.0) > 1e-6 for i in range(3)):
            return False
    except (TypeError, ValueError):
        return False
    faces = element.get("faces") or {}
    return _CUBE_FACE_NAMES.issubset(faces.keys())


def _model_data_is_full_cube(model_data) -> bool:
    """合并 parent 后的模型是否含完整正方体（可有 overlay 等额外 element）"""
    elements = model_data.get("elements") or []
    return any(_element_is_full_cube(el) for el in elements)


def _model_is_simple_cube(model_data) -> bool:
    """六面完整正方体且所有元素均在 0~16 方块盒内（适合直接用单个盒体碰撞并锁定 SimpleAndComplex）。"""
    elements = model_data.get("elements") or []
    if not _model_data_is_full_cube(model_data):
        return False
    eps = 0.01
    for el in elements:
        lo = el.get("from")
        hi = el.get("to")
        if not lo or not hi or len(lo) != 3 or len(hi) != 3:
            return False
        if any(float(v) < -eps or float(v) > 16.0 + eps for v in (*lo, *hi)):
            return False
    return True


def _mesh_selection_from_triangles(mesh, triangle_ids):
    """三角形 ID → GeometryScriptMeshSelection"""
    result = unreal.GeometryScript_MeshSelection.convert_index_array_to_mesh_selection(
        mesh,
        list(triangle_ids),
        unreal.GeometryScriptMeshSelectionType.TRIANGLES,
    )
    selection = _extract_first_of_type(result, unreal.GeometryScriptMeshSelection)
    if selection is None:
        if isinstance(result, (tuple, list)) and len(result) >= 2:
            selection = result[1] if isinstance(result[1], unreal.GeometryScriptMeshSelection) else result[0]
        else:
            selection = result
    if not isinstance(selection, unreal.GeometryScriptMeshSelection):
        raise RuntimeError(f"Failed to build mesh selection for uvlock colors: {type(result)}")
    return selection


def _apply_uv_vertex_colors(mesh, triangles_by_alpha):
    """按轴向写入顶点色 Alpha（create_color_seam 避免邻面串色）。
    triangles_by_alpha: {0.92|0.94|0.96|0.98: [triangle_id, ...]}
    """
    for alpha, triangle_ids in triangles_by_alpha.items():
        if not triangle_ids:
            continue
        selection = _mesh_selection_from_triangles(mesh, triangle_ids)
        unreal.GeometryScript_VertexColors.set_mesh_selection_vertex_color(
            mesh,
            selection,
            unreal.LinearColor(1.0, 1.0, 1.0, float(alpha)),
            unreal.GeometryScriptColorFlags(),
            create_color_seam=True,
        )


def _local_assets_dir(model_path) -> Path | None:
    """模型文件自身的 assets 目录；不在资源包内时返回 None。"""
    for parent in Path(model_path).parents:
        if parent.name == "assets":
            return parent
    return None


def _with_suffix_if_missing(path: Path, suffix: str) -> Path:
    if path.suffix:
        return path
    return path.with_suffix(suffix)


def _namespaced_resource(model_path, namespace, category, relative, suffix) -> Path:
    """先找模型自己的资源包，文件不存在时回退到 paths.assets。"""
    from mineprep.settings import paths

    relative = str(relative).strip("/")
    candidates = []
    local_assets = _local_assets_dir(model_path)
    if local_assets is not None:
        candidates.append(local_assets / namespace / category / relative)
    default = Path(paths.assets) / namespace / category / relative
    if not candidates or candidates[0] != default:
        candidates.append(default)

    chosen = None
    for candidate in candidates:
        chosen = _with_suffix_if_missing(candidate, suffix)
        if chosen.exists():
            return chosen.resolve()
    return chosen.resolve()


def _resolve_model_reference(model_path, model_ref):
    """解析 parent/模型相对引用路径"""
    if model_ref.startswith("."):
        return (model_path.parent / model_ref).with_suffix(".json").resolve()
    if ":" in model_ref:
        namespace, relative_path = model_ref.split(":", 1)
    else:
        namespace, relative_path = "minecraft", model_ref
    return _namespaced_resource(model_path, namespace, "models", relative_path, ".json")


def _unwrap_texture_value(texture_value):
    """提取贴图路径字符串（兼容 MC 26.1+ 的 {"sprite": "...", "force_translucent": bool} 字典格式）。"""
    if isinstance(texture_value, dict):
        sprite = texture_value.get("sprite")
        if not isinstance(sprite, str) or not sprite:
            raise RuntimeError(f"Invalid texture sprite object: {texture_value}")
        return sprite
    if isinstance(texture_value, str):
        return texture_value
    raise RuntimeError(f"Unsupported texture value type: {type(texture_value).__name__}")


def _normalize_texture_path(path) -> str:
    """规范纹理引用路径字符串"""
    path = str(path).replace("\\", "/")
    if path.startswith("#"):
        path = path[1:]
    path = path.replace("/./", "/")
    if path.startswith("./"):
        path = path[2:]
    while "//" in path:
        path = path.replace("//", "/")
    if path.lower().endswith(".png"):
        path = path[:-4]
    parts = [part for part in path.split("/") if part and part != ".."]
    path = "/".join(parts)
    if path.startswith("textures/"):
        path = path[9:]
    if path.startswith("/"):
        path = path[1:]
    return path


def _resolve_texture_key(textures, texture_key, visited=None):
    """递归解析 #texture 键引用"""
    if visited is None:
        visited = set()

    key = texture_key[1:] if str(texture_key).startswith("#") else str(texture_key)
    if key in visited:
        raise RuntimeError(f"Texture recursion on key '{key}'")
    visited.add(key)

    if key not in textures:
        return key

    value = _unwrap_texture_value(textures[key])
    if value.startswith("#"):
        return _resolve_texture_key(textures, value, visited)
    return value


def _resolve_texture_reference(model_path, textures, texture_key):
    """把纹理键解析为磁盘文件路径。相对路径不回退；命名空间路径回退到 paths.assets。"""
    raw_ref = _resolve_texture_key(textures, texture_key)
    is_relative = raw_ref.startswith(".")
    texture_ref = _normalize_texture_path(raw_ref)

    if is_relative:
        return _with_suffix_if_missing(Path(model_path).parent / texture_ref, ".png").resolve()

    if ":" in texture_ref:
        namespace, relative_path = texture_ref.split(":", 1)
    else:
        namespace, relative_path = "minecraft", texture_ref
    return _namespaced_resource(model_path, namespace, "textures", relative_path, ".png")


def _load_mc_model(model_path):
    """加载并合并 parent 的 MC JSON 模型"""
    with model_path.open("r", encoding="utf-8-sig") as handle:
        model_data = json.load(handle)

    result = {
        "parent": model_data.get("parent"),
        "textures": {},
        "elements": None,
    }

    parent_ref = model_data.get("parent")
    if parent_ref and parent_ref not in {"builtin/generated", "item/generated", "builtin/entity"}:
        parent_data = _load_mc_model(_resolve_model_reference(model_path, parent_ref))
        result["textures"].update(parent_data.get("textures") or {})
        result["elements"] = parent_data.get("elements")
        if result["parent"] is None:
            result["parent"] = parent_data.get("parent")

    result["textures"].update(model_data.get("textures") or {})
    if model_data.get("elements") is not None:
        result["elements"] = model_data.get("elements")

    return result


def _mc_rotate_point_raw(mc_pos, origin, axis, angle_deg):
    """按 MC 元素旋转绕轴旋转点"""
    axis_index = ord(str(axis).lower()) - ord("x")
    position = [float(mc_pos[0]), float(mc_pos[1]), float(mc_pos[2])]
    pivot = [float(origin[0]), float(origin[1]), float(origin[2])]
    angle_rad = -math.radians(float(angle_deg))

    axis_a = position[(1 + axis_index) % 3]
    axis_b = position[(2 + axis_index) % 3]
    axis_c = position[(3 + axis_index) % 3]
    pivot_a = pivot[(1 + axis_index) % 3]
    pivot_b = pivot[(2 + axis_index) % 3]

    rotated = [0.0, 0.0, 0.0]
    rotated[(1 + axis_index) % 3] = math.cos(angle_rad) * (axis_a - pivot_a) + (axis_b - pivot_b) * math.sin(angle_rad) + pivot_a
    rotated[(2 + axis_index) % 3] = -math.sin(angle_rad) * (axis_a - pivot_a) + math.cos(angle_rad) * (axis_b - pivot_b) + pivot_b
    rotated[(3 + axis_index) % 3] = axis_c
    return rotated


def _mc_rescale_point_raw(mc_pos, origin, axis, angle_deg):
    """按 MC rescale 规则缩放点"""
    axis_index = ord(str(axis).lower()) - ord("x")
    position = [float(mc_pos[0]), float(mc_pos[1]), float(mc_pos[2])]
    pivot = [float(origin[0]), float(origin[1]), float(origin[2])]
    cos_angle = math.cos(math.radians(abs(float(angle_deg))))
    if cos_angle < 1e-6:
        return position

    factor = 1.0 / cos_angle
    scaled = list(position)
    for index in range(3):
        if index != axis_index:
            scaled[index] = pivot[index] + (position[index] - pivot[index]) * factor
    return scaled


def _build_element_corners(bounds_from, bounds_to, rotation=None):
    """由 from/to/rotation 生成元素 8 角点"""
    if rotation is None:
        rotation = {"angle": 0, "axis": "y", "origin": [8, 8, 8]}

    origin = rotation.get("origin", [8, 8, 8])
    axis = rotation.get("axis", "y")
    angle = float(rotation.get("angle", 0))
    rescale = bool(rotation.get("rescale", False))

    mc_corner_specs = [
        [bounds_from[0], bounds_to[1], bounds_from[2]],
        [bounds_to[0], bounds_to[1], bounds_from[2]],
        [bounds_to[0], bounds_from[1], bounds_from[2]],
        [bounds_from[0], bounds_from[1], bounds_from[2]],
        [bounds_from[0], bounds_to[1], bounds_to[2]],
        [bounds_to[0], bounds_to[1], bounds_to[2]],
        [bounds_to[0], bounds_from[1], bounds_to[2]],
        [bounds_from[0], bounds_from[1], bounds_to[2]],
    ]

    corners = []
    for spec in mc_corner_specs:
        position = [float(spec[0]), float(spec[1]), float(spec[2])]
        if angle != 0.0:
            position = _mc_rotate_point_raw(position, origin, axis, angle)
            if rescale:
                position = _mc_rescale_point_raw(position, origin, axis, angle)
        corners.append(position)
    return [unreal.Vector(*map(float, p)) for p in model_vertices_to_ue(corners)]


def _mc_to_ue_dimensions(bounds_from, bounds_to) -> tuple[float, float, float]:
    """元素尺寸转 UE 厘米"""
    return (
        max((float(bounds_to[0]) - float(bounds_from[0])) * MC_UNIT_TO_CM, 0.01),
        max((float(bounds_to[2]) - float(bounds_from[2])) * MC_UNIT_TO_CM, 0.01),
        max((float(bounds_to[1]) - float(bounds_from[1])) * MC_UNIT_TO_CM, 0.01),
    )


def _build_item_dynamic_mesh(width_cm, height_cm, thickness_cm, opaque_mask) -> unreal.DynamicMesh:
    """按像素保留轮廓和 UV，一次提交全部顶点、三角形和属性。"""
    pixel_height = len(opaque_mask)
    pixel_width = len(opaque_mask[0]) if pixel_height else 0
    if pixel_width <= 0 or pixel_height <= 0:
        raise RuntimeError("Item texture has invalid dimensions")

    half_thickness = max(float(thickness_cm), 0.1) * 0.5
    pixel_width_cm = float(width_cm) / pixel_width
    pixel_height_cm = float(height_cm) / pixel_height
    half_width_cm = float(width_cm) * 0.5
    half_height_cm = float(height_cm) * 0.5
    vertices, triangles, normals, uv0 = [], [], [], []

    def quad(points, normal, uv_rect, uv_order=(0, 1, 2, 3)):
        offset = len(vertices)
        vertices.extend(unreal.Vector(*point) for point in points)
        normals.extend([unreal.Vector(*normal)] * 4)
        u_min, v_min, u_max, v_max = uv_rect
        corners = ((u_min, v_max), (u_max, v_max), (u_max, v_min), (u_min, v_min))
        uv0.extend(unreal.Vector2D(*corners[i]) for i in uv_order)
        triangles.extend((unreal.IntVector(offset, offset + 1, offset + 2),
                          unreal.IntVector(offset, offset + 2, offset + 3)))

    for y, row in enumerate(opaque_mask):
        for x, opaque in enumerate(row):
            if not opaque:
                continue
            x0 = -half_width_cm + x * pixel_width_cm
            x1 = x0 + pixel_width_cm
            y1 = half_height_cm - y * pixel_height_cm
            y0 = y1 - pixel_height_cm
            front, back = half_thickness, -half_thickness
            uv = _pixel_uv_rect(x, y, pixel_width, pixel_height)

            quad(((x0, y1, front), (x1, y1, front), (x1, y0, front), (x0, y0, front)),
                 (0, 0, 1), uv)
            quad(((x0, y0, back), (x1, y0, back), (x1, y1, back), (x0, y1, back)),
                 (0, 0, -1), uv)
            if x == 0 or not row[x - 1]:
                quad(((x0, y1, back), (x0, y1, front), (x0, y0, front), (x0, y0, back)),
                     (-1, 0, 0), uv)
            if x + 1 == pixel_width or not row[x + 1]:
                quad(((x1, y0, back), (x1, y0, front), (x1, y1, front), (x1, y1, back)),
                     (1, 0, 0), uv, (2, 3, 0, 1))
            if y == 0 or not opaque_mask[y - 1][x]:
                quad(((x1, y1, back), (x1, y1, front), (x0, y1, front), (x0, y1, back)),
                     (0, 1, 0), uv, (1, 2, 3, 0))
            if y + 1 == pixel_height or not opaque_mask[y + 1][x]:
                quad(((x0, y0, front), (x1, y0, front), (x1, y0, back), (x0, y0, back)),
                     (0, -1, 0), uv)

    buffers = unreal.GeometryScriptSimpleMeshBuffers(
        vertices=vertices, triangles=triangles, normals=normals, uv0=uv0,
        vertex_colors=[unreal.LinearColor(1, 1, 1, 1)] * len(vertices))
    mesh = _new_dynamic_mesh()
    try:
        unreal.GeometryScript_MeshEdits.append_buffers_to_mesh(mesh, buffers, material_id=0)
        if mesh.get_triangle_count() != len(triangles):
            raise RuntimeError("Item mesh buffer submission was incomplete")
        return mesh
    except Exception:
        _return_dynamic_mesh(mesh)
        raise


def _material_context_for_texture(texture_cache, material_cache, texture_source, texture_package, material_package, *, two_sided=False, reload=False):
    """缓存并返回贴图对应的材质上下文"""
    texture_key = str(texture_source).lower()
    if texture_key not in texture_cache:
        texture_cache[texture_key] = _import_texture_asset(texture_source, texture_package, texture_source.stem)
    if texture_key not in material_cache:
        material_cache[texture_key] = _create_texture_material(
            texture_cache[texture_key],
            material_package,
            texture_source.stem,
            two_sided=two_sided,
            texture_source=texture_source,
            reload=reload,
        )
    return texture_cache[texture_key], material_cache[texture_key]


def _is_fluid_block_name(name) -> bool:
    """判断方块名是否为流体"""
    return str(name).lower().replace("minecraft:", "") in FLUID_BLOCK_NAMES


def resolve_block_json_path(block_name, models_dir=None) -> Path:
    """按方块名解析 models 目录下的 JSON 模型路径，支持旧名/流体别名与 pane→玻璃回退"""
    if models_dir is None:
        from mineprep.settings import paths
        models_dir = Path(paths.blocks)

    stem = _sanitize_asset_name(str(block_name).lower().replace("minecraft:", ""))
    candidates = [stem]
    if stem.endswith("_pane"):
        candidates.append(stem[:-5])
    for alias_map in (BLOCK_MODEL_ALIASES, FLUID_MODEL_ALIASES):
        alias = alias_map.get(stem)
        if alias:
            candidates.append(alias)

    for candidate in candidates:
        path = Path(models_dir) / f"{candidate}.json"
        if path.exists():
            return path.resolve()
    return None


def get_all_blocks(filter=''):
    """返回 models/block 下现有 JSON 方块名（无 .json 后缀）。

    filter 为正则，匹配方块名；空字符串返回全部，按字母序。
    """
    from mineprep.settings import paths
    names = sorted(path.stem for path in Path(paths.blocks).glob('*.json'))
    if filter:
        pattern = re.compile(filter)
        names = [name for name in names if pattern.search(name)]
    return names


def _fluid_height_ratio(level) -> float:
    """流体 level 转为高度比例"""
    level = int(level)
    if level <= 0:
        return 1.0
    if level >= 8:
        return 1.0
    return max(0.125, (8 - level) / 9.0)


def _resolve_fluid_texture_path(model_path, model_data, block_name, flow=False):
    """解析流体 still/flow 贴图路径"""
    textures = model_data.get("textures") or {}
    if not flow:
        particle = textures.get("particle")
        if particle is not None:
            try:
                return _resolve_texture_reference(model_path, textures, "particle")
            except Exception:
                pass

    lookup = FLUID_FLOW_TEXTURE_BY_BLOCK if flow else FLUID_TEXTURE_BY_BLOCK
    fallback = lookup.get(str(block_name).lower().replace("minecraft:", ""))
    if fallback:
        return _resolve_texture_reference(model_path, {"fluid": fallback}, "fluid")
    return None


def _fluid_flow_texture_path(still_texture_path) -> Path:
    """由 still 贴图路径推导 flow 贴图"""
    still_path = Path(still_texture_path)
    flow_path = still_path.with_name(still_path.stem.replace("_still", "_flow") + still_path.suffix)
    if flow_path.exists():
        return flow_path.resolve()
    return still_path.resolve()


def _q(value) -> float:
    """样式 key 用的浮点量化"""
    return round(float(value), 4)


def _quant3(values) -> tuple:
    """三维坐标量化"""
    return (_q(values[0]), _q(values[1]), _q(values[2]))


def _rotation_key(rotation):
    """角度为 0 的旋转不进入样式 key"""
    if not rotation:
        return None
    try:
        angle = float(rotation.get("angle", 0) or 0)
    except (TypeError, ValueError):
        angle = 0.0
    if angle == 0.0:
        return None
    origin = rotation.get("origin", [8, 8, 8])
    return (
        str(rotation.get("axis", "y")).lower(),
        _q(angle),
        _quant3(origin),
        bool(rotation.get("rescale", False)),
    )


def _uv_key(uv_corners) -> tuple:
    """四个 UV 角点量化"""
    return tuple((_q(uv.x), _q(uv.y)) for uv in uv_corners)


def _style_key(collected, *, bevel=0.0) -> tuple:
    """几何样式 key。不含贴图路径和方块名。"""
    if collected[0] == "fluid":
        return (_MESH_STYLE_VERSION, MODEL_FRAME, "fluid", _q(collected[1]))
    _, uv_mode, faces = collected
    base = (
        _MESH_STYLE_VERSION,
        MODEL_FRAME,
        uv_mode,
        tuple(
            (face["from"], face["to"], face["rotation"], face["face_name"], _uv_key(face["uv_corners"]), face["slot"])
            for face in faces
        ),
    )
    if bevel > 0.0:
        return (*base, "bevel", _q(bevel))
    return base


def _texture_files_in_slot_order(faces) -> list:
    """按槽位第一次出现的顺序收集贴图"""
    files = []
    seen = set()
    for face in faces:
        key = str(face["texture_file"]).lower()
        if key in seen:
            continue
        seen.add(key)
        files.append(face["texture_file"])
    return files


def _materials_for_files(texture_files, destination_path, category="block", *, two_sided=False, reload=False) -> list:
    """按槽位顺序创建材质；已有贴图沿用现有导入缓存"""
    texture_package = _mc_texture_path(destination_path, category)
    material_package = _mc_material_path(destination_path, category)
    if two_sided:
        # 双面材质单独存放在 two_sided 子目录，同时保留原材质名以便匹配染色表
        material_package = _normalize_package_path(material_package + "/two_sided")
    imported_textures = {}
    created_materials = {}
    materials = []
    for texture_file in texture_files:
        _, material_asset = _material_context_for_texture(
            imported_textures,
            created_materials,
            texture_file,
            texture_package,
            material_package,
            two_sided=two_sided,
            reload=reload,
        )
        materials.append(material_asset)
    return materials


def _remember_style(style_key, asset_path, saved) -> None:
    """成功保存后记下该样式的原型路径"""
    if style_key is not None and saved:
        _MESH_STYLE_CACHE[style_key] = asset_path


def _clone_styled_mesh(style_key, target_path, materials, *, simple_cube=False, bevel=0.0):
    """复制同一样式的原型网格并换材质。失败时返回 None，由调用方改为新建。"""
    proto = _MESH_STYLE_CACHE.get(style_key)
    if not proto or not unreal.EditorAssetLibrary.does_asset_exist(proto):
        if proto:
            _MESH_STYLE_CACHE.pop(style_key, None)
        return None
    try:
        mesh = unreal.EditorAssetLibrary.duplicate_asset(proto, target_path)
    except Exception as exc:
        warn(f"复制方块网格失败: {proto}", exc)
        return None
    if not isinstance(mesh, unreal.StaticMesh):
        return None
    for index, material in enumerate(materials):
        mesh.set_material(index, material)
    unreal.EditorAssetLibrary.set_metadata_tag(mesh, 'MineprepModelFrame', MODEL_FRAME)
    unreal.EditorAssetLibrary.set_metadata_tag(mesh, 'MineprepMeshStyleVersion', str(_MESH_STYLE_VERSION))
    if simple_cube:
        unreal.EditorAssetLibrary.set_metadata_tag(mesh, COLLISION_POLICY_TAG, SIMPLE_AND_COMPLEX_POLICY)
    if bevel > 0.0:
        from mineprep.bevel import BEVEL_META_WIDTH
        unreal.EditorAssetLibrary.set_metadata_tag(mesh, BEVEL_META_WIDTH, f'{float(bevel):.4g}')
    unreal.EditorAssetLibrary.save_loaded_asset(mesh)
    unreal.log(f"import_block (json): duplicated style from {proto}")
    return mesh


def _append_block_face(mesh, face_name, face_vertices, uv_corners, material_index, uv_mode, uv_tris_by_alpha):
    """写入一个面，并按缩放／锁向策略记录顶点色三角形。"""
    triangle_ids = _append_quad_with_uvs(mesh, face_vertices, uv_corners, material_index)
    if uv_mode != UV_UNCHANGED:
        alpha = UV_FACE_AXIS_ALPHA.get(face_name)
        if alpha is not None:
            if uv_mode == UV_LOCKED and face_name in FLUID_HORIZONTAL_FACES:
                alpha = 0.98
            uv_tris_by_alpha[alpha].extend(triangle_ids)


def _finish_uv_colors(mesh, uv_tris_by_alpha):
    """有轴向标记时写入顶点色"""
    if any(uv_tris_by_alpha.values()):
        _apply_uv_vertex_colors(mesh, uv_tris_by_alpha)


def _fluid_dynamic_mesh(height_ratio):
    """按高度构建流体 DynamicMesh。水平面用槽 0，侧面用槽 1。"""
    bounds_from = [0.0, 0.0, 0.0]
    bounds_to = [16.0, 16.0 * height_ratio, 16.0]
    full_face_uv = [0.0, 0.0, 16.0, 16.0]
    target_mesh = _new_dynamic_mesh()
    uv_tris_by_alpha = {0.92: [], 0.94: [], 0.96: [], 0.98: []}
    corners = _build_element_corners(bounds_from, bounds_to, None)
    for face_name in FACE_NAMES:
        material_index = 0 if face_name in FLUID_HORIZONTAL_FACES else 1
        use_down_winding = face_name == "down"
        face_indices = list(FACE_CORNER_INDICES[face_name])
        if use_down_winding:
            face_indices.reverse()
        face_vertices = [corners[index] for index in face_indices]
        uv_corners = _compute_face_uv_corners(
            face_name,
            full_face_uv,
            bounds_from,
            bounds_to,
            0,
            use_down_winding=use_down_winding,
        )
        _append_block_face(target_mesh, face_name, face_vertices, uv_corners, material_index, UV_LOCKED, uv_tris_by_alpha)
    _finish_uv_colors(target_mesh, uv_tris_by_alpha)
    return target_mesh


def _face_uv_alpha(face_name, uv_mode) -> float:
    """计算方块单面在当前 uv_mode 下的顶点色 Alpha 编码（与 _append_block_face 一致）。"""
    if uv_mode == UV_UNCHANGED:
        return 1.0
    alpha = UV_FACE_AXIS_ALPHA.get(face_name)
    if alpha is None:
        return 1.0
    if uv_mode == UV_LOCKED and face_name in FLUID_HORIZONTAL_FACES:
        return 0.98
    return float(alpha)


def _append_beveled_block_element(target_mesh, elem_faces, bevel_cm, uv_mode) -> bool:
    """将完整 6 面方块 element 以微倒角水密盒写入 DynamicMesh；非 6 面或退化盒返回 False。"""
    from mineprep.bevel import _extract_box_from_triangles, bevel_box

    if len(elem_faces) != 6 or len({f["face_name"] for f in elem_faces}) != 6:
        return False

    raw_pos, raw_uv, raw_tris = [], [], []
    face_meta_by_normal_key = {}
    tex_size = _image_size(elem_faces[0]["texture_file"])

    for face in elem_faces:
        base = len(raw_pos)
        verts = face["vertices"]
        uvs = face["uv_corners"]
        pts = [(float(v.x), float(v.y), float(v.z)) for v in verts]
        uv_pts = [(float(u.x), float(u.y)) for u in uvs]
        raw_pos.extend(pts)
        raw_uv.extend(uv_pts)
        # UE left-handed quad winding has (p1-p0)x(p2-p0) pointing inward; flip to right-handed
        # CCW for _extract_box_from_triangles / bevel_box, then flip back on submission.
        raw_tris.append((base, base + 2, base + 1))
        raw_tris.append((base, base + 3, base + 2))
        e1 = (pts[2][0] - pts[0][0], pts[2][1] - pts[0][1], pts[2][2] - pts[0][2])
        e2 = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1], pts[1][2] - pts[0][2])
        nx = e1[1] * e2[2] - e1[2] * e2[1]
        ny = e1[2] * e2[0] - e1[0] * e2[2]
        nz = e1[0] * e2[1] - e1[1] * e2[0]
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl < 1e-9:
            return False
        face_alpha = _face_uv_alpha(face["face_name"], uv_mode)
        face_meta_by_normal_key[(round(nx / nl, 2), round(ny / nl, 2), round(nz / nl, 2))] = (
            int(face["slot"]),
            face_alpha,
        )

    spec = _extract_box_from_triangles(raw_tris, raw_pos, raw_uv)
    if spec is None:
        return False
    center, axes, half_extents, face_quads = spec
    if min(half_extents) <= bevel_cm * 1.25:
        return False

    tagged_quads = {}
    for (axis, sign), (q_pos, q_uv, _extra) in face_quads.items():
        n = tuple(axes[axis][k] * sign for k in range(3))
        nkey = (round(n[0], 2), round(n[1], 2), round(n[2], 2))
        meta = face_meta_by_normal_key.get(nkey)
        if meta is None:
            # Nearest normal match fallback for rotated elements
            meta = max(
                face_meta_by_normal_key.items(),
                key=lambda item: item[0][0] * n[0] + item[0][1] * n[1] + item[0][2] * n[2],
            )[1]
        tagged_quads[(axis, sign)] = (q_pos, q_uv, meta)

    bev = bevel_box(
        center, axes, half_extents, tagged_quads, bevel_cm,
        tex_size=tex_size, normal_mode='smooth', uv_inset_texels=0.5,
    )
    pos_list, nrm_list, uv_list = bev['positions'], bev['normals'], bev['uvs']
    # Group by (slot, alpha) so vertices inherit their parent face's UV axis Alpha with clean color seams.
    by_slot_alpha = {}
    for tri, meta in zip(bev['triangles'], bev['triangle_extras']):
        by_slot_alpha.setdefault(meta, []).append(tri)

    for (slot, alpha), slot_tris in by_slot_alpha.items():
        remap, s_verts, s_nrms, s_uvs, s_tris = {}, [], [], [], []
        for a, b, c in slot_tris:
            mapped = []
            for vi in (a, c, b):  # Flip back to UE left-handed outward winding
                nv = remap.get(vi)
                if nv is None:
                    nv = len(s_verts)
                    remap[vi] = nv
                    p, n, u = pos_list[vi], nrm_list[vi], uv_list[vi]
                    s_verts.append(unreal.Vector(p[0], p[1], p[2]))
                    s_nrms.append(unreal.Vector(n[0], n[1], n[2]))
                    s_uvs.append(unreal.Vector2D(u[0], u[1]))
                mapped.append(nv)
            s_tris.append(unreal.IntVector(mapped[0], mapped[1], mapped[2]))
        buffers = unreal.GeometryScriptSimpleMeshBuffers(
            vertices=s_verts,
            triangles=s_tris,
            normals=s_nrms,
            uv0=s_uvs,
            vertex_colors=[unreal.LinearColor(1.0, 1.0, 1.0, float(alpha))] * len(s_verts),
        )
        unreal.GeometryScript_MeshEdits.append_buffers_to_mesh(target_mesh, buffers, material_id=int(slot))
    return True


def _dynamic_mesh_from_faces(uv_mode, faces, *, bevel=0.0):
    """由已收集的面构建 DynamicMesh；bevel > 0 时对完整 6 面盒元素施加微倒角（厘米 = bevel * 6.25）。"""
    target_mesh = _new_dynamic_mesh()
    uv_tris_by_alpha = {0.92: [], 0.94: [], 0.96: [], 0.98: []}
    bevel_cm = float(bevel or 0.0) * (BLOCK_SIZE_CM / 16.0)

    if bevel_cm > 0.0:
        by_elem = {}
        for face in faces:
            by_elem.setdefault(face.get("element_index", 0), []).append(face)
        for elem_faces in by_elem.values():
            if _append_beveled_block_element(target_mesh, elem_faces, bevel_cm, uv_mode):
                continue
            for face in elem_faces:
                _append_block_face(
                    target_mesh, face["face_name"], face["vertices"],
                    face["uv_corners"], face["slot"], uv_mode, uv_tris_by_alpha,
                )
        _finish_uv_colors(target_mesh, uv_tris_by_alpha)
        return target_mesh

    for face in faces:
        _append_block_face(
            target_mesh,
            face["face_name"],
            face["vertices"],
            face["uv_corners"],
            face["slot"],
            uv_mode,
            uv_tris_by_alpha,
        )
    _finish_uv_colors(target_mesh, uv_tris_by_alpha)
    return target_mesh


def _collect_fluid(model_path, model_data, block_name, fluid_level):
    """解析流体贴图与高度。返回 ('fluid', height, still, flow) 或 None。"""
    still_texture_source = _resolve_fluid_texture_path(model_path, model_data, block_name, flow=False)
    if still_texture_source is None or not still_texture_source.exists():
        warn(f"导入流体方块失败: {model_path} (找不到静止流体贴图)")
        return None

    flow_texture_source = _resolve_fluid_texture_path(model_path, model_data, block_name, flow=True)
    if flow_texture_source is None or not flow_texture_source.exists():
        flow_texture_source = _fluid_flow_texture_path(still_texture_source)
    if not flow_texture_source.exists():
        warn(f"导入流体方块失败: {model_path} (找不到流动流体贴图)")
        return None

    return ("fluid", _fluid_height_ratio(fluid_level), still_texture_source, flow_texture_source)


def _collect_block_model(model_path, model_data, fluid_level=0):
    """收集可渲染面，供样式 key 和网格构建共用。

    返回 ('item', texture) | ('fluid', height, still, flow) | ('block', uv_mode, faces) | None。
    """
    elements = model_data.get("elements") or []
    textures = model_data.get("textures") or {}
    category = "item" if model_data.get("parent") in {"item/generated", "builtin/generated"} else "block"

    if not elements and category == "item" and "layer0" in textures:
        return ("item", _resolve_texture_reference(model_path, textures, "layer0"))

    if not elements:
        block_name = model_path.stem.lower().replace("minecraft:", "")
        if _is_fluid_block_name(block_name):
            return _collect_fluid(model_path, model_data, block_name, fluid_level)
        warn(f"导入方块失败: {model_path} (无可渲染元素)")
        return None

    model_stem = model_path.stem
    if not _is_leaves_model(model_stem) and _model_uses_uvlock(model_stem):
        uv_mode = UV_LOCKED
    elif _model_data_is_full_cube(model_data):
        uv_mode = UV_TILED
    else:
        uv_mode = UV_UNCHANGED
    slot_of = {}
    faces = []

    for element_index, element in enumerate(elements):
        bounds_from = element.get("from")
        bounds_to = element.get("to")
        if not bounds_from or not bounds_to:
            continue

        corners = _build_element_corners(bounds_from, bounds_to, element.get("rotation"))
        element_faces = element.get("faces") or {}
        from_key = _quant3(bounds_from)
        to_key = _quant3(bounds_to)
        rotation_key = _rotation_key(element.get("rotation"))

        for face_name in FACE_NAMES:
            face_data = element_faces.get(face_name)
            if not face_data:
                continue

            texture_ref = face_data.get("texture")
            if not texture_ref:
                continue
            # 跳过草地等 #overlay 共面层，避免与 side 闪烁重叠
            if texture_ref == "#overlay" or texture_ref == "overlay":
                continue

            if texture_ref.startswith("#"):
                texture_file = _resolve_texture_reference(model_path, textures, texture_ref[1:])
            else:
                texture_file = _resolve_texture_reference(model_path, {"direct": texture_ref}, "direct")

            texture_key = str(texture_file).lower()
            if texture_key not in slot_of:
                slot_of[texture_key] = len(slot_of)

            use_down_winding = face_name == "down"
            face_indices = list(FACE_CORNER_INDICES[face_name])
            if use_down_winding:
                face_indices.reverse()

            faces.append({
                "element_index": element_index,
                "from": from_key,
                "to": to_key,
                "rotation": rotation_key,
                "face_name": face_name,
                "cullface": face_data.get("cullface"),
                "vertices": [corners[index] for index in face_indices],
                "uv_corners": _compute_face_uv_corners(
                    face_name,
                    face_data.get("uv"),
                    bounds_from,
                    bounds_to,
                    face_data.get("rotation", 0),
                    use_down_winding=use_down_winding,
                ),
                "slot": slot_of[texture_key],
                "texture_file": texture_file,
            })

    if not faces:
        warn(f"导入方块失败: {model_path} (未产生材质)")
        return None
    return ("block", uv_mode, faces)


def _dynamic_mesh_from_collected(collected, *, bevel=0.0):
    """由收集结果构建 DynamicMesh。物品不在此处理。"""
    if collected[0] == "fluid":
        return _fluid_dynamic_mesh(collected[1])
    _, uv_mode, faces = collected
    return _dynamic_mesh_from_faces(uv_mode, faces, bevel=bevel)


def _first_static_mesh(imported_assets) -> unreal.StaticMesh:
    """从导入结果中取第一个 StaticMesh"""
    return next((asset for asset in imported_assets if isinstance(asset, unreal.StaticMesh)), None)

def _generate_collision(mesh, count=4, verts=16, precision=100000, *, box_only=False):
    """为 StaticMesh 生成碰撞并保存：六面完整方块用简单盒体并标记 SimpleAndComplex，其余生成凸包。"""
    mesh_subsystem = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    if box_only:
        mesh_subsystem.remove_collisions(mesh)
        shape_enum = getattr(unreal, "ScriptCollisionShapeType", unreal.ScriptingCollisionShapeType)
        mesh_subsystem.add_simple_collisions(mesh, shape_enum.BOX)
        body = mesh.get_editor_property("body_setup")
        if body is not None:
            body.set_editor_property(
                "collision_trace_flag",
                unreal.CollisionTraceFlag.CTF_USE_SIMPLE_AND_COMPLEX,
            )
        unreal.EditorAssetLibrary.set_metadata_tag(mesh, COLLISION_POLICY_TAG, SIMPLE_AND_COMPLEX_POLICY)
    else:
        mesh_subsystem.set_convex_decomposition_collisions(
            mesh,
            hull_count=count,
            max_hull_verts=verts,
            hull_precision=precision,
        )
    return unreal.EditorAssetLibrary.save_loaded_asset(mesh)
    

def import_item(
    filepath,
    destination_path="/Game/mc",
    asset_name=None,
    size=100.0,
    thickness=1,
    alpha_threshold=0.5,
    max_resolution=128,
    reload=False,       # 是否重新导入
) -> unreal.StaticMesh:
    """由贴图导入挤出网格。thickness 为采样轮廓像素，默认 1；超出 max_resolution 时询问是否保留原采样精度，reload=False 复用已有资产。"""
    if not isinstance(max_resolution, int) or max_resolution < 1:
        raise ValueError('max_resolution must be a positive integer')
    source, source_name, destination_path = _resolve_import_source(filepath, "item", destination_path)
    if source.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"import_item only supports image files: {source}")

    item_root = _mc_root_path(destination_path, "item")
    base_name = _sanitize_asset_name(asset_name or source_name)
    
    # 提前计算目标静态网格体资产路径并检查
    target_mesh_path = _asset_path(item_root, _mc_mesh_asset_name(base_name))
    if not reload:
        existing_mesh = _load_asset_if_exists(target_mesh_path, unreal.StaticMesh)
        if existing_mesh:
            unreal.log(f"import_item: Asset already exists, skipping: {target_mesh_path}")
            return existing_mesh

    texture_package = _mc_texture_path(destination_path, "item")
    material_package = _mc_material_path(destination_path, "item")
    texture_name = _sanitize_asset_name(source_name)

    texture_asset = _import_texture_asset(source, texture_package, texture_name)
    material_asset = _create_texture_material(texture_asset, material_package, texture_name, texture_source=source, reload=reload)

    dynamic_mesh = None
    try:
        image_width, image_height, opaque_mask = _sample_texture_alpha_mask(
            texture_asset, alpha_threshold, max_resolution, texture_source=source)
        if image_width >= image_height:
            width_cm = float(size)
            height_cm = float(size) * (float(image_height) / float(max(image_width, 1)))
        else:
            height_cm = float(size)
            width_cm = float(size) * (float(image_width) / float(max(image_height, 1)))

        pixel_cm = float(size) / float(max(image_width, image_height, 1))
        thickness_cm = float(thickness) * pixel_cm
        dynamic_mesh = _build_item_dynamic_mesh(width_cm, height_cm, thickness_cm, opaque_mask)
        mesh_asset = _create_static_mesh_asset(
            dynamic_mesh,
            target_mesh_path,
            [material_asset],
        )

        unreal.log(f"import_item created: {mesh_asset.get_path_name()}")
        _generate_collision(mesh_asset)
        return mesh_asset
    finally:
        _return_dynamic_mesh(dynamic_mesh)


def import_block(
    filepath,
    destination_path="/Game/mc",
    asset_name=None,
    max_resolution=128,
    reload=False,
    fluid_level=0,
    bevel=0.0,
) -> unreal.StaticMesh:
    """从模型路径或名称导入方块网格；支持 fluid_level 与显式可选微倒角 bevel（MC 像素，默认 0 关闭；适合近景独立道具）。"""
    from mineprep.bevel import BEVEL_META_WIDTH, normalize_bevel

    bevel_px = normalize_bevel(bevel)
    source, source_name, destination_path = _resolve_import_source(filepath, "block", destination_path)
    suffix = source.suffix.lower()
    base_name = _sanitize_asset_name(asset_name or source_name)
    if bevel_px > 0.0 and asset_name is None:
        base_name = f"{base_name}_b{int(round(bevel_px * 100)):02d}"

    if suffix == ".json":
        try:
            # 针对 JSON 的轻量级预判（只读配置，不触发生成逻辑）
            model_data = _load_mc_model(source)
            elements = model_data.get("elements") or []
            textures = model_data.get("textures") or {}
            category = "item" if model_data.get("parent") in {"item/generated", "builtin/generated"} else "block"

            # 判断最终的 category 存放夹
            if not elements and category == "item" and "layer0" in textures:
                target_root = _mc_root_path(destination_path, "item")
            else:
                target_root = _mc_root_path(destination_path, category)

            target_mesh_path = _asset_path(target_root, _mc_mesh_asset_name(base_name))

            if not reload:
                existing_mesh = _load_asset_if_exists(target_mesh_path, unreal.StaticMesh)
                if existing_mesh:
                    if category == 'block' and unreal.EditorAssetLibrary.get_metadata_tag(
                            existing_mesh, 'MineprepModelFrame') != MODEL_FRAME:
                        raise ValueError(f'{target_mesh_path}: expected {MODEL_FRAME}; clear the old mesh or re-import with reload=True')
                    if category == 'block' and unreal.EditorAssetLibrary.get_metadata_tag(
                            existing_mesh, 'MineprepMeshStyleVersion') != str(_MESH_STYLE_VERSION):
                        raise ValueError(f'{target_mesh_path}: mesh UV encoding is outdated; re-import with reload=True')
                    if category == 'block':
                        want_bevel_tag = f'{bevel_px:.4g}' if bevel_px > 0.0 else ''
                        have_bevel_tag = unreal.EditorAssetLibrary.get_metadata_tag(existing_mesh, BEVEL_META_WIDTH)
                        if have_bevel_tag != want_bevel_tag:
                            raise ValueError(f'{target_mesh_path}: bevel setting changed ({have_bevel_tag!r} != {want_bevel_tag!r}); re-import with reload=True')
                    unreal.log(f"import_block (json): Asset already exists, skipping: {target_mesh_path}")
                    return existing_mesh

            collected = _collect_block_model(source, model_data, fluid_level)
            if collected is None:
                return None

            if collected[0] == "item":
                return import_item(
                    collected[1],
                    destination_path=destination_path,
                    asset_name=base_name,
                    max_resolution=max_resolution,
                    reload=reload,
                )

            style_key = _style_key(collected, bevel=bevel_px)
            if collected[0] == "fluid":
                texture_files = [collected[2], collected[3]]
            else:
                texture_files = _texture_files_in_slot_order(collected[2])
            materials = _materials_for_files(texture_files, destination_path, reload=reload)

            is_simple_cube = (collected[0] == "block" and _model_is_simple_cube(model_data))
            if not reload:
                cloned = _clone_styled_mesh(style_key, target_mesh_path, materials, simple_cube=is_simple_cube, bevel=bevel_px)
                if cloned is not None:
                    return cloned

            dynamic_mesh = _dynamic_mesh_from_collected(collected, bevel=bevel_px)
            try:
                mesh_asset = _create_static_mesh_asset(
                    dynamic_mesh,
                    target_mesh_path,
                    materials,
                    preserve_normals=(bevel_px > 0.0),
                )
                unreal.EditorAssetLibrary.set_metadata_tag(mesh_asset, 'MineprepModelFrame', MODEL_FRAME)
                unreal.EditorAssetLibrary.set_metadata_tag(mesh_asset, 'MineprepMeshStyleVersion', str(_MESH_STYLE_VERSION))
                if bevel_px > 0.0:
                    unreal.EditorAssetLibrary.set_metadata_tag(mesh_asset, BEVEL_META_WIDTH, f'{bevel_px:.4g}')
                _remember_style(style_key, target_mesh_path, _generate_collision(mesh_asset, box_only=is_simple_cube))
                unreal.log(f"import_block created from json: {mesh_asset.get_path_name()}")
                return mesh_asset
            finally:
                _return_dynamic_mesh(dynamic_mesh)
        except Exception as exc:
            warn(f"导入方块失败: {source}", exc)
            return None

    if suffix not in MESH_SUFFIXES:
        raise ValueError(f"import_block only supports json or mesh files: {source}")

    block_root = _mc_root_path(destination_path, "block")
    target_mesh_path = _asset_path(block_root, _mc_mesh_asset_name(base_name))
    
    # 常规模型外部导入文件（FBX/OBJ）的提前截断
    if not reload:
        existing_mesh = _load_asset_if_exists(target_mesh_path, unreal.StaticMesh)
        if existing_mesh:
            unreal.log(f"import_block (mesh): Asset already exists, skipping: {target_mesh_path}")
            return existing_mesh

    try:
        imported_assets = _run_import_task(_make_import_task(source, block_root, _mc_mesh_asset_name(base_name)))
        mesh_asset = _first_static_mesh(imported_assets)
        if mesh_asset is None:
            warn(f"导入方块失败: {source} (未生成 StaticMesh)")
            return None

        _generate_collision(mesh_asset)
        unreal.log(f"import_block imported: {mesh_asset.get_path_name()}")
        return mesh_asset
    except Exception as exc:
        warn(f"导入方块失败: {source}", exc)
        return None
