#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF diff 改动编号角标：编号、当前项压暗与点击跳转。'''

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE_PATH = ROOT / 'setzer/document/preview/preview_diff_badges.py'
SOURCE = SOURCE_PATH.read_text(encoding='utf-8')

METHODS = ['_update_current_states', '_clear_buttons',
           'hit_test']


def load():
    tree = ast.parse(SOURCE)
    namespace = {'_DIMMED_CLASS': 'diff-badge-dimmed'}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'badge_entry':
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(SOURCE_PATH), 'exec'), namespace)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'PreviewDiffBadges')
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in METHODS:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(SOURCE_PATH), 'exec'), namespace)
    return namespace


NS = load()


class FakeButton:

    def __init__(self, label=''):
        self.label = label
        self.css_classes = set()
        self.parent = None

    def add_css_class(self, name):
        self.css_classes.add(name)

    def remove_css_class(self, name):
        self.css_classes.discard(name)

    def get_parent(self):
        return self.parent

    def unparent(self):
        self.parent = None


class FakePreview:

    def __init__(self):
        self.diff_change_index = None
        self.jump_calls = []

    def jump_to_diff_change(self, index):
        self.jump_calls.append(index)
        return True


class FakeLayer:

    def __init__(self):
        self.preview = FakePreview()
        self._buttons = dict()
        self._index_by_button = dict()
        self._hit_markers = list()
        self._shutdown = False


for _name, _fn in NS.items():
    if _name in METHODS:
        setattr(FakeLayer, _name, _fn)


class BadgeEntryTest(unittest.TestCase):

    def test_uses_compare_change_number_and_top_left_anchor(self):
        rectangle = {'page': 2, 'h': 10, 'v': 40, 'width': 30,
                     'height': 8, 'kind': 'add', 'n': 7,
                     'block_id': 'block-7'}
        entry = NS['badge_entry'](rectangle, 0)
        self.assertEqual(entry['text'], '7')
        self.assertEqual(entry['key'], 'block-7')
        self.assertEqual(entry['index'], 0)
        self.assertEqual(entry['page'], 1)
        # 左上角 = (h, v - height)，top-down points（与 AI 批注同一锚点）
        self.assertEqual(entry['rect'], (10, 32))

    def test_falls_back_to_visible_index_without_change_number(self):
        rectangle = {'page': 1, 'h': 0, 'v': 20, 'width': 10,
                     'height': 5, 'n': None}
        entry = NS['badge_entry'](rectangle, 2)
        self.assertEqual(entry['text'], '3')
        self.assertEqual(entry['key'], ('idx', 2))
        self.assertEqual(entry['page'], 0)


def make_layer():
    layer = FakeLayer()
    first, second, third = FakeButton(), FakeButton(), FakeButton()
    layer._index_by_button = {
        first: 0, second: 1, third: 2,
    }
    return layer, (first, second, third)


class CurrentStateTest(unittest.TestCase):

    def _layer(self):
        return make_layer()

    def test_only_current_badge_keeps_normal_colour(self):
        layer, (first, second, third) = self._layer()
        layer.preview.diff_change_index = 1
        layer._update_current_states()
        self.assertIn('diff-badge-dimmed', first.css_classes)
        self.assertNotIn('diff-badge-dimmed', second.css_classes)
        self.assertIn('diff-badge-dimmed', third.css_classes)

    def test_invalid_index_treats_first_as_current(self):
        layer, (first, second, third) = self._layer()
        layer.preview.diff_change_index = None
        layer._update_current_states()
        self.assertNotIn('diff-badge-dimmed', first.css_classes)
        self.assertIn('diff-badge-dimmed', second.css_classes)


class HitTest(unittest.TestCase):

    def _layer(self):
        layer, _buttons = make_layer()
        layer._hit_markers = [
            {'index': 1, 'text': '7', 'canvas_rect': (10, 20, 20, 20)},
            {'index': 2, 'text': '9', 'canvas_rect': (14, 24, 20, 20)},
        ]
        layer.preview.showing_diff_pdf = True
        return layer

    def test_hit_returns_topmost_marker_and_index(self):
        layer = self._layer()
        marker = layer.hit_test(15, 25)
        self.assertIsNotNone(marker)
        self.assertEqual(marker['index'], 2)

    def test_hit_outside_returns_none(self):
        layer = self._layer()
        self.assertIsNone(layer.hit_test(5, 5))

    def test_outside_diff_view_ignores_markers(self):
        layer = self._layer()
        layer.preview.showing_diff_pdf = False
        self.assertIsNone(layer.hit_test(15, 25))


class WiringGuardTest(unittest.TestCase):

    def test_badges_follow_visible_diff_rectangles_and_layout(self):
        self.assertIn('visible_diff_rectangles()', SOURCE)
        self.assertIn("if not getattr(preview, 'showing_diff_pdf', False):",
                      SOURCE)
        self.assertIn('annotation_geometry.layout_badges(', SOURCE)
        self.assertIn("add_css_class('preview-diff-badge')", SOURCE)
        self.assertIn('set_can_target(False)', SOURCE)

    def test_controller_handles_badge_click_before_selection(self):
        controller = (ROOT / 'setzer/document/preview/preview_controller.py'
                      ).read_text(encoding='utf-8')
        self.assertIn('def _diff_badge_at', controller)
        press = controller.index('def on_primary_button_press')
        release = controller.index('def on_primary_button_release')
        block = controller[press:release]
        badge = block.index('_diff_badge_at')
        selection = block.index('begin_text_selection')
        self.assertLess(badge, selection)
        self.assertIn('jump_to_diff_change', block)

    def test_preview_owns_and_shuts_down_badge_layer(self):
        source = (ROOT / 'setzer/document/preview/preview.py').read_text(
            encoding='utf-8')
        self.assertIn('preview_diff_badges.PreviewDiffBadges(self)', source)
        self.assertIn('self.diff_badges.shutdown()', source)

    def test_dimmed_badge_uses_dim_token(self):
        css = (ROOT / 'data/resources/style_gtk.css').read_text(
            encoding='utf-8')
        self.assertIn('.preview-diff-badge.diff-badge-dimmed', css)
        self.assertIn('var(--setzer-opacity-dim)', css)


if __name__ == '__main__':
    unittest.main()