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
WORKSPACE_PATH = ROOT / 'setzer/workspace/workspace_viewgtk.py'


def _tree(path):
    return ast.parse(path.read_text(encoding='utf-8'))


def _function(tree, name):
    return next(
        node for node in tree.body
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
        self.assertIn("'document-open-symbolic'", self.source)
        self.assertIn("_('Open')", self.source)
        self.assertIn("_('New LaTeX')", self.source)
        self.assertIn("_('Open a Document')", self.source)
        self.assertIn("_('New LaTeX Document')", self.source)
        self.assertEqual(helper_source.count("add_css_class('pill')"), 1)
        self.assertIn('content.set_can_shrink(True)', helper_source)
        self.assertIn('Adw.ButtonContent()', helper_source)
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


if __name__ == '__main__':
    unittest.main()
