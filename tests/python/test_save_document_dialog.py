#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''“另存为”对话框的默认文件名与扩展名补齐测试（#12）。

Issue #12：未保存文档的初始名只有 ".tex"，GTK 保存框按最后一个点选中基名，
纯扩展名没有基名可选，用户直接打字会把 .tex 覆盖掉。这里用 AST 抽取
SaveDocumentDialog 的 setup / dialog_process_response，替换 GTK 类，钉住：
初次保存必须给出“日期_标签名.扩展名”，最终路径缺扩展名时按文档类型补齐。
'''

import ast
import os
import types
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from setzer.helpers.path import (
    ensure_save_extension, get_save_extension, make_default_save_name)


SOURCE = (
    Path(__file__).resolve().parents[2]
    / 'setzer' / 'dialogs' / 'save_document' / 'save_document.py'
)


class _GLib:
    class Error(Exception):
        pass


class _File:
    def __init__(self, path):
        self.path = path

    def get_path(self):
        return self.path


class _FileDialog:
    instances = []

    def __init__(self):
        self.modal = None
        self.title = None
        self.initial_name = None
        self.initial_folder = None
        self.parent = None
        self.callback = None
        self.filters = None
        self.default_filter = None
        _FileDialog.instances.append(self)

    def set_modal(self, modal):
        self.modal = modal

    def set_title(self, title):
        self.title = title

    def set_initial_name(self, name):
        self.initial_name = name

    def set_initial_folder(self, folder):
        self.initial_folder = folder

    def set_filters(self, filters):
        self.filters = filters

    def set_default_filter(self, filter_):
        self.default_filter = filter_

    def save(self, parent, cancellable, callback):
        self.parent = parent
        self.callback = callback

    def save_finish(self, result):
        if isinstance(result, BaseException):
            raise result
        return result


class _FileFilter:
    def __init__(self):
        self.patterns = []
        self.name = None

    def add_pattern(self, pattern):
        self.patterns.append(pattern)

    def set_name(self, name):
        self.name = name


class _Gtk:
    FileDialog = _FileDialog
    FileFilter = _FileFilter


class _ConversionDialog:
    def __init__(self, response_id):
        self.response_id = response_id

    def choose_finish(self, result):
        return self.response_id


class _GioFile:
    @staticmethod
    def new_for_path(path):
        return ('gio-file', path)


class _ListStore:
    def __init__(self):
        self.items = []

    @staticmethod
    def new(_item_type):
        return _ListStore()

    def append(self, item):
        self.items.append(item)


class _Gio:
    File = _GioFile
    ListStore = _ListStore


def _dialog_methods(*names):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    dialog = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'SaveDocumentDialog'
    )
    selected = [
        node for node in dialog.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError(
            'SaveDocumentDialog methods missing from production source: ' + repr(missing))

    namespace = {
        'os': os,
        'Gtk': _Gtk,
        'Gio': _Gio,
        'GLib': _GLib,
        '_': lambda message: message,
        'make_default_save_name': make_default_save_name,
        'ensure_save_extension': ensure_save_extension,
        'get_save_extension': get_save_extension,
        'file_dialog_folder': types.SimpleNamespace(
            get_last_folder=lambda: None,
            remember_last_folder=lambda path: None),
    }
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), 'exec'), namespace)
    return {name: namespace[name] for name in names}


_DIALOG_METHODS = _dialog_methods(
    'setup', 'run', 'save_named', 'dialog_process_response',
    '_finish_save_context', '_ask_utf8_conversion',
    '_on_utf8_conversion_response', '_show_retry_toast',
    '_on_retry_clicked', '_on_decode_loss_response',
    '_save_selected_filename', '_target_is_open_elsewhere',
    '_reject_duplicate_target', '_notify_duplicate_target')


class _Document:
    def __init__(self, filename=None, displayname='Untitled Document 1',
                 document_type='latex'):
        self.filename = filename
        self.displayname = displayname
        self.document_type = document_type
        self.save_result = True
        self.saved = False
        self.save_kwargs = []
        self.filename_changes = []
        self._disk_signature = None

    def get_filename(self):
        return self.filename

    def get_displayname(self):
        return self.displayname

    def get_document_type(self):
        return self.document_type

    def get_dirname(self):
        return os.path.dirname(self.filename) if self.filename else ''

    def set_filename(self, filename):
        self.filename = filename
        self._disk_signature = None
        self.filename_changes.append(filename)

    def save_to_disk(self, show_toast=True, allow_overwrite_external=False,
                     allow_decode_loss=False, target_filename=None):
        self.saved = True
        self.save_kwargs.append({
            'show_toast': show_toast,
            'allow_overwrite_external': allow_overwrite_external,
            'allow_decode_loss': allow_decode_loss,
            'target_filename': target_filename,
        })
        if self.save_result and target_filename is not None:
            self.set_filename(target_filename)
        return self.save_result

    def can_encode_with_current_encoding(self):
        return True

    def has_unconfirmed_decode_errors(self):
        return False


class _Workspace:
    def __init__(self):
        self.update_recently_opened_document = Mock()
        self.open_documents = []

    def get_document_by_filename(self, filename):
        target = os.path.normcase(os.path.realpath(filename))
        for document in self.open_documents:
            doc_filename = document.get_filename()
            if (doc_filename is not None
                    and os.path.normcase(os.path.realpath(doc_filename))
                    == target):
                return document
        return None


class _DialogHarness:
    pass


for _name, _method in _DIALOG_METHODS.items():
    setattr(_DialogHarness, _name, _method)


class TestSaveDocumentDialog(unittest.TestCase):

    def setUp(self):
        _FileDialog.instances = []
        self.today_prefix = date.today().strftime('%Y_%m_%d')

    def _make_dialog(self, document):
        dialog = _DialogHarness()
        dialog.main_window = object()
        dialog.workspace = _Workspace()
        dialog.document = document
        dialog.callback = None
        dialog.arguments = None
        dialog._context = None
        dialog._finish_save_context = types.MethodType(
            _DIALOG_METHODS['_finish_save_context'], dialog)
        dialog._show_retry_toast = Mock()
        return dialog

    def _setup_named_dialog(self, document):
        dialog = self._make_dialog(document)
        dialog.setup()
        return dialog, _FileDialog.instances[-1]

    def test_unsaved_latex_document_gets_dated_label_name(self):
        document = _Document()
        dialog, view = self._setup_named_dialog(document)

        self.assertIs(dialog.view, view)
        self.assertTrue(view.modal)
        self.assertEqual(view.title, 'Save Document')
        self.assertEqual(
            view.initial_name,
            self.today_prefix + '_Untitled_Document_1.tex')
        self.assertFalse(view.initial_name.startswith('.'))

    def test_unsaved_bibtex_and_typst_use_their_extensions(self):
        for document_type, ending in (('bibtex', '.bib'), ('typst', '.typ')):
            with self.subTest(document_type=document_type):
                document = _Document(
                    displayname='Untitled Document 2',
                    document_type=document_type)
                dialog, view = self._setup_named_dialog(document)

                self.assertIs(dialog.view, view)
                self.assertEqual(
                    view.initial_name,
                    self.today_prefix + '_Untitled_Document_2' + ending)

    def test_saved_document_keeps_existing_basename(self):
        document = _Document(filename='/home/user/sample.tex')
        dialog, view = self._setup_named_dialog(document)

        self.assertIs(dialog.view, view)
        self.assertEqual(view.initial_name, 'sample.tex')
        self.assertEqual(view.initial_folder, ('gio-file', '/home/user'))

    def test_save_result_without_extension_is_normalized(self):
        document = _Document()
        dialog = self._make_dialog(document)

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/my_paper'),
            {'document': document, 'callback': None, 'arguments': None,
             'previous_filename': None})

        self.assertEqual(document.filename, '/home/user/my_paper.tex')
        self.assertTrue(document.saved)
        dialog.workspace.update_recently_opened_document.assert_called_once_with(
            '/home/user/my_paper.tex')
        dialog._show_retry_toast.assert_not_called()

    def test_explicit_other_extension_is_not_overridden(self):
        document = _Document()
        dialog = self._make_dialog(document)

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/paper.sty'),
            {'document': document, 'callback': None, 'arguments': None,
             'previous_filename': None})

        self.assertEqual(document.filename, '/home/user/paper.sty')

    def test_cancelled_dialog_leaves_document_untouched_and_calls_callback(self):
        document = _Document()
        dialog = self._make_dialog(document)
        dialog.callback = Mock()
        dialog.arguments = {'reason': 'close_all'}

        dialog.dialog_process_response(
            _FileDialog(), _GLib.Error('dismissed'),
            {'document': document, 'callback': dialog.callback,
             'arguments': dialog.arguments, 'previous_filename': None})

        self.assertIsNone(document.filename)
        self.assertFalse(document.saved)
        dialog.workspace.update_recently_opened_document.assert_not_called()
        dialog.callback.assert_called_once_with({'reason': 'close_all'})

    def test_failed_save_shows_retry_toast(self):
        document = _Document()
        document.save_result = False
        dialog = self._make_dialog(document)

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/my_paper'),
            {'document': document, 'callback': None, 'arguments': None,
             'previous_filename': None})

        dialog._show_retry_toast.assert_called_once()
        self.assertIsNone(document.filename)
        self.assertEqual(document.filename_changes, [])
        self.assertEqual(
            document.save_kwargs[-1]['target_filename'],
            '/home/user/my_paper.tex')
        self.assertEqual(
            dialog._show_retry_toast.call_args.args[1],
            '/home/user/my_paper.tex')
        dialog.workspace.update_recently_opened_document.assert_not_called()

    def test_failed_save_keeps_previous_filename_and_signature(self):
        document = _Document(filename='/home/user/old.tex')
        document.save_result = False
        document._disk_signature = ('old-signature',)
        dialog = self._make_dialog(document)

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/new.tex'),
            {'document': document, 'callback': None, 'arguments': None,
             'previous_filename': '/home/user/old.tex',
             'previous_disk_signature': ('old-signature',)})

        self.assertEqual(document.filename, '/home/user/old.tex')
        self.assertEqual(document.filename_changes, [])
        self.assertEqual(document._disk_signature, ('old-signature',))
        self.assertEqual(
            document.save_kwargs[-1]['target_filename'], '/home/user/new.tex')
        dialog.workspace.update_recently_opened_document.assert_not_called()

    def test_utf8_conversion_after_save_as_keeps_selected_target(self):
        document = _Document(filename='/home/user/old.tex')
        document.can_encode_with_current_encoding = lambda: False
        document.save_result = False
        dialog = self._make_dialog(document)
        dialog._ask_utf8_conversion = Mock()
        context = {
            'document': document, 'callback': None, 'arguments': None,
            'previous_filename': '/home/user/old.tex',
            'previous_disk_signature': ('old-signature',),
        }

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/new.tex'), context)

        self.assertEqual(document.filename, '/home/user/old.tex')
        self.assertEqual(context['target_filename'], '/home/user/new.tex')
        dialog._ask_utf8_conversion.assert_called_once_with(context)

        document.can_encode_with_current_encoding = lambda: True
        document.save_result = True
        dialog._on_utf8_conversion_response(
            _ConversionDialog('convert'), None, context)

        self.assertEqual(document.filename, '/home/user/new.tex')
        self.assertEqual(
            document.save_kwargs[-1]['target_filename'], '/home/user/new.tex')
        dialog.workspace.update_recently_opened_document.assert_called_once_with(
            document.get_filename())

    def test_retry_uses_selected_target_without_changing_identity_on_failure(self):
        document = _Document(filename='/home/user/old.tex')
        document.save_result = False
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document]

        dialog._on_retry_clicked(
            None, document, '/home/user/new.tex', '/home/user/old.tex',
            ('old-signature',))

        self.assertEqual(document.filename, '/home/user/old.tex')
        self.assertEqual(document.filename_changes, [])
        self.assertEqual(
            document.save_kwargs[-1]['target_filename'], '/home/user/new.tex')
        dialog._show_retry_toast.assert_called_once()

        document.save_result = True
        dialog._on_retry_clicked(
            None, document, '/home/user/new.tex', '/home/user/old.tex',
            ('old-signature',))

        self.assertEqual(document.filename, '/home/user/new.tex')
        dialog.workspace.update_recently_opened_document.assert_called_once_with(
            '/home/user/new.tex')

    def test_decode_loss_confirmation_keeps_selected_target(self):
        document = _Document(filename='/home/user/old.tex')
        document.has_unconfirmed_decode_errors = lambda: True
        document.save_result = True
        dialog = self._make_dialog(document)
        context = {
            'document': document, 'callback': None, 'arguments': None,
            'previous_filename': '/home/user/old.tex',
            'previous_disk_signature': ('old-signature',),
            'pending_save_filename': '/home/user/new.tex',
        }

        dialog._on_decode_loss_response(
            _ConversionDialog('save'), None, context)

        self.assertEqual(document.filename, '/home/user/new.tex')
        self.assertEqual(
            document.save_kwargs[-1]['target_filename'], '/home/user/new.tex')
        self.assertTrue(document.save_kwargs[-1]['allow_decode_loss'])
        self.assertNotIn('pending_save_filename', context)

    def test_save_as_to_another_open_document_is_blocked(self):
        document = _Document(filename='/home/user/a.tex')
        other = _Document(filename='/home/user/b.tex')
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document, other]
        context = {
            'document': document, 'callback': None, 'arguments': None,
            'previous_filename': '/home/user/a.tex',
            'previous_disk_signature': None,
        }

        with patch('setzer.helpers.toast.show') as toast_show:
            dialog.dialog_process_response(
                _FileDialog(), _File('/home/user/b.tex'), context)

        self.assertFalse(document.saved)
        self.assertEqual(document.filename, '/home/user/a.tex')
        self.assertEqual(document.filename_changes, [])
        dialog.workspace.update_recently_opened_document.assert_not_called()
        toast_show.assert_called_once()
        self.assertIn('b.tex', toast_show.call_args.args[0])

    def test_save_as_to_own_path_is_allowed(self):
        document = _Document(filename='/home/user/a.tex')
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document]

        dialog.dialog_process_response(
            _FileDialog(), _File('/home/user/a.tex'),
            {'document': document, 'callback': None, 'arguments': None,
             'previous_filename': '/home/user/a.tex'})

        self.assertTrue(document.saved)
        dialog.workspace.update_recently_opened_document.assert_called_once_with(
            '/home/user/a.tex')

    def test_decode_loss_confirmation_rechecks_duplicate_target(self):
        document = _Document(filename='/home/user/a.tex')
        other = _Document(filename='/home/user/b.tex')
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document, other]
        context = {
            'document': document, 'callback': None, 'arguments': None,
            'previous_filename': '/home/user/a.tex',
            'previous_disk_signature': None,
            'pending_save_filename': '/home/user/b.tex',
        }

        with patch('setzer.helpers.toast.show'):
            dialog._on_decode_loss_response(
                _ConversionDialog('save'), None, context)

        self.assertFalse(document.saved)
        self.assertEqual(document.filename_changes, [])
        dialog.workspace.update_recently_opened_document.assert_not_called()

    def test_utf8_conversion_rechecks_duplicate_target_before_mutating(self):
        document = _Document(filename='/home/user/a.tex')
        document.file_encoding = 'latin-1'
        other = _Document(filename='/home/user/b.tex')
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document, other]
        context = {
            'document': document, 'callback': None, 'arguments': None,
            'previous_filename': '/home/user/a.tex',
            'previous_disk_signature': None,
            'target_filename': '/home/user/b.tex',
        }

        with patch('setzer.helpers.toast.show'):
            dialog._on_utf8_conversion_response(
                _ConversionDialog('convert'), None, context)

        self.assertFalse(document.saved)
        self.assertEqual(document.filename_changes, [])
        self.assertEqual(document.file_encoding, 'latin-1')
        dialog.workspace.update_recently_opened_document.assert_not_called()

    def test_retry_rechecks_duplicate_target(self):
        document = _Document(filename='/home/user/a.tex')
        other = _Document(filename='/home/user/b.tex')
        dialog = self._make_dialog(document)
        dialog.workspace.open_documents = [document, other]

        with patch('setzer.helpers.toast.show'):
            dialog._on_retry_clicked(
                None, document, '/home/user/b.tex', '/home/user/a.tex',
                ('a-signature',))

        self.assertFalse(document.saved)
        self.assertEqual(document.filename_changes, [])
        dialog._show_retry_toast.assert_not_called()


if __name__ == '__main__':
    unittest.main()
