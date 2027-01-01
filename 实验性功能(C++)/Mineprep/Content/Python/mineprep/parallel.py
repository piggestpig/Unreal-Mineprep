import math
import threading
from time import monotonic
try:
    import unreal
except ModuleNotFoundError:
    from mineprep.utils import Lazy as unreal
from concurrent.futures import Future
from functools import wraps
from weakref import WeakKeyDictionary, WeakMethod
from mineprep.utils import is_valid, throw, warn

_active_delays = set()
_active_async = set()
_active_threads = set()
_active_ticks = set()


def _submit_thread(fn, args, kwargs):
    """在 daemon 线程中运行 fn，立刻返回 Future。子线程禁止 unreal.*。"""
    future = Future()

    def worker():
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as e:
            future.set_exception(e)

    threading.Thread(
        target=worker, daemon=True,
        name=f'mineprep.thread.{fn.__name__}').start()
    return future


class DelayRunner:
    """延迟任务句柄；destroy() 可在触发前取消。"""

    __slots__ = ('callback_handle', 'fired', 'dialogs')

    def __init__(self):
        self.callback_handle = None
        self.fired = False
        self.dialogs = []

    def destroy(self):
        if self.callback_handle is not None:
            unreal.unregister_ticker_callback(self.callback_handle)
            self.callback_handle = None
        _active_delays.discard(self)


class AsyncTaskRunner:
    """asynctask 句柄；destroy() 可取消尚未跑完的协程。

    用 Slate post-tick（每帧一次）推进 generator。
    不可用 register_ticker_callback(delay=0)：同一 Tick 里会反复注册并立刻触发，
    占住 GIL，子线程 Future 无法 set_result，yield from asyncthread 会卡死。
    """

    __slots__ = (
        'gen', 'func_name', 'on_done', 'result', 'callback_handle',
        'target_wait_time', 'elapsed_time', 'advancing', 'done', 'error',
        'dialogs', '_dialog_ctx', 'cancelled', 'callback_error',
    )

    def __init__(self, gen, func_name, on_done=None):
        from mineprep import dialogs

        self.gen = gen
        self.func_name = func_name
        self.on_done = on_done
        self.result = None
        self.callback_handle = None
        self.target_wait_time = 0.0
        self.elapsed_time = 0.0
        self.advancing = False
        self.done = False
        self.cancelled = False
        self.callback_error = None
        self.error = None
        self.dialogs = []
        self._dialog_ctx = dialogs.capture_context(sink=self.dialogs)

    def start(self):
        _active_async.add(self)
        self.callback_handle = unreal.register_slate_post_tick_callback(self._tick)
        self._advance()

    def _tick(self, delta_time):
        if self.advancing:
            return
        if self.target_wait_time > 0.0:
            self.elapsed_time += delta_time
            if self.elapsed_time < self.target_wait_time:
                return
            self.elapsed_time = 0.0
            self.target_wait_time = 0.0
        self._advance()

    def _advance(self):
        if self.advancing or self.gen is None:
            return
        from mineprep import dialogs

        self.advancing = True
        try:
            with dialogs.resume_context(self._dialog_ctx):
                yielded = next(self.gen)
            wait = float(yielded) if isinstance(yielded, (int, float)) else 0.0
            self.target_wait_time = max(0.0, wait)
            self.elapsed_time = 0.0
        except StopIteration as stop:
            self._finish(stop.value)
        except Exception as e:
            if self.cancelled:
                return
            self.error = f'{type(e).__name__}: {e}'
            self.done = True
            warn(f"异步任务【{self.func_name}】运行时崩溃", e)
            self.destroy()
        finally:
            self.advancing = False

    def _finish(self, result):
        if self.done:
            return
        self.result = result
        self.done = True
        self.error = None
        cb = self.on_done
        ctx = self._dialog_ctx
        self.destroy()
        if not cb:
            return
        from mineprep import dialogs

        try:
            with dialogs.resume_context(ctx):
                cb(result)
        except Exception as e:
            self.callback_error = f'{type(e).__name__}: {e}'
            warn(f"异步任务【{self.func_name}】callback 崩溃", e)

    def destroy(self):
        if not self.done:
            self.done = self.cancelled = True
        if self.callback_handle is not None:
            unreal.unregister_slate_post_tick_callback(self.callback_handle)
            self.callback_handle = None
        gen = self.gen
        self.gen = None
        if gen is not None:
            try:
                gen.close()
            except Exception:
                pass
        _active_async.discard(self)


def delay(seconds=0.0):
    """函数装饰器，到期后执行原函数。

    @delay / @delay()：下一帧（FTSTicker delay=0）。
    @delay(0.5)：0.5 秒后。
    调用包装函数立即返回 DelayRunner，不返回原函数的结果。
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            from mineprep import dialogs

            wait = max(0.0, float(seconds))
            runner = DelayRunner()
            dialog_ctx = dialogs.capture_context(sink=runner.dialogs)

            def tick(_delta_time):
                if runner.fired:
                    return False
                runner.fired = True
                runner.callback_handle = None
                _active_delays.discard(runner)
                try:
                    with dialogs.resume_context(dialog_ctx):
                        func(*args, **kwargs)
                except Exception as e:
                    warn(f"延迟任务【{func.__name__}】运行时崩溃", e)
                return False

            _active_delays.add(runner)
            runner.callback_handle = unreal.register_ticker_callback(tick, wait)
            return runner

        return wrapper

    if callable(seconds):
        func = seconds
        seconds = 0.0
        return decorator(func)

    return decorator


class _RetriggerableDelay:
    """One pending delay per decorated callable or bound instance."""

    def __init__(self, func, seconds):
        self.func = func
        self.seconds = seconds
        self.pending = None
        self.bound = WeakKeyDictionary()
        wraps(func)(self)

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        if instance not in self.bound:
            method = WeakMethod(self.func.__get__(instance, owner))

            @wraps(self.func)
            def invoke(*args, **kwargs):
                callback = method()
                if callback is not None:
                    return callback(*args, **kwargs)

            self.bound[instance] = _RetriggerableDelay(invoke, self.seconds)
        return self.bound[instance]

    def __call__(self, *args, **kwargs):
        self.cancel()

        @delay(self.seconds)
        def invoke():
            # Clear before execution so the callback can safely schedule itself again.
            self.pending = None
            self.func(*args, **kwargs)

        self.pending = invoke()
        return self.pending

    def cancel(self):
        """Cancel pending execution; future calls can schedule another delay."""
        runner, self.pending = self.pending, None
        if runner is not None:
            runner.destroy()


def retriggerable_delay(seconds=0.0):
    """重新调用即重置倒计时；仅执行最后一次参数。返回 DelayRunner，.cancel() 取消。

    支持 @retriggerable_delay / @retriggerable_delay(0.1)。实例方法分别计时。
    使用现有 delay 的游戏线程 ticker；省略秒数不保证跨过完整引擎帧。
    """
    if callable(seconds):
        return _RetriggerableDelay(seconds, 0.0)
    return lambda func: _RetriggerableDelay(func, seconds)


class TickRunner:
    """tick 句柄；不会自动结束，destroy() 取消注册。"""

    __slots__ = ('fn', 'fn_name', 'args', 'kwargs', 'interval', 'elapsed',
                 'callback_handle', 'ticking', 'stop_on_error', 'error', 'error_count', '_next_report')

    def __init__(self, fn, args, kwargs, interval, *, stop_on_error=False):
        self.fn = fn
        self.fn_name = fn.__name__
        self.args = args
        self.kwargs = kwargs
        self.interval = max(0.0, float(interval))
        self.elapsed = 0.0
        self.callback_handle = None
        self.ticking = False
        self.stop_on_error = stop_on_error
        self.error = None
        self.error_count = 0
        self._next_report = 0.0

    def start(self):
        _active_ticks.add(self)
        self.callback_handle = unreal.register_slate_post_tick_callback(self._tick)

    def _tick(self, delta_time):
        if self.ticking:
            return
        if self.interval > 0.0:
            self.elapsed += delta_time
            if self.elapsed < self.interval:
                return
            self.elapsed -= self.interval
        self.ticking = True
        try:
            self.fn(*self.args, **self.kwargs)
        except Exception as e:
            error = f'{type(e).__name__}: {e}'
            now = monotonic()
            changed = self.error != error
            self.error_count = 1 if changed else self.error_count + 1
            self.error = error
            if self.stop_on_error:
                self.destroy()
            if changed or now >= self._next_report:
                self._next_report = now + 5.0
                warn(f"tick 任务【{self.fn_name}】连续失败 {self.error_count} 次", e)
        else:
            self.error = None
            self.error_count = 0
        finally:
            self.ticking = False

    def destroy(self):
        if self.callback_handle is not None:
            unreal.unregister_slate_post_tick_callback(self.callback_handle)
            self.callback_handle = None
        _active_ticks.discard(self)


def tick(seconds=0.0, *, stop_on_error=False):
    """在 Slate post-tick 上反复执行，stop_on_error=True 时遇到异常停止。

    @tick / @tick()：每帧一次。
    @tick(0.5)：每隔约 0.5 秒一次。
    调用立刻返回 TickRunner；runner.destroy() 取消。
    用 Slate 每帧回调，不用 ticker delay=0（会在同一帧里空转）。
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            runner = TickRunner(func, args, kwargs, seconds, stop_on_error=stop_on_error)
            runner.start()
            return runner

        return wrapper

    if callable(seconds):
        func = seconds
        seconds = 0.0
        return decorator(func)

    return decorator


def asynctask(func=None, *, callback=None):
    """函数装饰器，可在内部使用 yield（秒数）延迟执行。

    yield：下一帧再继续；yield 0.5：0.5 秒后再继续。
    无 yield 时当普通函数立刻跑完并返回原结果。
    @asynctask(callback=fn)：正常结束时调用 fn(返回值)。
    提前 destroy() 或运行中崩溃不会调用 callback。
    可 yield from @asyncthread 函数：result = yield from work()。
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            gen = fn(*args, **kwargs)
            if not hasattr(gen, '__next__'):
                if callback:
                    try:
                        callback(gen)
                    except Exception as e:
                        warn(f"异步任务【{fn.__name__}】callback 崩溃", e)
                return gen
            runner = AsyncTaskRunner(gen, fn.__name__, on_done=callback)
            runner.start()
            return runner

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator


def until(find, timeout=5.0, step=0.1, delay=0.1, label=''):
    """生成器。在 @asynctask 里 yield from。先等 delay 秒，再调用 find()。
    未找到时再等 step 秒后重试。find()返回有效对象时结束并返回它。超时则throw。
    """
    if not math.isfinite(step) or step <= 0:
        raise ValueError('until requires a finite step > 0')
    elapsed = 0.0
    label = label or getattr(find, '__name__', '目标')
    if delay:
        yield delay
    while True:
        found = find()
        if found:
            if not isinstance(found, unreal.Object) or is_valid(found):
                return found
        if elapsed >= timeout:
            throw(f'{timeout:g}秒内未返回{label}')
        yield step
        elapsed += step


class ThreadRunner:
    """thread 句柄；destroy() 只取消 callback / 轮询，子线程仍会跑完。

    用 Slate post-tick 轮询 Future.done()。不可用 register_ticker_callback(delay=0)：
    同一 Tick 里会空转占 GIL，子线程无法 set_result。
    """

    __slots__ = ('future', 'func_name', 'on_done', 'result', 'cancelled', 'callback_handle',
                 'done', 'error', 'callback_error')

    def __init__(self, future, func_name, on_done=None):
        self.future = future
        self.done = False
        self.error = self.callback_error = None
        self.func_name = func_name
        self.on_done = on_done
        self.result = None
        self.cancelled = False
        self.callback_handle = None

    def start(self):
        _active_threads.add(self)
        if self.future.done():
            self._collect()
            return
        self.callback_handle = unreal.register_slate_post_tick_callback(self._tick)

    def _tick(self, _delta_time):
        if self.done or not self.future.done():
            return
        self._collect()

    def _collect(self):
        if self.done:
            return
        self.done = True
        try:
            result = self.future.result()
        except Exception as e:
            self.error = f'{type(e).__name__}: {e}'
            warn(f"线程任务【{self.func_name}】运行时崩溃", e)
            self.destroy()
            return
        self._finish(result)

    def _finish(self, result):
        self.result = result
        cb = self.on_done
        self.destroy()
        if not cb:
            return
        try:
            cb(result)
        except Exception as e:
            self.callback_error = f'{type(e).__name__}: {e}'
            warn(f"线程任务【{self.func_name}】callback 崩溃", e)

    def destroy(self):
        if not self.done:
            self.done = self.cancelled = True
        if self.callback_handle is not None:
            unreal.unregister_slate_post_tick_callback(self.callback_handle)
            self.callback_handle = None
        _active_threads.discard(self)


def thread(func=None, *, callback=None):
    """函数装饰器，在子线程中运行原函数。

    子线程禁止调用 unreal.*（仅标准库 / numpy 等）。
    调用立刻启动线程并返回 ThreadRunner，不 join。
    需要「调用即跑、callback 收结果」时用本装饰器，不要用 @asyncthread。
    @thread(callback=fn)：任务在主线程正常结束时调用 fn(返回值)。
    提前 destroy() 或运行中崩溃不会调用 callback。
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            future = _submit_thread(fn, args, kwargs)
            runner = ThreadRunner(future, fn.__name__, on_done=callback)
            runner.start()
            return runner

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator


def asyncthread(func=None, *, step=0):
    """将函数放到后台线程执行，配合 asynctask 使用。

    调用后返回生成器，首次迭代才启动线程。用 yield from 等待结果，
    等待期间按 step 秒轮询；step 为 0 时每帧轮询。线程中的异常会传给调用方。

    @asynctask
    def task():
        result = yield from work()

    后台函数不能调用 unreal API。"""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            future = _submit_thread(fn, args, kwargs)
            while not future.done():
                yield step
            return future.result()

        return wrapper

    if func is not None:
        return decorator(func)
    return decorator


