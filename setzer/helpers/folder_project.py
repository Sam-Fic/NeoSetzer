#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''Pick the most likely main document when the user opens a folder.

Flatpak's file chooser exports the file or directory the user selects. Opening
an arbitrary project therefore has to select the *folder*; this module turns
that folder into an ordered list of top-level ``.tex`` candidates so the caller
can open the only one directly or let the user choose.

Only the top level is considered: LaTeX projects keep their main file at the
project root, while chapters below ``\\input`` are not entry points. The scan is
gi-free so it can be unit-tested without a display.
'''

from __future__ import annotations

import os
import re


# Enough for ``\documentclass`` plus a long comment/preamble. Reading the
# whole file would be wasteful for the many chapter files a folder may hold.
MAX_HEADER_BYTES = 64 * 1024

_DOCUMENTCLASS_RE = re.compile(
    r'\\documentclass\s*(?:\[[^\]]*\])?\s*\{\s*([^}]*?)\s*\}')


def _read_header(path):
    try:
        with open(path, 'rb') as handle:
            return handle.read(MAX_HEADER_BYTES).decode('utf-8', 'replace')
    except OSError:
        return None


def _documentclass(document):
    '''Return the class name of the first real ``\\documentclass`` line.

    Lines whose command part starts with ``%`` are comments and must not count:
    commented-out class declarations are common in templates.
    '''
    if not document:
        return None
    for line in document.splitlines():
        code = line.split('%', 1)[0]
        match = _DOCUMENTCLASS_RE.search(code)
        if match is not None:
            return match.group(1).strip()
    return None


def is_beamer_source(document):
    '''文本的首个真实 ``\\documentclass`` 类名是否含 beamer。

    支持逗号分隔类名列表（``{beamer,12pt}``）；无 ``\\documentclass``
    （如 subfile 子文档）返回 False。注释掉的类声明不算（模板里常有
    ``% \\documentclass{beamer}`` 的备选行）。
    '''
    class_name = _documentclass(document)
    if class_name is None:
        return False
    return 'beamer' in [name.strip().casefold() for name in class_name.split(',')]


def _score(path, folder_name, class_name):
    score = 0
    # A same-named file is the convention most editors and templates follow.
    if os.path.splitext(os.path.basename(path))[0].casefold() == folder_name:
        score += 100
    if class_name is not None and class_name.casefold() != 'subfiles':
        score += 10
    return score


def find_main_documents(directory):
    '''Return top-level files that can be the project's main document.

    Files with ``\\documentclass`` are the candidates; ``subfiles`` wrappers are
    excluded. When no file declares a class (plain TeX, or a folder holding
    only a chapter), every top-level ``.tex`` is returned so the caller can
    still offer it. The list is ordered most-likely-first; callers should open
    ``[0]`` when it has length one and otherwise let the user choose.
    '''
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []

    folder_name = os.path.basename(os.path.normpath(directory)).casefold()
    all_tex = []
    mains = []
    for name in names:
        if not name.casefold().endswith('.tex'):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        class_name = _documentclass(_read_header(path))
        score = _score(path, folder_name, class_name)
        all_tex.append((-score, name.casefold(), path))
        if class_name is not None and class_name.casefold() != 'subfiles':
            mains.append((-score, name.casefold(), path))

    candidates = mains or all_tex
    candidates.sort()
    return [path for _negative_score, _name, path in candidates]