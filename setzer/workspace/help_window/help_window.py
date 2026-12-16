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

'''LaTeX 参考资料独立窗口。

为什么不做成侧栏的一页：右栏的 PDF / TikZ / Diff 三档都是**当前文档的
投影**（同一份源码、随文档切换、按文档存状态），而帮助是 LaTeX2e 手册，
与当前文档毫无关系。把它塞进同一个分段控件既在概念上撒谎，也带来两个真实
缺陷：查手册会顶掉正在看的预览；帮助显隐跟着文档走（没有 LaTeX 文档时
F1 直接失效）。窗口化之后两者不再争同一块槽位，手册也能按阅读需要拉大。

行为：
- 单例：workspace 懒创建，关窗（X）只隐藏、不销毁，WebView 历史、
  搜索词与滚动位置跨次打开保留。
- F1 / 主菜单 → 打开或聚焦；已经在前面时只 present，不做开关翻转
  （参考资料窗口没有"再按一次就关掉"的惯例）。
- Ctrl+F 在本窗口内打开搜索页（application accel 不进独立顶层窗口，
  所以这里自带一个 GLOBAL 快捷键控制器）。
- Esc 不关窗：浏览器/文档窗口的 Esc 没有退出语义；搜索页里的 Esc 由
  Gtk.SearchEntry 的 stop-search 收起搜索，回到页面。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, GLib

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import build_info, win_frame
import setzer.workspace.help_panel.help_panel_viewgtk as help_panel_view


class HelpWindow(Adw.Window):

    def __init__(self, workspace, page=None):
        self.workspace = workspace
        self.main_window = getattr(workspace, 'main_window', None)
        if self.main_window is None:
            self.main_window = ServiceLocator.get_main_window()

        Adw.Window.__init__(self)
        build_info.apply_devel_style(self)
        win_frame.attach(self)
        if self.main_window is not None:
            self.set_transient_for(self.main_window)
        self.set_modal(False)
        self.set_title(_('Help'))
        # §6.5：Adw.Window 查看器豁免档位，按内容身份取值。手册页含索引表格与
        # 插图，竖版阅读区 + 侧向余量按 760×780 设定（宽于普通对话框的 L 档，
        # 因为它不是表单而是长文档阅读面）。
        self.set_default_size(UIZoomManager.scale_px(760), UIZoomManager.scale_px(780))

        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        # 与主窗口共用 46px / 6px 垂直节奏与按钮样式，不再另写一套尺寸。
        self.headerbar.add_css_class('setzer-headerbar')
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(True)
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Help')))
        self.toolbar_view.add_top_bar(self.headerbar)

        # 内容视图（WebView / 降级状态页 + 搜索页）。工具栏按钮由该视图创建
        # 但不自持，这里把它们摆进标题栏：导航组在 start，搜索与 JS 说明在 end。
        self.view = help_panel_view.HelpPanelView()
        self.nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        for button in (self.view.home_button, self.view.up_button,
                       self.view.back_button, self.view.next_button):
            # 与主窗口标题栏同一套按钮盒模型：.setzer-headerbar 里由 CSS 去掉
            # 按钮自身的上下 padding（style_gtk.css 的
            # headerbar.setzer-headerbar button.headerbar-toolbar-button），
            # 不打这个类会叠出 40px 高、把 46px 基线顶起来。
            button.add_css_class('headerbar-toolbar-button')
            self.nav_box.append(button)
        self.headerbar.pack_start(self.nav_box)

        self.action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.view.search_button.add_css_class('headerbar-toolbar-button')
        self.action_box.append(self.view.search_button)
        if self.view.js_info_button is not None:
            self.view.js_info_button.add_css_class('headerbar-menu-button')
            self.action_box.append(self.view.js_info_button)
        self.headerbar.pack_end(self.action_box)

        # 内容区顶边留 6px：.preview-card 的边距是「上 0 / 其余 6px」——它原本
        # 紧贴侧栏工具栏下沿。在独立窗口里沿用这套边距会让卡片顶边直接顶着
        # 标题栏（左右下都有 6px、上面没有），看着像被削掉了圆角。包裹一层
        # 补上这 6px，四边对称；搜索页同样受益。
        self.content_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_area.set_margin_top(UIZoomManager.scale_px(6))
        self.content_area.append(self.view)
        self.toolbar_view.set_content(self.content_area)
        self.set_content(self.toolbar_view)

        # 关窗 = 隐藏（保留几何与 WebView 状态），不是销毁。
        self.connect('close-request', self._on_close_request)
        # 每次显示都把键盘焦点交给页面本体：否则 F1 打开的窗口焦点还留
        # 在主窗口编辑器里，方向键会继续滚源码而不是手册。
        self.connect('map', self._on_map)

        # application accel 不会进入独立顶层窗口：Ctrl+F 在窗口内自己接。
        # GLOBAL 作用域覆盖窗口内任意焦点（含 WebView）。
        self.shortcut_controller = Gtk.ShortcutController()
        self.shortcut_controller.set_scope(Gtk.ShortcutScope.GLOBAL)
        search_shortcut = Gtk.Shortcut()
        search_shortcut.set_trigger(
            Gtk.ShortcutTrigger.parse_string('<Control>f'))
        search_shortcut.set_action(Gtk.CallbackAction.new(self._on_search_shortcut))
        self.shortcut_controller.add_shortcut(search_shortcut)
        self.add_controller(self.shortcut_controller)

        # 模型接管视图：构造 controller / presenter、注入配色、加载首页。
        # 初始页要在 attach 之前落进模型：presenter 构造时就按 current_uri
        # 加载一次，先加载首页再 open_page 会闪一下手册封面才跳到目标页
        # （命令面板选页、速查「打开完整页」都走这条路）。
        if page:
            self.workspace.help_panel.set_uri(
                self.workspace.help_panel.path + '/' + page)
        workspace.help_panel.attach_view(self.view)

    def _on_close_request(self, window):
        self.set_visible(False)
        return True

    def _on_map(self, window):
        # 首帧分配后再取焦点：map 期间的 grab_focus 会被随后的分配覆盖。
        GLib.idle_add(self._focus_content)
        return False

    def _focus_content(self):
        if not self.get_visible():
            return False
        if self.view.search_content_box.get_visible():
            self.view.search_entry.grab_focus()
        else:
            self.view.content.grab_focus()
        return False

    def _on_search_shortcut(self, widget, args):
        if self.workspace.help_panel.current_uri.endswith('/typst_neosetzer.html'):
            return True
        controller = getattr(self.workspace.help_panel, 'controller', None)
        if controller is not None:
            controller.open_search()
        return True

    def open_page(self, uri_ending):
        '''定位到手册内某页。

        命令面板的帮助结果与编辑器里的 Shift+F1 速查都经 ``workspace.
        open_help_window(page)`` 走到这里：窗口已经显示时直接换页，不再
        重开（WebView 历史保留，后退仍能回到上一页）。
        '''
        self.workspace.help_panel.set_uri(
            self.workspace.help_panel.path + '/' + uri_ending)

    def focus_search(self):
        controller = getattr(self.workspace.help_panel, 'controller', None)
        if controller is not None:
            controller.open_search()
