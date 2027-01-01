"""TitleGenerator v3 资源目录读取与在线缓存管理（不依赖 Unreal）。

上游仓库：https://github.com/ewanhowell5195/MinecraftTitleGenerator (main 分支)
资源包提取白名单：public/fonts、public/strips、public/tileables、public/shapes、LICENSE.md、README.md。
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import hashlib
import http.client
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from mineprep import atomic_write

ARCHIVES = (
    'https://codeload.github.com/ewanhowell5195/MinecraftTitleGenerator/zip/refs/heads/main',
    'https://github.com/ewanhowell5195/MinecraftTitleGenerator/archive/refs/heads/main.zip',
)
GIT_TREE_URL = 'https://api.github.com/repos/ewanhowell5195/MinecraftTitleGenerator/git/trees/main?recursive=1'
RAW_MIRRORS = (
    ('raw.githubusercontent.com', '/ewanhowell5195/MinecraftTitleGenerator/main/public/', '/ewanhowell5195/MinecraftTitleGenerator/main/'),
    ('mctitlegenerator.com', '/', None),
    ('esm.sh', '/gh/ewanhowell5195/MinecraftTitleGenerator@main/public/', '/gh/ewanhowell5195/MinecraftTitleGenerator@main/'),
)
USER_AGENT = 'Mineprep-TitleGenerator/3.0'
INCREMENTAL_MAX_FILES = 120
INCREMENTAL_MAX_BYTES = int(2.5 * 1024 * 1024)
CACHE_DIR_NAME = 'cache_v3'
MANIFEST_VERSION = 3
MISSING = '请先刷新资源，下载标题素材。'


class RefreshCancelled(RuntimeError):
    """用户主动取消资源刷新时抛出。"""

DEFAULT_FONT = 'minecraft-ten'
DEFAULT_DEPTH = 22
UPDATE_DEPTH = 30
DEFAULT_SPACE = 8

TYPE_DEFAULTS = {
    'top': {
        'border': 2, 'spacing': 0, 'clip_holes': True, 'depth_anchor': 'back',
        'fade': False, 'outer_fade': 0, 'internal_faces': False, 'fade_internal': True, 'internal_fade': 0,
        'side_faces': False, 'fade_sides': True, 'side_fade': 0,
        'stops': [{'colour': '#FFCF76', 'position': 0}, {'colour': '#DA371E', 'position': 100}],
    },
    'bottom': {
        'border': 2, 'spacing': 0, 'clip_holes': True, 'depth_anchor': 'front',
        'fade': True, 'outer_fade': 50, 'internal_faces': True, 'fade_internal': True, 'internal_fade': 75,
        'side_faces': False, 'fade_sides': True, 'side_fade': 75,
        'stops': [{'colour': '#FFCF76', 'position': 0}, {'colour': '#DA371E', 'position': 100}],
    },
    'small': {
        'border': 3, 'spacing': 2, 'clip_holes': False, 'depth_anchor': 'middle',
        'fade': False, 'outer_fade': 0, 'internal_faces': True, 'fade_internal': False, 'internal_fade': 0,
        'side_faces': True, 'fade_sides': False, 'side_fade': 0,
        'drop_shadow': False, 'shadow_color': '#2E2E00', 'shadow_offset_x': 1.0, 'shadow_offset_y': -1.0, 'shadow_depth_gap': 0.6,
        'bypass_filmic': 'inherit',
        'stops': [{'colour': '#E0E0E0', 'position': 0}, {'colour': '#8A8A8A', 'position': 100}],
    },
    'splash': {
        'border': 0, 'spacing': 0, 'clip_holes': False, 'depth_anchor': 'front',
        'fade': False, 'outer_fade': 0, 'internal_faces': False, 'fade_internal': False, 'internal_fade': 0,
        'side_faces': False, 'fade_sides': False, 'side_fade': 0,
        'drop_shadow': True, 'shadow_color': '#2E2E00', 'shadow_offset_x': 1.0, 'shadow_offset_y': -1.0, 'shadow_depth_gap': 0.6,
        'bypass_filmic': 'on',
        'stops': [{'colour': '#FFFF00', 'position': 0}, {'colour': '#FFFF00', 'position': 100}],
    },
}

PROCEDURAL_OVERLAYS = {
    'outline': {'id': 'outline', 'name': 'Inner Outline', 'zh': '内轮廓亮边', 'procedural': True, 'category': 'Procedural'},
    'highlights_top': {'id': 'highlights_top', 'name': 'Top Highlights', 'zh': '顶部高光', 'procedural': True, 'category': 'Procedural'},
    'highlights_bottom': {'id': 'highlights_bottom', 'name': 'Bottom Highlights', 'zh': '底部高光', 'procedural': True, 'category': 'Procedural'},
    'edge_outline': {'id': 'edge_outline', 'name': 'Edge Outline', 'zh': '边缘描边', 'procedural': True, 'category': 'Procedural'},
    'edge_front': {'id': 'edge_front', 'name': 'Front Edge', 'zh': '正面边缘', 'procedural': True, 'category': 'Procedural'},
    'edge_outline_fade': {'id': 'edge_outline_fade', 'name': 'Edge Fade', 'zh': '边缘渐隐', 'procedural': True, 'category': 'Procedural'},
    'edge_rounded': {'id': 'edge_rounded', 'name': 'Rounded Edge', 'zh': '圆角边缘', 'procedural': True, 'category': 'Procedural'},
}

_LOCK = threading.RLock()
_MEMO = {}


def cache_dir():
    return Path(__file__).resolve().parent / '__pycache__'


def data_dir(cache=None):
    return (Path(cache) if cache is not None else cache_dir()) / CACHE_DIR_NAME


def clear_memory_cache():
    with _LOCK:
        _MEMO.clear()


def _title_case(ident):
    return ' '.join(part.capitalize() for part in str(ident).replace('_', ' ').replace('-', ' ').split())


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _manifest_stamp(cache=None):
    m = data_dir(cache) / 'manifest.json'
    try:
        st = m.stat()
        return (str(m.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def is_ready(cache=None):
    d = data_dir(cache)
    return (d / 'manifest.json').is_file() and (d / 'fonts/fonts.json').is_file()


def _memo(key, builder, cache=None):
    stamp = _manifest_stamp(cache)
    if stamp is None:
        return builder()
    full_key = (stamp, key)
    with _LOCK:
        if full_key not in _MEMO:
            if len(_MEMO) > 256:
                _MEMO.clear()
            _MEMO[full_key] = builder()
        return _MEMO[full_key]


def default_depth(meta=None):
    if meta and meta.get('depth') is not None:
        return int(meta['depth'])
    return DEFAULT_DEPTH


def type_depth(line_type, meta=None):
    if line_type == 'splash':
        return 0
    base = default_depth(meta)
    if line_type == 'bottom' and not (meta and meta.get('flat')):
        return base + UPDATE_DEPTH
    return base


def default_border(line_type='top', meta=None):
    if line_type == 'splash':
        return 0
    if meta and meta.get('border') is not None:
        return int(meta['border'])
    return int(TYPE_DEFAULTS.get(line_type, TYPE_DEFAULTS['top'])['border'])


def default_spacing(line_type='top', meta=None):
    base = int(meta.get('characterSpacing', 0)) if meta else 0
    return base + int(TYPE_DEFAULTS.get(line_type, TYPE_DEFAULTS['top'])['spacing'])


def _flatten_kerning(grouped):
    if not grouped:
        return {}
    if all(isinstance(v, (int, float)) for v in grouped.values()):
        return {str(k): int(v) for k, v in grouped.items()}
    result = {}
    for amount, pairs in grouped.items():
        val = int(amount)
        for pair in pairs:
            result[str(pair)] = val
    return result


def fonts(cache=None):
    """返回所有已缓存的字体与变体（按上游顺序），未缓存返回空字典。"""
    d = data_dir(cache)
    index_path = d / 'fonts/fonts.json'
    if not index_path.is_file():
        return {}

    def build():
        raw = _read_json(index_path)
        result = {}
        for entry in raw:
            fid = entry['id']
            base_name = entry.get('name') or _title_case(fid)
            rel_dir = f'fonts/{fid}'
            if (d / rel_dir / 'font.png').is_file() and (d / rel_dir / 'textures.json').is_file():
                meta = {k: v for k, v in entry.items() if k != 'variants'}
                meta['id'] = fid
                meta['name'] = base_name
                meta['parent_id'] = None
                meta['rel_dir'] = rel_dir
                meta['kerning'] = _flatten_kerning(entry.get('kerning'))
                meta['strips'] = list(entry.get('strips') or [])
                result[fid] = meta
            for var in entry.get('variants') or ():
                vid = var['id']
                vdir = f'fonts/{fid}/variants/{vid}'
                if not ((d / vdir / 'font.png').is_file() and (d / vdir / 'textures.json').is_file()):
                    continue
                vmeta = {k: v for k, v in entry.items() if k not in ('variants', 'order', 'kerning', 'alternates', 'description', 'preview')}
                vmeta.update(var)
                vmeta['id'] = vid
                vname = var.get('name') or _title_case(vid)
                vmeta['name'] = f'{base_name} — {vname}'
                vmeta['short_name'] = vname
                vmeta['parent_id'] = fid
                vmeta['rel_dir'] = vdir
                vmeta['kerning'] = _flatten_kerning(var.get('kerning') if 'kerning' in var else entry.get('kerning'))
                vmeta['strips'] = list(var.get('strips') if 'strips' in var else (entry.get('strips') or []))
                result[vid] = vmeta
        return result

    return _memo(('fonts',), build, cache)


def font_meta(font_id, cache=None):
    all_fonts = fonts(cache)
    if font_id not in all_fonts:
        raise ValueError(f'{MISSING}\n字体：{font_id}')
    d = data_dir(cache)
    meta = dict(all_fonts[font_id])
    folder = d / meta['rel_dir']
    meta['folder'] = folder
    meta['font_png'] = folder / 'font.png'
    forced = folder / 'forced-overlay.png'
    meta['forced_overlay_png'] = forced if forced.is_file() else None
    meta['textures_json'] = _memo(('tex_json', font_id), lambda: _read_json(folder / 'textures.json'), cache)
    return meta


def _expand_texture_map(tex_dict, folder, *, group=None, strip_meta=None):
    """展开 textures.json 的 textures 字典及其 variants。"""
    result = {}
    for tid, entry in (tex_dict or {}).items():
        base_name = entry.get('name') or _title_case(tid)
        category = entry.get('category') or ''
        tex_path = folder / 'textures' / f'{tid}.png'
        thumb_path = folder / 'thumbnails' / f'{tid}.png'
        base_info = {
            'id': tid,
            'key': f'{group}/{tid}' if group else tid,
            'name': base_name,
            'category': category,
            'parent_id': None,
            'path': tex_path,
            'thumbnail': thumb_path if thumb_path.is_file() else (tex_path if tex_path.is_file() else None),
            'border': entry.get('border') or '#000000',
            'density': int(entry.get('density') or 1),
            'overlays': list(entry.get('overlays') or []),
            'primary': bool(entry.get('primary', False)),
            'secondary': bool(entry.get('secondary', False)),
            'authors': list(entry.get('authors') or []),
            'type': entry.get('type') or ('strip' if strip_meta else 'texture'),
        }
        if strip_meta:
            base_info.update({
                'group': group,
                'depth': int(strip_meta.get('depth', DEFAULT_DEPTH)),
                'height': int(strip_meta.get('height', 40)),
                'baseline': int(strip_meta.get('baseline', 30)),
                'stretch': bool(entry.get('stretch', False)),
                'snap': entry.get('snap'),
                'anchor': entry.get('anchor') or 'center',
                'tiling': entry.get('tiling') or 'line',
            })
        if tex_path.is_file():
            result[base_info['key']] = base_info

        for vid, vdata in (entry.get('variants') or {}).items():
            vpath = folder / 'textures' / f'{vid}.png'
            if not vpath.is_file():
                continue
            vthumb = folder / 'thumbnails' / f'{vid}.png'
            vname = vdata.get('name') or _title_case(vid)
            display_vname = vname if vname.lower().startswith(base_name.lower()) else f'{base_name} — {vname}'
            vinfo = dict(base_info)
            vinfo.update({
                'id': vid,
                'key': f'{group}/{vid}' if group else vid,
                'name': display_vname,
                'short_name': vname,
                'parent_id': tid,
                'path': vpath,
                'thumbnail': vthumb if vthumb.is_file() else vpath,
                'border': vdata.get('border') or base_info['border'],
                'density': int(vdata.get('density') or base_info['density']),
                'overlays': list(vdata['overlays'] or []) if 'overlays' in vdata else list(base_info['overlays']),
                'primary': bool(vdata.get('primary', False)),
                'secondary': bool(vdata.get('secondary', False)),
                'authors': list(vdata['authors'] or []) if 'authors' in vdata else list(base_info['authors']),
                'type': vdata.get('type') or base_info['type'],
            })
            if strip_meta:
                vinfo['stretch'] = bool(vdata.get('stretch', base_info['stretch']))
                vinfo['snap'] = vdata.get('snap', base_info['snap'])
                vinfo['anchor'] = vdata.get('anchor', base_info['anchor'])
                vinfo['tiling'] = vdata.get('tiling', base_info['tiling'])
            result[vinfo['key']] = vinfo
    return result


def font_textures(font_id, cache=None):
    def build():
        meta = font_meta(font_id, cache)
        return _expand_texture_map(meta['textures_json'].get('textures'), meta['folder'])
    return _memo(('font_textures', font_id), build, cache)


def default_texture(font_id, line_type='top', cache=None):
    texs = font_textures(font_id, cache)
    if line_type == 'bottom':
        for tid, info in texs.items():
            if info.get('secondary'):
                return tid
    for tid, info in texs.items():
        if info.get('primary'):
            return tid
    if 'flat' in texs:
        return 'flat'
    return next(iter(texs), 'flat')


def font_overlays(font_id, cache=None, *, include_procedural=True):
    def build():
        meta = font_meta(font_id, cache)
        folder = meta['folder']
        result = {}
        for oid, entry in (meta['textures_json'].get('overlays') or {}).items():
            opath = folder / 'overlays' / f'{oid}.png'
            if not opath.is_file():
                continue
            othumb = folder / 'thumbnails' / f'{oid}.png'
            base_name = entry.get('name') or _title_case(oid)
            info = {
                'id': oid,
                'name': base_name,
                'category': entry.get('category') or '',
                'path': opath,
                'thumbnail': othumb if othumb.is_file() else opath,
                'procedural': False,
                'colours': list(entry.get('colours') or []),
                'blend': entry.get('blend') or 'source-over',
                'opacity': entry.get('opacity', 100),
            }
            result[oid] = info
            for vid, vdata in (entry.get('variants') or {}).items():
                vpath = folder / 'overlays' / f'{vid}.png'
                if not vpath.is_file():
                    continue
                vthumb = folder / 'thumbnails' / f'{vid}.png'
                vname = vdata.get('name') or _title_case(vid)
                vinfo = dict(info)
                vinfo.update({
                    'id': vid,
                    'name': f'{base_name} — {vname}',
                    'path': vpath,
                    'thumbnail': vthumb if vthumb.is_file() else vpath,
                    'colours': list(vdata.get('colours', info['colours'])),
                    'blend': vdata.get('blend', info['blend']),
                    'opacity': vdata.get('opacity', info['opacity']),
                })
                result[vid] = vinfo
        if include_procedural:
            for pid, pinfo in PROCEDURAL_OVERLAYS.items():
                if pid not in result:
                    result[pid] = dict(pinfo, path=None, thumbnail=None)
        return result
    return _memo(('font_overlays', font_id, include_procedural), build, cache)


def strip_groups(cache=None):
    d = data_dir(cache) / 'strips'
    if not d.is_dir():
        return {}

    def build():
        groups = {}
        for sub in sorted(d.iterdir()):
            tjson = sub / 'textures.json'
            if not sub.is_dir() or not tjson.is_file():
                continue
            raw = _read_json(tjson)
            groups[sub.name] = {
                'id': sub.name,
                'depth': int(raw.get('depth', DEFAULT_DEPTH)),
                'height': int(raw.get('height', 40)),
                'baseline': int(raw.get('baseline', 30)),
                'folder': sub,
                'textures': _expand_texture_map(raw.get('textures'), sub, group=sub.name, strip_meta=raw),
            }
        return groups

    return _memo(('strip_groups',), build, cache)


def strips(font_id=None, cache=None):
    """返回可用长条纹理字典（key 为 '<group>/<id>'）。传 font_id 时优先列出该字体兼容的长条组。"""
    groups = strip_groups(cache)
    if not groups:
        return {}
    if font_id is None:
        order = list(groups.keys())
    else:
        meta = fonts(cache).get(font_id) or {}
        declared = [s['id'] if isinstance(s, dict) else s for s in (meta.get('strips') or [])]
        order = []
        for g in declared + ['default'] + list(groups.keys()):
            if g in groups and g not in order:
                order.append(g)
    result = {}
    for g in order:
        result.update(groups[g]['textures'])
    return result


def resolve_strip(ref, font_id=None, cache=None):
    """按 'group/id' 或裸 'id' 查找长条纹理信息。"""
    all_strips = strips(font_id, cache)
    if ref in all_strips:
        return all_strips[ref]
    for info in all_strips.values():
        if info['id'] == ref:
            return info
    return None


def tileables(cache=None):
    d = data_dir(cache) / 'tileables'
    tjson = d / 'tileables.json'
    if not tjson.is_file():
        return {}

    def build():
        raw = _read_json(tjson)
        result = {}
        for tid, entry in raw.items():
            sub = entry.get('path') or ''
            folder = d / sub if sub else d
            base_name = entry.get('name') or _title_case(tid)
            category = entry.get('category') or _title_case(sub) if sub else ''
            tpath = folder / f'{tid}.png'
            if tpath.is_file():
                result[tid] = {
                    'id': tid, 'name': base_name, 'category': category,
                    'group': sub, 'path': tpath, 'thumbnail': tpath,
                    'authors': list(entry.get('authors') or []),
                }
            for vid, vdata in (entry.get('variants') or {}).items():
                vpath = folder / f'{vid}.png'
                if not vpath.is_file():
                    continue
                vname = vdata.get('name') or _title_case(vid)
                result[vid] = {
                    'id': vid, 'name': f'{base_name} — {vname}', 'category': category,
                    'group': sub, 'path': vpath, 'thumbnail': vpath, 'parent_id': tid,
                    'authors': list(vdata.get('authors', entry.get('authors') or [])),
                }
        return result

    return _memo(('tileables',), build, cache)


def shapes(cache=None):
    d = data_dir(cache) / 'shapes'
    sjson = d / 'shapes.json'
    if not sjson.is_file():
        return {}

    def build():
        raw = _read_json(sjson)
        result = {}
        for entry in raw:
            sid = entry['id']
            folder = d / sid
            if not folder.is_dir():
                continue
            kind = entry.get('kind') or ('model' if (folder / 'model.json').is_file() else 'png')
            info = dict(entry)
            info['id'] = sid
            info['name'] = entry.get('name') or _title_case(sid)
            info['kind'] = kind
            info['folder'] = folder
            info['model_path'] = folder / 'model.json' if (folder / 'model.json').is_file() else None
            info['font_png'] = folder / 'font.png' if (folder / 'font.png').is_file() else None
            info['textures_json'] = _read_json(folder / 'textures.json') if (folder / 'textures.json').is_file() else {}
            thumb = folder / 'thumbnails' / 'flat.png'
            if not thumb.is_file():
                thumbs = sorted((folder / 'thumbnails').glob('*.png')) if (folder / 'thumbnails').is_dir() else []
                thumb = thumbs[0] if thumbs else None
            info['thumbnail'] = thumb
            result[sid] = info
        return result

    return _memo(('shapes',), build, cache)


def shape_textures(shape_id, cache=None):
    def build():
        all_shapes = shapes(cache)
        if shape_id not in all_shapes:
            return {}
        info = all_shapes[shape_id]
        return _expand_texture_map(info['textures_json'].get('textures'), info['folder'])
    return _memo(('shape_textures', shape_id), build, cache)


def shape_overlays(shape_id, cache=None):
    def build():
        all_shapes = shapes(cache)
        if shape_id not in all_shapes:
            return {}
        info = all_shapes[shape_id]
        folder = info['folder']
        result = {}
        for oid, entry in (info['textures_json'].get('overlays') or {}).items():
            opath = folder / 'overlays' / f'{oid}.png'
            if not opath.is_file():
                continue
            othumb = folder / 'thumbnails' / f'{oid}.png'
            result[oid] = {
                'id': oid,
                'name': entry.get('name') or _title_case(oid),
                'path': opath,
                'thumbnail': othumb if othumb.is_file() else opath,
                'procedural': False,
                'colours': list(entry.get('colours') or []),
                'blend': entry.get('blend') or 'source-over',
                'opacity': entry.get('opacity', 100),
            }
        return result
    return _memo(('shape_overlays', shape_id), build, cache)


def thumbnail_path(kind, item_id, *, owner_id=None, cache=None):
    """统一解析字体、纹理、长条、平铺、叠加层或形状的缩略图路径。"""
    if kind == 'font':
        if item_id not in fonts(cache):
            return None
        meta = font_meta(item_id, cache)
        for name in ('flat.png',):
            p = meta['folder'] / 'thumbnails' / name
            if p.is_file():
                return p
        thumbs = sorted((meta['folder'] / 'thumbnails').glob('*.png')) if (meta['folder'] / 'thumbnails').is_dir() else []
        return thumbs[0] if thumbs else None
    if kind == 'texture':
        texs = font_textures(owner_id or DEFAULT_FONT, cache) if owner_id in fonts(cache) else {}
        info = texs.get(item_id)
        return info['thumbnail'] if info else None
    if kind == 'strip':
        info = resolve_strip(item_id, owner_id, cache)
        return info['thumbnail'] if info else None
    if kind == 'tileable':
        info = tileables(cache).get(item_id)
        return info['thumbnail'] if info else None
    if kind == 'overlay':
        ovs = font_overlays(owner_id or DEFAULT_FONT, cache) if owner_id in fonts(cache) else {}
        info = ovs.get(item_id)
        return info['thumbnail'] if info else None
    if kind == 'shape':
        info = shapes(cache).get(item_id)
        return info['thumbnail'] if info else None
    if kind == 'shape_texture':
        info = shape_textures(owner_id, cache).get(item_id) if owner_id else None
        return info['thumbnail'] if info else None
    return None


def _commit_cache(dest, entries, manifest, progress, check_cancel):
    """按文件原子替换，取消或写入失败时恢复本次改动。最后发布清单。"""
    previous = {}
    try:
        for idx, (rel, content) in enumerate(entries, 1):
            check_cancel()
            if rel.endswith('.json'):
                json.loads(content)
            path = dest / rel
            old = path.read_bytes() if path.is_file() else None
            if content != old:
                atomic_write(path, content)
                previous[path] = old
            progress['done'] = idx
        check_cancel()
        atomic_write(dest / 'manifest.json', json.dumps(manifest, indent=2))
    except BaseException:
        for path, old in reversed(previous.items()):
            if old is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, old)
        clear_memory_cache()
        raise
    return len(previous)


def _git_blob_sha1(data):
    h = hashlib.sha1()
    h.update(f'blob {len(data)}\0'.encode('ascii'))
    h.update(data)
    return h.hexdigest()


def _local_matches_git_blob(path, expected_sha, expected_size=None):
    try:
        st = path.stat()
        if expected_size is not None and st.st_size != expected_size:
            return False
        return _git_blob_sha1(path.read_bytes()) == expected_sha
    except OSError:
        return False


def _merged_proxies():
    """修复 Windows 下环境变量仅含 NO_PROXY 时 urllib.request.getproxies() 忽略系统代理的问题。"""
    env_p = urllib.request.getproxies_environment()
    if any(k in env_p for k in ('http', 'https')):
        return None
    reg_p = urllib.request.getproxies_registry()
    if not any(k in reg_p for k in ('http', 'https')):
        return None
    merged = dict(reg_p)
    merged.update(env_p)
    return merged


def _open_url(req, *, timeout=20):
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError):
        merged = _merged_proxies()
        if not merged:
            raise
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(merged))
        return opener.open(req, timeout=timeout)


def _head_etag(url, *, timeout=15):
    req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': USER_AGENT})
    try:
        with _open_url(req, timeout=timeout) as resp:
            return resp.headers.get('ETag') or ''
    except Exception:
        return ''


def _read_manifest(dest):
    mp = Path(dest) / 'manifest.json'
    if not mp.is_file():
        return {}
    try:
        data = json.loads(mp.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _wanted_path(relative):
    """白名单校验：只提取上游 public/{fonts,strips,tileables,shapes} 与根说明/许可证，跳过嵌套 thumbnails/layer-*。"""
    parts = PurePosixPath(relative).parts
    if not parts or '..' in parts or relative.startswith('/') or '\\' in relative or ':' in relative:
        return None
    if relative in ('LICENSE.md', 'README.md'):
        return relative
    if len(parts) >= 3 and parts[0] == 'public' and parts[1] in ('fonts', 'strips', 'tileables', 'shapes'):
        suffix = PurePosixPath(relative).suffix.lower()
        if suffix not in ('.json', '.png'):
            return None
        mapped_parts = parts[1:]
        # 跳过 thumbnails/layer-0/* 等网页端分层缩略图（TitleGenerator 从未读取）
        if 'thumbnails' in mapped_parts and mapped_parts[-2] != 'thumbnails':
            return None
        return '/'.join(mapped_parts)
    return None


def _declared_ids_from_textures_json(raw):
    ids = {'flat'}
    if not isinstance(raw, dict):
        return ids
    for section in ('textures', 'overlays'):
        for key, entry in (raw.get(section) or {}).items():
            ids.add(str(key))
            if isinstance(entry, dict):
                for vid in (entry.get('variants') or {}):
                    ids.add(str(vid))
    return ids


def _prune_unused_thumbnails(file_map, read_json_fn):
    """按各字体/形状目录的 textures.json 剔除未被引用的冗余缩略图（约减少 3,000 个无用小文件）。"""
    folder_ids = {}
    for rel in file_map:
        p = PurePosixPath(rel)
        if p.name == 'textures.json' and p.parts[0] in ('fonts', 'shapes'):
            raw = read_json_fn(rel)
            if isinstance(raw, dict):
                folder_ids[str(p.parent)] = _declared_ids_from_textures_json(raw)

    # 统计每个 thumbnails 目录是否存在 flat.png；无 flat.png 时保留首个缩略图作回退
    first_fallback = {}
    for rel in sorted(file_map):
        p = PurePosixPath(rel)
        if p.parts[0] in ('fonts', 'shapes') and len(p.parts) >= 3 and p.parts[-2] == 'thumbnails':
            owner = str(p.parent.parent)
            first_fallback.setdefault(owner, p.stem)

    pruned = {}
    for rel, val in file_map.items():
        p = PurePosixPath(rel)
        if p.parts[0] in ('fonts', 'shapes') and len(p.parts) >= 3 and p.parts[-2] == 'thumbnails':
            owner = str(p.parent.parent)
            allowed = folder_ids.get(owner)
            if allowed is not None:
                has_flat = f'{owner}/thumbnails/flat.png' in file_map
                if p.stem not in allowed and (has_flat or p.stem != first_fallback.get(owner)):
                    continue
        pruned[rel] = val
    return pruned


def _mirror_url_path(rel, public_prefix, root_prefix):
    if rel in ('LICENSE.md', 'README.md'):
        if not root_prefix:
            return None
        return root_prefix + urllib.parse.quote(rel, safe='/')
    return public_prefix + urllib.parse.quote(rel, safe='/')


def _download_files_parallel(rels, *, expected_shas=None, progress=None, cancel=None, workers=8):
    """使用 HTTP/1.1 Keep-Alive 并发拉取增量文件，并在多个官方镜像间自动故障切换。"""
    if not rels:
        return {}, 0
    expected_shas = expected_shas or {}
    results = {}
    total_bytes = 0
    lock = threading.Lock()
    ctx = ssl.create_default_context()
    use_urllib_proxy = bool(urllib.request.getproxies().get('https') or _merged_proxies())

    def fetch_via_urllib(rel):
        for host, pub_p, root_p in RAW_MIRRORS:
            path = _mirror_url_path(rel, pub_p, root_p)
            if not path:
                continue
            req = urllib.request.Request(f'https://{host}{path}', headers={'User-Agent': USER_AGENT})
            try:
                with _open_url(req, timeout=15) as resp:
                    data = resp.read()
                exp = expected_shas.get(rel)
                if exp and _git_blob_sha1(data) != exp:
                    continue
                return data
            except Exception:
                continue
        raise OSError(f'下载文件失败：{rel}')

    def worker(batch):
        nonlocal total_bytes
        conns = {}
        try:
            for rel in batch:
                if cancel is not None and cancel.is_set():
                    raise RefreshCancelled('资源刷新已取消。')
                data = None
                if not use_urllib_proxy:
                    for host, pub_p, root_p in RAW_MIRRORS:
                        path = _mirror_url_path(rel, pub_p, root_p)
                        if not path:
                            continue
                        for _attempt in range(2):
                            try:
                                conn = conns.get(host)
                                if conn is None:
                                    conn = http.client.HTTPSConnection(host, timeout=15, context=ctx)
                                    conns[host] = conn
                                conn.request('GET', path, headers={'User-Agent': USER_AGENT, 'Connection': 'keep-alive'})
                                resp = conn.getresponse()
                                body = resp.read()
                                if resp.status != 200:
                                    continue
                                exp = expected_shas.get(rel)
                                if exp and _git_blob_sha1(body) != exp:
                                    continue
                                data = body
                                break
                            except Exception:
                                old = conns.pop(host, None)
                                if old is not None:
                                    try:
                                        old.close()
                                    except Exception:
                                        pass
                        if data is not None:
                            break
                if data is None:
                    data = fetch_via_urllib(rel)
                with lock:
                    results[rel] = data
                    total_bytes += len(data)
                    if progress is not None:
                        progress['done'] = len(results)
                        progress['downloaded'] = progress.get('downloaded', 0) + len(data)
        finally:
            for conn in conns.values():
                try:
                    conn.close()
                except Exception:
                    pass

    n_workers = max(1, min(workers, len(rels)))
    batches = [rels[i::n_workers] for i in range(n_workers)]
    with ThreadPoolExecutor(max_workers=n_workers, thread_name_prefix='TitleCatalogSync') as ex:
        futs = [ex.submit(worker, b) for b in batches if b]
        for fut in as_completed(futs):
            fut.result()
    return results, total_bytes


def _try_incremental_sync(dest, *, remote_etag, progress, check_cancel, cancel):
    """已有本地缓存时尝试通过 GitHub Trees API 做 Git Blob SHA-1 增量对比与按需拉取；不可用或变更过大时返回 None 回退 ZIP。"""
    progress.update(stage='diff', done=0, total=0)
    req = urllib.request.Request(
        GIT_TREE_URL,
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/vnd.github+json', 'Accept-Encoding': 'gzip'},
    )
    try:
        with _open_url(req, timeout=15) as resp:
            raw = resp.read()
            wire_bytes = len(raw)
            if resp.headers.get('Content-Encoding') == 'gzip':
                raw = gzip.decompress(raw)
        tree_doc = json.loads(raw)
    except Exception:
        return None

    check_cancel()
    if tree_doc.get('truncated') or not isinstance(tree_doc.get('tree'), list):
        return None
    tree_sha = str(tree_doc.get('sha') or '')

    wanted = {}
    for entry in tree_doc['tree']:
        if entry.get('type') != 'blob':
            continue
        mapped = _wanted_path(entry.get('path', ''))
        if mapped:
            wanted[mapped] = {'sha': entry['sha'], 'size': int(entry.get('size') or 0)}

    for required in ('fonts/fonts.json', 'tileables/tileables.json', 'shapes/shapes.json'):
        if required not in wanted:
            return None

    # 先拉取发生变化的 JSON 索引文件，以便准确计算有效缩略图白名单
    json_rels = [r for r in wanted if r.endswith('.json')]
    changed_jsons = [
        r for r in json_rels
        if not _local_matches_git_blob(dest / r, wanted[r]['sha'], wanted[r]['size'])
    ]
    fetched = {}
    dl_bytes = wire_bytes
    if changed_jsons:
        if len(changed_jsons) > INCREMENTAL_MAX_FILES:
            return None
        try:
            got, nb = _download_files_parallel(
                changed_jsons,
                expected_shas={r: wanted[r]['sha'] for r in changed_jsons},
                cancel=cancel,
            )
            fetched.update(got)
            dl_bytes += nb
        except RefreshCancelled:
            raise
        except Exception:
            return None

    json_parsed = {}
    def read_json_for_prune(rel):
        if rel not in json_parsed:
            try:
                raw_b = fetched[rel] if rel in fetched else (dest / rel).read_bytes()
                json_parsed[rel] = json.loads(raw_b)
            except (OSError, ValueError, KeyError):
                json_parsed[rel] = None
        return json_parsed[rel]

    fonts_raw = read_json_for_prune('fonts/fonts.json')
    if not isinstance(fonts_raw, list) or not fonts_raw:
        return None

    pruned = _prune_unused_thumbnails(wanted, read_json_for_prune)
    changed_assets = [
        r for r, info in pruned.items()
        if r not in fetched and not _local_matches_git_blob(dest / r, info['sha'], info['size'])
    ]
    delta_bytes = sum(pruned[r]['size'] for r in changed_assets)

    if len(changed_assets) > INCREMENTAL_MAX_FILES or delta_bytes > INCREMENTAL_MAX_BYTES:
        return None

    if changed_assets:
        progress.update(stage='delta', done=0, total=len(changed_assets), downloaded=0)
        try:
            got, nb = _download_files_parallel(
                changed_assets,
                expected_shas={r: pruned[r]['sha'] for r in changed_assets},
                progress=progress,
                cancel=cancel,
            )
            fetched.update(got)
            dl_bytes += nb
        except RefreshCancelled:
            raise
        except Exception:
            return None

    progress.update(stage='cache', done=0, total=len(fetched))
    manifest = {
        'version': MANIFEST_VERSION,
        'source': 'ewanhowell5195/MinecraftTitleGenerator@main',
        'etag': remote_etag,
        'tree_sha': tree_sha,
        'file_count': len(pruned),
        'download_bytes': dl_bytes,
    }
    written = _commit_cache(dest, fetched.items(), manifest, progress, check_cancel)
    return {
        'up_to_date': written == 0,
        'incremental': True,
        'changed_files': written,
        'file_count': len(pruned),
        'download_bytes': 0 if written == 0 else dl_bytes,
    }


def _stream_zip(url, *, progress, check_cancel):
    archive = io.BytesIO()
    progress.update(stage='download', downloaded=0, speed_bps=0.0)
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with _open_url(req, timeout=30) as response:
        etag = response.headers.get('ETag') or ''
        read_fn = getattr(response, 'read1', None) or response.read
        t_win = time.monotonic()
        b_win = 0
        speed_bps = 0.0
        while True:
            check_cancel()
            chunk = read_fn(32 * 1024)
            if not chunk:
                break
            archive.write(chunk)
            total = archive.tell()
            b_win += len(chunk)
            now = time.monotonic()
            dt = now - t_win
            if dt >= 0.2:
                inst = b_win / dt
                speed_bps = inst if speed_bps <= 0 else (speed_bps * 0.6 + inst * 0.4)
                t_win = now
                b_win = 0
            progress['downloaded'] = total
            progress['speed_bps'] = speed_bps
    archive.seek(0)
    return zipfile.ZipFile(archive), archive.getbuffer().nbytes, etag


def refresh_all(cache=None, *, progress=None, cancel=None, local_zip=None, force=False):
    """检查更新并原子缓存新版 MinecraftTitleGenerator 资源包（支持 ETag 304 秒检、SHA-1 增量更新与流式 ZIP 回退）。"""
    root_cache = Path(cache) if cache is not None else cache_dir()
    dest = data_dir(root_cache)
    progress = progress if progress is not None else {}

    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise RefreshCancelled('资源刷新已取消。')

    def _finish(extra):
        legacy_dir = root_cache / 'cache'
        if legacy_dir.is_dir():
            shutil.rmtree(legacy_dir, ignore_errors=True)
        clear_memory_cache()
        all_fonts = fonts(root_cache)
        res = {
            'font_count': len(all_fonts),
            'strip_count': len(strips(None, root_cache)),
            'tileable_count': len(tileables(root_cache)),
            'shape_count': len(shapes(root_cache)),
            'up_to_date': False,
            'incremental': False,
            'changed_files': 0,
            'file_count': 0,
            'download_bytes': 0,
        }
        res.update(extra)
        return res

    remote_etag = ''
    if local_zip is not None:
        check_cancel()
        raw_bytes = Path(local_zip).read_bytes()
        archive = io.BytesIO(raw_bytes)
        progress.update(stage='download', downloaded=len(raw_bytes), speed_bps=0.0)
        package = zipfile.ZipFile(archive)
        download_bytes = len(raw_bytes)
    else:
        have_cache = is_ready(root_cache)
        old_manifest = _read_manifest(dest) if have_cache else {}

        # 1) 快速 ETag 校验（HEAD 0 字节、不受 GitHub API 限流）：未变更时 < 1 秒直接返回
        if not force and have_cache:
            check_cancel()
            progress.update(stage='check')
            remote_etag = _head_etag(ARCHIVES[0])
            check_cancel()
            if (
                remote_etag
                and old_manifest.get('version') == MANIFEST_VERSION
                and old_manifest.get('etag') == remote_etag
            ):
                return _finish({
                    'up_to_date': True,
                    'incremental': True,
                    'changed_files': 0,
                    'file_count': int(old_manifest.get('file_count') or 0),
                    'download_bytes': 0,
                })

            # 2) 已有缓存且 ETag 不同（或旧 manifest 尚未记录 ETag）：优先走 Git Trees SHA-1 增量更新
            check_cancel()
            inc = _try_incremental_sync(
                dest, remote_etag=remote_etag, progress=progress, check_cancel=check_cancel, cancel=cancel,
            )
            if inc is not None:
                return _finish(inc)

        # 3) 首次安装、强制刷新或大版本更新：流式下载完整 ZIP
        errors = []
        package = None
        download_bytes = 0
        for url in ARCHIVES:
            check_cancel()
            try:
                package, download_bytes, got_etag = _stream_zip(url, progress=progress, check_cancel=check_cancel)
                if got_etag:
                    remote_etag = got_etag
                break
            except RefreshCancelled:
                raise
            except (OSError, zipfile.BadZipFile) as exc:
                errors.append(f'{url}: {exc}')
        if package is None:
            raise OSError('下载新版资源包失败；已有缓存保留。\n' + '\n'.join(errors))

    with package:
        raw_files = {}
        for item in package.infolist():
            if item.is_dir():
                continue
            relative = item.filename.partition('/')[2]
            mapped = _wanted_path(relative)
            if mapped:
                raw_files[mapped] = item

        for required in ('fonts/fonts.json', 'tileables/tileables.json', 'shapes/shapes.json'):
            if required not in raw_files:
                raise ValueError(f'上游资源包缺少必要索引文件：{required}')

        fonts_raw = json.loads(package.read(raw_files['fonts/fonts.json']))
        if not isinstance(fonts_raw, list) or not fonts_raw:
            raise ValueError('fonts.json 格式无效或为空。')

        def read_zip_json(rel):
            try:
                return json.loads(package.read(raw_files[rel]))
            except Exception:
                return None

        files = _prune_unused_thumbnails(raw_files, read_zip_json)

        progress.update(stage='cache', done=0, total=len(files))
        manifest = {
            'version': MANIFEST_VERSION,
            'source': 'ewanhowell5195/MinecraftTitleGenerator@main',
            'etag': remote_etag,
            'file_count': len(files),
            'download_bytes': download_bytes,
        }
        entries = ((rel, package.read(item)) for rel, item in files.items())
        written = _commit_cache(dest, entries, manifest, progress, check_cancel)

    return _finish({
        'up_to_date': False,
        'incremental': False,
        'changed_files': written,
        'file_count': len(files),
        'download_bytes': download_bytes,
    })
