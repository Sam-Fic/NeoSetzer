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
from setzer.helpers import file_dialog_folder
from setzer.helpers.path import ensure_save_extension, get_save_extension, make_default_save_name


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

        保存前先做一次轻量磁盘版本检查：文件被外部改过时先询问用户
        （比较 / 重新载入 / 覆盖 / 取消），不直接拿旧缓冲区覆盖。
        与 run() 一样，回调上下文按次绑定；失败时传入 save_success=False。
        '''
        context = {
            'document': document,
            'callback': callback,
            'arguments': arguments,
            'previous_filename': document.get_filename(),
            'previous_disk_signature': getattr(document, '_disk_signature', None),
        }
        check_disk_change = getattr(document, 'has_external_disk_change', None)
        if callable(check_disk_change) and check_disk_change():
            self._ask_save_conflict(context)
            return
        self._save_named_context(context)

    def _save_named_context(self, context, allow_overwrite_external=False,
                            allow_decode_loss=False):
        '''执行已命名文档的实际保存（解码损失、编码不可表示时先询问用户）。

        allow_overwrite_external 只由用户在冲突对话框里明确选择「覆盖保存」
        时置 True；allow_decode_loss 只由用户在解码损失确认框里明确选择
        「仍然保存」时置 True。其余路径（含自动构建）遇到这两类风险一律
        安全失败。
        '''
        document = context['document']
        context['allow_overwrite_external'] = allow_overwrite_external
        context['allow_decode_loss'] = allow_decode_loss
        has_decode_errors = getattr(
            document, 'has_unconfirmed_decode_errors', None)
        if (not allow_decode_loss and callable(has_decode_errors)
                and has_decode_errors()):
            self._ask_decode_loss_confirmation(context)
            return
        can_encode = getattr(document, 'can_encode_with_current_encoding', None)
        if callable(can_encode) and not can_encode():
            self._ask_utf8_conversion(context)
            return
        save_kwargs = {
            'show_toast': True,
            'allow_overwrite_external': allow_overwrite_external,
        }
        if allow_decode_loss:
            save_kwargs['allow_decode_loss'] = True
        if document.save_to_disk(**save_kwargs):
            self._finish_save_context(context, True)
            return
        self._finish_save_context(context, False)

    def _ask_decode_loss_confirmation(self, context):
        '''读盘时发生过替换解码：覆盖原文件前要求用户明确确认。'''
        document = context['document']
        encoding = getattr(document, 'file_encoding', '')
        dialog = Adw.AlertDialog(
            heading=_('Some content could not be decoded'),
            body=_('Parts of this file could not be decoded as {encoding} and were '
                   'replaced with replacement characters (U+FFFD). Saving will '
                   'permanently overwrite those bytes. Save anyway?').format(
                       encoding=encoding))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('save', _('Save Anyway'))
        dialog.set_response_appearance('save', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None,
            lambda alert, result: self._on_decode_loss_response(
                alert, result, context))

    def _on_decode_loss_response(self, dialog, result, context):
        try:
            response_id = dialog.choose_finish(result)
        except GLib.Error:
            response_id = 'cancel'
        if response_id != 'save':
            self._finish_save_context(context, False, cancelled=True)
            return
        if 'pending_save_filename' in context:
            filename = context.pop('pending_save_filename')
            self._save_selected_filename(
                context, filename, allow_decode_loss=True)
            return
        self._save_named_context(
            context,
            allow_overwrite_external=context.get(
                'allow_overwrite_external', False),
            allow_decode_loss=True)

    def _ask_save_conflict(self, context):
        '''外部修改与本地缓冲区冲突：让用户选择比较 / 重载 / 覆盖 / 取消。'''
        from setzer.dialogs.dialog_locator import DialogLocator
        DialogLocator.get_dialog('document_changed_on_disk').run_save_conflict(
            context['document'],
            lambda response_id: self._on_save_conflict_response(
                response_id, context))

    def _on_save_conflict_response(self, response_id, context):
        document = context['document']
        if response_id == 'overwrite':
            self._save_named_context(
                context,
                allow_overwrite_external=True,
                allow_decode_loss=context.get('allow_decode_loss', False))
            return
        if response_id == 'reload':
            controller = getattr(document, 'controller', None)
            reload_method = getattr(
                controller, 'reload_after_external_change', None)
            if callable(reload_method):
                reload_method()
        elif response_id == 'compare':
            self._show_save_conflict_diff(document)
        # 取消 / 比较 / 重载都没有写盘：按未保存处理，调用方（关闭标签、
        # 串行保存队列）不能继续执行后续动作。
        self._finish_save_context(context, False, cancelled=True)

    def _show_save_conflict_diff(self, document):
        '''并排比较磁盘版本（左）与编辑器缓冲区（右）。'''
        filename = document.get_filename()
        if filename is None:
            return
        from setzer.helpers.file_io import read_text_with_encoding
        try:
            disk_text = read_text_with_encoding(filename)[0]
        except OSError:
            return
        buffer_text = document.get_all_text()
        if buffer_text is None:
            return
        from setzer.workspace.sidebar.git.diff_dialog import DiffWindow
        window = DiffWindow(filename, disk_text, buffer_text, self.main_window)
        window.present()

    def _target_is_open_elsewhere(self, document, filename):
        if filename is None:
            return False
        finder = getattr(
            getattr(self, 'workspace', None),
            'get_document_by_filename', None)
        if not callable(finder):
            return False
        other = finder(filename)
        return other is not None and other is not document

    def _reject_duplicate_target(self, context, filename):
        if not self._target_is_open_elsewhere(context['document'], filename):
            return False
        self._notify_duplicate_target(filename)
        self._finish_save_context(context, False, cancelled=True)
        return True

    def _notify_duplicate_target(self, filename):
        from setzer.helpers import toast as toast_helpers
        toast_helpers.show(
            _('{name} is already open in another tab. Choose a different '
              'name or close that tab first.').format(
                  name=os.path.basename(filename)),
            timeout=5, key='save_target_already_open')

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
            'previous_disk_signature': getattr(document, '_disk_signature', None),
        }
        self._context = context
        self.view.save(
            self.main_window, None,
            lambda dialog, result: self.dialog_process_response(dialog, result, context))

    def setup(self):
        self.view = Gtk.FileDialog()
        self.view.set_modal(True)
        self.view.set_title(_('Save Document'))

        # Windows 原生保存框在未设置 filter 时「保存类型」下拉是空白的，
        # 按当前文档类型补一个扩展名过滤（命名与打开对话框一致）。
        document_type = self.document.get_document_type()
        extension = get_save_extension(document_type)
        filters_model = Gio.ListStore.new(Gtk.FileFilter)
        document_filter = None
        if extension:
            filter_names = {
                'latex': _('LaTeX Files'),
                'bibtex': _('BibTeX Files'),
                'typst': _('Typst Files'),
            }
            document_filter = Gtk.FileFilter()
            document_filter.add_pattern('*' + extension)
            document_filter.set_name(filter_names[document_type])
            filters_model.append(document_filter)
        all_filter = Gtk.FileFilter()
        all_filter.add_pattern('*')
        all_filter.set_name(_('All files'))
        filters_model.append(all_filter)
        self.view.set_filters(filters_model)
        if document_filter is not None:
            self.view.set_default_filter(document_filter)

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
            # 未命名文档没有自身目录可定位，用「上次文件对话框用过的文件夹」。
            last_folder = file_dialog_folder.get_last_folder()
            if last_folder is not None:
                self.view.set_initial_folder(Gio.File.new_for_path(last_folder))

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
        # 记住用户选定的目标文件夹，供下次文件对话框作初始目录。
        file_dialog_folder.remember_last_folder(filename)
        if self._reject_duplicate_target(context, filename):
            return
        has_decode_errors = getattr(
            document, 'has_unconfirmed_decode_errors', None)
        if callable(has_decode_errors) and has_decode_errors():
            context['pending_save_filename'] = filename
            self._ask_decode_loss_confirmation(context)
            return
        if document.save_to_disk(show_toast=False, target_filename=filename):
            self.workspace.update_recently_opened_document(filename)
            self._finish_save_context(context, True)
            return

        can_encode = getattr(document, 'can_encode_with_current_encoding', None)
        if callable(can_encode) and not can_encode():
            context['target_filename'] = filename
            self._ask_utf8_conversion(context)
            return

        # save_to_disk 返回 False，用带重试按钮的 toast 提示。本次操作已经
        # 失败，调用方不得继续关闭/退出/构建；重试是下一次独立保存。
        # 文档仍保留旧文件名，toast 记住用户选择的新路径供重试使用。
        self._show_retry_toast(
            document, filename, context.get('previous_filename'),
            context.get('previous_disk_signature'))
        self._finish_save_context(context, False)

    def _save_selected_filename(self, context, filename,
                                allow_decode_loss=False):
        '''解码损失已确认后，对另存为选定的路径落盘。'''
        if self._reject_duplicate_target(context, filename):
            return
        document = context['document']
        has_decode_errors = getattr(
            document, 'has_unconfirmed_decode_errors', None)
        if (not allow_decode_loss and callable(has_decode_errors)
                and has_decode_errors()):
            context['pending_save_filename'] = filename
            self._ask_decode_loss_confirmation(context)
            return
        save_kwargs = {
            'show_toast': False,
            'target_filename': filename,
        }
        if allow_decode_loss:
            save_kwargs['allow_decode_loss'] = True
        if document.save_to_disk(**save_kwargs):
            self.workspace.update_recently_opened_document(filename)
            self._finish_save_context(context, True)
            return

        can_encode = getattr(document, 'can_encode_with_current_encoding', None)
        if callable(can_encode) and not can_encode():
            context['allow_decode_loss'] = allow_decode_loss
            context['target_filename'] = filename
            self._ask_utf8_conversion(context)
            return

        # save_to_disk 返回 False，用带重试按钮的 toast 提示。本次操作已经
        # 失败，调用方不得继续关闭/退出/构建；重试是下一次独立保存。
        # 文档仍保留旧文件名，toast 记住用户选择的新路径供重试使用。
        self._show_retry_toast(
            document, filename, context.get('previous_filename'),
            context.get('previous_disk_signature'), allow_decode_loss)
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
        if not success:
            # 新保存路径在写盘成功前不会提交 filename，所以这里通常无需
            # 恢复；保留它作为其它调用链提前切换身份时的兜底。只有确实
            # 偏离旧路径才发 filename_change，避免失败也让标题栏、预览、
            # LSP 与构建系统跟着新路径刷新一遍。
            previous_filename = context.get(
                'previous_filename', context['document'].get_filename())
            if context['document'].get_filename() != previous_filename:
                context['document'].set_filename(previous_filename)
                if 'previous_disk_signature' in context:
                    context['document']._disk_signature = context[
                        'previous_disk_signature']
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

        target_filename = context.get('target_filename')
        if (target_filename is not None
                and self._reject_duplicate_target(context, target_filename)):
            return
        document = context['document']
        document.file_encoding = 'utf-8'
        document.has_bom = False
        # 编码确认可能接在「覆盖保存」或解码损失确认之后，沿用那些授权，
        # 否则会再次被前置检查拦下。
        save_kwargs = {
            'show_toast': False,
            'allow_overwrite_external': context.get(
                'allow_overwrite_external', False),
        }
        if target_filename is not None:
            save_kwargs['target_filename'] = target_filename
        if context.get('allow_decode_loss', False):
            save_kwargs['allow_decode_loss'] = True
        if document.save_to_disk(**save_kwargs):
            self.workspace.update_recently_opened_document(document.get_filename())
            self._finish_save_context(context, True)
        else:
            self._show_retry_toast(
                document, target_filename,
                context.get('previous_filename'),
                context.get('previous_disk_signature'),
                context.get('allow_decode_loss', False))
            self._finish_save_context(context, False)

    def _show_retry_toast(self, document=None, target_filename=None,
                          previous_filename=None,
                          previous_disk_signature=None,
                          allow_decode_loss=False):
        if document is None:
            document = self.document
        main_window = ServiceLocator.get_main_window()
        if main_window is not None and hasattr(main_window, 'toast_overlay'):
            toast = Adw.Toast.new(_('Save failed. The disk may be full or you may not have permission to write the file.'))
            toast.set_timeout(0)
            toast.set_button_label(_('Retry'))
            toast.connect('button-clicked', self._on_retry_clicked, document,
                          target_filename, previous_filename,
                          previous_disk_signature, allow_decode_loss)
            main_window.toast_overlay.add_toast(toast)

    def _on_retry_clicked(self, toast, document=None, target_filename=None,
                          previous_filename=None,
                          previous_disk_signature=None,
                          allow_decode_loss=False):
        if document is None:
            document = self.document
        if document is None:
            return
        open_documents = getattr(self.workspace, 'open_documents', None)
        if open_documents is not None and document not in open_documents:
            return
        if (target_filename is not None
                and self._target_is_open_elsewhere(document, target_filename)):
            self._notify_duplicate_target(target_filename)
            return
        save_kwargs = {'show_toast': False}
        if target_filename is not None:
            save_kwargs['target_filename'] = target_filename
        if allow_decode_loss:
            save_kwargs['allow_decode_loss'] = True
        if document.save_to_disk(**save_kwargs):
            if target_filename is not None:
                self.workspace.update_recently_opened_document(target_filename)
            return
        # 保存失败时文档身份没有切换，无需恢复旧路径；继续保留重试入口。
        self._show_retry_toast(
            document, target_filename, previous_filename,
            previous_disk_signature, allow_decode_loss)
