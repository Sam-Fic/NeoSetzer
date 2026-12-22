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
from gi.repository import Gdk, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import a11y
from setzer.helpers.split_widths import fraction_from_drag


# 8px 命中区贴在内容/侧栏边界内侧；视觉上仍无任何线条或背景。
HANDLE_WIDTH = 8
# 键盘调宽：方向键 10px，Shift+方向键 1px（与 Gtk.Paned 的分隔条手感一致）。
KEYBOARD_STEP = 10
KEYBOARD_FINE_STEP = 1
# 光标名缓存哨兵：None 本身表示“默认光标”，需与“尚未设置”区分。
_CURSOR_UNSET = object()


class SplitResizeHandle(Gtk.Box):

    def __init__(self, split_view, position, minimum_fraction, maximum_fraction):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.HORIZONTAL)
        self.set_size_request(UIZoomManager.scale_px(HANDLE_WIDTH), -1)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.FILL)
        self.set_vexpand(True)
        # 这个热区是“可调分隔条”：除鼠标拖动外必须还有键盘路径（§4.3），
        # 否则侧栏宽度只能靠鼠标改。键盘焦点用 :focus-visible 画出来。
        self.set_can_focus(True)
        self.add_css_class('split-resize-handle')

        self._split_view = split_view
        self._position = position
        self._minimum_fraction = minimum_fraction
        self._maximum_fraction = maximum_fraction
        self._drag_start_width = 0
        self._drag_total_width = 0
        self._drag_sidebar_at_start = True
        # 拖动起点指针位置，取自事件 surface 坐标（见 _pointer_surface_x）。
        self._drag_start_x = None
        self._dragging = False
        self._hovered = False
        self._cursor_name = _CURSOR_UNSET
        # 拖动期间的实际写入按帧合并：手势事件可能远高于刷新率，逐个写
        # sidebar-width-fraction 会重复触发通知与整窗布局请求。这里只记录
        # 最新目标值，由 frame tick 每帧最多应用一次。
        self._pending_fraction = None
        self._tick_id = None
        self._drag_state_callback = None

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

        key = Gtk.EventControllerKey()
        key.connect('key-pressed', self._on_key_pressed)
        self.add_controller(key)

        split_view.connect('notify::collapsed', self._on_split_state_changed)
        split_view.connect('notify::show-sidebar', self._on_split_state_changed)
        split_view.connect('notify::sidebar-width-fraction',
                           self._on_width_fraction_changed)
        split_view.connect('direction-changed', self._on_direction_changed)
        self._init_accessibility()
        self._update_alignment()
        self.set_visible(self._is_active())

    def _init_accessibility(self):
        '''分隔条角色 + 名称 + 当前值，供读屏用户键盘调整。'''
        try:
            self.set_accessible_role(Gtk.AccessibleRole.SEPARATOR)
        except AttributeError:
            pass
        a11y.update_property(
            self, getattr(Gtk.AccessibleProperty, 'LABEL', None),
            _('Sidebar width'))
        a11y.update_property(
            self, getattr(Gtk.AccessibleProperty, 'VALUE_MIN', None),
            float(self._minimum_fraction))
        a11y.update_property(
            self, getattr(Gtk.AccessibleProperty, 'VALUE_MAX', None),
            float(self._maximum_fraction))
        self._update_accessible_value()

    def _update_accessible_value(self):
        try:
            fraction = self._split_view.get_sidebar_width_fraction()
        except AttributeError:
            return
        a11y.update_property(
            self, getattr(Gtk.AccessibleProperty, 'VALUE_NOW', None),
            float(fraction))

    def _on_width_fraction_changed(self, split_view, pspec):
        self._update_accessible_value()

    def _on_key_pressed(self, controller, keyval, keycode, state):
        '''左右方向键调宽（Shift 精调）。返回 True 表示事件已消费。'''
        if keyval not in (Gdk.KEY_Left, Gdk.KEY_Right):
            return False
        if not self._is_active():
            return False
        sidebar = self._split_view.get_sidebar()
        if sidebar is None:
            return False
        step = UIZoomManager.scale_px(
            KEYBOARD_FINE_STEP
            if state & Gdk.ModifierType.SHIFT_MASK else KEYBOARD_STEP)
        offset = -step if keyval == Gdk.KEY_Left else step
        fraction = fraction_from_drag(
            sidebar.get_allocated_width(), offset,
            self._split_view.get_width(), self._sidebar_at_start(),
            self._minimum_fraction, self._maximum_fraction)
        if fraction is None:
            return False
        self._split_view.set_sidebar_width_fraction(fraction)
        self._update_accessible_value()
        return True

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

    def _pointer_surface_x(self, gesture):
        '''当前指针在 surface 坐标系中的 x；取不到时返回 None。

        热区会随分栏边界移动，而 GtkGestureDrag 的 offset 相对控件原点，
        里面必然叠加了边界的位移。改用事件自带的 surface 坐标，它只随
        窗口移动，分栏变化不会污染指针位移。
        '''
        event = gesture.get_current_event()
        if event is None:
            return None
        position = event.get_position()
        if not position or not position[0]:
            return None
        return position[1]

    def _set_cursor_name(self, name):
        # 每次 motion 都 set_cursor_from_name 会重复创建光标对象；
        # 名称不变时直接跳过，避免在高频事件下产生光标闪烁。
        if self._cursor_name == name:
            return
        self._cursor_name = name
        self.set_cursor_from_name(name)

    def _update_cursor(self):
        if self._dragging or (self._hovered and self._is_active()):
            self._set_cursor_name('col-resize')
        else:
            self._set_cursor_name(None)

    def _on_pointer_enter(self, controller, x, y):
        self._hovered = True
        if not self._dragging:
            self._update_cursor()

    def _on_pointer_motion(self, controller, x, y):
        self._hovered = True
        # 拖动中保持 col-resize 光标，逐事件重复设置没有意义。
        if not self._dragging:
            self._update_cursor()

    def _on_pointer_leave(self, controller):
        self._hovered = False
        self._update_cursor()

    def set_drag_state_callback(self, callback):
        '''拖动开始/结束时回调 callback(dragging: bool)，供预览冻结快照使用。'''
        self._drag_state_callback = callback

    def _notify_drag_state(self, dragging):
        callback = self._drag_state_callback
        if callback is None:
            return
        try:
            callback(bool(dragging))
        except Exception:
            pass

    def _start_frame_updates(self):
        if self._tick_id is None:
            self._tick_id = self.add_tick_callback(self._on_frame_tick)

    def _stop_frame_updates(self):
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None
        self._pending_fraction = None

    def _apply_pending_fraction(self):
        fraction = self._pending_fraction
        self._pending_fraction = None
        if fraction is None:
            return
        if fraction != self._split_view.get_sidebar_width_fraction():
            self._split_view.set_sidebar_width_fraction(fraction)

    def _on_frame_tick(self, widget, frame_clock):
        # 拖动结束或侧栏被折叠后停掉回调，避免空转。
        if not self._dragging:
            self._tick_id = None
            return GLib.SOURCE_REMOVE
        self._apply_pending_fraction()
        return GLib.SOURCE_CONTINUE

    def _on_drag_begin(self, gesture, start_x, start_y):
        if not self._is_active():
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return

        sidebar = self._split_view.get_sidebar()
        if sidebar is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        pointer_x = self._pointer_surface_x(gesture)
        if pointer_x is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag_start_x = pointer_x
        self._drag_start_width = sidebar.get_allocated_width()
        self._drag_total_width = self._split_view.get_width()
        self._drag_sidebar_at_start = self._sidebar_at_start()
        self._dragging = True
        self._pending_fraction = None
        self._update_cursor()
        self._start_frame_updates()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._notify_drag_state(True)

    def _on_drag_update(self, gesture, offset_x, offset_y):
        if not self._dragging or self._drag_start_x is None:
            return
        pointer_x = self._pointer_surface_x(gesture)
        if pointer_x is None:
            return
        self._pending_fraction = fraction_from_drag(
            self._drag_start_width,
            pointer_x - self._drag_start_x,
            self._drag_total_width,
            self._drag_sidebar_at_start,
            self._minimum_fraction,
            self._maximum_fraction,
        )

    def _on_drag_end(self, gesture, offset_x, offset_y):
        if self._dragging:
            self._on_drag_update(gesture, offset_x, offset_y)
            # 补上最后一帧，避免松手时停在上一帧的位置。
            self._apply_pending_fraction()
        self._dragging = False
        self._drag_start_x = None
        self._stop_frame_updates()
        self._update_cursor()
        self._notify_drag_state(False)

    def _on_split_state_changed(self, split_view, pspec):
        if not self._is_active():
            was_dragging = self._dragging
            self._dragging = False
            self._hovered = False
            self._drag_start_x = None
            self._stop_frame_updates()
            if was_dragging:
                self._notify_drag_state(False)
        self.set_visible(self._is_active())
        self._update_cursor()
