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

'''帮助的落位：独立资料窗口，不是右栏的一页。

右栏的三个档位（PDF / TikZ / Diff）都是**当前文档的投影**——同一份源码、
随文档切换、按文档存状态；而 LaTeX2e 手册与当前文档毫无关系。把它塞进
同一个分段控件既在概念上撒谎，也有两个真实缺陷：查手册会顶掉正在看的
预览；帮助显隐跟着文档走（没有 LaTeX 文档时 F1 直接失效）。

本用例锁住这次拆分的几个前提，防止「再放回右栏」的回归：

- 右栏只剩预览：单面板 overlay，没有 preview/help 的 stack，分段控件
  只有 pdf/snippet/diff 三档；
- 帮助窗口：单例懒创建、关窗只隐藏、Ctrl+F 靠窗口内自己的快捷键控制器；
- 帮助入口与文档无关：show-help 常驻启用，且支持定位到某一页；
- 帮助显隐不再持久化（没有 window_state.show_help）；
- 光标处速查走同一条手册索引，但打开的是窗口里的那一页。

全部为源码/纯数据断言，不构造 GTK 控件，可在 headless 直接跑。
'''

import os
from pathlib import Path
import unittest

from setzer.settings.settings import Settings


REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))


def source(*parts):
    return REPO.joinpath(*parts).read_text(encoding='utf-8')


class PreviewSidebarHoldsOnlyPreview(unittest.TestCase):

    def setUp(self):
        self.view = source('setzer/workspace/workspace_viewgtk.py')

    def test_right_sidebar_overlay_has_a_single_panel(self):
        self.assertIn('self.preview_sidebar_overlay.set_child(self.preview_panel)',
                      self.view)
        self.assertNotIn('preview_help_stack', self.view)
        self.assertNotIn('help_panel', self.view)
        self.assertNotIn('help_back_button', self.view)

    def test_mode_switch_has_three_toggles(self):
        panel = source('setzer/workspace/preview_panel/preview_panel_viewgtk.py')
        self.assertEqual(panel.count('self.mode_switch.add('), 3)
        self.assertNotIn('help_toggle', panel)
        for name in ("name='pdf'", "name='snippet'", "name='diff'"):
            self.assertIn(name, panel)

    def test_help_panel_is_a_bare_view(self):
        '''帮助视图不再自带工具栏/窗口按钮：都由 HelpWindow 摆进标题栏。'''
        help_view = source('setzer/workspace/help_panel/help_panel_viewgtk.py')
        # 用「代码形态」而不是裸单词断言：docstring 里仍会提到这些名字
        # （解释为什么不再内嵌工具栏），断言单词会把说明文字一起命中。
        for symbol in ("add_css_class('sidebar-toolbar')", 'self.toolbar',
                       'self.mode_switch', 'self.build_log_host',
                       'self.help_toggle', 'self.diff_toggle'):
            self.assertNotIn(symbol, help_view)
        # 导航与搜索按钮仍由视图创建，但无父、由窗口收养。
        for symbol in ('self.home_button', 'self.search_button',
                       'self.js_info_button'):
            self.assertIn(symbol, help_view)


class HelpWindowLifecycle(unittest.TestCase):

    def setUp(self):
        self.window = source('setzer/workspace/help_window/help_window.py')
        self.workspace = source('setzer/workspace/workspace.py')

    def test_window_is_a_singleton_that_hides_instead_of_dying(self):
        self.assertIn('class HelpWindow(Adw.Window)', self.window)
        self.assertIn('if self.help_window is None:', self.workspace)
        self.assertIn("self.connect('close-request', self._on_close_request)",
                      self.window)
        self.assertIn('self.set_visible(False)\n        return True', self.window)
        self.assertIn('def close_help_window(', self.workspace)

    def test_search_shortcut_is_local_to_the_window(self):
        # application accel 不会进入独立顶层窗口，Ctrl+F 必须窗口内自建。
        self.assertIn('Gtk.ShortcutScope.GLOBAL', self.window)
        self.assertIn("'<Control>f'", self.window)
        self.assertIn('def focus_search(', self.window)
        self.assertIn('def open_page(', self.window)

    def test_open_help_window_can_target_a_page(self):
        block_start = self.workspace.index('def open_help_window(')
        block_end = self.workspace.index('def is_help_window_open(', block_start)
        block = self.workspace[block_start:block_end]
        self.assertIn('def open_help_window(self, page=None):', block)
        # 首次打开交给构造函数（只加载一次），已打开时才换页。
        self.assertIn('help_window.HelpWindow(self, page)', block)
        self.assertIn('elif page:', block)
        self.assertIn('self.help_window.open_page(page)', block)
        # 构造时先落初始页再 attach：否则 presenter 先载首页、再跳页。
        window = source('setzer/workspace/help_window/help_window.py')
        self.assertIn('def __init__(self, workspace, page=None):', window)
        attach = window.index('workspace.help_panel.attach_view(self.view)')
        self.assertLess(window.index('self.workspace.help_panel.set_uri('), attach)

    def test_help_visibility_is_not_persisted(self):
        settings = Settings.__new__(Settings)
        settings.defaults = {}
        settings.set_defaults()
        self.assertNotIn('show_help', settings.defaults['window_state'])
        self.assertNotIn('show_help', self.workspace)

    def test_quit_save_does_not_write_help_visibility(self):
        '''退出保存曾残留 window_state.show_help 写回：
        键已随帮助拆出右栏删除，Workspace 也没有该属性，关窗时直接
        AttributeError——窗口关不掉。这里锁住 setzer.in 的 save_window_state。'''
        entry = source('setzer.in')
        start = entry.index('def save_window_state(')
        end = entry.index('def on_window_close(', start)
        # 注释里可以提这个名字（解释为什么不再写），只看真正的代码行。
        block = '\n'.join(
            line for line in entry[start:end].splitlines()
            if not line.lstrip().startswith('#'))
        self.assertNotIn('show_help', block)
        self.assertNotIn('workspace.show_help', block)


class HelpEntryPoints(unittest.TestCase):

    def setUp(self):
        self.actions = source('setzer/workspace/actions/actions.py')

    def test_help_action_needs_no_document(self):
        self.assertIn("self.add_action('show-help', self.show_help)",
                      self.actions)
        self.assertIn("self.actions['show-help'].set_enabled(True)", self.actions)

    def test_command_help_is_gated_on_a_latex_document(self):
        # 索引是 LaTeX2e 的：Typst 文档下查出来只会给错页。
        self.assertIn("self.add_action('command-help', self.show_command_help)",
                      self.actions)
        self.assertIn("self.actions['command-help'].set_enabled("
                      "document_active_is_latex)", self.actions)

    def test_command_help_shortcut_is_registered_and_documented(self):
        accels = source('setzer/keyboard_shortcuts/shortcut_accels.py')
        self.assertIn("'command_help': 'win.command-help',", accels)

        settings = Settings.__new__(Settings)
        settings.defaults = {}
        settings.set_defaults()
        self.assertEqual(
            settings.defaults['keyboard_shortcuts']['command_help'],
            '<Shift>F1')

        page = source('setzer/dialogs/preferences/pages/page_shortcuts.py')
        self.assertIn("'command_help',", page)
        self.assertIn("'command_help': _('Command Help at Cursor')", page)
        dialog = source('setzer/dialogs/keyboard_shortcuts/keyboard_shortcuts.py')
        self.assertIn("shortcuts.get('command_help', '<Shift>F1')", dialog)


class CommandPeekSource(unittest.TestCase):

    def setUp(self):
        self.peek = source('setzer/document/command_peek/command_peek.py')

    def test_peek_reuses_the_help_index_and_opens_the_window(self):
        # 先按名字精确找页，找不到才退回模糊搜索结果的头一条。
        self.assertIn('help_panel.find_page(name)', self.peek)
        self.assertIn('help_panel.search_pages(name, limit=1)', self.peek)
        self.assertIn('self.workspace.open_help_window(uri_ending)', self.peek)

    def test_peek_anchors_on_the_source_view(self):
        # popover 挂在源码视图上，pointing 必须是**控件坐标**：get_iter_location
        # 给的是缓冲坐标（不含滚动量），直接塞进去会让弹窗在滚动后指错位置
        # （gtk-pitfalls §4.4）。换算走 helpers/text_view_geometry。
        self.assertIn('popover.set_parent(source_view)', self.peek)
        self.assertIn('set_pointing_to(iter_widget_rect(source_view, insert))',
                      self.peek)
        self.assertNotIn('set_pointing_to(source_view.get_iter_location',
                         self.peek)
        # 瞬态速查：滚动/编辑即收起，不做逐帧重锚。
        self.assertIn("buffer.connect('changed'", self.peek)
        self.assertIn("'value-changed'", self.peek)

    def test_peek_resolves_only_the_current_line(self):
        # 扫描整份缓冲会把一次按键变成 O(文件大小)。
        self.assertIn('line_start.set_line_offset(0)', self.peek)
        self.assertIn('command_at_offset(line, insert.get_line_offset())',
                      self.peek)

    def test_typing_focus_returns_to_the_editor(self):
        self.assertIn('source_view.grab_focus()', self.peek)


if __name__ == '__main__':
    unittest.main()
