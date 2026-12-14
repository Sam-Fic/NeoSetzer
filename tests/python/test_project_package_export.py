#!/usr/bin/env python3
# coding: utf-8

import ast
import hashlib
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
import zipfile

from setzer.project.package_export import (
    ProjectPackageExporter, find_unsaved_package_documents)


DIALOG_SOURCE = (
    Path(__file__).resolve().parents[2]
    / 'setzer' / 'dialogs' / 'export_project_package.py'
)


def _load_export_dialog_class():
    '''Execute the real dialog methods without importing GTK.'''
    tree = ast.parse(DIALOG_SOURCE.read_text(encoding='utf-8'))
    class_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == 'ExportProjectPackageDialog')
    module = ast.Module(body=[class_node], type_ignores=[])
    namespace = {
        'os': os,
        'GLib': types.SimpleNamespace(
            Error=type('GLibError', (Exception,), {})),
        '_': lambda message: message,
        'ngettext': lambda singular, plural, count: (
            singular if count == 1 else plural),
        'ellipsize_row_title': lambda row: None,
        'ProjectPackageExporter': ProjectPackageExporter,
        'find_unsaved_package_documents': find_unsaved_package_documents,
    }
    exec(compile(ast.fix_missing_locations(module),
                 str(DIALOG_SOURCE), 'exec'), namespace)
    return namespace['ExportProjectPackageDialog']


ExportProjectPackageDialog = _load_export_dialog_class()


class _DialogResult:
    pass


class _AlertDialogResult:
    def __init__(self, response):
        self.response = response

    def choose_finish(self, result):
        return self.response


class ExportDialogFlowTest(unittest.TestCase):

    def _dialog(self):
        dialog = ExportProjectPackageDialog.__new__(
            ExportProjectPackageDialog)
        dialog.main_window = None
        dialog._context = None
        return dialog

    def test_save_response_queues_documents_then_rescans(self):
        dialog = self._dialog()
        buffer = types.SimpleNamespace(get_modified=lambda: True)
        document = types.SimpleNamespace(
            get_filename=lambda: '/tmp/project/main.tex',
            source_buffer=buffer)
        saved = []
        rescans = []
        dialog.workspace = types.SimpleNamespace(
            get_all_documents=lambda: [document],
            actions=types.SimpleNamespace(
                _save_documents_sequentially=lambda documents, callback: (
                    saved.append((documents, callback)))),
        )
        dialog._show_missing_dependencies = rescans.append
        exporter = types.SimpleNamespace(project_root='/tmp/project')
        context = {'exporter': exporter}
        dialog._context = context

        dialog._on_unsaved_response(
            _AlertDialogResult('save'), _DialogResult(), context)
        self.assertEqual(len(saved), 1)
        documents, callback = saved[0]
        self.assertEqual(documents, [document])

        callback(True)
        self.assertEqual(rescans, [context])
        self.assertIs(dialog._context, context)

    def test_failed_or_cancelled_save_does_not_continue(self):
        dialog = self._dialog()
        dialog.workspace = types.SimpleNamespace(
            get_all_documents=lambda: [],
            actions=types.SimpleNamespace(
                _save_documents_sequentially=lambda documents, callback: (
                    callback(False))),
        )
        rescans = []
        dialog._show_missing_dependencies = rescans.append
        context = {'exporter': types.SimpleNamespace(project_root='/tmp')}
        dialog._context = context

        dialog._on_unsaved_response(
            _AlertDialogResult('save'), _DialogResult(), context)

        self.assertEqual(rescans, [])
        self.assertEqual(context, {})
        self.assertIsNone(dialog._context)

    def test_cancelled_missing_dependency_does_not_open_file_chooser(self):
        dialog = self._dialog()
        destinations = []
        dialog._choose_destination = destinations.append
        context = {'exporter': object(), 'plan': object()}
        dialog._context = context

        dialog._on_missing_response(
            _AlertDialogResult('cancel'), _DialogResult(), context)

        self.assertEqual(destinations, [])
        self.assertEqual(context, {})
        self.assertIsNone(dialog._context)


class ProjectPackageExporterTest(unittest.TestCase):

    def _write(self, root, relative, data=''):
        filename = os.path.join(root, relative)
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        with open(filename, 'w', encoding='utf-8') as file:
            file.write(data)
        return filename

    def test_exports_dependency_closure_configuration_and_manifest(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', r'''\documentclass{local}
\usepackage{localstyle}
\input{chapters/intro}
\bibliography{references}
\includegraphics{figures/result.pdf}
''')
            self._write(project, 'chapters/intro.tex', 'Introduction')
            self._write(project, 'references.bib', '@book{x, title={X}}')
            self._write(project, 'figures/result.pdf', 'pdf fixture')
            self._write(project, 'local.cls', '')
            self._write(project, 'localstyle.sty', '')
            self._write(project, '.neosetzer/build.json', '{"version":1}')
            plan = ProjectPackageExporter(main, project).create_plan()
            self.assertEqual(plan.missing_files, ())
            destination = os.path.join(project, 'dist', 'paper.zip')
            os.mkdir(os.path.dirname(destination))
            exported = ProjectPackageExporter(main, project).export(destination, plan)
            self.assertEqual(exported, destination)
            with zipfile.ZipFile(exported) as archive:
                names = set(archive.namelist())
                prefix = os.path.basename(project) + '/'
                self.assertTrue({
                    prefix + 'main.tex', prefix + 'chapters/intro.tex',
                    prefix + 'references.bib', prefix + 'figures/result.pdf',
                    prefix + 'local.cls', prefix + 'localstyle.sty',
                    prefix + '.neosetzer/build.json', prefix + 'MANIFEST.json',
                }.issubset(names))
                manifest = json.loads(archive.read(prefix + 'MANIFEST.json'))
            self.assertEqual(manifest['root_document'], 'main.tex')
            self.assertEqual(manifest['missing_files'], [])
            with self.assertRaises(FileExistsError):
                ProjectPackageExporter(main, project).export(destination, plan)

    def test_does_not_archive_dependency_symlink_to_an_external_target(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            external = self._write(parent, 'external.tex', 'external content')
            linked = os.path.join(project, 'linked.tex')
            os.symlink(external, linked)
            main = self._write(project, 'main.tex', r'\input{linked}')

            exporter = ProjectPackageExporter(main, project)
            plan = exporter.create_plan()
            self.assertNotIn(linked, plan.files)
            destination = os.path.join(parent, 'project.zip')
            exporter.export(destination, plan)
            with zipfile.ZipFile(destination) as archive:
                names = set(archive.namelist())
            self.assertNotIn(os.path.basename(project) + '/linked.tex', names)

    def test_extensionless_image_is_exported_and_manifest_matches_bytes(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(
                project, 'main.tex', r'\includegraphics{figures/photo}')
            self._write(project, 'figures/photo.png', 'png fixture')
            exporter = ProjectPackageExporter(main, project)
            plan = exporter.create_plan()
            self.assertEqual(plan.missing_files, ())
            destination = os.path.join(project, 'package.zip')
            exporter.export(destination, plan)
            with zipfile.ZipFile(destination) as archive:
                archived = archive.read(
                    os.path.basename(project) + '/figures/photo.png')
                manifest = json.loads(archive.read(
                    os.path.basename(project) + '/MANIFEST.json'))
            self.assertEqual(archived, b'png fixture')
            image_entry = next(entry for entry in manifest['files']
                               if entry['path'] == 'figures/photo.png')
            self.assertEqual(
                image_entry['sha256'], hashlib.sha256(archived).hexdigest())

    def test_unsaved_preflight_filters_by_project_and_modified_state(self):
        class Buffer:
            def __init__(self, modified):
                self.modified = modified

            def get_modified(self):
                return self.modified

        class Document:
            def __init__(self, filename, modified, language='latex'):
                self.filename = filename
                self.language = language
                self.source_buffer = Buffer(modified)

            def get_filename(self):
                return self.filename

        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            other = os.path.join(parent, 'other')
            os.mkdir(project)
            os.mkdir(other)
            dirty = Document(os.path.join(project, 'main.tex'), True)
            # 即使新 include 还没写入磁盘、不在旧依赖计划里，也要提醒保存。
            newly_referenced = Document(
                os.path.join(project, 'chapters/new.tex'), True)
            clean = Document(os.path.join(project, 'chapters/intro.tex'), False)
            outside = Document(os.path.join(other, 'main.tex'), True)
            typst = Document(os.path.join(project, 'main.typ'), True, 'typst')
            untitled = Document(None, True)

            result = find_unsaved_package_documents(
                [dirty, newly_referenced, clean, outside, typst, untitled],
                project)

            self.assertEqual(result, [dirty, newly_referenced])

    def test_reports_missing_local_dependencies_without_external_escape(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            main = self._write(project, 'main.tex', '\\input{missing}\n\\input{../outside}')
            outside = self._write(parent, 'outside.tex', 'outside')
            plan = ProjectPackageExporter(main, project).create_plan()
            self.assertEqual(plan.missing_files,
                             (os.path.join(project, 'missing.tex'),))
            self.assertNotIn(outside, plan.files)
            self.assertNotIn(outside, plan.missing_files)


if __name__ == '__main__':
    unittest.main()
