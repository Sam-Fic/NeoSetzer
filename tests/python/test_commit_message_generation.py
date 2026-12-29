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

'''AI 生成提交信息：提示词/清洗/截断与 Git 上下文测试（不构造 GTK）。'''

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from setzer.ai_fix import agent_runner
from setzer.ai_fix.commit_message import (
    TRUNCATION_MARKER, clean_commit_message, truncate_diff)
from setzer.ai_fix.presets import (
    BUILTIN_TOOLS, build_git_message_prompt, merge_missing_builtins,
    message_template_for)
from setzer.vcs import git_repository as git_module
from setzer.vcs.git_repository import GitRepository, message_diff_args


class TruncateDiffTest(unittest.TestCase):

    @staticmethod
    def _block(name, body='+line\n' * 20):
        return 'diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n%s' % (
            name, name, name, name, body)

    def test_under_limit_is_unchanged(self):
        text = self._block('a.tex')
        self.assertEqual(truncate_diff(text, 100000), text)

    def test_keeps_whole_file_blocks(self):
        first = self._block('a.tex')
        second = self._block('b.tex')
        limit = (len(first.encode('utf-8'))
                 + len(TRUNCATION_MARKER.encode('utf-8')) + 20)
        result = truncate_diff(first + second, limit)
        self.assertIn(first.rstrip(), result)
        self.assertNotIn('b.tex', result)
        self.assertIn(TRUNCATION_MARKER, result)

    def test_first_block_too_large_cuts_at_line_boundary(self):
        text = self._block('huge.tex', body='+line\n' * 1000)
        result = truncate_diff(text, 200)
        self.assertLessEqual(len(result.encode('utf-8')), 200 + 30)
        self.assertIn(TRUNCATION_MARKER, result)
        self.assertTrue(result.startswith('diff --git a/huge.tex'))

    def test_binary_block_is_preserved(self):
        binary = ('diff --git a/x.pdf b/x.pdf\n'
                  'Binary files a/x.pdf and b/x.pdf differ\n')
        self.assertEqual(truncate_diff(binary, 1000), binary)


class CleanCommitMessageTest(unittest.TestCase):

    def test_strips_ansi_and_crlf(self):
        raw = '\x1b[32mfeat: add x\x1b[0m\r\n'
        self.assertEqual(clean_commit_message(raw), 'feat: add x')

    def test_prefers_fenced_block(self):
        raw = 'Here is the message:\n```text\nfix: y\n\nbody\n```\nDone.'
        self.assertEqual(clean_commit_message(raw), 'fix: y\n\nbody')

    def test_drops_leading_label(self):
        raw = 'Here is the commit message:\n\nfix: z'
        self.assertEqual(clean_commit_message(raw), 'fix: z')

    def test_strips_wrapping_quotes(self):
        self.assertEqual(clean_commit_message('"feat: quoted"'), 'feat: quoted')

    def test_empty_input(self):
        self.assertEqual(clean_commit_message(''), '')
        self.assertEqual(clean_commit_message(None), '')
        self.assertEqual(clean_commit_message('  \n  '), '')


class MessagePromptTest(unittest.TestCase):

    def test_contains_history_files_diff_and_rules(self):
        prompt = build_git_message_prompt(
            ['a.tex', 'b.tex'],
            untracked=['new.tex'],
            history=[{'subject': 'feat: 添加预览'},
                     {'subject': 'fix: 修复编译'}],
            diff_text='diff --git a/a.tex b/a.tex\n+hello',
            stat_text='a.tex | 1 +', cwd='/repo')
        self.assertNotIn('/repo', prompt)
        self.assertIn('feat: 添加预览', prompt)
        self.assertIn('fix: 修复编译', prompt)
        self.assertNotIn('Changed paths', prompt)
        self.assertIn('- new.tex (new file; content not shown)', prompt)
        self.assertIn('+hello', prompt)
        self.assertNotIn('a.tex | 1 +', prompt)
        self.assertIn('Return only the message', prompt)
        self.assertIn('code fences', prompt)
        self.assertIn('Match the language', prompt)
        self.assertNotIn('Current draft', prompt)

    def test_draft_appended_as_hint(self):
        prompt = build_git_message_prompt(
            ['a.tex'], diff_text='x', draft='Fix typo', cwd='/repo')
        self.assertIn("Current draft from the user", prompt)
        self.assertIn('Fix typo', prompt)

    def test_empty_diff_has_fallback(self):
        prompt = build_git_message_prompt(['a.tex'], diff_text='', cwd='/repo')
        self.assertIn('(diff unavailable)', prompt)

    def test_untracked_metadata_renders_bounded_content_and_types(self):
        prompt = build_git_message_prompt(
            ['a.tex'], untracked=['new.tex', 'img.png', 'gone.tex'],
            untracked_files=[
                {'path': 'new.tex', 'kind': 'text', 'size': 12,
                 'content': 'hello world\n', 'truncated': False},
                {'path': 'img.png', 'kind': 'binary', 'size': 2048,
                 'content': '', 'truncated': False},
                {'path': 'gone.tex', 'kind': 'missing', 'size': None,
                 'content': '', 'truncated': False},
                {'path': 'big.tex', 'kind': 'text', 'size': 99999,
                 'content': 'prefix', 'truncated': True},
                {'path': 'late.tex', 'kind': 'omitted', 'size': 123,
                 'content': '', 'truncated': True},
            ],
            diff_text='DIFF', cwd='/repo')
        self.assertIn('Untracked files (absent from the diff):', prompt)
        self.assertIn('- new.tex (new text file, 12 bytes)', prompt)
        self.assertIn('~~~text\nhello world\n~~~', prompt)
        self.assertIn('- img.png (new binary file, 2048 bytes; content omitted)', prompt)
        self.assertIn('- gone.tex (new file; content unavailable)', prompt)
        self.assertIn('- big.tex (new text file, 99999 bytes, truncated)', prompt)
        self.assertIn('prefix', prompt)
        self.assertIn('- late.tex (new file, 123 bytes; content omitted: total limit reached)',
                      prompt)
        # 元数据路径已进入文件清单时不再重复 legacy 提示
        self.assertNotIn('new.tex (new file; content not shown)', prompt)

    def test_complete_diff_omits_duplicate_file_list_and_stat(self):
        prompt = build_git_message_prompt(
            ['a.tex', 'b.tex'], history=[],
            diff_text='diff --git a/a.tex b/a.tex\n+hello',
            stat_text='a.tex | 1 +', cwd='/repo')
        self.assertNotIn('Changed paths', prompt)
        self.assertNotIn('Diffstat:', prompt)
        self.assertNotIn('- a.tex\n', prompt)

    def test_truncated_diff_keeps_scope_and_warns_against_inference(self):
        prompt = build_git_message_prompt(
            ['a.tex', 'b.tex'], history=[],
            diff_text='diff --git a/a.tex b/a.tex\n... [diff truncated]',
            stat_text='a.tex | 1 +\nb.tex | 2 +', cwd='/repo')
        self.assertIn('Changed paths (the diff may be incomplete):', prompt)
        self.assertIn('- b.tex', prompt)
        self.assertIn('Diffstat:', prompt)
        self.assertIn('summarize only visible changes', prompt)


class MessageTemplateTest(unittest.TestCase):

    def test_builtins_have_message_template(self):
        for tool in BUILTIN_TOOLS:
            self.assertIsInstance(tool.get('message_template'), list, tool['name'])
        aider = next(t for t in BUILTIN_TOOLS if t['name'] == 'aider')
        self.assertEqual(aider['message_template'], [])
        codebuddy = next(t for t in BUILTIN_TOOLS if t['name'] == 'codebuddy')
        self.assertEqual(
            codebuddy['message_template'][:5],
            ['codebuddy', '--print', '--output-format', 'text', '--tools'])
        self.assertEqual(codebuddy['message_template'][5], '')
        self.assertEqual(codebuddy['message_template'][-1], '{prompt}')

    def test_template_requires_prompt_placeholder(self):
        self.assertIsNone(message_template_for({}))
        self.assertIsNone(message_template_for({'message_template': []}))
        self.assertIsNone(message_template_for(
            {'message_template': ['tool', 'run']}))
        template = message_template_for(
            {'message_template': ['tool', 'run', '{prompt}']})
        self.assertEqual(template, ['tool', 'run', '{prompt}'])
        # 返回副本，调用方改它不能污染配置。
        template.append('extra')
        self.assertEqual(
            message_template_for(
                {'message_template': ['tool', 'run', '{prompt}']}),
            ['tool', 'run', '{prompt}'])


class MergeBuiltinFieldsTest(unittest.TestCase):

    def test_backfills_message_template_without_touching_headed(self):
        saved = [{'name': 'pi', 'executable': 'pi',
                  'headed_template': ['my-pi', '{prompt}'],
                  'builtin': True}]
        merged = merge_missing_builtins(saved)
        self.assertIsNot(merged, saved)
        pi = next(t for t in merged if t['name'] == 'pi')
        self.assertEqual(pi['headed_template'], ['my-pi', '{prompt}'])
        self.assertIn('--no-tools', pi['message_template'])
        self.assertNotIn('message_template', saved[0])

    def test_existing_empty_template_is_not_overwritten(self):
        saved = [{'name': 'pi', 'executable': 'pi',
                  'headed_template': ['pi', '{prompt}'],
                  'message_template': [], 'builtin': True}]
        merged = merge_missing_builtins(saved)
        pi = next(t for t in merged if t['name'] == 'pi')
        self.assertEqual(pi['message_template'], [])

    def test_no_change_returns_same_object(self):
        saved = [dict(t) for t in BUILTIN_TOOLS]
        self.assertIs(merge_missing_builtins(saved), saved)


class MessageDiffArgsTest(unittest.TestCase):

    def test_staged_uses_cached(self):
        args = message_diff_args(['a.tex'], staged_only=True)
        self.assertEqual(args[:2], ['diff', '--cached'])
        self.assertIn('--no-ext-diff', args)
        self.assertIn('--no-textconv', args)
        self.assertEqual(args[-1], 'a.tex')

    def test_all_uses_head_and_stat(self):
        args = message_diff_args(['a.tex'], staged_only=False, stat=True)
        self.assertEqual(args[:2], ['diff', 'HEAD'])
        self.assertIn('--stat', args)


class MessageContextTest(unittest.TestCase):

    def _repo(self):
        repo = object.__new__(GitRepository)
        repo.root = '/repo'
        repo.state = {
            'changed_files': [
                {'path': 'a.tex', 'untracked': False},
                {'path': 'new.tex', 'untracked': True},
                {'path': 'outside.tex', 'untracked': True},
            ],
            'history': [{'subject': 'feat: x'}],
        }
        return repo

    def test_returns_diff_stat_untracked_and_history(self):
        repo = self._repo()
        with mock.patch('setzer.vcs.git_repository.run_git') as run_git:
            run_git.side_effect = [(0, 'DIFF'), (0, 'STAT')]
            context = repo.message_context(
                ['a.tex', 'new.tex'], staged_only=False)
        self.assertEqual(context['diff'], 'DIFF')
        self.assertEqual(context['stat'], 'STAT')
        self.assertEqual(context['untracked'], ['new.tex'])
        self.assertEqual(context['history'], [{'subject': 'feat: x'}])
        self.assertIsNone(context['error'])
        first_args = run_git.call_args_list[0].args[0]
        self.assertEqual(first_args[:2], ['diff', 'HEAD'])

    def test_staged_only_excludes_untracked_outside_scope(self):
        repo = self._repo()
        with mock.patch('setzer.vcs.git_repository.run_git') as run_git:
            run_git.side_effect = [(0, ''), (0, '')]
            context = repo.message_context(['a.tex'], staged_only=True)
        self.assertEqual(context['untracked'], [])
        self.assertEqual(run_git.call_args_list[0].args[0][:2],
                         ['diff', '--cached'])

    def test_missing_head_falls_back_to_index(self):
        repo = self._repo()
        with mock.patch('setzer.vcs.git_repository.run_git') as run_git:
            run_git.side_effect = [
                (128, "fatal: ambiguous argument 'HEAD': unknown revision"),
                (0, 'DIFF'), (0, 'STAT')]
            context = repo.message_context(['a.tex'], staged_only=False)
        self.assertIsNone(context['error'])
        self.assertEqual(context['diff'], 'DIFF')
        self.assertEqual(run_git.call_args_list[1].args[0][:2],
                         ['diff', '--cached'])

    def test_diff_failure_is_reported(self):
        repo = self._repo()
        with mock.patch('setzer.vcs.git_repository.run_git') as run_git:
            run_git.return_value = (1, 'fatal: bad revision')
            context = repo.message_context(['a.tex'], staged_only=False)
        self.assertEqual(context['diff'], '')
        self.assertIn('fatal: bad revision', context['error'])
        self.assertEqual(run_git.call_count, 1)

    def test_cancel_event_is_passed_to_all_git_reads(self):
        repo = self._repo()
        event = threading.Event()
        with mock.patch('setzer.vcs.git_repository.run_git') as run_git:
            run_git.side_effect = [(0, 'DIFF'), (0, 'STAT')]
            context = repo.message_context(
                ['a.tex'], staged_only=True, cancel_event=event)
        self.assertIsNone(context['error'])
        self.assertEqual(run_git.call_count, 2)
        for call in run_git.call_args_list:
            self.assertIs(call.kwargs['cancel_event'], event)

    def test_cancelled_diff_stops_before_stat(self):
        repo = self._repo()
        event = threading.Event()

        def cancel_during_diff(*_args, **kwargs):
            self.assertIs(kwargs['cancel_event'], event)
            event.set()
            return (None, '')

        with mock.patch('setzer.vcs.git_repository.run_git',
                        side_effect=cancel_during_diff) as run_git:
            context = repo.message_context(
                ['a.tex'], staged_only=True, cancel_event=event)
        self.assertTrue(context['cancelled'])
        self.assertEqual(run_git.call_count, 1)

    def test_run_git_without_event_keeps_subprocess_run_path(self):
        completed = subprocess.CompletedProcess(
            ['git'], 0, stdout=b'DIFF', stderr=b'')
        with mock.patch('setzer.vcs.git_repository.sandbox.host_command',
                        return_value=['git']), \
                mock.patch('setzer.vcs.git_repository.subprocess.run',
                           return_value=completed) as run, \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group') as popen:
            code, output = git_module.run_git(['diff'], '/repo')

        self.assertEqual((code, output), (0, 'DIFF'))
        run.assert_called_once()
        popen.assert_not_called()

    def test_run_git_passes_literal_pathspecs_on_command_line(self):
        # GIT_LITERAL_PATHSPECS 环境变量传不到 flatpak-spawn --host 的宿主
        # 进程，必须同时用 git 全局选项钉住 ch[1].tex 这类文件名。
        completed = subprocess.CompletedProcess(
            ['git'], 0, stdout=b'', stderr=b'')
        def fake_host_command(name, args=()):
            return [name] + list(args)

        with mock.patch('setzer.vcs.git_repository.sandbox.host_command',
                        side_effect=fake_host_command) as host_cmd, \
                mock.patch('setzer.vcs.git_repository.subprocess.run',
                           return_value=completed):
            git_module.run_git(['diff', '--', 'ch[1].tex'], '/repo')

        git_args = host_cmd.call_args.args[1]
        self.assertIn('--literal-pathspecs', git_args)
        self.assertLess(git_args.index('--literal-pathspecs'),
                        git_args.index('diff'))

    def test_cancellable_run_git_timeout_terminates_process(self):
        event = threading.Event()
        process = mock.Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('git', 0.2)
        clock = mock.Mock(side_effect=[0.0, 0.1, 1.1])
        terminate = mock.Mock()
        with mock.patch('setzer.vcs.git_repository.sandbox.host_command',
                        return_value=['git']), \
                mock.patch.object(git_module.time, 'monotonic',
                                  side_effect=clock), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           return_value=process), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree',
                           side_effect=terminate):
            code, output = git_module.run_git(
                ['diff'], '/repo', timeout=1, cancel_event=event)

        self.assertIsNone(code)
        self.assertEqual(output, '')
        terminate.assert_called_once_with(process)

    def test_cancellable_run_git_terminates_and_reaps_process(self):
        event = threading.Event()
        process = mock.Mock()

        def communicate(**_kwargs):
            if process.communicate.call_count == 1:
                event.set()
                raise subprocess.TimeoutExpired('git', 0.2)
            return ('', '')

        process.communicate.side_effect = communicate
        terminate = mock.Mock()
        with mock.patch('setzer.vcs.git_repository.sandbox.host_command',
                        return_value=['git']), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           return_value=process), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree',
                           side_effect=terminate):
            code, output = git_module.run_git(
                ['diff'], '/repo', cancel_event=event)

        self.assertIsNone(code)
        self.assertEqual(output, '')
        terminate.assert_called_once_with(process)
        self.assertEqual(process.communicate.call_count, 2)

    def test_untracked_files_include_bounded_content_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'new.tex'), 'w', encoding='utf-8') as f:
                f.write('alpha\n')
            with open(os.path.join(tmp, 'blob.bin'), 'wb') as f:
                f.write(b'\x00\x01\x02')
            with open(os.path.join(tmp, 'big.tex'), 'w', encoding='utf-8') as f:
                f.write('x' * 40)
            repo = object.__new__(GitRepository)
            repo.root = tmp
            repo.state = {
                'changed_files': [
                    {'path': 'a.tex', 'untracked': False},
                    {'path': 'new.tex', 'untracked': True},
                    {'path': 'blob.bin', 'untracked': True},
                    {'path': 'big.tex', 'untracked': True},
                    {'path': 'gone.tex', 'untracked': True},
                ],
                'history': [],
            }
            with mock.patch('setzer.vcs.git_repository.run_git') as run_git, \
                    mock.patch('setzer.vcs.git_repository.UNTRACKED_CONTENT_LIMIT', 6), \
                    mock.patch('setzer.vcs.git_repository.UNTRACKED_TOTAL_LIMIT', 8):
                run_git.side_effect = [(0, 'DIFF'), (0, 'STAT')]
                context = repo.message_context(
                    ['a.tex', 'new.tex', 'blob.bin', 'big.tex', 'gone.tex'],
                    staged_only=False)
        self.assertEqual(context['untracked'],
                         ['new.tex', 'blob.bin', 'big.tex', 'gone.tex'])
        by_path = {item['path']: item for item in context['untracked_files']}
        self.assertEqual(by_path['new.tex']['kind'], 'text')
        self.assertEqual(by_path['new.tex']['content'], 'alpha\n')
        self.assertEqual(by_path['new.tex']['size'], 6)
        self.assertFalse(by_path['new.tex']['truncated'])
        self.assertEqual(by_path['blob.bin']['kind'], 'binary')
        self.assertEqual(by_path['blob.bin']['content'], '')
        self.assertEqual(by_path['big.tex']['kind'], 'text')
        self.assertTrue(by_path['big.tex']['truncated'])
        self.assertEqual(by_path['big.tex']['content'], 'xx')
        self.assertEqual(by_path['gone.tex']['kind'], 'missing')
        self.assertIsNone(by_path['gone.tex']['size'])

    def test_untracked_total_budget_marks_remaining_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'a.tex'), 'w', encoding='utf-8') as f:
                f.write('abcdef')
            with open(os.path.join(tmp, 'b.tex'), 'w', encoding='utf-8') as f:
                f.write('12345')
            repo = object.__new__(GitRepository)
            repo.root = tmp
            repo.state = {
                'changed_files': [
                    {'path': 'a.tex', 'untracked': True},
                    {'path': 'b.tex', 'untracked': True},
                ],
                'history': [],
            }
            with mock.patch('setzer.vcs.git_repository.run_git') as run_git, \
                    mock.patch('setzer.vcs.git_repository.UNTRACKED_CONTENT_LIMIT', 6), \
                    mock.patch('setzer.vcs.git_repository.UNTRACKED_TOTAL_LIMIT', 6):
                run_git.side_effect = [(0, 'DIFF'), (0, 'STAT')]
                context = repo.message_context(['a.tex', 'b.tex'], staged_only=False)
        by_path = {item['path']: item for item in context['untracked_files']}
        self.assertEqual(by_path['a.tex']['content'], 'abcdef')
        self.assertEqual(by_path['b.tex']['kind'], 'omitted')
        self.assertEqual(by_path['b.tex']['size'], 5)
        self.assertEqual(by_path['b.tex']['content'], '')

    def test_untracked_path_outside_repo_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = os.path.join(os.path.dirname(tmp), 'outside-ai-test.txt')
            with open(outside, 'w', encoding='utf-8') as f:
                f.write('secret')
            self.addCleanup(lambda: os.path.exists(outside) and os.remove(outside))
            repo = object.__new__(GitRepository)
            repo.root = os.path.join(tmp, 'sub')
            os.makedirs(repo.root)
            from setzer.vcs.git_repository import _read_untracked_context
            entry = _read_untracked_context(repo.root, '../outside-ai-test.txt', 100)
        self.assertEqual(entry['kind'], 'unavailable')
        self.assertEqual(entry['content'], '')


class RunOnceTest(unittest.TestCase):

    TOOL = {
        'name': 'pi',
        'executable': 'pi',
        'message_template': ['pi', '--print', '{prompt}'],
    }

    def _run(self, returncode=0, stdout='feat: x\n', stderr=''):
        process = mock.Mock()
        process.returncode = returncode
        process.communicate.return_value = (stdout, stderr)
        with mock.patch.object(
                agent_runner, '_which_on_host', return_value='/usr/bin/pi'), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           return_value=process) as popen, \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree'):
            result = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', timeout=5)
        return result, popen, process

    def test_builds_argv_from_resolved_executable(self):
        result, popen, _process = self._run()
        self.assertEqual(result, (True, 'feat: x\n', None))
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], '/usr/bin/pi')
        self.assertEqual(argv[1:3], ['--print', 'PROMPT'])
        self.assertEqual(popen.call_args.kwargs['cwd'], '/repo')

    def test_nonzero_exit_reports_clean_stderr(self):
        result, _popen, _process = self._run(
            returncode=2, stdout='', stderr='\x1b[31mboom\x1b[0m')
        ok, _stdout, error = result
        self.assertFalse(ok)
        self.assertEqual(error, 'boom')

    def test_empty_output_is_failure(self):
        result, _popen, _process = self._run(stdout='  \n')
        ok, _stdout, error = result
        self.assertFalse(ok)
        self.assertIn('no output', error)

    def test_template_without_prompt_is_rejected(self):
        ok, _stdout, error = agent_runner.run_once(
            {'name': 'x', 'executable': 'x',
             'message_template': ['x', 'run']}, 'PROMPT', '/repo')
        self.assertFalse(ok)
        self.assertIn('cannot generate', error)

    def test_missing_executable_is_rejected(self):
        with mock.patch.object(agent_runner, '_which_on_host',
                               return_value=None):
            ok, _stdout, error = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo')
        self.assertFalse(ok)
        self.assertIn('not available', error)

    def test_pre_cancelled_event_does_not_start_process(self):
        event = threading.Event()
        event.set()
        with mock.patch.object(agent_runner, '_which_on_host') as which, \
                mock.patch('subprocess.Popen') as popen:
            ok, stdout, error = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', cancel_event=event)
        self.assertFalse(ok)
        self.assertEqual((stdout, error), ('', ''))
        which.assert_not_called()
        popen.assert_not_called()

    def test_cancel_during_render_prevents_process_start(self):
        event = threading.Event()

        def cancel_after_render(*_args):
            event.set()
            return ['/usr/bin/pi', '--print', 'PROMPT']

        with mock.patch.object(
                agent_runner, '_which_on_host', return_value='/usr/bin/pi'), \
                mock.patch.object(agent_runner, 'render_template',
                                  side_effect=cancel_after_render), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group') as popen:
            ok, stdout, error = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', cancel_event=event)

        self.assertFalse(ok)
        self.assertEqual((stdout, error), ('', ''))
        popen.assert_not_called()

    def test_cancel_during_popen_is_handled_by_first_wait_check(self):
        event = threading.Event()
        process = mock.Mock()
        process.communicate.return_value = ('', '')

        def start_process(*_args, **_kwargs):
            event.set()
            return process

        terminate = mock.Mock()
        with mock.patch.object(
                agent_runner, '_which_on_host', return_value='/usr/bin/pi'), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           side_effect=start_process), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree',
                           side_effect=terminate):
            ok, _stdout, error = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', cancel_event=event)

        self.assertFalse(ok)
        self.assertEqual(error, '')
        terminate.assert_called_once_with(process)
        process.communicate.assert_called_once_with(timeout=5)

    def test_cancel_terminates_only_current_process_tree(self):
        event = threading.Event()
        process = mock.Mock()
        calls = []

        def communicate(**_kwargs):
            calls.append(True)
            if len(calls) == 1:
                # 模拟用户在第一次等待期间请求取消。
                event.set()
                raise subprocess.TimeoutExpired('pi', 0.2)
            return ('partial output', '')

        process.communicate.side_effect = communicate
        terminate = mock.Mock()
        with mock.patch.object(
                agent_runner, '_which_on_host', return_value='/usr/bin/pi'), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           return_value=process), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree',
                           side_effect=terminate):
            result = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', timeout=5,
                cancel_event=event)

        self.assertFalse(result[0])
        self.assertEqual(result[2], '')
        self.assertEqual(len(calls), 2)
        terminate.assert_called_once_with(process)

    def test_timeout_remains_total_deadline_across_polls(self):
        process = mock.Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('pi', 0.2)
        clock = mock.Mock(side_effect=[0.0, 0.1, 1.1])
        terminate = mock.Mock()
        with mock.patch.object(
                agent_runner, '_which_on_host', return_value='/usr/bin/pi'), \
                mock.patch.object(agent_runner.time, 'monotonic',
                                  side_effect=clock), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.popen_group',
                           return_value=process), \
                mock.patch('setzer.document.build_system.builder.'
                           'builder_build.terminate_process_tree',
                           side_effect=terminate):
            ok, _stdout, error = agent_runner.run_once(
                dict(self.TOOL), 'PROMPT', '/repo', timeout=1)

        self.assertFalse(ok)
        self.assertIn('did not finish in time', error)
        terminate.assert_called_once_with(process)


if __name__ == '__main__':
    unittest.main()