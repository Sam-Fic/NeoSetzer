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

import os
import contextlib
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
    gi.require_version('GtkSource', '5')
    from gi.repository import GLib, GtkSource

    from setzer.document.document_viewgtk import DocumentView
    from setzer.settings.document_settings import DocumentSettings
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    GLib = GtkSource = DocumentView = DocumentSettings = None
    _IMPORT_ERROR = error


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


if __name__ == '__main__':
    if GLib is None:
        raise unittest.SkipTest(f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
    unittest.main()
