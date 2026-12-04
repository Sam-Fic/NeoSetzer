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

from setzer.app.service_locator import ServiceLocator


class PreviewPanelController(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()
        self.view = self.main_window.preview_panel

        # Pass-12: 按钮回到 preview_panel 内嵌工具栏（与左侧栏一致）。
        self.view.zoom_in_button.connect('clicked', self.on_zoom_in_button_clicked)
        self.view.zoom_out_button.connect('clicked', self.on_zoom_out_button_clicked)

        # 主题重着色与外部查看器已移到预览区右键菜单（win.preview-recolor /
        # win.preview-open-external-viewer），这里不再持有工具栏按钮。
        self.view.magnifier_toggle.connect('toggled', self.on_magnifier_toggle_toggled)
        self.view.area_select_toggle.connect('toggled', self.on_area_select_toggle_toggled)
        # 弹出为独立窗口。guard 在 workspace.pop_out_preview 内（已弹出 / 无文档时 no-op）。
        # 收回方式：关闭独立窗口（close-request → workspace.pop_in_preview）。
        self.view.detach_button.connect('clicked', self.on_detach_button_clicked)

    def on_detach_button_clicked(self, button):
        self.workspace.pop_out_preview()

    def on_zoom_in_button_clicked(self, button):
        # 片段模式下同一个 zoom+ 作用于片段图，路由在 presenter 里。
        self.view.presenter.zoom_in()

    def on_zoom_out_button_clicked(self, button):
        self.view.presenter.zoom_out()

    def on_magnifier_toggle_toggled(self, toggle_button, parameter=None):
        use_magnifier = toggle_button.get_active()
        if ServiceLocator.get_settings().get_value('preferences', 'use_magnifier') != use_magnifier:
            ServiceLocator.get_settings().set_value('preferences', 'use_magnifier', use_magnifier)

    def on_area_select_toggle_toggled(self, toggle_button, parameter=None):
        document = self.workspace.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        if preview is None or getattr(preview, 'is_typst_preview', False):
            return
        preview.set_area_select_mode(toggle_button.get_active())


