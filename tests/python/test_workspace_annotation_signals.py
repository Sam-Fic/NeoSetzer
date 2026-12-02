#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Workspace 批注编号分配与跨文档刷新信号测试。'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/workspace/workspace.py'
METHODS = {
    'allocate_annotation_number', '_compact_annotation_numbers',
    'add_document', '_watch_document_state',
    '_unwatch_document_state', '_on_ai_annotations_changed',
    '_schedule_ai_annotation_refresh', '_emit_ai_annotation_refresh',
    '_on_document_content_changed', '_on_document_saved',
    'update_preview_visibility', 'set_one_document_root', 'unset_root_document',
    'get_annotation_entries',
}


class FakeGLib:

    def __init__(self):
        self.sources = {}
        self.next_id = 1

    def timeout_add(self, delay, callback, *args):
        source_id = self.next_id
        self.next_id += 1
        self.sources[source_id] = (delay, callback, args)
        return source_id

    def source_remove(self, source_id):
        self.sources.pop(source_id, None)
        return True


class FakeSignalTarget:

    def __init__(self):
        self.connections = []
        self.disconnected = []

    def connect(self, signal, callback, *args):
        self.connections.append((signal, callback, args))
        return len(self.connections)

    def disconnect(self, handler_id):
        self.disconnected.append(handler_id)


class FakeModel(FakeSignalTarget):

    def __init__(self):
        super().__init__()
        self.annotations = [{'id': 1, 'sequence': 1, 'number': 1}]

    def get_all(self):
        return self.annotations

    def get_number(self, annotation):
        # 与 AiAnnotations.get_number 同规则：显示编号优先，回退局部 id。
        return annotation.get('number', annotation.get('id'))

    def set_number_allocator(self, allocator):
        self.number_allocator = allocator

    def set_number_compactor(self, compactor):
        self.number_compactor = compactor

    def connect(self, signal, callback):
        self.connections.append((signal, callback, ()))
        return len(self.connections)

    def disconnect(self, signal, callback):
        self.disconnected.append((signal, callback))


class FakeDocument(FakeSignalTarget):

    def __init__(self):
        super().__init__()
        self.source_buffer = FakeSignalTarget()
        self.view = SimpleNamespace(scrolled_window=SimpleNamespace(
            get_vadjustment=lambda: FakeSignalTarget()))
        self.ai_annotations = FakeModel()
        self._untitled_content_saved = True

    def get_filename(self):
        return '/p/main.tex'

    def is_latex_document(self):
        return False


class FakeRenderer:
    def __init__(self):
        self.active = False
    def activate(self):
        self.active = True
    def deactivate(self):
        self.active = False


class FakeAnnotations:
    def __init__(self):
        self.active = False
    def activate(self):
        self.active = True
    def deactivate(self):
        self.active = False


class FakeLatexDocument(FakeDocument):
    def __init__(self):
        super().__init__()
        self.preview = SimpleNamespace(
            page_renderer=FakeRenderer(), annotations=FakeAnnotations())
        self.root_state = None
    def is_latex_document(self):
        return True
    def set_root_state(self, is_root, root_mode):
        self.root_state = (is_root, root_mode)


class WorkspaceHarness:

    def __init__(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'Workspace')
        namespace = {
            'GLib': FakeGLib(),
            'ServiceLocator': SimpleNamespace(get_increment=Mock(return_value=1)),
            'DocumentSettings': SimpleNamespace(load_document_state=Mock()),
            'LaTeXDB': SimpleNamespace(schedule_parse_included_files=Mock()),
        }
        for node in cls.body:
            if isinstance(node, ast.FunctionDef) and node.name in METHODS:
                exec(compile(ast.Module(body=[node], type_ignores=[]),
                             str(SOURCE), 'exec'), namespace)
        self.glib = namespace['GLib']
        self.workspace = type('Workspace', (), {})()
        for name in METHODS:
            setattr(self.workspace, name,
                    namespace[name].__get__(self.workspace, WorkspaceHarness))
        self.document = FakeDocument()
        self.workspace.open_documents = [self.document]
        self.workspace._document_state_handlers = {}
        self.workspace._annotation_models = {}
        self.workspace._annotation_refresh_ids = {}
        self.workspace._next_annotation_number = 1
        self.workspace.ANNOTATION_REFRESH_DELAY_MS = 300
        self.workspace.add_change_code = Mock()
        self.workspace.schedule_persistence = Mock()
        self.workspace.update_recently_opened_document = Mock()
        self.workspace.root_document = None
        self.workspace.active_document = self.document
        self.workspace.open_latex_documents = []
        self.workspace.get_preview_target_document = lambda: (
            self.workspace.root_document
            or (self.workspace.active_document
                if self.workspace.active_document in self.workspace.open_latex_documents
                else None))
        self.workspace.set_build_log = Mock()
        self.workspace.distribute_build_diagnostics = Mock()


class NumberAllocatorTest(unittest.TestCase):

    def test_internal_sequences_are_monotonic(self):
        harness = WorkspaceHarness()
        self.assertEqual(harness.workspace.allocate_annotation_number(), 1)
        self.assertEqual(harness.workspace.allocate_annotation_number(), 2)
        harness.workspace._next_annotation_number = 9
        self.assertEqual(harness.workspace.allocate_annotation_number(), 9)

    def test_display_numbers_are_compacted_across_documents(self):
        harness = WorkspaceHarness()
        other = FakeDocument()
        harness.document.ai_annotations.annotations = [
            {'id': 1, 'sequence': 5, 'number': 5},
            {'id': 2, 'sequence': 2, 'number': 2},
        ]
        other.ai_annotations.annotations = [
            {'id': 1, 'sequence': 9, 'number': 9},
        ]
        harness.workspace.open_documents = [harness.document, other]
        harness.workspace._compact_annotation_numbers()
        self.assertEqual(
            [item['number'] for item in harness.document.ai_annotations.annotations],
            [2, 1])
        self.assertEqual(other.ai_annotations.annotations[0]['number'], 3)
        self.assertEqual(
            [item['sequence'] for item in harness.document.ai_annotations.annotations],
            [5, 2])

    def test_new_annotation_after_clear_displays_as_one(self):
        harness = WorkspaceHarness()
        harness.document.ai_annotations.annotations = []
        harness.workspace._compact_annotation_numbers()
        annotation = {'id': 2, 'sequence': 12, 'number': 12}
        harness.document.ai_annotations.annotations.append(annotation)
        harness.workspace._compact_annotation_numbers()
        self.assertEqual(annotation['number'], 1)
        self.assertEqual(annotation['sequence'], 12)

    def test_deletion_closes_display_gap_without_reusing_internal_sequence(self):
        harness = WorkspaceHarness()
        annotations = [
            {'id': 1, 'sequence': 1, 'number': 1},
            {'id': 2, 'sequence': 2, 'number': 2},
            {'id': 3, 'sequence': 3, 'number': 3},
        ]
        harness.document.ai_annotations.annotations = annotations
        harness.workspace._compact_annotation_numbers()
        annotations.pop(0)
        harness.workspace._annotation_models[harness.document.ai_annotations] = harness.document
        harness.workspace._on_ai_annotations_changed(harness.document.ai_annotations)
        self.assertEqual([item['number'] for item in annotations], [1, 2])
        self.assertEqual([item['sequence'] for item in annotations], [2, 3])


class DocumentRegistrationTest(unittest.TestCase):

    def test_add_document_injects_workspace_number_allocator(self):
        harness = WorkspaceHarness()
        harness.workspace.open_documents = []
        harness.workspace.add_document(harness.document)
        self.assertIs(harness.document.ai_annotations.number_allocator,
                      harness.workspace.allocate_annotation_number)
        self.assertIs(harness.document.ai_annotations.number_compactor,
                      harness.workspace._compact_annotation_numbers)
        self.assertIn(harness.document, harness.workspace.open_documents)


class AnnotationEntryCollectionTest(unittest.TestCase):
    '''get_annotation_entries 是跨文档批注的唯一查询点：侧栏 Send All 与顶栏
    AI 按钮的发送态都读它，所以顺序必须与 AI 页显示一致。'''

    def test_entries_sorted_by_display_number_across_documents(self):
        harness = WorkspaceHarness()
        doc_a = FakeDocument()
        doc_a.get_filename = lambda: '/p/a.tex'
        doc_a.ai_annotations.annotations = [
            {'id': 1, 'number': 2},
            {'id': 2, 'number': 1},
        ]
        doc_b = FakeDocument()
        doc_b.get_filename = lambda: '/p/b.tex'
        doc_b.ai_annotations.annotations = [{'id': 1, 'number': 2}]
        harness.workspace.open_documents = [doc_b, doc_a]

        entries = harness.workspace.get_annotation_entries()

        self.assertEqual([(d.get_filename(), a['id']) for d, a in entries], [
            ('/p/a.tex', 2), ('/p/a.tex', 1), ('/p/b.tex', 1)])

    def test_documents_without_annotation_model_are_skipped(self):
        harness = WorkspaceHarness()
        plain = FakeDocument()
        plain.ai_annotations = None
        harness.document.ai_annotations.annotations = [{'id': 7, 'number': 1}]
        harness.workspace.open_documents = [plain, harness.document]

        entries = harness.workspace.get_annotation_entries()

        self.assertEqual([a['id'] for _d, a in entries], [7])
        self.assertIs(entries[0][0], harness.document)


class AnnotationSignalTest(unittest.TestCase):

    def test_model_change_emits_immediately_and_cancels_edit_debounce(self):
        harness = WorkspaceHarness()
        workspace = harness.workspace
        workspace._watch_document_state(harness.document)
        workspace._on_document_content_changed(
            harness.document.source_buffer, harness.document)
        self.assertEqual(len(harness.glib.sources), 1)
        workspace._on_ai_annotations_changed(harness.document.ai_annotations)
        self.assertEqual(harness.glib.sources, {})
        workspace.add_change_code.assert_called_with(
            'ai_annotations_changed', harness.document)

    def test_edit_debounce_emits_workspace_signal(self):
        harness = WorkspaceHarness()
        workspace = harness.workspace
        workspace._watch_document_state(harness.document)
        workspace._on_document_content_changed(
            harness.document.source_buffer, harness.document)
        source_id = next(iter(harness.glib.sources))
        delay, callback, args = harness.glib.sources[source_id]
        self.assertEqual(delay, 300)
        self.assertFalse(callback(*args))
        workspace.add_change_code.assert_called_with(
            'ai_annotations_changed', harness.document)

    def test_save_emits_immediately_and_cancels_edit_debounce(self):
        harness = WorkspaceHarness()
        workspace = harness.workspace
        workspace._watch_document_state(harness.document)
        workspace._on_document_content_changed(
            harness.document.source_buffer, harness.document)
        self.assertEqual(len(harness.glib.sources), 1)
        workspace._on_document_saved(harness.document)
        self.assertEqual(harness.glib.sources, {})
        workspace.add_change_code.assert_called_with(
            'ai_annotations_changed', harness.document)

    def test_unwatch_disconnects_model_and_removes_pending_timeout(self):
        harness = WorkspaceHarness()
        workspace = harness.workspace
        workspace._watch_document_state(harness.document)
        workspace._on_document_content_changed(
            harness.document.source_buffer, harness.document)
        workspace._unwatch_document_state(harness.document)
        self.assertEqual(harness.glib.sources, {})
        self.assertEqual(workspace._annotation_models, {})
        self.assertTrue(harness.document.ai_annotations.disconnected)
        self.assertIn(1, harness.document.disconnected)


class PreviewVisibilityStateTest(unittest.TestCase):

    def setUp(self):
        self.harness = WorkspaceHarness()
        self.workspace = self.harness.workspace
        self.root = FakeLatexDocument()
        self.child = FakeLatexDocument()
        self.other = FakeLatexDocument()
        self.workspace.open_latex_documents = [self.root, self.child, self.other]
        for document in self.workspace.open_latex_documents:
            document.preview.page_renderer.active = True
            document.preview.annotations.active = True

    def assert_active(self, document, expected):
        self.assertEqual(document.preview.page_renderer.active, expected)
        self.assertEqual(document.preview.annotations.active, expected)

    def test_visibility_converges_every_preview_to_unique_target(self):
        self.workspace.active_document = self.root
        self.workspace.update_preview_visibility(self.child)
        self.assert_active(self.root, True)
        self.assert_active(self.child, False)
        self.assert_active(self.other, False)

    def test_unset_root_stops_old_root_when_active_document_is_child(self):
        self.workspace.root_document = self.root
        self.workspace.active_document = self.child
        self.workspace.unset_root_document()
        self.assertIsNone(self.workspace.root_document)
        self.assert_active(self.root, False)
        self.assert_active(self.child, True)
        self.assert_active(self.other, False)

    def test_no_target_deactivates_all_previews(self):
        self.workspace.active_document = None
        self.workspace.update_preview_visibility()
        for document in self.workspace.open_latex_documents:
            self.assert_active(document, False)

    def test_set_root_updates_visibility_once_after_state_change(self):
        self.workspace.active_document = self.child
        self.workspace.update_preview_visibility = Mock(
            wraps=self.workspace.update_preview_visibility)
        self.workspace.set_one_document_root(self.root)
        self.workspace.update_preview_visibility.assert_called_once_with()
        self.assert_active(self.root, True)
        self.assert_active(self.child, False)
        self.assert_active(self.other, False)


if __name__ == '__main__':
    unittest.main()
