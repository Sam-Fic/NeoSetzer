#!/usr/bin/env python3
# coding: utf-8

'''An undefined citation marks the missing key, not the whole line.'''

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import GtkSource

from setzer.document.build_diagnostics.build_diagnostics import BuildDiagnostics


def undefined(key, line):
    return "Citation `%s' on page 1 undefined on input line %d." % (key, line)


class FakeDocument(object):

    def __init__(self, text):
        self.source_buffer = GtkSource.Buffer()
        self.source_buffer.set_text(text)

    def add_change_code(self, *args):
        pass


class UndefinedCitationTest(unittest.TestCase):

    def marked(self, text, warnings, errors=None, tag='warning_tag'):
        document = FakeDocument(text)
        diagnostics = BuildDiagnostics(document)
        diagnostics.set_diagnostics(errors or {}, warnings)
        self.diagnostics = diagnostics
        buf = document.source_buffer
        tag = getattr(diagnostics, tag)
        parts, current = [], ''
        position = buf.get_start_iter()
        while not position.is_end():
            if position.has_tag(tag):
                current += position.get_char()
            elif current:
                parts.append(current)
                current = ''
            position.forward_char()
        if current:
            parts.append(current)
        return parts

    def test_only_the_key(self):
        self.assertEqual(
            self.marked('Some text \\cite{foo} and more.\nNext',
                        {1: [undefined('foo', 1)]}), ['foo'])
        # The gutter still shows the warning on the line.
        self.assertEqual(self.diagnostics.warning_lines, {1})

    def test_only_the_missing_key_of_a_list(self):
        self.assertEqual(
            self.marked('\\citep[see][p. 2]{good, foo:1 ,foo}',
                        {1: [undefined('foo:1', 1)]}), ['foo:1'])

    def test_two_missing_keys(self):
        self.assertEqual(
            self.marked('\\cite{a1} x \\cite{b2}',
                        {1: [undefined('a1', 1), undefined('b2', 1)]}),
            ['a1', 'b2'])

    def test_same_word_in_the_text_is_not_marked(self):
        self.assertEqual(
            self.marked('foo, says \\cite{foo}, foo.',
                        {1: [undefined('foo', 1)]}), ['foo'])
        self.assertEqual(
            self.marked('foo says \\cite{foo}.', {1: [undefined('foo', 1)]}),
            ['foo'])

    def test_text_before_the_key_does_not_shift_it(self):
        self.assertEqual(
            self.marked('Ærlig 😀 \\cite{nøkkel}', {1: [undefined('nøkkel', 1)]}),
            ['nøkkel'])

    def test_key_above_the_reported_line(self):
        self.assertEqual(
            self.marked('\\footnote{See \\cite{foo}\nfor\nmore.}',
                        {3: [undefined('foo', 3)]}), ['foo'])

    def test_list_over_several_lines(self):
        self.assertEqual(
            self.marked('\\cite{one,\n  foo,\n  two}',
                        {3: [undefined('foo', 3)]}), ['foo'])

    def test_label_with_the_same_name_is_not_marked(self):
        self.assertEqual(
            self.marked('\\label{foo} \\eqref{foo} \\cite{foo}',
                        {1: [undefined('foo', 1)]}), ['foo'])

    def test_biblatex_quotes(self):
        self.assertEqual(
            self.marked('Text \\parencite{foo}', {1: [
                "Citation 'foo' on page 1 undefined on input line 1."]}),
            ['foo'])

    def test_whole_line_when_the_key_is_not_found(self):
        self.assertEqual(
            self.marked('\\mycite here\nNext', {1: [undefined('foo', 1)]}),
            ['\\mycite here'])

    def test_whole_line_for_other_warnings(self):
        self.assertEqual(
            self.marked('Text \\cite{foo}\nNext',
                        {1: [undefined('foo', 1), 'Something else.']}),
            ['Text \\cite{foo}'])

    def test_errors_still_mark_the_whole_line(self):
        self.assertEqual(
            self.marked('Text \\cite{foo}\nNext', {1: [undefined('foo', 1)]},
                        errors={1: ['Undefined control sequence']},
                        tag='error_tag'), ['Text \\cite{foo}'])

    def test_line_outside_the_document(self):
        self.assertEqual(self.marked('Text', {9: [undefined('foo', 9)]}), [])


if __name__ == '__main__':
    unittest.main()
