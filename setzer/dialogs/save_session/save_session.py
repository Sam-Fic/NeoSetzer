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
from gi.repository import Gtk, Gio, GLib, Adw

import os.path

from setzer.app.service_locator import ServiceLocator


class SaveSessionDialog(object):

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace

    def run(self):
        untitled_documents = [
            document for document in self.workspace.open_documents
            if document.get_filename() is None]
        if untitled_documents:
            self._ask_about_untitled_documents(untitled_documents)
            return
        self._choose_workspace_file()

    def _ask_about_untitled_documents(self, documents):
        count = len(documents)
        body = ngettext(
            '{count} untitled document is not included in a workspace file.',
            '{count} untitled documents are not included in a workspace file.',
            count).format(count=count)
        body += ' ' + _('Save them first if you want their contents to travel '
                        'with the workspace.')
        dialog = Adw.AlertDialog(
            heading=_('Save Workspace Without Untitled Documents?'),
            body=body)
        # Adw.AlertDialog stacks responses in reverse add order: add the
        # lowest-priority response first so the recommended "Save Documents
        # First" appears on top and Cancel stays last at the bottom.
        dialog.add_response('cancel', _('_Cancel'))
        dialog.add_response('continue', _('_Continue Without Them'))
        dialog.add_response('save_documents', _('_Save Documents First'))
        dialog.set_response_appearance(
            'save_documents', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('save_documents')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None,
            lambda alert, result: self._on_untitled_response(
                alert, result, documents))

    def _on_untitled_response(self, dialog, result, documents):
        try:
            response = dialog.choose_finish(result)
        except GLib.Error:
            return
        if response == 'save_documents':
            self._save_untitled_then_choose(documents)
        elif response == 'continue':
            self._choose_workspace_file()

    def _save_untitled_then_choose(self, documents):
        '''Save each untitled draft through the normal Save As flow, then
        continue to the workspace file chooser. A cancel/failure aborts the
        workspace export instead of silently leaving drafts behind.'''
        from setzer.dialogs.dialog_locator import DialogLocator
        queue = list(documents)

        def save_next():
            while queue:
                document = queue.pop(0)
                if (document not in self.workspace.open_documents
                        or document.get_filename() is not None):
                    continue
                self.workspace.set_active_document(document)
                context = {'_track_save_result': True}
                DialogLocator.get_dialog('save_document').run(
                    document, after_one, context)
                return
            self._choose_workspace_file()

        def after_one(save_result):
            if not save_result or not save_result.get('save_success'):
                if save_result and not save_result.get('save_cancelled'):
                    self._show_toast(
                        _('Workspace was not saved because a document could '
                          'not be saved'))
                return
            save_next()

        save_next()

    def _choose_workspace_file(self):
        self.setup()
        self.view.save(self.main_window, None, self.dialog_process_response)

    def setup(self):
        self.view = Gtk.FileDialog()
        self.view.set_modal(True)
        self.view.set_title(_('Save Workspace As'))

        # 与 OpenSessionDialog 一致的 .stzs 过滤器，避免用户误存为其他扩展名
        # 导致下次打开时找不到文件。
        file_filter = Gtk.FileFilter()
        file_filter.add_pattern('*.stzs')
        file_filter.set_name(_('NeoSetzer Workspace'))
        self.view.set_default_filter(file_filter)

        if self.workspace.session_file_opened != None:
            self.view.set_initial_folder(Gio.File.new_for_path(os.path.dirname(self.workspace.session_file_opened)))
            self.view.set_initial_name(os.path.basename(self.workspace.session_file_opened))
        else:
            document = self.workspace.get_root_or_active_latex_document()
            # 默认文件名：取根/活动文档基名 + .stzs（如 report.tex → report.stzs）。
            # 不用原默认 '.stzs'——点开头在 Linux 上是隐藏文件，用户在文件选择器
            # 中看不到，多次保存还会互相覆盖。无文档时退回 'workspace.stzs'。
            default_name = 'workspace.stzs'
            if document != None:
                pathname = document.get_filename()
                if pathname != None:
                    self.view.set_initial_folder(Gio.File.new_for_path(os.path.dirname(pathname)))
                    stem = os.path.splitext(os.path.basename(pathname))[0]
                    if stem and not stem.startswith('.'):
                        default_name = stem + '.stzs'
            self.view.set_initial_name(default_name)

    def dialog_process_response(self, dialog, result):
        try:
            file = dialog.save_finish(result)
        except Exception: pass
        else:
            if file != None:
                filename = file.get_path()
                # save_session 返回 False 表示写入失败（权限不足、磁盘满等）。
                # 原代码两层静默吞掉（workspace 的 except IOError: pass + 此处
                # except Exception: pass），用户完全无感知。现在失败时弹 toast。
                try:
                    success = self.workspace.save_session(filename)
                except Exception:
                    success = False
                if not success:
                    self._show_toast(_('Failed to save workspace'))

    def _show_toast(self, text):
        '''与 BuildWidget._show_toast 同模式：通过 main_window.toast_overlay 弹出
        短暂提示。toast_overlay 在 main_window 上常驻。'''
        main_window = ServiceLocator.get_main_window()
        if hasattr(main_window, 'toast_overlay'):
            toast = Adw.Toast.new(text)
            toast.set_timeout(3)
            main_window.toast_overlay.add_toast(toast)


