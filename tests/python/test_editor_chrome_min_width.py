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
        self.assertIn('from gi.repository import Gtk, GLib, Pango', self.body)

    def test_statusbar_requests_no_horizontal_width(self):
        '''折叠不得反馈到编辑列/预览侧栏宽度：状态栏横向 min/nat 恒为 0。

        口径同 ShortcutsBar._NoNaturalWidthLayout；隐藏字段会减少状态栏
        自然宽度，若它参与宽度请求，「折叠 → 侧栏变宽 → 编辑列变窄 → 再折叠」
        会级联到只剩行/列。'''
        self.assertIn('class _StatusbarLayout(Gtk.BoxLayout)', self.body)
        self.assertIn('self.set_layout_manager(_StatusbarLayout())', self.body)
        start = self.body.index('class _StatusbarLayout(Gtk.BoxLayout)')
        end = self.body.index('class StatusBarView(Gtk.Box)', start)
        block = self.body[start:end]
        self.assertIn('return (0, 0, -1, -1)', block)
        # 折叠钩子必须在 layout manager 的 do_allocate 里：设有 layout manager
        # 后 GTK4 不再调用 widget 的 do_size_allocate（gtk-pitfalls 3.3）。
        self.assertIn('def do_allocate(self, widget, width, height, baseline):', block)
        self.assertIn('widget.reflow_for_width(width)', block)

    def test_collapse_never_hides_line_col(self):
        '''行/列永不隐藏，且隐藏顺序严格按档位表从低优先级开始。'''
        start = self.body.index('_COLLAPSE_ORDER = (')
        end = self.body.index('\n', self.body.index(')', start))
        order = self.body[start:end]
        for name in ('todos_count_label', 'labels_count_label', 'zoom_label'):
            self.assertLess(order.index(name), order.index('indent_label'),
                            '%s 应比缩进更早隐藏' % name)
        self.assertNotIn('line_col_label', order)
        self.assertIn('if self._info_total(hidden) <= budget:', self.body)

    def test_info_labels_have_full_text_tooltips(self):
        '''省略/折叠内容的兜底：tooltip 必须给出完整文本（§3.6）。'''
        self.assertIn("connect('notify::label', self._on_field_text_changed)",
                      self.body)
        start = self.body.index('def _on_field_text_changed')
        end = self.body.index('@staticmethod', start)
        self.assertIn('label.set_tooltip_text(label.get_label() or None)',
                      self.body[start:end])

    def test_text_change_requests_reflow(self):
        '''文本变化不会改变状态栏分配宽度（横向 nat=0），必须主动补折叠。'''
        start = self.body.index('def request_reflow')
        self.assertIn('GLib.idle_add(self._reflow_after_change)',
                      self.body[start:])
        self.assertIn('self.request_reflow()',
                      self.body[self.body.index('def _on_field_text_changed'):
                                self.body.index('@staticmethod')])
        # 宽度守卫必须被内容变化失效，否则补折叠会被「宽度没变」短路。
        self.assertIn('self._last_reflow_width = None',
                      self.body[self.body.index('def _reflow_after_change'):])

    def test_all_labels_ellipsized(self):
        # info 组 7 个标签（循环内一次）+ 构建结果 + 选区行数
        self.assertGreaterEqual(
            self.body.count('set_ellipsize(Pango.EllipsizeMode.END)'), 3)

    def test_collapsible_widths_come_from_cache(self):
        '''隐藏字段的宽度必须取自缓存，不能现场 measure。

        measure() 对不可见控件返回 (0, 0)：现场量会让「全部字段放得下」用
        0 成立 → 放回 → 又量到真实宽度 → 再隐藏，拖动窗口时每 1~2px 翻转
        一次（2026-12-10 高频闪烁回归，真实 GTK 侧由
        test_statusbar_narrow_collapse.py 钉住）。'''
        start = self.body.index('def _refresh_width_cache')
        end = self.body.index('def _info_total', start)
        block = self.body[start:end]
        self.assertIn('if label.get_visible():', block)
        self.assertIn('self._width_cache[label] = self._measure_natural(label)',
                      block)
        self.assertIn('self._width_cache.get(label, 0)', self.body)
        self.assertNotIn('[self._measure_natural(label) for label in self._info_labels',
                         self.body)

    def test_collapse_uses_hysteresis_band(self):
        '''放宽阈值必须比收窄阈值再让出一个迟滞带，否则阈值上的 ±1px 抖动
        会让字段逐帧跳动；判定也须以当前隐藏集合为起点，迟滞带才有意义。'''
        self.assertIn('_COLLAPSE_HYSTERESIS', self.body)
        self.assertIn('+ self._COLLAPSE_HYSTERESIS <= budget', self.body)
        start = self.body.index('def _compute_hidden')
        end = self.body.index('def _apply_hidden', start)
        self.assertIn('hidden = set(self._hidden)', self.body[start:end])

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
        end = self.body.index("self.stale_label.add_css_class('heading')", start)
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
        end = self.body.index("self.stale_label.add_css_class('heading')", start)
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
        # 内容区外层是圆角卡片框，BottomSheet 宿主与 stack overlay 都在里面，
        # 最外层再由面板级 ToastOverlay 包住，toast 盖在所有悬浮胶囊之上。
        self.assertIn('self.build_log_host.set_content(self.stack_overlay)',
                      self.body)
        self.assertIn('self.toast_overlay.set_child(self.build_log_host)',
                      self.body)
        self.assertIn('self.content_frame.append(self.toast_overlay)',
                      self.body)
        self.assertIn('self.append(self.content_frame)', self.body)


class TestPreviewPageIndicatorPlacement(unittest.TestCase):
    '''页码胶囊悬浮在内容区左下角，与右下缩放胶囊对称，不占工具栏。'''

    def setUp(self):
        self.body = PREVIEW_PANEL_VIEW.read_text(encoding='utf-8')
        self.css = (ROOT / 'data/resources/style_gtk.css').read_text(
            encoding='utf-8')

    def test_page_indicator_not_appended_to_toolbar(self):
        self.assertNotIn('self.toolbar.append(self.page_spin)', self.body)
        self.assertNotIn('self.toolbar.append(self.paging_of_label)', self.body)

    def test_page_indicator_in_stack_overlay_bottom_start(self):
        self.assertIn('self.stack_overlay.add_overlay(self.page_indicator)',
                      self.body)
        start = self.body.index('self.page_indicator = Gtk.Box(')
        end = self.body.index('self._sync_page_indicator_visibility()',
                              start)
        block = self.body[start:end]
        self.assertIn('set_halign(Gtk.Align.START)', block)
        self.assertIn('set_valign(Gtk.Align.END)', block)
        self.assertIn("add_css_class('preview-page-indicator')", block)

    def test_page_indicator_capsule_style(self):
        self.assertIn('.preview-page-indicator {', self.css)
        self.assertIn('.preview-page-indicator {', self.css.split(
            '@media (prefers-contrast: more)', 1)[1])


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
