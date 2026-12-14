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

r'''粘贴多行块时块内每一行都要按环境层级校正缩进。

旧实现只在 insert-text 里调度一次 `_adjust_latex_indent(line + 1)`：粘贴含
``\begin{...}`` 的多行块只有紧跟插入点的一行被调整，其余行缩进错乱；而且
idle 回调拿的是信号时刻的裸行号，连续粘贴 / 上方编辑后行号漂移会调错行。
现在用命名 mark 锚定插入起点，idle 里对块内各行链式校正。
'''

import ast
import os
import contextlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import GLib, GtkSource

    from setzer.document.document_viewgtk import DocumentView
    from setzer.document.update_matching_blocks.begin_end_match import (
        is_in_line_comment)
    from setzer.settings.document_settings import DocumentSettings
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    GLib = GtkSource = DocumentView = DocumentSettings = None
    is_in_line_comment = None
    _IMPORT_ERROR = error


def _load_function(source_rel, class_name, method_name, namespace):
    source_path = Path(REPO) / source_rel
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    class_node = next(
        node for node in tree.body if isinstance(node, ast.ClassDef)
        and node.name == class_name)
    function = next(
        node for node in class_node.body if isinstance(node, ast.FunctionDef)
        and node.name == method_name)
    module = ast.Module(body=[function], type_ignores=[])
    exec(compile(module, str(source_path), 'exec'), namespace)
    return namespace[method_name]


if is_in_line_comment is not None:
    _IS_IN_LITERAL_CONTEXT = _load_function(
        'setzer/document/document.py', 'Document',
        'is_in_literal_context',
        {'is_in_line_comment': is_in_line_comment})
    _HAS_SYNTAX_CLASS = _load_function(
        'setzer/document/document_controller.py', 'DocumentController',
        '_has_syntax_class', {})
else:
    _IS_IN_LITERAL_CONTEXT = _HAS_SYNTAX_CLASS = None


SETTINGS_VALUES = {
    'spaces_instead_of_tabs': False,
    'tab_width': 4,
}


def _fake_effective_value(document, settings, key):
    return SETTINGS_VALUES[key]


@contextlib.contextmanager
def _buffer_group(buffer):
    buffer.begin_user_action()
    try:
        yield
    finally:
        buffer.end_user_action()


class _FakeView:
    '''不实例化 DocumentView（要建控件树），只挂被测方法 + 真实 buffer。'''

    def __init__(self, buffer):
        self.source_buffer = buffer
        self._indent_anchor_seq = 0
        self.document = SimpleNamespace(
            settings=None,
            _suppress_auto_indent=False,
            _loading_from_disk=False,
            _is_shutdown=False,
            user_action_group=lambda: _buffer_group(buffer),
            is_latex_document=lambda: True,
            get_line=lambda line: _line_text(buffer, line))
        for name in ('on_insert_text', '_reindent_inserted_block',
                     '_adjust_latex_indent', '_set_line_indent'):
            setattr(self, name, getattr(DocumentView, name).__get__(self))


def _make_buffer(text=''):
    buffer = GtkSource.Buffer()
    buffer.set_text(text)
    return buffer


def _line_text(buffer, line_number):
    # 与 Document.get_line 同语义：空行不能再 forward_to_line_end，
    # 否则会越过换行符把下一行内容并进本行。
    found, start = buffer.get_iter_at_line(line_number)
    if not found:
        return ''
    end = start.copy()
    if not end.ends_line():
        end.forward_to_line_end()
    return buffer.get_text(start, end, False)


def _line_ws(buffer, line_number):
    text = _line_text(buffer, line_number)
    return len(text) - len(text.lstrip())


def _paste(view, buffer, line_number, text, at_line_end=False):
    '''复刻真实信号顺序：insert-text 先于默认插入处理。'''
    location = buffer.get_iter_at_line(line_number)[1]
    if at_line_end:
        location.forward_to_line_end()
    view.on_insert_text(buffer, location, text, len(text))
    buffer.insert(location, text)


def _run_pending_idles(times=8):
    context = GLib.MainContext.default()
    for _ in range(times):
        context.iteration(False)


@unittest.skipIf(GLib is None, f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
class _PasteBlockIndentTest(unittest.TestCase):

    def setUp(self):
        self.buffer = _make_buffer('top\n')
        self.view = _FakeView(self.buffer)
        patcher = mock.patch.object(
            DocumentSettings, 'get_effective_value',
            side_effect=_fake_effective_value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pasted_block_adjusts_every_line(self):
        r'''平铺粘贴 \begin 嵌套块：块内逐行按层级 1/2/1/0 校正。'''
        _paste(self.view, self.buffer, 1,
               '\\begin{a}\n\\begin{b}\nbody\n\\end{b}\n\\end{a}\n')
        _run_pending_idles()

        # 行 1..5：begin{a} 锚定行不动，其后 4 行 + 尾随空行
        self.assertEqual(_line_ws(self.buffer, 1), 0)
        self.assertEqual(_line_ws(self.buffer, 2), 1)
        self.assertEqual(_line_ws(self.buffer, 3), 2)
        self.assertEqual(_line_ws(self.buffer, 4), 1)
        self.assertEqual(_line_ws(self.buffer, 5), 0)

    def test_paste_preserves_relative_indent_of_plain_lines(self):
        r'''剪贴板自带正确相对缩进的块，普通正文行不被再叠一级。'''
        _paste(self.view, self.buffer, 1,
               '\\begin{a}\n\t\\begin{b}\n\t\tbody\n\t\\end{b}\n\\end{a}\n')
        _run_pending_idles()

        self.assertEqual([_line_ws(self.buffer, line) for line in range(1, 6)],
                         [0, 1, 2, 1, 0])

    def test_consecutive_pastes_survive_line_drift(self):
        r'''两个块都排队后（期间上方还插入了一行）各自校正到正确行。'''
        _paste(self.view, self.buffer, 1,
               '\\begin{a}\nb1\n\\end{a}\n')
        # 上方插一行，把块 A 整体顶下去——裸行号方案会在这里调错行
        self.buffer.insert(self.buffer.get_iter_at_line(0)[1], 'zero\n')
        _paste(self.view, self.buffer, 6, '\\begin{b}\nb2\n\\end{b}')
        _run_pending_idles()

        # 行 2..4 为块 A；块 B 落在原尾随空行上（行 5 起），自身锚定行不缩
        self.assertEqual([_line_ws(self.buffer, line) for line in range(2, 5)],
                         [0, 1, 0])
        self.assertEqual([_line_ws(self.buffer, line) for line in range(5, 8)],
                         [0, 1, 0])

    def test_single_newline_after_begin_still_indents_next_line(self):
        r'''回车场景守住原行为：\begin{...} 后的新行 +1 级。'''
        self.buffer.set_text('\\begin{itemize}\n')
        _paste(self.view, self.buffer, 0, '\n', at_line_end=True)
        _run_pending_idles()

        self.assertEqual(_line_ws(self.buffer, 1), 1)

    def test_line_after_end_dedents_to_env_level(self):
        r'''\end 行回到 begin 层级（prev-begin 规则优先），其后普通行再降一级。'''
        _paste(self.view, self.buffer, 1, '\\begin{a}\n\\end{a}\ncont\n')
        _run_pending_idles()

        self.assertEqual([_line_ws(self.buffer, line) for line in range(1, 5)],
                         [0, 1, 0, 0])

    def test_marks_are_cleaned_up_after_adjustment(self):
        _paste(self.view, self.buffer, 1, '\\begin{a}\nx\n\\end{a}\n')
        _run_pending_idles()

        for seq in range(1, self.view._indent_anchor_seq + 1):
            self.assertIsNone(self.buffer.get_mark(
                'setzer-indent-anchor-%d' % seq))

    def test_loading_from_disk_schedules_nothing(self):
        r'''打开文件时 set_text 整篇触发 insert-text，不得逐块重排缩进。'''
        self.buffer.set_text('')
        self.view.document._loading_from_disk = True
        _paste(self.view, self.buffer, 0, '\\begin{a}\nbody\n\\end{a}\n')
        _run_pending_idles()

        self.assertEqual(self.view._indent_anchor_seq, 0)
        self.assertEqual([_line_ws(self.buffer, line) for line in range(0, 3)],
                         [0, 0, 0])

    def test_suppress_flag_schedules_nothing(self):
        self.view.document._suppress_auto_indent = True
        _paste(self.view, self.buffer, 1, '\\begin{a}\nbody\n\\end{a}\n')
        _run_pending_idles()

        self.assertEqual(self.view._indent_anchor_seq, 0)
        self.assertEqual([_line_ws(self.buffer, line) for line in range(1, 4)],
                         [0, 0, 0])

    def test_plain_lines_keep_own_indent(self):
        r'''前一行不是 \begin/\end 时普通行不动（保留剪贴板相对缩进）。'''
        _paste(self.view, self.buffer, 1, 'alpha\n\tbeta\ngamma\n')
        _run_pending_idles()

        self.assertEqual([_line_ws(self.buffer, line) for line in range(1, 4)],
                         [0, 1, 0])

    def test_insert_in_literal_context_schedules_nothing(self):
        r'''verbatim / 注释内按回车或粘贴：不再按环境层级重排缩进。'''
        self.view.document.is_in_literal_context = lambda _iter: True
        _paste(self.view, self.buffer, 1, '\\begin{a}\nbody\n\\end{a}\n')
        _run_pending_idles()

        self.assertEqual(self.view._indent_anchor_seq, 0)
        self.assertEqual([_line_ws(self.buffer, line) for line in range(1, 4)],
                         [0, 0, 0])


def _make_latex_buffer(text=''):
    manager = GtkSource.LanguageManager.get_default()
    specs = os.path.join(REPO, 'data', 'resources', 'language-specs')
    search_path = list(manager.get_search_path())
    if specs not in search_path:
        manager.set_search_path([specs] + search_path)
    language = manager.get_language('latex')
    if language is None:
        raise unittest.SkipTest('latex language spec unavailable')
    buffer = GtkSource.Buffer()
    buffer.set_language(language)
    buffer.set_highlight_syntax(True)
    buffer.set_text(text)
    buffer.ensure_highlight(buffer.get_start_iter(), buffer.get_end_iter())
    return buffer


class _GrammarDocument:
    '''复用真实 Document.is_in_literal_context + 控制器语法查询。'''

    def __init__(self, buffer):
        self.settings = None
        self._suppress_auto_indent = False
        self._loading_from_disk = False
        self._is_shutdown = False
        self.source_buffer = buffer
        self.is_latex_document = lambda: True
        self.get_line = lambda line: _line_text(buffer, line)
        self.user_action_group = lambda: _buffer_group(buffer)
        controller = SimpleNamespace(document=self)
        self.has_syntax_class = lambda text_iter, syntax_class: (
            _HAS_SYNTAX_CLASS(controller, text_iter, syntax_class))
        self.is_in_literal_context = lambda text_iter: (
            _IS_IN_LITERAL_CONTEXT(self, text_iter))


@unittest.skipIf(GLib is None, f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
class _LiteralEnvironmentIndentTest(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.object(
            DocumentSettings, 'get_effective_value',
            side_effect=_fake_effective_value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _make_view(self, buffer):
        view = _FakeView(buffer)
        view.document = _GrammarDocument(buffer)
        return view

    def test_pasting_code_inside_verbatim_is_not_reindented(self):
        buffer = _make_latex_buffer('\\begin{verbatim}\ncode\n\\end{verbatim}\n')
        view = self._make_view(buffer)
        _paste(view, buffer, 1, '\\begin{a}\nbody\n\\end{a}\n')
        _run_pending_idles()

        self.assertEqual(view._indent_anchor_seq, 0)
        self.assertEqual(
            [_line_ws(buffer, line) for line in range(1, 5)],
            [0, 0, 0, 0])

    def test_pasted_verbatim_block_keeps_inner_lines_verbatim(self):
        buffer = _make_latex_buffer('top\n')
        view = self._make_view(buffer)
        _paste(
            view, buffer, 1,
            '\\begin{verbatim}\n\\begin{a}\nbody\n\\end{a}\n'
            '\\end{verbatim}\n')
        _run_pending_idles()

        self.assertEqual(
            [_line_ws(buffer, line) for line in range(1, 7)],
            [0, 0, 0, 0, 0, 0])

    def test_pasted_verbatim_block_with_blank_line_keeps_verbatim(self):
        buffer = _make_latex_buffer('top\n')
        view = self._make_view(buffer)
        _paste(
            view, buffer, 1,
            '\\begin{verbatim}\n\n\\begin{a}\n\\end{verbatim}\n')
        _run_pending_idles()

        # 空行后的 \begin{a} 仍属于 verbatim，不被加缩进
        self.assertEqual(
            [_line_ws(buffer, line) for line in range(1, 6)],
            [0, 0, 0, 0, 0])

    def test_enter_inside_verbatim_does_not_indent_next_line(self):
        buffer = _make_latex_buffer(
            '\\begin{verbatim}\ncode\n\\end{verbatim}\n')
        view = self._make_view(buffer)
        _paste(view, buffer, 1, '\n', at_line_end=True)
        _run_pending_idles()

        self.assertEqual(view._indent_anchor_seq, 0)
        self.assertEqual(
            [_line_ws(buffer, line) for line in range(1, 4)],
            [0, 0, 0])

    def test_literal_context_also_covers_lstlisting_and_comments(self):
        buffer = _make_latex_buffer(
            '\\begin{lstlisting}\n\\item example\n\\end{lstlisting}\n'
            '% \\begin{a}\nreal\n')
        document = _GrammarDocument(buffer)
        for line in (1, 2):
            _, line_start = buffer.get_iter_at_line(line)
            line_start.forward_to_line_end()
            self.assertTrue(document.is_in_literal_context(line_start))
        _, comment_end = buffer.get_iter_at_line(3)
        comment_end.forward_to_line_end()
        self.assertTrue(document.is_in_literal_context(comment_end))
        _, normal_end = buffer.get_iter_at_line(4)
        normal_end.forward_to_line_end()
        self.assertFalse(document.is_in_literal_context(normal_end))


if __name__ == '__main__':
    if GLib is None:
        raise unittest.SkipTest(f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
    unittest.main()
