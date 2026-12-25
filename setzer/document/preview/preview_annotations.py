#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 批注角标：跨文档收集、SyncTeX 映射、overlay 徽标与命中测试。'''

import math
import os
import threading

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from setzer.ai_fix import source_blocks
from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_HEIGHT,
    BADGE_MIN_WIDTH,
    BADGE_STYLE_CLASS,
)
from setzer.document.preview import annotation_geometry
from setzer.helpers import synctex_query


_MAX_SCAN_LINES = 60
_MAX_QUERY_LINES = 3
_QUERY_TIMEOUT = 2.0
_MAX_QUERY_ATTEMPTS = 3
_QUERY_RETRY_DELAY_MS = 300
_QUERY_RETRY_MAX_DELAY_MS = 3000


def _is_content_line(text):
    stripped = text.strip()
    if not stripped or stripped.startswith('%'):
        return False
    if source_blocks.BOUNDARY_LINE_RE.match(stripped):
        return False
    return not source_blocks.is_no_output_line(stripped)


def _candidate_queries(job):
    '''返回少量 (1-based line, 1-based column) 候选，避免逐行子进程风暴。'''
    lines = job['lines']
    if not lines:
        return []
    start_line = max(1, min(job['line'], len(lines)))
    # 扫描上限只限制普通候选的逐行回退，不能否决 nearest_content_line()
    # 对边界/无输出行的块内重定向；后者可能位于用户选区之外。
    end_line = min(max(start_line, job['end_line']), len(lines),
                   start_line + _MAX_SCAN_LINES - 1)
    first_line = source_blocks.nearest_content_line(lines, start_line)
    candidates = []
    if 1 <= first_line <= len(lines) and _is_content_line(lines[first_line - 1]):
        offset = job['offset'] if first_line == start_line else 1
        candidates.append((first_line, offset))
    for line in range(start_line, end_line + 1):
        if line == first_line or not _is_content_line(lines[line - 1]):
            continue
        candidates.append((line, 1))
        if len(candidates) >= _MAX_QUERY_LINES:
            break
    return candidates[:_MAX_QUERY_LINES]


class PreviewAnnotations(object):
    '''每个 Preview 一个；只有当前活跃预览会执行映射。'''

    def __init__(self, preview):
        self.preview = preview
        self.workspace = getattr(ServiceLocator, 'workspace', None)
        self.markers = list()
        self._labels = dict()
        self._visible_marker_data = dict()
        self._anchor_cache = dict()
        self._query_jobs = dict()
        self._request_generation = 0
        self._query_running = False
        self._pending_refresh = False
        self._refresh_idle_id = None
        self._retry_timeout_id = None
        self._query_attempts = dict()
        self._pending_remaps = set()
        self._active = False
        self._shutdown = False
        self._visible_pdf_date = None
        self._build_system = getattr(self.preview.document, 'build_system', None)

        preview.connect('pdf_changed', self.on_pdf_changed)
        preview.connect('layout_changed', self.on_layout_changed)
        preview.connect('diff_state_changed', self.on_diff_state_changed)
        preview.connect('pdf_stale_changed', self.on_pdf_stale_changed)
        if self.workspace is not None:
            self.workspace.connect('ai_annotations_changed',
                                   self.on_workspace_annotations_changed)
        connect_sync = getattr(self._build_system, 'connect', None)
        if callable(connect_sync):
            connect_sync('can_sync_changed', self.on_sync_state_changed)
        self._size_callback = self.on_view_size_changed
        preview.view.content.connect('size_changed', self._size_callback)

    # ---- 生命周期与信号 ----

    def activate(self):
        if self._shutdown:
            return
        self._active = True
        self.refresh()

    def deactivate(self):
        self._active = False
        self._invalidate_requests()
        self._query_jobs.clear()
        self._visible_marker_data.clear()
        self._pending_remaps.clear()
        self._clear_markers()

    def ai_enabled(self):
        '''角标跟随 AI 总开关；只隐藏显示，不触碰批注数据。'''
        return is_ai_agent_enabled(
            getattr(getattr(self.preview, 'document', None), 'settings', None))

    def on_ai_enabled_changed(self):
        '''AI 总开关切换：作废在途映射，清掉已发布的角标再刷新。

        不清 `_anchor_cache`：缓存键含正式 PDF 版本与路径，重开同版本
        可直接复用，重新开启时无需重跑 SyncTeX。'''
        self._invalidate_requests()
        self._query_jobs.clear()
        self._visible_marker_data.clear()
        self._pending_remaps.clear()
        self._clear_markers()
        self.refresh()

    def shutdown(self):
        if self._shutdown:
            return
        self._shutdown = True
        self._active = False
        self._invalidate_requests()
        if self._refresh_idle_id is not None:
            try:
                GLib.source_remove(self._refresh_idle_id)
            except (TypeError, ValueError):
                pass
            self._refresh_idle_id = None
        for change_code, callback in (
                ('pdf_changed', self.on_pdf_changed),
                ('layout_changed', self.on_layout_changed),
                ('diff_state_changed', self.on_diff_state_changed),
                ('pdf_stale_changed', self.on_pdf_stale_changed)):
            try:
                self.preview.disconnect(change_code, callback)
            except (KeyError, TypeError, AttributeError):
                pass
        if self.workspace is not None:
            try:
                self.workspace.disconnect('ai_annotations_changed',
                                          self.on_workspace_annotations_changed)
            except (KeyError, TypeError, AttributeError):
                pass
        disconnect_sync = getattr(self._build_system, 'disconnect', None)
        if callable(disconnect_sync):
            try:
                disconnect_sync('can_sync_changed', self.on_sync_state_changed)
            except (KeyError, TypeError, AttributeError):
                pass
        try:
            self.preview.view.content.disconnect(
                'size_changed', self._size_callback)
        except (KeyError, TypeError, AttributeError):
            pass
        self._visible_marker_data.clear()
        self._anchor_cache.clear()
        self._query_jobs.clear()
        self._pending_remaps.clear()
        self._clear_markers()

    def on_pdf_changed(self, preview):
        self._visible_pdf_date = preview.get_pdf_date()
        # 源码批注是持久真源；重编译前已成功映射的角标必须持续从源码
        # 反推新 PDF 位置，不能因几次 SyncTeX 空结果就永久放弃。
        self._pending_remaps.update(self._visible_marker_data)
        self._invalidate_requests()
        self._anchor_cache.clear()
        self._carry_unchanged_page_markers()
        self._publish_markers()
        self.refresh()

    def on_layout_changed(self, preview):
        self._publish_markers()

    def on_diff_state_changed(self, preview):
        self.refresh()

    def on_pdf_stale_changed(self, preview):
        self.refresh()

    def on_sync_state_changed(self, build_system, can_sync):
        # 影子 SyncTeX 安装完成会重置新鲜度；这是新一代索引，重试预算
        # 必须重新开始，不能沿用前一代 phitex 索引的失败次数。
        self._cancel_retry()
        self._query_attempts.clear()
        self.refresh()

    def _page_hash(self, page):
        hashes = getattr(self.preview, 'page_content_hashes', None)
        if not hashes or page < 0 or page >= len(hashes):
            return None
        return hashes[page]

    def _carry_unchanged_page_markers(self):
        '''新 PDF 只保留页面内容哈希未变的角标，变化页等待新鲜 SyncTeX。'''
        version = self._formal_pdf_version()
        carried = {}
        for key, marker in self._visible_marker_data.items():
            page = marker.get('page', -1)
            page_hash = self._page_hash(page)
            page_size = (tuple(self.preview.page_sizes[page])
                         if 0 <= page < len(self.preview.page_sizes) else None)
            if (page_hash is not None and marker.get('page_hash') == page_hash
                    and marker.get('page_size') == page_size):
                carried[key] = dict(marker, pdf_version=version,
                                    page_hash=page_hash, page_size=page_size)
        self._visible_marker_data = carried

    def on_view_size_changed(self, content, *arguments):
        self._publish_markers()

    def on_workspace_annotations_changed(self, workspace, document):
        for cache_key in list(self._anchor_cache):
            if cache_key[0] is document:
                del self._anchor_cache[cache_key]
        self._cancel_retry()
        self._query_attempts.clear()
        self.refresh()

    # ---- 刷新与映射 ----

    def refresh(self):
        if self._shutdown or self._refresh_idle_id is not None:
            return
        self._refresh_idle_id = GLib.idle_add(self._refresh_now)

    def _refresh_now(self):
        self._refresh_idle_id = None
        if self._shutdown:
            return False
        if not self._active or not self._can_display():
            self._invalidate_requests()
            self._visible_marker_data.clear()
            self._clear_markers()
            return False

        self._request_generation += 1
        generation = self._request_generation
        # PhiTeX live：角标定位优先用 watch 的 origins（`session where --at`），
        # 与内置 viewer 同源。它不依赖 synctex 新鲜度，所以只要 session 在，
        # 即便影子 sidecar 还标着 stale 也可以映射。
        phitex_session = None
        live_check = getattr(self._build_system, 'is_phitex_live_build', None)
        if callable(live_check) and live_check():
            phitex_session = getattr(self._build_system,
                                     '_get_phitex_session', lambda: None)()
        sync_ready = self._synctex_is_fresh() or phitex_session is not None
        visible = dict()
        jobs = []
        seen_keys = set()
        # 同一文档可能有数十条待映射批注。SyncTeX 只需要同一份源码行快照，
        # 原实现却在每条批注上重新抽取并 splitlines 整篇 buffer。按文档
        # 惰性取一次，且没有待查询任务时完全不复制源码。
        source_lines_by_document = {}
        retry_needed = False
        for document in self._documents():
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            for annotation in model.get_all():
                # 已发送（History）批注不再在 PDF 上显示角标。
                if annotation.get('sent'):
                    continue
                key = (document, annotation['id'])
                iters = model.get_iters(annotation)
                line_range = model.get_line_range(annotation)
                filename = document.get_filename()
                if iters is None or line_range is None or filename is None:
                    continue
                seen_keys.add(key)
                start, end = iters
                anchor = self._native_anchor(annotation)
                if anchor is not None:
                    self._pending_remaps.discard(key)
                    visible[key] = self._marker_data(
                        document, annotation, anchor)
                    continue
                existing = self._visible_marker_data.get(key)
                source_key = self._source_key(
                    document, annotation, start.get_offset(), end.get_offset())
                if (existing is not None
                        and existing.get('pdf_version') == self._formal_pdf_version()):
                    visible[key] = dict(
                        existing, number=model.get_number(annotation),
                        page_hash=self._page_hash(existing.get('page', -1)),
                        page_size=existing.get('page_size'))
                    if existing.get('source_key') == source_key:
                        self._pending_remaps.discard(key)
                        continue
                    visible[key]['needs_refresh'] = True
                    # 页面内容未变时先保留旧角标避免闪烁，但源码锚点变化
                    # 仍必须重映射，避免同页重复文本被旧角标误指。
                if not sync_ready or not self._source_is_current(document):
                    if key in self._pending_remaps:
                        retry_needed = True
                    continue
                cache_key = self._cache_key(
                    document, annotation, start.get_offset(), end.get_offset())
                anchor = self._anchor_cache.get(cache_key)
                if anchor is not None:
                    self._query_attempts.pop(cache_key, None)
                    self._pending_remaps.discard(key)
                    visible[key] = self._marker_data(
                        document, annotation, anchor)
                    continue
                lines = source_lines_by_document.get(document)
                if lines is None:
                    lines = document.source_buffer.get_text(
                        document.source_buffer.get_start_iter(),
                        document.source_buffer.get_end_iter(), True).splitlines(
                            keepends=True)
                    source_lines_by_document[document] = lines
                jobs.append({
                    'marker_key': key,
                    'cache_key': cache_key,
                    'document': document,
                    'annotation_id': annotation['id'],
                    'number': model.get_number(annotation),
                    'filename': filename,
                    'pdf_filename': self.preview.pdf_filename,
                    'directory': synctex_query.synctex_directory_for_source(
                        self.preview.document.get_filename() or filename,
                        self.preview.pdf_filename),
                    'line': line_range[0],
                    'end_line': line_range[1],
                    'offset': start.get_line_offset() + 1,
                    'start_offset': start.get_offset(),
                    'end_offset': end.get_offset(),
                    'lines': lines,
                    'phitex_session': phitex_session,
                })
        self._pending_remaps.intersection_update(seen_keys)
        self._visible_marker_data = visible
        self._publish_markers()
        if self._query_running:
            self._pending_refresh = True
            return False
        if jobs:
            self._start_query(generation, jobs)
        elif retry_needed:
            self._schedule_retry()
        return False

    def _can_display(self):
        preview = self.preview
        if not self.ai_enabled():
            return False
        return (not preview.showing_diff_pdf
                and preview.poppler_document is not None
                and preview.pdf_filename is not None)

    def _documents(self):
        if self.workspace is not None:
            return self.workspace.open_documents
        return [self.preview.document]

    def _formal_pdf_version(self):
        return getattr(self.preview, 'formal_pdf_version', self.preview.pdf_version)

    def _source_is_current(self, document):
        filename = document.get_filename()
        if filename is None or document.source_buffer.get_modified():
            return False
        pdf_date = self._visible_pdf_date
        if pdf_date is None:
            pdf_date = self.preview.get_pdf_date()
        save_date = getattr(document, 'save_date', None)
        return not (pdf_date is None or save_date is None
                    or save_date > pdf_date + 0.001)

    def _synctex_is_fresh(self):
        freshness_check = getattr(self._build_system, 'synctex_is_fresh', None)
        if not callable(freshness_check):
            return True
        # 构建可能产出 PDF 但复制 SyncTeX 失败。此时不能用上一轮残留的
        # 索引去重映射新 PDF；保留已继承角标，等后续构建或索引就绪信号。
        return (bool(freshness_check())
                and getattr(self._build_system, 'has_synctex_file', True) is not False)

    def _native_anchor(self, annotation):
        anchor = annotation.get('pdf_anchor')
        if not isinstance(anchor, dict):
            return None
        filename = anchor.get('filename')
        if (not isinstance(filename, str)
                or os.path.normcase(os.path.realpath(filename)) != os.path.normcase(
                    os.path.realpath(self.preview.pdf_filename))
                or anchor.get('pdf_version') != self._formal_pdf_version()):
            return None
        page = anchor.get('page')
        rect = anchor.get('rect')
        if (not isinstance(page, int) or page < 0
                or page >= len(self.preview.page_sizes)
                or not isinstance(rect, (tuple, list)) or len(rect) != 4):
            return None
        if not all(isinstance(value, (int, float)) and math.isfinite(value)
                   for value in rect):
            return None
        x1, y1, x2, y2 = rect
        if x2 <= x1 or y2 <= y1:
            return None
        return {'page': page, 'rect': tuple(rect)}

    def _source_key(self, document, annotation, start_offset, end_offset):
        return (document, annotation['id'], start_offset, end_offset,
                getattr(document, 'save_date', None),
                os.path.normcase(os.path.realpath(document.get_filename())))

    def _cache_key(self, document, annotation, start_offset, end_offset):
        return self._source_key(
            document, annotation, start_offset, end_offset) + (
                self._formal_pdf_version(),
                os.path.normcase(os.path.realpath(self.preview.pdf_filename)))

    def _marker_data(self, document, annotation, anchor):
        model = document.ai_annotations
        iters = model.get_iters(annotation)
        source_key = (self._source_key(
            document, annotation, iters[0].get_offset(), iters[1].get_offset())
            if iters is not None else None)
        return {
            'document': document,
            'annotation_id': annotation['id'],
            'number': model.get_number(annotation),
            'page': anchor['page'],
            'rect': anchor['rect'],
            'pdf_version': self._formal_pdf_version(),
            'page_hash': self._page_hash(anchor['page']),
            'page_size': tuple(self.preview.page_sizes[anchor['page']]),
            'source_key': source_key,
        }

    def _start_query(self, generation, jobs):
        self._cancel_retry()
        self._query_running = True
        for job in jobs:
            cache_key = job['cache_key']
            attempt = self._query_attempts.get(cache_key, 0) + 1
            self._query_attempts[cache_key] = attempt
            job['attempt'] = attempt
        self._query_jobs = {job['marker_key']: job for job in jobs}
        threading.Thread(target=self._query_worker,
                         args=(generation, list(jobs)), daemon=True).start()

    def _query_worker(self, generation, jobs):
        results = dict()
        # 同一行常被多条批注共享，origin 查询按 (filename, line) 去重。
        origin_cache = dict()
        for job in jobs:
            rectangles = []
            query_line = None
            origins = False
            try:
                session = job.get('phitex_session')
                # 注意：where --at 给的是该行字形并集盒，live 下角标因此是
                # 行粒度（synctex 曾能按选区给出更窄的盒）。
                if session is not None:
                    for line, offset in _candidate_queries(job):
                        key = (job['filename'], line)
                        if key not in origin_cache:
                            origin_cache[key] = session.where_at(
                                job['filename'], line)
                        rectangle = origin_cache[key]
                        if rectangle is not None:
                            rectangles = [rectangle]
                            query_line = line
                            origins = True
                            break
                if not rectangles:
                    directory = job['directory']
                    for line, offset in _candidate_queries(job):
                        rectangles = synctex_query.query_rectangles(
                            job['filename'], job['pdf_filename'],
                            line, directory, offset=offset,
                            timeout=_QUERY_TIMEOUT)
                        query_line = line
                        if rectangles:
                            break
            except Exception:
                rectangles = []
                origins = False
            results[job['marker_key']] = {
                'rectangles': rectangles, 'line': query_line,
                'origins': origins}
        GLib.idle_add(self._on_query_results, generation, results)

    def _on_query_results(self, generation, results):
        self._query_running = False
        pending = self._pending_refresh
        self._pending_refresh = False
        if self._shutdown:
            return False
        if generation != self._request_generation or not self._can_display():
            if pending:
                self.refresh()
            return False

        build_system = getattr(self.preview.document, 'build_system', None)
        phitex_unreliable = (callable(getattr(build_system,
                                             '_phitex_synctex_lines_unreliable', None))
                             and build_system._phitex_synctex_lines_unreliable())
        retry_needed = False
        for key, result in results.items():
            job = self._query_jobs.pop(key, None)
            if job is None:
                continue
            document = job['document']
            model = getattr(document, 'ai_annotations', None)
            annotation = model.get_by_id(job['annotation_id']) if model else None
            if (annotation is None or annotation.get('sent')
                    or document not in self._documents()
                    or not self._source_is_current(document)
                    or not self._synctex_is_fresh()):
                continue
            iters = model.get_iters(annotation)
            if iters is None:
                continue
            current_cache_key = self._cache_key(
                document, annotation, iters[0].get_offset(), iters[1].get_offset())
            if current_cache_key != job['cache_key']:
                continue
            rectangles = [item for item in result.get('rectangles') or []
                          if isinstance(item, dict)
                          and isinstance(item.get('page'), int)
                          and 1 <= item['page'] <= len(self.preview.page_sizes)]
            if (not result.get('origins') and rectangles
                    and (phitex_unreliable or len(rectangles) > 1)):
                query_line = result.get('line')
                source_text = (job['lines'][query_line - 1]
                               if query_line and query_line <= len(job['lines'])
                               else '')
                matched = self.preview._find_rectangle_for_source_text(
                    source_text, rectangles)
                if matched is not None:
                    rectangles = ([matched] if 1 <= matched.get('page', 0)
                                  <= len(self.preview.page_sizes) else [])
            if not rectangles:
                # 外部编译器刚替换 PDF 时，SyncTeX 可能晚几帧落盘。重编译前
                # 已成功映射的批注以持久源码 marks 为准持续反推，不设放弃
                # 次数；新批注仍用有限重试，避免无输出行永久占用查询。
                if (key in self._pending_remaps
                        or job.get('attempt', 1) < _MAX_QUERY_ATTEMPTS):
                    retry_needed = True
                elif self._visible_marker_data.get(key, {}).get('needs_refresh'):
                    self._visible_marker_data.pop(key, None)
                continue
            rectangle = min(rectangles, key=lambda item: (
                item['page'], item['v'] - item['height'], item['h']))
            anchor = {
                'page': rectangle['page'] - 1,
                'rect': annotation_geometry.synctex_rectangle_to_topdown(
                    rectangle),
            }
            self._anchor_cache[job['cache_key']] = anchor
            self._query_attempts.pop(job['cache_key'], None)
            self._pending_remaps.discard(key)
            self._visible_marker_data[key] = self._marker_data(
                document, annotation, anchor)
        self._publish_markers()
        if pending:
            self.refresh()
        elif retry_needed or self._pending_remaps:
            self._schedule_retry()
        return False

    def _schedule_retry(self):
        if self._shutdown or self._retry_timeout_id is not None:
            return
        attempt = max(self._query_attempts.values(), default=1)
        delay = min(_QUERY_RETRY_DELAY_MS * (2 ** max(0, attempt - 1)),
                    _QUERY_RETRY_MAX_DELAY_MS)
        self._retry_timeout_id = GLib.timeout_add(
            delay, self._retry_refresh)

    def _retry_refresh(self):
        self._retry_timeout_id = None
        if not self._shutdown:
            self.refresh()
        return False

    def _cancel_retry(self):
        if self._retry_timeout_id is None:
            return
        try:
            GLib.source_remove(self._retry_timeout_id)
        except (TypeError, ValueError):
            pass
        self._retry_timeout_id = None

    def _invalidate_requests(self):
        self._request_generation += 1
        self._pending_refresh = False
        self._cancel_retry()
        self._query_attempts.clear()

    # ---- 徽标布局与查询 ----

    def _label_for(self, key, number):
        label = self._labels.get(key)
        if label is None:
            label = Gtk.Label(label=str(number))
            label.add_css_class(BADGE_STYLE_CLASS)
            label.add_css_class('numeric')
            label.set_can_target(False)
            label.set_selectable(False)
            label.set_size_request(UIZoomManager.scale_px(BADGE_MIN_WIDTH),
                                   UIZoomManager.scale_px(BADGE_HEIGHT))
            label.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [_('AI Annotation {number}').format(number=number)])
            self.preview.view.content.add_overlay_widget(label)
            self._labels[key] = label
        else:
            label.set_text(str(number))
        return label

    def _remove_label(self, key):
        label = self._labels.pop(key, None)
        if label is not None and label.get_parent() is not None:
            label.unparent()

    def _clear_markers(self):
        for key in list(self._labels):
            self._remove_label(key)
        self.markers = list()

    def _publish_markers(self):
        if self._shutdown:
            return
        # 关闭时不仅不发布新角标，还要摘掉上一轮留下的 label。
        if not self.ai_enabled():
            self._clear_markers()
            return
        valid_keys = set(self._visible_marker_data)
        for key in list(self._labels):
            if key not in valid_keys:
                self._remove_label(key)
        layout = self.preview.layout
        if layout is None or not self._visible_marker_data:
            self._clear_markers()
            return

        prepared = []
        for key, marker in self._visible_marker_data.items():
            label = self._label_for(key, marker['number'])
            natural_width = label.measure(
                Gtk.Orientation.HORIZONTAL, -1)[1]
            natural_height = label.measure(
                Gtk.Orientation.VERTICAL, -1)[3]
            prepared.append(dict(
                marker,
                badge_size=(max(BADGE_MIN_WIDTH, natural_width,
                                natural_height + UIZoomManager.scale_px(4)),
                            max(BADGE_HEIGHT, natural_height)),
                key=key))
        laid_out = annotation_geometry.layout_badges(
            prepared, self.preview.page_sizes,
            self.preview.rotation, layout.scale_factor)
        margin = layout.get_horizontal_margin(
            self.preview.view.get_viewport_width())
        markers = []
        positioned_keys = set()
        for marker in laid_out:
            page_top = layout.get_page_top(marker['page'])
            if page_top is None:
                continue
            left, top, width, height = marker['badge_rect']
            canvas_rect = (margin + left, page_top + top, width, height)
            label = self._labels[marker['key']]
            self.preview.view.content.move_overlay_widget(
                label, canvas_rect[0], canvas_rect[1])
            markers.append(dict(marker, canvas_rect=canvas_rect))
            positioned_keys.add(marker['key'])
        for key in list(self._labels):
            if key not in positioned_keys:
                self._remove_label(key)
        self.markers = markers
        controller = getattr(self.preview, 'controller', None)
        if controller is not None:
            controller.update_cursor()

    def hit_test(self, x_canvas, y_canvas):
        if not self._active or self.preview.showing_diff_pdf:
            return None
        if not self.ai_enabled():
            return None
        return annotation_geometry.hit_test_badges(
            self.markers, x_canvas, y_canvas)

    def get_tooltip(self, marker):
        if marker is None:
            return ''
        document = marker.get('document')
        model = getattr(document, 'ai_annotations', None)
        annotation = (model.get_by_id(marker.get('annotation_id'))
                      if model is not None else None)
        return model.get_tooltip_text(annotation) if annotation is not None else ''
