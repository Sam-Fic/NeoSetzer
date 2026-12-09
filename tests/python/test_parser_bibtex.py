#!/usr/bin/env python3
# coding: utf-8

import ast
from pathlib import Path
import unittest
from unittest.mock import Mock

from setzer.document.bibtex.entry_store import BibTeXEntryStore


class _Observable:
    def __init__(self):
        pass


class _FakeGLib:

    def __init__(self):
        self.next_id = 1
        self.timeouts = {}
        self.removed = []

    def timeout_add(self, delay, callback):
        source_id = self.next_id
        self.next_id += 1
        self.timeouts[source_id] = (delay, callback)
        return source_id

    def source_remove(self, source_id):
        self.removed.append(source_id)
        self.timeouts.pop(source_id, None)


def _load_parser_class():
    source_path = Path(__file__).parents[2] / 'setzer/document/parser/parser_bibtex.py'
    tree = ast.parse(source_path.read_text(encoding='utf-8'), filename=str(source_path))
    parser_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ParserBibTeX')
    namespace = {
        'Observable': _Observable,
        'BibTeXEntryStore': BibTeXEntryStore,
        'GLib': FAKE_GLIB,
        '_DEBOUNCE_MS': 200,
    }
    exec(compile(ast.Module(body=[parser_class], type_ignores=[]), str(source_path), 'exec'), namespace)
    return namespace['ParserBibTeX']


FAKE_GLIB = _FakeGLib()
ParserBibTeX = _load_parser_class()


class ParserBibTeXTest(unittest.TestCase):

    def _new_parser(self, text=''):
        parser = object.__new__(ParserBibTeX)
        parser.symbols = {'bibitems': set()}
        parser.text = text
        parser.document = Mock(_is_shutdown=False)
        parser._parse_timer = None
        return parser

    def test_initial_parse_indexes_safe_complex_entries(self):
        parser = self._new_parser()
        text = (
            '@article{nested-key, title = {A {Nested} Title}}\n'
            '@book{second2026, title = "Quoted"}\n'
            '@string{name = "Ignored"}\n'
        )
        parser.initial_parse(text)
        self.assertEqual(parser.text, text)
        self.assertEqual(parser.symbols['bibitems'], {'nested-key', 'second2026'})

    def test_incomplete_entry_does_not_leak_nested_fake_key(self):
        parser = self._new_parser()
        parser.parse_symbols('@article{safe, title = {Safe}}\n@book{unfinished, note = @article{fake, title = {No}}\n')
        self.assertEqual(parser.symbols['bibitems'], {'safe'})

    def test_consecutive_edits_coalesce_full_entry_parsing(self):
        FAKE_GLIB.timeouts.clear()
        FAKE_GLIB.removed.clear()
        parser = self._new_parser()
        parser.parse_symbols = Mock()
        first = Mock()
        first.get_offset.return_value = 0
        inserted = '@article{one,'
        parser.on_text_inserted(Mock(), first, inserted, len(inserted))
        second_text = ' title = {One}}'
        second = Mock()
        second.get_offset.return_value = len(inserted)
        parser.on_text_inserted(Mock(), second, second_text, len(second_text))

        parser.parse_symbols.assert_not_called()
        self.assertEqual(len(FAKE_GLIB.timeouts), 1)
        self.assertEqual(len(FAKE_GLIB.removed), 1)
        source_id = parser._parse_timer
        self.assertIsNotNone(source_id)
        full_text = inserted + second_text
        buffer = parser.document.source_buffer
        buffer.get_text.return_value = full_text

        delay, callback = FAKE_GLIB.timeouts[source_id]
        self.assertEqual(delay, 200)
        self.assertFalse(callback())
        parser.parse_symbols.assert_called_once_with(inserted + second_text)
        self.assertIsNone(parser._parse_timer)


if __name__ == '__main__':
    unittest.main()
