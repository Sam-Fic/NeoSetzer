#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
#
# 单元测试：setzer.helpers.line_ending（无 gi，纯函数）。
#
# 覆盖：三类终止符的计数不重复计数、多数判定与平票次序、统一替换不叠 \r\r\n、
# 混合判定供 UI 报数。

import unittest

from setzer.helpers.line_ending import (
    LineEndingCounts,
    convert_line_endings,
    count_line_endings,
    dominant_line_ending,
)


class TestCountLineEndings(unittest.TestCase):

    def test_counts_crlf_as_one_not_two(self):
        self.assertEqual(count_line_endings(b'a\r\nb\r\n'),
                         LineEndingCounts(crlf=2, cr=0, lf=0))

    def test_separates_lone_cr_and_lf(self):
        self.assertEqual(count_line_endings('a\rb\nc\r\n'),
                         LineEndingCounts(crlf=1, cr=1, lf=1))

    def test_accepts_text_and_bytes_alike(self):
        self.assertEqual(count_line_endings('a\r\nb\nc'),
                         count_line_endings(b'a\r\nb\nc'))

    def test_no_terminators(self):
        self.assertEqual(count_line_endings(b''), LineEndingCounts(0, 0, 0))

    def test_majority_and_mixing(self):
        counts = count_line_endings(b'line\n' * 2002 + b'windows\r\n')
        self.assertEqual(counts.total(), 2003)
        self.assertEqual(counts.minority_count, 1)
        self.assertTrue(counts.is_mixed)
        self.assertFalse(count_line_endings(b'a\nb\n').is_mixed)


class TestMismatchedTerminators(unittest.TestCase):

    def test_lists_only_wrong_spans(self):
        from setzer.helpers.line_ending import mismatched_terminators
        text = 'a\r\nb\nc\r\n'
        self.assertEqual(mismatched_terminators(text, '\r\n'), [(4, 5)])
        self.assertEqual(mismatched_terminators(text, '\n'), [(1, 3), (6, 8)])

    def test_offsets_point_at_the_terminator_only(self):
        from setzer.helpers.line_ending import mismatched_terminators
        text = 'hello\r\nworld'
        start, end = mismatched_terminators(text, '\n')[0]
        self.assertEqual(text[start:end], '\r\n')

    def test_empty_when_already_unified(self):
        from setzer.helpers.line_ending import mismatched_terminators
        self.assertEqual(mismatched_terminators('a\nb\n', '\n'), [])
        self.assertEqual(mismatched_terminators('', '\r\n'), [])


class TestDominantLineEnding(unittest.TestCase):

    def test_majority_wins(self):
        self.assertEqual(dominant_line_ending(b'line\n' * 100 + b'w\r\n'), '\n')
        self.assertEqual(dominant_line_ending(b'line\r\n' * 100 + b'u\n'), '\r\n')

    def test_tie_order_is_lf_then_crlf_then_cr(self):
        self.assertEqual(dominant_line_ending('a\nb\r\nc\rd'), '\n')
        self.assertEqual(dominant_line_ending('a\r\nb\rc'), '\r\n')

    def test_no_terminator_defaults_to_lf(self):
        self.assertEqual(dominant_line_ending('single line'), '\n')
        self.assertEqual(dominant_line_ending(b''), '\n')

    def test_accepts_precomputed_counts(self):
        counts = count_line_endings('a\r\nb\r\nc\n')
        self.assertEqual(dominant_line_ending(counts), '\r\n')


class TestConvertLineEndings(unittest.TestCase):

    def test_unifies_every_flavour_in_one_pass(self):
        self.assertEqual(convert_line_endings('a\r\nb\rc\nd', '\n'), 'a\nb\nc\nd')
        self.assertEqual(convert_line_endings('a\r\nb\nc', '\r\n'), 'a\r\nb\r\nc')
        self.assertEqual(convert_line_endings('a\r\nb\nc', '\r'), 'a\rb\rc')

    def test_never_double_prefixes(self):
        # 分步 replace 会把 \r\n 变成 \r\r\n；一趟替换不会。
        converted = convert_line_endings('a\r\nb\n', '\r\n')
        self.assertNotIn('\r\r', converted)

    def test_idempotent(self):
        once = convert_line_endings('a\r\nb\rc\nd', '\n')
        self.assertEqual(convert_line_endings(once, '\n'), once)

    def test_rejects_unknown_ending(self):
        with self.assertRaises(ValueError):
            convert_line_endings('a\nb', '\n\r')

    def test_normalize_line_ending_falls_back(self):
        # Document.line_ending 可能来自会话恢复等外部数据，非法值不该让保存抛错。
        from setzer.helpers.line_ending import normalize_line_ending
        self.assertEqual(normalize_line_ending('\r\n'), '\r\n')
        self.assertEqual(normalize_line_ending(None), '\n')
        self.assertEqual(normalize_line_ending('\n\r', fallback='\r\n'), '\r\n')


if __name__ == '__main__':
    unittest.main()
