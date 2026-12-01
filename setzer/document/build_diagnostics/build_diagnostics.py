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

from gi.repository import Gdk

from setzer.helpers.observable import Observable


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
        for line in error_messages:
            warning_messages.pop(line, None)

        self.error_lines = set(error_messages.keys())
        self.warning_lines = set(warning_messages.keys())
        self.error_messages = error_messages
        self.warning_messages = warning_messages
        self._apply_tags()
        self.document.add_change_code('build_diagnostics_changed')

    def _apply_tags(self):
        buf = self.source_buffer
        start = buf.get_start_iter()
        end = buf.get_end_iter()
        buf.remove_tag(self.error_tag, start, end)
        buf.remove_tag(self.warning_tag, start, end)
        for line_number in self.warning_lines:
            self._tag_line(buf, line_number, self.warning_tag)
        for line_number in self.error_lines:
            self._tag_line(buf, line_number, self.error_tag)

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
