#!/usr/bin/env python3
# coding: utf-8

import os
import tempfile
import unittest
from unittest import mock

from setzer.project.search_replace import (
    ProjectSearchReplace,
    MAX_SOURCE_BYTES,
)


class ProjectSearchReplaceTest(unittest.TestCase):

    def _write(self, root, relative, text):
        filename = os.path.join(root, relative)
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        with open(filename, 'w', encoding='utf-8') as file:
            file.write(text)
        return filename

    def test_searches_project_text_files_and_creates_preview(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', '\\input{chapter}\nTarget term\n')
            chapter = self._write(project, 'chapter.tex', 'target Term\n')
            self._write(project, 'notes.txt', 'target is not a project text extension')
            search = ProjectSearchReplace(main, project)
            matches = search.search('target')
            self.assertEqual([(os.path.basename(match.filename), match.line)
                              for match in matches], [('chapter.tex', 1), ('main.tex', 2)])
            plan = search.create_replacement_plan('target', 'replacement')
            self.assertEqual(plan.replacement_count, 2)
            self.assertEqual([os.path.basename(file.filename) for file in plan.files],
                             ['chapter.tex', 'main.tex'])
            changed = plan.apply()
            self.assertEqual(set(changed.changed), {chapter, main})
            with open(chapter, encoding='utf-8') as file:
                self.assertIn('replacement', file.read())

    def test_replacement_preserves_file_mode(self):
        # 项目级替换曾经用 mkstemp 直接换掉文件，把共享工程里的 0664 降成 0600。
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'Target term\n')
            os.chmod(main, 0o640)
            plan = ProjectSearchReplace(main, project).create_replacement_plan(
                'Target', 'Replacement')
            plan.apply()
            self.assertEqual(os.stat(main).st_mode & 0o777, 0o640)

    def test_respects_word_matching_and_open_buffer_blocks(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'cat category cat\n')
            search = ProjectSearchReplace(main, project)
            self.assertEqual(len(search.search('cat', whole_word=True)), 2)
            plan = search.create_replacement_plan('cat', 'dog',
                                                  whole_word=True,
                                                  blocked_files=(main,))
            self.assertEqual(plan.replacement_count, 0)
            self.assertEqual(plan.blocked_files, (main,))
            with self.assertRaises(ValueError):
                plan.apply()

    def test_blocks_only_modified_files_with_replacements(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            main = self._write(project, 'main.tex', 'target')
            unchanged = self._write(project, 'notes.tex', 'no matching text')
            unrelated = self._write(parent, 'unrelated.tex', 'target')
            search = ProjectSearchReplace(main, project)

            plan = search.create_replacement_plan(
                'target', 'replacement', blocked_files=(unrelated, unchanged))
            self.assertEqual(plan.blocked_files, ())
            self.assertEqual(plan.replacement_count, 1)
            self.assertEqual([item.filename for item in plan.files], [main])

            blocked_plan = search.create_replacement_plan(
                'target', 'replacement', blocked_files=(main, unrelated))
            self.assertEqual(blocked_plan.blocked_files, (main,))
            self.assertEqual(blocked_plan.replacement_count, 0)
            self.assertEqual(blocked_plan.files, ())

    def test_reports_lines_and_previews_for_many_and_multiline_matches(self):
        with tempfile.TemporaryDirectory() as project:
            long_line = 'target ' * 100
            text = 'first\n' + long_line + '\nlast target\n'
            main = self._write(project, 'main.tex', text)
            search = ProjectSearchReplace(main, project)

            matches = search.search('target')
            self.assertEqual(len(matches), 101)
            self.assertEqual([match.line for match in matches[:3]], [2, 2, 2])
            self.assertEqual(matches[-1].line, 3)
            self.assertTrue(all('\n' not in match.preview
                                for match in matches[:-1]))
            self.assertEqual(matches[0].column, 0)
            self.assertEqual(matches[1].column, 7)

            multiline = search.search(r'first\n.*?target', regex=True)
            self.assertEqual(len(multiline), 1)
            self.assertEqual(multiline[0].line, 1)
            self.assertEqual(multiline[0].column, 0)
            self.assertEqual(multiline[0].preview, 'first\n' + long_line)

    def test_ignores_zero_length_regex_matches_in_preview_and_plan(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'abc')
            search = ProjectSearchReplace(main, project)

            self.assertEqual(search.search(r'(?=b)', regex=True), ())
            plan = search.create_replacement_plan(r'(?=b)', 'X', regex=True)
            self.assertEqual(plan.replacement_count, 0)
            self.assertEqual(plan.files, ())

    def test_replacement_refuses_changed_file_after_preview(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'alpha alpha\n')
            plan = ProjectSearchReplace(main, project).create_replacement_plan(
                'alpha', 'beta')
            self._write(project, 'main.tex', 'alpha changed after preview\n')
            with self.assertRaises(ValueError):
                plan.apply()
            with open(main, encoding='utf-8') as file:
                self.assertIn('changed after preview', file.read())

    def test_partial_write_failure_reports_changed_and_remaining_files(self):
        with tempfile.TemporaryDirectory() as project:
            first = self._write(project, 'a.tex', 'target\n')
            second = self._write(project, 'b.tex', 'target\n')
            plan = ProjectSearchReplace(first, project).create_replacement_plan(
                'target', 'done')
            from setzer.project import search_replace as module
            original_write = module.atomic_write_user_file

            def failing_write(filename, data):
                if filename == second:
                    raise OSError('disk full')
                original_write(filename, data)

            with mock.patch.object(
                    module, 'atomic_write_user_file', side_effect=failing_write):
                result = plan.apply()

            self.assertEqual(result.changed, (first,))
            self.assertEqual(result.failed_count, 1)
            self.assertEqual(result.failures[0].filename, second)
            self.assertIn('disk full', result.failures[0].error)
            with open(second, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'target\n')

            remaining = plan.without_files(result.changed)
            self.assertEqual([item.filename for item in remaining.files], [second])
            retry = remaining.apply()
            self.assertEqual(retry.changed, (second,))
            self.assertEqual(retry.failures, ())
            with open(second, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'done\n')

    def test_invalid_regex_exposes_syntax_error_for_the_dialog(self):
        search = ProjectSearchReplace('/tmp/main.tex', '/tmp')
        error = search.pattern_error('(', regex=True)
        self.assertIsNotNone(error)
        self.assertIn('missing', error.msg)
        self.assertIsNone(search.pattern_error('(', regex=False))
        self.assertIsNone(search.pattern_error('', regex=True))

    def test_ignores_external_and_build_directories(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            main = self._write(project, 'main.tex', '\\input{../outside}\ntarget\n')
            self._write(project, 'build/generated.tex', 'target')
            outside = self._write(parent, 'outside.tex', 'target')
            matches = ProjectSearchReplace(main, project).search('target')
            self.assertEqual([match.filename for match in matches], [main])
            self.assertNotIn(outside, [match.filename for match in matches])

    def test_ignores_project_symlink_to_external_text_file(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            main = self._write(project, 'main.tex', 'inside target')
            outside = self._write(parent, 'outside.tex', 'outside target')
            linked = os.path.join(project, 'linked.tex')
            os.symlink(outside, linked)

            search = ProjectSearchReplace(main, project)
            matches = search.search('target')
            plan = search.create_replacement_plan('target', 'replacement')

            self.assertEqual([match.filename for match in matches], [main])
            self.assertEqual([file.filename for file in plan.files], [main])
            self.assertNotIn(linked, [match.filename for match in matches])
            self.assertNotIn(linked, [file.filename for file in plan.files])
            with open(outside, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'outside target')

    def test_reports_files_that_cannot_be_searched(self):
        # 非 UTF-8 / 超大文件原本被静默跳过：预览必须能说明哪些文件没搜到。
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'target\n')
            latin1 = os.path.join(project, 'latin1.tex')
            with open(latin1, 'wb') as file:
                file.write(b'target caf\xe9\n')
            oversized = os.path.join(project, 'huge.tex')
            with open(oversized, 'wb') as file:
                file.write(b'x' * (MAX_SOURCE_BYTES + 1))

            skipped = dict(ProjectSearchReplace(main, project).unsearchable_files())

            self.assertEqual(skipped.get(latin1), 'not_utf8')
            self.assertEqual(skipped.get(oversized), 'too_large')
            self.assertNotIn(main, skipped)


if __name__ == '__main__':
    unittest.main()
