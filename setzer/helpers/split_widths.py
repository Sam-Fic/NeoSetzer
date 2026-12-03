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

'''侧栏宽度占比的共用范围与拖动换算。

左右范围与偏好设置外观页的滑杆一致。这里只计算“请求的 fraction”；
Adw.OverlaySplitView 仍会根据侧栏自身和内容的最小宽度做最终分配钳制。
本模块不导入 GTK，供无显示环境的单元测试直接使用。
'''

SIDEBAR_MIN_FRACTION = 0.10
SIDEBAR_MAX_FRACTION = 0.45
PREVIEW_MIN_FRACTION = 0.15
PREVIEW_MAX_FRACTION = 0.85


def clamp_fraction(fraction, minimum, maximum):
    '''把宽度占比限制在 [minimum, maximum]；NaN 等非有限值回退到下限。'''
    try:
        value = float(fraction)
    except (TypeError, ValueError):
        return minimum
    if value != value or value == float('inf') or value == float('-inf'):
        return minimum
    return min(maximum, max(minimum, value))


def fraction_from_drag(start_width, offset_x, total_width, sidebar_at_start,
                       minimum, maximum):
    '''从拖动起点的侧栏实际像素宽计算新的宽度占比。

    `offset_x` 是指针相对 drag-begin 的水平位移。左栏（start）向右拖增宽；
    右栏（end）向右拖变窄。RTL 布局由调用方先镜像方向，再传入位置语义。

    以实际宽度而不是保存的 fraction 为起点：当 Adw 因最小宽度没有按
    fraction 分配时，这样可避免第一次拖动产生突然跳变。
    '''
    if total_width is None or total_width <= 0:
        return None
    if start_width is None or start_width < 0:
        return None
    delta = offset_x if sidebar_at_start else -offset_x
    new_width = max(0.0, start_width + delta)
    return clamp_fraction(new_width / total_width, minimum, maximum)
