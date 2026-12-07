"""Editor-side publishing for Mineprep's skinned GLBs with embedded base colours."""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import unreal

from .glb import cache_model_source, clean_asset_name, embedded_base_color_surfaces
from mineprep.prep import prep_texture

SKIN_MATERIAL = '/Game/Mineprep/材质/皮肤/Core/皮肤_Steve'
TRANSLUCENT_SKIN = '/Game/Mineprep/材质/半透明Core/LabPBR半透明1_Inst'
RECIPE = 'Mineprep.Model.Recipe'
COMPLETE = 'Mineprep.Model.Complete'
SOURCE = 'Mineprep.Model.Source'
CONTENT_HASH = 'Mineprep.Model.ContentHash'
FAMILY = 'Mineprep.Model.Family'


def pipeline(*, combine_by_skeleton=False):
    p = unreal.InterchangeGenericAssetsPipeline()
    p.asset_type_sub_folders = False
    p.scene_name_sub_folder = False
    p.import_offset_uniform_scale = 1
    p.import_offset_rotation = unreal.Rotator()
    p.import_offset_translation = unreal.Vector()

    p.mesh_pipeline.import_static_meshes = False
    p.mesh_pipeline.import_skeletal_meshes = True
    p.mesh_pipeline.create_physics_asset = False
    p.animation_pipeline.import_animations = False
    p.material_pipeline.import_materials = False
    p.material_pipeline.texture_pipeline.import_textures = False
    if combine_by_skeleton:
        p.mesh_pipeline.combine_skeletal_meshes_behavior = unreal.InterchangeCombineSkeletalMeshesBehavior.BY_SKELETON

    p.common_meshes_properties.keep_sections_separate = True
    p.common_meshes_properties.recompute_normals = False
    p.common_meshes_properties.recompute_tangents = True
    p.common_meshes_properties.use_full_precision_u_vs = True
    p.common_skeletal_meshes_and_animations_properties.skeleton = None
    p.common_skeletal_meshes_and_animations_properties.use_t0_as_ref_pose = False
    return p


def import_glb(folder, path, pipeline, mesh=None):
    parameters = unreal.ImportAssetParameters()
    parameters.is_automated = True
    parameters.replace_existing = mesh is not None
    if mesh is not None:
        parameters.reimport_asset = mesh
    parameters.override_pipelines = [unreal.SoftObjectPath(pipeline.get_path_name())]
    manager = unreal.InterchangeManager.get_interchange_manager_scripted()
    source = unreal.InterchangeManager.create_source_data(str(path))
    return manager.import_asset(folder, source, parameters) or []


def _import_texture(folder, image, mime):
    suffix = {'image/png': '.png', 'image/jpeg': '.jpg'}[mime]
    cache = Path(unreal.Paths.project_intermediate_dir()) / 'MineprepModels'
    path = cache_model_source(cache, 'Skin' + suffix, image)
    task = unreal.AssetImportTask()
    task.filename = str(path)
    task.destination_path = folder
    task.automated = True
    task.save = False
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    textures = task.get_objects()
    if len(textures) != 1 or not isinstance(textures[0], unreal.Texture2D):
        raise RuntimeError('Failed to import GLB skin: ' + str(path))
    return textures[0]


def _reimport_texture_in_place(asset, image, mime):
    suffix = {'image/png': '.png', 'image/jpeg': '.jpg'}[mime]
    cache = Path(unreal.Paths.project_intermediate_dir()) / 'MineprepModels'
    path = cache_model_source(cache, 'Skin' + suffix, image)
    folder = asset.get_path_name().rsplit('/', 1)[0]
    task = unreal.AssetImportTask()
    task.filename = str(path)
    task.destination_path = folder
    task.destination_name = asset.get_name()
    task.automated = True
    task.replace_existing = True
    task.save = False
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    textures = task.get_objects()
    if len(textures) != 1 or not isinstance(textures[0], unreal.Texture2D):
        raise RuntimeError('Failed to reimport GLB skin in place: ' + asset.get_path_name())
    return textures[0]


def _disable_uvlock(material):
    """Mobs never need block UV-lock; explicitly disable `uvlock` on mob material instances."""
    mel = unreal.MaterialEditingLibrary
    if 'uvlock' in [str(n) for n in mel.get_static_switch_parameter_names(material)]:
        mel.set_material_instance_static_switch_parameter_value(material, 'uvlock', False)


def _update_skin_instance(material, texture, template=SKIN_MATERIAL):
    mel = unreal.MaterialEditingLibrary
    template_asset = unreal.load_asset(template)
    if isinstance(template_asset, unreal.MaterialInstanceConstant) and material.parent != template_asset.parent:
        mel.set_material_instance_parent(material, template_asset)
    material.modify()
    mel.set_material_instance_texture_parameter_value(material, '纹理贴图', texture)
    if mel.get_material_instance_texture_parameter_value(material, '纹理贴图') != texture:
        raise RuntimeError('Failed to update skin texture in place')
    _disable_uvlock(material)
    mel.update_material_instance(material)
    return material


def skin_instance(texture, destination, created, template=SKIN_MATERIAL):
    material = unreal.EditorAssetLibrary.duplicate_asset(template, destination)
    if not material:
        raise RuntimeError('Failed to duplicate skin material')
    created.append(material)

    # UE 5.7+ 的 setter 可能恒返回 False，需通过回读参数确认是否绑定成功
    unreal.MaterialEditingLibrary.set_material_instance_texture_parameter_value(material, '纹理贴图', texture)
    if unreal.MaterialEditingLibrary.get_material_instance_texture_parameter_value(material, '纹理贴图') != texture:
        raise RuntimeError('Failed to assign skin texture')
    _disable_uvlock(material)
    unreal.MaterialEditingLibrary.update_material_instance(material)
    return material


def _reference_bones(mesh):
    component = unreal.SkeletalMeshComponent()
    component.set_skeletal_mesh_asset(mesh)
    result = {}
    for index in range(component.get_num_bones()):
        bone = component.get_bone_name(index)
        result[str(bone)] = (str(component.get_parent_bone(bone)), component.get_ref_pose_transform(index))
    return result


def _check_reimport(existing, preview, allow_pose_change, allow_additive_leaf_bones=False):
    before, after = _reference_bones(existing), _reference_bones(preview)
    before_parents = {name: parent for name, (parent, _) in before.items()}
    after_parents = {name: parent for name, (parent, _) in after.items()}
    removed = sorted(set(before_parents) - set(after_parents))
    added = sorted(set(after_parents) - set(before_parents))
    reparented = sorted(b for b in (set(before_parents) & set(after_parents)) if before_parents[b] != after_parents[b])
    if removed or reparented:
        parts = []
        if removed:
            parts.append('removed=' + ','.join(removed))
        if reparented:
            parts.append('reparented=' + ','.join(reparented))
        raise ValueError(
            f'骨骼名称或层级有变化，请更换保存名称 / Bone hierarchy changed ({"; ".join(parts)}).'
        )
    if added and not allow_additive_leaf_bones:
        raise ValueError(
            f'骨骼新增 ({",".join(added)})，请启用骨架升级或更换保存名称 / Added bones ({",".join(added)}).'
        )
    if not allow_pose_change and any(not pose.is_near_equal(after[name][1])
                                     for name, (_, pose) in before.items()):
        raise ValueError('Bone reference pose changed. Choose a new save name.')
    return added


def _surface_suffix(slot: str, base: str) -> str:
    prefix = base.lower() + '_'
    raw = slot[len(prefix):] if slot.lower().startswith(prefix) else slot
    return clean_asset_name(raw) or clean_asset_name(slot) or 'Surface'


def _tag(asset, metadata):
    for key, value in metadata.items():
        unreal.EditorAssetLibrary.set_metadata_tag(asset, key, value)


def _import(target, path, owner, metadata, allow_pose_change, shared_materials,
            face_spec=None, register_curves=(), face_options=None,
            target_skeleton=None, skeleton_owner=None,
            clean_surface_names=False, surface_base_name=None, surface_owner=None,
            allow_additive_leaf_bones=False, upgrade_report=None):
    folder, name, existing = target
    lib = unreal.EditorAssetLibrary

    shared_skel_path = None
    shared_skel_obj = None
    if isinstance(target_skeleton, unreal.Skeleton):
        shared_skel_obj = target_skeleton
        shared_skel_path = target_skeleton.get_path_name().split('.')[0]
    elif isinstance(target_skeleton, str) and target_skeleton.strip():
        shared_skel_path = target_skeleton.strip().split('.')[0]
        if lib.does_asset_exist(shared_skel_path):
            loaded = unreal.load_asset(shared_skel_path)
            if not isinstance(loaded, unreal.Skeleton):
                raise ValueError('Target skeleton path is not a Skeleton: ' + shared_skel_path)
            if skeleton_owner is not None:
                mismatched = [
                    k for k, v in skeleton_owner.items()
                    if str(lib.get_metadata_tag(loaded, k) or '') != str(v)
                ]
                if mismatched:
                    raise ValueError(
                        f'Foreign or mismatched shared Skeleton at {shared_skel_path} '
                        f'(metadata mismatch: {", ".join(mismatched)})'
                    )
            shared_skel_obj = loaded

    if not existing and shared_skel_path is None and lib.does_asset_exist(folder + '/SK_' + name):
        raise ValueError('Skeleton name is occupied. Choose a different save name.')
    if existing and shared_skel_obj is not None and existing.skeleton != shared_skel_obj:
        raise ValueError(
            f'Existing mesh skeleton mismatch: expected {shared_skel_path}, '
            f'got {existing.skeleton.get_path_name() if existing.skeleton else None}'
        )

    surfaces = embedded_base_color_surfaces(path.read_bytes())
    stage = '/Game/mc/entity/__import_' + uuid4().hex
    moved = []
    attached = False

    def publish(asset, destination):
        if not lib.rename_asset(asset.get_path_name(), destination):
            raise RuntimeError('Could not move imported asset to ' + destination)
        moved.append(destination)
        return asset

    try:
        objects = import_glb(stage, path, pipeline(combine_by_skeleton=True))
        meshes = [o for o in objects if isinstance(o, unreal.SkeletalMesh)]
        skeletons = [o for o in objects if isinstance(o, unreal.Skeleton)]
        if len(meshes) != 1 or len(skeletons) != 1 or meshes[0].skeleton != skeletons[0]:
            raise RuntimeError('Expected one Skeletal Mesh and one shared Skeleton')
        preview = meshes[0]
        added_bones = []
        if existing:
            added_bones = _check_reimport(
                existing, preview, allow_pose_change,
                allow_additive_leaf_bones=allow_additive_leaf_bones,
            )
        if upgrade_report is not None:
            upgrade_report['added_bones'] = list(added_bones)

        slot_names = [str(slot.material_slot_name) for slot in preview.materials]
        if not slot_names or len(set(slot_names)) != len(slot_names) or not surfaces.keys() >= set(slot_names):
            raise RuntimeError('GLB material slots do not match embedded base-color surfaces')

        surf_owner = surface_owner or owner
        existing_recipe = lib.get_metadata_tag(existing, RECIPE) if existing else None
        allowed_recipes = {surf_owner[RECIPE], owner[RECIPE]}
        if existing_recipe:
            allowed_recipes.add(existing_recipe)

        def save(asset, content_hash):
            _tag(asset, {SOURCE: surf_owner[SOURCE], RECIPE: surf_owner[RECIPE], CONTENT_HASH: content_hash})
            if not lib.save_loaded_asset(asset):
                raise RuntimeError('Failed to save ' + asset.get_path_name())

        def reuse(destination, cls, content_hash, *, allow_hash_update=False):
            if not lib.does_asset_exist(destination):
                return None, None
            asset = unreal.load_asset(destination)
            asset_recipe = lib.get_metadata_tag(asset, RECIPE) if isinstance(asset, cls) else ''
            if (not isinstance(asset, cls) or lib.get_metadata_tag(asset, SOURCE) != surf_owner[SOURCE]
                    or asset_recipe not in allowed_recipes):
                raise ValueError('GLB material or texture name is occupied. Choose a different save name: ' + destination)
            if lib.get_metadata_tag(asset, CONTENT_HASH) != content_hash:
                if allow_hash_update:
                    return None, asset
                raise ValueError('GLB asset hash collision. Choose a different save name: ' + destination)
            if asset_recipe != surf_owner[RECIPE]:
                _tag(asset, {RECIPE: surf_owner[RECIPE]})
                if not lib.save_loaded_asset(asset):
                    raise RuntimeError('Failed to save ' + asset.get_path_name())
            return asset, None

        surf_base = clean_asset_name(surface_base_name or name) or name
        unique_tex_hashes = {hashlib.sha256(surfaces[s][0]).hexdigest() for s in slot_names}
        non_face_slots = [s for s in slot_names if s not in ('Face2D', 'Face3D')]

        slot_materials = ({slot: shared_materials[slot] for slot in slot_names}
                          if shared_materials is not None else {})
        published_textures = {}
        used_tex_dsts = set()
        for slot in (slot_names if shared_materials is None else ()):
            image, mime, alpha_mode = surfaces[slot]
            texture_hash = hashlib.sha256(image).hexdigest()
            texture = published_textures.get(texture_hash)
            if texture is None:
                if clean_surface_names:
                    if len(unique_tex_hashes) == 1:
                        texture_dst = f'{folder}/T_{surf_base}'
                    else:
                        suffix = _surface_suffix(slot, surf_base)
                        texture_dst = f'{folder}/T_{surf_base}_{suffix}'
                        if texture_dst in used_tex_dsts:
                            texture_dst = f'{folder}/T_{surf_base}_{suffix}_{texture_hash[:6]}'
                    used_tex_dsts.add(texture_dst)
                else:
                    texture_dst = f'{folder}/T_{name}_{texture_hash[:8]}'
                texture, stale_tex = reuse(
                    texture_dst, unreal.Texture2D, texture_hash,
                    allow_hash_update=clean_surface_names,
                )
                if texture is None:
                    if stale_tex is not None:
                        texture = _reimport_texture_in_place(stale_tex, image, mime)
                        prep_texture(texture)
                    else:
                        source_texture = _import_texture(stage, image, mime)
                        prep_texture(source_texture)
                        texture = publish(source_texture, texture_dst)
                    save(texture, texture_hash)
                published_textures[texture_hash] = texture
            if slot in ('Face2D', 'Face3D') and face_spec is not None:
                from mineprep.mob.face import create_face2d_material, create_face3d_material
                material_hash, norm_opts = _face_material_recipe(slot, texture_hash, face_spec, face_options)
                if clean_surface_names:
                    material_dst = f'{folder}/MI_{surf_base}_{slot}'
                else:
                    material_dst = f'{folder}/MI_{name}_{slot}_{material_hash[:8]}'
                instance, stale_mi = reuse(
                    material_dst, unreal.MaterialInstanceConstant, material_hash,
                    allow_hash_update=clean_surface_names,
                )
                if instance is None:
                    created = []
                    try:
                        if slot == 'Face2D':
                            instance = create_face2d_material(
                                texture, material_dst, face_spec, created, options=norm_opts, existing=stale_mi,
                            )
                        else:
                            instance = create_face3d_material(
                                texture, material_dst, face_spec, created, options=norm_opts, existing=stale_mi,
                            )
                    finally:
                        moved.extend(asset.get_path_name().split('.')[0] for asset in created)
                    save(instance, material_hash)
                slot_materials[slot] = instance
                continue
            template = TRANSLUCENT_SKIN if alpha_mode == 'BLEND' else SKIN_MATERIAL
            recipe = json.dumps([template, texture_hash])
            material_hash = hashlib.sha256(recipe.encode('utf-8')).hexdigest()
            if clean_surface_names:
                if len(non_face_slots) == 1:
                    material_dst = f'{folder}/MI_{surf_base}'
                else:
                    material_dst = f'{folder}/MI_{surf_base}_{_surface_suffix(slot, surf_base)}'
            else:
                material_dst = f'{folder}/MI_{name}_{material_hash[:8]}'
            instance, stale_mi = reuse(
                material_dst, unreal.MaterialInstanceConstant, material_hash,
                allow_hash_update=clean_surface_names,
            )
            if instance is None:
                if stale_mi is not None:
                    instance = _update_skin_instance(stale_mi, texture, template)
                else:
                    created = []
                    try:
                        instance = skin_instance(texture, material_dst, created, template)
                    finally:
                        moved.extend(asset.get_path_name().split('.')[0] for asset in created)
                save(instance, material_hash)
            slot_materials[slot] = instance

        is_shared_skeleton = shared_skel_path is not None
        if existing:
            mesh, skeleton = existing, existing.skeleton
            p = pipeline(combine_by_skeleton=True)
            p.common_skeletal_meshes_and_animations_properties.skeleton = skeleton
            # Never let a secondary mesh overwrite a shared family master skeleton's reference pose.
            p.mesh_pipeline.update_skeleton_reference_pose = False if is_shared_skeleton else allow_pose_change
            result = import_glb(folder, path, p, mesh)
            if mesh not in result or mesh.skeleton != skeleton:
                raise RuntimeError('GLB reimport did not retain the existing mesh and Skeleton')
        elif shared_skel_obj is not None:
            # Import fresh mesh bound directly to an existing shared family Skeleton.
            bind_stage = stage + '/bind'
            p = pipeline(combine_by_skeleton=True)
            p.common_skeletal_meshes_and_animations_properties.skeleton = shared_skel_obj
            p.mesh_pipeline.update_skeleton_reference_pose = False
            bound = import_glb(bind_stage, path, p)
            bound_meshes = [o for o in bound if isinstance(o, unreal.SkeletalMesh)]
            if len(bound_meshes) != 1 or bound_meshes[0].skeleton != shared_skel_obj:
                got = bound_meshes[0].skeleton.get_path_name() if bound_meshes and bound_meshes[0].skeleton else None
                raise ValueError(
                    f'GLB is not compatible with shared Skeleton {shared_skel_path} (got {got})'
                )
            mesh, skeleton = bound_meshes[0], shared_skel_obj
            publish(mesh, folder + '/SKM_' + name)
        else:
            mesh, skeleton = preview, preview.skeleton
            skel_dst = shared_skel_path or (folder + '/SK_' + name)
            publish(skeleton, skel_dst)
            publish(mesh, folder + '/SKM_' + name)

        slots = list(mesh.materials)
        if {str(slot.material_slot_name) for slot in slots} != slot_materials.keys():
            raise RuntimeError('GLB material slots changed during reimport')
        for slot in slots:
            slot.material_interface = slot_materials[str(slot.material_slot_name)]
        mesh.set_editor_property('materials', slots)
        attached = existing is not None

        detected_face_mode = (
            '3d' if 'Face3D' in slot_materials else ('2d' if 'Face2D' in slot_materials else 'none')
        )
        from mineprep.mob.face import setup_face_skeleton
        if register_curves or detected_face_mode in ('2d', '3d'):
            setup_face_skeleton(
                skeleton,
                register_curves or None,
                mesh=mesh,
                spec=face_spec,
                mode=detected_face_mode,
                options=face_options,
            )
        else:
            setup_face_skeleton(skeleton, (), mesh=mesh, mode='none')
        _tag(skeleton, skeleton_owner if skeleton_owner is not None else owner)
        _tag(mesh, {**owner, **metadata, COMPLETE: '1'})
        for asset in (skeleton, mesh):
            if not lib.save_loaded_asset(asset):
                raise RuntimeError('Failed to save ' + asset.get_path_name())
        return mesh
    except Exception:
        if not attached:
            for destination in reversed(moved):
                lib.delete_asset(destination)
        raise
    finally:
        if lib.does_directory_exist(stage):
            lib.delete_directory(stage)


def _face_material_recipe(slot: str, texture_hash: str, face_spec: dict, face_options=None) -> tuple[str, dict]:
    from mineprep.mob.face import FACE2D_MATERIAL_VERSION, FACE3D_MATERIAL_VERSION, normalize_face_options
    norm_opts = normalize_face_options(face_options, spec=face_spec)
    if slot == 'Face2D':
        recipe = json.dumps(
            [f'Face2D_v{FACE2D_MATERIAL_VERSION}', texture_hash, face_spec, norm_opts['brow_blink_follow']],
            sort_keys=True,
        )
    elif slot == 'Face3D':
        recipe = json.dumps(
            [
                f'Face3D_v{FACE3D_MATERIAL_VERSION}',
                texture_hash,
                face_spec.get('mouth'),
                face_spec.get('tex_size'),
                face_spec.get('brow_3d_hex'),
                norm_opts['mouth_cavity_color'],
            ],
            sort_keys=True,
        )
    else:
        raise ValueError('Unsupported face material slot: ' + slot)
    return hashlib.sha256(recipe.encode('utf-8')).hexdigest(), norm_opts


def sync_face_material_slot(mesh, folder: str, name: str, *, owner: dict, face_mode: str, face_spec: dict | None, face_options=None):
    """Ensure a reused mesh's Face2D/Face3D slot matches current material options without re-running Interchange.

    Returns True when up-to-date or updated in place, False if not applicable, or None if the caller must reimport.
    """
    if face_mode not in ('2d', '3d') or face_spec is None:
        return False
    slot_name = 'Face3D' if face_mode == '3d' else 'Face2D'
    lib = unreal.EditorAssetLibrary
    mel = unreal.MaterialEditingLibrary
    slots = list(mesh.materials)
    target_slot = next((s for s in slots if str(s.material_slot_name) == slot_name), None)
    if target_slot is None or target_slot.material_interface is None:
        return None
    cur_mi = target_slot.material_interface
    texture = mel.get_material_instance_texture_parameter_value(cur_mi, '纹理贴图')
    texture_hash = str(lib.get_metadata_tag(texture, CONTENT_HASH) or '').strip() if texture is not None else ''
    if not texture_hash:
        return None
    material_hash, norm_opts = _face_material_recipe(slot_name, texture_hash, face_spec, face_options)
    if lib.get_metadata_tag(cur_mi, CONTENT_HASH) == material_hash:
        return True
    material_dst = f'{folder}/MI_{name}_{slot_name}_{material_hash[:8]}'
    instance = None
    if lib.does_asset_exist(material_dst):
        asset = unreal.load_asset(material_dst)
        if (isinstance(asset, unreal.MaterialInstanceConstant)
                and lib.get_metadata_tag(asset, SOURCE) == owner[SOURCE]
                and lib.get_metadata_tag(asset, RECIPE) == owner[RECIPE]
                and lib.get_metadata_tag(asset, CONTENT_HASH) == material_hash):
            instance = asset
        else:
            return None
    if instance is None:
        from mineprep.mob.face import create_face2d_material, create_face3d_material
        if slot_name == 'Face2D':
            instance = create_face2d_material(texture, material_dst, face_spec, options=norm_opts)
        else:
            instance = create_face3d_material(texture, material_dst, face_spec, options=norm_opts)
        _tag(instance, {SOURCE: owner[SOURCE], RECIPE: owner[RECIPE], CONTENT_HASH: material_hash})
        if not lib.save_loaded_asset(instance):
            raise RuntimeError('Failed to save ' + instance.get_path_name())
    target_slot.material_interface = instance
    mesh.set_editor_property('materials', slots)
    if not lib.save_loaded_asset(mesh):
        raise RuntimeError('Failed to save ' + mesh.get_path_name())
    return True


def publish_skinned_glb(target, path, *, owner, metadata=None, allow_pose_change=False,
                        shared_materials=None, face_spec=None, register_curves=(), face_options=None,
                        target_skeleton=None, skeleton_owner=None,
                        clean_surface_names=False, surface_base_name=None, surface_owner=None,
                        allow_additive_leaf_bones=False, upgrade_report=None):
    """Publish a GLB; shared_materials maps slot names to existing material instances."""
    try:
        return _import(
            target, path, owner, metadata or {}, allow_pose_change, shared_materials,
            face_spec=face_spec, register_curves=register_curves, face_options=face_options,
            target_skeleton=target_skeleton, skeleton_owner=skeleton_owner,
            clean_surface_names=clean_surface_names, surface_base_name=surface_base_name,
            surface_owner=surface_owner, allow_additive_leaf_bones=allow_additive_leaf_bones,
            upgrade_report=upgrade_report,
        )
    except Exception as exc:
        raise RuntimeError(f'{path}: {exc}') from exc
