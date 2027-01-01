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
                '/home/user/paper.tex', 'latex', date(2026, 12, 8)),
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


class TrustedLocationTest(unittest.TestCase):

    def test_legacy_string_is_exact_not_recursive(self):
        entries = ['/tmp/project']
        self.assertTrue(path_helpers.is_location_trusted(
            entries, '/tmp/project'))
        self.assertTrue(path_helpers.is_location_trusted(
            entries, '/tmp/project/chapters', '/tmp/project'))
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/project/chapters'))
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/project-other'))

    def test_recursive_scope_uses_path_segments(self):
        entries = [{'path': '/tmp/project', 'recursive': True}]
        self.assertTrue(path_helpers.is_location_trusted(
            entries, '/tmp/project/chapters/one'))
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/project-other/chapters'))

    def test_exact_scope_can_match_project_root_or_cwd(self):
        entries = [{'path': '/tmp/project', 'recursive': False}]
        self.assertTrue(path_helpers.is_location_trusted(
            entries, '/tmp/project/chapters', '/tmp/project'))
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/project/chapters', '/tmp/other'))
        self.assertTrue(path_helpers.is_location_trusted(
            entries, '/tmp/project', '/tmp/other'))

    def test_root_trust_does_not_cover_cwd_outside_project(self):
        entries = [{'path': '/tmp/trusted-project', 'recursive': False}]
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/outside/chapters', '/tmp/trusted-project'))
        recursive = [{'path': '/tmp/trusted-project', 'recursive': True}]
        self.assertFalse(path_helpers.is_location_trusted(
            recursive, '/tmp/outside/chapters', '/tmp/trusted-project'))

    def test_invalid_entries_are_ignored(self):
        entries = ['', None, 42, {'path': '', 'recursive': True},
                   {'path': '/tmp/project', 'recursive': 'yes'}]
        self.assertFalse(path_helpers.is_location_trusted(
            entries, '/tmp/project'))

    def test_add_update_remove_and_deduplicate(self):
        entries = ['/tmp/project']
        updated = path_helpers.add_trusted_location(
            entries, '/tmp/project/', recursive=True)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]['recursive'], True)
        self.assertEqual(entries, ['/tmp/project'])

        same = path_helpers.add_trusted_location(
            updated, '/tmp/project', recursive=True)
        self.assertEqual(same, updated)
        deduplicated = path_helpers.add_trusted_location(
            ['/tmp/project', {'path': '/tmp/project', 'recursive': True}],
            '/tmp/project')
        self.assertEqual(deduplicated, [{
            'path': path_helpers.normalize_location('/tmp/project'),
            'recursive': True}])

        inserted = path_helpers.add_trusted_location(
            updated, '/tmp/other')
        self.assertEqual(len(inserted), 2)
        self.assertEqual(inserted[-1]['recursive'], False)

        scoped = path_helpers.set_trusted_location_recursive(
            inserted, '/tmp/project', False)
        self.assertEqual(scoped[0]['recursive'], False)
        merged = path_helpers.set_trusted_location_recursive(
            ['/tmp/project', {'path': '/tmp/project', 'recursive': True},
             '/tmp/other'], '/tmp/project', False)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0], {
            'path': path_helpers.normalize_location('/tmp/project'),
            'recursive': False})
        removed = path_helpers.remove_trusted_location(
            scoped, '/tmp/project/')
        self.assertEqual(len(removed), 1)
        self.assertEqual(path_helpers.trusted_location_path(removed[0]),
                         path_helpers.normalize_location('/tmp/other'))

    def test_project_root_priority_prefers_specific_project_over_git(self):
        root = path_helpers.choose_trust_project_root(
            configured_folder='/tmp/open-folder',
            root_document_dir='/tmp/root-doc',
            magic_root_dir='/tmp/magic-root',
            build_document_dir='/tmp/build-root',
            git_root='/tmp/git-big-repo',
            document_dir='/tmp/git-big-repo/paper/chapters')
        self.assertEqual(root, path_helpers.normalize_location('/tmp/open-folder'))

        root = path_helpers.choose_trust_project_root(
            root_document_dir='/tmp/root-doc',
            git_root='/tmp/git-big-repo',
            document_dir='/tmp/git-big-repo/paper/chapters')
        self.assertEqual(root, path_helpers.normalize_location('/tmp/root-doc'))

        root = path_helpers.choose_trust_project_root(
            git_root='/tmp/git-big-repo',
            document_dir='/tmp/git-big-repo/paper/chapters')
        self.assertEqual(root, path_helpers.normalize_location('/tmp/git-big-repo'))

        root = path_helpers.choose_trust_project_root(
            document_dir='/tmp/paper/chapters')
        self.assertEqual(root, path_helpers.normalize_location('/tmp/paper/chapters'))


class CollapseHomeTest(unittest.TestCase):

    def test_home_prefix_is_collapsed(self):
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.collapse_home('/home/user/proj/main.tex'),
                '~/proj/main.tex')
            self.assertEqual(
                path_helpers.collapse_home('/home/user'),
                '~')

    def test_prefix_boundary_is_path_segment(self):
        # /home/users 不是 /home/user 的缩写对象（按路径段比较），原样返回。
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.collapse_home('/home/users/proj/main.tex'),
                '/home/users/proj/main.tex')
            self.assertEqual(
                path_helpers.collapse_home('/home/users'),
                '/home/users')

    def test_outside_home_and_empty_values_are_unchanged(self):
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.collapse_home('/tmp/proj/main.tex'),
                '/tmp/proj/main.tex')
            for value in ('', None):
                self.assertEqual(path_helpers.collapse_home(value), value)

    def test_unresolvable_home_is_unchanged(self):
        for home in ('', '~'):
            with mock.patch('setzer.helpers.path.os.path.expanduser',
                            return_value=home):
                self.assertEqual(
                    path_helpers.collapse_home('/tmp/proj/main.tex'),
                    '/tmp/proj/main.tex')


class DisplayRelpathTest(unittest.TestCase):

    def test_common_dir_is_home_prepends_tilde(self):
        # 公共目录恰为主目录：裁掉的是 /home/<user> 本身，须补回 ~。
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.display_relpath(
                    '/home/user/Desktop/proj/main.tex', '/home/user'),
                '~/Desktop/proj/main.tex')

    def test_common_dir_ancestor_of_home_shows_tilde_form(self):
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.display_relpath('/home/user/x/main.tex', '/'),
                '~/x/main.tex')
            # 主目录之外的文件不受影响。
            self.assertEqual(
                path_helpers.display_relpath('/etc/y/main.tex', '/'),
                os.path.join('etc', 'y', 'main.tex'))

    def test_common_dir_inside_home_keeps_plain_relpath(self):
        # 公共目录在主目录之内：裁掉的根不涉及主目录，行为不变。
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.display_relpath(
                    '/home/user/Desktop/a/main.tex', '/home/user/Desktop'),
                os.path.join('a', 'main.tex'))

    def test_common_dir_outside_home_unchanged(self):
        # 只拦截对 '~' 的展开：normalize_location 会对任意输入调用
        # expanduser，整只 mock 掉会把绝对路径也改写成主目录。
        with mock.patch('setzer.helpers.path.os.path.expanduser',
                        side_effect=lambda p: '/home/user' if p == '~' else p):
            self.assertEqual(
                path_helpers.display_relpath(
                    '/opt/a/main.tex', '/opt'),
                os.path.join('a', 'main.tex'))


if __name__ == '__main__':
    unittest.main()
