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

'''Shortcuts bar 的「交叉引用」下拉。

内容原属 TextMenu 的 Cross References 子页，另把 Footnote 一并收进来：
「插入一个可被引用的目标 / 引用一个目标 / 脚注」是同一类写作动作，
而且三者都没有默认快捷键。
'''

import gi
gi.require_version('Gtk', '4.0')

from setzer.popovers.helpers.gio_menu_builder import GioMenuBuilder


class CrossReferenceMenu(GioMenuBuilder):

    def __init__(self, popover_manager=None):
        GioMenuBuilder.__init__(self)

        self.add_insert_symbol_item('main', _('Label') + ' (\\label)', ['\\label{•}'])
        self.add_insert_symbol_item('main', _('Reference') + ' (\\ref)', ['\\ref{•}'])
        self.add_insert_symbol_item('main', _('Equation Reference') + ' (\\eqref)', ['\\eqref{•}'])
        self.add_insert_symbol_item('main', _('Page Reference') + ' (\\pageref)', ['\\pageref{•}'])
        self.add_separator()
        self.add_before_after_item('main', _('Footnote'), ['\\footnote{', '}'])
