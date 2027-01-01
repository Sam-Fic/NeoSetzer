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

'''setzer/helpers/file_dialog_folder.py 的单元测试（gi-free）。

settings 依赖通过假对象注入，不触碰 ServiceLocator（其模块顶层 import gi）。
'''

import os
import os.path
import tempfile
import unittest

from setzer.helpers import file_dialog_folder


class FakeSettings:

    def __init__(self):
        self.data = {}

    def get_value(self, section, item):
        return self.data.get(section, {}).get(item)

    def set_value(self, section, item, value):
        self.data.setdefault(section, {})[item] = value


class TestFileDialogFolder(unittest.TestCase):

    def setUp(self):
        self.settings = FakeSettings()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.subdir = os.path.join(self.tmpdir.name, 'project')
        os.mkdir(self.subdir)
        self.file_path = os.path.join(self.subdir, 'main.tex')
        with open(self.file_path, 'w', encoding='utf-8') as handle:
            handle.write('% synthetic fixture\n')

    def test_get_without_record_returns_none(self):
        self.assertIsNone(file_dialog_folder.get_last_folder(self.settings))

    def test_remember_file_path_stores_dirname(self):
        file_dialog_folder.remember_last_folder(self.file_path, self.settings)
        self.assertEqual(
            file_dialog_folder.get_last_folder(self.settings), self.subdir)

    def test_remember_directory_path_stores_it_verbatim(self):
        file_dialog_folder.remember_last_folder(self.subdir, self.settings)
        self.assertEqual(
            file_dialog_folder.get_last_folder(self.settings), self.subdir)

    def test_remember_overwrites_previous(self):
        other_dir = os.path.join(self.tmpdir.name, 'other')
        os.mkdir(other_dir)
        file_dialog_folder.remember_last_folder(self.file_path, self.settings)
        file_dialog_folder.remember_last_folder(
            os.path.join(other_dir, 'x.tex'), self.settings)
        self.assertEqual(
            file_dialog_folder.get_last_folder(self.settings), other_dir)

    def test_get_ignores_vanished_folder(self):
        vanished = os.path.join(self.tmpdir.name, 'gone')
        os.mkdir(vanished)
        file_dialog_folder.remember_last_folder(vanished, self.settings)
        os.rmdir(vanished)
        self.assertIsNone(file_dialog_folder.get_last_folder(self.settings))

    def test_remember_ignores_invalid_paths(self):
        for bad in (None, '', '/nonexistent/dir/file.tex', 42):
            file_dialog_folder.remember_last_folder(bad, self.settings)
        self.assertIsNone(file_dialog_folder.get_last_folder(self.settings))


if __name__ == '__main__':
    unittest.main()
