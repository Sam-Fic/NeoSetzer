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

'''Adw.InlineViewSwitcher 逐档 tooltip 与无障碍名补全。

libadwaita 1.9 的 Adw.InlineViewSwitcher 只暴露 stack / display-mode /
homogeneous / can-shrink，没有逐档 tooltip 入口（Adw.ViewStackPage 只有
title，没有 tooltip）。它内部是一个私有的 Adw.ToggleGroup（首子件），按钮
子件顺序与 ViewStack 中**可见**页面的顺序一一对应（页面 visible=False 时
libadwaita 会移除对应按钮，且页面增删/显隐会重建按钮并清掉已设 tooltip），
所以这里按「页面 name → 可见页序号 → 第 N 个按钮」定位内部按钮，补
tooltip 与无障碍名。调用方在页面增删/显隐之后需要重新调用一次。

本模块不 import gi（无显示环境的单元测试可直接使用），与 a11y 模块一样
靠 duck typing 操作传入的控件；libadwaita 若改变内部结构，各入口返回
None / False 而不抛异常。
'''

from setzer.helpers import a11y


def _inner_group(switcher):
    '''取 InlineViewSwitcher 内部的 Adw.ToggleGroup（首子件）。'''
    if switcher is None:
        return None
    getter = getattr(switcher, 'get_first_child', None)
    if not callable(getter):
        return None
    try:
        group = getter()
    except (TypeError, AttributeError):
        return None
    if group is None or not hasattr(group, 'get_n_toggles'):
        return None
    return group


def _page_index(stack, name):
    '''按页面 name 在 ViewStack 可见页里的顺序取序号，找不到或不可见返回 None。

    隐藏页不会生成切换器按钮，因此序号只累计可见页。'''
    if stack is None or name is None:
        return None
    get_page = getattr(stack, 'get_page', None)
    if not callable(get_page):
        return None
    try:
        child = stack.get_first_child()
        index = 0
        while child is not None:
            page = get_page(child)
            if page is not None:
                visible = page.get_visible()
                if page.get_name() == name:
                    return index if visible else None
                if visible:
                    index += 1
            child = child.get_next_sibling()
    except (TypeError, AttributeError):
        return None
    return None


def _button_at(group, index):
    '''取 ToggleGroup 里第 index 个按钮子件（跳过分隔线等非按钮子件）。'''
    try:
        child = group.get_first_child()
        seen = 0
        while child is not None:
            # 与 a11y.label_toggle_group 同判据：按钮子件有 get_label /
            # update_property，分隔线没有。
            if hasattr(child, 'get_label') and hasattr(child, 'update_property'):
                if seen == index:
                    return child
                seen += 1
            child = child.get_next_sibling()
    except (TypeError, AttributeError):
        return None
    return None


def get_page_button(switcher, stack, name):
    '''返回 name 对应页在切换器里的内部按钮控件，定位不到返回 None。'''
    group = _inner_group(switcher)
    index = _page_index(stack, name)
    if group is None or index is None:
        return None
    try:
        if index >= group.get_n_toggles():
            return None
    except (TypeError, AttributeError):
        return None
    return _button_at(group, index)


def set_page_tooltip(switcher, stack, name, text):
    '''给档位设置 tooltip，并同步补无障碍名（纯图标档位依赖它朗读）。'''
    button = get_page_button(switcher, stack, name)
    if button is None:
        return False
    try:
        button.set_tooltip_text(text)
    except (TypeError, AttributeError):
        return False
    a11y.label_widget(button, text)
    return True
