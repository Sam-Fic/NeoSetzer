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

'''Parse snippet bodies with ``•``, ``$1``, ``${1:default}`` placeholders.'''

from dataclasses import dataclass

#: 片段正文里的「当前选区」占位符。选区文本在解析时按原文插入、不扫描语法：
#: 选区里的 `$1` / `${1:…}` / `•` / `\$` 不会被当成片段语法。
SELECTED_TEXT_TOKEN = '$SELECTED_TEXT'


@dataclass(frozen=True)
class PlaceholderOccurrence:
    '''One rendered placeholder range relative to the inserted text.'''

    number: int
    start: int
    end: int


@dataclass(frozen=True)
class ParsedSnippet:
    text: str
    occurrences: tuple[PlaceholderOccurrence, ...]


@dataclass
class _Placeholder:
    number: int | None
    default: str | None = None


class _MaskedBody:
    '''A scan view of a source string where raw ranges read as inert text.

    The selection is real document text: it must not act as snippet syntax
    (``$1``, ``${...}``, ``•``, ``\\``) nor break a surrounding ``${...}``
    brace count. Each raw range is masked with a run of a sentinel character
    that is not a syntax character and does not occur in the source, so the
    scanner walks straight over it; the rendered text restores the original
    characters afterwards. Masking does not change any offset, so placeholder
    ranges map back without adjustment.
    '''

    _SENTINELS = ('\x00', '\x01', '\x02', '\x1c', '\x1d', '\x1e', '\x1f')

    def __init__(self, text, raw_ranges):
        self.text = text
        self.raw_ranges = tuple(raw_ranges)
        self.sentinel = None
        if self.raw_ranges:
            for candidate in self._SENTINELS:
                if candidate not in text:
                    self.sentinel = candidate
                    break
            if self.sentinel is None:
                # Every control character is in the text; fall back to a
                # private-use character (still not snippet syntax).
                candidate = '\ue000'
                while candidate in text:
                    candidate = chr(ord(candidate) + 1)
                self.sentinel = candidate
        chars = list(text)
        if self.sentinel is not None:
            for start, end in self.raw_ranges:
                for index in range(start, end):
                    chars[index] = self.sentinel
        self.masked = ''.join(chars)

    def __len__(self):
        return len(self.masked)

    def __getitem__(self, key):
        return self.masked[key]

    def restore(self, piece):
        '''Put the original selection characters back into a masked piece.

        A piece sliced out of this view keeps the same offsets as the source,
        so raw ranges are restored positionally. A default copied out of
        ``${...}`` is a fresh string with no positional link; its mask runs
        are restored by matching the exact sentinel run.
        '''
        if self.sentinel is None or not piece:
            return piece
        if self.sentinel not in piece:
            return piece
        if len(piece) == len(self.masked):
            out = list(piece)
            for start, end in self.raw_ranges:
                for offset in range(start, end):
                    out[offset] = self.text[offset]
            return ''.join(out)
        out = piece
        for start, end in self.raw_ranges:
            segment = self.text[start:end]
            if segment:
                out = out.replace(self.sentinel * (end - start), segment)
        return out


def _read_braced(body: str, start: int) -> tuple[str, int] | None:
    '''Read a ``${...}`` body starting after ``${``; return content and end.'''
    depth = 1
    index = start
    while index < len(body):
        character = body[index]
        if character == '{':
            depth += 1
        elif character == '}':
            depth -= 1
            if depth == 0:
                return body[start:index], index + 1
        index += 1
    return None


def _find_math_closer(body: str, start: int) -> int | None:
    '''Find the ``$`` that closes an inline math span; ``start`` is its body.

    A span has to stay on one line and keep braces balanced, because that is
    what separates real math (``$1$``, ``$2x$``, ``$1{,}000$``) from tabstop
    bodies such as ``\\frac{$1}{$2}``, where the text between the two dollars
    (``1}{``) cannot be a formula. A ``$`` followed by a digit or ``{`` is
    itself the start of another ``$n`` / ``${n}`` tabstop and therefore never
    closes a span: ``$1$0`` is tabstop 1 plus the final cursor, not math
    ``$1$`` followed by a literal ``0``.
    '''
    depth = 0
    index = start
    while index < len(body):
        character = body[index]
        if character == '\\':
            index += 2
            continue
        if character == '\n':
            return None
        if character == '{':
            depth += 1
        elif character == '}':
            depth -= 1
            if depth < 0:
                return None
        elif character == '$':
            if depth:
                return None
            following = body[index + 1:index + 2]
            if following.isdigit() or following == '{':
                return None
            return index
        index += 1
    return None


def _math_dollar_positions(body: str) -> set[int]:
    '''Return the offsets of ``$`` that delimit math instead of tabstops.

    ``$1$`` / ``$2x$`` / ``$$1$$`` are ordinary LaTeX and must reach the buffer
    verbatim. Without this pre-scan the ``$1`` part is read as a tabstop and the
    digit disappears; ``\\$`` cannot be the escape because in LaTeX it means a
    literal dollar sign, not a math delimiter. Only a ``$`` directly followed
    by a digit is ambiguous, so those are the only candidates; a ``$``
    followed by ``{`` is always a ``${n}`` placeholder, and ``$x$`` never
    looked like one.
    '''
    positions = set()
    index = 0
    while index < len(body):
        if body[index] == '\\':
            index += 2
            continue
        if (body[index] == '$' and
                body[index + 1:index + 2].isdigit()):
            closing = _find_math_closer(body, index + 1)
            if closing is not None:
                positions.add(index)
                positions.add(closing)
                index = closing + 1
                continue
        index += 1
    return positions


def _placeholder_number(text):
    '''Return a tabstop index, or None for non-ASCII/overlong digits.

    ``str.isdigit()`` accepts characters such as superscript ² which ``int``
    rejects. Limit is comfortably above any meaningful tabstop count and
    avoids Python's integer-string conversion digit limit.
    '''
    if not text or len(text) > 9 or not all('0' <= char <= '9' for char in text):
        return None
    return int(text)


def _parse_dollar(body: str, index: int):
    next_index = index + 1
    if next_index >= len(body):
        return None
    if '0' <= body[next_index] <= '9':
        end = next_index
        while end < len(body) and '0' <= body[end] <= '9':
            end += 1
        number = _placeholder_number(body[next_index:end])
        if number is None:
            return None
        return _Placeholder(number), end
    if body[next_index] != '{':
        return None
    braced = _read_braced(body, next_index + 1)
    if braced is None:
        return None
    content, end = braced
    number_text, separator, default = content.partition(':')
    if not number_text.isascii() or not number_text.isdigit():
        if separator:
            return None
        number_text, pipe, choices = content.partition('|')
        if not (pipe and choices.endswith('|')
                and number_text.isascii() and number_text.isdigit()):
            return None
        default = choices[:-1].split(',')[0]
        separator = ':'
    number = _placeholder_number(number_text)
    if number is None:
        return None
    return _Placeholder(number, default if separator else None), end


def parse_snippet_body(body: str) -> ParsedSnippet:
    '''Render placeholders with their defaults and record their ranges.

    Supported syntax:
    - ``$1`` / ``${1}`` / ``${1:default}`` numbered tabstops;
    - ``${1|first,second|}`` choices use the first value;
    - ``$0`` final cursor;
    - ``•`` zero-width tabstop (source-file syntax, never reaches the buffer);
    - ``\\$`` stays literal, so LaTeX's escaped dollar is not parsed;
    - a matched ``$...$`` / ``$$...$$`` on one line is LaTeX math and stays
      verbatim (``$1$``, ``$2x$``); put a tabstop inside math with ``•`` or
      ``${n}`` instead of ``$n``.
    '''
    return _parse(body, parse_dollars=True)


def parse_template_body(text: str, transform_source=None) -> ParsedSnippet:
    r'''Parse a built-in insert template where only ``•`` is a placeholder.

    Built-in insert actions (Insert menu, shortcuts, symbol panel, table and
    matrix dialogs) insert literal LaTeX source, and the text can carry math
    dollars — ``$1$`` included. ``$`` is therefore plain text here, so a
    template can never swallow a formula into a numbered tabstop.

    ``•`` is a zero-width tabstop: it is source-file syntax, not document
    content. The rendered text carries no placeholder glyph at all, so a
    template that is saved or compiled before every stop is filled leaves valid
    LaTeX behind instead of a stray ``•``. Keeping the glyph out of the buffer
    is also what lets the editor stop guessing: nothing can ``forward_search``
    for a placeholder any more, so tabstop navigation is driven purely by the
    session's marks.

    ``transform_source`` lets the caller format the template text (tab-to-space
    conversion, indentation) before it is scanned.
    '''
    if transform_source is not None:
        text = transform_source(text)
    return _parse(text, parse_dollars=False)


def parse_snippet_body_with_selected_text(
        body: str, selected_text: str, transform_source=None) -> ParsedSnippet:
    '''Parse a snippet body with the selection substituted as raw text.

    The selection must NOT be fed back through the placeholder grammar: the
    user's own text may contain ``$1``, ``${1:...}``, ``•`` or ``\\$`` and a
    wrapper snippet such as ``\\textbf{$SELECTED_TEXT}`` would otherwise eat
    them. Each occurrence of the token is expanded to the selection and
    masked before scanning, so it reaches the rendered text verbatim, carries
    no placeholder occurrence, and cannot change the brace count or math
    pairing of the snippet around it. With no selection (or a non-string one)
    the token collapses to an empty string, so ``$SELECTED_TEXT`` is never
    written into the ``.tex`` file.

    ``transform_source`` is applied to the snippet's own source text only
    (tab-to-space conversion, indentation); the selection is already real
    buffer text and must not be rewritten.
    '''
    if not isinstance(body, str) or not body:
        return ParsedSnippet('', ())
    selection = selected_text if isinstance(selected_text, str) else ''
    pieces = body.split(SELECTED_TEXT_TOKEN)
    source = ''
    raw_ranges = []
    for index, piece in enumerate(pieces):
        if index:
            start = len(source)
            source += selection
            if selection:
                raw_ranges.append((start, start + len(selection)))
        if piece:
            source += (
                transform_source(piece) if transform_source is not None
                else piece)
    if not raw_ranges:
        return _parse(source, parse_dollars=True)
    view = _MaskedBody(source, raw_ranges)
    return _render_tokens(_scan_tokens(view, parse_dollars=True), view.restore)


def unclosed_placeholder_count(body: str) -> int:
    '''Count ``${`` openings that never reach a closing brace.

    The parser deliberately keeps malformed placeholders literal, so a typo
    silently inserts ``${1:foo`` into the document. The editor uses this
    count for a non-blocking warning; it never changes what gets inserted.
    '''
    if not isinstance(body, str) or '${' not in body:
        return 0
    count = 0
    index = 0
    while index < len(body):
        if body[index] == '\\':
            index += 2
            continue
        if body.startswith('${', index) and _read_braced(body, index + 2) is None:
            count += 1
        index += 1
    return count


def _scan_tokens(body, parse_dollars: bool) -> list:
    '''Scan snippet syntax in ``body``.

    ``body`` is a plain string for normal snippets, or a ``_MaskedBody`` view
    when a ``$SELECTED_TEXT`` selection must read as inert text.
    '''
    tokens = []
    text_parts = []
    math_dollars = _math_dollar_positions(body) if parse_dollars else frozenset()

    def flush_text():
        if text_parts:
            tokens.append(''.join(text_parts))
            text_parts.clear()

    index = 0
    while index < len(body):
        character = body[index]
        if (parse_dollars and character == '\\' and index + 1 < len(body)
                and body[index + 1] == '$'):
            text_parts.append('\\$')
            index += 2
            continue
        if character == '•':
            flush_text()
            # 零宽停靠点：``•`` 是片段源文件里的语法，不是要写进文档的字符。
            # 之前它把自己的字形当作默认值渲染（default='•'），于是占位符变成
            # 一个真实的 ``•`` 字形，必须靠 forward_search 找回、会跟着文件落盘、
            # 也让「这是不是自动插入的」只能靠文本形态猜。这里保留 None，
            # ``_parse`` 的 defaults 不收它，渲染出空串，occurrence 成为零宽区间。
            tokens.append(_Placeholder(None, None))
            index += 1
            continue
        if parse_dollars and character == '$' and index not in math_dollars:
            parsed = _parse_dollar(body, index)
            if parsed is not None:
                flush_text()
                placeholder, index = parsed
                tokens.append(placeholder)
                continue
        text_parts.append(character)
        index += 1
    flush_text()
    return tokens


def _render_tokens(tokens: list, restore=None) -> ParsedSnippet:
    '''Render scanned tokens into text plus placeholder ranges.

    ``restore`` is applied to every text piece and every default value (the
    masked view of a ``$SELECTED_TEXT`` snippet); plain snippets pass nothing.
    '''
    explicit_numbers = {
        token.number for token in tokens
        if isinstance(token, _Placeholder) and token.number and token.number > 0}
    next_number = max(explicit_numbers, default=0) + 1
    for token in tokens:
        if isinstance(token, _Placeholder) and token.number is None:
            token.number = next_number
            next_number += 1

    defaults = {}
    for token in tokens:
        if (isinstance(token, _Placeholder) and token.number and
                token.number > 0 and token.number not in defaults and
                token.default is not None):
            defaults[token.number] = token.default

    rendered = []
    occurrences = []
    length = 0
    for token in tokens:
        if isinstance(token, str):
            text = restore(token) if restore is not None else token
            rendered.append(text)
            length += len(text)
            continue
        if token.number == 0:
            occurrences.append(PlaceholderOccurrence(0, length, length))
            continue
        default = defaults.get(token.number, '')
        # 默认值里也可能出现 ``•``（``${1:•}``、``${1:\\frac{•}{•}}``）：它
        # 同样是片段源文件的语法，不是要写进文档的字符。``${...}`` 的内容不
        # 递归解析，所以这一步必须在这里做——否则「解析产物永不含 •」这条
        # 不变量会在片段路径上开一个口子，``•`` 又能以字形进 buffer。
        if '•' in default:
            default = default.replace('•', '')
        if restore is not None:
            default = restore(default)
        start = length
        rendered.append(default)
        length += len(default)
        occurrences.append(PlaceholderOccurrence(token.number, start, length))
    return ParsedSnippet(''.join(rendered), tuple(occurrences))


def _parse(body: str, parse_dollars: bool) -> ParsedSnippet:
    if not isinstance(body, str) or not body:
        return ParsedSnippet('', ())
    return _render_tokens(_scan_tokens(body, parse_dollars))
