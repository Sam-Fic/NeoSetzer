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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Searchable snippet picker, independent of the completion popup.'''

import builtins

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.dialogs.helpers.dialog_viewgtk import (
    DialogView, close_dialog_on_stop_search)
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.snippets.snippet_search import search_snippets
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore
from setzer.widgets.search_highlight import escape_markup


def _(message: str) -> str:
    '''Look up a runtime gettext translation with a test-safe fallback.'''
    return getattr(builtins, '_', lambda value: value)(message)


class InsertSnippetDialog(DialogView):
    '''Pick one snippet from the user library and insert it at the cursor.'''

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        self.document = None
        self.snippets = []
        self.rows = []
        self._load_error = None
        self._previous_focus = None

        self.set_title(_('Insert Snippet'))
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(480))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))
        self.topbox.append(content)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_('Search snippets by name or trigger'))
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('search-changed', self.on_search_changed)
        self.search_entry.connect('activate', self.on_search_activated)
        close_dialog_on_stop_search(self.search_entry)
        content.append(self.search_entry)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class('boxed-list')
        self.listbox.connect('row-activated', self.on_row_activated)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(self.listbox)

        self.empty_page = Adw.StatusPage()
        self.empty_page.set_icon_name('system-search-symbolic')
        self.empty_page.set_vexpand(True)
        self.manage_button = Gtk.Button(label=_('Manage Snippets'))
        self.manage_button.set_halign(Gtk.Align.CENTER)
        self.manage_button.connect('clicked', self.on_manage_clicked)
        self.empty_page.set_child(self.manage_button)

        self.stack = Gtk.Stack()
        self.stack.set_vhomogeneous(False)
        self.stack.set_vexpand(True)
        self.stack.add_named(scrolled, 'list')
        self.stack.add_named(self.empty_page, 'empty')
        content.append(self.stack)

        self.hint_label = Gtk.Label(
            label=_('Use ↑ and ↓ to select, Enter to insert'))
        self.hint_label.add_css_class('dimmed')
        self.hint_label.set_halign(Gtk.Align.START)
        content.append(self.hint_label)

        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect('key-pressed', self.on_key_pressed)
        self.add_controller(key_controller)
        self.connect('closed', self.on_closed)

    def open(self, document):
        '''Load the current snippet library and present the picker.'''
        self.document = document
        self._previous_focus = self.main_window.get_focus()
        self._load_error = None
        try:
            self.snippets = UserSnippetStore(
                ServiceLocator.get_config_folder()).list_snippets()
        except SnippetStoreError as error:
            self.snippets = []
            self._load_error = str(error)
        self.search_entry.set_text('')
        self.refresh_results()
        Adw.Dialog.present(self, self.main_window)
        self.search_entry.grab_focus()

    def on_closed(self, dialog):
        self.document = None
        if self._previous_focus is not None:
            self._previous_focus.grab_focus()
        self._previous_focus = None

    def on_search_changed(self, entry):
        self.refresh_results()

    def on_search_activated(self, entry):
        self.activate_selected()

    def on_row_activated(self, listbox, row):
        snippet = getattr(row, 'snippet', None)
        if snippet is not None:
            self.insert_snippet(snippet)

    def on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Down:
            self.select_relative(1)
            return True
        if keyval == Gdk.KEY_Up:
            self.select_relative(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return self.activate_selected()
        return False

    def clear_rows(self):
        child = self.listbox.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.listbox.remove(child)
            child = next_child
        self.rows = []

    def refresh_results(self):
        query = self.search_entry.get_text()
        matches = search_snippets(self.snippets, query)
        self.clear_rows()
        if not matches:
            self._set_empty_state(query)
            self.stack.set_visible_child_name('empty')
            return
        for snippet in matches:
            row = self._create_row(snippet)
            self.listbox.append(row)
            self.rows.append(row)
        self.stack.set_visible_child_name('list')
        self.listbox.select_row(self.rows[0])

    def _set_empty_state(self, query):
        # 只有「库里一条都没有」才给管理入口；搜索无结果和读取错误都应
        # 留在原地，否则用户点一下就被带去偏好设置，问题却没解释。
        self.manage_button.set_visible(False)
        if self._load_error is not None:
            self.empty_page.set_title(_('The Snippet Library Could Not Be Read'))
            # 错误串里带用户目录路径，同样按 markup 解析，必须转义。
            self.empty_page.set_description(escape_markup(self._load_error))
        elif query.strip() and self.snippets:
            self.empty_page.set_title(_('No Matching Snippets'))
            self.empty_page.set_description(_('Try a different search'))
        else:
            self.empty_page.set_title(_('No Snippets Yet'))
            self.empty_page.set_description(
                _('Add snippets in Preferences ▸ Editor'))
            self.manage_button.set_visible(True)

    def on_manage_clicked(self, button):
        self.close()
        # 设置弹窗由主窗口的 win.show-preferences-dialog 动作打开；
        # 与汉堡菜单、命令面板走同一条入口。
        self.main_window.activate_action('show-preferences-dialog', None)

    def _create_row(self, snippet):
        row = Adw.ActionRow()
        row.snippet = snippet
        # Adw.PreferencesRow 的 title/subtitle 默认按 Pango markup 解析
        # （use_markup = TRUE）：片段名、触发器和正文都是用户写的 LaTeX，
        # `&`（对齐环境）、`<`、`>` 遍地都是，不转义会让 set_markup 解析失败，
        # 整行文本被丢弃并在控制台留一条 WARNING。
        row.set_title(escape_markup(snippet.name))
        parts = [snippet.trigger]
        shortcut = shortcut_tooltips.format_shortcut(snippet.shortcut)
        if shortcut:
            parts.append(shortcut)
        parts.append(self._body_summary(snippet.body))
        row.set_subtitle(escape_markup('  ·  '.join(parts)))
        row.set_activatable(True)
        return row

    @staticmethod
    def _body_summary(body):
        summary = ' '.join(body.strip().split())
        return summary[:72] + ('…' if len(summary) > 72 else '')

    def select_relative(self, offset):
        if not self.rows:
            return
        selected = self.listbox.get_selected_row()
        try:
            current = self.rows.index(selected)
        except ValueError:
            current = 0
        self.select_index(max(0, min(current + offset, len(self.rows) - 1)))

    def select_index(self, index):
        if self.rows and 0 <= index < len(self.rows):
            self.listbox.select_row(self.rows[index])

    def activate_selected(self):
        row = self.listbox.get_selected_row()
        snippet = getattr(row, 'snippet', None) if row is not None else None
        if snippet is None:
            return False
        self.insert_snippet(snippet)
        return True

    def insert_snippet(self, snippet):
        document = self.document
        if document is None:
            return
        self._previous_focus = getattr(document, 'view', None)
        self._previous_focus = getattr(self._previous_focus, 'source_view', None)
        document.insert_snippet_text(snippet.body)
        self.close()