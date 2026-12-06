# coding: utf-8

import unittest

from setzer.snippets.placeholders import parse_snippet_body


class ParseSnippetBodyTest(unittest.TestCase):

    def test_plain_text_has_no_occurrences(self):
        parsed = parse_snippet_body('\\tau')

        self.assertEqual(parsed.text, '\\tau')
        self.assertEqual(parsed.occurrences, ())

    def test_numbered_placeholders_insert_defaults_and_record_ranges(self):
        parsed = parse_snippet_body('\\frac{$1}{${2:y}}')

        self.assertEqual(parsed.text, '\\frac{}{y}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 6, 6), (2, 8, 9)])

    def test_mirrored_placeholder_uses_the_default_everywhere(self):
        parsed = parse_snippet_body('\\begin{${1:env}}\n•\n\\end{$1}')

        self.assertEqual(parsed.text, '\\begin{env}\n•\n\\end{env}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 7, 10), (2, 12, 13), (1, 19, 22)])

    def test_final_cursor_is_a_zero_length_occurrence(self):
        parsed = parse_snippet_body('\\tau$0')

        self.assertEqual(parsed.text, '\\tau')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(0, 4, 4)])

    def test_legacy_bullets_become_ordered_placeholders(self):
        parsed = parse_snippet_body('a•b•c')

        self.assertEqual(parsed.text, 'a•b•c')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 1, 2), (2, 3, 4)])

    def test_escaped_dollar_is_not_parsed_as_a_placeholder(self):
        parsed = parse_snippet_body('price: \\$5')

        self.assertEqual(parsed.text, 'price: \\$5')
        self.assertEqual(parsed.occurrences, ())

    def test_latex_math_dollars_are_not_placeholders(self):
        parsed = parse_snippet_body('$x$ and $$y$$')

        self.assertEqual(parsed.text, '$x$ and $$y$$')
        self.assertEqual(parsed.occurrences, ())

    def test_malformed_brace_placeholder_stays_literal(self):
        parsed = parse_snippet_body('${oops} and ${1:missing')

        self.assertEqual(parsed.text, '${oops} and ${1:missing')
        self.assertEqual(parsed.occurrences, ())

    def test_choice_placeholder_uses_the_first_value(self):
        parsed = parse_snippet_body('${1|alpha,beta|}')

        self.assertEqual(parsed.text, 'alpha')
        self.assertEqual(parsed.occurrences[0].number, 1)

    def test_default_can_contain_braces_and_colons(self):
        parsed = parse_snippet_body('${1:{a:b}}')

        self.assertEqual(parsed.text, '{a:b}')
        self.assertEqual(parsed.occurrences[0].number, 1)

    def test_empty_body_is_safe(self):
        parsed = parse_snippet_body('')

        self.assertEqual(parsed.text, '')
        self.assertEqual(parsed.occurrences, ())


if __name__ == '__main__':
    unittest.main()