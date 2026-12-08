#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''编辑器外围 UI 的最小宽度稳定性（无界面源码测试）。

选中文字时状态栏会显示「N lines selected」、搜索栏的「在选区中搜索」开关会
变为可用。这两处都会改变**编辑器列的最小宽度**；而 Adw.OverlaySplitView 给
侧栏分配宽度时用「总宽 − 内容最小宽」封顶，编辑器列最小宽度一变，预览侧栏
就被压窄，不再跟随设置里的占比——表现为选中文字时预览宽度跳变。

另外 GtkSearchBar 收起时只在竖直方向收起内部 Revealer，水平方向仍按整条
查找行的最小宽度参与布局（默认 1020px 窗口下会把 50% 的预览压到约 39%）。
故本文件锁住四条约束：

1. 状态栏标签使用 ellipsize：最小宽度固定为「…」，不随文本/可见性变化；
2. 搜索栏收起时隐藏整个控件，打开前再显示；
3. 「在选区中搜索」收进 ⋮ 菜单（Gio.Menu action），完全不参与查找行布局，
   灵敏度只用 set_enabled 控制、绝不用 set_visible；
4. 预览工具栏的失败提示可省略、缩放百分比宽度固定，避免文本变化经分栏
   最小宽度反馈到 PDF fit-to-width 缩放（issue #1）。
'''

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
STATUS_VIEW = ROOT / 'setzer/document/statusbar/statusbar_viewgtk.py'
SEARCH = ROOT / 'setzer/document/search/search.py'
SEARCH_VIEW = ROOT / 'setzer/document/search/search_viewgtk.py'
PREVIEW_PANEL_VIEW = ROOT / 'setzer/workspace/preview_panel/preview_panel_viewgtk.py'
HELP_PANEL_VIEW = ROOT / 'setzer/workspace/help_panel/help_panel_viewgtk.py'
SIDEBAR_VIEW = ROOT / 'setzer/workspace/sidebar/sidebar_viewgtk.py'
WORKSPACE_VIEW = ROOT / 'setzer/workspace/workspace_viewgtk.py'


class TestStatusBarMinWidth(unittest.TestCase):
    def setUp(self):
        self.body = STATUS_VIEW.read_text(encoding='utf-8')

    def test_pango_imported(self):
        self.assertIn('from gi.repository import Gtk, Pango', self.body)

    def test_all_labels_ellipsized(self):
        # info 组 7 个标签（循环内一次）+ 构建结果 + 选区行数
        self.assertGreaterEqual(
            self.body.count('set_ellipsize(Pango.EllipsizeMode.END)'), 3)

    def test_selection_label_ellipsized(self):
        # 选区标签是选中文字时 min 宽度变化的直接来源
        start = self.body.index("self.selection_label = Gtk.Label(label='')")
        end = self.body.index('self.append(self.info_box)')
        self.assertIn('set_ellipsize(Pango.EllipsizeMode.END)',
                      self.body[start:end])


class TestPreviewToolbarMinWidth(unittest.TestCase):
    '''构建失败文案与缩放百分比不得改变预览工具栏的最小宽度。

    issue #1：长失败提示把侧栏撑到最小分配宽度后，百分比文本的细微宽度
    变化会让 Adw.OverlaySplitView 在比例宽度与最小宽度之间往返，fit-to-width
    随之反复重算，表现为 PDF 缩放、页面尺寸和滚动位置持续抖动。'''

    def setUp(self):
        self.body = PREVIEW_PANEL_VIEW.read_text(encoding='utf-8')

    def test_stale_label_ellipsized_and_width_capped(self):
        start = self.body.index('self.stale_label = Gtk.Label()')
        end = self.body.index('self.toolbar.append(self.stale_label)', start)
        block = self.body[start:end]
        self.assertIn('set_ellipsize(Pango.EllipsizeMode.END)', block)
        self.assertIn('set_max_width_chars(', block)

    def test_zoom_label_has_stable_request_width(self):
        start = self.body.index('self.zoom_level_label = Gtk.Label()')
        end = self.body.index('self.zoom_level_button = Gtk.MenuButton()', start)
        block = self.body[start:end]
        self.assertIn('set_width_chars(7)', block)
        self.assertIn('set_max_width_chars(7)', block)
        self.assertIn('set_ellipsize(Pango.EllipsizeMode.END)', block)

    def test_stale_label_tooltip_keeps_full_message(self):
        start = self.body.index('self.stale_label = Gtk.Label()')
        end = self.body.index('self.toolbar.append(self.stale_label)', start)
        self.assertIn("connect('notify::label', self._on_stale_label_changed)",
                      self.body[start:end])
        method_start = self.body.index('def _on_stale_label_changed')
        method_end = self.body.index('@staticmethod', method_start)
        self.assertIn('set_tooltip_text(label.get_label() or None)',
                      self.body[method_start:method_end])


class TestPreviewZoomOverlayPlacement(unittest.TestCase):
    '''缩放四件套悬浮在内容区右下角，不再占顶部工具栏。'''

    def setUp(self):
        self.body = PREVIEW_PANEL_VIEW.read_text(encoding='utf-8')

    def test_zoom_buttons_not_in_toolbar(self):
        for name in ('zoom_out_button', 'fit_width_button',
                     'zoom_level_button', 'zoom_in_button'):
            self.assertNotIn('self.toolbar.append(self.%s)' % name, self.body)

    def test_zoom_buttons_in_stack_overlay(self):
        self.assertIn('self.stack_overlay = Gtk.Overlay()', self.body)
        self.assertIn('self.stack_inset.append(self.stack)', self.body)
        self.assertIn('self.stack_overlay.set_child(self.stack_inset)',
                      self.body)
        self.assertIn('self.stack_overlay.add_overlay(self.zoom_controls)',
                      self.body)
        # 内容区外层是圆角卡片框，BottomSheet 宿主与 stack overlay 都在里面。
        self.assertIn('self.build_log_host.set_content(self.stack_overlay)',
                      self.body)
        self.assertIn('self.content_frame.append(self.build_log_host)',
                      self.body)
        self.assertIn('self.append(self.content_frame)', self.body)


class TestAdaptiveColumnMinWidth(unittest.TestCase):
    '''三栏下限来自顶部控件测量，不写死像素档位。

    左右栏宽度由 fraction 决定，但下限必须容得下顶部工具栏；以工具栏
    measure() 的 minimum width 作为 set_size_request，可随字体/DPI/缩放
    和按钮数量自适应。中间列则让标题栏参与 overlay 测量。'''

    def setUp(self):
        self.preview_body = PREVIEW_PANEL_VIEW.read_text(encoding='utf-8')
        self.help_body = HELP_PANEL_VIEW.read_text(encoding='utf-8')
        self.sidebar_body = SIDEBAR_VIEW.read_text(encoding='utf-8')
        self.workspace_body = WORKSPACE_VIEW.read_text(encoding='utf-8')

    def test_right_panels_have_no_hardcoded_min_width(self):
        self.assertNotIn('set_size_request(300', self.preview_body)
        self.assertNotIn('set_size_request(300', self.help_body)

    def test_sidebar_measures_page_toolbars(self):
        self.assertIn('def measure_minimum_width', self.sidebar_body)
        self.assertIn("'toolbar', 'subview_toolbar', 'category_toolbar'",
                      self.sidebar_body)

    def test_window_applies_measured_width_requests(self):
        self.assertIn('measure_minimum_width()', self.workspace_body)
        self.assertIn('_refresh_adaptive_widths', self.workspace_body)
        self.assertIn('set_size_request(width, -1)', self.workspace_body)

    def test_headerbar_participates_in_content_measurement(self):
        self.assertIn(
            'document_stack_overlay.set_measure_overlay(self.headerbar.widget, True)',
            self.workspace_body)
        # 欢迎页不按标题栏宽度约束。
        self.assertIn('welcome_overlay.set_measure_overlay(hb, False)',
                      self.workspace_body)


class TestSearchBarMinWidth(unittest.TestCase):
    def setUp(self):
        self.body = SEARCH.read_text(encoding='utf-8')
        self.view_body = SEARCH_VIEW.read_text(encoding='utf-8')

    def test_hidden_at_startup(self):
        append = self.body.index('self.document_view.vbox.append(self.view)')
        self.assertIn('self.view.set_visible(False)', self.body[append:append + 1200])

    def test_shown_before_open(self):
        for name in ('def set_mode_search', 'def set_mode_replace'):
            start = self.body.index(name)
            end = self.body.index('self.view.set_search_mode(True)', start)
            self.assertIn('self._show_search_view()', self.body[start:end])

    def test_hide_deferred_until_animation_ends(self):
        start = self.body.index('def hide_search_bar')
        end = self.body.index('def _show_search_view', start)
        self.assertIn('self._schedule_search_view_hide()', self.body[start:end])
        self.assertIn('GLib.timeout_add(', self.body)

    def test_selection_option_is_menu_action_not_inline_widget(self):
        # 「在选区中搜索」已收进 ⋮ 菜单（Gio.Menu 布尔 stateful action）。
        # action 不参与 widget 布局，查找行 min 宽度恒定；仍锁三条不变量：
        # 1. search.py 不用 set_visible 切换查找行内任何控件（宽度跳变源）；
        # 2. 灵敏度只经 set_enabled 控制（等价原 set_sensitive）；
        # 3. 视图里不再有 selection/preserve-case 内联开关控件。
        self.assertNotIn('toggle.set_visible', self.body)
        self.assertIn('self.view.selection_action.set_enabled(available)',
                      self.body)
        self.assertNotIn('self.selection_toggle', self.view_body)
        self.assertNotIn('self.preserve_case_toggle', self.view_body)
        self.assertIn('Gio.SimpleAction.new_stateful(', self.view_body)
        self.assertIn('self.selection_action.set_enabled(False)', self.view_body)


if __name__ == '__main__':
    unittest.main()
