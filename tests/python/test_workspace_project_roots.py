#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''显式 Root 必须按工程隔离，不能在切换到另一个项目后仍编译旧 Root。'''

import ast
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from setzer.document.magic_comments import (
    parse_magic_comments, resolve_root_filename,
)


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/workspace/workspace.py'

METHODS = (
    '_canonical_filename', 'register_project_directory',
    'unregister_project_directory', 'clear_project_directories',
    '_project_directories_list', '_project_directories_changed',
    '_explicit_project_directory', '_restore_project_directories',
    '_rebuild_root_scope_keys', 'invalidate_project_root_cache',
    '_project_configuration_folder', '_root_scope_key',
    '_magic_root_filename_for_document', '_root_match_score',
    '_find_root_for_document', '_explicit_root_for_document',
    '_set_root_state_if_changed', '_apply_active_root_states',
    '_sync_root_documents_for_active', '_restore_root_document_state',
    '_remember_root_document', 'set_one_document_root',
    'set_typst_root_document', '_unset_root_document_of_type',
    'unset_root_document', 'unset_typst_root_document',
    '_remove_root_document', 'get_root_document', 'get_typst_root_document',
    'get_root_for_document', 'get_typst_root_for_document',
    'get_active_document', 'get_root_or_active_latex_document',
    'get_root_or_active_typst_document', 'get_root_or_active_buildable_document',
    '_root_filenames_for_save', '_root_document_filenames',
    '_typst_root_document_filenames', '_session_root_filenames',
    '_open_build_root_if_needed',
)


def load_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    workspace_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'Workspace')
    selected = [
        node for node in workspace_class.body
        if isinstance(node, ast.FunctionDef) and node.name in METHODS]
    missing = set(METHODS) - {node.name for node in selected}
    if missing:
        raise AssertionError('Missing Workspace methods: %r' % sorted(missing))
    namespace = {
        'os': os,
        'ProjectBuildConfiguration': SimpleNamespace(discover=lambda filename: None),
        'MAX_MAGIC_COMMENT_LINES': 50,
        'parse_magic_comments': parse_magic_comments,
        'resolve_root_filename': resolve_root_filename,
    }
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), 'exec'),
         namespace)
    return namespace


class FakeDocument:

    def __init__(self, filename, typst=False, magic_root=None):
        self.filename = filename
        self.typst = typst
        self.magic_root = magic_root
        self.is_root = None
        self.root_is_set = None
        self.source_buffer = SimpleNamespace(
            get_line_count=lambda: 1,
            get_start_iter=lambda: object(),
            get_iter_at_line=lambda line: (None, None),
            get_text=lambda start, end, include_hidden: (
                '% !TEX root = ../paper/main.tex' if magic_root else ''),
        )

    def get_filename(self):
        return self.filename

    def is_latex_document(self):
        return not self.typst

    def is_typst_document(self):
        return self.typst

    def is_buildable_document(self):
        return True

    def set_root_state(self, is_root, root_is_set):
        self.is_root = is_root
        self.root_is_set = root_is_set


class WorkspaceHarness:

    def __init__(self, namespace):
        self.active_document = None
        self.root_document = None
        self.typst_root_document = None
        self._root_documents = {}
        self._typst_root_documents = {}
        self.project_directories = []
        self._project_folder_cache = {}
        self.open_documents = []
        self.open_latex_documents = []
        self.open_typst_documents = []
        self.add_change_code = Mock()
        self.schedule_persistence = Mock()
        self.set_build_log = Mock()
        self.update_preview_visibility = Mock()
        self.distribute_build_diagnostics = Mock()
        for name in METHODS:
            value = namespace[name]
            if isinstance(value, staticmethod):
                value = value.__func__
                setattr(self, name, value)
            else:
                setattr(self, name, value.__get__(self, WorkspaceHarness))

    def add(self, document, active=False):
        self.open_documents.append(document)
        if document.is_typst_document():
            self.open_typst_documents.append(document)
        else:
            self.open_latex_documents.append(document)
        if active:
            self.active_document = document
            self._sync_root_documents_for_active()

    def switch(self, document):
        self.active_document = document
        changed = self._sync_root_documents_for_active()
        if changed:
            self.add_change_code('root_state_change', 'switched')
        return changed


class ProjectRootTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.a = self._document('a/main.tex')
        self.a_child = self._document('a/chapters/one.tex')
        self.b = self._document('b/main.tex')
        self.b_child = self._document('b/chapters/two.tex')
        self.ws = WorkspaceHarness(load_methods())
        for document in (self.a, self.a_child, self.b, self.b_child):
            self.ws.add(document)

    def _document(self, relative, typst=False, magic_root=None):
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('', encoding='utf-8')
        return FakeDocument(str(path), typst=typst, magic_root=magic_root)

    def test_switching_project_restores_its_own_explicit_root(self):
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(self.b_child)
        self.ws.set_one_document_root(self.b)

        self.ws.switch(self.b_child)
        self.assertIs(self.ws.get_root_or_active_latex_document(), self.b)
        self.assertIs(self.ws.get_root_for_document(self.a_child), self.a)

        self.ws.switch(self.a_child)
        self.assertIs(self.ws.get_root_or_active_latex_document(), self.a)
        self.assertIs(self.ws.root_document, self.a)
        self.assertTrue(self.a.is_root)
        self.assertTrue(self.b.is_root)
        self.assertTrue(self.a_child.root_is_set)
        self.assertTrue(self.b_child.root_is_set)

    def test_project_without_root_falls_back_to_its_active_document(self):
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(self.b_child)

        self.assertIsNone(self.ws.root_document)
        self.assertIs(self.ws.get_root_or_active_latex_document(), self.b_child)
        self.assertIs(self.ws.get_root_or_active_latex_document(self.a_child), self.a)
        self.assertFalse(self.b_child.root_is_set)

    def test_unset_only_clears_active_project(self):
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(self.b_child)
        self.ws.set_one_document_root(self.b)

        self.ws.unset_root_document()

        self.assertIsNone(self.ws.root_document)
        self.assertNotIn(('directory', os.path.dirname(self.b.filename)),
                         self.ws._root_documents.values())
        self.assertIs(self.ws.get_root_for_document(self.a_child), self.a)
        self.ws.switch(self.a_child)
        self.assertIs(self.ws.root_document, self.a)

    def test_closing_root_removes_only_that_project(self):
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(self.b_child)
        self.ws.set_one_document_root(self.b)

        self.ws._remove_root_document(self.a)
        self.ws.open_documents.remove(self.a)
        self.ws.open_latex_documents.remove(self.a)

        self.assertIs(self.ws.root_document, self.b)
        self.assertIsNone(self.ws.get_root_for_document(self.a_child))
        self.assertIs(self.ws.get_root_for_document(self.b_child), self.b)

    def test_nested_project_uses_nearest_root(self):
        outer = self._document('outer/main.tex')
        inner = self._document('outer/nested/main.tex')
        chapter = self._document('outer/nested/chapter.tex')
        for document in (outer, inner, chapter):
            self.ws.add(document)
        self.ws.set_one_document_root(outer)
        self.ws.set_one_document_root(inner)

        self.assertIs(self.ws.get_root_for_document(chapter), inner)

    def test_build_configuration_is_a_project_boundary(self):
        outer = self._document('configured/main.tex')
        child = self._document('configured/chapter.tex')
        inner = self._document('configured/nested/main.tex')
        configs = [
            str(self.base / 'configured'),
            str(self.base / 'configured/nested'),
        ]

        def discover(filename):
            matches = [folder for folder in configs
                       if str(filename).startswith(folder + os.sep)]
            return (SimpleNamespace(folder=max(matches, key=len))
                    if matches else None)

        namespace = load_methods()
        namespace['ProjectBuildConfiguration'] = SimpleNamespace(
            discover=discover)
        ws = WorkspaceHarness(namespace)
        for document in (outer, child, inner):
            ws.add(document)
        ws.set_one_document_root(outer)
        ws.set_one_document_root(inner)

        self.assertIs(ws.get_root_for_document(child), outer)
        self.assertIs(ws.get_root_for_document(inner), inner)

    def test_opened_folder_is_the_project_boundary_for_split_layout(self):
        project = self.base / 'split'
        root = self._document('split/src/main.tex')
        child = self._document('split/chapters/one.tex')
        self.ws.project_directories = []
        self.ws.register_project_directory(str(project))
        self.ws.set_one_document_root(root)

        self.assertIs(self.ws.get_root_for_document(child), root)

    def test_opened_subfolder_overrides_parent_build_configuration(self):
        outer = self._document('parent/main.tex')
        inner = self._document('parent/inner/main.tex')
        child = self._document('parent/inner/chapter.tex')
        namespace = load_methods()
        namespace['ProjectBuildConfiguration'] = SimpleNamespace(
            discover=lambda filename: SimpleNamespace(
                folder=str(self.base / 'parent')))
        ws = WorkspaceHarness(namespace)
        for document in (outer, inner, child):
            ws.add(document)
        ws.set_one_document_root(outer)
        ws.register_project_directory(str(self.base / 'parent/inner'))
        ws.set_one_document_root(inner)

        self.assertIs(ws.get_root_for_document(child), inner)
        self.assertIs(ws.get_root_for_document(outer), outer)
        self.assertNotEqual(ws.get_root_for_document(child), outer)

    def test_removing_opened_folder_releases_its_boundary(self):
        project = self.base / 'split'
        root = self._document('split/src/main.tex')
        child = self._document('split/chapters/one.tex')
        self.ws.register_project_directory(str(project))
        self.ws.set_one_document_root(root)
        self.assertIs(self.ws.get_root_for_document(child), root)

        self.ws.unregister_project_directory(str(project))

        self.assertEqual(self.ws.project_directories, [])
        self.assertIsNone(self.ws.get_root_for_document(child))

    def test_removing_unknown_folder_and_clearing_empty_list_are_noops(self):
        self.ws.project_directories = []
        self.ws.schedule_persistence.reset_mock()

        self.ws.unregister_project_directory(str(self.base / 'missing'))
        self.ws.clear_project_directories()

        self.assertEqual(self.ws.project_directories, [])
        self.assertFalse(self.ws.schedule_persistence.called)

    def test_clear_project_folders_removes_all_and_persists(self):
        first = self.base / 'first'
        second = self.base / 'second'
        self.ws.register_project_directory(str(first))
        self.ws.register_project_directory(str(second))
        self.ws.schedule_persistence.reset_mock()

        self.ws.clear_project_directories()

        self.assertEqual(self.ws.project_directories, [])
        self.assertTrue(self.ws.schedule_persistence.called)

    def test_removing_nested_folder_falls_back_to_parent_boundary(self):
        parent_root = self._document('tree/main.tex')
        inner_root = self._document('tree/inner/main.tex')
        chapter = self._document('tree/inner/chapter.tex')
        for document in (parent_root, inner_root, chapter):
            self.ws.add(document)
        self.ws.register_project_directory(str(self.base / 'tree'))
        self.ws.register_project_directory(str(self.base / 'tree/inner'))
        self.ws.set_one_document_root(parent_root)
        self.ws.set_one_document_root(inner_root)
        self.assertIs(self.ws.get_root_for_document(chapter), inner_root)

        self.ws.unregister_project_directory(str(self.base / 'tree/inner'))

        self.assertIs(self.ws.get_root_for_document(chapter), parent_root)

    def test_magic_root_can_locate_root_outside_chapter_directory(self):
        root = self._document('paper/main.tex')
        child = self._document('sections/chapter.tex', magic_root=root.filename)
        ws = WorkspaceHarness(load_methods())
        ws.add(root)
        ws.add(child)
        ws.set_one_document_root(root)

        self.assertIs(ws.get_root_for_document(child), root)

    def test_typst_and_latex_roots_are_independent(self):
        typst_root = self._document('typst/main.typ', typst=True)
        typst_child = self._document('typst/chapter.typ', typst=True)
        self.ws.add(typst_root)
        self.ws.add(typst_child)
        self.ws.switch(typst_child)
        self.ws.set_one_document_root(typst_root)

        self.assertIs(self.ws.get_root_or_active_typst_document(), typst_root)
        self.assertIsNone(self.ws.get_root_or_active_latex_document())
        self.ws.switch(self.a_child)
        self.assertIs(self.ws.get_root_or_active_latex_document(), self.a_child)
        self.assertIs(self.ws.get_typst_root_for_document(typst_child), typst_root)

    def test_save_and_restore_multiple_root_filenames(self):
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(self.b_child)
        self.ws.set_one_document_root(self.b)

        self.assertEqual(
            set(self.ws._root_document_filenames()), {self.a.filename, self.b.filename})
        self.assertEqual(
            self.ws._session_root_filenames(
                {'root_document_filenames': [self.a.filename, self.b.filename]},
                'root_document_filenames', 'root_document_filename'),
            [self.a.filename, self.b.filename])
        self.assertEqual(
            self.ws._session_root_filenames(
                {'root_document_filename': self.a.filename},
                'root_document_filenames', 'root_document_filename'),
            [self.a.filename])

    def test_unnamed_document_does_not_inherit_named_project_root(self):
        untitled = FakeDocument(None)
        self.ws.add(untitled)
        self.ws.switch(self.a_child)
        self.ws.set_one_document_root(self.a)
        self.ws.switch(untitled)

        self.assertIsNone(self.ws.get_root_for_document(untitled))
        self.assertIs(self.ws.get_root_or_active_latex_document(), untitled)

    def test_background_build_opening_magic_root_keeps_current_tab(self):
        current = self.b_child
        trigger = self.a_child
        root = self.a
        self.ws.switch(current)
        self.ws.open_latex_documents.remove(root)
        activated = []

        def open_root(filename):
            self.ws.active_document = root
            activated.append(root)
            return root

        self.ws._attach_latex_toolchain = lambda document: None
        self.ws.open_document_by_filename = open_root
        self.ws.set_active_document = lambda document: activated.append(document)

        result = self.ws._open_build_root_if_needed(root.filename, trigger)

        self.assertIs(result, root)
        self.assertEqual(activated, [root, current])

    def test_unnamed_root_matches_itself_before_it_is_saved(self):
        untitled = FakeDocument(None)
        self.ws.add(untitled, active=True)
        self.ws.set_one_document_root(untitled)

        self.assertIs(self.ws.get_root_for_document(untitled), untitled)
        self.assertIs(self.ws.get_root_or_active_latex_document(), untitled)


if __name__ == '__main__':
    unittest.main()
