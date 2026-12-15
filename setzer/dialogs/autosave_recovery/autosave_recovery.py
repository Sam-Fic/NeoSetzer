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

import os
import sys

from gi.repository import GLib

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from setzer.helpers.ellipsize import ellipsize_row_title
from setzer.helpers.file_io import read_text_with_encoding


class AutosaveRecoveryDialog(object):
    '''启动时若检测到 autosave 残留，让用户选择恢复或丢弃。

    若会话已恢复的同一标签正文与备份完全一致，只清除重复备份；正文不同
    或找不到对应标签时新建 untitled 恢复副本，绝不覆盖现有缓冲区或原文件。
    '''

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.manifest = None
        self.autosave = None

    def run(self, manifest, autosave):
        if not manifest:
            return
        self.manifest = manifest
        self.autosave = autosave
        self.setup()
        self.view.choose(self.main_window, None, self.dialog_process_response)

    @staticmethod
    def _timestamp(info):
        try:
            return float(info.get('timestamp', 0) or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0

    def _sorted_entries(self):
        return sorted(
            self.manifest.items(),
            key=lambda kv: self._timestamp(kv[1]),
            reverse=True,
        )

    def setup(self):
        entries = self._sorted_entries()
        names = []
        for temp_path, info in entries:
            displayname = (info.get('original_basename')
                           or info.get('displayname')
                           or os.path.basename(temp_path))
            if not isinstance(displayname, str):
                displayname = os.path.basename(temp_path)
            ts = self._timestamp(info)
            try:
                ts = int(ts)
            except (ValueError, OverflowError):
                ts = 0
            if ts > 0:
                try:
                    dt = GLib.DateTime.new_from_unix_local(ts)
                    time_str = dt.format('%x %H:%M') if dt is not None else ''
                except (OverflowError, ValueError):
                    time_str = ''
            else:
                time_str = ''
            names.append((displayname, time_str))

        n = len(entries)
        self.view = Adw.AlertDialog(
            heading=_('Crash Recovery'),
            body=_('NeoSetzer did not exit cleanly last time. {n} unsaved document(s) '
                   'were recovered:').format(n=n))
        # extra_child 用 boxed-list 行呈现文档（title=文件名，subtitle=时间），
        # 高度随内容收缩，超过 260px 内部滚动。
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class('boxed-list')
        for displayname, time_str in names:
            row = Adw.ActionRow()
            row.set_title(displayname)
            row.set_subtitle(time_str)
            # 文件名可能很长：单行中间省略，完整名称见 tooltip。
            ellipsize_row_title(row)
            row.set_tooltip_text(displayname)
            row.set_activatable(False)
            listbox.append(row)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_height(True)
        scrolled.set_max_content_height(260)
        scrolled.set_child(listbox)
        self.view.set_extra_child(scrolled)

        self.view.add_response('discard_all', _('Discard All'))
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response('restore_all', _('Restore All'))
        self.view.set_response_appearance('discard_all', Adw.ResponseAppearance.DESTRUCTIVE)
        # Restore All 是安全的首选操作，但同一对话框只保留 Discard All 的强强调。
        self.view.set_default_response('restore_all')
        self.view.set_close_response('cancel')

    def dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'restore_all':
            self.restore_all()
        elif response_id == 'discard_all':
            try:
                self.autosave.discard_recovery(self.manifest)
            except Exception as error:
                print(f'Warning: autosave.discard_recovery() failed during recovery discard: {error}', file=sys.stderr)
        else:
            # Cancel：保留文件和 manifest，下次启动再询问；本次正常退出
            # 也不能把用户选择“稍后处理”的条目清掉。
            self.autosave.defer_recovery(self.manifest)

    @staticmethod
    def _same_filename(left, right):
        if not left or not right:
            return False
        try:
            return os.path.realpath(left) == os.path.realpath(right)
        except (OSError, ValueError):
            return left == right

    def _find_matching_document(self, info):
        '''找到可能已由会话恢复、且正文与备份相同的现有文档。

        这里只做身份匹配；是否可清除备份还由调用方比较正文。任何不同内容
        都不会写入该文档，而是另建恢复副本。
        '''
        original_filename = info.get('original_filename')
        # 恢复副本可能已分配新的会话 ID；当前 ID 必须优先，否则二次崩溃
        # 后无法匹配 workspace 会话恢复出的同一个标签。旧 ID 仅用于兼容
        # 没有当前 ID 的早期 manifest。
        untitled_id = info.get('untitled_id') or info.get('original_untitled_id')
        for document in self.workspace.open_documents:
            if original_filename:
                if self._same_filename(document.get_filename(), original_filename):
                    return document
            elif (untitled_id and document.get_filename() is None
                  and getattr(document, '_untitled_id', None) == untitled_id):
                return document
        return None

    def _prepare_existing_document(self, document):
        # 会话恢复的非活跃文档可能尚未读盘。先完成懒加载以取消 idle 回调
        # 并清掉 _content_pending，否则激活时磁盘内容会覆盖恢复内容。
        load_pending = getattr(document, '_load_content_if_pending', None)
        if callable(load_pending) and getattr(document, '_content_pending', False):
            load_pending()

    def _create_recovery_document(self, info):
        language = info.get('language', 'latex')
        if language == 'bibtex':
            document = self.workspace.create_bibtex_document()
        elif language == 'typst':
            document = self.workspace.create_typst_document()
        elif language == 'other':
            document = self.workspace.create_other_document()
        else:
            document = self.workspace.create_latex_document()
        self.workspace.add_document(document)
        return document

    @staticmethod
    def _normalize_newlines(text):
        from setzer.helpers.line_ending import convert_line_endings
        return convert_line_endings(text, '\n')

    def _buffer_text(self, document):
        get_all_text = getattr(document, 'get_all_text', None)
        if callable(get_all_text):
            return get_all_text()
        return None

    def _apply_recovered_text(self, document, text, encoding, has_bom, info):
        from setzer.helpers.line_ending import (
            count_line_endings, dominant_line_ending)
        document.file_encoding = encoding
        document.has_bom = has_bom
        # 与打开文件同一套判定（多数表决，平票 LF > CRLF > CR），否则恢复出来的
        # 文档会在下一次保存时按"见过一次 \r\n"整篇改写换行符。
        counts = count_line_endings(text)
        document._line_ending_counts = counts
        document.line_ending = dominant_line_ending(counts)
        # 必须经 set_buffer_content：直写 set_text 会触发 undo group，
        # 随后清空撤销栈可能让延迟的 end_user_action 访问空队列。
        document.set_buffer_content(text)
        # 若这是首次读盘失败的会话标签，恢复正文已经取代空占位；解除保存
        # 与编码检查的「内容不可用」封锁，并把编辑器从错误页切回来。
        if getattr(document, '_content_unavailable', False) is True:
            set_available = getattr(document, '_set_content_unavailable', None)
            if callable(set_available):
                set_available(False)
        document.source_buffer.set_modified(True)
        # 恢复副本尚未落盘，且它正是「与磁盘不同」的那份内容：不能用它当保存点，
        # 否则用户撤销回恢复文本就会清掉 `*`，关掉标签把这份唯一副本丢掉。
        document.invalidate_save_point()

        original_filename = info.get('original_filename')
        recovered_from = original_filename or info.get('recovered_from')
        if recovered_from:
            document._autosave_recovered_from = recovered_from
        original_untitled_id = (info.get('original_untitled_id')
                                or info.get('untitled_id'))
        if original_untitled_id:
            document._autosave_original_untitled_id = original_untitled_id

        # 新建副本时保留可识别的名称；已存在的文档由会话恢复负责名称。
        if document.get_filename() is None:
            displayname = None
            if original_filename:
                displayname = (info.get('original_basename')
                               or os.path.basename(original_filename))
            if not displayname:
                displayname = info.get('displayname')
            if displayname:
                document.set_displayname(displayname)

    def restore_all(self):
        '''恢复全部可读条目；失败的条目保留到下次启动。'''
        first_restored_document = None
        for temp_path, info in self._sorted_entries():
            try:
                text, encoding, has_bom = read_text_with_encoding(temp_path)
            except Exception as error:
                # 文件可能已被另一个进程清理，或编码检测出现意外错误。
                # 保留条目，且不能让单个坏文件中断其余文档的恢复。
                self.autosave.defer_recovery({temp_path: info})
                if not isinstance(error, OSError):
                    print(f'Warning: could not read autosave entry {temp_path}: {error}', file=sys.stderr)
                continue

            try:
                matching_document = self._find_matching_document(info)
                if matching_document is not None:
                    try:
                        self._prepare_existing_document(matching_document)
                    except OSError:
                        # 原文件已不可读不影响恢复：恢复文本本身已经读出，
                        # 但需取消 idle 懒加载，避免之后磁盘读取覆盖恢复内容。
                        matching_document._content_pending = False
                        lazy_id = getattr(matching_document, '_lazy_load_idle_id', None)
                        if lazy_id is not None:
                            try:
                                GLib.Source.remove(lazy_id)
                            except (ValueError, TypeError):
                                pass
                            matching_document._lazy_load_idle_id = None

                    content_unavailable = getattr(
                        matching_document, '_content_unavailable', False) is True
                    current_text = self._buffer_text(matching_document)
                    # 读取失败的空占位不能与任何恢复副本判为相同，否则会
                    # 把唯一可能保留下来的正文当作“已在编辑器中”丢弃。
                    if content_unavailable:
                        current_text = None
                    if (current_text is not None
                            and self._normalize_newlines(current_text)
                            == self._normalize_newlines(text)):
                        if matching_document.source_buffer.get_modified():
                            # 正文相同但缓冲区仍 dirty（例如用户输入后撤销
                            # 回同一内容）：先建立本次实例备份，再删除旧
                            # 条目，否则此刻崩溃会丢失尚未落盘的修改。
                            self.autosave.adopt_recovery_path(
                                matching_document, temp_path)
                        else:
                            # 磁盘或未命名会话快照已安全包含同一内容。
                            self.autosave.discard_recovery_path(
                                matching_document, temp_path)
                        continue
                    if content_unavailable:
                        # 该标签没有任何已载入正文，不存在可被覆盖的会话/
                        # 磁盘版本；直接把恢复内容放回原标签，保留原路径与
                        # 标签位置，并按未保存恢复内容保护它。
                        document = matching_document
                    else:
                        # 正文不同：绝不覆盖会话/磁盘版本，按原功能语义新建
                        # 未命名恢复副本，由用户自行比较和另存。
                        document = self._create_recovery_document(info)
                else:
                    document = self._create_recovery_document(info)

                self._apply_recovered_text(
                    document, text, encoding, has_bom, info)
                if first_restored_document is None:
                    first_restored_document = document
                # 恢复内容尚未正式保存，不能立即丢弃唯一备份。adopt 会在
                # 新路径写入成功后清理旧条目；失败则原样保留供下次恢复。
                self.autosave.adopt_recovery_path(document, temp_path)
            except Exception as error:
                # 单个文档创建/恢复失败不能中断其余条目，也不能清掉该备份。
                self.autosave.defer_recovery({temp_path: info})
                print(f'Warning: could not restore autosave entry {temp_path}: {error}', file=sys.stderr)
                continue

        # 列表按时间倒序，切换到本次恢复的最新文档，不要误选无关标签。
        if (first_restored_document is not None
                and first_restored_document in self.workspace.open_documents):
            self.workspace.set_active_document(first_restored_document)
