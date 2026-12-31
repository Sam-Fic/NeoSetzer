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

"""侧栏 AI 页视图：工具栏（视图档位 + 面板切换器）+ 单栈内容。

批注列表用与 document structure 页同款组件栈：
Adw.PreferencesPage → PreferencesGroup(.sidebar-section-group) →
ListBox(.boxed-list)。列表不设 vexpand，只占内容自然高度，空白处
露出页面背景；到侧栏两边的间距由 Adw 样式表提供，与结构页一致。
唯一例外：PreferencesPage 默认的 24px 上外边距在 style_gtk.css 里对
`.ai-page` 清零，让首条批注顶边与工具栏下沿（= 右侧标签条 / 预览卡片顶边）
齐平——本页分组没有标题，不需要那点呼吸空间。

批注列表与 Agent 终端（会话标签页：Adw.TabBar + 每个会话一个终端卡片）
用 .round Adw.InlineViewSwitcher 切档并绑定 Adw.ViewStack：内容单栈
不同屏展现，一次只看一个，不再上下分栏。批注档内部再用同结构页
「This Document / All Documents」同款全宽分段 ToggleGroup 切换
Current（待发送批注）/ History（已发送批注）；Send All 是 Current 档
列表上方的整行图标+文字按钮（git 页 Commit 行同款），在档内随列表显隐——
空列表、History 档与终端档都不会出现它。终端弹出独立窗口时经
detach/attach_agent_panel 从栈里整体摘装（VTE 与 PTY 随 widget 搬移），
摘出后用空占位页保留 agent 档位（点击可重新抬起独立窗口）。
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw
from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import a11y
from setzer.helpers.clamp import create_scaled_preferences_page
from setzer.helpers.view_switcher import set_page_tooltip
from setzer.workspace.sidebar.sidebar_viewgtk import build_panel_switch_group

# AI 页内部档位：(档位名, 图标)。页面注册进 content_stack（Adw.ViewStack），
# 切换器绑定该栈自动同步；控制器监听栈的 notify::visible-child-name 处理
# 弹出态回退。图标：comment = 批注（icon-dev-kit 自带，与 boolean/commit
# 同源打包）、utilities-terminal = 终端（主题图标，终端卡片空态同款）。
AI_VIEW_OPTIONS = (
    ('annotations', 'comment-symbolic'),
    ('agent', 'utilities-terminal-symbolic'),
)


class AiPageView(Gtk.Box):

    def __init__(self, terminal_panel):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        # 供 style_gtk.css 精确作用到本页（去掉批注列表默认的 24px 上外边距，
        # 让首条批注顶边与工具栏下沿 / 标签条顶边对齐）。
        self.add_css_class('ai-page')
        self.terminal_panel = terminal_panel
        self._agent_panel_attached = False
        # 弹出终端时顶替 terminal_panel 的空占位页，用来保留 agent 档位。
        self._agent_placeholder = Gtk.Box()

        # ---- 内容栈：批注列表 / Agent 终端。切换器绑定此栈自动同步；
        # 弹出/收回由 detach/attach 摘装页面。 ----
        self.content_stack = Adw.ViewStack()
        self.content_stack.set_vexpand(True)

        # ---- 顶部工具栏（与其他侧栏页同款 .sidebar-toolbar）----
        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.toolbar.add_css_class('sidebar-toolbar')
        self.toolbar.set_valign(Gtk.Align.START)

        # 左：AI 页内部 批注/终端 图标档位（同 Git 页 Changes/Commits）。
        # 用 libadwaita 内置的 .round 变体：整组为全圆角胶囊底槽、选中档为
        # 圆角矩形高亮，与右侧面板切换器的常规分段控件形成区分。名称由
        # tooltip 展示（经 view_switcher helper 补到内部按钮）；tooltip 必须
        # 写字面量 _() 调用——经变量传的字符串 xgettext 提取不到。
        #
        # 内嵌终端关闭（preferences.ai_fix_embedded_terminal 或 VTE 缺失）时，
        # agent 页面从栈里移除、终端面板不进内容栈，本页只剩批注；摘/补由
        # set_agent_panel_visible() 完成，初始形态由控制器按设置传入。
        self.view_toggle = Adw.InlineViewSwitcher()
        self.view_toggle.add_css_class('round')
        self.view_toggle.set_display_mode(Adw.InlineViewSwitcherDisplayMode.ICONS)
        self.view_toggle.set_valign(Gtk.Align.CENTER)
        self.view_toggle.set_homogeneous(True)
        self.view_toggle.set_stack(self.content_stack)
        self.toolbar.append(self.view_toggle)

        # 弹性空档：把面板切换器推到最右（档位固定在左）。
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        self.toolbar.append(spacer)

        # 与其他页互为镜像的面板切换器（绑定到 Sidebar.stack 自动同步）。
        self.switch_group = build_panel_switch_group()
        self.toolbar.append(self.switch_group)

        # 工具栏包进 Gtk.WindowHandle：侧栏顶部不是窗口标题栏，否则整条
        # 工具栏不可拖动窗口（issue #15）。空白处可拖动 / 双击最大化，
        # 按钮等子控件仍照常接收点击。
        self.toolbar_handle = Gtk.WindowHandle()
        self.toolbar_handle.set_child(self.toolbar)
        self.append(self.toolbar_handle)

        # 批注档内部的分段标签：Current（待发送）/ History（已发送历史）。
        # 与结构页 To-Do 的 This Document / All Documents 同款全宽等宽
        # Adw.ToggleGroup，占满绿色标示行；控制器监听 notify::active
        # 过滤重建当前列表。
        self.list_tabs_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.list_tabs_tools.add_css_class('sidebar-subview-tools')
        self.list_toggle = Adw.ToggleGroup()
        self.list_toggle.set_hexpand(True)
        self.list_toggle.set_homogeneous(True)
        self.list_toggle.set_valign(Gtk.Align.CENTER)
        self.list_toggle.add(Adw.Toggle(name='current', label=_('Current')))
        self.list_toggle.add(Adw.Toggle(name='history', label=_('History')))
        a11y.label_toggle_group(self.list_toggle)
        self.list_toggle.set_active_name('current')
        self.list_tabs_tools.append(self.list_toggle)

        # Send All：整行图标+文字按钮放批注档顶部（git 页 Commit 行同款
        # suggested-action；图标与批注行的「发送单条」一致）。放档内不放
        # 工具栏：终端档不该出现它，空列表时随 'list' 子页一起隐藏。
        # 左右 10px 对齐 PreferencesPage clamp 的列表卡片边缘（全侧栏统一
        # 10px 边缘线）；底距 6px 对齐 git 页内容的行距节奏（顶部呼吸由
        # 工具栏 padding 提供）。
        self.send_all_button = Gtk.Button()
        send_all_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        send_all_box.set_halign(Gtk.Align.CENTER)
        send_all_box.append(Gtk.Image(icon_name='mail-send-symbolic'))
        send_all_box.append(Gtk.Label(label=_('Send All')))
        self.send_all_button.set_child(send_all_box)
        self.send_all_button.add_css_class('suggested-action')
        self.send_all_button.set_margin_start(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        self.send_all_button.set_margin_end(UIZoomManager.scale_px(10))
        self.send_all_button.set_margin_bottom(UIZoomManager.scale_px(6))

        # 与 document structure 页同款：PreferencesPage 自带滚动与边距，
        # ListBox 不 vexpand → 只占内容高度，下方空白是背景而非列表延伸。
        self.list_page = create_scaled_preferences_page()
        self.list_group = Adw.PreferencesGroup()
        self.list_group.add_css_class('sidebar-section-group')
        self.list_box = Gtk.ListBox()
        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list_box.add_css_class('boxed-list')
        self.list_group.add(self.list_box)
        self.list_page.add(self.list_group)
        # 列表页 vexpand 吃掉按钮行以下的剩余高度：长列表在其内部
        # ScrolledWindow 滚动，Send All 固定在顶不随内容滚走。
        self.list_page.set_vexpand(True)
        list_wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        list_wrapper.set_vexpand(True)
        list_wrapper.append(self.send_all_button)
        list_wrapper.append(self.list_page)
        self.list_stack = Gtk.Stack()
        self.list_stack.set_vexpand(True)
        self.list_stack.add_named(list_wrapper, 'list')

        self.empty_status = Adw.StatusPage()
        # 与批注档位同款图标，空态和工具栏指向同一对象。
        self.empty_status.set_icon_name('comment-symbolic')
        self.empty_status.set_title(_('No Annotations'))
        self.empty_status.set_description(_(
            'Select text in the editor and use the right-click menu or shortcut to add an AI annotation'))
        # 与 document structure 空状态同款外观（48px 图标 / 紧凑字号）。
        self.empty_status.add_css_class('compact')
        self.empty_status.add_css_class('sidebar-empty-state')
        self.empty_status.set_vexpand(True)
        child = self.empty_status.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.ScrolledWindow):
                child.set_propagate_natural_height(True)
                break
            child = child.get_next_sibling()
        self.list_stack.add_named(self.empty_status, 'empty')

        self.history_empty_status = Adw.StatusPage()
        self.history_empty_status.set_icon_name('mail-send-symbolic')
        self.history_empty_status.set_title(_('No History'))
        self.history_empty_status.set_description(_(
            'Sent annotations will appear here'))
        self.history_empty_status.add_css_class('compact')
        self.history_empty_status.add_css_class('sidebar-empty-state')
        self.history_empty_status.set_vexpand(True)
        child = self.history_empty_status.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.ScrolledWindow):
                child.set_propagate_natural_height(True)
                break
            child = child.get_next_sibling()
        self.list_stack.add_named(self.history_empty_status, 'history_empty')
        self.list_stack.set_visible_child_name('empty')

        annotations_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        annotations_view.set_vexpand(True)
        annotations_view.append(self.list_tabs_tools)
        annotations_view.append(self.list_stack)
        self.content_stack.add_titled_with_icon(
            annotations_view, 'annotations', self._view_tooltip('annotations'),
            dict(AI_VIEW_OPTIONS)['annotations'])
        self._attach_agent_panel()
        self._apply_view_tooltips()
        self.append(self.content_stack)

    # ---- 内嵌终端档位 / 面板显隐 ----

    def _view_tooltip(self, name):
        '''档位 tooltip 与无障碍名（字面量 _() 供 xgettext 提取）。'''
        if name == 'annotations':
            return _('Annotations')
        return _('Agent Terminal')

    def _apply_view_tooltips(self):
        '''给当前已挂入栈的档位补 tooltip（含无障碍名）。'''
        for name, _icon_name in AI_VIEW_OPTIONS:
            if self.content_stack.get_child_by_name(name) is not None:
                set_page_tooltip(
                    self.view_toggle, self.content_stack, name,
                    self._view_tooltip(name))

    def _remove_agent_placeholder(self):
        '''移除弹出态用来保留 agent 档位的空占位页。'''
        if self.content_stack.get_child_by_name('agent') is self._agent_placeholder:
            self.content_stack.remove(self._agent_placeholder)

    def _attach_agent_panel(self):
        '''把终端面板装回内容栈（若尚未挂入），并移除占位页。'''
        self._remove_agent_placeholder()
        if not self._agent_panel_attached:
            self.content_stack.add_titled_with_icon(
                self.terminal_panel, 'agent', self._view_tooltip('agent'),
                dict(AI_VIEW_OPTIONS)['agent'])
            self._agent_panel_attached = True

    def _detach_agent_panel(self):
        '''把终端面板从内容栈摘下（reparent 前必须无父）。'''
        if self._agent_panel_attached:
            self.content_stack.remove(self.terminal_panel)
            self._agent_panel_attached = False

    def set_agent_panel_visible(self, visible):
        '''按内嵌终端可用性摘/补 agent 档与终端面板。

        关闭时档位弹回批注、终端与占位页摘出；打开时补回终端页，初始仍落
        批注档。弹出独立窗口时 terminal_panel 已由 detach_agent_panel()
        摘出（栈里是占位页），这里不重复处理。

        只剩批注一档时内部切换组不再有可切选项，整组隐藏（与侧栏面板
        切换器不同：后者右侧始终有其它面板可切，这里单按钮无意义）。
        '''
        if visible:
            self._attach_agent_panel()
            self._apply_view_tooltips()
            self.view_toggle.set_visible(True)
        else:
            self._detach_agent_panel()
            self._remove_agent_placeholder()
            if self.content_stack.get_child_by_name('annotations') is not None:
                self.content_stack.set_visible_child_name('annotations')
            self._apply_view_tooltips()
            self.view_toggle.set_visible(False)

    def has_agent_view(self):
        '''页内当前是否存在 agent 档位（内嵌终端可用且未被关闭）。'''
        return self.content_stack.get_child_by_name('agent') is not None

    def get_list_tab(self):
        name = self.list_toggle.get_active_name()
        return name if name in ('current', 'history') else 'current'

    # ---- 视图档位 / 内容栈 ----

    def set_content_view(self, name):
        '''切内容栈（'annotations' / 'agent'）。'''
        if self.content_stack.get_child_by_name(name) is not None:
            self.content_stack.set_visible_child_name(name)

    def set_active_view(self, name):
        '''程序化切档；栈可见页变化由控制器监听后处理（弹出态回退等）。'''
        self.set_content_view(name)

    def detach_agent_panel(self):
        '''弹出终端前从内容栈整体摘下（reparent 前必须无父），档位弹回批注。

        摘出 terminal_panel 后用空占位页保留 agent 档位，弹出态点击 agent
        档仍能触发控制器重新抬起独立窗口。'''
        had_agent_page = self.content_stack.get_child_by_name('agent') is not None
        if self.content_stack.get_child_by_name('annotations') is not None:
            self.content_stack.set_visible_child_name('annotations')
        self._detach_agent_panel()
        if had_agent_page and self.content_stack.get_child_by_name('agent') is None:
            self.content_stack.add_titled_with_icon(
                self._agent_placeholder, 'agent', self._view_tooltip('agent'),
                dict(AI_VIEW_OPTIONS)['agent'])
            self._apply_view_tooltips()

    def attach_agent_panel(self):
        '''收回终端：移除占位页、装回内容栈并切到终端档。'''
        self._attach_agent_panel()
        self._apply_view_tooltips()
        self.set_active_view('agent')

    def set_has_annotations(self, has_annotations, tab='current'):
        # Send All 只属于 Current 档：空态子页或 History 档都隐藏。
        self.send_all_button.set_visible(
            bool(has_annotations) and tab == 'current')
        if has_annotations:
            self.list_stack.set_visible_child_name('list')
        elif tab == 'history':
            self.list_stack.set_visible_child_name('history_empty')
        else:
            self.list_stack.set_visible_child_name('empty')
