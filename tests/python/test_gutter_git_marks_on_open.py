#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Git marks beside the line numbers for a file that was just opened.

The workspace creates the document first and sets its file name afterwards,
so the gutter has to wait for the name.'''

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from setzer.document.gutter import gutter as gutter_module
from setzer.document.gutter.gutter import Gutter
from setzer.helpers.observable import Observable


MARKS = {'added': {3}, 'modified': set(), 'deleted_after': set(),
         'changed_count': 1, 'degraded': False}


class FakeDocument(Observable):

    def __init__(self, filename=None):
        Observable.__init__(self)
        self.filename = filename

    def get_filename(self):
        return self.filename

    def set_filename(self, filename):
        self.filename = filename
        self.add_change_code('filename_change', filename)


class FakeRepository(Observable):

    def is_file_untracked(self, filename):
        return False

    def request_file_diff(self, filename):
        pass

    def get_file_diff(self, filename):
        return MARKS


class GutterGitMarksOnOpenTest(unittest.TestCase):

    def setUp(self):
        self.repo = FakeRepository()
        self.preferences = {'git_integration': True, 'git_gutter_diff': True}
        patcher = patch.object(
            gutter_module.GitRepository, 'get_for_path',
            side_effect=lambda path: self.repo if path.startswith('/repo/') else None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_gutter(self, document):
        gutter = Gutter.__new__(Gutter)
        gutter.document = document
        gutter.settings = SimpleNamespace(
            get_value=lambda section, item: self.preferences[item])
        gutter.source_buffer = SimpleNamespace(get_line_count=lambda: 10)
        gutter.drawing_area = Mock()
        gutter.git_repo = None
        gutter.git_marks = None
        gutter._setup_git_diff()
        return gutter

    def test_marks_appear_when_the_name_is_set_after_creation(self):
        document = FakeDocument()
        gutter = self.make_gutter(document)
        self.assertIsNone(gutter.git_marks)
        document.set_filename('/repo/main.tex')
        self.assertIs(gutter.git_repo, self.repo)
        self.assertEqual(gutter.git_marks, MARKS)

    def test_marks_appear_when_a_file_is_saved_into_a_repository(self):
        document = FakeDocument('/elsewhere/main.tex')
        gutter = self.make_gutter(document)
        self.assertIsNone(gutter.git_marks)
        document.set_filename('/repo/main.tex')
        self.assertEqual(gutter.git_marks, MARKS)

    def test_marks_go_away_when_the_file_leaves_the_repository(self):
        document = FakeDocument('/repo/main.tex')
        gutter = self.make_gutter(document)
        document.set_filename('/elsewhere/main.tex')
        self.assertIsNone(gutter.git_marks)
        self.assertFalse(self.repo.connected_functions)
        document.set_filename('/repo/main.tex')
        self.assertEqual(gutter.git_marks, MARKS)

    def test_nothing_stays_connected_after_teardown(self):
        document = FakeDocument()
        gutter = self.make_gutter(document)
        document.set_filename('/repo/main.tex')
        gutter._teardown_git_diff()
        self.assertFalse(document.connected_functions)
        self.assertFalse(self.repo.connected_functions)

    def test_no_marks_when_turned_off(self):
        self.preferences['git_gutter_diff'] = False
        document = FakeDocument()
        gutter = self.make_gutter(document)
        document.set_filename('/repo/main.tex')
        self.assertIsNone(gutter.git_marks)
        self.assertFalse(document.connected_functions)


if __name__ == '__main__':
    unittest.main()
