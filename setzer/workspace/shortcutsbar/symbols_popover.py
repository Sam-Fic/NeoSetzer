#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.workspace.sidebar.symbols_page.symbols_page import SymbolsPage


class SymbolsPopover(object):
    '''The symbols, opened from the toolbar above the editor.

    It stays open while symbols are clicked, so several can be inserted in a
    row. Return in the search entry inserts the best match and closes it.
    '''

    WIDTH = 360
    HEIGHT = 520

    # A click on the toolbar button first closes the popover (autohide) and
    # then arrives as a click on the button, which would open it again.
    REOPEN_DELAY = 0.3

    def __init__(self, workspace, shortcutsbar):
        self.workspace = workspace
        self.shortcutsbar = shortcutsbar
        self.page = None
        self.popover = None
        self.closed_at = None

    def toggle(self):
        if self.popover is not None and self.popover.get_visible():
            self.popover.popdown()
            return
        if (self.closed_at is not None
                and time.monotonic() - self.closed_at < self.REOPEN_DELAY):
            return
        self.build()
        if not self.popover.get_parent().get_mapped():
            return
        self.point_to_button()
        self.page.reset_search()
        self.page.set_recent_on_hold(True)
        self.popover.popup()
        self.page.view.search_entry.grab_focus()

    def point_to_button(self):
        '''Point at the button, or at what stands in for it.

        Without room for the button that is the More button, and with the
        toolbar hidden it is the anchor in the corner.
        '''
        anchor = self.popover.get_parent()
        for button in (self.shortcutsbar.symbols_button,
                       self.shortcutsbar.button_more):
            if button.get_mapped():
                found, bounds = button.compute_bounds(anchor)
                if found:
                    rect = Gdk.Rectangle()
                    rect.x, rect.y = int(bounds.get_x()), int(bounds.get_y())
                    rect.width = int(bounds.get_width())
                    rect.height = int(bounds.get_height())
                    self.popover.set_pointing_to(rect)
                    return
        self.popover.set_pointing_to(None)

    def build(self):
        # Several hundred buttons: only made when they are first needed, and
        # then in steps, so that the popover shows up right away.
        if self.popover is not None:
            return
        self.page = SymbolsPage(self.workspace, build_in_steps=True)
        width = UIZoomManager.scale_px(self.WIDTH)
        height = UIZoomManager.scale_px(self.HEIGHT)
        self.page.view.set_size_request(width, height)
        # The clamp keeps the height the same however many symbols are found.
        clamp = Adw.Clamp(orientation=Gtk.Orientation.VERTICAL,
                          maximum_size=height, tightening_threshold=height)
        clamp.set_child(self.page.view)
        self.popover = Gtk.Popover()
        self.popover.set_child(clamp)
        # Not a child of the button: the toolbar cannot take the focus, and
        # that goes for everything in it, so the search entry could not either.
        self.popover.set_parent(
            ServiceLocator.get_main_window().shortcutsbar_anchor)
        self.popover.connect('closed', self.on_closed)
        self.page.view.search_entry.connect('activate', self.on_search_activate)
        self.page.view.search_entry.connect('stop-search', self.on_stop_search)

    def on_search_activate(self, entry):
        if self.page.insert_best_match():
            self.popover.popdown()

    def on_stop_search(self, entry):
        self.popover.popdown()

    def on_closed(self, popover):
        self.closed_at = time.monotonic()
        self.page.set_recent_on_hold(False)
        document = self.workspace.get_active_document()
        if document is not None and document.source_view.get_mapped():
            document.source_view.grab_focus()
