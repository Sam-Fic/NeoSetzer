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

'''文本视图缓冲坐标 → 控件坐标的换算（helpers/text_view_geometry）。

用桩视图代替真 GtkSourceView：这里要锁的是「坐标到底怎么变」，不是
GTK 自己的滚动实现。真实视图的坑位记录在 docs/dev/gtk-pitfalls.md §4.4
（popover 挂在 source_view 上就必须用控件坐标，混用会把弹窗甩到窗口边缘）。

桩默认**不带** ``buffer_to_widget_coords``——这正是本机 GTK4 PyGObject 的
实际形态（只有 ``buffer_to_window_coords``），新名字在部分版本才出现，
所以两条路径都要有用例。
'''

import unittest

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.helpers.text_view_geometry import iter_widget_rect, location_widget_rect


class _Location:
    '''``get_iter_location()`` 的返回值：缓冲坐标 + 字符矩形。'''

    def __init__(self, x, y, width, height):
        self.x = x
        self.y = y
        self.width = width
        self.height = height


class _StubView:
    '''模拟 TextView 的坐标接口；滚动量只在换算里体现。'''

    def __init__(self, location, scroll_x=0, scroll_y=0, new_api=False):
        self._location = location
        self._scroll_x = scroll_x
        self._scroll_y = scroll_y
        self.window_type_calls = []
        if new_api:
            self.buffer_to_widget_coords = self._to_widget

    def _to_widget(self, x, y):
        return (x - self._scroll_x, y - self._scroll_y)

    def get_iter_location(self, text_iter):
        assert text_iter == 'iter'
        return self._location

    def buffer_to_window_coords(self, window_type, x, y):
        self.window_type_calls.append(window_type)
        return self._to_widget(x, y)


class TestLocationWidgetRect(unittest.TestCase):

    def test_scrolled_view_loses_the_scroll_offset(self):
        # 字符在缓冲第 500 行；视图已滚到 480 → 控件坐标只剩 20。
        view = _StubView(_Location(10, 500, 8, 16), scroll_y=480)
        rect = location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual((rect.x, rect.y), (10, 20))
        self.assertEqual((rect.width, rect.height), (8, 16))

    def test_horizontal_scroll_is_subtracted_too(self):
        view = _StubView(_Location(300, 40, 8, 16), scroll_x=250)
        rect = location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual((rect.x, rect.y), (50, 40))

    def test_zero_sized_character_still_gets_a_clickable_rect(self):
        # 空行/零宽字符：宽高为 0 的矩形会让 set_pointing_to 退化成整窗。
        view = _StubView(_Location(0, 0, 0, 0))
        rect = location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual((rect.width, rect.height), (1, 1))

    def test_widget_type_is_the_identity_window(self):
        view = _StubView(_Location(1, 2, 3, 4))
        location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual(view.window_type_calls, [Gtk.TextWindowType.WIDGET])

    def test_prefers_buffer_to_widget_coords_when_available(self):
        # 两个名字都在时（部分 PyGObject 版本）优先用新名字。
        view = _StubView(_Location(5, 6, 7, 8), scroll_y=4, new_api=True)
        rect = location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual((rect.x, rect.y), (5, 2))
        self.assertEqual(view.window_type_calls, [])

    def test_falls_back_on_views_without_the_new_api(self):
        view = _StubView(_Location(5, 6, 7, 8), scroll_y=4)
        rect = location_widget_rect(view, view.get_iter_location('iter'))
        self.assertEqual((rect.x, rect.y), (5, 2))

    def test_iter_helper_asks_the_view_for_the_location(self):
        view = _StubView(_Location(9, 90, 4, 12), scroll_y=80)
        rect = iter_widget_rect(view, 'iter')
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (9, 10, 4, 12))


if __name__ == '__main__':
    unittest.main()
