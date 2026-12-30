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
from setzer.document.ime_preedit import ImePreeditTracker
from setzer.helpers import a11y
from setzer.helpers import clamp as clamp_tiers
from setzer.helpers.clamp import scale_clamp_on_map
from setzer.snippets.snippet_search import search_snippets
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore
from setzer.widgets.search_highlight import (
    escape_markup, highlight_words, query_terms)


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
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度 440：搜索框进标题栏
        # 后与命令面板同款高度（约 7 行片段）。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(440))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.topbox.append(content)

        self.search_entry = Gtk.SearchEntry()
        placeholder = _('Search snippets by name or trigger')
        self.search_entry.set_placeholder_text(placeholder)
        a11y.label_widget(self.search_entry, placeholder)
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('search-changed', self.on_search_changed)
        self.search_entry.connect('activate', self.on_search_activated)
        close_dialog_on_stop_search(self.search_entry)
        # 组字期间 Enter/方向键归输入法（选词/翻页），CAPTURE 早于搜索框内部
        # Gtk.Text 的 IM 过滤，先问 tracker（docs/dev/gtk-pitfalls.md §4.11）。
        self.ime_preedit = ImePreeditTracker(self.search_entry)
        # 搜索框进 HeaderBar（对齐命令面板的标题栏搜索形态），去掉与搜索框
        # 重复的标题行；限宽 NARROW 居中，两侧留出关闭按钮空间。
        search_clamp = Adw.Clamp()
        search_clamp.set_maximum_size(clamp_tiers.NARROW)
        search_clamp.set_tightening_threshold(clamp_tiers.NARROW_THRESHOLD)
        search_clamp.set_hexpand(True)
        search_clamp.set_child(self.search_entry)
        scale_clamp_on_map(search_clamp)
        self.headerbar.set_title_widget(search_clamp)

        # 设置页同款：分组标题 + boxed-list 卡片，左右留白放在滚动视口内，
        # 卡片投影不被裁切，滚动条也落在视口边缘留白里而不是盖住卡片。
        self.groups_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=UIZoomManager.scale_px(12))
        self.groups_box.set_valign(Gtk.Align.START)
        self.groups_box.set_margin_top(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_start(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_end(UIZoomManager.scale_px(12))

        group = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=UIZoomManager.scale_px(6))
        heading = Gtk.Label(label=_('All Snippets'))
        heading.add_css_class('heading')
        heading.set_halign(Gtk.Align.START)
        group.append(heading)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class('boxed-list')
        # 当前项用统一的半透明 accent 选中底色（对齐命令面板的当前项）。
        self.listbox.add_css_class('accent-selection')
        self.listbox.connect('row-activated', self.on_row_activated)
        group.append(self.listbox)
        self.groups_box.append(group)

        # 与设置页/命令面板相同的默认限宽（Adw.Clamp 默认 600/400，不手设）。
        content_clamp = Adw.Clamp()
        content_clamp.set_child(self.groups_box)

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_vexpand(True)
        self.scrolled_window.set_child(content_clamp)
        content.append(self.scrolled_window)

        self.empty_page = Adw.StatusPage()
        self.empty_page.add_css_class('compact')
        self.empty_page.set_icon_name('system-search-symbolic')
        self.empty_page.set_valign(Gtk.Align.CENTER)
        self.empty_page.set_vexpand(True)
        self.empty_page.set_visible(False)
        self.manage_button = Gtk.Button(label=_('Manage Snippets'))
        self.manage_button.set_halign(Gtk.Align.CENTER)
        self.manage_button.set_visible(False)
        self.manage_button.connect('clicked', self.on_manage_clicked)
        self.empty_page.set_child(self.manage_button)
        content.append(self.empty_page)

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
        self._all_disabled = False
        try:
            records = UserSnippetStore(
                ServiceLocator.get_config_folder()).list_snippets()
            self.snippets = [snippet for snippet in records if snippet.enabled]
            self._all_disabled = bool(records) and not self.snippets
        except SnippetStoreError as error:
            self.snippets = []
            self._load_error = str(error)
        self.search_entry.set_text('')
        self.refresh_results()
        Adw.Dialog.present(self, self.main_window)
        self.search_entry.grab_focus()

    def on_closed(self, dialog):
        self.document = None
        self.ime_preedit.on_focus_out()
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
        if self.ime_preedit.is_composing:
            return False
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
        for snippet in matches:
            row = self._create_row(snippet, query)
            self.listbox.append(row)
            self.rows.append(row)
        if not matches:
            self._set_empty_state(query)
            self.scrolled_window.set_visible(False)
            self.empty_page.set_visible(True)
            return
        self.scrolled_window.set_visible(True)
        self.empty_page.set_visible(False)
        self.listbox.select_row(self.rows[0])
        # 结果集重建后选中回到第一行，视口也要跟着回顶部。
        self.scrolled_window.get_vadjustment().set_value(0)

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
        elif getattr(self, '_all_disabled', False):
            self.empty_page.set_title(_('All Snippets Are Disabled'))
            self.empty_page.set_description(
                _('Enable snippets in Preferences ▸ Editor'))
            self.manage_button.set_visible(True)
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

    def _create_row(self, snippet, query=''):
        row = Adw.ActionRow()
        row.snippet = snippet
        # Adw.PreferencesRow 的 title/subtitle 默认按 Pango markup 解析
        # （use_markup = TRUE）：片段名、触发器和正文都是用户写的 LaTeX，
        # `&`（对齐环境）、`<`、`>` 遍地都是，不转义会让 set_markup 解析失败，
        # 整行文本被丢弃并在控制台留一条 WARNING。highlight_words 内部已转义，
        # 并按 search_snippets 的分词方式加粗命中词（body 只显示前 72 字符摘要）。
        terms = query_terms(query)
        row.set_use_markup(True)
        row.set_title(highlight_words(snippet.name, terms))
        row.set_subtitle(highlight_words('  ·  '.join(
            [snippet.trigger, self._body_summary(snippet.body)]), terms))
        # 快捷键在行尾用 Adw.ShortcutLabel 渲染成键帽（对齐命令面板）。
        if snippet.shortcut:
            shortcut_label = Adw.ShortcutLabel(accelerator=snippet.shortcut)
            shortcut_label.set_valign(Gtk.Align.CENTER)
            row.add_suffix(shortcut_label)
        row.set_activatable(True)
        row.set_selectable(True)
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
        if not self.rows or not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        # 只改选中不抢焦点：焦点留在搜索框，之后继续打字仍进查询框。
        self.listbox.select_row(row)
        self.scroll_row_into_view(row)

    def scroll_row_into_view(self, row):
        '''把选中行滚进可视区。

        焦点常驻搜索框，方向键由本弹窗自己消费，列表拿不到焦点，所以
        Gtk.ListBox 不会替我们把选中行带进视野。坐标系同命令面板：用
        内容层（clamp 的子件）为参照比较 adjustment 的 value/page_size。
        '''
        content = self.scrolled_window.get_child()
        content = content.get_child() if content is not None else None
        adjustment = self.scrolled_window.get_vadjustment()
        if content is None or adjustment is None:
            return
        page_size = adjustment.get_page_size()
        if page_size <= 0:
            return
        ok, rect = row.compute_bounds(content)
        if not ok:
            return
        top = rect.get_y()
        bottom = top + rect.get_height()
        value = adjustment.get_value()
        if top < value:
            adjustment.set_value(top)
        elif bottom > value + page_size:
            adjustment.set_value(bottom - page_size)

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