#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''右键菜单（Gtk.PopoverMenu）运行时测试的共用工具。

**为什么要退化路径**：GtkPopover 只有在顶层窗口持有合成器焦点（seat 的
键盘 grab 拿得到）时才会 map。headless（Xvfb 无 WM）、锁屏、或本机 niri
当前没有焦点窗口时，present() 出去的窗口不会变成 active，菜单就永远停在
「visible 但未 map」——此时 GtkPopoverMenu 连子按钮都不构建（实测按钮数
恒为 0），「点第一个菜单项」这种断言无从下手。

判定分两档，两档都覆盖同一份生产代码：

1. 菜单真的 map 了：点真实按钮，走完整链路（含 GtkPopoverMenu 自己关闭）；
2. 菜单没 map：从菜单模型取出该项绑定的 GAction 直接激活，再 popdown()
   触发 'closed' → 生产侧的延迟清理。生产回调、目标快照、延迟解挂照常
   被执行，只有「合成器把菜单画出来」这一步不参与。

菜单项数量之类的结构契约走菜单模型（始终可用），不依赖 map。
'''

import time

from gi.repository import Gio, GLib


def pump_until(predicate, limit=1500, interval=0.004):
    '''迭代主循环直到 predicate 为真（固定 sleep 在高负载下不够）。'''
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        time.sleep(interval)
        if predicate():
            return True
    return False


def walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk_widgets(child)
        child = child.get_next_sibling()


def menu_buttons(popover):
    '''已构建的菜单按钮；菜单未 map 时会为空。'''
    return [widget for widget in walk_widgets(popover)
            if type(widget).__name__ == 'GtkModelButton']


def menu_items(popover):
    '''按显示顺序展开菜单模型，返回 [{label, action, target}]。'''
    model = popover.get_menu_model()
    items = []

    def walk(menu):
        for index in range(menu.get_n_items()):
            section = menu.get_item_link(index, Gio.MENU_LINK_SECTION)
            submenu = menu.get_item_link(index, Gio.MENU_LINK_SUBMENU)
            if section is not None:
                walk(section)
            elif submenu is not None:
                walk(submenu)
            else:
                items.append({
                    'label': menu.get_item_attribute_value(
                        index, 'label', None),
                    'action': menu.get_item_attribute_value(
                        index, 'action', None),
                    'target': menu.get_item_attribute_value(
                        index, 'target', None),
                })

    if model is not None:
        walk(model)
    return items


def wait_popover_shown(case, popover):
    '''等菜单弹出；返回 True 表示真的 map 了（可以点真实按钮）。

    不能拿 window.is_active() 当门槛：实测窗口已激活时菜单照样偶尔 map
    不了（合成器的 grab 被并行测试的其它窗口、指针位置或动画事务挡住）。
    所以这里只验证「popup() 被真正请求过」这个生产契约，画没画出来交给
    合成器，不在这里误报。
    '''
    if pump_until(popover.get_mapped, limit=250):
        return True
    case.assertTrue(popover.get_visible(), '菜单未请求显示（真实回归）')
    case.assertIsNotNone(popover.get_parent(), '菜单未挂到锚点（真实回归）')
    return False


def activate_menu_item(case, popover, index):
    '''触发第 index 个菜单项，覆盖菜单 map 与不 map 两种环境。'''
    buttons = menu_buttons(popover)
    if buttons:
        case.assertGreater(len(buttons), index, '菜单项数量不足')
        buttons[index].emit('clicked')
        return

    items = menu_items(popover)
    case.assertGreater(len(items), index, '菜单模型里缺少第 %d 项' % index)
    action = items[index]['action']
    case.assertTrue(action, '菜单项未绑定动作')
    activated = popover.activate_action(action, items[index]['target'])
    case.assertTrue(activated, '菜单动作 %s 激活失败' % action)
    popover.popdown()
