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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''ShortcutsBar overflow 连续 reflow 的真实 GTK 回归测试。

契约：窗口缩放（不经过 update_buttons / request_reflow）时，overflow 数量
必须随分配宽度连续重算，且任何可见按钮都不被挤压裁切。

历史回归：reflow 钩子曾写在 ShortcutsBar.do_size_allocate 里，而该 widget
设置了 layout manager（_NoNaturalWidthLayout）——GTK4 在有 layout manager
时跳过 widget 的 size_allocate vfunc，钩子从未执行：窗口缩放不收按钮，
超出的按钮被裁一半（2026-11-20 修复：钩子移入 layout manager do_allocate）。
本测试若再遇到该回归，会以「缩放后 ovf 不变」失败。'''

import builtins
import os
import sys
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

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
    from setzer.workspace.shortcutsbar.shortcutsbar_viewgtk import ShortcutsBar


def pump(ms=60):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def pump_until(predicate, limit=2500, interval=0.002):
    '''迭代主循环直到 predicate 为真。

    分配是异步的：固定 sleep 在并行测试/高负载下会早于 do_allocate 返回，
    断言就会读到旧宽度（实测 218 个用例并行时随机失败）。
    '''
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        time.sleep(interval)
        if predicate():
            return True
    return False


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ShortcutsBarOverflowReflowTest(unittest.TestCase):

    def setUp(self):
        # shortcut_tooltips 惰性取 ServiceLocator 的 settings（测试环境未初始化），
        # 预置无操作桩并清理。
        from setzer.keyboard_shortcuts import shortcut_tooltips
        self._shortcut_tooltips = shortcut_tooltips
        self._orig_settings = shortcut_tooltips._settings

        class _StubSettings:
            def connect(self, *a):
                pass

            def get_value(self, *a):
                return None

        shortcut_tooltips._settings = _StubSettings()
        self.addCleanup(self._restore_tooltip_settings)

        self.win = Adw.Window()
        # 用 Gtk.Fixed + set_size_request 精确控制快捷栏分到的宽度。
        # 不能靠窗口 resize：无 WM 的 Wayland（CI / 虚拟显示）里窗口不跟随
        # set_default_size，分配宽度恒定，「窗口缩放」这条路径根本走不到。
        # Fixed 给子部件的分配宽度 = 其最小宽度请求，于是 set_size_request(w)
        # 会让 _NoNaturalWidthLayout.do_allocate 真的以 w 调用 reflow——覆盖的
        # 仍是真实分配路径，而不是绕过钩子直接调 reflow_for_width。
        self.holder = Gtk.Fixed()
        self.bar = ShortcutsBar()
        self.holder.put(self.bar, 0, 0)
        self.win.set_content(self.holder)
        self.win.present()
        pump(120)
        pump(120)
        self.addCleanup(self._teardown_window)

    def _restore_tooltip_settings(self):
        self._shortcut_tooltips._settings = self._orig_settings

    def _teardown_window(self):
        self.win.destroy()

    def _set_width(self, width):
        self.bar.set_size_request(width, -1)
        self.assertTrue(
            pump_until(lambda: self.bar.get_width() == width),
            'Fixed 容器未按请求宽度分配快捷栏（请求 %s，实际 %s）'
            % (width, self.bar.get_width()))

    def test_overflow_follows_window_resize_without_reflow_calls(self):
        '''核心回归：纯窗口缩放（无 update_buttons/request_reflow）也要重算。'''
        self._set_width(760)
        self.assertEqual(self.bar._overflow_count, 0, '宽窗口应全部内联显示')

        # 主栏固定 11 项，430 宽下被收起的**具体数量**随字体/DPI 变化，
        # 这里只钉「确实收起了超过一个」这一契约。
        self._set_width(430)
        self.assertGreaterEqual(
            self.bar._overflow_count, 1,
            '窗口收窄后必须收进「更多」（历史回归：do_size_allocate 被 '
            'layout manager 路径跳过，缩放期间 ovf 恒为 0）')
        self.assertFalse(
            self.bar.table_button.get_visible(),
            '最右侧主栏按钮应已被收进「更多」')

        self._set_width(760)
        self.assertEqual(self.bar._overflow_count, 0, '窗口放宽后应恢复全部内联')

    def test_no_group_line_is_left_without_its_group(self):
        for width in range(760, 100, -20):
            self._set_width(width)
            for button, separator in self.bar.group_separators.items():
                self.assertEqual(
                    separator.get_visible(), button.get_visible(), width)
            end = self.bar.left_box.get_width() + self.bar.button_more.get_width()
            self.assertLessEqual(end, width)

    def test_overflow_menu_mirrors_hidden_buttons(self):
        '''收进菜单的按钮数与 Gio.Menu 条目数一致（延迟重建 pump 后生效）。'''
        self._set_width(430)
        pump(60)
        self.assertEqual(
            self.bar._overflow_model.get_n_items(), self.bar._overflow_count)

    def test_no_visible_button_squeezed_when_narrow(self):
        '''窄窗口下所有可见按钮的实际占宽不小于其测量宽度（无裁切挤压）。'''
        self._set_width(430)
        for btn in self.bar.left_buttons + [self.bar.button_search,
                                            self.bar.button_build_log,
                                            self.bar.button_more]:
            if not btn.get_visible():
                continue
            _mn, nat, _b1, _b2 = btn.measure(Gtk.Orientation.HORIZONTAL, -1)
            alloc = btn.get_allocation()
            footprint = alloc.width + btn.get_margin_start() + btn.get_margin_end()
            self.assertGreaterEqual(
                footprint, nat,
                '按钮被挤压裁切：footprint=%s < measure=%s' % (footprint, nat))

    def test_document_refresh_reapplies_existing_overflow_count(self):
        '''启动/切文档把按钮重新 show 后，相同 overflow 数量仍须重新生效。

        历史回归：set_overflow_count 在 n == _overflow_count 时直接返回。
        update_buttons 会绕过 reflow 直接 set_visible(True)，随后 request_reflow
        算出同一个 n 也提前返回，于是已属于 overflow 的按钮重新摊在栏上，
        与三点按钮一起超出编辑器宽度。
        '''
        self._set_width(430)
        count = self.bar._overflow_count
        self.assertGreaterEqual(count, 1)
        expected_hidden = {
            id(btn) for btn in self.bar.left_buttons if not btn.get_visible()
        }

        # 模拟 ShortcutsBar.update_buttons 的 latex 文档刷新：恢复基础可见性，
        # 但不把 _overflow_count 清零（启动恢复时正是这个顺序）。
        for btn in self.bar.left_buttons:
            btn._base_visible = True
            btn.set_visible(True)
        self.bar.request_reflow()
        pump(120)

        actual_hidden = {
            id(btn) for btn in self.bar.left_buttons if not btn.get_visible()
        }
        self.assertEqual(actual_hidden, expected_hidden)
        self.assertEqual(self.bar._overflow_count, count)
        self.assertTrue(self.bar.button_more.get_visible())

    def test_reflow_threshold_keeps_wide_window_fully_inline(self):
        '''远超内容宽度时不得收起（激进档位不能把宽窗口也收了）。'''
        self._set_width(1000)
        self.assertEqual(self.bar._overflow_count, 0)


if __name__ == '__main__':
    unittest.main()
