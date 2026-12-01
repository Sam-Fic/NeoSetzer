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

'''Typst CLI 短格式诊断解析（纯逻辑，无 gi 依赖）。

``typst compile --diagnostic-format short`` 的输出形如::

    main.typ:3:5: error: unknown variable: foo
    chapters/a.typ:10:0: warning: unused import (hint: remove it)

行号 1 基、列号 0 基。路径可能含冒号（Windows 盘符），所以从右侧匹配
``:line:col:``；没有位置的致命错误（``error: ...``）归到主文件。
'''

import os
import re


_LINE_RE = re.compile(
    r'^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+): '
    r'(?P<severity>error|warning): (?P<message>.*)$')
_LINE_NO_COL_RE = re.compile(
    r'^(?P<path>.+?):(?P<line>\d+): '
    r'(?P<severity>error|warning): (?P<message>.*)$')
_BARE_RE = re.compile(
    r'^(?P<severity>error|warning): (?P<message>.*)$')


def _normalise_path(path, cwd):
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(cwd, path))


def parse_short_diagnostics(output, main_filename):
    '''把 CLI 输出解析成构建日志结构。

    返回 ``(log_messages, error_count, warning_count)``，其中 log_messages 的
    形状与 LaTeX 构建器一致：``{filename: {'error': [(None, line, text)],
    'warning': [...], 'badbox': []}}``。line 为 1 基；-1 表示无行号（仅日志，
    不做 gutter 高亮）。
    '''
    cwd = os.path.dirname(os.path.abspath(main_filename)) if main_filename else os.getcwd()
    main_filename = os.path.abspath(main_filename) if main_filename else main_filename

    log_messages = dict()
    error_count = 0
    warning_count = 0

    def add(filename, kind, line, message):
        nonlocal error_count, warning_count
        filename = filename or main_filename
        entry = log_messages.setdefault(
            filename, {'error': list(), 'warning': list(), 'badbox': list()})
        if kind == 'error':
            error_count += 1
            entry['error'].append((None, line, message))
        else:
            warning_count += 1
            entry['warning'].append((None, line, message))

    for raw_line in output.splitlines():
        line = raw_line.rstrip('\r')
        match = _LINE_RE.match(line)
        if match is None:
            match = _LINE_NO_COL_RE.match(line)
        if match is not None:
            add(_normalise_path(match.group('path'), cwd),
                match.group('severity'),
                int(match.group('line')),
                match.group('message').strip())
            continue
        match = _BARE_RE.match(line)
        if match is not None:
            add(main_filename, match.group('severity'), -1,
                match.group('message').strip())

    return log_messages, error_count, warning_count
