#!/usr/bin/env python3
# coding: utf-8

import os
import tempfile
import unittest

from setzer.document.preview.external_pdf_monitor import (
    ExternalPdfChangeTracker,
    ExternalPdfState,
)


class _File:

    def __init__(self, path):
        self.path = path

    def get_path(self):
        return self.path


class ExternalPdfMonitorTest(unittest.TestCase):

    def _write_pdf(self, filename, content):
        with open(filename, 'wb') as handle:
            handle.write(content)
        # Filesystems with a coarse clock need a distinct signature even where
        # a same-sized replacement happens during the same test tick.
        stat_result = os.stat(filename)
        os.utime(filename, ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns + 1_000_000))

    def test_matches_only_the_target_from_either_rename_path(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            tracker = ExternalPdfChangeTracker(target)
            self.assertTrue(tracker.matches_event_files(_File(target)))
            self.assertTrue(tracker.matches_event_files(_File('unused.tmp'), _File(target)))
            self.assertFalse(tracker.matches_event_files(_File(os.path.join(directory, 'other.pdf'))))

    def test_ignores_events_until_a_successful_pdf_version_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            self._write_pdf(target, b'%PDF-1.7 second')
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CURRENT)

    def test_detects_a_different_accepted_pdf_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 changed externally')
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CHANGED)

    def test_detects_atomic_replacement_even_when_file_size_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            replacement = os.path.join(directory, 'replacement.pdf')
            self._write_pdf(target, b'%PDF-1.7 same-size')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()
            self._write_pdf(replacement, b'%PDF-1.7 same-size')
            os.replace(replacement, target)
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CHANGED)

    def test_marks_previous_preview_unavailable_when_target_is_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()
            os.remove(target)
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.UNAVAILABLE)

    def test_accepting_current_file_clears_external_change_state(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 second')
            tracker.inspect_disk_change()
            tracker.accept_current_file()
            self.assertEqual(tracker.state, ExternalPdfState.CURRENT)
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CURRENT)

    def test_reload_failure_keeps_retryable_status(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()
            self._write_pdf(target, b'%PDF-1.7 second')
            tracker.inspect_disk_change()
            self.assertEqual(tracker.record_reload_failure(), ExternalPdfState.RELOAD_FAILED)
            os.remove(target)
            self.assertEqual(tracker.record_reload_failure(), ExternalPdfState.UNAVAILABLE)

    def test_build_window_write_is_ours_even_without_a_load(self):
        '''构建窗口内落盘的那一版属于自家构建：结果没被加载也不能报外部更改。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()

            tracker.note_build_window_start()
            self._write_pdf(target, b'%PDF-1.7 rebuilt but result discarded')
            self.assertTrue(tracker.note_build_window_end())

            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CURRENT)

    def test_external_write_after_the_build_window_is_still_reported(self):
        '''窗口关闭之后的真实外部改动不受归属影响，照旧提示。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()

            tracker.note_build_window_start()
            self._write_pdf(target, b'%PDF-1.7 built')
            tracker.note_build_window_end()
            self._write_pdf(target, b'%PDF-1.7 edited elsewhere')

            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CHANGED)

    def test_build_window_attribution_is_one_shot(self):
        '''没有配对 start 的 idle（停止兜底、僵尸态自愈）不许追认外部版本。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()

            tracker.note_build_window_start()
            self._write_pdf(target, b'%PDF-1.7 built')
            self.assertTrue(tracker.note_build_window_end())
            self.assertFalse(tracker.note_build_window_end())

            self._write_pdf(target, b'%PDF-1.7 edited elsewhere')
            self.assertFalse(tracker.note_build_window_end())
            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CHANGED)

    def test_untouched_build_window_does_not_adopt_a_later_external_write(self):
        '''本轮构建根本没动 PDF（失败构建）：窗口快照不能被后来的外部改动命中。'''
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, 'document.pdf')
            self._write_pdf(target, b'%PDF-1.7 first')
            tracker = ExternalPdfChangeTracker(target)
            tracker.accept_current_file()

            tracker.note_build_window_start()
            self.assertFalse(tracker.note_build_window_end())
            self._write_pdf(target, b'%PDF-1.7 edited elsewhere')

            self.assertEqual(tracker.inspect_disk_change(), ExternalPdfState.CHANGED)


if __name__ == '__main__':
    unittest.main()
