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

契约：
- session_for_cwd：同目录活会话接续；不同目录新开标签；未运行会话可复用；
  同项目已有的活会话优先切换过去；commit 专用标签不参与普通发送。
- session_for_commit：同仓库复用一个 commit 标签，不复用普通对话标签。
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

    def test_alive_other_dir_creates_new_tab(self):
        old = FakeSession(cwd='/tmp/a', alive=True)
        manager = make_manager(old)
        session = manager.session_for_cwd('/tmp/b')
        self.assertIsNot(session, old)
        self.assertEqual(len(manager.sessions), 2)
        self.assertIs(manager.active, session)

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

    def test_exited_same_dir_tab_preferred_over_reusing_active(self):
        active = FakeSession(cwd='/tmp/a', alive=True)
        exited = FakeSession(cwd='/tmp/b', alive=False)
        manager = make_manager(active, exited)
        self.assertIs(manager.session_for_cwd('/tmp/b'), exited)
        self.assertIs(manager.active, exited)

    def test_commit_session_is_not_used_for_annotations(self):
        commit = FakeSession(cwd='/tmp/proj', alive=True, purpose='commit')
        manager = make_manager(commit)
        session = manager.session_for_cwd('/tmp/proj')
        self.assertIsNot(session, commit)
        self.assertIsNone(session.purpose)
        self.assertEqual(len(manager.sessions), 2)

    def test_annotation_session_preferred_over_commit_tab(self):
        commit = FakeSession(cwd='/tmp/proj', alive=True, purpose='commit')
        normal = FakeSession(cwd='/tmp/proj', alive=True)
        manager = make_manager(commit, normal)
        manager.active = commit
        self.assertIs(manager.session_for_cwd('/tmp/proj'), normal)
        self.assertIs(manager.active, normal)


class SessionForCommitTest(unittest.TestCase):

    def test_first_commit_creates_commit_tab(self):
        manager = make_manager()
        session = manager.session_for_commit('/repo')
        self.assertEqual(session.purpose, 'commit')
        self.assertIs(manager.active, session)

    def test_same_repo_reuses_commit_tab(self):
        existing = FakeSession(cwd='/repo', alive=True, purpose='commit')
        manager = make_manager(existing)
        self.assertIs(manager.session_for_commit('/repo'), existing)
        self.assertEqual(len(manager.sessions), 1)

    def test_other_repo_gets_its_own_commit_tab(self):
        existing = FakeSession(cwd='/repo-a', alive=True, purpose='commit')
        manager = make_manager(existing)
        session = manager.session_for_commit('/repo-b')
        self.assertIsNot(session, existing)
        self.assertEqual(len(manager.sessions), 2)

    def test_does_not_reuse_annotation_session(self):
        normal = FakeSession(cwd='/repo', alive=True)
        manager = make_manager(normal)
        session = manager.session_for_commit('/repo')
        self.assertIsNot(session, normal)
        self.assertEqual(session.purpose, 'commit')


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


if __name__ == '__main__':
    unittest.main()
