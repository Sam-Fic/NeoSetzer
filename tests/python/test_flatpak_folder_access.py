#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Headless tests for Flatpak single-file access detection.'''

import os
from pathlib import Path
import tempfile
import unittest

from setzer.helpers import sandbox
from setzer.helpers.flatpak_access import (
    is_loose_flatpak_document, missing_project_files)


class PortalPathTest(unittest.TestCase):

    def test_only_runtime_doc_tree_is_portal(self):
        with tempfile.TemporaryDirectory() as runtime:
            portal_file = os.path.join(runtime, 'doc', 'abc', 'main.tex')
            host_file = os.path.join(runtime, 'other', 'main.tex')
            self.assertTrue(
                sandbox.is_document_portal_path(portal_file, runtime))
            self.assertFalse(
                sandbox.is_document_portal_path(host_file, runtime))
            self.assertFalse(sandbox.is_document_portal_path('', runtime))


class LooseDocumentTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime = self._tmp.name
        self._old_runtime = os.environ.get('XDG_RUNTIME_DIR')
        os.environ['XDG_RUNTIME_DIR'] = self.runtime
        self.doc = os.path.join(
            self.runtime, 'doc', 'abc', 'paper', 'main.tex')
        os.makedirs(os.path.dirname(self.doc))

    def tearDown(self):
        if self._old_runtime is None:
            os.environ.pop('XDG_RUNTIME_DIR', None)
        else:
            os.environ['XDG_RUNTIME_DIR'] = self._old_runtime
        self._tmp.cleanup()

    def test_non_flatpak_and_host_paths_do_not_qualify(self):
        host = os.path.join(self.runtime, 'host', 'main.tex')
        self.assertFalse(is_loose_flatpak_document(
            self.doc, (), flatpak=False))
        self.assertFalse(is_loose_flatpak_document(
            host, (), flatpak=True))

    def test_registered_project_directory_suppresses_hint(self):
        project = os.path.join(self.runtime, 'doc', 'abc')
        self.assertFalse(is_loose_flatpak_document(
            self.doc, (project,), flatpak=True))
        self.assertTrue(is_loose_flatpak_document(
            self.doc, (), flatpak=True))


class MissingProjectFilesTest(unittest.TestCase):

    def test_system_packages_are_ignored_but_local_files_are_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            main = Path(folder) / 'main.tex'
            main.write_text(
                '\\documentclass{article}\n'
                '\\usepackage{amsmath}\n'
                '\\input{chapter}\n'
                '\\includegraphics{figure}\n'
                '\\bibliography{refs}\n', encoding='utf-8')
            missing = {os.path.basename(path)
                       for path in missing_project_files(str(main))}
            self.assertEqual(missing, {'chapter.tex', 'figure', 'refs.bib'})


if __name__ == '__main__':
    unittest.main()
