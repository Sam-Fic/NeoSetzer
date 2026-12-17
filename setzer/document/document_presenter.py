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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import Gtk, GtkSource, GLib

import os
import sys

from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.settings.document_settings import DocumentSettings


class DocumentPresenter(object):
    ''' Mediator between document and view. '''
    
    def __init__(self, document, document_view):
        self.document = document
        self.view = document_view
        self.settings = ServiceLocator.get_settings()

        # 行号由自绘 Gutter（DrawingArea）负责，原生左 gutter 必须始终隐藏。
        # 这里一次性设好即可：GtkSource.Gutter 对象在 View 构造后立即可用
        # （实测 new_with_buffer 后 get_gutter(LEFT) 即非 None），且全工程没有
        # 其它地方会重新打开它（自绘 gutter 自己读 show_line_numbers 设置并
        # 响应偏好变更，见 gutter.py:314-318）。
        # 旧实现把它挂在 'map' 信号上，而 Adw.TabView 每次切页都会 unmap/map，
        # 于是每次切标签都重设 show_line_numbers 并 set_visible(False)，触发
        # GtkSourceView 重排，与自绘 gutter 的首帧竞态，表现为切标签时行号列
        # 闪一下。
        self.view.source_view.props.show_line_numbers = False
        native_gutter = self.view.source_view.get_gutter(Gtk.TextWindowType.LEFT)
        if native_gutter is not None:
            native_gutter.set_visible(False)
        self.view.source_view.set_insert_spaces_instead_of_tabs(
            DocumentSettings.get_effective_value(self.document, self.settings, 'spaces_instead_of_tabs'))
        self.view.source_view.set_tab_width(
            DocumentSettings.get_effective_value(self.document, self.settings, 'tab_width'))
        self.view.source_view.set_highlight_current_line(self.settings.get_value('preferences', 'highlight_current_line'))
        self.view.source_view.set_show_right_margin(self.settings.get_value('preferences', 'show_right_margin'))
        self.view.source_view.set_right_margin_position(self.settings.get_value('preferences', 'right_margin_position'))
        self._apply_space_drawer_settings()
        self.document.source_buffer.set_highlight_matching_brackets(self.settings.get_value('preferences', 'highlight_matching_brackets'))
        self.document.source_buffer.set_max_undo_levels(self.settings.get_value('preferences', 'max_undo_levels'))
        if self.settings.get_value('preferences', 'enable_line_wrapping'):
            self.view.source_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        else:
            self.view.source_view.set_wrap_mode(Gtk.WrapMode.NONE)
        # 行距均分到行上方和下方，使文本在行 slot 中竖直居中。
        # 原先全部放在 below（pixels_below_lines），文本贴着 slot 顶部、
        # 下方留大片空白，视觉上行号和文本都"偏上"未居中。均分后
        # 文本居中，gutter 行号（对齐文本顶部）也随之居中。
        # 副作用：pixels_above_lines > 0 后，get_iter_location().y（文本区
        # 顶部）与 get_line_yrange().y（slot 顶部）不再相同，gutter 的
        # 当前行高亮必须用 get_line_yrange().y 作顶——见 gutter.draw_line_number。
        line_spacing = self.settings.get_value('preferences', 'line_spacing')
        self._apply_line_spacing(line_spacing)

        self.settings.connect('settings_changed', self.on_settings_changed)
        self.document.connect('document_settings_changed', self.on_document_settings_changed)
        self.document.connect(
            'content_availability_changed', self.on_content_availability_changed)
        self.view.unavailable_retry_button.connect(
            'clicked', self.on_retry_content_clicked)
        self.view.unavailable_locate_button.connect(
            'clicked', self.on_locate_content_clicked)
        # 构造期间懒加载尚未开始；仍按当前状态同步一次，兼容测试/恢复路径
        # 在 presenter 建立前已标记不可用的情况。
        self.view.set_content_unavailable(
            getattr(document, '_content_unavailable', False) is True,
            document.filename)

    def on_content_availability_changed(self, document, unavailable):
        self.view.set_content_unavailable(unavailable, document.filename)

    def on_retry_content_clicked(self, button):
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            workspace._loading_start()
        try:
            loaded = self.document.retry_load_content()
        finally:
            if workspace is not None:
                workspace._loading_finish()
        if not loaded:
            # 状态页保持可见；更新完整路径 tooltip，并给失败一个非模态反馈。
            self.view.set_content_unavailable(True, self.document.filename)
            from setzer.helpers import toast as toast_helpers
            toast_helpers.show(
                _('The file is still unavailable'),
                timeout=5, key='document_retry_failed')

    def on_locate_content_clicked(self, button):
        '''让用户把失效会话条目指向移动后的文件；不经过 Save As，也不写空正文。'''
        from gi.repository import Gio
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Locate Document'))
        initial_folder = None
        if self.document.filename:
            candidate = os.path.dirname(self.document.filename)
            if candidate and os.path.isdir(candidate):
                initial_folder = Gio.File.new_for_path(candidate)
        if initial_folder is not None:
            dialog.set_initial_folder(initial_folder)
        dialog.open(
            ServiceLocator.get_main_window(), None,
            self._on_locate_content_selected)

    def _on_locate_content_selected(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is None:
            return
        filename = file.get_path()
        if not filename or not os.path.isfile(filename):
            from setzer.helpers import toast as toast_helpers
            toast_helpers.show(
                _('The selected file could not be opened'),
                timeout=5, key='document_locate_invalid')
            return
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            duplicate = workspace.get_document_by_filename(filename)
            if duplicate is not None and duplicate is not self.document:
                workspace.set_active_document(duplicate)
                workspace.actions.close_document(self.document)
                return
            workspace._loading_start()
        try:
            try:
                # 先读新路径，成功后才提交身份；失败时旧路径和错误页仍保留。
                loaded = self.document.relocate_and_load(filename)
            except OSError as error:
                print('NeoSetzer: could not locate document {}: {}'.format(
                    filename, error), file=sys.stderr)
                loaded = False
            if loaded:
                # 新路径对应另一份文档状态；add_document 时加载的是旧路径
                # 状态，定位成功后需要按新哈希重新读取。
                DocumentSettings.load_document_state(self.document)
                if workspace is not None:
                    workspace.update_recently_opened_document(filename)
                    workspace.schedule_persistence()
            else:
                self.view.set_content_unavailable(True, self.document.filename)
        finally:
            if workspace is not None:
                workspace._loading_finish()

    def _apply_space_drawer_settings(self):
        '''根据 show_line_endings / show_whitespace 设置 SpaceDrawer。

        GtkSourceView 5 通过 SpaceDrawer 控制可见字符：
        - SpaceTypeFlags.SPACE (1): 空格显示为 ·
        - SpaceTypeFlags.TAB (2): Tab 显示为 →
        - SpaceTypeFlags.NEWLINE (4): 行尾显示为 ¶
        SpaceLocationFlags.ALL (7) = LEADING | INSIDE_TEXT | TRAILING。

        注意：必须调用 set_enable_matrix(True) 才会实际绘制。仅设置
        types_for_locations 而 enable_matrix 保持默认 False 时不生效
        （参考 gnome-builder 的 on_draw_spaces_changed 实现）。
        '''
        sd = self.view.source_view.get_space_drawer()
        show_line_endings = self.settings.get_value('preferences', 'show_line_endings')
        show_whitespace = self.settings.get_value('preferences', 'show_whitespace')
        types = 0
        if show_line_endings:
            types |= GtkSource.SpaceTypeFlags.NEWLINE
        if show_whitespace:
            types |= GtkSource.SpaceTypeFlags.SPACE | GtkSource.SpaceTypeFlags.TAB
        sd.set_enable_matrix(types != 0)
        sd.set_types_for_locations(GtkSource.SpaceLocationFlags.ALL, types)

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if (section, item) == ('preferences', 'spaces_instead_of_tabs'):
            self.view.source_view.set_insert_spaces_instead_of_tabs(value)
        if (section, item) == ('preferences', 'tab_width'):
            self.view.source_view.set_tab_width(value)
        if (section, item) == ('preferences', 'highlight_current_line'):
            self.view.source_view.set_highlight_current_line(value)
        if (section, item) == ('preferences', 'show_right_margin'):
            self.view.source_view.set_show_right_margin(value)
        if (section, item) == ('preferences', 'right_margin_position'):
            self.view.source_view.set_right_margin_position(value)
        if (section, item) in (('preferences', 'show_line_endings'), ('preferences', 'show_whitespace')):
            self._apply_space_drawer_settings()
        if (section, item) == ('preferences', 'highlight_matching_brackets'):
            self.document.source_buffer.set_highlight_matching_brackets(value)
        if (section, item) == ('preferences', 'max_undo_levels'):
            self.document.source_buffer.set_max_undo_levels(value)
        if (section, item) == ('preferences', 'enable_line_wrapping'):
            if value == True:
                self.view.source_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            else:
                self.view.source_view.set_wrap_mode(Gtk.WrapMode.NONE)
        if (section, item) == ('preferences', 'line_spacing'):
            self._apply_line_spacing(value)

    def _apply_line_spacing(self, line_spacing):
        # 行距均分到行上方/下方使文本在 slot 中竖直居中；pixels_inside_wrap
        # 设为完整 line_spacing，使自动换行的续行间距 = 段落间间距（below+above
        # = line_spacing），视觉上行高一致。不设则续行紧贴（默认 0）。
        # 偏好值语义是 100% 下的像素增量，随 UI 有效倍率换算，避免大字号下行距过紧。
        scaled = max(0, int(UIZoomManager.scale_px(line_spacing)))
        self.view.source_view.set_pixels_above_lines(scaled // 2)
        self.view.source_view.set_pixels_below_lines(scaled - scaled // 2)
        self.view.source_view.set_pixels_inside_wrap(scaled)

    def on_document_settings_changed(self, document, parameter):
        preference_key, value = parameter
        if preference_key == 'spaces_instead_of_tabs':
            effective = DocumentSettings.get_effective_value(
                self.document, self.settings, 'spaces_instead_of_tabs')
            self.view.source_view.set_insert_spaces_instead_of_tabs(effective)
        if preference_key == 'tab_width':
            effective = DocumentSettings.get_effective_value(
                self.document, self.settings, 'tab_width')
            self.view.source_view.set_tab_width(effective)
