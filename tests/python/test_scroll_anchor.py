#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''源码滚动位置的内容锚点（行号 + 行文本）。

会话恢复过去只存 vadjustment 的绝对像素偏移，而像素依赖折行宽度：窗口宽度
一变（换分辨率、拖窗口边、改编辑器字号），同样的像素落在完全不同的内容上。
这里锁住新锚点的解析规则：行号处文本一致就直接用；文档他处增删行导致行号
平移时按文本重新定位；定位不到才算失效（由调用方回退像素）。
'''

import unittest

from setzer.helpers.scroll_anchor import ScrollAnchor, resolve_line


class ScrollAnchorSerializationTest(unittest.TestCase):

    def test_roundtrip(self):
        anchor = ScrollAnchor(42, 'the line text', 3.5)
        data = anchor.to_dict()
        self.assertEqual(data['line'], 42)
        self.assertEqual(data['text'], 'the line text')
        self.assertAlmostEqual(data['offset_in_line'], 3.5)
        restored = ScrollAnchor.from_dict(data)
        self.assertEqual(restored, anchor)

    def test_missing_or_invalid_fields_rejected(self):
        self.assertIsNone(ScrollAnchor.from_dict(None))
        self.assertIsNone(ScrollAnchor.from_dict('not a dict'))
        self.assertIsNone(ScrollAnchor.from_dict({}))
        self.assertIsNone(ScrollAnchor.from_dict({'line': -1, 'text': 'x'}))
        self.assertIsNone(ScrollAnchor.from_dict({'line': '12', 'text': 'x'}))
        self.assertIsNone(ScrollAnchor.from_dict({'line': True, 'text': 'x'}))

    def test_non_string_text_rejected(self):
        self.assertIsNone(ScrollAnchor.from_dict({'line': 1, 'text': 42}))

    def test_offset_defaults_to_zero(self):
        anchor = ScrollAnchor.from_dict({'line': 3, 'text': 'x'})
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.offset_in_line, 0.0)

    def test_offset_with_invalid_type_falls_back_to_zero(self):
        anchor = ScrollAnchor.from_dict({'line': 3, 'text': 'x',
                                        'offset_in_line': 'bad'})
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.offset_in_line, 0.0)


class ResolveLineTest(unittest.TestCase):

    LINES = ['alpha', 'beta', 'gamma', 'delta', 'epsilon']

    def test_same_line_text_uses_line_number_directly(self):
        anchor = ScrollAnchor(2, 'gamma', 0.0)
        self.assertEqual(resolve_line(anchor, self.LINES), 2)

    def test_line_shifted_by_insertion_follows_content(self):
        # 文档开头插入了一行，'gamma' 从第 2 行移到第 3 行。
        shifted = ['inserted', 'alpha', 'beta', 'gamma', 'delta', 'epsilon']
        anchor = ScrollAnchor(2, 'gamma', 0.0)
        self.assertEqual(resolve_line(anchor, shifted), 3)

    def test_duplicate_text_picks_nearest_line(self):
        lines = ['dup', 'x', 'dup', 'y']
        anchor = ScrollAnchor(2, 'dup', 0.0)
        self.assertEqual(resolve_line(anchor, lines), 2)
        anchor = ScrollAnchor(0, 'dup', 0.0)
        self.assertEqual(resolve_line(anchor, lines), 0)

    def test_deleted_line_returns_none(self):
        anchor = ScrollAnchor(2, 'gone', 0.0)
        self.assertIsNone(resolve_line(anchor, self.LINES))

    def test_line_out_of_range_falls_back_to_last_line(self):
        anchor = ScrollAnchor(99, 'epsilon', 0.0)
        self.assertEqual(resolve_line(anchor, self.LINES), 4)

    def test_anchor_without_text_uses_line_number(self):
        anchor = ScrollAnchor(3, None, 0.0)
        self.assertEqual(resolve_line(anchor, self.LINES), 3)

    def test_empty_buffer_returns_none(self):
        anchor = ScrollAnchor(0, 'alpha', 0.0)
        self.assertIsNone(resolve_line(anchor, []))

    def test_none_anchor_returns_none(self):
        self.assertIsNone(resolve_line(None, self.LINES))


if __name__ == '__main__':
    unittest.main()
