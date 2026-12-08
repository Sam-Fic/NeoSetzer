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

'''窄窗浮层抽屉面板工具栏最左端的返回按钮。

窄窗（三栏平铺阈值以下，见 workspace_viewgtk 的动态 breakpoint）下左侧栏
折叠为限宽抽屉（抽屉外可点击收起）；右栏预览/帮助保留全宽覆盖内容区，
标题栏里的侧栏开关随之被挡住。GNOME 窄窗惯例（Nautilus /
Adw.NavigationSplitView）是在面板自己的工具栏行首放一个返回箭头，
本模块只负责该按钮的外观。

显示时机不在按钮内部判断：由主窗口按 preview_split 的 `collapsed` 以及
面板是否仍挂在侧栏 stack 的当前页同步（返回按钮只对覆盖式抽屉有意义，
宽窗 inline 侧栏不显示），详见 workspace_viewgtk._sync_preview_back_buttons。
文案复用既有 msgid 'Back'，不新增翻译条目。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.helpers import a11y


def create_panel_back_button():
    '''创建行首返回按钮：flat 纯图标 + tooltip / 无障碍名，默认隐藏。'''
    button = Gtk.Button(icon_name='go-previous-symbolic')
    button.add_css_class('flat')
    # 不能用 set_label：纯图标按钮，tooltip 与无障碍名复用同一文案
    # （ui-guidelines §4.3，避免新增 msgid）。
    button.set_tooltip_text(_('Back'))
    a11y.label_widget(button, _('Back'))
    button.set_visible(False)
    return button