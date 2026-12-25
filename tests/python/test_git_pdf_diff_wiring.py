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
#   - 交付的 result 必须带 source='git'——preview_presenter 的排版失败
#     toast 对 git 路径不适用，靠这个键早退（成功结果一律不发 toast）。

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
        '''交付的 result 必须带 source='git'（失败 toast 靠它早退）。'''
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

    def test_presenter_git_gate_suppresses_failed_toast(self):
        '''source=='git' 必须早退，挡在排版失败 toast 之前；成功 toast 已移除。'''
        source = (ROOT / PREVIEW_PRESENTER).read_text(encoding='utf-8')
        gate = source.index("result.get('source', 'ai') == 'git'")
        failed_toast = source.index("'diff_view_failed'")
        self.assertLess(gate, failed_toast)
        self.assertNotIn("'diff_view_ready'", source)
        self.assertNotIn('agent_touched', source)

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

    # —— 在途时再点别的文件：最后选择排队，不静默丢弃 ——————————

    def _bare_section(self):
        from unittest import mock
        from setzer.workspace.sidebar.git.git_section import GitSection
        section = GitSection.__new__(GitSection)
        section._pdf_diff_running = False
        section._pdf_diff_pending = None
        section._pdf_diff_token = 7
        section.settings = mock.Mock()
        section.settings.get_value.return_value = True
        return section

    def test_busy_click_records_last_choice(self):
        '''在途查询期间点击不吞掉：记录为最后选择，更晚的点击覆盖更早的。'''
        section = self._bare_section()
        section._pdf_diff_running = True
        entry_b = {'path': 'b.tex'}
        entry_c = {'path': 'c.tex'}
        self.assertTrue(section._open_pdf_diff(entry_b))
        self.assertIs(section._pdf_diff_pending, entry_b)
        self.assertTrue(section._open_pdf_diff(entry_c))
        self.assertIs(section._pdf_diff_pending, entry_c)

    def test_done_opens_last_choice_over_stale_result(self):
        '''查询完成且有不同文件的最后选择：丢弃旧后端、重走路由、清空状态。'''
        from unittest import mock
        section = self._bare_section()
        section._pdf_diff_running = True
        document = mock.Mock()
        entry = {'path': 'a.tex'}
        pending = {'path': 'b.tex'}
        section._pdf_diff_pending = pending
        section._preview_target_document = mock.Mock(return_value=document)
        section._discard_unused_pdf_backend = mock.Mock()
        section.on_file_row_activated = mock.Mock()
        payload = {'pdf': '/tmp/a.pdf', 'changes': [{'id': 1}]}
        self.assertFalse(section._on_pdf_diff_done(
            document, entry, payload, token=7, backend=object()))
        self.assertFalse(section._pdf_diff_running)
        self.assertIsNone(section._pdf_diff_pending)
        section._discard_unused_pdf_backend.assert_called_once()
        section.on_file_row_activated.assert_called_once_with(None, pending)
        document.preview.set_diff_result.assert_not_called()

    def test_done_same_path_pending_shows_result(self):
        '''在途时重复点同一文件不触发二次重跑，按原流程交付本次结果。'''
        from unittest import mock
        section = self._bare_section()
        section._pdf_diff_running = True
        document = mock.Mock()
        entry = {'path': 'a.tex'}
        section._pdf_diff_pending = {'path': 'a.tex'}
        section._preview_target_document = mock.Mock(return_value=document)
        section._discard_unused_pdf_backend = mock.Mock()
        section.on_file_row_activated = mock.Mock()
        section.show_error = mock.Mock()
        section._show_text_diff = mock.Mock()
        # payload 无 pdf：走兜底文本 diff 分支，验证 entry 原样交付。
        section._on_pdf_diff_done(
            document, entry, {'pdf': None}, token=7, backend=object())
        self.assertIsNone(section._pdf_diff_pending)
        section.on_file_row_activated.assert_not_called()
        section._show_text_diff.assert_called_once_with(entry)

    def test_stale_callback_clears_pending(self):
        '''文档/仓库切换后迟到的回调不得留下跨上下文的待打开选择。'''
        from unittest import mock
        section = self._bare_section()
        section._pdf_diff_pending = {'path': 'b.tex'}
        section._preview_target_document = mock.Mock(return_value=object())
        section._discard_unused_pdf_backend = mock.Mock()
        self.assertFalse(section._on_pdf_diff_done(
            mock.Mock(), {'path': 'a.tex'}, None, token=6, backend=object()))
        self.assertIsNone(section._pdf_diff_pending)

    def _done_section(self, document):
        from unittest import mock
        section = self._bare_section()
        section.repo = mock.Mock(root='/repo/proj')
        section._preview_target_document = mock.Mock(return_value=document)
        section._discard_unused_pdf_backend = mock.Mock()
        section.show_error = mock.Mock()
        section._show_text_diff = mock.Mock()
        return section

    def _done_document(self):
        from unittest import mock
        document = mock.Mock()
        document.get_filename.return_value = '/repo/proj/main.tex'
        document.preview = mock.Mock(presenter=None)
        return document

    def test_result_carries_synctex_and_filters_to_entry_file(self):
        '''Git 结果保留 latexdiff 的 synctex，并只展示点击文件的改动。'''
        document = self._done_document()
        section = self._done_section(document)
        synctex = {'pdf': '/tmp/diff.pdf', 'directory': '/tmp', 'files': {}}
        payload = {
            'pdf': '/tmp/diff.pdf', 'pages': 2, 'errors': [],
            'backend': 'latexdiff', 'synctex': synctex,
            'changes': [
                {'n': 1, 'kind': 'add', 'page': 1, 'bbox': [1, 2, 3, 4],
                 'file': 'chapters/a.tex', 'line': 2,
                 'old_text': '', 'new_text': 'x'},
                {'n': 2, 'kind': 'add', 'page': 1, 'bbox': [1, 2, 3, 4],
                 'file': 'chapters/b.tex', 'line': 2,
                 'old_text': '', 'new_text': 'y'},
            ],
        }
        entry = {'path': 'chapters/a.tex'}
        section._on_pdf_diff_done(document, entry, payload, token=7,
                                  backend=object())
        result = document.preview.set_diff_result.call_args.args[0]
        self.assertEqual(len(result['changes']), 1)
        self.assertEqual(result['changes'][0]['file'], 'chapters/a.tex')
        self.assertEqual(result['synctex'], synctex)
        section._show_text_diff.assert_not_called()

    def test_result_copies_pdf_and_synctex_meta_to_same_dir(self):
        '''PDF 副本旁边的 .synctex.gz 也要跟着复制，元数据改指副本目录。'''
        import os
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = os.path.join(tmp.name, 'main-diff.pdf')
        source_gz = os.path.join(tmp.name, 'main-diff.synctex.gz')
        with open(source, 'wb') as handle:
            handle.write(b'%PDF-1.4 diff')
        with open(source_gz, 'wb') as handle:
            handle.write(b'synctex-data')
        document = self._done_document()
        section = self._done_section(document)
        synctex = {'pdf': source, 'directory': tmp.name, 'files': {}}
        payload = {
            'pdf': source, 'pages': 1, 'errors': [],
            'backend': 'latexdiff', 'synctex': synctex,
            'changes': [
                {'n': 1, 'kind': 'add', 'page': 1, 'bbox': [1, 2, 3, 4],
                 'file': 'chapters/a.tex', 'line': 2,
                 'old_text': '', 'new_text': 'x'},
            ],
        }
        section._on_pdf_diff_done(
            document, {'path': 'chapters/a.tex'}, payload, token=7,
            backend=object())
        result = document.preview.set_diff_result.call_args.args[0]
        destination = result['pdf']
        self.addCleanup(section._remove_pdf_copy_files, destination)
        self.assertNotEqual(destination, source)
        self.assertTrue(os.path.isfile(destination))
        self.assertEqual(result['synctex']['pdf'], destination)
        self.assertEqual(result['synctex']['directory'],
                         os.path.dirname(destination))
        copied_gz = os.path.splitext(destination)[0] + '.synctex.gz'
        self.assertTrue(os.path.isfile(copied_gz))
        with open(copied_gz, 'rb') as handle:
            self.assertEqual(handle.read(), b'synctex-data')

    def test_no_changes_for_entry_file_falls_back_to_text_diff(self):
        '''点击的文件在整篇 diff 里无改动时，回退该文件的文本 diff。'''
        document = self._done_document()
        section = self._done_section(document)
        payload = {
            'pdf': '/tmp/diff.pdf', 'pages': 2, 'errors': [],
            'backend': 'latexdiff',
            'changes': [
                {'n': 1, 'kind': 'add', 'page': 1, 'bbox': [1, 2, 3, 4],
                 'file': 'chapters/a.tex', 'line': 2,
                 'old_text': '', 'new_text': 'x'},
            ],
        }
        entry = {'path': 'chapters/c.tex'}
        section._on_pdf_diff_done(document, entry, payload, token=7,
                                  backend=object())
        document.preview.set_diff_result.assert_not_called()
        section._show_text_diff.assert_called_once_with(entry)


if __name__ == '__main__':
    unittest.main()
