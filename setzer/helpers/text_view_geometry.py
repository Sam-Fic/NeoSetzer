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

'''文本视图的缓冲坐标 → 控件坐标换算。

``Gtk.TextView.get_iter_location()`` 返回的是**缓冲坐标**（与滚动位置
无关），而 ``Gtk.Popover.set_pointing_to()`` 要的是 popover 父控件坐标系
里的矩形。视图一旦滚动，两者就差出一个滚动量——直接拿 `get_iter_location`
的结果去 `set_pointing_to` 会指向"未滚动时"的位置，在长文档里表现为弹窗
贴着窗口顶边或指向别处（见 docs/dev/gtk-pitfalls.md §4.4）。

换算入口只有 ``buffer_to_window_coords``（GTK4 里 ``Gtk.TextWindowType``
已被合并，``WIDGET`` 是恒等窗口）；少数 PyGObject 版本另暴露
``buffer_to_widget_coords``，两者等价，优先用新名字。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk


def _buffer_to_widget(view, x, y):
    converter = getattr(view, 'buffer_to_widget_coords', None)
    if converter is not None:
        return converter(x, y)
    return view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, x, y)


def location_widget_rect(view, location):
    '''把 ``get_iter_location()`` 给的缓冲坐标矩形换成控件坐标矩形。'''

    x, y = _buffer_to_widget(view, location.x, location.y)
    rect = Gdk.Rectangle()
    rect.x = x
    rect.y = y
    rect.width = max(location.width, 1)
    rect.height = max(location.height, 1)
    return rect


def iter_widget_rect(view, text_iter):
    '''光标/文本迭代器所在字符的控件坐标矩形（popover 锚点）。'''

    return location_widget_rect(view, view.get_iter_location(text_iter))
