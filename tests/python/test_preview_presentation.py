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
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>

'''全窗口 PDF 预览演示的面板 reparent 契约。

面板带父控件时 Gtk.Box.append / Gtk.Overlay.set_child 的同类调用会先要求
摘链，否则只会警告并静默丢弃，演示层就会整片空白。本测试锁住：
- show_preview_presentation 把面板从右栏 overlay 移入演示层，腾空 overlay，
  并禁用被遮住的 mode_stack；
- hide_preview_presentation 把面板挂回 overlay，恢复层次；
- 退出后可再次进入（父控件清理干净）。

右栏现在只承载预览一个面板（帮助已移出为独立窗口），所以这里不再有
stack 页记忆：退出只需把面板放回 overlay 的 child 位置。

不构造 MainWindow：方法只依赖几个 widget 属性，用 SimpleNamespace 承载
即可；GTK 无 display 时整体跳过。
'''

import builtins
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
builtins.ngettext = lambda s, p, n: s if n == 1 else p

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.workspace.workspace_viewgtk import MainWindow


@unittest.skipUnless(gtk_ready, 'needs a real GDK display')
class PreviewPresentationReparentTest(unittest.TestCase):

    def setUp(self):
        self.overlay = Gtk.Overlay()
        self.panel = Gtk.Box()
        self.overlay.set_child(self.panel)

        self.surface = Gtk.Box()
        self.surface.set_visible(False)
        self.mode_stack = Gtk.Box()
        self.host = types.SimpleNamespace(
            preview_sidebar_overlay=self.overlay,
            preview_presentation_surface=self.surface,
            preview_panel=self.panel,
            mode_stack=self.mode_stack,
            _presentation_exit_fading=False,
        )
        self.addCleanup(self._cancel_fades)

    def _cancel_fades(self):
        from setzer.helpers import animation_prefs
        animation_prefs.cancel_fade(self.surface)
        animation_prefs.cancel_fade(self.panel)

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

    def test_resume_during_exit_fade_keeps_panel_and_fade_mode(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        # 模拟退出淡出进行中：surface 已不透明，面板半透明。
        self.host._presentation_exit_fading = True
        self.surface.set_opacity(1.0)
        self.panel.set_opacity(0.5)

        MainWindow.show_preview_presentation(self.host, self.panel)

        # 不能被记成「普通进入」（那会把 surface 从 0 重新淡入），
        # 也不能重置面板 opacity。
        self.assertFalse(self.host._presentation_enter_fades_surface)
        self.assertAlmostEqual(self.panel.get_opacity(), 0.5, places=2)
        self.assertIs(self.panel.get_parent(), self.surface)

    def test_exit_after_interrupted_enter_snaps_surface_opaque(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        self.assertEqual(self.surface.get_opacity(), 0.0)
        done = []
        from unittest import mock
        from setzer.helpers import animation_prefs

        with mock.patch.object(animation_prefs, 'fade_widget') as fade:
            MainWindow.fade_out_preview_presentation(
                self.host, lambda: done.append(1))

        # 面板淡出必须建立在完全不透明的底上。
        fade.assert_called_once()
        self.assertIs(fade.call_args.args[0], self.panel)
        self.assertEqual(fade.call_args.args[1], 0.0)
        self.assertEqual(self.surface.get_opacity(), 1.0)
        self.assertTrue(self.host._presentation_exit_fading)
        self.assertEqual(done, [])


if __name__ == '__main__':
    unittest.main()
