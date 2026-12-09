#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Log 按钮的构建着色：error 红 / warnings-only 黄（issue #10）。

红黄都读 build_system 计数而不是事件字符串：计数是本轮构建的最终值，
中止/自愈的 '' 事件不清色，状态天然挂到下一次构建结果改写为止。
shortcutsbar 与 headerbar 孪生按钮共享同一口径。
'''

import ast
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SHORTCUTS = 'setzer/workspace/shortcutsbar/shortcutsbar.py'
HEADERBAR = 'setzer/workspace/headerbar/headerbar.py'
CSS = 'data/resources/style_gtk.css'


def load_method(rel_path, class_name, method_name):
    source = ROOT / rel_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
    return ns[method_name]


class TintLogicTest(unittest.TestCase):
    """_refresh_build_log_error_style 的三分支（两边各自跑一遍）。"""

    widgets = (
        (SHORTCUTS, 'ShortcutsBar', 'button_build_log', '_clear_build_log_error_style'),
        (HEADERBAR, 'HeaderBar', 'build_log_toggle', '_clear_build_log_toggle_error_style'),
    )

    def document(self, errors, warnings):
        doc = mock.Mock()
        doc.is_buildable_document.return_value = True
        doc.build_system.get_error_count.return_value = errors
        doc.build_system.get_warning_count.return_value = warnings
        return doc

    def tint(self, rel_path, class_name, widget_name, document):
        refresh = load_method(rel_path, class_name, '_refresh_build_log_error_style')
        obj = mock.Mock()
        refresh(obj, document)
        return obj, getattr(obj.view, widget_name)

    def test_error_wins_over_warning(self):
        for rel_path, class_name, widget, _clear in self.widgets:
            _obj, button = self.tint(rel_path, class_name, widget, self.document(2, 3))
            button.add_css_class.assert_called_once_with('build-log-error')
            button.remove_css_class.assert_called_with('build-log-warning')

    def test_warnings_only_amber(self):
        for rel_path, class_name, widget, _clear in self.widgets:
            _obj, button = self.tint(rel_path, class_name, widget, self.document(0, 3))
            button.add_css_class.assert_called_once_with('build-log-warning')
            button.remove_css_class.assert_called_with('build-log-error')

    def test_clean_build_clears_both(self):
        for rel_path, class_name, widget, clear in self.widgets:
            obj, button = self.tint(rel_path, class_name, widget, self.document(0, 0))
            button.add_css_class.assert_not_called()
            getattr(obj, clear).assert_called_once()

    def test_unbuildable_document_clears(self):
        doc = mock.Mock()
        doc.is_buildable_document.return_value = False
        for rel_path, class_name, widget, clear in self.widgets:
            obj, button = self.tint(rel_path, class_name, widget, doc)
            button.add_css_class.assert_not_called()
            getattr(obj, clear).assert_called_once()


class EventRoutingTest(unittest.TestCase):

    def test_on_build_state_rereads_counts(self):
        '''事件入口不许再看 message 字符串加红——'' 事件会误清红，破坏
        "挂到下次构建为止"的语义。'''
        for rel_path in (SHORTCUTS, HEADERBAR):
            source = (ROOT / rel_path).read_text(encoding='utf-8')
            block = source[source.index('def on_build_state'):]
            block = block[:block.index('def ', 10)]
            self.assertIn('_refresh_build_log_error_style', block)
            self.assertNotIn("if message == 'error'", block)


class CssTest(unittest.TestCase):

    def test_warning_class_uses_libadwaita_token(self):
        css = (ROOT / CSS).read_text(encoding='utf-8')
        block = css[css.index('.build-log-warning'):]
        self.assertIn('color: @warning_color;', block[:200])


if __name__ == '__main__':
    unittest.main()
