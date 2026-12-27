"""Auto-generate riding/mount SkeletalMeshSockets (mount / mount2 / mount3 / mount4).

Pure-Python geometry computation is decoupled from Unreal Engine so it can be
unit-tested offline. Coordinates follow Mineprep's Z-up, +X-forward convention
and are calibrated to ``MC_原版_坐idle`` (sitting pelvis at Z=16.23 cm, seated
underside at ~3.7 cm -> seat Z ≈ surface top Z - 5.0 cm).
"""
from __future__ import annotations

import math

from .physics import _compute_component_matrices, _mat4_inverse_affine, _mat4_transform_point

MOUNT_SOCKET_NAMES = ('mount', 'mount2', 'mount3', 'mount4')

_SHARED_SKELETON_PREFIXES = (
    '/Game/Mineprep/生物模型rigs/Mob/Core/SK_MC_Biped_',
)

_VARIANT_SUFFIXES = (
    '_extrudebody', '_extrudehead', '_extrude',
    '_segment', '_sharp', '_smooth',
    '_bevel', '_body', '_head', '_raw',
    '_2d', '_3d', '_baby',
)

_CAMEL_IDS = frozenset({'camel', 'camel_husk'})
_HORSE_IDS = frozenset({'horse', 'donkey', 'mule', 'skeleton_horse', 'zombie_horse'})
_GHAST_IDS = frozenset({'happy_ghast', 'ghast'})
_NAUTILUS_IDS = frozenset({'nautilus', 'zombie_nautilus'})
_SPIDER_IDS = frozenset({'spider', 'cave_spider'})
_LONG_TWO_SEAT_IDS = frozenset({'ender_dragon', 'sniffer'})
_UPRIGHT_NON_BIPED_IDS = frozenset({
    'warden', 'creaking', 'creeper', 'snow_golem',
    'blaze', 'breeze', 'wither', 'allay', 'vex',
})
_MINI_HEAD_MOUNT_IDS = frozenset({'allay', 'vex'})


# ---------------------------------------------------------------------------
# Pure-Python 4x4 affine math (column-vector M = T * R * S, matches physics.py)
# ---------------------------------------------------------------------------

def _rot3_from_mat4(m: list[list[float]]) -> list[list[float]]:
    """Extract orthonormal rotation columns from affine 4x4 matrix m."""
    cols = []
    for c in range(3):
        vx, vy, vz = m[0][c], m[1][c], m[2][c]
        n = math.sqrt(vx * vx + vy * vy + vz * vz)
        if n <= 1e-12:
            cols.append((1.0 if c == 0 else 0.0, 1.0 if c == 1 else 0.0, 1.0 if c == 2 else 0.0))
        else:
            cols.append((vx / n, vy / n, vz / n))
    return [
        [cols[0][0], cols[1][0], cols[2][0]],
        [cols[0][1], cols[1][1], cols[2][1]],
        [cols[0][2], cols[1][2], cols[2][2]],
    ]


def _ue_yaw_rot3(yaw_deg: float) -> list[list[float]]:
    """UE left-handed Z-up yaw rotation matrix (+X rotates toward +Y)."""
    rad = math.radians(yaw_deg)
    c, s = math.cos(rad), math.sin(rad)
    return [
        [c, -s, 0.0],
        [s,  c, 0.0],
        [0.0, 0.0, 1.0],
    ]


def _rot3_transpose_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [
            a[0][r] * b[0][c] + a[1][r] * b[1][c] + a[2][r] * b[2][c]
            for c in range(3)
        ]
        for r in range(3)
    ]


def _rot3_to_ue_rotator(r: list[list[float]]) -> tuple[float, float, float]:
    """Convert orthonormal UE rotation matrix (column basis X, Y, Z) to (pitch, yaw, roll) deg."""
    # Matches UE FRotationMatrix::Rotator():
    # XAxis = (cp*cy, cp*sy, sp)
    # YAxis = (sr*sp*cy - cr*sy, sr*sp*sy + cr*cy, -sr*cp)
    # ZAxis = (-cr*sp*cy - sr*sy, -cr*sp*sy + sr*cy, cr*cp)
    x0, x1, x2 = r[0][0], r[1][0], r[2][0]
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, x2))))
    if abs(x2) < 1.0 - 1e-6:
        yaw = math.degrees(math.atan2(x1, x0))
        roll = math.degrees(math.atan2(-r[2][1], r[2][2]))
    else:
        yaw = math.degrees(math.atan2(-r[0][1], r[1][1]))
        roll = 0.0
    return (
        0.0 if abs(pitch) < 1e-4 else round(pitch, 2),
        0.0 if abs(yaw) < 1e-4 else round(yaw, 2),
        0.0 if abs(roll) < 1e-4 else round(roll, 2),
    )


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _normalize_mob_id(mob_id: str | None) -> str:
    s = str(mob_id or '').strip().lower()
    if s.startswith('skm_'):
        s = s[4:]
    changed = True
    while changed and s:
        changed = False
        for suf in _VARIANT_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[:-len(suf)]
                changed = True
    return s


# ---------------------------------------------------------------------------
# Pure-Python component-space bounds & mount socket layout computation
# ---------------------------------------------------------------------------

def compute_component_bone_bounds(records: list[dict]) -> dict[str, dict]:
    """Resolve component-space transforms and AABBs from bone local bounds records."""
    by_name = {str(r['bone_name']): r for r in (records or ()) if r and r.get('bone_name')}
    cs_mats = _compute_component_matrices(list(by_name.values()))

    out: dict[str, dict] = {}
    for name, rec in by_name.items():
        mat = cs_mats[name]
        entry = {
            'bone_name': name,
            'parent_name': str(rec.get('parent_name') or ''),
            'cs_mat4': mat,
            'bone_cs': (mat[0][3], mat[1][3], mat[2][3]),
            'has_bounds': bool(rec.get('has_bounds')),
            'vertex_count': int(rec.get('vertex_count') or 0),
        }
        if entry['has_bounds']:
            lmin = rec['local_min']
            lmax = rec['local_max']
            xs = (float(lmin[0]), float(lmax[0]))
            ys = (float(lmin[1]), float(lmax[1]))
            zs = (float(lmin[2]), float(lmax[2]))
            pts = [_mat4_transform_point(mat, (x, y, z)) for x in xs for y in ys for z in zs]
            entry['cs_min'] = (
                min(p[0] for p in pts),
                min(p[1] for p in pts),
                min(p[2] for p in pts),
            )
            entry['cs_max'] = (
                max(p[0] for p in pts),
                max(p[1] for p in pts),
                max(p[2] for p in pts),
            )
        out[name] = entry
    return out


def _make_socket_spec(
    bones: dict[str, dict],
    socket_name: str,
    bone_name: str,
    cs_loc: tuple[float, float, float],
    yaw_deg: float = 0.0,
) -> dict:
    bone = bones[bone_name]
    mat = bone['cs_mat4']
    rx, ry, rz = _mat4_transform_point(_mat4_inverse_affine(mat), cs_loc)
    bone_rot = _rot3_from_mat4(mat)
    target_rot = _ue_yaw_rot3(yaw_deg)
    rel_rot = _rot3_to_ue_rotator(_rot3_transpose_mul(bone_rot, target_rot))
    return {
        'socket_name': socket_name,
        'bone_name': bone_name,
        'relative_location': (round(rx, 2), round(ry, 2), round(rz, 2)),
        'relative_rotation': rel_rot,
        'component_location': (round(cs_loc[0], 1), round(cs_loc[1], 1), round(cs_loc[2], 1)),
        'component_yaw': round(yaw_deg, 1),
        'force_always_animated': True,
    }


def _seat_z_pad(height_z: float) -> float:
    return 5.0 if height_z >= 35.0 else 3.5


def _sym_y(bmin_y: float, bmax_y: float) -> float:
    mid_y = 0.5 * (bmin_y + bmax_y)
    return 0.0 if abs(mid_y) < 12.0 else round(mid_y, 1)


def _overall_z_bounds(bones: dict[str, dict]) -> tuple[float, float]:
    bounded = [b for b in bones.values() if b['has_bounds']]
    if not bounded:
        return (0.0, 0.0)
    return (
        min(b['cs_min'][2] for b in bounded),
        max(b['cs_max'][2] for b in bounded),
    )


def _pick_generic_host_bone(bones: dict[str, dict], base_id: str) -> str | None:
    if base_id in _NAUTILUS_IDS and 'shell' in bones and bones['shell']['has_bounds']:
        return 'shell'
    if base_id == 'shulker' and 'lid' in bones and bones['lid']['has_bounds']:
        return 'lid'
    if base_id in _SPIDER_IDS:
        for bn in ('body1', 'body0'):
            if bn in bones and bones[bn]['has_bounds']:
                return bn
    if base_id == 'salmon' and 'body_front' in bones and bones['body_front']['has_bounds']:
        return 'body_front'
    if base_id == 'magma_cube' and 'cube0' in bones and bones['cube0']['has_bounds']:
        return 'cube0'

    priority = (
        'shell', 'lid', 'body1', 'body_front', 'body', 'upper_body',
        'cube0', 'cube', 'segment1', 'layer0', 'ribcage', 'head',
    )
    for bn in priority:
        if bn in bones and bones[bn]['has_bounds']:
            return bn

    bounded = [b for b in bones.values() if b['has_bounds']]
    if not bounded:
        return next(iter(bones), None)

    def volume(b):
        cmin, cmax = b['cs_min'], b['cs_max']
        return max(0.0, cmax[0] - cmin[0]) * max(0.0, cmax[1] - cmin[1]) * max(0.0, cmax[2] - cmin[2])

    return max(bounded, key=volume)['bone_name']


def _compute_upright_specs(bones: dict[str, dict], base_id: str) -> list[dict]:
    # Pick torso mount host: prefer upper_body (bend rigs) -> body -> ribcage -> head
    host = None
    for bn in ('upper_body', 'body', 'ribcage', 'head'):
        if bn in bones and bones[bn]['has_bounds']:
            host = bn
            break
    if host is None:
        host = _pick_generic_host_bone(bones, base_id)
    if host is None:
        return []

    _, total_max_z = _overall_z_bounds(bones)
    # Determine effective torso vertical & depth bounds (combine body + upper_body for bend rigs)
    torso_bones = [bones[bn] for bn in ('body', 'upper_body') if bn in bones and bones[bn]['has_bounds']]
    if not torso_bones:
        torso_bones = [bones[host]]
    torso_min_x = min(b['cs_min'][0] for b in torso_bones)
    torso_max_x = max(b['cs_max'][0] for b in torso_bones)
    torso_min_z = min(b['cs_min'][2] for b in torso_bones)
    torso_max_z = max(b['cs_max'][2] for b in torso_bones)
    torso_y = _sym_y(
        min(b['cs_min'][1] for b in torso_bones),
        max(b['cs_max'][1] for b in torso_bones),
    )

    # Head top (prefer head bone itself over tall hats/antennas like witch hat or warden antlers)
    head_bone = bones.get('head')
    if head_bone and head_bone['has_bounds']:
        head_top_z = head_bone['cs_max'][2]
        head_mid_x = 0.5 * (head_bone['cs_min'][0] + head_bone['cs_max'][0])
        if abs(head_mid_x) < 10.0:
            head_mid_x = 0.0
    else:
        head_top_z = total_max_z
        head_mid_x = 0.0

    # Mini upright mobs (allay, vex, or tiny babies < 90 cm tall): single top seat
    if base_id in _MINI_HEAD_MOUNT_IDS or total_max_z < 90.0:
        z_top = max(head_top_z, total_max_z) - 4.0
        return [_make_socket_spec(bones, 'mount', host, (head_mid_x, torso_y, z_top), 0.0)]

    # Clamp lower waist height for long-robed mobs (evoker/vindicator/pillager/zombie_villager)
    # whose body mesh extends down over the legs, using pelvis pivot if available.
    torso_h = torso_max_z - torso_min_z
    effective_waist_z = torso_min_z
    pelvis = bones.get('pelvis')
    if pelvis is not None and pelvis['bone_cs'][2] > effective_waist_z + 10.0:
        effective_waist_z = pelvis['bone_cs'][2]
    elif torso_h > 95.0 and base_id not in ('iron_golem', 'warden'):
        effective_waist_z = max(effective_waist_z, torso_max_z - 75.0)
    eff_h = max(20.0, torso_max_z - effective_waist_z)

    # Back-carry seat (mount): rider torso half-depth is 12.5 cm + clearance behind back
    back_clear = _clamp(23.0 - 0.1 * max(0.0, (torso_max_x - torso_min_x) - 25.0), 19.0, 24.0)
    back_x = torso_min_x - back_clear
    back_z = effective_waist_z + 0.31 * eff_h

    # Shoulder/head-top seat (mount2)
    top_z = head_top_z - 5.0

    return [
        _make_socket_spec(bones, 'mount', host, (back_x, torso_y, back_z), 0.0),
        _make_socket_spec(bones, 'mount2', host, (head_mid_x, torso_y, top_z), 0.0),
    ]


def compute_mount_sockets(
    records: list[dict],
    *,
    mob_id: str | None = None,
    rig_profile: str | None = None,
) -> list[dict]:
    """Compute mount socket specifications (mount..mount4) from bone local bounds."""
    return _layout(compute_component_bone_bounds(records), mob_id, rig_profile)


def _layout(bones, mob_id, rig_profile):
    if not any(b['has_bounds'] for b in bones.values()):
        return []

    base_id = _normalize_mob_id(mob_id)
    profile = str(rig_profile or '').strip().lower()

    # 1. Camel family: front & back seats flanking the hump on the flat back (matching vanilla MC)
    if base_id in _CAMEL_IDS and 'body' in bones and bones['body']['has_bounds']:
        body = bones['body']
        bmin_x, bmax_x = body['cs_min'][0], body['cs_max'][0]
        bmax_z = body['cs_max'][2]
        body_len = bmax_x - bmin_x
        body_h = bmax_z - body['cs_min'][2]
        seat_z = bmax_z - _seat_z_pad(body_h)
        y = _sym_y(body['cs_min'][1], body['cs_max'][1])
        hump = bones.get('hump')
        if hump and hump['has_bounds']:
            hmin_x, hmax_x = hump['cs_min'][0], hump['cs_max'][0]
            front_x = min(hmax_x + 0.086 * body_len, bmax_x - 0.18 * body_len)
            front_x = _clamp(front_x, hmax_x + 6.0, bmax_x - 10.0)
            specs = [_make_socket_spec(bones, 'mount', 'body', (front_x, y, seat_z), 0.0)]
            if body_len >= 100.0:
                back_x = max(hmin_x - 0.182 * body_len, bmin_x + 0.11 * body_len)
                back_x = _clamp(back_x, bmin_x + 12.0, hmin_x - 18.0)
                specs.append(_make_socket_spec(bones, 'mount2', 'body', (back_x, y, seat_z), 0.0))
            return specs

    # 2. Horse / donkey / mule family: primary saddle + optional 2nd seat on adult backs
    if base_id in _HORSE_IDS and 'body' in bones and bones['body']['has_bounds']:
        body = bones['body']
        bmin_x, bmax_x = body['cs_min'][0], body['cs_max'][0]
        bmax_z = body['cs_max'][2]
        body_len = bmax_x - bmin_x
        body_h = bmax_z - body['cs_min'][2]
        seat_z = bmax_z - _seat_z_pad(body_h)
        y = _sym_y(body['cs_min'][1], body['cs_max'][1])
        neck_min_x = None
        for nb in ('head_parts', 'neck', 'head'):
            if nb in bones and bones[nb]['has_bounds']:
                neck_min_x = bones[nb]['cs_min'][0]
                break
        mid_x = 0.5 * (bmin_x + bmax_x)
        front_x = mid_x
        if neck_min_x is not None:
            front_x = min(front_x, neck_min_x - 26.0)
        front_x = _clamp(front_x, bmin_x + 0.35 * body_len, bmax_x - 0.35 * body_len)
        specs = [_make_socket_spec(bones, 'mount', 'body', (front_x, y, seat_z), 0.0)]
        if body_len >= 110.0:
            back_x = max(bmin_x + 0.15 * body_len, front_x - max(48.0, 0.34 * body_len))
            specs.append(_make_socket_spec(bones, 'mount2', 'body', (back_x, y, seat_z), 0.0))
        return specs

    # 3. Ghast & Happy Ghast: 4 outward-facing top-edge seats for adult cubes, single top seat for ghastling
    if base_id in _GHAST_IDS:
        host = 'body' if ('body' in bones and bones['body']['has_bounds']) else _pick_generic_host_bone(bones, base_id)
        if host and bones[host]['has_bounds']:
            b = bones[host]
            len_x = b['cs_max'][0] - b['cs_min'][0]
            len_y = b['cs_max'][1] - b['cs_min'][1]
            mid_x = 0.5 * (b['cs_min'][0] + b['cs_max'][0])
            mid_y = _sym_y(b['cs_min'][1], b['cs_max'][1])
            seat_z = b['cs_max'][2] - _seat_z_pad(b['cs_max'][2] - b['cs_min'][2])
            if len_x >= 180.0 and len_y >= 180.0:
                rx = round(0.36 * len_x, 1)
                ry = round(0.36 * len_y, 1)
                return [
                    _make_socket_spec(bones, 'mount',  host, (mid_x + rx, mid_y,      seat_z),   0.0),
                    _make_socket_spec(bones, 'mount2', host, (mid_x,      mid_y - ry, seat_z), -90.0),
                    _make_socket_spec(bones, 'mount3', host, (mid_x,      mid_y + ry, seat_z),  90.0),
                    _make_socket_spec(bones, 'mount4', host, (mid_x - rx, mid_y,      seat_z), 180.0),
                ]
            return [_make_socket_spec(bones, 'mount', host, (mid_x, mid_y, seat_z), 0.0)]

    # 4. Large long-backed two-seaters (ender_dragon, sniffer)
    if base_id in _LONG_TWO_SEAT_IDS and 'body' in bones and bones['body']['has_bounds']:
        b = bones['body']
        bmin_x, bmax_x = b['cs_min'][0], b['cs_max'][0]
        len_x = bmax_x - bmin_x
        y = _sym_y(b['cs_min'][1], b['cs_max'][1])
        seat_z = b['cs_max'][2] - _seat_z_pad(b['cs_max'][2] - b['cs_min'][2])
        if len_x >= 200.0:
            if base_id == 'ender_dragon':
                front_x = bmax_x - 0.24 * len_x
                back_x = bmax_x - 0.45 * len_x
            else:
                front_x = bmin_x + 0.62 * len_x
                back_x = bmin_x + 0.32 * len_x
            return [
                _make_socket_spec(bones, 'mount',  'body', (front_x, y, seat_z), 0.0),
                _make_socket_spec(bones, 'mount2', 'body', (back_x,  y, seat_z), 0.0),
            ]

    # 5. Upright bipedal / humanoid mobs
    if profile == 'biped' or base_id in _UPRIGHT_NON_BIPED_IDS:
        return _compute_upright_specs(bones, base_id)

    # 6. Generic horizontal / quadruped / aquatic / flying / cube / CEM mob
    host = _pick_generic_host_bone(bones, base_id)
    if host is None:
        return []
    b = bones[host]
    if not b['has_bounds']:
        return [_make_socket_spec(bones, 'mount', host, b['bone_cs'], 0.0)]

    bmin_x, bmax_x = b['cs_min'][0], b['cs_max'][0]
    bmin_z, bmax_z = b['cs_min'][2], b['cs_max'][2]
    len_x = bmax_x - bmin_x
    height_z = bmax_z - bmin_z
    mid_x = 0.5 * (bmin_x + bmax_x)
    y = _sym_y(b['cs_min'][1], b['cs_max'][1])

    # Avoid clipping into a forward-mounted head on quadrupeds / creatures
    if host != 'head' and 'head' in bones and bones['head']['has_bounds'] and len_x > 25.0:
        h_min_x = bones['head']['cs_min'][0]
        if h_min_x > mid_x:
            mid_x = min(mid_x, h_min_x - 14.0)
            mid_x = _clamp(mid_x, bmin_x + 0.25 * len_x, bmax_x - 0.25 * len_x)

    seat_z = bmax_z - _seat_z_pad(height_z)
    return [_make_socket_spec(bones, 'mount', host, (mid_x, y, seat_z), 0.0)]


# ---------------------------------------------------------------------------
# Unreal Engine integration (Editor only)
# ---------------------------------------------------------------------------

def _is_shared_skeleton(skel) -> bool:
    if skel is None:
        return False
    import unreal
    path = skel.get_path_name().split('.')[0]
    if any(path.startswith(prefix) for prefix in _SHARED_SKELETON_PREFIXES):
        return True
    from mineprep.model.assets import FAMILY
    return bool(str(unreal.EditorAssetLibrary.get_metadata_tag(skel, FAMILY) or '').strip())


def _existing_socket_map(skm) -> dict[str, tuple[object, str]]:
    """Return {socket_name: (socket_obj, outer_class_name)} with mesh sockets taking precedence."""
    found: dict[str, tuple[object, str]] = {}
    if skm is None:
        return found
    for i in range(skm.num_sockets()):
        s = skm.get_socket_by_index(i)
        if s is None:
            continue
        sname = str(s.socket_name).casefold()
        outer_cls = s.get_outer().get_class().get_name()
        if sname not in found or outer_cls == 'SkeletalMesh':
            found[sname] = (s, outer_cls)
    return found


def _needs_write(spec, existing, bones, shared, rebuild):
    pair = existing.get(spec['socket_name'])
    if not pair:
        return True
    sock, owner = pair
    if not shared or owner == 'SkeletalMesh':
        return rebuild
    # A shared socket can only be shadowed on the individual mesh.
    name = str(sock.bone_name)
    if name != spec['bone_name'] or name not in bones:
        return True
    loc = sock.relative_location
    current = _mat4_transform_point(bones[name]['cs_mat4'], (loc.x, loc.y, loc.z))
    return math.dist(current, spec['component_location']) > 12.0


def _write_socket(mesh, spec, shared, previous):
    import unreal

    name = spec['socket_name']
    sock = None
    if previous:
        if shared:
            if previous[1] == 'SkeletalMesh':
                sock = previous[0]
        else:
            mesh.remove_socket(name)
    new = sock is None
    if new:
        sock = unreal.new_object(unreal.SkeletalMeshSocket, outer=mesh)
    pitch, yaw, roll = spec['relative_rotation']
    sock.set_socket_parent(mesh, spec['bone_name'])
    sock.set_socket_local_transform(unreal.Transform(
        location=unreal.Vector(*spec['relative_location']),
        rotation=unreal.Rotator(pitch=pitch, yaw=yaw, roll=roll),
        scale=unreal.Vector(1.0, 1.0, 1.0),
    ))
    sock.set_editor_property('force_always_animated', True)
    if new:
        mesh.add_socket(sock, add_to_skeleton=not shared)
        if not mesh.rename_socket(sock.socket_name, name):
            raise RuntimeError(f'无法命名骑乘插槽 {name}')


def _ensure_mesh(mesh, specs, bones, rebuild, save, warnings):
    import unreal

    skel = mesh.get_editor_property('skeleton')
    if skel is None:
        raise ValueError('网格没有骨架')
    shared = _is_shared_skeleton(skel)
    existing = _existing_socket_map(mesh)
    changes = [s for s in specs if _needs_write(s, existing, bones, shared, rebuild)]
    if not changes:
        return mesh, 'reused'

    editor = unreal.EditorLoadingAndSavingUtils
    path = mesh.get_path_name().split('.')[0]
    affected = {path}
    if not shared:
        affected.add(skel.get_package().get_name())
    if save and any(p.get_name() in affected for p in editor.get_dirty_content_packages()):
        # AddSocket also modifies the mesh. Never discard or persist unrelated edits.
        warnings.append(f'{path} 网格或骨架有未保存修改，跳过骑乘插槽写入')
        return mesh, 'skipped'

    for spec in changes:
        _write_socket(mesh, spec, shared, existing.get(spec['socket_name']))
    if save:
        asset = mesh if shared else skel
        if not unreal.EditorAssetLibrary.save_loaded_asset(asset, only_if_is_dirty=False):
            warnings.append(f'保存骑乘插槽失败: {asset.get_path_name()}')
            return mesh, 'failed'
        if not shared:
            # AddSocket(true) creates both copies. Discard only the unsaved mesh copy.
            ok, error = editor.reload_packages(
                [mesh.get_package()], interaction_mode=unreal.ReloadPackagesInteractionMode.ASSUME_POSITIVE)
            mesh = unreal.load_asset(path) or mesh
            if not ok:
                warnings.append(f'{path} 重载失败: {error}')

    actual = _existing_socket_map(mesh)
    expected = 'SkeletalMesh' if shared or not save else 'Skeleton'
    for spec in changes:
        name = spec['socket_name']
        sock, owner = actual.get(name, (None, ''))
        if owner != expected or str(sock.bone_name) != spec['bone_name']:
            warnings.append(f'{path} 插槽 {name} 归属或骨骼验证失败，预期 {expected}/{spec["bone_name"]}')
    return mesh, ('mesh_override' if shared else 'skeleton')


def ensure_entity_mount_sockets(full_mesh, body_mesh=None, *, mob_id=None, rig_profile=None,
                                rebuild=False, save=True) -> dict:
    """Use full geometry for seat layout and report sockets on the actual placement mesh."""
    from .physics import _query_bone_bounds

    warnings = []
    ref = full_mesh if full_mesh is not None else body_mesh
    mode = 'skipped'
    names = []
    if ref is not None:
        specs = []
        try:
            bones = compute_component_bone_bounds(_query_bone_bounds(ref))
            specs = _layout(bones, mob_id or ref.get_name(), rig_profile)
            same = body_mesh is not None and body_mesh == full_mesh
            if full_mesh is not None:
                full_mesh, mode = _ensure_mesh(full_mesh, specs, bones, rebuild, save, warnings)
            if same:
                body_mesh = full_mesh
            elif body_mesh is not None:
                # Compatible skeletons do not inherit each other's sockets.
                if (full_mesh is None or body_mesh.skeleton != full_mesh.skeleton
                        or _is_shared_skeleton(body_mesh.skeleton)):
                    body_mesh, mode = _ensure_mesh(body_mesh, specs, bones, rebuild, save, warnings)
        except Exception as exc:
            warnings.append(f'自动生成骑乘插槽失败: {exc}')
            mode = 'failed'
        placed = body_mesh if body_mesh is not None else full_mesh
        names = [name for name in MOUNT_SOCKET_NAMES if placed.find_socket(name) is not None]
        missing = [s['socket_name'] for s in specs if s['socket_name'] not in names]
        if missing:
            warnings.append(f'{placed.get_path_name()} 缺少骑乘插槽: {missing}')
    return dict(sockets=names, mode=mode, warnings=warnings, full_mesh=full_mesh, body_mesh=body_mesh)
