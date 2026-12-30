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

'''Render-only preview of what a snippet body inserts and how stops are visited.'''

from dataclasses import dataclass

from setzer.snippets.placeholders import (
    SELECTED_TEXT_TOKEN, parse_snippet_body_with_selected_text)


@dataclass(frozen=True)
class SnippetPreview:
    '''Rendered snippet text plus cursor-stop metadata for UI previews.

    ``text`` is the exact text inserted into the buffer (before document base
    indentation). ``annotated_text`` marks each cursor position with ``⟨n⟩``
    (including the final cursor ``⟨0⟩``); those markers are preview-only and are
    never written into a document. ``stops`` lists the numbers in the order
    ``SnippetSession`` visits them: distinct positive numbers ascending, then
    ``0``. ``mirrored`` lists positive numbers occurring at more than one
    position; Tab visits each number once.
    '''

    text: str
    annotated_text: str
    stops: tuple[int, ...]
    mirrored: tuple[int, ...]
    has_selected_text: bool = False


def render_snippet_preview(body: str, selected_text: str = '') -> SnippetPreview:
    '''Build a preview matching ``SnippetSession`` stop installation rules.'''
    source = body if isinstance(body, str) else ''
    selection = selected_text if isinstance(selected_text, str) else ''
    parsed = parse_snippet_body_with_selected_text(source, selection)
    occurrences = parsed.occurrences
    positive_numbers = sorted({occ.number for occ in occurrences if occ.number > 0})
    stops = tuple(positive_numbers + [0])

    counts = {}
    positions = {}
    has_explicit_zero = False
    for occurrence in occurrences:
        number = occurrence.number
        counts[number] = counts.get(number, 0) + 1
        if number == 0:
            has_explicit_zero = True
        numbers_here = positions.setdefault(occurrence.start, [])
        if number not in numbers_here:
            numbers_here.append(number)

    if not has_explicit_zero:
        positions.setdefault(len(parsed.text), []).append(0)

    pieces = []
    last = 0
    for offset in sorted(positions):
        pieces.append(parsed.text[last:offset])
        numbers = positions[offset]
        pieces.append(''.join('⟨{}⟩'.format(number) for number in numbers))
        last = offset
    pieces.append(parsed.text[last:])

    mirrored = tuple(number for number in positive_numbers if counts[number] > 1)
    return SnippetPreview(
        text=parsed.text,
        annotated_text=''.join(pieces),
        stops=stops,
        mirrored=mirrored,
        has_selected_text=SELECTED_TEXT_TOKEN in source,
    )
