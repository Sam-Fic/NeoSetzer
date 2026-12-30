"""The outline keeps its rows when an edit does not change the headings."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import builtins
builtins._ = getattr(builtins, '_', lambda text: text)

from types import SimpleNamespace

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = Gtk.init_check() and Gdk.Display.get_default() is not None
if gtk_ready:
    Adw.init()


def make_node(document, line, title, offset, children=()):
    return {'item': [document, line, 'text-x-generic-symbolic', title],
            'children': list(children), 'offset': offset, 'block': None}


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class StructureRowsKeptTest(unittest.TestCase):

    def setUp(self):
        from setzer.workspace.sidebar.document_structure_page.structure_viewgtk import StructureSectionView
        self.document = object()
        self.toggled = []
        self.model = SimpleNamespace(
            collapsed=set(), _row_map={}, nodes=[],
            data_provider=SimpleNamespace(document=self.document),
            toggle_node=self.toggled.append)
        self.model.register_row = lambda row, node: self.model._row_map.__setitem__(
            (id(node['item'][0]), node['offset']), row)
        self.view = StructureSectionView(self.model)

    def show(self, shift=0, title='Methods'):
        child = make_node(self.document, 5 + shift, 'Data', 50 + shift)
        self.model.nodes = [
            make_node(self.document, 1, 'Introduction', 10),
            make_node(self.document, 4 + shift, title, 40 + shift, [child])]
        self.view.populate()
        return self.rows()

    def rows(self):
        rows, row = [], self.view.list_box.get_first_child()
        while row is not None:
            rows.append(row)
            row = row.get_next_sibling()
        return rows

    def test_rows_stay_and_follow_the_text(self):
        before = self.show()
        after = self.show(shift=3)
        self.assertEqual(before, after)
        self.assertEqual([row.item_data['item'][1] for row in after], [1, 7, 8])
        self.assertEqual([row.node_offset for row in after], [10, 43, 53])
        self.assertIs(self.model._row_map[(id(self.document), 53)], after[2])
        self.assertEqual(len(self.model._row_map), 3)

    def test_expander_uses_the_new_offset(self):
        self.show()
        row = self.show(shift=3)[1]
        self.view._on_expander_released(None, 1, 0, 0, row)
        self.assertEqual(self.toggled, [43])

    def test_changed_heading_makes_new_rows(self):
        before = self.show()
        after = self.show(title='Results')
        self.assertNotEqual(before, after)
        self.assertEqual(after[1].get_title(), 'Results')

    def test_collapsed_section(self):
        self.model.collapsed = {40}
        before = self.show()
        self.assertEqual(len(before), 2)
        self.assertEqual(self.show(), before)
        # Collapsed sections are kept by offset, so this one is open again.
        self.assertEqual(len(self.show(shift=3)), 3)


if __name__ == '__main__':
    unittest.main()
