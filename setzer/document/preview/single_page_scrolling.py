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

import time


class SinglePageScrolling(object):
    '''Scroll rules for the single page view.

    In that view PreviewLayout gives every page a slot at least as tall as
    the viewport. Keeping the scroll offset inside one slot shows exactly one
    page, while all canvas coordinates (links, search, SyncTeX) stay valid.
    Every method leaves its input unchanged in the continuous view.
    '''

    # Touchpads send many small steps: this share of the viewport height has
    # to be scrolled past the page edge to turn the page, and the rest of the
    # same swipe is ignored for a moment.
    OVERSCROLL_SHARE = 0.2
    PAUSE_AFTER_TURN = 0.35
    OVERSCROLL_TIMEOUT = 1.0

    def __init__(self, preview, content):
        self.preview = preview
        self.content = content
        self._overscroll = 0.0
        self._last_overscroll_time = 0.0
        self._paused_until = 0.0

    def get_layout(self):
        layout = self.preview.layout
        if layout is None or not layout.is_single_page():
            return None
        return layout

    def is_paused(self):
        return (self.get_layout() is not None
                and time.monotonic() < self._paused_until)

    def filter_position(self, offset):
        '''Nearest offset that shows a single page.'''
        layout = self.get_layout()
        if layout is None:
            return offset
        # The viewport was resized and the layout is about to be rebuilt; the
        # page is restored then, so do not pick a page from outdated slots.
        page_size = self.content.adjustment_y.get_page_size()
        if abs(page_size - layout.viewport_height) > 0.5:
            return offset
        return layout.confine_offset(offset)

    def filter_kinetic(self, offset):
        '''Momentum never leaves the current page.'''
        layout = self.get_layout()
        if layout is None:
            return offset
        return layout.confine_to_page(self._get_page(layout), offset)

    def is_other_page(self, offset):
        layout = self.get_layout()
        if layout is None:
            return False
        page = layout.get_page_by_offset(layout.confine_offset(offset)) - 1
        return page != self._get_page(layout)

    def filter_scroll(self, dy, notches=None):
        '''How far to scroll for a wheel (notches) or touchpad (None) event.

        Turns the page instead when the current one is already at its edge.'''
        layout = self.get_layout()
        if layout is None or dy == 0:
            return dy
        now = time.monotonic()
        if notches is None and now < self._paused_until:
            return 0
        if not self._is_at_edge(layout, dy):
            self._overscroll = 0.0
            return self.filter_kinetic(
                self.content.scrolling_offset_y + dy) - self.content.scrolling_offset_y
        if self._is_dragging():
            return 0

        if notches is None:
            step = dy / max(layout.viewport_height * self.OVERSCROLL_SHARE, 1)
        else:
            step = notches
        if (step * self._overscroll < 0
                or now - self._last_overscroll_time > self.OVERSCROLL_TIMEOUT):
            self._overscroll = 0.0
        self._last_overscroll_time = now
        self._overscroll += step
        # High resolution wheels send fractions that add up to one notch.
        if abs(self._overscroll) < 0.99:
            return 0
        self._overscroll = 0.0
        if self.turn_page(1 if dy > 0 else -1) and notches is None:
            self._paused_until = now + self.PAUSE_AFTER_TURN
        return 0

    def scroll_or_turn(self, dy):
        '''Keyboard scrolling. Returns False in the continuous view.'''
        layout = self.get_layout()
        if layout is None:
            return False
        if self._is_at_edge(layout, dy):
            self.turn_page(1 if dy > 0 else -1)
        else:
            self.preview.scroll_to_position(
                self.content.scrolling_offset_x,
                self.filter_kinetic(self.content.scrolling_offset_y + dy))
        return True

    def turn_page(self, direction):
        '''Show the start of the next or the end of the previous page.'''
        layout = self.get_layout()
        if layout is None:
            return False
        page = self._get_page(layout) + direction
        if not 0 <= page < layout.get_page_count():
            return False
        first, last = layout.get_page_scroll_range(page)
        self.preview.scroll_to_position(
            self.content.scrolling_offset_x, first if direction > 0 else last)
        return True

    def _get_page(self, layout):
        return layout.get_page_by_offset(self.content.scrolling_offset_y) - 1

    def _is_at_edge(self, layout, dy):
        first, last = layout.get_page_scroll_range(self._get_page(layout))
        offset = self.content.scrolling_offset_y
        # The border around the page is not worth a scroll step of its own.
        tolerance = layout.border_width + 1
        return (offset >= last - tolerance if dy > 0
                else offset <= first + tolerance)

    def _is_dragging(self):
        return (self.preview.area_drag is not None
                or getattr(self.preview, 'text_selection_dragging', False))
