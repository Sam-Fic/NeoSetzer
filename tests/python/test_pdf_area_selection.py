#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 矩形 AI 框选：实质相交、单页状态与 payload 测试。'''

import ast
import os
import sys
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from setzer.document.preview import annotation_geometry as geometry


class AreaIntersectionTest(unittest.TestCase):

    def test_reverse_rect_is_normalized(self):
        self.assertEqual(geometry.normalize_rect((10, 30, 4, 8)),
                         (4, 8, 10, 30))

    def test_touching_edges_and_corners_are_not_selected(self):
        element = (10, 10, 30, 30)
        for selection in ((30, 12, 50, 28), (12, 30, 28, 50),
                          (30, 30, 50, 50), (0, 0, 10, 10)):
            with self.subTest(selection=selection):
                self.assertIsNone(geometry.rect_intersection(selection, element))
                self.assertFalse(geometry.substantial_intersection(selection, element))

    def test_narrow_graze_is_rejected_but_small_inside_box_is_accepted(self):
        element = (0, 0, 100, 20)
        # 大选择框只擦过图片/文字边缘 1pt，达不到 4pt 上限要求。
        graze = (-20, -20, 110, 1)
        self.assertFalse(geometry.substantial_intersection(graze, element))
        # 小框完整位于元素内部：阈值由较小的选择框决定，不应误拒。
        inside = (40, 5, 44, 9)
        self.assertTrue(geometry.substantial_intersection(inside, element))

    def test_large_selection_graze_uses_four_point_cap(self):
        image = (100, 100, 500, 600)
        self.assertTrue(geometry.substantial_intersection(
            (0, 0, 104, 700), image))
        self.assertFalse(geometry.substantial_intersection(
            (0, 0, 103.9, 700), image))

    def test_twenty_percent_rule_for_small_elements(self):
        glyph = (0, 0, 10, 10)
        self.assertTrue(geometry.substantial_intersection((0, 0, 2, 10), glyph))
        self.assertFalse(geometry.substantial_intersection((-100, 0, 1.9, 10), glyph))

    def test_clamp_to_page_and_fully_outside(self):
        self.assertEqual(geometry.clamp_rect_to_page(
            (-20, 10, 120, 30), 100, 50), (0, 10, 100, 30))
        self.assertIsNone(geometry.clamp_rect_to_page(
            (120, 10, 140, 30), 100, 50))


class _Rectangle:
    def __init__(self, x1=0, y1=0, x2=0, y2=0):
        self.x1, self.y1, self.x2, self.y2 = x1, y1, x2, y2


class _Page:
    def __init__(self, glyphs, images=(), texts=None):
        self.glyphs = glyphs
        self.images = images
        self.texts = texts or {}
        self.text_requests = []

    def get_text_layout(self):
        return True, self.glyphs

    def get_image_mapping(self):
        return [SimpleNamespace(area=_Rectangle(*rect)) for rect in self.images]

    def get_selected_text(self, style, rect):
        self.text_requests.append((style, rect))
        return self.texts.get((rect.x1, rect.y1, rect.x2, rect.y2), 'selected')


class _PopplerDocument:
    def __init__(self, pages):
        self.pages = pages

    def get_page(self, page):
        return self.pages[page]


class PreviewAreaStateTest(unittest.TestCase):
    '''AST 提取 Preview 区域方法，避免实例化完整 GTK Preview。'''

    @classmethod
    def setUpClass(cls):
        source = os.path.join(REPO, 'setzer', 'document', 'preview', 'preview.py')
        with open(source, encoding='utf-8') as handle:
            tree = ast.parse(handle.read())
        preview_cls = next(node for node in tree.body
                           if isinstance(node, ast.ClassDef) and node.name == 'Preview')
        names = (
            'set_area_select_mode', 'begin_area_selection', 'update_area_selection',
            'area_drag_display_rect', 'finish_area_selection', 'cancel_area_drag',
            'clear_area_selection', 'clear_area_for_context_change',
            '_get_area_image_rects', '_compute_area_selection',
            'get_area_draw_data', 'get_selection_payload',
            '_get_text_layout_lines', '_get_text_layout_glyphs',
            '_displayed_to_unrotated',
        )
        namespace = {
            'annotation_geometry': geometry,
            'Poppler': SimpleNamespace(Rectangle=_Rectangle,
                                       SelectionStyle=SimpleNamespace(LINE=1, GLYPH=2)),
        }
        for name in names:
            fn = next(node for node in preview_cls.body
                      if isinstance(node, ast.FunctionDef) and node.name == name)
            exec(compile(ast.Module(body=[fn], type_ignores=[]), source, 'exec'),
                 namespace)
        cls.namespace = namespace

    def make_preview(self, pages, rotations=None):
        preview = SimpleNamespace()
        preview.poppler_document = _PopplerDocument(pages)
        preview.page_sizes = [(100, 100)] * len(pages)
        preview.layout = SimpleNamespace(
            scale_factor=1.0, rotation=0,
            get_page_top=lambda page: page * 120,
            get_page_width=lambda page: 100,
            get_page_height=lambda page: 100,
            get_horizontal_margin=lambda width: 10)
        preview.view = SimpleNamespace(
            get_viewport_width=lambda: 400,
            drawing_area=SimpleNamespace(queue_draw=lambda: None))
        preview.area_select_mode = False
        preview.area_drag = None
        preview.area_selection = None
        preview._area_image_rects_cache = {}
        preview._text_layout_cache = {}
        preview._text_layout_line_cache = {}
        # page_point_from_doc_offsets 依赖完整 layouter；begin 测试直接注入 hit。
        preview.page_point_from_doc_offsets = lambda x, y: getattr(
            preview, '_next_page_point', None)
        preview.clear_block_selection = lambda: None
        preview.add_change_code = lambda code: None
        for name in (
                'set_area_select_mode', 'begin_area_selection', 'update_area_selection',
                'area_drag_display_rect', 'finish_area_selection', 'cancel_area_drag',
                'clear_area_selection', 'clear_area_for_context_change',
                '_get_area_image_rects', '_compute_area_selection',
                'get_area_draw_data', 'get_selection_payload',
                '_get_text_layout_lines', '_get_text_layout_glyphs',
                '_displayed_to_unrotated'):
            setattr(preview, name, self.namespace[name].__get__(preview))
        return preview

    def test_drag_is_clamped_to_original_page_and_payload_is_area(self):
        glyphs = [_Rectangle(10, 10, 20, 20)]
        page = _Page(glyphs, images=[(60, 60, 90, 90)])
        preview = self.make_preview([page])
        preview.set_area_select_mode(True)
        preview._next_page_point = (0, 5, 5)
        self.assertTrue(preview.begin_area_selection(15, 125))
        # doc y=1000 远在页缝/其他页；仍钳制回第 0 页，不跨页。
        preview.update_area_selection(500, 1000)
        selection = preview.finish_area_selection()
        self.assertEqual(selection['page'], 0)
        self.assertEqual(selection['rect'], (5, 5, 100, 100))
        self.assertEqual(len(selection['line_rects']), 1)
        self.assertEqual(len(selection['image_rects']), 1)
        payload = preview.get_selection_payload()
        self.assertEqual(payload['kind'], 'area')
        self.assertEqual(payload['page'], 0)
        self.assertEqual(payload['first_text_rect'], (10, 10, 20, 20))
        self.assertTrue(preview.area_select_mode)
        preview.set_area_select_mode(False)
        self.assertFalse(preview.area_select_mode)

    def test_click_is_cancelled_without_leaving_tool_mode(self):
        preview = self.make_preview([_Page([])])
        preview.set_area_select_mode(True)
        preview._next_page_point = (0, 10, 10)
        preview.begin_area_selection(20, 130)
        self.assertIsNone(preview.finish_area_selection())
        self.assertIsNone(preview.area_selection)
        self.assertTrue(preview.area_select_mode)

    def test_disabling_mid_drag_discards_live_selection(self):
        preview = self.make_preview([_Page([])])
        preview._next_page_point = (0, 10, 10)
        preview.set_area_select_mode(True)
        preview.begin_area_selection(20, 130)
        preview.area_selection = {'page': 0, 'rect': (10, 10, 20, 20),
                                  'line_rects': [], 'image_rects': []}
        preview.set_area_select_mode(False)
        self.assertIsNone(preview.area_drag)
        self.assertIsNone(preview.area_selection)

    def test_completed_selection_survives_mode_exit(self):
        preview = self.make_preview([_Page([])])
        preview.area_selection = {'page': 0, 'rect': (1, 2, 3, 4),
                                  'line_rects': [], 'image_rects': []}
        preview.set_area_select_mode(False)
        self.assertIsNotNone(preview.area_selection)

    def test_escape_cancel_and_context_clear(self):
        preview = self.make_preview([_Page([])])
        preview._next_page_point = (0, 10, 10)
        preview.set_area_select_mode(True)
        preview.begin_area_selection(20, 130)
        preview.cancel_area_drag()
        self.assertIsNone(preview.area_drag)
        self.assertTrue(preview.area_select_mode)
        preview.area_selection = {'page': 0, 'rect': (1, 2, 3, 4),
                                  'line_rects': [], 'image_rects': []}
        preview.clear_area_for_context_change()
        self.assertIsNone(preview.area_selection)

    def test_second_page_uses_its_own_size(self):
        preview = self.make_preview([_Page([]), _Page([])])
        preview.page_sizes = [(100, 100), (200, 300)]
        preview.layout.get_page_width = lambda page: (100, 200)[page]
        preview.layout.get_page_height = lambda page: (100, 300)[page]
        preview._next_page_point = (1, 20, 20)
        preview.set_area_select_mode(True)
        preview.begin_area_selection(30, 140)
        preview.update_area_selection(1000, 1000)
        drag = preview.area_drag
        self.assertEqual(drag['page'], 1)
        self.assertEqual(drag['current'], (200, 300))


if __name__ == '__main__':
    unittest.main()
