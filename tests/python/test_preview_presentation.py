#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''全窗口 PDF 预览演示的面板 reparent 与退出交叉淡变契约。

本测试锁住：
- show_preview_presentation 把面板从右栏 overlay 移入演示层、腾空 overlay，
  并禁用被遮住的 mode_stack；
- hide_preview_presentation 把面板挂回 overlay，恢复层次；
- 退出用离屏快照幕布盖住窗口，同步在幕布下还原布局，再淡出幕布，
  on_transition_done 在幕布移除后才调用；
- 幕布淡出中重新进入会接着把幕布淡到 0（不重新淡入 surface、不调用
  已作废的退出收尾）；再次退出沿用原快照；
- 减弱动画 / 截图失败时瞬时还原，不创建幕布。

不构造 MainWindow：方法只依赖几个 widget 属性和本类辅助方法，用
SimpleNamespace 承载（辅助方法按 MainWindow 原函数绑定）即可；GTK 无
display 时整体跳过。
'''

import builtins
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
builtins.ngettext = lambda s, p, n: s if n == 1 else p

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.helpers import animation_prefs
    from setzer.workspace.workspace_viewgtk import MainWindow


@unittest.skipUnless(gtk_ready, 'needs a real GDK display')
class PreviewPresentationReparentTest(unittest.TestCase):

    def setUp(self):
        self.overlay = Gtk.Overlay()
        self.panel = Gtk.Box()
        self.overlay.set_child(self.panel)

        self.surface = Gtk.Box()
        self.surface.set_visible(False)
        self.cover = Gtk.Picture()
        self.cover.set_visible(False)
        self.mode_stack = Gtk.Box()
        self.host = types.SimpleNamespace(
            preview_sidebar_overlay=self.overlay,
            preview_presentation_surface=self.surface,
            preview_panel=self.panel,
            presentation_transition_cover=self.cover,
            mode_stack=self.mode_stack,
            _presentation_cover_token=0,
            _presentation_cover_fading=False,
            _presentation_cover_done=None,
        )
        # SimpleNamespace 不会自带 MainWindow 的辅助方法，按原函数绑定。
        for name in ('_presentation_cover_is_fading',
                     '_cancel_presentation_cover',
                     '_capture_presentation_texture',
                     '_fade_presentation_cover_out'):
            setattr(self.host, name,
                    types.MethodType(getattr(MainWindow, name), self.host))
        self.addCleanup(self._cancel_fades)

    def _cancel_fades(self):
        animation_prefs.cancel_fade(self.surface)
        animation_prefs.cancel_fade(self.panel)
        animation_prefs.cancel_fade(self.cover)

    @staticmethod
    def _texture():
        return Gdk.MemoryTexture.new(
            1, 1, Gdk.MemoryFormat.R8G8B8A8,
            GLib.Bytes.new(b'\xff\xff\xff\xff'), 4)

    def _patch_fade(self):
        return mock.patch.object(animation_prefs, 'fade_widget')

    def test_build_log_works_after_leaving_fullscreen(self):
        # The log is taken out of the editor column while in fullscreen. GTK
        # keeps the disabled state of the old parent on a widget that is
        # removed, so it has to be removed before the column is disabled.
        log = Gtk.Button()
        self.mode_stack.append(log)

        def refresh():
            if log.get_parent() is not None:
                self.mode_stack.remove(log)
            else:
                self.mode_stack.append(log)

        self.host.build_log_placement = types.SimpleNamespace(refresh=refresh)
        MainWindow.show_preview_presentation(self.host, self.panel)
        self.assertIsNone(log.get_parent())
        MainWindow.hide_preview_presentation(self.host)
        self.assertIs(log.get_parent(), self.mode_stack)
        self.assertTrue(log.is_sensitive())

    def test_enter_moves_panel_into_presentation_surface(self):
        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertIs(self.panel.get_parent(), self.surface)
        self.assertTrue(self.panel.get_visible())
        self.assertTrue(self.surface.get_visible())
        self.assertFalse(self.mode_stack.get_sensitive())
        # 普通进入：surface 从 0 淡入，面板本身保持不透明。
        self.assertEqual(self.surface.get_opacity(), 0.0)
        self.assertEqual(self.panel.get_opacity(), 1.0)
        # 右栏 overlay 被腾空，不会留着半挂的面板。
        self.assertIsNone(self.overlay.get_child())
        self.assertFalse(self.cover.get_visible())

    def test_exit_restores_panel_into_overlay(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        returned = MainWindow.hide_preview_presentation(self.host)

        self.assertIs(returned, self.panel)
        self.assertIs(self.panel.get_parent(), self.overlay)
        self.assertIs(self.overlay.get_child(), self.panel)
        self.assertFalse(self.surface.get_visible())
        self.assertEqual(self.surface.get_opacity(), 1.0)
        self.assertEqual(self.panel.get_opacity(), 1.0)
        self.assertTrue(self.mode_stack.get_sensitive())

    def test_can_enter_again_after_exit(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        MainWindow.hide_preview_presentation(self.host)
        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertIs(self.panel.get_parent(), self.surface)
        self.assertIsNone(self.overlay.get_child())
        self.assertTrue(self.surface.get_visible())

    def test_repeat_enter_mid_fade_keeps_surface_opacity(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        self.surface.set_opacity(0.4)

        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertTrue(self.surface.get_visible())
        self.assertAlmostEqual(self.surface.get_opacity(), 0.4, places=2)
        self.assertIs(self.panel.get_parent(), self.surface)

    def test_exit_crossfades_with_cover_and_restores_under_it(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        texture = self._texture()
        self.host._capture_presentation_texture = mock.Mock(
            return_value=texture)
        restored = []
        done = []

        def restore():
            restored.append(1)
            MainWindow.hide_preview_presentation(self.host)

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade() as fade:
            MainWindow.exit_preview_presentation(
                self.host, restore,
                on_transition_done=lambda: done.append(1))

            self.assertEqual(restored, [1])
            self.assertTrue(self.cover.get_visible())
            self.assertEqual(self.cover.get_opacity(), 1.0)
            self.assertIs(self.cover.get_paintable(), texture)
            self.assertTrue(self.cover.get_can_target())
            # 底层界面已在幕布下还原完毕。
            self.assertIs(self.panel.get_parent(), self.overlay)
            self.assertFalse(self.surface.get_visible())
            self.assertTrue(self.mode_stack.get_sensitive())
            self.assertEqual(done, [])

            fade.assert_called_once()
            args, kwargs = fade.call_args
            self.assertIs(args[0], self.cover)
            self.assertEqual(args[1], 0.0)
            self.assertEqual(kwargs['duration'], 220)
            self.assertEqual(kwargs['easing'], Adw.Easing.EASE_OUT_CUBIC)

            kwargs['on_done']()

        self.assertFalse(self.cover.get_visible())
        self.assertEqual(self.cover.get_opacity(), 1.0)
        self.assertIsNone(self.cover.get_paintable())
        self.assertFalse(self.cover.get_can_target())
        self.assertEqual(done, [1])
        self.assertFalse(self.host._presentation_cover_fading)

    def test_exit_falls_back_instantly_when_capture_fails(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        self.host._capture_presentation_texture = mock.Mock(return_value=None)
        restored = []
        done = []

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade() as fade:
            MainWindow.exit_preview_presentation(
                self.host, lambda: restored.append(1),
                on_transition_done=lambda: done.append(1))

        self.assertEqual(restored, [1])
        self.assertEqual(done, [1])
        fade.assert_not_called()
        self.assertFalse(self.cover.get_visible())
        self.assertFalse(self.host._presentation_cover_fading)

    def test_reduced_exit_skips_capture_and_cover(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        self.host._capture_presentation_texture = mock.Mock()
        restored = []
        done = []

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=True), \
                self._patch_fade() as fade:
            MainWindow.exit_preview_presentation(
                self.host, lambda: restored.append(1),
                on_transition_done=lambda: done.append(1))

        self.assertEqual(restored, [1])
        self.assertEqual(done, [1])
        self.host._capture_presentation_texture.assert_not_called()
        fade.assert_not_called()
        self.assertFalse(self.cover.get_visible())

    def test_reenter_during_exit_fade_continues_cover_to_zero(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        texture = self._texture()
        self.host._capture_presentation_texture = mock.Mock(
            return_value=texture)
        done = []

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade():
            MainWindow.exit_preview_presentation(
                self.host,
                lambda: MainWindow.hide_preview_presentation(self.host),
                on_transition_done=lambda: done.append(1))

        # 模拟退出幕布淡到半途时重新进入。
        self.cover.set_opacity(0.4)
        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertIs(self.panel.get_parent(), self.surface)
        self.assertTrue(self.surface.get_visible())
        self.assertEqual(self.surface.get_opacity(), 1.0)
        self.assertTrue(self.cover.get_visible())
        self.assertAlmostEqual(self.cover.get_opacity(), 0.4, places=2)
        self.assertIsNone(self.host._presentation_cover_done)

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade() as fade:
            MainWindow.fade_in_preview_presentation(self.host)

            fade.assert_called_once()
            args, kwargs = fade.call_args
            self.assertIs(args[0], self.cover)
            self.assertEqual(args[1], 0.0)
            self.assertEqual(kwargs['duration'], 88)
            self.assertEqual(kwargs['easing'], Adw.Easing.EASE_OUT_CUBIC)
            kwargs['on_done']()

        self.assertFalse(self.cover.get_visible())
        self.assertIsNone(self.cover.get_paintable())
        # 旧的退出收尾已作废，不执行。
        self.assertEqual(done, [])

    def test_second_exit_during_cover_fade_reuses_snapshot(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        texture = self._texture()
        self.host._capture_presentation_texture = mock.Mock(
            return_value=texture)
        restored = []

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade():
            MainWindow.exit_preview_presentation(
                self.host,
                lambda: restored.append('first'))
        self.assertEqual(self.host._capture_presentation_texture.call_count, 1)

        self.cover.set_opacity(0.4)
        MainWindow.show_preview_presentation(self.host, self.panel)

        with mock.patch.object(animation_prefs, 'is_reduced',
                               return_value=False), \
                self._patch_fade() as fade:
            MainWindow.exit_preview_presentation(
                self.host, lambda: restored.append('second'))

            self.assertEqual(restored, ['first', 'second'])
            self.host._capture_presentation_texture.assert_called_once()
            self.assertEqual(self.cover.get_opacity(), 1.0)
            self.assertIs(self.cover.get_paintable(), texture)
            fade.assert_called_once()
            args, kwargs = fade.call_args
            self.assertIs(args[0], self.cover)
            self.assertEqual(kwargs['duration'], 220)


if __name__ == '__main__':
    unittest.main()
