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

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers.ellipsize import ellipsize_row
from setzer.helpers import path as path_helpers


class WorkspaceMissingDocumentsDialog(object):
    '''工作区引用的文件已不存在时，先让用户决定如何处理。

    Cancel 保持当前工作区不动；Open Available 只打开仍存在的文件；
    Locate 逐个为缺失文件选择新路径。只有用户明确选择后，调用方才继续
    替换工作区，避免“先关掉旧标签、再发现文件缺失”。
    '''

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.parameters = None
        self.callback = None
        self.relocations = {}
        self.pending = []
        self._file_dialog = None

    def run(self, parameters, callback):
        self.parameters = parameters
        self.callback = callback
        self.relocations = {}
        self.pending = list(parameters.get('missing') or [])
        self._file_dialog = None
        self._show_alert()

    def _show_alert(self):
        if not self.pending:
            self._finish('relocated')
            return

        missing_total = len(self.parameters.get('missing') or [])
        available_count = (self.parameters.get('available_count', 0)
                           + missing_total - len(self.pending))
        total = available_count + len(self.pending)

        body = ngettext(
            '{count} of {total} document in this workspace could not be found:',
            '{count} of {total} documents in this workspace could not be found:',
            total).format(count=len(self.pending), total=total)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class('boxed-list')
        for filename in self.pending:
            row = Adw.ActionRow()
            row.set_title(os.path.basename(filename) or filename)
            directory = path_helpers.collapse_home(os.path.dirname(filename))
            row.set_subtitle(directory if directory else _('File not found'))
            ellipsize_row(row)
            row.set_tooltip_text(path_helpers.collapse_home(filename))
            row.set_activatable(False)
            listbox.append(row)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_height(True)
        scrolled.set_max_content_height(UIZoomManager.scale_px(260))
        scrolled.set_child(listbox)

        self.view = Adw.AlertDialog(
            heading=_('Missing Documents'),
            body=body)
        self.view.set_extra_child(scrolled)
        # 横向时遵循 GNOME HIG：Cancel 在 start；Locate 是唯一不丢信息的
        # 向前路径，设为建议操作与默认响应。Open Available 会跳过缺失项，
        # 保持普通样式。窄宽度下 libadwaita 会自动纵向堆叠响应按钮。
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response(
            'open_available',
            _('Open Available ({count})').format(count=available_count))
        self.view.add_response('locate', _('Locate…'))
        self.view.set_response_enabled('open_available', available_count > 0)
        self.view.set_response_appearance(
            'locate', Adw.ResponseAppearance.SUGGESTED)
        self.view.set_default_response('locate')
        self.view.set_close_response('cancel')
        self.view.choose(self.main_window, None, self._on_response)

    def _on_response(self, dialog, result):
        try:
            response = dialog.choose_finish(result)
        except GLib.Error:
            self._finish('cancel')
            return
        if response == 'locate':
            self._locate_next()
        elif response == 'open_available':
            self._finish('continue')
        else:
            self._finish('cancel')

    def _locate_next(self):
        if not self.pending:
            self._finish('relocated')
            return

        source_filename = self.pending[0]
        total = len(self.parameters.get('missing') or [])
        current = total - len(self.pending) + 1
        name = os.path.basename(source_filename) or source_filename

        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        if total > 1:
            dialog.set_title(
                _('Locate Missing Document {current} of {total}: {name}').format(
                    current=current, total=total, name=name))
        else:
            dialog.set_title(
                _('Locate Missing Document: {name}').format(name=name))

        initial_folder = os.path.dirname(source_filename)
        if not initial_folder or not os.path.isdir(initial_folder):
            workspace_filename = self.parameters.get('workspace_filename')
            initial_folder = (os.path.dirname(workspace_filename)
                              if workspace_filename else '')
        if initial_folder and os.path.isdir(initial_folder):
            dialog.set_initial_folder(
                Gio.File.new_for_path(initial_folder))

        self._file_dialog = dialog
        dialog.open(self.main_window, None, self._on_locate_selected)

    def _on_locate_selected(self, dialog, result):
        self._file_dialog = None
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            # 取消单个文件选择器：回到缺失列表，之前已定位的条目保留。
            self._show_alert()
            return
        new_filename = file.get_path() if file is not None else None
        if not new_filename:
            self._show_alert()
            return
        self.relocations[self.pending.pop(0)] = new_filename
        if self.pending:
            self._locate_next()
        else:
            self._finish('relocated')

    def _finish(self, response):
        parameters = self.parameters
        callback = self.callback
        relocations = dict(self.relocations)
        self.parameters = None
        self.callback = None
        self.relocations = {}
        self.pending = []
        self._file_dialog = None
        if parameters is None or callback is None:
            return
        parameters['response'] = response
        parameters['relocations'] = relocations
        callback(parameters)
