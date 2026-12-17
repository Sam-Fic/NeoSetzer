#!/usr/bin/env python3
# coding: utf-8

import unittest

from setzer.document.bibtex.text_utils import (
    GREEK_LETTERS,
    LATIN_ACCENTS,
    SPECIAL_CHARS,
    latex_to_unicode,
    protect_cases,
    unicode_to_latex,
)


class ProtectCasesTest(unittest.TestCase):

    def test_wraps_words_containing_capital_letters(self):
        self.assertEqual(protect_cases('NASA mission'), '{NASA} mission')
        self.assertEqual(protect_cases('LaTeX2e engine'), '{LaTeX2e} engine')

    def test_leaves_lowercase_only_text_unchanged(self):
        self.assertEqual(protect_cases('plain text'), 'plain text')
        self.assertEqual(protect_cases('because of'), 'because of')

    def test_is_idempotent(self):
        once = protect_cases('NASA and LaTeX')
        twice = protect_cases(once)
        self.assertEqual(once, twice)

    def test_does_not_double_wrap_existing_protection(self):
        self.assertEqual(protect_cases('{NASA}'), '{NASA}')
        self.assertEqual(protect_cases('a {NASA} b'), 'a {NASA} b')

    def test_does_not_protect_inside_existing_braces(self):
        # A value that already contains a nested brace should not be
        # re-wrapped, even when the inner text has capitals.
        self.assertEqual(
            protect_cases('{A Nested {NASA} story}'),
            '{A Nested {NASA} story}',
        )

    def test_skips_words_inside_quoted_regions(self):
        # "quoted NASA" should keep the capitals bare: the quotes
        # already protect against BibTeX lowercasing.
        self.assertEqual(protect_cases('"quoted NASA"'), '"quoted NASA"')

    def test_empty_string(self):
        self.assertEqual(protect_cases(''), '')

    def test_leaves_latex_commands_untouched(self):
        self.assertEqual(
            protect_cases('\\LaTeX \\Omega \\Delta'),
            '\\LaTeX \\Omega \\Delta',
        )
        self.assertEqual(
            protect_cases('\\LaTeX NASA'),
            '\\LaTeX {NASA}',
        )

    def test_escaped_backslash_does_not_swallow_following_word(self):
        self.assertEqual(protect_cases('\\\\NASA'), '\\\\{NASA}')

    def test_leaves_catcode_letter_commands_untouched(self):
        self.assertEqual(
            protect_cases('\\makeatletter\\foo@Bar\\makeatother'),
            '\\makeatletter\\foo@Bar\\makeatother',
        )
        self.assertEqual(
            protect_cases('\\ExplSyntaxOn\\cs_if_exist:NTF\\ExplSyntaxOff'),
            '\\ExplSyntaxOn\\cs_if_exist:NTF\\ExplSyntaxOff',
        )

    def test_leaves_comments_untouched(self):
        source = '% TODO: NASA \\alpha _ #1\nNASA'
        self.assertEqual(
            protect_cases(source),
            '% TODO: NASA \\alpha _ #1\n{NASA}',
        )

    def test_skips_verbatim_and_url_content(self):
        self.assertEqual(protect_cases('\\verb|NASA|'), '\\verb|NASA|')
        self.assertEqual(
            protect_cases('\\url{https://NASA.org}'),
            '\\url{https://NASA.org}',
        )


class UnicodeToLatexTest(unittest.TestCase):

    def test_replaces_latin_accents(self):
        self.assertIn(unicode_to_latex('é'), "\\'{e}")
        self.assertIn(unicode_to_latex('ü'), '\\"{u}')
        self.assertIn(unicode_to_latex('ñ'), '\\~{n}')

    def test_replaces_greek_letters(self):
        self.assertEqual(unicode_to_latex('α'), '\\alpha')
        self.assertEqual(unicode_to_latex('Ω'), '\\Omega')

    def test_replaces_special_characters(self):
        self.assertEqual(unicode_to_latex('&'), '\\&')
        self.assertEqual(unicode_to_latex('50%'), '50\\%')
        self.assertEqual(unicode_to_latex('a_b'), 'a\\_b')
        self.assertEqual(unicode_to_latex('a{b'), 'a\\{b')

    def test_passes_through_plain_ascii(self):
        self.assertEqual(unicode_to_latex('Hello world'), 'Hello world')

    def test_handles_mixed_content(self):
        self.assertEqual(
            unicode_to_latex('Café α 50%'),
            "Caf\\'{e} \\alpha 50\\%",
        )

    def test_empty_string(self):
        self.assertEqual(unicode_to_latex(''), '')

    def test_preserves_existing_commands(self):
        self.assertEqual(
            unicode_to_latex('Café and \\alpha'),
            "Caf\\'{e} and \\alpha",
        )
        self.assertEqual(
            unicode_to_latex('\\section{Intro}'),
            '\\section{Intro}',
        )
        self.assertEqual(
            unicode_to_latex('\\section{Café}'),
            "\\section{Caf\\'{e}}",
        )

    def test_preserves_arguments_with_modifiers_and_optional_args(self):
        self.assertEqual(
            unicode_to_latex('\\section*{Intro}'),
            '\\section*{Intro}',
        )
        self.assertEqual(
            unicode_to_latex('\\section[Short]{Long title}'),
            '\\section[Short]{Long title}',
        )
        self.assertEqual(
            unicode_to_latex('\\section {Intro}'),
            '\\section {Intro}',
        )
        self.assertEqual(
            unicode_to_latex('\\documentclass[12pt]{article}'),
            '\\documentclass[12pt]{article}',
        )

    def test_converts_unicode_inside_structured_arguments(self):
        self.assertEqual(
            unicode_to_latex('\\section[Short Café]{Long Café}'),
            "\\section[Short Caf\\'{e}]{Long Caf\\'{e}}",
        )
        self.assertEqual(
            unicode_to_latex('\\textbf{\\emph{Café}}'),
            "\\textbf{\\emph{Caf\\'{e}}}",
        )
        self.assertEqual(
            unicode_to_latex('\\href{https://example.com}{Café}'),
            "\\href{https://example.com}{Caf\\'{e}}",
        )

    def test_preserves_escaped_command_symbols(self):
        self.assertEqual(unicode_to_latex('a \\\\ b'), 'a \\\\ b')
        self.assertEqual(unicode_to_latex('\\'), '\\textbackslash{}')
        self.assertEqual(unicode_to_latex('\\{x\\}'), '\\{x\\}')

    def test_preserves_balanced_grouping_braces(self):
        self.assertEqual(unicode_to_latex('{NASA}'), '{NASA}')
        self.assertEqual(
            unicode_to_latex('Café {NASA}'),
            "Caf\\'{e} {NASA}",
        )
        # Unpaired braces are literal text and still need an escape.
        self.assertEqual(unicode_to_latex('a{b'), 'a\\{b')
        self.assertEqual(unicode_to_latex('a}b'), 'a\\}b')

    def test_preserves_macro_parameter_syntax_in_definitions(self):
        self.assertEqual(
            unicode_to_latex('\\newcommand{\\foo}[1]{#1 Café}'),
            "\\newcommand{\\foo}[1]{#1 Caf\\'{e}}",
        )
        self.assertEqual(
            unicode_to_latex('\\renewcommand\\foo[2][x]{#1-#2 Café}'),
            "\\renewcommand\\foo[2][x]{#1-#2 Caf\\'{e}}",
        )
        self.assertEqual(
            unicode_to_latex('\\NewDocumentCommand{\\foo}{m}{#1 Café}'),
            "\\NewDocumentCommand{\\foo}{m}{#1 Caf\\'{e}}",
        )
        self.assertEqual(
            unicode_to_latex('\\def\\foo#1{#1 Café}'),
            "\\def\\foo#1{#1 Caf\\'{e}}",
        )

    def test_escapes_hash_outside_macro_parameter_syntax(self):
        self.assertEqual(
            unicode_to_latex('issue #1 Café'),
            "issue \\#1 Caf\\'{e}",
        )
        self.assertEqual(
            unicode_to_latex('\\newcommand{\\foo}[1]{price #x}'),
            '\\newcommand{\\foo}[1]{price \\#x}',
        )

    def test_preserves_math_syntax_and_converts_letters(self):
        self.assertEqual(
            unicode_to_latex('$x_1 + y^2 = α$'),
            '$x_1 + y^2 = \\alpha$',
        )
        self.assertEqual(
            unicode_to_latex('$$x_1^2$$'),
            '$$x_1^2$$',
        )
        self.assertEqual(
            unicode_to_latex('\\(x_1 + α\\)'),
            '\\(x_1 + \\alpha\\)',
        )
        self.assertEqual(
            unicode_to_latex('\\[x_1 + α\\]'),
            '\\[x_1 + \\alpha\\]',
        )
        self.assertEqual(
            unicode_to_latex('$5 and \\$10'),
            '\\$5 and \\$10',
        )

    def test_preserves_math_and_alignment_environments(self):
        self.assertEqual(
            unicode_to_latex(
                '\\begin{equation} α_1 + β^2 = γ \\end{equation}'),
            '\\begin{equation} \\alpha_1 + \\beta^2 = \\gamma '
            '\\end{equation}',
        )
        self.assertEqual(
            unicode_to_latex(
                '\\begin{align} a & b \\\\ c & d \\end{align}'),
            '\\begin{align} a & b \\\\ c & d \\end{align}',
        )
        self.assertEqual(
            unicode_to_latex(
                '\\begin{tabular}{cc}Café & b\\\\c & d\\end{tabular}'),
            "\\begin{tabular}{cc}Caf\\'{e} & b\\\\c & d\\end{tabular}",
        )

    def test_preserves_macro_names_under_catcode_switches(self):
        self.assertEqual(
            unicode_to_latex(
                '\\ExplSyntaxOn\\str_if_eq:nnTF{a}{b}{yes}{no}'
                '\\ExplSyntaxOff'),
            '\\ExplSyntaxOn\\str_if_eq:nnTF{a}{b}{yes}{no}'
            '\\ExplSyntaxOff',
        )

    def test_preserves_environment_definition_parameters(self):
        self.assertEqual(
            unicode_to_latex('\\newenvironment{foo}[1]{begin #1}{end #1}'),
            '\\newenvironment{foo}[1]{begin #1}{end #1}',
        )
        self.assertEqual(
            unicode_to_latex('\\renewenvironment*{foo}[1][x]{#1}{#1}'),
            '\\renewenvironment*{foo}[1][x]{#1}{#1}',
        )
        self.assertEqual(
            unicode_to_latex('\\NewDocumentEnvironment{foo}{m}{#1}{#1}'),
            '\\NewDocumentEnvironment{foo}{m}{#1}{#1}',
        )
        self.assertEqual(
            unicode_to_latex('\\def\\foo#1#{#1}'),
            '\\def\\foo#1#{#1}',
        )

    def test_preserves_comments_and_their_braces(self):
        self.assertEqual(
            unicode_to_latex('% TODO: Café _ #1 \\alpha\n\\section{Intro}'),
            '% TODO: Café _ #1 \\alpha\n\\section{Intro}',
        )
        self.assertEqual(
            unicode_to_latex('% }\n{NASA}'),
            '% }\n{NASA}',
        )
        self.assertEqual(unicode_to_latex('%\nCafé'), "%\nCaf\\'{e}")
        self.assertEqual(unicode_to_latex('%'), '%')

    def test_preserves_nested_alignment_environments(self):
        source = (
            '\\begin{tabular}{cc}outer & '
            '\\begin{tabular}{c}inner & x\\end{tabular}'
            ' & tail\\end{tabular}'
        )
        self.assertEqual(unicode_to_latex(source), source)

    def test_deeply_nested_environments_do_not_recurse(self):
        depth = 1100
        source = '\\begin{tabular}{c}' * depth + 'x & y' + '\\end{tabular}' * depth
        self.assertEqual(unicode_to_latex(source), source)

    def test_preserves_verbatim_and_url_material(self):
        self.assertEqual(
            unicode_to_latex('\\verb|Café _ #1|'),
            '\\verb|Café _ #1|',
        )
        self.assertEqual(
            unicode_to_latex('\\verb*+Café _+'),
            '\\verb*+Café _+',
        )
        self.assertEqual(
            unicode_to_latex(
                '\\begin{verbatim}\nCafé _ #1\n\\end{verbatim}'),
            '\\begin{verbatim}\nCafé _ #1\n\\end{verbatim}',
        )
        self.assertEqual(
            unicode_to_latex('\\url{https://x.tw/~a_b}'),
            '\\url{https://x.tw/~a_b}',
        )
        self.assertEqual(
            unicode_to_latex('\\href{https://x.tw/~a_b}{Café}'),
            "\\href{https://x.tw/~a_b}{Caf\\'{e}}",
        )

    def test_latin_table_covers_lower_and_upper_case(self):
        sources = {source for source, _ in LATIN_ACCENTS}
        self.assertIn('é', sources)
        self.assertIn('É', sources)
        self.assertIn('ñ', sources)

    def test_greek_table_covers_lower_and_upper_case(self):
        sources = {source for source, _ in GREEK_LETTERS}
        self.assertIn('α', sources)
        self.assertIn('Ω', sources)
        self.assertIn('π', sources)

    def test_special_table_includes_common_escapes(self):
        targets = {target for _, target in SPECIAL_CHARS}
        self.assertIn('\\&', targets)
        self.assertIn('\\%', targets)
        self.assertIn('\\$', targets)


class LatexToUnicodeTest(unittest.TestCase):

    def test_replaces_accent_commands(self):
        self.assertEqual(latex_to_unicode("\\'{e}"), 'é')
        self.assertEqual(latex_to_unicode('\\"{u}'), 'ü')
        self.assertEqual(latex_to_unicode('\\~{n}'), 'ñ')

    def test_replaces_greek_commands(self):
        self.assertEqual(latex_to_unicode('\\alpha'), 'α')
        self.assertEqual(latex_to_unicode('\\Omega'), 'Ω')

    def test_replaces_special_escapes(self):
        self.assertEqual(latex_to_unicode('\\&'), '&')
        self.assertEqual(latex_to_unicode('50\\%'), '50%')
        self.assertEqual(latex_to_unicode('a\\_b'), 'a_b')

    def test_passes_through_unknown_commands(self):
        self.assertEqual(latex_to_unicode('\\emph{foo}'), '\\emph{foo}')
        self.assertEqual(latex_to_unicode('\\frac{a}{b}'), '\\frac{a}{b}')

    def test_handles_ligatures(self):
        self.assertEqual(latex_to_unicode('\\ss{}'), 'ß')
        self.assertEqual(latex_to_unicode('\\ae{}'), 'æ')
        self.assertEqual(latex_to_unicode('\\OE{}'), 'Œ')

    def test_handles_mixed_content(self):
        self.assertEqual(
            latex_to_unicode("Caf\\'{e} \\alpha 50\\%"),
            'Café α 50%',
        )

    def test_empty_string(self):
        self.assertEqual(latex_to_unicode(''), '')

    def test_replaces_unbraced_accent_commands(self):
        self.assertEqual(latex_to_unicode("\\'e"), 'é')
        self.assertEqual(latex_to_unicode('\\"u'), 'ü')
        self.assertEqual(latex_to_unicode('\\~n'), 'ñ')
        self.assertEqual(latex_to_unicode("Caf\\'e"), 'Café')

    def test_keeps_unknown_unbraced_sequences_verbatim(self):
        self.assertEqual(latex_to_unicode("\\'q"), "\\'q")
        self.assertEqual(latex_to_unicode('\\\\alpha'), '\\\\alpha')

    def test_leaves_comments_untouched(self):
        self.assertEqual(
            latex_to_unicode('% \\alpha \\% _\n\\alpha'),
            '% \\alpha \\% _\nα',
        )

    def test_skips_verbatim_and_url_material(self):
        self.assertEqual(
            latex_to_unicode('\\verb|\\alpha \\%|'),
            '\\verb|\\alpha \\%|',
        )
        self.assertEqual(
            latex_to_unicode('\\url{https://x.tw/\\alpha}'),
            '\\url{https://x.tw/\\alpha}',
        )

    def test_respects_catcode_letter_commands(self):
        self.assertEqual(
            latex_to_unicode('\\makeatletter\\alpha@x\\makeatother'),
            '\\makeatletter\\alpha@x\\makeatother',
        )
        self.assertEqual(
            latex_to_unicode('\\ExplSyntaxOn\\alpha_beta\\ExplSyntaxOff'),
            '\\ExplSyntaxOn\\alpha_beta\\ExplSyntaxOff',
        )


class RoundtripTest(unittest.TestCase):

    def test_roundtrip_is_stable(self):
        samples = [
            'Hello é',
            'Café Français',
            'α β γ',
            'Über naïve',
            '50% off',
            'a_b',
            'a{b}c',
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                forward = unicode_to_latex(sample)
                back = latex_to_unicode(forward)
                self.assertEqual(
                    back, sample,
                    msg=f'forward={forward!r} back={back!r}',
                )

    def test_roundtrip_for_brace_protected_text(self):
        # Once a word is brace-protected, the unicode form roundtrips
        # back to the protected form, never the bare lowercase.
        protected = protect_cases('NASA LaTeX')
        self.assertIn('{NASA}', protected)
        # The protected form survives both directions.
        self.assertEqual(latex_to_unicode(protected), protected)
        # Forward to LaTeX leaves the braces intact (no special chars
        # in the body), so the inverse also leaves them.
        forward = unicode_to_latex(protected)
        self.assertEqual(forward, protected)
        self.assertEqual(latex_to_unicode(forward), protected)


if __name__ == '__main__':
    unittest.main()
