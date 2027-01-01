from collections.abc import Iterable
from pathlib import Path

import mcvars
from mineprep import settings, prep, widgets
from mineprep.settings import wclass
from mineprep.handles import MineprepAPIHandle, actor
from mineprep.importer import import_block
from mineprep.localization import i18n, tooltip
from mineprep.prep import prepare_assets, prepare_materials, prepare_scene, replace_materials
from mineprep.utils import askdirectory, cast, get_hotkey_object, prints, uclass, unreal, warn, world


def help():
    """打印Mineprep Python API的默认提示"""
    return prints(tooltip('help'), duration=5)

class MineprepAddonHandle(MineprepAPIHandle):
    def get(self, prop: type=None):
        """获取属性值，自动转换为prop类型；如果target是数组，则返回数组"""
        value = None
        cast_type = prop if isinstance(prop, type) else None
        type_str = cast_type.__name__ if cast_type else str(prop)

        if cast(self.target, wclass.checkbox):
            state = self.target.get_checked_state()
            if state == unreal.CheckBoxState.CHECKED:
                value = 1
            elif state == unreal.CheckBoxState.UNCHECKED:
                value = 0
            else:
                value = -1

        elif cast(self.target, wclass.MCimage):
            value = self.target.get_editor_property('当前状态')

        elif cast(self.target, wclass.spinbox) or cast(self.target, wclass.slider):
            value = self.target.get_value()

        elif cast(self.target, wclass.option):
            if cast_type in (int, float):
                value = self.target.get_selected_index()
            elif issubclass(cast_type, Iterable) and not issubclass(cast_type, (str, bytes)):
                value = [self.target.get_option_at_index(i) for i in range(self.target.get_option_count())]
            else:
                value = self.target.get_selected_option()

        elif cast(self.target, wclass.textbox):
            value = self.target.get_text()

        elif cast(self.target, wclass.prop):
            prop_name = self.target.get_property_name()
            outer_widget = unreal.UserWidgetFunctionLibrary.get_outer_user_widget(self.target)
            value = outer_widget.get_editor_property(prop_name)

        else:
            value = self.target.get_editor_property(type_str)

        try:
            value = eval(str(value))
        except:
            pass
        return cast_type(value) if cast_type else value

    def get_value(self, prop: type=None) -> float:
        """获取属性值并转为浮点数"""
        return float(self.get(prop))

    def get_string(self, prop: type=None) -> str:
        """获取属性值并转为字符串"""
        return str(self.get(prop))

    #############################################################################################

    def trigger(self, name: str = ''):
        """触发按钮"""
        trigger_name = name if name else self.label
        return get_hotkey_object().call_method('Trigger', (self.target, str(trigger_name)))

    def click(self, index: int = -1):
        """模拟点击按钮, -1左键, 0中键, 1右键, 2双击"""
        return get_hotkey_object().call_method('Click', (self.target, int(index)))

    def set(self, value = ''):
        """按值类型自动调用 set_value 或 set_string"""
        if isinstance(value, (int, float, bool)):
            return self.set_value(value)
        return self.set_string(str(value))

    def set_string(self, value: str = ''):
        """用字符串设置控件值（选项/文本框/复选框等）"""
        value = str(value)
        if cast(self.target, wclass.checkbox):
            if value.lower() in ('true', '1'):
                return self.select(1)
            elif value.lower() in ('false', '0'):
                return self.select(0)
            else:
                return self.select(int(value))

        elif cast(self.target, wclass.spinbox) or cast(self.target, wclass.slider):
            return self.set_value(float(value))

        elif cast(self.target, wclass.option):
            self.target.set_selected_option(value)
            self.target.on_selection_changed.broadcast(value, unreal.SelectInfo.ON_MOUSE_CLICK)
            return True

        elif cast(self.target, wclass.textbox):
            self.target.set_text(value)
            self.target.on_text_changed.broadcast(value)
            self.target.on_text_committed.broadcast(value, unreal.TextCommit.ON_ENTER)
            return True

        elif cast(self.target, wclass.prop):
            prop_name = self.target.get_property_name()
            outer_widget = unreal.UserWidgetFunctionLibrary.get_outer_user_widget(self.target)
            value = eval(value)
            unreal.log(f"设置属性 {prop_name} 的值为 {value}")
            outer_widget.set_editor_property(prop_name, value)
            self.target.on_property_changed.broadcast(prop_name)
            return True

    def set_value(self, value: float = 0.0):
        """用数值设置控件值（滑块/复选框/选项等）"""
        if cast(self.target, wclass.checkbox):
            return self.select(int(value))

        elif cast(self.target, wclass.spinbox):
            self.target.set_value(float(value))
            self.target.on_value_changed.broadcast(float(value))
            return True

        elif cast(self.target, wclass.slider):
            self.target.set_value(float(value))
            return True

        elif cast(self.target, wclass.option):
            return self.select(int(value))

        elif cast(self.target, wclass.textbox):
            return self.set_string(str(value))

    def select(self, index: int = 0) -> bool:
        """用整数设置选项"""
        if cast(self.target, wclass.checkbox):
            state = unreal.CheckBoxState.UNDETERMINED
            if index > 0:
                state = unreal.CheckBoxState.CHECKED
            elif index == 0:
                state = unreal.CheckBoxState.UNCHECKED
            self.target.set_checked_state(state)
            self.target.on_check_state_changed.broadcast(index > 0)
            return True

        elif cast(self.target, wclass.spinbox) or cast(self.target, wclass.slider):
            return self.set_value(float(index))

        elif cast(self.target, wclass.option):
            option_count = self.target.get_option_count()
            if index < 0:
                index = option_count + index
            index = max(0, min(index, option_count - 1))
            self.target.set_selected_index(index)
            string = self.target.get_option_at_index(index)
            self.target.on_selection_changed.broadcast(string, unreal.SelectInfo.ON_MOUSE_CLICK)
            return True

        elif cast(self.target, wclass.MCimage):
            state = self.target.get_editor_property('当前状态')
            if index == state:
                return True
            if index > 0:
                self.click() #左键点击
            elif index < 0:
                self.click(1) #右键点击
            elif state > 0:
                self.click() #左键点击还原为0
            else:
                self.click(1) #右键点击还原为0
            return True

        return False



class panel(MineprepAddonHandle):
    def __init__(self, name = ''):
        """按名称获取插件面板控件；空名称时打印所有可用面板"""
        label = name
        target = None
        if not name:
            id_cls_map = {k: v.get_class().get_name() for k, v in widgets.WidgetsCache.items() if v}
            prints(tooltip('所有插件面板'), id_cls_map)
            return

        target = widgets.WidgetsCache.get(name)
        if not target:
            candidate = [k for k in widgets.WidgetsCache.keys() if name.lower() in k.lower()]
            warn(tooltip('未找到面板', name), '---------------', tooltip('你可能在寻找'), candidate)
        super().__init__(target, label)


def _panel_material_parameters(rows=None):
    """Read checked rows, or all explicitly named shortcut rows, without changing UI."""
    parameters = {}
    for path in tuple(widgets.WidgetsCache):
        if not path.startswith('材质参数_') or not path.endswith('.🔲启用'):
            continue
        root = path.rsplit('.', 1)[0]
        if rows is not None:
            if root not in rows:
                continue
        elif panel(path).get(int) != 1:
            continue
        row = unreal.UserWidgetFunctionLibrary.get_outer_user_widget(panel(path).target)
        name = str(row.get_editor_property('解析参数名'))
        if name in ('', 'None'):
            continue
        channel = row.get_editor_property('解析颜色通道')
        if channel == 4:
            color = panel(root + '.颜色选择框').get()
            parameters[name] = [color.r, color.g, color.b, color.a]
        elif channel == -1:
            parameters[name] = panel(root + '.➖滑条').get(float)
        else:
            parameters.setdefault(name, [None] * 4)[channel] = panel(root + '.➖滑条').get(float)
    return parameters


def prep_from_browser(action='sharpen', *, resource_pack=None, save=True):
    """一次性读取内容浏览器资产并准备；不递归文件夹，不改变主面板范围开关。

    action 为 sharpen/replace_textures；换包未传路径时选包，取消返回 None 且不修改配置。
    返回共用互斥的 AsyncTaskRunner，save=True 成功后保存全部脏资源和关卡。
    """
    running = prep._running_preparation()
    if running is not None:
        return running
    if action not in ('sharpen', 'replace_textures'):
        raise ValueError('未知资产准备动作: ' + str(action))
    assets = tuple(unreal.EditorUtilityLibrary.get_selected_assets())
    if not assets:
        raise ValueError('请先在内容浏览器选择需要处理的资产')
    if action == 'replace_textures' and resource_pack is None:
        resource_pack = askdirectory(title='选择 Minecraft 资源包')
        if not resource_pack:
            return None
        resource_pack = Path(resource_pack).expanduser().resolve()
        if not resource_pack.is_dir():
            raise NotADirectoryError(resource_pack)
        settings.config.load()
        options = dict(settings.config.config_dict.get('Settings', {}))
        options['texture_pack_path'] = str(resource_pack)
        settings.config['Settings'] = options
        if 'ue材质包路径' in widgets.WidgetsCache:
            panel('ue材质包路径').set(str(resource_pack))
    return prepare_assets(assets, action=action, resource_pack=resource_pack, save=save)


def _water_material(*, live=False):
    # The property view can be stale after Blueprint compilation. Read its owner.
    control = widgets.WidgetsCache.get('MC场景编辑器子面板.导入世界选项') if live else None
    if control:
        owner = unreal.UserWidgetFunctionLibrary.get_outer_user_widget(control)
    else:
        cls = unreal.EditorAssetLibrary.load_blueprint_class('/Game/Mineprep/插件贴图/MC场景编辑器子面板')
        owner = unreal.get_default_object(cls) if cls else None
    return (owner.get_editor_property('水材质') if owner else None) or False


def prep_from_panel(action='prepare', *, import_format=None):
    """读取旧面板的一次性准备配置，处理场景选中 Actor；不触发旧蓝图流程。

    action 选择 prepare/replace/scene/import_world、四个效果或碰撞/法线/渐变动作。
    普通准备读取明确勾选行；快捷动作只读所属设置，不读等级或无关参数行。
    import_world 固定等级1，省略格式或传 0 自动判断法线，1 强制平直；scene/import_world 成功后全部保存。
    返回 AsyncTaskRunner，忙碌时返回当前任务；内容浏览器资产模式不支持。
    """
    effect_rows = {
        'enchant': ('材质参数_附魔颜色', '材质参数_附魔缩放', '材质参数_附魔速度', '材质参数_附魔对比度'),
        'wind': ('材质参数_摇摆速度', '材质参数_摇摆幅度'),
        'translucent': ('材质参数_不透明度',),
        'emissive': ('材质参数_发光亮度', '材质参数_照明强度'),
    }
    geometry_controls = {'collision': '🔲启用碰撞', 'complex_collision': '🔲复杂碰撞',
                         'flat_shading': '🔲平直着色'}
    if action not in ('prepare', 'replace', 'scene', 'import_world', 'interpolate', *effect_rows, *geometry_controls):
        raise ValueError('未知准备动作: ' + str(action))
    running = prep._running_preparation()
    if running is not None:
        return running
    quality = panel('➖动态准备材质_滑条')
    if quality.target is None:
        raise RuntimeError('请先打开 Mineprep 旧面板')
    if action == 'import_world':
        if import_format is not None and type(import_format) is not int:
            raise ValueError('import_format 必须为整数或 None')
        scope = ('static',)
    else:
        if panel('🔲内容浏览器选中项').get(int) == 1:
            raise ValueError('当前材质入口只处理场景组件，请取消“内容浏览器选中项”')
        if panel('🔲视口选中项').get(int) != 1:
            raise ValueError('请勾选“视口选中项”，当前材质入口不处理内容浏览器资产')
        scope = tuple(kind for kind, control in (
            ('static', '🔲方块材质'), ('skeletal', '🔲生物材质'), ('overlay', '🔲覆层材质'))
            if panel(control).get(int) == 1)
        if not scope:
            raise ValueError('请至少勾选一种材质范围：方块、生物或覆层')
    targets = tuple(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_selected_level_actors())
    if not targets:
        raise ValueError('请先在场景中选择需要处理的 Actor')
    if action in geometry_controls:
        return prep._prepare_scene_shortcut(targets, action, panel(geometry_controls[action]).get(int), scope)
    if action == 'interpolate':
        return prepare_materials(targets, scope=scope, effect=action,
            parameters={prep.ANIMATION_PARAMETER_NAME:
                        (None, None, None, int(panel('🔲渐变动画纹理').get(int) == 1))})
    if action in effect_rows:
        if action == 'enchant' and panel('🔲祛魔').get(int) == 1:
            return prepare_materials(targets, scope=scope, effect='disenchant')
        return prepare_materials(targets, scope=scope, effect=action,
            parameters=_panel_material_parameters(effect_rows[action]))
    level = 1 if action == 'import_world' else int(quality.get(float))
    parameters = _panel_material_parameters()
    if action == 'replace':
        resource_pack = panel('ue材质包路径').get(str)
        return replace_materials(targets, resource_pack, level=level, parameters=parameters, scope=scope)
    if action in ('scene', 'import_world'):
        collision = panel('🔲启用碰撞').get(int)
        complexity = panel('🔲复杂碰撞').get(int)
        flat = panel('🔲平直着色').get(int) == 1
        if action == 'import_world' and not flat:
            flat = 'auto' if import_format in (None, 0) else import_format == 1
        return prepare_scene(targets, collision=None if collision == -1 else 'auto' if collision == 1 else False,
            complex_collision=None if complexity == -1 else complexity == 1,
            flat_shading=flat,
            level=level, parameters=parameters, scope=scope, water=_water_material(live=True))
    return prepare_materials(targets, level=level, parameters=parameters, scope=scope, water=_water_material(live=True))


class toolbar(MineprepAddonHandle):
    def __init__(self, name = ''):
        """触发工具栏按钮"""
        get_hotkey_object().call_method('Toolbar', (str(name),))
        super().__init__(None, name)

def list_hotkeys() -> dict:
    """返回可用快捷键字典（核心默认空表；模组可通过 `@inject("editor_tools.list_hotkeys")` 扩展）。"""
    return {}


def execute_hotkey(name: str) -> None:
    """执行指定名称的快捷键（核心默认调用蓝图同名函数；模组可通过 `@inject("editor_tools.execute_hotkey")` 接管）。"""
    hotkey_obj = get_hotkey_object()
    if not hotkey_obj:
        warn(i18n('无法获取自定义快捷键蓝图对象', 'Failed to get hotkey blueprint object'))
        return
    try:
        hotkey_obj.call_method(str(name))
        unreal.log(f'[Mineprep] 触发蓝图快捷键函数: [{name}]')
    except Exception as exc:
        warn(i18n('蓝图快捷键 [{name}] 执行报错', 'BP Shortcut [{name}] error').format(name=name), exc)


class hotkey(MineprepAddonHandle):
    def __init__(self, name = ''):
        """执行自定义快捷键。不带名称时打印全部快捷键；有名称时优先运行模组扩展逻辑，否则调用蓝图同名函数。"""
        if not name:
            lines = [str(tooltip('所有快捷键'))]
            for shortcut_name, item in list_hotkeys().items():
                lines.append(shortcut_name)
                lines.append(f"  {i18n.hotkey.chord('按键', 'Chord')}: {self._chord_label(item.get('chord_text', ''))}")
                lines.append(f"  {i18n.hotkey.tooltip('提示', 'Tooltip')}: {item.get('tooltip', '')}")
                lines.append('')
            prints('\n'.join(lines), duration=8)
            return
        execute_hotkey(str(name))
        super().__init__(None, name)

    @staticmethod
    def _chord_label(chord_text: str) -> str:
        if not chord_text:
            return ''
        chord = unreal.InputChord()
        if not chord.import_text(chord_text):
            return chord_text
        return str(unreal.InputLibrary.input_chord_get_display_name(chord))

###########################################################################

def spawn_helper(button='', target='', loc=None, rot=None, scale=None, id=None) -> unreal.Actor:
    """通过生成器面板放置 Actor，可指定位置/旋转/缩放"""
    is_inventory = button in ('放置方块', '放置物品')
    mcvars.SpawnIDCache = None if is_inventory else (id if id else target if isinstance(target, int) else None)
    mcvars.SpawnNameCache = target if isinstance(target, str) else None
    mcvars.ActorCache = None

    try:
        option_widget = panel(f'生成器子面板.{button}选项')
        should_click = True
        if is_inventory:
            if isinstance(target, str):
                if target:
                    from mineprep import inventory

                    category = 'Blocks' if button == '放置方块' else 'Items'
                    should_click = bool(inventory.select_option_by_target(option_widget.target, category, target))
            elif target:
                should_click = False
        else:
            option_widget.set_string(target)

        if should_click:
            panel(f'生成器子面板.{button}_可右键').click(0)
    finally:
        mcvars.SpawnIDCache = None
        mcvars.SpawnNameCache = None
    actor = mcvars.ActorCache

    if not actor:
        warn(i18n.spawn.target_missing('{button}: {target} 不存在', '{button}: {target} does not exist').format(
            button=str(button), target=str(target)))
        return None
    if loc:
        actor.set_actor_location(loc, False, True)
    if rot:
        actor.set_actor_rotation(rot, True)
    if scale:
        actor.set_actor_scale3d(scale)
    return actor


def spawn_block(target='', loc=None, rot=None, scale=None) -> unreal.Actor:
    """放置单个方块"""
    return spawn_helper('放置方块', target, loc, rot, scale)

def spawn_item(target='', loc=None, rot=None, scale=None) -> unreal.Actor:
    """放置物品"""
    return spawn_helper('放置物品', target, loc, rot, scale)

_BASE_MOB_BP = '/Game/Mineprep/生物模型rigs/Core/基础生物模型'
_SPLIT_MOB_BP = '/Game/Mineprep/生物模型rigs/Core/头身分离绑定基础生物模型'
_SLIM_HEAD_MATERIALS = {
    'SKM_Head': {'*': '/Game/Mineprep/生物模型rigs/Mob/Biped/player_slim/MI_player_slim'},
    'SKM_Head_Face2D': {
        'Face2D': '/Game/Mineprep/生物模型rigs/Mob/Biped/player_slim/MI_player_slim_Face2D',
        '*': '/Game/Mineprep/生物模型rigs/Mob/Biped/player_slim/MI_player_slim',
    },
    'SKM_Head_Face3D': {'*': '/Game/Mineprep/生物模型rigs/Mob/Biped/player_slim/MI_player_slim_Face3D'},
}


def _apply_slim_head_materials(head_comp, head_mesh, body_asset_path: str) -> None:
    """为 `player_slim`（Alex）自动覆盖头部材质槽。"""
    if '/player_slim/' not in str(body_asset_path or ''):
        return
    slot_map = _SLIM_HEAD_MATERIALS.get(head_mesh.get_name())
    if not slot_map:
        return
    for idx, slot in enumerate(head_mesh.get_editor_property('materials') or ()):
        sname = str(slot.get_editor_property('material_slot_name'))
        slim_mi_path = slot_map.get(sname) or slot_map.get('*')
        if slim_mi_path and unreal.EditorAssetLibrary.does_asset_exist(slim_mi_path):
            slim_mi = unreal.load_asset(slim_mi_path)
            if slim_mi is not None:
                head_comp.set_material(idx, slim_mi)


def _as_vector(value, *, default=None):
    if value is None:
        return default
    if isinstance(value, unreal.Vector):
        return value
    if isinstance(value, (int, float)):
        v = float(value)
        return unreal.Vector(v, v, v)
    return unreal.Vector(float(value[0]), float(value[1]), float(value[2]))


def _as_rotator(value):
    if value is None:
        return unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0)
    if isinstance(value, unreal.Rotator):
        return value
    return unreal.Rotator(pitch=float(value[0]), yaw=float(value[1]), roll=float(value[2]))


def _mob_placement_target():
    editor = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    camera = editor.get_level_viewport_camera_info()
    if not camera or camera[0] is None:
        return unreal.Vector(0.0, 0.0, 0.0), False
    location, rotation = camera
    direction = unreal.MathLibrary.get_forward_vector(rotation)
    hit = unreal.SystemLibrary.line_trace_single(
        world(), location, location + direction * 100000.0,
        unreal.TraceTypeQuery.ECC_VISIBILITY, True, [], unreal.DrawDebugTrace.NONE)
    if hit:
        values = hit.to_tuple()
        if values[0]:
            return values[5], True
    return location + direction * 500.0, False


def spawn_mob(
    target='',
    loc=None,
    rot=None,
    scale=None,
    baby=False,
    id: int=None,
    *,
    select=False,
    combo=None,
    head=None,
    npc=False,
    anim_style='default',
    require_anim=True,
) -> unreal.Actor:
    """直接放置内置新版生物（不依赖生成器蓝图面板）；默认 select=False 以便批量放置。

    Args:
        head: 可选，仅对已内置无头身体的角色（如 player / player_slim）生效。传入 `'auto'` 时，
            若目标有内置无头身体则自动以头身分离装配默认 2D 表情头（`npc=True` 使用 `通用头身分离NPC`），
            否则静默回退为一体模型；也可显式传短名（`'plain'` / `'2d'` / `'3d'` / `'big_eyes_2d'` / `'big_eyes_3d'`）
            或完整头部 SkeletalMesh 路径。
        npc: 可选，传入 `True` 时改为放置并自动装配 `通用NPC`（或头身分离时的 `通用头身分离NPC`）。
        anim_style: 可选，仅 `npc=True` 时生效（`'default'` / `'vanilla'` / `'trailer'` / `'mocap'`）。
        require_anim: 可选，仅 `npc=True` 时生效；默认 `True`，若当前生物暂无打包动作集则告警并返回 `None`。
    """
    from mineprep import inventory

    asset_path, entry, fell_back = inventory.resolve_mob_asset(
        target, baby=bool(baby), id=id, combo=combo,
    )
    if not asset_path:
        label = target if target != '' else (id if id is not None else 'selected')
        warn(i18n.spawn.target_missing('{button}: {target} 不存在', '{button}: {target} does not exist').format(
            button='放置生物', target=str(label)))
        mcvars.ActorCache = None
        return None

    display = entry.name if entry is not None else asset_path.rsplit('/', 1)[-1]
    from mineprep.mob import npc as npc_mod

    base_scale = _as_vector(scale, default=unreal.Vector(1.0, 1.0, 1.0))
    if fell_back:
        scale_vec = unreal.Vector(
            base_scale.x * npc_mod.BABY_BODY_SCALE,
            base_scale.y * npc_mod.BABY_BODY_SCALE,
            base_scale.z * npc_mod.BABY_BODY_SCALE,
        )
    else:
        scale_vec = base_scale

    head_mesh = None
    head_path = ''
    want_head = (head is not None and head is not False and str(head).strip() != '') or (fell_back and head is None)
    if want_head:
        is_auto_head = (head is None) or (isinstance(head, str) and head.strip().casefold() == 'auto')
        body_path = inventory.resolve_split_body_asset(asset_path)
        has_split_body = bool(body_path and unreal.EditorAssetLibrary.does_asset_exist(body_path))
        if is_auto_head:
            if has_split_body:
                head_path = inventory.resolve_head_asset('2d')
                loaded_head = unreal.load_asset(head_path) if head_path else None
                if isinstance(loaded_head, unreal.SkeletalMesh):
                    head_mesh = loaded_head
                    asset_path = body_path
        else:
            head_path = inventory.resolve_head_asset(head)
            if not head_path:
                warn(f'无法识别头部选项: {head!r}（支持 auto / plain / 2d / 3d / big_eyes_2d / big_eyes_3d 或资产路径）')
                mcvars.ActorCache = None
                return None
            head_mesh = unreal.load_asset(head_path)
            if not isinstance(head_mesh, unreal.SkeletalMesh):
                warn(f'放置头身分离生物失败，未找到头部骨骼网格体: {head_path}')
                mcvars.ActorCache = None
                return None
            if not has_split_body:
                warn(f'{display} 暂未内置头身分离无头身体资产（期望路径: {body_path or asset_path}）')
                mcvars.ActorCache = None
                return None
            asset_path = body_path

    if fell_back:
        if head_mesh is not None:
            warn(f'暂未内置 {display} 的幼体资产，已按经典幼崽比例（身体 0.5× / 头部 0.75×）放置')
        else:
            warn(f'暂未内置 {display} 的幼体资产，已按 0.5× 缩放放置')

    mesh = unreal.load_asset(asset_path)
    if not isinstance(mesh, unreal.SkeletalMesh):
        warn(f'放置生物失败，未找到骨骼网格体: {asset_path}')
        mcvars.ActorCache = None
        return None

    return _place_mob_actor(
        mesh, head_mesh=head_mesh, loc=loc, rot=rot, label=display,
        scale=scale_vec if scale is not None or fell_back else None,
        baby=bool(baby) and not fell_back, select=select, npc=npc,
        head_scale=npc_mod.BABY_HEAD_RELATIVE_SCALE if fell_back else None,
        anim_style=anim_style, require_anim=require_anim,
    )


def _place_mob_actor(mesh, *, head_mesh, loc, rot, scale, label, baby, head_scale,
                     select, npc, anim_style, require_anim, mob_id=None):
    """内置模型与模组导入的骨骼模型共用放置、选择和缓存逻辑。"""
    if npc:
        from mineprep.mob import npc as npc_mod
        try:
            mob_actor = npc_mod.place_npc(
                mesh,
                mob_id=mob_id,
                head_mesh=head_mesh,
                loc=loc,
                rot=rot,
                scale=scale,
                baby=baby,
                label=f'{label}_NPC',
                style=str(anim_style or 'default'),
                head_scale=head_scale,
                require_anim=bool(require_anim),
                select=bool(select),
            )
        except ValueError as exc:
            warn(str(exc))
            mcvars.ActorCache = None
            return None
        mcvars.ActorCache = mob_actor
        return mob_actor

    scale_vec = _as_vector(scale, default=unreal.Vector(1, 1, 1))
    bp_path = _SPLIT_MOB_BP if head_mesh is not None else _BASE_MOB_BP
    actor_class = unreal.load_class(None, bp_path + '.' + bp_path.rsplit('/', 1)[-1] + '_C')
    if actor_class is None:
        raise RuntimeError(f'找不到生物基础蓝图: {bp_path}')

    rot_val = _as_rotator(rot)
    if loc is not None:
        position = _as_vector(loc)
    else:
        position, grounded = _mob_placement_target()
        if grounded:
            bounds = mesh.get_bounds()
            bottom = bounds.origin.z - bounds.box_extent.z
            position = unreal.Vector(position.x, position.y, position.z - bottom * scale_vec.z)

    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    with unreal.ScopedEditorTransaction('放置生物'):
        mob_actor = subsystem.spawn_actor_from_class(actor_class, position, rot_val)
        if not mob_actor:
            raise RuntimeError('Failed to spawn mob Actor')
        try:
            mob_actor.skeletal_mesh_component.set_skeletal_mesh_asset(mesh)
            if head_mesh is not None:
                head_comp = next(
                    c for c in mob_actor.get_components_by_class(unreal.SkeletalMeshComponent)
                    if c.get_name() == 'Head'
                )
                head_comp.set_anim_instance_class(None)
                head_comp.set_skeletal_mesh_asset(head_mesh)
                head_comp.set_animation_mode(unreal.AnimationMode.ANIMATION_CUSTOM_MODE)
                head_comp.set_relative_transform(unreal.Transform(), False, True)
                if head_scale is not None:
                    head_comp.set_relative_scale3d(unreal.Vector(head_scale, head_scale, head_scale))
                _apply_slim_head_materials(head_comp, head_mesh, mesh.get_path_name())
            if scale is not None:
                mob_actor.set_actor_scale3d(scale_vec)
            from mineprep.mob.aux_collision import sync_actor_aux_collision
            sync_actor_aux_collision(mob_actor, force=True)
            mob_actor.set_actor_label(label)
            if select:
                subsystem.set_selected_level_actors([mob_actor])
        except Exception:
            subsystem.destroy_actor(mob_actor)
            raise
    mcvars.ActorCache = mob_actor
    return mob_actor

def spawn_preset(target='', loc=None, rot=None, scale=None, id: int=None) -> unreal.Actor:
    """放置预设素材, 指定id时忽略target名称"""
    return spawn_helper('预设素材', target, loc, rot, scale, id)

def attach(target='', loc=None, rot=None, scale=None, id: int=None) -> unreal.Actor:
    """附加组件至选中项, 指定id时忽略target名称"""
    return spawn_helper('附加组件', target, loc, rot, scale, id)


def spawn_blocks(mesh=None, transforms=None, loc=(0,0,0), rot=(0,0,0), *, collision=None) -> unreal.Actor:
    """放置一个模型的实例；Transform 可为迭代器，仍采用 UE 厘米和局部变换。"""
    from mineprep.structure import _add_transform_instances
    if transforms is None:
        transforms = [unreal.Transform()]
    if isinstance(mesh, str):
        mesh = unreal.load_asset(mesh) if mesh.startswith('/') and not mesh.endswith('.json') else import_block(mesh)
        if not isinstance(mesh, unreal.StaticMesh):
            raise ValueError('spawn_blocks requires a StaticMesh or an importable block model')
    loaded_class = uclass('/Game/Mineprep/MC_Blueprint/Core/实例化方块.实例化方块')
    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(loaded_class, loc, rot)
    if actor is None:
        raise RuntimeError('Cannot create instanced block Actor')
    ism = actor.root_component
    try:
        ism.set_editor_property('StaticMesh', mesh)
        if collision is not None:
            ism.set_collision_profile_name('BlockAll' if collision else 'NoCollision')
            ism.set_editor_property('can_ever_affect_navigation', bool(collision))
        ism.clear_instances()
        _add_transform_instances(ism, transforms, update_navigation=collision is not False)
    except Exception:
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).destroy_actor(actor)
        raise
    return actor

