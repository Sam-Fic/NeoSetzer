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

import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import builtins
builtins._ = lambda text: text

from setzer.document.build_system.typst import typst_log_parser
from setzer.document.build_system.typst import builder_build_typst
from setzer.document.parser.parser_typst import ParserTypst
from setzer.typst.lsp import protocol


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
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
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


class FakeDocument(object):

    def __init__(self, text):
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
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

    def test_uri_round_trip(self):
        path = '/tmp/a b/ü.typ'
        uri = protocol.path_to_uri(path)
        self.assertTrue(uri.startswith('file://'))
        self.assertEqual(protocol.uri_to_path(uri), os.path.abspath(path))


if __name__ == '__main__':
    unittest.main()
