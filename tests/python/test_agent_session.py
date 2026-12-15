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

'''AgentSession 关闭会话测试。

契约：end_session 杀子进程、清空待发队列、清屏与滚回、回 idle
（恢复未打开状态）；「复制最近 prompt」已下沉到批注行，会话不再持有。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

from setzer.ai_fix import agent_session as agent_session_module
from setzer.ai_fix.agent_session import AgentSession


class FakeSettings:
    def __init__(self, values=None):
        self.values = values or {}

    def get_value(self, section, key):
        return self.values.get(key)


class FakeWorkspace:
    settings = FakeSettings()


class ToolBindingTest(unittest.TestCase):
    '''工具切换后旧会话不得继续接收 prompt；标签显示进程实际使用的工具。'''

    TOOLS = [
        {'name': 'claude', 'executable': 'claude'},
        {'name': 'codex', 'executable': 'codex'},
    ]

    def _session(self, state='running', active='codex', purpose=None):
        workspace = FakeWorkspace()
        workspace.settings = FakeSettings({
            'ai_fix_active_tool': active,
            'ai_fix_tools': self.TOOLS,
        })
        session = AgentSession(workspace, purpose=purpose)
        session.terminal = mock.Mock()
        session._set_state(state)
        session.tool_binding = {
            'name': 'claude',
            'executable': 'claude',
            'argv': ['/usr/bin/claude'],
        }
        return session

    def test_tab_name_uses_bound_tool_not_current_selection(self):
        session = self._session(active='codex')
        self.assertEqual(session.tool_display_name(), 'claude')
        self.assertEqual(session.tool_switch_conflict(), ('claude', 'codex'))

    def test_send_refuses_to_inject_into_old_tool(self):
        session = self._session(active='codex')
        session._inject = mock.Mock()
        with mock.patch.object(agent_session_module, 'VTE_AVAILABLE', True):
            success, message = session.send('do it', '/tmp')
        self.assertFalse(success)
        self.assertIn('claude', message)
        self.assertIn('codex', message)
        session._inject.assert_not_called()

    def test_ensure_started_refuses_when_tool_changed(self):
        session = self._session(active='codex')
        session.spawn = mock.Mock(return_value=(True, None))
        success, message = session.ensure_started('/tmp')
        self.assertFalse(success)
        self.assertIn('claude', message)
        session.spawn.assert_not_called()

    def test_end_session_clears_binding(self):
        session = self._session(state='running')
        session.end_session()
        self.assertIsNone(session.tool_binding)
        self.assertEqual(session.tool_display_name(), 'codex')

    def test_matching_tool_has_no_conflict(self):
        session = self._session(active='claude')
        self.assertIsNone(session.tool_switch_conflict())


class EndSessionTest(unittest.TestCase):

    def test_end_session_returns_to_idle_and_clears_pending(self):
        session = AgentSession(FakeWorkspace())
        session._set_state('running')
        session._pending.append('queued prompt')
        session.end_session()
        self.assertEqual(session.state, 'idle')
        self.assertEqual(session._pending, [])

    def test_end_session_resets_terminal(self):
        '''清屏 + 清滚回，下次 spawn是全新终端。'''
        session = AgentSession(FakeWorkspace())
        terminal = mock.Mock()
        session.terminal = terminal
        session.end_session()
        terminal.reset.assert_called_once_with(True, True)

    def test_copy_last_prompt_removed(self):
        '''复制 prompt 下沉到批注行（sender.copy_prompt），会话不再持有。'''
        session = AgentSession(FakeWorkspace())
        self.assertFalse(hasattr(session, 'copy_last_prompt'))
        self.assertFalse(hasattr(session, 'last_prompt'))


class PromptQueueTest(unittest.TestCase):

    def _running_session(self):
        session = AgentSession(FakeWorkspace())
        session.terminal = mock.Mock()
        session._set_state('running')
        session._copy_to_clipboard = mock.Mock()
        session._tool_switch_error = mock.Mock(return_value=None)
        timer_ids = iter(range(1000, 1010))
        with mock.patch.object(agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(agent_session_module.GLib, 'timeout_add',
                                  side_effect=lambda *_args: next(timer_ids)):
            session.send('first', '/tmp')
            session.send('second', '/tmp')
        return session

    def test_second_prompt_waits_for_first_submit(self):
        session = self._running_session()
        self.assertEqual(len(session._pending), 1)
        self.assertIsNotNone(session._submit_id)
        pasted = [call.args[0] for call in session.terminal.feed_child.call_args_list]
        self.assertTrue(any(b'first' in data for data in pasted))
        self.assertFalse(any(b'second' in data for data in pasted))

        self.assertFalse(session._submit())
        self.assertIsNotNone(session._next_prompt_id)
        self.assertFalse(any(
            b'second' in call.args[0]
            for call in session.terminal.feed_child.call_args_list))

        session._send_next_prompt()
        pasted = [call.args[0] for call in session.terminal.feed_child.call_args_list]
        self.assertTrue(any(b'second' in data for data in pasted))
        self.assertEqual(session._pending, [])

    def test_clear_queue_cancels_delayed_submit_and_next_prompt(self):
        session = self._running_session()
        submit_id = session._submit_id
        with mock.patch.object(agent_session_module.GLib, 'source_remove') as remove:
            session._clear_prompt_queue()
        self.assertEqual(session._pending, [])
        self.assertIsNone(session._submit_id)
        self.assertFalse(session._paste_pending)
        remove.assert_called_once_with(submit_id)


class ChildExitedRaceTest(unittest.TestCase):
    '''child-exited 异步信号不得踩 idle（关闭按钮两下问题）与新会话（restart 竞争）。'''

    def test_idle_not_pulled_back_to_exited(self):
        session = AgentSession(FakeWorkspace())
        session._generation = 1
        session._set_state('idle')
        session._on_child_exited(None, 0, 1)
        self.assertEqual(session.state, 'idle')

    def test_running_child_exit_goes_exited(self):
        session = AgentSession(FakeWorkspace())
        session._generation = 1
        session._set_state('running')
        session._on_child_exited(None, 0, 1)
        self.assertEqual(session.state, 'exited')

    def test_stale_generation_ignored(self):
        session = AgentSession(FakeWorkspace())
        session._generation = 2
        session._set_state('starting')
        session._child_pid = 4242
        session._on_child_exited(None, 0, 1)
        self.assertEqual(session.state, 'starting')
        self.assertEqual(session._child_pid, 4242)


class ExitedRestartNoticeTest(unittest.TestCase):
    '''子进程退出后标签还在，下次发送是全新对话——必须明确告知上下文没有接上。'''

    def _session(self, state):
        session = AgentSession(FakeWorkspace())
        session.terminal = mock.Mock()
        session.spawn = mock.Mock(return_value=(True, None))
        session._copy_to_clipboard = mock.Mock()
        session._set_state(state)
        return session

    def test_send_after_exited_reports_new_conversation(self):
        session = self._session('exited')
        with mock.patch.object(agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(session, '_tool_config',
                                  return_value={'name': 'opencode'}):
            success, message = session.send('do it', '/tmp')
        self.assertTrue(success)
        self.assertIn('Previous session had ended', message)
        self.assertIn('opencode', message)
        self.assertEqual(session._pending, ['do it'])
        session.spawn.assert_called_once_with('/tmp')

    def test_send_from_idle_keeps_plain_message(self):
        session = self._session('idle')
        with mock.patch.object(agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(session, '_tool_config',
                                  return_value={'name': 'opencode'}):
            success, message = session.send('do it', '/tmp')
        self.assertTrue(success)
        self.assertNotIn('Previous session had ended', message)

    def test_ensure_started_after_exited_reports_new_session(self):
        session = self._session('exited')
        with mock.patch.object(session, '_tool_config',
                               return_value={'name': 'opencode'}):
            success, message = session.ensure_started('/tmp')
        self.assertTrue(success)
        self.assertIn('Previous session had ended', message)
        session.spawn.assert_called_once_with('/tmp')

    def test_ensure_started_alive_has_no_message(self):
        session = self._session('running')
        session.spawn.reset_mock()
        self.assertEqual(session.ensure_started('/tmp'), (True, None))
        session.spawn.assert_not_called()

    def test_restart_helper_removed(self):
        '''没有调用者的 restart() 已删除；重开走 ensure_started / send。'''
        self.assertFalse(hasattr(AgentSession, 'restart'))


if __name__ == '__main__':
    unittest.main()