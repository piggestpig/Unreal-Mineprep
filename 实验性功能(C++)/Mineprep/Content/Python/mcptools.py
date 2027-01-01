"""通过 MCP 在编辑器中执行 Python。

由 init_unreal.py 注册为 mcptools.PythonTools。调用之间保留变量，reset() 清空会话。
执行结果和日志以 JSON 返回。
"""

from __future__ import annotations

import ast
import base64
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import struct
import traceback
import uuid
from typing import Any

import unreal
import toolset_registry

_SESSION: dict[str, Any] = {'__name__': 'mcptools_session'}
_MAX_SEQ = 80
_MAX_MAP = 80
_MAX_REPR = 2000
_MAX_JSON = 200_000
_MAX_LOG_LINES = 2000
_MAX_LOG_CHARS = 80_000
_TOOLSET_WINDOW = 20_000
_MAX_TRUNCATION_DETAILS = 32


class _Truncations:
    """记录截断位置和数量，限制详情条数；保留数量不含省略提示。"""

    def __init__(self):
        self.fields = []
        self.details = []
        self.omitted = 0

    def add(self, path, reason, original=None, retained=None, unit=None):
        field = path.split('/', 1)[0]
        if field not in self.fields:
            self.fields.append(field)
        detail = {'path': path[:256], 'reason': reason}
        if len(path) > 256:
            detail['path_truncated'] = True
        if original is not None:
            detail['original'] = original
        if retained is not None:
            detail['retained'] = retained
        if unit:
            detail['unit'] = unit
        if len(self.details) < _MAX_TRUNCATION_DETAILS:
            self.details.append(detail)
            return detail
        self.omitted += 1
        return None

    def apply(self, payload):
        if self.fields:
            payload['truncated'] = list(self.fields)
            payload['truncation_details'] = list(self.details)
            if self.omitted:
                payload['truncation_details'].append(
                    {'reason': 'details_limit', 'omitted': self.omitted})

# loglevel=0: Warning/Error/Fatal, except LogSlate* warnings (including continuations).
# loglevel=1 (default): also keep these categories.
_LOG_KEEP = (
    'LogPython',
    'LogTemp',
    'LogBlueprintUserMessages',
)

# loglevel=2: drop editor/MCP noise; keep engine C++ categories. 3: unfiltered.
_LOG_DROP = (
    'LogSlate',
    'LogSlateStyle',
    'LogConfig',
    'LogConsoleManager',
    'LogHttp',
    'LogModelContextProtocol',
    'LogOutputDevice',
)

_LOG_CATEGORY_RE = re.compile(r'^(?:\[[^\]]*\])*(\w+):')
_SEVERITY_RE = re.compile(r':\s*(Warning|Error|Fatal):', re.IGNORECASE)


def _session() -> dict[str, Any]:
    """取得会话命名空间，并更新 unreal 和 mineprep 引用。"""
    import mineprep

    _SESSION['__name__'] = 'mcptools_session'
    _SESSION['unreal'] = unreal
    _SESSION['mineprep'] = mineprep
    return _SESSION


def reset_session() -> None:
    _SESSION.clear()
    _SESSION['__name__'] = 'mcptools_session'


def _async_view(runner) -> dict[str, Any]:
    """返回协程或后台任务的可序列化状态。"""
    view = {'pending': not runner.done, 'name': runner.func_name}
    if getattr(runner, 'dialogs', None):
        view['dialogs'] = list(runner.dialogs)
    if not runner.done:
        return view
    if runner.cancelled:
        view['cancelled'] = True
    elif runner.error:
        view['error'] = runner.error
    else:
        view['result'] = runner.result
    if runner.callback_error:
        view['callback_error'] = runner.callback_error
    return view


def _find_async_runner(result: Any, before: set):
    from mineprep import parallel

    runner = result if isinstance(result, (parallel.AsyncTaskRunner, parallel.ThreadRunner)) else None
    if runner is None and result is None:
        started = [item for item in parallel._active_async if item not in before]
        if len(started) == 1:
            runner = started[0]
    return runner


def _capture_async(ns: dict[str, Any], result: Any, before: set) -> Any:
    """表达式结果是 runner，或赋值启动了唯一任务时，记下 _async 并返回状态。"""
    runner = _find_async_runner(result, before)
    if runner is None:
        return result
    ns['_async'] = runner
    return _async_view(runner)


def execute_snippet(code: str, ns: dict[str, Any]) -> Any:
    """在指定命名空间执行代码；若最后一条语句是表达式，返回其值，否则返回 None。"""
    tree = ast.parse(code, filename='<mcp>')
    if not tree.body:
        return None
    last = tree.body[-1]
    if isinstance(last, ast.Expr):
        preamble = ast.Module(body=tree.body[:-1], type_ignores=[])
        ast.fix_missing_locations(preamble)
        if preamble.body:
            exec(compile(preamble, '<mcp>', 'exec'), ns)  # noqa: S102
        expr = ast.Expression(body=last.value)
        ast.fix_missing_locations(expr)
        return eval(compile(expr, '<mcp>', 'eval'), ns)  # noqa: S307
    ast.fix_missing_locations(tree)
    exec(compile(tree, '<mcp>', 'exec'), ns)  # noqa: S102
    return None


def _json_ready(value: Any, depth: int = 0, *, truncations=None, path='result') -> Any:
    def record(reason, original=None, retained=None, unit=None):
        if truncations is not None:
            truncations.add(path, reason, original, retained, unit)

    def child(item, key):
        # 转义路径中的 ~ 和 /，避免与字典键混淆。
        key = str(key).replace('~', '~0').replace('/', '~1')
        return _json_ready(item, depth + 1, truncations=truncations,
                           path=f'{path}/{key}')

    def preview(reason=None):
        text = repr(value)
        if reason:
            record(reason, len(text), min(len(text), _MAX_REPR), 'characters')
        if len(text) > _MAX_REPR:
            record('text_limit', len(text), _MAX_REPR, 'characters')
        return text[:_MAX_REPR]

    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    if depth >= 5:
        return preview('depth_limit')

    target = getattr(value, 'target', None)
    if type(value).__module__ == 'mineprep.lighting.environment' and type(value).__name__ == 'Environment':
        packed = {'mode': value.mode, 'mc': child(value.mc, 'mc')}
        for slot in ('sun', 'skylight', 'fog', 'atmosphere', 'cloud'):
            try:
                packed[slot] = child(getattr(value, slot), slot)
            except ValueError as exc:
                packed[slot] = {'error': str(exc)}
        return packed
    if (
        target is not None
        and target is not value
        and type(value).__module__ in (
            'mineprep', 'mineprep.handles', 'mineprep.widgets',
            'mineprep.editor_tools', 'mineprep.rig', 'mineprep.utils', 'mineprep.lighting',
            'mineprep.lighting.lights', 'mineprep.lighting.environment',
        )
    ):
        packed = {'handle': type(value).__name__, 'target': child(target, 'target')}
        label = getattr(value, 'name', None)
        if label:
            packed['name'] = str(label)
        return packed

    if isinstance(value, dict):
        out = {}
        for i, (key, item) in enumerate(value.items()):
            if i >= _MAX_MAP:
                record('map_limit', len(value), _MAX_MAP, 'items')
                out['...'] = f'+{len(value) - _MAX_MAP} more'
                break
            out[str(key)] = child(item, key)
        return out

    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        out = [child(item, i) for i, item in enumerate(seq[:_MAX_SEQ])]
        if len(seq) > _MAX_SEQ:
            record('sequence_limit', len(seq), _MAX_SEQ, 'items')
            out.append(f'... +{len(seq) - _MAX_SEQ} more')
        return out

    get_path = getattr(value, 'get_path_name', None)
    get_label = getattr(value, 'get_actor_label', None)
    if callable(get_path):
        try:
            packed = {'uobject': get_path()}
            if callable(get_label):
                packed['label'] = get_label()
            return packed
        except Exception:
            pass

    try:
        json.dumps(value)
        return value
    except Exception:
        return preview()


def _clamp_loglevel(loglevel: int) -> int:
    try:
        level = int(loglevel)
    except Exception:
        level = 1
    if level < 0:
        return 0
    if level > 3:
        return 3
    return level


def _line_category(line: str) -> str | None:
    match = _LOG_CATEGORY_RE.search(line)
    return match.group(1) if match else None


def _filter_logs(lines: list[str], loglevel: int) -> list[str]:
    """0 仅警告错误；1 加指定类别；2 排除杂项类别；3 保留全部。"""
    level = _clamp_loglevel(loglevel)
    if level >= 3:
        return list(lines)
    keep = set(_LOG_KEEP)
    drop = set(_LOG_DROP)
    out: list[str] = []
    previous_kept = False
    for line in lines:
        cat = _line_category(line)
        severity = _SEVERITY_RE.search(line)
        severe = bool(severity)
        if level == 0 and cat and cat.startswith('LogSlate') and severity and severity.group(1).lower() == 'warning':
            previous_kept = False
            continue
        if cat is None:
            if previous_kept or severe:
                out.append(line)
            continue
        previous_kept = severe or (level == 1 and cat in keep) or (level == 2 and cat not in drop)
        if previous_kept:
            out.append(line)
    return out


def _between(lines: list[str], begin: str, end: str) -> list[str]:
    start_i = end_i = -1
    for i, line in enumerate(lines):
        if begin in line:
            start_i = i
        if end in line:
            end_i = i
    if start_i < 0:
        return []
    chunk = lines[start_i + 1 : end_i] if end_i > start_i else lines[start_i + 1 :]
    return [ln for ln in chunk if ln.strip() and begin not in ln and end not in ln]


def _session_log_path(marker: str) -> str:
    """根据本次调用的日志标记查找当前进程的日志文件。"""
    log_dir = unreal.Paths.project_log_dir()
    candidates = []
    try:
        for name in os.listdir(log_dir):
            if not name.lower().endswith('.log'):
                continue
            path = os.path.join(log_dir, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            candidates.append((mtime, path))
    except OSError:
        return ''
    for _, path in sorted(candidates, reverse=True):
        try:
            start = max(0, os.path.getsize(path) - 65536)
            if any(marker in line for line in _read_tail_lines(path, start)):
                return path
        except OSError:
            continue
    return ''


def _read_tail_lines(path: str, start: int) -> list[str]:
    try:
        with open(path, 'rb') as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return []
    if not data:
        return []
    text = None
    for encoding in ('utf-8', 'utf-16'):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode('utf-8', 'replace')
    return text.splitlines()


def _toolset_tail(begin: str, end: str, max_entries: int, truncations=None) -> list[str]:
    getter = getattr(getattr(unreal, 'LogsToolset', None), 'get_log_entries', None)
    if getter is None:
        return []
    try:
        raw = getter('', '', max_entries)
    except Exception:
        return []
    lines = [str(item) for item in (raw or [])]
    if len(lines) >= max_entries and not any(begin in line for line in lines):
        if truncations is not None:
            truncations.add('logs', 'log_window_limit', retained=0, unit='lines')
    return _between(lines, begin, end)


def _capture_logs(begin: str, end: str, start_pos: int, log_path: str, loglevel: int,
                  truncations=None) -> list[str]:
    unreal.log_flush()
    lines: list[str] = []
    if log_path:
        lines = _between(_read_tail_lines(log_path, start_pos), begin, end)
    if not lines:
        lines = _toolset_tail(begin, end, _TOOLSET_WINDOW, truncations)
    return _filter_logs(lines, loglevel)


def _trim_logs(logs: list[str], truncations=None) -> list[str]:
    trimmed = list(logs)
    extra = 0
    if len(trimmed) > _MAX_LOG_LINES:
        if truncations is not None:
            truncations.add('logs', 'log_lines_limit', len(trimmed), _MAX_LOG_LINES, 'lines')
        extra = len(trimmed) - _MAX_LOG_LINES
        trimmed = trimmed[:_MAX_LOG_LINES]
    size = sum(len(line) for line in trimmed)
    if size > _MAX_LOG_CHARS:
        kept: list[str] = []
        used = 0
        for line in trimmed:
            if used + len(line) > _MAX_LOG_CHARS:
                extra += len(trimmed) - len(kept)
                break
            kept.append(line)
            used += len(line) + 1
        trimmed = kept
        if truncations is not None:
            truncations.add('logs', 'log_characters_limit', size,
                            sum(len(line) for line in kept), 'characters')
    if extra:
        trimmed.append(f'... truncated {extra} log lines')
    return trimmed


def _pack(ok: bool, result: Any, logs: list[str], error: str | None,
          truncations=None, dialogs: list[dict[str, Any]] | None = None) -> str:
    if truncations is None:
        truncations = _Truncations()
    payload = {
        'ok': ok,
        'result': _json_ready(result, truncations=truncations) if ok else None,
        'logs': _trim_logs(logs, truncations),
        'error': error,
    }
    if dialogs:
        payload['dialogs'] = _json_ready(dialogs, truncations=truncations, path='dialogs')
    truncations.apply(payload)
    def encode(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False,
                          default=lambda o: repr(o)[:_MAX_REPR])

    text = encode(payload)
    if len(text) > _MAX_JSON:
        # 先缩短最大的字段，再重新编码，避免截断 JSON 结构。
        shrinkable = tuple(k for k in ('result', 'logs', 'error', 'dialogs') if k in payload)
        for field in sorted(shrinkable,
                            key=lambda key: len(encode(payload[key])), reverse=True):
            if len(encode(payload)) <= _MAX_JSON:
                break
            original = payload[field]
            preview = original if isinstance(original, str) else encode(original)
            detail = truncations.add(field, 'json_limit', len(preview), 0, 'characters')
            truncations.apply(payload)
            def replace(size):
                value = preview[:size] + ' ... <truncated>'
                payload[field] = [value] if field in ('logs', 'dialogs') else value
                if detail is not None:
                    detail['retained'] = size
            replace(0)
            if len(encode(payload)) > _MAX_JSON:
                continue
            low, high = 0, len(preview)
            while low < high:
                mid = (low + high + 1) // 2
                replace(mid)
                if len(encode(payload)) <= _MAX_JSON:
                    low = mid
                else:
                    high = mid - 1
            replace(low)
        text = encode(payload)
    return text


def run_code(code: str, loglevel: int = 1, dialog_answers: str = 'default') -> str:
    """执行编辑器 Python，返回包含 ok、result、logs、error 及可选 dialogs 的 JSON。"""
    level = _clamp_loglevel(loglevel)
    if not code or not str(code).strip():
        return _pack(False, None, [], 'empty code')

    ns = _session()
    marker = f'MCPTOOLS_{uuid.uuid4().hex[:10]}'
    begin, end = f'{marker}_BEGIN', f'{marker}_END'
    unreal.log(begin)
    unreal.log_flush()
    log_path = _session_log_path(begin)
    start_pos = 0
    if log_path:
        try:
            start_pos = max(0, os.path.getsize(log_path) - 65536)
        except OSError:
            start_pos = 0

    result = None
    error = None
    ok = True
    captured_dialogs: list[dict[str, Any]] = []
    captured_runner = None
    try:
        from mineprep import dialogs, parallel
        with dialogs.suppress_dialogs(dialog_answers, sink=captured_dialogs):
            before = set(parallel._active_async)
            raw_result = execute_snippet(str(code), ns)
            captured_runner = _find_async_runner(raw_result, before)
            if captured_runner is not None:
                ns['_async'] = captured_runner
                result = _async_view(captured_runner)
            else:
                result = raw_result
    except Exception as exc:
        ok = False
        tb = traceback.format_exc().rstrip()
        error = f'{type(exc).__name__}: {exc}\n{tb}'
        try:
            unreal.log_error(tb)
        except Exception:
            pass
    finally:
        unreal.log(end)

    # 仅对本次确实捕获到的异步任务去除已嵌入 result.dialogs 的首帧记录，不影响普通返回值。
    if ok and captured_runner is not None and getattr(captured_runner, 'dialogs', None):
        embedded = {id(item) for item in captured_runner.dialogs}
        captured_dialogs = [item for item in captured_dialogs if id(item) not in embedded]

    truncations = _Truncations()
    logs = _capture_logs(begin, end, start_pos, log_path, level, truncations)
    return _pack(ok, result if ok else None, logs, error, truncations, dialogs=captured_dialogs)


_DEFAULT_CAPTURE_ANNOTATIONS = {
    'classFilter': {'refPath': '/Script/Engine.Actor'},
    'gridExtent': 0,
    'gridHeight': 0,
    'gridSpacing': 0,
    'maxLabelDistance': 0,
    'maxLabels': 0,
}


def _parse_triplet(raw: str, keys: tuple[str, str, str]) -> dict[str, float] | None:
    text = str(raw or '').strip()
    if not text or text.lower() in ('current', 'auto', 'none', 'null'):
        return None
    try:
        parsed = json.loads(text)
    except Exception:
        parts = [p.strip() for p in text.strip('()[]').split(',') if p.strip()]
        if len(parts) != 3:
            raise ValueError(f'Expected 3 numbers or JSON object for {keys}, got: {text!r}')
        return {k: float(v) for k, v in zip(keys, parts)}
    if isinstance(parsed, dict):
        return {k: float(parsed[k]) for k in keys if k in parsed}
    if isinstance(parsed, (list, tuple)) and len(parsed) == 3:
        return {k: float(v) for k, v in zip(keys, parsed)}
    raise ValueError(f'Invalid {keys} value: {text!r}')


def _png_dimensions(png_bytes: bytes) -> tuple[int, int]:
    if len(png_bytes) >= 24 and png_bytes[:8] == b'\x89PNG\r\n\x1a\n':
        return struct.unpack('>II', png_bytes[16:24])
    return 0, 0


def _exec_editor_tool(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    res = unreal.ToolsetRegistry.execute_tool(
        'EditorToolset.EditorAppToolset',
        tool_name,
        json.dumps(payload),
    )
    if res.error:
        raise RuntimeError(f'EditorAppToolset.{tool_name} failed: {res.error}')
    if not res.is_complete:
        raise RuntimeError(f'EditorAppToolset.{tool_name} did not complete synchronously')
    data = json.loads(res.value) if res.value else {}
    return data.get('returnValue', data) if isinstance(data, dict) else {}


def capture_viewport_to_file(
    output_path: str = '',
    location: str | dict[str, float] | tuple[float, float, float] | list[float] = '',
    rotation: str | dict[str, float] | tuple[float, float, float] | list[float] = '',
    show_ui: bool = False,
    annotations_json: str | dict[str, Any] = '',
) -> dict[str, Any]:
    """Capture the active level viewport via EditorAppToolset and save directly to a PNG file."""
    loc_dict = (
        {k: float(location[k]) for k in ('x', 'y', 'z')}
        if isinstance(location, dict)
        else ({k: float(v) for k, v in zip(('x', 'y', 'z'), location)} if isinstance(location, (list, tuple)) else _parse_triplet(location, ('x', 'y', 'z')))
    )
    rot_dict = (
        {k: float(rotation[k]) for k in ('pitch', 'yaw', 'roll')}
        if isinstance(rotation, dict)
        else ({k: float(v) for k, v in zip(('pitch', 'yaw', 'roll'), rotation)} if isinstance(rotation, (list, tuple)) else _parse_triplet(rotation, ('pitch', 'yaw', 'roll')))
    )

    # Preserve active viewport camera whenever location or rotation is omitted.
    if loc_dict is None or rot_dict is None:
        cam = _exec_editor_tool('GetCameraTransform', {})
        if loc_dict is None:
            loc_dict = cam.get('location') or {'x': 0.0, 'y': 0.0, 'z': 0.0}
        if rot_dict is None:
            rot_dict = cam.get('rotation') or {'pitch': 0.0, 'yaw': 0.0, 'roll': 0.0}

    if isinstance(annotations_json, dict):
        annotations = annotations_json
    elif str(annotations_json or '').strip() and str(annotations_json).strip().lower() not in ('none', 'null', 'auto', 'default'):
        annotations = json.loads(str(annotations_json))
    else:
        annotations = dict(_DEFAULT_CAPTURE_ANNOTATIONS)

    # CaptureViewport only hides selection and transform widgets. Game View also hides sprites.
    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    key = level.get_active_viewport_config_key()
    if str(key) in ('', 'None'):
        raise RuntimeError('没有活动的关卡视口')
    previous = level.editor_get_game_view(key)
    editor_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    world = editor_sub.get_editor_world() if editor_sub else None
    prev_motion_blur = unreal.SystemLibrary.get_console_variable_int_value('ShowFlag.MotionBlur')
    try:
        if not show_ui and not previous:
            level.editor_set_game_view(True, key)
        if prev_motion_blur != 0:
            unreal.SystemLibrary.execute_console_command(world, 'ShowFlag.MotionBlur 0')
        capture = _exec_editor_tool('CaptureViewport', {
            'bShowUI': bool(show_ui),
            'captureTransform': {'location': loc_dict, 'rotation': rot_dict},
            'annotations': annotations,
        })
    finally:
        try:
            if prev_motion_blur != 0:
                unreal.SystemLibrary.execute_console_command(world, f'ShowFlag.MotionBlur {prev_motion_blur}')
        finally:
            if not show_ui and not previous:
                level.editor_set_game_view(previous, key)
    img_info = capture.get('image') if isinstance(capture, dict) else None
    b64_data = img_info.get('data', '') if isinstance(img_info, dict) else ''
    if not b64_data:
        raise RuntimeError('CaptureViewport returned empty image data')
    if ',' in b64_data[:80]:
        b64_data = b64_data.split(',', 1)[1]
    png_bytes = base64.b64decode(b64_data)

    raw_path = str(output_path or '').strip()
    if raw_path and raw_path.lower() not in ('auto', 'none', 'null', 'default'):
        target = Path(raw_path)
        if not target.suffix:
            target = target.with_suffix('.png')
    else:
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        shot_dir = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / 'Screenshots' / 'MCP'
        target = shot_dir / f'viewport_{stamp}_{uuid.uuid4().hex[:6]}.png'

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(png_bytes)
    width, height = _png_dimensions(png_bytes)

    return {
        'ok': True,
        'path': target.resolve().as_posix(),
        'bytes': len(png_bytes),
        'width': width,
        'height': height,
        'cameraLocation': capture.get('cameraLocation', loc_dict),
        'cameraRotation': capture.get('cameraRotation', rot_dict),
        'cameraFOV': capture.get('cameraFOV'),
        'viewportKey': str(key),
        'labeledActors': capture.get('labeledActors', []),
    }


@unreal.uclass()
class PythonTools(unreal.ToolsetDefinition):
    """供 MCP 客户端调用的编辑器 Python 工具。"""

    @toolset_registry.tool_call
    @staticmethod
    def inspect_all(detail: str = 'summary') -> str:
        """只读检查工程、API 版本、地图和曝光配置，返回 JSON。

        Args:
            detail: 默认 summary，传 verbose 增加视口、序列、灯光排查和每类最多 8 个样本。
        """
        import mineprep
        return json.dumps(mineprep.inspect_all(detail), ensure_ascii=False, allow_nan=False)

    @toolset_registry.tool_call
    @staticmethod
    def run(code: str = '', loglevel: int = 1, dialog_answers: str = 'default') -> str:
        """在编辑器中执行 Python，返回结果和日志。
        
        自动提供 unreal 和 mineprep，每次调用更新模块引用。变量保留到 reset()。
        执行期间自动拦截引擎模态弹窗（需可选 C++ 插件）及 mineprep.dialog/panic，
        未预设规则时返回安全默认值并在返回 JSON 的 dialogs 字段中列出标题、正文和可选按钮；
        @asynctask / @delay 异步回调会自动继承规则并将拦截记录挂在 runner.dialogs（如 _async.dialogs）。
        
        Args:
            code: Python 代码。最后一条表达式的值作为 result 返回。
            loglevel: 日志级别。0 仅警告、错误及后续行（排除 LogSlate* 警告）；1 默认加上 Python、Temp、
                BlueprintUserMessages；2 过滤 Slate、HTTP、MCP 等杂项；3 不过滤。
            dialog_answers: 可选弹窗预设规则。默认 'default' 全部保守；仅支持 JSON 规则对象，如
                '{"TextureRenderTarget2D": "Yes"}'（按标题/正文最长子串匹配，不支持通配符或顺序队列）。
        
        Returns:
            JSON，包含 ok、result、logs、error，以及有弹窗被拦截时的 dialogs 列表。
            UObject 返回路径和可用的名称。print 和引擎日志统一放在 logs 中；内容截断时附带 truncated 和截断详情。
            返回 asynctask 或 thread 句柄时报告任务状态，并把句柄存在 _async。"""
        return run_code(code, loglevel, dialog_answers)

    @toolset_registry.tool_call
    @staticmethod
    def capture_viewport(
        output_path: str = 'auto',
        location: str = 'current',
        rotation: str = 'current',
        show_ui: bool = False,
        annotations_json: str = 'none',
    ) -> str:
        """截取关卡视口并直接保存为本地 PNG 文件，返回轻量路径与相机元数据（避免传输大段 Base64）。

        内部调用 EditorToolset.EditorAppToolset.CaptureViewport 并在编辑器进程内落盘。

        Args:
            output_path: 保存路径（.png）。默认 'auto'（或留空）时自动保存到 Saved/Screenshots/MCP/。
            location: 可选机位坐标，支持 'x,y,z' 或 JSON '{"x":..,"y":..,"z":..}'；默认 'current' 沿用当前视口相机。
            rotation: 可选机位旋转，支持 'pitch,yaw,roll' 或 JSON '{"pitch":..,"yaw":..,"roll":..}'；默认 'current' 沿用当前视口相机。
            show_ui: 默认 False 临时切换游戏视图隐藏图标；True 保持当前视图用于诊断。
            annotations_json: 可选 ViewportAnnotationConfig JSON 字符串；默认 'none' 关闭网格与标签。

        Returns:
            JSON，包含 ok、path、bytes、width、height、cameraLocation、cameraRotation、cameraFOV、error。"""
        try:
            return json.dumps(
                capture_viewport_to_file(
                    output_path=output_path,
                    location=location,
                    rotation=rotation,
                    show_ui=show_ui,
                    annotations_json=annotations_json,
                ),
                ensure_ascii=False,
            )
        except Exception as exc:
            return json.dumps(
                {'ok': False, 'error': f'{type(exc).__name__}: {exc}'},
                ensure_ascii=False,
            )

    @toolset_registry.tool_call
    @staticmethod
    def reset() -> str:
        """清空会话变量；下次 run 时重新提供 unreal 和 mineprep。"""
        reset_session()
        return _pack(True, 'reset', [], None)


def register() -> bool:
    """注册 mcptools.PythonTools，可重复调用。"""
    from toolset_registry.registration import Registration

    if not unreal.ToolsetRegistry.is_available():
        unreal.log_warning('[mcptools] ToolsetRegistry unavailable')
        return False
    try:
        unreal.ToolsetRegistry.unregister_toolset_class(PythonTools)
    except Exception:
        pass
    if not Registration([PythonTools]).register():
        unreal.log_warning('[mcptools] register_toolset_class failed')
        return False
    unreal.log('[mcptools] MCP toolset mcptools.PythonTools registered')
    return True
