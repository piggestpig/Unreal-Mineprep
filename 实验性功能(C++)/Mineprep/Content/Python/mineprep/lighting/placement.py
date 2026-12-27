"""Read-only source/mesh bounds checks. A bounds hit is not a ray-traced shadow."""
from math import dist, hypot
from typing import NamedTuple

from ..utils import unreal
from . import _positive_or_zero, _world
from .lights import light
from .subject import _resolve, _viewpoint


class _Box(NamedTuple):
    center: tuple
    basis: list
    half: list
    expanded: list
    mesh: object
    index: int | None
    matches_fixture: bool


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _gap(delta, half, radius):
    """Signed sphere-to-box clearance in cm. Negative means overlap."""
    d = [abs(x) - h for x, h in zip(delta, half)]
    return hypot(*(max(v, 0) for v in d)) + min(0, max(d)) - radius


def _emitter(c):
    up = c.get_up_vector().to_tuple()
    if isinstance(c, unreal.RectLightComponent):
        return 0., [(up, c.source_height / 2), (c.get_right_vector().to_tuple(), c.source_width / 2)]
    return c.source_radius, [(up, c.source_length / 2)]


def _box(mesh, bounds, index, axes, match):
    t = mesh.get_world_transform() if index is None else mesh.get_instance_transform(index, world_space=True)
    center = t.transform_location(bounds.origin).to_tuple()
    basis = [t.transform_direction(unreal.Vector(*axis)).to_tuple()
             for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    half = [abs(v * s) for v, s in zip(bounds.box_extent.to_tuple(), t.scale3d.to_tuple())]
    # Project the emitting rectangle/line onto the mesh axes. Conservative for oblique sources.
    expanded = [h + sum(abs(_dot(d, b)) * length for d, length in axes) for b, h in zip(basis, half)]
    return _Box(center, basis, half, expanded, mesh, index, match)


def _clearance(box, point, radius, *, center_only=False):
    delta = [x - y for x, y in zip(point, box.center)]
    return _gap([_dot(delta, b) for b in box.basis], box.half if center_only else box.expanded,
                0 if center_only else radius)


def _nearby(point, search, axes, fixture):
    position = unreal.Vector(*point)
    found = False
    for obj in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
        if obj.is_hidden_ed():
            continue
        for mesh in obj.get_components_by_class(unreal.StaticMeshComponent):
            if not mesh.is_visible() or not mesh.static_mesh:
                continue
            if mesh.static_mesh.get_path_name() == '/Engine/EngineSky/SM_SkySphere.SM_SkySphere':
                continue
            wanted = fixture[0] in (obj, mesh)
            ism = isinstance(mesh, unreal.InstancedStaticMeshComponent)
            if wanted and fixture[1] is not None and (not ism or not 0 <= fixture[1] < mesh.get_instance_count()):
                raise ValueError('需要有效的实例组件和实例索引')
            if not wanted:
                origin, _, size = unreal.SystemLibrary.get_component_bounds(mesh)
                if dist(origin.to_tuple(), point) > search + size:
                    continue
            indices = mesh.get_instances_overlapping_sphere(position, search, True) if ism else [None]
            if wanted and fixture[1] is not None and fixture[1] not in indices:
                indices = [*indices, fixture[1]]
            bounds = mesh.static_mesh.get_bounds()
            for index in indices:
                match = wanted and fixture[1] in (None, index)
                found |= match
                yield _box(mesh, bounds, index, axes, match)
    if fixture[0] is not None and not found:
        raise ValueError('未找到邻近的可见静态网格，请检查 fixture 或显式指定 (组件, 实例索引)')


def _candidates(box, boxes, point, radius, margin, target, max_move):
    choices = []
    # Always clear the fixture. Prefer avoiding non-shadow-casting decorations too.
    hard = [b for b in boxes if b is box or b.matches_fixture or b.mesh.cast_shadow]
    soft = [b for b in boxes if b is not box and not b.matches_fixture and not b.mesh.cast_shadow]
    for axis in (2, 0, 1):
        extent = sum(abs(b[axis]) * h for b, h in zip(box.basis, box.expanded))
        for sign in (1, -1):
            pos = list(point)
            pos[axis] = box.center[axis] + sign * (extent + radius + margin)
            if dist(pos, point) > max_move:
                continue
            gap = min(_clearance(other, pos, radius) for other in hard)
            if gap < margin - 1e-4:
                continue
            row = dict(location=pos, offset=[x-y for x, y in zip(pos, point)], clearance=gap)
            row['soft_hits'] = sum(_clearance(other, pos, radius) < margin for other in soft)
            if target is not None:
                hit = unreal.SystemLibrary.line_trace_single(
                    _world(), unreal.Vector(*pos), unreal.Vector(*target),
                    unreal.TraceTypeQuery.ECC_VISIBILITY, True, [], unreal.DrawDebugTrace.NONE)
                row['blocked'] = hit is not None
            choices.append(row)
    choices.sort(key=lambda row: (row.get('blocked', False), row['soft_hits'], dist(row['location'], point)))
    return choices


def check_placement(target, *, fixture=None, margin=5., aim_at=None):
    """检查局部灯的发光体与附近静态网格包围盒，返回风险和候选世界位置，不移动灯。"""
    lamp = light(target)
    if lamp is None or lamp.kind not in ('point', 'spot', 'rect'):
        raise ValueError('需要独立的点光、聚光或矩形灯')
    margin = _positive_or_zero(margin)
    index = None
    if isinstance(fixture, tuple):
        fixture, index = fixture
        if type(index) is not int or not isinstance(getattr(fixture, 'target', fixture),
                                                    unreal.InstancedStaticMeshComponent):
            raise TypeError('请传入 (实例化静态网格组件, 整数索引)')
    obj = _resolve(fixture) if fixture is not None else None
    point = lamp._source().get_world_location().to_tuple()
    radius, axes = _emitter(lamp._source())
    search = 200 + 2 * (radius + sum(v for _, v in axes) + margin)
    boxes = list(_nearby(point, search, axes, (obj, index)))
    near = sorted((_clearance(box, point, radius), i) for i, box in enumerate(boxes)
                  if obj is None or box.matches_fixture)
    report = dict(actor=lamp.label, location=point, margin=margin, method='static_mesh_bounds',
                  checked=len(boxes), risk='no_match', hits=[], candidates=[])
    if not near:
        return report
    for gap, i in near:
        if gap >= margin and report['hits']:
            break
        box = boxes[i]
        mesh, idx = box.mesh, box.index
        inside = _clearance(box, point, radius, center_only=True) <= 0
        risk = 'inside' if inside else 'overlap' if gap <= 0 else 'near' if gap < margin else 'clear'
        report['hits'].append(dict(actor=mesh.get_owner().get_actor_label(), component=mesh.get_name(),
                                   instance=idx, clearance=gap, risk=risk, cast_shadow=mesh.cast_shadow,
                                   instance_count=mesh.get_instance_count() if idx is not None else 1))
        if len(report['hits']) == 8:
            break
    report['risk'] = report['hits'][0]['risk']
    if report['risk'] != 'clear':
        aim = _viewpoint(aim_at) if aim_at is not None else None
        report['candidates'] = _candidates(boxes[near[0][1]], boxes, point, radius, margin, aim, search / 2)
    return report
