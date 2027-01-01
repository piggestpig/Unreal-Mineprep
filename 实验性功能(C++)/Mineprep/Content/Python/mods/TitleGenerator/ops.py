"""TitleGenerator v3 核心操作：资源刷新、标题构建、场景读回、按行增量更新与脚本入口。"""
import json
import math
from pathlib import Path
import re
from time import perf_counter
import uuid

import mineprep
from . import catalog as sources
from . import document, font_sheet, geometry, output, texture

ROOT_TAG_V3 = 'MineprepTitleV3='
LINE_TAG_V3 = 'MineprepTitleLine='
OUTPUT_TAG = 'MineprepTitleOutput='
LEGACY_TAG = 'MineprepTitleGenerator='

_active = set()
_busy_roots = set()
_refreshing = False


def _titles_state_dir():
    d = sources.cache_dir() / 'titles'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_file(title_id):
    return _titles_state_dir() / f'{title_id}.json'


def _save_state_record(title_id, payload, anchor_asset=None):
    blob = json.dumps(payload, ensure_ascii=False, indent=2)
    mineprep.atomic_write(_state_file(title_id), blob)
    if anchor_asset is not None:
        try:
            import unreal as ue
            ue.EditorAssetLibrary.set_metadata_tag(anchor_asset, 'Mineprep.TitleDoc', blob)
            output.save_asset(anchor_asset)
        except Exception:
            pass


def _load_state_record(title_id, asset_path=''):
    sf = _state_file(title_id)
    if sf.is_file():
        try:
            return json.loads(sf.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
    # 回退：从 UE 资产目录中的元数据恢复（跨机器共享工程时自动找回完整配置）
    if asset_path:
        try:
            import unreal as ue
            for apath in ue.EditorAssetLibrary.list_assets(asset_path, recursive=True, include_folder=False):
                asset = ue.load_asset(apath)
                if asset is None:
                    continue
                raw = ue.EditorAssetLibrary.get_metadata_tag(asset, 'Mineprep.TitleDoc')
                if raw:
                    data = json.loads(raw)
                    mineprep.atomic_write(sf, raw)
                    return data
        except Exception:
            pass
    return None


def _parse_root_tag(actor):
    for t in (actor.tags or ()):
        s = str(t)
        if s.startswith(ROOT_TAG_V3):
            body = s[len(ROOT_TAG_V3):]
            tid, _, apath = body.partition('|')
            return 'v3', tid, apath
        if s.startswith(LEGACY_TAG):
            return 'legacy', '', ''
    return None, '', ''


def _parse_line_tag(actor):
    for t in (actor.tags or ()):
        s = str(t)
        if s.startswith(LINE_TAG_V3):
            body = s[len(LINE_TAG_V3):]
            lid, _, ahash = body.partition('|')
            return lid, ahash
    return None, ''


def find_root(actor):
    """从选中的标题根物体或任意子物体向上查找 v3 标题根 Actor。"""
    cur = actor
    while mineprep.is_valid(cur):
        kind, tid, apath = _parse_root_tag(cur)
        if kind == 'v3':
            return cur, tid, apath
        if kind == 'legacy':
            raise ValueError('选中对象是旧版 TitleGenerator (v2) 生成的标题，v3 不再支持读回编辑，请新建标题或使用 .mctitle 导入。')
        cur = cur.get_attach_parent_actor()
    raise ValueError('请选中新版像素标题生成器生成的标题根物体或其子物体。')


def read_from_actor(actor):
    """从关卡中选中的标题 Actor 读回 (root_actor, TitleDocument, state_dict)。"""
    root, title_id, asset_path = find_root(actor)
    record = _load_state_record(title_id, asset_path)
    if not record or 'doc' not in record:
        raise ValueError(f'未能找到标题 {title_id} 的配置记录（请确认缓存或资产目录 {asset_path} 完整）。')
    doc = document.TitleDocument.from_dict(record['doc'])
    return root, doc, record


def catalog_summary():
    ready = sources.is_ready()
    if not ready:
        return {'ready': False, 'fonts': {}, 'strips': {}, 'tileables': {}, 'shapes': {}}
    return {
        'ready': True,
        'fonts': sources.fonts(),
        'strips': sources.strips(),
        'tileables': sources.tileables(),
        'shapes': sources.shapes(),
    }


def load_mctitle(source):
    return document.load_mctitle(source)


def save_mctitle(doc, path=None):
    return document.export_mctitle(doc, path=path)


def preview(source, path=None, *, width=1200, height=420):
    """离线预览 TitleDocument 或 .mctitle。指定 path 时写入 PNG，否则返回 RGBA 数组。"""
    from .preview import render_preview
    doc = source if isinstance(source, document.TitleDocument) else _load_for_script(source)
    rgba = render_preview(doc, width=width, height=height)
    return texture.write_png(path, rgba) if path is not None else rgba


def _load_for_script(source):
    import warnings
    doc, notes = load_mctitle(source)
    for note in notes:
        warnings.warn(note, stacklevel=3)
    return doc


def _launch(operation, on_done):
    holder = []

    def tracked():
        try:
            yield
            return (yield from operation())
        finally:
            if holder:
                _active.discard(holder[0])

    runner = mineprep.asynctask(callback=on_done)(tracked)()
    holder.append(runner)
    _active.add(runner)
    return runner


def refresh_catalog(*, progress=None, on_done=None, local_zip=None, cancel=None, force=False):
    """后台线程检查更新并缓存新版资源包；可通过传入 cancel Event 随时取消。"""
    from threading import Event
    cancel_ev = cancel if cancel is not None else Event()

    def operation():
        global _refreshing
        if _refreshing:
            raise ValueError('已有资源刷新任务，请等待完成。')
        _refreshing = True
        try:
            def run():
                summary = sources.refresh_all(
                    progress=progress, cancel=cancel_ev, local_zip=local_zip, force=force,
                )
                if not summary.get('up_to_date'):
                    font_sheet.clear_font_cache()
                return summary
            summary = yield from mineprep.asyncthread(run)()
            return {'resources': summary, **catalog_summary()}
        except GeneratorExit:
            cancel_ev.set()
            raise
        finally:
            _refreshing = False

    return _launch(operation, on_done)


def _prepare_lines_worker(doc, existing_hashes=None):
    """后台纯 Python 线程：构建整篇文档布局，仅对需要更新的行合成贴图与输出计划。"""
    t0 = perf_counter()
    built_lines = geometry.build_document(doc)
    geo_s = perf_counter() - t0
    existing_hashes = existing_hashes or {}

    t1 = perf_counter()
    prepared = []
    token = uuid.uuid4().hex[:8]
    atlas_root = sources.cache_dir() / 'atlases' / token
    inst_root = sources.cache_dir() / 'instances' / token

    for bl in built_lines:
        ahash = document.line_asset_hash(doc, bl.line, bl.match_scale)
        # 判断本行是否需要重建网格/贴图（还是复用现有行资产仅更新变换）
        needs_rebuild = existing_hashes.get(bl.line_id) != ahash
        entry = {
            'built_line': bl,
            'line_id': bl.line_id,
            'asset_hash': ahash,
            'needs_rebuild': needs_rebuild,
            'plan': None,
            'word_atlases': [],
            'gpu_textures': [],
        }
        if needs_rebuild:
            plan = output.prepare_line(bl, doc.output_mode)
            entry['plan'] = plan
            for w_idx, bw in enumerate(bl.words):
                rgba = texture.compose_word_atlas(bw, max_density=2)
                ap = texture.write_png(atlas_root / f'{bl.line_id}_w{w_idx}.png', rgba)
                w_light, w_em, w_bf = output.resolve_word_lighting(doc, bl.line, bw.word)
                entry['word_atlases'].append({
                    'word_idx': w_idx,
                    'word_id': bw.word_id,
                    'path': ap,
                    'lighting': w_light,
                    'emissive': w_em,
                    'bypass_filmic': w_bf,
                })
            if plan['groups']:
                entry['gpu_textures'] = output.write_textures(plan, inst_root / bl.line_id)
        prepared.append(entry)

    return prepared, {'geometry_seconds': geo_s, 'prepare_seconds': perf_counter() - t1}


def _line_label(bl, index):
    if bl.line.kind == 'shape':
        return f'L{index + 1}_{bl.line.shape or "Shape"}'
    txt = document.line_text(bl.line)
    return f'L{index + 1}_{txt[:14]}' if txt else f'L{index + 1}'


def _line_outputs(line_actor, lid, ahash, asset_path):
    """只接管带标记的输出。旧 v3 网格用所属行的资产目录识别。"""
    import unreal as ue
    prefix = f'{asset_path}/L_{lid}_{ahash[:6]}/SM_'
    for actor in line_actor.get_attached_actors():
        if any(str(tag) == OUTPUT_TAG + lid for tag in actor.tags):
            yield actor
        elif isinstance(actor.root_component, ue.StaticMeshComponent):
            mesh = actor.root_component.get_editor_property('static_mesh')
            if mesh and mesh.get_path_name().startswith(prefix):
                yield actor


def _remove_generated(actor, parent, subsystem):
    """将用户挂载的子物体保留在标题下，保持世界变换。"""
    import unreal as ue
    keep = ue.AttachmentRule.KEEP_WORLD
    for child in actor.get_attached_actors():
        if not child.attach_to_actor(parent, '', keep, keep, keep, False):
            raise RuntimeError(f'无法保留挂载的对象 {child.get_actor_label()}')
    if not subsystem.destroy_actor(actor):
        raise RuntimeError(f'无法移除标题对象 {actor.get_actor_label()}')


def _build_or_update(doc, *, root=None, title_id=None, asset_path='', on_done=None):
    if not sources.is_ready():
        raise ValueError(sources.MISSING)
    output.validate_mode(doc.output_mode)
    if not math.isfinite(doc.height_cm) or doc.height_cm <= 0:
        raise ValueError('字高必须为正数。')
    if len({line.id for line in doc.lines}) != len(doc.lines):
        raise ValueError('每行需要独立的 ID，请勿重复使用同一行。')
    if not any(not l.hidden for l in doc.lines):
        raise ValueError('请至少保留一行可见内容。')

    doc_copy = doc.clone()
    import unreal as ue

    cls = output.actor_class(doc_copy.output_mode)
    if root is not None and not mineprep.is_valid(root):
        raise ValueError('目标标题根物体已被删除。')
    root_key = root.get_path_name() if root is not None else None
    if root_key is not None and root_key in _busy_roots:
        raise ValueError('该标题正在更新中，请稍候。')

    def operation():
        if root_key is not None and root_key in _busy_roots:
            raise ValueError('该标题正在更新中，请稍候。')
        if root_key is not None:
            _busy_roots.add(root_key)

        actors_sub = ue.get_editor_subsystem(ue.EditorActorSubsystem)
        created = []
        scene_applied = False
        new_assets = []
        try:
            # 扫描已有行空物体（用于原地更新与资产复用）
            existing_line_actors = {}
            existing_hashes = {}
            previous_outputs = {}
            if root is not None:
                if not mineprep.is_valid(root) or root not in actors_sub.get_all_level_actors():
                    raise ValueError('目标标题根物体已被删除。')
                for child in (root.get_attached_actors() or ()):
                    lid, ahash = _parse_line_tag(child)
                    if lid:
                        existing_line_actors[lid] = child
                        previous_outputs[lid] = list(_line_outputs(child, lid, ahash, asset_path))
                        if previous_outputs[lid]:
                            existing_hashes[lid] = ahash

            prepared, timings = yield from mineprep.asyncthread(_prepare_lines_worker)(doc_copy, existing_hashes)
            if not prepared:
                raise ValueError('当前文档没有可生成的字形或形状（请检查文字或字体支持字符）。')
            for item in prepared:
                if item['plan'] is not None:
                    output.validate_gpu(item['plan'])

            if root is not None and root not in actors_sub.get_all_level_actors():
                raise ValueError('目标标题根物体已被删除。')

            t_imp = perf_counter()
            tools = ue.AssetToolsHelpers.get_asset_tools()
            actor_label = doc_copy.summary_label()
            safe_slug = re.sub(r'[^a-zA-Z0-9_]', '_', actor_label).strip('_') or 'Title'
            tid = title_id or uuid.uuid4().hex[:8]
            out_path = asset_path
            if not out_path:
                out_path = tools.create_unique_asset_name(f'/Game/mc/titles/{safe_slug}', '')[0]
                base, suffix = out_path, 2
                while ue.EditorAssetLibrary.does_directory_exist(out_path):
                    out_path, suffix = f'{base}_{suffix}', suffix + 1
                ue.EditorAssetLibrary.make_directory(out_path)

            # 1) 创建/复用根空物体（原地更新时严禁销毁根物体，保留其变换与父挂载！）
            is_new_root = root is None
            target_root = root
            if is_new_root:
                loc = ue.Vector(*doc_copy.location)
                target_root = output.spawn_empty_actor(
                    loc, ue.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                    actor_label, out_path.removeprefix('/Game/mc/titles/'),
                )
                created.append(target_root)

            # 2) 为需要重建的行导入贴图、材质与静态网格资产
            rebuilt_assets_map = {}   # line_id -> (meshes, gpu_textures, folder)
            anchor_asset = None
            for item in prepared:
                if not item['needs_rebuild']:
                    continue
                lid = item['line_id']
                ahash = item['asset_hash']
                lfolder = f'{out_path}/L_{lid}_{ahash[:6]}'
                if ue.EditorAssetLibrary.does_directory_exist(lfolder):
                    lfolder = tools.create_unique_asset_name(lfolder, '')[0]
                ue.EditorAssetLibrary.make_directory(lfolder)

                word_mats = {}
                word_holdout = {}
                for wa in item['word_atlases']:
                    wtag = f'W{wa["word_idx"] + 1}_{wa["word_id"][:4]}'
                    w_cmode = wa.get('bypass_filmic', 'off')
                    word_holdout[wa['word_idx']] = (w_cmode == 'holdout' and wa['lighting'] != 'lit')
                    mi_body, mi_out, atlas_tex = output.import_word_materials(
                        wa['path'], lfolder, wtag,
                        lighting=wa['lighting'], emissive=wa['emissive'],
                        bypass_filmic=w_cmode, mode=doc_copy.output_mode,
                    )
                    word_mats[wa['word_idx']] = (mi_body, mi_out)
                    new_assets.extend([atlas_tex.get_path_name(), mi_body.get_path_name()])
                    if mi_out != mi_body:
                        new_assets.append(mi_out.get_path_name())
                    if anchor_asset is None:
                        anchor_asset = atlas_tex
                yield

                plan = item['plan']
                meshes = []
                for m_i, model in enumerate(plan['models'], 1):
                    m_asset = output.build_static_mesh(model, f'{lfolder}/SM_{m_i:03}', word_mats)
                    meshes.append(m_asset)
                    new_assets.append(m_asset.get_path_name())
                    if anchor_asset is None:
                        anchor_asset = m_asset
                    yield

                gpu_texs = output.import_gpu_textures(item['gpu_textures'], lfolder) if item['gpu_textures'] else []
                new_assets.extend(t.get_path_name() for pair in gpu_texs for t in pair)
                rebuilt_assets_map[lid] = (meshes, gpu_texs, lfolder, word_holdout)

            if target_root not in actors_sub.get_all_level_actors():
                raise ValueError('标题根物体已被删除。')

            # 3) 单撤销事务完成全部场景层级更新
            active_line_ids = {item['line_id'] for item in prepared}
            all_output_actors = []
            reused_lines = 0
            rebuilt_lines = 0
            total_chars = 0

            with ue.ScopedEditorTransaction('Generate or Update Minecraft Title v3'):
                # 新输出都创建成功后再替换原有对象。
                replacements = {}
                for idx, item in enumerate(prepared):
                    bl = item['built_line']
                    lid = item['line_id']
                    ahash = item['asset_hash']
                    llabel = _line_label(bl, idx)

                    if not item['needs_rebuild'] and lid in existing_line_actors:
                        # 复用未改动行，只同步行空物体相对变换（例如其他行变动导致行堆叠微调）
                        line_actor = existing_line_actors[lid]
                        output.set_relative_transform(line_actor, bl.line_pivot_cm, bl.line_rotation_deg, bl.line_scale)
                        if line_actor.get_actor_label() != llabel:
                            mineprep.set_actor_label(line_actor, llabel, unique=False)
                        reused_lines += 1
                        all_output_actors.extend(previous_outputs[lid])
                        total_chars += sum(1 for w in bl.words for g in w.glyphs if g.get('is_letter'))
                        continue

                    if lid in existing_line_actors:
                        line_actor = existing_line_actors[lid]
                    else:
                        line_actor = output.spawn_empty_actor(
                            target_root.get_actor_location(), target_root.get_actor_rotation(),
                            llabel, target_root.get_folder_path(),
                            parent=target_root,
                            rel_loc=bl.line_pivot_cm,
                            rel_rot=bl.line_rotation_deg,
                            rel_scale=bl.line_scale,
                        )
                        created.append(line_actor)

                    meshes, gpu_texs, _, word_holdout = rebuilt_assets_map[lid]
                    line_outs = output.place_line_outputs(
                        item['plan'], meshes, gpu_texs, line_actor, llabel, cls, created,
                        word_holdout=word_holdout,
                    )
                    for actor in line_outs:
                        actor.tags = [*actor.tags, OUTPUT_TAG + lid]
                    replacements[lid] = (line_actor, bl, llabel, ahash)
                    all_output_actors.extend(line_outs)
                    total_chars += item['plan']['character_count']
                    rebuilt_lines += 1

                for lid, (line_actor, bl, llabel, ahash) in replacements.items():
                    for old in previous_outputs.get(lid, ()):
                        _remove_generated(old, line_actor, actors_sub)
                    output.set_relative_transform(line_actor, bl.line_pivot_cm, bl.line_rotation_deg, bl.line_scale)
                    if line_actor.get_actor_label() != llabel:
                        mineprep.set_actor_label(line_actor, llabel, unique=False)
                    line_actor.tags = [t for t in line_actor.tags if not str(t).startswith(LINE_TAG_V3)] + [
                        f'{LINE_TAG_V3}{lid}|{ahash}'
                    ]
                for lid in existing_line_actors.keys() - active_line_ids:
                    for old in previous_outputs[lid]:
                        _remove_generated(old, target_root, actors_sub)
                    _remove_generated(existing_line_actors[lid], target_root, actors_sub)

                if not is_new_root and doc_copy.name.strip() and target_root.get_actor_label() != doc_copy.name.strip():
                    mineprep.set_actor_label(target_root, doc_copy.name.strip())
                target_root.tags = [t for t in (target_root.tags or ()) if not str(t).startswith(ROOT_TAG_V3)] + [
                    f'{ROOT_TAG_V3}{tid}|{out_path}'
                ]

            scene_applied = True
            state_payload = {
                'version': document.DOC_VERSION,
                'title_id': tid,
                'asset_path': out_path,
                'doc': doc_copy.to_dict(),
            }
            _save_state_record(tid, state_payload, anchor_asset=anchor_asset)
            actors_sub.set_selected_level_actors([target_root])

            timings['import_seconds'] = perf_counter() - t_imp
            return {
                'root': target_root,
                'title_id': tid,
                'asset_path': out_path,
                'output_mode': doc_copy.output_mode,
                'line_count': len(prepared),
                'rebuilt_lines': rebuilt_lines,
                'reused_lines': reused_lines,
                'character_count': total_chars,
                'actors': all_output_actors,
                'assets': new_assets,
                'render_state': 'pending' if doc_copy.output_mode in ('pcg', 'niagara') else 'ready',
                'timings': timings,
            }
        except BaseException:
            if root is None or not scene_applied:
                live = set(actors_sub.get_all_level_actors())
                for a in reversed(created):
                    if a in live:
                        actors_sub.destroy_actor(a)
            raise
        finally:
            if root_key is not None:
                _busy_roots.discard(root_key)

    return _launch(operation, on_done)


def build(doc, *, on_done=None):
    """根据 TitleDocument 新建一套 UE 标题。"""
    return _build_or_update(doc, on_done=on_done)


def update(target, doc, *, on_done=None):
    """原地更新整套标题，只重建指纹改变的行，包括受宽度匹配影响的行。"""
    root, tid, apath = find_root(target)
    return _build_or_update(doc, root=root, title_id=tid, asset_path=apath, on_done=on_done)


def generate(text_or_doc, *, parent=None, options=None, on_done=None):
    """脚本极简入口：支持传入字符串、TitleDocument、.mctitle 文件路径或字典。"""
    opts = dict(options or {})
    if isinstance(text_or_doc, document.TitleDocument):
        doc = text_or_doc.clone()
    elif isinstance(text_or_doc, (Path, dict)) or (isinstance(text_or_doc, str) and text_or_doc.lower().endswith('.mctitle')):
        doc = _load_for_script(text_or_doc)
    elif isinstance(text_or_doc, str):
        raw_lines = [ln.strip() for ln in text_or_doc.replace('\r\n', '\n').split('\n') if ln.strip()]
        if not raw_lines:
            raise ValueError('请输入标题文字。')
        font_id = opts.get('font') or sources.DEFAULT_FONT
        lines = []
        for idx, txt in enumerate(raw_lines):
            ltype = opts.get('layout') or ('top' if idx == 0 else ('bottom' if idx == 1 else 'small'))
            ln = document.make_line(ltype, txt, font=font_id)
            if idx == 1 and ltype == 'bottom':
                ln.match_width = lines[0].id
            lines.append(ln)
        doc = document.TitleDocument(lines=lines)
    else:
        raise TypeError('generate() 需要文字字符串、TitleDocument、.mctitle 路径或字典。')

    for k in ('name', 'height_cm', 'lighting', 'emissive', 'bypass_filmic', 'output_mode'):
        if k in opts and opts[k] is not None:
            setattr(doc, k, opts[k])
    if 'location' in opts and opts['location'] is not None:
        loc = opts['location']
        doc.location = (float(loc[0]), float(loc[1]), float(loc[2]))

    if parent is not None:
        return update(parent, doc, on_done=on_done)
    return build(doc, on_done=on_done)


def cancel_all():
    for runner in tuple(_active):
        runner.destroy()
    _active.clear()
