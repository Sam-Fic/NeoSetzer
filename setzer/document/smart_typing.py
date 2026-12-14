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

r'''Small, conservative typing-time rules for LaTeX quotes and scripts.

The caller supplies the already-narrowed context (a couple of characters
around the cursor plus the syntax-context answer), so every rule here stays
pure and testable without gi.
'''

from __future__ import annotations

import re


OPENING_QUOTES = '``'
CLOSING_QUOTES = "''"

# 光标前是这些标点时，紧随的 " 属于一段引号的收尾（``Really?''、``word.''）。
# 右括号/右花括号/数学定界符同样常见（``\emph{word}''、``$x$''），空白与
# 左括号不在此列，它们后面的 " 开启一段引号。全角句读同样收尾，但全角冒号
# 常用于「说：“…”」的开引语境，不能列在这里。
_CLOSING_QUOTE_CONTEXT = '!?.,;:\'"}])$。！？；，、）》】」』…'

_SCRIPT_MARKERS = '_^'

# 自动加括号的组：``_``/``^`` + ``{`` + 纯字母数字直到光标。
_AUTO_SUBSCRIPT_GROUP_REGEX = re.compile(r'[_^]\{[A-Za-z0-9]*\Z')

# CJK 文字在 Unicode 里同样满足 isalnum()，但中文/日文词后紧跟引号通常是
# 开启而不是收尾（他说"你好"），方向要结合引号对是否已经打开来判断。
_CJK_RANGES = (
    (0x2E80, 0x2EFF),    # CJK radicals supplement
    (0x2F00, 0x2FDF),    # Kangxi radicals
    (0x3040, 0x309F),    # Hiragana
    (0x30A0, 0x30FF),    # Katakana
    (0x3100, 0x312F),    # Bopomofo
    (0x3400, 0x4DBF),    # CJK unified ideographs extension A
    (0x4E00, 0x9FFF),    # CJK unified ideographs
    (0xAC00, 0xD7AF),    # Hangul syllables
    (0xF900, 0xFAFF),    # CJK compatibility ideographs
    (0x20000, 0x2EBEF),  # CJK extensions B-F
    (0x2F800, 0x2FA1F),  # CJK compatibility ideographs supplement
)


def _has_odd_trailing_backslashes(text: str) -> bool:
    r'''True if ``text`` ends with an escaped character (odd backslash count).

    ``x\_1`` is a typeset underscore, ``\\\\_1`` (line break then subscript) is
    a real subscript — so parity, not mere presence, decides.
    '''

    backslashes = len(text) - len(text.rstrip('\\'))
    return bool(backslashes % 2)


def is_subscript_group_char(char: str) -> bool:
    r'''Whether a typed char continues a sub/superscript group.

    Only letters and digits do. Anything else (whitespace, ``+``, ``,``) ends
    the group, which is what lets ``x_i^2`` become ``x_{i}^{2}`` instead of
    nesting.
    '''

    return bool(char) and char.isalnum()


def is_escaped_position(text: str) -> bool:
    r'''True if the position after ``text`` is escaped by a backslash run.'''

    return _has_odd_trailing_backslashes(text)


def is_cjk_character(char: str) -> bool:
    r'''Whether ``char`` is a CJK letter/kana/Hangul ideograph or syllable.'''

    if not char:
        return False
    code_point = ord(char)
    return any(start <= code_point <= end
               for start, end in _CJK_RANGES)


def _has_unclosed_quote_pair(text: str) -> bool:
    r'''Whether ``text`` leaves an opening LaTeX quote pair unclosed.'''

    depth = 0
    index = 0
    length = len(text)
    while index < length:
        if text.startswith(OPENING_QUOTES, index):
            if not _has_odd_trailing_backslashes(text[:index]):
                depth += 1
            index += len(OPENING_QUOTES)
        elif text.startswith(CLOSING_QUOTES, index):
            if not _has_odd_trailing_backslashes(text[:index]) and depth:
                depth -= 1
            index += len(CLOSING_QUOTES)
        else:
            index += 1
    return bool(depth)


def get_smart_quote_insertion(previous_char: str,
                              previous_text: str = '') -> str:
    r'''Return the LaTeX quotation marks that replace a typed ``"``.

    ``previous_char`` is the single character before the cursor, or ``''`` at
    the document start. ``previous_text`` carries the look-behind (the
    paragraph before the cursor) so an immediately preceding opening quote
    closes into an empty pair, and so CJK text can decide direction from
    whether it is already inside a quote pair: 他说"你好" opens after 说 and
    closes after 好.
    '''

    if previous_text.endswith(OPENING_QUOTES):
        return CLOSING_QUOTES
    if previous_char and previous_char in _CLOSING_QUOTE_CONTEXT:
        return CLOSING_QUOTES
    if previous_char and previous_char.isalnum():
        if (is_cjk_character(previous_char)
                and not _has_unclosed_quote_pair(previous_text)):
            return OPENING_QUOTES
        return CLOSING_QUOTES
    return OPENING_QUOTES


def should_open_subscript(chars_before_cursor: str, typed_char: str,
                          in_math: bool) -> bool:
    r'''Whether ``typed_char`` should be wrapped into an auto-braced script.

    The rule fires on the first character *after* the marker rather than on the
    marker itself, so typing ``x_{`` still reaches the regular bracket
    auto-close and leaves no stray braces behind.
    '''

    if not in_math or not chars_before_cursor:
        return False
    if not is_subscript_group_char(typed_char):
        return False
    if chars_before_cursor[-1] not in _SCRIPT_MARKERS:
        return False
    return not _has_odd_trailing_backslashes(chars_before_cursor[:-1])


def is_auto_subscript_group(chars_before_cursor: str) -> bool:
    r'''Whether the cursor sits at the end of an auto-braced script group.

    Used to re-validate the remembered mark on every keystroke: if the text no
    longer reads ``…_{letters`` up to the cursor, the group is gone (edited
    away, or the closing brace deleted) and the pending state is dropped.
    '''

    match = _AUTO_SUBSCRIPT_GROUP_REGEX.search(chars_before_cursor)
    if not match:
        return False
    return not _has_odd_trailing_backslashes(chars_before_cursor[:match.start()])
