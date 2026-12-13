#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# coding: utf-8

'''回归测试：保存点判定在**真实** GtkSource.Buffer 上的行为。

test_save_point.py 用 stub buffer 验逻辑分支；本文件验的是那些只有真缓冲区
才能暴露的前提，一旦破坏，保存点会**静默失效**（表现为"`*` 该灭的时候不灭"），
比崩溃更难发现：

1. `get_char_count()` 必须与 `len(get_all_text())` 同口径——预筛依赖它，
   口径一偏，比对永远走不到，功能等于没做；含 astral 字符（emoji）与 `\\r`
   的口径尤其关键，因为 GTK4 的缓冲区**原样保留** `\\r`。
2. 用户实际症状的复现：保存之后应用还会施加标签改动（构建诊断、代码折叠、
   搜索高亮、批注、拼写波浪线）。GTK 的 modified 判的是「撤销栈位置是否等于
   `set_modified(FALSE)` 时记录的栈位」，标签改动把栈位挪走后，Ctrl+Z 回到与
   保存点一字不差的正文，modified 仍是 True。`_reconcile_save_point` 必须
   在这种情况下把标志清掉。
3. 重做（redo）离开保存点后再撤销回来，标志要能来回翻转。

需要 GTK 环境；无显示环境（CI headless）自动跳过。
'''

import ast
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

DOCUMENT = os.path.join(REPO, 'setzer', 'document', 'document.py')
METHOD_NAMES = ('get_all_text', 'capture_save_point', 'invalidate_save_point',
                '_reconcile_save_point', 'on_modified_change')


def document_methods():
    '''从真实 Document 里取出保存点相关方法（不构造 Document 本体）。'''
    with open(DOCUMENT, 'r', encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Document')
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in METHOD_NAMES]
    missing = set(METHOD_NAMES) - {node.name for node in selected}
    assert not missing, 'document.py 缺少方法：{}'.format(missing)
    namespace = {'os': os}
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=selected, type_ignores=[])), DOCUMENT, 'exec'), namespace)
    return {name: namespace[name] for name in METHOD_NAMES}


class _Doc:
    '''把真 buffer 和真方法拼成一个最小 Document。'''

    def __init__(self, filename='/tmp/save-point-probe.tex'):
        self.source_buffer = GtkSource.Buffer()
        self.filename = filename
        self._save_point_text = None
        self._dirty_unverified = False
        self._is_shutdown = False
        self._loading_from_disk = False
        for name, method in document_methods().items():
            setattr(self, name, (
                lambda m: lambda *a, **k: m(self, *a, **k))(method))
        # Document 继承的 Observable 接口，测试里只需记录。
        self.change_codes = []
        # 与 Document.__init__ 的接线一致：闩锁由 modified-changed 置位。
        self.source_buffer.connect('modified-changed', self.on_modified_change)

    def add_change_code(self, code, *args):
        self.change_codes.append(code)

    def load(self, text):
        '''模拟打开文件：整篇写入 + 清脏 + 建立基线。'''
        self.source_buffer.begin_irreversible_action()
        self.source_buffer.set_text(text)
        self.source_buffer.end_irreversible_action()
        self.source_buffer.set_modified(False)
        self.capture_save_point()

    def type_text(self, text):
        '''模拟一次打字（一个 user action 组，与应用的 500ms 合并同构）。'''
        self.source_buffer.begin_user_action()
        self.source_buffer.insert(self.source_buffer.get_end_iter(), text)
        self.source_buffer.end_user_action()

    def save(self):
        self.source_buffer.set_modified(False)
        self.capture_save_point()

    def text(self):
        return self.get_all_text()


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class BufferSemanticsTests(unittest.TestCase):
    '''预筛所依赖的缓冲区口径。'''

    def test_char_count_matches_len_of_full_text(self):
        for sample in ('one\ntwo\n', 'a\r\nb\rc', 'naïve ünïcödé\n',
                       'emoji 🧪 ZWJ 👨‍👩‍👧\n', 'tab\there\n', ''):
            buffer = GtkSource.Buffer()
            buffer.set_text(sample)
            full = buffer.get_text(buffer.get_start_iter(),
                                   buffer.get_end_iter(), True)
            self.assertEqual(buffer.get_char_count(), len(full),
                             'char_count 与全文长度口径不一致：{!r}'.format(sample))

    def test_buffer_keeps_carriage_returns_verbatim(self):
        # 基线必须取缓冲区文本而不是磁盘/编码文本，正因如此。
        buffer = GtkSource.Buffer()
        buffer.set_text('a\r\nb')
        full = buffer.get_text(buffer.get_start_iter(),
                               buffer.get_end_iter(), True)
        self.assertEqual(full, 'a\r\nb')


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class SavePointUndoTests(unittest.TestCase):

    def test_undo_after_post_save_tag_change_clears_flag(self):
        doc = _Doc()
        doc.load('one\n')
        doc.type_text(' typed')
        doc.save()                                  # 基线 = 'one\n typed'
        tag = doc.source_buffer.create_tag('diag', foreground='red')
        doc.source_buffer.apply_tag(
            tag, doc.source_buffer.get_start_iter(),
            doc.source_buffer.get_end_iter())       # 保存后的诊断/折叠标签
        doc.type_text(' more')
        doc.source_buffer.undo()                    # Ctrl+Z 撤掉 ' more'
        self.assertEqual(doc.text(), 'one\n typed')
        # 到这里就是用户看到的 bug：内容与保存点完全一致，标志还挂着。
        doc._reconcile_save_point()
        self.assertFalse(doc.source_buffer.get_modified(),
                         '内容已回到保存点，modified 必须被清掉')

    def test_plain_undo_cycle_clears_flag(self):
        doc = _Doc()
        doc.load('one\n')
        doc.type_text(' A')
        doc._reconcile_save_point()
        self.assertTrue(doc.source_buffer.get_modified())
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertFalse(doc.source_buffer.get_modified())

    def test_redo_leaves_save_point_and_undo_returns(self):
        doc = _Doc()
        doc.load('base\n')
        doc.type_text(' X')
        doc.save()                                  # 基线 = 'base\n X'
        doc.type_text(' Y')
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertFalse(doc.source_buffer.get_modified())
        doc.source_buffer.redo()
        doc._reconcile_save_point()
        self.assertTrue(doc.source_buffer.get_modified())
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertFalse(doc.source_buffer.get_modified())

    def test_crlf_document_roundtrip_clears_flag(self):
        doc = _Doc()
        doc.load('one\r\ntwo\r\n')
        doc.type_text(' edit')
        doc._reconcile_save_point()
        self.assertTrue(doc.source_buffer.get_modified())
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertEqual(doc.text(), 'one\r\ntwo\r\n')
        self.assertFalse(doc.source_buffer.get_modified(),
                         'CRLF 文档同样要能识别"回到保存点"')

    def test_untitled_document_never_auto_clears(self):
        doc = _Doc(filename=None)
        doc.source_buffer.set_text('starter\n')
        doc.source_buffer.set_modified(False)     # 新建未命名文档视为干净，无基线
        doc.type_text(' typed')
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertEqual(doc.text(), 'starter\n')
        self.assertTrue(doc.source_buffer.get_modified(),
                        '未命名文档编辑后必须保持脏，直到首次保存')

    def test_invalidate_blocks_auto_clear(self):
        doc = _Doc()
        doc.load('one\n')
        doc.type_text(' typed')
        doc.invalidate_save_point()                 # 例如：磁盘文件被外部删除
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertEqual(doc.text(), 'one\n')
        self.assertTrue(doc.source_buffer.get_modified())
        # 真正保存 / 读盘之后判定恢复。
        doc.save()
        doc.type_text(' z')
        doc.source_buffer.undo()
        doc._reconcile_save_point()
        self.assertFalse(doc.source_buffer.get_modified())


if __name__ == '__main__':
    unittest.main()
