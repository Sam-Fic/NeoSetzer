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

import bisect

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk

from setzer.app.color_manager import ColorManager


# begin/end 高亮底色的 alpha。Adwaita 主题中 current-line 高亮 alpha
# 约 0.04-0.10(浅灰极淡),accent_color 全不透明(1.0)又太浓。0.20 在两
# 者之间——比行高亮明显可见,但远低于完全不透明,符合"比行高亮浓厚一点
# 点"的要求。若想再淡/再浓,改这个常量即可。
_BEGIN_END_HIGHLIGHT_ALPHA = 0.20


class BeginEndHighlight(object):
    r'''Highlight the \begin{...} / \end{...} pair next to the cursor.

    GtkSourceView only highlights real brackets (()[]{}). This feature adds
    the equivalent for LaTeX environments: when the cursor is on (or
    immediately after) a \begin{name} or \end{name}, both that command and
    its matching partner are highlighted with a background tag. Nesting is
    taken into account so the innermost matching pair wins.

    The parser stores each begin/end occurrence as a 3-tuple
    ``(regex_match, line_number, absolute_offset)`` in
    ``parser.block_symbol_matches['begin_or_end']``:
      - ``regex_match.group(1)`` is ``'begin'`` or ``'end'``
      - ``regex_match.group(2)`` is the environment name
      - ``regex_match.group(0)`` is the full ``\begin{name}`` / ``\end{name}``
      - ``absolute_offset`` is the buffer offset of the leading backslash.
    '''

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer

        self.is_enabled = self.document.settings.get_value('preferences', 'highlight_matching_begin_end')

        # One persistent tag reused across updates. High priority so the
        # background is drawn on top of syntax highlighting.
        self.tag = self.source_buffer.create_tag('begin_end_match')
        # get_ui_color 返回缓存对象的**引用**(非副本),改它会污染缓存影响
        # 其他 ~20 处调用者。先拷一份再改 alpha。
        accent = ColorManager.get_ui_color('highlight_begin_end_textview')
        color = Gdk.RGBA(red=accent.red, green=accent.green, blue=accent.blue,
                         alpha=_BEGIN_END_HIGHLIGHT_ALPHA)
        self.tag.props.background_full_height = True
        self.tag.props.background_rgba = color
        self.tag.set_priority(self.source_buffer.get_tag_table().get_size() - 1)

        self.last_tagged_ranges = []
        # 解析结果不变时，按 offset 排序的环境列表、行索引和配对结果都可复用。
        # 此前每次光标移动都 sorted() 全部环境并全量扫描，长文档中只是移动
        # 光标也会产生明显的 Python/C 边界开销。
        self._matches_source = None
        self._sorted_matches = []
        self._match_offsets = []
        self._partner_cache = None
        # buffer 编辑会让 GtkTextTag 随文本移动；即使解析坐标尚未刷新，也
        # 不能仅凭相同 range 跳过 remove/apply。
        self._tags_current = False

        self.source_buffer.connect('changed', self.on_buffer_changed)
        self.document.connect('cursor_position_changed', self.on_cursor_position_changed)
        self.document.parser.connect('finished_parsing', self.on_parser_finished)
        self.document.settings.connect('settings_changed', self.on_settings_changed)

        self.update()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item == 'highlight_matching_begin_end':
            self.is_enabled = value
            if not value:
                self.clear()
            else:
                self.update()

    def on_cursor_position_changed(self, document):
        self.update()

    def on_buffer_changed(self, buffer):
        self._tags_current = False

    def on_parser_finished(self, parser):
        self._matches_source = None
        self._partner_cache = None
        if self.is_enabled:
            self.update()

    def clear(self):
        if self.last_tagged_ranges:
            char_count = self.source_buffer.get_char_count()
            for start, end in self.last_tagged_ranges:
                start = max(0, min(start, char_count))
                end = max(0, min(end, char_count))
                if end > start:
                    self.source_buffer.remove_tag(self.tag,
                        self.source_buffer.get_iter_at_offset(start),
                        self.source_buffer.get_iter_at_offset(end))
            self.last_tagged_ranges = []
        self._tags_current = False

    @staticmethod
    def _span(item):
        '''Return (start_offset, end_offset, kind, name) for a begin/end tuple.'''
        regex_match, _line, offset = item
        start = offset
        end = offset + len(regex_match.group(0))
        return start, end, regex_match.group(1), regex_match.group(2)

    def _matches_sorted(self):
        matches = self.document.parser.block_symbol_matches['begin_or_end']
        if matches is self._matches_source:
            return self._sorted_matches

        ordered = sorted(matches, key=lambda item: item[2])
        self._matches_source = matches
        self._sorted_matches = ordered
        self._match_offsets = [item[2] for item in ordered]
        self._partner_cache = None
        return ordered

    def _match_at_cursor(self, matches, cursor_offset):
        # 只有起点不超过光标的最后几条命令可能覆盖光标（命令本身不跨行）。
        # 二分定位后向前检查，避免每次光标移动扫描整个文档。
        index = bisect.bisect_right(self._match_offsets, cursor_offset) - 1
        candidates = []
        while index >= 0:
            item = self._sorted_matches[index]
            start, end, _kind, _name = self._span(item)
            if end < cursor_offset:
                break
            if start <= cursor_offset <= end:
                candidates.append((item, start))
            index -= 1
        if not candidates:
            return None
        # 当偏移量正好落在两条命令交界处（前一条的 end == 后一条的
        # start）时，优先选择起点正好等于光标的那条，即「点击某条命令
        # 开头」会高亮该命令，而不是左边相邻命令。
        for item, start in candidates:
            if start == cursor_offset:
                return item
        return candidates[0][0]

    def _build_partner_cache(self, matches):
        '''一次性计算同环境名的嵌套配对。

        每种环境维护独立栈：同名 begin 入栈，同名 end 与最近的 begin 配对。
        这与原实现从目标向外按同名 depth 查找的规则一致，包括跨环境交错时
        只统计同名命令的行为。未闭合命令没有伙伴。
        '''
        partners = {}
        open_environments = {}
        for item in matches:
            span = self._span(item)
            kind, name = span[2], span[3]
            if kind == 'begin':
                open_environments.setdefault(name, []).append(item)
            elif kind == 'end':
                stack = open_environments.get(name)
                if stack:
                    begin_item = stack.pop()
                    partners[begin_item[2]] = item
                    partners[item[2]] = begin_item
        self._partner_cache = partners

    def _find_partner(self, matches, target):
        if self._partner_cache is None:
            self._build_partner_cache(matches)
        return self._partner_cache.get(target[2])

    def find_pair_at_offset(self, offset):
        '''Return ``(target_span, partner_span)`` for the \\begin/\\end pair
        under ``offset`` (each span is ``(start_offset, end_offset)``), or None.

        ``target_span`` is the command containing the offset; ``partner_span``
        is its matching counterpart. Shared by highlighting and Ctrl+Click
        navigation.'''
        matches = self._matches_sorted()
        target = self._match_at_cursor(matches, offset)
        if target is None:
            return None
        partner = self._find_partner(matches, target)
        if partner is None:
            return None
        return (self._span(target)[:2], self._span(partner)[:2])

    def update(self):
        if not self.is_enabled:
            self.clear()
            return

        insert = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        cursor_offset = insert.get_offset()

        matches = self._matches_sorted()
        target = self._match_at_cursor(matches, cursor_offset)
        partner = self._find_partner(matches, target) if target is not None else None
        pair = None
        if partner is not None:
            pair = (self._span(target)[:2], self._span(partner)[:2])

        if pair is None:
            self.clear()
            return

        # 光标从 begin 移到 end 时 target/partner 顺序会交换，但屏幕上仍是
        # 同一对高亮；按文档位置规范化，避免无意义的 remove/apply_tag。
        ranges = sorted((pair[0], pair[1]))
        if self._tags_current and ranges == self.last_tagged_ranges:
            return

        self.clear()
        for start, end in ranges:
            self.source_buffer.apply_tag(self.tag,
                self.source_buffer.get_iter_at_offset(start),
                self.source_buffer.get_iter_at_offset(end))
        self.last_tagged_ranges = ranges
        self._tags_current = True
