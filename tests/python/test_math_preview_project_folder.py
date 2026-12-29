#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''The formula preview uses the preamble and the folder of the root document.'''

import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import GtkSource

from setzer.document.snippet_preview import tikz_preview
from setzer.document.snippet_preview.math_preview import MathPreview

ROOT = '\\documentclass{article}\n\\input{macros}\n\\begin{document}\n$\\mine$\n\\end{document}\n'


class MathPreviewProjectFolderTest(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        locator = mock.patch.object(tikz_preview, 'ServiceLocator')
        locator.start().get_workspace.return_value = SimpleNamespace(open_documents=[])
        self.addCleanup(locator.stop)

    def request(self, text, filename):
        buffer = GtkSource.Buffer()
        buffer.set_text(text)
        preview = object.__new__(MathPreview)
        preview.document = SimpleNamespace(
            source_buffer=buffer, get_filename=lambda: filename)
        preview.engine = mock.Mock()
        preview.get_region_at = lambda offset: SimpleNamespace(
            start=0, end=7, raw='$\\mine$')
        preview.request(0, None)
        (wrapped,), options = preview.engine.request.call_args
        return wrapped, options['cwd']

    def test_files_next_to_the_document_are_found(self):
        wrapped, cwd = self.request(ROOT, os.path.join(self.folder, 'main.tex'))
        self.assertIn('\\input{macros}', wrapped)
        self.assertEqual(cwd, self.folder)

    def test_chapter_uses_its_root_document(self):
        with open(os.path.join(self.folder, 'main.tex'), 'w', encoding='utf-8') as file:
            file.write(ROOT)
        os.mkdir(os.path.join(self.folder, 'chapters'))
        wrapped, cwd = self.request(
            '%!TeX root = ../main.tex\n$\\mine$',
            os.path.join(self.folder, 'chapters', 'one.tex'))
        self.assertIn('\\input{macros}', wrapped)
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(self.folder))

    def test_unsaved_document_still_works(self):
        wrapped, cwd = self.request('$\\mine$', None)
        self.assertIn('\\usepackage{amsmath}', wrapped)
        self.assertIsNone(cwd)


if __name__ == '__main__':
    unittest.main()
