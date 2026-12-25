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

import setzer.dialogs.spellchecking_words.spellchecking_words_viewgtk as view_module
from setzer.helpers import a11y
from setzer.document.spellchecking.spellchecking import SpellChecker
from setzer.widgets.search_highlight import highlight


class SpellCheckingWordsPageController(object):
    '''管理「用户词典」与「会话忽略词」的二级页控制器。

    每次增删都立即写入数据层并重绘；不再保留 Save 缓冲。
    '''

    def __init__(self):
        self.view = view_module.SpellCheckingWordsPage()
        self._dict_words = set()
        self._ignored_words = set()
        self._dictionary_rows = []
        self._ignored_rows = []
        self._search_query = ''

        self.view.dictionary_add_button.connect('clicked', self.on_add_clicked)
        self.view.dictionary_add_entry.connect('activate', self.on_add_clicked)
        self.view.dictionary_search_entry.connect(
            'search-changed', self.on_search_changed)
        self.view.ignored_clear_button.connect('clicked', self.on_clear_ignored_clicked)

    def refresh(self):
        '''每次推入二级页时从数据层重载：关闭期间右键菜单可能改过词表。'''
        self._dict_words = set(SpellChecker.get_user_dictionary_words())
        self._ignored_words = set(SpellChecker.get_session_ignored_words())
        self.view.dictionary_add_entry.set_text('')
        self.view.dictionary_search_entry.set_text('')
        self._search_query = ''
        self.view.set_dictionary_error(None)
        self.refresh_dictionary()
        self.refresh_ignored()

    def _commit_user_dictionary(self):
        ok = SpellChecker.set_user_dictionary_words(self._dict_words)
        # 写入可能失败：以磁盘内容为准重绘，避免显示未落盘的状态。
        self._dict_words = set(SpellChecker.get_user_dictionary_words())
        self.refresh_dictionary()
        self.view.set_dictionary_error(
            None if ok else _('Could not save the user dictionary'))
        return ok

    def _commit_ignored(self):
        SpellChecker.set_session_ignored_words(self._ignored_words)
        self._ignored_words = set(SpellChecker.get_session_ignored_words())
        self.refresh_ignored()

    # ---- 用户词典 ----

    def on_add_clicked(self, widget):
        word = self.view.dictionary_add_entry.get_text().strip()
        if not word:
            return
        low = word.lower()
        self._dict_words = {w for w in self._dict_words if w.lower() != low}
        self._dict_words.add(word)
        if self._commit_user_dictionary():
            self.view.dictionary_add_entry.set_text('')
            self.view.dictionary_search_entry.set_text('')
            self._search_query = ''
            self.refresh_dictionary()

    def on_search_changed(self, entry):
        self._search_query = entry.get_text().strip().lower()
        self.refresh_dictionary()

    def on_remove_dictionary_clicked(self, button, word):
        self._dict_words.discard(word)
        self._commit_user_dictionary()

    def refresh_dictionary(self):
        for row in self._dictionary_rows:
            self.view.dictionary_group.remove(row)
        self._dictionary_rows = []
        self.view.dictionary_search_entry.set_sensitive(bool(self._dict_words))
        if not self._dict_words:
            self._add_empty_row(
                self.view.dictionary_group, self._dictionary_rows,
                _('Your user dictionary is empty'),
                _('Add a word above, or use Add to Dictionary from the '
                  'editor context menu'))
            return
        words = sorted(self._dict_words, key=str.lower)
        if self._search_query:
            words = [w for w in words if self._search_query in w.lower()]
        if not words:
            self._add_empty_row(
                self.view.dictionary_group, self._dictionary_rows,
                _('No Matching Words'), _('Try a different search'))
            return
        for word in words:
            row = self._make_word_row(word, _('Remove from dictionary'),
                                      'user-trash-symbolic',
                                      self.on_remove_dictionary_clicked,
                                      self._search_query)
            self.view.dictionary_group.add(row)
            self._dictionary_rows.append(row)

    # ---- 会话忽略词 ----

    def on_unignore_clicked(self, button, word):
        self._ignored_words.discard(word)
        self._commit_ignored()

    def on_clear_ignored_clicked(self, button):
        self._ignored_words.clear()
        self._commit_ignored()

    def refresh_ignored(self):
        for row in self._ignored_rows:
            self.view.ignored_group.remove(row)
        self._ignored_rows = []
        self.view.ignored_clear_button.set_sensitive(bool(self._ignored_words))
        if not self._ignored_words:
            self._add_empty_row(
                self.view.ignored_group, self._ignored_rows,
                _('No words ignored this session'),
                _('Use Ignore from the editor context menu to skip a word '
                  'until restart'))
            return
        for word in sorted(self._ignored_words):
            row = self._make_word_row(word, _('Stop ignoring'),
                                      'user-trash-symbolic',
                                      self.on_unignore_clicked)
            self.view.ignored_group.add(row)
            self._ignored_rows.append(row)

    # ---- 通用行构造 ----

    def _make_word_row(self, word, tooltip, icon_name, callback, query=''):
        row = Adw.ActionRow()
        # 单词来自用户词典（可能是 "AT&T" 之类），行标题按 Pango markup
        # 解析，必须转义（gtk-pitfalls §4.8）。highlight 内部已转义；忽略词
        # 列表不参与词典搜索，不传 query 即保持纯文本。
        row.set_use_markup(True)
        row.set_title(highlight(word, query))
        row.set_activatable(False)
        button = Gtk.Button()
        button.set_valign(Gtk.Align.CENTER)
        button.set_icon_name(icon_name)
        button.set_tooltip_text(tooltip)
        a11y.label_widget(button, tooltip)
        button.add_css_class('flat')
        button.connect('clicked', callback, word)
        row.add_suffix(button)
        return row

    def _add_empty_row(self, group, rows, text, subtitle=None):
        row = Adw.ActionRow()
        row.set_title(text)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_activatable(False)
        group.add(row)
        rows.append(row)
