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

'''Typst 支持的纯逻辑单测：诊断解析、构建命令、语法解析、LSP 分帧。'''

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import builtins
builtins._ = lambda text: text

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from setzer.document.build_system.typst import typst_log_parser
    from setzer.document.build_system.typst import builder_build_typst
    from setzer.document.parser.parser_typst import ParserTypst
    from setzer.typst import toolchain
    from setzer.typst.lsp import client as typst_lsp_client
    from setzer.typst.lsp import protocol
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gtk = None
    typst_log_parser = builder_build_typst = ParserTypst = None
    toolchain = typst_lsp_client = protocol = None
    _IMPORT_ERROR = error


def setUpModule():
    if ParserTypst is None or Gtk is None:
        raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)


class FakeSettings(object):

    def __init__(self, values):
        self.values = values

    def get_value(self, section, key):
        return self.values.get(key)


class QueryStub(object):

    def __init__(self, filename):
        self.tex_filename = filename


class TypstLogParserTest(unittest.TestCase):

    def test_short_diagnostics(self):
        output = (
            'main.typ:3:5: error: unknown variable: foo\n'
            'chapters/a.typ:10:0: warning: unused import (hint: remove it)\n'
            'error: document ended unexpectedly\n'
        )
        messages, errors, warnings = typst_log_parser.parse_short_diagnostics(
            output, '/tmp/project/main.typ')
        self.assertEqual(errors, 2)
        self.assertEqual(warnings, 1)
        main = os.path.normpath('/tmp/project/main.typ')
        chapter = os.path.normpath('/tmp/project/chapters/a.typ')
        self.assertEqual(messages[main]['error'][0][1], 3)
        self.assertEqual(messages[chapter]['warning'][0][1], 10)
        self.assertEqual(messages[main]['error'][1][1], -1)

    def test_message_may_contain_colons(self):
        output = 'main.typ:1:0: error: expected `:` at 1:2\n'
        messages, errors, _warnings = typst_log_parser.parse_short_diagnostics(
            output, '/tmp/main.typ')
        self.assertEqual(errors, 1)
        self.assertIn('expected `:`', messages[os.path.normpath('/tmp/main.typ')]['error'][0][2])


class TypstBuilderCommandTest(unittest.TestCase):

    def test_command_contains_configured_flags_and_paths(self):
        settings = FakeSettings({
            'typst_executable': '/opt/typst',
            'typst_arguments': '--input stage=final',
            'typst_font_paths': '/fonts',
        })
        builder = builder_build_typst.BuilderBuildTypst()
        # 直接 patch 建造器实际持有的 ServiceLocator 类：全套件运行时
        # sys.modules 里的 service_locator 可能已被其它测试换成桩，
        # 按字符串路径 patch 不一定命中 build_typst 导入时绑定的类。
        with mock.patch.object(builder_build_typst.ServiceLocator, 'get_settings',
                               staticmethod(lambda: settings)):
            argv, cwd = builder.get_build_command(QueryStub('/tmp/project/main.typ'))
        self.assertEqual(argv[0], '/opt/typst')
        self.assertEqual(argv[1], 'compile')
        self.assertIn('--diagnostic-format', argv)
        self.assertIn('short', argv)
        self.assertIn('--font-path', argv)
        self.assertIn('/fonts', argv)
        self.assertIn('--input', argv)
        self.assertIn('stage=final', argv)
        self.assertEqual(argv[-2], '/tmp/project/main.typ')
        self.assertEqual(argv[-1], '/tmp/project/main.pdf')
        self.assertEqual(cwd, '/tmp/project')


class TypstToolchainTest(unittest.TestCase):

    def test_empty_executable_uses_path(self):
        with mock.patch('shutil.which', return_value='/usr/bin/typst') as which:
            self.assertEqual(toolchain.resolve_executable('  ', 'typst'), '/usr/bin/typst')
        which.assert_called_once_with('typst')

    def test_custom_executable_is_expanded_and_does_not_fall_back(self):
        with mock.patch('os.path.expanduser', return_value='/home/me/bin/typst') as expand:
            with mock.patch('shutil.which') as which:
                path = toolchain.resolve_executable('~/bin/typst', 'typst')
        self.assertEqual(path, '/home/me/bin/typst')
        expand.assert_called_once_with('~/bin/typst')
        which.assert_not_called()

    def test_font_directories_preserve_spaces_and_ignore_empty_values(self):
        raw = '/home/me/My Fonts::/opt/fonts:'
        self.assertEqual(
            toolchain.split_font_directories(raw, separator=':'),
            ['/home/me/My Fonts', '/opt/fonts'])

    def test_append_font_directories_uses_separator_and_deduplicates(self):
        raw = '/home/me/My Fonts'
        result = toolchain.append_font_directories(
            raw, ['/opt/fonts', '/home/me/My Fonts', '', '/opt/fonts'],
            separator=':')
        self.assertEqual(result, '/home/me/My Fonts:/opt/fonts')

    def test_append_font_directory_to_empty_setting(self):
        self.assertEqual(
            toolchain.append_font_directories('', ['/opt/fonts'], separator=':'),
            '/opt/fonts')

    def test_windows_style_separator_is_respected(self):
        raw = r'C:\Fonts;D:\More Fonts'
        self.assertEqual(
            toolchain.split_font_directories(raw, separator=';'),
            [r'C:\Fonts', r'D:\More Fonts'])

    def test_probe_reports_missing_and_does_not_start_process(self):
        with mock.patch.object(toolchain, 'resolve_executable', return_value=None):
            with mock.patch.object(toolchain, 'popen_no_window') as popen:
                result = toolchain.probe_executable('', 'typst')
        self.assertEqual(result['status'], 'missing')
        popen.assert_not_called()

    def test_probe_reads_first_version_line(self):
        process = mock.Mock()
        process.communicate.return_value = ('typst 0.13.1\n', '')
        with mock.patch.object(toolchain, 'resolve_executable', return_value='/usr/bin/typst'):
            with mock.patch.object(toolchain, 'popen_no_window', return_value=process) as popen:
                result = toolchain.probe_executable('', 'typst')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['version'], 'typst 0.13.1')
        self.assertEqual(result['path'], '/usr/bin/typst')
        self.assertEqual(popen.call_args.args[0], ['/usr/bin/typst', '--version'])

    def test_probe_permission_error_is_unavailable(self):
        with mock.patch.object(toolchain, 'resolve_executable', return_value='/opt/typst'):
            with mock.patch.object(toolchain, 'popen_no_window', side_effect=PermissionError):
                result = toolchain.probe_executable('', 'typst')
        self.assertEqual(result['status'], 'unavailable')

    def test_probe_timeout_kills_and_reaps_process(self):
        process = mock.Mock()
        process.communicate.side_effect = [
            subprocess.TimeoutExpired(['/opt/typst'], 2), ('', '')]
        with mock.patch.object(toolchain, 'resolve_executable', return_value='/opt/typst'):
            with mock.patch.object(toolchain, 'popen_no_window', return_value=process):
                result = toolchain.probe_executable('', 'typst')
        self.assertEqual(result['status'], 'timeout')
        process.kill.assert_called_once_with()
        self.assertEqual(process.communicate.call_count, 2)


class TypstLspSettingsTest(unittest.TestCase):

    def make_client(self, enabled):
        language_client = typst_lsp_client.TypstLanguageClient.__new__(
            typst_lsp_client.TypstLanguageClient)
        language_client.enabled = enabled
        language_client._attach = mock.Mock()
        language_client._detach = mock.Mock()
        return language_client

    def test_disabling_lsp_detaches_client(self):
        language_client = self.make_client(True)
        language_client.on_settings_changed(
            None, ('preferences', 'enable_typst_lsp', False))
        self.assertFalse(language_client.enabled)
        language_client._detach.assert_called_once_with()
        language_client._attach.assert_not_called()

    def test_enabling_lsp_attaches_client(self):
        language_client = self.make_client(False)
        language_client.on_settings_changed(
            None, ('preferences', 'enable_typst_lsp', True))
        self.assertTrue(language_client.enabled)
        language_client._attach.assert_called_once_with()
        language_client._detach.assert_not_called()

    def test_unrelated_settings_do_not_toggle_client(self):
        language_client = self.make_client(True)
        language_client.on_settings_changed(
            None, ('preferences', 'typst_arguments', '--input x=1'))
        language_client._attach.assert_not_called()
        language_client._detach.assert_not_called()

    def test_reset_all_preferences_rereads_switch(self):
        language_client = self.make_client(True)
        settings = mock.Mock()
        settings.get_value.return_value = False
        language_client.on_settings_changed(
            settings, ('preferences', None, None))
        self.assertFalse(language_client.enabled)
        language_client._detach.assert_called_once_with()


class FakeDocument(object):

    def __init__(self, text):
        self.source_buffer = Gtk.TextBuffer()
        self.source_buffer.set_text(text, -1)
        self._is_shutdown = False


class ParserTypstTest(unittest.TestCase):

    def test_headings_labels_todos_and_includes(self):
        text = (
            '= Introduction <intro>\n'
            'Text // TODO: polish this\n'
            '#include "chapters/one.typ"\n'
            '== Detail\n'
            '// = not a heading\n'
            '```\n'
            '= not a heading either\n'
            '```\n'
            '/* = hidden */\n'
            '= Conclusion\n'
        )
        parser = ParserTypst(FakeDocument(text))
        parser.initial_parse(text)
        blocks = parser.symbols['blocks']
        self.assertEqual([block[4] for block in blocks],
                         ['typst1', 'typst2', 'typst1'])
        self.assertEqual(blocks[0][5], 'Introduction')
        self.assertEqual(blocks[2][5], 'Conclusion')
        self.assertIn(('intro', 15), parser.symbols['labels_with_offset'])
        self.assertEqual(len(parser.symbols['todos_with_offset']), 1)
        self.assertEqual(parser.symbols['included_latex_files'][0][0],
                         'chapters/one.typ')

    def test_parent_block_ends_at_next_same_level_heading(self):
        text = '= A\ntext\n== B\nmore\n= C\nend\n'
        parser = ParserTypst(FakeDocument(text))
        parser.initial_parse(text)
        blocks = parser.symbols['blocks']
        self.assertEqual(blocks[0][1], text.index('= C'))
        self.assertEqual(blocks[1][3], 4)

    def test_initial_parse_cancels_pending_buffer_change_parse(self):
        parser = ParserTypst(FakeDocument('= First\n'))
        parser._parse_text = mock.Mock()
        parser.add_change_code = mock.Mock()
        parser._parse_timer = 123
        with mock.patch('setzer.document.parser.parser_typst.GLib.source_remove') as remove:
            parser.initial_parse('= First\n')

        remove.assert_called_once_with(123)
        self.assertIsNone(parser._parse_timer)
        parser._parse_text.assert_called_once_with('= First\n')

    def test_nested_headings_close_all_open_sections_once(self):
        text = '= A\ntext\n== B\nmore\n=== C\ndeep\n== D\n= E\nend\n'
        parser = ParserTypst(FakeDocument(text))
        parser.initial_parse(text)
        blocks = parser.symbols['blocks']
        self.assertEqual([block[5] for block in blocks],
                         ['A', 'B', 'C', 'D', 'E'])
        self.assertEqual(
            [(block[1], block[3]) for block in blocks],
            [(text.index('= E'), 7),
             (text.index('== D'), 6),
             (text.index('== D'), 6),
             (text.index('= E'), 7),
             # 末尾未显式闭合的 section 也会给出闭合偏移（文本末尾）。
             (len(text), 8)])


class LspProtocolTest(unittest.TestCase):

    def test_message_buffer_handles_split_and_concatenated_frames(self):
        first = protocol.encode_message({'jsonrpc': '2.0', 'id': 1, 'result': None})
        second = protocol.encode_message({'jsonrpc': '2.0', 'method': 'x'})
        buffer = protocol.MessageBuffer()
        data = first + second
        self.assertEqual(buffer.feed(data[:7]), [])
        messages = buffer.feed(data[7:])
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]['id'], 1)
        self.assertEqual(messages[1]['method'], 'x')

    def test_utf16_position_round_trip(self):
        text = 'a😀b\nc'
        position = protocol.offset_to_position(text, 2)
        self.assertEqual(position, {'line': 0, 'character': 3})
        self.assertEqual(protocol.position_to_offset(text, position), 2)
        line_two = protocol.offset_to_position(text, 4)
        self.assertEqual(line_two, {'line': 1, 'character': 0})

    def test_position_on_trailing_empty_line_points_at_document_end(self):
        self.assertEqual(
            protocol.position_to_offset('a\n', {'line': 1, 'character': 0}),
            len('a\n'))
        self.assertEqual(
            protocol.position_to_offset('a\n\n', {'line': 2, 'character': 0}),
            len('a\n\n'))

    def test_out_of_range_character_clamps_before_the_newline(self):
        self.assertEqual(
            protocol.position_to_offset('a\n\n', {'line': 1, 'character': 99}),
            2)
        self.assertEqual(
            protocol.position_to_offset(
                'a\r\nb', {'line': 0, 'character': 99}),
            1)

    def test_crlf_line_end_excludes_carriage_return(self):
        text = 'a\r\nb'
        self.assertEqual(
            protocol.offset_to_position(text, 2),
            {'line': 0, 'character': 1})
        self.assertEqual(
            protocol.position_to_offset(
                text, {'line': 0, 'character': 1}),
            1)
        self.assertEqual(
            protocol.offset_to_position(text, 3),
            {'line': 1, 'character': 0})

    def test_uri_round_trip(self):
        path = '/tmp/a b/ü.typ'
        uri = protocol.path_to_uri(path)
        self.assertTrue(uri.startswith('file://'))
        self.assertEqual(protocol.uri_to_path(uri), os.path.abspath(path))


class TypstInterpreterErrorNoticeTest(unittest.TestCase):
    '''Typst 起不来时 toast 只提示一次，避免每轮自动构建复读。'''

    def _load(self):
        path = Path(REPO) / 'setzer/document/build_system/typst/typst_build_system.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'TypstBuildSystem')
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == '_notify_interpreter_error')
        namespace = {'toast': mock.Mock()}
        exec(compile(ast.Module(body=[method], type_ignores=[]),
                     str(path), 'exec'), namespace)
        return namespace

    def test_notice_fires_once(self):
        namespace = self._load()
        build_system = SimpleNamespace(_interpreter_error_notified=False)
        namespace['_notify_interpreter_error'](build_system, 'typst missing')
        namespace['_notify_interpreter_error'](build_system, 'typst missing')
        namespace['toast'].show.assert_called_once()


class TypstSharedUiInterfaceTest(unittest.TestCase):
    '''TypstBuildSystem 的兼容方法必须遵守共享界面所依赖的 BuildSystem 契约。'''

    def _load_method(self, name):
        path = Path(REPO) / 'setzer/document/build_system/typst/typst_build_system.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'TypstBuildSystem')
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == name)
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]),
                     str(path), 'exec'), namespace)
        return namespace[name]

    def test_describe_interpreter_returns_engine_and_source_pair(self):
        describe = self._load_method('describe_interpreter')
        self.assertEqual(describe(SimpleNamespace()), ('typst', None))

    def test_describe_interpreter_fallback_exists_for_shared_menu(self):
        fallback = self._load_method('describe_interpreter_fallback')
        self.assertIsNone(fallback(SimpleNamespace()))


if __name__ == '__main__':
    unittest.main()
