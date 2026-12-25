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

'''拼写检查词表页 UI 契约。

搜索框与添加框独立成组置于词典列表之外，搜索框只过滤用户词典；
删除按钮为垃圾桶图标且点击直接生效；忽略词组的 Clear All 位于组头部；
空列表 / 搜索无匹配均用带副标题的占位 ActionRow。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.dialogs.spellchecking_words.spellchecking_words import (
        SpellCheckingWordsPageController)
    from setzer.document.spellchecking.spellchecking import SpellChecker


def ancestor_group(widget):
    node = widget.get_parent()
    while node is not None:
        if isinstance(node, Adw.PreferencesGroup):
            return node
        node = node.get_parent()
    return None


def descendants(widget):
    result = []
    child = widget.get_first_child()
    while child is not None:
        result.append(child)
        result.extend(descendants(child))
        child = child.get_next_sibling()
    return result


def row_texts(rows):
    return [(row.get_title(), row.get_subtitle()) for row in rows]


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SpellCheckingWordsPageTest(unittest.TestCase):

    def setUp(self):
        self.dict_words = []
        self.ignored_words = []

        def get_dict():
            return sorted(set(self.dict_words), key=str.lower)

        def set_dict(words):
            self.dict_words = sorted(
                {w.strip() for w in words if w.strip()}, key=str.lower)
            return True

        def get_ignored():
            return sorted(self.ignored_words)

        def set_ignored(words):
            self.ignored_words = sorted(
                {w.strip().lower() for w in words if w.strip()})

        patches = [
            mock.patch.object(SpellChecker, 'get_user_dictionary_words',
                              side_effect=get_dict),
            mock.patch.object(SpellChecker, 'set_user_dictionary_words',
                              side_effect=set_dict),
            mock.patch.object(SpellChecker, 'get_session_ignored_words',
                              side_effect=get_ignored),
            mock.patch.object(SpellChecker, 'set_session_ignored_words',
                              side_effect=set_ignored),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.controller = SpellCheckingWordsPageController()
        self.view = self.controller.view

    def test_inputs_live_outside_dictionary_list_group(self):
        self.assertIsNot(ancestor_group(self.view.dictionary_search_entry),
                         self.view.dictionary_group)
        self.assertIs(ancestor_group(self.view.dictionary_search_entry),
                      self.view.search_group)
        self.assertIs(ancestor_group(self.view.dictionary_add_entry),
                      self.view.add_group)
        self.assertIs(ancestor_group(self.view.dictionary_error_row),
                      self.view.add_group)
        self.assertEqual(
            self.view.dictionary_search_entry.get_placeholder_text(),
            'Search words')

    def test_empty_lists_use_placeholders_with_guidance(self):
        self.controller.refresh()
        self.assertEqual(
            row_texts(self.controller._dictionary_rows),
            [('Your user dictionary is empty',
              'Add a word above, or use Add to Dictionary from the '
              'editor context menu')])
        self.assertEqual(
            row_texts(self.controller._ignored_rows),
            [('No words ignored this session',
              'Use Ignore from the editor context menu to skip a word '
              'until restart')])
        self.assertFalse(self.view.dictionary_search_entry.get_sensitive())
        self.assertFalse(self.view.ignored_clear_button.get_sensitive())

    def test_search_filters_only_dictionary_and_shows_no_match_state(self):
        self.dict_words = ['alpha', 'Beta', 'gamma']
        self.ignored_words = ['alpha']
        self.controller.refresh()
        self.assertTrue(self.view.dictionary_search_entry.get_sensitive())
        self.assertEqual(
            [row.get_title() for row in self.controller._dictionary_rows],
            ['alpha', 'Beta', 'gamma'])
        self.assertEqual(
            [row.get_title() for row in self.controller._ignored_rows],
            ['alpha'])

        self.view.dictionary_search_entry.set_text('ET')
        self.controller.on_search_changed(self.view.dictionary_search_entry)
        self.assertEqual(
            [row.get_title() for row in self.controller._dictionary_rows],
            ['B<b>et</b>a'])

        self.view.dictionary_search_entry.set_text('nope')
        self.controller.on_search_changed(self.view.dictionary_search_entry)
        self.assertEqual(
            row_texts(self.controller._dictionary_rows),
            [('No Matching Words', 'Try a different search')])

        self.view.dictionary_search_entry.set_text('')
        self.controller.on_search_changed(self.view.dictionary_search_entry)
        self.assertEqual(
            [row.get_title() for row in self.controller._dictionary_rows],
            ['alpha', 'Beta', 'gamma'])

    def test_search_highlight_escapes_ampersand_and_leaves_ignored_plain(self):
        self.dict_words = ['AT&T']
        self.ignored_words = ['AT&T']
        self.controller.refresh()

        self.view.dictionary_search_entry.set_text('t&')
        self.controller.on_search_changed(self.view.dictionary_search_entry)
        row = self.controller._dictionary_rows[0]
        self.assertEqual(row.get_title(), 'A<b>T&amp;</b>T')
        label_texts = [w.get_text() for w in descendants(row)
                       if isinstance(w, Gtk.Label)]
        self.assertIn('AT&T', label_texts)
        # 忽略词组不参与搜索过滤，也不加粗。
        self.assertEqual(self.controller._ignored_rows[0].get_title(), 'AT&amp;T')

    def test_delete_button_is_trash_and_removes_directly(self):
        self.dict_words = ['alpha']
        self.controller.refresh()
        row = self.controller._dictionary_rows[0]
        buttons = [w for w in descendants(row) if isinstance(w, Gtk.Button)]
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].get_icon_name(), 'user-trash-symbolic')
        buttons[0].emit('clicked')
        self.assertEqual(self.dict_words, [])
        self.assertEqual(
            self.controller._dictionary_rows[0].get_title(),
            'Your user dictionary is empty')

    def test_ignored_clear_all_is_header_icon_and_clears_directly(self):
        self.ignored_words = ['foo']
        self.controller.refresh()
        self.assertIs(self.view.ignored_group.get_header_suffix(),
                      self.view.ignored_clear_button)
        self.assertEqual(self.view.ignored_clear_button.get_icon_name(),
                         'user-trash-symbolic')
        self.assertTrue(self.view.ignored_clear_button.get_sensitive())
        self.view.ignored_clear_button.emit('clicked')
        self.assertEqual(self.ignored_words, [])
        self.assertFalse(self.view.ignored_clear_button.get_sensitive())
        self.assertEqual(
            self.controller._ignored_rows[0].get_title(),
            'No words ignored this session')

    def test_adding_word_clears_search_so_new_word_is_visible(self):
        self.dict_words = ['beta']
        self.controller.refresh()
        self.view.dictionary_search_entry.set_text('nomatch')
        self.controller.on_search_changed(self.view.dictionary_search_entry)
        self.assertEqual(
            self.controller._dictionary_rows[0].get_title(),
            'No Matching Words')

        self.view.dictionary_add_entry.set_text('alpha')
        self.controller.on_add_clicked(self.view.dictionary_add_button)
        self.assertEqual(self.dict_words, ['alpha', 'beta'])
        self.assertEqual(self.view.dictionary_add_entry.get_text(), '')
        self.assertEqual(self.view.dictionary_search_entry.get_text(), '')
        self.assertEqual(
            [row.get_title() for row in self.controller._dictionary_rows],
            ['alpha', 'beta'])


if __name__ == '__main__':
    unittest.main()
