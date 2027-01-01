"""皮肤&装扮编辑器第 3 页「装扮」面板。"""
from __future__ import annotations

from functools import partial
from pathlib import Path

import unreal
import mineprep
from mineprep import i18n
from . import ops as skin_ops, skin_shave, wardrobe_catalog as wcat, wardrobe_ops as wops, wardrobe_physics as wphys

SLOT_FILTERS = ('all', 'hair', 'hat', 'face_acc', 'back', 'body')
PHYSICS_CHOICES = (
    ('static', i18n('静态', 'Static')),
    ('dynamics', i18n('轻量飘动', 'Dynamics')),
    ('collision', i18n('物理碰撞', 'Collision')),
)


def _lang_code() -> str:
    try:
        cur = str(unreal.InternationalizationLibrary.get_current_language() or '').lower()
        return 'en' if cur.startswith('en') else 'zh'
    except Exception:
        return 'zh'


class WardrobeTab:
    """管理「装扮」页签状态、资产列表和右侧穿戴槽位微调。"""

    def __init__(self, mod, options):
        self.mod = mod
        self.options = options
        self.slot_filter = 'all'
        self.use_lite = False
        self.material_mode = 'sync_body'
        self.physics_mode = None
        self.catalog = wcat.load_catalog(extra_dirs=self._extra_dirs())
        self.selected_id = self.catalog[0].id if self.catalog else ''
        self._syncing = False
        self._actor = None
        self._status = None
        self._worn_text = None
        self._list_box = None
        self._filter_btns = {}
        self._item_btns = {}
        self._thumb_cache = {}
        self._detail_thumb_box = None
        self._detail_image = None
        self._detail_title = None
        self._lite_cb = None
        self._detail_meta = None
        self._detail_stats = None
        self._physics_btns = {}
        self._equip_btn = None
        self._unequip_btn = None
        self._sample_btn = None
        self._sync_mat_btn = None
        self._shave_btn = None
        self._restore_skin_btn = None
        self._keep_front_cb = None
        self._keep_front_outer = False
        self._transform_prop = None

    def _extra_dirs(self) -> tuple[str, ...]:
        custom = str(getattr(self.options, 'CustomDir', '') or '').strip()
        return (custom,) if custom else ()

    def _load_thumb_texture(self, thumb_path: str):
        if not thumb_path:
            return None
        p = Path(thumb_path)
        try:
            st = p.stat()
        except OSError:
            return None
        sig = (int(st.st_mtime_ns), int(st.st_size))
        cached = self._thumb_cache.get(thumb_path)
        if cached is not None and cached[0] == sig and mineprep.is_valid(cached[1]):
            return cached[1]
        try:
            raw = wcat.load_thumbnail_buffer(p)
            tex = unreal.RenderingLibrary.import_buffer_as_texture2d(mineprep.world(), raw)
            if tex is None:
                return None
            # Pixel-sharp nearest sampling matching VanillaMobLoader style
            tex.set_editor_property('filter', unreal.TextureFilter.TF_NEAREST)
            self._thumb_cache[thumb_path] = (sig, tex)
            return tex
        except Exception:
            return None

    @staticmethod
    def _apply_thumb_image(image_node, tex, size: int) -> bool:
        if not mineprep.is_valid(image_node):
            return False
        if tex is None:
            image_node.set_brush_resource_object(None)
            image_node.set_color_and_opacity(unreal.LinearColor(1.0, 1.0, 1.0, 0.0))
            return False
        image_node.set_brush_resource_object(tex)
        image_node.set_color_and_opacity(unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
        width = max(1, int(tex.blueprint_get_size_x()))
        height = max(1, int(tex.blueprint_get_size_y()))
        scale = float(size) / float(max(width, height))
        image_node.set_desired_size_override(unreal.Vector2D(width * scale, height * scale))
        image_node.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
        return True

    def build(self, layout: mineprep.Layout) -> None:
        top = layout.row(padding=(4, 3), align=(0, 2))
        self._status = top.text(i18n('未选中 Actor', 'No actor selected'), size=11, fill=1, clip=True)
        top.button(
            i18n('刷新装扮库', 'Refresh'),
            on_clicked=self.reload_catalog,
            size=11, padding=(4, 1), align=3,
        )

        # Slot filter row
        frow = layout.row(padding=(4, 2), align=(1, 2))
        self._filter_btns = {}
        for key in SLOT_FILTERS:
            zh, en = wcat.SLOT_LABELS[key]
            btn = frow.button(
                i18n(zh, en),
                on_clicked=partial(self.set_filter, key),
                size=11, padding=(3, 1),
            )
            self._filter_btns[key] = btn

        split = layout.splitter(ratio=0.45, fill=1)
        left = split.first.col(align=(0, 0), fill=1, padding=4)
        right = split.second.col(align=(0, 0), fill=1, padding=4)

        left.text(i18n('装扮预设', 'Wardrobe Presets'), size=11, padding=(2, 2))
        self._list_box = left.scrollbox(fill=1, padding=2)

        # Right column: compact horizontal header (96x96 pixel-sharp thumbnail + technical specs)
        head_row = right.row(padding=(0, 2), align=(0, 2))
        self._detail_thumb_box = head_row.sizebox(96, 96, padding=(0, 0, 8, 0), align=(1, 2))
        self._detail_image = self._detail_thumb_box.image(
            size=96,
            color=unreal.LinearColor(1.0, 1.0, 1.0, 0.0),
            padding=0,
            align=(2, 2),
        )
        self._detail_image.hide(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)

        info_col = head_row.col(fill=1, align=(0, 2), padding=0)
        title_row = info_col.row(padding=(0, 1), align=(0, 2))
        self._detail_title = title_row.text('', size=13, fill=1, padding=(0, 0))
        self._lite_cb = title_row.checkbox(
            i18n('精简版', 'Lite'),
            size=11,
            on_check_state_changed=self._on_lite_toggled,
            align=(3, 2),
            padding=(6, 0, 2, 0),
        )
        self._detail_meta = info_col.text('', size=10, wrap=True, padding=(0, 1))
        self._detail_stats = info_col.text('', size=10, wrap=True, padding=(0, 1))
        self._worn_text = info_col.text('', size=10, wrap=True, padding=(0, 2))

        act_row = right.row(padding=(0, 3))
        self._equip_btn = act_row.button(
            i18n('穿戴 / 替换', 'Equip / Swap'),
            on_clicked=self.equip_selected,
            size=12, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._unequip_btn = act_row.button(
            i18n('卸下当前槽位', 'Unequip Slot'),
            on_clicked=self.unequip_selected_slot,
            size=12, padding=(3, 2), fill=1, text_scaling=True,
        )

        # Physics mode switcher
        right.text(i18n('物理模式', 'Physics Mode'), size=11, padding=(2, 4, 2, 1))
        prow = right.row(padding=(0, 2))
        self._physics_btns = {}
        for mode_key, label in PHYSICS_CHOICES:
            b = prow.button(
                label,
                on_clicked=partial(self.set_physics_mode, mode_key),
                size=11, padding=(3, 2), fill=1, text_scaling=True,
            )
            self._physics_btns[mode_key] = b

        # Material mode switcher (Sync Body Material on left as default; dimmed when inactive like Physics Mode)
        crow = right.row(padding=(0, 3))
        self._sync_mat_btn = crow.button(
            i18n('同步身体材质', 'Sync Body Material'),
            on_clicked=self.sync_body_mat,
            size=11, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._sample_btn = crow.button(
            i18n('吸取头顶发色', 'Sample Head Hair Color'),
            on_clicked=self.sample_hair_color,
            size=11, padding=(3, 2), fill=1, text_scaling=True,
        )

        self._transform_prop = right.prop(
            self.options,
            on_property_changed=self._on_option_changed,
            pass_rootname=True,
            fill=1,
        )

        srow = right.row(padding=(0, 4), align=(0, 2))
        self._shave_btn = srow.button(
            i18n('剔除头部外层皮肤', 'Clear Outer Head'),
            tooltip=i18n('仅支持标准玩家皮肤和内置独立头部，保留原贴图。', 'For standard player skins and built-in heads. Keeps the original texture.'),
            on_clicked=self.shave_outer_head,
            size=11, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._restore_skin_btn = srow.button(
            i18n('恢复原皮肤', 'Restore Skin'),
            on_clicked=self.restore_outer_head,
            size=11, padding=(3, 2), fill=1, text_scaling=True,
        )
        self._keep_front_cb = srow.checkbox(
            i18n('保留正面', 'Keep Front'),
            size=10,
            on_check_state_changed=self._on_keep_front_toggled,
            align=(3, 2),
            padding=(4, 0, 2, 0),
        )

        self._rebuild_list()
        self.refresh()

    def set_filter(self, slot_key: str) -> None:
        self.slot_filter = slot_key
        self._rebuild_list()
        self.refresh()

    def reload_catalog(self) -> None:
        self.catalog = wcat.load_catalog(extra_dirs=self._extra_dirs())
        self._rebuild_list()
        self.refresh()

    def _filtered_entries(self):
        return [e for e in self.catalog if wcat.slot_matches_filter(e.slot, self.slot_filter)]

    def _rebuild_list(self) -> None:
        entries = self._filtered_entries()
        if not any(e.id == self.selected_id for e in entries):
            self.selected_id = entries[0].id if entries else ''
        if not mineprep.is_valid(self._list_box):
            return
        self._list_box.clear_children()
        self._item_btns = {}
        lang = _lang_code()
        wrap = self._list_box.wrapbox(inner_padding=6, padding=2)
        for entry in entries:
            cell = wrap.sizebox(106, 134, padding=0)
            btn = cell.button(
                on_clicked=partial(self.select_item, entry.id),
                padding=0,
                align=(0, 0),
                clip=True,
            )
            content = btn.col(padding=4, align=(0, 0))
            tex = self._load_thumb_texture(entry.thumbnail_path)
            if tex is not None:
                img = content.image(
                    size=80,
                    color=unreal.LinearColor(1.0, 1.0, 1.0, 0.0),
                    padding=1,
                    align=(2, 2),
                )
                self._apply_thumb_image(img, tex, 80)
            title_box = content.scalebox(
                align=(0, 2),
                padding=(0, 1),
                props={
                    'stretch': unreal.Stretch.SCALE_TO_FIT,
                    'stretch_direction': unreal.StretchDirection.DOWN_ONLY,
                },
            )
            title_box.text(
                entry.display_name(lang),
                size=10,
                align=(2, 2),
                padding=0,
            )
            if entry.has_lite():
                content.text(
                    i18n('含精简版', '+Lite'),
                    size=9,
                    color=unreal.LinearColor(0.68, 0.74, 0.82, 0.85),
                    align=(2, 1),
                    padding=(0, 0),
                )
            meta1, meta2 = wcat.format_entry_meta_lines(entry, lang)
            tip_lines = [entry.display_name(lang), meta1] + ([meta2] if meta2 else [])
            if entry.has_lite():
                tip_lines.append(str(i18n('含精简版骨架变体', 'Includes Lite rig variant')))
            btn.set_tool_tip_text('\n'.join(tip_lines))
            self._item_btns[entry.id] = btn
        for k, btn in self._filter_btns.items():
            if mineprep.is_valid(btn):
                btn.set_render_opacity(1.0 if k == self.slot_filter else 0.55)
        self._highlight_items()

    def _highlight_items(self) -> None:
        for item_id, btn in self._item_btns.items():
            if mineprep.is_valid(btn):
                active = (item_id == self.selected_id)
                btn.target.set_background_color(
                    unreal.LinearColor(0.28, 0.62, 1.0, 1.0) if active else unreal.LinearColor(1.0, 1.0, 1.0, 1.0)
                )

    def select_item(self, item_id: str) -> None:
        self.selected_id = item_id
        actor = self._current_actor()
        self._sync_worn_variant(actor, self._current_entry())
        self._highlight_items()
        if bool(getattr(self.options, 'AutoEquip', True)):
            actor = self._current_actor()
            entry = self._active_entry()
            if actor is not None and entry is not None and wops.resolve_host_spec(actor, entry.anchor).valid:
                comp = wops.list_wardrobe_components(actor).get(entry.slot)
                if (
                    comp is None
                    or wops.component_item_id(comp) != entry.id
                    or not wops.is_component_attached_validly(actor, comp)
                ):
                    self.equip_selected()
                    return
        self._refresh_selection_ui()

    def _current_entry(self):
        base, _ = wcat.find_base_and_lite(self.selected_id, self.catalog)
        return base

    def _active_entry(self, base_entry=None):
        entry = base_entry if base_entry is not None else self._current_entry()
        return entry.resolve_variant(self.use_lite) if entry is not None else None

    def _current_actor(self):
        actors = skin_ops.selected_actors()
        if not actors:
            return None
        idx = skin_ops._spin_index(self.mod)
        if 1 <= idx <= len(actors):
            return actors[idx - 1]
        return actors[0]

    def _worn_entry(self, comp):
        """按当前组件标签上的实际装扮 ID 解析条目，避免与列表浏览项混淆。"""
        if comp is None:
            return None
        worn_id = wops.component_item_id(comp)
        if not worn_id:
            return None
        return wcat.find_entry(worn_id, self.catalog)

    def _active_slot_comp(self, actor=None, entry=None):
        actor = actor if actor is not None else self._current_actor()
        entry = entry if entry is not None else self._current_entry()
        if actor is None or entry is None:
            return None
        return wops.list_wardrobe_components(actor).get(entry.slot)

    def _sync_worn_variant(self, actor, base_entry) -> None:
        """同款详情以当前角色实际穿戴的变体和模式为准。"""
        comp = self._active_slot_comp(actor, base_entry)
        if comp is None or base_entry is None:
            return
        worn_base, is_lite = wcat.find_base_and_lite(wops.component_item_id(comp), self.catalog)
        if worn_base is not None and worn_base.id == base_entry.id:
            self.use_lite = is_lite
            self.material_mode = wops.component_material_mode(comp) or self.material_mode
            self.physics_mode = wops.component_physics_mode(comp)

    def refresh(self) -> None:
        if not mineprep.is_valid(self._status):
            return
        actor = self._current_actor()
        self._actor = actor
        entry = self._current_entry()

        if actor is None:
            self._status.target.set_text(i18n('未选中 Actor', 'No actor selected'))
        elif entry is None:
            self._status.target.set_text(actor.get_actor_label())
        else:
            anchor = entry.anchor if entry else 'head'
            spec = wops.resolve_host_spec(actor, anchor)
            if spec.comp is None:
                self._status.target.set_text(i18n('选中的 Actor 中未找到骨骼网格体', 'No skeletal mesh component on the selected actor'))
            elif not spec.valid:
                self._status.target.set_text(f'{actor.get_actor_label()} › {spec.comp.get_name()} › (缺少 {anchor} 骨)')
            elif spec.host_mode == 'Head':
                self._status.target.set_text(f'{actor.get_actor_label()} › {spec.comp.get_name()}')
            else:
                self._status.target.set_text(f'{actor.get_actor_label()} › {spec.comp.get_name()} › {spec.bone}')

        self._refresh_selection_ui()

    def _refresh_selection_ui(self) -> None:
        base_entry = self._current_entry()
        actor = self._current_actor()
        self._sync_worn_variant(actor, base_entry)
        entry = self._active_entry(base_entry)
        lang = _lang_code()

        tex = self._load_thumb_texture(base_entry.thumbnail_path) if base_entry else None
        has_thumb = self._apply_thumb_image(self._detail_image, tex, 96)
        if mineprep.is_valid(self._detail_thumb_box):
            self._detail_thumb_box.hide(not has_thumb)

        if mineprep.is_valid(self._detail_title):
            self._detail_title.target.set_text(base_entry.display_name(lang) if base_entry else '')
        has_lite = bool(base_entry and base_entry.has_lite())
        if mineprep.is_valid(self._lite_cb):
            self._lite_cb.hide(not has_lite)

        meta1, meta2 = wcat.format_entry_meta_lines(entry, lang)
        if mineprep.is_valid(self._detail_meta):
            self._detail_meta.target.set_text(meta1)
            self._detail_meta.hide(not bool(meta1))
        if mineprep.is_valid(self._detail_stats):
            self._detail_stats.target.set_text(meta2)
            self._detail_stats.hide(not bool(meta2))

        worn = wops.list_wardrobe_components(actor, include_hands=False) if actor else {}
        if mineprep.is_valid(self._worn_text):
            if worn:
                parts = [f'{s}: {wops.component_item_id(c) or c.get_name()} ({wops.component_physics_mode(c)})'
                         for s, c in worn.items()]
                prefix = str(i18n('已穿戴：', 'Equipped: '))
                self._worn_text.target.set_text(prefix + ' | '.join(parts))
            else:
                self._worn_text.target.set_text(i18n('当前角色尚未穿戴装扮', 'No wardrobe items equipped'))

        comp = worn.get(entry.slot) if entry else None
        worn_entry = self._worn_entry(comp)
        can_equip = bool(actor and entry and wops.resolve_host_spec(actor, entry.anchor).valid)
        if mineprep.is_valid(self._equip_btn):
            self._equip_btn.target.set_is_enabled(can_equip)
        if mineprep.is_valid(self._unequip_btn):
            self._unequip_btn.target.set_is_enabled(comp is not None)
        target_entry = worn_entry if comp is not None else entry
        sync_avail = bool(actor and target_entry and target_entry.allow_sync_body_material)
        if comp is not None:
            tint_ok = True if worn_entry is None else bool(worn_entry.tintable)
        else:
            tint_ok = bool(entry and entry.tintable)
        sample_avail = bool(actor and tint_ok)

        active_mat_mode = (
            (wops.component_material_mode(comp) or self.material_mode)
            if comp is not None
            else self.material_mode
        )
        if active_mat_mode == 'sync_body' and not sync_avail and sample_avail:
            active_mat_mode = 'sample_tint'

        if mineprep.is_valid(self._sync_mat_btn):
            self._sync_mat_btn.target.set_is_enabled(sync_avail)
            self._sync_mat_btn.set_render_opacity(
                1.0 if (sync_avail and active_mat_mode == 'sync_body') else (0.55 if sync_avail else 0.25)
            )
        if mineprep.is_valid(self._sample_btn):
            self._sample_btn.target.set_is_enabled(sample_avail)
            self._sample_btn.set_render_opacity(
                1.0 if (sample_avail and active_mat_mode == 'sample_tint') else (0.55 if sample_avail else 0.25)
            )

        supported = set(wphys.supported_physics_modes(comp, worn_entry)) if comp is not None else set()
        active_mode = (
            wops.component_physics_mode(comp)
            if comp is not None
            else (entry.default_physics if entry else 'static')
        )
        for mkey, btn in self._physics_btns.items():
            if mineprep.is_valid(btn):
                avail = (comp is not None) and (mkey in supported)
                btn.set_render_opacity(1.0 if (avail and mkey == active_mode) else (0.55 if avail else 0.25))
                btn.target.set_is_enabled(avail)

        shave_st = skin_shave.read_shave_state(actor)
        if shave_st.is_shaved:
            self._keep_front_outer = shave_st.keep_front
        if mineprep.is_valid(self._shave_btn):
            self._shave_btn.target.set_is_enabled(shave_st.can_shave)
            self._shave_btn.set_render_opacity(
                1.0 if shave_st.is_shaved else (0.72 if shave_st.can_shave else 0.25)
            )
        if mineprep.is_valid(self._restore_skin_btn):
            self._restore_skin_btn.target.set_is_enabled(shave_st.is_shaved)
            self._restore_skin_btn.set_render_opacity(1.0 if shave_st.is_shaved else 0.35)

        # Sync live transform, tint color & Lite checkbox into UI without triggering feedback writeback.
        self._syncing = True
        try:
            if mineprep.is_valid(self._lite_cb):
                self._lite_cb.target.set_is_checked(bool(self.use_lite))
            if mineprep.is_valid(self._keep_front_cb):
                self._keep_front_cb.target.set_is_enabled(shave_st.can_shave)
                self._keep_front_cb.target.set_is_checked(bool(self._keep_front_outer))
            if comp is not None:
                loc = wops.get_component_offset(comp)
                rot = comp.get_editor_property('relative_rotation')
                scl = comp.get_editor_property('relative_scale3d')
                self.options.Offset = unreal.Vector(loc.x, loc.y, loc.z)
                self.options.Rotation = unreal.Rotator(pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll)
                self.options.Scale = float(scl.x)
                tint = wops.get_component_tint(comp)
                if tint is not None:
                    self.options.HairColor = unreal.LinearColor(tint.r, tint.g, tint.b, 1.0)
        finally:
            self._syncing = False

    def _hot_swap_component(self, actor, comp, target_entry, *, physics_mode: str, material_mode: str) -> None:
        """原位热替换同一发型的完整版/精简版骨架，保留当前位移、旋转、缩放与材质/发色设置。"""
        loc = wops.get_component_offset(comp)
        rot = comp.get_editor_property('relative_rotation')
        scl = comp.get_editor_property('relative_scale3d')
        keep_tint = wops.get_component_tint(comp) if material_mode == 'sample_tint' else None
        wops.equip_item(
            actor,
            target_entry,
            physics_mode=physics_mode,
            color=keep_tint,
            offset=(loc.x, loc.y, loc.z),
            rotation=(rot.pitch, rot.yaw, rot.roll),
            scale=float(scl.x),
            sync_body=(material_mode == 'sync_body'),
            aux_collision=bool(self.options.AuxCollision),
        )

    def _on_lite_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self.use_lite = bool(checked)
        actor = self._current_actor()
        base_entry = self._current_entry()
        if actor is not None and base_entry is not None and base_entry.has_lite():
            comp = self._active_slot_comp(actor, base_entry)
            if comp is not None:
                worn_base, _ = wcat.find_base_and_lite(wops.component_item_id(comp), self.catalog)
                if worn_base is not None and worn_base.id == base_entry.id:
                    target = base_entry.resolve_variant(self.use_lite)
                    if wops.component_item_id(comp) != target.id:
                        try:
                            cur_phys = wops.component_physics_mode(comp)
                            cur_mat = wops.component_material_mode(comp) or self.material_mode
                            self._hot_swap_component(
                                actor, comp, target, physics_mode=cur_phys, material_mode=cur_mat
                            )
                        except Exception as exc:
                            mineprep.warn('皮肤&装扮编辑器', exc)
        self.refresh()

    def equip_selected(self) -> None:
        actor = self._current_actor()
        entry = self._active_entry()
        if actor is None or entry is None:
            return
        try:
            existing_comp = wops.list_wardrobe_components(actor).get(entry.slot)
            desired_physics = self.physics_mode
            if desired_physics is None and existing_comp is not None:
                desired_physics = wops.component_physics_mode(existing_comp)
            wops.equip_item(
                actor,
                entry,
                physics_mode=desired_physics,
                sync_body=(self.material_mode == 'sync_body'),
                aux_collision=bool(self.options.AuxCollision),
            )
            self.refresh()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)

    def unequip_selected_slot(self) -> None:
        actor = self._current_actor()
        entry = self._current_entry()
        if actor is None or entry is None:
            return
        try:
            wops.unequip_slot(actor, entry.slot)
            self.refresh()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)

    def set_physics_mode(self, mode: str) -> None:
        actor = self._current_actor()
        base_entry = self._current_entry()
        comp = self._active_slot_comp(actor, base_entry)
        if actor is None or comp is None:
            return
        # Two-way smart linkage: Collision -> Lite rig; Dynamics / Static -> Full rig (manual checkbox can still override)
        desired_lite = (mode == 'collision')
        self.use_lite = desired_lite
        worn_base, worn_is_lite = wcat.find_base_and_lite(wops.component_item_id(comp), self.catalog)
        try:
            if worn_base is not None and worn_base.has_lite() and worn_is_lite != desired_lite:
                target = worn_base.resolve_variant(desired_lite)
                cur_mat = wops.component_material_mode(comp) or self.material_mode
                self._hot_swap_component(actor, comp, target, physics_mode=mode, material_mode=cur_mat)
                self.physics_mode = mode
            else:
                worn_entry = self._worn_entry(comp)
                actual = wphys.apply_physics_mode(
                    actor, comp, mode, entry=worn_entry, aux_collision=bool(self.options.AuxCollision)
                )
                self.physics_mode = actual
                wops._write_tag(comp, wcat.WARDROBE_TAG_PHYSICS, actual)
            self.refresh()
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)

    def sample_hair_color(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        self.material_mode = 'sample_tint'
        sampled = wops.sample_actor_hair_color(actor)
        if sampled is None:
            mineprep.warn('皮肤&装扮编辑器', '未能从当前角色皮肤读取头顶发色')
            self._refresh_selection_ui()
            return
        self._syncing = True
        try:
            self.options.HairColor = sampled
        finally:
            self._syncing = False
        comp = self._active_slot_comp(actor)
        if comp is not None:
            wops.set_component_tint(comp, sampled)
        self._refresh_selection_ui()

    def sync_body_mat(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        self.material_mode = 'sync_body'
        comp = self._active_slot_comp(actor)
        if comp is not None:
            worn_entry = self._worn_entry(comp)
            if worn_entry is not None and worn_entry.allow_sync_body_material:
                wops.sync_body_material(actor, comp)
        self._refresh_selection_ui()

    def shave_outer_head(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        try:
            report = skin_shave.shave_actor_head_outer(actor, keep_front=self._keep_front_outer)
            if not report.get('changed'):
                mineprep.prints(i18n('头部外层区域原本透明，无需剃除', 'Outer head layer is already empty'))
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
        self._refresh_selection_ui()

    def restore_outer_head(self) -> None:
        actor = self._current_actor()
        if actor is None:
            return
        try:
            skin_shave.restore_actor_head_outer(actor)
        except Exception as exc:
            mineprep.warn('皮肤&装扮编辑器', exc)
        self._refresh_selection_ui()

    def _on_keep_front_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._keep_front_outer = bool(checked)
        actor = self._current_actor()
        if actor is not None and skin_shave.read_shave_state(actor).is_shaved:
            self.shave_outer_head()

    def _on_option_changed(self, prop_name) -> None:
        if self._syncing:
            return
        name = str(prop_name)
        if name == 'AutoEquip':
            return
        if name == 'CustomDir':
            self.reload_catalog()
            return
        actor = self._current_actor()
        comp = self._active_slot_comp(actor)
        if comp is None:
            return
        if name == 'HairColor':
            c = self.options.HairColor
            self.material_mode = 'sample_tint'
            wops.set_component_tint(comp, unreal.LinearColor(c.r, c.g, c.b, 1.0))
            self._refresh_selection_ui()
        elif name in ('Offset', 'Rotation', 'Scale'):
            v = self.options.Offset
            r = self.options.Rotation
            wops.update_slot_transform(
                comp,
                location=(v.x, v.y, v.z),
                rotation=(r.pitch, r.yaw, r.roll),
                scale=float(self.options.Scale),
            )
        elif name == 'AuxCollision':
            wphys._set_parent_aux_collision(actor, bool(self.options.AuxCollision))
