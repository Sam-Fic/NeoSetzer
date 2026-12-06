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

'''全窗口 PDF 预览演示的面板 reparent 契约。

面板带父控件时 Gtk.Box.append / Gtk.Stack.add_named 只会警告并静默丢弃，
演示层就会整片空白。本测试锁住：
- show_preview_presentation 把面板从 stack 移入演示层，并禁用被遮住的
  mode_stack；
- hide_preview_presentation 把面板送回 stack，恢复进入前的可见页；
- 退出后可再次进入（父控件清理干净）。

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
        self.stack = Gtk.Stack()
        self.panel = Gtk.Box()
        self.help_panel = Gtk.Box()
        self.stack.add_named(self.panel, 'preview')
        self.stack.add_named(self.help_panel, 'help')
        self.stack.set_visible_child_name('preview')

        self.surface = Gtk.Box()
        self.surface.set_visible(False)
        self.mode_stack = Gtk.Box()
        self.host = types.SimpleNamespace(
            preview_help_stack=self.stack,
            preview_presentation_surface=self.surface,
            preview_panel=self.panel,
            mode_stack=self.mode_stack,
            _presentation_stack_page='preview',
        )

    def test_enter_moves_panel_into_presentation_surface(self):
        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertIs(self.panel.get_parent(), self.surface)
        self.assertTrue(self.panel.get_visible())
        self.assertTrue(self.surface.get_visible())
        self.assertFalse(self.mode_stack.get_sensitive())
        # stack 只留下 help 页
        self.assertIs(self.stack.get_first_child(), self.help_panel)

    def test_exit_restores_stack_and_previous_page(self):
        self.stack.set_visible_child_name('help')
        MainWindow.show_preview_presentation(self.host, self.panel)
        returned = MainWindow.hide_preview_presentation(self.host)

        self.assertIs(returned, self.panel)
        self.assertIs(self.panel.get_parent(), self.stack)
        self.assertEqual(self.stack.get_visible_child_name(), 'help')
        self.assertFalse(self.surface.get_visible())
        self.assertTrue(self.mode_stack.get_sensitive())

    def test_can_enter_again_after_exit(self):
        MainWindow.show_preview_presentation(self.host, self.panel)
        MainWindow.hide_preview_presentation(self.host)
        MainWindow.show_preview_presentation(self.host, self.panel)

        self.assertIs(self.panel.get_parent(), self.surface)
        self.assertTrue(self.surface.get_visible())


if __name__ == '__main__':
    unittest.main()