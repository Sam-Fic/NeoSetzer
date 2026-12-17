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

'''Tinymist 的编辑器侧 UI：悬停文档与 Ctrl+点击跳转定义。

补全暂时不在这里：GtkSourceView 的 CompletionProvider 是异步接口，
PyGObject 下接入成本较高，先保证诊断/悬停/定义三个高频能力可用。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gtk, Gdk, GLib

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.document import ime_preedit
from setzer.typst.lsp import protocol


DWELL_MS = 450


class TypstLspUi(object):

    def __init__(self, document):
        self.document = document
        self.source_view = document.view.source_view
        self._hover_timer = None
        self._hover_popover = None
        self._completion_popover = None
        self._completion_listbox = None
        self._completion_items = list()
        self._closed = False

        self._motion = Gtk.EventControllerMotion()
        self._motion.connect('motion', self._on_motion)
        self._motion.connect('leave', self._on_leave)
        self.source_view.add_controller(self._motion)

        self._click = Gtk.GestureClick()
        self._click.set_button(Gdk.BUTTON_PRIMARY)
        self._click.connect('pressed', self._on_click)
        self.source_view.add_controller(self._click)

        self._key = Gtk.EventControllerKey()
        self._key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._key.connect('key-pressed', self._on_key_pressed)
        self.source_view.add_controller(self._key)

    def shutdown(self):
        self._closed = True
        self._cancel_hover()
        self._hide_popover()
        if self._completion_popover is not None:
            self._completion_popover.popdown()

    def _client(self):
        return getattr(self.document, 'typst_lsp', None)

    def _iter_at(self, x, y):
        success, iterator = self.source_view.get_iter_at_location(int(x), int(y))
        return iterator if success else None

    def _on_motion(self, controller, x, y):
        client = self._client()
        if client is None or not getattr(client, 'available', False):
            return
        iterator = self._iter_at(x, y)
        if iterator is None:
            self._cancel_hover()
            return
        self._cancel_hover()
        offset = iterator.get_offset()
        self._hover_timer = GLib.timeout_add(
            DWELL_MS, self._request_hover, offset)

    def _cancel_hover(self):
        if self._hover_timer is not None:
            GLib.source_remove(self._hover_timer)
            self._hover_timer = None

    def _on_leave(self, controller):
        self._cancel_hover()
        self._hide_popover()

    def _request_hover(self, offset):
        self._hover_timer = None
        client = self._client()
        if client is None or self._closed:
            return False
        client.request_hover(offset, self._on_hover_result)
        return False

    def _on_hover_result(self, result, error):
        if self._closed or error is not None or not result:
            return
        text = self._hover_text(result.get('contents'))
        if not text:
            return
        self._show_popover(text)

    @staticmethod
    def _hover_text(contents):
        if contents is None:
            return ''
        if isinstance(contents, str):
            return contents
        if isinstance(contents, dict):
            return contents.get('value') or ''
        if isinstance(contents, list):
            parts = []
            for item in contents:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    parts.append(item.get('value') or '')
            return '\n\n'.join(part for part in parts if part)
        return ''

    def _anchor_rect_for_insert(self):
        '''插入点字符的锚定矩形，已换算到 source_view 控件坐标。

        TextBuffer 的 get_iter_location() 返回缓冲坐标；popover 挂在
        source_view 上，set_pointing_to() 需要父控件坐标。不换算时文档
        一旦滚动，悬停/补全弹窗就会按未滚动的坐标错位。
        '''
        buffer = self.document.source_buffer
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        location = self.source_view.get_iter_location(insert)
        if hasattr(self.source_view, 'buffer_to_widget_coords'):
            x, y = self.source_view.buffer_to_widget_coords(
                location.x, location.y)
        else:
            x, y = self.source_view.buffer_to_window_coords(
                Gtk.TextWindowType.WIDGET, location.x, location.y)
        rect = Gdk.Rectangle()
        rect.x = x
        rect.y = y
        rect.width = max(location.width, 1)
        rect.height = max(location.height, 1)
        return rect

    def _show_popover(self, text):
        if self._hover_popover is None:
            popover = Gtk.Popover()
            popover.set_has_arrow(True)
            popover.set_autohide(True)
            label = Gtk.Label(label=text)
            label.set_wrap(True)
            label.set_max_width_chars(60)
            label.set_xalign(0.0)
            # 外围留白使用 Adw.Popover contents 的内边距，不重复叠加 margin。
            popover.set_child(label)
            self._hover_popover = popover
        else:
            # 复用同一个 Label：重建会丢掉 wrap / 最大宽度 / 对齐设置。
            self._hover_popover.get_child().set_text(text)
        popover = self._hover_popover
        if popover.get_parent() is None:
            popover.set_parent(self.source_view)
        popover.set_pointing_to(self._anchor_rect_for_insert())
        popover.popup()

    def _hide_popover(self):
        if self._hover_popover is not None:
            self._hover_popover.popdown()

    # ---- 定义跳转 --------------------------------------------------------

    def _on_click(self, gesture, n_press, x, y):
        state = gesture.get_current_event_state()
        if not (state & Gdk.ModifierType.CONTROL_MASK):
            return
        client = self._client()
        if client is None or not getattr(client, 'available', False):
            return
        iterator = self._iter_at(x, y)
        if iterator is None:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        client.request_definition(iterator.get_offset(), self._on_definition_result)

    def _on_definition_result(self, result, error):
        if error is not None or not result:
            return
        target = result[0] if isinstance(result, list) else result
        if not isinstance(target, dict):
            return
        uri = target.get('uri') or target.get('targetUri')
        if not uri:
            return
        range_value = target.get('range') or target.get('targetSelectionRange') or {}
        start = range_value.get('start') or {}
        line = int(start.get('line', 0))
        character = int(start.get('character', 0))
        filename = protocol.uri_to_path(uri)
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return
        document = workspace.get_document_by_filename(filename)
        if document is None:
            document = workspace.open_document_by_filename(filename)
        if document is None:
            return
        workspace.set_active_document(document)
        offset = protocol.position_to_offset(document.get_all_text(), {
            'line': line, 'character': character})
        iterator = document.source_buffer.get_iter_at_offset(offset)
        # 同 client.reveal_position：目标行可能落在折叠区内，先展开再落光标。
        document.unfold_for_reveal(iterator.get_line())
        document.source_buffer.place_cursor(iterator)
        document.view.source_view.scroll_to_iter(iterator, 0.0, False, 0.0, 0.3)

    # ---- 补全 ------------------------------------------------------------
    #
    # 不使用 GtkSource.CompletionProvider：GtkSourceView 5.18 的补全接口在
    # PyGObject 下需要自定义 CompletionProposal 并实现异步 GTask，成本远高于
    # 收益。这里用一个独立的 popover 列表，Ctrl+Space 触发，回车/点击插入，
    # Esc 关闭；与 LaTeX 的自研补全弹窗互不影响。

    def _on_key_pressed(self, controller, keyval, keycode, state):
        # 组字期间 Ctrl+Space 多半是输入法的开关/候选键，不抢（与
        # AutocompleteController 的手动触发闸门一致）。
        if ime_preedit.is_composing(self.document):
            return False
        if (state & Gdk.ModifierType.CONTROL_MASK
                and keyval == Gdk.KEY_space):
            self._request_completion()
            return True
        return False

    def _request_completion(self):
        client = self._client()
        if client is None or not getattr(client, 'available', False):
            return
        buffer = self.document.source_buffer
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        client.request_completion(insert.get_offset(), self._on_completion_result)

    def _on_completion_result(self, result, error):
        if self._closed or error is not None or not result:
            return
        items = result.get('items') if isinstance(result, dict) else result
        if not isinstance(items, list) or not items:
            return
        self._completion_items = items[:200]
        self._show_completion_popover()

    def _show_completion_popover(self):
        if self._completion_popover is None:
            popover = Gtk.Popover()
            popover.set_has_arrow(True)
            popover.set_autohide(True)
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scrolled.set_min_content_width(UIZoomManager.scale_px(280))
            scrolled.set_max_content_height(UIZoomManager.scale_px(260))
            listbox = Gtk.ListBox()
            listbox.set_activate_on_single_click(True)
            listbox.connect('row-activated', self._on_completion_activated)
            scrolled.set_child(listbox)
            popover.set_child(scrolled)
            self._completion_popover = popover
            self._completion_listbox = listbox

        listbox = self._completion_listbox
        child = listbox.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            listbox.remove(child)
            child = next_child
        for item in self._completion_items:
            label = item.get('label') or item.get('insertText') or ''
            detail = item.get('detail') or ''
            row = Gtk.ListBoxRow()
            # xs=4：补全项标题与详情的同组紧凑间距。
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
            box.set_margin_top(UIZoomManager.scale_px(4))
            box.set_margin_bottom(UIZoomManager.scale_px(4))
            # sm=6：补全项内容的水平内边距。
            box.set_margin_start(UIZoomManager.scale_px(6))
            box.set_margin_end(UIZoomManager.scale_px(6))
            title = Gtk.Label(label=label)
            title.set_xalign(0.0)
            box.append(title)
            if detail:
                subtitle = Gtk.Label(label=detail)
                subtitle.set_xalign(0.0)
                subtitle.add_css_class('dimmed')
                box.append(subtitle)
            row.set_child(box)
            listbox.append(row)

        popover = self._completion_popover
        if popover.get_parent() is None:
            popover.set_parent(self.source_view)
        popover.set_pointing_to(self._anchor_rect_for_insert())
        popover.popup()

    def _on_completion_activated(self, listbox, row):
        index = row.get_index()
        if index < 0 or index >= len(self._completion_items):
            return
        item = self._completion_items[index]
        text_edit = item.get('textEdit') or {}
        new_text = text_edit.get('newText')
        if new_text is None:
            new_text = item.get('insertText') or item.get('label') or ''
        if not new_text:
            return
        buffer = self.document.source_buffer
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        start = insert.copy()
        # LSP 给了替换范围就用它；否则替换光标前的标识符片段。
        range_value = text_edit.get('range')
        if range_value:
            start_offset, end_offset = protocol.range_to_offsets(
                self.document.get_all_text(), range_value)
            replace_start = buffer.get_iter_at_offset(min(start_offset, end_offset))
            replace_end = buffer.get_iter_at_offset(max(start_offset, end_offset))
            with self.document.user_action_group():
                buffer.delete(replace_start, replace_end)
                buffer.insert(replace_start, new_text)
        else:
            while not start.starts_line():
                previous = start.copy()
                previous.backward_char()
                if previous.get_char().isalnum() or previous.get_char() in '_-':
                    start = previous
                else:
                    break
            with self.document.user_action_group():
                buffer.delete(start, insert)
                buffer.insert(start, new_text)
        if self._completion_popover is not None:
            self._completion_popover.popdown()

