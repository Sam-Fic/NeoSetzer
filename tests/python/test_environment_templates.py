#!/usr/bin/env python3
# coding: utf-8

import unittest

from setzer.document.autocomplete.environment_templates import (
    begin_argument, environment_name_from_command,
    get_environment_arguments, get_environment_completion_tail,
    get_environment_source, get_environment_snippet_body,
    is_generic_environment_name, match_environment_tail,
    normalize_environment_name, parse_environment_command,
    required_arguments_update)
from setzer.snippets.placeholders import parse_snippet_body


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


class EnvironmentArgumentsTest(unittest.TestCase):
    r'''必填参数随环境插入并成为 Tab 停靠点；可选参数故意不插。

    可选参数（figure 的 [htbp]、minipage 的 [pos]）插进来就是一个空 [] 或
    跳过时残留的 •，用户还得自己删——比不插更烦。
    '''

    def test_argumentless_environments_insert_nothing(self):
        for name in ('equation', 'figure', 'align', 'enumerate', 'tikzpicture'):
            self.assertEqual(get_environment_arguments(name), '')

    def test_required_arguments_are_inserted(self):
        self.assertEqual(get_environment_arguments('array'), '{•}')
        self.assertEqual(get_environment_arguments('tabular'), '{•}')
        self.assertEqual(get_environment_arguments('thebibliography'), '{•}')

    def test_arguments_without_a_static_proposal_are_covered_too(self):
        # letter / subfigure 在静态库里没有带参变体，靠这张表补必填参数。
        self.assertEqual(get_environment_arguments('letter'), '{•}')
        self.assertEqual(get_environment_arguments('subfigure'), '{•}')

    def test_two_required_arguments_keep_their_order(self):
        # tabularx / tabular* / tabulary：{宽度}{列格式}；wrapfigure：{位置}{宽度}
        for name in ('tabularx', 'tabular*', 'tabulary', 'wrapfigure'):
            self.assertEqual(get_environment_arguments(name), '{•}{•}')

    def test_lookup_is_case_insensitive_and_ignores_placeholders(self):
        self.assertEqual(get_environment_arguments('Minipage'), '{•}')
        self.assertEqual(get_environment_arguments('•tabular•'), '{•}')

    def test_source_is_begin_arguments_body_and_end(self):
        self.assertEqual(get_environment_source('tabularx'),
                         '\\begin{tabularx}{•}{•}\n\t•\n\\end{tabularx}')

    def test_source_of_a_list_environment_keeps_the_item(self):
        self.assertEqual(get_environment_source('enumerate'),
                         '\\begin{enumerate}\n\t\\item •\n\\end{enumerate}')

    def test_every_list_environment_gets_an_item(self):
        r'''itemize / description 同样不能没有 \item，否则直接编译失败。'''
        for name in ('itemize', 'description'):
            self.assertEqual(
                get_environment_source(name),
                '\\begin{' + name + '}\n\t\\item •\n\\end{' + name + '}',
            )

    def test_generic_template_has_no_arguments(self):
        self.assertEqual(get_environment_source('•'),
                         '\\begin{•}\n\t•\n\\end{•}')


class EnvironmentCommandParseTest(unittest.TestCase):
    r'''parse_environment_command：把静态提案拆成 (名, 参数串, 正文前缀)。

    参数组不止 ``[]`` 与 ``{}``。静态库里 beamer 的 overlay 用 ``<2->``、
    picture 用 ``(w,h)``；漏掉一种形状，提案自带的参数就会被当成正文前缀
    塞进正文行，插入结果变成
    ``\begin{picture}\n\t(•,•) •\n\end{picture}``，源码直接编不过。
    '''

    def test_bracket_and_brace_groups(self):
        self.assertEqual(parse_environment_command('\\begin{array}[•]{•}'),
                         ('array', '[•]{•}', ''))

    def test_overlay_spec_is_an_argument(self):
        self.assertEqual(parse_environment_command('\\begin{proof}<•><•>'),
                         ('proof', '<•><•>', ''))

    def test_parenthesis_arguments(self):
        self.assertEqual(
            parse_environment_command('\\begin{picture}(•,•)(•,•)'),
            ('picture', '(•,•)(•,•)', ''))

    def test_mixed_shapes_keep_their_order(self):
        self.assertEqual(
            parse_environment_command('\\begin{altenv}<•>{•}{•}{•}{•}<•>'),
            ('altenv', '<•>{•}{•}{•}{•}<•>', ''))

    def test_body_prefix_follows_the_arguments(self):
        self.assertEqual(parse_environment_command('\\begin{itemize}[<•>]\\item'),
                         ('itemize', '[<•>]', '\\item'))

    def test_non_begin_commands_are_rejected(self):
        self.assertIsNone(parse_environment_command('\\section{•}'))
        self.assertIsNone(parse_environment_command('\\begin{}'))


class EnvironmentTailMatchTest(unittest.TestCase):
    r'''match_environment_tail 决定 tab()/submit() 是复用已有 \end{} 还是再插一份。

    issue #5：光标后是自动补的尾巴时必须只改环境名，不能重复插入。

    正文停靠点（源文件里的 ``•``）在 buffer 里是零宽的，所以这里的样本文本
    就在 ``\n\t`` 之后直接换行；group 1 只标记位置，不消费字符。
    '''

    def assert_body_placeholder(self, text, expected_offset=None):
        match = match_environment_tail(text)
        self.assertIsNotNone(match, f'{text!r} should match an environment tail')
        self.assertEqual(match.start(1), match.end(1))
        if expected_offset is not None:
            self.assertEqual(match.start(1), expected_offset)

    def test_auto_paired_tail(self):
        # text 从 \begin{} 的收尾 '}' 之后开始。
        self.assert_body_placeholder('\n\t\n\\end{}', 2)

    def test_template_tail_with_zero_width_name(self):
        # 经 \begin{•} 模板插入时 end 里也只剩零宽停靠点，括号是空的。
        match = match_environment_tail('\n\t\n\\end{}')

        self.assertEqual(match.group(2), '')
        self.assertEqual(match.start(1), 2)

    def test_list_tail_with_item(self):
        self.assert_body_placeholder('\n\t\\item \n\\end{enumerate}', 8)

    def test_spaces_instead_of_tabs(self):
        self.assert_body_placeholder('\n    \n\\end{figure}', 5)

    def test_crlf_line_endings(self):
        self.assert_body_placeholder('\r\n\t\r\n\\end{figure}', 3)

    def test_required_arguments_are_part_of_the_tail(self):
        # 带必填参数的尾巴（tabularx：{宽度}{列格式}）仍算自动补的尾巴，
        # 否则改名时会再插一份 \end。
        self.assert_body_placeholder('{}{}\n\t\n\\end{tabularx}', 6)
        self.assert_body_placeholder('{0.5\\textwidth}\n\t\n\\end{tabularx}', 17)

    def test_end_name_is_captured(self):
        match = match_environment_tail('{}\n\t\n\\end{tabular}')

        self.assertEqual(match.group(2), 'tabular')
        self.assertEqual(match.end(), len('{}\n\t\n\\end{tabular}'))

    def test_overlay_and_parenthesis_arguments_are_part_of_the_tail(self):
        # beamer 的 <2-> 与 picture 的 (w,h) 与 {} 一样算参数组，否则带这类
        # 参数的自动尾巴认不出来，接受提案时会再插一份 \end。
        self.assert_body_placeholder('<2->\n\t\n\\end{proof}', 6)
        self.assert_body_placeholder('()\n\t\n\\end{picture}', 4)

    def test_user_written_body_is_not_a_tail(self):
        self.assertIsNone(match_environment_tail('\n\tSome text\n\\end{figure}'))

    def test_missing_end_is_not_a_tail(self):
        self.assertIsNone(match_environment_tail('}'))
        self.assertIsNone(match_environment_tail(''))
        self.assertIsNone(match_environment_tail('\n\t\n'))
        self.assertIsNone(match_environment_tail('}\n\t\n\\end{}'))


class GenericEnvironmentSnippetBodyTest(unittest.TestCase):
    r'''通用 \begin{•} 的 snippet 语法模板：名字共享 $1，参数/正文顺序编号。'''

    def test_generic_name_is_detected(self):
        self.assertTrue(is_generic_environment_name('•'))
        self.assertTrue(is_generic_environment_name(''))
        self.assertFalse(is_generic_environment_name('figure'))
        self.assertFalse(is_generic_environment_name('•figure•'))

    def test_generic_source_parses_to_mirrored_name_and_body_stop(self):
        parsed = parse_snippet_body(get_environment_snippet_body('•'))

        self.assertEqual(parsed.text, '\\begin{}\n\t\n\\end{}')
        self.assertEqual(
            [(item.number, item.start, item.end)
             for item in parsed.occurrences],
            [(1, 7, 7), (2, 10, 10), (1, 16, 16)])

    def test_bullet_arguments_are_numbered_after_the_name_mirror(self):
        parsed = parse_snippet_body(
            get_environment_snippet_body('•', arguments='{•}{•}'))

        self.assertEqual(parsed.text, '\\begin{}{}{}\n\t\n\\end{}')
        numbers = [item.number for item in parsed.occurrences]
        self.assertEqual(numbers, [1, 2, 3, 4, 1])


class RequiredArgumentsUpdateTest(unittest.TestCase):
    r'''打字路径必填参数幂等同步的纯文本判定（输入为 \begin{name} 之后文本）。'''

    def test_missing_arguments_are_planned_for_tabular(self):
        self.assertEqual(
            required_arguments_update('\n\t\n\\end{tabular}', 'tabular'),
            (0, '{}', [1]))

    def test_two_argument_environment_plans_two_empty_groups(self):
        self.assertEqual(
            required_arguments_update('\n\t\n\\end{tabularx}', 'tabularx'),
            (0, '{}{}', [1, 3]))

    def test_existing_matching_empty_groups_are_a_noop(self):
        self.assertEqual(
            required_arguments_update('{}\n\t\n\\end{tabular}', 'tabular'),
            (2, '{}', [1]))

    def test_partial_argument_growth_appends_only_missing_groups(self):
        self.assertEqual(
            required_arguments_update('{}\n\t\n\\end{tabularx}', 'tabularx'),
            (2, '{}{}', [1, 3]))

    def test_extra_empty_groups_are_removed_when_name_shrinks(self):
        self.assertEqual(
            required_arguments_update('{}\n\t\n\\end{tab}', 'tab'),
            (2, '', []))

    def test_half_typed_name_gets_no_arguments(self):
        for name in ('t', 'ta', 'tab'):
            self.assertEqual(
                required_arguments_update(
                    '\n\t\n\\end{' + name + '}', name),
                (0, '', []))

    def test_user_filled_arguments_are_left_alone(self):
        self.assertIsNone(required_arguments_update(
            '{cc}\n\t\n\\end{tabular}', 'tabular'))
        self.assertIsNone(required_arguments_update(
            '{0.5\\textwidth}{}\n\t\n\\end{tabularx}', 'tabularx'))

    def test_unclosed_or_nested_argument_text_is_left_alone(self):
        self.assertIsNone(required_arguments_update(
            '{cc\n\t\n\\end{tabular}', 'tabular'))
        self.assertIsNone(required_arguments_update(
            '{\\textbf{cc}}\n\t\n\\end{tabular}', 'tabular'))

    def test_non_brace_argument_groups_are_left_alone(self):
        self.assertIsNone(required_arguments_update(
            '[]\n\t\n\\end{tabular}', 'tabular'))

    def test_lookup_is_case_insensitive_and_starred_supported(self):
        self.assertEqual(
            required_arguments_update('\n\t\n\\end{Tabular}', 'Tabular'),
            (0, '{}', [1]))
        self.assertEqual(
            required_arguments_update('{}\n\t\n\\end{tabular*}', 'tabular*'),
            (2, '{}{}', [1, 3]))


if __name__ == '__main__':
    unittest.main()
