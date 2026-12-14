#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
#
# 回归测试：用户确认「从磁盘重载」时文件恰好已被删除。
#
# 修复前 Document.populate_from_filename 会把 filename 清成 None，而
# DocumentController.reload_after_external_change 不检查返回值，继续
# set_modified(False)、安排 auto-build，最后 update_save_date() 对 None
# 调 getmtime()。结果是原路径被静默清掉、文档进入未命名/未修改状态。
#
# 与 test_line_ending.py 同范式：按 AST 从生产源码提取方法执行，不复制实现。
# 被测方法只依赖 os / ServiceLocator / DialogLocator，可用替身，故本文件
# gi-free，能在无显示环境直接跑。

import ast
import os
from pathlib import Path
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_SOURCE = ROOT / 'setzer' / 'document' / 'document.py'
CONTROLLER_SOURCE = ROOT / 'setzer' / 'document' / 'document_controller.py'


def _load_methods(path, class_name, names, extra_namespace=None):
    '''提取类里的若干方法，返回 {name: 未绑定函数}。'''
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    nodes = [node for node in cls.body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    found = {node.name for node in nodes}
    missing = set(names) - found
    if missing:
        raise AssertionError('methods not found in %s: %s'
                             % (class_name, sorted(missing)))
    namespace = {'os': os}
    if extra_namespace:
        namespace.update(extra_namespace)
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=nodes, type_ignores=[])), str(path), 'exec'), namespace)
    return {name: getattr(namespace[name], '__func__', namespace[name])
            for name in names}


class _PopulateDocument:
    '''populate_from_filename 所需的最小 self。'''

    def __init__(self, filename):
        self.filename = filename
        self.loads = []

    def _load_file_content(self, preserve_view=False):
        self.loads.append(preserve_view)


class _Statusbar:
    def __init__(self):
        self.warnings = []
        self.cleared = 0

    def show_disk_warning(self, kind):
        self.warnings.append(kind)

    def clear_disk_warning(self):
        self.cleared += 1


class _Buffer:
    def __init__(self):
        self.modified_calls = []

    def set_modified(self, value):
        self.modified_calls.append(value)


class _SaveDateDocument:
    def __init__(self, filename):
        self.filename = filename
        self.save_date = 12345
        self.statusbar = _Statusbar()


class _ReloadDocument:
    '''reload_after_external_change 所需的最小 document。'''

    def __init__(self, filename, reload_result):
        self.filename = filename
        self._reload_result = reload_result
        self.preserve_view_calls = []
        self.source_buffer = _Buffer()
        self.statusbar = _Statusbar()
        self.save_date_updates = 0
        self.save_point_invalidations = 0

    def populate_from_filename(self, preserve_view=False):
        self.preserve_view_calls.append(preserve_view)
        return self._reload_result

    def update_save_date(self):
        self.save_date_updates += 1

    def invalidate_save_point(self):
        self.save_point_invalidations += 1


class _Workspace:
    def __init__(self):
        self.loading_depth = 0
        self.builds = []
        self.auto_build = types.SimpleNamespace(
            schedule_build_for_reload=self._schedule_build)

    def _schedule_build(self, document):
        self.builds.append(document)

    def _loading_start(self):
        self.loading_depth += 1

    def _loading_finish(self):
        self.loading_depth -= 1


class _ServiceLocator:
    def __init__(self, workspace):
        self._workspace = workspace

    def get_workspace(self):
        return self._workspace


class _Dialog:
    def __init__(self, name, runs):
        self._name = name
        self._runs = runs

    def run(self, parameters):
        self._runs.append((self._name, parameters))


class _DialogLocator:
    def __init__(self):
        self.runs = []

    def get_dialog(self, name):
        return _Dialog(name, self.runs)


class _Controller:
    pass


class PopulateFromFilenameTests(unittest.TestCase):

    def setUp(self):
        self._methods = _load_methods(
            DOCUMENT_SOURCE, 'Document', ['populate_from_filename'])
        self._populate = self._methods['populate_from_filename']
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)

    def test_missing_file_keeps_filename_and_buffer(self):
        path = os.path.join(self._dir.name, 'gone.tex')
        document = _PopulateDocument(path)

        self.assertFalse(self._populate(document))

        self.assertEqual(document.filename, path,
                         '文件不存在不能把已打开文档的路径清掉')
        self.assertEqual(document.loads, [],
                         '文件不存在时不能整篇重写缓冲区')

    def test_existing_file_still_loads(self):
        path = os.path.join(self._dir.name, 'present.tex')
        Path(path).write_text('hello\n', encoding='utf-8')
        document = _PopulateDocument(path)

        self.assertTrue(self._populate(document))
        self.assertEqual(document.loads, [False])
        self.assertEqual(document.filename, path)


class UpdateSaveDateTests(unittest.TestCase):

    def setUp(self):
        self._methods = _load_methods(
            DOCUMENT_SOURCE, 'Document', ['update_save_date'])
        self._update = self._methods['update_save_date']

    def test_unnamed_document_does_not_raise(self):
        document = _SaveDateDocument(None)
        document.save_date = 99

        self._update(document)

        self.assertIsNone(document.save_date)
        self.assertEqual(document.statusbar.cleared, 0,
                         '文件仍缺失时删除警告必须保留')

    def test_missing_file_does_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            document = _SaveDateDocument(
                os.path.join(directory, 'gone.tex'))

            self._update(document)

        self.assertIsNone(document.save_date)
        self.assertEqual(document.statusbar.cleared, 0,
                         '文件已删除时不能清除删除警告')

    def test_named_document_reads_mtime(self):
        with tempfile.NamedTemporaryFile(suffix='.tex') as handle:
            document = _SaveDateDocument(handle.name)
            self._update(document)
            self.assertAlmostEqual(document.save_date,
                                   os.path.getmtime(handle.name))
        self.assertEqual(document.statusbar.cleared, 1)


class ReloadAfterExternalChangeTests(unittest.TestCase):

    def _make_controller(self, reload_result):
        workspace = _Workspace()
        dialogs = _DialogLocator()
        methods = _load_methods(
            CONTROLLER_SOURCE, 'DocumentController',
            ['reload_after_external_change', '_enter_deleted_on_disk_state'],
            {'ServiceLocator': _ServiceLocator(workspace),
             'DialogLocator': dialogs})
        document = _ReloadDocument('/tmp/active.tex', reload_result)
        controller = _Controller()
        controller.document = document
        controller.deleted_on_disk_dialog_shown_after_last_save = False
        controller.changed_on_disk_dialog_shown_after_last_change = True
        for name, function in methods.items():
            setattr(controller, name, types.MethodType(function, controller))
        return controller, document, workspace, dialogs

    def test_deleted_file_keeps_buffer_and_shows_save_as_dialog(self):
        controller, document, workspace, dialogs = self._make_controller(False)

        self.assertFalse(controller.reload_after_external_change())

        self.assertEqual(document.filename, '/tmp/active.tex',
                         '重载失败必须保留原路径')
        self.assertEqual(document.preserve_view_calls, [True])
        self.assertEqual(document.source_buffer.modified_calls, [True],
                         '内容只剩内存副本，必须标脏')
        self.assertEqual(document.save_point_invalidations, 1)
        self.assertEqual(document.save_date_updates, 0,
                         '不能对已删除的文件推进 save_date')
        self.assertEqual(workspace.builds, [],
                         '磁盘上没有文件，不能安排构建')
        self.assertEqual(workspace.loading_depth, 0)
        self.assertEqual(document.statusbar.warnings, ['deleted'])
        self.assertEqual(dialogs.runs,
                         [('document_deleted_on_disk',
                           {'document': document})],
                         '应弹出含「另存为 / 保留」的删除决策框')
        self.assertTrue(
            controller.deleted_on_disk_dialog_shown_after_last_save)
        self.assertFalse(
            controller.changed_on_disk_dialog_shown_after_last_change)

    def test_silent_reload_only_sets_deleted_state(self):
        controller, document, workspace, dialogs = self._make_controller(False)

        self.assertFalse(
            controller.reload_after_external_change(show_deleted_dialog=False))

        self.assertEqual(dialogs.runs, [],
                         '后台静默重载不应抢焦点弹框')
        self.assertEqual(document.statusbar.warnings, ['deleted'])
        self.assertEqual(document.source_buffer.modified_calls, [True])
        self.assertEqual(workspace.builds, [])

    def test_successful_reload_keeps_old_behavior(self):
        controller, document, workspace, dialogs = self._make_controller(True)

        self.assertTrue(controller.reload_after_external_change())

        self.assertEqual(document.source_buffer.modified_calls, [False])
        self.assertEqual(document.save_point_invalidations, 0)
        self.assertEqual(document.save_date_updates, 1)
        self.assertEqual(workspace.builds, [document])
        self.assertEqual(workspace.loading_depth, 0)
        self.assertEqual(dialogs.runs, [])
        self.assertFalse(
            controller.deleted_on_disk_dialog_shown_after_last_save)
        self.assertFalse(
            controller.changed_on_disk_dialog_shown_after_last_change)

    def test_unnamed_document_is_ignored(self):
        controller, document, workspace, dialogs = self._make_controller(True)
        document.filename = None

        self.assertFalse(controller.reload_after_external_change())

        self.assertEqual(dialogs.runs, [])
        self.assertEqual(document.preserve_view_calls, [])
        self.assertEqual(document.source_buffer.modified_calls, [])
        self.assertEqual(workspace.loading_depth, 0)


if __name__ == '__main__':
    unittest.main()
