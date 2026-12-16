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

from setzer.dialogs.helpers.dialog_viewgtk import DialogView


class AddRemovePackagesDialogView(DialogView):

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)

        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度 600：两段分组
        # 标题 + 约八行包条目，超出在唯一的滚动区里滚动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(600))
        self.set_can_focus(False)
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Add / Remove Packages')))

        # 设置页同款：分组标题 + boxed-list 卡片，左右留白放在滚动视口内，
        # 卡片投影不被裁切，滚动条也落在视口边缘留白里而不是盖住卡片。
        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_box.set_valign(Gtk.Align.START)
        self.content_box.set_margin_top(UIZoomManager.scale_px(12))
        self.content_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.content_box.set_margin_start(UIZoomManager.scale_px(12))
        self.content_box.set_margin_end(UIZoomManager.scale_px(12))
        self.content_box.set_spacing(UIZoomManager.scale_px(18))

        # 与设置页/命令面板相同的默认限宽（Adw.Clamp 默认 600/400，不手设）。
        content_clamp = Adw.Clamp()
        content_clamp.set_child(self.content_box)

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_vexpand(True)
        self.scrolled_window.set_child(content_clamp)
        self.topbox.append(self.scrolled_window)

        self.create_add_section()
        self.create_remove_section()

    def create_add_section(self):
        self.add_group = self.create_section(
            _('Available Packages'),
            _('Packages you can add to this document'))
        self.add_list = self.create_package_list()
        self.add_group.append(self.add_list)
        self.content_box.append(self.add_group)

    def create_remove_section(self):
        self.remove_group = self.create_section(
            _('Installed Packages'),
            _('Packages currently used by this document'))
        self.remove_list = self.create_package_list()
        self.remove_group.append(self.remove_list)
        self.content_box.append(self.remove_group)

    def create_section(self, title, description):
        '''分组标题 + 说明 + 卡片列表（对齐命令面板的分组卡片形态）。'''
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))

        title_label = Gtk.Label(label=title)
        title_label.add_css_class('heading')
        title_label.set_halign(Gtk.Align.START)
        header.append(title_label)

        description_label = Gtk.Label(label=description)
        description_label.add_css_class('dimmed')
        description_label.set_halign(Gtk.Align.START)
        description_label.set_wrap(True)
        header.append(description_label)

        section.append(header)
        return section

    def create_package_list(self):
        listbox = Gtk.ListBox()
        listbox.add_css_class('boxed-list')
        # 行动作由每行的 suffix 按钮承担，列表本身是纯展示列表。
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.set_sort_func(self.sort_function)
        return listbox

    def sort_function(self, row1, row2, user_data=None):
        val1 = row1.get_title().lower()
        val2 = row2.get_title().lower()

        if val1 > val2:
            return 1
        elif val1 == val2:
            return 0
        elif val1 < val2:
            return -1
