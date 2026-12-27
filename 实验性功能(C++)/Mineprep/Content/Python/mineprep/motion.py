"""稀疏动画纹理（SparseMotion v2）UE 资产桥接与导入工具。"""

from __future__ import annotations

import tempfile
from pathlib import Path

from mineprep.motion_data import (
    ENCODING_VERSION,
    LayerTrack,
    SPARSE_MOTION_HLSL,
    SPARSE_MOTION_NIAGARA_HLSL,
    SparseMotion,
    compose_motion_transform,
    lowpoly_motion_custom,
    lowpoly_motion_vertex_shader,
    read_dds,
    squash_scale,
    write_dds,
)

__all__ = (
    'ENCODING_VERSION',
    'LayerTrack',
    'SPARSE_MOTION_HLSL',
    'SPARSE_MOTION_NIAGARA_HLSL',
    'SparseMotion',
    'compose_motion_transform',
    'lowpoly_motion_custom',
    'lowpoly_motion_vertex_shader',
    'read_dds',
    'squash_scale',
    'write_dds',
    'configure_motion_texture_array',
    'import_motion_dds',
    'save_motion_texture',
)


def _ue():
    import unreal
    return unreal


def _split_asset_path(asset_path):
    path = str(asset_path).strip().rstrip('/')
    if not path.startswith('/') or '/' not in path[1:]:
        raise ValueError(f'Invalid Unreal asset path: {asset_path}')
    folder, name = path.rsplit('/', 1)
    if '.' in name:
        name = name.split('.', 1)[0]
    if not name:
        raise ValueError(f'Invalid Unreal asset path: {asset_path}')
    return folder, name


def configure_motion_texture_array(texture):
    """为 SparseMotion Texture2DArray 写入无损 RGBA32F 数据贴图必选属性。"""
    ue = _ue()
    if not isinstance(texture, ue.Texture2DArray):
        raise TypeError(f'Expected Texture2DArray, got {texture}')
    texture.modify()
    texture.set_editor_properties(dict(
        compression_settings=ue.TextureCompressionSettings.TC_HDR_F32,
        srgb=False,
        mip_gen_settings=ue.TextureMipGenSettings.TMGS_NO_MIPMAPS,
        filter=ue.TextureFilter.TF_NEAREST,
        address_x=ue.TextureAddress.TA_CLAMP,
        address_y=ue.TextureAddress.TA_CLAMP,
        address_z=ue.TextureAddress.TA_CLAMP,
        never_stream=True,
        compression_no_alpha=False,
        power_of_two_mode=ue.TexturePowerOfTwoSetting.NONE,
        defer_compression=False,
    ))
    return texture


def import_motion_dds(dds_path, asset_path, *, save=True):
    """将 DX10 多层 RGBA32F `.dds` 导入为单个 UTexture2DArray 资产并配置 TC_HDR_F32。"""
    ue = _ue()
    src = Path(dds_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f'Motion DDS file not found: {src}')
    folder, name = _split_asset_path(asset_path)

    factory = ue.TextureFactory()
    factory.set_editor_properties(dict(
        create_material=False,
        no_alpha=False,
        compression_settings=ue.TextureCompressionSettings.TC_HDR_F32,
    ))
    task = ue.AssetImportTask()
    task.set_editor_properties(dict(
        filename=str(src),
        destination_path=folder,
        destination_name=name,
        automated=True,
        replace_existing=True,
        replace_existing_settings=True,
        save=False,
        factory=factory,
    ))
    ue.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    objects = list(task.get_objects())
    if not objects:
        raise RuntimeError(f'Failed to import motion DDS: {src} -> {folder}/{name}')
    tex = objects[0]
    if not isinstance(tex, ue.Texture2DArray):
        raise RuntimeError(f'Expected Texture2DArray from DDS import, got {type(tex).__name__} ({tex})')

    configure_motion_texture_array(tex)
    if save and not ue.EditorAssetLibrary.save_loaded_asset(tex):
        raise RuntimeError(f'Failed to save motion Texture2DArray: {folder}/{name}')
    return tex


def save_motion_texture(motion, asset_path, *, dds_path=None, width=None, deduplicate=True, save=True):
    """将 SparseMotion 写出 DX10 `.dds` 并导入为 UE `UTexture2DArray`（原地覆盖不断引用）。"""
    if not isinstance(motion, SparseMotion):
        raise TypeError(f'Expected SparseMotion, got {type(motion).__name__}')

    if dds_path is not None:
        out_dds = motion.to_dds(dds_path, width=width, deduplicate=deduplicate)
        return import_motion_dds(out_dds, asset_path, save=save)

    with tempfile.TemporaryDirectory(prefix='mineprep_motion_') as tmp_dir:
        _, name = _split_asset_path(asset_path)
        tmp_dds = Path(tmp_dir) / f'{name}.dds'
        motion.to_dds(tmp_dds, width=width, deduplicate=deduplicate)
        return import_motion_dds(tmp_dds, asset_path, save=save)
