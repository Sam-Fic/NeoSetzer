#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''搜索/替换历史弹窗的浮层列表契约。

契约：列表是设置页同款的 Adw.PreferencesGroup（内置 boxed-list 卡片），
标题居中，右侧是红色纯图标 Clear 按钮；高度随内容自然收放并由
max_content_height 封顶；弹层打开时焦点落在列表首行而非 Clear 按钮，
避免 Enter 误清空历史。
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
from gi.repository import Adw, Gdk, GLib, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.document.search.search_history_popup import SearchHistoryPopup


def find_listbox(widget):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.ListBox):
            return child
        found = find_listbox(child)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def pump_until(predicate, iterations=400):
    context = GLib.MainContext.default()
    for _ in range(iterations):
        context.iteration(False)
        if predicate():
            return True
    return False


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SearchHistoryPopupScrollTest(unittest.TestCase):

    def setUp(self):
        self.popup = SearchHistoryPopup()

    def tearDown(self):
        if self.popup.get_parent() is not None:
            self.popup.unparent()

    def test_list_is_preferences_group_in_scroller(self):
        group = self.popup._group
        self.assertIsInstance(group, Adw.PreferencesGroup)
        self.assertEqual(group.get_title(), '')
        self.assertIsNone(group.get_header_suffix())

        header = self.popup._header
        self.assertIsInstance(header, Gtk.CenterBox)
        self.assertIs(header.get_center_widget(), self.popup._title_label)
        self.assertEqual(self.popup._title_label.get_label(), 'Search History')
        self.assertTrue(self.popup._title_label.has_css_class('heading'))
        self.assertIs(header.get_end_widget(), self.popup._clear_button)

        scroller = self.popup._scroller
        self.assertIsInstance(scroller, Gtk.ScrolledWindow)
        self.assertEqual(scroller.get_policy()[1], Gtk.PolicyType.AUTOMATIC)
        self.assertTrue(scroller.get_propagate_natural_height())
        self.assertEqual(scroller.get_max_content_height(), 460)

        # ScrolledWindow 先包一层 viewport，group 在 viewport 里。
        viewport = scroller.get_child()
        self.assertIsInstance(viewport, Gtk.Viewport)
        self.assertIs(viewport.get_child(), group)

        # 四周余量留在 viewport 内，boxed-list 卡片投影不被裁切，
        # 顶部同时与标题栏保持间距。
        self.assertEqual(group.get_margin_top(), 6)
        self.assertEqual(group.get_margin_start(), 6)
        self.assertEqual(group.get_margin_end(), 6)
        self.assertEqual(group.get_margin_bottom(), 6)

        # 组内行容器是 settings 页同款的 boxed-list 卡片。
        listbox = find_listbox(group)
        self.assertIsNotNone(listbox)
        self.assertTrue(listbox.has_css_class('boxed-list'))

    def test_populated_list_uses_group_rows(self):
        self.popup.populate(['term %d' % index for index in range(30)])
        self.assertEqual(self.popup.get_size_request(), (400, -1))
        self.assertTrue(self.popup._scroller.get_visible())
        self.assertFalse(self.popup._empty_status.get_visible())
        self.assertIsInstance(self.popup._group.get_row(0), Adw.ActionRow)
        self.assertIsNone(self.popup._group.get_row(30))

    def test_empty_history_hides_list_and_clear(self):
        self.popup.populate([])
        self.assertEqual(self.popup.get_size_request(), (400, -1))
        self.assertFalse(self.popup._scroller.get_visible())
        self.assertIsNone(self.popup._group.get_row(0))
        self.assertFalse(self.popup._clear_button.get_visible())
        self.assertTrue(self.popup._empty_status.get_visible())
        self.assertTrue(self.popup._title_label.get_visible())

    def test_clear_button_is_red_icon_only(self):
        clear_button = self.popup._clear_button
        self.assertEqual(clear_button.get_icon_name(), 'user-trash-symbolic')
        self.assertFalse(clear_button.has_css_class('flat'))
        self.assertTrue(clear_button.has_css_class('destructive-action'))
        self.assertEqual(clear_button.get_tooltip_text(), 'Clear History')

    def test_popup_focuses_first_row_instead_of_clear_button(self):
        window = Gtk.Window()
        anchor = Gtk.Button(label='anchor')
        window.set_child(anchor)
        window.present()
        self.popup.set_parent(anchor)
        self.popup.populate(['alpha', 'beta'])
        try:
            self.assertTrue(pump_until(
                lambda: window.get_mapped() and anchor.get_width() > 0))
            first_row = self.popup._group.get_row(0)
            self.popup.popup()
            self.assertTrue(pump_until(
                lambda: self.popup.get_mapped()
                and window.get_focus() is first_row))
            self.assertIs(window.get_focus(), first_row)
            self.assertIsNot(window.get_focus(), self.popup._clear_button)
        finally:
            self.popup.popdown()
            if self.popup.get_parent() is not None:
                self.popup.unparent()
            window.destroy()
            for _ in range(10):
                GLib.MainContext.default().iteration(False)


if __name__ == '__main__':
    unittest.main()
