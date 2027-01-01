import json
import inspect
import sys
try:
    import unreal
except ModuleNotFoundError:
    from mineprep.utils import Lazy as unreal
import uuid
import random
import weakref
import mcvars
from pathlib import Path
from mineprep.utils import (construct, uasset, enum, uclass, debug, SafeList,
                      resolve_soft, get_tex_size, get_hotkey_object)
from mineprep.settings import paths, wclass
from mineprep.localization import Internationalization, I18N
from typing import TypeVar, Callable, Any

T = TypeVar('T')
padding_align_fill_clip_tooltip_hidden_subclass = dict

WidgetsCache = {}
widgets = []
mcvars.Props = {}  # PropertyGroup 类 → 实例（_unique_ 热重载复用）


_BUILTIN_PROP_TYPES = {'int': int, 'float': float, 'bool': bool, 'str': str, 'bytes': bytes}


def _strip_type_str(s):
    s = s.strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    return s


def _resolve_ue_type(t, module_name=None):
    """将注解类型解析为可直接传入 unreal.uproperty(...) 的类型对象。"""
    if isinstance(t, str):
        s = _strip_type_str(t)
        if s in _BUILTIN_PROP_TYPES:
            return _BUILTIN_PROP_TYPES[s]
        for prefix, close, ctor in (
            ('list[', ']', unreal.Array),
            ('set[', ']', unreal.Set),
            ('unreal.Array(', ')', unreal.Array),
            ('unreal.Set(', ')', unreal.Set),
        ):
            if s.startswith(prefix) and s.endswith(close):
                return ctor(_resolve_ue_type(s[len(prefix):-1], module_name))
        for prefix, close in (('dict[', ']'), ('unreal.Map(', ')')):
            if s.startswith(prefix) and s.endswith(close):
                key_s, sep, val_s = s[len(prefix):-1].partition(',')
                if sep:
                    return unreal.Map(
                        _resolve_ue_type(key_s, module_name),
                        _resolve_ue_type(val_s, module_name),
                    )
        attr = s[7:] if s.startswith('unreal.') else s
        if hasattr(unreal, attr):
            return getattr(unreal, attr)
        mod = sys.modules.get(module_name) if module_name else None
        if mod is not None and s in mod.__dict__:
            resolved = mod.__dict__[s]
            if not isinstance(resolved, str):
                return _resolve_ue_type(resolved, module_name)
        raise TypeError(f'不支持的属性类型: {t!r}')

    origin = getattr(t, '__origin__', None)
    args = getattr(t, '__args__', None) or ()
    if origin is list:
        return unreal.Array(_resolve_ue_type(args[0], module_name))
    if origin is set:
        return unreal.Set(_resolve_ue_type(args[0], module_name))
    if origin is dict:
        return unreal.Map(
            _resolve_ue_type(args[0], module_name),
            _resolve_ue_type(args[1], module_name),
        )

    if type(t).__name__ in ('Array', 'FixedArray', 'Set', 'Map'):
        return t

    if isinstance(t, type) or (
        getattr(unreal, '__name__', None) != 'Lazy' and isinstance(t, unreal.Field)
    ):
        return t
    raise TypeError(f'不支持的属性类型: {t!r}')


def _is_soft_path_type(t):
    if isinstance(t, str):
        return 'SoftObjectPath' in t or 'SoftClassPath' in t
    if getattr(t, '__name__', None) in ('SoftObjectPath', 'SoftClassPath'):
        return True
    args = getattr(t, '__args__', None) or ()
    return any(_is_soft_path_type(a) for a in args)


def _resolve_actor_type(t):
    actor_cls = getattr(unreal, 'Actor', None)
    if not isinstance(actor_cls, type) or actor_cls.__name__ == 'Lazy':
        return None
    if isinstance(t, str):
        s = _strip_type_str(t)
        t = getattr(unreal, s[7:] if s.startswith('unreal.') else s, None)
    if isinstance(t, type) and issubclass(t, actor_cls):
        return t
    if isinstance(t, unreal.Class) and unreal.MathLibrary.class_is_child_of(t, actor_cls.static_class()):
        return t
    return None


def resolve_prop_object(data):
    """layout.prop 用：UObject / PropertyGroup 实例 → UObject。"""
    if isinstance(data, unreal.Object):
        return data
    # duck typing：热重载后 isinstance(PropertyGroup) 可能因类对象更换而失败
    uobj = getattr(data, 'uobject', None)
    if uobj is None:
        uobj = getattr(data, '_uobj', None)
    if isinstance(uobj, unreal.Object):
        return uobj
    if isinstance(data, type) and (
        data is PropertyGroup
        or getattr(data, '__name__', None) == 'PropertyGroup'
        or any(getattr(b, '__name__', None) == 'PropertyGroup' for b in getattr(data, '__mro__', ()))
    ):
        raise TypeError(
            f'{data.__name__} 需要先实例化，例如: Props = {data.__name__}()'
        )
    raise TypeError(f'不支持的 prop 数据: {data!r}')


def _to_jsonable(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, unreal.Object):
        return value.get_path_name() if value else None
    tname = type(value).__name__
    if isinstance(value, (list, set, tuple)) or tname in ('Array', 'FixedArray', 'Set'):
        return [_to_jsonable(v) for v in value]
    if isinstance(value, dict) or tname == 'Map':
        return [[_to_jsonable(k), _to_jsonable(v)] for k, v in value.items()]
    if hasattr(value, 'export_text'):
        return value.export_text()
    raise TypeError(tname)


def _dict_args(expected_type):
    """dict[K, V] → (K, V)。不是 dict 注解时返回 None。"""
    if getattr(expected_type, '__origin__', None) is not dict:
        return None
    args = getattr(expected_type, '__args__', ()) or ()
    key_type = args[0] if args else None
    value_type = args[1] if len(args) > 1 else None
    return key_type, value_type


def _live_is_map(group, name, hint):
    current = hint
    if current is None and group is not None:
        try:
            current = group._uobj.get_editor_property(name)
        except Exception:
            return False
    return type(current).__name__ == 'Map'


def _from_jsonable(group, name, raw, hint=None, *, expected_type=None, live_map=False):
    if raw is None or isinstance(raw, (bool, int, float)):
        return raw
    # 注解为 str 的键/值保持文本。不能把 /Game/... 交给 load_asset。
    if expected_type is str and isinstance(raw, str):
        return raw
    dict_args = _dict_args(expected_type)
    if dict_args is None and live_map and expected_type is None and _live_is_map(group, name, hint):
        dict_args = (None, None)
    if dict_args is not None and isinstance(raw, list):
        key_type, value_type = dict_args
        restored = {}
        for entry in raw:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValueError(f'{name}: Map entry must be a pair')
            key, value = entry
            restored[_from_jsonable(group, name, key, expected_type=key_type)] = _from_jsonable(
                group, name, value, expected_type=value_type)
        return restored
    if isinstance(raw, list):
        cur = hint if hint is not None else group._uobj.get_editor_property(name)
        out = []
        for i, item in enumerate(raw):
            elem = None
            try:
                elem = cur[i]
            except Exception:
                pass
            out.append(_from_jsonable(group, name, item, elem))
        return out
    if not isinstance(raw, str):
        return raw
    if hint is None:
        try:
            hint = group._uobj.get_editor_property(name)
        except Exception:
            pass
    if name in type(group)._soft_path_names_:
        sp = unreal.SoftObjectPath()
        if raw:
            sp.import_text(raw)
        return sp
    hint_name = type(hint).__name__ if hint is not None else ''
    if hint_name in ('FilePath', 'DirectoryPath'):
        inst = type(hint)()
        if raw and not raw.lstrip().startswith('('):
            prop = 'file_path' if hint_name == 'FilePath' else 'path'
            inst.set_editor_property(prop, raw)
            return inst
        inst.import_text(raw)
        return inst
    if raw.startswith('/') and not isinstance(hint, str):
        obj = unreal.load_asset(raw) or unreal.find_object(None, raw)
        if obj:
            return obj
    if hint is not None and hasattr(hint, 'import_text') and not isinstance(hint, unreal.Object):
        inst = type(hint)()
        inst.import_text(raw)
        return inst
    return raw


def _property_sample(value):
    """将属性值包装为可比较的对象，并返回是否需要拷贝保存快照。"""
    if isinstance(value, (unreal.StructBase, unreal.Text)):
        # 部分 UE 结构体未实现 Python 判等，放入单元素 Array 后可借助底层 FProperty::Identical 比较
        return unreal.Array.cast(type(value), (value,)), False
    if isinstance(value, (unreal.Array, unreal.FixedArray, unreal.Set, unreal.Map)):
        return value, True
    if value is None or isinstance(value, (bool, int, float, str, unreal.Name,
                                           unreal.EnumBase, unreal.Object)):
        return value, False
    raise TypeError(f'unsupported property value: {type(value).__name__}')


class _RootPropertyState:
    """记录 PropertyGroup 各顶层字段的快照，用于在 DetailsView 修改子属性时识别实际发生变化的顶层字段。"""
    def __init__(self, group):
        self.names = tuple(type(group)._schema_[3])
        self.values = {}
        self.dispatching = False
        self.sync(group)

    def sync(self, group, names=None):
        changed, updates = [], {}
        for name in self.names if names is None else names:
            try:
                value, needs_copy = _property_sample(group.uobject.get_editor_property(name))
                if (name not in self.values or type(value) is not type(self.values[name])
                        or value != self.values[name]):
                    changed.append(name)
                    updates[name] = value.copy() if needs_copy else value
            except Exception as exc:
                raise TypeError(f'cannot track property {name}: {exc}') from exc
        # 所有字段均读取成功后再更新快照，避免中途异常导致状态不一致
        self.values.update(updates)
        return changed


def _release_property_state(group_ref):
    group = group_ref()
    if group is not None and not any(binding.root for binding in group._prop_view_bindings):
        object.__setattr__(group, '_prop_change_state', None)


class _PropertyViewBinding:
    def __init__(self, group, user, *, root=False, fixed_name=None):
        self.group, self.user, self.root, self.fixed_name = group, user, root, fixed_name
        if root and getattr(group, '_prop_change_state', None) is None:
            state = _RootPropertyState(group)  # 在创建控件前先校验并初始化属性快照
            object.__setattr__(group, '_prop_change_state', state)
        bindings = getattr(group, '_prop_view_bindings', None)
        if bindings is None:
            bindings = weakref.WeakSet()
            object.__setattr__(group, '_prop_view_bindings', bindings)
        bindings.add(self)
        if root:
            weakref.finalize(self, _release_property_state, weakref.ref(group))

    def __call__(self, name=None):
        group = self.group
        state = getattr(group, '_prop_change_state', None)
        if state is not None and state.dispatching:
            return
        if state is not None:
            state.dispatching = True
        try:
            roots = state.sync(group) if state is not None else ()
            if getattr(group, '_autosave_', False):
                group.save()
            if self.user:
                if self.root:
                    for root in roots:
                        self.user(root)
                else:
                    event_name = self.fixed_name
                    if event_name is None:
                        event_name = str(name) if name else ''
                    self.user(event_name)
        finally:
            if state is not None:
                try:
                    state.sync(group)
                finally:
                    state.dispatching = False


class PropertyGroup:
    """自定义属性集，需要实例化再引用成员变量"""
    _unique_ = False
    _autosave_ = False  # True → 实例化 load 默认 json；setattr / Details 改值时 save
    _softcast_ = True # Actor→SoftObjectPath；取值时解析所有 SoftObjectPath / SoftClassPath

    _soft_props_ = {}
    _soft_path_names_ = frozenset()
    _prop_names_ = frozenset()
    _ue_class_ = None
    _ue_class_name_ = None
    _schema_ = None  # (properties, defaults, metas, ordered)
    _instance_ = None  # _unique_ 单例
    _prop_change_state = None  # 启用 pass_rootname 时按需创建的属性快照
    _prop_view_bindings = None  # 活跃属性视图的弱引用集合，不参与持久化

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._soft_props_ = {}
        cls._ue_class_ = None
        cls._schema_ = None
        cls._instance_ = None
        frame = sys._getframe(1)
        cls._definition_file_ = frame.f_code.co_filename
        cls._localization_cache_ = {}

        # _unique_ 热重载：复用同名类已有的 uclass / 实例
        if cls._unique_:
            for existing_cls, obj in list(mcvars.Props.items()):
                if getattr(existing_cls, '__name__', None) != cls.__name__:
                    continue
                cls._prop_names_ = getattr(existing_cls, '_prop_names_', frozenset())
                cls._soft_path_names_ = getattr(existing_cls, '_soft_path_names_', frozenset())
                cls._soft_props_ = dict(getattr(existing_cls, '_soft_props_', {}))
                cls._ue_class_ = getattr(existing_cls, '_ue_class_', None)
                cls._ue_class_name_ = getattr(existing_cls, '_ue_class_name_', None)
                cls._schema_ = getattr(existing_cls, '_schema_', None)
                if isinstance(obj, PropertyGroup):
                    cls._instance_ = obj
                if cls._softcast_:
                    for name, t in getattr(cls, '__annotations__', {}).items():
                        actor_type = _resolve_actor_type(t)
                        if actor_type is not None:
                            cls._soft_props_[name] = actor_type
                mcvars.Props[cls] = cls._instance_ or obj
                unreal.log(f"{cls.__name__}设置了 _unique_ = True, 直接使用已创建的属性集")
                return

        properties = {}
        defaults = {}
        metas = {}

        def register_soft_actor(name, t, meta=None):
            properties[name] = unreal.SoftObjectPath
            cls._soft_props_[name] = t
            m = meta if meta is not None else {'Category': cls.__name__}
            class_path = t.get_path_name() if isinstance(t, unreal.Class) else t.static_class().get_path_name()
            m.setdefault('AllowedClasses', class_path)
            metas[name] = m

        if hasattr(cls, '__annotations__'):
            for name, t in cls.__annotations__.items():
                if isinstance(t, str):
                    key = _strip_type_str(t)
                    if key.isidentifier():
                        if key in frame.f_locals:
                            t = frame.f_locals[key]
                        elif key in frame.f_globals:
                            t = frame.f_globals[key]
                actor_type = _resolve_actor_type(t) if cls._softcast_ else None
                if actor_type is not None:
                    register_soft_actor(name, actor_type)
                else:
                    properties[name] = t

        for name, val in cls.__dict__.items():
            if name.startswith('_') or callable(val):
                continue
            meta = metas.get(name, {'Category': cls.__name__})
            if isinstance(val, tuple):
                val, extra = val
                meta.update(extra)
            if name not in properties:
                t = type(val)
                actor_type = _resolve_actor_type(t) if cls._softcast_ else None
                if actor_type is not None:
                    register_soft_actor(name, actor_type, meta)
                elif isinstance(val, list) and val:
                    properties[name] = list[type(val[0])]
                    metas[name] = meta
                elif isinstance(val, set) and val:
                    properties[name] = set[type(next(iter(val)))]
                    metas[name] = meta
                elif isinstance(val, dict) and val:
                    k, v = next(iter(val.items()))
                    properties[name] = dict[type(k), type(v)]
                    metas[name] = meta
                elif t.__name__ in ('Array', 'FixedArray', 'Set', 'Map'):
                    properties[name] = val
                    metas[name] = meta
                else:
                    properties[name] = t
                    metas[name] = meta
            else:
                metas[name] = meta
            defaults[name] = val

        ordered = [n for n in getattr(cls, '__annotations__', {}) if n in properties]
        ordered += [n for n in cls.__dict__ if n in properties and n not in ordered]
        ordered += [n for n in properties if n not in ordered]
        for i, name in enumerate(ordered, 1):
            metas.setdefault(name, {'Category': cls.__name__}).setdefault('DisplayPriority', i)

        # 预先分配 GUID 类名，供 localize 在实例化前登记
        guid = uuid.uuid4().hex[:8]
        cls._ue_class_name_ = f'{cls.__name__}_GUID{guid}'
        cls._prop_names_ = frozenset(properties)
        cls._soft_path_names_ = frozenset(
            n for n, t in properties.items()
            if n in cls._soft_props_ or _is_soft_path_type(t)
        )
        cls._schema_ = (properties, defaults, metas, ordered)

        # 去掉类上的默认值属性，避免遮蔽实例 __getattr__/__setattr__
        for name in properties:
            if name in cls.__dict__:
                try:
                    delattr(cls, name)
                except Exception:
                    pass

    @classmethod
    def _ensure_ue_class(cls):
        """首次实例化时注册带 GUID 的 uclass（每 Python 类只注册一次）。"""
        if cls._ue_class_ is not None:
            return cls._ue_class_
        if not cls._schema_:
            raise RuntimeError(f'{cls.__name__} 无属性 schema，无法注册 uclass')

        properties, defaults, metas, ordered = cls._schema_
        ue_class_name = cls._ue_class_name_
        attrs = {}
        for prop_name in ordered:
            meta = metas.get(prop_name, {'Category': cls.__name__})
            if not any(key.lower() == 'displayname' for key in meta):
                meta['DisplayName'] = prop_name
            prop_type = _resolve_ue_type(properties[prop_name], cls.__module__)
            attrs[prop_name] = unreal.uproperty(prop_type, meta=meta)

        if mcvars.DebugMode:
            lines = [f'[注册数据对象] {ue_class_name}']
            for prop_name in ordered:
                lines.append(f'    {prop_name}: {properties[prop_name]!r} meta={metas.get(prop_name)!r}')
            debug('\n'.join(lines))

        cls._ue_class_ = unreal.uclass()(type(ue_class_name, (unreal.Object,), attrs))
        cdo = unreal.get_default_object(cls._ue_class_)
        for prop_name, default_val in defaults.items():
            if default_val is not None:
                cdo.set_editor_property(prop_name, default_val)
        return cls._ue_class_

    def __new__(cls, *args, **kwargs):
        if cls._unique_ and cls._instance_ is not None:
            return cls._instance_
        return super().__new__(cls)

    def __init__(self):
        if getattr(self, '_uobj', None) is not None:
            return
        ue_cls = type(self)._ensure_ue_class()
        object.__setattr__(self, '_uobj', construct(ue_cls))
        if type(self)._unique_:
            type(self)._instance_ = self
            mcvars.Props[type(self)] = self
        if type(self)._autosave_:
            self.load()

    @property
    def uobject(self):
        """底层 UObject，供 DetailsView / 外部 API 使用。"""
        return object.__getattribute__(self, '_uobj')

    def __getattr__(self, name):
        prop_names = type(self)._prop_names_
        if name not in prop_names:
            raise AttributeError(f'{type(self).__name__!r} object has no attribute {name!r}')
        value = self._uobj.get_editor_property(name)
        if type(self)._softcast_ and isinstance(
            value, (unreal.SoftObjectPath, unreal.SoftClassPath)
        ):
            return resolve_soft(value)
        return value

    def __setattr__(self, name, value):
        if name.startswith('_') or name not in type(self)._prop_names_:
            object.__setattr__(self, name, value)
            return
        if name in type(self)._soft_path_names_:
            if isinstance(value, unreal.Object):
                value = unreal.SoftObjectPath(value.get_path_name())
            elif isinstance(value, str):
                value = unreal.SoftObjectPath(value)
        self._uobj.set_editor_property(name, value)
        state = getattr(self, '_prop_change_state', None)
        if state is not None:
            state.sync(self, (name,))
        if type(self)._autosave_:
            self.save()

    def sync_property_changes(self):
        """在原地修改数组/结构体或直接写入 uobject 后，同步属性变更快照（不触发回调）。"""
        state = getattr(self, '_prop_change_state', None)
        if state is not None:
            state.sync(self)

    def _json_path(self, path=''):
        if path:
            return Path(path)
        try:
            py = inspect.getfile(type(self))
        except TypeError:
            return None
        if not py or py.startswith('<'):
            return None
        return Path(py).resolve().parent / '__pycache__' / f'{type(self).__name__}.json'

    def save(self, path=''):
        """把字段写到 JSON。path 为空则用定义类的 .py 旁 __pycache__/{类名}.json；无源文件则跳过。"""
        dest = self._json_path(path)
        if not dest:
            return
        cls_name = type(self).__name__
        data = {}
        for name in type(self)._prop_names_:
            try:
                data[name] = _to_jsonable(self._uobj.get_editor_property(name))
            except Exception as exc:
                debug(f'{cls_name}.{name}: {exc}')
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception as exc:
            debug(f'{cls_name}.save: {exc}')

    def load(self, path=''):
        """从 JSON 读字段。缺文件或单项失败只 debug，不打断。"""
        src = self._json_path(path)
        if not src:
            return
        cls_name = type(self).__name__
        if not src.is_file():
            debug(f'{cls_name}.load: missing {src}')
            return
        try:
            data = json.loads(src.read_text(encoding='utf-8'))
        except Exception as exc:
            debug(f'{cls_name}.load: {exc}')
            return
        names = type(self)._prop_names_
        for name, raw in data.items():
            if name not in names:
                continue
            try:
                expected = type(self).__annotations__.get(name)
                self._uobj.set_editor_property(name, _from_jsonable(
                    self, name, raw, expected_type=expected, live_map=True))
            except Exception as exc:
                debug(f'{cls_name}.{name}: {exc}')

        self.sync_property_changes()

    @classmethod
    def localize(cls, source=None, *args, tooltip=False, **kwargs):
        """收集并绑定属性文本，可在实例化前后调用。

        localize() / localize(I18N) 自动收集显示名和分类。
        localize(i18n) 使用中文源文；实例的 namespace / key 前缀也生效。
        实例的 file 可指定 JSON 路径，优先于类定义文件的自动定位。
        localize('Speed', zh, en, ...) 保留 mcvars.Languages 的旧参数顺序。
        tooltip=False 跳过提示；True 按英文收集，语言代码字符串指定提示源语言。
        同时控制 ToolTip / ShortTooltip；已有 JSON 的源语言及译文仍优先。
        JSON key 默认以类名开头，不含 GUID；分类仍按 UE 全局名称翻译。
        自动模式平时跳过源文差异检查，DebugMode 下仅写普通日志。
        from_data() 实例仅查询内存词典；缺词回退到元数据，不采集。
        内存词典刷新后再次 localize()，更新或恢复属性绑定。
        """
        automatic = source is None or isinstance(source, Internationalization)
        translator = source if isinstance(source, Internationalization) else I18N
        if automatic and (args or kwargs):
            raise TypeError('自动 localize 只接受一个 Internationalization 实例')
        if any(lang.startswith('_') for lang in kwargs):
            raise TypeError('下划线开头的字段是词典元数据，不能作为语言参数')
        tooltip_language = 'en' if tooltip is True else tooltip
        if tooltip is not False and (not isinstance(tooltip_language, str)
                                     or not tooltip_language or tooltip_language.startswith('_')):
            raise TypeError('tooltip 须为 False、True 或非空语言代码字符串')
        prefix = translator._key or cls.__name__
        native = translator._langs[0]
        entries, bindings, native_cultures = {}, {}, {}

        def add(suffix, namespace, key, original, translations=None, physical=None, language=None):
            if not original:
                return
            entry = f'{prefix}.{suffix}'
            supplied = {language or native: original}
            supplied.update({lang: text for lang, text in (translations or {}).items() if text})
            entries[entry] = {lang: text for lang, text in supplied.items() if text}
            bindings[namespace, key] = (entry, original if physical is None else physical)
            if language is not None:
                native_cultures[entry] = language

        metas, ordered = cls._schema_[2:]
        fields = ordered if automatic else [source] if source in cls._prop_names_ else []
        translations = {**dict(zip(mcvars.Languages, args)), **kwargs}
        for name in fields:
            meta = {key.lower(): value for key, value in metas[name].items()}
            key = f'{cls._ue_class_name_}:{name}'
            add(name, 'UObjectDisplayNames', key, meta.get('displayname', name),
                None if automatic else translations)
            if tooltip is not False:
                for metadata, suffix, namespace in (
                    ('tooltip', 'tooltip', 'UObjectToolTips'),
                    ('shorttooltip', 'short_tooltip', 'UObjectShortTooltips'),
                ):
                    add(f'{name}.{suffix}', namespace, key, meta.get(metadata, ''), language=tooltip_language)
            if automatic:
                categories = meta.get('category', cls.__name__).split('|')
                for index, category in enumerate(categories):
                    path = '|'.join(categories[:index + 1])
                    add(f'category.{category}', 'UObjectCategory', path, category, physical=path)
        if not automatic and not fields:
            add(f'category.{source}', 'UObjectCategory', source, source, translations)
        if not entries:
            return

        _, _, records = translator._collect(cls._definition_file_, entries,
                                            native_cultures=native_cultures, check=not automatic)
        current = unreal.InternationalizationLibrary.get_current_language()
        data, changed = [], {}
        for cache_key, (entry, original) in bindings.items():
            namespace, key = cache_key
            record = records[entry]
            snapshot = (original, record.copy())
            if cls._localization_cache_.get(cache_key) == snapshot:
                continue
            native = record.get('_native', 'zh')
            strings = {lang: text for lang, text in record.items()
                       if not lang.startswith('_') and text}
            # 源文哈希必须匹配 UE 元数据；JSON 的原文作为源语言译文保存。
            # minimal patch 在后续切换时使用源语言资源回退；首次注册也补齐当前值。
            culture = unreal.InternationalizationLibrary.get_suitable_culture(list(strings), current, native)
            strings[current] = strings[culture]
            data.append(unreal.PolyglotTextData(
                category=unreal.LocalizedTextSourceCategory.EDITOR,
                native_culture=native, namespace=namespace, key=key,
                native_string=original, localized_strings=strings, is_minimal_patch=True))
            changed[cache_key] = snapshot
        if data:
            translator._register_polyglots(data)
            cls._localization_cache_.update(changed)


def alignment(HVtuple: int | tuple[int, int] =(1,1)):
    """解析 (水平, 垂直) 对齐方式, 0填充, 1靠左/靠上, 2居中, 3靠右/靠下"""
    if isinstance(HVtuple, (int, unreal.EnumBase)):
        HVtuple = (HVtuple, HVtuple)
    h,v = HVtuple
    h = h if isinstance(h, unreal.EnumBase) else enum(unreal.HorizontalAlignment)[h]
    v = v if isinstance(v, unreal.EnumBase) else enum(unreal.VerticalAlignment)[v]
    return (h,v)


def text_slot(align=(0, 1)):
    """TextBlock 槽位水平始终填充；align 的水平 1/2/3 映射为 justification。"""
    if isinstance(align, (int, unreal.EnumBase)):
        align = (align, align)
    justification = {
        2: unreal.TextJustify.CENTER,
        3: unreal.TextJustify.RIGHT,
        unreal.HorizontalAlignment.H_ALIGN_CENTER: unreal.TextJustify.CENTER,
        unreal.HorizontalAlignment.H_ALIGN_RIGHT: unreal.TextJustify.RIGHT,
    }.get(align[0], unreal.TextJustify.LEFT)
    return (0, align[1]), justification


def add_widget(root, widget: T, props: dict=None,
               padding=unreal.Margin(3,1,3,1), align=(0,1), fill=False,
               clip=False, hidden=False, tooltip='', subclass=None) -> T:
    """添加子控件到根控件"""
    if subclass and unreal.MathLibrary.class_is_child_of(uclass(subclass), uclass(widget)):
        widget = subclass
    if not isinstance(widget, unreal.Widget):
        widget = construct(widget, root)
    if props:
        widget.set_editor_properties(props)
    slot = root.add_child(widget)

    if hasattr(slot, 'set_padding') and not isinstance(root, unreal.ScaleBox):
        if isinstance(padding, (int, float)):
            padding = unreal.Margin(padding, padding, padding, padding)
        elif isinstance(padding, (list, tuple)):
            if len(padding) == 2:
                padding = unreal.Margin(padding[0], padding[1], padding[0], padding[1])
            elif len(padding) == 4:
                padding = unreal.Margin(*padding)
            else:
                raise ValueError(f'padding 长度须为 2 或 4，传入了 {len(padding)}')
        slot.set_padding(padding)

    if hasattr(slot, 'set_horizontal_alignment'):
        h,v = alignment(align)
        slot.set_horizontal_alignment(h)
        slot.set_vertical_alignment(v)

        if fill:
            try:
                slot.set_editor_property('Size', unreal.SlateChildSize(float(fill), unreal.SlateSizeRule.FILL))
            except:
                if mcvars.DebugMode:
                    unreal.log(f"【跳过】控件{root.get_name()}.slot不支持设置填充方式")
    elif mcvars.DebugMode:
        unreal.log(f"【跳过】控件{root.get_name()}.slot不支持设置padding和对齐方式")

    if tooltip:
        widget.set_tool_tip_text(tooltip)

    if hidden:
        widget.set_visibility(enum(unreal.SlateVisibility)[int(hidden)])

    widget.set_clipping(clip if isinstance(clip, unreal.WidgetClipping) else enum(unreal.WidgetClipping)[int(clip)])
    widgets.append(widget)
    return widget


def make_combo_text(item, texts=None, outer=None):
    """ComboBoxKey 默认条目：TextBlock。layout.combo 绑定前会传入 outer 与 FText 表。"""
    block = construct(unreal.TextBlock, outer)
    key = str(item)
    label = (texts or {}).get(key)
    if label is None:
        label = item if isinstance(item, unreal.Text) else unreal.Text(key)
    elif not isinstance(label, unreal.Text):
        label = unreal.Text(str(label))
    block.set_text(label)
    block.set_font(unreal.SlateFontInfo(
        font_object=uasset('/Engine/EditorResources/DefaultEditorFont.DefaultEditorFont'),
        size=10))
    block.set_clipping(unreal.WidgetClipping.CLIP_TO_BOUNDS)
    return block


def _button_colors(bg):
    """Single linear RGB(A) color or explicit normal, hovered and pressed colors."""
    def color(value):
        if isinstance(value, unreal.LinearColor):
            return value
        return unreal.LinearColor(*value, 1.0) if len(value) == 3 else unreal.LinearColor(*value)

    if bg is None:
        return (unreal.LinearColor(0.039546, 0.039546, 0.039546, 0.8),
                unreal.LinearColor(0.095307, 0.095307, 0.095307, 1),
                unreal.LinearColor(0.028426, 0.028426, 0.028426, 1))
    if not isinstance(bg, unreal.LinearColor) and len(bg) == 3 and isinstance(
            bg[0], (tuple, list, unreal.LinearColor)):
        return tuple(map(color, bg))
    base = color(bg)
    r, g, b, a = base.r, base.g, base.b, base.a
    return (base, unreal.LinearColor(r * .9 + .1, g * .9 + .1, b * .9 + .1, a),
            unreal.LinearColor(r * .7, g * .7, b * .7, a))


class Layout():
    """ 控件包装器, 可使用 layout.text(), layout.row() 等方法添加子控件  
    参数中的**kwargs可传入以下通用参数

    padding = unreal.Margin(3,1,3,1)
        可简写为 (左, 上, 右, 下)、(水平, 垂直) 或单个数字
    align = (0,0)
        (水平, 垂直) 对齐方式, 0填充, 1靠左/靠上, 2居中, 3靠右/靠下
    fill = False
        是否撑满整个区域, 传入小数表示比例
    clip = False
        是否裁剪超出部分
    tooltip = ''
        鼠标悬停提示文本
    hidden = False
        是否隐藏控件, 输入整数转化为SlateVisibility枚举
    """
    target = None
    _public_ = False

    first: 'Layout' = None
    second: 'Layout' = None

    def __str__(self):
        return f"{self.target.get_name() if self.target else 'None'}"

    def __repr__(self):
        return f"<{self.target.get_name() if self.target else 'None'}>"

    def __init__(self, target=None, root: unreal.Name='Root', public=False):
        subsystem = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
        if isinstance(target, unreal.Object):
            self.target = target
        elif isinstance(target, int):
            widget = subsystem.spawn_and_register_tab_with_id(uasset(wclass.mod_panel), str(target))
            self.target = widget.find_child_widget_by_name(root)
            unreal.log(f"已生成自定义控件面板, TabID: {target}")
        elif isinstance(target, str):
            tab_id = str(random.randint(0, 999999999))
            widget = subsystem.spawn_and_register_tab_with_id(uasset(target), tab_id)
            self.target = widget.find_child_widget_by_name(root)
            unreal.log(f"已生成自定义控件面板{target}, TabID: {tab_id}")
        else:
            tab_id = str(random.randint(0, 999999999))
            widget = subsystem.spawn_and_register_tab_with_id(uasset(wclass.mod_panel), tab_id)
            self.target = widget.find_child_widget_by_name(root)
            unreal.log(f"已生成自定义控件面板, TabID: {tab_id}")

        if self.target:
            if public or mcvars.DebugMode:
                self._public_ = True
                debug(f"已缓存 mineprep.panel('{self.path}')")
                WidgetsCache[self.path] = self.target

            if mcvars.PythonTooltips and not str(self.target.get_editor_property('ToolTipText')):
                self.target.set_tool_tip_text(f"mineprep.panel('{self.path}')")


    #调用不存在的属性或函数时, 自动转发到target
    def __getattr__(self, name):
        return getattr(self.target, name)

    @property
    def parent(self):
        """获取父控件"""
        return self.target.get_parent()

    @property
    def outer(self):
        """获取整个控件窗口"""
        return unreal.UserWidgetFunctionLibrary.get_outer_user_widget(self.target)

    @property
    def children(self):
        """获取直属子控件数组"""
        try:
            return SafeList(Layout(child) for child in self.target.get_all_children())
        except:
            return SafeList()

    @property
    def hierarchy(self):
        """获取从根到自身的父级控件链（原始 UObject，避免再包 Layout 造成递归）"""
        array = []
        current = self.target
        while current:
            array.append(current)
            current = current.get_parent()
        return array[::-1]

    @property
    def path(self):
        """获取控件在层级中的路径"""
        parts = [widget.get_name() for widget in self.hierarchy]
        outer_name = self.outer.get_name()
        return outer_name + '.' + '.'.join(parts)

    def get(self, prop: str):
        """获取当前控件的编辑器属性"""
        return self.target.get_editor_property(prop)

    def set(self, prop: str, value):
        """设置当前控件的编辑器属性"""
        self.target.set_editor_property(prop, value)

    def hide(self, state: int | bool | unreal.SlateVisibility = True):
        """设置可视性, 隐藏控件"""
        if isinstance(state, unreal.SlateVisibility):
            self.target.set_visibility(state)
        else:
            self.target.set_visibility(enum(unreal.SlateVisibility)[int(state)])

    def get_local_size(self) -> unreal.Vector2D:
        """获取控件的本地尺寸"""
        return get_hotkey_object().call_method('GetLocalSize', (self.target,))

    def local_to_absolute(self, coord: unreal.Vector2D) -> unreal.Vector2D:
        """将本地坐标转换为绝对屏幕坐标"""
        return get_hotkey_object().call_method('LocalToAbsolute', (self.target, coord))

    def absolute_to_local(self, coord: unreal.Vector2D) -> unreal.Vector2D:
        """将绝对屏幕坐标转换为本地坐标"""
        return get_hotkey_object().call_method('AbsoluteToLocal', (self.target, coord))

    def get_mouse_local(self) -> unreal.Vector2D:
        """获取鼠标在控件本地坐标系中的位置"""
        position = unreal.WidgetLayoutLibrary.get_mouse_position_on_platform()
        return self.absolute_to_local(position)

    def get_mouse_uv(self) -> unreal.Vector2D:
        """获取鼠标在控件本地坐标系中的归一化坐标, 0~1表示鼠标在控件内"""
        local = self.get_mouse_local()
        size = self.get_local_size()
        return local / size if size.x and size.y else unreal.Vector2D(0, 0)

    def is_under_location(self, absolute_coord: unreal.Vector2D) -> bool:
        """检查绝对坐标是否在控件内部"""
        return get_hotkey_object().call_method('IsUnderLocation', (self.target, absolute_coord))


    ################################################################################


    def prop(self, data: unreal.Object | PropertyGroup, property: str=None, text: str=None,
             categories: list[str]=None, properties: list[str]=None, searching=False,
             on_property_changed: Callable[[str], Any]=None,
             pass_rootname: bool=False,
             **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加属性视图；指定 property 为单属性，否则为完整细节面板。
        data 可为 UObject 或已实例化的 PropertyGroup。
        完整细节面板可指定 categories / properties / searching。
        pass_rootname=True 时，PropertyGroup 完整视图按值变化回传顶层字段名。
        """
        if not isinstance(pass_rootname, bool):
            raise TypeError('pass_rootname must be bool')
        obj = resolve_prop_object(data)
        is_group = any(base.__name__ == 'PropertyGroup' for base in type(data).__mro__)
        if pass_rootname and not property and not is_group:
            raise TypeError('pass_rootname requires a PropertyGroup for a full DetailsView')
        binding = None
        if is_group:
            binding = _PropertyViewBinding(data, on_property_changed,
                root=bool(pass_rootname and not property and on_property_changed),
                fixed_name=str(property) if pass_rootname and property else None)
        if property:
            viewer = add_widget(self.target, unreal.SinglePropertyView, **kwargs)
            viewer.set_object(obj)
            viewer.set_property_name(property)
            if text:
                viewer.set_name_override(text)
        else:
            viewer = add_widget(self.target, unreal.DetailsView, **kwargs)
            if categories:
                viewer.set_editor_property('categories_to_show', categories)
            if properties:
                viewer.set_editor_property('properties_to_show', properties)
            if searching:
                viewer.set_editor_property('allow_filtering', True)
            viewer.set_object(obj)

        if binding is not None:
            # 即使当前视图未开启 pass_rootname，修改后也需同步同一 PropertyGroup 的属性快照
            viewer.on_property_changed.add_callable(binding)
        elif on_property_changed or getattr(data, '_autosave_', False):
            pg, user = data, on_property_changed
            viewer.on_property_changed.add_callable(
                lambda n=None: (
                    pg.save() if getattr(pg, '_autosave_', False) else None,
                    user(str(property) if pass_rootname and property else str(n) if n else '') if user else None,
                )
            )
        return Layout(viewer, public=self._public_)


    def text(self, text='', size=14, wrap=False, color=unreal.LinearColor(1, 1, 1, 1),
             **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加文本。水平方向的align会传入文字的justification；文本框则在水平方向上撑满，适合wrap换行"""
        align, justify = text_slot(kwargs.pop('align', (0, 1)))
        text_block = add_widget(self.target, unreal.TextBlock, align=align, **kwargs)
        text_block.set_text(text)
        text_block.set_color_and_opacity(unreal.SlateColor(color))
        text_block.set_font(unreal.SlateFontInfo(
            font_object=uasset("/Engine/EditorResources/DefaultEditorFont.DefaultEditorFont"),
            size=size))
        text_block.set_editor_property('justification', justify)
        if wrap:
            text_block.set_auto_wrap_text(True)
            if type(wrap) in (int, float):
                text_block.set_editor_property('wrap_text_at', wrap)
        return Layout(text_block, public=self._public_)


    def title(self, text='', size=14, color=unreal.LinearColor(1, 1, 1, 1), align=(2, 1),
              **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加标题（默认居中的文本）"""
        return self.text(text, size, color=color, align=align, **kwargs)


    def viewport(self, mesh=None, *, size=360, animation=None, orbit=True, lighting=False,
                 background=(0.025, 0.035, 0.055), **kwargs):
        """Create an isolated preview world. The returned handle owns its actors."""
        from .media_widgets import Viewport
        return Viewport(self, mesh, size, animation, orbit, lighting, background, kwargs)

    def video(self, source=None, *, size=480, autoplay=True, loop=True, controls=True, **kwargs):
        """静音播放本地文件、视频/流直链 URL（http(s)/rtsp/mms/file）或 MediaSource 资产/路径。关闭面板前调用 close()。"""
        from .media_widgets import Video
        return Video(self, source, size, autoplay, loop, controls, kwargs)

    def image(self, image=None, color=unreal.LinearColor(1, 1, 1, 1), size=unreal.Vector2D(64, 64),
              padding=(1,1), **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加图片控件。不传入image为空白；标量 size 在有贴图时按比例，无贴图时为正方形。"""
        image_widget = add_widget(self.target, unreal.Image, padding=padding, **kwargs)
        tex = uasset(image) if image is not None else None
        if tex:
            image_widget.set_brush_resource_object(tex)
        image_widget.set_color_and_opacity(color)
        if isinstance(size, (int, float)):
            if tex:
                w, h = get_tex_size(tex)
                ratio = w / h if h else 1
                size = unreal.Vector2D(size, size / ratio) if ratio >= 1 else unreal.Vector2D(size * ratio, size)
            else:
                size = unreal.Vector2D(size, size)
        image_widget.set_desired_size_override(size)
        return Layout(image_widget, public=self._public_)


    def label(self, text='', size=14, color=unreal.LinearColor(1, 1, 1, 1),
              icon=None, icon_padding=unreal.Margin(0,0,4,0),
              **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加标签（可带图片的文本，icon为纹理资产路径），返回水平框。first 为文本，second 为图标。"""
        label_row = self.row(**kwargs)
        icon_widget = None
        if icon:
            w,h = get_tex_size(uasset(icon))
            ratio = w/h if h else 1
            #高度限定为1.4*size，宽度按比例缩放
            if ratio >= 1:
                icon_size = unreal.Vector2D(1.4*size, 1.4*size/ratio)
            else:
                icon_size = unreal.Vector2D(1.4*size*ratio, 1.4*size)
            icon_widget = label_row.image(icon, size=icon_size, padding=icon_padding, align=(1,2))
        label_text = label_row.text(text, size=size, color=color, padding=0)
        label_row.first = label_text
        label_row.second = icon_widget
        return label_row


    def scalebox(self, scale: float=None, padding=0,
                 **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加缩放容器，可指定scale为固定缩放比例。若要动态调整scale，需设置默认值"""
        scalebox = add_widget(self.target, unreal.ScaleBox, padding=padding, **kwargs)
        if scale is not None:
            scalebox.set_editor_property('Stretch', unreal.Stretch.USER_SPECIFIED)
            scalebox.set_editor_property('UserSpecifiedScale', float(scale))
        return Layout(scalebox, public=self._public_)


    def sizebox(self, width=None, height=None,
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """固定宽高的容器；省略的边不覆盖，之后仍可 set_width_override / set_height_override"""
        box = add_widget(self.target, unreal.SizeBox, **kwargs)
        if width is not None:
            box.set_width_override(float(width))
        if height is not None:
            box.set_height_override(float(height))
        return Layout(box, public=self._public_)


    def button(self, text='', size=14, text_color=(1,1,1,1), text_padding=None,
               text_scaling=False, on_clicked: Callable[[], Any]=None,
               on_hovered: Callable[[], Any]=None, on_unhovered: Callable[[], Any]=None,
               subclass: unreal.Button=unreal.EditorUtilityButton,
               *, bg=None, compact=False,
               **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加按钮，可绑定 on_clicked / on_hovered / on_unhovered 回调。
        传入text时，自动用clip防止长文本溢出，button.first表示内部文本控件；
        text_scaling=True时，进一步为Text包裹ScaleBox，自动缩小长文本，button.second表示内部缩放框。
        bg 可传单色或常态、悬停、按下三种颜色。compact 适合符号按钮。
        """
        if text_scaling:
            kwargs.setdefault('clip', True)
        button = add_widget(self.target, unreal.Button, subclass=subclass, **kwargs)
        style = button.get_editor_property('widget_style')
        for brush, tint in zip((style.normal, style.hovered, style.pressed), _button_colors(bg)):
            brush.tint_color.specified_color = tint
            brush.outline_settings.corner_radii = unreal.Vector4(0, 0, 0, 0)
        if compact:
            zero = unreal.Margin(0, 0, 0, 0)
            style.normal_padding = style.pressed_padding = zero
            for brush in (style.normal, style.hovered, style.pressed, style.disabled):
                brush.margin = zero
        button.set_style(style)

        if on_clicked:
            button.on_clicked.add_callable(on_clicked)
        if on_hovered:
            button.on_hovered.add_callable(on_hovered)
        if on_unhovered:
            button.on_unhovered.add_callable(on_unhovered)
        button_widget = Layout(button, public=self._public_)

        if text:
            if text_padding is None:
                text_padding = 0 if compact else 2
            if text_scaling:
                scale_box = button_widget.scalebox(
                    align=(0, 2),
                    props={
                        'stretch': unreal.Stretch.SCALE_TO_FIT,
                        'stretch_direction': unreal.StretchDirection.DOWN_ONLY,
                    },
                )
                label_widget = scale_box.text(text, size=size, align=2,
                                              color=text_color, padding=text_padding)
                button_widget.second = scale_box
            else:
                label_widget = button_widget.text(text, size=size, align=2,
                                                  color=text_color, padding=text_padding, clip=True)
            if compact and not text_scaling:
                label_widget.target.slot.set_horizontal_alignment(unreal.HorizontalAlignment.H_ALIGN_CENTER)
            button_widget.first = label_widget
        return button_widget


    def operator(self, text='', size=14, on_clicked: Callable[[], Any]=None,
                 **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        return self.button(text, size, on_clicked=on_clicked, **kwargs)


    def checkbox(self, text='', size=14,
                 on_check_state_changed: Callable[[bool], Any]=None,
                 subclass: unreal.CheckBox=unreal.EditorUtilityCheckBox,
                 **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加复选框，可绑定 on_check_state_changed 回调。first 为内部文本。"""
        checkbox = add_widget(self.target, unreal.CheckBox, subclass=subclass, **kwargs)
        style = checkbox.get_editor_property('widget_style')
        style.padding = unreal.Margin(4, 0, 0, 0)
        checkbox.set_editor_property('widget_style', style)

        checkbox_text = construct(unreal.TextBlock, self.target)
        checkbox_text.set_text(text)
        checkbox_text.set_font(unreal.SlateFontInfo(
            font_object=uasset("/Engine/EditorResources/DefaultEditorFont.DefaultEditorFont"),
            size=size))
        checkbox.set_content(checkbox_text)

        if on_check_state_changed:
            checkbox.on_check_state_changed.add_callable(on_check_state_changed)
        node = Layout(checkbox, public=self._public_)
        node.first = Layout(checkbox_text, public=self._public_)
        return node


    def spinbox(self, value=0.0, min: float=None, max: float=None, uimin: float=None, uimax: float=None,
                step: float=0, digits=2, size=10, width: float=None,
                on_value_changed: Callable[[float], Any]=None,
                on_value_committed: Callable[[float, unreal.TextCommit], Any]=None,
                subclass: unreal.SpinBox=unreal.EditorUtilitySpinBox,
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加数字滑块，可绑定 on_value_changed / on_value_committed 回调"""
        box = add_widget(self.target, unreal.SpinBox, subclass=subclass, **kwargs)
        box.set_editor_property('font', unreal.SlateFontInfo(
            font_object=uasset("/Engine/EditorResources/DefaultEditorFont.DefaultEditorFont"),
            size=size))
        if width is not None:
            box.set_editor_property('min_desired_width', float(width))
        if min is not None:
            box.set_min_value(float(min))
        if max is not None:
            box.set_max_value(float(max))
        if uimin is not None:
            box.set_min_slider_value(float(uimin))
        if uimax is not None:
            box.set_max_slider_value(float(uimax))
        box.set_editor_property('min_fractional_digits', digits)
        box.set_editor_property('max_fractional_digits', digits)
        box.set_editor_property('delta', float(step))
        box.set_editor_property('justification', unreal.TextJustify.CENTER)
        box.set_value(float(value))
        if on_value_changed:
            box.on_value_changed.add_callable(on_value_changed)
        if on_value_committed:
            box.on_value_committed.add_callable(on_value_committed)
        return Layout(box, public=self._public_)


    def slider(self, value=0.0, min: float=0.0, max: float=1.0, step: float=0.0,
               on_value_changed: Callable[[float], Any]=None,
               on_mouse_capture_begin: Callable[[], Any]=None,
               on_mouse_capture_end: Callable[[], Any]=None,
               subclass: unreal.Slider=unreal.EditorUtilitySlider,
               **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加滑动条，默认 EditorUtilitySlider，可绑定值变化与鼠标抓放回调"""
        widget = add_widget(self.target, unreal.Slider, subclass=subclass, **kwargs)
        widget.set_min_value(float(min))
        widget.set_max_value(float(max))
        if step:
            widget.set_step_size(float(step))
            widget.set_editor_property('mouse_uses_step', True)
        widget.set_value(float(value))
        if on_value_changed:
            widget.on_value_changed.add_callable(on_value_changed)
        if on_mouse_capture_begin:
            widget.on_mouse_capture_begin.add_callable(on_mouse_capture_begin)
        if on_mouse_capture_end:
            widget.on_mouse_capture_end.add_callable(on_mouse_capture_end)
        return Layout(widget, public=self._public_)


    def textbox(self, text='', hint='',
                on_text_changed: Callable[[str], Any]=None,
                on_text_committed: Callable[[str, unreal.TextCommit], Any]=None,
                subclass: unreal.MultiLineEditableTextBox=unreal.EditorUtilityMultiLineEditableTextBox,
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加文本框，可绑定 on_text_changed / on_text_committed 回调"""
        box = add_widget(self.target, unreal.MultiLineEditableTextBox, subclass=subclass, **kwargs)
        if text:
            box.set_text(text)
        if hint:
            box.set_hint_text(hint)
        if on_text_changed:
            box.on_text_changed.add_callable(on_text_changed)
        if on_text_committed:
            box.on_text_committed.add_callable(on_text_committed)
        return Layout(box, public=self._public_)



    def combo(self, options: list|dict=(), selected: str=None,
              on_generate_content_widget=make_combo_text,
              on_generate_item_widget=make_combo_text,
              on_selection_changed: Callable[[str, Any], Any]=None,
              on_opening: Callable[[], Any]=None,
              subclass: unreal.ComboBoxKey=unreal.EditorUtilityComboBoxKey,
              **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """列表或 {key: text}。返回节点支持 get_selected、select、set_options。"""
        keys, texts, names, decoded = [], {}, {}, {}
        updating = False

        # Slate borrows brushes from generated UWidgets. Keep them alive while displayed.
        content, items = {}, {}
        previous_rows = ()

        def bind_generate(fn, pinned):
            def generate(item):
                key = decoded.get(str(item).casefold())
                if key is None:
                    widget = make_combo_text('', outer=box)
                elif fn is make_combo_text:
                    widget = make_combo_text(key, texts=texts, outer=box)
                else:
                    widget = fn(key)
                    if isinstance(widget, Layout):
                        widget = widget.target
                pinned[None if pinned is content else key] = widget
                return widget
            return generate

        widget_class = (subclass if subclass and unreal.MathLibrary.class_is_child_of(
            uclass(subclass), uclass(unreal.ComboBoxKey)) else unreal.ComboBoxKey)
        box = construct(widget_class, self.target)

        # 隐藏右侧黑色下拉箭头，避免遮挡文本
        style = box.get_editor_property('widget_style')
        button_style = style.combo_button_style
        arrow = button_style.down_arrow_image
        image_size = unreal.DeprecateSlateVector2D()
        arrow.image_size = image_size
        button_style.down_arrow_image = arrow
        button_style.down_arrow_padding = unreal.Margin(0, 0, 0, 0)
        style.combo_button_style = button_style
        box.set_editor_property('widget_style', style)
        node = Layout(box, public=self._public_)
        for delegate, fn, pins in (
            ('on_generate_content_widget', on_generate_content_widget, content),
            ('on_generate_item_widget', on_generate_item_widget, items),
        ):
            box.get_editor_property(delegate).bind_callable(bind_generate(fn, pins))

        def get_selected():
            return decoded.get(str(box.get_selected_option()).casefold())

        def resolve(pick):
            if isinstance(pick, int) and keys:
                return keys[max(0, min(pick, len(keys) - 1))]
            return str(pick) if pick is not None else None

        def update(key, previous, notify, *, rebuild=False):
            nonlocal updating
            updating = True
            try:
                if rebuild:
                    box.clear_options()
                    for name in names.values():
                        box.add_option(name)
                # ClearSelection alone leaves SelectedOption stale before Slate construction.
                box.set_selected_option(names[key] if key is not None else unreal.Name(''))
            finally:
                updating = False
            if notify and on_selection_changed and key != previous:
                on_selection_changed(key, unreal.SelectInfo.DIRECT)
            return node

        def select(selected, *, notify=True):
            """按键或索引选择，None 清空；notify=False 静默同步。"""
            key = resolve(selected)
            if key is not None and key not in names:
                raise LookupError(f'Unknown combo key: {key!r}')
            return update(key, get_selected(), notify)

        def populate(options, selected, notify, *, initial=False):
            nonlocal keys, texts, names, decoded, previous_rows
            previous = get_selected()
            pairs = options.items() if isinstance(options, dict) else ((v, v) for v in options or ())
            labels = {str(k): v if isinstance(v, unreal.Text) else unreal.Text(str(v)) for k, v in pairs}
            native, lookup = {}, {}
            for key in labels:
                # FName reserves None and compares case-insensitively. Escape only ambiguous keys.
                folded = key.casefold()
                raw = key
                if not key or folded == 'none' or folded.startswith('__mp_combo_') or folded in lookup:
                    raw = f'__mp_combo_{len(native)}'
                native[key] = unreal.Name(raw)
                lookup[raw.casefold()] = key
            keys, texts, names, decoded = list(labels), labels, native, lookup
            key = previous if selected is None else resolve(selected)
            if key not in names:
                key = keys[0] if keys and not initial else None
            # A popup may still own the old Slate rows until the next refresh.
            previous_rows = tuple(items.values())
            items.clear()
            return update(key, previous, notify, rebuild=True)

        def set_options(options, selected=None, *, notify=True):
            """原位更新。省略选择时保留旧键，失效时选首项，空列表取消选择。"""
            return populate(options, selected, notify)

        node.set_options = set_options
        node.select = select
        node.get_selected = get_selected
        populate(options, selected, False, initial=True)
        add_widget(self.target, box, **kwargs)
        if on_selection_changed:
            def on_sel(name, reason):
                if not updating:
                    on_selection_changed(decoded.get(str(name).casefold()), reason)
            box.on_selection_changed.add_callable(on_sel)
        if on_opening:
            box.on_opening.add_callable(on_opening)
            node._combo_on_open = on_opening
        return node


    def row(self, **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加水平布局容器"""
        return Layout(add_widget(self.target, unreal.HorizontalBox, **kwargs), public=self._public_)


    def column(self, **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加垂直布局容器"""
        return Layout(add_widget(self.target, unreal.VerticalBox, **kwargs), public=self._public_)


    def col(self, **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加垂直布局容器"""
        return self.column(**kwargs)


    def splitter(self, ratio=0.5, vertical=False,
                 limits=(0.1, 0.9), handle_size=8.0, line_margin=3.0,
                 color=unreal.LinearColor(0.1, 0.1, 0.1, 0.8),
                 on_changed=None, **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """可拖动的两栏：将子控件加到 splitter.first / splitter.second 上。

        vertical=False 为左右分栏，True 为上下分栏；first 在左或上。  
        ratio 为 first 占两侧可用空间的比例，limits 限制比例范围。  
        handle_size 为拖动热区宽度，line_margin 为细线两端留白（Slate 单位）。  
        color 为细线颜色，默认灰色（LinearColor）。  
        返回容器还提供 divider、get_ratio()、set_ratio(value)、solo(mode)。  
        solo(1) 只显示 first，solo(2) 只显示 second；  
        solo(0) 或其他值恢复双栏和分割条，不改变比例。  
        不要直接向返回容器添加子控件，否则会形成额外栏位。  
        on_changed(ratio) 接收比例变化；回调内不要调用 set_ratio()。
        """
        import math

        low, high = map(float, limits)
        ratio, handle_size, line_margin = float(ratio), float(handle_size), float(line_margin)
        if not all(math.isfinite(v) for v in (low, high, ratio, handle_size, line_margin)):
            raise ValueError('分割栏参数必须为有限数值')
        if not 0 < low < high < 1 or handle_size <= 0:
            raise ValueError('要求 0 < limits[0] < limits[1] < 1 且 handle_size > 0')
        if line_margin < 0:
            raise ValueError('line_margin 不能为负数')

        horizontal = not vertical
        kwargs.setdefault('align', (0, 0))
        body = self.row(**kwargs) if horizontal else self.col(**kwargs)
        state = {'ratio': max(low, min(ratio, high)), 'drag': False, 'offset': 0.0, 'solo': 0}
        first = body.col(fill=state['ratio'], padding=0, align=(0, 0), clip=True)
        gap = body.sizebox(width=handle_size if horizontal else None,
                           height=None if horizontal else handle_size,
                           padding=0, align=(0, 0))
        second = body.col(fill=1-state['ratio'], padding=0, align=(0, 0), clip=True)

        def axis(vector):
            return vector.x if horizontal else vector.y

        def set_ratio(value):
            value = float(value)
            if not math.isfinite(value):
                raise ValueError('ratio 必须为有限数值')
            value = max(low, min(value, high))
            if abs(value-state['ratio']) < 1e-6:
                return state['ratio']
            state['ratio'] = value
            first.target.slot.set_size(unreal.SlateChildSize(value, unreal.SlateSizeRule.FILL))
            second.target.slot.set_size(unreal.SlateChildSize(1-value, unreal.SlateSizeRule.FILL))
            if on_changed is not None:
                on_changed(value)
            return value

        def down(w):
            if state['solo']:
                return False
            state['drag'] = True
            state['offset'] = axis(w.get_mouse_local())-handle_size/2
            return unreal.WidgetLibrary.capture_mouse(unreal.WidgetLibrary.handled(), w.target)

        def move(w):
            if not state['drag']:
                return False
            if not w.target.has_mouse_capture():
                state['drag'] = False
                return False
            available = axis(body.get_local_size())-handle_size
            if available <= 0:
                return False
            position = axis(body.get_mouse_local())
            set_ratio((position-handle_size/2-state['offset'])/available)
            return True

        def up(w):
            if not state['drag'] and not w.target.has_mouse_capture():
                return False
            state['drag'] = False
            return unreal.WidgetLibrary.release_mouse_capture(unreal.WidgetLibrary.handled())

        handle = gap.border(color=unreal.LinearColor(0, 0, 0, 0),
                            padding=0, align=(0, 0), on_mouse_button_down=down,
                            on_mouse_move=move, on_mouse_button_up=up)
        handle.set_cursor(unreal.MouseCursor.RESIZE_LEFT_RIGHT if horizontal
                          else unreal.MouseCursor.RESIZE_UP_DOWN)
        line_box = handle.sizebox(width=1 if horizontal else None,
                                 height=None if horizontal else 1,
                                 padding=(0, line_margin) if horizontal else (line_margin, 0),
                                 align=(2, 0) if horizontal else (0, 2))
        line = line_box.border(color=color, padding=0, align=(0, 0))
        for node in (line_box, line):
            node.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)

        def solo(mode=0):
            """1 显示 first，2 显示 second，其他值恢复双栏。"""
            mode = mode if mode in (1, 2) else 0
            state['solo'] = mode
            state['drag'] = False
            state['offset'] = 0.0
            first.hide(mode == 2)
            second.hide(mode == 1)
            gap.hide(mode != 0)
            return body

        body.first, body.second, body.divider = first, second, handle
        body.get_ratio = lambda: state['ratio']
        body.set_ratio = set_ratio
        body.solo = solo
        return body


    def spacer(self, size=unreal.Vector2D(1, 1),
               **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加空白占位"""
        spacer = add_widget(self.target, unreal.Spacer, **kwargs)
        size = (size, size) if isinstance(size, (int, float)) else size
        spacer.set_size(size)
        return Layout(spacer, public=self._public_)


    def overlay(self, padding=0, align=(0, 0), fill=True,
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加叠加布局容器"""
        return Layout(add_widget(self.target, unreal.Overlay, padding=padding, align=align, fill=fill, **kwargs), public=self._public_)


    def switcher(self, animated=False,
                 **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加页面切换器；animated=True 使用动画切换"""
        switcher_type = unreal.CommonAnimatedSwitcher if animated else unreal.WidgetSwitcher
        return Layout(add_widget(self.target, switcher_type, **kwargs), public=self._public_)


    def wrapbox(self, inner_padding=(0, 0),
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """自动换行容器；inner_padding 为格子间距（标量或 (x, y)）"""
        wrap = add_widget(self.target, unreal.WrapBox, **kwargs)
        if isinstance(inner_padding, (int, float)):
            inner_padding = (inner_padding, inner_padding)
        wrap.set_editor_property('inner_slot_padding', inner_padding)
        return Layout(wrap, public=self._public_)


    def scrollbox(self, smooth_scroll=False, horizontal=False,
                  subclass: unreal.ScrollBox=unreal.EditorUtilityScrollBox,
                  *, wheel=None,
                  **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """滚动容器。wheel 可传 auto、always、never 或 ConsumeMouseWheel 枚举。"""
        if isinstance(wheel, str):
            modes = {'auto': unreal.ConsumeMouseWheel.WHEN_SCROLLING_POSSIBLE,
                     'always': unreal.ConsumeMouseWheel.ALWAYS,
                     'never': unreal.ConsumeMouseWheel.NEVER}
            if wheel not in modes:
                raise ValueError("wheel must be 'auto', 'always' or 'never'")
            wheel = modes[wheel]
        scrollbox = add_widget(self.target, unreal.ScrollBox, subclass=subclass, **kwargs)
        if wheel is not None:
            scrollbox.set_consume_mouse_wheel(wheel)
        if smooth_scroll:
            scrollbox.set_animate_wheel_scrolling(True)
            scrollbox.set_scroll_animation_interpolation_speed(float(smooth_scroll))
        if horizontal:
            scrollbox.set_orientation(unreal.Orientation.ORIENT_HORIZONTAL)
        return Layout(scrollbox, public=self._public_)


    def border(self, color=unreal.LinearColor(0,0,0,0), padding=0,
               on_mouse_button_down: Callable[['Layout'], Any | unreal.EventReply]=None,
               on_mouse_button_up: Callable[['Layout'], Any | unreal.EventReply]=None,
               on_mouse_double_click: Callable[['Layout'], Any | unreal.EventReply]=None,
               on_mouse_move: Callable[['Layout'], Any | unreal.EventReply]=None,
               **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加边框容器，可绑定鼠标事件回调。
        回调参数本来是Geometry和PointerEvent，但它们传入python会变成空包 无法使用，
        因此把参数暂时设为控件自身的Layout包装器，可使用get_mouse_local()等函数"""
        border = Layout(add_widget(self.target, unreal.Border, padding=padding, **kwargs), public=self._public_)
        border.set_brush_color(color)

        def handled(func, *args):
            result = func(*args)
            # UE Python may return (EventReply, output parameters).
            if isinstance(result, tuple) and result and isinstance(result[0], unreal.EventReply):
                result = result[0]
            if isinstance(result, unreal.EventReply):
                return result
            return unreal.WidgetLibrary.handled() if result else unreal.WidgetLibrary.unhandled()

        if on_mouse_button_down:
            border.get('on_mouse_button_down_event').bind_callable(
                lambda x,y : handled(on_mouse_button_down, border))
        if on_mouse_button_up:
            border.get('on_mouse_button_up_event').bind_callable(
                lambda x,y : handled(on_mouse_button_up, border))
        if on_mouse_double_click:
            border.get('on_mouse_double_click_event').bind_callable(
                lambda x,y : handled(on_mouse_double_click, border))
        if on_mouse_move:
            border.get('on_mouse_move_event').bind_callable(
                lambda x,y : handled(on_mouse_move, border))

        return border


    def carousel(self, speed=3, on_changed: Callable[[unreal.CommonWidgetCarousel, int], Any]=None,
                **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """滚动显示屏。speed为滚动速度，由于引擎内容的bug，这个值只能在构建时设置。
        可通过carousel.page(x)设置页面索引，自动限制在有效范围内；
        通过index()获取当前索引, prev()/next()翻页
        """
        widget = Layout(add_widget(self.target, unreal.CommonWidgetCarousel,
                        props={'move_speed': speed}, **kwargs), public=self._public_)

        def page(index):
            count = widget.get_children_count()
            if count <= 0:
                return 0
            index = max(0, min(int(index), count - 1))
            widget.set_active_widget_index(index)
            return index

        widget.page = page
        widget.index = widget.get_active_widget_index
        widget.prev = widget.next_page
        widget.next = widget.previous_page
        if on_changed:
            widget.on_current_page_index_changed.add_callable(on_changed)

        return widget


    def custom(self, widget, props: dict=None, **kwargs: padding_align_fill_clip_tooltip_hidden_subclass):
        """添加自定义控件类型或实例"""
        return Layout(add_widget(self.target, widget, props, **kwargs), public=self._public_)


def _run_ui_script(script):
    """每次执行独立命名空间；回调保留本次变量，类的模块和默认保存路径不变。"""
    code = compile(script, '<mineprep.ui>', 'exec') if isinstance(script, str) else script
    import mineprep
    namespace = globals().copy()
    namespace['mineprep'] = mineprep
    namespace['layout'] = mineprep.Layout()
    exec(code, namespace)


def ui(script=''):
    """创建自定义控件；每次运行的脚本变量独立。"""
    if mcvars.DebugMode:
        unreal.log(script)
    _run_ui_script(script)
