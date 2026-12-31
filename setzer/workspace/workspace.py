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
gi.require_version('Adw', '1')
from gi.repository import GLib, Adw
import os
import os.path
import sys
import threading
import time
import uuid
import weakref

from setzer.document.document import Document
from setzer.helpers.file_load_failure import (
    LOAD_FAILURE_MISSING, LOAD_FAILURE_NO_FILENAME, LOAD_FAILURE_UNREADABLE,
    describe_file_load_failure,
)
from setzer.document.magic_comments import (
    MAX_MAGIC_COMMENT_LINES,
    parse_magic_comments,
    resolve_root_filename,
)
from setzer.project.build_configuration import ProjectBuildConfiguration
from setzer.workspace import document_capabilities
import setzer.document.build_system.build_system as build_system
import setzer.document.build_system.typst.typst_build_system as typst_build_system
import setzer.document.build_widget.build_widget as build_widget
import setzer.document.preview.preview as preview
import setzer.typst.lsp.client as typst_lsp_client
import setzer.typst.lsp.ui as typst_lsp_ui
import setzer.typst.preview.web_preview as typst_web_preview
from setzer.helpers import gtk_containers
from setzer.helpers import toast
from setzer.helpers import path as path_helpers
from setzer.helpers.observable import Observable
from setzer.helpers.persistence import (
    atomic_write_text, load_json, save_json, migrate_pickle_to_json,
    try_migrate_session_file_pickle,
)
from setzer.widgets.search_highlight import escape_markup
import setzer.workspace.workspace_presenter as workspace_presenter
import setzer.workspace.workspace_controller as workspace_controller
import setzer.workspace.preview_panel.preview_panel as preview_panel
import setzer.workspace.help_panel.help_panel as help_panel
import setzer.workspace.help_window.help_window as help_window
import setzer.workspace.pdf_preview_window.pdf_preview_window as pdf_preview_window
import setzer.workspace.agent_terminal_window.agent_terminal_window as agent_terminal_window
import setzer.workspace.welcome_screen.welcome_screen as welcome_screen
import setzer.workspace.headerbar.headerbar as headerbar
import setzer.workspace.sidebar.sidebar as sidebar
import setzer.workspace.shortcutsbar.shortcutsbar as shortcutsbar
import setzer.workspace.build_log.build_log as build_log
import setzer.workspace.build_log.build_log_states as build_log_states
import setzer.workspace.actions.actions as actions
from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.collab.availability import is_collab_enabled
from setzer.vcs.git_repository import git_available
import setzer.workspace.context_menu.context_menu as context_menu
import setzer.workspace.tab_context_menu as tab_context_menu
import setzer.workspace.auto_build.auto_build as auto_build
import setzer.workspace.auto_save.auto_save as auto_save
from setzer.dialogs.autosave_recovery import recovery_controller
from setzer.app.service_locator import ServiceLocator
from setzer.settings.document_settings import DocumentSettings
from setzer.app.latex_db import LaTeXDB


class Workspace(Observable):
    ''' A workspace contains a user's open documents. '''

    # 工作区变化常成批出现（会话恢复、连续切换文档、滚动），将其合并为
    # 一次原子 JSON 快照，既减少 I/O 又显著缩短异常退出时的状态丢失窗口。
    PERSISTENCE_DELAY_MS = 1000
    ANNOTATION_REFRESH_DELAY_MS = 300

    def __init__(self):
        Observable.__init__(self)
        self.pathname = ServiceLocator.get_config_folder()
        self._persistence_source_id = None
        self._document_state_handlers = dict()
        self._annotation_models = dict()
        self._annotation_refresh_ids = dict()
        self._next_annotation_number = 1

        self.open_documents = list()
        self.open_latex_documents = list()
        self.open_typst_documents = list()
        self.root_document = None
        # 每个工程各自记住显式 Root。root_document / typst_root_document 始终
        # 是当前活动文档所属工程的 Root，旧代码读取这两个字段时不会跨工程。
        self._root_documents = dict()
        self._typst_root_documents = dict()
        # 用户通过 Open a Folder 显式打开的目录是更强的工程边界；仅靠
        # main.tex 所在目录无法覆盖主文档位于 src/、章节位于 chapters/ 的布局。
        self.project_directories = list()
        self._project_folder_cache = dict()
        # Typst 的显式主文档与 LaTeX root 分开保存：两种项目可以同时打开，
        # 共用一个 root_document 会互相覆盖。
        self.typst_root_document = None
        self.recently_opened_documents = dict()
        self.pinned_recent_documents = set()
        # 本次进程是否已把最近文档历史从磁盘读回。save_to_disk 用它判断能否
        # 安全地用内存里的列表覆盖文件（见 _recent_data_for_save）。
        self._recent_loaded = False

        self.active_document = None
        # VS Code 风格最近使用标签栈：越靠后越近。普通激活立即更新；
        # Ctrl+Tab 循环期间只移动活动指针，不逐项改写历史，松开 Ctrl 后
        # 由 confirm_document_switch() 一次性提交最终顺序。
        self._document_mru = []
        self._document_switch_cycling = False
        self._document_switch_direction = 0

        # 已确认关闭的文档集合：程序批量关闭路径（如 hamburger 会话恢复
        # 的 discard_all / 单文档 discard）已让用户确认过，调 remove_document
        # 时传 confirmed=True 标记，WorkspacePresenter 的 close-page handler
        # 见到会直接移除而不再弹 confirm 对话框，避免重复确认。
        # 正常在 document_removed 通知结束后立即 discard；WeakSet 再兜底，
        # 防止异常/重入路径遗留强引用导致整份 Document 无法回收。
        self._confirmed_closes = weakref.WeakSet()

        self.session_file_opened = None

        self.settings = ServiceLocator.get_settings()
        self._phitex_session_retention_applied = False
        # 右侧预览/帮助在窄窗自动收起期间的状态是临时的，不写入 window_state。
        # 左侧栏的开/关按普通开关语义正常持久化，不在此冻结。由
        # WorkspacePresenter 在折叠/展开时开关。
        self._pane_state_transient = {'sidebar': False, 'preview': False}

        self.build_log_state = self.settings.get_value(
            'window_state', 'build_log_state')
        if self.build_log_state not in build_log_states.VALID_STATES:
            self.build_log_state = 'hidden'
        # 当前可见是否由构建自动打开（运行时，不持久化）。用户手动打开后
        # 置 False，后续成功构建不再自动关闭它。
        self.build_log_auto_shown = False
        self.show_preview = self.settings.get_value('window_state', 'show_preview')
        self.show_symbols = self.settings.get_value('window_state', 'show_symbols')
        self.show_document_structure = self.settings.get_value('window_state', 'show_document_structure')
        # AI Agent 总开关（Preferences → AI Settings）关闭时，入口在界面上
        # 全部消失：这里把持久化的面板状态一并压平，避免会话恢复把侧栏
        # 停在一个已不存在的面板上。
        self.show_ai_agent = (self.settings.get_value('window_state', 'show_ai_agent')
                              and is_ai_agent_enabled(self.settings))
        # Git 页同理：档位判据不满足（面板偏好关 / git 未安装）时压平，
        # 避免会话恢复把侧栏停在一个已不存在的面板上。git_integration 偏好
        # 不影响档位存在，只改变页内状态，不参与这里。
        self.show_git = (self.settings.get_value('window_state', 'show_git')
                         and self.settings.get_value('preferences', 'git_sidebar_panel')
                         and git_available())
        # 实时协作总开关关闭时同样压平，避免会话恢复把侧栏停在已隐藏的面板。
        self.show_collab = (bool(
            self.settings.get_value('window_state', 'show_collab'))
            and is_collab_enabled(self.settings))
        if self.show_collab:
            self.show_symbols = False
            self.show_document_structure = False
            self.show_ai_agent = False
            self.show_git = False

        # 记忆上次侧栏面板（隐藏后再次显示时恢复）。与 show_*/show_document_structure
        # 解耦：后者在隐藏时被清成 False（仅用于驱动可见性），本属性持久化"上次选了哪个"。
        self.sidebar_page = self.settings.get_value('window_state', 'sidebar_page')
        if self.sidebar_page not in ('symbols', 'document_structure', 'ai_agent', 'git', 'collaboration'):
            # 值损坏 / 来自更早版本时的兜底，与 settings 默认保持一致。
            self.sidebar_page = 'document_structure'
        elif ((self.sidebar_page == 'ai_agent' and not is_ai_agent_enabled(self.settings))
              or (self.sidebar_page == 'git'
                  and not (self.settings.get_value('preferences', 'git_sidebar_panel')
                           and git_available()))
              or (self.sidebar_page == 'collaboration'
                  and not is_collab_enabled(self.settings))):
            # AI Agent / Git / Collaboration 面板不存在时，记忆值回落到结构页。
            self.sidebar_page = 'document_structure'

        # PDF 预览布局状态：是否弹出独立窗口、独立窗口是否系统全屏、是否全窗口
        # 预览演示。三者互斥且跨会话持久化（preview_* 键），启动恢复在文档就绪
        # 后由 restore_preview_state() 执行；独立窗口的大小/位置仍不持久化。
        # pdf_preview_window 懒创建（首次 pop_out 时构造），收回时仅隐藏不销毁，
        # 保留本次会话内的几何状态便于再次弹出。
        # 注意：pop_out 的自动收栏不应污染侧栏显隐偏好（由 _persist_pane_state
        # 在弹出期间跳过 show_preview 写入），退出时保留弹出前的显隐值，
        # 收回时按快照恢复。
        self.preview_popped_out = False
        self.pdf_preview_window = None
        self.preview_presentation = False
        self._show_preview_before_popout = None

        # 帮助是独立参考资料窗口（不是右栏的一页）：懒创建单例，关窗只隐藏。
        # 与预览不同，它的显隐不持久化、也不参与任何分栏状态——资料窗口
        # 没有"上次开着"的语义，重启后安静地不存在才对。
        self.help_window = None
        # 协作评论与聊天非模态单例窗口：同样懒创建、关窗只隐藏、不持久化显隐。
        self.collab_discuss_window = None

        self._loading_count = 0

        # Agent 终端弹出独立窗口状态（同 preview 弹出模式，不跨会话持久化）。
        # 会话/发送器懒创建：VTE 不可用或用户从未用过 AI 功能时零开销。
        self.agent_terminal_popped_out = False
        self.agent_terminal_window = None
        self._agent_sessions = None
        self._external_agent_sessions = None
        self._annotation_sender = None
        # TeXWerk 实时协作会话（懒创建；None 时所有协作钩子零开销跳过）。
        self._collab_session = None

        # Actions 必须在 Workspace 构造期就建立：DialogLocator.init_dialogs()
        # 在 activate() 中早于 init_workspace_controller() 调用，而命令面板等
        # 对话框构造时即依赖 self.actions（如 CommandCatalog(workspace.actions)）。
        # init_workspace_controller() 会复用此实例，不再重建。
        self.actions = actions.Actions(self)

    def _loading_start(self):
        '''开始加载：计数器+1并发射信号。'''
        self._loading_count += 1
        self.add_change_code('loading-started')

    def _loading_finish(self):
        '''结束加载：计数器-1并发射信号（计数器归零时才发）。'''
        if self._loading_count > 0:
            self._loading_count -= 1
        if self._loading_count == 0:
            self.add_change_code('loading-finished')

    def _on_document_loading(self, document, action):
        '''文档加载回调：由 document._load_file_content 调用。'''
        if action == 'start':
            self._loading_start()
        elif action == 'finish':
            self._loading_finish()

    def init_workspace_controller(self):
        # 缓存 main_window 引用：PdfPreviewWindow 等子组件通过 workspace.main_window
        # 访问（避免每处都 ServiceLocator.get_main_window()，且便于测试 mock）。
        self.main_window = ServiceLocator.get_main_window()
        self.welcome_screen = welcome_screen.WelcomeScreen(self)
        self.sidebar = sidebar.Sidebar(self)
        # self.actions 已在 __init__ 中建立，此处复用（不再 new 一份），
        # 避免覆盖掉 DialogLocator 等已持有引用的实例。
        self.shortcutsbar = shortcutsbar.ShortcutsBar(self)
        self.context_menu = context_menu.ContextMenu(self)
        # 必须先于 presenter：WorkspacePresenter.__init__ → setup_paneds()
        # → apply_build_log_state() 会读取 workspace.build_log。
        self.build_log = build_log.BuildLog(self)
        self.presenter = workspace_presenter.WorkspacePresenter(self)
        self.headerbar = headerbar.HeaderBar(self)
        self.preview_panel = preview_panel.PreviewPanel(self)
        self.help_panel = help_panel.HelpPanel(self)
        self.auto_build = auto_build.AutoBuild(self)
        self.auto_save = auto_save.AutoSave(self)
        # 崩溃恢复的待处理状态：启动时发现的残留挂成窗口内非模态入口，
        # 用户做出选择前恢复数据一律保留（见 auto_save 的保护集合）。
        self.recovery = recovery_controller.RecoveryController(self)
        self.controller = workspace_controller.WorkspaceController(self)
        # 标签条右键菜单（固定/关闭标签页）：依赖 main_window 与 presenter，
        # 在两者就绪后创建。
        self.tab_context_menu = tab_context_menu.TabContextMenu(self)

    def open_document_by_filename_with_spinner(self, filename):
        '''用户触发的打开文档：先显示 spinner，延迟约一帧再执行实际打开。

        与直接调用 open_document_by_filename 的区别：
        - 显示 spinner 后用 timeout 延迟，确保 spinner 渲染出来再执行重操作
          （create_document_from_filename 会读盘 + 创建 GTK 组件，阻塞主线程）。
          16ms ≈ 60Hz 下一帧：spinner 能画出第一帧即可，不再固定多等 200ms。
        - fire-and-forget：不返回 document（用户交互场景无需同步拿返回值）。
        供对话框、最近文档、欢迎页等用户入口调用。编程式打开
        （sidebar include 跳转、build log 反向同步等）仍用同步的
        open_document_by_filename，因为它们需要立即拿到 document 引用。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is not None and hasattr(main_window, 'show_loading_spinner'):
            main_window.show_loading_spinner()
            GLib.timeout_add(16, self._do_open_document_by_filename, filename)
        else:
            self.open_document_by_filename(filename, notify_if_already_open=True)

    def _do_open_document_by_filename(self, filename):
        '''timeout 回调：spinner 已渲染后执行实际的文档打开。'''
        # 本入口只服务用户显式打开的动作（最近文档/欢迎页/重开已关闭文档），
        # 目标已在标签页里时提示「已打开」，读盘失败时说明原因。
        previous_active_document = self.active_document
        opened_document = None
        try:
            opened_document = self.open_document_by_filename(
                filename, notify_if_already_open=True, notify_on_failure=True)
        finally:
            # 成功切换到其他文档时，遮罩由激活后的 _deferred_post_activate
            # 关闭。重复打开当前文档不会发射激活信号，失败或异常也不会产生
            # 新激活，这些路径必须在这里收尾，否则全屏 loading 会一直挡住
            # 错误提示和窗口内容。
            if (opened_document is None
                    or opened_document is previous_active_document):
                main_window = ServiceLocator.get_main_window()
                if (main_window is not None
                        and hasattr(main_window, 'hide_loading_spinner')):
                    main_window.hide_loading_spinner()
        return False

    def open_document_by_filename(self, filename, notify_if_already_open=False,
                                  notify_on_failure=False):
        '''打开（或切换激活）文档。

        notify_if_already_open 只给用户显式发起的打开用（文件选择器、最近文档、
        欢迎页、重新打开已关闭文档）：目标已在标签页中时弹 toast 说明。
        编程式跳转（synctex 反向同步、侧栏 include、结构树、build log、
        AI 批注映射）必须保持静默——切换标签页本身就是反馈，而双向跳转
        每次都会命中已打开的文档，toast 会不停打断操作。

        notify_on_failure 同样只给用户显式打开用：读盘失败（当前无法访问 /
        存在但不可读）时弹 toast 并给重试入口，否则只有日志，
        界面看起来什么都没发生。批量入口需要逐文件结果时不要打开它，
        改用 open_files_from_user 统一汇总。
        '''
        if filename == None: return None

        document_candidate = self.get_document_by_filename(filename)
        if document_candidate != None:
            self.set_active_document(document_candidate)
            if notify_if_already_open:
                main_window = ServiceLocator.get_main_window()
                if main_window and hasattr(main_window, 'toast_overlay'):
                    GLib.idle_add(self._do_show_toast, main_window,
                        _('{name} is already open').format(name=os.path.basename(filename)))
            return document_candidate
        else:
            document, failure = self.open_document_for_user(filename)
            if document is not None:
                self.set_active_document(document)
            elif notify_on_failure and failure is not None:
                self._notify_open_failure(filename, failure)
            return document

    def open_document_for_user(self, filename):
        '''用户显式打开单个文件，返回 (document, failure)。

        failure 为 None 表示成功（或文件已在标签页里，此时 document 非 None）。
        失败时 document 为 None、failure 是 populate_from_filename 写出的
        {'reason', 'error'}；不弹提示，由调用方汇总后统一反馈。
        '''
        if filename == None:
            return None, {'reason': LOAD_FAILURE_NO_FILENAME, 'error': None}
        document_candidate = self.get_document_by_filename(filename)
        if document_candidate is not None:
            self.set_active_document(document_candidate)
            return document_candidate, None
        failure = {}
        document = self.create_document_from_filename(filename, failure=failure)
        if document is None:
            return None, failure or {'reason': LOAD_FAILURE_MISSING,
                                     'error': None}
        self.set_active_document(document)
        return document, None

    def _notify_open_failure(self, filename, failure):
        '''用户显式打开失败：一条说明原因的 toast。

        「无法访问」与「读不了」都给「重试」，挂载、网络或权限恢复后不用
        再走一遍文件选择器。用文件名为 key 节流，同一路径的反复尝试不会
        叠成一串。打开失败不会移除最近记录或置顶。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is None or not hasattr(main_window, 'toast_overlay'):
            return
        reason = failure.get('reason') if failure else None
        message = describe_file_load_failure(
            filename, reason, failure.get('error') if failure else None)
        overlay = main_window.toast_overlay

        def on_retry():
            # toast 回调发生在主循环里，spinner 路径能正常再走一帧。
            self.open_document_by_filename_with_spinner(filename)

        def show():
            if reason == LOAD_FAILURE_UNREADABLE:
                toast.show(message, timeout=0, key=filename, overlay=overlay,
                           button_label=_('Retry'), on_button_clicked=on_retry)
            else:
                toast.show(message, timeout=8, key=filename, overlay=overlay,
                           button_label=_('Retry'), on_button_clicked=on_retry)

        # loading spinner 的隐藏走 idle，直接加 toast 会被同一轮清理顶掉。
        GLib.idle_add(show)

    def open_files_from_user(self, filenames):
        '''文件选择器批量打开的公共入口，返回失败项 [(filename, failure)]。

        逐个文件独立处理：单个文件失败不中断其余打开（会话恢复、工程根
        推断等副作用保持原样）。打开完成后选中最先成功打开的文档。
        失败清单交给调用方汇总成一条提示——逐个弹 toast 在多选时太吵。
        '''
        failed = []
        first_opened = None
        for filename in filenames:
            document, failure = self.open_document_for_user(filename)
            if document is None:
                failed.append((filename, failure))
            elif first_opened is None:
                first_opened = document
        if first_opened is not None:
            self.set_active_document(first_opened)
        return failed

    def switch_document_mru(self, direction=1):
        '''Ctrl+Tab / Ctrl+Shift+Tab：在最近使用栈中循环。

        direction=1 向更早使用的文档移动，-1 反向。第一次按键冻结当前
        MRU，后续重复键沿同一顺序移动；普通标签点击会结束循环并提交。
        '''
        mru = getattr(self, '_document_mru', ())
        documents = [d for d in mru if d in self.open_documents]
        # 兼容会话恢复或测试直接设置 active_document 的情况。
        for document in self.open_documents:
            if document not in documents:
                documents.insert(0, document)
        if len(documents) < 2:
            return
        active = self.active_document
        if active not in documents:
            active = documents[-1]
        if not getattr(self, '_document_switch_cycling', False):
            self._document_switch_cycling = True
            self._document_switch_direction = 1 if direction >= 0 else -1
            self._document_switch_base = list(documents)
            try:
                index = documents.index(active)
            except ValueError:
                index = len(documents) - 1
            self._document_switch_index = index
        else:
            step = 1 if direction >= 0 else -1
            if step != self._document_switch_direction:
                # 反向键视为从当前位置反向，不重置基准栈。
                self._document_switch_direction = step
            self._document_switch_index = getattr(
                self, '_document_switch_index', documents.index(active))
        base = getattr(self, '_document_switch_base', documents)
        step = self._document_switch_direction
        # MRU 按“旧 → 新”存储：正向(+1)向旧移动，索引递减；
        # 反向(-1)向新移动，索引递增。
        self._document_switch_index = (
            self._document_switch_index - step) % len(base)
        target = base[self._document_switch_index]
        if target is not active:
            self.set_active_document(target, _mru_cycle=True)

    def confirm_document_switch(self):
        '''Ctrl 释放或用户进行普通导航后，提交循环结束时的 MRU。'''
        if not getattr(self, '_document_switch_cycling', False):
            return
        active = self.active_document
        self._document_switch_cycling = False
        self._document_switch_direction = 0
        self._document_mru = [
            d for d in getattr(self, '_document_mru', ())
            if d in self.open_documents]
        if active in self._document_mru:
            self._document_mru.remove(active)
        if active is not None:
            self._document_mru.append(active)

    def _note_document_activated(self, document, mru_cycle=False):
        if mru_cycle and getattr(self, '_document_switch_cycling', False):
            return
        if getattr(self, '_document_switch_cycling', False):
            self.confirm_document_switch()
        if not hasattr(self, '_document_mru'):
            self._document_mru = []
        if document in self._document_mru:
            self._document_mru.remove(document)
        if document is not None:
            self._document_mru.append(document)

    def switch_to_earliest_open_document(self):
        # 保留旧 API 名称；新快捷键使用 switch_document_mru。
        self.switch_document_mru(1)

    def jump_to_synctex_position(self, document, position):
        '''反查落点统一入口：同文件直接定位；被 include 的子文件打开后定位。

        position 的 line 为 0-based（set_synctex_position 约定）。build_system
        的 build-mode 反查与预览 Ctrl+点击直查共用本方法。

        两条分支都必须让目标文档成为活动文档：
        - 跨文件：open_document_by_filename 内部已 set_active_document。
        - 同文件：document 是**预览所属**文档（多文件工程里是 root），用户
          可能正停在子文件的标签页；只挪光标不切标签页，就是「点了没反应」。

        同文件分支要求 document 仍在 open_documents 里：反查在后台线程查
        synctex（≤5s 超时）后经 idle 投递，期间预览所属文档可能已被关闭，
        拿到的对象是僵尸——僵尸不走 set_active_document，落到按文件名
        重开/激活的分支（文件还在就重开标签，没了就静默忽略）。
        '''
        target = position['filename']
        current = document.get_filename()
        # synctex 1.5 实测 Input 恒为绝对路径，但可能带 `./` 段，必须
        # normpath 后比较；normcase 兜 Windows 大小写盘符；realpath 兜
        # symlink 段（synctex 侧可能是 realpath 形式，裸 normpath 会误判
        # 成两个文件，随后把已打开的文件再开一个标签页）。
        same_file = False
        if current is not None and target is not None:
            same_file = (os.path.normcase(os.path.normpath(target))
                         == os.path.normcase(os.path.normpath(current)))
            if not same_file:
                same_file = os.path.realpath(target) == os.path.realpath(current)
        if same_file and document in self.open_documents:
            self.set_active_document(document)
            # set_active_document 会为会话恢复的轻量文档补挂工具链，故在
            # 其后取 build_system；仍用 getattr 守卫，与跨文件分支对称。
            build_system = getattr(document, 'build_system', None)
            synctex_end = None
            if build_system is not None:
                synctex_end = build_system.set_synctex_position(document, position)
            # 光标已由 set_synctex_position 按块吸附 + 词级精修落好，这里只做
            # 「展开该行的折叠 + 居中」；漏斗必须在块吸附之后，否则展开的是
            # synctex 报的原始边界行而非真正落点行。
            reveal_args = ({'end_offset': synctex_end}
                           if isinstance(synctex_end, int)
                           and not isinstance(synctex_end, bool) else {})
            document.reveal_cursor(mode='center', **reveal_args)
            return
        if target is not None and os.path.isfile(target):
            # synctex 指哪打哪：显式 root / magic root / 无 root 一视同仁。
            # 曾经用 (not root_is_set or is_root) 拦一道，结果「在子文件里
            # 点击属于 main 的正文」时整条跳转被静默丢弃。
            # 反向同步先按 realpath 扫已打开文档，避免符号链接或大小写
            # 变体直接走到 open_document_by_filename 再开一个重复标签页。
            target_document = None
            for candidate in self.open_documents:
                candidate_filename = candidate.get_filename()
                if candidate_filename is not None and os.path.realpath(
                        candidate_filename) == os.path.realpath(target):
                    target_document = candidate
                    break
            if target_document is None:
                target_document = self.open_document_by_filename(target)
            if target_document is not None:
                self.set_active_document(target_document)
                build_system = getattr(target_document, 'build_system', None)
                if build_system is not None:
                    synctex_end = build_system.set_synctex_position(
                        target_document, position)
                    reveal_args = ({'end_offset': synctex_end}
                                   if isinstance(synctex_end, int)
                                   and not isinstance(synctex_end, bool) else {})
                    target_document.reveal_cursor(mode='center', **reveal_args)

    def allocate_annotation_number(self):
        '''分配工作区内单调递增、删除后不回收的可见批注编号。'''
        number = self._next_annotation_number
        self._next_annotation_number += 1
        return number

    def add_document(self, document):
        if document in self.open_documents: return False

        annotations = getattr(document, 'ai_annotations', None)
        if annotations is not None:
            annotations.set_number_allocator(self.allocate_annotation_number)

        if document.get_filename() == None:
            increment = ServiceLocator.get_increment('untitled_documents_added')
            document.set_displayname(_('Untitled Document {number}').format(number=str(increment)))

        self.open_documents.append(document)
        if document.is_latex_document():
            self.open_latex_documents.append(document)
        elif getattr(document, 'is_typst_document', lambda: False)() is True:
            self.open_typst_documents.append(document)
        self._watch_document_state(document)
        DocumentSettings.load_document_state(document)
        # 新标签加入已设置 Root 的工程时，立即恢复该工程的 Root 标记。
        apply_root_states = getattr(self, '_apply_active_root_states', None)
        if callable(apply_root_states):
            apply_root_states()
        self.add_change_code('new_document', document)
        self.add_change_code('ai_annotations_changed', document)
        # 新打开的 LaTeX 文档若已有根文档日志（如会话恢复后），立即同步其
        # 错误/警告高亮，避免要等下一次编译才显示。
        buildable_check = getattr(document, 'is_buildable_document', None)
        if callable(buildable_check) and buildable_check():
            document.update_build_diagnostics()
        self.update_recently_opened_document(document.get_filename(), notify=True)
        # 刷新 LaTeXDB 的 label/bibitem 数据库（事件驱动，替代原 3 秒轮询）。
        # 去抖：会话恢复连续打开 N 个文档时，N 次 schedule 仅触发 1 次
        # parse_included_files（idle 合并），避免 N 次全量 stat/read 扫描。
        LaTeXDB.schedule_parse_included_files()
        self.schedule_persistence()

    def remove_document(self, document, confirmed=False):
        # 幂等守卫：确认对话框挂起期间，同一文档可能已被其它路径移除
        # （如外部删除对话框 / 批量关闭），重入调用会让
        # open_documents.remove 抛 ValueError。
        if document not in self.open_documents:
            return
        # 关闭也计作一次使用：刷新最近使用时间，让刚关闭的文档回到
        # Recent Documents 顶部。即使文件此刻已不可访问，记录也保留。
        filename = document.get_filename()
        if filename is not None:
            self.update_recently_opened_document(filename)
        self._unwatch_document_state(document)
        if document.is_latex_document() or getattr(
                document, 'is_typst_document', lambda: False)():
            self._remove_root_document(document)
        DocumentSettings.save_document_state(document)

        # 关闭后不再进行文档磁盘状态轮询。
        try:
            document.controller.shutdown()
        except Exception as e:
            print(f'Warning: document.controller.shutdown() failed: {e}', file=sys.stderr)

        # 断开 settings / style_manager 单例信号连接 + 取消挂起的
        # _init_deferred_features idle 回调。详见 Document.shutdown 文档。
        try:
            document.shutdown()
        except Exception as e:
            print(f'Warning: document.shutdown() failed: {e}', file=sys.stderr)

        self.open_documents.remove(document)
        is_buildable = getattr(document, 'is_buildable_document', None)
        if not callable(is_buildable):
            is_buildable = document.is_latex_document
        if is_buildable():
            if document.is_latex_document():
                self.open_latex_documents.remove(document)
            else:
                self.open_typst_documents.remove(document)
            # build_system / preview 可能尚未挂接（会话恢复的非活跃文档在
            # 激活前不建 toolchain），用 getattr 守卫避免 AttributeError。
            doc_build_system = getattr(document, 'build_system', None)
            if doc_build_system is not None:
                try:
                    doc_build_system.shutdown()
                except Exception as e:
                    print(f'Warning: document.build_system.shutdown() failed: {e}', file=sys.stderr)
            doc_preview = getattr(document, 'preview', None)
            if doc_preview is not None:
                try:
                    doc_preview.page_renderer.shutdown()
                except Exception as e:
                    print(f'Warning: document.preview.page_renderer.shutdown() failed: {e}', file=sys.stderr)
        self._document_mru = [d for d in self._document_mru if d is not document]
        if getattr(self, '_document_switch_cycling', False):
            self.confirm_document_switch()
        if self.active_document == document:
            candidate = self.get_last_active_document()
            if candidate == None:
                self.set_active_document(None)
            else:
                self.set_active_document(candidate)
        # 清理未命名文档的临时内容文件
        self._cleanup_untitled_content(document)
        # 确认标记只服务于 document_removed 的同步观察者：presenter 据此
        # 跳过未保存修改对话框。通知结束后立即丢弃，不能留在集合里强引用
        # 已关闭文档；page 映射先于 close-page 删除的路径不会再消费它。
        if confirmed:
            self._confirmed_closes.add(document)
        try:
            self.add_change_code('document_removed', document)
        finally:
            self._confirmed_closes.discard(document)
        self.add_change_code('ai_annotations_changed', document)
        # 文档列表已变，刷新 LaTeXDB（事件驱动，替代原 3 秒轮询）。
        # 去抖：连续关闭多个文档时合并为一次刷新。
        LaTeXDB.schedule_parse_included_files()
        self.schedule_persistence()
        # 弹出状态下若已无 LaTeX 文档（全关 / 只剩 bibtex），自动收回独立窗口：
        # status page 无内容可显示，独立留着空窗口无意义。
        if self.preview_popped_out and self.get_root_or_active_latex_document() is None:
            self.pop_in_preview()

    def create_latex_document(self, attach_preview=True):
        '''创建 LaTeX 文档。

        attach_preview=True（默认）：立即挂接 BuildSystem / BuildWidget /
        Preview 工具链——新建文档、打开当前文件等「马上要用」的路径。
        attach_preview=False：只建轻量 Document，不建工具链——会话恢复的
        非活跃文档用；用户切到该文档时由 set_active_document 经
        _attach_latex_toolchain 补挂。Preview 会拉起整套 GTK 控件
        （布局器、页面渲染器、缩放管理器、右键菜单……），一次恢复 N 个
        文件就省下 N 套构造成本。
        '''
        document = Document('latex')
        # 设置加载回调，使文档读盘时能通知 workspace 显示/隐藏 spinner
        document._loading_callback = lambda action: self._on_document_loading(document, action)
        if attach_preview:
            self._attach_latex_toolchain(document)
        return document

    def _attach_latex_toolchain(self, document):
        '''为 LaTeX 文档挂接 BuildSystem / BuildWidget / Preview（幂等）。

        - 已挂接（document.preview 存在）或文档已 shutdown：直接返回。
        - 若有 _pending_document_data（DocumentSettings 在 toolchain 未就绪时
          暂存的 build log / PDF 状态），先应用再发通知，保证观察者在
          latex_toolchain_ready 时看到的是已恢复完整状态的文档。
        - 若文档已在 open_documents（会话恢复后补挂），发 latex_toolchain_ready
          让 preview panel / shortcutsbar 等补做 add_child 与信号连接；创建即
          挂接的场景不发（此时 new_document 信号自会携带完整文档）。
        '''
        if getattr(document, 'preview', None) is not None:
            return
        if getattr(document, '_is_shutdown', False):
            return

        # preview 的 presenter 在构造时即访问 document.build_system，
        # 故须先于 preview 创建 build_system / build_widget。
        document.build_system = build_system.BuildSystem(document)
        document.build_widget = build_widget.BuildWidget(document)
        document.preview = preview.Preview(document)
        # BuildSystem.__init__ 内原本在此连接 preview 的 pdf_changed 信号，
        # 因构造时 preview 尚不存在而推迟到此处（两者均已就绪）。
        document.preview.connect('pdf_changed', document.build_system.update_can_sync)

        pending = getattr(document, '_pending_document_data', None)
        if pending is not None:
            document._pending_document_data = None
            try:
                DocumentSettings.apply_pending_latex_state(document, pending)
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                # 收窄捕获范围：状态文件字段缺失/类型异常不应中断挂接流程，
                # 也不应吞掉编程错误（如 NameError）。
                print(f'Warning: could not apply pending latex state: {e}', file=sys.stderr)

        # Diff 基线：会话恢复时文档是轻量构造的（没有 build_system），
        # 基线先寄存在文档上；工具链就绪这一刻才装得上。
        try:
            DocumentSettings.apply_pending_diff_baseline(document)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            print(f'Warning: could not apply pending diff baseline: {e}', file=sys.stderr)

        if document in self.open_documents:
            self.add_change_code('latex_toolchain_ready', document)
            # 新挂接的工具链可能带有恢复出的编译日志（会话恢复路径），
            # 立即同步诊断高亮并刷新预览渲染器的激活状态。
            document.update_build_diagnostics()
            self.update_preview_visibility(document)

    def create_bibtex_document(self):
        document = Document('bibtex')
        document._loading_callback = lambda action: self._on_document_loading(document, action)
        return document

    def create_other_document(self):
        document = Document('other')
        document._loading_callback = lambda action: self._on_document_loading(document, action)
        return document

    def create_typst_document(self, attach_preview=True):
        '''创建 Typst 文档。

        attach_preview=False 用于会话恢复的非活跃文档：只建轻量 Document，
        工具链在用户切到该文档时由 _attach_typst_toolchain 补挂。
        '''
        document = Document('typst')
        document._loading_callback = lambda action: self._on_document_loading(document, action)
        if attach_preview:
            self._attach_typst_toolchain(document)
        return document

    def _attach_typst_toolchain(self, document):
        '''为 Typst 文档挂接构建、构建控件与预览（幂等）。

        与 LaTeX 版本保持相同的构造顺序：BuildSystem → BuildWidget → Preview。
        Typst 没有 PhiTeX/SyncTeX，Preview 用到的构建系统信号由
        TypstBuildSystem 以同名 change code 提供。
        '''
        if getattr(document, 'preview', None) is not None:
            return
        if getattr(document, '_is_shutdown', False):
            return

        document.build_system = typst_build_system.TypstBuildSystem(document)
        document.build_widget = build_widget.BuildWidget(document)
        # Typst 用 Tinymist 自带的 Web 预览（WebKit），而不是 Poppler PDF：
        # 页面渲染、翻页、缩放与双向跳转都由 Tinymist 负责。
        document.preview = typst_web_preview.TypstWebPreview(document)
        document.preview.connect('pdf_changed', document.build_system.update_can_sync)
        # 会话恢复的非活跃文档：页码在 load_document_state 时先寄存，
        # 这里预览对象就绪后补交给它（页面加载完成时会跳转）。
        pending_page = getattr(document, '_pending_typst_page', None)
        if pending_page is not None:
            document._pending_typst_page = None
            document.preview.set_initial_page(pending_page)
        # Tinymist 语言服务：无文件名（未保存）或开关关闭时客户端自行 no-op。
        document.typst_lsp = typst_lsp_client.TypstLanguageClient(document)
        document.typst_lsp_ui = typst_lsp_ui.TypstLspUi(document)

        if document in self.open_documents:
            self.add_change_code('latex_toolchain_ready', document)
            document.update_build_diagnostics()
            self.update_preview_visibility(document)

    def create_document_from_filename(self, filename, lazy=False, with_loading_indicator=True, attach_preview=True, failure=None):
        '''构造文档并读入文件内容；读盘失败返回 None。

        failure 可选，读盘失败时填入 {'reason', 'error'}（见 populate_from_filename），
        供用户显式打开的入口区分失败原因。不传则失败只落日志。
        '''
        # 文件名可能短于 4 字符（极端但合法），[-4:] 会返回整个字符串，
        # endswith 在此情形下仍能正确比较，且语义更清晰。
        if filename.endswith(('.tex', '.cls', '.sty', '.lco', '.loc')):
            # 类、样式及 KOMA Letter Option 文件都是 LaTeX 项目文件：以 LaTeX
            # 文档打开可让其 parser 参与项目侧栏、结构和跳转，而不会成为 root。
            document = self.create_latex_document(attach_preview=attach_preview)
        elif filename.endswith('.bib'):
            document = self.create_bibtex_document()
        elif filename.endswith('.typ'):
            document = self.create_typst_document(attach_preview=attach_preview)
        else:
            # 兜底：用户通过"All files"选择的非 TeX/BibTeX 文件（如 .txt/.md）
            # 作为纯文本(other)文档打开。
            document = self.create_other_document()
        document.set_filename(filename)
        if lazy:
            # 懒加载：构造文档（含 view 加入 Stack）但不读文件内容，
            # 由 schedule_lazy_load 调度 idle 后台读取。激活时同步加载。
            # 先置 _content_pending 再 add_document：add_document 会立即做
            # DocumentSettings.load_document_state，书签/批注的持久化数据
            # 只有看到 _content_pending 才会暂存、等正文载入后按内容锚点
            # 重锚；顺序反了会在空缓冲区上解析锚点，重启后书签被全部丢弃。
            document.schedule_lazy_load()
            self.add_document(document)
            return document
        if with_loading_indicator:
            self._loading_start()
        try:
            response = document.populate_from_filename(failure=failure)
        finally:
            if with_loading_indicator:
                self._loading_finish()
        if response != False:
            self.add_document(document)
            return document
        else:
            # 文件读取前已被删除 / 移走、或存在但读不了（权限、IO 错误）：
            # 文档不进入工作区，但构造函数已挂上 2s 磁盘轮询与各类单例信号。
            # 不回收会让对象无法 GC，并继续对不存在的路径做 stat。
            try:
                document.controller.shutdown()
            except Exception as e:
                print(f'Warning: document.controller.shutdown() failed: {e}', file=sys.stderr)
            try:
                document.shutdown()
            except Exception as e:
                print(f'Warning: document.shutdown() failed: {e}', file=sys.stderr)
            return None

    def get_document_by_filename(self, filename):
        if filename == None: return None
        # Document.set_filename 保存的是 realpath。查重也必须解析符号链接，
        # 否则同一文件以真实路径和链接路径交替打开时会产生两个缓冲区。
        # normcase 同时覆盖 Windows 大小写盘符差异。
        target = os.path.normcase(os.path.realpath(filename))
        for document in self.open_documents:
            doc_filename = document.get_filename()
            if (doc_filename != None
                    and os.path.normcase(os.path.realpath(doc_filename)) == target):
                return document
        return None

    def get_active_document(self):
        return self.active_document

    def set_active_document(self, document, _mru_cycle=False):
        # 同一文档内跳转（如 Document Structure 点击）时，避免无谓发射
        # new_inactive_document / new_active_document 信号，防止 loading
        # spinner 全屏 overlay 显示/隐藏造成界面闪烁。
        if self.active_document is document:
            return

        if document is not None:
            # 激活前确保延迟构造的编辑器子系统（sticky_scroll / multicursor /
            # autocomplete 等）已就绪：激活信号会触发 shortcutsbar、presenter
            # 等观察者访问这些属性，不能等到 idle。
            document.ensure_editor_features()
            # LaTeX 工具链同理：preview panel / headerbar / build_log 都在
            # 激活信号路径上访问 document.preview / build_system。幂等，
            # 已挂接时立即返回。会话恢复的非活跃文档在此补挂工具链。
            if document.is_typst_document():
                self._attach_typst_toolchain(document)
            elif document.is_latex_document():
                self._attach_latex_toolchain(document)
            # 懒加载同步兜底：用户切换到尚未加载内容的文档时，取消其 idle 回调
            # 并立即读取文件内容。idle 后台加载虽已调度，但用户主动切换意味着
            # 要立即查看该文档——不能等 idle 排到它。
            if getattr(document, '_content_pending', False):
                self._loading_start()
                try:
                    document._load_content_if_pending()
                finally:
                    self._loading_finish()

        if self.active_document != None:
            self.add_change_code('new_inactive_document', self.active_document)
            self.active_document = document
        else:
            self.active_document = document
        root_changed = self._sync_root_documents_for_active()
        self.update_preview_visibility()
        if root_changed:
            # root_document 已随活动工程切换；通知依赖 Root 的菜单、侧栏和
            # 预览重新读取，避免它们继续显示上一个工程的主文档。
            self.add_change_code(
                'root_state_change',
                'one_document' if self.root_document is not None else 'no_root_document')
            self.set_build_log()

        if self.show_symbols and not document_capabilities.can_show_symbols(
                self.active_document):
            self.set_show_symbols_or_document_structure(False, True)

        if self.active_document != None:
            self.active_document.set_last_activated(time.time())
            self._note_document_activated(document, _mru_cycle)
            self.add_change_code('new_active_document', document)
        elif self._document_switch_cycling:
            self.confirm_document_switch()
        # None 也必须同步给 build_log：否则最后一个文档关闭后，它会继续
        # 持有旧 BuildSystem、日志 items 和信号连接。
        self.set_build_log()
        self.schedule_persistence()

    def set_build_log(self):
        document = self.get_root_or_active_buildable_document()
        if hasattr(self, 'build_log'):
            self.build_log.set_document(document)

    def get_last_active_document(self):
        # 优先使用显式 MRU 栈；会话恢复/旧测试尚未建栈时回退到时间戳。
        for document in reversed(getattr(self, '_document_mru', ())):
            if document in self.open_documents:
                return document
        try:
            return max(self.open_documents, key=lambda val: val.last_activated)
        except ValueError:
            return None

    def get_earliest_active_document(self):
        try:
            return min(self.open_documents, key=lambda val: val.last_activated)
        except ValueError:
            return None

    def toggle_pin_document(self, document):
        '''固定/取消固定文档标签页（workspace 级动作的唯一入口）。

        真理之源是 document._pinned（模型层）；Adw.TabPage 的 pin 与固定区
        图标由 WorkspacePresenter 监听 document_pin_state_changed 后同步，
        会话持久化走 _collect_open_documents_data / _restore_document_state
        （与 last_activated 等会话字段同机制）。
        '''
        if document is None or document not in self.open_documents:
            return
        document._pinned = not getattr(document, '_pinned', False)
        self.add_change_code('document_pin_state_changed', document)
        self.schedule_persistence()

    def is_document_pinned(self, document):
        return bool(getattr(document, '_pinned', False))

    def _update_recently_opened(self, target_dict, filename, max_capacity,
                                change_code, date=None, notify=True):
        '''共享逻辑：容量上限 evict → 更新字典 → 通知观察者。

        最近记录是用户历史，不是文件系统的镜像：当前打不开不构成删除记录
        的依据（未挂载与已删除在打开时无法可靠区分）。只有用户显式移除、
        清空或容量淘汰才会删条目。

        Args:
            target_dict: 最近条目字典（filename → {'filename', 'date'}）。
            max_capacity: 容量上限（最近文档 = 50）。
            change_code: 通知观察者的 change code 名称。
            date: 条目日期；None 则取当前 time.time()。
            notify: 是否发射 change_code。批量恢复（populate_from_disk）传 False，
                由调用方在循环结束后统一发一次通知。
        '''
        # 未命名文档没有路径，不能进入最近列表：None 会让欢迎页/菜单的
        # 路径处理抛 TypeError；JSON 还会把它的键写成 "null"，重启恢复时
        # 又因不是字符串被丢弃，只剩一条无效历史。
        if not isinstance(filename, str) or not filename:
            return
        if date == None: date = time.time()
        # 重新打开已有条目只更新日期，不占用新的容量名额。否则满员时
        # 可能先删掉另一条历史，再插入本已存在的文件名。
        if filename not in target_dict and len(target_dict) >= max_capacity:
            # 置顶条目不受容量淘汰；全部置顶时保留它们，允许临时多出
            # 一条未置顶记录，下次新增时再淘汰最旧的未置顶条目。
            evictable = [
                item for item in target_dict.values()
                if item['filename'] not in self.pinned_recent_documents
            ]
            if evictable:
                oldest = min(evictable, key=lambda val: val['date'])
                del(target_dict[oldest['filename']])
        target_dict[filename] = {'filename': filename, 'date': date}
        if notify:
            self.add_change_code(change_code, target_dict)
            self.schedule_persistence()

    def update_recently_opened_document(self, filename, date=None, notify=True):
        self._update_recently_opened(
            self.recently_opened_documents, filename, 50,
            'update_recently_opened_documents', date, notify,
        )

    def remove_recently_opened_document(self, filename, notify=False):
        try:
            del(self.recently_opened_documents[filename])
        except KeyError:
            pass
        self.pinned_recent_documents.discard(filename)
        if notify:
            self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)
            self.schedule_persistence()

    def clear_recently_opened_documents(self):
        '''Remove all entries from the recently-opened list and notify listeners.'''
        self.recently_opened_documents = dict()
        self.pinned_recent_documents = set()
        self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)
        self.schedule_persistence()

    def toggle_pinned_recent_document(self, filename):
        '''置顶/取消置顶某个最近文档。变更通过 update_recently_opened_documents
        信号广播，使 welcome screen 重新排序并刷新行状态；持久化交由周期性
        save_to_disk（与 recently_opened_documents 同机制）。'''
        if filename in self.pinned_recent_documents:
            self.pinned_recent_documents.discard(filename)
        else:
            self.pinned_recent_documents.add(filename)
        self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)
        self.schedule_persistence()

    def is_pinned_recent_document(self, filename):
        return filename in self.pinned_recent_documents

    def _load_workspace_data(self):
        '''读取 workspace.json（必要时先把旧 workspace.pickle 迁移过来）。

        populate_from_disk 与 populate_recent_from_disk 共用：一条恢复整份
        会话，一条只恢复最近文档列表，两者必须读到同一份数据。
        workspace.pickle 是用户自己的配置文件（可信），用 load_pickle_trusted
        迁移；旧 .pickle 文件保留作备份，不删除。
        '''
        json_path = os.path.join(self.pathname, 'workspace.json')
        pickle_path = os.path.join(self.pathname, 'workspace.pickle')
        migrate_pickle_to_json(json_path, pickle_path)
        return load_json(json_path)

    def _restore_recent_entries(self, data):
        '''把 data 里的最近文档与置顶集合灌进内存（不发信号、不落盘）。

        幂等：两条启动路径都可能在拿到 data 后调用它，先到的那次生效。
        只校验保存数据的结构，不检查文件当前能否访问：暂时离线的路径也属于
        用户历史，恢复时删除会让下一次保存把记录和置顶永久抹掉。
        '''
        if self._recent_loaded:
            return
        if not isinstance(data, dict):
            # 文件内容坏到连顶层结构都不对：保持未加载状态，让 save_to_disk
            # 继续沿用磁盘上的旧内容，而不是把空列表写回去。
            return
        self._recent_loaded = True
        # 先恢复置顶集合，再逐条执行容量约束：否则超过 50 条的旧数据在
        # 恢复过程中会先按日期淘汰，等 pinned 集合读回时已经无法补救。
        raw_pinned = data.get('pinned_recent_documents')
        if isinstance(raw_pinned, (list, tuple, set, frozenset)):
            self.pinned_recent_documents = {
                name for name in raw_pinned if isinstance(name, str)}
        else:
            self.pinned_recent_documents = set()
        raw_recent = data.get('recently_opened_documents')
        if isinstance(raw_recent, dict):
            for item in raw_recent.values():
                if not isinstance(item, dict):
                    continue
                filename = item.get('filename')
                date = item.get('date')
                if (not isinstance(filename, str) or not filename
                        or not isinstance(date, (int, float))
                        or isinstance(date, bool)):
                    continue
                self.update_recently_opened_document(filename, date, notify=False)

    @staticmethod
    def _session_document_items(raw_documents):
        '''Return valid session entries in MRU order, ignoring damaged rows.'''
        if not isinstance(raw_documents, dict):
            return []
        items = [item for item in raw_documents.values()
                 if isinstance(item, dict)]

        def activated_key(item):
            value = item.get('last_activated', 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return 0
            return value

        return sorted(items, key=activated_key)

    def populate_recent_from_disk(self):
        '''只恢复最近文档列表，不打开任何文档。

        单独存在的原因：on_startup='empty' 的启动路径不走 populate_from_disk，
        但最近文档是跨会话的纯记录，欢迎页必须照常显示它。原实现整段跳过，
        后果是双重丢失：欢迎页永远显示「没有最近文档」；之后任何一次保存
        （30 秒周期快照或退出）把内存里的空列表写回 workspace.json，历史被
        永久抹掉。
        '''
        data = self._load_workspace_data()
        if data is None:
            return
        self._restore_recent_entries(data)
        self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)

    def populate_from_disk(self):
        data = self._load_workspace_data()
        if data is None:
            # 兼容：迁移失败或文件不存在时直接返回（保留原 EOFError 行为）
            self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)
            return
        if not isinstance(data, dict):
            # 顶层结构损坏：跳过会话与最近历史恢复，并保留 _recent_loaded
            # 为假，使后续保存继续沿用旧 workspace.json 中的最近文档。
            self.add_change_code(
                'update_recently_opened_documents',
                self.recently_opened_documents)
            self._loading_finish()
            return
        # 最近文档先于文档恢复落位：下面恢复打开的文档要读文件、还可能抛
        # 异常（单个损坏的文档不该把历史一起带走），最近文档是纯记录，先灌
        # 进来才不怕后面出岔子。
        self._restore_recent_entries(data)
        self._restore_project_directories(data)
        self._loading_start()
        try:
            root_document_filename = self._session_root_filenames(
                data, 'root_document_filenames', 'root_document_filename')
            typst_root_document_filename = self._session_root_filenames(
                data, 'typst_root_document_filenames',
                'typst_root_document_filename')
            active_filename = data.get('active_document_filename')
            if not isinstance(active_filename, str):
                active_filename = None
            # 懒加载：仅活跃文档同步读取文件内容，其余文档延迟到 idle 后台加载。
            # 启动时若有 N 个大 .tex 文件，原实现同步读 N 次（阻塞主线程），
            # 改为只读活跃文档 1 次，其余在 idle 中分批读取，主窗口更快可交互。
            # 排序保持原序（按 last_activated），活跃文档仍可能非末尾。
            for item in self._session_document_items(data.get('open_documents')):
                filename = item.get('filename')
                if not isinstance(filename, str) or not filename:
                    continue
                is_active = (filename == active_filename)
                # 非活跃文档：lazy 读盘 + 不挂 Preview/Build 工具链（激活时
                # set_active_document 补挂），把启动成本从 O(N) 降到 O(1)。
                # 命令行文件可能已先于延迟会话恢复打开。复用同一真实路径的
                # 现有文档，避免为同一文件创建第二个对象和标签页；会话中的
                # 光标、滚动、固定及根文档状态仍在下面统一恢复。
                document = self.get_document_by_filename(filename)
                if document is None:
                    # 正常 workspace 会话不预先询问缺失文件，统一先建懒加载
                    # 标签；活动文档紧接着在 set_active_document 中同步读取。
                    # 若文件已缺失或在检查后被移走，懒加载器会保留路径并显示
                    # 错误状态页，而不是让 populate_from_filename 返回 None、
                    # 标签直接消失。.stzs 的批量缺失询问仍由独立流程处理。
                    document = self.create_document_from_filename(
                        filename, lazy=True, with_loading_indicator=False,
                        attach_preview=is_active)
                if document != None:
                    self._restore_document_state(
                        document, item, root_document_filename,
                        typst_root_document_filename)
            # 恢复未命名文档（临时内容文件）
            for item in self._session_document_items(data.get('untitled_documents')):
                is_active = (item.get('untitled_id') == active_filename)
                document = self._restore_untitled_document(item, attach_preview=is_active)
                if document is not None and is_active:
                    self._restore_active_filename = item.get('untitled_id')
            # 最近文档 / 置顶集合已在上面由 _restore_recent_entries 灌好，
            # 不再按当前文件状态清理。
            recent_help_searches = data.get('recent_help_searches')
            if isinstance(recent_help_searches, list):
                self.help_panel.search_results_blank = recent_help_searches
            self._restore_active_filename = active_filename
            self.add_change_code('update_recently_opened_documents', self.recently_opened_documents)
        finally:
            self._loading_finish()

    def _restore_untitled_document(self, item, attach_preview=True):
        '''从 workspace.json 的 untitled_documents 条目恢复一个未命名文档。

        读取之前保存的临时内容文件，创建对应类型的文档并填充内容。
        如果临时文件不存在或读取失败，则静默跳过（不阻塞启动）。

        attach_preview：非活跃的 untitled 文档同样延迟挂接 Preview/Build
        工具链（与命名文档的会话恢复策略一致），激活时补挂。
        '''
        untitled_id = item.get('untitled_id')
        if not isinstance(untitled_id, str) or not untitled_id:
            return None

        content = self._load_untitled_content(untitled_id)
        if content is None:
            return None

        doc_type = item.get('type', 'latex')
        if doc_type == 'latex':
            document = self.create_latex_document(attach_preview=attach_preview)
        elif doc_type == 'bibtex':
            document = self.create_bibtex_document()
        elif doc_type == 'typst':
            document = self.create_typst_document(attach_preview=attach_preview)
        else:
            document = self.create_other_document()

        # 设置内容并重置修改标记，避免恢复后显示为"已修改"。
        # 必须经 set_buffer_content：直写 set_text 会触发 insert-text →
        # _ensure_undo_group 开组，end_irreversible_action 清空撤销栈后
        # 500ms 定时器 end_user_action 段错误（与 _load_file_content 同因）。
        document.set_buffer_content(content)
        document.source_buffer.set_modified(False)
        # 标记为未命名文档，记录 untitled_id 以便后续清理
        document._untitled_id = untitled_id
        document._untitled_content_saved = True

        # 先 add_document（会为未命名文档自动分配显示名），
        # 再恢复保存的显示名覆盖之
        self.add_document(document)
        displayname = item.get('displayname', document.get_displayname())
        document.set_displayname(displayname)
        self._restore_document_state(document, item, None)
        return document

    def _untitled_dir(self):
        '''返回存放未命名文档临时内容文件的目录路径。'''
        path = os.path.join(self.pathname, 'untitled')
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path

    def _untitled_content_path(self, untitled_id):
        '''返回指定 untitled_id 对应的临时内容文件路径。'''
        return os.path.join(self._untitled_dir(), f'{untitled_id}.content')

    def _save_untitled_content(self, document, untitled_id):
        '''将未命名文档的内容原子写入临时恢复文件。'''
        try:
            content = document.source_buffer.get_text(
                document.source_buffer.get_start_iter(),
                document.source_buffer.get_end_iter(),
                include_hidden_chars=True
            )
            path = self._untitled_content_path(untitled_id)
            atomic_write_text(path, content)
            return True
        except Exception as e:
            print(f'Warning: could not save untitled content: {e}', file=sys.stderr)
            return False

    def _load_untitled_content(self, untitled_id):
        '''从临时文件读取未命名文档的内容。'''
        try:
            path = self._untitled_content_path(untitled_id)
            if not os.path.isfile(path):
                return None
            with open(path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            print(f'Warning: could not load untitled content: {e}', file=sys.stderr)
            return None

    def _cleanup_untitled_content(self, document):
        '''删除未命名文档的临时内容文件。'''
        untitled_id = getattr(document, '_untitled_id', None)
        if untitled_id:
            try:
                path = self._untitled_content_path(untitled_id)
                if os.path.isfile(path):
                    os.remove(path)
            except Exception as e:
                print(f'Warning: could not remove untitled content: {e}', file=sys.stderr)

    def load_documents_from_session_file_with_spinner(self, filename):
        '''用户触发的 .stzs 会话文件打开：先显示 spinner，延迟约一帧再实际加载
        （16ms ≈ 60Hz 一帧，spinner 能画出第一帧即可）。'''
        main_window = ServiceLocator.get_main_window()
        if main_window is not None and hasattr(main_window, 'show_loading_spinner'):
            main_window.show_loading_spinner()
            GLib.timeout_add(16, self._do_load_documents_from_session_file, filename)
        else:
            self.load_documents_from_session_file(filename)

    def _do_load_documents_from_session_file(self, filename):
        '''timeout 回调：spinner 已渲染后执行实际的会话文件加载。'''
        success = self.load_documents_from_session_file(filename)
        if not success:
            # 解析阶段失败时 load 尚未触发 _loading_start/finish；显式 hide
            # 兜底，避免 spinner 永久停留。
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'hide_loading_spinner'):
                main_window.hide_loading_spinner()
        return False

    @staticmethod
    def _session_document_available(filename):
        '''会话里的文档是否仍可打开（存在且当前用户可读）。

        预检与真正加载都走这里：前者据此列出缺失文件，后者防止预检之后、
        加载之前文件被移走时，懒加载分支把“空文档”当成成功打开的标签。
        '''
        try:
            return os.path.isfile(filename) and os.access(filename, os.R_OK)
        except (OSError, TypeError, ValueError):
            return False

    @staticmethod
    def _session_document_entries(data):
        '''校验并返回 .stzs 的 open_documents 条目（按激活时间排序）。

        结构不合法时抛 KeyError/TypeError/ValueError，由调用方统一按
        “工作区文件损坏”处理；不要在这里静默跳过坏条目，否则又会回到
        “部分文档悄悄消失”的老路。
        '''
        entries = data['open_documents']
        if not isinstance(entries, dict):
            raise TypeError('open_documents is not a dict')
        items = list(entries.values())
        for item in items:
            if not isinstance(item, dict):
                raise TypeError('session document entry is not a dict')
            filename = item['filename']
            if not isinstance(filename, str) or not filename:
                raise ValueError('session document entry has no filename')
        def activated_key(item):
            value = item.get('last_activated', 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return 0
            return value

        return sorted(items, key=activated_key)

    @staticmethod
    def _relocated_session_filename(filename, relocated_files):
        '''把 root/active 等会话字段映射到用户重新定位后的新路径。'''
        if filename is None or not relocated_files:
            return filename
        return relocated_files.get(filename, filename)

    def _restore_project_directories(self, data):
        '''合并会话中的显式工程目录；旧会话没有该字段时保持现状。'''
        values = data.get('project_directories')
        if not isinstance(values, list):
            return
        directories = getattr(self, 'project_directories', None)
        if directories is None:
            directories = []
            self.project_directories = directories
        for value in values:
            directory = self._canonical_filename(value)
            if directory is not None and directory not in directories:
                directories.append(directory)
        self._project_folder_cache = {}

    @staticmethod
    def _session_root_filenames(data, list_key, legacy_key):
        '''读取多 Root 列表，同时兼容旧版单个 root_document_filename。'''
        values = data.get(list_key)
        if isinstance(values, list):
            return [value for value in values
                    if isinstance(value, str) and value]
        legacy = data.get(legacy_key)
        return [legacy] if isinstance(legacy, str) and legacy else []

    def inspect_session_file(self, filename):
        '''只读预检 .stzs：解析并列出已不存在的文档，不触碰当前工作区。

        返回 (data, missing)。data 为 None 表示文件损坏/结构不合法（已弹
        toast）；missing 是缺失文档的原始路径，按会话中的激活顺序排列。
        调用方必须先让用户决定继续、取消或重新定位，再调用
        load_documents_from_session_file。
        '''
        data, _was_pickle = try_migrate_session_file_pickle(filename)
        if data is None:
            self._notify_session_load_error(filename)
            return None, []
        try:
            entries = self._session_document_entries(data)
        except (KeyError, TypeError, ValueError):
            self._notify_session_load_error(filename)
            return None, []
        missing = [
            item['filename'] for item in entries
            if not self._session_document_available(item['filename'])
        ]
        return data, missing

    def _rollback_session_documents(self, documents):
        '''加载失败时移除本次调用新建的文档，保持当前工作区原样。

        只处理本方法记录过的对象，绝不碰调用前已打开的标签；单个移除失败
        只记警告，继续清理其余文档，避免回滚本身掩盖原始错误。
        '''
        for document in reversed(documents):
            try:
                if document in self.open_documents:
                    self.remove_document(document, confirmed=True)
            except Exception as e:
                print(f'Warning: could not roll back session document: {e}',
                      file=sys.stderr)

    def load_documents_from_session_file(self, filename, data=None,
                                         skip_missing=False,
                                         relocated_files=None):
        '''把 .stzs 的内容加载到工作区。

        data 可由 inspect_session_file 预先解析传入，避免重复读盘。
        relocated_files 把会话中的旧路径映射到用户重新定位后的新路径。
        skip_missing=True 仅用于用户已明确选择“打开其余文档”；默认遇到
        缺失文件就返回 False，不添加任何文档。加载中途失败会回滚本次新建
        的文档，保证“失败即保留原现场”。

        返回 True 仅当工作区确实被成功打开；结构合法但一个文档都没打开
        （全部文件失效）也返回 False，调用方不得据此清空旧标签。
        '''
        # .stzs 是用户交换文件，可能不可信：先试 JSON（新格式），失败回退到
        # RestrictedUnpickler（仅允许 builtins 容器类型，阻断 RCE）。
        if data is None:
            data, _was_pickle = try_migrate_session_file_pickle(filename)
            if data is None:
                # 文件既非合法 JSON 也非受限 pickle：原实现静默 return，用户无感知。
                # 改为弹 toast 告知是哪个文件加载失败（与 save_session 的失败反馈对称）。
                self._notify_session_load_error(filename)
                return False
        relocated_files = relocated_files or {}
        self._loading_start()
        opened_documents = []
        try:
            try:
                entries = self._session_document_entries(data)
            except (KeyError, TypeError, ValueError):
                # 结构残缺（缺 open_documents / data 非 dict 等）视为加载失败。
                self._notify_session_load_error(filename)
                return False
            self._restore_project_directories(data)
            root_document_filenames = self._session_root_filenames(
                data, 'root_document_filenames', 'root_document_filename')
            root_document_filename = [
                self._relocated_session_filename(filename, relocated_files)
                for filename in root_document_filenames]
            typst_root_document_filenames = self._session_root_filenames(
                data, 'typst_root_document_filenames',
                'typst_root_document_filename')
            typst_root_document_filename = [
                self._relocated_session_filename(filename, relocated_files)
                for filename in typst_root_document_filenames]
            raw_active_filename = data.get('active_document_filename')
            if not isinstance(raw_active_filename, str):
                raw_active_filename = None
            active_filename = self._relocated_session_filename(
                raw_active_filename, relocated_files)
            resolved_entries = []
            missing = []
            for item in entries:
                source_filename = item['filename']
                target_filename = relocated_files.get(
                    source_filename, source_filename)
                if not self._session_document_available(target_filename):
                    missing.append(source_filename)
                    continue
                resolved_entries.append((item, target_filename))
            if missing and not skip_missing:
                # 调用方没有先询问用户：不添加任何文档，也不关闭旧标签。
                self._notify_session_load_error(
                    filename,
                    ngettext(
                        'Workspace was not opened: {count} document could not be found.',
                        'Workspace was not opened: {count} documents could not be found.',
                        len(missing)).format(count=len(missing)))
                return False
            if entries and not resolved_entries:
                # 即使调用方传了 skip_missing，也绝不把“全部失效”当成成功。
                self._notify_session_load_error(
                    filename,
                    _('Workspace was not opened: none of its documents could be loaded (files may have been moved or deleted): {name}').format(name=os.path.basename(filename))
                )
                return False
            for item, target_filename in resolved_entries:
                is_active = (target_filename == active_filename)
                # 与 populate_from_disk 一致：非活跃文档 lazy 读盘且不挂
                # Preview/Build 工具链，激活时补挂；避免打开会话文件时为
                # 每个文档同步构造一整套 Preview GTK 控件。
                document = self.create_document_from_filename(
                    target_filename, lazy=not is_active,
                    with_loading_indicator=False, attach_preview=is_active)
                if document is None:
                    raise OSError(target_filename)
                opened_documents.append(document)
                # root 标记按映射后的新路径匹配；item 本身保留原始路径，
                # 只在这个文档需要重新定位时复制并改写文件名。
                restore_item = item
                if target_filename != item['filename']:
                    restore_item = dict(item)
                    restore_item['filename'] = target_filename
                self._restore_document_state(
                    document, restore_item, root_document_filename,
                    typst_root_document_filename)
            if opened_documents:
                if active_filename:
                    target = next((d for d in opened_documents if d.get_filename() == active_filename), None)
                    if target is not None:
                        self.set_active_document(target)
                    else:
                        self.set_active_document(opened_documents[-1])
                else:
                    self.set_active_document(opened_documents[-1])
            # 恢复窗口状态
            window_state = data.get('window_state')
            if not isinstance(window_state, dict):
                window_state = {}
            if window_state:
                self.show_symbols = window_state.get('show_symbols', self.show_symbols)
                self.show_document_structure = window_state.get('show_document_structure', self.show_document_structure)
                self.show_ai_agent = (window_state.get('show_ai_agent', self.show_ai_agent)
                                      and is_ai_agent_enabled(self.settings))
                self.show_git = (window_state.get('show_git', self.show_git)
                                 and self.settings.get_value('preferences', 'git_sidebar_panel')
                                 and git_available())
                self.show_collab = (bool(window_state.get('show_collab', self.show_collab))
                                    and is_collab_enabled(self.settings))
                if self.show_collab:
                    self.show_symbols = False
                    self.show_document_structure = False
                    self.show_ai_agent = False
                    self.show_git = False
                self.show_preview = window_state.get('show_preview', self.show_preview)
                self.build_log_state = self._build_log_state_from_window_state(
                    window_state)
                self.build_log_auto_shown = False
            self.session_file_opened = filename
            self._remember_workspace_file(filename)
            return True
        except (KeyError, TypeError, ValueError, AttributeError, OSError):
            # 加载中途失败：先回滚本次新建的文档，旧工作区保持原样。
            self._rollback_session_documents(opened_documents)
            self._notify_session_load_error(filename)
            return False
        finally:
            self._loading_finish()

    def _notify_session_load_error(self, filename, message=None):
        '''工作区文件解析/结构失败，或加载后无任何文档打开时弹 toast 告知用户。'''
        main_window = ServiceLocator.get_main_window()
        if main_window and hasattr(main_window, 'toast_overlay'):
            if message is None:
                message = _('Could not open workspace: {name}').format(name=os.path.basename(filename))
            GLib.idle_add(self._do_show_toast, main_window, message)

    def _remember_workspace_file(self, filename):
        '''把工作区文件登记到 GTK 的最近文件库。

        .stzs 只是普通文件类型，应用不再维护自己的「最近工作区」列表：
        登记之后文件选择器的「最近」列能看到它，其它应用也读同一份记录。
        登记失败静默忽略——它只影响便利性，不影响打开/保存本身。
        '''
        try:
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gio, Gtk
            uri = Gio.File.new_for_path(filename).get_uri()
            Gtk.RecentManager.get_default().add_item(uri)
        except Exception:
            pass

    def _restore_document_state(self, document, item, root_document_filenames,
                                typst_root_document_filenames=None):
        '''从会话数据项恢复单个文档的状态：last_activated / cursor_offset /
        scroll_offset / folded_regions / root 标记。populate_from_disk
        （workspace.json）和 load_documents_from_session_file（.stzs）共用
        此逻辑，避免两处重复维护导致行为漂移。

        与 _collect_open_documents_data 对称：前者负责「保存时收集」，
        本方法负责「加载时恢复」。

        Args:
            document: 已通过 create_document_from_filename 构造的文档对象。
            item: 会话数据项 dict（含 last_activated、cursor_offset 等可选字段）。
            root_document_filenames: 会话记录的 LaTeX Root 文件名集合；
                document 的 filename 在其中时调 set_one_document_root。
        '''
        if not isinstance(item, dict):
            return
        # 原始会话条目作为懒加载失败期间的快照基底：空 buffer 不能覆盖其中
        # 的光标、滚动与折叠状态。定位到新路径后清除，之后从真实正文采集。
        if (getattr(document, '_content_pending', False) is True
                or getattr(document, '_content_unavailable', False) is True):
            document._session_restore_item = dict(item)
        last_activated = item.get('last_activated')
        if (isinstance(last_activated, (int, float))
                and not isinstance(last_activated, bool)):
            document.set_last_activated(last_activated)
        for key in ('cursor_offset', 'selection_bound_offset'):
            value = item.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                setattr(document, '_restore_' + key, value)
        scroll_offset = item.get('scroll_offset')
        if (isinstance(scroll_offset, (int, float))
                and not isinstance(scroll_offset, bool) and scroll_offset >= 0):
            document._restore_scroll_offset = scroll_offset
        # 内容锚点（行号 + 行文本）：优先于像素偏移恢复——像素依赖折行宽度，
        # 窗口宽度一变就会停在别处。像素偏移仍保留作兜底（老状态文件只有它）。
        scroll_anchor_data = item.get('scroll_anchor')
        if scroll_anchor_data is not None:
            # 局部导入：模块级名字在按方法做 AST 提取的测试里不会进作用域，
            # 顶层导入会让那些测试直接 NameError。
            from setzer.helpers.scroll_anchor import ScrollAnchor
            anchor = ScrollAnchor.from_dict(scroll_anchor_data)
            if anchor is not None:
                document._restore_scroll_anchor = anchor
        folded_regions = item.get('folded_regions')
        if isinstance(folded_regions, list):
            document.code_folding.set_initial_folded_regions(folded_regions)
        # 固定标签页状态：恢复到 document._pinned 并通知 presenter 同步
        # TabView 页面（页面在 add_document 时已创建，此时 pin 是安全的）。
        pinned = bool(item.get('pinned', False))
        if getattr(document, '_pinned', False) != pinned:
            document._pinned = pinned
            self.add_change_code('document_pin_state_changed', document)
        # 未命名文档的 item 中无 'filename' 键（只有 'untitled_id'），
        # 且未命名文档不可能被设为 root，故跳过 root 匹配检查。
        if ('filename' in item
                and item['filename'] in (root_document_filenames or ())):
            # 根文档即使非活跃也必须挂接 Build/Preview 工具链：headerbar
            # （build 按钮）、build_log、预览面板都以「根文档优先」取对象，
            # 而这些访问不经 set_active_document。先挂接再设 root，保证
            # root_state_change 的观察者（preview_panel.set_preview_document
            # 等）看到的是带 preview 的完整文档。
            self._attach_latex_toolchain(document)
            self._restore_root_document_state(document)
        if ('filename' in item
                and item['filename'] in (typst_root_document_filenames or ())
                and document.is_typst_document()):
            self._attach_typst_toolchain(document)
            self._restore_root_document_state(document, typst=True)

    def _collect_open_documents_data(self):
        '''收集所有已命名文档的会话状态（文件名、最后激活时间、光标位置、
        滚动偏移、折叠区域）。save_to_disk（workspace.json）和 save_session
        （.stzs 文件）共用此逻辑，避免两处重复维护导致行为漂移。

        每个字段单独 try/except：某文档的 source_buffer 已销毁或 code_folding
        不可用时不应影响其他字段的收集——缺字段读取时按默认值恢复。

        未命名文档（filename == None）也会被收集到 untitled_documents 中，
        其内容保存到临时文件，以便下次启动时恢复。
        '''
        open_documents = dict()
        untitled_documents = dict()
        for document in self.open_documents:
            filename = document.get_filename()
            if filename != None:
                doc_data = {
                    'filename': filename,
                    'last_activated': document.get_last_activated()
                }
                if getattr(document, '_pinned', False):
                    doc_data['pinned'] = True
                if (getattr(document, '_content_pending', False) is True
                        or getattr(document, '_content_unavailable', False) is True):
                    # 内容还没读入（或读取失败）时，空 buffer 的光标/滚动和
                    # 空折叠集合都不是用户上次的真实状态。以原始会话条目为
                    # 基底保留这些字段，再更新路径、激活时间与固定状态。
                    # 没有原始条目（运行中新建后尚未载入）时只写元数据。
                    restored_item = getattr(
                        document, '_session_restore_item', None)
                    if isinstance(restored_item, dict):
                        doc_data = dict(restored_item)
                        doc_data['filename'] = filename
                        doc_data['last_activated'] = document.get_last_activated()
                        if getattr(document, '_pinned', False):
                            doc_data['pinned'] = True
                        else:
                            doc_data.pop('pinned', None)
                    open_documents[filename] = doc_data
                    continue
                try:
                    cursor_offset = document.source_buffer.get_property('cursor-position')
                    doc_data['cursor_offset'] = cursor_offset
                    if document.source_buffer.get_has_selection():
                        doc_data['selection_bound_offset'] = document.source_buffer.get_iter_at_mark(
                            document.source_buffer.get_selection_bound()).get_offset()
                except Exception:
                    pass
                try:
                    scroll_offset = document.view.scrolled_window.get_vadjustment().get_value()
                    doc_data['scroll_offset'] = scroll_offset
                except Exception:
                    pass
                # 内容锚点（行号 + 行文本）：像素偏移依赖折行宽度，窗口宽度一变
                # 就会停在别处；行号 + 行文本不受宽度影响，文档他处增删行也能
                # 重新定位（与代码折叠、书签同一套思路）。像素偏移保留作兜底。
                try:
                    capture = getattr(document.view, 'capture_session_scroll_anchor', None)
                    if callable(capture):
                        anchor = capture()
                        if anchor is not None:
                            doc_data['scroll_anchor'] = anchor.to_dict()
                except Exception:
                    pass
                try:
                    folded_regions = document.code_folding.get_folded_regions()
                    if folded_regions:
                        doc_data['folded_regions'] = folded_regions
                except Exception:
                    pass
                open_documents[filename] = doc_data
            else:
                # 未命名文档：生成唯一 ID，保存内容到临时文件
                untitled_id = getattr(document, '_untitled_id', None)
                if untitled_id is None:
                    untitled_id = str(uuid.uuid4())
                    document._untitled_id = untitled_id
                # 仅正文变化时重写；失败保留未保存状态，供下次快照重试。
                if getattr(document, '_untitled_content_saved', False) is not True:
                    if self._save_untitled_content(document, untitled_id):
                        document._untitled_content_saved = True

                doc_data = {
                    'untitled_id': untitled_id,
                    'last_activated': document.get_last_activated(),
                    'displayname': document.get_displayname(),
                    'type': document.language,
                }
                if getattr(document, '_pinned', False):
                    doc_data['pinned'] = True
                try:
                    cursor_offset = document.source_buffer.get_property('cursor-position')
                    doc_data['cursor_offset'] = cursor_offset
                    if document.source_buffer.get_has_selection():
                        doc_data['selection_bound_offset'] = document.source_buffer.get_iter_at_mark(
                            document.source_buffer.get_selection_bound()).get_offset()
                except Exception:
                    pass
                try:
                    scroll_offset = document.view.scrolled_window.get_vadjustment().get_value()
                    doc_data['scroll_offset'] = scroll_offset
                except Exception:
                    pass
                try:
                    capture = getattr(document.view, 'capture_session_scroll_anchor', None)
                    if callable(capture):
                        anchor = capture()
                        if anchor is not None:
                            doc_data['scroll_anchor'] = anchor.to_dict()
                except Exception:
                    pass
                try:
                    folded_regions = document.code_folding.get_folded_regions()
                    if folded_regions:
                        doc_data['folded_regions'] = folded_regions
                except Exception:
                    pass
                untitled_documents[untitled_id] = doc_data
        return open_documents, untitled_documents

    def schedule_persistence(self):
        '''在短暂空闲后保存工作区快照；连续状态变更只保留最后一次写入。'''
        self._cancel_scheduled_persistence()
        self._persistence_source_id = GLib.timeout_add(
            self.PERSISTENCE_DELAY_MS, self._flush_scheduled_persistence)

    def _cancel_scheduled_persistence(self):
        source_id = self._persistence_source_id
        self._persistence_source_id = None
        if source_id is not None:
            try:
                GLib.Source.remove(source_id)
            except (ValueError, RuntimeError):
                pass

    def _flush_scheduled_persistence(self):
        self._persistence_source_id = None
        self.save_to_disk()
        return False

    def flush_persistence(self):
        '''取消挂起的去抖保存并立即写入，供正常退出路径调用。'''
        self._cancel_scheduled_persistence()
        return self.save_to_disk()

    def _watch_document_state(self, document):
        '''监听视图状态及正文变化；正文回调只标记未命名内容待保存。'''
        handlers = []
        try:
            handlers.append((document.source_buffer,
                             document.source_buffer.connect(
                                 'changed', self._on_document_content_changed, document)))
        except (AttributeError, TypeError):
            pass
        try:
            handlers.append((document.source_buffer,
                             document.source_buffer.connect(
                                 'notify::cursor-position',
                                 self._on_document_state_changed)))
        except (AttributeError, TypeError):
            pass
        try:
            adjustment = document.view.scrolled_window.get_vadjustment()
            handlers.append((adjustment, adjustment.connect(
                'value-changed', self._on_document_state_changed)))
        except (AttributeError, TypeError):
            pass
        try:
            handlers.append((document,
                             document.connect('saved', self._on_document_saved)))
        except (AttributeError, TypeError):
            pass
        try:
            handlers.append((document, document.connect(
                'filename_change', self._on_document_filename_changed)))
        except (AttributeError, TypeError):
            pass
        model = getattr(document, 'ai_annotations', None)
        if model is not None:
            model.connect('annotations_changed', self._on_ai_annotations_changed)
            self._annotation_models[model] = document
        self._document_state_handlers[document] = handlers

    def _unwatch_document_state(self, document):
        for target, handler_id in self._document_state_handlers.pop(document, []):
            try:
                target.disconnect(handler_id)
            except (TypeError, ValueError, RuntimeError):
                pass
        model = getattr(document, 'ai_annotations', None)
        if model is not None:
            try:
                model.disconnect('annotations_changed', self._on_ai_annotations_changed)
            except (KeyError, TypeError, AttributeError):
                pass
            self._annotation_models.pop(model, None)
        refresh_ids = getattr(self, '_annotation_refresh_ids', None)
        refresh_id = refresh_ids.pop(document, None) if refresh_ids is not None else None
        if refresh_id is not None:
            try:
                GLib.source_remove(refresh_id)
            except (TypeError, ValueError):
                pass

    def _on_ai_annotations_changed(self, model):
        document = self._annotation_models.get(model)
        if document is None or document not in self.open_documents:
            return
        refresh_id = self._annotation_refresh_ids.pop(document, None)
        if refresh_id is not None:
            try:
                GLib.source_remove(refresh_id)
            except (TypeError, ValueError):
                pass
        # 恢复的持久化批注可能带回更大的可见编号：单调编号计数器
        # 必须越过已有编号，后续新增批注才不会撞号。
        annotations = getattr(document, 'ai_annotations', None)
        getter = getattr(annotations, 'get_all', None)
        if callable(getter):
            for annotation in getter():
                if not isinstance(annotation, dict):
                    continue
                number = annotation.get('number')
                if isinstance(number, int) and number >= self._next_annotation_number:
                    self._next_annotation_number = number + 1
        # 批注变更即落盘，避免直接退出应用时丢失未关闭文档的批注。
        save_state = getattr(DocumentSettings, 'save_document_state', None)
        if callable(save_state):
            try:
                save_state(document)
            except Exception:
                pass
        self.add_change_code('ai_annotations_changed', document)

    def _schedule_ai_annotation_refresh(self, document):
        model = getattr(document, 'ai_annotations', None)
        if (model is None or not model.get_all()
                or document not in self.open_documents
                or document in self._annotation_refresh_ids):
            return
        self._annotation_refresh_ids[document] = GLib.timeout_add(
            self.ANNOTATION_REFRESH_DELAY_MS,
            self._emit_ai_annotation_refresh, document)

    def _emit_ai_annotation_refresh(self, document):
        self._annotation_refresh_ids.pop(document, None)
        if document in self.open_documents:
            self.add_change_code('ai_annotations_changed', document)
        return False

    def _on_document_state_changed(self, *args):
        self.schedule_persistence()

    def _on_document_content_changed(self, buffer, document):
        document._untitled_content_saved = False
        if document.get_filename() is None:
            self.schedule_persistence()
        schedule_refresh = getattr(self, '_schedule_ai_annotation_refresh', None)
        if callable(schedule_refresh):
            schedule_refresh(document)

    def _on_document_saved(self, document):
        if document not in self.open_documents:
            return
        model = getattr(document, 'ai_annotations', None)
        if model is not None:
            self._on_ai_annotations_changed(model)

    def _on_document_filename_changed(self, document, filename=None):
        '''Save As 后按新路径重建 Root 的工程键与配置缓存。'''
        self._project_folder_cache = {}
        for roots in (self._root_documents, self._typst_root_documents):
            for key, value in list(roots.items()):
                if value is document:
                    del roots[key]
                    scope_key = self._root_scope_key(document)
                    if scope_key is not None:
                        roots[scope_key] = document
        changed = self._sync_root_documents_for_active()
        self._apply_active_root_states()
        if changed:
            self.update_preview_visibility()
            self.add_change_code('root_state_change', 'document_filename_changed')
            self.set_build_log()
        self.schedule_persistence()

    def _root_filenames_for_save(self, roots, current_root=None):
        documents = list(roots.values())
        if current_root is not None and current_root not in documents:
            documents.append(current_root)
        filenames = []
        for document in documents:
            if document not in self.open_documents:
                continue
            filename = document.get_filename()
            if filename and filename not in filenames:
                filenames.append(filename)
        return filenames

    def _root_document_filenames(self):
        return self._root_filenames_for_save(
            getattr(self, '_root_documents', {}), self.root_document)

    def _typst_root_document_filenames(self):
        return self._root_filenames_for_save(
            getattr(self, '_typst_root_documents', {}),
            self.typst_root_document)

    def save_to_disk(self):
        # 写入 workspace.json（原子替换）。旧 workspace.pickle 保留作备份。
        self._cancel_scheduled_persistence()
        json_path = os.path.join(self.pathname, 'workspace.json')
        open_documents, untitled_documents = self._collect_open_documents_data()
        recent_documents, pinned_recent_documents = self._recent_data_for_save(json_path)
        data = {
            'open_documents': open_documents,
            'untitled_documents': untitled_documents,
            'project_directories': list(getattr(self, 'project_directories', ())),
            'recently_opened_documents': recent_documents,
            'pinned_recent_documents': pinned_recent_documents,
            'recent_help_searches': getattr(self, 'help_panel', None) and self.help_panel.search_results_blank
        }
        if self.active_document is not None:
            data['active_document_filename'] = self.active_document.get_filename()
            # 如果活动文档是未命名文档，用 untitled_id 作为 active_document_filename
            if self.active_document.get_filename() is None:
                untitled_id = getattr(self.active_document, '_untitled_id', None)
                if untitled_id:
                    data['active_document_filename'] = untitled_id
        root_filenames = self._root_document_filenames()
        if root_filenames:
            data['root_document_filenames'] = root_filenames
        if self.root_document != None:
            data['root_document_filename'] = self.root_document.get_filename()
        typst_root_filenames = self._typst_root_document_filenames()
        if typst_root_filenames:
            data['typst_root_document_filenames'] = typst_root_filenames
        if self.typst_root_document != None:
            data['typst_root_document_filename'] = self.typst_root_document.get_filename()
        try:
            save_json(json_path, data)
        except (OSError, TypeError, ValueError) as e:
            self._show_persistence_warning(_('Could not save workspace state: {error}').format(error=str(e)))
            return False
        else:
            self._persistence_warning_shown = False
            return True

    _persistence_warning_shown = False

    def _recent_data_for_save(self, json_path):
        '''返回要落盘的 (最近文档, 置顶列表)。

        历史还没从磁盘读回（_recent_loaded 为假）且内存里一条都没有时，绝不
        拿空 dict 覆盖文件：这种情况说明本次进程还没走到任何 populate（启动即
        退出、命令行打开文件后马上关掉、加载抛异常提前中断），此时磁盘上的旧
        列表才是唯一真相。直接沿用文件里的内容，避免一次异常退出就把历史清零。
        '''
        if self._recent_loaded or self.recently_opened_documents:
            return self.recently_opened_documents, list(self.pinned_recent_documents)
        previous = load_json(json_path, fallback={})
        if not isinstance(previous, dict):
            return self.recently_opened_documents, list(self.pinned_recent_documents)
        documents = previous.get('recently_opened_documents')
        if not isinstance(documents, dict):
            documents = dict()
        pinned = previous.get('pinned_recent_documents')
        if not isinstance(pinned, list):
            pinned = list()
        return documents, pinned

    def _show_persistence_warning(self, message):
        '''工作区状态写入失败时弹 toast 通知用户。用 _persistence_warning_shown
        标志避免周期性保存持续失败时反复弹 toast——仅首次失败提示一次。'''
        if self._persistence_warning_shown:
            return
        self._persistence_warning_shown = True
        main_window = ServiceLocator.get_main_window()
        if main_window and hasattr(main_window, 'toast_overlay'):
            GLib.idle_add(self._do_show_toast, main_window, message)

    def _do_show_toast(self, main_window, message):
        # toast 标题按 Pango markup 解析，见 gtk-pitfalls §4.8。
        toast = Adw.Toast.new(escape_markup(message))
        toast.set_timeout(5)
        main_window.toast_overlay.add_toast(toast)
        return False

    def save_session(self, session_filename):
        # 写入 .stzs（JSON 格式）。读取时支持 JSON 与受限 pickle 双路径
        # （load_documents_from_session_file），旧版 Setzer 创建的 .stzs 仍可打开。
        # 注意：save_session 不保存未命名文档（它们没有文件名，无法在另一台机器上恢复）。
        open_documents, _ = self._collect_open_documents_data()
        data = {
            'open_documents': open_documents,
            'project_directories': list(getattr(self, 'project_directories', ())),
        }
        if self.active_document is not None:
            data['active_document_filename'] = self.active_document.get_filename()
        root_filenames = self._root_document_filenames()
        if root_filenames:
            data['root_document_filenames'] = root_filenames
        if self.root_document != None:
            data['root_document_filename'] = self.root_document.get_filename()
        typst_root_filenames = self._typst_root_document_filenames()
        if typst_root_filenames:
            data['typst_root_document_filenames'] = typst_root_filenames
        if self.typst_root_document != None:
            data['typst_root_document_filename'] = self.typst_root_document.get_filename()
        data['window_state'] = {
            'show_symbols': self.show_symbols,
            'show_document_structure': self.show_document_structure,
            'show_ai_agent': self.show_ai_agent,
            'show_git': self.show_git,
            'show_collab': self.show_collab,
            'show_preview': self.show_preview,
            'build_log_state': self.build_log_state,
            # 兼容仍读旧布尔键的会话文件。
            'show_build_log': self.build_log_state == 'expanded',
        }
        # save_json 可能因磁盘满/权限失败。捕获并返回 False，让调用方提示用户。
        try:
            save_json(session_filename, data)
        except (OSError, TypeError, ValueError):
            return False
        self.session_file_opened = session_filename
        self._remember_workspace_file(session_filename)
        return True

    def get_unsaved_documents(self):
        unsaved_documents = list()
        for document in self.open_documents:
            if document.source_buffer.get_modified():
                unsaved_documents.append(document)
        return unsaved_documents

    def get_all_documents(self):
        return self.open_documents.copy()

    @staticmethod
    def _canonical_filename(filename):
        if not isinstance(filename, str) or not filename:
            return None
        return os.path.normcase(os.path.realpath(os.path.abspath(filename)))

    def register_project_directory(self, directory):
        '''记录 Open a Folder 选择的工程根目录（幂等、不扫描文件）。'''
        canonical = self._canonical_filename(directory)
        if canonical is None:
            return
        directories = self._project_directories_list()
        if canonical not in directories:
            directories.append(canonical)
        self._project_directories_changed()

    def unregister_project_directory(self, directory):
        '''移除一个已登记的工程目录；不在列表中时不做任何事。'''
        canonical = self._canonical_filename(directory)
        directories = self._project_directories_list()
        if canonical is None or canonical not in directories:
            return
        directories.remove(canonical)
        self._project_directories_changed()

    def clear_project_directories(self):
        '''清空所有已登记的工程目录。'''
        directories = self._project_directories_list()
        if not directories:
            return
        directories.clear()
        self._project_directories_changed()

    def _project_directories_list(self):
        directories = getattr(self, 'project_directories', None)
        if directories is None:
            directories = []
            self.project_directories = directories
        return directories

    def _project_directories_changed(self):
        '''工程目录集合变化后重算当前 Root 与预览并落盘。'''
        self._project_folder_cache = {}
        self._rebuild_root_scope_keys()
        changed = self._sync_root_documents_for_active()
        self._apply_active_root_states()
        if changed:
            self.update_preview_visibility()
            self.add_change_code('root_state_change', 'project_directory_changed')
            self.set_build_log()
        self.schedule_persistence()

    def invalidate_project_root_cache(self):
        '''build.json 新建/修改后丢弃工程边界缓存并重算当前 Root。'''
        self._project_folder_cache = {}
        self._preview_root_cache = None
        self._root_magic_cache = None
        self._rebuild_root_scope_keys()
        changed = self._sync_root_documents_for_active()
        self._apply_active_root_states()
        if changed:
            self.update_preview_visibility()
            self.add_change_code('root_state_change', 'project_configuration_changed')
            self.set_build_log()

    def _explicit_project_directory(self, filename):
        if filename is None:
            return None
        matches = []
        for directory in getattr(self, 'project_directories', ()):
            try:
                if os.path.commonpath((directory, filename)) == directory:
                    matches.append(directory)
            except ValueError:
                continue
        return max(matches, key=len) if matches else None

    def _project_configuration_folder(self, document):
        filename = self._canonical_filename(
            document.get_filename() if document is not None else None)
        if filename is None:
            return None
        cache = getattr(self, '_project_folder_cache', None)
        if cache is None:
            cache = dict()
            self._project_folder_cache = cache
        if filename in cache:
            return cache[filename]
        configuration = ProjectBuildConfiguration.discover(filename)
        config_folder = (self._canonical_filename(configuration.folder)
                         if configuration is not None else None)
        explicit_folder = self._explicit_project_directory(filename)
        # 两者都可能形成嵌套边界：取更具体的目录。例如 A/build.json 存在时，
        # 用户又 Open Folder 打开了 A/B，B 不能继续被父工程 A 吸收。
        candidates = [folder for folder in (config_folder, explicit_folder)
                      if folder is not None]
        folder = max(candidates, key=len) if candidates else None
        cache[filename] = folder
        return folder

    def _root_scope_key(self, root_document):
        '''同一构建配置/工程目录只保留一个显式 Root。'''
        config_folder = self._project_configuration_folder(root_document)
        if config_folder is not None:
            return ('config', config_folder)
        filename = root_document.get_filename()
        if filename is None:
            # 未命名 Root 只匹配它自己；F5 仍会先要求保存。
            return ('document', id(root_document))
        return ('directory', self._canonical_filename(os.path.dirname(filename)))

    def _magic_root_filename_for_document(self, document):
        '''只读文档头部的 magic root；无法读取时按无 magic root 处理。'''
        try:
            buffer = document.source_buffer
            end_line = min(MAX_MAGIC_COMMENT_LINES, buffer.get_line_count())
            head = buffer.get_text(
                buffer.get_start_iter(),
                buffer.get_iter_at_line(end_line)[1], True)
            key = (document.get_filename(), head)
            cached = getattr(self, '_root_magic_cache', None)
            if cached is not None and cached[0] == key:
                return cached[1]
            magic = parse_magic_comments(head)
            root_filename = self._canonical_filename(resolve_root_filename(
                document.get_filename(), magic.root))
            self._root_magic_cache = (key, root_filename)
            return root_filename
        except (AttributeError, TypeError, ValueError):
            return None

    def _root_match_score(self, document, root_document, config_folder):
        document_filename = self._canonical_filename(document.get_filename())
        root_filename = self._canonical_filename(root_document.get_filename())
        if document_filename is None or root_filename is None:
            return None
        if document_filename == root_filename:
            return 10 ** 6

        root_config_folder = self._project_configuration_folder(root_document)
        if config_folder is not None:
            # build.json 是明确的工程边界；不能仅因目录嵌套就回退到父工程。
            if root_config_folder != config_folder:
                return None
            return 10 ** 4

        magic_filename = self._magic_root_filename_for_document(document)
        if magic_filename is not None and magic_filename == root_filename:
            return 10 ** 5

        root_dirname = os.path.dirname(root_filename)
        document_dirname = os.path.dirname(document_filename)
        try:
            if os.path.commonpath(
                    (root_dirname, document_dirname)) != root_dirname:
                return None
        except ValueError:
            return None
        # 文档位于 Root 目录内。嵌套工程同时命中多个 Root 时，Root 目录
        # 越深、离文档越具体（不能使用相对路径深度，父工程反而更大）。
        return 100 + len(root_dirname)

    def _find_root_for_document(self, document, roots):
        if document is None or not roots:
            return None
        if document.get_filename() is None:
            # 未命名文档只可能匹配它自己（刚设为 Root、尚未 Save As 的情况）。
            for root_document in roots.values():
                if root_document is document:
                    return root_document
            return None
        config_folder = self._project_configuration_folder(document)
        typst = getattr(document, 'is_typst_document', lambda: False)()
        best_root = None
        best_score = -1
        for root_document in list(roots.values()):
            if (getattr(root_document, 'is_typst_document', lambda: False)()
                    != typst or root_document.get_filename() is None):
                continue
            score = self._root_match_score(
                document, root_document, config_folder)
            if score is not None and score > best_score:
                best_root = root_document
                best_score = score
        return best_root

    def _explicit_root_for_document(self, document, typst=False):
        roots = getattr(
            self, '_typst_root_documents' if typst else '_root_documents', {})
        root = self._find_root_for_document(document, roots)
        if root is None and document is self.get_active_document() and not roots:
            # 兼容恢复流程/轻量测试直接维护 root_document 的旧路径。
            return self.typst_root_document if typst else self.root_document
        return root

    def _set_root_state_if_changed(self, document, is_root, root_is_set):
        if (getattr(document, 'is_root', None) == is_root
                and getattr(document, 'root_is_set', None) == root_is_set):
            return
        document.set_root_state(is_root, root_is_set)

    def _apply_active_root_states(self):
        '''按每个文档自己所属的工程设置标记，而非只标记当前工程。'''
        latex_roots = getattr(self, '_root_documents', {})
        for document in self.open_latex_documents:
            root = self._find_root_for_document(document, latex_roots)
            self._set_root_state_if_changed(
                document, document is root, root is not None)
        typst_roots = getattr(self, '_typst_root_documents', {})
        for document in self.open_typst_documents:
            root = self._find_root_for_document(document, typst_roots)
            self._set_root_state_if_changed(
                document, document is root, root is not None)

    def _sync_root_documents_for_active(self):
        active_document = self.active_document
        latex_root = self._find_root_for_document(
            active_document, getattr(self, '_root_documents', {}))
        typst_root = self._find_root_for_document(
            active_document, getattr(self, '_typst_root_documents', {}))
        if active_document is None:
            latex_root = None
            typst_root = None
        changed = (latex_root is not self.root_document
                   or typst_root is not self.typst_root_document)
        self.root_document = latex_root
        self.typst_root_document = typst_root
        if changed:
            self._apply_active_root_states()
        return changed

    def _restore_root_document_state(self, root_document, typst=False):
        '''会话批量恢复期间只设置该 Root 的标记，不清理其它工程。'''
        self._remember_root_document(root_document, typst=typst)
        for document in self.open_typst_documents if typst else self.open_latex_documents:
            root_for_document = (
                self._find_root_for_document(
                    document, self._typst_root_documents)
                if typst else self._find_root_for_document(
                    document, self._root_documents))
            self._set_root_state_if_changed(
                document, document is root_for_document,
                root_for_document is not None)

    def _rebuild_root_scope_keys(self):
        '''工程边界变化后更新映射键；值（Root 文档）保持不变。'''
        for roots in (getattr(self, '_root_documents', {}),
                      getattr(self, '_typst_root_documents', {})):
            documents = list(roots.values())
            roots.clear()
            for document in documents:
                key = self._root_scope_key(document)
                # 移除嵌套目录后两个 Root 可能并入同一范围：保留先登记者，
                # 不让后一个 Root 悄悄接管整个合并后的工程。
                if key is not None and key not in roots:
                    roots[key] = document

    def _remember_root_document(self, root_document, typst=False):
        roots = (self._typst_root_documents if typst
                 else self._root_documents)
        for key, value in list(roots.items()):
            if value is root_document:
                del roots[key]
        self._project_folder_cache = {}
        scope_key = self._root_scope_key(root_document)
        if scope_key is not None:
            roots[scope_key] = root_document
        if self.active_document is None:
            if typst:
                self.typst_root_document = root_document
            else:
                self.root_document = root_document
        else:
            self._sync_root_documents_for_active()

    def set_one_document_root(self, root_document):
        is_typst = getattr(root_document, 'is_typst_document', lambda: False)()
        if is_typst:
            self._remember_root_document(root_document, typst=True)
        elif root_document.is_latex_document():
            self._remember_root_document(root_document, typst=False)
        else:
            return
        self._apply_active_root_states()
        self.update_preview_visibility()
        self.add_change_code('root_state_change', 'one_document')
        self.set_build_log()
        self.schedule_persistence()
        # 根文档切换后，重新分发编译诊断高亮（例如会话恢复后根文档已带日志）。
        self.distribute_build_diagnostics()

    def set_typst_root_document(self, root_document):
        if root_document is not None and root_document.is_typst_document():
            self.set_one_document_root(root_document)

    def distribute_build_diagnostics(self):
        '''把所有已打开的 LaTeX / Typst 文档的诊断高亮对齐到各自根文档日志。'''
        for document in self.open_documents:
            if document.is_buildable_document():
                document.update_build_diagnostics()

    def _unset_root_document_of_type(self, typst=False, root_document=None):
        roots = (self._typst_root_documents if typst
                 else self._root_documents)
        root = (root_document if root_document is not None
                else self.typst_root_document if typst
                else self.root_document)
        if root is not None:
            for key, value in list(roots.items()):
                if value is root:
                    del roots[key]
        if self.active_document is None:
            if typst:
                self.typst_root_document = None
            else:
                self.root_document = None
        self._sync_root_documents_for_active()
        self._apply_active_root_states()
        self.update_preview_visibility()
        self.add_change_code('root_state_change', 'no_root_document')
        self.set_build_log()
        self.schedule_persistence()

    def unset_root_document(self, root_document=None):
        self._unset_root_document_of_type(
            typst=False, root_document=root_document)

    def unset_typst_root_document(self, root_document=None):
        self._unset_root_document_of_type(
            typst=True, root_document=root_document)

    def _remove_root_document(self, document):
        removed_root = False
        for roots, current_name in (
                (self._root_documents, 'root_document'),
                (self._typst_root_documents, 'typst_root_document')):
            for key, value in list(roots.items()):
                if value is document:
                    del roots[key]
                    removed_root = True
            if getattr(self, current_name, None) is document:
                setattr(self, current_name, None)
                removed_root = True
        if not removed_root:
            return
        self._sync_root_documents_for_active()
        self._apply_active_root_states()
        self.update_preview_visibility()
        self.add_change_code('root_state_change', 'document_removed')
        self.set_build_log()

    def get_root_document(self):
        return self.root_document

    def get_typst_root_document(self):
        return self.typst_root_document

    def get_root_for_document(self, document):
        '''返回指定源文档所属工程的显式 LaTeX Root（供后台任务使用）。'''
        return self._explicit_root_for_document(document, typst=False)

    def get_typst_root_for_document(self, document):
        return self._explicit_root_for_document(document, typst=True)

    def get_explicit_root_document(self, document=None):
        '''返回文档所属工程显式指定的根，不把文档自身当作根。'''
        document = document or self.active_document
        if document is None:
            return None
        if document.is_typst_document():
            return self._explicit_root_for_document(document, typst=True)
        if document.is_latex_document():
            return self._explicit_root_for_document(document, typst=False)
        return None

    def unset_explicit_root_document(self, document=None):
        document = document or self.active_document
        root_document = self.get_explicit_root_document(document)
        if root_document is None:
            return False
        if document.is_typst_document():
            self.unset_typst_root_document(root_document)
        else:
            self.unset_root_document(root_document)
        return True

    def get_active_latex_document(self):
        if self.get_active_document() == None:
            return None
        if self.active_document.is_latex_document():
            return self.active_document
        return None

    def get_root_or_active_latex_document(self, document=None):
        """Return the explicit project root or the source LaTeX document."""
        source_document = document or self.get_active_document()
        if source_document is None:
            return None
        root_resolver = getattr(self, '_explicit_root_for_document', None)
        if root_resolver is not None:
            root_document = root_resolver(source_document, typst=False)
        elif source_document is self.get_active_document():
            root_document = self.root_document
        else:
            root_document = None
        if root_document is not None:
            return root_document
        if source_document.is_latex_document():
            return source_document
        return None

    def get_annotation_entries(self):
        '''[(document, annotation), ...]：跨所有打开文档，按 AI 页的显示顺序。

        跨文档批注的唯一查询点（侧栏 Send All 与顶栏发送态共用）。编号由
        Workspace 统一单调分配，所以这个收集器也放这儿而不是侧栏私有方法里。'''
        entries = []
        for document in self.open_documents:
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            for annotation in model.get_all():
                entries.append((document, annotation))
        entries.sort(key=lambda entry: (
            entry[0].ai_annotations.get_number(entry[1]),
            entry[0].get_filename() or '', entry[1]['id']))
        return entries

    def get_active_typst_document(self):
        if self.get_active_document() is None:
            return None
        if self.active_document.is_typst_document():
            return self.active_document
        return None

    def get_root_or_active_typst_document(self, document=None):
        '''Typst 的显式主文档优先；否则源 Typst 文档自身。'''
        source_document = document or self.get_active_document()
        if source_document is None:
            return None
        root_resolver = getattr(self, '_explicit_root_for_document', None)
        if root_resolver is not None:
            root_document = root_resolver(source_document, typst=True)
        elif source_document is self.get_active_document():
            root_document = self.typst_root_document
        else:
            root_document = None
        if root_document is not None:
            return root_document
        if source_document.is_typst_document():
            return source_document
        return None

    def get_trust_project_dir(self, document, build_document=None):
        '''返回 AI 操作「不再询问」应记录的具体项目目录。

        执行目录仍由调用方决定；这里只负责确定授权边界。显式工程目录 /
        build.json 和主文档目录优先，Git toplevel 仅在缺少具体项目边界时
        回退，避免把包含多篇论文的整个大仓当成一个项目。
        '''
        if document is None:
            return None
        filename = document.get_filename()
        if not filename:
            return None
        document_dir = os.path.dirname(filename)

        configured_folder = self._project_configuration_folder(document)
        root_document = None
        try:
            root_document = self._explicit_root_for_document(
                document,
                typst=getattr(document, 'is_typst_document', lambda: False)())
        except Exception:
            root_document = None
        root_filename = (root_document.get_filename()
                         if root_document is not None else None)
        root_dir = os.path.dirname(root_filename) if root_filename else None

        magic_filename = self._magic_root_filename_for_document(document)
        magic_dir = os.path.dirname(magic_filename) if magic_filename else None
        build_filename = (build_document.get_filename()
                          if build_document is not None else None)
        build_dir = os.path.dirname(build_filename) if build_filename else None

        # 外部 magic root 或另一工程的构建日志不能把信任位置带出当前文档
        # 所在树；否则「不再询问」记录的目录覆盖不了实际执行 cwd。
        def covers_document(candidate):
            return (candidate is not None
                    and path_helpers.location_contains(candidate, document_dir))

        configured_folder = (configured_folder
                             if covers_document(configured_folder) else None)
        root_dir = root_dir if covers_document(root_dir) else None
        magic_dir = magic_dir if covers_document(magic_dir) else None
        build_dir = build_dir if covers_document(build_dir) else None

        git_root = None
        try:
            from setzer.vcs.git_repository import GitRepository
            repo = GitRepository.get_for_path(filename)
            git_root = repo.root if repo is not None else None
        except Exception:
            git_root = None

        return path_helpers.choose_trust_project_root(
            configured_folder=configured_folder,
            root_document_dir=root_dir,
            magic_root_dir=magic_dir,
            build_document_dir=build_dir,
            git_root=git_root,
            document_dir=document_dir)

    def get_root_or_active_buildable_document(self):
        '''当前应构建/预览的文档：LaTeX 与 Typst 各取各自的根。

        活跃文档是 Typst 时只看 Typst 根/活跃文档；否则沿用 LaTeX 逻辑
        （包括活跃文档是 BibTeX/子文件时仍可命中的 LaTeX root）。
        '''
        if self.get_active_document() is None:
            return None
        if self.active_document.is_typst_document():
            return self.get_root_or_active_typst_document()
        return self.get_root_or_active_latex_document()

    def get_preview_target_document(self):
        '''预览该展示的文档：无副作用地解析 magic root / 项目配置 root。

        多子文件工程里 PDF 产物挂在 root 上：SyncTeX 跳转子文件后活跃文档
        变成子文件（无 PDF），若预览目标仍取 get_root_or_active 会回到子文件
        → 未编译抑制规则收起预览侧栏。这里额外解析 % !TEX root / build.json
        的 root，但**只认已打开的文档**，绝不像构建路径那样自动开文件
        （预览查询在文档切换等 UI 路径上被调，开文件是意外副作用）。
        root 未打开时退回活跃文档（构建后 root 会被打开，届时自然切换）。
        '''
        active = self.get_active_document()
        document = self.get_root_or_active_latex_document(active)
        if active is not None and getattr(active, 'is_typst_document', lambda: False)():
            return self.get_root_or_active_typst_document(active)
        root_getter = getattr(self, 'get_root_for_document', None)
        has_explicit_root = (
            root_getter(active) is not None if root_getter is not None
            else self.root_document is not None)
        if document is None or has_explicit_root:
            return document
        root_filename = self._resolve_preview_root_filename(active)
        if root_filename:
            for candidate in self.open_latex_documents:
                if candidate.get_filename() == root_filename:
                    return candidate
        return document

    def resolve_project_root_filename(self, document):
        '''只读解析 document 的项目根文件名（% !TEX root magic comment /
        build.json root），带缓存、无副作用（绝不自动打开文件）。

        供侧栏 Files 在活跃文档是子文件时定位主文档；未打开文件也返回，
        由调用方决定按路径读盘。无可解析 root 时返回 None。
        '''
        if document is None or document.get_filename() is None:
            return None
        return self._resolve_preview_root_filename(document)

    def _resolve_preview_root_filename(self, document):
        '''解析预览 root 文件名（带缓存）。update_actions 在滚动/选区变化
        时高频调 get_preview_target_document，磁盘 discover + 文本解析不能
        每次都跑：magic comment 只认前 50 行，用（文件名, 头部文本）做
        缓存键——滚动/光标移动零开销，编辑头部或切文档时自然失效。
        键用文件名而非文档对象，避免缓存持有已关闭文档的引用。'''
        buffer = document.source_buffer
        end_line = min(MAX_MAGIC_COMMENT_LINES, buffer.get_line_count())
        head = buffer.get_text(buffer.get_start_iter(),
                               buffer.get_iter_at_line(end_line)[1], True)
        key = (document.get_filename(), head)
        cached = getattr(self, '_preview_root_cache', None)
        if cached is not None and cached[0] == key:
            return cached[1]
        root_filename = self._get_project_root_filename(document)
        if root_filename is None:
            magic = parse_magic_comments(head)
            root_filename = resolve_root_filename(document.get_filename(), magic.root)
        self._preview_root_cache = (key, root_filename)
        return root_filename

    def _get_project_root_filename(self, document):
        if document is None or document.get_filename() is None:
            return None
        configuration = ProjectBuildConfiguration.discover(document.get_filename())
        if configuration is None:
            return None
        root_document = configuration.load().get('root_document')
        root_filename = configuration.effective_path(root_document)
        if root_filename and os.path.isfile(root_filename):
            return root_filename
        return None

    def _open_build_root_if_needed(self, root_filename, active_document,
                                   restore_active=True):
        if root_filename is None or root_filename == os.path.abspath(
                active_document.get_filename()):
            return active_document
        for candidate in self.open_latex_documents:
            if candidate.get_filename() == root_filename:
                self._attach_latex_toolchain(candidate)
                return candidate
        current_document = self.get_active_document()
        background = (current_document is not None
                      and current_document is not active_document)
        root_document = self.open_document_by_filename(root_filename)
        if root_document is not None and root_document.is_latex_document():
            if background:
                # 后台自动构建：打开 Root 只服务编译，必须保留用户正在看的
                # 当前标签，不能切到 Root，也不能拉回旧的触发文档。
                self.set_active_document(current_document)
            elif restore_active:
                self.set_active_document(active_document)
            return root_document
        if background:
            self.set_active_document(current_document)
        return active_document

    def get_magic_root_or_active_latex_document(self, source_document=None):
        """Resolve the source file's valid Magic Comment root for a build only.

        ``source_document`` lets auto-build use the document that started the
        timer even after the user switches tabs. It defaults to the active
        document for manual builds. This is deliberately separate from
        ``get_root_or_active_latex_document`` because the latter is also used
        by UI sensitivity and preview queries, where opening a referenced root
        file would be an unexpected side effect.
        """
        active_document = source_document or self.active_document
        document = self.get_root_or_active_latex_document(active_document)
        root_getter = getattr(self, 'get_root_for_document', None)
        has_explicit_root = (
            root_getter(active_document) is not None
            if callable(root_getter) else self.root_document is not None)
        if document is None or has_explicit_root:
            return document

        project_root_filename = self._get_project_root_filename(active_document)
        if project_root_filename is not None:
            return self._open_build_root_if_needed(
                project_root_filename, active_document)

        magic = parse_magic_comments(active_document.get_all_text())
        root_filename = resolve_root_filename(active_document.get_filename(), magic.root)
        return self._open_build_root_if_needed(root_filename, active_document)

    def update_preview_visibility(self, document=None):
        # 唯一预览目标（显式 root / magic root / 活跃文档）决定所有已打开
        # LaTeX 预览的激活状态；每次调用都收敛全部预览，避免旧目标残留。
        # 保留 document 参数以兼容现有调用方，状态收敛不再依赖该参数。
        target = self.get_preview_target_document()
        buildable_documents = list(self.open_latex_documents)
        buildable_documents.extend(getattr(self, 'open_typst_documents', ()))
        for document in buildable_documents:
            # preview 可能尚未挂接（会话恢复的非活跃文档），无渲染器则无
            # 激活/停用可言，直接跳过——挂接时 _attach_latex_toolchain 会
            # 再调一次本方法补齐状态。
            doc_preview = getattr(document, 'preview', None)
            if doc_preview is not None:
                annotations = getattr(doc_preview, 'annotations', None)
                if document == target:
                    doc_preview.page_renderer.activate()
                    if annotations is not None:
                        annotations.activate()
                else:
                    doc_preview.page_renderer.deactivate()
                    if annotations is not None:
                        annotations.deactivate()

    def is_preview_popped_out(self):
        return self.preview_popped_out

    def open_help_window(self, page=None):
        '''打开或聚焦帮助窗口。

        所有帮助入口（F1、汉堡菜单、命令面板、编辑器里的命令摘录）收口于此：
        单例懒创建，已在前面时只 present——参考资料窗口没有「再按一次关掉」
        的语义，F1 重复按不该把它藏起来。

        page 是手册内某页的 uri_ending（如 ``g_tabular.html``）：命令面板与
        编辑器摘录给定页面，F1 / 菜单项不传，保持上次读到的地方。
        '''
        if self.help_window is None:
            # 首次打开就把目标页交给构造函数：presenter 只加载一次
            # current_uri，事后再 open_page 会先闪手册首页再跳过去。
            self.help_window = help_window.HelpWindow(self, page)
        elif page:
            self.help_window.open_page(page)
        self.help_window.present()

    def is_help_window_open(self):
        return (self.help_window is not None
                and self.help_window.get_visible())

    def close_help_window(self):
        if self.help_window is not None:
            self.help_window.set_visible(False)

    def open_collab_share_dialog(self):
        '''打开或聚焦协作共享对话框（汉堡菜单与顶栏分享按钮共用）。'''
        if not is_collab_enabled(getattr(self, 'settings', None)):
            return
        controller = getattr(getattr(self, 'headerbar', None), 'collab_controller', None)
        if controller is not None:
            controller.open_dialog()

    def open_collab_discuss_window(self, tab=None, project_id=None, thread_id=None, message_id=None):
        '''在左侧栏 Collaboration 页打开指定协作子页（可定位到项目/评论/聊天消息）。'''
        page = self.open_collab_sidebar(tab or 'comments', project_id=project_id)
        if page is not None:
            try:
                if thread_id and hasattr(page, 'focus_comment'):
                    page.focus_comment(thread_id, project_id=project_id)
                elif message_id and hasattr(page, 'focus_chat_message'):
                    page.focus_chat_message(message_id, project_id=project_id)
                elif project_id:
                    view = (getattr(page, 'views', None) or {}).get(tab or 'comments')
                    sel = getattr(view, 'select_project_filter', None) if view is not None else None
                    if callable(sel):
                        sel(project_id)
            except Exception:
                pass
        return page

    def open_collab_sidebar(self, tab=None, project_id=None):
        '''展开左侧栏并切到 Collaboration 页；tab 可为 history/git/comments/chat。

        传入 project_id 时把对应子面板的共享项目过滤切到该项目。
        '''
        if not is_collab_enabled(getattr(self, 'settings', None)):
            return None
        self.set_show_collab(True)
        main_window = getattr(self, 'main_window', None)
        if main_window is None:
            main_window = ServiceLocator.get_main_window()
        if main_window is not None:
            if hasattr(main_window, 'present'):
                main_window.present()
            sidebar_split = getattr(main_window, 'sidebar_split', None)
            if sidebar_split is not None:
                from setzer.helpers import animation_prefs
                animation_prefs.set_show_sidebar(sidebar_split, True)
        sidebar = getattr(main_window, 'sidebar_controller', None) if main_window is not None else None
        if sidebar is None:
            sidebar = self.sidebar if hasattr(self, 'sidebar') else None
        collab_page = getattr(sidebar, 'collab_page', None) if sidebar is not None else None
        if collab_page is not None and tab and project_id:
            view = (getattr(collab_page, 'views', None) or {}).get(tab)
            setter = getattr(view, 'set_project_filter', None) if view is not None else None
            if callable(setter):
                setter(project_id)
        if collab_page is not None and tab:
            collab_page.show_tab(tab)
        elif collab_page is not None and hasattr(collab_page, 'refresh'):
            collab_page.refresh()
        return collab_page

    def is_collab_discuss_window_open(self):
        return (self.collab_discuss_window is not None
                and self.collab_discuss_window.get_visible())

    def is_collab_sidebar_tab_visible(self, tab=None):
        '''左侧栏 Collaboration 页是否正在前台展示指定子页（用于抑制未读提醒）。'''
        if not self.show_collab or self.get_active_document() is None:
            return False
        main_window = getattr(self, 'main_window', None)
        if main_window is None:
            main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return False
        sidebar_split = getattr(main_window, 'sidebar_split', None)
        if sidebar_split is not None and not sidebar_split.get_show_sidebar():
            return False
        sidebar_view = getattr(main_window, 'sidebar', None)
        if sidebar_view is None or sidebar_view.stack.get_visible_child_name() != 'collaboration':
            return False
        if tab is None:
            return True
        controller = getattr(main_window, 'sidebar_controller', None)
        collab_page = getattr(controller, 'collab_page', None) if controller is not None else None
        return collab_page is not None and collab_page.current_tab() == tab

    def close_collab_discuss_window(self):
        if self.collab_discuss_window is not None:
            self.collab_discuss_window.set_visible(False)

    def restore_preview_state(self):
        '''启动会话恢复：按上次退出时的预览布局恢复。

        必须在会话文档恢复并激活之后调用（pop_out 需要可构建文档；演示恢复
        还需要已加载的 pdf_filename）。任一前置条件不满足时保持内嵌，退出时
        按实际值写回，不会留下脏状态。'''
        if self.preview_popped_out or self.preview_presentation:
            return
        if self.settings.get_value('window_state', 'preview_popped_out'):
            restore_fullscreen = self.settings.get_value(
                'window_state', 'preview_fullscreen')
            self.pop_out_preview()
            if self.preview_popped_out and restore_fullscreen:
                self.set_preview_fullscreen(True)
            return
        if self.settings.get_value('window_state', 'preview_presentation'):
            self.set_preview_presentation(True)

    def is_preview_presentation(self):
        '''是否处于主窗口的全窗口 PDF 预览演示（跨会话恢复布局）。'''
        return self.preview_presentation

    def is_preview_fullscreen(self):
        '''独立 PDF 窗口是否处于系统全屏。

        与 preview_presentation 分开：后者是主窗口内收起编辑器的演示层，
        不能用来驱动独立窗口的按钮，否则会把面板收回主窗口。'''
        return bool(self.preview_popped_out
                    and self.pdf_preview_window is not None
                    and self.pdf_preview_window.is_fullscreen())

    def _can_start_preview_presentation(self):
        '''进入演示的前置条件：LaTeX 目标、已产出 PDF、当前不是片段档。'''
        document = self.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        if preview is None or not getattr(document, 'is_latex_document', lambda: False)():
            return False
        if getattr(preview, 'is_typst_preview', False):
            return False
        if getattr(preview, 'pdf_filename', None) is None:
            return False
        main_window = getattr(self, 'main_window', None)
        panel = getattr(main_window, 'preview_panel', None)
        presenter = getattr(panel, 'presenter', None)
        if presenter is not None:
            get_mode = getattr(presenter, 'get_mode', None)
            if callable(get_mode) and get_mode() == 'snippet':
                return False
        return True

    def set_preview_presentation(self, enabled):
        '''进入/退出全窗口 PDF 预览演示。

        进入时若预览正弹出在独立窗口，先收回到侧栏——reparent 依据
        pdf_preview_window 与 preview_panel 的父子关系，不能跨窗口搬。'''
        enabled = bool(enabled)
        if enabled == self.preview_presentation:
            return
        if enabled and not self._can_start_preview_presentation():
            return
        if enabled and self.preview_popped_out:
            # 必须在 preview_presentation 置位前 pop_in：pop_in 会调用
            # set_show_preview，后者在演示中会触发“退出演示”兜底。
            self.pop_in_preview()
        self.preview_presentation = enabled
        self.settings.set_value('window_state', 'preview_presentation', enabled)
        self.add_change_code('preview_presentation_changed', enabled)

    def set_preview_fullscreen(self, enabled):
        '''切换独立 PDF 窗口的系统全屏；主窗口及其演示状态不受影响。'''
        if not self.preview_popped_out or self.pdf_preview_window is None:
            return
        self.pdf_preview_window.present()
        if enabled:
            self.pdf_preview_window.fullscreen()
        else:
            self.pdf_preview_window.unfullscreen()
        # 请求值先落盘；WM 异步确认后的实际值由 _on_fullscreened_changed 校正。
        self.settings.set_value('window_state', 'preview_fullscreen', bool(enabled))

    def toggle_preview_presentation(self):
        # 快捷键可能在独立 PDF 窗口聚焦时触发。此时同一个「全屏 PDF」动作
        # 只切换独立窗口自身，绝不先走 pop_in 再进入主窗口演示。
        if self.preview_popped_out and self.pdf_preview_window is not None:
            self.set_preview_fullscreen(not self.is_preview_fullscreen())
            return
        self.set_preview_presentation(not self.preview_presentation)

    def pop_out_preview(self):
        '''把 PDF 预览从侧边栏弹出为独立窗口。

        整体 reparent main_window.preview_panel 到 PdfPreviewWindow：
        - 工具栏（缩放/页码/放大镜等）随 panel 一起进入独立窗口
        - stack 内含所有文档的 preview.view，切文档时独立窗口自动跟随
        - 模型↔view 引用不变，SyncTeX 双向跳转继续工作

        面板搬走后右栏是空的（右栏现在只承载预览；帮助有自己的窗口），
        因此顺手把它收起一次：pop_out 时把 show_preview 置 False 并保存原值，
        popped_out 分支不再把 show_preview 当作展开理由，pop_in 时按快照恢复。
        '''
        if self.preview_popped_out:
            return
        # 全窗口演示中面板已 reparent 到演示层，不能同时弹出到独立窗口。
        if self.preview_presentation:
            return
        # 必须有可构建文档（LaTeX / Typst）才有预览可弹。
        if self.get_root_or_active_buildable_document() is None:
            return
        if self.main_window is None:
            return

        # 懒创建独立窗口。
        if self.pdf_preview_window is None:
            self.pdf_preview_window = pdf_preview_window.PdfPreviewWindow(self)

        # reparent preview_panel：从右栏侧栏容器取出，放进独立窗口。
        # 面板带着父控件时 append 只会触发 GTK 警告并被静默丢弃，
        # 独立窗口就整片空白——先把父子关系彻底断开。
        panel = self.main_window.preview_panel
        if panel.get_parent() is not None:
            panel.unparent()
        # overlay 不因 unparent 放手，主动清空右栏槽位。
        gtk_containers.clear_overlay_child(
            self.main_window.preview_sidebar_overlay)
        # panel 进入独立窗口（连接 sync 信号 + 更新标题）。
        self.pdf_preview_window.set_panel(panel)

        self.preview_popped_out = True
        self.settings.set_value('window_state', 'preview_popped_out', True)

        # 主动收起侧栏一次（pop_out 的视觉反馈）：右栏唯一的内容已搬进
        # 独立窗口，留着一条空侧栏没有意义。保存原值，pop_in 时恢复。
        self._show_preview_before_popout = self.show_preview
        if self.show_preview:
            self.set_show_preview(False)
        else:
            self.presenter.update_preview_visibility(False)

        self.pdf_preview_window.present()
        # map 之后立刻再排一次布局/重绘：跨 surface 搬移后子控件可能停在
        # 只画背景的空白帧（分数缩放、窗口首帧未 map 完成时最容易出现）。
        self.pdf_preview_window.force_relayout()
        self.add_change_code('preview_pop_state_changed', True)

    def pop_in_preview(self):
        '''把 PDF 预览从独立窗口收回侧边栏。'''
        if not self.preview_popped_out:
            return
        if self.main_window is None or self.pdf_preview_window is None:
            self.preview_popped_out = False
            self.settings.set_value('window_state', 'preview_popped_out', False)
            self.settings.set_value('window_state', 'preview_fullscreen', False)
            return

        # 关窗收回前先退出系统全屏：下次弹出应恢复普通查看器尺寸，且
        # reparent 回主窗口时不能留下仍处于 fullscreened 状态的隐藏顶层窗口。
        if self.pdf_preview_window.is_fullscreen():
            self.pdf_preview_window.unfullscreen()

        # 从独立窗口取回 panel。
        panel = self.pdf_preview_window.take_panel()
        if panel is None:
            panel = self.main_window.preview_panel

        # reparent 回右栏（preview_sidebar_overlay 的唯一子件）。
        # 同 pop_out：带父控件的 set_child 会被 GTK 静默丢弃，先断开；
        # overlay 还会保留 unparent 前的旧 child 引用，须由
        # attach_overlay_child 先清空（否则同样静默丢弃，面板变孤儿）。
        if panel.get_parent() is not None:
            panel.unparent()
        panel.set_visible(True)
        gtk_containers.attach_overlay_child(
            self.main_window.preview_sidebar_overlay, panel)

        self.preview_popped_out = False
        self.settings.set_value('window_state', 'preview_popped_out', False)
        # 独立窗口全屏随 detach 结束失效：下次弹出从普通尺寸开始。
        self.settings.set_value('window_state', 'preview_fullscreen', False)

        # 隐藏独立窗口（保留对象以便下次弹出复用几何状态）。
        self.pdf_preview_window.set_visible(False)

        # 恢复 pop_out 时保存的 show_preview：pop_out 置 False 以主动收起
        # 侧栏，现在预览已经回到侧栏，需恢复原值。
        saved_preview = getattr(self, '_show_preview_before_popout', None)
        self._show_preview_before_popout = None
        target_preview = (saved_preview if saved_preview is not None
                          else self.show_preview)
        if target_preview != self.show_preview:
            self.set_show_preview(target_preview)
        else:
            self.presenter.update_preview_visibility(False)

        # 在所有 reparent 和布局操作完成后，延迟更新缩放。
        # 确保从独立窗口回到侧边栏后，fit 模式的缩放能正确适应新宽度。
        self.pdf_preview_window.schedule_zoom_update()

        self.add_change_code('preview_pop_state_changed', False)

    # ---- Agent 会话 / 批注发送（懒创建，避免循环导入）----

    def get_agent_sessions(self):
        '''workspace 级会话集合（一个会话一个标签页，懒创建）。'''
        if self._agent_sessions is None:
            from setzer.ai_fix.agent_sessions import AgentSessions
            self._agent_sessions = AgentSessions(self)
        return self._agent_sessions

    def get_external_agent_sessions(self):
        '''workspace 级外部终端 PTY 会话池（跨 AI 批注 / Build Log / Git 提交 /
        顶栏按钮 / 协作 Chat @agent 复用同一个外部 Agent CLI 会话）。'''
        if self._external_agent_sessions is None:
            from setzer.ai_fix.agent_sessions import ExternalAgentSessions
            self._external_agent_sessions = ExternalAgentSessions(self)
        return self._external_agent_sessions

    def get_agent_session(self, cwd=None):
        '''接收 cwd 目录发送的 Agent 会话；一个都没有时创建默认会话。

        统一复用策略：只要存在工具未切换的活会话就尽可能继续同一会话
        （跨目录任务在提示词里注明目标工作目录），不再按目录无限新开标签。
        省略 cwd 时退回「当前激活会话」。
        '''
        if cwd:
            return self.get_agent_sessions().session_for_cwd(cwd)
        return self.get_agent_sessions().ensure_default()

    def get_annotation_sender(self):
        '''统一发送控制器：保存 → 信任门 → VTE/外部终端路由。'''
        if self._annotation_sender is None:
            from setzer.ai_fix.annotation_sender import AnnotationSender
            self._annotation_sender = AnnotationSender(self)
        return self._annotation_sender

    def has_live_agent_session(self):
        '''侧栏里是否有活着的 agent 会话（决定"要不要为外部写入自动取基线"）。

        保守实现：懒创建过的会话集合里只要有一个 is_alive() 就算。没有会话
        集合时返回 False（不为这个判断去新建一个会话）。
        '''
        sessions = self._agent_sessions
        if sessions is None:
            return False
        for session in getattr(sessions, 'sessions', ()):
            is_alive = getattr(session, 'is_alive', None)
            try:
                if callable(is_alive) and is_alive():
                    return True
            except Exception:
                continue
        return False

    def arm_diff_baseline_for_external_write(self, document):
        '''用户自己的 agent 在终端里改了文件、而并非经 NeoSetzer 发送时，
        补一份基线，让 Diff 仍然能看到"从哪儿开始变的"。

        为什么需要这一条：三个 AI 发送入口会自动取基线，但"在侧栏终端里
        直接跟 agent 对话"（或用户自己跑脚本）没有入口可挂——那时文档变了
        却永远没有基线，Diff 永远显示空状态。这是"出现时机不可预测"的另一半。

        只在两件事同时成立时武装：agent 会话活着、这份文档还没基线。
        已有基线时**不覆盖**——那会把已经记录下来的改动起点抹掉，看起来
        像"diff 突然只剩最近的改动"。
        '''
        if document is None or not document.is_latex_document():
            return False
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is None or diff_review.has_baseline:
            return False
        if not self.has_live_agent_session():
            return False
        ok, _reason = self.snapshot_diff_baseline(document, source='ai')
        return ok

    def snapshot_diff_baseline(self, document, source='ai'):
        '''取一份 Diff 基线并武装该文档的审阅视图。

        三个自动入口（批注 / build_log fix / headerbar 终端按钮）都调这一个
        helper，source='ai'：基线 = 发送时刻的正文，之后 DiffReview 在构建
        成功后自行判断要不要 compare。手动「Set baseline」与「Compare with
        HEAD」也走这里，只是 source 不同（'manual' / 'git'）——三者的差别只在
        文案与归属推断的初始假设，compare 本身完全一致。

        基线两条通道：
        * **git 通道**：文档目录在 git 仓库里（或其父目录是）→ 发一份私有
          快照提交（临时 index，用户的 HEAD/staging 一概不碰），多文件全量
          diff，\\input/\\include 子文件的改动也能看见。
        * **文件通道**（git 不可用/不在仓库时回退）：只有主文件副本，
          子文件改动看不见（PhiTeX OldCopy 语义）。

        注意 headerbar 入口不落盘，所以快照正文一律取 buffer 的
        get_all_text()，不能绑在 save_to_disk 上。

        返回 (ok, reason)。reason 是给 UI 看的失败原因键（None 表示成功）：
        'not-latex' / 'unsaved' / 'no-toolchain' / 'snapshot-failed'。
        旧实现只返回 bool，于是"AI 任务跑完却什么都没出现"时用户与开发者
        都无从判断卡在哪一步——这是"出现时机不可预测"的一半来源。
        '''
        if document is None or not document.is_latex_document():
            return False, 'not-latex'
        filename = document.get_filename()
        if filename is None:
            return False, 'unsaved'
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is None:
            return False, 'no-toolchain'
        from setzer.document.diff_view import diff_review as diff_review_module
        from setzer.helpers import phitex_compare
        text = document.get_all_text()
        if source == diff_review_module.BASELINE_GIT:
            # 显式对比 HEAD：基线必须是 **HEAD 提交里的**正文，不能是“此刻
            # 工作区”的私有快照——那等于拿当前内容和自己比，diff 恒为空。
            directory = os.path.dirname(filename)
            commit = phitex_compare.head_commit(directory)
            if not commit:
                # 空仓库没有 HEAD：让用户回到手动基线，而不是比一个不存在的
                # 版本（空状态页会隐藏 Compare with HEAD）。
                return False, 'snapshot-failed'
            baseline_text = phitex_compare.rev_file_text(
                directory, commit, filename)
            untracked = baseline_text is None
            if baseline_text is None:
                baseline_text = ''
            diff_review.arm_baseline(commit, baseline_text,
                                     source=diff_review_module.BASELINE_GIT)
            # 文件不在该提交里：整篇按新增处理，UI 需要一句话解释。
            diff_review.baseline_file_untracked = untracked
            return True, None
        git_enabled = self.settings.get_value('preferences', 'git_integration')
        if self._has_unsaved_changes(document) or not git_enabled:
            # 文件通道的语义是"主文件文本换成这份副本"，所以 buffer 里
            # 还没落盘的内容必须进副本——否则下一轮 compare 会把用户
            # "早就写好的内容"算成"刚发生的改动"。Git 总开关关闭时也走
            # 这条纯文件通道，不启动任何 git 子进程。
            ref = phitex_compare.write_baseline(
                text, os.path.dirname(filename), os.path.basename(filename))
        else:
            # git 通道优先：不在仓库/git 不可用时静默回退文件通道。
            overrides = self._dirty_project_overrides(document)
            if overrides:
                ref = phitex_compare.write_git_snapshot(
                    os.path.dirname(filename), overrides=overrides,
                    whole_repo=True)
            else:
                ref = phitex_compare.write_git_snapshot(
                    os.path.dirname(filename), whole_repo=True)
            if ref is None:
                ref = phitex_compare.write_baseline(
                    text, os.path.dirname(filename), os.path.basename(filename))
        if ref is None:
            return False, 'snapshot-failed'
        diff_review.arm_baseline(ref, text, source=source)
        if source == diff_review_module.BASELINE_AI:
            # 三个 AI 发送入口都走这里：开一个"AI 可能正在写文件"的时间窗，
            # 归属账本据此把随后的磁盘改动算给 agent 而不是人。
            mark = getattr(diff_review, 'mark_agent_activity', None)
            if callable(mark):
                mark()
        return True, None

    @staticmethod
    def _document_modified(document):
        try:
            return bool(document.source_buffer.get_modified())
        except AttributeError:
            return False

    def _project_open_documents(self, document):
        '''主文件所在目录子树内的已打开文档（快照/编译覆盖的工程范围）。'''
        if document is None:
            return []
        documents = [document]
        filename = document.get_filename()
        directory = (os.path.dirname(os.path.abspath(filename))
                     if isinstance(filename, str) and filename else None)
        if directory is None:
            return documents
        for candidate in getattr(self, 'open_documents', None) or ():
            if candidate is document:
                continue
            candidate_filename = candidate.get_filename()
            if not isinstance(candidate_filename, str) or not candidate_filename:
                continue
            candidate_dir = os.path.dirname(os.path.abspath(candidate_filename))
            if path_helpers.location_contains(directory, candidate_dir):
                documents.append(candidate)
        return documents

    def _dirty_project_overrides(self, document):
        '''其他已打开但未落盘的工程文档：{绝对路径: buffer 文本}。

        write_git_snapshot 的 add -A 读的是磁盘，缓冲区里未保存的子文件改动
        会被漏掉；用 overrides 把内存态盖进快照而不强迫落盘。
        '''
        overrides = {}
        for candidate in self._project_open_documents(document):
            if candidate is document:
                continue
            if not self._document_modified(candidate):
                continue
            filename = candidate.get_filename()
            if not isinstance(filename, str) or not filename:
                continue
            try:
                overrides[os.path.abspath(filename)] = candidate.get_all_text()
            except Exception:
                continue
        return overrides

    def save_project_documents(self, document):
        '''保存主文件所在工程范围内所有已修改的打开文档。'''
        saved = True
        for candidate in self._project_open_documents(document):
            if not self._document_modified(candidate):
                continue
            try:
                if not candidate.save_to_disk(show_toast=False):
                    saved = False
            except Exception:
                saved = False
        return saved

    @classmethod
    def _has_unsaved_changes(cls, document):
        '''buffer 里是否有未落盘的内容。

        git 快照按磁盘工作区取（`git add -A` 读文件），看不到 buffer 里
        未保存的改动；那种情况下必须走文件通道，否则基线会漏掉这段内容，
        一取完基线就"凭空多出一堆改动"。
        '''
        return cls._document_modified(document)

    def apply_phitex_session_retention(self):
        '''应用退出前按偏好停掉不该继续常驻的 PhiTeX watch。

        活 watch 是下次启动唯一秒开的路径（复用 35 ms，持久化 graph 重新
        载入大文档要 5 s 起）；代价是大文档的 watch 常驻数百 MB。'preview'
        只留当前预览文档，'all' 全留，'none' 全停（同时 _scope_runner 也
        不再把新 watch 放进能活过应用的 scope）。

        停止要跑 `phitex session stop`（约 0.7–1.6 s），并行执行并给一个
        总预算；超时后 daemon 线程随进程结束，不能拖住退出。
        '''
        if self._phitex_session_retention_applied:
            return
        self._phitex_session_retention_applied = True
        retention = self.settings.get_value(
            'preferences', 'phitex_session_retention')
        if retention not in ('preview', 'all', 'none'):
            retention = 'preview'
        if retention == 'all':
            return
        keep = self.get_preview_target_document() if retention == 'preview' else None
        builders = list()
        seen = set()
        for document in self.open_latex_documents:
            if document is keep:
                continue
            document_build_system = getattr(document, 'build_system', None)
            builder = getattr(document_build_system, 'builders', {}).get('build_latex')
            if builder is None or id(builder) in seen:
                continue
            seen.add(id(builder))
            if getattr(builder, 'phitex_session', None) is None:
                continue
            builders.append(builder)
        if not builders:
            return
        threads = [threading.Thread(target=builder.stop_phitex_session, daemon=True)
                   for builder in builders]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 4
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))

    def get_collab_session(self):
        return self._collab_session

    def start_collab_session(self, root_dir, project_id=None):
        '''启动/复用当前项目的 TeXWerk 协作会话（必须在主线程调用）。'''
        if not is_collab_enabled(getattr(self, 'settings', None)):
            return None
        if self._collab_session is not None and self._collab_session.state not in ('stopped', 'error'):
            return self._collab_session
        if self._collab_session is not None:
            self._collab_session.disconnect_listener(self._on_collab_session_stopped)
        from setzer.collab.session import CollabSession
        session = CollabSession(self, root_dir, project_id=project_id)
        self._collab_session = session
        session.start()
        return session

    def auto_start_collab_session(self):
        '''启动时按偏好 collab_auto_start 自动共享恢复出来的项目。

        每次应用启动只尝试一次（_auto_start_collab_attempted）：用户之后手动
        停止共享或切换文档，都不会再次自动拉起。总开关关闭、偏好关闭、或
        恢复结果里没有可分享的已保存项目（欢迎屏 / 未保存文档）时跳过。
        '''
        if getattr(self, '_auto_start_collab_attempted', False):
            return None
        self._auto_start_collab_attempted = True
        if not is_collab_enabled(getattr(self, 'settings', None)):
            return None
        if not self.settings.get_value('preferences', 'collab_auto_start'):
            return None
        if (self._collab_session is not None
                and self._collab_session.state not in ('stopped', 'error')):
            return self._collab_session
        from setzer.collab.session import project_directory_for_document
        root_dir = project_directory_for_document(self, self.get_active_document())
        if not root_dir or not os.path.isdir(root_dir):
            return None
        session = self.start_collab_session(root_dir)
        # 新会话创建后让标题栏分享按钮与协作者胶囊立刻订阅并显示进行中状态。
        controller = getattr(getattr(self, 'headerbar', None),
                             'collab_controller', None)
        update = getattr(controller, 'update_visibility', None)
        if callable(update):
            update()
        return session

    def stop_collab_session(self):
        '''停止当前协作会话并同步解绑全部文档（子进程收尾在后台进行）。

        后台收尾期间保留 _collab_session 引用（state == 'stopping'），避免 UI 立刻
        发起下一次启动、与尚未释放端口的旧服务端进程重叠并存；进入 stopped 后再释放。
        '''
        session = self._collab_session
        if session is None:
            return
        session.connect_listener(self._on_collab_session_stopped)
        session.stop(block=False)
        if session.state in ('stopped', 'error'):
            session.disconnect_listener(self._on_collab_session_stopped)
            if self._collab_session is session:
                self._collab_session = None

    def _on_collab_session_stopped(self, session):
        if getattr(session, 'state', None) == 'stopped' and self._collab_session is session:
            session.disconnect_listener(self._on_collab_session_stopped)
            self._collab_session = None

    def shutdown_agent_session(self):
        '''应用退出时结束全部 Agent 子进程（未创建过则零开销）。

        setzer.in 的 do_shutdown 在所有退出路径上调用本方法，因此同时在这里
        同步回收协作 sidecar 与本机 TeXWerk 服务端，避免改 setzer.in 触发重建。
        '''
        if self._agent_sessions is not None:
            self._agent_sessions.shutdown_all()
        if self._external_agent_sessions is not None:
            self._external_agent_sessions.shutdown_all()
        if self._collab_session is not None:
            try:
                self._collab_session.shutdown_sync()
            except Exception:
                pass
            self._collab_session = None

    def pop_out_agent_terminal(self):
        '''把 AI 页新增的会话标签区整体弹出为独立窗口。

        仿 pop_out_preview 的整体 reparent：VTE 与 PTY 随 widget 搬移，
        会话不中断。不改 show_ai_agent（侧栏 AI 页弹回批注档）。
        '''
        if self.agent_terminal_popped_out:
            if self.agent_terminal_window is not None:
                self.agent_terminal_window.present()
            return
        ai_page = getattr(self.sidebar, 'ai_page', None)
        if ai_page is None:
            return
        if self.agent_terminal_window is None:
            self.agent_terminal_window = agent_terminal_window.AgentTerminalWindow(self)
        panel = ai_page.terminal_tabs
        ai_page.view.detach_agent_panel()
        self.agent_terminal_window.set_panel(panel)
        panel.set_popped_out(True)
        self.agent_terminal_popped_out = True
        self.agent_terminal_window.present()

    def pop_in_agent_terminal(self):
        '''收回终端区到 AI 页（落在终端档）。

        窗口关闭不结束会话：会话生命周期归标签页的关闭按钮管理，隐藏
        窗口后后台任务（如 AI 提交）继续跑，下次弹出仍在原标签。
        '''
        if self.agent_terminal_popped_out and self.agent_terminal_window is not None:
            ai_page = getattr(self.sidebar, 'ai_page', None)
            panel = self.agent_terminal_window.take_panel()
            if ai_page is not None:
                # 先清弹出标记再装回：attach 会触发档位回调，回调里靠该
                # 标记区分「页内切档」与「终端不在页内」两种情形。
                if panel is not None:
                    panel.set_popped_out(False)
                ai_page.view.attach_agent_panel()
            # 隐藏而非销毁：保留几何状态便于下次弹出。
            self.agent_terminal_window.set_visible(False)
            self.agent_terminal_popped_out = False

    def reveal_agent_terminal(self):
        '''发送成功后确保终端可见：已弹出 → 抬起独立窗口；否则侧栏 AI 页
        切到终端档。'''
        if self.agent_terminal_popped_out:
            if self.agent_terminal_window is not None:
                self.agent_terminal_window.present()
            return
        ai_page = getattr(self.sidebar, 'ai_page', None)
        if ai_page is not None:
            ai_page.reveal_terminal()

    def set_pane_state_transient(self, transient, side=None):
        '''面板显隐变更只改内存，不写 window_state。

        右侧预览在窄窗是自动收起的覆盖式抽屉：进入折叠时 presenter
        快照进入前的显隐，退出时恢复，因此这段时间的 set_* 变化不能落盘，
        否则退出窄窗（或下次启动）会把从未在宽窗打开过的面板自动展开。

        左侧栏不参与该快照：它的开/关按普通开关语义处理，已在窄窗里主动
        收起/打开的状态会正常持久化。因此当前只有全局窄窗的右侧自动收起
        会使用 side='preview'。

        side 为 'sidebar' / 'preview' 时只影响对应一侧；None = 两侧一起。
        '''
        value = bool(transient)
        if side is None:
            for key in self._pane_state_transient:
                self._pane_state_transient[key] = value
        elif side in self._pane_state_transient:
            self._pane_state_transient[side] = value

    def _persist_pane_state(self, item, value):
        '''写侧栏/预览显隐偏好；对应一侧在窄窗抽屉期间跳过。'''
        # 弹出期间侧栏显隐是自动收起的临时状态（pop_in 会按弹出前快照恢复），
        # 不是用户偏好：整段跳过，保留弹出前的值供收回 / 下次启动恢复。
        if self.preview_popped_out and item == 'show_preview':
            return
        side = 'preview' if item == 'show_preview' else 'sidebar'
        if not self._pane_state_transient[side]:
            self.settings.set_value('window_state', item, value)

    def set_show_preview(self, show_preview):
        '''开关右栏 PDF 预览（右栏现在只有这一件事）。

        帮助不再是右栏的一页，所以这里只处理预览：不再有「预览还是帮助」
        的二选一，"记住上次显示哪个面板"那套状态随之消失。
        '''
        # 演示中请求切换预览 = 想回到分栏视图：先退出演示。放在最前面，
        # 保证即使 show 值未变化也能离开演示。
        # 进入演示的路径不会走到这里（pop_in 在 preview_presentation 置位前完成）。
        if self.preview_presentation:
            self.set_preview_presentation(False)
        show_preview = bool(show_preview)
        if show_preview != self.show_preview:
            self.show_preview = show_preview
            self._persist_pane_state('show_preview', show_preview)
        # 无论状态是否变化都通知观察者：预览「开启」被记忆但当前文档无 PDF
        # 而自动收起时，按钮同步为未按下；用户再点按钮值不变，仍需触发
        # presenter 的手动展开路径（suppress_unbuilt=False 强制展开）。
        self.add_change_code('set_show_preview')

    def set_show_symbols_or_document_structure(self, show_symbols, show_document_structure):
        # 演示中打开左栏 = 回到分栏视图。仅对“打开某页”生效：收起路径
        # （set_show_sidebar(False) 传入 False, False）不应误退出演示。
        if self.preview_presentation and (show_symbols or show_document_structure):
            self.set_preview_presentation(False)
        # AI 页 / Git 页激活时 (False, False) 也要能收起侧栏；切回结构/符号页时
        # 需清掉其它互斥页布尔（五页互斥），故变化判断纳入这些布尔。
        ai_cleared = self.show_ai_agent and (show_symbols or show_document_structure)
        git_cleared = self.show_git and (show_symbols or show_document_structure)
        collab_cleared = getattr(self, 'show_collab', False) and (show_symbols or show_document_structure)
        if (show_symbols != self.show_symbols
                or show_document_structure != self.show_document_structure
                or ai_cleared or git_cleared or collab_cleared):
            self.show_symbols = show_symbols
            self.show_document_structure = show_document_structure
            if ai_cleared:
                self.show_ai_agent = False
                self._persist_pane_state('show_ai_agent', False)
            if git_cleared:
                self.show_git = False
                self._persist_pane_state('show_git', False)
            if collab_cleared:
                self.show_collab = False
                self._persist_pane_state('show_collab', False)
            # 同步"上次选中面板"，供隐藏后恢复
            if show_symbols:
                self.set_sidebar_page('symbols')
            elif show_document_structure:
                self.set_sidebar_page('document_structure')
            self._persist_pane_state('show_symbols', show_symbols)
            self._persist_pane_state('show_document_structure', show_document_structure)
            self.add_change_code('set_show_symbols_or_document_structure')

    def set_show_ai_agent(self, show):
        '''激活/取消侧栏 AI 页（与结构/符号/Git 页互斥，复用同一 change code）。

        AI Agent 总开关关闭时不激活：该面板的档位已从切换器上摘除，
        任何程序化调用（会话恢复、批注发送等）都不应把侧栏切到这一页。
        '''
        if show and not is_ai_agent_enabled(self.settings):
            return
        if show and self.preview_presentation:
            self.set_preview_presentation(False)
        if show == self.show_ai_agent:
            if show:
                # 已激活时再次调用（如发送时确保可见）：幂等通知，保证切页+展开。
                self.add_change_code('set_show_symbols_or_document_structure')
            return
        self.show_ai_agent = show
        self._persist_pane_state('show_ai_agent', show)
        if show:
            if self.show_symbols or self.show_document_structure:
                self.show_symbols = False
                self.show_document_structure = False
                self._persist_pane_state('show_symbols', False)
                self._persist_pane_state('show_document_structure', False)
            if self.show_git:
                self.show_git = False
                self._persist_pane_state('show_git', False)
            if getattr(self, 'show_collab', False):
                self.show_collab = False
                self._persist_pane_state('show_collab', False)
            self.set_sidebar_page('ai_agent')
        self.add_change_code('set_show_symbols_or_document_structure')

    def set_show_git(self, show):
        '''激活/取消侧栏 Git 页（与结构/符号/AI 页互斥，复用同一 change code）。

        档位判据不满足（面板偏好关 / git 未安装）时不激活：该面板的档位已
        从切换器上摘除，任何程序化调用（会话恢复等）都不应把侧栏切到这一页。
        '''
        if show and not (self.settings.get_value('preferences', 'git_sidebar_panel')
                         and git_available()):
            return
        if show and self.preview_presentation:
            self.set_preview_presentation(False)
        if show == self.show_git:
            if show:
                # 已激活时再次调用：幂等通知，保证切页+展开。
                self.add_change_code('set_show_symbols_or_document_structure')
            return
        self.show_git = show
        self._persist_pane_state('show_git', show)
        if show:
            if self.show_symbols or self.show_document_structure:
                self.show_symbols = False
                self.show_document_structure = False
                self._persist_pane_state('show_symbols', False)
                self._persist_pane_state('show_document_structure', False)
            if self.show_ai_agent:
                self.show_ai_agent = False
                self._persist_pane_state('show_ai_agent', False)
            if getattr(self, 'show_collab', False):
                self.show_collab = False
                self._persist_pane_state('show_collab', False)
            self.set_sidebar_page('git')
        self.add_change_code('set_show_symbols_or_document_structure')

    def set_show_collab(self, show):
        '''激活/取消左侧栏 Collaboration 页（与结构/符号/Git/AI 页互斥）。

        总开关关闭时不激活：面板档位已从切换器上摘除，任何程序化调用
        （会话恢复、通知跳转等）都不应把侧栏切到这一页。'''
        show = bool(show)
        if show and not is_collab_enabled(getattr(self, 'settings', None)):
            return
        if show and self.preview_presentation:
            self.set_preview_presentation(False)
        if show == getattr(self, 'show_collab', False):
            if show:
                self.add_change_code('set_show_symbols_or_document_structure')
            return
        self.show_collab = show
        self._persist_pane_state('show_collab', show)
        if show:
            if self.show_symbols or self.show_document_structure:
                self.show_symbols = False
                self.show_document_structure = False
                self._persist_pane_state('show_symbols', False)
                self._persist_pane_state('show_document_structure', False)
            if self.show_git:
                self.show_git = False
                self._persist_pane_state('show_git', False)
            if self.show_ai_agent:
                self.show_ai_agent = False
                self._persist_pane_state('show_ai_agent', False)
            self.set_sidebar_page('collaboration')
        self.add_change_code('set_show_symbols_or_document_structure')

    def activate_sidebar_page(self, page):
        '''侧栏面板切换器被点击：把对应页的可见性布尔拨到位。'''
        if page == 'collaboration':
            self.set_show_collab(True)
        elif page == 'ai_agent':
            self.set_show_ai_agent(True)
        elif page == 'git':
            self.set_show_git(True)
        elif page == 'symbols':
            self.set_show_symbols_or_document_structure(True, False)
        elif page == 'document_structure':
            self.set_show_symbols_or_document_structure(False, True)

    def set_sidebar_page(self, page):
        '''记忆侧栏当前选中的面板，隐藏后再次显示时恢复。'''
        if page not in ('symbols', 'document_structure', 'ai_agent', 'git', 'collaboration'):
            return
        if page != self.sidebar_page:
            self.sidebar_page = page
            self._persist_pane_state('sidebar_page', page)

    def set_show_sidebar(self, show):
        if not show:
            if self.show_ai_agent:
                self.set_show_ai_agent(False)
            if self.show_git:
                self.set_show_git(False)
            if getattr(self, 'show_collab', False):
                self.set_show_collab(False)
            self.set_show_symbols_or_document_structure(False, False)
        else:
            if not (self.show_symbols or self.show_document_structure
                    or self.show_ai_agent or self.show_git
                    or getattr(self, 'show_collab', False)):
                # 之前未选中任何面板（隐藏过）：恢复上次记忆的面板。
                # 用显式白名单而非 else 兜底：sidebar_page 已被上面校验为合法
                # 值之一，这样将来新增面板时不会静默落到某一页。
                if (self.sidebar_page == 'symbols'
                        and document_capabilities.can_show_symbols(
                            self.get_active_document())):
                    self.set_show_symbols_or_document_structure(True, False)
                elif (self.sidebar_page == 'ai_agent'
                      and is_ai_agent_enabled(self.settings)):
                    self.set_show_ai_agent(True)
                elif (self.sidebar_page == 'git'
                      and self.settings.get_value('preferences', 'git_sidebar_panel')
                      and git_available()):
                    self.set_show_git(True)
                elif (self.sidebar_page == 'collaboration'
                      and is_collab_enabled(self.settings)):
                    self.set_show_collab(True)
                else:
                    self.set_show_symbols_or_document_structure(False, True)
            elif getattr(self, 'show_collab', False):
                self.set_show_collab(True)
            elif self.show_ai_agent:
                self.set_show_ai_agent(True)
            elif self.show_git:
                self.set_show_git(True)
            else:
                self.set_show_symbols_or_document_structure(self.show_symbols, self.show_document_structure)

    def request_build_log_state(self, state, origin='user'):
        '''底部面板三态的唯一写入口。

        origin='user'    用户显式操作：面板归属用户，后续成功构建不自动关。
        origin='build'   构建自动决策：状态非 hidden 时记为自动打开。
        origin='neutral' 程序性过渡：保持 auto_shown 不变。
        '''
        if state not in build_log_states.VALID_STATES:
            return
        if origin == 'user':
            auto_shown = False
        elif origin == 'build':
            auto_shown = state != 'hidden'
        else:
            auto_shown = self.build_log_auto_shown

        old_state = self.build_log_state
        self.build_log_state = state
        self.build_log_auto_shown = auto_shown
        if state == old_state:
            return

        self.settings.set_value('window_state', 'build_log_state', state)
        self.settings.set_value(
            'window_state', 'show_build_log', state == 'expanded')
        self.add_change_code('build_log_state_change', (state, origin))
        if (state == 'expanded') != (old_state == 'expanded'):
            self.add_change_code(
                'show_build_log_state_change', state == 'expanded')

    def get_build_log_state(self):
        return self.build_log_state

    @staticmethod
    def _build_log_state_from_window_state(window_state):
        state = window_state.get('build_log_state')
        if state not in build_log_states.VALID_STATES:
            # 旧会话只有布尔 show_build_log：True → expanded，否则 hidden。
            state = 'expanded' if window_state.get('show_build_log') else 'hidden'
        return state

    def set_show_build_log(self, show_build_log):
        self.request_build_log_state(
            'expanded' if show_build_log else 'hidden', origin='user')

    def get_show_build_log(self):
        return self.build_log_state == 'expanded'
