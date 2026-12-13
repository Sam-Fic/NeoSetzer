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
import tempfile
import unittest

from setzer.helpers import persistence
from setzer.helpers.file_io import read_text_with_encoding


ROOT = Path(__file__).resolve().parents[2]
AUTO_SAVE_SOURCE = ROOT / 'setzer/workspace/auto_save/auto_save.py'
RECOVERY_SOURCE = ROOT / 'setzer/dialogs/autosave_recovery/autosave_recovery.py'
SETZER_SOURCE = ROOT / 'setzer.in'


def _class_nodes(source, class_name):
    tree = ast.parse(source.read_text(encoding='utf-8'))
    class_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name)
    helper_nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == '_prepend_bom_for_autosave'
    ]
    return [class_node] + helper_nodes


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


def _load_recovery_class():
    namespace = {
        'os': os,
        'GLib': _FakeGLib,
        'Adw': None,
        'Gtk': None,
        'ellipsize_row_title': lambda row: None,
        'read_text_with_encoding': read_text_with_encoding,
        '_': lambda text: text,
    }
    module = ast.Module(
        body=_class_nodes(RECOVERY_SOURCE, 'AutosaveRecoveryDialog'),
        type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),
                 str(RECOVERY_SOURCE), 'exec'), namespace)
    return namespace['AutosaveRecoveryDialog']


class _FakeSource:

    @staticmethod
    def remove(source_id):
        return True


class _FakeGLib:

    Source = _FakeSource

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


AutosaveRecoveryDialog = _load_recovery_class()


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


class RecoveryAutoSave:

    def __init__(self):
        self.adopted = []
        self.discarded = []
        self.deferred = None
        self.discarded_manifest = None

    def adopt_recovery_path(self, document, temp_path):
        self.adopted.append((document, temp_path))

    def discard_recovery_path(self, document, temp_path):
        self.discarded = getattr(self, 'discarded', [])
        self.discarded.append((document, temp_path))
        return True

    def defer_recovery(self, manifest):
        self.deferred = dict(manifest)

    def discard_recovery(self, manifest):
        self.discarded_manifest = dict(manifest)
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

    def make_dialog(self, documents, manifest):
        dialog = AutosaveRecoveryDialog.__new__(AutosaveRecoveryDialog)
        dialog.workspace = RecoveryWorkspace(documents)
        dialog.autosave = self.autosave
        dialog.manifest = manifest
        return dialog

    def test_different_named_backup_opens_copy_without_overwriting_session(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'newer session text'
        existing._content_pending = True
        backup = self.make_backup('backup.tex', 'recovered\r\nline')
        dialog = self.make_dialog([existing], {
            backup: {
                'original_filename': filename,
                'original_basename': 'main.tex',
                'language': 'latex',
            },
        })

        dialog.restore_all()

        self.assertEqual(existing.load_calls, 1)
        self.assertEqual(existing.text, 'newer session text')
        self.assertFalse(existing.modified)
        self.assertEqual(len(dialog.workspace.created), 1)
        recovered = dialog.workspace.created[0]
        self.assertEqual(recovered.text, 'recovered\r\nline')
        self.assertTrue(recovered.modified)
        self.assertEqual(recovered.line_ending, '\r\n')
        self.assertEqual(recovered.displayname, 'main.tex')
        self.assertIsNone(recovered.get_filename())
        self.assertEqual(dialog.workspace.active_document, recovered)
        self.assertEqual(self.autosave.adopted, [(recovered, backup)])

    def test_identical_session_content_discards_duplicate_without_new_tab(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'same content\r\n'
        backup = self.make_backup('backup.tex', 'same content\n')
        dialog = self.make_dialog([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })
        discarded = []
        dialog.autosave.discard_recovery_path = (
            lambda document, path: discarded.append((document, path)) or True)

        dialog.restore_all()

        self.assertEqual(discarded, [(existing, backup)])
        self.assertEqual(dialog.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [])

    def test_identical_dirty_content_is_adopted_not_just_discarded(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.text = 'same content'
        existing.modified = True
        backup = self.make_backup('backup.tex', 'same content')
        dialog = self.make_dialog([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })

        dialog.restore_all()

        self.assertEqual(self.autosave.adopted, [(existing, backup)])
        self.assertEqual(self.autosave.discarded, [])
        self.assertEqual(dialog.workspace.created, [])

    def test_modified_open_document_is_not_overwritten(self):
        filename = os.path.join(self.tempdir.name, 'main.tex')
        existing = RecoveryDocument(filename=filename)
        existing.modified = True
        backup = self.make_backup('backup.tex')
        dialog = self.make_dialog([existing], {
            backup: {'original_filename': filename, 'language': 'latex'},
        })

        dialog.restore_all()

        self.assertEqual(existing.text, '')
        self.assertEqual(len(dialog.workspace.created), 1)
        self.assertEqual(dialog.workspace.created[0].text, 'recovered text')

    def test_untitled_backup_matches_only_same_untitled_id(self):
        matching = RecoveryDocument(untitled_id='same-id')
        matching.text = 'recovered text'
        other = RecoveryDocument(untitled_id='other-id')
        backup = self.make_backup('untitled.tex')
        dialog = self.make_dialog([matching, other], {
            backup: {
                'original_filename': None,
                'untitled_id': 'same-id',
                'displayname': 'Unsaved notes',
                'language': 'latex',
            },
        })

        dialog.restore_all()

        self.assertEqual(matching.text, 'recovered text')
        self.assertEqual(other.text, '')
        self.assertEqual(dialog.workspace.created, [])

    def test_untitled_current_id_takes_priority_over_original_id(self):
        matching = RecoveryDocument(untitled_id='current-session-id')
        matching.text = 'recovered text'
        matching.modified = True
        backup = self.make_backup('untitled-second-crash.tex')
        dialog = self.make_dialog([matching], {
            backup: {
                'original_filename': None,
                'untitled_id': 'current-session-id',
                'original_untitled_id': 'first-crash-id',
                'language': 'latex',
            },
        })

        dialog.restore_all()

        self.assertEqual(dialog.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [(matching, backup)])

    def test_unreadable_entry_is_not_adopted_or_cleared(self):
        existing = RecoveryDocument(filename='/tmp/main.tex')
        missing = os.path.join(self.tempdir.name, 'missing.tex')
        dialog = self.make_dialog([existing], {
            missing: {'original_filename': '/tmp/main.tex', 'language': 'latex'},
        })

        dialog.restore_all()

        self.assertEqual(existing.text, '')
        self.assertEqual(dialog.workspace.created, [])
        self.assertEqual(self.autosave.adopted, [])
        self.assertIn(missing, dialog.manifest)

    def test_cancel_defers_all_entries(self):
        backup = self.make_backup('backup.tex')
        manifest = {backup: {'displayname': 'main.tex'}}
        dialog = self.make_dialog([], manifest)

        class FakeDialog:
            def choose_finish(self, result):
                return 'cancel'

        dialog.dialog_process_response(FakeDialog(), None)
        self.assertEqual(self.autosave.deferred, manifest)

    def test_startup_and_quit_wiring_is_present(self):
        source = SETZER_SOURCE.read_text(encoding='utf-8')
        self.assertIn('GLib.idle_add(self.check_autosave_recovery)', source)
        self.assertIn('manifest = autosave.get_recovery_manifest()', source)
        self.assertIn("dialog.run(manifest, autosave)", source)
        self.assertIn('self.workspace.auto_save.cleanup_on_normal_exit()', source)


if __name__ == '__main__':
    builtins._ = lambda text: text
    unittest.main()
