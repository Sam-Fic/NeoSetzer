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

'''Pure-text helpers for BibTeX and LaTeX field editing.

This module is intentionally gi-free: it operates on plain strings and is
imported by the bibliography manager dialog, the LaTeX context menu and the
unit test suite without requiring a GTK display.

Three independent helpers are exposed:

* :func:`protect_cases` — wrap case-sensitive words in ``{...}`` so BibTeX
  does not silently lowercase them.  Idempotent on already-protected words.
* :func:`unicode_to_latex` — replace accented letters, Greek letters and
  common special characters with their ``\\command`` LaTeX equivalent.
* :func:`latex_to_unicode` — the inverse of :func:`unicode_to_latex`,
  unescaping ``\\command`` LaTeX sequences back to plain Unicode.
'''

from __future__ import annotations

import re


# --- Mapping tables ------------------------------------------------------
#
# All tables map a single source character to the LaTeX body that should
# replace it (e.g. ``"é"`` -> ``"\\'{e}"``).  The body always uses the
# braced form (``\\'{e}``) so multi-letter arguments are unambiguous.

def _a(letter: str) -> str:
    return "\\'" + "{" + letter + "}"


def _g(letter: str) -> str:
    return "\\`" + "{" + letter + "}"


def _h(letter: str) -> str:
    return "\\^" + "{" + letter + "}"


def _u(letter: str) -> str:
    return '\\"' + "{" + letter + "}"


def _t(letter: str) -> str:
    return "\\~" + "{" + letter + "}"


def _r(letter: str) -> str:
    return "\\r" + "{" + letter + "}"


def _e(letter: str) -> str:
    return "\\=" + "{" + letter + "}"


def _b(letter: str) -> str:
    return "\\u" + "{" + letter + "}"


def _k(letter: str) -> str:
    return "\\k" + "{" + letter + "}"


def _d(letter: str) -> str:
    return "\\." + "{" + letter + "}"


def _c(letter: str) -> str:
    return "\\c" + "{" + letter + "}"


def _lig(name: str) -> str:
    return "\\" + name + "{}"


# Latin accented letters -> LaTeX accent command.  Lower-case first so the
# sharp-s mapping (``ß`` -> ``\\ss{}``) does not shadow a hypothetical
# ``s`` -> ``\\ss`` that we never define.
LATIN_ACCENTS: tuple[tuple[str, str], ...] = (
    ("á", _a("a")), ("à", _g("a")), ("â", _h("a")), ("ä", _u("a")),
    ("ã", _t("a")), ("å", _r("a")), ("ā", _e("a")), ("ă", _b("a")),
    ("ą", _k("a")), ("æ", _lig("ae")), ("ç", _c("c")),
    ("é", _a("e")), ("è", _g("e")), ("ê", _h("e")), ("ë", _u("e")),
    ("ē", _e("e")), ("ė", _d("e")), ("ę", _k("e")),
    ("í", _a("i")), ("ì", _g("i")), ("î", _h("i")), ("ï", _u("i")),
    ("ī", _e("i")), ("į", _k("i")),
    ("ñ", _t("n")),
    ("ó", _a("o")), ("ò", _g("o")), ("ô", _h("o")), ("ö", _u("o")),
    ("õ", _t("o")), ("ø", _lig("o")), ("ō", _e("o")), ("œ", _lig("oe")),
    ("ú", _a("u")), ("ù", _g("u")), ("û", _h("u")), ("ü", _u("u")),
    ("ū", _e("u")),
    ("ý", _a("y")), ("ÿ", _u("y")),
    ("ß", _lig("ss")),
    ("Á", _a("A")), ("À", _g("A")), ("Â", _h("A")), ("Ä", _u("A")),
    ("Ã", _t("A")), ("Å", _r("A")), ("Ā", _e("A")), ("Ă", _b("A")),
    ("Æ", _lig("AE")),
    ("Ç", _c("C")),
    ("É", _a("E")), ("È", _g("E")), ("Ê", _h("E")), ("Ë", _u("E")),
    ("Ē", _e("E")), ("Ė", _d("E")), ("Ę", _k("E")),
    ("Í", _a("I")), ("Ì", _g("I")), ("Î", _h("I")), ("Ï", _u("I")),
    ("Ī", _e("I")),
    ("Ñ", _t("N")),
    ("Ó", _a("O")), ("Ò", _g("O")), ("Ô", _h("O")), ("Ö", _u("O")),
    ("Õ", _t("O")), ("Ø", _lig("O")), ("Ō", _e("O")), ("Œ", _lig("OE")),
    ("Ú", _a("U")), ("Ù", _g("U")), ("Û", _h("U")), ("Ü", _u("U")),
    ("Ū", _e("U")),
    ("Ý", _a("Y")),
)

# Greek alphabet -> LaTeX command.  Both lower-case and upper-case.
GREEK_LETTERS: tuple[tuple[str, str], ...] = (
    ("α", "\\alpha"), ("β", "\\beta"), ("γ", "\\gamma"), ("δ", "\\delta"),
    ("ε", "\\epsilon"), ("ζ", "\\zeta"), ("η", "\\eta"), ("θ", "\\theta"),
    ("ι", "\\iota"), ("κ", "\\kappa"), ("λ", "\\lambda"), ("μ", "\\mu"),
    ("ν", "\\nu"), ("ξ", "\\xi"), ("π", "\\pi"), ("ρ", "\\rho"),
    ("σ", "\\sigma"), ("τ", "\\tau"), ("υ", "\\upsilon"), ("φ", "\\phi"),
    ("χ", "\\chi"), ("ψ", "\\psi"), ("ω", "\\omega"),
    ("Γ", "\\Gamma"), ("Δ", "\\Delta"), ("Θ", "\\Theta"), ("Λ", "\\Lambda"),
    ("Ξ", "\\Xi"), ("Π", "\\Pi"), ("Σ", "\\Sigma"), ("Υ", "\\Upsilon"),
    ("Φ", "\\Phi"), ("Ψ", "\\Psi"), ("Ω", "\\Omega"),
)

# Common punctuation / special characters.  LaTeX treats several ASCII
# characters as syntax and they must be escaped even in regular prose.
SPECIAL_CHARS: tuple[tuple[str, str], ...] = (
    ("&", "\\&"), ("%", "\\%"), ("$", "\\$"), ("#", "\\#"),
    ("_", "\\_"), ("{", "\\{"), ("}", "\\}"),
    ("~", "\\textasciitilde{}"), ("^", "\\textasciicircum{}"),
    ("\\", "\\textbackslash{}"),
)

# Single mapping table used for the forward direction.  Special chars come
# first so a single ``\`` always escapes as ``\\textbackslash{}`` before
# the Greek letter pass ever sees it.
_UNICODE_TO_LATEX_TABLE: tuple[tuple[str, str], ...] = (
    *SPECIAL_CHARS, *LATIN_ACCENTS, *GREEK_LETTERS,
)

# Inverse table for :func:`latex_to_unicode`.  Keys are the LaTeX
# sequences we emit (with ``{...}`` arguments).  Accent commands are
# derived from ``LATIN_ACCENTS`` so the two directions can never drift.
_LATEX_TO_UNICODE_BASE: dict[str, str] = {
    "\\&": "&", "\\%": "%", "\\$": "$", "\\#": "#", "\\_": "_",
    "\\{": "{", "\\}": "}",
    "\\textasciitilde{}": "~", "\\textasciicircum{}": "^",
    "\\textbackslash{}": "\\",
    "\\ae{}": "æ", "\\AE{}": "Æ",
    "\\oe{}": "œ", "\\OE{}": "Œ",
    "\\o{}": "ø", "\\O{}": "Ø",
    "\\c{c}": "ç", "\\c{C}": "Ç",
    "\\ss{}": "ß",
}


# --- protect_cases --------------------------------------------------------

# A word is "case-sensitive" if it contains at least one Latin capital
# letter.  We also require the first character to be a letter so that
# mid-sentence capitals (e.g. "USA") are not matched inside a longer
# word like "because".
_PROTECT_WORD_PATTERN = re.compile(r'\b(?=[A-Za-z0-9]*[A-Z])[A-Za-z][A-Za-z0-9]*')


def protect_cases(text: str) -> str:
    '''Wrap each case-sensitive word in ``text`` with ``{...}``.

    A "case-sensitive" word is one that contains at least one capital
    letter and starts with a letter — for example ``NASA`` or ``LaTeX``.
    The transformation is idempotent: already-protected words
    (``{NASA}``) are not double-wrapped (``{{NASA}}``) and the braces
    that wrap a value are detected so the inner text is not re-bracketed.
    Punctuation and whitespace are passed through verbatim.
    '''
    if not text:
        return text
    return _walk_protect(text)


def _walk_protect(text: str) -> str:
    '''Walk ``text`` skipping brace-, quote- and verbatim-protected regions.

    The walker treats an entire ``{...}`` block — including the braces
    themselves — as already protected.  Its inner text is appended to
    the output verbatim, without re-scanning, so words like ``{NASA}``
    are not double-wrapped into ``{{NASA}}`` on a second pass.
    '''
    pieces: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote = False
    escaped = False
    index = 0
    length = len(text)
    pairs = _matching_braces(text)
    raw_spans = _raw_command_spans(text, pairs)
    raw_starts = {start: end for start, end in raw_spans}
    events = _command_letter_events(text, raw_spans)

    def flush():
        if buffer:
            pieces.append(_protect_in_plain("".join(buffer)))
            buffer.clear()

    while index < length:
        if index in raw_starts:
            flush()
            raw_end = raw_starts[index]
            pieces.append(text[index:raw_end])
            index = raw_end
            continue
        character = text[index]
        if depth or quote:
            pieces.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif quote:
                if character == '"':
                    quote = False
            elif character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
        elif character == "\\":
            end = _scan_command_name(
                text, index, _extras_at(events, index))
            if end is None:
                buffer.append(character)
                index += 1
                continue
            flush()
            pieces.append(text[index:end])
            index = end
            continue
        elif character == '"':
            flush()
            pieces.append('"')
            quote = True
        elif character == "{":
            flush()
            pieces.append("{")
            depth = 1
        else:
            buffer.append(character)
        index += 1
    flush()
    return "".join(pieces)


def _scan_command_name(text: str, index: int,
                       extra_letters: frozenset[str] = frozenset()) -> int | None:
    '''Return the end index of the LaTeX command token at ``index``.

    ``index`` points at a backslash.  The token is the backslash plus
    either a run of ASCII letters (``\\LaTeX``) or a single ASCII
    non-letter character (``\\\\``, ``\\&``, ``\\{``, ``\\'``).  Under
    ``\\makeatletter`` or ``\\ExplSyntaxOn`` the extra catcode-11
    characters in ``extra_letters`` (``@`` and/or ``_:``) also continue
    the command name.  Returns ``None`` when no command character follows
    (trailing backslash or a non-ASCII character, which must be handled
    as plain text).
    '''
    end = index + 1
    if end >= len(text):
        return None
    character = text[end]
    if not character.isascii():
        return None
    if character.isalpha() or character in extra_letters:
        while end < len(text):
            current = text[end]
            if ((current.isascii() and current.isalpha())
                    or current in extra_letters):
                end += 1
            else:
                break
        return end
    return end + 1


def _protect_in_plain(plain: str) -> str:
    if not plain:
        return plain
    return _PROTECT_WORD_PATTERN.sub(
        lambda match: "{" + match.group(0) + "}", plain,
    )


# --- Unicode <-> LaTeX ----------------------------------------------------

# Accent commands that LaTeX also accepts without braces (``\'e``).
# Other single-symbol commands (``\_``, ``\&``, ``\\`` ...) take no
# argument, so a following letter must stay ordinary text.
_UNBRACED_ARG_ACCENTS = frozenset("'`^\"~=.")

_MACRO_DEFINITION_COMMANDS = frozenset({
    'newcommand', 'renewcommand', 'providecommand', 'DeclareRobustCommand',
})
_DOCUMENT_MACRO_DEFINITION_COMMANDS = frozenset({
    'NewDocumentCommand', 'RenewDocumentCommand', 'ProvideDocumentCommand',
    'DeclareDocumentCommand',
})
_ENVIRONMENT_DEFINITION_COMMANDS = frozenset({
    'newenvironment', 'renewenvironment',
})
_DOCUMENT_ENVIRONMENT_DEFINITION_COMMANDS = frozenset({
    'NewDocumentEnvironment', 'RenewDocumentEnvironment',
    'ProvideDocumentEnvironment', 'DeclareDocumentEnvironment',
})
_DEF_MACRO_COMMANDS = frozenset({'def', 'gdef', 'edef', 'xdef'})

_VERBATIM_ENVIRONMENTS = frozenset({
    'verbatim', 'Verbatim', 'lstlisting', 'minted',
})
_MATH_ENVIRONMENTS = frozenset({
    'math', 'displaymath', 'equation', 'align', 'alignat',
    'gather', 'multline', 'eqnarray', 'flalign', 'split',
    'cases', 'dcases', 'rcases', 'matrix', 'pmatrix', 'bmatrix',
    'Bmatrix', 'vmatrix', 'Vmatrix', 'smallmatrix', 'array',
    'subarray',
})
_ALIGNMENT_ENVIRONMENTS = frozenset({
    'tabular', 'tabularx', 'tabulary', 'longtable',
    'supertabular', 'xtabular', 'tabu', 'longtabu',
    'NiceTabular', 'tblr',
})
_MATH_SYNTAX_CHARS = frozenset('_^&$~')
_ALIGNMENT_SYNTAX_CHARS = frozenset('&')


def _comment_end(text: str, index: int) -> int | None:
    '''Return the exclusive end of a recognizable comment at ``%``.

    A percent directly attached to preceding text (``50%``) is treated
    as literal content because this helper also transforms selections
    and short field values.  Full-line comments and whitespace-separated
    trailing comments are preserved.  A bare trailing ``%`` after code
    stays literal for the same reason.
    '''
    line_start = text.rfind('\n', 0, index) + 1
    prefix = text[line_start:index]
    at_line_start = not prefix.strip()
    separated = bool(index > line_start and text[index - 1].isspace())
    if not at_line_start and not separated:
        return None
    newline = text.find('\n', index)
    end = len(text) if newline == -1 else newline
    if not at_line_start and not text[index + 1:end].strip():
        return None
    return end


def _matching_braces(text: str) -> dict[int, int]:
    '''Map both ends of every balanced, unescaped brace pair to each other.'''
    pairs: dict[int, int] = {}
    stack: list[int] = []
    escaped = False
    in_comment = False
    for index, character in enumerate(text):
        if in_comment:
            if character == '\n':
                in_comment = False
            continue
        if escaped:
            escaped = False
            continue
        if character == '\\':
            escaped = True
        elif character == '%' and _comment_end(text, index) is not None:
            in_comment = True
        elif character == '{':
            stack.append(index)
        elif character == '}' and stack:
            opening = stack.pop()
            pairs[opening] = index
            pairs[index] = opening
    return pairs


def _skip_whitespace(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _skip_optional_argument(text: str, index: int, pairs: dict[int, int]) -> int:
    '''Skip a bracketed macro argument, ignoring brackets inside brace groups.'''
    if index >= len(text) or text[index] != '[':
        return index
    depth = 1
    index += 1
    while index < len(text):
        character = text[index]
        if character == '{' and index in pairs:
            index = pairs[index] + 1
            continue
        if character == '\\':
            end = _scan_command_name(text, index)
            index = index + 1 if end is None else end
            continue
        if character == '[':
            depth += 1
        elif character == ']':
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return index


def _parse_environment_name(text: str, start: int, pairs: dict[int, int]):
    '''Return ``(environment_name, index_after_braces)`` for ``\\begin``.'''
    index = _skip_whitespace(text, start)
    if index < len(text) and text[index] == '{' and index in pairs:
        closing = pairs[index]
        return text[index + 1:closing], closing + 1
    return None, start


def _normalized_environment_name(name: str | None) -> str | None:
    if not name:
        return None
    return name[:-1] if name.endswith('*') else name


def _raw_command_spans(text: str, pairs: dict[int, int]):
    '''Return spans that must be copied byte-for-byte.

    Covers comments, ``\\verb`` inlines, verbatim-like environments, and
    URL-like arguments whose contents are literal TeX rather than prose.
    '''
    spans: list[tuple[int, int]] = []
    index = 0
    length = len(text)
    while index < length:
        character = text[index]
        if character == '%':
            comment_end = _comment_end(text, index)
            if comment_end is not None:
                span_end = max(comment_end, index + 1)
                spans.append((index, span_end))
                index = span_end
                continue
        if character != '\\':
            index += 1
            continue
        end = _scan_command_name(text, index)
        if end is None:
            index += 1
            continue
        name = text[index + 1:end]

        if name == 'verb':
            position = end
            if position < length and text[position] == '*':
                position += 1
            if position < length:
                delimiter = text[position]
                if delimiter not in '\r\n' and not delimiter.isalnum():
                    closing = text.find(delimiter, position + 1)
                    newline = text.find('\n', position + 1)
                    if closing != -1 and (newline == -1 or closing < newline):
                        spans.append((index, closing + 1))
                        index = closing + 1
                        continue

        if name == 'begin':
            environment, after = _parse_environment_name(text, end, pairs)
            normalized = _normalized_environment_name(environment)
            if normalized in _VERBATIM_ENVIRONMENTS:
                closing_token = '\\end{' + environment + '}'
                closing = text.find(closing_token, after)
                if closing != -1:
                    raw_end = closing + len(closing_token)
                    spans.append((index, raw_end))
                    index = raw_end
                    continue

        if name in ('url', 'path', 'nolinkurl'):
            start = _skip_whitespace(text, end)
            if start < length and text[start] == '{' and start in pairs:
                span_end = pairs[start] + 1
                spans.append((start, span_end))
                index = span_end
                continue

        if name == 'href':
            start = _skip_whitespace(text, end)
            if start < length and text[start] == '[':
                start = _skip_whitespace(
                    text, _skip_optional_argument(text, start, pairs))
            if start < length and text[start] == '{' and start in pairs:
                span_end = pairs[start] + 1
                spans.append((start, span_end))
                index = span_end
                continue

        index = end
    return spans


def _command_letter_events(text: str, raw_spans=()):
    '''Track catcode-11 extras toggled by makeatletter / ExplSyntaxOn.

    Returns sorted ``(offset, extra_letters)`` events; offsets are the
    position right after the toggling command.
    '''
    events: list[tuple[int, frozenset[str]]] = [(0, frozenset())]
    current: frozenset[str] = frozenset()
    at_letter = False
    expl_syntax = False
    raw_starts = {start: end for start, end in raw_spans}
    index = 0
    length = len(text)
    while index < length:
        if index in raw_starts:
            index = raw_starts[index]
            continue
        character = text[index]
        if character == '%':
            newline = text.find('\n', index)
            index = length if newline == -1 else newline + 1
            continue
        if character != '\\':
            index += 1
            continue
        end = _scan_command_name(text, index, current)
        if end is None:
            index += 1
            continue
        name = text[index + 1:end]
        changed = True
        if name == 'makeatletter':
            at_letter = True
        elif name == 'makeatother':
            at_letter = False
        elif name == 'ExplSyntaxOn':
            expl_syntax = True
        elif name == 'ExplSyntaxOff':
            expl_syntax = False
        else:
            changed = False
        if changed:
            extras = []
            if at_letter or expl_syntax:
                extras.append('@')
            if expl_syntax:
                extras.extend(('_', ':'))
            new_state = frozenset(extras)
            if new_state != current:
                current = new_state
                events.append((end, current))
        index = end
    return events


def _extras_at(events, index: int) -> frozenset[str]:
    low, high = 0, len(events)
    while low < high:
        middle = (low + high) // 2
        if events[middle][0] <= index:
            low = middle + 1
        else:
            high = middle
    return events[low - 1][1] if low else frozenset()


def _literal_syntax_indices(text: str, pairs: dict[int, int], events,
                            raw_spans) -> set[int]:
    '''Find TeX syntax characters that must stay literal in existing code.

    Inside math mode ``_``, ``^``, ``&``, ``$`` and ``~`` are syntax, not
    prose characters; inside alignment environments ``&`` is a column
    separator.  Unicode letters are still converted by the caller.  A
    single environment stack handles nested environments without Python
    recursion.
    '''
    literal: set[int] = set()
    raw_starts = {start: end for start, end in raw_spans}
    length = len(text)
    environment_stack: list[tuple[str, str]] = []
    math_depth = 0
    alignment_depth = 0
    delimiter_math = False

    def find_dollar(start: int, double: bool):
        index = start
        while index < length:
            if index in raw_starts:
                index = raw_starts[index]
                continue
            character = text[index]
            if character == '\\':
                end = _scan_command_name(
                    text, index, _extras_at(events, index))
                index = index + 1 if end is None else end
                continue
            if character == '$':
                if double and not text.startswith('$$', index):
                    index += 1
                    continue
                return index
            index += 1
        return None

    index = 0
    while index < length:
        if index in raw_starts:
            index = raw_starts[index]
            continue
        character = text[index]
        if math_depth or delimiter_math:
            if character in _MATH_SYNTAX_CHARS:
                literal.add(index)
        if alignment_depth and character in _ALIGNMENT_SYNTAX_CHARS:
            literal.add(index)

        if character == '$':
            double = index + 1 < length and text[index + 1] == '$'
            closing = find_dollar(index + (2 if double else 1), double)
            if closing is not None:
                end = closing + (2 if double else 1)
                for position in range(index, end):
                    if text[position] in _MATH_SYNTAX_CHARS:
                        literal.add(position)
                index = end
                continue
            index += 2 if double else 1
            continue

        if character != '\\':
            index += 1
            continue
        extras = _extras_at(events, index)
        end = _scan_command_name(text, index, extras)
        if end is None:
            index += 1
            continue
        name = text[index + 1:end]
        if name in ('(', '['):
            delimiter_math = True
        elif name in (')', ']'):
            delimiter_math = False
        elif name == 'begin':
            environment, after = _parse_environment_name(text, end, pairs)
            normalized = _normalized_environment_name(environment)
            kind = None
            if normalized in _MATH_ENVIRONMENTS:
                kind = 'math'
            elif normalized in _ALIGNMENT_ENVIRONMENTS:
                kind = 'alignment'
            if kind is not None:
                environment_stack.append((environment, kind))
                if kind == 'math':
                    math_depth += 1
                else:
                    alignment_depth += 1
            index = after if after > end else end
            continue
        elif name == 'end':
            environment, after = _parse_environment_name(text, end, pairs)
            for position in range(len(environment_stack) - 1, -1, -1):
                if environment_stack[position][0] != environment:
                    continue
                for _name, kind in environment_stack[position:]:
                    if kind == 'math':
                        math_depth = max(0, math_depth - 1)
                    else:
                        alignment_depth = max(0, alignment_depth - 1)
                del environment_stack[position:]
                break
            index = after if after > end else end
            continue
        index = end
    return literal


def _newcommand_body_range(text: str, start: int, pairs: dict[int, int],
                           document_command: bool = False):
    '''Return the opening/closing offsets of a macro definition's body.'''
    index = _skip_whitespace(text, start)
    if index < len(text) and text[index] == '*':
        index = _skip_whitespace(text, index + 1)
    if index < len(text) and text[index] == '\\':
        index = _scan_command_name(text, index)
        if index is None:
            return None
        index = _skip_whitespace(text, index)
    elif index < len(text) and text[index] == '{' and index in pairs:
        index = _skip_whitespace(text, pairs[index] + 1)
    else:
        return None

    if document_command:
        # \NewDocumentCommand\foo{arg-spec}{body}: skip the argument spec.
        if index >= len(text) or text[index] != '{' or index not in pairs:
            return None
        index = _skip_whitespace(text, pairs[index] + 1)
    else:
        # \newcommand\foo[nargs][default]{body}.
        if index < len(text) and text[index] == '[':
            index = _skip_whitespace(
                text, _skip_optional_argument(text, index, pairs))
        if index < len(text) and text[index] == '[':
            index = _skip_whitespace(
                text, _skip_optional_argument(text, index, pairs))

    if index < len(text) and text[index] == '{' and index in pairs:
        return index, pairs[index]
    return None


def _environment_body_ranges(text: str, start: int, pairs: dict[int, int],
                             document_command: bool = False):
    '''Return the ``(open, close)`` ranges of environment begin/end bodies.'''
    index = _skip_whitespace(text, start)
    if index < len(text) and text[index] == '*':
        index = _skip_whitespace(text, index + 1)
    if index >= len(text) or text[index] != '{' or index not in pairs:
        return []
    index = _skip_whitespace(text, pairs[index] + 1)

    if document_command:
        # \NewDocumentEnvironment{name}{arg-spec}{begin}{end}.
        if index >= len(text) or text[index] != '{' or index not in pairs:
            return []
        index = _skip_whitespace(text, pairs[index] + 1)
    else:
        # \newenvironment{name}[nargs][default]{begin}{end}.
        for _ in range(2):
            if index < len(text) and text[index] == '[':
                index = _skip_whitespace(
                    text, _skip_optional_argument(text, index, pairs))
            else:
                break

    ranges = []
    for _ in range(2):
        if index < len(text) and text[index] == '{' and index in pairs:
            closing = pairs[index]
            ranges.append((index, closing))
            index = _skip_whitespace(text, closing + 1)
        else:
            break
    return ranges


def _def_macro_info(text: str, start: int, pairs: dict[int, int]):
    '''Return ``(param_start, body_open, body_close)`` for \\def-family.'''
    index = start
    while index < len(text):
        character = text[index]
        if character == '\\':
            end = _scan_command_name(text, index)
            index = index + 1 if end is None else end
            continue
        if character == '{' and index in pairs:
            return start, index, pairs[index]
        index += 1
    return None


def _protect_macro_hashes(text: str, start: int, closing: int,
                          protected: set[int], allow_bare: bool = False):
    '''Mark # characters that are macro parameters inside a range.'''
    escaped = False
    for offset in range(start, closing):
        character = text[offset]
        if escaped:
            escaped = False
            continue
        if character == '\\':
            escaped = True
            continue
        if character != '#':
            continue
        next_character = text[offset + 1:offset + 2]
        if next_character == '#':
            protected.add(offset)
            protected.add(offset + 1)
        elif next_character in '123456789' or allow_bare:
            protected.add(offset)


def _macro_parameter_hashes(text: str, pairs: dict[int, int], raw_spans=(),
                            events=None) -> set[int]:
    '''Locate unescaped # characters that are macro parameter syntax.'''
    protected: set[int] = set()
    if events is None:
        events = _command_letter_events(text, raw_spans)
    raw_starts = {start: end for start, end in raw_spans}
    index = 0
    while index < len(text):
        if index in raw_starts:
            index = raw_starts[index]
            continue
        if text[index] != '\\':
            index += 1
            continue
        end = _scan_command_name(text, index, _extras_at(events, index))
        if end is None:
            index += 1
            continue
        name = text[index + 1:end]
        if name in _MACRO_DEFINITION_COMMANDS:
            body_range = _newcommand_body_range(text, end, pairs)
            if body_range is not None:
                _protect_macro_hashes(text, body_range[0], body_range[1],
                                      protected)
        elif name in _DOCUMENT_MACRO_DEFINITION_COMMANDS:
            body_range = _newcommand_body_range(
                text, end, pairs, document_command=True)
            if body_range is not None:
                _protect_macro_hashes(text, body_range[0], body_range[1],
                                      protected)
        elif name in _ENVIRONMENT_DEFINITION_COMMANDS:
            for start, closing in _environment_body_ranges(text, end, pairs):
                _protect_macro_hashes(text, start, closing, protected)
        elif name in _DOCUMENT_ENVIRONMENT_DEFINITION_COMMANDS:
            for start, closing in _environment_body_ranges(
                    text, end, pairs, document_command=True):
                _protect_macro_hashes(text, start, closing, protected)
        elif name in _DEF_MACRO_COMMANDS:
            info = _def_macro_info(text, end, pairs)
            if info is not None:
                param_start, body_open, body_close = info
                _protect_macro_hashes(
                    text, param_start, body_open, protected, allow_bare=True)
                _protect_macro_hashes(
                    text, body_open, body_close, protected)
        index = end
    return protected


def unicode_to_latex(text: str) -> str:
    '''Replace Unicode characters in ``text`` with their LaTeX equivalents.

    Latin accents, Greek letters and the LaTeX special characters
    (``&%#$_{}~\\``) are translated.  All other characters (including
    spaces, digits and ordinary ASCII letters) are preserved verbatim.
    Already-LaTeX sequences are not touched: the source ``\\alpha`` is only
    translated if the corresponding Unicode letter ``α`` is present.
    Command arguments keep their braces; their contents are still
    converted (``\\section{Café}`` -> ``\\section{Caf\\'{e}}``).
    Modifiers, whitespace and optional ``[...]`` arguments between the
    command name and its braced arguments are also recognised.  Inside
    math mode and alignment environments TeX syntax characters stay
    literal; verbatim material and URL-like arguments are copied as-is.
    '''
    if not text:
        return text
    pieces: list[str] = []
    index = 0
    length = len(text)
    brace_depth = 0
    bracket_depth = 0
    expects_args = False
    pairs = _matching_braces(text)
    raw_spans = _raw_command_spans(text, pairs)
    raw_starts = {start: end for start, end in raw_spans}
    events = _command_letter_events(text, raw_spans)
    literal_syntax = _literal_syntax_indices(text, pairs, events, raw_spans)
    macro_hashes = _macro_parameter_hashes(text, pairs, raw_spans, events)
    while index < length:
        if index in raw_starts:
            raw_end = raw_starts[index]
            pieces.append(text[index:raw_end])
            index = raw_end
            expects_args = False
            continue
        character = text[index]
        if character == "\\":
            end = _scan_command_name(
                text, index, _extras_at(events, index))
            if end is not None:
                pieces.append(text[index:end])
                index = end
                expects_args = True
                continue
        if character == "{" and index in pairs:
            if brace_depth == 0 and bracket_depth == 0 and not expects_args:
                brace_depth = 1
                pieces.append(character)
                index += 1
                continue
        elif character == "}" and index in pairs:
            if brace_depth == 0 and not expects_args:
                # A paired closing brace is consumed by its opening branch.
                pieces.append(character)
                index += 1
                continue
        if brace_depth > 0:
            if character == "{":
                brace_depth += 1
                pieces.append(character)
                index += 1
                continue
            if character == "}":
                brace_depth -= 1
                pieces.append(character)
                index += 1
                if brace_depth == 0 and bracket_depth == 0:
                    expects_args = True
                continue
        elif bracket_depth > 0:
            if character == "[":
                bracket_depth += 1
                pieces.append(character)
                index += 1
                continue
            if character == "]":
                bracket_depth -= 1
                pieces.append(character)
                index += 1
                if bracket_depth == 0:
                    expects_args = True
                continue
            if character == "{":
                brace_depth = 1
                pieces.append(character)
                index += 1
                continue
        elif expects_args:
            if character.isspace() or character == "*":
                pieces.append(character)
                index += 1
                continue
            if character == "{":
                brace_depth = 1
                expects_args = False
                pieces.append(character)
                index += 1
                continue
            if character == "[":
                bracket_depth = 1
                expects_args = False
                pieces.append(character)
                index += 1
                continue
            expects_args = False
        if index in literal_syntax or index in macro_hashes:
            pieces.append(character)
            index += 1
            continue
        replacement = _lookup_unicode_replacement(character)
        pieces.append(replacement if replacement is not None else character)
        index += 1
    return "".join(pieces)


def _lookup_unicode_replacement(character: str) -> str | None:
    for source, target in _UNICODE_TO_LATEX_TABLE:
        if source == character:
            return target
    return None


def latex_to_unicode(text: str) -> str:
    '''Replace LaTeX command sequences in ``text`` with their Unicode form.

    The inverse of :func:`unicode_to_latex`: ``\\'{e}`` becomes ``é``,
    ``\\alpha`` becomes ``α``, ``\\&`` becomes ``&``.  Sequences that
    have no Unicode equivalent (e.g. ``\\emph``, ``\\frac``) are passed
    through verbatim.  Trailing ``{}`` argument placeholders introduced
    by our own :func:`unicode_to_latex` (e.g. ``\\ss{}``, ``\\ae{}``)
    are consumed.
    '''
    if not text:
        return text

    pieces: list[str] = []
    pairs = _matching_braces(text)
    raw_spans = _raw_command_spans(text, pairs)
    raw_starts = {start: end for start, end in raw_spans}
    events = _command_letter_events(text, raw_spans)
    index = 0
    length = len(text)
    while index < length:
        if index in raw_starts:
            raw_end = raw_starts[index]
            pieces.append(text[index:raw_end])
            index = raw_end
            continue
        if text[index] != '\\':
            pieces.append(text[index])
            index += 1
            continue
        end = _scan_command_name(text, index, _extras_at(events, index))
        if end is None:
            pieces.append('\\')
            index += 1
            continue
        name = text[index + 1:end]
        position = end
        args_parts = []
        while (position < length and text[position] == '{'
               and position in pairs):
            closing = pairs[position]
            args_parts.append(text[position:closing + 1])
            position = closing + 1
        args = ''.join(args_parts)
        shortarg = ''
        if (position < length and text[position].isascii()
                and text[position].isalpha()):
            shortarg = text[position]
            position += 1
        if not args and shortarg and name in _UNBRACED_ARG_ACCENTS:
            braced = '{' + shortarg + '}'
            replacement = _lookup_latex_replacement(name, braced)
            if replacement == '\\' + name + braced:
                pieces.append(text[index:position])
            else:
                pieces.append(replacement)
        else:
            replacement = _lookup_latex_replacement(name, args)
            pieces.append(replacement + shortarg)
        index = position
    return ''.join(pieces)


def _lookup_latex_replacement(name: str, args: str) -> str:
    '''Return the Unicode replacement for a LaTeX command with ``args``.

    ``args`` is the literal ``{...}`` argument string (possibly empty).
    ``name`` is the command name without the leading backslash.  Returns
    the original match (rebuilt from the inputs) when no mapping applies.
    '''
    full = "\\" + name + args
    if not args:
        if full in _LATEX_TO_UNICODE_BASE:
            return _LATEX_TO_UNICODE_BASE[full]
        for source, target in GREEK_LETTERS:
            if target == full:
                return source
        return full

    inner = _unwrap_args(args)
    if inner is None:
        return full

    if full in _LATEX_TO_UNICODE_BASE:
        return _LATEX_TO_UNICODE_BASE[full]

    for source, target in LATIN_ACCENTS:
        if target == full:
            return source

    if inner == "":
        for source, target in GREEK_LETTERS:
            if target == full:
                return source
    return full


def _unwrap_args(args: str) -> str | None:
    '''Return the inner text of ``{{...}}`` or ``None`` if the shape is wrong.'''
    if not args or len(args) < 2 or not args.startswith("{") or not args.endswith("}"):
        return None
    depth = 0
    for index, character in enumerate(args):
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0 and index != len(args) - 1:
                return None
            if depth == 0 and index == len(args) - 1:
                return args[1:-1]
    return None


# --- Public surface -------------------------------------------------------

__all__ = (
    "protect_cases",
    "unicode_to_latex",
    "latex_to_unicode",
    "LATIN_ACCENTS",
    "GREEK_LETTERS",
    "SPECIAL_CHARS",
)
