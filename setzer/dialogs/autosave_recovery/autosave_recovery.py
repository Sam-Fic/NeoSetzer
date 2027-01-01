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

'''崩溃恢复的决策对话框。

只在用户主动点击恢复入口后打开：对话框是用户明确操作的直接结果，启动
时不再弹窗（见 docs/ui-guidelines.md §7「打断的边界」）。恢复数据本身
由 RecoveryService 持有，本类只是它的一个视图。
'''

import sys

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers.ellipsize import ellipsize_row_title
from setzer.helpers import path as path_helpers


class AutosaveRecoveryDialog(object):
    '''崩溃恢复的决策对话框：恢复全部 / 丢弃全部 / 稍后再说。

    入口（状态栏条目、欢迎页区块、主菜单项）由用户点击后调用 present()；
    启动时的检查只挂出入口，不再自动弹窗。
    '''

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.service = None
        self.view = None

    def present(self, service=None):
        '''打开决策对话框。service 缺省时取 workspace 上的恢复服务。'''
        if service is None:
            recovery = getattr(self.workspace, 'recovery', None)
            service = getattr(recovery, 'service', None)
        if service is None:
            return
        entries = service.entries()
        if not entries:
            return
        self.service = service
        self.setup(entries)
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def setup(self, entries):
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
        for entry in entries:
            row = Adw.ActionRow()
            row.set_title(entry.displayname)
            row.set_subtitle(entry.time_str)
            # 文件名可能很长：单行中间省略，完整名称见 tooltip。
            ellipsize_row_title(row)
            row.set_tooltip_text(path_helpers.collapse_home(entry.displayname))
            row.set_activatable(False)
            listbox.append(row)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_height(True)
        scrolled.set_max_content_height(UIZoomManager.scale_px(260))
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
        service = self.service
        if service is None:
            return
        try:
            if response_id == 'restore_all':
                service.restore_all()
            elif response_id == 'discard_all':
                service.discard_all()
            else:
                # Cancel：保留文件和 manifest，下次启动继续提供恢复入口；
                # 本次正常退出也不能把用户选择「稍后处理」的条目清掉。
                service.defer_all()
        except Exception as error:
            print(f'Warning: autosave recovery action failed: {error}', file=sys.stderr)
        # 用户做出决定后重算待处理条目并刷新各处入口。
        recovery = getattr(self.workspace, 'recovery', None)
        if recovery is not None:
            recovery.refresh_after_decision()
