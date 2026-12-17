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
from gi.repository import Adw, Gtk
from setzer.app.ui_zoom import UIZoomManager


class GoToPageDialog(object):
    '''预览面板"跳转到页面"对话框，模式与 GoToLineDialog 一致。'''

    def __init__(self, main_window):
        self.main_window = main_window
        self.page_count = 0
        self.callback = None

    def run(self, page_count, callback):
        self.page_count = page_count
        self.callback = callback
        self._setup()
        self.view.choose(self.main_window, None, self._dialog_process_response)

    def _setup(self):
        self.view = Adw.AlertDialog(
            heading=_('Go to Page'),
            body=_('Enter a page number (1–{pages})').format(pages=self.page_count))
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response('go', _('Go'))
        self.view.set_response_appearance('go', Adw.ResponseAppearance.SUGGESTED)
        self.view.set_default_response('go')
        self.view.set_close_response('cancel')

        entry = Gtk.Entry()
        entry.set_input_purpose(Gtk.InputPurpose.DIGITS)
        entry.set_placeholder_text(_('Page number'))
        entry.set_hexpand(True)
        entry.connect('insert-text', self._on_insert_text)
        entry.connect('changed', self._on_changed)
        entry.connect('activate', self._on_activate)
        self.error_label = Gtk.Label()
        self.error_label.set_xalign(0)
        self.error_label.set_wrap(True)
        self.error_label.add_css_class('error')
        self.error_label.set_visible(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))  # sm 档
        box.set_hexpand(True)
        box.append(entry)
        box.append(self.error_label)
        self.entry = entry
        self.view.set_extra_child(box)
        self._update_validation()

    def _parse_page(self):
        text = self.entry.get_text().strip()
        if not text:
            return None
        try:
            page = int(text)
        except ValueError:
            return None
        if page < 1 or page > self.page_count:
            return None
        return page

    def _update_validation(self):
        '''Keep the Go response unavailable until the number is in range.

        An empty box or a number outside 1..N used to close the dialog without
        jumping.  Disabling the response keeps the dialog open and the inline
        label explains what is accepted.
        '''
        text = self.entry.get_text().strip()
        message = ''
        if text:
            if self._parse_page() is None:
                message = _('Enter a page number between 1 and {pages}').format(
                    pages=self.page_count)
        self.error_label.set_text(message)
        self.error_label.set_visible(bool(message))
        self.entry.remove_css_class('error')
        if message:
            self.entry.add_css_class('error')
        enabled = self._parse_page() is not None
        if self.view.get_response_enabled('go') != enabled:
            self.view.set_response_enabled('go', enabled)

    def _on_changed(self, entry):
        self._update_validation()

    def _on_activate(self, entry):
        # 与 GoToLineDialog 同：激活默认控件（Go 按钮）才会既响应又关窗，
        # Adw.AlertDialog 没有 response() 方法，emit('response') 不关窗。
        default_widget = self.view.get_default_widget()
        if default_widget is not None:
            default_widget.activate()

    def _on_insert_text(self, entry, text, length, position):
        filtered = ''.join(ch for ch in text if ch.isdigit())
        if filtered != text:
            entry.stop_emission_by_name('insert-text')
            if filtered:
                pos = entry.get_position()
                entry.insert_text(filtered, pos)

    def _dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id != 'go':
            return
        page = self._parse_page()
        if page is None:
            self._update_validation()
            return
        self.callback(page)
