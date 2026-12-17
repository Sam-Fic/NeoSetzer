#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Static contracts for the welcome page's compact action row.'''

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
VIEW_PATH = ROOT / 'setzer/workspace/welcome_screen/welcome_screen_viewgtk.py'
PRESENTER_PATH = ROOT / 'setzer/workspace/welcome_screen/welcome_screen.py'
WORKSPACE_PATH = ROOT / 'setzer/workspace/workspace_viewgtk.py'


def _tree(path):
    return ast.parse(path.read_text(encoding='utf-8'))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == name)


def _calls(function):
    return [node for node in ast.walk(function) if isinstance(node, ast.Call)]


def _attribute_call(node, receiver, method):
    return (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == receiver
        and node.func.attr == method
    )


def _constant_args(call):
    return [
        arg.value for arg in call.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    ]


class TestWelcomeScreenActions(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tree = _tree(VIEW_PATH)
        cls.view = _function(cls.tree, 'WelcomeScreenView')
        cls.helper = _function(cls.tree, '_create_pill_button')
        cls.source = ast.unparse(cls.view)

    def test_title_is_document_format_neutral_and_description_is_removed(self):
        self.assertIn("_('Write Beautiful Documents With Ease')", self.source)
        self.assertNotIn('Write beautiful LaTeX documents', self.source)
        self.assertNotIn('status.set_description', self.source)
        self.assertNotIn('Start a new document below', self.source)

    def test_two_primary_buttons_use_pill_style(self):
        helper_source = ast.unparse(self.helper)
        self.assertIn("_('Open')", self.source)
        self.assertIn("_('New LaTeX')", self.source)
        self.assertIn("_('Open a Document')", self.source)
        self.assertIn("_('New LaTeX Document')", self.source)
        self.assertEqual(helper_source.count("add_css_class('pill')"), 1)
        self.assertIn('Gtk.Button(label=label)', helper_source)
        self.assertNotIn('Adw.ButtonContent()', helper_source)
        self.assertIn('button.set_hexpand(True)', helper_source)

    def test_recent_path_is_single_line_with_middle_ellipsis(self):
        factory = ast.unparse(_function(self.tree, 'create_recent_document_row'))
        # 具体实现集中在 setzer/helpers/ellipsize.py，供其他行组件复用。
        self.assertIn('ellipsize_row(row)', factory)
        helper_source = (ROOT / 'setzer/helpers/ellipsize.py').read_text(encoding='utf-8')
        self.assertIn('set_ellipsize(Pango.EllipsizeMode.MIDDLE)', helper_source)
        self.assertIn('set_wrap(False)', helper_source)

    def test_overflow_is_a_circular_menu_button(self):
        self.assertIn('more_button = Gtk.MenuButton()', self.source)
        self.assertIn("set_icon_name('view-more-symbolic')", self.source)
        self.assertIn("add_css_class('circular')", self.source)
        self.assertIn("a11y.label_widget(more_button, more_label)", self.source)
        self.assertIn("_('More Options')", self.source)
        self.assertIn('set_menu_model(more_menu)', self.source)

    def test_menu_contains_the_remaining_creation_commands(self):
        appends = [
            node for node in _calls(self.view)
            if _attribute_call(node, 'more_menu', 'append')
        ]
        actions = {
            _constant_args(node)[-1]
            for node in appends
            if len(node.args) == 2
        }
        self.assertEqual(actions, {
            'win.new-typst-document',
            'win.new-bibtex-document',
            'win.new-from-file-template',
            'win.new-from-document-wizard',
            'win.create-example-project',
            'win.open-folder-dialog',
        })

    def test_old_five_button_layout_is_gone(self):
        for fragment in (
            "_('Open a Document…')",
            "_('Create a new document')",
            'new_typst_button',
            'new_bibtex_button',
            'wizard_button',
            'example_button',
            'actions_heading',
        ):
            self.assertNotIn(fragment, self.source)
        self.assertNotIn('scrolled.actions_box', self.source)

    def test_obsolete_narrow_breakpoint_is_removed(self):
        source = WORKSPACE_PATH.read_text(encoding='utf-8')
        self.assertNotIn('welcome_buttons_breakpoint', source)
        self.assertNotIn('welcome_screen.actions_box', source)


class TestRecentDocumentContextMenu(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tree = _tree(VIEW_PATH)
        cls.presenter = _tree(PRESENTER_PATH)
        cls.menu = ast.unparse(_function(cls.tree, 'create_recent_document_menu'))
        cls.gesture = ast.unparse(
            _function(cls.tree, 'attach_recent_row_context_menu'))
        cls.popover = ast.unparse(
            _function(cls.tree, 'show_recent_document_context_menu'))
        cls.cleanup = ast.unparse(
            _function(cls.tree, '_unparent_recent_context_menu'))

    def test_menu_uses_existing_and_file_actions_with_filename_targets(self):
        for action in (
            'win.open-recent-document',
            'win.open-recent-document-folder',
            'win.open-recent-document-terminal',
            'win.copy-recent-document-path',
            'win.pin-recent-document',
            'win.remove-recent-document',
        ):
            self.assertIn(action, self.menu)
        self.assertIn('set_action_and_target_value', self.menu)
        self.assertIn("GLib.Variant('s', filename)", self.menu)

    def test_menu_sections_put_folder_actions_behind_folder_exists(self):
        self.assertIn('if folder_exists:', self.menu)
        positions = [
            self.menu.index(fragment) for fragment in (
                "make_item(_('Open'),",
                "make_item(_('Open Containing Folder'),",
                "make_item(_('Open Terminal'),",
                "_('Copy Path')",
                'recent_document_pin_label(pinned)',
                "_('Remove From Recent List')",
            )
        ]
        self.assertEqual(positions, sorted(positions))

    def test_pin_label_is_shared_with_row_updates(self):
        label_source = ast.unparse(
            _function(self.tree, 'recent_document_pin_label'))
        self.assertIn("_('Unpin') if pinned else _('Pin')", label_source)
        update = ast.unparse(
            _function(self.tree, 'update_recent_document_row'))
        self.assertIn('recent_document_pin_label(pinned)', update)
        self.assertIn('recent_document_pin_label(pinned)', self.menu)

    def test_secondary_click_claims_event_and_ignores_repeats(self):
        self.assertIn('gesture.set_button(Gdk.BUTTON_SECONDARY)', self.gesture)
        self.assertIn(
            'gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)',
            self.gesture)
        self.assertIn(
            'gesture.set_state(Gtk.EventSequenceState.CLAIMED)', self.gesture)
        self.assertIn('if n_press != 1:', self.gesture)
        self.assertIn(
            'on_context_menu(row, int(x), int(y))', self.gesture)

    def test_popover_uses_cursor_corner_anchor_and_idle_cleanup(self):
        for fragment in (
            'popover.set_has_arrow(False)',
            'popover.set_size_request(UIZoomManager.scale_px(288), -1)',
            'popover.set_halign(Gtk.Align.START)',
            'rect.x = int(x)',
            'rect.y = int(y)',
            'rect.width = 1',
            'rect.height = 1',
            'popover.set_pointing_to(rect)',
            'popover.set_parent(row)',
            'grab_focus()',
            'GLib.idle_add',
        ):
            self.assertIn(fragment, self.popover)
        self.assertIn('popover.unparent()', self.cleanup)

    def test_gesture_is_attached_once_when_row_is_created(self):
        refresh = ast.unparse(
            _function(self.presenter, 'refresh_recent_documents'))
        self.assertEqual(
            refresh.count('attach_recent_row_context_menu('), 1)
        self.assertIn('if row is None:', refresh)

    def test_context_handler_reads_live_pin_and_folder_state(self):
        handler = ast.unparse(
            _function(self.presenter, '_show_recent_context_menu'))
        self.assertIn('is_pinned_recent_document(filename)', handler)
        self.assertIn('os.path.isdir(folder)', handler)
        self.assertIn('create_recent_document_menu(', handler)
        self.assertIn('show_recent_document_context_menu(', handler)


if __name__ == '__main__':
    unittest.main()
