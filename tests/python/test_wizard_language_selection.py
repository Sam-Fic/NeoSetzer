#!/usr/bin/env python3
# coding: utf-8

"""Static regression guard for the wizard language picker (#11).

``GeneralSettingsPage.update_languages_list`` runs from the combo row's
``notify::selected`` handler. Rebuilding the row's model there replaces the
``GtkListItem`` that is still dispatching the click, so GTK resumes with a
freed item and the process segfaults. The page must persist the choice in the
wizard state only; the row already displays the selected language.
"""

import ast
import os
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
PAGE = os.path.join(REPO, 'setzer', 'dialogs', 'document_wizard',
                    'pages', 'page_general_settings.py')


def method_node(class_name, method_name):
    with open(PAGE, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    return next(node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name == method_name)


def called_attributes(function):
    return {
        node.func.attr
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }


def calls_name(function, name):
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
        for node in ast.walk(function))


class TestWizardLanguageSelection(unittest.TestCase):

    def test_selection_never_rebuilds_the_combo_row_model(self):
        update = method_node('GeneralSettingsPage', 'update_languages_list')

        called = called_attributes(update)
        self.assertNotIn('add_languages_list', called)
        self.assertNotIn('set_model', called)
        self.assertNotIn('set_selected', called)

    def test_selection_persists_the_language_in_wizard_state(self):
        update = method_node('GeneralSettingsPage', 'update_languages_list')

        self.assertTrue(calls_name(update, 'move_language_to_front'))


if __name__ == '__main__':
    unittest.main()