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

from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.popovers.helpers.gio_menu_builder import GioMenuBuilder


class ListMenu(GioMenuBuilder):
    '''The lists of the shortcuts bar.'''

    def __init__(self, popover_manager=None):
        GioMenuBuilder.__init__(self)
        key = lambda action: (shortcut_tooltips.get_action_label(action) or None)

        self.add_before_after_item('main', _('Bulleted List') + ' (itemize)', ['\\begin{itemize}\n\t\\item ', '\n\\end{itemize}'])
        self.add_before_after_item('main', _('Numbered List') + ' (enumerate)', ['\\begin{enumerate}\n\t\\item ', '\n\\end{enumerate}'])
        self.add_before_after_item('main', _('List With Bold Labels') + ' (description)', ['\\begin{description}\n\t', '\n\\end{description}'])
        self.add_separator()
        self.add_insert_symbol_item('main', _('List Item'), ['\\item •'], shortcut=key('list_item'))
