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
that folder into an ordered list of main-document candidates so the caller can
open the only one directly or let the user choose.

LaTeX projects keep their main file at the project root, so the top level is
checked first.  When there is no top-level main document, common layouts such
as ``src/main.tex`` or ``paper/main.typ`` are also searched.  Chapter files
below ``\\input`` are not entry points; a nested ``.tex`` only qualifies when it
declares a non-``subfiles`` ``\\documentclass``.  The scan is gi-free so it can
be unit-tested without a display.
'''

from __future__ import annotations

import os
import re


# Enough for ``\documentclass`` plus a long comment/preamble. Reading the
# whole file would be wasteful for the many chapter files a folder may hold.
MAX_HEADER_BYTES = 64 * 1024

# Do not descend into generated / VCS directories.  Typst and LaTeX projects
# often build next to their sources, and those outputs can contain .tex/.typ.
_SKIP_DIRECTORIES = frozenset(
    {'.git', '.neosetzer', '.texwerk', 'build', 'out', 'node_modules'})

# Conventional entry-point names; a folder-named file also wins.
_MAIN_STEMS = frozenset({'main', 'index', 'root'})

# Enough for src/paper/main.tex; avoids turning "Open a Folder" into a full
# recursive project index.
MAX_SCAN_DEPTH = 4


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


def _score(path, folder_name, class_name, depth=0, typst=False):
    stem = os.path.splitext(os.path.basename(path))[0].casefold()
    score = 0
    # A same-named file is the convention most editors and templates follow.
    if stem == folder_name:
        score += 100
    if stem in _MAIN_STEMS:
        score += 50
    if class_name is not None and class_name.casefold() != 'subfiles':
        score += 10
    if typst:
        score += 5
    # Prefer shallow candidates when two projects are nested side by side.
    score -= depth * 2
    return score


def _is_typst_main(name, folder_name):
    stem = os.path.splitext(name)[0].casefold()
    return stem in _MAIN_STEMS or stem == folder_name


def _deduplicate(candidates):
    paths = []
    seen = set()
    for _negative_score, _name, path in sorted(candidates):
        if path not in seen:
            seen.add(path)
            paths.append(path)
    return paths


def _nested_mains(directory, folder_name):
    '''Find main documents inside common subdirectories.

    Only called when the top level has no main document, so a normal
    ``main.tex`` project never gets extra chapter entries offered as choices.
    '''
    candidates = []
    try:
        for current, folders, names in os.walk(directory):
            relative = os.path.relpath(current, directory)
            depth = 0 if relative == os.curdir else relative.count(os.sep) + 1
            folders[:] = sorted(
                folder for folder in folders
                if not folder.startswith('.')
                and folder not in _SKIP_DIRECTORIES
                and depth < MAX_SCAN_DEPTH)
            if depth == 0:
                continue
            parent_name = os.path.basename(os.path.normpath(current)).casefold()
            for name in names:
                path = os.path.join(current, name)
                lowered = name.casefold()
                if lowered.endswith('.tex'):
                    class_name = _documentclass(_read_header(path))
                    if (class_name is not None
                            and class_name.casefold() != 'subfiles'):
                        candidates.append((
                            -_score(path, folder_name, class_name, depth),
                            path.casefold(), path))
                elif lowered.endswith('.typ'):
                    # A nested Typst file is a main document only when its name
                    # looks like one; otherwise it is likely a library/import.
                    if (_is_typst_main(name, folder_name)
                            or _is_typst_main(name, parent_name)):
                        candidates.append((
                            -_score(path, folder_name, None, depth, typst=True),
                            path.casefold(), path))
    except OSError:
        return []
    return candidates


def find_main_documents(directory):
    '''Return files that can be the project's main document.

    Top-level ``.tex`` files with ``\\documentclass`` are the first choice;
    top-level ``.typ`` files are offered as Typst projects.  If the top level
    has no main document, common subdirectories are searched for LaTeX mains
    and conventionally named Typst entry points.  When no file declares a
    class (plain TeX, or a folder holding only a chapter), every top-level
    ``.tex`` is returned so the caller can still offer it.  The list is ordered
    most-likely-first; callers should open ``[0]`` when it has length one and
    otherwise let the user choose.
    '''
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []

    folder_name = os.path.basename(os.path.normpath(directory)).casefold()
    all_tex = []
    tex_mains = []
    typst_mains = []
    for name in names:
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        if name.casefold().endswith('.tex'):
            class_name = _documentclass(_read_header(path))
            score = _score(path, folder_name, class_name)
            entry = (-score, name.casefold(), path)
            all_tex.append(entry)
            if class_name is not None and class_name.casefold() != 'subfiles':
                tex_mains.append(entry)
        elif name.casefold().endswith('.typ'):
            typst_mains.append((
                -_score(path, folder_name, None, typst=True),
                name.casefold(), path))

    top_level_mains = tex_mains + typst_mains
    if top_level_mains:
        return _deduplicate(top_level_mains)

    nested = _nested_mains(directory, folder_name)
    if nested:
        return _deduplicate(nested)

    return _deduplicate(all_tex)