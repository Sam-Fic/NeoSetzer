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

'''view_switcher helper 与迁移后的切换器行为测试。

- `set_page_tooltip` 在真实 `Adw.InlineViewSwitcher` 上按页面名命中内部按钮，
  写入 tooltip 与无障碍名；隐藏页（`set_visible(False)`）仍占按钮序号。
- 结构不符的假对象上 helper 防御式返回，不抛异常（无头环境也能跑）。
- `DocumentStructurePage` 按 `SUBVIEW_OPTIONS` 顺序注册后默认页为
  `structure`，`scroll_next_section` / `scroll_prev_section` 按该顺序循环。
'''

import builtins
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

from setzer.helpers import view_switcher

try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, Gtk
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    Adw = None
    Gdk = None
    Gtk = None
    gtk_ready = False


class _FakeButton:
    '''带 get_label / update_property 的按钮子件替身。'''

    def __init__(self):
        self.tooltip = None
        self.props = {}

    def set_tooltip_text(self, text):
        self.tooltip = text

    def get_label(self):
        return ''

    def update_property(self, prop, values):
        self.props[prop] = values


class _FakeSeparator:
    '''分隔线替身：没有 get_label / update_property，遍历时应跳过。'''

    def get_label(self):
        return None


class _FakeGroup:
    def __init__(self, children):
        for index, child in enumerate(children):
            child.get_next_sibling = (
                lambda index=index: children[index + 1]
                if index + 1 < len(children) else None)
        self._children = children

    def get_first_child(self):
        return self._children[0] if self._children else None

    def get_n_toggles(self):
        return sum(1 for child in self._children
                   if isinstance(child, _FakeButton))


class _FakePage:
    def __init__(self, name):
        self._name = name

    def get_name(self):
        return self._name

    def get_visible(self):
        return True


class _FakeStack:
    def __init__(self, names):
        children = [SimpleNamespace(name=name) for name in names]
        for index, child in enumerate(children):
            child.get_next_sibling = (
                lambda index=index: children[index + 1]
                if index + 1 < len(children) else None)
        self._children = children
        self._pages = {id(child): _FakePage(child.name) for child in children}

    def get_first_child(self):
        return self._children[0] if self._children else None

    def get_page(self, child):
        return self._pages.get(id(child))


class _FakeSwitcher:
    def __init__(self, group):
        self._group = group

    def get_first_child(self):
        return self._group


class ViewSwitcherHelperHeadlessTest(unittest.TestCase):

    def test_missing_structure_returns_defensively(self):
        self.assertIsNone(view_switcher.get_page_button(None, None, 'x'))
        self.assertIsNone(view_switcher.get_page_button(
            SimpleNamespace(get_first_child=lambda: None), None, 'x'))
        self.assertFalse(view_switcher.set_page_tooltip(
            SimpleNamespace(), None, 'x', 'tip'))

    def test_sets_tooltip_on_matching_button_and_skips_separator(self):
        buttons = [_FakeButton(), _FakeSeparator(), _FakeButton()]
        group = _FakeGroup(buttons)
        stack = _FakeStack(['first', 'second'])
        switcher = _FakeSwitcher(group)
        with mock.patch.object(view_switcher.a11y, 'label_widget') as label:
            self.assertTrue(view_switcher.set_page_tooltip(
                switcher, stack, 'second', 'Second tip'))
        self.assertIs(
            buttons[2], view_switcher.get_page_button(switcher, stack, 'second'))
        self.assertEqual(buttons[2].tooltip, 'Second tip')
        label.assert_called_once_with(buttons[2], 'Second tip')
        self.assertIsNone(buttons[0].tooltip)
        self.assertIsNone(
            view_switcher.get_page_button(switcher, stack, 'missing'))

    def test_index_beyond_button_count_returns_none(self):
        group = _FakeGroup([_FakeButton()])
        stack = _FakeStack(['first', 'second'])
        switcher = _FakeSwitcher(group)
        self.assertIsNone(
            view_switcher.get_page_button(switcher, stack, 'second'))
        self.assertFalse(view_switcher.set_page_tooltip(
            switcher, stack, 'second', 'x'))


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ViewSwitcherHelperDisplayTest(unittest.TestCase):

    def _make_switcher(self, names):
        stack = Adw.ViewStack()
        children = {}
        for name in names:
            child = Gtk.Box()
            children[name] = child
            stack.add_titled_with_icon(child, name, name, 'image-x-generic-symbolic')
        switcher = Adw.InlineViewSwitcher()
        switcher.set_display_mode(Adw.InlineViewSwitcherDisplayMode.ICONS)
        switcher.set_stack(stack)
        return stack, switcher, children

    def test_tooltip_lands_on_internal_button_and_survives_hidden_page(self):
        stack, switcher, children = self._make_switcher(
            ['first', 'second', 'third'])
        self.assertTrue(view_switcher.set_page_tooltip(
            switcher, stack, 'third', 'Third tip'))
        button = view_switcher.get_page_button(switcher, stack, 'third')
        self.assertIsNotNone(button)
        self.assertEqual(button.get_tooltip_text(), 'Third tip')
        # 隐藏首页后 libadwaita 会移除其按钮并重建其余按钮（已设 tooltip
        # 被清掉）：序号只按可见页计算，隐藏页本身不再有按钮，调用方需重设。
        stack.get_page(children['first']).set_visible(False)
        self.assertIsNone(
            view_switcher.get_page_button(switcher, stack, 'first'))
        self.assertTrue(view_switcher.set_page_tooltip(
            switcher, stack, 'third', 'Updated tip'))
        self.assertEqual(
            view_switcher.get_page_button(switcher, stack, 'third').get_tooltip_text(),
            'Updated tip')
        self.assertTrue(view_switcher.set_page_tooltip(
            switcher, stack, 'second', 'Second tip'))
        self.assertEqual(
            view_switcher.get_page_button(switcher, stack, 'second').get_tooltip_text(),
            'Second tip')
        self.assertIsNone(
            view_switcher.get_page_button(switcher, stack, 'missing'))


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DocumentStructureSwitcherTest(unittest.TestCase):

    def _make_page(self):
        from setzer.workspace.sidebar.document_structure_page.document_structure_page import (
            DocumentStructurePage, SUBVIEW_OPTIONS)
        page = DocumentStructurePage()
        # 按 sidebar.py 的注册顺序（与 SUBVIEW_OPTIONS 一致）添加子页。
        for name, _icon, label in SUBVIEW_OPTIONS:
            page.add_section(name, label, Gtk.Box())
        return page, SUBVIEW_OPTIONS

    def test_default_page_and_cycle_order_follow_subview_options(self):
        page, options = self._make_page()
        names = [option[0] for option in options]
        self.assertEqual(page.view_stack.get_visible_child_name(), names[0])
        self.assertIs(page.subview_switch_group.get_stack(), page.view_stack)
        # 档位顺序与页面注册顺序一致
        child = page.view_stack.get_first_child()
        page_names = []
        while child is not None:
            page_names.append(page.view_stack.get_page(child).get_name())
            child = child.get_next_sibling()
        self.assertEqual(page_names, names)
        # 每注册一页都会重建按钮：先注册页的 tooltip 也应被补回。
        first_button = view_switcher.get_page_button(
            page.subview_switch_group, page.view_stack, names[0])
        self.assertIsNotNone(first_button)
        self.assertEqual(first_button.get_tooltip_text(), 'Document Structure')
        for expected in names[1:]:
            page.scroll_next_section()
            self.assertEqual(
                page.view_stack.get_visible_child_name(), expected)
        page.scroll_next_section()
        self.assertEqual(page.view_stack.get_visible_child_name(), names[0])
        page.scroll_prev_section()
        self.assertEqual(page.view_stack.get_visible_child_name(), names[-1])


if __name__ == '__main__':
    unittest.main()
