"""Offline localization analysis. Never imports the files being inspected."""
import ast
import json
import os
import re
import tempfile
from pathlib import Path

import mcvars
from .localization import Internationalization, _parse_catalog


def _i18n_node(node, namespace, aliases=None):
    aliases = aliases or {}
    if isinstance(node, ast.Name):
        if node.id in aliases:
            return aliases[node.id]
        if node.id in ('i18n', 'I18N'):
            langs = list(mcvars.Languages)
            if node.id == 'I18N':
                langs = ['en', *(lang for lang in langs if lang != 'en')]
            return namespace, '', langs
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name) and node.value.id in aliases.get(None, ('mineprep',)):
            return _i18n_node(ast.Name(id=node.attr), namespace)
        parent = _i18n_node(node.value, namespace, aliases)
        if parent:
            ns, key, langs = parent
            return ns, f'{key}.{node.attr}' if key else node.attr, langs
    if isinstance(node, ast.Subscript):
        parent = _i18n_node(node.value, namespace, aliases)
        if parent:
            return ast.literal_eval(node.slice), parent[1], parent[2]


def _bind(stmt, namespace, aliases):
    """Track direct imports and assignments in source order, including reassignment."""
    if isinstance(stmt, ast.ImportFrom):
        for item in stmt.names:
            name = item.asname or item.name
            if stmt.module in ('mineprep', 'mineprep.localization', 'localization') and item.name in ('i18n', 'I18N'):
                aliases[name] = _i18n_node(ast.Name(id=item.name), namespace)
            elif item.asname or name in aliases:
                aliases[name] = None
            aliases[None].discard(name)
    elif isinstance(stmt, ast.Import):
        for item in stmt.names:
            name = item.asname or item.name.split('.')[0]
            if name in aliases:
                aliases[name] = None
            if item.name in ('mineprep', 'mineprep.localization'):
                aliases[None].add(name)
            elif item.asname:
                aliases[None].discard(name)
    elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        try:
            config = _i18n_node(stmt.value, namespace, aliases)
        except (ValueError, TypeError):
            config = None
        for target in targets:
            if isinstance(target, ast.Name):
                if (target.id in ('i18n', 'I18N') and isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == 'Internationalization'):
                    # The canonical singletons in localization.py are defined this way.
                    continue
                aliases[None].discard(target.id)
                if config or target.id in aliases or target.id in ('i18n', 'I18N'):
                    aliases[target.id] = config


def _dynamic_prefix(call):
    key = next((kw.value for kw in call.keywords if kw.arg == 'key'), None)
    if isinstance(key, ast.JoinedStr) and key.values and isinstance(key.values[0], ast.Constant):
        return key.values[0].value
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return ''


def _i18n_arguments(node):
    args, options = [], {}
    for arg in node.args:
        if isinstance(arg, ast.Starred):
            args.extend(ast.literal_eval(arg.value))
        else:
            args.append(ast.literal_eval(arg))
    for kw in node.keywords:
        value = ast.literal_eval(kw.value)
        options.update(value if kw.arg is None else {kw.arg: value})
    return args, options


def _i18n_properties(call, classes, namespace, aliases):
    """简单的同文件 PropertyGroup；复杂声明交给 agent 查看。"""
    cls = classes[ast.unparse(call.func.value)]
    if len(call.args) > 1 or len(cls.bases) != 1:
        raise ValueError('旧式 localize 或复杂继承')
    config = _i18n_node(call.args[0] if call.args else ast.Name(id='I18N', ctx=ast.Load()), namespace, aliases)
    if config is None:
        raise ValueError('动态或旧式 localize')
    namespace, prefix, langs = config
    _, options = _i18n_arguments(ast.Call(func=call.func, args=[], keywords=call.keywords))
    if options.keys() - {'tooltip'}:
        raise ValueError('不支持的 localize 参数')
    tooltip = options.get('tooltip', False)
    language = 'en' if tooltip is True else tooltip
    if tooltip is not False and (not isinstance(language, str) or not language or language.startswith('_')):
        raise ValueError('无效的 tooltip 语言')
    prefix, result = prefix or cls.name, []
    for field in cls.body:
        target = field.target if isinstance(field, ast.AnnAssign) else (
            field.targets[0] if isinstance(field, ast.Assign) and len(field.targets) == 1 else None)
        if not isinstance(target, ast.Name) or target.id.startswith('_') or isinstance(field.value, ast.Lambda):
            continue
        meta = {}
        if isinstance(field.value, ast.Tuple):
            metadata = field.value.elts[1]
            for key, value in zip(metadata.keys, metadata.values):
                key = ast.literal_eval(key).lower()
                if key in ('displayname', 'category', 'tooltip', 'shorttooltip'):
                    meta[key] = ast.literal_eval(value)
        result.append((namespace, f'{prefix}.{target.id}', {langs[0]: meta.get('displayname', target.id)},
                       langs[0], 'displayname' in meta))
        for segment in meta.get('category', cls.name).split('|'):
            if segment:
                result.append((namespace, f'{prefix}.category.{segment}', {langs[0]: segment}, langs[0],
                               'category' in meta))
        if tooltip is not False:
            for name, suffix in (('tooltip', 'tooltip'), ('shorttooltip', 'short_tooltip')):
                if meta.get(name):
                    result.append((namespace, f'{prefix}.{target.id}.{suffix}', {language: meta[name]}, language, True))
    return result


def _walk(node, namespace, bindings):
    """Trace straight-line bindings without executing the module or following imports."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        bindings = {**bindings, None: bindings[None].copy()}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        names = {arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
        if node.args.vararg:
            names.add(node.args.vararg.arg)
        if node.args.kwarg:
            names.add(node.args.kwarg.arg)
        bindings[None].difference_update(names)
        bindings.update(dict.fromkeys(names))
    yield node, bindings
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, namespace, bindings)
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _bind(child, namespace, bindings)


def _fields(text):
    """Read UE format arguments, skipping backtick-escaped braces and pipes."""
    text = re.sub(r'`[{}|`]', '', text)
    fields = re.findall(r'\{([^{}]*)\}', text)
    rest = re.sub(r'\{[^{}]*\}', '', text)
    if '{' in rest or '}' in rest or '' in fields:
        raise ValueError('格式参数为空或花括号不匹配')
    return set(fields)


def _check_fields(record, item, report):
    native = record.get('_native', 'zh')
    expected = None
    for lang in [native, *(k for k in record if k != native and not k.startswith('_'))]:
        if not record[lang]:
            continue
        try:
            fields = _fields(record[lang])
        except ValueError as exc:
            report['placeholders'].append(dict(item, language=lang, message=str(exc)))
            continue
        if lang == native:
            expected = fields
        elif expected is not None and fields != expected:
            report['placeholders'].append(dict(item, language=lang, missing=sorted(expected - fields),
                                               extra=sorted(fields - expected)))


def _parent_text(record, language):
    # Regional fallback only. An English source is not a Chinese translation.
    while '-' in language:
        language = language.rsplit('-', 1)[0]
        if record.get(language):
            return language, record[language]
    return None, None


def _write_catalog(path, before, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', newline='\n',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        if (path.read_bytes() if path.exists() else None) != before:
            raise OSError('扫描期间词典已被其他程序修改，跳过写入')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def scan(path, *, languages=None, fallback=False, strict=False, write=False):
    """Collect source candidates, then check and optionally merge each catalog."""
    path = Path(path).resolve()
    if not path.exists():
        raise FileNotFoundError(path)
    if not path.is_dir() and path.suffix != '.py':
        raise ValueError('path 须为 Python 文件或 mod 文件夹')
    if languages == 'all':
        languages = mcvars.Languages
    elif isinstance(languages, str):
        raise TypeError("languages 须为语言代码序列或 'all'")
    languages = list(('zh', 'en') if languages is None else languages)
    if any(not isinstance(lang, str) or not lang or lang.startswith('_') for lang in languages):
        raise ValueError('无效的语言代码')
    report = {name: [] for name in ('added', 'untranslated', 'unused', 'dynamic', 'errors',
                                    'mismatched', 'placeholders', 'redundant', 'unverified', 'fallback')}
    uncertain = {}
    incomplete = set()
    files, catalogs, scopes, entries, conflicts = [], set(), {}, {}, set()
    references = set()
    if path.is_file():
        files = [path]
    else:
        for folder, dirs, names in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in {'.git', '__pycache__', '.venv', 'venv', 'node_modules', 'Intermediate', 'Saved'})
            files.extend(Path(folder) / name for name in sorted(names)
                         if name.endswith('.py') or name in ('i18n.json', 'mod_manifest.toml'))

    def add(namespace, key, texts, native, source, read_only=False, check=True):
        if not key:
            return
        if (not isinstance(namespace, str) or not isinstance(key, str)
                or any(not isinstance(lang, str) or lang.startswith('_') or not isinstance(text, str)
                       for lang, text in texts.items())):
            raise ValueError('namespace、key 和语言文本须为字符串')
        identity = catalog, namespace, key
        scopes.setdefault(catalog, set()).add(namespace)
        references.add(identity)
        if read_only:
            return
        entry = entries.setdefault(identity, {'native': native, 'texts': {}, 'source': source})
        if check and texts:
            entry['check'] = True
        if texts and not entry['texts']:
            entry['native'] = native
        if any(lang in entry['texts'] and entry['texts'][lang] != text for lang, text in texts.items()):
            if identity not in conflicts:
                report['errors'].append({'file': source, 'message': f'{namespace}.{key} 源码文本冲突，跳过补写'})
            conflicts.add(identity)
        entry['texts'].update(texts)

    for file in files:
        if file.name == 'i18n.json':
            catalogs.add(file)
            continue
        catalog, namespace = Internationalization._location(str(file.with_name('__init__.py') if file.suffix == '.toml' else file))
        catalogs.add(catalog)
        scopes.setdefault(catalog, set()).add(namespace)
        try:
            source = file.read_text(encoding='utf-8-sig')
            if file.suffix == '.toml':
                import tomllib
                data = tomllib.loads(source)
                if data.get('schema_version') != 2 or not file.with_name('__init__.py').is_file():
                    raise ValueError('仅支持 schema_version=2 的文件夹 mod 清单')
                for key in ('Name', 'Description'):
                    value = data.get(key, '')
                    if isinstance(value, str):
                        continue
                    texts = dict(zip(mcvars.Languages, value)) if isinstance(value, list) else value
                    if not isinstance(texts, dict) or not texts.get(mcvars.Languages[0]):
                        raise ValueError(f'{key} 缺少清单原文')
                    add(namespace, f'mod_info.{key}', {lang: text for lang, text in texts.items() if text},
                        mcvars.Languages[0], str(file))
                continue
            tree = ast.parse(source, filename=str(file))
        except (OSError, ValueError, SyntaxError) as exc:
            incomplete.add(catalog)
            report['errors'].append({'file': str(file), 'message': str(exc)})
            continue
        aliases = {None: {'mineprep'}}
        # The core utils wrapper imports i18n lazily to avoid a circular import.
        if file == Path(__file__).with_name('utils.py'):
            aliases['_i18n'] = _i18n_node(ast.Name(id='i18n'), namespace)
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'I18N_DYNAMIC_PREFIXES'
                                                    for t in stmt.targets):
                try:
                    prefixes = ast.literal_eval(stmt.value)
                    if not isinstance(prefixes, (list, tuple)) or not all(isinstance(p, str) for p in prefixes):
                        raise ValueError('I18N_DYNAMIC_PREFIXES 需要字符串序列')
                    uncertain.setdefault((catalog, namespace), set()).update(prefixes)
                except (TypeError, ValueError) as exc:
                    report['errors'].append({'file': str(file), 'message': str(exc)})
        classes = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                   and any(ast.unparse(base) in ('PropertyGroup', 'mineprep.PropertyGroup') for base in node.bases)}
        for node, local in _walk(tree, namespace, aliases):
            if not isinstance(node, (ast.Call, ast.BinOp)):
                continue
            location = f'{file}:{node.lineno}'
            config = None
            try:
                if isinstance(node, ast.BinOp):
                    if isinstance(node.op, ast.MatMult) and _i18n_node(node.left, namespace, local):
                        raise ValueError('外部或内存词典')
                    if not isinstance(node.op, ast.BitOr):
                        continue
                    config = _i18n_node(node.left, namespace, local)
                    if config is None:
                        continue
                    text = ast.literal_eval(node.right)
                    if not isinstance(text, str):
                        raise ValueError('i18n | 需要字符串')
                    ns, prefix, langs = config
                    add(ns, prefix or text, {langs[0]: text} if text else {}, langs[0],
                        location, read_only=True)
                    continue
                config = _i18n_node(node.func, namespace, local)
                if config:
                    ns, prefix, langs = config
                    args, options = _i18n_arguments(node)
                    if len(args) > len(langs):
                        raise ValueError('位置文本超出默认语言数量')
                    if 'source' in options:
                        if args:
                            raise ValueError('重复 source')
                        args = [options.pop('source')]
                    override = options.pop('namespace', None)
                    ns = ns if override is None else override
                    key = options.pop('key', None)
                    check = options.pop('check', True)
                    read_only = options.pop('read_only', False)
                    texts = {lang: text for lang, text in {**dict(zip(langs, args)), **options}.items() if text}
                    key = key if key is not None else prefix or texts.get(langs[0], '')
                    add(ns, key, texts, langs[0], location, read_only=read_only, check=check)
                elif isinstance(node.func, ast.Attribute) and node.func.attr == 'localize':
                    for ns, key, texts, native, explicit in _i18n_properties(node, classes, namespace, local):
                        add(ns, key, texts, native, location, check=explicit)
                elif (isinstance(node.func, ast.Name) and node.func.id == 'Internationalization' or
                      isinstance(node.func, ast.Attribute) and node.func.attr in ('Internationalization', 'from_data')
                      and ast.unparse(node.func) in ('mineprep.Internationalization', 'Internationalization.from_data',
                                                     'mineprep.Internationalization.from_data')):
                    raise ValueError('自定义实例不静态展开')
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                if config and isinstance(node, ast.Call):
                    ns, key, _ = config
                    prefix = _dynamic_prefix(node) or key
                    if prefix and isinstance(ns, str):
                        uncertain.setdefault((catalog, ns), set()).add(prefix)
                report['dynamic'].append({'file': str(file), 'line': node.lineno,
                                          'source': ast.get_source_segment(source, node)})

    for catalog in sorted(catalogs):
        try:
            before = catalog.read_bytes() if catalog.exists() else None
            data = _parse_catalog(before) if before is not None else {}
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            report['errors'].append({'file': str(catalog), 'message': str(exc)})
            continue
        updated = {ns: rows.copy() for ns, rows in data.items()}
        for (owner, ns, key), entry in entries.items():
            if owner != catalog or (owner, ns, key) in conflicts:
                continue
            existing = data.get(ns, {}).get(key)
            if existing is None:
                native = entry['native']
                existing = {} if native == 'zh' else {'_native': native}
                existing[native] = entry['texts'].get(native) or key
            else:
                native = existing.get('_native', 'zh')
                code = entry['texts'].get(native)
                if entry.get('check') and code and code != existing[native]:
                    report['mismatched'].append(dict(file=str(catalog), namespace=ns, key=key,
                        source=entry['source'], language=native, code=code, stored=existing[native]))
            merged = {**entry['texts'], **existing}
            if merged != data.get(ns, {}).get(key):
                updated.setdefault(ns, {})[key] = merged
                report['added'].append({'file': str(catalog), 'namespace': ns, 'key': key,
                                        'texts': merged, 'source': entry['source']})

        start = len(report['placeholders'])
        for ns, rows in updated.items():
            external = ns not in scopes.get(catalog, ())
            if external and (path.is_file() or not catalog.is_relative_to(path)):
                continue
            prefixes = tuple(uncertain.get((catalog, ns), ()))
            for key, record in rows.items():
                item = {'file': str(catalog), 'namespace': ns, 'key': key}
                if (catalog, ns, key) not in references:
                    unknown = external or catalog in incomplete or key.startswith(prefixes)
                    report['unverified' if unknown else 'unused'].append(item)
                _check_fields(record, item, report)
                missing = []
                for lang in languages:
                    parent, inherited = _parent_text(record, lang)
                    if not record.get(lang):
                        if fallback and inherited:
                            report['fallback'].append(dict(item, language=lang, parent=parent))
                        else:
                            missing.append(lang)
                    elif inherited == record[lang]:
                        report['redundant'].append(dict(item, language=lang, parent=parent))
                if missing:
                    report['untranslated'].append(dict(item, languages=missing))

        if write and updated != data:
            if catalog in incomplete:
                continue
            if len(report['placeholders']) != start:
                report['errors'].append({'file': str(catalog), 'message': '占位符异常，跳过整个词典写入'})
                continue
            try:
                _write_catalog(catalog, before, updated)
            except OSError as exc:
                report['errors'].append({'file': str(catalog), 'message': str(exc)})
    if strict:
        for kind in ('mismatched', 'placeholders', 'untranslated'):
            for issue in report[kind]:
                report['errors'].append(dict(issue, message=f"{issue['namespace']}.{issue['key']}: {kind}"))
    return report
