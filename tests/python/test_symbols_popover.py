#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''The symbols popover above the editor: opening, searching, inserting.'''

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_symbols_page_insert as page_tests
from test_symbols_page_insert import gtk_ready, _pump

if gtk_ready:
    from gi.repository import Gtk, GtkSource
    from setzer.app.service_locator import ServiceLocator
    from setzer.workspace.shortcutsbar import symbols_popover


@unittest.skipUnless(gtk_ready, 'needs a GTK display')
class SymbolsPopoverTest(unittest.TestCase):

    def setUp(self):
        self.settings = page_tests._FakeSettings([])
        self.window = Gtk.Window()
        self.window.set_default_size(900, 700)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.set_child(box)
        # Like the real toolbar, which never takes the focus.
        toolbar = Gtk.Box(can_focus=False)
        self.bar = SimpleNamespace(symbols_button=Gtk.Button(label='symbols'),
                                   button_more=Gtk.MenuButton())
        toolbar.append(self.bar.symbols_button)
        toolbar.append(self.bar.button_more)
        self.anchor = Gtk.Box()
        self.source_view = GtkSource.View(vexpand=True)
        for widget in (toolbar, self.anchor, self.source_view):
            box.append(widget)
        main_window = SimpleNamespace(shortcutsbar_anchor=self.anchor)
        for name, value in (('get_settings', self.settings),
                            ('get_resources_path', page_tests.RESOURCES_PATH),
                            ('get_main_window', main_window)):
            patch = mock.patch.object(ServiceLocator, name,
                                      staticmethod(lambda value=value: value))
            patch.start()
            self.addCleanup(patch.stop)
        self.document = page_tests._FakeDocument(self.source_view, [])
        self.workspace = page_tests._FakeWorkspace(self.document)
        self.symbols = symbols_popover.SymbolsPopover(self.workspace, self.bar)
        self.window.present()
        _pump(self.source_view.get_mapped)

    def tearDown(self):
        if self.symbols.popover is not None:
            self.symbols.popover.unparent()
        self.window.destroy()
        _pump()

    def open(self):
        self.symbols.closed_at = None
        self.symbols.toggle()
        return self.symbols.popover

    def test_is_built_when_first_opened_and_then_kept(self):
        self.assertIsNone(self.symbols.page)
        popover = self.open()
        self.assertTrue(popover.get_visible())
        self.symbols.toggle()
        self.assertFalse(popover.get_visible())
        self.assertIs(self.open(), popover)

    def test_stays_closed_when_the_button_click_closed_it(self):
        popover = self.open()
        popover.popdown()
        _pump(lambda: self.symbols.closed_at is not None)
        self.symbols.toggle()
        self.assertFalse(popover.get_visible())

    def points_to(self, widget):
        given, rect = self.symbols.popover.get_pointing_to()
        found, bounds = widget.compute_bounds(self.anchor)
        return given and found and (rect.x, rect.width) == (
            int(bounds.get_x()), int(bounds.get_width()))

    def test_points_elsewhere_when_the_button_does_not_fit(self):
        _pump(lambda: self.bar.button_more.get_width() > 0)
        self.open()
        self.assertTrue(self.points_to(self.bar.symbols_button))
        self.symbols.toggle()
        self.bar.symbols_button.set_visible(False)
        self.open()
        self.assertTrue(self.points_to(self.bar.button_more))
        self.symbols.toggle()
        self.bar.button_more.set_visible(False)
        self.open()
        self.assertFalse(self.symbols.popover.get_pointing_to()[0])

    def test_typing_goes_to_the_search_entry_while_open(self):
        self.source_view.grab_focus()
        self.open()
        _pump()
        self.assertTrue(self.symbols.page._focus_is_in_search())
        self.symbols.toggle()
        self.assertIs(self.window.get_focus(), self.source_view)

    def test_height_does_not_follow_the_number_of_symbols(self):
        popover = self.open()
        height = popover.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self.symbols.page.view.search_entry.set_text('gamma')
        self.symbols.page.filter_sections()
        self.assertEqual(popover.measure(Gtk.Orientation.VERTICAL, -1)[1], height)

    def test_the_other_symbols_follow_after_opening(self):
        self.open()
        page = self.symbols.page
        first, *others = page.view.symbols_views
        self.assertEqual(first.unbuilt, [])
        self.assertTrue(all(view.unbuilt for view in others))
        _pump(lambda: page._build_idle_id is None)
        for view in page.view.symbols_views:
            self.assertEqual(view.unbuilt, [])
            self.assertEqual(len(view.visible_symbols), len(view.symbols))
            self.assertIsNotNone(view.get_child_at_index(len(view.symbols) - 1))
            self.assertIsNone(view.get_child_at_index(len(view.symbols)))

    def test_search_does_not_miss_symbols_that_were_not_there_yet(self):
        self.open()
        page = self.symbols.page
        page.view.search_entry.set_text('leftarrow')
        page.filter_sections()
        self.assertTrue(page.view.symbols_views[1].visible_symbols)
        self.assertFalse(any(view.unbuilt for view in page.view.symbols_views))
        page.reset_search()
        self.assertEqual(len(page.view.symbols_views[1].visible_symbols),
                         len(page.view.symbols_views[1].symbols))

    def test_recent_symbols_change_when_it_closes(self):
        self.open()
        page = self.symbols.page
        child = page.view.symbols_views[0].get_first_child()
        child.get_child().emit('clicked')
        _pump()
        self.assertEqual(page.recent_details, [])
        self.symbols.toggle()
        _pump(lambda: page.recent_details)
        self.assertEqual([symbol[1] for symbol in page.recent_details],
                         [page_tests.GREEK_ALPHA])

    def test_clicking_a_symbol_keeps_it_open(self):
        popover = self.open()
        child = self.symbols.page.view.symbols_views[0].get_first_child()
        child.get_child().emit('clicked')
        _pump()
        self.assertEqual(self.workspace.actions.inserted, [page_tests.GREEK_ALPHA])
        self.assertTrue(popover.get_visible())

    def test_return_inserts_the_best_match_and_closes(self):
        popover = self.open()
        self.symbols.page.view.search_entry.set_text('gamma')
        self.symbols.page.view.search_entry.emit('activate')
        self.assertEqual(self.workspace.actions.inserted, ['\\gamma'])
        self.assertFalse(popover.get_visible())

    def test_return_without_a_match_keeps_it_open(self):
        popover = self.open()
        for text in ('', 'nosuchsymbol'):
            self.symbols.page.view.search_entry.set_text(text)
            self.symbols.page.view.search_entry.emit('activate')
        self.assertEqual(self.workspace.actions.inserted, [])
        self.assertTrue(popover.get_visible())

    def test_escape_closes_and_the_next_search_starts_empty(self):
        popover = self.open()
        entry = self.symbols.page.view.search_entry
        entry.set_text('leq')
        entry.emit('stop-search')
        self.assertFalse(popover.get_visible())
        self.open()
        self.assertEqual(entry.get_text(), '')

    def test_best_match(self):
        self.open()
        match = self.symbols.page.get_best_match
        for text, command in (('gamma', '\\gamma'), ('Gamma', '\\Gamma'),
                              ('\\leq', '\\leq'), ('ALPHA', '\\alpha')):
            self.assertEqual(match(text)[1], command)
        self.assertIsNone(match(' '))

    def test_search_ignores_capitals(self):
        self.open()
        self.symbols.page.view.search_entry.set_text('GAMMA')
        self.symbols.page.filter_sections()
        found = [symbol[1] for symbol in
                 self.symbols.page.view.symbols_views[0].visible_symbols]
        self.assertIn('\\gamma', found)
        self.assertIn('\\Gamma', found)


if __name__ == '__main__':
    unittest.main()
