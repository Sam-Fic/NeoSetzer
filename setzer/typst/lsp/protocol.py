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

'''LSP 的纯逻辑部分：分帧、URI、UTF-16 位置换算。

不导入 gi，便于单测。LSP 的 position.character 是 UTF-16 code unit，
GtkTextBuffer 的 line_offset 是 Unicode 码点；所有边界换算集中在这里，
避免各调用点各写一份。
'''

import json
import os
import urllib.parse


def encode_message(payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    return b'Content-Length: ' + str(len(body)).encode('ascii') + b'\r\n\r\n' + body


class MessageBuffer(object):
    '''增量拆 LSP 帧。半包/粘包都安全。'''

    def __init__(self):
        self._buffer = b''

    def feed(self, data):
        self._buffer += data
        messages = []
        while True:
            header_end = self._buffer.find(b'\r\n\r\n')
            if header_end == -1:
                break
            header = self._buffer[:header_end].decode('ascii', 'replace')
            length = None
            for line in header.split('\r\n'):
                if line.lower().startswith('content-length:'):
                    try:
                        length = int(line.split(':', 1)[1].strip())
                    except ValueError:
                        length = None
            if length is None:
                # 无法识别的头部：丢弃到下一个分隔符之后，避免死循环。
                self._buffer = self._buffer[header_end + 4:]
                continue
            body_start = header_end + 4
            body_end = body_start + length
            if len(self._buffer) < body_end:
                break
            body = self._buffer[body_start:body_end]
            self._buffer = self._buffer[body_end:]
            try:
                messages.append(json.loads(body.decode('utf-8', 'replace')))
            except ValueError:
                continue
        return messages


def path_to_uri(path):
    path = os.path.abspath(path)
    if os.name == 'nt':
        # Windows 盘符路径 file:///C:/...
        path = path.replace('\\', '/')
        return 'file:///' + urllib.parse.quote(path, safe='/:')
    return 'file://' + urllib.parse.quote(path, safe='/')


def uri_to_path(uri):
    parsed = urllib.parse.urlparse(uri)
    path = urllib.parse.unquote(parsed.path)
    if os.name == 'nt':
        if path.startswith('/') and len(path) > 2 and path[2] == ':':
            path = path[1:]
        path = path.replace('/', '\\')
    return path


def _line_texts(text):
    '''Split into lines matching ``offset_to_position``'s ``\\n`` semantics.

    ``str.splitlines`` does not return a trailing empty line for text ending
    in a newline, so LSP positions on that last empty line got clamped onto
    the previous line. Splitting explicitly on ``\\n`` keeps line starts and
    offsets consistent in both directions.
    '''
    lines = []
    start = 0
    while True:
        newline = text.find('\n', start)
        if newline == -1:
            lines.append(text[start:])
            return lines
        lines.append(text[start:newline + 1])
        start = newline + 1


def offset_to_position(text, offset):
    '''码点 offset → LSP (line, character UTF-16)。

    LSP character 不包含行尾终止符，因此 CRLF 中的 ``\\r`` 不计入行内
    character；位于 ``\\r`` 与 ``\\n`` 之间的 offset 也夹到行尾。
    '''
    offset = max(0, min(offset, len(text)))
    line = text.count('\n', 0, offset)
    line_start = text.rfind('\n', 0, offset) + 1
    newline = text.find('\n', line_start)
    line_end = len(text) if newline == -1 else newline
    if line_end > line_start and text[line_end - 1] == '\r':
        line_end -= 1
    offset = min(offset, line_end)
    return {'line': line, 'character': _utf16_len(text[line_start:offset])}


def position_to_offset(text, position):
    '''LSP (line, character UTF-16) → 码点 offset，越界时夹到行尾。'''
    line_number = max(0, int(position.get('line', 0)))
    character = max(0, int(position.get('character', 0)))
    lines = _line_texts(text)
    if not lines:
        return 0
    line_number = min(line_number, len(lines) - 1)
    line_start = sum(len(value) for value in lines[:line_number])
    line = lines[line_number]
    # LSP character positions exclude the line terminator. Clamp an
    # out-of-range character to the end of the line content, not after its
    # newline (which would silently move the position to the next line).
    line_end = len(line)
    if line_end and line[-1] == '\n':
        line_end -= 1
        if line_end and line[line_end - 1] == '\r':
            line_end -= 1
    for index in range(line_end):
        if character <= 0:
            return line_start + index
        character -= 2 if ord(line[index]) > 0xFFFF else 1
    return line_start + line_end


def range_to_offsets(text, range_value):
    start = position_to_offset(text, range_value.get('start', {}))
    end = position_to_offset(text, range_value.get('end', {}))
    if end < start:
        start, end = end, start
    return start, end


def _utf16_len(value):
    return sum(2 if ord(char) > 0xFFFF else 1 for char in value)


def utf16_length(value):
    '''字符串的 UTF-16 code unit 长度（LSP rangeLength 用）。'''
    return _utf16_len(value)
