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

'''Optional starter snippets: plain triggers, no preset shortcuts, core LaTeX only.'''

from setzer.snippets.importers import ImportedSnippet


def starter_snippets():
    '''Return starter records suitable for ``import_snippets(overwrite=False)``.

    None of these bind a keyboard shortcut, and all environments/commands
    belong to core LaTeX (no ``enumitem`` or other optional package options).
    Names and triggers are stored verbatim, just like user-entered snippets.
    '''
    return (
        ImportedSnippet('Fraction', 'frac', r'\frac{$1}{$2}'),
        ImportedSnippet(
            'Environment', 'env',
            '\n'.join(('\\begin{$1}', '\t$2', '\\end{$1}'))),
        ImportedSnippet(
            'Enumerate', 'enum',
            '\n'.join(('\\begin{enumerate}', '\t\\item $1', '\\end{enumerate}'))),
        ImportedSnippet('Square Root', 'sqrt', r'\sqrt{$1}'),
        ImportedSnippet('Greek Tau', 'ta', r'\tau'),
        ImportedSnippet('Bold Selected Text', 'wrapb', r'\textbf{$SELECTED_TEXT}'),
    )
