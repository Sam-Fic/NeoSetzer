# coding: utf-8

import unittest

from setzer.snippets.placeholders import (
    parse_snippet_body, parse_snippet_body_with_selected_text,
    parse_template_body, unclosed_placeholder_count)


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

        # ``•`` 是源文件语法，零宽，不进文档正文。
        self.assertEqual(parsed.text, '\\begin{env}\n\n\\end{env}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 7, 10), (2, 12, 12), (1, 18, 21)])

    def test_final_cursor_is_a_zero_length_occurrence(self):
        parsed = parse_snippet_body('\\tau$0')

        self.assertEqual(parsed.text, '\\tau')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(0, 4, 4)])

    def test_bullets_become_zero_width_ordered_placeholders(self):
        parsed = parse_snippet_body('a•b•c')

        self.assertEqual(parsed.text, 'abc')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 1, 1), (2, 2, 2)])

    def test_escaped_dollar_is_not_parsed_as_a_placeholder(self):
        parsed = parse_snippet_body('price: \\$5')

        self.assertEqual(parsed.text, 'price: \\$5')
        self.assertEqual(parsed.occurrences, ())

    def test_latex_math_dollars_are_not_placeholders(self):
        parsed = parse_snippet_body('$x$ and $$y$$')

        self.assertEqual(parsed.text, '$x$ and $$y$$')
        self.assertEqual(parsed.occurrences, ())

    def test_math_containing_numbers_is_not_treated_as_a_tabstop(self):
        # ``$1$``、``$2x$`` 是行内公式，不是「``$1`` 占位符 + 一个美元符」。
        # 以前数字被 $n 吃掉，正文变成 ``$``，且没有任何提示。
        for body in ('$1$', '$2x$', '$$1$$', '$12$ 和 $34$', '$1{,}000$',
                     '$1 + 2$'):
            parsed = parse_snippet_body(body)

            self.assertEqual(parsed.text, body, body)
            self.assertEqual(parsed.occurrences, (), body)

    def test_tabstop_next_to_a_closing_dollar_stays_a_tabstop(self):
        # 闭合 ``$`` 后紧跟数字时它自己就是下一个跳转点：``$1$0`` 是
        # 「跳转点 1，然后最终光标」，不是数学 ``$1$`` 加字面 0。
        parsed = parse_snippet_body('$1$0')

        self.assertEqual(parsed.text, '')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 0), (0, 0, 0)])

    def test_unbalanced_braces_keep_bare_tabstops(self):
        # 两个美元符之间的 ``1}{`` 花括号不配平，不可能是公式，因此仍是跳转点。
        parsed = parse_snippet_body('\\frac{$1}{$2}')

        self.assertEqual(parsed.text, '\\frac{}{}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 6, 6), (2, 8, 8)])

    def test_a_tabstop_inside_math_uses_bullet_or_braced_form(self):
        inline = parse_snippet_body('$•$')
        self.assertEqual(inline.text, '$$')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in inline.occurrences],
            [(1, 1, 1)])

        braced = parse_snippet_body('$${1}$')
        self.assertEqual(braced.text, '$$')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in braced.occurrences],
            [(1, 1, 1)])

    def test_a_dollar_does_not_pair_across_lines(self):
        parsed = parse_snippet_body('$1\n$')

        self.assertEqual(parsed.text, '\n$')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 0)])

    def test_template_math_with_a_number_stays_literal(self):
        parsed = parse_template_body('$1$')

        self.assertEqual(parsed.text, '$1$')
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


class NoBulletReachesTheBufferTest(unittest.TestCase):
    r'''``•`` 只活在片段源文件里，解析产物必须是可直接落盘的 LaTeX。

    以前 ``•`` 以字形进入 buffer（``_Placeholder(None, '•')``），保存时
    ``_get_text_for_save`` 原样交出全部文本，于是 ``\frac{•}{•}`` 会被写进
    ``.tex``，pdflatex 报 "Unicode character • not set up for use with LaTeX"。
    零宽化之后解析层就是最后一道闸：两个入口都不能漏出这个字符。
    '''

    TEMPLATES = (
        '\\frac{•}{•}',
        '\\begin{•}\n\t•\n\\end{•}',
        '$ • $',
        '\\left( • \\right)',
        '\\begin{itemize}\n\t\\item •\n\\end{itemize}',
    )

    def test_no_template_body_keeps_the_bullet(self):
        for template in self.TEMPLATES:
            self.assertNotIn('•', parse_template_body(template).text, template)

    def test_no_snippet_body_keeps_the_bullet(self):
        for template in self.TEMPLATES:
            self.assertNotIn('•', parse_snippet_body(template).text, template)

    def test_every_bullet_becomes_a_zero_width_stop(self):
        parsed = parse_template_body('\\frac{•}{•}')

        for occurrence in parsed.occurrences:
            self.assertEqual(occurrence.start, occurrence.end)

    def test_bullet_inside_a_default_value_is_dropped_too(self):
        r'''默认值不是后门：``${1:•}`` 也不能把字形漏进 buffer。

        ``${...}`` 的内容不递归解析，所以零宽化必须在渲染默认值时再做一次。
        漏掉这一步，``•`` 就只剩这一条路能进 buffer（``${1:\frac{•}{•}}``
        这种嵌套默认值同样会被剥净）。
        '''
        cases = {
            '${1:•}': '',
            '${1|•,b|}': '',
            'x${1:a•b}y': 'xaby',
            '${1:\\frac{•}{•}}': '\\frac{}{}',
        }
        for body, expected in cases.items():
            parsed = parse_snippet_body(body)
            self.assertNotIn('•', parsed.text, body)
            self.assertEqual(parsed.text, expected, body)

    def test_bullet_in_a_default_keeps_the_stop_at_zero_width(self):
        parsed = parse_snippet_body('${1:•}')

        self.assertEqual([(o.number, o.start, o.end) for o in parsed.occurrences],
                         [(1, 0, 0)])


class SelectedTextSubstitutionTest(unittest.TestCase):

    def test_selected_text_replaces_every_token(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT} and $SELECTED_TEXT', 'bold')

        self.assertEqual(parsed.text, '\\textbf{bold} and bold')
        self.assertEqual(parsed.occurrences, ())

    def test_missing_selection_collapses_the_token(self):
        # 没有选区时不能把 token 写进 .tex。
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', '')

        self.assertEqual(parsed.text, '\\textbf{}')
        self.assertEqual(parsed.occurrences, ())

    def test_body_without_token_is_untouched(self):
        parsed = parse_snippet_body_with_selected_text('\\tau', 'ignored')

        self.assertEqual(parsed.text, '\\tau')

    def test_body_without_token_still_parses_placeholders(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\frac{$1}{${2:y}}', 'ignored')

        self.assertEqual(parsed.text, '\\frac{}{y}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 6, 6), (2, 8, 9)])

    def test_substituted_dollars_stay_literal(self):
        parsed = parse_snippet_body_with_selected_text(
            '$SELECTED_TEXT $1', '$1$')

        self.assertEqual(parsed.text, '$1$ ')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 4, 4)])

    def test_bare_tabstop_in_selection_is_raw_text(self):
        # 选区里的 $1 不是片段语法：它原样进正文，也不产生占位符。
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', '$1')

        self.assertEqual(parsed.text, '\\textbf{$1}')
        self.assertEqual(parsed.occurrences, ())

    def test_braced_tabstop_in_selection_is_raw_text(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', '${1:default}')

        self.assertEqual(parsed.text, '\\textbf{${1:default}}')
        self.assertEqual(parsed.occurrences, ())

    def test_bullet_in_selection_is_raw_text(self):
        # 选区里的 • 是用户原文，不是零宽跳转点。
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', 'a • b')

        self.assertEqual(parsed.text, '\\textbf{a • b}')
        self.assertEqual(parsed.occurrences, ())

    def test_escaped_dollar_in_selection_is_raw_text(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', '\\$5')

        self.assertEqual(parsed.text, '\\textbf{\\$5}')
        self.assertEqual(parsed.occurrences, ())

    def test_snippet_syntax_outside_selection_still_parses(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT} $1', '$1')

        self.assertEqual(parsed.text, '\\textbf{$1} ')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 12, 12)])

    def test_mirrored_tabstop_does_not_reach_into_selection(self):
        # 选区里的 $1 不应被片段正文的 $1 镜像成同一个占位符。
        parsed = parse_snippet_body_with_selected_text(
            '\\begin{${1:env}}\n$SELECTED_TEXT\n\\end{$1}', '$1')

        self.assertEqual(parsed.text, '\\begin{env}\n$1\n\\end{env}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 7, 10), (1, 20, 23)])

    def test_math_detection_does_not_pair_into_selection(self):
        # 片段正文的孤立 $ 不应与选区里的 $ 拼成数学区间：选区里的 $ 是原文，
        # 正文的 $1 仍按 $n 占位符解析。
        parsed = parse_snippet_body_with_selected_text(
            '$SELECTED_TEXT$1', '$')

        self.assertEqual(parsed.text, '$')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 1, 1)])

    def test_bullet_in_selection_does_not_take_a_tabstop_number(self):
        parsed = parse_snippet_body_with_selected_text(
            '• $SELECTED_TEXT •', '•')

        self.assertEqual(parsed.text, ' • ')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 0), (2, 3, 3)])

    def test_source_transform_does_not_touch_the_selection(self):
        # 缩进 / Tab 换空格只作用于片段正文；选区是已经存在的 buffer 原文。
        calls = []

        def prepare(source):
            calls.append(source)
            return source.replace('\t', '  ')

        parsed = parse_snippet_body_with_selected_text(
            '\\begin{itemize}\n\t\\item $SELECTED_TEXT\n\\end{itemize}',
            'a\tb\nc',
            transform_source=prepare)

        self.assertEqual(
            parsed.text,
            '\\begin{itemize}\n  \\item a\tb\nc\n\\end{itemize}')
        self.assertNotIn('a\tb\nc', calls)
        self.assertEqual(parsed.occurrences, ())

    def test_source_transform_keeps_snippet_placeholders(self):
        parsed = parse_snippet_body_with_selected_text(
            '\\frac{\t$1}{$SELECTED_TEXT}', 'x',
            transform_source=lambda source: source.replace('\t', '  '))

        self.assertEqual(parsed.text, '\\frac{  }{x}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 8, 8)])

    def test_template_source_transform_still_applies(self):
        parsed = parse_template_body(
            '\\frac{\t•}{•}',
            transform_source=lambda source: source.replace('\t', '  '))

        self.assertEqual(parsed.text, '\\frac{  }{}')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 8, 8), (2, 10, 10)])

    def test_selection_is_the_default_of_a_braced_placeholder(self):
        # $SELECTED_TEXT 放在 ${...} 默认值里：外层占位符照常存在，选区作为
        # 默认值原文，不被二次解析。
        parsed = parse_snippet_body_with_selected_text(
            '${1:$SELECTED_TEXT} $1', 'x')

        self.assertEqual(parsed.text, 'x x')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 1), (1, 2, 3)])

    def test_braces_in_selection_do_not_break_the_default(self):
        parsed = parse_snippet_body_with_selected_text(
            '${1:$SELECTED_TEXT}', 'a}b')

        self.assertEqual(parsed.text, 'a}b')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 3)])

    def test_tabstop_syntax_in_selection_stays_raw_inside_a_default(self):
        parsed = parse_snippet_body_with_selected_text(
            '${1:$SELECTED_TEXT}', '$1')

        self.assertEqual(parsed.text, '$1')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 2)])

    def test_bullet_in_selection_stays_raw_inside_a_default(self):
        parsed = parse_snippet_body_with_selected_text(
            '${1:$SELECTED_TEXT}', '•')

        self.assertEqual(parsed.text, '•')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 0, 1)])

    def test_selection_that_looks_like_the_token_is_not_expanded(self):
        # 选区原文本身就是 $SELECTED_TEXT 时，不能再被当作 token 展开。
        parsed = parse_snippet_body_with_selected_text(
            '\\textbf{$SELECTED_TEXT}', '$SELECTED_TEXT')

        self.assertEqual(parsed.text, '\\textbf{$SELECTED_TEXT}')
        self.assertEqual(parsed.occurrences, ())


class UnclosedPlaceholderTest(unittest.TestCase):

    def test_counts_only_unclosed_openings(self):
        cases = {
            '${1:foo': 1,
            '${1:foo}': 0,
            '${1:a} ${2:b': 1,
            '${1:${2:nested}}': 0,
            '\\${literal': 0,
            '$1 $0': 0,
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                self.assertEqual(unclosed_placeholder_count(body), expected)

    def test_non_text_input_is_safe(self):
        self.assertEqual(unclosed_placeholder_count(''), 0)


if __name__ == '__main__':
    unittest.main()