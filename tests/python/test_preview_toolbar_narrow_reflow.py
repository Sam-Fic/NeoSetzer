#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''预览页头窄宽连续收敛的真实 GTK 回归测试。

历史缺陷：480px 最小窗口下，预览抽屉页头仍按整排按钮的自然宽度排列，
右侧 Gtk.WindowControls 的关闭按钮被裁出屏幕；AdwToastOverlay 同时报告
请求 498px、可用 470px。这里直接经 layout manager 的真实分配验证：

- 横向测量不把整排按钮反向写回侧栏/窗口；
- 窄于完整工具栏时收起低频操作，窗口按钮与模式切换始终完整；
- 放宽后恢复，且 presenter 的模式可见性不会被收敛状态覆盖；
- More 菜单动作仍驱动原按钮，Diff 导航有等价入口；
- 折叠抽屉时主窗口清除面板硬最小宽，inline 时使用核心宽度。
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
    from setzer.workspace.preview_panel.preview_panel_viewgtk import (
        PreviewPanelView)
    from setzer.widgets.panel_back_button import create_panel_back_button

WORKSPACE_VIEW = REPO / 'setzer/workspace/workspace_viewgtk.py'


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
class PreviewToolbarNarrowReflowTest(unittest.TestCase):

    def setUp(self):
        # 这些用例按 100% 逻辑像素写死宽度阈值（480/420/900）；真实高 DPI
        # 桌面上 UIZoomManager 会自动放大 Python 侧 margin/spacing，先把有效
        # 倍率固定为 1，避免测试随运行机器缩放比例漂移。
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
        self.panel = PreviewPanelView()
        self.panel.paging_of_label.set_text('of 120')
        self.panel.page_spin.set_visible(True)
        self.panel.set_item_visible(self.panel.paging_of_label, True)
        self.back = create_panel_back_button()
        self.back.set_visible(True)
        self.panel.toolbar.prepend(self.back)
        self.controls = Gtk.WindowControls(side=Gtk.PackType.END)
        self.controls.set_visible(True)
        self.panel.toolbar.append(self.controls)
        self.holder.put(self.panel, 0, 0)
        self.window.set_child(self.holder)
        self.window.present()
        pump(120)
        self.addCleanup(self.window.destroy)

    def _set_width(self, width):
        self.panel.set_size_request(width, -1)
        self.assertTrue(
            pump_until(lambda: self.panel.toolbar.get_width() == width),
            '工具栏未分配到请求宽度：%s / %s'
            % (width, self.panel.toolbar.get_width()))
        pump(60)

    def _allocation_right(self, widget):
        allocation = widget.get_allocation()
        return allocation.x + allocation.width

    def test_narrow_width_keeps_window_controls_inside_toolbar(self):
        self._set_width(480)
        content_width = self.panel.toolbar.get_width()
        self.assertLess(self.controls.get_allocation().width, 200)
        self.assertLessEqual(self._allocation_right(self.controls),
                             content_width)
        self.assertTrue(self.controls.get_visible())
        self.assertTrue(self.panel.mode_switch_overlay.get_visible())
        self.assertTrue(self.panel.page_spin.get_visible())
        self.assertTrue(self.panel.more_button.get_visible())
        self.assertFalse(self.panel.detach_button.get_visible())
        self.assertFalse(self.panel.magnifier_toggle.get_visible())

    def test_wide_width_restores_overflow_items(self):
        self._set_width(420)
        self.assertTrue(self.panel.more_button.get_visible())
        self._set_width(900)
        self.assertFalse(self.panel.more_button.get_visible())
        self.assertTrue(self.panel.detach_button.get_visible())
        self.assertTrue(self.panel.magnifier_toggle.get_visible())
        self.assertTrue(self.panel.presentation_button.get_visible())

    def test_presenter_hidden_item_stays_hidden_after_reflow(self):
        self._set_width(430)
        self.panel.set_item_visible(self.panel.magnifier_toggle, False)
        self.assertFalse(self.panel.magnifier_toggle.get_visible())
        self._set_width(900)
        self.assertFalse(self.panel.magnifier_toggle.get_visible())
        self.panel.set_item_visible(self.panel.magnifier_toggle, True)
        self.assertTrue(self.panel.magnifier_toggle.get_visible())

    def test_overflow_action_drives_original_button(self):
        self._set_width(420)
        button = self.panel.detach_button
        clicks = []
        button.connect('clicked', lambda source: clicks.append(source))
        self.assertFalse(button.get_visible())
        action = self.panel._menu_actions.get('detach')
        self.assertIsNotNone(action)
        action.activate(None)
        self.assertEqual(clicks, [button])

    def test_diff_navigation_gets_overflow_submenu(self):
        self.panel.set_item_visible(self.panel.detach_button, False)
        self.panel.set_item_visible(self.panel.magnifier_toggle, False)
        self.panel.set_item_visible(self.panel.area_select_toggle, False)
        self.panel.diff_nav_label.set_text('2/9')
        self.panel.set_diff_nav_state(1, 9)
        self.panel.set_diff_nav_visible(True)
        self._set_width(430)
        pump(80)
        model = self.panel.more_button.get_menu_model()
        self.assertIsNotNone(model)
        found = False
        label_type = GLib.VariantType.new('s')
        for index in range(model.get_n_items()):
            label = model.get_item_attribute_value(index, 'label', label_type)
            if label is not None and label.get_string() == \
                    'Review Changes Since the Baseline':
                found = True
        self.assertTrue(found, 'More 菜单缺少 Diff 导航子菜单')
        action = self.panel._menu_actions.get('diff-next')
        self.assertIsNotNone(action)
        self.assertTrue(action.get_enabled())

    def test_horizontal_measure_does_not_request_full_toolbar(self):
        minimum, natural = self.panel.toolbar.measure(
            Gtk.Orientation.HORIZONTAL, -1)[:2]
        self.assertEqual((minimum, natural), (0, 0))
        self.assertLess(self.panel.core_minimum_width(), 400)


class WorkspaceWidthWiringTest(unittest.TestCase):

    def test_collapsed_drawer_clears_panel_size_request(self):
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        start = source.index('def _refresh_adaptive_widths')
        end = source.index('def _update_left_collapse', start)
        block = source[start:end]
        self.assertIn('self.preview_split.get_collapsed()', block)
        self.assertIn('self.preview_panel.set_size_request(-1, -1)', block)
        self.assertIn('self.preview_panel.core_minimum_width()', block)

    def test_threshold_includes_hidden_window_controls(self):
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        start = source.index('def _measure_panel_threshold_width')
        end = source.index('def _measure_toolbar_width', start)
        block = source[start:end]
        self.assertIn('self.preview_window_controls', block)
        self.assertIn('_measure_hidden_control_width', block)


if __name__ == '__main__':
    unittest.main()
