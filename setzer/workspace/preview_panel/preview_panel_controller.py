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
from gi.repository import Gdk, Gtk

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
        # 全窗口预览演示（编辑器整列收起）。presenter 程序化同步 active 时
        # 打 _setzer_syncing 标，避免回写成一次用户切换。
        self.view.presentation_button.connect(
            'toggled', self.on_presentation_button_toggled)

        # 预览视图的 CAPTURE 键控制器只在焦点位于 PDF 视图子树内时收到事件；
        # 焦点在工具栏、侧栏或编辑器时 Esc 到不了它。框选工具或放大镜激活时
        # 在窗口冒泡阶段兜底，确保任意焦点下按 Esc 都能取消激活该工具。
        self._key_controller = Gtk.EventControllerKey()
        self._key_controller.connect('key-pressed', self.on_key_pressed)
        self.main_window.add_controller(self._key_controller)

    def on_key_pressed(self, controller, keyval, keycode, state):
        if keyval != Gdk.KEY_Escape:
            return False
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        # 可见弹窗优先由自身 / DialogEscapeController 关闭。
        get_visible_dialog = getattr(self.main_window, 'get_visible_dialog', None)
        if callable(get_visible_dialog) and get_visible_dialog() is not None:
            return False
        document = self.workspace.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        if getattr(preview, 'area_select_mode', False):
            preview_controller = getattr(preview, 'controller', None)
            if preview_controller is not None:
                return bool(preview_controller.on_key_pressed(
                    controller, keyval, keycode, state))
            preview.set_area_select_mode(False)
            return True
        settings = self.workspace.settings
        if settings.get_value('preferences', 'use_magnifier'):
            settings.set_value('preferences', 'use_magnifier', False)
            return True
        return False

    def on_detach_button_clicked(self, button):
        self.workspace.pop_out_preview()

    def on_presentation_button_toggled(self, button):
        if getattr(button, '_setzer_syncing', False):
            return
        if self.workspace.is_preview_popped_out():
            # 独立窗口：只请求该顶层窗口的系统全屏。fullscreened 属性由 WM
            # 异步更新，不能在这里按 is_fullscreen() 立即把按钮拨回。
            self.workspace.set_preview_fullscreen(button.get_active())
            return
        self.workspace.set_preview_presentation(button.get_active())
        # 前置条件不满足时 workspace 会拒绝进入；把按钮视觉状态拨回。
        if button.get_active() and not self.workspace.is_preview_presentation():
            presenter = getattr(self.view, 'presenter', None)
            if presenter is not None:
                presenter._sync_presentation_state(False)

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


