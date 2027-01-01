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
from gi.repository import Gtk, GLib, Adw, Gio

from setzer.helpers import toast
from setzer.helpers import file_dialog_folder
from setzer.helpers.file_load_failure import (
    LOAD_FAILURE_UNREADABLE, describe_file_load_failure)
from setzer.helpers.flatpak_access import (
    is_loose_flatpak_document, missing_project_files)
from setzer.widgets.search_highlight import escape_markup


class OpenDocumentDialog(object):

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.view = None

    def run(self):
        self.setup()
        self.view.open_multiple(self.main_window, None, self.dialog_process_response)

    def setup(self):
        self.view = Gtk.FileDialog()
        self.view.set_modal(True)
        self.view.set_title(_('Open'))

        latex_filter = Gtk.FileFilter()
        latex_filter.add_pattern('*.tex')
        latex_filter.add_pattern('*.bib')
        latex_filter.add_pattern('*.cls')
        latex_filter.add_pattern('*.sty')
        latex_filter.add_pattern('*.typ')
        latex_filter.set_name(_('LaTeX, BibTeX and Typst files'))

        all_filter = Gtk.FileFilter()
        all_filter.add_pattern('*')
        all_filter.set_name(_('All files'))

        filters_model = Gio.ListStore.new(Gtk.FileFilter)
        filters_model.append(latex_filter)
        filters_model.append(all_filter)
        self.view.set_filters(filters_model)

        # 初始目录优先用「上次文件对话框用过的文件夹」；没有记录时回退到
        # 活动文档所在目录（旧行为）。
        last_folder = file_dialog_folder.get_last_folder()
        if last_folder is not None:
            self.view.set_initial_folder(Gio.File.new_for_path(last_folder))
        else:
            active_document = self.workspace.get_active_document()
            if active_document is not None and active_document.get_filename() is not None:
                self.view.set_initial_folder(Gio.File.new_for_path(active_document.get_dirname()))
        self.view.set_default_filter(latex_filter)

    def dialog_process_response(self, dialog, result):
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            # 用户取消了对话框。
            return

        if files is None:
            return

        # 收集所有路径，显示 spinner 后延迟约一帧（16ms）批量打开，
        # 让 spinner 先画出第一帧再执行重操作（读盘 + 创建 GTK 组件）。
        paths = []
        for file in files:
            path = file.get_path()
            if path:
                paths.append(path)

        if not paths:
            return

        # 记住本次选中的文件夹，供下次打开文件对话框时作为初始目录。
        file_dialog_folder.remember_last_folder(paths[0])

        if hasattr(self.main_window, 'show_loading_spinner'):
            self.main_window.show_loading_spinner()
            GLib.timeout_add(16, self._do_open_files, paths)
        else:
            self._do_open_files(paths)

    def _do_open_files(self, paths):
        '''timeout 回调：spinner 渲染后批量打开文件。

        逐个文件独立处理（workspace.open_files_from_user 内部负责），单个
        文件失败（已不存在、权限、损坏等）不中断其余文件的打开。收集失败
        列表，操作完成后统一提示。
        '''
        failed_files = self.workspace.open_files_from_user(paths)
        if failed_files:
            self._show_open_errors(failed_files)
        elif len(paths) == 1:
            self._maybe_show_folder_access_hint()
        return False

    def _maybe_show_folder_access_hint(self):
        '''Flatpak 单文件授权且引用了当前不可见的项目文件时，就地给出授权入口。'''
        document = self.workspace.get_active_document()
        if document is None or document.get_filename() is None:
            return
        filename = document.get_filename()
        if not is_loose_flatpak_document(
                filename, getattr(self.workspace, 'project_directories', ())):
            return
        if not missing_project_files(filename):
            return
        toast.show(
            _('This document refers to files NeoSetzer cannot read. If they '
              'are in the same folder, open the folder to give access.'),
            timeout=8, key='flatpak-folder-access:' + filename,
            overlay=self.main_window.toast_overlay,
            button_label=_('Open a Folder…'),
            on_button_clicked=lambda: self.main_window.activate_action(
                'win.open-folder-for-access', None))

    def _show_open_errors(self, failed_files):
        '''批量打开失败时用一条 toast 说明哪些文件未能打开、原因是什么。'''
        from setzer.app.service_locator import ServiceLocator
        main_window = ServiceLocator.get_main_window()
        if main_window is None or not hasattr(main_window, 'toast_overlay'):
            return
        if len(failed_files) == 1:
            path, failure = failed_files[0]
            reason = failure.get('reason') if failure else None
            # 单个文件给完整路径：批量里可能选中同名文件，只给文件名
            # 分不清是哪一个。
            message = describe_file_load_failure(
                path, reason, failure.get('error') if failure else None,
                full_path=True)
        else:
            missing = sum(
                1 for path, failure in failed_files
                if failure is None
                or failure.get('reason') != LOAD_FAILURE_UNREADABLE)
            unreadable = len(failed_files) - missing
            if unreadable and missing:
                message = _('Could not open {count} files: '
                            '{missing} no longer exist, {unreadable} unreadable').format(
                    count=len(failed_files), missing=missing,
                    unreadable=unreadable)
            elif unreadable:
                message = _('Could not open {count} files: permission denied '
                            'or unreadable').format(count=len(failed_files))
            else:
                message = _('Could not open {count} files: they no longer exist').format(
                    count=len(failed_files))
        toast = Adw.Toast.new(escape_markup(message))
        toast.set_timeout(8)
        main_window.toast_overlay.add_toast(toast)


