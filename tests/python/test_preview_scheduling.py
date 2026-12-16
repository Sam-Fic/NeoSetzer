#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

import ast
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from setzer.document.preview.preview_layouter import PreviewLayouter
from setzer.document.preview.external_pdf_monitor import ExternalPdfState
from setzer.document.preview.preview_limits import valid_page_size


ROOT = Path(__file__).resolve().parents[2]
PREVIEW = 'setzer/document/preview/'


def load_methods(path, class_name, names, **namespace):
    source = ROOT / path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'), namespace)
    return type(class_name, (), {node.name: namespace[node.name] for node in methods})


class DrawingArea:
    def __init__(self):
        self.callbacks = {}
        self.next_id = 0
        self.queue_draw = Mock()

    def add_tick_callback(self, callback):
        self.next_id += 1
        self.callbacks[self.next_id] = callback
        return self.next_id

    def remove_tick_callback(self, source):
        del self.callbacks[source]

    def tick(self, seconds):
        clock = SimpleNamespace(get_frame_time=lambda: round(seconds * 1_000_000))
        for source, callback in list(self.callbacks.items()):
            if not callback(self, clock):
                del self.callbacks[source]


class TestPreviewAnimation(unittest.TestCase):
    def setUp(self):
        # start_fade_loop 在「减弱动画」下改走一次性 GLib timeout 而非 tick
        # callback；本组测试针对的是**动画**路径，故注入 is_reduced()=False，
        # 免得结果随开发者机器上真实的 ~/.config/neosetzer/settings.json 漂移。
        namespace = {
            'animation_prefs': SimpleNamespace(is_reduced=lambda: False),
            'GLib': SimpleNamespace(
                timeout_add=Mock(return_value=0),
                Source=SimpleNamespace(remove=Mock())),
        }
        cls = load_methods(PREVIEW + 'preview_presenter.py', 'PreviewPresenter',
                           {'start_fade_loop', 'cancel_fade_loop', 'ease'},
                           **namespace)
        self.presenter = cls()
        self.area = DrawingArea()
        self.presenter.view = SimpleNamespace(drawing_area=self.area)
        self.presenter.preview = SimpleNamespace(
            visible_synctex_rectangles_time=100.0, set_synctex_rectangles=Mock())
        self.presenter.highlight_duration = 1.5
        self.presenter._fade_loop_id = None
        self.presenter._fade_timeout_id = None
        self.presenter._current_time_factor = 0

    def test_hold_does_not_redraw_unchanged_highlight(self):
        self.presenter.start_fade_loop()
        for frame in range(1, 181):
            self.area.tick(100 + frame / 120)
        self.area.queue_draw.assert_called_once_with()
        self.assertEqual(self.presenter._current_time_factor, 1.0)

    def test_fade_updates_at_display_cadence(self):
        for refresh_rate in (60, 120, 144):
            with self.subTest(refresh_rate=refresh_rate):
                self.presenter.start_fade_loop()
                self.area.queue_draw.reset_mock()
                previous = 1.0
                for frame in range(1, refresh_rate // 4):
                    self.area.tick(101.5 + frame / refresh_rate)
                    current = self.presenter._current_time_factor
                    self.assertLess(current, previous)
                    previous = current
                self.assertEqual(self.area.queue_draw.call_count, refresh_rate // 4 - 1)
                self.area.tick(101.75)
                self.assertFalse(self.area.callbacks)
                self.assertIsNone(self.presenter._fade_loop_id)
                self.assertEqual(self.presenter._current_time_factor, 0)
        self.assertEqual(self.presenter.preview.set_synctex_rectangles.call_count, 3)

    def test_restart_replaces_callback_and_cancel_stops_animation(self):
        self.presenter.start_fade_loop()
        old_source = self.presenter._fade_loop_id
        self.presenter.start_fade_loop()
        self.assertNotIn(old_source, self.area.callbacks)
        self.assertEqual(len(self.area.callbacks), 1)
        self.presenter.cancel_fade_loop()
        self.assertFalse(self.area.callbacks)
        self.assertIsNone(self.presenter._fade_loop_id)


class TestPreviewHover(unittest.TestCase):
    def setUp(self):
        cls = load_methods('setzer/widgets/scrolling_widget/scrolling_widget.py',
                           'ScrollingWidget', {'set_cursor_position'})
        self.content = cls()
        self.content.cursor_x = self.content.cursor_y = None
        self.content.content = SimpleNamespace(queue_draw=Mock())
        self.content.width = 800
        self.content.scrolling_offset_x = 10
        self.content.scrolling_offset_y = 20
        controller_cls = load_methods(
            PREVIEW + 'preview_controller.py', 'PreviewController',
            {'on_hover_state_change', '_update_active_text_selection',
             '_selection_frame_tick', '_schedule_magnifier_update',
             '_magnifier_frame_tick'})
        self.controller = controller_cls()
        self.controller.view = SimpleNamespace(content=self.content)
        self.controller.preview = SimpleNamespace(text_selection_dragging=False,
                                                  area_drag=None,
                                                  update_text_selection=Mock())
        self.controller.update_cursor = Mock()
        self.controller._magnifier_active = False
        self.controller._update_magnifier = Mock()
        self.content.queue_draw = self.content.content.queue_draw
        self.content.add_change_code = lambda signal: self.controller.on_hover_state_change()

    def test_ordinary_hover_only_updates_cursor(self):
        for position in ((1, 2), (3, 4), (3, 4), (None, None)):
            self.content.set_cursor_position(*position)
        self.assertEqual(self.controller.update_cursor.call_count, 3)
        self.content.queue_draw.assert_not_called()

    def test_drag_selection_still_redraws(self):
        self.controller.preview.text_selection_dragging = True
        self.content.set_cursor_position(30, 40)
        self.controller.preview.update_text_selection.assert_called_once_with(40, 60)
        self.content.queue_draw.assert_called_once_with()

    def test_unchanged_selection_does_not_redraw(self):
        self.controller.preview.text_selection_dragging = True
        self.controller.preview.update_text_selection.return_value = False
        self.content.set_cursor_position(30, 40)
        self.content.queue_draw.assert_not_called()

    def test_drag_motion_is_coalesced_per_frame(self):
        area = DrawingArea()
        self.content.content = area
        self.content.queue_draw = area.queue_draw
        self.controller._selection_tick_id = None
        self.controller._selection_pending_pos = None
        self.controller._selection_pending_selection = None
        self.controller.preview.text_selection_dragging = True
        self.controller.preview.text_selection = object()
        self.controller.preview.update_text_selection.return_value = True

        self.content.set_cursor_position(30, 40)
        self.content.set_cursor_position(31, 41)
        self.controller.preview.update_text_selection.assert_not_called()
        self.assertEqual(len(area.callbacks), 1)

        area.tick(1.0)
        self.controller.preview.update_text_selection.assert_called_once_with(41, 61)
        area.queue_draw.assert_called_once_with()
        self.assertFalse(area.callbacks)

    def test_release_flushes_final_position_and_cancels_frame_tick(self):
        area = DrawingArea()
        self.content.content = area
        self.content.queue_draw = area.queue_draw
        self.controller._selection_tick_id = None
        self.controller._selection_pending_pos = None
        self.controller._selection_pending_selection = None
        self.controller.preview.text_selection_dragging = True
        selection = object()
        self.controller.preview.text_selection = selection
        self.controller.preview.update_text_selection.return_value = True

        self.content.set_cursor_position(30, 40)
        self.assertEqual(len(area.callbacks), 1)
        self.controller._update_active_text_selection(
            force=True, release_pos=(123, 456))

        self.controller.preview.update_text_selection.assert_called_once_with(123, 456)
        area.queue_draw.assert_called_once_with()
        self.assertFalse(area.callbacks)

    def test_magnifier_still_tracks_hover_without_redrawing_pdf(self):
        self.controller._magnifier_active = True
        self.content.set_cursor_position(30, 40)
        self.controller._update_magnifier.assert_called_once_with()
        self.content.queue_draw.assert_not_called()

    def test_magnifier_hover_is_coalesced_per_frame(self):
        # 跟手更新按帧合并：一帧内的多次 motion 只挂一个 tick，帧回调里
        # 做一次完整更新（页面映射 + 裁剪 + 浮窗定位）。没有 FrameClock
        # 的桩对象退化为同步更新（上一条用例覆盖）。
        area = DrawingArea()
        self.content.content = area
        self.content.queue_draw = area.queue_draw
        self.controller._magnifier_tick_id = None
        self.controller._magnifier_active = True

        self.content.set_cursor_position(30, 40)
        self.content.set_cursor_position(31, 41)
        self.content.set_cursor_position(32, 42)
        self.controller._update_magnifier.assert_not_called()
        self.assertEqual(len(area.callbacks), 1)

        area.tick(1.0)
        # 帧合并已对齐刷新率，不再叠加 1/60s 时间节流。
        self.controller._update_magnifier.assert_called_once_with(throttle=False)
        self.assertFalse(area.callbacks)

    def test_magnifier_hold_skips_hover_hit_testing(self):
        # 按住期间光标已固定为 zoom-in，悬停链接 / 角标命中测试是纯浪费
        # （1000Hz 鼠标下每秒上千次）；松手时由 release 路径重算。
        self.controller._magnifier_active = True
        self.content.set_cursor_position(30, 40)
        self.controller.update_cursor.assert_not_called()

        self.controller._magnifier_active = False
        self.content.set_cursor_position(31, 41)
        self.controller.update_cursor.assert_called_once_with()


class TestPreviewPageSizes(unittest.TestCase):
    def setUp(self):
        self.poppler = Mock()
        cls = load_methods(PREVIEW + 'preview.py', 'Preview',
                           {'load_pdf', 'reset_pdf_data', 'get_page_height',
                            'update_vertical_margin', '_calculate_vertical_margin',
                            'set_pdf_is_stale'},
                           Poppler=self.poppler,
                           GLib=SimpleNamespace(filename_to_uri=lambda path: path),
                           ExternalPdfState=ExternalPdfState,
                           math=math,
                           valid_page_size=valid_page_size,
                           _EXTERNAL_PDF_DEBUG=False,
                           _pdf_monitor_debug=lambda *args, **kwargs: None)
        self.preview = cls()
        self.preview.pdf_filename = 'test.pdf'
        self.preview.poppler_document = None
        self.preview.pdf_version = 0
        self.preview.formal_pdf_version = 0
        self.preview.pdf_is_stale = False
        self.preview.page_sizes = []
        self.preview.page_heights = None
        # 真实 Preview.__init__ 会定义 layout（初始 None）；load_pdf 现在要读
        # 它来判断几何是否变化，桩对象必须同样具备该属性。
        self.preview.layout = None
        self.preview.page_width = self.preview.page_height = None
        # load_pdf 会在这里提交 viewer WS 的页 hash 表（与 pdf_version 成对
        # 换装）；桩对象要有这两个属性。
        self.preview._pending_page_hashes = None
        self.preview._pending_hashes_mtime = None
        self.preview.page_content_hashes = None
        self.preview._external_pdf_tracker = Mock()
        self.preview._text_layout_cache = {}
        for name in ('clear_text_selection', 'clear_area_for_context_change',
                     '_ensure_external_pdf_monitor', '_set_external_pdf_state',
                     '_stop_external_pdf_monitor', 'add_change_code',
                     '_cancel_pdf_load_retry', '_schedule_pdf_load_retry'):
            setattr(self.preview, name, Mock())
        self.preview._schedule_pdf_load_retry.return_value = False
        self.sizes = [(600, 800), (900, 500), (400, 700)]
        self.document = self.make_document(self.sizes)
        self.poppler.Document.new_from_file.return_value = self.document

    def make_document(self, sizes):
        pages = []
        for width, height in sizes:
            page = SimpleNamespace(
                get_size=Mock(return_value=SimpleNamespace(width=width, height=height)),
                get_text_layout=Mock(return_value=(True, [])))
            pages.append(page)
        return SimpleNamespace(get_n_pages=lambda: len(pages), get_page=Mock(side_effect=pages.__getitem__))

    def test_zoom_and_rotation_reuse_sizes_without_poppler_calls(self):
        self.assertTrue(self.preview.load_pdf())
        self.assertGreaterEqual(self.document.get_page.call_count, len(self.sizes))
        self.assertEqual(self.preview.page_sizes, self.sizes)
        self.document.get_page.side_effect = AssertionError('layout reread Poppler page')
        view = SimpleNamespace(get_allocated_width=lambda: 800,
                               get_viewport_width=lambda: 800,
                               get_scale_factor=lambda: 2)
        self.preview.visible_synctex_rectangles = []
        for rotation in (0, 90, 180, 270):
            for zoom in (0.5, 1.0, 2.0):
                self.preview.rotation = rotation
                self.preview.zoom_manager = SimpleNamespace(get_zoom_level=lambda: zoom)
                layout = PreviewLayouter(self.preview, view).create_layout()
                heights = [size[0 if rotation in (90, 270) else 1] * zoom * 2
                           for size in self.sizes]
                self.assertEqual(layout.page_heights, heights)
                self.assertEqual(layout.page_y_starts[1], layout.vertical_padding + heights[0] + layout.page_gap)
                self.assertEqual(layout.canvas_height, sum(heights) + 2 * layout.page_gap + 2 * layout.vertical_padding)

    def test_failed_reload_keeps_sizes_and_successful_reload_replaces_them(self):
        self.preview.load_pdf()
        old_sizes = self.preview.page_sizes
        old_version = self.preview.pdf_version
        old_formal_version = self.preview.formal_pdf_version
        self.poppler.Document.new_from_file.side_effect = RuntimeError('incomplete PDF')
        self.assertFalse(self.preview.load_pdf())
        self.assertIs(self.preview.page_sizes, old_sizes)
        self.assertEqual(self.preview.pdf_version, old_version)
        self.assertEqual(self.preview.formal_pdf_version, old_formal_version)
        self.poppler.Document.new_from_file.side_effect = None
        self.poppler.Document.new_from_file.return_value = self.make_document([(300, 200)])
        self.assertTrue(self.preview.load_pdf())
        self.assertEqual(self.preview.page_sizes, [(300, 200)])
        self.assertEqual(self.preview.get_page_height(0), 200)
        self.assertEqual(self.preview.pdf_version, old_version + 1)
        self.assertEqual(self.preview.formal_pdf_version, old_formal_version + 1)

    def test_zero_page_reload_keeps_previous_document_and_geometry(self):
        self.assertTrue(self.preview.load_pdf())
        old_document = self.preview.poppler_document
        old_sizes = self.preview.page_sizes
        old_layout = self.preview.layout
        self.preview.pdf_is_stale = False
        self.poppler.Document.new_from_file.return_value = self.make_document([])

        self.assertFalse(self.preview.load_pdf())
        self.assertIs(self.preview.poppler_document, old_document)
        self.assertIs(self.preview.page_sizes, old_sizes)
        self.assertIs(self.preview.layout, old_layout)
        self.assertTrue(self.preview.pdf_is_stale)
        self.preview.add_change_code.assert_any_call('pdf_load_failed')

    def test_invalid_page_size_keeps_previous_document_and_geometry(self):
        self.assertTrue(self.preview.load_pdf())
        old_document = self.preview.poppler_document
        old_sizes = self.preview.page_sizes
        broken = self.make_document([(600, 800), (0, 500)])
        self.poppler.Document.new_from_file.return_value = broken

        self.assertFalse(self.preview.load_pdf())
        self.assertIs(self.preview.poppler_document, old_document)
        self.assertIs(self.preview.page_sizes, old_sizes)

    def test_text_layout_failure_does_not_discard_displayable_pdf(self):
        broken_text = self.make_document([(600, 800)])
        broken_text.get_page(0).get_text_layout.side_effect = RuntimeError('bad text page')
        self.poppler.Document.new_from_file.return_value = broken_text

        self.assertTrue(self.preview.load_pdf())
        self.assertIs(self.preview.poppler_document, broken_text)
        self.assertEqual(self.preview.page_sizes, [(600, 800)])
        # 没有可用文字边界时使用整页宽度的回退值。
        self.assertEqual(self.preview.vertical_margin, 580)

    def test_stale_clears_only_after_successful_pdf_commit(self):
        self.preview.pdf_is_stale = True
        self.assertTrue(self.preview.load_pdf())
        self.assertFalse(self.preview.pdf_is_stale)
        self.preview.set_pdf_is_stale(True)
        self.poppler.Document.new_from_file.side_effect = RuntimeError('incomplete PDF')
        self.assertFalse(self.preview.load_pdf())
        self.assertTrue(self.preview.pdf_is_stale)

    def test_repeated_stale_marks_emit_lightweight_hint(self):
        # 连续失败构建时 stale 状态不变，但“是否自动构建”可能已变：
        # 面板需要一条只重算提示显隐的轻量通知。
        self.preview.pdf_is_stale = True
        self.preview.add_change_code.reset_mock()
        self.preview.set_pdf_is_stale(True)
        self.preview.add_change_code.assert_called_once_with('pdf_stale_hint')

    def test_repeated_clear_emits_nothing(self):
        self.preview.pdf_is_stale = False
        self.preview.add_change_code.reset_mock()
        self.preview.set_pdf_is_stale(False)
        self.preview.add_change_code.assert_not_called()

    def test_diff_override_does_not_advance_formal_pdf_generation(self):
        self.assertTrue(self.preview.load_pdf())
        old_version = self.preview.pdf_version
        formal_version = self.preview.formal_pdf_version
        self.assertTrue(self.preview.load_pdf(display_path='diff.pdf'))
        self.assertEqual(self.preview.pdf_version, old_version + 1)
        self.assertEqual(self.preview.formal_pdf_version, formal_version)

    def test_reset_clears_page_geometry_and_advances_formal_generation(self):
        self.preview.load_pdf()
        formal_version = self.preview.formal_pdf_version
        self.preview.reset_pdf_data()
        self.assertEqual(self.preview.page_sizes, [])
        self.assertIsNone(self.preview.page_heights)
        self.assertIsNone(self.preview.poppler_document)
        self.assertEqual(self.preview.formal_pdf_version, formal_version + 1)


if __name__ == '__main__':
    unittest.main()
