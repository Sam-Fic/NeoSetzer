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


_LIST_ENVIRONMENTS = frozenset(('enumerate',))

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
    'longtable': '{•}',
    'minipage': '{•}',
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
# may be spaces when tabs are converted by preferences.  Group 1 is the body
# placeholder position, group 2 the ``\end`` environment name.
_ENVIRONMENT_TAIL_RE = re.compile(
    r'^(?:\[[^\]\n]*\]|\{[^{}\n]*\})*'
    r'[ \t]*\r?\n[ \t]*(?:\\item[ \t]+)?(•)[ \t]*\r?\n[ \t]*'
    r'\\end\{([^{}\n]*)\}')

# Consecutive ``[...]`` / ``{...}`` groups right after ``\begin{name}``.
_ARGUMENTS_RE = re.compile(r'(?:\[[^\]\n]*\]|\{[^{}\n]*\})*')
_SINGLE_ARGUMENT_RE = re.compile(r'\[[^\]\n]*\]|\{[^{}\n]*\}')


def match_environment_tail(text_after_begin: str):
    r"""Match the auto-inserted tail that follows ``\begin{...}``.

    ``text_after_begin`` must start right after the begin argument's closing
    ``}``.  Required argument groups (``{•}``) may precede the tail and are
    consumed with it.  Returns the ``re.Match`` — group 1 is the body ``•``
    placeholder, group 2 the ``\end`` environment name — or ``None`` when no
    such tail exists, so completions can tell whether a paired ``\end{}`` is
    already present and must be renamed instead of being inserted again.
    """

    return _ENVIRONMENT_TAIL_RE.match(text_after_begin)


def normalize_environment_name(name: str) -> str:
    r"""Strip surrounding whitespace and template ``•`` from an env name."""

    return name.strip().strip('•')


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


def get_environment_completion_tail(environment_name: str,
                                    body_prefix: str = '') -> str:
    r"""Return the body placeholder and matching ``\end`` for an environment.

    ``enumerate`` is a list environment whose body must begin with ``\item``
    to compile.  Other environments preserve NeoSetzer's historical single
    placeholder behavior.  ``body_prefix`` overrides that default when the
    completed proposal carried its own body prefix (``\begin{enumerate}\item``
    expands to one ``\item``, never two).
    """

    if body_prefix:
        body_prefix = body_prefix.rstrip() + ' '
    elif environment_name.casefold() in _LIST_ENVIRONMENTS:
        body_prefix = '\\item '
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
