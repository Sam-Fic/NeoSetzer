#!/usr/bin/env python3
# coding: utf-8
#
# DiffReview（文档变更审阅）的门控状态机与接线。
#
# 状态机的两条硬约束：
#   - 自动构建会在 AI 编辑后连跑好几轮，同一文本绝不能重复 compare；
#   - 持续 diff 语义：diff 永远是"基线 → 当前正文"，人工修改也要出现在
#     diff 里（旧结果只被新结果覆盖，绝不因用户手改被清走）；手改只影响
#     **归属**（ProvenanceLedger 逐行记账），不再是一个 Bool。
#
# 视图的离开只有一条路：切走档位（档位常驻，结果与基线都保留）。工具栏上
# 没有专门的"关闭"按钮；丢弃历史是 Clear baseline。
#
# 模块 import 依赖 GLib（idle_add 回主线程），无显示环境可直接导入；
# 测试里统一 mock 掉 GLib 与线程，不真起后台任务。

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]

import setzer.helpers.phitex_compare as phitex_compare
import setzer.document.diff_view.diff_review as diff_review_module
from setzer.document.diff_view import blocks, compare_backend
from setzer.document.diff_view.diff_review import DiffReview


class FakePreview:
    def __init__(self):
        self.results = []
        self.refresh_ends = 0
        self.layout = None
        self.diff_rectangles = []
        self.diff_change_index = None
        self.diff_accepted_blocks = set()
        self.diff_undecided_blocks = set()
        self.reanchors = []
        self.codes = []

    def set_diff_result(self, result):
        self.results.append(result)
        self.diff_result = result

    def end_diff_refresh(self):
        # DiffReview 在交付结果前会撤掉"刷新中"提示（真 Preview 上的方法）。
        self.refresh_ends += 1

    def add_change_code(self, code):
        self.codes.append(code)

    def visible_diff_rectangles(self):
        return list(self.diff_rectangles)

    def reanchor_diff_change(self, anchor):
        self.reanchors.append(anchor)


class FakeSession:
    def __init__(self, returncode=0, stdout='', pid=12345):
        self.pid = pid
        self._returncode = returncode
        self._stdout = stdout
        self.compare_calls = []
        self.stopped = False

    def compare(self, baseline_path, timeout=None):
        self.compare_calls.append((baseline_path, timeout))
        return self._returncode, self._stdout

    def compare_stop(self):
        self.stopped = True


class FakeBuilder:
    def __init__(self, session=None):
        self.phitex_session = session


class FakeBuildSystem:
    def __init__(self, session=None):
        self.builders = {'build_latex': FakeBuilder(session)}


class FakeDocument:
    def __init__(self, text=''):
        self.text = text
        self.preview = FakePreview()
        # 归属账本靠这个事件拿"用户键入"（Document 是 Observable）。
        self.observers = {}
        # 旧实现偷看的字段：保留为空，确保新代码不再依赖它。
        self._dirty_line_ranges = []

    def connect(self, code, callback):
        self.observers.setdefault(code, set()).add(callback)

    def disconnect(self, code, callback):
        self.observers.get(code, set()).discard(callback)

    def emit(self, code, parameter=None):
        for callback in tuple(self.observers.get(code, ())):
            callback(self, parameter)

    def get_all_text(self):
        return self.text

    def get_filename(self):
        return '/tmp/e2e-diff/main.tex'


def make_diff(text='x'):
    # 默认带一个可用的 session：多数门控用例要走到 spawn/coalesce 分支。
    return DiffReview(FakeDocument(text), FakeBuildSystem(FakeSession()))


class DiffAfterBuildGatingTest(unittest.TestCase):
    '''diff_after_build 的三态门控。'''

    def setUp(self):
        # GLib 只在 _query_and_show 末尾用 idle_add，门控测试里不会走到；
        # 统一 mock 掉以防万一。
        patcher = mock.patch.object(diff_review_module, 'GLib')
        patcher.start()
        self.addCleanup(patcher.stop)
        # 这些用例只验证门控与是否发起查询，不验证静止窗口计时；把窗口
        # 置 0 保持"触发即起线程"。窗口行为由 DeferredAutoCompareTest 专测。
        quiet = mock.patch.object(diff_review_module, 'AUTO_COMPARE_QUIET_MS', 0)
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_no_baseline_does_nothing(self):
        diff = make_diff(text='anything')
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        thread.assert_not_called()

    def test_unsupported_phitex_does_nothing(self):
        diff = make_diff(text='x')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=False), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        thread.assert_not_called()

    def test_text_equal_baseline_clears_stale_result(self):
        diff = make_diff(text='original')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._last_compared_text = hash('edited')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=True), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True):
            diff.diff_after_build()
        # 旧结果被清（None 送达 preview）；基线保留武装——agent 之后若再改
        # 磁盘，仍按同一基线 diff。
        self.assertEqual(diff.document.preview.results, [None])
        self.assertIsNone(diff._last_compared_text)
        self.assertEqual(diff.baseline_ref, '/tmp/base.tex')

    def test_text_equal_baseline_with_no_result_keeps_quiet(self):
        diff = make_diff(text='original')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=True), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True):
            diff.diff_after_build()
        # 没有旧结果可清，但要收掉“正在更新”，否则刷新态会一直挂着。
        self.assertEqual(diff.document.preview.results, [])
        self.assertEqual(diff.document.preview.refresh_ends, 1)

    def test_text_equal_baseline_clears_stale_result_even_after_arm(self):
        '''commit 后 refresh_git_baseline 会把 _last_compared_text 归零；
        此时正文与基线一致，也必须清掉上一轮的旧 diff，而不是继续展示。'''
        diff = make_diff(text='same')
        diff.arm_baseline('/tmp/base.tex', 'same')
        diff.document.preview.diff_result = {'changes': [{'n': 1}]}
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=True), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True):
            diff.diff_after_build()
        self.assertEqual(diff.document.preview.results, [None])
        self.assertEqual(diff.document.preview.refresh_ends, 1)

    def test_git_baseline_does_not_short_circuit_on_main_text(self):
        '''git 基线覆盖整个项目树：主文件没变也可能只改了子文件，必须
        交给 compare 判断，不能因主文件 hash 相等就跳过。'''
        diff = make_diff(text='same')
        diff.arm_baseline('a' * 40, 'same', source='git')
        with mock.patch.object(phitex_compare, 'baseline_matches',
                               return_value=True) as matches, \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        matches.assert_not_called()
        thread.assert_called_once()

    def test_ai_snapshot_with_git_rev_does_not_short_circuit(self):
        '''AI / 手动基线在仓库里也取私有 git 快照：引用是 rev 时同样是
        全项目树通道，不能按来源标签当成只比主文件的文件通道。'''
        diff = make_diff(text='same')
        diff.arm_baseline('a' * 40, 'same', source='ai')
        with mock.patch.object(phitex_compare, 'baseline_matches',
                               return_value=True) as matches, \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        matches.assert_not_called()
        thread.assert_called_once()

    def test_same_text_skips_repeat_compare(self):
        diff = make_diff(text='edited')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._last_compared_text = hash('edited')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        thread.assert_not_called()

    def test_user_edit_is_recorded_and_still_compares(self):
        # 持续 diff 语义：用户键入只影响**归属**，不拦 compare——diff 永远
        # 是"基线 → 当前正文"，人工修改也要出现在里面。旧实现用手改即停，
        # 停在 AI 旧版本上的 diff 比混合视图更误导，故撤销。
        diff = make_diff(text='user_edit')
        diff.arm_baseline('/tmp/base.tex', 'line one\nline two')
        diff.document.text = 'line one\nmy edit'
        diff.document.emit('diff_typed_lines', (1, 1))
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        self.assertEqual(thread.call_count, 1)
        self.assertEqual(diff.ledger.label_for_line(2), 'you')
        self.assertIsNotNone(diff.baseline_ref)
        # 旧结果没被抢先清掉：新结果送达时自然覆盖。
        self.assertEqual(diff.document.preview.results, [])

    def test_external_edit_without_agent_task_is_you(self):
        # 磁盘重载不是键入，且没有 AI 任务在跑：那是人改的。
        diff = make_diff(text='line one\nmy edit')
        diff.arm_baseline('/tmp/base.tex', 'line one\nline two')
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread'):
            diff.diff_after_build()
        self.assertEqual(diff.ledger.label_for_line(2), 'you')

    def test_external_edit_during_agent_task_is_agent(self):
        # 开过 mark_agent_activity 之后，磁盘写入算 agent 的。
        diff = make_diff(text='line one\nagent edit')
        diff.arm_baseline('/tmp/base.tex', 'line one\nline two')
        diff.mark_agent_activity()
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread'):
            diff.diff_after_build()
        self.assertEqual(diff.ledger.label_for_line(2), 'agent')

    def test_arm_baseline_resets_ledger(self):
        # 新一轮基线 = 新起点：上一轮的归属记录作废。
        diff = make_diff(text='anything')
        diff.ledger.note_typed(0, 0)
        diff.ledger.observe('anything\nmore')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        self.assertEqual(diff.ledger.counts(), {'baseline': 1})

    def test_end_review_keeps_baseline(self):
        '''关闭视图**不丢基线**——这是"关掉之后还能再看"的根本。

        旧实现在这里连基线一起清，于是重开档位也无从比较；入口消失只是
        表象。现在只停 JOB-diff。
        '''
        diff = make_diff(text='x')
        diff.arm_baseline('/tmp/proj/.neosetzer/ai-baseline/main.tex', 'baseline text')
        with mock.patch.object(phitex_compare, 'clear_baseline') as clear, \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.end_review()
        clear.assert_not_called()
        thread.assert_called_once()  # stop_compare 后台跑
        self.assertEqual(diff.baseline_ref,
                         '/tmp/proj/.neosetzer/ai-baseline/main.tex')
        self.assertEqual(diff.baseline_text, 'baseline text')

    def test_clear_baseline_disarms_and_clears_file_snapshot(self):
        # 显式丢弃基线：解除武装 + 清掉文件通道的快照副本。
        diff = make_diff(text='x')
        diff.arm_baseline('/tmp/proj/.neosetzer/ai-baseline/main.tex', 'baseline text')
        with mock.patch.object(phitex_compare, 'clear_baseline') as clear, \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.clear_baseline()
        clear.assert_called_once_with(
            '/tmp/proj/.neosetzer/ai-baseline', 'main.tex')
        thread.assert_called_once()  # stop_compare 后台跑
        self.assertIsNone(diff.baseline_ref)
        self.assertIsNone(diff.baseline_text)

    def test_clear_baseline_git_channel_skips_file_cleanup(self):
        # git 通道的基线是仓库里不可达的提交 sha（不是路径），没有文件可清。
        diff = make_diff(text='x')
        diff.arm_baseline('0123abcd' * 5, 'baseline text')
        with mock.patch.object(phitex_compare, 'clear_baseline') as clear, \
             mock.patch.object(diff_review_module.threading, 'Thread'):
            diff.clear_baseline()
        clear.assert_not_called()
        self.assertIsNone(diff.baseline_ref)

    def test_disarm_is_silent(self):
        # Git 页发起 HEAD diff 前的解除武装：清基线但**不**停 JOB-diff
        # （紧接着的 git compare 要用它）、不删快照文件。
        diff = make_diff(text='x')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._last_compared_text = hash('x')
        with mock.patch.object(phitex_compare, 'clear_baseline') as clear, \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.disarm()
        clear.assert_not_called()
        thread.assert_not_called()  # 不 stop_compare
        self.assertIsNone(diff.baseline_ref)
        self.assertIsNone(diff.baseline_text)
        self.assertIsNone(diff._last_compared_text)

    def test_agent_edit_after_result_recompares(self):
        # 结果已出，正文又变但脏行为空 → agent 又编辑了一轮：重跑 compare
        # 更新结果，绝不能按"用户手改"处理（agent 分多轮编辑是常态）。
        diff = make_diff(text='ai_edit_2')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._last_compared_text = hash('ai_edit_1')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        self.assertEqual(thread.call_count, 1)
        self.assertEqual(diff.baseline_ref, '/tmp/base.tex')

    def test_new_text_spawns_query_thread(self):
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        self.assertEqual(thread.call_count, 1)
        args = thread.call_args
        self.assertEqual(args.kwargs['target'], diff._query_and_show)
        # 线程参数：session、文本 hash、正式 PDF 路径。
        self.assertEqual(args.kwargs['args'][1], hash('ai_edit'))
        self.assertIsNone(args.kwargs['args'][2])

    def test_no_session_does_nothing(self):
        diff = DiffReview(FakeDocument(text='ai_edit'), FakeBuildSystem(session=None))
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        thread.assert_not_called()

    def test_running_query_coalesces(self):
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._running = True
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.diff_after_build()
        thread.assert_not_called()
        self.assertTrue(diff._stale)


class QueryAndShowTest(unittest.TestCase):
    '''_query_and_show 的结果构建与交付。'''

    def setUp(self):
        quiet = mock.patch.object(diff_review_module, 'AUTO_COMPARE_QUIET_MS', 0)
        quiet.start()
        self.addCleanup(quiet.stop)

    def _run_query(self, diff, session, pdf_filename=None):
        with mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(session, hash('ai_edit'), pdf_filename)
            return glib

    def test_success_delivers_result(self):
        payload = {
            'pdf': '/tmp/.phitex/compare/main-diff.pdf', 'pages': 3,
            'changes': [
                {'n': 1, 'kind': 'add', 'page': 1, 'bbox': [1, 2, 3, 4],
                 'file': 'main.tex', 'line': 9, 'old_text': '', 'new_text': 'x'},
                {'n': 2, 'kind': 'del', 'page': None, 'bbox': None,
                 'file': 'main.tex', 'line': 3, 'old_text': 'y', 'new_text': ''},
            ],
            'errors': ['main.tex:12: Oops'],
        }
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        session = FakeSession(stdout=json.dumps(payload))
        glib = self._run_query(diff, session)
        glib.idle_add.assert_called_once()
        result = glib.idle_add.call_args.args[1]
        self.assertEqual(result['change_count'], 2)
        self.assertEqual(result['pages'], 3)
        # 一个有定位（矩形换算过），一个 page/bbox 全 null（被跳过）。
        self.assertEqual(len(result['rectangles']), 1)
        self.assertEqual(result['errors'], ['main.tex:12: Oops'])
        # 交付端预览真收得到（_show 走 set_diff_result）。_show 返回值恒为
        # False——GLib.idle_add 的一次性回调约定，效果以 preview 收到的为准。
        diff._show(result)
        self.assertEqual(diff.document.preview.results[-1], result)
        self.assertEqual(diff._last_compared_text, hash('ai_edit'))
        # baseline_ref 被线程读到（compare 的入参）。
        self.assertEqual(session.compare_calls[0][0], '/tmp/base.tex')

    def test_request_failure_delivers_none_and_keeps_guard(self):
        stdout = json.dumps({'error': 'no phitex watch runs here', 'status': 3})
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        glib = self._run_query(diff, FakeSession(returncode=3, stdout=stdout))
        result = glib.idle_add.call_args.args[1]
        self.assertIsNone(result)
        # 失败不标记 _last_compared_text：下一轮构建还会再试。
        self.assertIsNone(diff._last_compared_text)
        self.assertTrue(diff.last_compare_failed)

    def test_request_failure_delivered_as_failed_result(self):
        '''请求级失败要变成可见的 failed 结果，不能伪装成零改动。'''
        stdout = json.dumps({'error': 'latexdiff failed', 'status': 4})
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(
                FakeSession(returncode=4, stdout=stdout),
                hash('ai_edit'), '/tmp/e2e-diff/main.pdf')
        diff._show(glib.idle_add.call_args.args[1])
        result = diff.document.preview.results[-1]
        self.assertTrue(result['failed'])
        self.assertEqual(result['changes'], [])

    def test_garbage_stdout_delivers_none(self):
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        glib = self._run_query(diff, FakeSession(returncode=0, stdout='total garbage'))
        self.assertIsNone(glib.idle_add.call_args.args[1])

    def test_latexdiff_error_with_none_changes_is_request_failure(self):
        '''latexdiff 错误 payload 带 `changes: None`，不能被当成成功零改动。'''
        backend = compare_backend.LatexdiffCompareBackend(
            {'tex_filename': '/tmp/e2e-diff/main.tex', 'engine': 'pdflatex'})
        backend._comparator = mock.Mock()
        backend._comparator.compare.return_value = {
            'error': 'could not read baseline tree', 'status': 4,
            'changes': None, 'pdf': None,
        }
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        with mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(backend, hash('ai_edit'),
                                 '/tmp/e2e-diff/main.pdf')
        self.assertIsNone(glib.idle_add.call_args.args[1])
        self.assertTrue(diff.last_compare_failed)
        self.assertIsNone(diff._last_compared_text)

    def test_zero_changes_delivers_none_but_records_compared_text(self):
        # 只动了注释/空白：compare 成功但没东西可审阅 → 不亮档位、不通知。
        # 仍要记下"这段文本已经比过了"，否则每次自动构建都白跑一遍 compare。
        payload = {'pdf': '/tmp/x-diff.pdf', 'pages': 1, 'changes': [], 'errors': []}
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        glib = self._run_query(diff, FakeSession(returncode=0, stdout=json.dumps(payload)))
        self.assertIsNone(glib.idle_add.call_args.args[1])
        self.assertEqual(diff._last_compared_text, hash('ai_edit'))
        self.assertFalse(diff.last_compare_failed)
        # 当前正文已比较过且零改动：空状态与 Refresh 据此改说法。
        self.assertTrue(diff.compared_without_visible_changes())
        diff.arm_baseline('/tmp/base.tex', 'another baseline')
        self.assertFalse(diff.compared_without_visible_changes())

    def test_zero_changes_flag_is_false_when_result_has_changes(self):
        payload = {
            'pdf': '/tmp/x-diff.pdf', 'pages': 1, 'errors': [],
            'changes': [{'n': 1, 'kind': 'add', 'page': 1,
                         'bbox': [1, 2, 3, 4], 'file': 'main.tex',
                         'line': 9, 'old_text': '', 'new_text': 'x'}],
        }
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        self._run_query(diff, FakeSession(returncode=0, stdout=json.dumps(payload)))
        self.assertIsNotNone(diff._full_result)
        self.assertFalse(diff.compared_without_visible_changes())

    def test_shutdown_suppresses_delivery(self):
        payload = {'pdf': '/tmp/x.pdf', 'pages': 1, 'changes': [], 'errors': []}
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._shutdown = True
        with mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(FakeSession(stdout=json.dumps(payload)), hash('ai_edit'), '/tmp/e2e-diff/main.pdf')
        glib.idle_add.assert_not_called()

    def test_stale_reruns_on_main_loop_after_finish(self):
        payload = {'pdf': '/tmp/x.pdf', 'pages': 1, 'changes': [], 'errors': []}
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._stale = True
        # 模拟时序：compare 在跑期间文档又变了一轮（build N+1）。补跑读到的
        # 是新文本，hash ≠ 刚标记的 _last_compared_text → 应再起一次查询。
        diff.document.text = 'ai_edit_2'
        with mock.patch.object(phitex_compare, 'baseline_matches', return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(FakeSession(stdout=json.dumps(payload)), hash('ai_edit'), '/tmp/e2e-diff/main.pdf')
            # 两次投递：交付结果 + 补跑。补跑**不能**在工作线程里直接调
            # diff_after_build（它要读 GtkTextBuffer、会碰 preview 的 widget）。
            self.assertEqual(glib.idle_add.call_count, 2)
            retry_callback = glib.idle_add.call_args.args[0]
            # 绑定方法每次属性访问都是新对象，不能比 is；比底层函数。
            self.assertEqual(retry_callback.__func__,
                             diff._retry_after_build.__func__)
            # 回调必须是一次性的（返回 False）：diff_after_build 的结果码是
            # truthy 字符串，直接交给 idle_add 会被 GLib 反复重跑。
            with mock.patch.object(diff_review_module.threading, 'Thread') as thread:
                self.assertFalse(retry_callback('/tmp/e2e-diff/main.pdf'))
            thread.assert_called_once()


class DeferredAutoCompareTest(unittest.TestCase):
    '''自动实时 compare 要等正文静止，不能每次自动构建后立刻占住 watch。'''

    class FakeGLib:
        def __init__(self):
            self.timeout_calls = []
            self.removed = []
            outer = self

            class Source:
                @staticmethod
                def remove(source_id):
                    outer.removed.append(source_id)

            self.Source = Source
            self.idle_add = mock.Mock()

        def timeout_add(self, delay, callback):
            self.timeout_calls.append((delay, callback))
            return len(self.timeout_calls)

    def make_deferred(self, text='edited'):
        diff = make_diff(text=text)
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        return diff

    def schedule(self, diff, manual=False):
        glib = self.FakeGLib()
        with mock.patch.object(diff_review_module, 'GLib', glib), \
             mock.patch.object(phitex_compare, 'baseline_matches',
                               return_value=False), \
             mock.patch.object(diff_review_module.PhitexSession,
                               'supports_compare', return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            outcome = diff.diff_after_build('/tmp/out/main.pdf', manual=manual)
        return glib, thread, outcome

    def test_automatic_compare_is_delayed_until_text_is_quiet(self):
        diff = self.make_deferred()
        glib, thread, outcome = self.schedule(diff)
        self.assertEqual(outcome, diff_review_module.DIFF_STARTED)
        thread.assert_not_called()
        self.assertEqual(len(glib.timeout_calls), 1)
        delay, callback = glib.timeout_calls[0]
        self.assertEqual(delay, diff_review_module.AUTO_COMPARE_QUIET_MS)
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread2:
            self.assertFalse(callback())
        thread2.assert_called_once()
        self.assertEqual(thread2.call_args.kwargs['target'],
                         diff._query_and_show)

    def test_typing_cancels_a_pending_auto_compare(self):
        diff = self.make_deferred()
        glib, _, _ = self.schedule(diff)
        _, callback = glib.timeout_calls[0]
        with mock.patch.object(diff_review_module, 'GLib', glib):
            diff.document.emit('diff_typed_lines', (0, 0))
        self.assertEqual(glib.removed, [1])
        self.assertIsNone(diff._pending_auto_compare)
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            self.assertFalse(callback())
        thread.assert_not_called()

    def test_expired_callback_skips_when_text_changed_meanwhile(self):
        diff = self.make_deferred()
        glib, _, _ = self.schedule(diff)
        _, callback = glib.timeout_calls[0]
        diff.document.text = 'changed without typed signal'
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            self.assertFalse(callback())
        thread.assert_not_called()

    def test_manual_compare_bypasses_the_quiet_window(self):
        diff = self.make_deferred()
        glib, thread, outcome = self.schedule(diff, manual=True)
        self.assertEqual(outcome, diff_review_module.DIFF_STARTED)
        self.assertEqual(glib.timeout_calls, [])
        thread.assert_called_once()

    def test_new_build_reschedules_and_keeps_single_pending_timer(self):
        diff = self.make_deferred()
        glib1, _, _ = self.schedule(diff)
        glib2, _, _ = self.schedule(diff)
        self.assertEqual(glib2.removed, [1])

    def test_slow_compare_extends_the_next_quiet_window(self):
        diff = self.make_deferred()
        diff._last_compare_duration_s = diff_review_module.AUTO_COMPARE_SLOW_S
        glib, _, _ = self.schedule(diff)
        self.assertEqual(glib.timeout_calls[0][0],
                         diff_review_module.AUTO_COMPARE_SLOW_QUIET_MS)


class ManualStaleRetryTest(unittest.TestCase):
    '''手动 Refresh 在途时再次触发：排队的补跑不能丢掉 manual 标记。'''

    def setUp(self):
        patcher = mock.patch.object(diff_review_module, 'GLib')
        self.glib = patcher.start()
        self.addCleanup(patcher.stop)

    def test_busy_manual_spawn_marks_stale_manual(self):
        diff = make_diff(text='ai_edit')
        diff._running = True
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff._spawn_query(object(), 1, '/tmp/e2e-diff/main.pdf',
                              manual=True)
        thread.assert_not_called()
        self.assertTrue(diff._stale)
        self.assertTrue(diff._stale_manual)

    def test_stale_manual_retry_preserves_manual_flag(self):
        backend = compare_backend.LatexdiffCompareBackend(
            {'tex_filename': '/tmp/e2e-diff/main.tex', 'engine': 'pdflatex'})
        backend._comparator = mock.Mock()
        backend._comparator.compare.return_value = {
            'pdf': '/tmp/diff.pdf', 'pages': 1, 'changes': [], 'errors': [],
        }
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        diff._stale = True
        diff._stale_manual = True
        self.glib.idle_add.reset_mock()
        diff._query_and_show(backend, hash('ai_edit'),
                             '/tmp/e2e-diff/main.pdf')
        retry_calls = self.glib.idle_add.call_args_list[1:]
        self.assertEqual(len(retry_calls), 1)
        callback = retry_calls[0].args[0]
        self.assertEqual(callback.__func__,
                         diff._retry_after_build.__func__)
        self.assertEqual(retry_calls[0].args[1], '/tmp/e2e-diff/main.pdf')
        self.assertIs(retry_calls[0].args[2], True)
        diff.request_manual_compare = mock.Mock()
        self.assertFalse(callback('/tmp/e2e-diff/main.pdf', True))
        diff.request_manual_compare.assert_called_once_with(
            '/tmp/e2e-diff/main.pdf')


class FailedResultTest(unittest.TestCase):
    # diff 构建自己编译失败：papilot 原则——报失败，绝不出"截断的成功"。

    def _run(self, payload, pdf_filename=None):
        diff = make_diff(text='ai_edit')
        diff.arm_baseline('/tmp/base.tex', 'baseline text')
        session = FakeSession(returncode=0, stdout=json.dumps(payload))
        with mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(session, hash('ai_edit'), pdf_filename)
            return diff, glib

    def test_missing_pdf_marks_failed(self):
        payload = {'pdf': None, 'pages': None,
                   'changes': [{'n': 1, 'kind': 'add', 'page': None, 'bbox': None,
                                'file': 'main.tex', 'line': 3,
                                'old_text': '', 'new_text': 'x'}],
                   'errors': ['main.tex:7: Undefined control sequence']}
        diff, glib = self._run(payload)
        result = glib.idle_add.call_args.args[1]
        self.assertIsNotNone(result)
        self.assertTrue(result['failed'])
        self.assertEqual(result['errors'], ['main.tex:7: Undefined control sequence'])
        # 失败也算"比过了"，不重跑。
        self.assertEqual(diff._last_compared_text, hash('ai_edit'))

    def test_failed_result_skips_flash(self):
        payload = {'pdf': None, 'pages': None, 'changes': [], 'errors': ['boom']}
        diff, glib = self._run(payload, pdf_filename='/tmp/e2e-diff/main.pdf')
        # 失败结果不触发 synctex flash：idle_add 只有交付一次。
        self.assertEqual(glib.idle_add.call_count, 1)


class StopCompareTest(unittest.TestCase):

    def test_stop_runs_in_background(self):
        diff = make_diff(text='x')
        session = FakeSession()
        diff.build_system = FakeBuildSystem(session)
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            diff.stop_compare()
        thread.assert_called_once()
        thread.call_args.kwargs['target']()

    def test_stop_without_session_is_noop(self):
        diff = DiffReview(FakeDocument(), FakeBuildSystem(session=None))
        diff.stop_compare()  # 不抛异常即通过


class WiringGuardTest(unittest.TestCase):
    '''接线守护：每次产出 PDF 都必须通知 DiffReview。

    实时后端（PhiTeX live）据此重跑比较；非实时后端（latexdiff）由
    diff_after_build 内部的 manual 门控决定不自动算，但必须让它有机会
    撤掉 Updating 标记并消费挂起的手动比较请求。'''

    def test_diff_after_build_called_for_every_build(self):
        source = (ROOT / 'setzer/document/build_system/build_system.py').read_text(
            encoding='utf-8')
        marker = 'self.diff_review.diff_after_build(pdf_filename)'
        position = source.find(marker)
        self.assertNotEqual(position, -1,
                            'build_system 必须调用 diff_review.diff_after_build')
        # 非实时后端的手动门控在 DiffReview.diff_after_build 内部，不再用
        # is_phitex_live_build 把调用本身包死在 live 分支里。
        after = source[position:position + 500]
        self.assertNotRegex(
            source[max(0, position - 400):position],
            r'if self\.is_phitex_live_build\(\):\n\s+[^\n]*#')
        self.assertIn('if self.is_phitex_live_build():', after)

    def test_shutdown_calls_diff_review(self):
        source = (ROOT / 'setzer/document/build_system/build_system.py').read_text(
            encoding='utf-8')
        self.assertIn('self.diff_review.shutdown()', source)

    def test_no_close_button_in_toolbar(self):
        '''工具栏上**不该**有专门的「关闭 Diff」按钮。

        档位常驻之后，切走档位就是离开（结果与基线都保留、切回即用）；
        再放一个 × 会让同一个动作有两个入口，而两者效果并无区别。真正
        丢弃历史是 Clear baseline（命令面板里，语义明确）。
        '''
        view_source = (ROOT / 'setzer/workspace/preview_panel/'
                       'preview_panel_viewgtk.py').read_text(encoding='utf-8')
        self.assertNotIn('diff_end_button', view_source)
        self.assertNotIn('set_diff_end_visible', view_source)
        self.assertNotIn("_('Close Diff view')", view_source)
        presenter_source = (ROOT / 'setzer/workspace/preview_panel/'
                            'preview_panel_presenter.py').read_text(encoding='utf-8')
        self.assertNotIn('set_diff_end_handler', presenter_source)

    def test_close_path_still_exists_programmatically(self):
        '''程序化收口仍要能清结果（Clear baseline 之后用），只是不暴露成按钮。'''
        preview_source = (ROOT / 'setzer/document/preview/preview.py').read_text(
            encoding='utf-8')
        self.assertIn('def end_diff_review', preview_source)
        self.assertIn('end_review()', preview_source)
        # 程序化收口走 end_diff_review（由 Clear baseline 动作触发，见
        # actions.clear_diff_baseline）；presenter 不另造"关闭"入口。
        actions_source = (ROOT / 'setzer/workspace/actions/actions.py').read_text(
            encoding='utf-8')
        start = actions_source.index('def clear_diff_baseline')
        end = actions_source.index('\n    def ', start + 1)
        self.assertIn('end_diff_review()', actions_source[start:end])
        presenter_source = (ROOT / 'setzer/workspace/preview_panel/'
                            'preview_panel_presenter.py').read_text(encoding='utf-8')
        self.assertNotIn('def close_diff_view', presenter_source)

    def test_all_three_ai_entries_snapshot_baseline(self):
        # 三个 AI 发送入口都要武装基线（漏一个就是"这个入口改了不显示 diff"）。
        for path, needle in (
                ('setzer/ai_fix/annotation_sender.py', 'snapshot_diff_baseline'),
                ('setzer/workspace/build_log/build_log_controller.py',
                 'snapshot_diff_baseline'),
                ('setzer/workspace/headerbar/headerbar.py', 'snapshot_diff_baseline')):
            source = (ROOT / path).read_text(encoding='utf-8')
            self.assertIn(needle, source, path)


class DiffEntryPointsWiringTest(unittest.TestCase):
    '''入口接线：这一版的核心承诺是"关掉之后随时能再打开"。

    四个入口必须同时存在且互相独立可断：
      * 预览工具栏的常驻档位（不随结果增删）；
      * 空状态页的三个按钮（取基线 / 对比 HEAD / 刷新）；
      * 命令面板条目与 win 动作；
      * 快捷键（默认 Ctrl+Shift+D，可在偏好里改绑）。
    '''

    def read(self, path):
        return (ROOT / path).read_text(encoding='utf-8')

    def test_toggle_is_constant_not_result_dependent(self):
        '''档位显隐只能看"文档能不能产出 PDF"，不能看 diff_result。

        这是"入口凭空出现又凭空消失"的直接原因，必须用源码断言钉住：一旦
        有人把 doc_preview.diff_result_usable 写回 set_diff_toggle_visible
        的实参，档位又会随结果消失。
        '''
        source = self.read('setzer/workspace/preview_panel/preview_panel_presenter.py')
        marker = 'self.view.set_diff_toggle_visible('
        start = source.index(marker)
        call = source[start:source.index(')', start) + 1]
        self.assertIn('_diff_document_supported', call)
        self.assertNotIn('diff_result_usable', call)
        # 全文也不该再有"按结果决定档位"的旧写法。
        self.assertNotIn('set_diff_toggle_visible(doc_preview.diff_result_usable)',
                         source)

    def test_empty_state_has_three_entries(self):
        source = self.read('setzer/document/preview/preview_viewgtk.py')
        for needle in ("_('Set Baseline Now')", "_('Compare With HEAD')",
                       "_('Refresh')"):
            self.assertIn(needle, source)
        self.assertIn('def set_handlers', source)
        self.assertIn('def set_state', source)

    def test_empty_state_handlers_are_connected(self):
        source = self.read('setzer/workspace/preview_panel/preview_panel_presenter.py')
        for needle in ('on_diff_set_baseline', 'on_diff_compare_head',
                       'on_diff_refresh'):
            self.assertIn(needle, source)
        # 回调由预览侧（show_diff_empty）挂到每文档一份的空状态页上：
        # 面板只负责把三个回调传下去。
        self.assertIn('_diff_empty_handlers', source)
        self.assertIn('handlers=', source)
        preview_source = (ROOT / 'setzer/document/preview/preview.py').read_text(
            encoding='utf-8')
        self.assertIn('empty.set_handlers(*handlers)', preview_source)

    def test_actions_registered(self):
        source = self.read('setzer/workspace/actions/actions.py')
        for name in ("'toggle-diff-view'", "'diff-refresh'",
                     "'diff-set-baseline'", "'diff-clear-baseline'"):
            self.assertIn(name, source)
        for method in ('def toggle_diff_view', 'def refresh_diff_view',
                       'def set_diff_baseline', 'def clear_diff_baseline'):
            self.assertIn(method, source)

    def test_command_palette_entries(self):
        source = self.read('setzer/command_palette/catalog.py')
        for action in ('toggle-diff-view', 'diff-refresh',
                       'diff-set-baseline', 'diff-clear-baseline'):
            self.assertIn("'{}'".format(action), source)

    def test_shortcut_registered_and_defaulted(self):
        accels = self.read('setzer/keyboard_shortcuts/shortcut_accels.py')
        self.assertIn("'diff_view': 'win.toggle-diff-view'", accels)
        settings = self.read('setzer/settings/settings.py')
        self.assertIn("self.defaults['keyboard_shortcuts']['diff_view']", settings)
        page = self.read('setzer/dialogs/preferences/pages/page_shortcuts.py')
        self.assertIn("'diff_view'", page)

    def test_presenter_baseline_helper_returns_reason(self):
        '''基线失败要能说明原因（不再静默什么都不发生）。'''
        source = self.read('setzer/workspace/workspace.py')
        self.assertIn('def snapshot_diff_baseline', source)
        self.assertIn("return False, 'unsupported'", source.replace(
            "'snapshot-failed'", "'unsupported'"))
        self.assertIn('return True, None', source)


class DiffNoMasterSwitchTest(unittest.TestCase):
    '''Diff 没有总开关：功能常驻，入口只由文档自身条件门控
    （LaTeX / 能产出 PDF / PhiTeX ≥1.0.3，见 _diff_document_supported）。

    删开关的原因：设置联动的级联（切模式、重载 PDF、刷动作、解绑 accel）
    会在切换开关时同步执行，曾导致应用卡死闪退；而功能本就有文档级门控，
    总开关的价值被它覆盖。本类钉住"别再引入总开关"。'''

    PRESENTER = 'setzer/workspace/preview_panel/preview_panel_presenter.py'

    def read(self, path):
        return (ROOT / path).read_text(encoding='utf-8')

    def test_preference_key_gone_everywhere(self):
        for path in sorted((ROOT / 'setzer').rglob('*.py')):
            self.assertNotIn(
                'diff_view_enabled',
                path.read_text(encoding='utf-8'), str(path))

    def test_no_turned_off_reason_strings(self):
        source = self.read(self.PRESENTER)
        self.assertNotIn('Diff is turned off', source)

    def test_entry_gating_is_document_support_only(self):
        source = self.read(self.PRESENTER)
        self.assertIn('def _diff_document_supported', source)
        self.assertNotIn('_diff_feature_enabled', source)
        # 注意别误中 _typeset_diff_available：只拦"功能开关叠加"的旧方法名。
        self.assertNotIn('def _diff_available', source)
        self.assertNotIn('self._diff_available(', source)


class AcceptedPreviewTest(unittest.TestCase):
    '''临时"已接受态"预览：合成文本、严格重绑、冻结与接受后重排。'''

    def _diff_with_file(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        main = os.path.join(tmp.name, 'main.tex')
        with open(main, 'w', encoding='utf-8') as handle:
            handle.write(text)
        diff = make_diff(text)
        diff._main_filename = lambda: main
        return diff, main

    def test_accepted_state_texts_revert_pending_changes(self):
        diff, main = self._diff_with_file('start old end\n')
        changes = [{'n': 1, 'kind': 'change', 'line': 1, 'file': 'main.tex',
                    'old_text': 'start base end', 'new_text': 'start old end'}]
        texts, error = diff._accepted_state_texts(changes)
        self.assertIsNone(error)
        self.assertEqual(texts[main], 'start base end\n')

    def test_accepted_state_texts_refuse_unlocatable_change(self):
        diff, _main = self._diff_with_file('foo bar\n')
        changes = [{'n': 1, 'kind': 'del', 'line': 1, 'file': 'main.tex',
                    'old_text': 'bar', 'new_text': ''}]
        texts, error = diff._accepted_state_texts(changes)
        self.assertIsNone(texts)
        self.assertEqual(error, 'not-locatable')

    def test_build_accepted_result_filters_accepted_and_rebinds_ids(self):
        diff = make_diff('current')
        full_changes = blocks.fingerprint_changes([
            {'n': 1, 'kind': 'change', 'line': 1, 'file': 'main.tex',
             'old_text': 'old1', 'new_text': 'new1'},
            {'n': 2, 'kind': 'change', 'line': 2, 'file': 'main.tex',
             'old_text': 'old2', 'new_text': 'new2'},
        ])
        diff._full_signature = 123
        diff._full_result = {'changes': full_changes, 'pdf': '/tmp/full.pdf'}
        accepted = {full_changes[0]['block_id']}
        synthetic_payload = {
            'pdf': '/tmp/accepted.pdf', 'pages': 1,
            'changes': [{'n': 1, 'kind': 'change', 'line': 2,
                         'file': 'main.tex', 'old_text': 'old2',
                         'new_text': 'new2'}],
            'errors': [],
        }
        with mock.patch.object(diff, '_accepted_state_texts',
                               return_value=({'/tmp/main.tex': 'old2'}, None)), \
             mock.patch.object(diff, '_synthetic_reference',
                               return_value=('synthetic-sha', False, None)), \
             mock.patch.object(diff, '_parse_payload',
                               return_value=synthetic_payload):
            result, reference, is_temp, failure = diff._build_accepted_result(
                FakeSession(), 123, accepted, None)
        self.assertIsNone(failure)
        self.assertEqual(reference, 'synthetic-sha')
        self.assertFalse(is_temp)
        self.assertTrue(result['temporary_preview'])
        self.assertEqual(len(result['changes']), 1)
        self.assertEqual(result['changes'][0]['block_id'],
                         full_changes[1]['block_id'])

    def test_build_accepted_result_keeps_clean_pdf_when_nothing_pending(self):
        diff = make_diff('current')
        diff._full_signature = 123
        diff._full_result = None
        payload = {'pdf': '/tmp/clean.pdf', 'pages': 1, 'changes': [], 'errors': []}
        with mock.patch.object(diff, '_synthetic_reference',
                               return_value=('synthetic-sha', False, None)), \
             mock.patch.object(diff, '_parse_payload', return_value=payload):
            result, _reference, _is_temp, failure = diff._build_accepted_result(
                FakeSession(), 123, set(), None)
        self.assertIsNone(failure)
        self.assertEqual(result['changes'], [])
        self.assertEqual(result['pdf'], '/tmp/clean.pdf')
        self.assertTrue(result['temporary_preview'])

    def test_build_accepted_result_reports_unlocatable_change(self):
        diff = make_diff('current')
        diff._full_signature = 123
        diff._full_result = {'changes': [{
            'block_id': 'b1', 'file': 'main.tex', 'line': 1,
            'kind': 'change', 'old_text': 'old', 'new_text': 'new'}]}
        with mock.patch.object(diff, '_accepted_state_texts',
                               return_value=(None, 'not-locatable')):
            result, _reference, _is_temp, failure = diff._build_accepted_result(
                FakeSession(), 123, set(), None)
        self.assertIsNone(result)
        self.assertEqual(failure, 'not-locatable')

    def test_diff_after_build_requeues_accepted_preview(self):
        diff = make_diff('x')
        diff.arm_baseline('/tmp/base.tex', 'x')
        diff._accepted_preview_active = True
        diff.request_accepted_preview = mock.Mock()
        with mock.patch.object(diff_review_module.PhitexSession, 'supports_compare',
                               return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            outcome = diff.diff_after_build('/tmp/x.pdf')
        self.assertEqual(outcome, diff_review_module.DIFF_ACCEPTED_QUEUED)
        thread.assert_not_called()
        diff.request_accepted_preview.assert_called_once_with('/tmp/x.pdf')

    def test_accept_triggers_regeneration_only_in_accepted_mode(self):
        diff = make_diff('x')
        diff._accepted_preview_active = True
        diff.request_accepted_preview = mock.Mock()
        self.assertTrue(diff.accept_block('block-1'))
        diff.request_accepted_preview.assert_called_once_with()

    def test_cache_full_result_uses_independent_pdf_copy(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'job-diff.pdf')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 full')
        diff = make_diff('x')
        result = {'pdf': source, 'changes': []}
        diff._cache_full_result(result, 42)
        self.assertNotEqual(result['pdf'], source)
        self.assertTrue(os.path.isfile(result['pdf']))
        with open(result['pdf'], 'rb') as handle:
            self.assertEqual(handle.read(), b'%PDF-1.4 full')
        diff._discard_full_result()
        self.assertFalse(os.path.exists(result['pdf']))


class FullPdfCacheSafetyTest(unittest.TestCase):
    '''全量 PDF 副本失败时必须拒绝合成 compare，不能覆写 Full 缓存。'''

    def test_cache_full_result_reports_copy_failure(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'job-diff.pdf')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 full')
        diff = make_diff('x')
        result = {'pdf': source, 'changes': []}
        with mock.patch.object(diff_review_module.shutil, 'copyfile',
                               side_effect=OSError('disk full')):
            preserved = diff._cache_full_result(result, 42)
        self.assertFalse(preserved)
        self.assertFalse(diff._full_pdf_preserved)
        # 副本没建成时不能改指固定路径：JOB-diff.pdf 马上会被合成 compare 覆写。
        self.assertEqual(result['pdf'], source)

    def test_discard_full_pdf_copy_defers_while_preview_references_it(self):
        '''旧缓存副本仍被 preview.diff_result 引用时不能立刻删除。'''
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'job-diff.pdf')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 full')
        diff = make_diff('x')
        result = {'pdf': source, 'changes': []}
        diff._cache_full_result(result, 42)
        copy_path = result['pdf']
        diff.document.preview.diff_result = {'pdf': copy_path}
        diff._discard_full_result()
        self.assertTrue(os.path.isfile(copy_path))
        self.assertIn(copy_path, diff._deferred_pdf_copies)
        diff._show(None)
        self.assertFalse(os.path.exists(copy_path))
        self.assertEqual(diff._deferred_pdf_copies, [])

    def test_show_accepted_cleans_deferred_copy(self):
        '''已接受态交付新结果后，旧全量 PDF 副本不再被引用，应立刻回收。'''
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'job-diff.pdf')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 full')
        diff = make_diff('x')
        result = {'pdf': source, 'changes': []}
        diff._cache_full_result(result, 42)
        copy_path = result['pdf']
        diff.document.preview.diff_result = {'pdf': copy_path}
        diff._discard_full_result()
        self.assertIn(copy_path, diff._deferred_pdf_copies)
        diff._accepted_preview_active = True
        diff._accepted_generation = 1
        diff._show_accepted(1, {'pdf': None, 'changes': []}, None, False)
        self.assertFalse(os.path.exists(copy_path))
        self.assertEqual(diff._deferred_pdf_copies, [])

    def test_build_accepted_aborts_when_full_pdf_not_preserved(self):
        # 上次复制失败 → 缓存不可信：_build_accepted_result 会重跑一次
        # compare 并顺带重试复制；再次失败才以 pdf-copy 中止。
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'job-diff.pdf')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 full')
        diff = make_diff('x')
        diff._full_signature = 123
        diff._full_result = {'changes': [], 'pdf': source}
        diff._full_pdf_preserved = False
        payload = {'pdf': source, 'pages': 1,
                   'changes': [{'n': 1, 'kind': 'add', 'page': 1,
                                'bbox': [1, 2, 3, 4], 'file': 'main.tex',
                                'line': 9, 'old_text': '', 'new_text': 'x'}],
                   'errors': []}
        session = FakeSession(stdout=json.dumps(payload))
        with mock.patch.object(diff_review_module.shutil, 'copyfile',
                               side_effect=OSError('disk full')):
            result, _reference, _is_temp, failure = diff._build_accepted_result(
                session, 123, set(), None)
        self.assertIsNone(result)
        self.assertEqual(failure, 'pdf-copy')
        # 复制失败的全量结果必须丢弃（含签名），下一轮才会真的重试。
        self.assertIsNone(diff._full_signature)
        self.assertIsNone(diff.full_result())


class UndecidedAndRestoreTest(unittest.TestCase):
    '''待定集合、批量接受与 Accepted 取回的状态机。'''

    def _diff_with_changes(self, block_ids):
        diff = make_diff('x')
        preview = diff.document.preview
        preview.diff_result = {
            'changes': [{'block_id': block_id, 'n': index + 1}
                        for index, block_id in enumerate(block_ids)],
        }
        preview.diff_rectangles = [
            {'block_id': block_id} for block_id in block_ids]
        preview.diff_change_index = 0
        return diff, preview

    def test_set_block_undecided_is_toggle(self):
        diff, preview = self._diff_with_changes(['b1', 'b2'])
        self.assertTrue(diff.set_block_undecided('b2', True))
        self.assertEqual(preview.diff_undecided_blocks, {'b2'})
        self.assertIn('diff_state_changed', preview.codes)
        self.assertFalse(diff.set_block_undecided('b2', True))
        self.assertTrue(diff.set_block_undecided('b2', False))
        self.assertEqual(preview.diff_undecided_blocks, set())

    def test_undecided_cannot_be_marked_accepted(self):
        diff, preview = self._diff_with_changes(['b1'])
        preview.diff_accepted_blocks = {'b1'}
        self.assertFalse(diff.set_block_undecided('b1', True))
        self.assertEqual(preview.diff_undecided_blocks, set())

    def test_accept_blocks_except_undecided_skips_marked(self):
        diff, preview = self._diff_with_changes(['b1', 'b2', 'b3'])
        diff.set_block_undecided('b2', True)
        count = diff.accept_blocks_except_undecided()
        self.assertEqual(count, 2)
        self.assertEqual(preview.diff_accepted_blocks, {'b1', 'b3'})
        # 待定块仍留在待审范围里
        self.assertEqual(preview.diff_undecided_blocks, {'b2'})
        self.assertEqual(diff.accept_blocks_except_undecided(), 0)

    def test_review_snapshot_undo_restores_both_sets(self):
        diff, preview = self._diff_with_changes(['b1', 'b2', 'b3'])
        diff.set_block_undecided('b2', True)
        snapshot = diff.review_snapshot()
        diff.accept_blocks_except_undecided()
        self.assertTrue(diff.restore_review_snapshot(snapshot))
        self.assertEqual(preview.diff_accepted_blocks, set())
        self.assertEqual(preview.diff_undecided_blocks, {'b2'})

    def test_restore_accepted_block_returns_to_pending(self):
        diff, preview = self._diff_with_changes(['b1', 'b2'])
        preview.diff_accepted_blocks = {'b1'}
        preview.diff_change_index = 0
        self.assertTrue(diff.restore_accepted_block('b1'))
        self.assertEqual(preview.diff_accepted_blocks, set())
        self.assertEqual(preview.reanchors[-1], 'b1')
        self.assertFalse(diff.restore_accepted_block('b1'))

    def test_accept_block_clears_undecided_mark(self):
        diff, preview = self._diff_with_changes(['b1'])
        diff.set_block_undecided('b1', True)
        self.assertTrue(diff.accept_block('b1'))
        self.assertEqual(preview.diff_accepted_blocks, {'b1'})
        self.assertEqual(preview.diff_undecided_blocks, set())


class LazyProjectFingerprintTest(unittest.TestCase):
    """git 基线的整树指纹不能在打字热路径（主线程）里每轮重算。"""

    def setUp(self):
        quiet = mock.patch.object(diff_review_module, 'AUTO_COMPARE_QUIET_MS', 0)
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_typing_skips_project_fingerprint(self):
        diff = make_diff(text='typed')
        diff.arm_baseline('a' * 40, 'baseline', source='git')
        with mock.patch.object(diff, '_project_signature',
                               return_value='proj') as project, \
             mock.patch.object(diff_review_module.PhitexSession,
                               'supports_compare', return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            outcome = diff.diff_after_build('/tmp/x.pdf')
        self.assertEqual(outcome, diff_review_module.DIFF_STARTED)
        project.assert_not_called()
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs['args'][1],
                         (hash('typed'), None))

    def test_unchanged_main_text_still_checks_subfile_fingerprint(self):
        diff = make_diff(text='same')
        diff.arm_baseline('a' * 40, 'same', source='git')
        diff._last_compared_text = (hash('same'), 'proj-old')
        with mock.patch.object(diff, '_project_signature',
                               return_value='proj-new') as project, \
             mock.patch.object(diff_review_module.PhitexSession,
                               'supports_compare', return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            outcome = diff.diff_after_build('/tmp/x.pdf')
        self.assertEqual(outcome, diff_review_module.DIFF_STARTED)
        project.assert_called_once_with()
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs['args'][1],
                         (hash('same'), 'proj-new'))

    def test_query_completion_canonicalizes_lazy_git_signature(self):
        payload = {'pdf': '/tmp/x-diff.pdf', 'pages': 1,
                   'changes': [], 'errors': []}
        diff = make_diff(text='typed')
        diff.arm_baseline('a' * 40, 'baseline', source='git')
        with mock.patch.object(diff, '_project_signature',
                               return_value='proj') as project, \
             mock.patch.object(diff_review_module, 'GLib') as glib:
            diff._query_and_show(
                FakeSession(stdout=json.dumps(payload)),
                (hash('typed'), None), '/tmp/x.pdf',
                main_filename='/tmp/main.tex')
        project.assert_called_once_with('/tmp/main.tex')
        self.assertEqual(diff._last_compared_text, (hash('typed'), 'proj'))
        glib.idle_add.assert_called_once()


if __name__ == '__main__':
    unittest.main()
