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

import builtins


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

import os
import threading

from setzer.app.service_locator import ServiceLocator
from setzer.ai_fix import agent_runner
from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.ai_fix.commit_message import clean_commit_message, truncate_diff
from setzer.ai_fix.presets import (
    build_git_commit_prompt, build_git_message_prompt, message_template_for)
from setzer.document.build_system.phitex_session.phitex_session import PhitexSession
from setzer.helpers import path as path_helpers
from setzer.helpers import phitex_compare
from setzer.helpers import uri_launcher
from setzer.helpers.toast import show as show_toast
from setzer.vcs.git_repository import (
    GitRepository, display_git_text, entry_index_paths, git_available,
    is_staged_status)
from setzer.widgets.search_highlight import escape_markup
from setzer.workspace.sidebar.git.git_section_viewgtk import COMMIT_ACCELS, GitSectionView
from setzer.workspace.sidebar.git.diff_dialog import DiffWindow

# PDF diff（PhiTeX session compare）适用的文件扩展：与
# workspace.create_document_from_filename 的可编译集合一致。
LATEX_DIFF_EXTENSIONS = ('.tex', '.cls', '.sty', '.lco', '.loc', '.bib')

# session compare 首跑要 prime + 重排，宽裕上限同 DiffReview.COMPARE_TIMEOUT_S。
PDF_DIFF_TIMEOUT_S = 600


class GitSection(object):
    '''Git 侧栏面板控制器（#443）。VSCode Source Control 式交互：
    Changes 档内直接提交（message 输入 + 文件勾选，无需弹窗），文件行支持
    勾选纳入提交 / 点击看 diff / 行内 Discard；Commits 档展示线性历史。

    升级为独立面板页后，「不适用」不再隐藏整个分区，而是页内空状态：
    无已保存文档 → No Document；git 集成偏好关 / git 未安装 → Unavailable；
    文档已保存但不在 repo 内 → 「初始化仓库」入口（快捷初始化）。

    刷新时机（事件驱动，无轮询）：活动文档切换、文档保存、仓库状态信号
    （.git/index、.git/HEAD 的 Gio.FileMonitor 覆盖终端里的 commit/pull；
    工作区根目录的目录监控覆盖顶层条目增删/改名）、从其他侧栏页切回 Git
    页时主动刷新（set_active），以及分支行刷新按钮 / win.git-refresh
    （命令面板、可选快捷键）手动触发。

    文件勾选 = git 暂存区状态（实时绑定）：勾选/取消立即 git add /
    git restore --staged，刷新时按 porcelain 的 index 位回显；无勾选时
    提交默认把全部改动加入暂存（VSCode smart commit 语义）。
    会话内记忆（不持久化）：commit message 按仓库根记忆（_messages）。
    '''

    def __init__(self, workspace):
        self.workspace = workspace
        self.settings = ServiceLocator.get_settings()
        self.document = None
        self.repo = None

        self.view = GitSectionView()
        self.view.button_refresh.connect('clicked', self.on_refresh_clicked)
        self.view.button_pull.connect('clicked', self.on_pull_clicked)
        self.view.button_push.connect('clicked', self.on_push_clicked)
        self.view.button_commit.connect('clicked', self.on_commit_clicked)
        self.view.button_ai_commit.connect('clicked', self.on_generate_message_clicked)
        self.view.button_error_copy.connect('clicked', self.on_error_copy_clicked)
        self.view.button_init.connect('clicked', self.on_init_clicked)
        self.view.message_text.get_buffer().connect('changed', self.on_message_changed)

        # Ctrl+Enter 在输入框内直接提交（VSCode 习惯键位）。
        key_controller = Gtk.EventControllerKey()
        self.view.message_text.add_controller(key_controller)
        key_controller.connect('key-pressed', self.on_message_key_pressed)

        self._messages = dict()   # repo root → 未提交的 commit message
        self._pdf_diff_running = False
        self._pdf_diff_token = 0
        # 在途查询期间用户点开的最新文件：当前查询结束时放弃旧结果改开它。
        self._pdf_diff_pending = None
        self._text_diff_request = 0
        self._saved_document = None
        # 每次切换仓库递增；旧仓库的异步写操作回调不得修改当前面板。
        self._operation_token = 0
        self._commit_inflight = False
        self._remote_inflight = None
        # 生成提交信息是后台只读任务；generation 递增使迟到结果失效。
        # cancel_event 只属于当前 generation，避免旧任务终止新任务的进程。
        self._message_generating = False
        self._message_generation = 0
        self._message_cancel_event = None
        self._ai_commit_action = None
        # 右键菜单当前作用的文件（菜单关闭后清空）。菜单项 action 不带参数，
        # 目标由它决定——与其它侧栏右键菜单同一套路。
        self._ctx_entry = None
        self._ctx_popover = None
        # Git 页是否可见（Sidebar 经 set_active 同步）：只在可见性翻转时刷新。
        self._active = False

        self._register_context_actions()
        self._register_ai_commit_action()
        # 视图只负责定位与弹出，菜单内容/状态由控制器给（它持有 repo 与信任流程）。
        self.view.file_row_context_menu_handler = self._show_file_row_menu

        workspace.connect('new_active_document', self.on_new_active_document)
        workspace.connect('document_removed', self.on_document_removed)
        self.settings.connect('settings_changed', self.on_settings_changed)
        self.update_ai_availability()
        self.set_document()

    # —— 改动文件行右键菜单 ————————————————————————————

    def _register_context_actions(self):
        '''在 main_window 注册 win.git-file-ctx-*（带 win. 前缀才能在
        PopoverMenu 里解析到窗口动作组）。

        git-file-ctx-staged 是布尔 stateful action：菜单渲染为「Staged」
        单一勾选项，勾选态 = 该文件已在暂存区；点击即切换 add / restore。
        其余为一次性动作，启用条件在弹出前按目标文件设置。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        if main_window.lookup_action('git-file-ctx-open') is not None:
            return  # 已注册过（视图重建/重复初始化时幂等）

        def add(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            main_window.add_action(action)

        add('git-file-ctx-open', self._on_ctx_open)
        add('git-file-ctx-diff', self._on_ctx_diff)
        add('git-file-ctx-copy-path', self._on_ctx_copy_path)
        add('git-file-ctx-copy-relative-path', self._on_ctx_copy_relative_path)
        add('git-file-ctx-show-folder', self._on_ctx_show_folder)
        add('git-file-ctx-discard', self._on_ctx_discard)

        staged_action = Gio.SimpleAction.new_stateful(
            'git-file-ctx-staged', None, GLib.Variant.new_boolean(False))
        # stateful action 被菜单点击时先发 change-state（这才是「新值」），
        # 再发 activate；默认 change-state 处理器会把 state 直接改掉，让
        # activate 读到的值依赖处理顺序。这里显式接管：只在真正执行 git
        # 成功路径上改 state，其余情况保持原值，语义不依赖信号顺序。
        staged_action.connect('change-state', self._on_ctx_staged_change_state)
        main_window.add_action(staged_action)

    def _register_ai_commit_action(self):
        '''注册拆分按钮箭头菜单里的「AI Agent 提交」动作。

        SplitButton 的 menu-model 用 win.git-ai-commit 解析到窗口动作组，
        与文件行右键菜单同一套做法；主键不经过这个 action。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        action = main_window.lookup_action('git-ai-commit')
        if action is None:
            action = Gio.SimpleAction.new('git-ai-commit', None)
            action.connect('activate', self.on_ai_commit_menu_activated)
            main_window.add_action(action)
        self._ai_commit_action = action

    def on_ai_commit_menu_activated(self, action, parameter):
        self.on_ai_commit_clicked(None)

    def _on_ctx_staged_change_state(self, action, value):
        '''把「新勾选值」交给 stage_paths；state 随即更新为最新值（成功
        与否都会在仓库刷新后由 _show_file_row_menu 重新对齐）。'''
        wanted = value.get_boolean()
        action.set_state(GLib.Variant.new_boolean(wanted))
        self._apply_staged(wanted)

    def _apply_staged(self, wanted):
        entry = self._ctx_entry
        if entry is None or self.repo is None:
            return
        paths = self._entry_index_paths(entry)
        if not self._is_trusted():
            self._request_trust(
                self._do_stage, paths, wanted, repo=self.repo,
                token=self._operation_token,
                on_cancel=lambda: self._set_ctx_staged_state(not wanted))
            return
        self._do_stage(paths, wanted)

    def _set_ctx_staged_state(self, staged):
        main_window = ServiceLocator.get_main_window()
        action = main_window.lookup_action('git-file-ctx-staged') if main_window else None
        if action is not None:
            action.set_state(GLib.Variant.new_boolean(staged))

    @staticmethod
    def _entry_index_paths(entry):
        return entry_index_paths(entry)

    def _do_stage(self, paths, wanted, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        self.show_error(None)
        repo.stage_paths(
            paths, wanted,
            lambda error: self.on_stage_done(error, repo, token))

    def _ctx_absolute_path(self):
        if self.repo is None or self._ctx_entry is None:
            return None
        return os.path.join(self.repo.root, self._ctx_entry['path'])

    def _show_file_row_menu(self, row, entry, x, y):
        '''右键回调：记下目标文件，按它当前状态刷新勾选/启用态，再交给视图弹出。'''
        self._ctx_entry = entry
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return

        staged = is_staged_status(entry['status'])
        staged_action = main_window.lookup_action('git-file-ctx-staged')
        if staged_action is not None:
            staged_action.set_enabled(self.repo is not None)
            staged_action.set_state(GLib.Variant.new_boolean(staged))

        absolute = self._ctx_absolute_path()
        exists = absolute is not None and os.path.exists(absolute)
        # 已删除（D）的文件磁盘上不存在：只能撤销改动 / 复制路径 / 看 diff，
        # 不能在编辑器里打开，也没有所在目录可显示。
        # hidden-when="action-disabled" 会把禁用项整条隐藏，不留灰行。
        open_action = main_window.lookup_action('git-file-ctx-open')
        if open_action is not None:
            open_action.set_enabled(exists)
        folder_action = main_window.lookup_action('git-file-ctx-show-folder')
        if folder_action is not None:
            folder_action.set_enabled(absolute is not None)
        discard_action = main_window.lookup_action('git-file-ctx-discard')
        if discard_action is not None:
            discard_action.set_enabled(self.repo is not None
                                       and self.repo.state is not None)

        self._ctx_popover = self.view.show_file_row_menu(
            row, entry, x, y, lambda popover: None,
            on_closed=self._clear_ctx_entry)

    def _clear_ctx_entry(self, popover):
        # 旧菜单的延迟清理不能误伤已经弹出的新菜单。
        if self._ctx_popover is popover:
            self._ctx_entry = None
            self._ctx_popover = None

    def _on_ctx_open(self, action, parameter):
        entry = self._ctx_entry
        absolute = self._ctx_absolute_path()
        if entry is None or absolute is None or not os.path.exists(absolute):
            return
        self.on_open_file_clicked(None, entry)

    def _on_ctx_diff(self, action, parameter):
        entry = self._ctx_entry
        if entry is None:
            return
        # 与行本体点击一致：LaTeX 族优先 PDF diff，否则/兜底文本 diff。
        self.on_file_row_activated(None, entry)

    def _on_ctx_copy_path(self, action, parameter):
        absolute = self._ctx_absolute_path()
        if absolute is None:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(absolute)

    def _on_ctx_copy_relative_path(self, action, parameter):
        '''相对路径的基准是仓库根——git status/porcelain 里的路径就是这个
        口径，复制出来可直接用于 git 命令与文档里的相对引用。'''
        entry = self._ctx_entry
        if entry is None or self.repo is None:
            return
        relpath = path_helpers.get_relative_path(
            os.path.join(self.repo.root, entry['path']), self.repo.root)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(relpath)

    def _on_ctx_show_folder(self, action, parameter):
        absolute = self._ctx_absolute_path()
        if absolute is None:
            return
        folder = os.path.dirname(absolute)
        if not folder:
            return
        try:
            folder_uri = GLib.filename_to_uri(folder)
        except Exception:
            return
        if not folder_uri.endswith('/'):
            folder_uri += '/'
        # 统一走 uri_launcher：沙盒里 Gio.AppInfo 看不到宿主的文件管理器。
        uri_launcher.open_uri(folder_uri)

    def _on_ctx_discard(self, action, parameter):
        entry = self._ctx_entry
        if entry is None:
            return
        # 与行内 Discard 按钮同一条确认 + 信任门链路。
        self.on_discard_clicked(None, entry)

    def on_new_active_document(self, workspace, document):
        self.set_document()

    def on_document_removed(self, workspace, document):
        # 与 Document Stats 同理：活动文档清空没有 new_active_document(None)。
        if workspace.get_active_document() is None:
            self.set_document()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section == 'preferences' and item in ('git_integration', 'git_sidebar_panel'):
            self.set_document()
        elif section == 'preferences' and item == 'ai_fix_enabled':
            self.update_ai_availability()
        elif section == 'preferences' and item is None:
            # 整表重置发送 item=None；所有 Git 相关开关都要重新读取，
            # 否则侧栏会停留在重置前的可见/可用状态。
            self.set_document()
            self.update_ai_availability()

    def set_document(self):
        document = self.workspace.get_active_document()
        document_changed = document is not self.document

        # 'saved' / 'filename_change' 跟随活动文档：保存后刷新状态；
        # 未命名文档首次保存或 Save As 到另一个目录后，必须重新探测仓库，
        # 否则面板会停在 No Document，或继续操作另一个旧仓库。
        if document is not self._saved_document:
            if self._saved_document is not None:
                for change_code, callback in (
                        ('saved', self.on_document_saved),
                        ('filename_change', self.on_document_filename_changed),
                        ('modified_changed', self.on_document_modified_changed)):
                    try:
                        self._saved_document.disconnect(change_code, callback)
                    except (KeyError, AttributeError):
                        pass
            self._saved_document = document
            if document is not None:
                document.connect('saved', self.on_document_saved)
                document.connect('filename_change', self.on_document_filename_changed)
                document.connect('modified_changed', self.on_document_modified_changed)

        self.document = document
        repo = None
        if (document is not None
                and self.settings.get_value('preferences', 'git_integration')):
            repo = GitRepository.get_for_path(document.get_filename())
        if document_changed or repo is not self.repo:
            # 旧文本/PDF 查询即使稍后返回，也不能把旧仓库或旧文档的内容
            # 显示到当前上下文。
            self._pdf_diff_token += 1
            self._pdf_diff_running = False
            self._pdf_diff_pending = None
            self._text_diff_request += 1
        if repo is not self.repo:
            if self.repo is not None:
                for change_code, callback in (
                        ('state_changed', self.on_repo_state_changed),
                        ('state_error', self.on_repo_state_error)):
                    try:
                        self.repo.disconnect(change_code, callback)
                    except (KeyError, TypeError, AttributeError):
                        pass
            self.repo = repo
            self._operation_token += 1
            self._commit_inflight = False
            self._remote_inflight = None
            self._invalidate_message_generation()
            self.view.set_generating(False)
            # 旧 PDF compare 仍可能占用 document 自己的外部查询占位；
            # 回调会按 token 丢弃结果，但必须允许新文档发起自己的查询。
            if self.repo is not None:
                self.repo.connect('state_changed', self.on_repo_state_changed)
                self.repo.connect('state_error', self.on_repo_state_error)
                # 换仓库：恢复该仓库未提交的 message（会话内记忆）。
                self._load_message()

        self.update_view()

    def on_document_saved(self, document):
        if self.repo is not None:
            self.repo.refresh()

    def on_document_filename_changed(self, document, filename=None):
        if document is self.document:
            # Save As 到同仓库的另一路径也会改变 diff 的目标文件。
            self._pdf_diff_token += 1
            self._pdf_diff_running = False
            self._pdf_diff_pending = None
            self._text_diff_request += 1
            self.set_document()

    def on_document_modified_changed(self, document):
        if document is self.document:
            # 首次键入/保存会改变“是否存在可 smart commit 的未保存文档”，
            # 也会改变 pull 的安全性；modified-changed 只在脏状态翻转时触发。
            self.update_view()

    def on_repo_state_changed(self, repo):
        if repo is self.repo:
            self.update_view()

    def on_repo_state_error(self, repo, error):
        if repo is self.repo:
            if error:
                self.show_error(error)
            # 写后刷新失败也要恢复按钮，不能让提交/远程操作永久禁用。
            self.update_view()

    def _panel_enabled(self):
        return (self.settings.get_value('preferences', 'git_integration')
                and self.settings.get_value('preferences', 'git_sidebar_panel')
                and git_available())

    def _init_directory(self):
        '''返回可用于快捷初始化的目录；没有可初始化的目录时返回 None。

        只在文档已保存（有绝对路径）时提供：未命名文档没有所属目录，
        git init 出来的仓库也无处安放。'''
        if self.document is None:
            return None
        filename = self.document.get_filename()
        if filename is None:
            return None
        directory = os.path.dirname(os.path.realpath(filename))
        if not directory or not os.path.isdir(directory):
            return None
        return directory

    def set_active(self, active):
        '''Git 页可见性变化（Sidebar 在侧栏栈切换时调用）：从其他页切回
        Git 页时立即刷新一次，覆盖离开期间工作区里发生的外部改动。幂等：
        可见性没翻转时不重复刷新。'''
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        if active:
            self.refresh_now()

    def on_refresh_clicked(self, button):
        self.refresh_now()

    def refresh_now(self):
        '''重拉当前仓库的分支/历史/改动状态。手动刷新按钮与 win.git-refresh
        （命令面板 / 可配置快捷键）共用此入口。状态层合并在途请求，连续
        触发不会派生并发 git 进程。'''
        if self.repo is None:
            return
        self.repo.refresh()

    def update_view(self):
        '''按当前条件把页面切到对应状态。

        判据顺序即状态优先级：git 可执行 → 集成偏好开 → 有已保存文档 →
        有仓库；前三层不满足时分别给 Unavailable / No Document / Init
        空状态，而不是留白。'''
        if not git_available():
            self.view.show_unavailable(_('The git executable was not found in PATH'))
            return
        if not self.settings.get_value('preferences', 'git_integration'):
            self.view.show_unavailable(_('Git integration is disabled in Preferences'))
            return
        if self.document is None or self.document.get_filename() is None:
            # 空状态页会盖住仓库列表，但旧行及其 item_data 仍持有文件路径和
            # 回调。主动清空，避免最后一个文档关闭后继续保留这些模型。
            self.view.clear_file_rows()
            self.view.populate_history([])
            self._ctx_entry = None
            self.view.show_no_document()
            return
        if self.repo is None:
            self.view.show_init()
            return
        state = self.repo.state
        # 刚连上仓库时状态还在后台线程里跑：留白等 state_changed，别把
        # 「尚未取到状态」误当成「没有仓库」而闪回初始化页。
        if state is None:
            return
        self.view.show_repository()

        # 分支 + ahead/behind
        branch_text = display_git_text(state['branch']) or _('(no commits yet)')
        self.view.label_branch.set_text(branch_text)
        # 分支名中间省略时，hover 仍可看到完整名称。
        self.view.label_branch.set_tooltip_text(branch_text)
        marks = []
        if state['ahead']:
            marks.append('↑ %d' % state['ahead'])
        if state['behind']:
            marks.append('↓ %d' % state['behind'])
        if marks:
            self.view.label_ahead_behind.set_text(' '.join(marks))
            self.view.label_ahead_behind.set_visible(True)
        elif state['upstream']:
            self.view.label_ahead_behind.set_text(_('synced'))
            self.view.label_ahead_behind.set_visible(True)
        else:
            self.view.label_ahead_behind.set_visible(False)

        # 推送只在「配了远程 + 有东西可推」时可用：本地领先远程，或还没建立
        # upstream（首次推送会自动 --set-upstream）。纯本地项目或已有 upstream
        # 且不领先 → 灰掉并说明原因，避免点了只得到 "Everything up-to-date"。
        has_remote = bool(state['remotes'])
        has_upstream = state['upstream'] is not None
        remote_busy = (self._remote_inflight is not None
                       or self._index_write_busy() or self._commit_inflight)
        self.view.button_push.set_sensitive(
            has_remote and bool(state['branch']) and not self._commit_inflight
            and not remote_busy
            and (bool(state['ahead']) or not has_upstream))
        self.view.button_push.set_tooltip_text(
            _('Push Commits to the Remote') if has_remote
            else _('No remote repository is set up for this project'))

        # 拉取需要 upstream：没有它 git pull 只会吐 "no tracking information"。
        # 先把按钮灰掉，并指向「先推送一次」这条唯一出路。
        self.view.button_pull.set_sensitive(has_upstream and not remote_busy)
        self.view.button_pull.set_tooltip_text(
            _('Update this branch from the remote (fast-forward only)')
            if has_upstream
            else _('Push this branch once to set its upstream, then you can pull'))

        # 改动文件行（勾选状态跨刷新保留，新文件按 untracked 默认值）。
        self._populate_changes(state['changed_files'])
        self._update_commit_sensitivity()

        # 线性历史（Commits 档，切换档位时内容已就绪）。
        self.view.populate_history(state['history'])

    # —— Changes 档：文件行与提交 ————————————————————————

    def _populate_changes(self, changed_files):
        self.view.clear_file_rows()
        for entry in changed_files:
            path = entry['path']
            row, check, open_button, discard = self.view.build_file_row(entry)
            # 勾选状态 = 暂存区状态。先 set_active 再 connect，避免程序化
            # 设置触发一次多余的 add/restore。
            check.set_active(is_staged_status(entry['status']))
            check.connect('toggled', self.on_file_check_toggled, entry)
            open_button.connect('clicked', self.on_open_file_clicked, entry)
            # 已删除（D）的文件磁盘上不存在：查看文件按钮灰掉。
            open_button.set_sensitive(
                os.path.exists(os.path.join(self.repo.root, path)))
            discard.connect('clicked', self.on_discard_clicked, entry)
            row.connect('activated', self.on_file_row_activated, entry)
            self.view.append_file_row(row)
        if not changed_files:
            self.view.set_clean()

    def on_file_check_toggled(self, check, entry):
        '''勾选/取消 = 暂存/取消暂存（实时绑定，命令在后台串行执行）。'''
        if self.repo is None:
            return
        self.show_error(None)
        wanted = check.get_active()
        paths = self._entry_index_paths(entry)
        if not self._is_trusted():
            # 暂存不是只读操作：git add/reset 改写 index 会触发仓库自带的
            # post-index-change hook，add 还会跑仓库配置的 clean filter。
            # 取消信任时把复选框恢复为实际 index 状态，不能留下“已暂存”
            # 的假象；确认对话框期间的程序性 state_changed 不会触发 toggled。
            self._request_trust(
                self._do_stage, paths, wanted, repo=self.repo,
                token=self._operation_token,
                on_cancel=lambda: self._restore_file_check(check, not wanted))
            return
        self._do_stage(paths, wanted)

    def _restore_file_check(self, check, active):
        '''程序性恢复勾选值时必须屏蔽 toggled，否则会再次发起 stage 和
        信任确认，形成“取消后又弹窗”的循环。'''
        try:
            check.handler_block_by_func(self.on_file_check_toggled)
        except (TypeError, AttributeError):
            pass
        try:
            check.set_active(active)
        finally:
            try:
                check.handler_unblock_by_func(self.on_file_check_toggled)
            except (TypeError, AttributeError):
                pass

    def on_stage_done(self, error, repo=None, token=None):
        if repo is not None and repo is not self.repo:
            return
        if token is not None and token != self._operation_token:
            return
        if error:
            self.show_error(error)
            # 立即按最后一次有效状态恢复复选框；随后 refresh 会给出最终值。
            self.update_view()

    def _staged_paths(self):
        '''当前已暂存的文件（porcelain index 位）。'''
        if self.repo is None or self.repo.state is None:
            return []
        paths = []
        for entry in self.repo.state['changed_files']:
            if not is_staged_status(entry['status']):
                continue
            for path in entry_index_paths(entry):
                if path not in paths:
                    paths.append(path)
        return paths

    def _all_changed_paths(self):
        '''全部改动路径：无勾选时默认全部进入暂存（VSCode smart commit）。

        重命名必须包含旧路径，否则 `git add -A -- 新路径` 不会记录旧路径
        的删除，提交后仓库里会同时留下旧、新两个文件。'''
        if self.repo is None or self.repo.state is None:
            return []
        paths = []
        for entry in self.repo.state['changed_files']:
            for path in entry_index_paths(entry):
                if path not in paths:
                    paths.append(path)
        # 磁盘尚未变化、只有未保存缓冲区的文档不在 status 里，但 smart
        # commit 会先保存它；必须提前纳入文件列表，否则按钮可能禁用或漏提交。
        for path in self._unsaved_repo_paths(self.repo):
            if path not in paths:
                paths.append(path)
        return paths

    def _commit_selection(self):
        '''返回 (paths, stage_all)。

        有暂存内容时只提交 index，不能把 MM 文件的未暂存工作区改动一起
        add 进去；完全没有暂存内容时才采用 smart commit：保存并暂存全部。'''
        staged = self._staged_paths()
        if staged:
            return staged, False
        return self._all_changed_paths(), True

    def _current_message(self):
        start = self.view.message_text.get_buffer().get_start_iter()
        end = self.view.message_text.get_buffer().get_end_iter()
        return self.view.message_text.get_buffer().get_text(start, end, False).strip()

    def _index_write_busy(self):
        repo = self.repo
        return bool(repo is not None and hasattr(repo, 'is_write_busy')
                    and repo.is_write_busy())

    def _update_commit_sensitivity(self):
        has_files = bool(self._all_changed_paths())
        busy = (self._commit_inflight or self._message_generating
                or self._index_write_busy()
                or self._remote_inflight is not None)
        self.view.button_commit.set_sensitive(
            bool(self._current_message()) and has_files and not busy)
        # 生成期间 AI 主按钮变成取消入口，不能因为 busy 被禁用。
        self.view.button_ai_commit.set_sensitive(
            self._message_generating or (has_files and not busy))
        action = getattr(self, '_ai_commit_action', None)
        if action is not None:
            action.set_enabled(
                bool(is_ai_agent_enabled(self.settings)
                     and has_files and not busy))

    def update_ai_availability(self):
        '''AI 总开关关闭时入口消失（不是置灰），开启时重算可用性。'''
        enabled = is_ai_agent_enabled(self.settings)
        cancelled_generation = (
            not enabled and getattr(self, '_message_generating', False))
        if cancelled_generation:
            self._invalidate_message_generation()
            self.view.set_generating(False)
        self.view.button_ai_commit.set_visible(enabled)
        action = getattr(self, '_ai_commit_action', None)
        if action is not None:
            action.set_enabled(enabled)
        if enabled or cancelled_generation:
            # 取消生成会解除它对 Commit 的占用；其它忙碌条件仍由同一规则
            # 统一判断，不能在关闭 AI 时直接把 Commit 设为可用。
            self._update_commit_sensitivity()
        else:
            self.view.button_ai_commit.set_sensitive(False)

    def on_message_changed(self, buffer):
        start = buffer.get_start_iter()
        end = buffer.get_end_iter()
        text = buffer.get_text(start, end, False)
        self.view.set_message_placeholder_visible(not text)
        if self.repo is not None:
            self._messages[self.repo.root] = text
        self._update_commit_sensitivity()

    def _load_message(self):
        '''换仓库后恢复该仓库未提交的 message（无记忆则清空）。'''
        text = self._messages.get(self.repo.root, '') if self.repo is not None else ''
        buffer = self.view.message_text.get_buffer()
        buffer.set_text(text or '')
        self.view.set_message_placeholder_visible(not text)

    def on_message_key_pressed(self, controller, keyval, keycode, state):
        # Ctrl+Return / Ctrl+KP_Enter 提交；其余键交给输入框（Enter 换行，
        # 与 VSCode 的多行 message 输入一致）。键位来自共享的固定快捷键表。
        for accelerator in COMMIT_ACCELS:
            parsed_accel = Gtk.accelerator_parse(accelerator)
            if (parsed_accel[0]
                    and keyval == parsed_accel[1]
                    and (state & parsed_accel[2]) == parsed_accel[2]):
                self.on_commit_clicked(None)
                return True
        return False

    def on_commit_clicked(self, button):
        if (not self._panel_enabled() or self.repo is None
                or self.repo.state is None or self._commit_inflight
                or self._message_generating
                or self._remote_inflight is not None
                or self._index_write_busy()):
            return
        message = self._current_message()
        files, stage_all = self._commit_selection()
        if not message or not files:
            return
        if not self._is_trusted():
            self._request_trust(
                self.do_commit, files, message, stage_all, repo=self.repo)
            return
        self.do_commit(files, message, stage_all)

    def do_commit(self, files=None, message=None, stage_all=False, repo=None,
                  token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo:
            return
        if message is None:
            message = self._current_message()
        if files is None:
            files, stage_all = self._commit_selection()
        if not message or not files:
            return
        self.show_error(None)
        # smart commit 要提交磁盘上的最新内容；有暂存内容时不能保存并入
        # 这些文件的未暂存修改，否则会破坏用户刻意拆分的提交。
        if stage_all:
            saved_paths = self._save_open_documents(repo)
            if saved_paths is None:
                self.show_error(_('Commit failed'))
                return
            for path in saved_paths:
                if path not in files:
                    files.append(path)
        self._commit_inflight = True
        self._update_commit_sensitivity()
        repo.commit(files, message,
                    lambda error: self.on_commit_done(error, repo, token),
                    stage=stage_all)

    def on_commit_done(self, error, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is not self.repo or token != self._operation_token:
            return
        self._commit_inflight = False
        if error:
            self.show_error(error)
            self._update_commit_sensitivity()
            return
        # 成功：清空 message（含记忆）；_stage_done 已触发状态刷新。
        self._messages[repo.root] = ''
        self.view.message_text.get_buffer().set_text('')
        self._update_commit_sensitivity()

    # —— AI 生成提交信息 ——————————————————————————————

    def _invalidate_message_generation(self):
        '''作废当前任务并请求取消；只操作属于该 generation 的事件。'''
        cancel_event = self._message_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        self._message_cancel_event = None
        self._message_generation += 1
        self._message_generating = False

    def on_cancel_message_clicked(self, button):
        if not self._message_generating:
            return
        # 先递增 generation 并恢复界面；后台进程树由工作线程自行终止，
        # 不阻塞 GTK 主线程，迟到结果也会被 generation 校验丢弃。
        self._invalidate_message_generation()
        self.view.set_generating(False)
        self._update_commit_sensitivity()

    def on_generate_message_clicked(self, button):
        '''根据当前改动生成提交信息，只回填输入框，不提交；生成中同一
        按钮（左侧主按钮）承担取消。'''
        if self._message_generating:
            self.on_cancel_message_clicked(button)
            return
        if (not self._panel_enabled() or self.repo is None
                or self.repo.state is None or self._commit_inflight
                or self._remote_inflight is not None
                or self._index_write_busy()):
            return
        if not is_ai_agent_enabled(self.settings):
            return
        agent_runner._ = _
        tool_config = agent_runner.resolve_tool_config(
            self.settings.get_value('preferences', 'ai_fix_tools'),
            self.settings.get_value('preferences', 'ai_fix_active_tool'))
        if tool_config is None:
            self._toast(_('No agent tool configured. '
                          'Add one in Preferences → General → AI Settings.'))
            return
        if message_template_for(tool_config) is None:
            self._toast(_('{tool} cannot generate commit messages. '
                          'Choose another tool or set a message template in '
                          'Preferences → General → AI Settings.')
                        .format(tool=tool_config.get('name', 'agent')))
            return
        files, stage_all = self._commit_selection()
        if not files:
            return
        repo = self.repo
        token = self._operation_token
        # smart commit 会提交磁盘上的最新内容；生成提交信息也要基于同一份
        # 内容，因此先保存仓库内打开的文档。只提交暂存内容时不保存，避免把
        # 未暂存编辑写进磁盘。
        if stage_all:
            saved_paths = self._save_open_documents(repo)
            if saved_paths is None:
                self.show_error(_('Could not save the open documents'))
                return
            for path in saved_paths:
                if path not in files:
                    files.append(path)

        self.show_error(None)
        self._message_generating = True
        self._message_generation += 1
        generation = self._message_generation
        cancel_event = threading.Event()
        self._message_cancel_event = cancel_event
        draft = self._current_message()
        self.view.set_generating(True)
        self._update_commit_sensitivity()
        threading.Thread(
            target=self._generate_message_thread,
            args=(repo, token, generation, tool_config, files,
                  not stage_all, draft, cancel_event),
            daemon=True).start()

    def _generate_message_thread(self, repo, token, generation, tool_config,
                                 files, staged_only, draft, cancel_event):
        '''后台读取 diff → 组 prompt → 跑一次性 Agent 命令。'''
        if cancel_event.is_set():
            return False
        try:
            context = repo.message_context(
                files, staged_only, cancel_event=cancel_event)
            if cancel_event.is_set() or context.get('cancelled'):
                return False
            if context.get('error'):
                GLib.idle_add(
                    self.on_message_generated, False, '', context['error'],
                    repo, token, generation)
                return False
            # prompt 走 argv：Unix 单参数上限 128 KiB，Windows 命令行总长
            # 32 KiB。留足历史/文件清单的余量。
            limit = 24000 if os.name == 'nt' else 60000
            diff_text = truncate_diff(context.get('diff', ''), limit)
            prompt = build_git_message_prompt(
                files, context.get('untracked'), context.get('history'),
                diff_text, stat_text=context.get('stat'),
                draft=draft, cwd=repo.root,
                untracked_files=context.get('untracked_files'))
            ok, stdout, error = agent_runner.run_once(
                tool_config, prompt, repo.root, cancel_event=cancel_event)
        except Exception as exception:
            if cancel_event.is_set():
                return False
            ok, stdout, error = False, '', str(exception)
        if cancel_event.is_set():
            return False
        GLib.idle_add(
            self.on_message_generated, ok, stdout, error,
            repo, token, generation)
        return False

    def on_message_generated(self, ok, stdout, error, repo, token, generation):
        if generation != self._message_generation:
            return False
        if repo is not self.repo or token != self._operation_token:
            return False
        self._message_generating = False
        self._message_cancel_event = None
        self.view.set_generating(False)
        self._update_commit_sensitivity()
        if not is_ai_agent_enabled(self.settings):
            return False
        if not ok:
            self.show_error(_('Could not generate a commit message'))
            detail = (error or '').strip()
            if detail:
                self._toast(detail[:200])
            return False
        message = clean_commit_message(stdout)
        if not message:
            self.show_error(_('Could not generate a commit message'))
            return False
        self.show_error(None)
        current = self._current_message()
        if current and current != message:
            self._confirm_replace_message(message, repo, token)
        else:
            self._apply_generated_message(message)
        return False

    def _confirm_replace_message(self, message, repo, token):
        dialog = Adw.AlertDialog(
            heading=_('Replace Commit Message?'),
            body=_('The message currently in the box will be replaced.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('replace', _('Replace'))
        dialog.set_response_appearance(
            'replace', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')

        def on_response(dialog, response):
            if (response == 'replace' and repo is self.repo
                    and token == self._operation_token):
                self._apply_generated_message(message)

        dialog.connect('response', on_response)
        dialog.present(ServiceLocator.get_main_window())

    def _apply_generated_message(self, message):
        buffer = self.view.message_text.get_buffer()
        buffer.begin_user_action()
        buffer.set_text(message)
        buffer.place_cursor(buffer.get_start_iter())
        buffer.end_user_action()

    # —— AI 提交 ————————————————————————————————————————

    def on_ai_commit_clicked(self, button):
        '''用 AI 提交已暂存内容；无暂存内容时先保存并暂存全部改动。'''
        if (not self._panel_enabled() or self.repo is None
                or self.repo.state is None or self._commit_inflight
                or self._message_generating
                or self._remote_inflight is not None
                or self._index_write_busy()):
            return
        if not is_ai_agent_enabled(self.settings):
            return
        files, stage_all = self._commit_selection()
        if not files:
            return
        # 保存与暂存都推迟到预览确认（或信任目录直发）之后：取消预览不得
        # 改写磁盘文档或 Git index。
        self._start_ai_commit(
            files, repo=self.repo, token=self._operation_token,
            stage_all=stage_all)

    def on_stage_all_for_ai_done(self, error, files, repo=None, token=None,
                                 prompt=None, tool_config=None, cwd=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is not self.repo or token != self._operation_token:
            return
        self._commit_inflight = False
        self._update_commit_sensitivity()
        if error:
            self.show_error(error)
            # smart commit 开始前没有已暂存内容；暂存中途失败可能留下部分
            # 条目，尽力把这些路径移出 index，恢复确认前的状态。
            if files:
                try:
                    repo.stage_paths(files, False)
                except Exception:
                    pass
            return
        if prompt is not None:
            self._execute_ai_commit(prompt, tool_config, cwd)
            return
        self._start_ai_commit(files, repo=repo, token=token, stage_all=True)

    def _start_ai_commit(self, files, repo=None, token=None, stage_all=False):
        '''组装提示词：未信任目录先走 Send to Agent 预览确认。'''
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        agent_runner._ = _
        tool_config = agent_runner.resolve_tool_config(
            self.settings.get_value('preferences', 'ai_fix_tools'),
            self.settings.get_value('preferences', 'ai_fix_active_tool'))
        if tool_config is None:
            self._toast(_('No agent tool configured. '
                          'Add one in Preferences → General → AI Settings.'))
            return
        # 仅提交 index 时不再保存缓冲区，以免把未暂存修改写入磁盘、
        # 破坏用户刻意拆分的提交；smart commit 的保存与暂存推迟到确认后。
        cwd = repo.root
        prompt = build_git_commit_prompt(
            files, self._current_message(), cwd, staged_only=not stage_all)
        if self._ai_dir_trusted(cwd):
            self._prepare_and_execute_ai_commit(
                prompt, tool_config, cwd, repo=repo, token=token,
                files=files, stage_all=stage_all)
            return
        from setzer.ai_fix.preview_dialog import PreviewDialog
        dialog = PreviewDialog(ServiceLocator.get_main_window())
        dialog.present_for(
            parent=ServiceLocator.get_main_window(),
            prompt=prompt,
            tool_name=tool_config.get('name', 'agent'),
            cwd=cwd,
            on_send_cb=lambda edited_prompt, dont_ask:
            self.on_ai_commit_confirmed(
                edited_prompt, dont_ask, tool_config, cwd,
                repo=repo, token=token, files=files, stage_all=stage_all))

    def _ai_dir_trusted(self, cwd):
        # AI 提交的授权与编译修复、选区批注分开，避免一次“不再询问”
        # 放行会创建提交的不同操作。精确 / 递归范围使用统一路径语义。
        trusted = self.settings.get_value(
            'preferences', 'ai_fix_git_trusted_dirs') or []
        return path_helpers.is_location_trusted(trusted, cwd, cwd)

    def on_ai_commit_confirmed(self, prompt, dont_ask, tool_config, cwd,
                               repo=None, token=None, files=None,
                               stage_all=False):
        if repo is not None and (repo is not self.repo
                                 or token != self._operation_token):
            return
        if dont_ask:
            trusted = list(self.settings.get_value(
                'preferences', 'ai_fix_git_trusted_dirs') or [])
            updated = path_helpers.add_trusted_location(trusted, cwd)
            if updated != trusted:
                self.settings.set_value(
                    'preferences', 'ai_fix_git_trusted_dirs', updated)
                self.settings.pickle()
                self._toast(_('Added to trusted projects'))
        self._prepare_and_execute_ai_commit(
            prompt, tool_config, cwd, repo=repo, token=token,
            files=files, stage_all=stage_all)

    def _prepare_and_execute_ai_commit(self, prompt, tool_config, cwd,
                                       repo=None, token=None, files=None,
                                       stage_all=False):
        """确认后（或信任目录直发）再保存并暂存，然后启动 Agent。

        只在 stage_all 时改写工作区与 index；仅提交 index 时不再保存
        缓冲区，避免把未暂存修改写进磁盘、破坏用户刻意拆分的提交。
        """
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        if not stage_all:
            self._execute_ai_commit(prompt, tool_config, cwd)
            return
        self.show_error(None)
        saved_paths = self._save_open_documents(repo)
        if saved_paths is None:
            self.show_error(_('Commit failed'))
            return
        files = list(files or [])
        for path in saved_paths:
            if path not in files:
                files.append(path)
        self._commit_inflight = True
        self._update_commit_sensitivity()
        repo.stage_paths(
            files, True,
            lambda error: self.on_stage_all_for_ai_done(
                error, files, repo=repo, token=token,
                prompt=prompt, tool_config=tool_config, cwd=cwd))

    def _execute_ai_commit(self, prompt, tool_config, cwd):
        '''提交提示词交给统一复用的 Agent 会话；外部模式复用持久 PTY 会话。

        与批注 / Build Log / 顶栏 / Chat @agent 共享同一个 Agent CLI 会话（只要
        工具未切换且进程仍活着）；确认后不弹窗、不跳转：只发一条带「Show」按钮
        的 toast，点击时把会话标签区弹出为独立窗口。
        '''
        from setzer.ai_fix import agent_session as agent_session_module
        embedded = (agent_session_module.VTE_AVAILABLE
                    and self.settings.get_value(
                        'preferences', 'ai_fix_embedded_terminal'))
        if embedded:
            agent_session_module._ = _
            sessions = self.workspace.get_agent_sessions()
            raw_sessions = getattr(sessions, 'sessions', None)
            known_sessions = (
                list(raw_sessions) if isinstance(raw_sessions, (list, tuple)) else [])
            session = sessions.session_for_commit(cwd)

            def on_done(success, msg, session_used):
                if not success:
                    # 只清理本次新建的失败会话；复用的既有会话保留，避免误杀。
                    current_sessions = getattr(sessions, 'sessions', None)
                    still_known = (
                        session_used in current_sessions
                        if isinstance(current_sessions, (list, tuple))
                        else True)
                    if session_used not in known_sessions and still_known:
                        sessions.remove(session_used)
                    self._toast(msg)
                    return
                show_toast(
                    _('AI is committing in the background…'),
                    button_label=_('Show'),
                    on_button_clicked=self.workspace.pop_out_agent_terminal)

            from setzer.ai_fix.agent_sessions import send_with_tool_confirmation
            send_with_tool_confirmation(session, prompt, cwd, on_done=on_done)
            return

        terminal_cmd = self.settings.get_value(
            'preferences', 'ai_fix_terminal_cmd') or None
        from setzer.ai_fix.agent_sessions import send_external_prompt

        def on_external_done(success, msg, _session_used):
            if success:
                show_toast(_('AI is committing in the background…'))
            else:
                self._toast(msg)

        if send_external_prompt(
                self.workspace, tool_config, prompt, cwd, filename=None,
                settings=self.settings, terminal_cmd=terminal_cmd,
                on_done=on_external_done):
            return

        from setzer.ai_fix import agent_runner
        agent_runner._ = _
        success, msg = agent_runner.run_headed(
            tool_config, prompt, cwd, None, terminal_cmd=terminal_cmd)
        if success:
            show_toast(_('AI is committing in the background…'))
        else:
            self._toast(msg)

    @staticmethod
    def _repo_relative_filename(repo, filename):
        '''filename 的仓库根相对路径；不在仓库内返回 None。

        用词法 abspath 而不是 realpath：仓库内的符号链接文档应按链接本身
        的路径交给 Git，不能因目标位于仓库外就漏掉。'''
        if repo is None or not filename:
            return None
        root = os.path.realpath(repo.root)
        absolute = os.path.abspath(filename)
        try:
            relative = os.path.relpath(absolute, root)
        except ValueError:
            return None
        if relative == os.pardir or relative.startswith(os.pardir + os.sep):
            return None
        return relative.replace(os.sep, '/')

    def _unsaved_repo_paths(self, repo):
        paths = []
        workspace = getattr(self, 'workspace', None)
        if repo is None or workspace is None:
            return paths
        for document in workspace.get_all_documents():
            if not document.source_buffer.get_modified():
                continue
            relative = self._repo_relative_filename(repo, document.get_filename())
            if relative is not None and relative not in paths:
                paths.append(relative)
        return paths

    def _has_unsaved_open_documents(self, repo):
        '''仓库内是否有已修改但尚未落盘的编辑器缓冲区。'''
        return bool(self._unsaved_repo_paths(repo))

    def _save_open_documents(self, repo=None):
        '''保存仓库内所有已修改文档。

        全部成功时返回本次实际保存的仓库相对路径列表；任一失败返回 None。
        返回路径用于 smart commit：旧 status 可能尚未包含“磁盘原本干净、
        只有未保存缓冲区”的文件，保存后必须把这些新路径加入 `git add -A`。'''
        if repo is None:
            repo = self.repo
        if repo is None:
            return None
        saved_paths = []
        for document in self.workspace.get_all_documents():
            filename = document.get_filename()
            relative = self._repo_relative_filename(repo, filename)
            if relative is None or not document.source_buffer.get_modified():
                continue
            if not document.save_to_disk(show_toast=False):
                return None
            if relative not in saved_paths:
                saved_paths.append(relative)
        return saved_paths

    # —— 文件行：diff / 查看文件 / Discard ——————————————————

    def on_file_row_activated(self, row, entry):
        '''点击文件行：LaTeX 族文件优先走 PhiTeX PDF diff（工作区 vs HEAD
        的编译级 diff），条件不满足或失败兜底文本统一 diff。均只读，不需
        信任门。路径绑定进回调，弹窗标题/副标题用它。'''
        if entry['path'].lower().endswith(LATEX_DIFF_EXTENSIONS):
            if self._open_pdf_diff(entry):
                return
        self._show_text_diff(entry)

    def _show_text_diff(self, entry):
        '''并排文本 diff 窗口（非 LaTeX 文件，或 PDF diff 不可用时的兜底）。'''
        if self.repo is None:
            return
        self._text_diff_request += 1
        request = self._text_diff_request
        repo = self.repo
        self.repo.file_versions(
            entry['path'],
            lambda error, old_text, new_text, path=entry['path']:
            self.on_diff_done(error, old_text, new_text, path,
                              repo=repo, request=request))

    def on_diff_done(self, error, old_text, new_text, path, repo=None,
                     request=None):
        if (repo is not None and repo is not self.repo) or (
                request is not None and request != self._text_diff_request):
            return
        if error:
            self.show_error(display_git_text(error))
            return
        window = DiffWindow(display_git_text(path), old_text, new_text,
                            ServiceLocator.get_main_window())
        window.present()

    def _pdf_diff_session(self, document):
        '''PDF diff 的前置条件检查，通过返回 PhitexSession，否则 None。

        条件：活动文档有 build_system + preview（可编译可交付）、
        PhiTeX ≥1.0.3（supports_compare）、watch session 存活、
        Diff 无在途 compare（JOB-diff session 并发会互相污染）。'''
        build_system = getattr(document, 'build_system', None)
        if build_system is None or getattr(document, 'preview', None) is None:
            return None
        if not PhitexSession.supports_compare():
            return None
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is None or diff_review.is_query_running():
            return None
        builder = build_system.builders.get('build_latex')
        session = getattr(builder, 'phitex_session', None) if builder else None
        if session is None or session.pid is None:
            return None
        return session

    def _pdf_diff_backend(self, document):
        '''PDF diff 用哪个 compare 后端：非 PhiTeX 文档走 latexdiff 通用
        后端，PhiTeX 文档仍走原来的活 session 门控。'''
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None) if build_system else None
        if diff_review is not None:
            support = getattr(diff_review, 'typeset_diff_support', None)
            if callable(support):
                try:
                    available, _reason = support()
                    if not available:
                        return None
                except Exception:
                    pass
            getter = getattr(diff_review, 'get_compare_backend', None)
            if callable(getter):
                try:
                    backend = getter()
                except Exception:
                    backend = None
                if backend is not None and not getattr(backend, 'realtime', False):
                    return backend
        session = self._pdf_diff_session(document)
        if session is None:
            return None
        from setzer.document.diff_view import compare_backend
        return compare_backend.PhiTexCompareBackend(session)

    def _preview_target_document(self):
        '''PDF diff 对准预览/编译目标文档（多文件工程里是 root 而非当前子文件）。'''
        workspace = getattr(self, 'workspace', None)
        getter = getattr(workspace, 'get_preview_target_document', None)
        if callable(getter):
            try:
                target = getter()
            except Exception:
                target = None
            if target is not None:
                return target
        return self.document

    @staticmethod
    def _discard_unused_pdf_backend(backend, diff_review=None):
        if backend is None or getattr(backend, 'realtime', False):
            return
        discard = getattr(diff_review, 'discard_external_backend', None)
        if callable(discard):
            try:
                discard(backend)
                return
            except Exception:
                pass
        try:
            backend.stop()
        except Exception:
            pass
        try:
            backend.cleanup()
        except Exception:
            pass

    def _open_pdf_diff(self, entry):
        '''尝试展示「工作区 vs HEAD」的编译级 PDF diff。

        返回 True 表示已接管（发起查询；结果失败时本方法自行兜底文本
        diff）；False 表示条件不满足，调用方走文本 diff。_pdf_diff_running
        只在主线程读写（发起/回调都经 GLib.idle_add），无需加锁。'''
        if self._pdf_diff_running:
            # 已有在途的 PDF diff 查询：JOB-diff session 不能并发，不重复
            # 发起；记下这次点击为最后选择，_on_pdf_diff_done 结束时放弃
            # 旧结果改开它，点击不会被静默丢弃。
            self._pdf_diff_pending = entry
            return True
        document = self._preview_target_document()
        if document is None:
            return False
        session = self._pdf_diff_backend(document)
        if session is None:
            return False
        # 未保存的缓冲区不在磁盘态里，diff 会漏；保存失败时退回只读的
        # 文本 diff（它读当前磁盘版本），不假装 PDF 已包含最新编辑。
        if self._save_open_documents() is None:
            self._discard_unused_pdf_backend(session)
            return False
        diff_review = getattr(document.build_system, 'diff_review', None)
        begin = getattr(diff_review, 'begin_external_compare', None) if diff_review else None
        if callable(begin) and not begin():
            # 占位失败说明已有在途 compare：JOB-diff session 不能并发，
            # 走文本 diff 兜底。此时还没 disarm，Diff 视图保持原状。
            self._discard_unused_pdf_backend(session, diff_review)
            return False
        # 解除 Diff 武装：防止后续自动构建触发的 compare 覆盖本次 git diff
        # 结果（两者共用 preview 的 diff 槽位）。disarm 不打断 JOB-diff——
        # 紧接着的 git compare 正要用它。占位（begin_external_compare）则
        # 保证在途的 git compare 不会被关视图 / 关文档的 stop_compare 掐掉。
        self._pdf_diff_previous_state = None
        if diff_review is not None:
            capture = getattr(diff_review, 'capture_external_state', None)
            if callable(capture):
                try:
                    self._pdf_diff_previous_state = capture()
                except Exception:
                    self._pdf_diff_previous_state = None
            diff_review.disarm()
            adopt = getattr(diff_review, 'adopt_external_backend', None)
            if callable(adopt):
                adopt(session)
        self._pdf_diff_running = True
        token = self._pdf_diff_token
        try:
            threading.Thread(target=self._pdf_diff_query,
                             args=(session, document, entry, token, session),
                             daemon=True).start()
        except Exception:
            self._pdf_diff_running = False
            self._discard_unused_pdf_backend(session, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self._release_external_compare(diff_review)
            return False
        return True

    def _pdf_diff_query(self, session, document, entry, token=None, backend=None):
        '''后台线程：`session compare HEAD --json`（子进程，秒级到分钟级）。'''
        payload = None
        try:
            from setzer.document.diff_view import compare_backend
            from setzer.helpers import phitex_compare
            if isinstance(session, compare_backend.PhiTexCompareBackend):
                _returncode, stdout = session.session.compare(
                    'HEAD', timeout=PDF_DIFF_TIMEOUT_S)
                payload = phitex_compare.parse_compare_json(stdout)
                if (payload is not None
                        and phitex_compare.compare_failed(payload)):
                    payload = None
            else:
                payload = session.compare('HEAD',
                                          timeout=PDF_DIFF_TIMEOUT_S)
        except Exception:
            payload = None
        GLib.idle_add(self._on_pdf_diff_done, document, entry, payload, token,
                      backend if backend is not None else session)
        return False

    def _restore_pdf_diff_baseline(self, diff_review):
        '''Git PDF diff 失败兜底后恢复发起前保存的基线状态（幂等）。'''
        state = getattr(self, '_pdf_diff_previous_state', None)
        self._pdf_diff_previous_state = None
        if diff_review is None or not isinstance(state, dict):
            return False
        restore = getattr(diff_review, 'restore_external_state', None)
        if not callable(restore):
            return False
        try:
            return bool(restore(state))
        except Exception:
            return False

    def _on_pdf_diff_done(self, document, entry, payload, token=None, backend=None):
        # 即使已切到别的仓库/文档，也要释放旧文档自己的 compare 占位。
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None) if build_system else None
        if diff_review is not None:
            end = getattr(diff_review, 'end_external_compare', None)
            if callable(end):
                end()
        current_target = self._preview_target_document()
        if ((token is not None and token != self._pdf_diff_token)
                or (current_target is not None and current_target is not document)
                or not self.settings.get_value('preferences', 'git_integration')):
            self._discard_unused_pdf_backend(backend, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self._pdf_diff_pending = None
            self._pdf_diff_running = False
            return False
        self._pdf_diff_running = False
        # 在途期间用户又选了别的文件：本次结果（成功或失败）都已过时，
        # 丢弃旧后端，按最后选择重走一遍 PDF→文本 的路由，不静默吞点击。
        pending = self._pdf_diff_pending
        self._pdf_diff_pending = None
        if pending is not None and pending['path'] != entry['path']:
            self._discard_unused_pdf_backend(backend, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self.on_file_row_activated(None, pending)
            return False
        failed = (payload is None or not isinstance(payload, dict)
                  or payload.get('pdf') is None)
        changes = (payload.get('changes') or []) if isinstance(payload, dict) else []
        # Git 条目是单个文件：只展示该文件自己的改动，别把整篇文档里
        # 其他文件的排版 diff 当成这个文件的。
        entry_relative = self._pdf_diff_entry_relative_path(document, entry)
        if entry_relative is not None:
            changes = [change for change in changes
                       if isinstance(change, dict)
                       and (change.get('file') or '') == entry_relative]
        preview = getattr(document, 'preview', None)
        if (failed
                or not changes
                or preview is None
                or getattr(document, 'build_system', None) is None):
            # PDF diff 没排出来 / 排出来无可见差异：报一条说明并兜底文本 diff
            # （文本 diff 一定能呈现该文件的改动，哪怕是纯注释级的）。
            self._discard_unused_pdf_backend(backend, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self.show_error(_('Could not render a PDF diff — showing the text diff instead'))
            self._show_text_diff(entry)
            return
        # 与 DiffReview 相同的后处理：移动段落配对 + 块指纹，使 Git 页的
        # PDF diff 也能标「已移动」、逐块接受/撤销。
        if changes:
            from setzer.document.diff_view import blocks
            phitex_compare.pair_moves(changes)
            blocks.fingerprint_changes(changes)
        rectangles = phitex_compare.changes_to_rectangles(changes)
        if not rectangles:
            # TeX 错误时 phitex 仍给非空 pdf 但定位全 null：没有可看的高亮
            # 就按失败处理，兜底文本 diff，绝不交付空矩形的"成功"结果。
            self._discard_unused_pdf_backend(backend, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self.show_error(_('Could not render a PDF diff — showing the text diff instead'))
            self._show_text_diff(entry)
            return
        pdf_path = self._copy_pdf_diff_result(payload.get('pdf'))
        if pdf_path is None:
            self._discard_unused_pdf_backend(backend, diff_review)
            self._restore_pdf_diff_baseline(diff_review)
            self.show_error(_('Could not render a PDF diff — showing the text diff instead'))
            self._show_text_diff(entry)
            return
        synctex = self._copy_pdf_diff_synctex(
            payload.get('synctex'), payload.get('pdf'), pdf_path)
        self._pdf_diff_previous_state = None
        result = {
            'rectangles': rectangles,
            'changes': changes,
            'pdf': pdf_path,
            'pages': payload.get('pages'),
            'change_count': len(changes),
            'errors': payload.get('errors') or [],
            'failed': False,
            'source': 'git',
            # 比的是哪个版本：弹窗的「Typeset」裁剪图要拿它重跑
            # `session png --compare`。这里**不能**省：发起前 disarm() 已经
            # 把 diff_review.baseline_ref 清空了，缺这个键 _make_crop_provider
            # 会取不到基线，弹窗里永远只有文本、没有排版图。
            'reference': 'HEAD',
            # 归属：Git 对比的是"工作区 vs HEAD"，变更来源是编辑器之外的
            # 历史——按账本判定会全落到 unknown，但至少要给出这个键，让
            # 下游不必分支（缺键时 UI 会显示"未标注"，与这里一致）。
            'owners': {},
            'backend': payload.get('backend') or 'phitex',
            'temporary_preview': False,
            'accepted_view': False,
            # latexdiff 的 SyncTeX 元数据：漏了就只能退化为文本匹配，
            # 正反向同步不精确。
            'synctex': synctex,
        }
        preview.set_diff_result(result)
        cleanup = getattr(diff_review, 'cleanup_replaced_backends', None)
        if callable(cleanup):
            cleanup()
        presenter = getattr(preview, 'presenter', None)
        if presenter is not None:
            presenter.show_diff_view(auto_baseline=False)

    def _copy_pdf_diff_result(self, source):
        '''把固定路径的 diff PDF 拷到独立临时文件，交给预览使用。

        PhiTeX 的 `.phitex/compare/main-diff.pdf` 是固定路径：后续 compare
        或裁剪图命令都会覆写它，展示期间必须持有一份独立副本。
        '''
        if not source:
            return None
        if not os.path.isfile(source):
            return source
        import shutil
        import tempfile
        destination = None
        try:
            handle, destination = tempfile.mkstemp(
                prefix='neosetzer-git-diff-', suffix='.pdf')
            os.close(handle)
            shutil.copyfile(source, destination)
        except OSError:
            if destination:
                try:
                    os.remove(destination)
                except OSError:
                    pass
            return None
        previous = getattr(self, '_pdf_diff_pdf_copy', None)
        self._pdf_diff_pdf_copy = destination
        if previous and previous != destination:
            self._remove_pdf_copy_files(previous)
        return destination

    @staticmethod
    def _remove_pdf_copy_files(path):
        for candidate in (path,
                          os.path.splitext(path)[0] + '.synctex.gz'):
            try:
                os.remove(candidate)
            except OSError:
                pass

    @staticmethod
    def _copy_pdf_diff_synctex(synctex, source_pdf, destination_pdf):
        '''PDF 已被复制到独立临时文件时，把 .synctex.gz 一起带上并改元数据。

        否则旧后端清理临时目录后，synctex 元数据仍指向已删除的原 PDF，
        正反向同步会退回文本匹配。
        '''
        if not isinstance(synctex, dict) or not destination_pdf:
            return synctex
        source_pdf = synctex.get('pdf') or source_pdf
        if not source_pdf:
            return synctex
        if os.path.abspath(source_pdf) == os.path.abspath(destination_pdf):
            return synctex
        source_dir = synctex.get('directory') or os.path.dirname(source_pdf)
        source_gz = os.path.join(
            source_dir,
            os.path.splitext(os.path.basename(source_pdf))[0] + '.synctex.gz')
        if not os.path.isfile(source_gz):
            return synctex
        destination_gz = (os.path.splitext(destination_pdf)[0]
                          + '.synctex.gz')
        import shutil
        try:
            shutil.copyfile(source_gz, destination_gz)
        except OSError:
            try:
                os.remove(destination_gz)
            except OSError:
                pass
            return synctex
        updated = dict(synctex)
        updated['pdf'] = destination_pdf
        updated['directory'] = os.path.dirname(destination_pdf)
        return updated

    def _pdf_diff_entry_relative_path(self, document, entry):
        '''点击的 Git 条目 → 相对预览主文件目录的路径（/ 分隔）。'''
        path = entry.get('path') if isinstance(entry, dict) else None
        if not path or not isinstance(path, str):
            return None
        repo = getattr(self, 'repo', None)
        root = getattr(repo, 'root', None)
        getter = getattr(document, 'get_filename', None)
        filename = None
        if callable(getter):
            try:
                filename = getter()
            except Exception:
                filename = None
        if (not isinstance(root, str) or not isinstance(filename, str)
                or not filename):
            return None
        project_dir = os.path.dirname(os.path.abspath(filename))
        clicked = os.path.normpath(os.path.join(root, path))
        relative = os.path.relpath(clicked, project_dir)
        return relative.replace(os.sep, '/')

    @staticmethod
    def _release_external_compare(diff_review):
        if diff_review is None:
            return
        end = getattr(diff_review, 'end_external_compare', None)
        if callable(end):
            end()

    def on_open_file_clicked(self, button, entry):
        '''行内「查看文件」：一律在 NeoSetzer 编辑器里打开（已打开则激活）。
        非 LaTeX/BibTeX 文件（.log 等）走 create_document_from_filename 的
        纯文本(other)兜底——基础文本编辑器已有，没必要跳去外部应用。'''
        if self.repo is None:
            return
        absolute = os.path.join(self.repo.root, entry['path'])
        if not os.path.exists(absolute):
            return
        document = self.workspace.get_document_by_filename(absolute)
        if document is not None:
            self.workspace.set_active_document(document)
            return
        document = self.workspace.create_document_from_filename(absolute)
        if document is not None:
            self.workspace.set_active_document(document)

    def on_discard_clicked(self, button, entry):
        '''行内 Discard：先确认（写操作 + 对 untracked 是直接删文件），
        再过信任门（hooks 风险），最后执行并同步打开中的文档缓冲区。'''
        if not self._panel_enabled() or self.repo is None or self.repo.state is None:
            return
        full_path = os.path.join(self.repo.root, entry['path'])
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Discard Changes in %s?') % entry['path'])
        if entry['untracked']:
            dialog.set_body(_('%s\n\nThis untracked file will be deleted permanently.')
                            % full_path)
        else:
            dialog.set_body(_('%s\n\nAll uncommitted changes in this file will be lost.')
                            % full_path)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('discard', _('Discard'))
        dialog.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
        # Enter/Esc 默认走 Cancel：丢弃不可撤销，默认响应须安全侧。
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self.on_discard_confirmed, entry,
                       self.repo, self._operation_token)
        dialog.present(ServiceLocator.get_main_window())

    def on_discard_confirmed(self, dialog, response, entry, repo=None, token=None):
        if response != 'discard':
            return
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        if not self._is_trusted():
            self._request_trust(
                self.do_discard, entry, repo=repo, token=token)
            return
        self.do_discard(entry, repo=repo, token=token)

    def do_discard(self, entry, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        path = entry['path'] if isinstance(entry, dict) else entry
        self.show_error(None)
        repo.discard(
            path,
            lambda error, exists: self.on_discard_done(
                error, path, exists, repo=repo, token=token,
                discard_entry=entry if isinstance(entry, dict) else None),
            entry=entry if isinstance(entry, dict) else None)

    def on_discard_done(self, error, path, exists_after=True, repo=None,
                        token=None, discard_entry=None):
        if repo is None:
            repo = self.repo
        if repo is None:
            return
        is_current = repo is self.repo and token == self._operation_token
        if error:
            if is_current:
                self.show_error(error)
            return
        # _stage_done 已触发 refresh；这里只同步已打开的编辑器。即使期间
        # 切到了别的仓库，旧仓库中被 discard 的已打开文档仍必须重载。
        entry = discard_entry
        if entry is None and repo.state is not None:
            for candidate in repo.state['changed_files']:
                if candidate['path'] == path:
                    entry = candidate
                    break
        paths = entry_index_paths(entry) if entry else [path]
        for candidate_path in paths:
            self._sync_document_after_discard(
                candidate_path, exists_after, repo)
        if is_current:
            self._toast(_('Changes discarded'))

    def _sync_document_after_discard(self, path, exists_after=True, repo=None):
        '''磁盘还原后同步编辑器；文件被删除时不能调用 reload_from_disk。

        exists_after 只对触发操作的新路径准确；旧路径可能是“重新出现”，
        因此这里以该候选路径当前是否存在为准，不能共用新路径的结果。'''
        if repo is None:
            repo = self.repo
        if repo is None:
            return
        root = os.path.realpath(repo.root)
        root_prefix = root + os.sep
        target = os.path.realpath(os.path.join(root, path))
        exists_after = os.path.isfile(os.path.join(root, path))
        for document in list(self.workspace.get_all_documents()):
            filename = document.get_filename()
            if filename is None:
                continue
            filename_real = os.path.realpath(filename)
            if not (filename_real == root or filename_real.startswith(root_prefix)):
                continue
            if filename_real != target:
                continue
            if exists_after and os.path.isfile(filename):
                try:
                    document.reload_from_disk()
                    controller = getattr(document, 'controller', None)
                    if controller is not None:
                        controller.deleted_on_disk_dialog_shown_after_last_save = False
                        controller.changed_on_disk_dialog_shown_after_last_change = False
                except (OSError, ValueError):
                    # 重载与外部删除竞争时交给磁盘监视器提示，不让回调崩溃。
                    pass
            else:
                # 用户已在 discard 确认框明确选择永久放弃内容。此时不能走
                # 普通“保存后关闭”：保存会把刚删除的文件重新写回。清除
                # modified 后仍走 workspace.actions.close_document，由现有
                # TabView 协议完成关闭；不直接 remove_document 绕过 UI。
                document.source_buffer.set_modified(False)
                # 文件已被 git 删除且用户确认永久放弃：磁盘上没有对照物，
                # 保存点作废，避免后续编辑 + 撤销被误判为"已保存"。
                document.invalidate_save_point()
                actions = getattr(self.workspace, 'actions', None)
                close_document = getattr(actions, 'close_document', None)
                if callable(close_document):
                    close_document(document)

    # —— 快捷初始化（文档所在目录还不是仓库）————————————————

    def on_init_clicked(self, button):
        if not self._panel_enabled() or self.repo is not None:
            return
        directory = self._init_directory()
        if directory is None:
            return
        # 首次写操作前的显式确认：git init 会在该目录写下 .git，选错目录
        # （比如家目录）代价很高，所以把完整路径摆出来让用户看一眼。
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Initialize Git Repository?'))
        dialog.set_body(_('A new repository will be created in:\n\n%s') % directory)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('init', _('Initialize'))
        dialog.set_response_appearance('init', Adw.ResponseAppearance.SUGGESTED)
        # Enter/Esc 默认走 Cancel：git init 是有后果的写操作，默认响应须安全侧。
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self.on_init_confirmed, directory)
        dialog.present(ServiceLocator.get_main_window())

    def on_init_confirmed(self, dialog, response, directory):
        if response != 'init':
            return
        self.view.button_init.set_sensitive(False)
        GitRepository.init_repository(directory, self.on_init_done)

    def on_init_done(self, error, repo):
        self.view.button_init.set_sensitive(True)
        if error:
            self._toast(error)
            return
        # 初始化成功不弹 toast：面板随即切到仓库视图，状态变化本身即确认。
        if repo is not None:
            # 刚建好的仓库由本应用创建，不可能有预置 hooks，直接记为已信任，
            # 免得紧接着的第一次提交又弹一次信任确认。
            self._trust_repository(repo.root)
            # 结构变化（从「无仓库」到「有仓库」）：重走 set_document 完成
            # 信号连接与视图刷新，避免在这里重复实现一遍绑定逻辑。
            self.repo = None
            self.set_document()

    def _toast(self, message):
        '''非模态结果反馈统一走主窗口 toast（ui-guidelines）。'''
        if not message:
            return
        try:
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'toast_overlay'):
                main_window.toast_overlay.add_toast(
                    Adw.Toast.new(escape_markup(message)))
        except Exception:
            pass  # toast 失败不影响主流程

    # —— 写操作（pull / push），按仓库显式信任 ———————————————

    def _is_trusted(self):
        if self.repo is None:
            return False
        trusted = self.settings.get_value('preferences', 'git_trusted_repos') or []
        return path_helpers.is_location_trusted(
            trusted, self.repo.root, self.repo.root)

    def _request_trust(self, callback, *args, repo=None, token=None,
                       on_cancel=None):
        '''首次写操作前的仓库信任确认。git hooks 可执行任意命令，
        打开外来项目时这是真实风险，必须显式确认一次。

        暂存/取消暂存同样要确认：`git add` 与 `git reset -- <paths>` 会改写
        index，从而触发仓库的 post-index-change hook；`git add` 还会执行仓库
        自己配置的 clean filter（core.hooksPath 压不住 filter）。

        repo/token 固定发起时的归属：对话框未决期间切换文档，确认后也不能
        把旧操作或旧路径带到新仓库。'''
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None:
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Trust This Repository?'))
        dialog.set_body(_('Stage, discard, commit, pull and push run git commands '
                          'in this repository, which may execute its hooks and '
                          'file filters:\n\n%s') % repo.root)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('trust', _('Trust and Continue'))
        dialog.set_response_appearance('trust', Adw.ResponseAppearance.SUGGESTED)
        # Enter/Esc 默认走 Cancel：信任仓库会放行 hooks 执行，默认须安全侧。
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self.on_trust_response, callback, args,
                       repo, token, on_cancel)
        dialog.present(ServiceLocator.get_main_window())

    def on_trust_response(self, dialog, response, callback, args, repo=None,
                          token=None, on_cancel=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if response != 'trust':
            if on_cancel is not None and repo is self.repo and token == self._operation_token:
                on_cancel()
            return
        # 只信任发起对话框时展示的仓库，不信任用户后来切到的仓库。
        self._trust_repository(repo.root)
        if repo is not self.repo or token != self._operation_token:
            return
        callback(*args, repo=repo, token=token)

    def _trust_repository(self, root):
        '''把仓库根路径写入信任列表（幂等，保留已有范围设置）。'''
        if root is None:
            return
        trusted = list(self.settings.get_value(
            'preferences', 'git_trusted_repos') or [])
        updated = path_helpers.add_trusted_location(trusted, root)
        if updated != trusted:
            self.settings.set_value('preferences', 'git_trusted_repos', updated)

    def on_pull_clicked(self, button):
        if (not self._panel_enabled() or self.repo is None
                or self.repo.state is None or self._remote_inflight is not None
                or self._index_write_busy()):
            return
        if not self._is_trusted():
            self._request_trust(self.do_pull, repo=self.repo)
            return
        self.do_pull()

    def do_pull(self, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        state = repo.state
        # 脏工作区保护：--ff-only 会失败，先给出明确提示，不留困惑状态。
        # 还要检查尚未保存的编辑器缓冲区：磁盘可能干净，但 pull 后一旦
        # 用户保存，就会用旧缓冲区覆盖刚拉下来的文件。
        if state['dirty'] or self._has_unsaved_open_documents(repo):
            self.show_error(_('Working tree has uncommitted changes. Commit them '
                              'first, or use a terminal to stash.'))
            return
        self.show_error(None)
        self._remote_inflight = 'pull'
        self.view.button_pull.set_sensitive(False)
        repo.pull(lambda error: self.on_pull_done(error, repo, token))

    def on_pull_done(self, error, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is not self.repo or token != self._operation_token:
            return
        self._remote_inflight = None
        if error:
            self.show_error(error)
        else:
            self.show_error(None)
            # pull 改变 HEAD/upstream，不能只用旧 state 重绘按钮和历史。
            repo.refresh()
        self.update_view()

    def on_push_clicked(self, button):
        if (not self._panel_enabled() or self.repo is None
                or self.repo.state is None or self._remote_inflight is not None
                or self._index_write_busy()):
            return
        if not self._is_trusted():
            self._request_trust(self.do_push, repo=self.repo)
            return
        self.do_push()

    def do_push(self, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is None or repo is not self.repo or token != self._operation_token:
            return
        state = repo.state
        if state['branch'] is None:
            self.show_error(_('Nothing to push: this branch has no commits yet'))
            return
        self.show_error(None)
        self._remote_inflight = 'push'
        self.view.button_push.set_sensitive(False)
        repo.push(lambda error: self.on_push_done(error, repo, token))

    def on_push_done(self, error, repo=None, token=None):
        if repo is None:
            repo = self.repo
        if token is None:
            token = self._operation_token
        if repo is not self.repo or token != self._operation_token:
            return
        self._remote_inflight = None
        if error:
            self.show_error(error)
        else:
            self.show_error(None)
            # push 后 ahead/upstream 可能变化；历史不变但分支状态需更新。
            repo.refresh()
        self.update_view()

    def show_error(self, text):
        self.view.show_error(display_git_text(text) if text else None)

    def on_error_copy_clicked(self, button):
        '''复制完整错误输出：面板里只显示前 4 行，粘到终端/issue 需要全文。'''
        text = self.view.get_error_text()
        if not text:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        display.get_clipboard().set(text)
        self._toast(_('Error message copied to clipboard'))
