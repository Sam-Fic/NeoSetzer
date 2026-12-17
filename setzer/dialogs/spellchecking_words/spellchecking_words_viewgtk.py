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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw

from setzer.helpers import a11y
from setzer.helpers.clamp import create_scaled_preferences_page
from setzer.widgets.search_highlight import escape_markup


class SpellCheckingWordsPage(Adw.NavigationPage):
    '''管理「用户词典」与「会话忽略词」的二级设置页。

    两组词表都是动态列表：行由控制器按需增删，本视图只负责静态部分
    （标题栏、添加输入框、清空按钮、错误行）与空的动态列表容器。
    '''

    def __init__(self):
        Adw.NavigationPage.__init__(self)

        # 标题/说明单列在搜索框与列表之上（只带 header 的空组）。
        self.dictionary_header = Adw.PreferencesGroup()
        self.dictionary_header.set_title(_('User Dictionary'))
        self.dictionary_header.set_description(_(
            'Words stored permanently in your personal dictionary. '
            'They are saved to a file and will never be marked as misspelled.'))

        # 搜索框独立成组置于列表上方（同 SnippetsListPage），只过滤用户词典。
        self.search_group = Adw.PreferencesGroup()
        self.dictionary_search_entry = Gtk.SearchEntry()
        self.dictionary_search_entry.set_placeholder_text(_('Search words'))
        self.dictionary_search_entry.set_hexpand(True)
        self.search_group.add(self.dictionary_search_entry)

        # 添加输入框与错误行独立成组，不嵌入词典列表卡片。
        self.add_group = Adw.PreferencesGroup()
        self.dictionary_add_entry = Adw.EntryRow()
        self.dictionary_add_entry.set_title(_('Add a word'))
        self.dictionary_add_button = Gtk.Button(label=_('Add'))
        self.dictionary_add_button.set_valign(Gtk.Align.CENTER)
        self.dictionary_add_entry.add_suffix(self.dictionary_add_button)
        self.add_group.add(self.dictionary_add_entry)

        self.dictionary_error_row = Adw.ActionRow()
        self.dictionary_error_row.add_css_class('error')
        self.dictionary_error_row.set_visible(False)
        self.add_group.add(self.dictionary_error_row)

        # --- 用户词典（持久化到 ~/.config/neosetzer/spellchecking_pwl.txt）---
        self.dictionary_group = Adw.PreferencesGroup()

        # --- 会话忽略词（仅本次会话，不落盘）---
        self.ignored_group = Adw.PreferencesGroup()
        self.ignored_group.set_title(_('Ignored Words'))
        self.ignored_group.set_description(_(
            'Words ignored for the current session. '
            'They are not saved and will be checked again after restart.'))

        self.ignored_clear_button = Gtk.Button.new_from_icon_name(
            'user-trash-symbolic')
        self.ignored_clear_button.set_tooltip_text(_('Clear All'))
        a11y.label_widget(self.ignored_clear_button, _('Clear All'))
        self.ignored_clear_button.set_valign(Gtk.Align.CENTER)
        self.ignored_clear_button.add_css_class('flat')
        self.ignored_group.set_header_suffix(self.ignored_clear_button)

        self.set_title(_('Spell Checking Words'))
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=_('Spell Checking Words')))
        toolbar.add_top_bar(header)

        page = create_scaled_preferences_page()
        page.add(self.dictionary_header)
        page.add(self.search_group)
        page.add(self.add_group)
        page.add(self.dictionary_group)
        page.add(self.ignored_group)
        toolbar.set_content(page)
        self.set_child(toolbar)

    def set_dictionary_error(self, message):
        self.dictionary_error_row.set_visible(bool(message))
        # 错误串里可能带词典文件路径，行标题按 markup 解析，需转义。
        self.dictionary_error_row.set_title(
            escape_markup(message) if message else '')
