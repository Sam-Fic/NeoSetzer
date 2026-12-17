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

'''Locate the ``\\begin{...}`` / ``\\end{...}`` region containing the cursor.

Replaces the original ``%•%`` sentinel-injection approach in
``update_matching_blocks.py``: instead of mutating the line text to insert
a marker character and running a regex on the modified string, we split
the line at the cursor offset and check structurally.

The sentinel approach was fragile: if the user's text contained the
literal ``%•%`` string (rare but possible in LaTeX comments), the regex
would falsely match and corrupt the matching-block feature. The
structural approach has no such collision risk because it never modifies
the line text.

This module is gi-free for unit testability.
'''

import re


# Matches ``\begin{`` or ``\end{`` (the opening, without yet requiring a
# closing brace). We find candidate openings with finditer, then validate
# the closing brace and cursor position structurally.
_BEGIN_END_OPEN_REGEX = re.compile(r'\\(begin|end)\{')

# Chars not allowed inside the brace content (per the original regex
# ``[^\{\[\(]``). ``{`` would start a nested group (LaTeX commands like
# ``\begin{a}{b}`` are not supported by this feature), ``[`` starts an
# optional arg, ``(`` starts a LaTeX argument. Their presence invalidates
# the match — the cursor is not considered to be inside a simple
# ``\begin{...}`` / ``\end{...}`` region if any of these appear between
# ``{`` and the closing ``}``.
_FORBIDDEN_IN_CONTENT = frozenset('{[(')

# Names accepted by the parser's block regex. Kept in lockstep with
# parser_latex._BLOCK_SYMBOLS_REGEX_PATTERN so pairing here sees the same
# environments the rest of the editor does.
_PAIR_REGEX = re.compile(r'\\(begin|end)\{((?:\w|•|\*)+)\}')


def find_cursor_in_begin_end(line, cursor_offset):
    '''Find the rightmost ``\\begin{...}`` or ``\\end{...}`` on the line
    such that the cursor is inside the braces and the content (excluding
    the closing brace) contains no ``{``, ``[``, or ``(``.

    Returns a tuple ``(begin_or_end, before_cursor, after_cursor, backslash_offset)``
    where:

    - ``begin_or_end`` is the string ``"begin"`` or ``"end"``
    - ``before_cursor`` is the content between ``{`` and the cursor
    - ``after_cursor`` is the content between the cursor and the closing ``}``
    - ``backslash_offset`` is the offset of the ``\\`` in ``line``

    Returns ``None`` if no such region exists.

    Replaces the original ``%•%`` sentinel-injection approach: instead of
    modifying the line text to insert a marker, we split the line at the
    cursor offset and check structurally. This avoids false matches when
    the user's text contains the sentinel string.

    ``cursor_offset`` is the offset of the cursor within ``line`` (i.e.
    ``Gtk.TextIter.get_line_offset()``). An offset of ``n`` means the cursor
    is between ``line[n-1]`` and ``line[n]``; ``before_cursor`` is
    ``line[content_start:cursor_offset]`` and ``after_cursor`` is
    ``line[cursor_offset:last_close]``.
    '''
    best = None
    for m in _BEGIN_END_OPEN_REGEX.finditer(line):
        content_start = m.end()  # offset right after `{`
        # If `{` is at or after the cursor, this and all later matches
        # are after the cursor and can't contain it. Stop.
        if content_start > cursor_offset:
            break
        # Find the maximal valid content extent: scan from content_start,
        # tracking the last `}` seen, stopping at the first forbidden char.
        # The closing `}` is the last `}` before the first forbidden char
        # (or end of line). This mirrors the original regex's greedy
        # `[^\{\[\(]*` (which allows `}` in content) followed by `\}`.
        last_close = None
        for i in range(content_start, len(line)):
            c = line[i]
            if c in _FORBIDDEN_IN_CONTENT:
                break
            if c == '}':
                last_close = i
        if last_close is None:
            continue  # unclosed brace on this line; no match here
        if cursor_offset > last_close:
            continue  # cursor is past the closing brace
        # Cursor is within [content_start, last_close]. Since `{` is
        # forbidden in content, regions can't overlap or nest, so at most
        # one match per line contains the cursor. Keep the rightmost
        # (finditer is left-to-right, so later overwrites earlier).
        before = line[content_start:cursor_offset]
        after = line[cursor_offset:last_close]
        best = (m.group(1), before, after, m.start())
    return best


def is_in_line_comment(text, offset):
    '''Whether ``offset`` sits after an unescaped ``%`` on its line.

    ``\%`` is a literal percent, so parity (not presence) decides. Backslash
    runs are reset by any other character, which keeps ``\\\\%`` (escaped
    backslash then comment) a comment.
    '''

    line_start = text.rfind('\n', 0, offset) + 1
    backslashes = 0
    for char in text[line_start:offset]:
        if char == '\\':
            backslashes += 1
        elif char == '%':
            if backslashes % 2 == 0:
                return True
            backslashes = 0
        else:
            backslashes = 0
    return False


def find_paired_block(text, cursor_offset, is_ignored=None):
    '''Locate the matching ``\\begin{...}`` / ``\\end{...}`` pair around the cursor.

    Returns ``(begin_name_start, begin_name_end, end_name_start,
    end_name_end)`` when the cursor is inside either name, else ``None``.
    Names are matched with the same per-name stack the parser uses, so
    nested same-name environments resolve to the innermost pair. Matches
    inside line comments are ignored, preventing edits to commented-out
    blocks from touching live text. ``is_ignored`` lets callers skip matches
    in other literal contexts (verbatim, lstlisting, ...) so text that only
    looks like an environment boundary cannot shift the pairing stack.
    '''

    stacks = dict()
    result = None
    for match in _PAIR_REGEX.finditer(text):
        if is_in_line_comment(text, match.start()):
            continue
        if is_ignored is not None and is_ignored(match.start()):
            continue

        name = match.group(2)
        name_start = match.start(2)
        name_end = match.end(2)
        if match.group(1) == 'begin':
            stacks.setdefault(name, list()).append((name_start, name_end))
            continue

        pending = stacks.get(name)
        if not pending:
            continue
        begin_name_start, begin_name_end = pending.pop()
        if (begin_name_start <= cursor_offset <= begin_name_end
                or name_start <= cursor_offset <= name_end):
            result = (begin_name_start, begin_name_end,
                      name_start, name_end)
    return result


def sync_character(unichar):
    '''Return the character to mirror for an environment-name key, or None.

    Environment names use the parser's ``\\w`` / ``*`` alphabet, so only
    letters, digits, underscores and asterisks are mirrored. Control keys
    (including Delete, which GTK maps to 0x7F rather than 0) never are.
    '''

    if unichar < 0x20 or unichar == 0x7F or unichar > 0x10FFFF:
        return None
    char = chr(unichar)
    if char.isalnum() or char in '_*':
        return char
    return None
