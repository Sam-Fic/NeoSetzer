#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''命令面板「选中下移 → 视口跟随」的滚动契约。

焦点常驻搜索框，方向键由面板自己消费，Gtk.ListBox 拿不到焦点，不会替
我们把选中行带进视野。契约：每次选中变化后，选中行都必须落在
ScrolledWindow 的可视区内（含跨分组边界、同一帧内连按多下）。

历史问题：用 ``row.compute_bounds(viewport)`` 取坐标再和
``adjustment.get_value()`` 比较——前者含滚动偏移且同帧内 ``set_value()``
后仍是旧几何，增量修正会越滚越偏，按住 Down 时选中项直接跑出视口。
修复为以视口内容层（clamp）为参照取滚动无关的内容坐标。

无显示环境时整体跳过（守卫原因见 docs/dev/gtk-pitfalls.md §6.1）。
'''

import builtins
import os
import sys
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
    from setzer.app.service_locator import ServiceLocator
    from setzer.command_palette.dialog import CommandPaletteDialog
    from setzer.document.ime_preedit import find_im_context


class _FakeSettings:
    '''ServiceLocator 需要的最小设置接口。'''

    def __init__(self):
        self.values = {}

    def get_value(self, section, key):
        return self.values.get((section, key))

    def set_value(self, section, key, value):
        self.values[(section, key)] = value

    def connect(self, _signal, _handler):
        return 0

    def disconnect(self, _handler):
        pass


class _FakeAction:
    '''命令面板只关心 action 是否存在且可用。'''

    def get_enabled(self):
        return True

    def activate(self, _parameter):
        pass


class _AnyActionDict(dict):

    def get(self, key, default=None):
        return _FakeAction()


class _FakeActions:

    def __init__(self):
        self.actions = _AnyActionDict()


class _FakeWorkspace:

    def __init__(self):
        self.actions = _FakeActions()
        self.help_panel = None


def pump(ms=60):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def pump_until(predicate, max_ms=3000, step_ms=30):
    '''按步长泵主循环，直到 predicate 为真或超时。

    滚动偏移要等 frame clock 跑到布局相位才落到子控件几何上，固定时长
    的 pump 会间歇性赶不上。'''

    elapsed = 0
    while elapsed < max_ms:
        pump(step_ms)
        elapsed += step_ms
        if predicate():
            return True
    return False


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class CommandPaletteScrollTest(unittest.TestCase):

    def setUp(self):
        self._saved_settings = ServiceLocator.settings
        ServiceLocator.settings = _FakeSettings()
        self.window = Gtk.Window()
        # 固定窗口尺寸：无 WM 的 Xvfb 下窗口按自然尺寸开，行高与可视区
        # 行数都会漂，滚动断言不可靠。
        self.window.set_default_size(900, 600)
        self.window.present()
        self.dialog = CommandPaletteDialog(self.window, _FakeWorkspace())
        self.dialog.present()
        self.assertTrue(
            pump_until(lambda: self.dialog.command_rows
                       and self.dialog.scrolled_window.get_height() > 0),
            '命令面板未完成首次布局')

    def tearDown(self):
        self.dialog.close()
        self.window.destroy()
        ServiceLocator.settings = self._saved_settings

    def _row_is_visible(self, index):
        viewport = self.dialog.scrolled_window.get_child()
        content = viewport.get_child()
        adjustment = self.dialog.scrolled_window.get_vadjustment()
        ok, rect = self.dialog.command_rows[index].compute_bounds(content)
        self.assertTrue(ok, '选中行几何不可用')
        top = rect.get_y()
        return (top >= adjustment.get_value()
                and top + rect.get_height()
                <= adjustment.get_value() + adjustment.get_page_size())

    def _selected_index(self):
        selected = self.dialog.get_selected_row()
        try:
            return self.dialog.command_rows.index(selected)
        except ValueError:
            return -1

    def test_selection_stays_visible_while_moving_down(self):
        self.assertGreater(len(self.dialog.command_rows), 12,
                           '命令数量不足以覆盖滚动场景')
        failures = []
        for _step in range(len(self.dialog.command_rows) - 1):
            self.dialog.select_relative(1)
            pump(40)
            index = self._selected_index()
            if not self._row_is_visible(index):
                failures.append(index)
        self.assertEqual(failures, [], '选中行移出可视区：%r' % failures[:8])

    def test_selection_stays_visible_with_multiple_steps_per_frame(self):
        '''按住方向键时同帧内会连续推进多步，增量修正不能累加过头。'''

        failures = []
        for _frame in range(10):
            for _step in range(3):
                self.dialog.select_relative(1)
            pump(40)
            index = self._selected_index()
            if not self._row_is_visible(index):
                failures.append(index)
        self.assertEqual(failures, [], '同帧多步后选中行移出可视区：%r' % failures[:8])

    def test_selection_stays_visible_while_moving_up(self):
        for _step in range(len(self.dialog.command_rows) - 1):
            self.dialog.select_relative(1)
        pump(80)
        failures = []
        for _step in range(len(self.dialog.command_rows) - 1):
            self.dialog.select_relative(-1)
            pump(40)
            index = self._selected_index()
            if not self._row_is_visible(index):
                failures.append(index)
        self.assertEqual(failures, [], '上移时选中行移出可视区：%r' % failures[:8])


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class CommandPaletteImeGateTest(unittest.TestCase):
    '''组字期间命令面板的 CAPTURE 按键处理器必须让路给输入法。

    搜索框的 IM 过滤发生在内部 GtkText 上，晚于挂在弹窗上的 CAPTURE
    控制器；不先问 tracker，输入法组字中按 Enter 选词会直接激活命令。
    '''

    def setUp(self):
        self._saved_settings = ServiceLocator.settings
        ServiceLocator.settings = _FakeSettings()
        self.window = Gtk.Window()
        self.window.present()
        self.dialog = CommandPaletteDialog(self.window, _FakeWorkspace())
        self.dialog.present()
        self.assertTrue(
            pump_until(lambda: bool(self.dialog.command_rows)),
            '命令面板没有可用行')
        self.im_context = find_im_context(self.dialog.search_entry)
        self.assertIsNotNone(self.im_context,
                             '搜索框内部 IMContext 应可被找到')
        self.executed = []
        self.dialog.execute = lambda command: self.executed.append(command)

    def tearDown(self):
        self.dialog.close()
        self.window.destroy()
        ServiceLocator.settings = self._saved_settings

    def test_composing_keys_yield_to_the_im(self):
        self.im_context.emit('preedit-start')
        self.assertTrue(self.dialog.ime_preedit.is_composing)
        initial = self.dialog.get_selected_row()

        for keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter,
                       Gdk.KEY_Down, Gdk.KEY_Up):
            with self.subTest(keyval=keyval):
                self.assertFalse(
                    self.dialog.on_key_pressed(None, keyval, 0, 0))

        self.assertEqual(self.executed, [], '组字期间不应激活任何命令')
        self.assertIs(self.dialog.get_selected_row(), initial,
                      '组字期间方向键应归输入法翻页，不改选中行')

    def test_enter_activates_again_after_composition_ends(self):
        self.im_context.emit('preedit-start')
        self.assertFalse(
            self.dialog.on_key_pressed(None, Gdk.KEY_Return, 0, 0))

        self.im_context.emit('preedit-end')
        self.assertTrue(
            self.dialog.on_key_pressed(None, Gdk.KEY_Return, 0, 0))

        self.assertEqual(len(self.executed), 1)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class CommandPaletteHighlightTest(unittest.TestCase):
    '''搜索命中词在命令行与手册行上以 <b> 粗体渲染，且特殊字符安全转义。'''

    def setUp(self):
        self._saved_settings = ServiceLocator.settings
        ServiceLocator.settings = _FakeSettings()
        self.window = Gtk.Window()
        self.window.present()
        self.dialog = CommandPaletteDialog(self.window, _FakeWorkspace())

    def tearDown(self):
        self.dialog.close()
        self.window.destroy()
        ServiceLocator.settings = self._saved_settings

    def test_command_row_bolds_matching_title_and_category(self):
        from setzer.command_palette.catalog import COMMANDS

        search_command = next(c for c in COMMANDS if c.identifier == 'project-search-replace')
        row = self.dialog.create_row(search_command, True, 'search')
        self.assertTrue(row.get_use_markup())
        self.assertEqual(row.get_title(), '<b>Search</b> and Replace in Project')
        self.assertEqual(row.get_subtitle(), 'Edit')

        category_row = self.dialog.create_row(search_command, True, 'edit')
        self.assertEqual(category_row.get_title(), 'Search and Replace in Project')
        self.assertEqual(category_row.get_subtitle(), '<b>Edit</b>')

    def test_help_row_bolds_words_and_unescapes_entities(self):
        from setzer.command_palette.catalog import HelpPageDescriptor

        page = HelpPageDescriptor('u', 'Subscripts &amp; superscripts', 'Math &amp; symbols')
        row = self.dialog.create_help_row(page, 'super')
        self.assertTrue(row.get_use_markup())
        self.assertEqual(row.get_title(), 'Subscripts &amp; <b>super</b>scripts')
        self.assertEqual(row.get_subtitle(), 'Math &amp; symbols')


if __name__ == '__main__':
    unittest.main()
