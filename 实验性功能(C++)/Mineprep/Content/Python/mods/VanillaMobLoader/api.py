"""UE 主线程中的目录加载与生物资产构建；不依赖面板。"""
from dataclasses import replace
import hashlib
import math
import time

import mineprep

from .assets import AssetStore, CACHE
from . import composition, java_models, names

_jobs = set()
_building = False


class _Cancelled(Exception):
    pass


class _Job:
    def __init__(self, operation, cache, stall_timeout, on_progress, on_stall, on_done):
        self.state, self.result, self.error = 'running', None, None
        self.store = AssetStore(cache)
        self.timeout = float(stall_timeout)
        self.on_progress, self.on_stall = on_progress, on_stall
        self._runner = None
        _jobs.add(self)
        self._runner = self._run(operation, on_done)

    @property
    def done(self):
        return self.state in ('completed', 'failed', 'cancelled')

    def status(self):
        return dict(state=self.state, result=self.result, error=self.error)

    def cancel(self):
        if self.state != 'running':
            return
        self.state = 'cancelling'
        self.store.close()
        if self._runner and not self._runner.advancing:
            self._runner.destroy()

    def check(self):
        if self.state == 'cancelling':
            raise _Cancelled()

    def progress(self, text):
        if self.on_progress:
            self.on_progress(text)
        self.check()

    def wait(self, futures):
        pending = dict(futures)
        last = time.monotonic()
        while pending:
            self.check()
            done = [f for f in pending if f.done()]
            if done:
                last = time.monotonic()
                for future in done:
                    self.store.futures.discard(future)
                    yield pending.pop(future), future
            elif time.monotonic() - last >= self.timeout:
                if not self.on_stall or not self.on_stall():
                    raise TimeoutError(f'{self.timeout:g} 秒内没有资源处理完成')
                self.check()
                last = time.monotonic()
            else:
                yield None  # 调用方逐帧让出主线程。

    @mineprep.asynctask
    def _run(self, operation, on_done):
        try:
            yield
            self.check()
            self.result = yield from operation(self)
            self.check()
            self.state = 'completed'
        except (GeneratorExit, _Cancelled):
            self.state = 'cancelled'
        except Exception as exc:
            self.state, self.error = 'failed', f'{type(exc).__name__}: {exc}'
        finally:
            self.store.close()
            _jobs.discard(self)
            if on_done:
                on_done(self)


def _start(operation, cache, stall_timeout, on_progress, on_stall, on_done):
    if not math.isfinite(float(stall_timeout)) or float(stall_timeout) <= 0:
        raise ValueError('stall_timeout 必须为正有限数')
    return _Job(operation, cache, stall_timeout, on_progress, on_stall, on_done)


def _serialized_build(operation, job):
    global _building
    # Interchange and asset rename can pump Slate. A nested build must wait.
    while _building:
        job.check()
        yield
    _building = True
    try:
        return (yield from operation(job))
    finally:
        _building = False


def _load_catalog_step(job, refresh):
    job.progress(mineprep.i18n('读取生物目录', 'Reading mob catalog'))
    catalog = None if refresh else job.store.cached_catalog()
    if catalog is None:
        future = job.store.submit(job.store.refresh_catalog)
        for event in job.wait({future: None}):
            if event is None:
                yield
            else:
                catalog, _saved = event[1].result()
    return catalog


def load_catalog(*, refresh=False, cache=CACHE, stall_timeout=10,
                 on_progress=None, on_stall=None, on_done=None):
    """优先本地目录缓存；缺失或 refresh=True 时后台下载，不刷新缩略图。"""
    def operation(job):
        catalog = yield from _load_catalog_step(job, refresh)
        return dict(catalog=catalog, warnings=['目录缓存未保存'] if job.store.unsaved else [])
    return _start(operation, cache, stall_timeout, on_progress, on_stall, on_done)


def _resolve_keys(catalog, entities):
    items = [entities] if isinstance(entities, str) else list(entities)
    if not items or any(not isinstance(item, str) or not item for item in items):
        raise ValueError('请选择存在的生物英文 ID 或目录 key')
    keys = []
    for item in items:
        if item in catalog.by_key:
            keys.append(item)
            continue
        folded = item.casefold()
        matches = [entry.key for entry in catalog.entries if entry.id.casefold() == folded]
        if not matches:
            raise ValueError(f'找不到生物 ID: {item}')
        if len(matches) > 1:
            raise ValueError(f'生物 ID 不唯一，请改传完整 key: {item} -> {matches}')
        keys.append(matches[0])
    if len(set(keys)) != len(keys):
        raise ValueError('请选择存在且不重复的生物条目 key')
    return keys


def _prepare_build(catalog, keys, save_path, name, layer_expansion, random_scale,
                   prefer_java, edit_rig, conflict_policy, face='none', face_options=None, bend='none', bevel=0.0,
                   extrude='none'):
    from mineprep.model.bevel import normalize_bevel
    from mineprep.mob.face import normalize_face_mode, normalize_face_options
    from .bend import BEND_PROFILES, normalize_bend_mode
    from .extrude import glb_has_overlay_bones, normalize_extrude_mode

    face_mode = normalize_face_mode(face)
    bend_mode = normalize_bend_mode(bend)
    bevel_px = normalize_bevel(bevel)
    extrude_mode = normalize_extrude_mode(extrude)
    if face_options:
        normalize_face_options(face_options)  # validate user overrides early before resolving template spec
    if not keys or any(k not in catalog.by_key for k in keys) or len(set(keys)) != len(keys):
        raise ValueError('请选择存在且不重复的生物条目 key')
    if conflict_policy not in ('error', 'keep_first'):
        raise ValueError('conflict_policy 须为 error 或 keep_first')
    entries = [catalog.by_key[k] for k in keys]
    explicit_name = bool(name)
    model = java_models.find(entries, mineprep.paths.glb, prefer_java)
    profile = java_models.edit_profile(model[0].name) if model else None
    rig_profile = profile if edit_rig else None
    source = 'java_glb' if model else 'cem'
    face_spec = None
    effective_face = 'none'
    face_warning = None
    if face_mode != 'none':
        if model:
            face_spec = java_models.face_spec_for(model[0])
            if face_spec is None:
                face_warning = f'表情未应用：当前尚未收录 {model[0].stem} 的五官模板'
            elif face_mode == '3d' and not face_spec.get('supports_3d', False):
                raise ValueError(f'{model[0].stem} 当前仅支持 2d 表情模式，请使用 face="2d"')
            else:
                effective_face = face_mode
        else:
            face_warning = '表情未应用：当前仅支持本地 Java GLB'
    norm_face_opts = normalize_face_options(face_options, spec=face_spec)
    effective_bend = 'none'
    bend_warning = None
    if bend_mode != 'none':
        if not model:
            bend_warning = '四肢弯曲未应用：当前仅支持本地 Java GLB'
        elif not rig_profile:
            bend_warning = '四肢弯曲未应用：需要启用标准编辑骨架'
        elif rig_profile not in BEND_PROFILES:
            bend_warning = f'四肢弯曲未应用：当前暂不支持 {model[0].stem} 的程序化弯曲'
        else:
            effective_bend = bend_mode
    effective_extrude = 'none'
    extrude_warning = None
    if extrude_mode != 'none':
        if not model:
            extrude_warning = '外层挤出未应用：当前仅支持本地 Java GLB'
        elif not glb_has_overlay_bones(model[0].read_bytes(), extrude_mode):
            extrude_warning = f'外层挤出未应用：{model[0].stem} 不含对应的外层骨骼'
        else:
            effective_extrude = extrude_mode
    auto_name = composition.automatic_name(entries, effective_face, effective_bend, bevel_px, effective_extrude)
    raw_auto_name = composition.automatic_name(entries, face_mode, bend_mode, bevel_px, extrude_mode)
    folder, resolved_name = composition.destination(save_path, name or auto_name)
    default_save_dir = str(composition.DEFAULT_SAVE_PATH).rstrip('/')
    req_save_dir = str(save_path or '').rstrip('/')
    default_destination = (req_save_dir == default_save_dir) and (
        not explicit_name or resolved_name in (auto_name, raw_auto_name)
    )
    entry = entries[0] if model else composition.aggregate_entry(entries, resolved_name, layer_expansion, random_scale, bevel_px)
    asset_name = resolved_name + '_Raw' if profile and not edit_rig and not explicit_name else resolved_name
    recipe = f'{entry.key}:{rig_profile}' if rig_profile else entry.key
    if effective_bend != 'none':
        recipe = f'{recipe}:bend_{effective_bend}'
    if effective_face != 'none':
        recipe = f'{recipe}:face_{effective_face}'
    if bevel_px > 0.0 and model:
        recipe = f'{recipe}:bevel'
    if effective_extrude != 'none' and model:
        recipe = f'{recipe}:extrude_{effective_extrude}'
    label = ('Java GLB / FK' if rig_profile else 'Java GLB') if model else 'CEM'
    if effective_bend != 'none':
        label = f'{label} / {effective_bend.capitalize()}'
    if effective_face != 'none':
        label = f'{label} / {effective_face.upper()}'
    if bevel_px > 0.0:
        label = f'{label} / Bevel {bevel_px:g}'
    if effective_extrude != 'none':
        label = f'{label} / Extrude({effective_extrude})'
    return dict(entries=entries, folder=folder, asset_name=asset_name, model=model,
                rig_profile=rig_profile, source=source, entry=entry, recipe=recipe, label=label, keys=keys,
                face_mode=effective_face, face_spec=face_spec, face_options=norm_face_opts, face_warning=face_warning,
                bend_mode=effective_bend, bend_warning=bend_warning, bevel=bevel_px,
                extrude_mode=effective_extrude, extrude_warning=extrude_warning,
                default_destination=default_destination, custom_face_options=bool(face_options))


def resolve_builtin_library_mesh_path(spec, *, try_split_head=None):
    """若本次导入选项与内置生物库完全一致且未指定自定义目标，返回内置 ``SKM_*`` 资产路径以直接复用。"""
    if spec.get('source') != 'java_glb' or not spec.get('model'):
        return None
    if not spec.get('default_destination', False):
        return None
    if float(spec.get('bevel', 0.0) or 0.0) > 0.0:
        return None
    if spec.get('extrude_mode', 'none') != 'none':
        return None
    if spec.get('custom_face_options', False):
        return None

    raw_model_path = spec['model'][0]
    mob_id = raw_model_path.stem
    if mob_id.endswith('_baby'):
        return None

    expected_profile = java_models.edit_profile(raw_model_path.name)
    if spec.get('rig_profile') != expected_profile:
        return None

    face_mode = spec.get('face_mode', 'none')
    expected_face = '2d' if spec.get('face_spec') is not None else 'none'
    if face_mode != expected_face:
        return None

    effective_split = (
        bool(face_mode != 'none' and expected_profile == 'biped')
        if try_split_head is None
        else bool(try_split_head)
    )
    if effective_split:
        return None

    bend_mode = spec.get('bend_mode', 'none')
    if bend_mode == 'none':
        skm_name = f'SKM_{mob_id}'
    elif mob_id in ('player', 'player_slim') and bend_mode in ('smooth', 'sharp', 'segment'):
        skm_name = f'SKM_{mob_id}_{bend_mode.capitalize()}'
    else:
        return None

    if expected_profile == 'biped':
        category = 'Biped'
    elif expected_profile == 'quadruped_edit':
        category = 'Quadruped'
    else:
        category = 'Other'

    from .skeleton_compat import DEFAULT_LIBRARY_ROOT
    return f'{DEFAULT_LIBRARY_ROOT}/{category}/{mob_id}/{skm_name}'


def inspect_build_asset_status(
    catalog,
    entry_keys,
    *,
    save_path=composition.DEFAULT_SAVE_PATH,
    name='',
    prefer_java=True,
    edit_rig=True,
    try_split_head=None,
    face='none',
    face_options=None,
    bend='none',
    bevel=0.0,
    extrude='none',
    asset_exists=None,
):
    """快速预判当前选择与参数将会复用内置库、复用已有资产还是新导入模型。

    返回 `(status, asset_name, asset_path)`，其中 `status` 为 `'builtin' | 'existing' | 'import' | 'conflict'`。
    """
    keys = [entry_keys] if isinstance(entry_keys, str) else list(entry_keys or ())
    if not keys or catalog is None:
        return 'none', '', ''
    spec = _prepare_build(
        catalog, keys, save_path, name, 0.01, 0.001,
        prefer_java, edit_rig, 'keep_first',
        face=face, face_options=face_options, bend=bend, bevel=bevel, extrude=extrude,
    )
    checker = asset_exists
    if checker is None:
        import unreal
        checker = unreal.EditorAssetLibrary.does_asset_exist

    builtin_path = resolve_builtin_library_mesh_path(spec, try_split_head=try_split_head)
    if builtin_path and checker(builtin_path):
        return 'builtin', builtin_path.rsplit('/', 1)[-1], builtin_path

    dest_name = f"SKM_{spec['asset_name']}"
    dest_path = f"{spec['folder']}/{dest_name}"
    if checker(dest_path):
        if asset_exists is not None:
            return 'existing', dest_name, dest_path
        from . import importer
        try:
            importer.composition_target(
                spec['recipe'], spec['folder'], spec['asset_name'],
                spec['source'], spec['keys'], reload=False,
            )
            return 'existing', dest_name, dest_path
        except ValueError:
            return 'conflict', dest_name, dest_path
    return 'import', dest_name, dest_path


def _build_entity_step(job, catalog, spec, *, layer_expansion, random_scale,
                       reload, try_split_head, use_physics, rebuild_physics,
                       conflict_policy, on_conflict):
    import unreal
    from mineprep.model.bevel import BEVEL_META_WIDTH
    from mineprep.mob.face import FACE_META_VERSION, FACE_SPEC_VERSION, supported_face_curves
    from . import bend_solver, importer, java_import, physics as physics_mod, skeleton_compat
    from .bend import BEND_META_MODE
    from .extrude import EXTRUDE_META_MODE

    names.register(catalog)
    entry = spec['entry']
    keys = spec['keys']
    source = spec['source']
    model = spec['model']
    folder = spec['folder']
    asset_name = spec['asset_name']
    recipe = spec['recipe']
    face_mode = spec['face_mode']
    face_spec = spec['face_spec']
    face_options = spec.get('face_options')
    bend_mode = spec.get('bend_mode', 'none')
    bevel_px = float(spec.get('bevel', 0.0) or 0.0)
    bevel_tag = f'{bevel_px:.4g}' if bevel_px > 0.0 else ''
    extrude_mode = spec.get('extrude_mode', 'none')
    extrude_tag = extrude_mode if extrude_mode != 'none' else ''
    face_curves = tuple(supported_face_curves(face_spec, face_mode, face_options)) if face_mode != 'none' else ()
    display_name = names.text(entry.name)
    warnings = [w for w in (spec.get('face_warning'), spec.get('bend_warning'), spec.get('extrude_warning')) if w]
    if not reload and not rebuild_physics:
        builtin_path = resolve_builtin_library_mesh_path(spec, try_split_head=try_split_head)
        if builtin_path and unreal.EditorAssetLibrary.does_asset_exist(builtin_path):
            from mineprep.model.assets import COMPLETE
            builtin_mesh = unreal.load_asset(builtin_path)
            if (
                isinstance(builtin_mesh, unreal.SkeletalMesh)
                and unreal.EditorAssetLibrary.get_metadata_tag(builtin_mesh, COMPLETE) == '1'
            ):
                job.progress(mineprep.i18n('复用内置生物库 · {name}', 'Reusing built-in library · {name}').format(
                    name=display_name))
                return dict(
                    mesh=builtin_mesh, warnings=warnings, path=builtin_mesh.get_path_name(), name=str(display_name),
                    mob_id=model[0].stem,
                    full_mesh=builtin_mesh, head_mesh=None,
                    physics_asset=builtin_mesh.get_editor_property('physics_asset'),
                    head_physics_asset=None,
                    reused=True, reused_builtin=True, source=source, rig_profile=spec['rig_profile'],
                    face_mode=face_mode, bend_mode=bend_mode, bevel=bevel_px, extrude_mode=extrude_mode,
                )
    pa_snapshot = None
    if use_physics and not rebuild_physics:
        pa_snapshot = physics_mod.snapshot_existing_physics_assets(folder, asset_name)
    job.progress(mineprep.i18n('准备 {name} · {source}', 'Preparing {name} · {source}').format(
        name=display_name, source=spec['label']))
    target = importer.composition_target(recipe, folder, asset_name, source, keys, reload)
    mesh = target[2]
    raw_model_path = model[0] if model else None
    source_current = False
    if model:
        path, version = model
        path = java_models.import_source(path, job.store.cache, spec['rig_profile'],
                                         face_mode=face_mode, face_spec=face_spec, face_options=face_options,
                                         bend_mode=bend_mode, bevel=bevel_px, extrude_mode=extrude_mode)
        if mesh is not None and not reload:
            lib = unreal.EditorAssetLibrary
            face_meta_ok = (face_mode == 'none') or (lib.get_metadata_tag(mesh, FACE_META_VERSION) == FACE_SPEC_VERSION)
            bend_meta_ok = (bend_mode == 'none') or (lib.get_metadata_tag(mesh, BEND_META_MODE) == bend_mode)
            bevel_meta_ok = (lib.get_metadata_tag(mesh, BEVEL_META_WIDTH) == bevel_tag)
            extrude_meta_ok = (lib.get_metadata_tag(mesh, EXTRUDE_META_MODE) == extrude_tag)
            source_current = (
                lib.get_metadata_tag(mesh, java_import.SOURCE_HASH) == hashlib.sha256(path.read_bytes()).hexdigest()
                and face_meta_ok
                and bend_meta_ok
                and bevel_meta_ok
                and extrude_meta_ok
            )
    reused = (mesh is not None and not reload and (source_current if model else True))
    if reused and model and face_mode != 'none':
        from mineprep.model.assets import RECIPE as ASSET_RECIPE, SOURCE as ASSET_SOURCE, sync_face_material_slot
        if sync_face_material_slot(
            mesh, folder, asset_name,
            owner={ASSET_SOURCE: 'java_glb', ASSET_RECIPE: recipe},
            face_mode=face_mode, face_spec=face_spec, face_options=face_options,
        ) is None:
            reused = False
    if not reused:
        if model:
            job.progress(mineprep.i18n('导入 {name} · {source}', 'Importing {name} · {source}').format(
                name=display_name, source=spec['label']))
            mesh = java_import.build(entry, keys, target, path, version, recipe=recipe,
                                     face_spec=face_spec, register_curves=face_curves,
                                     face_options=face_options, bevel=bevel_px, extrude_mode=extrude_mode)
        else:
            mesh, cem_warnings = yield from _build_cem(job, catalog, spec['entries'], keys, entry, target,
                                                       layer_expansion, random_scale, conflict_policy, on_conflict,
                                                       bevel=bevel_px)
            warnings.extend(cem_warnings)
    if mesh is None:
        raise RuntimeError('未生成生物网格体')
    full_mesh = mesh
    if model and (bend_mode != 'none' or unreal.EditorAssetLibrary.get_metadata_tag(full_mesh, BEND_META_MODE) not in ('', 'none')):
        bend_solver.attach_bend_post_process(full_mesh, bend_mode=bend_mode)
    head_mesh = None
    if try_split_head is None:
        try_split_head = bool(face_mode != 'none' and spec['rig_profile'] == 'biped')
    if try_split_head:
        if model:
            try:
                base_split_path = java_models.import_source(raw_model_path, job.store.cache, spec['rig_profile'],
                                                            bend_mode=bend_mode, bevel=bevel_px, extrude_mode=extrude_mode)
                parts = java_models.split_source(base_split_path, job.store.cache,
                                                 face_mode=face_mode, face_spec=face_spec, face_options=face_options,
                                                 bend_mode=bend_mode, bevel=bevel_px, extrude_mode=extrude_mode)
            except (OSError, ValueError) as exc:
                warnings.append('头身分离未应用：' + str(exc))
            else:
                lib = unreal.EditorAssetLibrary
                surfaces = {str(slot.material_slot_name): slot.material_interface for slot in full_mesh.materials}
                outputs = {}
                for part, part_path in parts.items():
                    job.check()
                    part_recipe = recipe + ':' + part
                    part_target = importer.composition_target(part_recipe, folder, asset_name + '_' + part,
                                                              source, keys, reload)
                    output = part_target[2]
                    source_hash = hashlib.sha256(part_path.read_bytes()).hexdigest()
                    part_face_ok = (
                        part != 'head' or face_mode == 'none'
                        or lib.get_metadata_tag(output, FACE_META_VERSION) == FACE_SPEC_VERSION
                    ) if output is not None else False
                    part_bend_ok = (
                        part != 'body' or bend_mode == 'none'
                        or lib.get_metadata_tag(output, BEND_META_MODE) == bend_mode
                    ) if output is not None else False
                    part_bevel_ok = (lib.get_metadata_tag(output, BEVEL_META_WIDTH) == bevel_tag) if output is not None else False
                    part_extrude_ok = (lib.get_metadata_tag(output, EXTRUDE_META_MODE) == extrude_tag) if output is not None else False
                    geo_current = (
                        output is not None
                        and lib.get_metadata_tag(output, java_import.SOURCE_HASH) == source_hash
                        and part_face_ok
                        and part_bend_ok
                        and part_bevel_ok
                        and part_extrude_ok
                    )
                    mat_slots_match = (
                        output is not None
                        and all(slot.material_interface == surfaces.get(str(slot.material_slot_name))
                                for slot in output.materials)
                    )
                    if (geo_current and not reload and not mat_slots_match
                            and {str(s.material_slot_name) for s in output.materials} <= surfaces.keys()):
                        part_slots = list(output.materials)
                        for s in part_slots:
                            s.material_interface = surfaces[str(s.material_slot_name)]
                        output.set_editor_property('materials', part_slots)
                        if not lib.save_loaded_asset(output):
                            raise RuntimeError('Failed to save ' + output.get_path_name())
                        mat_slots_match = True
                    current = geo_current and mat_slots_match
                    reused = reused and current and not reload
                    if not current or reload:
                        job.progress(mineprep.i18n('导入 {name} · {source}', 'Importing {name} · {source}').format(
                            name=display_name, source=part))
                        output = java_import.build(
                            entry, keys, part_target, part_path, version,
                            recipe=part_recipe, shared_materials=surfaces,
                            face_spec=face_spec if part == 'head' else None,
                            register_curves=face_curves if part == 'head' else (),
                            face_options=face_options if part == 'head' else None,
                            bevel=bevel_px,
                            extrude_mode=extrude_mode,
                        )
                    if part == 'body' and (bend_mode != 'none' or lib.get_metadata_tag(output, BEND_META_MODE) not in ('', 'none')):
                        bend_solver.attach_bend_post_process(output, bend_mode=bend_mode)
                    outputs[part] = output
                mesh, head_mesh = outputs['body'], outputs['head']
        else:
            warnings.append('头身分离未应用：当前仅支持本地 Java GLB')
    rig_profile = spec['rig_profile']
    if model and raw_model_path is not None:
        mob_id = raw_model_path.stem
        skeleton_compat.configure_entity_skeleton(
            full_mesh, mob_id=mob_id, rig_profile=rig_profile, part='full', face_mode=face_mode, save=True,
        )
        if mesh is not None and mesh != full_mesh:
            skeleton_compat.configure_entity_skeleton(
                mesh, mob_id=mob_id, rig_profile=rig_profile, part='body', face_mode='none', save=True,
            )
        if head_mesh is not None:
            skeleton_compat.configure_entity_skeleton(
                head_mesh, mob_id=mob_id, rig_profile=rig_profile, part='head', face_mode=face_mode, save=True,
            )
    phys_info = physics_mod.ensure_entity_physics(
        full_mesh,
        body_mesh=mesh if mesh != full_mesh else None,
        head_mesh=head_mesh,
        asset_name=asset_name,
        folder=folder,
        rig_profile=rig_profile,
        physics=use_physics,
        rebuild_physics=rebuild_physics,
        save=True,
        pre_reload_snapshot=pa_snapshot,
    )
    warnings.extend(phys_info['warnings'])

    from . import mount_sockets
    same_mesh = (mesh == full_mesh)
    mount_info = mount_sockets.ensure_entity_mount_sockets(
        full_mesh,
        body_mesh=None if same_mesh else mesh,
        mob_id=(raw_model_path.stem if (model and raw_model_path is not None) else asset_name),
        rig_profile=rig_profile,
        rebuild=False,
        save=True,
    )
    if mount_info['full_mesh'] is not None:
        full_mesh = mount_info['full_mesh']
        if same_mesh:
            mesh = full_mesh
    if not same_mesh and mount_info['body_mesh'] is not None:
        mesh = mount_info['body_mesh']
    warnings.extend(mount_info['warnings'])

    return dict(mesh=mesh, warnings=warnings, path=mesh.get_path_name(), name=str(display_name),
                mob_id=raw_model_path.stem if model else None,
                full_mesh=full_mesh, head_mesh=head_mesh,
                physics_asset=phys_info['physics_asset'],
                head_physics_asset=phys_info['head_physics_asset'],
                mount_sockets=mount_info['sockets'],
                reused=reused, source=source, rig_profile=rig_profile, face_mode=face_mode,
                bend_mode=bend_mode, bevel=bevel_px, extrude_mode=extrude_mode)


def build_entity(catalog, entry_keys, *, save_path=composition.DEFAULT_SAVE_PATH, name='',
                 layer_expansion=0.01, random_scale=0.001, reload=False,
                 prefer_java=True, edit_rig=True, try_split_head=None, face='none', face_options=None,
                 bend='none', bevel=0.0, extrude='none',
                 physics=True, rebuild_physics=False,
                 conflict_policy='error', cache=CACHE, stall_timeout=10,
                 on_progress=None, on_conflict=None, on_stall=None, on_done=None):
    """构建/复用资产，不放置 Actor。未显式传 try_split_head 时，人形启用表情默认头身分离，四足/其他默认一体模型。"""
    from mineprep.model.bevel import normalize_bevel
    from mineprep.mob.face import normalize_face_mode
    from .bend import normalize_bend_mode
    from .extrude import normalize_extrude_mode

    face_mode = normalize_face_mode(face)
    bend_mode = normalize_bend_mode(bend)
    bevel_px = normalize_bevel(bevel)
    extrude_mode = normalize_extrude_mode(extrude)
    split_head_flag = None if try_split_head is None else bool(try_split_head)
    keys = [entry_keys] if isinstance(entry_keys, str) else list(entry_keys)
    spec = _prepare_build(catalog, keys, save_path, name, layer_expansion, random_scale,
                          prefer_java, edit_rig, conflict_policy, face=face_mode, face_options=face_options,
                          bend=bend_mode, bevel=bevel_px, extrude=extrude_mode)

    def operation(job):
        return (yield from _build_entity_step(
            job, catalog, spec,
            layer_expansion=layer_expansion, random_scale=random_scale,
            reload=reload, try_split_head=split_head_flag,
            use_physics=physics, rebuild_physics=rebuild_physics,
            conflict_policy=conflict_policy, on_conflict=on_conflict,
        ))
    return _start(lambda job: _serialized_build(operation, job), cache, stall_timeout, on_progress, on_stall, on_done)


def place_built_npc(result, *, placement, scale, anim_set, style, label=None, require_anim=True):
    """Use the source species even if the user renamed the imported mesh."""
    from mineprep.mob import npc
    return npc.place_npc(
        result['mesh'], mob_id=result['mob_id'], head_mesh=result['head_mesh'],
        placement=placement, scale=scale, anim_set=anim_set, style=style,
        label=str(label) if label is not None else result['name'],
        require_anim=require_anim, select=True,
    )


def create_built_npc_blueprint(
    result,
    *,
    folder,
    base_name,
    scale=1.0,
    anim_set,
    style='default',
    require_anim=True,
    overwrite=False,
    sync_browser=True,
):
    """基于已构建/复用的生物网格资产生成可复用的轻量 NPC 子蓝图（默认不覆盖同名，冲突时按网格规则补后缀）。"""
    from mineprep.mob import npc
    return npc.create_npc_blueprint(
        result['mesh'],
        folder=folder,
        bp_name=base_name,
        use_bp_prefix=True,
        mob_id=result['mob_id'],
        head_mesh=result['head_mesh'],
        scale=float(scale),
        anim_set=anim_set,
        style=style,
        require_anim=require_anim,
        overwrite=overwrite,
        save=True,
        sync_browser=sync_browser,
        face_mode=result.get('face_mode', 'none'),
        bend_mode=result.get('bend_mode', 'none'),
        bevel=float(result.get('bevel', 0.0) or 0.0),
        extrude_mode=result.get('extrude_mode', 'none'),
        raw_rig=bool(result.get('source') == 'java_glb' and not result.get('rig_profile')),
        display_name=result.get('name'),
    )


def build_npc_blueprint(entity, *, catalog=None, refresh=False, scale=1.0,
                        save_path=composition.DEFAULT_SAVE_PATH, name='',
                        layer_expansion=0.01, random_scale=0.001, reload=False,
                        prefer_java=True, edit_rig=True, try_split_head=False, face='none', face_options=None,
                        bend='none', bevel=0.0, extrude='none',
                        physics=True, rebuild_physics=False,
                        anim_style='default', require_anim=True,
                        overwrite=False, sync_browser=True,
                        conflict_policy='error', cache=CACHE, stall_timeout=10,
                        on_progress=None, on_conflict=None, on_stall=None, on_done=None):
    """按英文 ID 构建或复用网格资产，并生成可拖入场景/PCG 的轻量 NPC 子蓝图资产，返回异步任务句柄。"""
    return _start_entity_job(
        entity, catalog=catalog, refresh=refresh, scale=scale, save_path=save_path, name=name,
        layer_expansion=layer_expansion, random_scale=random_scale, reload=reload,
        prefer_java=prefer_java, edit_rig=edit_rig, try_split_head=try_split_head,
        face=face, face_options=face_options, bend=bend, bevel=bevel, extrude=extrude,
        physics=physics, rebuild_physics=rebuild_physics, anim_style=anim_style, require_anim=require_anim,
        conflict_policy=conflict_policy, cache=cache, stall_timeout=stall_timeout,
        on_progress=on_progress, on_conflict=on_conflict, on_stall=on_stall, on_done=on_done,
        mode='blueprint', overwrite=overwrite, sync_browser=sync_browser,
    )


def spawn(entity, *, catalog=None, refresh=False, scale=1.0, target=None, label=None,
          save_path=composition.DEFAULT_SAVE_PATH, name='',
          layer_expansion=0.01, random_scale=0.001, reload=False,
          prefer_java=True, edit_rig=True, try_split_head=None, face='none', face_options=None,
          bend='none', bevel=0.0, extrude='none',
          physics=True, rebuild_physics=False,
          npc=False, anim_style='default', require_anim=True,
          conflict_policy='error', cache=CACHE, stall_timeout=10,
          on_progress=None, on_conflict=None, on_stall=None, on_done=None):
    """按英文 ID（或目录 key / 组合列表）在内部完成目录查找、构建并放置 Actor，返回任务句柄。

    当 ``npc=True`` 时，校验目标为单个活体生物且有已打包 NPC 动画集后，放置 ``通用NPC`` 实例。
    """
    return _start_entity_job(
        entity, catalog=catalog, refresh=refresh, scale=scale, save_path=save_path, name=name,
        layer_expansion=layer_expansion, random_scale=random_scale, reload=reload,
        prefer_java=prefer_java, edit_rig=edit_rig, try_split_head=try_split_head,
        face=face, face_options=face_options, bend=bend, bevel=bevel, extrude=extrude,
        physics=physics, rebuild_physics=rebuild_physics, anim_style=anim_style, require_anim=require_anim,
        conflict_policy=conflict_policy, cache=cache, stall_timeout=stall_timeout,
        on_progress=on_progress, on_conflict=on_conflict, on_stall=on_stall, on_done=on_done,
        mode='npc' if npc else 'mob', target=target, label=label,
    )


def _start_entity_job(entity, *, mode, catalog, refresh, scale, save_path, name,
                      layer_expansion, random_scale, reload, prefer_java, edit_rig, try_split_head,
                      face, face_options, bend, bevel, extrude, physics, rebuild_physics,
                      anim_style, require_anim, conflict_policy, cache, stall_timeout,
                      on_progress, on_conflict, on_stall, on_done,
                      target=None, label=None, overwrite=False, sync_browser=False):
    from mineprep.model.bevel import normalize_bevel
    from mineprep.mob.face import normalize_face_mode, normalize_face_options
    from .bend import normalize_bend_mode
    from .extrude import normalize_extrude_mode

    face_mode = normalize_face_mode(face)
    bend_mode = normalize_bend_mode(bend)
    bevel_px = normalize_bevel(bevel)
    extrude_mode = normalize_extrude_mode(extrude)
    if face_options:
        normalize_face_options(face_options)  # validate early; template defaults merge in _prepare_build
    npc_mode = mode != 'mob'
    split_head_flag = (False if npc_mode else None) if try_split_head is None else bool(try_split_head)
    scale = float(scale)
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('Scale must be positive')
    if conflict_policy not in ('error', 'keep_first'):
        raise ValueError('conflict_policy 须为 error 或 keep_first')
    items = [entity] if isinstance(entity, str) else list(entity)
    if not items or any(not isinstance(item, str) or not item for item in items):
        raise ValueError('请选择存在的生物英文 ID 或目录 key')

    def prepare(active_catalog):
        return _prepare_build(
            active_catalog, _resolve_keys(active_catalog, items),
            save_path, name, layer_expansion, random_scale, prefer_java, edit_rig, conflict_policy,
            face=face_mode, face_options=face_options, bend=bend_mode, bevel=bevel_px, extrude=extrude_mode,
        )

    resolved_spec = prepare(catalog) if catalog is not None else None

    def operation(job):
        active_catalog = catalog if catalog is not None else (yield from _load_catalog_step(job, refresh))
        spec = resolved_spec or prepare(active_catalog)
        npc_anim_set_path = None
        if npc_mode:
            from mineprep.mob import npc as npc_mod
            ok, reason, npc_anim_set_path = npc_mod.check_catalog_npc_support(
                spec['entries'],
                prefer_java=prefer_java,
                require_anim=require_anim,
                java_root=mineprep.paths.glb or '',
            )
            if not ok:
                reason_map = {
                    'multi_select': '暂不支持多选组合放置 NPC',
                    'non_mob': '非生物实体不支持作为 NPC 放置',
                    'need_java_rig': '放置 NPC 需要开启 prefer_java 层级骨架',
                    'missing_glb': '缺少对应的本地 Java GLB，无法放置 NPC',
                    'missing_anim': '该生物暂无可用的已打包 NPC 动画',
                }
                raise ValueError(reason_map.get(reason, f'无法放置为 NPC: {reason}'))
            if not spec['model'] or (not edit_rig and java_models.edit_profile(spec['model'][0].name)):
                raise ValueError('放置 NPC 需要适配的 Java 骨架，请开启 edit_rig')
        result = yield from _build_entity_step(
            job, active_catalog, spec,
            layer_expansion=layer_expansion, random_scale=random_scale,
            reload=reload, try_split_head=split_head_flag,
            use_physics=physics, rebuild_physics=rebuild_physics,
            conflict_policy=conflict_policy, on_conflict=on_conflict,
        )
        if mode == 'blueprint':
            job.progress(mineprep.i18n('生成 NPC 蓝图 {name}', 'Creating NPC Blueprint {name}').format(name=names.text(spec['entry'].name)))
            bp_res = create_built_npc_blueprint(
                result,
                folder=spec['folder'],
                base_name=spec['asset_name'],
                scale=scale,
                anim_set=npc_anim_set_path,
                style=anim_style,
                require_anim=require_anim,
                overwrite=overwrite,
                sync_browser=sync_browser,
            )
            return dict(
                result,
                npc=True,
                blueprint=bp_res['blueprint'],
                blueprint_path=bp_res['path'],
                blueprint_name=bp_res['name'],
                blueprint_parent=bp_res['parent'],
            )

        import unreal
        from . import importer
        placement = (target, False) if isinstance(target, unreal.Vector) else target
        job.progress(mineprep.i18n('放置 {name}', 'Placing {name}').format(name=names.text(spec['entry'].name)))
        if npc_mode:
            actor = place_built_npc(
                result, placement=placement, scale=scale, anim_set=npc_anim_set_path,
                style=anim_style, label=label, require_anim=require_anim,
            )
        else:
            actor = importer.place(result['mesh'], scale=scale, target=placement, head_mesh=result['head_mesh'])
            if label is not None:
                actor.set_actor_label(str(label))
        return dict(result, actor=actor, npc=npc_mode)

    return _start(lambda job: _serialized_build(operation, job), cache, stall_timeout, on_progress, on_stall, on_done)


def _build_cem(job, catalog, entries, keys, entry, target, expansion, random_scale, conflict_policy, on_conflict, *, bevel=0.0):
    from . import importer, skeletal

    skeletal.prerequisites()
    warnings = []
    models = [catalog.model_data(e) for e in entries]
    skins = [None] * len(entries)
    futures = {job.store.submit(job.store.skin, e.id): i for i, e in enumerate(entries) if not e.textureless}
    for event in job.wait(futures):
        if event is None:
            yield
            continue
        i, future = event
        try:
            skins[i] = future.result()
        except Exception as exc:
            warnings.append(str(names.text(entries[i].name)) + ': 皮肤不可用 ' + str(exc))
    future = job.store.submit(composition.combine, entries, models, skins, expansion, random_scale)
    for event in job.wait({future: None}):
        if event is None:
            yield
    geo, conflicts = future.result()
    if conflicts and conflict_policy != 'keep_first':
        if not on_conflict or not on_conflict(conflicts):
            raise ValueError('组合骨骼冲突: ' + '; '.join(conflicts))
    job.check()
    warnings.extend(conflicts)
    sources, reserved = [], set()
    for slot in geo.materials:
        e = entries[slot['source']]
        owner = e if len(entries) == 1 else replace(e, key='skin:' + slot['digest'])
        material_name = importer.skin_name(owner, target[0], composition.clean_name(e.id) + '_CEM', reserved)
        reserved.add(material_name.casefold())
        path = job.store.skin_path(e.id) if not e.textureless else None
        sources.append((owner, material_name, path))
    job.progress(mineprep.i18n('导入 {name} · {source}', 'Importing {name} · {source}').format(
        name=names.text(entry.name), source='CEM'))
    mesh, build_warnings = skeletal.create_assets(entry, catalog.version, target, geo,
                                                  keys=keys, material_sources=sources, bevel=bevel)
    warnings.extend(build_warnings)
    if any(catalog.texture_count(e) > 1 for e in entries):
        warnings.append('每个模板仅使用主皮肤')
    if job.store.unsaved:
        warnings.append('部分缓存未保存')
    return mesh, warnings


def cancel_all():
    for job in tuple(_jobs):
        job.cancel()


class _SyncStore:
    def __init__(self, cache):
        self.cache = cache
        self.unsaved = False


class _SyncJob:
    """仅用于本地 Java GLB 的同步构建上下文（无网络 I/O，不依赖后台线程）。"""

    def __init__(self, cache=CACHE, on_progress=None):
        self.store = _SyncStore(cache)
        self._on_progress = on_progress

    def progress(self, text):
        if self._on_progress:
            self._on_progress(text)

    def check(self):
        return None


class _LocalJavaCatalog:
    """离线兜底目录：在尚未下载 CEM catalog.json 时，仅凭 java_models.json 提供 Entry 元数据。"""

    def __init__(self, version, entries):
        self.version = str(version or '?')
        self.entries = list(entries)
        self.by_key = {e.key: e for e in self.entries}


def _load_java_manifest_data():
    import json
    from pathlib import Path
    path = Path(__file__).with_name('java_models.json')
    if not path.is_file():
        return '?', {}
    data = json.loads(path.read_text(encoding='utf-8'))
    return str(data.get('version', '?')), dict(data.get('models') or {})


def resolve_local_java_key(mob_id, *, baby=False, manifest=None):
    """在 `java_models.json` 中解析物种对应的 `(catalog_key, glb_filename, is_real_baby)`。

    - `baby=True` 时优先匹配真实 `<base>_baby.glb`（返回 `is_real_baby=True`），
      否则回退匹配成年 `<base>.glb`（返回 `is_real_baby=False`，供头身分离大头幼崽或缩放回退使用）。
    - `baby=False` 时精确匹配 `<mob_id>` / 去弯曲后缀 `<base>` 或目录 `entry_id`（如 `dragon`）。
    """
    import json
    import re
    from pathlib import Path

    raw = str(mob_id or '').strip().casefold()
    if not raw:
        return None
    if raw.startswith('minecraft:'):
        raw = raw[len('minecraft:'):]
    if raw.startswith('skm_'):
        raw = raw[4:]
    raw = re.sub(r'_(smooth|sharp|segment)$', '', raw)
    raw = re.sub(r'_(2d|3d|raw|extrude\w*|bevel\d+(?:_\d+)?)$', '', raw)
    raw = re.sub(r'_body$', '', raw)
    aliases = {'steve': 'player', 'alex': 'player_slim', '史蒂夫': 'player', '玩家': 'player', '爱丽克丝': 'player_slim'}
    raw = aliases.get(raw, raw)

    table = manifest if manifest is not None else _load_java_manifest_data()[1]
    if not table:
        return None

    by_stem = {}
    by_id = {}
    for key, filename in table.items():
        stem = Path(str(filename)).stem.casefold()
        by_stem.setdefault(stem, (key, str(filename)))
        try:
            parts = json.loads(key)
            if isinstance(parts, list) and len(parts) == 3 and parts[2]:
                by_id.setdefault(str(parts[2]).casefold(), (key, str(filename)))
        except Exception:
            pass

    if raw.endswith('_baby'):
        base = raw[:-5]
        want_baby = True
    elif raw.startswith('baby_'):
        base = raw[5:]
        want_baby = True
    else:
        base = raw
        want_baby = bool(baby)

    if want_baby:
        baby_stem = f'{base}_baby'
        hit = by_stem.get(baby_stem) or by_id.get(baby_stem)
        if hit is not None:
            return hit[0], hit[1], True
        # No dedicated baby GLB; return adult entry with is_real_baby=False
        adult = by_stem.get(base) or by_id.get(base)
        if adult is not None:
            return adult[0], adult[1], False
        return None

    hit = by_stem.get(base) or by_id.get(base)
    if hit is not None:
        return hit[0], hit[1], hit[1].casefold().endswith('_baby.glb')
    return None


def _local_java_catalog_for_key(catalog_key, filename, *, cache=CACHE):
    import json
    from pathlib import Path
    from .catalog import Entry

    cached = AssetStore(cache).cached_catalog()
    if cached is not None and catalog_key in cached.by_key:
        return cached
    version, _ = _load_java_manifest_data()
    try:
        cat, parent, entry_id = json.loads(catalog_key)
    except Exception:
        cat, parent, entry_id = 'Regular', '', Path(filename).stem
    stem = Path(filename).stem
    if stem.endswith('_baby'):
        base_words = stem[:-5].replace('_', ' ').title()
        en_name = f'Baby {base_words}'
    else:
        en_name = stem.replace('_', ' ').title()
    entry = Entry(
        key=catalog_key,
        id=str(entry_id or stem),
        name=en_name,
        category=str(cat or 'Regular'),
        group='',
        parent_key='',
        parent_name=str(parent or ''),
        model='',
        filename=f'{entry_id or stem}.jem',
        description='',
        textureless=False,
        translations=names.translations(en_name),
        search_text=stem,
    )
    return _LocalJavaCatalog(version, [entry])


def can_split_local_java(catalog_key, *, filename='', edit_rig=True, cache=CACHE) -> bool:
    """纯 Python 预检本地 Java GLB 是否可干净拆出头/身两份网格体（不导入任何 UE 资产）。"""
    from pathlib import Path
    from .gltf import split_head

    if not filename:
        _, table = _load_java_manifest_data()
        filename = table.get(catalog_key, '')
    if not filename:
        return False
    glb_root = mineprep.paths.glb
    glb_path = (Path(glb_root) / filename) if glb_root else None
    if glb_path is None or not glb_path.is_file():
        return False
    profile = java_models.edit_profile(glb_path.name) if edit_rig else None
    try:
        prepared = java_models.import_source(glb_path, cache, profile)
        split_head(prepared.read_bytes())
        return True
    except (OSError, ValueError):
        return False


def build_local_java_sync(
    catalog_key,
    *,
    filename='',
    save_path=composition.DEFAULT_SAVE_PATH,
    name='',
    edit_rig=True,
    try_split_head=False,
    face='auto',
    bend='none',
    bevel=0.0,
    extrude='none',
    physics=True,
    reload=False,
    cache=CACHE,
    on_progress=None,
):
    """同步构建或复用单个本地 Java GLB 生物资产（零网络请求，供 `spawn_mob` 注入同步调用）。"""
    global _building
    from pathlib import Path

    if _building:
        raise RuntimeError('VanillaMobLoader 正在导入其他生物，请稍后再试')
    if not filename:
        _, table = _load_java_manifest_data()
        filename = table.get(catalog_key, '')
    if not filename:
        raise ValueError(f'本地 Java 清单中未找到条目: {catalog_key}')

    glb_root = mineprep.paths.glb
    glb_path = (Path(glb_root) / filename) if glb_root else None
    if glb_path is None or not glb_path.is_file():
        raise FileNotFoundError(f'缺少本地 Java GLB 文件: {glb_path or filename}')

    catalog = _local_java_catalog_for_key(catalog_key, filename, cache=cache)
    eff_face = face
    if str(face or '').strip().casefold() == 'auto':
        eff_face = '2d' if java_models.face_spec_for(glb_path) is not None else 'none'

    spec = _prepare_build(
        catalog, [catalog_key], save_path, name, 0.01, 0.001,
        True, bool(edit_rig), 'keep_first',
        face=eff_face, bend=bend, bevel=bevel, extrude=extrude,
    )
    if spec.get('source') != 'java_glb' or not spec.get('model'):
        raise FileNotFoundError(f'无法定位本地 Java GLB: {catalog_key}')

    job = _SyncJob(cache=cache, on_progress=on_progress)
    _building = True
    try:
        gen = _build_entity_step(
            job, catalog, spec,
            layer_expansion=0.01, random_scale=0.001,
            reload=bool(reload), try_split_head=bool(try_split_head),
            use_physics=bool(physics), rebuild_physics=False,
            conflict_policy='keep_first', on_conflict=None,
        )
        try:
            next(gen)
        except StopIteration as stop:
            return stop.value
        raise RuntimeError('本地 Java GLB 同步构建意外进入异步分支')
    finally:
        _building = False
