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

'''保存前的外部修改保护：签名基线、拒绝覆盖、冲突对话框与批量保存路由。

用 AST 从生产源码抽取方法执行（与 test_line_ending / test_save_document_dialog
同范式），不复制实现。覆盖三层：

- Document.save_to_disk / has_external_disk_change：外部改写检测、显式覆盖、
  touch 与同内容替换不误报、保存后基线刷新。
- SaveDocumentDialog.save_named / _on_save_conflict_response：冲突先问用户，
  取消 / 比较 / 重载不写盘，只有「覆盖」带 allow_overwrite_external=True。
- Actions._save_documents_sequentially：F5 / 保存全部等批量路径遇到冲突时
  转 save_named 弹对话框，而不是只让 save_to_disk 安全失败。
'''

import ast
import os
import stat
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_SOURCE = ROOT / 'setzer' / 'document' / 'document.py'
DIALOG_SOURCE = (
    ROOT / 'setzer' / 'dialogs' / 'save_document' / 'save_document.py')
ACTIONS_SOURCE = (
    ROOT / 'setzer' / 'workspace' / 'actions' / 'actions.py')


def _extract_methods(source, class_name, names, namespace):
    '''从生产文件抽取类方法，exec 进 namespace 后返回函数字典。'''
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


_DOCUMENT_METHODS = _extract_methods(
    DOCUMENT_SOURCE, 'Document',
    ['set_filename', '_get_text_for_save', 'save_to_disk', '_prepend_bom',
     '_current_disk_signature', 'capture_disk_signature',
     'has_external_disk_change'],
    {'os': os, 'stat': stat, '_': lambda message: message})

_DIALOG_METHODS = _extract_methods(
    DIALOG_SOURCE, 'SaveDocumentDialog',
    ['save_named', '_save_named_context', '_on_save_conflict_response'],
    {'_': lambda message: message})

class _FakeDocument:
    '''save_to_disk / has_external_disk_change 所需的最小 self。'''

    def __init__(self, filename, text):
        self.filename = filename
        self.text = text
        self.file_encoding = 'utf-8'
        self.has_bom = False
        self.line_ending = '\n'
        self._content_pending = False
        self._save_error_notified = False
        self._disk_signature = None
        self.save_date = 0
        self._line_ending_counts = None
        self.save_point_text = None
        self.change_codes = []
        self.filename_changes = []
        self.controller = types.SimpleNamespace(
            deleted_on_disk_dialog_shown_after_last_save=False)
        self.source_buffer = types.SimpleNamespace(
            set_modified=lambda value: None)

    def get_all_text(self):
        return self.text

    def _load_content_if_pending(self):
        raise AssertionError('lazy load is not expected in these tests')

    def _show_save_error_toast(self, message):
        raise AssertionError('save failed unexpectedly: ' + message)

    def capture_save_point(self):
        # 生产方法记录缓冲区基线；本测试只关心磁盘冲突，不做保存点比较。
        self.save_point_text = self.text

    def update_save_date(self):
        self.save_date = os.path.getmtime(self.filename)

    def add_change_code(self, code, parameter=None):
        self.change_codes.append(code)
        if code == 'filename_change':
            self.filename_changes.append(parameter)


for _name, _method in _DOCUMENT_METHODS.items():
    setattr(_FakeDocument, _name, _method)


class ExternalDiskChangeTests(unittest.TestCase):
    '''保存前的磁盘版本检查不依赖 GTK，直接对真实临时文件跑。'''

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = os.path.join(self.tempdir.name, 'document.tex')
        Path(self.path).write_text('old\n', encoding='utf-8', newline='')
        self.document = _FakeDocument(self.path, 'old\n')
        self.document.capture_disk_signature()

    def test_external_change_is_detected_and_write_is_refused(self):
        Path(self.path).write_text(
            'external version\n', encoding='utf-8', newline='')

        self.assertTrue(self.document.has_external_disk_change())
        self.assertFalse(self.document.save_to_disk(show_toast=False))
        self.assertEqual(
            Path(self.path).read_text(encoding='utf-8'),
            'external version\n')

    def test_only_explicit_overwrite_writes(self):
        Path(self.path).write_text(
            'external version\n', encoding='utf-8', newline='')

        self.assertTrue(self.document.save_to_disk(
            show_toast=False, allow_overwrite_external=True))
        self.assertEqual(
            Path(self.path).read_text(encoding='utf-8'), 'old\n')
        # 写出去的内容就是新基线：下一次保存不再报冲突。
        self.assertFalse(self.document.has_external_disk_change())

    def test_touch_alone_is_not_a_conflict(self):
        current = os.stat(self.path)
        os.utime(
            self.path,
            ns=(current.st_atime_ns, current.st_mtime_ns + 5_000_000_000))

        self.assertFalse(self.document.has_external_disk_change())
        self.assertEqual(
            self.document._disk_signature,
            self.document._current_disk_signature())

    def test_identical_atomic_rewrite_is_not_a_conflict(self):
        replacement = self.path + '.replacement'
        Path(replacement).write_text('old\n', encoding='utf-8', newline='')
        os.replace(replacement, self.path)

        # inode / mtime 变了，但内容相同：只对齐基线，不弹冲突。
        self.assertFalse(self.document.has_external_disk_change())
        self.assertEqual(
            self.document._disk_signature,
            self.document._current_disk_signature())

    def test_save_as_writes_target_before_committing_filename(self):
        target = os.path.join(self.tempdir.name, 'renamed.tex')

        self.assertTrue(self.document.save_to_disk(
            show_toast=False, target_filename=target))

        self.assertEqual(self.document.filename, os.path.realpath(target))
        self.assertEqual(
            self.document.filename_changes, [os.path.realpath(target)])
        self.assertEqual(
            Path(target).read_text(encoding='utf-8'), 'old\n')

    def test_save_as_to_current_path_still_checks_external_changes(self):
        Path(self.path).write_text(
            'external version\n', encoding='utf-8', newline='')

        # Ctrl+Shift+S 选择当前文件会传 target_filename；它不是“换到新路径”，
        # 不能因此绕过外部修改保护。
        self.assertFalse(self.document.save_to_disk(
            show_toast=False, target_filename=self.path))
        self.assertEqual(
            Path(self.path).read_text(encoding='utf-8'),
            'external version\n')
        self.assertEqual(self.document.filename, self.path)

        self.assertTrue(self.document.save_to_disk(
            show_toast=False, target_filename=self.path,
            allow_overwrite_external=True))
        self.assertEqual(
            Path(self.path).read_text(encoding='utf-8'), 'old\n')

    def test_failed_save_as_keeps_filename_and_old_disk_baseline(self):
        target = os.path.join(self.tempdir.name, 'missing', 'new.tex')
        baseline = self.document._disk_signature
        filename_changes_before = list(self.document.filename_changes)
        original_makedirs = os.makedirs

        def fail_create_directory(path, exist_ok=False):
            if path == os.path.dirname(target):
                raise OSError('permission denied')
            return original_makedirs(path, exist_ok=exist_ok)

        os.makedirs = fail_create_directory
        try:
            self.assertFalse(self.document.save_to_disk(
                show_toast=False, target_filename=target))
        finally:
            os.makedirs = original_makedirs

        self.assertEqual(self.document.filename, self.path)
        self.assertEqual(self.document._disk_signature, baseline)
        self.assertEqual(self.document.filename_changes, filename_changes_before)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(
            Path(self.path).read_text(encoding='utf-8'), 'old\n')

    def test_write_failure_after_directory_creation_keeps_old_identity(self):
        target = os.path.join(self.tempdir.name, 'write-failure.tex')
        baseline = self.document._disk_signature

        with patch('setzer.helpers.persistence.atomic_write_user_file',
                   side_effect=OSError('disk full')):
            self.assertFalse(self.document.save_to_disk(
                show_toast=False, target_filename=target))

        self.assertEqual(self.document.filename, self.path)
        self.assertEqual(self.document._disk_signature, baseline)
        self.assertEqual(self.document.filename_changes, [])
        self.assertFalse(os.path.exists(target))


class _ConflictController:
    def __init__(self):
        self.reload_calls = 0

    def reload_after_external_change(self):
        self.reload_calls += 1


class _DialogDocument:
    def __init__(self, conflict=False, save_result=True):
        self.filename = '/tmp/dialog-document.tex'
        self._disk_signature = ('baseline',)
        self.conflict = conflict
        self.save_result = save_result
        self.save_calls = []
        self.controller = _ConflictController()

    def get_filename(self):
        return self.filename

    def has_external_disk_change(self):
        return self.conflict

    def can_encode_with_current_encoding(self):
        return True

    def save_to_disk(self, show_toast=True, allow_overwrite_external=False):
        self.save_calls.append((show_toast, allow_overwrite_external))
        return self.save_result


class _DialogHarness:
    pass


for _name, _method in _DIALOG_METHODS.items():
    setattr(_DialogHarness, _name, _method)


def _make_dialog_harness():
    dialog = _DialogHarness()
    dialog.conflict_contexts = []
    dialog.finished = []
    dialog.diffs = []
    dialog._ask_save_conflict = dialog.conflict_contexts.append
    dialog._show_save_conflict_diff = dialog.diffs.append
    dialog._finish_save_context = (
        lambda context, success, cancelled=False:
        dialog.finished.append((success, cancelled)))
    return dialog


def _conflict_context(document):
    return {
        'document': document,
        'callback': None,
        'arguments': None,
        'previous_filename': document.get_filename(),
        'previous_disk_signature': document._disk_signature,
    }


class SaveDialogConflictTests(unittest.TestCase):
    '''Ctrl+S / 关闭标签用的 save_named 冲突分支。'''

    def test_conflict_asks_user_without_writing(self):
        document = _DialogDocument(conflict=True)
        dialog = _make_dialog_harness()

        dialog.save_named(document)

        self.assertEqual(len(dialog.conflict_contexts), 1)
        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [])

    def test_no_conflict_saves_without_overwrite_permission(self):
        document = _DialogDocument(conflict=False)
        dialog = _make_dialog_harness()

        dialog.save_named(document)

        self.assertEqual(dialog.conflict_contexts, [])
        self.assertEqual(document.save_calls, [(True, False)])
        self.assertEqual(dialog.finished, [(True, False)])

    def test_overwrite_response_is_the_only_path_that_grants_permission(self):
        document = _DialogDocument(conflict=True)
        dialog = _make_dialog_harness()

        dialog._on_save_conflict_response(
            'overwrite', _conflict_context(document))

        self.assertEqual(document.save_calls, [(True, True)])
        self.assertEqual(dialog.finished, [(True, False)])

    def test_cancel_response_reports_unsaved_without_writing(self):
        document = _DialogDocument(conflict=True)
        dialog = _make_dialog_harness()

        dialog._on_save_conflict_response(
            'cancel', _conflict_context(document))

        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [(False, True)])

    def test_compare_response_opens_diff_without_writing(self):
        document = _DialogDocument(conflict=True)
        dialog = _make_dialog_harness()

        dialog._on_save_conflict_response(
            'compare', _conflict_context(document))

        self.assertEqual(dialog.diffs, [document])
        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [(False, True)])

    def test_reload_response_reloads_without_writing(self):
        document = _DialogDocument(conflict=True)
        dialog = _make_dialog_harness()

        dialog._on_save_conflict_response(
            'reload', _conflict_context(document))

        self.assertEqual(document.controller.reload_calls, 1)
        self.assertEqual(document.save_calls, [])
        self.assertEqual(dialog.finished, [(False, True)])


class _QueueBuffer:
    def __init__(self, modified):
        self.modified = modified

    def get_modified(self):
        return self.modified


class _QueueDocument:
    def __init__(self, name, conflict=False, save_result=True,
                 modified=True):
        self.name = name
        self.filename = '/tmp/{}.tex'.format(name)
        self.conflict = conflict
        self.save_result = save_result
        self.direct_saves = []
        self.source_buffer = _QueueBuffer(modified)

    def get_filename(self):
        return self.filename

    def has_external_disk_change(self):
        return self.conflict

    def can_encode_with_current_encoding(self):
        return True

    def save_to_disk(self, **kwargs):
        self.direct_saves.append(kwargs)
        return self.save_result


class _QueueWorkspace:
    def __init__(self, documents):
        self.open_documents = list(documents)
        self.active_document = None

    def set_active_document(self, document):
        self.active_document = document


class _SaveDialogStub:
    def __init__(self):
        self.calls = []

    def run(self, document, callback, arguments):
        self.calls.append(('run', document, callback, arguments))

    def save_named(self, document, callback, arguments):
        self.calls.append(('save_named', document, callback, arguments))


class _DialogLocatorStub:
    def __init__(self, dialog):
        self.dialog = dialog

    def get_dialog(self, name):
        return self.dialog


class _ActionsHarness:
    def __init__(self, documents):
        self.workspace = _QueueWorkspace(documents)


class SaveQueueConflictRoutingTests(unittest.TestCase):
    '''F5 / 保存全部 / 关闭全部的批量保存必须走同一冲突保护。'''

    def _make_actions(self, documents):
        dialog = _SaveDialogStub()
        namespace = {'DialogLocator': _DialogLocatorStub(dialog)}
        function = _extract_methods(
            ACTIONS_SOURCE, 'Actions', ['_save_documents_sequentially'],
            namespace)['_save_documents_sequentially']
        actions = _ActionsHarness(documents)
        actions._save_documents_sequentially = types.MethodType(
            function, actions)
        return actions, dialog

    def test_conflict_routes_to_save_named_and_stops_queue(self):
        first = _QueueDocument('first', conflict=True)
        second = _QueueDocument('second')
        actions, dialog = self._make_actions([first, second])
        finished = []

        actions._save_documents_sequentially(
            [first, second], finished.append)

        self.assertEqual(len(dialog.calls), 1)
        kind, document, callback, arguments = dialog.calls[0]
        self.assertEqual(kind, 'save_named')
        self.assertIs(document, first)
        self.assertTrue(arguments['_track_save_result'])
        self.assertEqual(first.direct_saves, [])
        self.assertEqual(second.direct_saves, [])
        self.assertEqual(finished, [])

        callback({'save_success': False, 'save_cancelled': True})

        self.assertEqual(finished, [False])
        self.assertEqual(second.direct_saves, [])

    def test_overwrite_then_continue_with_remaining_documents(self):
        first = _QueueDocument('first', conflict=True)
        second = _QueueDocument('second')
        actions, dialog = self._make_actions([first, second])
        finished = []

        actions._save_documents_sequentially(
            [first, second], finished.append)
        dialog.calls[0][2]({'save_success': True})

        self.assertEqual(first.direct_saves, [])
        self.assertEqual(len(second.direct_saves), 1)
        self.assertEqual(finished, [True])

    def test_no_conflict_keeps_direct_save_fast_path(self):
        document = _QueueDocument('plain')
        actions, dialog = self._make_actions([document])
        finished = []

        actions._save_documents_sequentially([document], finished.append)

        self.assertEqual(dialog.calls, [])
        self.assertEqual(len(document.direct_saves), 1)
        self.assertEqual(finished, [True])

    def test_stop_on_failure_false_continues_after_direct_failure(self):
        first = _QueueDocument('first', save_result=False)
        second = _QueueDocument('second')
        actions, dialog = self._make_actions([first, second])
        finished = []

        actions._save_documents_sequentially(
            [first, second], finished.append, stop_on_failure=False)

        self.assertEqual(dialog.calls, [])
        self.assertEqual(len(first.direct_saves), 1)
        self.assertEqual(len(second.direct_saves), 1)
        self.assertEqual(finished, [True])


if __name__ == '__main__':
    unittest.main()
