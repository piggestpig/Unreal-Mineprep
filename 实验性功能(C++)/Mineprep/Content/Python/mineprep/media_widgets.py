"""Transient UMG playback and preview controls for Layout."""
import math
import os

import unreal
import mcvars

from . import i18n, tick, uasset, warn


def _size(size, aspect):
    if isinstance(size, (float, int)):
        return (size, size / aspect) if aspect >= 1 else (size * aspect, size)
    if isinstance(size, unreal.Vector2D):
        return size.x, size.y
    return size


class Video:
    def __init__(self, layout, source, size, autoplay, loop, controls, kwargs):
        self.size = size
        self.root = layout.col(**kwargs)
        self.owner = layout.outer
        self.in_mod = self.owner in mcvars.WidgetModMap
        self.syncing = False
        self.box = self.root.sizebox(*_size(size, 16/9), align=(2, 1))
        self.player = unreal.new_object(unreal.MediaPlayer)
        self.texture = unreal.new_object(unreal.MediaTexture)
        self.texture.set_media_player(self.player)
        self.texture.update_resource()
        self.target = self.box.image(self.texture, size=unreal.Vector2D(1, 1),
                                     padding=0, align=(0, 0)).target
        self.player.set_editor_property('play_on_open', autoplay)
        self.player.set_looping(loop)
        self.player.on_media_open_failed.add_callable(self._failed)
        self.slider = None
        self._dimensions = None
        self.error = None
        if controls:
            self.controls_box = self.root.sizebox(width=_size(size, 16/9)[0], align=(2, 1))
            bar = self.controls_box.row()
            self.button = bar.sizebox(width=38, align=(1, 2)).button('▶', padding=0, on_clicked=self.toggle)
            self.was_playing = False
            self.slider = bar.custom(unreal.Slider, fill=1, align=(0, 2)).target
            self.slider.on_value_changed.add_callable(self._seek_fraction)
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

    def _failed(self, path):
        self.error = str(path)
        warn(i18n('无法播放 {path}', 'Cannot play {path}').format(path=self.error))

    def open(self, source):
        self.error = None
        if isinstance(source, unreal.MediaSource):
            ok = self.player.open_source(source)
        else:
            ok = self.player.open_file(os.path.abspath(os.fspath(source)))
        if not ok and self.error is None:
            self._failed(source)
        return ok

    def _update(self):
        if (not unreal.SystemLibrary.is_valid(self.target) or not self.root.target.get_parent()
                or (self.in_mod and self.owner not in mcvars.WidgetModMap)):
            self.close()
            return
        dims = self.texture.get_width(), self.texture.get_height()
        if dims != self._dimensions and min(dims) > 2:
            self._dimensions = dims
            w, h = _size(self.size, dims[0]/dims[1])
            self.box.target.set_width_override(w)
            self.box.target.set_height_override(h)
            if self.slider:
                self.controls_box.target.set_width_override(w)
        if self.slider:
            if self.was_playing != self.playing:
                self.was_playing = self.playing
                self.button.target.get_child_at(0).set_text('❚❚' if self.was_playing else '▶')
            t, d = self.time, self.duration
            self.syncing = True
            try:
                self.slider.set_value(t / d if d > 0 else 0)
            finally:
                self.syncing = False
            self.label.set_text(f'{t:.1f} / {d:.1f} s')

    def _seek_fraction(self, value):
        if not self.syncing:
            self.seek(value * self.duration)

    def seek(self, seconds):
        return self.player.seek(unreal.MathLibrary.from_seconds(max(0., min(seconds, self.duration))))

    def toggle(self):
        self.pause() if self.playing else self.play()

    def play(self):
        return self.player.play()

    def pause(self):
        return self.player.pause()

    def close(self):
        if self._runner is None:
            return
        self._runner.destroy()
        self._runner = None
        self.player.on_media_open_failed.remove_callable(self._failed)
        self.player.close()
        self.texture.set_media_player(None)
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
