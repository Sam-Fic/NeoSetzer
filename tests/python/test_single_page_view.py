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

'''Single page view of the PDF preview: page slots and page turning.'''

import unittest
from types import SimpleNamespace
from unittest import mock

from setzer.document.preview import single_page_scrolling
from setzer.document.preview.preview_layouter import PreviewLayouter
from setzer.document.preview.single_page_scrolling import SinglePageScrolling

VIEWPORT = 600


def make_preview(single_page=True, zoom=0.5, sizes=((600, 800),) * 3,
                 height=VIEWPORT, rotation=0):
    adjustment = SimpleNamespace(get_page_size=lambda: height)
    content = SimpleNamespace(
        height=height, scrolling_offset_x=0, scrolling_offset_y=0,
        adjustment_y=adjustment)
    view = SimpleNamespace(
        content=content, get_viewport_width=lambda: 500, get_scale_factor=lambda: 1)
    preview = SimpleNamespace(
        single_page=single_page, rotation=rotation, page_sizes=list(sizes),
        poppler_document=object(), view=view, area_drag=None,
        text_selection_dragging=False,
        zoom_manager=SimpleNamespace(get_zoom_level=lambda: zoom),
        visible_synctex_rectangles=[], search_rectangles=[],
        search_current_rectangle=None, diff_rectangles=[])
    layouter = PreviewLayouter(preview, view)
    preview.layout = layouter.create_layout()

    def scroll_to_position(x, y):
        content.scrolling_offset_y = preview.layout.confine_offset(y)
    preview.scroll_to_position = scroll_to_position
    return preview


def visible_pages(layout, offset):
    return [page for page in range(layout.get_page_count())
            if layout.get_page_top(page) < offset + VIEWPORT
            and layout.get_page_top(page) + layout.get_page_height(page) > offset]


class LayoutTests(unittest.TestCase):

    def test_continuous_layout_is_unchanged(self):
        layout = make_preview(single_page=False).layout
        self.assertFalse(layout.is_single_page())
        self.assertEqual(layout.page_y_starts, [10, 420, 830])
        self.assertEqual(layout.canvas_height, 1240)
        self.assertEqual(layout.confine_to_page(0, 700), 700)
        self.assertEqual(layout.confine_offset(700), 700)
        self.assertEqual(layout.get_page_scroll_top(1), 420)

    def test_every_offset_shows_exactly_one_page(self):
        for zoom in (0.5, 0.75, 1.0, 2.0):
            layout = make_preview(zoom=zoom).layout
            for offset in range(0, int(layout.canvas_height), 37):
                confined = layout.confine_offset(offset)
                pages = visible_pages(layout, confined)
                self.assertEqual(len(pages), 1, (zoom, offset))
                self.assertEqual(layout.get_page_by_offset(confined), pages[0] + 1)
                self.assertEqual(layout.confine_offset(confined), confined)

    def test_small_page_is_centered(self):
        layout = make_preview().layout
        self.assertEqual(layout.get_page_top(0), 100)
        self.assertEqual(layout.get_page_scroll_range(0), (0, 0))

    def test_tall_page_can_be_scrolled_to_both_ends(self):
        layout = make_preview(zoom=2.0).layout
        first, last = layout.get_page_scroll_range(1)
        self.assertLessEqual(first, layout.get_page_top(1))
        self.assertGreaterEqual(
            last + VIEWPORT, layout.get_page_top(1) + layout.get_page_height(1))

    def test_fit_to_height_does_not_scroll(self):
        layout = make_preview(zoom=(VIEWPORT + 3) / 800).layout
        self.assertEqual(layout.get_page_scroll_range(1)[0],
                         layout.get_page_scroll_range(1)[1])

    def test_last_offset_fits_the_canvas(self):
        for zoom in (0.5, 2.0):
            layout = make_preview(zoom=zoom).layout
            self.assertEqual(layout.get_page_scroll_range(2)[1] + VIEWPORT,
                             layout.canvas_height)

    def test_mixed_sizes_and_rotation(self):
        layout = make_preview(
            sizes=((600, 800), (1200, 400), (600, 3000)), rotation=90).layout
        for page in range(3):
            for offset in layout.get_page_scroll_range(page):
                self.assertEqual(visible_pages(layout, offset), [page])

    def test_anchor_round_trip(self):
        for zoom in (0.5, 2.0):
            layout = make_preview(zoom=zoom).layout
            for page in range(3):
                for offset in layout.get_page_scroll_range(page):
                    anchor = layout.get_viewport_anchor(offset)
                    self.assertEqual(anchor[0], page)
                    self.assertAlmostEqual(
                        layout.get_offset_for_anchor(*anchor), offset, delta=1)

    def test_space_around_a_page_is_not_on_the_page(self):
        layout = make_preview().layout
        hit = layout.get_page_number_and_offsets_by_document_offsets
        self.assertIsNone(hit(250, 50, 500))
        self.assertEqual(hit(250, 110, 500)[0], 0)
        self.assertIsNone(hit(250, 550, 500))
        self.assertIsNone(hit(250, 610 + 50, 500))

    def test_jump_near_a_page_edge_stays_on_that_page(self):
        layout = make_preview(zoom=2.0).layout
        bottom = layout.get_page_top(0) + layout.get_page_height(0) - 5
        offset = layout.confine_to_page(0, bottom)
        self.assertEqual(visible_pages(layout, offset), [0])
        offset = layout.confine_to_page(1, layout.get_page_top(1) - VIEWPORT / 2)
        self.assertEqual(visible_pages(layout, offset), [1])

    def test_empty_document(self):
        layout = make_preview(sizes=()).layout
        self.assertEqual(layout.confine_offset(10), 10)


class ScrollingTests(unittest.TestCase):

    def setUp(self):
        self.now = 100.0
        patcher = mock.patch.object(
            single_page_scrolling.time, 'monotonic', lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, **keywords):
        self.preview = make_preview(**keywords)
        self.content = self.preview.view.content
        self.policy = SinglePageScrolling(self.preview, self.content)

    def scroll(self, dy, notches=None):
        dy = self.policy.filter_scroll(dy, notches)
        self.content.scrolling_offset_y += dy

    def page(self):
        return self.preview.layout.get_page_by_offset(self.content.scrolling_offset_y)

    def test_continuous_view_is_not_affected(self):
        self.start(single_page=False)
        self.assertEqual(self.policy.filter_scroll(30, 1), 30)
        self.assertEqual(self.policy.filter_position(123), 123)
        self.assertEqual(self.policy.filter_kinetic(123), 123)
        self.assertFalse(self.policy.scroll_or_turn(50))
        self.assertFalse(self.policy.turn_page(1))
        self.assertFalse(self.policy.is_other_page(900))

    def test_wheel_turns_fitting_pages_one_by_one(self):
        self.start()
        pages = []
        for _ in range(4):
            self.scroll(70, 1)
            pages.append(self.page())
        self.assertEqual(pages, [2, 3, 3, 3])
        self.scroll(-70, -1)
        self.assertEqual(self.page(), 2)

    def test_tall_page_scrolls_to_its_end_before_turning(self):
        self.start(zoom=2.0)
        last = self.preview.layout.get_page_scroll_range(0)[1]
        self.scroll(last + 500, 1)
        self.assertEqual(self.content.scrolling_offset_y, last)
        self.scroll(70, 1)
        self.assertEqual(self.content.scrolling_offset_y,
                         self.preview.layout.get_page_scroll_range(1)[0])
        self.scroll(-70, -1)
        self.assertEqual(self.content.scrolling_offset_y, last)

    def test_high_resolution_wheel_needs_a_full_notch(self):
        self.start()
        for _ in range(3):
            self.scroll(17, 0.25)
        self.assertEqual(self.page(), 1)
        self.scroll(17, 0.25)
        self.assertEqual(self.page(), 2)

    def test_one_swipe_turns_one_page(self):
        self.start()
        for _ in range(30):
            self.now += 0.01
            self.scroll(40)
        self.assertEqual(self.page(), 2)
        self.assertTrue(self.policy.is_paused())
        self.now += 1
        self.assertFalse(self.policy.is_paused())

    def test_small_touchpad_movement_does_not_turn(self):
        self.start()
        self.scroll(40)
        self.now += 5
        self.scroll(90)
        self.assertEqual(self.page(), 1)

    def test_momentum_stays_on_the_page(self):
        self.start(zoom=2.0)
        first, last = self.preview.layout.get_page_scroll_range(0)
        self.assertEqual(self.policy.filter_kinetic(last + 5000), last)
        self.assertEqual(self.policy.filter_kinetic(-50), first)

    def test_no_turning_while_selecting(self):
        self.start()
        self.preview.text_selection_dragging = True
        self.scroll(70, 1)
        self.assertEqual(self.page(), 1)

    def test_keyboard(self):
        self.start(zoom=2.0)
        steps = 0
        while self.page() == 1:
            self.assertTrue(self.policy.scroll_or_turn(540))
            steps += 1
        self.assertEqual(steps, 3)
        self.policy.scroll_or_turn(-540)
        self.assertEqual(self.content.scrolling_offset_y,
                         self.preview.layout.get_page_scroll_range(0)[1])

    def test_outdated_layout_does_not_pick_a_page(self):
        self.start()
        self.content.adjustment_y = SimpleNamespace(get_page_size=lambda: 900)
        self.assertEqual(self.policy.filter_position(333), 333)


if __name__ == '__main__':
    unittest.main()
