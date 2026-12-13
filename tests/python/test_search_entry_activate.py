#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''查找框回车的语义回归（无界面源码测试）。

输入搜索词时 on_search_entry_changed 已经预选首条匹配，回车只剩「下一条」
职责。上游遗留的 include_current_highlight=True 从选区起点起搜，命中仍是当前
这条，导致连按回车原地不动（F3 / ↓ 走默认 False 能前进）。回车后的
grab_focus 也会把焦点丢进正选中匹配的编辑器，紧接着打字会删掉那段文本。
'''

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
SEARCH = ROOT / 'setzer/document/search/search.py'


class SearchEntryActivateTest(unittest.TestCase):

    def setUp(self):
        self.body = SEARCH.read_text(encoding='utf-8')
        start = self.body.index('def on_search_entry_activate')
        block = self.body[start:self.body.index('def on_search_next_match', start)]
        # 注释里的参数名会干扰断言，只比对代码行。
        self.code = '\n'.join(line for line in block.splitlines()
                              if not line.lstrip().startswith('#'))

    def test_activate_advances_instead_of_reselecting_current_match(self):
        self.assertIn('self.on_search_next_match(entry, record_history=True)', self.code)
        self.assertNotIn('include_current_highlight=True', self.code)
        # 位置参数 True 等价 include_current_highlight=True，同样会原地不动。
        self.assertNotIn('on_search_next_match(entry, True', self.code)

    def test_activate_keeps_focus_in_entry(self):
        self.assertNotIn('grab_focus()', self.code)

    def test_entry_changed_still_preselects_first_match(self):
        '''首条预选是「回车 = 下一条」的前提，不能被一起删掉。'''
        start = self.body.index('def on_search_entry_changed')
        block = self.body[start:self.body.index('def _current_match', start)]
        self.assertIn('include_current_highlight=True', block)


if __name__ == '__main__':
    unittest.main()
