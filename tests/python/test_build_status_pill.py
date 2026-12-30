#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''The errors and warnings of the last build as a large floating capsule over the
bottom-left corner of the editor (same paradigm as the preview page indicator),
not an inline field in the status bar.'''

import builtins
import time
import types
import unittest

from pathlib import Path

if not hasattr(builtins, '_'):
    builtins._ = lambda s: s

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

gtk_ready = bool(Gtk.init_check()) and Gdk.Display.get_default() is not None
if gtk_ready:
    Adw.init()
    from setzer.app.ui_zoom import UIZoomManager
    from setzer.document.statusbar.statusbar import (
        StatusBar, build_status_bottom_inset)
    from setzer.document.statusbar.statusbar_viewgtk import StatusBarView

CSS = Path(__file__).resolve().parents[2] / 'data/resources/style_gtk.css'


def _pump(ms=40):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _pump_until(predicate, limit=600, interval=0.002):
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        time.sleep(interval)
        if predicate():
            return True
    return False


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class BuildStatusPillTest(unittest.TestCase):

    def setUp(self):
        self.view = StatusBarView()
        self.view.line_col_label.set_text('Ln 1, Col 1')

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(str(CSS))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(
            Gtk.StyleContext.remove_provider_for_display, display, provider)

    def _build(self, errors, warnings):
        build_system = types.SimpleNamespace(
            document_has_been_built=True,
            build_log_data={'error_count': errors, 'warning_count': warnings})
        bar = types.SimpleNamespace(
            view=self.view,
            _build_log=types.SimpleNamespace(
                document=types.SimpleNamespace(build_system=build_system)))
        StatusBar.update_build_status_field(bar)

    def _assert_pill(self, has_errors, icon_name):
        button = self.view.build_status_button
        self.assertTrue(button.get_visible())
        self.assertTrue(button.has_css_class('build-status-pill'))
        self.assertEqual(button.has_css_class('error'), has_errors)
        self.assertEqual(self.view.build_status_icon.get_icon_name(), icon_name)
        self.assertTrue(self.view.build_status_label.get_text())

    def test_yellow_for_warnings_and_red_for_errors(self):
        self._build(0, 3)
        self._assert_pill(False, 'dialog-warning-symbolic')
        self._build(2, 3)
        self._assert_pill(True, 'dialog-error-symbolic')
        # Back to yellow when the errors are fixed.
        self._build(0, 1)
        self._assert_pill(False, 'dialog-warning-symbolic')

    def test_hidden_after_a_clean_build(self):
        self._build(2, 0)
        self._build(0, 0)
        self.assertFalse(self.view.build_status_button.get_visible())

    def test_status_bar_keeps_its_height(self):
        self._load_css()
        window = Gtk.Window(child=self.view)
        self.addCleanup(window.destroy)
        height = self.view.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self._build(2, 3)
        self.assertEqual(
            self.view.measure(Gtk.Orientation.VERTICAL, -1)[1], height)

    def test_pill_is_not_a_statusbar_row_child(self):
        button = self.view.build_status_button
        self.assertIsNone(button.get_parent())
        self.assertNotIn(button, self.view._fixed_right_items)
        child = self.view.get_first_child()
        while child is not None:
            self.assertIsNot(child, button)
            child = child.get_next_sibling()

    def _mount_in_overlay_window(self):
        '''按 StatusBar 的真实挂载方式放进 BottomSheet + Overlay，并弹出窗口。

        无 WM 的虚拟显示里窗口不跟随 set_default_size，用 Gtk.Fixed + size_request
        保证 overlay 获得稳定的 600x400 分配。
        '''
        overlay = Gtk.Overlay()
        main_box = Gtk.Box()
        main_box.set_hexpand(True)
        main_box.set_vexpand(True)
        overlay.set_child(main_box)
        host = Adw.BottomSheet()
        host.set_size_request(600, 400)
        host.set_content(overlay)
        # 初始 hidden 态（与 BuildLogPanel 'hidden' 一致）：Adw.BottomSheet 默认
        # reveal-bottom-bar=True，不显式收起会露出 bottom_bar。
        host.set_reveal_bottom_bar(False)
        bottom_bar = Gtk.Box()
        bottom_bar.set_size_request(-1, 32)
        host.set_bottom_bar(bottom_bar)
        sheet_box = Gtk.Box()
        sheet_box.set_size_request(-1, 180)
        host.set_sheet(sheet_box)

        holder = Gtk.Fixed()
        holder.put(host, 0, 0)
        window = Gtk.Window(child=holder)
        self.addCleanup(window.destroy)

        fake_document = types.SimpleNamespace(
            view=types.SimpleNamespace(overlay=overlay, build_log_host=host))
        bar = StatusBar.__new__(StatusBar)
        bar.document = fake_document
        bar.view = self.view
        bar._build_log = None
        bar._build_log_host = None
        bar._build_log_host_handlers = []
        bar._mount_build_status_capsule()
        self.addCleanup(StatusBar.shutdown, bar)
        window.present()
        self._build(1, 2)
        self.assertTrue(_pump_until(lambda: self.view.build_status_button.get_height() > 0))
        return overlay, host, bar

    def test_large_capsule_geometry_and_icon_on_corner_circle_center(self):
        self._load_css()
        overlay, host, bar = self._mount_in_overlay_window()
        button = self.view.build_status_button
        icon = self.view.build_status_icon

        self.assertIs(button.get_parent(), overlay)
        self.assertFalse(overlay.get_measure_overlay(button))
        self.assertEqual(button.get_halign(), Gtk.Align.START)
        self.assertEqual(button.get_valign(), Gtk.Align.END)
        self.assertTrue(self.view.build_status_label.has_css_class('body'))
        self.assertFalse(self.view.build_status_label.has_css_class('caption'))

        expected_height = UIZoomManager.scale_px(46)
        expected_icon = UIZoomManager.scale_px(16)
        expected_start = UIZoomManager.scale_px(18)
        expected_bottom = UIZoomManager.scale_px(12)

        for errors, warnings in ((1, 2), (0, 3)):
            self._build(errors, warnings)
            self.assertTrue(_pump_until(
                lambda: button.get_height() > 0 and button.get_width() > 0))

            # 统一用 overlay 坐标系（border-box）计算：GTK 4.22 的 compute_bounds
            # 以 target 的 content-box 为原点，直接 icon.compute_bounds(button) 会减掉
            # 左内边距 15px，让图标看起来贴在 content-box 左缘。
            ok_pos, pos = button.compute_bounds(overlay)
            self.assertTrue(ok_pos)
            self.assertAlmostEqual(pos.size.height, expected_height, delta=1.0)
            self.assertGreaterEqual(pos.size.height, 40)

            # 46px 胶囊 + 999px 圆角 ⇒ 左端圆角圆心为 (left + height/2, top + height/2)。
            ok_icon, icon_bounds = icon.compute_bounds(overlay)
            self.assertTrue(ok_icon)
            self.assertAlmostEqual(
                icon_bounds.size.width, expected_icon, delta=1.0)
            center_x = icon_bounds.origin.x + icon_bounds.size.width / 2
            center_y = icon_bounds.origin.y + icon_bounds.size.height / 2
            circle_center_x = pos.origin.x + pos.size.height / 2
            circle_center_y = pos.origin.y + pos.size.height / 2
            self.assertAlmostEqual(center_x, circle_center_x, delta=1.0)
            self.assertAlmostEqual(center_y, circle_center_y, delta=1.0)

            # 位置与预览页码指示器一致：左 18px、底 12px（未展开构建日志时）。
            self.assertAlmostEqual(pos.origin.x, expected_start, delta=1.0)
            bottom_gap = overlay.get_height() - (pos.origin.y + pos.size.height)
            self.assertAlmostEqual(bottom_gap, expected_bottom, delta=1.5)

    def test_capsule_lifts_above_bottom_sheet_bar_and_sheet(self):
        self._load_css()
        overlay, host, bar = self._mount_in_overlay_window()
        button = self.view.build_status_button
        base = UIZoomManager.scale_px(12)

        self.assertEqual(build_status_bottom_inset(host), 0)
        self.assertEqual(button.get_margin_bottom(), base)

        # peek：露出 bottom_bar 摘要条，胶囊 margin_bottom 增加 bottom_bar_height。
        host.set_reveal_bottom_bar(True)
        self.assertTrue(_pump_until(
            lambda: host.get_bottom_bar_height() > 0
            and button.get_margin_bottom() == base + build_status_bottom_inset(host)))
        peek_inset = build_status_bottom_inset(host)
        self.assertGreater(peek_inset, 0)
        self.assertEqual(button.get_margin_bottom(), base + peek_inset)

        # expanded：open=True 时按 sheet-height 避让。
        host.set_open(True)
        self.assertTrue(_pump_until(
            lambda: host.get_sheet_height() > 0
            and button.get_margin_bottom()
            == base + int(host.get_sheet_height())))
        self.assertEqual(
            button.get_margin_bottom(),
            base + build_status_bottom_inset(host))

        # hidden：收起后回到默认 12px 底边距。
        host.set_open(False)
        host.set_reveal_bottom_bar(False)
        self.assertTrue(_pump_until(lambda: button.get_margin_bottom() == base))
        self.assertEqual(build_status_bottom_inset(host), 0)

        # shutdown 断开 BottomSheet 信号后，再开合不再改动胶囊边距。
        StatusBar.shutdown(bar)
        self.assertEqual(bar._build_log_host_handlers, [])
        host.set_reveal_bottom_bar(True)
        host.set_open(True)
        _pump(60)
        self.assertEqual(button.get_margin_bottom(), base)


if __name__ == '__main__':
    unittest.main()
