# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''外部 PTY 会话统一复用的真实子进程回归测试（不依赖 GTK / 显示服务器）。

用一个极简 fake CLI 模拟交互式 TUI（raw 模式收键、括号粘贴包在 \\r 时提交），
验证：
- 不同功能的连续 prompt 注入到同一个 CLI 进程且顺序不乱（FIFO）；
- 跨目录任务在提示词中附带目标工作目录提示；
- attach 终端窗口连接/断开时 attached_client_count 正确增减；
- 工具切换时不静默注入错误进程，重启后复用同一标签并在新工具里续发。
'''

import os
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from setzer.ai_fix.agent_sessions import (
    ensure_external_window_open,
    ensure_started_with_tool_confirmation,
    send_with_tool_confirmation,
)
from setzer.collab import agent_pty as agent_pty_module
from setzer.collab.agent_pty import PtyAgentSession, pack_frame

_FAKE_CLI = '''#!/usr/bin/env python3
import os
import sys
import termios
import tty

fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
log_path = os.environ['FAKE_PTY_TEST_LOG']
pid = os.getpid()
with open(log_path, 'a', encoding='utf-8') as fh:
    fh.write('START pid=%d cwd=%s\\n' % (pid, os.getcwd()))
    fh.flush()

buf = []
try:
    while True:
        ch = os.read(fd, 1)
        if not ch:
            break
        if ch == b'\\r':
            line = b''.join(buf).decode('utf-8', 'replace')
            line = line.replace('\\x1b[200~', '').replace('\\x1b[201~', '')
            line = ' '.join(line.split())
            if line.strip():
                with open(log_path, 'a', encoding='utf-8') as fh:
                    fh.write('LINE pid=%d text=%s\\n' % (pid, line))
                    fh.flush()
            buf = []
        else:
            buf.append(ch)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
'''


class _SettingsStub:
    def __init__(self, tools, active):
        self.tools = tools
        self.active = active

    def get_value(self, section, key):
        if key == 'ai_fix_tools':
            return self.tools
        if key == 'ai_fix_active_tool':
            return self.active
        return None


def _wait_for(predicate, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


@unittest.skipUnless(os.name == 'posix', 'PTY reuse test requires POSIX')
class TestPtySessionUnifiedReuse(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='ns-pty-reuse-test-')
        self.dir_a = os.path.join(self.tmp, 'projA')
        self.dir_b = os.path.join(self.tmp, 'projB')
        os.makedirs(self.dir_a)
        os.makedirs(self.dir_b)
        self.log_path = os.path.join(self.tmp, 'agent.log')
        self.cli_a = self._write_cli('fake-agent-a')
        self.cli_b = self._write_cli('fake-agent-b')
        self.tool_a = {
            'name': 'FakeA', 'executable': self.cli_a, 'builtin': True,
        }
        self.tool_b = {
            'name': 'FakeB', 'executable': self.cli_b, 'builtin': True,
        }
        self.settings = _SettingsStub([self.tool_a, self.tool_b], 'FakeA')
        self._old_env = os.environ.get('FAKE_PTY_TEST_LOG')
        os.environ['FAKE_PTY_TEST_LOG'] = self.log_path
        self.sessions = []

    def tearDown(self):
        for s in self.sessions:
            try:
                s.stop()
            except Exception:
                pass
        if self._old_env is None:
            os.environ.pop('FAKE_PTY_TEST_LOG', None)
        else:
            os.environ['FAKE_PTY_TEST_LOG'] = self._old_env
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_cli(self, name):
        path = os.path.join(self.tmp, name)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(_FAKE_CLI)
        os.chmod(path, 0o755)
        return path

    def _make_session(self):
        s = PtyAgentSession(
            self.dir_a, self.tool_a['name'], self.cli_a,
            executable_name=self.tool_a['executable'],
            settings=self.settings)
        self.sessions.append(s)
        return s

    def _lines(self):
        try:
            with open(self.log_path, encoding='utf-8') as fh:
                return fh.read().splitlines()
        except OSError:
            return []

    def test_fifo_cross_dir_context_and_same_pid_reuse(self):
        s = self._make_session()
        ok1, _ = s.send('prompt from chat', cwd=self.dir_a)
        ok2, _ = s.send('prompt from annotations', cwd=self.dir_b)
        self.assertTrue(ok1 and ok2)
        self.assertTrue(_wait_for(
            lambda: sum(1 for l in self._lines() if l.startswith('LINE ')) >= 2,
            timeout=12))

        lines = [l for l in self._lines() if l.startswith('LINE ')]
        pids = {l.split()[1] for l in lines}
        self.assertEqual(len(pids), 1, f'expected one CLI process, got {lines}')
        joined = '\n'.join(lines)
        self.assertIn('prompt from chat', joined)
        self.assertIn('prompt from annotations', joined)
        self.assertIn('Working directory for this task: ' + os.path.realpath(self.dir_b), joined)
        # FIFO 顺序：第一条先于第二条提交
        self.assertLess(
            next(i for i, l in enumerate(lines) if 'prompt from chat' in l),
            next(i for i, l in enumerate(lines) if 'prompt from annotations' in l),
        )
        self.assertEqual(s.attached_client_count(), 0)

    def test_attached_window_count_and_no_duplicate_window(self):
        s = self._make_session()
        self.assertEqual(s.attached_client_count(), 0)
        from unittest import mock
        with mock.patch('setzer.ai_fix.agent_runner.launch_argv_in_terminal',
                        return_value=(True, None)) as launch:
            # 无窗口时补开窗口
            ok, _ = ensure_external_window_open(s, self.dir_a)
            self.assertTrue(ok)
            self.assertEqual(launch.call_count, 1)

            # 连入一个模拟 attach 终端窗口（发送 HELLO）
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(s.sock_path)
            sock.sendall(pack_frame(agent_pty_module.FRAME_HELLO, b'attach'))
            try:
                self.assertTrue(_wait_for(lambda: s.attached_client_count() == 1))
                # 已经有窗口时不再重复开窗
                s._last_window_open_ts = 0.0
                ok, _ = ensure_external_window_open(s, self.dir_a)
                self.assertTrue(ok)
                self.assertEqual(launch.call_count, 1)
            finally:
                sock.close()
            self.assertTrue(_wait_for(lambda: s.attached_client_count() == 0))

    def test_tool_switch_conflict_blocks_then_restarts_in_place(self):
        s = self._make_session()
        ok, _ = s.send('before switch', cwd=self.dir_a)
        self.assertTrue(ok)
        self.assertTrue(_wait_for(
            lambda: any('before switch' in l for l in self._lines()), timeout=12))

        # 切换当前工具到 FakeB：不允许把 FakeA 进程当成 FakeB 注入
        self.settings.active = 'FakeB'
        conflict = s.tool_switch_conflict()
        self.assertIsNotNone(conflict)
        self.assertEqual(conflict[1], 'FakeB')
        ok_direct, msg_direct = s.send('should be blocked', cwd=self.dir_a)
        self.assertFalse(ok_direct)
        self.assertTrue(msg_direct)

        # 弹窗无法展示（无父窗口）时安全拒绝，不擅自杀掉正在运行的进程
        from unittest import mock
        from setzer.ai_fix import agent_sessions as agent_sessions_module
        with mock.patch.object(agent_sessions_module, '_dialog_parent',
                               return_value=None):
            r_refuse = send_with_tool_confirmation(s, 'after restart', self.dir_b)
        self.assertFalse(r_refuse[0])
        self.assertTrue(s.is_alive())
        self.assertEqual(s.tool_name, 'FakeA')

        # 用户选「重启当前会话」路径：原地 end_session 后 send 自动用新工具重启
        s.end_session()
        self.assertFalse(s.is_alive())
        ok_after, _ = send_with_tool_confirmation(s, 'after restart', self.dir_b)
        self.assertTrue(ok_after)
        self.assertTrue(_wait_for(
            lambda: any('after restart' in l for l in self._lines()), timeout=12))
        self.assertEqual(s.tool_name, 'FakeB')
        lines = [l for l in self._lines() if l.startswith('LINE ')]
        self.assertFalse(any('should be blocked' in l for l in lines))

        # ensure_started 裸启动路径也支持冲突检测 + 重启
        self.settings.active = 'FakeA'
        with mock.patch.object(agent_sessions_module, '_dialog_parent',
                               return_value=None):
            r_ensure_refuse = ensure_started_with_tool_confirmation(s, self.dir_b)
        self.assertFalse(r_ensure_refuse[0])
        s.end_session()
        ok_ensure2, _ = ensure_started_with_tool_confirmation(s, self.dir_b)
        self.assertTrue(ok_ensure2)
        self.assertTrue(s.is_alive())
        self.assertEqual(s.tool_name, 'FakeA')
        # 退出 CLI 子进程以便 teardown 快速结束
        s.stop()


if __name__ == '__main__':
    unittest.main()
