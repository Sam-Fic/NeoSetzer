#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Buttons of the build log: what is where, and the menu with the rest.'''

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
from gi.repository import Adw, Gdk, Gtk

# Gtk.init_check() can be true without a display, for example in CI.
HAS_DISPLAY = Gtk.init_check() and Gdk.Display.get_default() is not None


@unittest.skipUnless(HAS_DISPLAY, 'needs a display')
class BuildLogHeaderTest(unittest.TestCase):

    def setUp(self):
        Adw.init()
        from setzer.workspace.build_log.build_log_panel_viewgtk import (
            BuildLogPanelView)
        self.view = BuildLogPanelView(None)

    def test_only_one_arrow_down(self):
        icons = []

        def walk(widget):
            if isinstance(widget, Gtk.Button) and widget.get_icon_name():
                icons.append(widget.get_icon_name())
                return
            child = widget.get_first_child()
            while child is not None:
                walk(child)
                child = child.get_next_sibling()

        walk(self.view.headerbar)
        self.assertEqual(icons.count('pan-down-symbolic'), 1)
        self.assertIn('view-more-symbolic', icons)
        self.assertNotIn('document-save-symbolic', icons)

    def test_menu_items_reach_the_controller(self):
        from setzer.workspace.build_log.build_log_controller import (
            BuildLogPanelController)
        calls = []
        # The handlers only need to accept what an action passes on.
        fake = SimpleNamespace(
            build_log=SimpleNamespace(has_items=lambda: False),
            view=SimpleNamespace(toast_overlay=SimpleNamespace(
                add_toast=lambda toast: calls.append(toast.get_title()))))
        self.view.copy_all_action.connect(
            'activate', lambda *args:
                BuildLogPanelController.on_copy_all_clicked(fake, *args))
        self.view.save_log_action.connect(
            'activate', lambda *args:
                BuildLogPanelController.on_save_log_clicked(fake, *args))
        self.view.more_button.activate_action('build-log.copy-all', None)
        self.view.more_button.activate_action('build-log.save', None)
        self.assertEqual(calls, ['The log is empty, nothing to copy',
                                 'The log is empty, nothing to save'])


if __name__ == '__main__':
    unittest.main()
