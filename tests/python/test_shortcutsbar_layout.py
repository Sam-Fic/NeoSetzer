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

'''快捷栏结构的静态回归。

钉住 2026-12 重设计的三条硬约束（设计口径见
shortcutsbar_viewgtk.ShortcutsBar 的类文档）：

1. 主栏恰好 8 个高频写作动作，顺序固定；
2. 低频插入只从「更多」进，不再平铺在主栏；
3. 向导按钮、以及和右键菜单共用模型的旧「更多」按钮都已删除
   （前者汉堡菜单已有入口，后者是右键菜单的重复品）。

任何一条被改回去（例如又把某个低频下拉摊回主栏），这里先失败。'''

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
    from gi.repository import Gio
    from setzer.workspace.shortcutsbar.shortcutsbar_viewgtk import ShortcutsBar


def count_menu_items(model):
    '''数一个 Gio.Menu 里真正的条目数。

    GioMenuBuilder 用 append_section 分隔视觉分组，而 GMenuModel.get_n_items()
    把每个 section 也只算 1 项（顶层数的是 section 个数）。要断言「章节菜单
    有 14 个命令」必须递归进各 section。'''
    total = 0
    for index in range(model.get_n_items()):
        section = model.get_item_link(index, Gio.MENU_LINK_SECTION)
        total += count_menu_items(section) if section is not None else 1
    return total


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ShortcutsBarLayoutTest(unittest.TestCase):

    def setUp(self):
        # shortcut_tooltips 惰性读 settings（测试环境没有 ServiceLocator），
        # 用无操作桩顶替；不改真实设置文件。
        from setzer.keyboard_shortcuts import shortcut_tooltips
        self._shortcut_tooltips = shortcut_tooltips
        self._orig_settings = shortcut_tooltips._settings

        class _StubSettings:
            def connect(self, *a):
                pass

            def get_value(self, *a):
                return None

        shortcut_tooltips._settings = _StubSettings()
        self.addCleanup(self._restore_tooltip_settings)

        self.bar = ShortcutsBar()

    def _restore_tooltip_settings(self):
        self._shortcut_tooltips._settings = self._orig_settings

    def test_primary_bar_order_and_groups(self):
        bar = self.bar
        groups = [
            [bar.bold_button, bar.italic_button, bar.comment_button],
            [bar.math_inline_button, bar.symbols_button],
            [bar.sectioning_button, bar.list_button],
            [bar.crossref_button, bar.bibliography_button,
             bar.image_button, bar.table_button]]
        self.assertEqual(bar.left_buttons, sum(groups, []))
        starts = [group[0] for group in groups[1:]]
        self.assertEqual(list(bar.group_separators), starts)
        for button, separator in bar.group_separators.items():
            self.assertIs(button.get_prev_sibling(), separator)

    def test_image_and_table_open_their_dialogs(self):
        self.assertEqual(self.bar.image_button.get_action_name(),
                         'win.insert-image-dialog')
        self.assertEqual(self.bar.table_button.get_action_name(),
                         'win.insert-table-dialog')
        self.assertEqual(count_menu_items(self.bar.list_button.get_menu_model()), 4)

    def test_low_frequency_buttons_are_not_inline_anymore(self):
        '''向导 / 文档 / Beamer / 文本 / 数学 / 引号 六个按钮不得回到主栏。'''
        for attr in ('wizard_button', 'document_button', 'beamer_button',
                     'text_button', 'math_button', 'quotes_button'):
            self.assertFalse(
                hasattr(self.bar, attr),
                '%s 应已移出快捷栏（低频项只从「更多」进入）' % attr)

    def test_inline_math_and_comment_are_one_click_actions(self):
        '''新增的两个单键动作：行内公式写 $ … $，注释走 win.toggle-comment。'''
        self.assertEqual(self.bar.math_inline_button.get_action_name(),
                         'win.insert-before-after')
        self.assertEqual(
            list(self.bar.math_inline_button.get_action_target_value().unpack()),
            ['$ ', ' $'])
        self.assertEqual(self.bar.comment_button.get_action_name(),
                         'win.toggle-comment')

    def test_primary_dropdowns_carry_their_own_models(self):
        '''四个一级下拉的内容来自各自的构建器，而不是同一个混合菜单。'''
        self.assertEqual(
            count_menu_items(self.bar.sectioning_button.get_menu_model()), 14)
        self.assertEqual(
            count_menu_items(self.bar.crossref_button.get_menu_model()), 5)
        for button in (self.bar.sectioning_button, self.bar.crossref_button,
                       self.bar.bibliography_button, self.bar.list_button):
            model = button.get_menu_model()
            self.assertIsNotNone(model)
            self.assertGreater(count_menu_items(model), 0)

    def test_more_button_follows_the_primary_group(self):
        '''三点按钮紧跟左侧按钮组，最右端只留查找 / 构建日志。

        位置是设计的一部分：三点按钮是「这组放不下的都在这儿」，贴着被收起
        的那一组末尾；若被挪到整条栏最右，会和查找 / 构建日志混成一组，
        语义变成「全局更多」，也与「收起主栏按钮」的用途脱节。
        '''
        children = []
        child = self.bar.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        self.assertEqual(children,
                         [self.bar.left_box, self.bar.button_more,
                          self.bar._spacer, self.bar.right_box])

        right_buttons = []
        child = self.bar.right_box.get_first_child()
        while child is not None:
            right_buttons.append(child)
            child = child.get_next_sibling()
        self.assertEqual(right_buttons,
                         [self.bar.button_search, self.bar.button_build_log])

    def test_more_button_holds_overflow_and_low_frequency_submenus(self):
        '''「更多」= 动态收起段 + 低频子菜单段；后者恒有 6 个子菜单。'''
        more_model = self.bar.button_more.get_menu_model()
        self.assertIsNotNone(more_model)
        self.assertEqual(self.bar._overflow_model.get_n_items(), 0,
                         '宽窗口下不应有被收起的按钮')
        self.assertEqual(self.bar._static_model.get_n_items(), 6)
        # 按钮上的模型 = 两段（GMenu 把每个 section 记成一项，故这里数的是
        # section 数而不是条目数）。
        self.assertEqual(more_model.get_n_items(), 2)
        self.assertIs(more_model.get_item_link(0, Gio.MENU_LINK_SECTION),
                      self.bar._overflow_model)
        self.assertIs(more_model.get_item_link(1, Gio.MENU_LINK_SECTION),
                      self.bar._static_model)

        labels = []
        for index in range(self.bar._static_model.get_n_items()):
            label = self.bar._static_model.get_item_attribute_value(
                index, Gio.MENU_ATTRIBUTE_LABEL, None)
            labels.append(label.get_string() if label is not None else None)
            submenu = self.bar._static_model.get_item_link(
                index, Gio.MENU_LINK_SUBMENU)
            self.assertIsNotNone(submenu)
            self.assertGreater(submenu.get_n_items(), 0)
        self.assertEqual(
            labels,
            ['Document', 'Beamer', 'Objects', 'Text', 'Math', 'Quotes'])


if __name__ == '__main__':
    unittest.main()
