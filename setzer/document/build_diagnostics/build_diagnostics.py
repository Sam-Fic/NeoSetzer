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

import re

from gi.repository import Gdk

from setzer.helpers.observable import Observable


# How LaTeX and the common packages name a missing key.
_MISSING_KEY_REGEXES = (
    # LaTeX, natbib and biblatex
    ('citation', re.compile(r"Citation [`'](.+?)' .*undefined")),
    # LaTeX, amsmath, hyperref and cleveref
    ('reference', re.compile(r"Reference [`'](.+?)' .*undefined")),
    # glossaries and glossaries-extra
    ('glossary', re.compile(r"Glossary entry [`'](.+?)' has not been defined")),
    # acronym
    ('glossary', re.compile(r'Acronym (\S+) is not defined')),
    # acro
    ('glossary', re.compile(r"requested acronym [`'](.+?)' on line")),
)

# The keys of \cite{a, b}, and of \hyperref[a]{text}.
_KEY_LIST_REGEX = re.compile(r'\{([^{}]*)\}|\\hyperref\s*\[([^\[\]]*)\]')

# Commands whose argument can have the same name as a missing key, but is
# something else. Custom commands are not listed, so they still match.
_CITE_COMMANDS = r'[a-z]*cite[a-z]*'
_REF_COMMANDS = r'[a-z]*ref(?:range)?'
_GLOSSARY_COMMANDS = r'gls[a-z]*|acr?[a-z]?|acr(?:short|long|full)(?:pl)?'


def _other_commands_regex(*commands):
    return re.compile(
        r'\\(?:label|begin|end|' + '|'.join(commands)
        + r')\*?\s*(?:\[[^\[\]]*\]\s*)*\Z', re.IGNORECASE)


_OTHER_COMMANDS = {
    'citation': _other_commands_regex(_REF_COMMANDS, _GLOSSARY_COMMANDS),
    'reference': _other_commands_regex(_CITE_COMMANDS, _GLOSSARY_COMMANDS),
    'glossary': _other_commands_regex(_CITE_COMMANDS, _REF_COMMANDS),
}

# LaTeX reports the line where a paragraph or argument ends, so the key can be
# some lines above the reported one.
_LOOKBACK_LINES = 20


def get_missing_key(message):
    '''Return the (kind, key) a message says is missing, or None.'''
    for kind, regex in _MISSING_KEY_REGEXES:
        match = regex.search(message)
        if match:
            return (kind, match.group(1))
    return None


def find_key(text, kind, key, line_start):
    '''Return the (start, end) of the uses of ``key`` in ``text``.

    Only keys given to a command count. ``line_start`` is where the reported
    line begins. Without a match there, the closest one above it is returned.
    '''
    spans = list()
    for group in _KEY_LIST_REGEX.finditer(text):
        index = group.lastindex
        if key not in group.group(index):
            continue
        if index == 2 and kind != 'reference':
            continue
        if index == 1 and _OTHER_COMMANDS[kind].search(text, 0, group.start()):
            continue
        position = group.start(index)
        for part in group.group(index).split(','):
            if part.strip() == key:
                start = position + part.index(key)
                spans.append((start, start + len(key), group.end()))
            position += len(part) + 1
    on_line = [span for span in spans if span[2] > line_start]
    return [(start, end) for start, end, _end in on_line or spans[-1:]]


class BuildDiagnostics(Observable):
    '''把编译日志 / LSP 诊断映射回编辑器高亮。

    - 来源有两个：构建日志（保存后编译）与 Tinymist 的 publishDiagnostics
      （输入即更新）。同一行两者都有时 LSP 优先（它更新更及时）；LSP 没有
      的编译诊断仍保留，避免保存后瞬间全空。
    - 文档内容被修改后行号即失效，自动清除全部标记，等待下一次编译/LSP
      推送重建。
    '''

    # 固定颜色，不跟随强调色。
    ERROR_COLOR = Gdk.RGBA(0.85, 0.13, 0.13, 1.0)
    WARNING_COLOR = Gdk.RGBA(0.90, 0.55, 0.10, 1.0)
    ERROR_BG = Gdk.RGBA(1.0, 0.55, 0.55, 0.22)
    WARNING_BG = Gdk.RGBA(1.0, 0.85, 0.40, 0.20)

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.source_buffer = document.source_buffer

        self.error_lines = set()
        self.warning_lines = set()
        # 行号(1-based) -> 该行的错误/警告描述列表，供 gutter 悬停提示使用。
        self.error_messages = dict()
        self.warning_messages = dict()

        self._compile_errors = dict()
        self._compile_warnings = dict()
        self._lsp_errors = dict()
        self._lsp_warnings = dict()

        self.error_tag = self.source_buffer.create_tag(
            'build_error',
            background_rgba=self.ERROR_BG,
            background_full_height=True)
        self.warning_tag = self.source_buffer.create_tag(
            'build_warning',
            background_rgba=self.WARNING_BG,
            background_full_height=True)

        self.source_buffer.connect('changed', self.on_buffer_changed)

    def set_diagnostics(self, error_map, warning_map):
        # error_map / warning_map: {line_number(1-based): [description, ...]}
        self._compile_errors = error_map
        self._compile_warnings = warning_map
        self._rebuild()

    def set_lsp_diagnostics(self, error_map, warning_map):
        '''LSP 推送的诊断；空 dict 表示"这一轮没有诊断"（覆盖编译结果）。'''
        self._lsp_errors = error_map
        self._lsp_warnings = warning_map
        self._rebuild()

    def clear(self):
        self._compile_errors = dict()
        self._compile_warnings = dict()
        self._lsp_errors = dict()
        self._lsp_warnings = dict()
        self._rebuild()

    def _rebuild(self):
        error_messages = dict()
        warning_messages = dict()
        for source in (self._compile_errors, self._lsp_errors):
            for line, messages in source.items():
                error_messages.setdefault(line, list()).extend(messages)
        for source in (self._compile_warnings, self._lsp_warnings):
            for line, messages in source.items():
                warning_messages.setdefault(line, list()).extend(messages)
        # 同一行同时报错与告警时只保留错误（与 gutter 的红色优先一致）。
        covered_warnings = dict()
        for line in error_messages:
            if line in warning_messages:
                covered_warnings[line] = warning_messages.pop(line)

        self.error_lines = set(error_messages.keys())
        self.warning_lines = set(warning_messages.keys())
        self.error_messages = error_messages
        self.warning_messages = warning_messages
        self._apply_tags(covered_warnings)
        self.document.add_change_code('build_diagnostics_changed')

    def _apply_tags(self, covered_warnings):
        buf = self.source_buffer
        start = buf.get_start_iter()
        end = buf.get_end_iter()
        buf.remove_tag(self.error_tag, start, end)
        buf.remove_tag(self.warning_tag, start, end)
        for line_number in self.warning_lines:
            if not self._tag_missing_keys(
                    buf, line_number, self.warning_messages[line_number],
                    self.warning_tag):
                self._tag_line(buf, line_number, self.warning_tag)
        for line_number in self.error_lines:
            if not self._tag_missing_keys(
                    buf, line_number, self.error_messages[line_number],
                    self.error_tag):
                self._tag_line(buf, line_number, self.error_tag)
            elif line_number in covered_warnings:
                # The error leaves the rest of the line free, so a key that is
                # only a warning can show as well.
                self._tag_missing_keys(
                    buf, line_number, covered_warnings[line_number],
                    self.warning_tag)

    def _tag_missing_keys(self, buf, line_number, messages, tag):
        '''Mark only the missing keys, if that is all the messages are about.

        Returns False when the whole line should be marked instead.
        '''
        ranges = list()
        for message in messages:
            missing = get_missing_key(message)
            found = missing and self._find_key_near_line(
                buf, line_number, *missing)
            if not found:
                return False
            ranges.extend(found)
        for start, end in ranges:
            buf.apply_tag(tag, start, end)
        return True

    def _find_key_near_line(self, buf, line_number, kind, key):
        line_index = line_number - 1
        if line_index < 0 or line_index >= buf.get_line_count():
            return None
        _found, line_start = buf.get_iter_at_line(line_index)
        _found, start = buf.get_iter_at_line(
            max(0, line_index - _LOOKBACK_LINES))
        end = line_start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        # get_slice() keeps a character for embedded widgets, so the offsets
        # match the buffer.
        offset = start.get_offset()
        spans = find_key(buf.get_slice(start, end, True), kind, key,
                         line_start.get_offset() - offset)
        return [(buf.get_iter_at_offset(offset + first),
                 buf.get_iter_at_offset(offset + last))
                for first, last in spans]

    def _tag_line(self, buf, line_number, tag):
        line_index = line_number - 1
        if line_index < 0 or line_index >= buf.get_line_count():
            return
        found, start = buf.get_iter_at_line(line_index)
        end = start.copy()
        end.forward_to_line_end()
        # 包含换行符，使整行背景（background_full_height）正确渲染到行尾。
        if not end.ends_line():
            end.forward_char()
        if start.equal(end):
            return
        buf.apply_tag(tag, start, end)

    def on_buffer_changed(self, buffer):
        if (self._compile_errors or self._compile_warnings
                or self._lsp_errors or self._lsp_warnings):
            self._compile_errors = dict()
            self._compile_warnings = dict()
            self._lsp_errors = dict()
            self._lsp_warnings = dict()
            self.error_lines = set()
            self.warning_lines = set()
            self.error_messages = dict()
            self.warning_messages = dict()
            buf = self.source_buffer
            buf.remove_tag(self.error_tag, buf.get_start_iter(), buf.get_end_iter())
            buf.remove_tag(self.warning_tag, buf.get_start_iter(), buf.get_end_iter())
            self.document.add_change_code('build_diagnostics_changed')
