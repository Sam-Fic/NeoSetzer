#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# coding: utf-8

'''回归测试：已打开文档重载时保留光标位置（外部改动自动重载 / 对话框重载 / git discard）。

背景：Document._load_file_content 原为「首次打开 / 会话恢复」设计，无条件
place_cursor(0, 0)。外部程序（git pull、同步盘、格式化）改动磁盘后 auto-reload
复用同一路径，用户正在第 N 行编辑却被弹回第 1 行。preserve_view=True 让重载
复用 _restore_* 恢复链路跳回原位。

需要 GTK 环境；无显示环境（CI headless）自动跳过。
'''

import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')

from gi.repository import Gtk, GtkSource

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = True
except Exception:
    gtk_ready = False


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class TestReloadPreservesView(unittest.TestCase):

    def _build_doc(self, filename):
        from setzer.document.document import Document

        # 直接继承 Document 但不跑 __init__（避免建 view/parser/窗口），
        # 只补齐 _load_file_content 用到的属性，方法全部复用真实实现。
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
        return doc

    def test_preserve_view_keeps_cursor_at_same_offset(self):
        '''preserve_view=True：新内容共享旧前缀时，光标停在原 offset 而非回到 0。'''
        old = '\n'.join('line %d' % i for i in range(200))
        new = old + '\nappended by external tool\nsecond appended line'
        with tempfile.NamedTemporaryFile('w', suffix='.tex', delete=False) as f:
            f.write(new)
            path = f.name
        try:
            doc = self._build_doc(path)
            # 模拟文档已打开：缓冲区是旧内容，光标停在第 100 行偏移处。
            doc.source_buffer.set_text(old)
            cursor_offset = len('\n'.join('line %d' % i for i in range(100))) + 3
            doc.source_buffer.place_cursor(
                doc.source_buffer.get_iter_at_offset(cursor_offset))

            doc._load_file_content(preserve_view=True)

            self.assertEqual(doc.source_buffer.get_text(
                doc.source_buffer.get_start_iter(),
                doc.source_buffer.get_end_iter(), False), new)
            actual = doc.source_buffer.get_iter_at_mark(
                doc.source_buffer.get_insert()).get_offset()
            self.assertEqual(actual, cursor_offset, '重载后光标未保持在原位')
            self.assertFalse(doc.source_buffer.get_modified())
            # 恢复属性用后即清，避免残留影响后续普通打开。
            self.assertIsNone(getattr(doc, '_restore_cursor_offset', None))
        finally:
            os.unlink(path)

    def test_no_preserve_resets_cursor_to_top(self):
        '''preserve_view=False（首次打开 / 会话恢复默认）：光标回到 (0, 0)。'''
        content = '\n'.join('line %d' % i for i in range(50))
        with tempfile.NamedTemporaryFile('w', suffix='.tex', delete=False) as f:
            f.write(content)
            path = f.name
        try:
            doc = self._build_doc(path)
            doc._load_file_content(preserve_view=False)
            actual = doc.source_buffer.get_iter_at_mark(
                doc.source_buffer.get_insert()).get_offset()
            self.assertEqual(actual, 0, '默认重载应将光标置于文档开头')
        finally:
            os.unlink(path)

    def test_undo_stack_cleared_after_reload(self):
        '''重载仍清空撤销栈（选定行为）：irreversible action 后不可撤销。'''
        old = 'alpha\nbeta\ngamma'
        new = 'alpha\nbeta\ngamma\nexternal delta'
        with tempfile.NamedTemporaryFile('w', suffix='.tex', delete=False) as f:
            f.write(new)
            path = f.name
        try:
            doc = self._build_doc(path)
            doc.source_buffer.set_text(old)
            # 制造一次可撤销的用户编辑（set_text 本身不计入撤销栈）。
            doc.source_buffer.begin_user_action()
            doc.source_buffer.insert(doc.source_buffer.get_end_iter(),
                                     '\nuser typed')
            doc.source_buffer.end_user_action()
            self.assertTrue(doc.source_buffer.get_can_undo(),
                            '前置：用户编辑后应可撤销')

            doc._load_file_content(preserve_view=True)

            self.assertFalse(doc.source_buffer.get_can_undo(),
                             '重载应清空撤销栈')
        finally:
            os.unlink(path)


if __name__ == '__main__':
    unittest.main()
