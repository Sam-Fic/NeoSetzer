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

'''Build Log 面板的宿主选择与 reparent。

宿主有两类：每个文档编辑器卡片（.editor-card）内部各一个、PDF 预览列
一个。本模块按右栏可见性/窄窗抽屉/演示层状态与活动文档选择宿主，并把
同一个面板搬过去。帮助是独立窗口，不承载构建日志。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.workspace.build_log.build_log_states import (
    choose_build_log_host, compute_sheet_budget)


class BuildLogPlacement(object):

    def __init__(self, main_window):
        self.main_window = main_window
        self.panel = None
        self.current_kind = None
        self._refresh_id = 0
        self._last_budget = None
        self._workspace_signals_connected = False

        mw = main_window
        mw.preview_split.connect('notify::show-sidebar', self._schedule_refresh)
        mw.preview_split.connect('notify::collapsed', self._schedule_refresh)
        mw.preview_panel.connect('notify::root', self._schedule_refresh)
        mw.mode_stack.connect(
            'notify::visible-child-name', self._schedule_refresh)
        preview_host = mw.build_log_preview_host
        for prop in ('notify::sheet-height', 'notify::bottom-bar-height',
                     'notify::open', 'notify::reveal-bottom-bar'):
            preview_host.connect(prop, self._on_preview_host_metrics_changed)
        mw.connect('destroy', self._on_destroy)

    def attach_panel(self, panel):
        self.panel = panel
        # 活动文档切换是同步信号：关闭活动文档时，旧 DocumentView 随后会
        # 被销毁，面板必须在那之前从它的宿主上摘下来。
        workspace = ServiceLocator.get_workspace()
        if workspace is not None and not self._workspace_signals_connected:
            workspace.connect('new_inactive_document',
                              self._on_document_inactive)
            workspace.connect('new_active_document', self._on_active_document)
            workspace.settings.connect(
                'settings_changed', self._on_settings_changed)
            self._workspace_signals_connected = True
        self.refresh()

    def _on_destroy(self, *args):
        if self._refresh_id:
            GLib.Source.remove(self._refresh_id)
            self._refresh_id = 0
        self.panel = None

    # ---- 去抖 ---------------------------------------------------------

    def _schedule_refresh(self, *args):
        if self._refresh_id:
            return
        self._refresh_id = GLib.idle_add(self._do_refresh)

    def _do_refresh(self):
        self._refresh_id = 0
        self.refresh()
        return False

    # ---- 选择与搬家 ---------------------------------------------------

    def _choose_host_kind(self, workspace):
        mw = self.main_window
        return choose_build_log_host(
            is_documents_mode=(mw.mode_stack.get_visible_child_name() == 'documents'),
            is_presentation=workspace.is_preview_presentation(),
            has_buildable_document=(
                workspace.get_root_or_active_buildable_document() is not None),
            sidebar_visible=mw.preview_split.get_show_sidebar(),
            preview_popped_out=workspace.is_preview_popped_out(),
            always_editor=workspace.settings.get_value(
                'preferences', 'build_log_position') == 'editor',
        )

    def _host_for_kind(self, kind, workspace):
        if kind == 'preview':
            return self.main_window.build_log_preview_host
        document = workspace.get_active_document()
        view = getattr(document, 'view', None) if document is not None else None
        return getattr(view, 'build_log_host', None)

    def _on_document_inactive(self, workspace, document):
        '''活动文档切走时先摘下面板：旧视图可能在本信号之后被销毁。'''
        panel = self.panel
        if panel is None or panel.host is None:
            return
        view = getattr(document, 'view', None)
        host = getattr(view, 'build_log_host', None)
        if host is not None and panel.host is host:
            panel.prepare_for_reparent()
            panel.unbind_host(host)
            self.current_kind = None
            self.update_zoom_inset()

    def _on_active_document(self, workspace, document):
        # 同步搬移，避免新文档切换到一半时面板仍留在旧宿主上。
        self.refresh()

    def _on_settings_changed(self, settings, parameter):
        section, item, _value = parameter
        # item is None after a reset or an import of all settings.
        if item == 'build_log_position' or item is None:
            self._schedule_refresh()

    def refresh(self):
        '''重新选择宿主；必要时搬动面板并重放当前状态。'''
        panel = self.panel
        if panel is None:
            return
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return

        kind = self._choose_host_kind(workspace)
        host = None
        if kind is not None:
            host = self._host_for_kind(kind, workspace)
        if host is None:
            # 欢迎页 / 演示层 / 无 buildable 文档 / 活动视图尚未就绪：
            # 按 hidden 渲染但不改 model 状态，恢复时原样重放。
            if panel.host is not None:
                panel.prepare_for_reparent()
                panel.unbind_host(panel.host)
            self.current_kind = None
            self.update_zoom_inset()
            return

        if host is panel.host:
            # 状态落地由 workspace_presenter.apply_build_log_state 负责，
            # 这里只同步高度预算，避免把动画降级成无动画重放。
            self.update_height_budget()
            self.update_zoom_inset()
            return

        panel.prepare_for_reparent()
        panel.bind_host(host)
        self.current_kind = kind
        self.update_height_budget()
        self.update_zoom_inset()
        # 搬家后焦点可能仍落在面板子树里；等重排完成再交还编辑器，
        # 不在 set_open 前后直接 grab_focus（会打断展开动画的手感）。
        GLib.idle_add(self._restore_editor_focus_if_needed)

    def _restore_editor_focus_if_needed(self):
        panel = self.panel
        if panel is None:
            return False
        view = panel.view
        root = view.get_root()
        if root is None:
            return False
        focus = root.get_focus()
        if focus is None:
            return False
        if focus is view or view.is_ancestor(focus):
            workspace = ServiceLocator.get_workspace()
            presenter = getattr(workspace, 'presenter', None)
            if presenter is not None:
                presenter.focus_active_document()
        return False

    def update_height_budget(self):
        panel = self.panel
        if panel is None or panel.host is None:
            return
        budget = compute_sheet_budget(panel.host.get_height())
        if budget == self._last_budget:
            return
        self._last_budget = budget
        panel.set_max_content_height(budget)

    def _on_preview_host_metrics_changed(self, *args):
        '''预览列宿主的高度/开合变化时，同步缩放胶囊的上移量。'''
        self.update_zoom_inset()

    def update_zoom_inset(self):
        '''把预览区右下角缩放胶囊顶到构建日志面板之上。

        只有面板当前挂在预览列宿主上时才需要避让；其它宿主/隐藏态恢复
        到默认贴底位置。高度来自 BottomSheet 的公开属性，展开动画期间
        直接跟最终高度对齐，不与弹簧进度逐帧同步。
        '''
        preview_panel = getattr(self.main_window, 'preview_panel', None)
        set_inset = getattr(preview_panel, 'set_zoom_controls_bottom_inset', None)
        if set_inset is None:
            return
        inset = 0
        host = self.main_window.build_log_preview_host
        panel = self.panel
        if panel is not None and panel.host is host and panel.build_log is not None:
            state = panel.build_log.get_state()
            if state == 'expanded':
                inset = host.get_sheet_height()
            elif state == 'peek':
                inset = host.get_bottom_bar_height()
        set_inset(max(0, int(inset)))
