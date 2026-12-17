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
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, Gio

from setzer.app.ui_zoom import UIZoomManager


from setzer.dialogs.helpers.dialog_viewgtk import DialogView


class DocumentWizardView(DialogView):

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)

        # 内容自然高度会把对话框压得很矮（如文档类页），这里用
        # content_width/height 给出一个舒适的初始/最小尺寸。注意这只设定
        # 下限：Adw.Dialog 天生不可拖拽（adw-dialog.c 内部对窗口
        # gtk_window_set_resizable(FALSE)），宽高即设计尺寸；各页面内部继续
        # 靠 Clamp、BreakpointBin 和滚动容器自适应内容变化。
        # 宽度 840 为 §6.5 档位外特例：锚定 document_class 页的并排布局算术
        # （WIDE 760 + 向导 chrome）。
        self.set_content_width(UIZoomManager.scale_px(840))
        self.set_content_height(UIZoomManager.scale_px(900))
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        self.center_box = Gtk.CenterBox()
        self.center_box.set_orientation(Gtk.Orientation.HORIZONTAL)
        # Fill the topbox vertically so the page_stack (and therefore the
        # ScrolledWindow inside each page) gets the dialog's full content
        # height to scroll within, instead of only the natural height of
        # the visible page.
        self.center_box.set_vexpand(True)
        self.pages = list()

        self.title_widget = Adw.WindowTitle(title=_('New Document'))

        self.cancel_button = Gtk.Button.new_with_mnemonic(_('_Cancel'))

        # Back 降级为 flat 图标按钮（docs/ui-guidelines.md 规则#2：中间页
        # 文字按钮最多 Cancel + 主确认 2 个，次要操作用图标 + tooltip）。
        self.back_button = Gtk.Button()
        self.back_button.set_icon_name('go-previous-symbolic')
        self.back_button.add_css_class('flat')
        self.back_button.set_tooltip_text(_('Go to the Previous Wizard Page'))
        self.back_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Go to the Previous Wizard Page')])

        # 使用 Gio.Menu + Gtk.PopoverMenu，与汉堡菜单使用同样的组件。
        self.template_actions_button = Gtk.MenuButton()
        self.template_actions_button.set_icon_name('view-more-symbolic')
        # 这里的动作只与向导自身的设置预设有关，不叫“模板”——模板是
        # Templates 文件夹里的 .tex 文件（菜单的 “New Document from Template…”）。
        self.template_actions_button.set_tooltip_text(_('Preset Actions'))
        self.template_actions_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Preset Actions')])
        self._wizard_actions = Gio.SimpleActionGroup()
        self.template_actions_button.insert_action_group(
            'wizard', self._wizard_actions)
        template_menu_model = Gio.Menu()
        template_menu_model.append(
            _('Save as _Preset'), 'wizard.save-as-preset')
        self.template_actions_button.set_menu_model(template_menu_model)

        self.next_button = Gtk.Button.new_with_mnemonic(_('_Next'))
        self.next_button.add_css_class('suggested-action')

        self.create_button = Gtk.Button.new_with_mnemonic(_('_Create'))
        self.create_button.add_css_class('suggested-action')

        self.headerbar.set_title_widget(self.title_widget)
        self.headerbar.pack_start(self.cancel_button)
        self.headerbar.pack_start(self.back_button)
        self.headerbar.pack_start(self.template_actions_button)
        self.headerbar.pack_end(self.create_button)
        self.headerbar.pack_end(self.next_button)

        self.page_stack = Gtk.Stack()
        # Let each page use its own natural height instead of being stretched
        # to the tallest page (which left a large blank area on short pages like
        # the document-class chooser).
        self.page_stack.set_vhomogeneous(False)
        # Fill the dialog's content area so a long page (e.g. the Packages
        # list on General settings) can scroll inside its ScrolledWindow
        # instead of overflowing past the dialog.
        self.page_stack.set_vexpand(True)
        self.center_box.set_center_widget(self.page_stack)
        self.topbox.append(self.center_box)


