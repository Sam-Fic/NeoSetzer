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
from gi.repository import Gtk, Adw

from setzer.app.ui_zoom import UIZoomManager


import setzer.widgets.filechooser_button.filechooser_button as filechooser_button
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import animation_prefs


class IncludeLaTeXFileView(DialogView):

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)

        # 宽度 S 档 400（docs/ui-guidelines.md §6.5）。选择器：固定设计
        # 尺寸，不可拖拽。
        self.set_content_width(UIZoomManager.scale_px(400))
        self.set_can_focus(False)
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Include LaTeX File')))
        self.topbox.set_size_request(UIZoomManager.scale_px(400), -1)

        self.cancel_button = Gtk.Button.new_with_mnemonic(_('_Cancel'))
        self.cancel_button.set_can_focus(True)
        self.headerbar.pack_start(self.cancel_button)

        self.include_button = Gtk.Button.new_with_mnemonic(_('_Include'))
        self.include_button.set_can_focus(True)
        self.include_button.add_css_class('suggested-action')
        self.headerbar.pack_end(self.include_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.set_default_widget(self.include_button)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content.set_vexpand(True)
        self.content.set_margin_start(UIZoomManager.scale_px(12))
        self.content.set_margin_end(UIZoomManager.scale_px(12))
        self.topbox.append(self.content)

        label = Gtk.Label(label=_('LaTeX file to include'))
        label.set_xalign(0)
        # 3px：标题与紧邻控件的下间隙（比 4px 档略紧的光学值，§2.2）。
        label.set_margin_bottom(UIZoomManager.scale_px(3))
        label.set_margin_top(UIZoomManager.scale_px(18))
        self.content.append(label)
        self.file_chooser_button = filechooser_button.FilechooserButton(self.main_window)
        self.file_chooser_button.set_title(_('Select a LaTeX File'))
        self.content.append(self.file_chooser_button.view)

        label = Gtk.Label(label=_('Type of path to included file'))
        label.set_xalign(0)
        # 3px：标题与紧邻控件的下间隙（比 4px 档略紧的光学值，§2.2）。
        label.set_margin_bottom(UIZoomManager.scale_px(3))
        label.set_margin_top(UIZoomManager.scale_px(18))
        self.content.append(label)

        # 路径类型切换用 Adw.ToggleGroup 分段控件（docs/ui-guidelines.md 分段控件
        # 规则，先例：include_bibtex_file）。档位 name 与 presenter 的
        # current_values['pathtype'] 一致（rel / abs）。
        self.pathtype_switcher = Adw.ToggleGroup()

        self.pathtype_info_button = Gtk.ToggleButton()
        self.pathtype_info_button.set_child(Gtk.Image(icon_name='dialog-information-symbolic'))
        self.pathtype_info_button.add_css_class('circular')
        self.pathtype_info_button.add_css_class('flat')
        # 说明显示开关：按下态表达说明可见。此前 tooltip/LABEL 全缺——纯图标
        # 按钮读屏无声（§4.3）；tooltip 与无障碍名复用同一文案。
        self.pathtype_info_button.set_tooltip_text(_('Path Type Explanation'))
        self.pathtype_info_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Path Type Explanation')])

        box = Gtk.CenterBox()
        box.set_orientation(Gtk.Orientation.HORIZONTAL)
        box.set_start_widget(self.pathtype_switcher)
        box.set_end_widget(self.pathtype_info_button)
        box.set_margin_bottom(UIZoomManager.scale_px(18))
        self.content.append(box)

        self.description_revealer = Gtk.Revealer()
        # 显式登记 Revealer 的默认过渡（SLIDE_DOWN/250ms），使其跟随「减弱动画」。
        animation_prefs.set_transition(
            self.description_revealer, Gtk.RevealerTransitionType.SLIDE_DOWN, 250)
        description = Gtk.Label()
        description.set_wrap(True)
        description.set_markup(_('<b>Relative Path:</b> Set the path relative to the main document. This is useful when the included file is in the same folder as the main document and you want to move around both of them together.') + ' (' + _('recommended') + ')\n\n' + _('<b>Absolute Path:</b> Specify the absolute location of the included file in your filesystem'))
        description.set_xalign(0)
        description.set_margin_bottom(UIZoomManager.scale_px(18))
        self.description_revealer.set_child(description)
        self.content.append(self.description_revealer)


