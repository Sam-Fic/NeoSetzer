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
from gi.repository import Adw, GLib, Gtk

from setzer.helpers import animation_prefs
from setzer.helpers.view_switcher import set_page_tooltip


# 侧栏各页的互斥切换档位：(面板名, 图标, 无障碍名/提示)。
# 面板名同时用作 Adw.ViewStack 的页面名与 Adw.ViewStackPage 的 name。
#
# 前四档提示文字经 _(label) 运行时查表翻译：msgid 与「偏好设置 → 快捷键」页里的
# 同名条目共用（page_shortcuts.py 中有字面量 _() 调用，xgettext 据此提取）。
# Collaboration 是新面板名，在下方 build 时显式 _() 提取。
PANEL_SWITCH_OPTIONS = (
    ('document_structure', 'view-list-symbolic', 'Document Structure'),
    ('git', 'xsi-git-symbolic', 'Git'),
    ('ai_agent', 'ai-slop-symbolic', 'AI Agent'),
    ('collaboration', 'connected-dots-symbolic', 'Collaboration'),
)


def _panel_switch_tooltip(name, label):
    if name == 'collaboration':
        return _('Collaboration')
    return _(label)


def build_panel_switch_group():
    '''构建侧栏面板切换器（Adw.InlineViewSwitcher 图标档）。

    图标档位 + 当前档高亮，取代原先「单个按钮、图标显示目标面板」的写法：
    两个面板同时可见、单击直达，也省掉了切换时改写按钮图标的逻辑。
    两页工具栏各放一个实例，由 register_switch_group() 绑定到
    Sidebar.stack（Adw.ViewStack）自动双向同步；未绑定前没有档位。
    '''
    switcher = Adw.InlineViewSwitcher()
    switcher.set_display_mode(Adw.InlineViewSwitcherDisplayMode.ICONS)
    # 不加 .flat：保留分段控件自带的底槽（.flat 会移除该背景，把它变成一排
    # 独立按钮）。底槽让两档的归属关系一眼可辨，与旁边 .flat 的导航/查找按钮
    # 也形成层次区分。
    switcher.set_valign(Gtk.Align.CENTER)
    switcher.set_homogeneous(True)
    return switcher


class Sidebar(Gtk.Box):

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)

        self.stack = Adw.ViewStack()
        # 关闭横向齐宽：隐藏一级页内容的最小宽度不再把当前可见页的左栏撑大。
        self.stack.set_hhomogeneous(False)
        self.stack.set_vexpand(True)
        animation_prefs.set_transition(
            self.stack, Gtk.StackTransitionType.CROSSFADE, 200)
        self.append(self.stack)

        # 面板名 -> 该页工具栏上的切换器。多个切换器绑定到同一个
        # Adw.ViewStack，高亮与切换由 libadwaita 自动同步；权威状态是
        # ViewStack 的可见页（而非某个本地布尔）。
        self.switch_groups = dict()
        # 面板名 -> Adw.ViewStackPage，供动态显隐与 tooltip 定位。
        self._pages = dict()
        # 面板名 -> 当前 tooltip 文本。页面增删/显隐会重建切换器内部按钮并
        # 清掉已设 tooltip，这里记住最新文本供重建后补回（含动态计数）。
        self._switch_tooltip_texts = {
            name: _panel_switch_tooltip(name, label)
            for name, _icon_name, label in PANEL_SWITCH_OPTIONS
        }
        # 仅用于区分「程序化写可见页」与「用户点击切换器」：前者不该再
        # 触发 sidebar.py 的 workspace.activate_sidebar_page()。
        self._syncing_switch = False

        # 各页顶部工具栏（含第二行子视图/分类行），供 measure_minimum_width()
        # 推导左栏宽度下限。
        self.toolbars = list()
        self._page_toolbars = dict()
        self._adaptive_width_idle = None
        self.stack.connect('notify::visible-child',
                           self._on_visible_child_changed)

    def _on_visible_child_changed(self, stack, pspec):
        self._schedule_adaptive_widths()

    def _apply_switch_tooltips(self, switcher):
        '''给已注册页面的档位补当前 tooltip（含无障碍名）。'''
        for name in self._pages:
            text = self._switch_tooltip_texts.get(name)
            if text is not None:
                set_page_tooltip(switcher, self.stack, name, text)

    def set_switch_tooltip(self, name, text):
        '''更新某面板档位的 tooltip（如 Collaboration 计数）并记住最新文本。'''
        self._switch_tooltip_texts[name] = text
        for switcher in self.switch_groups.values():
            set_page_tooltip(switcher, self.stack, name, text)

    def register_switch_group(self, name, group):
        '''登记某页工具栏上的面板切换器（见 build_panel_switch_group）。

        绑定到共享 ViewStack 后自动对齐当前可见页，即使注册晚于首次
        set_visible_child_name()（例如会话恢复先拨了页），高亮也不会停在
        默认档位上。'''
        self.switch_groups[name] = group
        group.set_stack(self.stack)
        self._apply_switch_tooltips(group)

    def set_visible_child_name(self, name):
        '''程序化切页（workspace 状态驱动）。未注册的页面名直接忽略。'''
        if self.stack.get_child_by_name(name) is None:
            return
        self._syncing_switch = True
        try:
            self.stack.set_visible_child_name(name)
        finally:
            self._syncing_switch = False
        self._schedule_adaptive_widths()

    def set_switch_option_visible(self, name, visible):
        '''显示/隐藏各页工具栏切换器里的某个面板档位。

        Adw.ViewStack 页面 visible=False 会自动隐藏切换器对应档位，不需要
        像 ToggleGroup 那样整组 remove 再 re-add。隐藏当前可见页时显式回落
        到 Document Structure，与 sidebar.py 的可用性回落保持一致。'''
        page = self._pages.get(name)
        if page is None:
            return
        self._syncing_switch = True
        try:
            was_active = self.stack.get_visible_child_name() == name
            page.set_visible(bool(visible))
            if (not visible and was_active
                    and self.stack.get_child_by_name('document_structure') is not None):
                self.stack.set_visible_child_name('document_structure')
        finally:
            self._syncing_switch = False
        # 页面显隐会重建切换器内部按钮并清掉 tooltip，补回最新文本。
        for switcher in self.switch_groups.values():
            self._apply_switch_tooltips(switcher)

    def add_named(self, child, name):
        spec = next((opt for opt in PANEL_SWITCH_OPTIONS if opt[0] == name), None)
        if spec is not None:
            _spec_name, icon_name, label = spec
            self.stack.add_titled_with_icon(
                child, name, _panel_switch_tooltip(name, label), icon_name)
        else:
            self.stack.add_named(child, name)
        self._pages[name] = self.stack.get_page(child)
        # 各页把工具栏放在不同属性上，这里按约定名登记实际存在的那些。
        page_toolbars = []
        for attribute_name in ('toolbar', 'subview_toolbar', 'category_toolbar'):
            toolbar = getattr(child, attribute_name, None)
            if toolbar is not None and toolbar not in self.toolbars:
                self.toolbars.append(toolbar)
            if toolbar is not None and toolbar not in page_toolbars:
                page_toolbars.append(toolbar)
        self._page_toolbars[name] = page_toolbars

    def measure_minimum_width(self):
        '''返回当前可见页顶部工具栏水平最小宽度的最大值（像素）。

        Adw.OverlaySplitView 的 sidebar-width-fraction 只给比例宽度，窄栏里
        工具栏按钮会被裁切。用工具栏自身的最小宽度作为侧栏宽度请求，下限就
        随字体、缩放和按钮数量自适应，不必维护一组固定像素档位。
        只测量当前可见页的已登记工具栏：Git / AI 等页第一行同时放了页内两档
        切换器与五档主面板切换器，它们的工具栏较宽；若把所有页工具栏（含
        隐藏页）无条件取最大值，会把 Collaboration 等窄栏页的最小宽度也撑大。
        未找到当前页工具栏时回退到全部已登记工具栏。隐藏页测得的非正值忽略。
        '''
        width = 0
        current_name = self.stack.get_visible_child_name()
        toolbars = self._page_toolbars.get(current_name) or self.toolbars
        for toolbar in toolbars:
            # 从未挂到窗口树上的工具栏对象（或已解挂对象）不参与侧栏下限。
            if toolbar.get_root() is None:
                continue
            result = toolbar.measure(Gtk.Orientation.HORIZONTAL, -1)
            minimum = result[0]
            if minimum > width:
                width = minimum
        return width

    def _schedule_adaptive_widths(self):
        '''切页后异步刷新主窗口左栏宽度下限（若主窗口提供该入口）。'''
        if self._adaptive_width_idle is not None:
            return
        self._adaptive_width_idle = GLib.idle_add(self._do_refresh_adaptive_widths)

    def _do_refresh_adaptive_widths(self):
        self._adaptive_width_idle = None
        window = self.get_root()
        if window is not None and hasattr(window, '_schedule_adaptive_widths'):
            window._schedule_adaptive_widths()
        return False

    def get_visible_child(self):
        return self.stack.get_visible_child()
