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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio

import setzer.workspace.sidebar.document_structure_page.sidebar_list_viewgtk as sidebar_list_view


class BookmarksSectionView(sidebar_list_view.SidebarListView):

    def __init__(self, model):
        sidebar_list_view.SidebarListView.__init__(self, model)
        self.set_placeholder_info(
            'bookmark-symbolic',
            _('No Bookmarks'),
            _('Press Ctrl+F2 on a line to add a bookmark')
        )
        self.sidebar.set_menu_model(self._build_menu_model())
        self._register_context_actions()

    def populate(self):
        # 签名 = 文档身份 + 显示名 + 全部 (行号, 行文本)。仅在书签增删/移动
        # 或所在行文字变化时重建；普通按键未触及书签行时签名命中。
        doc = self.model.document
        displayname = doc.get_displayname() if doc is not None else None
        signature = (
            id(doc), displayname,
            tuple((line, text) for line, text, _document in self.model.bookmarks),
        )
        if not self.populate_if_changed(signature):
            return
        self.clear_items()
        if doc is None:
            return
        section_key = id(doc)
        self.add_section(section_key, displayname)
        for bookmark in self.model.bookmarks:
            line, text, document = bookmark
            stripped = text.strip()
            title = stripped if stripped else _('Empty line')
            item = self.make_item(
                title,
                icon_name='bookmark-symbolic',
                subtitle=_('Line {number}').format(number=str(line + 1)),
                tooltip=stripped if stripped else None)
            item.item_data = bookmark
            self.append_item(section_key, item)
        self.select_first()

    def _build_menu_model(self):
        menu = Gio.Menu()
        nav_section = Gio.Menu()
        nav_section.append_item(Gio.MenuItem.new(_('Jump To'), 'win.bookmark-ctx-jump-to'))
        menu.append_section(None, nav_section)
        actions_section = Gio.Menu()
        actions_section.append_item(Gio.MenuItem.new(_('Remove Bookmark'), 'win.bookmark-ctx-remove'))
        menu.append_section(None, actions_section)
        return menu

    def _context_action_specs(self):
        return (
            ('bookmark-ctx-jump-to', self._on_action_jump_to),
            ('bookmark-ctx-remove', self._on_action_remove),
        )

    def _on_action_jump_to(self, action, parameter):
        self.model.jump_to_bookmark(self._ctx_item)

    def _on_action_remove(self, action, parameter):
        self.model.remove_bookmark(self._ctx_item)
