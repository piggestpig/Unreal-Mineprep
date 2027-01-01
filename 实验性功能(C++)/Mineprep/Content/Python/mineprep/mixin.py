"""Lightweight manifest-declared function & class-method injection for Mineprep public modules.

Author usage in a mod's `mod_manifest.toml`:
    schema_version = 2
    Name = "MyMod"
    Priority = 100
    EnabledByDefault = true
    ReloadWithMineprep = true
    Injections = ["spawn_hooks.py"]

And in `spawn_hooks.py`:
    from mineprep.mixin import inject

    @inject("editor_tools.spawn_mob")
    def tag_spawned_mob(next_call, *args, **kwargs):
        actor = next_call(*args, **kwargs)
        if actor is not None:
            actor.set_actor_label(actor.get_actor_label() + "_tag")
        return actor

    # Public class methods are also supported (`module.Class.method`, preserving class identity):
    # @inject("model.lowpoly.LowPolyModel.add_box")
    # def hook_add_box(next_call, self, *args, **kwargs):
    #     return next_call(self, *args, **kwargs)

Ordering:
  Higher mod `Priority` wraps outermost (runs before-logic first, after-logic last):
    high-priority before -> low-priority before -> original -> low-priority after -> high-priority after.
  Ties break by mod name, manifest file order, then declaration order.
  Synchronized on startup and full `mineprep.reload()`.
"""

from __future__ import annotations

import functools
import importlib
import importlib.util
import inspect
import re
import sys
import tomllib
import traceback
from dataclasses import dataclass
from pathlib import Path

import mcvars

try:
    import unreal
except ModuleNotFoundError:
    unreal = None

MODS_DIR = Path(__file__).resolve().parents[1] / 'mods'
MANIFEST_NAME = 'mod_manifest.toml'
INJECTION_MODULE_PREFIX = '_mineprep_injections.'
_BLOCKED_MODULES = frozenset({'mixin', 'reloading'})


@dataclass(frozen=True)
class _HookEntry:
    mod: str
    file: str
    target: str
    priority: int
    func: object


_STAGING: list[tuple[str, object]] | None = None
_ACTIVE_CHAINS: dict[str, list[_HookEntry]] = {}
_TARGETS: dict[str, tuple[object, str, object, object, str]] = {}
_ACTIVE_MODS: set[str] = set()
_FAILED_MODS: dict[str, str] = {}


def _log_error(message: str):
    if unreal is not None:
        unreal.log_error(f'[Mineprep.mixin] {message}')
    else:
        print(f'[Mineprep.mixin] ERROR: {message}', file=sys.stderr)


def _log_warning(message: str):
    if unreal is not None:
        unreal.log_warning(f'[Mineprep.mixin] {message}')
    else:
        print(f'[Mineprep.mixin] WARNING: {message}', file=sys.stderr)


def normalize_target(target: str, *, private=False) -> tuple[str, str, str]:
    """Normalize `'editor_tools.spawn_mob'`, `'mineprep.editor_tools.spawn_mob'`, or `'module.Class.method'`.

    Returns `(canonical_key, owner_subpath, attr_name)`.
    """
    if not isinstance(target, str) or not target.strip():
        raise ValueError('inject target must be a non-empty string')
    key = target.strip()
    if key.startswith('mineprep.'):
        key = key[len('mineprep.'):]
    owner_subpath, sep, attr_name = key.rpartition('.')
    if not sep or not owner_subpath or not attr_name:
        raise ValueError(f'inject target must be "module.function" or "module.Class.method": {target!r}')
    parts = owner_subpath.split('.')
    if any(not p.isidentifier() or p.startswith('_') for p in parts):
        raise ValueError(f'inject target path must be public mineprep module/class path: {target!r}')
    if not attr_name.isidentifier() or attr_name.startswith('__'):
        raise ValueError(f'invalid injection target: {target!r}')
    if attr_name.startswith('_') and private is not True:
        raise ValueError(f'private injection target requires private=True: {target!r}')
    if parts[0] in _BLOCKED_MODULES:
        raise ValueError(f'mineprep.{parts[0]} cannot be an injection target')
    return f'{owner_subpath}.{attr_name}', owner_subpath, attr_name


def validate_injections(mod_dir: Path, entries) -> list[str]:
    """Validate `Injections` list in `mod_manifest.toml` (relative `.py` files inside `mod_dir`)."""
    if not isinstance(entries, list) or not all(isinstance(p, str) and p.strip() for p in entries):
        raise ValueError('Injections 须为非空相对 .py 路径组成的数组')
    root = Path(mod_dir).resolve()
    result = []
    seen = set()
    for raw in entries:
        rel = raw.strip().replace('\\', '/')
        path = Path(rel)
        if path.is_absolute() or '..' in path.parts or not rel.endswith('.py'):
            raise ValueError(f'Injections 路径必须为模组目录内的相对 .py 文件: {raw!r}')
        resolved = (root / path).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f'Injections 路径越界出模组目录: {raw!r}') from exc
        if rel in seen:
            raise ValueError(f'Injections 包含重复路径: {raw!r}')
        seen.add(rel)
        result.append(rel)
    return result


def inject(target: str, *, private=False):
    """Wrap an existing Mineprep function or method. Opt into unstable _names with private=True.

    The decorated function receives `(next_call, *args, **kwargs)` and controls
    before/after logic, argument/return mutation, or short-circuiting.
    """
    canonical, _, _ = normalize_target(target, private=private)

    def decorator(func):
        if not callable(func):
            raise TypeError(f'@inject({target!r}) requires a callable')
        if _STAGING is None:
            raise RuntimeError(
                f'@inject({target!r}) 必须在模组 Injections 脚本中由启动或 mineprep.reload() 加载'
            )
        _STAGING.append((canonical, func))
        return func

    return decorator


def describe(target: str | None = None):
    """Inspect active injection chains in real execution order (outermost first)."""
    def _format(entries: list[_HookEntry]) -> list[dict]:
        return [
            {
                'mod': e.mod,
                'file': e.file,
                'hook': getattr(e.func, '__name__', repr(e.func)),
                'priority': e.priority,
            }
            for e in entries
        ]

    if target is None:
        return {key: _format(entries) for key, entries in _ACTIVE_CHAINS.items()}
    canonical, _, _ = normalize_target(target, private=True)
    return _format(_ACTIVE_CHAINS.get(canonical, []))


def failed_mods() -> dict[str, str]:
    """Return `{mod_name: error_reason}` for mods whose injections failed this pass."""
    return dict(_FAILED_MODS)


def active_mods() -> frozenset[str]:
    """Return mod names whose injections are active in the current session."""
    return frozenset(_ACTIVE_MODS)


def read_manifest(path):
    """读取可选清单；不存在返回 None，存在但无效则报错（供注入阶段与普通模组阶段共用）。"""
    path = Path(path)
    if not path.exists():
        return None
    with path.open('rb') as stream:
        data = tomllib.load(stream)
    if type(data.get('schema_version')) is not int or data['schema_version'] != 2:
        raise ValueError(f'{path}: schema_version 必须是整数 2')
    for key in ('Name', 'Description'):
        if key not in data:
            continue
        value = data[key]
        valid = isinstance(value, str)
        if isinstance(value, list):
            valid = (1 <= len(value) <= len(mcvars.Languages) and bool(value[0])
                     and all(isinstance(v, str) for v in value))
        elif isinstance(value, dict):
            valid = (bool(value.get(mcvars.Languages[0]))
                     and all(re.fullmatch(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*', lang)
                             and isinstance(text, str) for lang, text in value.items()))
        if not valid:
            raise ValueError(f'{path}: {key} 须为字符串、i18n 语言数组或含 {mcvars.Languages[0]} 原文的语言字典')
    for key, expected in (('Version', str), ('CreatedBy', str), ('Priority', int),
                          ('EnabledByDefault', bool), ('ReloadWithMineprep', bool), ('Advanced', bool)):
        if key in data and type(data[key]) is not expected:
            raise ValueError(f'{path}: {key} 须为 {expected.__name__}')
    build = data.get('build', {})
    if not isinstance(build, dict) or build.keys() - {'paths', 'paths_exclude_pattern'}:
        raise ValueError(f'{path}: build 只支持 paths 或 paths_exclude_pattern')
    if 'paths' in build and 'paths_exclude_pattern' in build:
        raise ValueError(f'{path}: paths 和 paths_exclude_pattern 不能同时声明')
    for key, value in build.items():
        if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
            raise ValueError(f'{path}: build.{key} 须为非空字符串组成的数组')
    if 'Injections' in data:
        data['Injections'] = validate_injections(path.parent, data['Injections'])
    return data


def _iter_manifest_injections(mods_dir: Path, enabled_mods: set[str] | None):
    """Read `mod_manifest.toml` via shared `read_manifest` without importing any mod package."""
    if not mods_dir.is_dir():
        return []
    candidates = []
    for entry in sorted(mods_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith(('_', '.')):
            continue
        manifest_path = entry / MANIFEST_NAME
        if not manifest_path.is_file():
            continue
        mod_name = f'mods.{entry.name}'
        try:
            data = read_manifest(manifest_path)
        except Exception as exc:
            # Record injection failure only when this manifest actually declares Injections
            # (or cannot be parsed as TOML at all and might declare Injections).
            mentions_injections = True
            try:
                with manifest_path.open('rb') as stream:
                    raw = tomllib.load(stream)
                mentions_injections = bool(raw.get('Injections'))
            except Exception:
                mentions_injections = True
            if mentions_injections:
                _FAILED_MODS[mod_name] = f'清单校验失败: {exc}'
                _log_error(f'{mod_name} 清单校验失败，已跳过注入: {exc}')
            continue
        if not data:
            continue
        files = data.get('Injections')
        if not files:
            continue
        enabled = (
            data.get('EnabledByDefault', False)
            if enabled_mods is None
            else mod_name in enabled_mods
        )
        if not enabled:
            continue
        priority = data.get('Priority', 0)
        candidates.append((mod_name, entry, priority, files))
    candidates.sort(key=lambda item: (-item[2], item[0]))
    return candidates


def _load_injection_file(mod_name: str, mod_dir: Path, rel_path: str, index: int) -> tuple[str, list[tuple[str, object]]]:
    global _STAGING
    full_path = (mod_dir / rel_path).resolve()
    if not full_path.is_file():
        raise FileNotFoundError(f'找不到注入脚本: {full_path}')
    short = mod_name.removeprefix('mods.')
    stem = Path(rel_path).stem
    synth_name = f'{INJECTION_MODULE_PREFIX}{short}.{index}_{stem}'
    spec = importlib.util.spec_from_file_location(synth_name, full_path)
    if spec is None or spec.loader is None:
        raise ImportError(f'无法构建注入模块规格: {full_path}')
    module = importlib.util.module_from_spec(spec)
    staged: list[tuple[str, object]] = []
    prev_staging = _STAGING
    _STAGING = staged
    sys.modules[synth_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(synth_name, None)
        raise
    finally:
        _STAGING = prev_staging
    return synth_name, staged


def _resolve_target_object(canonical: str):
    """Resolve `module.function` or `module.Class.method` -> `(owner, attr, raw_attr, orig_fn, kind)`."""
    # inject() checked each declaration before staging.
    _, owner_subpath, attr_name = normalize_target(canonical, private=True)
    full_mod_name = f'mineprep.{owner_subpath}'
    try:
        module = importlib.import_module(full_mod_name)
    except ModuleNotFoundError as exc:
        # Only fall back to class-method resolution when the missing module IS the target path itself
        # (not an unrelated missing dependency imported inside a real module).
        if exc.name != full_mod_name:
            raise
        mod_subpath, sep, cls_name = owner_subpath.rpartition('.')
        if not sep:
            raise
        module = importlib.import_module(f'mineprep.{mod_subpath}')
        if not hasattr(module, cls_name):
            raise AttributeError(f'目标类不存在: mineprep.{owner_subpath}') from exc
        cls = getattr(module, cls_name)
        if not inspect.isclass(cls):
            raise TypeError(f'mineprep.{owner_subpath} 不是类，无法注入成员方法: {canonical}') from exc
        cls_owner_mod = getattr(cls, '__module__', '')
        cls_real_name = getattr(cls, '__name__', cls_name)
        if cls_owner_mod != module.__name__:
            if cls_owner_mod.startswith('mineprep.'):
                def_mod = importlib.import_module(cls_owner_mod)
                if getattr(def_mod, cls_real_name, None) is cls:
                    def_key = f'{cls_owner_mod.removeprefix("mineprep.")}.{cls_real_name}.{attr_name}'
                    raise ValueError(f'mineprep.{canonical} 指向重导出类，请改用定义路径: {def_key}') from exc
                raise ValueError(f'mineprep.{canonical} 指向定义在 {cls_owner_mod} 的类，请改用其定义模块路径') from exc
            raise ValueError(
                f'不支持注入外部类方法（{cls_owner_mod or "unknown"}.{cls_real_name}），'
                f'仅允许注入 mineprep.* 模块内定义的类: mineprep.{canonical}'
            ) from exc
        if attr_name not in cls.__dict__:
            for base in cls.__mro__[1:]:
                if attr_name in base.__dict__:
                    base_mod = getattr(base, '__module__', '')
                    if base_mod.startswith('mineprep.'):
                        def_key = f'{base_mod.removeprefix("mineprep.")}.{base.__name__}.{attr_name}'
                        raise ValueError(f'mineprep.{canonical} 继承自基类，请改用定义类路径: {def_key}') from exc
                    raise ValueError(f'mineprep.{canonical} 不是在 {cls_name} 中直接定义的方法') from exc
            raise AttributeError(f'目标方法不存在: mineprep.{canonical}') from exc
        raw_attr = cls.__dict__[attr_name]
        if attr_name.startswith('_'):
            fn = raw_attr.__func__ if isinstance(raw_attr, (classmethod, staticmethod)) else raw_attr
            if not inspect.isfunction(fn) or fn.__module__ != module.__name__ or fn.__name__ != attr_name:
                raise TypeError(f'仅允许注入定义在目标模块的私有方法: {canonical}')
        if isinstance(raw_attr, staticmethod):
            return cls, attr_name, raw_attr, raw_attr.__func__, 'staticmethod'
        if isinstance(raw_attr, classmethod):
            return cls, attr_name, raw_attr, raw_attr.__func__, 'classmethod'
        if callable(raw_attr) and not inspect.isclass(raw_attr):
            return cls, attr_name, raw_attr, raw_attr, 'method'
        raise TypeError(f'类注入目标必须为方法（不支持属性、嵌套类或常量）: mineprep.{canonical}') from exc

    if not hasattr(module, attr_name):
        raise AttributeError(f'目标不存在: mineprep.{owner_subpath}.{attr_name}')
    obj = getattr(module, attr_name)
    if inspect.isclass(obj):
        raise TypeError(f'不支持直接替换类对象（会破坏 isinstance/继承），请改用类方法路径 module.Class.method: mineprep.{canonical}')
    if not callable(obj):
        raise TypeError(f'目标必须为模块级可调用函数（不支持常量）: mineprep.{canonical}')
    owner_mod_name = getattr(obj, '__module__', '')
    owner_attr = getattr(obj, '__name__', attr_name)
    if attr_name.startswith('_') and (
            not inspect.isfunction(obj) or owner_mod_name != module.__name__ or owner_attr != attr_name):
        raise TypeError(f'仅允许注入定义在目标模块的私有函数: {canonical}')
    if owner_mod_name != module.__name__:
        if owner_mod_name.startswith('mineprep.'):
            owner_mod = importlib.import_module(owner_mod_name)
            if getattr(owner_mod, owner_attr, None) is obj:
                def_key = f'{owner_mod_name.removeprefix("mineprep.")}.{owner_attr}'
                raise ValueError(f'mineprep.{canonical} 是重导出别名，请改用定义路径: {def_key}')
        elif owner_mod_name and owner_mod_name != 'mineprep':
            raise ValueError(
                f'不支持注入外部模块函数（{owner_mod_name}.{owner_attr}），'
                f'仅允许注入 mineprep.* 模块内定义的函数: mineprep.{canonical}'
            )
    return module, attr_name, obj, obj, 'function'


def _wrap_one(hook_fn, next_call, original_fn):
    @functools.wraps(original_fn)
    def wrapper(*args, **kwargs):
        return hook_fn(next_call, *args, **kwargs)
    return wrapper


def _sync_parent_packages(target_module, attr_name: str, original, wrapped):
    """Update any already-cached re-exports in parent packages (e.g. mineprep.model, mineprep)."""
    parts = target_module.__name__.split('.')
    for depth in range(len(parts) - 1, 0, -1):
        pkg = sys.modules.get('.'.join(parts[:depth]))
        if pkg is not None and vars(pkg).get(attr_name) is original:
            setattr(pkg, attr_name, wrapped)


def _clear_injection_modules():
    for name in [n for n in sys.modules if n.startswith(INJECTION_MODULE_PREFIX)]:
        sys.modules.pop(name, None)


def restore_injections():
    """Restore any targets wrapped by this process (for idempotent re-application and tests)."""
    for owner, attr_name, original_raw, wrapped, kind in list(_TARGETS.values()):
        if owner.__dict__.get(attr_name) is wrapped:
            setattr(owner, attr_name, original_raw)
            if kind == 'function':
                _sync_parent_packages(owner, attr_name, wrapped, original_raw)
    _clear_injection_modules()
    _ACTIVE_CHAINS.clear()
    _TARGETS.clear()
    _ACTIVE_MODS.clear()
    _FAILED_MODS.clear()


def apply_injections(*, enabled_mods: set[str] | None = None, mods_dir: Path | None = None) -> dict[str, list[dict]]:
    """Discover, validate per-mod atomically, and install all active mod injections.

    Call right after `import mineprep` (cold startup) or `importlib.reload(mineprep)`
    (full reload), before importing `mineprep` business submodules or mods.
    """
    restore_injections()

    root = MODS_DIR if mods_dir is None else Path(mods_dir)
    candidates = _iter_manifest_injections(root, enabled_mods)
    accepted_by_target: dict[str, list[_HookEntry]] = {}
    resolved_targets: dict[str, tuple[object, str, object, object, str]] = {}

    for mod_name, mod_dir, priority, rel_files in candidates:
        loaded_names: list[str] = []
        mod_entries: list[_HookEntry] = []
        try:
            for idx, rel_path in enumerate(rel_files):
                synth_name, staged = _load_injection_file(mod_name, mod_dir, rel_path, idx)
                loaded_names.append(synth_name)
                for canonical, hook_fn in staged:
                    mod_entries.append(_HookEntry(mod_name, rel_path, canonical, priority, hook_fn))
            # Validate every declared target before committing any hook from this mod.
            mod_resolved: dict[str, tuple[object, str, object, object, str]] = {}
            for entry in mod_entries:
                if entry.target not in resolved_targets and entry.target not in mod_resolved:
                    mod_resolved[entry.target] = _resolve_target_object(entry.target)
        except Exception as exc:
            for synth_name in loaded_names:
                sys.modules.pop(synth_name, None)
            _FAILED_MODS[mod_name] = str(exc)
            _log_error(f'模组 {mod_name} 注入加载失败，已整组回滚: {exc}\n{traceback.format_exc()}')
            continue

        resolved_targets.update(mod_resolved)
        for entry in mod_entries:
            accepted_by_target.setdefault(entry.target, []).append(entry)
        _ACTIVE_MODS.add(mod_name)

    for canonical, entries in accepted_by_target.items():
        owner, attr_name, original_raw, original_fn, kind = resolved_targets[canonical]
        chain = original_fn
        # Build from inner (lowest priority) to outer (highest priority).
        for entry in reversed(entries):
            chain = _wrap_one(entry.func, chain, original_fn)
        if kind == 'staticmethod':
            wrapped = staticmethod(chain)
        elif kind == 'classmethod':
            wrapped = classmethod(chain)
        else:
            wrapped = chain
        setattr(owner, attr_name, wrapped)
        if kind == 'function':
            _sync_parent_packages(owner, attr_name, original_raw, wrapped)
        _TARGETS[canonical] = (owner, attr_name, original_raw, wrapped, kind)
        _ACTIVE_CHAINS[canonical] = entries

    return describe()
