#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
"""The overview map only exists while its setting is on."""

import builtins
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import Gdk, GLib, Gtk, GtkSource

from setzer.collab.cursors import adw_avatar_bright_rgb
import setzer.document.overview_map.overview_map as overview_map
import setzer.document.overview_map.overview_map_viewgtk as overview_map_viewgtk
from setzer.document.overview_map.overview_map_viewgtk import OverviewMapView

if not getattr(builtins, '_', None):
    builtins._ = lambda s: s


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
        self.service_locator = SimpleNamespace(workspace=None)
        sl_patcher = patch.object(
            overview_map, 'ServiceLocator', self.service_locator)
        sl_patcher.start()
        self.addCleanup(sl_patcher.stop)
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

    def test_collaborator_peers_cached_while_hidden_and_cleared_on_hide(self):
        overview = overview_map.OverviewMap(self.document)
        peers = [{'name': 'Alice', 'head': 12, 'anchor': 12}]
        overview.set_collaborator_peers(peers)
        self.assertEqual(overview.collaborator_peers, peers)
        self.assertIsNone(overview.view)

        peers.append({'name': 'Mutated', 'head': 1})
        self.assertEqual(len(overview.collaborator_peers), 1)

        self.settings.set_value('preferences', 'show_overview_map', True)
        overview.view.set_collaborator_peers.assert_called_once_with(
            [{'name': 'Alice', 'head': 12, 'anchor': 12}])

        self.settings.set_value('preferences', 'show_overview_map', False)
        self.assertIsNone(overview.view)
        self.assertEqual(overview.collaborator_peers, [])

    def test_collaborator_peers_pulled_from_session_on_show(self):
        peer = {'name': 'Dave', 'head': 40, 'anchor': 40}
        manager = SimpleNamespace(
            get_peers_for_doc=Mock(return_value=[peer]))
        session = SimpleNamespace(cursor_overlays=manager)
        self.service_locator.workspace = SimpleNamespace(
            get_collab_session=lambda: session)

        overview = self.create_shown()
        manager.get_peers_for_doc.assert_called_once_with(self.document)
        overview.view.set_collaborator_peers.assert_called_with([peer])
        self.assertEqual(overview.collaborator_peers, [peer])

        overview.set_collaborator_peers([])
        overview.view.set_collaborator_peers.assert_called_with([])

    def test_collaborator_peers_pull_failure_keeps_cached(self):
        def boom():
            raise RuntimeError('no session')

        overview = overview_map.OverviewMap(self.document)
        overview.set_collaborator_peers([{'name': 'Alice', 'head': 3}])
        self.service_locator.workspace = SimpleNamespace(
            get_collab_session=boom)
        self.settings.set_value('preferences', 'show_overview_map', True)
        overview.view.set_collaborator_peers.assert_called_once_with(
            [{'name': 'Alice', 'head': 3}])

class _Rect:

    def __init__(self, y=0, height=0):
        self.y = y
        self._height = height

    def get_y(self):
        return self.y

    def get_height(self):
        return self._height


class _KIter:

    def __init__(self, line):
        self.line = line

    def get_line(self):
        return self.line


class _FakeAdjustment:

    def __init__(self, value=12000.0, lower=0.0, upper=50000.0, page_size=1000.0):
        self._lower = lower
        self._upper = upper
        self._page = page_size
        self.value = value
        self.writes = []

    def get_lower(self):
        return self._lower

    def get_upper(self):
        return self._upper

    def get_page_size(self):
        return self._page

    def get_value(self):
        return self.value

    def set_value(self, value):
        self.writes.append(value)
        max_v = max(self._lower, self._upper - self._page)
        self.value = min(max(value, self._lower), max_v)


def _line_for_y(knots, y):
    for line in range(len(knots) - 1):
        if knots[line] <= y < knots[line + 1]:
            return line
    return len(knots) - 2 if y >= knots[-1] else 0


class _GestureUnitHarness:
    '''Gesture handlers bound to fakes; mapping/slope replaced by knobs.'''

    def __init__(self):
        self.area = (100.0, 40.0)
        self.per_px = 50.0
        self.handle = SimpleNamespace(get_parent=lambda: None)
        self.adjustment = _FakeAdjustment(value=12000.0)
        self.jump_calls = []

        def jump(y):
            self.jump_calls.append(y)

        view = SimpleNamespace(
            handle=self.handle,
            _source_view=SimpleNamespace(
                get_vadjustment=lambda: self.adjustment),
            _drag_start_value=None,
            _drag_value_per_px=None,
            _get_slider_area=lambda: self.area,
            _editor_value_per_map_pixel=lambda: self.per_px,
            _jump_to=jump,
            pick=lambda *a: None,
            queue_draw_marks=lambda *args: None,
        )
        self.view = view
        view._is_in_handle = lambda w: OverviewMapView._is_in_handle(view, w)
        view._reset_scroll_drag = lambda: OverviewMapView._reset_scroll_drag(view)
        self.begin = lambda g, x, y: OverviewMapView._on_scroll_drag_begin(
            view, g, x, y)
        self.update = lambda g, ox, oy: OverviewMapView._on_scroll_drag_update(
            view, g, ox, oy)
        self.end = lambda g, ox=0.0, oy=0.0: OverviewMapView._on_scroll_drag_end(
            view, g, ox, oy)
        self.cancel = lambda g, seq=None: OverviewMapView._on_scroll_drag_cancel(
            view, g, seq)

    def gesture(self):
        g = SimpleNamespace(state=None)
        g.set_state = lambda state: setattr(g, 'state', state)
        return g


class SliderGestureUnitTest(unittest.TestCase):
    '''Bug 1: gesture state and delta math never cause jitter.'''

    def test_press_on_slider_claims_without_jump_and_cancels_animation_once(self):
        h = _GestureUnitHarness()
        g = h.gesture()
        h.begin(g, 30, 120)
        self.assertEqual(g.state, Gtk.EventSequenceState.CLAIMED)
        self.assertEqual(h.jump_calls, [])
        self.assertEqual(h.adjustment.writes, [12000.0])
        self.assertEqual(h.view._drag_start_value, 12000.0)
        self.assertEqual(h.view._drag_value_per_px, 50.0)

    def test_repeated_and_returning_offsets_are_exact_and_stable(self):
        h = _GestureUnitHarness()
        g = h.gesture()
        h.begin(g, 30, 120)
        for _step in range(10):
            h.update(g, 0, 40.0)
            self.assertEqual(h.adjustment.get_value(), 12000.0 + 40.0 * 50.0)
        h.update(g, 0, 41.0)
        h.update(g, 0, 40.0)
        self.assertEqual(h.adjustment.get_value(), 12000.0 + 40.0 * 50.0)
        h.update(g, 0, 0.0)
        self.assertEqual(h.adjustment.get_value(), 12000.0)

    def test_active_drag_uses_fixed_anchor_and_slope(self):
        h = _GestureUnitHarness()
        g = h.gesture()
        h.begin(g, 30, 120)
        h.area = (700.0, 3.0)
        h.per_px = 9999.0
        h.update(g, 0, 20.0)
        self.assertEqual(h.adjustment.get_value(), 12000.0 + 20.0 * 50.0)

    def test_clamping_end_and_cancel(self):
        h = _GestureUnitHarness()
        g = h.gesture()
        h.begin(g, 30, 120)
        h.update(g, 0, 100000)
        self.assertEqual(h.adjustment.get_value(), 49000.0)
        h.update(g, 0, -100000)
        self.assertEqual(h.adjustment.get_value(), 0.0)
        h.end(g)
        h.update(g, 0, 100)
        self.assertEqual(h.adjustment.get_value(), 0.0)

        h2 = _GestureUnitHarness()
        g2 = h2.gesture()
        h2.begin(g2, 30, 120)
        h2.update(g2, 0, 15)
        val_before_cancel = h2.adjustment.get_value()
        h2.cancel(g2, None)
        self.assertIsNone(h2.view._drag_start_value)
        self.assertIsNone(h2.view._drag_value_per_px)
        h2.update(g2, 0, 50)
        self.assertEqual(h2.adjustment.get_value(), val_before_cancel)

    def test_track_press_jumps_once_on_press_and_anchors_to_post_jump_value(self):
        h = _GestureUnitHarness()

        def do_jump(y):
            h.jump_calls.append(y)
            h.adjustment.set_value(20000.0)

        h.view._jump_to = do_jump
        g = h.gesture()
        h.begin(g, 30, 300)
        self.assertEqual(h.jump_calls, [300])
        self.assertEqual(h.adjustment.get_value(), 20000.0)
        self.assertEqual(h.view._drag_start_value, 20000.0)
        h.update(g, 0, 10)
        self.assertEqual(h.adjustment.get_value(), 20000.0 + 500.0)
        h.end(g)
        self.assertEqual(h.jump_calls, [300])
        self.assertEqual(h.adjustment.get_value(), 20500.0)

    def test_handle_and_none_area_deny_and_reset(self):
        h = _GestureUnitHarness()
        h.begin(h.gesture(), 30, 120)
        self.assertIsNotNone(h.view._drag_start_value)
        child = SimpleNamespace(get_parent=lambda: h.handle)
        h.view.pick = lambda *a: child
        g = h.gesture()
        h.begin(g, 2, 120)
        self.assertEqual(g.state, Gtk.EventSequenceState.DENIED)
        self.assertIsNone(h.view._drag_start_value)

        h.view.pick = lambda *a: None
        h.area = None
        g2 = h.gesture()
        h.begin(g2, 30, 120)
        self.assertEqual(g2.state, Gtk.EventSequenceState.DENIED)
        self.assertIsNone(h.view._drag_start_value)


class MappingUnitTest(unittest.TestCase):
    '''Bug 2: editor and map positions map by line knots, round-trip exact.'''

    ED_H = [20.0, 60.0, 20.0, 100.0, 40.0]
    MAP_H = [3.0, 9.0, 6.0, 3.0, 12.0]
    TOP_MARGIN = 10.0

    def make_view(self, ed_h=None, map_h=None):
        ed_h = list(ed_h or self.ED_H)
        map_h = list(map_h or self.MAP_H)
        knots = [(0.0, 0.0)]
        for eh, kh in zip(ed_h, map_h):
            last_e, last_k = knots[-1]
            knots.append((last_e + eh, last_k + kh))
        e_knots = [pair[0] for pair in knots]
        k_knots = [pair[1] for pair in knots]

        state = {'map_yoffset': 50.0, 'map_offset_in_view': 7.0}

        def w2b(_kind, _x, y):
            return (0, y + state['map_yoffset'])

        def b2w(_kind, _x, y):
            return (0, y - state['map_yoffset'])

        def map_line_at(y):
            line = _line_for_y(k_knots, y)
            return (_KIter(line), k_knots[line])

        def editor_line_at(y):
            line = _line_for_y(e_knots, y)
            return (_KIter(line), e_knots[line])

        ed_adj = _FakeAdjustment(
            value=100.0, lower=0.0, upper=e_knots[-1] + 20.0, page_size=50.0)
        buffer = SimpleNamespace(
            get_line_count=lambda: len(ed_h),
            get_iter_at_line=lambda line: (True, _KIter(line)),
        )
        source_view = SimpleNamespace(
            get_vadjustment=lambda: ed_adj,
            get_line_yrange=lambda it: (e_knots[it.line], ed_h[it.line]),
            get_line_at_y=lambda y: editor_line_at(y),
            get_visible_rect=lambda: SimpleNamespace(
                y=ed_adj.get_value() - self.TOP_MARGIN, height=120.0),
            get_top_margin=lambda: self.TOP_MARGIN,
            scroll_to_iter=Mock(),
        )
        map_widget = SimpleNamespace(
            get_line_yrange=lambda it: (k_knots[it.line], map_h[it.line]),
            get_line_at_y=lambda y: map_line_at(y),
            window_to_buffer_coords=w2b,
            buffer_to_window_coords=b2w,
            compute_bounds=lambda _t: (
                True, _Rect(state['map_offset_in_view'], 600.0)),
        )
        view = SimpleNamespace(
            _buffer=buffer, _source_view=source_view, map=map_widget,
            get_height=lambda: 600.0)
        for name in ('_line_span', '_editor_y_to_map_y', '_map_y_to_editor_y',
                     '_viewport_layout_bounds', '_box_height_layout',
                     '_map_widget_y_for_layout',
                     '_map_layout_to_view_y', '_view_y_to_map_layout',
                     '_viewport_area', '_editor_value_per_map_pixel',
                     '_jump_to'):
            setattr(view, name, getattr(OverviewMapView, name).__get__(view))
        return view, ed_adj, source_view, state

    def test_round_trip_is_inverse_even_with_nonuniform_wrap_ratios(self):
        view, _adj, _sv, state = self.make_view()
        state['map_yoffset'] = 0.0
        for ey in (10.3, 45.7, 91.2, 152.8, 211.4):
            map_y = view._editor_y_to_map_y(ey)
            back = view._map_y_to_editor_y(map_y)
            self.assertAlmostEqual(back, ey, places=8)
        # Line 1 has editor span 60 and map span 9: local interpolation.
        self.assertAlmostEqual(view._editor_y_to_map_y(50.0), 7.5, places=8)

    def test_viewport_area_brackets_editor_visible_span(self):
        view, ed_adj, _sv, state = self.make_view()
        state['map_yoffset'] = 4.0
        # visible.y = value - 10; choose value = 90 -> visible.y = 80 (line 2 start).
        ed_adj.set_value(90.0)
        top, box_h = view._viewport_area()
        # Line 2 map start knot is 12 -> view y = 12 - 4 + 7 = 15.
        self.assertAlmostEqual(top, 15.0, places=6)
        expected_bot = view._map_layout_to_view_y(view._editor_y_to_map_y(80.0 + 120.0))
        self.assertAlmostEqual(top + box_h, expected_bot, delta=1e-6)

    def test_jump_maps_clicked_minimap_point_to_editor_top_directly(self):
        view, ed_adj, source_view, state = self.make_view()
        state['map_yoffset'] = 4.0
        # Pick a view y corresponding to map layout y = 7 (mid of line 1).
        map_layout_y = 7
        map_widget_y = map_layout_y - state['map_yoffset']
        view_y = map_widget_y + state['map_offset_in_view']
        expected_ey = view._map_y_to_editor_y(map_layout_y)
        view._jump_to(view_y)
        self.assertEqual(len(ed_adj.writes), 1)
        self.assertAlmostEqual(ed_adj.get_value(),
                               expected_ey + self.TOP_MARGIN, places=6)
        self.assertAlmostEqual(view._map_y_to_editor_y(
            view._editor_y_to_map_y(ed_adj.get_value() - self.TOP_MARGIN)),
            expected_ey, places=6)
        source_view.scroll_to_iter.assert_not_called()

    def test_jump_clamps_to_scroll_range(self):
        view, ed_adj, _sv, state = self.make_view()
        state['map_yoffset'] = 0.0
        # Point far below last line maps near document bottom, clamped to upper-page.
        view._jump_to(10_000.0)
        self.assertEqual(ed_adj.get_value(), ed_adj.get_upper() - ed_adj.get_page_size())

    def test_canonical_drag_ratio_matches_box_travel_over_value_span(self):
        view, ed_adj, _sv, _state = self.make_view()
        ratio = view._editor_value_per_map_pixel()
        max_box_top = view.get_height() - view._viewport_area()[1]
        value_span = ed_adj.get_upper() - ed_adj.get_page_size() - ed_adj.get_lower()
        self.assertAlmostEqual(ratio, value_span / max_box_top, places=9)
        self.assertGreater(ratio, 0.0)


class MarksAndViewportDrawUnitTest(unittest.TestCase):

    def test_marks_use_line_yrange_minus_visible_top_and_skip_folded(self):
        module = overview_map_viewgtk
        iters = {104: object(), 105: object(), 106: object()}
        buffer = SimpleNamespace(
            get_iter_at_line=lambda line: (True, iters[line]))
        yranges = {
            iters[104]: (315, 3),
            iters[105]: (318, 0),
            iters[106]: (321, 1),
        }

        def get_marks(first, last):
            self.assertEqual((first, last), (101, 121))
            return [(105, 'error'), (106, 'error'), (107, 'added')]

        ctx = Mock()
        map_origin = -200.0
        map_yoffset = 100.0
        view = SimpleNamespace(
            get_marks=get_marks,
            get_mark_color=lambda kind: (1.0, 0.0, 0.0, 1.0),
            _buffer=buffer,
            map=SimpleNamespace(
                compute_bounds=lambda _t: (True, _Rect(map_origin, 600)),
                window_to_buffer_coords=lambda kind, x, y: (
                    0, y + map_yoffset),
                buffer_to_window_coords=lambda kind, x, y: (
                    0, y - map_yoffset),
                get_line_at_y=lambda y: (
                    SimpleNamespace(get_line=lambda: int(y // 3)), 0),
                get_line_yrange=lambda it: yranges[it],
            ),
        )
        for name in ('_map_widget_y_for_layout', '_map_layout_to_view_y',
                     '_view_y_to_map_layout'):
            setattr(view, name,
                    getattr(OverviewMapView, name).__get__(view))
        area = SimpleNamespace(get_direction=lambda: Gtk.TextDirection.LTR)
        with patch.object(module.Gdk, 'cairo_set_source_rgba'):
            OverviewMapView._draw_marks(view, area, ctx, 5, 60)
        rects = sorted(c.args for c in ctx.rectangle.call_args_list)
        mark_width = module.UIZoomManager.scale_px(module.MARK_WIDTH)
        self.assertEqual(
            rects, [(0, 15, mark_width, 3), (0, 21, mark_width, 2)])

    def test_viewport_draw_clips_and_fills(self):
        module = overview_map_viewgtk
        ctx = Mock()
        view = SimpleNamespace(_viewport_area=lambda: (-5.0, 20.0))
        rgba = Gdk.RGBA(0.1, 0.2, 0.3, 0.25)
        with patch.object(module.Gdk, 'cairo_set_source_rgba'), \
                patch.object(module.ColorManager, 'get_ui_color_copy',
                             return_value=rgba):
            OverviewMapView._draw_viewport(view, None, ctx, 64, 600)
        ctx.rectangle.assert_called_once_with(0, 0.0, 64, 15.0)
        ctx.fill.assert_called_once_with()

    def _run_collaborator_draw(self, peers, yranges, char_count=500,
                               height=600, high_contrast=False):
        module = overview_map_viewgtk
        requested = []

        def get_iter_at_offset(off):
            requested.append(off)
            return ('iter', off)

        map_origin = -200.0
        map_yoffset = 100.0
        view = SimpleNamespace(
            _buffer=SimpleNamespace(
                get_char_count=lambda: char_count,
                get_iter_at_offset=get_iter_at_offset),
            _collaborator_peers=peers,
            map=SimpleNamespace(
                compute_bounds=lambda _t: (True, _Rect(map_origin, 600)),
                buffer_to_window_coords=lambda kind, x, y: (
                    0, y - map_yoffset),
                get_line_yrange=lambda it: yranges[it[1]],
            ),
        )
        for name in ('_map_widget_y_for_layout', '_map_layout_to_view_y',
                     '_offset_line_pos'):
            setattr(view, name, getattr(OverviewMapView, name).__get__(view))
        ctx = Mock()
        with patch.object(
                module.ColorManager, 'is_high_contrast',
                return_value=high_contrast):
            OverviewMapView._draw_collaborator_marks(view, None, ctx, 4, height)
        return ctx, requested

    def test_collaborator_draw_colors_positions_clamp_and_folded(self):
        module = overview_map_viewgtk
        yranges = {0: (300, 4), 250: (500, 1), 500: (700, 5), 50: (350, 0)}
        # map layout y maps to view y as y - 300.
        peers = [
            {'name': 'Dave', 'head': 250, 'anchor': 250},
            {'name': 'Alice', 'head': 9999, 'anchor': None},
            {'name': 'Folded', 'head': 50},
            {'name': 'NoHead', 'head': None},
            {'name': 'BadHead', 'head': 'bad'},
            'not-a-dict',
            {'name': 'Neg', 'head': -10},
        ]
        ctx, requested = self._run_collaborator_draw(peers, yranges)
        # Sorted by view_y: Neg (view_y 0, offset 0), Dave (200, 250),
        # Alice (400, clamped to 500). Folded (queried then skipped) / bad skipped.
        self.assertIn(0, requested)
        self.assertIn(500, requested)
        self.assertIn(50, requested)
        ctx.rectangle.assert_has_calls([
            call(0, 0.0, 4, 4),
            call(0, 200.0, 4, module.MINIMUM_MARK_HEIGHT),
            call(0, 400.0, 4, 5),
        ])
        self.assertEqual(ctx.rectangle.call_count, 3)
        expected_colors = []
        for name in ('Neg', 'Dave', 'Alice'):
            r, g, b = adw_avatar_bright_rgb(name)
            expected_colors.append(call(r, g, b, 1.0))
        self.assertEqual(
            ctx.set_source_rgba.call_args_list, expected_colors)

    def test_collaborator_draw_selection_span_and_high_contrast(self):
        yranges = {
            0: (390, 4),
            100: (400, 4),
            300: (800, 6),
        }
        # view y = layout y - 300: line 0 -> 90, line 100 -> 100,
        # line 300 -> 500 (bottom 506).
        peers = [
            {'name': 'Alice', 'anchor': 300, 'head': 100},
            {'name': 'Dave', 'anchor': -50, 'head': 1000},
        ]
        ctx = self._run_collaborator_draw(
            peers, yranges, char_count=300, height=450)[0]
        # First peer (view_y 100) then second (view_y 500); selection rect
        # precedes its tick and is clipped to [0, 450].
        self.assertEqual(ctx.rectangle.call_count, 4)
        self.assertEqual(
            ctx.rectangle.call_args_list[0].args, (0, 100.0, 4, 350.0))
        self.assertEqual(
            ctx.rectangle.call_args_list[1].args, (0, 100.0, 4, 4))
        self.assertEqual(
            ctx.rectangle.call_args_list[2].args, (0, 90.0, 4, 360.0))
        self.assertEqual(
            ctx.rectangle.call_args_list[3].args, (0, 500.0, 4, 6))
        alphas = [c.args[3] for c in ctx.set_source_rgba.call_args_list]
        self.assertEqual(
            alphas, [overview_map_viewgtk.ColorManager.OPACITY_AREA_FILL, 1.0,
                     overview_map_viewgtk.ColorManager.OPACITY_AREA_FILL, 1.0])

        ctx_hc = self._run_collaborator_draw(
            peers, yranges, char_count=300, height=450, high_contrast=True)[0]
        self.assertEqual(ctx_hc.rectangle.call_count, 2)
        self.assertTrue(all(
            c.args[3] == 1.0 for c in ctx_hc.set_source_rgba.call_args_list))


ROOT = Path(__file__).resolve().parents[2]


def _gtk_display_ready():
    try:
        Gtk.init()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


gtk_ready = _gtk_display_ready()


def _pump(ms=40):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _pump_until(predicate, max_ms=2500, step_ms=30):
    elapsed = 0
    while elapsed < max_ms:
        if predicate():
            return True
        _pump(step_ms)
        elapsed += step_ms
    return bool(predicate())


@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class OverviewMapRealWidgetTest(unittest.TestCase):
    '''Real GtkSource.Map geometry and rendering checks on Xvfb.'''

    VIEW_H = 600

    def _build_view(self, lines, wrap=False, font_size=1.0, ed_width=900,
                    line_spacing=0, bottom_margin=150):
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_path(str(ROOT / 'data/resources/style_gtk.css'))
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.addCleanup(
            Gtk.StyleContext.remove_provider_for_display, display, css)
        font_css = Gtk.CssProvider()
        font_css.load_from_string(
            'textview.monospace { font-size: 13pt; font-family: "Monospace"; }\n')
        Gtk.StyleContext.add_provider_for_display(
            display, font_css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.addCleanup(
            Gtk.StyleContext.remove_provider_for_display, display, font_css)

        self.buffer = GtkSource.Buffer()
        self.buffer.set_text('\n'.join(lines))
        self.sv = GtkSource.View.new_with_buffer(self.buffer)
        self.sv.set_monospace(True)
        self.sv.set_wrap_mode(
            Gtk.WrapMode.WORD_CHAR if wrap else Gtk.WrapMode.NONE)
        if line_spacing:
            self.sv.set_pixels_above_lines(line_spacing // 2)
            self.sv.set_pixels_below_lines(
                line_spacing - line_spacing // 2)
            self.sv.set_pixels_inside_wrap(line_spacing)
        self.sv.set_bottom_margin(bottom_margin)
        self.sw = Gtk.ScrolledWindow()
        self.sw.set_child(self.sv)
        self.sw.set_size_request(ed_width, -1)
        self.sw.set_hexpand(False)
        self.sw.set_vexpand(False)
        self.sw.set_valign(Gtk.Align.START)
        self.sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
        self.sw.set_propagate_natural_height(True)
        self.sw.set_max_content_height(self.VIEW_H)

        self.row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.row.append(self.sw)
        self.omv = OverviewMapView(self.sv)
        self.omv.set_size_request(-1, self.VIEW_H)
        self.omv.set_vexpand(False)
        self.omv.set_valign(Gtk.Align.START)
        self.omv.set_wrap(wrap)
        self.omv.set_font_size(font_size)
        self.row.append(self.omv)
        self.window = Gtk.Window()
        self.window.set_default_size(ed_width + 300, self.VIEW_H)
        self.window.set_child(self.row)
        self.window.present()
        self.vadj = self.sv.get_vadjustment()
        self.addCleanup(self.window.destroy)

        old_cm_window = overview_map_viewgtk.ColorManager.main_window
        overview_map_viewgtk.ColorManager.main_window = self.window

        def restore_cm():
            overview_map_viewgtk.ColorManager.main_window = old_cm_window
        self.addCleanup(restore_cm)

        def settled():
            h = self.VIEW_H
            map_adj = self.omv.map.get_vadjustment()
            return (self.omv._viewport_area() is not None
                    and self.omv.get_height() == h
                    and self.omv.canvas.get_height() == h
                    and self.omv.map.get_height() >= h
                    and map_adj.get_page_size() >= map_adj.get_upper() - 0.5
                    and abs(map_adj.get_value()) < 0.5
                    and self.sw.get_height() == h
                    and self.sv.get_height() == h
                    and self.sv.get_visible_rect().height == h)

        self.assertTrue(_pump_until(settled),
                        (self.omv.get_height(), self.omv.canvas.get_height(),
                         self.omv.map.get_height(), self.sw.get_height(),
                         self.sv.get_height(),
                         self.omv.map.get_vadjustment().get_page_size(),
                         self.omv.map.get_vadjustment().get_upper()))
        _pump(80)

    def _render_rgb_rows(self):
        '''Render window offscreen; return callback matching pixels in omv.'''
        import cairo
        import os
        import tempfile
        fd, png_path = tempfile.mkstemp(suffix='.png')
        os.close(fd)
        try:
            wp = Gtk.WidgetPaintable.new(self.window)
            sw_, sh_ = self.window.get_width(), self.window.get_height()
            snap = Gtk.Snapshot.new()
            wp.snapshot(snap, sw_, sh_)
            tex = self.window.get_renderer().render_texture(
                snap.to_node(), None)
            with open(png_path, 'wb') as f:
                f.write(tex.save_to_png_bytes().get_data())
            surf = cairo.ImageSurface.create_from_png(png_path)
            stride = surf.get_stride()
            raw = bytes(surf.get_data())
        finally:
            os.unlink(png_path)
        bounds = self.omv.compute_bounds(self.window)[1]
        ox, oy = int(bounds.get_x()), int(bounds.get_y())
        om_w, om_h = self.omv.get_width(), self.omv.get_height()
        return raw, stride, ox, oy, om_w, om_h

    def test_uniform_press_hold_and_delta_drag(self):
        self._build_view(
            ['line %04d some text content' % i for i in range(1500)])
        self.vadj.set_value(
            (self.vadj.get_upper() - self.vadj.get_page_size()) * 0.35)
        _pump(120)
        area = self.omv._viewport_area()
        start_x = self.omv.get_width() * 0.6
        start_y = area[0] + area[1] / 2
        gesture = SimpleNamespace(set_state=Mock())
        self.omv._on_scroll_drag_begin(gesture, start_x, start_y)
        self.assertIsNotNone(self.omv._drag_start_value)
        count = []
        handler = self.vadj.connect('value-changed', lambda a: count.append(1))
        try:
            v0 = self.vadj.get_value()
            _pump(150)
            self.assertEqual(count, [])
            top0 = self.omv._viewport_area()[0]
            for off in (10.0, 30.0, 50.0):
                self.omv._on_scroll_drag_update(None, 0, off)
                _pump(40)
            # Repeated updates at the same offset never oscillate.
            count.clear()
            for _step in range(8):
                self.omv._on_scroll_drag_update(None, 0, 50.0)
                _pump(20)
            self.assertEqual(count, [])
            self.omv._on_scroll_drag_update(None, 0, 0.0)
            _pump(60)
            self.assertAlmostEqual(self.vadj.get_value(), v0, delta=1.0)
            self.assertAlmostEqual(self.omv._viewport_area()[0], top0, delta=1.5)
        finally:
            self.vadj.disconnect(handler)
            self.omv._on_scroll_drag_end(gesture)
        self.assertIsNone(self.omv._drag_start_value)

    def _check_box_and_mark_pixels(self, omv):
        omv.queue_draw_marks()
        _pump(60)
        omv.viewport_box.set_visible(False)
        _pump(40)
        without_box = self._render_rgb_rows()
        omv.viewport_box.set_visible(True)
        omv.queue_draw_marks()
        _pump(60)
        with_box = self._render_rgb_rows()
        raw1, stride, ox, oy, om_w, om_h = with_box
        raw2 = without_box[0]
        box_rows = []
        for yy in range(om_h):
            for xx in range(2, max(3, om_w - 2)):
                off = (oy + yy) * stride + (ox + xx) * 4
                if sum(abs(raw1[off + c] - raw2[off + c])
                       for c in range(3)) > 25:
                    box_rows.append(yy)
                    break
        green_rows = []
        for yy in range(om_h):
            for xx in range(0, 5):
                off = (oy + yy) * stride + (ox + xx) * 4
                b, g, r = raw1[off], raw1[off + 1], raw1[off + 2]
                if g > 180 and r < 60 and b < 60:
                    green_rows.append(yy)
                    break
        self.assertTrue(box_rows, 'viewport box not painted')
        return box_rows, green_rows

    def _line_at_box_edge(self, box_view_y):
        map_layout_y = self.omv._view_y_to_map_layout(box_view_y)
        return self.omv.map.get_line_at_y(int(map_layout_y))[0].get_line()

    def _check_wrap_box_and_marks(self, ed_width):
        lines = []
        for i in range(1200):
            if i % 8 < 3:
                lines.append('%% short command %d' % i)
            else:
                lines.append('para %d ' % i + 'word ' * (20 + (i % 6) * 15))
        self._build_view(
            lines, wrap=True, font_size=0.75, ed_width=ed_width,
            line_spacing=8, bottom_margin=200)
        target = {'line': 0}
        omv = self.omv
        omv.get_marks = lambda a, b: [(target['line'] + 1, 'error')]
        omv.get_mark_color = lambda kind: Gdk.RGBA(0, 1, 0, 1)
        native = omv._get_slider()
        if native is not None:
            self.assertFalse(native.get_visible())

        for frac in (0.1, 0.35, 0.6, 0.85):
            self.vadj.set_value(
                (self.vadj.get_upper() - self.vadj.get_page_size()) * frac)
            _pump(150)
            vis = self.sv.get_visible_rect()
            top_line = self.sv.get_line_at_y(int(vis.y))[0].get_line()
            target['line'] = self.sv.get_line_at_y(
                int(vis.y + vis.height * 0.5))[0].get_line()
            bot_line = self.sv.get_line_at_y(
                int(vis.y + vis.height - 2))[0].get_line()
            box_top, box_h = omv._viewport_area()

            self.assertAlmostEqual(
                self._line_at_box_edge(box_top), top_line, delta=1)
            self.assertAlmostEqual(
                self._line_at_box_edge(box_top + box_h), bot_line, delta=2)

            box_rows, green_rows = self._check_box_and_mark_pixels(omv)
            self.assertAlmostEqual(min(box_rows), box_top, delta=2.0)
            self.assertAlmostEqual(max(box_rows), box_top + box_h, delta=2.5)
            self.assertTrue(green_rows, 'center-line mark not painted')
            self.assertTrue(all(
                min(box_rows) - 1 <= gy <= max(box_rows) + 1
                for gy in green_rows), (min(box_rows), max(box_rows),
                                        min(green_rows), max(green_rows)))
            mark_it = self.buffer.get_iter_at_line(target['line'])[1]
            lyr_y, lyr_h = omv.map.get_line_yrange(mark_it)
            mark_top_expected = omv._map_layout_to_view_y(lyr_y)
            mark_h_expected = max(overview_map_viewgtk.MINIMUM_MARK_HEIGHT, lyr_h)
            self.assertAlmostEqual(min(green_rows), mark_top_expected,
                                   delta=1.5)
            self.assertAlmostEqual(
                max(green_rows) - min(green_rows) + 1,
                mark_h_expected, delta=2.0)

    def test_wrap_mismatch_box_and_marks_narrow_editor(self):
        self._check_wrap_box_and_marks(520)

    def test_wrap_mismatch_box_and_marks_wide_editor(self):
        self._check_wrap_box_and_marks(1150)

    def test_collaborator_marks_pixels_track_lines_on_outer_edge(self):
        lines = ['row %d ' % i + 'word ' * 14 for i in range(400)]
        self._build_view(
            lines, wrap=True, font_size=0.9, ed_width=700,
            line_spacing=4, bottom_margin=200)
        omv = self.omv
        rgb_a = tuple(round(c * 255) for c in adw_avatar_bright_rgb('Alice'))
        rgb_b = tuple(round(c * 255) for c in adw_avatar_bright_rgb('Dave'))
        self.assertNotEqual(rgb_a, rgb_b)

        def expected_top_and_h(offset):
            it = self.buffer.get_iter_at_offset(offset)
            y, lh = omv.map.get_line_yrange(it)
            return omv._map_layout_to_view_y(y), max(
                overview_map_viewgtk.MINIMUM_MARK_HEIGHT, lh)

        def matching_rows(rgb):
            raw, stride, ox, oy, om_w, om_h = self._render_rgb_rows()
            c_bounds = omv.collaborator_marks.compute_bounds(omv)[1]
            self.assertGreaterEqual(c_bounds.get_x(), om_w - 8)
            xx = int(c_bounds.get_x()) + int(c_bounds.get_width()) // 2
            rows = []
            for yy in range(om_h):
                off = (oy + yy) * stride + (ox + xx) * 4
                b, g, r = raw[off], raw[off + 1], raw[off + 2]
                if (abs(r - rgb[0]) <= 4 and abs(g - rgb[1]) <= 4
                        and abs(b - rgb[2]) <= 4):
                    rows.append(yy)
            return rows

        for frac in (0.0, 0.35, 0.7):
            self.vadj.set_value(
                (self.vadj.get_upper() - self.vadj.get_page_size()) * frac)
            _pump(120)
            # Pick two lines inside the slice of the file currently framed by
            # the minimap (offscreen lines are clipped like other marks).
            top_layout = omv._view_y_to_map_layout(0.0)
            bot_layout = omv._view_y_to_map_layout(float(self.VIEW_H))
            first = omv.map.get_line_at_y(int(top_layout))[0].get_line()
            last = omv.map.get_line_at_y(int(bot_layout))[0].get_line()
            self.assertGreater(last - first, 6, (first, last))
            line_a = first + (last - first) // 3
            line_b = first + 2 * (last - first) // 3
            off_a = self.buffer.get_iter_at_line(line_a)[1].get_offset()
            off_b = self.buffer.get_iter_at_line(line_b)[1].get_offset()
            peers = [
                {'name': 'Alice', 'head': off_a, 'anchor': off_a},
                {'name': 'Dave', 'head': off_b, 'anchor': off_b},
            ]
            omv.set_collaborator_peers(peers)
            omv.queue_draw_marks()
            _pump(80)
            top_a, h_a = expected_top_and_h(off_a)
            top_b, h_b = expected_top_and_h(off_b)
            rows_a = matching_rows(rgb_a)
            rows_b = matching_rows(rgb_b)
            self.assertTrue(rows_a, 'Alice tick not painted on right edge')
            self.assertTrue(rows_b, 'Dave tick not painted on right edge')
            self.assertAlmostEqual(min(rows_a), top_a, delta=2.0)
            self.assertAlmostEqual(
                max(rows_a) - min(rows_a) + 1, h_a, delta=2.5)
            self.assertAlmostEqual(min(rows_b), top_b, delta=2.0)
            self.assertAlmostEqual(
                max(rows_b) - min(rows_b) + 1, h_b, delta=2.5)

        omv.set_collaborator_peers([])
        _pump(80)
        self.assertEqual(matching_rows(rgb_a), [])
        self.assertEqual(matching_rows(rgb_b), [])

    def _check_wrap_click_and_drag(self, ed_width):
        lines = []
        for i in range(1200):
            if i % 6 < 2:
                lines.append('\\subsection{s%d}' % i)
            else:
                lines.append('text %d ' % i + 'w ' * (40 + (i % 7) * 30))
        self._build_view(
            lines, wrap=True, font_size=0.75, ed_width=ed_width,
            line_spacing=8, bottom_margin=200)
        omv = self.omv

        # Track click outside the box puts that minimap line at editor top,
        # jumps once on press, and never drifts while held or on release.
        box_top, box_h = omv._viewport_area()
        y_click = (box_top - 40) if box_top > 80 else min(
            omv.get_height() - 8, box_top + box_h + 40)
        self.assertTrue(y_click < box_top or y_click > box_top + box_h)
        map_layout_before = omv._view_y_to_map_layout(y_click)
        clicked_line = omv.map.get_line_at_y(int(map_layout_before))[0].get_line()
        gesture = SimpleNamespace(set_state=Mock())
        omv._on_scroll_drag_begin(gesture, omv.get_width() * 0.6, y_click)
        after_jump = self.vadj.get_value()
        count = []
        handler = self.vadj.connect('value-changed', lambda a: count.append(1))
        _pump(200)
        self.assertEqual(count, [])
        omv._on_scroll_drag_end(gesture)
        _pump(100)
        self.assertEqual(count, [])
        self.vadj.disconnect(handler)
        self.assertAlmostEqual(self.vadj.get_value(), after_jump, delta=0.5)
        editor_top_line = self.sv.get_line_at_y(
            int(self.sv.get_visible_rect().y))[0].get_line()
        self.assertAlmostEqual(editor_top_line, clicked_line, delta=1)

        # Drag the slider: positive offsets scroll monotonically, box stays on
        # the editor's visible lines, offset 0 returns to the start value, and
        # repeated offsets at rest produce zero scroll changes.
        area = omv._viewport_area()
        sx = omv.get_width() * 0.6
        sy = area[0] + area[1] / 2
        box0 = area[0]
        omv._on_scroll_drag_begin(gesture, sx, sy)
        v0 = self.vadj.get_value()
        prev_off, prev_v = 0.0, v0
        try:
            for off in (6.0, 15.0, 25.0, 15.0, 6.0, 0.0):
                omv._on_scroll_drag_update(None, 0, off)
                _pump(50)
                self.assertAlmostEqual(
                    omv._viewport_area()[0], box0 + off, delta=2.5)
                val = self.vadj.get_value()
                if off > prev_off:
                    self.assertGreater(val, prev_v)
                elif off < prev_off:
                    self.assertLess(val, prev_v)
                prev_off, prev_v = off, val
                box_t = omv._viewport_area()[0]
                vis = self.sv.get_visible_rect()
                ed_top = self.sv.get_line_at_y(int(vis.y))[0].get_line()
                self.assertAlmostEqual(
                    self._line_at_box_edge(box_t), ed_top, delta=1)
            self.assertAlmostEqual(self.vadj.get_value(), v0, delta=1.0)

            omv._on_scroll_drag_update(None, 0, 12.0)
            _pump(40)
            count.clear()
            count_handler = self.vadj.connect(
                'value-changed', lambda a: count.append(1))
            for _step in range(6):
                omv._on_scroll_drag_update(None, 0, 12.0)
                _pump(20)
            self.vadj.disconnect(count_handler)
            self.assertEqual(count, [])
        finally:
            omv._on_scroll_drag_end(gesture)

    def test_wrap_mismatch_click_and_drag_narrow_editor(self):
        self._check_wrap_click_and_drag(520)

    def test_wrap_mismatch_click_and_drag_wide_editor(self):
        self._check_wrap_click_and_drag(1150)

    def test_track_click_immediate_top_alignment_and_no_drift(self):
        self._build_view(
            ['line %04d some text content' % i for i in range(1500)],
            bottom_margin=150)
        area = self.omv._viewport_area()
        if area[0] > 80:
            y_click = area[0] * 0.5
        else:
            y_click = min(self.omv.get_height() - 8, area[0] + area[1] + 80)
        map_y_before = self.omv._view_y_to_map_layout(y_click)
        clicked_line = self.omv.map.get_line_at_y(int(map_y_before))[0].get_line()
        gesture = SimpleNamespace(set_state=Mock())
        self.omv._on_scroll_drag_begin(gesture, self.omv.get_width() * 0.6, y_click)
        val_at_press = self.vadj.get_value()
        count = []
        handler = self.vadj.connect('value-changed', lambda a: count.append(1))
        _pump(250)
        self.assertEqual(count, [])
        self.omv._on_scroll_drag_end(gesture)
        _pump(100)
        self.assertEqual(count, [])
        self.vadj.disconnect(handler)
        self.assertAlmostEqual(self.vadj.get_value(), val_at_press, delta=0.5)
        editor_top_line = self.sv.get_line_at_y(
            int(self.sv.get_visible_rect().y))[0].get_line()
        self.assertEqual(editor_top_line, clicked_line)

    def test_real_pointer_events_via_xtest(self):
        import ctypes
        import ctypes.util
        import os
        import warnings

        xtst_name = ctypes.util.find_library('Xtst')
        if not xtst_name:
            self.skipTest('libXtst is not installed')
        try:
            gi.require_version('GdkX11', '4.0')
            from gi.repository import GdkX11  # noqa: F401
        except Exception as exc:
            self.skipTest('GdkX11 unavailable: %s' % exc)
        if Gdk.Display.get_default().get_name() != os.environ.get('DISPLAY'):
            self.skipTest('GTK is not running on the $DISPLAY X server')

        self._build_view(
            ['line %04d some text content' % i for i in range(1500)])
        libX11 = ctypes.CDLL('libX11.so.6')
        libXtst = ctypes.CDLL(xtst_name)
        libX11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        libX11.XOpenDisplay.restype = ctypes.c_void_p
        libX11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        libX11.XDefaultRootWindow.restype = ctypes.c_ulong
        libX11.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong)]
        libXtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_ulong]
        libXtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_bool, ctypes.c_ulong]
        libX11.XFlush.argtypes = [ctypes.c_void_p]

        dpy = libX11.XOpenDisplay(None)
        root = libX11.XDefaultRootWindow(dpy)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', DeprecationWarning)
            xid = self.window.get_surface().get_xid()
        ox, oy, child = (ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong())
        libX11.XTranslateCoordinates(
            dpy, xid, root, 0, 0, ctypes.byref(ox), ctypes.byref(oy),
            ctypes.byref(child))

        def move_to(x, y, wait=30):
            bounds = self.omv.compute_bounds(self.window)[1]
            rx = ox.value + int(round(bounds.get_x() + x))
            ry = oy.value + int(round(bounds.get_y() + y))
            libXtst.XTestFakeMotionEvent(dpy, -1, rx, ry, 0)
            libX11.XFlush(dpy)
            _pump(wait)

        def btn(pressed):
            libXtst.XTestFakeButtonEvent(dpy, 1, pressed, 0)
            libX11.XFlush(dpy)

        self.vadj.set_value(
            (self.vadj.get_upper() - self.vadj.get_page_size()) * 0.4)
        _pump(150)
        area = self.omv._viewport_area()
        cx = self.omv.get_width() * 0.6
        cy = area[0] + area[1] / 2
        move_to(cx, cy)
        v0 = self.vadj.get_value()
        events = []
        handler = self.vadj.connect(
            'value-changed', lambda a: events.append(a.get_value()))
        self.addCleanup(self.vadj.disconnect, handler)

        btn(True)
        _pump(300)
        self.assertEqual(events, [])
        self.assertAlmostEqual(self.vadj.get_value(), v0, delta=0.5)

        move_to(cx, cy + 20)
        move_to(cx, cy + 45)
        dragged_value = self.vadj.get_value()
        events.clear()
        _pump(250)
        self.assertEqual(events, [])
        self.assertAlmostEqual(self.vadj.get_value(), dragged_value, delta=0.5)
        move_to(cx, cy + 20)
        move_to(cx, cy)
        btn(False)
        _pump(100)
        self.assertAlmostEqual(self.vadj.get_value(), v0, delta=2.0)
        self.assertIsNone(self.omv._drag_start_value)

        # Track click jumps once on press and does not drift on hold/release.
        area = self.omv._viewport_area()
        if area[0] > 80:
            y_out = area[0] * 0.5
        else:
            y_out = min(self.omv.get_height() - 8, area[0] + area[1] + 80)
        move_to(cx, y_out)
        events.clear()
        btn(True)
        _pump(50)
        after_press = self.vadj.get_value()
        events.clear()
        _pump(200)
        self.assertEqual(events, [])
        btn(False)
        _pump(150)
        self.assertEqual(events, [])
        self.assertAlmostEqual(self.vadj.get_value(), after_press, delta=0.5)


if __name__ == '__main__':
    unittest.main()
