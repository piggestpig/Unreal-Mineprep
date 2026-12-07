"""Pure-Python GLB 2.0 codecs, rigid mesh encoding, edit-rig helpers, and asset paths."""

from __future__ import annotations

import json
import os
import re
import struct
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory


def read_glb(data):
    """Read a GLB 2.0 document and its embedded binary buffer."""
    if len(data) < 20 or struct.unpack_from('<4sII', data) != (b'glTF', 2, len(data)):
        raise ValueError('Invalid GLB header')
    json_size, json_type = struct.unpack_from('<I4s', data, 12)
    binary_header = 20 + json_size
    if json_type != b'JSON' or binary_header + 8 > len(data):
        raise ValueError('Expected GLB JSON and BIN chunks')
    document = json.loads(data[20:binary_header])
    binary_size, binary_type = struct.unpack_from('<I4s', data, binary_header)
    binary_start = binary_header + 8
    if binary_type != b'BIN\0' or binary_start + binary_size > len(data):
        raise ValueError('Invalid GLB BIN chunk')
    return document, memoryview(data)[binary_start:binary_start + binary_size]


def pack_glb(document, binary):
    """Package a JSON document and its aligned binary buffer."""
    text = json.dumps(document, separators=(',', ':')).encode('utf-8')
    text += b' ' * (-len(text) % 4)
    binary = bytes(binary)
    binary += b'\0' * (-len(binary) % 4)
    return (struct.pack('<4sII', b'glTF', 2, 28 + len(text) + len(binary))
            + struct.pack('<I4s', len(text), b'JSON') + text
            + struct.pack('<I4s', len(binary), b'BIN\0') + binary)


def embedded_base_color_surfaces(data):
    """Return (embedded image bytes, MIME type, alpha mode) by material name."""
    document, binary = read_glb(data)

    images = {}
    for material in document.get('materials', []):
        color = material.get('pbrMetallicRoughness', {}).get('baseColorTexture')
        if color is None:
            continue
        name = material.get('name')
        texture = document['textures'][color['index']]
        image = document['images'][texture['source']]
        if not name or name in images or 'bufferView' not in image:
            raise ValueError('Expected unique material names and embedded base-color images')
        view = document['bufferViews'][image['bufferView']]
        start = view.get('byteOffset', 0)
        end = start + view['byteLength']
        if view['buffer'] != 0 or not 0 <= start < end <= len(binary):
            raise ValueError('Invalid GLB image range: ' + name)
        images[name] = binary[start:end], image['mimeType'], material.get('alphaMode', 'OPAQUE')
    return images


_UE_ILLEGAL_PATH_CHARS = re.compile(r'[\s\x00-\x1f\x7f.,?&!~@#%^*()+={}\[\]|\\:;"\'<>`]')


def clean_asset_name(value):
    return re.sub(r'[^a-zA-Z0-9_]', '_', str(value)).strip('_')[:96]


def validate_game_path(path):
    """Validate a UE `/Game/...` folder path (allows UTF-8/CJK folder names, forbids UE-illegal chars)."""
    path = str(path).strip().rstrip('/')
    if not path.startswith('/Game'):
        raise ValueError('保存路径必须为合法 /Game/... 路径 / Invalid /Game path')
    rest = path[len('/Game'):]
    if rest:
        if not rest.startswith('/'):
            raise ValueError('保存路径必须为合法 /Game/... 路径 / Invalid /Game path')
        segments = rest[1:].split('/')
        if any(not seg or seg in ('.', '..') or _UE_ILLEGAL_PATH_CHARS.search(seg) for seg in segments):
            raise ValueError('保存路径必须为合法 /Game/... 路径 / Invalid /Game path')
    return path


def model_destination(path, name, *, append_name=True):
    path = validate_game_path(path)
    name = clean_asset_name(name)
    if not name:
        raise ValueError('保存名称不能为空 / Save name is empty')
    return (path + '/' + name if append_name else path), name


def cache_model_source(directory, filename, data):
    """Publish a versioned source file in a flat cache for editor reimport."""
    digest = sha256(data).hexdigest()[:8]
    filename = Path(filename)
    target = Path(directory) / f'{filename.stem}_{digest}{filename.suffix}'
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent) as scratch:
            temporary = Path(scratch) / target.name
            temporary.write_bytes(data)
            try:
                # Windows rename is exclusive. On POSIX, linking provides the same guarantee.
                publish = os.rename if os.name == 'nt' else os.link
                publish(temporary, target)
                return target
            except FileExistsError:
                pass
    if target.read_bytes() != data:
        raise ValueError(f'Model source cache hash collision: {target}')
    return target


@dataclass
class RigidMesh:
    """One joint per vertex, with bone transforms and geometry in UE centimetres."""

    bones: list = field(default_factory=list)  # (name, parent index, component bind matrix)
    positions: list = field(default_factory=list)
    normals: list = field(default_factory=list)
    uv: list = field(default_factory=list)
    joints: list = field(default_factory=list)
    triangles: list = field(default_factory=list)  # outward winding in the input coordinate basis
    triangle_materials: list = field(default_factory=list)


def _multiply(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)) for i in range(4))


def _inverse_rigid(matrix):
    return tuple(tuple(matrix[j][i] for j in range(3))
                 + (-sum(matrix[j][i] * matrix[j][3] for j in range(3)),)
                 for i in range(3)) + ((0., 0., 0., 1.),)


def _column_major(matrix):
    return [matrix[i][j] for j in range(4) for i in range(4)]


def encode_rigid_glb(mesh, name, surfaces):
    """Encode a rigid mesh with named embedded RGBA materials."""
    if len(mesh.bones) > 65536:
        raise ValueError('Too many bones for GLB skin indices')
    blob, views, accessors = bytearray(), [], []

    def view(data):
        blob.extend(b'\0' * (-len(blob) % 4))
        views.append(dict(buffer=0, byteOffset=len(blob), byteLength=len(data)))
        blob.extend(data)
        return len(views) - 1

    def accessor(rows, fmt, component, kind, bounds=False):
        rows = list(rows)
        flat = [v for row in rows for v in row]
        index = view(struct.pack(f'<{len(flat)}{fmt}', *flat))
        acc = dict(bufferView=index, componentType=component, count=len(rows), type=kind)
        if bounds:
            acc.update(min=list(map(min, zip(*rows))), max=list(map(max, zip(*rows))))
        accessors.append(acc)
        return len(accessors) - 1

    attributes = {
        'POSITION': accessor(((x/100, z/100, y/100) for x,y,z in mesh.positions), 'f', 5126, 'VEC3', True),
        'NORMAL': accessor(((x,z,y) for x,y,z in mesh.normals), 'f', 5126, 'VEC3'),
        'TEXCOORD_0': accessor(mesh.uv, 'f', 5126, 'VEC2'),
        'JOINTS_0': accessor(((j,0,0,0) for j in mesh.joints), 'H', 5123, 'VEC4'),
        'WEIGHTS_0': accessor(((1.,0.,0.,0.) for _ in mesh.joints), 'f', 5126, 'VEC4')}
    axes = (0, 2, 1)
    worlds, nodes = [], []
    for bone, parent, matrix in mesh.bones:
        world = tuple(tuple(matrix[i][j] for j in axes) + (matrix[i][3]/100,)
                      for i in axes) + ((0.,0.,0.,1.),)
        local = world if parent < 0 else _multiply(_inverse_rigid(worlds[parent]), world)
        if parent >= 0:
            nodes[parent].setdefault('children', []).append(len(nodes))
        worlds.append(world)
        nodes.append(dict(name=bone, matrix=_column_major(local)))
    joints = list(range(len(nodes)))
    inverse_bind = accessor((_column_major(_inverse_rigid(m)) for m in worlds), 'f', 5126, 'MAT4')
    meshes, materials, images = [], [], []
    for index, (label, png) in enumerate(surfaces.items()):
        triangles = (tri for tri, slot in zip(mesh.triangles, mesh.triangle_materials) if slot == label)
        indices = accessor(((v,) for a,b,c in triangles for v in (a,c,b)), 'I', 5125, 'SCALAR')
        mesh_name = name if len(surfaces) == 1 else f'{name}_{label}'
        nodes.append(dict(name=mesh_name, mesh=index, skin=0))
        meshes.append(dict(name=mesh_name, primitives=[dict(attributes=attributes, indices=indices, material=index)]))
        images.append(dict(bufferView=view(png), mimeType='image/png'))
        materials.append(dict(name=label, alphaMode='MASK', doubleSided=True,
                              pbrMetallicRoughness=dict(baseColorTexture=dict(index=index))))
    document = dict(asset=dict(version='2.0', generator='Mineprep'), scene=0,
                    scenes=[dict(nodes=[0, *range(len(joints), len(nodes))])], nodes=nodes, bufferViews=views,
                    accessors=accessors, buffers=[dict(byteLength=len(blob))],
                    skins=[dict(name=name+'_Skeleton', skeleton=0, joints=joints, inverseBindMatrices=inverse_bind)],
                    meshes=meshes, images=images, materials=materials,
                    samplers=[dict(magFilter=9728, minFilter=9728)],
                    textures=[dict(source=i, sampler=0) for i in range(len(images))])
    return pack_glb(document, blob)


def _pelvis_edit_glb(data, *, required, to_pelvis, to_body, optional_parents, hip_point, error,
                     required_any=(), nested_head_parents=()):
    """Insert a pelvis hip pivot and reparent limbs/torso while keeping bound geometry."""
    document, binary = read_glb(data)
    nodes = document['nodes']
    skin, = document['skins']
    joints = skin['joints']
    by_name = {nodes[i]['name']: i for i in joints}
    parents = {child: i for i in joints for child in nodes[i].get('children', [])}
    root = by_name.get('root')
    body_joint = by_name.get('body')
    must_root = ('body',) + tuple(to_pelvis)
    nested_joints = {by_name[name] for name in nested_head_parents if name in by_name}
    if (root is None or 'pelvis' in by_name or body_joint is None
            or any(b not in by_name for b in required)
            or any(not any(all(b in by_name for b in opts) for opts in group) for group in required_any)
            or any(parents.get(by_name[b]) != root for b in must_root)
            or any(any(key in nodes[i] for key in ('translation', 'rotation', 'scale')) for i in joints)):
        raise ValueError(error)
    for b in to_body:
        joint = by_name.get(b)
        if joint is None:
            continue
        p = parents.get(joint)
        if b == 'head' and p in nested_joints and parents.get(p) in (root, body_joint):
            continue
        if p not in (root, body_joint):
            raise ValueError(error)
    identity = tuple(tuple(float(i == j) for j in range(4)) for i in range(4))
    worlds = {}

    def world_of(i):
        if i not in worlds:
            values = nodes[i].get('matrix', _column_major(identity))
            local = tuple(tuple(values[col*4 + row] for col in range(4)) for row in range(4))
            worlds[i] = _multiply(world_of(parents[i]), local) if i in parents else local
        return worlds[i]

    for i in joints:
        world_of(i)

    def position(bone):
        return tuple(row[3] for row in worlds[by_name[bone]][:3])

    def at(point):
        return tuple((*row[:3], x) for row, x in zip(identity, point)) + (identity[3],)

    hip = hip_point(position)
    pelvis, body = len(nodes), body_joint
    nodes.append(dict(name='pelvis'))
    joints.append(pelvis)
    by_name['pelvis'] = pelvis
    worlds[pelvis] = worlds[body] = at(hip)
    parents[pelvis] = root
    parents[body] = pelvis
    for bone in to_pelvis:
        parents[by_name[bone]] = pelvis
    for bone in to_body:
        joint = by_name.get(bone)
        if joint is None:
            continue
        if not (bone == 'head' and parents.get(joint) in nested_joints):
            parents[joint] = body
    for bone, target in optional_parents.items():
        joint = by_name.get(bone)
        target_joint = by_name.get(target)
        if joint is not None and target_joint is not None and parents.get(joint) == root:
            parents[joint] = target_joint
    for i in joints:
        nodes[i].pop('children', None)
    for i in joints:
        if i in parents:
            parent = parents[i]
            nodes[parent].setdefault('children', []).append(i)
            nodes[i]['matrix'] = _column_major(_multiply(_inverse_rigid(worlds[parent]), worlds[i]))

    blob = bytearray(binary)
    matrices = b''.join(struct.pack('<16f', *_column_major(_inverse_rigid(worlds[i]))) for i in joints)
    document['bufferViews'].append(dict(buffer=0, byteOffset=len(blob), byteLength=len(matrices)))
    document['accessors'][skin['inverseBindMatrices']].update(
        bufferView=len(document['bufferViews'])-1, count=len(joints))
    blob.extend(matrices)
    document['buffers'][0]['byteLength'] = len(blob)
    return pack_glb(document, blob)


def humanoid_edit_glb(data):
    """Build a hip-pivot editing rig for Java humanoids (open or folded arms) and preserve bound geometry."""
    return _pelvis_edit_glb(
        data,
        required=('body', 'head', 'left_leg', 'right_leg'),
        required_any=((('left_arm', 'right_arm'), ('arms',)),),
        to_pelvis=('left_leg', 'right_leg'),
        to_body=('head', 'left_arm', 'right_arm', 'arms'),
        optional_parents={},
        hip_point=lambda pos: tuple((x + y) / 2 for x, y in zip(pos('left_leg'), pos('right_leg'))),
        error='Expected the native Mineprep Java humanoid. Use edit_rig=False for the raw rig.',
    )


def quadruped_edit_glb(data):
    """Build a hind-hip editing rig for Java quadrupeds and preserve bound geometry."""
    def hip(pos):
        left, right, body = pos('left_hind_leg'), pos('right_hind_leg'), pos('body')
        leg_mid = (left[2] + right[2]) / 2
        hip_z = min((body[2], leg_mid), key=abs)
        return ((left[0] + right[0]) / 2, (left[1] + right[1]) / 2, hip_z)

    return _pelvis_edit_glb(
        data,
        required=('body', 'head', 'left_front_leg', 'right_front_leg', 'left_hind_leg', 'right_hind_leg'),
        to_pelvis=('left_hind_leg', 'right_hind_leg'),
        to_body=('head', 'left_front_leg', 'right_front_leg'),
        optional_parents={
            'upper_body': 'body',
            'left_chest': 'body',
            'right_chest': 'body',
            'egg_belly': 'body',
            'hump': 'body',
            'head_parts': 'body',
            'neck': 'body',
            'tail': 'pelvis',
            'tail1': 'pelvis',
            'tail2': 'tail1',
        },
        nested_head_parents=('head_parts', 'neck'),
        hip_point=hip,
        error='Expected a compatible Mineprep Java quadruped. Use edit_rig=False for the raw rig.',
    )


_GLTF_COMP_FMT = {
    5120: ('b', 127.0),
    5121: ('B', 255.0),
    5122: ('h', 32767.0),
    5123: ('H', 65535.0),
    5125: ('I', None),
    5126: ('f', None),
}
_GLTF_TYPE_COMPS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT2': 4, 'MAT3': 9, 'MAT4': 16}


def _read_glb_accessor(document, binary, accessor_index):
    """Decode a scalar, vector, or matrix glTF accessor as (n_comp, values)."""
    acc = document['accessors'][accessor_index]
    n_comp = _GLTF_TYPE_COMPS[acc['type']]
    count = int(acc['count'])
    if 'bufferView' not in acc:
        return n_comp, [0.0] * (count * n_comp)
    comp_fmt, norm_scale = _GLTF_COMP_FMT[acc['componentType']]
    bv = document['bufferViews'][acc['bufferView']]
    unpacker = struct.Struct('<' + comp_fmt * n_comp)
    stride = bv.get('byteStride', unpacker.size)
    base = bv.get('byteOffset', 0) + acc.get('byteOffset', 0)
    normalized = bool(acc.get('normalized')) and norm_scale is not None
    signed = comp_fmt in ('b', 'h')
    values = []
    for k in range(count):
        items = unpacker.unpack_from(binary, base + k * stride)
        if normalized:
            if signed:
                values.extend(max(float(v) / norm_scale, -1.0) for v in items)
            else:
                values.extend(float(v) / norm_scale for v in items)
        else:
            values.extend(items)
    return n_comp, values


def _glb_node_local_mat4(node):
    """Return a glTF node's local 4x4 row-major transform matrix in meters."""
    if 'matrix' in node:
        m = node['matrix']
        return tuple(tuple(float(m[col * 4 + row]) for col in range(4)) for row in range(4))
    tx, ty, tz = (float(v) for v in node.get('translation', (0.0, 0.0, 0.0)))
    qx, qy, qz, qw = (float(v) for v in node.get('rotation', (0.0, 0.0, 0.0, 1.0)))
    sx, sy, sz = (float(v) for v in node.get('scale', (1.0, 1.0, 1.0)))
    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return (
        ((1.0 - 2.0 * (yy + zz)) * sx, 2.0 * (xy - wz) * sy, 2.0 * (xz + wy) * sz, tx),
        (2.0 * (xy + wz) * sx, (1.0 - 2.0 * (xx + zz)) * sy, 2.0 * (yz - wx) * sz, ty),
        (2.0 * (xz - wy) * sx, 2.0 * (yz + wx) * sy, (1.0 - 2.0 * (xx + yy)) * sz, tz),
        (0.0, 0.0, 0.0, 1.0),
    )


def _gltf_mat4_to_ue_cm(m):
    """Convert a glTF row-major matrix (meters, Y-up) to UE row-major (cm, Z-up)."""
    axes = (0, 2, 1)
    rows = [[float(m[axes[r]][axes[c]]) for c in range(3)] + [float(m[axes[r]][3]) * 100.0] for r in range(3)]
    rows.append([0.0, 0.0, 0.0, 1.0])
    return rows


def glb_bone_bounds(source, *, dominant_weight_only=True):
    """Compute per-bone UE local bounds (cm) directly from a skinned GLB payload or path."""
    data = Path(source).read_bytes() if isinstance(source, (str, os.PathLike)) else source
    document, binary = read_glb(data)
    nodes = document.get('nodes') or []
    skins = document.get('skins') or []
    meshes = document.get('meshes') or []
    if not skins or not skins[0].get('joints'):
        raise ValueError('GLB 缺少蒙皮骨骼信息')

    skin = skins[0]
    joints = list(skin['joints'])
    joint_set = set(joints)
    parent_of = {child: idx for idx, node in enumerate(nodes) for child in node.get('children', ())}
    worlds = {}

    def world_of(idx):
        if idx not in worlds:
            local = _glb_node_local_mat4(nodes[idx])
            worlds[idx] = _multiply(world_of(parent_of[idx]), local) if idx in parent_of else local
        return worlds[idx]

    if 'inverseBindMatrices' in skin:
        _, ibm_vals = _read_glb_accessor(document, binary, skin['inverseBindMatrices'])
        if len(ibm_vals) < len(joints) * 16:
            raise ValueError('GLB inverseBindMatrices 数量不足')
        ibms = [
            tuple(tuple(float(ibm_vals[k * 16 + col * 4 + row]) for col in range(4)) for row in range(4))
            for k in range(len(joints))
        ]
    else:
        ibms = [_inverse_rigid(world_of(node_idx)) for node_idx in joints]

    n_joints = len(joints)
    mins = [[float('inf'), float('inf'), float('inf')] for _ in range(n_joints)]
    maxs = [[float('-inf'), float('-inf'), float('-inf')] for _ in range(n_joints)]
    counts = [0] * n_joints

    mesh_bindings = [
        (mesh_idx, world_of(node_idx))
        for node_idx, node in enumerate(nodes)
        if 'mesh' in node and node.get('skin', 0) == 0
        for mesh_idx in (node['mesh'],)
    ] or [(mesh_idx, ((1., 0., 0., 0.), (0., 1., 0., 0.), (0., 0., 1., 0.), (0., 0., 0., 1.)))
          for mesh_idx in range(len(meshes))]

    for mesh_idx, mesh_world in mesh_bindings:
        if mesh_idx < 0 or mesh_idx >= len(meshes):
            continue
        to_joints = [_multiply(ibm, mesh_world) for ibm in ibms]
        for prim in meshes[mesh_idx].get('primitives', ()):
            attrs = prim.get('attributes', {})
            if 'POSITION' not in attrs or 'JOINTS_0' not in attrs:
                continue
            _, pos_vals = _read_glb_accessor(document, binary, attrs['POSITION'])
            j_comp, j_vals = _read_glb_accessor(document, binary, attrs['JOINTS_0'])
            n_verts = len(pos_vals) // 3
            if 'WEIGHTS_0' in attrs:
                w_comp, w_vals = _read_glb_accessor(document, binary, attrs['WEIGHTS_0'])
            else:
                w_comp, w_vals = 4, [1.0, 0.0, 0.0, 0.0] * n_verts
            if 'indices' in prim:
                _, idx_vals = _read_glb_accessor(document, binary, prim['indices'])
                vert_indices = set(int(v) for v in idx_vals)
            else:
                vert_indices = range(n_verts)

            for v in vert_indices:
                if v < 0 or v >= n_verts:
                    continue
                px, py, pz = pos_vals[v * 3], pos_vals[v * 3 + 1], pos_vals[v * 3 + 2]
                j_base, w_base = v * j_comp, v * w_comp
                if dominant_weight_only:
                    best_slot, best_w = -1, 0.0
                    for k in range(min(4, j_comp, w_comp)):
                        w = float(w_vals[w_base + k])
                        s = int(j_vals[j_base + k])
                        if w > best_w and 0 <= s < n_joints:
                            best_slot, best_w = s, w
                    slots = (best_slot,) if best_slot >= 0 else ()
                else:
                    slots = {
                        int(j_vals[j_base + k])
                        for k in range(min(4, j_comp, w_comp))
                        if float(w_vals[w_base + k]) > 1e-6 and 0 <= int(j_vals[j_base + k]) < n_joints
                    }
                for slot in slots:
                    m = to_joints[slot]
                    lx = m[0][0] * px + m[0][1] * py + m[0][2] * pz + m[0][3]
                    ly = m[1][0] * px + m[1][1] * py + m[1][2] * pz + m[1][3]
                    lz = m[2][0] * px + m[2][1] * py + m[2][2] * pz + m[2][3]
                    ux, uy, uz = lx * 100.0, lz * 100.0, ly * 100.0
                    bmin, bmax = mins[slot], maxs[slot]
                    if ux < bmin[0]: bmin[0] = ux
                    if uy < bmin[1]: bmin[1] = uy
                    if uz < bmin[2]: bmin[2] = uz
                    if ux > bmax[0]: bmax[0] = ux
                    if uy > bmax[1]: bmax[1] = uy
                    if uz > bmax[2]: bmax[2] = uz
                    counts[slot] += 1

    records = []
    seen = set()
    for slot, node_idx in enumerate(joints):
        parent_idx = parent_of.get(node_idx)
        in_skin = parent_idx in joint_set
        parent_name = str(nodes[parent_idx].get('name', '')) if in_skin else ''
        local_gltf = _glb_node_local_mat4(nodes[node_idx]) if in_skin else world_of(node_idx)
        bone_name = str(nodes[node_idx].get('name', ''))
        if bone_name in seen:
            continue
        seen.add(bone_name)
        has_bounds = counts[slot] > 0
        records.append({
            'bone_name': bone_name,
            'parent_name': parent_name,
            'local_mat4': _gltf_mat4_to_ue_cm(local_gltf),
            'local_min': list(mins[slot]) if has_bounds else [0.0, 0.0, 0.0],
            'local_max': list(maxs[slot]) if has_bounds else [0.0, 0.0, 0.0],
            'vertex_count': counts[slot],
            'has_bounds': has_bounds,
        })
    return records
