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

'''行内警告：警告图标 + 警告色可换行文字。

docs/ui-guidelines.md §8.3.5：行内警告统一用 ``dialog-warning-symbolic``
加 ``.warning`` 色文字、默认字号；调用方只负责放入布局与显隐/改字。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.app.ui_zoom import UIZoomManager


class InlineWarning(Gtk.Box):
    '''警告图标 + 警告色可换行文字；set_text() 改字，set_visible() 显隐。'''

    def __init__(self, text=''):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.HORIZONTAL)
        self.set_spacing(UIZoomManager.scale_px(6))
        icon = Gtk.Image.new_from_icon_name('dialog-warning-symbolic')
        icon.set_valign(Gtk.Align.START)
        # 2px：图标盒顶与多行 wrap 文字首行顶的视觉对齐（§2.2 光学例外）。
        icon.set_margin_top(UIZoomManager.scale_px(2))
        icon.add_css_class('warning')
        self.label = Gtk.Label(label=text)
        self.label.set_wrap(True)
        self.label.set_xalign(0)
        self.label.add_css_class('warning')
        self.append(icon)
        self.append(self.label)

    def set_text(self, text):
        self.label.set_text(text)
