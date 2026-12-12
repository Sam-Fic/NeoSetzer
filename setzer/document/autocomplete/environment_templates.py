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

# Required argument groups, inserted right after ``\begin{name}``.  Only
# arguments without which the environment cannot compile: skipping a required
# ``{•}`` is a compile error the user notices immediately, so it earns a tab
# stop.  Optional arguments (``figure``'s ``[htbp]``, ``minipage``'s ``[pos]``)
# are deliberately absent — tabbing past one would leave a literal ``•`` or an
# empty ``[]`` in the source, which the user then has to delete by hand.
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


def get_environment_completion_tail(environment_name: str) -> str:
    r"""Return the body placeholder and matching ``\end`` for an environment.

    ``enumerate`` is a list environment whose body must begin with ``\item``
    to compile.  Other environments preserve NeoSetzer's historical single
    placeholder behavior.
    """

    item_prefix = '\\item ' if environment_name.casefold() in _LIST_ENVIRONMENTS else ''
    return '\n\t' + item_prefix + '•\n\\end{' + environment_name + '}'


def get_environment_arguments(environment_name: str) -> str:
    r"""Return the required argument groups of an environment, ``''`` if none.

    The groups carry ``•`` placeholders, so they become the first tab stops of
    the completion and the body ends up last.
    """

    return _ENVIRONMENT_ARGUMENTS.get(normalize_environment_name(environment_name).casefold(), '')


def get_environment_source(environment_name: str) -> str:
    r"""Return the whole source an environment completion inserts.

    Begin, required arguments, body placeholder and the paired ``\end`` in one
    string: ``•`` marks every tab stop in the order they must be filled, which
    is what ``Document.insert_template_text`` needs to build a Tab sequence.
    """

    return ('\\begin{' + environment_name + '}' +
            get_environment_arguments(environment_name) +
            get_environment_completion_tail(environment_name))
