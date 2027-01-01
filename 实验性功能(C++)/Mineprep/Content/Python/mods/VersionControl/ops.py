"""把当前工程的 Mineprep 同步到安装包仓库，或迁移到另一个 UE 工程。"""
import os
import re
import runpy
import shutil
import sys
from pathlib import Path

import unreal
import mineprep
from mineprep.modding import MANIFEST_NAME, PathPatternMatch, read_manifest
from mineprep import i18n

_SKIP_COPY = frozenset({'Intermediate', 'Saved'})
_INSTALLER_SKIP_DIRS = frozenset({'intermediate', 'saved', '__pycache__', 'cache', '.vscode'})
_INSTALLER_SKIP_EXTS = frozenset({'.pdb', '.debug', '.sym'})
_INSTALLER_PATCH = re.compile(r'\.patch_\d+\.(exe|exp|lib)$', re.IGNORECASE)
_INSTALLER_DEBUGGAME = re.compile(r'-DebugGame\.', re.IGNORECASE)
_TREES = (
    'Content/Mineprep',
    'Plugins/Mineprep',
    'Plugins/InlineMaterialInstance',
    'Plugins/MoviePipelineMaskRenderPass',
    'Plugins/LegacyMobs',
)
_INSTALLER_EXTRA_TREES = (
    'Config/Tags',
)
_PIP_LIB = 'Intermediate/PipInstall/Lib/site-packages'
_REQUIRED = frozenset({'Content/Mineprep', 'Plugins/Mineprep'})
_FILTER_FIELDS = (
    ('FilterNew', 'NewFiles'),
    ('FilterNewer', 'NewerFiles'),
    ('FilterOlder', 'OlderFiles'),
)
_MAP_FIELDS = frozenset(field for _, field in _FILTER_FIELDS)
_MODS_KEY = '/Plugins/Mineprep/Content/Python/mods/'
_MOD_SKIP_DIRS = frozenset({'.git', '.hg', '.svn', '__pycache__', '.pytest_cache'})


def _filter_entry_defaults(filter_props):
    """从 LightingChannels 通道 0/1/2 读取新增、变新、变旧文件列表的默认勾选状态。"""
    ch = getattr(filter_props, 'EntryDefault', None)
    if isinstance(ch, bool):
        v = bool(ch)
        return {'FilterNew': v, 'FilterNewer': v, 'FilterOlder': v}
    return {
        'FilterNew': bool(getattr(ch, 'channel0', True)),
        'FilterNewer': bool(getattr(ch, 'channel1', True)),
        'FilterOlder': bool(getattr(ch, 'channel2', True)),
    }


def installer_dir():
    """config Settings.installer_dir 的绝对路径；未设置时为空字符串。"""
    try:
        raw = str(mineprep.config['Settings']['installer_dir'] or '').strip()
        return os.path.abspath(raw) if raw else ''
    except Exception:
        return ''


def target_dir(props):
    """PropertyGroup 上 DirectoryPath 的绝对路径；未设置时为空字符串。"""
    raw = getattr(props, 'TargetDir', None)
    if isinstance(raw, str):
        path = raw
    else:
        path = getattr(raw, 'path', '') or ''
    path = str(path).strip().strip('"').strip("'")
    return os.path.abspath(path) if path else ''


def set_target_dir(props, path):
    inst = unreal.DirectoryPath()
    inst.set_editor_property('path', path or '')
    props.TargetDir = inst


def open_target(props):
    folder = target_dir(props)
    if os.path.isdir(folder):
        mineprep.startfile(folder)
        return folder
    mineprep.warn(i18n('目标文件夹不存在', 'Target folder does not exist'))
    return ''


def _project_root():
    return os.path.abspath(unreal.Paths.project_dir())


def _rel_key(abs_path, project_root):
    rel = os.path.relpath(abs_path, project_root).replace('\\', '/')
    if rel.startswith('./'):
        rel = rel[2:]
    return '/' + rel if not rel.startswith('/') else rel


def dest_abs(rel_key, dest_root, *, installer=False):
    """工程相对路径 → 目标绝对路径。"""
    parts = [p for p in rel_key.replace('\\', '/').strip('/').split('/') if p]
    if installer:
        if len(parts) >= 2 and parts[0] == 'Content' and parts[1] == 'Mineprep':
            return os.path.join(dest_root, 'Mineprep', *parts[2:])
        if parts and parts[0] == 'Plugins':
            return os.path.join(dest_root, '实验性功能(C++)', *parts[1:])
        if parts and parts[0] == 'Config':
            return os.path.join(dest_root, 'MC_Startup', *parts)
    return os.path.join(dest_root, *parts)


def _trees(*, installer=False):
    return _TREES + _INSTALLER_EXTRA_TREES if installer else _TREES


def _should_skip_dir(name, *, installer=False):
    if name in _SKIP_COPY:
        return True
    return installer and name.lower() in _INSTALLER_SKIP_DIRS


def _is_project_resource_pack(path):
    parts = Path(path).parts
    return any(parts[i:i + 3] in (('Plugins', 'Mineprep', 'mc_default'),
                                  ('实验性功能(C++)', 'Mineprep', 'mc_default'))
               for i in range(len(parts) - 2))


def _is_installer_junk(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in _INSTALLER_SKIP_EXTS:
        return True
    return bool(_INSTALLER_PATCH.search(name) or _INSTALLER_DEBUGGAME.search(name))


def load_skip_fn(script_props):
    """组合文件夹和脚本过滤；目录路径以 / 结尾，脚本只接收文件路径。"""
    if not script_props:
        return None
    folders = set(getattr(script_props, 'SkipFolders', ())) - {''}
    text = str(getattr(script_props, 'Script', '') or '')
    fn = None
    if text.strip():
        ns = {'__name__': 'versioncontrol_skip'}
        try:
            exec(text, ns)
            fn = ns.get('skip')
            if not callable(fn):
                mineprep.warn(i18n(
                    '过滤脚本需要 def skip(path:str)->bool',
                    'Filter script needs def skip(path:str)->bool',
                ))
                fn = None
        except Exception as extra:
            mineprep.warn(i18n('过滤脚本无效', 'Invalid filter script'), extra)
    if not folders and fn is None:
        return None

    def skip(path):
        parts = path.replace('\\', '/').split('/')
        if folders.intersection(parts[:-1]):
            return True
        if not parts[-1] or fn is None:
            return False
        return fn(path)

    return skip


def _script_skips(skip_fn, rel_path):
    if not skip_fn:
        return False
    try:
        return bool(skip_fn(rel_path))
    except Exception:
        return False


def _mod_manifest_filter(props):
    """解析各模组的 mod_manifest.toml 打包规则，返回路径过滤函数 skips(key, is_dir)。"""
    if not getattr(props, 'UseModManifest', False):
        return None
    mods = Path(_project_root()) / _MODS_KEY.strip('/')
    rules = {}
    if not mods.is_dir():
        return None
    for folder in sorted(mods.iterdir()):
        if not folder.is_dir() or not (folder / '__init__.py').is_file():
            continue
        try:
            data = read_manifest(folder / MANIFEST_NAME)
            if data is None:
                continue
            build = data.get('build', {})
            paths = None
            if 'paths' in build:
                paths = {MANIFEST_NAME}
                for raw in build['paths']:
                    relative = raw.replace('\\', '/')
                    parts = relative.split('/')
                    if any(p in ('', '.', '..') or ':' in p or p.endswith((' ', '.')) for p in parts):
                        raise ValueError(f'无效相对路径: {raw}')
                    if set(parts) & _MOD_SKIP_DIRS or Path(relative).suffix.lower() in ('.pyc', '.pyo'):
                        continue
                    path = folder.joinpath(*parts)
                    if path.resolve() != path or not path.is_file():
                        raise ValueError(f'paths 须列出模组内已有文件，不展开目录或通配符: {raw}')
                    paths.add(relative)
            rules[folder.name] = (paths, PathPatternMatch(build.get('paths_exclude_pattern', [])))
        except (ValueError, OSError) as err:
            raise ValueError(f'{folder.name}: {err}') from err

    def skips(key, is_dir=False):
        if not key.startswith(_MODS_KEY):
            return False
        name, _, relative = key[len(_MODS_KEY):].partition('/')
        if name not in rules or not relative:
            return False
        parts = relative.split('/')
        if (set(parts) & _MOD_SKIP_DIRS
                or (not is_dir and Path(relative).suffix.lower() in ('.pyc', '.pyo'))):
            return True
        if relative == MANIFEST_NAME:
            return False
        paths, matcher = rules[name]
        if paths is not None:
            return (not any(p.startswith(relative + '/') for p in paths) if is_dir
                    else relative not in paths)
        # 同时检查父目录是否被排除，与目录遍历剪枝规则保持一致
        return (any(matcher.test_path('/'.join(parts[:i]) + '/') for i in range(1, len(parts)))
                or matcher.test_path(relative + ('/' if is_dir else '')))

    for name in rules:
        if skips(_MODS_KEY + name + '/__init__.py'):
            raise ValueError(f'{name}: 筛选结果缺少 __init__.py，请检查构建规则')
    return skips


def _iter_files(root, *, installer=False, manifest_skip=None, key_prefix=None, skip_fn=None):
    project_root = _project_root()

    def key(path):
        if key_prefix is not None:
            return key_prefix + '/' + os.path.relpath(path, root).replace('\\', '/')
        return _rel_key(path, project_root)

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames
                      if not _should_skip_dir(name, installer=installer)
                      and not (installer and _is_project_resource_pack(os.path.join(dirpath, name)))
                      and not _script_skips(skip_fn, key(os.path.join(dirpath, name)) + '/')
                      and not (manifest_skip and manifest_skip(
                          key(os.path.join(dirpath, name)), True))]
        for name in filenames:
            if installer and _is_installer_junk(name):
                continue
            path = os.path.join(dirpath, name)
            if not (manifest_skip and manifest_skip(key(path))):
                yield path


def _source_trees(*, installer=False):
    project = _project_root()
    trees = []
    for rel in _trees(installer=installer):
        src = os.path.join(project, *rel.split('/'))
        if os.path.isdir(src):
            trees.append((src, rel))
        elif rel in _REQUIRED:
            mineprep.warn(i18n(
                '源工程缺少 {path}',
                'Source project missing {path}',
            ).format(path=str(rel)))
    return trees


def _tree_pairs(dest_root, *, installer=False):
    pairs = []
    for src, rel in _source_trees(installer=installer):
        dst = dest_abs('/' + rel, dest_root, installer=installer)
        pairs.append((src, dst, rel))
    return pairs


def _dest_tree_paths(dest_root, *, installer=False):
    return [dest_abs('/' + rel, dest_root, installer=installer) for rel in _trees(installer=installer)]


def _map_items(value):
    if not value:
        return {}
    try:
        return {str(key): bool(on) for key, on in value.items()}
    except Exception:
        return dict(value)


def filters_enabled(filter_props):
    if not filter_props:
        return False
    return any(bool(getattr(filter_props, flag)) for flag, _ in _FILTER_FIELDS)


def skipped_relpaths(filter_props):
    skip = set()
    if not filter_props:
        return skip
    for _, field in _FILTER_FIELDS:
        for key, on in _map_items(getattr(filter_props, field)).items():
            if not on:
                skip.add(key)
    return skip


def filter_counts(filter_props):
    selected = skipped = 0
    if not filter_props:
        return False, 0, 0
    enabled = filters_enabled(filter_props)
    for _, field in _FILTER_FIELDS:
        for on in _map_items(getattr(filter_props, field)).values():
            if on:
                selected += 1
            else:
                skipped += 1
    return enabled, selected, skipped


def classify_files(props, *, installer=False, skip_fn=None):
    dest_root = target_dir(props)
    project = _project_root()
    manifest_skip = _mod_manifest_filter(props)
    added, newer, older = [], [], []
    if not dest_root or not os.path.isdir(dest_root):
        return added, newer, older
    for src_root, _rel in _source_trees(installer=installer):
        for src in _iter_files(src_root, installer=installer, manifest_skip=manifest_skip, skip_fn=skip_fn):
            key = _rel_key(src, project)
            if _script_skips(skip_fn, key):
                continue
            dst = dest_abs(key, dest_root, installer=installer)
            if not os.path.isfile(dst):
                added.append(key)
                continue
            src_mtime = os.path.getmtime(src)
            dst_mtime = os.path.getmtime(dst)
            if src_mtime > dst_mtime:
                newer.append(key)
            elif src_mtime < dst_mtime:
                older.append(key)
    return added, newer, older


def _source_relpaths(*, installer=False, skip_fn=None, manifest_skip=None):
    project = _project_root()
    keys = set()
    for src_root, _rel in _source_trees(installer=installer):
        for src in _iter_files(src_root, installer=installer, manifest_skip=manifest_skip, skip_fn=skip_fn):
            key = _rel_key(src, project)
            if _script_skips(skip_fn, key):
                continue
            keys.add(key)
    return keys


def extra_relpaths(props, *, installer=False, skip_fn=None, manifest_skip=None):
    """目标有、当前工程没有的文件（工程相对路径）。"""
    dest_root = target_dir(props)
    extras = []
    if not dest_root or not os.path.isdir(dest_root):
        return extras
    manifest_skip = manifest_skip or _mod_manifest_filter(props)
    source = _source_relpaths(installer=installer, skip_fn=skip_fn, manifest_skip=manifest_skip)
    for rel in _trees(installer=installer):
        dst_root = dest_abs('/' + rel, dest_root, installer=installer)
        if not os.path.isdir(dst_root):
            continue
        # 使用源工程的规则和相对路径，不读取目标中的清单。
        for dst in _iter_files(dst_root, installer=installer, manifest_skip=manifest_skip,
                               key_prefix='/' + rel, skip_fn=skip_fn):
            file_rel = os.path.relpath(dst, dst_root).replace('\\', '/')
            key = f'/{rel}/{file_rel}' if file_rel not in ('.', '') else f'/{rel}'
            if _script_skips(skip_fn, key):
                continue
            if key not in source:
                extras.append(key)
    return extras


def extra_to_remove(extra_props):
    if not extra_props or not getattr(extra_props, 'RemoveExtra', False):
        return []
    return [key for key, on in _map_items(extra_props.ExtraFiles).items() if on]


def copy_stats(props, filter_props, extra_props=None, skip_fn=None, *, manifest_skip=None):
    """按实际复制语义统计：新增/变新/变旧/相同、脚本跳过、多余文件。"""
    installer = bool(getattr(props, 'UpdateInstaller', False))
    clear = bool(getattr(props, 'ClearDest', False))
    skip_keys = set() if clear else skipped_relpaths(filter_props)
    dest_root = target_dir(props)
    project = _project_root()
    manifest_skip = manifest_skip or _mod_manifest_filter(props)
    added_c = added_s = newer_c = newer_s = older_c = older_s = same_c = same_s = 0
    script_s = 0
    for src_root, _rel in _source_trees(installer=installer):
        for src in _iter_files(src_root, installer=installer, manifest_skip=manifest_skip, skip_fn=skip_fn):
            key = _rel_key(src, project)
            if _script_skips(skip_fn, key):
                script_s += 1
                continue
            dst = dest_abs(key, dest_root, installer=installer) if dest_root else ''
            skipped = key in skip_keys
            if not dest_root or not os.path.isfile(dst):
                if skipped:
                    added_s += 1
                else:
                    added_c += 1
                continue
            src_mtime = os.path.getmtime(src)
            dst_mtime = os.path.getmtime(dst)
            if src_mtime > dst_mtime:
                if skipped:
                    newer_s += 1
                else:
                    newer_c += 1
            elif src_mtime < dst_mtime:
                if skipped:
                    older_s += 1
                else:
                    older_c += 1
            elif skipped or not clear:
                same_s += 1
            else:
                same_c += 1
    extra_n = extra_rm = 0
    if not clear:
        extras = set(extra_relpaths(props, installer=installer, skip_fn=skip_fn,
                                   manifest_skip=manifest_skip))
        extra_n = len(extras)
        extra_rm = len(extras.intersection(extra_to_remove(extra_props)))
    copy_n = added_c + newer_c + older_c + same_c
    skip_n = added_s + newer_s + older_s + same_s + script_s
    return {
        'clear': clear,
        'added_c': added_c, 'added_s': added_s,
        'newer_c': newer_c, 'newer_s': newer_s,
        'older_c': older_c, 'older_s': older_s,
        'same_c': same_c, 'same_s': same_s,
        'script_s': script_s,
        'extra_n': extra_n, 'extra_rm': extra_rm,
        'copy_n': copy_n, 'skip_n': skip_n,
    }


def refresh_filters(filter_props, props, name=None, skip_fn=None):
    if not filter_props:
        return
    if name in _MAP_FIELDS:
        return
    flag_to_field = dict(_FILTER_FIELDS)
    if name in flag_to_field and not getattr(filter_props, name):
        setattr(filter_props, flag_to_field[name], {})
        return

    if name in flag_to_field:
        need = [(name, flag_to_field[name])]
    else:
        need = [(flag, field) for flag, field in _FILTER_FIELDS if getattr(filter_props, flag)]
    if not need:
        return

    dest = target_dir(props)
    if not dest or not os.path.isdir(dest):
        for _, field in need:
            setattr(filter_props, field, {})
        return

    try:
        added, newer, older = classify_files(props, installer=bool(props.UpdateInstaller), skip_fn=skip_fn)
    except (ValueError, OSError) as err:
        for _, field in need:
            setattr(filter_props, field, {})
        mineprep.warn(i18n('mod 清单筛选失败', 'Mod manifest filtering failed'), err)
        return
    bucket = {'FilterNew': added, 'FilterNewer': newer, 'FilterOlder': older}
    defaults = _filter_entry_defaults(filter_props)
    for flag, field in need:
        default = defaults[flag]
        setattr(filter_props, field, {key: default for key in sorted(bucket[flag])})


def refresh_extras(extra_props, props, name=None, skip_fn=None):
    if not extra_props:
        return
    if name == 'ExtraFiles':
        return
    if name == 'RemoveExtra' and not extra_props.RemoveExtra:
        extra_props.ExtraFiles = {}
        return
    if name != 'RemoveExtra' and not extra_props.RemoveExtra:
        return

    dest = target_dir(props)
    if not dest or not os.path.isdir(dest):
        extra_props.ExtraFiles = {}
        return
    try:
        extras = extra_relpaths(props, installer=bool(props.UpdateInstaller), skip_fn=skip_fn)
    except (ValueError, OSError) as err:
        extra_props.ExtraFiles = {}
        mineprep.warn(i18n('mod 清单筛选失败', 'Mod manifest filtering failed'), err)
        return
    extra_props.ExtraFiles = {key: bool(extra_props.EntryDefault) for key in sorted(extras)}


def confirm_copy(props, filter_props, extra_props=None, skip_fn=None, *, manifest_skip=None):
    stats = copy_stats(props, filter_props, extra_props, skip_fn=skip_fn, manifest_skip=manifest_skip)
    lines = []
    if stats['clear']:
        lines.append(str(i18n(
            '将清空目标路径再复制。',
            'Destination trees will be cleared then copied.',
        )))
    if getattr(props, 'UseModManifest', False):
        lines.append(str(i18n(
            '已按模组清单筛选复制内容。',
            'Files to copy are filtered using mod manifests.',
        )))
        if stats['clear']:
            lines.append(str(i18n(
                '清空目标仍会移除其中的原有文件，包括被清单排除的文件。',
                'Clearing the destination also removes existing files excluded by manifests.',
            )))
    lines.append(str(i18n(
        "新增：复制 {copy}，跳过 {skip}",
        "New: copy {copy}, skip {skip}",
    ).format(copy=stats['added_c'], skip=stats['added_s'])))
    lines.append(str(i18n(
        "变新：复制 {copy}，跳过 {skip}",
        "Newer: copy {copy}, skip {skip}",
    ).format(copy=stats['newer_c'], skip=stats['newer_s'])))
    lines.append(str(i18n(
        "变旧：复制 {copy}，跳过 {skip}",
        "Older: copy {copy}, skip {skip}",
    ).format(copy=stats['older_c'], skip=stats['older_s'])))
    lines.append(str(i18n(
        "相同文件：{count}",
        "Unchanged: {count}",
    ).format(count=stats['same_s'])))
    if stats['script_s']:
        lines.append(str(i18n(
            "脚本跳过：{count}\n",
            "Skipped by script: {count}\n",
        ).format(count=stats['script_s'])))
    lines.append(str(i18n(
        '共计复制：{count}',
        'Total to copy: {count}',
    ).format(count=stats['copy_n'])))
    if not stats['clear']:
        lines.append(str(i18n(
            '目标目录有 {count} 个多余文件，将移除 {remove} 个。',
            'Destination has {count} extra files; {remove} will be removed.',
        ).format(count=stats['extra_n'], remove=stats['extra_rm'])))
    if not getattr(props, 'UpdateInstaller', False) and getattr(props, 'CopyPythonLib', False):
        lines.append(str(i18n(
            '将复制 Python 库（Intermediate/PipInstall/Lib/site-packages）。',
            'Python libraries will be copied (Intermediate/PipInstall/Lib/site-packages).',
        )))
    lines.append(str(i18n('是否继续？', 'Continue?')))
    return mineprep.dialog(
        str(i18n('确认复制', 'Confirm copy')),
        '\n'.join(lines),
    )


def _copy_ignore_with_skip(project_root, skip, *, installer=False, skip_fn=None,
                           src_root=None, dst_root=None, manifest_skip=None):
    skip = skip or set()

    def ignore(directory, names):
        ignored = [name for name in names if _should_skip_dir(name, installer=installer)]
        for name in names:
            if name in ignored:
                continue
            full = os.path.join(directory, name)
            if installer and _is_project_resource_pack(full):
                ignored.append(name)
                continue
            key = _rel_key(full, project_root)
            if manifest_skip and manifest_skip(key, os.path.isdir(full)):
                ignored.append(name)
                continue
            if os.path.isdir(full):
                if _script_skips(skip_fn, key + '/'):
                    ignored.append(name)
                continue
            if installer and _is_installer_junk(name):
                ignored.append(name)
                continue
            if _script_skips(skip_fn, key):
                ignored.append(name)
                continue
            if key in skip:
                ignored.append(name)
                continue
            if src_root and dst_root:
                dest_file = os.path.join(dst_root, os.path.relpath(full, src_root))
                if os.path.isfile(dest_file):
                    try:
                        if os.path.getmtime(full) == os.path.getmtime(dest_file):
                            ignored.append(name)
                    except OSError:
                        pass
        return ignored

    return ignore


def _copy_tree(src, dst, label, skip=None, project_root=None, installer=False, skip_fn=None,
               manifest_skip=None):
    if not os.path.isdir(src):
        mineprep.panic(f'工程缺少源文件夹: {label}', src)
        return False
    ignore = _copy_ignore_with_skip(
        project_root or _project_root(), skip, installer=installer, skip_fn=skip_fn,
        src_root=src, dst_root=dst, manifest_skip=manifest_skip,
    )
    try:
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignore)
    except Exception as err:
        mineprep.panic(f'复制失败: {label}', err)
        return False
    if not os.path.isdir(dst):
        mineprep.panic(f'复制后目标不存在: {label}', dst)
        return False
    return True


def _trash_dir(path):
    if not os.path.isdir(path):
        return True
    try:
        mineprep.send2trash(path)
    except Exception as extra:
        mineprep.panic(f'移至回收站失败: {path}', extra)
    if os.path.exists(path):
        mineprep.panic('文件夹仍存在，是否强制删除？', path)
        if os.path.exists(path):
            try:
                mineprep.send2trash(path, delete=True)
            except Exception as extra:
                mineprep.panic(f'强制删除仍失败: {path}', extra)
    return not os.path.exists(path)


def _copy_pairs(pairs, *, skip=None, installer=False, skip_fn=None, manifest_skip=None):
    project = _project_root()
    for src, dst, label in pairs:
        if not os.path.isdir(src):
            if label in _REQUIRED:
                mineprep.panic(f'工程缺少源文件夹: {label}', src)
            else:
                mineprep.prints(i18n(
                    '跳过（源工程没有）: {label}',
                    'Skip (not in source): {label}',
                ).format(label=label))
            continue
        _copy_tree(
            src, dst, label, skip=skip, project_root=project,
            installer=installer, skip_fn=skip_fn, manifest_skip=manifest_skip,
        )


def _remove_extra_files(extra_props, dest_root, *, installer=False, allowed):
    for key in extra_to_remove(extra_props):
        if key not in allowed:
            continue
        path = dest_abs(key, dest_root, installer=installer)
        if not os.path.isfile(path):
            continue
        try:
            mineprep.send2trash(path)
        except Exception as extra:
            mineprep.panic(f'删除多余文件失败: {key}', extra)


def _sync_trees(props, filter_props, extra_props, dest_root, *, installer=False, skip_fn=None,
                manifest_skip=None):
    # 先验证所有源清单，再触碰目标目录。
    manifest_skip = manifest_skip or _mod_manifest_filter(props)
    pairs = _tree_pairs(dest_root, installer=installer)
    if getattr(props, 'ClearDest', False):
        for dst in _dest_tree_paths(dest_root, installer=installer):
            _trash_dir(dst)
        _copy_pairs(pairs, installer=installer, skip_fn=skip_fn, manifest_skip=manifest_skip)
        return
    extras = (set(extra_relpaths(props, installer=installer, skip_fn=skip_fn,
                                manifest_skip=manifest_skip))
              if extra_to_remove(extra_props) else set())
    _copy_pairs(
        pairs, skip=skipped_relpaths(filter_props), installer=installer, skip_fn=skip_fn,
        manifest_skip=manifest_skip,
    )
    _remove_extra_files(extra_props, dest_root, installer=installer, allowed=extras)


def _has_uproject(folder):
    try:
        return any(name.endswith('.uproject') for name in os.listdir(folder))
    except OSError:
        return False


def path_warnings(props, *, require_uproject=False):
    """目标路径的提示：无效、无 uproject、非 ASCII。无问题时返回空字符串。"""
    folder = target_dir(props)
    notes = []
    if not folder or not os.path.isdir(folder):
        notes.append(i18n('路径无效', 'Path is invalid'))
    elif require_uproject and not _has_uproject(folder):
        notes.append(i18n('未找到 .uproject', '.uproject not found'))
    if folder and not all(ord(ch) < 128 for ch in folder):
        notes.append(i18n(
            '路径含有中文或非 ASCII 字符',
            'Path contains non-ASCII characters',
        ))
    return '\n'.join(str(note) for note in notes)


_UE_INI_COMMANDS = '+-!.@*^'
_UE_INI_SECTION = re.compile(r'^\s*\[(.+)\]\s*$')
_UE_INI_KV = re.compile(rf'^(\s*)([{re.escape(_UE_INI_COMMANDS)}])?(.+?)(\s*=\s*)(.*)$')


def _ue_ini_map(sections):
    out = {}
    for section, opts in (sections or {}).items():
        bucket = out.setdefault(section.casefold(), {'name': section, 'keys': {}})
        items = opts.items() if isinstance(opts, dict) else ((key, None) for key in opts)
        for key, value in items:
            bucket['keys'][key.casefold()] = (key, value)
    return out


def _ue_ini_array_values(text, section, key, *, symbol_commands=True):
    """Read the local array in file order. Loose INIs (FConfigFile::Read) append bare keys without +/- prefixes."""
    values, current = [], ''
    for line in text.splitlines():
        header = _UE_INI_SECTION.match(line)
        if header:
            current = header.group(1)
            continue
        if current.casefold() != section.casefold() or line.lstrip().startswith(';'):
            continue
        parsed = _UE_INI_KV.match(line)
        if not parsed:
            continue
        _, command, name, _, value = parsed.groups()
        if not symbol_commands:
            if command or name.strip().casefold() != key.casefold():
                continue
            values.append(value.strip())
            continue
        if name.strip().casefold() != key.casefold():
            continue
        value = value.strip()
        if command == '!':
            values.clear()
        elif command == '-':
            values = [item for item in values if item != value]
        elif command == '.':
            values.append(value)
        elif command == '+':
            if value not in values:
                values.append(value)
        else:
            values = [value]
    return values


def _ue_ini_struct_field(value, field):
    match = re.search(r'(?:^|[,(])\s*' + re.escape(field) +
                      r'\s*=\s*(?:"([^"]*)"|([^,)]*))', value, re.IGNORECASE)
    return (match.group(1) if match.group(1) is not None else match.group(2).strip()) if match else ''


def _merge_ue_ini_arrays_text(text, arrays, *, symbol_commands=True):
    """Append missing named structs without replacing the project's entries."""
    nl = '\r\n' if '\r\n' in text else '\n'
    prefix = '+' if symbol_commands else ''
    for section, keys in (arrays or {}).items():
        additions = []
        for key, (identity_field, entries) in keys.items():
            existing = {
                _ue_ini_struct_field(value, identity_field).casefold(): value
                for value in _ue_ini_array_values(text, section, key, symbol_commands=symbol_commands)
            }
            for value in entries:
                identity = _ue_ini_struct_field(value, identity_field)
                if not identity or identity.casefold() in existing:
                    continue
                additions.append(f'{prefix}{key}={value}')
                existing[identity.casefold()] = value
        if not additions:
            continue
        lines, current, insertion = text.splitlines(), '', None
        for index, line in enumerate(lines):
            header = _UE_INI_SECTION.match(line)
            if header:
                if current.casefold() == section.casefold():
                    insertion = index
                current = header.group(1)
        if current.casefold() == section.casefold():
            insertion = len(lines)
        if insertion is None:
            if lines and lines[-1].strip():
                lines.append('')
            lines.append(f'[{section}]')
            insertion = len(lines)
        lines[insertion:insertion] = additions
        text = nl.join(lines) + nl
    return text


def _patch_ue_ini_text(text, sets=None, removes=None, arrays=None, *, symbol_commands=True):
    text = _merge_ue_ini_arrays_text(text, arrays, symbol_commands=symbol_commands)
    want, drop = _ue_ini_map(sets), _ue_ini_map(removes)
    nl = '\r\n' if '\r\n' in text else '\n'
    ended = text.endswith('\n') or text.endswith('\r\n')
    lines, out, i, seen = text.splitlines(), [], 0, set()

    def append_remaining(sec_cf):
        bucket = want.get(sec_cf)
        if not bucket:
            return
        for orig_key, value in bucket['keys'].values():
            if value is not None:
                out.append(f'{orig_key}={value}')
        bucket['keys'].clear()

    while i < len(lines):
        line = lines[i]
        header = _UE_INI_SECTION.match(line)
        if not header:
            out.append(line)
            i += 1
            continue
        name = header.group(1)
        sec_cf = name.casefold()
        seen.add(sec_cf)
        out.append(line)
        i += 1
        while i < len(lines) and not _UE_INI_SECTION.match(lines[i]):
            line = lines[i]
            parsed = None
            if line.strip() and not line.lstrip().startswith(';'):
                parsed = _UE_INI_KV.match(line)
            if parsed is None:
                out.append(line)
                i += 1
                continue
            indent, cmd, key, eq, value = parsed.groups()
            cmd, key = cmd or '', key.rstrip()
            key_cf = key.casefold()
            if key_cf in drop.get(sec_cf, {}).get('keys', {}):
                i += 1
                continue
            bucket = want.get(sec_cf)
            if bucket and not cmd and key_cf in bucket['keys']:
                _, new_value = bucket['keys'].pop(key_cf)
                out.append(f'{indent}{cmd}{key}{eq}{new_value}')
                i += 1
                continue
            out.append(line)
            i += 1
        append_remaining(sec_cf)

    missing = [want[k] for k in want if k not in seen and want[k]['keys']]
    if missing:
        if out and out[-1].strip():
            out.append('')
        for bucket in missing:
            out.append(f'[{bucket["name"]}]')
            append_remaining(bucket['name'].casefold())
    body = nl.join(out)
    if ended or text == '' or missing:
        return body + nl
    return body


def _patch_ini(file_path, sections=None, removes=None, arrays=None, *, symbol_commands=True):
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding='utf-8-sig') if path.exists() else ''
    path.write_text(
        _patch_ue_ini_text(text, sections, removes, arrays, symbol_commands=symbol_commands),
        encoding='utf-8',
    )
    return path


def _write_gasp_config(dest_root, source_root):
    cfg, template = Path(dest_root) / 'Config', Path(source_root) / 'Config'
    sections = (
        ('DefaultEngine.ini', '/Script/Engine.DataDrivenConsoleVariableSettings',
         {'CVarsArray': 'Name'}),
        ('DefaultGameplayTags.ini', '/Script/GameplayTags.GameplayTagsSettings',
         {'GameplayTagList': 'Tag', 'GameplayTagRedirects': 'OldTagName'}),
    )
    has_tag_files = False
    tags_dir = template / 'Tags'
    if tags_dir.is_dir():
        section = '/Script/GameplayTags.GameplayTagsList'
        keys = {'GameplayTagList': 'Tag', 'GameplayTagRedirects': 'OldTagName'}
        for src in sorted(tags_dir.rglob('*.ini')):
            source = src.read_text(encoding='utf-8-sig')
            arrays = {section: {
                key: (identity, _ue_ini_array_values(source, section, key, symbol_commands=False))
                for key, identity in keys.items()
            }}
            if any(entries for _, entries in arrays[section].values()):
                has_tag_files = True
                _patch_ini(cfg / 'Tags' / src.relative_to(tags_dir), arrays=arrays, symbol_commands=False)
    for filename, section, keys in sections:
        src_path = template / filename
        arrays = None
        if src_path.is_file():
            source = src_path.read_text(encoding='utf-8-sig')
            extracted = {
                key: (identity, _ue_ini_array_values(source, section, key))
                for key, identity in keys.items()
            }
            if any(entries for _, entries in extracted.values()):
                arrays = {section: extracted}
        sets = ({section: {'ImportTagsFromConfig': 'True'}}
                if filename == 'DefaultGameplayTags.ini' and (arrays or has_tag_files)
                else None)
        if sets or arrays:
            _patch_ini(cfg / filename, sets, arrays=arrays)


def _setting(key, default=''):
    try:
        value = mineprep.config['Settings'][key]
        return default if value is None else value
    except Exception:
        return default


def _write_project_ini(dest_root):
    _write_gasp_config(dest_root, _project_root())
    ffmpeg = str(_setting('ffmpeg_path') or '').strip()
    cli = {}
    if ffmpeg:
        cli['ExecutablePath'] = f'"{os.path.normpath(ffmpeg)}"'
    cli.update({
        'VideoCodec': 'libx265',
        'AudioCodec': 'aac',
        'OutputFileExtension': 'mp4',
        'CommandLineFormat': r'"-hide_banner -y -loglevel error {AdditionalLocalArgs}"',
    })
    _patch_ini(os.path.join(dest_root, 'Config', 'DefaultEngine.ini'), {
        '/Script/MovieRenderPipelineCore.MoviePipelineCommandLineEncoderSettings': cli,
        '/Script/Engine.RendererSettings': {
            'r.DefaultFeature.AutoExposure': 'False',
            'r.RayTracing': 'True',
            'r.RayTracing.Shadows': 'True',
            'r.Lumen.HardwareRayTracing': 'True',
            'r.AllowStaticLighting': 'False',
            'r.CustomDepth': '3',
            'r.PostProcessing.PropagateAlpha': 'True',
            'r.Deferred.SupportPrimitiveAlphaHoldout': 'True',
            'r.Translucency.HeterogeneousVolumes': 'True',
            'r.Substrate': 'True',
            'r.Substrate.OpaqueMaterialRoughRefraction': 'True',
            'r.GenerateMeshDistanceFields': 'True',
            'r.Velocity.TemporalResponsiveness.Supported': '1',
        },
        '/Script/Engine.GarbageCollectionSettings': {
            'gc.AssetClustreringEnabled': 'True',
            'gc.ActorClusteringEnabled': 'True',
        },
        '/Script/Engine.Engine': {
            'GenerateDefaultTimecodeFrameRate': '(Numerator=60,Denominator=1)',
        },
        '/Script/WaterAdvanced.ShallowWaterSettings': {
            'UseDefaultShallowWaterSubsystem': 'True',
            'ShallowWaterSimParameters': '(WorldGridSize=5000,ResolutionMaxAxis=768)',
        },
        '/Script/DLSS.DLSSSettings': {
            'bEnableDLSSInEditorViewports': 'True',
            'bEnableDLSSInPlayInEditorViewports': 'True',
        },
        '/Script/PythonScriptPlugin.PythonScriptPluginSettings': {
            'bRemoteExecution': 'True',
        },
    }, removes={
        '/Script/DLSS.DLSSSettings': ['bEnableDLSSInEditorViewport'],
    })
    _patch_ini(os.path.join(dest_root, 'Config', 'DefaultInput.ini'), {
        '/Script/EnhancedInput.EnhancedInputDeveloperSettings': {
            'bEnableUserSettings': 'True',
        },
    })
    _patch_ini(os.path.join(dest_root, 'Config', 'DefaultEditor.ini'), {
        '/Script/UnrealEd.BlueprintEditorProjectSettings': {
            'bAllowImpureToPureNodeConversion': 'True',
        },
    })
    _patch_ini(os.path.join(dest_root, 'Config', 'DefaultEditorSettings.ini'), {
        '/Script/UnrealEd.EditorPerformanceSettings': {
            'bShowFrameRateAndMemory': 'True',
            'bThrottleCPUWhenNotForeground': 'False',
        },
    })
    mcp_autostart = {
        '/Script/ModelContextProtocolEngine.ModelContextProtocolSettings': {
            'bAutoStartServer': 'True',
        },
    }
    _patch_ini(os.path.join(dest_root, 'Config', 'DefaultEditorPerProjectUserSettings.ini'), {
        '/Script/UnrealEd.EditorLoadingSavingSettings': {
            'LoadLevelAtStartup': 'LastOpened',
        },
        '/Script/AvalancheEditor.AvaEditorSettings': {
            'bAutoActivateMotionDesignViewport': 'False',
        },
        **mcp_autostart,
    })
    editor_saved = {'win32': 'WindowsEditor', 'darwin': 'MacEditor', 'linux': 'LinuxEditor'}.get(sys.platform)
    if editor_saved:
        user_ini = os.path.join(dest_root, 'Saved', 'Config', editor_saved, 'EditorPerProjectUserSettings.ini')
        if os.path.isfile(user_ini):
            _patch_ini(user_ini, mcp_autostart)
    _patch_ini(os.path.join(dest_root, 'Config', 'Windows', 'WindowsEngine.ini'), {
        'ShaderPlatformConfig PCD3D_SM6': {
            'BindlessConfiguration': 'Minimal',
        },
    })


def _run_installer_script(installer):
    script = os.path.join(installer, 'Readme素材', '自动化处理脚本.py')
    if not os.path.isfile(script):
        mineprep.panic('找不到自动化处理脚本', script)
    if os.path.isfile(script):
        try:
            runpy.run_path(script, run_name='__main__')
        except Exception as extra:
            mineprep.panic('自动化处理脚本失败', extra)


def update_installer(props, filter_props=None, extra_props=None, script_props=None):
    """出问题会 panic，用户选「是」则继续下一步，「否」则中止。"""
    installer = target_dir(props) or installer_dir()
    try:
        assert os.path.isdir(installer), f'安装包路径{installer}不存在'
    except Exception as extra:
        mineprep.panic('安装包路径不存在', extra)
        return ''

    dest_content = os.path.join(installer, 'Mineprep')
    dest_plugin = os.path.join(installer, '实验性功能(C++)', 'Mineprep')
    for label, path in (
        ('installer_dir/Mineprep', dest_content),
        ('installer_dir/实验性功能(C++)/Mineprep', dest_plugin),
    ):
        if not os.path.isdir(path):
            mineprep.panic(f'仓库缺少 {label}', path)

    skip_fn = load_skip_fn(script_props)
    try:
        manifest_skip = _mod_manifest_filter(props)
    except (ValueError, OSError) as err:
        mineprep.warn('模组清单筛选失败 / Mod manifest filtering failed', err)
        return ''
    if not confirm_copy(props, filter_props, extra_props, skip_fn=skip_fn,
                        manifest_skip=manifest_skip):
        return ''

    _sync_trees(
        props, filter_props, extra_props, installer,
        installer=True, skip_fn=skip_fn, manifest_skip=manifest_skip,
    )
    if getattr(props, 'RunScript', True):
        _run_installer_script(installer)
    mineprep.prints(f'已更新{installer}')
    return installer


def _copy_python_libs(dest):
    src = os.path.join(_project_root(), *_PIP_LIB.split('/'))
    dst = os.path.join(dest, *_PIP_LIB.split('/'))
    if not os.path.isdir(src):
        mineprep.panic('找不到 Python 库', src)
        return False
    try:
        shutil.copytree(src, dst, dirs_exist_ok=True)
    except Exception as extra:
        mineprep.panic('复制 Python 库失败', extra)
        return False
    return True


def migrate_plugin(props, filter_props=None, extra_props=None, script_props=None):
    """把当前工程的 Mineprep 与实验性插件复制到另一个工程，并写入 ini。"""
    dest = target_dir(props)
    try:
        assert dest and os.path.isdir(dest), f'目标文件夹{dest}不存在'
    except Exception as extra:
        mineprep.panic('目标文件夹不存在', extra)
        return ''
    if not _has_uproject(dest):
        mineprep.panic(
            i18n('未找到 .uproject，请选择工程根目录', 'No .uproject found; pick the project root'),
            dest,
        )
        if not _has_uproject(dest):
            return ''

    src_root = _project_root()
    if os.path.normcase(os.path.normpath(dest)) == os.path.normcase(os.path.normpath(src_root)):
        mineprep.panic(
            i18n('不能迁移到当前工程', 'Cannot migrate onto the current project'),
            dest,
        )
        return ''

    skip_fn = load_skip_fn(script_props)
    try:
        manifest_skip = _mod_manifest_filter(props)
    except (ValueError, OSError) as err:
        mineprep.warn('模组清单筛选失败 / Mod manifest filtering failed', err)
        return ''
    if not confirm_copy(props, filter_props, extra_props, skip_fn=skip_fn,
                        manifest_skip=manifest_skip):
        return ''

    _sync_trees(
        props, filter_props, extra_props, dest,
        installer=False, skip_fn=skip_fn, manifest_skip=manifest_skip,
    )
    if getattr(props, 'CopyPythonLib', False):
        _copy_python_libs(dest)
    _write_project_ini(dest)
    mineprep.prints(i18n('已迁移至 {path}。请先关闭当前工程，再打开目标工程。',
                        'Migrated to {path}. Please close the current project before opening the target project.').format(path=str(dest)))
    return dest
