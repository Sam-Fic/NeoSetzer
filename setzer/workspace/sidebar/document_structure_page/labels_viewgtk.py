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
# along with this program. If not to, see <http://www.gnu.org/licenses/>

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Gio

import setzer.workspace.sidebar.document_structure_page.sidebar_list_viewgtk as sidebar_list_view


class LabelsSectionView(sidebar_list_view.SidebarListView):

    def __init__(self, model):
        sidebar_list_view.SidebarListView.__init__(self, model)
        self.set_placeholder_info(
            'tag-symbolic',
            _('No Labels'),
            _('Add \\label{...} to create references to figures, sections, and more')
        )
        # 菜单是静态三项（复制 \ref/\pageref/\autoref），常驻挂到
        # sidebar.menu_model；被右键的 label 由 setup-menu 信号更新，
        # 空白处右键（无上下文）时在 setup-menu 里禁用三项。
        self.sidebar.set_menu_model(self._build_menu_model())
        # 把上下文 action 注册到主窗口而非 PopoverMenu（见 _register_context_actions）。
        self._register_context_actions()

    def populate(self):
        # 签名 = id(document) + 全部 (label 名, 问题标记) 元组。仅动正文时
        # 命中跳过；新增 \ref 使徽章状态变化时签名改变，触发重建。
        doc = self.model.data_provider.document
        signature = (id(doc), tuple((label[0], label[3]) for label in self.model.labels))
        if not self.populate_if_changed(signature):
            return
        self.clear_items()
        # 按来源文档分组：分组=来源维度，Unused/Duplicate 徽章=状态维度，
        # 两者解耦；组内保持 collate 排序不变。分组的 key 用 id(document)，
        # 组标题用 displayname。
        seen_documents = list()
        for label in self.model.labels:
            document = label[2]
            key = id(document)
            if key not in self._sections:
                self.add_section(key, document.get_displayname())
                seen_documents.append(key)
            item = self.make_item(label[0], icon_name='tag-symbolic')
            self._apply_problem_badge(item, label)
            item.item_data = label
            self.append_item(key, item)
        self.select_first()

    def _apply_problem_badge(self, item, label):
        # 问题标记 → (徽章文案, tooltip, css class)。字面量在使用处以 _()
        # 包裹（放类级常量里 xgettext 提取不到）；unused 用 dim 弱化呈现，
        # duplicate 用 error 色强调。徽章作为 item suffix 展示。
        flag = label[3] if len(label) > 3 else None
        if flag == 'unused':
            text, tooltip, css_class = (
                _('Unused'), _('This label is never referenced'), 'dimmed')
        elif flag == 'duplicate':
            text, tooltip, css_class = (
                _('Duplicate'), _('This label is defined more than once'), 'error')
        else:
            return
        badge = Gtk.Label(label=text)
        badge.add_css_class(css_class)
        badge.set_tooltip_text(tooltip)
        badge.set_valign(Gtk.Align.CENTER)
        item.set_suffix(badge)
        # 有问题时行 tooltip 换成问题说明（比 label 名更有用）。
        item.set_tooltip(tooltip)

    def _build_menu_model(self):
        menu = Gio.Menu()

        # Actions section
        actions_section = Gio.Menu()
        actions_section.append_item(Gio.MenuItem.new(_('Copy \\ref{...}'), 'win.label-ctx-copy-ref'))
        actions_section.append_item(Gio.MenuItem.new(_('Copy \\pageref{...}'), 'win.label-ctx-copy-pageref'))
        actions_section.append_item(Gio.MenuItem.new(_('Copy \\autoref{...}'), 'win.label-ctx-copy-autoref'))
        menu.append_section(None, actions_section)

        return menu

    def _context_action_specs(self):
        return (
            ('label-ctx-copy-ref', self._copy_ref),
            ('label-ctx-copy-pageref', self._copy_pageref),
            ('label-ctx-copy-autoref', self._copy_autoref),
        )

    def _copy_ref(self, action, parameter):
        self._copy_label_command('\\ref{')

    def _copy_pageref(self, action, parameter):
        self._copy_label_command('\\pageref{')

    def _copy_autoref(self, action, parameter):
        self._copy_label_command('\\autoref{')

    def _copy_label_command(self, command):
        # 菜单关闭时 setup-menu 会以 item=None 重置上下文；补一层判空，
        # 防止被禁用的 action 仍经其它路径（如快捷键激活）触达。
        if self._ctx_item is None:
            return
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set(command + self._ctx_item[0] + '}')
