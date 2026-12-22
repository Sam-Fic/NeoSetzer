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

'''GitRepository 纯解析函数的单元测试（不执行任何 git 子进程）。'''

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from setzer.vcs import git_repository as git_module
from setzer.vcs.git_repository import (
    GitRepository,
    parse_status_porcelain,
    parse_log_history,
    parse_num_diff,
    classify_git_error,
    entry_index_paths,
    is_staged_status,
    DIFF_CHANGED_LIMIT,
)


class TestParseStatusPorcelain(unittest.TestCase):

    def test_branch_with_upstream_and_counts(self):
        output = (
            '## main...origin/main [ahead 2, behind 3]\n'
            ' M document.tex\n'
            '?? output.log\n'
        )
        branch, upstream, ahead, behind, files = parse_status_porcelain(output)
        assert branch == 'main'
        assert upstream == 'origin/main'
        assert ahead == 2
        assert behind == 3
        assert files == [
            {'status': ' M', 'path': 'document.tex', 'untracked': False},
            {'status': '??', 'path': 'output.log', 'untracked': True},
        ]

    def test_branch_without_upstream(self):
        branch, upstream, ahead, behind, files = parse_status_porcelain('## feature\n')
        assert branch == 'feature'
        assert upstream is None
        assert ahead == 0 and behind == 0
        assert files == []

    def test_no_commits_yet(self):
        branch, *_ = parse_status_porcelain('## No commits yet on main\n')
        assert branch == 'main'

    def test_rename_shows_new_path(self):
        _, _, _, _, files = parse_status_porcelain('R  old.tex -> new.tex\n')
        assert files[0]['path'] == 'new.tex'
        assert files[0]['untracked'] is False

    def test_empty_output(self):
        branch, upstream, ahead, behind, files = parse_status_porcelain('')
        assert branch is None
        assert upstream is None
        assert files == []

    def test_z_paths_are_not_unescaped_or_split_by_newline(self):
        output = (
            '## main\x00'
            ' M "quoted".tex\x00'
            '?? line\nbreak.tex\x00'
            '?? snowman-☃.tex\x00'
        )
        _, _, _, _, files = parse_status_porcelain(output)
        self.assertEqual([entry['path'] for entry in files], [
            '"quoted".tex', 'line\nbreak.tex', 'snowman-☃.tex'])

    def test_z_rename_keeps_old_and_new_paths(self):
        # 文档约定：to 字段在前，from 字段在后，均以 NUL 分隔。
        output = '## main\x00R  new dir/a.tex\x00old dir/a.tex\x00 M other.tex\x00'
        _, _, _, _, files = parse_status_porcelain(output)
        self.assertEqual(files[0]['path'], 'new dir/a.tex')
        self.assertEqual(files[0]['index_path'], 'old dir/a.tex')
        self.assertEqual(entry_index_paths(files[0]),
                         ['old dir/a.tex', 'new dir/a.tex'])
        # 重命名的额外字段不能吞掉紧随其后的普通状态记录。
        self.assertEqual(files[1]['path'], 'other.tex')

    def test_detached_head_is_not_a_branch_name(self):
        branch, upstream, ahead, behind, _files = parse_status_porcelain(
            '## HEAD (no branch)\x00')
        self.assertIsNone(branch)
        self.assertIsNone(upstream)


class TestCommitWorker(unittest.TestCase):

    def _repository(self):
        repo = GitRepository.__new__(GitRepository)
        repo.root = '/tmp/repo'
        return repo

    def test_staged_commit_does_not_add_worktree_edits(self):
        repo = self._repository()
        with mock.patch.object(git_module, 'run_git', return_value=(0, '')) as run:
            self.assertIsNone(repo._commit_worker(['a.tex'], 'msg', False))
        run.assert_called_once_with(
            ['commit', '-m', 'msg'], '/tmp/repo', timeout=120)

    def test_smart_commit_stages_deletions_and_renames(self):
        repo = self._repository()
        with mock.patch.object(git_module, 'run_git', return_value=(0, '')) as run:
            self.assertIsNone(repo._commit_worker(
                ['old.tex', 'new.tex'], 'msg', True))
        self.assertEqual(run.call_args_list[0], mock.call(
            ['add', '-A', '--', 'old.tex', 'new.tex'], '/tmp/repo'))
        self.assertEqual(run.call_args_list[1], mock.call(
            ['commit', '-m', 'msg'], '/tmp/repo', timeout=120))


class TestDiffPaths(unittest.TestCase):

    def test_rename_diff_includes_old_path(self):
        repo = GitRepository.__new__(GitRepository)
        repo.root = '/tmp/repo'
        repo.state = {'changed_files': [{
            'status': 'R ', 'path': 'chapters/new.tex',
            'index_path': 'chapters/old.tex', 'untracked': False}]}
        paths = repo._diff_paths_for_filename('/tmp/repo/chapters/new.tex')
        self.assertEqual(paths, ['chapters/old.tex', 'chapters/new.tex'])


class TestIsStagedStatus(unittest.TestCase):

    def test_index_side_status_is_staged(self):
        for status in ('M ', 'A ', 'D ', 'R ', 'MM', 'AM'):
            self.assertTrue(is_staged_status(status), status)

    def test_worktree_only_and_untracked_are_not_staged(self):
        for status in (' M', ' D', '??', '', '  '):
            self.assertFalse(is_staged_status(status), status)


class TestParseLogHistory(unittest.TestCase):
    def test_multiple_commits_in_log_order(self):
        output = ('abc1234\x1fAdd git panel\x1fAlice\x1f1700000000\n'
                  'def5678\x1fFix typo\x1fBob\x1f1690000000\n')
        commits = parse_log_history(output)
        assert [c['hash'] for c in commits] == ['abc1234', 'def5678']
        assert commits[0]['subject'] == 'Add git panel'
        assert commits[0]['author'] == 'Alice'
        assert commits[0]['timestamp'] == 1700000000

    def test_empty_output(self):
        assert parse_log_history('') == []

    def test_malformed_lines_are_skipped(self):
        # 字段数不足的行与空行直接跳过；非数字时间戳降级为 0。
        output = ('abc1234\x1fOnly three fields\x1fAlice\n'
                  '\n'
                  'def5678\x1fok\x1fBob\x1fnot-a-number\n')
        commits = parse_log_history(output)
        assert len(commits) == 1
        assert commits[0]['hash'] == 'def5678'
        assert commits[0]['timestamp'] == 0


class TestParseNumDiff(unittest.TestCase):

    def test_modified_lines(self):
        # 旧 5-7 行（3 行）替换为新 5-8 行（4 行）：全部算 modified（蓝条）
        output = '@@ -5,3 +5,4 @@\n context\n-old\n+new\n+added\n context\n'
        marks = parse_num_diff(output)
        assert marks['modified'] == {5, 6, 7, 8}
        assert marks['added'] == set()
        assert marks['deleted_after'] == set()
        assert not marks['degraded']

    def test_added_block(self):
        output = '@@ -0,0 +1,3 @@\n+line1\n+line2\n+line3\n'
        marks = parse_num_diff(output)
        assert marks['added'] == {1, 2, 3}
        assert marks['modified'] == set()

    def test_deleted_lines_marker_position(self):
        # 旧行 5-7 被删，新文件坐标下标记落在第 4 行之后（VS Code 惯例：
        # 三角画在删除点之后的第一行上）
        output = '@@ -5,3 +4,0 @@\n-old1\n-old2\n-old3\n'
        marks = parse_num_diff(output)
        assert marks['deleted_after'] == {4}
        assert marks['added'] == set() and marks['modified'] == set()

    def test_deletion_at_file_start(self):
        # +0,0：文件开头删行，标记应落在第 1 行
        output = '@@ -1,2 +0,0 @@\n-a\n-b\n'
        marks = parse_num_diff(output)
        assert marks['deleted_after'] == {1}

    def test_single_line_hunk_without_count(self):
        # hunk 头省略 count 表示 1 行：`@@ -3 +3 @@`
        output = '@@ -3 +3 @@\n-old\n+new\n'
        marks = parse_num_diff(output)
        assert marks['modified'] == {3}

    def test_degraded_on_huge_diff(self):
        lines = ['+x'] * (DIFF_CHANGED_LIMIT + 10)
        output = '@@ -1,{} +1,{} @@\n'.format(DIFF_CHANGED_LIMIT + 10, DIFF_CHANGED_LIMIT + 10)
        output += '\n'.join(lines) + '\n'
        marks = parse_num_diff(output)
        assert marks['degraded']

    def test_empty_output(self):
        marks = parse_num_diff('')
        assert marks['added'] == set()
        assert marks['modified'] == set()
        assert marks['deleted_after'] == set()
        assert marks['changed_count'] == 0


class TestReadOnlyRefresh(unittest.TestCase):
    '''打开项目就自动跑的只读命令不得改写 index。

    git status 默认会把刷新后的 stat 信息回写 index，而改写 index 会触发仓库
    自带的 post-index-change hook——未信任的外来仓库因此能在用户没有任何
    确认的情况下执行代码。--no-optional-locks 让 status 只读不写。'''

    def test_status_refresh_runs_without_optional_locks(self):
        repo = GitRepository.__new__(GitRepository)
        repo.root = '/tmp/repo'
        repo._generation = 1
        with mock.patch.object(git_module, 'run_git',
                               return_value=(1, '')) as run:
            self.assertFalse(repo.refresh_thread())
        args = run.call_args_list[0].args[0]
        self.assertIn('--no-optional-locks', args)
        # 全局选项必须排在子命令之前，否则 git 报 unknown option。
        self.assertLess(args.index('--no-optional-locks'), args.index('status'))


class TestClassifyGitError(unittest.TestCase):
    def test_missing_remote_wins_over_credentials(self):
        # 没有远程时 git 同时报 "does not appear to be a git repository" 和
        # "Could not read from remote repository"，应提示配置远程而非凭据。
        output = ("fatal: 'origin' does not appear to be a git repository\n"
                  'fatal: Could not read from remote repository.\n')
        message = classify_git_error(output, 'push')
        assert 'remote add origin' in message

    def test_credentials_error(self):
        output = 'fatal: could not read Username for \'https://example.com\': '
        output += 'terminal prompts disabled\n'
        assert 'credential helper' in classify_git_error(output, 'push')

    def test_unknown_output_returns_none(self):
        assert classify_git_error('something unexpected', 'push') is None
        assert classify_git_error('', 'commit') is None


if __name__ == '__main__':
    unittest.main()
