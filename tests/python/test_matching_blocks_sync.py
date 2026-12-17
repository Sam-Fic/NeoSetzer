#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic

# 单元测试：setzer.document.update_matching_blocks.begin_end_match 的
# 同步辅助函数。begin/end 名字同步必须基于当前 buffer 全文，而不是
# parser 的防抖快照，否则快速输入会写坏另一端名字。

import unittest

from setzer.document.update_matching_blocks.begin_end_match import (
    find_paired_block,
    is_in_line_comment,
    sync_character,
)


class LineCommentTest(unittest.TestCase):

    def test_percent_starts_a_comment(self):
        text = 'abc % comment'
        self.assertTrue(is_in_line_comment(text, len(text)))

    def test_percent_before_offset_is_not_a_comment(self):
        text = 'abc % comment'
        self.assertFalse(is_in_line_comment(text, 3))

    def test_escaped_percent_is_literal(self):
        text = r'abc \% still text'
        self.assertFalse(is_in_line_comment(text, len(text)))

    def test_double_backslash_then_percent_is_a_comment(self):
        text = 'abc \\\\% comment'
        self.assertTrue(is_in_line_comment(text, len(text)))

    def test_new_line_resets_comment_state(self):
        text = 'a % b\nplain'
        self.assertFalse(is_in_line_comment(text, len(text)))

    def test_first_percent_makes_the_rest_of_the_line_a_comment(self):
        text = 'a % b % c'
        self.assertTrue(is_in_line_comment(text, len(text)))


class PairedBlockTest(unittest.TestCase):

    def test_cursor_inside_begin_name(self):
        text = '\\begin{figure}\ncontent\n\\end{figure}'
        begin_name = text.index('\\begin{') + len('\\begin{')
        end_name = text.index('\\end{') + len('\\end{')
        self.assertEqual(
            find_paired_block(text, begin_name + 1),
            (begin_name, begin_name + 6, end_name, end_name + 6))

    def test_cursor_inside_end_name(self):
        text = '\\begin{figure}\ncontent\n\\end{figure}'
        begin_name = text.index('\\begin{') + len('\\begin{')
        end_name = text.index('\\end{') + len('\\end{')
        self.assertEqual(
            find_paired_block(text, end_name + 2),
            (begin_name, begin_name + 6, end_name, end_name + 6))

    def test_cursor_outside_both_names(self):
        text = '\\begin{figure}\ncontent\n\\end{figure}'
        self.assertIsNone(find_paired_block(text, 0))
        self.assertIsNone(find_paired_block(text, len(text)))

    def test_nested_same_name_uses_innermost_pair(self):
        text = '\\begin{a}A\\begin{a}B\\end{a}C\\end{a}'
        outer_begin = text.index('\\begin{') + len('\\begin{')
        inner_begin = text.index('\\begin{', outer_begin) + len('\\begin{')
        inner_end = text.index('\\end{') + len('\\end{')
        outer_end = text.index('\\end{', inner_end) + len('\\end{')

        self.assertEqual(
            find_paired_block(text, inner_begin),
            (inner_begin, inner_begin + 1, inner_end, inner_end + 1))
        self.assertEqual(
            find_paired_block(text, outer_begin),
            (outer_begin, outer_begin + 1, outer_end, outer_end + 1))

    def test_different_names_do_not_pair(self):
        self.assertIsNone(find_paired_block('\\begin{a}\\end{b}', 8))

    def test_unclosed_begin_does_not_pair(self):
        self.assertIsNone(find_paired_block('\\begin{a}', 8))

    def test_commented_block_is_ignored(self):
        text = '% \\begin{a}\\end{a}\n\\begin{b}\\end{b}'
        commented_name = text.index('\\begin{a}') + len('\\begin{')
        live_name = text.index('\\begin{b}') + len('\\begin{')
        self.assertIsNone(find_paired_block(text, commented_name))
        self.assertIsNotNone(find_paired_block(text, live_name))

    def test_escaped_percent_does_not_hide_a_block(self):
        text = '\\% \\begin{a}\\end{a}'
        name = text.index('\\begin{') + len('\\begin{')
        self.assertIsNotNone(find_paired_block(text, name))

    def test_literal_context_matches_do_not_shift_the_pairing_stack(self):
        text = ('\\begin{foo}\n'
                '\\begin{verbatim}\n'
                '\\end{foo}\n'
                '\\end{verbatim}\n'
                '\\end{foo}')
        literal_start = text.index('\\begin{verbatim}')
        literal_end = text.index('\\end{verbatim}') + len('\\end{verbatim}')

        def is_literal(offset):
            return literal_start <= offset < literal_end

        begin_name = text.index('\\begin{foo}') + len('\\begin{')
        live_end = text.rindex('\\end{foo}') + len('\\end{')
        pair = find_paired_block(text, begin_name + 1,
                                 is_ignored=is_literal)
        self.assertIsNotNone(pair)
        self.assertEqual(pair[2], live_end)


class SyncCharacterTest(unittest.TestCase):

    def test_name_characters_are_accepted(self):
        for char in 'aZ09_*':
            with self.subTest(char=char):
                self.assertEqual(sync_character(ord(char)), char)

    def test_non_name_characters_are_rejected(self):
        for char in ' ()[]{}^$+-,.':
            with self.subTest(char=char):
                self.assertIsNone(sync_character(ord(char)))

    def test_control_keys_are_rejected(self):
        for unichar in (0, 0x09, 0x0A, 0x1F, 0x7F):
            with self.subTest(unichar=unichar):
                self.assertIsNone(sync_character(unichar))


class FastTypingMirrorTest(unittest.TestCase):

    @staticmethod
    def _mirror_insert(text, cursor, char):
        '''Same coordinate math as UpdateMatchingBlocks, without GTK.'''
        pair = find_paired_block(text, cursor)
        begin_name_start, begin_name_end, end_name_start, end_name_end = pair
        if begin_name_start <= cursor <= begin_name_end:
            edited_start = begin_name_start
            partner_start = end_name_start
        else:
            edited_start = end_name_start
            partner_start = begin_name_start

        target = partner_start + (cursor - edited_start)
        insert_at = cursor
        text = text[:insert_at] + char + text[insert_at:]
        # 对端插入点在本次插入点之后：它的坐标随插入右移一位。
        if target >= insert_at:
            target += 1
        cursor = insert_at + 1
        text = text[:target] + char + text[target:]
        # 生产代码用 insert mark，对端插到光标之前时光标会自动后移；
        # 这里手工模拟同样的位移，否则端名在第二击时错位（abdc）。
        if target < cursor:
            cursor += 1
        return text, cursor

    def test_fast_typing_in_begin_name_keeps_both_names_in_sync(self):
        text = '\\begin{ab}\n\\end{ab}'
        cursor = text.index('ab') + 2
        for char in 'cd':
            text, cursor = self._mirror_insert(text, cursor, char)
        self.assertEqual(text, '\\begin{abcd}\n\\end{abcd}')

    def test_fast_typing_in_end_name_keeps_both_names_in_sync(self):
        text = '\\begin{ab}\n\\end{ab}'
        cursor = text.index('ab', text.index('\\end{')) + 2
        for char in 'cd':
            text, cursor = self._mirror_insert(text, cursor, char)
        self.assertEqual(text, '\\begin{abcd}\n\\end{abcd}')


if __name__ == '__main__':
    unittest.main()