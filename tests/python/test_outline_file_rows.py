#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Files included inside a section are faded in the outline.'''

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from setzer.workspace.sidebar.document_structure_page.structure_viewgtk import StructureSectionView


ROOT = Path(__file__).resolve().parents[2]


SECTION = 'view-list-symbolic'
FILE = 'text-x-generic-symbolic'


def node(offset, icon, title, children=()):
    return {'offset': offset, 'item': [None, offset, icon, title], 'children': list(children)}


class OutlineFileRowsTest(unittest.TestCase):

    def marked_rows(self, nodes):
        rows = []
        view = SimpleNamespace(
            model=SimpleNamespace(collapsed=set(), register_row=Mock()),
            append_row=rows.append,
            make_row=lambda icon, text, *rest: Mock(text=text))
        view.add_nodes = lambda nodes, level: StructureSectionView.add_nodes(view, nodes, level)
        view.add_nodes(nodes, 0)
        marked = [row.text for row in rows
                  if ('structure-file',) in [call.args for call in row.add_css_class.call_args_list]]
        return [row.text for row in rows], marked

    def test_only_files_inside_a_section_are_marked(self):
        rows, marked = self.marked_rows([
            node(1, SECTION, 'Results', [node(2, FILE, '/work/tables/sites.tex')]),
            node(3, SECTION, 'Discussion')])
        self.assertEqual(rows, ['Results', 'sites.tex', 'Discussion'])
        self.assertEqual(marked, ['sites.tex'])

    def test_files_outside_a_section_are_not_marked(self):
        # A main file with one \input for each chapter.
        rows, marked = self.marked_rows([
            node(1, FILE, '/work/chapters/methods.tex'),
            node(2, FILE, '/work/chapters/results.tex')])
        self.assertEqual(rows, ['methods.tex', 'results.tex'])
        self.assertEqual(marked, [])

    def test_style_leaves_the_selected_row_alone(self):
        css = (ROOT / 'data/resources/style_gtk.css').read_text(encoding='utf-8')
        self.assertIn('row.structure-file:not(:selected) label.title', css)


if __name__ == '__main__':
    unittest.main()
