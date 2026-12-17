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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw

from setzer.app.ui_zoom import UIZoomManager

from setzer.dialogs.helpers.dialog_viewgtk import DialogView


class DocumentPropertiesView(DialogView):

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)

        indent_labels = [
            _('Follow global default'),
            _('Spaces'),
            _('Tabs'),
        ]

        tab_width_labels = [
            _('Follow global default'),
            '2',
            '4',
            '8',
        ]

        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）：与 clamp 默认上限重合。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Document Properties')))
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        self.close_button = Gtk.Button.new_with_mnemonic(_('_Cancel'))
        self.headerbar.pack_start(self.close_button)

        self.apply_button = Gtk.Button.new_with_mnemonic(_('_Apply'))
        self.apply_button.add_css_class('suggested-action')
        self.headerbar.pack_end(self.apply_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.set_default_widget(self.apply_button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        # --- Build System group ---
        build_group = Adw.PreferencesGroup()
        build_group.set_title(_('Build System'))

        # Interpreter row：只读显示当前生效引擎与来源。每文档的切换入口
        # 统一放在快捷栏「更多 ▸ Document」，这里不再放第二个下拉，避免同一份
        # 选择有两处入口、两边状态还会漂移。
        self.row_interpreter = Adw.ActionRow()
        self.row_interpreter.set_title(_('LaTeX Interpreter'))
        build_group.add(self.row_interpreter)

        # 仅当这条文档的 `% !TEX program` 注释真的顶掉了用户选的引擎、且
        # PhiTeX 可用又确实能解决冲突时才由控制器显示（见 _sync_magic_hint）。
        # 默认隐藏：常驻的说明文字会被当成界面装饰跳过。
        # 组级说明走 description（见 preferences 页同款处理）：裸标签加进组会
        # 被当成列表行、套上卡片背景。
        self.build_group = build_group

        # Override build options row
        override_row = Adw.SwitchRow()
        override_row.set_title(_('Override Build Options'))
        self.switch_override_build = override_row
        build_group.add(override_row)

        # Auto build row
        auto_build_row = Adw.SwitchRow()
        auto_build_row.set_title(_('Auto Build'))
        self.switch_auto_build = auto_build_row
        build_group.add(auto_build_row)

        # Use latexmk row
        latexmk_row = Adw.SwitchRow()
        latexmk_row.set_title(_('Use latexmk'))
        latexmk_row.set_subtitle(_('Use latexmk instead of running the engine directly'))
        self.switch_use_latexmk = latexmk_row
        build_group.add(latexmk_row)

        # Cleanup row
        cleanup_row = Adw.SwitchRow()
        cleanup_row.set_title(_('Cleanup Build Files'))
        cleanup_row.set_subtitle(_('Automatically remove auxiliary files after building'))
        self.switch_cleanup = cleanup_row
        build_group.add(cleanup_row)

        project_configuration_row = Adw.ActionRow()
        project_configuration_row.set_title(_('Project Build Configuration'))
        project_configuration_row.set_subtitle(
            _('Configure shared settings in .neosetzer/build.json'))
        self.project_configuration_button = Gtk.Button.new_with_mnemonic(
            _('_Configure'))
        # 行内后缀按钮：保持默认的 raised 外观，仅约束垂直居中以避免
        # Adw.ActionRow 后缀空间把按钮撑成过高的胶囊（valign 默认是 FILL）。
        self.project_configuration_button.set_valign(Gtk.Align.CENTER)
        project_configuration_row.add_suffix(self.project_configuration_button)
        project_configuration_row.set_activatable_widget(
            self.project_configuration_button)
        build_group.add(project_configuration_row)

        content.append(build_group)

        # --- Editor group ---
        editor_group = Adw.PreferencesGroup()
        editor_group.set_title(_('Editor'))

        # Indent mode row
        indent_row = Adw.ComboRow()
        indent_row.set_title(_('Indent mode'))
        indent_model = Gtk.StringList.new(indent_labels)
        indent_row.set_model(indent_model)
        self.combo_indent_mode = indent_row
        editor_group.add(indent_row)

        # Tab width row
        tab_width_row = Adw.ComboRow()
        tab_width_row.set_title(_('Tab width'))
        tab_width_row.set_subtitle(_('Number of spaces per indent level'))
        tab_width_model = Gtk.StringList.new(tab_width_labels)
        tab_width_row.set_model(tab_width_model)
        self.combo_tab_width = tab_width_row
        editor_group.add(tab_width_row)

        # Line ending row：文件属性而非偏好，所以不给 "Follow global default"，
        # 也不写进 DocumentSettings。subtitle 由控制器按实际构成填写。
        line_ending_row = Adw.ComboRow()
        line_ending_row.set_title(_('Line Ending'))
        line_ending_row.set_model(Gtk.StringList.new([
            _('LF (Unix)'),
            _('CRLF (Windows)'),
            _('CR (classic Mac)'),
        ]))
        self.combo_line_ending = line_ending_row
        editor_group.add(line_ending_row)

        content.append(editor_group)

        self.topbox.append(content)
