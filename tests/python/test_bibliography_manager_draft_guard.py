#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# 文献条目编辑草稿保护。
#
# 旧行为：Manage Bibliography → Add/Edit Entry 输入内容后尚未 Save，点击另一
# 条目、切换来源、点 Add、Format、Reload 或关闭弹窗，表单直接重置，草稿被
# 静默丢弃。修复引入打开表单时的输入快照，并在所有会让表单失效的动作执行
# 前比较一次；有差异就弹「保留编辑 / 放弃修改」，确认放弃后才执行原动作。
# 搜索与排序只重建左侧列表、不动表单，因此不触发确认。
#
# 本文件分两层：
# - 逻辑分支用 AST 取出方法，跑在最小替身上（无需显示）；
# - 接线用 AST 静态断言，保证快照/确认/关闭守卫真的接在弹窗上，而不是
#   替身在自测自写的语义。

import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
sys.path.insert(0, str(REPO))

SOURCE = 'setzer/dialogs/bibliography_manager/bibliography_manager.py'
CLASS = 'BibliographyManagerDialog'

# 草稿保护链路上的方法：替身全部按源码原样装载。
GUARDED_METHODS = (
    '_form_state', '_form_is_dirty', '_begin_form_snapshot',
    '_sync_can_close', '_confirm_form_discard', '_on_discard_form_response',
    '_on_close_attempt', '_close_after_discard', '_synced',
    '_details_row', '_on_source_selected', '_on_entry_selected',
    '_on_add_entry', '_start_new_entry', '_on_format_bibliography',
    '_prompt_format_bibliography', '_on_banner_reload', '_reload_source',
    '_reset_editing',
)


def parse_class():
    tree = ast.parse((REPO / SOURCE).read_text(encoding='utf-8'))
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == CLASS)


def load_method(name, namespace):
    fn = next(node for node in parse_class().body
              if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]),
                 str(REPO / SOURCE), 'exec'), namespace)
    return namespace[name]


class _BufferDouble:
    def __init__(self):
        self.text = ''

    def get_bounds(self):
        return 0, len(self.text)

    def get_text(self, start, end, hidden):
        return self.text[start:end]


class _EntryDouble:
    def __init__(self, text=''):
        self.text = text

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text


class _ListDouble:
    def __init__(self):
        self.selected = None

    def select_row(self, row):
        self.selected = row

    def get_selected_row(self):
        return self.selected


class _BoxDouble:
    '''带持久可见性的最小 box 替身（get_visible / set_visible 同源）。'''

    def __init__(self, visible=True):
        self.visible = visible
        self.title = ''
        self.description = ''

    def get_visible(self):
        return self.visible

    def set_visible(self, value):
        self.visible = value

    def set_title(self, title):
        self.title = title

    def set_description(self, description):
        self.description = description


class _ManagerDouble:
    '''复刻弹窗的草稿状态与 can-close 语义，供装载后的真实方法调用。'''

    def __init__(self):
        self._form_snapshot = None
        self._pending_form_action = None
        self._syncing_form_state = False
        self._form_previous_source = 0
        self.sources = [{'path': '/a.bib', 'label': 'a'}, {'path': '/b.bib', 'label': 'b'}]
        self.selected_source = self.sources[0]
        self.store = mock.Mock()
        self.form_box = _BoxDouble(visible=True)
        self.details_box = _BoxDouble(visible=True)
        self.empty_page = _BoxDouble(visible=False)
        self.type_entry = _EntryDouble('article')
        self.key_entry = _EntryDouble('key')
        self.field_entries = {'author': _EntryDouble('')}
        self.extra_fields = mock.Mock()
        self.extra_fields.get_buffer.return_value = _BufferDouble()
        self.entry_list = _ListDouble()
        self.selected_entry = None
        self.entry_rows = []
        self.can_close = True
        self.is_closed = False
        self.close_attempt_handlers = []
        self.loaded_sources = []
        self.details = []
        self.insert_button = mock.Mock()
        self.document = None

    @property
    def form_visible(self):
        return self.form_box.visible

    def set_can_close(self, value):
        self.can_close = value

    def connect(self, signal, handler):
        assert signal == 'close-attempt', signal
        self.close_attempt_handlers.append(handler)

    def close(self):
        # libadwaita：can-close=False 时 close() 只发 close-attempt。
        if not self.can_close:
            for handler in self.close_attempt_handlers:
                handler(self)
            return
        self.is_closed = True

    # --- 业务动作桩 ---
    def _set_detail_visibility(self, visible):
        self.details_box.set_visible(visible)
        self.form_box.set_visible(False)
        self._sync_can_close()

    def _show_entry_details(self, row):
        self.selected_entry = row.entry
        self.details.append(row.entry.key)
        self._reset_editing()

    def _load_source(self, source):
        self.loaded_sources.append(source)

    def _show_message(self, *args):
        pass

    def edit_text(self, **values):
        for name, text in values.items():
            getattr(self, name).text = text
        # 真实弹窗靠各输入控件的 'changed' 信号同步 can-close；替身没有
        # 信号机制，改值后手动同步一次，与真实行为等价。
        self._sync_can_close()


def _row(key):
    return types.SimpleNamespace(entry=types.SimpleNamespace(key=key),
                                 get_parent=lambda: None)


class DraftGuardLogicTest(unittest.TestCase):

    def setUp(self):
        self.adw = mock.Mock()
        self.namespace = {
            'Adw': self.adw, '_': lambda value: value,
            'BibTeXEntryError': Exception,
        }
        self.dialog = _ManagerDouble()
        for name in GUARDED_METHODS:
            setattr(self.dialog, name,
                    types.MethodType(load_method(name, self.namespace), self.dialog))
        # _start_new_entry 收尾会 grab_focus 到 key_entry。
        self.dialog.key_entry.grab_focus = lambda: None
        self.dialog.close_attempt_handlers = [self.dialog._on_close_attempt]

    def alerts(self):
        return self.adw.AlertDialog.call_args_list

    def respond(self, response):
        alert = self.adw.AlertDialog.return_value
        self.assertEqual(alert.connect.call_args[0][0], 'response')
        alert.connect.call_args[0][1](alert, response)

    def _open_edit(self):
        '''模拟进入编辑：开始快照（快照=当前控件值）。'''
        self.dialog._begin_form_snapshot()
        self.assertTrue(self.dialog.can_close)

    def test_clean_form_closes_without_prompt(self):
        self._open_edit()
        self.dialog._on_close_attempt(self.dialog)
        self.assertTrue(self.dialog.is_closed)
        self.adw.AlertDialog.assert_not_called()

    def test_dirty_form_locks_can_close(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._sync_can_close()
        self.assertFalse(self.dialog.can_close)

    def test_close_with_unsaved_edit_asks_first(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._sync_can_close()
        self.dialog._on_close_attempt(self.dialog)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(len(self.alerts()), 1)

    def test_confirmation_defaults_to_keep_editing_and_discard_is_destructive(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        alert = self.adw.AlertDialog.return_value
        alert.set_response_appearance.assert_called_once_with(
            'discard', self.adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response.assert_called_once_with('cancel')
        alert.set_close_response.assert_called_once_with('cancel')

    def test_discard_response_closes_the_dialog(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.respond('discard')
        self.assertTrue(self.dialog.is_closed)

    def test_keep_editing_response_leaves_form_untouched(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.respond('cancel')
        self.assertFalse(self.dialog.is_closed)
        self.assertTrue(self.dialog.form_visible)
        self.assertEqual(self.dialog.key_entry.get_text(), 'changed')
        self.assertFalse(self.dialog.can_close)

    def test_repeated_attempts_do_not_stack_confirmations(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.dialog._on_close_attempt(self.dialog)
        self.assertEqual(len(self.alerts()), 1)

    def test_switching_entry_with_draft_asks_then_keeps_old_selection(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        old = _row('old')
        new = _row('new')
        self.dialog.selected_entry = old.entry
        self.dialog.entry_rows = [old, new]
        self.dialog.entry_list.select_row(old)
        self.dialog._on_entry_selected(self.dialog.entry_list, new)
        # 草稿未决：弹确认，列表选区退回旧行，详情未切换。
        self.assertEqual(len(self.alerts()), 1)
        self.assertIs(self.dialog.entry_list.selected, old)
        self.assertEqual(self.dialog.details, [])
        self.assertIs(self.dialog.selected_entry, old.entry)

    def test_discard_then_switches_to_the_new_entry(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        old = _row('old')
        new = _row('new')
        self.dialog.selected_entry = old.entry
        self.dialog.entry_rows = [old, new]
        self.dialog.entry_list.select_row(old)
        self.dialog._on_entry_selected(self.dialog.entry_list, new)
        self.respond('discard')
        self.assertEqual(self.dialog.details, ['new'])
        self.assertIs(self.dialog.entry_list.selected, new)
        self.assertFalse(self.dialog.form_visible)

    def test_switching_entry_with_clean_form_switches_directly(self):
        self._open_edit()
        new = _row('new')
        self.dialog.entry_rows = [new]
        self.dialog._on_entry_selected(self.dialog.entry_list, new)
        self.adw.AlertDialog.assert_not_called()
        self.assertEqual(self.dialog.details, ['new'])

    def test_source_switch_with_draft_is_blocked_and_selector_reverts(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        selector = mock.Mock()
        selector.get_selected.return_value = 1
        self.dialog._on_source_selected(selector, None)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(self.dialog.loaded_sources, [])
        selector.set_selected.assert_called_with(0)

    def test_source_switch_with_clean_form_loads_new_source(self):
        self._open_edit()
        selector = mock.Mock()
        selector.get_selected.return_value = 1
        self.dialog._on_source_selected(selector, None)
        self.adw.AlertDialog.assert_not_called()
        self.assertEqual(self.dialog.loaded_sources, [self.dialog.sources[1]])

    def test_add_with_draft_asks_before_clearing(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_add_entry(None)
        self.assertEqual(len(self.alerts()), 1)
        # 保留编辑：表单不清空。
        self.respond('cancel')
        self.assertEqual(self.dialog.key_entry.get_text(), 'changed')

    def test_format_with_draft_asks_before_rewriting(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_format_bibliography(None)
        self.assertEqual(len(self.alerts()), 1)

    def test_reload_with_draft_asks_before_reloading(self):
        self._open_edit()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_banner_reload(None)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(self.dialog.loaded_sources, [])


class DraftGuardWiringTest(unittest.TestCase):
    '''守卫必须真的接在弹窗上，否则替身只是在测自己写的语义。'''

    def setUp(self):
        self.methods = {node.name: node for node in parse_class().body
                        if isinstance(node, ast.FunctionDef)}

    def attribute_names(self, node):
        return [child.attr for child in ast.walk(node)
                if isinstance(child, ast.Attribute)]

    def called_attribute_names(self, node):
        return [child.func.attr for child in ast.walk(node)
                if isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)]

    def test_init_connects_close_guard(self):
        init = self.methods['__init__']
        self.assertIn('close-attempt',
                      [child.value for child in ast.walk(init)
                       if isinstance(child, ast.Constant)])
        self.assertIn('_on_close_attempt', self.attribute_names(init))
        self.assertIn('set_can_close', self.called_attribute_names(init))

    def test_form_changes_are_watched(self):
        build = self.methods['_build_form']
        self.assertIn('_watch_form_changes', self.called_attribute_names(build))

    def test_snapshot_taken_when_opening_forms(self):
        for name in ('_start_new_entry', '_on_edit_entry'):
            self.assertIn('_begin_form_snapshot',
                          self.called_attribute_names(self.methods[name]), name)

    def test_destructive_entry_points_consult_the_guard(self):
        for name in ('_on_entry_selected', '_on_source_selected', '_on_add_entry',
                     '_on_format_bibliography', '_on_banner_reload'):
            self.assertIn('_confirm_form_discard',
                          self.called_attribute_names(self.methods[name]), name)

    def test_filtering_does_not_prompt(self):
        '''搜索/排序只重建列表，草稿保留：不得触发丢弃确认。'''
        for name in ('_on_search_changed', '_on_sort_selected'):
            self.assertNotIn('_confirm_form_discard',
                             self.called_attribute_names(self.methods[name]), name)

    def test_close_attempt_honours_the_guard_result(self):
        '''干净表单必须放行关闭：close-attempt 不能只发确认、不处理放行。'''
        attempt = self.methods['_on_close_attempt']
        ifs = [node for node in ast.walk(attempt) if isinstance(node, ast.If)]
        self.assertTrue(ifs, 'close-attempt 必须根据守卫结果分支')
        self.assertTrue(any('_close_after_discard' in self.called_attribute_names(node)
                            for node in ast.walk(attempt)),
                        'close-attempt 必须能真正关闭弹窗')


if __name__ == '__main__':
    unittest.main()
