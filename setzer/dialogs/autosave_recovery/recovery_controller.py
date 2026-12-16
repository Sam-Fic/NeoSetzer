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

'''崩溃恢复的待处理状态与入口接线。

启动时若发现上次崩溃残留，不再弹模态框，而是把条目挂成「待处理」状态：
条目继续留在 autosave 的保护集合里（用户选择前不得丢弃恢复数据），同时
在窗口内给出非模态入口——

- 有所属文档的条目：显示在该文档的状态栏（复用「外部磁盘变更」先例）；
- 欢迎页：列出待处理条目，提供查看入口；
- 主菜单：永远可达的兜底入口。

用户点击入口后才会打开决策对话框（由调用方经 DialogLocator 呈现），
本模块不 import DialogLocator，避免 workspace → dialogs 的导入环。
'''

import os

from setzer.dialogs.autosave_recovery.recovery_service import RecoveryService


class RecoveryController(object):
    '''持有待处理的崩溃恢复条目，并刷新窗口内的非模态入口。'''

    # 状态变化广播码：欢迎页等界面只订阅这一个码，不直接依赖本控制器。
    CHANGE_CODE = 'recovery_state_changed'

    def __init__(self, workspace):
        self.workspace = workspace
        self.autosave = getattr(workspace, 'auto_save', None)
        self.service = RecoveryService(workspace, self.autosave)
        # temp_path -> info：本次待处理条目的快照。已处理（恢复或丢弃）
        # 的条目会从中移除，失败的条目保留，用户下次启动仍可再处理。
        self._pending = dict()
        workspace.connect('new_document', self.on_documents_changed)
        workspace.connect('document_removed', self.on_documents_changed)

    # ---- 待处理状态 ----

    @property
    def has_pending(self):
        return bool(self._pending)

    def entries(self):
        '''当前待处理条目（按时间倒序）。'''
        return self.service.entries()

    def set_pending(self, manifest, autosave=None):
        '''登记启动时发现的崩溃残留，刷新各处入口。

        manifest 是 autosave.get_recovery_manifest() 的返回值；调用方
        负责先 defer_recovery()，保证用户选择前这些备份不被删除。
        '''
        if autosave is not None:
            self.autosave = autosave
            self.service.autosave = autosave
        self._pending = dict(manifest or {})
        self._refresh()

    # ---- 用户决定 ----

    def restore_all(self):
        '''恢复全部可读条目；返回 (已处理, 仍待处理) 的路径列表。'''
        resolved, failed = self.service.restore_all()
        self._recompute_pending()
        self._refresh()
        return resolved, failed

    def discard_all(self):
        '''丢弃全部待处理条目（用户显式选择，不可逆）。'''
        self.service.discard_all()
        self._recompute_pending()
        self._refresh()

    def defer_all(self):
        '''稍后再说：条目全部保留，入口保持可见。'''
        self.service.defer_all()
        self._refresh()

    def refresh_after_decision(self):
        '''用户在对话框里做出决定后：重算待处理条目并刷新各处入口。'''
        self._recompute_pending()
        self._refresh()

    def _recompute_pending(self):
        '''只保留仍存在于清单与磁盘上的条目。

        恢复成功的条目其旧备份已被 adopt（换成新路径）或丢弃；失败或
        丢弃失败的条目原样留在磁盘上，继续待处理。
        '''
        if self.autosave is None:
            return
        manifest = self.autosave.load_manifest()
        remaining = dict()
        for temp_path, info in self._pending.items():
            if temp_path not in manifest:
                continue
            try:
                if not os.path.isfile(temp_path):
                    continue
            except OSError:
                continue
            remaining[temp_path] = info
        self._pending = remaining

    # ---- 入口刷新 ----

    def on_documents_changed(self, workspace, *args):
        '''文档增删会改变条目归属（所属文档打开或关闭）。'''
        if self.has_pending:
            self._refresh()

    def _refresh(self):
        self.service.set_manifest(self._pending)
        self._refresh_document_entries()
        self._refresh_action_state()
        self.workspace.add_change_code(self.CHANGE_CODE)

    def _refresh_document_entries(self):
        '''在所属文档的状态栏挂出常驻条目。

        状态栏属于所属内容：条目归哪个文档，就显示在哪个文档的状态栏，
        与「外部磁盘变更/删除」的先例一致。
        '''
        owners = dict()
        for entry in self.service.entries():
            document = self.service.matching_document(entry.info)
            if document is None:
                continue
            owners.setdefault(document, []).append(entry)

        for document in list(self.workspace.open_documents):
            statusbar = getattr(document, 'statusbar', None)
            if statusbar is None:
                continue
            owned = owners.get(document, [])
            if not owned:
                statusbar.clear_recovery_entry()
                continue
            names = ' · '.join(entry.displayname for entry in owned)
            statusbar.show_recovery_entry(
                _('Recovered unsaved changes'), names)

    def _refresh_action_state(self):
        '''主菜单兜底入口的启用态。

        有待处理条目才可用；无条目时灰显而非隐藏，避免菜单项随状态跳动。
        '''
        actions = getattr(self.workspace, 'actions', None)
        if actions is None:
            return
        action = actions.actions.get('recover-unsaved-documents')
        if action is None:
            return
        action.set_enabled(self.has_pending)
