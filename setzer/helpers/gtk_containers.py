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

'''容器挂载的 reparent 契约。

预览面板会在三处之间搬移：右栏的 `preview_sidebar_overlay`
（Gtk.Overlay）、全窗口演示层（Gtk.Box）、独立预览窗口的内容区
（Gtk.Box）。带父控件的 append / set_child 会被 GTK 静默丢弃，所以搬移
前必须先 `unparent()`（见 pdf_preview_window.set_panel 等调用点）。

Gtk.Overlay 还多一层坑：`child.unparent()` 之后 overlay 仍持有该 child
的内部引用——`overlay.get_child()` 依旧返回它，而 `child.get_parent()`
已是 None。此时直接 `overlay.set_child(child)` 会被当成「已经有子件」
静默丢弃，child 变成孤儿：面板从右栏消失且不报错。必须先
`set_child(None)` 打断残留引用。
'''

def clear_overlay_child(overlay):
    '''清掉 overlay 的子件（含 unparent 之后残留的旧引用）。'''
    if overlay.get_child() is not None:
        overlay.set_child(None)


def attach_overlay_child(overlay, child):
    '''把 child 设为 overlay 的唯一子件，先清掉 GTK 残留的旧引用。'''
    clear_overlay_child(overlay)
    overlay.set_child(child)
