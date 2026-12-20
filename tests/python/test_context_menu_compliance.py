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
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
builtins._ = lambda text: text
builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural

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
    from setzer.workspace.build_log.build_log_panel_viewgtk import BuildLogList
    from setzer.document.bibtex.text_utils import protect_cases as protect_cases_fn
    from setzer.document.preview.context_menu.context_menu import (
        ContextMenu as PreviewContextMenu)
    from setzer.popovers.document_switcher.document_switcher import DocumentSwitcher
    from setzer.workspace.sidebar.document_structure_page.structure_viewgtk import (
        StructureSectionView)
    from tests.python import popover_menu_support as menus


def _source(relative_path):
    return (REPO / relative_path).read_text(encoding='utf-8')


class ContextMenuSourceComplianceTest(unittest.TestCase):

    def test_build_log_uses_native_menu_model_and_standard_geometry(self):
        source = _source('setzer/workspace/build_log/build_log_panel_viewgtk.py')
        self.assertIn('self._row_menu = Gtk.PopoverMenu()', source)
        self.assertIn('Gio.Menu()', source)
        self.assertIn('self._row_menu.set_size_request(UIZoomManager.scale_px(288), -1)', source)
        self.assertIn('self._row_menu.set_halign(Gtk.Align.START)', source)
        self.assertNotIn('set_offset(', source)
        self.assertNotIn('self._row_menu = Gtk.Popover()', source)
        self.assertNotIn('_menu_copy_button', source)

    def test_bibliography_fields_use_native_menu_model(self):
        source = _source(
            'setzer/dialogs/bibliography_manager/bibliography_manager.py')
        self.assertIn('popover = Gtk.PopoverMenu()', source)
        self.assertIn("popover.insert_action_group('field-context', actions)", source)
        self.assertIn('popover.set_size_request(UIZoomManager.scale_px(288), -1)', source)
        self.assertIn('popover.set_halign(Gtk.Align.START)', source)
        self.assertNotIn('set_offset(', source)
        self.assertIn('GLib.idle_add', source)
        self.assertIn('self._clear_field_target', source)

    def test_symbol_menu_has_no_arrow_and_uses_cursor_rect(self):
        source = _source(
            'setzer/workspace/sidebar/symbols_page/symbol_preview.py')
        self.assertIn('popover.set_has_arrow(False)', source)
        self.assertIn('popover.set_size_request(UIZoomManager.scale_px(288), -1)', source)
        self.assertIn('popover.set_halign(Gtk.Align.START)', source)
        self.assertNotIn('set_offset(', source)
        self.assertIn('popover.set_pointing_to(rect)', source)
        # 弹出必须延后到 idle（press 序列未结束就 popup 会被 grab 冲突立即关掉）。
        # 延迟入口是带守卫的 _popup_when_attached：锚点在此期间被摘除时不能再
        # popup，并且要复位「菜单打开」标记，否则 hover 预览会被永久禁掉。
        self.assertIn('GLib.idle_add(_popup_when_attached)', source)
        self.assertIn('def _popup_when_attached():', source)

    def test_structure_menu_defers_cleanup_and_separates_delete(self):
        source = _source(
            'setzer/workspace/sidebar/document_structure_page/structure_viewgtk.py')
        self.assertIn("popover.connect('map', lambda p: p.grab_focus())", source)
        self.assertIn('GLib.idle_add(self._cleanup_context_menu, popover)', source)
        self.assertIn('danger_section = Gio.Menu()', source)
        self.assertIn('if n_press != 1:', source)

    def test_all_self_managed_menus_use_native_corner_anchor(self):
        paths = (
            'setzer/dialogs/bibliography_manager/bibliography_manager.py',
            'setzer/workspace/build_log/build_log_panel_viewgtk.py',
            'setzer/document/preview/context_menu/context_menu.py',
            'setzer/popovers/document_switcher/document_switcher.py',
            'setzer/workspace/context_menu/context_menu.py',
            'setzer/workspace/sidebar/ai_page/ai_page.py',
            'setzer/workspace/sidebar/document_structure_page/structure_viewgtk.py',
            'setzer/workspace/sidebar/git/git_section_viewgtk.py',
            'setzer/workspace/sidebar/symbols_page/symbol_preview.py',
        )
        for path in paths:
            source = _source(path)
            self.assertIn('set_halign(Gtk.Align.START)', source, path)
            self.assertNotIn('set_offset(', source, path)
            self.assertNotIn('notify::allocation', source, path)

    def test_preview_uses_event_canvas_coordinates_for_popover_parent(self):
        source = _source(
            'setzer/document/preview/context_menu/context_menu.py')
        self.assertIn(
            'self.popover_pointer.set_parent(preview_view.content.content)',
            source)
        self.assertIn('self.popup_view_x = x_offset', source)
        self.assertIn('self.popup_view_y = y_offset', source)
        self.assertNotIn('x_offset - content.scrolling_offset_x', source)
        self.assertNotIn('y_offset - content.scrolling_offset_y', source)
        # 查找框是预览区上方居中的悬浮胶囊，不再挂到画布坐标系 popover。
        self.assertIn('self.preview_view.overlay.add_overlay(self.search_capsule)', source)
        self.assertIn('capsule.set_halign(Gtk.Align.CENTER)', source)
        self.assertIn('capsule.set_valign(Gtk.Align.START)', source)
        self.assertIn("capsule.add_css_class('preview-search-capsule')", source)
        self.assertNotIn('_popup_search_at_cursor', source)
        self.assertIn('self._clear_context', source)

    def test_typst_popovers_convert_buffer_coordinates(self):
        # 悬停/补全弹窗挂在 source_view 上，指向矩形必须是控件坐标；
        # get_iter_location() 给的是缓冲坐标，滚动后不换算就会错位。
        source = _source('setzer/typst/lsp/ui.py')
        self.assertEqual(
            source.count('set_pointing_to(self._anchor_rect_for_insert())'), 2)
        self.assertIn('buffer_to_window_coords(', source)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DocumentSwitcherContextMenuTest(unittest.TestCase):

    def setUp(self):
        self.switcher = DocumentSwitcher.__new__(DocumentSwitcher)
        self.switcher.workspace = mock.Mock()
        self.switcher.workspace.open_documents = []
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
            self.assertTrue(menus.pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            popover = self.switcher._show_context_menu(row, self.document, 20, 20)
            popover.connect('closed', lambda *args: events.append('closed'))
            menus.wait_popover_shown(self, popover)
            self.assertGreaterEqual(len(menus.menu_items(popover)), 1)
            menus.activate_menu_item(self, popover, 0)
            self.assertTrue(menus.pump_until(lambda: popover.get_parent() is None))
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
        popover.set_halign.assert_called_once_with(Gtk.Align.START)
        popover.set_offset.assert_not_called()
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
            self.assertTrue(menus.pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            view.on_right_click(mock.Mock(), 1, 20, 20, row)
            menus.wait_popover_shown(self, view._row_menu)
            self.assertEqual(len(menus.menu_items(view._row_menu)), 2)
            menus.activate_menu_item(self, view._row_menu, 0)
            self.assertTrue(menus.pump_until(lambda: view._row_menu_row is None))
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
            self.assertTrue(menus.pump_until(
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
            menus.wait_popover_shown(self, popover)
            self.assertEqual(len(menus.menu_items(popover)), 3)
            menus.activate_menu_item(self, popover, 0)
            self.assertTrue(menus.pump_until(lambda: popover._field_target is None))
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
        # latex_section_types 生产里是 frozenset；Mock 属性默认不可迭代，
        # `section_type in self.model.latex_section_types` 会抛 TypeError。
        view.model.latex_section_types = frozenset({'section'})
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
            self.assertTrue(menus.pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            with mock.patch(
                    'setzer.workspace.sidebar.document_structure_page.structure_viewgtk.ServiceLocator.get_main_window',
                    return_value=main_window):
                popover = view._show_context_menu(row, node, 20, 20)
            menus.wait_popover_shown(self, popover)
            self.assertGreaterEqual(len(menus.menu_items(popover)), 1)
            menus.activate_menu_item(self, popover, 0)
            self.assertTrue(menus.pump_until(lambda: popover.get_parent() is None))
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
class PreviewContextStateTest(unittest.TestCase):

    def test_preview_context_cleanup_is_generation_safe(self):
        menu = PreviewContextMenu.__new__(PreviewContextMenu)
        menu._context_generation = 2
        menu.current_link = ('https://example.com',)
        menu.current_page_number = 3
        menu.current_diff_change = {'n': 1}
        menu.search_capsule = None
        menu._clear_context(1)
        self.assertIsNotNone(menu.current_link)
        self.assertEqual(menu.current_page_number, 3)
        menu._clear_context(2)
        self.assertIsNone(menu.current_link)
        self.assertIsNone(menu.current_page_number)
        self.assertIsNone(menu.current_diff_change)


def _menu_sections(model):
    out = []
    for index in range(model.get_n_items()):
        section = model.get_item_link(index, Gio.MENU_LINK_SECTION)
        if section is None:
            continue
        labels = []
        for i in range(section.get_n_items()):
            value = section.get_item_attribute_value(i, 'label', None)
            if value is not None:
                labels.append(value.get_string())
        out.append(labels)
    return out


class FakeDiffPreview:

    def __init__(self, rectangles=None):
        self.showing_diff_pdf = True
        self.diff_change_index = 0
        self.rectangles = list(rectangles or [])
        self.controller = self

    def visible_diff_rectangles(self):
        return self.rectangles

    def can_revert_diff_change(self, change):
        return True


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class PreviewDiffContextMenuTest(unittest.TestCase):

    def _menu(self, preview):
        menu = PreviewContextMenu.__new__(PreviewContextMenu)
        menu.preview = preview
        menu.preview_view = mock.Mock()
        return menu

    def test_marks_change_actions_first_and_hides_irrelevant_pdf_items(self):
        change = {'n': 3, 'block_id': 'abc', 'file': 'main.tex'}
        preview = FakeDiffPreview([{'n': 3, 'block_id': 'abc'}])
        sections = _menu_sections(
            self._menu(preview)._build_model(5, None, change))
        self.assertEqual(sections[0], ['Review This Change…', 'Accept This Change',
                                       'Revert This Change…'])
        self.assertEqual(sections[1], ['Previous Change', 'Next Change'])
        labels = [label for section in sections for label in section]
        self.assertIn('Refresh Diff', labels)
        self.assertIn('Show Current PDF', labels)
        self.assertIn('Copy', labels)
        self.assertIn('Search in PDF', labels)
        self.assertIn('Show Source', labels)
        for hidden in ('Add AI Annotation…', 'Send Selection to Agent',
                       'Copy Page as Image', 'Save Page as Image…', 'Print…',
                       'Rotate Clockwise', 'Rotate Counterclockwise',
                       'Match Theme Colors', 'Open in External PDF Viewer'):
            self.assertNotIn(hidden, labels)

    def test_no_change_under_cursor_only_shows_diff_navigation_and_tools(self):
        preview = FakeDiffPreview([{'n': 1, 'block_id': 'abc'}])
        sections = _menu_sections(
            self._menu(preview)._build_model(5, None, None))
        labels = [label for section in sections for label in section]
        self.assertNotIn('Review This Change…', labels)
        self.assertNotIn('Accept This Change', labels)
        self.assertNotIn('Revert This Change…', labels)
        self.assertEqual(sections[0], ['Previous Change', 'Next Change'])

    def test_accept_and_revert_are_conditional(self):
        change = {'n': 3, 'file': 'main.tex'}  # no block_id
        preview = FakeDiffPreview([])

        def cannot_revert(change):
            return False
        preview.can_revert_diff_change = cannot_revert
        sections = _menu_sections(
            self._menu(preview)._build_model(5, None, change))
        self.assertEqual(sections[0], ['Review This Change…'])

    def test_no_navigation_when_everything_is_accepted(self):
        preview = FakeDiffPreview([])
        sections = _menu_sections(
            self._menu(preview)._build_model(5, None, None))
        labels = [label for section in sections for label in section]
        self.assertNotIn('Previous Change', labels)
        self.assertNotIn('Next Change', labels)

    def test_diff_hit_test_uses_only_visible_rectangles(self):
        from setzer.document.preview.preview import Preview

        class Layout:
            def get_page_number_and_offsets_by_document_offsets(self, x, y, width):
                return 0, x, y

        preview = Preview.__new__(Preview)
        preview.layout = Layout()
        preview.view = mock.Mock(get_viewport_width=lambda: 800)
        preview.diff_result = {'changes': [
            {'n': 1, 'block_id': 'accepted'},
            {'n': 2, 'block_id': 'pending'}]}
        preview.diff_rectangles = [
            {'page': 1, 'h': 10, 'v': 20, 'width': 5, 'height': 10,
             'block_id': 'accepted', 'n': 1},
            {'page': 1, 'h': 10, 'v': 20, 'width': 5, 'height': 10,
             'block_id': 'pending', 'n': 2}]
        preview.diff_accepted_blocks = {'accepted'}
        self.assertEqual(preview.visible_diff_index(2), 0)
        self.assertIsNone(preview.visible_diff_index(1))
        self.assertEqual(preview.diff_change_at(12, 15)['n'], 2)
        preview.diff_accepted_blocks = {'accepted', 'pending'}
        self.assertIsNone(preview.diff_change_at(12, 15))


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class PreviewDiffControllerTest(unittest.TestCase):

    def _controller(self, diff_review):
        from types import SimpleNamespace
        from setzer.document.preview.preview_controller import PreviewController
        controller = PreviewController.__new__(PreviewController)
        controller.preview = SimpleNamespace(document=SimpleNamespace(
            build_system=SimpleNamespace(diff_review=diff_review)))
        controller.view = mock.Mock()
        return controller

    def test_accept_uses_the_existing_diff_review_path(self):
        diff_review = mock.Mock()
        controller = self._controller(diff_review)
        controller.accept_diff_change({'block_id': 'block-1'})
        diff_review.accept_block.assert_called_once_with('block-1')

    def test_revert_availability_follows_describe_revert(self):
        diff_review = mock.Mock()
        diff_review.describe_revert.return_value = {'available': False}
        controller = self._controller(diff_review)
        change = {'file': 'main.tex'}
        self.assertFalse(controller.can_revert_diff_change(change))
        diff_review.describe_revert.return_value = {'available': True}
        self.assertTrue(controller.can_revert_diff_change(change))

    def test_revert_confirmation_only_runs_on_revert_response(self):
        from setzer.document.preview import diff_change_dialog

        alert = mock.Mock()
        with mock.patch.object(diff_change_dialog.Adw, 'AlertDialog',
                               return_value=alert):
            on_confirmed = mock.Mock()
            diff_change_dialog.confirm_diff_revert(
                mock.Mock(), {'undoable': True}, on_confirmed)
        response = alert.connect.call_args[0][1]
        response(alert, 'cancel')
        on_confirmed.assert_not_called()
        response(alert, 'revert')
        on_confirmed.assert_called_once()


class PreviewDiffActionsSourceTest(unittest.TestCase):
    '''右键审阅动作必须接到既有业务路径，不另写一套。'''

    def test_actions_are_registered_and_read_the_stashed_change(self):
        source = _source('setzer/workspace/actions/actions.py')
        for name in ('preview-diff-review-change', 'preview-diff-accept-change',
                     'preview-diff-revert-change', 'preview-diff-previous-change',
                     'preview-diff-next-change', 'preview-diff-show-current'):
            self.assertIn("'{}'".format(name), source)
        self.assertIn('current_diff_change', source)
        self.assertIn('controller.accept_diff_change(change)', source)
        self.assertIn('controller.revert_diff_change(change)', source)
        self.assertIn('controller.review_diff_change(change)', source)
        self.assertIn('preview.step_diff_change(-1)', source)
        self.assertIn('preview.step_diff_change(1)', source)


if __name__ == '__main__':
    unittest.main()
