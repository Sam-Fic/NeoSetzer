# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Search user snippets by name, trigger, or body for the picker dialog.'''

from __future__ import annotations


def search_snippets(snippets, query: str):
    '''Return snippets matching every whitespace-separated query term.'''
    query = query.strip().casefold()
    if not query:
        return list(snippets)
    terms = query.split()
    matches = []
    for snippet in snippets:
        haystack = '\n'.join((snippet.name, snippet.trigger, snippet.body)).casefold()
        if all(term in haystack for term in terms):
            matches.append(snippet)
    plain_query = query.lstrip('\\')
    return sorted(matches, key=lambda snippet: (
        0 if snippet.trigger.casefold().startswith(query) else 1,
        0 if snippet.trigger.lstrip('\\').casefold().startswith(plain_query) else 1,
        snippet.trigger.casefold(),
        snippet.name.casefold()))