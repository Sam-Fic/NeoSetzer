#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''Jumping to a line of a file that was only just opened.

Its view has no size yet. Scrolling has to wait for that, otherwise the line
ends up outside the view.
'''

import builtins
import os
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

if not hasattr(builtins, '_'):
    builtins._ = lambda text: text
if not hasattr(builtins, 'ngettext'):
    builtins.ngettext = lambda one, many, count: one if count == 1 else many

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GtkSource', '5')
from gi.repository import GLib, Gtk

from setzer.document.document import Document


class RevealInNewFileTest(unittest.TestCase):

    def setUp(self):
        self.height = 0
        self.adjustment = Gtk.Adjustment(upper=1000)
        self.scrolls = []
        document = self.document = Document.__new__(Document)
        document.source_buffer = Gtk.TextBuffer()
        document.source_buffer.set_text('\n'.join(['text'] * 60))
        document.view = SimpleNamespace(scrolled_window=SimpleNamespace(
            get_allocated_height=lambda: self.height,
            get_vadjustment=lambda: self.adjustment))
        document._view_size_handler = None
        document._view_size_idle_id = None
        document.scroll_cursor_to_center = lambda: self.scrolls.append(self.line())
        document.scroll_range_to_center = (
            lambda start, end: self.scrolls.append((start.get_line(), end.get_line())))

    def line(self):
        buffer = self.document.source_buffer
        return buffer.get_iter_at_mark(buffer.get_insert()).get_line()

    def view_gets_its_size(self):
        self.height = 500
        self.adjustment.set_page_size(500)

    def run_idle(self):
        while GLib.MainContext.default().iteration(False):
            pass

    def test_scrolls_at_once_in_a_view_with_a_size(self):
        self.view_gets_its_size()
        self.document.reveal_line(40, mode='center')
        self.assertEqual(self.scrolls, [40])

    def test_waits_until_the_view_has_a_size(self):
        self.document.reveal_line(40, mode='center')
        self.adjustment.set_upper(2000)
        self.run_idle()
        self.assertEqual(self.scrolls, [])
        self.view_gets_its_size()
        self.run_idle()
        self.assertEqual(self.scrolls, [40])
        self.adjustment.set_page_size(400)
        self.run_idle()
        self.assertEqual(self.scrolls, [40], 'Scrolled again after a resize')

    def test_only_the_last_jump_counts(self):
        self.document.reveal_line(40, mode='center')
        self.document.reveal_line(50, mode='center')
        self.view_gets_its_size()
        self.run_idle()
        self.assertEqual(self.scrolls, [50])

    def test_range_waits_too(self):
        buffer = self.document.source_buffer
        buffer.place_cursor(buffer.get_iter_at_line(20)[1])
        self.document.reveal_cursor(
            end_offset=buffer.get_iter_at_line(25)[1].get_offset())
        self.assertEqual(self.scrolls, [])
        self.view_gets_its_size()
        self.run_idle()
        self.assertEqual(self.scrolls, [(20, 25)])

    def test_nothing_happens_after_the_file_was_closed(self):
        for size_first in (False, True):
            self.height = 0
            self.adjustment.set_page_size(0)
            self.document.reveal_line(40, mode='center')
            if size_first:
                self.view_gets_its_size()
            self.document._cancel_waiting_for_size()
            self.view_gets_its_size()
            self.run_idle()
            self.assertEqual(self.scrolls, [])


if __name__ == '__main__':
    unittest.main()
