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
condition；breakpoint 只折叠右侧预览。左侧栏更积极：右侧内联时
若保留左侧会把编辑器压到低于 WINDOW_MIN_WIDTH，左侧先折叠为覆盖抽屉
（left_sidebar_should_collapse / _update_left_collapse），抽屉限宽
SIDEBAR_NARROW_MAX_WIDTH 由这里设置，抽屉外留出可点击区域。

右栏预览保留全宽抽屉（PDF 需要空间），在面板工具栏行首放一个返回按钮
（位于页码控件左侧）；内联时其 `min-sidebar-width` 按含窗口按钮/返回
按钮的实测最小宽兜底，不会被 fraction 压窄裁切。帮助已移出右栏（独立
资料窗口，见 help_window），因此这里只校验预览一条路径。

窄窗下两个标题栏侧栏开关还必须是单击动作：折叠时按钮恒为未按下，
点击开/关覆盖抽屉，不把「抽屉展开」表达成 toggle 的持久按下态。
右侧折叠是全局窄窗：进入时快照宽窗预览显隐，期间的预览变化
不写 window_state，展开后按快照恢复（PDF 优先让位给编辑器）。

左侧栏不参与快照：它的开/关就是普通开关状态。折叠只把内联换成覆盖，
原来开着的继续显示、关着的保持隐藏；用户在覆盖态点外部/Esc 收起后，
`notify::show-sidebar` 会把关闭意图同步回 workspace，窗口再拉宽也不会
重新出现。两个 split 都设了 `pin-sidebar`，Adw 不会在展开时自动
show-sidebar；显隐完全由 presenter 控制。

视图层只暴露按钮外观与显隐开关；显示时机由
workspace_viewgtk._sync_preview_back_buttons 按 collapsed（以及右侧面板
是否仍挂在 stack 的当前页）计算，需要完整主窗口，不在本用例内构造。

无显示环境时 GTK 用例整体跳过（同 tests/python 下其它 GTK 视图用例）。
'''

import builtins
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

builtins._ = getattr(builtins, '_', lambda message: message)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.widgets.panel_back_button import create_panel_back_button
    from setzer.workspace.workspace_presenter import WorkspacePresenter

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

    def test_preview_gets_leading_back_button(self):
        '''右栏保留全宽抽屉，预览面板在工具栏最左端退出。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn(
            'self.preview_panel.toolbar.prepend(self.preview_back_button)',
            source)
        # 帮助不再是右栏的一页，右栏里不应再出现第二个返回按钮。
        self.assertNotIn('help_back_button', source)
        controller = WORKSPACE_CONTROLLER.read_text(encoding='utf-8')
        self.assertIn(
            "self.main_window.preview_back_button.connect('clicked'", controller)
        self.assertNotIn('help_back_button', controller)

    def test_window_has_min_width_floor(self):
        '''整窗有最小总宽度，折叠成单栏后编辑器不会被压到裁切。'''
        source = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn(
            'self.set_size_request(UIZoomManager.scale_px(WINDOW_MIN_WIDTH),',
            source)
        self.assertIn('WINDOW_MIN_WIDTH', source)

    def test_narrow_toggles_are_momentary_and_unpressed(self):
        '''窄窗侧栏按钮是单击动作：开/关抽屉用抽屉显隐判断，按钮不保留按下。'''
        controller = WORKSPACE_CONTROLLER.read_text(encoding='utf-8')
        self.assertIn('def _toggle_narrow_sidebar(', controller)
        self.assertIn('def _toggle_narrow_preview(', controller)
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
        self.assertGreaterEqual(accels.count('split.get_collapsed():'), 1)

        # Help 不再借分栏状态推断：F1 / 菜单项直接开独立资料窗口，与
        # 抽屉是否展开无关，也不该再走「预览还是帮助」的二选一入口。
        actions = WORKSPACE_ACTIONS.read_text(encoding='utf-8')
        self.assertIn('self.workspace.open_help_window()', actions)
        self.assertNotIn('set_show_preview_or_help', actions)

    def test_left_drawer_stays_open_when_collapsing(self):
        '''宽窗开着的左侧栏变窄折叠时继续以覆盖抽屉显示，不先收起。'''
        presenter = WORKSPACE_PRESENTER.read_text(encoding='utf-8')
        start = presenter.index('def _on_sidebar_split_collapsed_changed(')
        end = presenter.index('def _on_sidebar_shown_changed(', start)
        block = presenter[start:end]
        # 只有折叠前本来就关闭的侧栏才补瞬时隐藏；开着的沿用原状态。
        self.assertIn('if not self._left_drawer_is_open():', block)
        self.assertIn('animation_prefs.set_show_sidebar_immediately(split, False)',
                      block)

    def test_left_drawer_user_close_is_remembered(self):
        '''窄窗里点外部收起左侧抽屉要写回 workspace，拉宽后不再出现。'''
        presenter = WORKSPACE_PRESENTER.read_text(encoding='utf-8')
        start = presenter.index('def _on_sidebar_shown_changed(')
        end = presenter.index('def _enter_narrow_mode(', start)
        block = presenter[start:end]
        self.assertIn("getattr(split, '_setzer_syncing_visibility', False)",
                      block)
        self.assertIn('if not split.get_collapsed():', block)
        self.assertIn('self.workspace.set_show_sidebar(split.get_show_sidebar())',
                      block)
        # 左侧不再按快照恢复：快照只保留右侧预览一项。
        self.assertNotIn('left_keeps_open', presenter)
        self.assertIn('self._pre_narrow_state = bool(self.workspace.show_preview)',
                      presenter)

    def test_narrow_drawer_state_does_not_leak_into_wide_layout(self):
        '''右侧窄窗抽屉是临时层：宽窗恢复进入前的显隐，且不写回偏好。

        左侧栏相反：开/关按普通开关语义保留，不进入窄窗快照。
        '''
        presenter = WORKSPACE_PRESENTER.read_text(encoding='utf-8')
        self.assertIn('self._pre_narrow_state', presenter)
        self.assertIn('def _enter_narrow_mode(', presenter)
        self.assertIn('def _leave_narrow_mode_if_expanded(', presenter)
        self.assertIn("set_pane_state_transient(True, side='preview')", presenter)
        self.assertIn("set_pane_state_transient(False, side='preview')", presenter)
        # 左侧不再冻结偏好：它的关/开要像普通开关一样落盘并在拉宽后保留。
        self.assertNotIn("side='sidebar'", presenter)
        # Adw 展开分栏不再自动 show-sidebar（pin）；同一调用栈仍按快照兜底。
        self.assertIn('def _apply_snapshot_visibility_immediately(', presenter)
        self.assertIn('_apply_snapshot_visibility_immediately()', presenter)
        self.assertIn('_left_drawer_is_open', presenter)
        # pin-sidebar 后程序化折叠/收起需补瞬时显隐；animation_prefs 打标，
        # 与用户点外部/Esc 区分。
        self.assertIn('set_show_sidebar_immediately(', presenter)
        animation = (REPO / 'setzer/helpers/animation_prefs.py').read_text(
            encoding='utf-8')
        self.assertIn('_setzer_syncing_visibility', animation)
        workspace_view = WORKSPACE_VIEW.read_text(encoding='utf-8')
        self.assertIn('self.preview_split.set_pin_sidebar(True)',
                      workspace_view)
        self.assertIn('self.sidebar_split.set_pin_sidebar(True)',
                      workspace_view)

        workspace = (REPO / 'setzer/workspace/workspace.py').read_text(
            encoding='utf-8')
        self.assertIn('def set_pane_state_transient(', workspace)
        self.assertIn('def _persist_pane_state(', workspace)
        # 左右两侧分别冻结：窄窗期间只冻结预览一侧。
        self.assertIn("'sidebar': False, 'preview': False", workspace)
        self.assertIn('side in self._pane_state_transient', workspace)
        self.assertIn("side = 'preview' if item == 'show_preview' else 'sidebar'",
                      workspace)
        # show_help 已随帮助窗口一起离开分栏体系：不再有持久化键。
        self.assertNotIn('show_help', workspace)
        for item in ('show_preview', 'show_symbols',
                     'show_document_structure', 'show_ai_agent', 'show_git',
                     'show_collab', 'sidebar_page'):
            self.assertIn("_persist_pane_state('%s'" % item, workspace)
            self.assertNotIn(
                "settings.set_value('window_state', '%s'" % item, workspace)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class TestLeftDrawerStateMachine(unittest.TestCase):
    '''左侧栏开/关是普通开关状态：折叠只换内联/覆盖形态，不改变意图。'''

    class _Toggle:
        def __init__(self):
            self.active = False
            self._setzer_syncing = False

        def get_active(self):
            return self.active

        def set_active(self, active):
            self.active = bool(active)

    class _Workspace:
        def __init__(self):
            self.show_symbols = True
            self.show_document_structure = False
            self.show_ai_agent = False
            self.show_git = False
            self.show_collab = False
            self.show_preview = True
            self.sidebar_calls = []
            self._document = type(
                'DocumentStub', (), {'is_buildable_document': lambda self: True})()

        def get_active_document(self):
            return self._document

        def set_show_sidebar(self, show):
            self.sidebar_calls.append(bool(show))
            self.show_symbols = bool(show)
            self.show_document_structure = False
            self.show_ai_agent = False
            self.show_git = False
            self.show_collab = False

        def is_preview_presentation(self):
            return False

        def set_pane_state_transient(self, transient, side=None):
            pass

    def setUp(self):
        split = Adw.OverlaySplitView()
        split.set_pin_sidebar(True)
        split.set_sidebar(Gtk.Label(label='sidebar'))
        split.set_content(Gtk.Label(label='content'))
        split.set_show_sidebar(True)
        self.split = split
        self.workspace = self._Workspace()
        self.toggle = self._Toggle()
        headerbar = type('HeaderbarStub', (), {'sidebar_toggle': self.toggle})()
        main_window = type('MainWindowStub', (), {
            'sidebar_split': split, 'headerbar': headerbar})()
        presenter = WorkspacePresenter.__new__(WorkspacePresenter)
        presenter.main_window = main_window
        presenter.workspace = self.workspace
        presenter._pre_narrow_state = None
        presenter._restoring_pane_state = False
        presenter.update_preview_visibility = lambda *args, **kwargs: None
        split.connect('notify::show-sidebar', presenter._on_sidebar_shown_changed)
        self.presenter = presenter

    def test_collapse_keeps_open_drawer_visible(self):
        self.split.set_collapsed(True)
        self.presenter._on_sidebar_split_collapsed_changed()
        self.assertTrue(self.split.get_show_sidebar())
        self.assertFalse(self.toggle.get_active())

    def test_user_close_survives_widening(self):
        self.split.set_collapsed(True)
        self.presenter._on_sidebar_split_collapsed_changed()
        # 点外部 / Esc 由 Adw 直接改 show-sidebar，不经过 workspace。
        self.split.set_show_sidebar(False)
        self.assertEqual(self.workspace.sidebar_calls, [False])
        self.assertFalse(self.workspace.show_symbols)
        self.split.set_collapsed(False)
        self.presenter._on_sidebar_split_collapsed_changed()
        self.assertFalse(self.split.get_show_sidebar())
        self.assertFalse(self.toggle.get_active())

    def test_opening_drawer_in_narrow_layout_is_remembered(self):
        self.split.set_collapsed(True)
        self.presenter._on_sidebar_split_collapsed_changed()
        self.split.set_show_sidebar(False)
        # 边缘滑动 / 程序化重新打开也要同步成普通的打开状态。
        self.split.set_show_sidebar(True)
        self.assertEqual(self.workspace.sidebar_calls, [False, True])
        self.assertTrue(self.workspace.show_symbols)

    def test_automatic_paths_keep_open_drawer_open(self):
        '''切文档等自动路径不把已打开的抽屉悄悄收起。'''
        self.split.set_collapsed(True)
        self.presenter._on_sidebar_split_collapsed_changed()
        self.presenter.update_sidebar_visibility(False)
        self.assertTrue(self.split.get_show_sidebar())

    def test_automatic_paths_do_not_open_closed_drawer(self):
        '''偏好为开但抽屉当前关着时，自动路径仍不应把它弹开。'''
        self.split.set_collapsed(True)
        self.split.set_show_sidebar(False)
        self.workspace.show_symbols = True
        self.presenter.update_sidebar_visibility(False)
        self.assertFalse(self.split.get_show_sidebar())


if __name__ == '__main__':
    unittest.main()
