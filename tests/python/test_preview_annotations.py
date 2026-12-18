#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 批注协调器与控制器交互的无界面 AST 测试。'''

import ast
import math
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from setzer.ai_fix import source_blocks
from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.document.preview import annotation_geometry


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/document/preview/preview_annotations.py'
CONTROLLER_SOURCE = ROOT / 'setzer/document/preview/preview_controller.py'
CONTEXT_MENU_SOURCE = ROOT / 'setzer/document/preview/context_menu/context_menu.py'
METHODS = {
    '_refresh_now', '_can_display', '_documents', '_formal_pdf_version',
    '_source_is_current', '_synctex_is_fresh', '_native_anchor', '_source_key',
    '_cache_key',
    '_marker_data', 'on_pdf_changed', '_page_hash',
    '_carry_unchanged_page_markers', 'on_sync_state_changed',
    '_start_query', '_on_query_results', '_schedule_retry',
    '_retry_refresh', '_cancel_retry', '_invalidate_requests',
    '_query_worker',
    'activate', 'deactivate', 'shutdown', 'refresh', 'on_pdf_changed',
    'on_layout_changed', 'on_diff_state_changed', 'on_pdf_stale_changed',
    'on_view_size_changed', 'on_workspace_annotations_changed',
    'on_sync_state_changed', 'hit_test', 'get_tooltip',
    'ai_enabled', 'on_ai_enabled_changed',
}


class FakeGLib:

    def __init__(self):
        self.sources = {}
        self.next_id = 1

    def idle_add(self, callback, *args):
        source_id = self.next_id
        self.next_id += 1
        self.sources[source_id] = (callback, args)
        return source_id

    def timeout_add(self, delay, callback, *args):
        source_id = self.next_id
        self.next_id += 1
        self.sources[source_id] = (callback, args)
        return source_id

    def source_remove(self, source_id):
        self.sources.pop(source_id, None)
        return True


class FakeThread:

    def __init__(self, target, args, daemon=False):
        self.target = target
        self.args = args
        self.daemon = daemon

    def start(self):
        pass


class FakeSignalTarget:

    def __init__(self):
        self.connections = []
        self.disconnections = []

    def connect(self, signal, callback, *args):
        self.connections.append((signal, callback, args))
        return len(self.connections)

    def disconnect(self, signal, callback=None):
        if callback is None:
            self.disconnections.append(signal)
            return
        self.disconnections.append((signal, callback))
        self.connections = [
            item for item in self.connections
            if not (item[0] == signal and item[1] == callback)
        ]


def load_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    namespace = {
        'os': os, 'math': math, 'source_blocks': source_blocks,
        'annotation_geometry': annotation_geometry,
        'is_ai_agent_enabled': is_ai_agent_enabled,
        'synctex_query': SimpleNamespace(
            synctex_directory_for_source=Mock(return_value='/p'),
            query_rectangles=Mock(return_value=[])),
        'threading': SimpleNamespace(),
        '_MAX_SCAN_LINES': 60, '_MAX_QUERY_LINES': 3,
        '_MAX_QUERY_ATTEMPTS': 3, '_QUERY_RETRY_DELAY_MS': 300,
        '_QUERY_RETRY_MAX_DELAY_MS': 3000, '_QUERY_TIMEOUT': 2.0,
    }
    for node in tree.body:
        if (isinstance(node, ast.FunctionDef)
                and node.name in {'_is_content_line', '_candidate_queries'}):
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(SOURCE), 'exec'), namespace)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PreviewAnnotations')
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in METHODS:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(SOURCE), 'exec'), namespace)
    return namespace


NS = load_methods()


class FakeIter:

    def __init__(self, offset, column=0):
        self.offset = offset
        self.column = column

    def get_offset(self):
        return self.offset

    def get_line_offset(self):
        return self.column


class FakeBuffer:

    def __init__(self, text):
        self.text = text
        self.modified = False

    def get_modified(self):
        return self.modified

    def get_text(self, start, end, include_hidden):
        self.text_reads = getattr(self, 'text_reads', 0) + 1
        return self.text

    def get_start_iter(self):
        return FakeIter(0)

    def get_end_iter(self):
        return FakeIter(len(self.text))


class FakeModel:

    def __init__(self, annotation):
        self.annotation = annotation

    def get_all(self):
        return [self.annotation]

    def get_iters(self, annotation):
        return FakeIter(0, 2), FakeIter(5, 5)

    def get_line_range(self, annotation):
        return (1, 1)

    def get_by_id(self, annotation_id):
        return self.annotation if self.annotation['id'] == annotation_id else None

    def get_number(self, annotation):
        return annotation['number']

    def get_tooltip_text(self, annotation):
        return 'AI Annotation {}'.format(annotation['number'])


class FakeSettings:

    def __init__(self, ai_enabled=True):
        self.ai_enabled = ai_enabled

    def get_value(self, section, key):
        if key == 'ai_fix_enabled':
            return self.ai_enabled
        return None


class FakeDocument:

    def __init__(self, annotation, filename='/p/main.tex'):
        self.annotation = annotation
        self.filename = filename
        self.save_date = 100.0
        self.settings = FakeSettings()
        self.source_buffer = FakeBuffer('alpha beta\n')
        self.ai_annotations = FakeModel(annotation)

    def get_filename(self):
        return self.filename


class PreviewHarness:

    def __init__(self):
        self.annotation = {
            'id': 1, 'number': 4,
            'pdf_anchor': {'filename': '/p/main.pdf', 'pdf_version': 2,
                           'page': 0, 'rect': (10, 20, 30, 40)},
        }
        self.document = FakeDocument(self.annotation)
        self.preview = FakeSignalTarget()
        self.preview.pdf_filename = '/p/main.pdf'
        self.preview.formal_pdf_version = 2
        self.preview.pdf_version = 7
        self.preview.page_sizes = [(300, 400)]
        self.preview.page_content_hashes = ['hash-a']
        self.preview.showing_diff_pdf = False
        self.preview.poppler_document = object()
        self.preview.layout = object()
        self.preview.rotation = 0
        self.preview.get_pdf_date = lambda: 200.0
        self.preview.document = SimpleNamespace(
            get_filename=lambda: '/p/main.tex',
            build_system=FakeSignalTarget(),
            settings=FakeSettings())
        self.preview.document.build_system.synctex_is_fresh = lambda: True
        self.preview.document.build_system.has_synctex_file = True
        self.preview._find_rectangle_for_source_text = Mock(return_value=None)
        self.preview.view = SimpleNamespace(
            content=FakeSignalTarget(), get_viewport_width=lambda: 800)
        self.workspace = FakeSignalTarget()
        self.workspace.open_documents = [self.document]
        self.obj = type('PreviewAnnotations', (), {})()
        for name in METHODS:
            setattr(self.obj, name, NS[name].__get__(self.obj, PreviewHarness))
        self.obj.preview = self.preview
        self.obj.workspace = self.workspace
        self.obj._build_system = self.preview.document.build_system
        self.obj.markers = []
        self.obj._visible_marker_data = {}
        self.obj._anchor_cache = {}
        self.obj._query_jobs = {}
        self.obj._request_generation = 0
        self.obj._query_running = False
        self.obj._pending_refresh = False
        self.obj._active = True
        self.obj._shutdown = False
        self.obj._visible_pdf_date = None
        self.obj._refresh_idle_id = None
        self.obj._retry_timeout_id = None
        self.obj._query_attempts = {}
        self.obj._pending_remaps = set()
        self.obj._size_callback = self.obj.on_view_size_changed
        self.glib = FakeGLib()
        NS['GLib'] = self.glib
        self.obj._publish_markers = Mock()
        self.obj._clear_markers = Mock()
        self.obj._start_query = Mock()
        self.obj.refresh = Mock()


class CandidateQueryTest(unittest.TestCase):

    def test_boundary_and_no_output_lines_are_skipped(self):
        job = {'lines': ['\\begin{equation}', '\\label{x}', 'x=1', 'y=2'],
               'line': 1, 'end_line': 4, 'offset': 1}
        candidates = NS['_candidate_queries'](job)
        self.assertTrue(candidates)
        self.assertTrue(all(line >= 3 for line, offset in candidates))
        self.assertLessEqual(len(candidates), 3)

    def test_candidate_count_is_capped(self):
        job = {'lines': ['text'] * 100, 'line': 1,
               'end_line': 100, 'offset': 1}
        self.assertEqual(len(NS['_candidate_queries'](job)), 3)

    def test_single_boundary_line_redirects_beyond_selection_end(self):
        job = {
            'lines': ['\\begin{equation}', '\\label{x}', 'x=1', 'y=2',
                      '\\end{equation}'],
            'line': 1, 'end_line': 1, 'offset': 1,
        }
        candidates = NS['_candidate_queries'](job)
        self.assertEqual(candidates[0], (3, 1))

    def test_candidate_scan_does_not_index_past_source(self):
        job = {'lines': ['text'], 'line': 1, 'end_line': 100, 'offset': 1}
        self.assertEqual(NS['_candidate_queries'](job), [(1, 1)])


class RefreshMappingTest(unittest.TestCase):

    def test_native_anchor_displays_without_synctex_query(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        self.assertIn(key, harness.obj._visible_marker_data)
        self.assertEqual(harness.obj._visible_marker_data[key]['rect'],
                         (10, 20, 30, 40))
        harness.obj._start_query.assert_not_called()
        harness.obj._publish_markers.assert_called_once_with()

    def test_sent_history_annotation_is_not_published(self):
        harness = PreviewHarness()
        harness.annotation['sent'] = True
        harness.obj._refresh_now()
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._start_query.assert_not_called()
        harness.obj._publish_markers.assert_called_once_with()

    def test_stale_native_anchor_falls_back_to_query_snapshot(self):
        harness = PreviewHarness()
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.obj._refresh_now()
        harness.obj._start_query.assert_called_once()
        generation, jobs = harness.obj._start_query.call_args.args
        self.assertEqual(generation, 1)
        self.assertEqual(jobs[0]['pdf_filename'], '/p/main.pdf')
        self.assertEqual(jobs[0]['offset'], 3)

    def test_multiple_queries_share_one_source_snapshot_per_document(self):
        harness = PreviewHarness()
        harness.annotation['pdf_anchor'] = None
        second_annotation = {
            'id': 2, 'number': 5, 'pdf_anchor': None,
        }
        harness.document.ai_annotations.get_all = Mock(
            return_value=[harness.annotation, second_annotation])
        harness.document.ai_annotations.get_iters = Mock(
            return_value=(FakeIter(0, 0), FakeIter(5, 5)))
        harness.obj._refresh_now()

        self.assertEqual(harness.document.source_buffer.text_reads, 1)
        jobs = harness.obj._start_query.call_args.args[1]
        self.assertEqual(len(jobs), 2)
        self.assertIs(jobs[0]['lines'], jobs[1]['lines'])

    def test_cross_file_query_uses_root_source_for_synctex_directory(self):
        harness = PreviewHarness()
        harness.annotation['pdf_anchor'] = None
        other = FakeDocument({
            'id': 2, 'number': 5, 'pdf_anchor': None}, '/p/chapter.tex')
        harness.workspace.open_documents.append(other)
        NS['synctex_query'].synctex_directory_for_source.reset_mock()
        harness.obj._refresh_now()
        calls = NS['synctex_query'].synctex_directory_for_source.call_args_list
        self.assertTrue(calls)
        self.assertTrue(all(call.args[0] == '/p/main.tex' for call in calls))
        self.assertTrue(any(job['filename'] == '/p/chapter.tex'
                            for job in harness.obj._start_query.call_args.args[1]))

    def test_new_pdf_drops_marker_when_page_size_changes(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        harness.preview.formal_pdf_version = 3
        harness.preview.page_sizes = [(301, 400)]
        harness.obj.on_pdf_changed(harness.preview)
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_sync_freshness_change_refreshes_markers_and_resets_retry_budget(self):
        harness = PreviewHarness()
        harness.obj._query_attempts['old-index'] = 3
        harness.obj._schedule_retry()
        harness.obj.on_sync_state_changed(object(), True)
        self.assertEqual(harness.obj._query_attempts, {})
        self.assertIsNone(harness.obj._retry_timeout_id)
        harness.obj.refresh.assert_called_once_with()

    def test_unsaved_or_newer_source_defers_source_only_mapping(self):
        for save_date, modified in ((100.0, True), (201.0, False)):
            with self.subTest(save_date=save_date, modified=modified):
                harness = PreviewHarness()
                harness.annotation['pdf_anchor'] = None
                harness.document.save_date = save_date
                harness.document.source_buffer.modified = modified
                harness.obj._refresh_now()
                self.assertEqual(harness.obj._visible_marker_data, {})
                harness.obj._start_query.assert_not_called()

    def test_mapping_uses_displayed_pdf_date_until_new_version_loads(self):
        harness = PreviewHarness()
        harness.annotation['pdf_anchor'] = None
        harness.obj._visible_pdf_date = 200.0
        harness.document.save_date = 250.0
        harness.preview.get_pdf_date = lambda: 300.0
        harness.obj._refresh_now()
        harness.obj._start_query.assert_not_called()
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        harness.obj._start_query.assert_called_once()

    def test_cross_document_native_anchor_is_collected(self):
        harness = PreviewHarness()
        other_annotation = {
            'id': 1, 'number': 5,
            'pdf_anchor': {'filename': '/p/main.pdf', 'pdf_version': 2,
                           'page': 0, 'rect': (50, 60, 70, 80)},
        }
        other = FakeDocument(other_annotation, '/p/chapter.tex')
        harness.workspace.open_documents.append(other)
        harness.obj._refresh_now()
        self.assertEqual(len(harness.obj._visible_marker_data), 2)

    def test_existing_marker_survives_dirty_source_and_stale_synctex(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        self.assertIn(key, harness.obj._visible_marker_data)
        harness.document.source_buffer.modified = True
        harness.document.save_date = 201.0
        harness.preview.document.build_system.synctex_is_fresh = lambda: False
        harness.obj._refresh_now()
        self.assertIn(key, harness.obj._visible_marker_data)
        self.assertEqual(harness.obj._visible_marker_data[key]['rect'],
                         (10, 20, 30, 40))
        harness.obj._start_query.assert_not_called()

    def test_native_anchor_can_show_on_same_pdf_while_source_is_dirty(self):
        harness = PreviewHarness()
        harness.document.source_buffer.modified = True
        harness.obj._refresh_now()
        self.assertIn((harness.document, 1),
                      harness.obj._visible_marker_data)

    def test_new_pdf_drops_changed_page_until_synctex_is_fresh(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        harness.preview.formal_pdf_version = 3
        harness.preview.page_content_hashes = ['hash-b']
        harness.preview.document.build_system.synctex_is_fresh = lambda: False
        harness.obj._publish_markers.reset_mock()
        harness.obj.on_pdf_changed(harness.preview)
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._publish_markers.assert_called_once_with()

    def test_rebuild_waits_for_sync_then_replaces_old_marker(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        old_rect = harness.obj._visible_marker_data[key]['rect']

        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 250.0
        harness.preview.get_pdf_date = lambda: 300.0
        harness.preview.formal_pdf_version = 3
        harness.preview.page_content_hashes = ['hash-b']
        harness.preview.document.build_system.synctex_is_fresh = lambda: False
        harness.obj.on_pdf_changed(harness.preview)
        self.assertEqual(harness.obj._visible_marker_data, {})

        harness.obj._refresh_now()
        harness.obj._start_query.assert_not_called()
        harness.preview.document.build_system.synctex_is_fresh = lambda: True
        harness.obj.on_sync_state_changed(object(), True)
        harness.obj._refresh_now()

        generation, jobs = harness.obj._start_query.call_args.args
        self.assertEqual(jobs[0]['cache_key'][-2], 3)
        job = jobs[0]
        harness.obj._query_jobs[key] = job
        harness.obj._query_running = True
        harness.obj._request_generation = generation
        harness.obj._on_query_results(generation, {key: {
            'line': 1, 'rectangles': [
                {'page': 1, 'h': 80, 'v': 500, 'width': 40, 'height': 10}],
        }})

        marker = harness.obj._visible_marker_data[key]
        self.assertEqual(marker['rect'], (80, 490, 120, 500))
        self.assertNotEqual(marker['rect'], old_rect)
        self.assertEqual(marker['pdf_version'], 3)
        self.assertEqual(marker['page_hash'], 'hash-b')
        self.assertEqual(harness.obj._anchor_cache[job['cache_key']]['rect'],
                         marker['rect'])

    def test_unchanged_page_remaps_when_source_anchor_changed(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        old_rect = harness.obj._visible_marker_data[key]['rect']
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        harness.obj._start_query.assert_called_once()
        self.assertEqual(harness.obj._visible_marker_data[key]['rect'], old_rect)

    def test_previously_visible_marker_is_not_dropped_after_retry_limit(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        job = harness.obj._start_query.call_args.args[1][0]
        job['attempt'] = NS['_MAX_QUERY_ATTEMPTS']
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = 1
        harness.obj._on_query_results(
            1, {key: {'rectangles': [], 'line': 1}})
        self.assertIn(key, harness.obj._visible_marker_data)
        self.assertIn(key, harness.obj._pending_remaps)
        self.assertIsNotNone(harness.obj._retry_timeout_id)

    def test_missing_synctex_keeps_carried_marker_without_querying_stale_index(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.preview.document.build_system.has_synctex_file = False
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        self.assertIn(key, harness.obj._visible_marker_data)
        harness.obj._start_query.assert_not_called()
        self.assertIsNotNone(harness.obj._retry_timeout_id)

    def test_changed_page_remap_keeps_retrying_until_source_mapping_succeeds(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.preview.page_content_hashes = ['hash-b']
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()

        for attempt in range(1, 4):
            generation, jobs = harness.obj._start_query.call_args.args
            job = jobs[0]
            job['attempt'] = attempt
            harness.obj._query_jobs[key] = job
            harness.obj._request_generation = generation
            harness.obj._on_query_results(
                generation, {key: {'rectangles': [], 'line': 1}})
            self.assertNotIn(key, harness.obj._visible_marker_data)
            self.assertIn(key, harness.obj._pending_remaps)
            self.assertIsNotNone(harness.obj._retry_timeout_id)
            harness.obj._cancel_retry()
            harness.obj._refresh_now()

        generation, jobs = harness.obj._start_query.call_args.args
        job = jobs[0]
        job['attempt'] = 4
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = generation
        harness.obj._on_query_results(generation, {key: {
            'line': 1, 'rectangles': [
                {'page': 1, 'h': 90, 'v': 520, 'width': 50, 'height': 12}],
        }})
        self.assertEqual(harness.obj._visible_marker_data[key]['rect'],
                         (90, 508, 140, 520))
        self.assertNotIn(key, harness.obj._pending_remaps)
        self.assertIsNone(harness.obj._retry_timeout_id)

    def test_removed_annotation_prunes_pending_remap(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        harness.preview.formal_pdf_version = 3
        harness.preview.page_content_hashes = ['hash-b']
        harness.obj.on_pdf_changed(harness.preview)
        self.assertIn((harness.document, 1), harness.obj._pending_remaps)
        harness.document.ai_annotations.get_all = Mock(return_value=[])
        harness.obj._refresh_now()
        self.assertEqual(harness.obj._pending_remaps, set())

    def test_deactivate_clears_pending_remap(self):
        harness = PreviewHarness()
        harness.obj._pending_remaps.add((harness.document, 1))
        harness.obj.deactivate()
        self.assertEqual(harness.obj._pending_remaps, set())

    def test_empty_remap_retries_before_dropping_carried_marker(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        job = harness.obj._start_query.call_args.args[1][0]
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = 1
        harness.obj._on_query_results(
            1, {key: {'rectangles': [], 'line': 1}})
        self.assertIn(key, harness.obj._visible_marker_data)
        self.assertIsNotNone(harness.obj._retry_timeout_id)
        retry_id = harness.obj._retry_timeout_id
        harness.obj.refresh.reset_mock()
        callback, args = harness.glib.sources[retry_id]
        self.assertFalse(callback(*args))
        self.assertIsNone(harness.obj._retry_timeout_id)
        harness.obj.refresh.assert_called_once_with()

    def test_retry_success_replaces_carried_marker(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        key = (harness.document, 1)
        harness.annotation['pdf_anchor']['pdf_version'] = 1
        harness.document.save_date = 150.0
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        harness.obj._refresh_now()
        first_job = harness.obj._start_query.call_args.args[1][0]
        first_job['attempt'] = 1
        harness.obj._query_jobs[key] = first_job
        harness.obj._request_generation = 1
        harness.obj._on_query_results(
            1, {key: {'rectangles': [], 'line': 1}})
        self.assertIsNotNone(harness.obj._retry_timeout_id)

        harness.obj._cancel_retry()
        harness.obj._refresh_now()
        generation, jobs = harness.obj._start_query.call_args.args
        second_job = jobs[0]
        second_job['attempt'] = 2
        harness.obj._query_jobs[key] = second_job
        harness.obj._request_generation = generation
        harness.obj._on_query_results(generation, {key: {
            'line': 1, 'rectangles': [
                {'page': 1, 'h': 90, 'v': 520, 'width': 50, 'height': 12}],
        }})
        self.assertEqual(harness.obj._visible_marker_data[key]['rect'],
                         (90, 508, 140, 520))
        self.assertNotIn(second_job['cache_key'], harness.obj._query_attempts)
        self.assertIsNone(harness.obj._retry_timeout_id)

    def test_shutdown_cancels_pending_mapping_retry(self):
        harness = PreviewHarness()
        harness.obj._schedule_retry()
        self.assertIsNotNone(harness.obj._retry_timeout_id)
        harness.obj.shutdown()
        self.assertIsNone(harness.obj._retry_timeout_id)
        self.assertEqual(harness.glib.sources, {})

    def test_new_pdf_without_page_hashes_does_not_carry_old_marker(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        harness.preview.formal_pdf_version = 3
        harness.preview.page_content_hashes = None
        harness.obj.on_pdf_changed(harness.preview)
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_new_pdf_carries_unchanged_page_hash(self):
        harness = PreviewHarness()
        harness.obj._refresh_now()
        harness.preview.formal_pdf_version = 3
        harness.obj.on_pdf_changed(harness.preview)
        marker = harness.obj._visible_marker_data[(harness.document, 1)]
        self.assertEqual(marker['pdf_version'], 3)
        self.assertEqual(marker['page_hash'], 'hash-a')

    def test_diff_mode_clears_markers(self):
        harness = PreviewHarness()
        harness.preview.showing_diff_pdf = True
        harness.obj._refresh_now()
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._clear_markers.assert_called_once_with()
        harness.obj._publish_markers.assert_not_called()


class AsyncResultTest(unittest.TestCase):

    def test_query_attempts_increment_for_same_cache_key(self):
        harness = PreviewHarness()
        harness.obj._start_query = NS['_start_query'].__get__(
            harness.obj, PreviewHarness)
        harness.obj._query_worker = Mock()
        NS['threading'].Thread = FakeThread
        try:
            job = {'marker_key': (harness.document, 1), 'cache_key': 'cache'}
            harness.obj._start_query(1, [job])
            self.assertEqual(job['attempt'], 1)
            second_job = dict(job)
            harness.obj._start_query(2, [second_job])
            self.assertEqual(second_job['attempt'], 2)
            self.assertEqual(harness.obj._query_attempts['cache'], 2)
        finally:
            del NS['threading'].Thread

    def test_valid_result_uses_first_page_and_converts_v_to_top(self):
        harness = PreviewHarness()
        key = (harness.document, 1)
        job = {
            'marker_key': key,
            'cache_key': harness.obj._cache_key(
                harness.document, harness.annotation, 0, 5),
            'document': harness.document, 'annotation_id': 1,
            'filename': '/p/main.tex', 'lines': ['alpha beta\n'],
        }
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = 1
        result = {key: {'line': 1, 'rectangles': [
            {'page': 2, 'h': 5, 'v': 90, 'width': 10, 'height': 8},
            {'page': 1, 'h': 20, 'v': 70, 'width': 30, 'height': 12},
        ]}}
        self.assertFalse(harness.obj._on_query_results(1, result))
        anchor = harness.obj._anchor_cache[job['cache_key']]
        self.assertEqual(anchor['page'], 0)
        self.assertEqual(anchor['rect'], (20, 58, 50, 70))
        self.assertIn(key, harness.obj._visible_marker_data)

    def test_out_of_range_page_is_not_cached_or_published(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        result[key]['rectangles'][0]['page'] = 2
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_invalid_page_is_ignored_when_valid_page_is_available(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        result[key]['rectangles'].insert(0, {
            'page': 0, 'h': 1, 'v': 5, 'width': 2, 'height': 3})
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache[job['cache_key']]['page'], 0)
        self.assertIn(key, harness.obj._visible_marker_data)

    def test_result_is_discarded_when_marks_moved_during_query(self):
        harness = PreviewHarness()
        key = (harness.document, 1)
        job = {
            'marker_key': key,
            'cache_key': harness.obj._cache_key(
                harness.document, harness.annotation, 0, 5),
            'document': harness.document, 'annotation_id': 1,
            'filename': '/p/main.tex', 'lines': ['alpha beta\n'],
        }
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = 1
        harness.document.ai_annotations.get_iters = Mock(return_value=(
            FakeIter(2, 2), FakeIter(7, 5)))
        result = {key: {'line': 1, 'rectangles': [
            {'page': 1, 'h': 20, 'v': 70, 'width': 30, 'height': 12}]}}
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_stale_generation_is_discarded(self):
        harness = PreviewHarness()
        harness.obj._request_generation = 2
        harness.obj._on_query_results(1, {})
        harness.obj._publish_markers.assert_not_called()
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_invalidate_bumps_generation(self):
        harness = PreviewHarness()
        harness.obj._request_generation = 3
        harness.obj._invalidate_requests()
        self.assertEqual(harness.obj._request_generation, 4)


def make_running_job(harness):
    key = (harness.document, 1)
    job = {
        'marker_key': key,
        'cache_key': harness.obj._cache_key(
            harness.document, harness.annotation, 0, 5),
        'document': harness.document,
        'annotation_id': 1,
        'number': 4,
        'filename': '/p/main.tex',
        'lines': ['alpha beta\n'],
    }
    result = {key: {'line': 1, 'rectangles': [
        {'page': 1, 'h': 20, 'v': 70, 'width': 30, 'height': 12},
    ]}}
    harness.obj._query_jobs[key] = job
    harness.obj._query_running = True
    harness.obj._request_generation = 1
    return key, job, result


class OriginsWorkerTest(unittest.TestCase):
    '''PhiTeX live：批注角标先用 session origins 定位，失败再回退 synctex。'''

    def job(self, session):
        return {
            'marker_key': 'marker', 'cache_key': 'cache',
            'document': None, 'annotation_id': 1,
            'filename': '/p/main.tex', 'pdf_filename': '/p/main.pdf',
            'directory': '/p', 'line': 1, 'end_line': 1, 'offset': 1,
            'lines': ['alpha beta\n'], 'phitex_session': session,
        }

    def results(self, harness):
        source = list(harness.glib.sources.values())[0]
        return source[1][1]

    def test_origins_hit_skips_synctex(self):
        harness = PreviewHarness()
        session = Mock()
        session.where_at.return_value = {
            'page': 1, 'h': 20.0, 'v': 70.0, 'width': 30.0, 'height': 12.0}
        NS['synctex_query'].query_rectangles.reset_mock()
        harness.obj._query_worker(1, [self.job(session)])
        result = self.results(harness)['marker']
        self.assertTrue(result['origins'])
        self.assertEqual(result['line'], 1)
        self.assertEqual(result['rectangles'][0]['page'], 1)
        NS['synctex_query'].query_rectangles.assert_not_called()

    def test_origins_miss_falls_back_to_synctex(self):
        harness = PreviewHarness()
        session = Mock()
        session.where_at.return_value = None
        rectangle = {'page': 1, 'h': 20.0, 'v': 70.0,
                     'width': 30.0, 'height': 12.0}
        NS['synctex_query'].query_rectangles = Mock(return_value=[rectangle])
        harness.obj._query_worker(1, [self.job(session)])
        result = self.results(harness)['marker']
        self.assertFalse(result['origins'])
        self.assertEqual(result['rectangles'], [rectangle])

    def test_origins_result_skips_text_refilter(self):
        harness = PreviewHarness()
        key = (harness.document, 1)
        job = {
            'marker_key': key,
            'cache_key': harness.obj._cache_key(
                harness.document, harness.annotation, 0, 5),
            'document': harness.document, 'annotation_id': 1,
            'filename': '/p/main.tex', 'lines': ['alpha beta\n'],
        }
        harness.obj._query_jobs[key] = job
        harness.obj._request_generation = 1
        harness.preview.document.build_system._phitex_synctex_lines_unreliable = lambda: True
        rectangle = {'page': 1, 'h': 20.0, 'v': 70.0,
                     'width': 30.0, 'height': 12.0}
        harness.obj._on_query_results(1, {key: {
            'line': 1, 'origins': True,
            'rectangles': [rectangle, dict(rectangle)]}})
        harness.preview._find_rectangle_for_source_text.assert_not_called()


class LifecycleTest(unittest.TestCase):

    def test_refresh_during_query_only_marks_pending(self):
        harness = PreviewHarness()
        harness.annotation['pdf_anchor'] = None
        harness.obj._query_running = True
        harness.obj._refresh_now()
        self.assertTrue(harness.obj._pending_refresh)
        harness.obj._start_query.assert_not_called()

        harness.obj._publish_markers.reset_mock()
        harness.obj._on_query_results(0, {})
        self.assertFalse(harness.obj._query_running)
        self.assertFalse(harness.obj._pending_refresh)
        harness.obj.refresh.assert_called_once_with()
        harness.obj._publish_markers.assert_not_called()

    def test_deactivate_discards_inflight_result_and_activate_refreshes(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        harness.obj._visible_marker_data[key] = {'number': 4}
        harness.obj.deactivate()
        self.assertFalse(harness.obj._active)
        self.assertEqual(harness.obj._request_generation, 2)
        self.assertEqual(harness.obj._query_jobs, {})
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._clear_markers.assert_called_once_with()

        harness.obj.activate()
        self.assertTrue(harness.obj._active)
        harness.obj.refresh.assert_called_once_with()
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._publish_markers.assert_not_called()

    def test_shutdown_cancels_idle_disconnects_signals_and_ignores_late_result(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        idle_id = harness.glib.idle_add(lambda: False)
        harness.obj._refresh_idle_id = idle_id
        harness.obj.shutdown()

        self.assertTrue(harness.obj._shutdown)
        self.assertFalse(harness.obj._active)
        self.assertIsNone(harness.obj._refresh_idle_id)
        self.assertEqual(harness.glib.sources, {})
        self.assertEqual(harness.obj._request_generation, 2)
        self.assertEqual(
            {item[0] for item in harness.preview.disconnections},
            {'pdf_changed', 'layout_changed', 'diff_state_changed',
             'pdf_stale_changed'})
        self.assertEqual(
            [item[0] for item in harness.workspace.disconnections],
            ['ai_annotations_changed'])
        self.assertEqual(
            [item[0] for item in harness.preview.document.build_system.disconnections],
            ['can_sync_changed'])
        self.assertEqual(
            [item[0] for item in harness.preview.view.content.disconnections],
            ['size_changed'])

        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._publish_markers.assert_not_called()
        harness.obj.refresh.reset_mock()
        harness.obj.activate()
        harness.obj.refresh.assert_not_called()

    def test_result_is_discarded_when_document_closed_during_query(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        harness.workspace.open_documents.remove(harness.document)
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_result_is_discarded_when_formal_pdf_rebuilt_during_query(self):
        harness = PreviewHarness()
        key, job, result = make_running_job(harness)
        harness.preview.formal_pdf_version += 1
        harness.obj._on_query_results(1, result)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})

    def test_pdf_change_invalidates_cache_and_inflight_generation(self):
        harness = PreviewHarness()
        key = (harness.document, 1)
        cache_key = harness.obj._cache_key(
            harness.document, harness.annotation, 0, 5)
        harness.obj._anchor_cache[cache_key] = {'page': 0, 'rect': (1, 2, 3, 4)}
        harness.obj._visible_marker_data[key] = {'number': 4}
        harness.obj._request_generation = 5
        harness.obj.on_pdf_changed(harness.preview)
        self.assertEqual(harness.obj._request_generation, 6)
        self.assertEqual(harness.obj._anchor_cache, {})
        self.assertEqual(harness.obj._visible_marker_data, {})
        harness.obj._publish_markers.assert_called_once_with()
        harness.obj.refresh.assert_called_once_with()

    def test_workspace_change_invalidates_only_changed_document_cache(self):
        harness = PreviewHarness()
        cache_key = harness.obj._cache_key(
            harness.document, harness.annotation, 0, 5)
        other_key = (object(), 99)
        harness.obj._anchor_cache[cache_key] = {'page': 0}
        harness.obj._anchor_cache[other_key] = {'page': 1}
        harness.obj.on_workspace_annotations_changed(
            harness.workspace, harness.document)
        self.assertNotIn(cache_key, harness.obj._anchor_cache)
        self.assertIn(other_key, harness.obj._anchor_cache)
        harness.obj.refresh.assert_called_once_with()


class ContextMenuInteractionTest(unittest.TestCase):

    def test_right_click_on_badge_does_not_open_pdf_menu(self):
        tree = ast.parse(CONTEXT_MENU_SOURCE.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'ContextMenu')
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == 'on_secondary_button_press')
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]),
                     str(CONTEXT_MENU_SOURCE), 'exec'), namespace)
        menu = type('ContextMenu', (), {})()
        menu.on_secondary_button_press = namespace[
            'on_secondary_button_press'].__get__(menu, ContextMenuInteractionTest)
        menu.preview = SimpleNamespace(
            layout=object(),
            annotations=SimpleNamespace(hit_test=Mock(return_value=object())))
        content = SimpleNamespace(scrolling_offset_x=0, scrolling_offset_y=0)
        self.assertTrue(menu.on_secondary_button_press(content, (10, 20, 0)))
        menu.preview.annotations.hit_test.assert_called_once_with(10, 20)


class ControllerInteractionTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        tree = ast.parse(CONTROLLER_SOURCE.read_text(encoding='utf-8'))
        controller = next(node for node in tree.body
                          if isinstance(node, ast.ClassDef)
                          and node.name == 'PreviewController')
        cls.namespace = {'Gdk': SimpleNamespace(ModifierType=SimpleNamespace(
            CONTROL_MASK=1 << 2))}
        for node in controller.body:
            if (isinstance(node, ast.FunctionDef)
                    and node.name in {'_annotation_at', 'update_cursor',
                                      'on_primary_button_press',
                                      'on_primary_button_release'}):
                exec(compile(ast.Module(body=[node], type_ignores=[]),
                             str(CONTROLLER_SOURCE), 'exec'), cls.namespace)

    def make_controller(self, marker):
        controller = type('PreviewController', (), {})()
        for name in ('_annotation_at', 'update_cursor', 'on_primary_button_press',
                     'on_primary_button_release'):
            setattr(controller, name,
                    self.namespace[name].__get__(controller, ControllerInteractionTest))
        marker_object = object()
        controller.preview = SimpleNamespace(
            layout=object(),
            annotations=SimpleNamespace(
                hit_test=Mock(return_value=marker_object if marker else None),
                get_tooltip=Mock(return_value='annotation tooltip')),
            init_backward_sync=Mock(), use_magnifier=False,
            begin_text_selection=Mock(),
            area_select_mode=False, area_drag=None)
        controller.cursor_default = 'default'
        controller._set_hover_feedback = Mock()
        controller.view = SimpleNamespace(content=SimpleNamespace(
            cursor_x=10, cursor_y=20, scrolling_offset_x=0,
            scrolling_offset_y=0, width=800))
        return controller, marker_object

    def test_hover_uses_default_cursor_and_shared_tooltip(self):
        controller, marker = self.make_controller(True)
        self.assertTrue(controller.update_cursor())
        controller._set_hover_feedback.assert_called_once_with(
            'default', '', 'annotation tooltip')

    def test_plain_and_ctrl_click_on_badge_are_consumed(self):
        for state in (0, 1 << 2):
            with self.subTest(state=state):
                controller, marker = self.make_controller(True)
                self.assertTrue(controller.on_primary_button_press(
                    controller.view.content, (10, 20, state)))
                controller.preview.init_backward_sync.assert_not_called()
                controller.preview.begin_text_selection.assert_not_called()

    def test_badge_release_does_not_finish_old_selection_or_snap_block(self):
        controller, marker = self.make_controller(True)
        controller.preview.text_selection = {
            'anchor': (1, 2), 'head': (30, 40)}
        controller.preview.finish_text_selection = Mock()
        controller.preview.clear_text_selection = Mock()
        controller.preview.snap_block_at = Mock()
        controller.view.content.queue_draw = Mock()
        self.assertTrue(controller.on_primary_button_release(
            controller.view.content, (10, 20, 0)))
        controller.preview.finish_text_selection.assert_not_called()
        controller.preview.clear_text_selection.assert_not_called()
        controller.preview.snap_block_at.assert_not_called()
        controller.view.content.queue_draw.assert_not_called()


class AiSwitchVisibilityTest(unittest.TestCase):

    def _harness(self, ai_enabled):
        harness = PreviewHarness()
        harness.preview.document.settings.ai_enabled = ai_enabled
        return harness

    def test_can_display_follows_ai_switch(self):
        harness = self._harness(False)
        self.assertFalse(harness.obj._can_display())
        harness.preview.document.settings.ai_enabled = True
        self.assertTrue(harness.obj._can_display())

    def test_can_display_still_false_in_diff_mode(self):
        harness = self._harness(True)
        harness.preview.showing_diff_pdf = True
        self.assertFalse(harness.obj._can_display())

    def test_hit_test_returns_none_when_disabled(self):
        harness = self._harness(False)
        harness.obj.markers = [{'badge_rect': (0, 0, 10, 10)}]
        self.assertIsNone(harness.obj.hit_test(5, 5))

    def test_on_ai_enabled_changed_clears_markers_but_keeps_anchor_cache(self):
        harness = self._harness(False)
        harness.obj._anchor_cache['keep'] = {'page': 0}
        harness.obj._visible_marker_data['drop'] = {}
        harness.obj._pending_remaps.add('drop')
        generation = harness.obj._request_generation
        harness.obj.on_ai_enabled_changed()
        self.assertEqual(harness.obj._visible_marker_data, {})
        self.assertEqual(harness.obj._pending_remaps, set())
        self.assertGreater(harness.obj._request_generation, generation)
        harness.obj._clear_markers.assert_called_once_with()
        harness.obj.refresh.assert_called_once_with()
        self.assertIn('keep', harness.obj._anchor_cache)


if __name__ == '__main__':
    unittest.main()
