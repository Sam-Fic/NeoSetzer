#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw
from setzer.app.ui_zoom import UIZoomManager

# WebKit 是可选依赖：某些 Linux 发行版（如极简 Flatpak 运行时）可能未安装
# webkit2gtk-6.0。缺失时帮助窗口降级为"纯搜索 + 系统浏览器打开 HTML"模式：
# 搜索索引不依赖 WebKit，结果列表照常显示；点击结果时由 controller 调
# webbrowser.open 打开本地 HTML 文件。WebView 不可用时用 Gtk.StatusPage 占位。
try:
    gi.require_version('WebKit', '6.0')
    from gi.repository import WebKit
    HAS_WEBKIT = True
except (ValueError, ImportError):
    HAS_WEBKIT = False

from setzer.widgets.search_entry.search_entry import SearchEntry


class HelpPanelView(Gtk.Box):
    '''帮助窗口的内容视图（不含工具栏）。

    帮助是**与当前文档无关的参考资料**，不是预览的一种模式，因此它从右栏
    的分段控件里彻底消失，改由独立窗口承载（见 help_window.py）。本视图
    也随之瘦身：只剩 WebView / 降级状态页与搜索页两块互斥内容，工具栏
    按钮由 HelpWindow 摆进自己的 HeaderBar，不再内嵌 .sidebar-toolbar，
    也不再负责 Build Log 底部宿主（构建日志属于编辑器/预览列，不跟资料
    窗口走）。

    互斥可见的两个容器（content / search_content_box）刻意不用 Gtk.Stack：
    Stack 会把两页重叠，content 页（WebView + preview-card/overflow:hidden）
    绘制时覆盖并裁切 search 页边缘（表现为列表两侧被切）。
    '''

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.add_css_class('help')
        # 填充宿主给的全部面积：直接作为 ToolbarView 的内容，不声明扩展就
        # 只拿到 WebView 的自然高度（几像素），整页看不见。
        self.set_hexpand(True)
        self.set_vexpand(True)

        # ---- 工具栏按钮（无父，由 HelpWindow 放进自己的 HeaderBar）----
        # 保留按钮对象本身而不是内嵌一行工具栏：窗口标题栏已经是工具栏，
        # 再加第二行会把 46px 节奏叠成两倍高。按钮在此处创建只是为了让
        # controller / presenter 继续以 self.view.home_button 这种稳定名字
        # 访问，生命周期与视图一致。
        self.home_button = self._create_tool_button(
            'go-home-symbolic', _('Help Home'))
        self.up_button = self._create_tool_button(
            'go-up-symbolic', _('Scroll to Top'))
        self.back_button = self._create_tool_button(
            'go-previous-symbolic', _('Back'))
        self.next_button = self._create_tool_button(
            'go-next-symbolic', _('Forward'))
        # 搜索是帮助窗口的主入口而不是次级动作：按钮放在标题栏末尾，
        # 与 GNOME 文档类窗口的「搜索即查找」惯例一致。
        self.search_button = Gtk.ToggleButton()
        self.search_button.set_icon_name('edit-find-symbolic')
        self.search_button.set_tooltip_text(_('Search Help Documentation'))
        self.search_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Search Help Documentation')])
        self.search_button.add_css_class('flat')

        # JavaScript 已禁用的可见指示器：原实现仅静默 set_enable_javascript(False)，
        # 若某帮助页依赖 JS 渲染（数学公式、交互示例），用户看到空白却不知原因。
        # 这里在工具栏右侧加一个 flat info 按钮，点击弹出 popover 说明策略。
        # 仅在 HAS_WEBKIT 时创建——无 WebKit 分支已有占位页解释降级情形。
        self.js_info_button = None
        if HAS_WEBKIT:
            self.js_info_button = Gtk.MenuButton()
            self.js_info_button.set_icon_name('dialog-information-symbolic')
            self.js_info_button.set_tooltip_text(_('JavaScript Is Disabled'))
            self.js_info_button.add_css_class('flat')
            self.js_info_button.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('JavaScript Is Disabled')])
            self.js_info_button.set_popover(self._create_js_info_popover())

        # ---- 搜索页 ----
        # 不用 Adw.Clamp 钉宽：窗口宽度由用户自由拉伸，内容横向留白走
        # margin，居中钉宽反而与自由窗口冲突。
        self.search_content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.search_content_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.search_content_box.set_margin_start(UIZoomManager.scale_px(12))
        self.search_content_box.set_margin_end(UIZoomManager.scale_px(12))

        self.search_entry = SearchEntry()
        self.search_entry.set_placeholder_text(_('Search help'))
        self.search_content_box.append(self.search_entry)

        # 搜索结果计数：显示 "{n} results" 或空查询时隐藏。
        self.result_count_label = Gtk.Label()
        self.result_count_label.set_xalign(0)
        self.result_count_label.set_margin_top(UIZoomManager.scale_px(6))
        # 2px：caption 小字相对正文左缘的光学缩进（小字号补偿，§2.2）。
        self.result_count_label.set_margin_start(UIZoomManager.scale_px(2))
        self.result_count_label.add_css_class('dimmed')
        self.result_count_label.set_visible(False)
        self.search_content_box.append(self.result_count_label)

        # 搜索结果用 Adw.PreferencesGroup 作为容器，与"设置"列表外观一致：
        # PreferencesGroup 内部自带带 boxed-list 类的 ListBox，提供圆角卡片 +
        # 分隔线，直接 add(Adw.ActionRow) 即为标准设置列表样式。行激活改用
        # Adw.ActionRow 的 'activated' 信号（由 presenter 逐行连接），不再依赖
        # ListBox 的 row-activated。整体放入 ScrolledWindow 以支持结果过多滚动。
        self.search_results = Adw.PreferencesGroup()
        self.search_results.set_margin_top(UIZoomManager.scale_px(12))
        # 左右留白放在卡片自身（而非外层容器）：PreferencesGroup 卡片若直接
        # 填满 ScrolledWindow，圆角会落在 viewport 的直角边缘被 clip 裁平
        # （表现为左右被切）。这里给卡片左右 margin，使圆角落在 viewport
        # 内侧、不被裁，与设置列表在 preferencespage 里的留白行为一致。
        self.search_results.set_margin_start(UIZoomManager.scale_px(12))
        self.search_results.set_margin_end(UIZoomManager.scale_px(12))
        self.search_scroll = Gtk.ScrolledWindow()
        self.search_scroll.set_vexpand(True)
        self.search_scroll.kinetic_scrolling = True
        self.search_scroll.overlay_scrolling = True
        self.search_scroll.set_child(self.search_results)
        self.search_content_box.append(self.search_scroll)

        self.no_results_slate = Adw.StatusPage()
        self.no_results_slate.add_css_class('compact')
        self.no_results_slate.set_icon_name('action-unavailable-symbolic')
        self.no_results_slate.set_title(_('No Results Found'))
        self.no_results_slate.set_visible(False)
        self.no_results_slate.set_vexpand(True)
        self.no_results_slate.set_valign(Gtk.Align.CENTER)
        self.search_content_box.append(self.no_results_slate)

        self.initial_slate = Adw.StatusPage()
        self.initial_slate.add_css_class('compact')
        self.initial_slate.set_icon_name('system-search-symbolic')
        self.initial_slate.set_title(_('Search Help'))
        self.initial_slate.set_description(
            _('Type a keyword to search the documentation'))
        self.initial_slate.set_visible(True)
        self.initial_slate.set_vexpand(True)
        self.initial_slate.set_valign(Gtk.Align.CENTER)
        self.search_content_box.append(self.initial_slate)

        # ---- 页面内容 ----
        if HAS_WEBKIT:
            self.content = WebKit.WebView()
            self.content.set_hexpand(True)
            self.content.set_vexpand(True)
            # preview-card 圆角 + 裁切加在 WebView 自身（而非共享容器），
            # 使 WebView 内容被圆角裁出；搜索页的 boxed-list 不被裁切。
            self.content.add_css_class('preview-card')
            self.content.set_overflow(Gtk.Overflow.HIDDEN)
            self.user_content_manager = self.content.get_user_content_manager()

            self.settings = self.content.get_settings()
            self.settings.set_enable_javascript(False)
            self.settings.set_enable_javascript_markup(False)
            self.settings.set_enable_developer_extras(False)
            self.settings.set_enable_page_cache(False)
            # 关闭 WebKit 自带的平滑滚动：它把每次滚轮事件包成固定缓动曲线的
            # 整段滑动，且不跟随桌面/无障碍设置，手感与普通浏览器不一致。
            # 关闭后滚轮按格立即滚动，触控板仍按原始增量连续滚动。
            # 部分 WebKitGTK 版本该项默认为 True，必须显式关闭。
            self.settings.set_enable_smooth_scrolling(False)
        else:
            # 无 WebKit：帮助页「未就绪」，用 StatusPage 说明降级（§5.3：
            # 无内容不留白板）。搜索仍可用（索引不依赖 WebKit），点击结果时
            # controller 会调 webbrowser.open 打开 HTML。
            self.content = Adw.StatusPage()
            self.content.set_hexpand(True)
            self.content.set_vexpand(True)
            self.content.add_css_class('compact')
            self.content.add_css_class('preview-card')
            self.content.set_overflow(Gtk.Overflow.HIDDEN)
            self.content.set_icon_name('dialog-information-symbolic')
            self.content.set_title(_('Help'))
            self.content.set_description(
                _('Help page rendering requires WebKit6. '
                  'Search is still available — click a result to open it '
                  'in your web browser.'))
            self.user_content_manager = None
            self.settings = None

        self.content.set_vexpand(True)
        self.search_content_box.set_vexpand(True)
        self.append(self.content)
        self.append(self.search_content_box)
        self.search_content_box.set_visible(False)

        self.search_result_items = list()

    @staticmethod
    def _create_tool_button(icon_name, label):
        '''标题栏图标按钮：flat + tooltip 兼作无障碍名（§4.3）。'''
        button = Gtk.Button(icon_name=icon_name)
        button.set_tooltip_text(label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.add_css_class('flat')
        return button

    def _create_js_info_popover(self):
        '''解释"帮助页为什么禁用 JavaScript"，避免用户对空白页无从判断。'''
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_spacing(UIZoomManager.scale_px(6))
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))
        box.set_margin_top(UIZoomManager.scale_px(12))
        box.set_margin_bottom(UIZoomManager.scale_px(12))

        title = Gtk.Label(label=_('JavaScript Is Disabled'))
        title.set_xalign(0)
        title.add_css_class('heading')
        box.append(title)

        body = Gtk.Label(
            label=_('Help pages render with JavaScript disabled for security. '
                    'Static documentation displays normally; interactive '
                    'examples that depend on JavaScript will not run.'))
        body.set_xalign(0)
        body.set_wrap(True)
        body.set_max_width_chars(42)
        body.add_css_class('dimmed')
        box.append(body)

        popover.set_child(box)
        return popover


class SearchResultView(Adw.ActionRow):
    '''搜索结果行：用原生 Adw.ActionRow 替代手写 Gtk.ListBoxRow + 2 Label。

    title = 标题（如 "first-latex-doc document"），subtitle = 位置（如
    "About this document"）。两者均开启 use-markup，复用
    setzer.widgets.search_highlight 的 highlight_words() 生成的 <b> 标记实现
    搜索词粗体高亮，无需自定义 Label。
    title-lines/subtitle-lines 设为 0 不限制行数，并开启自动换行，
    避免长标题被截断。

    Adw.ActionRow 本身是 Gtk.ListBoxRow 子类，点击通过 'activated' 信号
    （由 presenter 逐行连接）触发跳转，与原 ListBox 的 row-activated 行为一致。
    '''

    def __init__(self, data):
        Adw.ActionRow.__init__(self)
        # Adw.ActionRow 默认 activatable=False（继承 PreferencesRow），点击不会
        # 发射 'activated' 信号，导致结果项无法跳转。显式开启可点击激活。
        # 行保持可聚焦（不设 set_can_focus(False)）：键盘 Tab/方向键须能到达
        # 结果行并以 Enter 触发 activated——点击跳转必须有键盘等价路径（§4.3）。
        self.set_activatable(True)
        self.set_use_markup(True)
        # title-lines/subtitle-lines = 0 表示不限制行数，Adwaita 会长文本自动换行；
        # 不放回 set_wrap（ActionRow 无此属性）。
        self.set_title_lines(0)
        self.set_subtitle_lines(0)
        self.uri_ending = data[0]
        self.set_title(data[1])
        self.set_subtitle(data[2])

    def update_content(self, data):
        '''复用已有 row 仅更新内容，避免每次搜索都销毁/重建 widget。
        搜索结果上限 8 条，原实现每次按键（去抖后）仍要多次 widget 销毁
        + 创建；改为 set_title/set_subtitle 仅更新文本即可。'''
        self.uri_ending = data[0]
        self.set_title(data[1])
        self.set_subtitle(data[2])
