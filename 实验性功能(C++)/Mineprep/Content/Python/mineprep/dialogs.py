"""非交互式弹窗拦截与上下文传递。

配合可选 C++ 绑定 unreal.mineprep.push_modal_dialog_suppressor /
pop_modal_dialog_suppressor 拦截 UE 引擎的 FCoreDelegates::ModalMessageDialog，
并统一接管 mineprep.dialog / mineprep.panic，将拦截到的弹窗详情结构化返回给 MCP。

应答策略仅支持按标题/正文子串匹配的只读规则字典（如 {"TextureRenderTarget2D": "Yes"}）；
最长子串优先，等长冲突或非法选项一律回退安全保守值，不支持顺序队列或全局放行。
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from typing import Any

import mcvars

try:
    import unreal
except ImportError:
    from mineprep.utils import Lazy as unreal

_MAX_MESSAGE_CHARS = 1000
_YES_TOKENS = frozenset({'yes', 'true', 'ok'})
_NO_TOKENS = frozenset({'no', 'false'})
_DISALLOWED_RULE_KEYS = frozenset({'*', 'default'})


class DialogContext:
    """供异步任务捕获与恢复的轻量弹窗拦截上下文（只读规则 + 去重接收列表）。"""

    __slots__ = ('rules', 'sinks')

    def __init__(self, rules: dict[str, str], sinks: tuple[list[dict[str, Any]], ...] = ()):
        self.rules = dict(rules)
        self.sinks = sinks


class _ActiveFrame:
    __slots__ = ('rules', 'records', 'sinks', 'c_pushed')

    def __init__(self, rules: dict[str, str], sinks: tuple[list[dict[str, Any]], ...]):
        self.rules = rules
        self.records: list[dict[str, Any]] = []
        self.sinks = sinks
        self.c_pushed = False


_STACK: list[_ActiveFrame] = []


def _dedupe_sinks(items) -> tuple[list[dict[str, Any]], ...]:
    seen: set[int] = set()
    out: list[list[dict[str, Any]]] = []
    for item in items:
        if item is None:
            continue
        ident = id(item)
        if ident not in seen:
            seen.add(ident)
            out.append(item)
    return tuple(out)


def parse_dialog_answers(raw: Any) -> dict[str, str]:
    """解析 MCP / Python 传入的弹窗应答规则。

    仅支持：
    - '' / None / 'default' / 'none' / 'null'：空规则（全部采用安全保守值）
    - JSON 对象字符串或 dict：{"关键词": "Yes" / "No" / "Cancel" / ...}
      不允许通配符 '*' / 'default'、顺序队列或全局单值，防止误放行未预期弹窗。
    """
    if raw is None:
        return {}
    if isinstance(raw, DialogContext):
        return dict(raw.rules)
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() in ('default', 'none', 'null'):
            return {}
        if not text.startswith('{'):
            raise ValueError(
                'dialog_answers 仅支持 "default" 或 JSON 规则对象，如 \'{"TextureRenderTarget2D": "Yes"}\''
            )
        try:
            parsed = json.loads(text)
        except Exception as exc:
            raise ValueError(f'dialog_answers JSON 解析失败: {exc}') from exc
        return parse_dialog_answers(parsed)
    if isinstance(raw, dict):
        rules: dict[str, str] = {}
        for key, value in raw.items():
            k = str(key).strip()
            v = str(value).strip()
            if not k:
                raise ValueError('dialog_answers 规则键不能为空')
            if k.lower() in _DISALLOWED_RULE_KEYS:
                raise ValueError(f'dialog_answers 不支持通配符规则键 {k!r}，请按标题或正文关键词精确匹配')
            if not v:
                raise ValueError(f'dialog_answers 规则 {k!r} 的答案不能为空')
            rules[k] = v
        return rules
    raise ValueError(
        f'dialog_answers 仅支持 "default" 或规则字典，收到 {type(raw).__name__}'
    )


def _parse_yes_no_choice(raw: str) -> bool | None:
    """仅接受对 Yes/No 弹窗合法的答案；Cancel 等无效选项返回 None。"""
    token = raw.strip().lower().replace('_', '').replace('-', '').replace(' ', '')
    if token in _YES_TOKENS:
        return True
    if token in _NO_TOKENS:
        return False
    return None


def _match_yes_no_rule(rules: dict[str, str], title: str, message: str) -> tuple[bool | None, str | None]:
    """最长子串匹配（不区分大小写）；命中非法答案或等长冲突均返回 (None, error_code)。"""
    tl, ml = title.lower(), message.lower()
    best_len = 0
    best_values: list[str] = []
    for key, value in rules.items():
        kl = key.lower()
        if kl and (kl in tl or kl in ml):
            if len(key) > best_len:
                best_len = len(key)
                best_values = [value]
            elif len(key) == best_len:
                best_values.append(value)

    if not best_values:
        return None, None

    chosen: bool | None = None
    for idx, val in enumerate(best_values):
        parsed = _parse_yes_no_choice(val)
        if parsed is None:
            return None, 'invalid_rule'
        if idx == 0:
            chosen = parsed
        elif parsed != chosen:
            return None, 'ambiguous_rule'
    return chosen, None


def _trim_text(text: str) -> str:
    if len(text) <= _MAX_MESSAGE_CHARS:
        return text
    return text[:_MAX_MESSAGE_CHARS] + ' ... <truncated>'


def _convert_cpp_record(item: Any) -> dict[str, Any]:
    title = str(item.get_editor_property('title'))
    message = _trim_text(str(item.get_editor_property('message')))
    msg_type = str(item.get_editor_property('message_type'))
    options = [str(opt) for opt in item.get_editor_property('options')]
    returned = str(item.get_editor_property('returned'))
    matched = bool(item.get_editor_property('matched_preset'))
    return {
        'source': 'engine',
        'title': title,
        'message': message,
        'type': msg_type,
        'options': options,
        'returned': returned,
        'matched_preset': matched,
    }


def _cpp_binding():
    mp = getattr(unreal, 'mineprep', None)
    if mp is None:
        return None
    if hasattr(mp, 'push_modal_dialog_suppressor') and hasattr(mp, 'pop_modal_dialog_suppressor'):
        return mp
    return None


def _flush_cpp_records(frame: _ActiveFrame) -> None:
    """在写入 Python 弹窗或压入嵌套帧前，冲刷当前 C++ 栈顶已收集的引擎弹窗以保持严格时间顺序。"""
    if not frame.c_pushed:
        return
    mp = _cpp_binding()
    if mp is None:
        return
    frame.c_pushed = False
    try:
        raw_records = mp.pop_modal_dialog_suppressor()
        if raw_records:
            frame.records.extend(_convert_cpp_record(item) for item in raw_records)
    finally:
        depth = mp.push_modal_dialog_suppressor(frame.rules)
        frame.c_pushed = depth > 0


@contextmanager
def suppress_dialogs(
    answers: Any = None,
    *,
    sink: list[dict[str, Any]] | None = None,
    sinks: tuple[list[dict[str, Any]], ...] = (),
):
    """在作用域内静默拦截引擎模态弹窗与 mineprep.dialog/panic，并收集弹窗记录。"""
    rules = parse_dialog_answers(answers)
    all_sinks = _dedupe_sinks((sink, *sinks))
    frame = _ActiveFrame(rules, all_sinks)
    prev_py_flag = getattr(mcvars, 'PyUseDialogDefaults', False)
    pushed_py = False
    mp = None

    try:
        if _STACK:
            _flush_cpp_records(_STACK[-1])
        mcvars.PyUseDialogDefaults = True
        _STACK.append(frame)
        pushed_py = True

        mp = _cpp_binding()
        if mp is not None:
            depth = mp.push_modal_dialog_suppressor(rules)
            frame.c_pushed = depth > 0

        yield frame.records
    finally:
        cpp_records: list[dict[str, Any]] = []
        if frame.c_pushed and mp is not None:
            try:
                raw_records = mp.pop_modal_dialog_suppressor()
                cpp_records = [_convert_cpp_record(item) for item in raw_records]
            except Exception as exc:
                try:
                    unreal.log_warning(f'[dialogs] pop_modal_dialog_suppressor failed: {exc}')
                except Exception:
                    pass

        if pushed_py:
            if _STACK and _STACK[-1] is frame:
                _STACK.pop()
            elif frame in _STACK:
                _STACK.remove(frame)
            mcvars.PyUseDialogDefaults = prev_py_flag

        if cpp_records:
            frame.records.extend(cpp_records)

        if frame.records:
            ancestor_targets: set[int] = set()
            for anc in _STACK:
                ancestor_targets.add(id(anc.records))
                for anc_sink in anc.sinks:
                    ancestor_targets.add(id(anc_sink))

            for target in frame.sinks:
                # 若该 sink 已由某个外层活跃帧持有，交由外层统一写入，避免嵌套重复。
                if id(target) != id(frame.records) and id(target) not in ancestor_targets:
                    target.extend(frame.records)

            if _STACK:
                parent = _STACK[-1]
                if id(parent.records) != id(frame.records):
                    parent.records.extend(frame.records)


def capture_context(*, sink: list[dict[str, Any]] | None = None) -> DialogContext | None:
    """在异步任务创建时捕获当前只读规则与接收列表；未处于拦截上下文时返回 None。"""
    if _STACK:
        top = _STACK[-1]
        return DialogContext(top.rules, _dedupe_sinks((sink, *top.sinks)))
    if getattr(mcvars, 'PyUseDialogDefaults', False):
        return DialogContext({}, _dedupe_sinks((sink,)))
    return None


@contextmanager
def resume_context(ctx: DialogContext | None):
    """在异步回调帧内短暂恢复先前捕获的弹窗拦截上下文。"""
    if ctx is None:
        yield None
        return
    with suppress_dialogs(ctx.rules, sinks=ctx.sinks) as records:
        yield records


def resolve_python_dialog(source: str, title: str, message: str, default: bool) -> bool | None:
    """供 mineprep.dialog / mineprep.panic 调用，统一套用当前规则并记录弹窗详情。"""
    if type(default) is not bool:
        raise TypeError('default 必须为 bool')
    if not _STACK:
        if getattr(mcvars, 'PyUseDialogDefaults', False):
            text = ' '.join(f'{title}: {message}'.split())
            unreal.log_warning(f'{source} automatic default: {"Yes" if default else "No"} | {text}')
            return default
        return None

    frame = _STACK[-1]
    _flush_cpp_records(frame)
    matched_choice, rule_error = _match_yes_no_rule(frame.rules, str(title), str(message))
    if matched_choice is not None:
        chosen = matched_choice
        matched = True
    elif rule_error is not None:
        # 显式命中规则但答案非法或存在等长歧义：一律采用安全保守值 False，不放行。
        chosen = False
        matched = False
    else:
        chosen = default
        matched = False

    returned = 'Yes' if chosen else 'No'
    record: dict[str, Any] = {
        'source': source,
        'title': str(title),
        'message': _trim_text(str(message)),
        'type': 'YesNo',
        'options': ['Yes', 'No'],
        'returned': returned,
        'matched_preset': matched,
    }
    if rule_error is not None:
        record['rule_error'] = rule_error
    frame.records.append(record)

    text = ' '.join(f'{title}: {message}'.split())
    mode = 'preset' if matched else (f'safe default ({rule_error})' if rule_error else 'automatic default')
    unreal.log_warning(f'{source} {mode}: {returned} | {text}')
    return chosen
