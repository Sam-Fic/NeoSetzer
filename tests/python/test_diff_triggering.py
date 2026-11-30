#!/usr/bin/env python3
# coding: utf-8
#
# 触发时机：Diff 的基线从哪里来。
#
# 三条路径各自对应一类用户行为，缺一条就会重新出现"时机不可预测"：
#   1. 经 NeoSetzer 发送 AI 任务 → 三个发送入口取基线（已有的接线守）；
#   2. 用户自己在侧栏终端里跟 agent 对话、或跑脚本改文件 → 外部写入被
#      静默重载时补基线（本文件新增的那条）；
#   3. 用户显式按「Set Baseline Now」/「Compare with HEAD」。
#
# 关键取舍是**不覆盖已有基线**：那会把已经记账的起点抹掉，看起来像
# "diff 突然只剩最近的改动"。

import unittest
from unittest import mock

from setzer.workspace import workspace as workspace_module


class _Session:
    def __init__(self, alive):
        self._alive = alive

    def is_alive(self):
        return self._alive


class _Sessions:
    def __init__(self, sessions):
        self.sessions = sessions


class _Document:
    def __init__(self, latex=True):
        self._latex = latex

    def is_latex_document(self):
        return self._latex

    def get_filename(self):
        return '/tmp/p/main.tex'


class _DiffReview:
    def __init__(self, has_baseline):
        self.has_baseline = has_baseline


class HasLiveAgentSessionTest(unittest.TestCase):

    def _workspace(self, sessions):
        workspace = workspace_module.Workspace.__new__(workspace_module.Workspace)
        workspace._agent_sessions = sessions
        return workspace

    def test_no_session_collection_is_false(self):
        self.assertFalse(self._workspace(None).has_live_agent_session())

    def test_idle_sessions_are_false(self):
        sessions = _Sessions([_Session(False), _Session(False)])
        self.assertFalse(self._workspace(sessions).has_live_agent_session())

    def test_one_alive_session_is_true(self):
        sessions = _Sessions([_Session(False), _Session(True)])
        self.assertTrue(self._workspace(sessions).has_live_agent_session())

    def test_session_without_is_alive_is_ignored(self):
        sessions = _Sessions([object()])
        self.assertFalse(self._workspace(sessions).has_live_agent_session())


class ArmForExternalWriteTest(unittest.TestCase):

    def _workspace(self, sessions, has_baseline=False, snapshot_ok=True):
        workspace = workspace_module.Workspace.__new__(workspace_module.Workspace)
        workspace._agent_sessions = sessions
        workspace.snapshot_diff_baseline = mock.Mock(
            return_value=(snapshot_ok, None if snapshot_ok else 'disabled'))
        diff_review = _DiffReview(has_baseline)
        self.diff_review = diff_review
        self.document = _Document()
        self.document.build_system = mock.Mock(diff_review=diff_review)
        return workspace

    def test_arms_when_agent_alive_and_no_baseline(self):
        workspace = self._workspace(_Sessions([_Session(True)]))
        self.assertTrue(workspace.arm_diff_baseline_for_external_write(self.document))
        workspace.snapshot_diff_baseline.assert_called_once_with(
            self.document, source='ai')

    def test_does_not_overwrite_existing_baseline(self):
        '''已有基线时绝不覆盖：那会抹掉已记账的起点。'''
        workspace = self._workspace(_Sessions([_Session(True)]), has_baseline=True)
        self.assertFalse(workspace.arm_diff_baseline_for_external_write(self.document))
        workspace.snapshot_diff_baseline.assert_not_called()

    def test_does_nothing_without_live_agent(self):
        '''没有 agent 在跑：用户自己改文件不该被当成"AI 任务"，不自动取基线。'''
        workspace = self._workspace(_Sessions([_Session(False)]))
        self.assertFalse(workspace.arm_diff_baseline_for_external_write(self.document))
        workspace.snapshot_diff_baseline.assert_not_called()

    def test_non_latex_document_is_ignored(self):
        workspace = self._workspace(_Sessions([_Session(True)]))
        self.assertFalse(workspace.arm_diff_baseline_for_external_write(
            _Document(latex=False)))
        workspace.snapshot_diff_baseline.assert_not_called()

    def test_snapshot_failure_is_not_reported_as_success(self):
        workspace = self._workspace(_Sessions([_Session(True)]), snapshot_ok=False)
        self.assertFalse(workspace.arm_diff_baseline_for_external_write(self.document))


class ReloadArmsBaselineTest(unittest.TestCase):

    def test_schedule_build_for_reload_asks_workspace_to_arm(self):
        '''外部写入的集中入口（静默重载）必须尝试补基线。

        直接读源码而不是驱动 AutoBuild：它需要 settings / 定时器 / 文档
        模型一大串真实对象，而这里要钉住的是"这一步有没有接上"。
        '''
        source = (workspace_module.__file__.rsplit('/', 2)[0]
                  + '/workspace/auto_build/auto_build.py')
        with open(source, encoding='utf-8') as handle:
            text = handle.read()
        start = text.index('def schedule_build_for_reload')
        end = text.index('def on_document_saved', start)
        body = text[start:end]
        self.assertIn('arm_diff_baseline_for_external_write', body)
        # 必须在调度构建之前：这一轮构建就该带上新基线。
        self.assertLess(body.index('arm_diff_baseline_for_external_write'),
                        body.index('schedule_build(document'))


if __name__ == '__main__':
    unittest.main()
