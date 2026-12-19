#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''查找栏窄宽连续收敛的真实 GTK 回归测试。

历史缺陷：420px 左右的栏宽下，查找行仍按整排常驻控件排列，搜索框被
右侧 Aa/.*/a/more/up/down/close 一路挤到约 76px，文字滚动到末尾后与
放大镜/清空按钮叠在一起。修复后查找行按实际分配宽度连续收敛：

- 先收低频匹配开关（整词 -> 正则 -> 大小写），再成组收上下导航；
- 输入框始终保持舒适宽度，不再被压到图标下面；
- 放宽后按相反顺序恢复，收窄过程中折叠集合单调不回退；
- 收进菜单的开关/导航仍通过菜单 action 驱动原控件，状态与灵敏度双向同步；
- 长计数/报错文本不撑大查找行最小宽度。
'''

import builtins
import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
builtins._ = getattr(builtins, '_', lambda message: message)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.document.search.search_viewgtk import SearchBar


def pump(ms=80):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def pump_until(predicate, limit=1000):
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        if predicate():
            return True
        time.sleep(0.002)
    return False


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SearchBarNarrowReflowTest(unittest.TestCase):

    def setUp(self):
        from setzer.app.ui_zoom import UIZoomManager
        self._saved_zoom_state = (
            UIZoomManager.zoom_level, UIZoomManager.system_scale,
            UIZoomManager._explicit_init, UIZoomManager._dpi_ready,
            UIZoomManager._level_restored)
        UIZoomManager.zoom_level = 1.0
        UIZoomManager.system_scale = 1.0
        UIZoomManager._explicit_init = True
        UIZoomManager._dpi_ready = True
        UIZoomManager._level_restored = True

        def restore_zoom_state():
            UIZoomManager.zoom_level = self._saved_zoom_state[0]
            UIZoomManager.system_scale = self._saved_zoom_state[1]
            UIZoomManager._explicit_init = self._saved_zoom_state[2]
            UIZoomManager._dpi_ready = self._saved_zoom_state[3]
            UIZoomManager._level_restored = self._saved_zoom_state[4]

        self.addCleanup(restore_zoom_state)
        self.window = Gtk.Window()
        self.holder = Gtk.Fixed()
        self.bar = SearchBar()
        self.bar.set_search_mode(True)
        self.bar.entry.set_text('2Qfage')
        self.bar.match_counter.set_text('1 of 3')
        self.holder.put(self.bar, 0, 0)
        self.window.set_child(self.holder)
        self.window.present()
        pump(120)
        self.addCleanup(self.window.destroy)

    def _set_width(self, width):
        self.bar.set_size_request(width, -1)
        self.assertTrue(
            pump_until(lambda: self.bar.get_width() == width),
            '查找栏未分配到请求宽度：%s / %s'
            % (width, self.bar.get_width()))
        pump(60)

    def _assert_entry_usable(self):
        self.assertGreaterEqual(
            self.bar.entry_overlay.get_width(),
            self.bar._entry_comfort_width)
        self.assertGreaterEqual(
            self.bar.entry.get_width(),
            self.bar._entry_comfort_width - 20)

    def test_narrow_width_keeps_entry_wide_enough(self):
        self._set_width(420)
        self._assert_entry_usable()
        self.assertTrue(self.bar.case_toggle.get_visible())
        self.assertFalse(self.bar.regex_toggle.get_visible())
        self.assertFalse(self.bar.word_toggle.get_visible())
        self.assertTrue(self.bar.prev_button.get_visible())
        self.assertTrue(self.bar.next_button.get_visible())
        self.assertTrue(self.bar.more_button.get_visible())

    def test_narrowest_inline_keeps_entry_usable(self):
        self._set_width(360)
        self._assert_entry_usable()
        for toggle in (self.bar.case_toggle, self.bar.regex_toggle,
                       self.bar.word_toggle):
            self.assertFalse(toggle.get_visible())
        self.assertFalse(self.bar.prev_button.get_visible())
        self.assertFalse(self.bar.next_button.get_visible())
        self.assertTrue(self.bar.close_button.get_visible())

    def test_wide_width_restores_all_controls(self):
        self._set_width(360)
        self._assert_entry_usable()
        self._set_width(900)
        self.assertEqual(self.bar._collapsed, set())
        for widget in (self.bar.case_toggle, self.bar.regex_toggle,
                       self.bar.word_toggle, self.bar.prev_button,
                       self.bar.next_button, self.bar.more_button):
            self.assertTrue(widget.get_visible())
        self.assertGreaterEqual(self.bar.entry_overlay.get_width(), 400)

    def test_shrinking_collapses_in_priority_order_monotonically(self):
        previous = set()
        for width in (900, 480, 420, 400, 360):
            self._set_width(width)
            current = set(self.bar._collapsed)
            self.assertTrue(previous <= current,
                            '%s: 折叠集合回退 %s -> %s'
                            % (width, previous, current))
            previous = current
        self.assertEqual(self.bar._collapsed, {
            'case_toggle', 'regex_toggle', 'word_toggle',
            'prev_button', 'next_button'})

    def test_width_floor_still_keeps_entry_comfortable(self):
        self.bar.set_size_request(200, -1)
        self.assertTrue(pump_until(lambda: self.bar.get_width() >= 200))
        pump(80)
        self.assertEqual(self.bar._collapsed, {
            'case_toggle', 'regex_toggle', 'word_toggle',
            'prev_button', 'next_button'})
        self._assert_entry_usable()
        minimum = self.bar.find_row.measure(
            Gtk.Orientation.HORIZONTAL, -1).minimum
        self.assertGreaterEqual(minimum, self.bar._entry_comfort_width)

    def test_long_counter_text_does_not_grow_find_row_minimum(self):
        before = self.bar.find_row.measure(
            Gtk.Orientation.HORIZONTAL, -1).minimum
        self.bar.match_counter.set_text('long error message ' * 20)
        pump(40)
        after = self.bar.find_row.measure(
            Gtk.Orientation.HORIZONTAL, -1).minimum
        self.assertEqual(before, after)

    def test_menu_match_actions_mirror_and_drive_toggles(self):
        for action, toggle in (
                (self.bar.case_action, self.bar.case_toggle),
                (self.bar.regex_action, self.bar.regex_toggle),
                (self.bar.word_action, self.bar.word_toggle)):
            self.assertFalse(action.get_state().get_boolean())
            action.activate(None)
            self.assertTrue(toggle.get_active())
            self.assertTrue(action.get_state().get_boolean())
            # 程序化拨动原 toggle（如 search.py 回灌偏好）也要同步勾选。
            toggle.set_active(True)
            self.assertTrue(action.get_state().get_boolean())
            toggle.set_active(False)
            self.assertFalse(action.get_state().get_boolean())

    def test_menu_navigation_actions_drive_buttons_and_follow_sensitivity(self):
        clicks = []
        self.bar.prev_button.connect(
            'clicked', lambda button: clicks.append('prev'))
        self.bar.next_button.connect(
            'clicked', lambda button: clicks.append('next'))
        self.bar.previous_action.activate(None)
        self.bar.next_action.activate(None)
        self.assertEqual(clicks, ['prev', 'next'])

        self.bar.next_button.set_sensitive(False)
        self.assertFalse(self.bar.next_action.get_enabled())
        self.bar.next_button.set_sensitive(True)
        self.assertTrue(self.bar.next_action.get_enabled())

    def test_menu_actions_state_survives_narrow_reflow(self):
        self._set_width(420)
        self.bar.regex_action.activate(None)
        self._set_width(360)
        self.assertTrue(self.bar.regex_toggle.get_active())
        self.assertTrue(self.bar.regex_action.get_state().get_boolean())
        self._set_width(900)
        self.assertTrue(self.bar.regex_toggle.get_visible())


if __name__ == '__main__':
    unittest.main()
