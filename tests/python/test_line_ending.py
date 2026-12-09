#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
#
# 单元测试：换行符检测与保存时还原。
#
# 直接用 AST 从生产源码提取 Document 的方法（与 test_git_ai_commit 同范式），
# 不复制实现，生产逻辑改动会直接反映到测试结果：
# - Document._detect_line_ending：LF / CRLF / CR / 空文件 / 混合的检测优先级
# - Document.save_to_disk：写入前统一为 LF，再按 self.line_ending 还原
#
# Document 类整体需要 GTK，这里只提取这两个方法执行。

import ast
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import tempfile
import unittest

DOCUMENT_SOURCE = (
    Path(__file__).resolve().parents[2] / 'setzer' / 'document' / 'document.py')


def _load_method(name):
    '''提取 Document 的单个方法并返回未绑定函数（staticmethod 已拆包）。'''
    tree = ast.parse(DOCUMENT_SOURCE.read_text(encoding='utf-8'))
    document = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'Document')
    method = next(node for node in document.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = {'os': os}
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=[method], type_ignores=[])), str(DOCUMENT_SOURCE), 'exec'),
        namespace)
    value = namespace[name]
    return getattr(value, '__func__', value)


detect_line_ending = _load_method('_detect_line_ending')
save_to_disk = _load_method('save_to_disk')


class _FakeDocument:
    '''save_to_disk 所需的最小 self：真实文件读写 + 换行符状态。'''

    def __init__(self, filename, text, line_ending):
        self.filename = filename
        self._text = text
        self.line_ending = line_ending
        self.file_encoding = 'utf-8'
        self.has_bom = False
        self._content_pending = False
        self._save_error_notified = False
        self.controller = SimpleNamespace(
            deleted_on_disk_dialog_shown_after_last_save=False)
        self.source_buffer = SimpleNamespace(set_modified=lambda value: None)
        self.change_codes = []

    def get_all_text(self):
        return self._text

    def _load_content_if_pending(self):
        raise AssertionError('懒加载不该在保存时被触发')

    def _prepend_bom(self, encoded, encoding):
        return b'\xef\xbb\xbf' + encoded

    def _show_save_error_toast(self, message):
        raise AssertionError('保存不该失败：' + message)

    def update_save_date(self):
        pass

    def add_change_code(self, code):
        self.change_codes.append(code)


# 直接复用生产的换行还原逻辑，避免测试里复刻一份实现。
_FakeDocument._get_text_for_save = _load_method('_get_text_for_save')


class TestDetectLineEnding(unittest.TestCase):
    '''_detect_line_ending 优先级：CRLF > CR > LF，空文件 LF。'''

    def test_lf_file(self):
        self.assertEqual(detect_line_ending(b'line1\nline2\nline3\n'), '\n')

    def test_crlf_file(self):
        self.assertEqual(detect_line_ending(b'line1\r\nline2\r\nline3\r\n'), '\r\n')

    def test_cr_file(self):
        self.assertEqual(detect_line_ending(b'line1\rline2\rline3\r'), '\r')

    def test_empty_file(self):
        self.assertEqual(detect_line_ending(b''), '\n')

    def test_single_line_no_ending(self):
        self.assertEqual(detect_line_ending(b'hello world'), '\n')

    def test_mixed_crlf_and_cr_prefers_crlf(self):
        # CRLF 含 CR 子串，必须先判 CRLF，否则会误判为 CR。
        self.assertEqual(detect_line_ending(b'line1\r\nline2\rline3\r\n'), '\r\n')

    def test_only_cr_without_lf(self):
        self.assertEqual(detect_line_ending(b'line1\rline2\rline3'), '\r')


class TestSaveRestoresLineEnding(unittest.TestCase):
    '''save_to_disk：GtkTextBuffer 的 LF 内容写回原换行符格式。'''

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'test.tex')

    def _save(self, text, line_ending):
        document = _FakeDocument(self.path, text, line_ending)
        self.assertTrue(save_to_disk(document, show_toast=False))
        self.assertEqual(document.change_codes, ['saved'])
        with open(self.path, 'rb') as f:
            return f.read()

    def test_crlf_restored(self):
        raw = self._save('line1\nline2_modified\nline3\n', '\r\n')
        self.assertEqual(raw, b'line1\r\nline2_modified\r\nline3\r\n')

    def test_cr_restored(self):
        raw = self._save('line1\nline2_modified\nline3\n', '\r')
        self.assertEqual(raw, b'line1\rline2_modified\rline3\r')
        self.assertNotIn(b'\n', raw)

    def test_lf_unchanged(self):
        raw = self._save('line1\nline2_modified\nline3\n', '\n')
        self.assertEqual(raw, b'line1\nline2_modified\nline3\n')

    def test_missing_trailing_newline_preserved(self):
        raw = self._save('line1\nline2\nline3', '\r\n')
        self.assertEqual(raw, b'line1\r\nline2\r\nline3')

    def test_existing_crlf_in_buffer_is_not_doubled(self):
        # 防御性归一化：缓冲区若混入 CRLF，不得写回成 CRCRLF。
        raw = self._save('line1\r\nline2\n', '\r\n')
        self.assertEqual(raw, b'line1\r\nline2\r\n')
        self.assertNotIn(b'\r\r', raw)


if __name__ == '__main__':
    unittest.main()
