#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk

from setzer.document import ime_preedit
from setzer.document.update_matching_blocks.begin_end_match import (
    find_cursor_in_begin_end,
    find_paired_block,
    is_in_line_comment,
    sync_character,
)


# Gdk.keyval_from_name 是 C 函数 + 字符串查表，每次按键调用 3-6 次。
# 模块级预计算为整数常量后，热路径只做整数比较。
_KEYVAL_BACKSPACE = Gdk.keyval_from_name('BackSpace')
_KEYVAL_DELETE = Gdk.keyval_from_name('Delete')


class UpdateMatchingBlocks(object):

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer

        self.is_enabled = self.document.settings.get_value('preferences', 'update_matching_blocks')

        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self.on_keypress)
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.document.view.source_view.add_controller(key_controller)

        self.document.settings.connect('settings_changed', self.on_settings_changed)

    def on_settings_changed(self, settings, parameter):
        item = parameter[1]

        if item in (None, 'update_matching_blocks'):
            self.is_enabled = settings.get_value('preferences', 'update_matching_blocks')

    def on_keypress(self, controller, keyval, keycode, state):
        # 组字期间敲的字母是拼音而不是环境名：同步改写配对的 \end{} 名字并
        # 吞键，输入法随后又把字母插进名字里。让路给输入法。
        if ime_preedit.is_composing(self.document):
            return False
        if self.document.autocomplete.is_active:
            return False
        if not self.is_enabled:
            return False

        multicursor = getattr(self.document, 'multicursor', None)
        if multicursor is not None and (
                multicursor.has_multiple_cursors() or multicursor.is_column_mode()):
            return False

        # Shift 必须放行：*、大写和法语键盘上的数字都要能同步。Ctrl/Alt/
        # Super 等快捷键组合仍然拦下。
        modifiers = Gtk.accelerator_get_default_mod_mask()
        if state & (modifiers & ~Gdk.ModifierType.SHIFT_MASK):
            return False

        if keyval in (_KEYVAL_BACKSPACE, _KEYVAL_DELETE):
            return self.handle_keypress_inside_begin_or_end(keyval, None)

        char = sync_character(Gdk.keyval_to_unicode(keyval))
        if char is None:
            return False
        return self.handle_keypress_inside_begin_or_end(keyval, char)

    def handle_keypress_inside_begin_or_end(self, keyval, char):
        buffer = self.source_buffer
        if buffer.get_has_selection():
            return False

        insert_iter = buffer.get_iter_at_mark(buffer.get_insert())
        line = self.document.get_line(insert_iter.get_line())
        line_offset = insert_iter.get_line_offset()
        cursor_offset = insert_iter.get_offset()

        # verbatim / \verb / lstlisting 等原文上下文里出现的 \begin 只是
        # 字面文本，不参与同步。
        if self.document.has_syntax_class(insert_iter, 'code-context'):
            return False

        # find_cursor_in_begin_end 只做行内快速预筛；真正的配对以当前
        # buffer 全文为准，避免 parser 200ms 防抖留下的旧偏移在快速输入
        # 时把另一端名字写错位。
        match = find_cursor_in_begin_end(line, line_offset)
        if match is None:
            return False
        if is_in_line_comment(line, match[3]):
            return False

        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        def is_literal_offset(offset):
            # verbatim / lstlisting / \verb 等环境里的伪 \begin/\end
            # 不能进入配对栈，否则会顶替真实配对并改写字面文本。
            return self.document.has_syntax_class(
                buffer.get_iter_at_offset(offset), 'code-context')

        pair = find_paired_block(
            text, cursor_offset, is_ignored=is_literal_offset)
        if pair is None:
            return False

        begin_name_start, begin_name_end, end_name_start, end_name_end = pair
        if begin_name_start <= cursor_offset <= begin_name_end:
            edited_start = begin_name_start
            edited_end = begin_name_end
            partner_start = end_name_start
        elif end_name_start <= cursor_offset <= end_name_end:
            edited_start = end_name_start
            edited_end = end_name_end
            partner_start = begin_name_start
        else:
            return False

        if keyval == _KEYVAL_BACKSPACE and cursor_offset == edited_start:
            return False
        if keyval == _KEYVAL_DELETE and cursor_offset == edited_end:
            return False

        target_offset = partner_start + (cursor_offset - edited_start)

        with self.document.user_action_group():
            if keyval == _KEYVAL_BACKSPACE:
                if target_offset >= cursor_offset:
                    target_offset -= 1
                buffer.delete(buffer.get_iter_at_offset(cursor_offset - 1),
                              buffer.get_iter_at_offset(cursor_offset))
                buffer.delete(buffer.get_iter_at_offset(target_offset - 1),
                              buffer.get_iter_at_offset(target_offset))
            elif keyval == _KEYVAL_DELETE:
                if target_offset > cursor_offset:
                    target_offset -= 1
                buffer.delete(buffer.get_iter_at_offset(cursor_offset),
                              buffer.get_iter_at_offset(cursor_offset + 1))
                buffer.delete(buffer.get_iter_at_offset(target_offset),
                              buffer.get_iter_at_offset(target_offset + 1))
            else:
                if target_offset >= cursor_offset:
                    target_offset += 1
                buffer.insert_at_cursor(char)
                buffer.insert(buffer.get_iter_at_offset(target_offset), char)

        return True


