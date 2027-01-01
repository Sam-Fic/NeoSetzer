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
from gi.repository import Adw, Gtk

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.helpers import path as path_helpers
from setzer.workspace import document_capabilities
from setzer.widgets.search_highlight import escape_markup


class HeaderBar(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.view = ServiceLocator.get_main_window().headerbar

        self.workspace.connect('document_removed', self.on_document_removed)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('new_inactive_document', self.on_new_inactive_document)
        self.workspace.connect('update_recently_opened_documents', self.on_update_recently_opened_documents)
        self.workspace.connect('root_state_change', self.on_root_state_change)
        # Build log 标题栏副本：show_build_log 状态变化时同步 active 态。
        self.workspace.connect('show_build_log_state_change', self.on_show_build_log_state_change)
        # AI 按钮两态：批注条数变化时刷新。workspace 已把各文档模型的
        # annotations_changed 连同文档打开/关闭/保存/编辑去抖刷新汇聚成这一个
        # code，所以不必像 AiPage 那样逐文档挂接再维护 handler 表。
        self.workspace.connect('ai_annotations_changed', self.on_ai_annotations_changed)
        # show_shortcuts_bar 设置变化时显隐 build_log_toggle。
        self.workspace.settings.connect('settings_changed', self.on_settings_changed)

        # Initialize the correct Open button visibility now. The signal may
        # have been emitted before this controller was constructed, leaving
        # both buttons visible by default.
        self.on_update_recently_opened_documents(None, self.workspace.recently_opened_documents)

        self.activate_welcome_screen_mode()

        # 标题栏 Build log 按钮的点击处理：转发到 workspace.set_show_build_log，
        # 由 workspace 统一改状态（见 workspace_presenter.apply_build_log_state）。
        self.view.build_log_toggle.connect('clicked', self.on_build_log_toggle_clicked)
        # 初始 active 态同步为当前 workspace 状态。
        self.view.build_log_toggle.set_active(self.workspace.get_show_build_log())
        # 初始显隐根据 show_shortcuts_bar 设置决定。
        self.update_build_log_toggle_visibility()

        # AI 按钮：无批注时裸启动 AI Fix 配置的 Agent CLI，有批注时把全部批注
        # 发给 Agent（分流见 on_agent_terminal_clicked）。_agent_button_count 缓存
        # 上次已应用的条数，让编辑去抖带来的空转刷新不重绘图标与 tooltip。
        self._agent_button_count = None
        self.view.agent_terminal_button.connect('clicked', self.on_agent_terminal_clicked)
        # 播种初始态。此刻按钮一般还不可见（welcome 模式），方法会早退；等
        # new_active_document / root_state_change 走 update_toggles 时再收敛。
        self.update_agent_terminal_button_mode()

        # Compact 模式：窄窗（三栏平铺阈值以下，见 workspace_viewgtk 的动态
        # breakpoint）时隐藏 save / help 按钮（有 Ctrl+S、F1 兜底），缓解
        # headerbar 在 360px 下的按钮溢出。不能直接用
        # Adw.Breakpoint.add_setter(visible)：本 presenter 频繁 set_visible 这些按钮
        # （welcome/document 模式切换、show/hide_*_toggles），add_setter 会被覆盖。
        # 通过 _compact 标志在 show 路径末尾覆盖隐藏；set_compact 重跑当前模式生效/恢复。
        # F1 / F9 / Shift+F9 直接操作对应 toggle 的 set_active（都走
        # application accel：win.show-help / win.toggle-left-sidebar /
        # win.toggle-right-sidebar），不受 set_visible 影响，故隐藏按钮不会
        # 困住用户。
        self._compact = False
        # 当前活动文档的 build_system 'build_state' 信号 handler id + 文档引用。
        # 切换文档时重新挂接；_disconnect_build_state_signal 基于 _build_state_doc
        # 安全断开（不能直接读 workspace.active_document，因为 on_new_active_document
        # 触发时它已是新文档）。
        self._build_state_handler_id = None
        self._build_state_doc = None
        # HeaderBar 在 workspace 启动后才构造；此时若已有活动文档，
        # 'new_active_document' 信号不会再次触发，需要手动挂 build_state 监听。
        # 与 shortcutsbar.__init__ 的处理方式保持对称。
        initial_doc = self.workspace.active_document
        if initial_doc is not None and initial_doc.is_buildable_document():
            self._build_state_handler_id = initial_doc.build_system.connect('build_state', self.on_build_state)
            self._build_state_doc = initial_doc
            # 启动时若已有活动文档，按其当前编译结果初始化错误样式
            # （例如会话恢复了一个上次编译报错的文档），避免延后到下次构建才同步。
            self._refresh_build_log_error_style(initial_doc)
        main_window = ServiceLocator.get_main_window()
        main_window.connect('notify::current-breakpoint', self._on_breakpoint_change)
        # 同步初始状态（窗口启动时可能已在窄窗，breakpoint 已 apply）
        self._on_breakpoint_change(main_window, None)

        # TeXWerk 实时协作共享按钮与 Popover（控制器自管信号与可见性）。
        from setzer.collab.ui import CollabHeaderController
        self.collab_controller = CollabHeaderController(self.workspace, self.view)

    def on_document_removed(self, workspace, document):
        if self.workspace.active_document == None:
            self.set_build_button_state()
            self.activate_welcome_screen_mode()
            # 当前文档已全部移除，断开 build_state 监听并清掉 build_log_toggle 错误样式。
            self._disconnect_build_state_signal()
            self._clear_build_log_toggle_error_style()

    def on_new_active_document(self, workspace, document):
        self.set_build_button_state()
        self.activate_document_mode()
        self.show_document_name(document)
        self.update_toggles()

        document.connect('filename_change', self.on_name_change)
        document.connect('displayname_change', self.on_name_change)
        document.connect('modified_changed', self.on_modified_changed)

        # 切换活动文档：重新挂接 build_state 监听，使标题栏 build_log_toggle
        # 错误样式跟随新文档的编译结果。shortcutsbar 也在同一文档上挂监听，
        # 两份监听独立（各自操作自己的按钮），互不干扰。
        # 注意：on_new_active_document 触发时 workspace.active_document 已是
        # 新文档，必须基于先前存储的 _build_state_doc 断开旧监听，而不是
        # 直接读 workspace.active_document（那是新文档）。
        self._disconnect_build_state_signal()
        if document.is_buildable_document():
            self._build_state_handler_id = document.build_system.connect('build_state', self.on_build_state)
            self._build_state_doc = document
        else:
            self._build_state_doc = None
        # 切换文档后立刻按新文档当前的编译结果刷新错误样式。
        # 关键修复：切换到无 error 的文档时，按钮必须退出红色状态，
        # 而不能残留上一个文档（曾有 error）的红色样式——因为切换文档本身
        # 不会触发 build_state 信号，仅靠 on_build_state 无法纠正残留态。
        self._refresh_build_log_error_style(document)

    def on_new_inactive_document(self, workspace, document):
        document.disconnect('filename_change', self.on_name_change)
        document.disconnect('displayname_change', self.on_name_change)
        document.disconnect('modified_changed', self.on_modified_changed)
        # 错误样式不在「文档变为非活动」时清除，而是在 on_new_active_document
        # 中按新活动文档的实际编译结果统一刷新（见 _refresh_build_log_error_style）。
        # build_state 监听由 on_new_active_document 在挂接新文档时断开旧文档。

    def on_root_state_change(self, workspace, state):
        self.set_build_button_state()
        self.update_toggles()

    def on_name_change(self, document, name=None):
        self.show_document_name(document)

    def on_modified_changed(self, document):
        self.show_document_name(document)

    def on_update_recently_opened_documents(self, workspace, recently_opened_documents):
        if self.workspace.active_document is None:
            self.view.open_document_button.set_visible(False)
            return
        self.view.open_document_button.set_visible(True)

    def set_build_button_state(self):
        document = self.workspace.get_root_or_active_buildable_document()

        if document != None:
            current = self.view.build_wrapper.get_first_child()
            # 如果当前已显示的就是目标文档的 build_widget，跳过 remove+append。
            # 避免不必要的 widget 重建（每次根文档变化时都会调用此方法）。
            if current is not document.build_widget.view:
                if current is not None:
                    self.view.build_wrapper.remove(current)
                self.view.build_wrapper.append(document.build_widget.view)
        else:
            if self.view.build_wrapper.get_first_child() is not None:
                self.view.build_wrapper.remove(self.view.build_wrapper.get_first_child())

    def activate_welcome_screen_mode(self):
        self.hide_sidebar_toggles()
        self.hide_preview_toggles()
        self.view.open_document_button.set_visible(False)
        self.view.center_button.set_sensitive(False)
        self.view.center_widget.set_visible_child_name('welcome')
        self.view.widget.add_css_class('welcome')
        # 无文档时 WM 标题回到应用名（对应 show_document_name 中的同步）。
        ServiceLocator.get_main_window().set_title('NeoSetzer')
        self.update_build_log_toggle_visibility()
        # 「在终端中打开 Agent」按钮仅在有 root/active latex 文档时显示；
        # welcome 模式下必须无条件隐藏，避免 update_toggles 收敛到达之前
        # 短暂闪现。
        self.view.agent_terminal_button.set_visible(False)

    def activate_document_mode(self):
        self.on_update_recently_opened_documents(None, self.workspace.recently_opened_documents)
        self.view.center_button.set_sensitive(True)
        self.view.center_widget.set_visible_child_name('button')
        self.view.widget.remove_css_class('welcome')
        self.view._schedule_title_relayout()
        self.update_build_log_toggle_visibility()

    def show_document_name(self, document):
        mod_text = '*' if document.source_buffer.get_modified() else ''
        title = document.get_basename() + mod_text
        dirname = document.get_dirname()
        if dirname != '':
            subtitle = path_helpers.collapse_home(dirname)
        else:
            subtitle = ''
        self.view.set_document_title(title, subtitle)
        # WM 窗口标题（任务栏/alt-tab/屏幕阅读器可见）：HeaderBar 在主窗口
        # 是悬浮 overlay 而非标题栏（见 workspace_viewgtk Pass-12 注释），
        # 不会像标准 CSD 那样自动同步标题，须在此显式设置。
        ServiceLocator.get_main_window().set_title(
            document.get_basename() + mod_text + ' — NeoSetzer')

    def update_toggles(self):
        if document_capabilities.can_toggle_left_sidebar(
                self.workspace.get_active_document()):
            self.show_sidebar_toggles()
        else:
            self.hide_sidebar_toggles()

        if document_capabilities.can_show_preview(
                self.workspace.get_root_or_active_buildable_document()):
            self.show_preview_toggles()
        else:
            self.hide_preview_toggles()

        # 标题栏 build_log_toggle 显隐需要叠加在 update_toggles 调用链中：
        # show_preview_toggles 已经基于「有 root/active latex 文档」判断，
        # 而 build_log_toggle 的额外条件是「show_shortcuts_bar=False」。
        # 在 update_toggles 末尾统一收敛，避免在 welcome 模式或非 latex 文档时
        # 误显。
        self.update_build_log_toggle_visibility()
        # 「在终端中打开 Agent」按钮的显隐同样收敛在此：有 root/active
        # latex 文档时显示，welcome 模式 / 非 latex 文档时隐藏。
        self.update_agent_terminal_button_visibility()
        # 可见性定了再算两态：按钮显示出来时图标必须已经是当前条数对应的态。
        self.update_agent_terminal_button_mode()

    def hide_sidebar_toggles(self):
        self.view.sidebar_toggle.set_visible(False)
        self.view.sidebar_toggle.set_sensitive(False)

    def hide_preview_toggles(self):
        self.view.preview_toggle.set_visible(False)
        self.view.preview_toggle.set_sensitive(False)

    def show_sidebar_toggles(self):
        self.view.sidebar_toggle.set_visible(True)
        self.view.sidebar_toggle.set_sensitive(True)

    def show_preview_toggles(self):
        self.view.preview_toggle.set_visible(True)
        self.view.preview_toggle.set_sensitive(True)

    def set_compact(self, compact):
        '''窄窗 compact 模式开关。设标志后重跑当前模式的可见性逻辑，
        让 activate_document_mode / show_preview_toggles 末尾的 compact
        覆盖生效（compact=True）或恢复（compact=False）。幂等。

        不能只 set_visible：welcome/document 模式与 toggle 状态共同决定可见性，
        必须重跑对应路径以保证 save/help 与其它按钮状态一致。'''
        if self._compact == compact:
            return
        self._compact = compact
        if self.workspace.active_document is not None:
            self.activate_document_mode()
        else:
            self.activate_welcome_screen_mode()
        self.update_toggles()

    def _on_breakpoint_change(self, window, pspec):
        '''notify::current-breakpoint 回调：当前 breakpoint 为 narrow_breakpoint
        时进入 compact 模式，否则（含 None=宽窗）退出。'''
        bp = window.get_current_breakpoint()
        narrow = getattr(window, 'narrow_breakpoint', None)
        self.set_compact(bp is not None and bp is narrow)

    # ---- Build log 标题栏副本（仅在 show_shortcuts_bar=False 时显示） ----

    def on_build_log_toggle_clicked(self, toggle_button, parameter=None):
        '''标题栏 build_log_toggle 点击：转发给 workspace.set_show_build_log。
        expanded/hidden 的实际呈现统一由 workspace_presenter.apply_build_log_state
        处理（与 shortcutsbar 内同名按钮共享同一份逻辑）。'''
        self.workspace.set_show_build_log(toggle_button.get_active())

    def on_show_build_log_state_change(self, workspace, show_build_log):
        '''workspace.show_build_log 改变时（来自任何触发源：shortcutsbar 按钮点击、
        菜单、F4 快捷键、面板关闭等）同步标题栏 build_log_toggle 的 active 态。
        在 toggle 已被用户点击后、信号回环前 set_active 会触发 'notify::active'
        但不会再次 'clicked'，故不会形成回环。'''
        if self.view.build_log_toggle.get_active() != show_build_log:
            self.view.build_log_toggle.set_active(show_build_log)

    def on_settings_changed(self, settings, parameter):
        '''show_shortcuts_bar / ai_fix_enabled 变化时重算标题栏按钮显隐。
        其他偏好变化无需本 presenter 关心，忽略。'''
        section, item, value = parameter
        if item == 'show_shortcuts_bar':
            self.update_build_log_toggle_visibility()
        if item == 'ai_fix_enabled':
            # 关闭 AI Agent 时入口直接消失（不保留灰色/弹提示的按钮）。
            self.update_agent_terminal_button_visibility()

    def on_build_state(self, build_system, message):
        '''active 文档的编译结果事件：按计数重上 build_log_toggle 颜色。

        与 shortcutsbar.on_build_state 行为完全对称（读 counts 不读 message，
        见彼处注释）。'''
        self._refresh_build_log_error_style(self.workspace.get_active_document())

    def _clear_build_log_toggle_error_style(self):
        self.view.build_log_toggle.remove_css_class('build-log-error')
        self.view.build_log_toggle.remove_css_class('build-log-warning')

    def _refresh_build_log_error_style(self, document):
        '''根据文档当前的编译结果刷新 build_log_toggle 着色：
        - error_count > 0：红（优先）
        - 无 error 但 warning_count > 0：黄
        - 未编译过 / 编译干净：清除
        用于文档切换与初始构造，使按钮状态始终跟随当前活动文档，
        而非残留上一个文档的视觉状态。'''
        build_system = getattr(document, 'build_system', None) if document is not None else None
        buildable = (document is not None and document.is_buildable_document()
                     and build_system is not None)
        if buildable and build_system.get_error_count() > 0:
            self.view.build_log_toggle.add_css_class('build-log-error')
            self.view.build_log_toggle.remove_css_class('build-log-warning')
        elif buildable and build_system.get_warning_count() > 0:
            self.view.build_log_toggle.add_css_class('build-log-warning')
            self.view.build_log_toggle.remove_css_class('build-log-error')
        else:
            self._clear_build_log_toggle_error_style()

    def _disconnect_build_state_signal(self):
        '''安全断开先前挂接的 build_state 监听（无 handler / 无 document 时
        不报错）。仅在文档切换或全部文档移除时调用。'''
        handler = self._build_state_handler_id
        doc = self._build_state_doc
        if handler is None or doc is None:
            return
        try:
            doc.build_system.disconnect(handler)
        except Exception:
            # disconnect 可能因为 handler 已被其他代码断开而抛 TypeError；
            # 此处吞掉是因为我们的意图是确保不再监听 build_state，与谁先
            # 断开无关。
            pass
        self._build_state_handler_id = None
        self._build_state_doc = None

    def update_build_log_toggle_visibility(self):
        '''收敛 build_log_toggle 显隐的最终条件：
        - show_shortcuts_bar=False：用户主动关闭 Shortcuts Bar
        - get_root_or_active_latex_document() != None：当前是 latex 文档
          （非 latex 文档/欢迎页时，按钮不显示，避免误操作打开空日志）
        两个条件都满足时显示，否则隐藏。'''
        show = self.workspace.settings.get_value('preferences', 'show_shortcuts_bar')
        has_latex_doc = self.workspace.get_root_or_active_buildable_document() is not None
        self.view.build_log_toggle.set_visible((not show) and has_latex_doc)

    def update_agent_terminal_button_visibility(self):
        '''收敛「在终端中打开 Agent」按钮的显隐：AI Agent 启用且有
        root/active latex 文档时才显示，否则隐藏（含 welcome 模式 / 非 latex
        文档 / Preferences 里关闭了 Enable AI agent 的情况）。'''
        has_latex_doc = self.workspace.get_root_or_active_latex_document() is not None
        show = has_latex_doc and is_ai_agent_enabled(self.workspace.settings)
        self.view.agent_terminal_button.set_visible(show)

    def on_ai_annotations_changed(self, workspace, document):
        '''批注增删 / 文档开关 / 保存 / 编辑去抖刷新：重算 AI 按钮的发送态。'''
        self.update_agent_terminal_button_mode()

    def _pending_annotation_entries(self):
        '''未发送的批注条目：已发送（History / waiting for the agent）的批注
        不再计入顶栏发送态，也不随顶栏按钮重发。侧栏 Send All 用同一过滤规则。'''
        return [entry for entry in self.workspace.get_annotation_entries()
                if not entry[1].get('sent')]

    def update_agent_terminal_button_mode(self):
        '''AI 按钮两态：有待发送批注 → 发送全部批注（mail-send + 条数）；无 →
        裸开终端（星标 + 原文案）。图标、tooltip、无障碍名三者原子切换，与
        agent_terminal_tabs.set_popped_out 同一手法（ui-guidelines 4.3：图标
        按钮的 LABEL 必须与 tooltip 同串）。

        按钮不可见时不刷新——可见性由 update_agent_terminal_button_visibility
        独立收敛，这里早退使任何多余的调用都是 no-op，不与那条收敛链打架。
        条数未变时也不重绘：编辑文档时每 300ms 会有一次纯空转的
        ai_annotations_changed，条数并不变，重写 tooltip 只会让正悬停的提示闪一下。'''
        if self.workspace.get_root_or_active_latex_document() is None:
            return
        if not is_ai_agent_enabled(self.workspace.settings):
            return
        count = len(self._pending_annotation_entries())
        if count == self._agent_button_count:
            return
        self._agent_button_count = count
        if count:
            tooltip = ngettext('Send {n} annotation', 'Send {n} annotations', count).format(n=count)
            icon_name = 'mail-send-symbolic'
        else:
            tooltip = _('Open AI Agent in Terminal')
            icon_name = 'ai-slop-symbolic'
        self.view.agent_terminal_icon.set_from_icon_name(icon_name)
        self.view.agent_terminal_button.set_tooltip_text(tooltip)
        self.view.agent_terminal_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [tooltip])

    # ---- 快速打开 Agent 终端 / 发送全部批注 ----

    def on_agent_terminal_clicked(self, button):
        '''AI 按钮点击分流：有批注 → 全部发给 Agent；无批注 → 裸开终端。

        批注模式整条流水线（启用门、逐文档保存、Diff 基线快照、信任目录门、
        工具解析、VTE/外部终端路由、成功移除、toast）都在 AnnotationSender 里，
        标题栏不重复做那些前置检查——侧栏 Send All 走的就是同一个入口。
        entries 在点击这一刻现读，不用上次刷新的缓存：正好在按下瞬间加上的
        批注也要进这一批。
        '''
        entries = self._pending_annotation_entries()
        if entries:
            self.workspace.get_annotation_sender().send_annotations(
                entries, on_sent=self.reveal_agent_terminal_for_button)
            return
        self._open_agent_terminal_bare()

    def _open_agent_terminal_bare(self):
        '''裸启动 AI Fix 配置的 Agent CLI（无批注时的行为）。

        与 Build Log 的 AI Fix 流程（build_log_controller._initiate_ai_fix）
        共用启用开关与工具配置，但不组词、不查信任目录（无 prompt 发送，
        用户在 TUI 中自行输入并控制对话）、不保存文档。工作目录 = 活动
        文档所在目录。
        '''
        settings = self.workspace.settings

        # 1. 全局开关（与 AI Fix 共用）
        if not settings.get_value('preferences', 'ai_fix_enabled'):
            self._toast(_('AI agent is disabled. Enable it in Preferences → General → AI Settings.'))
            return

        # 2. 取活动文档；未保存的新文档无目录可打开
        document = self.workspace.get_active_document()
        if document is None:
            self._toast(_('No active document'))
            return
        cwd = document.get_dirname()
        if not cwd:
            self._toast(_('Save the document first'))
            return
        # Diff 基线：这里不保存文档（用户可能有意留着 buffer 改动），
        # 快照取 buffer 当前文本——与批注/build_log 入口不同，它们先落盘。
        self.workspace.snapshot_diff_baseline(document, source='ai')

        # 3. 取激活工具配置（找不到时回退第一个，与 _initiate_ai_fix 一致）
        # 3. 取激活工具配置（agent_runner.resolve_tool_config 优先按 active_tool_name，
        #    找不到或不可用时回退到第一个 _which_on_host 可探测到的工具）。
        from setzer.ai_fix import agent_runner
        # 本地化钩子（agent_runner 模块文档声明）：让返回的提示消息走 gettext。
        agent_runner._ = _
        active_tool_name = settings.get_value('preferences', 'ai_fix_active_tool')
        tools = settings.get_value('preferences', 'ai_fix_tools')
        tool_config = agent_runner.resolve_tool_config(tools, active_tool_name)
        if tool_config is None:
            self._toast(_('No agent tool configured. Add one in Preferences → General → AI Settings.'))
            return

        # 4. VTE 可用且内嵌终端开启：切到侧栏 AI 页并复用/启动共享会话
        #    （与批注 / build_log AI fix 同一会话，避免多开）。
        from setzer.ai_fix import agent_session as agent_session_module
        if (agent_session_module.VTE_AVAILABLE
                and settings.get_value('preferences', 'ai_fix_embedded_terminal')):
            agent_session_module._ = _
            session = self.workspace.get_agent_session(cwd)

            def on_done(success, msg, _session_used):
                if success:
                    sidebar_open = self.reveal_agent_terminal_for_button()
                    if msg is None:
                        msg = (_('Agent session ready in the sidebar') if sidebar_open
                               else _('Agent session ready in a separate window'))
                self._toast(msg)

            from setzer.ai_fix.agent_sessions import (
                ensure_started_with_tool_confirmation,
            )
            ensure_started_with_tool_confirmation(session, cwd, on_done=on_done)
            return

        # 5. 外部终端：优先复用 workspace 持久 PTY Agent 会话；不可用时裸启动新窗口。
        terminal_cmd = settings.get_value('preferences', 'ai_fix_terminal_cmd') or None
        from setzer.ai_fix.agent_sessions import open_external_terminal_bare
        if open_external_terminal_bare(
                self.workspace, tool_config, cwd, settings=settings,
                terminal_cmd=terminal_cmd,
                on_done=lambda success, msg, _s: self._toast(msg)):
            return
        success, msg = agent_runner.run_headed_bare(tool_config, cwd, terminal_cmd=terminal_cmd)
        self._toast(msg)

    def reveal_agent_terminal_for_button(self):
        '''本按钮的终端落点：侧栏任一页开着 → 回侧栏 AI 页并切到终端档；侧栏
        全关 → 弹出独立窗口，不强行展开侧栏。裸开终端与批注发送两条路共用这
        一份规则（批注模式经 AnnotationSender 的 on_sent 回调走到这里）。

        返回是否落在侧栏，调用方据此选 toast 文案；作为 on_sent 回调时返回值
        被忽略。
        '''
        sidebar_open = (self.workspace.show_symbols
                        or self.workspace.show_document_structure
                        or self.workspace.show_ai_agent
                        or self.workspace.show_git
                        or getattr(self.workspace, 'show_collab', False))
        if sidebar_open:
            self.workspace.set_show_ai_agent(True)
            self.workspace.reveal_agent_terminal()
        else:
            self.workspace.pop_out_agent_terminal()
        return sidebar_open

    def _toast(self, message):
        '''主窗口 toast。本按钮不在任何弹窗内，始终用主窗口的 toast_overlay。'''
        try:
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'toast_overlay'):
                main_window.toast_overlay.add_toast(
                    Adw.Toast.new(escape_markup(message)))
        except Exception:
            pass  # toast 失败不影响主流程
