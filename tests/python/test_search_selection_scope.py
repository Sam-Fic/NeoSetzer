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
6. Preserve case 的 action 接 notify::state 时用能吃 (action, pspec) 的专用
   handler，不得复用单参数的 on_match_option_toggled。
'''

from pathlib import Path
import ast
import re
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
        # 失效时保持受限状态，不能自动 release 后让 Replace All 变成全文。
        self.assertNotIn('_release_scope(', block)
        self.assertIn('self.view.replace_all_button.set_sensitive(False)', block)

    def test_invalid_scope_never_falls_back_to_full_document(self):
        for name, next_name in (
                ('def _search_next_in_scope', 'def _search_previous_in_scope'),
                ('def _search_previous_in_scope', 'def _get_scope_matches'),
                ('def _refresh_scope_search', 'def _show_wrap_around_toast')):
            block = self._block(name, next_name)
            self.assertNotIn('self.on_search_next_match()', block)
            self.assertNotIn('self.on_search_previous_match()', block)
            self.assertNotIn('_deactivate_invalid_scope()', block)
            self.assertIn('_show_invalid_scope()', block)

    def test_user_cursor_takeover_clears_current_scope_match(self):
        block = self._block('def _on_buffer_mark_set',
                            'def on_match_option_toggled')
        self.assertIn("'mark-set'", self.body)
        self.assertIn('buffer.get_selection_bound()', block)
        self.assertIn('if not self._suppress_scope_capture:', block)
        self.assertIn('self._clear_scope_current_match()', block)
        self.assertIn('self._update_pending_scope_from_selection()', block)
        replace = self._block('def _current_replace_match',
                              'def update_replace_button')
        self.assertIn('current = self._scope_current_match', replace)
        self.assertIn('return None', replace)

    def test_scope_navigation_wraps_within_scope(self):
        block = self._block('def _search_next_in_scope',
                            'def _search_previous_in_scope')
        self.assertIn('index >= len(matches)', block)
        self.assertIn('index = 0', block)
        block = self._block('def _search_previous_in_scope',
                            'def _get_scope_matches')
        self.assertIn('index < 0', block)
        self.assertIn('index = len(matches) - 1', block)

    def test_scope_navigation_preserves_editor_selection(self):
        block = self._block('def _show_scope_current_match',
                            'def _show_no_scope_matches')
        self.assertNotIn('select_range(', block)
        self.assertNotIn('place_cursor(', block)
        self.assertIn('scroll_to_iter(', block)
        # 只有进入作用域时恢复一次原始选区，逐条导航不得再改动它。
        block = self._block('def _restore_pending_editor_selection',
                            'def _delete_active_scope_marks')
        self.assertIn('buffer.select_range(start, end)', block)

    def test_scope_highlights_only_collected_matches(self):
        block = self._block('def _get_scope_matches',
                            'def _show_scope_current_match')
        self.assertIn('self._collect_matches_in_range(offsets[0], offsets[1])',
                      block)
        self.assertIn('_render_scope_matches(matches)', block)
        activate = self._block('def _activate_scope',
                               'def _auto_scope_requested')
        self.assertIn('self.search_context.set_highlight(False)', activate)
        release = self._block('def _release_scope',
                              'def _add_find_history')
        self.assertIn('self.search_context.set_highlight(True)', release)

    def test_closing_search_clears_all_highlights(self):
        block = self._block('def hide_search_bar', 'def shutdown')
        self.assertIn("self.search_settings.set_search_text('')", block)
        self.assertIn('self.search_context.set_highlight(False)', block)
        self.assertIn('self._clear_scope_match_highlights()', block)
        self.assertIn("self.view.entry.set_text('')", block)
        # 关闭路径不能重新打开全文搜索高亮。
        self.assertNotIn('self.search_context.set_highlight(True)', block)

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
        # 成组必须走 Document.user_action_group：裸调 buffer.begin/end_user_action
        # 时，替换发出的 insert/delete 会经信号再叠一层应用组，把之后的打字并进
        # 同一条 undo。
        self.assertIn('with self.document.user_action_group():', block)
        self.assertNotIn('begin_user_action()', block)
        self.assertNotIn('end_user_action()', block)
        # 程序化选区不得覆盖用户锁定的作用域。
        self.assertIn('self._suppress_scope_capture = True', block)
        self.assertIn('self._suppress_scope_capture = previous_suppress', block)

    def test_bulk_replace_all_routes_through_preserve_case_path(self):
        # >100 / 计数未就绪的确认对话框必须传 on_confirm 并委托
        # _replace_all_whole_document；否则 replace_confirmation 落到原生
        # search_context.replace_all，勾选的「保留大小写」被静默丢弃。
        block = self._block('def on_replace_all_button_click',
                            'def _replace_all_whole_document')
        dialog = block[block.index('number_of_occurrences > 100'):]
        self.assertIn('self._replace_all_whole_document(replacement)', dialog)
        self.assertIn('on_confirm=do_replace', dialog)
        # 全文路径不得在点击处理里旁路直调原生 replace_all。
        self.assertNotIn('search_context.replace_all(', block)

    def test_whole_document_replace_honours_preserve_case_at_exec_time(self):
        # 勾选状态与刷新都收进同一方法，小批量与对话框确认两条路径共用。
        block = self._block('def _replace_all_whole_document',
                            'def _set_folding_caveat')
        self.assertIn('preserve_case_action.get_state().get_boolean()', block)
        self.assertIn('_replace_all_in_range(replacement, 0, None)', block)
        self.assertIn('self.search_context.replace_all(replacement, -1)', block)
        self.assertIn('self.on_search_entry_changed(self.view.entry)', block)

    def test_single_replace_uses_independent_current_match(self):
        block = self._block('def _current_replace_match',
                            'def update_replace_button')
        self.assertIn('self._scope_current_match', block)
        self.assertNotIn('self._current_match()',
                         block[:block.index('return self._current_match()')])
        click = self._block('def on_replace_button_click',
                            'def on_replace_all_button_click')
        self.assertIn('preserve_scope_position=True', click)

    def test_search_text_does_not_overwrite_replacement(self):
        block = self._block('def on_search_entry_changed',
                            'def _current_match')
        self.assertNotIn('replace_entry.set_text(entry.get_text())', block)
        grab = self._block('def search_entry_grab_focus',
                           'def set_match_counter')
        self.assertIn("self.search_bar_mode == 'replace'", grab)

    def _method_args(self):
        tree = ast.parse(self.body)
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'Search')
        return {node.name: node.args.args for node in cls.body
                if isinstance(node, ast.FunctionDef)}

    def test_preserve_case_state_handler_accepts_pspec(self):
        # notify::state 的实参是 (action, pspec)。挂到单参数的
        # on_match_option_toggled 上会 TypeError（点菜单直接失效），所以
        # preserve-case 用自己的双参数 handler。
        target = re.search(
            r"preserve_case_action\.connect\(\s*'notify::state',\s*self\.(\w+)",
            self.body)
        self.assertIsNotNone(target)
        self.assertEqual(target.group(1), 'on_preserve_case_state_changed')

        handlers = self._method_args()
        self.assertGreaterEqual(len(handlers['on_preserve_case_state_changed']), 3)
        # 反向保护：toggle 信号专用的 handler 不得被拿去接 notify::state。
        self.assertEqual(len(handlers['on_match_option_toggled']), 2)

    def test_menu_toggle_actions_have_no_activation_parameter(self):
        # 无 target 的 GMenu 项只能激活 parameter_type == NULL 的动作。
        # 给布尔勾选动作误设 'b' 参数类型会让 GtkMenuTrackerItem 永久置灰，
        # 即使 action.set_enabled(True) 也无法恢复。
        view_body = SEARCH_VIEW.read_text(encoding='utf-8')
        for action_name in ('preserve-case', 'selection'):
            start = view_body.index("'{}'".format(action_name))
            block = view_body[start:start + 180]
            self.assertIn("'{}', None,".format(action_name), block)
            self.assertNotIn("GLib.VariantType.new('b')", block)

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