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

import os

from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.widgets.search_highlight import escape_markup
from setzer.workspace.welcome_screen.welcome_screen_viewgtk import (
    attach_recent_row_context_menu,
    create_recent_document_menu,
    create_recent_document_row,
    create_recovery_row,
    show_recent_document_context_menu,
    update_recent_document_row,
    update_recent_section_toggle,
)


class WelcomeScreen(object):
    '''Welcome screen presenter.

    Drives the view returned by WelcomeScreenView(): it keeps the
    recent-documents list in sync with the workspace and wires the
    quick-action buttons (New LaTeX / New BibTeX / Template Wizard) to
    the workspace actions.

    activate()/deactivate() are retained as no-ops for call-site
    compatibility.
    '''

    def __init__(self, workspace):
        self.workspace = workspace
        main_window = ServiceLocator.get_main_window()
        self.view = main_window.welcome_screen
        self.is_active = False
        self.settings = ServiceLocator.get_settings()

        self.settings.connect('settings_changed', self.on_settings_changed)

        # open a recent document when its row is activated
        self.view.recent_listbox.connect('row-activated', self.on_recent_row_activated)

        # keep the recent list in sync with the workspace
        self.workspace.connect('update_recently_opened_documents', self.on_recently_opened_changed)

        # 崩溃恢复入口：待处理条目挂出时在欢迎页列出（无待处理条目时整块隐藏）
        self.workspace.connect('recovery_state_changed', self.on_recovery_state_changed)

        # Row 复用缓存：refresh_recent_documents 每次打开/关闭文档都会被调用，
        # 原实现销毁全部 Adw.ActionRow + 2 个 Gtk.Image（prefix + suffix）再重建。
        # 50 条最近文档 = 150 个 widget 销毁 + 150 个创建，每次 5-15ms。
        # 改为按 filename 缓存 row：已存在的 row 直接 reparent 到 listbox（按
        # date 排序位置），新增的 filename 才创建 row，已移除的 filename 才销毁。
        self._row_cache = dict()

        self._sync_recent_toggle()
        self.refresh_recent_documents()
        self.refresh_recovery_section()
        self.activate()

    def activate(self):
        self.is_active = True

    def deactivate(self):
        self.is_active = False

    # --- recent documents ---

    def _recent_section_visible(self):
        return bool(self.settings.get_value('preferences', 'show_recent_documents'))

    def _sync_recent_toggle(self):
        '''Sync the section indicator without writing the preference back.'''
        visible = self._recent_section_visible()
        update_recent_section_toggle(self.view.recent_toggle_button, visible)

    def on_settings_changed(self, settings, parameter):
        # settings_changed 的 payload 是 (section, item, value)；这里只关心是否
        # 是本区块的开关，值直接读 get_value，不复用 payload。
        if not isinstance(parameter, tuple) or len(parameter) != 3:
            return
        if parameter[0] != 'preferences':
            return
        if parameter[1] not in (None, 'show_recent_documents'):
            return
        self._sync_recent_toggle()
        self.refresh_recent_documents()

    def on_recently_opened_changed(self, workspace, recently_opened_documents):
        self.refresh_recent_documents()

    def on_recovery_state_changed(self, workspace):
        self.refresh_recovery_section()

    def refresh_recovery_section(self):
        '''刷新崩溃恢复区块：只在有待处理条目时显示。

        条目来自控制器（启动时发现的崩溃残留，用户处理完即消失）。
        '''
        recovery = getattr(self.workspace, 'recovery', None)
        entries = recovery.entries() if recovery is not None else []
        box = self.view.recovery_box
        listbox = self.view.recovery_listbox
        box.set_visible(bool(entries))
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)
        for entry in entries:
            listbox.append(create_recovery_row(entry))

    def on_recent_row_activated(self, listbox, row):
        filename = getattr(row, 'filename', None)
        if filename is not None:
            import os.path
            if not os.path.isfile(filename):
                self.workspace.remove_recently_opened_document(filename, notify=True)
                return
            self.workspace.open_document_by_filename_with_spinner(filename)

    def _show_recent_context_menu(self, row, x, y):
        filename = getattr(row, 'filename', None)
        if filename is None:
            return
        folder = os.path.dirname(filename)
        menu_model = create_recent_document_menu(
            filename,
            self.workspace.is_pinned_recent_document(filename),
            bool(folder and os.path.isdir(folder)))
        show_recent_document_context_menu(row, menu_model, x, y)

    def refresh_recent_documents(self):
        listbox = self.view.recent_listbox

        documents = self.workspace.recently_opened_documents.values()
        # 置顶项排在最前，其余按最近使用时间降序。
        pinned = self.workspace.pinned_recent_documents
        documents = sorted(documents, key=lambda val: (0 if val['filename'] in pinned else 1, -val['date']))

        # 用户把区块收起来了、或还没有历史：列表与 Clear All 隐藏，标题行与
        # 开关留在原位（否则没有入口再展开）。空列表只留一条轻量提示，不再是
        # 整块占位状态。row cache 保留，展开或产生历史时直接复用。
        visible = self._recent_section_visible()
        has_documents = len(documents) > 0

        self.view.empty_state.set_visible(visible and not has_documents)
        self.view.recent_listbox.set_visible(visible and has_documents)
        self.view.recent_clear_button.set_visible(visible and has_documents)

        # 收缩的 row 缓存只保留仍在最近列表里的条目（文件被删 / 用户清除历史 /
        # 单条移除）。放在早退之前，收起状态下缓存也不会无界增长。
        row_cache = self._row_cache
        valid_filenames = {doc['filename'] for doc in documents}
        for filename in set(row_cache) - valid_filenames:
            del row_cache[filename]

        if not (visible and has_documents):
            # 清空 listbox 但保留 row cache（下次有文档 / 重新展开时复用）。
            while (child := listbox.get_first_child()) is not None:
                listbox.remove(child)
            return

        # 先从 listbox 移除所有 row（不销毁——缓存的 row 仍被 _row_cache 引用）。
        # 然后按排序重新 append。这样：
        # - 已存在的 filename：直接 reparent，不创建新 widget（省 widget/条）
        # - 新 filename：创建 row 并加入 cache
        # - 已移除的 filename：已在上面的 prune 里出清，row 失去引用被 GC
        # 每条 row 都经 _update_recent_row 刷新动态信息（大小/时间/修改/置顶）。
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)

        for doc in documents:
            filename = doc['filename']
            row = row_cache.get(filename)
            if row is None:
                row = create_recent_document_row(filename)
                attach_recent_row_context_menu(row, self._show_recent_context_menu)
                row_cache[filename] = row
            self._update_recent_row(row)
            listbox.append(row)

    def _update_recent_row(self, row):
        '''填充/刷新 row 的动态信息（创建后或 refresh 复用时都会调用）。'''
        filename = row.filename
        doc = self.workspace.recently_opened_documents.get(filename)
        if doc is None:
            return

        if not row.get_title():
            # 路径进 title/subtitle 前必须转义（Pango markup，gtk-pitfalls §4.8）。
            row.set_title(escape_markup(os.path.basename(filename)))
            row.set_subtitle(escape_markup(os.path.dirname(filename)))

        parts = []
        try:
            parts.append(self._format_size(os.path.getsize(filename)))
        except OSError:
            pass
        parts.append(self._format_timestamp(doc['date']))
        row._info_label.set_text(' · '.join(parts))

        modified = False
        try:
            modified = os.path.getmtime(filename) > doc['date']
        except OSError:
            pass
        row._modified_image.set_visible(modified)

        update_recent_document_row(
            row, self.workspace.is_pinned_recent_document(filename))

    @staticmethod
    def _format_size(n):
        size = float(n)
        for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
            if size < 1024 or unit == 'TB':
                if unit == 'B':
                    return '{:.0f} {}'.format(size, unit)
                return '{:.1f} {}'.format(size, unit)
            size /= 1024

    @staticmethod
    def _format_timestamp(t):
        dt = GLib.DateTime.new_from_unix_local(t)
        if dt is None:
            return ''
        return dt.format('%x %H:%M')
