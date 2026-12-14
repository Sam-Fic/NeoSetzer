# coding: utf-8

import unittest

from setzer.snippets.importers import parse_import


class NativeImportTest(unittest.TestCase):

    def test_reads_neosetzer_export(self):
        result = parse_import('''{
          "format": "neosetzer-snippets",
          "version": 1,
          "snippets": [
            {"name": "Tau", "trigger": "ta", "body": "\\\\tau", "shortcut": "<Shift><Alt>t"}
          ]
        }''', 'backup.json')

        self.assertEqual(result.errors, ())
        self.assertEqual(result.snippets[0].trigger, 'ta')
        self.assertEqual(result.snippets[0].shortcut, '<Shift><Alt>t')


class GummiImportTest(unittest.TestCase):

    def test_reads_gummi_entries_with_tab_indented_bodies(self):
        text = (
            '# Gummi snippets\n'
            'snippet ta,<Shift><Alt>t,tau\n'
            '\t\\\\tau\n'
            'snippet env,,Environment\n'
            '\t\\\\begin{${1:env}}\n'
            '\t\t$0\n'
            '\t\\\\end{$1}\n')

        result = parse_import(text, 'snippets.cfg')

        self.assertEqual(result.errors, ())
        self.assertEqual([snippet.trigger for snippet in result.snippets], ['ta', 'env'])
        self.assertEqual(result.snippets[0].shortcut, '<Shift><Alt>t')
        self.assertEqual(
            result.snippets[1].body,
            '\\\\begin{${1:env}}\n\t$0\n\\\\end{$1}')


class SnipMateImportTest(unittest.TestCase):

    def test_reads_snipmate_snippets(self):
        text = (
            'snippet ta "Greek tau"\n'
            '\\\\tau\n'
            'endsnippet\n'
            '\n'
            'snippet env "Environment" b\n'
            '\\\\begin{${1:env}}\n'
            '\t$0\n'
            '\\\\end{$1}\n'
            'endsnippet\n')

        result = parse_import(text, 'latex.snippets')

        self.assertEqual(result.errors, ())
        self.assertEqual([snippet.trigger for snippet in result.snippets], ['ta', 'env'])
        self.assertEqual(result.snippets[0].name, 'Greek tau')
        self.assertIn('${1:env}', result.snippets[1].body)

    def test_skips_global_blocks(self):
        text = (
            'global !p\n'
            'def hello():\n'
            '    return "hello"\n'
            'endglobal\n'
            'snippet hi "Hello"\n'
            'hello\n'
            'endsnippet\n')

        result = parse_import(text, 'x.snippets')

        self.assertEqual([snippet.trigger for snippet in result.snippets], ['hi'])


class VSCodeImportTest(unittest.TestCase):

    def test_expands_each_prefix(self):
        text = '''{
          "environment": {
            "prefix": ["env", "begin"],
            "body": ["\\\\begin{${1:env}}", "\\t$0", "\\\\end{$1}"],
            "description": "Environment"
          }
        }'''

        result = parse_import(text, 'latex.code-snippets')

        self.assertEqual(result.errors, ())
        self.assertEqual([snippet.trigger for snippet in result.snippets], ['env', 'begin'])
        self.assertEqual(result.snippets[0].name, 'Environment')
        self.assertEqual(
            result.snippets[0].body, '\\begin{${1:env}}\n\t$0\n\\end{$1}')

    def test_accepts_jsonc_comments(self):
        text = '''{
          // A VS Code snippet file may contain comments.
          "tau": {
            "prefix": "ta",
            "body": "\\\\tau", // keep this comment out of the string
          }
        }'''

        result = parse_import(text, 'latex.code-snippets')

        self.assertEqual(result.errors, ())
        self.assertEqual(result.snippets[0].trigger, 'ta')
        self.assertEqual(result.snippets[0].body, '\\tau')


class RaycastImportTest(unittest.TestCase):

    def test_reads_name_keyword_and_text(self):
        text = '''[
          {"name": "Greek tau", "keyword": "ta", "text": "\\\\tau"}
        ]'''

        result = parse_import(text, 'raycast.json')

        self.assertEqual(result.errors, ())
        self.assertEqual(result.snippets[0].name, 'Greek tau')
        self.assertEqual(result.snippets[0].trigger, 'ta')
        self.assertEqual(result.snippets[0].body, '\\tau')


class YasnippetImportTest(unittest.TestCase):

    def test_reads_key_and_name(self):
        text = (
            '# -*- mode: snippet -*-\n'
            '# name: Greek tau\n'
            '# key: ta\n'
            '# --\n'
            '\\tau\n')

        result = parse_import(text, 'ta.yasnippet')

        self.assertEqual(result.errors, ())
        self.assertEqual(result.snippets[0].name, 'Greek tau')
        self.assertEqual(result.snippets[0].trigger, 'ta')
        self.assertEqual(result.snippets[0].body, '\\tau')


class ImportWarningTest(unittest.TestCase):

    def test_vscode_variables_are_reported_but_still_imported(self):
        result = parse_import('''{
          "file": {"prefix": "fn", "body": "% $TM_FILENAME\\n$0"}
        }''', 'pack.code-snippets')

        self.assertEqual(len(result.snippets), 1)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn('$TM_FILENAME', result.warnings[0])

    def test_latex_escaped_dollar_is_not_a_variable(self):
        result = parse_import('''{
          "price": {"prefix": "pr", "body": "\\\\$TM is literal"}
        }''', 'pack.code-snippets')

        self.assertEqual(result.warnings, ())

    def test_selected_text_token_is_not_reported(self):
        result = parse_import('''{
          "wrap": {"prefix": "wr", "body": "\\\\textbf{$SELECTED_TEXT}"}
        }''', 'pack.code-snippets')

        self.assertEqual(result.warnings, ())

    def test_nested_placeholder_and_dynamic_interpolation_are_reported(self):
        nested = parse_import('''{
          "n": {"prefix": "nn", "body": "${1:${2:inner}}"}
        }''', 'x.code-snippets')
        dynamic = parse_import(
            'snippet dy "Dynamic"\n`!p snip.rv = "x"\nendsnippet\n',
            'x.snippets')

        self.assertEqual(len(nested.warnings), 1)
        self.assertIn('nested placeholder', nested.warnings[0])
        self.assertEqual(len(dynamic.warnings), 1)
        self.assertIn('dynamic interpolation', dynamic.warnings[0])


class DetectionTest(unittest.TestCase):

    def test_rejects_unknown_text(self):
        result = parse_import('plain text without snippet metadata', 'notes.txt')

        self.assertEqual(result.snippets, ())
        self.assertEqual(len(result.errors), 1)

    def test_invalid_json_is_reported(self):
        result = parse_import('{not json', 'broken.json')

        self.assertEqual(result.snippets, ())
        self.assertEqual(len(result.errors), 1)


if __name__ == '__main__':
    unittest.main()