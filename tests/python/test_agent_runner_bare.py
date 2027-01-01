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

import ast
import base64
import builtins
import os
import subprocess
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

# install_guide 的文案在调用时取 builtins._；无显示测试环境没有 setzer.in
# 注入它，补一个恒等实现。agent_runner 自己的 _ 仍优先，行为不变。
builtins._ = getattr(builtins, '_', lambda text: text)

from setzer.ai_fix import agent_runner
from setzer.helpers import path as path_helpers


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
        if sys.platform == 'win32':
            # Windows 用 CREATE_NEW_PROCESS_GROUP 达到脱离进程组的效果。
            self.assertEqual(kwargs['creationflags'],
                             subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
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


WT_TERMINAL_PATH = r'C:\Users\u\AppData\Local\Microsoft\WindowsApps\wt.exe'


class WindowsTerminalTest(unittest.TestCase):
    '''Windows Terminal (wt) 启动组装。

    回归：wt 不认 --cwd（CLI11 直接报 unexpected arguments 弹窗），只认
    -d/--startingDirectory；且 wt 会把 argv 拼回字符串按 ';' 拆成多条命令，
    prompt 里的分号 / 引号必须留在 PowerShell -EncodedCommand 脚本里。
    '''

    def setUp(self):
        self.popen_patch = mock.patch.object(agent_runner.subprocess, 'Popen')
        self.popen_patch.start()
        self.addCleanup(self.popen_patch.stop)

    def _wt_info(self):
        with mock.patch.object(
                agent_runner, '_which_on_host',
                side_effect=lambda name: WT_TERMINAL_PATH if name == 'wt' else None):
            info = agent_runner.detect_terminal(None)
        self.assertIsNotNone(info)
        return info

    def test_auto_detect_wt_uses_starting_directory(self):
        '''工作目录参数是 --startingDirectory，不能再出现 --cwd。'''
        path, spec = self._wt_info()
        self.assertEqual(path, WT_TERMINAL_PATH)
        self.assertEqual(spec['workdir_arg'], ('--startingDirectory',))
        cmd = agent_runner._build_terminal_command(
            path, spec, r'C:\My Project', [])
        self.assertEqual(
            cmd, [WT_TERMINAL_PATH, '--startingDirectory', r'C:\My Project'])
        self.assertNotIn('--cwd', cmd)

    def test_agent_command_is_wrapped_in_encoded_powershell(self):
        '''prompt 的分号 / 引号只在 base64 脚本里，wt 收到的参数不含分号。'''
        prompt = 'fix it\'s; "quoted" ; second line'
        tool = {'name': 'claude', 'executable': 'claude',
                'headed_template': ['claude', '{prompt}']}
        info = self._wt_info()
        with mock.patch.object(agent_runner, 'detect_terminal', return_value=info), \
             mock.patch.object(agent_runner, 'is_flatpak', return_value=False):
            success, _ = agent_runner.run_headed(
                tool, prompt, r'C:\My Project', None)

        self.assertTrue(success)
        final_cmd = _popen_calls()[0][0]
        self.assertEqual(final_cmd[:5], [
            WT_TERMINAL_PATH, '--startingDirectory', r'C:\My Project', '--',
            'powershell.exe'])
        self.assertEqual(final_cmd[5:7], ['-NoProfile', '-EncodedCommand'])
        self.assertEqual(len(final_cmd), 8)
        self.assertTrue(all(';' not in arg for arg in final_cmd))
        # 内层是 Windows PowerShell 5.1，native 参数里的双引号按 CRT 规则转义。
        script = base64.b64decode(final_cmd[7]).decode('utf-16-le')
        self.assertEqual(
            script,
            '& \'claude\' \'fix it\'\'s; \\"quoted\\" ; second line\'')

    def test_custom_wt_exe_entry_reuses_builtin_spec(self):
        '''用户在偏好里填 wt.exe 或完整路径也命中内置 wt spec。'''
        with mock.patch.object(agent_runner, '_which_on_host',
                               return_value=WT_TERMINAL_PATH):
            info = agent_runner.detect_terminal(r'"C:\Apps\wt.exe" --maximized')
        self.assertIsNotNone(info)
        _, spec = info
        self.assertEqual(spec['workdir_arg'], ('--startingDirectory',))
        self.assertEqual(spec['extra_args'], ['--maximized'])
        self.assertIn('encoded_shell', spec)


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


class CommandTemplateEditingTest(unittest.TestCase):
    '''偏好设置中的命令文本与 argv 列表必须可逆转换。'''

    def test_posix_quotes_preserve_spaces_and_empty_arguments(self):
        text = 'codebuddy --output-format text --tools "" "{prompt}"'
        arguments = agent_runner.split_command_template(text, platform='linux')
        self.assertEqual(
            arguments,
            ['codebuddy', '--output-format', 'text', '--tools', '', '{prompt}'])
        self.assertEqual(
            agent_runner.split_command_template(
                agent_runner.join_command_template(arguments, platform='linux'),
                platform='linux'),
            arguments)

    def test_posix_single_quotes_preserve_literal_backslashes(self):
        arguments = [r'C:\Tools\agent', '--path', r'C:\Program Files\TeX']
        text = agent_runner.join_command_template(arguments, platform='linux')
        self.assertIn("'C:\\Tools\\agent'", text)
        self.assertEqual(
            agent_runner.split_command_template(text, platform='linux'),
            arguments)

    def test_unclosed_quote_is_rejected(self):
        with self.assertRaises(ValueError):
            agent_runner.split_command_template(
                'agent --prompt "missing closing quote', platform='linux')

    def test_windows_quoted_path_and_backslashes_round_trip(self):
        text = (r'"C:\Program Files\Agent\agent.exe" --config '
                r'"C:\ProgramData\Agent\config.json" "{prompt}"')
        arguments = agent_runner.split_command_template(text, platform='win32')
        self.assertEqual(arguments, [
            r'C:\Program Files\Agent\agent.exe',
            '--config', r'C:\ProgramData\Agent\config.json', '{prompt}'])
        self.assertEqual(
            agent_runner.split_command_template(
                agent_runner.join_command_template(arguments, platform='win32'),
                platform='win32'),
            arguments)

    def test_windows_escaped_quote_is_literal(self):
        arguments = agent_runner.split_command_template(
            r'agent --message "say \"hello\""', platform='win32')
        self.assertEqual(arguments, ['agent', '--message', 'say "hello"'])

    def test_invalid_argument_characters_are_rejected(self):
        with self.assertRaises(ValueError):
            agent_runner.validate_command_template(['agent', 'line\nbreak'])
        with self.assertRaises(ValueError):
            agent_runner.validate_command_template([''])


class EditedToolConfigTest(unittest.TestCase):

    def test_builtin_metadata_and_name_survive_editing(self):
        original = {
            'name': 'pi', 'executable': 'pi', 'builtin': True,
            'headed_template': ['pi', '--', '{prompt}'],
            'message_template': ['pi', '--print', '{prompt}'],
            'custom_future_field': 'keep',
        }
        updated = agent_runner.edited_tool_config(
            original, 'renamed', 'pi-custom',
            ['pi', '--', '{prompt}'], ['pi', '--print', '{prompt}'])
        self.assertEqual(updated['name'], 'pi')
        self.assertTrue(updated['builtin'])
        self.assertEqual(updated['custom_future_field'], 'keep')
        self.assertEqual(updated['headed_template'][0], 'pi-custom')
        self.assertEqual(updated['message_template'][0], 'pi-custom')
        self.assertEqual(original['executable'], 'pi')

    def test_legacy_builtin_without_flag_is_still_protected(self):
        original = {'name': 'claude', 'executable': 'claude'}
        updated = agent_runner.edited_tool_config(
            original, 'new-name', 'claude', ['claude', '{prompt}'], [])
        self.assertEqual(updated['name'], 'claude')
        self.assertTrue(updated['builtin'])

    def test_custom_rename_and_unrelated_template_executable_are_kept(self):
        original = {
            'name': 'old', 'executable': 'agent', 'builtin': False,
            'headed_template': ['wrapper', '--agent', 'agent', '{prompt}'],
            'message_template': [],
        }
        updated = agent_runner.edited_tool_config(
            original, 'new', 'agent-new',
            list(original['headed_template']), [])
        self.assertEqual(updated['name'], 'new')
        self.assertFalse(updated['builtin'])
        self.assertEqual(updated['headed_template'][0], 'wrapper')
        self.assertEqual(updated['headed_template'][2], 'agent')

    def test_new_tool_defaults_to_custom_and_blank_headed_uses_executable(self):
        updated = agent_runner.edited_tool_config(
            None, 'mine', 'my-agent', [], [])
        self.assertEqual(updated, {
            'name': 'mine', 'executable': 'my-agent',
            'headed_template': ['my-agent'], 'message_template': [],
            'builtin': False,
        })


class ToolPreferencesWiringTest(unittest.TestCase):
    '''锁定偏好页的关键接线，避免只改对话框却仍拒绝内置工具。'''

    PAGE = os.path.join(
        os.path.dirname(__file__), '..', '..',
        'setzer', 'dialogs', 'preferences', 'pages', 'page_appearance.py')

    def _method(self, class_name, method_name, **globals_):
        with open(self.PAGE, encoding='utf-8') as source_file:
            tree = ast.parse(source_file.read())
        cls = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.ClassDef) and node.name == class_name)
        node = next(item for item in cls.body
                    if isinstance(item, ast.FunctionDef)
                    and item.name == method_name)
        namespace = {'_': lambda text: text}
        namespace.update(globals_)
        exec(compile(ast.Module(body=[node], type_ignores=[]),
                     self.PAGE, 'exec'), namespace)
        return namespace[method_name]

    def test_edit_callback_no_longer_rejects_builtin_tools(self):
        dialog_type = mock.Mock()
        callback = self._method(
            'PageGeneral', 'on_edit_tool_clicked',
            AddCustomToolDialog=dialog_type)
        page = mock.Mock()
        page._get_tools.return_value = [{
            'name': 'claude', 'executable': 'claude', 'builtin': True}]
        callback(page, None, 'claude')
        dialog_type.assert_called_once()
        self.assertEqual(dialog_type.call_args.kwargs['tool']['name'], 'claude')
        dialog_type.return_value.present_for.assert_called_once()

    def test_builtin_row_has_edit_without_delete(self):
        callback = self._method(
            'PageGeneral', '_make_tool_row',
            Adw=types.SimpleNamespace(ActionRow=_FakeActionRow),
            Gtk=types.SimpleNamespace(
                Button=_FakeToolButton,
                Align=types.SimpleNamespace(CENTER=0),
                AccessibleProperty=types.SimpleNamespace(LABEL=0)),
            agent_runner=agent_runner,
            ellipsize_row_subtitle=lambda row: None,
            a11y=types.SimpleNamespace(label_widget=lambda widget, label: None),
            escape_markup=lambda text: text,
            path_helpers=path_helpers)
        page = mock.Mock()

        builtin_row = callback(
            page, {'name': 'claude', 'executable': 'claude', 'builtin': True},
            'claude', {'claude'})
        custom_row = callback(
            page, {'name': 'mine', 'executable': 'mine', 'builtin': False},
            'claude', {'claude'})

        self.assertEqual(
            [button.icon_name for button in builtin_row.buttons],
            ['document-edit-symbolic'])
        self.assertEqual(
            [button.icon_name for button in custom_row.buttons],
            ['document-edit-symbolic', 'window-close-symbolic'])

    def test_custom_rename_updates_active_tool(self):
        callback = self._method(
            'PageGeneral', 'on_custom_tool_updated',
            agent_runner=agent_runner)
        existing = {
            'name': 'old', 'executable': 'agent', 'builtin': False,
            'headed_template': ['agent', '{prompt}'], 'message_template': []}
        settings = mock.Mock()
        settings.get_value.side_effect = lambda section, key: (
            'old' if key == 'ai_fix_active_tool' else None)
        page = mock.Mock()
        page._get_tools.return_value = [existing]
        page.settings = settings
        page._save_tools.side_effect = lambda tools: None
        result = callback(page, 'old', {
            'name': 'new', 'executable': 'agent',
            'headed_template': ['agent', '{prompt}'],
            'message_template': []})
        self.assertTrue(result)
        settings.set_value.assert_called_once_with(
            'preferences', 'ai_fix_active_tool', 'new')


class _FakeActionRow:

    def __init__(self):
        self.buttons = []

    def set_title(self, title):
        self.title = title

    def set_subtitle(self, subtitle):
        self.subtitle = subtitle

    def set_tooltip_text(self, text):
        self.tooltip = text

    def add_suffix(self, widget):
        self.buttons.append(widget)


class _FakeToolButton:

    def __init__(self, icon_name=None):
        self.icon_name = icon_name

    def set_has_frame(self, value):
        pass

    def set_valign(self, value):
        pass

    def add_css_class(self, value):
        pass

    def set_tooltip_text(self, text):
        pass

    def update_property(self, properties, values):
        pass

    def connect(self, *args):
        pass


class _FakeEntry:

    def __init__(self, text=''):
        self._text = text
        self._css = set()

    def get_text(self):
        return self._text

    def set_text(self, text):
        self._text = text

    def add_css_class(self, name):
        self._css.add(name)

    def remove_css_class(self, name):
        self._css.discard(name)

    def has_css_class(self, name):
        return name in self._css

    def set_editable(self, editable):
        self.editable = editable

    def set_title(self, title):
        self.title = title

    def set_tooltip_text(self, text):
        self.tooltip = text

    def set_activates_default(self, value):
        self.activates_default = value

    def connect(self, *args):
        return None


class _FakeLabel:

    def __init__(self):
        self._text = ''
        self.visible = True

    def set_text(self, text):
        self._text = text

    def get_text(self):
        return self._text

    def set_xalign(self, value):
        pass

    def set_wrap(self, value):
        pass

    def add_css_class(self, value):
        pass

    def set_margin_start(self, value):
        pass

    def set_margin_end(self, value):
        pass

    def set_margin_top(self, value):
        pass

    def set_margin_bottom(self, value):
        pass


def _load_tool_dialog_class():
    '''只 exec 对话框类，避免导入整个偏好页及其 GTK 依赖。'''
    path = os.path.join(
        os.path.dirname(__file__), '..', '..',
        'setzer', 'dialogs', 'preferences', 'pages', 'page_appearance.py')
    with open(path, encoding='utf-8') as source_file:
        tree = ast.parse(source_file.read())
    node = next(item for item in tree.body
                if isinstance(item, ast.ClassDef)
                and item.name == 'AddCustomToolDialog')

    class FakeDialog:
        def __init__(self):
            self.closed = False

        def set_title(self, title):
            pass

        def set_content_width(self, width):
            pass

        def set_content_height(self, height):
            pass

        def set_child(self, child):
            pass

        def set_default_widget(self, widget):
            pass

        def present(self, parent):
            pass

        def close(self):
            self.closed = True

    class FakePreferencesRow:
        def __init__(self):
            self.visible = True

        def set_activatable(self, value):
            pass

        def set_child(self, child):
            self.child = child

        def set_visible(self, value):
            self.visible = value

    def fake_preferences_group():
        return types.SimpleNamespace(add=lambda child: None)

    def fake_box(*args, **kwargs):
        return types.SimpleNamespace(
            set_margin_top=lambda value: None,
            set_margin_bottom=lambda value: None,
            set_margin_start=lambda value: None,
            set_margin_end=lambda value: None,
            append=lambda child: None)

    class FakeButton:
        def __init__(self, label=None):
            self.label = label

        def add_css_class(self, value):
            pass

        def connect(self, *args):
            pass

    class FakeHeaderBar:
        def set_show_start_title_buttons(self, value):
            pass

        def set_show_end_title_buttons(self, value):
            pass

        def pack_start(self, child):
            pass

        def pack_end(self, child):
            pass

    class FakeToolbarView:
        def add_top_bar(self, child):
            pass

        def set_content(self, child):
            pass

    fake_gtk = types.SimpleNamespace(
        Box=fake_box, Button=FakeButton, Label=_FakeLabel,
        Orientation=types.SimpleNamespace(VERTICAL=0))
    fake_adw = types.SimpleNamespace(
        Dialog=FakeDialog, HeaderBar=FakeHeaderBar,
        ToolbarView=FakeToolbarView, PreferencesGroup=fake_preferences_group,
        EntryRow=_FakeEntry, PreferencesRow=FakePreferencesRow)
    namespace = {
        '_': lambda text: text, 'Gtk': fake_gtk, 'Adw': fake_adw,
        'agent_runner': agent_runner, 'copy': __import__('copy'),
        'builtin_names': lambda: ['pi', 'claude'],
        'UIZoomManager': types.SimpleNamespace(
            scale_px=lambda value: int(value)),
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'),
         namespace)
    return namespace['AddCustomToolDialog']


class ToolDialogValidationTest(unittest.TestCase):

    def setUp(self):
        self.dialog_type = _load_tool_dialog_class()

    def make_dialog(self, tool=None, names=None):
        return self.dialog_type(None, tool=tool, existing_names=names or [])

    def test_quoted_argument_is_saved_as_one_argv_item(self):
        dialog = self.make_dialog(names=['other'])
        dialog.name_entry.set_text('mine')
        dialog.exec_entry.set_text('agent')
        dialog.headed_entry.set_text(
            'agent --config "~/My Config/agent.toml" "{prompt}"')
        saved = []
        dialog.present_for(on_save=lambda tool: saved.append(tool) or True)

        dialog._on_save_clicked(None)

        self.assertTrue(dialog.view.closed)
        self.assertEqual(saved[0]['headed_template'], [
            'agent', '--config', '~/My Config/agent.toml', '{prompt}'])

    def test_duplicate_name_keeps_dialog_open_and_explains_error(self):
        dialog = self.make_dialog(names=['existing'])
        dialog.name_entry.set_text('existing')
        dialog.exec_entry.set_text('agent')
        closed_before = dialog.view.closed

        dialog._on_save_clicked(None)

        self.assertFalse(dialog.view.closed)
        self.assertEqual(dialog.view.closed, closed_before)
        self.assertTrue(dialog.name_entry.has_css_class('error'))
        self.assertIn('already exists', dialog.error_label.get_text())

    def test_broken_quote_is_visible_and_does_not_save(self):
        dialog = self.make_dialog()
        dialog.name_entry.set_text('mine')
        dialog.exec_entry.set_text('agent')
        dialog.headed_entry.set_text('agent --prompt "unclosed')
        callback = mock.Mock(return_value=True)
        dialog.present_for(on_save=callback)

        dialog._on_save_clicked(None)

        callback.assert_not_called()
        self.assertFalse(dialog.view.closed)
        self.assertTrue(dialog.headed_entry.has_css_class('error'))
        self.assertTrue(dialog.error_row.visible)

    def test_builtin_name_is_not_editable_and_empty_argument_round_trips(self):
        tool = {
            'name': 'codebuddy', 'executable': 'codebuddy', 'builtin': True,
            'headed_template': ['codebuddy', '{prompt}'],
            'message_template': [
                'codebuddy', '--tools', '', '{prompt}'],
        }
        dialog = self.make_dialog(tool=tool, names=['codebuddy'])
        self.assertFalse(dialog.name_entry.editable)
        self.assertEqual(
            agent_runner.split_command_template(
                dialog.message_entry.get_text(), platform='linux'),
            tool['message_template'])


if __name__ == '__main__':
    unittest.main()
