#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''源码 gutter 批注角标的无界面 AST 测试。'''

import ast
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_GAP,
    BADGE_HEIGHT,
    BADGE_HORIZONTAL_PADDING,
    BADGE_LINE_NUMBER_GAP,
    BADGE_MIN_WIDTH,
    badge_size,
    rounded_badge_path,
)


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/document/gutter/gutter.py'
METHODS = {
    '_rebuild_annotation_lines', '_annotation_badge_metrics',
    '_annotation_at_widget', 'draw_annotation_badges', 'update_size',
    'get_cursor_area', 'on_button_press', 'on_query_tooltip',
    'on_annotations_changed', 'on_document_change',
    'on_folding_state_changed', '_refresh_idle', '_line_at_widget_y',
    'draw_folding_region', 'draw_bookmark', 'draw_newline_symbol',
    'set_cursor_position',
}


def load_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Gutter')
    namespace = {
        'math': math,
        'Gtk': SimpleNamespace(TextWindowType=SimpleNamespace(WIDGET=1)),
        'Pango': SimpleNamespace(SCALE=1000),
        'FontManager': SimpleNamespace(get_char_width=Mock(return_value=10),
                                       get_line_height=Mock(return_value=20)),
        'badge_size': badge_size, 'rounded_badge_path': rounded_badge_path,
        'is_ai_agent_enabled': is_ai_agent_enabled,
        'NEWLINE_SYMBOL_X_SHIFT': 2, 'NEWLINE_SYMBOL_Y_SHIFT': -1,
    }
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in METHODS:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(SOURCE), 'exec'), namespace)
    return namespace


NS = load_methods()


class FakeSettings:

    def __init__(self, enabled=True):
        self.enabled = enabled

    def get_value(self, section, key):
        return self.enabled


class FakeAnnotationModel:

    def __init__(self, ranges):
        self.annotations = [
            {'id': index + 1, 'number': number}
            for index, number in enumerate(ranges)]
        self.ranges = ranges
        self.tooltips = dict()

    def get_all(self):
        return self.annotations

    def get_number(self, annotation):
        return annotation['number']

    def get_line_range(self, annotation):
        return self.ranges[annotation['id'] - 1]

    def get_tooltip_text(self, annotation):
        return self.tooltips.get(annotation['id'], 'tooltip')


class FakeLayout:

    def __init__(self):
        self.widths = []

    def set_width(self, width):
        self.widths.append(width)

    def set_text(self, text, length):
        self.text = text

    def get_pixel_size(self):
        return len(self.text) * 10, 16

    def get_extents(self):
        return SimpleNamespace(logical_rect=SimpleNamespace(
            width=len(self.text) * 10 * 1000, height=16 * 1000))


class FakeNode:

    def draw(self, ctx):
        ctx.node_draws += 1


class FakeContext:

    def __init__(self):
        self.translations = []
        self.node_draws = 0

    def save(self):
        pass

    def restore(self):
        pass

    def translate(self, x, y):
        self.translations.append((x, y))

    def scale(self, sx, sy):
        pass


class GutterHarness:

    def __init__(self):
        self.model = FakeAnnotationModel([(1, 1), (1, 1)])
        self.gutter = type('Gutter', (), {})()
        for name in METHODS:
            setattr(self.gutter, name,
                    NS[name].__get__(self.gutter, type(self.gutter)))
        self.gutter.settings = FakeSettings()
        self.gutter.document = SimpleNamespace(
            ai_annotations=self.model,
            code_folding=SimpleNamespace(folding_regions={}),
            bookmarks=SimpleNamespace(has_bookmark=lambda line: True))
        self.gutter.source_buffer = SimpleNamespace(
            get_line_count=lambda: 100,
            get_iter_at_line=lambda line: (True, SimpleNamespace(get_line=lambda: line)))
        self.gutter.source_view = SimpleNamespace(
            get_left_margin=lambda: 12,
            get_scale_factor=lambda: 1,
            get_line_at_y=lambda y: SimpleNamespace(
                target_iter=SimpleNamespace(get_line=lambda: 0)),
            get_iter_location=lambda iter_: SimpleNamespace(y=0, height=20),
            window_to_buffer_coords=lambda window, x, y: (x, y),
            get_iter_at_location=lambda x, y: (True, SimpleNamespace(get_line=lambda: 0)))
        self.gutter.adjustment = SimpleNamespace(get_value=lambda: 0)
        self.gutter.cursor_x = None
        self.gutter.cursor_y = None
        self.gutter.drawing_area = SimpleNamespace(
            set_size_request=Mock(), queue_draw=Mock(), set_cursor_from_name=Mock())
        self.gutter.document_view = SimpleNamespace(
            margin=SimpleNamespace(set_size_request=Mock()))
        self.gutter.layout = FakeLayout()
        self.gutter.layout_current = FakeLayout()
        self.gutter.annotation_layout = FakeLayout()
        self.gutter.char_width = 10
        self.gutter.line_height = 20
        self.gutter.line_numbers_visible = True
        self.gutter.line_numbers_width = None
        self.gutter.code_folding_visible = True
        self.gutter.code_folding_width = None
        self.gutter.bookmarks_width = None
        # 行号区小图标字号档：模拟 11pt @96dpi（em ≈ 14.7px × 0.9 ≈ 13px）。
        self.gutter.gutter_icon_size = 13
        self.gutter.annotations_width = 0
        self.gutter.total_width = None
        self.gutter._annotations_by_line = {}
        self.gutter._annotation_slots = {}
        self.gutter._refresh_font_metrics_if_changed = Mock()
        self.gutter._schedule_refresh = Mock()
        self.gutter._gutter_cache = None
        self.gutter._refresh_idle_id = None
        self.gutter.update_hovered_folding_region = Mock()
        self.gutter.hovered_folding_region = None
        self.gutter._ANNOTATION_BADGE_HEIGHT = BADGE_HEIGHT
        self.gutter._ANNOTATION_BADGE_GAP = BADGE_GAP
        self.gutter._ANNOTATION_BADGE_PADDING = BADGE_HORIZONTAL_PADDING
        self.gutter._ANNOTATION_LINE_NUMBER_GAP = BADGE_LINE_NUMBER_GAP
        self.gutter._GUTTER_ICON_GAP = 6


class AnnotationLineMappingTest(unittest.TestCase):

    def test_sent_history_annotation_has_no_badge(self):
        harness = GutterHarness()
        harness.model.annotations[0]['sent'] = True
        harness.gutter._rebuild_annotation_lines()
        self.assertEqual(
            [item['id'] for item in harness.gutter._annotations_by_line[0]],
            [2])

    def test_same_line_keeps_all_annotations_sorted_by_number(self):
        harness = GutterHarness()
        harness.model.ranges = [(2, 2), (2, 3)]
        harness.model.annotations[0]['number'] = 9
        harness.model.annotations[1]['number'] = 3
        harness.gutter._rebuild_annotation_lines()
        self.assertEqual(
            [item['number'] for item in harness.gutter._annotations_by_line[1]],
            [3, 9])

    def test_annotation_inside_folded_region_moves_to_region_start(self):
        harness = GutterHarness()
        harness.model.ranges = [(5, 6)]
        harness.model.annotations = harness.model.annotations[:1]
        harness.gutter.document.code_folding.folding_regions = {
            1: {'starting_line': 3, 'ending_line': 7, 'is_folded': True}}
        harness.gutter._rebuild_annotation_lines()
        self.assertIn(3, harness.gutter._annotations_by_line)
        self.assertNotIn(4, harness.gutter._annotations_by_line)


    def test_nested_fold_uses_outermost_visible_start(self):
        harness = GutterHarness()
        harness.model.ranges = [(8, 9)]
        harness.model.annotations = harness.model.annotations[:1]
        harness.gutter.document.code_folding.folding_regions = {
            1: {'starting_line': 3, 'ending_line': 12, 'is_folded': True},
            2: {'starting_line': 6, 'ending_line': 9, 'is_folded': True}}
        harness.gutter._rebuild_annotation_lines()
        self.assertIn(3, harness.gutter._annotations_by_line)
        self.assertNotIn(6, harness.gutter._annotations_by_line)



class AnnotationWidthTest(unittest.TestCase):

    def test_dynamic_width_accounts_for_digit_count_and_parallel_badges(self):
        harness = GutterHarness()
        harness.model.annotations[0]['number'] = 7
        harness.model.annotations[1]['number'] = 123
        harness.gutter._annotations_by_line = {0: harness.model.annotations}
        harness.gutter.update_size()
        first_w, first_h = badge_size(10, 16)
        second_w, _ = badge_size(30, 16)
        expected_annotations_width = (
            first_w + BADGE_GAP + second_w + BADGE_LINE_NUMBER_GAP)
        expected_total = (50 + expected_annotations_width
                          + 25 + 25)
        self.assertEqual(harness.gutter.line_numbers_width, 50)
        self.assertEqual(harness.gutter.annotations_width,
                         expected_annotations_width)
        self.assertEqual(harness.gutter._annotation_slots[0][0][1],
                         50 + BADGE_LINE_NUMBER_GAP)
        self.assertGreater(first_w, first_h)
        self.assertEqual(harness.gutter._annotation_slots[0][0][3], first_h)
        self.assertEqual(harness.gutter.code_folding_width, 25)
        self.assertEqual(harness.gutter.bookmarks_width, 25)
        self.assertEqual(harness.gutter.total_width, expected_total)
        harness.gutter.document_view.margin.set_size_request.assert_called_with(
            expected_total, -1)

    def test_badge_metrics_use_shared_capsule_geometry(self):
        harness = GutterHarness()
        width, height = harness.gutter._annotation_badge_metrics('1')
        self.assertEqual((width, height), badge_size(10, 16))
        self.assertGreaterEqual(width, BADGE_MIN_WIDTH)
        self.assertGreater(width, height)
        self.assertEqual(height, BADGE_HEIGHT)
        self.assertEqual(harness.gutter._ANNOTATION_BADGE_GAP, BADGE_GAP)
        self.assertEqual(harness.gutter._ANNOTATION_BADGE_PADDING,
                         BADGE_HORIZONTAL_PADDING)
        self.assertEqual(harness.gutter._ANNOTATION_LINE_NUMBER_GAP,
                         BADGE_LINE_NUMBER_GAP)

    def test_cursor_area_order_is_line_annotation_folding_bookmark(self):
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 60
        harness.gutter.code_folding_width = 30
        harness.gutter.bookmarks_width = 20
        self.assertEqual(harness.gutter.get_cursor_area(39.5), 'line_numbers')
        self.assertEqual(harness.gutter.get_cursor_area(40), 'annotations')
        self.assertEqual(harness.gutter.get_cursor_area(99.5), 'annotations')
        self.assertEqual(harness.gutter.get_cursor_area(100), 'code_folding')
        self.assertEqual(harness.gutter.get_cursor_area(130), 'bookmarks')
        self.assertIsNone(harness.gutter.get_cursor_area(150))

    def test_folding_and_bookmark_offsets_include_annotation_partition(self):
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 60
        harness.gutter.code_folding_width = 30
        harness.gutter.bookmarks_width = 20
        harness.gutter.document.code_folding.get_region_by_line = (
            lambda line: {'is_folded': False})
        harness.gutter._get_folding_icon_node = Mock(return_value=FakeNode())
        harness.gutter._get_bookmark_icon_node = Mock(return_value=FakeNode())
        ctx = FakeContext()
        harness.gutter.draw_folding_region(ctx, 0, False, 0, 20)
        self.assertEqual(ctx.translations[0][0], 106)
        ctx = FakeContext()
        harness.gutter.draw_bookmark(ctx, 0, 0, 20)
        self.assertEqual(ctx.translations[0][0], 136)

    def test_gutter_icons_share_font_size_tier(self):
        '''续行符号、折叠箭头、书签统一走 gutter_icon_size（字号档）。'''
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 60
        harness.gutter.code_folding_width = 25
        harness.gutter.document.code_folding.get_region_by_line = (
            lambda line: {'is_folded': False})
        harness.gutter._get_folding_icon_node = Mock(return_value=FakeNode())
        harness.gutter._get_bookmark_icon_node = Mock(return_value=FakeNode())
        harness.gutter._get_newline_icon_node = Mock(return_value=FakeNode())
        harness.gutter.draw_folding_region(FakeContext(), 0, False, 0, 20)
        harness.gutter.draw_bookmark(FakeContext(), 0, 0, 20)
        harness.gutter.draw_newline_symbol(FakeContext(), 0, 20)
        harness.gutter._get_folding_icon_node.assert_called_with(
            'pan-down-symbolic', 13)
        harness.gutter._get_bookmark_icon_node.assert_called_with(
            'bookmark-symbolic', 13)
        harness.gutter._get_newline_icon_node.assert_called_with(13)

    def test_hovering_bookmark_column_shows_pointer_cursor(self):
        '''悬停在书签列变 pointer 提示可点击；其他 gutter 区保持默认。'''
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 0
        harness.gutter.code_folding_width = 30
        harness.gutter.bookmarks_width = 20
        harness.gutter.total_width = 90
        set_cursor = harness.gutter.drawing_area.set_cursor_from_name
        harness.gutter.set_cursor_position(85, 10)
        self.assertEqual(set_cursor.call_args.args[0], 'pointer')
        harness.gutter.set_cursor_position(50, 10)
        self.assertEqual(set_cursor.call_args.args[0], 'default')
        harness.gutter.set_cursor_position(20, 10)
        self.assertEqual(set_cursor.call_args.args[0], 'default')
        harness.gutter.set_cursor_position(100, 10)
        self.assertEqual(set_cursor.call_args.args[0], 'text')
        harness.gutter.set_cursor_position(None, None)
        self.assertEqual(set_cursor.call_args.args[0], 'default')


class AnnotationInteractionTest(unittest.TestCase):

    def test_click_on_badge_only_consumes_event(self):
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 60
        harness.gutter.code_folding_visible = False
        harness.gutter._select_line_range = Mock()
        harness.gutter._shift_pressed = Mock(return_value=False)
        for x in (40, 50, 99.5):
            with self.subTest(x=x):
                self.assertTrue(harness.gutter.on_button_press(Mock(), 1, x, 2))
        harness.gutter._select_line_range.assert_not_called()

    def test_tooltip_hits_exact_badge_slot(self):
        harness = GutterHarness()
        annotation = harness.model.annotations[1]
        harness.model.tooltips[annotation['id']] = 'AI Annotation 2'
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 60
        harness.gutter._annotation_slots = {
            0: [(harness.model.annotations[0], 40, 20, 20),
                (annotation, 62, 20, 20)]}
        tooltip = SimpleNamespace(set_text=Mock())
        self.assertTrue(harness.gutter.on_query_tooltip(
            harness.gutter.drawing_area, 70, 2, False, tooltip))
        tooltip.set_text.assert_called_once_with('AI Annotation 2')

    def test_wrapped_continuation_does_not_hit_first_line_badge(self):
        harness = GutterHarness()
        annotation = harness.model.annotations[0]
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 20
        harness.gutter._annotation_slots = {0: [(annotation, 40, 20, 20)]}
        self.assertIsNone(harness.gutter._annotation_at_widget(50, 25))
        self.assertIs(harness.gutter._annotation_at_widget(50, 10), annotation)

    def test_empty_annotation_area_keeps_diagnostic_tooltip(self):
        harness = GutterHarness()
        harness.gutter.line_numbers_width = 40
        harness.gutter.annotations_width = 20
        harness.gutter.document.build_diagnostics = SimpleNamespace(
            error_messages={1: ['bad line']}, warning_messages={})
        harness.gutter.document.chktex = None
        tooltip = SimpleNamespace(set_text=Mock())
        self.assertTrue(harness.gutter.on_query_tooltip(
            harness.gutter.drawing_area, 50, 2, False, tooltip))
        tooltip.set_text.assert_called_once_with('Error:\nbad line')

    def test_annotation_signal_schedules_existing_refresh(self):
        harness = GutterHarness()
        harness.gutter.on_annotations_changed(harness.model)
        harness.gutter._schedule_refresh.assert_called_once_with()

    def test_document_and_folding_changes_share_refresh_path(self):
        harness = GutterHarness()
        harness.gutter.on_document_change(harness.gutter.document)
        harness.gutter.on_folding_state_changed(harness.gutter.document.code_folding)
        self.assertEqual(harness.gutter._schedule_refresh.call_count, 2)

    def test_refresh_invalidates_offscreen_cache_before_redraw(self):
        harness = GutterHarness()
        harness.gutter._gutter_cache = object()
        harness.gutter._refresh_idle_id = 7
        harness.gutter._rebuild_annotation_lines = Mock()
        harness.gutter.update_size = Mock()
        harness.gutter.drawing_area.queue_draw = Mock()
        self.assertFalse(harness.gutter._refresh_idle())
        self.assertIsNone(harness.gutter._refresh_idle_id)
        self.assertIsNone(harness.gutter._gutter_cache)
        harness.gutter._rebuild_annotation_lines.assert_called_once_with()
        harness.gutter.update_hovered_folding_region.assert_called_once_with()
        harness.gutter.update_size.assert_called_once_with()
        harness.gutter.drawing_area.queue_draw.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
