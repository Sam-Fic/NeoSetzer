#!/usr/bin/env python3
# coding: utf-8
#
# 边界与持久化：用户视角里最容易"看起来像坏了"的几处。
#
# 每一条都对应一次真实审计发现：
#   1. 撤销掉所有改动后，空状态说"还没有可比较的内容"（像功能坏了）；
#   2. 基线没有持久化，"重启后还能接着看"其实不成立；
#   3. `.neosetzer/` 被 `git add -A` 收进私有快照，嵌套且污染 git status；
#   4. 计数要能只按"还有多少处待看"算，不依赖排版矩形。

import builtins
import unittest
from unittest import mock

# presenter 方法体里有 _() 调用（运行时由启动脚本注入 builtins）。
builtins._ = getattr(builtins, '_', lambda message: message)

from setzer.helpers import phitex_compare


class SnapshotExcludesTest(unittest.TestCase):
    '''私有快照绝不能把 NeoSetzer 自己的目录收进用户仓库。'''

    def test_excludes_declared(self):
        excludes = phitex_compare._SNAPSHOT_EXCLUDES
        self.assertIn('.neosetzer', excludes)
        self.assertIn('.phitex', excludes)

    def test_add_strips_excludes_from_temp_index(self):
        '''排除必须在临时索引上执行（只声明不用等于没做）。'''
        with open(phitex_compare.__file__, encoding='utf-8') as handle:
            source = handle.read()
        self.assertIn("_SNAPSHOT_EXCLUDES", source)
        self.assertIn("'update-index', '--force-remove'", source)


class MatchesCurrentTextTest(unittest.TestCase):
    '''"没有改动"与"还没有基线"必须区分得开。'''

    def _review(self, baseline_text, current_text, ref='/tmp/base.tex'):
        from setzer.document.diff_view.diff_review import DiffReview

        document = mock.Mock()
        document.get_all_text.return_value = current_text
        review = DiffReview.__new__(DiffReview)
        review.document = document
        review.baseline_ref = ref
        review.baseline_text = baseline_text
        return review

    def test_identical_text_matches(self):
        self.assertTrue(self._review('same', 'same').matches_current_text())

    def test_different_text_does_not_match(self):
        self.assertFalse(self._review('same', 'changed').matches_current_text())

    def test_without_baseline_never_matches(self):
        self.assertFalse(
            self._review('same', 'same', ref=None).matches_current_text())

    def test_document_error_is_not_reported_as_match(self):
        '''读正文失败时不能谎称"没有改动"。'''
        review = self._review('same', 'same')
        review.document.get_all_text.side_effect = RuntimeError('closing')
        self.assertFalse(review.matches_current_text())


class EmptyStateWordingTest(unittest.TestCase):
    '''空状态几种处境的标题/说明都不同（源码级守护）。

    widget 行为另有真实 GTK 测试；这里钉住"几种说法没有退化成一种"。
    '''

    def _set_state_body(self):
        with open('setzer/document/preview/preview_viewgtk.py',
                  encoding='utf-8') as handle:
            source = handle.read()
        class_start = source.index('class DiffEmptyView')
        start = source.index('def set_state', class_start)
        return source[start:]

    def test_states_have_distinct_copy(self):
        body = self._set_state_body()
        self.assertIn("_('No Changes')", body)
        self.assertIn('The document is identical to the baseline', body)
        self.assertIn("_('No Typeset Changes')", body)
        self.assertIn('typeset PDF', body)
        self.assertIn('Set a baseline first', body)
        self.assertIn('matches_baseline', body)
        self.assertIn('no_visible_changes', body)

    def test_git_first_wording(self):
        body = self._set_state_body()
        self.assertIn('See What Changed Since the Last Commit', body)

    def test_text_mode_wording_is_gone(self):
        '''文本降级已移除：不该再出现"会给你文本 diff"的承诺。'''
        body = self._set_state_body()
        self.assertNotIn('text_mode', body)
        self.assertNotIn('text diff until a version', body)


class VisibleChangeCountTest(unittest.TestCase):
    """计数只说"还有多少处待看"，不再分归属。"""

    def _preview(self, result, rectangles=(), accepted=()):
        from setzer.document.preview import preview as mod

        class Fake:
            diff_result = None
            diff_rectangles = ()
            diff_accepted_blocks = set()

            visible_change_count = mod.Preview.visible_change_count
            visible_diff_rectangles = mod.Preview.visible_diff_rectangles

        fake = Fake()
        fake.diff_result = result
        fake.diff_rectangles = list(rectangles)
        fake.diff_accepted_blocks = set(accepted)
        return fake

    def test_counts_all_changes(self):
        result = {'changes': [{'n': 1}, {'n': 2}, {'n': 3}], 'rectangles': []}
        self.assertEqual(self._preview(result).visible_change_count(), 3)

    def test_accepted_blocks_are_not_counted(self):
        result = {'changes': [{'n': 1, 'block_id': 'a'},
                              {'n': 2, 'block_id': 'b'}], 'rectangles': []}
        self.assertEqual(
            self._preview(result, accepted={'a'}).visible_change_count(), 1)

    def test_falls_back_to_rectangles(self):
        result = {'changes': [], 'rectangles': []}
        rectangles = [{'n': 1, 'block_id': 'a'}]
        self.assertEqual(
            self._preview(result, rectangles).visible_change_count(), 1)

    def test_visible_rectangles_skip_accepted(self):
        rectangles = [{'n': 1, 'block_id': 'a'}, {'n': 2, 'block_id': 'b'}]
        result = {'changes': [], 'rectangles': []}
        visible = self._preview(result, rectangles,
                                accepted={'a'}).visible_diff_rectangles()
        self.assertEqual([item['n'] for item in visible], [2])


class DiffRectangleClampTest(unittest.TestCase):
    '''compare 的超页 bbox 必须裁进页面，角标锚点才不会落到页外。'''

    def _preview(self, page_sizes=((595.28, 841.89),)):
        from setzer.document.preview import preview as mod
        preview = mod.Preview.__new__(mod.Preview)
        preview.diff_result = {'changes': []}
        preview.page_sizes = list(page_sizes)
        return preview

    def test_oversized_bbox_is_clamped_to_page(self):
        preview = self._preview()
        rectangle = {'page': 1, 'h': 136.19, 'v': 195.29,
                     'width': 2284.07 - 136.19, 'height': 195.29 - 77.59,
                     'kind': 'change', 'n': 13}
        decorated = preview._decorate_diff_rectangles([rectangle])
        self.assertEqual(len(decorated), 1)
        clamped = decorated[0]
        self.assertAlmostEqual(clamped['h'], 136.19)
        self.assertAlmostEqual(clamped['h'] + clamped['width'], 595.28)
        self.assertAlmostEqual(clamped['v'], 195.29)
        self.assertAlmostEqual(clamped['v'] - clamped['height'], 77.59)

    def test_bbox_entirely_outside_page_is_dropped(self):
        preview = self._preview()
        rectangle = {'page': 1, 'h': 700.0, 'v': 100.0,
                     'width': 50.0, 'height': 20.0, 'n': 2}
        self.assertEqual(preview._decorate_diff_rectangles([rectangle]), [])

    def test_unknown_page_is_left_untouched(self):
        preview = self._preview()
        rectangle = {'page': 9, 'h': 10.0, 'v': 40.0,
                     'width': 30.0, 'height': 5.0, 'n': 3}
        decorated = preview._decorate_diff_rectangles([rectangle])
        self.assertEqual(decorated[0]['h'], 10.0)
        self.assertEqual(decorated[0]['v'], 40.0)


class BaselinePersistenceTest(unittest.TestCase):
    '''基线持久化：重启后能接着看，且失效的引用必须被丢弃。'''

    def _document(self, filename='/tmp/proj/main.tex', toolchain=True):
        document = mock.Mock()
        document.get_filename.return_value = filename
        diff_review = mock.Mock()
        document.build_system = mock.Mock(diff_review=diff_review)
        document.preview = object() if toolchain else None
        if not toolchain:
            document.build_system = None
        return document, diff_review

    def _data(self, **overrides):
        data = {'diff_baseline': {
            'ref': '/tmp/proj/.neosetzer/ai-baseline/main.tex',
            'source': 'ai',
            'filename': '/tmp/proj/main.tex',
            'text': 'old text',
        }}
        data['diff_baseline'].update(overrides)
        return data

    def _restore(self, document, data, file_exists=True):
        from setzer.settings.document_settings import DocumentSettings
        with mock.patch('os.path.isfile', return_value=file_exists):
            DocumentSettings._restore_diff_baseline(document, data)

    def test_valid_baseline_is_restored(self):
        document, diff_review = self._document()
        self._restore(document, self._data())
        diff_review.arm_baseline.assert_called_once_with(
            '/tmp/proj/.neosetzer/ai-baseline/main.tex', 'old text', source='ai')

    def test_missing_snapshot_is_dropped(self):
        document, diff_review = self._document()
        self._restore(document, self._data(), file_exists=False)
        diff_review.arm_baseline.assert_not_called()

    def test_invalid_baseline_still_restores_accepted_blocks(self):
        '''基线失效（快照被删/文档另存）只丢基线，接受集合要尽量保留。'''
        document, diff_review = self._document()
        data = self._data()
        data['diff_accepted_blocks'] = ['block-a', 'block-b']
        self._restore(document, data, file_exists=False)
        diff_review.arm_baseline.assert_not_called()
        diff_review.restore_accepted_blocks.assert_called_once_with(
            ['block-a', 'block-b'])

    def test_moved_document_still_restores_accepted_blocks(self):
        document, diff_review = self._document(filename='/tmp/elsewhere/main.tex')
        data = self._data()
        data['diff_accepted_blocks'] = ['block-a']
        self._restore(document, data)
        diff_review.arm_baseline.assert_not_called()
        diff_review.restore_accepted_blocks.assert_called_once_with(['block-a'])

    def test_git_sha_survives_without_file_check(self):
        document, diff_review = self._document()
        self._restore(document, self._data(ref='a' * 40), file_exists=False)
        diff_review.arm_baseline.assert_called_once()

    def test_lightweight_document_parks_baseline(self):
        document, _unused = self._document(toolchain=False)
        document._pending_diff_baseline = None
        self._restore(document, self._data())
        self.assertIsNotNone(document._pending_diff_baseline)

    def test_parked_baseline_is_applied_once(self):
        from setzer.settings.document_settings import DocumentSettings
        document, diff_review = self._document()
        document._pending_diff_baseline = {
            'ref': '/tmp/proj/.neosetzer/ai-baseline/main.tex',
            'source': 'ai', 'filename': '/tmp/proj/main.tex', 'text': 'old',
        }
        DocumentSettings.apply_pending_diff_baseline(document)
        diff_review.arm_baseline.assert_called_once()
        self.assertIsNone(document._pending_diff_baseline)
        DocumentSettings.apply_pending_diff_baseline(document)
        diff_review.arm_baseline.assert_called_once()

    def test_parked_accepted_blocks_are_applied_once(self):
        '''基线失效时只寄存了接受集合：工具链就绪后必须补装。'''
        from setzer.settings.document_settings import DocumentSettings
        document, diff_review = self._document()
        document._pending_diff_baseline = None
        document._pending_diff_accepted = ['block-a']
        DocumentSettings.apply_pending_diff_baseline(document)
        diff_review.restore_accepted_blocks.assert_called_once_with(['block-a'])
        self.assertIsNone(document._pending_diff_accepted)
        DocumentSettings.apply_pending_diff_baseline(document)
        diff_review.restore_accepted_blocks.assert_called_once()

    def test_absent_key_is_noop(self):
        document, diff_review = self._document()
        self._restore(document, {})
        diff_review.arm_baseline.assert_not_called()

    def test_save_writes_baseline_when_present(self):
        '''保存侧：有基线时写进文档状态（否则重启无从恢复）。'''
        with open('setzer/settings/document_settings.py',
                  encoding='utf-8') as handle:
            source = handle.read()
        start = source.index('def save_document_state')
        body = source[start:]
        self.assertIn("document_data['diff_baseline']", body)
        self.assertIn("'ref'", body)
        self.assertIn("'text'", body)
        self.assertIn("'file_untracked'", body)


class BaselineChannelChoiceTest(unittest.TestCase):
    '''未保存的 buffer 不能走 git 快照（会漏掉还没落盘的内容）。'''

    def _workspace(self, modified):
        from setzer.workspace import workspace as mod
        workspace = mod.Workspace.__new__(mod.Workspace)
        settings = mock.Mock()
        settings.get_value.return_value = True
        document = mock.Mock()
        document.is_latex_document.return_value = True
        document.get_filename.return_value = '/tmp/proj/main.tex'
        document.get_all_text.return_value = 'buffer text'
        document.source_buffer.get_modified.return_value = modified
        diff_review = mock.Mock()
        document.build_system = mock.Mock(diff_review=diff_review)
        workspace._agent_sessions = None
        workspace.settings = settings
        self.document = document
        self.diff_review = diff_review
        self.settings = settings
        return workspace

    def _snapshot(self, workspace, source, git_returns='deadbeef'):
        import setzer.app.service_locator as locator
        with mock.patch.object(locator.ServiceLocator, 'get_settings',
                               return_value=self.settings), \
             mock.patch('setzer.helpers.phitex_compare.write_git_snapshot',
                        return_value=git_returns) as git_snap, \
             mock.patch('setzer.helpers.phitex_compare.write_baseline',
                        return_value='/tmp/proj/.neosetzer/ai-baseline/main.tex') as file_snap:
            ok, reason = workspace.snapshot_diff_baseline(self.document, source=source)
        return ok, reason, git_snap, file_snap

    def test_unsaved_buffer_uses_file_channel(self):
        workspace = self._workspace(modified=True)
        ok, _reason, git_snap, file_snap = self._snapshot(workspace, 'ai')
        self.assertTrue(ok)
        git_snap.assert_not_called()
        file_snap.assert_called_once()

    def test_saved_document_prefers_git_channel(self):
        workspace = self._workspace(modified=False)
        ok, _reason, git_snap, file_snap = self._snapshot(workspace, 'ai')
        self.assertTrue(ok)
        git_snap.assert_called_once()
        file_snap.assert_not_called()

    def test_unsaved_subfile_override_is_captured_in_git_snapshot(self):
        '''主文件干净但子文件 buffer 未保存：git 快照要带上子文件内存态。'''
        workspace = self._workspace(modified=False)
        subdocument = mock.Mock()
        subdocument.get_filename.return_value = '/tmp/proj/chapters/sub.tex'
        subdocument.source_buffer.get_modified.return_value = True
        subdocument.get_all_text.return_value = 'sub buffer'
        workspace.open_documents = [self.document, subdocument]
        ok, _reason, git_snap, file_snap = self._snapshot(workspace, 'ai')
        self.assertTrue(ok)
        file_snap.assert_not_called()
        git_snap.assert_called_once()
        overrides = git_snap.call_args.kwargs.get('overrides')
        self.assertEqual(overrides,
                         {'/tmp/proj/chapters/sub.tex': 'sub buffer'})

    def test_save_project_documents_saves_dirty_subfile(self):
        workspace = self._workspace(modified=False)
        subdocument = mock.Mock()
        subdocument.get_filename.return_value = '/tmp/proj/chapters/sub.tex'
        subdocument.source_buffer.get_modified.return_value = True
        subdocument.save_to_disk.return_value = True
        workspace.open_documents = [self.document, subdocument]
        self.assertTrue(workspace.save_project_documents(self.document))
        subdocument.save_to_disk.assert_called_once_with(show_toast=False)
        self.document.save_to_disk.assert_not_called()

    def test_explicit_head_reads_commit_not_worktree(self):
        '''Compare with HEAD 必须武装 HEAD 提交里的正文，而不是当前工作区
        快照——后者等于拿当前内容和自己比，diff 恒空。'''
        workspace = self._workspace(modified=True)
        import setzer.app.service_locator as locator
        with mock.patch.object(locator.ServiceLocator, 'get_settings',
                               return_value=self.settings), \
             mock.patch('setzer.helpers.phitex_compare.write_git_snapshot') as git_snap, \
             mock.patch('setzer.helpers.phitex_compare.write_baseline') as file_snap, \
             mock.patch('setzer.helpers.phitex_compare.head_commit',
                        return_value='a' * 40), \
             mock.patch('setzer.helpers.phitex_compare.rev_file_text',
                        return_value='HEAD text') as rev_text:
            ok, reason = workspace.snapshot_diff_baseline(self.document, source='git')
        self.assertTrue(ok)
        self.assertIsNone(reason)
        git_snap.assert_not_called()
        file_snap.assert_not_called()
        rev_text.assert_called_once()
        self.diff_review.arm_baseline.assert_called_once_with(
            'a' * 40, 'HEAD text', source='git')

    def test_explicit_head_untracked_file_marks_added(self):
        workspace = self._workspace(modified=False)
        import setzer.app.service_locator as locator
        with mock.patch.object(locator.ServiceLocator, 'get_settings',
                               return_value=self.settings), \
             mock.patch('setzer.helpers.phitex_compare.head_commit',
                        return_value='b' * 40), \
             mock.patch('setzer.helpers.phitex_compare.rev_file_text',
                        return_value=None):
            ok, _reason = workspace.snapshot_diff_baseline(self.document, source='git')
        self.assertTrue(ok)
        self.diff_review.arm_baseline.assert_called_once_with(
            'b' * 40, '', source='git')
        self.assertTrue(self.diff_review.baseline_file_untracked)

    def test_explicit_head_without_commit_reports_failure(self):
        workspace = self._workspace(modified=False)
        import setzer.app.service_locator as locator
        with mock.patch.object(locator.ServiceLocator, 'get_settings',
                               return_value=self.settings), \
             mock.patch('setzer.helpers.phitex_compare.head_commit',
                        return_value=None):
            ok, reason = workspace.snapshot_diff_baseline(self.document, source='git')
        self.assertFalse(ok)
        self.assertEqual(reason, 'snapshot-failed')
        self.diff_review.arm_baseline.assert_not_called()


class GitAvailabilityTest(unittest.TestCase):
    '''空仓库（没有 HEAD）不提供 Compare with HEAD 入口。'''

    def _presenter(self):
        from setzer.workspace.preview_panel import preview_panel_presenter as mod
        return mod.PreviewPanelPresenter.__new__(mod.PreviewPanelPresenter)

    def _document(self):
        document = mock.Mock()
        document.get_filename.return_value = '/tmp/proj/main.tex'
        return document

    def _settings(self):
        settings = mock.Mock()
        settings.get_value.return_value = True
        return settings

    def test_repo_without_commit_is_unavailable(self):
        presenter = self._presenter()
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                        staticmethod(self._settings)), \
             mock.patch('setzer.vcs.git_repository.GitRepository.get_for_path',
                        return_value=object()), \
             mock.patch('setzer.helpers.phitex_compare.has_head_commit',
                        return_value=False):
            self.assertFalse(presenter._git_available(self._document()))

    def test_repo_with_commit_is_available(self):
        presenter = self._presenter()
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                        staticmethod(self._settings)), \
             mock.patch('setzer.vcs.git_repository.GitRepository.get_for_path',
                        return_value=object()), \
             mock.patch('setzer.helpers.phitex_compare.has_head_commit',
                        return_value=True):
            self.assertTrue(presenter._git_available(self._document()))


if __name__ == '__main__':
    unittest.main()

class PhiTexOnlyGateTest(unittest.TestCase):
    """Diff 只在 PhiTeX 的 session compare 可用时提供。

    理由不是"实现简单"，而是实时性：这一档的价值在于改完立刻看到排版结果。
    没有 compare 时靠手动刷新或文本级降级都达不到，给一个半成品比不给更糟。
    """

    def _presenter(self, typeset_available, latex=True, has_preview=True):
        from setzer.workspace.preview_panel import preview_panel_presenter as mod
        presenter = mod.PreviewPanelPresenter.__new__(mod.PreviewPanelPresenter)
        presenter._typeset_diff_available = lambda: typeset_available
        document = mock.Mock()
        document.is_latex_document.return_value = latex
        document.preview = object() if has_preview else None
        return presenter, document

    def test_enabled_when_phitex_available(self):
        presenter, document = self._presenter(True)
        self.assertTrue(presenter._diff_document_supported(document))

    def test_disabled_without_phitex(self):
        presenter, document = self._presenter(False)
        self.assertFalse(presenter._diff_document_supported(document))

    def test_disabled_for_non_latex(self):
        presenter, document = self._presenter(True, latex=False)
        self.assertFalse(presenter._diff_document_supported(document))

    def test_disabled_without_toolchain(self):
        presenter, document = self._presenter(True, has_preview=False)
        self.assertFalse(presenter._diff_document_supported(document))

    def test_falls_back_to_pdf_mode(self):
        """档位不可用时 set_mode('diff') 静默留在 pdf。"""
        presenter, document = self._presenter(False)
        presenter.mode = 'pdf'
        presenter.document = document
        presenter._target_document = lambda: document
        presenter.view = mock.Mock()
        presenter._sync_mode_switch = mock.Mock()
        from setzer.workspace.preview_panel import preview_panel_presenter as mod
        mod.PreviewPanelPresenter.set_mode(presenter, 'diff')
        self.assertEqual(presenter.mode, 'pdf')


class NoDiffReadyToastTest(unittest.TestCase):
    """成功 diff 结果一律不弹 toast（无论归属），失败才弹。

    归属是基线以来的累计启发式标签，拿它弹窗会在人后续打字时反复误报；
    未查看结果由工具栏 Diff 档的未读圆点承接（见 test_preview_diff_mode）。
    """

    def _call_handler(self, result):
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        rel = 'setzer/document/preview/preview_presenter.py'
        tree = ast.parse((root / rel).read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'PreviewPresenter')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == 'on_diff_state_changed')
        namespace = {}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), rel, 'exec'), namespace)
        subject = mock.Mock()
        subject.diff_result = result
        subject.diff_failure_detail = 'main.tex:3: error'
        preview = mock.Mock()
        preview.diff_result = result
        preview.diff_failure_detail = 'main.tex:3: error'
        namespace['on_diff_state_changed'](subject, preview)
        return subject

    def test_success_never_toasts_and_still_redraws(self):
        subject = self._call_handler({'change_count': 3, 'pages': 15})
        subject.view.drawing_area.queue_draw.assert_called_once_with()
        subject._show_diff_failed_toast.assert_not_called()

    def test_none_result_redraws_without_toast(self):
        subject = self._call_handler(None)
        subject.view.drawing_area.queue_draw.assert_called_once_with()
        subject._show_diff_failed_toast.assert_not_called()

    def test_failed_result_toasts(self):
        subject = self._call_handler({'failed': True})
        subject.view.drawing_area.queue_draw.assert_called_once_with()
        subject._show_diff_failed_toast.assert_called_once_with('main.tex:3: error')

    def test_git_source_does_not_toast_here(self):
        subject = self._call_handler({'failed': True, 'source': 'git'})
        subject.view.drawing_area.queue_draw.assert_called_once_with()
        subject._show_diff_failed_toast.assert_not_called()


class DiffFailedToastOnceTest(unittest.TestCase):
    """diff 排版失败一条失败链只弹一次 toast，成功后解锁，详情走持久状态。"""

    def setUp(self):
        from setzer.document.preview.preview_presenter import PreviewPresenter
        self.presenter = PreviewPresenter.__new__(PreviewPresenter)
        self.presenter.view = mock.Mock(toast_overlay=object())
        self.presenter.preview = mock.Mock()
        self.presenter.view.drawing_area = mock.Mock()
        self.show_patch = mock.patch(
            'setzer.document.preview.preview_presenter.toast_helpers.show',
            return_value=True)
        self.mock_show = self.show_patch.start()
        self.addCleanup(self.show_patch.stop)

    def _result(self, failed, detail=''):
        self.presenter.preview.diff_result = {'failed': failed}
        self.presenter.preview.diff_failure_detail = detail
        self.presenter.on_diff_state_changed(self.presenter.preview)

    def test_repeated_failures_and_load_failures_share_one_latch(self):
        self._result(True, 'l.10: first error')
        self._result(True, 'l.20: different detail')
        self.presenter.on_diff_view_load_failed(self.presenter.preview)
        self.mock_show.assert_called_once()
        kwargs = self.mock_show.call_args.kwargs
        self.assertEqual(kwargs['overlay'], self.presenter.view.toast_overlay)
        self.assertTrue(kwargs['button_label'])
        self.assertNotIn('l.10', self.mock_show.call_args.args[0])

    def test_success_and_none_unlock_next_failure(self):
        self._result(True)
        self._result(False)
        self._result(True)
        self.presenter.preview.diff_result = None
        self.presenter.on_diff_state_changed(self.presenter.preview)
        self._result(True)
        self.assertEqual(self.mock_show.call_count, 3)

    def test_git_failure_does_not_lock_latch(self):
        self.presenter.preview.diff_result = {'failed': True, 'source': 'git'}
        self.presenter.on_diff_state_changed(self.presenter.preview)
        self.mock_show.assert_not_called()
        self._result(True)
        self.mock_show.assert_called_once()
