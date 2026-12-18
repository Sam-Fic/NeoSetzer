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

'''单个 Typst 文档与 Tinymist 会话之间的桥。

负责 didOpen/didChange/didSave/didClose、把 publishDiagnostics 翻译成
BuildDiagnostics 的行号映射，并暴露补全/悬停/定义请求。所有回调都在
GLib 主线程执行（LspTransport 负责 idle_add）；本类不直接操作 widget。
'''

import os

from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.typst.lsp import protocol, service


_DEBOUNCE_MS = 250


class TypstLanguageClient(object):

    def __init__(self, document):
        self.document = document
        self.session = None
        self.enabled = bool(document.settings.get_value('preferences', 'enable_typst_lsp'))
        self.version = 0
        self._text = ''
        self._uri = None
        self._change_timer = None
        self._opened = False
        self._closed = False

        self.document.connect('filename_change', self.on_filename_change)
        # source_buffer 是真 GObject：解绑只能用 connect() 返回的 handler id，
        # Observable 式的 (signal_name, callback) 会抛 TypeError 被下面的
        # except 吞掉，导致客户端关闭后仍持续收到 buffer 回调。
        self._buffer_handler_id = self.document.source_buffer.connect(
            'changed', self.on_buffer_changed)
        self._settings_callback = self.on_settings_changed
        self.document.settings.connect('settings_changed', self._settings_callback)
        if self.enabled:
            self._attach()

    # ---- 会话 ------------------------------------------------------------

    def _root_dir(self):
        workspace = ServiceLocator.get_workspace()
        root = None
        if workspace is not None:
            root_getter = getattr(workspace, 'get_typst_root_for_document', None)
            if root_getter is not None:
                root = root_getter(self.document)
            else:
                root = getattr(workspace, 'typst_root_document', None)
        if root is not None and root.get_filename() is not None:
            return os.path.dirname(root.get_filename())
        if self.document.get_filename() is not None:
            return os.path.dirname(self.document.get_filename())
        return None

    def _attach(self):
        if self._closed or not self.enabled:
            return
        filename = self.document.get_filename()
        if filename is None:
            return
        root = self._root_dir()
        if root is None:
            return
        self._text = self.document.get_all_text()
        self._uri = protocol.path_to_uri(filename)
        self.session = service.manager.acquire(root)
        self.session.add_listener(self)
        # 不在这里发 didOpen：工具链在文件读盘之前挂接，此时 _text 还是空串。
        # 用空文档 didOpen 会让 Tinymist 建出一个空 VFS 文档，后续 didChange
        # 在它的增量实现里不一定被应用；等第一次拿到真实内容再 didOpen。
        if self._text:
            self._send_did_open()

    def _send_did_open(self):
        if self.session is None or self._opened:
            return
        self.version += 1
        self._opened = True
        self.session.notify('textDocument/didOpen', {
            'textDocument': {
                'uri': self._uri,
                'languageId': 'typst',
                'version': self.version,
                'text': self._text,
            },
        })

    def _detach(self):
        if self.session is None:
            return
        if self._uri is not None and self._opened:
            self.session.notify('textDocument/didClose',
                                {'textDocument': {'uri': self._uri}})
        self._opened = False
        self.session.remove_listener(self)
        service.manager.release(self.session)
        self.session = None
        self._uri = None
        diagnostics = getattr(self.document, 'build_diagnostics', None)
        if diagnostics is not None:
            diagnostics.set_lsp_diagnostics({}, {})

    def on_filename_change(self, document, filename=None):
        self._detach()
        self._attach()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section != 'preferences':
            return
        if item == 'enable_typst_lsp':
            self.set_enabled(bool(value))
        elif item is None:
            # “Reset all preferences”发送 (preferences, None, None)。
            self.set_enabled(bool(settings.get_value('preferences', 'enable_typst_lsp')))
        # tinymist_executable 在共享会话下次启动时读取；不在运行中逐个
        # 客户端重启，避免影响同一 root 下的其它文档和预览任务。

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self.enabled:
            return
        self.enabled = enabled
        if enabled:
            self._attach()
        else:
            self._detach()

    def on_buffer_changed(self, buffer):
        if self._closed or self.session is None:
            return
        # 文件首次读盘也会触发 changed；与 auto_build 不同，这里必须把内容
        # 同步给语言服务器（工具链在 populate_from_disk 之前挂接，didOpen
        # 拿到的是空文本）。防抖会把连续变更合并成一次 didChange。
        if self._change_timer is not None:
            GLib.source_remove(self._change_timer)
        self._change_timer = GLib.timeout_add(_DEBOUNCE_MS, self._flush_change)

    def _flush_change(self):
        self._change_timer = None
        if self._closed or self.session is None:
            return False
        text = self.document.get_all_text()
        if not self._opened:
            self._text = text
            self._send_did_open()
            return False
        self.version += 1
        old_end = protocol.offset_to_position(self._text, len(self._text))
        old_length = protocol.utf16_length(self._text)
        self._text = text
        if self.session.change_kind == 'full':
            change = {'text': text}
        else:
            # Tinymist 的增量同步仍要求 rangeLength（LSP 3.17 起可选）；缺省
            # 时变更会被静默忽略，表现为诊断永远停在 didOpen 的空文档状态。
            change = {
                'range': {
                    'start': {'line': 0, 'character': 0},
                    'end': old_end,
                },
                'rangeLength': old_length,
                'text': text,
            }
        self.session.notify('textDocument/didChange', {
            'textDocument': {'uri': self._uri, 'version': self.version},
            'contentChanges': [change],
        })
        return False

    def shutdown(self):
        self._closed = True
        if self._change_timer is not None:
            GLib.source_remove(self._change_timer)
            self._change_timer = None
        try:
            self.document.disconnect('filename_change', self.on_filename_change)
        except (TypeError, KeyError, AttributeError):
            pass
        if self._buffer_handler_id is not None:
            self.document.source_buffer.disconnect(self._buffer_handler_id)
            self._buffer_handler_id = None
        try:
            self.document.settings.disconnect('settings_changed', self._settings_callback)
        except (TypeError, KeyError, AttributeError):
            pass
        self._detach()

    # ---- 诊断 ------------------------------------------------------------

    def on_diagnostics(self, params):
        if self._uri is None or params.get('uri') != self._uri:
            return
        error_map = dict()
        warning_map = dict()
        for diagnostic in params.get('diagnostics') or []:
            range_value = diagnostic.get('range') or {}
            line = int((range_value.get('start') or {}).get('line', 0)) + 1
            message = diagnostic.get('message') or ''
            severity = diagnostic.get('severity', 1)
            if severity == 1:
                error_map.setdefault(line, list()).append(message)
            elif severity == 2:
                warning_map.setdefault(line, list()).append(message)
        self.document.build_diagnostics.set_lsp_diagnostics(error_map, warning_map)

    def on_show_document(self, params):
        '''服务端要求打开文件并定位（反向同步的 showDocument 路径）。'''
        uri = params.get('uri')
        if not uri:
            return
        filename = protocol.uri_to_path(uri)
        selection = params.get('selection') or {}
        start = selection.get('start') or {}
        line = int(start.get('line', 0))
        character = int(start.get('character', 0))
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return
        document = workspace.get_document_by_filename(filename)
        if document is None:
            document = workspace.open_document_by_filename(filename)
        if document is None:
            return
        workspace.set_active_document(document)
        buffer = document.source_buffer
        line = max(0, min(line, buffer.get_line_count() - 1))
        offset = protocol.position_to_offset(document.get_all_text(), {
            'line': line, 'character': character})
        # Gtk.TextBuffer.get_iter_at_offset 返回单个 TextIter（不是
        # (success, iter) 元组），解包会直接抛 TypeError。
        iterator = buffer.get_iter_at_offset(offset)
        # 目标行可能落在折叠区内（Typst 也有 blocks 折叠区域），先展开；
        # 保留原有的 0.3 对齐，不套 reveal_line 以免改滚动语义。
        document.unfold_for_reveal(iterator.get_line())
        buffer.place_cursor(iterator)
        document.view.source_view.scroll_to_iter(iterator, 0.0, False, 0.0, 0.3)

    # ---- 请求 ------------------------------------------------------------

    def _position_params(self, offset):
        return {
            'textDocument': {'uri': self._uri},
            'position': protocol.offset_to_position(self.document.get_all_text(), offset),
        }

    def request_completion(self, offset, callback):
        if self.session is None:
            callback(None, None)
            return
        self.session.request('textDocument/completion',
                             self._position_params(offset), callback)

    def request_hover(self, offset, callback):
        if self.session is None:
            callback(None, None)
            return
        self.session.request('textDocument/hover',
                             self._position_params(offset), callback)

    def request_definition(self, offset, callback):
        if self.session is None:
            callback(None, None)
            return
        self.session.request('textDocument/definition',
                             self._position_params(offset), callback)

    @property
    def available(self):
        return self.session is not None and self.session.available
