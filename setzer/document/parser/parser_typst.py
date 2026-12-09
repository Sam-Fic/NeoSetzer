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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''Typst 文档的轻量结构解析。

只服务三个消费者：侧栏大纲/折叠（symbols['blocks']）、标签与 TODO 页、
文件页（#include / #import）。不做语法树，按行扫描即可覆盖 Typst 的
标题标记（``=`` 前缀）与常见元数据；注释、块注释、代码围栏内的内容跳过。

解析策略：编辑防抖后全文重扫。Typst 文档通常只有几千行，全文扫描比维护
增量偏移简单且不会错位；last_edit 仍记录给代码折叠做旧区域的平移。
'''

import re

from gi.repository import GLib

from setzer.helpers.observable import Observable


# 行首标题：一个或多个 =，后接空白与标题文本。Typst 要求 = 与文本间有空格，
# 因此 ``==`` 比较运算不会被误判。
_HEADING_RE = re.compile(r'^(=+)[ \t]+(.*)$')
# 标题文本末尾的标签：= Title <label>
_TRAILING_LABEL_RE = re.compile(r'\s*<([A-Za-z0-9_][A-Za-z0-9_\-:.]*)>\s*$')
# 任意位置的标签。Typst 标签形如 <intro>，只用字母数字与 _ - : .
_LABEL_RE = re.compile(r'<([A-Za-z0-9_][A-Za-z0-9_\-:.]*)>')
# // TODO / FIXME / XXX（含 //! 文档注释前缀）。
_TODO_RE = re.compile(r'//!?\s*(TODO|FIXME|XXX)\b[:\s]*(.*)', re.IGNORECASE)
# #include "path" / #import "path": ...
_INCLUDE_RE = re.compile(r'#(?:include|import)\s*\(?\s*"([^"\n]+\.typ)"')
# 代码围栏：``` 或 ~~~ 开头（允许缩进）。
_FENCE_RE = re.compile(r'^\s*(`{3,}|~{3,})')

_DEBOUNCE_MS = 200


class ParserTypst(Observable):

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.text_length = 0
        self.number_of_lines = 0
        self.last_edit = None

        self.symbols = dict()
        self.symbols['bibitems'] = set()
        self.symbols['labels'] = set()
        self.symbols['labels_with_offset'] = list()
        self.symbols['refs_with_offset'] = list()
        self.symbols['todos'] = set()
        self.symbols['todos_with_offset'] = list()
        # 沿用 LaTeX parser 的键名：data_provider/文件页把它们当作
        # (filename, offset) 的 include 列表消费。
        self.symbols['included_latex_files'] = list()
        self.symbols['included_project_files'] = list()
        self.symbols['bibliographies'] = set()
        self.symbols['packages'] = set()
        self.symbols['packages_detailed'] = dict()
        self.symbols['blocks'] = list()
        self.symbols['math_regions'] = list()
        self.symbols['block_metadata'] = dict()

        self._parse_timer = None

        self.document.source_buffer.connect('insert-text', self.on_insert_text)
        self.document.source_buffer.connect('delete-range', self.on_text_deleted)

    def _cancel_pending_parse(self):
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
            self._parse_timer = None

    def shutdown(self):
        self._cancel_pending_parse()

    # ---- 编辑增量入口 ----------------------------------------------------

    def on_insert_text(self, buffer, location_iter, text, text_length):
        self.last_edit = ('insert', location_iter.get_offset(), text, text_length)
        self._schedule_parse()

    def on_text_deleted(self, buffer, start_iter, end_iter):
        self.last_edit = ('delete', start_iter.get_offset(), end_iter.get_offset())
        self._schedule_parse()

    def _schedule_parse(self):
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
        self._parse_timer = GLib.timeout_add(_DEBOUNCE_MS, self._flush_parse)

    def _flush_parse(self):
        self._parse_timer = None
        if getattr(self.document, '_is_shutdown', False):
            return False
        buffer = self.document.source_buffer
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        self._parse_text(text)
        self.add_change_code('finished_parsing')
        return False

    # ---- 全量解析 --------------------------------------------------------

    def initial_parse(self, text):
        # set_text 可能已经触发 insert-text 并安排了防抖解析。打开路径随后
        # 显式执行首次全量解析，必须取消旧任务，否则 200ms 后会把同一文件
        # 再扫一遍并重复通知大纲、折叠和 sticky scroll。
        self._cancel_pending_parse()
        self.last_edit = None
        self._parse_text(text)
        self.add_change_code('finished_parsing')

    def _parse_text(self, text):
        self.text_length = len(text)
        lines = text.splitlines(keepends=True)
        self.number_of_lines = max(len(lines), 1)

        blocks = []
        headings = []
        labels = []
        todos = []
        includes = []

        in_fence = False
        fence_marker = None
        in_block_comment = False
        offset = 0

        for line_number, raw_line in enumerate(lines):
            line = raw_line.rstrip('\r\n')
            line_start = offset
            offset += len(raw_line)

            # 代码围栏：围栏内不解析任何标记。
            fence_match = _FENCE_RE.match(line)
            if fence_match:
                marker = fence_match.group(1)[0] * 3
                if not in_fence:
                    in_fence = True
                    fence_marker = marker
                elif marker == fence_marker:
                    in_fence = False
                    fence_marker = None
                continue
            if in_fence:
                continue

            # 块注释：保留跨行状态；/* */ 之间的内容不解析。
            search_from = 0
            if in_block_comment:
                end = line.find('*/', search_from)
                if end == -1:
                    continue
                in_block_comment = False
                search_from = end + 2
            while True:
                start = line.find('/*', search_from)
                if start == -1:
                    break
                end = line.find('*/', start + 2)
                if end == -1:
                    in_block_comment = True
                    line = line[:start]
                    break
                line = line[:start] + ' ' * (end + 2 - start) + line[end + 2:]
                search_from = end + 2

            # 行注释：// 之后不解析标题/标签（TODO 单独处理）。
            code = line
            comment_start = self._line_comment_start(code)
            if comment_start is not None:
                code = code[:comment_start]

            heading_match = _HEADING_RE.match(code)
            if heading_match:
                level = min(len(heading_match.group(1)), 6)
                title = heading_match.group(2)
                label_match = _TRAILING_LABEL_RE.search(title)
                if label_match is not None:
                    title = title[:label_match.start()]
                headings.append({
                    'offset': line_start,
                    'line': line_number,
                    'level': level,
                    'title': title.strip(),
                })

            for label_match in _LABEL_RE.finditer(code):
                labels.append((label_match.group(1), line_start + label_match.start()))

            todo_match = _TODO_RE.search(line)
            if todo_match is not None:
                text_value = todo_match.group(0).strip()
                todos.append((text_value, line_start + todo_match.start()))

            for include_match in _INCLUDE_RE.finditer(code):
                includes.append((include_match.group(1), line_start + include_match.start()))

        # 标题 block：结束于下一个同级或更高级标题（父节包含子节），
        # 没有则到文末。这样折叠父节会连同子节一起收起。按文档顺序遇到
        # 新标题时，一次性结算所有在此结束的旧标题，避免为每个标题向后
        # 重复扫描（标题多时是 O(H²)），也避免反复从头统计换行。
        text_length = len(text)
        # 与原 text.count('\n', 0, offset) 的行号口径一致；只在相邻标题
        # 之间累计，避免每个标题都从头扫描全文。
        previous_heading_offset = 0
        newline_count = 0
        heading_newline_counts = []
        for heading in headings:
            heading_offset = heading['offset']
            newline_count += text.count(
                '\n', previous_heading_offset, heading_offset)
            heading_newline_counts.append(newline_count)
            previous_heading_offset = heading_offset

        end_offsets = [text_length] * len(headings)
        end_lines = [
            max(self.number_of_lines - 1, heading['line'])
            for heading in headings
        ]
        open_headings = []
        for index, heading in enumerate(headings):
            while (open_headings
                   and headings[open_headings[-1]]['level'] >= heading['level']):
                previous = open_headings.pop()
                end_offsets[previous] = heading['offset']
                end_lines[previous] = heading_newline_counts[index]
            open_headings.append(index)

        for heading, end_offset, end_line in zip(headings, end_offsets, end_lines):
            blocks.append([
                heading['offset'],
                end_offset if end_offset > heading['offset'] else None,
                heading['line'],
                end_line,
                'typst{}'.format(heading['level']),
                heading['title'],
            ])

        self.symbols['blocks'] = blocks
        self.symbols['labels_with_offset'] = labels
        self.symbols['labels'] = {name for name, _ in labels}
        self.symbols['todos_with_offset'] = todos
        self.symbols['todos'] = {value for value, _ in todos}
        self.symbols['included_latex_files'] = includes

    @staticmethod
    def _line_comment_start(line):
        '''返回行注释 // 的起始下标；字符串里的 // 不算。'''
        in_string = False
        escaped = False
        index = 0
        while index < len(line) - 1:
            char = line[index]
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = not in_string
            elif (not in_string and char == '/' and line[index + 1] == '/'
                  and (index == 0 or line[index - 1].isspace())):
                # 只认行首或空白后的 //。``https://`` 这类 URL 的 // 前是
                # 冒号，不能当注释截断，否则标题/标签会被漏解析。
                return index
            index += 1
        return None
