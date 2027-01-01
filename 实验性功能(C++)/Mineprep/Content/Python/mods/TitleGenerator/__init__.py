"""像素标题生成器 v3 模组入口。"""

mod_info = {
    'Version': '3.0',
    'EnabledByDefault': True,
    'ReloadWithMineprep': True,
}


def register():
    from .panel import TitleGenerator
    TitleGenerator.register(True)


def unregister():
    from . import ops
    from .panel import TitleGenerator
    ops.cancel_all()
    TitleGenerator.unregister()
