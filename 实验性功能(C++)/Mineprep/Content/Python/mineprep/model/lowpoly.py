"""LowPolyModel recipe and Unreal ISM placement/update output."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

from ._recipe import _Group, _numbers, _ue, _xyz
from .shaders import (
    COLLECTION_SAMPLER,
    COLOR_MATERIAL,
    PIXEL_ART_SHADER,
    TEXTURE_PIXEL_SHADER,
    VERTEX_COLLECTION_SAMPLER,
    _CACHE_ROOT,
    _color_material,
    _normalize_shader,
)

_OWNER = 'Mineprep.LowPoly.Owner:'
_GROUP = 'Mineprep.LowPoly.Group:'
_ROOT = 'Mineprep.LowPoly.Root.v2:'
_RECIPE = 'Mineprep.LowPoly.Geometry'


def _transform(position, angles=(0, 0, 0), scale=1):
    ue = _ue()
    point = _xyz(position, 'position') * 100
    pitch, yaw, roll = _numbers(angles, 'rotation')
    return ue.Transform(location=ue.Vector(*map(float, point)),
                        rotation=ue.Rotator(pitch=float(pitch), yaw=float(yaw), roll=float(roll)),
                        scale=ue.Vector(*map(float, _xyz(scale, 'scale', positive=True))))


def _primitive(source):
    ue = _ue()
    if source.kind == 'box':
        return ue.load_asset('/Engine/BasicShapes/Cube')
    recipe = f'lowpoly-1:{source.kind}:{source.value}:center:facet:uniform-uv'
    path = f'{_CACHE_ROOT}/SM_{source.kind}_{sha256(recipe.encode()).hexdigest()[:8]}'
    if ue.EditorAssetLibrary.does_asset_exist(path):
        mesh = ue.load_asset(path)
        if not isinstance(mesh, ue.StaticMesh) or ue.EditorAssetLibrary.get_metadata_tag(mesh, _RECIPE) != recipe:
            raise ValueError(f'Unowned or incompatible geometry asset: {path}')
        return mesh
    mesh = ue.DynamicMesh()
    options = ue.GeometryScriptPrimitiveOptions()
    segments = source.value[0] if source.kind == 'frustum' else source.value
    common = dict(radial_steps=segments, height_steps=0,
                  origin=ue.GeometryScriptPrimitiveOriginMode.CENTER, capped=True)
    if source.kind == 'cylinder':
        ue.GeometryScript_Primitives.append_cylinder(mesh, options, ue.Transform(), radius=50, height=100, **common)
    else:
        top = 50 * float.fromhex(source.value[1]) if source.kind == 'frustum' else 0
        ue.GeometryScript_Primitives.append_cone(mesh, options, ue.Transform(), base_radius=50, top_radius=top, height=100, **common)
    ue.GeometryScript_Normals.set_per_face_normals(mesh)
    result, outcome = ue.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(
        mesh, path, ue.GeometryScriptCreateNewStaticMeshAssetOptions())
    if result is None or outcome != ue.GeometryScriptOutcomePins.SUCCESS:
        raise RuntimeError(f'Cannot build geometry: {path}')
    ue.EditorAssetLibrary.set_metadata_tag(result, _RECIPE, recipe)
    if not ue.EditorAssetLibrary.save_loaded_asset(result):
        raise RuntimeError(f'Cannot save geometry: {path}')
    return result


def _asset(source, expected):
    ue = _ue()
    if isinstance(source, str):
        if source.startswith('/') and not source.endswith('.json'):
            source = ue.load_asset(source)
        elif expected == ue.StaticMesh:
            from mineprep.importer import import_block
            source = import_block(source)
    if not isinstance(source, expected):
        raise ValueError(f'Expected {expected.__name__}, got {source}')
    return source


@dataclass
class _Draw:
    mesh: object
    materials: tuple
    colored: bool
    parts: list

    def transforms(self):
        for part in self.parts:
            for point, angles, scale in zip(part.positions, part.angles, part.scales):
                yield _transform(point, angles, scale)


def _custom_width_bucket(part):
    if not part.colored:
        return 0
    width = part.values.shape[1]
    return width if width < 8 else 8


def _prepare(model):
    ue = _ue()
    sources, materials, prepared = {}, {}, {}
    for path, group in model._walk():
        draws = prepared[path] = {}
        for part in group._parts:
            if part.source not in sources:
                sources[part.source] = (_asset(part.source.value, ue.StaticMesh) if part.source.kind == 'asset'
                                        else _primitive(part.source))
            mesh = sources[part.source]
            slots = max(1, len(mesh.get_editor_property('static_materials')))
            if part.colored:
                if 'color' not in materials:
                    materials['color'] = _color_material(model)
                overrides = (materials['color'],) * slots
            elif part.material is not None:
                refs = part.material if isinstance(part.material, (list, tuple)) else [part.material] * slots
                if len(refs) != slots:
                    raise ValueError('material list must match the mesh material slot count')
                overrides = tuple(_asset(ref, ue.MaterialInterface) for ref in refs)
            else:
                overrides = ()
            key = mesh.get_path_name(), tuple(m.get_path_name() for m in overrides), part.colored, _custom_width_bucket(part)
            if key not in draws:
                draws[key] = _Draw(mesh, overrides, part.colored, [])
            draws[key].parts.append(part)
    return prepared


def _pack_custom_data(parts):
    width = max(p.values.shape[1] for p in parts)
    rows = []
    for p in parts:
        if p.values.shape[1] == width:
            rows.append(p.values)
        else:
            padded = np.zeros((len(p.values), width), dtype=np.float32)
            padded[:, :p.values.shape[1]] = p.values
            rows.append(padded)
    return np.concatenate(rows)


def _write_custom_data(component, values):
    """Prefer the optional bulk bridge; official UE Python is a complete fallback."""
    ue = _ue()
    width = int(values.shape[1])
    bulk = getattr(getattr(ue, 'mineprep', None), 'set_ism_custom_data', None)
    if bulk is not None:
        if not bulk(component, values.ravel().tolist(), width):
            raise RuntimeError('Cannot write LowPoly instance data')
        return
    _write_custom_data_python(component, values)


def _write_custom_data_python(component, values):
    """Official Python fallback; upload all channels and refresh only at the end."""
    width = int(values.shape[1])
    component.modify()
    component.set_num_custom_data_floats(width)
    last = len(values) - 1
    for index, row in enumerate(values):
        for channel, value in enumerate(row):
            if not component.set_custom_data_value(index, channel, float(value), index == last and channel == width - 1):
                raise RuntimeError('Cannot write LowPoly instance data')


def _tag(actor, prefix):
    tags = actor.tags if isinstance(actor, _ue().Actor) else actor.component_tags
    return next((str(t)[len(prefix):] for t in tags if str(t).startswith(prefix)), None)


def _mark(actor, owner, path=None):
    actor.component_tags = [*actor.component_tags, _OWNER + owner] + ([] if path is None else [_GROUP + path])


def _attach(component, parent, *, keep_world=False):
    ue = _ue()
    rule = ue.AttachmentRule.KEEP_WORLD if keep_world else ue.AttachmentRule.KEEP_RELATIVE
    if not component.attach_to_component(parent, '', rule, rule, rule, False):
        raise RuntimeError('Cannot attach LowPoly component')


def _rename_component(component, label):
    """Names share the Actor's namespace, including pending-destruction objects."""
    base = re.sub(r'\W', '_', label) or 'Part'
    name, suffix = base, 1
    while (existing := _ue().find_object(component.get_outer(), name)) is not None and existing != component:
        name, suffix = f'{base}_{suffix}', suffix+1
    component.modify()
    if not component.rename(name):
        raise RuntimeError(f'Cannot name LowPoly component: {name}')


def _component(root, parent, cls, label):
    """Official editor component creation: registered, transactional and serialized."""
    ue = _ue()
    subsystem = ue.get_engine_subsystem(ue.SubobjectDataSubsystem)
    library = ue.SubobjectDataBlueprintFunctionLibrary
    handles = subsystem.k2_gather_subobject_data_for_instance(root)
    handle = next(h for h in handles if library.get_associated_object(library.get_data(h)) == parent)
    root.modify()
    added, reason = subsystem.add_new_subobject(ue.AddNewSubobjectParams(parent_handle=handle, new_class=cls))
    component = library.get_associated_object(library.get_data(added))
    if not isinstance(component, cls):
        raise RuntimeError(f'Cannot create LowPoly component: {reason}')
    component.modify()
    component.set_mobility(ue.ComponentMobility.MOVABLE)
    _rename_component(component, label)
    return component


def _owned(root, owner):
    return [a for a in root.get_components_by_class(_ue().SceneComponent)
            if _tag(a, _OWNER) == owner]


class LowPolyModel(_Group):
    """Static low-poly recipe. Asset size/pivot is preserved; group pivots are local origins.

    Pure color data: linear RGBA (D0), metallic/specular/roughness/emissive (D1),
    plus optional 4 custom floats (D2, 12 floats total) or raw `instance_data`.
    Set `pixel_shader` and/or `vertex_shader` to derive a cached HLSL material variant;
    `None`, `""`, or `...` keeps the shared default material.
    Set `textures` (list of Texture2D, `/Game/...` paths, local image files, or `(file, False)`
    for linear data maps) to bind an ordered `TextureCollection` via a cached MIC without
    recompiling the parent shader; pair with `TEXTURE_PIXEL_SHADER`, `PIXEL_ART_SHADER`, or
    custom HLSL prefixed by `COLLECTION_SAMPLER` / `VERTEX_COLLECTION_SAMPLER` (see `model/shaders.py`).
    Set `max_wpo` (cm, > 0) to override `MaxWorldPositionOffsetDisplacement` on the cached MIC
    so VSM per-instance shadow cache invalidation covers WPO displacement without recompiling shaders.
    """
    COLLECTION_SAMPLER = COLLECTION_SAMPLER
    VERTEX_COLLECTION_SAMPLER = VERTEX_COLLECTION_SAMPLER
    TEXTURE_PIXEL_SHADER = TEXTURE_PIXEL_SHADER
    PIXEL_ART_SHADER = PIXEL_ART_SHADER

    def __init__(self, name='Model', *, pixel_shader=None, vertex_shader=None, textures=None, bounds_scale=None, max_wpo=None):
        super().__init__(name)
        self.pixel_shader = pixel_shader
        self.vertex_shader = vertex_shader
        self.textures = list(textures) if textures is not None else []
        self.bounds_scale = bounds_scale
        self.max_wpo = max_wpo

    def bake_skeletal(self, name=None, *, destination_path='/Game/mc/entity'):
        """Create a rigidly skinned Skeletal Mesh from this coloured box recipe."""
        from .skeletal import SkeletalModel
        return SkeletalModel.from_lowpoly(self).bake(name, destination_path=destination_path)

    @classmethod
    def from_blocks(cls, blocks, *, cell_size=1, cull=2, merge=3):
        from mineprep.structure import Blocks, _apply_cull, convert_to_packed_arrays
        from mineprep.math_tools import quaternion_to_rotator
        if not isinstance(blocks, Blocks):
            raise TypeError('from_blocks requires Blocks')
        unit = float(_xyz(cell_size, 'cell_size', positive=True)[0])
        if np.asarray(cell_size).ndim != 0 or cull not in (0, 1, 2, 3) or merge not in (0, 1, 2, 3):
            raise ValueError('cell_size must be scalar; cull and merge must be in 0..3')
        result = cls(blocks.name)
        for name, data in convert_to_packed_arrays(_apply_cull(blocks.copy_cells(), cull), merge=merge).items():
            angles = np.asarray([quaternion_to_rotator(*q) for q in data['rot']])
            result.add_many(name, data['pos'] * (unit / 100), scale=data['scale'] * unit,
                            pitch=angles[:, 0], yaw=angles[:, 1], roll=angles[:, 2])
        return result

    def spawn(self, *, position=(0, 0, 0), pitch=0, yaw=0, roll=0, scale=1, collision=False):
        ue = _ue()
        pose = _transform(position, (pitch, yaw, roll), scale)
        prepared = _prepare(self)
        if not any(prepared.values()):
            return None
        subsystem = ue.get_editor_subsystem(ue.EditorActorSubsystem)
        with ue.ScopedEditorTransaction('Create LowPoly model'):
            root = subsystem.spawn_actor_from_class(ue.Actor, ue.Vector())
            if root is None:
                raise RuntimeError('Cannot create LowPoly Actor')
            root.tags = [*root.tags, _ROOT + uuid4().hex]
            try:
                if root.root_component is None:
                    _component(root, root, ue.SceneComponent, 'Root')
                root.root_component.set_mobility(ue.ComponentMobility.MOVABLE)
                from mineprep.utils import set_actor_label
                set_actor_label(root, self.name)
                root.set_actor_transform(pose, False, False)
                root.set_folder_path(self.name)
                self._replace(root, prepared, collision)
            except Exception:
                subsystem.destroy_actor(root)
                raise
        return root

    def update(self, root, *, collision=False):
        """Keep the root pose and group identities; replace only owned render batches."""
        ue = _ue()
        if not isinstance(root, ue.Actor) or not ue.SystemLibrary.is_valid(root) or _tag(root, _ROOT) is None:
            raise ValueError('update requires a live LowPolyModel root Actor')
        if root.get_world() != ue.get_editor_subsystem(ue.UnrealEditorSubsystem).get_editor_world():
            raise ValueError('root must belong to the current editor world')
        prepared = _prepare(self)
        with ue.ScopedEditorTransaction('Update LowPoly model'):
            self._replace(root, prepared, collision)
        return root

    @staticmethod
    def component(root, path=''):
        """按持久化分组路径取组件句柄；空路径为根，不依赖组件对象名。"""
        owner = _tag(root, _ROOT)
        if owner is None:
            raise ValueError('component requires a LowPolyModel root Actor')
        from mineprep.handles import component
        if not path:
            return component(root.root_component)
        for group in _owned(root, owner):
            if _tag(group, _GROUP) == path:
                return component(group)
        raise KeyError(path)

    def _replace(self, root, prepared, collision):
        ue = _ue()
        from mineprep.structure import _add_transform_instances
        owner = _tag(root, _ROOT)
        old = _owned(root, owner)
        anchors = {_tag(a, _GROUP): a for a in old if _tag(a, _GROUP) is not None}
        anchors[''] = root.root_component
        created, snapshots, names = [], [], []
        try:
            for path, group in self._walk():
                if path and path not in anchors:
                    actor = _component(root, anchors[path.rpartition('/')[0]], ue.SceneComponent, path.replace('/', '_'))
                    created.append(actor)
                    _mark(actor, owner, path)
                    anchors[path] = actor
                for index, draw in enumerate(prepared[path].values()):
                    actor = _component(root, anchors[path], ue.InstancedStaticMeshComponent, f'LowPolyBuild_{uuid4().hex}')
                    created.append(actor)
                    names.append((actor, f'{path.replace("/", "_") or group.name}_{draw.mesh.get_name()}_{index}'))
                    _mark(actor, owner)
                    actor.set_visibility(False)
                    actor.set_static_mesh(draw.mesh)
                    actor.set_collision_profile_name('BlockAll' if collision else 'NoCollision')
                    actor.set_editor_property('can_ever_affect_navigation', bool(collision))
                    _add_transform_instances(actor, draw.transforms(), update_navigation=collision)
                    for slot, material in enumerate(draw.materials):
                        actor.set_material(slot, material)
                    if draw.colored:
                        _write_custom_data(actor, _pack_custom_data(draw.parts))
                        has_vs = _normalize_shader(self.vertex_shader) is not None
                        bscale = self.bounds_scale
                        if bscale is None and has_vs:
                            bscale = 2.0
                        props = {}
                        if bscale is not None:
                            bscale = float(_numbers(bscale, 'bounds_scale'))
                            if bscale <= 0:
                                raise ValueError('bounds_scale must be positive')
                            props['bounds_scale'] = bscale
                        if has_vs:
                            props['evaluate_world_position_offset_in_ray_tracing'] = True
                        if props:
                            actor.set_editor_properties(props)
                    _attach(actor, anchors[path])
            # Commit poses only after all render batches have been populated.
            active = dict(self._walk())
            for path, group in active.items():
                if path:
                    actor = anchors[path]
                    snapshots.append((actor, actor.get_attach_parent(), actor.get_relative_transform()))
                    actor.modify()
                    _attach(actor, anchors[path.rpartition('/')[0]])
                    actor.set_relative_transform(
                        _transform(group.pivot, (group.pitch, group.yaw, group.roll), group.scale), False, False)
        except Exception:
            for actor, parent, pose in reversed(snapshots):
                if parent is not None:
                    _attach(actor, parent)
                actor.set_relative_transform(pose, False, False)
            for actor in reversed(created):
                actor.destroy_component(root)
            raise
        retained = {a for path, a in anchors.items() if path in active}
        obsolete = [a for a in old if a not in retained]
        # User attachments survive even when their generated parent is removed.
        for actor in obsolete:
            for child in actor.get_children_components(False):
                if _tag(child, _OWNER) != owner:
                    child.modify()
                    _attach(child, root.root_component, keep_world=True)
        for actor in reversed(obsolete):
            actor.modify()
            _rename_component(actor, f'LowPolyOld_{uuid4().hex}')
            actor.destroy_component(root)
        for actor, label in names:
            _rename_component(actor, label)
        for actor in created:
            actor.set_visibility(True)
