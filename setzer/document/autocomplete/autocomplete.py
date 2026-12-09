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
from gi.repository import Gtk, GLib

import re, os.path

import setzer.document.autocomplete.autocomplete_controller as autocomplete_controller
import setzer.document.autocomplete.autocomplete_widget as autocomplete_widget
from setzer.app.latex_db import LaTeXDB
from setzer.document.autocomplete.environment_templates import (
    begin_argument, environment_name_from_command,
    get_environment_completion_tail, match_environment_tail)
from setzer.app.service_locator import ServiceLocator
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore


# activate_if_possible 在每次单字符插入时调用（打字热路径），预编译避免
# re.search 每次查 re._cache 的字典开销。
_ACTIVATE_REGEX = re.compile(r'\\[a-zA-Z0-9@]+\Z')

# 手动补全（Ctrl+Space）允许从普通单词前缀取片段候选；自动补全仍只认
# 反斜杠命令，避免每个字母都弹窗。
_PLAIN_WORD_REGEX = re.compile(r'[A-Za-z][A-Za-z0-9]*\Z')

# \begin{...} 上下文：光标在 \begin{ 的花括号内时补全环境名而非 LaTeX 命令。
# 名字里允许 *，否则输入到 \begin{equation* 时上下文会提前失效。
_BEGIN_REGEX = re.compile(r'\\begin\{([a-zA-Z*]*)\Z')

# cite 类命令 + 方括号可选项 + 花括号的激活形态（上游 issue #312）：行尾为
# \autocite[34]{en 时 _ACTIVATE_REGEX 失配（行尾不是纯 \命令名），补全静默
# 不触发。白名单直接取 LaTeXDB.dynamic_commands['citations']（类级属性，
# import 时即就绪），保证不误伤 \textcolor[RGB]{、\includegraphics[width=]{
# 等同样带可选参数的普通命令；按长度降序排列使长命令名优先匹配。花括号内
# 允许零字符（输入 '{' 的瞬间即激活，正是 issue #312 的原始诉求），排除
# 空白/花括号/注释符等不可能出现在 bib key 中的字符——误命中也会因提案
# 过滤为空而自动失活（update_suggestions 的空 items 分支）。
_CITE_OPTARG_REGEX = re.compile(
    '(?:' + '|'.join(re.escape(c) for c in
                     sorted(LaTeXDB.dynamic_commands['citations'], key=len, reverse=True))
    + r')\[[^\]\n]*\]\{[^\s{}%\[\]\\]*\Z')

# math mode 回退检测：仅在 GtkSource 语法类不可用（无 language/旧绑定）时使用，
# 数光标前奇数个未转义 $。主路径见 Autocomplete._cursor_in_math_mode。
def _is_in_math_mode(text_before_cursor):
    count = 0
    i = 0
    while i < len(text_before_cursor):
        if text_before_cursor[i] == '$':
            if i == 0 or text_before_cursor[i - 1] != '\\':
                count += 1
        i += 1
    return count % 2 == 1

# 仅 preamble 可用、文档体（\begin{document} 之后）应隐藏的命令基础名（无前导 '\'，
# 与 LaTeXDB._PREAMBLE_ONLY 保持一致）。用于 update_suggestions 的上下文过滤
# （报告 #7）。注意：基础名已去 '\'，与 _cmd_base 返回值对齐，避免原实现因
# 集合带 '\' 而过滤恒为真（即从未真正隐藏）的缺陷。
_PREAMBLE_ONLY = {
    'documentclass', 'usepackage', 'requirepackage', 'newcommand',
    'renewcommand', 'providecommand', 'newenvironment', 'renewenvironment',
    'newtheorem', 'newlength', 'newcounter', 'setlength', 'newsavebox',
    'passoptionstopackages', 'declaremathoperator',
}


def _cmd_base(command):
    '''提取命令基础名（首个 \\word 片段，无前导 '\'），用于 preamble 过滤。'''
    i = 1 if command.startswith('\\') else 0
    n = len(command)
    start = i
    while i < n:
        c = command[i]
        if not ('a' <= c <= 'z' or 'A' <= c <= 'Z'):
            break
        i += 1
    base = command[start:i].lower()
    return base if base else command.lower()


class Autocomplete(object):

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer
        self.adjustment = self.document.view.scrolled_window.get_vadjustment()

        self.is_enabled = self.document.settings.get_value('preferences', 'enable_autocomplete')
        self.is_active = False
        self.current_word_offset = None
        self.current_word = None
        self.context = None
        self._manual_completion = False
        self.items = []
        self.last_tabbed_item = None
        self.first_item_index = None
        self.selected_item_index = None
        # LaTeXDB 解析错误标志：当 last_parse_error 非空且当前是 \ref/\cite
        # 动态查询时为 True。view 据此在补全列表底部显示"标签数据库不可用"
        # 提示行（UX 报告 #8）。items 为空时也保持激活，使提示行可见。
        self.db_error = False
        self.snippet_store = UserSnippetStore(ServiceLocator.get_config_folder())
        self.snippet_completion_mode = self._get_snippet_completion_mode()

        # suggestions 缓存键 + idle 去抖。
        # 1) 缓存：update_suggestions 在 is_active 时由 on_document_change +
        #    on_cursor_position_change 两路触发，单次按键跑两遍 LaTeXDB.get_items
        #    （会扫所有打开文档的 labels/bibitems）。若 current_word 与
        #    last_tabbed_item 都未变（如光标在同一补全词内左右移），结果必然相同，
        #    直接复用 items，跳过 LaTeXDB 遍历。
        # 2) 去抖：单次按键产生的 changed + cursor-position 两路合并为一次 idle
        #    调用，避免重复 update_suggestions + queue_draw。
        self._last_suggestions_key = None
        self._update_suggestions_idle_id = None

        self.controller = autocomplete_controller.AutocompleteController(self, document)
        # 解析并下发「手动触发补全」的可配置快捷键（默认 Ctrl+Space，报告 #6/B）。
        keyval, mods = self._parse_trigger_accel()
        self.controller.set_trigger(keyval, mods)
        self.widget = autocomplete_widget.AutocompleteWidget(self)

        self.document.connect('changed', self.on_document_change)
        self.source_buffer.connect('notify::cursor-position', self.on_cursor_position_change)
        self.adjustment.connect('changed', self.on_adjustment_change)
        self.adjustment.connect('value-changed', self.on_adjustment_value_change)
        # 保存回调引用以便 shutdown 时断开 settings 单例连接。
        self._settings_callback = self.on_settings_changed
        self.document.settings.connect('settings_changed', self._settings_callback)

    def shutdown(self):
        '''文档关闭时由 Document.shutdown 调用。断开 settings 单例信号连接、
        取消挂起的 idle 回调，防止 settings 持有引用导致文档无法 GC，以及
        idle 回调在文档已销毁后访问 source_buffer。'''
        try:
            self.document.settings.disconnect('settings_changed', self._settings_callback)
        except (TypeError, KeyError, AttributeError):
            pass
        if self._update_suggestions_idle_id is not None:
            GLib.source_remove(self._update_suggestions_idle_id)
            self._update_suggestions_idle_id = None
        if self.controller is not None:
            self.controller.shutdown()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        if item == 'enable_autocomplete':
            self.is_enabled = value
            if not self.is_enabled: self.deactivate()
        elif item == 'autocomplete_manual_trigger':
            # 用户改了手动触发键：重新解析并下发给 controller（报告 #6/B）。
            keyval, mods = self._parse_trigger_accel()
            self.controller.set_trigger(keyval, mods)
        elif item in ('autocomplete_previous', 'autocomplete_next',
                      'autocomplete_previous_page', 'autocomplete_next_page',
                      'autocomplete_accept', 'autocomplete_cancel'):
            # 用户改了补全弹窗导航键：刷新 controller 的键位缓存（报告 #6 遗留项）。
            self.controller.refresh_nav_keys()
        elif item == 'snippet_completion_mode':
            self.snippet_completion_mode = self._get_snippet_completion_mode()
            if self.is_active:
                self.update_suggestions()

    def _get_snippet_completion_mode(self):
        mode = self.document.settings.get_value(
            'preferences', 'snippet_completion_mode')
        return mode if mode in ('automatic', 'manual') else 'manual'

    def _parse_trigger_accel(self):
        '''把偏好中的 GTK 加速器字符串解析为 (keyval, mods)，无效则为 (0, 0)。'''
        accel = self.document.settings.get_value('preferences', 'autocomplete_manual_trigger')
        if not isinstance(accel, str):
            return 0, 0
        # GTK4 的 accelerator_parse 返回 (success, keyval, mods) 三元组，
        # 这里只取 (keyval, mods) 透传给调用方。
        _success, keyval, mods = Gtk.accelerator_parse(accel)
        return keyval, mods

    def on_document_change(self, document):
        if self.is_active:
            self.deactivate_if_necessary()
            if self.is_active:
                self._schedule_update_suggestions()
        elif getattr(self.document.parser, 'last_edit', None) is not None:
            # last_edit 为 None 表示程序化整篇载入（打开/会话恢复），非用户
            # 输入，不触发补全。
            if self.document.parser.last_edit[0] == 'insert':
                if len(self.document.parser.last_edit[2]) == 1:
                    self.activate_if_possible()
        # else: 多字符插入或删除操作，不触发补全

    def on_cursor_position_change(self, buffer, position):
        if self.is_active:
            self.deactivate_if_necessary()
            if self.is_active:
                self._schedule_update_suggestions()

    def _schedule_update_suggestions(self):
        '''单次按键触发的 changed + cursor-position 两路合并为一次 idle 调用。
        在 idle 中跑一次 update_suggestions 而非两次，节省一次 LaTeXDB 查询 +
        一次 queue_draw。同时 idle 让出主线程，使按键事件先返回 GTK 渲染。'''
        if self._update_suggestions_idle_id is None:
            self._update_suggestions_idle_id = GLib.idle_add(self._update_suggestions_idle)

    def _update_suggestions_idle(self):
        self._update_suggestions_idle_id = None
        if self.is_active:
            self.update_suggestions()
        return False

    def on_adjustment_change(self, adjustment):
        # 未激活时 widget 已隐藏，滚动无需更新位置/大小/内容。
        # 原实现无条件 queue_draw，每次滚动都重算字体度量并清空重建 row。
        if not self.is_active: return
        self.widget.queue_draw()

    def on_adjustment_value_change(self, adjustment):
        if not self.is_active: return
        self.widget.queue_draw()

    def activate_if_possible(self, manual=False):
        # No activation if autocomplete is disabled.
        if not self.is_enabled: return
        self._manual_completion = bool(manual)

        # Triggered on tab, if ac is inactive,
        # also when text is inserted, if it is a single character.

        # Tries to match a backslash followed by letters from the
        # last backslash before the cursor to the cursor.
        # Then updates items from that match. If there are not at
        # least 2 matching commands, the activation is reversed.
        # So it should not return with an activation if there is
        # nothing to complete.

        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        line_before_cursor = self.document.get_line(insert_iter.get_line())[:insert_iter.get_line_offset()]

        # \begin{...} 上下文优先：光标在 \begin{ 花括号内时补全环境名（报告 #7）。
        begin_match = _BEGIN_REGEX.search(line_before_cursor)
        if begin_match:
            self.context = 'begin'
            self.current_word_offset = insert_iter.get_offset() - len(line_before_cursor) + begin_match.start()
            self.is_active = True
            self.update_suggestions()
            self.widget.queue_draw()
            return

        # cite 命令带页码可选项：行尾 \autocite[34]{en 形态（上游 issue #312）。
        # 词起点定在命令的 '\'，current_word 含完整前缀；LaTeXDB 的提案以同
        # 一前缀开头（见 LaTeXDB._compile_dynamic_regexes），tab/submit 只追加
        # 缺失后缀，[34] 因此保留。
        cite_opt_match = _CITE_OPTARG_REGEX.search(line_before_cursor)
        if cite_opt_match:
            self.context = None
            self.current_word_offset = insert_iter.get_offset() - len(line_before_cursor) + cite_opt_match.start()
            self.is_active = True
            self.update_suggestions()
            self.widget.queue_draw()
            return

        self.context = None
        matching_result = _ACTIVATE_REGEX.search(line_before_cursor)
        if matching_result:
            self.current_word_offset = insert_iter.get_offset() - len(line_before_cursor) + matching_result.start()
            self.is_active = True
            self.update_suggestions()
        elif manual:
            plain_match = _PLAIN_WORD_REGEX.search(line_before_cursor)
            if plain_match is None:
                return
            self.current_word_offset = insert_iter.get_offset() - len(line_before_cursor) + plain_match.start()
            self.is_active = True
            self.update_suggestions()
        # math mode 内输入单个字母：以该字母为前缀补全 onlymath 命令（希腊字母等）。
        elif self._cursor_in_math_mode(insert_iter) and len(line_before_cursor) > 0 and line_before_cursor[-1].isalpha():
            self.context = 'math'
            self.current_word_offset = insert_iter.get_offset() - 1
            self.is_active = True
            self.update_suggestions()
        self.widget.queue_draw()

    def _cursor_in_math_mode(self, text_iter):
        '''判断 text_iter（通常为光标）是否位于数学区。

        主路径用 GtkSource 语法 context class 'math'：latex.lang 给
        $...$、$$...$$、\\(...\\)、\\[...\\]、equation 等环境都打了 math 类，
        并天然排除 \\$、注释与 verbatim。语法引擎不可用（buffer 无 language /
        旧绑定）时回退到旧的单行 $ 奇偶判断。
        '''
        buffer = self.source_buffer
        try:
            language = buffer.get_language()
        except AttributeError:
            language = None

        if language is not None:
            try:
                _, line_start = buffer.get_iter_at_line(text_iter.get_line())
                line_end = line_start.copy()
                if not line_end.ends_line():
                    line_end.forward_to_line_end()
                buffer.ensure_highlight(line_start, line_end)
                if buffer.iter_has_context_class(text_iter, 'math'):
                    return True
                if not text_iter.ends_line():
                    return False
                # 行末的 iter 没有字符可归属，class 恒为空；正敲数学区最后一个
                # 字符时光标就在这里，改问前一个字符（与 document_controller
                # 的 _has_syntax_class 同一套回退）。
                previous = text_iter.copy()
                if previous.get_offset() == 0:
                    return False
                previous.backward_char()
                return buffer.iter_has_context_class(previous, 'math')
            except (AttributeError, TypeError):
                pass

        line_before_cursor = self.document.get_line(text_iter.get_line())[:text_iter.get_line_offset()]
        return _is_in_math_mode(line_before_cursor)

    def deactivate_if_necessary(self):
        # Deactivates autocomplete if certain invariants don't hold
        # The cursor must be on the same line as the starting point
        # and it must come after it on that line.

        start_iter = self.source_buffer.get_iter_at_offset(self.current_word_offset)
        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        if start_iter.get_line() != insert_iter.get_line() or start_iter.get_offset() >= insert_iter.get_offset():
            self.deactivate()

    def deactivate(self):
        self.is_active = False

        self.current_word_offset = None
        self.current_word = None
        self.context = None
        self._manual_completion = False
        self.items = []
        self.last_tabbed_item = None
        self.first_item_index = None
        self.selected_item_index = None
        self.db_error = False
        # 清空缓存键与挂起的 idle 回调，避免 deactivate 后 idle 仍跑
        # update_suggestions（is_active=False 时虽会早退，但残留 id 会阻止
        # 下次激活期间新的 idle 调度，导致补全列表不刷新）。
        self._last_suggestions_key = None
        if self._update_suggestions_idle_id is not None:
            GLib.Source.remove(self._update_suggestions_idle_id)
            self._update_suggestions_idle_id = None
        self.widget.queue_draw()

    def update_suggestions(self):
        # Placeholders are not considered as such, so matching is literal.

        if not self.is_active: return

        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        line_before_cursor = self.document.get_line(insert_iter.get_line())[:insert_iter.get_line_offset()]
        line_offset = self.source_buffer.get_iter_at_line(insert_iter.get_line())[1].get_offset()

        self.current_word = line_before_cursor[self.current_word_offset - line_offset:]

        # 刷新 db_error 标志：LaTeXDB.last_parse_error 是外部状态，可能在
        # current_word 未变时改变（如构建完成后 idle 刷新触发 parse）。每次
        # update_suggestions 都重新求值，不依赖 items 缓存。
        # 仅对 \ref/\cite 动态查询设标志——静态命令补全（\section 等）来自
        # XML，不受 parse 错误影响，不需要提示。
        self.db_error = (LaTeXDB.last_parse_error is not None and
                         LaTeXDB.is_dynamic_query(self.current_word))

        show_snippets = (
            self.context != 'begin' and
            (self.snippet_completion_mode == 'automatic' or
             self._manual_completion) and
            (self.context != 'math' or self._manual_completion))
        snippet_revision = None
        if show_snippets:
            try:
                snippet_revision = self.snippet_store.revision
            except SnippetStoreError:
                # Keep completion usable and retry after a transient stat failure.
                snippet_revision = object()
        # LaTeXDB.data_revision 覆盖跨文档 label/bibitem 变化：查询词未变时
        # 也会在本次 update_suggestions 重算动态提案（刷新时机仍由按键/光标
        # 触发，不做主动推送）。
        cache_key = (self.current_word, self.last_tabbed_item, self.context,
                     snippet_revision, self._manual_completion,
                     self.snippet_completion_mode, self.db_error,
                     LaTeXDB.data_revision)
        if cache_key != self._last_suggestions_key:
            self._last_suggestions_key = cache_key
            if self.context == 'begin':
                self.items = LaTeXDB.get_environment_items(self.current_word)
            else:
                latex_items = LaTeXDB.get_items(
                    self.current_word, self.last_tabbed_item, onlymath=(self.context == 'math'))
                # User snippets share the normal command completion context.  They
                # intentionally precede static commands so a user-defined trigger
                # remains discoverable even when it overlaps a LaTeX command name.
                snippet_items = (self.snippet_store.proposals_for(self.current_word)
                                 if show_snippets else [])
                self.items = snippet_items + latex_items
            # 文档体（\begin{document} 之后）隐藏仅 preamble 命令（报告 #7）。
            if self.context != 'begin':
                preamble_end = self._get_preamble_end()
                if preamble_end is not None and insert_iter.get_offset() > preamble_end:
                    # 优先用 LaTeXDB 预计算的 _preamble_only 布尔；对未预计算的
                    # 动态项回退到基础名提取（保持报告 #7 行为不变）。用户片段
                    # 的触发词可能恰好与 preamble 命令同名（如 use），不能误隐藏。
                    self.items = [it for it in self.items
                                  if it.get('is_snippet', False) or
                                  (not it.get('_preamble_only', False)
                                   and _cmd_base(it.get('command', '')) not in _PREAMBLE_ONLY)]
            # items 集合可能已变，重置选中项到首项（与原行为一致）。
            if len(self.items) > 0:
                self.first_item_index = 0
                self.selected_item_index = 0
            elif self.db_error:
                # \ref/\cite 查询无结果且 LaTeXDB 解析失败：保持激活，
                # 让 view 显示"标签数据库不可用"提示行。设索引为 0 使
                # populate() 不因 None 检查提前返回（items 为空时不会
                # 渲染任何命令行，仅渲染错误提示行）。
                self.first_item_index = 0
                self.selected_item_index = 0
            else:
                self.deactivate()
                return
        self.widget.queue_draw()

    def _get_preamble_end(self):
        '''返回 preamble 区块结束偏移（\begin{document} 之前）；无则返回 None。

        对 symbols['blocks'] 对象做轻量缓存：blocks 仅在文档重解析时变化，
        避免每次按键重复遍历区块列表。'''
        parser = getattr(self.document, 'parser', None)
        if parser is None:
            return None
        symbols = getattr(parser, 'symbols', None)
        if not symbols:
            return None
        blocks = symbols.get('blocks')
        if not blocks:
            return None
        # 缓存：以 blocks 对象身份 + 首个 preamble 区块引用为键。
        cache = getattr(self, '_preamble_end_cache', None)
        if cache is not None and cache[0] is blocks and cache[1] == (blocks[0] if blocks else None):
            return cache[2]
        result = None
        for block in blocks:
            if len(block) >= 2 and block[-1] == 'preamble':
                result = block[1]
                break
        self._preamble_end_cache = (blocks, blocks[0] if blocks else None, result)
        return result

    def select_next(self):
        if len(self.items) == 0: return
        self.selected_item_index = (self.selected_item_index + 1) % len(self.items)
        self.update_first_item_index()
        self.widget.queue_draw()

    def select_previous(self):
        if len(self.items) == 0: return
        self.selected_item_index = (self.selected_item_index - 1) % len(self.items)
        self.update_first_item_index()
        self.widget.queue_draw()

    def update_first_item_index(self):
        if self.selected_item_index < self.first_item_index:
            self.first_item_index = self.selected_item_index
        elif self.selected_item_index >= self.first_item_index + 5:
            self.first_item_index = self.selected_item_index - 4

    def page_down(self):
        if len(self.items) == 0: return
        s_index = self.selected_item_index
        f_index = self.first_item_index
        page_size = min(len(self.items), 5)
        length = len(self.items)

        if s_index < length - page_size:
            self.selected_item_index += page_size
        else:
            self.selected_item_index = length - 1

        if f_index < length - 2 * page_size + 1:
            self.first_item_index += page_size
        elif f_index < length - page_size:
            self.first_item_index = length - page_size
        self.widget.queue_draw()

    def page_up(self):
        if len(self.items) == 0: return
        s_index = self.selected_item_index
        f_index = self.first_item_index
        page_size = min(len(self.items), 5)

        if s_index >= page_size:
            self.selected_item_index -= page_size
        else:
            self.selected_item_index = 0

        if f_index >= page_size:
            self.first_item_index -= page_size
        else:
            self.first_item_index = 0
        self.widget.queue_draw()

    def tab(self):
        # If the selected item matches the beginning of the end of the
        # current line in the buffer in full, just like on submit,
        # the cursor is moved to the end of the match.
        # Otherwise we only consider the longest common prefix of the
        # items that adds at least one character. For example if we
        # have items "abc" and "abd" and the cursor is after "a", we
        # consider "ab". If the cursor is after "b", we consider "abc".
        # Now we move the cursor if the prefix matches the buffer exactly
        # (including placeholders). Otherwise we add the prefix to the
        # buffer.

        if self.items == None or len(self.items) == 0: return
        if self.selected_item_index == None: return

        result = self.match_current_command_with_buffer()
        if result != None:
            end_name = self._selected_begin_environment_name()
            if end_name is None or not self._complete_begin_environment(end_name):
                start, end = result
                self.move_cursor_to_offset(end)
            self.deactivate()
        else:
            command = self.items[self.selected_item_index]['command']
            matching_prefix = command[:len(self.current_word) + 1]
            matching_items = [item for item in self.items if item['command'].startswith(matching_prefix)]
            lcp = os.path.commonprefix([item['command'] for item in matching_items])
            matching_result = re.match(re.escape(lcp), self.document.get_line_after_offset(self.current_word_offset))
            if matching_result:
                self.last_tabbed_item = self.items[self.selected_item_index]['command']
                self.move_cursor_to_offset(self.current_word_offset + len(lcp))
            else:
                self.last_tabbed_item = self.items[self.selected_item_index]['command']
                if (lcp == command and command.startswith('\\begin{') and
                        not self.items[self.selected_item_index].get('is_snippet')):
                    end_name = begin_argument(command)
                    if end_name is not None:
                        self._complete_begin_environment(end_name)
                    else:
                        self.replace_current_word_in_buffer(command, select_dot_and_scroll=True)
                    self.deactivate()
                else:
                    self.replace_current_word_in_buffer(lcp, select_dot_and_scroll=False)
                    if lcp == command:
                        self.deactivate()

    def submit(self):
        # If the selected item matches with the beginning of the end
        # of the current line in the buffer in full, move the cursor
        # to the end of the match.
        # Placeholder match any sequence of characters.
        # Otherwise we add the command to the buffer.

        if self.items == None or len(self.items) == 0: return
        if self.selected_item_index == None: return

        item = self.items[self.selected_item_index]
        # A complete snippet trigger is a request to expand, unlike a complete
        # static command where submit only moves over already-inserted text.
        if item.get('is_snippet'):
            self.replace_current_word_with_snippet(item['insert_text'])
            self.deactivate()
            return

        result = self.match_current_command_with_buffer()
        if result != None:
            end_name = self._selected_begin_environment_name()
            if end_name is None or not self._complete_begin_environment(end_name):
                start, end = result
                self.move_cursor_to_offset(end)
        else:
            command = item['command']
            if command.startswith('\\begin{'):
                end_name = begin_argument(command)
                if end_name is not None:
                    self._complete_begin_environment(end_name)
                else:
                    self.replace_current_word_in_buffer(command, select_dot_and_scroll=True)
            else:
                self.replace_current_word_in_buffer(command, select_dot_and_scroll=True)

        self.deactivate()

    def _selected_begin_environment_name(self):
        r'''返回当前选中项的环境名（command 形如 \begin{figure}），否则 None。

        用于 tab()/submit() 在「名字已输完、与缓冲区完全匹配」的提前返回
        分支里仍把环境名同步到已自动补的 \end{}（issue #5）。
        '''
        if not self.items or self.selected_item_index is None:
            return None
        if not 0 <= self.selected_item_index < len(self.items):
            return None
        item = self.items[self.selected_item_index]
        # 用户片段（触发词）不是环境项，不能按 \begin{} 改写缓冲区。
        if item.get('is_snippet'):
            return None
        return environment_name_from_command(item['command'])

    def _complete_begin_environment(self, end_name):
        r'''把当前 \begin{...} 补成 end_name，并同步配对的 \end{...}。

        - begin 的 '}' 之后是自动补/模板留下的尾巴（含占位符 •）：只改环境名，
          光标落到 body 占位符，绝不重复插入。
        - 用户手写的 \begin{...}：整体替换参数（光标在名字中间也成立）；紧邻
          的同名/空名 \end{...}（中间只有空白）同步其名字；否则补一份标准尾巴。
        '''
        if self.current_word_offset is None:
            return False
        if end_name == '•':
            # 通用 \begin{•} 模板命令（不是具体环境）：展开成空环境模板。
            command = '\\begin{•}' + get_environment_completion_tail('•')
            self.replace_current_word_in_buffer(command, select_dot_and_scroll=True)
            return True
        source_buffer = self.source_buffer
        begin_offset = self.current_word_offset

        line_after = self.document.get_line_after_offset(begin_offset)
        # 手动补全 / math mode 补全时用户只输入了普通单词（beg、\beg），缓冲区
        # 里没有 \begin{ 结构，无法在既有 begin 上改名或补尾巴；此时整体替换成
        # 完整的环境模板，否则下面 unclosed 匹配失败直接返回 False，表现为
        # 「选中环境后什么也没发生」（issue #16）。
        if re.match(r'\\begin\{', line_after) is None:
            return self._insert_environment_template(end_name)
        closed = re.match(r'\\begin\{[^{}\n]*\}', line_after)
        body_dot_offset = None
        has_end = False
        if closed is not None:
            existing_arg = closed.group(0)[7:-1]
            close_offset = begin_offset + closed.end()
            text_after_begin = source_buffer.get_text(
                source_buffer.get_iter_at_offset(close_offset),
                source_buffer.get_end_iter(), False)
            tail_match = match_environment_tail(text_after_begin)
            if tail_match is not None:
                has_end = True
                body_dot_offset = close_offset + tail_match.start(1)
            else:
                # 只认紧邻（中间仅空白）的 \end{...}，且名字必须与已输入的
                # begin 前缀相容：避免把后文无关的 \end{document} 改掉。
                typed_name = existing_arg.strip().strip('•')
                manual_end = re.match(
                    r'[ \t]*(?:\r?\n[ \t]*)*\\end\{([^{}\n]*)\}', text_after_begin)
                if manual_end is not None:
                    seen_name = manual_end.group(1).strip()
                    # 去掉模板残留的 • 后比较；兼容半截名字（t 对 table*）。
                    seen_core = seen_name.strip('•').casefold()
                    typed_core = typed_name.casefold()
                    has_end = (seen_core == '' or
                               (typed_core and
                                (seen_core.startswith(typed_core) or
                                 typed_core.startswith(seen_core))))
        else:
            # 参数还没闭合（没开环境自动补）：替换已输入的 begin 名字。
            unclosed = re.match(r'\\begin\{[A-Za-z0-9*]*', line_after)
            if unclosed is None:
                return False
            existing_arg = unclosed.group(0)[7:]
            close_offset = begin_offset + unclosed.end()

        rewrite_begin = existing_arg.strip() != end_name
        document = self.document
        # 片段已由 indent_text_with_whitespace_at_iter 缩进，别再让
        # document_viewgtk 的 \begin 自动缩进叠加一级。
        document._suppress_auto_indent = True
        try:
            source_buffer.begin_user_action()
            try:
                # 全程用偏移量定位：buffer 每次删除/插入都会使既有迭代器失效
                # （GTK 报 "Invalid text buffer iterator" 警告），不能跨修改复用。
                if rewrite_begin:
                    if close_offset > begin_offset:
                        source_buffer.delete(source_buffer.get_iter_at_offset(begin_offset),
                                             source_buffer.get_iter_at_offset(close_offset))
                    source_buffer.insert(source_buffer.get_iter_at_offset(begin_offset),
                                         '\\begin{' + end_name + '}')
                    after_offset = begin_offset + len('\\begin{' + end_name + '}')
                else:
                    after_offset = close_offset
                if has_end:
                    self._rename_end_after(after_offset, end_name)
                    if body_dot_offset is not None:
                        # begin 参数重写后长度变化，body 占位符随之平移。
                        body_dot_offset += after_offset - close_offset
                else:
                    tail = get_environment_completion_tail(end_name)
                    tail = self.document.replace_tabs_with_spaces_if_set(tail)
                    tail = self.document.indent_text_with_whitespace_at_iter(
                        tail, source_buffer.get_iter_at_offset(begin_offset))
                    source_buffer.insert(source_buffer.get_iter_at_offset(after_offset), tail)
                    body_dot_offset = after_offset + tail.index('•')
            finally:
                source_buffer.end_user_action()
        finally:
            document._suppress_auto_indent = False

        if body_dot_offset is not None and self._select_dot_at(body_dot_offset):
            return True
        self.move_cursor_to_offset(after_offset)
        return True

    def _insert_environment_template(self, end_name):
        r'''把普通单词前缀（如 beg）整体替换为完整环境模板。

        _complete_begin_environment 负责改写缓冲区里已有的 \begin{...} 结构；
        手动补全时这段结构并不存在，只能按完整模板（begin + 占位符 + end）
        整段替换，并复用 replace_current_word_in_buffer 的缩进与撤销分组。
        '''
        tail = get_environment_completion_tail(end_name)
        command = '\\begin{' + end_name + '}' + tail
        self.replace_current_word_in_buffer(command, select_dot_and_scroll=True)
        return True

    def _select_dot_at(self, offset):
        '''精确选中 offset 处的占位符 •；输入时即替换，不会留下字面量。'''
        source_buffer = self.source_buffer
        dot_iter = source_buffer.get_iter_at_offset(offset)
        if dot_iter.get_char() != '•':
            return False
        source_buffer.select_range(dot_iter, source_buffer.get_iter_at_offset(offset + 1))
        self.document.scroll_cursor_onscreen()
        return True

    def _rename_end_after(self, offset, end_name):
        r'''从 offset 向后找到第一条 \end{...} 并把其环境名改为 end_name。'''
        source_buffer = self.source_buffer
        # GTK4 的 forward_search 返回 (match_start, match_end) 或 None（不是
        # GTK3 的 (success, start, end) 三元组）。
        found = source_buffer.get_iter_at_offset(offset).forward_search(
            '\\end{', Gtk.TextSearchFlags(0), None)
        if found is None:
            return
        name_start = found[0].copy()
        name_start.forward_chars(5)
        name_end = name_start.copy()
        while not name_end.get_char() == '}' and not name_end.is_end():
            name_end.forward_char()
        if source_buffer.get_text(name_start, name_end, False) == end_name:
            return
        name_offset = name_start.get_offset()
        source_buffer.delete(name_start, name_end)
        source_buffer.insert(source_buffer.get_iter_at_offset(name_offset), end_name)

    def replace_current_word_with_snippet(self, text):
        '''Replace the active trigger with a user snippet body as one undo action.'''
        self.document.insert_snippet_text(text, start_offset=self.current_word_offset)

    def allows_snippet_tab_expansion(self):
        '''Whether an exact snippet trigger may win Tab over the popup.

        Math completion activates on every single letter, so a snippet such as
        ``ta`` must still be expandable there.  ``\\begin{``, cite arguments and
        normal command completion keep Tab for the popup.
        '''
        return (not self.is_active or
                (self.context == 'math' and not self._manual_completion))

    def match_current_command_with_buffer(self):
        command = self.items[self.selected_item_index]['command']
        regex = re.escape(command)
        # 提案里的 • 是参数占位符，已由花括号/方括号/尖括号包住（\section{•}、
        # \begin{figure}<•>、\Big(•\Big)）；替换成「不含括号的内容」即可匹配
        # 用户已输入的实参。旧实现再包一层 \{(...)\} 会要求 {{...}} 双层花括号，
        # 导致「缓冲区里已是完整命令」的接受路径永远匹配不到。
        regex = regex.replace('•', r'[^\{\}\(\)\[\]<>]*')
        matching_result = re.match(regex, self.document.get_line_after_offset(self.current_word_offset))
        if matching_result:
            return (self.current_word_offset, self.current_word_offset + matching_result.end())
        else:
            return None

    def move_cursor_to_offset(self, offset):
        new_cursor_iter = self.source_buffer.get_iter_at_offset(offset)
        self.source_buffer.place_cursor(new_cursor_iter)
        self.document.scroll_cursor_onscreen()

    def replace_current_word_in_buffer(self, text, select_dot_and_scroll):
        # 先记下偏移：下面的 delete 会让缓冲区同步发出 changed /
        # notify::cursor-position，on_cursor_position_change 可能因此判定
        # 「光标回到词起点」并调用 deactivate()，把 current_word_offset 置 None。
        # 之后再读 self.current_word_offset 会拿 None 调 get_iter_at_offset 崩溃
        #（见崩溃报告：Argument 2 does not allow None as a value）。
        word_offset = self.current_word_offset
        start_iter = self.source_buffer.get_iter_at_offset(word_offset)

        # 提案不一定是「已输入单词 + 后缀」的关系：手动补全时用户输入的是普通
        # 单词（al）而提案带反斜杠（\alpha），模糊兜底命中的提案（\sction →
        # \section{•}）更是逐字对不上。此时按后缀追加会得到 allpha / \sctionn
        # 这类残文（issue #16），必须整体替换已输入的单词。只有提案确实以已
        # 输入单词开头时才追加后缀，保留 \begin{...}、cite 等既有路径。
        typed_word = self.current_word or ''
        replace_typed_word = not text.startswith(typed_word)
        if not replace_typed_word:
            text = text[len(typed_word):]
        text = self.document.replace_tabs_with_spaces_if_set(text)
        text = self.document.indent_text_with_whitespace_at_iter(text, start_iter)

        # try/finally 确保 end_user_action 总被调用：若 insert_at_cursor 抛异常
        # （如 buffer 被外部修改或未来引入只读模式），不调用 end_user_action 会让
        # 后续所有编辑被合并进同一个 undo 单元，破坏撤销粒度。
        # 片段已自行缩进，抑制 document_viewgtk 的 \begin 自动缩进叠加。
        document = self.document
        document._suppress_auto_indent = True
        try:
            self.source_buffer.begin_user_action()
            try:
                if replace_typed_word and typed_word:
                    # 删除已输入的普通单词后插入完整命令。不能复用 start_iter：
                    # delete 会让既有迭代器失效，插入位置用事先记下的偏移重新取。
                    insert_iter = self.source_buffer.get_iter_at_mark(
                        self.source_buffer.get_insert())
                    self.source_buffer.delete(start_iter, insert_iter)
                    self.source_buffer.insert(
                        self.source_buffer.get_iter_at_offset(word_offset),
                        text)
                else:
                    self.source_buffer.insert_at_cursor(text)
            finally:
                self.source_buffer.end_user_action()
        finally:
            document._suppress_auto_indent = False

        if select_dot_and_scroll:
            self.document.select_first_dot_around_cursor(offset_before=len(text), offset_after=0)
            self.document.scroll_cursor_onscreen()


