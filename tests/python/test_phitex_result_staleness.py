#!/usr/bin/env python3
# coding: utf-8
#
# PhiTeX live 的一次构建结果不得由两次构建的数据拼成。
#
# `session wait` 的语义是"等一次读过当前磁盘字节的构建"：它按内容 hash 命中，
# 内容改回曾经编译成功的字节（把写坏的那行删掉/撤销）时会立刻拿**旧构建**作答；
# 而 `session problems` / `status` 永远报"最后一次构建"，且没有任何选项能锁定
# build 号。实测 phitex 1.0.4：
#
#   写入 GOOD(曾成功)  wait: build=17 ok=True errs=0 | problems: build=19 n=2
#   1.5s 后            wait: build=17 ok=True errs=0 | problems: build=17 n=0
#
# 混用两者的后果正是用户报的症状：改对了仍显示上一次失败（自动编译看起来
# "没重编"，而它只由用户编辑触发，于是只能手动 F5）；反向则对有错的文档报
# 成功，并可能交付上一次成功的旧 PDF。
#
# 断言全部走 ast 提取 + exec 隔离（python 测试不能 import 带 gi 的顶层模块），
# 与 test_phitex_error_resilience.py 同范式。

import ast
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
BUILD_SYSTEM = 'setzer/document/build_system/build_system.py'
BUILDER = 'setzer/document/build_system/builder/builder_build_latex.py'
AUTO_BUILD = 'setzer/workspace/auto_build/auto_build.py'

import setzer.document.build_system.phitex_session.phitex_session as ps


def load_methods(relative_path, class_name, method_names, namespace):
    '''把类里的若干方法抽出来 exec 到隔离 namespace，返回 SimpleNamespace。'''
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    wanted = [node for node in cls.body if isinstance(node, ast.FunctionDef)
              and node.name in method_names]
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(source), 'exec'),
         namespace)
    return SimpleNamespace(**{node.name: namespace[node.name] for node in wanted})


class FakeQuery:
    def __init__(self):
        self.tex_filename = '/proj/main.tex'
        self.jobs = ['build_latex']
        self.force_building_to_stop = False
        self.build_data = {'additional_arguments': '', 'enable_synctex': True,
                           'latex_interpreter': 'phitex'}
        self.build_result_lock = threading.Lock()
        self.build_result = None
        self.forward_sync_result = None
        self.backward_sync_result = None
        self.log_messages = dict()
        self.bibtex_log_messages = {'error': [], 'warning': [], 'badbox': []}
        self.error_count = 0
        self.can_sync = False

    def get_build_result(self):
        return self.build_result

    def get_forward_sync_result(self):
        return self.forward_sync_result

    def get_backward_sync_result(self):
        return self.backward_sync_result


class FakeSession:
    '''run_via_phitex_session 用到的 session 面，按顺序吐 status / payload。'''

    def __init__(self, tex_filename='/proj/main.tex', output_directory='/proj/out',
                 enable_synctex=True, additional_arguments='', phitex_engine='auto'):
        self.tex_filename = tex_filename
        self.output_directory = output_directory
        self.enable_synctex = enable_synctex
        self.additional_arguments = additional_arguments
        self.phitex_engine = phitex_engine
        self.pid = 4242
        self.build_results = [(True, dict())]
        self.problems_payloads = [{'build': None, 'problems': []}]
        self.build_calls = 0
        self.payload_calls = 0
        self.pdf_path_calls = list()

    @property
    def config_signature(self):
        return (self.tex_filename, self.output_directory, self.enable_synctex,
                self.additional_arguments, self.phitex_engine)

    def start(self):
        return True

    def build(self, timeout=None):
        index = min(self.build_calls, len(self.build_results) - 1)
        self.build_calls += 1
        return self.build_results[index]

    def problems_payload(self):
        index = min(self.payload_calls, len(self.problems_payloads) - 1)
        self.payload_calls += 1
        return self.problems_payloads[index]

    def problems(self):
        payload = self.problems_payload()
        if not isinstance(payload, dict):
            return None
        return payload.get('problems')

    def status(self):
        return self.build_results[-1][1]

    def pdf_path(self, status=None, materialize=True):
        self.pdf_path_calls.append((status, materialize))
        if not materialize:
            return None
        return '/proj/out/main.pdf'

    def alive(self):
        return True


def rich_problem(line=42, message='Reference undefined', severity='warning',
                 kind='reference'):
    return {'kind': kind, 'severity': severity, 'file': 'main.tex',
            'line': line, 'message': message}


class BuilderStalenessTest(unittest.TestCase):
    '''status（wait）与 problems（最后一次构建）必须同构建才能混用。'''

    def setUp(self):
        self.phitex = SimpleNamespace(
            PhitexSession=FakeSession,
            to_log_messages=ps.to_log_messages,
            build_succeeded=ps.build_succeeded)
        self.fns = load_methods(
            BUILDER, 'BuilderBuildLaTeX',
            {'run_via_phitex_session', '_revive_phitex_session',
             '_phitex_problems_for_status', '_phitex_status_problems'},
            {'phitex_session': self.phitex, 'time': time})

    def builder(self, session):
        holder = SimpleNamespace(phitex_session=session,
                                 copy_synctex_file=mock.Mock(return_value=False),
                                 _is_pdf_valid=mock.Mock(return_value=True),
                                 stop_phitex_session=mock.Mock(),
                                 _PROBLEMS_ALIGN_ATTEMPTS=3,
                                 _PROBLEMS_ALIGN_SLEEP_S=0)
        holder._revive_phitex_session = mock.Mock(return_value=None)
        status_problems = getattr(self.fns._phitex_status_problems, '__func__',
                                  self.fns._phitex_status_problems)
        holder._phitex_status_problems = lambda status: status_problems(status)
        holder._phitex_problems_for_status = (
            lambda s, status, query: self.fns._phitex_problems_for_status(
                holder, s, status, query))
        return holder

    def run_build(self, session, query=None):
        query = query or FakeQuery()
        builder = self.builder(session)
        result = self.fns.run_via_phitex_session(
            builder, query, '/proj/out', True)
        return result, builder, query

    def test_newer_problems_cannot_make_a_broken_document_look_successful(self):
        '''wait 说这次构建有错，problems 却来自更新的成功构建：必须按有错处理。'''
        broken = {'build': 7, 'errors': 2, 'ok': False, 'pdf': None,
                  'root': '/proj',
                  'problems': [{'message': 'Boom', 'severity': 'error'}]}
        session = FakeSession()
        session.build_results = [(True, broken)]
        session.problems_payloads = [{'build': 15, 'problems': []}]

        result, _, query = self.run_build(session)

        self.assertTrue(result)
        self.assertEqual(query.error_count, 1)
        self.assertIsNone(query.build_result['pdf_filename'])
        self.assertIsNone(query.phitex_session)
        # 确实不同步：交给上层补一次重查，而不是等用户手动 F5。
        self.assertTrue(query.phitex_result_stale)
        self.assertEqual(query.phitex_build_number, 7)

    def test_old_problems_do_not_keep_a_fixed_document_failing(self):
        '''改对之后 wait 命中旧的成功构建，problems 仍是上一次失败：不得报失败。'''
        fixed = {'build': 17, 'errors': 0, 'ok': True, 'pdf': './main.pdf',
                 'root': '/proj', 'problems': []}
        session = FakeSession()
        session.build_results = [(True, fixed)]
        session.problems_payloads = [{'build': 19, 'problems': [
            {'kind': 'error', 'severity': 'error', 'file': 'main.tex',
             'line': 3, 'message': 'File ended while scanning'}]}]

        result, _, query = self.run_build(session)

        self.assertTrue(result)
        self.assertEqual(query.error_count, 0)
        self.assertEqual(query.build_result['pdf_filename'], '/proj/out/main.pdf')
        self.assertIsNotNone(query.phitex_session)
        self.assertTrue(query.phitex_result_stale)

    def test_mismatch_is_resolved_by_waiting_for_the_watch(self):
        '''watch 追上后重问 wait 就能对齐：对齐后采用带行号的那份问题列表。'''
        old = {'build': 17, 'errors': 0, 'ok': True, 'pdf': './main.pdf',
               'root': '/proj', 'problems': []}
        fresh = {'build': 19, 'errors': 0, 'ok': True, 'pdf': './main.pdf',
                 'root': '/proj', 'problems': []}
        session = FakeSession()
        session.build_results = [(True, old), (True, fresh)]
        # 第一次 problems 报的是"最后一次构建"（19），与 wait 的 17 错配；
        # 重问 wait 拿到 19 之后，同一份 payload 就对上了。
        session.problems_payloads = [{'build': 19, 'problems': [rich_problem()]},
                                     {'build': 19, 'problems': [rich_problem()]}]

        result, _, query = self.run_build(session)

        self.assertTrue(result)
        self.assertFalse(query.phitex_result_stale)
        self.assertEqual(query.phitex_build_number, 19)
        self.assertEqual(session.build_calls, 2)
        # 带行号的那份被采用（status 自带的摘要列表里没有这一条）。
        warnings = query.build_result['log_messages']['/proj/main.tex']['warning']
        self.assertEqual(warnings[0][1], 42)

    def test_status_errors_win_over_an_empty_problem_list(self):
        '''status 说有错、问题列表却空：不能当成功（列表可能被摘要化）。'''
        broken = {'build': 5, 'errors': 2, 'ok': False, 'pdf': None,
                  'root': '/proj', 'problems': []}
        session = FakeSession()
        session.build_results = [(True, broken)]
        session.problems_payloads = [{'build': 5, 'problems': []}]

        result, _, query = self.run_build(session)

        self.assertTrue(result)
        self.assertEqual(query.error_count, 1)
        self.assertIsNone(query.build_result['pdf_filename'])
        self.assertFalse(query.phitex_result_stale)

    def test_aligned_problems_are_used_without_any_retry(self):
        '''同构建时不该多问一次 wait（每轮构建的子进程开销实测 ~6ms/条）。'''
        status = {'build': 21, 'errors': 0, 'ok': True, 'pdf': './main.pdf',
                  'root': '/proj', 'problems': []}
        session = FakeSession()
        session.build_results = [(True, status)]
        session.problems_payloads = [{'build': 21, 'problems': [rich_problem()]}]

        _, _, query = self.run_build(session)

        self.assertEqual(session.build_calls, 1)
        self.assertFalse(query.phitex_result_stale)

    def test_failed_status_never_materializes_a_stale_pdf(self):
        '''失败构建的 status['pdf'] 为 null：不得退到 `session pdf` 取旧 PDF。'''
        broken = {'build': 9, 'errors': 1, 'ok': False, 'pdf': None,
                  'root': '/proj',
                  'problems': [{'message': 'Boom', 'severity': 'error'}]}
        session = FakeSession()
        session.build_results = [(True, broken)]
        session.problems_payloads = [{'build': 9, 'problems': [
            {'kind': 'error', 'severity': 'error', 'file': 'main.tex',
             'line': 3, 'message': 'Boom'}]}]

        _, _, query = self.run_build(session)

        self.assertEqual(query.error_count, 1)
        self.assertIsNone(query.build_result['pdf_filename'])
        self.assertEqual(session.pdf_path_calls, [])


class PdfPathMaterializeTest(unittest.TestCase):
    '''session 层：materialize=False 时不许用 `session pdf` 物化旧产物。'''

    def setUp(self):
        self.session = ps.PhitexSession('/proj/main.tex', None, False)
        self.session.pid = 1

    def test_failed_build_does_not_fall_back_to_session_pdf(self):
        with mock.patch.object(self.session, '_call') as call:
            path = self.session.pdf_path({'pdf': None, 'errors': 2, 'ok': False},
                                         materialize=False)
        self.assertIsNone(path)
        call.assert_not_called()

    def test_status_without_a_pdf_key_still_materializes(self):
        '''老版本 status 里没有 pdf 字段时保留原行为。'''
        with mock.patch.object(self.session, '_call',
                               return_value=(0, '/proj/./main.pdf\n')) as call:
            path = self.session.pdf_path({'ok': True}, materialize=True)
        self.assertEqual(path, '/proj/main.pdf')
        call.assert_called_once()

    def test_problems_payload_carries_the_build_number(self):
        payload = {'build': 19, 'problems': [rich_problem()]}
        with mock.patch.object(self.session, '_call',
                               return_value=(1, ps.json.dumps(payload))):
            self.assertEqual(self.session.problems_payload(), payload)
        with mock.patch.object(self.session, '_call',
                               return_value=(1, ps.json.dumps(payload))):
            self.assertEqual(self.session.problems()[0]['line'], 42)


class FreshnessNotificationTest(unittest.TestCase):
    '''BuildSystem 把"结果不同步"交给 AutoBuild，而不是等用户手动 F5。'''

    def setUp(self):
        self.fns = load_methods(
            BUILD_SYSTEM, 'BuildSystem', {'_note_phitex_result_freshness'},
            {'ServiceLocator': SimpleNamespace(get_workspace=lambda: self.workspace)})

    def build_system(self):
        self.workspace = SimpleNamespace(
            auto_build=SimpleNamespace(schedule_result_recheck=mock.Mock(),
                                       clear_result_recheck=mock.Mock()))
        document = SimpleNamespace(filename='/proj/main.tex')
        return SimpleNamespace(document=document)

    def test_stale_result_schedules_a_recheck(self):
        build_system = self.build_system()
        self.fns._note_phitex_result_freshness(build_system, True, 17)
        self.workspace.auto_build.schedule_result_recheck.assert_called_once_with(
            build_system.document)
        self.assertTrue(build_system.phitex_result_stale)
        self.assertEqual(build_system.last_phitex_build_number, 17)

    def test_fresh_result_clears_the_recheck_budget(self):
        build_system = self.build_system()
        self.fns._note_phitex_result_freshness(build_system, False, 19)
        self.workspace.auto_build.clear_result_recheck.assert_called_once_with(
            build_system.document)
        self.workspace.auto_build.schedule_result_recheck.assert_not_called()
        self.assertFalse(build_system.phitex_result_stale)

    def test_non_phitex_queries_are_not_touched(self):
        build_system = self.build_system()
        self.fns._note_phitex_result_freshness(build_system, False, None)
        self.workspace.auto_build.schedule_result_recheck.assert_not_called()
        self.workspace.auto_build.clear_result_recheck.assert_not_called()

    def test_a_broken_auto_build_never_breaks_the_result(self):
        build_system = self.build_system()
        self.workspace.auto_build.schedule_result_recheck.side_effect = \
            RuntimeError('boom')
        self.fns._note_phitex_result_freshness(build_system, True, 17)
        self.assertTrue(build_system.phitex_result_stale)


class Doc:
    '''文档替身：要能当字典键（SimpleNamespace 定义了 __eq__，不可哈希）。'''

    def __init__(self, filename='/p/main.tex'):
        self._filename = filename

    def get_filename(self):
        return self._filename


class RecheckSchedulingTest(unittest.TestCase):
    '''AutoBuild 的自愈重查：有上限、尊重开关与未命名文档。'''

    def setUp(self):
        self.fns = load_methods(
            AUTO_BUILD, 'AutoBuild',
            {'schedule_result_recheck', 'clear_result_recheck'}, {})

    def auto_build(self, enabled=True, filename='/p/main.tex', open_documents=None):
        document = Doc(filename)
        self.document = document
        self.workspace = SimpleNamespace(
            open_documents=[document] if open_documents is None else open_documents)
        return SimpleNamespace(
            workspace=self.workspace,
            _recheck_counts={},
            MAX_RECHECKS=3,
            RECHECK_DELAY_MS=700,
            _auto_build_values=lambda doc: (enabled, 150),
            schedule_build=mock.Mock())

    def test_first_stale_result_schedules_one_recheck(self):
        auto = self.auto_build()
        self.fns.schedule_result_recheck(auto, self.document)
        auto.schedule_build.assert_called_once_with(self.document, 700)
        self.assertEqual(auto._recheck_counts[self.document], 1)

    def test_rechecks_are_capped(self):
        auto = self.auto_build()
        for _ in range(6):
            self.fns.schedule_result_recheck(auto, self.document)
        self.assertEqual(auto.schedule_build.call_count, 3)

    def test_a_fresh_result_resets_the_budget(self):
        auto = self.auto_build()
        self.fns.schedule_result_recheck(auto, self.document)
        self.fns.clear_result_recheck(auto, self.document)
        self.assertEqual(auto._recheck_counts, {})
        self.fns.schedule_result_recheck(auto, self.document)
        self.assertEqual(auto.schedule_build.call_count, 2)

    def test_disabled_auto_build_is_left_alone(self):
        auto = self.auto_build(enabled=False)
        self.fns.schedule_result_recheck(auto, self.document)
        auto.schedule_build.assert_not_called()

    def test_closed_or_untitled_documents_are_left_alone(self):
        auto = self.auto_build(open_documents=[])
        self.fns.schedule_result_recheck(auto, self.document)
        auto.schedule_build.assert_not_called()
        auto = self.auto_build(filename=None)
        self.fns.schedule_result_recheck(auto, self.document)
        auto.schedule_build.assert_not_called()


if __name__ == '__main__':
    unittest.main()
