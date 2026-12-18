#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''侧栏书签列表模型（BookmarksSection）的无界面测试。'''

import ast
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest


REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / 'setzer/workspace/sidebar/document_structure_page/bookmarks.py'
Observable = runpy.run_path(str(REPO / 'setzer/helpers/observable.py'))['Observable']


class FakeGLib:
    def __init__(self):
        self.pending = {}
        self.next_id = 0

    def idle_add(self, callback):
        self.next_id += 1
        self.pending[self.next_id] = callback
        return self.next_id

    def source_remove(self, source_id):
        self.pending.pop(source_id, None)

    def drain(self):
        pending, self.pending = self.pending, {}
        for callback in pending.values():
            if callback() is not False:
                raise AssertionError('bookmark refresh idle must be one-shot')


class FakeView:
    def __init__(self, model):
        self.model = model
        self.populate_count = 0

    def populate(self):
        self.populate_count += 1


class FakeBookmarks(Observable):
    def __init__(self, lines):
        super().__init__()
        self.lines = dict(lines)

    def snapshot_anchors(self):
        return [(line, self.lines[line]) for line in sorted(self.lines)]

    def remove_bookmark(self, line):
        self.lines.pop(line, None)
        self.add_change_code('bookmarks_changed')


class FakeBuffer:
    '''模拟真 GtkTextBuffer 的 GObject 语义：connect 返回 handler id，
    disconnect 只接受 id。用 Observable 冒充会让 (signal, callback) 式解绑
    在无界面测试里通过、在应用里抛 TypeError。
    '''

    def __init__(self):
        self.handlers = dict()

    def connect(self, signal_name, callback):
        handler_id = len(self.handlers) + 1
        self.handlers[handler_id] = callback
        return handler_id

    def disconnect(self, handler_id):
        self.handlers.pop(handler_id, None)

    def set_line_text(self, line, text, document):
        document.bookmarks.lines[line] = text
        for callback in list(self.handlers.values()):
            callback(self)


class FakeDocument(Observable):
    def __init__(self, name, lines):
        super().__init__()
        self.name = name
        self.source_buffer = FakeBuffer()
        self.bookmarks = FakeBookmarks(lines)
        self.reveal_calls = []

    def get_displayname(self):
        return self.name

    def reveal_line(self, line, **kwargs):
        self.reveal_calls.append((line, kwargs))


class FakeWorkspace(Observable):
    def __init__(self, document=None):
        super().__init__()
        self.active_document = document

    def get_active_document(self):
        return self.active_document

    def set_active_document(self, document):
        self.active_document = document
        if document is not None:
            self.add_change_code('new_active_document', document)


def load_bookmarks_section():
    glib = FakeGLib()
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'BookmarksSection')
    namespace = {
        'GLib': glib,
        'bookmarks_section_view': SimpleNamespace(BookmarksSectionView=FakeView),
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(SOURCE), 'exec'),
         namespace)
    return namespace['BookmarksSection'], glib


class BookmarksSectionTest(unittest.TestCase):

    def make_section(self, document=None):
        BookmarksSection, glib = load_bookmarks_section()
        workspace = FakeWorkspace(document)
        section = BookmarksSection(workspace)
        return section, workspace, glib

    def test_lists_active_document_bookmarks_and_refreshes_on_changes(self):
        doc = FakeDocument('a.tex', {3: 'target', 0: 'first'})
        section, workspace, glib = self.make_section(doc)
        self.assertEqual([entry[0] for entry in section.bookmarks], [0, 3])
        self.assertEqual(section.bookmarks[1][1], 'target')
        self.assertIs(section.bookmarks[0][2], doc)

        populate_before = section.view.populate_count
        doc.bookmarks.remove_bookmark(3)
        # 书签变化合并到 idle，不在信号回调里同步重建。
        self.assertEqual(section.view.populate_count, populate_before)
        glib.drain()
        self.assertEqual([entry[0] for entry in section.bookmarks], [0])
        self.assertEqual(section.view.populate_count, populate_before + 1)

    def test_line_text_edit_updates_preview(self):
        doc = FakeDocument('a.tex', {1: 'old text'})
        section, workspace, glib = self.make_section(doc)
        doc.source_buffer.set_line_text(1, 'new text', doc)
        glib.drain()
        self.assertEqual(section.bookmarks[0][1], 'new text')

    def test_filename_change_refreshes_document_heading(self):
        doc = FakeDocument('a.tex', {0: 'a'})
        section, workspace, glib = self.make_section(doc)
        before = section.view.populate_count
        doc.name = 'renamed.tex'
        doc.add_change_code('filename_change', 'renamed.tex')
        glib.drain()
        self.assertEqual(section.view.populate_count, before + 1)

    def test_switching_document_rebinds_bookmark_signals(self):
        first = FakeDocument('a.tex', {0: 'a'})
        second = FakeDocument('b.tex', {2: 'b'})
        section, workspace, glib = self.make_section(first)
        workspace.set_active_document(second)
        self.assertEqual([(entry[0], entry[2]) for entry in section.bookmarks],
                         [(2, second)])
        # 旧文档的书签变化不再影响列表。
        first.bookmarks.remove_bookmark(0)
        glib.drain()
        self.assertEqual([(entry[0], entry[2]) for entry in section.bookmarks],
                         [(2, second)])
        second.bookmarks.remove_bookmark(2)
        glib.drain()
        self.assertEqual(section.bookmarks, [])

    def test_switching_document_disconnects_old_buffer_handler(self):
        first = FakeDocument('a.tex', {0: 'a'})
        second = FakeDocument('b.tex', {1: 'b'})
        section, workspace, glib = self.make_section(first)
        workspace.set_active_document(second)
        self.assertEqual(first.source_buffer.handlers, {})
        self.assertEqual(len(second.source_buffer.handlers), 1)

        before = section.view.populate_count
        first.source_buffer.set_line_text(0, 'stale', first)
        glib.drain()
        self.assertEqual(section.view.populate_count, before)

        second.source_buffer.set_line_text(1, 'live', second)
        glib.drain()
        self.assertEqual(section.view.populate_count, before + 1)
        self.assertEqual(section.bookmarks[0][1], 'live')

    def test_last_document_removed_clears_list(self):
        doc = FakeDocument('a.tex', {0: 'a'})
        section, workspace, glib = self.make_section(doc)
        workspace.active_document = None
        workspace.add_change_code('document_removed', doc)
        self.assertEqual(section.bookmarks, [])
        self.assertIsNone(section.document)
        self.assertEqual(doc.source_buffer.handlers, {})

    def test_jump_and_remove_delegate_to_document(self):
        doc = FakeDocument('a.tex', {4: 'target'})
        section, workspace, glib = self.make_section(doc)
        bookmark = section.bookmarks[0]
        section.jump_to_bookmark(bookmark)
        self.assertEqual(doc.reveal_calls,
                         [(4, {'mode': 'context', 'grab_focus': True})])
        section.on_row_activated(SimpleNamespace(item_data=bookmark))
        self.assertEqual(len(doc.reveal_calls), 2)
        section.remove_bookmark(bookmark)
        glib.drain()
        self.assertEqual(doc.bookmarks.lines, {})


if __name__ == '__main__':
    unittest.main()