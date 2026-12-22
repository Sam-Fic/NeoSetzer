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
别的内容上。视口尺寸变化（拖窗口、左侧栏展开/收起）会触发 fit 模式重算
缩放并重建布局，同样需要锚定。这里验证 PreviewLayout 的锚点换算、
Preview 的还原逻辑与 PreviewController 的尺寸变化锚定；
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
CONTROLLER = (Path(__file__).resolve().parents[2]
              / 'setzer' / 'document' / 'preview' / 'preview_controller.py')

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


class FakeGLib(object):
    '''替代 GLib：记录 idle_add 而不真正排队，便于断言合并与执行顺序。'''

    PRIORITY_HIGH_IDLE = 100
    SOURCE_REMOVE = False
    pending = None

    @classmethod
    def idle_add(cls, callback, priority=None, *arguments, **keywords):
        cls.pending = callback
        return 1


def _load_controller_method(method_name):
    '''取出 PreviewController 类中某个方法并 exec 成独立函数（无 gi 依赖）。'''
    tree = ast.parse(CONTROLLER.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PreviewController')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = {
        'GLib': FakeGLib,
        'animation_prefs': SimpleNamespace(is_sidebar_animating=lambda: False),
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(CONTROLLER), 'exec'),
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


class ResizeViewportAnchorTest(unittest.TestCase):
    '''视口尺寸变化（左侧栏展开/收起等）时 PreviewController 的视野锚定。'''

    def setUp(self):
        self.capture = _load_controller_method('_capture_viewport_anchor')
        self.restore = _load_controller_method('_restore_viewport_anchor')

    def _controller(self, layout, content, zoom_mode='fit_to_width',
                    viewport=800):
        preview = SimpleNamespace(
            layout=layout,
            poppler_document=object(),
            zoom_manager=SimpleNamespace(zoom_mode=zoom_mode),
            scroll_to_position=mock.Mock())
        view = SimpleNamespace(content=content,
                               get_viewport_width=lambda: viewport)
        return SimpleNamespace(preview=preview, view=view)

    def test_capture_records_page_ratio_and_page_relative_x(self):
        layout = _build_layout(_sizes(4))
        y = layout.page_y_starts[1] + 0.25 * layout.page_heights[1]
        content = SimpleNamespace(scrolling_offset_y=y, scrolling_offset_x=7)
        controller = self._controller(layout, content)
        anchor = self.capture(controller)
        self.assertEqual(anchor[0], 1)
        self.assertAlmostEqual(anchor[1], 0.25, places=6)
        self.assertEqual(anchor[2], 7 - layout.get_horizontal_margin(800))
        self.assertEqual(anchor[3], 'fit_to_width')

    def test_capture_without_layout_or_document_is_none(self):
        layout = _build_layout(_sizes(2))
        content = SimpleNamespace(scrolling_offset_y=0, scrolling_offset_x=0)
        controller = self._controller(layout, content)
        controller.preview.layout = None
        self.assertIsNone(self.capture(controller))
        controller.preview.layout = layout
        controller.preview.poppler_document = None
        self.assertIsNone(self.capture(controller))

    def test_restore_maps_anchor_through_new_layout(self):
        # 模拟 fit 缩放变小：页面高度减半，页顶位置随之变化。
        new = _build_layout(_sizes(4, height=PAGE_H / 2))
        anchor = (2, 0.5, 0, 'fit_to_width')
        content = SimpleNamespace(scrolling_offset_x=0, scrolling_offset_y=0,
                                  adjustment_x=mock.Mock(),
                                  adjustment_y=mock.Mock())
        content.adjustment_x.get_upper.return_value = 0
        content.adjustment_y.get_upper.return_value = 0
        controller = self._controller(new, content)
        self.restore(controller, anchor)
        expected_y = new.get_offset_for_anchor(2, 0.5)
        expected_x = new.get_horizontal_margin(800)
        controller.preview.scroll_to_position.assert_called_once_with(
            expected_x, expected_y)
        # 先抬高上界，避免还原值被旧画布尺寸钳制。
        content.adjustment_y.set_upper.assert_called_once_with(new.canvas_height)
        content.adjustment_x.set_upper.assert_called_once_with(new.canvas_width)

    def test_restore_keeps_page_relative_x_when_horizontally_scrolled(self):
        layout = _build_layout(_sizes(3))
        content = SimpleNamespace(scrolling_offset_x=40, scrolling_offset_y=0,
                                  adjustment_x=mock.Mock(),
                                  adjustment_y=mock.Mock())
        content.adjustment_x.get_upper.return_value = 0
        content.adjustment_y.get_upper.return_value = 0
        controller = self._controller(layout, content, zoom_mode='manual')
        self.restore(controller, (1, 0.5, -10, 'manual'))
        x, _ = controller.preview.scroll_to_position.call_args[0]
        self.assertEqual(x, layout.get_horizontal_margin(800) - 10)

    def test_restore_keeps_centered_x_for_fit_to_text_width(self):
        layout = _build_layout(_sizes(3))
        content = SimpleNamespace(scrolling_offset_x=123, scrolling_offset_y=0,
                                  adjustment_x=mock.Mock(),
                                  adjustment_y=mock.Mock())
        content.adjustment_y.get_upper.return_value = 0
        controller = self._controller(layout, content,
                                      zoom_mode='fit_to_text_width')
        self.restore(controller, (1, 0.5, -10, 'fit_to_text_width'))
        args = controller.preview.scroll_to_position.call_args[0]
        # 横向保持缩放管理器的居中结果，不被页面相对偏移覆盖。
        self.assertEqual(args[0], 123)
        content.adjustment_x.set_upper.assert_not_called()

    def test_restore_without_anchor_or_layout_is_noop(self):
        layout = _build_layout(_sizes(2))
        content = SimpleNamespace(scrolling_offset_x=0, scrolling_offset_y=0,
                                  adjustment_x=mock.Mock(),
                                  adjustment_y=mock.Mock())
        controller = self._controller(layout, content)
        self.restore(controller, None)
        controller.preview.layout = None
        self.restore(controller, (0, 0.5, 0, 'fit_to_width'))
        controller.preview.scroll_to_position.assert_not_called()

    def test_size_change_defers_to_idle_and_coalesces(self):
        '''尺寸变化推迟到空闲处理，连续多次只调度一次。'''
        on_size_change = _load_controller_method('on_size_change')
        FakeGLib.pending = None
        controller = SimpleNamespace(
            _size_change_idle_id=None,
            _handle_size_change=lambda: None)
        on_size_change(controller)
        first = FakeGLib.pending
        self.assertIsNotNone(first)
        self.assertIsNotNone(controller._size_change_idle_id)
        on_size_change(controller)
        self.assertIs(FakeGLib.pending, first)

    def test_handle_size_change_restores_after_zoom_update(self):
        '''顺序要求：先记锚点，再重算缩放，最后还原。'''
        handle = _load_controller_method('_handle_size_change')
        calls = []
        controller = SimpleNamespace(
            _size_change_idle_id=7,
            _capture_viewport_anchor=lambda: calls.append('capture') or ('a',),
            _restore_viewport_anchor=lambda anchor: calls.append(
                ('restore', anchor)),
            update_cursor=lambda: calls.append('cursor'),
            view=SimpleNamespace(get_viewport_width=lambda: 800),
            preview=SimpleNamespace(
                layout=None,
                zoom_manager=SimpleNamespace(
                    update_dynamic_zoom_levels=lambda: calls.append('zoom'))))
        result = handle(controller)
        self.assertEqual(calls, ['capture', 'zoom', ('restore', ('a',)),
                                 'cursor'])
        self.assertIsNone(controller._size_change_idle_id)
        self.assertEqual(result, FakeGLib.SOURCE_REMOVE)

    def test_size_change_rebuilds_layout_when_zoom_level_unchanged(self):
        '''宽度变了但缩放级别没变（手动缩放 / 适应页高）：几何也要刷新。'''
        handle = _load_controller_method('_handle_size_change')
        old_layout = SimpleNamespace(viewport_width=700)
        preview = SimpleNamespace(
            layout=old_layout,
            zoom_manager=SimpleNamespace(
                update_dynamic_zoom_levels=mock.Mock(),
                rebuild_layout=mock.Mock()))
        controller = SimpleNamespace(
            _size_change_idle_id=None,
            _capture_viewport_anchor=lambda: None,
            _restore_viewport_anchor=mock.Mock(),
            update_cursor=mock.Mock(),
            view=SimpleNamespace(get_viewport_width=lambda: 900),
            preview=preview)
        handle(controller)
        preview.zoom_manager.rebuild_layout.assert_called_once_with()

    def test_size_change_skips_rebuild_when_layout_follows_zoom(self):
        '''fit_to_width 已随缩放重建过布局时不再多建一次。'''
        handle = _load_controller_method('_handle_size_change')
        old_layout = SimpleNamespace(viewport_width=700)

        def _update():
            # 模拟 set_zoom_level 重建布局。
            preview.layout = SimpleNamespace(viewport_width=900)

        preview = SimpleNamespace(
            layout=old_layout,
            zoom_manager=SimpleNamespace(
                update_dynamic_zoom_levels=_update,
                rebuild_layout=mock.Mock()))
        controller = SimpleNamespace(
            _size_change_idle_id=None,
            _capture_viewport_anchor=lambda: None,
            _restore_viewport_anchor=mock.Mock(),
            update_cursor=mock.Mock(),
            view=SimpleNamespace(get_viewport_width=lambda: 900),
            preview=preview)
        handle(controller)
        preview.zoom_manager.rebuild_layout.assert_not_called()


if __name__ == '__main__':
    unittest.main()
