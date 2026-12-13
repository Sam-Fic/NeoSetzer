#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
#
# 单元测试：换行符检测与保存时还原。
#
# 直接用 AST 从生产源码提取 Document 的方法（与 test_git_ai_commit 同范式），
# 不复制实现，生产逻辑改动会直接反映到测试结果：
# - Document._detect_line_ending：LF / CRLF / CR / 空文件 / 混合的多数表决判定
# - Document.set_line_ending：就地统一缓冲区行尾（真实 GtkSource.Buffer，含
#   modified 信号、行数不变量与 undo 单步回退）
# - Document.save_to_disk：写入按 self.line_ending 统一；原子替换（中断不毁
#   文件、不改权限、内容未变不落盘）
#
# Document 类整体需要 GTK，这里只提取这几个方法执行。

import ast
import errno
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from setzer.helpers import persistence

DOCUMENT_SOURCE = (
    Path(__file__).resolve().parents[2] / 'setzer' / 'document' / 'document.py')


def _load_method(name, extra_namespace=None):
    '''提取 Document 的单个方法并返回未绑定函数（staticmethod 已拆包）。'''
    tree = ast.parse(DOCUMENT_SOURCE.read_text(encoding='utf-8'))
    document = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'Document')
    method = next(node for node in document.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = {'os': os}
    if extra_namespace:
        namespace.update(extra_namespace)
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=[method], type_ignores=[])), str(DOCUMENT_SOURCE), 'exec'),
        namespace)
    value = namespace[name]
    return getattr(value, '__func__', value)


detect_line_ending = _load_method('_detect_line_ending')
save_to_disk = _load_method('save_to_disk')
set_line_ending = _load_method('set_line_ending')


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

    def capture_save_point(self):
        # save_to_disk 成功后登记保存点基线（缓冲区文本，非磁盘编码结果）；
        # 本用例只验换行符还原，记下来即可。
        self.save_point_text = self._text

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
    '''_detect_line_ending：终止符多数表决，平票 LF > CRLF > CR，无终止符 LF。'''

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
        # 计数：2 个 CRLF 对 1 个裸 CR，CRLF 占多数胜出（也顺带证明 \r\n
        # 不会被拆成 \r 与 \n 各计一次）。
        self.assertEqual(detect_line_ending(b'line1\r\nline2\rline3\r\n'), '\r\n')

    def test_one_stray_crlf_in_a_lf_file_stays_lf(self):
        # 回归：按"见过一次 \r\n 就算 CRLF 文件"判定会把整篇改写成 CRLF。
        raw = b'line\n' * 2002 + b'windows\r\n'
        self.assertEqual(detect_line_ending(raw), '\n')

    def test_one_stray_lf_in_a_crlf_file_stays_crlf(self):
        raw = b'line\r\n' * 2002 + b'unix\n'
        self.assertEqual(detect_line_ending(raw), '\r\n')

    def test_tie_prefers_lf(self):
        self.assertEqual(detect_line_ending(b'a\r\nb\nc\n'), '\n')

    def test_tie_between_crlf_and_cr_picks_crlf(self):
        # 没有 LF 参选时，CRLF 仍优先于已成古董的裸 CR。
        self.assertEqual(detect_line_ending(b'a\r\nb\rc'), '\r\n')

    def test_lone_cr_can_still_win(self):
        self.assertEqual(detect_line_ending(b'a\rb\rc\nd'), '\r')

    def test_only_cr_without_lf(self):
        self.assertEqual(detect_line_ending(b'line1\rline2\rline3'), '\r')


class TestSaveUnifiesToDominantEnding(unittest.TestCase):
    '''混合文件保存只动杂散那几行，不整篇改写。'''

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'mixed.tex')

    def test_stray_crlf_line_is_the_only_one_rewritten(self):
        # 模拟打开一个 2003 行、其中 1 行是 CRLF 的文件后的缓冲区状态：
        # GTK4 的 buffer 原样保留 \r，用户只改了另一行。
        lines = ['line {}'.format(i) for i in range(2002)]
        buffer_text = '\n'.join(lines[:1000]) + '\r\n' + \
            '\n'.join(lines[1000:]) + '\nmodified\n'
        document = _FakeDocument(self.path, buffer_text,
                                 detect_line_ending(buffer_text.encode()))
        self.assertEqual(document.line_ending, '\n')
        self.assertTrue(save_to_disk(document, show_toast=False))
        with open(self.path, 'rb') as f:
            written = f.read()
        self.assertEqual(written.count(b'\r'), 0)
        self.assertEqual(written.count(b'\n'), buffer_text.count('\n'))

    def test_counts_refresh_after_save(self):
        # 保存之后磁盘就是统一过的：计数必须跟着刷新，否则文档属性会一直停在
        # 载入时那份「Mixed on disk」旧状态。
        from setzer.helpers.line_ending import count_line_endings
        buffer_text = ''.join('line {}\n'.format(i) for i in range(200)) + 'stray\r\n'
        document = _FakeDocument(self.path, buffer_text, '\n')
        document._line_ending_counts = count_line_endings(buffer_text.encode())
        self.assertTrue(document._line_ending_counts.is_mixed)
        self.assertTrue(save_to_disk(document, show_toast=False))
        self.assertFalse(document._line_ending_counts.is_mixed)
        self.assertEqual(document._line_ending_counts.lf, 201)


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


class _ToastRecordingDocument(_FakeDocument):
    '''允许保存失败并记录 toast，用于验证写盘中断的留痕。'''

    def _show_save_error_toast(self, message):
        self.save_error = message


class TestSetLineEnding(unittest.TestCase):
    '''set_line_ending：就地统一缓冲区行尾，置脏、行数不失真、一步可撤销。

    用真实 GtkSource.Buffer 跑：这段逻辑的价值全在缓冲区行为上（终止符替换、
    modified 信号、undo），mock 出来就只剩测我自己的 if。
    '''

    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            gi.require_version('GtkSource', '5')
            from gi.repository import GtkSource
        except Exception as error:                        # pragma: no cover
            raise unittest.SkipTest('需要 GtkSource 5：{0}'.format(error))
        cls.Buffer = GtkSource.Buffer

    def _document(self, text, ending='\n', enable_undo=False):
        buffer = self.Buffer()
        if enable_undo:
            buffer.set_enable_undo(True)
        buffer.set_text(text)
        buffer.set_modified(False)          # 模拟载入完成后的干净基线
        closed = []

        def close_undo_group():
            # 生产 _close_undo_group 的最小等价物：开过组才收尾，并记下调用次数。
            if doc._undo_group_depth > 0:
                buffer.end_user_action()
                doc._undo_group_depth = 0
            closed.append('close')

        doc = SimpleNamespace(
            line_ending=ending, source_buffer=buffer,
            # set_line_ending 只用这两个既有成员成组，不碰 GLib 定时器。
            _undo_group_depth=0, _closed_groups=closed,
            _close_undo_group=close_undo_group,
            get_all_text=lambda: buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), False))
        doc.set_line_ending = lambda value: set_line_ending(doc, value)
        return doc, buffer

    def _buffer_text(self, buffer):
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def test_unifies_in_place_and_marks_dirty(self):
        doc, buffer = self._document('a\r\nb\nc\n')
        self.assertFalse(buffer.get_modified())
        self.assertTrue(doc.set_line_ending('\r\n'))
        self.assertEqual(self._buffer_text(buffer), 'a\r\nb\r\nc\r\n')
        self.assertEqual(doc.line_ending, '\r\n')
        self.assertTrue(buffer.get_modified())
        # 入口收掉用户尚未落定的打字组，收尾合上自己这一组。
        self.assertEqual(doc._closed_groups, ['close', 'close'])
        self.assertEqual(doc._undo_group_depth, 0)

    def test_line_count_survives_crlf_to_lf(self):
        doc, buffer = self._document('a\r\nb\r\nc\r\n')
        before = buffer.get_line_count()
        doc.set_line_ending('\n')
        self.assertEqual(buffer.get_line_count(), before)
        self.assertEqual(self._buffer_text(buffer), 'a\nb\nc\n')

    def test_undo_reverts_whole_conversion_in_one_step(self):
        mixed = 'a\r\nb\nc\r\n'
        doc, buffer = self._document(mixed, enable_undo=True)
        doc.set_line_ending('\n')
        self.assertEqual(self._buffer_text(buffer), 'a\nb\nc\n')
        buffer.undo()
        self.assertEqual(self._buffer_text(buffer), mixed)

    def test_no_edit_when_buffer_already_uses_target(self):
        doc, buffer = self._document('a\nb\n', enable_undo=True)
        self.assertFalse(doc.set_line_ending('\n'))
        self.assertFalse(buffer.get_modified())
        self.assertEqual(doc.line_ending, '\n')

    def test_disk_composition_untouched_until_save(self):
        # _line_ending_counts 说的是磁盘上的构成；改缓冲区不该动它，
        # 否则文档属性会在还没落盘时就报"已经是 CRLF 了"。
        from setzer.helpers.line_ending import count_line_endings
        doc, buffer = self._document('a\nb\n')
        doc._line_ending_counts = count_line_endings(b'a\r\nb\r\n')
        doc.set_line_ending('\r\n')
        self.assertEqual(tuple(doc._line_ending_counts), (2, 0, 0))
        self.assertEqual(self._buffer_text(buffer), 'a\r\nb\r\n')

    def test_unknown_ending_rejected(self):
        doc, buffer = self._document('a\nb\n')
        self.assertFalse(doc.set_line_ending('\n\r'))
        self.assertEqual(doc.line_ending, '\n')
        self.assertEqual(self._buffer_text(buffer), 'a\nb\n')


class _FakeGLib:
    '''只接管 timeout_add / Source.remove：计时器由用例显式引爆。

    生产里 500ms 定时器是"用户停顿"信号，等真实时钟既慢又不稳定；这里把
    pending 列表摊开，让用例复现"计时器在命令之后才落定"的时序。
    '''

    def __init__(self):
        self.pending = {}
        self._next_id = 0
        outer = self

        class _Source:
            @staticmethod
            def remove(source_id):
                return outer.pending.pop(source_id, None) is not None

        self.Source = _Source

    def timeout_add(self, _interval, callback):
        self._next_id += 1
        self.pending[self._next_id] = callback
        return self._next_id

    def fire_all(self):
        # 回调返回 False 时 GLib 自行移除 source（生产的 _on_undo_timeout 即如此）。
        for source_id, callback in list(self.pending.items()):
            self.pending.pop(source_id, None)
            if callback():
                self.pending[source_id] = callback


class TestSetLineEndingUndoGrouping(unittest.TestCase):
    '''成组纪律：行尾转换自成一步 undo，既不被前一次打字吞并，也不吞并后一次打字。

    把生产的 _ensure_undo_group / _close_undo_group / _on_undo_timeout 与
    set_line_ending 一起接到真实 GtkSource.Buffer 的 insert-text / delete-range
    上，用 _FakeGLib 手动引爆 500ms 计时器——复现应用内的真实时序。裸
    begin/end_user_action 在这种接法下会被信号版开组叠一层，undo 取不到命令
    那一步（实测），本类就是那条回归的守门人。
    '''

    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            gi.require_version('GtkSource', '5')
            from gi.repository import GtkSource
        except Exception as error:                        # pragma: no cover
            raise unittest.SkipTest('需要 GtkSource 5：{0}'.format(error))
        cls.Buffer = GtkSource.Buffer

    def setUp(self):
        self.glib = _FakeGLib()
        glib_ns = {'GLib': self.glib}
        self.ensure = _load_method('_ensure_undo_group', glib_ns)
        self.close = _load_method('_close_undo_group', glib_ns)
        self.timeout = _load_method('_on_undo_timeout', glib_ns)
        self.convert = _load_method('set_line_ending')

    def _document(self, text):
        buffer = self.Buffer()
        buffer.set_enable_undo(True)
        buffer.set_text(text)
        buffer.set_modified(False)
        doc = SimpleNamespace(
            source_buffer=buffer, line_ending='\n',
            _undo_group_depth=0, _undo_timeout_id=None, _action_group_nesting=0,
            _is_shutdown=False, _loading_from_disk=False, _in_undo=False,
            _reconcile_calls=0,
            get_all_text=lambda: buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), False),
            _reconcile_save_point=lambda: setattr(
                doc, '_reconcile_calls', doc._reconcile_calls + 1))
        doc._ensure_undo_group = lambda: self.ensure(doc)
        doc._close_undo_group = lambda: self.close(doc)
        doc._on_undo_timeout = lambda: self.timeout(doc)
        doc.set_line_ending = lambda ending: self.convert(doc, ending)
        buffer.connect('insert-text', lambda *a: doc._ensure_undo_group())
        buffer.connect('delete-range', lambda *a: doc._ensure_undo_group())
        return doc, buffer

    def _text(self, buffer):
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def _type(self, buffer, text):
        buffer.insert(buffer.get_end_iter(), text)

    def test_command_is_its_own_single_undo_step(self):
        doc, buffer = self._document('a\r\nb\nc\r\n')
        self._type(buffer, 'd\n')                 # 用户先打字，组还悬在定时器上
        self.assertTrue(doc.set_line_ending('\n'))
        self.assertEqual(self._text(buffer), 'a\nb\nc\nd\n')
        self.assertEqual(self.glib.pending, {})   # 入口收掉了旧的打字组
        buffer.undo()
        self.assertEqual(self._text(buffer), 'a\r\nb\nc\r\nd\n')

    def test_typing_after_command_does_not_merge_into_it(self):
        doc, buffer = self._document('a\r\nb\n')
        doc.set_line_ending('\r\n')
        # 命令收尾时把编辑期间挂上的定时器一并收掉，不留悬空 source。
        self.assertEqual(self.glib.pending, {})
        self.assertEqual(doc._undo_group_depth, 0)
        self._type(buffer, 'x')
        self.glib.fire_all()                  # 用户停顿，打字段落收口
        buffer.undo()
        self.assertEqual(self._text(buffer), 'a\r\nb\r\n')
        buffer.undo()
        self.assertEqual(self._text(buffer), 'a\r\nb\n')

    def test_timer_after_command_closes_typing_group_normally(self):
        doc, buffer = self._document('a\r\nb\n')
        doc.set_line_ending('\r\n')
        before = self._text(buffer)
        self._type(buffer, 'y\n')
        self.glib.fire_all()
        self.assertEqual(self._text(buffer), before + 'y\n')
        self.assertEqual(doc._undo_group_depth, 0)
        buffer.undo()
        self.assertEqual(self._text(buffer), before)


class TestSaveAtomicity(unittest.TestCase):
    '''save_to_disk：要么完整要么不变，且不改用户文件的权限。'''

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'test.tex')

    def _seed(self, raw=b'line1\nline2\n', mode=0o640):
        with open(self.path, 'wb') as f:
            f.write(raw)
        os.chmod(self.path, mode)
        return os.stat(self.path)

    def _save(self, text):
        document = _ToastRecordingDocument(self.path, text, '\n')
        return document, save_to_disk(document, show_toast=True)

    def test_write_interruption_keeps_original_file(self):
        before = self._seed()
        with patch.object(persistence.os, 'fsync',
                          side_effect=OSError(errno.ENOSPC, 'No space left')):
            document, ok = self._save('line1\nline2\nline3\n')
        self.assertFalse(ok)
        self.assertIn('No space left', document.save_error)
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), b'line1\nline2\n')
        after = os.stat(self.path)
        self.assertEqual((after.st_ino, after.st_mode), (before.st_ino, before.st_mode))
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith('.tmp')], [])
        self.assertEqual(document.change_codes, [])

    def test_saved_file_keeps_permissions(self):
        self._seed(mode=0o664)
        _, ok = self._save('line1\nmodified\n')
        self.assertTrue(ok)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o664)

    def test_unchanged_content_does_not_touch_disk(self):
        # 原子替换每次都会换 inode 并刷新 mtime；空保存不该点燃 latexmk -pvc。
        self._seed()
        before = os.stat(self.path)
        document, ok = self._save('line1\nline2\n')
        self.assertTrue(ok)
        self.assertEqual(document.change_codes, ['saved'])
        after = os.stat(self.path)
        self.assertEqual((after.st_ino, after.st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))

    def test_changed_content_replaces_file(self):
        before = self._seed()
        _, ok = self._save('line1\nline2\nextra\n')
        self.assertTrue(ok)
        self.assertNotEqual(os.stat(self.path).st_ino, before.st_ino)

    def test_missing_file_is_recreated(self):
        # 外部删除后保存要照旧建档，且权限仍按 umask（与就地 open 一致）。
        self._seed()
        os.unlink(self.path)
        control = os.path.join(self.tmp, 'control.tex')
        with open(control, 'wb') as f:
            f.write(b'x\n')
        document = _ToastRecordingDocument(self.path, 'line1\nline2\n', '\n')
        self.assertTrue(save_to_disk(document, show_toast=False))
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), b'line1\nline2\n')
        self.assertEqual(os.stat(self.path).st_mode & 0o777,
                         os.stat(control).st_mode & 0o777)

    def test_unwritable_directory_fails_without_touching_file(self):
        # 行为变化登记：原子替换需要对**目录**有写权限，就地 open 不需要。
        # 目录只读时保存必须干净失败、保留原文件，而不是留下半份内容。
        if os.geteuid() == 0:
            self.skipTest('root 绕过目录权限位')
        self._seed()
        os.chmod(self.tmp, 0o500)
        self.addCleanup(os.chmod, self.tmp, 0o700)
        document, ok = self._save('line1\nchanged\n')
        self.assertFalse(ok)
        self.assertIn('Permission denied', document.save_error)
        self.assertEqual(document.change_codes, [])
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), b'line1\nline2\n')
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith('.tmp')], [])


if __name__ == '__main__':
    unittest.main()
