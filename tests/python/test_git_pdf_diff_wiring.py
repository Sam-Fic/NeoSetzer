#!/usr/bin/env python3
# coding: utf-8
#
# Git 页 LaTeX 文件 diff → PhiTeX PDF diff 管线的接线守护。
#
# 这条链的关键约束都是"顺序"性质的，纯源码顺序断言最稳：
#   - supports_compare / session 存活 / Diff 在途查询三个门控必须都在
#     compare 发起之前（JOB-diff session 并发会互相污染）；
#   - 解除 Diff 武装（diff_review.disarm()）必须在发起查询之前，否则后续
#     自动构建的 compare 会覆盖 git diff 结果；disarm 又绝不能走
#     end_review（会 stop_compare，打断紧接着的 git compare）；
#   - 交付的 result 必须带 source='git'——preview_presenter 的两条
#     toast（编辑完成 / 排版失败）对 git 路径都不适用，靠这个键早退。

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

GIT_SECTION = 'setzer/workspace/sidebar/git/git_section.py'
PREVIEW_PRESENTER = 'setzer/document/preview/preview_presenter.py'


class GitPdfDiffWiringTest(unittest.TestCase):

    def setUp(self):
        self.source = (ROOT / GIT_SECTION).read_text(encoding='utf-8')

    def index(self, needle):
        self.assertIn(needle, self.source)
        return self.source.index(needle)

    def test_gates_precede_compare(self):
        '''supports_compare / session 存活 / Diff 在途三个门控都在 compare 前。'''
        compare = self.index("session.compare('HEAD'")
        for gate in ('supports_compare()', 'session.pid is None',
                     'is_query_running()'):
            self.assertLess(self.index(gate), compare)

    def test_disarm_precedes_query_thread(self):
        '''解除 Diff 武装（diff_review.disarm()）在发起查询线程之前。

        且必须用 disarm 而非 end_review：后者会 stop_compare，把紧接
        着要跑的 git compare 所属的 JOB-diff session 停掉。'''
        disarm = self.index('diff_review.disarm()')
        thread = self.index('_pdf_diff_query')
        self.assertLess(disarm, thread)
        self.assertNotIn('diff_review.end_review()', self.source)
        # 旧字段名 baseline_path 已不存在于 DiffReview：残留写法是空操作。
        self.assertNotIn('diff_review.baseline_path', self.source)

    def test_external_compare_bracket(self):
        '''git compare 必须用 begin/end_external_compare 占住 JOB-diff session。

        光靠 disarm 不够：disarm 只阻止**新** compare 发起，而在途的 git
        compare 仍会被关 Diff 视图 / 关文档触发的 stop_compare 掐掉，本页
        拿到一个假失败再兜底文本 diff。占位必须在 compare 之前拿到、之后
        释放（缺了释放会让 JOB-diff 永久不可用）。
        '''
        begin = self.index('begin_external_compare')
        compare = self.index("session.compare('HEAD'")
        end = self.index('end_external_compare')
        self.assertLess(begin, compare)
        self.assertLess(compare, end)

    def test_result_carries_git_source(self):
        '''交付的 result 必须带 source='git'（toast 靠它早退）。'''
        source_marker = self.index("'source': 'git'")
        set_result = self.index('preview.set_diff_result(result)')
        self.assertLess(source_marker, set_result)

    def test_failed_flag_mirrors_diff_shape(self):
        '''result 与 DiffReview 同形状：failed 键必须在（diff_result_usable 依赖）。'''
        self.assertIn("'failed'", self.source)

    def test_result_carries_reference(self):
        '''result 必须带 reference：弹窗的 Typeset 裁剪图靠它重跑 png。

        发起前 disarm() 已清空 diff_review.baseline_ref，缺这个键
        _make_crop_provider 取不到基线，弹窗里永远只有文本没有排版图。
        '''
        self.assertIn("'reference': 'HEAD'", self.source)

    def test_file_rows_are_activatable(self):
        '''文件行必须显式 set_activatable(True)：AdwPreferencesRow 默认 False，
        漏掉这行点击行本体就毫无反应（曾导致「点不出 diff」的 bug）。'''
        source = (ROOT / 'setzer/workspace/sidebar/git/git_section_viewgtk.py').read_text(encoding='utf-8')
        start = source.index('def build_file_row')
        end = source.index('\n    def ', start + 1)
        self.assertIn('row.set_activatable(True)', source[start:end])

    def test_presenter_git_gate_suppresses_toasts(self):
        '''source=='git' 必须早退，挡在两条 toast（排版失败 / 编辑完成）之前。'''
        source = (ROOT / PREVIEW_PRESENTER).read_text(encoding='utf-8')
        gate = source.index("result.get('source', 'ai') == 'git'")
        failed_toast = source.index("'diff_view_failed'")
        ready_toast = source.index("'diff_view_ready'")
        self.assertLess(gate, failed_toast)
        self.assertLess(gate, ready_toast)

    def test_pdf_diff_uses_preview_target_document(self):
        '''多文件工程里当前是子文件时，Git PDF diff 必须对准预览目标主文件。'''
        from unittest import mock
        from setzer.workspace.sidebar.git.git_section import GitSection
        section = GitSection.__new__(GitSection)
        subdocument = object()
        rootdocument = object()
        section.document = subdocument
        section.workspace = mock.Mock()
        section.workspace.get_preview_target_document.return_value = rootdocument
        self.assertIs(section._preview_target_document(), rootdocument)
        section.workspace.get_preview_target_document.return_value = None
        self.assertIs(section._preview_target_document(), subdocument)


if __name__ == '__main__':
    unittest.main()
