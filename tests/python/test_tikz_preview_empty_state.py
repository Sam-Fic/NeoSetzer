#!/usr/bin/env python3
# coding: utf-8

# Copyright (c) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''TikZ 预览空状态：功能关闭时给「去开启」入口。

历史缺陷：开关关闭时只显示一句「去偏好设置开启」的文字，面板里没有任何
按钮，用户得自己在汉堡菜单里逐级找。这里约束两种空状态的区别：

- 功能关闭：按钮可见，点击经 win.show-preferences-dialog 打开对话框，
  并落在 Editor 页；
- 光标不在图里：没有动作可做，按钮必须隐藏。
'''

import builtins
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
builtins._ = getattr(builtins, '_', lambda message: message)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.document.snippet_preview.tikz_preview import (
        TikzPreviewState, _disabled_message)
    from setzer.workspace.preview_panel.snippet_preview_view import (
        SnippetPreviewView)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SnippetPreviewEmptyStateTest(unittest.TestCase):

    def setUp(self):
        self.window = Gtk.Window()
        self.view = SnippetPreviewView()
        self.window.set_child(self.view)
        self.window.present()
        self.addCleanup(self.window.destroy)

    def test_disabled_state_offers_preferences_button(self):
        self.view.set_state(
            TikzPreviewState('no_picture', None, _disabled_message()))
        self.assertTrue(self.view.empty_page.get_visible())
        self.assertTrue(self.view.open_preferences_button.get_visible())
        self.assertFalse(self.view.retry_button.get_visible())

    def test_missing_picture_state_has_no_action_button(self):
        self.view.set_state(TikzPreviewState('no_picture', None, ''))
        self.assertTrue(self.view.empty_page.get_visible())
        self.assertFalse(self.view.open_preferences_button.get_visible())

    def test_leaving_disabled_state_hides_button(self):
        self.view.set_state(
            TikzPreviewState('no_picture', None, _disabled_message()))
        self.view.set_state(TikzPreviewState('no_picture', None, ''))
        self.assertFalse(self.view.open_preferences_button.get_visible())


if __name__ == '__main__':
    unittest.main()
