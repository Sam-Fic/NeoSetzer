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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
gi.require_version('Graphene', '1.0')
gi.require_version('Gsk', '4.0')
from gi.repository import Gdk, Gio, GLib, Graphene, Gsk, Gtk, GtkSource

from setzer.app.color_manager import ColorManager
from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.cursors import adw_avatar_bright_rgb
from setzer.helpers import a11y
from setzer.settings.settings import OVERVIEW_MAP_SIZES
from setzer.widgets.split_resize_handle import (
    KEYBOARD_FINE_STEP, KEYBOARD_STEP)


# Narrower than the other handles, because it covers a part of the map.
HANDLE_WIDTH = 6

# The colored marks, as wide as the ones next to the line numbers.
MARK_WIDTH = 3
# Per-person collaborator cursor ticks on the outer edge of the map.
COLLABORATOR_MARK_WIDTH = 4
# Lines in the map can be lower than a pixel, their marks should still show.
MINIMUM_MARK_HEIGHT = 2
DELETED_MARK_SIZE = 5
# The viewport box stays visible even on a very long file.
MIN_VIEWPORT_HEIGHT = 4


def append_overview_map_sections(menu):
    '''Append the minimap toggle and vertical-size submenu to a Gio.Menu.'''
    toggle_section = Gio.Menu()
    toggle_section.append_item(Gio.MenuItem.new(
        _('Show Overview Map'), 'win.toggle-overview-map'))
    menu.append_section(None, toggle_section)

    size_submenu = Gio.Menu()
    for value, label in (
            ('proportional', _('Proportional')),
            ('fill', _('Fill')),
            ('fit', _('Fit'))):
        item = Gio.MenuItem.new(label, 'win.set-overview-map-size')
        item.set_action_and_target_value(
            'win.set-overview-map-size', GLib.Variant('s', value))
        size_submenu.append_item(item)
    size_section = Gio.Menu()
    size_section.append_submenu(_('Vertical Size'), size_submenu)
    menu.append_section(None, size_section)


class OverviewMapView(Gtk.Overlay):
    '''The map, with a transparent drag handle on its inner edge.'''

    def __init__(self, source_view):
        Gtk.Overlay.__init__(self)
        # on_resize(width, start_width, start_font_size), on_resize_done()
        # and on_reset() are set by OverviewMap.
        self.on_resize = None
        self.on_resize_done = None
        self.on_reset = None
        # get_marks(first_line, last_line) and get_mark_color(kind) as well.
        self.get_marks = None
        self.get_mark_color = None
        self._font_size = 0
        self._size_mode = 'proportional'
        self._slider_height_cache = None
        self._value_span_cache = None
        self._drag_box_height = None
        self._drag_value_span = None
        self._slider_refresh_id = None

        self.map = GtkSource.Map()
        self.map.set_view(source_view)
        self._source_view = source_view
        # Taken over from the editor. The editor font is set in CSS for
        # textview.monospace and would replace the tiny font of the map.
        self.map.set_monospace(False)
        # The font-desc property only knows whole points.
        self._font_provider = Gtk.CssProvider()
        self.map.get_style_context().add_provider(
            self._font_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)

        # Keep the text clear of the marks.
        self.map.set_left_margin(UIZoomManager.scale_px(MARK_WIDTH + 2))
        # GtkSourceMap places its native slider with one global ratio and
        # scrolls its own text on tick, which detaches from lines and marks
        # when narrow-map wrapping differs from the editor. Hide it and draw
        # our own box: in linear-track modes the box uses a cached/frozen
        # height and value span (never live lazy-layout upper estimates mid
        # drag), while the canvas transform from _map_view_transform() keeps
        # the editor's top visible point at the box top. Map is hosted at
        # full content height from (0, 0) so its own vadjustment stays 0.
        native_slider = self._get_slider()
        if native_slider is not None:
            native_slider.set_visible(False)
        self.canvas = _MinimapCanvas(self)
        self.canvas.append(self.map)
        self.set_child(self.canvas)

        self.viewport_box = Gtk.DrawingArea()
        self.viewport_box.set_can_target(False)
        self.viewport_box.set_draw_func(self._draw_viewport)
        self.add_overlay(self.viewport_box)

        self.marks = Gtk.DrawingArea()
        self.marks.set_halign(Gtk.Align.START)
        self.marks.set_can_target(False)
        self.marks.set_content_width(UIZoomManager.scale_px(DELETED_MARK_SIZE))
        self.marks.set_draw_func(self._draw_marks)
        self.add_overlay(self.marks)

        # Collaborator ticks live on the outer edge so they never cover the
        # error/warning/Git marks on the inner edge.
        self._collaborator_peers = []
        self.collaborator_marks = Gtk.DrawingArea()
        self.collaborator_marks.set_halign(Gtk.Align.END)
        self.collaborator_marks.set_can_target(False)
        self.collaborator_marks.set_content_width(
            UIZoomManager.scale_px(COLLABORATOR_MARK_WIDTH))
        self.collaborator_marks.set_draw_func(self._draw_collaborator_marks)
        self.add_overlay(self.collaborator_marks)

        self._editor_vadjustment = source_view.get_vadjustment()
        self._editor_vadj_handlers = [
            self._editor_vadjustment.connect(
                'value-changed', self._on_editor_vadj_value_changed),
            self._editor_vadjustment.connect(
                'changed', self._on_editor_vadj_changed),
        ]
        self._map_vadj_changed_handler = self.map.get_vadjustment().connect(
            'changed', self._on_editor_vadj_changed)
        self._buffer = source_view.get_buffer()
        self._buffer_handler = self._buffer.connect_after(
            'changed', self.queue_draw_marks)

        self.handle = OverviewMapResizeHandle(self)
        self.add_overlay(self.handle)

        # GtkSourceMap (up to 5.22) scales a drag with the height of the map
        # instead of the way the slider can go. Grabbed near its lower edge,
        # the slider does not reach the end of the file before the pointer
        # leaves the window. This gesture gets the events first.
        # Anchors of the active gesture, fixed at drag-begin (VS Code style):
        # value = _drag_start_value + offset_y * _drag_value_per_px.
        self._drag_start_value = None
        self._drag_value_per_px = None
        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect('drag-begin', self._on_scroll_drag_begin)
        drag.connect('drag-update', self._on_scroll_drag_update)
        drag.connect('drag-end', self._on_scroll_drag_end)
        drag.connect('cancel', self._on_scroll_drag_cancel)
        self.add_controller(drag)

        # Persistent popover, static model: stateful win.* actions render all
        # checkmarks. Never unparent it on 'closed' (activate runs after closed).
        self._context_popover = Gtk.PopoverMenu()
        self._context_popover.set_parent(self)
        self._context_popover.set_has_arrow(False)
        self._context_popover.set_size_request(
            UIZoomManager.scale_px(288), -1)
        self._context_popover.set_halign(Gtk.Align.START)
        context_menu_model = Gio.Menu()
        append_overview_map_sections(context_menu_model)
        self._context_popover.set_menu_model(context_menu_model)
        self._context_popover.connect('map', self._on_context_popover_map)

        # Capture phase + claim on press beats GtkSource.Map's own context menu.
        right_click = Gtk.GestureClick()
        right_click.set_button(3)
        right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right_click.connect('pressed', self._on_context_click_pressed)
        right_click.connect('released', self._on_context_click_released)
        self.add_controller(right_click)

    def shutdown(self):
        if self._context_popover is not None:
            self._context_popover.popdown()
            if self._context_popover.get_parent() is not None:
                self._context_popover.unparent()
        # The buffer and the editor adjustment live longer than the map.
        if self._buffer_handler is not None:
            self._buffer.disconnect(self._buffer_handler)
            self._buffer_handler = None
        for handler in self._editor_vadj_handlers:
            self._editor_vadjustment.disconnect(handler)
        self._editor_vadj_handlers = []
        if self._map_vadj_changed_handler is not None:
            self.map.get_vadjustment().disconnect(self._map_vadj_changed_handler)
            self._map_vadj_changed_handler = None
        if self._slider_refresh_id is not None:
            GLib.source_remove(self._slider_refresh_id)
            self._slider_refresh_id = None

    # --- Scrolling with the map ---

    def _get_slider(self):
        child = self.map.get_first_child()
        while child is not None and child.get_css_name() != 'slider':
            child = child.get_next_sibling()
        return child

    def _line_span(self, line):
        '''(editor_y0, editor_y1, map_y0, map_y1) of a 0-based logical line.

        Both pairs are layout coordinates in the respective view, so they do
        not depend on either view's current scroll offset.
        '''
        line_count = self._buffer.get_line_count()
        line = max(0, min(line, max(0, line_count - 1)))
        start = self._buffer.get_iter_at_line(line)[1]
        e0, eh = self._source_view.get_line_yrange(start)
        k0, kh = self.map.get_line_yrange(start)
        if line + 1 < line_count:
            nxt = self._buffer.get_iter_at_line(line + 1)[1]
            e1 = self._source_view.get_line_yrange(nxt)[0]
            k1 = self.map.get_line_yrange(nxt)[0]
        else:
            e1 = e0 + max(1, eh)
            k1 = k0 + max(1, kh)
        return e0, e1, k0, k1

    def _editor_y_to_map_y(self, editor_y):
        '''Map layout y of a point at editor layout y (interpolated by line).'''
        line = self._source_view.get_line_at_y(int(round(editor_y)))[0].get_line()
        e0, e1, k0, k1 = self._line_span(line)
        span = e1 - e0
        frac = min(max((editor_y - e0) / span, 0.0), 1.0) if span > 0 else 0.0
        return k0 + frac * (k1 - k0)

    def _map_y_to_editor_y(self, map_y):
        '''Editor layout y of a point at map layout y (inverse interpolation).'''
        line = self.map.get_line_at_y(int(round(map_y)))[0].get_line()
        e0, e1, k0, k1 = self._line_span(line)
        span = k1 - k0
        frac = min(max((map_y - k0) / span, 0.0), 1.0) if span > 0 else 0.0
        return e0 + frac * (e1 - e0)

    def _has_fixed_picture(self):
        '''True when the map picture stays stationary (fit, or fill stretched).'''
        mode = getattr(self, '_size_mode', 'proportional')
        if mode not in OVERVIEW_MAP_SIZES:
            mode = 'proportional'
        if mode == 'fit':
            return True
        if mode != 'fill':
            return False
        height = float(self.get_height())
        line_count = self._buffer.get_line_count()
        k_min = self._line_span(0)[2]
        k_max = self._line_span(line_count - 1)[3]
        content_height = max(1.0, k_max - k_min)
        return height > content_height

    def _live_value_span(self):
        '''Current vadjustment scroll span (may be a lazy-layout estimate).'''
        adjustment = self._source_view.get_vadjustment()
        return max(0.0, adjustment.get_upper() - adjustment.get_page_size()
                   - adjustment.get_lower())

    def _scroll_value_span(self):
        '''Stable scroll value span: frozen while dragging, else cached.'''
        if getattr(self, '_drag_value_span', None) is not None:
            return self._drag_value_span
        if getattr(self, '_value_span_cache', None) is None:
            self._value_span_cache = self._live_value_span()
        return self._value_span_cache

    def _compute_slider_height(self):
        '''Average map span of one editor viewport (no scroll-position input).'''
        if self._buffer is None:
            return float(MIN_VIEWPORT_HEIGHT)
        line_count = self._buffer.get_line_count()
        k_min = self._line_span(0)[2]
        k_max = self._line_span(line_count - 1)[3]
        adjustment = self._source_view.get_vadjustment()
        ed_total = adjustment.get_upper() - adjustment.get_lower()
        visible_height = float(self._source_view.get_visible_rect().height)
        if ed_total <= 0 or visible_height <= 0:
            natural = float(self.get_height())
        else:
            natural = (k_max - k_min) * (visible_height / ed_total)
        height = float(self.get_height())
        if height > 0:
            return min(height, max(float(MIN_VIEWPORT_HEIGHT), natural))
        return max(float(MIN_VIEWPORT_HEIGHT), natural)

    def _slider_height(self):
        '''Constant viewport-box height for the linear-track modes.

        Cached between layout-parameter changes and frozen during a drag so
        per-paragraph wrap differences and lazy `upper` re-estimation never
        resize the box while scrolling or dragging.
        '''
        if getattr(self, '_drag_box_height', None) is not None:
            return self._drag_box_height
        if getattr(self, '_slider_height_cache', None) is None:
            self._slider_height_cache = self._compute_slider_height()
        height = float(self.get_height())
        if height > 0:
            return min(self._slider_height_cache, height)
        return self._slider_height_cache

    def _refresh_slider_caches(self):
        self._value_span_cache = self._live_value_span()
        self._slider_height_cache = self._compute_slider_height()

    def _schedule_slider_cache_refresh(self):
        if getattr(self, '_slider_refresh_id', None) is not None:
            GLib.source_remove(self._slider_refresh_id)
        self._slider_refresh_id = GLib.timeout_add(
            150, self._on_slider_refresh_timeout)

    def _on_slider_refresh_timeout(self):
        self._slider_refresh_id = None
        if getattr(self, '_drag_start_value', None) is None:
            self._refresh_slider_caches()
            self.queue_draw_marks()
        return GLib.SOURCE_REMOVE

    def _map_view_transform(self):
        '''(origin, scale) mapping map widget y to view y: origin + scale * y.'''
        height = float(self.get_height())
        if self._buffer is None or height <= 0:
            return 0.0, 1.0
        if self._has_fixed_picture():
            # Scaled content fits inside (or exactly fills) the view height:
            # keep the map picture stationary with first line top at view y 0.
            mode = self._size_mode
            line_count = self._buffer.get_line_count()
            k_min = self._line_span(0)[2]
            k_max = self._line_span(line_count - 1)[3]
            content_height = max(1.0, k_max - k_min)
            if mode == 'fit':
                scale = min(1.0, height / content_height)
            else:
                scale = max(1.0, height / content_height)
            return -scale * self._map_widget_y_for_layout(k_min), scale
        # Keep the editor's top visible point at the linear slider top so the
        # box top frames the right line and marks stay on their map lines.
        k_top = self._viewport_layout_bounds()[0]
        box_height = self._slider_height()
        max_box_top = max(0.0, height - box_height)
        target_top = max_box_top * self._box_frac()
        origin = target_top - self._map_widget_y_for_layout(k_top)
        return origin, 1.0

    def _map_layout_to_view_y(self, map_y):
        '''Convert a map layout y to a y coordinate in this view.'''
        origin, scale = self._map_view_transform()
        return origin + scale * self._map_widget_y_for_layout(map_y)

    def _view_y_to_map_layout(self, view_y):
        '''Convert a y coordinate in this view to a map layout y.'''
        origin, scale = self._map_view_transform()
        map_widget_y = int(round((view_y - origin) / scale))
        return self.map.window_to_buffer_coords(
            Gtk.TextWindowType.WIDGET, 0, map_widget_y)[1]

    def _viewport_layout_bounds(self):
        '''Map layout y span (k_top, k_bot) of the editor's visible content.'''
        visible = self._source_view.get_visible_rect()
        return (self._editor_y_to_map_y(visible.y),
                self._editor_y_to_map_y(visible.y + visible.height))

    def _map_widget_y_for_layout(self, map_y):
        '''Y inside map widget for a map layout y (independent of map offset).'''
        return self.map.buffer_to_window_coords(
            Gtk.TextWindowType.WIDGET, 0, int(round(map_y)))[1]

    def _box_frac(self):
        adjustment = self._source_view.get_vadjustment()
        lower = adjustment.get_lower()
        span = self._scroll_value_span()
        if span <= 0:
            return 0.0
        return min(max(adjustment.get_value() - lower, 0.0), span) / span

    def _viewport_area(self):
        '''(top, height) of the shaded viewport box, in view coordinates.'''
        if self._buffer is None:
            return None
        visible = self._source_view.get_visible_rect()
        if visible.height <= 0:
            return None
        if self._has_fixed_picture():
            k_top, k_bot = self._viewport_layout_bounds()
            top_y = self._map_layout_to_view_y(k_top)
            bot_y = self._map_layout_to_view_y(k_bot)
            return top_y, max(MIN_VIEWPORT_HEIGHT, bot_y - top_y)
        box_height = self._slider_height()
        max_box_top = max(0.0, float(self.get_height()) - box_height)
        return max_box_top * self._box_frac(), box_height

    def _on_editor_vadj_value_changed(self, adjustment):
        if getattr(self, '_slider_height_cache', None) is None:
            self._refresh_slider_caches()
        self.canvas.queue_allocate()
        self.queue_draw_marks()

    def _on_editor_vadj_changed(self, adjustment):
        if getattr(self, '_drag_start_value', None) is None:
            self._refresh_slider_caches()
        self.canvas.queue_allocate()
        self.queue_draw_marks()

    def _get_slider_area(self):
        '''(top, height) of the shaded area, in the view.'''
        return self._viewport_area()

    def _box_view_top_at_value(self, value):
        '''Viewport box top (view y) corresponding to a scroll value.'''
        adjustment = self._source_view.get_vadjustment()
        lower = adjustment.get_lower()
        if self._has_fixed_picture():
            visible = self._source_view.get_visible_rect()
            vis_y = visible.y + (value - adjustment.get_value())
            k_top = self._editor_y_to_map_y(vis_y)
            return self._map_layout_to_view_y(k_top)
        value_span = self._scroll_value_span()
        frac = min(max(value - lower, 0.0), value_span) / value_span \
            if value_span > 0 else 0.0
        box_height = self._slider_height()
        max_box_top = max(0.0, float(self.get_height()) - box_height)
        return max_box_top * frac

    def _editor_value_per_map_pixel(self):
        '''Editor scroll value change per map pixel of pointer drag.

        Reciprocal of total box-top travel over the scroll value span, fixed
        at drag-begin like VS Code's computedSliderRatio.
        '''
        if self._buffer is None:
            return None
        value_span = self._scroll_value_span()
        if value_span <= 0:
            return None
        lower = self._source_view.get_vadjustment().get_lower()
        travel = (self._box_view_top_at_value(lower + value_span)
                  - self._box_view_top_at_value(lower))
        if travel <= 0:
            return None
        return value_span / travel

    def _on_scroll_drag_begin(self, gesture, start_x, start_y):
        picked = self.pick(start_x, start_y, Gtk.PickFlags.DEFAULT)
        area = self._get_slider_area()
        if self._is_in_handle(picked) or area is None:
            self._reset_scroll_drag()
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if getattr(self, '_slider_refresh_id', None) is not None:
            GLib.source_remove(self._slider_refresh_id)
            self._slider_refresh_id = None
        adjustment = self._source_view.get_vadjustment()
        if not area[0] <= start_y <= area[0] + area[1]:
            self._jump_to(start_y)
        else:
            # Plain set_value cancels any running scroll_to_iter animation at
            # once without moving, so holding still never drifts.
            adjustment.set_value(adjustment.get_value())
        self._drag_value_span = self._scroll_value_span()
        self._drag_box_height = self._slider_height()
        self._drag_start_value = adjustment.get_value()
        self._drag_value_per_px = self._editor_value_per_map_pixel()
        self.queue_draw_marks()

    def _is_in_handle(self, widget):
        while widget is not None and widget is not self:
            if widget is self.handle:
                return True
            widget = widget.get_parent()
        return False

    def _jump_to(self, view_y):
        '''Align the point at this view height to the top of the editor.'''
        map_layout_y = self._view_y_to_map_layout(view_y)
        target_y = self._map_y_to_editor_y(map_layout_y)
        target_y += self._source_view.get_top_margin()
        adjustment = self._source_view.get_vadjustment()
        lower = adjustment.get_lower()
        upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
        # Direct set_value: no centering (yalign=0.5) and no gradual animation.
        adjustment.set_value(min(max(target_y, lower), upper))

    def _on_scroll_drag_update(self, gesture, offset_x, offset_y):
        if self._drag_start_value is None or self._drag_value_per_px is None:
            return
        adjustment = self._source_view.get_vadjustment()
        lower = adjustment.get_lower()
        max_value = adjustment.get_upper() - adjustment.get_page_size()
        if max_value <= lower:
            return
        value = self._drag_start_value + offset_y * self._drag_value_per_px
        adjustment.set_value(min(max(value, lower), max_value))

    def _reset_scroll_drag(self):
        # Carry the frozen drag geometry into the cache so releasing never
        # jumps; a deferred refresh picks up refined layout estimates once
        # settled (and never fires while a new drag is active).
        had_drag = getattr(self, '_drag_start_value', None) is not None
        if getattr(self, '_drag_value_span', None) is not None:
            self._value_span_cache = self._drag_value_span
        if getattr(self, '_drag_box_height', None) is not None:
            self._slider_height_cache = self._drag_box_height
        self._drag_start_value = None
        self._drag_value_per_px = None
        self._drag_value_span = None
        self._drag_box_height = None
        if had_drag:
            self._schedule_slider_cache_refresh()
        self.queue_draw_marks()

    def _on_scroll_drag_end(self, gesture, offset_x=0, offset_y=0):
        self._reset_scroll_drag()

    def _on_scroll_drag_cancel(self, gesture, sequence=None):
        self._reset_scroll_drag()

    def _on_context_click_pressed(self, gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_context_click_released(self, gesture, n_press, x, y):
        if n_press != 1 or self._context_popover is None:
            return
        if self._context_popover.get_parent() is not self:
            return
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        self._context_popover.set_pointing_to(rect)
        self._context_popover.popup()

    def _on_context_popover_map(self, popover):
        popover.grab_focus()

    def queue_draw_marks(self, *args):
        self.marks.queue_draw()
        self.collaborator_marks.queue_draw()
        self.viewport_box.queue_draw()
        self.canvas.queue_draw()

    def _draw_viewport(self, area, ctx, width, height):
        bounds = self._viewport_area()
        if bounds is None:
            return
        top, box_height = bounds
        bottom = min(float(height), top + box_height)
        top = max(0.0, top)
        if bottom <= top:
            return
        color = ColorManager.get_ui_color_copy('setzer_accent_selected')
        if color.alpha >= 1.0:
            color.alpha = 0.25
        Gdk.cairo_set_source_rgba(ctx, color)
        ctx.rectangle(0, top, width, bottom - top)
        ctx.fill()

    def _draw_marks(self, area, ctx, width, height):
        if self.get_marks is None or self._buffer is None:
            return
        top_layout = self._view_y_to_map_layout(0.0)
        bottom_layout = self._view_y_to_map_layout(float(height))
        first = self.map.get_line_at_y(int(top_layout))[0].get_line() + 1
        last = self.map.get_line_at_y(int(bottom_layout))[0].get_line() + 1
        mark_width = UIZoomManager.scale_px(MARK_WIDTH)
        _, map_scale = self._map_view_transform()
        right_to_left = area.get_direction() == Gtk.TextDirection.RTL
        if right_to_left:
            ctx.translate(width, 0)
            ctx.scale(-1, 1)
        marks = self.get_marks(first, last)
        # Marks can overlap, so the important ones come last.
        for kinds in (('added', 'modified'), ('deleted',), ('warning',),
                      ('error',)):
            for line, kind in marks:
                if kind not in kinds:
                    continue
                found, line_iter = self._buffer.get_iter_at_line(line - 1)
                y, line_height = self.map.get_line_yrange(line_iter)
                if line_height <= 0:
                    # Folded
                    continue
                view_y = self._map_layout_to_view_y(y)
                Gdk.cairo_set_source_rgba(ctx, self.get_mark_color(kind))
                if kind == 'deleted':
                    size = UIZoomManager.scale_px(DELETED_MARK_SIZE)
                    ctx.move_to(0, view_y - size / 2)
                    ctx.line_to(size, view_y)
                    ctx.line_to(0, view_y + size / 2)
                    ctx.close_path()
                else:
                    ctx.rectangle(
                        0, view_y, mark_width,
                        max(MINIMUM_MARK_HEIGHT, line_height * map_scale))
                ctx.fill()

    def set_collaborator_peers(self, peers):
        self._collaborator_peers = list(peers or [])
        self.collaborator_marks.queue_draw()

    def _offset_line_pos(self, offset):
        '''(view_y, scaled line height) of the map line at a char offset.'''
        it = self._buffer.get_iter_at_offset(offset)
        y, line_height = self.map.get_line_yrange(it)
        _, map_scale = self._map_view_transform()
        return self._map_layout_to_view_y(y), line_height * map_scale

    def _draw_collaborator_marks(self, area, ctx, width, height):
        if not self._collaborator_peers or self._buffer is None:
            return
        char_count = self._buffer.get_char_count()
        high_contrast = ColorManager.is_high_contrast()
        entries = []
        for peer in self._collaborator_peers:
            if not isinstance(peer, dict):
                continue
            head = peer.get('head')
            if head is None:
                continue
            try:
                head_cp = max(0, min(int(head), char_count))
            except (TypeError, ValueError):
                continue
            view_y, line_height = self._offset_line_pos(head_cp)
            if line_height <= 0:
                # Folded
                continue
            tick_height = max(MINIMUM_MARK_HEIGHT, line_height)
            sel_top = None
            sel_bottom = None
            anchor = peer.get('anchor')
            if anchor is not None and not high_contrast:
                try:
                    anchor_cp = max(0, min(int(anchor), char_count))
                except (TypeError, ValueError):
                    anchor_cp = head_cp
                if anchor_cp != head_cp:
                    a_pos = self._offset_line_pos(
                        min(anchor_cp, head_cp))[0]
                    b_pos, b_height = self._offset_line_pos(
                        max(anchor_cp, head_cp))
                    sel_top = max(0.0, min(float(height), a_pos))
                    sel_bottom = max(
                        sel_top, min(float(height), b_pos + max(0.0, b_height)))
            name = peer.get('name') or ''
            r, g, b = adw_avatar_bright_rgb(name)
            entries.append(
                (view_y, name, (r, g, b), tick_height, sel_top, sel_bottom))

        entries.sort(key=lambda item: (item[0], item[1]))
        for view_y, _name, rgb, tick_height, sel_top, sel_bottom in entries:
            if (sel_top is not None and sel_bottom is not None
                    and sel_bottom > sel_top):
                ctx.set_source_rgba(
                    rgb[0], rgb[1], rgb[2], ColorManager.OPACITY_AREA_FILL)
                ctx.rectangle(0, sel_top, width, sel_bottom - sel_top)
                ctx.fill()
            ctx.set_source_rgba(rgb[0], rgb[1], rgb[2], 1.0)
            ctx.rectangle(0, view_y, width, tick_height)
            ctx.fill()

    def set_wrap(self, wrap):
        # Not taken over. Without it a long paragraph is one line in the map.
        self.map.set_wrap_mode(
            Gtk.WrapMode.WORD_CHAR if wrap else Gtk.WrapMode.NONE)
        self._slider_height_cache = None
        self._value_span_cache = None
        self.canvas.queue_allocate()
        self.queue_draw_marks()

    def get_font_size(self):
        return self._font_size

    def set_font_size(self, font_size):
        if font_size == self._font_size:
            return
        self._font_size = font_size
        self._font_provider.load_from_string(
            'textview {{ font-size: {:.3f}pt; }}'.format(font_size))
        self._slider_height_cache = None
        self.canvas.queue_allocate()
        self.queue_draw_marks()

    def get_size_mode(self):
        return self._size_mode

    def set_size_mode(self, size_mode):
        if size_mode not in OVERVIEW_MAP_SIZES:
            size_mode = 'proportional'
        self._size_mode = size_mode
        self._slider_height_cache = None
        self.canvas.queue_allocate()
        self.queue_draw_marks()


class _MinimapCanvas(Gtk.Box):
    '''Draws the map with clip and the current (origin, scale) snapshot transform.'''

    def __init__(self, overview_view):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        self._overview_view = overview_view
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_layout_manager(_MinimapCanvasLayout(overview_view))

    def do_snapshot(self, snapshot):
        overview = self._overview_view
        width, height = self.get_width(), self.get_height()
        if width <= 0 or height <= 0:
            return
        origin, scale = overview._map_view_transform()
        snapshot.save()
        snapshot.push_clip(
            Graphene.Rect().init(0.0, 0.0, float(width), float(height)))
        transform = (Gsk.Transform.new()
                     .translate(Graphene.Point().init(0.0, float(origin)))
                     .scale(1.0, float(scale)))
        snapshot.transform(transform)
        self.snapshot_child(overview.map, snapshot)
        snapshot.pop()
        snapshot.restore()


class _MinimapCanvasLayout(Gtk.LayoutManager):
    '''Allocates the map at full content height from the canvas origin.

    Full height keeps page_size >= upper on the map's own vadjustment, so GTK
    clamps its value to 0 and GtkSourceMap's update never scrolls it. Scrolling
    and vertical scaling happen in _MinimapCanvas.do_snapshot via
    _map_view_transform(), so map's own layout never changes while scrolling.
    '''

    def __init__(self, view):
        super().__init__()
        self._view = view

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            m = self._view.map.measure(orientation, for_size)
            return (m[0], m[1], m[2], m[3])
        return (0, 0, -1, -1)

    def do_allocate(self, widget, width, height, baseline):
        view = self._view
        if view._buffer is None or height <= 0 or width <= 0:
            return
        map_adj = view.map.get_vadjustment()
        child_height = max(float(height), map_adj.get_upper() + 200.0)
        rect = Gdk.Rectangle()
        rect.x = 0
        rect.y = 0
        rect.width = int(width)
        rect.height = int(round(child_height))
        view.map.size_allocate(rect, -1)


class OverviewMapResizeHandle(Gtk.Box):

    def __init__(self, view):
        Gtk.Box.__init__(self)
        self._view = view
        self.set_size_request(UIZoomManager.scale_px(HANDLE_WIDTH), -1)
        # The side widget is at the end, so its start edge is next to the text.
        self.set_halign(Gtk.Align.START)
        self.set_focusable(True)
        self.set_cursor_from_name('col-resize')
        self.add_css_class('split-resize-handle')
        try:
            self.set_accessible_role(Gtk.AccessibleRole.SEPARATOR)
        except AttributeError:
            pass
        a11y.update_property(
            self, getattr(Gtk.AccessibleProperty, 'LABEL', None),
            _('Overview map width'))

        self._start = None
        self._pending_width = None
        self._moved = False
        self._tick_id = None

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect('drag-begin', self._on_drag_begin)
        drag.connect('drag-update', self._on_drag_update)
        drag.connect('drag-end', self._on_drag_end)
        self.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect('pressed', self._on_pressed)
        self.add_controller(click)
        # Without the group, claiming the drag would cancel the double click.
        click.group(drag)

        key = Gtk.EventControllerKey()
        key.connect('key-pressed', self._on_key_pressed)
        self.add_controller(key)

    @staticmethod
    def _pointer_surface_x(gesture):
        # The handle moves with the edge, so the offsets of GtkGestureDrag
        # are unusable. Surface coordinates only depend on the pointer.
        event = gesture.get_current_event()
        position = event.get_position() if event is not None else None
        if not position or not position[0]:
            return None
        return position[1]

    def _outwards(self, offset):
        '''Turn a movement to the right into a change of the width.'''
        if self.get_direction() == Gtk.TextDirection.RTL:
            return offset
        return -offset

    def _on_drag_begin(self, gesture, start_x, start_y):
        pointer_x = self._pointer_surface_x(gesture)
        if pointer_x is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._start = (pointer_x, self._view.map.get_width(),
                       self._view.get_font_size())
        self._moved = False
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_drag_update(self, gesture, offset_x, offset_y):
        if self._start is None:
            return
        pointer_x = self._pointer_surface_x(gesture)
        if pointer_x is None:
            return
        offset = pointer_x - self._start[0]
        if offset == 0 and not self._moved:
            return
        self._moved = True
        # Events can come faster than frames, so apply one width per frame.
        self._pending_width = self._start[1] + self._outwards(offset)
        if self._tick_id is None:
            self._tick_id = self.add_tick_callback(self._on_tick)

    def _on_tick(self, widget, frame_clock):
        self._tick_id = None
        self._apply_pending_width()
        return GLib.SOURCE_REMOVE

    def _apply_pending_width(self):
        width = self._pending_width
        self._pending_width = None
        if width is not None and self._start is not None:
            self._view.on_resize(width, self._start[1], self._start[2])

    def _on_drag_end(self, gesture, offset_x, offset_y):
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None
        self._apply_pending_width()
        moved = self._moved
        self._start = None
        self._moved = False
        if moved:
            self._view.on_resize_done()

    def _on_pressed(self, gesture, n_press, x, y):
        if n_press == 2:
            self._view.on_reset()

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval not in (Gdk.KEY_Left, Gdk.KEY_Right):
            return False
        step = UIZoomManager.scale_px(
            KEYBOARD_FINE_STEP
            if state & Gdk.ModifierType.SHIFT_MASK else KEYBOARD_STEP)
        width = self._view.map.get_width()
        self._view.on_resize(
            width + self._outwards(step if keyval == Gdk.KEY_Right else -step),
            width, self._view.get_font_size())
        self._view.on_resize_done()
        return True
