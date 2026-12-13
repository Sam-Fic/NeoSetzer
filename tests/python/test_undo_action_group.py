#!/usr/bin/env python3
# coding: utf-8

'''Document 撤销分组与命令自包组的边界。

回归目标：行操作 / 全部替换 / 多光标等命令通过 `user_action_group()` 自包一层
begin/end_user_action 时，信号版 `_ensure_undo_group` 不得在其内部再叠一层应用组并
挂 500ms 定时器——否则命令结束后紧跟的打字会被并进同一条 undo（一次 Ctrl+Z 撤两件）。
同时修反向：进入命令前先关掉尚未落定的打字组。

用 AST 把三个方法从 document.py 抽出来跑，避免拉起整条 GTK 依赖链。
'''

import ast
import contextlib
from pathlib import Path
import unittest


class _FakeBuffer:

    def __init__(self):
        self.begin_count = 0
        self.end_count = 0
        self.depth = 0

    def begin_user_action(self):
        self.begin_count += 1
        self.depth += 1

    def end_user_action(self):
        self.end_count += 1
        self.depth -= 1


class _FakeSource:

    def __init__(self, glib):
        self.glib = glib

    def remove(self, source_id):
        self.glib.removed.append(source_id)


class _FakeGLib:

    def __init__(self):
        self.armed = 0
        self.removed = []
        self.Source = _FakeSource(self)

    def timeout_add(self, delay, callback):
        self.armed += 1
        return 'timer-%d' % self.armed


def _load_undo_methods():
    source_path = Path(__file__).parents[2] / 'setzer/document/document.py'
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    document_class = next(
        node for node in tree.body if isinstance(node, ast.ClassDef)
        and node.name == 'Document')
    wanted = {'_ensure_undo_group', '_close_undo_group', 'user_action_group'}
    methods = [
        node for node in document_class.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    found = {node.name for node in methods}
    assert found == wanted, 'missing methods: %s' % (wanted - found)
    module = ast.Module(body=methods, type_ignores=[])
    glib = _FakeGLib()
    namespace = {'GLib': glib, 'contextlib': contextlib}
    exec(compile(module, str(source_path), 'exec'), namespace)
    return namespace, glib


_NAMESPACE, _GLIB = _load_undo_methods()


class _FakeDocument:

    def __init__(self):
        self.source_buffer = _FakeBuffer()
        self._is_shutdown = False
        self._undo_group_depth = 0
        self._undo_timeout_id = None
        self._action_group_nesting = 0
        self.reconcile_count = 0

    def _reconcile_save_point(self):
        self.reconcile_count += 1

    def _on_undo_timeout(self):
        return False

    def reset(self):
        _GLIB.armed = 0
        _GLIB.removed = []


# 把抽出来的方法挂到类上成为绑定方法（实例属性不会自动传 self）。
_FakeDocument._ensure_undo_group = _NAMESPACE['_ensure_undo_group']
_FakeDocument._close_undo_group = _NAMESPACE['_close_undo_group']
_FakeDocument.user_action_group = _NAMESPACE['user_action_group']


class UndoActionGroupTest(unittest.TestCase):

    def setUp(self):
        self.doc = _FakeDocument()
        self.doc.reset()

    def test_command_suppresses_signal_group(self):
        # 命令组内触发的 insert-text 走 _ensure_undo_group：既不叠组也不 arm 定时器。
        with self.doc.user_action_group():
            self.doc._ensure_undo_group()
            self.doc._ensure_undo_group()
            self.assertEqual(self.doc.source_buffer.begin_count, 1)
            self.assertEqual(_GLIB.armed, 0)
        self.assertEqual(self.doc.source_buffer.depth, 0)

    def test_no_lingering_group_after_command(self):
        with self.doc.user_action_group():
            pass
        self.assertEqual(self.doc._action_group_nesting, 0)
        self.assertEqual(self.doc.source_buffer.depth, 0)
        self.assertIsNone(self.doc._undo_timeout_id)
        # 命令结束后打字应另起一条新 undo（第二次 begin），而非并进命令组。
        self.doc._ensure_undo_group()
        self.assertEqual(self.doc.source_buffer.begin_count, 2)
        self.assertEqual(_GLIB.armed, 1)

    def test_entry_closes_pending_typing_group(self):
        # 反向合并：先打字开组，紧接着执行命令时命令入口必须先关掉打字组。
        self.doc._ensure_undo_group()
        self.assertEqual(self.doc.source_buffer.begin_count, 1)
        begin_before = self.doc.source_buffer.begin_count
        end_before = self.doc.source_buffer.end_count
        with self.doc.user_action_group():
            self.assertEqual(self.doc.source_buffer.end_count, end_before + 1)
            self.assertEqual(self.doc.source_buffer.begin_count, begin_before + 1)
            self.assertEqual(self.doc.source_buffer.depth, 1)
        self.assertEqual(self.doc.source_buffer.depth, 0)

    def test_exception_closes_group_and_disarms_nesting(self):
        with self.assertRaises(RuntimeError):
            with self.doc.user_action_group():
                raise RuntimeError('boom')
        self.assertEqual(self.doc._action_group_nesting, 0)
        self.assertEqual(
            (self.doc.source_buffer.begin_count, self.doc.source_buffer.end_count,
             self.doc.source_buffer.depth), (1, 1, 0))
        # 异常后打字仍能开新组。
        self.doc._ensure_undo_group()
        self.assertEqual(self.doc.source_buffer.begin_count, 2)

    def test_command_reconciles_save_point(self):
        # 程序化写入不再经 500ms 定时器做保存点对账，改由助手退出时直接补一次。
        with self.doc.user_action_group():
            pass
        self.assertEqual(self.doc.reconcile_count, 1)


if __name__ == '__main__':
    unittest.main()
