"""Material parameter collection handles. Values belong to a world, defaults to an asset."""
from collections.abc import Mapping

from .utils import unreal, world as current_world


_COLLECTIONS = {
    'animation': '/Game/Mineprep/材质/Core/材质动画参数集',
    'color': '/Game/Mineprep/材质/Core/MPC_色彩空间转换',
    'global': '/Game/Mineprep/材质/Core/全局变量参数集',
    'blur': '/Game/Mineprep/材质/后期处理材质Core/景深模糊/后期模糊参数集',
}


def _number(value):
    if type(value) not in (float, int) or not (-3.4028234663852886e38 <= value <= 3.4028234663852886e38):
        raise ValueError(f'Expected a finite float32 value: {value!r}')
    return float(value)


def _value(kind, value):
    if kind == 'scalar':
        return _number(value)
    if isinstance(value, unreal.LinearColor):
        value = (value.r, value.g, value.b, value.a)
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError('MPC vectors require four raw components or a LinearColor')
    return unreal.LinearColor(*map(_number, value))


class mpc:
    """Read or set a single collection. Omit the target for MPC1 through MPC4."""

    def __init__(self, target='animation', *, world=None):
        if isinstance(target, str):
            path = _COLLECTIONS.get(target, target)
            if not path.startswith('/'):
                raise ValueError(f'Unknown MPC alias: {target}')
            target = unreal.load_asset(path)
            if target is None:
                raise LookupError(path)
        if not isinstance(target, unreal.MaterialParameterCollection):
            raise TypeError('Expected a MaterialParameterCollection, asset path or alias')
        if world is not None and not isinstance(world, unreal.World):
            raise TypeError('Expected an Unreal World')
        self.target = target
        self._world = world
        self._kinds = {str(name): kind for kind in ('scalar', 'vector')
                       for name in getattr(target, f'get_{kind}_parameter_names')()}

    def names(self):
        return tuple(self._kinds)

    def defaults(self):
        values = {}
        for name, kind in self._kinds.items():
            value, found = getattr(self.target, f'get_{kind}_parameter_default_value')(name)
            if not found:
                raise KeyError(name)
            values[name] = value
        return values

    def _context(self):
        world = current_world() if self._world is None else self._world
        if world is None or not unreal.SystemLibrary.is_valid(world):
            raise RuntimeError('MPC world is unavailable')
        return world

    def get(self, name=None):
        world = self._context()

        def read(key):
            getter = getattr(unreal.MaterialLibrary, f'get_{self._kinds[key]}_parameter_value')
            return getter(world, self.target, key)

        return read(name) if name is not None else {key: read(key) for key in self._kinds}

    def set(self, name, value=None):
        """Validate the whole batch before writing any world values."""
        if isinstance(name, Mapping):
            if value is not None:
                raise TypeError('Pass a mapping or a name and value')
            items = name.items()
        else:
            items = [(name, value)]
        values = {key: _value(self._kinds[key], val) for key, val in items}
        world = self._context()
        for key, val in values.items():
            setter = getattr(unreal.MaterialLibrary, f'set_{self._kinds[key]}_parameter_value')
            setter(world, self.target, key, val)
        return self

    def key(self, name, value=None, time=None, *, interp='auto', sequence=None):
        """Key one parameter, sampling the world when value is omitted."""
        self.keyframes(name, [time], [value], interp=interp, sequence=sequence)
        return True

    def keyframes(self, name, times, values, *, interp='auto', sequence=None):
        """Write display frames (int) or seconds (float). Return keys in sample/RGBA order."""
        from . import sequencer_tools as seq
        from .handles import keys

        kind = self._kinds[name]
        times, values = list(times), list(values)
        if len(times) != len(values):
            raise ValueError('times and values must have equal length')
        if not times:
            return keys([], sequence=sequence)
        if interp not in ('auto', 'linear', 'constant'):
            raise ValueError('Expected auto, linear or constant')
        target = seq._key_sequence(sequence, times)
        ticks = [seq._resolve_ticks(t if t is not None else seq._resolve_frame(None, target),
                                    target, 'time') for t in times]
        if any(not -2**31 <= tick < 2**31 - 1 for tick in ticks):
            raise ValueError('Key time out of range')
        snapshot = self.get(name) if any(v is None for v in values) else None
        samples = [_value(kind, snapshot if v is None else v) for v in values]
        track_type = unreal.MovieSceneMaterialParameterCollectionTrack
        tracks = [t for t in target.find_tracks_by_type(track_type) if t.get_editor_property('mpc') == self.target]
        if len(tracks) > 1:
            raise ValueError('Multiple tracks for the same collection')
        track = tracks[0] if tracks else None
        sections = list(track.get_sections()) if track else []
        if len(sections) > 1 or (sections and sections[0].is_locked()):
            raise ValueError('Expected at most one unlocked MPC section')
        with unreal.ScopedEditorTransaction('Key material parameters'):
            target.modify()
            target.get_movie_scene().modify()
            if track is None:
                track = target.add_track(track_type)
                track.set_editor_property('mpc', self.target)
            track.modify()
            section = sections[0] if sections else track.add_section()
            section.modify()
            write = section.add_scalar_parameter_key if kind == 'scalar' else section.add_color_parameter_key
            mode = seq._resolve_interp(interp)
            for tick, value in zip(ticks, samples):
                write(name, unreal.FrameNumber(tick), value, mode)
            channels = [name] if kind == 'scalar' else [name + suffix for suffix in 'RGBA']
            written = _written_keys(section, channels, ticks, interp)
        if target == seq.resolve_sequence():
            seq._refresh_sequencer()
        return keys(written, sequence=target)


def _written_keys(section, names, ticks, interp):
    # UE's default interpolation argument can inherit a neighbour's mode on insertion.
    from . import sequencer_tools as seq

    modes = unreal.RichCurveInterpMode
    mode = {'constant': modes.RCIM_CONSTANT, 'linear': modes.RCIM_LINEAR, 'auto': modes.RCIM_CUBIC}[interp]
    wanted = set(ticks)
    found = {}
    result = seq._LocatedItems()
    for index, channel in enumerate(section.get_all_channels()):
        name = str(channel.channel_name)
        if name not in names:
            continue
        for key in channel.get_keys():
            tick = key.get_time(unreal.MovieSceneTimeUnit.TICK_RESOLUTION).frame_number.value
            if tick not in wanted:
                continue
            if key.get_interpolation_mode() != mode:
                key.set_interpolation_mode(mode)
            if interp == 'auto':
                key.set_tangent_mode(unreal.RichCurveTangentMode.RCTM_AUTO)
            found[tick, name] = key
            result.locations[id(key)] = (section, index)
    result.extend(found[t, n] for t in ticks for n in names)
    return result
