#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
#
'''chktex 输出解析、问题定位与调度测试。

解析/定位模块不 import gi，可直接在 headless 环境运行；调度用例从
chktex.py 抽取方法 AST 执行，避免导入 GTK 依赖。
'''

import ast
import copy
from pathlib import Path
import threading
import types
import unittest
from unittest.mock import Mock, patch

from setzer.document.chktex.chktex_parser import (
    FORMAT_STRING,
    build_chktex_args,
    build_line_messages,
    locate_span,
    parse_chktex_output,
)


class ParseChktexOutputTest(unittest.TestCase):

    def test_normal_warning(self):
        issues = parse_chktex_output('3:8:Warning:1:Command terminated with space.\t\\LaTeX\n')
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue.line, 3)
        self.assertEqual(issue.column, 8)
        self.assertEqual(issue.kind, 'Warning')
        self.assertEqual(issue.number, 1)
        self.assertEqual(issue.message, 'Command terminated with space.')
        self.assertEqual(issue.data, '\\LaTeX')

    def test_message_with_colons_survives(self):
        # 消息文本含冒号：左侧只取前 4 个字段，其余整体归为消息。
        issues = parse_chktex_output('5:1:Warning:12:Note: use of "..." instead of \\ldots\tfoo\n')
        self.assertEqual(issues[0].message, 'Note: use of "..." instead of \\ldots')

    def test_data_with_colons_and_spaces(self):
        # 违规文本放在行尾 TAB 之后，冒号/空格不受字段切分干扰。
        issues = parse_chktex_output('7:3:Warning:24:Wrong label style\t\\label{fig:intro_2}\n')
        self.assertEqual(issues[0].data, '\\label{fig:intro_2}')

    def test_empty_data(self):
        issues = parse_chktex_output('2:1:Message:44:Some advice\t\n')
        self.assertEqual(issues[0].data, '')
        self.assertEqual(issues[0].kind, 'Message')

    def test_column_zero_becomes_none(self):
        issues = parse_chktex_output('9:0:Warning:8:Suspicious\tfoo\n')
        self.assertIsNone(issues[0].column)

    def test_file_level_line_zero_parsed(self):
        issues = parse_chktex_output('0:0:Warning:13:You should have a \\documentclass\t\n')
        self.assertEqual(issues[0].line, 0)
        self.assertEqual(issues[0].message, 'You should have a \\documentclass')

    def test_multiple_issues_order_preserved(self):
        text = (
            '1:1:Warning:8:Should be lowercase\ta\n'
            '2:5:Error:18:Intended use of \\ldots\tb\n'
            '2:9:Message:1:Note\tc\n'
        )
        issues = parse_chktex_output(text)
        self.assertEqual([issue.line for issue in issues], [1, 2, 2])
        self.assertEqual([issue.kind for issue in issues], ['Warning', 'Error', 'Message'])

    def test_banner_and_noise_skipped(self):
        text = (
            'ChkTeX v1.7.6 (Aurora)\n'
            '\n'
            'No tab here\n'
            'not:numbered:correctly\n'
            'x:y:z:Warning:not-a-number:msg\tdata\n'
            '-1:1:x:Warning:1:Negative line\tdata\n'
        )
        self.assertEqual(parse_chktex_output(text), ())

    def test_crlf_input(self):
        issues = parse_chktex_output('4:2:Warning:1:Cmd terminated\t\\emph\r\n')
        self.assertEqual(issues[0].data, '\\emph')

    def test_unicode_data(self):
        issues = parse_chktex_output('6:10:Warning:1:Message here\t中文文本\n')
        self.assertEqual(issues[0].data, '中文文本')
        self.assertEqual(issues[0].message, 'Message here')

    def test_empty_output(self):
        self.assertEqual(parse_chktex_output(''), ())
        self.assertEqual(parse_chktex_output('\n\n'), ())


class LocateSpanTest(unittest.TestCase):

    def test_data_found_at_column(self):
        # column 为 1-based：第 7 列即字符偏移 6（'\\' 的位置）。
        line = r'Hello \LaTeX is great'
        self.assertEqual(locate_span(line, 7, r'\LaTeX'), (6, 12))

    def test_multibyte_column_mismatch_falls_back(self):
        # chktex 列号在多字节字符前可能按字节计：列号作字符偏移会指偏，
        # 回退「从行首全文找 data」仍能定位到正确区间。
        line = '中文注解 \\emph{强调} 后续'
        self.assertEqual(locate_span(line, 20, '\\emph{强调}'), (5, 14))

    def test_repeated_data_uses_column_hint(self):
        # 第二处 \emph 起于字符偏移 14（即第 15 列）。
        line = r'\emph{a} plus \emph{b}'
        self.assertEqual(locate_span(line, 15, r'\emph'), (14, 19))
        self.assertEqual(locate_span(line, 1, r'\emph'), (0, 5))

    def test_data_not_found_returns_whole_line(self):
        self.assertEqual(locate_span('some line', 3, 'missing'), (0, 9))

    def test_empty_data_returns_whole_line(self):
        self.assertEqual(locate_span('abc', 2, ''), (0, 3))

    def test_column_none_or_zero(self):
        self.assertEqual(locate_span('abcdef', None, 'cde'), (2, 5))
        self.assertEqual(locate_span('abcdef', 0, 'cde'), (2, 5))


class BuildLineMessagesTest(unittest.TestCase):

    def test_grouping_and_format(self):
        from setzer.document.chktex.chktex_parser import ChktexIssue
        issues = (
            ChktexIssue(3, 8, 'Warning', 1, 'Command terminated with space.', 'x'),
            ChktexIssue(3, 1, 'Warning', 24, 'Wrong label style', 'y'),
            ChktexIssue(5, 0, 'Error', 18, 'Intended use of \\ldots', 'z'),
        )
        messages = build_line_messages(issues)
        self.assertEqual(messages, {
            3: ('Warning 1: Command terminated with space.',
                'Warning 24: Wrong label style'),
            5: ('Error 18: Intended use of \\ldots',),
        })

    def test_file_level_line_zero_excluded(self):
        from setzer.document.chktex.chktex_parser import ChktexIssue
        issues = (ChktexIssue(0, None, 'Warning', 13, 'File level', ''),)
        self.assertEqual(build_line_messages(issues), {})


class BuildChktexArgsTest(unittest.TestCase):

    def test_args_shape(self):
        args = build_chktex_args()
        self.assertEqual(args[0], 'chktex')
        self.assertIn('-q', args)
        self.assertIn('-wall', args)
        # -f 的值与 flag 分开传，值里含 TAB（与 FORMAT_STRING 一致）。
        self.assertEqual(args[-2], '-f')
        self.assertEqual(args[-1], FORMAT_STRING)
        self.assertIn('\t', FORMAT_STRING)
        self.assertIn('%s', FORMAT_STRING)

    def test_format_uses_error_text_not_length(self):
        # chktex 的 %d 是错误长度（数字），%s 才是违规文本。误用 %d 时
        # 解析出的 data 是 "6" 之类的长度，locate_span 会退化为整行。
        self.assertNotIn('%d', FORMAT_STRING)
        self.assertTrue(FORMAT_STRING.rstrip('\n').endswith('\t%s'))


class ChktexSchedulingTest(unittest.TestCase):
    '''直接从源码抽取调度方法，避免 import chktex.py（依赖 gi）。'''

    @classmethod
    def setUpClass(cls):
        path = (Path(__file__).resolve().parents[2]
                / 'setzer/document/chktex/chktex.py')
        tree = ast.parse(path.read_text(encoding='utf-8'))
        cls.class_node = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'ChktexLinter')
        cls.method_names = {
            'on_settings_changed', '_apply_settings', 'on_buffer_changed',
            '_on_debounce_timeout', 'schedule_recheck', '_cancel_work',
        }

    def load_linter(self, glib):
        class_node = copy.deepcopy(self.class_node)
        class_node.name = 'ChktexLinterHarness'
        class_node.body = [
            node for node in class_node.body
            if isinstance(node, ast.FunctionDef)
            and node.name in self.method_names]
        # on_buffer_changed 的默认延迟来自模块级常量；只抽取类方法时必须
        # 一并带上，否则首次输入就会 NameError。
        debounce = ast.Assign(
            targets=[ast.Name(id='_DEBOUNCE_MS', ctx=ast.Store())],
            value=ast.Constant(value=800))
        namespace = {'GLib': glib, 'threading': threading}
        module = ast.Module(body=[debounce, class_node], type_ignores=[])
        ast.fix_missing_locations(module)
        exec(compile(module, '<chktex-harness>', 'exec'), namespace)
        linter = namespace['ChktexLinterHarness']()
        linter.enabled = True
        linter._is_shutdown = False
        linter._generation = 0
        linter._debounce_id = None
        linter.settings = Mock()
        linter.is_available = Mock(return_value=True)
        linter._clear_results = Mock()
        linter.buffer = Mock()
        linter.buffer.get_start_iter.return_value = 'start'
        linter.buffer.get_end_iter.return_value = 'end'
        linter.buffer.get_text.return_value = '\\LaTeX'
        return linter

    def make_glib(self):
        glib = types.SimpleNamespace()
        glib.pending = {}
        glib.next_id = 0

        def timeout_add(delay, callback):
            glib.next_id += 1
            source_id = glib.next_id
            glib.pending[source_id] = callback
            return source_id

        def remove(source_id):
            glib.pending.pop(source_id, None)

        glib.timeout_add = timeout_add
        glib.Source = types.SimpleNamespace(remove=remove)
        return glib

    def test_typing_invalidates_inflight_result_and_single_debounce(self):
        glib = self.make_glib()
        linter = self.load_linter(glib)
        with patch('threading.Thread') as thread_cls:
            linter.schedule_recheck()
        self.assertIsNone(linter._debounce_id)
        first_generation = linter._generation
        thread_cls.assert_called_once()

        linter.on_buffer_changed(linter.buffer)
        first_source = linter._debounce_id
        self.assertIn(first_source, glib.pending)
        self.assertGreater(linter._generation, first_generation)
        stale_generation = linter._generation

        # 再次输入只保留最新防抖，同时继续推进 generation。
        linter.on_buffer_changed(linter.buffer)
        self.assertNotIn(first_source, glib.pending)
        self.assertEqual(len(glib.pending), 1)
        self.assertGreater(linter._generation, stale_generation)

    def test_explicit_recheck_cancels_pending_debounce(self):
        glib = self.make_glib()
        linter = self.load_linter(glib)
        linter.on_buffer_changed(linter.buffer)
        debounce_id = linter._debounce_id
        with patch('threading.Thread') as thread_cls:
            linter.schedule_recheck()
        self.assertNotIn(debounce_id, glib.pending)
        self.assertIsNone(linter._debounce_id)
        thread_cls.assert_called_once()

    def test_settings_reset_none_reapplies_current_value(self):
        glib = self.make_glib()
        linter = self.load_linter(glib)
        linter._apply_settings = Mock()
        linter.on_settings_changed(
            linter.settings, ('preferences', None, None))
        linter._apply_settings.assert_called_once_with()

    def test_unrelated_settings_are_ignored(self):
        glib = self.make_glib()
        linter = self.load_linter(glib)
        linter._apply_settings = Mock()
        linter.on_settings_changed(
            linter.settings, ('preferences', 'spellchecking_enabled', True))
        linter.on_settings_changed(
            linter.settings, ('view', 'chktex_enabled', True))
        linter._apply_settings.assert_not_called()


if __name__ == '__main__':
    unittest.main()
