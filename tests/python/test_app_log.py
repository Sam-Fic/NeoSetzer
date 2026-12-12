#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''app_log：路径选择、tee 镜像、轮转、体积上限、并发行原子性与 GLib 记录格式化。

不构造 GTK：GLib 那条路径用假的 GLogField 对象测试，真机上的
``log_set_writer_func`` 需要 PyGObject，缺失时 install 静默返回 False。
'''

import ctypes
import io
import os
import sys
import tempfile
import threading
import unittest

from setzer.helpers import app_log


class _FailingLog:
    def write(self, text):
        raise OSError('disk full')

    def flush(self):
        raise OSError('disk full')


class _Field:
    '''替身：GLib.LogField 只有 key / value 两个属性被用到。'''

    def __init__(self, key, value):
        self.key = key
        self.value = value


def _fields(**kwargs):
    return [_Field(key.upper(), value) for key, value in kwargs.items()]


class TestDefaultLogDir(unittest.TestCase):

    def test_linux_uses_xdg_cache_home(self):
        env = {'XDG_CACHE_HOME': '/tmp/xyz-cache'}
        self.assertEqual(app_log.default_log_dir('linux', env, '/home/u'),
                         '/tmp/xyz-cache/neosetzer')

    def test_linux_falls_back_to_home_cache(self):
        self.assertEqual(app_log.default_log_dir('linux', {}, '/home/u'),
                         '/home/u/.cache/neosetzer')

    def test_windows_uses_localappdata(self):
        env = {'LOCALAPPDATA': r'C:\Users\u\AppData\Local'}
        self.assertEqual(app_log.default_log_dir('win32', env, r'C:\Users\u'),
                         os.path.join(r'C:\Users\u\AppData\Local',
                                      'NeoSetzer', 'logs'))

    def test_macos_uses_library_logs(self):
        self.assertEqual(app_log.default_log_dir('darwin', {}, '/Users/u'),
                         '/Users/u/Library/Logs/NeoSetzer')


class TestTee(unittest.TestCase):

    def test_writes_to_both_streams(self):
        terminal = io.StringIO()
        logfile = io.StringIO()
        tee = app_log._Tee(terminal, logfile)
        tee.write('hello\n')
        self.assertEqual(terminal.getvalue(), 'hello\n')
        self.assertEqual(logfile.getvalue(), 'hello\n')

    def test_partial_line_waits_for_newline(self):
        # print() 分两次 write（正文 + 换行）：正文先攒着，换行到达才落盘，
        # 否则多线程下会把两个线程的半行拼成一行。
        terminal = io.StringIO()
        logfile = io.StringIO()
        tee = app_log._Tee(terminal, logfile)
        tee.write('half')
        self.assertEqual(terminal.getvalue(), '')
        self.assertEqual(logfile.getvalue(), '')
        tee.write(' line\n')
        self.assertEqual(terminal.getvalue(), 'half line\n')
        self.assertEqual(logfile.getvalue(), 'half line\n')

    def test_flush_emits_pending_tail(self):
        terminal = io.StringIO()
        logfile = io.StringIO()
        tee = app_log._Tee(terminal, logfile)
        tee.write('no newline')
        tee.flush()
        self.assertEqual(terminal.getvalue(), 'no newline')
        self.assertEqual(logfile.getvalue(), 'no newline')

    def test_survives_log_write_failure(self):
        terminal = io.StringIO()
        tee = app_log._Tee(terminal, _FailingLog())
        self.assertEqual(tee.write('still visible\n'), len('still visible\n'))
        self.assertEqual(terminal.getvalue(), 'still visible\n')
        # 失败后放弃文件镜像，后续写入不再尝试。
        self.assertEqual(tee.write('again\n'), len('again\n'))
        self.assertEqual(terminal.getvalue(), 'still visible\nagain\n')

    def test_missing_terminal_still_logs(self):
        logfile = io.StringIO()
        tee = app_log._Tee(None, logfile)
        self.assertEqual(tee.write('only log\n'), len('only log\n'))
        self.assertEqual(logfile.getvalue(), 'only log\n')
        self.assertFalse(tee.isatty())

    def test_truncation_stops_file_growth(self):
        terminal = io.StringIO()
        logfile = io.StringIO()
        tee = app_log._Tee(terminal, logfile, max_size=5)
        tee.write('12345\n')
        tee.write('more\n')
        content = logfile.getvalue()
        self.assertIn('[log truncated: size limit reached]', content)
        self.assertNotIn('more', content)
        self.assertEqual(terminal.getvalue(), '12345\nmore\n')

    def test_concurrent_writes_keep_line_integrity(self):
        # 40 线程 × 200 行：每行原样落盘，不交错、不合并、不丢失。
        logfile = io.StringIO()
        tee = app_log._Tee(None, logfile)

        def worker(index):
            for number in range(200):
                print('T{:02d}-{:03d}-{}'.format(index, number, 'x' * 60),
                      file=tee)

        threads = [threading.Thread(target=worker, args=(index,))
                   for index in range(40)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        lines = logfile.getvalue().splitlines()
        self.assertEqual(len(lines), 8000)
        for line in lines:
            self.assertEqual(len(line), 68)
            self.assertTrue(line.endswith('x' * 60))
        self.assertEqual(len(set(lines)), 8000)


class TestStartStop(unittest.TestCase):

    def setUp(self):
        self.original_stderr = sys.stderr
        self.terminal = io.StringIO()
        sys.stderr = self.terminal
        self.addCleanup(self._restore)

    def _restore(self):
        app_log.stop()
        sys.stderr = self.original_stderr

    def test_header_and_mirroring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = app_log.start(log_dir=tmp)
            self.assertEqual(path, os.path.join(tmp, app_log.LOG_FILENAME))
            self.assertEqual(app_log.get_active_log_path(), path)

            app_log.write_session_header('NeoSetzer version: 92')
            print('runtime line', file=sys.stderr)

            self.assertIn('runtime line', self.terminal.getvalue())
            with open(path, encoding='utf-8') as logfile:
                content = logfile.read()
            self.assertIn('=== NeoSetzer session ', content)
            self.assertIn('NeoSetzer version: 92', content)
            self.assertIn('runtime line', content)

    def test_header_records_pid_and_command_line(self):
        # 命令行是复现的关键：双击打开、带 --new-document、相对路径启动
        # 走的是不同代码路径，光有版本号定位不了。
        with tempfile.TemporaryDirectory() as tmp:
            path = app_log.start(log_dir=tmp)
            app_log.write_session_header('NeoSetzer version: 92')
            with open(path, encoding='utf-8') as logfile:
                content = logfile.read()
            self.assertIn('(pid {})'.format(os.getpid()), content)
            self.assertIn('Command line:', content)

    def test_rotates_up_to_three_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, app_log.LOG_FILENAME)
            for index in range(5):
                app_log.start(log_dir=tmp)
                print('session-{}'.format(index), file=sys.stderr)
                app_log.stop()

            # 崩溃后连着重启几次也不能把出事那次的日志挤掉：保留当前 +
            # MAX_ARCHIVES 份历史。
            self.assertEqual(app_log.MAX_ARCHIVES, 3)
            for index, suffix in enumerate(['', '.1', '.2', '.3']):
                with open(path + suffix, encoding='utf-8') as logfile:
                    content = logfile.read()
                self.assertIn('session-{}'.format(4 - index), content)
            self.assertFalse(os.path.exists(path + '.4'))

    def test_start_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = app_log.start(log_dir=tmp)
            second = app_log.start(log_dir=tmp)
            self.assertEqual(first, second)

    def test_start_failure_returns_none(self):
        # 用一个肯定是文件而不是目录的路径，创建目录必然失败。
        with tempfile.TemporaryDirectory() as tmp:
            not_a_dir = os.path.join(tmp, 'file')
            with open(not_a_dir, 'w', encoding='utf-8'):
                pass
            self.assertIsNone(app_log.start(log_dir=not_a_dir))
            self.assertIsNone(app_log.get_active_log_path())
            # 未启用时写入头信息应静默忽略。
            app_log.write_session_header('ignored')

    def test_write_raw_skips_terminal(self):
        # C 层日志由 _emit_glib_record 自行写回 stderr，文件侧不能重复。
        with tempfile.TemporaryDirectory() as tmp:
            path = app_log.start(log_dir=tmp)
            app_log.write_raw('raw only\n')
            self.assertEqual(self.terminal.getvalue(), '')
            with open(path, encoding='utf-8') as logfile:
                self.assertIn('raw only', logfile.read())

    def test_missing_stdout_is_redirected_into_log(self):
        # Windows GUI 子系统下 sys.stdout 为 None，print 直接抛 AttributeError；
        # 日志接管后应把它并到 tee，而且 stop() 不能再落回 None。
        with tempfile.TemporaryDirectory() as tmp:
            original_stdout = sys.stdout
            self.addCleanup(setattr, sys, 'stdout', original_stdout)
            sys.stdout = None
            path = app_log.start(log_dir=tmp)
            print('stdout line')
            app_log.stop()

            self.assertIsNotNone(sys.stdout)
            with open(path, encoding='utf-8') as logfile:
                self.assertIn('stdout line', logfile.read())


class TestGlibRecordFormatting(unittest.TestCase):

    def test_critical_record_has_domain_level_and_location(self):
        line = app_log._format_glib_record(1 << 3, _fields(
            message=b"assertion 'GTK_IS_WIDGET (widget)' failed",
            glib_domain=b'Gtk',
            code_file=b'gtk-widget.c',
            code_line=b'1234',
            code_func=b'gtk_widget_get_width'))
        self.assertIsNotNone(line)
        self.assertIn('[Gtk] CRITICAL:', line)
        self.assertIn('GTK_IS_WIDGET', line)
        self.assertIn('gtk-widget.c:1234', line)
        self.assertIn('gtk_widget_get_width', line)
        self.assertTrue(line.endswith('\n'))

    def test_warning_and_message_are_kept(self):
        for level in (1 << 4, 1 << 5):
            self.assertIsNotNone(
                app_log._format_glib_record(level, _fields(message=b'm')))

    def test_debug_and_info_are_dropped(self):
        # GDK 读 portal 设置会逐条产生 DEBUG，全收进来会把真正的问题淹没。
        for level in (1 << 6, 1 << 7):
            self.assertIsNone(
                app_log._format_glib_record(level, _fields(message=b'noise')))

    def test_pointer_values_are_decoded(self):
        # PyGObject 给的是 GLogField.value 的地址整数，不是 str。
        buffer = ctypes.create_string_buffer(b'pointer payload')
        address = ctypes.cast(buffer, ctypes.c_void_p).value
        line = app_log._format_glib_record(
            1 << 3, _fields(message=address, glib_domain=b'Adw'))
        self.assertIn('pointer payload', line)

    def test_missing_message_does_not_crash(self):
        line = app_log._format_glib_record(1 << 3, _fields(glib_domain=b'Gtk'))
        self.assertIn('[Gtk] CRITICAL:', line)


if __name__ == '__main__':
    unittest.main()
