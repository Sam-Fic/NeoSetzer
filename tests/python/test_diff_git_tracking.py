#!/usr/bin/env python3
# coding: utf-8
#
# Diff 跟着 Git 版本动：默认基线、未读角标、逐块处置的接线。
#
# 这一版的核心语义变化是"基线不再只由 AI 任务产生"：
#   * 在 git 仓库里 → 默认以 HEAD 为基线，人和 agent 的改动都在里面；
#   * 没有 git → 回退手动基线（空状态页给入口）。
#
# 另外守三件事：
#   * 未读角标只表达"这一版结果没看过"，重复送达同一版不该反复点亮；
#   * 接受是显示层决定，绝不写文档；
#   * 撤销只在唯一命中时执行。

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from setzer.document.diff_view import diff_review as dr_module


def _git_repo(path):
    subprocess.run(['git', 'init', '-q', path], check=True,
                   capture_output=True)
    subprocess.run(['git', '-C', path, '-c', 'user.name=t',
                    '-c', 'user.email=t@t', 'commit', '-qm', 'x',
                    '--allow-empty'], check=True, capture_output=True)


class DefaultBaselineTest(unittest.TestCase):
    """ensure_default_baseline：有 git 用 HEAD，没有就什么都不做。"""

    def _review(self, filename, text):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.get_filename.return_value = filename
        review.document.get_all_text.return_value = text
        review.baseline_ref = None
        review.baseline_text = None
        review.baseline_source = None
        review.baseline_filename = None
        review._last_compared_text = None
        review._shutdown = False
        review._agent_active_until = 0.0
        review.ledger = mock.Mock()
        return review

    def test_uses_head_when_in_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            _git_repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('committed\n')
            subprocess.run(['git', '-C', directory, 'add', '-A'], check=True,
                           capture_output=True)
            subprocess.run(['git', '-C', directory, '-c', 'user.name=t',
                            '-c', 'user.email=t@t', 'commit', '-qm', 'add'],
                           check=True, capture_output=True)
            # 提交后再改：基线应是"提交时的内容"。
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('edited\n')

            review = self._review(main, 'edited\n')
            self.assertTrue(review.ensure_default_baseline())
            self.assertEqual(review.baseline_source, 'git')
            # 钉成具体 sha（不是 'HEAD'）：'HEAD' 会随提交前移，与固定的
            # 基线正文脱节，用户提交后会继续看到已经提交过的改动。
            self.assertNotEqual(review.baseline_ref, 'HEAD')
            self.assertEqual(len(review.baseline_ref), 40)
            self.assertEqual(review.baseline_text, 'committed\n')
            # 与当前正文不同：说明"改动"确实可见。
            self.assertFalse(review.matches_current_text())

    def test_nested_file_uses_repository_root_relative_head_path(self):
        with tempfile.TemporaryDirectory() as directory:
            _git_repo(directory)
            chapters = os.path.join(directory, 'chapters')
            os.makedirs(chapters)
            main = os.path.join(chapters, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('committed nested\n')
            subprocess.run(['git', '-C', directory, 'add', '-A'], check=True,
                           capture_output=True)
            subprocess.run(['git', '-C', directory, '-c', 'user.name=t',
                            '-c', 'user.email=t@t', 'commit', '-qm', 'nested'],
                           check=True, capture_output=True)
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('edited nested\n')

            review = self._review(main, 'edited nested\n')
            self.assertTrue(review.ensure_default_baseline())
            # 若误用 HEAD:main.tex（相对仓库根），正文会为空。
            self.assertEqual(review.baseline_text, 'committed nested\n')

    def test_untracked_file_gets_empty_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            _git_repo(directory)
            main = os.path.join(directory, 'new.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('brand new\n')
            review = self._review(main, 'brand new\n')
            self.assertTrue(review.ensure_default_baseline())
            # 不在 HEAD 里：基线正文记空串 → 整篇都是新增。
            self.assertEqual(review.baseline_text, '')

    def test_no_repository_leaves_baseline_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('x\n')
            review = self._review(main, 'x\n')
            self.assertFalse(review.ensure_default_baseline())
            self.assertIsNone(review.baseline_ref)

    def test_existing_baseline_is_not_replaced(self):
        review = self._review('/tmp/p/main.tex', 'x')
        review.baseline_ref = '/tmp/snapshot.tex'
        self.assertFalse(review.ensure_default_baseline())
        self.assertEqual(review.baseline_ref, '/tmp/snapshot.tex')


class AgentActivityWindowTest(unittest.TestCase):

    def _review(self):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review._agent_active_until = 0.0
        return review

    def test_starts_closed(self):
        self.assertFalse(self._review().agent_in_flight())

    def test_marking_opens_window(self):
        review = self._review()
        review.mark_agent_activity()
        self.assertTrue(review.agent_in_flight())

    def test_expired_window_is_closed(self):
        review = self._review()
        review.mark_agent_activity()
        review._agent_active_until = 0.0
        self.assertFalse(review.agent_in_flight())


class AcceptBlockTest(unittest.TestCase):

    def _review(self):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.preview.diff_accepted_blocks = set()
        review.document.preview.layout = None
        return review

    def test_accept_adds_to_set_without_touching_document(self):
        review = self._review()
        self.assertTrue(review.accept_block('abc'))
        self.assertIn('abc', review.document.preview.diff_accepted_blocks)
        # 接受绝不写文档。
        review.document.source_buffer.begin_user_action.assert_not_called()

    def test_accept_is_idempotent(self):
        review = self._review()
        self.assertTrue(review.accept_block('abc'))
        self.assertFalse(review.accept_block('abc'))

    def test_accept_requires_block_id(self):
        review = self._review()
        self.assertFalse(review.accept_block(None))
        self.assertFalse(review.accept_block(''))

    def test_restore_replaces_set(self):
        review = self._review()
        review.restore_accepted_blocks(['a', 'b'])
        self.assertEqual(review.accepted_blocks(), {'a', 'b'})
        review.restore_accepted_blocks(None)
        self.assertEqual(review.accepted_blocks(), set())


class RevertBlockTest(unittest.TestCase):

    def _review(self, text, buffer_text=None):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.get_filename.return_value = '/tmp/p/main.tex'
        review.document.get_all_text.return_value = buffer_text or text
        review.document.source_buffer.get_char_count.return_value = len(text)
        review._shutdown = False
        return review

    def test_refuses_when_text_not_unique(self):
        review = self._review('same\nsame')
        change = {'file': '/tmp/p/main.tex', 'line': 1,
                  'old_text': 'old', 'new_text': 'same'}
        ok, reason = review.revert_block(change)
        self.assertFalse(ok)
        self.assertEqual(reason, 'not-locatable')

    def test_refuses_when_new_text_absent(self):
        review = self._review('nothing here')
        change = {'file': '/tmp/p/main.tex', 'line': 1,
                  'old_text': 'old', 'new_text': 'gone'}
        ok, reason = review.revert_block(change)
        self.assertFalse(ok)
        self.assertEqual(reason, 'not-locatable')

    def test_missing_subfile_is_not_locatable(self):
        """子文件既没打开、也不在磁盘上：拒绝，不动任何东西。"""
        review = self._review('x')
        change = {'file': '/tmp/p/chapters/intro.tex', 'line': 1,
                  'old_text': 'a', 'new_text': 'b'}
        ok, reason = review.revert_block(change)
        self.assertFalse(ok)
        self.assertIn(reason, ('not-locatable', 'other-file'))

    def test_refuses_bad_change(self):
        review = self._review('x')
        ok, reason = review.revert_block(None)
        self.assertFalse(ok)
        self.assertEqual(reason, 'bad-change')


if __name__ == '__main__':
    unittest.main()


class PinnedBaselineTest(unittest.TestCase):
    """基线钉成具体 sha，且提交后能前移。

    审计发现的缺陷：基线引用写 'HEAD'（会移动）+ 正文是固定快照，用户一
    提交两者就脱节——提交过的内容继续显示成"待审阅的改动"。用户主动提交
    后看到 diff 变化是符合预期的，不跟随才是意外。
    """

    def _review(self, main, text='v2\n'):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.get_filename.return_value = main
        review.document.get_all_text.return_value = text
        review.document.preview.diff_accepted_blocks = set()
        review.baseline_ref = None
        review.baseline_text = None
        review.baseline_source = None
        review.baseline_filename = None
        review._last_compared_text = None
        review._shutdown = False
        review._agent_active_until = 0.0
        # clear_baseline → stop_compare 会读外部占位标记（Git 页 PDF diff）。
        review._external_compare = False
        review.ledger = mock.Mock()
        return review

    def _repo(self, directory):
        subprocess.run(['git', 'init', '-q', directory], check=True)
        git = lambda *args: subprocess.run(
            ['git', '-C', directory, '-c', 'user.name=t', '-c', 'user.email=t@t',
             *args], check=True, capture_output=True)
        return git

    def test_baseline_pins_commit_sha_not_head(self):
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = self._review(main)
            self.assertTrue(review.ensure_default_baseline())
            self.assertNotEqual(review.baseline_ref, 'HEAD')
            self.assertEqual(len(review.baseline_ref), 40)   # 完整 sha
            self.assertEqual(review.baseline_text, 'v1\n')

    def test_commit_advances_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = self._review(main)
            review.ensure_default_baseline()
            first = review.baseline_ref
            self.assertFalse(review.refresh_git_baseline())   # 没有新提交

            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v2\n')
            git('add', '-A')
            git('commit', '-qm', 'c2')

            self.assertTrue(review.refresh_git_baseline())
            self.assertNotEqual(review.baseline_ref, first)
            self.assertEqual(review.baseline_text, 'v2\n')
            # 幂等：同一提交再问一次不该动。
            self.assertFalse(review.refresh_git_baseline())

    def test_commit_keeps_accepted_blocks(self):
        """提交前移**不清**已接受集合：指纹自己会失效。

        基线前移后，受影响的块 old_text 变了 → 指纹变 → 重新出现；没受
        影响的块指纹不变 → 审阅进度保住。全量清空会逼用户重审一遍与本次
        提交无关的改动。
        """
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = self._review(main)
            review.ensure_default_baseline()
            review.document.preview.diff_accepted_blocks = {'still-relevant'}
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v2\n')
            git('add', '-A')
            git('commit', '-qm', 'c2')

            review.refresh_git_baseline()
            self.assertEqual(review.document.preview.diff_accepted_blocks,
                             {'still-relevant'})

    def test_cleared_baseline_is_not_auto_rearmed(self):
        """显式 Clear baseline 之后，再进 Diff 档不该被悄悄重新武装。

        审计发现的缺陷：presenter 每次进 Diff 档都调 ensure_default_baseline，
        于是"我刚清了基线"在切一次档位后就被覆盖回 HEAD——显式意图失效。
        显式 arm_baseline（Set baseline / AI 发送 / 对比 HEAD）才解除抑制。
        """
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = self._review(main)
            # clear_baseline → stop_compare 会取 build_system；给它一个没有
            # latex builder 的桩，避免真的起子进程。
            review.build_system = mock.Mock()
            review.build_system.builders = {}
            review._accepted_preview_active = False
            review._accepted_generation = 0
            review._accepted_pending = False
            review._accepted_delivered_key = None
            review._auto_baseline_suppressed = False
            review.baseline_file_untracked = False

            self.assertTrue(review.ensure_default_baseline())
            review.clear_baseline()
            self.assertIsNone(review.baseline_ref)

            # 切一次档位：不再自动取 HEAD。
            self.assertFalse(review.ensure_default_baseline())
            self.assertIsNone(review.baseline_ref)

            # 显式武装一次：抑制解除，之后又能自动取了。
            review.arm_baseline('/tmp/snapshot.tex', 'v1\n', source='manual')
            self.assertFalse(review._auto_baseline_suppressed)
            review.clear_baseline()
            self.assertFalse(review.ensure_default_baseline())

    def test_manual_baseline_is_not_advanced(self):
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = self._review(main)
            review.baseline_ref = '/tmp/snapshot.tex'
            review.baseline_text = 'snapshot'
            review.baseline_source = 'manual'
            self.assertFalse(review.refresh_git_baseline())
            self.assertEqual(review.baseline_ref, '/tmp/snapshot.tex')

    def test_untracked_file_is_all_added(self):
        """未跟踪的 .tex：整篇按新增显示（这是正确语义，不是缺陷）。"""
        with tempfile.TemporaryDirectory() as directory:
            git = self._repo(directory)
            main = os.path.join(directory, 'brand-new.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('line one\nline two\n')
            git('commit', '-qm', 'empty', '--allow-empty')

            review = self._review(main, 'line one\nline two\n')
            self.assertTrue(review.ensure_default_baseline())
            self.assertEqual(review.baseline_text, '')
            self.assertFalse(review.matches_current_text())


class UntrackedFlagTest(unittest.TestCase):
    """未跟踪文件的标记只用于解释，不改变 diff 语义。"""

    def _review(self):
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.baseline_ref = None
        review.baseline_text = None
        review.baseline_source = None
        review.baseline_filename = None
        review.baseline_file_untracked = False
        review._last_compared_text = None
        review._shutdown = False
        review.document = mock.Mock()
        review.document.get_filename.return_value = '/tmp/p/main.tex'
        review.ledger = mock.Mock()
        return review

    def test_flag_set_for_untracked(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['git', 'init', '-q', directory], check=True)
            main = os.path.join(directory, 'new.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('x\n')
            subprocess.run(['git', '-C', directory, '-c', 'user.name=t',
                            '-c', 'user.email=t@t', 'commit', '-qm', 'e',
                            '--allow-empty'], check=True, capture_output=True)
            review = self._review()
            review.document.get_filename.return_value = main
            review.ensure_default_baseline()
            self.assertTrue(review.baseline_file_untracked)

    def test_flag_cleared_for_manual_baseline(self):
        review = self._review()
        review.baseline_file_untracked = True
        review.arm_baseline('/tmp/snap.tex', 'text', source='manual')
        self.assertFalse(review.baseline_file_untracked)

    def test_empty_file_is_not_reported_as_untracked(self):
        """文件本身为空 ≠ 文件不在提交里。"""
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['git', 'init', '-q', directory], check=True)
            main = os.path.join(directory, 'empty.tex')
            with open(main, 'w', encoding='utf-8'):
                pass
            git = lambda *a: subprocess.run(
                ['git', '-C', directory, '-c', 'user.name=t',
                 '-c', 'user.email=t@t', *a], check=True, capture_output=True)
            git('add', '-A')
            git('commit', '-qm', 'c')
            review = self._review()
            review.document.get_filename.return_value = main
            review.ensure_default_baseline()
            self.assertFalse(review.baseline_file_untracked)


class SubFileRevertTest(unittest.TestCase):
    """子文件（input/include 的章节）也要能撤销。

    * 子文件已打开 → 走它的 buffer（可 Ctrl+Z）；
    * 没打开 → 直接写磁盘，reason='on-disk'，调用方必须告知不可撤销；
    * 唯一性不满足时一律拒绝，磁盘一个字节都不动。
    """

    def _review(self, directory):
        main = os.path.join(directory, 'main.tex')
        with open(main, 'w', encoding='utf-8') as handle:
            handle.write('main\n')
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.get_filename.return_value = main
        review.document.get_all_text.return_value = 'main\n'
        review.document.preview = object()
        review._shutdown = False
        review._main_filename = lambda: main
        return review

    def test_reverts_subfile_on_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            chapters = os.path.join(directory, 'chapters')
            os.makedirs(chapters)
            sub = os.path.join(chapters, 'intro.tex')
            with open(sub, 'w', encoding='utf-8') as handle:
                handle.write('alpha\nchanged line\nomega\n')
            review = self._review(directory)
            change = {'n': 1, 'kind': 'change', 'file': 'chapters/intro.tex',
                      'line': 2, 'old_text': 'original line',
                      'new_text': 'changed line'}
            ok, reason = review.revert_block(change)
            self.assertTrue(ok)
            self.assertEqual(reason, 'on-disk')
            with open(sub, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'alpha\noriginal line\nomega\n')

    def test_refuses_when_subfile_text_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            chapters = os.path.join(directory, 'chapters')
            os.makedirs(chapters)
            sub = os.path.join(chapters, 'intro.tex')
            with open(sub, 'w', encoding='utf-8') as handle:
                handle.write('dup\ndup\n')
            review = self._review(directory)
            change = {'n': 1, 'kind': 'change', 'file': 'chapters/intro.tex',
                      'line': 1, 'old_text': 'x', 'new_text': 'dup'}
            ok, reason = review.revert_block(change)
            self.assertFalse(ok)
            self.assertEqual(reason, 'not-locatable')
            with open(sub, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'dup\ndup\n')

    def test_refuses_missing_subfile(self):
        with tempfile.TemporaryDirectory() as directory:
            review = self._review(directory)
            change = {'n': 1, 'kind': 'change', 'file': 'chapters/none.tex',
                      'line': 1, 'old_text': 'a', 'new_text': 'b'}
            ok, reason = review.revert_block(change)
            self.assertFalse(ok)
            self.assertEqual(reason, 'not-locatable')

    def test_on_disk_write_rechecks_content(self):
        """写盘前核对内容：期间被别处改过就不覆盖。"""
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'x.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('now different\n')
            # 传进去的 text 是"旧读到的内容"，与磁盘不符 → 拒绝
            ok = dr_module.DiffReview._revert_on_disk(
                path, 'stale text', 0, 5, 'replacement')
            self.assertFalse(ok)
            with open(path, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'now different\n')

    def test_on_disk_write_keeps_file_mode(self):
        """写回用户子文件不能顺带改权限：0640 存完还是 0640。"""
        from setzer.helpers import persistence
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'x.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('old text\n')
            os.chmod(path, 0o640)
            with mock.patch.object(persistence, 'atomic_write_user_file',
                                   wraps=persistence.atomic_write_user_file) as write:
                ok = dr_module.DiffReview._revert_on_disk(
                    path, 'old text\n', 0, 3, 'new')
            self.assertTrue(ok)
            self.assertEqual(write.call_count, 1)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
            with open(path, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'new text\n')

    def test_on_disk_write_failure_leaves_original_intact(self):
        """写盘中途失败（ENOSPC 等）不许留下半份文件——这条路径没有 undo。"""
        import errno as errno_module
        from setzer.helpers import persistence
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'x.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('old text\n')
            with mock.patch.object(persistence.os, 'fsync',
                                   side_effect=OSError(errno_module.ENOSPC,
                                                       'No space left')):
                ok = dr_module.DiffReview._revert_on_disk(
                    path, 'old text\n', 0, 3, 'new')
            self.assertFalse(ok)
            with open(path, encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'old text\n')
            self.assertEqual([name for name in os.listdir(directory)
                              if name.endswith('.tmp')], [])


class AutoRefreshWiringTest(unittest.TestCase):
    """提交后自动前移 + 重算：订阅仓库 state_changed。

    GitRepository 已监听 .git/HEAD（500ms 去抖），这里只验"搭上了这班车"
    且"只有真的前移了才动画面"。
    """

    def _presenter(self):
        from setzer.workspace.preview_panel import preview_panel_presenter as mod
        presenter = mod.PreviewPanelPresenter.__new__(mod.PreviewPanelPresenter)
        presenter._diff_git_repo = None
        presenter._diff_seen_result = None
        presenter.mode = 'pdf'
        presenter.view = mock.Mock()
        presenter.workspace = mock.Mock()
        presenter._target_document = lambda: None
        presenter._start_diff_refresh = mock.Mock()
        presenter._sync_diff_navigator = mock.Mock()
        presenter._sync_diff_status = mock.Mock()
        presenter._sync_diff_unread = mock.Mock()
        return presenter

    def test_advances_and_refreshes_when_head_moved(self):
        presenter = self._presenter()
        diff_review = mock.Mock()
        diff_review.refresh_git_baseline.return_value = True
        presenter._target_diff_review = lambda: diff_review
        presenter._target_preview = lambda: object()

        presenter.on_diff_repo_state_changed(mock.Mock())
        diff_review.refresh_git_baseline.assert_called_once()
        presenter._start_diff_refresh.assert_called_once()

    def test_quiet_when_no_commit(self):
        """普通保存也会触发 state_changed：基线没动就不该重算。"""
        presenter = self._presenter()
        diff_review = mock.Mock()
        diff_review.refresh_git_baseline.return_value = False
        presenter._target_diff_review = lambda: diff_review
        presenter._target_preview = lambda: object()

        presenter.on_diff_repo_state_changed(mock.Mock())
        presenter._start_diff_refresh.assert_not_called()

    def test_watch_is_wired_on_document_switch(self):
        source = open('setzer/workspace/preview_panel/preview_panel_presenter.py',
                      encoding='utf-8').read()
        self.assertIn('_sync_diff_git_watch()', source)
        self.assertIn("connect('state_changed', self.on_diff_repo_state_changed)",
                      source)


class DescribeRevertTest(unittest.TestCase):
    """撤销前的预判：弹窗据此决定按钮与提示，避免"点了才失败"。"""

    def _review(self, directory):
        main = os.path.join(directory, 'main.tex')
        with open(main, 'w', encoding='utf-8') as handle:
            handle.write('main changed\n')
        review = dr_module.DiffReview.__new__(dr_module.DiffReview)
        review.document = mock.Mock()
        review.document.get_filename.return_value = main
        review.document.get_all_text.return_value = 'main changed\n'
        review.document.preview = object()
        review._shutdown = False
        review._main_filename = lambda: main
        return review

    def test_main_file_is_undoable(self):
        with tempfile.TemporaryDirectory() as directory:
            review = self._review(directory)
            info = review.describe_revert(
                {'file': 'main.tex', 'old_text': 'main', 'new_text': 'main changed'})
            self.assertTrue(info['available'])
            self.assertEqual(info['target'], 'main')
            self.assertTrue(info['undoable'])

    def test_subfile_on_disk_is_not_undoable(self):
        with tempfile.TemporaryDirectory() as directory:
            chapters = os.path.join(directory, 'chapters')
            os.makedirs(chapters)
            with open(os.path.join(chapters, 'intro.tex'), 'w',
                      encoding='utf-8') as handle:
                handle.write('alpha\nnew\n')
            review = self._review(directory)
            info = review.describe_revert(
                {'file': 'chapters/intro.tex', 'old_text': 'old', 'new_text': 'new'})
            self.assertTrue(info['available'])
            self.assertEqual(info['target'], 'subfile-disk')
            self.assertFalse(info['undoable'])
            self.assertEqual(info['path'], 'intro.tex')

    def test_missing_subfile_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            review = self._review(directory)
            info = review.describe_revert(
                {'file': 'chapters/none.tex', 'old_text': 'a', 'new_text': 'b'})
            self.assertFalse(info['available'])

    def test_ambiguous_text_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            review = self._review(directory)
            review.document.get_all_text.return_value = 'dup\ndup\n'
            info = review.describe_revert(
                {'file': 'main.tex', 'old_text': 'x', 'new_text': 'dup'})
            self.assertFalse(info['available'])

    def test_bad_change_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            review = self._review(directory)
            self.assertFalse(review.describe_revert(None)['available'])


class AcceptSurvivesCommitTest(unittest.TestCase):
    """「接受」是审阅进度：基线前移**不清**接受集合，靠指纹自己失效。

    旧实现基线前移时全量清空接受记录，理由是"新基线下的改动可能沿用旧
    指纹"。但指纹是内容寻址的（kind + old_text + new_text + occurrence）：
    提交前移后，受影响的块 old_text 变了 → 指纹变 → 重新出现；没受影响的
    块指纹不变 → 审阅进度该保住。全量清空会逼用户重审一遍与本次提交无关
    的改动。孤儿 ID（改动已进提交、块消失）无害：split_accepted 只认当前
    结果里的块，load/dump 会去重。
    """

    def test_commit_keeps_accepted_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['git', 'init', '-q', directory], check=True)
            main = os.path.join(directory, 'main.tex')
            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v1\n')
            git = lambda *a: subprocess.run(
                ['git', '-C', directory, '-c', 'user.name=t',
                 '-c', 'user.email=t@t', *a], check=True, capture_output=True)
            git('add', '-A')
            git('commit', '-qm', 'c1')

            review = dr_module.DiffReview.__new__(dr_module.DiffReview)
            review.document = mock.Mock()
            review.document.get_filename.return_value = main
            review.document.get_all_text.return_value = 'v2\n'
            review.document.preview.diff_accepted_blocks = set()
            review.baseline_ref = None
            review.baseline_text = None
            review.baseline_source = None
            review.baseline_filename = None
            review._last_compared_text = None
            review._shutdown = False
            review._agent_active_until = 0.0
            review.ledger = mock.Mock()

            review.ensure_default_baseline()
            review.document.preview.diff_accepted_blocks = {'block-a'}

            with open(main, 'w', encoding='utf-8') as handle:
                handle.write('v2\n')
            git('add', '-A')
            git('commit', '-qm', 'c2')

            self.assertTrue(review.refresh_git_baseline())
            self.assertEqual(review.document.preview.diff_accepted_blocks,
                             {'block-a'})
