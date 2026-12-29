#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 下载保存的兜底路径测试。

portal 没有 FileChooser 后端时，Gtk.FileDialog 会抛异常、在回调里报错，
或者干脆不回调；三条路都必须兜到 GTK 自带对话框或下载目录，不能静默失败。
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import builtins
if not getattr(builtins, '_', None):
    builtins._ = lambda s: s

gtk_ready = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, GLib
    Gtk = gi.repository.Gtk
    Gtk.init()
    Adw.init()
    gtk_ready = Gtk.get_major_version() >= 4
except Exception:
    gtk_ready = False


def _pump(ms=200):
    ctx = GLib.MainContext.default()
    end = time.time() + ms / 1000.0
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)


class _FakeGFile:
    def __init__(self, path):
        self._path = path

    def get_path(self):
        return self._path


class _FakeFileDialog:
    """模拟 portal 后端的三种故障形态：

    mode='silent'   —— save() 永不回调（portal 无实现时的真实表现）；
    mode='raise'    —— 调用处直接抛异常；
    mode='callback' —— 异步回调，save_finish() 里报错或给出路径。
    """

    mode = 'silent'
    sync_error = None
    finish_error = None
    result_path = None

    def __init__(self):
        self.initial_name = None
        self.asked = False
        self.callback = None
        type(self).instances.append(self)

    def set_initial_name(self, name):
        self.initial_name = name

    def save(self, parent, cancellable, callback):
        self.asked = True
        self.callback = callback
        if self.mode == 'raise':
            raise self.sync_error
        if self.mode == 'callback':
            GLib.idle_add(self._deliver, callback)

    def _deliver(self, callback):
        callback(self, None)
        return GLib.SOURCE_REMOVE

    def save_finish(self, result):
        if self.finish_error is not None:
            raise self.finish_error
        if self.result_path is None:
            return None
        return _FakeGFile(self.result_path)


def _dialog_class(**kwargs):
    base = {'mode': 'silent', 'sync_error': None, 'finish_error': None,
            'result_path': None, 'instances': []}
    base.update(kwargs)
    return type('_DialogUnderTest', (_FakeFileDialog,), base)


@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestSaveBytesFallback(unittest.TestCase):

    def setUp(self):
        from setzer.workspace.sidebar.collab_page import panel_helpers
        self.panel_helpers = panel_helpers
        self.tmpdir = tempfile.mkdtemp(prefix='setzer-save-')
        self.toasts = []
        self.fallback_calls = []
        self.done_paths = []
        self._orig_timeout = panel_helpers._PORTAL_RESPONSE_TIMEOUT_MS
        panel_helpers._PORTAL_RESPONSE_TIMEOUT_MS = 50
        self.addCleanup(self._restore_timeout)
        # 探活结果默认按「portal 坏了」处理，需要健康 portal 的用例自己打开。
        self.portal_available = False
        self.probe_patch = mock.patch.object(
            panel_helpers, '_portal_filechooser_available',
            side_effect=lambda: self.portal_available)
        self.probe_patch.start()
        self.addCleanup(self.probe_patch.stop)
        self.toast_patch = mock.patch.object(
            panel_helpers, 'show_toast', side_effect=self._record_toast)
        self.toast_patch.start()
        self.addCleanup(self.toast_patch.stop)
        self.dir_patch = mock.patch.object(
            panel_helpers, '_download_directory', return_value=self.tmpdir)
        self.dir_patch.start()
        self.addCleanup(self.dir_patch.stop)

    def _restore_timeout(self):
        self.panel_helpers._PORTAL_RESPONSE_TIMEOUT_MS = self._orig_timeout

    def _record_toast(self, widget, message, timeout=None):
        self.toasts.append((message, timeout))

    def _install_dialog(self, **kwargs):
        patch = mock.patch.object(self.panel_helpers.Gtk, 'FileDialog',
                                  new=_dialog_class(**kwargs))
        patch.start()
        self.addCleanup(patch.stop)

    def _fallback_writes(self):
        """兜底的 GTK 对话框：记录一次调用，写进临时目录。"""

        def fake_dialog(parent, filename, data_bytes, on_done=None):
            self.fallback_calls.append(filename)
            path = os.path.join(self.tmpdir, 'chosen-' + filename)
            with open(path, 'wb') as handle:
                handle.write(data_bytes)
            if on_done is not None:
                on_done(path)

        return fake_dialog

    def _fallback_raises(self):
        def fake_dialog(parent, filename, data_bytes, on_done=None):
            self.fallback_calls.append(filename)
            raise RuntimeError('no GTK dialog either')

        return fake_dialog

    def _save(self, filename='main.zip', data=b'PK\x03\x04payload'):
        on_done = self.done_paths.append
        self.panel_helpers.save_bytes_to_file(None, filename, data, on_done)
        return data

    # ---- portal 正常路径保持原行为 -------------------------------------

    def test_portal_success_writes_chosen_path(self):
        target = os.path.join(self.tmpdir, 'picked.zip')
        self._install_dialog(mode='callback', result_path=target)
        data = self._save()
        _pump()
        with open(target, 'rb') as handle:
            self.assertEqual(handle.read(), data)
        self.assertEqual(self.done_paths, [target])
        self.assertEqual(self.toasts[0][0], 'Saved to {path}'.format(path=target))

    # ---- 调用处抛异常 ---------------------------------------------------

    def test_sync_exception_falls_back_to_gtk_dialog(self):
        self._install_dialog(mode='raise', sync_error=RuntimeError('no portal backend'))
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_writes()):
            data = self._save()
        self.assertEqual(self.fallback_calls, ['main.zip'])
        with open(self.done_paths[0], 'rb') as handle:
            self.assertEqual(handle.read(), data)

    def test_sync_exception_and_dialog_failure_saves_to_downloads(self):
        self._install_dialog(mode='raise', sync_error=RuntimeError('no portal backend'))
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_raises()):
            data = self._save(filename='project.zip')
        path = os.path.join(self.tmpdir, 'project.zip')
        with open(path, 'rb') as handle:
            self.assertEqual(handle.read(), data)
        self.assertEqual(self.done_paths, [path])
        self.assertEqual(self.toasts[0][0], 'Saved to {path}'.format(path=path))

    # ---- 回调里拿到 error ----------------------------------------------

    def test_callback_error_falls_back_to_gtk_dialog(self):
        self._install_dialog(mode='callback',
                             finish_error=RuntimeError('portal refused'))
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_writes()):
            self._save(filename='notes.zip')
            _pump()
        self.assertEqual(self.fallback_calls, ['notes.zip'])
        self.assertTrue(self.done_paths)

    def test_callback_cancel_does_not_fall_back(self):
        self.portal_available = True
        self._install_dialog(mode='callback', finish_error=RuntimeError('dismissed'))
        with mock.patch.object(self.panel_helpers, '_is_user_cancel', return_value=True):
            with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                                   side_effect=self._fallback_writes()):
                self._save()
                _pump()
        self.assertEqual(self.fallback_calls, [])
        self.assertEqual(self.toasts, [])
        self.assertEqual(self.done_paths, [])

    def test_dismiss_while_portal_is_broken_falls_back(self):
        """portal 报错会被 GTK 伪装成 DISMISSED，此时不能当用户取消咽下去。"""
        self._install_dialog(mode='callback', finish_error=RuntimeError('error 2'))
        with mock.patch.object(self.panel_helpers, '_is_user_cancel', return_value=True):
            with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                                   side_effect=self._fallback_writes()):
                self._save(filename='dismissed.zip')
                _pump()
        self.assertEqual(self.fallback_calls, ['dismissed.zip'])
        self.assertTrue(self.done_paths)

    # ---- 完全不回调（portal 无实现时的真实表现） -----------------------

    def test_no_response_with_healthy_portal_keeps_waiting(self):
        """portal 还活着时超时不能动手，否则会在用户正挑目录时再开一个对话框。"""
        self.portal_available = True
        self._install_dialog(mode='silent')
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_writes()):
            self._save(filename='waiting.zip')
            _pump(300)
        self.assertEqual(self.fallback_calls, [])
        self.assertEqual(self.toasts, [])
        self.assertEqual(self.done_paths, [])

    def test_no_response_after_timeout_saves_to_downloads(self):
        self._install_dialog(mode='silent')
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_raises()):
            data = self._save(filename='fallback.zip')
            _pump(300)
        path = os.path.join(self.tmpdir, 'fallback.zip')
        with open(path, 'rb') as handle:
            self.assertEqual(handle.read(), data)
        self.assertEqual(self.done_paths, [path])
        self.assertEqual(self.toasts[0][0], 'Saved to {path}'.format(path=path))

    def test_late_portal_callback_is_ignored_after_timeout(self):
        fake = _dialog_class(mode='silent')
        patch = mock.patch.object(self.panel_helpers.Gtk, 'FileDialog', new=fake)
        patch.start()
        self.addCleanup(patch.stop)
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_raises()):
            self._save(filename='late.zip')
            _pump(300)
            # 超时兜底之后 portal 才迟朗回调：不能再写一遍、也不能再弹一次
            dialog = fake.instances[0]
            dialog.result_path = os.path.join(self.tmpdir, 'should-not-appear.zip')
            dialog.callback(dialog, None)
            _pump(100)
        self.assertEqual(self.done_paths, [os.path.join(self.tmpdir, 'late.zip')])
        self.assertEqual(len(self.toasts), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir,
                                                     'should-not-appear.zip')))

    # ---- 下载目录也写不进去 ---------------------------------------------

    def test_unwritable_downloads_raises_persistent_error_toast(self):
        self._install_dialog(mode='raise', sync_error=RuntimeError('no portal backend'))
        with mock.patch.object(self.panel_helpers, '_show_gtk_save_dialog',
                               side_effect=self._fallback_raises()):
            with mock.patch('builtins.open', side_effect=OSError('read-only file system')):
                self._save()
        self.assertEqual(len(self.toasts), 1)
        message, timeout = self.toasts[0]
        self.assertIn('Save failed', message)
        self.assertEqual(timeout, 0)
        self.assertEqual(self.done_paths, [])

    # ---- 文件名冲突 ----------------------------------------------------

    def test_duplicate_name_gets_suffix(self):
        path = os.path.join(self.tmpdir, 'main.zip')
        with open(path, 'wb'):
            pass
        self.assertEqual(self.panel_helpers._unique_path(self.tmpdir, 'main.zip'),
                         os.path.join(self.tmpdir, 'main-2.zip'))


if __name__ == '__main__':
    unittest.main()