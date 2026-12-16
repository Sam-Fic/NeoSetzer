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

import xml.etree.ElementTree as ET
import os

from setzer.helpers import a11y
from setzer.helpers import animation_prefs
from setzer.helpers.clamp import create_scaled_preferences_page
from setzer.widgets.search_entry.search_entry import SearchEntry
from setzer.app.service_locator import ServiceLocator
from setzer.workspace.sidebar.sidebar_viewgtk import build_panel_switch_group


# Recent 档位的 name。Recent 没有独立符号目录（数据来自当前文档的
# recent_symbols），不进 symbols_lists，故单独加一档；逻辑层按此 name 与
# 分组标题互相映射，避免和 symbol folder 名混淆。
RECENT_TOGGLE_NAME = 'recent'


class SymbolsPageView(Gtk.Box):

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)

        # 顶部内嵌工具栏：左侧行首查找切换按钮，右侧顶层面板切换器。
        # 外观由 .sidebar-toolbar 与 Document Structure 页统一。
        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.toolbar.add_css_class('sidebar-toolbar')
        self.toolbar.set_valign(Gtk.Align.START)
        self.toolbar.set_halign(Gtk.Align.FILL)

        self.search_button = Gtk.ToggleButton()
        self.search_button.set_icon_name('edit-find-symbolic')
        self.search_button.set_can_focus(True)
        self.search_button.add_css_class('flat')
        self.search_button.set_tooltip_text(_('Search Symbols'))
        self.search_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Search Symbols')])
        self.toolbar.append(self.search_button)

        # 弹性隔断：把顶层面板切换器推到右侧（与 Document Structure 页同构）。
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        self.toolbar.append(spacer)

        # 与 Document Structure 页同款的面板切换器（互为镜像，见 sidebar_viewgtk）。
        self.switch_group = build_panel_switch_group()
        self.toolbar.append(self.switch_group)

        # 第二行：Recent + 六个符号分类的图标档（Adw.ToggleGroup，当前档随
        # 滚动高亮，点击滚动到对应分类）。档位静态（ToggleGroup 不支持动态
        # 增删，见 adw-toggle-banner-api 记忆），故 Favorites 不做档位（无收藏
        # 时整组隐藏，静态档位会指向不存在的分区）；Recent 排在首位单独加一
        # 档，档位本身不动，只由 SymbolsPage 控制它可不可点（空 Recent 无落点）。
        # .subview-row 顶距归零：行间空隙由第一行的 6px 底距单独承担。
        self.category_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.category_toolbar.add_css_class('sidebar-toolbar')
        self.category_toolbar.add_css_class('subview-row')
        self.category_switch_group = Adw.ToggleGroup()
        self.category_switch_group.set_valign(Gtk.Align.CENTER)
        self.category_switch_group.set_homogeneous(True)
        self.category_switch_group.set_hexpand(True)
        self.category_toolbar.append(self.category_switch_group)

        self.search_revealer = Gtk.Revealer()
        # Gtk.Revealer 的默认过渡就是 SLIDE_DOWN/250ms；显式登记一次，让它
        # 跟随「减弱动画」偏好（不登记则无从改回 NONE）。
        animation_prefs.set_transition(
            self.search_revealer, Gtk.RevealerTransitionType.SLIDE_DOWN, 250)
        self.search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.search_box.add_css_class('sidebar-search-bar')

        self.search_entry = SearchEntry()
        self.search_entry.set_hexpand(True)
        self.search_box.append(self.search_entry)

        self.search_revealer.set_child(self.search_box)

        # 工具栏包进 Gtk.WindowHandle：侧栏顶部不是窗口标题栏，否则整条
        # 工具栏不可拖动窗口（issue #15）。WindowHandle 提供与标题栏一致的
        # 空白处拖动 / 双击最大化行为，按钮等子控件仍照常接收点击。
        self.toolbar_handle = Gtk.WindowHandle()
        self.toolbar_handle.set_child(self.toolbar)
        self.category_toolbar_handle = Gtk.WindowHandle()
        self.category_toolbar_handle.set_child(self.category_toolbar)

        self.append(self.toolbar_handle)
        self.append(self.category_toolbar_handle)
        self.append(self.search_revealer)

        # Adw.PreferencesPage 提供原生分组标题与滚动；其内部第一个子控件是
        # Gtk.ScrolledWindow，逻辑层通过 self.scrolled_window 访问其 vadjustment。
        self.page = create_scaled_preferences_page()
        # 供 style_gtk.css 覆写 clamp 水平边距到 10px（与工具栏边缘同线）。
        self.page.add_css_class('symbols-page')
        self.page.set_vexpand(True)

        self.no_results_status = Adw.StatusPage()
        self.no_results_status.add_css_class('compact')
        self.no_results_status.add_css_class('sidebar-empty-state')
        self.no_results_status.set_icon_name('action-unavailable-symbolic')
        self.no_results_status.set_title(_('No Results'))
        self.no_results_status.set_vexpand(True)
        self.no_results_status.set_valign(Gtk.Align.CENTER)

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        animation_prefs.set_transition(
            self.content_stack, Gtk.StackTransitionType.CROSSFADE, 150)
        self.content_stack.add_named(self.page, 'content')
        self.content_stack.add_named(self.no_results_status, 'no-results')
        self.append(self.content_stack)

        self.scrolled_window = self.page.get_first_child()

        self.symbols_views = list()
        self.labels = list()          # Adw.PreferencesGroup 引用，供滚动导航取 y 偏移
        self.placeholders = list()    # 与 labels 对应的 group（搜索过滤时统一显隐）

        self.symbols_view_recent = Gtk.FlowBox()
        self.symbols_view_recent.add_css_class('symbols-flowbox')
        self.symbols_view_recent.set_homogeneous(False)
        self.symbols_view_recent.set_valign(Gtk.Align.START)
        # 关闭选中态：插入符号后不残留高亮（child-activated 仍会正常触发）。
        self.symbols_view_recent.set_selection_mode(Gtk.SelectionMode.NONE)
        # 空 Recent 由 SymbolsPage 整组隐藏：只留标题会白占首屏一截。
        self.recent_group = self.add_category(_('Recent'), self.symbols_view_recent)

        self.symbols_view_favorites = Gtk.FlowBox()
        self.symbols_view_favorites.add_css_class('symbols-flowbox')
        self.symbols_view_favorites.set_homogeneous(False)
        self.symbols_view_favorites.set_valign(Gtk.Align.START)
        self.symbols_view_favorites.set_selection_mode(Gtk.SelectionMode.NONE)
        # Favorites 放在 Recent 之前：用户最常点，减少滚动。空时由
        # SymbolsPage 控制可见性（无收藏则隐藏整个分类）。
        self.favorites_group = self.add_category(_('Favorites'), self.symbols_view_favorites)

        # 每项: [folder, icon_name(预留备用), label, symbol_width]。
        # 原实现第 4 项是 'SidebarSymbolsList("folder", width)' 字符串，再 eval()
        # 执行——eval 是反模式（无法静态分析、linter 无法追踪调用关系），且若
        # 将来改为从外部数据加载即成 RCE 入口。改为直接存 width 整数，在
        # init_symbols_lists 中直接调用构造函数。
        self.symbols_lists = list()
        self.symbols_lists.append(['greek_letters', 'own-symbols-greek-letters-symbolic', _('Greek Letters'), 25])
        self.symbols_lists.append(['arrows', 'own-symbols-arrows-symbolic', _('Arrows'), 48])
        self.symbols_lists.append(['relations', 'own-symbols-relations-symbolic', _('Relations'), 39])
        self.symbols_lists.append(['operators', 'own-symbols-operators-symbolic', _('Operators'), 47])
        self.symbols_lists.append(['misc_math', 'own-symbols-misc-math-symbolic', _('Misc. Math'), 42])
        self.symbols_lists.append(['misc_text', 'insert-text-symbolic', _('Misc. Symbols'), 38])

        # 分类档位：Recent 打头（对应页面首个分组），随后每分类一档
        # （图标 + tooltip），name 与 symbol folder 一致，供逻辑层做
        # name → group 映射。
        self.category_switch_group.add(
            Adw.Toggle(name=RECENT_TOGGLE_NAME,
                       icon_name='document-open-recent-symbolic',
                       tooltip=_('Recent')))
        for folder, icon_name, label, width in self.symbols_lists:
            self.category_switch_group.add(
                Adw.Toggle(name=folder, icon_name=icon_name, tooltip=label))
        # Adw.Toggle 是 model，无障碍名落在 ToggleGroup 内部的按钮子件上。
        a11y.label_toggle_group(self.category_switch_group)

        self.init_symbols_lists()

    def add_category(self, title, flowbox):
        group = Adw.PreferencesGroup()
        group.set_title(title)
        group.add(flowbox)
        self.page.add(group)
        self.labels.append(group)
        self.placeholders.append(group)
        return group

    def init_symbols_lists(self):
        for folder, icon, label, width in self.symbols_lists:
            symbols_list_view = SidebarSymbolsList(folder, width)
            self.add_category(label, symbols_list_view)
            self.symbols_views.append(symbols_list_view)


class SidebarSymbolsList(Gtk.FlowBox):

    def __init__(self, symbol_folder, symbol_width):
        Gtk.FlowBox.__init__(self)
        self.add_css_class('symbols-flowbox')

        self.symbol_folder = symbol_folder
        self.symbol_width = symbol_width

        self.size = None

        # symbols: icon name, latex code
        self.symbols = list()
        self.visible_symbols = list()

        self.set_homogeneous(False)
        self.set_valign(Gtk.Align.START)
        # 关闭选中态：插入符号后不残留高亮（child-activated 仍会正常触发）。
        self.set_selection_mode(Gtk.SelectionMode.NONE)

        resources_path = ServiceLocator.get_resources_path()
        if resources_path:
            xml_file = os.path.join(resources_path, 'symbols', symbol_folder + '.xml')
            try:
                xml_tree = ET.parse(xml_file)
                xml_root = xml_tree.getroot()
                for symbol_tag in xml_root:
                    self.symbols.append([symbol_tag.attrib['file'].rsplit('.')[0], symbol_tag.attrib['command'], symbol_tag.attrib.get('package', None), int(symbol_tag.attrib.get('original_width', 10)), int(symbol_tag.attrib.get('original_height', 10))])
            except (FileNotFoundError, ET.ParseError, KeyError, ValueError) as e:
                import sys
                print(f'Warning: Could not load symbols XML {xml_file}: {e}', file=sys.stderr)

        self.init_symbols_list()

    def init_symbols_list(self):
        for symbol in self.symbols:
            size = max(symbol[3], symbol[4])

            image = Gtk.Image(icon_name='sidebar-' + symbol[0] + '-symbolic')
            image.set_pixel_size(UIZoomManager.scale_px(int(size * 1.5)))
            tooltip_text = symbol[1]
            if symbol[2] != None:
                tooltip_text += ' (' + _('Package') + ': ' + symbol[2] + ')'
            image.set_tooltip_text(tooltip_text)

            # 用 Gtk.Button 包裹 Image 以获得原生按钮语义与键盘可达性，
            # 再放进 Gtk.FlowBoxChild；点击经 FlowBox 的 child-activated 信号处理。
            button = Gtk.Button(child=image)
            button.add_css_class('flat')
            # 点击不抢焦点：插入符号时焦点必须留在编辑器里，GtkSourceView
            # 只在有焦点时绘制插入光标（否则用户看到「光标消失」）。
            # 设 focus-on-click 而非 can-focus，键盘可达性不受影响。
            button.set_focus_on_click(False)
            button.set_tooltip_text(tooltip_text)
            label_prop = getattr(Gtk.AccessibleProperty, 'LABEL', None)
            # update_property 要求「属性列表 + 值列表」；早期传两个单值会
            # 抛 TypeError 并被 except 吞掉，整列符号按钮一直没有名字。
            a11y.update_property(
                button, label_prop, _('Insert') + ' ' + symbol[1])
            # 主列表符号的点击入口与 hover 预览（含右键菜单）由 SymbolsPage.wire_main_list_widgets
            # 在页面初始化完成后统一挂载：此时才能拿到 favorites 回调。
            child = Gtk.FlowBoxChild()
            child.set_child(button)
            # FlowBox 会把点击焦点拨到 child 上，同样会让编辑器丢光标。
            child.set_focus_on_click(False)
            child.symbol_data = symbol
            symbol.append(child)
            self.visible_symbols.append(symbol)
            self.insert(child, -1)
