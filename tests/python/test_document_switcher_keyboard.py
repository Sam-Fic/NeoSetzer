#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''文档切换器的搜索框键盘流转与可用行契约（不依赖 GTK 显示）。

键盘控制器只能挂在搜索框：挂到整个 Adw.PreferencesDialog 时，CAPTURE 阶段
的 Enter 会抢走 Cancel、Clear All、Pin/Remove 和行内关闭按钮的激活动作。
此外，不可用的根操作行不能进入方向键序列，行顺序必须与页面实际顺序一致。
'''

import ast
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/popovers/document_switcher/document_switcher_viewgtk.py'
METHOD_NAMES = {
    'on_key_pressed',
    'activate_selected',
    'select_relative',
    'select_index',
    'select_row',
    'clear_selection',
    '_row_listbox',
    '_on_row_selected',
    'refresh_selection_rows',
}


class FakeListBox:

    def __init__(self):
        self.selected = None
        self.css_classes = []
        self.connected = []
        self.selection_handler = None

    def select_row(self, row):
        self.selected = row
        if self.selection_handler is not None:
            self.selection_handler(self, row)

    def unselect_all(self):
        self.selected = None

    def add_css_class(self, name):
        self.css_classes.append(name)

    def connect(self, signal_name, handler):
        self.connected.append((signal_name, handler))
        if signal_name == 'row-selected':
            self.selection_handler = handler


class FakeRow:

    def __init__(self, listbox, sensitive=True, visible=True):
        self.listbox = listbox
        self.sensitive = sensitive
        self.visible = visible
        self.activated = 0

    def get_parent(self):
        return self.listbox

    def get_sensitive(self):
        return self.sensitive

    def get_visible(self):
        return self.visible

    def emit(self, signal_name):
        if signal_name == 'activated':
            self.activated += 1


class FakeGroup:

    def __init__(self, visible):
        self.visible = visible

    def get_visible(self):
        return self.visible


def load_keyboard_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'DocumentSwitcherView')
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef)
               and node.name in METHOD_NAMES]
    missing = METHOD_NAMES - {node.name for node in methods}
    if missing:
        raise AssertionError('missing methods: ' + ', '.join(sorted(missing)))
    namespace = {
        'Gtk': types.SimpleNamespace(ListBox=FakeListBox),
        'Gdk': types.SimpleNamespace(
            KEY_Down=65364, KEY_Up=65362,
            KEY_Return=65293, KEY_KP_Enter=65421),
        'Adw': types.SimpleNamespace(ActionRow=object),
    }
    source = SOURCE.read_text(encoding='utf-8')
    exec(compile(ast.Module(body=methods, type_ignores=[]),
                 str(SOURCE), 'exec'), namespace)
    return namespace, source, tree, cls


class DocumentSwitcherKeyboardTest(unittest.TestCase):

    def setUp(self):
        namespace, self.source, self.tree, self.cls = load_keyboard_methods()
        self.namespace = namespace
        self.view = types.SimpleNamespace()
        for name in METHOD_NAMES:
            setattr(self.view, name,
                    types.MethodType(namespace[name], self.view))

        self.listboxes = [FakeListBox() for _ in range(5)]
        self.open_row = FakeRow(self.listboxes[0])
        self.recent_row = FakeRow(self.listboxes[1])
        self.set_root_row = FakeRow(self.listboxes[2], sensitive=False)
        self.unset_root_row = FakeRow(self.listboxes[2])
        self.other_row = FakeRow(self.listboxes[3])

        self.view.root_group = FakeGroup(True)
        self.view.recent_group = FakeGroup(True)
        self.view.other_group = FakeGroup(True)
        self.view.open_rows = [self.open_row]
        self.view.recent_rows = [self.recent_row]
        self.view.set_root_document_row = self.set_root_row
        self.view.unset_root_document_row = self.unset_root_row
        self.view.other_documents_row = self.other_row
        self.view._wired_listboxes = set()
        self.view._selected_row = None
        self.view.ime_preedit = types.SimpleNamespace(is_composing=False)

    def refresh(self):
        self.view.refresh_selection_rows()

    def test_key_controller_is_scoped_to_search_entry(self):
        init = next(node for node in self.cls.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == '__init__')
        adds = []
        for node in ast.walk(init):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'add_controller'
                    and len(node.args) == 1
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == 'key_controller'
                    and isinstance(node.func.value, ast.Attribute)):
                continue
            adds.append(ast.unparse(node.func.value))
        self.assertEqual(adds, ['self.search_entry'])

    def test_rows_follow_visual_order_and_first_document_is_selected(self):
        self.set_root_row.sensitive = True
        self.refresh()
        self.assertEqual(self.view.selectable_rows, [
            self.open_row, self.recent_row, self.set_root_row,
            self.unset_root_row, self.other_row])
        self.assertIs(self.view._selected_row, self.open_row)

    def test_insensitive_root_action_is_skipped(self):
        self.refresh()
        self.assertNotIn(self.set_root_row, self.view.selectable_rows)
        self.assertIn(self.unset_root_row, self.view.selectable_rows)

    def test_hidden_recent_group_rows_are_skipped(self):
        self.view.recent_group = FakeGroup(False)
        self.refresh()
        self.assertNotIn(self.recent_row, self.view.selectable_rows)

    def test_enter_activates_selected_row(self):
        self.refresh()
        handled = self.view.on_key_pressed(
            None, self.namespace['Gdk'].KEY_Return, 0, 0)
        self.assertTrue(handled)
        self.assertEqual(self.open_row.activated, 1)

    def test_enter_does_not_emit_on_insensitive_row(self):
        self.view._selected_row = self.set_root_row
        handled = self.view.activate_selected()
        self.assertFalse(handled)
        self.assertEqual(self.set_root_row.activated, 0)

    def test_composing_keys_yield_to_the_im(self):
        self.refresh()
        self.view.ime_preedit.is_composing = True
        initial = self.view._selected_row

        for keyval in (self.namespace['Gdk'].KEY_Return,
                       self.namespace['Gdk'].KEY_KP_Enter,
                       self.namespace['Gdk'].KEY_Down,
                       self.namespace['Gdk'].KEY_Up):
            with self.subTest(keyval=keyval):
                self.assertFalse(self.view.on_key_pressed(None, keyval, 0, 0))

        self.assertEqual(self.open_row.activated, 0)
        self.assertIs(self.view._selected_row, initial)

    def test_down_moves_through_available_rows(self):
        self.refresh()
        handled = self.view.on_key_pressed(
            None, self.namespace['Gdk'].KEY_Down, 0, 0)
        self.assertTrue(handled)
        self.assertIs(self.view._selected_row, self.recent_row)


if __name__ == '__main__':
    unittest.main()
