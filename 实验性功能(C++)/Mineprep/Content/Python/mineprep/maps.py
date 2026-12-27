"""New editor levels and the short-lived handoff to the Mineprep widget."""
import re

import mcvars

from . import lighting
from .utils import unreal


def _map_path(name):
    if not isinstance(name, str):
        raise TypeError('地图名需要字符串')
    path = name if name.startswith('/') else '/Game/' + name
    if not re.fullmatch(r'/Game/(?:[\w-]+/)*[\w-]+', path):
        raise ValueError('请传入地图名或 /Game 下的包路径，不含扩展名、空格或对象名')
    return path


def _widget_policy(world, default):
    """None skips creation. False requests manual exposure. True requests histogram."""
    request = getattr(mcvars, 'NewMapPostProcess', None)
    if request is None:
        return default
    # NewMap broadcasts before SaveMap assigns the destination package name.
    # Keep only IDs, never a Python reference to the outgoing editor world.
    if 'destination' not in request:
        if hash(world) == request['previous']:
            return default
        request['seen'] = True
    else:
        mcvars.NewMapPostProcess = None
        if (hash(world), world.get_outermost().get_name()) != request['destination']:
            return default
    return request['mode']


def _skip_late_widget(world, path):
    from .parallel import delay
    pending = dict(destination=(hash(world), path), mode=None)

    @delay(5)
    def expire():
        if mcvars.NewMapPostProcess is pending:
            mcvars.NewMapPostProcess = None

    expire()
    mcvars.NewMapPostProcess = pending


def new_map(name, *, sky=None, post_process=False, auto_exposure=False, preview=False):
    """新建并打开空白地图。sky='mc' 加 MC天空。preview=True 只查目标路径和阻塞项。"""
    path = _map_path(name)
    if sky not in (None, 'mc'):
        raise ValueError("sky 需要 None 或 'mc'")
    for value in (post_process, auto_exposure, preview):
        lighting._boolean(value)
    if auto_exposure and not post_process:
        raise ValueError('auto_exposure=True 需要 post_process=True')
    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    current = lighting._world()
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    path, _ = tools.create_unique_asset_name(path, '')
    dirty = [p.get_name() for p in unreal.EditorLoadingAndSavingUtils.get_dirty_map_packages()]
    assets = [p.get_name() for p in unreal.EditorLoadingAndSavingUtils.get_dirty_content_packages()]
    sequence = unreal.LevelSequenceEditorBlueprintLibrary.get_current_level_sequence()
    queue = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    blockers = []
    if current is None or level.is_in_play_in_editor():
        blockers.append('没有可用编辑器世界或正在 PIE')
    if dirty:
        blockers.append('未保存地图 ' + ', '.join(dirty))
    if any('/__ExternalActors__/' in p or '/__ExternalObjects__/' in p for p in assets):
        blockers.append('有未保存的外部关卡对象')
    if sequence:
        blockers.append('序列已打开 ' + sequence.get_path_name())
    if queue and queue.is_rendering():
        blockers.append('MRQ 正在渲染')
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        blockers.append('目标已存在')
    report = dict(path=path, previous=current.get_path_name() if current else None,
                  sky=sky, post_process=post_process, auto_exposure=auto_exposure,
                  dirty_assets=len(assets), blockers=blockers, preview=preview)
    if preview:
        return report
    if blockers:
        raise RuntimeError('不能切换地图: ' + '，'.join(blockers))
    pending = getattr(mcvars, 'NewMapPostProcess', None)
    if pending is not None and 'destination' not in pending:
        raise RuntimeError('正在新建地图，不能嵌套切图')
    if sky and not unreal.load_class(None, lighting._SKY_CLASS):
        raise RuntimeError('无法加载 MC天空')

    request = dict(previous=hash(current), mode=auto_exposure if post_process else None, seen=False)
    del current
    mcvars.NewMapPostProcess = request
    try:
        if not level.new_level(path):
            raise RuntimeError('UE 创建或保存新地图失败')
        world = lighting._world()
        if world.get_outermost().get_name() != path:
            raise RuntimeError('当前世界与目标地图不一致')
        if sky:
            lighting.sky(create=True)
        volume = lighting.post_process(create=post_process, auto_exposure=auto_exposure)
        if volume and (not post_process or volume.exposure_mode != ('histogram' if auto_exposure else 'manual')):
            raise RuntimeError('控件生成了不符合请求的体积，请检查生成节点是否已接入 widget_post_process')
        if sky or post_process:
            if level.get_current_level().get_outermost().get_name() != path or not level.save_current_level():
                raise RuntimeError('初始化后未能保存目标地图')
    except Exception as exc:
        raise RuntimeError(f'新地图 {path}: {exc}，请检查当前地图和已生成内容') from exc
    finally:
        mcvars.NewMapPostProcess = None
    # Construct can wait for Python. Only a skipped volume needs a late handoff.
    if not post_process and not request['seen']:
        _skip_late_widget(world, path)
    return report
