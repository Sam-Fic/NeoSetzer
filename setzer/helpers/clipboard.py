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

'''剪贴板写入与「复制按钮」瞬时反馈的统一出口。

全应用多处「复制说明 / 命令 / 链接」的按钮采用同一套就地反馈：把文本
写入剪贴板，顺手把按钮图标换成对勾，2 秒后还原（不弹 toast——按钮就在
鼠标下，换图标既不打断视线也不用等提示消失）。各处分别手写一份很容易
漏掉异常兜底或把还原时长写成不同值，统一走这里。

只读文本写入用 `Gdk.ContentProvider.new_for_value`（GTK4 推荐方式，
`clipboard.set()` 内部也是同一路径）。
'''

import gi

gi.require_version('Gtk', '4.0')

from gi.repository import Gdk, GLib

COPY_ICON = 'edit-copy-symbolic'
COPIED_ICON = 'object-select-symbolic'

# 对勾停留时长（秒）
FEEDBACK_TIMEOUT = 2


def copy_text(text, display=None):
    '''把纯文本写入剪贴板；成功返回 True，无显示服务或文本为空返回 False。'''
    if not text:
        return False
    if display is None:
        display = Gdk.Display.get_default()
    if display is None:
        return False
    try:
        display.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))
    except Exception:
        return False
    return True


def _reset_icon(button, icon_name):
    try:
        button.set_icon_name(icon_name)
    except Exception:
        pass
    return False


def copy_with_icon_feedback(button, text, icon_name=COPY_ICON,
                            done_icon_name=COPIED_ICON,
                            timeout=FEEDBACK_TIMEOUT):
    '''复制文本并就地切换按钮图标，timeout 秒后还原为 icon_name。

    复制失败（无显示服务）时不动按钮图标，返回 False。
    '''
    display = None
    if button is not None:
        try:
            display = button.get_display()
        except Exception:
            display = None
    if not copy_text(text, display=display):
        return False
    if button is not None:
        try:
            button.set_icon_name(done_icon_name)
            GLib.timeout_add_seconds(timeout, _reset_icon, button, icon_name)
        except Exception:
            pass
    return True
