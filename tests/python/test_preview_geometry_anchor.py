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

'''几何变化后预览视口的「页号 + 页内比例」锚定。

增删页 / 纸张变化会作废旧 layout，若沿用绝对像素滚动偏移，画面会落在
别的内容上。这里验证 PreviewLayout 的锚点换算与 Preview 的还原逻辑；
方法体经 AST 提取 exec，不依赖 GTK 显示。
'''

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from setzer.document.preview.preview_layouter import PreviewLayout, PreviewLayouter


PREVIEW = (Path(__file__).resolve().parents[2]
           / 'setzer' / 'document' / 'preview' / 'preview.py')

PAGE_W = 612.0
PAGE_H = 792.0


def _load_preview_method(method_name):
    '''取出 Preview 类中某个方法并 exec 成独立函数（无 gi 依赖）。'''
    tree = ast.parse(PREVIEW.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Preview')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(PREVIEW), 'exec'),
         namespace)
    return namespace[method_name]


class _Document:
    def __init__(self, sizes):
        self._sizes = sizes

    def get_n_pages(self):
        return len(self._sizes)

    def get_page(self, index):
        return SimpleNamespace(get_size=lambda: self._sizes[index])


def _sizes(n, height=PAGE_H):
    return [SimpleNamespace(width=PAGE_W, height=height) for _ in range(n)]


def _build_layout(sizes):
    preview = SimpleNamespace(
        zoom_manager=SimpleNamespace(get_zoom_level=lambda: 1.0),
        poppler_document=_Document(sizes),
        page_width=PAGE_W if sizes else None,
        page_height=PAGE_H if sizes else None,
        page_sizes=[(size.width, size.height) for size in sizes],
        rotation=0,
        visible_synctex_rectangles=[],
        diff_rectangles=[],
    )
    view = SimpleNamespace(get_viewport_width=lambda: 800,
                           get_scale_factor=lambda: 1)
    return PreviewLayouter(preview, view).create_layout()


class ViewportAnchorTest(unittest.TestCase):
    '''get_viewport_anchor / get_offset_for_anchor 互为逆运算。'''

    def test_roundtrip_same_geometry(self):
        layout = _build_layout(_sizes(4))
        for page in range(4):
            for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
                y = layout.page_y_starts[page] + ratio * layout.page_heights[page]
                anchor = layout.get_viewport_anchor(y)
                self.assertEqual(anchor[0], page)
                self.assertAlmostEqual(
                    layout.get_offset_for_anchor(*anchor), max(0, y), delta=1)

    def test_scroll_into_top_padding_roundtrips(self):
        '''滚到第一页上方的缓冲时 ratio 为负，还原后仍落回顶部。'''
        layout = _build_layout(_sizes(3))
        anchor = layout.get_viewport_anchor(0)
        self.assertEqual(anchor[0], 0)
        self.assertLess(anchor[1], 0)
        self.assertAlmostEqual(layout.get_offset_for_anchor(*anchor), 0, delta=1)

    def test_ratio_in_page_gap_roundtrips(self):
        layout = _build_layout(_sizes(3))
        gap_y = layout.page_y_starts[1] + layout.page_heights[1] + 5
        anchor = layout.get_viewport_anchor(gap_y)
        self.assertEqual(anchor[0], 1)
        self.assertAlmostEqual(
            layout.get_offset_for_anchor(*anchor), gap_y, delta=1)

    def test_restore_scales_with_page_height_change(self):
        old = _build_layout(_sizes(4))
        new = _build_layout(_sizes(4, height=PAGE_H * 2))
        anchor = old.get_viewport_anchor(
            old.page_y_starts[2] + 0.5 * old.page_heights[2])
        expected = new.page_y_starts[2] + 0.5 * new.page_heights[2]
        self.assertAlmostEqual(new.get_offset_for_anchor(*anchor), expected,
                               delta=1)

    def test_page_shrink_clamps_to_last_page(self):
        old = _build_layout(_sizes(4))
        new = _build_layout(_sizes(2))
        anchor = old.get_viewport_anchor(
            old.page_y_starts[3] + 0.25 * old.page_heights[3])
        restored = new.get_offset_for_anchor(*anchor)
        last_top = new.page_y_starts[1]
        self.assertGreaterEqual(restored, last_top)
        self.assertLessEqual(restored, last_top + new.page_heights[1])

    def test_empty_layout_is_safe(self):
        layout = PreviewLayout(1)
        layout.page_y_starts = []
        layout.page_heights = []
        self.assertIsNone(layout.get_viewport_anchor(100))
        self.assertEqual(layout.get_offset_for_anchor(0, 0.5), 0)


class ApplyPendingViewAnchorTest(unittest.TestCase):
    '''Preview._apply_pending_view_anchor 的还原与清理。'''

    def setUp(self):
        self.apply = _load_preview_method('_apply_pending_view_anchor')

    def _model(self, anchor):
        adjustment = mock.Mock()
        adjustment.get_upper.return_value = 3000
        content = SimpleNamespace(scrolling_offset_x=7,
                                  adjustment_y=adjustment)
        return SimpleNamespace(
            layout=SimpleNamespace(get_offset_for_anchor=lambda *args: 1234,
                                   canvas_height=5000),
            _pending_view_anchor=anchor,
            view=SimpleNamespace(content=content),
            scroll_to_position=mock.Mock()), adjustment

    def test_restores_and_clears_pending_anchor(self):
        model, adjustment = self._model((2, 0.5))
        self.apply(model)
        # 先抬高上界，避免还原值被旧画布高度钳制。
        adjustment.set_upper.assert_called_once_with(5000)
        model.scroll_to_position.assert_called_once_with(7, 1234)
        self.assertIsNone(model._pending_view_anchor)

    def test_noop_without_anchor(self):
        model, adjustment = self._model(None)
        self.apply(model)
        adjustment.set_upper.assert_not_called()
        model.scroll_to_position.assert_not_called()

    def test_noop_without_layout(self):
        model, adjustment = self._model((0, 0.5))
        model.layout = None
        self.apply(model)
        model.scroll_to_position.assert_not_called()
        self.assertIsNone(model._pending_view_anchor)


if __name__ == '__main__':
    unittest.main()
