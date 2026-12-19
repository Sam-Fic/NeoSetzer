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

'''Build Log 过滤器生效指示的回归测试（gi-free）。

复现缺陷：文件 / 类型 / 行号范围 / 三种类型开关在 popover 收起后仍持续
裁剪列表，但 filter 按钮恒为 flat，列表被裁到空态时用户看不到过滤来源。
约定是保留条件（用户刻意设置）+ 让生效可见：非默认过滤时按钮脱离 flat，
默认状态保持 flat；popover 关闭只弹起按下态，不改样式也不清空条件。
'''

import ast
import os
import sys
import unittest
from types import MethodType, SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

PRESENTER_SRC = os.path.join(
    REPO, 'setzer', 'workspace', 'build_log', 'build_log_presenter.py')
VIEW_SRC = os.path.join(
    REPO, 'setzer', 'workspace', 'build_log', 'build_log_panel_viewgtk.py')

ALL_TYPES = {'Error', 'Warning', 'Badbox'}
DEFAULT_MAX = 999999


def _load_methods(src, class_name, names):
    with open(src, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = names - {node.name for node in selected}
    if missing:
        raise AssertionError(f'methods not found in {class_name}: {sorted(missing)}')
    namespace = {'_': lambda text: text}
    exec(compile(ast.Module(body=selected, type_ignores=[]), src, 'exec'), namespace)
    return {name: namespace[name] for name in names}


class FakeStringList:
    '''模拟 Gtk.StringList：只用到遍历取字符串。'''

    def __init__(self, strings):
        self.strings = strings

    def get_n_items(self):
        return len(self.strings)

    def get_string(self, index):
        return self.strings[index]


class FakeComboRow:
    '''模拟 Adw.ComboRow：set_selected 只记索引，不反向触发信号。'''

    def __init__(self, strings):
        self.model = FakeStringList(strings)
        self.selected = 0

    def get_model(self):
        return self.model

    def set_selected(self, index):
        self.selected = index


class FakeFilterButton:
    '''模拟 Gtk.ToggleButton：记录 css class 与按下态。'''

    def __init__(self):
        self.css_classes = ['flat']
        self.active = True

    def add_css_class(self, name):
        if name not in self.css_classes:
            self.css_classes.append(name)

    def remove_css_class(self, name):
        if name in self.css_classes:
            self.css_classes.remove(name)

    def set_active(self, active):
        self.active = active


class FilterIndicatorTest(unittest.TestCase):

    def setUp(self):
        self.button = FakeFilterButton()
        self.view = SimpleNamespace(
            filter_button=self.button,
            filter_popover=SimpleNamespace(popdown=lambda: None),
            file_combo=FakeComboRow(['All', 'main.tex']),
            type_combo=FakeComboRow(['All', 'Syntax error']),
            set_selected_types=lambda types: None,
        )
        view_methods = _load_methods(
            VIEW_SRC, 'BuildLogPanelView',
            {'set_filter_active', '_on_filter_popover_closed'})
        self.view.set_filter_active = MethodType(
            view_methods['set_filter_active'], self.view)
        self.view._on_filter_popover_closed = MethodType(
            view_methods['_on_filter_popover_closed'], self.view)

        presenter_methods = _load_methods(
            PRESENTER_SRC, 'BuildLogPanelPresenter',
            {'set_filter_values', '_is_filter_active', '_sync_filter_indicator',
             '_restore_filter_selection', '_find_combo_row_index'})
        self.repopulate_calls = 0
        self.presenter = SimpleNamespace(
            view=self.view,
            file_filter=None,
            type_filter=None,
            line_min=0,
            line_max=DEFAULT_MAX,
            visible_types_filter=set(ALL_TYPES),
            _updating_filters=False,
            ALL_TYPES=ALL_TYPES,
        )
        for name, func in presenter_methods.items():
            setattr(self.presenter, name, MethodType(func, self.presenter))

        def populate():
            self.repopulate_calls += 1
        self.presenter.populate = populate

    def _apply(self, **overrides):
        '''模拟一次 popover 内的用户改动（走 controller 的同一条写入路径）。'''
        values = {'file_filter': 'All', 'type_filter': 'All',
                  'line_min': 0, 'line_max': DEFAULT_MAX,
                  'visible_types': set(ALL_TYPES)}
        values.update(overrides)
        self.presenter.set_filter_values(
            values['file_filter'], values['type_filter'], values['line_min'],
            values['line_max'], values['visible_types'])

    def test_defaults_keep_button_flat(self):
        self.assertFalse(self.presenter._is_filter_active())
        self._apply()
        self.assertIn('flat', self.button.css_classes)

    def test_each_deviation_raises_button(self):
        cases = (
            {'file_filter': 'main.tex'},
            {'type_filter': 'Syntax error'},
            {'line_min': 12},
            {'line_max': 480},
            {'visible_types': {'Error', 'Warning'}},
        )
        for overrides in cases:
            with self.subTest(**overrides):
                self.button.css_classes = ['flat']
                self._apply(**overrides)
                self.assertNotIn('flat', self.button.css_classes)

    def test_clearing_filter_restores_flat(self):
        self._apply(file_filter='main.tex')
        self._apply(file_filter='All')
        self.assertIn('flat', self.button.css_classes)

    def test_popover_close_keeps_condition_and_indicator(self):
        self._apply(type_filter='Syntax error')
        # 关闭弹层：只弹起按下态，既不清条件也不撤样式。
        self.view._on_filter_popover_closed(self.view.filter_popover)
        self.assertFalse(self.button.active)
        self.assertNotIn('flat', self.button.css_classes)
        self.assertEqual(self.presenter.type_filter, 'Syntax error')

    def test_option_disappearing_resets_indicator(self):
        self._apply(file_filter='main.tex')
        self.assertNotIn('flat', self.button.css_classes)
        # 重建下拉后原选项不再存在（换文档 / 日志重解析）：presenter 退回
        # All，指示必须同步回到 flat，否则按钮谎称仍在过滤。
        self.view.file_combo = FakeComboRow(['All', 'other.tex'])
        self.presenter._restore_filter_selection('main.tex', None)
        self.assertEqual(self.presenter.file_filter, 'All')
        self.assertIn('flat', self.button.css_classes)

    def test_suppressed_rebuild_does_not_touch_indicator(self):
        self.presenter._updating_filters = True
        self._apply(file_filter='main.tex')
        # model 重建期间的信号被早退：既不写值也不刷样式。
        self.assertIsNone(self.presenter.file_filter)
        self.assertIn('flat', self.button.css_classes)
        self.assertEqual(self.repopulate_calls, 0)


if __name__ == '__main__':
    unittest.main()
