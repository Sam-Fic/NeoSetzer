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

r'''手动触发补全（Ctrl+Space）在普通单词前缀上的替换行为（issue #16）。

用户输入的是普通单词（如 al、a、beg），而提案带反斜杠（\alpha、\begin{...}）。
此时不能按「同一前缀追加后缀」处理，否则会得到 alpha / allpha 这类缺反斜杠
或重复字符的残文；环境提案还会因缓冲区里没有 \begin{ 结构而什么都不做。
'''

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from setzer.document.autocomplete.autocomplete import Autocomplete
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gtk = Autocomplete = None
    _IMPORT_ERROR = error


def setUpModule():
    if Autocomplete is None:
        raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)


class _FakeDocument(object):
    '''Autocomplete 用到的最小 Document 接口，line 文本直接读真实 buffer。'''

    def __init__(self, buffer):
        self.source_buffer = buffer
        self._suppress_auto_indent = False

    def get_line_after_offset(self, offset):
        start = self.source_buffer.get_iter_at_offset(offset)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        return self.source_buffer.get_text(start, end, False)

    def replace_tabs_with_spaces_if_set(self, text):
        return text

    def indent_text_with_whitespace_at_iter(self, text, start_iter):
        return text

    def select_first_dot_around_cursor(self, offset_before, offset_after):
        pass

    def scroll_cursor_onscreen(self):
        pass


def make_autocomplete(text, cursor_offset, word_offset, current_word):
    buffer = Gtk.TextBuffer()
    buffer.set_text(text)
    buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
    autocomplete = Autocomplete.__new__(Autocomplete)
    autocomplete.source_buffer = buffer
    autocomplete.document = _FakeDocument(buffer)
    autocomplete.current_word_offset = word_offset
    autocomplete.current_word = current_word
    return autocomplete, buffer


def buffer_text(buffer):
    return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)


class ReplacePlainWordTest(unittest.TestCase):

    def test_plain_word_is_replaced_by_full_command(self):
        ac, buffer = make_autocomplete('al', 2, 0, 'al')

        ac.replace_current_word_in_buffer('\\alpha', select_dot_and_scroll=False)

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_single_letter_completion_keeps_backslash(self):
        ac, buffer = make_autocomplete('a', 1, 0, 'a')

        ac.replace_current_word_in_buffer('\\alpha', select_dot_and_scroll=False)

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_typed_backslash_command_still_appends_suffix(self):
        ac, buffer = make_autocomplete('\\alph', 5, 0, '\\alph')

        ac.replace_current_word_in_buffer('\\alpha', select_dot_and_scroll=False)

        self.assertEqual(buffer_text(buffer), '\\alpha')


class EnvironmentFromPlainWordTest(unittest.TestCase):

    def test_plain_word_environment_expands_full_template(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        self.assertTrue(ac._complete_begin_environment('array'))

        self.assertEqual(buffer_text(buffer),
                         '\\begin{array}\n\t•\n\\end{array}')

    def test_generic_environment_template_from_plain_word(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        self.assertTrue(ac._complete_begin_environment('•'))

        self.assertEqual(buffer_text(buffer),
                         '\\begin{•}\n\t•\n\\end{•}')

    def test_begin_context_still_rewrites_existing_name(self):
        ac, buffer = make_autocomplete('\\begin{arra', 11, 0, '\\begin{arra')

        self.assertTrue(ac._complete_begin_environment('array'))

        self.assertEqual(buffer_text(buffer),
                         '\\begin{array}\n\t•\n\\end{array}')


if __name__ == '__main__':
    unittest.main()
