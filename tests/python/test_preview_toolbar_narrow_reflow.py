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
        # 页码胶囊移出工具栏后，480 宽已放得下全部工具按钮（见下一条）；
        # 更窄的 340 才触发收敛，窗口按钮必须仍完整落在工具栏内。
        self._set_width(340)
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

    def test_min_window_width_fits_toolbar_without_overflow(self):
        # 页码不再占工具栏宽度：480px 最小窗口下不需要收进 More 菜单。
        self._set_width(480)
        self.assertFalse(self.panel.more_button.get_visible())
        self.assertTrue(self.panel.detach_button.get_visible())
        self.assertTrue(self.panel.magnifier_toggle.get_visible())
        self.assertTrue(self.panel.presentation_button.get_visible())
        self.assertTrue(self.controls.get_visible())

    def test_page_indicator_is_overlay_capsule_not_toolbar_child(self):
        self.assertIs(self.panel.page_indicator.get_parent(),
                      self.panel.stack_overlay)
        self.assertIs(self.panel.page_spin.get_parent(),
                      self.panel.page_indicator)
        self.assertIs(self.panel.paging_of_label.get_parent(),
                      self.panel.page_indicator)
        self.assertNotIn(self.panel.page_indicator,
                         self.panel._toolbar_children())
        self.assertNotIn(self.panel.paging_of_label,
                         self.panel._reflow_widgets())

    def test_tool_cluster_sits_left_of_status_and_mode_switch(self):
        '''三段式行序：常驻工具在左、状态文本居中、档位切换在右。

        与左侧栏「页内控件在左、面板切换器在右」互为镜像。diff 档专属控件排在
        常驻工具之后，切档不会平移常驻按钮。'''
        children = self.panel._toolbar_children()
        index = {child: children.index(child) for child in children}
        for tool in (self.panel.magnifier_toggle, self.panel.area_select_toggle,
                     self.panel.presentation_button, self.panel.detach_button):
            self.assertLess(index[tool], index[self.panel.diff_view_switch])
            self.assertLess(index[tool], index[self.panel.stale_label])
            self.assertLess(index[tool], index[self.panel.mode_switch_overlay])
        self.assertLess(index[self.panel.diff_refresh_button],
                        index[self.panel.stale_label])
        self.assertLess(index[self.panel.stale_label],
                        index[self.panel.diff_count_label])
        self.assertLess(index[self.panel.diff_count_label],
                        index[self.panel.mode_switch_overlay])
        self.assertLess(index[self.panel.mode_switch_overlay],
                        index[self.panel.more_button])
        # 主窗口注入的返回按钮与窗口控制组仍占住行首、行尾。
        self.assertEqual(index[self.back], 0)
        self.assertEqual(index[self.controls], len(children) - 1)

    def test_capsule_visibility_follows_its_children(self):
        # 先给足够宽度，避免自然宽度很小触发窄宽让位。
        self._set_width(520)
        self.assertTrue(self.panel.page_indicator.get_visible())
        self.panel.set_item_visible(self.panel.paging_of_label, False)
        self.panel.page_spin.set_visible(False)
        self.assertTrue(pump_until(
            lambda: not self.panel.page_indicator.get_visible()))
        self.panel.page_spin.set_visible(True)
        self.assertTrue(pump_until(
            lambda: self.panel.page_indicator.get_visible()))

    def test_narrow_panel_compacts_then_suppresses_page_capsule(self):
        zoom_width, full_width, compact_width = (
            self.panel._measure_floating_widths())
        reserved = 18 + 18 + self.panel.FLOATING_CAPSULES_GAP
        inset = self.panel.FLOATING_OVERLAY_INSET
        padding = 20  # _TOOLBAR_HORIZONTAL_PADDING at 100% zoom
        full_min = zoom_width + full_width + reserved + inset - padding
        compact_min = zoom_width + compact_width + reserved + inset - padding

        self._set_width(int((compact_min + full_min) / 2))
        self.assertFalse(self.panel.paging_of_label.get_visible())
        self.assertTrue(self.panel.page_indicator.get_visible())

        self._set_width(compact_min - 15)
        self.assertFalse(self.panel.page_indicator.get_visible())

        self._set_width(full_min + 30)
        self.assertTrue(self.panel.paging_of_label.get_visible())
        self.assertTrue(self.panel.page_indicator.get_visible())

    def test_bottom_inset_moves_both_capsules_together(self):
        self.panel.set_zoom_controls_bottom_inset(40)
        self.assertEqual(self.panel.zoom_controls.get_margin_bottom(), 52)
        self.assertEqual(self.panel.page_indicator.get_margin_bottom(), 52)
        self.panel.set_zoom_controls_bottom_inset(0)
        self.assertEqual(self.panel.zoom_controls.get_margin_bottom(), 12)
        self.assertEqual(self.panel.page_indicator.get_margin_bottom(), 12)

    def test_floating_capsules_reserve_bottom_clearance_for_scroll_content(self):
        # 胶囊浮在卡片底角时，滚动内容（stack）在胶囊上方结束，PDF 正文
        # 不被页码/缩放胶囊压住。让位带 = 底距 12 + 胶囊高 46 + 间隙 6。
        expected = 12 + 46 + 6
        self._set_width(520)
        self.assertFalse(self.panel.zoom_controls.get_visible())
        self.assertTrue(self.panel.page_indicator.get_visible())
        self.assertEqual(self.panel.stack_inset.get_margin_bottom(), expected)

        # 页码胶囊隐藏且缩放胶囊未显示 → 不预留让位带，内容重新贴满卡片。
        self.panel.set_item_visible(self.panel.paging_of_label, False)
        self.panel.page_spin.set_visible(False)
        self.assertTrue(pump_until(
            lambda: not self.panel.page_indicator.get_visible()))
        self.assertEqual(self.panel.stack_inset.get_margin_bottom(), 0)

        # 仅缩放胶囊可见时同样预留，且构建日志上移量只移动胶囊本身。
        self.panel.zoom_controls.set_visible(True)
        self.assertTrue(pump_until(
            lambda: self.panel.stack_inset.get_margin_bottom() == expected))
        self.panel.set_zoom_controls_bottom_inset(40)
        self.assertEqual(self.panel.stack_inset.get_margin_bottom(), expected)

        # 全部胶囊隐藏后归零。
        self.panel.zoom_controls.set_visible(False)
        self.assertTrue(pump_until(
            lambda: self.panel.stack_inset.get_margin_bottom() == 0))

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

    def test_diff_navigation_stays_out_of_toolbar_and_overflow(self):
        self.assertIs(self.panel.diff_nav_group.get_parent(),
                      self.panel.stack_overlay)
        # 工具栏里不再有 diff 导航；它不该被折进 More 菜单。
        self.assertNotIn(self.panel.diff_nav_group,
                         self.panel._toolbar_children())
        self.assertNotIn(self.panel.diff_nav_group,
                         self.panel._reflow_widgets())
        self.panel.set_diff_nav_state(1, 9)
        self.panel.set_diff_nav_visible(True)
        self._set_width(430)
        pump(80)
        model = self.panel.more_button.get_menu_model()
        if model is None:
            return
        label_type = GLib.VariantType.new('s')
        for index in range(model.get_n_items()):
            label = model.get_item_attribute_value(index, 'label', label_type)
            if label is not None:
                self.assertNotEqual(
                    label.get_string(), 'Review Changes Since the Baseline')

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
