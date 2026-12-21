from __future__ import annotations

import unreal


def _vec_str(v: tuple[float, float, float]) -> str:
    return f'(X={float(v[0]):.12g},Y={float(v[1]):.12g},Z={float(v[2]):.12g})'


def _channels(kind: str):
    """Return `FilteredChannels` (visible/editable channels) for each control role."""
    C = unreal.RigControlTransformChannel
    if kind == 'all':
        return []
    if kind == 'hinge':
        return [C.PITCH]
    if kind == 'position':
        return [C.TRANSLATION_X, C.TRANSLATION_Y, C.TRANSLATION_Z]
    return [C.TRANSLATION_X, C.TRANSLATION_Y, C.TRANSLATION_Z, C.ROLL, C.PITCH, C.YAW]


class Graph:
    """Clean horizontal-swimlane RigVM graph builder (exec spine on top row, helper math neatly below)."""

    def __init__(self, controller):
        self.controller = controller
        self.event = None
        self.lane_y = 0.0
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0
        self.initial_reads = {}

    def _next_pos(self, *, is_exec: bool) -> unreal.Vector2D:
        if is_exec:
            pos = unreal.Vector2D(self.exec_x, self.lane_y)
            self.exec_x += 420.0
            self.helper_col = 0
            self.helper_row = 0
            return pos
        # Place pure helper/math nodes neatly in rows below the upcoming exec node
        x = max(0.0, self.exec_x - 320.0) + self.helper_col * 300.0
        y = self.lane_y + 220.0 + self.helper_row * 165.0
        self.helper_row += 1
        if self.helper_row >= 4:
            self.helper_row = 0
            self.helper_col += 1
        return unreal.Vector2D(x, y)

    def lane(self, dy: float = 960.0) -> None:
        """Start a fresh horizontal swimlane below the previous one (e.g. one clean band per limb)."""
        self.lane_y += dy
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0

    def node(self, unit, namespace='ControlRig', *, _is_exec=False, **inputs):
        node = self.controller.add_unit_node_from_struct_path(
            f'/Script/{namespace}.{unit}', 'Execute', self._next_pos(is_exec=_is_exec),
            setup_undo_redo=False,
        )
        if node is None:
            raise RuntimeError(f'无法添加 RigVM 单元 {unit}')
        for pin, value in inputs.items():
            self.wire(node, pin.replace('__', '.'), value)
        return node

    def call(self, fn_def, *, _is_exec=False, **inputs):
        node = self.controller.add_function_reference_node(
            fn_def, self._next_pos(is_exec=_is_exec), setup_undo_redo=False,
        )
        if node is None:
            raise RuntimeError(f'无法添加 RigVM 函数调用 {fn_def.get_name()}')
        if _is_exec:
            self.wire(node, 'ExecuteContext', self.event)
            self.event = node, 'ExecuteContext'
        for pin, value in inputs.items():
            self.wire(node, pin.replace('__', '.'), value)
        return node

    def wire(self, node, pin, value):
        path = f'{node.get_name()}.{pin}'
        if isinstance(value, tuple):
            source, output = value
            if not self.controller.add_link(f'{source.get_name()}.{output}', path, setup_undo_redo=False):
                raise RuntimeError(f'无法连接 RigVM 引脚 {path}')
        else:
            if node.find_pin(pin) is None:
                raise RuntimeError(f'找不到 RigVM 引脚 {path}')
            self.controller.set_pin_default_value(path, str(value), True, setup_undo_redo=False)

    def start(self, event, *, y: float | None = None):
        if y is not None:
            self.lane_y = float(y)
        elif self.event is not None:
            self.lane_y += 1400.0
        self.exec_x = 0.0
        self.helper_col = 0
        self.helper_row = 0
        self.initial_reads.clear()
        node = self.node('RigUnit_' + event, _is_exec=True)
        self.event = node, 'ExecuteContext' if node.find_pin('ExecuteContext') else 'ExecutePin'

    def branch(self, condition):
        node = self.node('RigVMFunction_ControlFlowBranch', 'RigVM', _is_exec=True, Condition=condition)
        self.wire(node, 'ExecuteContext', self.event)
        self.event = node, 'True'
        return node

    def execute(self, unit, **inputs):
        node = self.node('RigUnit_' + unit, _is_exec=True, **inputs)
        target_pin = 'ExecuteContext' if node.find_pin('ExecuteContext') else 'ExecutePin'
        self.wire(node, target_pin, self.event)
        self.event = node, target_pin

    def math(self, op, output='Result', **inputs):
        return self.node('RigVMFunction_Math' + op, 'RigVM', **inputs), output

    @staticmethod
    def _item_kwargs(kind, name) -> dict:
        if isinstance(name, tuple):
            return {'Item__Type': kind, 'Item__Name': name}
        return {'Item': f'(Type={kind},Name="{name}")'}

    @staticmethod
    def _name_key(name) -> str:
        if isinstance(name, tuple):
            return f'{name[0].get_name()}.{name[1]}'
        return str(name)

    def read(self, kind, name, *, initial=False, local=False):
        key = kind, self._name_key(name), local
        if initial and key in self.initial_reads:
            return self.initial_reads[key]
        result = self.node(
            'RigUnit_GetTransform', **self._item_kwargs(kind, name),
            Space='LocalSpace' if local else 'GlobalSpace', bInitial=initial,
        ), 'Transform'
        if initial:
            self.initial_reads[key] = result
        return result

    def write(self, kind, name, value, *, local=False, weight=1):
        self.execute('SetTransform', **self._item_kwargs(kind, name), Value=value,
                     Space='LocalSpace' if local else 'GlobalSpace', Weight=weight)

    def offset(self, control, transform, *, local=False):
        self.execute('SetControlOffset', Control=control, Offset=transform,
                     Space='LocalSpace' if local else 'GlobalSpace')

    def set_visible(self, control, visible):
        self.execute('SetControlVisibility', **self._item_kwargs('Control', control), bVisible=visible)

    def set_shape(self, control, scale_xyz, scale_factor, offset_xyz=(0.0, 0.0, 0.0)):
        scale_v = self.scale(_vec_str(scale_xyz), scale_factor)
        trans_v = self.scale(_vec_str(offset_xyz), scale_factor)
        tf = self.math('TransformMake', Translation=trans_v, Scale=scale_v)
        self.execute('SetShapeTransform', Control=control, Transform=tf)

    def channel(self, value_type, name):
        return self.node('RigUnit_GetControl' + value_type, Control=name), value_type + 'Value'

    def vector(self, op, a, b):
        return self.math('Vector' + op, A=a, B=b)

    def scale(self, vector, factor):
        return self.math('VectorScale', Value=vector, Factor=factor)

    def unit(self, vector):
        return self.math('VectorUnit', Value=vector)

    def length(self, vector):
        return self.math('VectorLength', Value=vector)

    def plane(self, vector, normal):
        return self.vector('Sub', vector, self.scale(normal, self.vector('Dot', vector, normal)))

    def has_offset(self, bone):
        """Return Bool True when an optional zero-offset static bone exists on the bound mesh."""
        return self.math('FloatGreater', A=self.length(_translation(self.read('Bone', bone, initial=True, local=True))), B=0.1)


def _translation(transform):
    node, pin = transform
    return node, pin + '.Translation'


def _rotation(transform):
    node, pin = transform
    return node, pin + '.Rotation'


def _comp(vec, axis):
    node, pin = vec
    return node, f'{pin}.{axis}'


_EXPOSED_TYPES: dict[str, tuple[str, str, str]] = {
    'FName': ('FName', '', 'None'),
    'bool': ('bool', '', 'False'),
    'float': ('float', '', '0.0'),
    'FVector': ('FVector', '/Script/CoreUObject.Vector', '(X=0,Y=0,Z=0)'),
    'FTransform': (
        'FTransform',
        '/Script/CoreUObject.Transform',
        '(Rotation=(X=0,Y=0,Z=0,W=1),Translation=(X=0,Y=0,Z=0),Scale3D=(X=1,Y=1,Z=1))',
    ),
}


def _define_function(asset, lib_ctrl, name: str, *, mutable: bool,
                     inputs: tuple[tuple[str, str, str | None], ...],
                     outputs: tuple[tuple[str, str, str | None], ...] = ()):
    """Create a local RigVM function and return `(fn_node, Graph, entry_pins, return_node)`."""
    fn_node = lib_ctrl.add_function_to_library(
        name, mutable=mutable, node_position=unreal.Vector2D(0.0, 0.0), setup_undo_redo=False,
    )
    if fn_node is None:
        raise RuntimeError(f'无法创建本地 RigVM 函数 {name}')
    fn_graph = fn_node.get_contained_graph()
    fn_ctrl = asset.get_controller(fn_graph)
    entry = fn_graph.get_entry_node()
    ret = fn_graph.get_return_node()
    fn_ctrl.set_node_position(entry, unreal.Vector2D(-420.0, 0.0), setup_undo_redo=False)

    entry_pins: dict[str, tuple] = {}
    for pin_name, type_key, default_override in inputs:
        cpp_type, obj_path, fallback = _EXPOSED_TYPES[type_key]
        fn_ctrl.add_exposed_pin(
            pin_name, unreal.RigVMPinDirection.INPUT, cpp_type, obj_path,
            fallback if default_override is None else default_override,
            setup_undo_redo=False,
        )
        entry_pins[pin_name] = (entry, pin_name)

    for pin_name, type_key, default_override in outputs:
        cpp_type, obj_path, fallback = _EXPOSED_TYPES[type_key]
        fn_ctrl.add_exposed_pin(
            pin_name, unreal.RigVMPinDirection.OUTPUT, cpp_type, obj_path,
            fallback if default_override is None else default_override,
            setup_undo_redo=False,
        )

    fg = Graph(fn_ctrl)
    if mutable:
        fg.event = (entry, 'ExecuteContext')
    return fn_node, fg, entry_pins, ret


def _finish_function(fg: Graph, ret, *, mutable: bool, **out_values) -> None:
    if mutable:
        fg.wire(ret, 'ExecuteContext', fg.event)
    for pin_name, value in out_values.items():
        fg.wire(ret, pin_name, value)
    fg.controller.set_node_position(ret, unreal.Vector2D(max(fg.exec_x, 420.0), fg.lane_y), setup_undo_redo=False)


_UNSAFE_DISPLAY_CHARS = set('/()°:[]·（）')


def _check_display_name(label: str) -> str:
    bad = [ch for ch in label if ch in _UNSAFE_DISPLAY_CHARS]
    if bad:
        raise ValueError(f'Unsafe Control Rig display_name {label!r}: contains UE-sanitized/namespace chars {bad!r}')
    return label


def _add_control(hierarchy, name, parent, type_name, visible, shape, color, size,
                 display=None, channel_kind='tr', default_value=None):
    defaults = {
        'EULER_TRANSFORM': (unreal.RigHierarchy.make_control_value_from_euler_transform, unreal.EulerTransform()),
        'BOOL': (unreal.RigHierarchy.make_control_value_from_bool, False),
        'FLOAT': (unreal.RigHierarchy.make_control_value_from_float, 0.0),
    }
    maker, fallback = defaults[type_name]
    init_val = fallback if default_value is None else default_value
    scale_vec = unreal.Vector(*size) if isinstance(size, tuple) else unreal.Vector(size, size, size)
    settings = unreal.RigControlSettings(
        control_type=getattr(unreal.RigControlType, type_name),
        animation_type=(unreal.RigControlAnimationType.ANIMATION_CONTROL if visible else
                        unreal.RigControlAnimationType.ANIMATION_CHANNEL),
        display_name=_check_display_name(display or name),
        shape_visible=visible,
        shape_visibility=unreal.RigControlVisibility.USER_DEFINED,
        shape_name=shape,
        shape_color=unreal.LinearColor(*color),
        shape_transform=unreal.Transform(scale=scale_vec),
        group_with_parent_control=not visible,
        filtered_channels=_channels(channel_kind) if type_name == 'EULER_TRANSFORM' else [],
    )
    return hierarchy.add_control(name, parent, settings, maker(init_val), setup_undo=False)


def _find_animgraph_node_entry(ged, context_pins, keywords: tuple[str, ...]) -> str | None:
    """Resolve localized AnimGraph node display path for `create_node_from_name`."""
    candidates = [str(s) for s in ged.list_available_nodes(context_pins)]
    for kw in keywords:
        exact = [c for c in candidates if c.endswith('|' + kw) or c == kw]
        if exact:
            return exact[0]
    for kw in keywords:
        partial = [c for c in candidates if kw in c]
        if partial:
            return partial[0]
    return None
