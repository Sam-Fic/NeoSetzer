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

'''偏好设置页共用的动作控件工厂。

- ``create_install_button``：打开项目页/下载页的普通按钮，三张偏好页
  （Build / General / Editor）各自复制过一份，点击统一走
  ``uri_launcher.open_uri``（Flatpak 沙盒内也有效）。
- ``create_install_row``：Editor 页的「未安装」行（标题 + 复用副标题 +
  复制提示词图标 + 打开项目页按钮）。
- ``create_add_button``：PreferencesGroup 标题栏的加号按钮（图标 +
  tooltip + 无障碍 LABEL）。
- ``create_icon_button``：行尾纯图标按钮（图标 + tooltip + 无障碍 LABEL）。
'''

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

from setzer.helpers import a11y, uri_launcher


def create_install_button(label, uri, tooltip=None):
    '''与 PhiTeX「Upgrade」同款的普通按钮；点击用系统默认方式打开链接。'''
    button = Gtk.Button(label=label)
    button.set_valign(Gtk.Align.CENTER)
    if tooltip is not None:
        button.set_tooltip_text(tooltip)
        a11y.label_widget(button, tooltip)
    button.connect('clicked', lambda btn: uri_launcher.open_uri(uri, btn.get_root()))
    return button


def create_install_row(title, uri, link_label):
    '''「未安装」行：标题 + 复用副标题 + 复制提示词图标 + 打开项目页按钮。

    默认隐藏，由调用方按依赖探测结果显隐；返回 (行, 复制提示词按钮)，
    复制按钮由调用方连接 clicked。
    '''
    row = Adw.ActionRow()
    row.set_title(title)
    row.set_subtitle(_('Not found on this machine. Copy the instructions and hand them to an AI agent, or open the project page to install it yourself.'))
    copy_button = Gtk.Button()
    copy_button.set_icon_name('edit-copy-symbolic')
    copy_button.set_valign(Gtk.Align.CENTER)
    tooltip = _('Copy the installation instructions to the clipboard')
    copy_button.set_tooltip_text(tooltip)
    a11y.label_widget(copy_button, tooltip)
    row.add_suffix(copy_button)
    row.set_activatable_widget(copy_button)
    row.add_suffix(create_install_button(link_label, uri))
    row.set_visible(False)
    return row, copy_button


def create_icon_button(icon_name, label):
    '''行尾纯图标按钮：图标 + tooltip + 无障碍 LABEL，垂直居中。'''
    button = Gtk.Button()
    button.set_icon_name(icon_name)
    button.set_valign(Gtk.Align.CENTER)
    button.set_tooltip_text(label)
    a11y.label_widget(button, label)
    return button


def create_add_button(tooltip, flat=False):
    '''PreferencesGroup 标题栏的加号按钮：tooltip + 无障碍 LABEL。'''
    button = Gtk.Button.new_from_icon_name('list-add-symbolic')
    button.set_tooltip_text(tooltip)
    a11y.label_widget(button, tooltip)
    button.set_valign(Gtk.Align.CENTER)
    if flat:
        button.add_css_class('flat')
    return button
