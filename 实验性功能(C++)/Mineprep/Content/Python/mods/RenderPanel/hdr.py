"""Ultra HDR 增益图 JPG 渲染与合成：优先 C++ Filmic MRG 单次双分支，无 C++ 时自动回退纯 Python 双次渲染，统一由 FFmpeg 9.1 单命令输出。"""
import math
from pathlib import Path
import shutil
import subprocess
import sys
from secrets import token_hex

import mineprep
import unreal
from mineprep import i18n

from . import encoding, ops, render_cache

DEFAULT_PEAK_NITS = 1000.0
DEFAULT_PAPER_WHITE_NITS = 203.0


def has_filmic_mrg():
    """检测 Mineprep C++ Filmic HDR MRG 节点是否可用。"""
    return getattr(unreal, 'MovieGraphFilmicHDRRenderPassNode', None) is not None


def _can_use_filmic_mrg(settings):
    return (has_filmic_mrg()
            and not any(settings.get(key) == 1 for key in ('vr', 'stereo', 'layers')))


def _qscale(quality):
    # FFmpeg MJPEG 的 qscale 越小画质越高：1 为最高质量，31 为最低质量
    return str(round(1 + (100 - int(quality)) * 30 / 99))


def _context(options=None):
    options = dict(options or {})
    quality = int(options.get('hdr_quality', options.get('quality', 98)))
    sdr_quality = int(options.get('sdr_quality', 100))
    if not 1 <= quality <= 100 or not 1 <= sdr_quality <= 100:
        raise ValueError(i18n('SDR 和 HDR 质量必须在 1～100 之间'))
    peak_nits = float(options.get('peak_nits', DEFAULT_PEAK_NITS))
    paper_white_nits = float(options.get('paper_white_nits', DEFAULT_PAPER_WHITE_NITS))
    if not math.isfinite(peak_nits) or not 203 <= peak_nits <= 10000:
        raise ValueError(i18n('增益图 HDR 峰值须在 203～10000 nit 之间',
                              'Gainmap peak must be between 203 and 10000 nits.'))
    if not math.isfinite(paper_white_nits) or not 0 < paper_white_nits <= peak_nits:
        raise ValueError(i18n('参考白须为正数且不超过峰值',
                              'Paper white must be positive and no greater than the peak.'))
    mode = str(options.get('gainmap_mode', 'luma'))
    if mode not in ('luma', 'rgb', 'maxrgb'):
        raise ValueError(i18n('不支持的增益图模式：{mode}', 'Unsupported gainmap mode: {mode}').format(mode=mode))
    prefs = ops._preferences()
    platform = unreal.GameplayStatics.get_platform_name()
    folder = {'Windows': 'Win64', 'Mac': 'Mac', 'Linux': 'Linux'}[platform]
    tools = Path(mineprep.paths.mineprep) / 'Render' / 'ffmpeg' / folder
    suffix = '.exe' if platform == 'Windows' else ''
    project = Path(unreal.Paths.project_dir()).resolve()
    return dict(quality=quality, sdr_quality=sdr_quality,
                peak_nits=peak_nits, paper_white_nits=paper_white_nits, mode=mode,
                ffmpeg=str(prefs.get('ffmpeg_path', '')).strip().strip('"') or str(tools / ('ffmpeg' + suffix)),
                cache_dir=str(render_cache.new_path(project, 'RenderPanelHDR')),
                project_dir=str(project),
                open_after=str(prefs.get('open_file_after_render', 'false')).lower() == 'true',
                finish_sound=prefs.get('render_finish_sound', ''))


def capture_settings(options=None, *, settings=None, frame=None):
    """采集 HDR 增益图渲染参数；不切换旧控件，也不保存或提交渲染。"""
    quality = _context(options)
    s = dict(settings) if settings is not None else ops.capture_settings()
    s.update(width=int(s['width']), height=int(s['height']),
             warmup=int(s['warmup']),
             sdr_quality=quality['sdr_quality'], hdr_quality=quality['quality'],
             peak_nits=quality['peak_nits'], paper_white_nits=quality['paper_white_nits'],
             gainmap_mode=quality['mode'])
    if min(s['width'], s['height']) < 2 or s['warmup'] < 0:
        raise ValueError(i18n('HDR 图片宽高至少为 2，暖场帧数不能为负数'))
    if settings is not None:
        reason = ops.schema.hdr_gainmap_unsupported_reason(s)
        if reason:
            raise ValueError(reason)
    s['frame'] = ops.current_frame(s) if frame is None else int(frame)
    return s


def _stage_settings(settings, stage):
    if stage not in ('SDR', 'HDR'):
        raise ValueError(i18n('请选择 SDR 或 HDR 阶段'))
    return ops.schema.apply_color_mode(dict(settings), 'ocio_hdr' if stage == 'HDR' else 'srgb')


def build_still_config(settings, stage, cache_dir):
    """预览纯 Python 回退的单次 MRQ 图片配置；不触发旧面板事件，不生成配置资产。"""
    is_hdr = stage == 'HDR'
    s = dict(_stage_settings(settings, stage), image_formats=4 if is_hdr else 1,
             warmup=int(settings['warmup']) + 20, engine_warmup=None, render_warmup=None, render_warmup_frames=None,
             video=0, audio=0, delete_source=0, image_transcode='No',
             vr=0, stereo=0, layers=0, custom_fps=0)
    config, _ = ops.build_config(s)
    folder = str(Path(cache_dir) / stage)
    output = config.find_setting_by_class(unreal.MoviePipelineOutputSetting)
    ops._set(output, OutputDirectory=unreal.DirectoryPath(folder),
             FileNameFormat=stage + '.{frame_number}', ZeroPadFrameNumbers=4, FrameNumberOffset=0,
             bUseCustomPlaybackRange=True, CustomStartFrame=s['frame'], CustomEndFrame=s['frame'] + 1)
    return config, folder


def gainmap_args(ffmpeg, sdr_path, hdr_path, output_file, *,
                 sdr_quality=100, hdr_quality=98,
                 peak_nits=DEFAULT_PEAK_NITS, paper_white_nits=DEFAULT_PAPER_WHITE_NITS,
                 mode='luma'):
    """构建 FFmpeg 9.1 单命令增益图合成参数（ISO 21496-1 + Ultra HDR XMP）。"""
    if mode not in ('luma', 'rgb', 'maxrgb'):
        raise ValueError(i18n('不支持的增益图模式：{mode}', 'Unsupported gainmap mode: {mode}').format(mode=mode))
    # EXR 解码为 gbrapf16le 且默认标为 linear，须先 setparams 再 format=gbrpf32le 以避开半浮点 alpha 预乘报错。
    xmp = 'true' if mode in ('luma', 'maxrgb') else 'auto'
    gain_tail = ',format=yuvj420p[gain]' if mode == 'rgb' else '[gain]'
    graph = (
        '[0:v]format=rgb24,setparams=color_primaries=bt709:color_trc=iec61966-2-1:colorspace=gbr:range=full,'
        'split[sdr_raw][base];'
        '[sdr_raw]format=yuvj420p[sdr];'
        '[1:v]setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=gbr:range=full,'
        'format=gbrpf32le[hdr];'
        f'[base][hdr]gainmap=mode={mode}:base_nits={paper_white_nits:g}:alt_nits={peak_nits:g}{gain_tail}'
    )
    return [
        str(ffmpeg), '-hide_banner', '-y', '-loglevel', 'error',
        '-i', str(sdr_path), '-i', str(hdr_path),
        '-filter_complex', graph,
        '-map', '[sdr]', '-map', '[gain]', '-frames:v', '1',
        '-c:v', 'mjpeg',
        '-q:v:0', _qscale(sdr_quality), '-qmin:v:0', '1',
        '-q:v:1', _qscale(hdr_quality), '-qmin:v:1', '1',
        '-xmp_gain_map', xmp,
        '-stream_group', 'type=gain_map:st=0:st=1:el_index=1',
        '-f', 'jpeg_mpf', str(output_file),
    ]


def _publish_file(source, target):
    """原子替换目标文件；跨盘时先复制到目标同目录临时文件再替换，避免 WinError 17。"""
    source, target = Path(source), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        source.replace(target)
    except OSError:
        staged = target.with_name(target.name + '.' + token_hex(4) + '.tmp')
        try:
            shutil.copy2(source, staged)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
        source.unlink(missing_ok=True)


def _image_size(path):
    from PIL import Image
    with Image.open(path) as image:
        return image.size


class _ProcessingCancelled(Exception):
    pass


class _ProcessingNotice:
    """One notification shared by an operation's external processing stages."""
    def __init__(self, title):
        self.started = self.finished = self.cancelled = False
        self.result = self.process = None
        self.text = str(title)
        self.task = mineprep.show_editor_task(title, begin=self._begin, cancel=self._cancel)

    def _begin(self, task):
        self.task = task
        self.started = True
        if self.result is not None:
            self.finish(self.result)
        else:
            task.set_task_notification_text(self.text)

    def _cancel(self, task):
        self.cancelled = self.finished = True
        if self.process is not None and self.process.poll() is None:
            self.process.kill()

    def stage(self, label):
        if self.cancelled:
            raise _ProcessingCancelled()
        self.text = str(label)
        if self.started and not self.finished:
            self.task.set_task_notification_text(self.text)

    def finish(self, success):
        self.result = bool(success)
        if self.started and not self.finished:
            self.finished = True
            self.task.finish_executing_task(self.result)


def _run_process(args, log_path, label, *, notice=None):
    """将子进程输出重定向到日志文件并按帧轮询等待退出，避免管道缓冲区死锁。"""
    kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
    if notice:
        notice.stage(label)
    with Path(log_path).open('wb') as log:
        process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        if notice:
            notice.process = process
        try:
            while process.poll() is None:
                yield 0.1
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if notice:
                notice.process = None
    if notice and notice.cancelled:
        raise _ProcessingCancelled()
    if process.returncode:
        detail = Path(log_path).read_bytes().decode('utf-8', errors='replace')[-3000:]
        raise RuntimeError(i18n('{label}失败（退出码 {returncode}）：{detail}\n日志：{log_path}').format(
            label=str(label), returncode=str(process.returncode), detail=str(detail), log_path=str(log_path)))


def _start(s, subsystem=None, *, render=False, notify=True, on_done=None):
    if not Path(s['ffmpeg']).is_file():
        raise RuntimeError(i18n('找不到 {key}：{value}').format(key='ffmpeg', value=str(s['ffmpeg'])))
    state = {'finished': False, 'success': True, 'fatal': False, 'errors': [], 'notify': notify}
    ops._active = state
    try:
        task = _task(s, state, subsystem, render=render)
        state['task'] = task
        if on_done:
            task.on_done = on_done
        return task
    except Exception:
        ops._active = None
        raise


def render_gainmap(options=None, *, on_done=None, notify=True):
    """渲染当前帧为 Ultra HDR 增益图 JPG（C++ Filmic MRG 优先，无 C++ 时自动回退纯 Python 双次渲染）。"""
    ops._idle_subsystem()
    return _start_pair(capture_settings(options), on_done=on_done, notify=notify)


# 保留旧入口别名，兼容旧蓝图面板按钮与已有脚本调用。
render_current_frame = render_gainmap
render_current_frame_twice = render_gainmap


def _start_pair(settings, *, on_done=None, notify=True, owner=None):
    reason = ops.schema.hdr_gainmap_unsupported_reason(settings)
    if reason:
        raise ValueError(reason)
    subsystem = ops._idle_subsystem(owner)
    render_settings = ops.prepare_settings(settings)
    s = _context(settings)
    folder, stem = encoding.output_name(settings['name'])
    s.update(render_settings=render_settings,
             width=int(settings['width']), height=int(settings['height']),
             stem=stem,
             output_file=str(Path(s['project_dir']) / 'Saved/MovieRenders' / folder / (stem + '_Gainmap.jpg')))
    return _start(s, subsystem, render=True, notify=notify, on_done=on_done)


def _render_filmic_mrg(s, state, subsystem):
    """首选路径：使用 C++ Filmic HDR MRG 节点在单次 PIE 中同时输出 SDR PNG 与 PQ EXR。"""
    from . import batch, native_hdr
    settings = s['render_settings']
    cache = Path(s['cache_dir'])
    if not unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True):
        raise RuntimeError(i18n('保存地图／资源失败，未提交任务'))
    graph_settings = dict(
        settings,
        width=s['width'], height=s['height'],
        frame=int(settings['frame']),
        output_dir=str(cache),
        stem=s['stem'],
        peak_nits=s['peak_nits'],
        paper_white_nits=s['paper_white_nits'],
    )
    graph = native_hdr._gainmap_graph(graph_settings)
    sequence = ops._sequence(settings['sequence'])
    state['phase'] = str(i18n('Filmic SDR/HDR 渲染中', 'Filmic SDR/HDR rendering'))
    batch._changed()
    part = dict(finished=False, success=False, fatal=False, errors=[], settings=settings)
    yield from ops._render_config(part, subsystem, graph, sequence, backend='MRG')
    state['success'] = state['success'] and part['success']
    state['errors'].extend(part['errors'])
    if not part['success']:
        return False
    yield 0
    for branch, extension in (('SDR', 'png'), ('HDR', 'exr')):
        images = list(cache.glob(s['stem'] + '.' + branch + '.*.' + extension))
        if len(images) != 1 or images[0].stat().st_size == 0:
            raise RuntimeError(i18n('{stage} 未生成唯一有效图片：{folder}').format(stage=branch, folder=str(cache)))
        s[branch.lower() + '_path'] = str(images[0])
    return True


def _render_pair_fallback(s, state, subsystem):
    """纯 Python 回退：直接切换导播台 HDR渲染 属性，按 SDR → HDR 执行两次私有队列 MRQ 渲染（不依赖旧面板 UI）。"""
    from . import batch
    director = ops._director() or mineprep.BPLib('导播台')
    previous_hdr = director.get_editor_property('HDR渲染') if director else None
    if not unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True):
        raise RuntimeError(i18n('保存地图／资源失败，未提交任务'))
    settings = s['render_settings']
    sequence = ops._sequence(settings['sequence'])
    try:
        for stage, mode, extension in (('SDR', 0, 'png'), ('HDR', 1, 'exr')):
            state['phase'] = str(i18n('{stage} 图片渲染').format(stage=stage))
            batch._changed()
            if director:
                # PIE 中的后期蓝图读取导播台 HDR渲染 变量以切换 HDR 校色。
                director.set_editor_property('HDR渲染', unreal.CheckBoxState.CHECKED if mode else unreal.CheckBoxState.UNCHECKED)
            yield 0
            config, folder = build_still_config(settings, stage, s['cache_dir'])
            part = dict(finished=False, success=False, fatal=False, errors=[], settings=_stage_settings(settings, stage))
            yield from ops._render_config(part, subsystem, config, sequence)
            state['success'] = state['success'] and part['success']
            state['errors'].extend(part['errors'])
            images = list(Path(folder).glob('*.' + extension))
            if len(images) != 1 or images[0].stat().st_size == 0:
                if part['success']:
                    raise RuntimeError(i18n('{stage} 未生成唯一有效图片：{folder}').format(stage=stage, folder=str(folder)))
                return False
            s[stage.lower() + '_path'] = str(images[0])
            if stage == 'SDR' and not part['success']:
                return False  # 用户取消后不再提交第二次渲染。
            yield 0
        return True
    finally:
        if director and previous_hdr is not None:
            try:
                director.set_editor_property('HDR渲染', previous_hdr)
                director.call_method('刷新状态', ())
            except Exception as exc:
                state['success'] = False
                state['errors'].append(str(i18n('恢复导播台状态失败：{error}', 'Failed to restore director state: {error}').format(error=str(exc))))
                mineprep.warn(state['errors'][-1])


def compose_images(sdr_path, hdr_path, output_file, options=None, *, on_done=None, notify=True):
    """将已有的 SDR 图片与 PQ/Rec.2020 HDR 图片合成为 Ultra HDR 增益图 JPG（单条 FFmpeg 9.1 命令）。"""
    ops._idle_subsystem()
    s = _context(options)
    sdr_resolved = Path(sdr_path).resolve()
    hdr_resolved = Path(hdr_path).resolve()
    output_resolved = Path(output_file).resolve()
    s.update(sdr_path=str(sdr_resolved), hdr_path=str(hdr_resolved), output_file=str(output_resolved))
    for key in ('sdr_path', 'hdr_path'):
        if not Path(s[key]).is_file():
            raise ValueError(i18n('找不到输入图片：{value}').format(value=str(s[key])))
    if output_resolved in (sdr_resolved, hdr_resolved):
        raise ValueError(i18n('输出 JPG 路径不能与输入图片相同',
                              'The output JPEG must have a different path from the inputs.'))
    w, h = _image_size(s['sdr_path'])
    s.update(width=w, height=h)
    if min(w, h) < 2:
        raise ValueError(i18n('SDR 图片宽高至少为 2'))
    return _start(s, notify=notify, on_done=on_done)


@mineprep.asynctask
def _task(s, state, subsystem, *, render=False):
    from . import batch
    cache = Path(s['cache_dir'])
    output = Path(s['output_file'])
    notice = None
    processing_success = False
    try:
        yield 0  # 先退出按钮回调，下一帧再开始执行渲染或外部转换进程
        if subsystem and subsystem.is_rendering():
            raise RuntimeError(i18n('另一个 MRQ 任务已启动，本次提交已停止'))
        cache.mkdir(parents=True, exist_ok=True)
        if render:
            if _can_use_filmic_mrg(s['render_settings']):
                ready = yield from _render_filmic_mrg(s, state, subsystem)
            else:
                if not has_filmic_mrg():
                    mineprep.prints(i18n('未检测到 C++ Filmic HDR 节点，已自动回退为纯 Python 双次渲染',
                                         'C++ Filmic HDR node not found; falling back to pure-Python two-pass rendering'))
                ready = yield from _render_pair_fallback(s, state, subsystem)
            if not ready:
                mineprep.prints(i18n('HDR 渲染未完成；本次缓存：{cache}',
                                     'HDR render incomplete; cache kept at: {cache}').format(cache=str(cache)))
                return dict(success=False, output_file=None, output_dir=str(output.parent),
                            errors=state['errors'], cache_dir=str(cache))
        state['phase'] = str(i18n('HDR JPG 合成'))
        batch._changed()
        notice = _ProcessingNotice(i18n('HDR 增益图合成'))
        result = cache / 'result.jpg'
        args = gainmap_args(
            s['ffmpeg'], s['sdr_path'], s['hdr_path'], result,
            sdr_quality=s['sdr_quality'], hdr_quality=s['quality'],
            peak_nits=s['peak_nits'], paper_white_nits=s['paper_white_nits'],
            mode=s['mode'],
        )
        yield from _run_process(args, cache / 'gainmap.log', i18n('HDR 增益图合成'), notice=notice)
        if not result.is_file() or not result.stat().st_size or _image_size(result) != (s['width'], s['height']):
            raise RuntimeError(i18n('HDR JPG 输出尺寸不符：{result}').format(result=str(result)))
        _publish_file(result, output)  # 合成完毕后再替换目标文件，支持跨盘原子替换
        processing_success = state['success']
        notice.finish(processing_success)
        if not state['success']:
            mineprep.prints(i18n('已生成 HDR JPG，但渲染未完整完成：{output}').format(output=str(output)))
        try:
            if state['notify']:
                ops._finish(s, str(output.parent), state['success'], label=i18n('HDR JPG 合成完成'), refresh=False)
        except Exception as exc:
            mineprep.warn(i18n('HDR JPG 已生成，但结束处理失败：{exc}').format(exc=str(exc)))
        if state['success']:
            try:
                shutil.rmtree(cache)
            except OSError as exc:
                mineprep.warn(i18n('HDR JPG 已生成，但缓存清理失败：{exc}').format(exc=str(exc)))
        return dict(success=state['success'], output_file=str(output), errors=state['errors'],
                    output_dir=str(output.parent),
                    cache_dir=str(cache) if cache.exists() else None)
    except _ProcessingCancelled:
        state['success'] = False
        return dict(success=False, cancelled=True, output_file=None, output_dir=str(output.parent),
                    errors=state['errors'], cache_dir=str(cache))
    finally:
        try:
            if notice:
                notice.finish(processing_success)
        finally:
            ops._release_task(state)
