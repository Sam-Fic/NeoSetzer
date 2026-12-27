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

'''回归：编译不再让 PDF 预览自动滚动（只保留高亮）。

手动 F5 / 保存并编译 / 自动编译都走 build_and_forward_sync，正向同步结果
此前无条件调用 set_synctex_rectangles → _scroll_to_rectangle，把视野拽回
编辑器光标。现在只有独立的正向同步动作（build_mode == 'forward_sync'，
如 F7）才滚动；编译附带的同步只闪高亮，不移动视野。

方法体经 AST 提取 exec，注入轻量桩，不依赖 GTK 显示。
'''

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / 'setzer' / 'document' / 'preview' / 'preview.py'
BUILD_SYSTEM = ROOT / 'setzer' / 'document' / 'build_system' / 'build_system.py'
PRESENTER = ROOT / 'setzer' / 'workspace' / 'preview_panel' / 'preview_panel_presenter.py'


def _load_method(path, class_name, method_name, namespace=None):
    '''把类里的某个方法 exec 到隔离 namespace，返回可调用的独立函数。'''
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    ns = dict(namespace or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), 'exec'), ns)
    return ns[method_name]


RECTS = [{'page': 3, 'h': 10.0, 'v': 20.0, 'width': 5.0, 'height': 5.0}]


class SetSynctexScrollTest(unittest.TestCase):
    '''Preview.set_synctex_rectangles 的滚动开关。'''

    def setUp(self):
        self.method = _load_method(PREVIEW, 'Preview', 'set_synctex_rectangles')

    def _model(self):
        return SimpleNamespace(
            layout=object(),
            show_synctex_rectangles=mock.Mock(),
            _scroll_to_rectangle=mock.Mock(return_value=True),
            _scroll_to_rectangles=mock.Mock(return_value=True),
            add_change_code=mock.Mock())

    def test_scroll_false_still_highlights_but_does_not_scroll(self):
        model = self._model()
        self.method(model, RECTS, scroll=False)
        model.show_synctex_rectangles.assert_called_once_with(RECTS)
        model._scroll_to_rectangles.assert_not_called()
        # synctex_forward 只用于让独立预览窗口 present：编译同步不该抬窗。
        model.add_change_code.assert_not_called()

    def test_scroll_true_keeps_explicit_jump(self):
        model = self._model()
        self.method(model, RECTS, scroll=True)
        # center_y=True：落点纵向居中，不再贴顶；整组矩形一起传，多行命中
        # 才不会只盯第一行。
        model._scroll_to_rectangles.assert_called_once_with(
            RECTS, center_y=True, animate=True)
        model.add_change_code.assert_called_once_with('synctex_forward')

    def test_default_still_scrolls(self):
        model = self._model()
        self.method(model, RECTS)
        model._scroll_to_rectangles.assert_called_once_with(
            RECTS, center_y=True, animate=True)

    def test_empty_result_does_not_raise_detached_window(self):
        model = self._model()
        self.method(model, [])
        model._scroll_to_rectangles.assert_not_called()
        model.add_change_code.assert_not_called()

    def test_out_of_range_result_does_not_raise_detached_window(self):
        model = self._model()
        model._scroll_to_rectangles.return_value = False
        self.method(model, RECTS)
        model.add_change_code.assert_not_called()


class BuildForwardSyncScrollTest(unittest.TestCase):
    '''编译结果消费：只有显式 forward_sync 模式才允许滚动预览。'''

    def setUp(self):
        self.method = _load_method(BUILD_SYSTEM, 'BuildSystem', '_consume_build_result',
                                   {'LaTeXDB': mock.Mock()})

    def _run(self, build_mode):
        preview = SimpleNamespace(set_synctex_rectangles=mock.Mock())
        model = SimpleNamespace(
            document=SimpleNamespace(preview=preview),
            forward_sync_arguments={},
            build_mode=build_mode,
            _phitex_synctex_lines_unreliable=mock.Mock(return_value=False),
            show_build_state=mock.Mock(),
            change_build_state=mock.Mock())
        self.method(model, {'build': None, 'forward_sync': RECTS,
                            'backward_sync': None})
        return preview

    def test_build_does_not_scroll(self):
        preview = self._run('build_and_forward_sync')
        preview.set_synctex_rectangles.assert_called_once()
        self.assertFalse(preview.set_synctex_rectangles.call_args.kwargs['scroll'])

    def test_explicit_forward_sync_still_scrolls(self):
        preview = self._run('forward_sync')
        preview.set_synctex_rectangles.assert_called_once()
        self.assertTrue(preview.set_synctex_rectangles.call_args.kwargs['scroll'])


class FailedBuildPdfRetentionTest(unittest.TestCase):
    '''构建失败且没有候选 PDF 时，只标记旧 PDF，不触发重新加载。'''

    def setUp(self):
        self.method = _load_method(BUILD_SYSTEM, 'BuildSystem', '_consume_build_result',
                                   {'LaTeXDB': mock.Mock()})

    def test_failed_build_does_not_request_pdf_reload(self):
        preview = SimpleNamespace(
            poppler_document=object(),
            set_pdf_filename=mock.Mock(),
            set_pdf_is_stale=mock.Mock())
        document = SimpleNamespace(preview=preview, add_change_code=mock.Mock())
        model = SimpleNamespace(
            document=document,
            show_build_state=mock.Mock(),
            change_build_state=mock.Mock(),
            _show_build_error_dialog=mock.Mock())
        result = {
            'build': {
                'pdf_filename': None,
                'error': 'interpreter_missing',
                'error_arg': 'pdflatex',
            },
            'forward_sync': None,
            'backward_sync': None,
        }

        self.method(model, result)
        preview.set_pdf_filename.assert_not_called()
        preview.set_pdf_is_stale.assert_called_once_with(True)
        document.add_change_code.assert_not_called()


class StaleBannerLabelTest(unittest.TestCase):
    '''失败构建保留旧 PDF 时，工具栏必须给出「显示的是上一版」提示。

    该提示只在 PDF 档、非 PhiTeX 常驻自动构建时出现：后者每 150ms 一轮，
    提示会不停闪合，错误已有行内波浪线与按钮计数表达。'''

    STALE_MESSAGE = 'Build failed — showing the previous PDF'

    def setUp(self):
        self.method = _load_method(
            PRESENTER, 'PreviewPanelPresenter', 'update_label',
            {'_': lambda text: text,
             'Gtk': SimpleNamespace(
                 AccessibleProperty=SimpleNamespace(DESCRIPTION='DESCRIPTION')),
             'a11y': SimpleNamespace(update_property=lambda *args: None)})

    def _run(self, mode='pdf', stale=True, hide=False, has_pdf=True):
        preview = SimpleNamespace(
            pdf_is_stale=stale,
            is_typst_preview=False,
            poppler_document=(SimpleNamespace(get_n_pages=lambda: 3)
                              if has_pdf else None),
            layout=None,
            view=SimpleNamespace(
                content=SimpleNamespace(scrolling_offset_y=0)))
        stale_label = mock.Mock()
        model = SimpleNamespace(
            mode=mode,
            document=SimpleNamespace(preview=preview),
            view=SimpleNamespace(
                page_spin=mock.Mock(),
                paging_of_label=mock.Mock(),
                stale_label=stale_label),
            _hide_stale_banner=lambda document: hide)
        self.method(model)
        return stale_label

    def test_banner_shown_while_previous_pdf_is_retained(self):
        stale_label = self._run()
        stale_label.set_text.assert_called_once_with(self.STALE_MESSAGE)

    def test_banner_hidden_after_successful_load(self):
        stale_label = self._run(stale=False)
        stale_label.set_text.assert_called_once_with('')

    def test_banner_hidden_in_diff_mode(self):
        stale_label = self._run(mode='diff')
        stale_label.set_text.assert_called_once_with('')

    def test_banner_suppressed_for_phitex_auto_build(self):
        stale_label = self._run(hide=True)
        stale_label.set_text.assert_called_once_with('')


class _FakeIter:
    def __init__(self, buffer, line, offset):
        self.buffer = buffer
        self.line = line
        self.offset = offset

    def get_line(self):
        return self.line

    def get_line_offset(self):
        return self.offset

    def copy(self):
        return _FakeIter(self.buffer, self.line, self.offset)

    def set_line_offset(self, offset):
        self.offset = offset

    def ends_line(self):
        return self.offset >= len(self.buffer.lines[self.line])

    def forward_to_line_end(self):
        self.offset = len(self.buffer.lines[self.line])


class _FakeBuffer:
    def __init__(self, text, line=0, offset=0):
        self.lines = text.split('\n')
        self.insert = _FakeIter(self, line, offset)
        self.full_reads = 0

    def get_insert(self):
        return self.insert

    def get_iter_at_mark(self, mark):
        return self.insert.copy()

    def get_start_iter(self):
        self.full_reads += 1
        return _FakeIter(self, 0, 0)

    def get_end_iter(self):
        self.full_reads += 1
        return _FakeIter(self, len(self.lines) - 1,
                         len(self.lines[-1]))

    def get_iter_at_line(self, line):
        return (True, _FakeIter(self, line, 0))

    def get_text(self, start, end, include_hidden):
        if start.line == end.line:
            return self.lines[start.line][start.offset:end.offset]
        middle = self.lines[start.line:end.line + 1]
        middle[0] = middle[0][start.offset:]
        middle[-1] = middle[-1][:end.offset]
        return '\n'.join(middle)


class ForwardSyncArgumentsTest(unittest.TestCase):
    """set_forward_sync_arguments 常驻热路径不再读全文切行。"""

    def setUp(self):
        from setzer.ai_fix import source_blocks
        self.method = _load_method(
            BUILD_SYSTEM, 'BuildSystem', 'set_forward_sync_arguments',
            {'source_blocks': source_blocks})

    def _document(self, buffer):
        return SimpleNamespace(source_buffer=buffer,
                               get_filename=lambda: '/p/main.tex')

    def test_normal_line_reads_only_cursor_line(self):
        buffer = _FakeBuffer('hello world\nsecond\n', 0, 5)
        holder = SimpleNamespace()
        self.method(holder, self._document(buffer))
        self.assertEqual(holder.forward_sync_arguments['line'], 1)
        self.assertEqual(holder.forward_sync_arguments['line_offset'], 6)
        self.assertEqual(holder.forward_sync_arguments['text'], 'hello world')
        self.assertEqual(buffer.full_reads, 0)

    def test_boundary_line_still_redirects_to_block_content(self):
        buffer = _FakeBuffer(
            '\\begin{equation}\nx = 1\n\\end{equation}\n', 0, 0)
        holder = SimpleNamespace()
        self.method(holder, self._document(buffer))
        self.assertEqual(holder.forward_sync_arguments['line'], 2)
        self.assertEqual(holder.forward_sync_arguments['line_offset'], 1)
        self.assertEqual(holder.forward_sync_arguments['text'], 'x = 1')
        self.assertGreater(buffer.full_reads, 0)


if __name__ == '__main__':
    unittest.main()
