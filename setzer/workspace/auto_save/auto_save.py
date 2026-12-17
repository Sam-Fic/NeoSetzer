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

'''自动保存（崩溃恢复模式）。

每个文档一个去抖定时器，监听 Document 的 'changed' 信号。用户停止编辑
指定秒数后，把缓冲区内容写入 config/autosave/<hash>.tex，并维护
manifest.json 记录原始文件名、显示名、时间戳等信息。

清理时机：
  - 文档 save_to_disk 成功（'saved' 信号）→ 删除其临时文件
  - 文档关闭（document_removed）→ 删除其临时文件
  - 应用正常退出（save_state_and_quit）→ 清空整个 autosave 目录

崩溃恢复：正常退出会清理；若进程被 kill/崩溃，临时文件残留，下次启动
在会话恢复完成后由 MainApplicationController.check_autosave_recovery
弹恢复对话框。用户选择“Cancel”时保留 manifest，本次正常退出不得清掉
这些明确要求稍后处理的条目。
'''

import hashlib
import json
import os
import os.path
import sys
import time
import uuid

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.persistence import atomic_write_bytes, save_json


class AutoSave(object):

    AUTOSAVE_SUBDIR = 'autosave'

    def __init__(self, workspace):
        self.workspace = workspace
        self.settings = ServiceLocator.get_settings()
        # document -> GLib timeout source id
        self.timers = dict()
        # 每个文档实例在本次进程中的固定备份路径。路径不包含文件名，
        # 因此 Save As 无需迁移；也不会与上次崩溃留下的同文件备份相撞。
        self._temp_paths = dict()
        # adopt 成功前仍保留的旧恢复路径，按文档记录；正式保存或放弃关闭
        # 该恢复标签时可显式清理，避免旧条目无主地留在 manifest 中。
        self._recovery_sources = dict()
        self.pathname = os.path.join(ServiceLocator.get_config_folder(), self.AUTOSAVE_SUBDIR)
        os.makedirs(self.pathname, exist_ok=True)
        self.manifest_path = os.path.join(self.pathname, 'manifest.json')
        # 启动时已存在的备份立即受保护，不等 idle 恢复对话框运行。否则
        # 自动构建/用户保存在询问前发出的 'saved' 信号可能删掉唯一副本。
        # 确认重复、成功 adopt 或 Discard All 才解除对应保护。
        self._deferred_paths = set(self.get_recovery_manifest().keys())
        # 主窗口可能在启动 idle 恢复检查执行前就被关闭；此时不得清理
        # 上次崩溃留下的清单。check_autosave_recovery 完成后置 True。
        self._recovery_check_complete = False

        self.workspace.connect('new_document', self.on_new_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self.settings.connect('settings_changed', self.on_settings_changed)

        # attach to documents that were opened before this controller existed
        for document in list(self.workspace.open_documents):
            self.on_new_document(self.workspace, document)

    # ---- 信号回调 ----
    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section != 'preferences':
            return
        if item is None:
            # “恢复默认偏好”会广播 (preferences, None, None)。重新按当前
            # （已重置）开关和间隔安排现有文档，不能沿用旧定时器。
            self.cancel_all_timers()
            if self._is_enabled():
                for document in list(self.workspace.open_documents):
                    if getattr(document, '_loading_from_disk', False):
                        continue
                    try:
                        if document.source_buffer.get_modified():
                            self.schedule_save(document, self._delay_ms())
                    except Exception:
                        continue
            return
        if item == 'auto_save_enabled':
            if not value:
                self.cancel_all_timers()
            else:
                # 重新打开开关时，为已经有未保存修改的文档补上保护，
                # 不必等用户再次按键。
                for document in list(self.workspace.open_documents):
                    if getattr(document, '_loading_from_disk', False):
                        continue
                    try:
                        if document.source_buffer.get_modified():
                            self.schedule_save(document, self._delay_ms())
                    except Exception:
                        continue
        elif item == 'auto_save_delay' and self._is_enabled():
            # 让新间隔对已经在等待的文档立即生效，而不是等下次按键。
            delay_ms = self._delay_ms()
            for document in list(self.timers.keys()):
                if document in self.workspace.open_documents:
                    self.schedule_save(document, delay_ms)

    def on_new_document(self, workspace, document):
        # 与会话快照共用稳定 ID；恢复未命名文档时 workspace 已在 add_document
        # 前设置旧 ID，这里不会覆盖。
        if document.get_filename() is None and not getattr(document, '_untitled_id', None):
            document._untitled_id = uuid.uuid4().hex
        # 立即分配本次运行独立的备份路径，后续编辑/Save As 都沿用它。
        self.get_temp_filename(document)
        document.connect('changed', self.on_document_changed)
        document.connect('saved', self.on_document_saved)
        document.connect('modified_changed', self.on_document_modified_changed)

    def on_document_removed(self, workspace, document):
        self.cancel_timer(document)
        # 文档关闭后其临时文件已无意义（用户主动关闭/放弃）→ 清理。
        self.remove_temp_file(document)
        self._discard_recovery_sources(document)
        self._temp_paths.pop(document, None)
        self._recovery_sources.pop(document, None)
        try:
            document.disconnect('changed', self.on_document_changed)
        except Exception:
            pass
        try:
            document.disconnect('saved', self.on_document_saved)
        except Exception:
            pass
        try:
            document.disconnect('modified_changed', self.on_document_modified_changed)
        except Exception:
            pass

    def on_document_changed(self, document):
        # 会话恢复、懒加载、外部文件重载的程序化写入不是用户编辑。
        if getattr(document, '_loading_from_disk', False):
            return
        if not self._is_enabled():
            return
        self.schedule_save(document, self._delay_ms())

    def on_document_saved(self, document):
        # 保存成功后，本次实例的临时文件不能再用于恢复。
        self.cancel_timer(document)
        self.remove_temp_file(document)
        self._discard_recovery_sources(document)

    def on_document_modified_changed(self, document):
        '''撤销回保存点或外部重载后，未保存编辑备份已过时。

        本次实例路径与启动时的崩溃备份路径不同，且旧路径在 deferred
        集合中受保护，所以会话恢复时的 set_modified(False) 不会误删它们。
        '''
        try:
            modified = document.source_buffer.get_modified()
        except Exception:
            return
        if not modified:
            # 没有可信磁盘基线时，GTK 可能因撤销回旧栈位自行清掉 modified，
            # Document 随后会在 idle 里重新标脏。此时不能删掉现有备份：
            # 否则从“假干净”到重新标脏之间发生崩溃，唯一的恢复副本已被删除。
            unverified_clean = (
                getattr(document, '_save_point_text', None) is None
                and bool(getattr(document, '_dirty_unverified', False))
                and not getattr(document, '_loading_from_disk', False))
            if unverified_clean:
                if self._is_enabled() and document in self.workspace.open_documents:
                    # 重新调度，把撤销后的当前正文写成新备份；旧备份在新副本
                    # 原子落盘前保持不动。
                    self.schedule_save(document, self._delay_ms())
                return
            # 撤销回可信保存点/外部重载：只让本次实例备份失效，不能丢弃
            # adopt 失败后仍在追踪的旧恢复来源。
            self.cancel_timer(document)
            self.remove_temp_file(document)

    # ---- 设置与定时器 ----
    def _is_enabled(self):
        return bool(self.settings.get_value('preferences', 'auto_save_enabled'))

    def _delay_ms(self):
        delay = self.settings.get_value('preferences', 'auto_save_delay')
        return max(int(delay), 1) * 1000

    def schedule_save(self, document, delay_ms):
        self.cancel_timer(document)
        source_id = GLib.timeout_add(delay_ms, self.on_timer, document)
        self.timers[document] = source_id

    def cancel_timer(self, document):
        source_id = self.timers.pop(document, None)
        if source_id is not None:
            try:
                GLib.Source.remove(source_id)
            except (ValueError, TypeError):
                # 回调已经触发或 source 已被主循环移除。
                pass

    def cancel_all_timers(self):
        for document in list(self.timers.keys()):
            self.cancel_timer(document)

    def on_timer(self, document):
        # one-shot timeout, drop the stored id right away
        self.timers.pop(document, None)

        if not self._is_enabled():
            return False
        if document not in self.workspace.open_documents:
            return False
        if getattr(document, '_loading_from_disk', False):
            return False
        # 仅当文档有未保存修改时才写临时文件（已保存且未改的无需备份）。
        if not document.source_buffer.get_modified():
            return False
        self.write_temp_file(document)
        return False

    # ---- 临时文件管理 ----
    def get_temp_filename(self, document):
        temp_path = self._temp_paths.get(document)
        if temp_path is not None:
            return temp_path

        # 即使同一文件在上次崩溃时已有备份，本次运行也使用新的随机 ID。
        # 这样用户处理恢复询问前的新编辑绝不会覆盖旧的唯一恢复副本。
        instance_id = uuid.uuid4().hex
        hash_str = hashlib.sha1(('instance:' + instance_id).encode('utf-8')).hexdigest()[:16]
        temp_path = os.path.join(self.pathname, hash_str + '.tex')
        self._temp_paths[document] = temp_path
        return temp_path

    def _is_managed_path(self, temp_path):
        '''只允许访问本功能目录的直接子文件，防止损坏的 manifest 诱导删除。'''
        if not isinstance(temp_path, str) or not temp_path:
            return False
        try:
            return os.path.dirname(os.path.realpath(temp_path)) == os.path.realpath(self.pathname)
        except (OSError, ValueError):
            return False

    def write_temp_file(self, document):
        text = document.get_all_text()
        if text is None:
            return False
        # 与真正保存同源地还原换行符：恢复副本要和磁盘版本比对判重，两者
        # 换行不一致会被当成"内容不同"而多留一份可恢复条目。
        from setzer.helpers.line_ending import (
            convert_line_endings, normalize_line_ending)
        line_ending = normalize_line_ending(getattr(document, 'line_ending', '\n'))
        text = convert_line_endings(text, line_ending)
        temp_path = self.get_temp_filename(document)
        try:
            # 使用文档的原编码保存（保留 BOM 状态，fallback 到 utf-8）。
            encoding = getattr(document, 'file_encoding', 'utf-8')
            has_bom = getattr(document, 'has_bom', False)
            try:
                encoded = text.encode(encoding)
                if has_bom:
                    encoded = _prepend_bom_for_autosave(encoded, encoding)
            except (UnicodeEncodeError, LookupError):
                encoded = text.encode('utf-8', errors='replace')
            atomic_write_bytes(temp_path, encoded)
        except OSError:
            return False

        manifest_saved = self.update_manifest(document, temp_path)
        if manifest_saved:
            # 新备份和清单均已持久化后，才删除该文档此前恢复来源的旧文件。
            # 定时保存与退出前刷新也走这里，避免新旧条目在下次启动重复出现。
            sources = self._recovery_sources.get(document)
            if sources:
                for old_path in list(sources):
                    if old_path != temp_path and self._remove_entry(old_path):
                        sources.discard(old_path)
                if not sources:
                    self._recovery_sources.pop(document, None)
        return manifest_saved

    def _delete_temp_file(self, temp_path):
        if not self._is_managed_path(temp_path):
            return False
        try:
            os.remove(temp_path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def _remove_entry(self, temp_path):
        '''删除一个备份及其 manifest 条目；删除失败时保留条目以便恢复。'''
        if not self._delete_temp_file(temp_path):
            return False
        manifest = self.load_manifest()
        if temp_path in manifest:
            del manifest[temp_path]
            self.save_manifest(manifest)
        self._deferred_paths.discard(temp_path)
        return True

    def remove_temp_file(self, document):
        temp_path = self.get_temp_filename(document)
        # 尚未由用户处理的崩溃恢复条目不能被一次普通保存/关闭隐式删除。
        # discard_recovery_path / adopt_recovery_path 会在确认后显式解除。
        if temp_path in self._deferred_paths:
            return

        manifest = self.load_manifest()
        if self._delete_temp_file(temp_path):
            self._deferred_paths.discard(temp_path)
            if temp_path in manifest:
                del manifest[temp_path]
                self.save_manifest(manifest)

    def discard_recovery_path(self, document, temp_path):
        '''确认恢复条目已过时（例如缓冲区已有相同内容）时删除它。'''
        removed = self._remove_entry(temp_path)
        sources = self._recovery_sources.get(document)
        if sources is not None:
            sources.discard(temp_path)
            if not sources:
                self._recovery_sources.pop(document, None)
        return removed

    def _discard_recovery_sources(self, document):
        sources = self._recovery_sources.get(document)
        if not sources:
            self._recovery_sources.pop(document, None)
            return
        for temp_path in list(sources):
            if self._remove_entry(temp_path):
                sources.discard(temp_path)
        if sources:
            # 删除失败：保留跟踪，下次成功保存或关闭时再重试。
            self._recovery_sources[document] = sources
        else:
            self._recovery_sources.pop(document, None)

    def adopt_recovery_path(self, document, temp_path):
        '''把恢复条目交给文档继续保护，并在需要时迁移到新实例路径。

        恢复后不能立刻删除唯一备份：用户尚未正式保存，若再次崩溃仍应能
        恢复。write_temp_file 会写入新清单；仅当新备份成功落盘后才删除
        旧条目。
        '''
        self._recovery_sources.setdefault(document, set()).add(temp_path)
        # write_temp_file 仅在新备份及 manifest 均写入成功后删除旧条目；
        # 失败时保留来源，供下次启动再次恢复。
        self.write_temp_file(document)

    # ---- manifest ----
    def load_manifest(self):
        try:
            with open(self.manifest_path, 'r', encoding='utf-8') as file:
                manifest = json.load(file)
        except (OSError, ValueError):
            return {}
        return manifest if isinstance(manifest, dict) else {}

    def save_manifest(self, manifest):
        try:
            save_json(self.manifest_path, manifest, indent=2)
            return True
        except (OSError, TypeError, ValueError):
            return False

    def get_recovery_manifest(self):
        '''返回仍指向本目录内、实际存在且元数据完整的恢复条目。'''
        manifest = self.load_manifest()
        valid = {}
        for temp_path, info in manifest.items():
            if (isinstance(info, dict) and self._is_managed_path(temp_path)
                    and os.path.isfile(temp_path)):
                valid[temp_path] = info
        # 若崩溃发生在“临时文件已原子替换、manifest 尚未更新”的极短窗口，
        # 仍把未登记的 .tex 备份交给恢复对话框，而不是让数据永久不可见。
        try:
            with os.scandir(self.pathname) as entries:
                for entry in entries:
                    if not entry.name.endswith('.tex') or entry.path in valid:
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        valid[entry.path] = {
                            'original_filename': None,
                            'original_basename': entry.name,
                            'displayname': entry.name,
                            'language': 'latex',
                            'timestamp': entry.stat().st_mtime,
                        }
                    except OSError:
                        continue
        except OSError:
            pass
        return valid

    def update_manifest(self, document, temp_path):
        manifest = self.load_manifest()
        previous_info = manifest.get(temp_path, {})
        if not isinstance(previous_info, dict):
            previous_info = {}
        recovered_from = getattr(
            document, '_autosave_recovered_from',
            previous_info.get('recovered_from'))
        # original_filename 必须是文档当前的真实文件名。恢复副本仍未命名，
        # 不能把 recovered_from 混进来，否则下次启动会绕过 untitled_id，
        # 无法与会话恢复出的同一个副本匹配。
        original_filename = document.get_filename()
        original_untitled_id = (
            getattr(document, '_autosave_original_untitled_id', None)
            or getattr(document, '_untitled_id', None)
            or previous_info.get('original_untitled_id'))
        manifest[temp_path] = {
            'original_filename': original_filename,
            'original_basename': document.get_basename(),
            'displayname': document.get_displayname(),
            'language': document.get_document_type(),
            'timestamp': time.time(),
            'untitled_id': getattr(document, '_untitled_id', None),
            # 恢复副本仍是未命名文档，但保留其恢复来源供下次崩溃显示/匹配。
            'recovered_from': recovered_from,
            'original_untitled_id': original_untitled_id,
        }
        return self.save_manifest(manifest)

    def remove_from_manifest(self, document):
        '''兼容旧调用：仅删除该文档本次运行的清单条目。'''
        temp_path = self.get_temp_filename(document)
        manifest = self.load_manifest()
        if temp_path in manifest:
            del manifest[temp_path]
            self.save_manifest(manifest)

    # ---- 恢复延迟与退出清理 ----
    def mark_recovery_checked(self):
        self._recovery_check_complete = True

    def defer_recovery(self, manifest):
        '''保留这些条目：Cancel、恢复失败或尚未交给对话框处理。'''
        self._deferred_paths.update(manifest.keys())

    def _has_deferred_recovery(self):
        if not self._deferred_paths:
            return False
        return any(
            self._is_managed_path(temp_path) and os.path.isfile(temp_path)
            for temp_path in self._deferred_paths)

    def cleanup_on_normal_exit(self):
        '''正常退出前清理；存在明确保留或仍未保存的文档时跳过清理。

        返回 True 表示已清空。保存失败时不能因为走了退出流程就删除唯一
        的崩溃恢复副本，因此有 modified 文档时会尝试刷新备份并保留目录。
        '''
        modified_documents = []
        for document in list(self.workspace.open_documents):
            try:
                if document.source_buffer.get_modified():
                    modified_documents.append(document)
            except Exception:
                continue
        if modified_documents and self._is_enabled():
            for document in modified_documents:
                try:
                    self.write_temp_file(document)
                except Exception as error:
                    print(f'Warning: could not refresh autosave on exit: {error}', file=sys.stderr)

        # deferred 可能属于尚未处理的旧恢复条目；即使当前文档也有修改，
        # 上面的刷新已先保护最新正文，这里仍不能清空其余保留条目。
        if self._has_deferred_recovery():
            return False
        if not self._recovery_check_complete and self.get_recovery_manifest():
            return False
        if modified_documents:
            return False

        self.cancel_all_timers()
        self.cleanup_all()
        return True

    def discard_recovery(self, manifest):
        '''仅丢弃恢复对话框列出的条目，不影响本次运行的其他备份。'''
        all_removed = True
        for temp_path in list(manifest.keys()):
            if not self._remove_entry(temp_path):
                all_removed = False
        return all_removed

    def cleanup_all(self):
        '''清空 autosave 目录中的普通文件（含未列入 manifest 的残留）。

        只处理本功能专用目录的直接子文件，不跟随符号链接，也不递归删除。
        '''
        manifest = self.load_manifest()
        for temp_path in list(manifest.keys()):
            self._delete_temp_file(temp_path)
        try:
            with os.scandir(self.pathname) as entries:
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=False) or entry.is_symlink():
                            os.remove(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass
        self._temp_paths.clear()
        self._recovery_sources.clear()
        self._deferred_paths.clear()


def _prepend_bom_for_autosave(encoded_bytes, encoding):
    '''为 autosave 文件添加 BOM（如果原文件有 BOM）。'''
    enc = encoding.lower().replace('-', '_')
    if enc in ('utf_8', 'utf8'):
        return b'\xef\xbb\xbf' + encoded_bytes
    if enc in ('utf_16_le', 'utf16_le', 'utf_16le'):
        return b'\xff\xfe' + encoded_bytes
    if enc in ('utf_16_be', 'utf16_be', 'utf_16be'):
        return b'\xfe\xff' + encoded_bytes
    return encoded_bytes
