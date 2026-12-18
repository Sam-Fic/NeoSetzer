#!/usr/bin/env python3
# coding: utf-8

import ast
import os
import tempfile
import unittest
from types import SimpleNamespace

from setzer.document.preview.external_pdf_monitor import (
    ExternalPdfChangeTracker,
    ExternalPdfState,
)


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


class _FakeGLib:

    next_id = 1
    callbacks = {}
    removed = []

    @classmethod
    def reset(cls):
        cls.next_id = 1
        cls.callbacks = {}
        cls.removed = []

    @classmethod
    def timeout_add(cls, delay, callback):
        source_id = cls.next_id
        cls.next_id += 1
        cls.callbacks[source_id] = (delay, callback)
        return source_id

    @classmethod
    def source_remove(cls, source_id):
        cls.removed.append(source_id)
        cls.callbacks.pop(source_id, None)


class _FakeMonitor:

    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _File:

    def __init__(self, path):
        self.path = path

    def get_path(self):
        return self.path


def _load_preview_methods():
    path = os.path.join(REPO, 'setzer/document/preview/preview.py')
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == 'Preview')
    names = {
        '_set_external_pdf_state',
        '_clear_external_pdf_debounce',
        '_stop_external_pdf_monitor',
        '_on_external_pdf_file_changed',
        '_on_external_pdf_debounced',
        '_pdf_is_owned_by_live_build',
        '_absorb_own_build_pdf_event',
        'on_build_state_change',
        '_sync_diff_empty_refreshing',
        'reload_external_pdf',
        '_cancel_pdf_load_retry',
        '_schedule_pdf_load_retry',
        '_retry_pdf_load',
    }
    methods = [node for node in class_node.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {
        'GLib': _FakeGLib,
        'ExternalPdfState': ExternalPdfState,
        '_EXTERNAL_PDF_DEBUG': False,
        '_pdf_monitor_debug': lambda *args, **kwargs: None,
    }
    exec(compile(ast.Module(body=methods, type_ignores=[]), path, 'exec'), namespace)
    return type('PreviewHarness', (), {method.name: namespace[method.name] for method in methods})


PreviewHarness = _load_preview_methods()


class ExternalPdfPreviewIntegrationTest(unittest.TestCase):

    def setUp(self):
        _FakeGLib.reset()
        self.preview = PreviewHarness()
        self.preview._external_pdf_debounce_id = None
        self.preview._external_pdf_debounce_ms = 400
        self.preview._external_pdf_monitor = None
        self.preview._external_pdf_monitor_directory = None
        self.preview._external_pdf_state = ExternalPdfState.CURRENT
        self.preview._suppress_monitor_for_build = False
        self.preview._pdf_load_retry_source_id = None
        self.preview._pdf_load_retry_delay_ms = 300
        self.preview._pdf_load_retry_armed = False
        self.notifications = []
        self.preview.add_change_code = lambda code, state=None: self.notifications.append((code, state))

    def _write_pdf(self, filename, content):
        with open(filename, 'wb') as handle:
            handle.write(content)
        stat_result = os.stat(filename)
        os.utime(filename, ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns + 1_000_000))

    def test_target_event_is_debounced_and_publishes_changed_state_once(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed')

            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            first_id = self.preview._external_pdf_debounce_id
            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            second_id = self.preview._external_pdf_debounce_id

            self.assertNotEqual(first_id, second_id)
            self.assertIn(first_id, _FakeGLib.removed)
            delay, callback = _FakeGLib.callbacks[second_id]
            self.assertEqual(delay, 400)
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CHANGED)
            self.assertEqual(self.notifications, [('external_pdf_state_changed', ExternalPdfState.CHANGED)])

    def test_unrelated_event_does_not_schedule_a_reload_check(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._on_external_pdf_file_changed(
                None, _File(os.path.join(directory, 'other.pdf')), None, object())
            self.assertIsNone(self.preview._external_pdf_debounce_id)
            self.assertEqual(_FakeGLib.callbacks, {})

    def test_monitor_and_debounce_are_cancelled_on_cleanup(self):
        self.preview._external_pdf_monitor = _FakeMonitor()
        self.preview._external_pdf_monitor_directory = '/tmp'
        self.preview._external_pdf_debounce_id = 9
        self.preview._stop_external_pdf_monitor()
        self.assertTrue(self.preview._external_pdf_monitor is None)
        self.assertIsNone(self.preview._external_pdf_monitor_directory)
        self.assertIn(9, _FakeGLib.removed)

    def test_banner_reload_entry_uses_external_reload_mode(self):
        calls = []
        self.preview.pdf_filename = '/tmp/document.pdf'
        self.preview.load_pdf = lambda external_reload=False: calls.append(external_reload) or True
        self.assertTrue(self.preview.reload_external_pdf())
        self.assertEqual(calls, [True])

    def test_build_in_progress_suppresses_monitor_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed')

            self.preview.on_build_state_change(None, 'building_in_progress')
            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            self.assertIsNone(self.preview._external_pdf_debounce_id)
            self.assertEqual(_FakeGLib.callbacks, {})
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CURRENT)
            self.assertEqual(self.notifications, [])

            # 构建期间横幅 Reload 不触发重载，预览保持旧 PDF。
            calls = []
            self.preview.pdf_filename = target
            self.preview.load_pdf = lambda external_reload=False: calls.append(external_reload) or True
            self.assertFalse(self.preview.reload_external_pdf())
            self.assertEqual(calls, [])

    def _live_build_preview(self):
        '''让 Preview 认为本文档在用 PhiTeX 常驻 session（PDF 由自家构建重写）。'''
        self.preview.document = SimpleNamespace(
            build_system=SimpleNamespace(is_phitex_live_build=lambda: True))
        return self.preview

    def test_live_build_pdf_writes_are_not_reported_as_external(self):
        '''PhiTeX 常驻 session 是这份 PDF 的唯一写者：自家写盘不算外部更改。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 rebuilt by the live session')

            preview = self._live_build_preview()
            preview._on_external_pdf_file_changed(None, _File(target), None, object())

            # 不排 debounce，也不发布 CHANGED。
            self.assertIsNone(preview._external_pdf_debounce_id)
            self.assertEqual(_FakeGLib.callbacks, {})
            self.assertEqual(preview._external_pdf_state, ExternalPdfState.CURRENT)
            self.assertEqual(self.notifications, [])
            # 已接受签名被追平：退出 live 后不会拿旧签名比出假横幅。
            self.assertEqual(preview._external_pdf_tracker.inspect_disk_change(),
                             ExternalPdfState.CURRENT)

    def test_pending_debounce_does_not_fire_after_live_build_starts(self):
        '''debounce 是 400ms 前挂上的，期间可能刚好切进 live 模式。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed')

            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            _delay, callback = _FakeGLib.callbacks[self.preview._external_pdf_debounce_id]
            self._live_build_preview()
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CURRENT)
            self.assertEqual(self.notifications, [])

    def test_other_engines_keep_the_external_change_banner(self):
        '''只有 live 模式才吸收自家写盘；普通引擎的真实外部改动照旧提示。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed by another program')
            self.preview.document = SimpleNamespace(
                build_system=SimpleNamespace(is_phitex_live_build=lambda: False))

            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            _delay, callback = _FakeGLib.callbacks[self.preview._external_pdf_debounce_id]
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CHANGED)

    def test_failed_build_load_schedules_a_single_retry(self):
        '''本轮构建产物首次打不开：排一次 300ms 重试，且不会无限重排。'''
        self.preview._pdf_load_retry_armed = True

        self.assertTrue(self.preview._schedule_pdf_load_retry())
        first_id = self.preview._pdf_load_retry_source_id
        self.assertIsNotNone(first_id)
        delay, callback = _FakeGLib.callbacks[first_id]
        self.assertEqual(delay, 300)
        self.assertFalse(self.preview._pdf_load_retry_armed)

        # 重试已在排队：不再排第二次（否则失败一次会连环重试）。
        self.assertFalse(self.preview._schedule_pdf_load_retry())
        self.assertEqual(self.preview._pdf_load_retry_source_id, first_id)

        # 重试本身只加载一次，不管成功失败都不再重排。
        calls = []
        self.preview.pdf_filename = '/tmp/document.pdf'
        self.preview.load_pdf = lambda **kwargs: calls.append(kwargs) or False
        self.assertFalse(callback())
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.preview._pdf_load_retry_source_id)
        self.assertFalse(self.preview._schedule_pdf_load_retry())

    def test_retry_is_not_scheduled_outside_a_build(self):
        '''文档打开 / 手动 Reload 等非构建产物的失败不进这套重试。'''
        self.assertFalse(self.preview._schedule_pdf_load_retry())
        self.assertEqual(_FakeGLib.callbacks, {})

    def test_cancel_pdf_load_retry_removes_pending_timeout(self):
        self.preview._pdf_load_retry_armed = True
        self.assertTrue(self.preview._schedule_pdf_load_retry())
        retry_id = self.preview._pdf_load_retry_source_id
        self.preview._cancel_pdf_load_retry()
        self.assertIsNone(self.preview._pdf_load_retry_source_id)
        self.assertIn(retry_id, _FakeGLib.removed)

    def test_build_state_transitions_restore_monitor_response(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed')

            self.preview.on_build_state_change(None, 'building_in_progress')
            self.preview.on_build_state_change(None, 'idle')
            self.assertFalse(self.preview._suppress_monitor_for_build)

            # idle 后监控恢复正常：事件走 debounce 并发布 CHANGED。
            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            delay, callback = _FakeGLib.callbacks[self.preview._external_pdf_debounce_id]
            self.assertEqual(delay, 400)
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CHANGED)

    def test_build_whose_result_is_discarded_does_not_report_its_own_pdf(self):
        '''手动 F5 顶掉在途构建 / diff 视图 / 产物加载失败：这一轮没人 accept，
        但磁盘上那一版仍是自家构建写的，不得报「PDF changed on disk」。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()

            self.preview.on_build_state_change(None, 'building_in_progress')
            self._write_pdf(target, b'%PDF-1.7 built, result discarded')
            self.preview.on_build_state_change(None, 'idle')

            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            _delay, callback = _FakeGLib.callbacks[self.preview._external_pdf_debounce_id]
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CURRENT)
            self.assertEqual(self.notifications, [])

    def test_external_write_during_a_build_is_reported_once_the_window_closes(self):
        '''窗口关闭之后的外部改动照常提示：归属只认窗口内落盘的那一版。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            self.preview._external_pdf_tracker = ExternalPdfChangeTracker(target)
            self.preview._external_pdf_tracker.accept_current_file()

            self.preview.on_build_state_change(None, 'building_in_progress')
            self.preview.on_build_state_change(None, 'idle')
            self._write_pdf(target, b'%PDF-1.7 written by another program')

            self.preview._on_external_pdf_file_changed(None, _File(target), None, object())
            _delay, callback = _FakeGLib.callbacks[self.preview._external_pdf_debounce_id]
            self.assertFalse(callback())
            self.assertEqual(self.preview._external_pdf_state, ExternalPdfState.CHANGED)


if __name__ == '__main__':
    unittest.main()
