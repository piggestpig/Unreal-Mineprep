"""TitleGenerator v3 UE 资产与场景放置适配器（6 种输出模式、多材质槽、层级空物体与光照覆写）。"""
import math

import numpy as np

MODES = ('actors', 'words', 'merged', 'ism', 'pcg', 'niagara')
CLASSES = {
    'ism': '/Game/Mineprep/MC_Blueprint/Core/实例化方块',
    'pcg': '/Game/Mineprep/MC_Blueprint/PCG/PCG实例化方块',
    'niagara': '/Game/Mineprep/MC_Blueprint/Niagara/动态地形粒子/动态结构粒子',
}
EMPTY_BP = '/Game/Mineprep/MC_Blueprint/Core/空物体'
MATERIALS_FOLDER = '/Game/mc/titles/_Materials'
COLOR_SPACE_MPC = '/Game/Mineprep/材质/Core/MPC_色彩空间转换'
COLOR_SPACE_MPC_DEFAULTS = (
    ('ColorMode', 0.0),         # 0=sRGB, 1=Filmic HDR, 2=ACES HDR, 3=Linear, 4=ACEScg
    ('ToneCurveEnabled', 1.0),  # 1=开启 UE Filmic ToneCurve, 0=关闭(线性/OCIO)
    ('IsHDR', 0.0),             # 0=SDR/线性, 1=HDR(PQ)
    ('PaperWhiteNits', 100.0),  # 参考白(nit)
    ('PeakNits', 100.0),        # 峰值亮度(nit)
)


def validate_mode(mode):
    if mode not in MODES:
        raise ValueError('output_mode 必须为：' + ', '.join(MODES))


# UE 5.8 完整前向 Tonemap（ExpandGamut + BlueCorrection + RRT_RED_MODIFIER + FilmToneMap + BlueCorrectInv）
# 精确逆变换 HLSL（高反差标定版 + MPC_色彩空间转换.ToneCurveEnabled 跨色彩模式自动切换 + TrueColorBoost 微调），
# 配合 EyeAdaptationInverse 抵消自动曝光：
# - ToneCurveEnabled >= 0.5（普通 sRGB / Filmic HDR）：高反差逆 Filmic，明亮纯正且保留原生 TSR / MRQ 抗锯齿；
# - ToneCurveEnabled <  0.5（Linear / ACEScg / ACES HDR）：直通线性原色，避免在关闭 Tone Curve 时畸变。
_TRUE_COLOR_REV = '5'
_INVERSE_FILMIC_HLSL = """
float boost = max(0.0, TrueColorBoost);
if (ToneCurveEnabled < 0.5)
{
    return max(0.0, LinearColor * boost);
}

float mxIn = max(LinearColor.r, max(LinearColor.g, LinearColor.b));
if (mxIn < 1e-5)
{
    return float3(0.0, 0.0, 0.0);
}
float mnIn = min(LinearColor.r, min(LinearColor.g, LinearColor.b));
float satIn = (mxIn - mnIn) / mxIn;

// 1) 高反差平衡峰值目标亮度（纯饱和色 0.82 / 纯白 0.88），避免 ACES 肩部泛白与 Bloom 渗蓝
float ceilVal = 0.88 - 0.06 * satIn;
float3 t = LinearColor * min(1.0, ceilVal / mxIn);

// 2) 精确逆 AP1->sRGB 与后置 BlueCorrectInv(0.6)
const float3x3 BC_POST_INV_SRGB = {
    0.5907344, 0.3308428, 0.0784198,
    0.0647952, 0.8285021, 0.1067052,
    0.0206156, 0.1095698, 0.8698148
};
const float3x3 AP1_2_AP0 = {
     0.6954522, 0.1406787, 0.1638691,
     0.0447946, 0.8596711, 0.0955343,
    -0.0055259, 0.0040252, 1.0015007
};
const float3x3 BC_FWD_INV_AP0 = {
     1.5066007, -0.2453205, -0.2612803,
    -0.0861437,  1.3098196, -0.2236760,
     0.0083161, -0.0060324,  0.9977163
};
const float3x3 ExpandMat = {
     1.3704124, -0.3292922, -0.0636831,
    -0.0834335,  1.0970927, -0.0108614,
    -0.0257933, -0.0986258,  1.2036950
};
const float3x3 AP1_2_sRGB = {
     1.7050510, -0.6217921, -0.0832589,
    -0.1302564,  1.1408047, -0.0105483,
    -0.0240034, -0.1289690,  1.1529723
};
const float3 AP1_RGB2Y = float3(0.2722287, 0.6740818, 0.0536895);

float3 c = max(0.0, mul(BC_POST_INV_SRGB, t));
// 3) 逆后置去饱和 (0.93)
c = clamp(lerp(dot(c, AP1_RGB2Y), c, 1.0 / 0.93), 1e-5, 0.995);

// 4) 精确闭式逆 UE 5.8 默认 FilmToneMap S 曲线 (Slope=0.88, Toe=0.55, Shoulder=0.26, WhiteClip=0.04)
float3 lcToe = -0.39020224 - 0.25568182 * log(max(1e-5, 0.9 / min(c, 0.8999) - 1.0));
float3 lcSh  = -0.60590076 + 0.44318182 * log(max(1e-5, 1.56 / max(1e-4, 1.04 - max(c, -0.5199)) - 1.0));
float3 u = saturate((c - 0.30) / 0.18);
u = (3.0 - 2.0 * u) * u * u;
c = pow(10.0, lerp(lcToe, lcSh, u));

// 5) 逆前置去饱和 (0.96)
c = max(0.0, lerp(dot(c, AP1_RGB2Y), c, 1.0 / 0.96));

// 6) 逆 RRT_RED_MODIFIER（消除红/黄通道被压暗导致的黄偏绿）
float3 ap0Target = mul(AP1_2_AP0, c);
float3 ap0 = ap0Target;
[unroll]
for (int i = 0; i < 2; ++i)
{
    float amx = max(ap0.r, max(ap0.g, ap0.b));
    float amn = min(ap0.r, min(ap0.g, ap0.b));
    float sat = (amx - max(amn, 1e-6)) / max(amx, 1e-6);
    float chue = degrees(atan2(1.7320508 * (ap0.g - ap0.b), 2.0 * ap0.r - ap0.g - ap0.b));
    float hw = smoothstep(0.0, 1.0, 1.0 - abs(2.0 * chue / 135.0));
    hw *= hw;
    float k = hw * sat * 0.18;
    ap0.r = (ap0Target.r - k * 0.03) / max(0.5, 1.0 - k);
}

// 7) 逆 AP0->AP1 与前置 BlueCorrect(0.6)
c = mul(BC_FWD_INV_AP0, ap0);

// 8) 逆 ExpandGamut（2 步不动点收敛）
float3 cIn = max(0.0, c);
[unroll]
for (int j = 0; j < 2; ++j)
{
    float luma = max(1e-6, dot(cIn, AP1_RGB2Y));
    float3 chroma = cIn / luma - 1.0;
    float cd2 = dot(chroma, chroma);
    float ea = (1.0 - exp2(-4.0 * cd2)) * (1.0 - exp2(-4.0 * luma * luma));
    float3 fVal = lerp(cIn, mul(ExpandMat, cIn), ea);
    cIn = max(0.0, cIn + (c - fVal) * 0.85);
}

// 9) 转回线性 sRGB 并按色度柔性封顶亮度（纯黄约 1.04 兼顾鲜亮纯正与零雾霾，纯白约 1.38）
float3 lin = max(0.0, mul(AP1_2_sRGB, cIn));
float lumaSrgb = dot(lin, float3(0.2126, 0.7152, 0.0722));
float capY = 1.38 - 0.34 * satIn;
if (lumaSrgb > capY)
{
    lin *= capY / lumaSrgb;
}
return lin * boost;
""".strip()


def _norm_color_mode(value):
    if isinstance(value, bool):
        return 'on' if value else 'off'
    s = str(value or 'off').strip().lower()
    return s if s in ('off', 'on', 'holdout') else 'off'


def resolve_word_lighting(doc, line, word):
    """按 词 > 行 > 全局 优先级解析 UE 光照模式、自发光倍率与准确原色模式 ('off'|'on'|'holdout')。"""
    lighting = word.lighting if word.lighting != 'inherit' else (
        line.lighting if line.lighting != 'inherit' else doc.lighting
    )
    if lighting not in ('unlit', 'lit'):
        lighting = 'unlit'
    emissive = word.emissive if word.emissive >= 0.0 else (
        line.emissive if line.emissive >= 0.0 else doc.emissive
    )
    bf_raw = getattr(word, 'bypass_filmic', 'inherit')
    if bf_raw == 'inherit':
        bf_raw = getattr(line, 'bypass_filmic', 'inherit')
    if bf_raw in ('off', 'on', 'holdout'):
        color_mode = bf_raw
    elif isinstance(bf_raw, bool):
        color_mode = 'on' if bf_raw else 'off'
    else:
        color_mode = _norm_color_mode(getattr(doc, 'bypass_filmic', 'off'))
    return lighting, max(0.0, float(emissive)), color_mode


def prepare_line(built_line, mode):
    """将单个 BuiltLine 按指定输出模式整理为模型与实例计划（纯 Python，可在后台线程执行）。

    返回 dict:
      - output_mode, line_id
      - models: list[{quads, word_indices, material_slots, char, word_id, is_letter}]
        其中每个 quad = (points, uvs, mat_slot_index)，mat_slot_index 对应 word_slots 列表下标
      - word_slots: list[(word_idx, is_outline)]  每个模型所引用的 (词索引, 是否描边槽)
      - items: list[{model_idx, pivot, label_hint, word_id, is_letter}]
      - payloads: dict[str(model_idx), {pos, rot, scale}]
      - groups: tuple[tuple[int, ...]] (PCG/Niagara <=256 类型分组)
      - character_count, bounds
    """
    validate_mode(mode)
    all_glyphs = []
    for w_idx, bw in enumerate(built_line.words):
        for g in bw.glyphs:
            all_glyphs.append((w_idx, bw, g))

    if not all_glyphs:
        return {
            'output_mode': mode, 'line_id': built_line.line_id, 'models': [], 'items': [],
            'payloads': {}, 'groups': (), 'character_count': 0, 'bounds': ([0, 0, 0], [0, 0, 0]),
        }

    character_count = sum(1 for _, _, g in all_glyphs if g.get('is_letter'))
    all_pts = np.array([
        np.asarray(q, dtype=np.float32) + np.asarray(g['pivot'], dtype=np.float32)
        for _, _, g in all_glyphs for q, _, _ in g['quads']
    ]).reshape(-1, 3)
    lo, hi = all_pts.min(axis=0), all_pts.max(axis=0)

    models = []
    items = []

    if mode == 'merged':
        # 整行合并为 1 个多材质网格，枢轴在整行底部中心
        pivot = (float((lo[0] + hi[0]) * 0.5), float((lo[1] + hi[1]) * 0.5), float(lo[2]))
        slot_map = {}   # (w_idx, is_outline) -> local_slot
        slot_list = []
        merged_quads = []
        for w_idx, _, g in all_glyphs:
            gp = np.asarray(g['pivot'], dtype=np.float32)
            for q, uvs, slot in g['quads']:
                skey = (w_idx, int(slot != 0))
                if skey not in slot_map:
                    slot_map[skey] = len(slot_list)
                    slot_list.append(skey)
                shifted = (np.asarray(q, dtype=np.float32) + gp - np.asarray(pivot, dtype=np.float32)).tolist()
                merged_quads.append((shifted, uvs, slot_map[skey]))
        models.append({
            'quads': merged_quads,
            'slot_defs': slot_list,
            'char': '',
            'word_id': '',
            'is_letter': True,
        })
        items.append({'model_idx': 0, 'pivot': pivot, 'label_hint': 'Line', 'word_id': '', 'is_letter': True})

    elif mode == 'words':
        # 按词合并：每个 BuiltWord 生成 1 个静态网格 Actor，枢轴在该词底部中心
        for w_idx, bw in enumerate(built_line.words):
            if not bw.glyphs:
                continue
            wpts = np.array([
                np.asarray(q, dtype=np.float32) + np.asarray(g['pivot'], dtype=np.float32)
                for g in bw.glyphs for q, _, _ in g['quads']
            ]).reshape(-1, 3)
            wlo, whi = wpts.min(axis=0), wpts.max(axis=0)
            pivot = (float((wlo[0] + whi[0]) * 0.5), float((wlo[1] + whi[1]) * 0.5), float(wlo[2]))
            wquads = []
            for g in bw.glyphs:
                gp = np.asarray(g['pivot'], dtype=np.float32)
                for q, uvs, slot in g['quads']:
                    shifted = (np.asarray(q, dtype=np.float32) + gp - np.asarray(pivot, dtype=np.float32)).tolist()
                    wquads.append((shifted, uvs, int(slot != 0)))
            m_idx = len(models)
            models.append({
                'quads': wquads,
                'slot_defs': [(w_idx, 0), (w_idx, 1)],
                'char': '',
                'word_id': bw.word_id,
                'is_letter': True,
            })
            hint = (bw.word.text.strip()[:16] if bw.word and bw.word.text.strip() else (bw.shape_info['id'] if bw.shape_info else f'Word{w_idx + 1}'))
            items.append({'model_idx': m_idx, 'pivot': pivot, 'label_hint': hint, 'word_id': bw.word_id, 'is_letter': True})

    else:
        # actors / ism / pcg / niagara：逐字形网格，在同词内按 (w_idx, char, quad_sig) 复用相同字形网格
        # 注意：带 Arc 拉伸或 Strip 水平坐标连续纹理时，不同位置的同字母 UV 可能不同，所以只有未拉伸且无行内位置依赖的才复用
        lookup = {}
        for g_idx, (w_idx, bw, g) in enumerate(all_glyphs):
            # 只有同词内、未受 Arc 变化、且纹理非行连续 Strip 的同字符可以共享网格
            can_dedup = (
                bw.word is not None
                and bw.word.texture_source in ('premade', 'gradient')
                and not built_line.line.arc_top
                and not built_line.line.arc_bottom
                and not built_line.line.arc_move
                and bw.word.gradient_angle == 0
                and g['char'] != ''
            )
            key = (w_idx, g['char']) if can_dedup else ('unique', w_idx, g_idx)
            if key not in lookup:
                m_idx = len(models)
                lookup[key] = m_idx
                models.append({
                    'quads': g['quads'],
                    'slot_defs': [(w_idx, 0), (w_idx, 1)],
                    'char': g['char'],
                    'word_id': bw.word_id,
                    'is_letter': g.get('is_letter', True),
                })
            else:
                m_idx = lookup[key]
            items.append({
                'model_idx': m_idx,
                'pivot': g['pivot'],
                'label_hint': g['char'] or 'Glyph',
                'word_id': bw.word_id,
                'is_letter': g.get('is_letter', True),
            })

    ids = np.asarray([it['model_idx'] for it in items], dtype=np.int32)
    pivots = np.asarray([it['pivot'] for it in items], dtype=np.float32)
    identity_rot = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
    payloads = {}
    for i in range(len(models)):
        pos = pivots[ids == i]
        payloads[str(i)] = {
            'pos': pos,
            'rot': np.broadcast_to(identity_rot, (len(pos), 4)).copy(),
            'scale': np.ones((len(pos), 3), dtype=np.float32),
        }

    groups = ()
    if mode in ('pcg', 'niagara') and payloads:
        names = tuple(payloads)
        counts = [len(p['pos']) for p in payloads.values()]
        count = (len(names) + 255) // 256
        if mode == 'pcg':
            groups = tuple(tuple(int(v) for v in grp) for grp in np.array_split(np.arange(len(names)), count))
        else:
            from mineprep.math_tools import partition_types
            groups = tuple(grp for grp, _ in partition_types(names, counts, max_types=256))

    return {
        'output_mode': mode,
        'line_id': built_line.line_id,
        'models': models,
        'items': items,
        'payloads': payloads,
        'groups': groups,
        'character_count': character_count,
        'bounds': (lo.tolist(), hi.tolist()),
    }


def write_textures(plan, directory):
    """后台线程：将 GPU 实例数据编码写入 BPT/BRT EXR 纹理。"""
    from mineprep.structure_data import write_structure_textures
    return [
        write_structure_textures({str(i): plan['payloads'][str(i)] for i in group}, directory, name=f'Instances_{n}')
        for n, group in enumerate(plan['groups'], 1)
    ]


# ---------------------------------------------------------------------------
# UE 资产创建与场景放置（仅在 UE 主线程调用）
# ---------------------------------------------------------------------------

def save_asset(asset):
    import unreal as ue
    if not ue.EditorAssetLibrary.save_loaded_asset(asset, only_if_is_dirty=False):
        raise RuntimeError(f'保存资产失败：{asset.get_path_name()}')
    return asset


def actor_class(mode):
    import mineprep
    import unreal as ue
    validate_mode(mode)
    cls = mineprep.uclass(CLASSES[mode]) if mode in CLASSES else ue.StaticMeshActor
    if cls is None:
        raise RuntimeError(f'{mode} 输出蓝图不可用：{CLASSES[mode]}')
    return cls


def validate_gpu(plan):
    import mineprep
    import unreal as ue
    if plan['output_mode'] not in ('pcg', 'niagara'):
        return
    if len(plan['groups']) > 1:
        mineprep.warn(f"{plan['output_mode']}: {len(plan['models'])} 种模型，已自动分为 {len(plan['groups'])} 组（每组最多 256 种）。")
    limit = ue.SystemLibrary.get_console_variable_int_value('fx.MaxNiagaraGPUParticlesSpawnPerFrame') if plan['output_mode'] == 'niagara' else 0
    for group in plan['groups']:
        count = sum(len(plan['payloads'][str(i)]['pos']) for i in group)
        if count <= 0:
            continue
        side = math.isqrt(count - 1) + 1
        if side > 16384 or (limit > 0 and side * side > limit):
            raise ValueError(f'GPU 输出需要 {side}×{side} 个槽位，超过当前纹理／粒子容量。')


def ensure_color_space_mpc():
    """获取或补齐全局共享色彩参数集 /Game/Mineprep/材质/Core/MPC_色彩空间转换（保留用户自定义参数）。"""
    import unreal as ue
    mpc = None
    dirty = False
    if ue.EditorAssetLibrary.does_asset_exist(COLOR_SPACE_MPC):
        mpc = ue.load_asset(COLOR_SPACE_MPC)
        if not isinstance(mpc, ue.MaterialParameterCollection):
            raise TypeError(f'色彩空间参数集路径被其他类型占用：{COLOR_SPACE_MPC}')
    else:
        folder, _, asset_name = COLOR_SPACE_MPC.rpartition('/')
        mpc = ue.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name, folder, ue.MaterialParameterCollection, ue.MaterialParameterCollectionFactoryNew()
        )
        if mpc is None:
            raise RuntimeError(f'无法创建色彩空间参数集：{COLOR_SPACE_MPC}')
        dirty = True

    scalars = list(mpc.get_editor_property('scalar_parameters') or ())
    existing = {str(p.get_editor_property('parameter_name')) for p in scalars}
    for pname, default_val in COLOR_SPACE_MPC_DEFAULTS:
        if pname not in existing:
            sp = ue.CollectionScalarParameter()
            sp.set_editor_properties({'parameter_name': pname, 'default_value': float(default_val)})
            scalars.append(sp)
            dirty = True

    if dirty:
        mpc.set_editor_property('scalar_parameters', scalars)
        save_asset(mpc)
    return mpc


def attach_holdout_composite(actor, *, enable_fxaa=True):
    """为生成的网格体 Actor 挂载 HoldoutCompositeComponent 绕过后期调色，并可选开启 CompositeCore.ApplyFXAA 缓解视口锯齿。"""
    import unreal as ue
    hc_cls = getattr(ue, 'HoldoutCompositeComponent', None)
    if hc_cls is None:
        raise RuntimeError('当前编辑器未启用 HoldoutComposite 插件，无法挂载 HoldoutCompositeComponent。')
    if not actor.get_components_by_class(hc_cls):
        sds = ue.get_engine_subsystem(ue.SubobjectDataSubsystem)
        handles = sds.k2_gather_subobject_data_for_instance(actor)
        if not handles:
            raise RuntimeError(f'无法获取 Actor 子对象句柄：{actor.get_actor_label()}')
        params = ue.AddNewSubobjectParams(parent_handle=handles[0], new_class=hc_cls)
        _, fail = sds.add_new_subobject(params)
        if str(fail or '').strip():
            raise RuntimeError(f'挂载 HoldoutCompositeComponent 失败：{fail}')
    if enable_fxaa:
        world = ue.get_editor_subsystem(ue.UnrealEditorSubsystem).get_editor_world()
        ue.SystemLibrary.execute_console_command(world, 'CompositeCore.ApplyFXAA 1')
    return actor


def ensure_master_material(lit, mode='actors', *, bypass_filmic=False):
    """获取或创建标题母材质：M_TitleLit / M_TitleUnlit / M_TitleUnlitTrueColor（抵消 ACES Filmic 偏色）。"""
    import unreal as ue
    use_tc = (not lit) and (bypass_filmic is True or str(bypass_filmic).lower() == 'on')
    name = 'M_TitleLit' if lit else ('M_TitleUnlitTrueColor' if use_tc else 'M_TitleUnlit')
    path = f'{MATERIALS_FOLDER}/{name}'
    edit = ue.MaterialEditingLibrary

    material = None
    need_build = False
    if ue.EditorAssetLibrary.does_asset_exist(path):
        material = ue.load_asset(path)
        if not isinstance(material, ue.Material):
            raise TypeError(f'标题母材质路径被其他类型占用：{path}')
        if lit:
            # 检查旧版 M_TitleLit 是否已有 EmissiveBoost 标量参数，若无则就地升级节点图
            scalars = [str(n) for n in edit.get_scalar_parameter_names(material)]
            if 'EmissiveBoost' not in scalars:
                need_build = True
        elif use_tc:
            if ue.EditorAssetLibrary.get_metadata_tag(material, 'MineprepTrueColorRev') != _TRUE_COLOR_REV:
                need_build = True
    else:
        material = ue.AssetToolsHelpers.get_asset_tools().create_asset(
            name, MATERIALS_FOLDER, ue.Material, ue.MaterialFactoryNew()
        )
        if material is None:
            raise RuntimeError(f'无法创建母材质：{path}')
        need_build = True

    if need_build:
        edit.delete_all_material_expressions(material)
        material.set_editor_properties({
            'blend_mode': ue.BlendMode.BLEND_MASKED,
            'two_sided': False,
            'shading_model': ue.MaterialShadingModel.MSM_DEFAULT_LIT if lit else ue.MaterialShadingModel.MSM_UNLIT,
        })
        atlas = edit.create_material_expression(material, ue.MaterialExpressionTextureSampleParameter2D, -720, 0)
        atlas.set_editor_property('parameter_name', 'Atlas')
        atlas.set_editor_property('texture', ue.load_asset('/Engine/EngineResources/WhiteSquareTexture'))
        edit.connect_material_property(atlas, 'A', ue.MaterialProperty.MP_OPACITY_MASK)

        if lit:
            edit.connect_material_property(atlas, 'RGB', ue.MaterialProperty.MP_BASE_COLOR)
            emissive_param = edit.create_material_expression(material, ue.MaterialExpressionScalarParameter, -640, 220)
            emissive_param.set_editor_property('parameter_name', 'EmissiveBoost')
            emissive_param.set_editor_property('default_value', 0.0)
            mul = edit.create_material_expression(material, ue.MaterialExpressionMultiply, -320, 120)
            edit.connect_material_expressions(atlas, 'RGB', mul, 'A')
            edit.connect_material_expressions(emissive_param, '', mul, 'B')
            edit.connect_material_property(mul, '', ue.MaterialProperty.MP_EMISSIVE_COLOR)
            for prop, val, py in ((ue.MaterialProperty.MP_ROUGHNESS, 1.0, 320), (ue.MaterialProperty.MP_SPECULAR, 0.0, 400)):
                node = edit.create_material_expression(material, ue.MaterialExpressionConstant, -380, py)
                node.set_editor_property('r', val)
                edit.connect_material_property(node, '', prop)
        elif use_tc:
            # 1) 读取全局共享 MPC_色彩空间转换.ToneCurveEnabled（支持 RenderPanel 5 种色彩模式及 MRG 分支重载）；
            # 2) 暴露 TrueColorBoost 标量便于材质实例微调亮度；
            # 3) 接入 EyeAdaptationInverse 抵消场景自动曝光。
            mpc = ensure_color_space_mpc()
            mpc_node = edit.create_material_expression(material, ue.MaterialExpressionCollectionParameter, -720, 240)
            mpc_node.set_editor_properties({'collection': mpc, 'parameter_name': 'ToneCurveEnabled'})
            boost_param = edit.create_material_expression(material, ue.MaterialExpressionScalarParameter, -720, 340)
            boost_param.set_editor_properties({'parameter_name': 'TrueColorBoost', 'default_value': 1.0})

            custom = edit.create_material_expression(material, ue.MaterialExpressionCustom, -380, -40)
            inputs = []
            for in_name in ('LinearColor', 'ToneCurveEnabled', 'TrueColorBoost'):
                ci = ue.CustomInput()
                ci.set_editor_property('input_name', in_name)
                inputs.append(ci)
            custom.set_editor_properties({
                'description': 'InverseFilmToneMap',
                'output_type': ue.CustomMaterialOutputType.CMOT_FLOAT3,
                'inputs': inputs,
                'code': _INVERSE_FILMIC_HLSL,
            })
            edit.connect_material_expressions(atlas, 'RGB', custom, 'LinearColor')
            edit.connect_material_expressions(mpc_node, '', custom, 'ToneCurveEnabled')
            edit.connect_material_expressions(boost_param, '', custom, 'TrueColorBoost')
            eai = edit.create_material_expression(material, ue.MaterialExpressionEyeAdaptationInverse, -140, -40)
            edit.connect_material_expressions(custom, '', eai, '')
            edit.connect_material_property(eai, '', ue.MaterialProperty.MP_EMISSIVE_COLOR)
        else:
            edit.connect_material_property(atlas, 'RGB', ue.MaterialProperty.MP_EMISSIVE_COLOR)

        edit.recompile_material(material)
        if use_tc:
            ue.EditorAssetLibrary.set_metadata_tag(material, 'MineprepTrueColorRev', _TRUE_COLOR_REV)
        save_asset(material)

    usage = (
        ('used_with_instanced_static_meshes', ue.MaterialUsage.MATUSAGE_INSTANCED_STATIC_MESHES)
        if mode in ('ism', 'pcg') else (
            ('used_with_niagara_mesh_particles', ue.MaterialUsage.MATUSAGE_NIAGARA_MESH_PARTICLES)
            if mode == 'niagara' else None
        )
    )
    if usage and not material.get_editor_property(usage[0]):
        edit.set_base_material_usage(material, usage[1])
        edit.recompile_material(material)
        if not lit and bypass_filmic:
            ue.EditorAssetLibrary.set_metadata_tag(material, 'MineprepTrueColorRev', _TRUE_COLOR_REV)
        save_asset(material)
    return material


def import_word_materials(atlas_path, folder, word_tag, *, lighting='unlit', emissive=0.0, bypass_filmic=False, mode='actors'):
    """为单个词导入 T_Atlas 并生成 (MI_Body, MI_Outline, T_Atlas)。"""
    import unreal as ue
    tools = ue.AssetToolsHelpers.get_asset_tools()
    edit = ue.MaterialEditingLibrary

    tex_name = f'T_Atlas_{word_tag}'
    task = ue.AssetImportTask()
    task.filename = str(atlas_path)
    task.destination_path = folder
    task.destination_name = tex_name
    task.automated = True
    task.save = True
    task.replace_existing = True
    tools.import_asset_tasks([task])
    objs = task.get_objects()
    if not objs or not isinstance(objs[0], ue.Texture2D):
        raise RuntimeError(f'图集导入失败：{atlas_path}')
    atlas = objs[0]
    atlas.set_editor_properties({
        'srgb': True,
        'filter': ue.TextureFilter.TF_NEAREST,
        'mip_gen_settings': ue.TextureMipGenSettings.TMGS_NO_MIPMAPS,
        'compression_settings': ue.TextureCompressionSettings.TC_EDITOR_ICON,
    })
    save_asset(atlas)

    def make_mi(mi_name, is_lit, em_val, use_true_color=False):
        mi = tools.create_asset(mi_name, folder, ue.MaterialInstanceConstant, ue.MaterialInstanceConstantFactoryNew())
        if mi is None:
            raise RuntimeError(f'无法创建材质实例：{folder}/{mi_name}')
        parent_mat = ensure_master_material(is_lit, mode=mode, bypass_filmic=use_true_color)
        edit.set_material_instance_parent(mi, parent_mat)
        edit.set_material_instance_texture_parameter_value(mi, 'Atlas', atlas)
        if edit.get_material_instance_texture_parameter_value(mi, 'Atlas') != atlas:
            raise RuntimeError(f'无法绑定图集参数：{mi_name}')
        if is_lit and em_val > 0.0:
            edit.set_material_instance_scalar_parameter_value(mi, 'EmissiveBoost', float(em_val))
        edit.update_material_instance(mi)
        return save_asset(mi)

    color_mode = _norm_color_mode(bypass_filmic)
    # 仅在 color_mode == 'on'（原色材质）且无光照时走 M_TitleUnlitTrueColor；
    # 'holdout'（HoldoutComposite）自身已绕过后期，直接使用纯 M_TitleUnlit 避免重复逆调色。
    use_tc = bool(color_mode == 'on' and lighting != 'lit')
    mi_unlit = make_mi(f'MI_{word_tag}_TrueColor' if use_tc else f'MI_{word_tag}_Unlit', False, 0.0, use_true_color=use_tc)
    if lighting == 'lit':
        mi_lit = make_mi(f'MI_{word_tag}_Lit', True, emissive, use_true_color=False)
        return mi_lit, mi_unlit, atlas
    return mi_unlit, mi_unlit, atlas


def build_static_mesh(model, path, word_materials):
    """用 GeometryScript 构建多材质槽 StaticMesh，启用全精度 UV 与按槽投影控制。"""
    import unreal as ue
    dynamic = ue.DynamicMesh()
    ue.GeometryScript_Materials.enable_material_i_ds(dynamic)

    slot_defs = model['slot_defs']
    materials = []
    cast_shadow_flags = []
    for w_idx, is_outline in slot_defs:
        mi_body, mi_outline = word_materials[w_idx]
        mat = mi_outline if is_outline else mi_body
        materials.append(mat)
        # 仅受光主体投影；描边与无光照材质不投影
        cast_shadow_flags.append((not is_outline) and (mi_body != mi_outline))

    by_slot = {}
    for pts, uvs, slot in model['quads']:
        by_slot.setdefault(int(slot), []).append((pts, uvs))

    for slot, qlist in sorted(by_slot.items()):
        vertices, triangles, normals, uv0 = [], [], [], []
        for pts, uvs in qlist:
            u = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1], pts[1][2] - pts[0][2])
            v = (pts[2][0] - pts[0][0], pts[2][1] - pts[0][1], pts[2][2] - pts[0][2])
            cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            length = math.sqrt(cross[0] ** 2 + cross[1] ** 2 + cross[2] ** 2)
            if length < 1e-9:
                continue
            base = len(vertices)
            vertices.extend(ue.Vector(*p) for p in pts)
            nvec = ue.Vector(-cross[0] / length, -cross[1] / length, -cross[2] / length)
            normals.extend([nvec] * 4)
            uv0.extend(ue.Vector2D(*uv) for uv in uvs)
            triangles.extend((ue.IntVector(base, base + 1, base + 2), ue.IntVector(base, base + 2, base + 3)))
        if vertices:
            ue.GeometryScript_MeshEdits.append_buffers_to_mesh(
                dynamic,
                ue.GeometryScriptSimpleMeshBuffers(vertices=vertices, triangles=triangles, normals=normals, uv0=uv0),
                material_id=slot,
            )

    asset, outcome = ue.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(
        dynamic, path,
        ue.GeometryScriptCreateNewStaticMeshAssetOptions(enable_recompute_tangents=True, enable_collision=False),
    )
    if asset is None or outcome != ue.GeometryScriptOutcomePins.SUCCESS:
        raise RuntimeError(f'静态网格创建失败：{path} ({outcome})')

    for slot_idx, mat in enumerate(materials):
        asset.set_material(slot_idx, mat)

    subsystem = ue.get_editor_subsystem(ue.StaticMeshEditorSubsystem)
    build = subsystem.get_lod_build_settings(asset, 0)
    build.use_full_precision_u_vs = True
    subsystem.set_lod_build_settings(asset, 0, build)
    for sec_idx in range(asset.get_num_sections(0)):
        mat_slot = subsystem.get_lod_material_slot(asset, 0, sec_idx)
        cast = cast_shadow_flags[mat_slot] if mat_slot < len(cast_shadow_flags) else False
        subsystem.enable_section_cast_shadow(asset, cast, 0, sec_idx)
        subsystem.enable_section_affect_distance_field_lighting(asset, False, 0, sec_idx)
    return save_asset(asset)


def import_gpu_textures(files, folder):
    from mineprep.structure import import_structure_textures
    result = []
    for item in files:
        pair = import_structure_textures(item, destination=folder)[:2]
        for tex in pair:
            save_asset(tex)
            if (tex.blueprint_get_size_x(), tex.blueprint_get_size_y()) != (item['side'], item['side']):
                raise RuntimeError('GPU 结构纹理尺寸与编码结果不一致。')
        result.append(pair)
    return result


def spawn_empty_actor(location, rotation, label, folder_path, *, parent=None, rel_loc=None, rel_rot=None, rel_scale=None):
    import mineprep
    import unreal as ue
    subsystem = ue.get_editor_subsystem(ue.EditorActorSubsystem)
    cls = mineprep.uclass(EMPTY_BP)
    actor = subsystem.spawn_actor_from_class(cls, location, rotation)
    if actor is None:
        raise RuntimeError('无法创建标题空物体。')
    mineprep.set_actor_label(actor, label, unique=parent is None)
    actor.set_folder_path(folder_path)
    actor.root_component.set_mobility(ue.ComponentMobility.MOVABLE)
    if parent is not None:
        keep = ue.AttachmentRule.KEEP_WORLD
        if not actor.attach_to_actor(parent, '', keep, keep, keep, False):
            raise RuntimeError('无法挂载行空物体到标题根物体。')
        set_relative_transform(actor, rel_loc or (0, 0, 0), rel_rot or (0, 0, 0), rel_scale or (1, 1, 1))
    return actor


def set_relative_transform(actor, loc, rot_deg, scale):
    import unreal as ue
    tf = ue.Transform(
        location=ue.Vector(float(loc[0]), float(loc[1]), float(loc[2])),
        rotation=ue.Rotator(pitch=float(rot_deg[0]), yaw=float(rot_deg[1]), roll=float(rot_deg[2])),
        scale=ue.Vector(float(scale[0]), float(scale[1]), float(scale[2])),
    )
    actor.set_actor_relative_transform(tf, False, True)


def place_line_outputs(plan, meshes, gpu_textures, line_actor, label_prefix, cls, created, *, word_holdout=None):
    """在指定行空物体下挂载本行全部输出 Actor（支持按词自动挂载 HoldoutCompositeComponent）。"""
    import mineprep
    import unreal as ue
    mode = plan['output_mode']
    subsystem = ue.get_editor_subsystem(ue.EditorActorSubsystem)
    actors = []
    holdout_map = word_holdout or {}

    def _model_needs_holdout(m_idx):
        if not holdout_map:
            return False
        mdef = plan['models'][m_idx]
        return any(holdout_map.get(w_idx, False) for w_idx, _ in mdef.get('slot_defs', ()))

    def spawn_child(child_label):
        actor = subsystem.spawn_actor_from_class(
            cls, line_actor.get_actor_location(), line_actor.get_actor_rotation()
        )
        if actor is None:
            raise RuntimeError('无法创建标题输出 Actor。')
        created.append(actor)
        actors.append(actor)
        mineprep.set_actor_label(actor, child_label, unique=False)
        actor.set_folder_path(line_actor.get_folder_path())
        return actor

    def attach_child(actor, pivot=(0.0, 0.0, 0.0)):
        for comp in actor.get_components_by_class(ue.SceneComponent):
            comp.set_mobility(ue.ComponentMobility.MOVABLE)
        keep = ue.AttachmentRule.KEEP_WORLD
        if not actor.attach_to_actor(line_actor, '', keep, keep, keep, False):
            raise RuntimeError('无法挂载输出 Actor 到行空物体。')
        actor.set_actor_relative_transform(
            ue.Transform(location=ue.Vector(float(pivot[0]), float(pivot[1]), float(pivot[2]))),
            False, True,
        )

    if mode in ('actors', 'words', 'merged'):
        for item in plan['items']:
            m_idx = item['model_idx']
            hint = item.get('label_hint') or ''
            child_label = hint if mode == 'words' and hint else (f'{label_prefix}_{hint}' if mode == 'actors' and hint else label_prefix)
            actor = spawn_child(child_label)
            actor.static_mesh_component.set_static_mesh(meshes[m_idx])
            if _model_needs_holdout(m_idx):
                attach_holdout_composite(actor, enable_fxaa=True)
            attach_child(actor, item['pivot'])
    elif mode == 'ism':
        for i, mesh_asset in enumerate(meshes):
            actor = spawn_child(f'{label_prefix}_ISM_{i + 1}')
            comp = actor.root_component
            comp.set_static_mesh(mesh_asset)
            comp.clear_instances()
            mineprep.add_packed_instances(comp, plan['payloads'][str(i)])
            if _model_needs_holdout(i):
                attach_holdout_composite(actor, enable_fxaa=True)
            attach_child(actor)
    else:
        if any(holdout_map.values()):
            mineprep.warn(f'{mode.upper()} 不支持 Holdout，请改用原色材质或网格体输出。')
        for idx, (ids, pair) in enumerate(zip(plan['groups'], gpu_textures), 1):
            actor = spawn_child(f'{label_prefix}_{mode.upper()}_{idx}')
            palette = [meshes[i] for i in ids]
            if mode == 'pcg':
                actor.set_editor_properties({
                    'Blocks': [ue.SystemLibrary.get_soft_object_path(m) for m in palette],
                    'PosTex': pair[0],
                    'RotTex': pair[1],
                })
            else:
                actor.set_editor_property('方块', palette)
                actor.root_component.set_variable_texture('方块位置纹理', pair[0])
                actor.root_component.set_variable_texture('方块旋转纹理', pair[1])
                lo, hi = plan['bounds']
                bounds = ue.Box(min=ue.Vector(*lo), max=ue.Vector(*hi))
                bounds.is_valid = True
                actor.root_component.set_system_fixed_bounds(bounds)
            attach_child(actor)
    return actors
