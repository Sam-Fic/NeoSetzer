#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''app_log：路径选择、tee 镜像、轮转与体积上限（不构造 GTK）。'''

import io
import os
import sys
import tempfile
import unittest

from setzer.helpers import app_log


class _FailingLog:
    def write(self, text):
        raise OSError('disk full')

    def flush(self):
        raise OSError('disk full')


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

    def test_survives_log_write_failure(self):
        terminal = io.StringIO()
        tee = app_log._Tee(terminal, _FailingLog())
        self.assertEqual(tee.write('still visible'), len('still visible'))
        self.assertEqual(terminal.getvalue(), 'still visible')
        # 失败后放弃文件镜像，后续写入不再尝试。
        self.assertEqual(tee.write('again'), len('again'))
        self.assertEqual(terminal.getvalue(), 'still visibleagain')

    def test_missing_terminal_still_logs(self):
        logfile = io.StringIO()
        tee = app_log._Tee(None, logfile)
        self.assertEqual(tee.write('only log'), len('only log'))
        self.assertEqual(logfile.getvalue(), 'only log')
        self.assertFalse(tee.isatty())

    def test_truncation_stops_file_growth(self):
        terminal = io.StringIO()
        logfile = io.StringIO()
        tee = app_log._Tee(terminal, logfile, max_size=5)
        tee.write('12345')
        tee.write('more')
        content = logfile.getvalue()
        self.assertIn('[log truncated: size limit reached]', content)
        self.assertNotIn('more', content)
        self.assertEqual(terminal.getvalue(), '12345more')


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

    def test_second_session_rotates_previous_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            first_path = app_log.start(log_dir=tmp)
            print('first session', file=sys.stderr)
            app_log.stop()

            # 上一会话内容应保留在 .1 中，当前文件只含新会话。
            app_log.start(log_dir=tmp)
            print('second session', file=sys.stderr)

            with open(first_path + '.1', encoding='utf-8') as logfile:
                previous = logfile.read()
            with open(first_path, encoding='utf-8') as logfile:
                current = logfile.read()
            self.assertIn('first session', previous)
            self.assertNotIn('first session', current)
            self.assertIn('second session', current)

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


if __name__ == '__main__':
    unittest.main()
