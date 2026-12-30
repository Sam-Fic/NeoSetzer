#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Expand user snippets with a Tab-trigger or a per-snippet shortcut.

The key controller deliberately sits on the scrolled window (an ancestor of
the source view), like smart typing.  Capture controllers on the same widget
run in reverse attach order, so this sees Tab before autocomplete and the
document controller, yet returns False untouched when it has no exact match.
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk

from setzer.app.service_locator import ServiceLocator
from setzer.document import ime_preedit
from setzer.helpers.accelerators import (
    MODIFIER_KEYVAL_NAMES, normalize_accelerator)
from setzer.snippets.placeholders import SELECTED_TEXT_TOKEN
from setzer.snippets.snippet_expansion import (
    find_trigger_at_cursor, should_expand_on_tab, should_expand_shortcut)
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore


_KEYVAL_TAB = Gdk.keyval_from_name('Tab')
_KEYVAL_ISO_LEFT_TAB = Gdk.keyval_from_name('ISO_Left_Tab')
_KEYVAL_ESCAPE = Gdk.keyval_from_name('Escape')
_FUNCTION_KEYVALS = {
    Gdk.keyval_from_name('F{}'.format(number)) for number in range(1, 13)}


class SnippetExpansionController(object):

    def __init__(self, document):
        self.document = document
        self.store = UserSnippetStore(ServiceLocator.get_config_folder())
        self._revision = None
        self._snippets = ()
        self._shortcut_map = {}

        self.key_controller = Gtk.EventControllerKey()
        self.key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.key_controller.connect('key-pressed', self.on_key_pressed)
        document.view.scrolled_window.add_controller(self.key_controller)

    def shutdown(self):
        try:
            self.document.view.scrolled_window.remove_controller(self.key_controller)
        except (AttributeError, TypeError):
            pass
        self.key_controller = None
        self._snippets = ()
        self._shortcut_map = {}

    def on_key_pressed(self, controller, keyval, keycode, state):
        if not self.document.view.source_view.has_focus():
            return False
        modifiers = Gtk.accelerator_get_default_mod_mask()
        state_modifiers = state & modifiers

        session = getattr(self.document, 'snippet_session', None)
        if session is not None:
            autocomplete = getattr(self.document, 'autocomplete', None)
            if autocomplete is not None and autocomplete.is_active:
                session = None
        if session is not None and self._ime_composing():
            # 组字期间 Tab / Shift+Tab 是候选词翻页，Escape 是取消组字：都不该被
            # 读成占位符跳转。展开分支另有纯谓词把关（should_expand_* 的
            # ime_composing 入参），这里补上会话这条路。
            return False
        if session is not None:
            if keyval == _KEYVAL_ESCAPE:
                session.finish()
                return False
            if keyval == _KEYVAL_TAB and state_modifiers == 0:
                if session.next_stop():
                    return True
                return False
            if (keyval == _KEYVAL_ISO_LEFT_TAB or
                    (keyval == _KEYVAL_TAB and
                     state_modifiers == Gdk.ModifierType.SHIFT_MASK)):
                return session.previous_stop()

        if keyval in (_KEYVAL_TAB, _KEYVAL_ISO_LEFT_TAB) and state_modifiers == 0:
            return self._expand_tab()

        if Gdk.keyval_name(keyval) in MODIFIER_KEYVAL_NAMES:
            return False
        has_modifier = bool(state_modifiers & (
            Gdk.ModifierType.CONTROL_MASK |
            Gdk.ModifierType.ALT_MASK |
            Gdk.ModifierType.SUPER_MASK))
        if not has_modifier and keyval not in _FUNCTION_KEYVALS:
            return False

        accelerator = normalize_accelerator(
            Gtk.accelerator_name(keyval, state_modifiers))
        snippet = self._shortcut_snippets().get(accelerator)
        if snippet is None:
            return False
        if not should_expand_shortcut(
                # 正文引用 ``$SELECTED_TEXT`` 的片段是显式的「包裹选区」工具：
                # 此时保留选区，交给 insert_snippet_text 替换。其他片段仍按
                # 旧规则让位，避免一个按键静默吞掉选中内容。
                has_selection=(self._has_selection() and
                               SELECTED_TEXT_TOKEN not in snippet.body),
                multicursor_active=self._multicursor_active(),
                editable=self._editable(),
                ime_composing=self._ime_composing()):
            return False

        self.document.insert_snippet_text(snippet.body)
        self._deactivate_autocomplete()
        return True

    def _expand_tab(self):
        if not self.document.settings.get_value(
                'preferences', 'enable_snippet_tab_expansion'):
            return False

        insert_iter = self.document.source_buffer.get_iter_at_mark(
            self.document.source_buffer.get_insert())
        line_before_cursor = self.document.get_line(
            insert_iter.get_line())[:insert_iter.get_line_offset()]
        match = find_trigger_at_cursor(
            line_before_cursor, self._snippets_snapshot())
        if match is None:
            return False

        # 先确认命中了触发器再查语法上下文：普通 Tab 缩进/跳括号每次都做
        # 一次 syntax class 查询没有意义。
        if not should_expand_on_tab(
                enabled=True,
                has_match=True,
                defer_to_completion=self._completion_owns_tab(),
                has_selection=self._has_selection(),
                multicursor_active=self._multicursor_active(),
                editable=self._editable(),
                ime_composing=self._ime_composing(),
                in_literal_context=self._in_literal_context()):
            return False

        line_start_offset = insert_iter.get_offset() - insert_iter.get_line_offset()
        self.document.insert_snippet_text(
            match.snippet.body, start_offset=line_start_offset + match.start_index)
        self._deactivate_autocomplete()
        return True

    def _snippets_snapshot(self):
        try:
            revision = self.store.revision
        except SnippetStoreError:
            return self._snippets
        if revision == self._revision:
            return self._snippets
        try:
            snippets = tuple(self.store.list_snippets())
        except SnippetStoreError:
            return self._snippets
        active = tuple(
            snippet for snippet in snippets if getattr(snippet, 'enabled', True))
        shortened = {}
        for snippet in active:
            accelerator = normalize_accelerator(snippet.shortcut)
            if accelerator:
                shortened.setdefault(accelerator, snippet)
        self._revision = revision
        self._snippets = active
        self._shortcut_map = shortened
        return snippets

    def _shortcut_snippets(self):
        self._snippets_snapshot()
        return self._shortcut_map

    def _completion_owns_tab(self):
        autocomplete = getattr(self.document, 'autocomplete', None)
        if autocomplete is None:
            return False
        return not autocomplete.allows_snippet_tab_expansion()

    def _has_selection(self):
        return self.document.source_buffer.get_has_selection()

    def _multicursor_active(self):
        multicursor = getattr(self.document, 'multicursor', None)
        if multicursor is None:
            return False
        return multicursor.has_multiple_cursors() or multicursor.is_column_mode()

    def _editable(self):
        return self.document.view.source_view.get_editable()

    def _ime_composing(self):
        return ime_preedit.is_composing(self.document)

    def _in_literal_context(self):
        '''光标是否在 verbatim / lstlisting / minted 等字面环境里。

        与自动补全共用 ``code-context`` 语法类；注释不算——注释里的纯文本
        片段仍可用。语法引擎不可用时按「不在字面环境」处理，保持旧行为。
        '''
        try:
            buffer = self.document.source_buffer
            insert_iter = buffer.get_iter_at_mark(buffer.get_insert())
            return bool(self.document.has_syntax_class(
                insert_iter, 'code-context'))
        except (AttributeError, TypeError):
            return False

    def _deactivate_autocomplete(self):
        autocomplete = getattr(self.document, 'autocomplete', None)
        if autocomplete is not None and autocomplete.is_active:
            autocomplete.deactivate()