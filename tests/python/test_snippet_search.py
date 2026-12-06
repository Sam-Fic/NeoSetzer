# coding: utf-8

import unittest

from setzer.snippets.snippet_search import search_snippets
from setzer.snippets.user_snippets import UserSnippet


def make_snippet(name, trigger, body=''):
    return UserSnippet(
        identifier='00000000-0000-0000-0000-000000000000',
        name=name,
        trigger=trigger,
        body=body,
        created_at='2026-12-06T00:00:00+00:00',
        updated_at='2026-12-06T00:00:00+00:00')


class SearchSnippetsTest(unittest.TestCase):

    def setUp(self):
        self.items = [
            make_snippet('Environment', 'env', '\\begin{${1:env}}'),
            make_snippet('Greek tau', 'ta', '\\tau'),
            make_snippet('Fraction', 'frac', '\\frac{$1}{$2}'),
        ]

    def test_empty_query_returns_every_snippet(self):
        self.assertEqual(search_snippets(self.items, ''), self.items)

    def test_matches_name_trigger_and_body(self):
        self.assertEqual(
            [snippet.name for snippet in search_snippets(self.items, 'greek')],
            ['Greek tau'])
        self.assertEqual(
            [snippet.name for snippet in search_snippets(self.items, 'fra')],
            ['Fraction'])
        self.assertEqual(
            [snippet.name for snippet in search_snippets(self.items, 'begin')],
            ['Environment'])

    def test_plain_query_prefers_command_trigger_without_backslash(self):
        results = search_snippets(self.items, 'ta')

        self.assertEqual(results[0].name, 'Greek tau')

    def test_all_terms_must_match(self):
        self.assertEqual(search_snippets(self.items, 'greek tau'), [self.items[1]])
        self.assertEqual(search_snippets(self.items, 'greek frac'), [])


if __name__ == '__main__':
    unittest.main()