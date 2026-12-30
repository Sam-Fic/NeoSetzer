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

'''Pure matching rules for expanding user snippets from the editor.'''

import unicodedata
from dataclasses import dataclass
from typing import Iterable

from setzer.snippets.user_snippets import UserSnippet


@dataclass(frozen=True)
class TriggerMatch:
    '''A snippet trigger that ends exactly at the cursor.'''

    snippet: UserSnippet
    start_index: int
    trigger: str


def _is_word_character(char: str) -> bool:
    '''字符是否参与拉丁单词构词，即触发词能否紧贴其右侧。

    只有拉丁字母和数字算词内字符。CJK、假名、谚文等非拉丁文字不参与拉丁
    单词构词：中文里直接敲 ``ta`` 是常态，不该被要求先补一个空格。
    '''
    if char.isascii():
        return char.isalnum()
    if char.isdigit():
        return True
    if not char.isalpha():
        return False
    return unicodedata.name(char, '').startswith('LATIN')


def _is_boundary(text: str, start_index: int) -> bool:
    if start_index == 0:
        return True
    previous = text[start_index - 1]
    # 触发词必须独立成词：贴在拉丁字母/数字/下划线/@/反斜杠后面都不算。
    # 这样 data 不会命中 ta，\ta 也不会被普通 ta 抢走；而“中文ta”仍会命中。
    return not (_is_word_character(previous) or previous in '_@\\')


def find_trigger_at_cursor(line_before_cursor: str,
                           snippets: Iterable[UserSnippet]) -> TriggerMatch | None:
    '''Find the longest snippet trigger ending the line before the cursor.

    Triggers match case-sensitively: LaTeX itself distinguishes ``\\pi`` from
    ``\\Pi``, so folding case here would silently expand the wrong one.
    '''
    if not isinstance(line_before_cursor, str):
        return None
    best_match = None
    for snippet in snippets:
        if not getattr(snippet, 'enabled', True):
            continue
        trigger = snippet.trigger
        if not trigger:
            continue
        if not line_before_cursor.endswith(trigger):
            continue
        start_index = len(line_before_cursor) - len(trigger)
        if start_index < 0 or not _is_boundary(line_before_cursor, start_index):
            continue
        if best_match is not None and len(trigger) <= len(best_match.trigger):
            continue
        best_match = TriggerMatch(
            snippet=snippet, start_index=start_index, trigger=trigger)
    return best_match


def should_expand_on_tab(*, enabled: bool, has_match: bool,
                         defer_to_completion: bool, has_selection: bool,
                         multicursor_active: bool, editable: bool,
                         ime_composing: bool = False,
                         in_literal_context: bool = False) -> bool:
    # 在 verbatim / lstlisting / minted 等字面环境里，``\tau`` 只是要显示的
    # 文本；展开成 LaTeX 模板会写坏代码块。显式快捷键不受这个限制——那是
    # 用户主动要求插入，不是 Tab 的隐式猜测。
    return bool(enabled and has_match and not defer_to_completion and
                not has_selection and not multicursor_active and
                editable and not ime_composing and not in_literal_context)


def should_expand_shortcut(*, has_selection: bool, multicursor_active: bool,
                           editable: bool, ime_composing: bool = False) -> bool:
    return bool(not has_selection and not multicursor_active and
                editable and not ime_composing)