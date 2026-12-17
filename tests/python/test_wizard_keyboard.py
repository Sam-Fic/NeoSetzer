#!/usr/bin/env python3
# coding: utf-8

"""Regression checks for wizard keyboard and preset-save interactions.

The selection-list tests validate the source-level contract that makes their
standard ListBox keyboard behaviour available. The preset-save tests execute
the production dialog method with lightweight GTK doubles, without a display.
"""

import ast
import os
import types
import unittest
from unittest.mock import Mock


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


def load_class(path, class_name):
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == class_name)


def calls_method(function, receiver_attribute, method_name, required_value=None):
    for node in ast.walk(function):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != method_name:
            continue
        receiver = node.func.value
        is_direct_self_attribute = (
            isinstance(receiver, ast.Attribute)
            and isinstance(receiver.value, ast.Name)
            and receiver.value.id == 'self'
            and receiver.attr == receiver_attribute)
        is_view_attribute = (
            isinstance(receiver, ast.Attribute)
            and isinstance(receiver.value, ast.Attribute)
            and isinstance(receiver.value.value, ast.Name)
            and receiver.value.value.id == 'self'
            and receiver.value.attr == 'view'
            and receiver.attr == receiver_attribute)
        if not (is_direct_self_attribute or is_view_attribute):
            continue
        if required_value is None:
            return True
        if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == required_value:
            return True
    return False


class TestWizardKeyboardFocusContracts(unittest.TestCase):

    def assert_focus_contract(self, filename, page_class, view_class, primary_control):
        path = os.path.join(REPO, 'setzer', 'dialogs', 'document_wizard', 'pages', filename)
        page = load_class(path, page_class)
        view = load_class(path, view_class)
        activation = next(node for node in page.body
                          if isinstance(node, ast.FunctionDef) and node.name == 'on_activation')
        constructor = next(node for node in view.body
                           if isinstance(node, ast.FunctionDef) and node.name == '__init__')

        self.assertTrue(
            calls_method(activation, primary_control, 'grab_focus'),
            f'{page_class}.on_activation must focus {primary_control}')
        self.assertTrue(
            calls_method(constructor, primary_control, 'set_can_focus', True),
            f'{view_class} must keep {primary_control} focusable')
        self.assertFalse(
            calls_method(constructor, primary_control, 'set_can_focus', False),
            f'{view_class} must not disable {primary_control} keyboard focus')

    def test_document_class_list_is_keyboard_reachable(self):
        self.assert_focus_contract(
            'page_document_class.py', 'DocumentClassPage',
            'DocumentClassPageView', 'list')

    def test_beamer_theme_list_is_keyboard_reachable(self):
        self.assert_focus_contract(
            'page_beamer_settings.py', 'BeamerSettingsPage',
            'BeamerSettingsPageView', 'themes_list')


class _FakeEntry:

    def __init__(self):
        self.text = ''
        self.handlers = {}
        self.activates_default = False

    def set_hexpand(self, value):
        pass

    def set_activates_default(self, value):
        self.activates_default = value

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text
        for handler in self.handlers.get('changed', []):
            handler(self)

    def connect(self, signal_name, handler):
        self.handlers.setdefault(signal_name, []).append(handler)


class _AsyncResult:

    def __init__(self, response_id):
        self.response_id = response_id


class _FakeAlertDialog:

    instances = []

    def __init__(self, heading=None):
        self.heading = heading
        self.extra_child = None
        self.response_enabled = {}
        self.callback = None
        self.parent = None
        _FakeAlertDialog.instances.append(self)

    def add_response(self, response_id, label):
        pass

    def set_default_response(self, response_id):
        pass

    def set_response_appearance(self, response_id, appearance):
        pass

    def set_close_response(self, response_id):
        pass

    def set_extra_child(self, child):
        self.extra_child = child

    def set_response_enabled(self, response_id, enabled):
        self.response_enabled[response_id] = enabled

    def choose(self, parent, cancellable, callback):
        self.parent = parent
        self.callback = callback

    def choose_finish(self, result):
        return result.response_id

    def respond(self, response_id):
        self.callback(self, _AsyncResult(response_id))


class TestSavePresetDialog(unittest.TestCase):

    def setUp(self):
        source = os.path.join(
            REPO, 'setzer', 'dialogs', 'document_wizard', 'document_wizard.py')
        wizard = load_class(source, 'DocumentWizard')
        method = next(node for node in wizard.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == 'open_save_template_dialog')
        namespace = {
            'Adw': types.SimpleNamespace(
                AlertDialog=_FakeAlertDialog,
                ResponseAppearance=types.SimpleNamespace(SUGGESTED='suggested')),
            'Gtk': types.SimpleNamespace(Entry=_FakeEntry),
            '_': lambda message: message,
        }
        module = ast.Module(body=[method], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), source, 'exec'), namespace)

        _FakeAlertDialog.instances.clear()
        self.wizard = types.SimpleNamespace(
            view=object(), save_template=Mock(return_value=True))
        self.wizard.open_save_template_dialog = types.MethodType(
            namespace['open_save_template_dialog'], self.wizard)
        self.wizard.open_save_template_dialog()
        self.dialog = _FakeAlertDialog.instances[-1]
        self.entry = self.dialog.extra_child

    def test_save_is_disabled_for_empty_and_whitespace_only_names(self):
        self.assertFalse(self.dialog.response_enabled['save'])

        for name in ('   ', '\t\n'):
            with self.subTest(name=name):
                self.entry.set_text(name)
                self.assertFalse(self.dialog.response_enabled['save'])

    def test_valid_name_enables_save_and_is_trimmed_before_saving(self):
        self.entry.set_text('  Thesis setup  ')
        self.assertTrue(self.dialog.response_enabled['save'])
        self.assertTrue(self.entry.activates_default)

        self.dialog.respond('save')

        self.wizard.save_template.assert_called_once_with('Thesis setup')

    def test_cancel_and_invalid_response_never_save(self):
        self.entry.set_text('Thesis setup')
        self.dialog.respond('cancel')
        self.wizard.save_template.assert_not_called()

        # Even if a response arrives through a stale platform path, the
        # controller must not call save_template for a blank name.
        self.entry.set_text('   ')
        self.dialog.respond('save')
        self.wizard.save_template.assert_not_called()


if __name__ == '__main__':
    unittest.main()
