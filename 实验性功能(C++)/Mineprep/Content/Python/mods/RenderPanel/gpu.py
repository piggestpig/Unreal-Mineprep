"""Session-local FFmpeg encoder probes. Only request() runs on the UE thread."""
import subprocess
import sys
from pathlib import Path

from . import encoding

LABELS = ('CPU', 'NVIDIA NVENC', 'Intel QSV', 'AMD AMF', 'Apple VideoToolbox', 'Vulkan')
_probes = {}


def probe(executable, codec, depth, platform):
    if not Path(executable).is_file():
        return None
    order = {'Windows': (1, 3, 2), 'Linux': (1, 2, 3), 'Mac': (4,)}.get(platform, ())
    if codec == 0:
        depth = depth.replace('10bit', '8bit').replace('12bit', '8bit')
    for index in order:
        vendor = encoding.HARDWARE[index]
        encoder = encoding.TABLES['硬件到编码'][vendor + encoding.CODECS[codec]].split()[0]
        pixel = encoding.TABLES['硬件到pix_fmt'].get(vendor + depth)
        if not pixel or encoder.startswith(('lib', 'prores_ks')):
            continue
        fmt = pixel.split()[-1]
        args = [executable, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                f'color=size=512x288:rate=30,format={fmt}', '-frames:v', '1',
                '-c:v', encoder, '-pix_fmt', '+' + fmt, '-f', 'null', '-']
        try:
            result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=6, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return None
        if result.returncode == 0:
            return index
    return 0


def resolve(executable, s):
    from mineprep import i18n, warn
    future = request(executable, s)
    while not future.done():
        yield 0.05
    device = future.result()
    if device is None:
        raise RuntimeError(i18n('找不到 FFmpeg，请检查路径。', 'Check the FFmpeg path.'))
    if not device:
        warn(i18n('没有可用的硬件编码器，使用 CPU 编码。', 'No hardware encoder available. Using CPU.'))
    return device


def request(executable, s, refresh=False):
    import mineprep
    key = (str(executable), s['codec'], s['chroma'], s['platform'])
    future = _probes.get(key)
    if future is None or (refresh and future.done()):
        future = _probes[key] = mineprep.thread(probe)(*key).future
    return future
