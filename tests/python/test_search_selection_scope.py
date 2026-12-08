#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''查找栏「在选区中搜索」的作用域 / 替换范围回归（无界面源码测试）。

历史上的实现用 (start, end) offset 快照保存选区，并且只允许跨行选区、
一旦搜索结果把光标移到单行匹配上就自动取消勾选。结果是搜索跳一下作用域
就没了，此时按 Replace All 会变成全文替换。本文件锁住修复后的关键不变量：

1. 作用域用 GtkTextMark 保存，不再读 _selection_start/_selection_end；
2. 打开查找栏时先捕获 pending 选区，再让 fill-from-selection 覆盖编辑器选区；
3. 搜索跳转不得自动取消作用域，作用域只由显式操作/关闭/失效解除；
4. 选区替换按 end <= 范围右界收集，零长度匹配显式前进，并从后往前替换；
5. 搜索词变化不得覆盖用户已输入的替换词；
6. Preserve case 的 action 不接 notify::state（pspec 会多一个参数）。
'''

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
SEARCH = ROOT / 'setzer/document/search/search.py'
SEARCH_VIEW = ROOT / 'setzer/document/search/search_viewgtk.py'
SETTINGS = ROOT / 'setzer/settings/settings.py'
PAGE_EDITOR = ROOT / 'setzer/dialogs/preferences/pages/page_editor.py'


class TestSearchSelectionScope(unittest.TestCase):
    def setUp(self):
        self.body = SEARCH.read_text(encoding='utf-8')

    def _block(self, start_marker, end_marker):
        start = self.body.index(start_marker)
        end = self.body.index(end_marker, start)
        return self.body[start:end]

    def test_scope_is_stored_in_text_marks(self):
        self.assertIn('create_mark(', self.body)
        self.assertIn('_scope_start_mark', self.body)
        self.assertIn('_pending_scope_start_mark', self.body)
        self.assertNotIn('self._selection_start', self.body)
        self.assertNotIn('self._selection_end', self.body)

    def test_pending_scope_captured_before_fill_from_selection(self):
        block = self._block('def set_mode_search', 'def set_mode_replace')
        self.assertIn('self._capture_pending_scope()', block)
        grab = self._block('def search_entry_grab_focus',
                           'def set_match_counter')
        self.assertLess(grab.index('entry.set_text(selection)'),
                        grab.index('entry.grab_focus()'))

    def test_navigation_does_not_auto_cancel_scope(self):
        block = self._block('def update_selection_toggle_sensitivity',
                            'def on_search_close_button_click')
        self.assertNotIn('get_line() != end.get_line()', block)
        self.assertIn('self._scope_offsets() is None', block)

    def test_scope_navigation_wraps_within_scope(self):
        block = self._block('def _search_next_in_scope',
                            'def _search_previous_in_scope')
        self.assertIn('forward(buffer.get_iter_at_offset(scope_start))', block)
        block = self._block('def _search_previous_in_scope',
                            'def _refresh_scope_search')
        self.assertIn('backward(buffer.get_iter_at_offset(scope_end))', block)

    def test_range_collection_checks_match_end_and_advances_zero_length(self):
        block = self._block('def _collect_matches_in_range',
                            'def _count_matches_in_selection')
        self.assertIn('match_start >= end_offset', block)
        self.assertIn('match_end > end_offset', block)
        self.assertIn('forward_char()', block)
        self.assertIn('self._scope_offsets()', self.body)

    def test_replace_all_replaces_backwards(self):
        block = self._block('def _replace_all_in_range',
                            'def _apply_preserve_case')
        self.assertIn('reversed(matches)', block)
        self.assertIn('begin_user_action()', block)
        self.assertIn('end_user_action()', block)

    def test_search_text_does_not_overwrite_replacement(self):
        block = self._block('def on_search_entry_changed',
                            'def _current_match')
        self.assertNotIn('replace_entry.set_text(entry.get_text())', block)
        grab = self._block('def search_entry_grab_focus',
                           'def set_match_counter')
        self.assertIn("self.search_bar_mode == 'replace'", grab)

    def test_preserve_case_action_is_not_connected_to_reduced_handler(self):
        self.assertNotIn(
            "preserve_case_action.connect('notify::state'", self.body)

    def test_empty_query_is_not_overwritten_by_async_count(self):
        block = self._block('def on_occurrences_count_changed',
                            'def on_search_entry_changed')
        self.assertIn('not self.view.entry.get_text()', block)
        self.assertIn('self._search_in_selection', block)

    def test_auto_scope_preference_is_wired(self):
        settings_body = SETTINGS.read_text(encoding='utf-8')
        self.assertIn(
            "self.defaults['preferences']['auto_find_in_selection'] = 'never'",
            settings_body)
        page_body = PAGE_EDITOR.read_text(encoding='utf-8')
        self.assertIn('auto_find_in_selection', page_body)
        self.assertIn('Multiple lines only', page_body)
        self.assertIn('def _auto_scope_requested', self.body)
        self.assertIn('self._apply_auto_scope()', self.body)

    def test_replace_all_button_label_reflects_scope(self):
        view_body = SEARCH_VIEW.read_text(encoding='utf-8')
        self.assertIn('def set_replace_all_scope', view_body)
        self.assertIn("_('Replace Selection')", view_body)
        self.assertIn("_('Replace All')", view_body)
        self.assertIn('self.view.set_replace_all_scope(True)', self.body)
        self.assertIn('self.view.set_replace_all_scope(False)', self.body)


if __name__ == '__main__':
    unittest.main()