#!/usr/bin/env python3
# coding: utf-8

import unittest

from setzer.document.autocomplete.environment_templates import (
    begin_argument, environment_name_from_command,
    get_environment_completion_tail, match_environment_tail,
    normalize_environment_name)


class EnvironmentTemplatesTest(unittest.TestCase):

    def test_enumerate_starts_with_an_item_placeholder(self):
        self.assertEqual(
            get_environment_completion_tail('enumerate'),
            '\n\t\\item •\n\\end{enumerate}',
        )

    def test_enumerate_matching_is_case_insensitive(self):
        self.assertEqual(
            get_environment_completion_tail('Enumerate'),
            '\n\t\\item •\n\\end{Enumerate}',
        )

    def test_other_environments_keep_the_generic_placeholder(self):
        self.assertEqual(
            get_environment_completion_tail('figure'),
            '\n\t•\n\\end{figure}',
        )

    def test_normalize_environment_name_strips_placeholder(self):
        self.assertEqual(normalize_environment_name('•figure•'), 'figure')
        self.assertEqual(normalize_environment_name('  figure  '), 'figure')
        self.assertEqual(normalize_environment_name('••'), '')
        self.assertEqual(normalize_environment_name(''), '')


class EnvironmentCommandNameTest(unittest.TestCase):
    r'''begin_argument / environment_name_from_command 的边界行为。'''

    def test_begin_argument_excludes_closing_brace(self):
        # 曾经的 off-by-one：find('}') + 1 会把 '}' 带进环境名。
        self.assertEqual(begin_argument('\\begin{figure}'), 'figure')
        self.assertNotIn('}', begin_argument('\\begin{figure}'))

    def test_begin_argument_of_generic_template(self):
        self.assertEqual(begin_argument('\\begin{•}'), '•')

    def test_regular_environment(self):
        self.assertEqual(environment_name_from_command('\\begin{figure}'), 'figure')

    def test_starred_environment(self):
        self.assertEqual(environment_name_from_command('\\begin{equation*}'), 'equation*')

    def test_generic_template_is_not_an_environment(self):
        self.assertIsNone(environment_name_from_command('\\begin{•}'))

    def test_empty_argument_is_rejected(self):
        self.assertIsNone(environment_name_from_command('\\begin{}'))
        self.assertIsNone(begin_argument('\\begin{}'))

    def test_unterminated_argument_is_rejected(self):
        self.assertIsNone(environment_name_from_command('\\begin{fig'))
        self.assertIsNone(begin_argument('\\begin{fig'))

    def test_non_begin_commands_are_rejected(self):
        self.assertIsNone(environment_name_from_command('\\section{Intro}'))
        self.assertIsNone(environment_name_from_command(''))
        self.assertIsNone(begin_argument('\\section{Intro}'))


class EnvironmentTailMatchTest(unittest.TestCase):
    r'''match_environment_tail 决定 tab()/submit() 是复用已有 \end{} 还是再插一份。

    issue #5：光标后是自动补的尾巴时必须只改环境名，不能重复插入。
    '''

    def assert_body_placeholder(self, text, expected_offset=None):
        match = match_environment_tail(text)
        self.assertIsNotNone(match, f'{text!r} should match an environment tail')
        self.assertEqual(text[match.start(1)], '•')
        if expected_offset is not None:
            self.assertEqual(match.start(1), expected_offset)

    def test_auto_paired_tail(self):
        # text 从 \begin{} 的收尾 '}' 之后开始。
        self.assert_body_placeholder('\n\t•\n\\end{}', 2)

    def test_template_tail_with_placeholder_in_end_braces(self):
        # 经 \begin{•} 模板插入时 end 里会留下 •，group(1) 仍应指向 body 的 •。
        self.assert_body_placeholder('\n\t•\n\\end{•}', 2)

    def test_list_tail_with_item(self):
        self.assert_body_placeholder('\n\t\\item •\n\\end{enumerate}', 8)

    def test_spaces_instead_of_tabs(self):
        self.assert_body_placeholder('\n    •\n\\end{figure}', 5)

    def test_crlf_line_endings(self):
        self.assert_body_placeholder('\r\n\t•\r\n\\end{figure}', 3)

    def test_user_written_body_is_not_a_tail(self):
        self.assertIsNone(match_environment_tail('\n\tSome text\n\\end{figure}'))

    def test_missing_end_is_not_a_tail(self):
        self.assertIsNone(match_environment_tail('}'))
        self.assertIsNone(match_environment_tail(''))
        self.assertIsNone(match_environment_tail('\n\t•\n'))
        self.assertIsNone(match_environment_tail('•}\n\t•\n\\end{}'))


if __name__ == '__main__':
    unittest.main()
