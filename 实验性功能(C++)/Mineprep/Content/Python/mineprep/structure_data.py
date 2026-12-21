"""结构数据：数值化方块容器、邻格查询与 BPT/BRT 贴图编码（不依赖 Unreal）。"""
import json
import math
from pathlib import Path
import numpy as np
from mineprep.math_tools import IDENTITY_QUATERNION, MAX_PACKED_SCALE, normalize_quaternions, validate_packed


ENCODING_VERSION = 'bpt-brt-f32-4'
BRT_EXPONENT_BIAS = np.uint32(0x00800000)


def decode_varints(raw):
    """将 Sponge schematic 的 VarInt 字节流批量解码为 uint32 调色板索引数组。"""
    b = np.frombuffer(raw, np.uint8)
    high = np.flatnonzero(b >= 128)
    if not len(high):
        return b.astype(np.uint32)
    if high[-1] == len(b)-1:
        raise ValueError('Schematic VarInt is truncated')
    if np.all(b[high+1] < 128):
        values = b[b < 128].astype(np.uint32)
        values[high-np.arange(len(high))] = ((b[high].astype(np.uint32) & 127)
                                           | (b[high+1].astype(np.uint32) << 7))
        return values
    ends = np.flatnonzero(b < 128)
    starts = np.r_[0, ends[:-1]+1]
    lengths = ends-starts+1
    if np.any(lengths > 5) or np.any((lengths == 5) & (b[ends] > 15)):
        raise ValueError('Schematic palette ID exceeds uint32')
    values = np.zeros(len(ends), np.uint32)
    for shift in range(int(lengths.max())):
        active = lengths > shift
        values[active] |= (b[starts[active]+shift].astype(np.uint32) & 127) << (7*shift)
    return values


class CellData:
    """用稀疏坐标数组与调色板索引存储非空气方块，加速邻格查询与内部剔除。

    palette[0] 固定为空气，有效方块的调色板索引从 1 开始。
    包围盒在 2 GiB 限制内时构建三维网格索引，超大跨度结构则回退为排序二分查找。
    """
    def __init__(self, xyz=(), types=(), palette=(), source_size=None):
        self.palette = [{'name':'air', 'properties':{}}, *palette]
        self.source_size = source_size
        p = np.asarray(xyz, np.int64).reshape(-1, 3)
        t = np.asarray(types, np.int64)
        valid = (t >= 0) & (t < len(palette))
        keep = np.zeros(len(t), bool)
        nonair = np.array([c['name'] != 'air' for c in palette], bool)
        keep[valid] = nonair[t[valid]]
        self.xyz, self.types = p[keep], (t[keep]+1).astype(np.uint32)
        self._ids = None
        self._index = None

    @classmethod
    def linear(cls, values, size, palette, *, order='yzx', source_size=None):
        """从一维数组按尺寸展开非空气方块的坐标（默认按 schematic 的 YZX 顺序）。"""
        values = np.asarray(values).reshape(-1)[:math.prod(size)]
        if not len(values):
            return cls(palette=palette, source_size=source_size)
        valid = (values >= 0) & (values < len(palette))
        nonair = np.array([c['name'] != 'air' for c in palette], bool)
        keep = np.zeros(len(values), bool)
        keep[valid] = nonair[values[valid]]
        linear = np.flatnonzero(keep)
        if not len(linear):
            return cls(palette=palette, source_size=source_size)
        xsize, ysize, zsize = size
        if order == 'yzx':
            y, rem = np.divmod(linear, xsize*zsize)
            z, x = np.divmod(rem, xsize)
        else:
            x, rem = np.divmod(linear, ysize*zsize)
            y, z = np.divmod(rem, zsize)
        return cls(np.column_stack((x,y,z)), values[linear], palette, source_size)

    @classmethod
    def from_cells(cls, cells):
        palette, ids, types = [], {}, []
        for cell in cells.values():
            key = cell['name'], frozenset((cell.get('properties') or {}).items())
            if key not in ids:
                ids[key] = len(palette)
                palette.append(cell)
            types.append(ids[key])
        return cls(list(cells), types, palette)

    def __len__(self):
        return len(self.xyz)

    def __iter__(self):
        return (tuple(map(int, p)) for p in self.xyz)

    def items(self):
        # 分批转为 Python 元组，避免一次性分配超大列表
        for start in range(0,len(self),65536):
            points = self.xyz[start:start+65536].tolist()
            for p,t in zip(points,self.types[start:start+65536]):
                yield tuple(p), self.palette[t]

    def to_cells(self):
        return {p:{'name':c['name'], 'properties':dict(c.get('properties') or {})}
                for p,c in self.items()}

    def bounds(self):
        if not len(self):
            return None
        return self.xyz.min(axis=0), self.xyz.max(axis=0)+1

    def positions(self, predicate):
        flags = np.array([predicate(c) for c in self.palette], bool)
        return map(tuple, self.xyz[flags[self.types]])

    def _lookup(self, points):
        """查询坐标对应的行号（从 1 开始），未找到返回 0。"""
        points = np.asarray(points, np.int64).reshape(-1,3)
        result = np.zeros(len(points), np.uint32)
        if not len(self):
            return result
        if self._index is None:
            lo, hi = self.bounds()
            shape = hi-lo+2
            if math.prod(map(int,shape)) <= 536_870_912:  # 2 GiB of uint32 rows
                grid = np.zeros(tuple(shape), np.uint32)
                q = self.xyz-lo+1
                grid[tuple(q.T)] = np.arange(1,len(self)+1,dtype=np.uint32)
                self._index = grid, lo-1
            else:
                order = np.lexsort(self.xyz[:,::-1].T)
                keys = self.xyz[order].view([('x',np.int64),('y',np.int64),('z',np.int64)]).ravel()
                self._index = keys, order
        index, offset = self._index
        if index.ndim == 3:
            q = points-offset
            inside = np.all((q >= 0) & (q < index.shape),axis=1)
            result[inside] = index[tuple(q[inside].T)]
        else:
            keys = np.ascontiguousarray(points).view(index.dtype).ravel()
            at = np.minimum(np.searchsorted(index,keys),len(index)-1)
            found = index[at] == keys
            result[found] = offset[at[found]]+1
        return result

    def get(self, point):
        row = int(self._lookup([point])[0])
        return self.palette[self.types[row-1]] if row else None

    __getitem__ = get

    def __setitem__(self, point, cell):
        if self._ids is None:
            self._ids = {(c['name'],frozenset((c.get('properties') or {}).items())):i
                         for i,c in enumerate(self.palette)}
        key = cell['name'], frozenset((cell.get('properties') or {}).items())
        if key not in self._ids:
            self._ids[key] = len(self.palette)
            self.palette.append(cell)
        row = int(self._lookup([point])[0])-1
        self.types[row] = self._ids[key]

    def cull(self, mode, facts):
        if not len(self) or mode not in (1,2,3):
            return self
        full, opaque = np.zeros(len(self.palette),bool), np.zeros(len(self.palette),bool)
        water = np.array([c['name'] in ('water','flowing_water') for c in self.palette],bool)
        names = {}
        name_ids = []
        for i,c in enumerate(self.palette):
            name = c['name']
            name_ids.append(names.setdefault(name,len(names)))
            if name != 'air' and not water[i]:
                full[i] = facts.full(name,c.get('properties') or {})
                if mode != 1 and full[i]:
                    opaque[i] = facts.opaque(name,c.get('properties') or {})
        name_ids = np.asarray(name_ids,np.uint32)
        t = self.types
        transparent = full & ~opaque
        hidden = (full | water)[t]
        center_names = name_ids[t]
        center_water, center_opaque, center_transparent = water[t], opaque[t], transparent[t]
        if self._index is None:
            self._lookup(self.xyz[:1])
        index, origin = self._index
        local = (self.xyz-origin).T if index.ndim == 3 else None
        for offset in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
            if local is None:
                rows = self._lookup(self.xyz+offset)
            else:
                # 网格四周留有 1 格边距，六个方向的邻格查询均在数组范围内
                key = [local[i]+d if d else local[i] for i,d in enumerate(offset)]
                rows = index[tuple(key)]
            other = np.zeros(len(self),np.uint32)
            found = rows != 0
            other[found] = t[rows[found]-1]
            same = center_names == name_ids[other]
            if mode == 1:
                hidden &= (full | water)[other] & same
            else:
                hidden &= ((center_water & water[other]) | (center_opaque & opaque[other])
                           | (center_transparent & (opaque[other] | (transparent[other] & same))))
        keep = ~hidden
        if mode == 3 and np.any(keep):
            p = self.xyz[keep]
            lo, hi = p.min(axis=0), p.max(axis=0)
            keep &= ((self.xyz[:,1] != lo[1]) & (self.xyz[:,0] != lo[0]) & (self.xyz[:,0] != hi[0])
                     & (self.xyz[:,2] != lo[2]) & (self.xyz[:,2] != hi[2]))
        self.xyz, self.types = self.xyz[keep], t[keep]
        self._index = None
        return self


def pack_brt(rot, scale):
    """将单位四元数 [N, 4] 与局部缩放 [N, 3] 打包为 RGBA float32 [N, 4]。

    每个通道高 16 位存四元数分量 (half)，低 16 位前 3 通道存缩放基底 (half)，
    第 4 通道低 16 位存 uint16 三轴 5-bit 大数整数补偿 (0..31)，整体加 0x00800000u 偏置。
    """
    q = normalize_quaternions(rot, count=None)
    s = np.asarray(scale, dtype=np.float32)
    if s.ndim != 2 or s.shape != (len(q), 3):
        raise ValueError('scale: needs [N, 3] array matching rot')
    if not np.isfinite(s).all() or np.any(s <= 0) or np.any(s > MAX_PACKED_SCALE):
        raise ValueError(f'scale: needs finite values in (0, {int(MAX_PACKED_SCALE)}]')
    if not len(q):
        return np.empty((0, 4), dtype=np.float32)

    q_h16 = q.astype(np.float16).view(np.uint16).astype(np.uint32)

    s_clamped = np.minimum(s, np.float32(65504.0))
    base_h = s_clamped.astype(np.float16)
    base_u16 = base_h.view(np.uint16).copy()
    large = s > np.float32(2048.0)
    over = large & (base_h.astype(np.float32) > s)
    base_u16[over] -= np.uint16(1)
    base_f32 = base_u16.view(np.float16).astype(np.float32)

    rem = np.zeros(s.shape, dtype=np.uint32)
    if np.any(large):
        rem_large = np.rint(s[large] - base_f32[large]).astype(np.int64)
        rem[large] = np.clip(rem_large, 0, 31).astype(np.uint32)
    comp = rem[:, 0] | (rem[:, 1] << np.uint32(5)) | (rem[:, 2] << np.uint32(10))

    low = np.column_stack((base_u16.astype(np.uint32), comp))
    packed = (low | (q_h16 << np.uint32(16))) + BRT_EXPONENT_BIAS
    return np.ascontiguousarray(packed.view(np.float32))


def unpack_brt(brt, *, bgra=False):
    """按与 PCG/Niagara HLSL 完全一致的规则解包 BRT 像素，返回 (quat[..., 4], scale[..., 3])。"""
    arr = np.asarray(brt, dtype=np.float32)
    if arr.ndim < 1 or arr.shape[-1] != 4:
        raise ValueError('brt: last dimension must be 4')
    if bgra:
        arr = arr[..., [2, 1, 0, 3]]
    bits = np.ascontiguousarray(arr).view(np.uint32) - BRT_EXPONENT_BIAS
    q = (bits >> np.uint32(16)).astype(np.uint16).view(np.float16).astype(np.float32)
    norms = np.linalg.norm(q, axis=-1, keepdims=True)
    quat = np.divide(q, norms, out=np.zeros_like(q), where=norms != 0)
    low_xyz = (bits[..., :3] & np.uint32(0xFFFF)).astype(np.uint16).view(np.float16).astype(np.float32)
    comp = bits[..., 3] & np.uint32(0xFFFF)
    rem = np.stack((
        (comp & np.uint32(31)).astype(np.float32),
        ((comp >> np.uint32(5)) & np.uint32(31)).astype(np.float32),
        ((comp >> np.uint32(10)) & np.uint32(31)).astype(np.float32),
    ), axis=-1)
    return quat, low_xyz + rem


def encode_arrays(payloads, max_side=16384):
    """将各模型的 pos/rot/scale 实例数组编码为正方形 BPT（位置与类型 ID）和 BRT（位打包四元数与缩放）BGRA 像素矩阵。"""
    # 先校验所有模型数据，通过后再分配纹理内存
    payloads = {name: validate_packed(p) for name, p in payloads.items()}
    if len(payloads) > 2**24:
        raise ValueError('mesh type IDs exceed float32 texture integer precision')
    count = sum(len(p['pos']) for p in payloads.values())
    if count <= 0:
        raise ValueError('structure contains no instances')
    side = int(np.ceil(np.sqrt(count)))
    if side > max_side:
        raise ValueError(f'texture {side}×{side} exceeds max_side={max_side}')
    bpt = np.zeros((side*side, 4), np.float32)
    bpt[:, 3] = -1
    identity_brt = pack_brt(
        np.asarray([IDENTITY_QUATERNION], np.float32),
        np.ones((1, 3), np.float32),
    )[0, [2, 1, 0, 3]]
    brt = np.broadcast_to(identity_brt, (side*side, 4)).copy()
    cursor = 0
    for type_id, payload in enumerate(payloads.values()):
        pos, rot, scale = payload['pos'], payload['rot'], payload['scale']
        n = len(pos)
        dest = slice(cursor, cursor+n)
        bpt[dest, :3], bpt[dest, 3] = pos[:, ::-1]/100, type_id
        if n:
            brt[dest] = pack_brt(rot, scale)[:, [2, 1, 0, 3]]
        cursor += n
    return bpt.reshape(side, side, 4), brt.reshape(side, side, 4)


def write_structure_textures(payloads, directory, name='structure', max_side=16384):
    """将实例数据写成 32-bit FLOAT EXR：{name}_BPT.exr、{name}_BRT.exr 和 {name}_names.json。"""
    import cv2
    if not name or Path(name).name != name or '/' in name or '\\' in name:
        raise ValueError('name must be a filename stem')
    bpt, brt = encode_arrays(payloads, max_side)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    options = [cv2.IMWRITE_EXR_TYPE, cv2.IMWRITE_EXR_TYPE_FLOAT]
    paths = {'side': int(bpt.shape[0])}
    for suffix, pixels in (('BPT', bpt), ('BRT', brt)):
        ok, encoded = cv2.imencode('.exr', pixels, options)
        if not ok:
            raise RuntimeError(f'{suffix} EXR encoding failed')
        path = directory / f'{name}_{suffix}.exr'
        path.write_bytes(encoded.tobytes())
        paths[suffix] = str(path)
    paths['mapping'] = {i: n for i, n in enumerate(payloads)}
    (directory / f'{name}_names.json').write_text(
        json.dumps(paths['mapping'], ensure_ascii=False, indent=2), encoding='utf-8')
    return paths
