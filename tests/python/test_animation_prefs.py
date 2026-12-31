#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''「减弱动画」偏好中枢（setzer.helpers.animation_prefs）的无界面测试。

中枢承担三件事，每件都要有回归保护：
1. 把每个 Stack/Revealer「本应有」的过渡记在控件上，按当前偏好落地，并在
   用户中途切换偏好时把**所有**已登记控件一起改回来（含各自不同的时长）；
2. 切换偏好后新建的控件必须立刻拿到正确状态，而不是等下次切换；
3. 对没有 transition 属性的 Adw.*SplitView，只能在 set_show_sidebar 这一次
   同步调用期间临时关掉 gtk-enable-animations —— 窗口/对话框的打开关闭动画
   不在减弱范围内，所以这个开关绝不允许留在 False；
4. 减弱动画对 Gtk.Revealer 只能把时长置 0，不能把 transition-type 置 NONE，
   否则收起的 revealer 仍按子控件全高申请尺寸。
'''

import ast
import gc
import re
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

from setzer.helpers import animation_prefs as ap


ROOT = Path(__file__).resolve().parents[2]


class FakeSettings:
    '''最小 Observable 替身：只实现 animation_prefs 用到的三个方法。'''

    def __init__(self, reduce_animations=False):
        self.data = {'preferences': {'reduce_animations': reduce_animations}}
        self.connected = {}

    def get_value(self, section, item):
        return self.data[section][item]

    def set_value(self, section, item, value):
        self.data[section][item] = value

    def connect(self, change_code, callback):
        self.connected.setdefault(change_code, set()).add(callback)

    def fire(self, parameter):
        for callback in self.connected.get('settings_changed', ()):
            callback(self, parameter)

    def toggle_reduce(self, value):
        self.set_value('preferences', 'reduce_animations', value)
        self.fire(('preferences', 'reduce_animations', value))


class FakeWidget:
    '''Gtk.Stack 替身：记录被写入的过渡类型与时长。'''

    def __init__(self):
        self.transition_type = None
        self.transition_duration = None

    def set_transition_type(self, value):
        self.transition_type = value

    def set_transition_duration(self, value):
        self.transition_duration = value


class FakeRevealer(FakeWidget):
    '''Gtk.Revealer 替身：带上 Revealer 专有 API 供 _is_revealer 识别。'''

    def get_reveal_child(self):
        return False


class FakeViewStack:
    '''Adw.ViewStack 替身：只有 crossfade 开关与时长，没有 transition-type。'''

    def __init__(self):
        self.enable_transitions = None
        self.transition_duration = None

    def set_enable_transitions(self, value):
        self.enable_transitions = value

    def set_transition_duration(self, value):
        self.transition_duration = value


class FakeGtkSettings:
    def __init__(self, enable_animations=True):
        self.props = {'gtk-enable-animations': enable_animations}
        self.history = []
        self.handlers = {}

    def get_property(self, name):
        return self.props[name]

    def set_property(self, name, value):
        self.props[name] = value
        self.history.append(value)
        if name == 'gtk-enable-animations':
            for callback in self.handlers.get('notify::gtk-enable-animations', ()):
                callback(self, None)

    def connect(self, signal, callback):
        self.handlers.setdefault(signal, []).append(callback)
        return len(self.handlers[signal])

    def disconnect(self, handler_id):
        for callbacks in self.handlers.values():
            if 0 < handler_id <= len(callbacks):
                callbacks.pop(handler_id - 1)


class AnimationPrefsTestCase(unittest.TestCase):

    def setUp(self):
        ap.reset()
        self.addCleanup(ap.reset)

    def install(self, reduce_animations=False):
        settings = FakeSettings(reduce_animations)
        ap.install(settings)
        return settings


class TestTransitionRegistration(AnimationPrefsTestCase):

    def test_applies_desired_transition_when_not_reduced(self):
        self.install(False)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        self.assertEqual(widget.transition_type, 5)
        self.assertEqual(widget.transition_duration, 200)

    def test_reduced_at_startup_suppresses_first_registration(self):
        '''偏好在启动时就是 True：界面构造期登记的控件不能先闪一下动画值。'''
        self.install(True)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        self.assertEqual(widget.transition_type, ap._NONE)
        self.assertEqual(widget.transition_duration, 0)

    def test_flipping_preference_reaches_every_registered_widget(self):
        settings = self.install(False)
        stack = FakeWidget()
        revealer = FakeRevealer()
        ap.set_transition(stack, 5, 200)
        ap.set_transition(revealer, 3, 150)
        settings.toggle_reduce(True)
        self.assertEqual((stack.transition_type, stack.transition_duration), (ap._NONE, 0))
        # Revealer 保留自己的滑动类型，只把时长置 0。
        self.assertEqual((revealer.transition_type, revealer.transition_duration), (3, 0))

    def test_flipping_back_restores_each_widgets_own_transition(self):
        '''关掉再打开：各控件必须回到**自己**的过渡类型与时长，不能被串成同一份。'''
        settings = self.install(False)
        stack = FakeWidget()
        revealer = FakeRevealer()
        ap.set_transition(stack, 5, 200)
        ap.set_transition(revealer, 3, 150)
        settings.toggle_reduce(True)
        settings.toggle_reduce(False)
        self.assertEqual((stack.transition_type, stack.transition_duration), (5, 200))
        self.assertEqual((revealer.transition_type, revealer.transition_duration), (3, 150))

    def test_widget_created_while_reduced_is_suppressed(self):
        '''切换偏好后新建的控件（如新文档的搜索栏）当场生效，无需重开偏好窗口。'''
        settings = self.install(False)
        settings.toggle_reduce(True)
        widget = FakeWidget()
        ap.set_transition(widget, 7, 250)
        self.assertEqual((widget.transition_type, widget.transition_duration), (ap._NONE, 0))

    def test_reregistering_updates_desired_transition(self):
        '''include_bibtex_file 按样式切换方向重复登记同一个 stack。'''
        settings = self.install(False)
        widget = FakeWidget()
        ap.set_transition(widget, 4, 200)
        ap.set_transition(widget, 6, 200)
        self.assertEqual(widget.transition_type, 6)
        settings.toggle_reduce(True)
        settings.toggle_reduce(False)
        self.assertEqual(widget.transition_type, 6)

    def test_unrelated_settings_changes_are_ignored(self):
        settings = self.install(False)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        settings.fire(('window_state', 'show_preview', True))
        settings.fire(('preferences', 'tab_width', 8))
        self.assertFalse(ap.is_reduced())
        self.assertEqual(widget.transition_type, 5)

    def test_bulk_preferences_reset_is_picked_up(self):
        '''reset_preferences 广播的是 ('preferences', None, None)。'''
        settings = self.install(True)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        self.assertEqual(widget.transition_type, ap._NONE)
        settings.set_value('preferences', 'reduce_animations', False)
        settings.fire(('preferences', None, None))
        self.assertEqual(widget.transition_type, 5)

    def test_destroyed_widgets_are_not_retained(self):
        '''登记表必须是弱引用：每个文档都有自己的搜索栏 revealer。'''
        self.install(False)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        ref = weakref.ref(widget)
        del widget
        gc.collect()
        self.assertIsNone(ref())
        ap.apply_mode()  # 不应因死引用抛异常

    def test_broken_widget_does_not_abort_apply_mode(self):
        self.install(False)
        good = FakeWidget()
        ap.set_transition(good, 5, 200)

        class Broken(FakeWidget):
            def set_transition_type(self, value):
                raise RuntimeError('widget already destroyed')

        broken = Broken()
        ap.set_transition(broken, 3, 150)
        ap.apply_mode()
        self.assertEqual(good.transition_type, 5)


class TestReducedRevealerLayout(AnimationPrefsTestCase):
    '''GTK4 的 RevealerTransitionType.NONE 会让收起的 revealer 继续占高。

    实测 GTK 4.22：SLIDE_DOWN 收起时申请高度 0px，NONE 收起时仍按子控件
    全高申请 34px。纯搜索模式下隐藏的替换行因此留下一条空白，而 Stack 没有
    这个问题。减弱动画必须按控件类型分别落地。
    '''

    def test_reduced_revealer_keeps_slide_type_with_zero_duration(self):
        self.install(True)
        revealer = FakeRevealer()
        ap.set_transition(revealer, 5, 200)
        self.assertEqual((revealer.transition_type, revealer.transition_duration), (5, 0))

    def test_reduced_stack_still_uses_none(self):
        self.install(True)
        stack = FakeWidget()
        ap.set_transition(stack, 5, 200)
        self.assertEqual((stack.transition_type, stack.transition_duration), (ap._NONE, 0))

    def test_revealer_created_while_reduced_keeps_slide_type(self):
        settings = self.install(False)
        settings.toggle_reduce(True)
        revealer = FakeRevealer()
        ap.set_transition(revealer, 5, 200)
        self.assertEqual((revealer.transition_type, revealer.transition_duration), (5, 0))
        settings.toggle_reduce(False)
        self.assertEqual((revealer.transition_type, revealer.transition_duration), (5, 200))

    def test_revealer_is_detected_without_gi(self):
        '''gi 缺失（headless 单测）时仍按 duck typing 识别 Revealer。'''
        self.install(True)
        with mock.patch.object(ap, 'Gtk', None):
            revealer = FakeRevealer()
            ap.set_transition(revealer, 5, 200)
            self.assertEqual(revealer.transition_type, 5)


class TestViewStackTransitions(AnimationPrefsTestCase):
    '''Adw.ViewStack 只有 enable-transitions 与时长，没有 transition-type。'''

    def test_enables_crossfade_when_not_reduced(self):
        self.install(False)
        stack = FakeViewStack()
        ap.set_transition(stack, 5, 200)
        self.assertTrue(stack.enable_transitions)
        self.assertEqual(stack.transition_duration, 200)

    def test_reduced_disables_transitions_and_zeroes_duration(self):
        settings = self.install(False)
        stack = FakeViewStack()
        ap.set_transition(stack, 5, 200)
        settings.toggle_reduce(True)
        self.assertFalse(stack.enable_transitions)
        self.assertEqual(stack.transition_duration, 0)
        settings.toggle_reduce(False)
        self.assertTrue(stack.enable_transitions)
        self.assertEqual(stack.transition_duration, 200)


class TestLazyBootstrap(AnimationPrefsTestCase):
    '''惰性自举必须显式注入 Settings：ServiceLocator 兜底会去读开发者机器上
    真实的 ~/.config/neosetzer/settings.json，测试结果会随本机偏好漂移。'''

    def test_without_settings_animations_stay_enabled(self):
        '''取不到 Settings（极早期/headless）时保持既有动画行为，不得抛异常。'''
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings', return_value=None):
            self.assertFalse(ap.is_reduced())
            widget = FakeWidget()
            ap.set_transition(widget, 5, 200)
            self.assertEqual(widget.transition_type, 5)

    def test_bootstraps_from_the_service_locator_when_never_installed(self):
        '''入口脚本陈旧、setzer.in 的 install() 没跑时，偏好仍要生效。'''
        settings = FakeSettings(True)
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                               return_value=settings):
            self.assertTrue(ap.is_reduced())
            widget = FakeWidget()
            ap.set_transition(widget, 5, 200)
            self.assertEqual(
                (widget.transition_type, widget.transition_duration), (ap._NONE, 0))
            # 自举同时接上了观察者，之后切换偏好仍能被感知。
            settings.toggle_reduce(False)
            self.assertEqual(widget.transition_type, 5)

    def test_unreadable_settings_do_not_wedge_the_helper(self):
        '''读偏好失败时不能留下「_settings 已置但没接观察者」的半初始化状态。'''
        class Broken(FakeSettings):
            def get_value(self, section, item):
                raise KeyError(item)

        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                               return_value=Broken(True)):
            self.assertFalse(ap.is_reduced())
        good = FakeSettings(True)
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings', return_value=good):
            self.assertTrue(ap.is_reduced())


class TestNoTransitionBracket(AnimationPrefsTestCase):
    '''Adw.*SplitView 没有 transition 属性，只能临时翻转 gtk-enable-animations。'''

    def install_gtk(self, enable_animations=True):
        gtk_settings = FakeGtkSettings(enable_animations)
        original = ap.Gtk
        ap.Gtk = SimpleNamespace(Settings=SimpleNamespace(
            get_default=lambda: gtk_settings))
        self.addCleanup(setattr, ap, 'Gtk', original)
        return gtk_settings

    def test_not_reduced_never_touches_global_setting(self):
        '''这是保留窗口/对话框动画的关键：未开启偏好时绝不碰全局开关。'''
        self.install(False)
        gtk_settings = self.install_gtk()
        with ap.no_transition():
            pass
        self.assertEqual(gtk_settings.history, [])

    def test_reduced_disables_inside_and_restores_after(self):
        self.install(True)
        gtk_settings = self.install_gtk()
        with ap.no_transition():
            self.assertFalse(gtk_settings.props['gtk-enable-animations'])
        self.assertTrue(gtk_settings.props['gtk-enable-animations'])
        self.assertEqual(gtk_settings.history, [False, True])

    def test_reduced_restores_even_when_body_raises(self):
        self.install(True)
        gtk_settings = self.install_gtk()
        with self.assertRaises(RuntimeError):
            with ap.no_transition():
                raise RuntimeError('split view blew up')
        self.assertTrue(gtk_settings.props['gtk-enable-animations'])

    def test_already_disabled_globally_is_left_alone(self):
        '''系统层面已关动画时不要多此一举，更不能在退出时把它打开。'''
        self.install(True)
        gtk_settings = self.install_gtk(enable_animations=False)
        with ap.no_transition():
            pass
        self.assertEqual(gtk_settings.history, [])
        self.assertFalse(gtk_settings.props['gtk-enable-animations'])

    def test_missing_gtk_settings_is_tolerated(self):
        self.install(True)
        original = ap.Gtk
        ap.Gtk = SimpleNamespace(Settings=SimpleNamespace(get_default=lambda: None))
        self.addCleanup(setattr, ap, 'Gtk', original)
        with ap.no_transition():
            pass

    def test_set_show_sidebar_forwards_and_brackets(self):
        self.install(True)
        gtk_settings = self.install_gtk()
        calls = []
        split_view = SimpleNamespace(
            set_show_sidebar=lambda show: calls.append(
                (show, gtk_settings.props['gtk-enable-animations'])))
        ap.set_show_sidebar(split_view, True)
        self.assertEqual(calls, [(True, False)])
        self.assertTrue(gtk_settings.props['gtk-enable-animations'])

    def test_set_show_sidebar_passes_value_through_when_not_reduced(self):
        self.install(False)
        gtk_settings = self.install_gtk()
        calls = []
        split_view = SimpleNamespace(
            set_show_sidebar=lambda show: calls.append(
                (show, gtk_settings.props['gtk-enable-animations'])))
        ap.set_show_sidebar(split_view, False)
        self.assertEqual(calls, [(False, True)])

    def test_immediate_hide_always_disables_animation_then_restores(self):
        '''折叠时补 Adw 的瞬时隐藏：即使没开减弱动画也要瞬时到位。'''
        self.install(False)
        gtk_settings = self.install_gtk()
        calls = []
        split_view = SimpleNamespace(
            set_show_sidebar=lambda show: calls.append(
                (show, gtk_settings.props['gtk-enable-animations'])))
        ap.set_show_sidebar_immediately(split_view, False)
        self.assertEqual(calls, [(False, False)])
        self.assertTrue(gtk_settings.props['gtk-enable-animations'])

    def test_show_sidebar_marks_programmatic_calls(self):
        '''程序化显隐期间打标，调用结束恢复调用前的值。'''
        self.install(False)
        self.install_gtk()
        seen = []
        split_view = SimpleNamespace()
        split_view.set_show_sidebar = lambda show: seen.append(
            getattr(split_view, '_setzer_syncing_visibility', False))
        split_view._setzer_syncing_visibility = True
        ap.set_show_sidebar(split_view, True)
        ap.set_show_sidebar_immediately(split_view, False)
        self.assertEqual(seen, [True, True])
        self.assertTrue(split_view._setzer_syncing_visibility)


RAW_TRANSITION_CALL = re.compile(r'\.set_transition_(?:type|duration)\(')


class TestNoRawTransitionCalls(AnimationPrefsTestCase):
    '''所有过渡都必须经 animation_prefs.set_transition 登记，否则该控件永远
    不受「减弱动画」影响。'''

    def test_only_the_helper_calls_gtk_directly(self):
        offenders = []
        for path in sorted((ROOT / 'setzer').rglob('*.py')):
            if path.name == 'animation_prefs.py':
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding='utf-8').splitlines(), start=1):
                if line.lstrip().startswith('#'):
                    continue
                if RAW_TRANSITION_CALL.search(line):
                    offenders.append('{}:{}'.format(path.relative_to(ROOT), lineno))
        self.assertEqual(offenders, [])


class TestPreferenceIsDeclared(unittest.TestCase):

    def test_reduce_animations_has_a_default(self):
        source = (ROOT / 'setzer/settings/settings.py').read_text(encoding='utf-8')
        self.assertIn("['reduce_animations'] = False", source)

    def test_preferences_page_exposes_the_switch(self):
        source = (ROOT / 'setzer/dialogs/preferences/pages/page_appearance.py'
                  ).read_text(encoding='utf-8')
        self.assertIn('option_reduce_animations', source)
        self.assertIn("'reduce_animations'", source)

    def test_entry_script_installs_the_helper(self):
        source = (ROOT / 'setzer.in').read_text(encoding='utf-8')
        self.assertIn('animation_prefs.install(self.settings)', source)


class TestSidebarVisibilityUsesHelper(unittest.TestCase):
    '''workspace_presenter 的运行时显隐必须走 animation_prefs.set_show_sidebar。'''

    def _method_source(self, name):
        source = (ROOT / 'setzer/workspace/workspace_presenter.py'
                  ).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'WorkspacePresenter')
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef) and node.name == name)
        return ast.get_source_segment(source, method)

    def test_update_sidebar_visibility(self):
        body = self._method_source('update_sidebar_visibility')
        self.assertIn('animation_prefs.set_show_sidebar', body)
        self.assertNotIn('sidebar_split.set_show_sidebar', body)

    def test_update_preview_visibility(self):
        body = self._method_source('update_preview_visibility')
        self.assertIn('animation_prefs.set_show_sidebar', body)
        self.assertNotIn('preview_split.set_show_sidebar', body)


class TestSystemReducedMotion(AnimationPrefsTestCase):
    '''系统无障碍「减少动画」= gtk-enable-animations False，与本偏好取或。'''

    def install_with_gtk(self, reduce_animations=False, enable_animations=True):
        gtk_settings = FakeGtkSettings(enable_animations)
        original = ap.Gtk
        ap.Gtk = SimpleNamespace(Settings=SimpleNamespace(
            get_default=lambda: gtk_settings))
        self.addCleanup(setattr, ap, 'Gtk', original)
        ap.install(FakeSettings(reduce_animations))
        return gtk_settings

    def test_system_disabled_implies_reduced(self):
        self.install_with_gtk(False, False)
        self.assertTrue(ap.is_reduced())
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        self.assertEqual(
            (widget.transition_type, widget.transition_duration), (ap._NONE, 0))

    def test_system_reenabled_restores_widgets(self):
        gtk_settings = self.install_with_gtk(False, False)
        widget = FakeWidget()
        ap.set_transition(widget, 5, 200)
        gtk_settings.set_property('gtk-enable-animations', True)
        self.assertFalse(ap.is_reduced())
        self.assertEqual(
            (widget.transition_type, widget.transition_duration), (5, 200))

    def test_app_preference_or_system(self):
        gtk_settings = self.install_with_gtk(True, True)
        self.assertTrue(ap.is_reduced())
        gtk_settings.set_property('gtk-enable-animations', False)
        self.assertTrue(ap.is_reduced())

    def test_temporary_toggle_does_not_pollute_system_state(self):
        '''no_transition 自己翻转开关时不能把它记成「系统要求减弱」。'''
        self.install_with_gtk(True, True)
        with ap.no_transition():
            pass
        self.assertTrue(ap.is_reduced())
        self.assertFalse(ap._system_reduced)


class TestDialogAnimationWindow(AnimationPrefsTestCase):
    '''对话框滑入动画窗口：期间把可见页回填推迟到动画结束后。'''

    def test_window_expires_and_reset_clears(self):
        ap.note_dialog_animation(40)
        self.assertTrue(ap.is_dialog_animating())
        self.assertGreater(ap.dialog_animation_remaining_ms(), 0)
        time.sleep(0.06)
        self.assertFalse(ap.is_dialog_animating())
        self.assertEqual(ap.dialog_animation_remaining_ms(), 0)
        ap.note_dialog_animation(1000)
        ap.reset()
        self.assertFalse(ap.is_dialog_animating())

    def test_not_deferred_outside_window(self):
        '''动画窗口外返回 False，由调用方立即继续执行自身逻辑。'''
        calls = []
        self.assertFalse(ap.run_after_dialog_animation(calls.append, 'now'))
        self.assertEqual(calls, [])

    def test_defers_callback_inside_window(self):
        scheduled = []
        glib = SimpleNamespace(
            timeout_add=lambda delay, callback, *args: scheduled.append(
                (delay, callback, args)) or 17)
        with mock.patch.object(ap, 'GLib', glib):
            ap.note_dialog_animation(1000)
            calls = []
            self.assertTrue(ap.run_after_dialog_animation(calls.append, 'later'))
            self.assertEqual(calls, [])
            self.assertEqual(len(scheduled), 1)
            delay, callback, args = scheduled[0]
            self.assertGreaterEqual(delay, 20)
            self.assertFalse(callback(*args))
            self.assertEqual(calls, ['later'])

    def test_animations_enabled_ignores_app_preference(self):
        '''应用自己的 reduce_animations 不关对话框动画，只看系统开关。'''
        self.install(True)
        ap._system_reduced = False
        self.assertTrue(ap.animations_enabled())
        ap._system_reduced = True
        self.assertFalse(ap.animations_enabled())


class TestPreferencesDialogAnimation(unittest.TestCase):
    '''偏好对话框打开时记录动画窗口，并在动画后空闲期预构建 Editor 页。'''

    def test_open_notes_window_and_prewarms_editor(self):
        source = (ROOT / 'setzer/dialogs/preferences/preferences.py'
                  ).read_text(encoding='utf-8')
        self.assertIn('animation_prefs.note_dialog_animation()', source)
        self.assertIn('_schedule_editor_prewarm', source)
        editor = (ROOT / 'setzer/dialogs/preferences/pages/page_editor.py'
                  ).read_text(encoding='utf-8')
        self.assertIn('def prewarm_content', editor)


class FakeFadeAnimation:
    '''Adw.TimedAnimation 替身：记录参数，可手动推进/发 done。'''

    def __init__(self, widget, start, target, duration, callback_target):
        self.widget = widget
        self.start = start
        self.target = target
        self.duration = duration
        self.callback_target = callback_target
        self.easing = None
        self.played = False
        self.paused = False
        self.done_handlers = []

    def set_easing(self, easing):
        self.easing = easing

    def connect(self, signal, handler, *args):
        assert signal == 'done'
        self.done_handlers.append((handler, args))

    def play(self):
        self.played = True

    def pause(self):
        self.paused = True

    def emit_done(self):
        for handler, args in self.done_handlers:
            handler(self, *args)


class FakeAdw:
    class Easing:
        EASE_OUT_QUAD = 'ease-out-quad'
        EASE_OUT_CUBIC = 'ease-out-cubic'

    class TimedAnimation:
        @staticmethod
        def new(widget, start, target, duration, callback_target):
            return FakeFadeAnimation(
                widget, start, target, duration, callback_target)

    class CallbackAnimationTarget:
        @staticmethod
        def new(callback):
            return callback


class FakeGLib:
    def __init__(self):
        self.timeouts = {}
        self.removed = []
        self._next_id = 1

    def timeout_add(self, interval, callback, *args):
        source_id = self._next_id
        self._next_id += 1
        self.timeouts[source_id] = (interval, callback, args)
        return source_id

    def source_remove(self, source_id):
        self.removed.append(source_id)
        self.timeouts.pop(source_id, None)

    def fire(self, source_id):
        interval, callback, args = self.timeouts.pop(source_id)
        return callback(*args)


class FakeFadeWidget:
    '''带 opacity / mapped / map 信号的控件替身。'''

    def __init__(self, opacity=1.0, mapped=True):
        self.opacity = opacity
        self.mapped = mapped
        self.map_handlers = {}
        self._next_handler = 1
        self.opacity_calls = []

    def get_opacity(self):
        return self.opacity

    def set_opacity(self, value):
        self.opacity = value
        self.opacity_calls.append(value)

    def get_mapped(self):
        return self.mapped

    def connect(self, signal, callback):
        assert signal == 'map'
        handler_id = self._next_handler
        self._next_handler += 1
        self.map_handlers[handler_id] = callback
        return handler_id

    def disconnect(self, handler_id):
        self.map_handlers.pop(handler_id, None)

    def emit_map(self):
        self.mapped = True
        for callback in list(self.map_handlers.values()):
            callback(self)


class TestFadeWidget(AnimationPrefsTestCase):

    def setUp(self):
        super().setUp()
        original_gtk = ap.Gtk
        ap.Gtk = SimpleNamespace(Settings=SimpleNamespace(
            get_default=lambda: FakeGtkSettings(True)))
        self.addCleanup(setattr, ap, 'Gtk', original_gtk)
        original_adw = ap.Adw
        ap.Adw = FakeAdw
        self.addCleanup(setattr, ap, 'Adw', original_adw)
        self.glib = FakeGLib()
        original_glib = ap.GLib
        ap.GLib = self.glib
        self.addCleanup(setattr, ap, 'GLib', original_glib)

    def test_reduced_lands_on_target_and_calls_done(self):
        self.install(True)
        widget = FakeFadeWidget(opacity=1.0)
        calls = []

        ap.fade_widget(widget, 0.0, on_done=lambda: calls.append(1))

        self.assertEqual(widget.opacity, 0.0)
        self.assertEqual(calls, [1])
        self.assertIsNone(getattr(widget, '_setzer_fade_animation', None))

    def test_normal_mode_starts_animation_and_finishes(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=0.0, mapped=True)
        calls = []

        ap.fade_widget(widget, 1.0, on_done=lambda: calls.append(1))
        animation = widget._setzer_fade_animation
        self.assertTrue(animation.played)
        self.assertEqual(
            (animation.start, animation.target, animation.duration),
            (0.0, 1.0, 200))
        self.assertEqual(animation.easing, FakeAdw.Easing.EASE_OUT_QUAD)

        animation.callback_target(0.6)
        self.assertEqual(widget.opacity, 0.6)
        animation.emit_done()
        self.assertEqual(widget.opacity, 1.0)
        self.assertEqual(calls, [1])
        self.assertTrue(animation.paused)
        self.assertIsNone(widget._setzer_fade_animation)

    def test_explicit_easing_is_passed_to_animation(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=1.0, mapped=True)

        ap.fade_widget(widget, 0.0, duration=220,
                       easing=FakeAdw.Easing.EASE_OUT_CUBIC)
        animation = widget._setzer_fade_animation
        self.assertEqual(animation.duration, 220)
        self.assertEqual(animation.easing, FakeAdw.Easing.EASE_OUT_CUBIC)

    def test_unmapped_retains_explicit_easing_until_map(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=1.0, mapped=False)

        ap.fade_widget(widget, 0.0, easing=FakeAdw.Easing.EASE_OUT_CUBIC)
        widget.emit_map()
        animation = widget._setzer_fade_animation
        self.assertEqual(animation.easing, FakeAdw.Easing.EASE_OUT_CUBIC)

    def test_stale_done_from_superseded_animation_is_ignored(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=0.2, mapped=True)

        ap.fade_widget(widget, 1.0)
        old = widget._setzer_fade_animation
        ap.fade_widget(widget, 0.0)
        new = widget._setzer_fade_animation
        self.assertIsNot(old, new)

        old.emit_done()
        # 旧动画的 done 不得把旧 target(1.0) 落到控件上。
        self.assertEqual(widget.opacity, 0.2)
        self.assertIs(widget._setzer_fade_animation, new)

    def test_unmapped_waits_for_map(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=1.0, mapped=False)

        ap.fade_widget(widget, 0.0)
        self.assertIsNone(widget._setzer_fade_animation)
        self.assertEqual(len(widget.map_handlers), 1)

        widget.emit_map()
        animation = widget._setzer_fade_animation
        self.assertTrue(animation.played)
        self.assertEqual((animation.start, animation.target), (1.0, 0.0))
        self.assertEqual(widget.map_handlers, {})

    def test_cancel_pauses_and_removes_watchdog_without_callback(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=0.0, mapped=True)
        calls = []

        ap.fade_widget(widget, 1.0, on_done=lambda: calls.append(1))
        animation = widget._setzer_fade_animation
        watchdog = widget._setzer_fade_watchdog_id

        ap.cancel_fade(widget)

        self.assertTrue(animation.paused)
        self.assertIn(watchdog, self.glib.removed)
        self.assertEqual(calls, [])
        self.assertIsNone(widget._setzer_fade_animation)
        self.assertIsNone(widget._setzer_fade_done)

    def test_watchdog_forces_finish_when_animation_stalls(self):
        self.install(False)
        widget = FakeFadeWidget(opacity=1.0, mapped=True)
        calls = []

        ap.fade_widget(widget, 0.0, on_done=lambda: calls.append(1))
        watchdog = widget._setzer_fade_watchdog_id
        self.assertIn(watchdog, self.glib.timeouts)

        self.assertFalse(self.glib.fire(watchdog))

        self.assertEqual(widget.opacity, 0.0)
        self.assertEqual(calls, [1])
        self.assertIsNone(widget._setzer_fade_animation)


if __name__ == '__main__':
    unittest.main()
