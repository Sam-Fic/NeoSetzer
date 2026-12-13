#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.latex_command_at_cursor
#
# 覆盖「光标处命令速查」（Shift+F1）的解析规则：只认光标落在名字内部/
# 紧接其后，控制词必须整体取自同一段字母，环境取 {} 内的名字。
# 纯逻辑、无 gi 依赖，可在 headless 直接跑。

import unittest

from setzer.helpers.latex_command_at_cursor import command_at_offset, pick_page


def at(line, caret_token='|'):
    '''用 '|' 标记光标位置，返回解析结果（便于阅读用例）。'''
    offset = line.index(caret_token)
    return command_at_offset(line.replace(caret_token, ''), offset)


class TestControlWords(unittest.TestCase):

    def test_caret_inside_control_word(self):
        self.assertEqual(at('\\tab|ular'), ('tabular', False))

    def test_caret_right_after_control_word(self):
        self.assertEqual(at('see \\tabular| here'), ('tabular', False))

    def test_caret_before_control_word_does_not_hit(self):
        # 光标停在反斜杠左侧：还没进命令，不该自作主张查上一行的命令。
        self.assertIsNone(at('|\tabular'))

    def test_control_word_must_match_as_a_whole(self):
        # \tabularx 里的 'tabular' 前缀不算命中 'tabular'：控制词是整体。
        self.assertEqual(at('\\tab|ularx'), ('tabularx', False))

    def test_caret_after_trailing_space_is_not_a_hit(self):
        self.assertIsNone(at('\\tabular |{}'))

    def test_control_symbol_has_no_page(self):
        # \% 之类是控制符号（非字母），手册里没有独立页可查。
        self.assertIsNone(at('50\\%|'))
        self.assertIsNone(at('\\\\|'))


class TestEnvironments(unittest.TestCase):

    def test_begin_argument_body(self):
        self.assertEqual(at('\\begin{tab|ular}'), ('tabular', True))

    def test_begin_closing_brace(self):
        self.assertEqual(at('\\begin{tabular}|'), ('tabular', True))

    def test_caret_inside_begin_keyword(self):
        # 整个 \begin{...} 构造都算命中：光标停在关键字里也是「在这个环境上」。
        self.assertEqual(at('\\be|gin{tabular}'), ('tabular', True))

    def test_end_name(self):
        self.assertEqual(at('\\end{fig|ure}'), ('figure', True))

    def test_whitespace_inside_braces_is_ignored(self):
        self.assertEqual(at('\\begin{ tabular |}'), ('tabular', True))

    def test_empty_braces_yield_nothing(self):
        self.assertIsNone(at('\\begin{|}'))


class TestNonHits(unittest.TestCase):

    def test_plain_text(self):
        self.assertIsNone(at('just some prose|'))

    def test_empty_line(self):
        self.assertIsNone(command_at_offset('', 0))
        self.assertIsNone(command_at_offset(None, 0))

    def test_offset_beyond_line_end_is_quiet(self):
        self.assertIsNone(command_at_offset('\\tabular', 99))


class TestPickPage(unittest.TestCase):
    '''速查要在索引里挑「这条命令的那一页」，不是模糊搜索的前几名。'''

    ROWS = [
        ['latex2e_8.html#index-_0026', '&amp;', 'tabular'],
        ['latex2e_8.html#index-_005c_005c-for-tabular', '\\\\ for tabular', 'tabular'],
        ['latex2e_8.html#index-tabular-environment', 'tabular environment', 'tabular'],
        ['latex2e_16.html#index-_005cneq', '\\neq', 'Math symbols'],
        ['latex2e_6.html#index-_005csection', '\\section', 'Sectioning'],
    ]

    def test_title_prefix_wins_over_same_section_entries(self):
        # 'tabular' 段落里的 & / \\ 条目不该抢走 "tabular environment"。
        self.assertEqual(
            pick_page('tabular', self.ROWS)[0],
            'latex2e_8.html#index-tabular-environment')

    def test_titles_are_compared_without_the_backslash(self):
        self.assertEqual(
            pick_page('neq', self.ROWS)[0], 'latex2e_16.html#index-_005cneq')
        self.assertEqual(
            pick_page('section', self.ROWS)[0],
            'latex2e_6.html#index-_005csection')

    def test_unknown_command_returns_none(self):
        self.assertIsNone(pick_page('aligned', self.ROWS))
        self.assertIsNone(pick_page('', self.ROWS))
        self.assertIsNone(pick_page('tabular', []))


if __name__ == '__main__':
    unittest.main()
