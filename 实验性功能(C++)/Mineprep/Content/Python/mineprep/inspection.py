"""Small JSON-ready snapshots of the current editor session."""
from pathlib import Path

from . import API_VERSION
from .utils import unreal

_SECTIONS = ('project', 'scene', 'viewport', 'sequencer', 'lighting')
_LIMIT = 8


def _blender(settings):
    path = settings.get('blender_path')
    if not isinstance(path, str) or not path.strip():
        return {}
    path = Path(path.strip())
    try:
        return {'blender_path': path.as_posix()} if path.is_file() else {}
    except (OSError, ValueError):
        return {}


def _substrate():
    """Project configuration. A target platform may still fall back to Blendable."""
    get = unreal.SystemLibrary.get_console_variable_string_value
    enabled = get('r.Substrate')
    if enabled == '0':
        return 'Disabled'
    if enabled == '1':
        return {'0': 'Blendable', '1': 'Adaptive'}.get(get('r.Substrate.ProjectGBufferFormat'))
    return None


def _project():
    from .settings import config
    paths = unreal.Paths
    return dict(name=unreal.SystemLibrary.get_game_name(),
                file=paths.convert_relative_path_to_full(paths.get_project_file_path()),
                engine=paths.convert_relative_path_to_full(paths.engine_dir()),
                version=unreal.SystemLibrary.get_engine_version(),
                substrate=_substrate(),
                plugin=Path(__file__).with_name('__init__.py').resolve().as_posix(),
                **_blender(config.config_dict.get('Settings', {})))


def _scene(level, subsystem, actors, verbose):
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    current = level.get_current_level()
    selected = subsystem.get_selected_level_actors()
    save = unreal.EditorLoadingAndSavingUtils
    maps = save.get_dirty_map_packages()
    assets = save.get_dirty_content_packages()
    result = dict(world=world.get_path_name() if world else None,
                  pie=level.is_in_play_in_editor(), actor_count=len(actors),
                  selected_count=len(selected), dirty_map_count=len(maps), dirty_asset_count=len(assets))
    if verbose:
        result.update(level=current.get_path_name() if current else None,
                      selected=[a.get_path_name() for a in selected[:_LIMIT]],
                      dirty_maps=[m.get_path_name() for m in maps[:_LIMIT]],
                      dirty_assets=[a.get_path_name() for a in assets[:_LIMIT]])
    return result


def _viewport(level, key, pilot):
    view = level.get_level_viewport_camera_info(key)
    if not view:
        return None
    pos, rot = view
    return dict(key=str(key), location=[pos.x, pos.y, pos.z],
                rotation=dict(pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll),
                fov=level.get_level_viewport_fov(key), pilot=pilot.get_path_name() if pilot else None)


def _sequencer():
    editor = unreal.LevelSequenceEditorBlueprintLibrary
    root = editor.get_current_level_sequence()
    if not root:
        return None
    seq = editor.get_focused_level_sequence() or root
    rate = seq.get_display_rate()
    return dict(root=root.get_path_name(), sequence=seq.get_path_name(),
                fps=rate.numerator / rate.denominator, playing=editor.is_playing(),
                frame=editor.get_local_position().frame.frame_number.value,
                start=seq.get_playback_start(), end=seq.get_playback_end())


def inspect_all(detail='summary', *, sections=None):
    """只读摘要。verbose 展开视口、序列和灯光样本，sections 可单独指定检查项。"""
    if detail not in ('summary', 'verbose'):
        raise ValueError("detail 必须为 'summary' 或 'verbose'")
    verbose = detail == 'verbose'
    if isinstance(sections, str):
        sections = (sections,)
    if sections is None:
        sections = _SECTIONS if verbose else ('project', 'scene', 'lighting')
    keys = set(sections)
    unknown = keys.difference(_SECTIONS)
    if unknown:
        raise ValueError(f'未知检查项: {unknown}')
    report = {'api_version': API_VERSION, 'warnings': []}
    if 'project' in keys:
        report['project'] = _project()
    if keys.intersection(('scene', 'viewport', 'lighting')):
        level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if keys.intersection(('scene', 'lighting')):
        subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        actors = subsystem.get_all_level_actors()
    if 'scene' in keys:
        report['scene'] = _scene(level, subsystem, actors, verbose)
    if keys.intersection(('viewport', 'lighting')):
        key = level.get_active_viewport_config_key()
        has_view = str(key) not in ('', 'None')
        pilot = level.get_pilot_level_actor(key) if has_view else None
    if 'viewport' in keys:
        report['viewport'] = _viewport(level, key, pilot) if has_view else None
    if 'sequencer' in keys:
        report['sequencer'] = _sequencer()
    if 'lighting' in keys:
        from .lighting.inspection import collect, summary
        lights = collect(actors, limit=_LIMIT, pilot=pilot) if verbose else summary(actors, pilot)
        warnings = lights.pop('warnings')
        report['warnings'] = warnings[:_LIMIT]
        if len(warnings) > _LIMIT:
            report['warning_count'] = len(warnings)
        report['lighting'] = lights
    return report
