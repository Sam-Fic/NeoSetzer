# coding: utf-8

import ast
import builtins
from pathlib import Path
from types import SimpleNamespace
import unittest

from setzer.helpers.accelerators import (
    MODIFIER_KEYVAL_NAMES, canonicalize_accelerator, find_accelerator_conflict,
    is_acceptable_shortcut, normalize_accelerator)
from setzer.keyboard_shortcuts.reserved_shortcuts import (
    ACTION, COMPLETION, SNIPPET, action_owners, collect_reserved_accelerators,
    completion_owners, find_shortcut_owner, snippet_owners)

# 无显示测试环境没有 setzer.in 注入的 builtins._；registry 的占用者标签
# 在调用时取它，这里给恒等替换，断言用英文原文。
builtins._ = lambda text: text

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


class CanonicalizeAcceleratorTest(unittest.TestCase):

    def _require_gtk(self, value):
        if value is None:
            self.skipTest('GTK is unavailable in this environment')

    def test_returns_gtk_canonical_spelling(self):
        value = canonicalize_accelerator('<Control>S')
        self._require_gtk(value)
        self.assertEqual(value, '<Control>s')

        self._require_gtk(canonicalize_accelerator('<Alt><Shift>e'))
        self.assertEqual(
            canonicalize_accelerator('<Alt><Shift>e'), '<Shift><Alt>e')

    def test_unparsable_keysym_becomes_empty(self):
        # 这两个串能通过修饰键检查，但 GTK 解析失败、永远不会触发。
        for accelerator in ('<Control>/', '<Control>f2',
                            '<Control><Unknown>x'):
            with self.subTest(accelerator=accelerator):
                value = canonicalize_accelerator(accelerator)
                self._require_gtk(value)
                self.assertEqual(value, '')

    def test_empty_shortcut_stays_empty(self):
        self.assertEqual(canonicalize_accelerator(''), '')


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


class ShortcutOwnerRegistryTest(unittest.TestCase):
    '''动作、补全键、片段共用同一份占用登记。'''

    @staticmethod
    def settings(shortcuts=None, preferences=None):
        shortcuts = shortcuts if shortcuts is not None else {}
        preferences = preferences if preferences is not None else {}

        class FakeSettings:
            defaults = {'keyboard_shortcuts': shortcuts}

            def get_value(self, section, item):
                if section == 'preferences':
                    if item not in preferences:
                        raise KeyError(item)
                    return preferences[item]
                if item is None:
                    return shortcuts
                raise KeyError(item)

        return FakeSettings()

    @staticmethod
    def snippet(name='Matrix', shortcut='<Alt><Shift>e'):
        return SimpleNamespace(
            identifier='id-' + name, name=name, shortcut=shortcut)

    def test_snippet_owner_is_found_after_normalizing(self):
        owner = find_shortcut_owner(
            '<Shift><Alt>e', snippet_owners([self.snippet()]))
        self.assertIsNotNone(owner)
        self.assertEqual(owner.kind, SNIPPET)
        self.assertEqual(owner.identifier, 'id-Matrix')
        self.assertEqual(owner.label, 'the snippet “Matrix”')

    def test_registry_covers_actions_completion_and_snippets(self):
        settings = self.settings(
            {'save': '<Control>s'},
            {'autocomplete_accept': 'Return'})
        reserved = dict(collect_reserved_accelerators(
            settings, None, [self.snippet()]))
        self.assertEqual(reserved['<Control>s'], 'another NeoSetzer action')
        self.assertEqual(reserved['Return'], 'the completion popup')
        self.assertEqual(reserved['<Alt><Shift>e'], 'the snippet “Matrix”')

    def test_registry_reports_the_edited_snippet_only_once(self):
        settings = self.settings({}, {})
        reserved = collect_reserved_accelerators(
            settings, None, [self.snippet()], ignore_identifier='id-Matrix')
        self.assertNotIn(
            '<Alt><Shift>e', [accelerator for accelerator, _label in reserved])

    def test_completion_owners_can_use_page_titles(self):
        settings = self.settings(
            {}, {'autocomplete_accept': 'Return'})
        owners = completion_owners(
            settings, label_resolver=lambda key: 'Accept Suggestion')
        self.assertEqual(owners[0].identifier, 'autocomplete_accept')
        self.assertEqual(owners[0].label, 'Accept Suggestion')
        self.assertEqual(owners[0].kind, COMPLETION)

    def test_action_owners_use_the_resolved_title(self):
        settings = self.settings({'save': '<Control>s'})
        owners = action_owners(
            settings, None, label_resolver=lambda name: 'Save')
        save_owner = find_shortcut_owner('<Control>s', owners)
        self.assertEqual(save_owner.kind, ACTION)
        self.assertEqual(save_owner.identifier, 'save')
        self.assertEqual(save_owner.label, 'Save')

    def test_ignore_only_exempts_the_matching_group_and_identifier(self):
        owners = [snippet_owners([self.snippet()])[0],
                  completion_owners(self.settings(
                      {}, {'autocomplete_accept': '<Alt><Shift>e'}))[0]]
        owner = find_shortcut_owner(
            '<Alt><Shift>e', owners,
            ignore_kind=SNIPPET, ignore_identifier='id-Matrix')
        self.assertEqual(owner.kind, COMPLETION)


class PreferencesPagesUseTheRegistryTest(unittest.TestCase):
    '''两个偏好页必须读同一张占用表，而不是各扫各的。'''

    def read(self, path):
        return (ROOT / path).read_text(encoding='utf-8')

    def test_shortcuts_page_checks_cross_source_owners(self):
        source = self.read(
            'setzer/dialogs/preferences/pages/page_shortcuts.py')
        self.assertIn('from setzer.keyboard_shortcuts.reserved_shortcuts import',
                      source)
        self.assertIn('find_cross_source_owner', source)
        self.assertIn('snippet_owners', source)
        self.assertIn('ACTION, self.current_action_name, shortcut', source)
        self.assertIn('COMPLETION, self.current_action_name, shortcut', source)
        self.assertIn('Remove from Snippet', source)

    def test_snippet_page_still_uses_the_same_registry(self):
        source = self.read(
            'setzer/dialogs/preferences/pages/page_snippets.py')
        self.assertIn(
            'from setzer.keyboard_shortcuts.reserved_shortcuts import ', source)
        self.assertIn('find_shortcut_owner', source)
        self.assertIn('action_owners', source)
        self.assertIn('completion_owners', source)
        self.assertIn('snippet_owners', source)