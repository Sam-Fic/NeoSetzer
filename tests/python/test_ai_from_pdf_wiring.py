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

'''PDF「添加 AI 批注」统一走源码侧入口的 wiring 测试。

契约：PDF 选区反查映射后，先把映射区间同步选中到源码（滚动到选区
末尾保证 popover 锚点可见），等视图滚动/布局稳定后调用源码侧已有的
ai_add_annotation（popover 锚定/选区捕获/落模型全部复用），不再维护
PDF 专用弹窗路径。直发分支（send=True）先打开任务层，用户确认后才走
统一发送控制器 send_mapped；取消时不发送，也不改变源码选区。

方法体经 AST 提取 exec（与 test_file_template_actions 同模式），
map_selection 补丁为同步回调，buffer 用真实 Gtk.TextBuffer。

判稳契约（见 Actions._ai_annotate_when_view_settled）：锚点矩形连续
_ai_settle_stable_frames 帧不变，且选区末尾已落入可见区。基准随链传参，
tick 回调由测试手动推进。
'''

import ast
import inspect
import math
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk, GLib, Gdk

    from setzer.ai_fix import pdf_annotation_mapper
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gtk = GLib = Gdk = pdf_annotation_mapper = None
    _IMPORT_ERROR = error


def setUpModule():
    if pdf_annotation_mapper is None:
        raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)

SRC = os.path.join(REPO, 'setzer', 'workspace', 'actions', 'actions.py')


def _load_method(name, enabled=True):
    tree = ast.parse(open(SRC, encoding='utf-8').read())
    cls = next(n for n in ast.walk(tree)
               if isinstance(n, ast.ClassDef) and n.name == 'Actions')
    fn = next(n for n in cls.body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    # is_ai_agent_enabled 是 actions.py 的模块级 import，AST 提取方法体时
    # 不会带过来：这里按「AI agent 已启用」喂桩，专注测映射/选区接线。
    ns = {'_': lambda s: s, 'GLib': GLib, 'os': os, 'math': math,
          'Gtk': Gtk, 'Gdk': Gdk,
          'is_ai_agent_enabled': lambda settings: enabled}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), SRC, 'exec'), ns)
    return ns[name]


_AI_FROM_PDF = _load_method('_ai_from_pdf')
_SETTLE = _load_method('_ai_annotate_when_view_settled')
_DOC_FOR_MAPPING = _load_method('_document_for_mapping')
_ANCHOR_RECT = _load_method('_annotation_anchor_rect')
_ANCHOR_TARGET = _load_method('_annotation_anchor_target')
_CENTER_RECT = _load_method('_center_rect')
_PDF_CANVAS_RECT = _load_method('_pdf_anchor_canvas_rect')
_REANCHOR = _load_method('_ai_reanchor_annotation_popover')
_PRESENT_POPOVER = _load_method('_present_annotation_popover')
_PDF_ANCHOR = _load_method('_pdf_annotation_anchor')
_VALID_PDF_ANCHOR = _load_method('_valid_pdf_annotation_anchor')
_AI_ADD_ANNOTATION = _load_method('ai_add_annotation', enabled=False)
_AI_ADD_ANNOTATION_ENABLED = _load_method('ai_add_annotation', enabled=True)
_AI_SEND_SELECTION = _load_method('ai_send_selection')


def _mapping(start=2, end=3):
    return {'filename': '/p/chapter.tex', 'start_line': start, 'end_line': end,
            'focus_text': 'x=1', 'focus_kind': 'source'}


def _rect(x, y, width, height):
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = x, y, width, height
    return rect


class AiFromPdfTest(unittest.TestCase):

    def setUp(self):
        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text('line1\nline2\nline3\nline4\n', -1)
        self.target = SimpleNamespace(
            source_buffer=self.buffer,
            unfold_for_reveal=mock.Mock(),
            scroll_cursor_to_center=mock.Mock())
        self.sender = mock.Mock()
        self.workspace = mock.Mock()
        self.workspace.get_active_document.return_value = self.target
        # set_active_document 同步反映到 get_active_document（settle 的
        # 活动文档守卫依赖一致状态）。
        self.workspace.set_active_document.side_effect = (
            lambda d: setattr(self.workspace.get_active_document, 'return_value', d))
        self.workspace.get_annotation_sender.return_value = self.sender
        self.preview = SimpleNamespace(
            get_selection_payload=mock.Mock(return_value={'kind': 'text'}),
            area_generation=0, pdf_version=1)
        # ai_add_annotation 被调用时记录当时的选区（验证先选中再委托）。
        self.seen_bounds = []

        def record_annotation():
            bounds = self.buffer.get_selection_bounds()
            self.seen_bounds.append(
                tuple(b.get_offset() for b in bounds) if bounds else None)

        self.fake = SimpleNamespace(
            workspace=self.workspace,
            settings=SimpleNamespace(),
            _pdf_annotation_request_seq=0,
            _get_preview=mock.Mock(return_value=self.preview),
            _document_for_mapping=mock.Mock(return_value=self.target),
            _show_file_template_toast=mock.Mock(),
            _present_annotation_popover=mock.Mock(),
            ai_add_annotation=mock.Mock(side_effect=record_annotation))
        self.fake._ai_from_pdf = _AI_FROM_PDF.__get__(self.fake)
        self.fake._ai_annotate_when_view_settled = _SETTLE.__get__(self.fake)

    def _run(self, send, mapping):
        with mock.patch.object(pdf_annotation_mapper, 'map_selection',
                               side_effect=lambda p, d, payload, cb: cb(mapping)):
            self.fake._ai_from_pdf(send=send)

    def test_annotate_selects_mapped_range_then_delegates(self):
        self._run(False, _mapping(2, 3))
        # line2 起点 offset 6，line3 行尾 offset 17。
        self.assertEqual(self.seen_bounds, [(6, 17)])
        self.fake.ai_add_annotation.assert_called_once()
        self.target.scroll_cursor_to_center.assert_called_once()
        bounds = self.buffer.get_selection_bounds()
        self.assertEqual(tuple(b.get_offset() for b in bounds), (6, 17))
        self.sender.send_mapped.assert_not_called()

    def test_annotate_single_line_range(self):
        self._run(False, _mapping(1, 1))
        self.assertEqual(self.seen_bounds, [(0, 5)])

    def test_annotate_activates_target_when_not_active(self):
        other = SimpleNamespace()
        self.workspace.get_active_document.return_value = other
        self._run(False, _mapping())
        self.workspace.set_active_document.assert_called_once_with(self.target)
        self.fake.ai_add_annotation.assert_called_once()

    def test_annotate_no_reactivation_when_already_active(self):
        self._run(False, _mapping())
        self.workspace.set_active_document.assert_not_called()

    def test_pdf_anchor_reaches_source_annotation_entry(self):
        self.preview.pdf_filename = '/p/main.pdf'
        self.preview.formal_pdf_version = 3
        self.preview.page_sizes = [(595, 842)]
        self.preview.showing_diff_pdf = False
        self.preview.get_selection_payload.return_value = {
            'kind': 'block', 'page': 0, 'rect': (10, 20, 30, 40)}
        self.fake._pdf_annotation_anchor = _PDF_ANCHOR
        self._run(False, _mapping())
        self.assertEqual(self.fake._pending_pdf_annotation_focus,
                         {'text': 'x=1', 'kind': 'source'})
        self.assertIs(self.fake._pending_pdf_annotation_target, self.target)
        self.assertIs(self.fake._pending_pdf_annotation_preview, self.preview)
        self.assertEqual(self.fake._pending_pdf_annotation_anchor['page'], 0)
        self.assertEqual(self.fake._pending_pdf_annotation_anchor['rect'],
                         (10, 20, 30, 40))

    def test_area_anchor_reaches_pending_annotation(self):
        self.preview.pdf_filename = '/p/main.pdf'
        self.preview.formal_pdf_version = 3
        self.preview.page_sizes = [(595, 842)]
        self.preview.showing_diff_pdf = False
        self.preview.get_selection_payload.return_value = {
            'kind': 'area', 'page': 0, 'rect': (10, 20, 130, 180),
            'line_rects': [(10, 20, 100, 35)], 'image_rects': []}
        self.fake._pdf_annotation_anchor = _PDF_ANCHOR
        self._run(False, _mapping())
        self.assertEqual(self.fake._pending_pdf_annotation_anchor['rect'],
                         (10, 20, 130, 180))
        self.assertEqual(self.fake._pending_pdf_annotation_focus,
                         {'text': 'x=1', 'kind': 'source'})

    def test_area_mapping_is_discarded_when_region_changes(self):
        self.preview.get_selection_payload.return_value = {
            'kind': 'area', 'page': 0, 'rect': (10, 20, 100, 120),
            'line_rects': [(10, 20, 80, 35)], 'image_rects': []}
        self.preview.area_generation = 7

        def map_then_change_region(preview, document, payload, on_done):
            preview.area_generation += 1
            on_done(_mapping())

        with mock.patch.object(pdf_annotation_mapper, 'map_selection',
                               side_effect=map_then_change_region):
            self.fake._ai_from_pdf(send=False)
        self.fake.ai_add_annotation.assert_not_called()
        self.target.scroll_cursor_to_center.assert_not_called()

    def test_latest_request_wins_for_same_area_generation(self):
        self.preview.get_selection_payload.return_value = {
            'kind': 'area', 'page': 0, 'rect': (10, 20, 100, 120),
            'line_rects': [(10, 20, 80, 35)], 'image_rects': []}
        callbacks = []

        def capture(preview, document, payload, on_done):
            callbacks.append(on_done)

        with mock.patch.object(pdf_annotation_mapper, 'map_selection',
                               side_effect=capture):
            self.fake._ai_from_pdf(send=False)
            self.fake._ai_from_pdf(send=False)
            callbacks[1](_mapping(2, 2))
            callbacks[0](_mapping(3, 3))
        self.fake.ai_add_annotation.assert_called_once()

    def test_empty_area_is_mapped_for_vector_fallback(self):
        self.preview.get_selection_payload.return_value = {
            'kind': 'area', 'page': 0, 'rect': (10, 20, 100, 120),
            'line_rects': [], 'image_rects': []}
        with mock.patch.object(pdf_annotation_mapper, 'map_selection') as mapping:
            self.fake._ai_from_pdf(send=False)
        mapping.assert_called_once()
        self.fake._show_file_template_toast.assert_not_called()

    def test_stale_root_sync_data_blocks_child_document_request(self):
        root = SimpleNamespace(build_system=mock.Mock())
        root.build_system.synctex_is_fresh.return_value = False
        self.preview.document = root
        self.target.build_system = None
        with mock.patch.object(pdf_annotation_mapper, 'map_selection') as mapping:
            self.fake._ai_from_pdf(send=False)
        mapping.assert_not_called()
        self.fake._show_file_template_toast.assert_called_once()

    def _confirm_direct_send(self, preset='Translate', comment='keep markup'):
        self.fake._present_annotation_popover.assert_called_once()
        args, kwargs = self.fake._present_annotation_popover.call_args
        self.assertTrue(kwargs['direct_send'])
        self.assertTrue(kwargs['prefer_pdf'])
        self.assertNotIn('initial_preset', kwargs)
        args[3](comment, preset)

    def test_send_branch_waits_for_task_confirmation_without_source_selection(self):
        mapping = _mapping()
        self._run(True, mapping)
        self.sender.send_mapped.assert_not_called()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertEqual(self.buffer.get_selection_bounds(), ())
        self._confirm_direct_send()
        self.sender.send_mapped.assert_called_once_with(
            self.target, mapping, preset='Translate', comment='keep markup',
            images=None)
        self.assertEqual(self.buffer.get_selection_bounds(), ())
        self.target.scroll_cursor_to_center.assert_not_called()

    def test_mapping_none_shows_toast(self):
        self._run(False, None)
        self.fake._show_file_template_toast.assert_called_once()
        self.fake.ai_add_annotation.assert_not_called()

    def test_out_of_range_lines_show_toast(self):
        self._run(False, _mapping(99, 100))
        self.fake._show_file_template_toast.assert_called_once()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertEqual(self.buffer.get_selection_bounds(), ())

    def test_no_payload_shows_toast_without_mapping(self):
        self.preview.get_selection_payload.return_value = None
        with mock.patch.object(pdf_annotation_mapper, 'map_selection') as ms:
            self.fake._ai_from_pdf(send=False)
        ms.assert_not_called()
        self.fake._show_file_template_toast.assert_called_once()

    def _setup_cross_file(self):
        # 多 TeX 文件：活动文档是 main.tex，映射落被 include 的子文件。
        child_buffer = Gtk.TextBuffer()
        child_buffer.set_text('c1\nc2\nc3\n', -1)
        child = SimpleNamespace(source_buffer=child_buffer,
                                unfold_for_reveal=mock.Mock(),
                                scroll_cursor_to_center=mock.Mock(),
                                get_filename=lambda: '/p/chapter.tex')
        self.target.get_filename = lambda: '/p/main.tex'
        self.workspace.open_document_by_filename.return_value = child
        self.fake._document_for_mapping = _DOC_FOR_MAPPING.__get__(self.fake)
        return child, child_buffer

    def test_annotate_cross_file_selects_in_child_document(self):
        child, child_buffer = self._setup_cross_file()
        with mock.patch('os.path.isfile', return_value=True):
            self._run(False, _mapping(2, 2))
        self.workspace.open_document_by_filename.assert_called_once_with('/p/chapter.tex')
        self.workspace.set_active_document.assert_called_once_with(child)
        bounds = child_buffer.get_selection_bounds()
        self.assertEqual(tuple(b.get_offset() for b in bounds), (3, 5))
        # 主文件 buffer 不受影响；滚动在子文件视图上。
        self.assertEqual(self.buffer.get_selection_bounds(), ())
        child.scroll_cursor_to_center.assert_called_once()
        self.fake.ai_add_annotation.assert_called_once()

    def test_send_cross_file_uses_child_document(self):
        child, _buffer = self._setup_cross_file()
        mapping = _mapping(2, 3)
        with mock.patch('os.path.isfile', return_value=True):
            self._run(True, mapping)
        self.sender.send_mapped.assert_not_called()
        args, kwargs = self.fake._present_annotation_popover.call_args
        self.assertIs(args[0], child)
        args[3]('fewer changes', 'Check only')
        self.sender.send_mapped.assert_called_once_with(
            child, mapping, preset='Check only', comment='fewer changes',
            images=None)
        self.fake.ai_add_annotation.assert_not_called()


class AiSendSelectionTest(unittest.TestCase):
    '''源码直发先保留选区，任务层确认后才调用发送控制器。'''

    def setUp(self):
        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text('alpha beta\nsecond\n', -1)
        self.document = SimpleNamespace(source_buffer=self.buffer)
        self.sender = mock.Mock()
        workspace = mock.Mock()
        workspace.get_active_document.return_value = self.document
        workspace.get_annotation_sender.return_value = self.sender
        self.fake = SimpleNamespace(
            workspace=workspace,
            settings=object(),
            _show_file_template_toast=mock.Mock(),
            _present_annotation_popover=mock.Mock())
        self.fake.ai_send_selection = _AI_SEND_SELECTION.__get__(self.fake)

    def test_confirm_restores_captured_selection_and_sends_task(self):
        start = self.buffer.get_iter_at_offset(0)
        end = self.buffer.get_iter_at_offset(10)
        self.buffer.select_range(start, end)
        self.fake.ai_send_selection()
        self.sender.send_selection.assert_not_called()
        args, kwargs = self.fake._present_annotation_popover.call_args
        self.assertIs(args[0], self.document)
        self.assertEqual((args[1], args[2]), (0, 10))
        self.assertTrue(kwargs['direct_send'])
        self.assertNotIn('initial_preset', kwargs)

        # 弹层抢占焦点可能清掉选区；确认回调必须恢复捕获的范围。
        self.buffer.place_cursor(self.buffer.get_start_iter())
        args[3]('shorter', 'Check only')
        bounds = self.buffer.get_selection_bounds()
        self.assertEqual(tuple(it.get_offset() for it in bounds), (0, 10))
        self.sender.send_selection.assert_called_once_with(
            self.document, preset='Check only', comment='shorter', images=None)

    def test_missing_selection_does_not_open_task_popover(self):
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.fake.ai_send_selection()
        self.fake._present_annotation_popover.assert_not_called()
        self.sender.send_selection.assert_not_called()
        self.fake._show_file_template_toast.assert_called_once()


class AiAddAnnotationTest(unittest.TestCase):

    def test_disabled_agent_still_clears_pending_pdf_anchor(self):
        fake = SimpleNamespace(
            settings=object(), workspace=mock.Mock(),
            _pending_pdf_annotation_target=object(),
            _pending_pdf_annotation_preview=object(),
            _pending_pdf_annotation_anchor={'page': 0})
        _AI_ADD_ANNOTATION(fake)
        self.assertIsNone(fake._pending_pdf_annotation_target)
        self.assertIsNone(fake._pending_pdf_annotation_preview)
        self.assertIsNone(fake._pending_pdf_annotation_anchor)
        self.assertIsNone(fake._pending_pdf_annotation_focus)
        fake.workspace.get_active_document.assert_not_called()


class AiAnnotationFocusSaveTest(unittest.TestCase):

    def test_pending_focus_is_passed_to_model_on_save(self):
        buffer = Gtk.TextBuffer()
        buffer.set_text('selected\n', -1)
        start = buffer.get_iter_at_offset(0)
        end = buffer.get_iter_at_offset(8)
        buffer.select_range(start, end)
        model = mock.Mock()
        document = SimpleNamespace(source_buffer=buffer, ai_annotations=model)
        workspace = mock.Mock()
        workspace.get_active_document.return_value = document
        fake = SimpleNamespace(
            settings=object(), workspace=workspace,
            _pending_pdf_annotation_target=document,
            _pending_pdf_annotation_preview=None,
            _pending_pdf_annotation_anchor=None,
            _pending_pdf_annotation_focus={'text': 'area text', 'kind': 'pdf-text'},
            _valid_pdf_annotation_anchor=mock.Mock())
        fake._present_annotation_popover = mock.Mock()
        fake._show_file_template_toast = mock.Mock()
        _AI_ADD_ANNOTATION_ENABLED(fake)
        on_save = fake._present_annotation_popover.call_args.args[3]
        on_save('comment', 'preset')
        self.assertEqual(model.add_from_selection.call_args.kwargs['focus'],
                         {'text': 'area text', 'kind': 'pdf-text'})
        self.assertIsNone(fake._pending_pdf_annotation_focus)

    def test_popover_dismiss_clears_only_matching_pdf_area(self):
        buffer = Gtk.TextBuffer()
        buffer.set_text('selected\n', -1)
        start = buffer.get_iter_at_offset(0)
        end = buffer.get_iter_at_offset(8)
        buffer.select_range(start, end)
        preview = mock.Mock()
        preview.area_generation = 11
        document = SimpleNamespace(source_buffer=buffer, ai_annotations=mock.Mock())
        workspace = mock.Mock()
        workspace.get_active_document.return_value = document
        fake = SimpleNamespace(
            settings=object(), workspace=workspace,
            _pending_pdf_annotation_target=document,
            _pending_pdf_annotation_preview=preview,
            _pending_pdf_annotation_anchor={'page': 0},
            _pending_pdf_annotation_focus=None,
            _pending_pdf_annotation_area_generation=11,
            _valid_pdf_annotation_anchor=mock.Mock(return_value=None))
        fake._present_annotation_popover = mock.Mock()
        fake._show_file_template_toast = mock.Mock()
        _AI_ADD_ANNOTATION_ENABLED(fake)
        on_dismiss = fake._present_annotation_popover.call_args.kwargs['on_dismiss']
        on_dismiss()
        preview.clear_completed_area.assert_called_once_with(11)

    def test_text_pdf_popover_dismiss_does_not_clear_area(self):
        '''普通 PDF 文字/块批注也有 anchor，但不是 area 请求。'''
        buffer = Gtk.TextBuffer()
        buffer.set_text('selected\n', -1)
        start = buffer.get_iter_at_offset(0)
        end = buffer.get_iter_at_offset(8)
        buffer.select_range(start, end)
        preview = mock.Mock()
        document = SimpleNamespace(source_buffer=buffer, ai_annotations=mock.Mock())
        workspace = mock.Mock()
        workspace.get_active_document.return_value = document
        fake = SimpleNamespace(
            settings=object(), workspace=workspace,
            _pending_pdf_annotation_target=document,
            _pending_pdf_annotation_preview=preview,
            _pending_pdf_annotation_anchor={'page': 0},
            _pending_pdf_annotation_focus=None,
            _pending_pdf_annotation_area_generation=None,
            _valid_pdf_annotation_anchor=mock.Mock(return_value=None))
        fake._present_annotation_popover = mock.Mock()
        fake._show_file_template_toast = mock.Mock()
        _AI_ADD_ANNOTATION_ENABLED(fake)
        on_dismiss = fake._present_annotation_popover.call_args.kwargs['on_dismiss']
        on_dismiss()
        preview.clear_completed_area.assert_not_called()

    def test_popover_dismiss_without_pdf_anchor_does_not_clear_area(self):
        buffer = Gtk.TextBuffer()
        buffer.set_text('selected\n', -1)
        start = buffer.get_iter_at_offset(0)
        end = buffer.get_iter_at_offset(8)
        buffer.select_range(start, end)
        preview = mock.Mock()
        document = SimpleNamespace(source_buffer=buffer, ai_annotations=mock.Mock())
        workspace = mock.Mock()
        workspace.get_active_document.return_value = document
        fake = SimpleNamespace(
            settings=object(), workspace=workspace,
            _pending_pdf_annotation_target=document,
            _pending_pdf_annotation_preview=preview,
            _pending_pdf_annotation_anchor=None,
            _pending_pdf_annotation_focus=None,
            _valid_pdf_annotation_anchor=mock.Mock())
        fake._present_annotation_popover = mock.Mock()
        fake._show_file_template_toast = mock.Mock()
        _AI_ADD_ANNOTATION_ENABLED(fake)
        on_dismiss = fake._present_annotation_popover.call_args.kwargs['on_dismiss']
        on_dismiss()
        preview.clear_completed_area.assert_not_called()


class PdfAnchorTest(unittest.TestCase):

    def setUp(self):
        self.preview = SimpleNamespace(
            pdf_filename='/p/./main.pdf', formal_pdf_version=3,
            page_sizes=[(595, 842), (400, 500)], showing_diff_pdf=False)

    def test_area_anchor_uses_page_rect(self):
        anchor = _PDF_ANCHOR(self.preview, {
            'kind': 'area', 'page': 1, 'rect': (5, 15, 105, 215),
            'line_rects': [], 'image_rects': []})
        self.assertEqual(anchor['page'], 1)
        self.assertEqual(anchor['rect'], (5, 15, 105, 215))

    def test_block_anchor_uses_original_rect_and_formal_version(self):
        anchor = _PDF_ANCHOR(self.preview, {
            'kind': 'block', 'page': 1, 'rect': (10, 20, 30, 40)})
        self.assertEqual(anchor['filename'], os.path.realpath('/p/main.pdf'))
        self.assertEqual(anchor['pdf_version'], 3)
        self.assertEqual(anchor['page'], 1)
        self.assertEqual(anchor['rect'], (10, 20, 30, 40))

    def test_text_anchor_unions_first_selected_page(self):
        anchor = _PDF_ANCHOR(self.preview, {
            'kind': 'text', 'rects': {
                1: SimpleNamespace(x1=30, y1=40, x2=50, y2=60),
                0: SimpleNamespace(x1=10, y1=20, x2=25, y2=35),
            }})
        self.assertEqual(anchor['page'], 0)
        self.assertEqual(anchor['rect'], (10, 20, 25, 35))

    def test_rebuilt_pdf_invalidates_native_anchor(self):
        anchor = _PDF_ANCHOR(self.preview, {
            'kind': 'block', 'page': 0, 'rect': (10, 20, 30, 40)})
        self.preview.formal_pdf_version = 4
        self.assertIsNone(_VALID_PDF_ANCHOR(self.preview, anchor))

    def test_diff_view_invalidates_native_anchor(self):
        anchor = _PDF_ANCHOR(self.preview, {
            'kind': 'block', 'page': 0, 'rect': (10, 20, 30, 40)})
        self.preview.showing_diff_pdf = True
        self.assertIsNone(_VALID_PDF_ANCHOR(self.preview, anchor))


class DocumentForMappingTest(unittest.TestCase):
    '''多 TeX 文件：同文件直接用；include 子文件经 workspace 打开。'''

    def setUp(self):
        self.document = SimpleNamespace(get_filename=lambda: '/p/main.tex')
        self.workspace = mock.Mock()
        self.fake = SimpleNamespace(workspace=self.workspace)
        self.fake._document_for_mapping = _DOC_FOR_MAPPING.__get__(self.fake)

    def test_same_file_returns_document(self):
        result = self.fake._document_for_mapping(
            self.document, {'filename': '/p/main.tex'})
        self.assertIs(result, self.document)
        self.workspace.open_document_by_filename.assert_not_called()

    def test_path_normalization_matches(self):
        result = self.fake._document_for_mapping(
            self.document, {'filename': '/p/./main.tex'})
        self.assertIs(result, self.document)

    def test_child_file_opened_via_workspace(self):
        child = SimpleNamespace()
        self.workspace.open_document_by_filename.return_value = child
        with mock.patch('os.path.isfile', return_value=True):
            result = self.fake._document_for_mapping(
                self.document, {'filename': '/p/chapter.tex'})
        self.assertIs(result, child)
        self.workspace.open_document_by_filename.assert_called_once_with('/p/chapter.tex')

    def test_missing_file_returns_none(self):
        with mock.patch('os.path.isfile', return_value=False):
            result = self.fake._document_for_mapping(
                self.document, {'filename': '/p/gone.tex'})
        self.assertIsNone(result)

    def test_no_filename_returns_none(self):
        self.assertIsNone(self.fake._document_for_mapping(self.document, {}))


class SettleHarness(unittest.TestCase):
    '''_ai_annotate_when_view_settled 共用夹具。

    真实 Gtk.TextBuffer 提供选区，视图用桩；add_tick_callback 只记录
    续帧回调，由测试手动推进（不真进主循环）。
    '''

    STABLE_FRAMES = 8

    def setUp(self):
        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text('\n'.join('line%d' % i for i in range(40)), -1)
        # 选中 line10（offset 60..66）：模拟 PDF 反查映射后的源码选区。
        self.buffer.select_range(self.buffer.get_iter_at_offset(60),
                                 self.buffer.get_iter_at_offset(66))
        self.source_view = mock.Mock()
        self.visible = _rect(0, 0, 500, 500)
        self.end_loc = _rect(10, 90, 60, 20)      # 锚点（选区末尾）在视口内
        self.source_view.get_visible_rect.side_effect = lambda: self.visible
        self.source_view.get_iter_location.side_effect = lambda it: self.end_loc
        self.source_view.buffer_to_widget_coords.return_value = (10, 60)
        self.ticks = []
        self.source_view.add_tick_callback.side_effect = self._record_tick
        self.target = SimpleNamespace(
            source_buffer=self.buffer,
            view=SimpleNamespace(source_view=self.source_view),
            unfold_for_reveal=mock.Mock(),
            scroll_cursor_to_center=mock.Mock())
        self.fake = SimpleNamespace(
            ai_add_annotation=mock.Mock(),
            _pdf_annotation_request_seq=1,
            workspace=None,
            _ai_settle_stable_frames=self.STABLE_FRAMES)
        self.fake._annotation_anchor_rect = _ANCHOR_RECT.__get__(self.fake)
        self.fake._ai_annotate_when_view_settled = _SETTLE.__get__(self.fake)

    def _record_tick(self, callback):
        self.ticks.append(callback)
        return len(self.ticks)

    def _make_target(self, widget_y):
        '''另一个文档的 target：矩形固定，等待链自带独立基准。'''
        view = mock.Mock()
        view.get_visible_rect.return_value = _rect(0, 0, 500, 500)
        view.get_iter_location.return_value = _rect(10, 200, 60, 20)
        view.buffer_to_widget_coords.return_value = (10, widget_y)
        view.add_tick_callback.side_effect = self._record_tick
        return SimpleNamespace(
            source_buffer=self.buffer,
            view=SimpleNamespace(source_view=view),
            unfold_for_reveal=mock.Mock(),
            scroll_cursor_to_center=mock.Mock())

    def _start(self, target=None, deadline=None):
        return self.fake._ai_annotate_when_view_settled(
            target or self.target, deadline=deadline)

    def _advance(self, frames=1):
        '''推进 tick 链：执行上一帧排的续帧回调（未排则什么都不做）。'''
        for _ in range(frames):
            if not self.ticks:
                return
            self.ticks.pop(0)(self.source_view, None)


class ViewSettleTest(SettleHarness):
    '''_ai_annotate_when_view_settled：锚点矩形连续稳定 N 帧才弹窗。'''

    def test_first_frame_defers_and_schedules_tick(self):
        self._start()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertEqual(len(self.ticks), 1)
        # 续帧用 add_tick_callback，回调必须恰好收 (widget, frame_clock)
        # 两个位置参数（多一个 data 形参会 TypeError）。
        self.assertEqual(len(inspect.signature(self.ticks[0]).parameters), 2)

    def test_stable_anchor_pops_after_stable_frames(self):
        self._start()               # 首帧只记基准
        for _ in range(self.STABLE_FRAMES - 1):
            self._advance()
            self.fake.ai_add_annotation.assert_not_called()
        self._advance()             # 稳定计数到阈值 → 弹出
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])

    def test_moving_anchor_resets_stability(self):
        # 滚动/布局仍在变化（矩形每帧不同）：不得提前弹。
        self._start(deadline=float('inf'))
        for i in range(self.STABLE_FRAMES * 3):
            self.source_view.buffer_to_widget_coords.return_value = (
                10, 60 + (i + 1) * 4)
            self._advance()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertTrue(self.ticks)

    def test_deadline_fallback_rescrolls_before_pop(self):
        # 兜底弹出前补一次居中滚动（尽力到位，重锚再修正残余）。
        self._start(deadline=0.0)
        self.target.scroll_cursor_to_center.assert_called_once()
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])

    def test_missing_view_pops_immediately(self):
        # 无视图/buffer 信息的桩文档视为稳定，不阻塞弹窗。
        target = SimpleNamespace()
        self._start(target=target)
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])

    def test_switched_active_document_aborts(self):
        # 等待期间用户切换/关闭了目标文档：静默放弃，不得把批注
        # 落到别的文档的选区上。
        self.fake.workspace = mock.Mock()
        self.fake.workspace.get_active_document.return_value = SimpleNamespace()
        self._start()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertEqual(self.ticks, [])

    def test_parallel_chains_do_not_share_baseline(self):
        # 连续两次批注的等待链并行：基准值随链传参，不互相污染。
        target_b = self._make_target(200)
        self._start()                                  # A 首帧
        self._advance(self.STABLE_FRAMES - 1)          # A 推到差一帧
        self._start(target=target_b)                   # B 首帧
        self.fake.ai_add_annotation.assert_not_called()
        self._advance()                                # A 达阈值 → 弹
        self.fake.ai_add_annotation.assert_called_once()

    def test_stale_request_does_not_clear_new_pending_state(self):
        self.fake.workspace = mock.Mock()
        self.fake.workspace.get_active_document.return_value = SimpleNamespace()
        pending = object()
        self.fake._pending_pdf_annotation_target = pending
        self.fake._ai_annotate_when_view_settled(
            self.target, request_seq=0)
        self.assertIs(self.fake._pending_pdf_annotation_target, pending)
        self.fake.ai_add_annotation.assert_not_called()

    def test_changed_area_generation_does_not_clear_new_pending_state(self):
        preview = SimpleNamespace(area_generation=8)
        pending = object()
        self.fake._pending_pdf_annotation_target = pending
        self.fake._ai_annotate_when_view_settled(
            self.target, preview=preview, area_generation=7)
        self.assertIs(self.fake._pending_pdf_annotation_target, pending)
        self.fake.ai_add_annotation.assert_not_called()


class ScrollArrivalTest(SettleHarness):
    '''回归：滚动值假稳定（scroll_to_mark 尚未生效）不得提前弹窗。

    新激活文档的滚动被 GTK 推迟到布局后，此前锚点仍在视口外；
    必须等选区末尾真正落入可见区（滚动完成）才弹 popover。
    '''

    def _push_to_stable(self):
        self._advance(self.STABLE_FRAMES + 1)

    def test_target_below_viewport_defers_even_when_rect_stable(self):
        self.end_loc = _rect(10, 600, 60, 20)      # 视口 0..500
        self._start(deadline=float('inf'))
        self._push_to_stable()
        self.fake.ai_add_annotation.assert_not_called()
        self.assertTrue(self.ticks)

    def test_scrolling_target_into_view_lets_it_pop(self):
        self.end_loc = _rect(10, 600, 60, 20)
        self._start(deadline=float('inf'))
        self._push_to_stable()
        self.fake.ai_add_annotation.assert_not_called()
        # 滚动完成：锚点入可见区，矩形仍稳定 → 次帧弹出。
        self.end_loc = _rect(10, 120, 60, 20)
        self._advance()
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])

    def test_never_in_view_pops_at_deadline(self):
        self.end_loc = _rect(10, 5000, 60, 20)
        self._start(deadline=0.0)
        self.target.scroll_cursor_to_center.assert_called_once()
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])

    def test_clamped_at_document_top_accepted_with_tolerance(self):
        # 文档首部 GTK 夹紧无法居中：选区末尾在可见区顶上方一行高
        # 容差内仍视为到位。
        self.end_loc = _rect(10, -15, 60, 20)
        self._start(deadline=float('inf'))
        self._push_to_stable()
        self.fake.ai_add_annotation.assert_called_once()

    def test_no_selection_skips_arrival_gate(self):
        self.buffer.select_range(self.buffer.get_iter_at_offset(0),
                                 self.buffer.get_iter_at_offset(0))
        self.end_loc = _rect(10, 5000, 60, 20)
        self._start()
        self.fake.ai_add_annotation.assert_called_once()
        self.assertEqual(self.ticks, [])


class ReanchorTest(unittest.TestCase):
    '''弹出后逐帧重锚：修正跨文件跳转残余布局位移导致的弹窗错位。'''

    def setUp(self):
        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text('line1\nline2\n', -1)
        self.source_view = mock.Mock()
        loc = Gdk.Rectangle()
        loc.x, loc.y, loc.width, loc.height = 10, 40, 60, 20
        self.source_view.get_iter_location.return_value = loc
        self.source_view.buffer_to_widget_coords.return_value = (10, 60)
        self.frame_clock = mock.Mock()
        self.source_view.get_frame_clock.return_value = self.frame_clock
        self.document = SimpleNamespace(
            source_buffer=self.buffer,
            view=SimpleNamespace(source_view=self.source_view))
        self.popover = mock.Mock()
        self.popover.get_visible.return_value = True
        self.workspace = mock.Mock()
        self.workspace.get_active_document.return_value = self.document
        self.fake = SimpleNamespace(
            workspace=self.workspace,
            _ai_reanchor_stable_frames=20)
        self.fake._annotation_anchor_rect = _ANCHOR_RECT.__get__(self.fake)
        self.fake._ai_reanchor_annotation_popover = _REANCHOR.__get__(self.fake)

    @property
    def _rect_key(self):
        return (10, 60, 60, 20)

    def _reanchor(self, last_rect_key=None, stable=0, seq=0):
        self.fake._ai_reanchor_annotation_popover(
            self.document, self.popover, 5, last_rect_key, stable, None, seq)

    def _tick_handlers(self):
        return [c.args[0] for c in
                self.source_view.add_tick_callback.call_args_list]

    def test_first_call_reanchors_and_schedules_next_frame(self):
        # 首帧不查 visible（popup 的 map 异步）；重算锚点并挂下一帧。
        self._reanchor()
        self.popover.set_pointing_to.assert_called_once()
        rect = self.popover.set_pointing_to.call_args.args[0]
        self.assertEqual((rect.x, rect.y), (10, 60))
        self.assertEqual(len(self._tick_handlers()), 1)

    def test_tick_recomputes_shifted_anchor(self):
        self._reanchor()
        # 残余位移：坐标换算变化 → 下一帧 pointing 跟随修正。
        self.source_view.buffer_to_widget_coords.return_value = (10, 200)
        # tick 回调签名 (widget, frame_clock)，返回 False 即自动注销 ——
        # 曾误用 frame_clock.connect('after-paint') 并多带一个 data
        # 形参，运行期抛 TypeError 弹「unexpected error」对话框。
        self.assertEqual(self._tick_handlers()[0](self.source_view,
                                                 self.frame_clock), False)
        rect = self.popover.set_pointing_to.call_args.args[0]
        self.assertEqual((rect.x, rect.y), (10, 200))
        self.assertEqual(len(self._tick_handlers()), 2)

    def test_tick_callback_matches_gtk_tick_signature(self):
        # Gtk.Widget.add_tick_callback 的回调固定收 (widget, frame_clock)：
        # 参数个数不符会在主循环里抛 TypeError 而不是在这里。
        self._reanchor()
        handler = self._tick_handlers()[0]
        params = list(inspect.signature(handler).parameters.values())
        self.assertEqual([p.name for p in params], ['widget', 'frame_clock'])

    def test_closed_popover_stops(self):
        self.popover.get_visible.return_value = False
        self._reanchor(stable=1)
        self.popover.set_pointing_to.assert_not_called()
        self.source_view.add_tick_callback.assert_not_called()

    def test_switched_document_stops(self):
        self.workspace.get_active_document.return_value = SimpleNamespace()
        self._reanchor(stable=1)
        self.popover.set_pointing_to.assert_not_called()

    def test_stable_frame_cap_stops(self):
        # 清零制：矩形连续 _ai_reanchor_stable_frames 帧不变即停。
        cap = self.fake._ai_reanchor_stable_frames
        self._reanchor(last_rect_key=self._rect_key, stable=cap - 1)
        self.popover.set_pointing_to.assert_not_called()
        self.source_view.add_tick_callback.assert_not_called()

    def test_superseded_by_new_popup_stops(self):
        # 连续批注重用同一 popover：旧重锚链（seq 落后）不得用旧
        # end_offset 覆盖新弹窗的 pointing。
        self.fake._ai_popover_seq = 2
        self._reanchor(stable=1)   # seq 默认 0 ≠ 2
        self.popover.set_pointing_to.assert_not_called()
        self.source_view.add_tick_callback.assert_not_called()

    def test_anchor_rect_fallback_api(self):
        # 旧 PyGObject 命名：buffer_to_window_coords 兜底。
        del self.source_view.buffer_to_widget_coords
        self.source_view.buffer_to_window_coords.return_value = (10, 60)
        rect = self.fake._annotation_anchor_rect(self.document, 5)
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (10, 60, 60, 20))
        self.source_view.buffer_to_window_coords.assert_called_once_with(
            Gtk.TextWindowType.WIDGET, 10, 60)


class PresentPopoverAnchorModeTest(unittest.TestCase):
    '''重锚链必须沿用弹出时选定的坐标系。

    正常模式下 popover 挂在 source_view 上；即使这条批注来自 PDF 选区
    （pending 里带着画布锚点），重锚也只能用源码 widget 矩形。把画布
    坐标塞给 source_view 上的 popover，会被 GTK 当成源码坐标而甩到
    窗口边缘——这正是「批注弹窗贴顶边」的成因。
    '''

    def _present(self, canvas_anchored):
        parent = object()
        rect = object()
        popover = mock.Mock()
        preview = object()
        anchor = {'page': 0, 'rect': (1, 2, 3, 4)}
        fake = SimpleNamespace(
            _ai_annotation_popover=popover,
            settings=SimpleNamespace(get_value=lambda *args: []),
            _annotation_anchor_target=mock.Mock(
                return_value=(parent, rect, canvas_anchored)),
            _ai_reanchor_annotation_popover=mock.Mock())
        _PRESENT_POPOVER(fake, object(), 0, 8, mock.Mock(),
                         pdf_preview=preview, pdf_anchor=anchor)
        return popover, fake, preview, anchor

    def test_source_anchor_drops_pdf_canvas_coords_for_reanchor(self):
        popover, fake, _preview, _anchor = self._present(False)
        popover.present_for.assert_called_once()
        kwargs = fake._ai_reanchor_annotation_popover.call_args.kwargs
        self.assertIsNone(kwargs.get('pdf_preview'))
        self.assertIsNone(kwargs.get('pdf_anchor'))

    def test_pdf_canvas_anchor_keeps_pdf_coords_for_reanchor(self):
        _popover, fake, preview, anchor = self._present(True)
        kwargs = fake._ai_reanchor_annotation_popover.call_args.kwargs
        self.assertIs(kwargs.get('pdf_preview'), preview)
        self.assertIs(kwargs.get('pdf_anchor'), anchor)


class DirectSendDefaultPresetTest(unittest.TestCase):
    '''默认任务按内置身份解析，不能被占用旧名的自定义项顶替。'''

    def test_renamed_builtin_wins_over_same_named_custom_preset(self):
        builtin = {
            'id': 'stable-improve', 'builtin_id': 'improve-writing',
            'name': 'Polish', 'legacy_names': ['Improve writing'],
            'instruction': 'improve builtin'}
        custom = {
            'id': 'custom-old-name', 'name': 'Improve writing',
            'instruction': 'custom instruction'}
        popover = mock.Mock()
        sender = mock.Mock()
        sender._direct_send_presets.return_value = [builtin, custom]
        fake = SimpleNamespace(
            _ai_direct_send_popover=popover,
            workspace=mock.Mock(),
            _annotation_anchor_target=mock.Mock(
                return_value=(object(), object(), False)),
            _ai_reanchor_annotation_popover=mock.Mock())
        fake.workspace.get_annotation_sender.return_value = sender

        _PRESENT_POPOVER(
            fake, object(), 0, 8, mock.Mock(), direct_send=True)

        kwargs = popover.present_for.call_args.kwargs
        self.assertEqual(kwargs['preset'], 'stable-improve')


class PresentationAnchorTest(unittest.TestCase):
    '''演示模式 popover 锚定：必须挂到 PDF 画布。

    源码列位于被设为 insensitive 的 mode_stack 内，popover 若仍挂在
    source_view 上会整块变灰（灵敏度沿父链继承），位置也落在被遮住的
    源码列。演示中改用 PDF 锚点换算画布矩形。
    '''

    def setUp(self):
        self.drawing_area = mock.Mock()
        self.viewport = mock.Mock()
        self.viewport.get_width.return_value = 300
        self.viewport.get_height.return_value = 200
        self.source_view = mock.Mock()
        preview = SimpleNamespace(
            view=SimpleNamespace(
                drawing_area=self.drawing_area,
                content=SimpleNamespace(view=self.viewport)),
            original_to_canvas=lambda page, x, y: (100 + x * 2, 200 + y * 2))
        self.preview = preview
        self.document = SimpleNamespace(
            view=SimpleNamespace(source_view=self.source_view))
        self.workspace = mock.Mock()
        self.workspace.is_preview_presentation.return_value = True
        self.fake = SimpleNamespace(
            workspace=self.workspace,
            _get_preview=lambda: preview)
        self.fake._annotation_anchor_target = _ANCHOR_TARGET.__get__(self.fake)
        self.fake._center_rect = _CENTER_RECT
        self.fake._pdf_anchor_canvas_rect = _PDF_CANVAS_RECT
        self.fake._annotation_anchor_rect = mock.Mock()

    def test_presentation_anchors_on_pdf_canvas(self):
        parent, rect, canvas = self.fake._annotation_anchor_target(
            self.document, 5, self.preview,
            {'page': 0, 'rect': (10, 20, 30, 50)})
        self.assertIs(parent, self.drawing_area)
        self.assertTrue(canvas)
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (120, 240, 40, 60))
        self.fake._annotation_anchor_rect.assert_not_called()

    def test_presentation_without_pdf_anchor_centers_on_viewport(self):
        parent, rect, canvas = self.fake._annotation_anchor_target(
            self.document, 5, self.preview, None)
        self.assertIs(parent, self.viewport)
        self.assertTrue(canvas)
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (150, 100, 1, 1))

    def test_presentation_falls_back_to_preview_target(self):
        # 源码快捷键触发时没有 pending preview：仍要挂到当前预览画布，
        # 不能退回 source_view。
        parent, rect, canvas = self.fake._annotation_anchor_target(
            self.document, 5, None, None)
        self.assertIs(parent, self.viewport)
        self.assertTrue(canvas)
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (150, 100, 1, 1))

    def test_normal_mode_anchor_stays_on_source_view(self):
        self.workspace.is_preview_presentation.return_value = False
        source_rect = mock.Mock()
        self.fake._annotation_anchor_rect.return_value = source_rect
        parent, rect, canvas = self.fake._annotation_anchor_target(
            self.document, 5, None, None)
        self.assertIs(parent, self.source_view)
        self.assertIs(rect, source_rect)
        self.assertFalse(canvas)

    def test_invalid_anchor_falls_back_to_viewport(self):
        parent, rect, canvas = self.fake._annotation_anchor_target(
            self.document, 5, self.preview,
            {'page': -1, 'rect': (0, 0, 1, 1)})
        self.assertIs(parent, self.viewport)
        self.assertTrue(canvas)
        self.assertEqual((rect.width, rect.height), (1, 1))

    def test_canvas_rect_takes_min_max_and_min_size(self):
        preview = SimpleNamespace(
            original_to_canvas=lambda page, x, y: (400 - y, 300 - x))
        rect = _PDF_CANVAS_RECT(
            preview, {'page': 0, 'rect': (10, 20, 30, 50)})
        # 角点逆序也要取 min/max；旋转后的轴对齐矩形同理。
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (350, 270, 30, 20))

        flat = _PDF_CANVAS_RECT(
            preview, {'page': 0, 'rect': (10, 20, 10, 20)})
        self.assertEqual((flat.width, flat.height), (1, 1))


if __name__ == '__main__':
    unittest.main()
