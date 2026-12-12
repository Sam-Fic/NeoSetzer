#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''符号插入链路回归：插入次数、最近列表、焦点归属、弹出层回收。

契约（每条都对应一个曾经的真实缺陷）：

1. 一次 child-activated 只插入一次；连点 N 次插 N 个。插入路径里不得有
   「再点一次就少一次」的隐藏状态。
2. 「记入最近」推迟到 idle：不在 FlowBox 自己的激活分发栈上增删它的子件；
   一次刷新里同一命令只落一条，且排在首位。
3. 插入后焦点回到编辑器。GtkSourceView 只在拥有焦点时绘制插入光标，
   焦点留在侧栏按钮上就是用户看到的「光标从编辑器里消失了」。
4. 从 Recent / Favorites 摘条目时，先 popdown + unparent 按钮上挂的
   Gtk.Popover，再销毁按钮。反序会留下一个仍 mapped 的 popup 表面：GTK 只
   打 warning 不回收，那块区域此后吞掉所有点击。
5. 状态文件里存的是 list、运行时条目是 tuple，两者永不相等——取消收藏
   必须按命令匹配，不能靠 list.remove(item)。
6. 清空搜索后 Recent / Favorites 分组要恢复可见（曾经一次没命中的搜索会
   把它们永久藏掉）。

无显示环境时整体跳过（守卫原因见 test_agent_terminal_tabs.py docstring）。
'''

import builtins
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

builtins._ = lambda text: text
builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GtkSource', '5')
gi.require_version('Gdk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk, GtkSource

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.app.service_locator import ServiceLocator
    from setzer.workspace.sidebar.symbols_page import symbols_page as symbols_page_module

RESOURCES_PATH = str(REPO / 'data' / 'resources')

GREEK_ALPHA = '\\alpha'
GREEK_BETA = '\\beta'


class _FakeSettings:

    def __init__(self, favorites):
        self.data = {'app_favorite_symbols': {'symbols': favorites}}

    def get_value(self, section, item):
        return self.data[section][item]

    def set_value(self, section, item, value):
        self.data[section][item] = value


class _RecordingActions:

    def __init__(self):
        self.inserted = list()

    def insert_symbol(self, action=None, parameter=None):
        self.inserted.append(parameter[0])


class _FakeWorkspace:

    def __init__(self, document):
        self.active_document = document
        self.actions = _RecordingActions()
        self.handlers = dict()

    def get_active_document(self):
        return self.active_document

    def connect(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)


class _FakeDocument:

    def __init__(self, source_view, recent_symbols):
        self.source_view = source_view
        self.recent_symbols = recent_symbols
        self.filename = None


def _pump(predicate=None, iterations=400):
    '''转默认主循环，直到 predicate 成立（或迭代耗尽）。'''
    context = GLib.MainContext.default()
    for _ in range(iterations):
        context.iteration(False)
        if predicate is not None and predicate():
            return True
    return predicate is None


@unittest.skipUnless(gtk_ready, 'needs a GTK display')
class SymbolsPageInsertTest(unittest.TestCase):

    favorites = [['greek_letters', GREEK_ALPHA], ['arrows', '\\rightarrow']]
    recent = [['greek_letters', GREEK_BETA]]

    def setUp(self):
        self.settings = _FakeSettings([list(item) for item in self.favorites])
        self.patches = [
            mock.patch.object(ServiceLocator, 'get_settings',
                              staticmethod(lambda: self.settings)),
            mock.patch.object(ServiceLocator, 'get_resources_path',
                              staticmethod(lambda: RESOURCES_PATH)),
            mock.patch.object(ServiceLocator, 'get_main_window',
                              staticmethod(lambda: None)),
        ]
        for patch in self.patches:
            patch.start()

        self.window = Gtk.Window()
        self.window.set_default_size(900, 700)
        self.container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.window.set_child(self.container)

        self.source_view = GtkSource.View()
        self.container.append(self.source_view)

        self.document = _FakeDocument(
            self.source_view, [list(item) for item in self.recent])
        self.workspace = _FakeWorkspace(self.document)
        self.page = symbols_page_module.SymbolsPage(self.workspace)
        self.container.append(self.page.view)
        self.window.present()
        _pump(lambda: self.source_view.get_mapped())

    def tearDown(self):
        self.window.destroy()
        _pump()
        for patch in reversed(self.patches):
            patch.stop()

    # --- helpers -----------------------------------------------------

    def _main_view(self):
        return self.page.view.symbols_views[0]

    def _first_main_child(self):
        return self._main_view().get_first_child()

    def _activate_first_main_symbol(self):
        view = self._main_view()
        self.page.on_flowbox_activated(view, view.get_first_child(), view)

    def _click_first_main_symbol(self):
        '''走 GtkButton::clicked（真实鼠标点击的主通路）。'''
        button = self._first_main_child().get_child()
        button.emit('clicked')

    def _flowbox_activate_first_main_symbol(self):
        '''走 FlowBox::child-activated（键盘 Space/Enter 的通路）。'''
        view = self._main_view()
        view.emit('child-activated', view.get_first_child())

    def _recent_children(self):
        children = list()
        child = self.page.view.symbols_view_recent.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        return children

    # --- 1. 插入次数 --------------------------------------------------

    def test_single_activation_inserts_exactly_once(self):
        self._activate_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA])

    def test_repeated_activation_inserts_once_per_click(self):
        # 两次真实点击不可能落在同一个 10ms 去重窗里，这里按人类节奏间隔。
        for _ in range(5):
            self._activate_first_main_symbol()
            time.sleep(0.012)
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA] * 5)

    def test_mouse_click_inserts_even_when_flowbox_drops_the_activation(self):
        '''回归：指针在按下与松手之间漂移超过 gtk-dnd-drag-threshold（8px）时，
        GtkGestureClick 发 stopped，GtkFlowBox 把 active_child 置 NULL，于是
        child-activated 根本不发——原实现据此判「没点」，点击被静默吞掉。
        GtkButton 只看松手点在不在按钮上，所以 clicked 照样发。'''
        self._click_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA])

    def test_clean_click_inserts_once_not_twice(self):
        # 干净的点击两条通路都会来（clicked 先、child-activated 后），只能插一次。
        self._click_first_main_symbol()
        self._flowbox_activate_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA])

    def test_keyboard_activation_still_inserts(self):
        # 键盘走 FlowBox，没有 clicked 参与。
        self._flowbox_activate_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA])

    def test_two_fast_but_distinct_clicks_both_insert(self):
        self._click_first_main_symbol()
        time.sleep(0.012)
        self._click_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_ALPHA] * 2)

    def test_activation_without_document_is_ignored(self):
        self.workspace.active_document = None
        self._activate_first_main_symbol()
        self.assertEqual(self.workspace.actions.inserted, list())

    def test_activation_without_symbol_data_is_ignored(self):
        view = self._main_view()
        child = Gtk.FlowBoxChild()
        self.page.on_flowbox_activated(view, child, view)
        self.assertEqual(self.workspace.actions.inserted, list())

    # --- 2. 最近列表 --------------------------------------------------

    def test_recent_is_recorded_on_idle(self):
        self._activate_first_main_symbol()
        self.assertNotIn(('greek_letters', GREEK_ALPHA), self.document.recent_symbols)
        _pump()
        # recent 列表是「旧 → 新」排列（UI 里由 update_recent_widget 倒序插入），
        # 最新一次使用落在末尾；超限裁剪也是丢 self.recent[0]。
        self.assertEqual(self.document.recent_symbols[-1],
                         ('greek_letters', GREEK_ALPHA))

    def test_burst_of_identical_clicks_is_collapsed(self):
        for _ in range(4):
            self._activate_first_main_symbol()
        _pump()
        commands = [entry[1] for entry in self.document.recent_symbols]
        self.assertEqual(commands.count(GREEK_ALPHA), 1)
        self.assertEqual(self.document.recent_symbols[-1],
                         ('greek_letters', GREEK_ALPHA))

    def test_recent_entries_are_normalized_to_tuples(self):
        # 状态文件里是 JSON 数组，读回来是 list；不归一化就永远去重/删除失败。
        self.assertTrue(all(isinstance(entry, tuple)
                            for entry in self.document.recent_symbols))
        self.assertTrue(all(isinstance(entry, tuple)
                            for entry in self.page.favorites))

    def test_recent_entry_stays_within_limit(self):
        for index in range(25):
            self.page.add_recent_symbol(('greek_letters', '\\cmd%d' % index))
        self.assertLessEqual(len(self.document.recent_symbols), 20)

    # --- 3. 焦点 ------------------------------------------------------

    def test_focus_returns_to_editor_after_insert(self):
        # 模拟「点过侧栏按钮后焦点曾落在侧栏」的情形。
        self.page.view.search_button.grab_focus()
        _pump()
        self._activate_first_main_symbol()
        _pump()
        self.assertIs(self.window.get_focus(), self.source_view)

    def test_focus_is_left_alone_while_searching(self):
        self.page.view.search_button.set_active(True)
        self.page.view.search_entry.grab_focus()
        _pump()
        self._activate_first_main_symbol()
        _pump()
        # 焦点可以落在 SearchEntry 内部的 Gtk.Text 上，只要还在搜索框子树里。
        focus = self.window.get_focus()
        self.assertIsNot(focus, self.source_view)
        inside = False
        while focus is not None:
            if focus is self.page.view.search_entry:
                inside = True
                break
            focus = focus.get_parent()
        self.assertTrue(inside)

    # --- 4. 弹出层回收 ------------------------------------------------

    def test_removing_recent_entry_releases_popovers(self):
        child = self._recent_children()[0]
        button = child.get_child()
        popover = Gtk.Popover()
        popover.set_child(Gtk.Label(label='preview'))
        popover.set_parent(button)
        button._hover_popover = popover
        popover.popup()
        _pump()
        self.assertTrue(popover.get_mapped())

        self.page.remove_recent_symbol(('greek_letters', GREEK_BETA))
        _pump()

        # 先摘弹层再销毁按钮：popover 必须已经 popdown + unparent，
        # 否则 popup 表面会留在原地继续吃掉点击。
        self.assertIsNone(popover.get_parent())
        self.assertFalse(popover.get_visible())
        self.assertEqual(len(self.page.recent_details), 0)

    def test_recent_button_click_inserts_once(self):
        child = self._recent_children()[0]
        button = child.get_child()
        # 鼠标：clicked，随后 FlowBox 也可能来一次 child-activated。
        button.emit('clicked')
        self.page.on_recent_activated(self.page.view.symbols_view_recent, child)
        self.assertEqual(self.workspace.actions.inserted, [GREEK_BETA])

    def test_recent_activation_defers_child_rebuild(self):
        child = self._recent_children()[0]
        flowbox = self.page.view.symbols_view_recent
        self.page.on_recent_activated(flowbox, child)
        # 激活分发栈上不能已经把这个 child 摘掉。
        self.assertIs(child.get_parent(), flowbox)
        _pump()
        self.assertEqual(self.workspace.actions.inserted, [GREEK_BETA])
        self.assertEqual(self.document.recent_symbols[-1],
                         ('greek_letters', GREEK_BETA))

    # --- 5. 收藏 ------------------------------------------------------

    def test_favorite_toggle_removes_list_shaped_entry(self):
        self.page.toggle_favorite_symbol('greek_letters', GREEK_ALPHA)
        _pump()
        stored = self.settings.data['app_favorite_symbols']['symbols']
        self.assertNotIn(GREEK_ALPHA, [entry[1] for entry in stored])
        self.assertFalse(self.page.is_favorite_symbol('greek_letters', GREEK_ALPHA))

        self.page.toggle_favorite_symbol('greek_letters', GREEK_ALPHA)
        _pump()
        stored = self.settings.data['app_favorite_symbols']['symbols']
        self.assertIn(GREEK_ALPHA, [entry[1] for entry in stored])

    def test_favorite_group_hidden_when_last_favorite_removed(self):
        self.page.remove_favorite_symbol(('greek_letters', GREEK_ALPHA))
        self.page.remove_favorite_symbol(('arrows', '\\rightarrow'))
        self.assertFalse(self.page.view.favorites_group.get_visible())

    # --- 6. 搜索 ------------------------------------------------------

    def test_clearing_search_restores_recent_and_favorites(self):
        entry = self.page.view.search_entry
        labels = self.page.view.labels
        entry.set_text('zzzz-no-such-symbol')
        self.page.filter_sections()
        self.assertFalse(labels[0].get_visible())
        self.assertFalse(labels[1].get_visible())

        entry.set_text('')
        self.page.filter_sections()
        self.assertTrue(labels[0].get_visible())
        self.assertTrue(labels[1].get_visible())


if __name__ == '__main__':
    unittest.main()
