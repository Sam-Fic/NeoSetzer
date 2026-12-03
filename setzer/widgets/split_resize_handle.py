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

'''Adw.OverlaySplitView 边缘的透明鼠标调宽热区。

libadwaita 没有可拖动分隔条。本组件不替代分栏布局，只把水平拖动换算成
现有 sidebar-width-fraction，因此折叠、动画、背景和宽度持久化仍由 Adw
与 workspace_presenter 负责。默认不绘制分隔线，避免改变现有外观。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.helpers.split_widths import fraction_from_drag


# 8px 命中区贴在内容/侧栏边界内侧；视觉上仍无任何线条或背景。
HANDLE_WIDTH = 8


class SplitResizeHandle(Gtk.Box):

    def __init__(self, split_view, position, minimum_fraction, maximum_fraction):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.HORIZONTAL)
        self.set_size_request(HANDLE_WIDTH, -1)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.FILL)
        self.set_vexpand(True)
        self.set_can_focus(False)

        self._split_view = split_view
        self._position = position
        self._minimum_fraction = minimum_fraction
        self._maximum_fraction = maximum_fraction
        self._drag_start_width = 0
        self._drag_total_width = 0
        self._drag_sidebar_at_start = True
        self._dragging = False
        self._hovered = False

        drag = Gtk.GestureDrag()
        drag.set_button(1)  # 只响应鼠标左键，右键菜单等事件继续放行。
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect('drag-begin', self._on_drag_begin)
        drag.connect('drag-update', self._on_drag_update)
        drag.connect('drag-end', self._on_drag_end)
        self.add_controller(drag)
        self._drag = drag

        motion = Gtk.EventControllerMotion()
        motion.connect('enter', self._on_pointer_enter)
        motion.connect('motion', self._on_pointer_motion)
        motion.connect('leave', self._on_pointer_leave)
        self.add_controller(motion)

        split_view.connect('notify::collapsed', self._on_split_state_changed)
        split_view.connect('notify::show-sidebar', self._on_split_state_changed)
        split_view.connect('direction-changed', self._on_direction_changed)
        self._update_alignment()
        self.set_visible(self._is_active())

    def _is_rtl(self):
        direction = self._split_view.get_direction()
        if direction == Gtk.TextDirection.NONE:
            direction = Gtk.Widget.get_default_direction()
        return direction == Gtk.TextDirection.RTL

    def _sidebar_at_start(self):
        '''返回视觉上的“侧栏在内容左侧”，并处理 RTL 的 PackType 镜像。'''
        at_start = self._position == Gtk.PackType.START
        if self._is_rtl():
            at_start = not at_start
        return at_start

    def _update_alignment(self):
        # START 栏的热区在内容靠侧栏一侧；END 栏的热区在侧栏靠内容一侧。
        # 两者在 LTR 下都对齐 START，RTL 下一起镜像到 END。
        at_start = self._sidebar_at_start()
        handle_at_start = (at_start if self._position == Gtk.PackType.START
                           else not at_start)
        self.set_halign(Gtk.Align.START if handle_at_start else Gtk.Align.END)

    def _on_direction_changed(self, widget, previous_direction):
        self._update_alignment()

    def _is_active(self):
        # 不检查 split_view 自身的 visible：主窗口尚未 present 时它也是
        # False，若据此初始化会让热区永久错过第一次状态同步。
        return (not self._split_view.get_collapsed()
                and self._split_view.get_show_sidebar())

    def _update_cursor(self):
        if self._dragging or (self._hovered and self._is_active()):
            self.set_cursor_from_name('col-resize')
        else:
            self.set_cursor_from_name(None)

    def _on_pointer_enter(self, controller, x, y):
        self._hovered = True
        self._update_cursor()

    def _on_pointer_motion(self, controller, x, y):
        self._hovered = True
        self._update_cursor()

    def _on_pointer_leave(self, controller):
        self._hovered = False
        self._update_cursor()

    def _on_drag_begin(self, gesture, start_x, start_y):
        if not self._is_active():
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return

        sidebar = self._split_view.get_sidebar()
        if sidebar is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag_start_width = sidebar.get_allocated_width()
        self._drag_total_width = self._split_view.get_width()
        self._drag_sidebar_at_start = self._sidebar_at_start()
        self._dragging = True
        self._update_cursor()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_drag_update(self, gesture, offset_x, offset_y):
        if not self._dragging:
            return
        fraction = fraction_from_drag(
            self._drag_start_width,
            offset_x,
            self._drag_total_width,
            self._drag_sidebar_at_start,
            self._minimum_fraction,
            self._maximum_fraction,
        )
        if fraction is not None:
            self._split_view.set_sidebar_width_fraction(fraction)

    def _on_drag_end(self, gesture, offset_x, offset_y):
        if self._dragging:
            self._on_drag_update(gesture, offset_x, offset_y)
        self._dragging = False
        self._update_cursor()

    def _on_split_state_changed(self, split_view, pspec):
        if not self._is_active():
            self._dragging = False
            self._hovered = False
        self.set_visible(self._is_active())
        self._update_cursor()
