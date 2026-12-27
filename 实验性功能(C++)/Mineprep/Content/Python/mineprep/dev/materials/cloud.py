"""Developer-only builder for Mineprep's universal pre-sliced 3D block cloud mesh and material.

Generates a single universal 256x256 single-sided pre-sliced StaticMesh (~2,052 triangles) and
upgrades `方块云材质` / `-方块云_Inst` so swapping any 256x256 (or lower power-of-2) cloud texture
turns it into a crisp 3D voxel cloud instantaneously without re-baking geometry.
"""
from __future__ import annotations

from pathlib import Path
import struct

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from ...model.glb import cache_model_source, pack_glb

CLOUD_FOLDER = '/Game/Mineprep/MC_Blueprint/Core/天空/云'
CLOUD_MESH_PATH = f'{CLOUD_FOLDER}/方块云'
CLOUD_MATERIAL_PATH = f'{CLOUD_FOLDER}/方块云3D材质'
CLOUD_INSTANCE_PATH = f'{CLOUD_FOLDER}/-方块云_Inst'
CLOUD_DEFAULT_TEXTURE = f'{CLOUD_FOLDER}/clouds_old'
CLOUD_SKY_BLUEPRINT = '/Game/Mineprep/MC_Blueprint/Core/天空/MC天空'
CLOUD_MPC_PATH = '/Game/Mineprep/材质/Core/全局变量参数集'

DEFAULT_GRID_SIZE = 256
DEFAULT_SPAN_CM = 200000.0   # X, Y in [-100000, +100000] cm
DEFAULT_HEIGHT_CM = 320.0    # Z in [0, 320] cm (origin Z = 160 cm)


def build_cloud_slice_geometry(
    grid_size: int = DEFAULT_GRID_SIZE,
    *,
    span_cm: float = DEFAULT_SPAN_CM,
    height_cm: float = DEFAULT_HEIGHT_CM,
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]], list[tuple[float, float]], list[tuple[int, int, int]]]:
    """Generate UE-space (cm) single-sided pre-sliced voxel cloud geometry.

    Layout (total = 2 + 4 * grid_size quads = 4 + 8 * grid_size triangles):
    - Top (+Z) and bottom (-Z) full-span quads covering UV0 [0..1, 0..1].
    - For each column i in [0, grid_size): back-to-back +X / -X side-wall quads sampling
      u = (i + 0.5) / grid_size, v in [0..1].
    - For each row j in [0, grid_size): back-to-back +Y / -Y side-wall quads sampling
      u in [0..1], v = (j + 0.5) / grid_size.
    Orientation: +X = +U, +Y = +V, Z in [0, height_cm].
    """
    n = int(grid_size)
    if n < 1:
        raise ValueError(f'grid_size must be >= 1, got {grid_size!r}')
    half = 0.5 * float(span_cm)
    x0, x1 = -half, half
    y0, y1 = -half, half
    z0, z1 = 0.0, float(height_cm)
    step = float(span_cm) / n

    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    tangents: list[tuple[float, float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    triangles: list[tuple[int, int, int]] = []

    def emit_quad(pts, quad_uvs, nrm, tan):
        base = len(positions)
        positions.extend(pts)
        normals.extend((nrm, nrm, nrm, nrm))
        tangents.extend((tan, tan, tan, tan))
        uvs.extend(quad_uvs)
        triangles.append((base, base + 1, base + 2))
        triangles.append((base, base + 2, base + 3))

    # 1. Top (+Z) & Bottom (-Z)
    emit_quad(
        ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)),
        ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        (0.0, 0.0, 1.0),
        (1.0, 0.0, 0.0, 1.0),
    )
    emit_quad(
        ((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)),
        ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0)),
        (0.0, 0.0, -1.0),
        (1.0, 0.0, 0.0, 1.0),
    )

    # 2. Column side-wall slice pairs (+X at right edge of col i, -X at left edge of col i)
    for i in range(n):
        u_mid = (i + 0.5) / n
        xl = x0 + i * step
        xr = x0 + (i + 1) * step
        emit_quad(
            ((xr, y0, z0), (xr, y1, z0), (xr, y1, z1), (xr, y0, z1)),
            ((u_mid, 0.0), (u_mid, 1.0), (u_mid, 1.0), (u_mid, 0.0)),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0, 1.0),
        )
        emit_quad(
            ((xl, y0, z0), (xl, y0, z1), (xl, y1, z1), (xl, y1, z0)),
            ((u_mid, 0.0), (u_mid, 0.0), (u_mid, 1.0), (u_mid, 1.0)),
            (-1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0, 1.0),
        )

    # 3. Row side-wall slice pairs (+Y at bottom edge of row j, -Y at top edge of row j)
    for j in range(n):
        v_mid = (j + 0.5) / n
        yb = y0 + j * step
        yt = y0 + (j + 1) * step
        emit_quad(
            ((x0, yt, z0), (x0, yt, z1), (x1, yt, z1), (x1, yt, z0)),
            ((0.0, v_mid), (0.0, v_mid), (1.0, v_mid), (1.0, v_mid)),
            (0.0, 1.0, 0.0),
            (1.0, 0.0, 0.0, 1.0),
        )
        emit_quad(
            ((x0, yb, z0), (x1, yb, z0), (x1, yb, z1), (x0, yb, z1)),
            ((0.0, v_mid), (1.0, v_mid), (1.0, v_mid), (0.0, v_mid)),
            (0.0, -1.0, 0.0),
            (1.0, 0.0, 0.0, 1.0),
        )

    return positions, normals, tangents, uvs, triangles


def encode_cloud_glb(
    grid_size: int = DEFAULT_GRID_SIZE,
    *,
    span_cm: float = DEFAULT_SPAN_CM,
    height_cm: float = DEFAULT_HEIGHT_CM,
    name: str = 'BlockCloud',
) -> bytes:
    """Encode the pre-sliced cloud geometry into a static GLB 2.0 binary."""
    positions, normals, tangents, uvs, triangles = build_cloud_slice_geometry(
        grid_size, span_cm=span_cm, height_cm=height_cm,
    )
    blob, views, accessors = bytearray(), [], []

    def add_view(data: bytes) -> int:
        blob.extend(b'\0' * (-len(blob) % 4))
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)})
        blob.extend(data)
        return len(views) - 1

    def add_accessor(rows, fmt: str, component: int, kind: str, bounds: bool = False) -> int:
        rows = list(rows)
        flat = [v for row in rows for v in row]
        bv = add_view(struct.pack(f'<{len(flat)}{fmt}', *flat))
        acc = {'bufferView': bv, 'componentType': component, 'count': len(rows), 'type': kind}
        if bounds:
            acc['min'] = list(map(min, zip(*rows)))
            acc['max'] = list(map(max, zip(*rows)))
        accessors.append(acc)
        return len(accessors) - 1

    # UE (x, y, z) cm -> glTF (x/100, z/100, y/100) m; swap Y/Z flips handedness -> (a, c, b)
    attributes = {
        'POSITION': add_accessor(((x / 100.0, z / 100.0, y / 100.0) for x, y, z in positions), 'f', 5126, 'VEC3', True),
        'NORMAL': add_accessor(((nx, nz, ny) for nx, ny, nz in normals), 'f', 5126, 'VEC3'),
        'TANGENT': add_accessor(((tx, tz, ty, tw) for tx, ty, tz, tw in tangents), 'f', 5126, 'VEC4'),
        'TEXCOORD_0': add_accessor(uvs, 'f', 5126, 'VEC2'),
    }
    indices = add_accessor(((v,) for a, b, c in triangles for v in (a, c, b)), 'I', 5125, 'SCALAR')

    document = {
        'asset': {'version': '2.0', 'generator': 'Mineprep'},
        'scene': 0,
        'scenes': [{'nodes': [0]}],
        'nodes': [{'name': name, 'mesh': 0}],
        'meshes': [{
            'name': name,
            'primitives': [{'attributes': attributes, 'indices': indices, 'material': 0}],
        }],
        'materials': [{'name': 'Cloud', 'alphaMode': 'MASK', 'doubleSided': False}],
        'bufferViews': views,
        'accessors': accessors,
        'buffers': [{'byteLength': len(blob)}],
    }
    return pack_glb(document, blob)


def _static_mesh_pipeline():
    p = unreal.InterchangeGenericAssetsPipeline()
    p.asset_type_sub_folders = False
    p.scene_name_sub_folder = False
    p.import_offset_uniform_scale = 1
    p.import_offset_rotation = unreal.Rotator()
    p.import_offset_translation = unreal.Vector()

    p.mesh_pipeline.import_static_meshes = True
    p.mesh_pipeline.import_skeletal_meshes = False
    p.mesh_pipeline.generate_lightmap_u_vs = False
    p.mesh_pipeline.build_nanite = False
    p.mesh_pipeline.build_reversed_index_buffer = True
    p.mesh_pipeline.collision = False
    p.animation_pipeline.import_animations = False
    p.material_pipeline.import_materials = False
    p.material_pipeline.texture_pipeline.import_textures = False

    p.common_meshes_properties.keep_sections_separate = False
    p.common_meshes_properties.recompute_normals = False
    p.common_meshes_properties.recompute_tangents = False
    p.common_meshes_properties.use_full_precision_u_vs = True
    return p


def build_cloud_mesh(
    destination: str = CLOUD_MESH_PATH,
    *,
    grid_size: int = DEFAULT_GRID_SIZE,
    span_cm: float = DEFAULT_SPAN_CM,
    height_cm: float = DEFAULT_HEIGHT_CM,
    material_path: str = CLOUD_INSTANCE_PATH,
):
    """Build or reimport the universal pre-sliced cloud StaticMesh and save it in place."""
    if unreal is None:
        raise RuntimeError('build_cloud_mesh requires Unreal Editor')
    folder, asset_name = destination.rsplit('/', 1)
    glb_bytes = encode_cloud_glb(grid_size, span_cm=span_cm, height_cm=height_cm, name=asset_name)
    cache_dir = Path(unreal.Paths.project_intermediate_dir()) / 'MineprepModels'
    glb_path = cache_model_source(cache_dir, f'BlockCloud_{grid_size}.glb', glb_bytes)

    lib = unreal.EditorAssetLibrary
    existing = unreal.load_asset(destination) if lib.does_asset_exist(destination) else None
    if existing is not None and not isinstance(existing, unreal.StaticMesh):
        raise TypeError(f'Destination exists and is not a StaticMesh: {destination}')

    pipe = _static_mesh_pipeline()
    params = unreal.ImportAssetParameters()
    params.is_automated = True
    params.replace_existing = existing is not None
    if existing is not None:
        params.reimport_asset = existing
    params.override_pipelines = [unreal.SoftObjectPath(pipe.get_path_name())]

    mgr = unreal.InterchangeManager.get_interchange_manager_scripted()
    src = unreal.InterchangeManager.create_source_data(str(glb_path))
    imported = mgr.import_asset(folder, src, params) or []
    meshes = [o for o in imported if isinstance(o, unreal.StaticMesh)]
    if not meshes:
        raise RuntimeError(f'Interchange failed to import cloud StaticMesh from {glb_path}')
    mesh = meshes[0]

    # Ensure exact destination asset name if Interchange named it after the cached GLB file
    imported_pkg = mesh.get_path_name().split('.')[0]
    if imported_pkg != destination:
        if lib.does_asset_exist(destination):
            lib.delete_asset(destination)
        if not lib.rename_asset(imported_pkg, destination):
            raise RuntimeError(f'Failed to rename {imported_pkg} -> {destination}')
        mesh = unreal.load_asset(destination)

    # Assign default cloud material instance and ensure no collision overhead
    mat_inst = unreal.load_asset(material_path) if material_path and lib.does_asset_exist(material_path) else None
    if mat_inst is not None:
        mesh.set_material(0, mat_inst)
    sme = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    sme.remove_collisions(mesh)

    if not lib.save_loaded_asset(mesh):
        raise RuntimeError(f'Failed to save cloud StaticMesh: {destination}')
    return mesh


def build_cloud_material(
    destination: str = CLOUD_MATERIAL_PATH,
    *,
    instance_path: str = CLOUD_INSTANCE_PATH,
    default_texture_path: str = CLOUD_DEFAULT_TEXTURE,
    grid_size: int = DEFAULT_GRID_SIZE,
):
    """Rebuild `方块云材质` with universal 3D slice masking, internal-wall culling, and MC shading."""
    if unreal is None:
        raise RuntimeError('build_cloud_material requires Unreal Editor')
    lib = unreal.EditorAssetLibrary
    mel = unreal.MaterialEditingLibrary

    mat = unreal.load_asset(destination) if lib.does_asset_exist(destination) else None
    if mat is None:
        folder, name = destination.rsplit('/', 1)
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.Material, unreal.MaterialFactoryNew(),
        )
    if not isinstance(mat, unreal.Material):
        raise TypeError(f'Expected Material at {destination}, got {type(mat).__name__}')

    for old_expr in list(mel.get_material_expressions(mat) or ()):
        mel.delete_material_expression(mat, old_expr)
    mel.delete_all_material_expressions(mat)
    mat.set_editor_properties({
        'blend_mode': unreal.BlendMode.BLEND_MASKED,
        'shading_model': unreal.MaterialShadingModel.MSM_SUBSURFACE,
        'two_sided': False,
        'used_with_instanced_static_meshes': True,
        'opacity_mask_clip_value': 0.3333,
    })

    def expr(cls, x: int, y: int, **props):
        node = mel.create_material_expression(mat, cls, x, y)
        if props:
            node.set_editor_properties(props)
        return node

    def scalar(name: str, val: float, group: str, x: int, y: int):
        return expr(
            unreal.MaterialExpressionScalarParameter, x, y,
            parameter_name=name, default_value=float(val), group=group,
        )

    def const(val: float, x: int, y: int):
        return expr(unreal.MaterialExpressionConstant, x, y, r=float(val))

    def connect(src, src_pin: str, dst, dst_pin: str):
        if not mel.connect_material_expressions(src, src_pin, dst, dst_pin):
            raise RuntimeError(
                f'Failed to connect {src.get_class().get_name()}.{src_pin!r} -> '
                f'{dst.get_class().get_name()}.{dst_pin!r}'
            )

    # --- Parameters ---
    col_param = expr(
        unreal.MaterialExpressionVectorParameter, -900, -520,
        parameter_name='颜色',
        default_value=unreal.LinearColor(0.8, 0.8, 0.8, 1.0),
        group='外观',
    )
    sss_param = expr(
        unreal.MaterialExpressionVectorParameter, -900, -320,
        parameter_name='次表面颜色RGB+不透明度A',
        default_value=unreal.LinearColor(1.0, 1.0, 1.0, 0.99),
        group='外观',
    )
    mpc = unreal.load_asset(CLOUD_MPC_PATH)
    mpc_glow = expr(
        unreal.MaterialExpressionCollectionParameter, -900, -100,
        collection=mpc, parameter_name='云发光',
    )
    glow_pow = expr(unreal.MaterialExpressionPower, -660, -100, const_exponent=1.25)
    connect(mpc_glow, '', glow_pow, 'Base')

    dir_strength = scalar('定向明暗强度', 0.25, '外观', -900, 60)

    default_tex = unreal.load_asset(default_texture_path) if lib.does_asset_exist(default_texture_path) else None
    tex_param = expr(
        unreal.MaterialExpressionTextureObjectParameter, -1620, 320,
        parameter_name='云贴图', texture=default_tex, group='云朵设置',
    )
    grid_param = scalar('网格分辨率', float(grid_size), '云朵设置', -1620, 120)
    thresh_param = scalar('裁剪阈值', 0.5, '云朵设置', -920, 620)
    cull_param = scalar('剔除内部隔墙', 1.0, '云朵设置', -920, 740)

    # --- Local/Instance unit face normal (works for both StaticMesh & ISM under non-uniform scale) ---
    vn_ws = expr(unreal.MaterialExpressionVertexNormalWS, -1620, -200)
    vn_inst = expr(
        unreal.MaterialExpressionTransform, -1420, -200,
        transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_WORLD,
        transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_INSTANCE,
    )
    connect(vn_ws, '', vn_inst, '')
    vn_local = expr(unreal.MaterialExpressionNormalize, -1200, -200)
    connect(vn_inst, '', vn_local, 'VectorInput')

    n_x = expr(unreal.MaterialExpressionComponentMask, -980, -140, r=True, g=False, b=False, a=False)
    n_y = expr(unreal.MaterialExpressionComponentMask, -980, -40, r=False, g=True, b=False, a=False)
    n_z = expr(unreal.MaterialExpressionComponentMask, -980, 60, r=False, g=False, b=True, a=False)
    n_xy = expr(unreal.MaterialExpressionComponentMask, -1420, 520, r=True, g=True, b=False, a=False)
    for m in (n_x, n_y, n_z, n_xy):
        connect(vn_local, '', m, '')

    # --- MC directional face shading: Top=1.0, ±X=0.9, ±Y=0.8, Bottom=0.7 ---
    abs_nx = expr(unreal.MaterialExpressionAbs, -780, -140)
    connect(n_x, '', abs_nx, '')
    abs_ny = expr(unreal.MaterialExpressionAbs, -780, -40)
    connect(n_y, '', abs_ny, '')
    sat_top = expr(unreal.MaterialExpressionSaturate, -780, 60)
    connect(n_z, '', sat_top, '')
    neg_nz = expr(unreal.MaterialExpressionMultiply, -780, 140, const_b=-1.0)
    connect(n_z, '', neg_nz, 'A')
    sat_bot = expr(unreal.MaterialExpressionSaturate, -620, 140)
    connect(neg_nz, '', sat_bot, '')

    wx = expr(unreal.MaterialExpressionMultiply, -600, -140, const_b=0.9)
    connect(abs_nx, '', wx, 'A')
    wy = expr(unreal.MaterialExpressionMultiply, -600, -40, const_b=0.8)
    connect(abs_ny, '', wy, 'A')
    wb = expr(unreal.MaterialExpressionMultiply, -460, 140, const_b=0.7)
    connect(sat_bot, '', wb, 'A')

    sum_xy = expr(unreal.MaterialExpressionAdd, -420, -100)
    connect(wx, '', sum_xy, 'A')
    connect(wy, '', sum_xy, 'B')
    sum_tb = expr(unreal.MaterialExpressionAdd, -320, 80)
    connect(sat_top, '', sum_tb, 'A')
    connect(wb, '', sum_tb, 'B')
    mc_shade = expr(unreal.MaterialExpressionAdd, -200, -20)
    connect(sum_xy, '', mc_shade, 'A')
    connect(sum_tb, '', mc_shade, 'B')

    sat_dir = expr(unreal.MaterialExpressionSaturate, -420, 200)
    connect(dir_strength, '', sat_dir, '')
    dir_factor = expr(unreal.MaterialExpressionLinearInterpolate, -60, 0, const_a=1.0)
    connect(mc_shade, '', dir_factor, 'B')
    connect(sat_dir, '', dir_factor, 'Alpha')

    # --- Texel-snapped UV0 = (floor(UV0 * GridSize) + 0.5) / GridSize ---
    uv0 = expr(unreal.MaterialExpressionTextureCoordinate, -1620, 220, coordinate_index=0)
    uv_mul = expr(unreal.MaterialExpressionMultiply, -1420, 200)
    connect(uv0, '', uv_mul, 'A')
    connect(grid_param, '', uv_mul, 'B')
    uv_floor = expr(unreal.MaterialExpressionFloor, -1260, 200)
    connect(uv_mul, '', uv_floor, '')
    uv_mid = expr(unreal.MaterialExpressionAdd, -1100, 200, const_b=0.5)
    connect(uv_floor, '', uv_mid, 'A')
    uv_snap = expr(unreal.MaterialExpressionDivide, -940, 200)
    connect(uv_mid, '', uv_snap, 'A')
    connect(grid_param, '', uv_snap, 'B')

    # --- Self & Neighbor Mip-0 Texture Samples ---
    def sample_cloud(uv_node, x: int, y: int):
        ts = expr(
            unreal.MaterialExpressionTextureSample, x, y,
            mip_value_mode=unreal.TextureMipValueMode.TMVM_MIP_LEVEL,
            const_mip_value=0.0,
        )
        connect(tex_param, '', ts, 'Tex')
        connect(uv_node, '', ts, 'UVs')
        return ts

    def mask_strength(ts_node, x: int, y: int):
        # max(R, G, B) * A: supports white+Alpha, grayscale no-Alpha, and colored+Alpha cloud maps
        m_rg = expr(unreal.MaterialExpressionMax, x, y)
        connect(ts_node, 'R', m_rg, 'A')
        connect(ts_node, 'G', m_rg, 'B')
        m_rgb = expr(unreal.MaterialExpressionMax, x + 140, y)
        connect(m_rg, '', m_rgb, 'A')
        connect(ts_node, 'B', m_rgb, 'B')
        m_val = expr(unreal.MaterialExpressionMultiply, x + 280, y)
        connect(m_rgb, '', m_val, 'A')
        connect(ts_node, 'A', m_val, 'B')
        return m_val

    self_ts = sample_cloud(uv_snap, -760, 280)
    self_val = mask_strength(self_ts, -560, 320)

    # Neighbor UV = uv_snap + n_xy / GridSize
    nb_step = expr(unreal.MaterialExpressionDivide, -1180, 520)
    connect(n_xy, '', nb_step, 'A')
    connect(grid_param, '', nb_step, 'B')
    uv_nb = expr(unreal.MaterialExpressionAdd, -940, 480)
    connect(uv_snap, '', uv_nb, 'A')
    connect(nb_step, '', uv_nb, 'B')
    nb_ts = sample_cloud(uv_nb, -760, 480)
    nb_val = mask_strength(nb_ts, -560, 500)

    c1 = const(1.0, -560, 660)
    c0 = const(0.0, -560, 740)
    self_solid = expr(unreal.MaterialExpressionIf, -360, 340)
    connect(self_val, '', self_solid, 'A')
    connect(thresh_param, '', self_solid, 'B')
    connect(c1, '', self_solid, 'A > B')
    connect(c1, '', self_solid, 'A == B')
    connect(c0, '', self_solid, 'A < B')

    nb_solid = expr(unreal.MaterialExpressionIf, -360, 500)
    connect(nb_val, '', nb_solid, 'A')
    connect(thresh_param, '', nb_solid, 'B')
    connect(c1, '', nb_solid, 'A > B')
    connect(c1, '', nb_solid, 'A == B')
    connect(c0, '', nb_solid, 'A < B')

    # is_side = saturate((abs(n.x) + abs(n.y)) * 10.0)
    side_sum = expr(unreal.MaterialExpressionAdd, -600, 820)
    connect(abs_nx, '', side_sum, 'A')
    connect(abs_ny, '', side_sum, 'B')
    side_amp = expr(unreal.MaterialExpressionMultiply, -460, 820, const_b=10.0)
    connect(side_sum, '', side_amp, 'A')
    is_side = expr(unreal.MaterialExpressionSaturate, -320, 820)
    connect(side_amp, '', is_side, '')

    sat_cull = expr(unreal.MaterialExpressionSaturate, -460, 720)
    connect(cull_param, '', sat_cull, '')
    cull_side = expr(unreal.MaterialExpressionMultiply, -200, 740)
    connect(is_side, '', cull_side, 'A')
    connect(sat_cull, '', cull_side, 'B')
    nb_cull = expr(unreal.MaterialExpressionMultiply, -100, 680)
    connect(nb_solid, '', nb_cull, 'A')
    connect(cull_side, '', nb_cull, 'B')
    keep_side = expr(unreal.MaterialExpressionOneMinus, 40, 680)
    connect(nb_cull, '', keep_side, '')

    final_mask = expr(unreal.MaterialExpressionMultiply, 180, 520)
    connect(self_solid, '', final_mask, 'A')
    connect(keep_side, '', final_mask, 'B')

    # --- Final Color, Emissive, Subsurface, Opacity ---
    tinted = expr(unreal.MaterialExpressionMultiply, -240, -340)
    connect(col_param, '', tinted, 'A')
    connect(self_ts, '', tinted, 'B')

    final_col = expr(unreal.MaterialExpressionMultiply, 120, -240)
    connect(tinted, '', final_col, 'A')
    connect(dir_factor, '', final_col, 'B')

    emissive = expr(unreal.MaterialExpressionMultiply, 320, -100)
    connect(final_col, '', emissive, 'A')
    connect(glow_pow, '', emissive, 'B')

    # Keep subsurface scattering un-darkened by directional shading so cloud undersides stay luminous
    sss_col = expr(unreal.MaterialExpressionMultiply, 320, -340)
    connect(tinted, '', sss_col, 'A')
    connect(sss_param, '', sss_col, 'B')

    for node, pin, prop in (
        (final_col, '', unreal.MaterialProperty.MP_BASE_COLOR),
        (emissive, '', unreal.MaterialProperty.MP_EMISSIVE_COLOR),
        (sss_col, '', unreal.MaterialProperty.MP_SUBSURFACE_COLOR),
        (sss_param, 'A', unreal.MaterialProperty.MP_OPACITY),
        (final_mask, '', unreal.MaterialProperty.MP_OPACITY_MASK),
    ):
        if not mel.connect_material_property(node, pin, prop):
            raise RuntimeError(f'Failed to connect {node.get_class().get_name()}.{pin!r} -> {prop.name}')

    mel.layout_material_expressions(mat)
    mel.recompile_material(mat)
    if not lib.save_loaded_asset(mat):
        raise RuntimeError(f'Failed to save cloud Material: {destination}')

    # Sync default MaterialInstanceConstant (-方块云_Inst)
    if instance_path and lib.does_asset_exist(instance_path):
        mic = unreal.load_asset(instance_path)
        if isinstance(mic, unreal.MaterialInstanceConstant):
            mic.modify()
            if mic.get_editor_property('parent') != mat:
                mel.set_material_instance_parent(mic, mat)
            if default_tex is not None:
                mel.set_material_instance_texture_parameter_value(mic, '云贴图', default_tex)
            mel.update_material_instance(mic)
            if not lib.save_loaded_asset(mic):
                raise RuntimeError(f'Failed to save cloud MIC: {instance_path}')

    return mat


def update_sky_blueprint_cloud_mesh(
    blueprint_path: str = CLOUD_SKY_BLUEPRINT,
    mesh_path: str = CLOUD_MESH_PATH,
):
    """Point `MC天空`'s `方块云` InstancedStaticMeshComponent to the universal cloud StaticMesh."""
    if unreal is None:
        raise RuntimeError('update_sky_blueprint_cloud_mesh requires Unreal Editor')
    lib = unreal.EditorAssetLibrary
    bp = unreal.load_asset(blueprint_path)
    mesh = unreal.load_asset(mesh_path)
    if not isinstance(bp, unreal.Blueprint):
        raise TypeError(f'Expected Blueprint at {blueprint_path}')
    if not isinstance(mesh, unreal.StaticMesh):
        raise TypeError(f'Expected StaticMesh at {mesh_path}')

    sds = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    updated = False
    for h in sds.k2_gather_subobject_data_for_blueprint(bp):
        d = sds.k2_find_subobject_data_from_handle(h)
        obj = unreal.SubobjectDataBlueprintFunctionLibrary.get_associated_object(d)
        if isinstance(obj, unreal.InstancedStaticMeshComponent) and '方块云' in obj.get_name():
            obj.modify()
            obj.set_static_mesh(mesh)
            updated = True
    if not updated:
        raise RuntimeError(f'No 方块云 InstancedStaticMeshComponent found on {blueprint_path}')

    unreal.BlueprintEditorLibrary.compile_blueprint(bp)
    if not lib.save_loaded_asset(bp):
        raise RuntimeError(f'Failed to save Blueprint: {blueprint_path}')
    return bp


def build_cloud(*, update_sky: bool = True, default_texture_path: str = CLOUD_DEFAULT_TEXTURE):
    """Rebuild cloud material, universal pre-sliced cloud StaticMesh, and optionally update `MC天空`."""
    mat = build_cloud_material(default_texture_path=default_texture_path)
    mesh = build_cloud_mesh()
    bp = update_sky_blueprint_cloud_mesh() if update_sky else None
    return mat, mesh, bp
