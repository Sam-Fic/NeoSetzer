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

'''agent_runner 有头启动的单元测试（mock 掉真实终端检测与 Popen）。

覆盖：
- run_headed_bare：裸 executable 组装、workdir flag、flatpak 包裹、
  工具不可用失败、无可用终端失败。
- run_headed：{prompt} 模板渲染路径重构后行为不变（通过共用的
  _launch_in_terminal 组装）。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

# install_guide 的文案在调用时取 builtins._；无显示测试环境没有 setzer.in
# 注入它，补一个恒等实现。agent_runner 自己的 _ 仍优先，行为不变。
builtins._ = getattr(builtins, '_', lambda text: text)

from setzer.ai_fix import agent_runner


GNOME_TERMINAL_INFO = ('/usr/bin/gnome-terminal', {'sep': '--', 'workdir_arg': '--working-directory'})


def _popen_calls():
    '''返回 Popen mock 记录到的 (final_cmd, kwargs) 列表。'''
    return [(call.args[0], call.kwargs) for call in agent_runner.subprocess.Popen.call_args_list]


class RunHeadedBareTest(unittest.TestCase):

    def setUp(self):
        self.popen_patch = mock.patch.object(agent_runner.subprocess, 'Popen')
        self.popen_mock = self.popen_patch.start()
        self.addCleanup(self.popen_patch.stop)

    def test_bare_launch_no_prompt(self):
        '''裸启动：命令 = 终端 + workdir + '--' + executable（无参数）。'''
        tool = {'name': 'opencode', 'executable': 'opencode'}
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=GNOME_TERMINAL_INFO), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False), \
             mock.patch.object(agent_runner, '_which_on_host', return_value='/usr/bin/opencode'):
            success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')

        self.assertIs(success, True)
        self.assertIn('opencode', msg)
        calls = _popen_calls()
        self.assertEqual(len(calls), 1)
        final_cmd, kwargs = calls[0]
        self.assertEqual(final_cmd, ['/usr/bin/gnome-terminal',
                                     '--working-directory=/tmp/proj', '--', 'opencode'])
        self.assertEqual(kwargs['cwd'], '/tmp/proj')
        self.assertTrue(kwargs['start_new_session'])

    def test_unavailable_tool(self):
        '''executable 不在 host PATH：返回失败提示，不启动终端。'''
        tool = {'name': 'myagent', 'executable': 'myagent'}
        with mock.patch.object(agent_runner, '_which_on_host', return_value=None):
            success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')

        self.assertIs(success, False)
        self.assertIn('myagent', msg)
        self.assertEqual(_popen_calls(), [])

    def test_missing_executable_field(self):
        '''tool_config 缺 / 空 executable：返回「未配置可执行文件」失败消息。'''
        tool = {'name': 'myagent', 'executable': ''}
        success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')
        self.assertIs(success, False)
        self.assertIn('myagent', msg)
        # 不该去探测 PATH，也不该启动终端
        self.assertEqual(_popen_calls(), [])

    def test_no_terminal_available(self):
        '''系统无可用终端：返回失败提示。'''
        tool = {'name': 'claude', 'executable': 'claude'}
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=None), \
             mock.patch.object(agent_runner, '_which_on_host', return_value='/usr/bin/claude'):
            success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')

        self.assertIs(success, False)
        self.assertIn('terminal', msg.lower())
        self.assertEqual(_popen_calls(), [])

    def test_flatpak_wrapping(self):
        '''Flatpak 下命令以 flatpak-spawn --host 包裹。'''
        tool = {'name': 'claude', 'executable': 'claude'}
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=GNOME_TERMINAL_INFO), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=True), \
             mock.patch.object(agent_runner, '_which_on_host', return_value='/usr/bin/claude'), \
             mock.patch.object(agent_runner.shutil, 'which', return_value='/usr/bin/flatpak-spawn'):
            success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')

        self.assertIs(success, True)
        final_cmd = _popen_calls()[0][0]
        self.assertEqual(final_cmd[:2], ['/usr/bin/flatpak-spawn', '--host'])
        self.assertEqual(final_cmd[-1], 'claude')

    def test_tuple_workdir_arg(self):
        '''kitty/konsole 风格 workdir：'--flag' '<cwd>' 空格格式。'''
        tool = {'name': 'claude', 'executable': 'claude'}
        konsole_info = ('/usr/bin/konsole', {'sep': '-e', 'workdir_arg': ('--workdir',)})
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=konsole_info), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False), \
             mock.patch.object(agent_runner, '_which_on_host', return_value='/usr/bin/claude'):
            success, msg = agent_runner.run_headed_bare(tool, '/tmp/proj')

        self.assertIs(success, True)
        final_cmd = _popen_calls()[0][0]
        self.assertEqual(final_cmd, ['/usr/bin/konsole', '--workdir', '/tmp/proj', '-e', 'claude'])


class RunHeadedTest(unittest.TestCase):
    '''run_headed 重构（提取 _launch_in_terminal 共用）后原有行为不变。'''

    def setUp(self):
        self.popen_patch = mock.patch.object(agent_runner.subprocess, 'Popen')
        self.popen_mock = self.popen_patch.start()
        self.addCleanup(self.popen_patch.stop)

    def test_prompt_template_rendered(self):
        '''{prompt} 模板渲染路径：prompt / file / cwd 占位符均替换。'''
        tool = {
            'name': 'claude',
            'executable': 'claude',
            'headed_template': ['claude', '{prompt}'],
        }
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=GNOME_TERMINAL_INFO), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False):
            success, msg = agent_runner.run_headed(tool, 'fix line 3', '/tmp/proj', '/tmp/proj/main.tex')

        self.assertIs(success, True)
        final_cmd, kwargs = _popen_calls()[0]
        self.assertEqual(final_cmd, ['/usr/bin/gnome-terminal', '--working-directory=/tmp/proj',
                                     '--', 'claude', 'fix line 3'])
        self.assertEqual(kwargs['cwd'], '/tmp/proj')

    def test_clipboard_fallback_message(self):
        '''模板不含 {prompt}：走剪贴板兜底，成功消息含粘贴提示。'''
        tool = {
            'name': 'custom',
            'executable': 'custom',
            'headed_template': ['custom', '--flag', '{file}'],
        }
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=GNOME_TERMINAL_INFO), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False):
            success, msg = agent_runner.run_headed(tool, 'the prompt', '/tmp/proj', '/tmp/proj/main.tex')

        self.assertIs(success, True)
        self.assertIn('clipboard', msg.lower())
        final_cmd = _popen_calls()[0][0]
        self.assertEqual(final_cmd[-3:], ['custom', '--flag', '/tmp/proj/main.tex'])

    def test_failure_propagates(self):
        '''终端启动失败：run_headed 原样透传失败消息。'''
        tool = {
            'name': 'claude',
            'executable': 'claude',
            'headed_template': ['claude', '{prompt}'],
        }
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=None):
            success, msg = agent_runner.run_headed(tool, 'p', '/tmp/proj', None)

        self.assertIs(success, False)
        self.assertIn('terminal', msg.lower())


class ResolveToolConfigTest(unittest.TestCase):
    '''resolve_tool_config：HeaderBar 与 Build Log AI Fix 共用的工具选择 helper。'''

    def test_empty_tools_self_heals_to_builtin(self):
        '''空列表只可能来自异常落盘/旧实例回写（内置预设不可经 UI 删除）：
        自愈回退内置预设，不再返回 None 让发送路径报“未配置工具”。'''
        from setzer.ai_fix.presets import builtin_names
        with mock.patch.object(agent_runner, 'check_tool_available', return_value=True):
            result = agent_runner.resolve_tool_config([], 'opencode')
        self.assertIsNotNone(result)
        self.assertEqual(result['name'], 'opencode')
        self.assertIn(result['name'], builtin_names())

    def test_active_tool_available(self):
        '''active_tool_name 命中且 executable 在 PATH：直接返回它。'''
        tools = [
            {'name': 'opencode', 'executable': 'opencode'},
            {'name': 'claude', 'executable': 'claude'},
        ]
        with mock.patch.object(agent_runner, 'check_tool_available', return_value=True):
            result = agent_runner.resolve_tool_config(tools, 'opencode')
        self.assertIs(result, tools[0])

    def test_active_tool_unavailable_is_returned_as_is(self):
        '''active_tool_name 命中但不可用：原样返回，不能静默换成别的工具。'''
        tools = [
            {'name': 'opencode', 'executable': 'opencode'},
            {'name': 'claude', 'executable': 'claude'},
            {'name': 'gemini', 'executable': 'gemini'},
        ]
        # opencode 不可用、claude 可用：仍必须返回用户显式选择的 opencode。
        with mock.patch.object(agent_runner, 'check_tool_available',
                               side_effect=lambda t: t['name'] == 'claude'):
            result = agent_runner.resolve_tool_config(tools, 'opencode')
        self.assertIs(result, tools[0])

    def test_active_tool_missing_falls_back_to_first_available(self):
        '''active_tool_name 不在列表里（旧配置）：遍历列表挑第一个可用的。'''
        tools = [
            {'name': 'opencode', 'executable': 'opencode'},
            {'name': 'claude', 'executable': 'claude'},
        ]
        with mock.patch.object(agent_runner, 'check_tool_available',
                               side_effect=lambda t: t['name'] == 'claude'):
            result = agent_runner.resolve_tool_config(tools, 'does-not-exist')
        self.assertIs(result, tools[1])

    def test_nothing_available_still_returns_selected_tool(self):
        '''全部不可用：选中项原样返回，让上层报具体原因。'''
        tools = [
            {'name': 'opencode', 'executable': 'opencode'},
            {'name': 'claude', 'executable': 'claude'},
        ]
        with mock.patch.object(agent_runner, 'check_tool_available', return_value=False):
            result = agent_runner.resolve_tool_config(tools, 'claude')
        self.assertIs(result, tools[1])


if __name__ == '__main__':
    unittest.main()
