#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# 文献管理器：草稿守卫、页面状态与引用确认页。
#
# 新结构是四页单列流（Library → Entry → Citation Composer → Form）：
# - 表单草稿仍以快照比较为准，脏表单把 can-close 置 False，所有离开/关闭
#   入口收敛到 close() / Cancel →「Keep Editing / Discard」确认；
# - 保存失败留在 Form 页并在固定横幅报错，草稿与快照原样保留；
# - 引用选择以 cited_keys 为唯一真源；Composer 移除最后一项时停在当前页
#   显示空状态，不自动返回；
# - 插入成功只记录待发送 Toast 并关闭弹窗，Toast 在 closed 回调里才发送。
#
# 分两层：逻辑分支用 AST 取出方法跑在最小替身上（无需显示）；接线用 AST
# 静态断言，防止替身自测自写语义。

import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
sys.path.insert(0, str(REPO))

from setzer.widgets.search_highlight import escape_markup

SOURCE = 'setzer/dialogs/bibliography_manager/bibliography_manager.py'
CLASS = 'BibliographyManagerDialog'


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


class _BibTeXEntryError(Exception):
    pass


class _BibTeXExternalChangeError(Exception):
    pass


def make_namespace():
    adw = mock.Mock()
    glib = mock.Mock()
    glib.idle_add.return_value = 0
    latexdb = mock.Mock()
    namespace = {
        'Adw': adw,
        'GLib': glib,
        'LaTeXDB': latexdb,
        '_': lambda value: value,
        'BibTeXEntryError': _BibTeXEntryError,
        'BibTeXExternalChangeError': _BibTeXExternalChangeError,
        'escape_markup': escape_markup,
    }
    return namespace, adw, glib, latexdb


def attach(dialog, names, namespace):
    for name in names:
        setattr(dialog, name,
                types.MethodType(load_method(name, namespace), dialog))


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


class _BannerDouble:
    def __init__(self):
        self.title = ''
        self.revealed = False

    def set_title(self, title):
        self.title = title

    def set_revealed(self, revealed):
        self.revealed = revealed

    def set_button_label(self, label):
        self.button_label = label


class _AlertDouble:
    def __init__(self):
        self.heading = None
        self.body = None
        self.responses = []
        self.appearance = {}
        self.default_response = None
        self.close_response = None
        self.handlers = []
        self.presented = False

    def add_response(self, response, label):
        self.responses.append((response, label))

    def set_response_appearance(self, response, appearance):
        self.appearance[response] = appearance

    def set_default_response(self, response):
        self.default_response = response

    def set_close_response(self, response):
        self.close_response = response

    def connect(self, signal, handler):
        assert signal == 'response', signal
        self.handlers.append(handler)

    def present(self, parent):
        self.presented = True


DRAFT_METHODS = (
    '_form_state', '_form_is_dirty', '_begin_form_snapshot',
    '_sync_can_close', '_sync_form_actions', '_confirm_form_discard',
    '_on_discard_form_response', '_on_close_attempt', '_close_after_discard',
    '_reset_editing', '_show_form_error', '_on_cancel_edit', '_leave_form',
    '_show_page', '_entry_for_key', '_on_save_entry', '_collect_form_fields',
    '_select_source', '_show_message',
)


class _DraftDouble:
    '''复刻四页状态机的草稿/保存/导航部分，供真实方法调用。'''

    PAGE_LIBRARY = 'library'
    PAGE_ENTRY = 'entry'
    PAGE_CITE = 'cite'
    PAGE_FORM = 'form'

    def __init__(self):
        self.page = self.PAGE_FORM
        self._form_snapshot = None
        self._pending_form_action = None
        self._form_return_page = self.PAGE_LIBRARY
        self._composer_return_page = self.PAGE_LIBRARY
        self.editing_key = 'old'
        self.detail_key = 'old'
        self.cited_keys = {'old'}
        self.selected_source = {'path': '/a.bib', 'label': 'a'}
        self.loaded_text = ''
        self.store = mock.Mock()
        self.store.get_entry.side_effect = (
            lambda key: types.SimpleNamespace(
                key=key, entry_type='article',
                get=lambda name: '') if key else None)
        self.type_entry = _EntryDouble('article')
        self.key_entry = _EntryDouble('old')
        self.field_entries = {'author': _EntryDouble('Ada')}
        self.extra_fields = mock.Mock()
        self.extra_fields.get_buffer.return_value = _BufferDouble()
        self.save_button = mock.Mock()
        self.form_banner = _BannerDouble()
        self.banner = _BannerDouble()
        self.can_close = True
        self.is_closed = False
        self.close_attempt_handlers = []
        self.main_window = mock.Mock()
        self.navigation_view = mock.Mock()
        self._nav_stack = [self.PAGE_LIBRARY]
        self.loaded_sources = []
        self.search_texts = []
        self.applied_texts = []
        self.updated_ui = []
        self.rendered_entries = []
        self.composer_errors = []
        self.focus_calls = []
        self.fail_apply = None
        self.store.add_entry.return_value = 'added text'
        self.store.update_entry.return_value = 'updated text'

    def set_can_close(self, value):
        self.can_close = value

    def connect(self, signal, handler):
        assert signal == 'close-attempt', signal
        self.close_attempt_handlers.append(handler)

    def close(self):
        if not self.can_close:
            for handler in self.close_attempt_handlers:
                handler(self)
            return
        self.is_closed = True

    def edit_text(self, **values):
        for name, text in values.items():
            getattr(self, name).text = text
        # 真实弹窗靠各 EntryRow 的 notify::text 同步 can-close / Save 按钮；
        # 替身没有信号机制，改值后手动同步一次，与真实行为等价。
        self._sync_can_close()

    # --- 替身自有的界面/业务桩 ---
    def _apply_text(self, text):
        if self.fail_apply is not None:
            raise self.fail_apply
        self.applied_texts.append(text)

    def _load_source(self, source):
        self.loaded_sources.append(source)

    def _set_search_text(self, text):
        self.search_texts.append(text)

    def _update_citation_ui(self):
        self.updated_ui.append(self.page)

    def _render_entry_page(self):
        self.rendered_entries.append(self.detail_key)
        return True

    def _show_composer_error(self, message):
        self.composer_errors.append(message)

    def _focus_library_row(self, key):
        self.focus_calls.append(key)


class DraftGuardLogicTest(unittest.TestCase):

    def setUp(self):
        namespace, self.adw, self.glib, _latexdb = make_namespace()
        self.dialog = _DraftDouble()
        attach(self.dialog, DRAFT_METHODS, namespace)
        self.dialog.save_button = mock.Mock()
        self.alerts = []

        def make_alert(**kwargs):
            alert = _AlertDouble()
            alert.heading = kwargs.get('heading')
            alert.body = kwargs.get('body')
            self.alerts.append(alert)
            return alert

        self.adw.AlertDialog.side_effect = make_alert
        self.dialog.close_attempt_handlers = [self.dialog._on_close_attempt]

    def respond(self, response, index=-1):
        alert = self.alerts[index]
        self.assertTrue(alert.handlers)
        alert.handlers[0](alert, response)

    def _open_form(self):
        self.dialog.page = self.dialog.PAGE_FORM
        self.dialog._begin_form_snapshot()
        self.assertTrue(self.dialog.can_close)

    # --- 关闭守卫 ---

    def test_clean_form_closes_without_prompt(self):
        self._open_form()
        self.dialog._on_close_attempt(self.dialog)
        self.assertTrue(self.dialog.is_closed)
        self.assertEqual(self.alerts, [])

    def test_dirty_form_locks_can_close(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.assertFalse(self.dialog.can_close)

    def test_close_with_unsaved_edit_asks_first(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(len(self.alerts), 1)

    def test_confirmation_defaults_to_keep_editing_and_discard_is_destructive(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        alert = self.alerts[0]
        self.assertEqual(alert.appearance['discard'],
                         self.adw.ResponseAppearance.DESTRUCTIVE)
        self.assertEqual(alert.default_response, 'cancel')
        self.assertEqual(alert.close_response, 'cancel')
        self.assertIn(('cancel', 'Keep Editing'), alert.responses)
        self.assertIn(('discard', 'Discard'), alert.responses)

    def test_discard_response_closes_the_dialog(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.respond('discard')
        self.assertTrue(self.dialog.is_closed)
        self.assertIsNone(self.dialog._form_snapshot)
        self.assertIsNone(self.dialog.editing_key)

    def test_keep_editing_response_leaves_form_untouched(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        snapshot = self.dialog._form_snapshot
        self.dialog._on_close_attempt(self.dialog)
        self.respond('cancel')
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_FORM)
        self.assertEqual(self.dialog.key_entry.get_text(), 'changed')
        self.assertIs(self.dialog._form_snapshot, snapshot)
        self.assertFalse(self.dialog.can_close)
        self.assertIsNone(self.dialog._pending_form_action)

    def test_repeated_attempts_do_not_stack_confirmations(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_close_attempt(self.dialog)
        self.dialog._on_close_attempt(self.dialog)
        self.dialog._on_cancel_edit(None)
        self.assertEqual(len(self.alerts), 1)

    # --- Cancel 与草稿 ---

    def test_cancel_with_draft_asks_and_keep_editing_stays(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_cancel_edit(None)
        self.assertEqual(len(self.alerts), 1)
        self.respond('cancel')
        self.assertEqual(self.dialog.page, self.dialog.PAGE_FORM)
        self.assertEqual(self.dialog.key_entry.get_text(), 'changed')
        self.assertFalse(self.dialog.is_closed)

    def test_cancel_discard_leaves_form_and_resets_editing(self):
        self._open_form()
        self.dialog.edit_text(key_entry='changed')
        self.dialog._on_cancel_edit(None)
        self.respond('discard')
        self.assertEqual(self.dialog.page, self.dialog.PAGE_LIBRARY)
        self.assertIsNone(self.dialog._form_snapshot)
        self.assertIsNone(self.dialog.editing_key)
        self.assertIn(self.dialog.page, self.dialog.updated_ui)

    def test_cancel_clean_form_leaves_without_prompt(self):
        self._open_form()
        self.dialog._on_cancel_edit(None)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.dialog.page, self.dialog.PAGE_LIBRARY)
        self.assertIsNone(self.dialog._form_snapshot)

    def test_form_returns_to_entry_when_editing_from_entry(self):
        self._open_form()
        self.dialog._form_return_page = self.dialog.PAGE_ENTRY
        self.dialog._on_cancel_edit(None)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_ENTRY)
        self.assertEqual(self.dialog.rendered_entries, ['old'])

    # --- Save 按钮可用性与保存结果 ---

    def test_save_requires_changes_and_nonempty_type_and_key(self):
        self._open_form()
        self.dialog._sync_can_close()
        self.assertIs(self.dialog.save_button.set_sensitive.call_args.args[0], False)
        self.dialog.edit_text(key_entry='new')
        self.assertIs(self.dialog.save_button.set_sensitive.call_args.args[0], True)
        self.dialog.edit_text(key_entry='   ')
        self.assertIs(self.dialog.save_button.set_sensitive.call_args.args[0], False)
        self.dialog.edit_text(key_entry='new', type_entry='  ')
        self.assertIs(self.dialog.save_button.set_sensitive.call_args.args[0], False)
        self.dialog.edit_text(type_entry='article')
        self.assertIs(self.dialog.save_button.set_sensitive.call_args.args[0], True)

    def test_save_failure_keeps_form_draft_and_shows_banner(self):
        self._open_form()
        self.dialog.edit_text(key_entry='bad')
        snapshot = self.dialog._form_snapshot
        self.dialog.fail_apply = _BibTeXEntryError('broken file')
        self.dialog._on_save_entry(None)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_FORM)
        self.assertEqual(self.dialog.key_entry.get_text(), 'bad')
        self.assertIs(self.dialog._form_snapshot, snapshot)
        self.assertEqual(self.dialog.form_banner.title, 'broken file')
        self.assertTrue(self.dialog.form_banner.revealed)
        self.assertEqual(self.dialog.editing_key, 'old')
        self.assertEqual(self.dialog.applied_texts, [])
        self.dialog.store.update_entry.assert_called_once()

    def test_save_success_edit_migrates_cited_key_and_returns_to_entry(self):
        self._open_form()
        self.dialog.cited_keys = {'old', 'other'}
        self.dialog.edit_text(key_entry='new')
        self.dialog._on_save_entry(None)
        self.assertEqual(self.dialog.applied_texts, ['updated text'])
        self.assertEqual(self.dialog.cited_keys, {'new', 'other'})
        self.assertEqual(self.dialog.detail_key, 'new')
        self.assertIsNone(self.dialog.editing_key)
        self.assertIsNone(self.dialog._form_snapshot)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_ENTRY)
        self.assertFalse(self.dialog.form_banner.revealed)
        self.assertEqual(self.dialog.rendered_entries, ['new'])

    def test_save_success_new_entry_clears_search_and_returns_to_library(self):
        self._open_form()
        self.dialog.editing_key = None
        self.dialog.cited_keys = set()
        self.dialog.edit_text(key_entry='fresh')
        self.dialog._on_save_entry(None)
        self.dialog.store.add_entry.assert_called_once()
        self.assertEqual(self.dialog.detail_key, 'fresh')
        self.assertEqual(self.dialog.page, self.dialog.PAGE_LIBRARY)
        self.assertIn('', self.dialog.search_texts)
        self.assertEqual(self.glib.idle_add.call_args.args[1], 'fresh')
        self.assertEqual(self.dialog.loaded_sources, [self.dialog.selected_source])

    def test_additional_fields_reject_duplicate_known_field(self):
        self.dialog.extra_fields.get_buffer.return_value.text = 'author = Other'
        with self.assertRaises(_BibTeXEntryError):
            self.dialog._collect_form_fields()

    def test_source_switch_resets_selection_draft_and_search(self):
        self._open_form()
        self.dialog.page = self.dialog.PAGE_LIBRARY
        self.dialog.detail_key = 'old'
        self.dialog.cited_keys = {'old'}
        self.dialog.editing_key = 'old'
        self.dialog._select_source({'path': '/b.bib', 'label': 'b'})
        self.assertIsNone(self.dialog.editing_key)
        self.assertIsNone(self.dialog._form_snapshot)
        self.assertIsNone(self.dialog.detail_key)
        self.assertEqual(self.dialog.cited_keys, set())
        self.assertEqual(self.dialog.search_texts, [''])
        self.assertEqual(self.dialog.loaded_sources,
                         [{'path': '/b.bib', 'label': 'b'}])

    def test_show_page_redirects_missing_entry_and_missing_store(self):
        self.dialog.store.get_entry.side_effect = lambda key: None
        self.dialog.detail_key = 'gone'
        self.dialog._show_page(self.dialog.PAGE_ENTRY)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_LIBRARY)
        self.assertIsNone(self.dialog.detail_key)
        self.dialog.store = None
        self.dialog.page = self.dialog.PAGE_FORM
        self.dialog._show_page(self.dialog.PAGE_FORM)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_LIBRARY)


COMPOSER_METHODS = (
    '_entry_for_key', '_build_citation_text', '_insert_citation_text',
    '_update_insert_preview', '_refresh_composer_rows', '_update_citation_ui',
    '_on_entry_check_toggled', '_on_remove_cited', '_on_insert_clear',
    '_on_insert_citation_multi', '_deliver_pending_toast',
)


class _ComposerDouble:
    PAGE_LIBRARY = 'library'
    PAGE_ENTRY = 'entry'
    PAGE_CITE = 'cite'
    PAGE_FORM = 'form'

    def __init__(self):
        self.page = self.PAGE_CITE
        self.cited_keys = set()
        self._pending_close_message = None
        self.detail_key = 'alpha'
        self.editing_key = None
        entries = {
            'alpha': types.SimpleNamespace(
                key='alpha', entry_type='article',
                get=lambda name: 'Alpha Title' if name == 'title' else ''),
            'beta': types.SimpleNamespace(
                key='beta', entry_type='book',
                get=lambda name: 'Beta Title' if name == 'title' else ''),
        }
        self.store = mock.Mock()
        self.store.get_entry.side_effect = lambda key: entries.get(key)
        self.document = mock.Mock()
        self.document.is_latex_document.return_value = True
        self.document.user_action_group.return_value = mock.MagicMock()
        self.insert_command_selected = '\\cite'
        self.insert_locator_entry = _EntryDouble('')
        self.composer_stack = mock.Mock()
        self.selected_group = mock.Mock()
        self.selected_rows = []
        self.composer_title = mock.Mock()
        self.composer_banner = _BannerDouble()
        self.composer_errors = []
        self.insert_preview = mock.Mock()
        self.insert_button_multi = mock.Mock()
        self.library_footer = mock.Mock()
        self.selection_label = mock.Mock()
        self.insert_clear_button = mock.Mock()
        self.open_composer_button = mock.Mock()
        self.entry_insert_button = mock.Mock()
        self.entry_rows = []
        self.can_close = True
        self.is_closed = False
        self.close_attempt_handlers = []
        self.main_window = mock.Mock()
        self.navigation_view = mock.Mock()
        self._nav_stack = [self.PAGE_LIBRARY]
        self.synced_rows = 0

    def set_can_close(self, value):
        self.can_close = value

    def connect(self, signal, handler):
        assert signal == 'close-attempt', signal
        self.close_attempt_handlers.append(handler)

    def close(self):
        if not self.can_close:
            for handler in self.close_attempt_handlers:
                handler(self)
            return
        self.is_closed = True

    def _can_insert_citations(self):
        return self.document is not None and self.document.is_latex_document()

    def _icon_button(self, icon_name, tooltip):
        button = mock.Mock()
        button._tooltip = tooltip
        return button

    def _sync_row_checkboxes(self):
        self.synced_rows += 1

    def _show_composer_error(self, message):
        self.composer_errors.append(message)
        self.composer_banner.set_title(message)
        self.composer_banner.set_revealed(bool(message))

    def _insert_citation_text(self):
        if not self._can_insert_citations() or not self.cited_keys:
            return ''
        text = self._build_citation_text(
            self.insert_command_selected,
            sorted(self.cited_keys),
            self.insert_locator_entry.get_text().strip(),
        )
        if not text:
            return ''
        buffer = self.document.source_buffer
        with self.document.user_action_group():
            buffer.insert_at_cursor(text)
        self.document.scroll_cursor_onscreen()
        return text


class ComposerLogicTest(unittest.TestCase):

    def setUp(self):
        namespace, self.adw, self.glib, self.latexdb = make_namespace()
        self.dialog = _ComposerDouble()
        attach(self.dialog, COMPOSER_METHODS, namespace)
        self.toasts = []
        self.adw.Toast.new.side_effect = lambda message: self.toasts.append(message) or types.SimpleNamespace(text=message)

    def test_selection_rows_and_preview_follow_cited_keys(self):
        self.dialog.cited_keys = {'alpha', 'beta'}
        self.dialog._update_citation_ui()
        self.assertEqual(len(self.dialog.selected_rows), 2)
        self.dialog.composer_stack.set_visible_child_name.assert_called_with('form')
        self.dialog.selected_group.set_visible.assert_called_with(True)
        self.dialog.composer_title.set_title.assert_called_with('Insert Citations')
        self.assertEqual(
            self.dialog.insert_preview.set_text.call_args.args[0],
            '\\cite{alpha, beta}')
        self.assertIs(self.dialog.insert_button_multi.set_sensitive.call_args.args[0], True)

    def test_locator_and_command_update_preview(self):
        self.dialog.cited_keys = {'beta', 'alpha'}
        self.dialog.insert_command_selected = '\\parencite'
        self.dialog.insert_locator_entry.set_text('p. 12')
        self.dialog._update_insert_preview()
        self.assertEqual(
            self.dialog.insert_preview.set_text.call_args.args[0],
            '\\parencite[p. 12]{alpha, beta}')

    def test_removing_last_selection_stays_on_composer_empty_page(self):
        self.dialog.cited_keys = {'alpha'}
        self.dialog._update_citation_ui()
        self.dialog._on_remove_cited(None, 'alpha')
        self.assertEqual(self.dialog.cited_keys, set())
        self.assertEqual(self.dialog.page, self.dialog.PAGE_CITE)
        self.dialog.composer_stack.set_visible_child_name.assert_called_with('empty')
        self.dialog.selected_group.set_visible.assert_called_with(False)
        self.assertIs(self.dialog.insert_button_multi.set_sensitive.call_args.args[0], False)
        self.dialog.insert_clear_button.set_sensitive.assert_called_with(False)
        self.dialog.open_composer_button.set_sensitive.assert_called_with(False)

    def test_clear_removes_all_selection(self):
        self.dialog.cited_keys = {'alpha', 'beta'}
        self.dialog._update_citation_ui()
        self.dialog._on_insert_clear(None)
        self.assertEqual(self.dialog.cited_keys, set())
        self.dialog.composer_stack.set_visible_child_name.assert_called_with('empty')

    def test_checkbox_toggle_is_the_source_of_truth(self):
        checkbox = mock.Mock()
        checkbox.get_active.return_value = True
        self.dialog._on_entry_check_toggled(checkbox, 'alpha')
        self.assertEqual(self.dialog.cited_keys, {'alpha'})
        checkbox.get_active.return_value = False
        self.dialog._on_entry_check_toggled(checkbox, 'alpha')
        self.assertEqual(self.dialog.cited_keys, set())

    def test_insert_failure_stays_on_composer_with_banner(self):
        self.dialog.document.is_latex_document.return_value = False
        self.dialog.cited_keys = {'alpha'}
        self.dialog._on_insert_citation_multi(None)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(self.dialog.page, self.dialog.PAGE_CITE)
        self.assertEqual(self.dialog.composer_errors[-1],
                         'Citations can only be inserted into a LaTeX document')
        self.assertTrue(self.dialog.composer_banner.revealed)

    def test_insert_without_selection_stays_on_composer(self):
        self.dialog.cited_keys = set()
        self.dialog._on_insert_citation_multi(None)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(self.dialog.composer_errors[-1],
                         'Select at least one entry to cite')

    def test_insert_success_defers_toast_until_closed(self):
        self.dialog.cited_keys = {'alpha'}
        self.dialog._on_insert_citation_multi(None)
        self.assertTrue(self.dialog.is_closed)
        self.assertEqual(self.dialog._pending_close_message,
                         'Inserted citation with 1 key')
        # 关闭前不得向主窗口发 Toast。
        self.assertEqual(self.toasts, [])
        self.dialog.main_window.toast_overlay.add_toast.assert_not_called()
        self.dialog._deliver_pending_toast()
        self.assertEqual(self.toasts, ['Inserted citation with 1 key'])
        self.dialog.main_window.toast_overlay.add_toast.assert_called_once()
        self.assertIsNone(self.dialog._pending_close_message)
        # 重复清理不应重复发送。
        self.dialog._deliver_pending_toast()
        self.assertEqual(self.toasts, ['Inserted citation with 1 key'])

    def test_insert_writes_citation_at_cursor(self):
        self.dialog.cited_keys = {'beta', 'alpha'}
        self.dialog.insert_locator_entry.set_text('')
        self.dialog.document.source_buffer = mock.Mock()
        text = self.dialog._insert_citation_text()
        self.assertEqual(text, '\\cite{alpha, beta}')
        self.dialog.document.source_buffer.insert_at_cursor.assert_called_once_with(
            '\\cite{alpha, beta}')
        self.dialog.document.scroll_cursor_onscreen.assert_called_once()
        self.dialog.document.user_action_group.assert_called_once_with()


class DraftGuardWiringTest(unittest.TestCase):
    '''守卫与页面状态必须真的接在弹窗上，否则替身只是在测自己写的语义。'''

    def setUp(self):
        self.source = (REPO / SOURCE).read_text(encoding='utf-8')
        self.methods = {node.name: node for node in parse_class().body
                        if isinstance(node, ast.FunctionDef)}

    def attribute_names(self, node):
        return [child.attr for child in ast.walk(node)
                if isinstance(child, ast.Attribute)]

    def called_attribute_names(self, node):
        return [child.func.attr for child in ast.walk(node)
                if isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)]

    def test_init_connects_guards_and_single_column_size(self):
        init = self.methods['__init__']
        constants = [child.value for child in ast.walk(init)
                     if isinstance(child, ast.Constant)]
        self.assertIn('close-attempt', constants)
        self.assertIn('closed', constants)
        self.assertIn('_on_close_attempt', self.attribute_names(init))
        self.assertIn('_on_closed', self.attribute_names(init))
        self.assertIn('set_can_close', self.called_attribute_names(init))
        self.assertIn('set_content_width', self.called_attribute_names(init))
        self.assertIn('set_content_height', self.called_attribute_names(init))
        self.assertIn(600, constants)
        self.assertIn(640, constants)

    def test_form_page_wires_watchers_default_and_banner_outside_scroller(self):
        build = self.methods['_build_form_page']
        self.assertIn('_watch_form_changes', self.called_attribute_names(build))
        self.assertIn('set_default_widget', self.called_attribute_names(build))
        watch = self.methods['_watch_form_changes']
        self.assertIn('notify::text',
                      [child.value for child in ast.walk(watch)
                       if isinstance(child, ast.Constant)])

    def test_snapshot_taken_when_opening_forms(self):
        for name in ('_start_new_entry', '_on_edit_entry'):
            self.assertIn('_begin_form_snapshot',
                          self.called_attribute_names(self.methods[name]), name)

    def test_leaving_form_entry_points_consult_the_guard(self):
        for name in ('_on_close_attempt', '_on_cancel_edit'):
            self.assertIn('_confirm_form_discard',
                          self.called_attribute_names(self.methods[name]), name)

    def test_filtering_does_not_prompt(self):
        '''搜索/排序只重建列表，不触发丢弃确认。'''
        for name in ('_on_search_changed', '_on_sort_change_state'):
            self.assertNotIn('_confirm_form_discard',
                             self.called_attribute_names(self.methods[name]), name)

    def test_close_attempt_honours_the_guard_result(self):
        attempt = self.methods['_on_close_attempt']
        ifs = [node for node in ast.walk(attempt) if isinstance(node, ast.If)]
        self.assertTrue(ifs, 'close-attempt 必须根据守卫结果分支')
        self.assertTrue(any('_close_after_discard'
                            in self.called_attribute_names(node)
                            for node in ast.walk(attempt)),
                        'close-attempt 必须能真正关闭弹窗')

    def test_save_failure_is_reported_on_form_page(self):
        save = self.methods['_on_save_entry']
        self.assertIn('_show_form_error', self.called_attribute_names(save))
        self.assertNotIn('_show_message', self.called_attribute_names(save))

    def test_composer_removes_guard_leaving_actions_not_required(self):
        '''新结构里离开 Form 只有 Cancel/关闭；来源切换、Add、Format、Reload
        都在 Library 页可达，不能绕过表单守卫（Form 页无这些控件）。'''
        for name in ('_on_source_selected', '_select_source',
                     '_on_add_entry', '_on_format_bibliography',
                     '_on_banner_reload'):
            self.assertNotIn('_confirm_form_discard',
                             self.called_attribute_names(self.methods[name]), name)

    def test_insert_success_closes_and_defers_toast_delivery(self):
        insert = self.methods['_on_insert_citation_multi']
        self.assertIn('_pending_close_message', self.attribute_names(insert))
        self.assertIn('close', self.called_attribute_names(insert))
        self.assertNotIn('_deliver_pending_toast',
                         self.called_attribute_names(insert))
        closed = self.methods['_on_closed']
        self.assertIn('_deliver_pending_toast',
                      self.called_attribute_names(closed))
        deliver = self.methods['_deliver_pending_toast']
        self.assertIn(
            'overlay.add_toast(Adw.Toast.new(message))',
            [ast.unparse(node) for node in ast.walk(deliver)
             if isinstance(node, ast.Call)])

    def test_source_switch_clears_citation_and_detail_state(self):
        select = self.methods['_select_source']
        names = self.attribute_names(select)
        self.assertIn('cited_keys', names)
        self.assertIn('detail_key', names)
        self.assertIn('_reset_editing', self.called_attribute_names(select))
        self.assertIn('_set_search_text', self.called_attribute_names(select))

    def test_single_column_navigation_without_paned(self):
        self.assertNotIn('Gtk.Paned', self.source)
        build = self.methods['_build_view']
        self.assertIn('Adw.NavigationView()',
                      [ast.unparse(node) for node in ast.walk(build)
                       if isinstance(node, ast.Call)])
        self.assertIn('navigation_view', self.attribute_names(build))
        self.assertNotIn('SLIDE_LEFT_RIGHT',
                         [node.attr for node in ast.walk(build)
                          if isinstance(node, ast.Attribute)])
        show = self.methods['_show_page']
        self.assertIn('push_by_tag',
                      self.called_attribute_names(show))
        self.assertIn('pop_to_tag',
                      self.called_attribute_names(show))

    def test_navigation_keeps_size_and_header_stays_single_line(self):
        build = self.methods['_build_view']
        calls = [ast.unparse(node) for node in ast.walk(build)
                 if isinstance(node, ast.Call)]
        # 原生导航动画（与设置页 NavigationView 同款），Esc 仍归弹窗。
        self.assertIn('self.navigation_view.set_animate_transitions(True)', calls)
        self.assertIn('self.navigation_view.set_pop_on_escape(False)', calls)
        new_page = self.methods['_new_page']
        page_calls = [ast.unparse(node) for node in ast.walk(new_page)
                      if isinstance(node, ast.Call)]
        self.assertIn('nav_page.set_tag(name)', page_calls)
        self.assertIn('self.navigation_view.add(nav_page)', page_calls)
        source = self.methods['_build_source_button']
        self.assertNotIn(
            'VERTICAL',
            [node.attr for node in ast.walk(source)
             if isinstance(node, ast.Attribute)])
        self.assertIn('source_name_label', self.attribute_names(source))
        self.assertNotIn('source_subtitle_label', self.source)

    def test_dialog_uses_fixed_design_size_without_content_following(self):
        init = self.methods['__init__']
        calls = [ast.unparse(node) for node in ast.walk(init)
                 if isinstance(node, ast.Call)]
        self.assertIn('self.set_content_width(UIZoomManager.scale_px(600))',
                      calls)
        self.assertIn('self.set_content_height(UIZoomManager.scale_px(640))',
                      calls)
        self.assertIn('self.set_follows_content_size(False)', calls)
        self.assertNotIn('self.set_follows_content_size(True)', calls)

    def test_wrapping_labels_avoid_word_char_min_width_trap(self):
        card = self.methods['_build_text_card']
        self.assertIn(
            'label.set_wrap_mode(Gtk.WrapMode.CHAR)',
            [ast.unparse(node) for node in ast.walk(card)
             if isinstance(node, ast.Call)])
        entry = self.methods['_build_entry_page']
        entry_calls = [ast.unparse(node) for node in ast.walk(entry)
                       if isinstance(node, ast.Call)]
        self.assertIn(
            'self.entry_title_label.set_wrap_mode(Gtk.WrapMode.WORD)',
            entry_calls)
        self.assertIn(
            'self.entry_meta_label.set_wrap_mode(Gtk.WrapMode.WORD)',
            entry_calls)
        self.assertNotIn('WORD_CHAR',
                         [node.attr for node in ast.walk(card)
                          if isinstance(node, ast.Attribute)])
        self.assertNotIn('WORD_CHAR',
                         [node.attr for node in ast.walk(entry)
                          if isinstance(node, ast.Attribute)])

    def test_entry_rows_are_fully_clickable_and_open_entry_in_window(self):
        row = self.methods['_build_entry_row']
        calls = [ast.unparse(node) for node in ast.walk(row)
                 if isinstance(node, ast.Call)]
        self.assertIn('row.set_activatable(True)', calls)
        self.assertIn("row.connect('activated', self._on_open_entry, entry.key)",
                      calls)
        self.assertNotIn('details_button', self.source)
        self.assertNotIn('View Details for', self.source)
        focus = self.methods['_focus_library_row']
        self.assertIn('row.grab_focus()', [ast.unparse(node) for node in ast.walk(focus)
                                         if isinstance(node, ast.Call)])


if __name__ == '__main__':
    unittest.main()
