#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# coding: utf-8

'''回归测试：书签的内容锚点持久化与程序化重载重锚。

背景：书签曾只按行号持久化（load_bookmarks_from_data 越界静默丢弃、无内容
锚点），git pull 在文件前部增删行后重开文档书签静默错位；会话内自动重载时
insert/delete 信号把整篇 set_text 当增量编辑，书签全部塌缩错乱；懒加载文档
在 buffer 为空时恢复书签被行数过滤全部丢弃。

需要 GTK 环境；无显示环境（CI headless）自动跳过。
'''

import os
import sys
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


def _lines(*texts):
    return '\n'.join(texts)


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class TestBookmarksPersistenceAnchors(unittest.TestCase):

    def _build(self, text):
        from setzer.document.bookmarks.bookmarks import Bookmarks

        class Doc:
            def __init__(self, source_buffer):
                self.source_buffer = source_buffer
                self._loading_from_disk = False
                self._content_pending = False

        doc = Doc(GtkSource.Buffer())
        doc.source_buffer.set_text(text)
        bookmarks = Bookmarks(doc)
        return doc, bookmarks

    def test_legacy_int_format_keeps_old_behavior(self):
        '''旧格式 list[int]：仅行号过滤，越界丢弃。'''
        doc, bookmarks = self._build(_lines('a', 'b', 'c'))
        bookmarks.load_bookmarks_from_data([1, 2, 5, -1])
        self.assertEqual(bookmarks.get_bookmarks(), [1, 2])

    def test_persistence_format_has_text_anchor(self):
        '''新格式：每项带该行文本快照。'''
        doc, bookmarks = self._build(_lines('a', 'b', 'c'))
        bookmarks.toggle_bookmark(1)
        data = bookmarks.get_data_for_persistence()
        self.assertEqual(data, [{'line': 1, 'text': 'b'}])

    def test_anchor_survives_external_prepend(self):
        '''外部改动前插 2 行后重开：书签重锚到内容所在行，不错位。'''
        doc, bookmarks = self._build(_lines('x', 'y', 'target', 'z'))
        bookmarks.toggle_bookmark(2)
        data = bookmarks.get_data_for_persistence()

        # 模拟 git pull 后重开：新 buffer 前插两行
        doc2, bookmarks2 = self._build(_lines('new1', 'new2', 'x', 'y', 'target', 'z'))
        bookmarks2.load_bookmarks_from_data(data)
        self.assertEqual(bookmarks2.get_bookmarks(), [4])

    def test_anchor_dropped_when_content_deleted(self):
        '''书签所在行内容被删除：该锚点无匹配，丢弃；其余保留。'''
        doc, bookmarks = self._build(_lines('a', 'keep', 'gone', 'b'))
        bookmarks.add_bookmark(1)
        bookmarks.add_bookmark(2)
        data = bookmarks.get_data_for_persistence()

        doc2, bookmarks2 = self._build(_lines('a', 'keep', 'b'))
        bookmarks2.load_bookmarks_from_data(data)
        self.assertEqual(bookmarks2.get_bookmarks(), [1])

    def test_duplicate_text_resolves_to_nearest(self):
        '''同文本多行：重锚取距原行号最近者。'''
        doc, bookmarks = self._build(_lines('dup', 'filler', 'dup'))
        bookmarks.toggle_bookmark(2)
        data = bookmarks.get_data_for_persistence()

        # 新内容：原第 2 行前多一个 dup（第 0 行），另一个 dup 移到第 3 行
        doc2, bookmarks2 = self._build(_lines('dup', 'dup', 'filler', 'x'))
        bookmarks2.load_bookmarks_from_data(data)
        self.assertEqual(bookmarks2.get_bookmarks(), [1])

    def test_reload_signal_guard_and_snapshot_restore(self):
        '''程序化重载：读盘期间信号回调跳过（不塌缩），快照重锚修正位置。'''
        doc, bookmarks = self._build(_lines('a', 'b', 'target', 'c'))
        bookmarks.toggle_bookmark(2)

        snapshot = bookmarks.snapshot_anchors()
        # 模拟 _load_file_content 的整篇写入序列（前插 2 行）
        new_text = _lines('n1', 'n2', 'a', 'b', 'target', 'c')
        doc._loading_from_disk = True
        try:
            doc.source_buffer.set_text(new_text)
        finally:
            doc._loading_from_disk = False
        # 守卫：重载瞬间位置保持旧值（不塌缩到 0）
        self.assertEqual(bookmarks.get_bookmarks(), [2])
        bookmarks.restore_from_anchors(snapshot)
        self.assertEqual(bookmarks.get_bookmarks(), [4])

    def test_user_edit_still_shifts_bookmarks(self):
        '''真实编辑（非读盘）仍走增量平移。'''
        doc, bookmarks = self._build(_lines('a', 'b', 'target'))
        bookmarks.toggle_bookmark(2)
        doc.source_buffer.insert(doc.source_buffer.get_start_iter(), 'pre\n')
        self.assertEqual(bookmarks.get_bookmarks(), [3])

    def test_converged_anchors_deduplicated(self):
        '''两条锚点重锚到同一行时去重。'''
        doc, bookmarks = self._build(_lines('dup', 'x', 'dup'))
        bookmarks.add_bookmark(0)
        bookmarks.add_bookmark(2)
        data = bookmarks.get_data_for_persistence()

        # 新内容只剩一个 dup：两条锚点都收敛到第 0 行
        doc2, bookmarks2 = self._build(_lines('dup', 'x'))
        bookmarks2.load_bookmarks_from_data(data)
        self.assertEqual(bookmarks2.get_bookmarks(), [0])

    def test_pending_restore_deferred_for_lazy_document(self):
        '''懒加载：内容未就绪只暂存；持久化写回原样暂存数据；就绪后应用。'''
        doc, bookmarks = self._build('')
        doc._content_pending = True
        data = [{'line': 3, 'text': 'target'}]
        bookmarks.load_bookmarks_from_data(data)
        self.assertEqual(bookmarks.get_bookmarks(), [])
        self.assertTrue(bookmarks.has_pending_restore())
        # 未应用期间保存：原样写回，不被空状态覆盖
        self.assertEqual(bookmarks.get_data_for_persistence(), data)

        # 内容就绪（_load_content_if_pending 先清标志再载入）
        doc._content_pending = False
        doc.source_buffer.set_text(_lines('a', 'b', 'c', 'target', 'd'))
        bookmarks.apply_pending_restore()
        self.assertFalse(bookmarks.has_pending_restore())
        self.assertEqual(bookmarks.get_bookmarks(), [3])

    def test_apply_pending_restore_ignores_pending_flag(self):
        '''apply_pending_restore 由内容已就绪的调用方触发，直接应用，
        不因 _content_pending 残留 True 而再次暂存。'''
        doc, bookmarks = self._build('')
        doc._content_pending = True
        bookmarks.load_bookmarks_from_data([{'line': 1, 'text': 'b'}])
        doc.source_buffer.set_text(_lines('a', 'b'))
        # 故意不清标志，模拟边缘路径
        bookmarks.apply_pending_restore()
        self.assertEqual(bookmarks.get_bookmarks(), [1])
        self.assertFalse(bookmarks.has_pending_restore())

    def test_corrupt_entries_ignored(self):
        '''状态文件混入非法项（None / 缺 line）：跳过不炸。'''
        doc, bookmarks = self._build(_lines('a', 'b', 'c'))
        bookmarks.load_bookmarks_from_data(
            [None, {'text': 'b'}, {'line': 'x', 'text': 'b'}, 'y', 1])
        self.assertEqual(bookmarks.get_bookmarks(), [1])


if __name__ == '__main__':
    unittest.main()
