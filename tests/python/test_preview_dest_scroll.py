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

'''Regression tests for PDF internal link (table of contents) jumps.

Poppler.Dest.page_num is 1-based: poppler-glib adds 1 both in
poppler_document_find_dest() and in the actions returned by
poppler_page_get_link_mapping(). The layout model is 0-based, so mixing the
two frames made every TOC click land one page too far down, while links to
the last page did nothing at all (page lookup out of range).
'''


import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

from setzer.document.preview import annotation_geometry
from setzer.document.preview.preview_layouter import PreviewLayouter


PREVIEW_SOURCE = (
    Path(__file__).resolve().parents[2] / 'setzer' / 'document' / 'preview'
    / 'preview.py'
)

PAGE_W = 612.0
PAGE_H = 792.0
N_PAGES = 14
# 对应 preview_layouter.create_layout 的页间距 / 顶底缓冲（hidpi = 1）
PAGE_GAP = 10


def _preview_method(name, **namespace):
    '''取出 Preview 类中某个方法并 exec 成独立函数（无 gi 依赖）。'''
    tree = ast.parse(PREVIEW_SOURCE.read_text(encoding='utf-8'))
    preview_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'Preview'
    )
    method = next(
        node for node in preview_class.body
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    namespace = {'annotation_geometry': annotation_geometry, **namespace}
    module = ast.Module(body=[method], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(PREVIEW_SOURCE), 'exec'),
         namespace)
    return namespace[name]


class _Content:
    def __init__(self):
        self.scrolling_offset_x = 0
        self.scrolling_offset_y = 0
        self.width = 600
        self.height = 400
        self.calls = []
        self.animated_calls = []

    def scroll_to_position(self, position):
        self.calls.append(tuple(position))

    def scroll_to_position_animated(self, position, duration=None):
        self.animated_calls.append(tuple(position))


class _View:
    def __init__(self, content):
        self.content = content

    def get_allocated_width(self):
        return 800

    def get_viewport_width(self):
        return 800

    def get_scale_factor(self):
        return 1


class _Document:
    def __init__(self, sizes):
        self._sizes = sizes

    def get_n_pages(self):
        return len(self._sizes)

    def get_page(self, index):
        return SimpleNamespace(get_size=lambda: self._sizes[index])


class _ZoomManager:
    def get_zoom_level(self):
        return 1.0


class _PreviewModel:
    '''Preview 中 scroll_dest_on_screen 依赖的最小接口子集。'''

    def __init__(self, layout, rotation, content, sizes):
        self.layout = layout
        self.rotation = rotation
        self.view = _View(content)
        self._sizes = sizes
        self.page_sizes = [(size.width, size.height) for size in sizes]
        self.original_to_canvas_calls = []

    def get_page_height(self, page):
        # 与 Preview.get_page_height 一致：0-based，越界回退首页值
        if page < 0 or page >= len(self._sizes):
            return self._sizes[0].height
        return self._sizes[page].height

    def original_to_canvas(self, page_number, x_pt, y_pt):
        self.original_to_canvas_calls.append((page_number, x_pt, y_pt))
        page_top = self.layout.get_page_top(page_number)
        if page_top is None:
            return None
        return (x_pt, page_top + y_pt)


def _dest(page_num, left=72.0, top=626.6):
    return SimpleNamespace(page_num=page_num, left=left, top=top,
                           right=0.0, bottom=0.0)


def _build(rotation=0, sizes=None):
    sizes = sizes if sizes is not None else _uniform_sizes()
    content = _Content()
    preview = SimpleNamespace(
        zoom_manager=_ZoomManager(),
        poppler_document=_Document(sizes),
        page_width=sizes[0].width,
        page_height=sizes[0].height,
        page_sizes=[(size.width, size.height) for size in sizes],
        rotation=rotation,
        visible_synctex_rectangles={},
    )
    layout = PreviewLayouter(preview, _View(content)).create_layout()
    return _PreviewModel(layout, rotation, content, sizes), layout, content


def _uniform_sizes():
    return [SimpleNamespace(width=PAGE_W, height=PAGE_H) for _ in range(N_PAGES)]


class TestScrollDestOnScreen(unittest.TestCase):

    def setUp(self):
        self.scroll_dest = _preview_method('scroll_dest_on_screen')

    def test_dest_lands_on_target_page(self):
        '''1-based page_num 必须换算成 0-based 页码。'''
        model, layout, content = _build()
        self.scroll_dest(model, _dest(4))
        self.assertEqual(len(content.calls), 1)
        _, y = content.calls[0]
        page_top = layout.get_page_top(3)
        page_height = layout.get_page_height(3)
        self.assertAlmostEqual(y, page_top + (page_height - 626.6), places=6)
        self.assertLessEqual(y, page_top + page_height)

    def test_dest_does_not_land_on_following_page(self):
        '''未换算页码时曾整页偏下（多减一个页高）。'''
        model, layout, content = _build()
        self.scroll_dest(model, _dest(4))
        _, y = content.calls[0]
        next_page_y = layout.get_page_top(4) + (layout.get_page_height(4) - 626.6)
        self.assertNotAlmostEqual(y, next_page_y, places=3)

    def test_in_page_offset_ignores_page_gap(self):
        '''y = 页顶 + (页高 - dest.top)，不得再额外减页间距。'''
        model, layout, content = _build()
        self.scroll_dest(model, _dest(1, top=700.0))
        _, y = content.calls[0]
        page_top = layout.get_page_top(0)
        self.assertAlmostEqual(y, page_top + (layout.get_page_height(0) - 700.0), places=6)
        self.assertNotAlmostEqual(y, page_top + (layout.get_page_height(0) - 700.0 - PAGE_GAP),
                                  places=3)

    def test_non_uniform_pages_use_target_page_geometry(self):
        '''\\enlargethispage / 横排插图等破坏等高假设时，落点必须用目标页
        自己的 page_y_starts / page_height。'''
        sizes = _uniform_sizes()
        sizes[3] = SimpleNamespace(width=PAGE_W, height=PAGE_H + 200)
        sizes[4] = SimpleNamespace(width=PAGE_W, height=PAGE_H - 150)
        model, layout, content = _build(sizes=sizes)
        self.scroll_dest(model, _dest(5, top=700.0))
        _, y = content.calls[0]
        self.assertAlmostEqual(
            y, layout.get_page_top(4) + (layout.get_page_height(4) - 700.0), places=6)
        uniform_top = layout.vertical_padding + 4 * (layout.page_height + layout.page_gap)
        self.assertNotAlmostEqual(
            y, uniform_top + (layout.page_height - 700.0), places=3)

    def test_last_page_dest_still_scrolls(self):
        '''末页目标在旧代码里因越界直接 return，点击无任何反应。'''
        model, layout, content = _build()
        self.scroll_dest(model, _dest(N_PAGES, top=720.0))
        self.assertEqual(len(content.calls), 1)
        _, y = content.calls[0]
        last_top = layout.get_page_top(N_PAGES - 1)
        self.assertAlmostEqual(y, last_top + (layout.get_page_height(N_PAGES - 1) - 720.0), places=6)

    def test_rotated_view_uses_zero_based_page(self):
        '''rotation != 0 分支同样要把页码转成 0-based，并保持 y-up → y-down。'''
        model, layout, content = _build(rotation=90)
        self.scroll_dest(model, _dest(4))
        self.assertTrue(model.original_to_canvas_calls)
        # 两次换算（dest 左上 / 右下）都必须用 0-based 页码
        for page_number, _, _ in model.original_to_canvas_calls:
            self.assertEqual(page_number, 3)
        page_number, x_pt, y_pt = model.original_to_canvas_calls[0]
        self.assertAlmostEqual(x_pt, 72.0, places=6)
        # dest.top 是 y-up，进入旋转换算前要转成 top-down
        self.assertAlmostEqual(y_pt, PAGE_H - 626.6, places=6)
        self.assertEqual(len(content.calls), 1)

    def test_out_of_range_dest_does_not_scroll(self):
        model, layout, content = _build()
        self.scroll_dest(model, _dest(N_PAGES + 5))
        self.assertEqual(content.calls, [])

    def test_none_dest_and_missing_layout_do_not_scroll(self):
        model, layout, content = _build()
        self.scroll_dest(model, None)
        model.layout = None
        self.scroll_dest(model, _dest(1))
        self.assertEqual(content.calls, [])


class TestPreviewMixedPageGeometry(unittest.TestCase):

    def test_canvas_mapping_round_trips_on_target_page_for_all_rotations(self):
        to_canvas = _preview_method('original_to_canvas')
        to_original = _preview_method('_displayed_to_unrotated')
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        point = (35.0, 120.0)
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                model, layout, _ = _build(rotation=rotation, sizes=sizes)
                model.original_to_canvas = to_canvas.__get__(model)
                model._displayed_to_unrotated = to_original.__get__(model)
                canvas = model.original_to_canvas(1, *point)
                margin = layout.get_horizontal_margin(model.view.get_viewport_width())
                expected_local = annotation_geometry.original_point_to_page_local(
                    point, (300, 500), rotation, layout.scale_factor)
                self.assertAlmostEqual(canvas[0], margin + expected_local[0])
                self.assertAlmostEqual(canvas[1], layout.get_page_top(1) + expected_local[1])
                restored = model._displayed_to_unrotated(
                    canvas[0] - margin, canvas[1] - layout.get_page_top(1), layout, 1)
                self.assertAlmostEqual(restored[0], point[0])
                self.assertAlmostEqual(restored[1], point[1])

    def test_centered_scroll_puts_rectangle_center_at_viewport_center(self):
        scroll = _preview_method('_scroll_to_rectangle')
        to_canvas = _preview_method('original_to_canvas')
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        position = {'page': 2, 'h': 20.0, 'v': 140.0,
                    'width': 30.0, 'height': 12.0}
        model, _, content = _build(rotation=0, sizes=sizes)
        model.original_to_canvas = to_canvas.__get__(model)
        model._scroll_to_rectangle = scroll.__get__(model)
        first = model.original_to_canvas(1, 20.0, 128.0)
        second = model.original_to_canvas(1, 50.0, 140.0)
        left, top = min(first[0], second[0]), min(first[1], second[1])
        width, height = abs(second[0] - first[0]), abs(second[1] - first[1])
        expected = (left + width / 2 - content.width / 2,
                    top + height / 2 - content.height / 2)
        self.assertTrue(model._scroll_to_rectangle(position, center=True))
        self.assertAlmostEqual(content.calls[0][0], expected[0])
        self.assertAlmostEqual(content.calls[0][1], expected[1])

    def test_vertical_centered_scroll_puts_rectangle_mid_viewport(self):
        '''源码→PDF 正向同步：落点纵向居中（不再贴顶），横向仍最小位移。'''
        scroll = _preview_method('_scroll_to_rectangle')
        to_canvas = _preview_method('original_to_canvas')
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        position = {'page': 2, 'h': 20.0, 'v': 140.0,
                    'width': 30.0, 'height': 12.0}
        model, _, content = _build(rotation=0, sizes=sizes)
        model.original_to_canvas = to_canvas.__get__(model)
        model._scroll_to_rectangle = scroll.__get__(model)
        first = model.original_to_canvas(1, 20.0, 128.0)
        second = model.original_to_canvas(1, 50.0, 140.0)
        left, top = min(first[0], second[0]), min(first[1], second[1])
        width, height = abs(second[0] - first[0]), abs(second[1] - first[1])
        expected_x = max(min(left - 18, content.scrolling_offset_x),
                         left + width - content.width + 18)
        expected_y = top + height / 2 - content.height / 2
        self.assertTrue(model._scroll_to_rectangle(position, center_y=True))
        self.assertEqual(len(content.calls), 1)
        self.assertAlmostEqual(content.calls[0][0], expected_x)
        self.assertAlmostEqual(content.calls[0][1], expected_y)

    def _bind(self, model, sizes, rotation=0):
        '''把滚动相关的 Preview 方法绑到测试模型上。'''
        model.original_to_canvas = _preview_method('original_to_canvas').__get__(model)
        model._merge_hit_rectangles = _preview_method(
            '_merge_hit_rectangles').__get__(model)
        model._scroll_to_rectangle = _preview_method(
            '_scroll_to_rectangle').__get__(model)
        model._scroll_to_rectangles = _preview_method(
            '_scroll_to_rectangles').__get__(model)
        return model

    def test_multi_line_hit_is_centered_as_one_block(self):
        '''一行源码占 PDF 多行时：整块作为一个整体居中，横向仍锚在首行。'''
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        # 同一页的两行（v 是下边缘距页顶，越大越靠下）
        lines = [{'page': 2, 'h': 20.0, 'v': 140.0,
                  'width': 30.0, 'height': 12.0},
                 {'page': 2, 'h': 20.0, 'v': 160.0,
                  'width': 30.0, 'height': 12.0}]
        model, _, content = _build(rotation=0, sizes=sizes)
        self._bind(model, sizes)
        merged = model._merge_hit_rectangles(lines)
        # 纵向取整块上下边界，横向保持首个命中的左右边界
        self.assertAlmostEqual(merged['v'], 160.0)
        self.assertAlmostEqual(merged['height'], 32.0)
        self.assertAlmostEqual(merged['h'], 20.0)
        self.assertAlmostEqual(merged['width'], 30.0)
        self.assertTrue(model._scroll_to_rectangles(lines, center_y=True))
        first = model.original_to_canvas(1, merged['h'],
                                         merged['v'] - merged['height'])
        second = model.original_to_canvas(1, merged['h'] + merged['width'],
                                          merged['v'])
        left, top = min(first[0], second[0]), min(first[1], second[1])
        width, height = abs(second[0] - first[0]), abs(second[1] - first[1])
        expected_x = max(min(left - 18, content.scrolling_offset_x),
                         left + width - content.width + 18)
        expected_y = top + height / 2 - content.height / 2
        self.assertEqual(len(content.calls), 1)
        self.assertAlmostEqual(content.calls[0][0], expected_x)
        self.assertAlmostEqual(content.calls[0][1], expected_y)

    def test_multi_page_hit_merges_only_first_hit_page(self):
        '''跨页命中时不让后一页的盒把块拉长：只合成首个命中所在页。'''
        lines = [{'page': 2, 'h': 20.0, 'v': 140.0,
                  'width': 30.0, 'height': 12.0},
                 {'page': 3, 'h': 20.0, 'v': 900.0,
                  'width': 30.0, 'height': 12.0}]
        model, _, _ = _build()
        self._bind(model, _uniform_sizes())
        merged = model._merge_hit_rectangles(lines)
        self.assertEqual(merged['page'], 2)
        self.assertAlmostEqual(merged['v'], 140.0)
        self.assertAlmostEqual(merged['height'], 12.0)

    def test_single_hit_keeps_original_rectangle(self):
        '''单行命中时合成结果与原矩形一致，行为不变。'''
        rect = {'page': 2, 'h': 20.0, 'v': 140.0, 'width': 30.0, 'height': 12.0}
        model, _, _ = _build()
        self._bind(model, _uniform_sizes())
        merged = model._merge_hit_rectangles([rect])
        self.assertEqual(merged['page'], rect['page'])
        self.assertAlmostEqual(merged['h'], rect['h'])
        self.assertAlmostEqual(merged['v'], rect['v'])
        self.assertAlmostEqual(merged['width'], rect['width'])
        self.assertAlmostEqual(merged['height'], rect['height'])

    def test_animated_jump_uses_smooth_scroll(self):
        '''带动画的跳转走 scroll_to_position_animated，不瞬移。'''
        scroll = _preview_method('_scroll_to_rectangle')
        to_canvas = _preview_method('original_to_canvas')
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        position = {'page': 2, 'h': 20.0, 'v': 140.0,
                    'width': 30.0, 'height': 12.0}
        model, _, content = _build(rotation=0, sizes=sizes)
        model.original_to_canvas = to_canvas.__get__(model)
        model._scroll_to_rectangle = scroll.__get__(model)
        self.assertTrue(model._scroll_to_rectangle(
            position, center_y=True, animate=True))
        self.assertEqual(content.calls, [])
        self.assertEqual(len(content.animated_calls), 1)

    def test_synctex_scroll_uses_rotated_target_page_bounding_box(self):
        scroll = _preview_method('_scroll_to_rectangle')
        to_canvas = _preview_method('original_to_canvas')
        sizes = [SimpleNamespace(width=200, height=100),
                 SimpleNamespace(width=300, height=500)]
        position = {'page': 2, 'h': 20.0, 'v': 140.0,
                    'width': 30.0, 'height': 12.0}
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                model, _, content = _build(rotation=rotation, sizes=sizes)
                model.original_to_canvas = to_canvas.__get__(model)
                model._scroll_to_rectangle = scroll.__get__(model)
                first = model.original_to_canvas(1, 20.0, 128.0)
                second = model.original_to_canvas(1, 50.0, 140.0)
                left, top = min(first[0], second[0]), min(first[1], second[1])
                width, height = abs(second[0] - first[0]), abs(second[1] - first[1])
                expected = (max(min(left - 18, content.scrolling_offset_x),
                                left + width - content.width + 18),
                            top + max(0, height / 2 - content.height * 0.3))
                self.assertTrue(model._scroll_to_rectangle(position))
                self.assertEqual(len(content.calls), 1)
                self.assertAlmostEqual(content.calls[0][0], expected[0])
                self.assertAlmostEqual(content.calls[0][1], expected[1])


class _FakeRectangle:
    def __init__(self):
        self.x1 = self.y1 = self.x2 = self.y2 = 0.0


class _FakeRegion:
    def __init__(self, rect, scale):
        self._rect = (rect.x1 * scale, rect.y1 * scale,
                      rect.x2 * scale, rect.y2 * scale)

    def num_rectangles(self):
        return 1

    def get_rectangle(self, index):
        x1, y1, x2, y2 = self._rect
        return SimpleNamespace(x=x1, y=y1, width=x2 - x1, height=y2 - y1)


class _FakePage:
    def get_selected_region(self, scale, rotation, rect):
        return _FakeRegion(rect, scale)

    def get_text_layout(self):
        raise RuntimeError('stub page has no glyph layout')


class _FakePoppler:
    Rectangle = _FakeRectangle


class TestTextSelectionGeometry(unittest.TestCase):

    def test_selection_rect_is_page_points_not_double_scaled(self):
        '''框选换算成 PDF points 时只除一次 scale_factor。

        _displayed_to_unrotated 重构后已返回未旋转 PDF points，调用处若
        仍再除一次 scale，选区 rect（及其后的高亮精修）会按 zoom 倍率
        缩小，表现为鼠标选中的高亮与文字错位。
        '''
        recompute = _preview_method('_recompute_text_selection_regions',
                                    Poppler=_FakePoppler)
        to_original = _preview_method('_displayed_to_unrotated')
        refine = _preview_method('_refine_selection_region')
        glyphs = _preview_method('_get_text_layout_glyphs',
                                 _TEXT_LAYOUT_MAX_PAGES=8)
        scale = 2.0
        layout = SimpleNamespace(
            scale_factor=scale,
            rotation=0,
            get_horizontal_margin=lambda window_width: 100,
            get_page_by_offset=lambda y: 1,
            get_page_top=lambda page: 10,
            get_page_height=lambda page: 800 * scale,
            get_page_width=lambda page: 600 * scale,
        )
        model = SimpleNamespace(
            layout=layout,
            rotation=0,
            page_sizes=[(600, 800)],
            poppler_document=SimpleNamespace(
                get_n_pages=lambda: 1,
                get_page=lambda page: _FakePage()),
            view=SimpleNamespace(content=SimpleNamespace(width=1400)),
            text_selection={'anchor': (300, 310), 'head': (500, 410)},
            text_selection_regions={},
            text_selection_rects={},
            _text_layout_cache={},
        )
        model._displayed_to_unrotated = to_original.__get__(model)
        model._refine_selection_region = refine.__get__(model)
        model._get_text_layout_glyphs = glyphs.__get__(model)
        recompute(model)

        rect = model.text_selection_rects[0]
        self.assertAlmostEqual(rect.x1, 100, places=6)
        self.assertAlmostEqual(rect.y1, 150, places=6)
        self.assertAlmostEqual(rect.x2, 200, places=6)
        self.assertAlmostEqual(rect.y2, 200, places=6)
        self.assertAlmostEqual(model.text_selection_regions[0][0][0], 100, places=6)


if __name__ == '__main__':
    unittest.main()
