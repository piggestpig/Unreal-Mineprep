"""皮肤&装扮编辑器第 4 页「物品」面板（资源包 / 本地图片 / UE 资产 + 左右手握姿微调）。"""
from __future__ import annotations

from collections import Counter, OrderedDict
from functools import partial
from pathlib import Path

import unreal
import mineprep
from mineprep import i18n, inventory
from . import item_ops as iops, ops as skin_ops, wardrobe_ops as wops

SOURCE_TABS = (
    (0, i18n('资源包', 'Resource Pack')),
    (1, i18n('本地图片', 'Local Image')),
    (2, i18n('UE 资产', 'UE Asset')),
)
GRIP_OPTIONS = {
    'tool': i18n('工具 / 剑', 'Tool / Sword'),
    'bow': i18n('弓', 'Bow'),
    'generic': i18n('通用', 'Generic'),
    'custom': i18n('自定义', 'Custom'),
}
AUTO_BONE_KEY = '__auto__'
EMPTY_OPTION_KEY = '__none__'
PREVIEW_CACHE_SIZE = 24  # 常用、最近各一页


def _load_image_buffer(path: Path) -> bytes | None:
    try:
        from io import BytesIO
        from PIL import Image
        with Image.open(path) as img:
            if img.format == 'PNG' and max(img.size) <= 256:
                return path.read_bytes()
            img.thumbnail((256, 256), Image.Resampling.NEAREST)
            out = BytesIO()
            img.convert('RGBA').save(out, format='PNG')
            return out.getvalue()
    except Exception:
        return None


class ItemsTab:
    """管理「物品」页签状态、三种物品来源与左右手装卸/握姿微调。"""

    def __init__(self, mod, local_options, asset_options, pose_options):
        self.mod = mod
        self.local_options = local_options
        self.asset_options = asset_options
        self.pose_options = pose_options

        self.source_mode = 0           # 0=资源包, 1=本地图片, 2=UE 资产
        self.quick_recent = False      # False=常用, True=最近装备
        self.active_hand = 'hand_r'    # 'hand_l' | 'hand_r'
        self.grip_preset = 'tool'
        self.bone_override = ''        # '' 表示自动手部挂点
        self.search_query = ''
        self.selected_pack_id = 'minecraft:iron_sword'
        self._pack_total = 0
        self._pack_entries = []
        self._pack_by_id = {}
        self._recent_ids = iops.load_recent_items()
        self._tex_cache = OrderedDict()
        self._editing_worn = False
        self._last_local_mesh = None
        self._syncing = False
        self._status_msg = ''
        self._bone_choices_sig: tuple[str, ...] = ()

        # Widget handles
        self._target_text = None
        self._source_btns = {}
        self._source_switcher = None
        self._search_box = None
        self._pack_combo = None
        self._count_text = None
        self._common_btn = None
        self._recent_btn = None
        self._quick_box = None
        self._quick_btns = {}
        self._hand_btns = {}
        self._hand_labels = {}
        self._preview_box = None
        self._preview_image = None
        self._preview_title = None
        self._preview_path = None
        self._preview_hint = None
        self._apply_btn = None
        self._apply_label = None
        self._grip_combo = None
        self._bone_combo = None
        self._swap_btn = None
        self._remove_btn = None
        self._remove_label = None
        self._reset_btn = None
        self._msg_text = None

    def clear_preview_cache(self) -> None:
        self._tex_cache.clear()

    def _load_texture(self, path: Path | None):
        if path is None:
            return None
        key = str(path)
        try:
            st = path.stat()
        except OSError:
            return None
        sig = (int(st.st_mtime_ns), int(st.st_size))
        cached = self._tex_cache.get(key)
        if cached is not None and cached[0] == sig and mineprep.is_valid(cached[1]):
            self._tex_cache.move_to_end(key)
            return cached[1]
        raw = _load_image_buffer(path)
        if not raw:
            return None
        try:
            tex = unreal.RenderingLibrary.import_buffer_as_texture2d(mineprep.world(), raw)
            if tex is None:
                return None
            tex.set_editor_property('filter', unreal.TextureFilter.TF_NEAREST)
            self._tex_cache[key] = (sig, tex)
            self._tex_cache.move_to_end(key)
            while len(self._tex_cache) > PREVIEW_CACHE_SIZE:
                self._tex_cache.popitem(last=False)
            return tex
        except Exception:
            return None

    @staticmethod
    def _apply_icon(image_node, tex, size: int) -> bool:
        if not mineprep.is_valid(image_node):
            return False
        if tex is None:
            image_node.set_brush_resource_object(None)
            image_node.set_color_and_opacity(unreal.LinearColor(1.0, 1.0, 1.0, 0.0))
            return False
        image_node.set_brush_resource_object(tex)
        image_node.set_color_and_opacity(unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
        w = max(1, int(tex.blueprint_get_size_x()))
        h = max(1, int(tex.blueprint_get_size_y()))
        scl = float(size) / float(max(w, h))
        image_node.set_desired_size_override(unreal.Vector2D(w * scl, h * scl))
        image_node.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
        return True

    def _current_actor(self):
        actors = skin_ops.selected_actors()
        if not actors:
            return None
        idx = skin_ops._spin_index(self.mod)
        if 1 <= idx <= len(actors):
            return actors[idx - 1]
        return actors[0]

    def build(self, layout: mineprep.Layout) -> None:
        top = layout.row(padding=(4, 3), align=(0, 2))
        self._target_text = top.text(i18n('未选中 Actor', 'No actor selected'), size=11, fill=1, clip=True)

        split = layout.splitter(ratio=0.58, fill=1)
        left = split.first.col(align=(0, 0), fill=1, padding=4)
        right = split.second.col(align=(0, 0), fill=1, padding=4)

        # Left: 3 source tabs
        srow = left.row(padding=(0, 2))
        self._source_btns = {}
        for idx, label in SOURCE_TABS:
            btn = srow.button(
                label,
                on_clicked=partial(self.set_source, idx),
                size=11, padding=(3, 2), fill=1, text_scaling=True,
            )
            self._source_btns[idx] = btn

        self._source_switcher = left.switcher(align=(0, 0), fill=1)

        # Source 0: Resource Pack
        p_pack = self._source_switcher.col(align=(0, 0), fill=1, padding=(0, 4))
        self._search_box = p_pack.textbox(
            hint=i18n('搜索全部物品 · 输入名称或 ID，例如 铁剑 / sword', 'Search all items by name or ID, e.g. iron_sword'),
            on_text_changed=self._on_search_changed,
            padding=(0, 2),
        )
        crow = p_pack.row(padding=(0, 3), align=(0, 2))
        self._pack_combo = crow.combo(
            {},
            on_selection_changed=self._on_pack_combo_changed,
            fill=1, padding=(0, 0, 6, 0),
        )
        self._count_text = crow.text('0 / 0', size=10, align=(3, 2), padding=(2, 0))

        qbar = p_pack.row(padding=(0, 4, 0, 2), align=(0, 2))
        self._common_btn = qbar.button(
            i18n('常用', 'Common'),
            on_clicked=partial(self.set_quick_mode, False),
            size=11, padding=(4, 1),
        )
        self._recent_btn = qbar.button(
            i18n('最近装备', 'Recent'),
            on_clicked=partial(self.set_quick_mode, True),
            size=11, padding=(4, 1),
        )
        qbar.text(
            i18n('点选预览 · 装备后才生成网格', 'Preview on click · Builds mesh on equip'),
            size=9, align=(3, 2), fill=1, color=unreal.LinearColor(0.65, 0.70, 0.76, 0.9),
        )
        self._quick_box = p_pack.scrollbox(fill=1, padding=2)

        # Source 1: Local Image
        p_local = self._source_switcher.col(align=(0, 0), fill=1, padding=(0, 6))
        p_local.prop(
            self.local_options,
            on_property_changed=self._on_local_changed,
            pass_rootname=True,
        )
        p_local.text(
            i18n('选择透明背景 PNG / WebP / JPG 图片。仅在此预览，点击装备时按轮廓建模并隔离路径。',
                 'Select a transparent PNG / WebP / JPG image. Mesh is built into an isolated folder only on equip.'),
            size=10, wrap=True, padding=(4, 6), color=unreal.LinearColor(0.68, 0.74, 0.80, 0.9),
        )

        # Source 2: UE Asset
        p_asset = self._source_switcher.col(align=(0, 0), fill=1, padding=(0, 6))
        p_asset.button(
            i18n('使用内容浏览器所选资产', 'Use Selected Content Browser Asset'),
            on_clicked=self.pick_content_browser_asset,
            size=11, padding=(4, 3), text_scaling=True,
        )
        p_asset.prop(
            self.asset_options,
            on_property_changed=self._on_asset_changed,
            pass_rootname=True,
        )
        p_asset.text(
            i18n('支持 StaticMesh 与 SkeletalMesh，装备时直接挂接，不重新导入。',
                 'Supports StaticMesh and SkeletalMesh directly without re-importing.'),
            size=10, wrap=True, padding=(4, 6), color=unreal.LinearColor(0.68, 0.74, 0.80, 0.9),
        )

        # Right: Hands selector
        hrow = right.row(padding=(0, 2))
        self._hand_btns = {}
        self._hand_labels = {}
        for slot, title in (('hand_l', i18n('左手', 'Left Hand')), ('hand_r', i18n('右手', 'Right Hand'))):
            btn = hrow.button(on_clicked=partial(self.set_hand, slot), padding=(4, 2), fill=1, align=(0, 0), clip=True)
            col = btn.col(padding=2, align=(0, 0))
            col.text(title, size=9, clip=True, color=unreal.LinearColor(0.72, 0.78, 0.86, 0.95))
            lbl = col.text(i18n('空', 'Empty'), size=11, clip=True)
            self._hand_btns[slot] = btn
            self._hand_labels[slot] = lbl

        # Preview card
        prow = right.row(padding=(0, 6), align=(0, 2))
        self._preview_box = prow.sizebox(88, 88, padding=(0, 0, 8, 0), align=(1, 2))
        self._preview_image = self._preview_box.image(
            size=88, color=unreal.LinearColor(1.0, 1.0, 1.0, 0.0), padding=0, align=(2, 2),
        )
        self._preview_image.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
        pinfo = prow.col(fill=1, align=(0, 2), padding=0)
        self._preview_title = pinfo.text('', size=13, wrap=True, padding=(0, 1))
        self._preview_path = pinfo.text('', size=10, wrap=True, padding=(0, 1), color=unreal.LinearColor(0.70, 0.76, 0.82, 0.9))
        self._preview_hint = pinfo.text('', size=10, wrap=True, padding=(0, 1), color=unreal.LinearColor(0.60, 0.78, 0.96, 0.95))

        # Primary apply button
        self._apply_btn = right.button(
            i18n('装备到右手', 'Equip to Right Hand'),
            on_clicked=self.equip_current, size=12, padding=(4, 4), text_scaling=True,
        )
        self._apply_label = self._apply_btn.first

        # Grip & bone override row + Pose PropertyGroup
        right.text(i18n('握姿微调', 'Grip Tuning'), size=11, padding=(2, 6, 2, 2))
        grow = right.row(padding=(0, 2), align=(0, 2))
        grow.text(i18n('握姿', 'Grip'), size=10, padding=(2, 0, 6, 0), align=(1, 2))
        self._grip_combo = grow.combo(
            GRIP_OPTIONS,
            selected=self.grip_preset,
            on_selection_changed=self._on_grip_changed,
            fill=1,
        )
        brow = right.row(padding=(0, 2), align=(0, 2))
        brow.text(i18n('挂点骨骼', 'Anchor Bone'), size=10, padding=(2, 0, 6, 0), align=(1, 2))
        self._bone_combo = brow.combo(
            {AUTO_BONE_KEY: i18n('自动 (手部)', 'Auto (Hand)')},
            selected=AUTO_BONE_KEY,
            on_selection_changed=self._on_bone_changed,
            fill=1,
        )

        right.prop(
            self.pose_options,
            on_property_changed=self._on_pose_changed,
            pass_rootname=True,
            fill=1,
        )

        # Bottom action buttons
        arow = right.row(padding=(0, 4))
        self._swap_btn = arow.button(
            i18n('左右互换', 'Swap Hands'),
            on_clicked=self.swap_hands, size=11, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._remove_btn = arow.button(
            i18n('卸下右手', 'Unequip Hand'),
            on_clicked=self.unequip_active_hand, size=11, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._remove_label = self._remove_btn.first
        self._reset_btn = arow.button(
            i18n('重置握姿', 'Reset Grip'),
            on_clicked=self.reset_pose, size=11, padding=(3, 2), fill=1, text_scaling=True,
        )

        self._msg_text = right.text('', size=10, wrap=True, padding=(2, 3), color=unreal.LinearColor(0.60, 0.82, 0.98, 0.95))

        self._reload_pack_catalog()
        self.set_source(0)

    def _reload_pack_catalog(self) -> None:
        all_entries = inventory.search_items('', search_all=True)
        self._pack_total = len(all_entries)
        self._pack_by_id = {e.id: e for e in all_entries}
        if self.selected_pack_id not in self._pack_by_id and all_entries:
            self.selected_pack_id = (
                'minecraft:iron_sword' if 'minecraft:iron_sword' in self._pack_by_id else all_entries[0].id
            )
        self._apply_search_filter()

    def _apply_search_filter(self) -> None:
        entries = inventory.search_items(self.search_query, search_all=True)
        self._pack_entries = entries
        if mineprep.is_valid(self._count_text):
            self._count_text.target.set_text(f'{len(entries)} / {self._pack_total}')

        if mineprep.is_valid(self._pack_combo):
            if entries:
                counts = Counter(e.name for e in entries)
                options = {}
                for e in entries:
                    txt = inventory.get_text('Items', e.id)
                    if counts[e.name] > 1:
                        txt = unreal.Text('{name} [{id}]').format(name=txt, id=e.stem)
                    options[e.id] = txt
                query = self.search_query.strip().lower()
                exact = next((e.id for e in entries if query in (e.id, e.stem)), None)
                self._pack_combo.set_options(options, exact or self.selected_pack_id, notify=False)
                self.selected_pack_id = self._pack_combo.get_selected()
            else:
                self.selected_pack_id = ''
                self._pack_combo.set_options(
                    {EMPTY_OPTION_KEY: i18n('没有匹配的物品', 'No matching items')}, notify=False,
                )
            self._pack_combo.set_is_enabled(bool(entries))

        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def _rebuild_quick_grid(self) -> None:
        if not mineprep.is_valid(self._quick_box):
            return
        self._quick_box.clear_children()
        self._quick_btns = {}
        if mineprep.is_valid(self._common_btn):
            self._common_btn.set_render_opacity(0.55 if self.quick_recent else 1.0)
        if mineprep.is_valid(self._recent_btn):
            self._recent_btn.set_render_opacity(1.0 if self.quick_recent else 0.55)
        if self.source_mode != 0:
            return

        ids = self._recent_ids if self.quick_recent else list(iops.COMMON_ITEM_IDS)
        valid_ids = [item_id for item_id in ids if item_id in self._pack_by_id]
        if not valid_ids:
            self._quick_box.text(
                i18n('还没有装备记录', 'No recent items yet') if self.quick_recent else i18n('当前资源包未找到常用物品', 'No common items found in current pack'),
                size=10, padding=6, color=unreal.LinearColor(0.65, 0.70, 0.76, 0.9),
            )
            return

        wrap = self._quick_box.wrapbox(inner_padding=5, padding=2)
        for item_id in valid_ids:
            cell = wrap.sizebox(94, 88, padding=0)
            btn = cell.button(on_clicked=partial(self._pick_quick_item, item_id), padding=0, align=(0, 0), clip=True)
            col = btn.col(padding=3, align=(0, 0))
            png = iops.resolve_pack_item_png(item_id)
            tex = self._load_texture(png)
            if tex is not None:
                img = col.image(size=48, color=unreal.LinearColor(1.0, 1.0, 1.0, 0.0), padding=1, align=(2, 2))
                self._apply_icon(img, tex, 48)
            col.text(inventory.get_text('Items', item_id), size=9, wrap=True, align=(2, 1), padding=(0, 1))
            btn.set_tool_tip_text(item_id)
            self._quick_btns[item_id] = btn
        self._highlight_quick()

    def _highlight_quick(self) -> None:
        for item_id, btn in self._quick_btns.items():
            if mineprep.is_valid(btn):
                active = (self.source_mode == 0 and item_id == self.selected_pack_id)
                btn.target.set_background_color(
                    unreal.LinearColor(0.28, 0.62, 1.0, 1.0) if active else unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
                )

    def _pick_quick_item(self, item_id: str) -> None:
        self.selected_pack_id = item_id
        if self.search_query and mineprep.is_valid(self._search_box):
            self.search_query = ''
            self._syncing = True
            try:
                self._search_box.target.set_text('')
            finally:
                self._syncing = False
            self._apply_search_filter()
            return
        if mineprep.is_valid(self._pack_combo):
            self._pack_combo.select(item_id, notify=False)
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def set_source(self, mode: int) -> None:
        self.source_mode = int(mode)
        if mineprep.is_valid(self._source_switcher):
            self._source_switcher.set_active_widget_index(self.source_mode)
        for idx, btn in self._source_btns.items():
            if mineprep.is_valid(btn):
                btn.set_render_opacity(1.0 if idx == self.source_mode else 0.55)
        if self.source_mode != 0:
            self.clear_preview_cache()
        self._rebuild_quick_grid()
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def set_quick_mode(self, recent: bool) -> None:
        self.quick_recent = bool(recent)
        if self.quick_recent:
            self._recent_ids = iops.load_recent_items()
        self._rebuild_quick_grid()

    def set_hand(self, slot: str) -> None:
        self.active_hand = iops.normalize_hand_slot(slot)
        actor = self._current_actor()
        state = iops.read_hand_slot_state(actor, self.active_hand) if actor else None
        if state and state.mesh:
            if state.source.startswith('pack:') and state.item_id in self._pack_by_id:
                if self.source_mode != 0:
                    self.set_source(0)
                self._pick_quick_item(state.item_id)
            else:
                # 本地图片可能已移动，直接显示已装备的网格。
                self._syncing = True
                try:
                    self.asset_options.Asset = state.mesh
                finally:
                    self._syncing = False
                self.set_source(2)
        self._sync_pose_from_actor()
        self._refresh_ui()

    def _on_search_changed(self, text) -> None:
        if self._syncing:
            return
        self.search_query = str(text or '').replace('\r', ' ').replace('\n', ' ')
        self._apply_search_filter()

    def _on_pack_combo_changed(self, key: str, _reason=None) -> None:
        if self._syncing:
            return
        key = str(key or '')
        if key == EMPTY_OPTION_KEY:
            return
        self.selected_pack_id = key
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def _on_local_changed(self, _prop_name=None) -> None:
        if self._syncing:
            return
        self._last_local_mesh = None
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def _on_asset_changed(self, _prop_name=None) -> None:
        if self._syncing:
            return
        asset = getattr(self.asset_options, 'Asset', None)
        if asset is not None and not isinstance(asset, (unreal.StaticMesh, unreal.SkeletalMesh)):
            self._syncing = True
            try:
                self.asset_options.Asset = None
            finally:
                self._syncing = False
            self._set_message(i18n('仅支持 StaticMesh 或 SkeletalMesh 资产', 'Only StaticMesh or SkeletalMesh assets are supported'))
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def pick_content_browser_asset(self) -> None:
        selected = list(unreal.EditorUtilityLibrary.get_selected_assets() or ())
        hit = next((a for a in selected if isinstance(a, (unreal.StaticMesh, unreal.SkeletalMesh))), None)
        if hit is None:
            self._set_message(i18n('内容浏览器中未选中 StaticMesh 或 SkeletalMesh', 'Select a StaticMesh or SkeletalMesh in Content Browser'))
            return
        self._syncing = True
        try:
            self.asset_options.Asset = hit
        finally:
            self._syncing = False
        self._set_message(i18n('已载入资产：{name}', 'Loaded asset: {name}').format(name=hit.get_name()))
        self._reset_pose_defaults_for_selection()
        self._refresh_ui()

    def _selected_item_descriptor(self):
        """返回 `(valid, item_id, title_text, subtitle, hint_text, preview_png_path, is_ue_asset)`。"""
        if self.source_mode == 0:
            if not self.selected_pack_id or self.selected_pack_id not in self._pack_by_id:
                return (False, '', i18n('请选择物品', 'Select an item'), '', '', None, False)
            title = inventory.get_text('Items', self.selected_pack_id)
            exists = iops.pack_mesh_exists(self.selected_pack_id)
            hint = i18n('复用已有网格', 'Reuses existing mesh') if exists else i18n('装备时生成网格', 'Builds mesh on equip')
            png = iops.resolve_pack_item_png(self.selected_pack_id)
            return (True, self.selected_pack_id, title, self.selected_pack_id, hint, png, False)

        if self.source_mode == 1:
            fp = getattr(self.local_options, 'ImageFile', None)
            raw_path = str(getattr(fp, 'file_path', '') or '').strip()
            if not raw_path:
                return (False, '', i18n('请选择本地图片', 'Choose a local image'), '', '', None, False)
            p = Path(raw_path).expanduser()
            if not p.is_file():
                return (False, '', p.name, str(p), i18n('文件不存在', 'File not found'), None, False)
            return (True, p.stem, p.name, str(p), i18n('装备时按图片轮廓建模', 'Extrudes mesh from image on equip'), p, False)

        asset = getattr(self.asset_options, 'Asset', None)
        if not isinstance(asset, (unreal.StaticMesh, unreal.SkeletalMesh)):
            return (False, '', i18n('请选择 UE 网格资产', 'Choose a UE mesh asset'), '', '', None, True)
        kind = 'SkeletalMesh' if isinstance(asset, unreal.SkeletalMesh) else 'StaticMesh'
        return (
            True,
            asset.get_name(),
            asset.get_name(),
            asset.get_path_name(),
            i18n('直接使用已有 {kind}', 'Uses existing {kind} directly').format(kind=kind),
            None,
            True,
        )

    def _reset_pose_defaults_for_selection(self) -> None:
        self._editing_worn = False
        valid, item_id, _t, _sub, _h, _png, is_ue = self._selected_item_descriptor()
        self.grip_preset = iops.classify_grip_preset(item_id, is_ue_asset=is_ue) if valid else 'generic'
        self._syncing = True
        try:
            self.pose_options.Offset = unreal.Vector(0.0, 0.0, 0.0)
            self.pose_options.Rotation = unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0)
            self.pose_options.Scale = 1.0
            if mineprep.is_valid(self._grip_combo):
                self._grip_combo.select(self.grip_preset, notify=False)
        finally:
            self._syncing = False

    def _sync_pose_from_actor(self) -> None:
        actor = self._current_actor()
        state = iops.read_hand_slot_state(actor, self.active_hand) if actor else None
        self.bone_override = state.anchor_bone if state and state.is_custom_bone else ''
        if mineprep.is_valid(self._bone_combo):
            if self.bone_override not in (self._bone_choices_sig or ()):
                self.bone_override = ''
            self._bone_combo.select(self.bone_override or AUTO_BONE_KEY, notify=False)
        if not state or not (
            (self.source_mode == 0 and state.source == f'pack:{self.selected_pack_id}')
            or (self.source_mode == 2 and state.mesh == self.asset_options.Asset)
            or (self.source_mode == 1 and state.mesh and self._last_local_mesh == state.mesh.get_path_name())
        ):
            self._reset_pose_defaults_for_selection()
            return
        self._editing_worn = True
        self.grip_preset = state.grip if state.grip in GRIP_OPTIONS else 'custom'
        self._syncing = True
        try:
            self.pose_options.Offset = unreal.Vector(*state.user_offset)
            self.pose_options.Rotation = unreal.Rotator(
                pitch=state.user_rotation[0], yaw=state.user_rotation[1], roll=state.user_rotation[2]
            )
            self.pose_options.Scale = float(state.user_scale)
            if mineprep.is_valid(self._grip_combo):
                self._grip_combo.select(self.grip_preset, notify=False)
        finally:
            self._syncing = False

    def _rebuild_bone_combo(self, actor) -> None:
        if not mineprep.is_valid(self._bone_combo):
            return
        bones = tuple(wops.list_host_bones(actor)) if actor is not None else ()
        if bones == self._bone_choices_sig:
            return
        self._bone_choices_sig = bones
        options = {AUTO_BONE_KEY: i18n('自动 (手部)', 'Auto (Hand)')}
        options.update((b, b) for b in bones)
        if self.bone_override not in options:
            self.bone_override = ''
        self._bone_combo.set_options(options, self.bone_override or AUTO_BONE_KEY, notify=False)

    def _set_message(self, msg) -> None:
        self._status_msg = msg
        if mineprep.is_valid(self._msg_text):
            self._msg_text.target.set_text(msg)

    def refresh(self) -> None:
        if not getattr(self.mod, '_items_active', True) or not mineprep.is_valid(self._target_text):
            return
        actor = self._current_actor()
        self._rebuild_bone_combo(actor)
        self._sync_pose_from_actor()
        self._refresh_ui()

    def _refresh_ui(self) -> None:
        actor = self._current_actor()
        spec = wops.resolve_host_spec(
            actor, self.active_hand, prefer_head_host=False, bone_override=self.bone_override
        ) if actor else None

        # Top target status line
        if mineprep.is_valid(self._target_text):
            if actor is None:
                self._target_text.target.set_text(i18n('未选中 Actor', 'No actor selected'))
            elif spec is None or spec.comp is None:
                self._target_text.target.set_text(i18n('选中的 Actor 中未找到骨骼网格体', 'No skeletal mesh component on the selected actor'))
            elif not spec.valid:
                self._target_text.target.set_text(
                    i18n('{actor} › 未找到可用握点（可在下方选择挂点骨骼）',
                         '{actor} › No hand anchor found (pick Anchor Bone below)').format(actor=actor.get_actor_label())
                )
            elif spec.is_arm_tip:
                self._target_text.target.set_text(
                    i18n('{actor} › {comp} › {bone} · 手臂末端', '{actor} › {comp} › {bone} · Arm Tip').format(
                        actor=actor.get_actor_label(), comp=spec.comp.get_name(), bone=spec.bone,
                    )
                )
            else:
                self._target_text.target.set_text(f'{actor.get_actor_label()} › {spec.comp.get_name()} › {spec.bone}')

        # Left/Right hand status cards
        left_state = iops.read_hand_slot_state(actor, 'hand_l') if actor else None
        right_state = iops.read_hand_slot_state(actor, 'hand_r') if actor else None
        hand_states = {'hand_l': left_state, 'hand_r': right_state}
        for slot in ('hand_l', 'hand_r'):
            st = hand_states[slot]
            btn = self._hand_btns.get(slot)
            lbl = self._hand_labels.get(slot)
            auto_ok = bool(actor and wops.resolve_host_spec(actor, slot, prefer_head_host=False, bone_override=self.bone_override if slot == self.active_hand else '').valid)
            if mineprep.is_valid(lbl):
                if st is not None:
                    # 优先用本地化词典显示资源包物品名
                    if st.source.startswith('pack:') and st.item_id:
                        lbl.target.set_text(inventory.get_text('Items', st.item_id))
                    else:
                        lbl.target.set_text(st.label)
                elif actor is not None and not auto_ok:
                    lbl.target.set_text(i18n('不可用', 'Unavailable'))
                else:
                    lbl.target.set_text(i18n('空', 'Empty'))
            if mineprep.is_valid(btn):
                active = (slot == self.active_hand)
                btn.target.set_background_color(
                    unreal.LinearColor(0.22, 0.50, 0.85, 1.0) if active else unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
                )
                btn.set_render_opacity(1.0 if (active or st is not None or auto_ok) else 0.55)

        # Preview card
        valid_item, _iid, title, sub, hint, png_path, _is_ue = self._selected_item_descriptor()
        tex = self._load_texture(png_path) if png_path else None
        self._apply_icon(self._preview_image, tex, 84)
        if mineprep.is_valid(self._preview_title):
            self._preview_title.target.set_text(title)
        if mineprep.is_valid(self._preview_path):
            self._preview_path.target.set_text(sub)
        if mineprep.is_valid(self._preview_hint):
            self._preview_hint.target.set_text(hint)

        # Action buttons
        cur_state = hand_states[self.active_hand]
        can_apply = bool(actor and spec and spec.valid and valid_item)
        hand_text = i18n('左手', 'Left Hand') if self.active_hand == 'hand_l' else i18n('右手', 'Right Hand')
        if mineprep.is_valid(self._apply_btn):
            self._apply_btn.target.set_is_enabled(can_apply)
        if mineprep.is_valid(self._apply_label):
            if actor is not None and spec is not None and not spec.valid:
                self._apply_label.target.set_text(i18n('该角色不支持手持', 'No hand anchor on actor'))
            elif cur_state is not None:
                self._apply_label.target.set_text(
                    i18n('替换{hand}物品', 'Replace {hand} Item').format(hand=hand_text)
                )
            else:
                self._apply_label.target.set_text(
                    i18n('装备到{hand}', 'Equip to {hand}').format(hand=hand_text)
                )

        if mineprep.is_valid(self._swap_btn):
            self._swap_btn.target.set_is_enabled(bool(actor and (left_state is not None or right_state is not None)))
        if mineprep.is_valid(self._remove_btn):
            self._remove_btn.target.set_is_enabled(bool(actor and cur_state is not None))
        if mineprep.is_valid(self._remove_label):
            self._remove_label.target.set_text(
                i18n('卸下左手', 'Unequip Hand') if self.active_hand == 'hand_l' else i18n('卸下右手', 'Unequip Hand')
            )
        if mineprep.is_valid(self._reset_btn):
            self._reset_btn.target.set_is_enabled(bool(valid_item or cur_state is not None))

        self._highlight_quick()

    def equip_current(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        valid_item, item_id, _title, _sub, _hint, _png, _is_ue = self._selected_item_descriptor()
        if not valid_item:
            return
        try:
            if self.source_mode == 0:
                mesh = iops.import_pack_item_mesh(self.selected_pack_id)
                source_tag = f'pack:{self.selected_pack_id}'
                entry = self._pack_by_id.get(self.selected_pack_id)
                label = entry.name if entry else self.selected_pack_id
            elif self.source_mode == 1:
                raw_path = str(self.local_options.ImageFile.file_path).strip()
                mesh = iops.import_local_image_mesh(raw_path)
                source_tag = f'file:{Path(raw_path).name}'
                label = Path(raw_path).stem
            else:
                mesh = self.asset_options.Asset
                source_tag = f'asset:{mesh.get_path_name()}'
                label = mesh.get_name()

            off = self.pose_options.Offset
            rot = self.pose_options.Rotation
            iops.equip_handheld(
                actor,
                self.active_hand,
                mesh,
                item_id=item_id,
                label=label,
                source_tag=source_tag,
                grip=self.grip_preset,
                offset=(float(off.x), float(off.y), float(off.z)),
                rotation=(float(rot.pitch), float(rot.yaw), float(rot.roll)),
                scale=float(self.pose_options.Scale),
                bone_override=self.bone_override,
            )
            self._editing_worn = True
            if self.source_mode == 1:
                self._last_local_mesh = mesh.get_path_name()
            if self.source_mode == 0:
                label = inventory.get_text('Items', item_id)
                self._recent_ids = iops.record_recent_item(self.selected_pack_id)
                if self.quick_recent:
                    self._rebuild_quick_grid()
            hand_text = i18n('左手', 'Left Hand') if self.active_hand == 'hand_l' else i18n('右手', 'Right Hand')
            self._set_message(i18n('{hand}已装备 {name}', '{hand} equipped {name}').format(hand=hand_text, name=label))
            self._refresh_ui()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
            self._set_message(str(exc))

    def swap_hands(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        try:
            if iops.swap_hands(actor):
                self.active_hand = 'hand_l' if self.active_hand == 'hand_r' else 'hand_r'
                self._set_message(i18n('已互换左右手物品', 'Swapped left and right hand items'))
                self.refresh()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
            self._set_message(str(exc))

    def unequip_active_hand(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        try:
            if wops.unequip_slot(actor, self.active_hand):
                hand_text = i18n('左手', 'Left Hand') if self.active_hand == 'hand_l' else i18n('右手', 'Right Hand')
                self._set_message(i18n('已卸下{hand}物品', 'Unequipped {hand} item').format(hand=hand_text))
                self.refresh()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
            self._set_message(str(exc))

    def reset_pose(self) -> None:
        actor = self._current_actor()
        state = iops.read_hand_slot_state(actor, self.active_hand) if actor is not None and self._editing_worn else None
        if state is not None:
            default_grip = iops.classify_grip_preset(
                state.item_id, is_ue_asset=state.source.startswith('asset:')
            )
            self.grip_preset = default_grip
            self._syncing = True
            try:
                self.pose_options.Offset = unreal.Vector(0.0, 0.0, 0.0)
                self.pose_options.Rotation = unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0)
                self.pose_options.Scale = 1.0
                if mineprep.is_valid(self._grip_combo):
                    self._grip_combo.select(self.grip_preset, notify=False)
            finally:
                self._syncing = False
            try:
                iops.update_handheld_pose(
                    actor,
                    self.active_hand,
                    grip=self.grip_preset,
                    offset=(0.0, 0.0, 0.0),
                    rotation=(0.0, 0.0, 0.0),
                    scale=1.0,
                )
            except Exception as exc:
                mineprep.warn('皮肤&装扮编辑器', exc)
                self._set_message(str(exc))
                return
        else:
            self._reset_pose_defaults_for_selection()
        self._set_message(i18n('已重置握姿', 'Grip pose reset'))
        self._refresh_ui()

    def _on_grip_changed(self, key: str, _reason=None) -> None:
        if self._syncing or not key:
            return
        self.grip_preset = str(key)
        actor = self._current_actor()
        if self._editing_worn and actor is not None and iops.read_hand_slot_state(actor, self.active_hand) is not None:
            try:
                off = self.pose_options.Offset
                rot = self.pose_options.Rotation
                iops.update_handheld_pose(
                    actor,
                    self.active_hand,
                    grip=self.grip_preset,
                    offset=(float(off.x), float(off.y), float(off.z)),
                    rotation=(float(rot.pitch), float(rot.yaw), float(rot.roll)),
                    scale=float(self.pose_options.Scale),
                )
            except Exception as exc:
                mineprep.warn('皮肤&装扮编辑器', exc)

    def _on_bone_changed(self, key: str, _reason=None) -> None:
        if self._syncing:
            return
        self.bone_override = '' if (not key or key == AUTO_BONE_KEY) else str(key)
        actor = self._current_actor()
        if self._editing_worn and actor is not None and iops.read_hand_slot_state(actor, self.active_hand) is not None:
            try:
                iops.update_handheld_pose(actor, self.active_hand, bone_override=self.bone_override)
            except Exception as exc:
                mineprep.warn('皮肤&装扮编辑器', exc)
                self._set_message(str(exc))
                self._sync_pose_from_actor()
        self._refresh_ui()

    def _on_pose_changed(self, prop_name) -> None:
        if self._syncing:
            return
        if str(prop_name) not in ('Offset', 'Rotation', 'Scale'):
            return
        actor = self._current_actor()
        if not self._editing_worn or actor is None or iops.read_hand_slot_state(actor, self.active_hand) is None:
            return
        off = self.pose_options.Offset
        rot = self.pose_options.Rotation
        try:
            iops.update_handheld_pose(
                actor,
                self.active_hand,
                offset=(float(off.x), float(off.y), float(off.z)),
                rotation=(float(rot.pitch), float(rot.yaw), float(rot.roll)),
                scale=float(self.pose_options.Scale),
            )
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
