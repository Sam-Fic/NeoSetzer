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

'''侧栏宽度占比的共用范围、窗口最小宽度与窄窗折叠阈值。

左右范围与偏好设置外观页的滑杆一致。这里只计算“请求的 fraction”；
Adw.OverlaySplitView 仍会根据侧栏自身和内容的最小宽度做最终分配钳制。
本模块不导入 GTK，供无显示环境的单元测试直接使用。
'''

SIDEBAR_MIN_FRACTION = 0.10
SIDEBAR_MAX_FRACTION = 0.45
PREVIEW_MIN_FRACTION = 0.15
PREVIEW_MAX_FRACTION = 0.85

# 编辑器列（DocumentView）的最小宽度。workspace_viewgtk 用它计算「三栏
# 平铺」的窄窗折叠阈值，document_viewgtk 用它设置自身 size_request；
# 两处必须同源，避免阈值与真实中间列下限漂移。
EDITOR_MIN_WIDTH = 200

# 窄窗折叠抽屉的左栏宽度上限（sp）。
# Adw.OverlaySplitView 折叠时忽略 sidebar-width-fraction，改用
# max-sidebar-width；宽窗为了允许大比例拖动把 max 设成 4000，若不收窄，
# 窄窗抽屉会铺满整窗，抽屉外没有可点击的"外部"来关闭。320sp 是 GNOME
# 实用面板的常用上限，也放得下左侧栏各页工具栏与结构树缩进。
SIDEBAR_NARROW_MAX_WIDTH = 320

# 主窗口最小总宽度（逻辑像素）。窄窗折叠后只剩单栏编辑器，再窄下去会被
# 卡片边距（左右各 6px）、正文左右边距（各 12px）与行号槽吃掉，文本区
# 只剩个位数等宽字符，看起来就是被裁切。480 在扣掉这些后仍有约 400px
# 正文宽度（≈45 列默认等宽字体），同时保证 320sp 抽屉收起后外部留出
# 足够点击区域。窗口只限制宽度，不改变窄窗折叠阈值（阈值仍由三栏实测
# 最小宽决定）。
WINDOW_MIN_WIDTH = 480


def narrow_layout_threshold(left_min_width, right_min_width,
                            editor_min_width=EDITOR_MIN_WIDTH):
    '''三栏平铺所需的最小总宽（像素），低于它就折叠为覆盖式抽屉。

    左栏、右栏都取各自工具栏的实测最小宽度，中间列取编辑器列的
    size_request 下限。这个值随字体 / DPI / 缩放变化，取代原先写死的
    700px：固定阈值会在「其实已塞不下三栏」的宽度上继续挤压三列。
    '''
    return max(0, int(round(left_min_width + right_min_width
                            + editor_min_width)))


def left_sidebar_should_collapse(window_width, left_min_width,
                                 right_min_width, right_inline,
                                 left_preferred_width=None,
                                 editor_comfort_width=WINDOW_MIN_WIDTH):
    '''左侧栏是否应折叠为覆盖抽屉（比右侧更积极让位）。

    三栏平铺的绝对下限（left + EDITOR_MIN_WIDTH + right）只保证编辑器
    列不消失；右侧预览/帮助内联时，再要求编辑器至少保留
    WINDOW_MIN_WIDTH 的可用宽度。左侧按用户偏好的分栏宽度（不低于
    实测最小宽）计算，达不到就把左侧栏收成限宽抽屉，让预览、帮助和
    编辑器优先占位；窗口窄到连三栏最低配置都放不下时，左侧也必须折叠
    （右侧由 breakpoint 同时折叠）。
    '''
    if window_width <= narrow_layout_threshold(left_min_width,
                                               right_min_width):
        return True
    if not right_inline:
        return False
    left_width = (left_min_width if left_preferred_width is None
                  else max(left_min_width, left_preferred_width))
    return window_width <= (
        left_width + right_min_width + editor_comfort_width)


def clamp_fraction(fraction, minimum, maximum):
    '''把宽度占比限制在 [minimum, maximum]；NaN 等非有限值回退到下限。'''
    try:
        value = float(fraction)
    except (TypeError, ValueError):
        return minimum
    if value != value or value == float('inf') or value == float('-inf'):
        return minimum
    return min(maximum, max(minimum, value))


def fraction_from_drag(start_width, delta_x, total_width, sidebar_at_start,
                       minimum, maximum):
    '''从拖动起点的侧栏实际像素宽计算新的宽度占比。

    `delta_x` 是**指针**相对拖动起点的水平位移，必须取自事件的 surface
    坐标。不能直接用 GtkGestureDrag 的 offset：它相对热区控件原点计算，
    而热区会随分栏边界一起移动，偏移量里叠加了边界位移，会把拖动压成
    半速并在整数像素间来回抖动。

    左栏（start）向右拖增宽；右栏（end）向右拖变窄。RTL 由调用方先镜像
    方向。宽度按整数像素取整，与控件实际分配栅格一致，避免亚像素变化
    在相邻两帧之间反复取整。

    以实际宽度而不是保存的 fraction 为起点：当 Adw 因最小宽度没有按
    fraction 分配时，这样可避免第一次拖动产生突然跳变。
    '''
    if total_width is None or total_width <= 0:
        return None
    if start_width is None or start_width < 0:
        return None
    delta = delta_x if sidebar_at_start else -delta_x
    new_width = round(max(0.0, start_width + delta))
    return clamp_fraction(new_width / total_width, minimum, maximum)
