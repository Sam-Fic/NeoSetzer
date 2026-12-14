# coding: utf-8

import unittest

from setzer.snippets.snippet_expansion import (
    find_trigger_at_cursor, should_expand_on_tab, should_expand_shortcut)
from setzer.snippets.user_snippets import UserSnippet


def make_snippet(trigger, body='body', shortcut=''):
    return UserSnippet(
        identifier='00000000-0000-0000-0000-000000000000',
        name=trigger,
        trigger=trigger,
        body=body,
        created_at='2026-12-06T00:00:00+00:00',
        updated_at='2026-12-06T00:00:00+00:00',
        shortcut=shortcut)


class FindTriggerTest(unittest.TestCase):

    def test_matches_trigger_at_line_start(self):
        match = find_trigger_at_cursor('ta', [make_snippet('ta')])

        self.assertIsNotNone(match)
        self.assertEqual(match.start_index, 0)
        self.assertEqual(match.snippet.trigger, 'ta')

    def test_matches_trigger_after_whitespace_or_open_punctuation(self):
        snippet = make_snippet('ta')

        for line, start in (('type ta', 5), ('(ta', 1), ('[ta', 1), ('{ta', 1), (',ta', 1)):
            with self.subTest(line=line):
                self.assertEqual(find_trigger_at_cursor(line, [snippet]).start_index, start)

    def test_rejects_trigger_inside_a_word(self):
        snippet = make_snippet('ta')

        for line in ('data', 'secta', 'x_ta', 'foo@ta', '2ta'):
            with self.subTest(line=line):
                self.assertIsNone(find_trigger_at_cursor(line, [snippet]))

    def test_cjk_text_counts_as_a_boundary(self):
        snippets = [make_snippet('ta'), make_snippet('\\tau')]

        # CJK 等非拉丁文字不参与拉丁单词构词，中文里直接敲 ta 就该展开。
        for line, start in (('中文ta', 2), ('日本語ta', 3), ('한국어ta', 3)):
            with self.subTest(line=line):
                self.assertEqual(
                    find_trigger_at_cursor(line, snippets).start_index, start)
        self.assertEqual(
            find_trigger_at_cursor('中文\\tau', snippets).snippet.trigger,
            '\\tau')

    def test_accented_latin_letters_still_block(self):
        self.assertIsNone(find_trigger_at_cursor('áta', [make_snippet('ta')]))

    def test_plain_trigger_does_not_hijack_a_command(self):
        self.assertIsNone(find_trigger_at_cursor('\\ta', [make_snippet('ta')]))

    def test_backslash_trigger_matches_as_a_whole(self):
        match = find_trigger_at_cursor('a \\tau', [make_snippet('\\tau')])

        self.assertIsNotNone(match)
        self.assertEqual(match.start_index, 2)

    def test_prefers_longest_trigger(self):
        snippets = [make_snippet('ta'), make_snippet('tau')]

        match = find_trigger_at_cursor('tau', snippets)

        self.assertIsNotNone(match)
        self.assertEqual(match.snippet.trigger, 'tau')
        self.assertEqual(match.start_index, 0)

    def test_trigger_matching_is_case_sensitive(self):
        snippets = [make_snippet('ta'), make_snippet('tau')]

        # LaTeX 里 \pi / \Pi、\tau / \Tau 都能是真实命令，大小写不能折叠。
        self.assertIsNone(find_trigger_at_cursor('TAU', snippets))
        self.assertIsNone(find_trigger_at_cursor('Ta', [make_snippet('ta')]))

    def test_case_variants_are_distinct_triggers(self):
        snippets = [make_snippet('pi', '\\pi'), make_snippet('Pi', '\\Pi')]

        self.assertEqual(find_trigger_at_cursor('pi', snippets).snippet.body, '\\pi')
        self.assertEqual(find_trigger_at_cursor('Pi', snippets).snippet.body, '\\Pi')
        self.assertIsNone(find_trigger_at_cursor('PI', snippets))

    def test_no_match_for_empty_or_too_short_text(self):
        self.assertIsNone(find_trigger_at_cursor('', [make_snippet('ta')]))
        self.assertIsNone(find_trigger_at_cursor('t', [make_snippet('ta')]))


class TabPrecedenceTest(unittest.TestCase):

    def test_expands_when_every_precondition_holds(self):
        self.assertTrue(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True))

    def test_any_blocker_prevents_expansion(self):
        cases = (
            {'enabled': False, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': False, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': True,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': True, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': True, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': False},
        )
        for case in cases:
            with self.subTest(case=case):
                self.assertFalse(should_expand_on_tab(**case))

    def test_ime_composition_blocks_expansion(self):
        self.assertFalse(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True,
            ime_composing=True))

    def test_literal_context_blocks_tab_expansion(self):
        # verbatim / lstlisting 里的 \tau 只是文本；Tab 不能把它展开成模板。
        self.assertFalse(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True,
            in_literal_context=True))

    def test_shortcut_expansion_ignores_autocomplete_and_switch(self):
        self.assertTrue(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=True, multicursor_active=False, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=True, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=False))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=True,
            ime_composing=True))