#!/usr/bin/env python3
# coding: utf-8

import ast
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from setzer.project.search_replace import (
    ProjectSearchReplace,
    ReplacementApplyResult,
    ReplacementFailure,
    MAX_SOURCE_BYTES,
)


def load_dialog_method(method_name, namespace):
    source = (Path(__file__).resolve().parents[2]
              / 'setzer/dialogs/project_search_replace.py')
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'ProjectSearchReplaceDialog')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef)
              and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]),
                 str(source), 'exec'), namespace)
    return namespace[method_name]


class ProjectSearchReplaceDialogTest(unittest.TestCase):

    def setUp(self):
        self.ns = {'Adw': mock.Mock(), 'os': os, '_': lambda text: text}
        self.dialog = SimpleNamespace(
            _undo_plan=None,
            _undo_filenames=(),
            _plan_is_current=lambda: True,
            _skipped_files=(),
            preview_buffer=mock.Mock(),
            apply_button=mock.Mock(),
            _invalidate_plan=mock.Mock(),
            _show_toast=mock.Mock(),
            _reload_open_unchanged_documents=mock.Mock(),
            _on_undo_clicked=mock.Mock(),
            _on_confirmation=mock.Mock(),
            workspace=SimpleNamespace(open_documents=()),
            main_window=SimpleNamespace(toast_overlay=mock.Mock()),
            dialog=mock.Mock(),
            toast_overlay=mock.Mock())
        self.dialog.dialog.get_mapped.return_value = True

    def test_partial_apply_accumulates_undo_targets(self):
        record = load_dialog_method(
            '_record_applied_for_undo', self.ns)
        first_plan = mock.Mock()
        retry_plan = mock.Mock()

        self.assertEqual(
            record(self.dialog, first_plan, ('a.tex',)),
            (first_plan, ('a.tex',)))
        self.assertEqual(
            record(self.dialog, retry_plan, ('b.tex',)),
            (first_plan, ('a.tex', 'b.tex')))
        # 重试全部失败时仍保留此前已改文件，界面才能继续提供撤销。
        self.assertEqual(
            record(self.dialog, retry_plan, ()),
            (first_plan, ('a.tex', 'b.tex')))

    def test_undo_restores_files_and_reloads_unchanged_documents(self):
        undo = load_dialog_method('_on_undo_clicked', self.ns)
        self.dialog.workspace = SimpleNamespace(open_documents=(
            SimpleNamespace(get_filename=lambda: 'a.tex',
                            source_buffer=SimpleNamespace(
                                get_modified=lambda: False)),))
        plan = mock.Mock()
        plan.undo.return_value = ReplacementApplyResult(('a.tex',), ())

        undo(self.dialog, None, plan, ('a.tex',))

        plan.undo.assert_called_once_with(('a.tex',))
        self.dialog._reload_open_unchanged_documents.assert_called_once_with(
            ('a.tex',))
        self.dialog._show_toast.assert_called_once_with('Restored 1 file(s)')

    def test_undo_skips_when_an_affected_file_has_unsaved_changes(self):
        undo = load_dialog_method('_on_undo_clicked', self.ns)
        self.dialog.workspace = SimpleNamespace(open_documents=(
            SimpleNamespace(get_filename=lambda: 'a.tex',
                            source_buffer=SimpleNamespace(
                                get_modified=lambda: True)),))
        plan = mock.Mock()

        undo(self.dialog, None, plan, ('a.tex',))

        plan.undo.assert_not_called()
        self.dialog._reload_open_unchanged_documents.assert_not_called()
        message = self.dialog._show_toast.call_args[0][0]
        self.assertIn('unsaved changes', message)

    def test_undo_reports_external_changes_without_reloading(self):
        undo = load_dialog_method('_on_undo_clicked', self.ns)
        plan = mock.Mock()
        plan.undo.side_effect = ValueError('changed')

        undo(self.dialog, None, plan, ('a.tex',))

        self.dialog._reload_open_unchanged_documents.assert_not_called()
        message = self.dialog._show_toast.call_args[0][0]
        self.assertIn('changed after the replacement', message)

    def test_undo_reports_partial_failure(self):
        undo = load_dialog_method('_on_undo_clicked', self.ns)
        plan = mock.Mock()
        plan.undo.return_value = ReplacementApplyResult(
            ('a.tex',), (ReplacementFailure('b.tex', 'disk full'),))

        undo(self.dialog, None, plan, ('a.tex', 'b.tex'))

        self.dialog._show_toast.assert_called_once_with(
            'Restored 1 file(s); 1 failed')

    def test_undo_toast_prefers_dialog_or_falls_back_to_main_window(self):
        show = load_dialog_method('_show_undo_toast', self.ns)
        toast = self.ns['Adw'].Toast.new.return_value
        plan = mock.Mock()

        show(self.dialog, plan, ('a.tex',), 'Done')
        self.dialog.toast_overlay.add_toast.assert_called_once_with(toast)
        toast.set_button_label.assert_called_with('Undo')
        self.assertEqual(toast.connect.call_args[0][0], 'button-clicked')
        self.assertEqual(toast.connect.call_args[0][2:], (plan, ('a.tex',)))

        toast.reset_mock()
        show(self.dialog, plan, ('a.tex',), 'Done', prefer_dialog=False)
        self.dialog.main_window.toast_overlay.add_toast.assert_called_once_with(
            toast)

    def test_apply_confirmation_states_scan_scope_and_skipped_count(self):
        apply = load_dialog_method('_on_apply', self.ns)
        self.dialog.plan = SimpleNamespace(
            files=('a.tex',),
            blocked_files=(),
            search_text='old',
            replacement_text='new',
            replacement_count=1)
        confirm = self.ns['Adw'].AlertDialog.new

        apply(self.dialog)
        body = confirm.call_args[0][1]
        self.assertIn('Only readable UTF-8 text files', body)

        confirm.reset_mock()
        self.dialog._skipped_files = (('latin1.tex', 'not_utf8'),
                                      ('huge.tex', 'too_large'))
        apply(self.dialog)
        body = confirm.call_args[0][1]
        self.assertIn('2 file(s) were skipped', body)
        self.assertIn('will be left unchanged', body)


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

    def test_literal_replacement_keeps_latex_backslashes_verbatim(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'cat and cat\n')
            search = ProjectSearchReplace(main, project)
            replacement = r'\textbf{x}'
            self.assertIsNone(search.replacement_error('cat', replacement))
            plan = search.create_replacement_plan('cat', replacement)
            self.assertEqual(plan.replacement_count, 2)
            plan.apply()
            with open(main, encoding='utf-8') as file:
                self.assertEqual(
                    file.read(), '\\textbf{x} and \\textbf{x}\n')

    def test_regex_replacement_still_validates_and_expands_groups(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'cat\n')
            search = ProjectSearchReplace(main, project)
            self.assertIsNotNone(search.replacement_error(
                'cat', r'\label{x}', regex=True))
            plan = search.create_replacement_plan(
                r'(cat)', r'\1\1', regex=True)
            self.assertEqual(plan.replacement_count, 1)
            plan.apply()
            with open(main, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'catcat\n')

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

    def test_whole_word_regex_groups_alternation_expression(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', 'foobar\nfoo\nbar\n')
            search = ProjectSearchReplace(main, project)

            matches = search.search(
                'foo|bar', regex=True, whole_word=True)
            self.assertEqual(
                [match.matched_text for match in matches], ['foo', 'bar'])

            plan = search.create_replacement_plan(
                'foo|bar', 'X', regex=True, whole_word=True)
            result = plan.apply()
            self.assertEqual(result.changed, (main,))
            with open(main, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'foobar\nX\nX\n')

    def test_undo_restores_applied_files(self):
        with tempfile.TemporaryDirectory() as project:
            first = self._write(project, 'a.tex', 'target\n')
            second = self._write(project, 'b.tex', 'target\n')
            plan = ProjectSearchReplace(first, project).create_replacement_plan(
                'target', 'done')
            applied = plan.apply()

            restored = plan.undo(applied.changed)

            self.assertEqual(set(restored.changed), {first, second})
            self.assertEqual(restored.failures, ())
            with open(first, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'target\n')
            with open(second, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'target\n')

    def test_undo_refuses_when_file_changed_after_replacement(self):
        with tempfile.TemporaryDirectory() as project:
            first = self._write(project, 'a.tex', 'target\n')
            second = self._write(project, 'b.tex', 'target\n')
            plan = ProjectSearchReplace(first, project).create_replacement_plan(
                'target', 'done')
            applied = plan.apply()
            self._write(project, 'a.tex', 'manual edit after replace\n')

            with self.assertRaises(ValueError):
                plan.undo(applied.changed)

            # 预检在写任何文件之前完成：第二份不能先被恢复成半套状态。
            with open(first, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'manual edit after replace\n')
            with open(second, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'done\n')

    def test_undo_can_restore_only_a_partial_apply_subset(self):
        with tempfile.TemporaryDirectory() as project:
            first = self._write(project, 'a.tex', 'target\n')
            second = self._write(project, 'b.tex', 'target\n')
            plan = ProjectSearchReplace(first, project).create_replacement_plan(
                'target', 'done')
            plan.apply()
            self._write(project, 'b.tex', 'later external edit\n')

            restored = plan.undo((first,))

            self.assertEqual(restored.changed, (first,))
            with open(first, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'target\n')
            with open(second, encoding='utf-8') as file:
                self.assertEqual(file.read(), 'later external edit\n')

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

    def test_ignores_phitex_snapshot_directories(self):
        # PhiTeX 把源码原样复制进 .phitex/compare/...，这些快照不是用户源码：
        # 一起搜会让同一处文本重复命中，批量替换还会改写快照、毁掉 compare 基线。
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', '\\input{chapters/intro}\ntarget\n')
            chapter = self._write(project, 'chapters/intro.tex', 'target\n')
            snapshot = self._write(
                project, '.phitex/compare/tex/main.tex', 'target\n')
            nested = self._write(
                project, 'chapters/.phitex/compare/intro.tex', 'target\n')

            search = ProjectSearchReplace(main, project)
            matches = search.search('target')
            plan = search.create_replacement_plan('target', 'replacement')

            self.assertEqual([match.filename for match in matches], [chapter, main])
            self.assertEqual([file.filename for file in plan.files], [chapter, main])
            self.assertEqual(plan.replacement_count, 2)
            plan.apply()
            for path in (snapshot, nested):
                with open(path, encoding='utf-8') as file:
                    self.assertEqual(file.read(), 'target\n')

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
