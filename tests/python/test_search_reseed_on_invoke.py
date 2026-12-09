#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''查找栏再次唤起的语义（issue #10）：同 VSCode，唤起即可打字。

- 显式再次唤起（start-search / start-search-and-replace）时，若编辑器有
  新选区，用它重新取词；内部模式切换（搜索↔替换 toggle）不重取，避免
  覆盖用户刚输入的词。
- 无论搜索词来自选区种子还是输入框原词，聚焦后一律整段选中，打字即替换。
'''

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEARCH = ROOT / 'setzer/document/search/search.py'
ACTIONS = ROOT / 'setzer/workspace/actions/actions.py'


class ReseedIfOpenTest(unittest.TestCase):

    def setUp(self):
        self.body = SEARCH.read_text(encoding='utf-8')

    def _block(self, start_marker, end_marker):
        start = self.body.index(start_marker)
        end = self.body.index(end_marker, start)
        return self.body[start:end]

    def test_both_mode_switches_accept_the_flag(self):
        for name in ('def set_mode_search', 'def set_mode_replace'):
            self.assertIn('reseed_if_open=False', self.body[self.body.index(name):])

    def test_seed_condition_honours_the_flag(self):
        condition = re.findall(
            r'self\._seed_search_from_selection = seed_from_selection and \(\s*'
            r'was_closed or reseed_if_open\)', self.body)
        self.assertEqual(len(condition), 2)

    def test_mode_toggle_button_does_not_reseed(self):
        block = self._block('def on_replace_mode_toggled',
                            'def update_selection_toggle_sensitivity')
        self.assertNotIn('reseed_if_open', block)


class SelectOnInvokeTest(unittest.TestCase):

    def setUp(self):
        self.body = SEARCH.read_text(encoding='utf-8')
        start = self.body.index('def search_entry_grab_focus')
        self.block = self.body[start:self.body.index('def set_match_counter', start)]

    def test_selection_seeded_before_focus(self):
        self.assertLess(self.block.index('entry.set_text(selection)'),
                        self.block.index('entry.grab_focus()'))

    def test_entry_text_is_always_selected(self):
        self.assertIn('entry.select_region(0, len(entry.get_text()))', self.block)
        # 打字即替换：不能再把光标单独放到末尾（那会让打字变成追加）。
        self.assertNotIn('entry.set_position(', self.block)


class ActionsWiringTest(unittest.TestCase):

    def setUp(self):
        self.body = ACTIONS.read_text(encoding='utf-8')

    def test_explicit_invocations_reseed(self):
        start = self.body.index('def start_search(')
        end = self.body.index('def find_next(', start)
        block = self.body[start:end]
        self.assertEqual(block.count('reseed_if_open=True'), 2)

    def test_find_next_previous_keep_defaults(self):
        start = self.body.index('def find_next(')
        end = self.body.index('def stop_search(', start)
        self.assertNotIn('reseed_if_open', self.body[start:end])


if __name__ == '__main__':
    unittest.main()
