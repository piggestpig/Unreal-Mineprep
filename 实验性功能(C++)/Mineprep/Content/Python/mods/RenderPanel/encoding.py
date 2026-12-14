"""Build FFmpeg argument lists. Serialize only at the UE command-line boundary."""
import json
import re
import shlex
import sys
from pathlib import Path

# 保留独立 Python 的编码命令构建能力；只有引擎内需要本地化 Text。
if 'unreal' in sys.modules:
    from mineprep import i18n
else:
    def i18n(source, *texts, **languages):
        return source

TABLES = json.loads(Path(__file__).with_name('encoding_tables.json').read_text(encoding='utf-8'))
CODECS = ('H.264', 'H.265', 'AV1', 'ProRes')
HARDWARE = ('CPU', 'Nvidia', 'Intel', 'AMD', 'Apple', 'Vulkan')


def quote(value):
    value = str(value)
    if any(c in value for c in ('"', '\r', '\n', '\0')):
        raise ValueError(i18n('输出名称／路径不能包含双引号或控制字符'))
    return '"' + value + '"'


def output_name(text):
    """拆分相对子目录与文件主干名（行为与蓝图“解析文本框路径”一致）。"""
    text = str(text).replace('\\', '/').strip()
    quote(text)
    folder, separator, leaf = text.rpartition('/')
    stem, dot, extension = leaf.rpartition('.')
    if not dot or extension.lower() not in ('mp4', 'mov', 'mkv', 'avi', 'webm', 'png', 'jpg', 'jpeg', 'exr', 'avif', 'webp', 'gif', 'jxl'):
        stem = leaf
    if not stem or text.startswith('/') or re.match(r'^[A-Za-z]:', text) or '..' in text.split('/'):
        raise ValueError(i18n('输出名称须为非空的相对文件名，可包含子目录'))
    return (folder if separator else ''), stem


def uses_background(s):
    if s.get('background_encode') != 1:
        return False
    if s.get('video') == 1:
        return routing(s)['ffmpeg']
    return s.get('image_transcode', 'No') != 'No'


def _is_filmic_hdr(s):
    return str(s.get('color_mode') or '').strip().lower() == 'filmic_hdr'


def is_flat_stereo_ndisplay(s):
    """Windows/Linux 旧平面 3D（nDisplay 双视角独立输出，由 FFmpeg 合并或独立编码）。"""
    return int(s.get('stereo', 0)) == 1 and int(s.get('vr', 0)) == 0 and s.get('platform') in ('Windows', 'Linux')


def is_panoramic_separate(s):
    """PanoramicPass 立体独立双眼模式（vr=1 全景、vr=-1 平面 3D 或 Mac 立体，C++ 均输出 _nDisplayLit_L/R）。"""
    return (int(s.get('stereo', 0)) == 1 and int(s.get('stereo_format', 0)) == 0
            and (int(s.get('vr', 0)) in (-1, 1) or s.get('platform') == 'Mac'))


def video_stems(s, base):
    if s.get('stereo') == 1 and s.get('stereo_format') == 0:
        if routing(s)['native']:
            return (base + '_ndisplaylit_l', base + '_ndisplaylit_r')
        return (base + '_l', base + '_r')
    return (base,)


def routing(s):
    video = s['video'] == 1
    stereo = s['stereo'] == 1
    vr = s['vr']
    codec = s['codec']
    windows = s['platform'] == 'Windows'
    is_hdr = s['hdr'] == 1 or _is_filmic_hdr(s)
    # 平面立体走宏的 Unchecked 分支，全景立体走 Undetermined 分支
    transcode = codec in (0, 3) and video and (
        is_hdr or not windows or
        stereo and (s['stereo_format'] in (1, 2) or s['stereo_format'] == 3 and vr == 0 and windows))
    # 原生 MP4 编码器不支持 MOV 容器，选 MOV 时改走 FFmpeg
    if video and codec == 0 and s['container'].lower() != 'mp4':
        transcode = True
    native = video and codec in (0, 3) and not transcode
    ffmpeg = video and not native or not video and s['image_transcode'] != 'No'
    return {'native': native, 'ffmpeg': ffmpeg, 'transcode': transcode}


def supports_first_frame(s):
    if s.get('single_frame'):
        return False
    if s['video'] == 1:
        return routing(s)['ffmpeg']
    return s.get('image_transcode', 'No').lower() in ('gif', 'webp', 'avif', 'jxl')


def uses_file_list(s):
    # Managed output lets us retry hardware initialization without another UE render.
    if s.get('hardware') == 'auto' and s.get('video') and not s.get('single_frame') and routing(s)['ffmpeg']:
        return True
    return uses_background(s) or (s.get('first_frame', 'keep') != 'keep' and supports_first_frame(s))


def frame_rate(s):
    if not s.get('custom_fps') and s.get('sequence_rate'):
        n, d = s['sequence_rate']
        return f'{n}/{d}'
    return format(s['fps'], '.12g')


def first_frame_filter(mode, count):
    if mode == 'keep' or count == 1:
        return ''
    if mode not in ('skip', 'replace'):
        raise ValueError(i18n('未知的首帧处理方式', 'Unknown first-frame mode'))
    trim = 'trim=start_frame=1,setpts=PTS-STARTPTS'
    return trim + (',tpad=start=1:start_mode=clone' if mode == 'replace' else '')


def _options(s):
    """Only the legacy encoder table fragments need shell tokenization."""
    formats = s['image_formats']
    init = []
    filmic_hdr = _is_filmic_hdr(s)
    is_hdr = s['hdr'] == 1 or filmic_hdr
    linear = ''
    if filmic_hdr and formats & 12:
        # 全景 Filmic HDR 输出线性 scRGB (1.0=80 nits, Rec.709)，平面输出 Rec.2020 PQ
        if int(s.get('vr', 0)) == 1:
            linear = ('-vf "format=gbrpf32le,zscale=matrixin=gbr:transferin=linear:primariesin=bt709:'
                      'rangein=full:npl=80:primaries=bt2020:transfer=smpte2084:matrix=bt2020nc:'
                      'range=limited:dither=error_diffusion"')
        else:
            linear = ('-vf "format=gbrpf32le,zscale=matrixin=gbr:transferin=smpte2084:primariesin=bt2020:'
                      'rangein=full:primaries=bt2020:transfer=smpte2084:matrix=bt2020nc:'
                      'range=limited:dither=error_diffusion"')
    elif formats & 12 and not is_hdr and s['color'] == 0:
        linear = '-vf "zscale=tin=linear:pin=bt709:t=iec61966-2-1:p=bt709,format=rgba"'
    quality = s['quality']
    if s['video'] == 1:
        hardware = HARDWARE[s['hardware']]
        codec = CODECS[s['codec']]
        # Nvidia / Intel / AMD 显卡无硬件 ProRes 编码器，回退至 CPU 编码
        if codec == 'ProRes' and hardware in ('Nvidia', 'Intel', 'AMD'):
            hardware = 'CPU'
        encoder = TABLES['硬件到编码'][hardware + codec]
        # 修正旧编码表中无法被 FFmpeg 识别的 '- qp_i' 多余空格
        speed = TABLES['硬件到质量'][hardware + str(quality)].replace('- qp_i', '-qp_i')
        if codec == 'AV1' and hardware == 'CPU':
            speed = f'-preset {(8, 6, 5, 4)[quality]} -crf {(40, 32, 24, 18)[quality]}'
        if hardware == 'AMD':
            speed = f'-quality {("speed", "balanced", "quality", "quality")[quality]} -rc cqp -qp_i {(28, 23, 19, 16)[quality]} -qp_p {(28, 23, 19, 16)[quality]}'
        if codec == 'ProRes':
            speed = '-profile:v ' + str(quality + 1)
        depth = s['chroma']
        if codec == 'H.264':
            depth = depth.replace('10bit', '8bit').replace('12bit', '8bit')
        pixel = TABLES['硬件到pix_fmt'].get(hardware + depth)
        if codec == 'ProRes':
            pixel = '-vf "format=yuva444p10le,hwupload"' if hardware == 'Vulkan' else ''
        if pixel is None:
            raise ValueError(i18n('旧编码映射不支持 {hardware} / {depth}，请调整硬件或色度抽样').format(hardware=str(hardware), depth=str(depth)))
        hdr = TABLES['硬件到HDR'].get(hardware + codec, '') if is_hdr else ''
        if filmic_hdr and linear:
            hdr = (linear + ' ' + hdr).strip()
        elif not is_hdr:
            hdr = linear
        # SBS / TB 立体流且使用 libx265 时附带标准 frame-packing SEI
        if s['stereo'] == 1 and s['stereo_format'] in (1, 2) and hardware == 'CPU' and codec == 'H.265':
            fp = 3 if s['stereo_format'] == 1 else 4
            if '-x265-params "' in hdr:
                hdr = hdr.replace('-x265-params "', f'-x265-params "frame-packing={fp}:', 1)
            else:
                hdr = (hdr + f' -x265-params "frame-packing={fp}"').strip()
        if hardware == 'Vulkan':
            init = ['-init_hw_device', 'vulkan=vk:0']
        options = shlex.split(f'-vcodec {encoder} {speed} {hdr} {pixel}')
    else:
        kind = s['image_transcode'].lower()
        if filmic_hdr and int(s.get('vr', 0)) == 1:
            hdr = ('-vf "format=gbrpf32le,zscale=matrixin=gbr:transferin=linear:primariesin=bt709:'
                   'rangein=full:npl=80:primaries=bt2020:matrix=bt2020nc:transfer=smpte2084" '
                   '-color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc')
        elif is_hdr:
            hdr = ('-vf "zscale=primariesin=bt2020:primaries=bt2020:matrixin=bt2020nc:matrix=bt2020nc:'
                   'transferin=smpte2084:transfer=smpte2084" -color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc')
        else:
            hdr = linear
        if kind == 'png':
            if is_hdr:
                hdr = hdr.replace('transfer=smpte2084"', 'transfer=smpte2084,unpremultiply=inplace=1,format=rgba64be"')
            options = shlex.split(hdr) + ['-pix_fmt', 'rgba64be']
        elif kind == 'avif':
            crf = (50, 35, 20, 1)[quality]
            color_range = '-color_range tv' if is_hdr else ''
            options = shlex.split(hdr + ' ' + color_range) + ['-c:v', 'libsvtav1', '-crf', str(crf), '-pix_fmt', 'yuv420p10le']
        elif kind == 'webp':
            options = shlex.split(linear) + ['-c:v', 'libwebp', '-pix_fmt', 'yuva420p', '-quality', str((40,60,80,100)[quality]), '-loop', '0']
        elif kind == 'jxl':
            color_range = '-color_range tv' if is_hdr else ''
            options = shlex.split(hdr + ' ' + color_range) + [
                '-c:v', 'libjxl_anim', '-effort', '5', '-distance', str((5,3,1.5,.5)[quality]), '-f', 'image2pipe']
        elif kind == 'gif':
            palettes = ('=max_colors=32', '=max_colors=64', '=max_colors=96', '')
            dither = ('=dither=bayer:bayer_scale=4', '=dither=bayer:bayer_scale=3', '=dither=bayer:bayer_scale=3', '')
            vf = f'split[s0][s1];[s0]palettegen{palettes[quality]}[p];[s1][p]paletteuse{dither[quality]}'
            options = ['-vf', vf, '-loop', '0']
        else:
            raise ValueError(i18n('未知图片转码格式：{image_transcode}').format(image_transcode=str(s["image_transcode"])))
    filters = []
    while '-vf' in options:
        i = options.index('-vf')
        filters.append(options[i + 1])
        del options[i:i + 2]
    return init, filters, options


def encode_args(s, inputs, outputs, *, audio=None, start=None, count=None, still=False):
    """Two inputs with one output are packed. Two outputs keep L/R separate."""
    fps = frame_rate(s) if not still else '1'
    init, filters, options = _options(s)
    args = ['-hide_banner', '-y', *init]
    for path in inputs:
        if not still:
            args += ['-framerate', fps]
            if start is not None:
                args += ['-start_number', str(start)]
        args += ['-i', str(path)]
    if audio:
        args += ['-i', str(audio)]
        options += ['-acodec', 'aac', '-b:a', '320k']
    if count and not still and supports_first_frame(s):
        mode = s.get('first_frame', 'keep')
        edit = first_frame_filter(mode, count)
        if edit:
            filters.insert(0, edit)
            if mode == 'skip':
                count -= 1
                if audio:
                    from fractions import Fraction
                    duration = float(1 / Fraction(fps))
                    options += ['-af', f'atrim=start={duration:.12f},asetpts=PTS-STARTPTS']
    if count is not None:
        options += ['-frames:v', str(count)]
    if s['video'] == 0 and s['image_transcode'].lower() == 'png':
        if still:
            options += ['-update', '1']
        elif start is not None:
            options += ['-start_number', str(start)]
    merge = len(inputs) == 2 and len(outputs) == 1
    if merge:
        combine = {1: 'hstack', 2: 'vstack', 3: 'hstack,stereo3d=sbsl:arcd'}[s['stereo_format']]
        graph = '[0:v][1:v]' + ','.join([combine, *filters]) + '[out]'
        args += ['-filter_complex', graph, '-map', '[out]']
    elif filters:
        options += ['-vf', ','.join(filters)]
    for i, path in enumerate(outputs):
        if len(outputs) == 2:
            args += ['-map', f'{i}:v']
        if len(inputs) == 2 and audio:
            args += ['-map', '2:a']
        args += [*options, str(path)]
    return args


def build_command(s, project_dir):
    if not routing(s)['ffmpeg'] or (s['video'] and s.get('hardware') == 'auto'):
        return ''
    folder, name = output_name(s['name'])
    base = (Path(project_dir) / 'Saved' / 'MovieRenders' / folder / name).as_posix()
    formats = s['image_formats']
    if not formats & 15:
        raise ValueError(i18n('ffmpeg 编码需要至少一种图片序列格式'))
    source = 'exr' if formats & 12 else 'png' if formats & 1 else 'jpeg'
    stereo = is_flat_stereo_ndisplay(s) or is_panoramic_separate(s)
    eyes = ('_nDisplayLit_L', '_nDisplayLit_R') if stereo else ('',)
    inputs = [f'{base}.%04d{eye}.{source}' for eye in eyes]
    audio = base + ('._Audio_main_camera.wav' if stereo else '.wav') if s['video'] and s['audio'] else None
    ext = s['container'] if s['video'] else s['image_transcode'].lower()
    suffix = '.%04d.png' if ext == 'png' else '.' + ext
    outputs = [base + eye + suffix for eye in (('_L', '_R') if stereo and not s['stereo_format'] else ('',))]
    args = encode_args(s, inputs, outputs, audio=audio)
    return ' '.join(quote(a) if a in outputs or args[i-1] in ('-i', '-vf', '-filter_complex', '-x265-params')
                    or ' ' in a or a.startswith('[') else a for i, a in enumerate(args))


def still_args(s, inputs, output):
    source = Path(inputs[0]).suffix.lower()
    values = dict(s, video=0, audio=0, image_formats={'.exr': 4, '.png': 1, '.jpg': 2, '.jpeg': 2}[source])
    return encode_args(values, [Path(p).as_posix() for p in inputs], [Path(output).as_posix()], count=1, still=True)
