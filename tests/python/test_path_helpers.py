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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''helpers.path 的纯逻辑测试：绝对化与「复制相对路径」的基准回退。

get_relative_path 的三个调用方语义都是「产出一段能直接粘贴的文本」，
因此无基准目录、跨盘无法相对化时必须回退原路径，不能抛异常或返回空。
'''

import os
import unittest
from datetime import date
from unittest import mock

import setzer.helpers.path as path_helpers


class GetAbspathTest(unittest.TestCase):

    def test_absolute_input_is_returned_unchanged(self):
        filename = os.path.join(os.sep, 'tmp', 'a', 'b.tex')
        self.assertEqual(path_helpers.get_abspath(filename, '/ignored'), filename)

    def test_relative_input_is_joined_and_normalized(self):
        self.assertEqual(path_helpers.get_abspath('chapters/../intro.tex', '/tmp/proj'),
                         os.path.normpath('/tmp/proj/intro.tex'))


class GetRelativePathTest(unittest.TestCase):

    def test_relative_to_base_dir(self):
        self.assertEqual(
            path_helpers.get_relative_path('/tmp/proj/chapters/intro.tex', '/tmp/proj'),
            os.path.join('chapters', 'intro.tex'))

    def test_sibling_entry_relative_to_document_dir(self):
        self.assertEqual(
            path_helpers.get_relative_path('/tmp/proj/refs.bib', '/tmp/proj'),
            'refs.bib')

    def test_path_outside_base_dir_uses_parent_segments(self):
        self.assertEqual(
            path_helpers.get_relative_path('/tmp/shared/common.tex', '/tmp/proj'),
            os.path.join(os.pardir, 'shared', 'common.tex'))

    def test_missing_base_dir_falls_back_to_absolute_path(self):
        filename = os.path.join(os.sep, 'tmp', 'proj', 'main.tex')
        for base_dir in (None, ''):
            with self.subTest(base_dir=base_dir):
                self.assertEqual(path_helpers.get_relative_path(filename, base_dir), filename)

    def test_missing_filename_returns_it_unchanged(self):
        for filename in (None, ''):
            with self.subTest(filename=filename):
                self.assertEqual(path_helpers.get_relative_path(filename, '/tmp/proj'), filename)

    def test_cross_drive_value_error_falls_back_to_absolute_path(self):
        # Windows 上不同盘符无法相对化，os.path.relpath 抛 ValueError；
        # 菜单里必须仍复制到一段可用路径，而不是让异常冒到 GTK 信号回调。
        filename = os.path.join(os.sep, 'tmp', 'proj', 'main.tex')
        with mock.patch('setzer.helpers.path.os.path.relpath',
                        side_effect=ValueError('path is on mount D:, start on mount C:')):
            self.assertEqual(path_helpers.get_relative_path(filename, '/tmp/proj'), filename)


class MakeDefaultSaveNameTest(unittest.TestCase):

    def test_latex_uses_date_and_label(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                'Untitled Document 1', 'latex', date(2026, 12, 8)),
            '2026_12_08_Untitled_Document_1.tex')

    def test_bibtex_and_typst_extensions(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                'Untitled Document 2', 'bibtex', date(2026, 12, 8)),
            '2026_12_08_Untitled_Document_2.bib')
        self.assertEqual(
            path_helpers.make_default_save_name(
                'Untitled Document 3', 'typst', date(2026, 12, 8)),
            '2026_12_08_Untitled_Document_3.typ')

    def test_empty_display_name_falls_back_to_untitled(self):
        self.assertEqual(
            path_helpers.make_default_save_name('', 'latex', date(2026, 12, 8)),
            '2026_12_08_Untitled.tex')

    def test_recovered_full_path_display_name_uses_basename(self):
        # 自动保存恢复可能把已保存文档的完整路径写回 displayname。
        self.assertEqual(
            path_helpers.make_default_save_name(
                '/home/sam/paper.tex', 'latex', date(2026, 12, 8)),
            '2026_12_08_paper.tex')

    def test_cjk_label_is_preserved(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                '未命名文档 1', 'latex', date(2026, 12, 8)),
            '2026_12_08_未命名文档_1.tex')

    def test_leading_dot_cannot_create_hidden_file(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                '.hidden', 'latex', date(2026, 12, 8)),
            '2026_12_08_hidden.tex')

    def test_spaces_and_punctuation_become_underscores(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                'My Draft: v1', 'latex', date(2026, 12, 8)),
            '2026_12_08_My_Draft_v1.tex')

    def test_unknown_document_type_has_no_date_or_extension(self):
        self.assertEqual(
            path_helpers.make_default_save_name(
                'Notes', 'other', date(2026, 12, 8)),
            'Notes')


class EnsureSaveExtensionTest(unittest.TestCase):

    def test_missing_extension_is_appended(self):
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/paper', 'latex'),
            '/tmp/paper.tex')
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/refs', 'bibtex'),
            '/tmp/refs.bib')
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/main', 'typst'),
            '/tmp/main.typ')

    def test_existing_extension_is_kept(self):
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/paper.tex', 'latex'),
            '/tmp/paper.tex')
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/paper.TEX', 'latex'),
            '/tmp/paper.TEX')

    def test_explicit_other_extension_is_respected(self):
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/paper.sty', 'latex'),
            '/tmp/paper.sty')

    def test_trailing_dot_is_replaced(self):
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/paper.', 'latex'),
            '/tmp/paper.tex')

    def test_none_and_unknown_type_are_safe(self):
        self.assertIsNone(path_helpers.ensure_save_extension(None, 'latex'))
        self.assertEqual(
            path_helpers.ensure_save_extension('/tmp/notes', 'other'),
            '/tmp/notes')


if __name__ == '__main__':
    unittest.main()
