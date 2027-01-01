"""Bounded, offline reader for CommonMCOBJ v1 and Mineways billboard settings."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Header:
    exporter: str = ''
    version: int | None = None
    world_name: str = ''
    world_path: str = ''
    export_bounds_min: tuple | None = None
    export_bounds_max: tuple | None = None
    export_offset: tuple | None = None
    block_scale: float | None = None
    block_origin_offset: tuple | None = None
    z_up: bool | None = None
    texture_type: str = ''
    has_split_blocks: bool | None = None
    double_billboard_faces: bool | None = None
    needs_flat_shading: bool = False


def _triple(text, cast):
    x, y, z = text.strip('()').split(',')
    return cast(x), cast(y), cast(z)


def _missing_normals(stream, head):
    # Vertices may occupy gigabytes before the first face. Sample complete lines only.
    lines = head.splitlines()
    if len(head) == 16384:
        if not head.endswith(b'\n'):
            lines.pop()
        stream.seek(-4096, 2)
        lines.extend(stream.read(4096).splitlines()[1:])
    found = False
    for line in lines:
        words = line.partition(b'#')[0].split()
        if words[:1] == [b'vn']:
            return False
        if words[:1] == [b'f']:
            if len(words) < 4 or not all(re.fullmatch(rb'-?\d+(?:/-?\d+)?', v) for v in words[1:]):
                return False
            found = True
    return found


def read_header(path, *, inspect_normals=False):
    """Unknown or unavailable sources leave the importer policy unchanged."""
    try:
        with open(path, 'rb') as stream:
            head = stream.read(16384)
            fields = _parse_header(head.decode('utf-8-sig', errors='replace'))
            if inspect_normals and fields.get('exporter') in ('mineways', 'jmc2obj'):
                fields['needs_flat_shading'] = _missing_normals(stream, head)
            return Header(**fields)
    except OSError:
        return Header()


def _parse_header(header):
    common = {}
    inside = legacy = False
    double = None
    for line in header.splitlines():
        line = line.strip()
        if not line:
            continue
        if not line.startswith('#'):
            break
        comment = line[1:].strip()
        if comment in ('COMMON_MC_OBJ_START', 'COMMON_MC_OBJ_END'):
            inside = comment.endswith('_START')
            continue
        key, _, value = comment.partition(':')
        if inside:
            common[key.strip()] = value.strip()
        elif comment.startswith('Wavefront OBJ file made by Mineways'):
            legacy = True
        elif key == 'Double all billboard faces':
            double = {'yes': True, 'no': False}.get(value.strip().lower())

    fields = {}
    if common.get('version') == '1' and not inside:
        for name, value in common.items():
            try:
                if name in ('world_name', 'world_path', 'exporter', 'texture_type'):
                    fields[name] = value
                elif name in ('export_bounds_min', 'export_bounds_max'):
                    fields[name] = _triple(value, int)
                elif name in ('export_offset', 'block_origin_offset'):
                    fields[name] = _triple(value, float)
                elif name == 'block_scale':
                    fields[name] = float(value)
                elif name in ('z_up', 'has_split_blocks'):
                    fields[name] = {'true': True, 'false': False}.get(value.lower())
            except ValueError:
                continue
        fields['version'] = 1
    if legacy:
        fields.setdefault('exporter', 'mineways')
    if fields.get('exporter') == 'mineways':
        fields['double_billboard_faces'] = double
    return fields
