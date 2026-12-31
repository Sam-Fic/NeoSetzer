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

'''AgentSessions 目录路由测试（纯 Python，不构造 GTK）。

契约（统一会话复用）：
- 只要存在工具未切换的活会话，所有功能（批注、Chat @agent、AI 修复、Git 提交）
  都尽可能接续同一个会话；跨目录时在提示词里写明目标工作目录。
- 同目录 / 同项目目录树优先；优先非 commit 标签；只有工具切换冲突的活会话时
  返回冲突会话交给上层弹窗；没有可用会话时才新建。
- session_for_commit 与 session_for_cwd 共用同一套复用逻辑。
'''

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from setzer.ai_fix import agent_sessions as agent_sessions_module
from setzer.ai_fix.agent_sessions import (
    AgentSessions,
    ensure_started_with_tool_confirmation,
    send_with_tool_confirmation,
)


class FakeSession:
    def __init__(self, cwd=None, alive=False, purpose=None):
        self.session_cwd = cwd
        self.purpose = purpose
        self._alive = alive
        self.ended = False

    def is_alive(self):
        return self._alive

    def end_session(self):
        self.ended = True
        self._alive = False


class FakeAgentSessions(AgentSessions):
    '''用 FakeSession 替掉真实 AgentSession（避免触发 VTE/GTK 构造）。'''

    def __init__(self):
        AgentSessions.__init__(self, workspace=None)

    def new_session(self, purpose=None):
        session = FakeSession(purpose=purpose)
        self.sessions.append(session)
        self.active = session
        self.add_change_code('session_added', session)
        self.add_change_code('active_changed', session)
        return session


def make_manager(*sessions):
    manager = FakeAgentSessions()
    manager.sessions = list(sessions)
    manager.active = sessions[0] if sessions else None
    return manager


class SessionForCwdTest(unittest.TestCase):

    def test_empty_creates_default_session(self):
        manager = make_manager()
        session = manager.session_for_cwd('/tmp/proj')
        self.assertEqual(manager.sessions, [session])
        self.assertIs(manager.active, session)
        self.assertIsNone(session.purpose)

    def test_alive_same_dir_continues(self):
        session = FakeSession(cwd='/tmp/proj', alive=True)
        manager = make_manager(session)
        self.assertIs(manager.session_for_cwd('/tmp/proj'), session)
        self.assertEqual(len(manager.sessions), 1)

    def test_same_dir_realpath_equivalent(self):
        session = FakeSession(cwd='/tmp/proj', alive=True)
        manager = make_manager(session)
        self.assertIs(manager.session_for_cwd('/tmp/proj/./'), session)

    def test_alive_other_dir_reuses_live_session(self):
        old = FakeSession(cwd='/tmp/a', alive=True)
        manager = make_manager(old)
        session = manager.session_for_cwd('/tmp/b')
        self.assertIs(session, old)
        self.assertEqual(len(manager.sessions), 1)
        self.assertIs(manager.active, session)

    def test_related_dir_preferred_over_unrelated_live_session(self):
        unrelated = FakeSession(cwd='/tmp/other', alive=True)
        related = FakeSession(cwd='/tmp/work', alive=True)
        manager = make_manager(unrelated, related)
        self.assertIs(manager.session_for_cwd('/tmp/work/sub'), related)
        self.assertEqual(len(manager.sessions), 2)

    def test_idle_session_is_reused_for_other_dir(self):
        '''未运行标签没有上下文可丢，复用它而不是再开一个。'''
        idle = FakeSession(cwd='/tmp/a', alive=False)
        manager = make_manager(idle)
        self.assertIs(manager.session_for_cwd('/tmp/b'), idle)
        self.assertEqual(len(manager.sessions), 1)

    def test_other_alive_session_same_dir_is_activated(self):
        first = FakeSession(cwd='/tmp/a', alive=True)
        second = FakeSession(cwd='/tmp/b', alive=True)
        manager = make_manager(first, second)
        self.assertIs(manager.session_for_cwd('/tmp/b'), second)
        self.assertIs(manager.active, second)
        self.assertEqual(len(manager.sessions), 2)

    def test_live_other_dir_preferred_over_exited_same_dir_tab(self):
        active = FakeSession(cwd='/tmp/a', alive=True)
        exited = FakeSession(cwd='/tmp/b', alive=False)
        manager = make_manager(active, exited)
        self.assertIs(manager.session_for_cwd('/tmp/b'), active)
        self.assertIs(manager.active, active)

    def test_commit_session_reused_for_annotations_when_only_live_session(self):
        commit = FakeSession(cwd='/tmp/proj', alive=True, purpose='commit')
        manager = make_manager(commit)
        session = manager.session_for_cwd('/tmp/proj')
        self.assertIs(session, commit)
        self.assertEqual(len(manager.sessions), 1)

    def test_tool_conflict_live_session_skipped_in_favor_of_matching_live(self):
        wrong = FakeSession(cwd='/tmp/proj', alive=True)
        wrong.tool_switch_conflict = lambda: ('claude', 'codex')
        right = FakeSession(cwd='/tmp/other', alive=True)
        right.tool_switch_conflict = lambda: None
        manager = make_manager(wrong, right)
        self.assertIs(manager.session_for_cwd('/tmp/proj'), right)

    def test_only_conflicting_live_session_returned_for_user_choice(self):
        wrong = FakeSession(cwd='/tmp/proj', alive=True)
        wrong.tool_switch_conflict = lambda: ('claude', 'codex')
        manager = make_manager(wrong)
        self.assertIs(manager.session_for_cwd('/tmp/other'), wrong)
        self.assertEqual(len(manager.sessions), 1)

    def test_annotation_session_preferred_over_commit_tab(self):
        commit = FakeSession(cwd='/tmp/proj', alive=True, purpose='commit')
        normal = FakeSession(cwd='/tmp/proj', alive=True)
        manager = make_manager(commit, normal)
        manager.active = commit
        self.assertIs(manager.session_for_cwd('/tmp/proj'), normal)
        self.assertIs(manager.active, normal)


class SessionForCommitTest(unittest.TestCase):

    def test_first_commit_creates_unified_session(self):
        manager = make_manager()
        session = manager.session_for_commit('/repo')
        self.assertIsNone(session.purpose)
        self.assertIs(manager.active, session)

    def test_same_repo_reuses_commit_tab(self):
        existing = FakeSession(cwd='/repo', alive=True, purpose='commit')
        manager = make_manager(existing)
        self.assertIs(manager.session_for_commit('/repo'), existing)
        self.assertEqual(len(manager.sessions), 1)

    def test_other_repo_reuses_live_commit_session(self):
        existing = FakeSession(cwd='/repo-a', alive=True, purpose='commit')
        manager = make_manager(existing)
        session = manager.session_for_commit('/repo-b')
        self.assertIs(session, existing)
        self.assertEqual(len(manager.sessions), 1)

    def test_reuses_annotation_session(self):
        normal = FakeSession(cwd='/repo', alive=True)
        manager = make_manager(normal)
        session = manager.session_for_commit('/repo')
        self.assertIs(session, normal)
        self.assertEqual(len(manager.sessions), 1)


class RemoveTest(unittest.TestCase):

    def test_remove_ends_session_and_activates_neighbour(self):
        first = FakeSession(cwd='/a', alive=True)
        second = FakeSession(cwd='/b', alive=True)
        manager = make_manager(first, second)
        manager.active = second
        manager.remove(second)
        self.assertTrue(second.ended)
        self.assertEqual(manager.sessions, [first])
        self.assertIs(manager.active, first)


class ToolSwitchHelperTest(unittest.TestCase):
    '''工具切换后的发送/启动分流：不静默串用旧进程。'''

    def test_no_conflict_sends_and_notifies(self):
        session = mock.Mock()
        session.tool_switch_conflict.return_value = None
        session.send.return_value = (True, 'ok')
        done = mock.Mock()
        result = send_with_tool_confirmation(session, 'p', '/tmp', on_done=done)
        self.assertEqual(result, (True, 'ok'))
        session.send.assert_called_once_with('p', '/tmp')
        done.assert_called_once_with(True, 'ok', session)

    def test_conflict_without_parent_refuses(self):
        session = mock.Mock()
        session.tool_switch_conflict.return_value = ('claude', 'codex')
        done = mock.Mock()
        with mock.patch.object(agent_sessions_module, '_dialog_parent',
                               return_value=None):
            result = send_with_tool_confirmation(session, 'p', '/tmp',
                                                 on_done=done)
        self.assertFalse(result[0])
        self.assertIn('claude', result[1])
        self.assertIn('codex', result[1])
        session.send.assert_not_called()
        done.assert_called_once()

    def test_conflict_restart_reuses_session_after_end(self):
        session = mock.Mock()
        session.tool_switch_conflict.return_value = ('claude', 'codex')
        session.send.return_value = (True, 'ok')
        done = mock.Mock()

        def present(_session, _conflict, _on_new, on_restart):
            on_restart()
            return (True, None)

        with mock.patch.object(agent_sessions_module,
                               '_present_tool_switch_dialog', side_effect=present):
            result = send_with_tool_confirmation(session, 'p', '/tmp',
                                                 on_done=done)
        self.assertEqual(result, (True, None))
        session.end_session.assert_called_once()
        session.send.assert_called_once_with('p', '/tmp')
        done.assert_called_once_with(True, 'ok', session)

    def test_conflict_new_session_sends_in_new_tab(self):
        session = mock.Mock()
        session.tool_switch_conflict.return_value = ('claude', 'codex')
        session.purpose = None
        new = mock.Mock()
        new.send.return_value = (True, 'ok')
        manager = mock.Mock()
        manager.new_session.return_value = new
        session.workspace.get_agent_sessions.return_value = manager
        done = mock.Mock()

        def present(_session, _conflict, on_new, _on_restart):
            on_new()
            return (True, None)

        with mock.patch.object(agent_sessions_module,
                               '_present_tool_switch_dialog', side_effect=present):
            send_with_tool_confirmation(session, 'p', '/tmp', on_done=done)
        manager.new_session.assert_called_once_with(purpose=None)
        new.send.assert_called_once_with('p', '/tmp')
        done.assert_called_once_with(True, 'ok', new)

    def test_ensure_started_conflict_restarts(self):
        session = mock.Mock()
        session.tool_switch_conflict.return_value = ('claude', 'codex')
        session.ensure_started.return_value = (True, None)
        done = mock.Mock()

        def present(_session, _conflict, _on_new, on_restart):
            on_restart()
            return (True, None)

        with mock.patch.object(agent_sessions_module,
                               '_present_tool_switch_dialog', side_effect=present):
            ensure_started_with_tool_confirmation(session, '/tmp', on_done=done)
        session.end_session.assert_called_once()
        session.ensure_started.assert_called_once_with('/tmp')
        done.assert_called_once_with(True, None, session)



class ExternalPoolReuseTest(unittest.TestCase):
    """外部 PTY 池跨功能复用路由（不启动真实子进程）。"""

    class _FakePty:
        is_external_pty = True

        def __init__(self, tool_config, cwd):
            self.root_dir = os.path.realpath(cwd)
            self.session_cwd = self.root_dir
            self.tool_name = tool_config.get('name') or 'agent'
            self.executable_name = tool_config.get('executable')
            self.tool_binding = {
                'name': self.tool_name, 'executable': self.executable_name,
                'argv': ['/usr/bin/' + (self.executable_name or 'agent')],
            }
            self._alive = True
            self.sent = []
            self.ended = False
            self.manager = None
            self.settings = None
            self.terminal_cmd = None
            self.on_error = None

        def is_alive(self):
            return self._alive

        def send(self, prompt, cwd=None):
            self.sent.append((prompt, cwd))
            return (True, 'ok')

        def ensure_started(self, cwd=None):
            self._alive = True
            return (True, None)

        def end_session(self):
            self.ended = True
            self._alive = False

        def stop(self):
            self._alive = False

        def tool_switch_conflict(self):
            return None

        def attached_client_count(self):
            return 1

    def setUp(self):
        self.pool = agent_sessions_module.ExternalAgentSessions(workspace=None)
        self.pool.available = lambda: True
        self.created_configs = []

        def fake_create(tool_config, cwd, settings=None, terminal_cmd=None, on_error=None):
            s = self._FakePty(tool_config, cwd)
            s.manager = self.pool
            self.created_configs.append(tool_config)
            return s

        self.pool._create = fake_create
        self._which_patch = mock.patch(
            'setzer.ai_fix.agent_runner._which_on_host',
            side_effect=lambda exe: '/usr/bin/' + exe if exe else None)
        self._which_patch.start()
        self.addCleanup(self._which_patch.stop)

    def test_reuses_one_session_across_dirs_and_features(self):
        tool = {'name': 'Claude Code', 'executable': 'claude', 'builtin': True}
        s1, created1 = self.pool.session_for(tool, '/tmp/proj-a')
        self.assertTrue(created1)
        s2, created2 = self.pool.session_for(tool, '/tmp/proj-b')
        self.assertFalse(created2)
        self.assertIs(s1, s2)
        self.assertEqual(len(self.pool.sessions), 1)

    def test_prefers_matching_tool_and_dir_tree(self):
        t_claude = {'name': 'Claude Code', 'executable': 'claude', 'builtin': True}
        t_codex = {'name': 'Codex', 'executable': 'codex', 'builtin': True}
        s_claude = self._FakePty(t_claude, '/tmp/work')
        s_codex = self._FakePty(t_codex, '/tmp/other')
        self.pool.sessions = [s_codex, s_claude]

        chosen, created = self.pool.session_for(t_claude, '/tmp/work/chapter')
        self.assertFalse(created)
        self.assertIs(chosen, s_claude)

        s_other_codex, _ = self.pool.session_for(t_codex, '/tmp/work')
        self.assertIs(s_other_codex, s_codex)
        self.assertIs(self.pool.sessions[0], s_codex)

    def test_unsupported_custom_template_falls_back_to_legacy(self):
        custom = {
            'name': 'Custom', 'executable': 'custom',
            'headed_template': ['custom', '--prompt-file', '{file}'],
        }
        s, created = self.pool.session_for(custom, '/tmp/work')
        self.assertIsNone(s)
        self.assertFalse(created)

    def test_send_external_prompt_ignores_non_pool_workspace(self):
        tool = {'name': 'Claude Code', 'executable': 'claude', 'builtin': True}
        self.assertFalse(agent_sessions_module.send_external_prompt(
            mock.Mock(), tool, 'hello', '/tmp'))
        self.assertFalse(agent_sessions_module.send_external_prompt(
            None, tool, 'hello', '/tmp'))

    def test_new_session_for_external_pty_delegates_to_external_pool(self):
        tool = {'name': 'Claude Code', 'executable': 'claude', 'builtin': True}
        s1, _ = self.pool.session_for(tool, '/tmp/proj-a')
        fresh = self._FakePty(tool, '/tmp/proj-fresh')
        fresh.manager = self.pool
        s1.manager.create_fresh_for_session = mock.Mock(return_value=fresh)
        got = agent_sessions_module._new_session_for(s1)
        self.assertIs(got, fresh)
        self.assertIs(got.manager, self.pool)

    def test_ensure_external_window_open_avoids_duplicate_when_attached(self):
        tool = {'name': 'Claude Code', 'executable': 'claude', 'builtin': True}
        s1, _ = self.pool.session_for(tool, '/tmp/proj-a')
        with mock.patch('setzer.ai_fix.agent_runner.launch_argv_in_terminal',
                        return_value=(True, None)) as launch:
            self.assertEqual(
                agent_sessions_module.ensure_external_window_open(s1, '/tmp/proj-a'), (True, None))
            launch.assert_not_called()


class CwdContextHeaderTest(unittest.TestCase):

    def test_cross_dir_prompt_includes_working_directory_hint(self):
        text = agent_sessions_module.format_prompt_for_cwd(
            'fix comments', '/tmp/proj-b', '/tmp/proj-a')
        self.assertIn('/tmp/proj-b', text)
        self.assertIn('/tmp/proj-a', text)
        self.assertTrue(text.endswith('fix comments'))

    def test_same_dir_prompt_unchanged(self):
        text = agent_sessions_module.format_prompt_for_cwd(
            'fix comments', '/tmp/proj-a/', '/tmp/proj-a')
        self.assertEqual(text, 'fix comments')


if __name__ == '__main__':
    unittest.main()
