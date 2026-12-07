#!/usr/bin/env python3
# coding: utf-8
#
# 高频构建下的四类 UI 反馈抑制。
#
# PhiTeX live 强制自动构建、延迟 150ms，等于把"一次构建"从几分钟一次变成
# 每秒六次。原本被慢节奏掩护过去的反馈会当场变成干扰：结果 toast 叠成墙、
# 构建日志面板反复弹开、淡出循环变成常驻 60fps 全页重绘。这几条判定就是
# 那条因果链的落点，值得单独钉住。

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load_method(relative_path, class_name, method_names, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    wanted = [node for node in cls.body if isinstance(node, ast.FunctionDef)
              and node.name in method_names]
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(source), 'exec'), namespace)
    return SimpleNamespace(**{node.name: namespace[node.name] for node in wanted})


class ToastSuppressionTest(unittest.TestCase):
    '''F1：结果 toast 只在值得说的时候说。

    「非必要不打扰」（docs/ui-guidelines.md）：按钮区常驻的 Success!/Failed(N)!
    已是每轮构建的完整反馈。自动构建（任何引擎，含 PhiTeX live）的结果一律
    静默且不记账；只有手动构建的失败发 toast，其后的手动成功才算"恢复"。
    '''

    def setUp(self):
        self.fns = load_method(
            'setzer/document/build_widget/build_widget.py', 'BuildWidget',
            {'_suppress_result_toast'}, {})

    def build_system(self, live=True, auto=True, error_count=0):
        bs = mock.Mock()
        bs.is_phitex_live_build.return_value = live
        bs.is_auto_build = auto
        bs.get_error_count.return_value = error_count
        return bs

    def widget(self, last=None):
        return SimpleNamespace(_last_toasted_error_count=last)

    def test_success_is_silent_without_prior_announced_errors(self):
        widget = self.widget()
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(), 'success'))
        widget = self.widget(last=0)
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(), 'success'))

    def test_success_is_silent_even_for_manual_builds(self):
        widget = self.widget()
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(auto=False), 'success'))

    def test_recovery_from_errors_still_announces_success(self):
        '''手动构建失败后修好，用户最关心的恰是"我改对了"。'''
        widget = self.widget(last=3)
        self.assertFalse(self.fns._suppress_result_toast(
            widget, self.build_system(auto=False), 'success'))
        self.assertEqual(widget._last_toasted_error_count, 0)

    def test_auto_build_errors_are_silent_on_any_engine(self):
        '''自动构建报错是打字中间态：PhiTeX live 与传统引擎同样静默。'''
        widget = self.widget(last=None)
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(live=True, auto=True, error_count=2), 'error'))
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(live=False, auto=True, error_count=2), 'error'))

    def test_manual_build_errors_still_toast(self):
        widget = self.widget(last=None)
        self.assertFalse(self.fns._suppress_result_toast(
            widget, self.build_system(live=False, auto=False, error_count=2), 'error'))

    def test_announced_failures_drive_recovery(self):
        '''手动失败播报并记住错误数；其后的成功才算"恢复"，要播报。'''
        widget = self.widget(last=None)
        self.assertFalse(self.fns._suppress_result_toast(
            widget, self.build_system(auto=False, error_count=4), 'error'))
        self.assertEqual(widget._last_toasted_error_count, 4)
        self.assertFalse(self.fns._suppress_result_toast(
            widget, self.build_system(auto=False, error_count=0), 'success'))
        self.assertEqual(widget._last_toasted_error_count, 0)

    def test_auto_build_results_are_fully_silent(self):
        '''自动构建成功/失败都静默，且失败不记账——没弹过 toast 的失败
        不能在其后的成功里被说成"恢复了"。'''
        widget = self.widget()
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(auto=True, error_count=4), 'error'))
        self.assertIsNone(widget._last_toasted_error_count)
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(auto=True, error_count=0), 'success'))

    def test_auto_success_is_silent_even_after_announced_failure(self):
        '''手动失败已播报过，但随后的自动构建成功也不补 toast：恢复已经由
        按钮、行内标记和预览表达，逐轮再弹只是噪音。'''
        widget = self.widget(last=3)
        self.assertTrue(self.fns._suppress_result_toast(
            widget, self.build_system(auto=True), 'success'))
        self.assertEqual(widget._last_toasted_error_count, 0)

    def test_unrelated_messages_not_affected(self):
        self.assertFalse(self.fns._suppress_result_toast(
            self.widget(), self.build_system(), ''))


class ResultToastVisibilityTest(unittest.TestCase):
    '''有弹窗展示结果时不再补 toast（弹窗与 toast 只留一个）。'''

    def _show(self, is_open):
        fns = load_method(
            'setzer/document/build_widget/build_widget.py', 'BuildWidget',
            {'_show_result_toast_if_log_hidden'},
            {'ServiceLocator': SimpleNamespace(
                get_workspace=lambda: SimpleNamespace(
                    build_log=SimpleNamespace(is_open=is_open)))})
        owner = SimpleNamespace(_show_toast=mock.Mock())
        fns._show_result_toast_if_log_hidden(owner, 'Build failed')
        return owner._show_toast

    def test_open_build_log_wins(self):
        self._show(True).assert_not_called()

    def test_hidden_build_log_falls_back_to_toast(self):
        self._show(False).assert_called_once_with('Build failed')


class FadeLoopBranchTest(unittest.TestCase):
    '''F3：连续高亮时不跑逐帧淡出。'''

    def presenter(self, live, fade_id=None, timeout_id=None, reduced=False):
        ns = {'animation_prefs': SimpleNamespace(is_reduced=lambda: reduced),
              'GLib': mock.Mock(timeout_add=mock.Mock(return_value=7))}
        fns = load_method('setzer/document/preview/preview_presenter.py',
                          'PreviewPresenter',
                          {'start_fade_loop', 'cancel_fade_loop'}, ns)
        presenter = mock.Mock()
        presenter._fade_loop_id = fade_id
        presenter._fade_timeout_id = timeout_id
        presenter._current_time_factor = 0
        presenter.highlight_duration = 1.5
        presenter.preview = SimpleNamespace(
            document=SimpleNamespace(
                build_system=SimpleNamespace(is_phitex_live_build=lambda: live)))
        presenter.cancel_fade_loop = lambda: None
        presenter.start_fade_loop = lambda: fns.start_fade_loop(presenter)
        return presenter, ns['GLib']

    def test_continuous_flashes_use_the_timeout_path(self):
        presenter, GLib = self.presenter(live=True, fade_id=3)
        presenter.start_fade_loop()
        GLib.timeout_add.assert_called_once()
        self.assertEqual(presenter._fade_timeout_id, 7)

    def test_first_flash_keeps_the_tick_animation(self):
        '''停手后的第一闪仍要有淡出——那是"我改完了"的收束感。'''
        presenter, GLib = self.presenter(live=True, fade_id=None)
        presenter.start_fade_loop()
        GLib.timeout_add.assert_not_called()
        presenter.view.drawing_area.add_tick_callback.assert_called_once()

    def test_other_engines_keep_the_tick_animation(self):
        presenter, GLib = self.presenter(live=False, fade_id=3)
        presenter.start_fade_loop()
        GLib.timeout_add.assert_not_called()
        presenter.view.drawing_area.add_tick_callback.assert_called_once()

    def test_missing_build_system_falls_back_to_tick(self):
        '''本类单测按需抽取方法 + 桩命名空间，拿不到引擎就保持原手感。'''
        presenter, GLib = self.presenter(live=True, fade_id=3)
        presenter.preview = SimpleNamespace()
        presenter.start_fade_loop()
        GLib.timeout_add.assert_not_called()

    def test_reduced_motion_still_wins(self):
        presenter, GLib = self.presenter(live=False, fade_id=None, reduced=True)
        presenter.start_fade_loop()
        GLib.timeout_add.assert_called_once()


class BuildLogPopupTest(unittest.TestCase):
    '''F2：自动构建的日志弹窗走独立阈值，PhiTeX live 下永不自动弹。'''

    def log(self, live, is_auto, auto_build_log='errors'):
        fns = load_method('setzer/workspace/build_log/build_log.py', 'BuildLog',
                          {'update_items'}, {})
        build_log = mock.Mock()
        build_log.settings = SimpleNamespace(
            get_value=lambda section, key: auto_build_log if key == 'auto_build_autoshow_log' else 'errors')
        build_log.document = SimpleNamespace(
            build_system=SimpleNamespace(
                build_log_data={'items': []},
                is_auto_build=is_auto,
                is_phitex_live_build=lambda: live))
        # 复刻真实 count_items 的 never 语义：never 时没有可展示项。
        build_log.has_items = lambda mode: mode != 'never'
        build_log.update_items = lambda just_built: fns.update_items(build_log, just_built)
        return build_log

    def test_phitex_live_auto_build_does_not_open_the_panel(self):
        build_log = self.log(live=True, is_auto=True)
        build_log.update_items(True)
        build_log.workspace.set_show_build_log.assert_not_called()

    def test_other_engine_auto_build_still_opens(self):
        build_log = self.log(live=False, is_auto=True)
        build_log.update_items(True)
        build_log.workspace.set_show_build_log.assert_called_once_with(True)

    def test_manual_build_still_opens(self):
        build_log = self.log(live=True, is_auto=False)
        build_log.update_items(True)
        build_log.workspace.set_show_build_log.assert_called_once_with(True)

    def test_auto_build_respects_its_own_never_threshold(self):
        '''自动构建阈值设为 never 时不弹，即使手动阈值仍是 errors。'''
        build_log = self.log(live=False, is_auto=True, auto_build_log='never')
        build_log.update_items(True)
        build_log.workspace.set_show_build_log.assert_not_called()

    def test_manual_build_ignores_auto_build_threshold(self):
        '''自动构建的 never 不影响手动构建。'''
        build_log = self.log(live=False, is_auto=False, auto_build_log='never')
        build_log.update_items(True)
        build_log.workspace.set_show_build_log.assert_called_once_with(True)


class DelayAndRetryTest(unittest.TestCase):
    '''F4：重试节奏跟着构建节奏走。'''

    def test_retry_interval_is_shorter_for_phitex(self):
        source = (ROOT / 'setzer/workspace/auto_build/auto_build.py').read_text(encoding='utf-8')
        self.assertIn('PHITEX_RETRY_INTERVAL_MS = 300', source)
        # 不能无条件用 1000ms 那个常数，否则 PhiTeX 下的撞车仍要等一秒。
        self.assertIn('if phitex_live and count <= self.MAX_RETRIES:', source)
        # 两个引擎都不放弃在途编辑：忙重试只拉长间隔，构建空闲后补编最新内容。
        self.assertNotIn('Auto-build skipped', source)
        self.assertNotIn('_skipped_warned', source)

    def test_schedule_replaces_the_pending_timer(self):
        '''每个文档最多一个待触发定时器：编辑/重试都是替换，不排队堆积。'''
        glib = SimpleNamespace(Source=SimpleNamespace(remove=mock.Mock()))
        namespace = {
            'GObject': SimpleNamespace(
                timeout_add=mock.Mock(side_effect=[11, 22])),
            'GLib': glib,
        }
        fns = load_method('setzer/workspace/auto_build/auto_build.py',
                          'AutoBuild', {'schedule_build', 'cancel_timer'},
                          namespace)
        owner = SimpleNamespace(timers=dict(), on_timer=mock.Mock())
        owner.cancel_timer = lambda document: fns.cancel_timer(owner, document)
        document = object()

        fns.schedule_build(owner, document, 1000)
        fns.schedule_build(owner, document, 1000)

        self.assertEqual(len(owner.timers), 1)
        self.assertEqual(owner.timers[document], 22)
        glib.Source.remove.assert_called_once_with(11)

    def test_busy_queue_is_not_toasted(self):
        source = (ROOT / 'setzer/workspace/auto_build/auto_build.py').read_text(encoding='utf-8')
        # 按钮区"正在构建"已经是完整反馈，排队本身不再发 toast。
        self.assertNotIn('Auto-build deferred', source)
        self.assertNotIn('Auto-build skipped', source)


if __name__ == '__main__':
    unittest.main()
