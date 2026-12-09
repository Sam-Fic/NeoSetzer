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
# along with this program. If not, see <https://www.gnu.org/licenses/>.


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gio, GLib, Adw

import os.path

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.path import ensure_save_extension, make_default_save_name


class SaveDocumentDialog(object):

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.document = None
        self.callback = None
        self.arguments = None
        self._context = None

    def save_named(self, document, callback=None, arguments=None):
        '''保存已有文件名的文档，并在编码不可表示时询问是否转 UTF-8。

        与 run() 一样，回调上下文按次绑定；失败时传入 save_success=False。
        '''
        context = {
            'document': document,
            'callback': callback,
            'arguments': arguments,
            'previous_filename': document.get_filename(),
        }
        can_encode = getattr(document, 'can_encode_with_current_encoding', None)
        if callable(can_encode) and not can_encode():
            self._ask_utf8_conversion(context)
            return
        if document.save_to_disk(show_toast=True):
            self._finish_save_context(context, True)
            return
        self._finish_save_context(context, False)

    def run(self, document, callback=None, arguments=None):
        # GTK 文件选择器是异步的，而本对话框是全局单例。每次调用都把完整
        # 上下文绑定到 response 回调，不能在响应时读取 self.document /
        # self.callback——期间用户可能已发起另一次 Save As。
        self.document = document
        self.callback = callback
        self.arguments = arguments
        self.setup()
        context = {
            'document': document,
            'callback': callback,
            'arguments': arguments,
            'previous_filename': document.get_filename(),
        }
        self._context = context
        self.view.save(
            self.main_window, None,
            lambda dialog, result: self.dialog_process_response(dialog, result, context))

    def setup(self):
        self.view = Gtk.FileDialog()
        self.view.set_modal(True)
        self.view.set_title(_('Save Document'))

        pathname = self.document.get_filename()
        if pathname != None:
            self.view.set_initial_name(os.path.basename(pathname))
            self.view.set_initial_folder(Gio.File.new_for_path(self.document.get_dirname()))
        else:
            # 不能只给 ".tex"：GTK 保存框会选中最后一个点之前的基名，纯扩展名
            # 没有基名可选，用户一打字就把 .tex 覆盖掉。
            self.view.set_initial_name(make_default_save_name(
                self.document.get_displayname(),
                self.document.get_document_type()))

    def dialog_process_response(self, dialog, result, context=None):
        # context 缺省只用于直接调用本方法的旧测试/旧调用；生产 run() 总是
        # 传入独立字典，避免单例字段被下一次保存覆盖。
        if context is None:
            context = {
                'document': self.document,
                'callback': self.callback,
                'arguments': self.arguments,
            }
        document = context['document']
        try:
            file = dialog.save_finish(result)
        except GLib.Error:
            # 用户取消了对话框（GTK 抛 GLib.Error with "Dismissed by user"）。
            self._finish_save_context(context, False, cancelled=True)
            return

        if file is None:
            self._finish_save_context(context, False, cancelled=True)
            return

        filename = ensure_save_extension(
            file.get_path(), document.get_document_type())
        document.set_filename(filename)
        if document.save_to_disk(show_toast=False):
            self.workspace.update_recently_opened_document(filename)
            self._finish_save_context(context, True)
            return

        can_encode = getattr(document, 'can_encode_with_current_encoding', None)
        if callable(can_encode) and not can_encode():
            self._ask_utf8_conversion(context)
            return

        # save_to_disk 返回 False，用带重试按钮的 toast 提示。本次操作已经
        # 失败，调用方不得继续关闭/退出/构建；重试是下一次独立保存。
        self._show_retry_toast(document)
        self._finish_save_context(context, False)

    def _finish_save_context(self, context, success, cancelled=False):
        arguments = context.get('arguments')
        track_result = (
            isinstance(arguments, dict)
            and arguments.get('_track_save_result') is True)
        if track_result:
            # 仅内部串行队列/关闭续接使用结果字段；旧回调的参数字典保持
            # 原样，避免改变 response/session_filename 等既有契约。
            arguments['save_success'] = success
            arguments['save_cancelled'] = cancelled
        if not success and cancelled:
            # Save As 选定新路径后又在编码确认中取消：新路径尚未写入，
            # 不应替换文档原来的文件名。文件选择器自身取消时两者相同。
            previous_filename = context.get('previous_filename')
            if context['document'].get_filename() != previous_filename:
                context['document'].set_filename(previous_filename)
        callback = context.get('callback')
        # 只清当前这一次调用；旧选择器晚返回时不能清掉新 run() 的上下文。
        if getattr(self, '_context', context) is context:
            self.document = None
            self.callback = None
            self.arguments = None
            self._context = None
        try:
            if callback is not None:
                callback(arguments)
        finally:
            if track_result:
                arguments.pop('save_success', None)
                arguments.pop('save_cancelled', None)
                # 这些字段只服务于标签关闭续接；remove/cancel 闭包捕获了
                # Document、Adw.TabPage 和 WorkspacePresenter。回调已同步
                # 执行完毕，不能让 arguments 或 GTK 响应闭包继续保留它们。
                arguments.pop('parameters', None)
                arguments.pop('remove', None)
                arguments.pop('cancel', None)
            # GTK/AlertDialog 的响应闭包可能继续持有 context；返回后把内部
            # 文档引用也清掉，避免单例之外再留下一条延迟引用链。
            context['document'] = None
            context['callback'] = None
            context['arguments'] = None

    def _ask_utf8_conversion(self, context):
        document = context['document']
        encoding = getattr(document, 'file_encoding', '')
        dialog = Adw.AlertDialog(
            heading=_('Convert this document to UTF-8?'),
            body=_('The text contains characters that cannot be saved with {encoding}. '
                   'The file has not been changed. Convert the file encoding to UTF-8? '
                   'If your LaTeX document declares a different input encoding, check '
                   'its inputenc package option as well.').format(encoding=encoding))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('convert', _('Convert and Save'))
        dialog.set_response_appearance('convert', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None,
            lambda alert, result: self._on_utf8_conversion_response(
                alert, result, context))

    def _on_utf8_conversion_response(self, dialog, result, context):
        try:
            response_id = dialog.choose_finish(result)
        except GLib.Error:
            response_id = 'cancel'
        if response_id != 'convert':
            self._finish_save_context(context, False, cancelled=True)
            return

        document = context['document']
        document.file_encoding = 'utf-8'
        document.has_bom = False
        if document.save_to_disk(show_toast=False):
            self.workspace.update_recently_opened_document(document.get_filename())
            self._finish_save_context(context, True)
        else:
            self._show_retry_toast(document)
            self._finish_save_context(context, False)

    def _show_retry_toast(self, document=None):
        if document is None:
            document = self.document
        main_window = ServiceLocator.get_main_window()
        if main_window is not None and hasattr(main_window, 'toast_overlay'):
            toast = Adw.Toast.new(_('Save failed. The disk may be full or you may not have permission to write the file.'))
            toast.set_timeout(0)
            toast.set_button_label(_('Retry'))
            toast.connect('button-clicked', self._on_retry_clicked, document)
            main_window.toast_overlay.add_toast(toast)

    def _on_retry_clicked(self, toast, document=None):
        if document is None:
            document = self.document
        if not document.save_to_disk(show_toast=False):
            self._show_retry_toast(document)
