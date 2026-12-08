#!/usr/bin/env python3
# coding: utf-8
#
# 高频构建下的四类 UI 反馈抑制。
#
# PhiTeX live 强制自动构建、延迟 150ms，等于把"一次构建"从几分钟一次变成
# 每秒六次。原本被慢节奏掩护过去的反馈会当场变成干扰：构建日志面板反复
# 弹开、淡出循环变成常驻 60fps 全页重绘。构建结果本身已由按钮区与
# BottomSheet 表达，不再发结果 toast。

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from setzer.workspace.build_log import build_log_states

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
    '''F2：自动构建只露摘要条，PhiTeX live 下完全不碰面板。'''

    def log(self, live, is_auto, auto_build_log='errors', state='hidden',
            auto_shown=False, errors=1, warnings=0, badboxes=0):
        fns = load_method(
            'setzer/workspace/build_log/build_log.py', 'BuildLog',
            {'update_items'}, {'build_log_states': build_log_states})
        build_log = mock.Mock()
        build_log.settings = SimpleNamespace(
            get_value=lambda section, key: (
                auto_build_log if key == 'auto_build_autoshow_log' else 'errors'))
        build_system = SimpleNamespace(
            build_log_data={'items': []},
            document_has_been_built=True,
            is_auto_build=is_auto,
            is_phitex_live_build=lambda: live,
            get_error_count=lambda: errors,
            get_warning_count=lambda: warnings,
            get_badbox_count=lambda: badboxes)
        build_log.document = SimpleNamespace(build_system=build_system)
        build_log.workspace = SimpleNamespace(
            get_build_log_state=lambda: state,
            build_log_auto_shown=auto_shown,
            request_build_log_state=mock.Mock())
        build_log.add_change_code = mock.Mock()
        build_log.items = []
        build_log.signal_finish_adding = lambda: None
        build_log.update_items = lambda just_built: fns.update_items(
            build_log, just_built)
        return build_log

    def test_phitex_live_auto_build_does_not_touch_the_panel(self):
        build_log = self.log(live=True, is_auto=True)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_not_called()

    def test_other_engine_auto_build_peeks(self):
        build_log = self.log(live=False, is_auto=True)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_called_once_with(
            'peek', origin='build')

    def test_manual_build_expands(self):
        build_log = self.log(live=True, is_auto=False)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_called_once_with(
            'expanded', origin='build')

    def test_auto_build_respects_its_own_never_threshold(self):
        build_log = self.log(live=False, is_auto=True, auto_build_log='never')
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_not_called()

    def test_manual_build_ignores_auto_build_threshold(self):
        build_log = self.log(live=False, is_auto=False, auto_build_log='never')
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_called_once_with(
            'expanded', origin='build')

    def test_auto_shown_panel_hides_after_successful_build(self):
        build_log = self.log(live=False, is_auto=False, state='expanded',
                             auto_shown=True, errors=0)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_called_once_with(
            'hidden', origin='build')

    def test_user_opened_panel_stays_after_success(self):
        build_log = self.log(live=False, is_auto=False, state='expanded',
                             auto_shown=False, errors=0)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_not_called()

    def test_auto_shown_panel_with_errors_stays_on_auto_build(self):
        build_log = self.log(live=False, is_auto=True, state='peek',
                             auto_shown=True, errors=2)
        build_log.update_items(True)
        build_log.workspace.request_build_log_state.assert_not_called()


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
