#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''最近文档历史跨重启存活的回归测试。

覆盖三条曾经断掉/易断的链路：

1. ``on_startup='empty'`` 走 ``populate_recent_from_disk``，不恢复文档也要
   恢复历史；
2. 历史先于文档恢复落位，单个文档恢复失败不会把历史一起带走；
3. 本次进程还没读回历史时保存，不能拿内存里的空列表覆盖磁盘。

Workspace 会 import 整条 GTK 应用图，而这里只需要持久化相关方法。测试按
``test_workspace_realtime_persistence.py`` 的做法，从生产源码 AST 里取出这些
方法执行，断言直接钉在生产实现上，且不需要显示环境。
'''

import ast
import json
import os
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import Mock

from setzer.helpers import persistence


WORKSPACE_SOURCE = (
    Path(__file__).resolve().parents[2] / 'setzer' / 'workspace' / 'workspace.py'
)

_METHOD_NAMES = (
    '_update_recently_opened',
    'update_recently_opened_document',
    'remove_recently_opened_document',
    'clear_recently_opened_documents',
    '_load_workspace_data',
    '_restore_recent_entries',
    'populate_recent_from_disk',
    '_recent_data_for_save',
    '_root_document_filenames',
    '_typst_root_document_filenames',
    '_root_filenames_for_save',
    'save_to_disk',
)


def _workspace_members(*names):
    tree = ast.parse(WORKSPACE_SOURCE.read_text(encoding='utf-8'))
    workspace = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'Workspace'
    )
    selected = [
        node for node in workspace.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    ]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('Workspace methods missing from production source: ' + repr(missing))
    module = ast.Module(body=selected, type_ignores=[])
    # 只注入 gi-free 依赖：抽出方法在调用时按名字解引用这些全局。
    namespace = {
        'os': os,
        'time': time,
        'load_json': persistence.load_json,
        'save_json': persistence.save_json,
        'migrate_pickle_to_json': persistence.migrate_pickle_to_json,
        '_': lambda text: text,
    }
    exec(compile(ast.fix_missing_locations(module), str(WORKSPACE_SOURCE), 'exec'), namespace)
    return {name: namespace[name] for name in names}


_METHODS = _workspace_members(*_METHOD_NAMES)


class RecentDocumentsHarness:
    pass


for _name, _method in _METHODS.items():
    setattr(RecentDocumentsHarness, _name, _method)


class TestRecentDocumentsPersistence(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.pathname = self.directory.name
        self.json_path = os.path.join(self.pathname, 'workspace.json')

        self.workspace = RecentDocumentsHarness()
        self.workspace.pathname = self.pathname
        self.workspace.recently_opened_documents = dict()
        self.workspace.pinned_recent_documents = set()
        self.workspace._recent_loaded = False
        self.workspace.active_document = None
        self.workspace.root_document = None
        self.workspace.typst_root_document = None
        self.workspace.open_documents = []
        self.workspace._root_documents = {}
        self.workspace._typst_root_documents = {}
        self.workspace.project_directories = []
        self.workspace.add_change_code = Mock()
        self.workspace.schedule_persistence = Mock()
        self.workspace._cancel_scheduled_persistence = Mock()
        self.workspace._collect_open_documents_data = Mock(return_value=({}, {}))

    def _make_document(self, name='paper.tex'):
        filename = os.path.join(self.pathname, name)
        with open(filename, 'w', encoding='utf-8') as file:
            file.write('\\documentclass{article}\n')
        return filename

    def _write_workspace(self, documents, pinned=None):
        with open(self.json_path, 'w', encoding='utf-8') as file:
            json.dump({
                'open_documents': {},
                'untitled_documents': {},
                'recently_opened_documents': documents,
                'pinned_recent_documents': list(pinned or []),
            }, file)

    def _read_workspace(self):
        with open(self.json_path, 'r', encoding='utf-8') as file:
            return json.load(file)

    def test_blank_workspace_startup_still_restores_history(self):
        filename = self._make_document()
        self._write_workspace({filename: {'filename': filename, 'date': 1234.5}}, [filename])

        self.workspace.populate_recent_from_disk()

        self.assertEqual(
            self.workspace.recently_opened_documents[filename],
            {'filename': filename, 'date': 1234.5},
        )
        self.assertEqual(self.workspace.pinned_recent_documents, {filename})
        self.workspace.add_change_code.assert_called_once_with(
            'update_recently_opened_documents', self.workspace.recently_opened_documents)

    def test_restoring_history_is_idempotent(self):
        filename = self._make_document()
        self._write_workspace({filename: {'filename': filename, 'date': 1.0}})

        self.workspace.populate_recent_from_disk()
        self.workspace.recently_opened_documents.clear()
        self.workspace.populate_recent_from_disk()

        self.assertEqual(self.workspace.recently_opened_documents, {})
        self.workspace.schedule_persistence.assert_not_called()

    def test_unavailable_entries_keep_history_and_pin_across_restart(self):
        gone = os.path.join(self.pathname, 'offline', 'gone.tex')
        self._write_workspace(
            {gone: {'filename': gone, 'date': 2.0}}, [gone])

        self.workspace.populate_recent_from_disk()

        self.assertEqual(
            self.workspace.recently_opened_documents[gone],
            {'filename': gone, 'date': 2.0},
        )
        self.assertEqual(self.workspace.pinned_recent_documents, {gone})
        self.assertTrue(self.workspace.save_to_disk())
        saved = self._read_workspace()
        self.assertIn(gone, saved['recently_opened_documents'])
        self.assertEqual(saved['pinned_recent_documents'], [gone])

    def test_untitled_document_is_not_added_to_history(self):
        self.workspace.update_recently_opened_document(None)
        self.workspace.update_recently_opened_document('')

        self.assertEqual(self.workspace.recently_opened_documents, {})
        self.workspace.add_change_code.assert_not_called()
        self.workspace.schedule_persistence.assert_not_called()

    def test_refreshing_unavailable_entry_keeps_history(self):
        gone = os.path.join(self.pathname, 'gone.tex')
        self.workspace.recently_opened_documents[gone] = {
            'filename': gone, 'date': 1.0}
        self.workspace.pinned_recent_documents = {gone}

        self.workspace.update_recently_opened_document(gone, date=2.0)

        self.assertEqual(
            self.workspace.recently_opened_documents[gone],
            {'filename': gone, 'date': 2.0},
        )
        self.assertEqual(self.workspace.pinned_recent_documents, {gone})

    def test_explicit_removal_and_clear_also_drop_pins(self):
        gone = os.path.join(self.pathname, 'gone.tex')
        other = os.path.join(self.pathname, 'other.tex')
        self.workspace.recently_opened_documents = {
            filename: {'filename': filename, 'date': 1.0}
            for filename in (gone, other)
        }
        self.workspace.pinned_recent_documents = {gone, other}

        self.workspace.remove_recently_opened_document(gone)
        self.assertNotIn(gone, self.workspace.recently_opened_documents)
        self.assertNotIn(gone, self.workspace.pinned_recent_documents)

        self.workspace.clear_recently_opened_documents()
        self.assertEqual(self.workspace.recently_opened_documents, {})
        self.assertEqual(self.workspace.pinned_recent_documents, set())

    def test_capacity_evicts_oldest_unpinned_entry(self):
        pinned = self._make_document('pinned.tex')
        self.workspace.pinned_recent_documents = {pinned}
        self.workspace.recently_opened_documents[pinned] = {
            'filename': pinned, 'date': -1.0}
        for index in range(49):
            filename = self._make_document('doc-{:02d}.tex'.format(index))
            self.workspace.recently_opened_documents[filename] = {
                'filename': filename, 'date': float(index)}
        oldest = min(
            (filename for filename in self.workspace.recently_opened_documents
             if filename != pinned),
            key=lambda filename: self.workspace.recently_opened_documents[filename]['date'])
        new_filename = self._make_document('new.tex')

        self.workspace.update_recently_opened_document(new_filename, date=100.0)

        self.assertIn(pinned, self.workspace.recently_opened_documents)
        self.assertNotIn(oldest, self.workspace.recently_opened_documents)
        self.assertIn(new_filename, self.workspace.recently_opened_documents)

    def test_reopening_existing_entry_at_capacity_does_not_evict_another(self):
        files = [self._make_document('doc-{:02d}.tex'.format(index))
                 for index in range(50)]
        for index, filename in enumerate(files):
            self.workspace.recently_opened_documents[filename] = {
                'filename': filename, 'date': float(index)}

        self.workspace.update_recently_opened_document(files[0], date=100.0)

        self.assertEqual(set(self.workspace.recently_opened_documents), set(files))
        self.assertEqual(
            self.workspace.recently_opened_documents[files[0]]['date'], 100.0)

    def test_restore_reads_pins_before_capacity_eviction(self):
        documents = {}
        pinned = self._make_document('pinned.tex')
        documents[pinned] = {'filename': pinned, 'date': -1.0}
        for index in range(50):
            filename = self._make_document('doc-{:02d}.tex'.format(index))
            documents[filename] = {'filename': filename, 'date': float(index)}
        self._write_workspace(documents, [pinned])

        self.workspace.populate_recent_from_disk()

        self.assertIn(pinned, self.workspace.recently_opened_documents)
        self.assertIn(pinned, self.workspace.pinned_recent_documents)

    def test_saving_before_history_is_loaded_keeps_the_disk_copy(self):
        filename = self._make_document()
        self._write_workspace({filename: {'filename': filename, 'date': 99.0}})

        self.assertTrue(self.workspace.save_to_disk())

        saved = self._read_workspace()
        self.assertEqual(
            saved['recently_opened_documents'],
            {filename: {'filename': filename, 'date': 99.0}},
        )

    def test_saving_after_history_is_loaded_writes_memory_state(self):
        filename = self._make_document()
        self._write_workspace({filename: {'filename': filename, 'date': 99.0}})
        self.workspace._recent_loaded = True

        self.assertTrue(self.workspace.save_to_disk())

        self.assertEqual(self._read_workspace()['recently_opened_documents'], {})

    def test_saving_with_fresh_history_writes_memory_state(self):
        filename = self._make_document()
        self.workspace.recently_opened_documents = {
            filename: {'filename': filename, 'date': 7.0},
        }

        self.assertTrue(self.workspace.save_to_disk())

        self.assertEqual(
            self._read_workspace()['recently_opened_documents'],
            {filename: {'filename': filename, 'date': 7.0}},
        )


if __name__ == '__main__':
    unittest.main()
