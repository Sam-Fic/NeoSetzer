#!/usr/bin/env python3
# coding: utf-8
#
# diff 改动导航（上一处 / 下一处）的核心状态与接线。
#
# 三条约定：
#   - 下标是 diff_rectangles 的下标（0-based），与矩形里的 n 分开——点击
#     高亮时按 n 反查下标同步，两套编号不混用；
#   - 两端不循环：审阅有终点，最后一处再点"下一处"跳回第一处会分不清
#     "看完了"还是"又开始了"；
#   - 进入 diff 视图时布局可能还没建好（diff PDF 页尺寸与正式 PDF 不同会
#     作废 layout）：这次定位挂起，等布局建好补跳，不能静默丢失。
#
# 方法用 ast 抽取到假对象上测（同 test_preview_no_flash_on_rebuild 范式），
# 不构造真 GTK 控件。

import ast
import os
import unittest
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = 'setzer/document/preview/preview.py'
CONTROLLER = 'setzer/document/preview/preview_controller.py'

METHODS = ['jump_to_diff_change', 'step_diff_change',
           'sync_diff_change_from_click', '_apply_pending_diff_jump',
           'visible_diff_rectangles', 'reanchor_diff_change',
           '_resolve_diff_change_path', '_same_file_path',
           '_diff_change_line_span', '_diff_source_position',
           '_diff_clicked_pdf_coordinates', '_diff_clicked_pdf_line',
           '_diff_synctex_meta', '_diff_source_candidates',
           '_diff_backward_sync', '_diff_backward_sync_fallback',
           'can_forward_sync_diff',
           '_diff_pdf_lines', '_diff_pdf_rectangle_for_source_text',
           '_diff_source_line_text', '_diff_source_context',
           '_forward_sync_diff_by_text', '_forward_sync_diff_by_synctex',
           '_pick_diff_synctex_rectangle', 'forward_sync_diff']


def load_methods(relative_path, class_name, method_names):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    from setzer.helpers.synctex_line_repair import (
        has_matchable_source_text, has_matchable_text, match_pdf_line,
        match_pdf_stream_line, match_source_position,
    )
    from setzer.helpers import synctex_query
    namespace = {
        'os': os, 'has_matchable_text': has_matchable_text,
        'has_matchable_source_text': has_matchable_source_text,
        'match_pdf_line': match_pdf_line,
        'match_pdf_stream_line': match_pdf_stream_line,
        'match_source_position': match_source_position,
        'synctex_query': synctex_query,
    }
    found = {}
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in method_names:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'),
                 namespace)
            found[node.name] = namespace[node.name]
    missing = set(method_names) - set(found)
    if missing:
        raise AssertionError('missing methods: {}'.format(sorted(missing)))
    return found


def rect(n, page=1):
    return {'page': page, 'h': 10, 'v': 20, 'width': 30, 'height': 5,
            'kind': 'add', 'n': n}


class FakePreview:
    def __init__(self, rects=None, layout=object()):
        self.diff_rectangles = list(rects or [])
        self.diff_change_index = None
        self.diff_accepted_blocks = set()
        self._pending_diff_jump = False
        self.layout = layout
        self.codes = []
        self.scrolled = []
        self.centered = []
        self.flashed = []
        self.showing_diff_pdf = False
        self.diff_result = None
        self.diff_result_usable = False
        self.document = SimpleNamespace(
            get_filename=lambda: '/proj/main.tex')
        self.delivered = []

    def _deliver_backward_sync(self, position, refinement, reason=None):
        self.delivered.append((position, refinement))

    def add_change_code(self, code):
        self.codes.append(code)

    def _scroll_to_rectangle(self, rectangle, center=False):
        if self.layout is None:
            return False
        self.scrolled.append(rectangle)
        self.centered.append(center)
        return True

    def show_synctex_rectangles(self, rectangles):
        self.flashed.append(rectangles)


for _name, _fn in load_methods(PREVIEW, 'Preview', METHODS).items():
    setattr(FakePreview, _name, _fn)


class JumpTest(unittest.TestCase):

    def test_jump_clamps_and_scrolls(self):
        preview = FakePreview([rect(1), rect(2, page=2)])
        self.assertTrue(preview.jump_to_diff_change(5))
        self.assertEqual(preview.diff_change_index, 1)
        self.assertEqual(preview.scrolled[-1]['n'], 2)
        self.assertTrue(preview.jump_to_diff_change(-3))
        self.assertEqual(preview.diff_change_index, 0)

    def test_jump_without_rectangles_is_noop(self):
        preview = FakePreview([])
        self.assertFalse(preview.jump_to_diff_change(0))
        self.assertIsNone(preview.diff_change_index)

    def test_jump_centers_the_target_and_flashes_it(self):
        preview = FakePreview([rect(1), rect(2, page=2)])
        preview.jump_to_diff_change(1)
        self.assertTrue(preview.centered[-1])
        self.assertEqual(preview.flashed[-1][0]['n'], 2)

    def test_jump_emits_position_change_only_on_move(self):
        preview = FakePreview([rect(1), rect(2)])
        preview.jump_to_diff_change(0)
        preview.jump_to_diff_change(0)
        self.assertEqual(preview.codes.count('diff_position_changed'), 1)

    def test_missing_layout_defers_jump(self):
        # 布局未建好：定位挂起，等 setup_layout_and_zoom_levels 补跳。
        preview = FakePreview([rect(1)], layout=None)
        self.assertFalse(preview.jump_to_diff_change(0))
        self.assertTrue(preview._pending_diff_jump)
        preview.layout = object()
        preview._apply_pending_diff_jump()
        self.assertFalse(preview._pending_diff_jump)
        self.assertEqual(preview.scrolled[-1]['n'], 1)
        self.assertTrue(preview.centered[-1])
        self.assertEqual(preview.flashed[-1][0]['n'], 1)


class StepTest(unittest.TestCase):

    def test_step_does_not_wrap(self):
        preview = FakePreview([rect(1), rect(2)])
        preview.jump_to_diff_change(1)
        preview.step_diff_change(1)
        self.assertEqual(preview.diff_change_index, 1)
        preview.jump_to_diff_change(0)
        preview.step_diff_change(-1)
        self.assertEqual(preview.diff_change_index, 0)

    def test_step_from_unset_index_starts_at_first(self):
        preview = FakePreview([rect(1), rect(2)])
        preview.step_diff_change(1)
        self.assertEqual(preview.diff_change_index, 1)


class ReanchorTest(unittest.TestCase):
    '''接受一块后重锚：接受当前块不得跳过下一处。'''

    def _preview(self):
        preview = FakePreview([rect(1), rect(2), rect(3)])
        for rectangle, block_id in zip(preview.diff_rectangles,
                                       ('a', 'b', 'c')):
            rectangle['block_id'] = block_id
        preview.jump_to_diff_change(0)
        return preview

    def test_accept_current_falls_to_next_without_stepping(self):
        preview = self._preview()
        preview.diff_accepted_blocks.add('a')
        preview.reanchor_diff_change('a')   # 接受的正是当前块
        self.assertEqual(preview.diff_change_index, 0)  # 列表左移，0 已是 b

    def test_accept_other_block_keeps_current(self):
        preview = self._preview()
        preview.jump_to_diff_change(2)      # 当前在 c
        preview.diff_accepted_blocks.add('a')
        preview.reanchor_diff_change('c')
        self.assertEqual(preview.diff_change_index, 1)  # c 左移后下标 1

    def test_accept_last_clamps_to_remaining_last(self):
        preview = self._preview()
        preview.jump_to_diff_change(2)
        preview.diff_accepted_blocks.add('c')
        preview.reanchor_diff_change('c')
        self.assertEqual(preview.diff_change_index, 1)


class ClickSyncTest(unittest.TestCase):
    def test_click_sync_by_change_n(self):
        preview = FakePreview([rect(1), rect(5), rect(9)])
        self.assertEqual(preview.sync_diff_change_from_click(5), 1)
        self.assertEqual(preview.diff_change_index, 1)
        # 点击同步不滚动：用户已经在那儿。
        self.assertEqual(preview.scrolled, [])

    def test_click_sync_unknown_n_keeps_state(self):
        preview = FakePreview([rect(1)])
        self.assertIsNone(preview.sync_diff_change_from_click(42))
        self.assertIsNone(preview.diff_change_index)


class DiffSourceSyncTest(unittest.TestCase):
    '''Diff 视图下源码 ↔ diff PDF 的双向跳转映射。'''

    def _preview(self, changes, rects=None, cursor_line=0):
        preview = FakePreview(rects or [rect(c['n']) for c in changes])
        preview.showing_diff_pdf = True
        preview.diff_result_usable = True
        preview.diff_result = {'changes': changes}
        position = SimpleNamespace(get_line=lambda: cursor_line)
        preview._active_document = SimpleNamespace(
            get_filename=lambda: '/proj/main.tex',
            source_buffer=SimpleNamespace(
                get_insert=lambda: object(),
                get_iter_at_mark=lambda mark: position))
        return preview

    def test_can_forward_sync_diff_does_not_require_visible_diff(self):
        changes = [{'n': 1, 'file': 'main.tex', 'line': 5}]
        preview = self._preview(changes)
        self.assertTrue(preview.can_forward_sync_diff())
        preview.showing_diff_pdf = False
        self.assertFalse(preview.can_forward_sync_diff())
        preview.showing_diff_pdf = True
        preview.diff_rectangles = []
        self.assertTrue(preview.can_forward_sync_diff())

    def test_forward_sync_jumps_to_change_on_cursor_line(self):
        changes = [{'n': 1, 'file': 'main.tex', 'line': 5},
                   {'n': 2, 'file': 'main.tex', 'line': 3}]
        preview = self._preview(changes, cursor_line=4)  # 1-based line 5
        self.assertTrue(preview.forward_sync_diff(preview._active_document))
        self.assertEqual(preview.diff_change_index, 0)
        self.assertEqual(preview.scrolled[-1]['n'], 1)

    def test_forward_sync_matches_multiline_new_text(self):
        changes = [{'n': 1, 'file': 'main.tex', 'line': 5,
                    'new_text': 'a\nb\n'}]
        preview = self._preview(changes, cursor_line=5)  # 1-based line 6
        self.assertTrue(preview.forward_sync_diff(preview._active_document))
        self.assertEqual(preview.diff_change_index, 0)

    def test_forward_sync_skips_other_files_and_uses_nearest(self):
        changes = [{'n': 1, 'file': 'other.tex', 'line': 2},
                   {'n': 2, 'file': 'main.tex', 'line': 10},
                   {'n': 3, 'file': 'main.tex', 'line': 30}]
        preview = self._preview(changes, cursor_line=11)  # line 12
        self.assertTrue(preview.forward_sync_diff(preview._active_document))
        self.assertEqual(preview.scrolled[-1]['n'], 2)

    def test_forward_sync_returns_false_without_matching_change(self):
        changes = [{'n': 1, 'file': 'other.tex', 'line': 2}]
        preview = self._preview(changes)
        self.assertFalse(preview.forward_sync_diff(preview._active_document))

    def test_backward_sync_uses_change_file_and_line(self):
        change = {'n': 1, 'file': 'main.tex', 'line': 7}
        preview = FakePreview([rect(1)])
        preview.diff_change_at = lambda x, y: change
        self.assertTrue(preview._diff_backward_sync(10, 20))
        self.assertEqual(len(preview.delivered), 1)
        position, refinement = preview.delivered[0]
        self.assertIsNone(refinement)
        self.assertEqual(position['filename'], '/proj/main.tex')
        self.assertEqual(position['line'], 7)
        self.assertTrue(position['exact'])

    def test_backward_sync_falls_back_to_pdf_text_outside_changes(self):
        preview = FakePreview([])
        preview.diff_change_at = lambda x, y: None
        preview._diff_clicked_pdf_line = lambda x, y: '这是未改动的正文行'
        preview._diff_source_candidates = lambda: [
            ('/proj/main.tex', ['\\section{开头}', '这是未改动的正文行', '后续'])]
        self.assertTrue(preview._diff_backward_sync(10, 20))
        self.assertEqual(preview.delivered[-1][0]['filename'],
                         '/proj/main.tex')
        self.assertEqual(preview.delivered[-1][0]['line'], 2)

    def test_forward_sync_falls_back_to_pdf_text_outside_changes(self):
        class Buffer:
            def get_insert(self):
                return object()
            def get_iter_at_mark(self, mark):
                return SimpleNamespace(get_line=lambda: 9)
            def get_iter_at_line(self, line):
                return SimpleNamespace(copy=lambda: SimpleNamespace(
                    ends_line=lambda: False, forward_to_line_end=lambda: None))
            def get_text(self, start, end, include_hidden):
                return '这是未改动的正文行'
        changes = [{'n': 1, 'file': 'main.tex', 'line': 5}]
        preview = self._preview(changes, cursor_line=9)
        preview._active_document.source_buffer = Buffer()
        preview._diff_pdf_lines = lambda: [{
            'page': 2, 'h': 10, 'v': 40, 'width': 80, 'height': 10,
            'text': '这是未改动的正文行'}]
        self.assertTrue(preview.forward_sync_diff(preview._active_document))
        self.assertEqual(preview.scrolled[-1]['page'], 2)
        self.assertEqual(preview.diff_change_index, None)

    def test_source_line_text_accepts_pyobject_tuple_iter(self):
        class Iter:
            def copy(self):
                return self
            def ends_line(self):
                return False
            def forward_to_line_end(self):
                return None
        class Buffer:
            def get_iter_at_line(self, line):
                return (line == 6, Iter())
            def get_text(self, start, end, include_hidden):
                return '表格行'
        document = SimpleNamespace(source_buffer=Buffer())
        self.assertEqual(
            FakePreview._diff_source_line_text(document, 7), '表格行')
        self.assertIsNone(
            FakePreview._diff_source_line_text(document, 99))

    def test_backward_sync_ignores_click_without_text_match(self):
        preview = FakePreview([rect(1)])
        preview.diff_change_at = lambda x, y: None
        preview._diff_clicked_pdf_line = lambda x, y: None
        self.assertFalse(preview._diff_backward_sync(10, 20))
        self.assertEqual(preview.delivered, [])


class WiringGuardTest(unittest.TestCase):
    '''show_diff_pdf 落第一处 / 结束清下标 / 控制器点击先同步。'''

    def test_show_diff_pdf_lands_on_first_change(self):
        source = (ROOT / PREVIEW).read_text(encoding='utf-8')
        start = source.index('def show_diff_pdf')
        end = source.index('\n    def ', start + 1)
        block = source[start:end]
        self.assertIn('self.diff_change_index', block)
        self.assertIn('_scroll_to_rectangle', block)
        self.assertIn('_pending_diff_jump', block)

    def test_end_review_clears_navigation(self):
        source = (ROOT / PREVIEW).read_text(encoding='utf-8')
        start = source.index('def end_diff_review')
        end = source.index('\n    def ', start + 1)
        self.assertIn('self.diff_change_index = None', source[start:end])

    def test_controller_syncs_before_opening_dialog(self):
        source = (ROOT / CONTROLLER).read_text(encoding='utf-8')
        sync = source.index('sync_diff_change_from_click')
        dialog = source.index('_show_diff_change_dialog(change)', sync)
        self.assertLess(sync, dialog)

    def test_diff_mode_forward_sync_wiring(self):
        actions = (ROOT / 'setzer/workspace/actions/actions.py').read_text(
            encoding='utf-8')
        controller = (ROOT / 'setzer/document/document_controller.py').read_text(
            encoding='utf-8')
        self.assertIn('forward_sync_diff', actions)
        self.assertIn('can_forward_sync_diff', actions)
        self.assertIn('can_forward_sync_diff', controller)
        self.assertIn('_diff_backward_sync', (ROOT / PREVIEW).read_text(
            encoding='utf-8'))



if __name__ == '__main__':
    unittest.main()
