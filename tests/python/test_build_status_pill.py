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

'''The errors and warnings of the last build as a colored pill in the status bar.'''

import builtins
import types
import unittest

from pathlib import Path

if not hasattr(builtins, '_'):
    builtins._ = lambda s: s

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = bool(Gtk.init_check()) and Gdk.Display.get_default() is not None
if gtk_ready:
    Adw.init()
    from setzer.document.statusbar.statusbar import StatusBar
    from setzer.document.statusbar.statusbar_viewgtk import StatusBarView

CSS = Path(__file__).resolve().parents[2] / 'data/resources/style_gtk.css'


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class BuildStatusPillTest(unittest.TestCase):

    def setUp(self):
        self.view = StatusBarView()
        self.view.line_col_label.set_text('Ln 1, Col 1')

    def _build(self, errors, warnings):
        build_system = types.SimpleNamespace(
            document_has_been_built=True,
            build_log_data={'error_count': errors, 'warning_count': warnings})
        bar = types.SimpleNamespace(
            view=self.view,
            _build_log=types.SimpleNamespace(
                document=types.SimpleNamespace(build_system=build_system)))
        StatusBar.update_build_status_field(bar)

    def _assert_pill(self, has_errors, icon_name):
        button = self.view.build_status_button
        self.assertTrue(button.get_visible())
        self.assertTrue(button.has_css_class('build-status-pill'))
        self.assertEqual(button.has_css_class('error'), has_errors)
        self.assertEqual(self.view.build_status_icon.get_icon_name(), icon_name)
        self.assertTrue(self.view.build_status_label.get_text())

    def test_yellow_for_warnings_and_red_for_errors(self):
        self._build(0, 3)
        self._assert_pill(False, 'dialog-warning-symbolic')
        self._build(2, 3)
        self._assert_pill(True, 'dialog-error-symbolic')
        # Back to yellow when the errors are fixed.
        self._build(0, 1)
        self._assert_pill(False, 'dialog-warning-symbolic')

    def test_hidden_after_a_clean_build(self):
        self._build(2, 0)
        self._build(0, 0)
        self.assertFalse(self.view.build_status_button.get_visible())

    def test_status_bar_keeps_its_height(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(str(CSS))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(
            Gtk.StyleContext.remove_provider_for_display, display, provider)
        window = Gtk.Window(child=self.view)
        self.addCleanup(window.destroy)
        height = self.view.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self._build(2, 3)
        self.assertEqual(
            self.view.measure(Gtk.Orientation.VERTICAL, -1)[1], height)


if __name__ == '__main__':
    unittest.main()
