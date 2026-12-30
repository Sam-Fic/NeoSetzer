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

'''状态栏窄宽度折叠 + tooltip 的真实 GTK 回归测试。

契约：
1. 宽度不足时按优先级隐藏左侧字段，**显示出来的字段永远读得完整**
   （分配宽度 ≥ 自然宽度，不出现省略号）；
2. 行/列永不隐藏；放宽窗口后隐藏项全部恢复；
3. 字段文本变化即使不触发重新分配，折叠状态也要跟上（状态栏横向自然
   宽度为 0，GTK 不会因此重新分配）；
4. 每个可省略字段都有 tooltip 给出完整文本（docs/ui-guidelines.md §3.6）；
5. 状态栏的宽度请求既不由字段内容驱动、也不随折叠状态变化（ShortcutsBar
   记录过的正反馈级联：折叠减少状态栏自然宽度 → 预览侧栏封顶变宽 →
   编辑列变窄 → 再折叠）；
6. 拖动宽度时同一字段至多翻转一次，阈值附近 ±1px 抖动不翻转——隐藏字段
   的宽度取自缓存（measure() 对不可见控件返回 (0, 0)），放宽阈值比收窄
   阈值再让出一个迟滞带。'''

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
    from setzer.document.statusbar.statusbar_viewgtk import StatusBarView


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


# 一组接近真实文档的字段文本（空标签自然宽度为 0，测不出折叠）。
FIELD_TEXTS = {
    'line_col_label': 'Ln 128, Col 42',
    'language_label': 'LaTeX',
    'encoding_label': 'UTF-8',
    'indent_label': 'Spaces: 4',
    'labels_count_label': 'Labels: 423',
    'todos_count_label': 'Todos: 0',
    'zoom_label': 'Zoom: 100%',
}


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class StatusBarNarrowCollapseTest(unittest.TestCase):

    def setUp(self):
        self.view = StatusBarView()
        for name, text in FIELD_TEXTS.items():
            getattr(self.view, name).set_text(text)
        # 同 test_shortcutsbar_overflow_reflow：无 WM 的虚拟显示里窗口不跟随
        # set_default_size，用 Gtk.Fixed + set_size_request 精确控制分配宽度，
        # 覆盖的仍是 _StatusbarLayout.do_allocate 这条真实分配路径。
        self.holder = Gtk.Fixed()
        self.holder.put(self.view, 0, 0)
        self.win = Adw.Window()
        self.win.set_content(self.holder)
        self.win.present()
        pump(120)
        pump(120)
        self.addCleanup(self.win.destroy)

    def _set_width(self, width):
        previous_requested = getattr(self, '_requested_width', None)
        previous_actual = self.view.get_width()
        self.view.set_size_request(width, -1)
        self._requested_width = width
        self.assertTrue(
            pump_until(lambda: self.view.get_width() != previous_actual),
            '状态栏未按请求宽度重新分配（请求 %s，仍为 %s）'
            % (width, previous_actual))
        # 折叠改可见性会再排一轮分配，等 reflow 与实际宽度对齐。
        pump_until(lambda: self.view._last_reflow_width == self.view.get_width(),
                   limit=300)
        # 折叠判定必须按实际分配宽度做：do_allocate 与 get_width 语义一致
        # （都扣除 CSS margin/padding）。绝对值不钉死——同进程里别的测试
        # 装了全局 style provider 时 padding 会生效，请求宽度要少 36px。
        self.assertEqual(self.view._last_reflow_width, self.view.get_width(),
                         'reflow 未按实际分配宽度执行')
        if previous_requested is not None:
            self.assertEqual(self.view.get_width() - previous_actual,
                             width - previous_requested,
                             'Fixed 容器未按请求宽度重新分配状态栏')

    def _visible_info_labels(self):
        return [label for label in self.view._info_labels if label.get_visible()]

    def _force_width(self, width):
        '''轻量版 _set_width：拖动模拟要逐像素走几百步，不能每步双 pump。'''
        self.view.set_size_request(width, -1)
        pump(10)

    def _visibility_row(self):
        return [label.get_visible() for label in self.view._collapsible]

    def test_narrowing_sweep_does_not_ping_pong(self):
        '''连续拖窄时同一字段不得反复出现/消失。

        历史回归（2026-12-10）：measure() 对**不可见**控件返回 (0, 0)，
        隐藏字段被量成 0 → 「全部字段放得下」成立 → 放回 → 又量到真实宽度
        → 再隐藏。表现为拖动窗口时每 1~2px 翻转一次的高频闪烁（修复前
        700→400 一趟翻转 21 次）。'''
        self._set_width(700)
        flip_counts = [0] * len(self.view._collapsible)
        previous = self._visibility_row()
        for width in range(698, 380, -2):
            self._force_width(width)
            row = self._visibility_row()
            for index, (before, after) in enumerate(zip(row, previous)):
                if before != after:
                    flip_counts[index] += 1
            previous = row
        self.assertEqual(self.view._last_reflow_width, self.view.get_width(),
                         '逐像素拖动期间分配路径未覆盖（钩子没跑到）')
        self.assertTrue(all(count <= 1 for count in flip_counts),
                        '单调收窄时字段出现/消失多次：%s（每字段至多一次）'
                        % flip_counts)

    def test_jitter_at_threshold_does_not_flip(self):
        '''阈值附近 ±1px 抖动不得翻转折叠状态。

        分栏 fraction 取整会让分配宽度在 1~2px 间往返（issue #1 记录过同族
        现象），没有迟滞带时阈值上的字段逐帧跳动。'''
        self._set_width(700)
        threshold = None
        for width in range(698, 380, -2):
            self._force_width(width)
            if not all(self._visibility_row()):
                threshold = width
                break
        self.assertIsNotNone(threshold, '未找到第一个折叠阈值，测试前提不成立')

        flips = 0
        previous = self._visibility_row()
        for width in (threshold, threshold - 1, threshold + 1, threshold):
            self._force_width(width)
            row = self._visibility_row()
            flips += sum(before != after for before, after in zip(row, previous))
            previous = row
        self.assertEqual(flips, 0,
                         '阈值 %s 附近 ±1px 抖动导致折叠翻转' % threshold)

    def test_wide_width_keeps_every_field_inline(self):
        self._set_width(1200)
        self.assertEqual(len(self._visible_info_labels()),
                         len(self.view._info_labels))

    def test_narrow_width_collapses_low_priority_fields(self):
        self._set_width(1200)
        wide = self._visible_info_labels()
        self._set_width(360)
        narrow = self._visible_info_labels()
        self.assertLess(len(narrow), len(wide),
                        '窄宽度必须隐藏部分字段，而不是全部塞成省略号')
        # 隐藏顺序：先静态统计与全局缩放，语言/编码/缩进留到最后。
        self.assertFalse(self.view.todos_count_label.get_visible())
        self.assertFalse(self.view.labels_count_label.get_visible())
        self.assertTrue(self.view.line_col_label.get_visible(),
                        '行/列永不隐藏')
        # 被隐藏的必须是档位表里靠前的若干项（不得跳档乱藏）。
        order = self.view._COLLAPSE_ORDER
        hidden_names = [name for name in order
                        if not getattr(self.view, name).get_visible()]
        self.assertEqual(hidden_names, list(order[:len(hidden_names)]))

    def test_visible_fields_are_never_squeezed(self):
        '''核心契约：可见字段分配到的宽度 ≥ 其自然宽度（无省略号截断）。'''
        for width in (1200, 900, 700, 560, 440, 360, 300):
            self._set_width(width)
            for label in self._visible_info_labels():
                _mn, natural, _b1, _b2 = label.measure(
                    Gtk.Orientation.HORIZONTAL, -1)
                self.assertGreaterEqual(
                    label.get_width(), natural,
                    'width=%s 下字段被挤成省略号：alloc=%s < nat=%s (%s)'
                    % (width, label.get_width(), natural, label.get_label()))

    def test_collapse_restores_on_widening(self):
        self._set_width(360)
        hidden_at_narrow = [label for label in self.view._info_labels
                            if not label.get_visible()]
        self.assertTrue(hidden_at_narrow)
        self._set_width(1200)
        for label in self.view._info_labels:
            self.assertTrue(label.get_visible(),
                            '放宽后应恢复全部字段：%s' % label.get_label())

    def test_text_change_without_reallocation_updates_collapse(self):
        '''历史坑位：状态栏横向自然宽度为 0，字段文本变长不会让 GTK 重新分配，
        少了 request_reflow 的话折叠状态会一直停在旧文本上。'''
        # 480 是「短文本刚好放得下、zoom 文本变长就放不下」的档位（见
        # _info_total 的实测口径：字体/DPI 变化时该断点随之变化，因此只断言
        # 变化方向，不断言隐藏数量）。
        self._set_width(480)
        before = set(self._visible_info_labels())
        width_before = self.view.get_width()
        self.view.zoom_label.set_text('Zoom: 1000000000%')
        pump(60)
        pump(60)
        after = set(self._visible_info_labels())
        self.assertLess(len(after), len(before),
                        '文本变长后必须重新折叠')
        self.assertEqual(self.view.get_width(), width_before,
                         '分配宽度未变（折叠只能来自 request_reflow）')

    def test_adjacent_right_fields_have_spacing(self):
        '''磁盘警告与选区相邻时必须有间距（右侧相邻字段不粘在一起）。

        构建结果大胶囊已改为悬浮在编辑器左下角 overlay（不在状态栏行内），
        行内右侧相邻项用磁盘警告按钮与选区标签检验。
        '''
        self.view.disk_warning_label.set_text('Changed on Disk')
        self.view.disk_warning_button.set_visible(True)
        self.view.selection_label.set_text('1 line selected')
        self.view.selection_label.set_visible(True)
        self._set_width(700)
        pump(60)
        self.assertGreater(self.view.get_spacing(), 0)
        ok_disk, disk_bounds = self.view.disk_warning_button.compute_bounds(
            self.view)
        ok_selection, selection_bounds = self.view.selection_label.compute_bounds(
            self.view)
        self.assertTrue(ok_disk and ok_selection)
        gap = (selection_bounds.origin.x
               - (disk_bounds.origin.x + disk_bounds.size.width))
        self.assertGreaterEqual(
            gap, self.view.get_spacing() - 1,
            '相邻右侧项之间没有间距：gap=%s spacing=%s'
            % (gap, self.view.get_spacing()))

    def test_every_ellipsized_field_keeps_full_text_in_tooltip(self):
        for name in FIELD_TEXTS:
            label = getattr(self.view, name)
            self.assertEqual(label.get_tooltip_text(), label.get_label(),
                             '%s 缺少与全文一致的 tooltip' % name)

    def test_selection_label_tooltip_follows_text(self):
        self.view.selection_label.set_text('7 lines selected')
        self.assertEqual(self.view.selection_label.get_tooltip_text(),
                         '7 lines selected')

    def test_statusbar_does_not_request_horizontal_width(self):
        '''折叠不得反过来影响编辑列宽度：状态栏的宽度请求既不由字段内容驱动，
        也不随折叠状态变化。

        不用 self.view：它带 set_size_request，measure 会被请求值覆盖，
        测不到 layout manager 的返回值。绝对值不钉死（同进程装了全局
        style provider 时 CSS margin 会计入 measure），改为与「空状态栏」
        比较——空状态栏没有任何可驱动宽度的内容。'''
        baseline = StatusBarView().measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
        view = StatusBarView()
        for name, text in FIELD_TEXTS.items():
            getattr(view, name).set_text(text)
        self.assertEqual(view.measure(Gtk.Orientation.HORIZONTAL, -1)[:2],
                         baseline, '字段内容不得参与状态栏宽度请求')
        view.reflow_for_width(360)
        self.assertTrue([label for label in view._info_labels
                         if not label.get_visible()],
                        '360 宽下应已折叠，否则这条断言测不到变化')
        self.assertEqual(view.measure(Gtk.Orientation.HORIZONTAL, -1)[:2],
                         baseline, '折叠后宽度请求必须不变（反馈环已断开）')


if __name__ == '__main__':
    unittest.main()
