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

'''Build Log 搜索栏收起时清空过滤的回归测试（gi-free）。

复现缺陷：搜索文本实时写入 presenter.search_text，但 Esc / 收起按钮只
隐藏搜索栏，隐藏的搜索词仍继续裁剪列表。修复后所有收起路径（统一表现为
search_button.active 置 False）都应清空 entry 并解除过滤。
'''

import ast
import os
import sys
import unittest
from types import MethodType, SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

CONTROLLER_SRC = os.path.join(
    REPO, 'setzer', 'workspace', 'build_log', 'build_log_controller.py')


def _load_controller_methods(names):
    with open(CONTROLLER_SRC, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)
               and node.name == 'BuildLogPanelController')
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'_': lambda text: text}
    exec(compile(ast.Module(body=selected, type_ignores=[]),
                 CONTROLLER_SRC, 'exec'), namespace)
    return {name: namespace[name] for name in names}


class FakeSearchEntry:
    '''模拟 Gtk.SearchEntry：set_text 触发 changed，联动 presenter。'''

    def __init__(self):
        self.text = ''
        self.on_changed = []

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text
        for callback in self.on_changed:
            callback(self)


class FakeSearchButton:
    '''模拟 Gtk.ToggleButton：set_active 触发 notify::active。'''

    def __init__(self):
        self.active = False
        self.on_active = []

    def get_active(self):
        return self.active

    def set_active(self, active):
        self.active = active
        for callback in self.on_active:
            callback(self, None)


class SearchCollapseTest(unittest.TestCase):

    def setUp(self):
        self.entry = FakeSearchEntry()
        self.button = FakeSearchButton()
        self.presenter = SimpleNamespace(search_text='')
        self.set_calls = []

        def set_search_text(text):
            self.presenter.search_text = text.lower()
            self.set_calls.append(text)
        self.presenter.set_search_text = set_search_text

        methods = _load_controller_methods(
            {'on_search_changed', 'on_search_button_active', 'on_stop_search'})
        self.controller = SimpleNamespace(
            presenter=self.presenter,
            view=SimpleNamespace(search_entry=self.entry,
                                 search_button=self.button),
        )
        # 按 __init__ 的信号接线：changed → on_search_changed，
        # notify::active → on_search_button_active。
        self.entry.on_changed.append(
            MethodType(methods['on_search_changed'], self.controller))
        self.button.on_active.append(
            MethodType(methods['on_search_button_active'], self.controller))
        self.controller.on_stop_search = MethodType(
            methods['on_stop_search'], self.controller)

    def _type(self, text):
        '''模拟用户在展开的搜索栏里输入并激活过滤。'''
        self.button.set_active(True)
        self.entry.set_text(text)

    def test_collapse_clears_filter(self):
        self._type('Overfull')
        self.assertEqual(self.presenter.search_text, 'overfull')
        # 点 toggle 按钮收起：过滤必须解除，否则列表被隐藏条件裁剪。
        self.button.set_active(False)
        self.assertEqual(self.entry.text, '')
        self.assertEqual(self.presenter.search_text, '')

    def test_esc_in_entry_clears_filter(self):
        self._type('undefined')
        # Esc 在搜索框内：stop-search → on_stop_search 收起按钮 → 同上链路。
        self.controller.on_stop_search(self.entry)
        self.assertFalse(self.button.active)
        self.assertEqual(self.entry.text, '')
        self.assertEqual(self.presenter.search_text, '')

    def test_collapse_without_text_does_not_repopulate(self):
        self.button.set_active(True)
        self.button.set_active(False)
        self.set_calls.clear()
        # 展开但未输入时收起，不应触发任何过滤变更。
        self.button.set_active(False)
        self.assertEqual(self.set_calls, [])

    def test_expand_keeps_cleared_entry_empty(self):
        self._type('foo')
        self.button.set_active(False)
        self.set_calls.clear()
        self.button.set_active(True)
        # 重新展开时应是干净的空搜索框，而不是恢复隐藏过滤词。
        self.assertEqual(self.entry.text, '')
        self.assertEqual(self.set_calls, [])


if __name__ == '__main__':
    unittest.main()
