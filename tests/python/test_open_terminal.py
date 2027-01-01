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

'''launch_plain_terminal：在指定目录开一个普通系统终端窗口。

契约：命令只包含「终端 + 工作目录参数」，不追加 '--'/'-e' 与任何内层命令
（那是 Agent 终端的行为）；不同终端的 workdir 写法由既有 spec 表决定。
'''

import builtins
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

# install_guide 的文案在调用时取 builtins._；无显示测试环境没有 setzer.in
# 注入它，补一个恒等实现。agent_runner 自己的 _ 仍优先，行为不变。
builtins._ = getattr(builtins, '_', lambda text: text)

from setzer.ai_fix import agent_runner


GNOME_TERMINAL_INFO = ('/usr/bin/gnome-terminal',
                       {'sep': '--', 'workdir_arg': '--working-directory'})


def _popen_calls():
    return [(call.args[0], call.kwargs) for call in agent_runner.subprocess.Popen.call_args_list]


class LaunchPlainTerminalTest(unittest.TestCase):

    def setUp(self):
        self.popen_patch = mock.patch.object(agent_runner.subprocess, 'Popen')
        self.popen_patch.start()
        self.addCleanup(self.popen_patch.stop)

    def _launch(self, info, cwd, flatpak=False, terminal_cmd=None, spawn=None):
        patches = [
            mock.patch.object(agent_runner, 'detect_terminal', return_value=info),
            mock.patch.object(agent_runner, 'is_flatpak', return_value=flatpak),
        ]
        if spawn is not None:
            patches.append(mock.patch.object(agent_runner.shutil, 'which', return_value=spawn))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return agent_runner.launch_plain_terminal(cwd, terminal_cmd=terminal_cmd)

    def test_opens_bare_terminal_in_cwd(self):
        '''只传工作目录，不带 '--' 也不带内层命令。'''
        success, message = self._launch(GNOME_TERMINAL_INFO, '/tmp/proj')

        self.assertTrue(success)
        self.assertIsNone(message)
        final_cmd, kwargs = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/gnome-terminal', '--working-directory=/tmp/proj'])
        self.assertNotIn('--', final_cmd)
        self.assertEqual(kwargs['cwd'], '/tmp/proj')
        if sys.platform == 'win32':
            # Windows 用 CREATE_NEW_PROCESS_GROUP 达到脱离进程组的效果。
            self.assertEqual(kwargs['creationflags'],
                             subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            self.assertTrue(kwargs['start_new_session'])

    def test_ptyxis_opens_new_window_in_cwd(self):
        '''ptyxis 只有显式新建窗口时才应用 --working-directory。'''
        with mock.patch.object(
                agent_runner, '_which_on_host',
                side_effect=lambda name: '/usr/bin/ptyxis' if name == 'ptyxis' else None):
            info = agent_runner.detect_terminal(None)
        success, _ = self._launch(info, '/tmp/proj')

        self.assertTrue(success)
        final_cmd, _ = _popen_calls()[0]
        self.assertEqual(final_cmd, [
            '/usr/bin/ptyxis', '--new-window',
            '--working-directory=/tmp/proj'])

    def test_terminals_without_workdir_flag_still_inherit_cwd(self):
        '''xterm 系没有 workdir 参数，靠 Popen 的 cwd 对齐目录。'''
        info = ('/usr/bin/xterm', {'sep': '-e', 'workdir_arg': None})
        success, _ = self._launch(info, '/tmp/proj')

        self.assertTrue(success)
        final_cmd, kwargs = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/xterm'])
        self.assertEqual(kwargs['cwd'], '/tmp/proj')

    def test_space_separated_workdir_flag(self):
        '''konsole 风格：'--workdir' '<cwd>' 空格格式。'''
        info = ('/usr/bin/konsole', {'sep': '-e', 'workdir_arg': ('--workdir',)})
        success, _ = self._launch(info, '/tmp/proj')

        self.assertTrue(success)
        final_cmd, _ = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/konsole', '--workdir', '/tmp/proj'])

    def test_flatpak_wraps_with_host_spawn(self):
        '''Flatpak 沙盒内用 flatpak-spawn --host 启动宿主终端。'''
        success, _ = self._launch(GNOME_TERMINAL_INFO, '/tmp/proj',
                                  flatpak=True, spawn='/usr/bin/flatpak-spawn')

        self.assertTrue(success)
        final_cmd, _ = _popen_calls()[0]
        self.assertEqual(final_cmd[:2], ['/usr/bin/flatpak-spawn', '--host'])
        self.assertEqual(final_cmd[-1], '--working-directory=/tmp/proj')

    def test_no_terminal_available_reports_failure(self):
        '''没有可用终端时给出可操作提示，且不启动任何进程。'''
        success, message = self._launch(None, '/tmp/proj')

        self.assertFalse(success)
        self.assertIn('terminal', message.lower())
        self.assertEqual(_popen_calls(), [])

    def test_missing_cwd_omits_workdir_argument(self):
        '''cwd 为空（无可用路径）时不生成伪造的 --working-directory=。'''
        success, _ = self._launch(GNOME_TERMINAL_INFO, '')

        self.assertTrue(success)
        final_cmd, kwargs = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/gnome-terminal'])
        self.assertIsNone(kwargs['cwd'])

    def test_popen_failure_is_reported_not_raised(self):
        '''终端二进制消失（FileNotFoundError）转为失败消息，不让异常冒到 GTK 回调。'''
        agent_runner.subprocess.Popen.side_effect = FileNotFoundError()
        success, message = self._launch(GNOME_TERMINAL_INFO, '/tmp/proj')

        self.assertFalse(success)
        self.assertIn('/usr/bin/gnome-terminal', message)


class LaunchInTerminalStillAppendsCommandTest(unittest.TestCase):
    '''回归：抽出共享组装后，Agent 路径仍然追加 '--' + 内层命令。'''

    def setUp(self):
        self.popen_patch = mock.patch.object(agent_runner.subprocess, 'Popen')
        self.popen_patch.start()
        self.addCleanup(self.popen_patch.stop)

    def test_agent_command_is_appended_after_separator(self):
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=GNOME_TERMINAL_INFO), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False):
            success, _ = agent_runner._launch_in_terminal(['claude', '--resume'], '/tmp/proj')

        self.assertTrue(success)
        final_cmd, _ = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/gnome-terminal',
                                     '--working-directory=/tmp/proj',
                                     '--', 'claude', '--resume'])


if __name__ == '__main__':
    unittest.main()
