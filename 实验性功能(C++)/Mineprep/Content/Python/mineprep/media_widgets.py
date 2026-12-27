"""Transient UMG playback and preview controls for Layout."""
import math
import os
import re
import time

import unreal
import mcvars

from . import i18n, tick, uasset, warn


_URL_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]+://')


def _size(size, aspect):
    if isinstance(size, (float, int)):
        return (size, size / aspect) if aspect >= 1 else (size * aspect, size)
    if isinstance(size, unreal.Vector2D):
        return size.x, size.y
    return size


def _controls_width(size, width):
    if isinstance(size, (float, int)):
        return max(width, min(size, 240))
    return width


class Video:
    def __init__(self, layout, source, size, autoplay, loop, controls, kwargs):
        self.size = size
        self.root = layout.col(**kwargs)
        self.owner = layout.outer
        hierarchy = layout.hierarchy
        self._tree_root = hierarchy[0] if hierarchy else None
        self.in_mod = self.owner in mcvars.WidgetModMap
        self.syncing = False
        self._scrubbing = False
        self._pending_seek = None
        self._seek_hold_until = 0.0
        self._ended = False
        init_w, init_h = _size(size, 16 / 9)
        self.box = self.root.sizebox(init_w, init_h, align=(2, 1))
        self.player = unreal.new_object(unreal.MediaPlayer)
        self.texture = unreal.new_object(unreal.MediaTexture)
        self.texture.set_media_player(self.player)
        self.texture.update_resource()
        self.target = self.box.image(self.texture, size=unreal.Vector2D(1, 1),
                                     padding=0, align=(0, 0)).target
        self.player.set_editor_property('play_on_open', autoplay)
        self.player.set_looping(loop)
        self.player.on_media_opened.add_callable(self._opened)
        self.player.on_media_open_failed.add_callable(self._failed)
        self.player.on_end_reached.add_callable(self._on_end)
        self.player.on_seek_completed.add_callable(self._on_seek_completed)
        self.controls_box = None
        self.button = None
        self._button_label = None
        self.slider = None
        self.label = None
        self._dimensions = None
        self.error = None
        if controls:
            self.controls_box = self.root.sizebox(width=_controls_width(size, init_w), align=(2, 1))
            bar = self.controls_box.row()
            self.button = bar.sizebox(width=32, height=24, align=(1, 2)).button(
                '▶', size=10, text_padding=0, padding=0, align=(0, 0), on_clicked=self.toggle)
            self._button_label = self.button.target.get_child_at(0)
            self.was_playing = False
            self.slider = bar.slider(
                fill=1, align=(0, 2),
                on_mouse_capture_begin=self._begin_scrub,
                on_value_changed=self._on_slider_changed,
                on_mouse_capture_end=self._end_scrub,
            ).target
            self.slider.set_is_enabled(False)
            self.label = bar.text('', size=10, align=(2, 2)).target
        self._runner = tick(0.1)(self._update)()
        if source is not None:
            try:
                self.open(source)
            except Exception:
                self.close()
                raise

    @property
    def time(self):
        return unreal.MathLibrary.get_total_seconds(self.player.get_time())

    @property
    def duration(self):
        return unreal.MathLibrary.get_total_seconds(self.player.get_duration())

    @property
    def playing(self):
        return self.player.is_playing()

    def _opened(self, _url):
        self.error = None
        self._ended = False

    def _failed(self, path):
        self.error = str(path)
        self._ended = False
        self._scrubbing = False
        self._pending_seek = None
        if self.label and unreal.SystemLibrary.is_valid(self.label):
            self.label.set_text(i18n('播放失败', 'Playback failed'))
        warn(i18n('无法播放 {path}', 'Cannot play {path}').format(path=self.error))

    def _on_end(self):
        self._ended = True

    def _on_seek_completed(self):
        self._seek_hold_until = 0.0

    def open(self, source):
        self.error = None
        self._dimensions = None
        self._ended = False
        self._scrubbing = False
        self._pending_seek = None
        self._seek_hold_until = 0.0
        if self.slider:
            self.syncing = True
            try:
                self.slider.set_value(0.0)
                self.slider.set_is_enabled(False)
            finally:
                self.syncing = False
            self.was_playing = False
            if self._button_label and unreal.SystemLibrary.is_valid(self._button_label):
                self._button_label.set_text('▶')
            self.label.set_text(i18n('加载中…', 'Loading...'))

        if isinstance(source, unreal.MediaSource):
            ok = self.player.open_source(source)
        else:
            text = os.fspath(source).strip()
            if not text:
                self.player.close()
                self._failed(source)
                return False
            if _URL_RE.match(text):
                ok = self.player.open_url(text)
            elif text.startswith('/') and unreal.EditorAssetLibrary.does_asset_exist(text):
                asset = uasset(text)
                if not isinstance(asset, unreal.MediaSource):
                    self.player.close()
                    self._failed(source)
                    return False
                ok = self.player.open_source(asset)
            else:
                ok = self.player.open_file(os.path.abspath(text))
        if not ok and self.error is None:
            self._failed(source)
        return ok

    def _attached(self):
        if not unreal.SystemLibrary.is_valid(self.target):
            return False
        if self.in_mod and self.owner not in mcvars.WidgetModMap:
            return False
        if self._tree_root is None:
            return bool(self.root.target.get_parent())
        if not unreal.SystemLibrary.is_valid(self._tree_root):
            return False
        cur = self.root.target
        while cur is not None:
            if cur == self._tree_root:
                return True
            cur = cur.get_parent()
        return False

    def _update(self):
        if not self._attached():
            self.close()
            return
        dims = self.texture.get_width(), self.texture.get_height()
        if dims != self._dimensions and min(dims) > 2:
            self._dimensions = dims
            w, h = _size(self.size, dims[0] / dims[1])
            self.box.target.set_width_override(w)
            self.box.target.set_height_override(h)
            if self.controls_box:
                self.controls_box.target.set_width_override(_controls_width(self.size, w))
        if self.slider:
            playing = self.playing
            if self.was_playing != playing:
                self.was_playing = playing
                if self._button_label and unreal.SystemLibrary.is_valid(self._button_label):
                    self._button_label.set_text('❚❚' if playing else '▶')
            t, d = self.time, self.duration
            seekable = d > 0 and self.player.supports_seeking()
            if not self._scrubbing and self.slider.get_is_enabled() != seekable:
                self.slider.set_is_enabled(seekable)
            if not self._scrubbing and time.monotonic() >= self._seek_hold_until:
                self.syncing = True
                try:
                    self.slider.set_value(min(1.0, max(0.0, t / d)) if d > 0 else 0.0)
                finally:
                    self.syncing = False
            if self.error is not None:
                self.label.set_text(i18n('播放失败', 'Playback failed'))
            elif self.player.is_preparing():
                self.label.set_text(i18n('加载中…', 'Loading...'))
            elif self.player.is_buffering():
                self.label.set_text(i18n('缓冲中…', 'Buffering...'))
            elif d > 0:
                shown = (self._pending_seek * d) if (self._scrubbing and self._pending_seek is not None) else t
                self.label.set_text(f'{shown:.1f} / {d:.1f} s')
            elif playing:
                self.label.set_text(f'{t:.1f} s')
            else:
                self.label.set_text('')

    def _begin_scrub(self):
        self._scrubbing = True
        self._pending_seek = self.slider.get_value()
        self._scrub_was_playing = bool(self.playing)
        if self._scrub_was_playing:
            self.pause()

    def _on_slider_changed(self, value):
        if self.syncing:
            return
        d = self.duration
        if self._scrubbing:
            self._pending_seek = value
            if d > 0:
                self.label.set_text(f'{value * d:.1f} / {d:.1f} s')
                self.scrub(value * d)
            return
        if d > 0 and self.player.supports_seeking():
            self.seek(value * d)

    def _end_scrub(self):
        self._scrubbing = False
        target = self._pending_seek
        self._pending_seek = None
        was_playing = getattr(self, '_scrub_was_playing', False)
        self._scrub_was_playing = False
        d = self.duration
        if target is not None and d > 0 and self.player.supports_seeking():
            self.scrub(target * d)
        if was_playing:
            self.play()

    def scrub(self, seconds):
        d = self.duration
        if d <= 0 or not self.player.supports_seeking():
            return False
        target = max(0.0, min(float(seconds), d))
        self._ended = target >= d
        self._seek_hold_until = time.monotonic() + 0.5
        ts = unreal.MathLibrary.from_seconds(target)
        if self.player.supports_scrubbing() and self.player.scrub(ts):
            return True
        return self.player.seek(ts)

    def seek(self, seconds):
        d = self.duration
        if d <= 0 or not self.player.supports_seeking():
            return False
        target = max(0.0, min(float(seconds), d))
        self._ended = target >= d
        self._seek_hold_until = time.monotonic() + 0.5
        return self.player.seek(unreal.MathLibrary.from_seconds(target))

    def toggle(self):
        self.pause() if self.playing else self.play()

    def play(self):
        d = self.duration
        if self._ended or (d > 0 and not self.playing and self.time >= max(0.0, d - 0.05)
                           and self.player.supports_seeking()):
            self._ended = False
            self.player.rewind()
        return self.player.play()

    def pause(self):
        return self.player.pause()

    def close(self):
        if self._runner is None:
            return
        self._runner.destroy()
        self._runner = None
        if unreal.SystemLibrary.is_valid(self.player):
            self.player.on_media_opened.remove_callable(self._opened)
            self.player.on_media_open_failed.remove_callable(self._failed)
            self.player.on_end_reached.remove_callable(self._on_end)
            self.player.on_seek_completed.remove_callable(self._on_seek_completed)
            self.player.close()
        if unreal.SystemLibrary.is_valid(self.texture):
            self.texture.set_media_player(None)
        if self.slider and unreal.SystemLibrary.is_valid(self.slider):
            self.slider.on_mouse_capture_begin.remove_callable(self._begin_scrub)
            self.slider.on_value_changed.remove_callable(self._on_slider_changed)
            self.slider.on_mouse_capture_end.remove_callable(self._end_scrub)
        if unreal.SystemLibrary.is_valid(self.root.target):
            self.root.target.remove_from_parent()


class Viewport:
    def __init__(self, layout, mesh, size, animation, orbit, lighting, background, kwargs):
        self.width, self.height = _size(size, 1)
        self.root = layout.sizebox(self.width, self.height, **kwargs)
        self.drag = None
        self.actor = None
        self.actors = []
        body = self.root
        if orbit:
            body = body.border(on_mouse_button_down=self._down, on_mouse_button_up=self._up,
                               on_mouse_move=self._move, on_mouse_double_click=lambda _: self.focus(),
                               align=(0, 0), padding=0)
        self.border = body
        view = body.custom(unreal.Viewport, padding=0, align=(0, 0))
        self.target = view.target
        if not self.target.get_viewport_world():
            raise RuntimeError('Attach the viewport to a live panel first')
        if orbit:
            view.hide(unreal.SlateVisibility.HIT_TEST_INVISIBLE)
        self.target.set_show_flag('Lighting', lighting)
        self.target.set_show_flag('PostProcessing', lighting)
        self.target.set_editor_property('background_color', unreal.LinearColor(*background))
        if mesh is not None:
            self.spawn(mesh, animation=animation)

    def spawn(self, mesh, *, animation=None):
        mesh = uasset(mesh)
        if isinstance(mesh, unreal.StaticMesh):
            actor = self.target.spawn(unreal.StaticMeshActor)
            comp = actor.static_mesh_component
            comp.set_mobility(unreal.ComponentMobility.MOVABLE)
            comp.set_static_mesh(mesh)
        elif isinstance(mesh, unreal.SkeletalMesh):
            actor = self.target.spawn(unreal.SkeletalMeshActor)
            comp = actor.skeletal_mesh_component
            comp.set_skeletal_mesh_asset(mesh)
            if animation:
                comp.play_animation(uasset(animation), True)
        else:
            raise ValueError('Expected StaticMesh or SkeletalMesh')
        self.actors.append(actor)
        self.actor = actor
        self.component = comp
        self.focus(actor)
        return actor

    def clear(self):
        for actor in self.actors:
            if unreal.SystemLibrary.is_valid(actor):
                actor.destroy_actor()
        self.actors.clear()
        self.actor = self.component = None

    def set_mesh(self, mesh, *, animation=None):
        self.clear()
        return self.spawn(mesh, animation=animation)

    def focus(self, actor=None):
        actor = actor or self.actor
        if actor:
            self.center, ext = actor.get_actor_bounds(False)
            self.radius = max(1., ext.length())
            self.yaw, self.pitch = (-66. if ext.y < .5*ext.x else -36.), 9.
            yaw = math.radians(self.yaw)
            depth = abs(ext.x*math.cos(yaw)) + abs(ext.y*math.sin(yaw))
            width = abs(ext.x*math.sin(yaw)) + abs(ext.y*math.cos(yaw))
            height = ext.z + depth*math.sin(math.radians(self.pitch))
            self.distance = max(10., depth + 1.18*max(width, height*self.width/self.height))
            self._camera()

    def _camera(self):
        rot = unreal.Rotator(yaw=self.yaw, pitch=self.pitch)
        offset = unreal.MathLibrary.get_forward_vector(rot) * self.distance
        self.target.set_view_location(self.center + offset)
        self.target.set_view_rotation(unreal.Rotator(yaw=self.yaw+180., pitch=-self.pitch))

    def zoom(self, delta):
        if self.actor:
            self.distance = max(.15*self.radius, min(30*self.radius, self.distance * 0.87**delta))
            self._camera()

    def _down(self, w):
        self.drag = w.get_mouse_local()
        return unreal.WidgetLibrary.capture_mouse(unreal.WidgetLibrary.handled(), w.target)

    def _move(self, w):
        if self.drag is None or not self.actor or not w.target.has_mouse_capture():
            return False
        pos = w.get_mouse_local()
        self.yaw -= (pos.x-self.drag.x)*.5
        self.pitch = max(-89., min(89., self.pitch+(pos.y-self.drag.y)*.5))
        self.drag = pos
        self._camera()

    def _up(self, w):
        self.drag = None
        return unreal.WidgetLibrary.release_mouse_capture(unreal.WidgetLibrary.handled())

    def close(self):
        self.clear()
        self.root.target.remove_from_parent()
