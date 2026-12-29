#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
"""A selected word is highlighted everywhere in the file."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import Gdk, GLib, GtkSource

import setzer.document.same_word_highlight.same_word_highlight as same_word

TEXT = 'orbit data, orbital orbit\nOrbit my_orbit \\ref{orbit}'


def blue(name):
    # Older PyGObject versions ignore the arguments of Gdk.RGBA().
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = 0, 0, 1, 1
    return color


class FakeSettings:

    def __init__(self):
        self.enabled = True
        self.callbacks = []

    def get_value(self, section, item):
        return self.enabled

    def connect(self, change_code, callback):
        self.callbacks.append(callback)

    def disconnect(self, change_code, callback):
        self.callbacks.remove(callback)


class SameWordHighlightTest(unittest.TestCase):

    def setUp(self):
        patcher = patch.object(
            same_word.ColorManager, 'get_ui_color_copy', blue)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.buffer = GtkSource.Buffer()
        self.buffer.set_text(TEXT)
        self.settings = FakeSettings()
        self.document = SimpleNamespace(
            source_buffer=self.buffer, settings=self.settings,
            search=SimpleNamespace(search_bar_mode=None))
        self.highlight = same_word.SameWordHighlight(self.document)

    def wait(self, milliseconds=same_word.DELAY_MS + 80):
        loop = GLib.MainLoop()
        GLib.timeout_add(milliseconds, loop.quit)
        loop.run()

    def select(self, start, end):
        self.buffer.select_range(self.buffer.get_iter_at_offset(start),
                                 self.buffer.get_iter_at_offset(end))
        self.wait()

    def test_whole_words_with_the_same_case_are_found(self):
        self.select(0, 5)
        self.assertEqual(self.highlight.word, 'orbit')
        self.assertTrue(self.highlight.search_context.get_highlight())
        # Not "orbital", "Orbit" or "my_orbit".
        self.assertEqual(
            self.highlight.search_context.get_occurrences_count(), 3)

    def assert_color(self):
        properties = self.highlight._tag.props
        self.assertTrue(properties.background_set)
        self.assertAlmostEqual(properties.background_rgba.blue, 1)
        self.assertAlmostEqual(
            properties.background_rgba.alpha, same_word.HIGHLIGHT_ALPHA, 2)
        self.assertFalse(properties.foreground_set)

    def test_color_also_after_a_change_of_the_scheme(self):
        self.select(0, 5)
        self.assert_color()
        manager = GtkSource.StyleSchemeManager.get_default()
        for scheme in ('classic', 'oblivion'):
            self.buffer.set_style_scheme(manager.get_scheme(scheme))
            self.assert_color()

    def test_other_selections_are_ignored(self):
        for start, end in ((0, 3), (12, 17), (0, 10), (10, 12)):
            self.select(start, end)
            self.assertIsNone(self.highlight.word)

    def test_it_ends_with_the_selection(self):
        self.select(0, 5)
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.assertIsNone(self.highlight.word)
        self.assertFalse(self.highlight.search_context.get_highlight())

    def test_it_ends_when_the_word_is_deleted(self):
        self.select(0, 5)
        self.buffer.delete_selection(True, True)
        self.assertIsNone(self.highlight.word)

    def test_not_while_the_search_bar_is_open(self):
        self.document.search.search_bar_mode = 'search'
        self.select(0, 5)
        self.assertIsNone(self.highlight.word)

    def test_setting(self):
        self.select(0, 5)
        for enabled, word in ((False, None), (True, 'orbit')):
            self.settings.callbacks[0](
                self.settings, ('preferences', 'highlight_same_word', enabled))
            self.wait()
            self.assertEqual(self.highlight.word, word)

    def test_shutdown(self):
        self.select(0, 5)
        self.highlight.shutdown()
        self.assertEqual(self.settings.callbacks, [])
        self.select(20, 25)
        self.assertIsNone(self.highlight.word)


if __name__ == '__main__':
    unittest.main()
