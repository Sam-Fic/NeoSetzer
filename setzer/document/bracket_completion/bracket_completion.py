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
from gi.repository import Gtk, Gdk, GLib

from setzer.app.service_locator import ServiceLocator
from setzer.document import ime_preedit
from setzer.document.snippet_session import session_covers
from setzer.document.smart_typing import is_escaped_position
from setzer.document.autocomplete.environment_templates import (
    arguments_have_content, get_environment_completion_tail,
    leading_arguments, list_environment_body_prefix, match_environment_tail,
    normalize_environment_name, required_arguments_update)
from setzer.snippets.placeholders import ParsedSnippet, PlaceholderOccurrence
from setzer.document.update_matching_blocks.begin_end_match import (
    find_cursor_in_begin_end,
    is_in_line_comment,
)


# on_keypress 每次按键都跑，原实现每次都调 Gdk.keyval_from_name 做字符串→
# keyval 查表（C 函数 + 内部哈希）。模块级预计算为整数常量后，热路径只做
# 整数 == 比较。
_KEYVAL_BACKSLASH = Gdk.keyval_from_name('backslash')
_KEYVAL_BRACKETLEFT = Gdk.keyval_from_name('bracketleft')
_KEYVAL_BRACELEFT = Gdk.keyval_from_name('braceleft')
_KEYVAL_PARENLEFT = Gdk.keyval_from_name('parenleft')
_KEYVAL_DOLLAR = Gdk.keyval_from_name('dollar')
_KEYVAL_BRACKETRIGHT = Gdk.keyval_from_name('bracketright')
_KEYVAL_BRACERIGHT = Gdk.keyval_from_name('braceright')
_KEYVAL_PARENRIGHT = Gdk.keyval_from_name('parenright')
_KEYVAL_BACKSPACE = Gdk.keyval_from_name('BackSpace')


# autoclose_brackets 与退格成对删除共用的开→闭映射，bracket_selection 也拿它
# 的键判定「转义后是否 LaTeX 定界符命令」（bracket_selection 的 '\\' 项是
# "包裹选区加反斜杠"，语义不同，保留它自己的字典）。
_OPEN_TO_CLOSING = {'[': ']', '{': '}', '(': ')', '$': '$'}


# 补全弹窗激活时也要放行的「跳出」键：keyval → handle_autoclosing_bracket_overwrite
# 的字符参数。开括号、$ 的「新开一对」与退格不在表里——它们会改动弹窗的查询串，须让位。
_JUMP_OUT_KEYVALS = {
    _KEYVAL_BRACKETRIGHT: ']',
    _KEYVAL_BRACERIGHT: '}',
    _KEYVAL_PARENRIGHT: ')',
    _KEYVAL_DOLLAR: '$',
}


class BracketCompletion(object):

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer

        self.autoclose_enabled = self.document.settings.get_value('preferences', 'enable_bracket_completion')
        self.environment_autocomplete_enabled = self.document.settings.get_value('preferences', 'enable_environment_autocomplete')
        self.bracket_selection_enabled = self.document.settings.get_value('preferences', 'bracket_selection')

        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self.on_keypress)
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.document.view.source_view.add_controller(key_controller)

        self.completion_marks = list()
        # idle 去抖：on_buffer_changed 和 on_cursor_position_changed 单次按键
        # 两路都触发，去抖后只跑一次 reconsider_completion_marks。
        self._reconsider_idle_id = None
        self.document.connect('cursor_position_changed', self.on_cursor_position_changed)
        self.document.connect('changed', self.on_buffer_changed)
        # 保存回调引用以便 shutdown 时断开 settings 单例连接。
        self._settings_callback = self.on_settings_changed
        self.document.settings.connect('settings_changed', self._settings_callback)

    def shutdown(self):
        '''文档关闭时由 Document.shutdown 调用。断开 settings 单例信号连接、
        取消挂起的 idle 回调，防止 settings 持有引用导致文档无法 GC。'''
        try:
            self.document.settings.disconnect('settings_changed', self._settings_callback)
        except (TypeError, KeyError, AttributeError):
            pass
        if self._reconsider_idle_id is not None:
            GLib.source_remove(self._reconsider_idle_id)
            self._reconsider_idle_id = None

    def on_settings_changed(self, settings, parameter):
        item = parameter[1]

        if item in (None, 'enable_bracket_completion'):
            self.autoclose_enabled = settings.get_value(
                'preferences', 'enable_bracket_completion')
            if not self.autoclose_enabled:
                self.reconsider_completion_marks()
        if item in (None, 'enable_environment_autocomplete'):
            self.environment_autocomplete_enabled = settings.get_value(
                'preferences', 'enable_environment_autocomplete')
            if not self.environment_autocomplete_enabled:
                self.reconsider_completion_marks()
        if item in (None, 'bracket_selection'):
            self.bracket_selection_enabled = settings.get_value(
                'preferences', 'bracket_selection')

    def on_keypress(self, controller, keyval, keycode, state):
        # 组字期间 ( ) [ ] { } $ \ 与退格都属于输入法：中文层下它们要产出
        # 全角括号，成对退格还会在拼音回退时误删配对。整体让路。
        if ime_preedit.is_composing(self.document):
            return False

        multicursor = getattr(self.document, 'multicursor', None)
        if multicursor is not None and (
                multicursor.has_multiple_cursors() or multicursor.is_column_mode()):
            return False

        has_selection = self.source_buffer.get_has_selection()
        self._sync_env_name_at_cursor()

        # 环境自动补：输入 \begin{ 时自动补出配对 \end{}（即使补全弹窗已激活）。
        # 有选区时先走包裹逻辑，避免选区被整段环境模板吞掉。
        if (keyval == _KEYVAL_BRACELEFT
                and self.environment_autocomplete_enabled
                and not has_selection
                and self.document.get_chars_at_cursor(-6) == '\\begin'):
            if self._in_code_context():
                return False
            self.complete_environment_on_open()
            return True

        # 按闭合括号跳出自动补出的括号对：判据只有「光标后正好是这个闭合字符」+
        # 「该配对由本编辑器补出（completion_marks 覆盖）」，与补全弹窗无关。旧版整段
        # 落在 is_active 守卫之后，于是打完 {\textbf（弹窗出现）再按 } 被按字面插入，
        # 得到 {\textbf}}。命中即吞键并关弹窗：光标移出括号后 deactivate_if_necessary
        # 仍判定弹窗有效（同线且在查询起点之后），残留候选按 Enter 会把命令插到括号外。
        if not has_selection:
            jump_char = _JUMP_OUT_KEYVALS.get(keyval)
            if (jump_char is not None
                    and self.handle_autoclosing_bracket_overwrite(jump_char)):
                self.document.autocomplete.deactivate()
                return True

        if self.document.autocomplete.is_active: return False

        if has_selection:
            if keyval == _KEYVAL_BACKSLASH:
                return self.bracket_selection('\\')
            if keyval == _KEYVAL_BRACKETLEFT:
                return self.bracket_selection('[')
            if keyval == _KEYVAL_BRACELEFT:
                return self.bracket_selection('{')
            if keyval == _KEYVAL_PARENLEFT:
                return self.bracket_selection('(')
            if keyval == _KEYVAL_DOLLAR:
                return self.bracket_selection('$')
        else:
            # 退格成对删除：光标落在空自动补全的括号内时，一并删掉闭合侧，
            # 避免留下孤立 ')'（判据见 handle_autoclosing_bracket_backspace）。
            if keyval == _KEYVAL_BACKSPACE:
                return self.handle_autoclosing_bracket_backspace()

            # $ 的「跳过已有自动补全的 $」已由跳出分支处理，这里只开新的一对。
            if keyval == _KEYVAL_DOLLAR:
                return self.autoclose_brackets('$')

            if keyval == _KEYVAL_BRACKETLEFT:
                return self.autoclose_brackets('[')
            if keyval == _KEYVAL_BRACELEFT:
                return self.autoclose_brackets('{')
            if keyval == _KEYVAL_PARENLEFT:
                return self.autoclose_brackets('(')

            if keyval == _KEYVAL_BACKSLASH:
                return self.handle_autoclosing_bracket_overwrite('\\')

        return False

    def on_cursor_position_changed(self, document):
        self._schedule_reconsider()

    def on_buffer_changed(self, document):
        self._schedule_reconsider()

    def _schedule_reconsider(self):
        '''单次按键触发 on_buffer_changed + on_cursor_position_changed 两路，
        去抖后只跑一次 reconsider_completion_marks。'''
        if self._reconsider_idle_id is None:
            self._reconsider_idle_id = GLib.idle_add(self._reconsider_idle)

    def _reconsider_idle(self):
        self._reconsider_idle_id = None
        self._sync_env_name_at_cursor()
        self.reconsider_completion_marks()
        return False

    def _in_code_context(self):
        '''Whether autoclosing should stay out of the way (literal contexts).'''
        insert_iter = self.source_buffer.get_iter_at_mark(
            self.source_buffer.get_insert())
        line = self.document.get_line(insert_iter.get_line())
        if is_in_line_comment(line, insert_iter.get_line_offset()):
            return True
        return self.document.has_syntax_class(insert_iter, 'code-context')

    def _is_escaped_position(self, text_iter):
        '''Whether the position before text_iter is escaped by an odd backslash run.'''
        line = self.document.get_line(text_iter.get_line())
        return is_escaped_position(line[:text_iter.get_line_offset()])

    def _auto_tail_is_ours(self, offset):
        r'''Whether the ``\begin{}`` tail at ``offset`` was inserted by this editor.

        The body stop is zero-width, so the text alone cannot separate an
        auto-inserted tail (``\begin{fig}\n\t\n\end{fig}``) from a hand-typed
        empty environment that happens to look identical.  Every path that
        writes a tail goes through ``Document.insert_template_text``, which
        starts a ``SnippetSession`` over exactly that range — so a live session
        covering the ``}`` is the evidence the text is missing.  Requiring it
        here is what keeps ``_sync_env_name_at_cursor`` from renaming a
        ``\end{document}`` the user wrote by hand.

        The check asks the session whether it *covers* the offset, not merely
        whether one exists.  A session started by an insert elsewhere in the
        buffer says nothing about this tail; the cursor-leaves-the-range rule
        usually ends such a session first, but relying on that would tie tail
        ownership to an unrelated lifetime.
        '''
        return session_covers(self.document, offset)

    def _sync_env_name_at_cursor(self):
        '''Keep an auto-inserted ``\\end{}`` name in step with ``\\begin{}``.

        The name sync used to run only when the user typed the closing ``}``.
        The advertised flow is "type the name, press Tab", so Tab (or an arrow
        key, or clicking away) must leave a complete ``\\end{name}`` behind.
        Ownership comes from the live snippet session: the body stop is
        zero-width now, so no ``•`` glyph marks the tail any more. Once the
        session ends (the body is edited, the cursor leaves, or undo fires),
        syncing stops, so a later hand-written ``\\end{...}`` is never mistaken
        for the partner.

        Mirrored snippet sessions (``\\begin{•}``) already mirror ``\\end{}``
        and own their tab sequence, so they are left alone. Plain autoclose
        tails also get ``_ensure_environment_arguments`` for ``{}`` arguments.
        '''

        if not self.environment_autocomplete_enabled:
            return
        source_buffer = self.source_buffer
        if source_buffer.get_has_selection():
            return

        insert_iter = source_buffer.get_iter_at_mark(source_buffer.get_insert())
        line = self.document.get_line(insert_iter.get_line())
        line_offset = insert_iter.get_line_offset()
        match = find_cursor_in_begin_end(line, line_offset)
        if match is None or match[0] != 'begin':
            return
        backslash_offset = match[3]
        if is_in_line_comment(line, backslash_offset):
            return

        name_text = match[1] + match[2]
        name = normalize_environment_name(name_text)
        if not name:
            return

        line_start_offset = insert_iter.get_offset() - line_offset
        close_brace_offset = line_start_offset + backslash_offset + 7 + len(name_text)
        after_begin_offset = close_brace_offset + 1
        end_offset = source_buffer.get_end_iter().get_offset()
        if after_begin_offset > end_offset:
            return

        # match_environment_tail 只读尾巴开头几行；截断避免每次按键复制全文。
        read_end = min(end_offset, after_begin_offset + 4096)
        after_begin_iter = source_buffer.get_iter_at_offset(after_begin_offset)
        rest = source_buffer.get_text(
            after_begin_iter, source_buffer.get_iter_at_offset(read_end), False)
        # match_environment_tail 只认文本形态；零宽停靠点让手写的空环境与
        # 自动插入的尾巴长得一模一样。会话存活且区间覆盖这个 } 才是「这段是
        # 本程序写的」的证据，两者同时成立才同步名字。
        if (match_environment_tail(rest) is None
                or not self._auto_tail_is_ours(close_brace_offset)):
            return

        session = getattr(self.document, 'snippet_session', None)
        has_mirrors = getattr(session, 'has_mirrors', None)
        if has_mirrors is not None and has_mirrors():
            return

        # _update_env_end_name 会修改 buffer，传进去的迭代器随即失效，所以用
        # 偏移量交接。
        self._update_env_end_name(
            source_buffer.get_iter_at_offset(after_begin_offset), name)
        begin_start_offset = line_start_offset + backslash_offset
        self._ensure_list_item(
            begin_start_offset, after_begin_offset, name)
        self._ensure_environment_arguments(
            begin_start_offset, after_begin_offset, name)

    def _ensure_environment_arguments(self, begin_start_offset,
                                      after_begin_offset, environment_name):
        r'''补齐/收敛环境名后的空 ``{}`` 必填参数并同步会话停靠点。

        只在光标仍位于 ``\begin{...}`` 环境名内（``_sync_env_name_at_cursor``
        的进入条件）时调用：参数区在光标之后，外科式替换其中的空 ``{}`` 组
        不会移动光标，也不碰 ``\begin{name}`` 上的 completion marks。

        幂等边界与 ``required_arguments_update`` 一致：实参已填、含非 ``{}``
        组或未闭合时不改参数区；空 ``{}`` 数量与 ``_ENVIRONMENT_ARGUMENTS``
        对齐后，用 ``SnippetSession.sync_tabstops`` 原地对齐 参数 → 正文 →
        ``\end`` 之后的停靠序列。已在参数里的用户文字由会话 marks 追踪，
        不会被清空或重复包裹。
        '''
        source_buffer = self.source_buffer
        read_end = min(source_buffer.get_end_iter().get_offset(),
                       after_begin_offset + 4096)
        rest = source_buffer.get_text(
            source_buffer.get_iter_at_offset(after_begin_offset),
            source_buffer.get_iter_at_offset(read_end), False)
        tail_match = match_environment_tail(rest)
        if (tail_match is None or
                not self._auto_tail_is_ours(after_begin_offset - 1)):
            return
        plan = required_arguments_update(rest, environment_name)
        if plan is None:
            return
        current_len, new_args_text, inner_offsets = plan
        if current_len == 0 and not new_args_text:
            return

        if rest[:current_len] != new_args_text:
            cursor_offset = source_buffer.get_iter_at_mark(
                source_buffer.get_insert()).get_offset()
            with self.document.user_action_group():
                if current_len:
                    source_buffer.delete(
                        source_buffer.get_iter_at_offset(after_begin_offset),
                        source_buffer.get_iter_at_offset(
                            after_begin_offset + current_len))
                if new_args_text:
                    source_buffer.insert(
                        source_buffer.get_iter_at_offset(after_begin_offset),
                        new_args_text)
            if source_buffer.get_iter_at_mark(
                    source_buffer.get_insert()).get_offset() != cursor_offset:
                source_buffer.place_cursor(
                    source_buffer.get_iter_at_offset(cursor_offset))

        read_end_after = min(source_buffer.get_end_iter().get_offset(),
                             after_begin_offset + 4096)
        rest_after = source_buffer.get_text(
            source_buffer.get_iter_at_offset(after_begin_offset),
            source_buffer.get_iter_at_offset(read_end_after), False)
        tail_after = match_environment_tail(rest_after)
        if tail_after is None:
            return
        body_offset = after_begin_offset + tail_after.start(1)
        region_end = after_begin_offset + tail_after.end()
        region_text = source_buffer.get_text(
            source_buffer.get_iter_at_offset(begin_start_offset),
            source_buffer.get_iter_at_offset(region_end), False)
        args_region_offset = after_begin_offset - begin_start_offset
        occurrences = [
            PlaceholderOccurrence(
                number, args_region_offset + inner, args_region_offset + inner)
            for number, inner in enumerate(inner_offsets, start=1)
        ]
        body_relative = body_offset - begin_start_offset
        occurrences.append(PlaceholderOccurrence(
            len(inner_offsets) + 1, body_relative, body_relative))
        session = getattr(self.document, 'snippet_session', None)
        sync_tabstops = getattr(session, 'sync_tabstops', None)
        if sync_tabstops is not None:
            sync_tabstops(
                ParsedSnippet(region_text, tuple(occurrences)),
                begin_start_offset)

    def _ensure_list_item(self, begin_start_offset, after_begin_offset,
                          environment_name):
        r'''Give a list environment's body its ``\item`` once the name is known.

        ``\begin{itemize}`` cannot compile without an ``\item``.  The popup
        path inserts one (``environment_templates``), but ``\begin{`` autoclose
        only knows the body placeholder until the user types the name, so
        typing ``\begin{itemize}`` used to leave a bare ``•`` body while the
        popup handed out ``\item •`` — the same environment behaving
        differently depending on how it was created.

        The rewrite starts at ``\begin`` rather than at the closing brace: a
        ``SnippetSession`` only lives while the cursor stays inside its range,
        and here the cursor is still inside the name's braces.  Replacing just
        the tail would put the range after the cursor, the session would finish
        on the spot and Tab would fall back to the old blind ``•`` search.
        ``\begin{name}`` comes out byte-identical, so the cursor offset and the
        completion marks around the braces stay valid.

        Short-circuits as soon as the body already carries an ``\item``, which
        also keeps this idempotent across the idle calls of
        ``_sync_env_name_at_cursor``.
        '''
        if not list_environment_body_prefix(environment_name):
            return
        source_buffer = self.source_buffer
        end_iter = source_buffer.get_end_iter()
        # 只读尾巴开头几行；与 _sync_env_name_at_cursor 一样截断，避免每次
        # 按键都复制全文。
        read_end = min(end_iter.get_offset(), after_begin_offset + 4096)
        after_begin_iter = source_buffer.get_iter_at_offset(after_begin_offset)
        rest = source_buffer.get_text(
            after_begin_iter, source_buffer.get_iter_at_offset(read_end), False)
        tail_match = match_environment_tail(rest)
        if tail_match is None or '\\item' in rest[:tail_match.start(1)]:
            return

        cursor_offset = source_buffer.get_iter_at_mark(
            source_buffer.get_insert()).get_offset()
        # 选区就是替换范围：insert_template_text 按选区取 replace_from/to，
        # 顺带把新尾巴的 session 建起来（光标在 begin 名里，别抢走）。
        source_buffer.select_range(
            source_buffer.get_iter_at_offset(begin_start_offset),
            source_buffer.get_iter_at_offset(after_begin_offset + tail_match.end()))
        self.document.insert_template_text(
            '\\begin{' + environment_name + '}' +
            get_environment_completion_tail(environment_name),
            activate_session=False)
        source_buffer.place_cursor(source_buffer.get_iter_at_offset(cursor_offset))

    def bracket_selection(self, char):
        if not self.bracket_selection_enabled: return False
        if self._in_code_context(): return False

        # if backslash or opening brackets are typed, don't replace selected text
        # but put a backslash or brackets around it.

        bounds = self.source_buffer.get_selection_bounds()
        closing_char = {'[': ']', '{': '}', '(': ')', '$': '$', '\\': ''}[char]
        # 前一个位置被奇数个 '\' 转义时闭合侧一起转义，让新形成的 \{…\}、
        # \[…\]、\(…\)、\$…\$ 两侧同形（与 autoclose_brackets 同一约定）。
        # 只看紧邻的一个 '\' 会把 '\\\\{' 这类换行命令后的普通分组误写成
        # '\}'，必须按连续反斜杠奇偶判断。'_OPEN_TO_CLOSING' 的键正好是
        # 「转义后成为 LaTeX 定界符命令」的那几个；'\\' 不在其中——它的
        # closing 是空串，补偿只会追加一个游离反斜杠。
        if (self._is_escaped_position(bounds[0])
                and char in _OPEN_TO_CLOSING):
            closing_char = '\\' + closing_char
        offset_start = bounds[0].get_offset()
        text = char + self.document.get_selected_text() + closing_char

        with self.document.user_action_group():
            # user_action_group 的 finally 保证 end_user_action 总被调用：若
            # delete_selection 或 insert_at_cursor 抛异常（buffer 被外部修改等），
            # 不关闭的 user-action 会把后续所有编辑合并进这一步，破坏 undo 粒度。
            self.source_buffer.delete_selection(True, True)
            self.source_buffer.insert_at_cursor(text)
            start_iter = self.source_buffer.get_iter_at_offset(offset_start + 1)
            end_iter = self.source_buffer.get_iter_at_offset(offset_start + len(text) - len(closing_char))
            self.source_buffer.select_range(start_iter, end_iter)
        return True

    def autoclose_brackets(self, char):
        if not self.autoclose_enabled: return False
        if self._in_code_context(): return False

        closing_char = _OPEN_TO_CLOSING[char]
        insert_iter = self.source_buffer.get_iter_at_mark(
            self.source_buffer.get_insert())
        if self._is_escaped_position(insert_iter):
            closing_char = '\\' + closing_char

        with self.document.user_action_group():
            self.source_buffer.insert_at_cursor(char + closing_char)

        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        insert_iter.backward_chars(len(closing_char))
        self.source_buffer.place_cursor(insert_iter)

        self.add_completion_marks(insert_iter, len(closing_char), len(closing_char))

        return True

    def complete_environment_on_open(self):
        r'''输入 \begin{ 时自动补出配对的 \begin{} 与 \end{}（含内容占位符 •）。

        尾巴走 insert_template_text，正文 ``•`` 因此是一个真实 tabstop：
        名字填完后按 Tab 落到正文，正文填完再按 Tab 跳出 \end 之后。旧实现
        只把 ``•`` 当字符选中，正文之后没有停靠点，Tab 只能当缩进（#16）。
        这里不激活首个停靠点——光标要留在 {} 里继续输环境名。
        '''
        source_buffer = self.source_buffer
        # 多行尾巴按当前行缩进对齐、\begin 自动缩进的抑制与空格化 tab 都由
        # insert_template_text 一并处理（与补全路径共用同一条插入流程）。
        insert_offset = source_buffer.get_iter_at_mark(
            source_buffer.get_insert()).get_offset()
        self.document.insert_template_text('{}\n\t•\n\\end{}',
                                           activate_session=False)
        # 光标退回 \begin{} 的花括号内，便于继续输入环境名
        insert_iter = source_buffer.get_iter_at_offset(insert_offset + 1)
        source_buffer.place_cursor(insert_iter)
        self.add_completion_marks(insert_iter, 1, 1)
        self.reconsider_completion_marks()

    def add_completion_marks(self, insert_iter, len_before, len_after):
        # marks are added to the text buffer, to signal that a completion took place
        # these are remove whenever the cursor moves outside the bracketed area

        start_iter = insert_iter.copy()
        start_iter.backward_chars(len_before)
        start_mark = self.source_buffer.create_mark('brackets_autoclose_start_' + str(ServiceLocator.get_increment('brackets_autoclose_start')), start_iter, True)

        end_iter = insert_iter.copy()
        end_iter.forward_chars(len_after)
        end_mark = self.source_buffer.create_mark('brackets_autoclose_end_' + str(ServiceLocator.get_increment('brackets_autoclose_end')), end_iter, True)

        self.completion_marks.append([start_mark, end_mark])

    def reconsider_completion_marks(self):
        # remove completion marks when the cursor is outside the bracketed area.

        completion_marks = list()
        # insert 位置在整个循环中不变，提到循环外只取一次。原实现每个 mark
        # 各调一次 get_iter_at_mark(get_insert())，N 个 mark 做 N 次 mark 查找 +
        # iter 创建。completion_marks 通常只有 0-1 项，但取值开销本身可消除。
        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        insert_offset = insert_iter.get_offset()

        for marks in self.completion_marks:
            start_mark, end_mark = marks
            start_iter = self.source_buffer.get_iter_at_mark(start_mark)
            end_iter = self.source_buffer.get_iter_at_mark(end_mark)

            if (self.autoclose_enabled or self.environment_autocomplete_enabled) and start_iter.get_offset() < insert_offset and end_iter.get_offset() > insert_offset:
                completion_marks.append([start_mark, end_mark])
            else:
                self.source_buffer.delete_mark(start_mark)
                self.source_buffer.delete_mark(end_mark)

        self.completion_marks = completion_marks

    def handle_autoclosing_bracket_overwrite(self, char):
        # if there's a mark indicating that a completion took place, closing brackets
        # are just skipped over when they are typed and a similar bracket is already present
        # at the cursor.

        # 闭合侧有两种形态：autoclose_brackets 在前一个字符是 '\' 时把它写成 LaTeX
        # 命令形式（\}、\]、\)、\$，共 2 字符）。按闭合键要整串越过才能和 end_mark
        # （add_completion_marks 设在闭合串末尾）对齐——退格成对删除与 Tab 跳括号都认
        # 这两种形态，这里只比对单个字符会让 \{\textbf|\} 里的 } 插成 \{\textbf}\}。
        # char 为 '\\' 是另一套语义（复用已有反斜杠），见下面的分支。
        if char == '\\':
            if self.document.get_chars_at_cursor(1) != '\\': return False
            skip_chars = 2
        else:
            chars_at_cursor = self.document.get_chars_at_cursor(2)
            if chars_at_cursor.startswith('\\' + char):
                skip_chars = 2
            elif chars_at_cursor.startswith(char):
                skip_chars = 1
            else:
                return False

        # 直接遍历 self.completion_marks（通常 0-1 项）而非 insert_iter.get_marks()，
        # 后者会返回该位置上所有 mark（含 GTK 内置的 insert / selection_bound），
        # 在每次按键时徒增一次完整 mark 集合迭代开销。
        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        target_iter = insert_iter.copy()
        target_iter.forward_chars(skip_chars)
        target_offset = target_iter.get_offset()

        for start_mark, end_mark in self.completion_marks:
            end_iter = self.source_buffer.get_iter_at_mark(end_mark)
            if end_iter.get_offset() == target_offset:
                start_iter = self.source_buffer.get_iter_at_mark(start_mark)
                with self.document.user_action_group():
                    if char == '\\':
                        # '\\' 不是闭合括号而是 LaTeX 命令前缀。用户在已自动补全
                        # 的 '\}' 处再按 '\' 时，不重复插入反斜杠（否则变成 '\\}'
                        # 即换行命令），而是回退 1 字符把光标放在 '\' 与 '}' 之间
                        # （\|}），复用已有的反斜杠让用户接着输入命令名，例如
                        # '\textbf}'。对 ]/}) 则直接跳过到闭合括号之后。
                        target_iter.backward_chars(1)
                        self.source_buffer.place_cursor(target_iter)
                    else:
                        self.source_buffer.place_cursor(target_iter)
                        # 环境自动补：跳过右括号后落到第一个空 {} 参数或正文停靠点。
                        # 限定 skip_chars == 1：环境对的闭合侧永远是单个 }，下面那套
                        # 区间计算也按「end_mark 往回一格就是 }」前提；转义形态命中的
                        # 是 \{…\} 这种外层对，拿它的环境名会读错区间。
                        if (self.environment_autocomplete_enabled
                                and skip_chars == 1):
                            rest = self.source_buffer.get_text(target_iter, self.source_buffer.get_end_iter(), False)
                            tail_match = match_environment_tail(rest)
                            # 归属判据用 \begin{…} 的闭合花括号：end_iter 指向该
                            # '}' 之后一位，往回一格才是括号本身。会话区间覆盖它，
                            # 才说明这个自动尾巴是本程序写的（手写空环境同形，
                            # 但没有会话覆盖）。
                            if (tail_match is not None
                                    and self._auto_tail_is_ours(
                                        end_iter.get_offset() - 1)):
                                # 读取 \begin{} 环境名并同步到已插入的 \end{}。
                                # end_mark 在 '}' 之后，环境名区间须排除这个 '}'。
                                name_start = start_iter.copy()
                                name_start.forward_char()
                                name_end = end_iter.copy()
                                name_end.backward_char()
                                begin_name = self.source_buffer.get_text(name_start, name_end, False)
                                # 模板路径不会把 • 写进花括号（零宽停靠点），这里
                                # 只做防御性剥除：万一有人手打了 • 当环境名。
                                begin_name = begin_name.strip().strip('•')
                                # 先记下偏移量：_update_env_end_name 会修改 buffer，
                                # 跨修改复用 target_iter 会得到失效迭代器。
                                # 必填 {} 仍为空时落进第一个参数内部，让 Tab 依次走参数与正文。
                                existing_arguments = leading_arguments(rest)
                                if (existing_arguments.startswith('{') and
                                        not arguments_have_content(
                                            existing_arguments)):
                                    dot_offset = target_iter.get_offset() + 1
                                else:
                                    dot_offset = (target_iter.get_offset() +
                                                  tail_match.start(1))
                                self._update_env_end_name(target_iter, begin_name)
                                # 目标停靠点是零宽区间：把光标放过去，输入即写入。
                                self.source_buffer.place_cursor(
                                    self.source_buffer.get_iter_at_offset(dot_offset))
                                self.document.scroll_cursor_onscreen()
                                self.document.autocomplete.deactivate()
                self.reconsider_completion_marks()
                return True

        return False

    def handle_autoclosing_bracket_backspace(self):
        r'''退格成对删除由自动补全插入的空括号对。

        仅当光标恰好夹在「开括号 + 紧跟其后的闭合括号」之间、且这段配对是本
        编辑器自动补出（completion_marks 覆盖）时触发：手打的 ``( | )`` 没有
        mark，括号里已有内容时光标前不是开括号——两种情况都落回普通单字符退格。
        删除区间只含自动补出的两侧，光标左侧用户自己打的 ``\``（如 ``\{`` 的
        前导反斜杠、``\left(`` 的 ``\left``）不属于配对，保留。
        '''
        if not self.autoclose_enabled: return False

        source_buffer = self.source_buffer
        if source_buffer.get_has_selection(): return False

        insert_iter = source_buffer.get_iter_at_mark(source_buffer.get_insert())
        cursor_offset = insert_iter.get_offset()
        if cursor_offset == 0: return False

        opening = source_buffer.get_text(
            source_buffer.get_iter_at_offset(cursor_offset - 1), insert_iter, False)
        closing_char = _OPEN_TO_CLOSING.get(opening)
        if closing_char is None: return False

        # autoclose_brackets 在前一个字符是 '\' 时把闭合侧扩成 LaTeX 命令形式
        # （\) \] \} \$），共 2 字符；先试转义形态再试单字符形态。
        for closing in ('\\' + closing_char, closing_char):
            end_offset = cursor_offset + len(closing)
            after = source_buffer.get_text(
                insert_iter, source_buffer.get_iter_at_offset(end_offset), False)
            if after != closing:
                continue

            matched_pair = None
            for marks in self.completion_marks:
                start_mark, end_mark = marks
                if (source_buffer.get_iter_at_mark(end_mark).get_offset() == end_offset
                        and source_buffer.get_iter_at_mark(start_mark).get_offset() < cursor_offset):
                    matched_pair = marks
                    break
            if matched_pair is None:
                continue

            with self.document.user_action_group():
                source_buffer.delete(
                    source_buffer.get_iter_at_offset(cursor_offset - 1),
                    source_buffer.get_iter_at_offset(end_offset))
                source_buffer.place_cursor(
                    source_buffer.get_iter_at_offset(cursor_offset - 1))

            for mark in matched_pair:
                source_buffer.delete_mark(mark)
            self.completion_marks.remove(matched_pair)
            return True

        return False

    def _update_env_end_name(self, after_begin_iter, begin_name):
        r'''把已自动补的 \end{} 环境名同步为 begin 的环境名。'''
        source_buffer = self.source_buffer
        # GTK4 的 forward_search 返回 (match_start, match_end) 或 None（不是
        # GTK3 的 (success, start, end) 三元组）。
        found = after_begin_iter.forward_search('\\end{', Gtk.TextSearchFlags(0), None)
        if found is None:
            return
        name_start = found[0].copy()
        name_start.forward_chars(5)
        name_end = name_start.copy()
        while not name_end.get_char() == '}' and not name_end.is_end():
            name_end.forward_char()
        # 同名短路：_sync_env_name_at_cursor 会在 buffer changed 的 idle 中反复
        # 调用，不短路会每次删了重插并再次触发 changed。
        if source_buffer.get_text(name_start, name_end, False) == begin_name:
            return
        name_offset = name_start.get_offset()
        with self.document.user_action_group():
            source_buffer.delete(name_start, name_end)
            source_buffer.insert(source_buffer.get_iter_at_offset(name_offset), begin_name)


