#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This file is part of NeoSetzer.
#
# NeoSetzer is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# NeoSetzer is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with NeoSetzer. If not, see <https://www.gnu.org/licenses/>.

'''biber 阶段必须把 .blg 与退出码变成可见的构建错误。

biber 构建器依赖 builder_build → ServiceLocator → gi，不能直接 import；
这里沿用仓库里的 ast 提取方式，把被测方法放进隔离命名空间执行。
'''

import ast
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
BIBER_BUILDER = 'setzer/document/build_system/builder/builder_build_biber.py'
BUILD_SYSTEM = 'setzer/document/build_system/build_system.py'

BIBER_LOG_ITEM_REGEX = re.compile(r'^(ERROR|WARN|FATAL)\s*-\s*(.*)$')
ANSI_ESCAPE_REGEX = re.compile(r'\x1b\[[0-9;]*m')


def load_methods(relative_path, class_name, method_names, namespace):
    '''把类里的若干方法抽出来 exec 到隔离 namespace，返回函数集合。'''
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    wanted = [node for node in cls.body if isinstance(node, ast.FunctionDef)
              and node.name in method_names]
    for node in wanted:
        # staticmethod/classmethod 描述符在测试里没有意义，直接取裸函数。
        node.decorator_list = []
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(source), 'exec'),
         namespace)
    return SimpleNamespace(**{node.name: namespace[node.name] for node in wanted})


class FakeQuery:
    def __init__(self, force_building_to_stop=False):
        self.tex_filename = '/proj/main.tex'
        self.jobs = list()
        self.force_building_to_stop = force_building_to_stop
        self.biber_data = {'ran_on_files': []}
        self.biber_log_messages = {'error': list(), 'warning': list(), 'badbox': list()}
        self.build_result = None


class FakeProcess:
    '''合成本轮 biber 行为：communicate 时才“写出” .blg。'''

    def __init__(self, returncode=0, output=b'', log_text=None):
        self.returncode = returncode
        self.output = output
        self.log_text = log_text
        self.pid = 12345

    def communicate(self):
        # run() 在本调用前已删掉旧 .blg；这里模拟本轮新写出的日志。
        return self.output, None


class BiberBuilderTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.builder = None
        self.process = None

    def load_builder(self):
        namespace = {
            'os': os,
            're': re,
            'subprocess': subprocess,
            'builder_build': SimpleNamespace(
                popen_group=self.spawn,
                build_env=lambda: {}),
            'sandbox': SimpleNamespace(host_fallback_argv=lambda argv: argv),
            '_BIBER_LOG_ITEM_REGEX': BIBER_LOG_ITEM_REGEX,
            '_ANSI_ESCAPE_REGEX': ANSI_ESCAPE_REGEX,
        }
        funcs = load_methods(
            BIBER_BUILDER, 'BuilderBuildBiber',
            {'run', 'parse_biber_log', '_describe_biber_failure'}, namespace)
        builder = SimpleNamespace(process=None)
        builder._wait_for_terminating = lambda: None
        builder.get_output_directory = lambda query: self.tmp.name
        builder.get_output_filename = lambda query, ending: self.log_path(ending)
        builder.cleanup_files = lambda query: None
        builder.throw_build_error = self.throw_build_error
        builder.stop_running = lambda: setattr(builder, 'process', None)
        builder.parse_biber_log = lambda query, path: funcs.parse_biber_log(
            builder, query, path)
        builder._describe_biber_failure = funcs._describe_biber_failure
        builder.run = lambda query: funcs.run(builder, query)
        self.builder = builder
        return builder

    def spawn(self, *args, **kwargs):
        return self.process

    @staticmethod
    def throw_build_error(query, error, error_arg):
        query.build_result = {'error': error, 'error_arg': error_arg}

    def log_path(self, ending='.blg'):
        return os.path.join(self.tmp.name, 'main' + ending)

    def write_log(self, text):
        with open(self.log_path(), 'wb') as log_file:
            log_file.write(text.encode('utf-8'))

    def run_builder(self, returncode=0, output=b'', log_text=None,
                    force_stop=False):
        builder = self.load_builder()
        self.process = FakeProcess(returncode, output)
        if log_text is not None:
            # 模拟 biber 在进程运行期间写日志：run() 先删旧文件，所以必须
            # 在 communicate 时才落盘本轮内容。
            def communicate():
                self.write_log(log_text)
                return self.process.output, None
            self.process.communicate = communicate
        query = FakeQuery(force_building_to_stop=force_stop)
        builder.run(query)
        return query

    def test_parses_errors_and_warnings_and_ignores_summary(self):
        query = self.run_builder(
            returncode=0,
            log_text=(
                'INFO - This is Biber 2.19\n'
                'WARN - I didn\'t find a database entry for \'ghost\' (section 0)\n'
                'ERROR - Cannot find \'refs.bib\'!\n'
                'ERROR - BibTeX subsystem: /tmp/refs.bib_42.utf8, line 7, '
                'syntax error: found "}", expected ","\n'
                'INFO - ==== Summary of Biber run ====\n'
                'INFO - WARNINGS: 1\n'
                'INFO - ERRORS: 2\n'))

        self.assertEqual([item[2] for item in query.biber_log_messages['error']], [
            "Cannot find 'refs.bib'!",
            'BibTeX subsystem: /tmp/refs.bib_42.utf8, line 7, '
            'syntax error: found "}", expected ","',
        ])
        self.assertEqual([item[2] for item in query.biber_log_messages['warning']], [
            "I didn't find a database entry for 'ghost' (section 0)",
        ])
        self.assertEqual(query.jobs, ['build_latex'])

    def test_parses_fatal_as_error_and_resets_previous_messages(self):
        query = FakeQuery()
        query.biber_log_messages['error'].append(('Error', -1, 'stale'))
        self.write_log('FATAL - biber crashed\n')
        builder = self.load_builder()
        builder.parse_biber_log(query, self.log_path())

        self.assertEqual(query.biber_log_messages['error'],
                         [('Error', -1, 'biber crashed')])
        self.assertEqual(query.biber_log_messages['warning'], [])

    def test_nonzero_exit_without_log_error_reports_exit_code_and_output(self):
        query = self.run_builder(
            returncode=2,
            output=(b"Can't locate PAR.pm in @INC\n"
                    b'END failed--call queue aborted.\n'))

        self.assertEqual(len(query.biber_log_messages['error']), 1)
        message = query.biber_log_messages['error'][0][2]
        self.assertIn('status 2', message)
        self.assertIn("Can't locate PAR.pm", message)
        self.assertIn('END failed--call queue aborted.', message)
        self.assertEqual(query.jobs, ['build_latex'])

    def test_nonzero_exit_without_output_synthesizes_generic_error(self):
        query = self.run_builder(returncode=1)

        self.assertEqual(query.biber_log_messages['error'], [
            ('Error', -1, 'Biber exited with status 1 without reporting an error.'),
        ])

    def test_nonzero_exit_does_not_duplicate_a_parsed_error(self):
        query = self.run_builder(
            returncode=1,
            output=b'irrelevant\n',
            log_text="ERROR - Cannot find 'refs.bib'!\n")

        self.assertEqual(query.biber_log_messages['error'], [
            ('Error', -1, "Cannot find 'refs.bib'!"),
        ])

    def test_failure_summary_prefers_actionable_output_lines(self):
        output = (b'noise line\n' * 10
                  + b"Can't locate PAR.pm in @INC\n"
                  + b'more noise\n' * 10)
        query = self.run_builder(returncode=2, output=output)

        message = query.biber_log_messages['error'][0][2]
        self.assertIn("Can't locate PAR.pm", message)
        self.assertNotIn('noise line', message)

    def test_successful_run_keeps_warnings(self):
        query = self.run_builder(
            returncode=0,
            log_text="WARN - Overwriting field 'year'\n")

        self.assertEqual(query.biber_log_messages['error'], [])
        self.assertEqual(len(query.biber_log_messages['warning']), 1)

    def test_stale_log_from_previous_run_is_not_used(self):
        self.write_log("ERROR - stale error from an earlier run\n")
        query = self.run_builder(returncode=0, log_text=None)

        self.assertEqual(query.biber_log_messages['error'], [])
        self.assertEqual(query.jobs, ['build_latex'])

    def test_stop_before_wait_skips_parsing_and_latex_rerun(self):
        query = self.run_builder(
            returncode=0,
            log_text="ERROR - must not be read\n",
            force_stop=True)

        self.assertEqual(query.biber_log_messages, {
            'error': list(), 'warning': list(), 'badbox': list()})
        self.assertEqual(query.jobs, [])


class SetBuildLogItemsStageTest(unittest.TestCase):

    def test_biber_messages_get_their_own_stage_and_count_as_errors(self):
        namespace = {
            'os': os,
            'ServiceLocator': SimpleNamespace(get_workspace=lambda: None),
        }
        funcs = load_methods(BUILD_SYSTEM, 'BuildSystem',
                             {'set_build_log_items'}, namespace)
        build_system = SimpleNamespace(
            document=SimpleNamespace(filename='/proj/main.tex'),
            build_log_data=None,
            build_log_mtime=None)
        log_items = {
            '/proj/main.tex': {'error': [], 'warning': [], 'badbox': []},
            'BibTeX': {'error': [], 'warning': [], 'badbox': []},
            'Biber': {
                'error': [('Error', -1, "Cannot find 'refs.bib'!")],
                'warning': [('Warning', -1, 'missing entry')],
                'badbox': [],
            },
        }
        funcs.set_build_log_items(build_system, log_items)

        self.assertEqual(build_system.build_log_data['error_count'], 1)
        self.assertEqual(build_system.build_log_data['warning_count'], 1)
        self.assertIn(
            ('Error', 'Biber', 'Biber', -1, "Cannot find 'refs.bib'!"),
            build_system.build_log_data['items'])
        self.assertIn(
            ('Warning', 'Biber', 'Biber', -1, 'missing entry'),
            build_system.build_log_data['items'])


if __name__ == '__main__':
    unittest.main()
