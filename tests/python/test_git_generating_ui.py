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

'''Git 侧栏生成提交信息时的界面状态：取消入口叠在 AI 按钮上，
生成提示放进输入框占位文字的位置。'''

import builtins
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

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
    from setzer.workspace.sidebar.git.git_section_viewgtk import GitSectionView


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class GitGeneratingUiTest(unittest.TestCase):

    def setUp(self):
        self.view = GitSectionView()

    def test_progress_lives_inside_message_input(self):
        self.assertIs(self.view.message_progress.get_parent(),
                      self.view.message_overlay)
        self.assertIs(self.view.message_overlay.get_child(),
                      self.view.message_scroller)
        self.assertIs(self.view.message_scroller.get_child(),
                      self.view.message_text)
        # 外观对齐原生 Gtk.Entry：.git-commit-message 画在外层 ScrolledWindow 上，
        # TextView 自身不带卡片样式类。
        self.assertIn('git-commit-message',
                      self.view.message_scroller.get_css_classes())
        self.assertNotIn('git-commit-message',
                         self.view.message_text.get_css_classes())
        # 生成中不再在提交行下方单独占一行。
        self.assertNotIn(self.view.message_progress, (
            child for child in self.view.changes_box))

    def test_generating_switches_only_ai_main_icon(self):
        self.assertIs(self.view.button_ai_commit.get_parent(),
                      self.view.commit_row)
        self.assertEqual(self.view.button_ai_commit.get_icon_name(),
                         'ai-slop-symbolic')
        self.assertIsNotNone(self.view.button_ai_commit.get_menu_model())

        main_button = self.view.button_ai_commit.get_first_child()
        dropdown = self.view.button_ai_commit.get_last_child()
        self.assertFalse(main_button.has_css_class('destructive-action'))
        self.assertTrue(dropdown.get_sensitive())
        self.view.set_generating(True)
        self.assertEqual(self.view.button_ai_commit.get_icon_name(),
                         'process-stop-symbolic')
        self.assertEqual(self.view.button_ai_commit.get_tooltip_text(),
                         'Cancel')
        # 左侧取消按钮整体红色；类只加在主按钮上，右半边的下拉按钮不动。
        self.assertTrue(main_button.has_css_class('destructive-action'))
        self.assertFalse(self.view.button_ai_commit.has_css_class(
            'destructive-action'))
        self.assertIsNotNone(self.view.button_ai_commit.get_menu_model())
        # 生成期间下拉箭头不可点击（禁用态）。
        self.assertFalse(dropdown.get_sensitive())
        self.assertTrue(self.view.message_progress.get_visible())
        self.assertFalse(self.view.message_placeholder.get_visible())

        self.view.set_generating(False)
        self.assertEqual(self.view.button_ai_commit.get_icon_name(),
                         'ai-slop-symbolic')
        self.assertEqual(self.view.button_ai_commit.get_tooltip_text(),
                         'Generate Commit Message With AI')
        self.assertFalse(main_button.has_css_class('destructive-action'))
        self.assertTrue(dropdown.get_sensitive())
        self.assertFalse(self.view.message_progress.get_visible())
        self.assertTrue(self.view.message_placeholder.get_visible())

    def test_existing_draft_hides_generating_hint(self):
        self.view.set_generating(True)
        self.assertTrue(self.view.message_progress.get_visible())

        self.view.set_message_placeholder_visible(False)
        self.assertFalse(self.view.message_progress.get_visible())
        self.assertFalse(self.view.message_placeholder.get_visible())

        self.view.set_message_placeholder_visible(True)
        self.assertTrue(self.view.message_progress.get_visible())
        self.assertFalse(self.view.message_placeholder.get_visible())


if __name__ == '__main__':
    unittest.main()