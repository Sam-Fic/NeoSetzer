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

'''符号页分类档位测试。

契约：第二行档位 = Recent + 六个符号分类，顺序与页面分组一致；Recent 档
排在首位、name 为 RECENT_TOGGLE_NAME（它不是符号目录，不能混进
symbols_lists）；Favorites 无档位（无收藏时整组隐藏）。

无显示环境时整体跳过（守卫原因见 test_agent_terminal_tabs.py docstring）。
'''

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
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    import setzer.workspace.sidebar.symbols_page.symbols_page_viewgtk as view_module


@unittest.skipUnless(gtk_ready, 'needs a GTK display')
class SymbolsPageCategoryToggleTest(unittest.TestCase):

    def setUp(self):
        # 档位行是纯 UI 构造，不需要 workspace / 设置对象。
        self.view = view_module.SymbolsPageView()
        self.toggles = self.view.category_switch_group.get_toggles()

    def test_recent_toggle_is_first(self):
        self.assertGreater(len(self.toggles), 0)
        self.assertEqual(self.toggles[0].get_name(), view_module.RECENT_TOGGLE_NAME)

    def test_toggle_order_matches_sections(self):
        folders = [folder for folder, icon, label, width in self.view.symbols_lists]
        names = [toggle.get_name() for toggle in self.toggles]
        self.assertEqual(names, [view_module.RECENT_TOGGLE_NAME] + folders)

    def test_favorites_has_no_toggle(self):
        names = [toggle.get_name() for toggle in self.toggles]
        self.assertNotIn('favorites', names)

    def test_recent_toggle_has_icon_and_tooltip(self):
        recent = self.toggles[0]
        self.assertTrue(recent.get_icon_name())
        self.assertTrue(recent.get_tooltip())

    def test_section_titles_cover_all_toggles(self):
        # 逻辑层按分组标题查 name；每个档位都必须能在页面分组里找到落点，
        # 否则点击该档不会滚动、滚动也不会高亮。
        titles = [group.get_title() for group in self.view.labels]
        self.assertEqual(titles.count(self.toggles[0].get_tooltip()), 1)
        for toggle in self.toggles[1:]:
            self.assertIn(toggle.get_tooltip(), titles)

    def test_toggle_group_is_homogeneous(self):
        self.assertTrue(self.view.category_switch_group.get_homogeneous())


if __name__ == '__main__':
    unittest.main()
