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
    'allocate_annotation_number', 'add_document', '_watch_document_state',
    '_unwatch_document_state', '_on_ai_annotations_changed',
    '_schedule_ai_annotation_refresh', '_emit_ai_annotation_refresh',
    '_on_document_content_changed', '_on_document_saved',
    'update_preview_visibility', 'set_one_document_root', 'unset_root_document',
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

    def get_all(self):
        return [{'id': 1}]

    def set_number_allocator(self, allocator):
        self.number_allocator = allocator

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

    def test_numbers_are_monotonic_and_do_not_reset(self):
        harness = WorkspaceHarness()
        self.assertEqual(harness.workspace.allocate_annotation_number(), 1)
        self.assertEqual(harness.workspace.allocate_annotation_number(), 2)
        harness.workspace._next_annotation_number = 9
        self.assertEqual(harness.workspace.allocate_annotation_number(), 9)


class DocumentRegistrationTest(unittest.TestCase):

    def test_add_document_injects_workspace_number_allocator(self):
        harness = WorkspaceHarness()
        harness.workspace.open_documents = []
        harness.workspace.add_document(harness.document)
        self.assertIs(harness.document.ai_annotations.number_allocator,
                      harness.workspace.allocate_annotation_number)
        self.assertIn(harness.document, harness.workspace.open_documents)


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
