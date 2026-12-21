"""Runtime MaterialInstanceConstant creation for shipped `M_Face2D` and `M_Face3D` masters."""
from __future__ import annotations

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

from ..rig_assets import load_material
from .protocol import (
    EYE_HIGHLIGHT_DEFAULT_TEX,
    EYE_HIGHLIGHT_FALLBACK_TEX,
    FACE2D_CORE_MATERIAL,
    FACE3D_CORE_MATERIAL,
    hex_to_linear_rgba,
    normalize_face_options,
)


def _copy_labpbr_defaults(instance) -> None:
    """Sync LabPBR defaults from `皮肤_Steve` so face and body match seamlessly under lighting."""
    mel = unreal.MaterialEditingLibrary
    steve_ref = unreal.load_asset('/Game/Mineprep/材质/皮肤/Core/皮肤_Steve')
    if not steve_ref:
        return
    for sname in ('照明强度', '单面', '发光亮度', '法线强度', '视差凹凸强度'):
        mel.set_material_instance_scalar_parameter_value(
            instance, sname, mel.get_material_instance_scalar_parameter_value(steve_ref, sname),
        )
    for vname in ('不透明R~G+B*A', '金属/高光/粗糙/孔隙率', '次表面颜色RGB+透射A', '纹理颜色'):
        mel.set_material_instance_vector_parameter_value(
            instance, vname, mel.get_material_instance_vector_parameter_value(steve_ref, vname),
        )
    if 'uvlock' in [str(n) for n in mel.get_static_switch_parameter_names(instance)]:
        mel.set_material_instance_static_switch_parameter_value(instance, 'uvlock', False)


def _load_default_eye_highlight_tex():
    tex = unreal.load_asset(EYE_HIGHLIGHT_DEFAULT_TEX)
    if tex is None:
        tex = unreal.load_asset(EYE_HIGHLIGHT_FALLBACK_TEX)
    return tex


def _apply_eye_effect_defaults(instance) -> None:
    """Explicitly override eye effect parameters on the MI so they appear in Dynamic Material details."""
    mel = unreal.MaterialEditingLibrary
    default_hl = _load_default_eye_highlight_tex()
    if default_hl is not None:
        mel.set_material_instance_texture_parameter_value(instance, '眼睛高光贴图', default_hl)
    mel.set_material_instance_scalar_parameter_value(instance, '眼睛发光强度', 0.0)
    mel.set_material_instance_vector_parameter_value(
        instance, '眼睛发光颜色RGB+覆盖A', unreal.LinearColor(1.0, 1.0, 1.0, 0.0),
    )
    mel.set_material_instance_scalar_parameter_value(instance, '眼白发光', 0.0)


def _warn_face(msg: str) -> None:
    try:
        from mineprep import utils
        utils.warn(msg)
    except Exception:
        if unreal is not None:
            unreal.log_warning(msg)


def create_face2d_material(
    texture, destination: str, spec: dict, created: list | None = None, *, options: dict | None = None,
    existing=None,
):
    """Create or update in-place a MaterialInstanceConstant from `M_Face2D` matching LabPBR defaults."""
    if unreal is None:
        raise RuntimeError('create_face2d_material requires Unreal Editor')
    mel = unreal.MaterialEditingLibrary
    opts = normalize_face_options(options, spec=spec)
    parent = load_material(FACE2D_CORE_MATERIAL)
    if isinstance(existing, unreal.MaterialInstanceConstant):
        instance = existing
        instance.modify()
    else:
        folder, asset_name = destination.rsplit('/', 1)
        instance = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew(),
        )
        if not isinstance(instance, unreal.MaterialInstanceConstant):
            raise RuntimeError('Failed to create Face2D material instance: ' + destination)
        if created is not None:
            created.append(instance)
    mel.set_material_instance_parent(instance, parent)
    _copy_labpbr_defaults(instance)

    mel.set_material_instance_texture_parameter_value(instance, '纹理贴图', texture)
    if mel.get_material_instance_texture_parameter_value(instance, '纹理贴图') != texture:
        raise RuntimeError('Failed to assign Face2D skin texture')

    tw, th = spec['tex_size']
    mel.set_material_instance_scalar_parameter_value(instance, 'TexWidth', float(tw))
    mel.set_material_instance_scalar_parameter_value(instance, 'TexHeight', float(th))
    mel.set_material_instance_scalar_parameter_value(instance, 'UseBrows', 1.0 if spec.get('use_brows') else 0.0)
    mel.set_material_instance_scalar_parameter_value(instance, 'UseMouth', 1.0 if spec.get('use_mouth') else 0.0)
    mel.set_material_instance_scalar_parameter_value(instance, 'PixelSnap', float(spec.get('pixel_snap', 0.0)))
    brow_follow = bool(opts.get('brow_blink_follow', False))
    brow_follow_val = (float(spec.get('brow_blink_dip', 0.90)) / 0.90) if brow_follow else 0.0
    mel.set_material_instance_scalar_parameter_value(instance, 'BrowFollowBlink', brow_follow_val)

    for param_name, key in (
        ('Rect_Eye_L', 'eye_l'), ('Rect_Eye_R', 'eye_r'),
        ('Rect_Pupil_L', 'pupil_l'), ('Rect_Pupil_R', 'pupil_r'),
        ('Rect_Brow_L', 'brow_l'), ('Rect_Brow_R', 'brow_r'),
        ('Rect_Mouth', 'mouth'),
    ):
        rect = spec.get(key) or (0, 0, 0, 0)
        mel.set_material_instance_vector_parameter_value(
            instance, param_name, unreal.LinearColor(*(float(x) for x in rect)),
        )

    sclera_rgba = hex_to_linear_rgba(spec.get('sclera_hex', '#ffffff'), float(spec.get('sclera_alpha', 1.0)))
    mel.set_material_instance_vector_parameter_value(instance, 'ScleraColor', unreal.LinearColor(*sclera_rgba))
    mouth_alpha = float(spec.get('mouth_alpha', 0.0))
    mouth_rgba = hex_to_linear_rgba(spec.get('mouth_hex', '#5a2220'), mouth_alpha)
    mel.set_material_instance_vector_parameter_value(instance, 'MouthColor', unreal.LinearColor(*mouth_rgba))
    _apply_eye_effect_defaults(instance)
    mel.update_material_instance(instance)
    return instance


def create_face3d_material(
    texture, destination: str, spec: dict | None = None, created: list | None = None,
    *, uv_slide_mode: int = 0, face_u_grad=None, face_v_grad=None, options: dict | None = None,
    existing=None,
):
    """Create or update in-place a MaterialInstanceConstant from `M_Face3D`.

    - `uv_slide_mode=0`: Bone-invariant analytic slide (for standard 3D mobs, unsplit or split-head).
    - `uv_slide_mode=1`: Geometric `(PosCurr - PosBind)` projection (for Tier-3 custom multi-bone split heads).
    """
    if unreal is None:
        raise RuntimeError('create_face3d_material requires Unreal Editor')
    mel = unreal.MaterialEditingLibrary
    opts = normalize_face_options(options, spec=spec)
    parent = load_material(FACE3D_CORE_MATERIAL)
    if isinstance(existing, unreal.MaterialInstanceConstant):
        instance = existing
        instance.modify()
    else:
        folder, asset_name = destination.rsplit('/', 1)
        instance = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew(),
        )
        if not isinstance(instance, unreal.MaterialInstanceConstant):
            raise RuntimeError('Failed to create Face3D material instance: ' + destination)
        if created is not None:
            created.append(instance)
    mel.set_material_instance_parent(instance, parent)
    _copy_labpbr_defaults(instance)

    mel.set_material_instance_texture_parameter_value(instance, '纹理贴图', texture)
    if mel.get_material_instance_texture_parameter_value(instance, '纹理贴图') != texture:
        raise RuntimeError('Failed to assign Face3D skin texture')

    mel.set_material_instance_scalar_parameter_value(instance, 'UVSlideMode', float(uv_slide_mode))
    cavity_rgba = hex_to_linear_rgba(opts['mouth_cavity_color'], 1.0)
    mel.set_material_instance_vector_parameter_value(instance, 'MouthCavityColor', unreal.LinearColor(*cavity_rgba))
    if spec:
        tw, th = spec['tex_size']
        mel.set_material_instance_scalar_parameter_value(instance, 'TexWidth', float(tw))
        mel.set_material_instance_scalar_parameter_value(instance, 'TexHeight', float(th))
        if (spec.get('use_mouth') and spec.get('mouth')
                and not spec.get('keep_3d_lip_uv') and spec.get('mouth_style') != 'anime_patch'):
            mx0, my0, mx1, my1 = (float(x) for x in spec['mouth'])
            mel.set_material_instance_vector_parameter_value(
                instance, 'Rect_Mouth_UV', unreal.LinearColor(mx0 / tw, my0 / th, mx1 / tw, my1 / th),
            )
        brow_hex = spec.get('brow_3d_hex')
        if brow_hex:
            brow_rgba = hex_to_linear_rgba(brow_hex, 1.0)
        else:
            brow_rgba = (0.0, 0.0, 0.0, 0.0)
        mel.set_material_instance_vector_parameter_value(
            instance, 'BrowColor', unreal.LinearColor(*brow_rgba),
        )
    else:
        mel.set_material_instance_vector_parameter_value(
            instance, 'BrowColor', unreal.LinearColor(0.0, 0.0, 0.0, 0.0),
        )
    _apply_eye_effect_defaults(instance)
    if face_u_grad is not None:
        mel.set_material_instance_vector_parameter_value(
            instance, 'FaceU_Grad', unreal.LinearColor(float(face_u_grad[0]), float(face_u_grad[1]), float(face_u_grad[2]), 0.0),
        )
    if face_v_grad is not None:
        mel.set_material_instance_vector_parameter_value(
            instance, 'FaceV_Grad', unreal.LinearColor(float(face_v_grad[0]), float(face_v_grad[1]), float(face_v_grad[2]), 0.0),
        )
    mel.update_material_instance(instance)
    return instance


# Backwards-compatible aliases
face2d_material_instance = create_face2d_material
face3d_material_instance = create_face3d_material
