#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

from setzer.helpers.observable import Observable


class Bookmarks(Observable):
    """Manages bookmarks for a single document.

    Bookmarks are stored as a sorted list of line numbers. When the document
    content changes, bookmark positions are updated via direct buffer
    signals (insert-text and delete-range) to maintain relative positions.

    Persistence attaches each bookmark's line text as a content anchor
    (same idea as code folding regions), so bookmarks re-anchor by content
    after external changes instead of silently drifting by line number.
    """

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.source_buffer = document.source_buffer

        # Sorted list of line numbers that have bookmarks (0-based).
        self._bookmarks = list()
        # 懒加载文档在内容就绪前收到的持久化数据，原样暂存，等
        # _load_file_content 载入内容后按锚点重锚应用。
        self._pending_restore = None

        self.source_buffer.connect('insert-text', self.on_text_insert)
        self.source_buffer.connect('delete-range', self.on_text_delete)

    def shutdown(self):
        """Disconnect signals to prevent memory leaks."""
        try:
            self.source_buffer.disconnect_by_func(self.on_text_insert)
        except (TypeError, AttributeError):
            pass
        try:
            self.source_buffer.disconnect_by_func(self.on_text_delete)
        except (TypeError, AttributeError):
            pass

    def _is_loading_from_disk(self):
        '''程序化整篇读盘（set_text）期间为 True：此时 delete-range/insert-text
        信号是"清空旧内容+写入新内容"，增量平移会把所有书签塌缩到 0 行再
        平移到越界。跳过信号，改由重载前后 snapshot_anchors/restore_from_anchors
        按内容锚点重定位（与 code_folding 的整篇载入语义一致）。'''
        return getattr(self.document, '_loading_from_disk', False)

    def on_text_insert(self, buffer, iter, text, length):
        """Track text insertion to update bookmark line numbers."""
        if not self._bookmarks or self._is_loading_from_disk():
            return
        insert_line = iter.get_line()
        new_lines = text.count('\n')
        if new_lines > 0:
            self._bookmarks = sorted(
                b + new_lines if b >= insert_line else b
                for b in self._bookmarks
            )
            self.add_change_code('bookmarks_changed')

    def on_text_delete(self, buffer, start, end):
        """Track text deletion to update bookmark line numbers."""
        if not self._bookmarks or self._is_loading_from_disk():
            return
        delete_start_line = start.get_line()
        delete_end_line = end.get_line()
        lines_deleted = delete_end_line - delete_start_line

        new_bookmarks = []
        for bookmark_line in self._bookmarks:
            if bookmark_line < delete_start_line:
                new_bookmarks.append(bookmark_line)
            elif bookmark_line > delete_end_line:
                new_bookmarks.append(bookmark_line - lines_deleted)
            else:
                new_bookmarks.append(delete_start_line)

        self._bookmarks = sorted(set(
            b for b in new_bookmarks
            if 0 <= b < self.source_buffer.get_line_count()
        ))
        self.add_change_code('bookmarks_changed')

    # -- Public API --

    def has_bookmark(self, line):
        """Check if a bookmark exists on the given line (0-based)."""
        return line in self._bookmarks

    def toggle_bookmark(self, line):
        """Toggle a bookmark on the given line (0-based)."""
        if self.has_bookmark(line):
            self._bookmarks.remove(line)
        else:
            self._bookmarks.append(line)
            self._bookmarks = sorted(self._bookmarks)
        self.add_change_code('bookmarks_changed')

    def add_bookmark(self, line):
        """Add a bookmark to the given line (0-based)."""
        if not self.has_bookmark(line):
            self._bookmarks.append(line)
            self._bookmarks = sorted(self._bookmarks)
            self.add_change_code('bookmarks_changed')

    def remove_bookmark(self, line):
        """Remove a bookmark from the given line (0-based)."""
        if self.has_bookmark(line):
            self._bookmarks.remove(line)
            self.add_change_code('bookmarks_changed')

    def clear_bookmarks(self):
        """Remove all bookmarks."""
        self._bookmarks.clear()
        self.add_change_code('bookmarks_changed')

    def get_bookmarks(self):
        """Return the sorted list of bookmarked line numbers."""
        return list(self._bookmarks)

    def get_bookmark_count(self):
        """Return the number of bookmarks."""
        return len(self._bookmarks)

    def get_next_bookmark_line(self, current_line):
        """Return the line number of the next bookmark after current_line.

        Wraps around to the first bookmark if none exists after current_line.
        Returns None if there are no bookmarks.
        """
        if not self._bookmarks:
            return None
        for line in self._bookmarks:
            if line > current_line:
                return line
        return self._bookmarks[0]

    def get_previous_bookmark_line(self, current_line):
        """Return the line number of the previous bookmark before current_line.

        Wraps around to the last bookmark if none exists before current_line.
        Returns None if there are no bookmarks.
        """
        if not self._bookmarks:
            return None
        for line in reversed(self._bookmarks):
            if line < current_line:
                return line
        return self._bookmarks[-1]

    # -- Content anchors --

    def _line_text(self, line):
        '''返回第 line 行（0-based）的文本内容（不含换行符）；越界返回 None。'''
        line_count = self.source_buffer.get_line_count()
        if line < 0 or line >= line_count:
            return None
        start = self.source_buffer.get_iter_at_line(line)[1]
        stop = start.copy()
        if not stop.ends_line():
            stop.forward_to_line_end()
        return self.source_buffer.get_text(start, stop, False)

    def _resolve_anchors(self, anchors):
        """按内容锚点把 [(line, text)] 重定位到当前缓冲区，返回行号列表。

        行号处文本一致 → 直接用；否则全缓冲区找距原行号最近的同文本行
        （文档他处增删行后书签跟随内容）；无匹配视为该行已被删除，丢弃。
        """
        line_count = self.source_buffer.get_line_count()
        text_index = None
        resolved = set()
        for line, text in anchors:
            if 0 <= line < line_count and self._line_text(line) == text:
                resolved.add(line)
                continue
            if text is None:
                continue
            if text_index is None:
                text_index = {}
                for i in range(line_count):
                    text_index.setdefault(self._line_text(i), []).append(i)
            candidates = text_index.get(text)
            if candidates:
                resolved.add(min(candidates, key=lambda i: abs(i - line)))
        return sorted(resolved)

    def snapshot_anchors(self):
        '''当前书签的 (行号, 行文本) 快照，供程序化重载后重锚。'''
        return [(line, self._line_text(line)) for line in self._bookmarks]

    def restore_from_anchors(self, anchors):
        '''按 snapshot_anchors 的快照重锚书签（重载后内容已就位时调用）。'''
        self._bookmarks = self._resolve_anchors(anchors)
        self.add_change_code('bookmarks_changed')

    # -- Persistence --

    def load_bookmarks_from_data(self, bookmark_data):
        """Load bookmarks from persisted state.

        接受新格式 [{'line': int, 'text': str}, ...]（按内容锚点重锚）与
        旧格式 [int, ...]（仅行号，越界过滤，兼容老状态文件）。
        懒加载文档内容未就绪时先暂存，等 _load_file_content 载入后应用。
        """
        if getattr(self.document, '_content_pending', False):
            self._pending_restore = list(bookmark_data)
            return
        self._apply_data(bookmark_data)

    def _apply_data(self, bookmark_data):
        '''按内容锚点把持久化数据落到当前缓冲区（内容必须已就绪）。'''
        legacy_lines = []
        anchors = []
        for entry in bookmark_data:
            if isinstance(entry, dict):
                line = entry.get('line')
                if isinstance(line, int):
                    anchors.append((line, entry.get('text')))
            elif isinstance(entry, int):
                legacy_lines.append(entry)
        line_count = self.source_buffer.get_line_count()
        restored = set(b for b in legacy_lines if 0 <= b < line_count)
        restored.update(self._resolve_anchors(anchors))
        self._bookmarks = sorted(restored)
        self.add_change_code('bookmarks_changed')

    def has_pending_restore(self):
        """Whether persisted bookmark data awaits content load."""
        return self._pending_restore is not None

    def apply_pending_restore(self):
        '''内容就绪后应用暂存的持久化数据（幂等，无暂存时 no-op）。

        走 _apply_data 而非 load_bookmarks_from_data：调用方已保证内容
        就位，不受 _content_pending 标志影响。
        '''
        if self._pending_restore is None:
            return
        pending = self._pending_restore
        self._pending_restore = None
        self._apply_data(pending)

    def get_data_for_persistence(self):
        """Return bookmark data for persistence.

        每项附带该行文本作为内容锚点，恢复时不依赖绝对行号。
        懒加载文档的书签尚未应用（_pending_restore）时原样写回暂存数据，
        避免内容未加载就把空状态覆盖进状态文件。
        """
        if self._pending_restore is not None:
            return list(self._pending_restore)
        return [
            {'line': line, 'text': self._line_text(line)}
            for line in self._bookmarks
        ]
