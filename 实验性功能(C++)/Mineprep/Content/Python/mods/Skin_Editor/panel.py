"""皮肤与表情编辑器面板。"""
import unreal
import mineprep
from functools import partial
from pathlib import Path
from mineprep import i18n
from . import item_panel, ops, paint, wardrobe_panel
from .props import (
    ItemAssetOptions,
    ItemLocalOptions,
    ItemPoseOptions,
    SkinBatchTools,
    SkinCodeTools,
    SkinEditorOptions,
    SkinPaintTools,
    WardrobeOptions,
)

PAGES = (
    i18n('编辑材质', 'Edit Materials'),
    i18n('绘制皮肤', 'Paint Skin'),
    i18n('装扮', 'Wardrobe'),
    i18n('物品', 'Items'),
)
PAGE_IDS = ('materials', 'paint', 'wardrobe', 'items')
PAGE_ALIASES = {
    'materials': 0, 'material': 0, 'mat': 0, '编辑材质': 0,
    'paint': 1, 'skin': 1, '绘制皮肤': 1,
    'wardrobe': 2, 'hair': 2, '装扮': 2,
    'items': 3, 'item': 3, 'handheld': 3, '物品': 3,
}
TAB_DIM = 0.4


def resolve_page_index(page) -> int:
    """将页面 ID、中英文名或 0..3 索引解析为页签下标。"""
    if isinstance(page, int) and not isinstance(page, bool):
        if 0 <= page < len(PAGE_IDS):
            return page
        raise LookupError(f'页面索引越界 {page!r}，可用范围: 0..{len(PAGE_IDS) - 1}')
    key = str(page or '').strip().lower()
    if key in PAGE_ALIASES:
        return PAGE_ALIASES[key]
    known = ', '.join(PAGE_IDS)
    raise LookupError(f'未知页面 {page!r}。可用页面: {known}')


class SkinEditor(mineprep.Mod):
    _unique_ = True
    _label_ = i18n('皮肤&装扮编辑器', 'Skin & Wardrobe Editor')

    def __init__(self, context=None):
        self.options = SkinEditorOptions()
        self.paint_tools = SkinPaintTools()
        self.code_tools = SkinCodeTools()
        self.batch_tools = SkinBatchTools()
        self.wardrobe_options = WardrobeOptions()
        self.item_local_options = ItemLocalOptions()
        self.item_asset_options = ItemAssetOptions()
        self.item_pose_options = ItemPoseOptions()
        self._sel_hook = None
        self._syncing = False
        self._current_page = 0
        self._tabs = []
        self._pages = None
        self._split = None
        self._left = None
        self._right = None
        self._body_title = None
        self._head_title = None
        self._body_view = None
        self._head_view = None
        self._actor_spin = None
        self._pad = None
        self._batch = None
        self._wardrobe = None
        self._items = None
        super().__init__(context)

    def draw(self, context=None):
        layout = self.layout
        header = layout.row(padding=(3, 2))
        tabs = header.row(align=(1, 2))
        self._tabs = []
        self._pages = layout.switcher(align=(0, 0), fill=1)
        self._pending_pages = {}
        self._pad = self._wardrobe = self._items = None
        builders = (self._draw_materials, self._draw_paint, self._draw_wardrobe, self._draw_items)
        for i, (label, build) in enumerate(zip(PAGES, builders)):
            btn = tabs.button(
                label, align=1, padding=(4, 2), size=12,
                on_clicked=partial(self.show_page, i),
            )
            self._tabs.append(btn)
            self._pending_pages[i] = (build, self._pages.col(align=(0, 0)))
        header.button(
            i18n('打开模组', 'Open Mod'),
            on_clicked=lambda: mineprep.startfile(str(Path(__file__).resolve().parent)),
            align=3, padding=(4, 2), size=12, fill=1
        )
        self.show_page(0)

    def show_page(self, index):
        index = resolve_page_index(index)
        self._current_page = index
        self._items_active = index == 3
        if index in self._pending_pages:
            build, page = self._pending_pages.pop(index)
            build(page)
        if self._items_active:
            self._items.refresh()
        elif index == 2:
            self._wardrobe.refresh()
        self._pages.set_active_widget_index(index)
        for i, btn in enumerate(self._tabs):
            btn.set_render_opacity(1.0 if i == index else TAB_DIM)
        return PAGE_IDS[index]

    def current_page(self) -> str:
        return PAGE_IDS[self._current_page]

    def _draw_materials(self, layout):
        actors = ops.selected_actors()
        actor = actors[0] if actors else None
        meshes = mineprep.mob.resolve_meshes(actor)
        main, head = meshes.body, meshes.head

        split = self._split = layout.splitter(ratio=0.5, fill=1)
        self._left = split.first.col(fill=1, padding=3, align=(0, 0))
        self._right = split.second.col(fill=1, padding=3, align=(0, 0))

        self._body_title = self._left.text('', size=12, padding=(3, 4), clip=True)
        self._body_view = _material_prop(self._left, main)
        self._head_title = self._right.text('', size=12, padding=(3, 4))
        self._head_view = _material_prop(self._right, head)

        footer = layout.row(align=(1, 3), padding=(3, 1))
        footer.text('Actor', size=10, padding=(3, 1), align=(1, 2))
        self._actor_spin = footer.spinbox(
            1, min=1, max=1, step=1, digits=0, width=32,
            padding=(3, 1, 18, 1), align=(1, 2),
            on_value_changed=lambda v: ops.on_actor_index(self, v),
        )
        footer.prop(
            self.options, 'Body',
            i18n('身体', 'Body'),
            align=(1, 2),
            on_property_changed=lambda _: ops.apply_columns(self),
        )
        footer.prop(
            self.options, 'Head',
            i18n('头部', 'Head'),
            align=(1, 2),
            padding=(-2, 1),
            on_property_changed=lambda _: ops.apply_columns(self),
        )

        ops.bind_selection(self)
        ops.refresh(self)
        ops.apply_columns(self)

    def _draw_paint(self, layout: mineprep.Layout):
        self._pad = paint.Pad(self.paint_tools)

        split = layout.splitter(ratio=0.5, fill=1)
        left = split.first.col(align=(0, 0), fill=1, padding=3)
        props = split.second.row(align=(0, 0), fill=1)
        mid = props.col(fill=1, padding=3, align=(0, 0))
        right = props.col(fill=1, padding=3, align=(0, 0))

        box = left.scalebox(align=(2, 2), fill=1)
        box.target.set_editor_property('Stretch', unreal.Stretch.SCALE_TO_FIT)
        box.target.set_editor_property(
            'StretchDirection', unreal.StretchDirection.DOWN_ONLY)
        border = box.border(
            color=paint.FRAME,
            padding=2,
            align=(2, 2),
            on_mouse_button_down=self._pad.down,
            on_mouse_button_up=self._pad.up,
            on_mouse_move=self._pad.move,
        )
        img = border.image(
            self._pad.rt,
            size=paint.display_size(paint.RT, paint.RT, self.paint_tools.ViewSize),
            padding=0,
            align=(2, 2),
        )
        img.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
        self._pad.bind_image(img)
        self._pad.bind_hover(border)
        if self.paint_tools.Texture:
            paint.on_tools_changed(self, 'Texture')
        else:
            self.paint_tools.ExportPath = paint.png_path_from_tex(None)

        footer = left.row(align=(1, 3), padding=3)
        footer.checkbox(
            '', size=10, align=(1, 3),
            tooltip=i18n('实时取色（读取光标下像素，开销较高）', 'Live color sampling under cursor (slower)'),
            on_check_state_changed=self._pad.set_sample_color,
        )
        hint = footer.text(
            '', size=10, align=(1, 3), clip=True,
            color=paint.HINT_WHITE)
        self._pad.bind_hint(hint)

        mid.prop(
            self.paint_tools,
            on_property_changed=lambda n: paint.on_tools_changed(self, n),
        )
        actions = mid.row(padding=(0, 3))
        actions.button(
            i18n('还原', 'Revert'),
            on_clicked=lambda: paint.restore(self),
            padding=(3,3,3,0), size=12, fill=1, text_scaling=True,
        )
        actions.button(
            i18n('宽臂', 'Wide Arms'),
            on_clicked=lambda: paint.use_snippet(self, 'wide_arms'),
            padding=(3,3,3,0), size=12, fill=1, text_scaling=True,
        )
        actions.button(
            i18n('细臂', 'Slim Arms'),
            on_clicked=lambda: paint.use_snippet(self, 'slim_arms'),
            padding=(3,3,3,0), size=12, fill=1, text_scaling=True,
        )
        layers = mid.row(padding=(0, 3))
        layers.button(
            i18n('仅留内层', 'Keep Inner Layer'),
            on_clicked=lambda: paint.use_snippet(self, 'keep_inner'),
            padding=(3,0,3,3), size=12, fill=1, text_scaling=True,
        )
        layers.button(
            i18n('仅留外层', 'Keep Outer Layer'),
            on_clicked=lambda: paint.use_snippet(self, 'keep_outer'),
            padding=(3,0,3,3), size=12, fill=1, text_scaling=True,
        )
        layers.button(
            i18n('应用叠加', 'Apply Overlay'),
            on_clicked=lambda: paint.use_snippet(self, 'apply_overlay'),
            padding=(3,0,3,3), size=12, fill=1, text_scaling=True,
        )
        mid.button(
            i18n('保存皮肤纹理', 'Save Skin Texture'),
            on_clicked=lambda: paint.save(self),
            padding=(3,0,3,3), size=12
        )
        mid.button(
            i18n('导出 PNG', 'Export PNG'),
            on_clicked=lambda: paint.export_png(self),
            padding=3, size=12
        )


        right.prop(self.code_tools, padding = (0, 3))
        right.button(
            i18n('运行 Python 脚本', 'Run Python Script'),
            on_clicked=lambda: paint.run_code(self),
            padding=3, size=12,
        )
        right.button(
            i18n('批量处理', 'Batch Process'),
            on_clicked=lambda: paint.run_batch(self),
            padding=3, size=12,
        )
        right.button(
            i18n('保存所有新纹理', 'Save All New Textures'),
            on_clicked=lambda: paint.save_batch(self),
            padding=3, size=12,
        )
        right.spacer()
        right.prop(self.batch_tools)
        self._batch = right
        right.hide(not self.paint_tools.Advanced)

    def _draw_wardrobe(self, layout: mineprep.Layout):
        self._wardrobe = wardrobe_panel.WardrobeTab(self, self.wardrobe_options)
        self._wardrobe.build(layout)

    def _draw_items(self, layout: mineprep.Layout):
        self._items = item_panel.ItemsTab(
            self,
            self.item_local_options,
            self.item_asset_options,
            self.item_pose_options,
        )
        self._items.build(layout)

    def _is_key(self, bound, key):
        return bool(bound) and unreal.InputLibrary.equal_equal_key_key(key, bound)

    def destruct(self):
        ops.unbind_selection(self)
        if self._items is not None:
            self._items.clear_preview_cache()

    def on_key_down(self, key):
        super().on_key_down(key)
        if not self._pad:
            return
        if self._is_key(self.paint_tools.PickKey, key):
            self._pad.pick_color()
        if self._is_key(self.paint_tools.PeekKey, key):
            self._pad.show_source(True)

    def on_key_up(self, key):
        if self._pad and self._is_key(self.paint_tools.PeekKey, key):
            self._pad.show_source(False)

    def on_mouse_wheel(self, delta):
        if not self._pad or not self._pages:
            return
        if int(self._pages.get_active_widget_index()) != 1:
            return
        state = unreal.InputLibrary.get_modifier_keys_state()
        if not unreal.InputLibrary.modifier_keys_state_is_control_down(state):
            self.layout.set_consume_mouse_wheel(unreal.ConsumeMouseWheel.WHEN_SCROLLING_POSSIBLE)
            return
        self.layout.set_consume_mouse_wheel(unreal.ConsumeMouseWheel.NEVER)
        hover = self._pad.hover
        if not mineprep.is_valid(hover):
            return
        try:
            uv = hover.get_mouse_uv()
        except Exception:
            return
        if uv.x < 0.0 or uv.x > 1.0 or uv.y < 0.0 or uv.y > 1.0:
            return
        paint.nudge_view(self, delta)


def _material_prop(layout, obj):
    if obj:
        return layout.prop(obj, categories=['Materials'], fill=1)
    view = layout.custom(unreal.DetailsView, fill=1)
    view.set_editor_property('categories_to_show', ['Materials'])
    return view


def show(page='materials') -> str:
    """打开单例「皮肤&装扮编辑器」面板并切换到指定页面（须在 UE 游戏线程调用）。

    ``page`` 支持 ``'materials'`` / ``'paint'`` / ``'wardrobe'`` / ``'items'``、中文页名或 0..3。
    """
    idx = resolve_page_index(page)
    return SkinEditor.open().show_page(idx)


def current() -> str | None:
    """返回当前页面 ID；面板未打开时返回 None。"""
    host = SkinEditor.instance()
    return host.current_page() if host is not None else None
