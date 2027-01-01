try:
    import unreal
except ModuleNotFoundError as exc:
    if exc.name != 'unreal':
        raise
    # 普通 Python 允许导入图片 API，不加载 UE 插件或面板。
    def i18n(zh, en):
        return zh
else:
    from mineprep import i18n

mod_info = {
    'Name': i18n('皮肤&装扮编辑器', 'Skin & Wardrobe Editor'),
    'Description': i18n(
        '编辑选中角色的皮肤纹理、头部材质与头发/帽子等角色装扮',
        'Edit skin textures, head materials, and character wardrobe (hair, hats, accessories)',
    ),
    'Version': '2.1',
    'CreatedBy': 'Pig',
    'Credits': '[MC Skin Converter](https://util.gflash.eu/mcskinconverter/)',
    'EnabledByDefault': True,
    'ReloadWithMineprep': True,
    'Priority': 1,
}


def register():
    from . import panel
    panel.SkinEditor.register(True)


def show(page='materials'):
    """打开单例「皮肤&装扮编辑器」并跳到指定页（materials / paint / wardrobe / items / 0..3）。"""
    from . import panel
    return panel.show(page)


def current():
    """返回当前打开面板的页面 ID；未打开时返回 None。"""
    from . import panel
    return panel.current()


def unregister():
    import sys
    from . import panel
    panel.SkinEditor.unregister()
    for sub in (
        'api', 'panel', 'ops', 'paint', 'props', 'snippets', 'item_ops', 'item_panel',
        'skin_shave',
        'wardrobe_catalog', 'wardrobe_models', 'wardrobe_ops', 'wardrobe_physics', 'wardrobe_panel',
    ):
        sys.modules.pop(f'{__name__}.{sub}', None)
        globals().pop(sub, None)
