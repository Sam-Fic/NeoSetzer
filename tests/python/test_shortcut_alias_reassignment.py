#!/usr/bin/env python3
# coding: utf-8

'''Fixed aliases must be removable without clearing their primary binding.'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

from setzer.helpers.accelerators import normalize_accelerator
from setzer.keyboard_shortcuts.shortcut_accels import (
    ACTION_ALIAS_BINDINGS, ACTION_ALIAS_OWNERS, SETTINGS_KEY_TO_ACTION,
    action_accelerators, action_uses_accelerator, iter_shortcut_bindings)


ROOT = Path(__file__).resolve().parents[2]
PAGE_SOURCE = ROOT / 'setzer/dialogs/preferences/pages/page_shortcuts.py'


class AliasBindingRegistryTest(unittest.TestCase):

    def setUp(self):
        self.f3_id = next(
            binding_id for binding_id, (owner, accelerator)
            in ACTION_ALIAS_BINDINGS.items()
            if owner == 'find_next' and accelerator == 'F3')

    def test_absent_alias_uses_historical_default(self):
        shortcuts = {'find_next': '<Control>g'}
        self.assertEqual(
            action_accelerators('find_next', shortcuts),
            ['<Control>g', 'F3'])

    def test_empty_alias_stays_removed(self):
        shortcuts = {'find_next': '<Control>g', self.f3_id: ''}
        self.assertEqual(action_accelerators('find_next', shortcuts), ['<Control>g'])

    def test_primary_and_alias_have_distinct_binding_ids(self):
        ids = {
            binding_id
            for binding_id, owner, _accelerator
            in iter_shortcut_bindings({'find_next': '<Control>g'})
            if owner == 'find_next'
        }
        self.assertIn('find_next', ids)
        self.assertIn(self.f3_id, ids)
        self.assertNotEqual(self.f3_id, 'find_next')


class ConflictReassignmentTest(unittest.TestCase):
    '''Execute the real conflict lookup and response methods without GTK.'''

    def setUp(self):
        self.f3_id = next(
            binding_id for binding_id, (owner, accelerator)
            in ACTION_ALIAS_BINDINGS.items()
            if owner == 'find_next' and accelerator == 'F3')

    def _page(self, shortcuts):
        tree = ast.parse(PAGE_SOURCE.read_text(encoding='utf-8'))
        cls = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'PageShortcuts')
        names = {'_assign_shortcut_value', '_find_conflicts_in_set',
                 '_resolve_conflicts', 'find_conflicting_action',
                 'on_conflict_dialog_response'}
        methods = [
            node for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name in names
        ]
        namespace = {
            '_': lambda value: value,
            'ACTION': 'action',
            'COMPLETION': 'completion',
            'ACTION_ALIAS_OWNERS': ACTION_ALIAS_OWNERS,
            'SETTINGS_KEY_TO_ACTION': SETTINGS_KEY_TO_ACTION,
            'iter_shortcut_bindings': iter_shortcut_bindings,
            'action_uses_accelerator': action_uses_accelerator,
            '_normalize_shortcut': normalize_accelerator,
        }
        exec(compile(ast.Module(body=methods, type_ignores=[]),
                     str(PAGE_SOURCE), 'exec'), namespace)

        page = SimpleNamespace()
        page.settings = SimpleNamespace(
            get_value=lambda section, item: shortcuts,
            defaults={'keyboard_shortcuts': {}})
        page.main_window = SimpleNamespace(app=SimpleNamespace())
        page.set_shortcut = lambda key, value: shortcuts.__setitem__(key, value)
        page.find_completion_conflict = lambda *args: None
        page.find_cross_source_owner = lambda *args: None
        page.set_completion_key = lambda *args: None
        for name in names:
            setattr(page, name, namespace[name].__get__(page))
        return page

    def test_f3_conflict_names_only_the_alias_binding(self):
        shortcuts = {'find_next': '<Control>g'}
        page = self._page(shortcuts)

        owner, binding_id = page.find_conflicting_action('save', 'F3')

        self.assertEqual(owner, 'find_next')
        self.assertEqual(
            ACTION_ALIAS_BINDINGS[binding_id][1], 'F3')

    def test_reassign_f3_clears_only_f3(self):
        shortcuts = {'find_next': '<Control>g'}
        page = self._page(shortcuts)
        conflict = page.find_conflicting_action('save', 'F3')
        page._pending_assignment = ('save', 'F3', conflict)
        dialog = SimpleNamespace(choose_finish=lambda result: 'reassign')

        page.on_conflict_dialog_response(dialog, None)

        self.assertEqual(shortcuts['find_next'], '<Control>g')
        self.assertEqual(shortcuts[conflict[1]], '')

    def test_same_action_alias_is_not_a_conflict(self):
        page = self._page({'find_next': '<Control>g'})
        self.assertIsNone(page.find_conflicting_action('find_next', 'F3'))

    def test_reconfirming_alias_does_not_replace_primary(self):
        shortcuts = {'find_next': '<Control>g'}
        page = self._page(shortcuts)

        page._assign_shortcut_value('action', 'find_next', 'F3')

        self.assertEqual(shortcuts, {'find_next': '<Control>g'})

    def test_primary_conflict_still_clears_primary_only(self):
        shortcuts = {'find_next': '<Control>g'}
        page = self._page(shortcuts)

        conflict = page.find_conflicting_action('save', '<Control>g')

        self.assertEqual(conflict, ('find_next', 'find_next'))

    def test_import_ignores_duplicate_within_the_same_action(self):
        page = self._page({'find_next': 'F3'})
        self.assertEqual(page._find_conflicts_in_set({'find_next': 'F3'}), [])

    def test_import_resolution_clears_losing_alias_binding(self):
        shortcuts = {'find_next': '<Control>g', 'save': 'F3'}
        page = self._page(shortcuts)

        conflicts = page._find_conflicts_in_set(shortcuts)
        self.assertEqual(len(conflicts), 1)
        page._resolve_conflicts(shortcuts, {'save': 'F3'})

        self.assertEqual(shortcuts['save'], 'F3')
        self.assertEqual(shortcuts[self.f3_id], '')
        self.assertEqual(shortcuts['find_next'], '<Control>g')


if __name__ == '__main__':
    unittest.main()
