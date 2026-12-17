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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Auto Save / crash recovery 的 gi-free 回归测试。

直接从生产模块 AST 提取控制器与恢复方法，避免导入 ServiceLocator 和
GTK 控件；文件读写、编码、manifest 与清理仍走真实实现。
'''

import ast
import builtins
import os
from pathlib import Path
import sys
import tempfile
import unittest

from setzer.helpers import persistence
from setzer.helpers.file_io import read_text_with_encoding


ROOT = Path(__file__).resolve().parents[2]
AUTO_SAVE_SOURCE = ROOT / 'setzer/workspace/auto_save/auto_save.py'
RECOVERY_SOURCE = ROOT / 'setzer/dialogs/autosave_recovery/recovery_service.py'
RECOVERY_CONTROLLER_SOURCE = ROOT / (
    'setzer/dialogs/autosave_recovery/recovery_controller.py')
RECOVERY_DIALOG_SOURCE = ROOT / (
    'setzer/dialogs/autosave_recovery/autosave_recovery.py')
SETZER_SOURCE = ROOT / 'setzer.in'


def _class_nodes(source, class_name):
    tree = ast.parse(source.read_text(encoding='utf-8'))
    names = (class_name,) if isinstance(class_name, str) else tuple(class_name)
    class_nodes = [
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name in names
    ]
    helper_nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == '_prepend_bom_for_autosave'
    ]
    return class_nodes + helper_nodes


def _load_auto_save_class():
    namespace = {
        'hashlib': __import__('hashlib'),
        'json': __import__('json'),
        'os': os,
        'time': __import__('time'),
        'uuid': __import__('uuid'),
        'atomic_write_bytes': persistence.atomic_write_bytes,
        'save_json': persistence.save_json,
    }
    module = ast.Module(
        body=_class_nodes(AUTO_SAVE_SOURCE, 'AutoSave'), type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),
                 str(AUTO_SAVE_SOURCE), 'exec'), namespace)
    return namespace['AutoSave']


def _load_recovery_service():
    namespace = {
        'os': os,
        'sys': sys,
        'GLib': _FakeGLib,
        'read_text_with_encoding': read_text_with_encoding,
    }
    module = ast.Module(
        body=_class_nodes(
            RECOVERY_SOURCE, ('RecoveryEntry', 'RecoveryService')),
        type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),
                 str(RECOVERY_SOURCE), 'exec'), namespace)
    return namespace['RecoveryService']


def _load_recovery_controller(service_class):
    namespace = {
        'os': os,
        '_': lambda text: text,
        'RecoveryService': service_class,
    }
    module = ast.Module(
        body=_class_nodes(RECOVERY_CONTROLLER_SOURCE, 'RecoveryController'),
        type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),
                 str(RECOVERY_CONTROLLER_SOURCE), 'exec'), namespace)
    return namespace['RecoveryController']


def _load_recovery_dialog():
    namespace = {
        'sys': sys,
        'Adw': None,
        'Gtk': None,
        'ellipsize_row_title': lambda row: None,
        '_': lambda text: text,
    }
    module = ast.Module(
        body=_class_nodes(RECOVERY_DIALOG_SOURCE, 'AutosaveRecoveryDialog'),
        type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),
                 str(RECOVERY_DIALOG_SOURCE), 'exec'), namespace)
    return namespace['AutosaveRecoveryDialog']


class _FakeSource:

    @staticmethod
    def remove(source_id):
        return True


class _FakeDateTimeValue:

    def __init__(self, timestamp):
        self.timestamp = timestamp

    def format(self, fmt):
        return 'time-{stamp}'.format(stamp=self.timestamp)


class _FakeDateTime:

    @staticmethod
    def new_from_unix_local(timestamp):
        return _FakeDateTimeValue(timestamp)


class _FakeGLib:

    Source = _FakeSource
    DateTime = _FakeDateTime

    def __init__(self):
        self.next_id = 0
        self.sources = {}

    def timeout_add(self, delay_ms, callback, *args):
        self.next_id += 1
        self.sources[self.next_id] = (delay_ms, callback, args)
        return self.next_id


class FakeSettings:

    def __init__(self, enabled=True, delay=60):
        self.values = {
            'auto_save_enabled': enabled,
            'auto_save_delay': delay,
        }

    def get_value(self, section, item):
        return self.values[item]

    def connect(self, change_code, callback):
        pass


class FakeBuffer:

    def __init__(self, document):
        self.document = document

    def get_modified(self):
        return self.document.modified


class FakeDocument:

    def __init__(self, filename=None, text='\\documentclass{article}\n',
                 language='latex', displayname='Untitled Document 1'):
        self.filename = filename
        self.text = text
        self.language = language
        self.displayname = displayname
        self.modified = True
        self.loading = False
        self.line_ending = '\n'
        self.file_encoding = 'utf-8'
        self.has_bom = False
        self._untitled_id = None
        self.source_buffer = FakeBuffer(self)
        self.connections = {}

    def get_filename(self):
        return self.filename

    def set_filename(self, filename):
        self.filename = filename

    def get_displayname(self):
        return self.filename or self.displayname

    def set_displayname(self, displayname):
        self.displayname = displayname

    def get_basename(self):
        return os.path.basename(self.filename) if self.filename else self.displayname

    def get_document_type(self):
        return self.language

    def get_all_text(self):
        return self.text

    def connect(self, change_code, callback):
        self.connections.setdefault(change_code, set()).add(callback)

    def disconnect(self, change_code, callback):
        self.connections.get(change_code, set()).discard(callback)


class FakeWorkspace:

    def __init__(self):
        self.open_documents = []
        self.connections = {}

    def connect(self, change_code, callback):
        self.connections[change_code] = callback


AutoSave = _load_auto_save_class()


class AutoSaveTest(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.config_dir = os.path.join(self.tempdir.name, 'config')
        os.makedirs(self.config_dir)
        self.glib = _FakeGLib()
        self.settings = FakeSettings()
        self.workspace = FakeWorkspace()

        namespace = {
            'GLib': self.glib,
            'ServiceLocator': type('Locator', (), {
                'get_config_folder': staticmethod(lambda: self.config_dir),
                'get_settings': staticmethod(lambda: self.settings),
            }),
        }
        # 类方法的全局命名空间在 exec 后固定；通过重新执行类定义注入依赖。
        source_namespace = {
            'hashlib': __import__('hashlib'),
            'json': __import__('json'),
            'os': os,
            'time': __import__('time'),
            'uuid': __import__('uuid'),
            'atomic_write_bytes': persistence.atomic_write_bytes,
            'save_json': persistence.save_json,
            **namespace,
        }
        module = ast.Module(
            body=_class_nodes(AUTO_SAVE_SOURCE, 'AutoSave'), type_ignores=[])
        exec(compile(ast.fix_missing_locations(module),
                     str(AUTO_SAVE_SOURCE), 'exec'), source_namespace)
        self.autosave = source_namespace['AutoSave'](self.workspace)
        # 常规退出用例模拟启动恢复检查已完成；专门的启动竞态用例再关闭它。
        self.autosave.mark_recovery_checked()

    def add_document(self, document):
        self.workspace.open_documents.append(document)
        self.autosave.on_new_document(self.workspace, document)
        return document

    def test_default_interval_is_sixty_seconds_and_debounced(self):
        document = self.add_document(FakeDocument())

        self.autosave.on_document_changed(document)
        first_id = next(iter(self.autosave.timers.values()))
        self.assertEqual(self.glib.sources[first_id][0], 60000)

        self.autosave.on_document_changed(document)
        second_id = next(iter(self.autosave.timers.values()))
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(len(self.autosave.timers), 1)

    def test_programmatic_load_is_not_scheduled(self):
        document = FakeDocument()
        document.loading = True
        self.add_document(document)

        # on_document_changed 检查的是 Document 的加载标志；测试替身通过
        # 同名属性模拟 Document._loading_from_disk。
        document._loading_from_disk = True
        self.autosave.on_document_changed(document)
        self.assertEqual(self.autosave.timers, {})

    def test_timer_skips_saved_unchanged_document(self):
        document = self.add_document(FakeDocument())
        document.modified = False
        self.assertFalse(self.autosave.on_timer(document))
        self.assertEqual(self.autosave.load_manifest(), {})

    def test_false_clean_undo_keeps_backup_and_reschedules(self):
        document = self.add_document(FakeDocument())
        self.assertTrue(self.autosave.write_temp_file(document))
        old_temp = self.autosave.get_temp_filename(document)
        self.assertTrue(os.path.exists(old_temp))

        # 无可靠磁盘基线的文档撤销后，GTK 可能先清 modified，Document 随后
        # 才重新标脏。这个瞬间不能删除唯一的崩溃恢复副本。
        document.modified = False
        document._save_point_text = None
        document._dirty_unverified = True
        document._loading_from_disk = False
        self.autosave.on_document_modified_changed(document)

        self.assertTrue(os.path.exists(old_temp))
        self.assertIn(old_temp, self.autosave.load_manifest())
        self.assertIn(document, self.autosave.timers)

    def test_clean_at_trusted_save_point_still_removes_backup(self):
        document = self.add_document(FakeDocument())
        self.assertTrue(self.autosave.write_temp_file(document))
        old_temp = self.autosave.get_temp_filename(document)

        document.modified = False
        document._save_point_text = document.text
        document._dirty_unverified = False
        document._loading_from_disk = False
        self.autosave.on_document_modified_changed(document)

        self.assertFalse(os.path.exists(old_temp))
        self.assertEqual(self.autosave.load_manifest(), {})
        self.assertNotIn(document, self.autosave.timers)

    def test_write_preserves_bom_and_crlf_and_records_metadata(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        document = self.add_document(FakeDocument(filename=filename))
        document.text = 'line one\nline two\n'
        document.line_ending = '\r\n'
        document.has_bom = True

        self.assertTrue(self.autosave.write_temp_file(document))
        temp_path = self.autosave.get_temp_filename(document)
        with open(temp_path, 'rb') as file:
            content = file.read()
        self.assertTrue(content.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'line one\r\nline two\r\n', content)

        info = self.autosave.load_manifest()[temp_path]
        self.assertEqual(info['original_filename'], filename)
        self.assertEqual(info['original_basename'], 'main.tex')
        self.assertEqual(info['language'], 'latex')
        self.assertIn('timestamp', info)

    def test_save_as_keeps_instance_backup_and_updates_original_filename(self):
        old_filename = os.path.join(self.tempdir.name, 'old.tex')
        new_filename = os.path.join(self.tempdir.name, 'new.tex')
        document = self.add_document(FakeDocument(filename=old_filename))
        self.assertTrue(self.autosave.write_temp_file(document))
        backup_path = self.autosave.get_temp_filename(document)

        document.set_filename(new_filename)
        self.assertTrue(self.autosave.write_temp_file(document))

        self.assertEqual(self.autosave.get_temp_filename(document), backup_path)
        self.assertTrue(os.path.exists(backup_path))
        info = self.autosave.load_manifest()[backup_path]
        self.assertEqual(info['original_filename'], new_filename)
        self.assertEqual(info['original_basename'], 'new.tex')

        self.autosave.on_document_saved(document)
        self.assertFalse(os.path.exists(backup_path))
        self.assertEqual(self.autosave.load_manifest(), {})

    def test_delay_change_reschedules_pending_timer(self):
        document = self.add_document(FakeDocument())
        self.autosave.on_document_changed(document)
        old_id = next(iter(self.autosave.timers.values()))

        self.settings.values['auto_save_delay'] = 15
        self.autosave.on_settings_changed(
            self.settings, ('preferences', 'auto_save_delay', 15))

        new_id = next(iter(self.autosave.timers.values()))
        self.assertNotEqual(old_id, new_id)
        self.assertEqual(self.glib.sources[new_id][0], 15000)

    def test_untitled_path_is_stable_and_uses_shared_id(self):
        first = self.add_document(FakeDocument())
        second = self.add_document(FakeDocument(displayname='Other'))
        first_path = self.autosave.get_temp_filename(first)
        first.displayname = 'Renamed'

        self.assertEqual(self.autosave.get_temp_filename(first), first_path)
        self.assertTrue(first._untitled_id)
        self.assertNotEqual(
            first_path, self.autosave.get_temp_filename(second))

    def test_recovery_manifest_rejects_missing_and_unmanaged_entries(self):
        managed = os.path.join(self.autosave.pathname, 'good.tex')
        with open(managed, 'w', encoding='utf-8') as file:
            file.write('recover me')
        outside = os.path.join(self.tempdir.name, 'outside.tex')
        with open(outside, 'w', encoding='utf-8') as file:
            file.write('outside')
        self.autosave.save_manifest({
            managed: {'displayname': 'good'},
            outside: {'displayname': 'bad'},
            os.path.join(self.autosave.pathname, 'missing.tex'):
                {'displayname': 'missing'},
            os.path.join(self.autosave.pathname, 'invalid.tmp'): 'not a dict',
        })

        self.assertEqual(list(self.autosave.get_recovery_manifest()), [managed])

    def test_adopted_recovery_backup_is_replaced_without_leaving_orphan(self):
        document = self.add_document(FakeDocument())
        old_path = os.path.join(self.autosave.pathname, 'old-recovery.tex')
        with open(old_path, 'w', encoding='utf-8') as file:
            file.write('recovered text')
        self.autosave.save_manifest({old_path: {'displayname': 'main.tex'}})
        self.autosave.defer_recovery({old_path: {}})

        self.autosave.adopt_recovery_path(document, old_path)

        new_path = self.autosave.get_temp_filename(document)
        self.assertNotEqual(new_path, old_path)
        self.assertFalse(os.path.exists(old_path))
        self.assertTrue(os.path.exists(new_path))
        manifest = self.autosave.load_manifest()
        self.assertNotIn(old_path, manifest)
        self.assertIn(new_path, manifest)
        self.assertNotIn(old_path, self.autosave._deferred_paths)

    def test_cancelled_recovery_survives_normal_exit_cleanup(self):
        temp_path = os.path.join(self.autosave.pathname, 'held.tex')
        with open(temp_path, 'w', encoding='utf-8') as file:
            file.write('unsaved')
        manifest = {temp_path: {'displayname': 'held'}}
        self.autosave.save_manifest(manifest)
        self.autosave.defer_recovery(manifest)

        self.assertFalse(self.autosave.cleanup_on_normal_exit())
        self.assertTrue(os.path.exists(temp_path))
        self.assertIn(temp_path, self.autosave.load_manifest())

    def test_saved_signal_cannot_delete_unprocessed_crash_backup(self):
        old_path = os.path.join(self.autosave.pathname, 'crash.tex')
        with open(old_path, 'w', encoding='utf-8') as file:
            file.write('crash text')
        self.autosave.save_manifest({old_path: {'displayname': 'main.tex'}})
        self.autosave._deferred_paths.add(old_path)
        document = self.add_document(FakeDocument())

        # 新实例路径与旧崩溃条目不同；即使二者被错误地关联，保护集合
        # 也只允许显式恢复流程解除，普通 saved 信号不能清空旧条目。
        self.autosave.on_document_saved(document)

        self.assertTrue(os.path.exists(old_path))
        self.assertIn(old_path, self.autosave.load_manifest())

    def test_exit_before_startup_check_preserves_previous_crash_backup(self):
        self.autosave._recovery_check_complete = False
        temp_path = os.path.join(self.autosave.pathname, 'old.tex')
        with open(temp_path, 'w', encoding='utf-8') as file:
            file.write('crash recovery')
        self.autosave.save_manifest({temp_path: {'displayname': 'old.tex'}})

        self.assertFalse(self.autosave.cleanup_on_normal_exit())
        self.assertTrue(os.path.exists(temp_path))

    def test_normal_exit_refreshes_modified_backup_instead_of_deleting(self):
        document = self.add_document(FakeDocument())
        self.assertTrue(self.autosave.write_temp_file(document))
        temp_path = self.autosave.get_temp_filename(document)
        document.text = 'newer edits'

        self.assertFalse(self.autosave.cleanup_on_normal_exit())
        with open(temp_path, 'r', encoding='utf-8') as file:
            self.assertIn('newer edits', file.read())

        document.modified = False
        self.assertTrue(self.autosave.cleanup_on_normal_exit())
        self.assertFalse(os.path.exists(temp_path))
        self.assertFalse(os.path.exists(self.autosave.manifest_path))

    def test_cleanup_all_removes_unlisted_files(self):
        orphan = os.path.join(self.autosave.pathname, 'orphan.tmp')
        with open(orphan, 'w', encoding='utf-8') as file:
            file.write('orphan')
        self.autosave.save_manifest({})

        self.autosave.cleanup_all()
        self.assertFalse(os.path.exists(orphan))
        self.assertFalse(os.path.exists(self.autosave.manifest_path))


RecoveryService = _load_recovery_service()
RecoveryController = _load_recovery_controller(RecoveryService)
AutosaveRecoveryDialog = _load_recovery_dialog()


class RecoveryDocument:

    def __init__(self, filename=None, untitled_id=None, language='latex'):
        self.filename = filename
        self._untitled_id = untitled_id
        self.language = language
        self.modified = False
        self._content_pending = False
        self.load_calls = 0
        self.text = ''
        self.encoding = None
        self.bom = False
        self.line_ending = '\n'
        self.displayname = 'Untitled'
        self.active = False

    def get_filename(self):
        return self.filename

    def get_displayname(self):
        return self.filename or self.displayname

    def set_displayname(self, displayname):
        self.displayname = displayname

    def get_all_text(self):
        return self.text

    def set_buffer_content(self, text):
        self.text = text

    def invalidate_save_point(self):
        # 真实 Document 在恢复副本写入后作废保存点基线（副本尚未落盘，
        # 撤销回恢复文本不该被当成"已保存"）。
        self.save_point_invalidated = True

    def set_modified(self, modified):
        self.modified = modified

    @property
    def source_buffer(self):
        document = self

        class Buffer:
            @staticmethod
            def get_modified():
                return document.modified

            @staticmethod
            def set_modified(modified):
                document.modified = modified

        return Buffer()

    def _load_content_if_pending(self):
        self.load_calls += 1
        self._content_pending = False


class RecoveryWorkspace:

    def __init__(self, documents):
        self.open_documents = list(documents)
        self.created = []
        self.active_document = None
        self.change_codes = []

    def create_latex_document(self):
        document = RecoveryDocument(language='latex')
        self.created.append(document)
        return document

    def create_bibtex_document(self):
        document = RecoveryDocument(language='bibtex')
        self.created.append(document)
        return document

    def create_typst_document(self):
        document = RecoveryDocument(language='typst')
        self.created.append(document)
        return document

    def create_other_document(self):
        document = RecoveryDocument(language='other')
        self.created.append(document)
        return document

    def add_document(self, document):
        self.open_documents.append(document)

    def set_active_document(self, document):
        self.active_document = document

    # Observable 协议：控制器广播状态变化，欢迎页据此刷新区块。
    def connect(self, change_code, callback):
        pass

    def add_change_code(self, change_code, parameter=None):
        self.change_codes.append(change_code)


class RecoveryAutoSave:

    def __init__(self):
        self.adopted = []
        self.discarded = []
        self.deferred = None
        self.discarded_manifest = None
        # 磁盘上的清单：被 adopt / discard 的条目会从这里消失。
        self.manifest = {}

    def load_manifest(self):
        return dict(self.manifest)

    def adopt_recovery_path(self, document, temp_path):
        self.adopted.append((document, temp_path))
        self.manifest.pop(temp_path, None)
        return True

    def discard_recovery_path(self, document, temp_path):
        self.discarded = getattr(self, 'discarded', [])
        self.discarded.append((document, temp_path))
        self.manifest.pop(temp_path, None)
        return True

    def defer_recovery(self, manifest):
        self.deferred = dict(manifest)

    def discard_recovery(self, manifest):
        self.discarded_manifest = dict(manifest)
        for temp_path in manifest:
            self.manifest.pop(temp_path, None)
        return True


class AutosaveRestoreTest(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.autosave = RecoveryAutoSave()

    def make_backup(self, name, content='recovered text'):
        path = os.path.join(self.tempdir.name, name)
        with open(path, 'w', encoding='utf-8') as file:
            file.write(content)
        return path

    def make_service(self, documents, manifest):
        service = RecoveryService.__new__(RecoveryService)
        service.workspace = RecoveryWorkspace(documents)
        service.autosave = self.autosave
        service.manifest = dict(manifest)
        return service

    def make_controller(self, documents, manifest):
        controller = RecoveryController.__new__(RecoveryController)
        controller.workspace = RecoveryWorkspace(documents)
        controller.autosave = self.autosave
        controller.service = RecoveryService(
            controller.workspace, self.autosave)
        controller._pending = dict()
        return controller

    def test_different_named_backup_opens_copy_without_overwriting_session(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'newer session text'
        existing._content_pending = True
        backup = self.make_backup('backup.tex', 'recovered\r\nline')
        service = self.make_service([existing], {
            backup: {
                'original_filename': filename,
                'original_basename': 'main.tex',
                'language': 'latex',
            },
        })

        service.restore_all()

        self.assertEqual(existing.load_calls, 1)
        self.assertEqual(existing.text, 'newer session text')
        self.assertFalse(existing.modified)
        self.assertEqual(len(service.workspace.created), 1)
        recovered = service.workspace.created[0]
        self.assertEqual(recovered.text, 'recovered\r\nline')
        self.assertTrue(recovered.modified)
        self.assertEqual(recovered.line_ending, '\r\n')
        self.assertEqual(recovered.displayname, 'main.tex')
        self.assertIsNone(recovered.get_filename())
        self.assertEqual(service.workspace.active_document, recovered)
        self.assertEqual(self.autosave.adopted, [(recovered, backup)])

    def test_identical_session_content_discards_duplicate_without_new_tab(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'same content\r\n'
        backup = self.make_backup('backup.tex', 'same content\n')
        service = self.make_service([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })
        discarded = []
        service.autosave.discard_recovery_path = (
            lambda document, path: discarded.append((document, path)) or True)

        service.restore_all()

        self.assertEqual(discarded, [(existing, backup)])
        self.assertEqual(service.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [])

    def test_identical_dirty_content_is_adopted_not_just_discarded(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'same content'
        existing.modified = True
        backup = self.make_backup('backup.tex', 'same content')
        service = self.make_service([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })

        service.restore_all()

        self.assertEqual(self.autosave.adopted, [(existing, backup)])
        self.assertEqual(self.autosave.discarded, [])
        self.assertEqual(service.workspace.created, [])

    def test_modified_open_document_is_not_overwritten(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.modified = True
        backup = self.make_backup('backup.tex')
        service = self.make_service([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })

        service.restore_all()

        self.assertEqual(existing.text, '')
        self.assertEqual(len(service.workspace.created), 1)
        self.assertEqual(service.workspace.created[0].text, 'recovered text')

    def test_untitled_backup_matches_only_same_untitled_id(self):
        matching = RecoveryDocument(untitled_id='same-id')
        matching.text = 'recovered text'
        other = RecoveryDocument(untitled_id='other-id')
        backup = self.make_backup('untitled.tex')
        service = self.make_service([matching, other], {
            backup: {
                'original_filename': None,
                'untitled_id': 'same-id',
                'displayname': 'Unsaved notes',
                'language': 'latex',
            },
        })

        service.restore_all()

        self.assertEqual(matching.text, 'recovered text')
        self.assertEqual(other.text, '')
        self.assertEqual(service.workspace.created, [])

    def test_untitled_current_id_takes_priority_over_original_id(self):
        matching = RecoveryDocument(untitled_id='current-session-id')
        matching.text = 'recovered text'
        matching.modified = True
        backup = self.make_backup('untitled-second-crash.tex')
        service = self.make_service([matching], {
            backup: {
                'original_filename': None,
                'untitled_id': 'current-session-id',
                'original_untitled_id': 'first-crash-id',
                'language': 'latex',
            },
        })

        service.restore_all()

        self.assertEqual(service.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [(matching, backup)])

    def test_unreadable_entry_is_not_adopted_or_cleared(self):
        existing = RecoveryDocument(filename='/tmp/main.tex')
        missing = os.path.join(self.tempdir.name, 'missing.tex')
        service = self.make_service([existing], {
            missing: {'original_filename': '/tmp/main.tex', 'language': 'latex'},
        })

        service.restore_all()

        self.assertEqual(existing.text, '')
        self.assertEqual(service.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [])
        self.assertIn(missing, service.manifest)

    def test_matching_document_matches_path_and_untitled_id(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        named = RecoveryDocument(filename=filename)
        untitled = RecoveryDocument(untitled_id='uid-1')
        other = RecoveryDocument(untitled_id='uid-2')
        service = self.make_service([named, untitled, other], {})

        self.assertIs(
            service.matching_document({'original_filename': filename}), named)
        self.assertIs(
            service.matching_document({'untitled_id': 'uid-1'}), untitled)
        self.assertIsNone(
            service.matching_document({'untitled_id': 'uid-3'}))


class RecoveryEntrySurfaceTest(unittest.TestCase):
    '''启动不再弹模态框；恢复数据在用户决定前一直保留。'''

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.autosave = RecoveryAutoSave()

    def make_backup(self, name, content='recovered text'):
        path = os.path.join(self.tempdir.name, name)
        with open(path, 'w', encoding='utf-8') as file:
            file.write(content)
        return path

    def make_controller(self, documents=None):
        controller = RecoveryController.__new__(RecoveryController)
        controller.workspace = RecoveryWorkspace(documents or [])
        controller.autosave = self.autosave
        controller.service = RecoveryService(
            controller.workspace, self.autosave)
        controller._pending = dict()
        return controller

    def make_dialog(self, controller):
        dialog = AutosaveRecoveryDialog.__new__(AutosaveRecoveryDialog)
        dialog.workspace = controller.workspace
        dialog.service = controller.service
        dialog.view = None
        return dialog

    def test_startup_does_not_open_a_modal_dialog(self):
        source = SETZER_SOURCE.read_text(encoding='utf-8')
        self.assertIn('GLib.idle_add(self.check_autosave_recovery)', source)
        self.assertIn('manifest = autosave.get_recovery_manifest()', source)
        self.assertIn(
            'self.workspace.recovery.set_pending(manifest, autosave)', source)
        # 启动路径不再直接弹对话框。
        self.assertNotIn('dialog.run(manifest, autosave)', source)
        self.assertFalse(hasattr(AutosaveRecoveryDialog, 'run'))

    def test_pending_entries_are_kept_until_the_user_decides(self):
        backup = self.make_backup('pending.tex')
        manifest = {backup: {'displayname': 'pending.tex'}}
        self.autosave.manifest = dict(manifest)
        controller = self.make_controller()
        controller.workspace.recovery = controller

        controller.set_pending(manifest, self.autosave)

        self.assertTrue(controller.has_pending)
        self.assertEqual(len(controller.entries()), 1)
        # 用户决定之前，恢复数据既不删除也不从清单消失。
        self.assertTrue(os.path.exists(backup))
        self.assertIn(backup, self.autosave.load_manifest())

    def test_cancel_keeps_pending_entries(self):
        backup = self.make_backup('pending.tex')
        manifest = {backup: {'displayname': 'pending.tex'}}
        self.autosave.manifest = dict(manifest)
        controller = self.make_controller()
        controller.workspace.recovery = controller
        controller.set_pending(manifest, self.autosave)
        dialog = self.make_dialog(controller)

        class FakeDialog:
            def choose_finish(self, result):
                return 'cancel'

        dialog.dialog_process_response(FakeDialog(), None)

        self.assertEqual(self.autosave.deferred, manifest)
        self.assertTrue(controller.has_pending)
        self.assertTrue(os.path.exists(backup))

    def test_restore_clears_the_pending_entry(self):
        backup = self.make_backup('pending.tex')
        manifest = {backup: {'displayname': 'pending.tex'}}
        self.autosave.manifest = dict(manifest)
        controller = self.make_controller()
        controller.workspace.recovery = controller
        controller.set_pending(manifest, self.autosave)

        controller.restore_all()

        self.assertFalse(controller.has_pending)
        self.assertEqual(len(controller.workspace.created), 1)

    def test_discard_clears_the_pending_entry(self):
        backup = self.make_backup('pending.tex')
        manifest = {backup: {'displayname': 'pending.tex'}}
        self.autosave.manifest = dict(manifest)
        controller = self.make_controller()
        controller.workspace.recovery = controller
        controller.set_pending(manifest, self.autosave)

        controller.discard_all()

        self.assertFalse(controller.has_pending)
        self.assertEqual(self.autosave.discarded_manifest, manifest)

    def test_state_change_is_broadcast_to_the_surfaces(self):
        backup = self.make_backup('pending.tex')
        manifest = {backup: {'displayname': 'pending.tex'}}
        controller = self.make_controller()
        controller.workspace.recovery = controller

        controller.set_pending(manifest, self.autosave)

        self.assertIn(
            RecoveryController.CHANGE_CODE, controller.workspace.change_codes)


if __name__ == '__main__':
    builtins._ = lambda text: text
    unittest.main()
