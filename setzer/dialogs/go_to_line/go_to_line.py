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
# along with this program; if not, write to the <http://www.gnu.org/licenses/>

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk
from setzer.app.ui_zoom import UIZoomManager


class GoToLineDialog(object):

    def __init__(self, main_window):
        self.main_window = main_window
        self.target_line = None

    def run(self, line_count, callback, current_line=None):
        self.line_count = line_count
        self.callback = callback
        self.current_line = current_line
        self.setup()
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def setup(self):
        self.view = Adw.AlertDialog(
            heading=_('Go to Line'),
            body=_('Enter a line number (1–{lines})').format(lines=self.line_count))
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response('go', _('Go'))
        self.view.set_response_appearance('go', Adw.ResponseAppearance.SUGGESTED)
        self.view.set_default_response('go')
        self.view.set_close_response('cancel')

        entry = Gtk.Entry()
        entry.set_input_purpose(Gtk.InputPurpose.DIGITS)
        entry.set_placeholder_text(_('Line number'))
        entry.set_hexpand(True)
        if self.current_line is not None:
            entry.set_text(str(self.current_line))
            # 选中全部文本，用户可直接输入新数字或按 Enter 跳到当前行。
            entry.connect('realize', lambda e: e.select_region(0, -1))
        entry.connect('insert-text', self.on_insert_text)
        entry.connect('changed', self.on_changed)
        entry.connect('activate', self.on_activate)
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

    def _parse_line(self):
        text = self.entry.get_text().strip()
        if not text:
            return None
        try:
            line = int(text)
        except ValueError:
            return None
        if line < 1 or line > self.line_count:
            return None
        return line

    def _update_validation(self):
        '''Keep the Go response unavailable until the number is in range.

        An empty box or a number outside 1..N used to close the dialog without
        moving the cursor.  Disabling the response keeps the dialog open and the
        inline label explains what is accepted.
        '''
        text = self.entry.get_text().strip()
        message = ''
        if text:
            if self._parse_line() is None:
                message = _('Enter a line number between 1 and {lines}').format(
                    lines=self.line_count)
        self.error_label.set_text(message)
        self.error_label.set_visible(bool(message))
        self.entry.remove_css_class('error')
        if message:
            self.entry.add_css_class('error')
        enabled = self._parse_line() is not None
        if self.view.get_response_enabled('go') != enabled:
            self.view.set_response_enabled('go', enabled)

    def on_changed(self, entry):
        self._update_validation()

    def on_activate(self, entry):
        # Adw.AlertDialog 没有 response() 方法；直接 emit('response') 能拿到响应
        # 却不会关窗。激活默认控件（set_default_response 绑的就是 Go 按钮）才与
        # 用户点击同路：既触发响应，也自动关闭。
        default_widget = self.view.get_default_widget()
        if default_widget is not None:
            default_widget.activate()

    def on_insert_text(self, entry, text, length, position):
        # 过滤非数字字符：阻止其插入。
        filtered = ''.join(ch for ch in text if ch.isdigit())
        if filtered != text:
            entry.stop_emission_by_name('insert-text')
            if filtered:
                pos = entry.get_position()
                entry.insert_text(filtered, pos)

    def dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id != 'go':
            return
        line = self._parse_line()
        if line is None:
            self._update_validation()
            return
        self.callback(line)
