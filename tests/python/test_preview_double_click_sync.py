#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''双击 PDF 预览跳转源码：手势派发与控制器守卫（无界面 AST 测试）。'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = ROOT / 'setzer/document/preview/preview_controller.py'
PREVIEW = ROOT / 'setzer/document/preview/preview.py'
SCROLLING_WIDGET = ROOT / 'setzer/widgets/scrolling_widget/scrolling_widget.py'
CTRL = 1 << 2


def load_method(path, class_name, name, namespace=None):
    '''取真实方法体，不 import GTK 栈。'''
    namespace = dict(namespace or {})
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == class_name)
    node = next(n for n in cls.body
                if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'),
         namespace)
    return namespace[name]


class GestureDispatchTest(unittest.TestCase):

    def press(self, n_press, state=0):
        gtk = SimpleNamespace(accelerator_get_default_mod_mask=lambda: 0xff)
        method = load_method(SCROLLING_WIDGET, 'ScrollingWidget',
                             'on_primary_button_press', {'Gtk': gtk})
        widget = SimpleNamespace(add_change_code=Mock())
        gesture = SimpleNamespace(get_current_event_state=lambda: state)
        method(widget, gesture, n_press, 10, 20)
        return widget.add_change_code

    def test_single_press_is_unchanged(self):
        self.press(1, CTRL).assert_called_once_with(
            'primary_button_press', (10, 20, CTRL))

    def test_second_press_is_a_double_press(self):
        self.press(2).assert_called_once_with(
            'primary_button_double_press', (10, 20, 0))

    def test_third_press_is_ignored(self):
        self.press(3).assert_not_called()


class DoublePressTest(unittest.TestCase):

    def double_press(self, state=0, annotation=None, badge=None, link=None,
                     change=None, page_point=(0, 1.0, 2.0), **preview):
        calls = Mock()
        fields = dict(layout=object(), area_select_mode=False,
                      showing_diff_pdf=False,
                      page_point_from_doc_offsets=lambda x, y: page_point,
                      cancel_block_snap=calls.cancel_block_snap,
                      init_backward_sync=calls.init_backward_sync)
        fields.update(preview)
        controller = SimpleNamespace(
            preview=SimpleNamespace(**fields),
            _annotation_at=lambda x, y: annotation,
            _diff_badge_at=lambda x, y: badge,
            _get_link_at=lambda x, y: link,
            _diff_change_at=lambda x, y: change)
        method = load_method(CONTROLLER, 'PreviewController',
                             'on_primary_button_double_press')
        self.assertTrue(method(controller, None, (10, 20, state)))
        return [(c[0], c[1]) for c in calls.mock_calls]

    JUMP = [('cancel_block_snap', ()), ('init_backward_sync', (10, 20))]

    def test_jumps_to_source_and_drops_first_click_snap(self):
        self.assertEqual(self.double_press(), self.JUMP)

    def test_jumps_in_diff_view_outside_changes(self):
        self.assertEqual(self.double_press(showing_diff_pdf=True), self.JUMP)

    def test_other_click_targets_keep_their_meaning(self):
        cases = {
            'modifier': dict(state=CTRL),
            'annotation': dict(annotation=object()),
            'badge': dict(badge={'index': 0}),
            'link': dict(link=(None, 'x', 'uri')),
            'diff change': dict(showing_diff_pdf=True, change=object()),
            'area select': dict(area_select_mode=True),
            'outside page': dict(page_point=None),
            'no layout': dict(layout=None),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                self.assertEqual(self.double_press(**kwargs), [])

    def test_controller_connects_the_gesture(self):
        self.assertIn("connect('primary_button_double_press', "
                      "self.on_primary_button_double_press)",
                      CONTROLLER.read_text(encoding='utf-8'))


class CancelBlockSnapTest(unittest.TestCase):

    def test_invalidates_pending_request_and_clears_highlight(self):
        preview = SimpleNamespace(_block_request_id=4,
                                  clear_block_selection=Mock())
        load_method(PREVIEW, 'Preview', 'cancel_block_snap')(preview)
        self.assertEqual(preview._block_request_id, 5)
        preview.clear_block_selection.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
