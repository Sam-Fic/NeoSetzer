#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Static contracts for feature parity between welcome and tab modes.

These tests intentionally avoid importing GTK. They guard the shared action
wiring: every welcome-page command must also have a reachable entry when the
welcome page is hidden behind open document tabs.
'''

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
ACTIONS = ROOT / 'setzer/workspace/actions/actions.py'
WELCOME_VIEW = ROOT / 'setzer/workspace/welcome_screen/welcome_screen_viewgtk.py'
HAMBURGER = ROOT / 'setzer/popovers/hamburger_menu/hamburger_menu.py'
SWITCHER = ROOT / 'setzer/popovers/document_switcher/document_switcher_viewgtk.py'
CATALOG = ROOT / 'setzer/command_palette/catalog.py'


def read(path):
    return path.read_text(encoding='utf-8')


def menu_actions(source):
    '''Return action names referenced by Gio.MenuItem/new and append calls.'''
    tree = ast.parse(source)
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr not in {'append', 'new'}:
            continue
        for argument in node.args:
            if (isinstance(argument, ast.Constant)
                    and isinstance(argument.value, str)
                    and argument.value.startswith('win.')):
                names.add(argument.value[4:])
    return names


class WelcomeActionParityTest(unittest.TestCase):

    def test_every_welcome_action_is_registered_once(self):
        source = read(ACTIONS)
        tree = ast.parse(source)
        action_names = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == 'add_action':
                if node.args and isinstance(node.args[0], ast.Constant):
                    action_names.append(node.args[0].value)
            elif isinstance(func, ast.Attribute) and func.attr == 'new_stateful':
                if node.args and isinstance(node.args[0], ast.Constant):
                    action_names.append(node.args[0].value)

        for name in (
            'new-latex-document',
            'new-typst-document',
            'new-bibtex-document',
            'new-from-document-wizard',
            'create-example-project',
            'open-document-dialog',
            'open-folder-dialog',
            'show-open-docs',
            'open-recent-document',
            'pin-recent-document',
            'remove-recent-document',
            'clear-recent-documents',
            'toggle-recent-documents',
        ):
            self.assertIn(name, action_names)
        self.assertEqual(
            len(action_names), len(set(action_names)),
            'an action is registered more than once: ' + repr(action_names))

    def test_welcome_quick_actions_use_shared_window_actions(self):
        source = read(WELCOME_VIEW)
        for action in (
            'win.open-document-dialog',
            'win.new-latex-document',
            'win.clear-recent-documents',
            'win.toggle-recent-documents',
            'win.pin-recent-document',
            'win.remove-recent-document',
        ):
            self.assertIn("set_action_name('" + action + "')", source)

        # The less frequent creation commands live in the overflow menu.
        for action in (
            'win.new-typst-document',
            'win.new-bibtex-document',
            'win.new-from-document-wizard',
            'win.create-example-project',
        ):
            self.assertIn("'" + action + "'", source)

    def test_tab_mode_menu_reaches_welcome_features(self):
        actions = menu_actions(read(HAMBURGER))
        for action in (
            'new-latex-document',
            'new-typst-document',
            'new-bibtex-document',
            'new-from-document-wizard',
            'new-from-file-template',
            'create-example-project',
            'open-document-dialog',
            'open-folder-dialog',
            'open-recent-document',
            'clear-recent-documents',
            'toggle-recent-documents',
            'show-open-docs',
        ):
            self.assertIn(action, actions)

    def test_recent_rows_share_pin_and_remove_actions(self):
        welcome = read(WELCOME_VIEW)
        switcher = read(SWITCHER)
        self.assertIn('create_recent_document_row', switcher)
        self.assertIn('update_recent_document_row', switcher)
        self.assertIn('win.clear-recent-documents', switcher)
        # The row factory, not a second implementation, owns both actions.
        self.assertIn("set_action_name('win.pin-recent-document')", welcome)
        self.assertIn("set_action_name('win.remove-recent-document')", welcome)

    def test_command_palette_indexes_new_tab_mode_entries(self):
        source = read(CATALOG)
        for action in (
            'new-from-document-wizard',
            'create-example-project',
            'open-folder-dialog',
            'show-open-docs',
            'clear-recent-documents',
        ):
            self.assertIn("'" + action + "'", source)


if __name__ == '__main__':
    unittest.main()
