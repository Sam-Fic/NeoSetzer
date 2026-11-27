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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Agent 终端卡片与标签行之间的段间距回归测试。

契约：卡片（.agent-terminal-card）顶边距标签行（TabBar + 新建/弹出按钮）
底边必须有 sm 档 6px（--setzer-spacing-sm），空态占位卡片与单会话卡片
两条路径一致。

历史问题：标签条 tabbox 的上下 padding 被清零（tabbar.inline 规则）后，
卡片 margin-top 仍是 0，卡片顶边直接贴着「+」/弹出按钮下沿，标签行与
内容糊在一起。修复时把卡片 margin-top 设为 sm 档、横向 6px 保持不变。

无显示环境时整体跳过（守卫原因见 test_agent_terminal_tabs.py docstring）。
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
from gi.repository import Adw, Gdk, GLib, GObject, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

from setzer.helpers.observable import Observable

if gtk_ready:
    from setzer.ai_fix.agent_terminal_tabs import AgentTerminalTabs

# 与 style_gtk.css 的 --setzer-spacing-sm 同值（§2.2 间距标度）。
SPACING_SM = 6


class FakeSettings:
    def get_value(self, section, key):
        if key == 'ai_fix_active_tool':
            return 'pi'
        return None


class FakeSession(GObject.Object):
    __gsignals__ = {'state_changed': (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self, state='idle', cwd='/tmp/project'):
        super().__init__()
        self.settings = FakeSettings()
        self.state = state
        self.terminal = None
        self.session_cwd = cwd

    def end_session(self):
        self.state = 'idle'


class FakeSessions(Observable):
    def __init__(self, sessions):
        Observable.__init__(self)
        self.sessions = list(sessions)
        self.active = self.sessions[0] if self.sessions else None

    def set_active(self, session):
        self.active = session

    def remove(self, session):
        if session in self.sessions:
            self.sessions.remove(session)
            self.add_change_code('session_removed', session)

    def new_session(self):
        return None


def _load_app_css():
    '''把仓库里的 style_gtk.css 挂到显示上（与 workspace_viewgtk 同优先级）。'''
    path = os.path.join(REPO, 'data', 'resources', 'style_gtk.css')
    if not os.path.exists(path):
        return False
    provider = Gtk.CssProvider()
    provider.load_from_path(path)
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
    # provider 必须活到窗口销毁之后，挂成模块级引用。
    globals()['_app_css_provider'] = provider
    return True


def _find_card(widget):
    if widget.has_css_class('agent-terminal-card'):
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = _find_card(child)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def _find_tabbox(widget):
    if widget.get_css_name() == 'tabbox':
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = _find_tabbox(child)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class AgentTerminalCardSpacingTest(unittest.TestCase):

    def setUp(self):
        self.addCleanup(self._drop_window)
        self.window = None
        _load_app_css()

    def _drop_window(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None

    def _build(self, sessions):
        self.tabs = AgentTerminalTabs(FakeSessions(sessions))
        self.window = Adw.Window()
        self.window.set_default_size(320, 320)
        self.window.set_content(self.tabs)
        self.window.present()
        # 两次布局：首帧只分配一次，样式生效后的 margin 在第二次分配中体现。
        self._settle(120)

    def _settle(self, ms=100):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()

    def _gap(self, container):
        card = _find_card(container)
        self.assertIsNotNone(card, 'agent-terminal-card not found')
        ok_row, row = self.tabs.tab_row.compute_bounds(self.tabs)
        ok_card, box = card.compute_bounds(self.tabs)
        self.assertTrue(ok_row and ok_card, 'bounds unavailable')
        return box.get_y() - (row.get_y() + row.get_height())

    def test_agent_tabbox_has_no_vertical_padding(self):
        '''主编辑器标签条的 6px 底距不能外溢到 Agent 标签条。'''
        self._build([])
        tabbox = _find_tabbox(self.tabs.tab_bar)
        self.assertIsNotNone(tabbox, 'tabbox not found')
        padding = tabbox.get_style_context().get_padding()
        self.assertEqual((padding.top, padding.bottom), (0, 0))

    def test_empty_placeholder_card_has_sm_gap(self):
        self._build([])
        self.assertEqual(self._gap(self.tabs), SPACING_SM)

    def test_session_card_has_sm_gap(self):
        self._build([FakeSession()])
        self.assertEqual(self._gap(self.tabs), SPACING_SM)

    def test_card_keeps_horizontal_margin(self):
        '''横向 6px 是卡片族既有边距，本次只加上边距，不能顺手改掉。'''
        self._build([])
        card = _find_card(self.tabs)
        ok, box = card.compute_bounds(self.tabs)
        self.assertTrue(ok)
        ok_tabs, tabs_box = self.tabs.compute_bounds(self.tabs)
        self.assertTrue(ok_tabs)
        self.assertEqual(box.get_x(), tabs_box.get_width() - 6 - box.get_width())

    def test_card_bottom_margin_unchanged(self):
        self._build([])
        card = _find_card(self.tabs)
        ok, box = card.compute_bounds(self.tabs)
        self.assertTrue(ok)
        ok_tabs, tabs_box = self.tabs.compute_bounds(self.tabs)
        self.assertTrue(ok_tabs)
        self.assertEqual(box.get_y() + box.get_height(), tabs_box.get_height() - 6)


if __name__ == '__main__':
    unittest.main()
