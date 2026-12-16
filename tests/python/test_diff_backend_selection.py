#!/usr/bin/env python3
# coding: utf-8
#
# compare 后端选择与手动门控：通用（latexdiff）后端只在手动触发时运行，
# PhiTeX 文档不回退通用后端。

import unittest
from unittest import mock

import setzer.document.diff_view.diff_review as diff_review_module
from setzer.document.diff_view import compare_backend
from setzer.document.diff_view.diff_review import (
    DiffReview, DIFF_MANUAL_ONLY, DIFF_NO_SESSION, DIFF_STARTED)
from setzer.helpers import latexdiff_compare


class _Preview:
    def __init__(self):
        self.results = []

    def set_diff_result(self, result):
        self.results.append(result)

    def end_diff_refresh(self):
        pass

    def add_change_code(self, code):
        pass

    def visible_diff_rectangles(self):
        return []


class _Document:
    def __init__(self, text='edited'):
        self.text = text
        self.preview = _Preview()

    def connect(self, code, callback):
        pass

    def disconnect(self, code, callback):
        pass

    def get_all_text(self):
        return self.text

    def get_filename(self):
        return '/tmp/proj/main.tex'


class _GenericBuildSystem:
    def __init__(self):
        self.builders = {}
        self.latex_interpreter = None

    def get_effective_interpreter(self, text=None):
        return 'pdflatex'

    def diff_toolchain(self):
        return {'tex_filename': '/tmp/proj/main.tex',
                'interpreter': 'pdflatex', 'engine': 'pdflatex',
                'extra_arguments': (), 'output_directory': None}


class _PhitexBuildSystem:
    def __init__(self, session=None):
        self.builders = {'build_latex': type(
            'Builder', (), {'phitex_session': session})()}

    def get_effective_interpreter(self, text=None):
        return 'phitex'


class GenericManualGateTest(unittest.TestCase):

    def _diff(self):
        diff = DiffReview(_Document(), _GenericBuildSystem())
        diff.arm_baseline('/tmp/base.tex', 'baseline')
        return diff

    @mock.patch.object(compare_backend.LatexdiffCompareBackend,
                       'available', return_value=True)
    def test_auto_build_does_not_run_generic_backend(self, _available):
        diff = self._diff()
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread, \
             mock.patch.object(
                 diff_review_module.phitex_compare, 'baseline_matches',
                 return_value=False):
            outcome = diff.diff_after_build('/tmp/proj/main.pdf')
        self.assertEqual(outcome, DIFF_MANUAL_ONLY)
        thread.assert_not_called()

    @mock.patch.object(compare_backend.LatexdiffCompareBackend,
                       'available', return_value=True)
    def test_manual_request_spawns_generic_backend(self, _available):
        diff = self._diff()
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread, \
             mock.patch.object(
                 diff_review_module.phitex_compare, 'baseline_matches',
                 return_value=False):
            outcome = diff.request_manual_compare('/tmp/proj/main.pdf')
        self.assertEqual(outcome, DIFF_STARTED)
        self.assertEqual(thread.call_count, 1)
        backend = thread.call_args.kwargs['args'][0]
        self.assertEqual(backend.name, 'latexdiff')
        self.assertFalse(backend.realtime)

    @mock.patch.object(compare_backend.LatexdiffCompareBackend,
                       'available', return_value=True)
    def test_pending_manual_compare_runs_after_build(self, _available):
        diff = self._diff()
        diff.mark_manual_compare_pending()
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread, \
             mock.patch.object(
                 diff_review_module.phitex_compare, 'baseline_matches',
                 return_value=False):
            outcome = diff.diff_after_build('/tmp/proj/main.pdf')
        self.assertEqual(outcome, DIFF_STARTED)
        self.assertEqual(thread.call_count, 1)
        self.assertFalse(diff._pending_manual_compare)

    @mock.patch.object(compare_backend.LatexdiffCompareBackend,
                       'available', return_value=False)
    def test_unavailable_generic_backend_is_no_session(self, _available):
        diff = self._diff()
        with mock.patch.object(diff_review_module.threading, 'Thread') as thread, \
             mock.patch.object(
                 diff_review_module.phitex_compare, 'baseline_matches',
                 return_value=False):
            outcome = diff.diff_after_build('/tmp/proj/main.pdf', manual=True)
        self.assertEqual(outcome, DIFF_NO_SESSION)
        thread.assert_not_called()


class BackendSelectionTest(unittest.TestCase):

    @mock.patch.object(compare_backend.LatexdiffCompareBackend,
                       'available', return_value=True)
    def test_phitex_document_does_not_fall_back_to_latexdiff(self, _available):
        diff = DiffReview(_Document(), _PhitexBuildSystem(session=None))
        self.assertTrue(compare_backend.is_phitex_document(diff.build_system))
        self.assertIsNone(diff._compare_backend())
        diff.arm_baseline('/tmp/base.tex', 'baseline')
        with mock.patch.object(
                diff_review_module.PhitexSession, 'supports_compare',
                return_value=True), \
             mock.patch.object(diff_review_module.threading, 'Thread') as thread:
            outcome = diff.diff_after_build('/tmp/proj/main.pdf')
        self.assertEqual(outcome, DIFF_NO_SESSION)
        thread.assert_not_called()

    def test_support_reports_missing_latexdiff(self):
        document = _Document()
        build_system = _GenericBuildSystem()
        with mock.patch.object(latexdiff_compare, 'latexdiff_available',
                               return_value=False):
            available, reason = compare_backend.backend_support(
                document, build_system)
        self.assertFalse(available)
        self.assertEqual(reason, 'no-latexdiff')

    def test_support_reports_missing_engine(self):
        with mock.patch.object(latexdiff_compare, 'latexdiff_available',
                               return_value=True), \
             mock.patch.object(latexdiff_compare, 'tool_available',
                               return_value=False):
            available, reason = compare_backend.backend_support(
                _Document(), _GenericBuildSystem())
        self.assertFalse(available)
        self.assertEqual(reason, 'no-engine')

    def test_phitex_support_uses_session_compare(self):
        with mock.patch.object(
                diff_review_module.PhitexSession, 'supports_compare',
                return_value=True):
            available, reason = compare_backend.backend_support(
                _Document(), _PhitexBuildSystem())
        self.assertTrue(available)
        self.assertIsNone(reason)


class ExternalBackendLifecycleTest(unittest.TestCase):

    class _Backend:
        name = 'latexdiff'
        realtime = False

        def __init__(self):
            self.stopped = 0
            self.cleaned = 0

        def stop(self):
            self.stopped += 1

        def cleanup(self):
            self.cleaned += 1

    def _diff(self):
        return DiffReview(_Document(), _GenericBuildSystem())

    def test_adopt_and_cleanup_replaced(self):
        diff = self._diff()
        first = self._Backend()
        second = self._Backend()
        diff.adopt_external_backend(first)
        diff.adopt_external_backend(second)
        self.assertEqual(first.cleaned, 0)
        diff.cleanup_replaced_backends()
        self.assertEqual(first.cleaned, 1)
        self.assertEqual(second.cleaned, 0)

    def test_discard_cleans_and_clears_active(self):
        diff = self._diff()
        backend = self._Backend()
        diff.adopt_external_backend(backend)
        diff.discard_external_backend(backend)
        self.assertEqual(backend.stopped, 1)
        self.assertEqual(backend.cleaned, 1)
        self.assertIsNone(diff._active_backend)

    def test_shutdown_cleans_external_backend_even_while_occupied(self):
        diff = self._diff()
        backend = self._Backend()
        self.assertTrue(diff.begin_external_compare())
        diff.adopt_external_backend(backend)
        diff.shutdown()
        self.assertEqual(backend.cleaned, 1)
        self.assertIsNone(diff._active_backend)


class ComparatorStopTest(unittest.TestCase):

    def test_stop_terminates_active_process(self):
        comparator = latexdiff_compare.LatexdiffComparator('/tmp/main.tex')
        process = mock.Mock()
        comparator._process = process
        comparator.stop()
        process.terminate.assert_called_once()
        self.assertTrue(comparator._stopped)


if __name__ == '__main__':
    unittest.main()
