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

'''Shortcuts bar 的「章节」下拉。

内容原属 TextMenu 的 Sectioning 子页。章节层级是写作时每分钟都在用的
结构化插入（且没有默认快捷键），因此从 TextMenu 提升为快捷栏一级入口。
'''

import gi
gi.require_version('Gtk', '4.0')

from setzer.popovers.helpers.gio_menu_builder import GioMenuBuilder


class SectioningMenu(GioMenuBuilder):

    def __init__(self, popover_manager=None):
        GioMenuBuilder.__init__(self)

        self.add_insert_symbol_item('main', _('Part'), ['\\part{•}'])
        self.add_insert_symbol_item('main', _('Chapter'), ['\\chapter{•}'])
        self.add_insert_symbol_item('main', _('Section'), ['\\section{•}'])
        self.add_insert_symbol_item('main', _('Subsection'), ['\\subsection{•}'])
        self.add_insert_symbol_item('main', _('Subsubsection'), ['\\subsubsection{•}'])
        self.add_insert_symbol_item('main', _('Paragraph'), ['\\paragraph{•}'])
        self.add_insert_symbol_item('main', _('Subparagraph'), ['\\subparagraph{•}'])
        # 星号变体单独成段：不是同一动作的别名，而是不出现在目录/编号里的
        # 另一种章节，混排容易被误点。
        self.add_separator()
        self.add_insert_symbol_item('main', _('Part') + '*', ['\\part*{•}'])
        self.add_insert_symbol_item('main', _('Chapter')+'*', ['\\chapter*{•}'])
        self.add_insert_symbol_item('main', _('Section')+'*', ['\\section*{•}'])
        self.add_insert_symbol_item('main', _('Subsection')+'*', ['\\subsection*{•}'])
        self.add_insert_symbol_item('main', _('Subsubsection')+'*', ['\\subsubsection*{•}'])
        self.add_insert_symbol_item('main', _('Paragraph')+'*', ['\\paragraph*{•}'])
        self.add_insert_symbol_item('main', _('Subparagraph')+'*', ['\\subparagraph*{•}'])
