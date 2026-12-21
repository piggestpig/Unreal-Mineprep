"""LowPolyModel custom HLSL samplers, shader presets, and TextureCollection/MIC material cache.

Shared inputs on /Game/Mineprep/材质/Core/纯色实例材质 (v3):
  Both vertex (12) and pixel (13):
    D0, D1, D2 (float4), Time (float), MPC (float4),
    LocalPos, WorldPos, ObjectPos, BaseNormal (float3, pre-WPO world-space VertexNormalWS),
    UV (float2), TexCollection (FResourceCollection), TexCount (float).
  Pixel only:
    WPONormal (float3, interpolated vertex WPONormal).

Outputs:
  vertex: assign WPONormal (float3); return world-space WPO (float3, cm).
  pixel : assign Opacity, Metallic, Specular, Roughness (float), EmissiveColor, Normal (float3);
          return linear BaseColor (float3).

Samplers in COLLECTION_SAMPLER:
  - Sample(...): single-read Wrap point sampling (`View.SharedPointWrappedSampler`).
  - SamplePixelArt(...): crisp near Mip-0 point sampling blended with far Wrap sampling using
    the World texture group's filter settings (`View.MaterialTextureBilinearWrapedSampler`,
    supports anisotropic filtering according to the World texture group config).

Multi-face grass block example (top/side/bottom textures at D2.x = baseId, baseId+1, baseId+2):
  Note: BaseNormal is the pre-WPO *world-space* normal. For blocks spawned upright and flipped
  by WPO animation, `BaseNormal.z > 0.5` keeps grass glued to the original top face while
  `WPONormal` drives lit orientation. (If a block is placed sideways at spawn time, `.z`
  identifies the post-placement upward face.)

    model.textures = ['grass_top.png', 'grass_side.png', 'dirt.png']
    model.pixel_shader = LowPolyModel.COLLECTION_SAMPLER + \"\"\"
    int baseId = (int)round(D2.x);
    int texId = BaseNormal.z > 0.5 ? baseId : (BaseNormal.z < -0.5 ? baseId + 2 : baseId + 1);
    float4 tex = collection.SamplePixelArt(TexCollection, texId, UV);
    float3 base = BaseNormal.z > 0.5 ? tex.rgb * D0.rgb : tex.rgb;
    Opacity = tex.a * D0.a;
    Metallic = D1.x;
    Specular = D1.y;
    Roughness = D1.z;
    EmissiveColor = base * D1.w;
    Normal = WPONormal;
    return base;
    \"\"\"
"""

from __future__ import annotations

import math
from hashlib import sha256
from pathlib import Path

from ._recipe import _ue
from .glb import clean_asset_name

COLOR_MATERIAL = '/Game/Mineprep/材质/Core/纯色实例材质'
_COLOR_MATERIAL_VERSION = 'v3'  # Bump when template wiring, pin types, or coordinate space changes.
_TEX_COLLECTION_PARAM = 'TexCollection'
_CACHE_ROOT = '/Game/mc/LowPoly'

COLLECTION_SAMPLER = """struct CollectionSampler {
    int Count;
    float4 Sample(FResourceCollection Col, int ID, float2 InUV) {
        float2 dx = ddx(InUV);
        float2 dy = ddy(InUV);
        if (ID < 0 || ID >= Count) return float4(1, 1, 1, 1);
        uint ResIdx = GetResourceIndexFromResourceCollection(Col, (uint)ID);
        Texture2D Tex = GetSRVFromHeap(Texture2D, NonUniformResourceIndex(ResIdx));
        return Tex.SampleGrad(View.SharedPointWrappedSampler, InUV, dx, dy);
    }
    float4 SamplePixelArt(FResourceCollection Col, int ID, float2 InUV) {
        float2 dx = ddx(InUV);
        float2 dy = ddy(InUV);
        if (ID < 0 || ID >= Count) return float4(1, 1, 1, 1);
        uint ResIdx = GetResourceIndexFromResourceCollection(Col, (uint)ID);
        Texture2D Tex = GetSRVFromHeap(Texture2D, NonUniformResourceIndex(ResIdx));
        float4 nearCol = Tex.SampleLevel(View.SharedPointWrappedSampler, InUV, 0);
        float4 farCol = Tex.SampleGrad(View.MaterialTextureBilinearWrapedSampler, InUV, dx, dy);
        float2 texSize;
        Tex.GetDimensions(texSize.x, texSize.y);
        float pxRate = max(length(dx * texSize), length(dy * texSize));
        float blend = saturate((pxRate - 1.0) / 1.5);
        return lerp(nearCol, farCol, blend);
    }
};
CollectionSampler collection = { (int)TexCount };
"""

VERTEX_COLLECTION_SAMPLER = """struct VertexCollectionSampler {
    int Count;
    float4 SampleLevel(FResourceCollection Col, int ID, float2 InUV, float Lod) {
        if (ID < 0 || ID >= Count) return float4(0, 0, 0, 0);
        uint ResIdx = GetResourceIndexFromResourceCollection(Col, (uint)ID);
        Texture2D Tex = GetSRVFromHeap(Texture2D, NonUniformResourceIndex(ResIdx));
        return Tex.SampleLevel(View.SharedPointWrappedSampler, InUV, Lod);
    }
};
VertexCollectionSampler collection = { (int)TexCount };
"""

TEXTURE_PIXEL_SHADER = COLLECTION_SAMPLER + """float4 tex = collection.Sample(TexCollection, (int)round(D2.x), UV);
float3 base = tex.rgb * D0.rgb;
Opacity = tex.a * D0.a;
Metallic = D1.x;
Specular = D1.y;
Roughness = D1.z;
EmissiveColor = base * D1.w;
Normal = WPONormal;
return base;
"""

PIXEL_ART_SHADER = COLLECTION_SAMPLER + """float4 tex = collection.SamplePixelArt(TexCollection, (int)round(D2.x), UV);
float3 base = tex.rgb * D0.rgb;
Opacity = tex.a * D0.a;
Metallic = D1.x;
Specular = D1.y;
Roughness = D1.z;
EmissiveColor = base * D1.w;
Normal = WPONormal;
return base;
"""


def _normalize_shader(code):
    if code is None or code is ...:
        return None
    if not isinstance(code, str):
        raise TypeError('shader must be a string, None, or ...')
    stripped = code.strip()
    return stripped if stripped else None


def _normalize_max_wpo(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError('max_wpo must be a non-negative number or None')
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError('max_wpo must be finite and >= 0')
    return None if val == 0.0 else val


def _normalize_texture_entries(textures):
    """Normalize LowPolyModel.textures into (kind, value, srgb) tuples without Unreal."""
    if textures is None:
        return ()
    if isinstance(textures, (str, bytes, Path)):
        raise TypeError('textures must be a sequence of Texture2D, asset paths, or local image files')
    entries = []
    for item in textures:
        srgb = None
        source = item
        if isinstance(item, tuple):
            if len(item) != 2 or not isinstance(item[1], bool):
                raise ValueError('texture tuple entry must be (local_image_path, srgb_bool)')
            source, srgb = item
        if isinstance(source, Path):
            entries.append(('file', source, True if srgb is None else srgb))
        elif isinstance(source, str):
            text = source.strip()
            if not text:
                raise ValueError('texture path cannot be empty')
            if text.startswith('/'):
                if srgb is not None:
                    raise ValueError('srgb override only applies to local image files')
                entries.append(('asset_path', text, None))
            else:
                entries.append(('file', Path(text), True if srgb is None else srgb))
        else:
            if srgb is not None:
                raise ValueError('srgb override only applies to local image files')
            entries.append(('asset', source, None))
    return tuple(entries)


def _norm_nl(text):
    return text.replace('\r\n', '\n').strip()


def _color_material_path(pixel_code, vertex_code):
    key = f'{_COLOR_MATERIAL_VERSION}\0{_norm_nl(pixel_code)}\0{_norm_nl(vertex_code)}'
    return f'{_CACHE_ROOT}/M_LowPoly_{sha256(key.encode("utf-8")).hexdigest()[:8]}'


def _local_texture_path(file_path, data_bytes, srgb):
    stem = clean_asset_name(Path(file_path).stem) or 'Tex'
    digest = sha256(b'srgb:' + (b'1:' if srgb else b'0:') + data_bytes).hexdigest()[:8]
    return f'{_CACHE_ROOT}/Textures/T_{stem[:40]}_{digest}'


def _texture_collection_path(texture_paths):
    key = '\0'.join(str(p) for p in texture_paths)
    return f'{_CACHE_ROOT}/TC_LowPoly_{sha256(key.encode("utf-8")).hexdigest()[:8]}'


def _texture_mic_path(parent_path, collection_path=None, max_wpo=None):
    wpo = _normalize_max_wpo(max_wpo)
    if wpo is None:
        key = f'{parent_path}\0{collection_path}'
    else:
        key = f'{parent_path}\0{collection_path or ""}\0wpo:{wpo:.6g}'
    return f'{_CACHE_ROOT}/MI_LowPoly_{sha256(key.encode("utf-8")).hexdigest()[:8]}'


def _custom_shader_nodes(material):
    ue = _ue()
    found = {}
    for expr in ue.MaterialEditingLibrary.get_material_expressions(material):
        if isinstance(expr, ue.MaterialExpressionCustom):
            desc = str(expr.get_editor_property('description')).strip().lower()
            if desc in ('pixel', 'vertex'):
                found[desc] = expr
    return found


def _load_material_asset(path, expected):
    ue = _ue()
    obj = ue.load_asset(path)
    if not isinstance(obj, expected):
        raise ValueError(f'Expected {expected.__name__}, got {obj}')
    return obj


def _import_local_texture(file_path, srgb):
    ue = _ue()
    source = Path(file_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f'LowPoly texture file not found: {source}')
    data = source.read_bytes()
    asset_path = _local_texture_path(source, data, srgb)
    lib = ue.EditorAssetLibrary
    if lib.does_asset_exist(asset_path):
        tex = ue.load_asset(asset_path)
        if not isinstance(tex, ue.Texture2D):
            raise ValueError(f'Path occupied by non-Texture2D: {asset_path}')
        return tex

    folder, name = asset_path.rsplit('/', 1)
    compression = ue.TextureCompressionSettings.TC_EDITOR_ICON
    factory = ue.TextureFactory()
    factory.set_editor_properties(dict(create_material=False, no_alpha=False, compression_settings=compression))
    task = ue.AssetImportTask()
    task.set_editor_properties(dict(
        filename=str(source), destination_path=folder, destination_name=name,
        automated=True, replace_existing=True, replace_existing_settings=True,
        save=False, factory=factory,
    ))
    ue.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    objects = list(task.get_objects())
    if not objects or not isinstance(objects[0], ue.Texture2D):
        raise RuntimeError(f'Cannot import LowPoly texture: {source}')
    tex = objects[0]
    tex.set_editor_properties(dict(
        srgb=bool(srgb),
        compression_no_alpha=False,
        flip_green_channel=False,
        lod_group=ue.TextureGroup.TEXTUREGROUP_WORLD,
        mip_gen_settings=ue.TextureMipGenSettings.TMGS_FROM_TEXTURE_GROUP,
    ))
    from mineprep.prep import prep_texture
    prep_texture(tex, compression=compression)
    if not lib.save_loaded_asset(tex):
        raise RuntimeError(f'Cannot save LowPoly texture: {asset_path}')
    return tex


def _resolve_textures(entries):
    ue = _ue()
    resolved = []
    for kind, value, srgb in entries:
        if kind == 'file':
            resolved.append(_import_local_texture(value, srgb))
        elif kind == 'asset_path':
            tex = ue.load_asset(value)
            if not isinstance(tex, (ue.Texture2D, ue.Texture2DArray)):
                raise ValueError(f'Expected Texture2D or Texture2DArray at {value}, got {tex}')
            resolved.append(tex)
        else:
            if not isinstance(value, (ue.Texture2D, ue.Texture2DArray)):
                raise TypeError(f'Expected Texture2D, Texture2DArray, asset path, or local image file, got {type(value).__name__}')
            resolved.append(value)
    return resolved


def _texture_collection(textures):
    ue = _ue()
    tex_paths = [t.get_path_name() for t in textures]
    path = _texture_collection_path(tex_paths)
    lib = ue.EditorAssetLibrary
    if lib.does_asset_exist(path):
        tc = ue.load_asset(path)
        if not isinstance(tc, ue.TextureCollection):
            raise ValueError(f'Path occupied by non-TextureCollection: {path}')
        existing = [t.get_path_name() if t else None for t in (tc.get_editor_property('textures') or [])]
        if existing == tex_paths:
            return tc
    else:
        folder, name = path.rsplit('/', 1)
        tc = ue.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, ue.TextureCollection, None)
        if not isinstance(tc, ue.TextureCollection):
            raise RuntimeError(f'Cannot create LowPoly TextureCollection: {path}')
    tc.modify()
    tc.set_editor_property('textures', list(textures))
    if not lib.save_loaded_asset(tc):
        raise RuntimeError(f'Cannot save LowPoly TextureCollection: {path}')
    return tc


def _set_mic_texture_collection(mic, param_name, tc):
    ue = _ue()
    values = list(mic.get_editor_property('texture_collection_parameter_values') or [])
    for i, pv in enumerate(values):
        info = pv.get_editor_property('parameter_info')
        if str(info.get_editor_property('name')) == param_name:
            pv.set_editor_property('parameter_value', tc)
            values[i] = pv
            mic.set_editor_property('texture_collection_parameter_values', values)
            return
    pv = ue.TextureCollectionParameterValue()
    info = pv.get_editor_property('parameter_info')
    info.set_editor_property('name', param_name)
    pv.set_editor_property('parameter_info', info)
    pv.set_editor_property('parameter_value', tc)
    values.append(pv)
    mic.set_editor_property('texture_collection_parameter_values', values)


def _set_mic_max_wpo(mic, max_wpo):
    ov = mic.get_editor_property('base_property_overrides')
    if max_wpo is None:
        ov.set_editor_properties({
            'override_max_world_position_offset_displacement': False,
            'max_world_position_offset_displacement': 0.0,
        })
    else:
        ov.set_editor_properties({
            'override_max_world_position_offset_displacement': True,
            'max_world_position_offset_displacement': float(max_wpo),
        })
    mic.set_editor_property('base_property_overrides', ov)


def _mic_max_wpo_matches(mic, max_wpo):
    ov = mic.get_editor_property('base_property_overrides')
    cur_ov = bool(ov.get_editor_property('override_max_world_position_offset_displacement'))
    cur_val = float(ov.get_editor_property('max_world_position_offset_displacement'))
    if max_wpo is None:
        return not cur_ov
    return cur_ov and math.isclose(cur_val, float(max_wpo), rel_tol=1e-5, abs_tol=1e-4)


def _texture_mic(parent_mat, collection=None, *, max_wpo=None):
    ue = _ue()
    wpo = _normalize_max_wpo(max_wpo)
    col_path = collection.get_path_name() if collection is not None else None
    path = _texture_mic_path(parent_mat.get_path_name(), col_path, max_wpo=wpo)
    lib = ue.EditorAssetLibrary
    mel = ue.MaterialEditingLibrary
    if lib.does_asset_exist(path):
        mic = ue.load_asset(path)
        if not isinstance(mic, ue.MaterialInstanceConstant):
            raise ValueError(f'Path occupied by non-MaterialInstanceConstant: {path}')
        cur_parent = mic.get_editor_property('parent')
        parent_ok = cur_parent is not None and cur_parent.get_path_name() == parent_mat.get_path_name()
        if collection is None:
            tc_ok = True
        else:
            cur_tc = mic.get_texture_collection_parameter_value(_TEX_COLLECTION_PARAM)
            tc_ok = cur_tc is not None and cur_tc.get_path_name() == col_path
        if parent_ok and tc_ok and _mic_max_wpo_matches(mic, wpo):
            return mic
    else:
        folder, name = path.rsplit('/', 1)
        mic = ue.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, ue.MaterialInstanceConstant, ue.MaterialInstanceConstantFactoryNew()
        )
        if not isinstance(mic, ue.MaterialInstanceConstant):
            raise RuntimeError(f'Cannot create LowPoly MaterialInstanceConstant: {path}')
    mic.modify()
    mel.set_material_instance_parent(mic, parent_mat)
    if collection is not None:
        _set_mic_texture_collection(mic, _TEX_COLLECTION_PARAM, collection)
    _set_mic_max_wpo(mic, wpo)
    mel.update_material_instance(mic)
    if not lib.save_loaded_asset(mic):
        raise RuntimeError(f'Cannot save LowPoly MaterialInstanceConstant: {path}')
    return mic


def _color_base_material(model):
    ue = _ue()
    px = _normalize_shader(model.pixel_shader)
    vx = _normalize_shader(model.vertex_shader)
    if px is None and vx is None:
        return _load_material_asset(COLOR_MATERIAL, ue.MaterialInterface)

    base = _load_material_asset(COLOR_MATERIAL, ue.Material)
    base_nodes = _custom_shader_nodes(base)
    if 'pixel' not in base_nodes or 'vertex' not in base_nodes:
        raise RuntimeError(f'Color material template is missing pixel/vertex Custom nodes: {COLOR_MATERIAL}')
    target_px = px if px is not None else str(base_nodes['pixel'].get_editor_property('code'))
    target_vx = vx if vx is not None else str(base_nodes['vertex'].get_editor_property('code'))

    path = _color_material_path(target_px, target_vx)
    lib = ue.EditorAssetLibrary
    mel = ue.MaterialEditingLibrary

    if lib.does_asset_exist(path):
        mat = ue.load_asset(path)
        if not isinstance(mat, ue.Material):
            raise ValueError(f'Path occupied by non-Material: {path}')
        nodes = _custom_shader_nodes(mat)
        if (
            'pixel' in nodes and 'vertex' in nodes
            and _norm_nl(str(nodes['pixel'].get_editor_property('code'))) == _norm_nl(target_px)
            and _norm_nl(str(nodes['vertex'].get_editor_property('code'))) == _norm_nl(target_vx)
        ):
            return mat
    else:
        mat = lib.duplicate_asset(COLOR_MATERIAL, path)
        if not isinstance(mat, ue.Material):
            raise RuntimeError(f'Cannot create custom LowPoly material: {path}')

    nodes = _custom_shader_nodes(mat)
    mat.modify()
    nodes['pixel'].set_editor_property('code', target_px)
    nodes['vertex'].set_editor_property('code', target_vx)
    mel.recompile_material(mat)
    if not lib.save_loaded_asset(mat):
        raise RuntimeError(f'Cannot save custom LowPoly material: {path}')
    return mat


def _color_material(model):
    base_mat = _color_base_material(model)
    entries = _normalize_texture_entries(model.textures)
    max_wpo = _normalize_max_wpo(getattr(model, 'max_wpo', None))
    if not entries and max_wpo is None:
        return base_mat
    tc = _texture_collection(_resolve_textures(entries)) if entries else None
    return _texture_mic(base_mat, tc, max_wpo=max_wpo)
