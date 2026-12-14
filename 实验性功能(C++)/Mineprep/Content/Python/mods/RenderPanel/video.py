"""后台视频编码与图片转码：沿用现有异步任务，渲染与进程占用分别管理。"""
import json
from pathlib import Path
import re
import shutil
import subprocess
from secrets import token_hex

import mineprep
import unreal
from mineprep import i18n

from . import encoding, gpu, ops, render_cache


SOURCE_KEYS = ('fps', 'custom_fps', 'sequence_rate', 'stereo', 'stereo_format', 'vr', 'hdr',
               'color', 'color_mode', 'audio', 'name')


def prepare(state, config, backend, output_dir):
    s = state['settings']
    folder = 'RenderPanelStill' if s.get('single_frame') else 'RenderPanelImages' if s['video'] == 0 else 'RenderPanelVideo'
    cache = render_cache.new_path(s['project_dir'], folder)
    if folder == 'RenderPanelVideo':
        cache.mkdir(parents=True)
        source = {k: s[k] for k in SOURCE_KEYS if k in s}
        (cache / 'source.json').write_text(json.dumps(source, ensure_ascii=False, indent=2), encoding='utf-8')
    state.update(cache_dir=str(cache), output_dir=output_dir,
                 output_key=tuple(part.casefold() for part in encoding.output_name(s['name'])),
                 background_still=bool(s.get('single_frame')))
    ops._background[id(state)] = state
    if backend == 'MRG':
        output = config.get_nodes_for_branch(unreal.MovieGraphGlobalOutputSettingNode, 'Globals')[0]
        ops._set(output, bOverride_OutputDirectory=True, OutputDirectory=unreal.DirectoryPath(str(cache)))
    else:
        output = config.find_setting_by_class(unreal.MoviePipelineOutputSetting)
        ops._set(output, OutputDirectory=unreal.DirectoryPath(str(cache)))


def ffmpeg_path(settings):
    from . import hdr
    return str(settings.get('ffmpeg_path', '')).strip().strip('"') or hdr._context(None)['ffmpeg']


def acquire(state, notice):
    """视频和图片转码共用后台进程名额。"""
    from . import batch
    state.update(phase='等待编码', encoding_started=False)
    while sum(job.get('encoding_started', False) for job in ops._background.values()) >= ops.MAX_BACKGROUND_ENCODERS:
        notice.stage('等待编码')
        yield 0.1
    state.update(phase='后台编码中' if state.get('render_released') else '编码中', encoding_started=True)
    batch._changed()


def run(state, jobs):
    """jobs 为 (argv, output_file)；最多两个 FFmpeg，同时仍允许一项 MRQ 渲染。"""
    from . import batch, hdr
    title = 'Filmic HDR 视频编码' if state.get('filmic') else '图片转码' if state.get('settings', {}).get('video') == 0 else '视频编码'
    if state.get('settings', {}).get('name'):
        title += ' · ' + state['settings']['name']
    notice = hdr._ProcessingNotice(title)
    success = False
    try:
        yield from acquire(state, notice)
        cache = Path(state['cache_dir'])
        cache.mkdir(parents=True, exist_ok=True)
        cache.joinpath('encode_commands.json').write_text(json.dumps(
            [args for args, _ in jobs], ensure_ascii=False, indent=2), encoding='utf-8')
        encoded = []
        for index, (args, output) in enumerate(jobs):
            output = Path(output)
            output.parent.mkdir(parents=True, exist_ok=True)
            unreal.log(subprocess.list2cmdline(args))
            log = cache / ('encode.log' if state.get('filmic') else f'encode_{index}.log')
            yield from hdr._run_process(args, log, title, notice=notice)
            outputs = [output]
            if '%04d' in str(output):
                start_at = [i for i, arg in enumerate(args) if arg == '-start_number'][-1]
                start = int(args[start_at + 1])
                count = int(args[args.index('-frames:v') + 1])
                outputs = [Path(str(output).replace('%04d', f'{frame:04d}')) for frame in range(start, start + count)]
            if not all(path.is_file() and path.stat().st_size for path in outputs):
                raise RuntimeError(f'编码未生成有效输出：{output}')
            encoded.extend(str(path) for path in outputs)
        state['encoded_files'] = encoded
        success = state['success']
        return True
    except hdr._ProcessingCancelled:
        state.update(success=False, cancelled=True)
        return False
    finally:
        state['encoding_started'] = False
        notice.finish(success)
        batch._changed()


def commands(s, files, ffmpeg, output_dir, *, partial=False):
    """根据本次回调的实际帧序列生成各通道命令，不扫描上一次的图片。"""
    groups = {}
    audio = [str(Path(path)) for path in files if Path(path).suffix.lower() == '.wav']
    for value in files:
        path = Path(value)
        match = re.match(r'^(.*\.)(-?\d+)((?:_[^.]*)?\.(exr|png|jpe?g))$', path.name, re.I)
        if not match:
            continue
        prefix, frame, suffix, extension = match.groups()
        key = str(path.parent / (prefix + '%04d' + suffix))
        groups.setdefault(key, dict(prefix=prefix, suffix=suffix, extension=extension.lower(), frames=[]))['frames'].append(int(frame))
    # 同一通道多格式时优先 EXR，其次 PNG/JPEG，与旧命令一致。
    selected = {}
    for pattern, group in sorted(groups.items(), key=lambda pair: ({'exr': 0, 'png': 1}.get(pair[1]['extension'], 2), pair[0])):
        selected.setdefault(str(Path(pattern).with_suffix('')), (pattern, group))
    if encoding.is_panoramic_separate(s) or encoding.is_flat_stereo_ndisplay(s):
        for pattern, group in selected.values():
            eye = re.search(r'_nDisplayLit_([LR])$', Path(pattern).stem)
            if not eye:
                raise RuntimeError('无法识别双眼序列：' + pattern)
            peer = str(Path(pattern).with_suffix(''))[:-1] + ('R' if eye[1] == 'L' else 'L') + Path(pattern).suffix
            if partial:
                if peer not in groups:
                    return []
                common = set(groups[peer]['frames']).intersection(group['frames'])
                if not common:
                    return []
                group['frames'] = sorted(common)
            elif peer not in groups or set(groups[peer]['frames']) != set(group['frames']):
                raise RuntimeError('左右眼图片缺失或帧范围不一致')
    jobs = []
    for _, (pattern, group) in selected.items():
        flat = encoding.is_flat_stereo_ndisplay(s)
        pano_sep = encoding.is_panoramic_separate(s)
        merge = flat and s['stereo_format'] != 0 and '_nDisplayLit_' in pattern
        if merge and '_nDisplayLit_R' in pattern:
            continue
        frames = sorted(set(group['frames']))
        if partial:
            # Stop at the first gap. Do not compress time or desynchronize the eyes.
            for i, frame in enumerate(frames):
                if frame != frames[0] + i:
                    frames = frames[:i]
                    break
        elif frames != list(range(frames[0], frames[-1] + 1)):
            raise RuntimeError(f'图片帧不连续：{pattern}')
        stem = group['prefix'].rstrip('.') + group['suffix'].rsplit('.', 1)[0]
        if flat or pano_sep:
            stem = stem.replace('_nDisplayLit_L', '' if merge else '_L').replace('_nDisplayLit_R', '_R')
        if partial:
            stem += '_partial'
        image = s['video'] != 1
        include_audio = not image and s['audio'] == 1
        extension = s['image_transcode'].lower() if image else 'mov' if s['codec'] == 3 else s['container'].lower()
        output = Path(output_dir) / (stem + ('.%04d' if image and extension == 'png' else '') + '.' + extension)
        # Keep the original stereo mode for encoder routing and frame-packing metadata.
        values = dict(s, container=extension,
                      image_formats={'exr': 4, 'png': 1}.get(group['extension'], 2))
        if include_audio and not audio:
            raise RuntimeError('本次渲染没有生成请求的视频音频输入')
        inputs = [pattern]
        if merge:
            inputs.append(pattern.replace('_nDisplayLit_L.', '_nDisplayLit_R.'))
        args = encoding.encode_args(values, inputs, [output], audio=audio[0] if include_audio else None,
                                    start=frames[0], count=len(frames))
        jobs.append(([ffmpeg, *args], output))
    if partial and any(path.exists() for _, path in jobs):
        # Both eyes must get the same take number, even if only one file exists.
        take = 2
        while True:
            paths = [path.with_stem(f'{path.stem}_{take:02d}') for _, path in jobs]
            if not any(path.exists() for path in paths):
                return [([*args[:-1], str(path)], path) for (args, _), path in zip(jobs, paths)]
            take += 1
    return jobs


def reencode(cache, settings):
    """Use current codec settings and cached source metadata, never a saved command line."""
    ops._idle_subsystem()
    runtime = ops._runtime_settings()
    if cache not in render_cache.jobs(runtime['project_dir']) or ops._background:
        raise RuntimeError(i18n('请在渲染和编码结束后刷新缓存。', 'Refresh the cache once rendering and encoding finish.'))
    source = json.loads((cache / 'source.json').read_text(encoding='utf-8'))
    s = dict(settings, **runtime, video=1, single_frame=False)
    s.update({k: source[k] for k in SOURCE_KEYS if k in source})
    files = [p for p in cache.iterdir() if p.is_file() and not p.is_symlink() and p.stat().st_size]
    s['audio'] = int(settings['audio'] and any(p.suffix.lower() == '.wav' for p in files))
    folder = Path(s['project_dir']) / 'Saved' / 'MovieRenders' / 'Recovered' / token_hex(4)
    state = dict(settings=s, cache_dir=str(cache), success=True)
    ops._active = state
    try:
        state['task'] = _reencode_task(state, files, folder)
        return state['task']
    except Exception:
        ops._active = None
        raise


@mineprep.asynctask
def _reencode_task(state, files, folder):
    try:
        folder.mkdir(parents=True)
        if (yield from _encode_files(state, state['settings'], files, folder, True)):
            ops._finish(state['settings'], str(folder), True, refresh=False)
        return state.get('encoded_files', [])
    finally:
        ops._release_task(state)


def _encode_files(state, s, files, folder, partial):
    executable = ffmpeg_path(s)
    auto = s['video'] and s.get('hardware') == 'auto'
    if auto:
        device = yield from gpu.resolve(executable, s)
        s = dict(s, hardware=device)
    jobs = commands(s, files, executable, folder, partial=partial)
    if not jobs:
        if state['success']:
            raise RuntimeError(i18n('缓存中没有可用的连续帧。', 'No usable frames in this cache.'))
        return False
    try:
        return (yield from run(state, jobs))
    except RuntimeError as exc:
        detail = str(exc).lower()
        if not auto or not device or not any(token in detail for token in (
                'error while opening encoder', 'error opening encoder', 'failed to open encoder',
                'no capable devices', 'openencodesessionex failed', 'initializeencoder failed',
                'failed to initialise vaapi', 'error initializing an internal mfx session')):
            raise
        mineprep.warn(i18n('硬件编码器初始化失败，用原图重试 CPU 编码。',
                          'Hardware encoder initialization failed. Retrying on CPU.'))
        jobs = commands(dict(s, hardware=0), files, executable, folder, partial=partial)
        return (yield from run(state, jobs))


def encode(state):
    s = state['settings']
    files = state.get('output_files', [])
    partial = False
    if not state['success'] and s['video'] == 1:
        # Closing PIE can omit the current shot from the final delegate. Only inspect
        # this job's directory after the executor has finished flushing writes.
        cache = Path(state['cache_dir'])
        files = [p for p in cache.iterdir() if p.is_file() and p.stat().st_size] if cache.is_dir() else []
        partial = True
        if s['audio'] and not any(p.suffix.lower() == '.wav' for p in files):
            s = dict(s, audio=0)
            unreal.log_warning('RenderPanel: no WAV after interruption, exporting silent preview.')
    if not (yield from _encode_files(state, s, files, state['output_dir'], partial)):
        return
    # 只有整个编码成功后才发布／删除本次原图。取消后的部分视频保留缓存。
    if state['success']:
        cache = Path(state['cache_dir'])
        publish_sources(state)
        shutil.rmtree(cache)


def publish_sources(state):
    """保留原图时搬回原目录，但不能覆盖刚完成的同名转码结果。"""
    if state['settings']['delete_source'] == 1:
        return
    cache = Path(state['cache_dir'])
    converted = {Path(path) for path in state.get('converted_files', []) + state.get('encoded_files', [])}
    for value in state.get('output_files', []):
        source = Path(value)
        target = Path(state['output_dir']) / source.relative_to(cache)
        if target not in converted:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)
