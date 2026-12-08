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

'''窄窗抽屉：动态折叠阈值、左侧让位、左栏限宽、右栏返回按钮。

折叠阈值不是固定像素，而是三栏平铺所需的最小总宽（左栏 toolbar
最小宽 + 编辑器列 EDITOR_MIN_WIDTH + 右栏 toolbar 最小宽），由
workspace_viewgtk._refresh_adaptive_widths 实测后写回 breakpoint 的
condition；breakpoint 只折叠右侧预览/帮助。左侧栏更积极：右侧内联时
若保留左侧会把编辑器压到低于 WINDOW_MIN_WIDTH，左侧先折叠为覆盖抽屉
（left_sidebar_should_collapse / _update_left_collapse），抽屉限宽
SIDEBAR_NARROW_MAX_WIDTH 由这里设置，抽屉外留出可点击区域。

右栏预览/帮助保留全宽抽屉（表格/PDF 需要空间），在两个面板工具栏行首
各放一个返回按钮（预览页位于页码控件左侧）；内联时其 `min-sidebar-width`
按含窗口按钮/返回按钮的实测最小宽兜底，不会被 fraction 压窄裁切。

窄窗下两个标题栏侧栏开关还必须是单击动作：折叠时按钮恒为未按下，
点击开/关覆盖抽屉，不把「抽屉展开」表达成 toggle 的持久按下态。
右侧折叠是全局窄窗：进入时快照宽窗显隐与左栏页，期间的面板变化不写
window_state，展开后按快照恢复——宽窗里没开过的侧栏不会因为窄窗里
看过一眼就在恢复宽窗后自动打开。左侧单独让位折叠不触发快照，但同样
只冻结侧栏一侧的偏好（右侧内联开关照常持久化），右栏关闭后按当前偏好
恢复内联。

例外是「窄窗里打开的左侧抽屉」：它在窗口变宽到可平铺时应保持打开并
直接转成内联（`left_keeps_open` / `_left_drawer_is_open`），不能被
快照里的「宽窗关着」按掉——否则会出现又消失一下。两个 split 都设了
`pin-sidebar`，Adw 不会在展开时自动 show-sidebar；显隐完全由 presenter
控制，`_apply_snapshot_visibility_immediately` 再按快照兜底隐藏。

视图层只暴露按钮外观与显隐开关；显示时机由
workspace_viewgtk._sync_preview_back_buttons 按 collapsed（以及右侧面板
是否仍挂在 stack 的当前页）计算，需要完整主窗口，不在本用例内构造。

无显示环境时 GTK 用例整体跳过（同 tests/python 下其它 GTK 视图用例）。
'''

import builtins
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

builtins._ = getattr(builtins, '_', lambda message: message)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.widgets.panel_back_button import create_panel_back_button

WORKSPACE_VIEW = REPO / 'setzer/workspace/workspace_viewgtk.py'
SIDEBAR_VIEW = REPO / 'setzer/workspace/sidebar/sidebar_viewgtk.py'
WORKSPACE_CONTROLLER = REPO / 'setzer/workspace/workspace_controller.py'
WORKSPACE_PRESENTER = REPO / 'setzer/workspace/workspace_presenter.py'
SHORTCUT_ACCELS = REPO / 'setzer/keyboard_shortcuts/shortcut_accels.py'
WORKSPACE_ACTIONS = REPO / 'setzer/workspace/actions/actions.py'


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class TestPanelBackButton(unittest.TestCase):

    def test_defaults_hidden_with_reused_back_label(self):
        button = create_panel_back_button()
        self.assertEqual(button.get_icon_name(), 'go-previous-symbolic')
        self.assertTrue(button.has_css_class('flat'))
        self.assertFalse(button.get_visible())
        # tooltip 与无障碍名共用既有 'Back' msgid，不新增翻译条目。
        self.assertEqual(button.get_tooltip_text(), 'Back')


class TestNarrowDrawerExits(unittest.TestCase):

    def test_left_drawer_width_is_capped_when_collapsed(self):
        '''左栏靠限宽 + 点击外部退出，不再装返回按钮。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn(
            'self.sidebar_split.set_max_sidebar_width(', source)
        self.assertIn('SIDEBAR_NARROW_MAX_WIDTH', source)
        self.assertNotIn('set_back_buttons_visible', source)
        self.assertNotIn('back_buttons', SIDEBAR_VIEW.read_text(encoding='utf-8'))

    def test_left_yields_to_overlay_more_eagerly_than_right(self):
        '''右侧内联时左侧先让位；折叠状态不再由 breakpoint 统一设置。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('left_sidebar_should_collapse(', source)
        self.assertIn('def _update_left_collapse(', source)
        self.assertIn('def _schedule_left_collapse(', source)
        # 左侧 collapsed 若仍挂在 breakpoint 上，会覆盖动态让位结果。
        start = source.index('def _build_narrow_breakpoint(')
        end = source.index('def _update_narrow_breakpoint(', start)
        block = source[start:end]
        self.assertNotIn("self.sidebar_split, 'collapsed'", block)
        self.assertNotIn("'max-sidebar-width'", block)

    def test_preview_pane_has_hard_inline_minimum(self):
        '''右栏内联时用 min-sidebar-width 兜底，不允许被 fraction 压窄。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('set_sidebar_width_unit(Adw.LengthUnit.PX)', source)
        self.assertIn('set_min_sidebar_width(', source)

    def test_collapse_threshold_is_measured_not_hardcoded(self):
        '''阈值 = 三栏最小宽之和，实测后写回 breakpoint condition。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('narrow_layout_threshold(', source)
        self.assertIn('self.narrow_breakpoint.set_condition(', source)
        self.assertIn('_update_narrow_breakpoint(', source)
        # 返回按钮 / 窗口按钮随折叠显隐，右栏阈值必须按与状态无关的最坏
        # 情况计算，否则阈值本身会随折叠状态变化而在边界抖动。
        self.assertIn('_measure_panel_threshold_width(', source)
        # 折叠前后工具栏可见按钮不同，实测阈值有几像素差；用死区避免在
        # 边界上反复折叠/展开（右栏闪一下）。
        self.assertIn('abs(max_width - self._narrow_breakpoint_width) < 16',
                      source)
        # 左侧动态让位同样留死区。
        self.assertIn('probe_width', source)

    def test_preview_and_help_get_leading_back_buttons(self):
        '''右栏保留全宽抽屉，两个面板都在工具栏最左端退出。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn(
            'self.preview_panel.toolbar.prepend(self.preview_back_button)',
            source)
        self.assertIn(
            'self.help_panel.toolbar.prepend(self.help_back_button)',
            source)
        controller = WORKSPACE_CONTROLLER.read_text(encoding='utf-8')
        self.assertIn(
            "self.main_window.preview_back_button.connect('clicked'", controller)
        self.assertIn(
            "self.main_window.help_back_button.connect('clicked'", controller)

    def test_window_has_min_width_floor(self):
        '''整窗有最小总宽度，折叠成单栏后编辑器不会被压到裁切。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('set_size_request(WINDOW_MIN_WIDTH, 550)', source)
        self.assertIn('WINDOW_MIN_WIDTH', source)

    def test_narrow_toggles_are_momentary_and_unpressed(self):
        '''窄窗侧栏按钮是单击动作：开/关抽屉用抽屉显隐判断，按钮不保留按下。'''
        controller = WORKSPACE_CONTROLLER.read_text(encoding='utf-8')
        self.assertIn('def _toggle_narrow_sidebar(', controller)
        self.assertIn('def _toggle_narrow_preview_help(', controller)
        self.assertIn('def _reset_toggle_active(', controller)
        # 只按 split 的真实显隐判断，不能被强制熄灭的按钮状态带偏。
        self.assertIn('if split.get_collapsed():', controller)
        self.assertIn('if split.get_show_sidebar():', controller)
        self.assertIn('toggle_button.set_active(False)', controller)
        # 运行时显隐同样走 animation_prefs（减弱动画偏好）。
        self.assertIn('animation_prefs.set_show_sidebar(split, True)', controller)

        presenter = WORKSPACE_PRESENTER.read_text(encoding='utf-8')
        self.assertIn("'notify::collapsed'", presenter)
        self.assertIn('def _sync_sidebar_toggle(', presenter)
        self.assertIn('def _on_split_collapsed_changed(', presenter)
        # 两个同步函数在折叠时都必须把按钮强制为未按下。
        preview_start = presenter.index('def _sync_preview_toggle(')
        sidebar_start = presenter.index('def _sync_sidebar_toggle(')
        collapse_start = presenter.index('def _on_split_collapsed_changed(')
        self.assertIn('get_collapsed()', presenter[preview_start:sidebar_start])
        self.assertIn('get_collapsed()', presenter[sidebar_start:collapse_start])

        # 页面快捷键在窄窗下不再借 toggle 状态推断，直接操作抽屉。
        accels = SHORTCUT_ACCELS.read_text(encoding='utf-8')
        self.assertGreaterEqual(accels.count('split.get_collapsed():'), 2)

        # Help 菜单 / F1 同样不能借 toggle 状态推断。
        actions = WORKSPACE_ACTIONS.read_text(encoding='utf-8')
        self.assertIn('split.get_collapsed():', actions)
        self.assertIn('animation_prefs.set_show_sidebar(split, True)', actions)

    def test_narrow_drawer_state_does_not_leak_into_wide_layout(self):
        '''窄窗抽屉是临时层：宽窗恢复进入前的显隐，且不写回偏好。'''
        presenter = WORKSPACE_PRESENTER.read_text(encoding='utf-8')
        self.assertIn('self._pre_narrow_state', presenter)
        self.assertIn('def _enter_narrow_mode(', presenter)
        self.assertIn('def _leave_narrow_mode_if_expanded(', presenter)
        self.assertIn('set_pane_state_transient(True)', presenter)
        self.assertIn('set_pane_state_transient(False)', presenter)
        # 左侧单独让位折叠时只冻结侧栏偏好；右侧内联开关仍正常持久化。
        self.assertIn("set_pane_state_transient(True, side='sidebar')", presenter)
        self.assertIn("set_pane_state_transient(False, side='sidebar')", presenter)
        # Adw 展开分栏不再自动 show-sidebar（pin）；同一调用栈仍按快照兜底。
        self.assertIn('def _apply_snapshot_visibility_immediately(', presenter)
        self.assertIn('_apply_snapshot_visibility_immediately()', presenter)
        # 窄窗里用户打开的左侧抽屉继续打开，随窗口变宽直接转内联，
        # 不能被「宽窗关着」的快照按掉。
        self.assertIn('left_keeps_open', presenter)
        self.assertIn('_left_drawer_is_open', presenter)
        # pin-sidebar 后折叠需补瞬时隐藏，避免覆盖态先露一帧再滑出。
        self.assertIn('set_show_sidebar_immediately(', presenter)
        workspace_view = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('self.preview_split.set_pin_sidebar(True)',
                      workspace_view)
        self.assertIn('self.sidebar_split.set_pin_sidebar(True)',
                      workspace_view)

        workspace = (REPO / 'setzer/workspace/workspace.py').read_text(
            encoding='utf-8')
        self.assertIn('def set_pane_state_transient(', workspace)
        self.assertIn('def _persist_pane_state(', workspace)
        # 左右两侧分别冻结：左侧让位折叠不应影响右侧内联开关的持久化。
        self.assertIn("'sidebar': False, 'preview': False", workspace)
        self.assertIn('side in self._pane_state_transient', workspace)
        self.assertIn("'preview' if item in ('show_preview', 'show_help')", workspace)
        for item in ('show_preview', 'show_help', 'show_symbols',
                     'show_document_structure', 'show_ai_agent', 'show_git',
                     'sidebar_page'):
            self.assertIn("_persist_pane_state('%s'" % item, workspace)
            self.assertNotIn(
                "settings.set_value('window_state', '%s'" % item, workspace)


if __name__ == '__main__':
    unittest.main()