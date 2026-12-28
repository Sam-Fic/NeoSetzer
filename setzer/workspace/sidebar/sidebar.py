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

import setzer.workspace.sidebar.document_structure_page.document_structure_page as document_structure_page
import setzer.workspace.sidebar.symbols_page.symbols_page as symbols_page
import setzer.workspace.sidebar.ai_page.ai_page as ai_page
import setzer.workspace.sidebar.document_structure_page.data_provider as data_provider
import setzer.workspace.sidebar.document_structure_page.files as files_section
import setzer.workspace.sidebar.document_structure_page.structure as structure_section
import setzer.workspace.sidebar.document_structure_page.labels as labels_section
import setzer.workspace.sidebar.document_structure_page.todos as todos_section
import setzer.workspace.sidebar.document_structure_page.bookmarks as bookmarks_section
import setzer.workspace.sidebar.git.git_section as git_section
import setzer.workspace.sidebar.git.git_page_viewgtk as git_page_viewgtk
import setzer.workspace.sidebar.document_stats.document_stats as document_stats_section
from setzer.app.service_locator import ServiceLocator
from setzer.vcs.git_repository import git_available


class Sidebar(object):

    def __init__(self, workspace):
        self.view = ServiceLocator.get_main_window().sidebar
        self.workspace = workspace

        self.data_provider = data_provider.DataProvider(self, workspace)

        self.create_document_structure_page()
        self.create_symbols_page()
        self.create_ai_page()
        self.create_git_page()
        self.create_collab_page()

        self.view.add_named(self.document_structure_page, 'document_structure')
        self.view.add_named(self.symbols_page.view, 'symbols')
        self.view.add_named(self.git_page, 'git')
        self.view.add_named(self.ai_page.view, 'ai_agent')
        self.view.add_named(self.collab_page, 'collaboration')

        # 各页工具栏各有一个面板切换器（图标档 + 当前档高亮），登记到 view
        # 由它统一同步；点击后把选中面板写回 workspace（供隐藏侧栏后恢复）。
        self.view.register_switch_group('document_structure', self.document_structure_page.switch_group)
        self.view.register_switch_group('symbols', self.symbols_page.view.switch_group)
        self.view.register_switch_group('git', self.git_page.switch_group)
        self.view.register_switch_group('ai_agent', self.ai_page.view.switch_group)
        self.view.register_switch_group('collaboration', self.collab_page.switch_group)
        for group in (self.document_structure_page.switch_group,
                      self.symbols_page.view.switch_group,
                      self.git_page.switch_group,
                      self.ai_page.view.switch_group,
                      self.collab_page.switch_group):
            group.connect('notify::active', self.on_panel_switch_changed)

        # 一次性连接：原先这三行写在 on_switch_button_clicked() 里，每次点击都会
        # 再挂一份，导致文档变更回调与 stats 定时器随点击次数重复触发。
        self.data_provider.connect('document_changed', self.on_document_changed)

        # Document Stats 定时器随可见性启停：切到 Symbols 页时暂停 stats 的
        # 1s/2s 定时器（stat + texcount spawn），回到 Structure 页时恢复。
        self.view.stack.connect('notify::visible-child', self.on_visible_child_changed)

        # AI Agent 总开关：关闭时把 AI 面板档位从切换器上摘掉。
        self.workspace.settings.connect('settings_changed', self.on_settings_changed)
        self.update_ai_panel_availability()
        self.update_git_panel_availability()
        self.update_collab_panel_availability()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item == 'ai_fix_enabled' or item is None:
            self.update_ai_panel_availability()
        if item in ('git_integration', 'git_sidebar_panel') or item is None:
            self.update_git_panel_availability()
        if item == 'collab_enabled' or item is None:
            self.update_collab_panel_availability()

    def update_collab_panel_availability(self):
        '''按实时协作总开关同步侧栏 Collaboration 档位的可见性。

        关闭时档位直接消失；若此刻正停在该页，落回 Document Structure，
        避免侧栏停在一个已不存在的面板上。'''
        from setzer.collab.availability import is_collab_enabled
        enabled = is_collab_enabled(self.workspace.settings)
        self.view.set_switch_option_visible('collaboration', enabled)
        if not enabled and getattr(self.workspace, 'show_collab', False):
            self.workspace.set_show_symbols_or_document_structure(False, True)

    def update_ai_panel_availability(self):
        '''按 AI Agent 开关同步侧栏 AI 面板的可见性。

        关闭时档位直接消失；若此刻正停在该页，落回 Document Structure，
        避免侧栏停在一个已不存在的面板上。'''
        from setzer.ai_fix.availability import is_ai_agent_enabled
        enabled = is_ai_agent_enabled(self.workspace.settings)
        self.view.set_switch_option_visible('ai_agent', enabled)
        if not enabled and self.workspace.show_ai_agent:
            self.workspace.set_show_symbols_or_document_structure(False, True)

    def update_git_panel_availability(self):
        '''按 Git 偏好同步侧栏 Git 面板档位的可见性。

        档位判据只有「Show the Git sidebar panel」+ git 可执行两项：
        git_integration 关闭 / 无文档 / 不在仓库内由页内空状态表达（档位
        常驻，点击过去能看到原因）。关闭时若正停在 git 页，落回
        Document Structure，避免侧栏停在一个已不存在的面板上。'''
        enabled = (self.workspace.settings.get_value('preferences', 'git_sidebar_panel')
                   and git_available())
        self.view.set_switch_option_visible('git', enabled)
        if not enabled and self.workspace.show_git:
            self.workspace.set_show_symbols_or_document_structure(False, True)

    def on_panel_switch_changed(self, group, pspec=None):
        '''某页工具栏上的切换器被点击：切到对应面板。'''
        if self.view._syncing_switch:
            return
        name = group.get_active_name()
        if name is None:
            return
        self.view.set_visible_child_name(name)
        # 同步当前面板到 workspace（拨动对应页的可见性布尔 + 记忆面板，
        # 使隐藏侧栏后能恢复上一次所处的面板）。
        self.workspace.activate_sidebar_page(name)
        self.view.stack.queue_draw()

    def on_visible_child_changed(self, stack, pspec):
        active = (stack.get_visible_child() is self.document_structure_page)
        self.document_stats_section.set_active(active)
        # Git 页可见性：切回该页时主动刷新一次，覆盖离开期间工作区里的
        # 外部改动（没有定时器轮询，只在可见性翻转时触发）。
        git_active = stack.get_visible_child() is self.git_page
        self.git_section.set_active(git_active)
        collab_active = stack.get_visible_child() is self.collab_page
        self.collab_page.set_active(collab_active)

    def on_document_changed(self, data_provider, document=None):
        # Observable 的 parameter 为 None 时只回调 self，最后一个文档关闭
        # 时 document 走默认值 None。
        if document is None:
            self.document_structure_page.show_no_document()
        else:
            self.document_structure_page.show_content()

    def create_document_structure_page(self):
        self.document_structure_page = document_structure_page.DocumentStructurePage()

        self.files_section = files_section.FilesSection(self.data_provider)
        self.document_structure_page.add_section('files', _('Files'), self.files_section.view)

        self.structure_section = structure_section.StructureSection(self.data_provider)
        self.document_structure_page.add_section('structure', _('Document Structure'), self.structure_section.view)

        self.bookmarks_section = bookmarks_section.BookmarksSection(self.workspace)
        self.document_structure_page.add_section('bookmarks', _('Bookmarks'), self.bookmarks_section.view)

        self.labels_section = labels_section.LabelsSection(self.data_provider)
        self.document_structure_page.add_section('labels', _('Labels'), self.labels_section.view)

        self.todos_section = todos_section.TodosSection(self.data_provider)
        self.document_structure_page.add_section('todos', _('To-Dos'), self.todos_section.view)

        # Git 面板（#443）：原为 To-Dos 与 Document Stats 之间的分区，现已
        # 升级为独立面板页（create_git_page），此处只保留 Document Stats。
        self.document_stats_section = document_stats_section.DocumentStats(self.workspace)
        self.document_stats_section.set_group(
            self.document_structure_page.add_section('stats', _('Document Stats'), self.document_stats_section.view))

    def create_symbols_page(self):
        self.symbols_page = symbols_page.SymbolsPage(self.workspace)

    def create_ai_page(self):
        self.ai_page = ai_page.AiPage(self.workspace)

    def create_git_page(self):
        '''Git 独立面板页：视图（工具栏 + 卡片）与控制器在此组装。

        控制器仍叫 git_section（历史命名）；其 view 是纯内容组件，
        GitPageView 本身即页面 widget（工具栏 + 卡片容器），与
        document_structure_page 同样直接作为 stack 子页。'''
        self.git_section = git_section.GitSection(self.workspace)
        self.git_page = git_page_viewgtk.GitPageView(self.git_section.view)

    def create_collab_page(self):
        from setzer.workspace.sidebar.collab_page.collab_page import CollabPage
        self.collab_page = CollabPage(self.workspace)


