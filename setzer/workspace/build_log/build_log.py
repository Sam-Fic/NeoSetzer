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

import setzer.workspace.build_log.build_log_panel as build_log_panel
import setzer.workspace.build_log.build_log_states as build_log_states
from setzer.helpers.observable import Observable
from setzer.app.service_locator import ServiceLocator


class BuildLog(Observable):

    def __init__(self, workspace):
        Observable.__init__(self)
        self.workspace = workspace
        self.settings = ServiceLocator.get_settings()
        self.document = None

        self.items = list()

        # 底部面板：view 是 BuildLogPanel（装配 view+presenter+controller）。
        # 由主窗口的 BuildLogPlacement 负责挂到编辑器列或预览列宿主。
        self.view = build_log_panel.BuildLogPanel(
            ServiceLocator.get_main_window())
        self.view.wire(self)
        main_window = ServiceLocator.get_main_window()
        placement = getattr(main_window, 'build_log_placement', None)
        if placement is not None:
            placement.attach_panel(self.view)

    # ---- 三态（权威状态在 workspace，便于 6 个入口共用与持久化）----

    @property
    def is_open(self):
        '''面板是否可见（peek 也算）。用于抑制重复 toast。'''
        return self.workspace.get_build_log_state() != 'hidden'

    @property
    def is_expanded(self):
        '''面板是否完全展开（只有展开态才重建日志行）。'''
        return self.workspace.get_build_log_state() == 'expanded'

    def get_state(self):
        return self.workspace.get_build_log_state()

    def request_state(self, state, origin='user'):
        self.workspace.request_build_log_state(state, origin=origin)

    def on_build_log_update(self, build_system):
        if build_system.document == self.document:
            self.update_items(True)

    def set_document(self, document):
        if document == self.document:
            return

        if self.document is not None:
            self.document.build_system.disconnect(
                'build_log_update', self.on_build_log_update)

        self.document = document
        # document 可能为 None（最后一个文档关闭）。此时仅清空 items 引用。
        if document is None:
            self.items = list()
            self.add_change_code('build_log_finished_adding', False)
            return
        self.update_items()
        self.document.build_system.connect(
            'build_log_update', self.on_build_log_update)

    def update_items(self, just_built=False):
        self.items = self.document.build_system.build_log_data['items']
        self.signal_finish_adding()

        if not just_built:
            return

        build_system = self.document.build_system
        is_auto = getattr(build_system, 'is_auto_build', False)
        mode = self.settings.get_value(
            'preferences',
            'auto_build_autoshow_log' if is_auto else 'autoshow_build_log')
        counts = {
            'errors': build_system.get_error_count(),
            'warnings': build_system.get_warning_count(),
            'badboxes': build_system.get_badbox_count(),
        }
        decision = build_log_states.decide_state_after_build(
            state=self.workspace.get_build_log_state(),
            auto_shown=self.workspace.build_log_auto_shown,
            is_auto=is_auto,
            is_phitex_live=(build_system.is_phitex_live_build()
                            if is_auto else False),
            counts=counts,
            mode=mode,
        )
        if decision is not None:
            self.workspace.request_build_log_state(decision, origin='build')

    def signal_finish_adding(self):
        self.add_change_code(
            'build_log_finished_adding',
            self.document.build_system.document_has_been_built)

    def has_items(self, types='all'):
        return self.count_items(types) > 0

    def count_items(self, types='all'):
        if self.document is None:
            return 0
        if types == 'errors':
            return self.document.build_system.get_error_count()
        elif types == 'errors_warnings':
            return (self.document.build_system.get_error_count()
                    + self.document.build_system.get_warning_count())
        elif types == 'all':
            return (self.document.build_system.get_error_count()
                    + self.document.build_system.get_warning_count()
                    + self.document.build_system.get_badbox_count())
        elif types == 'warnings':
            return self.document.build_system.get_warning_count()
        elif types == 'badboxes':
            return self.document.build_system.get_badbox_count()
        elif types == 'never':
            return 0
        return 0
