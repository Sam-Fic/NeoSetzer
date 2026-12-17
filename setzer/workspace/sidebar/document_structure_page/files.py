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


import setzer.workspace.sidebar.document_structure_page.files_viewgtk as files_section_view


class FilesSection(object):

    def __init__(self, data_provider):
        self.data_provider = data_provider
        self.data_provider.connect('data_updated', self.update_items)
        # 活跃文档切换时选中项要跟着挪（Adw.Sidebar 的 selected 即高亮，
        # 与 Document Structure 的光标跟随语义一致）。数据重建由
        # data_updated 负责，这里只挪选中。
        data_provider.workspace.connect('new_active_document', self.on_new_active_document)

        self.view = files_section_view.FilesSectionView(self)

        self.includes = list()

    def on_new_active_document(self, workspace, document=None):
        if not self.view.is_visible():
            return
        # 选中项即活跃文档行：sync_accent_to_active_document 内部已含
        # set_selected 对齐（Adw.Sidebar 迁移后选中即高亮，无需二次同步）。
        self.view.sync_accent_to_active_document()

    def on_row_activated(self, row):
        item_data = row.item_data
        if item_data is None:
            return

        kind, entry = item_data
        workspace = self.data_provider.workspace
        # 点击条目是用户显式打开目标文件：文件被删除、移动或挂载断开时
        # 必须说明原因并给重试入口，否则界面看起来什么都没发生。
        # 只打开 notify_on_failure——切换标签页本身就是「已打开」的反馈，
        # 目标已在标签页时不需要 toast。
        if kind == 'main':
            # 主文档行可能尚未打开（处于子文件时列表来自 magic root 主文档）：
            # 先按路径打开，失败（文件不存在/无法访问）时由打开入口提示。
            document = entry['document']
            if document is None and entry['filename'] is not None:
                document = workspace.open_document_by_filename(
                    entry['filename'], notify_on_failure=True)
            if document is None:
                return
            workspace.set_active_document(document)
        else:
            # open_document_by_filename 内部已调用 set_active_document，
            # 此处不再重复调用——重复调用会再次触发 new_inactive_document /
            # new_active_document 信号，导致 headerbar/shortcutsbar 等做
            # 无谓的重复刷新。
            document = workspace.open_document_by_filename(
                entry['filename'], notify_on_failure=True)
        # document 可能为 None（文件不存在/无法打开），此时不继续操作。
        if document is None:
            return
        # 该文档的光标可能停在折叠区内：直接 scroll_cursor_onscreen 只会滚到
        # 塌缩点，文本仍旧隐藏，先展开再滚（见 Document.reveal_cursor）。
        document.reveal_cursor(mode='onscreen')
        self.data_provider.workspace.active_document.view.source_view.grab_focus()

    def update_items(self, *params):
        # 无文档时不能进入 populate：主文档条目没有可回退的 displayname，
        # doc.get_displayname() 会抛 AttributeError。直接清空列表并交给
        # Adw.Sidebar 的 placeholder 显示空状态。
        if self.data_provider.document is None:
            self.includes = list()
            self.view._ctx_item = None
            self.view.clear_items()
            return
        self.includes = self.data_provider.get_includes()
        self.view.populate()
