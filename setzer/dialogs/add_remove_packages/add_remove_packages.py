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


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

import setzer.dialogs.add_remove_packages.add_remove_packages_viewgtk as view
from setzer.app.latex_db import LaTeXDB
from setzer.helpers import a11y


class AddRemovePackagesDialog(object):

    def __init__(self, main_window):
        self.main_window = main_window
        self.packages = LaTeXDB.get_packages_dict()

    def run(self, document):
        self.document = document

        self.setup()
        self.view.present(self.main_window)

    def setup(self):
        self.view = view.AddRemovePackagesDialogView(self.main_window)

        for name, details in self.packages.items():
            if details['command'] in self.document.parser.symbols['packages']:
                self.add_to_list(self.view.remove_list, name, installed=True)
            else:
                self.add_to_list(self.view.add_list, name, installed=False)
        self._sync_list_visibility()

    def _sync_list_visibility(self):
        '''空 boxed-list 高度为 0 但 libadwaita 仍绘制卡片投影，空列表时隐藏。'''
        for listbox in (self.view.add_list, self.view.remove_list):
            listbox.set_visible(listbox.get_row_at_index(0) is not None)

    def add_to_list(self, listbox, name, installed):
        row = Adw.ActionRow()
        row.set_title(name)
        row.set_subtitle(self.packages[name]['description'])

        action_button = Gtk.Button.new_from_icon_name(
            'list-remove-symbolic' if installed else 'list-add-symbolic')
        action_button.add_css_class('flat')
        action_button.set_valign(Gtk.Align.CENTER)
        tooltip = _('Remove Package') if installed else _('Add Package')
        action_button.set_tooltip_text(tooltip)
        a11y.label_widget(action_button, tooltip)
        action_button.connect('clicked', self.package_action_clicked, row)
        row.add_suffix(action_button)
        row.set_activatable_widget(action_button)

        row.package_name = name
        row.package_installed = installed
        row.package_action_button = action_button
        listbox.append(row)
        return row

    def package_action_clicked(self, button, row):
        if row.package_installed:
            self.remove_package(row)
        else:
            self.add_package(row)

    def add_package(self, row):
        name = row.package_name
        command = self.packages[name]['command']
        self.document.add_packages([command])
        self.document.scroll_cursor_onscreen()
        self.move_row(row, self.view.add_list, self.view.remove_list,
                      installed=True)

    def remove_package(self, row):
        name = row.package_name
        command = self.packages[name]['command']
        self.document.remove_packages([command])
        self.move_row(row, self.view.remove_list, self.view.add_list,
                      installed=False)

    def move_row(self, row, source_list, target_list, installed):
        source_index = row.get_index()
        next_row = source_list.get_row_at_index(source_index + 1)
        if next_row is None and source_index > 0:
            next_row = source_list.get_row_at_index(source_index - 1)
        source_list.remove(row)
        self.add_to_list(target_list, row.package_name, installed)
        self._sync_list_visibility()
        if next_row is not None:
            next_row.package_action_button.grab_focus()
