#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.win_frame
#
# 锁住 Windows 原生窗口外观适配的纯逻辑与状态机：
# - 仅 win32 且未设 NEOSETZER_NO_NATIVE_FRAME 时启用；
# - 普通窗口 1px 外扩 + 圆角，最大化去圆角，全屏不外扩不圆角，深色位透传；
# - DWM 三个属性全部下发，任一失败要如实返回 False；
# - 窗口状态未变时不重复调 DWM；状态变化（最大化/全屏/深色）会重新下发；
# - 窗口销毁后从全局状态集合移除。

import unittest
from unittest import mock

from setzer.helpers import win_frame


class FakeApi(object):

    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []
        self.valid = set()

    def is_window(self, hwnd):
        return hwnd in self.valid

    def dwm_extend_frame(self, hwnd, margin):
        self.calls.append(('extend', hwnd, margin))
        return self.ok

    def dwm_set_window_attribute(self, hwnd, attribute, value):
        self.calls.append(('attr', hwnd, attribute, value))
        return self.ok


class FakeSurface(object):

    def __init__(self, handle):
        self.handle = handle

    def get_handle(self):
        return self.handle


class FakeWindow(object):

    def __init__(self):
        self.surface = None
        self.fullscreen = False
        self.maximized = False
        self.handlers = {}
        self.disconnected = []

    def connect(self, name, handler):
        handler_id = len(self.handlers) + 1
        self.handlers[name] = handler
        return handler_id

    def disconnect(self, handler_id):
        self.disconnected.append(handler_id)

    def get_surface(self):
        return self.surface

    def is_fullscreen(self):
        return self.fullscreen

    def is_maximized(self):
        return self.maximized


class TestEnabled(unittest.TestCase):

    def test_only_windows_enabled(self):
        self.assertTrue(win_frame.is_enabled('win32', {}))
        for platform in ('linux', 'darwin', 'freebsd'):
            self.assertFalse(win_frame.is_enabled(platform, {}))

    def test_env_kill_switch(self):
        for value in ('1', 'true', 'TRUE', 'yes', 'on', ' 1 '):
            self.assertFalse(
                win_frame.is_enabled('win32',
                                     {win_frame.DISABLE_ENV: value}), value)
        for value in ('', '0', 'false', 'no'):
            self.assertTrue(
                win_frame.is_enabled('win32',
                                     {win_frame.DISABLE_ENV: value}), value)


class TestDwmFrameState(unittest.TestCase):

    def test_normal_window_gets_shadow_margin_and_round_corners(self):
        self.assertEqual(win_frame.dwm_frame_state(False, False, False),
                         (win_frame.FRAME_MARGIN, win_frame.DWMWCP_ROUND,
                          False))
        self.assertEqual(win_frame.dwm_frame_state(False, False, True),
                         (win_frame.FRAME_MARGIN, win_frame.DWMWCP_ROUND,
                          True))

    def test_maximized_keeps_margin_but_drops_round_corners(self):
        self.assertEqual(
            win_frame.dwm_frame_state(False, True, False),
            (win_frame.FRAME_MARGIN, win_frame.DWMWCP_DONOTROUND, False))

    def test_fullscreen_has_no_margin_and_no_round_corners(self):
        for maximized in (False, True):
            for dark in (False, True):
                self.assertEqual(
                    win_frame.dwm_frame_state(True, maximized, dark),
                    (0, win_frame.DWMWCP_DONOTROUND, dark))


class TestApplyFrameAttributes(unittest.TestCase):

    def test_all_three_attributes_applied(self):
        api = FakeApi()
        ok = win_frame.apply_frame_attributes(api, 0x100, False, False, True)
        self.assertTrue(ok)
        self.assertEqual(api.calls, [
            ('extend', 0x100, 1),
            ('attr', 0x100, win_frame.DWMWA_WINDOW_CORNER_PREFERENCE, 2),
            ('attr', 0x100, win_frame.DWMWA_USE_IMMERSIVE_DARK_MODE, 1),
        ])

    def test_fullscreen_and_light(self):
        api = FakeApi()
        win_frame.apply_frame_attributes(api, 0x200, True, False, False)
        self.assertEqual(api.calls, [
            ('extend', 0x200, 0),
            ('attr', 0x200, win_frame.DWMWA_WINDOW_CORNER_PREFERENCE, 1),
            ('attr', 0x200, win_frame.DWMWA_USE_IMMERSIVE_DARK_MODE, 0),
        ])

    def test_any_failure_reported_but_other_attributes_still_tried(self):
        api = FakeApi(ok=False)
        self.assertFalse(
            win_frame.apply_frame_attributes(api, 0x300, False, False, False))
        self.assertEqual(len(api.calls), 3)

    def test_corner_preference_failure_is_not_fatal(self):
        class CornerUnsupportedApi(FakeApi):

            def dwm_set_window_attribute(self, hwnd, attribute, value):
                self.calls.append(('attr', hwnd, attribute, value))
                return attribute != win_frame.DWMWA_WINDOW_CORNER_PREFERENCE

        api = CornerUnsupportedApi()
        self.assertTrue(
            win_frame.apply_frame_attributes(api, 0x400, False, False, False))
        self.assertEqual(len(api.calls), 3)


class TestWindowFrameStateMachine(unittest.TestCase):

    def _make_state(self):
        window = FakeWindow()
        state = win_frame._WindowFrame(window)
        api = FakeApi()
        api.valid.add(0x1234)
        return window, state, api

    def test_attach_before_realize_does_not_touch_dwm(self):
        window, state, api = self._make_state()
        self.assertFalse(state.apply(api))
        self.assertEqual(api.calls, [])

    def test_apply_once_then_deduplicate(self):
        window, state, api = self._make_state()
        window.surface = FakeSurface(0x1234)
        with mock.patch.object(win_frame, '_is_dark', return_value=False):
            self.assertTrue(state.apply(api))
            self.assertEqual(len(api.calls), 3)
            self.assertTrue(state.apply(api))
            self.assertEqual(len(api.calls), 3)

    def test_state_changes_reapply(self):
        window, state, api = self._make_state()
        window.surface = FakeSurface(0x1234)
        with mock.patch.object(win_frame, '_is_dark', return_value=False):
            state.apply(api)
            api.calls.clear()

            window.maximized = True
            state.apply(api)
            self.assertIn(
                ('attr', 0x1234, win_frame.DWMWA_WINDOW_CORNER_PREFERENCE,
                 win_frame.DWMWCP_DONOTROUND), api.calls)

            api.calls.clear()
            window.maximized = False
            window.fullscreen = True
            state.apply(api)
            self.assertIn(('extend', 0x1234, 0), api.calls)
            self.assertIn(
                ('attr', 0x1234, win_frame.DWMWA_WINDOW_CORNER_PREFERENCE,
                 win_frame.DWMWCP_DONOTROUND), api.calls)

            api.calls.clear()
            window.fullscreen = False
        with mock.patch.object(win_frame, '_is_dark', return_value=True):
            state.apply(api)
            self.assertIn(
                ('attr', 0x1234, win_frame.DWMWA_USE_IMMERSIVE_DARK_MODE, 1),
                api.calls)

    def test_failed_apply_is_retried(self):
        window, state, api = self._make_state()
        window.surface = FakeSurface(0x1234)
        api.ok = False
        with mock.patch.object(win_frame, '_is_dark', return_value=False):
            self.assertFalse(state.apply(api))
            self.assertEqual(len(api.calls), 3)
            api.ok = True
            api.calls.clear()
            self.assertTrue(state.apply(api))
            self.assertEqual(len(api.calls), 3)

    def test_failed_apply_stops_retrying_after_limit(self):
        window, state, api = self._make_state()
        window.surface = FakeSurface(0x1234)
        api.ok = False
        with mock.patch.object(win_frame, '_is_dark', return_value=False):
            for _ in range(3):
                api.calls.clear()
                self.assertFalse(state.apply(api))
                self.assertEqual(len(api.calls), 3)
            api.calls.clear()
            self.assertFalse(state.apply(api))
            self.assertEqual(api.calls, [])

    def test_destroy_removes_from_global_registry(self):
        window, state, api = self._make_state()
        win_frame._states.add(state)
        window.handlers['destroy'](window)
        self.assertNotIn(state, win_frame._states)
        self.assertFalse(state.apply(api))
        self.assertEqual(api.calls, [])

    def test_attach_disabled_does_nothing(self):
        window = FakeWindow()
        with mock.patch.object(win_frame, 'is_enabled', return_value=False):
            win_frame.attach(window)
            self.assertFalse(hasattr(window, '_win_frame_state'))
            self.assertEqual(win_frame._states, set())


if __name__ == '__main__':
    unittest.main()