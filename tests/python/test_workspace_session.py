#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：.stzs 会话文件读取（双路径 + 受限反序列化）
#
# workspace.py 的 load_documents_from_session_file 调用
# helpers.persistence.try_migrate_session_file_pickle 实现双路径读取。
# 本测试直接验证 persistence 层的行为，并构造真实 .stzs 数据结构
# 验证往返保真。

import ast
import json
import os
from pathlib import Path
import pickle
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, call

from setzer.helpers.persistence import (
    save_json, try_migrate_session_file_pickle, RestrictedUnpickler,
)


WORKSPACE_SOURCE = (
    Path(__file__).resolve().parents[2] / 'setzer/workspace/workspace.py'
)


def _workspace_methods(*names, extra_globals=None):
    tree = ast.parse(WORKSPACE_SOURCE.read_text(encoding='utf-8'))
    workspace = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == 'Workspace')
    selected = [node for node in workspace.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('Missing Workspace methods: {}'.format(sorted(missing)))
    namespace = {'os': os}
    if extra_globals:
        namespace.update(extra_globals)
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(WORKSPACE_SOURCE), 'exec'),
         namespace)
    return {name: namespace[name] for name in names}


def make_legacy_session_data():
    '''构造一个旧版 .stzs 文件应有的数据结构（基于 workspace.save_session）。'''
    return {
        'open_documents': {
            '/home/user/doc.tex': {
                'filename': '/home/user/doc.tex',
                'last_activated': 1700000000.5,
                'cursor_offset': 42,
                'scroll_offset': 12.5,
                'folded_regions': [
                    {'starting_line': 5, 'ending_line': 10},
                    {'starting_line': 20, 'ending_line': 30},
                ],
            },
        },
        'active_document_filename': '/home/user/doc.tex',
        'root_document_filename': '/home/user/doc.tex',
        'window_state': {
            'show_symbols': True,
            'show_document_structure': False,
            'show_preview': True,
            'show_build_log': False,
        },
    }


def make_new_session_data():
    '''新版 .stzs（JSON）数据结构，与 legacy 相同（结构无变化）。'''
    return make_legacy_session_data()


class TestStzsReadPaths(unittest.TestCase):

    def test_read_legacy_pickle_stzs(self):
        legacy = make_legacy_session_data()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'session.stzs')
            with open(p, 'wb') as f:
                pickle.dump(legacy, f)
            data, was_pickle = try_migrate_session_file_pickle(p)
            self.assertTrue(was_pickle)
            self.assertEqual(data, legacy)
            # 关键字段完整保留
            self.assertIn('/home/user/doc.tex', data['open_documents'])
            self.assertEqual(
                data['open_documents']['/home/user/doc.tex']['folded_regions'],
                [{'starting_line': 5, 'ending_line': 10},
                 {'starting_line': 20, 'ending_line': 30}],
            )

    def test_read_new_json_stzs(self):
        new_data = make_new_session_data()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'session.stzs')
            save_json(p, new_data)
            data, was_pickle = try_migrate_session_file_pickle(p)
            self.assertFalse(was_pickle)
            self.assertEqual(data, new_data)

    def test_malicious_stzs_rejected(self):
        # 构造 RCE payload：GLOBAL os.system + 'rm -rf /' + REDUCE
        malicious = (
            b"\x80\x04\x95\x23\x00\x00\x00\x00\x00\x00\x00"
            b"\x8c\x02os\x94\x8c\x06system\x94\x93\x94"
            b"\x8c\x08rm -rf /\x85R."
        )
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'evil.stzs')
            with open(p, 'wb') as f:
                f.write(malicious)
            data, was_pickle = try_migrate_session_file_pickle(p)
            self.assertIsNone(data)
            self.assertTrue(was_pickle)

    def test_json_preferred_over_pickle_when_both_paths_applicable(self):
        # 同一 .stzs 路径不可能同时是合法 JSON 和 pickle（pickle 字节流不是
        # 合法 JSON），但若文件内容是合法 JSON，was_pickle 应为 False
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'session.stzs')
            with open(p, 'w') as f:
                json.dump({'open_documents': {}}, f)
            data, was_pickle = try_migrate_session_file_pickle(p)
            self.assertFalse(was_pickle)
            self.assertEqual(data, {'open_documents': {}})


class TestRestrictedUnpicklerForSession(unittest.TestCase):

    def test_session_with_tuple_survives_restricted_unpickler(self):
        # 旧 .stzs 中可能含 tuple（如 cursor_offset 的位置元组）
        data = {'positions': (1, 2, 3), 'open_documents': {}}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'session.stzs')
            with open(p, 'wb') as f:
                pickle.dump(data, f)
            with open(p, 'rb') as f:
                loaded = RestrictedUnpickler(f).load()
            self.assertEqual(loaded, data)
            self.assertIsInstance(loaded['positions'], tuple)

    def test_session_with_set_survives_restricted_unpickler(self):
        data = {'filenames': {'a.tex', 'b.tex'}, 'open_documents': {}}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'session.stzs')
            with open(p, 'wb') as f:
                pickle.dump(data, f)
            with open(p, 'rb') as f:
                loaded = RestrictedUnpickler(f).load()
            self.assertEqual(loaded['filenames'], {'a.tex', 'b.tex'})


class TestStartupSessionDeduplication(unittest.TestCase):
    def setUp(self):
        methods = _workspace_methods(
            'populate_from_disk', 'get_document_by_filename',
            '_session_root_filenames', '_session_document_items',
            '_restore_project_directories', '_canonical_filename')
        self.populate = methods['populate_from_disk']
        self.get_document = methods['get_document_by_filename']
        self.session_root_filenames = methods['_session_root_filenames'].__func__
        self.session_document_items = methods['_session_document_items'].__func__
        self.restore_project_directories = methods['_restore_project_directories']
        self.canonical_filename = methods['_canonical_filename'].__func__

    def make_workspace(self, existing):
        workspace = types.SimpleNamespace()
        workspace.open_documents = [existing] if existing is not None else []
        workspace._load_workspace_data = Mock(return_value={
            'open_documents': {
                '/project/main.tex': {
                    'filename': '/project/main.tex',
                    'last_activated': 10.0,
                    'cursor_offset': 42,
                },
            },
            'untitled_documents': {},
            # main.tex 在会话中不是活跃文档，恢复时应走懒加载分支。
            'active_document_filename': '/project/other.tex',
            'root_document_filename': '/project/main.tex',
        })
        workspace._restore_recent_entries = Mock()
        workspace._loading_start = Mock()
        workspace._loading_finish = Mock()
        workspace._restore_document_state = Mock()
        workspace.create_document_from_filename = Mock()
        workspace.help_panel = types.SimpleNamespace(search_results_blank=[])
        workspace.recently_opened_documents = {}
        workspace.add_change_code = Mock()
        workspace.get_document_by_filename = types.MethodType(
            self.get_document, workspace)
        workspace._session_root_filenames = self.session_root_filenames
        workspace._session_document_items = self.session_document_items
        workspace._restore_project_directories = types.MethodType(
            self.restore_project_directories, workspace)
        workspace._canonical_filename = self.canonical_filename
        workspace.project_directories = []
        return workspace

    def test_restore_reuses_already_open_command_line_document(self):
        existing = Mock()
        existing.get_filename.return_value = '/project/main.tex'
        workspace = self.make_workspace(existing)

        self.populate(workspace)

        workspace.create_document_from_filename.assert_not_called()
        workspace._restore_document_state.assert_called_once()
        self.assertIs(workspace._restore_document_state.call_args.args[0], existing)
        self.assertEqual(
            workspace._restore_document_state.call_args.args[1]['cursor_offset'], 42)
        self.assertEqual(len(workspace.open_documents), 1)

    def test_restore_still_creates_documents_that_are_not_open(self):
        created = Mock()
        created.get_filename.return_value = '/project/main.tex'
        workspace = self.make_workspace(None)
        workspace.create_document_from_filename.return_value = created

        self.populate(workspace)

        workspace.create_document_from_filename.assert_called_once_with(
            '/project/main.tex', lazy=True,
            with_loading_indicator=False, attach_preview=False)
        restored = workspace._restore_document_state.call_args.args[0]
        self.assertIs(restored, created)


class TestWorkspaceMissingDocumentHandling(unittest.TestCase):
    '''缺失文件必须在关闭旧文档之前被发现并交还用户决定。'''

    @staticmethod
    def _payload(*filenames, active=None):
        return {
            'open_documents': {
                filename: {
                    'filename': filename,
                    'last_activated': float(index),
                }
                for index, filename in enumerate(filenames)
            },
            'active_document_filename': active or filenames[0],
        }

    def make_workspace(self, migrate_return):
        methods = _workspace_methods(
            '_session_document_available',
            '_session_document_entries',
            '_relocated_session_filename',
            '_session_root_filenames',
            '_restore_project_directories', '_canonical_filename',
            'inspect_session_file',
            'load_documents_from_session_file',
            '_rollback_session_documents',
            extra_globals={
                'try_migrate_session_file_pickle': Mock(return_value=migrate_return),
                'ngettext': lambda singular, plural, count: (
                    singular if count == 1 else plural),
                '_': lambda text: text,
                'is_ai_agent_enabled': lambda settings: False,
                'git_available': lambda: False,
                'sys': sys,
            })
        workspace = types.SimpleNamespace()
        workspace.open_documents = []
        workspace.active_document = None
        workspace.root_document = None
        workspace.typst_root_document = None
        workspace.settings = types.SimpleNamespace()
        workspace._loading_start = Mock()
        workspace._loading_finish = Mock()
        workspace._notify_session_load_error = Mock()
        workspace._remember_workspace_file = Mock()
        workspace._restore_document_state = Mock()
        workspace.set_active_document = Mock()
        workspace.remove_document = Mock()
        workspace.create_document_from_filename = Mock()

        for name in ('_session_document_available',
                     '_session_document_entries',
                     '_relocated_session_filename',
                     '_session_root_filenames', '_canonical_filename'):
            function = methods[name]
            if isinstance(function, staticmethod):
                function = function.__func__
            setattr(workspace, name, function)
        for name in ('inspect_session_file',
                     'load_documents_from_session_file',
                     '_restore_project_directories',
                     '_rollback_session_documents'):
            function = methods[name]
            if isinstance(function, staticmethod):
                function = function.__func__
            setattr(workspace, name, types.MethodType(function, workspace))
        return workspace

    def test_inspect_lists_missing_documents_without_changing_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            present = os.path.join(directory, 'present.tex')
            absent = os.path.join(directory, 'absent.tex')
            Path(present).write_text('present', encoding='utf-8')
            data = self._payload(present, absent)
            workspace = self.make_workspace((data, False))

            result, missing = workspace.inspect_session_file('/tmp/workspace.stzs')

            self.assertIs(result, data)
            self.assertEqual(missing, [absent])
            self.assertEqual(workspace.open_documents, [])
            workspace._notify_session_load_error.assert_not_called()

    def test_inspect_reports_malformed_workspace(self):
        data = {'open_documents': []}
        workspace = self.make_workspace((data, False))

        result, missing = workspace.inspect_session_file('/tmp/workspace.stzs')

        self.assertIsNone(result)
        self.assertEqual(missing, [])
        workspace._notify_session_load_error.assert_called_once()

    def test_load_refuses_to_create_anything_when_a_file_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            present = os.path.join(directory, 'present.tex')
            absent = os.path.join(directory, 'absent.tex')
            Path(present).write_text('present', encoding='utf-8')
            data = self._payload(present, absent)
            workspace = self.make_workspace((data, False))

            loaded = workspace.load_documents_from_session_file(
                '/tmp/workspace.stzs', data=data)

            self.assertFalse(loaded)
            workspace.create_document_from_filename.assert_not_called()
            workspace._notify_session_load_error.assert_called_once()

    def test_load_returns_false_when_all_documents_are_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, 'first.tex')
            second = os.path.join(directory, 'second.tex')
            data = self._payload(first, second)
            workspace = self.make_workspace((data, False))

            # 即使调用方误传 skip_missing，也不能把“全部失效”当成打开成功。
            loaded = workspace.load_documents_from_session_file(
                '/tmp/workspace.stzs', data=data, skip_missing=True)

            self.assertFalse(loaded)
            workspace.create_document_from_filename.assert_not_called()
            workspace._notify_session_load_error.assert_called_once()

    def test_load_opens_only_available_documents_after_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            present = os.path.join(directory, 'present.tex')
            absent = os.path.join(directory, 'absent.tex')
            Path(present).write_text('present', encoding='utf-8')
            data = self._payload(present, absent, active=present)
            workspace = self.make_workspace((data, False))
            document = Mock()
            document.get_filename.return_value = present
            workspace.create_document_from_filename.return_value = document

            loaded = workspace.load_documents_from_session_file(
                '/tmp/workspace.stzs', data=data, skip_missing=True)

            self.assertTrue(loaded)
            workspace.create_document_from_filename.assert_called_once_with(
                present, lazy=False,
                with_loading_indicator=False, attach_preview=True)
            workspace.set_active_document.assert_called_once_with(document)
            workspace._remember_workspace_file.assert_called_once_with(
                '/tmp/workspace.stzs')

    def test_load_uses_relocated_path_for_missing_document(self):
        with tempfile.TemporaryDirectory() as directory:
            present = os.path.join(directory, 'present.tex')
            absent = os.path.join(directory, 'absent.tex')
            relocated = os.path.join(directory, 'relocated.tex')
            Path(present).write_text('present', encoding='utf-8')
            Path(relocated).write_text('relocated', encoding='utf-8')
            data = self._payload(present, absent, active=absent)
            workspace = self.make_workspace((data, False))
            document = Mock()
            document.get_filename.return_value = relocated
            workspace.create_document_from_filename.return_value = document

            loaded = workspace.load_documents_from_session_file(
                '/tmp/workspace.stzs', data=data,
                relocated_files={absent: relocated})

            self.assertTrue(loaded)
            self.assertEqual(
                workspace.create_document_from_filename.call_args_list[1],
                call(
                    relocated, lazy=False,
                    with_loading_indicator=False, attach_preview=True))
            restored_item = workspace._restore_document_state.call_args.args[1]
            self.assertEqual(restored_item['filename'], relocated)
            workspace.set_active_document.assert_called_once_with(document)

    def test_load_rolls_back_created_documents_on_midway_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, 'first.tex')
            second = os.path.join(directory, 'second.tex')
            Path(first).write_text('first', encoding='utf-8')
            Path(second).write_text('second', encoding='utf-8')
            data = self._payload(first, second, active=first)
            workspace = self.make_workspace((data, False))
            document = Mock()
            document.get_filename.return_value = first
            workspace.open_documents = [document]

            def create_document(filename, **kwargs):
                if filename == first:
                    return document
                raise OSError(filename)

            workspace.create_document_from_filename.side_effect = create_document

            loaded = workspace.load_documents_from_session_file(
                '/tmp/workspace.stzs', data=data)

            self.assertFalse(loaded)
            workspace.remove_document.assert_called_once_with(
                document, confirmed=True)
            workspace._notify_session_load_error.assert_called_once()


class TestLazyDocumentRestoreOrder(unittest.TestCase):
    '''懒加载文档必须先标记 _content_pending 再 add_document。

    add_document 会立即调 DocumentSettings.load_document_state；书签/批注
    的持久化数据只有看到 _content_pending 才会暂存、等正文载入后按内容
    锚点重锚。顺序反了会在空缓冲区上解析锚点，重启后书签全部消失。
    '''

    def test_schedule_lazy_load_runs_before_add_document(self):
        methods = _workspace_methods('create_document_from_filename')
        order = []

        class FakeDocument:
            def __init__(self):
                self._content_pending = False

            def set_filename(self, filename):
                self.filename = filename

            def schedule_lazy_load(self):
                self._content_pending = True
                order.append(('schedule_lazy_load', self._content_pending))

        document = FakeDocument()

        class FakeWorkspace:
            def create_other_document(self):
                return document

            def add_document(self, doc):
                # add_document 内的 load_document_state 要看到 pending=True
                order.append(('add_document', doc._content_pending))

        for name, function in methods.items():
            setattr(FakeWorkspace, name, function)

        result = FakeWorkspace().create_document_from_filename(
            '/tmp/note.txt', lazy=True, with_loading_indicator=False)

        self.assertIs(result, document)
        self.assertEqual(order, [
            ('schedule_lazy_load', True),
            ('add_document', True),
        ])


if __name__ == '__main__':
    unittest.main()
