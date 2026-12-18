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

from gi.repository import GLib

import setzer.workspace.sidebar.document_structure_page.bookmarks_viewgtk as bookmarks_section_view


class BookmarksSection(object):
    '''侧栏书签列表：显示当前活动文档的全部书签，点击跳转。

    数据源是活动文档的 Bookmarks 模型（不是 root 文档），因此跟随标签页
    切换；书签增删、行号平移（上方增删行）与所在行文字编辑都会刷新列表。
    '''

    def __init__(self, workspace):
        self.workspace = workspace
        self.document = None
        self.bookmarks = list()

        self._bound_document = None
        self._bound_bookmarks = None
        self._bound_buffer = None
        self._buffer_handler_id = None
        self._update_idle_id = None

        self.view = bookmarks_section_view.BookmarksSectionView(self)

        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self._bind_document(self.workspace.get_active_document())

    def on_new_active_document(self, workspace, document=None):
        self._bind_document(workspace.get_active_document())

    def on_document_removed(self, workspace, document=None):
        # 最后一个文档关闭时 set_active_document(None) 不会再发
        # new_active_document，这里兜底解绑并显示空态。
        if workspace.get_active_document() is None:
            self._bind_document(None)

    def _bind_document(self, document):
        if self._bound_document is not None:
            self._bound_document.disconnect('filename_change', self.on_filename_changed)
        if self._bound_bookmarks is not None:
            self._bound_bookmarks.disconnect('bookmarks_changed', self.on_bookmarks_changed)
        if self._buffer_handler_id is not None:
            # source_buffer 是真 GObject，不是 Observable：PyGObject 的
            # disconnect() 只接受 connect() 返回的 handler id，传
            # (signal_name, callback) 会 TypeError 并中断后面的解绑与重绑。
            self._bound_buffer.disconnect(self._buffer_handler_id)
        self._bound_document = None
        self._bound_bookmarks = None
        self._bound_buffer = None
        self._buffer_handler_id = None
        self.document = document

        if document is not None:
            self._bound_document = document
            self._bound_document.connect('filename_change', self.on_filename_changed)
            self._bound_bookmarks = document.bookmarks
            self._bound_bookmarks.connect('bookmarks_changed', self.on_bookmarks_changed)
            self._bound_buffer = document.source_buffer
            self._buffer_handler_id = self._bound_buffer.connect('changed', self.on_buffer_changed)

        # 切换文档立即刷新，不等 idle：避免旧文档的书签在上一帧残留。
        self._cancel_update_idle()
        self.update_items()

    def on_bookmarks_changed(self, bookmarks):
        self._schedule_update()

    def on_filename_changed(self, document, filename=None):
        # 分组标题用文档显示名，另存为后跟着刷新。
        self._schedule_update()

    def on_buffer_changed(self, buffer):
        # 行内改字不改行号，但书签条目的预览文字要跟着变；合并到一次 idle。
        self._schedule_update()

    def _schedule_update(self):
        if self._update_idle_id is None:
            self._update_idle_id = GLib.idle_add(self._update_idle)

    def _cancel_update_idle(self):
        if self._update_idle_id is not None:
            try:
                GLib.source_remove(self._update_idle_id)
            except (ValueError, RuntimeError):
                pass
            self._update_idle_id = None

    def _update_idle(self):
        self._update_idle_id = None
        self.update_items()
        return False

    def update_items(self, *params):
        document = self.document
        entries = list()
        if document is not None:
            # snapshot_anchors 已按行号升序返回 (line, text)，text 越界为 None。
            for line, text in document.bookmarks.snapshot_anchors():
                entries.append((line, text or '', document))
        self.bookmarks = entries
        self.view.populate()

    def on_row_activated(self, row):
        self.jump_to_bookmark(getattr(row, 'item_data', None))

    def jump_to_bookmark(self, bookmark):
        if bookmark is None:
            return
        line, _text, document = bookmark
        if document is not self.workspace.get_active_document():
            self.workspace.set_active_document(document)
        document.reveal_line(line, mode='context', grab_focus=True)

    def remove_bookmark(self, bookmark):
        if bookmark is None:
            return
        line, _text, document = bookmark
        document.bookmarks.remove_bookmark(line)