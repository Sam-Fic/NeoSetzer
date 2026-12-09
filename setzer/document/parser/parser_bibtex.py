#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

from gi.repository import GLib

from setzer.document.bibtex.entry_store import BibTeXEntryStore

from setzer.helpers.observable import Observable


_DEBOUNCE_MS = 200


class ParserBibTeX(Observable):

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.text = ''

        self.symbols = dict()
        self.symbols['bibitems'] = set()
        self.symbols['labels'] = set()
        self.symbols['labels_with_offset'] = list()
        self.symbols['todos'] = set()
        self.symbols['todos_with_offset'] = set()
        self.symbols['included_latex_files'] = set()
        self.symbols['bibliographies'] = set()
        self.symbols['packages'] = set()
        self.symbols['packages_detailed'] = dict()
        self.symbols['blocks'] = list()
        self._parse_timer = None

        self.document.source_buffer.connect('insert-text', self.on_text_inserted)
        self.document.source_buffer.connect('delete-range', self.on_text_deleted)

    #@timer
    def on_text_deleted(self, buffer, start_iter, end_iter):
        self._schedule_parse()

    #@timer
    def on_text_inserted(self, buffer, location_iter, text, text_length):
        self._schedule_parse()

    def _schedule_parse(self):
        # 完整 entry store 还会解析字段、校验重复键；连续输入时每个按键都
        # 重建整份模型会让大书目卡顿。与 LaTeX/Typst 相同，停止输入后只
        # 取一次全文并解析，编辑回调里也不做整份字符串切片拼接。
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
        self._parse_timer = GLib.timeout_add(_DEBOUNCE_MS, self._flush_parse)

    def _flush_parse(self):
        self._parse_timer = None
        if getattr(self.document, '_is_shutdown', False):
            return False
        buffer = self.document.source_buffer
        text = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), True)
        self.parse_symbols(text)
        return False

    def shutdown(self):
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
            self._parse_timer = None

    #@timer
    def parse_symbols(self, text):
        parse_timer = getattr(self, '_parse_timer', None)
        if parse_timer is not None:
            GLib.source_remove(parse_timer)
        self._parse_timer = None
        self.text = text
        store = BibTeXEntryStore(text)
        self.symbols['bibitems'] = {entry.key for entry in store.entries}

    def initial_parse(self, text):
        '''Populate keys when a BibTeX file is loaded via ``set_text``.'''
        self.parse_symbols(text)


