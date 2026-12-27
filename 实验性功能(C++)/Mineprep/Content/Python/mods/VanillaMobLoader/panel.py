"""MC 原版生物加载器面板界面。"""
import time
from functools import partial

import unreal
import mineprep
from mineprep import i18n
from .assets import AssetStore, load_settings, save_settings
from .props import LoaderOptions
from . import composition, api, names

CATEGORIES = {
    'ALL': i18n('全部', 'All'),
    'Regular': i18n('常规', 'Regular'),
    'Babies': i18n('幼体', 'Babies'),
    'Custom': i18n('自定义', 'Custom'),
    'Legacy': i18n('历史版本', 'Legacy'),
    'Unsupported': i18n('未支持', 'Unsupported'),
}


def label(category):
    return CATEGORIES.get(category, category)


def _join_texts(parts, sep=' · '):
    """用 ``unreal.Text.format`` 拼接多段文案，保留每段 ``i18n`` 文本的实时语言切换能力。"""
    items = [p for p in parts if p is not None and p != '']
    if not items:
        return ''
    result = items[0] if isinstance(items[0], unreal.Text) else unreal.Text(str(items[0]))
    fmt = unreal.Text('{a}' + sep + '{b}')
    for part in items[1:]:
        result = fmt.format(a=result, b=part)
    return result


def picture(parent, size):
    node = parent.image(size=size, color=unreal.LinearColor(1, 1, 1, 0), padding=1, align=(2, 2))
    node.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
    return node


class VanillaMobLoader(mineprep.Mod):
    _unique_ = True
    _label_ = i18n('MC原版生物加载器', 'Vanilla Mob Loader')

    def __init__(self, context=None):
        self.options = LoaderOptions()
        self.store = AssetStore()
        self.catalog = self.store.cached_catalog()
        settings = load_settings()

        self.category = settings.get('category', 'Regular') if self.catalog else 'Regular'
        if self.catalog and self.category not in ['ALL'] + self.catalog.categories:
            self.category = 'Regular' if 'Regular' in self.catalog.categories else self.catalog.categories[0]
        previous = settings.get('selected', []) if self.catalog else []
        self.selected_keys = list(dict.fromkeys(k for k in previous if self.catalog and k in self.catalog.by_key))
        saved_face = settings.get('face_mode', '2d')
        if saved_face == 'none':
            saved_face = 'off'
        self.face_mode = saved_face if saved_face in ('off', '2d', '3d') else '2d'
        saved_bend = settings.get('bend_mode', 'off')
        if saved_bend == 'none':
            saved_bend = 'off'
        self.bend_mode = saved_bend if saved_bend in ('off', 'sharp', 'smooth', 'segment') else 'off'
        saved_extrude = settings.get('extrude_mode', 'off')
        if saved_extrude == 'none':
            saved_extrude = 'off'
        self.extrude_mode = saved_extrude if saved_extrude in ('off', 'all', 'head', 'body') else 'off'
        self.place_as_npc = bool(settings.get('place_as_npc', False))
        saved_npc_style = str(settings.get('npc_style', 'default'))
        self.npc_style = saved_npc_style if saved_npc_style in ('default', 'vanilla', 'trailer', 'mocap') else 'default'
        self.options.SavePath = settings.get('save_path') or composition.DEFAULT_SAVE_PATH
        self.options.PreferJava = settings.get('prefer_java', True)
        self._split_head = {
            False: settings.get('try_split_head', self.face_mode in ('2d', '3d')),
            True: settings.get('npc_split_head', False),
        }
        self.options.TrySplitHead = self._split_head[self.place_as_npc]
        self.options.Bevel = float(settings.get('bevel', 0.0))
        from mineprep.mob.face import DEFAULT_FACE_OPTIONS, hex_to_linear_rgba
        self.options.CustomFaceParams = bool(settings.get('custom_face_params', False))
        self.options.EyeDepth = float(settings.get('eye_depth', 0.12))
        self.options.MouthDepth = float(settings.get('mouth_depth', 0.22))
        self.options.UseTeeth = bool(settings.get('use_teeth', False))
        cavity_hex = str(settings.get('mouth_cavity_color') or DEFAULT_FACE_OPTIONS['mouth_cavity_color'])
        try:
            self.options.MouthCavityColor = unreal.LinearColor(*hex_to_linear_rgba(cavity_hex, 1.0))
        except Exception:
            self.options.MouthCavityColor = unreal.LinearColor(*hex_to_linear_rgba(DEFAULT_FACE_OPTIONS['mouth_cavity_color'], 1.0))
        self.options.BrowThickness = float(settings.get('brow_thickness', 0.08))
        self.options.BrowHeight = float(settings.get('brow_height', 0.50))
        self.options.BrowFollowBlink = bool(settings.get('brow_blink_follow', False))
        self.options.SaveName = str(settings.get('save_name', composition.automatic_name(self.selected_entries(), self.face_mode, self.bend_mode, self.options.Bevel, self.extrude_mode)))
        try:
            self.main_split_ratio = max(0.35, min(0.85, float(settings.get('main_split_ratio', 0.72))))
        except (TypeError, ValueError):
            self.main_split_ratio = 0.72
        try:
            self.right_split_ratio = max(0.15, min(0.80, float(settings.get('right_split_ratio', 0.48))))
        except (TypeError, ValueError):
            self.right_split_ratio = 0.48
        self._split_save_due = 0.0
        self.query = ''

        self.rows = []
        self.textures = {}
        self.attempted = set()
        self.refreshing = False
        self._build_job = None
        self._refresh_job = None
        self.closed = False
        self.tick_handle = None
        self._search_due = 0
        self._elapsed = 0
        self._size = (0, 0)
        self._grid_images = {}
        self._buttons = {}
        self._detail_image = None
        self._details_key = None
        self._missing = 0
        self._status = ''
        self._status_text = None
        self._image_view = None

        selected_entry = self.catalog.by_key.get(self.selected) if self.catalog else None
        self.expanded = {selected_entry.parent_key} if selected_entry and selected_entry.parent_key else set()
        self._cells = {}
        self._groups = {}
        self._badges = {}
        self._highlighted = {}
        self._visible_keys = set()

        try:
            super().__init__(context)
            self.tick_handle = unreal.register_slate_post_tick_callback(self._tick)
        except Exception:
            self.destruct()
            raise

    @property
    def selected(self):
        return self.selected_keys[0] if self.selected_keys else ''

    @selected.setter
    def selected(self, key):
        self.selected_keys = [key] if key else []

    def selected_entries(self):
        return [self.catalog.by_key[k] for k in self.selected_keys if k in self.catalog.by_key] if self.catalog else []

    def draw(self: mineprep.Mod, context=None):
        self.frame = self.layout.sizebox(1080, 660, padding=0)
        root = self.frame.col(align=(0, 0), padding=8)

        header = root.row(padding=(0, 4))
        header.text(i18n('浏览 CEM 目录，可优先导入本地 Java GLB。刷新资源需要联网。\n 按住 Shift 多选，按顺序组合 CEM 模型。',
                       'Browse the CEM catalog and optionally prefer local Java GLBs. Refreshing requires internet.'
                       '\n Hold Shift to combine CEM models in selection order.'),
                    size=10, wrap=True, align=(1, 2), fill=1)
        self.refresh_button = header.button(i18n('刷新资源', 'Refresh Assets'), size=12, on_clicked=self.refresh)

        searchrow = root.row(padding=(0, 5))
        self.search = searchrow.textbox(
            hint=i18n('搜索名称或 ID…', 'Search name or ID…'),
            fill=1, align=(0, 2), on_text_changed=self._search_changed)
        self.clear_button = searchrow.button(i18n('清除', 'Clear'), size=12, on_clicked=lambda: self.search.set_text(''))

        body = root.row(fill=1, align=(0, 0), padding=0)
        left_col = body.sizebox(150, align=(0, 0), padding=(0, 4)).col(align=(0, 0), padding=0)
        self.categories = left_col.scrollbox(fill=1, align=(0, 0)).col()
        npc_box = left_col.col(align=(0, 0), padding=(4, 6))
        self.npc_checkbox = npc_box.checkbox(
            i18n('放置NPC', 'Place NPC'),
            size=12,
            on_check_state_changed=self._npc_mode_changed,
        )
        self.npc_checkbox.set_is_checked(self.place_as_npc)
        self.npc_style_combo = npc_box.combo(
            {
                'default': i18n('默认风格', 'Default Style'),
                'vanilla': i18n('原版风格', 'Vanilla Style'),
                'trailer': i18n('宣传片风格', 'Trailer Style'),
                'mocap': i18n('动捕风格', 'Mocap Style'),
            },
            selected=self.npc_style,
            padding=(0, 4),
            on_selection_changed=self._npc_style_changed,
        )
        self.npc_bp_button = npc_box.button(
            i18n('生成蓝图', 'Create Blueprint'), size=11, on_clicked=self.create_npc_blueprint,
        )

        self.main_splitter = body.splitter(
            ratio=self.main_split_ratio,
            vertical=False,
            limits=(0.35, 0.85),
            fill=1,
            on_changed=self._main_split_changed,
        )

        middle = self.main_splitter.first.col(fill=1, align=(0, 0), padding=(8, 4))
        self.heading = middle.text('', size=15)
        self.grid_scroll = middle.scrollbox(fill=1, align=(0, 0), padding=0, clip=True)
        self.grid = self.grid_scroll.col(padding=0)

        self.right_splitter = self.main_splitter.second.splitter(
            ratio=self.right_split_ratio,
            vertical=True,
            limits=(0.15, 0.80),
            fill=1,
            padding=(4, 4),
            on_changed=self._right_split_changed,
        )
        self.details_scroll = self.right_splitter.first.scrollbox(fill=1, align=(0, 0), clip=True)
        self.details = self.details_scroll.col()
        self._create_detail_widgets()

        right_bottom = self.right_splitter.second.col(fill=1, align=(0, 0), padding=0)
        options_scroll = right_bottom.scrollbox(fill=1, align=(0, 0), clip=True)
        options_col = options_scroll.col(align=(0, 0), padding=0)
        options_col.prop(self.options, on_property_changed=self._options_changed)
        face_row = options_col.row(padding=(2, 3))
        face_row.text(i18n('面部表情', 'Face Rig'), size=11, align=(1, 2))
        # Note: Unreal FName('none') == NAME_None, which UComboBoxKey.AddOption ignores! Use 'off' for the None option.
        self.face_combo = face_row.combo(
            {
                'off': i18n('无', 'None'),
                '2d': '2D',
                '3d': '3D',
            },
            selected=self.face_mode,
            fill=1,
            on_selection_changed=self._face_mode_changed,
        )
        bend_row = options_col.row(padding=(2, 3))
        bend_row.text(i18n('四肢弯曲', 'Limb Bend'), size=11, align=(1, 2))
        self.bend_combo = bend_row.combo(
            {
                'off': i18n('关闭', 'Off'),
                'sharp': i18n('硬弯', 'Sharp'),
                'smooth': i18n('平滑', 'Smooth'),
                'segment': i18n('分段', 'Segment'),
            },
            selected=self.bend_mode,
            fill=1,
            on_selection_changed=self._bend_mode_changed,
        )
        extrude_row = options_col.row(padding=(2, 3))
        extrude_row.text(i18n('外层挤出', '3D Outer Layer'), size=11, align=(1, 2))
        self.extrude_combo = extrude_row.combo(
            {
                'off': i18n('关闭', 'Off'),
                'all': i18n('全部', 'All'),
                'head': i18n('仅头部', 'Head Only'),
                'body': i18n('仅身体', 'Body Only'),
            },
            selected=self.extrude_mode,
            fill=1,
            on_selection_changed=self._extrude_mode_changed,
        )
        self.load_button = right_bottom.button('', size=12, on_clicked=self.load_entity)
        self._load_button_label = self.load_button.text(i18n('放置生物', 'Place Mob'), size=12, align=2, padding=2)
        self.load_button.set_is_enabled(False)
        self.reload_button = right_bottom.button(i18n('重新导入生物', 'Reimport Mob'), size=12,
                                                 on_clicked=self.reload_entity)
        self.reload_button.set_is_enabled(False)

        self.status = root.text('', size=11, wrap=True)
        self._status_text = None

        self._build_categories()
        self._build_grid(rebuild=True)
        self._refresh_npc_state()

    def _build_categories(self):
        self.categories.clear_children()
        self.category_buttons = {}

        for name in ['ALL'] + (self.catalog.categories if self.catalog else list(CATEGORIES)[1:]):
            button = self.categories.button(label(name), size=12, on_clicked=partial(self.set_category, name), padding=(2, 5))
            button.set_is_enabled(self.catalog is not None)
            button.set_background_color(unreal.LinearColor(0.3, 0.7, 1, 1) if name == self.category else unreal.LinearColor(1, 1, 1, 1))
            self.category_buttons[name] = button

        self.search.set_is_enabled(self.catalog is not None)
        self.clear_button.set_is_enabled(self.catalog is not None)

    def _search_changed(self, text):
        self.query = str(text)
        self._search_due = time.monotonic() + 0.15

    def set_category(self, name):
        self.category = name
        self.grid_scroll.set_scroll_offset(0)
        self._build_categories()
        self._build_grid()

    def _build_grid(self, rebuild=False):
        self._image_view = None
        if rebuild:
            if self.catalog:
                names.register(self.catalog)
            self.grid.clear_children()
            self._grid_images.clear()
            self._buttons.clear()
            self._cells.clear()
            self._groups.clear()
            self._badges.clear()
            self._highlighted.clear()
            self._visible_keys.clear()
            self.empty = self.grid.text('', size=14, wrap=True)

            for entry in self.catalog.entries if self.catalog else []:
                group = (entry.category, entry.group)
                if group not in self._groups:
                    section = self.grid.col(padding=0)
                    title = section.text(_join_texts([label(entry.category), entry.group], ' '), size=12, padding=(2, 8))
                    wrap = section.wrapbox(inner_padding=6, padding=0)
                    self._groups[group] = (section, title, wrap)

                wrap: mineprep.Layout = self._groups[group][2]
                cell = wrap.sizebox(124, 150, padding=0)
                button = cell.button(on_clicked=partial(self.select, entry.key), padding=0, align=(0, 0))
                content = button.col(padding=5, align=(0, 0))
                image = picture(content, 88)
                self._grid_images.setdefault(entry.id, []).append(image)

                title = content.text(names.text(entry.name), size=11, wrap=True, align=(2, 1), padding=(-5, 1))

                count = len(self.catalog.variants.get(entry.key, []))
                if entry.parent_key:
                    content.text(i18n('变体', 'Variants'), size=9, align=(2, 1), padding=(0, 1))
                elif count:
                    self._badges[entry.key] = content.text('', size=9, align=(2, 1), padding=(0, 1))

                tip = (unreal.Text('{name} · {id} · {parent}').format(
                           name=names.text(entry.name), id=entry.id, parent=names.text(entry.parent_name))
                       if entry.parent_name else
                       unreal.Text('{name} · {id}').format(name=names.text(entry.name), id=entry.id))
                button.set_tool_tip_text(tip)
                self._buttons[entry.key] = button
                self._cells[entry.key] = cell
                if entry.id in self.textures:
                    image.set_brush_resource_object(self.textures[entry.id])
                    self._fit_image(image, self.textures[entry.id], 88)

        self.rows = self.catalog.browse(self.category, self.query, self.expanded) if self.catalog else []
        visible = {e.key for e in self.rows}
        changed = set(self._cells) if rebuild else self._visible_keys ^ visible
        for key in changed:
            self._cells[key].hide(key not in visible)
        self._visible_keys = visible

        groups = {(e.category, e.group) for e in self.rows}
        for group, (section, title, wrap) in self._groups.items():
            section.hide(group not in groups)
            title.hide(not group[1] and self.category != 'ALL')

        for key, badge in self._badges.items():
            badge.set_text(unreal.Text('{sign}{count} {label}').format(
                sign='−' if key in self.expanded else '+',
                count=len(self.catalog.variants[key]),
                label=i18n('变体', 'Variants'),
            ))

        valid = [k for k in self.selected_keys if self.catalog and k in self.catalog.by_key]
        if valid != self.selected_keys:
            self.selected_keys = valid
            self.options.SaveName = composition.automatic_name(self.selected_entries(), self.face_mode, self.bend_mode, self.options.Bevel, self.extrude_mode)
        count = sum(self.category == 'ALL' or e.category == self.category
                    for e in self.catalog.entries) if self.catalog else 0
        self.heading.set_text(unreal.Text('{label} · {count}').format(label=label(self.category), count=count))
        self.empty.hide(bool(self.rows))
        self.empty.set_text(i18n('没有匹配的模板', 'No matching templates') if self.catalog else
                            i18n('尚未下载模板目录，请点击「刷新资源」获取最新信息。', 'No template catalog. Click Refresh assets to download the latest information.'))

        if rebuild or self._details_key != tuple(self.selected_keys):
            self._build_details()
        self._highlight()
        self._save()
        self._update_status()

    def _save(self):
        from mineprep.mob.face import linear_rgba_to_hex
        previous = {} if self.catalog else load_settings()
        if not save_settings(previous.get('category', self.category), previous.get('selected', self.selected_keys),
                             save_path=self.options.SavePath, save_name=self.options.SaveName,
                             expansion=self.options.LayerExpansion, random_scale=self.options.RandomScale,
                             prefer_java=self.options.PreferJava, try_split_head=self._split_head[False],
                             npc_split_head=self._split_head[True],
                             bevel=float(self.options.Bevel),
                             face_mode=self.face_mode, bend_mode=self.bend_mode, extrude_mode=self.extrude_mode,
                             place_as_npc=bool(self.place_as_npc), npc_style=self.npc_style,
                             custom_face_params=bool(self.options.CustomFaceParams),
                             eye_depth=self.options.EyeDepth, mouth_depth=self.options.MouthDepth,
                             use_teeth=bool(self.options.UseTeeth),
                             mouth_cavity_color=linear_rgba_to_hex(self.options.MouthCavityColor),
                             brow_thickness=self.options.BrowThickness, brow_height=self.options.BrowHeight,
                             brow_blink_follow=bool(self.options.BrowFollowBlink),
                             main_split_ratio=self.main_split_ratio,
                             right_split_ratio=self.right_split_ratio):
            self._status = i18n('设置未保存：缓存目录不可写', 'Settings not saved: cache is not writable')

    def _main_split_changed(self, ratio):
        self.main_split_ratio = float(ratio)
        self._split_save_due = time.monotonic() + 0.3

    def _right_split_changed(self, ratio):
        self.right_split_ratio = float(ratio)
        self._split_save_due = time.monotonic() + 0.3

    def _auto_name_candidates(self, entries):
        return {
            composition.automatic_name(entries, fm, bm, bv, em)
            for fm in ('off', 'none', '2d', '3d')
            for bm in ('off', 'none', 'sharp', 'smooth', 'segment')
            for bv in (0.0, 0.1)
            for em in ('off', 'none', 'all', 'head', 'body')
        }

    def _face_mode_changed(self, key, _reason=None):
        new_mode = str(key) if str(key) in ('off', '2d', '3d') else '2d'
        entries = self.selected_entries()
        auto_candidates = self._auto_name_candidates(entries)
        self.face_mode = new_mode
        if entries and (not self.options.SaveName or self.options.SaveName in auto_candidates):
            self.options.SaveName = composition.automatic_name(entries, new_mode, self.bend_mode, self.options.Bevel, self.extrude_mode)
        self._refresh_selection_status()
        self._save()

    def _bend_mode_changed(self, key, _reason=None):
        new_mode = str(key) if str(key) in ('off', 'sharp', 'smooth', 'segment') else 'off'
        entries = self.selected_entries()
        auto_candidates = self._auto_name_candidates(entries)
        self.bend_mode = new_mode
        if entries and (not self.options.SaveName or self.options.SaveName in auto_candidates):
            self.options.SaveName = composition.automatic_name(entries, self.face_mode, new_mode, self.options.Bevel, self.extrude_mode)
        self._refresh_selection_status()
        self._save()

    def _extrude_mode_changed(self, key, _reason=None):
        new_mode = str(key) if str(key) in ('off', 'all', 'head', 'body') else 'off'
        entries = self.selected_entries()
        auto_candidates = self._auto_name_candidates(entries)
        self.extrude_mode = new_mode
        if entries and (not self.options.SaveName or self.options.SaveName in auto_candidates):
            self.options.SaveName = composition.automatic_name(entries, self.face_mode, self.bend_mode, self.options.Bevel, new_mode)
        self._refresh_selection_status()
        self._save()

    def _npc_mode_changed(self, checked):
        self.place_as_npc = bool(checked)
        self.options.TrySplitHead = self._split_head[self.place_as_npc]
        self._refresh_npc_state()
        self._refresh_selection_status()
        self._save()

    def _npc_style_changed(self, key, _reason=None):
        if _reason == unreal.SelectInfo.DIRECT:
            return
        val = str(key)
        self.npc_style = val if val in ('default', 'vanilla', 'trailer', 'mocap') else 'default'
        self._save()

    def _npc_support(self):
        from mineprep.mob import npc as npc_mod
        return npc_mod.check_catalog_npc_support(
            self.selected_entries(),
            prefer_java=bool(self.options.PreferJava),
            java_root=mineprep.paths.glb or '',
        )

    def _refresh_npc_state(self):
        if not getattr(self, 'npc_bp_button', None):
            return
        self.npc_bp_button.hide(not self.place_as_npc)
        self._load_button_label.set_text(
            i18n('放置NPC', 'Place NPC') if self.place_as_npc else i18n('放置生物', 'Place Mob')
        )
        entry = self.catalog.by_key.get(self.selected) if self.catalog else None
        base_enabled = bool(entry) and not self.refreshing
        if not self.place_as_npc:
            self.load_button.set_is_enabled(base_enabled)
            self.npc_style_combo.hide(True)
            self.npc_bp_button.set_is_enabled(False)
            return
        from mineprep.mob import npc as npc_mod
        ok, info, _anim_path = self._npc_support()
        self.load_button.set_is_enabled(base_enabled and ok)
        self.npc_bp_button.set_is_enabled(base_enabled and ok)
        combo = self.npc_style_combo
        combo.hide(not ok)
        if ok:
            styles = npc_mod.packaged_styles(info)
            if styles != getattr(self, '_shown_styles', None):
                combo.clear_options()
                for key in styles:
                    combo.add_option(key)
                self._shown_styles = styles
            combo.set_selected_option(self.npc_style if self.npc_style in styles else 'default')

    def _refresh_selection_status(self):
        if self.refreshing or self.closed:
            return
        entries = self.selected_entries()
        if not entries or not self.catalog:
            self._status = ''
            self._update_status()
            return
        parts = [_join_texts([names.text(e.name) for e in entries], ' + ')]
        try:
            face_opts = {'eye_depth': float(self.options.EyeDepth)} if self.options.CustomFaceParams else None
            status, asset_name, _asset_path = api.inspect_build_asset_status(
                self.catalog,
                [e.key for e in entries],
                save_path=self.options.SavePath,
                name=self.options.SaveName,
                prefer_java=bool(self.options.PreferJava),
                try_split_head=self.options.TrySplitHead,
                face=self.face_mode,
                face_options=face_opts,
                bend=self.bend_mode,
                bevel=float(self.options.Bevel),
                extrude=self.extrude_mode,
            )
            if status == 'builtin':
                parts.append(i18n('复用内置库 ({name})', 'Reuse built-in ({name})').format(name=asset_name))
            elif status == 'existing':
                parts.append(i18n('复用已有 ({name})', 'Reuse existing ({name})').format(name=asset_name))
            elif status == 'conflict':
                parts.append(i18n('同名冲突，请改名或重新导入', 'Name conflict; rename or reimport'))
            elif status == 'import':
                parts.append(i18n('将导入新模型 ({name})', 'Will import ({name})').format(name=asset_name))
        except Exception:
            pass
        if self.place_as_npc:
            ok, info, _anim_path = self._npc_support()
            if ok:
                parts.append(i18n('NPC动作：{name}', 'NPC Anim: {name}').format(name=info))
            else:
                reasons = {
                    'multi_select': i18n('仅支持单个生物', 'Single mob only'),
                    'non_mob': i18n('非生物', 'Not a mob'),
                    'need_java_rig': i18n('需开启层级骨架', 'Needs Java rig'),
                    'missing_glb': i18n('缺少本地 Java GLB', 'Local Java GLB missing'),
                    'missing_anim': i18n('暂无动画', 'No anim'),
                }
                reason = reasons.get(info, i18n('不可用', 'Unavailable'))
                parts.append(i18n('不可放NPC：{reason}', 'NPC unavailable: {reason}').format(reason=reason))
        self._status = _join_texts(parts)
        self._update_status()

    def select(self, key):
        state = unreal.InputLibrary.get_modifier_keys_state()
        self._select(key, unreal.InputLibrary.modifier_keys_state_is_shift_down(state))

    def _select(self, key, additive=False):
        if not self.catalog or key not in self.catalog.by_key:
            return
        old = list(self.selected_keys)
        if additive:
            if key in self.selected_keys:
                self.selected_keys.remove(key)
            else:
                self.selected_keys.append(key)
        else:
            self.selected_keys = [key]
        if old != self.selected_keys:
            self.options.SaveName = composition.automatic_name(self.selected_entries(), self.face_mode, self.bend_mode, self.options.Bevel, self.extrude_mode)
        if self.catalog.variants.get(key):
            if not additive and key in self.expanded:
                self.expanded.remove(key)
            elif key in self.selected_keys:
                self.expanded.add(key)
            self._build_grid()
        else:
            self._build_details()
            self._highlight()
            self._save()
            self._update_status()

    def _highlight(self):
        active = {key: min(i,1) for i,key in enumerate(self.selected_keys)}
        for key in self._highlighted.keys() | active.keys():
            if self._highlighted.get(key) == active.get(key):
                continue
            if key in self._buttons:
                color = ((.3,.7,1,1) if active[key] == 0 else (.35,1,.4,1)) if key in active else (1,1,1,1)
                self._buttons[key].set_background_color(unreal.LinearColor(*color))
        self._highlighted = active

    def _create_detail_widgets(self):
        # 右栏详情控件只创建一次，切换选中项与刷新时直接复用
        self._detail_empty = self.details.text(i18n('选择模板查看详情', 'Select a template to view details'), size=13, wrap=True)
        self._detail_body = self.details.col()
        self._detail_image = picture(self._detail_body, 170)
        self._detail_name = self._detail_body.text('', size=17, wrap=True, align=(2, 1), padding=(0, 2))
        self._detail_info = info = self._detail_body.col()
        self._detail_fields = {}
        for key in ('id', 'category', 'textures', 'parent', 'description', 'model', 'filename'):
            text = info.text('', size=10 if key in ('textures', 'model', 'filename') else 11, wrap=True)
            self._detail_fields[key] = text

    def _build_details(self):
        self._details_key = tuple(self.selected_keys)
        entry = self.catalog.by_key.get(self.selected) if self.catalog else None
        enabled = bool(entry) and not self.refreshing
        self.load_button.set_is_enabled(enabled)
        self.reload_button.set_is_enabled(enabled)
        self._refresh_npc_state()
        self._refresh_selection_status()
        self.details_scroll.set_scroll_offset(0)
        self._detail_empty.hide(bool(entry))
        self._detail_body.hide(not entry)
        self._detail_info.hide(not self.options.ShowDetails)
        # 切换条目时先清空旧预览图，防止新条目无缩略图时残留旧图像
        tex = self.textures.get(entry.id) if entry else None
        self._detail_image.set_brush_resource_object(tex)
        self._detail_image.set_color_and_opacity(unreal.LinearColor(1, 1, 1, 0))
        if not entry:
            return
        if tex:
            self._fit_image(self._detail_image, tex, 170)
        entries = self.selected_entries()
        self._detail_name.set_text(_join_texts([names.text(e.name) for e in entries], ' + '))
        values = {
            'id': entry.id,
            'category': label(entry.category),
            'textures': i18n('仅应用主皮肤，附加贴图暂不加载', 'Primary skin only; additional textures are not loaded')
                        if self.catalog.texture_count(entry) > 1 else '',
            'parent': i18n('父模板：{name}', 'Parent: {name}').format(name=names.text(entry.parent_name)) if entry.parent_name else '',
            'description': names.description(entry),
            'model': 'Model: ' + entry.model,
            'filename': 'JEM: ' + entry.filename + '.jem',
        }
        if len(entries) > 1:
            values = dict.fromkeys(values, '')
            values['description'] = _join_texts([
                _join_texts([
                    names.text(e.name), e.id, label(e.category), names.description(e),
                    'Model: ' + e.model, 'JEM: ' + e.filename + '.jem',
                    i18n('仅使用主皮肤', 'Primary skin only') if self.catalog.texture_count(e) > 1 else '',
                ], '\n') for e in entries
            ], '\n+\n')
        for key, value in values.items():
            self._detail_fields[key].set_text(value)
            self._detail_fields[key].hide(not bool(value))

    def _options_changed(self, name):
        if str(name) == 'TrySplitHead':
            self._split_head[self.place_as_npc] = bool(self.options.TrySplitHead)
        if str(name) == 'ShowDetails' and getattr(self, '_detail_info', None):
            self._detail_info.hide(not self.options.ShowDetails)
        if str(name) == 'Bevel':
            entries = self.selected_entries()
            auto_candidates = self._auto_name_candidates(entries)
            if entries and (not self.options.SaveName or self.options.SaveName in auto_candidates):
                self.options.SaveName = composition.automatic_name(
                    entries, self.face_mode, self.bend_mode, self.options.Bevel, self.extrude_mode
                )
        if str(name) == 'PreferJava':
            self._refresh_npc_state()
        if str(name) in ('PreferJava', 'TrySplitHead', 'Bevel', 'SavePath', 'SaveName', 'CustomFaceParams'):
            self._refresh_selection_status()
        self._save()

    def reload_entity(self):
        self._load_entity(reload=True)

    def load_entity(self):
        self._load_entity()

    def create_npc_blueprint(self):
        self._load_entity(create_blueprint=True)

    def _load_entity(self, reload=False, create_blueprint=False):
        if self.refreshing or self.closed or not self.selected or not self.catalog:
            return

        from . import importer
        self.refreshing = True
        self.refresh_button.set_is_enabled(False)
        self.load_button.set_is_enabled(False)
        self.npc_bp_button.set_is_enabled(False)
        self.reload_button.set_is_enabled(False)
        try:
            entries = self.selected_entries()
            npc_mode = bool(self.place_as_npc or create_blueprint) and not reload
            npc_style = str(self.npc_style_combo.get_selected_option())
            npc_anim_set_path = None
            if npc_mode:
                ok, reason, npc_anim_set_path = self._npc_support()
                if not ok:
                    reason_text = {
                        'multi_select': i18n('暂不支持多选组合放置 NPC', 'Multi-select cannot be placed as NPC'),
                        'non_mob': i18n('非生物实体不支持作为 NPC 放置', 'Non-mob entities cannot be placed as NPC'),
                        'need_java_rig': i18n('放置 NPC 需要开启「优先使用层级」', 'Enable Prefer Java rig to place NPC'),
                        'missing_glb': i18n('缺少本地 Java GLB', 'Local Java GLB missing'),
                        'missing_anim': i18n('该生物暂无可用 NPC 动画', 'No packaged NPC animation for this mob'),
                    }.get(reason, i18n('当前所选模型无法作为 NPC 放置', 'Selection cannot be placed as NPC'))
                    self._status = reason_text
                    self._finish_build()
                    return
            folder, name = composition.destination(self.options.SavePath, self.options.SaveName)
            self.options.SaveName = name
            self._save()
            placement = None if (reload or create_blueprint) else importer.placement_target()
            scale = self.options.ModelScale

            def progress(text):
                if not self.closed:
                    self._status = text
                    self._update_status()

            def conflict(conflicts):
                mineprep.panic(i18n('组合骨骼冲突', 'Conflicting bones'),
                               str(i18n('继续运行将使用主模型的骨骼，忽略后续多选模型的冲突骨骼。',
                                      'Continue to keep the first selected bone definitions and ignore later conflicting bones.'))
                               + '\n' + '\n'.join(conflicts))
                return True

            def stalled():
                mineprep.panic(i18n('资源下载停滞', 'Download stalled'),
                               i18n('连续 10 秒没有资源下载完成。可继续等待，或停止本次刷新。',
                                  'No resource completed for 10 seconds. Continue waiting or stop this refresh.'))
                return True

            def finished(job):
                try:
                    if self.closed:
                        return
                    if job.state == 'failed':
                        raise RuntimeError(job.error)
                    if job.state == 'cancelled':
                        self._status = i18n('已取消', 'Cancelled')
                        return
                    result = job.result
                    bp_res = None
                    if create_blueprint:
                        bp_res = api.create_built_npc_blueprint(
                            result, folder=folder, base_name=name, scale=scale,
                            anim_set=npc_anim_set_path, style=npc_style, sync_browser=True,
                        )
                    elif not reload:
                        if npc_mode:
                            api.place_built_npc(
                                result, placement=placement, scale=scale,
                                anim_set=npc_anim_set_path, style=npc_style,
                            )
                        else:
                            importer.place(result['mesh'], scale, placement, head_mesh=result['head_mesh'])
                    source_parts = [
                        i18n('内置生物库', 'Built-in Library')
                        if result.get('reused_builtin')
                        else ('Java GLB' if result['source'] == 'java_glb' else 'CEM')
                    ]
                    if npc_mode:
                        source_parts.append('NPC')
                    if result.get('rig_profile'):
                        source_parts.append('FK')
                    if result.get('bend_mode') and result['bend_mode'] != 'none':
                        source_parts.append(result['bend_mode'].capitalize())
                    if result.get('face_mode') and result['face_mode'] != 'none':
                        source_parts.append(result['face_mode'].upper())
                    if result.get('bevel', 0.0) > 0.0:
                        source_parts.append(f"Bevel {result['bevel']:g}")
                    ext_mode = result.get('extrude_mode')
                    if ext_mode and ext_mode != 'none':
                        ext_label = {'all': 'Extrude', 'head': 'ExtrudeHead', 'body': 'ExtrudeBody'}.get(ext_mode, ext_mode)
                        source_parts.append(ext_label)
                    if result['head_mesh'] is not None:
                        source_parts.append(i18n('头身分离', 'Split head'))
                    shown_asset = (
                        bp_res['name'] if bp_res is not None
                        else (result['mesh'].get_name() if result.get('reused_builtin') else name)
                    )
                    shown_name = _join_texts([names.text(e.name) for e in entries], ' + ')
                    if create_blueprint:
                        prefix = i18n('已生成NPC蓝图：{name} ({asset})', 'Created NPC Blueprint: {name} ({asset})').format(
                            name=shown_name, asset=shown_asset,
                        )
                    else:
                        prefix = (
                            i18n('已更新：{name} ({asset})', 'Updated: {name} ({asset})')
                            if reload
                            else i18n('已放置：{name} ({asset})', 'Placed: {name} ({asset})')
                        ).format(name=shown_name, asset=shown_asset)
                    status_parts = [prefix, _join_texts(source_parts, ' / ')]
                    if result['warnings']:
                        status_parts.append('; '.join(result['warnings']))
                    self._status = _join_texts(status_parts)
                except Exception as exc:
                    self._status = i18n('加载失败：{err}', 'Import failed: {err}').format(err=str(exc)[:220])
                    mineprep.warn('VanillaMobLoader', exc)
                finally:
                    self._finish_build()

            if self.options.CustomFaceParams:
                from mineprep.mob.face import linear_rgba_to_hex
                face_opts = {
                    'eye_depth': self.options.EyeDepth,
                    'mouth_depth': self.options.MouthDepth,
                    'use_teeth': bool(self.options.UseTeeth),
                    'mouth_cavity_color': linear_rgba_to_hex(self.options.MouthCavityColor),
                    'brow_thickness': self.options.BrowThickness,
                    'brow_height': self.options.BrowHeight,
                    'brow_blink_follow': bool(self.options.BrowFollowBlink),
                }
            else:
                face_opts = None
            self._build_job = api.build_entity(self.catalog, [e.key for e in entries],
                save_path=self.options.SavePath, name=name, layer_expansion=self.options.LayerExpansion,
                random_scale=self.options.RandomScale, reload=reload, prefer_java=self.options.PreferJava,
                try_split_head=self.options.TrySplitHead, face=self.face_mode, face_options=face_opts,
                bend=self.bend_mode, bevel=float(self.options.Bevel), extrude=self.extrude_mode,
                cache=self.store.cache, on_progress=progress,
                on_conflict=conflict, on_stall=stalled, on_done=finished)
        except Exception as exc:
            self._status = i18n('加载失败：{err}', 'Import failed: {err}').format(err=str(exc)[:220])
            mineprep.warn('VanillaMobLoader', exc)
            self._finish_build()

    def _finish_build(self):
        self._build_job = None
        self.refreshing = False
        if not self.closed:
            self.refresh_button.set_is_enabled(True)
            self.load_button.set_is_enabled(bool(self.selected))
            self.reload_button.set_is_enabled(bool(self.selected))
            self._refresh_npc_state()
            self._update_status()

    def _wait_batch(self, futures):
        pending = dict(futures)
        last = time.monotonic()
        while pending:
            future = next((f for f in pending if f.done()), None)
            if future is not None:
                self.store.futures.discard(future)
                last = time.monotonic()
                yield pending.pop(future), future
            else:
                if time.monotonic() - last >= 10:
                    self._status = i18n('资源下载较慢，正在继续等待…', 'Download is slow; still waiting…')
                    self._update_status()
                    last = time.monotonic()
                yield None

    def refresh(self):
        if self.refreshing or self.closed:
            return

        self.refreshing = True
        self.store.close()
        self.store = AssetStore()
        self.attempted.clear()
        self._image_view = None
        self._missing = 0
        self.refresh_button.set_is_enabled(False)
        self.load_button.set_is_enabled(False)
        self.npc_bp_button.set_is_enabled(False)
        self.reload_button.set_is_enabled(False)
        self._status = i18n('正在下载模板目录', 'Downloading catalog')
        self._update_status()
        self._refresh_job = self._refresh_assets()

    @mineprep.asynctask
    def _refresh_assets(self):
        try:
            yield
            future = self.store.submit(self.store.refresh_catalog)
            for event in self._wait_batch({future: None}):
                if event is None:
                    yield
                else:
                    _, result = event
                    data, saved = result.result()

            self.catalog = data
            self.expanded.clear()
            if self.category not in ['ALL'] + data.categories:
                self.category = data.categories[0]
            self._build_categories()
            self._build_grid(rebuild=True)
            yield

            ids = list(dict.fromkeys(e.id for e in data.entries))
            progress = i18n('正在读取缓存并补齐缩略图', 'Loading cached thumbnails and downloading missing ones')
            self._status = _join_texts([progress, f'0/{len(ids)}'])
            self._update_status()
            futures = {self.store.submit(self.store.thumbnail, ident): ident for ident in ids}
            for event in self._wait_batch(futures):
                if event is not None:
                    ident, result = event
                    try:
                        raw = result.result()
                    except Exception:
                        raw = None
                    if not self._apply_png(ident, raw or self.store.cached_png(ident)) and ident not in self.textures:
                        self._missing += 1
                    self.attempted.add(ident)
                    self._status = _join_texts([progress, f'{len(self.attempted)}/{len(ids)}'])
                    self._update_status()
                yield  # 每帧最多导入一张缩略图，下载等待期间也让出主线程。

            self._status = (i18n('全部资源刷新完成', 'Asset refresh complete') if saved and not self.store.unsaved else
                               i18n('刷新完成，但部分缓存未保存', 'Refresh complete; some cache was not saved'))
        except Exception as exc:
            self._status = _join_texts([i18n('刷新停止，请重试', 'Refresh stopped; please retry'), str(exc)[:120]], ': ')
            mineprep.warn('VanillaMobLoader', exc)
        finally:
            self.store.close()
            self._refresh_job = None
            self.refreshing = False
            if not self.closed:
                self.refresh_button.set_is_enabled(True)
                self.load_button.set_is_enabled(bool(self.selected))
                self.reload_button.set_is_enabled(bool(self.selected))
                self._refresh_npc_state()
                self._update_status()

    def _update_status(self):
        messages = [self._status] if (self._status is not None and self._status != '') else []
        if self._missing:
            messages.append(i18n('部分缩略图不可用', 'Some thumbnails unavailable'))
        text = _join_texts(messages)
        key = (id(self._status), bool(self._missing), str(text))
        if key == self._status_text:
            return
        self.status.set_text(text)
        self.status.hide(not messages)
        self._status_text = key

    def _apply_png(self, ident, raw):
        if not raw:
            return False
        try:
            tex = unreal.RenderingLibrary.import_buffer_as_texture2d(mineprep.world(), raw)
            if tex is None:
                return False
            tex.set_editor_property('filter', unreal.TextureFilter.TF_NEAREST)
            self.textures[ident] = tex

            for image in self._grid_images.get(ident, []):
                image.set_brush_resource_object(tex)
                self._fit_image(image, tex, 88)

            entry = self.catalog.by_key.get(self.selected) if self.catalog else None
            if entry and entry.id == ident and self._detail_image:
                self._detail_image.set_brush_resource_object(tex)
                self._fit_image(self._detail_image, tex, 170)
            return True
        except Exception:
            return False

    @staticmethod
    def _fit_image(image, tex, size):
        image.set_color_and_opacity(unreal.LinearColor(1, 1, 1, 1))
        width, height = tex.blueprint_get_size_x(), tex.blueprint_get_size_y()
        scale = size / max(width, height, 1)
        image.set_desired_size_override(unreal.Vector2D(width * scale, height * scale))

    def _images_tick(self):
        # 优先加载当前选中项与滚动视口附近的缩略图
        middle_w = max(124, int((self._size[0] - 180) * self.main_split_ratio))
        columns = max(1, int(middle_w / 130))
        window = columns * 8
        max_start = max(0, len(self.rows) - window)
        start = min(max_start, max(0, int(self.grid_scroll.get_scroll_offset() / 156) * columns - columns))
        view = (columns, start, self.selected, len(self.rows))
        if view == self._image_view:
            return
        candidates = self.rows[start:start + window]
        chosen = self.catalog.by_key.get(self.selected) if self.catalog else None
        if chosen:
            candidates = [chosen] + candidates

        budget = 4
        for entry in candidates:
            ident = entry.id
            if ident in self.attempted or ident in self.textures:
                continue
            if not budget:
                break
            budget -= 1
            self.attempted.add(ident)
            if self._apply_png(ident, self.store.cached_png(ident)):
                continue
            self._missing += 1
        else:
            # Cache only once this view is exhausted; a full budget continues next tick.
            self._image_view = view

    def _tick(self, delta):
        if self.closed:
            return
        self._elapsed += delta
        if self._elapsed < 0.1:
            return
        self._elapsed = 0

        try:
            size = self.layout.get_local_size()
            desired = (max(780, int(size.x) - 8), max(480, int(size.y) - 8))
            if desired != self._size:
                self._size = desired
                self.frame.set_width_override(desired[0])
                self.frame.set_height_override(desired[1])

            if self._split_save_due and time.monotonic() >= self._split_save_due:
                self._split_save_due = 0.0
                self._save()
            if self.refreshing:
                return
            if self._search_due and time.monotonic() >= self._search_due:
                self._search_due = 0
                self.grid_scroll.set_scroll_offset(0)
                self._build_grid()
            self._images_tick()
            self._update_status()
        except Exception as exc:
            mineprep.warn('VanillaMobLoader UI', exc)
            self.destruct()

    def destruct(self):
        if self.closed:
            return
        if self._split_save_due:
            self._split_save_due = 0.0
            self._save()
        self.closed = True
        if self._refresh_job is not None:
            self._refresh_job.destroy()
            self._refresh_job = None
        if self._build_job is not None:
            self._build_job.cancel()
            self._build_job = None
        if self.tick_handle is not None:
            unreal.unregister_slate_post_tick_callback(self.tick_handle)
            self.tick_handle = None
        self.store.close()
        self.textures.clear()
