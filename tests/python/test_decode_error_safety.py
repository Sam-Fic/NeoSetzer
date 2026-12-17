#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

'''替换解码保护：读盘无法解码的字节不能被第一次 Ctrl+S 静默覆盖。'''

import ast
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import GtkSource

    from setzer.document.document import Document
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    GtkSource = Document = None
    _IMPORT_ERROR = error


ROOT = Path(__file__).resolve().parents[2]
DIALOG_SOURCE = ROOT / 'setzer' / 'dialogs' / 'save_document' / 'save_document.py'


def _extract_methods(source, class_name, names, namespace):
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name)
    methods = {
        node.name: node for node in cls.body
        if isinstance(node, ast.FunctionDef)}
    missing = [name for name in names if name not in methods]
    if missing:
        raise AssertionError(
            '{} methods missing from {}: {}'.format(
                class_name, source, repr(missing)))
    exec(compile(ast.fix_missing_locations(ast.Module(
        body=[methods[name] for name in names], type_ignores=[])),
        str(source), 'exec'), namespace)
    return {name: namespace[name] for name in names}


class _DLib:
    class Error(Exception):
        pass


_DIALOG_METHODS = _extract_methods(
    DIALOG_SOURCE, 'SaveDocumentDialog',
    ['save_named', '_save_named_context', '_ask_decode_loss_confirmation',
     '_on_decode_loss_response'],
    {'_': lambda message: message, 'GLib': _DLib})


class _DecodeDialogDocument:
    def __init__(self, decode_errors=True):
        self.filename = '/tmp/decode-document.tex'
        self._disk_signature = ('baseline',)
        self.decode_errors = decode_errors
        self.can_encode = True
        self.save_calls = []

    def get_filename(self):
        return self.filename

    def has_external_disk_change(self):
        return False

    def has_unconfirmed_decode_errors(self):
        return self.decode_errors

    def can_encode_with_current_encoding(self):
        return self.can_encode

    def save_to_disk(self, show_toast=True, allow_overwrite_external=False,
                     allow_decode_loss=False):
        self.save_calls.append(
            (show_toast, allow_overwrite_external, allow_decode_loss))
        return True


class _DialogHarness:
    pass


for _name, _method in _DIALOG_METHODS.items():
    setattr(_DialogHarness, _name, _method)


class _ResponseDialog:
    def __init__(self, response):
        self.response = response

    def choose_finish(self, result):
        return self.response


class SaveDialogDecodeLossTests(unittest.TestCase):

    def _make_dialog(self, document):
        dialog = _DialogHarness()
        dialog.decode_confirmation_contexts = []
        dialog.finished = []
        dialog._ask_decode_loss_confirmation = (
            dialog.decode_confirmation_contexts.append)
        dialog._finish_save_context = (
            lambda context, success, cancelled=False:
            dialog.finished.append((success, cancelled)))
        return dialog

    def test_unconfirmed_decode_loss_asks_before_saving(self):
        document = _DecodeDialogDocument()
        dialog = self._make_dialog(document)

        dialog.save_named(document)

        self.assertEqual(len(dialog.decode_confirmation_contexts), 1)
        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [])

    def test_confirmation_saves_with_decode_loss_permission(self):
        document = _DecodeDialogDocument()
        dialog = self._make_dialog(document)
        dialog.save_named(document)
        context = dialog.decode_confirmation_contexts[0]

        dialog._on_decode_loss_response(_ResponseDialog('save'), None, context)

        self.assertEqual(document.save_calls, [(True, False, True)])
        self.assertEqual(dialog.finished, [(True, False)])

    def test_cancel_reports_unsaved_without_writing(self):
        document = _DecodeDialogDocument()
        dialog = self._make_dialog(document)
        dialog.save_named(document)
        context = dialog.decode_confirmation_contexts[0]

        dialog._on_decode_loss_response(_ResponseDialog('cancel'), None, context)

        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [(False, True)])

    def test_clean_decode_skips_confirmation(self):
        document = _DecodeDialogDocument(decode_errors=False)
        dialog = self._make_dialog(document)

        dialog.save_named(document)

        self.assertEqual(document.save_calls, [(True, False, False)])
        self.assertEqual(dialog.finished, [(True, False)])


def _build_document(filename):
    doc = Document.__new__(Document)
    doc.source_buffer = GtkSource.Buffer()
    doc._loading_from_disk = False
    doc._is_shutdown = False
    doc._undo_group_depth = 0
    doc._undo_timeout_id = None
    doc._in_undo = False
    doc.filename = filename
    doc.line_ending = '\n'
    doc.parser = None
    doc.file_encoding = 'utf-8'
    doc.has_bom = False
    doc._content_pending = False
    doc._save_error_notified = False
    doc._has_decode_errors = False
    doc.connected_functions = {}
    doc.controller = types.SimpleNamespace(
        deleted_on_disk_dialog_shown_after_last_save=False)
    return doc


@unittest.skipIf(GtkSource is None, f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
class DecodeLoadAndSaveTests(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

    def _write(self, name, data):
        path = os.path.join(self.tempdir.name, name)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path

    def test_invalid_utf8_with_bom_marks_decode_error_and_blocks_save(self):
        original = b'\xef\xbb\xbfok\n\xffbroken\n'
        path = self._write('broken.tex', original)
        doc = _build_document(path)

        doc._load_file_content()

        self.assertTrue(doc._has_decode_errors)
        self.assertTrue(doc.has_unconfirmed_decode_errors())
        self.assertIn('\ufffd', doc.get_all_text())

        self.assertFalse(doc.save_to_disk(show_toast=False))
        with open(path, 'rb') as handle:
            self.assertEqual(handle.read(), original)

    def test_explicit_decode_loss_overwrite_writes_and_clears_flag(self):
        original = b'\xef\xbb\xbfok\n\xffbroken\n'
        path = self._write('broken.tex', original)
        doc = _build_document(path)
        doc._load_file_content()

        self.assertTrue(doc.save_to_disk(
            show_toast=False, allow_decode_loss=True))

        self.assertFalse(doc._has_decode_errors)
        self.assertFalse(doc.has_unconfirmed_decode_errors())
        with open(path, 'rb') as handle:
            self.assertIn(b'\xef\xbf\xbd', handle.read())

    def test_valid_file_is_not_flagged(self):
        path = self._write('clean.tex', 'ok\n'.encode('utf-8'))
        doc = _build_document(path)

        doc._load_file_content()

        self.assertFalse(doc._has_decode_errors)
        self.assertFalse(doc.has_unconfirmed_decode_errors())

    def test_removing_replacement_characters_unblocks_save(self):
        original = b'\xef\xbb\xbfok\n\xffbroken\n'
        path = self._write('broken.tex', original)
        doc = _build_document(path)
        doc._load_file_content()
        doc.source_buffer.set_text('ok\nbroken\n')

        self.assertFalse(doc.has_unconfirmed_decode_errors())
        self.assertTrue(doc.save_to_disk(show_toast=False))

    def test_utf16_crlf_file_keeps_crlf_line_ending(self):
        path = self._write(
            'utf16.tex', 'line1\r\nline2\r\n'.encode('utf-16'))
        doc = _build_document(path)

        doc._load_file_content()

        self.assertEqual(doc.line_ending, '\r\n')
        self.assertEqual(doc._line_ending_counts.crlf, 2)
        self.assertFalse(doc._line_ending_counts.is_mixed)


if __name__ == '__main__':
    unittest.main()
