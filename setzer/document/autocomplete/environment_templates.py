#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Source snippets used when completing LaTeX ``\begin{...}`` environments."""

from __future__ import annotations

import re


_LIST_ENVIRONMENTS = frozenset(('enumerate', 'itemize', 'description'))

# Required argument groups, used when the accepted proposal does not spell out
# its own arguments (the plain environment-name list).  Only arguments without
# which the environment cannot compile: skipping a required ``{•}`` is a
# compile error the user notices immediately, so it earns a tab stop.  Proposals
# from the static command database carry richer groups (``[•]{•}`` for
# ``\begin{array}[•]{•}``) and those win — the popup must not promise
# ``[pos]{cols}`` and then insert only ``{cols}``.
_ENVIRONMENT_ARGUMENTS = {
    'alignat': '{•}',
    'alignat*': '{•}',
    'array': '{•}',
    'column': '{•}',
    'letter': '{•}',
    'longtable': '{•}',
    'minipage': '{•}',
    'subfigure': '{•}',
    'tabular': '{•}',
    'tabular*': '{•}{•}',
    'tabularx': '{•}{•}',
    'tabulary': '{•}{•}',
    'thebibliography': '{•}',
    'wrapfigure': '{•}{•}',
}

# Tail that environment completion leaves right after the begin's arguments:
# the body placeholder and ``\end{name}``.  The optional leading groups are the
# required arguments above, so a completion that carries ``{•}`` still counts
# as an auto-inserted tail and is renamed rather than duplicated.  Indentation
# may be spaces when tabs are converted by preferences.
#
# Group 1 is the body stop and is deliberately zero-width: ``•`` is source-file
# syntax that never reaches the buffer, so the body line is empty.  Keeping the
# group empty preserves the contract callers already rely on — ``start(1)`` is
# where the cursor belongs once the name is known — without requiring a
# placeholder glyph to exist in the text.
_ENVIRONMENT_TAIL_RE = re.compile(
    r'^(?:\[[^\]\n]*\]|\{[^{}\n]*\}|<[^<>\n]*>|\([^()\n]*\))*'
    r'[ \t]*\r?\n[ \t]*(?:\\item[ \t]+)?()[ \t]*\r?\n[ \t]*'
    r'\\end\{([^{}\n]*)\}')

# Every argument group shape the static command database uses right after
# ``\begin{name}``: ``[options]`` (tabular's [pos], beamer's [options]),
# ``{required}``, beamer's overlay spec ``<2->`` and picture's ``(w,h)``.
# Missing a shape is not a cosmetic issue: ``\begin{picture}(•,•)`` used to be
# split as "name picture, no arguments, body prefix (•,•)", so the completion
# produced ``\begin{picture}\n\t(•,•) •\n\end{picture}`` — the arguments were
# dumped into the body line and the source no longer compiles.
_ARGUMENT_GROUP = r'\[[^\]\n]*\]|\{[^{}\n]*\}|<[^<>\n]*>|\([^()\n]*\)'
_ARGUMENTS_RE = re.compile(r'(?:' + _ARGUMENT_GROUP + r')*')
_SINGLE_ARGUMENT_RE = re.compile(_ARGUMENT_GROUP)


def match_environment_tail(text_after_begin: str):
    r"""Match the auto-inserted tail that follows ``\begin{...}``.

    ``text_after_begin`` must start right after the begin argument's closing
    ``}``.  Required argument groups (``{•}``) may precede the tail and are
    consumed with it.  Returns the ``re.Match`` — group 1 is the zero-width body
    stop, group 2 the ``\end`` environment name — or ``None`` when no such tail
    exists, so completions can tell whether a paired ``\end{}`` is already
    present and must be renamed instead of being inserted again.
    """

    return _ENVIRONMENT_TAIL_RE.match(text_after_begin)


def normalize_environment_name(name: str) -> str:
    r"""Strip surrounding whitespace and template ``•`` from an env name."""

    return name.strip().strip('•')


def is_generic_environment_name(environment_name: str) -> bool:
    r"""Whether a name is an unnamed ``•`` placeholder rather than an env name."""

    if not environment_name:
        return True
    return not normalize_environment_name(environment_name)


def begin_argument(command: str):
    r"""Return the raw argument of a ``\begin{...}`` proposal.

    This is the text between the braces, e.g. ``figure`` for
    ``\begin{figure}`` and the placeholder ``•`` for the generic template
    proposal. Returns ``None`` for other commands or an unterminated/empty
    argument.
    """

    if not command.startswith('\\begin{'):
        return None
    close = command.find('}')
    if close <= 7:
        return None
    return command[7:close]


def environment_name_from_command(command: str):
    r"""Return the concrete environment name of a ``\begin{name}`` proposal.

    The generic template proposal ``\begin{•}`` is not a concrete environment
    and, like non-begin commands, yields ``None``.
    """

    argument = begin_argument(command)
    return None if argument is None or argument == '•' else argument


def list_environment_body_prefix(environment_name: str) -> str:
    r"""Return the ``\item`` a list environment's body needs, ``''`` if none.

    ``enumerate``/``itemize``/``description`` cannot compile without it, so
    every entry point that builds a body has to add the same prefix.
    """

    if normalize_environment_name(environment_name).casefold() in _LIST_ENVIRONMENTS:
        return '\\item '
    return ''


def get_environment_completion_tail(environment_name: str,
                                    body_prefix: str = '') -> str:
    r"""Return the body placeholder and matching ``\end`` for an environment.

    List environments (``enumerate``, ``itemize``, ``description``) cannot
    compile without an ``\item``, so their body starts with one; the body
    placeholder alone would be the first thing the user types and LaTeX would
    fail with "perhaps a missing \item".  ``body_prefix`` overrides that
    default when the completed proposal carried its own body prefix
    (``\begin{enumerate}\item`` expands to one ``\item``, never two).
    """

    if body_prefix:
        body_prefix = body_prefix.rstrip() + ' '
    else:
        body_prefix = list_environment_body_prefix(environment_name)
    return '\n\t' + body_prefix + '•\n\\end{' + environment_name + '}'


def get_environment_arguments(environment_name: str) -> str:
    r"""Return the required argument groups of an environment, ``''`` if none.

    The groups carry ``•`` placeholders, so they become the first tab stops of
    the completion and the body ends up last.
    """

    return _ENVIRONMENT_ARGUMENTS.get(normalize_environment_name(environment_name).casefold(), '')


def parse_environment_command(command: str):
    r"""Split a ``\begin{...}`` proposal into name, arguments and body prefix.

    Static proposals carry their own argument groups — and, for list
    environments, a trailing ``\item``: ``\begin{minipage}[•][•]{•}``,
    ``\begin{enumerate}\item``.  A completion that rebuilds the template from
    the environment name alone promises ``[pos]{cols}`` in the popup and then
    inserts ``{•}``, silently dropping what the user picked.

    Returns ``(name, arguments, body_prefix)``, where ``arguments`` is the raw
    text of the consecutive ``[...]``/``{...}`` groups right after the name
    (``''`` when there are none) and ``body_prefix`` whatever follows them.
    Returns ``None`` for non-``\begin`` commands or an empty argument.
    """

    if not command.startswith('\\begin{'):
        return None
    close = command.find('}')
    if close <= 7:
        return None
    name = command[7:close]
    rest = command[close + 1:]
    arguments = _ARGUMENTS_RE.match(rest).group(0)
    return name, arguments, rest[len(arguments):]


def arguments_have_content(arguments: str) -> bool:
    r"""Whether argument groups hold something other than ``•``/whitespace.

    ``{•}``, ``{}`` and ``[]`` are template placeholders a previous completion
    left behind and may be replaced; ``{cc}`` or ``[htbp]`` are user content
    that a later completion must not overwrite.
    """

    for group in _SINGLE_ARGUMENT_RE.findall(arguments):
        inner = group[1:-1].strip()
        if inner and inner != '•':
            return True
    return False


def leading_arguments(text: str) -> str:
    r"""Return the ``[...]``/``{...}`` groups that open ``text``, ``''`` if none."""

    return _ARGUMENTS_RE.match(text).group(0)


def get_environment_source(environment_name: str, arguments=None,
                           body_prefix: str = '') -> str:
    r"""Return the whole source an environment completion inserts.

    Begin, arguments, body placeholder and the paired ``\end`` in one string:
    ``•`` marks every tab stop in the order they must be filled, which is what
    ``Document.insert_template_text`` needs to build a Tab sequence.
    ``arguments`` is the argument groups of the accepted proposal when it had
    any (``[•]{•}`` for ``\begin{array}[•]{•}``); ``None`` falls back to the
    required-arguments table below.
    """

    if arguments is None:
        arguments = get_environment_arguments(environment_name)
    return ('\\begin{' + environment_name + '}' + arguments +
            get_environment_completion_tail(environment_name, body_prefix))


def get_environment_snippet_body(environment_name: str, arguments=None,
                                 body_prefix: str = '') -> str:
    r"""Return snippet-syntax source for the generic ``\begin{•}`` template.

    Both begin and end names use ``$1`` so ``SnippetSession`` treats them as
    one mirrored stop: typing the name in ``\begin{}`` updates ``\end{}``, and
    the ``\end{...}`` name is never a separate tab stop. Arguments and the body
    keep ``•`` markers, which ``parse_snippet_body`` numbers after ``$1``.
    """

    if arguments is None:
        arguments = get_environment_arguments(environment_name)
    return ('\\begin{$1}' + arguments +
            get_environment_completion_tail('$1', body_prefix))


def required_arguments_update(text_after_begin: str, environment_name: str):
    r"""Plan idempotent ``{}`` argument sync for the typed ``\begin{`` tail.

    ``text_after_begin`` starts right after ``\begin{name}``'s closing ``}``.
    Returns ``None`` when there is no auto tail or the argument area holds user
    content / non-brace groups / an unfinished group — those must never be
    rewritten. Otherwise returns ``(current_len, new_args_text, inner_offsets)``
    where ``text_after_begin[:current_len]`` should become ``new_args_text``
    (plain ``{}`` groups, no ``•``) and ``inner_offsets`` are the offsets of each
    empty argument's interior relative to ``text_after_begin``.
    """

    if match_environment_tail(text_after_begin) is None:
        return None
    existing = leading_arguments(text_after_begin)
    groups = _SINGLE_ARGUMENT_RE.findall(existing)
    if any(not group.startswith('{') for group in groups):
        return None
    if arguments_have_content(existing):
        return None

    required = get_environment_arguments(environment_name)
    rendered_parts = []
    inner_offsets = []
    length = 0
    for group in _SINGLE_ARGUMENT_RE.findall(required):
        rendered = group.replace('•', '')
        bullet = group.find('•')
        if bullet >= 0:
            inner_offsets.append(length + bullet)
        rendered_parts.append(rendered)
        length += len(rendered)
    return len(existing), ''.join(rendered_parts), inner_offsets
