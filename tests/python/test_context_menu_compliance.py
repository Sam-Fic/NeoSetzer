#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''全应用右键菜单规范回归：组件、定位、动作时序与上下文清理。'''

import builtins
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
builtins._ = lambda text: text

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk


gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.dialogs.bibliography_manager.bibliography_manager import (
        BibliographyManagerDialog)
    from setzer.dialogs.build_log.build_log_dialog_viewgtk import BuildLogList
    from setzer.document.bibtex.text_utils import protect_cases as protect_cases_fn
    from setzer.document.preview.context_menu.context_menu import (
        ContextMenu as PreviewContextMenu)
    from setzer.popovers.document_switcher.document_switcher import DocumentSwitcher
    from setzer.workspace.context_menu.context_menu import (
        ContextMenu as EditorContextMenu)
    from setzer.workspace.sidebar.document_structure_page.structure_viewgtk import (
        StructureSectionView)


def _source(relative_path):
    return (REPO / relative_path).read_text(encoding='utf-8')


def _pump_until(predicate, limit=1000):
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        time.sleep(0.005)
        if predicate():
            return True
    return False


def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _menu_buttons(popover):
    return [widget for widget in _walk_widgets(popover)
            if type(widget).__name__ == 'GtkModelButton']


class ContextMenuSourceComplianceTest(unittest.TestCase):

    def test_build_log_uses_native_menu_model_and_standard_geometry(self):
        source = _source('setzer/dialogs/build_log/build_log_dialog_viewgtk.py')
        self.assertIn('self._row_menu = Gtk.PopoverMenu()', source)
        self.assertIn('Gio.Menu()', source)
        self.assertIn('self._row_menu.set_size_request(288, -1)', source)
        self.assertIn('self._row_menu.set_offset(144, 0)', source)
        self.assertNotIn('self._row_menu = Gtk.Popover()', source)
        self.assertNotIn('_menu_copy_button', source)

    def test_bibliography_fields_use_native_menu_model(self):
        source = _source(
            'setzer/dialogs/bibliography_manager/bibliography_manager.py')
        self.assertIn('popover = Gtk.PopoverMenu()', source)
        self.assertIn("popover.insert_action_group('field-context', actions)", source)
        self.assertIn('popover.set_size_request(288, -1)', source)
        self.assertIn('popover.set_offset(144, 0)', source)
        self.assertIn('GLib.idle_add', source)
        self.assertIn('self._clear_field_target', source)

    def test_symbol_menu_has_no_arrow_and_uses_cursor_rect(self):
        source = _source(
            'setzer/workspace/sidebar/symbols_page/symbol_preview.py')
        self.assertIn('popover.set_has_arrow(False)', source)
        self.assertIn('popover.set_size_request(288, -1)', source)
        self.assertIn('popover.set_offset(144, 0)', source)
        self.assertIn('popover.set_pointing_to(rect)', source)
        self.assertIn('GLib.idle_add(popover.popup)', source)

    def test_structure_menu_defers_cleanup_and_separates_delete(self):
        source = _source(
            'setzer/workspace/sidebar/document_structure_page/structure_viewgtk.py')
        self.assertIn("popover.connect('map', lambda p: p.grab_focus())", source)
        self.assertIn('GLib.idle_add(self._cleanup_context_menu, popover)', source)
        self.assertIn('danger_section = Gio.Menu()', source)
        self.assertIn('if n_press != 1:', source)

    def test_editor_and_preview_use_actual_width_for_offset(self):
        editor = _source('setzer/workspace/context_menu/context_menu.py')
        preview = _source(
            'setzer/document/preview/context_menu/context_menu.py')
        for source in (editor, preview):
            self.assertIn('_popover_width // 2', source)
            self.assertIn('popover.get_width()', source)
            self.assertNotIn('/ 2.3', source)
        self.assertIn('self._clear_context', preview)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DocumentSwitcherContextMenuTest(unittest.TestCase):

    def setUp(self):
        self.switcher = DocumentSwitcher.__new__(DocumentSwitcher)
        self.document = mock.Mock()
        self.document.get_filename.return_value = '/tmp/main.tex'

    def test_action_activates_before_deferred_unparent(self):
        events = []
        window = Gtk.Window()
        window.set_default_size(600, 300)
        list_box = Gtk.ListBox()
        row = Gtk.ListBoxRow()
        row.set_size_request(400, 80)
        list_box.append(row)
        window.set_child(list_box)
        actions = Gio.SimpleActionGroup.new()
        action = Gio.SimpleAction.new('tab-ctx-copy-path', GLib.VariantType('s'))
        action.connect('activate', lambda *args: events.append('activate'))
        actions.add_action(action)
        row.insert_action_group('win', actions)
        window.present()

        try:
            self.assertTrue(_pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            popover = self.switcher._show_context_menu(row, self.document, 20, 20)
            popover.connect('closed', lambda *args: events.append('closed'))
            self.assertTrue(_pump_until(lambda: popover.get_mapped()))
            buttons = _menu_buttons(popover)
            self.assertGreaterEqual(len(buttons), 1)
            buttons[0].emit('clicked')
            self.assertTrue(_pump_until(lambda: popover.get_parent() is None))
            for _ in range(5):
                GLib.MainContext.default().iteration(False)
            self.assertEqual(events, ['closed', 'activate'])
        finally:
            window.destroy()
            for _ in range(5):
                GLib.MainContext.default().iteration(False)

    def test_menu_uses_standard_width_and_cursor_corner(self):
        with mock.patch(
                'setzer.popovers.document_switcher.document_switcher.Gtk.PopoverMenu') as menu_type:
            popover = self.switcher._show_context_menu(
                mock.Mock(), self.document, 23.9, 41.2)
        self.assertIs(popover, menu_type.return_value)
        popover.set_size_request.assert_called_once_with(288, -1)
        popover.set_offset.assert_called_once_with(144, 0)
        rect = popover.set_pointing_to.call_args.args[0]
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (23, 41, 1, 1))

    def test_right_click_claims_and_skips_double_press(self):
        gesture = mock.Mock()
        gesture.get_widget.return_value = mock.Mock()
        self.switcher._show_context_menu = mock.Mock()
        self.switcher._on_row_right_click(gesture, 2, 4, 8)
        gesture.set_state.assert_called_once_with(Gtk.EventSequenceState.CLAIMED)
        self.switcher._show_context_menu.assert_not_called()
        self.switcher._on_row_right_click(gesture, 1, 4, 8)
        self.switcher._show_context_menu.assert_called_once()


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class BuildLogContextMenuTest(unittest.TestCase):

    def test_copy_action_uses_row_target_before_cleanup(self):
        view = BuildLogList(toast_overlay=mock.Mock())
        row = view.make_row('Warning', '/tmp/main.tex', 12, 'Undefined control sequence')
        view.append(row)
        view.on_copy_row_clicked = mock.Mock()
        window = Gtk.Window()
        window.set_default_size(600, 300)
        window.set_child(view)
        window.present()

        try:
            self.assertTrue(_pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            view.on_right_click(mock.Mock(), 1, 20, 20, row)
            self.assertTrue(_pump_until(lambda: view._row_menu.get_mapped()))
            buttons = _menu_buttons(view._row_menu)
            self.assertEqual(len(buttons), 2)
            buttons[0].emit('clicked')
            self.assertTrue(_pump_until(lambda: view._row_menu_row is None))
            view.on_copy_row_clicked.assert_called_once_with(None, row)
        finally:
            window.destroy()
            for _ in range(5):
                GLib.MainContext.default().iteration(False)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class BibliographyFieldContextMenuTest(unittest.TestCase):

    def test_transform_action_uses_field_target_before_cleanup(self):
        dialog = BibliographyManagerDialog.__new__(BibliographyManagerDialog)
        dialog._apply_field_transform = mock.Mock()
        dialog._field_popover = dialog._build_field_popover()
        entry = Gtk.Entry()
        window = Gtk.Window()
        window.set_default_size(600, 300)
        window.set_child(entry)
        window.present()

        try:
            self.assertTrue(_pump_until(
                lambda: window.get_mapped() and entry.get_width() > 0))
            popover = dialog._field_popover
            popover._field_generation = 1
            popover._field_target = entry
            popover.set_parent(entry)
            rect = Gdk.Rectangle()
            rect.x = rect.y = 20
            rect.width = rect.height = 1
            popover.set_pointing_to(rect)
            popover.popup()
            self.assertTrue(_pump_until(lambda: popover.get_mapped()))
            buttons = _menu_buttons(popover)
            self.assertEqual(len(buttons), 3)
            buttons[0].emit('clicked')
            self.assertTrue(_pump_until(lambda: popover._field_target is None))
            dialog._apply_field_transform.assert_called_once_with(protect_cases_fn)
        finally:
            if dialog._field_popover.get_parent() is not None:
                dialog._field_popover.unparent()
            window.destroy()
            for _ in range(5):
                GLib.MainContext.default().iteration(False)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class StructureContextMenuTest(unittest.TestCase):

    def test_action_activates_before_deferred_cleanup(self):
        events = []
        view = StructureSectionView.__new__(StructureSectionView)
        view.model = mock.Mock()
        view.model.find_label_for_node.return_value = None
        view.model.levels = {'section': 1}
        view._ctx_node = None
        view._ctx_popover = None
        view._register_context_actions = mock.Mock()
        node = {'block': ('section', 0, 0, 0, 'section')}

        window = Gtk.Window()
        window.set_default_size(600, 300)
        list_box = Gtk.ListBox()
        row = Gtk.ListBoxRow()
        row.set_size_request(400, 80)
        list_box.append(row)
        window.set_child(list_box)
        actions = Gio.SimpleActionGroup.new()
        action = Gio.SimpleAction.new('outline-ctx-copy-title', None)
        action.connect('activate', lambda *args: events.append('activate'))
        actions.add_action(action)
        row.insert_action_group('win', actions)
        main_window = mock.Mock()
        main_window.lookup_action.return_value = mock.Mock()
        window.present()

        try:
            self.assertTrue(_pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            with mock.patch(
                    'setzer.workspace.sidebar.document_structure_page.structure_viewgtk.ServiceLocator.get_main_window',
                    return_value=main_window):
                popover = view._show_context_menu(row, node, 20, 20)
            self.assertTrue(_pump_until(lambda: popover.get_mapped()))
            buttons = _menu_buttons(popover)
            self.assertGreaterEqual(len(buttons), 1)
            buttons[0].emit('clicked')
            self.assertTrue(_pump_until(lambda: popover.get_parent() is None))
            for _ in range(5):
                GLib.MainContext.default().iteration(False)
            self.assertEqual(events, ['activate'])
            self.assertIsNone(view._ctx_node)
            self.assertIsNone(view._ctx_popover)
        finally:
            if view._ctx_popover is not None:
                view._cleanup_context_menu(view._ctx_popover)
            window.destroy()
            for _ in range(5):
                GLib.MainContext.default().iteration(False)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DynamicWidthPositioningTest(unittest.TestCase):

    def test_editor_reanchors_with_allocated_width(self):
        menu = EditorContextMenu.__new__(EditorContextMenu)
        menu._popover_width = 288
        menu._popup_rect = mock.Mock()
        popover = mock.Mock()
        popover.get_width.return_value = 400
        popover.get_visible.return_value = True
        menu.on_popover_size_allocate(popover, None)
        self.assertEqual(menu._popover_width, 400)
        popover.set_offset.assert_called_once_with(200, 0)
        popover.set_pointing_to.assert_called_once_with(menu._popup_rect)

    def test_preview_reanchors_with_allocated_width(self):
        menu = PreviewContextMenu.__new__(PreviewContextMenu)
        menu._popover_width = 334
        menu._popup_rect = mock.Mock()
        popover = mock.Mock()
        popover.get_width.return_value = 420
        popover.get_visible.return_value = True
        menu._on_popover_size_allocate(popover, None)
        self.assertEqual(menu._popover_width, 420)
        popover.set_offset.assert_called_once_with(210, 0)
        popover.set_pointing_to.assert_called_once_with(menu._popup_rect)

    def test_preview_context_cleanup_is_generation_safe(self):
        menu = PreviewContextMenu.__new__(PreviewContextMenu)
        menu._context_generation = 2
        menu.current_link = ('https://example.com',)
        menu.current_page_number = 3
        menu.search_popover = None
        menu._clear_context(1)
        self.assertIsNotNone(menu.current_link)
        self.assertEqual(menu.current_page_number, 3)
        menu._clear_context(2)
        self.assertIsNone(menu.current_link)
        self.assertIsNone(menu.current_page_number)


if __name__ == '__main__':
    unittest.main()
