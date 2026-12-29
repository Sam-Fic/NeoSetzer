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
gi.require_version('GtkSource', '5')
from gi.repository import GLib, GtkSource

from setzer.app.color_manager import ColorManager


HIGHLIGHT_ALPHA = 0.25
# Selecting with the mouse passes many words. Wait until it rests.
DELAY_MS = 120
# Longer selections are never one word; do not copy them out of the buffer.
MAX_WORD_LENGTH = 200


def is_word_character(character):
    return character.isalnum() or character == '_'


def is_whole_word(text, before, after):
    '''before and after are the characters around the text, or empty.'''
    return (bool(text) and all(map(is_word_character, text))
            and not any(map(is_word_character, before + after)))


class SameWordHighlight(object):
    '''Highlight the selected word everywhere in the file.

    A double click selects a word, so that is the usual way to get here.
    GtkSource.SearchContext searches in the background and starts with what
    is visible, so long files stay fast.
    '''

    def __init__(self, document):
        self.document = document
        self.settings = document.settings
        self.source_buffer = document.source_buffer
        self.word = None
        self._timeout_id = None
        self.is_enabled = self.settings.get_value(
            'preferences', 'highlight_same_word')

        self.search_settings = GtkSource.SearchSettings()
        self.search_settings.set_case_sensitive(True)
        self.search_settings.set_at_word_boundaries(True)
        # The context would use the bright colors of the search bar. A
        # GtkSource.Style made in Python has no effect, so color its tag.
        self._tag = None
        tag_table = self.source_buffer.get_tag_table()
        handler = tag_table.connect('tag-added', self._on_tag_added)
        self.search_context = GtkSource.SearchContext.new(
            self.source_buffer, self.search_settings)
        tag_table.disconnect(handler)
        self.search_context.set_highlight(False)

        self._buffer_handlers = [
            self.source_buffer.connect('mark-set', self._on_mark_set),
            # Typing over the selection does not emit mark-set.
            self.source_buffer.connect('changed', self._on_changed),
            # The context gives its tag the colors of the new scheme.
            self.source_buffer.connect_after(
                'notify::style-scheme', self._on_style_scheme_changed)]
        self.settings.connect('settings_changed', self.on_settings_changed)

    def _on_tag_added(self, tag_table, tag):
        self._tag = tag

    def _on_style_scheme_changed(self, buffer, parameter):
        self._apply_color()

    def _apply_color(self):
        if self._tag is None:
            return
        color = ColorManager.get_ui_color_copy('setzer_accent_selected')
        color.alpha = HIGHLIGHT_ALPHA
        self._tag.props.background_rgba = color
        # Keep the text as it is.
        for name in ('foreground-set', 'weight-set', 'style-set',
                     'underline-set'):
            self._tag.set_property(name, False)

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item == 'highlight_same_word':
            self.is_enabled = value
            self._schedule_update()

    def _on_mark_set(self, buffer, text_iter, mark):
        if mark in (buffer.get_insert(), buffer.get_selection_bound()):
            self._schedule_update()

    def _on_changed(self, buffer):
        self._schedule_update()

    def _schedule_update(self):
        self._cancel_update()
        if self.is_enabled and self.source_buffer.get_has_selection():
            self._timeout_id = GLib.timeout_add(DELAY_MS, self._on_timeout)
        else:
            self._set_word(None)

    def _cancel_update(self):
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None

    def _on_timeout(self):
        self._timeout_id = None
        self._set_word(self._get_selected_word())
        return GLib.SOURCE_REMOVE

    def _get_selected_word(self):
        # The search bar selects its matches and has its own highlight.
        search = getattr(self.document, 'search', None)
        if search is not None and search.search_bar_mode is not None:
            return None
        bounds = self.source_buffer.get_selection_bounds()
        if not bounds:
            return None
        start, end = bounds
        if end.get_offset() - start.get_offset() > MAX_WORD_LENGTH:
            return None
        text = self.source_buffer.get_text(start, end, True)
        after = '' if end.is_end() else end.get_char()
        before = start.get_char() if start.backward_char() else ''
        return text if is_whole_word(text, before, after) else None

    def _set_word(self, word):
        if word == self.word:
            return
        self.word = word
        self.search_settings.set_search_text(word)
        self.search_context.set_highlight(word is not None)
        if word is not None:
            self._apply_color()

    def shutdown(self):
        self._cancel_update()
        self.settings.disconnect('settings_changed', self.on_settings_changed)
        for handler in self._buffer_handlers:
            self.source_buffer.disconnect(handler)
        self._buffer_handlers = []
        self._set_word(None)
