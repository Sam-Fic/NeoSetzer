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
from gi.repository import Gdk, Gio, GLib, Gtk, GtkSource

from setzer.collab.cursors import adw_avatar_bright_rgb
import setzer.document.overview_map.overview_map as overview_map
import setzer.document.overview_map.overview_map_viewgtk as overview_map_viewgtk
from setzer.document.overview_map.overview_map_viewgtk import OverviewMapView
from setzer.settings.settings import Settings
from setzer.workspace.actions.actions import Actions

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
            overview_map_font_size=1.0, overview_map_size='proportional')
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

    def test_size_mode_follows_settings_and_reaches_all_maps(self):
        first = self.create_shown()
        second = overview_map.OverviewMap(self.document)
        first.view.set_size_mode.assert_called_with('proportional')
        self.settings.set_value('preferences', 'overview_map_size', 'fill')
        first.view.set_size_mode.assert_called_with('fill')
        second.view.set_size_mode.assert_called_with('fill')
        self.settings.set_value('preferences', 'overview_map_size', 'fit')
        first.view.set_size_mode.assert_called_with('fit')
        second.view.set_size_mode.assert_called_with('fit')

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


class OverviewMapSettingsAndMenuUnitTest(unittest.TestCase):

    def test_defaults_and_import_validation(self):
        settings = Settings.__new__(Settings)
        settings.defaults = {}
        settings.set_defaults()
        self.assertEqual(
            settings.defaults['preferences']['overview_map_size'],
            'proportional')
        for mode in ('proportional', 'fill', 'fit'):
            self.assertTrue(settings.is_valid_imported_value(
                'preferences', 'overview_map_size', mode))
        for bad in ('stretch', '', None, 1):
            self.assertFalse(settings.is_valid_imported_value(
                'preferences', 'overview_map_size', bad))

    def test_menu_model_sections_and_targets(self):
        model = Gio.Menu()
        overview_map_viewgtk.append_overview_map_sections(model)
        self.assertEqual(model.get_n_items(), 2)

        toggle_section = model.get_item_link(0, Gio.MENU_LINK_SECTION)
        self.assertEqual(toggle_section.get_n_items(), 1)
        label = toggle_section.get_item_attribute_value(0, 'label', None)
        action = toggle_section.get_item_attribute_value(0, 'action', None)
        self.assertEqual(label.get_string(), 'Show Overview Map')
        self.assertEqual(action.get_string(), 'win.toggle-overview-map')

        size_section = model.get_item_link(1, Gio.MENU_LINK_SECTION)
        self.assertEqual(size_section.get_n_items(), 1)
        sub_label = size_section.get_item_attribute_value(0, 'label', None)
        self.assertEqual(sub_label.get_string(), 'Vertical Size')
        submenu = size_section.get_item_link(0, Gio.MENU_LINK_SUBMENU)
        self.assertIsNotNone(submenu)
        self.assertEqual(submenu.get_n_items(), 3)
        for index, (expected_label, expected_target) in enumerate((
                ('Proportional', 'proportional'),
                ('Fill', 'fill'),
                ('Fit', 'fit'))):
            item_label = submenu.get_item_attribute_value(
                index, 'label', None).get_string()
            item_action = submenu.get_item_attribute_value(
                index, 'action', None).get_string()
            target = submenu.get_item_attribute_value(
                index, 'target', None)
            self.assertEqual(item_label, expected_label)
            self.assertEqual(item_action, 'win.set-overview-map-size')
            self.assertIsNotNone(target)
            self.assertEqual(target.get_string(), expected_target)

    def test_set_size_mode_normalizes_invalid_values(self):
        view = SimpleNamespace(
            _size_mode='proportional',
            canvas=SimpleNamespace(queue_allocate=lambda: None),
            queue_draw_marks=lambda *a: None,
        )
        set_size_mode = OverviewMapView.set_size_mode.__get__(view)
        get_size_mode = OverviewMapView.get_size_mode.__get__(view)
        set_size_mode('fill')
        self.assertEqual(get_size_mode(), 'fill')
        set_size_mode('fit')
        self.assertEqual(get_size_mode(), 'fit')
        set_size_mode('bogus')
        self.assertEqual(get_size_mode(), 'proportional')

    def _make_actions(self, **values):
        settings = FakeSettings(**values)
        a = Actions.__new__(Actions)
        a.settings = settings
        a.actions = {}
        toggle = Gio.SimpleAction.new_stateful(
            'toggle-overview-map', None,
            GLib.Variant.new_boolean(bool(values['show_overview_map'])))
        toggle.connect('activate', a.toggle_overview_map)
        size = Gio.SimpleAction.new_stateful(
            'set-overview-map-size', GLib.VariantType('s'),
            GLib.Variant('s', values['overview_map_size']))
        size.connect('activate', a.set_overview_map_size)
        a.actions['toggle-overview-map'] = toggle
        a.actions['set-overview-map-size'] = size
        settings.connect('settings_changed', a.on_overview_map_setting_changed)
        return a, settings, toggle, size

    def test_actions_toggle_and_select_size_sync_state(self):
        a, settings, toggle, size = self._make_actions(
            show_overview_map=True, overview_map_size='proportional')
        toggle.activate(None)
        self.assertFalse(settings.values['show_overview_map'])
        self.assertFalse(toggle.get_state().get_boolean())
        toggle.activate(None)
        self.assertTrue(settings.values['show_overview_map'])
        self.assertTrue(toggle.get_state().get_boolean())

        size.activate(GLib.Variant('s', 'fill'))
        self.assertEqual(settings.values['overview_map_size'], 'fill')
        self.assertEqual(size.get_state().get_string(), 'fill')
        size.activate(GLib.Variant('s', 'invalid'))
        self.assertEqual(settings.values['overview_map_size'], 'fill')
        self.assertEqual(size.get_state().get_string(), 'fill')

        settings.set_value('preferences', 'overview_map_size', 'fit')
        self.assertEqual(size.get_state().get_string(), 'fit')
        settings.values['overview_map_size'] = 'proportional'
        settings.values['show_overview_map'] = False
        a.on_overview_map_setting_changed(settings, ('preferences', None, None))
        self.assertEqual(size.get_state().get_string(), 'proportional')
        self.assertFalse(toggle.get_state().get_boolean())
        a.on_overview_map_setting_changed(settings, 'bad-payload')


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
            get_height=lambda: 600.0,
            _source_view=SimpleNamespace(
                get_vadjustment=lambda: self.adjustment),
            _drag_start_value=None,
            _drag_value_per_px=None,
            _drag_value_span=None,
            _drag_box_height=None,
            _value_span_cache=None,
            _slider_height_cache=None,
            _slider_refresh_id=None,
            _get_slider_area=lambda: self.area,
            _live_value_span=lambda: self.adjustment.get_upper()
            - self.adjustment.get_page_size() - self.adjustment.get_lower(),
            _compute_slider_height=lambda: self.area[1],
            _scroll_value_span=lambda: OverviewMapView._scroll_value_span(
                view),
            _slider_height=lambda: OverviewMapView._slider_height(view),
            _schedule_slider_cache_refresh=lambda: None,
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

    def make_view(self, ed_h=None, map_h=None, size_mode='proportional',
                  view_h=600.0, visible_h=120.0, page_size=50.0):
        ed_h = list(ed_h or self.ED_H)
        map_h = list(map_h or self.MAP_H)
        knots = [(0.0, 0.0)]
        for eh, kh in zip(ed_h, map_h):
            last_e, last_k = knots[-1]
            knots.append((last_e + eh, last_k + kh))
        e_knots = [pair[0] for pair in knots]
        k_knots = [pair[1] for pair in knots]

        state = {'map_yoffset': 50.0}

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
            value=100.0, lower=0.0, upper=e_knots[-1] + 20.0,
            page_size=page_size)
        buffer = SimpleNamespace(
            get_line_count=lambda: len(ed_h),
            get_iter_at_line=lambda line: (True, _KIter(line)),
        )
        source_view = SimpleNamespace(
            get_vadjustment=lambda: ed_adj,
            get_line_yrange=lambda it: (e_knots[it.line], ed_h[it.line]),
            get_line_at_y=lambda y: editor_line_at(y),
            get_visible_rect=lambda: SimpleNamespace(
                y=ed_adj.get_value() - self.TOP_MARGIN, height=visible_h),
            get_top_margin=lambda: self.TOP_MARGIN,
            scroll_to_iter=Mock(),
        )
        map_widget = SimpleNamespace(
            get_line_yrange=lambda it: (k_knots[it.line], map_h[it.line]),
            get_line_at_y=lambda y: map_line_at(y),
            window_to_buffer_coords=w2b,
            buffer_to_window_coords=b2w,
        )
        view = SimpleNamespace(
            _buffer=buffer, _source_view=source_view, map=map_widget,
            _size_mode=size_mode, get_height=lambda: view_h,
            _slider_height_cache=None, _value_span_cache=None,
            _drag_box_height=None, _drag_value_span=None,
            _drag_start_value=None, _drag_value_per_px=None,
            _slider_refresh_id=None)
        for name in ('_line_span', '_editor_y_to_map_y', '_map_y_to_editor_y',
                     '_viewport_layout_bounds', '_has_fixed_picture',
                     '_compute_slider_height', '_slider_height',
                     '_live_value_span', '_scroll_value_span',
                     '_map_widget_y_for_layout', '_box_frac',
                     '_map_view_transform', '_map_layout_to_view_y',
                     '_view_y_to_map_layout',
                     '_viewport_area', '_box_view_top_at_value',
                     '_editor_value_per_map_pixel',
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

    def test_viewport_area_has_stable_height_and_linear_top(self):
        view, ed_adj, _sv, state = self.make_view()
        state['map_yoffset'] = 4.0
        # C = k_max - k_min = 33 map px; ed_total = upper - lower = 260;
        # visible_h = 120 -> box_h = 33 * (120 / 260).
        expected_h = 33.0 * (120.0 / 260.0)
        for value in (100.0, 0.0, 30.0, 90.0, 150.0, 210.0):
            ed_adj.set_value(value)
            top, box_h = view._viewport_area()
            self.assertAlmostEqual(box_h, expected_h, places=9)
            self.assertAlmostEqual(
                top, (600.0 - expected_h) * (value / 210.0), places=9)
            # Top edge still sits on the map position of editor visible top.
            k_top = view._editor_y_to_map_y(
                view._source_view.get_visible_rect().y)
            self.assertAlmostEqual(
                top, view._map_layout_to_view_y(k_top), places=9)

    def test_jump_maps_clicked_minimap_point_to_editor_top_directly(self):
        view, ed_adj, source_view, state = self.make_view()
        state['map_yoffset'] = 4.0
        # Pick the view y where map layout y = 7 (mid of line 1) is drawn.
        map_layout_y = 7
        view_y = view._map_layout_to_view_y(map_layout_y)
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

    def test_wrap_mismatch_drag_tracks_pointer_exactly_and_monotonically(self):
        ed_h = [16.0, 16.0, 140.0, 170.0, 16.0, 186.0] * 10
        map_h = [1.0, 3.0, 21.0, 24.0, 3.0, 28.0] * 10
        view, ed_adj, _sv, _state = self.make_view(
            ed_h=ed_h, map_h=map_h, view_h=600.0, visible_h=120.0)
        gesture = SimpleNamespace(set_state=Mock())
        view.handle = None
        view.pick = lambda *a: None
        view.queue_draw_marks = lambda *a: None
        view._schedule_slider_cache_refresh = lambda: None
        view._get_slider_area = lambda: view._viewport_area()
        for name in ('_is_in_handle', '_reset_scroll_drag',
                     '_on_scroll_drag_begin', '_on_scroll_drag_update',
                     '_on_scroll_drag_end'):
            setattr(view, name,
                    getattr(OverviewMapView, name).__get__(view))

        value_span = (ed_adj.get_upper() - ed_adj.get_page_size()
                      - ed_adj.get_lower())
        ed_adj.set_value(ed_adj.get_lower() + value_span * 0.4)
        box0, box_h0 = view._viewport_area()
        view._on_scroll_drag_begin(gesture, 20.0, box0 + box_h0 * 0.5)
        prev_top = box0
        for off in range(0, 241, 2):
            view._on_scroll_drag_update(None, 0.0, float(off))
            top, box_h = view._viewport_area()
            self.assertAlmostEqual(box_h, box_h0, places=9)
            self.assertAlmostEqual(top, box0 + off, places=6)
            self.assertGreaterEqual(top, prev_top)
            prev_top = top
        view._on_scroll_drag_end(gesture)

    def _assert_box_frames_visible_lines(self, view, source_view, delta=1):
        top, box_h = view._viewport_area()
        vis = source_view.get_visible_rect()
        ed_top_line = source_view.get_line_at_y(int(vis.y))[0].get_line()
        ed_bot_line = source_view.get_line_at_y(
            int(vis.y + vis.height - 1))[0].get_line()
        map_top_line = view.map.get_line_at_y(
            int(view._view_y_to_map_layout(top)))[0].get_line()
        map_bot_line = view.map.get_line_at_y(
            int(view._view_y_to_map_layout(top + box_h)))[0].get_line()
        self.assertAlmostEqual(map_top_line, ed_top_line, delta=delta)
        self.assertAlmostEqual(map_bot_line, ed_bot_line, delta=delta)

    def test_fill_short_file_stretches_to_full_height_and_stays_stationary(self):
        ed_h = [20.0] * 120
        map_h = [2.0] * 120
        view, ed_adj, source_view, _state = self.make_view(
            ed_h=ed_h, map_h=map_h, size_mode='fill',
            view_h=600.0, visible_h=200.0, page_size=200.0)
        origin0, scale = view._map_view_transform()
        self.assertAlmostEqual(scale, 600.0 / 240.0, places=9)
        k_min = view._line_span(0)[2]
        k_max = view._line_span(119)[3]
        self.assertAlmostEqual(view._map_layout_to_view_y(k_min), 0.0, places=6)
        self.assertAlmostEqual(
            view._map_layout_to_view_y(k_max), 600.0, places=6)

        value_span = ed_adj.get_upper() - ed_adj.get_page_size() - ed_adj.get_lower()
        for frac in (0.0, 0.35, 0.7, 1.0):
            ed_adj.set_value(ed_adj.get_lower() + value_span * frac)
            origin, cur_scale = view._map_view_transform()
            self.assertAlmostEqual(origin, origin0, places=9)
            self.assertAlmostEqual(cur_scale, scale, places=9)
            self._assert_box_frames_visible_lines(view, source_view)
            top, box_h = view._viewport_area()
            self.assertGreaterEqual(top, -1.0)
            self.assertLessEqual(top + box_h, 601.0)

        for k in (0.0, 10.3, 117.6, 239.0):
            back = view._view_y_to_map_layout(view._map_layout_to_view_y(k))
            self.assertAlmostEqual(back, k, delta=1.0)

    def test_fill_long_file_matches_proportional(self):
        ed_h = [20.0] * 200
        map_h = [5.0] * 200
        view_fill, adj_fill, _sv1, _ = self.make_view(
            ed_h=ed_h, map_h=map_h, size_mode='fill', view_h=600.0)
        view_prop, adj_prop, _sv2, _ = self.make_view(
            ed_h=ed_h, map_h=map_h, size_mode='proportional', view_h=600.0)
        span = adj_fill.get_upper() - adj_fill.get_page_size() - adj_fill.get_lower()
        for frac in (0.0, 0.3, 0.8):
            adj_fill.set_value(adj_fill.get_lower() + span * frac)
            adj_prop.set_value(adj_prop.get_lower() + span * frac)
            _o, scale = view_fill._map_view_transform()
            self.assertEqual(scale, 1.0)
            self.assertAlmostEqual(
                view_fill._map_view_transform()[0],
                view_prop._map_view_transform()[0], places=9)
            self.assertAlmostEqual(
                view_fill._viewport_area()[0],
                view_prop._viewport_area()[0], places=6)

    def test_fit_long_file_shrinks_to_view_height_and_stays_stationary(self):
        ed_h = [20.0] * 200
        map_h = [4.0] * 200
        view, ed_adj, source_view, _state = self.make_view(
            ed_h=ed_h, map_h=map_h, size_mode='fit',
            view_h=400.0, visible_h=100.0, page_size=100.0)
        origin0, scale = view._map_view_transform()
        self.assertAlmostEqual(scale, 0.5, places=9)
        k_min = view._line_span(0)[2]
        k_max = view._line_span(199)[3]
        self.assertAlmostEqual(view._map_layout_to_view_y(k_min), 0.0, places=6)
        self.assertAlmostEqual(
            view._map_layout_to_view_y(k_max), 400.0, places=6)

        span = ed_adj.get_upper() - ed_adj.get_page_size() - ed_adj.get_lower()
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            ed_adj.set_value(ed_adj.get_lower() + span * frac)
            origin, cur_scale = view._map_view_transform()
            self.assertAlmostEqual(origin, origin0, places=9)
            self.assertAlmostEqual(cur_scale, scale, places=9)
            self._assert_box_frames_visible_lines(view, source_view)
            top, box_h = view._viewport_area()
            self.assertGreaterEqual(top, -1.0)
            self.assertLessEqual(top + box_h, 401.0)

        for k in (0.0, 7.3, 200.6, 799.0):
            back = view._view_y_to_map_layout(view._map_layout_to_view_y(k))
            self.assertAlmostEqual(back, k, delta=1.0)

    def test_fit_short_file_does_not_enlarge(self):
        view, ed_adj, source_view, _state = self.make_view(size_mode='fit')
        origin0, scale = view._map_view_transform()
        self.assertEqual(scale, 1.0)
        k_min = view._line_span(0)[2]
        k_max = view._line_span(4)[3]
        self.assertAlmostEqual(view._map_layout_to_view_y(k_min), 0.0, places=6)
        self.assertAlmostEqual(view._map_layout_to_view_y(k_max), 33.0, places=6)
        ed_adj.set_value(150.0)
        self.assertAlmostEqual(
            view._map_view_transform()[0], origin0, places=9)
        self._assert_box_frames_visible_lines(view, source_view)

    def test_fixed_picture_drag_ratio_matches_total_box_travel(self):
        for mode, ed_h, map_h, view_h in (
                ('fit', [20.0] * 200, [4.0] * 200, 400.0),
                ('fill', [20.0] * 100, [2.0] * 100, 600.0)):
            view, ed_adj, _sv, _state = self.make_view(
                ed_h=ed_h, map_h=map_h, size_mode=mode, view_h=view_h)
            lower = ed_adj.get_lower()
            span = ed_adj.get_upper() - ed_adj.get_page_size() - lower
            ratio = view._editor_value_per_map_pixel()
            travel = (view._box_view_top_at_value(lower + span)
                      - view._box_view_top_at_value(lower))
            self.assertGreater(travel, 0.0)
            self.assertAlmostEqual(ratio * travel, span, places=6)

    def test_box_view_top_at_value_matches_viewport_area(self):
        for mode in ('proportional', 'fit', 'fill'):
            view, ed_adj, _sv, _state = self.make_view(size_mode=mode)
            lower = ed_adj.get_lower()
            span = ed_adj.get_upper() - ed_adj.get_page_size() - lower
            for frac in (0.0, 0.25, 0.5, 0.8, 1.0):
                value = lower + span * frac
                ed_adj.set_value(value)
                self.assertAlmostEqual(
                    view._box_view_top_at_value(value),
                    view._viewport_area()[0], places=6)

    def test_transform_guards_nonpositive_height(self):
        view, _adj, _sv, _state = self.make_view(size_mode='fit', view_h=0.0)
        self.assertEqual(view._map_view_transform(), (0.0, 1.0))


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
            _map_view_transform=lambda: (map_origin, 1.0),
            map=SimpleNamespace(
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

    def test_marks_height_scales_with_map_scale(self):
        module = overview_map_viewgtk
        iters = {2: object(), 3: object()}
        buffer = SimpleNamespace(
            get_iter_at_line=lambda line: (True, iters[line]))
        yranges = {iters[2]: (100, 4), iters[3]: (120, 1)}
        view = SimpleNamespace(
            get_marks=lambda first, last: [(3, 'error'), (4, 'error')],
            get_mark_color=lambda kind: (1.0, 0.0, 0.0, 1.0),
            _buffer=buffer,
            _map_view_transform=lambda: (-50.0, 1.5),
            map=SimpleNamespace(
                window_to_buffer_coords=lambda kind, x, y: (0, y),
                buffer_to_window_coords=lambda kind, x, y: (0, y),
                get_line_at_y=lambda y: (
                    SimpleNamespace(get_line=lambda: 0), 0),
                get_line_yrange=lambda it: yranges[it],
            ),
        )
        for name in ('_map_widget_y_for_layout', '_map_layout_to_view_y',
                     '_view_y_to_map_layout'):
            setattr(view, name,
                    getattr(OverviewMapView, name).__get__(view))
        ctx = Mock()
        area = SimpleNamespace(get_direction=lambda: Gtk.TextDirection.LTR)
        with patch.object(module.Gdk, 'cairo_set_source_rgba'):
            OverviewMapView._draw_marks(view, area, ctx, 5, 300)
        mark_width = module.UIZoomManager.scale_px(module.MARK_WIDTH)
        rects = sorted(c.args for c in ctx.rectangle.call_args_list)
        self.assertEqual(
            rects, [(0, 100.0, mark_width, 6.0), (0, 130.0, mark_width, 2)])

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
            _map_view_transform=lambda: (map_origin, 1.0),
            map=SimpleNamespace(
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

    def _wait_for_upper_settled(self, max_ms=8000):
        # GtkTextView validates wrapped layout lazily in idle chunks; until it
        # converges vadjustment.upper is an estimate that still changes.
        stable = 0
        last_up = None
        elapsed = 0
        while elapsed < max_ms:
            _pump(120)
            elapsed += 120
            up = self.vadj.get_upper()
            if last_up is not None and abs(up - last_up) < 0.5:
                stable += 1
                if stable >= 3:
                    self.vadj.set_value(self.vadj.get_value())
                    return
            else:
                stable = 0
            last_up = up
        self.fail('editor vadjustment.upper did not settle: %r -> %r' % (
            last_up, self.vadj.get_upper()))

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
        self._wait_for_upper_settled()
        target = {'line': 0}
        omv = self.omv
        omv.get_marks = lambda a, b: [(target['line'] + 1, 'error')]
        omv.get_mark_color = lambda kind: Gdk.RGBA(0, 1, 0, 1)
        native = omv._get_slider()
        if native is not None:
            self.assertFalse(native.get_visible())

        # Across dense scroll positions the box height never changes and
        # its top is a pure linear function of the scroll fraction.
        heights = []
        max_bottom_line_delta = 0
        for i in range(21):
            frac = i / 20.0
            self.vadj.set_value(
                (self.vadj.get_upper() - self.vadj.get_page_size()) * frac)
            _pump(40)
            box_top, box_h = omv._viewport_area()
            heights.append(box_h)
            self.assertAlmostEqual(
                box_top,
                (omv.get_height() - box_h) * omv._box_frac(), delta=0.05)
            vis = self.sv.get_visible_rect()
            top_line = self.sv.get_line_at_y(int(vis.y))[0].get_line()
            bot_line = self.sv.get_line_at_y(
                int(vis.y + vis.height - 2))[0].get_line()
            self.assertAlmostEqual(
                self._line_at_box_edge(box_top), top_line, delta=1)
            max_bottom_line_delta = max(
                max_bottom_line_delta,
                abs(self._line_at_box_edge(box_top + box_h) - bot_line))
        self.assertAlmostEqual(
            max(heights), min(heights), delta=1e-6, msg=str(heights))
        self.assertLessEqual(max_bottom_line_delta, 6, max_bottom_line_delta)

        for frac in (0.1, 0.35, 0.6, 0.85):
            self.vadj.set_value(
                (self.vadj.get_upper() - self.vadj.get_page_size()) * frac)
            _pump(150)
            vis = self.sv.get_visible_rect()
            top_line = self.sv.get_line_at_y(int(vis.y))[0].get_line()
            target['line'] = self.sv.get_line_at_y(
                int(vis.y + vis.height * 0.5))[0].get_line()
            box_top, box_h = omv._viewport_area()

            self.assertAlmostEqual(
                self._line_at_box_edge(box_top), top_line, delta=1)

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

    def _minimap_text_rows_and_pixels(self):
        '''Render omv with overlays hidden; text rows and raw pixel buffer.'''
        omv = self.omv
        overlays = (
            omv.viewport_box, omv.marks, omv.collaborator_marks, omv.handle)
        saved = [(w, w.get_visible()) for w in overlays]
        try:
            for w, _vis in saved:
                w.set_visible(False)
            _pump(80)
            raw, stride, ox, oy, om_w, om_h = self._render_rgb_rows()
        finally:
            for w, vis in saved:
                w.set_visible(vis)
            omv.queue_draw_marks()
            _pump(40)

        rows = []
        for yy in range(om_h):
            counts = {}
            for xx in range(1, max(2, om_w - 1)):
                off = (oy + yy) * stride + (ox + xx) * 4
                key = bytes(raw[off:off + 3])
                counts[key] = counts.get(key, 0) + 1
            bg = max(counts.items(), key=lambda kv: kv[1])[0]
            for xx in range(4, max(5, om_w - 4)):
                off = (oy + yy) * stride + (ox + xx) * 4
                if sum(abs(raw[off + c] - bg[c]) for c in range(3)) > 40:
                    rows.append(yy)
                    break
        return rows, (raw, stride, ox, oy, om_w, om_h)

    @staticmethod
    def _pixel_diff_count(buf_a, buf_b):
        raw_a, stride_a, ox_a, oy_a, om_w, om_h = buf_a
        raw_b, stride_b, ox_b, oy_b, _w, _h = buf_b
        diffs = 0
        for yy in range(om_h):
            for xx in range(4, max(5, om_w - 4)):
                oa = (oy_a + yy) * stride_a + (ox_a + xx) * 4
                ob = (oy_b + yy) * stride_b + (ox_b + xx) * 4
                if sum(abs(raw_a[oa + c] - raw_b[ob + c]) for c in range(3)) > 30:
                    diffs += 1
        return diffs

    def _assert_scaled_box_and_mark(self, line_index):
        omv = self.omv
        omv.get_marks = lambda a, b: [(line_index + 1, 'error')]
        omv.get_mark_color = lambda kind: Gdk.RGBA(0, 1, 0, 1)
        omv.queue_draw_marks()
        _pump(80)
        box_top, box_h = omv._viewport_area()
        vis = self.sv.get_visible_rect()
        top_line = self.sv.get_line_at_y(int(vis.y))[0].get_line()
        bot_line = self.sv.get_line_at_y(int(vis.y + vis.height - 2))[0].get_line()
        self.assertAlmostEqual(self._line_at_box_edge(box_top), top_line, delta=1)
        self.assertAlmostEqual(
            self._line_at_box_edge(box_top + box_h), bot_line, delta=2)

        _box_rows, green_rows = self._check_box_and_mark_pixels(omv)
        self.assertTrue(green_rows, 'mark not painted in scaled mode')
        _o, scale = omv._map_view_transform()
        mark_it = self.buffer.get_iter_at_line(line_index)[1]
        lyr_y, lyr_h = omv.map.get_line_yrange(mark_it)
        mark_top_expected = omv._map_layout_to_view_y(lyr_y)
        mark_h_expected = max(
            overview_map_viewgtk.MINIMUM_MARK_HEIGHT, lyr_h * scale)
        self.assertAlmostEqual(min(green_rows), mark_top_expected, delta=2.0)
        self.assertAlmostEqual(
            max(green_rows) - min(green_rows) + 1, mark_h_expected, delta=2.5)

    def test_fill_short_file_fills_height_pixels_and_box(self):
        self._build_view(
            ['line %03d text' % i for i in range(80)], font_size=1.0,
            bottom_margin=150)
        omv = self.omv
        it0 = self.buffer.get_iter_at_line(0)[1]
        it_last = self.buffer.get_iter_at_line(79)[1]
        k_min = omv.map.get_line_yrange(it0)[0]
        last_y, last_h = omv.map.get_line_yrange(it_last)
        k_max = last_y + max(1, last_h)
        content_h = k_max - k_min
        self.assertLess(content_h, self.VIEW_H * 0.6, content_h)

        self.vadj.set_value(
            (self.vadj.get_upper() - self.vadj.get_page_size()) * 0.3)
        _pump(80)
        prop_rows, _ = self._minimap_text_rows_and_pixels()
        self.assertTrue(prop_rows)
        self.assertFalse(
            [r for r in prop_rows if r >= int(self.VIEW_H * 0.7)],
            'proportional short file unexpectedly fills bottom third')

        omv.set_size_mode('fill')
        _pump(120)
        origin0, scale = omv._map_view_transform()
        self.assertAlmostEqual(scale, self.VIEW_H / content_h, delta=0.1)
        self.assertGreater(scale, 1.0)
        self.assertAlmostEqual(omv._map_layout_to_view_y(k_min), 0.0, delta=0.01)
        self.assertAlmostEqual(
            omv._map_layout_to_view_y(k_max), self.VIEW_H, delta=0.01)

        fill_rows, _ = self._minimap_text_rows_and_pixels()
        self.assertLessEqual(min(fill_rows), 8)
        self.assertGreaterEqual(max(fill_rows), self.VIEW_H - 12)
        self.assertTrue(
            [r for r in fill_rows if r >= int(self.VIEW_H * 0.7)],
            'fill mode did not stretch map text to bottom third')

        self.vadj.set_value(
            (self.vadj.get_upper() - self.vadj.get_page_size()) * 0.65)
        _pump(120)
        origin1, scale1 = omv._map_view_transform()
        self.assertAlmostEqual(origin1, origin0, places=6)
        self.assertAlmostEqual(scale1, scale, places=6)

        vis = self.sv.get_visible_rect()
        mid_line = self.sv.get_line_at_y(int(vis.y + vis.height * 0.5))[0].get_line()
        self._assert_scaled_box_and_mark(mid_line)

    def test_fit_long_file_shrinks_all_content_stationary_pixels(self):
        self._build_view(
            ['line %04d text content' % i for i in range(1500)],
            font_size=1.0, bottom_margin=150)
        omv = self.omv
        it0 = self.buffer.get_iter_at_line(0)[1]
        it_last = self.buffer.get_iter_at_line(1499)[1]
        k_min = omv.map.get_line_yrange(it0)[0]
        last_y, last_h = omv.map.get_line_yrange(it_last)
        k_max = last_y + max(1, last_h)
        content_h = k_max - k_min
        self.assertGreater(content_h, self.VIEW_H * 1.5, content_h)

        omv.set_size_mode('fit')
        _pump(120)
        origin0, scale = omv._map_view_transform()
        self.assertAlmostEqual(
            scale, self.VIEW_H / content_h, delta=scale * 0.05)
        self.assertLess(scale, 1.0)
        self.assertAlmostEqual(omv._map_layout_to_view_y(k_min), 0.0, delta=0.01)
        self.assertAlmostEqual(
            omv._map_layout_to_view_y(k_max), self.VIEW_H, delta=0.01)

        span = self.vadj.get_upper() - self.vadj.get_page_size()
        self.vadj.set_value(span * 0.2)
        _pump(100)
        rows_a, pix_a = self._minimap_text_rows_and_pixels()
        origin_a = omv._map_view_transform()[0]
        self.vadj.set_value(span * 0.8)
        _pump(100)
        rows_b, pix_b = self._minimap_text_rows_and_pixels()
        origin_b = omv._map_view_transform()[0]

        self.assertAlmostEqual(origin_a, origin_b, places=6)
        self.assertLessEqual(min(rows_a), 8)
        self.assertGreaterEqual(max(rows_a), self.VIEW_H - 12)
        self.assertLessEqual(min(rows_b), 8)
        self.assertGreaterEqual(max(rows_b), self.VIEW_H - 12)
        self.assertLessEqual(self._pixel_diff_count(pix_a, pix_b), 4)

        vis = self.sv.get_visible_rect()
        mid_line = self.sv.get_line_at_y(int(vis.y + vis.height * 0.5))[0].get_line()
        self._assert_scaled_box_and_mark(mid_line)

    def test_context_menu_popup_actions_and_cleanup(self):
        from setzer.popovers.context_menu.context_menu_viewgtk import (
            ContextMenuView)

        self._build_view(['line %04d' % i for i in range(40)])
        omv = self.omv
        it0 = self.buffer.get_iter_at_line(0)[1]
        it_last = self.buffer.get_iter_at_line(39)[1]
        content_h = omv.map.get_line_yrange(it_last)[0] - omv.map.get_line_yrange(it0)[0]
        self.assertLess(content_h, self.VIEW_H)
        popover = omv._context_popover
        self.assertIs(popover.get_parent(), omv)
        self.assertFalse(popover.get_has_arrow())
        self.assertEqual(popover.get_halign(), Gtk.Align.START)

        gesture = SimpleNamespace(set_state=Mock())
        omv._on_context_click_pressed(gesture, 1, 12, 40)
        gesture.set_state.assert_called_with(Gtk.EventSequenceState.CLAIMED)
        with patch.object(popover, 'popup') as do_popup:
            omv._on_context_click_released(gesture, 2, 12, 40)
            do_popup.assert_not_called()
            omv._on_context_click_released(gesture, 1, 12.6, 40.2)
            do_popup.assert_called_once_with()
        found, rect = popover.get_pointing_to()
        self.assertTrue(found)
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (12, 40, 1, 1))

        settings = FakeSettings(
            show_overview_map=True, overview_map_size='proportional')
        a = Actions.__new__(Actions)
        a.settings = settings
        a.actions = {}
        group = Gio.SimpleActionGroup()
        toggle = Gio.SimpleAction.new_stateful(
            'toggle-overview-map', None, GLib.Variant.new_boolean(True))
        toggle.connect('activate', a.toggle_overview_map)
        size_action = Gio.SimpleAction.new_stateful(
            'set-overview-map-size', GLib.VariantType('s'),
            GLib.Variant('s', 'proportional'))
        size_action.connect('activate', a.set_overview_map_size)
        group.add_action(toggle)
        group.add_action(size_action)
        a.actions['toggle-overview-map'] = toggle
        a.actions['set-overview-map-size'] = size_action
        settings.connect('settings_changed', a.on_overview_map_setting_changed)
        settings.connect(
            'settings_changed',
            lambda s, p: omv.set_size_mode(s.values['overview_map_size'])
            if p[1] == 'overview_map_size' else None)
        self.window.insert_action_group('win', group)
        self.addCleanup(self.window.insert_action_group, 'win', None)

        model = popover.get_menu_model()
        toggle_section = model.get_item_link(0, Gio.MENU_LINK_SECTION)
        toggle_action_name = toggle_section.get_item_attribute_value(
            0, 'action', None).get_string()
        self.assertEqual(toggle_action_name, 'win.toggle-overview-map')
        size_section = model.get_item_link(1, Gio.MENU_LINK_SECTION)
        submenu = size_section.get_item_link(0, Gio.MENU_LINK_SUBMENU)
        self.assertIsNotNone(submenu)
        fill_target = submenu.get_item_attribute_value(1, 'target', None)
        self.assertEqual(fill_target.get_string(), 'fill')

        # Fallback path from CONTRIBUTING.md: activate bound action with the
        # model's target value, then popdown (works even if popover never maps).
        group.lookup_action('set-overview-map-size').activate(fill_target)
        self.assertEqual(settings.values['overview_map_size'], 'fill')
        self.assertEqual(size_action.get_state().get_string(), 'fill')
        _pump(80)
        self.assertEqual(omv.get_size_mode(), 'fill')
        self.assertGreater(omv._map_view_transform()[1], 1.0)

        group.lookup_action('toggle-overview-map').activate(None)
        self.assertFalse(settings.values['show_overview_map'])
        self.assertFalse(toggle.get_state().get_boolean())
        popover.popdown()

        fake_settings = SimpleNamespace(
            get_value=lambda section, item: {} if item == 'keyboard_shortcuts' else None,
            defaults={'keyboard_shortcuts': {}},
            connect=Mock(return_value=1),
        )
        with patch(
                'setzer.popovers.context_menu.context_menu_viewgtk.'
                'ServiceLocator.get_settings', return_value=fake_settings):
            editor_cm = ContextMenuView(None)
        actions_in_editor_menu = []

        def collect_actions(menu_model):
            for i in range(menu_model.get_n_items()):
                av = menu_model.get_item_attribute_value(i, 'action', None)
                if av is not None:
                    actions_in_editor_menu.append(av.get_string())
                for link in (Gio.MENU_LINK_SECTION, Gio.MENU_LINK_SUBMENU):
                    sub = menu_model.get_item_link(i, link)
                    if sub is not None:
                        collect_actions(sub)

        collect_actions(editor_cm.model)
        self.assertIn('win.toggle-overview-map', actions_in_editor_menu)
        self.assertIn('win.set-overview-map-size', actions_in_editor_menu)

        omv.shutdown()
        self.assertIsNone(popover.get_parent())
        self.assertFalse(popover.get_visible())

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
        self._wait_for_upper_settled()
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
        box0, box_h0 = area
        omv._on_scroll_drag_begin(gesture, sx, sy)
        v0 = self.vadj.get_value()
        prev_off, prev_v = 0.0, v0
        try:
            for off in (6.0, 15.0, 25.0, 15.0, 6.0, 0.0):
                omv._on_scroll_drag_update(None, 0, off)
                _pump(50)
                self.assertAlmostEqual(
                    omv._viewport_area()[0], box0 + off, delta=0.2)
                self.assertAlmostEqual(
                    omv._viewport_area()[1], box_h0, delta=1e-6)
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

            # Fine monotonic sweep: every 2px of pointer movement moves the
            # box by 2px (no backward steps, jumps or rubber-banding).
            prev_top = omv._viewport_area()[0]
            for step in range(1, 41):
                off = step * 2.0
                omv._on_scroll_drag_update(None, 0, off)
                _pump(15)
                top, box_h = omv._viewport_area()
                self.assertAlmostEqual(top, box0 + off, delta=0.2)
                self.assertAlmostEqual(box_h, box_h0, delta=1e-6)
                self.assertGreater(top, prev_top)
                prev_top = top
            omv._on_scroll_drag_update(None, 0, 0.0)
            _pump(40)
            self.assertAlmostEqual(omv._viewport_area()[0], box0, delta=0.2)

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

    def _check_default_font_wrap_slider(self, ed_width):
        lines = []
        for i in range(1500):
            m = i % 10
            if m == 0:
                lines.append(
                    '\\section{Section %d: Introduction to methods}' % i)
            elif m in (1, 2, 3):
                lines.append(
                    'This is a normal source line of LaTeX text ~75ch %d.' % i)
            elif m in (4, 5, 6):
                lines.append(
                    'Long paragraph %d: ' % i
                    + 'some words here and there ' * (12 + (i % 7) * 6))
            elif m == 7:
                lines.append(
                    '\\begin{equation} E = mc^2 + \\sum x_i \\end{equation}')
            else:
                lines.append('')

        self._build_view(
            lines, wrap=True, font_size=1.0, ed_width=ed_width,
            line_spacing=0, bottom_margin=150)
        omv = self.omv
        gesture = SimpleNamespace(set_state=Mock())

        # Phase A: layout may still be estimating upper; active drag and the
        # instant of release must stay frozen and pointer-exact regardless.
        self.vadj.set_value(0.0)
        _pump(20)
        box0, box_h0 = omv._viewport_area()
        omv._on_scroll_drag_begin(
            gesture, omv.get_width() * 0.5, box0 + box_h0 * 0.5)
        last_top = box0
        try:
            for step in range(1, 31):
                off = step * 4.0
                omv._on_scroll_drag_update(None, 0, off)
                _pump(20)
                top, box_h = omv._viewport_area()
                self.assertAlmostEqual(top, box0 + off, delta=0.2)
                self.assertAlmostEqual(box_h, box_h0, delta=1e-6)
                last_top = top
        finally:
            omv._on_scroll_drag_end(gesture)
        self.assertAlmostEqual(
            omv._viewport_area()[0], last_top, delta=1e-6)
        self.assertAlmostEqual(
            omv._viewport_area()[1], box_h0, delta=1e-6)
        # Let deferred post-release refresh run before Phase B.
        _pump(200)

        # Phase B: settled layout -> pure linear, constant-height slider over
        # the whole scroll range.
        self._wait_for_upper_settled()
        span = self.vadj.get_upper() - self.vadj.get_page_size()
        self.vadj.set_value(0.0)
        _pump(40)
        heights, tops = [], []
        for i in range(41):
            self.vadj.set_value(span * (i / 40.0))
            _pump(25)
            top, box_h = omv._viewport_area()
            heights.append(box_h)
            tops.append(top)
            self.assertAlmostEqual(
                top, (omv.get_height() - box_h) * omv._box_frac(),
                delta=0.05)
        self.assertAlmostEqual(max(heights), min(heights), delta=1e-6)
        self.assertEqual(tops, sorted(tops))
        self.assertLess(tops[0], 0.5)
        self.assertAlmostEqual(
            tops[-1], omv.get_height() - heights[-1], delta=0.5)

        # Long continuous drag sweep from mid-document (no clamping).
        self.vadj.set_value(span * 0.5)
        _pump(40)
        box0, box_h0 = omv._viewport_area()
        omv._on_scroll_drag_begin(
            gesture, omv.get_width() * 0.5, box0 + box_h0 * 0.5)
        try:
            prev_top = box0
            for step in range(1, 61):
                off = step * 3.0
                omv._on_scroll_drag_update(None, 0, off)
                _pump(15)
                top, box_h = omv._viewport_area()
                self.assertAlmostEqual(top, box0 + off, delta=0.2)
                self.assertAlmostEqual(box_h, box_h0, delta=1e-6)
                self.assertGreater(top, prev_top)
                prev_top = top
            omv._on_scroll_drag_update(None, 0, -120.0)
            _pump(40)
            self.assertAlmostEqual(
                omv._viewport_area()[0], box0 - 120.0, delta=0.2)
        finally:
            omv._on_scroll_drag_end(gesture)

    def test_default_font_wrap_slider_stable_narrow_editor(self):
        self._check_default_font_wrap_slider(520)

    def test_default_font_wrap_slider_stable_wide_editor(self):
        self._check_default_font_wrap_slider(1250)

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

    def test_real_right_click_via_xtest_pops_minimap_menu(self):
        import ctypes
        import ctypes.util
        import os
        import warnings
        from tests.python import popover_menu_support as menus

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

        self._build_view(['line %04d' % i for i in range(40)])
        omv = self.omv
        popover = omv._context_popover

        settings = FakeSettings(
            show_overview_map=True, overview_map_size='proportional')
        a = Actions.__new__(Actions)
        a.settings = settings
        a.actions = {}
        group = Gio.SimpleActionGroup()
        toggle = Gio.SimpleAction.new_stateful(
            'toggle-overview-map', None, GLib.Variant.new_boolean(True))
        toggle.connect('activate', a.toggle_overview_map)
        size_action = Gio.SimpleAction.new_stateful(
            'set-overview-map-size', GLib.VariantType('s'),
            GLib.Variant('s', 'proportional'))
        size_action.connect('activate', a.set_overview_map_size)
        group.add_action(toggle)
        group.add_action(size_action)
        a.actions['toggle-overview-map'] = toggle
        a.actions['set-overview-map-size'] = size_action
        settings.connect('settings_changed', a.on_overview_map_setting_changed)
        settings.connect(
            'settings_changed',
            lambda s, p: omv.set_size_mode(s.values['overview_map_size'])
            if p[1] == 'overview_map_size' else None)
        self.window.insert_action_group('win', group)
        self.addCleanup(self.window.insert_action_group, 'win', None)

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

        def move_to(x, y, wait=40):
            bounds = omv.compute_bounds(self.window)[1]
            rx = ox.value + int(round(bounds.get_x() + x))
            ry = oy.value + int(round(bounds.get_y() + y))
            libXtst.XTestFakeMotionEvent(dpy, -1, rx, ry, 0)
            libX11.XFlush(dpy)
            _pump(wait)

        def btn3(pressed):
            libXtst.XTestFakeButtonEvent(dpy, 3, pressed, 0)
            libX11.XFlush(dpy)

        def right_click_at(x, y):
            if popover.get_visible():
                popover.popdown()
                _pump(40)
            move_to(x, y)
            btn3(True)
            _pump(40)
            btn3(False)
            _pump(80)

        def button_text(button):
            for w in menus.walk_widgets(button):
                if isinstance(w, Gtk.Label):
                    return w.get_text()
            return ''

        def activate_label(label):
            items = [it for it in menus.menu_items(popover)
                     if it['label'] is not None
                     and it['label'].get_string() == label]
            self.assertEqual(len(items), 1, 'menu item not in model: ' + label)
            item = items[0]
            buttons = [b for b in menus.menu_buttons(popover)
                       if button_text(b) == label]
            if buttons:
                buttons[0].emit('clicked')
            else:
                self.assertTrue(popover.activate_action(
                    item['action'].get_string(), item['target']))
            self.assertTrue(menus.pump_until(
                lambda: not popover.get_visible(), limit=250))

        cx, cy = omv.get_width() * 0.6, self.VIEW_H * 0.5
        right_click_at(cx, cy)
        menus.wait_popover_shown(self, popover)
        self.assertIs(popover.get_parent(), omv)
        visible_popovers = [
            w for w in menus.walk_widgets(self.window)
            if isinstance(w, Gtk.Popover) and w.get_visible()]
        self.assertEqual(visible_popovers, [popover])
        self.assertEqual(
            [it['label'].get_string() for it in menus.menu_items(popover)],
            ['Show Overview Map', 'Proportional', 'Fill', 'Fit'])

        activate_label('Fill')
        self.assertEqual(settings.values['overview_map_size'], 'fill')
        self.assertEqual(size_action.get_state().get_string(), 'fill')
        self.assertTrue(_pump_until(
            lambda: omv.get_size_mode() == 'fill', max_ms=1000))
        self.assertGreater(omv._map_view_transform()[1], 1.0)

        # Switch to fit, then back to proportional via real right-click path.
        right_click_at(cx, cy)
        menus.wait_popover_shown(self, popover)
        activate_label('Fit')
        self.assertEqual(omv.get_size_mode(), 'fit')
        self.assertEqual(size_action.get_state().get_string(), 'fit')

        right_click_at(cx, cy)
        menus.wait_popover_shown(self, popover)
        activate_label('Show Overview Map')
        self.assertFalse(settings.values['show_overview_map'])
        self.assertFalse(toggle.get_state().get_boolean())
        self.assertIsNotNone(popover.get_parent())


if __name__ == '__main__':
    unittest.main()
