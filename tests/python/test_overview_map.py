#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
"""The overview map only exists while its setting is on."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import setzer.document.overview_map.overview_map as overview_map


class FakeSettings:

    def __init__(self, **values):
        self.values = values
        self.callbacks = []

    def get_value(self, section, item):
        return self.values[item]

    def set_value(self, section, item, value):
        self.values[item] = value
        for callback in list(self.callbacks):
            callback(self, (section, item, value))

    def connect(self, change_code, callback):
        self.callbacks.append(callback)

    def disconnect(self, change_code, callback):
        self.callbacks.remove(callback)


class OverviewMapTest(unittest.TestCase):

    def setUp(self):
        # No real widgets, so that the test runs without a display.
        self.create = Mock(side_effect=lambda source_view: Mock())
        patcher = patch.object(
            overview_map, 'overview_map_view',
            SimpleNamespace(OverviewMapView=self.create))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = FakeSettings(
            show_overview_map=False, enable_line_wrapping=False,
            overview_map_font_size=1.0)
        self.document_view = Mock()
        self.document = SimpleNamespace(
            view=self.document_view, settings=self.settings,
            connect=Mock(), disconnect=Mock())

    def create_shown(self):
        self.settings.values['show_overview_map'] = True
        return overview_map.OverviewMap(self.document)

    def test_off_creates_nothing(self):
        overview_map.OverviewMap(self.document)
        self.create.assert_not_called()
        self.document_view.set_side_widget.assert_not_called()

    def test_setting_adds_and_removes_the_map(self):
        overview = overview_map.OverviewMap(self.document)
        self.settings.set_value('preferences', 'show_overview_map', True)
        self.create.assert_called_once_with(self.document_view.source_view)
        self.document_view.set_side_widget.assert_called_once_with(overview.view)
        self.settings.set_value('preferences', 'show_overview_map', False)
        self.document_view.set_side_widget.assert_called_with(None)
        self.assertIsNone(overview.view)

    def test_map_wraps_like_the_editor(self):
        overview = self.create_shown()
        overview.view.set_wrap.assert_called_with(False)
        self.settings.set_value('preferences', 'enable_line_wrapping', True)
        overview.view.set_wrap.assert_called_with(True)
        self.create.assert_called_once()

    def test_drag_is_saved_once_and_reaches_the_other_maps(self):
        dragged = self.create_shown()
        other = overview_map.OverviewMap(self.document)
        dragged.view.on_resize(87, 58, 1.0)
        dragged.view.on_resize(116, 58, 1.0)
        dragged.view.set_font_size.assert_called_with(2.0)
        other.view.set_font_size.assert_called_with(1.0)
        self.assertEqual(self.settings.values['overview_map_font_size'], 1.0)
        dragged.view.on_resize_done()
        self.assertEqual(self.settings.values['overview_map_font_size'], 2.0)
        other.view.set_font_size.assert_called_with(2.0)

    def test_reset(self):
        self.settings.values['overview_map_font_size'] = 3.0
        overview = self.create_shown()
        overview.view.on_reset()
        self.assertEqual(self.settings.values['overview_map_font_size'], 1.0)

    def test_width_is_limited(self):
        size = overview_map.font_size_for_width
        self.assertEqual(size(-20, 58, 1.0), overview_map.MINIMUM_FONT_SIZE)
        self.assertEqual(size(5000, 58, 1.0), overview_map.MAXIMUM_FONT_SIZE)
        self.assertEqual(size(100, 0, 1.5), 1.5)

    def test_marks_are_followed_while_shown(self):
        overview = self.create_shown()
        view = overview.view
        codes = ['build_diagnostics_changed', 'git_marks_changed']
        self.assertEqual(
            [call.args[0] for call in self.document.connect.mock_calls], codes)
        overview.on_marks_changed(self.document)
        view.queue_draw_marks.assert_called_once_with()
        overview.shutdown()
        self.assertEqual(self.document.disconnect.mock_calls,
                         self.document.connect.mock_calls)
        view.shutdown.assert_called_once_with()

    def test_line_marks(self):
        git = {'added': {1, 2, 3}, 'modified': {5}, 'deleted_after': {7},
               'degraded': False}
        self.assertEqual(
            overview_map.get_line_marks(git, {2, 9}, {2, 3}, 2, 8),
            [(2, 'error'), (3, 'warning'), (5, 'modified'), (7, 'deleted')])

    def test_line_marks_without_git(self):
        self.assertEqual(
            overview_map.get_line_marks(None, {1}, set(), 1, 3),
            [(1, 'error')])
        self.assertEqual(
            overview_map.get_line_marks('untracked', {1}, set(), 1, 2),
            [(1, 'error'), (2, 'added')])

    def test_shutdown_lets_go_of_settings_and_map(self):
        overview = self.create_shown()
        overview.shutdown()
        self.assertEqual(self.settings.callbacks, [])
        self.assertIsNone(overview.view)



class ScrollDragTest(unittest.TestCase):
    '''Dragging the shaded area reaches both ends of the file.'''

    MAP_HEIGHT = 1000
    PAGE = 1000

    def drag(self, grab, content, slider, distance=10000):
        '''Drag from grab (0..1) of the shaded area; gives the position.'''
        from setzer.document.overview_map.overview_map_viewgtk import (
            OverviewMapView)
        value = []
        adjustment = SimpleNamespace(
            get_lower=lambda: 0, get_upper=lambda: content,
            get_page_size=lambda: self.PAGE, set_value=value.append)
        view = SimpleNamespace(
            map=SimpleNamespace(get_height=lambda: self.MAP_HEIGHT),
            _source_view=SimpleNamespace(get_vadjustment=lambda: adjustment),
            _get_slider_area=lambda: (0, slider), _scroll_drag_moved=False)
        start = grab * slider
        view._slider_grab = OverviewMapView._get_slider_grab(view, start)
        gesture = SimpleNamespace(get_start_point=lambda: (True, 5, start))
        # The pointer stops at the lower edge of the map.
        OverviewMapView._on_scroll_drag_update(
            view, gesture, 0, min(distance, self.MAP_HEIGHT - start))
        return value[0] / (content - self.PAGE) if value else None

    def test_end_is_reached_wherever_the_slider_is_grabbed(self):
        for content, slider in ((40000, 190), (1500, 190)):
            for grab in (0, 0.5, 0.95, 1):
                self.assertEqual(self.drag(grab, content, slider), 1)

    def test_slider_follows_the_pointer(self):
        # It can go 1000 - 200 points.
        self.assertAlmostEqual(self.drag(0.9, 40000, 200, 80), 0.1)

    def test_nothing_to_scroll_or_only_a_click(self):
        self.assertIsNone(self.drag(0.5, 900, 200))
        self.assertIsNone(self.drag(0.5, 40000, 200, 3))


if __name__ == '__main__':
    unittest.main()
