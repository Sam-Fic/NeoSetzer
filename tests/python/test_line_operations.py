#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''行操作回归：复制行 / 删除行 / 上移行 / 下移行。

GtkTextIter 由 get_iter_at_line 返回的是「行首」，行尾必须再
forward_to_line_end()。此前四个行操作都按行首当行尾使用：
复制/删除对普通行是空操作，上移行还会把上一行插到选区块之后一行。

另外 GtkSource.Buffer 默认不把文件末尾换行放进缓冲区（implicit trailing
newline），末行永远没有换行符，必须单独处理。

需要 GTK 环境；无显示环境（CI headless）自动跳过。
'''

import ast
import builtins
import contextlib
import unittest
from pathlib import Path
from unittest import mock

builtins._ = getattr(builtins, '_', lambda message: message)

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / 'setzer/workspace/actions/actions.py'

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import Gtk, GtkSource

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = True
except Exception:
    gtk_ready = False

METHODS = ('duplicate_line', 'delete_line', 'move_line_up', 'move_line_down',
           '_move_line', 'copy', 'cut', '_current_line_text')


def _load_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Actions')
    namespace = {}
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in METHODS:
            module = ast.Module(body=[node], type_ignores=[])
            exec(compile(module, str(SOURCE), 'exec'), namespace)
    return namespace


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class LineOperationsTest(unittest.TestCase):

    def setUp(self):
        self.actions = type('FakeActions', (), _load_methods())()
        self.buffer = GtkSource.Buffer()
        self.document = mock.Mock()
        self.document.source_buffer = self.buffer

        @contextlib.contextmanager
        def _user_action_group():
            self.buffer.begin_user_action()
            try:
                yield
            finally:
                self.buffer.end_user_action()
        self.document.user_action_group = _user_action_group
        self.actions.workspace = mock.Mock()
        self.actions.workspace.get_active_document.return_value = self.document
        # copy/cut 的多光标分流本用例不覆盖，强制走单光标路径。
        self.actions._multicursor_multiedit = lambda: None

        def _selected_text():
            bounds = self.buffer.get_selection_bounds()
            if len(bounds) != 2:
                return None
            return self.buffer.get_text(bounds[0], bounds[1], True)
        # copy/cut 以 document.get_selected_text() 判定有无选区，令其反映真 buffer。
        self.document.get_selected_text.side_effect = _selected_text

    def _clipboard_text(self):
        """最近一次写进剪贴板的文本（source_view 是 Mock，捕获 set 入参）。"""
        set_mock = self.document.source_view.get_clipboard.return_value.set
        if not set_mock.call_args_list:
            return None
        return set_mock.call_args_list[-1].args[0]

    def _set(self, text, line=0, offset=0):
        self.buffer.set_text(text)
        self.buffer.place_cursor(
            self.buffer.get_iter_at_line_offset(line, offset)[1])

    def _select_lines(self, first, last):
        start = self.buffer.get_iter_at_line(first)[1]
        if last + 1 < self.buffer.get_line_count():
            end = self.buffer.get_iter_at_line(last + 1)[1]
        else:
            end = self.buffer.get_end_iter()
        self.buffer.select_range(start, end)

    def _text(self):
        return self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), False)

    def test_duplicate_line_copies_current_line(self):
        self._set('A\nB\nC', line=1)
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nB\nC')

    def test_duplicate_line_handles_buffer_last_line(self):
        self._set('A\nB', line=1)
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nB')

    def test_duplicate_selected_lines_as_block(self):
        self._set('A\nB\nC\nD')
        self._select_lines(1, 2)
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nC\nB\nC\nD')
        self.assertEqual(self._selected_text(), 'B\nC\n')

        # 副本保持选中，连续复制只追加一块，而不是把原块和副本一起再复制。
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nC\nB\nC\nB\nC\nD')
        self.assertEqual(self._selected_text(), 'B\nC\n')

    def test_duplicate_selected_single_line_as_block(self):
        self._set('A\nB\nC')
        self._select_lines(1, 1)
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nB\nC')
        self.assertEqual(self._selected_text(), 'B\n')

    def test_duplicate_selected_lines_as_block_at_eof(self):
        self._set('A\nB\nC')
        self._select_lines(1, 2)
        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nC\nB\nC')
        self.assertEqual(self._selected_text(), 'B\nC')

        self.actions.duplicate_line()
        self.assertEqual(self._text(), 'A\nB\nC\nB\nC\nB\nC')
        self.assertEqual(self._selected_text(), 'B\nC')

    def test_delete_line_removes_current_line(self):
        self._set('A\nB\nC', line=1)
        self.actions.delete_line()
        self.assertEqual(self._text(), 'A\nC')

    def test_delete_line_handles_buffer_last_line(self):
        self._set('A\nB', line=1)
        self.actions.delete_line()
        self.assertEqual(self._text(), 'A')

    def test_move_line_up_swaps_with_previous_line(self):
        self._set('A\nB\nC', line=1)
        self.actions.move_line_up()
        self.assertEqual(self._text(), 'B\nA\nC')

    def test_move_line_up_on_buffer_last_line(self):
        self._set('A\nB', line=1)
        self.actions.move_line_up()
        self.assertEqual(self._text(), 'B\nA')

    def test_move_line_down_swaps_with_next_line(self):
        self._set('A\nB\nC', line=0)
        self.actions.move_line_down()
        self.assertEqual(self._text(), 'B\nA\nC')

    def test_move_line_down_on_buffer_second_to_last_line(self):
        self._set('A\nB', line=0)
        self.actions.move_line_down()
        self.assertEqual(self._text(), 'B\nA')

    def test_move_selected_lines_up(self):
        self._set('A\nB\nC\nD')
        self._select_lines(1, 2)
        self.actions.move_line_up()
        self.assertEqual(self._text(), 'B\nC\nA\nD')

    def _selected_text(self):
        bounds = self.buffer.get_selection_bounds()
        if len(bounds) != 2:
            return None
        return self.buffer.get_text(bounds[0], bounds[1], False)

    def test_move_selected_lines_up_keeps_selection(self):
        '''回归：上移后选区留在原位置，紧接的下移会把相邻行一起搬走。'''
        self._set('A\nB\nC\nD')
        self._select_lines(1, 2)
        self.actions.move_line_up()
        self.assertEqual(self._text(), 'B\nC\nA\nD')
        self.assertEqual(self._selected_text(), 'B\nC\n')

        self.actions.move_line_down()
        self.assertEqual(self._text(), 'A\nB\nC\nD')

    def test_move_selected_lines_down_keeps_selection(self):
        self._set('A\nB\nC\nD')
        self._select_lines(1, 2)
        self.actions.move_line_down()
        self.assertEqual(self._text(), 'A\nD\nB\nC')
        self.assertEqual(self._selected_text(), 'B\nC')

        self.actions.move_line_up()
        self.assertEqual(self._text(), 'A\nB\nC\nD')

    def test_move_selected_lines_repeatedly_keeps_block(self):
        self._set('A\nB\nC\nD\nE\nF')
        self._select_lines(2, 3)
        for _ in range(2):
            self.actions.move_line_down()
        self.assertEqual(self._text(), 'A\nB\nE\nF\nC\nD')
        self.assertEqual(self._selected_text(), 'C\nD')

        for _ in range(2):
            self.actions.move_line_up()
        self.assertEqual(self._text(), 'A\nB\nC\nD\nE\nF')
        self.assertEqual(self._selected_text(), 'C\nD\n')

    def test_move_line_down_keeps_cursor_on_moved_line(self):
        self._set('A\nB\nC', line=0)
        self.actions.move_line_down()
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (1, 0))

        self.actions.move_line_down()
        self.assertEqual(self._text(), 'B\nC\nA')

    def test_move_line_up_keeps_cursor_on_moved_line(self):
        self._set('A\nB\nC', line=2)
        self.actions.move_line_up()
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (1, 0))

        self.actions.move_line_up()
        self.assertEqual(self._text(), 'C\nA\nB')

    def test_copy_without_selection_copies_current_line_with_newline(self):
        self._set('A\nB\nC', line=1)
        self.actions.copy()
        self.assertEqual(self._clipboard_text(), 'B\n')
        self.assertEqual(self._text(), 'A\nB\nC')

    def test_copy_without_selection_on_buffer_last_line(self):
        self._set('A\nB', line=1)
        self.actions.copy()
        self.assertEqual(self._clipboard_text(), 'B')

    def test_copy_with_selection_copies_selection(self):
        self._set('A\nB\nC', line=0)
        start = self.buffer.get_iter_at_line_offset(1, 0)[1]
        end = self.buffer.get_iter_at_line_offset(1, 1)[1]
        self.buffer.select_range(start, end)
        self.actions.copy()
        self.assertEqual(self._clipboard_text(), 'B')
        self.assertEqual(self._text(), 'A\nB\nC')

    def test_cut_without_selection_copies_and_deletes_line(self):
        self._set('A\nB\nC', line=1)
        self.actions.cut()
        self.assertEqual(self._clipboard_text(), 'B\n')
        self.assertEqual(self._text(), 'A\nC')

    def test_cut_without_selection_on_buffer_last_line(self):
        self._set('A\nB', line=1)
        self.actions.cut()
        self.assertEqual(self._clipboard_text(), 'B')
        self.assertEqual(self._text(), 'A')

    def test_cut_with_selection_deletes_selection(self):
        self._set('A\nB\nC', line=0)
        start = self.buffer.get_iter_at_line_offset(1, 0)[1]
        end = self.buffer.get_iter_at_line_offset(1, 1)[1]
        self.buffer.select_range(start, end)

        def _delete(*_args):
            sel_start, sel_end = self.buffer.get_selection_bounds()
            self.buffer.delete(sel_start, sel_end)
        self.document.delete_selection.side_effect = _delete

        self.actions.cut()
        self.assertEqual(self._clipboard_text(), 'B')
        self.assertEqual(self._text(), 'A\n\nC')


if __name__ == '__main__':
    unittest.main()
