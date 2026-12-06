# coding: utf-8

import ast
from pathlib import Path
import unittest

from setzer.helpers.accelerators import (
    MODIFIER_KEYVAL_NAMES, find_accelerator_conflict, is_acceptable_shortcut,
    normalize_accelerator)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer'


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


class ModifierKeyvalTest(unittest.TestCase):

    def test_covers_modifier_keys(self):
        for name in ('Control_L', 'Control_R', 'Shift_L', 'Alt_R',
                     'Super_L', 'Meta_R', 'Hyper_L', 'ISO_Level3_Shift',
                     'Caps_Lock', 'Num_Lock'):
            with self.subTest(name=name):
                self.assertIn(name, MODIFIER_KEYVAL_NAMES)

    def test_excludes_regular_keys(self):
        for name in ('a', 'F5', 'Tab', 'Return', 'space', None):
            with self.subTest(name=name):
                self.assertNotIn(name, MODIFIER_KEYVAL_NAMES)

    def test_no_gtk_keyval_is_modifier_calls(self):
        '''GTK4 没有 Gtk.keyval_is_modifier；误用曾在每次按键时抛异常。'''
        offenders = []
        for path in SOURCE.rglob('*.py'):
            if '__pycache__' in path.parts:
                continue
            tree = ast.parse(
                path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Attribute)
                        and node.attr == 'keyval_is_modifier'):
                    offenders.append(
                        '{}:{}'.format(path.relative_to(ROOT), node.lineno))
        self.assertEqual(offenders, [], ', '.join(offenders))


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