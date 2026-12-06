# coding: utf-8

import unittest

from setzer.helpers.accelerators import (
    find_accelerator_conflict, is_acceptable_shortcut, normalize_accelerator)


class NormalizeAcceleratorTest(unittest.TestCase):

    def test_orders_modifiers_canonically(self):
        self.assertEqual(
            normalize_accelerator('<Alt><Shift>e'), '<Shift><Alt>e')
        self.assertEqual(
            normalize_accelerator('<Super><Control>s'), '<Control><Super>s')

    def test_keeps_key_and_unknown_modifiers(self):
        self.assertEqual(normalize_accelerator('F5'), 'F5')
        self.assertEqual(
            normalize_accelerator('<Shift>F5'), '<Shift>F5')

    def test_handles_empty_and_non_text(self):
        self.assertEqual(normalize_accelerator(''), '')
        self.assertEqual(normalize_accelerator(None), '')


class AcceptableShortcutTest(unittest.TestCase):

    def test_accepts_modifier_combinations_and_function_keys(self):
        for accelerator in ('<Alt><Shift>e', '<Control>s', '<Super>k', 'F5',
                            '<Shift>F5'):
            with self.subTest(accelerator=accelerator):
                self.assertTrue(is_acceptable_shortcut(accelerator))

    def test_rejects_bare_printable_keys(self):
        for accelerator in ('e', '<Shift>e'):
            with self.subTest(accelerator=accelerator):
                self.assertFalse(is_acceptable_shortcut(accelerator))

    def test_rejects_editor_keys(self):
        for accelerator in ('Tab', '<Control>Tab', 'Return', 'Escape',
                            '<Alt>Up', '<Control>space', 'BackSpace',
                            '<Alt>Delete'):
            with self.subTest(accelerator=accelerator):
                self.assertFalse(is_acceptable_shortcut(accelerator))


class ShortcutConflictTest(unittest.TestCase):

    def test_detects_conflict_after_normalizing(self):
        reserved = [('<Shift><Alt>e', 'another action')]

        self.assertEqual(
            find_accelerator_conflict('<Alt><Shift>e', reserved),
            'another action')

    def test_returns_none_without_conflict(self):
        reserved = [('<Control>s', 'another action')]

        self.assertIsNone(
            find_accelerator_conflict('<Alt><Shift>e', reserved))

    def test_empty_shortcut_never_conflicts(self):
        self.assertIsNone(find_accelerator_conflict('', [('F5', 'owner')]))