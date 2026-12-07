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
from setzer.ai_fix.presets import build_git_commit_prompt
from setzer.document.build_system.phitex_session.phitex_session import PhitexSession
from setzer.helpers import path as path_helpers
from setzer.helpers import phitex_compare
from setzer.helpers import uri_launcher
from setzer.helpers.toast import show as show_toast
from setzer.vcs.git_repository import (
    GitRepository, git_available, is_staged_status)
from setzer.workspace.sidebar.git.git_section_viewgtk import GitSectionView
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
    （.git/index、.git/HEAD 的 Gio.FileMonitor 覆盖终端里的 commit/pull）。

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
        self.view.button_pull.connect('clicked', self.on_pull_clicked)
        self.view.button_push.connect('clicked', self.on_push_clicked)
        self.view.button_commit.connect('clicked', self.on_commit_clicked)
        self.view.button_ai_commit.connect('clicked', self.on_ai_commit_clicked)
        self.view.button_init.connect('clicked', self.on_init_clicked)
        self.view.message_text.get_buffer().connect('changed', self.on_message_changed)

        # Ctrl+Enter 在输入框内直接提交（VSCode 习惯键位）。
        key_controller = Gtk.EventControllerKey()
        self.view.message_text.add_controller(key_controller)
        key_controller.connect('key-pressed', self.on_message_key_pressed)

        self._messages = dict()   # repo root → 未提交的 commit message
        self._pdf_diff_running = False
        self._saved_document = None
        # 右键菜单当前作用的文件（菜单关闭后清空）。菜单项 action 不带参数，
        # 目标由它决定——与其它侧栏右键菜单同一套路。
        self._ctx_entry = None
        self._ctx_popover = None

        self._register_context_actions()
        # 视图只负责定位与弹出，菜单内容/状态由控制器给（它持有 repo 与信任流程）。
        self.view.file_row_context_menu_handler = self._show_file_row_menu

        workspace.connect('new_active_document', self.on_new_active_document)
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
        self.show_error(None)
        self.repo.stage_paths([entry['path']], wanted, self.on_stage_done)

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

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section == 'preferences' and item in ('git_integration', 'git_sidebar_panel'):
            self.set_document()
        elif section == 'preferences' and item == 'ai_fix_enabled':
            self.update_ai_availability()

    def set_document(self):
        document = self.workspace.get_active_document()

        # 'saved' 信号跟随活动文档：保存后刷新仓库状态
        if document is not self._saved_document:
            if self._saved_document is not None:
                try:
                    self._saved_document.disconnect('saved', self.on_document_saved)
                except KeyError:
                    pass
            self._saved_document = document
            if document is not None:
                document.connect('saved', self.on_document_saved)

        self.document = document

        repo = None
        if document is not None:
            repo = GitRepository.get_for_path(document.get_filename())
        if repo is not self.repo:
            if self.repo is not None:
                try:
                    self.repo.disconnect('state_changed', self.on_repo_state_changed)
                except KeyError:
                    pass
            self.repo = repo
            if self.repo is not None:
                self.repo.connect('state_changed', self.on_repo_state_changed)
                # 换仓库：恢复该仓库未提交的 message（会话内记忆）。
                self._load_message()

        self.update_view()

    def on_document_saved(self, document):
        if self.repo is not None:
            self.repo.refresh()

    def on_repo_state_changed(self, repo):
        if repo is self.repo:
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

    def update_view(self):
        '''按当前条件把页面切到对应状态。

        判据顺序即状态优先级：git 可执行 → 集成偏好开 → 有已保存文档 →
        有仓库；前三层不满足时分别给 Unavailable / No Document / Init
        空状态，而不是留白。'''
        if not git_available():
            self.view.show_unavailable(_('The git executable was not found in PATH.'))
            return
        if not self.settings.get_value('preferences', 'git_integration'):
            self.view.show_unavailable(_('Git integration is disabled in Preferences.'))
            return
        if self.document is None or self.document.get_filename() is None:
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
        self.view.label_branch.set_text(state['branch'] or _('(no commits yet)'))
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
        self.view.button_push.set_sensitive(
            has_remote and bool(state['branch'])
            and (bool(state['ahead']) or not has_upstream))
        self.view.button_push.set_tooltip_text(
            _('Push commits to the remote') if has_remote
            else _('No remote repository is set up for this project.'))

        # 拉取需要 upstream：没有它 git pull 只会吐 "no tracking information"。
        # 先把按钮灰掉，并指向「先推送一次」这条唯一出路。
        self.view.button_pull.set_sensitive(has_upstream)
        self.view.button_pull.set_tooltip_text(
            _('Update this branch from the remote (fast-forward only)')
            if has_upstream
            else _('Push this branch once to set its upstream, then you can pull.'))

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
        self.repo.stage_paths(
            [entry['path']], check.get_active(), self.on_stage_done)

    def on_stage_done(self, error):
        if error:
            self.show_error(error)

    def _staged_paths(self):
        '''当前已暂存的文件（porcelain index 位）。'''
        if self.repo is None or self.repo.state is None:
            return []
        return [entry['path'] for entry in self.repo.state['changed_files']
                if is_staged_status(entry['status'])]

    def _all_changed_paths(self):
        '''全部改动文件：无勾选时默认全部进入暂存（VSCode smart commit）。'''
        if self.repo is None or self.repo.state is None:
            return []
        return [entry['path'] for entry in self.repo.state['changed_files']]

    def _current_message(self):
        start = self.view.message_text.get_buffer().get_start_iter()
        end = self.view.message_text.get_buffer().get_end_iter()
        return self.view.message_text.get_buffer().get_text(start, end, False).strip()

    def _update_commit_sensitivity(self):
        has_files = bool(self._all_changed_paths())
        self.view.button_commit.set_sensitive(
            bool(self._current_message()) and has_files)
        self.view.button_ai_commit.set_sensitive(has_files)

    def update_ai_availability(self):
        '''AI 总开关关闭时入口消失（不是置灰），开启时重算可用性。'''
        enabled = is_ai_agent_enabled(self.settings)
        self.view.button_ai_commit.set_visible(enabled)
        if enabled:
            self._update_commit_sensitivity()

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
        # 与 VSCode 的多行 message 输入一致）。
        if (keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                and state & Gdk.ModifierType.CONTROL_MASK):
            self.on_commit_clicked(None)
            return True
        return False

    def on_commit_clicked(self, button):
        if not self._panel_enabled() or self.repo is None or self.repo.state is None:
            return
        message = self._current_message()
        # 无勾选（暂存区为空）→ 默认全部进入暂存（VSCode smart commit）。
        files = self._staged_paths() or self._all_changed_paths()
        if not message or not files:
            return
        if not self._is_trusted():
            self._request_trust(self.do_commit, files, message)
            return
        self.do_commit(files, message)

    def do_commit(self, files=None, message=None):
        if message is None:
            message = self._current_message()
        if files is None:
            files = self._staged_paths() or self._all_changed_paths()
        if not message or not files:
            return
        self.show_error(None)
        # 先保存仓库内所有有未保存修改的文档，保证提交内容与编辑器一致。
        self._save_open_documents()
        self.view.button_commit.set_sensitive(False)
        self.repo.commit(files, message, self.on_commit_done)

    def on_commit_done(self, error):
        if error:
            self.show_error(error)
            self._update_commit_sensitivity()
            return
        # 成功：清空 message（含记忆）并刷新；Changes 清空、历史更新即确认。
        self._messages[self.repo.root] = ''
        self.view.message_text.get_buffer().set_text('')
        self.repo.refresh()

    # —— AI 提交 ————————————————————————————————————————

    def on_ai_commit_clicked(self, button):
        '''用 AI 提交勾选文件；无勾选时先把全部改动加入暂存。'''
        if not self._panel_enabled() or self.repo is None or self.repo.state is None:
            return
        if not is_ai_agent_enabled(self.settings):
            return
        files = self._staged_paths()
        if files:
            self._start_ai_commit(files)
            return
        # 没有任何勾选/暂存 → 视为用户希望提交全部改动（与手动 Commit
        # 的 smart commit 语义一致），交给 AI 决定如何合理拆分提交。
        files = self._all_changed_paths()
        if not files:
            return
        self.show_error(None)
        # 先落盘再暂存：否则暂存的是磁盘旧内容，AI 会提交与编辑器不一致的版本。
        self._save_open_documents()
        self.repo.stage_paths(
            files, True,
            lambda error: self.on_stage_all_for_ai_done(error, files))

    def on_stage_all_for_ai_done(self, error, files):
        if error:
            self.show_error(error)
            return
        self._start_ai_commit(files)

    def _start_ai_commit(self, files):
        '''组装提示词：未信任目录先走 Send to Agent 预览确认。'''
        agent_runner._ = _
        tool_config = agent_runner.resolve_tool_config(
            self.settings.get_value('preferences', 'ai_fix_tools'),
            self.settings.get_value('preferences', 'ai_fix_active_tool'))
        if tool_config is None:
            self._toast(_('No agent tool configured. '
                          'Add one in Preferences → General → AI Settings.'))
            return
        self._save_open_documents()
        cwd = self.repo.root
        prompt = build_git_commit_prompt(files, self._current_message(), cwd)
        if self._ai_dir_trusted(cwd):
            self._execute_ai_commit(prompt, tool_config, cwd)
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
                edited_prompt, dont_ask, tool_config, cwd))

    def _ai_dir_trusted(self, cwd):
        trusted = self.settings.get_value(
            'preferences', 'ai_fix_trusted_dirs') or []
        cwd_real = os.path.realpath(cwd)
        return any(os.path.realpath(d) == cwd_real for d in trusted)

    def on_ai_commit_confirmed(self, prompt, dont_ask, tool_config, cwd):
        if dont_ask:
            trusted = list(self.settings.get_value(
                'preferences', 'ai_fix_trusted_dirs') or [])
            cwd_real = os.path.realpath(cwd)
            if not any(os.path.realpath(d) == cwd_real for d in trusted):
                trusted.append(cwd_real)
                self.settings.set_value(
                    'preferences', 'ai_fix_trusted_dirs', trusted)
                self.settings.pickle()
                self._toast(_('Added to trusted directories'))
        self._execute_ai_commit(prompt, tool_config, cwd)

    def _execute_ai_commit(self, prompt, tool_config, cwd):
        '''内嵌终端：按仓库复用「提交专用」会话标签；否则回退外部终端。

        同一仓库反复提交不新开标签（session_for_commit 复用 purpose=commit
        的标签），避免标签与 Agent 进程无限堆积；提交标签也不参与批注等
        普通发送的路由。确认后不弹窗、不跳转：只发一条带「Show」按钮的
        toast，点击时把会话标签区弹出为独立窗口。
        '''
        from setzer.ai_fix import agent_session as agent_session_module
        embedded = (agent_session_module.VTE_AVAILABLE
                    and self.settings.get_value(
                        'preferences', 'ai_fix_embedded_terminal'))
        if embedded:
            agent_session_module._ = _
            sessions = self.workspace.get_agent_sessions()
            session = sessions.session_for_commit(cwd)
            success, msg = session.send(prompt, cwd)
            if not success:
                sessions.remove(session)
                self._toast(msg)
                return
            show_toast(
                _('AI is committing in the background…'),
                button_label=_('Show'),
                on_button_clicked=self.workspace.pop_out_agent_terminal)
            return

        terminal_cmd = self.settings.get_value(
            'preferences', 'ai_fix_terminal_cmd') or None
        success, msg = agent_runner.run_headed(
            tool_config, prompt, cwd, None, terminal_cmd=terminal_cmd)
        if success:
            show_toast(_('AI is committing in the background…'))
        else:
            self._toast(msg)

    def _save_open_documents(self):
        root_prefix = self.repo.root + os.sep
        for document in self.workspace.get_all_documents():
            filename = document.get_filename()
            if filename is None:
                continue
            if not filename.startswith(root_prefix):
                continue
            if document.source_buffer.get_modified():
                document.save_to_disk(show_toast=False)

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
        self.repo.file_versions(entry['path'],
                                lambda error, old_text, new_text, path=entry['path']:
                                self.on_diff_done(error, old_text, new_text, path))

    def on_diff_done(self, error, old_text, new_text, path):
        if error:
            self.show_error(error)
            return
        window = DiffWindow(path, old_text, new_text,
                            ServiceLocator.get_main_window())
        window.present()

    def _pdf_diff_session(self, document):
        '''PDF diff 的前置条件检查，通过返回 PhitexSession，否则 None。

        条件：Diff 总开关开启、活动文档有 build_system + preview（可编译
        可交付）、PhiTeX ≥1.0.3（supports_compare）、watch session 存活、
        Diff 无在途 compare（JOB-diff session 并发会互相污染）。'''
        if not self.settings.get_value('preferences', 'diff_view_enabled'):
            return None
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

    def _open_pdf_diff(self, entry):
        '''尝试展示「工作区 vs HEAD」的编译级 PDF diff。

        返回 True 表示已接管（发起查询；结果失败时本方法自行兜底文本
        diff）；False 表示条件不满足，调用方走文本 diff。_pdf_diff_running
        只在主线程读写（发起/回调都经 GLib.idle_add），无需加锁。'''
        document = self.document
        if document is None:
            return False
        session = self._pdf_diff_session(document)
        if session is None:
            return False
        if self._pdf_diff_running:
            # 已有在途的 PDF diff 查询：不重复发起，也不兜底（等结果）。
            return True
        # 未保存的缓冲区不在磁盘态里，diff 会漏；先落盘（与提交同一纪律）。
        self._save_open_documents()
        diff_review = getattr(document.build_system, 'diff_review', None)
        begin = getattr(diff_review, 'begin_external_compare', None) if diff_review else None
        if callable(begin) and not begin():
            # 占位失败说明已有在途 compare：JOB-diff session 不能并发，
            # 走文本 diff 兜底。此时还没 disarm，Diff 视图保持原状。
            return False
        # 解除 Diff 武装：防止后续自动构建触发的 compare 覆盖本次 git diff
        # 结果（两者共用 preview 的 diff 槽位）。disarm 不打断 JOB-diff——
        # 紧接着的 git compare 正要用它。占位（begin_external_compare）则
        # 保证在途的 git compare 不会被关视图 / 关文档的 stop_compare 掐掉。
        if diff_review is not None:
            diff_review.disarm()
        self._pdf_diff_running = True
        threading.Thread(target=self._pdf_diff_query,
                         args=(session, document, entry),
                         daemon=True).start()
        return True

    def _pdf_diff_query(self, session, document, entry):
        '''后台线程：`session compare HEAD --json`（子进程，秒级到分钟级）。'''
        try:
            returncode, stdout = session.compare('HEAD', timeout=PDF_DIFF_TIMEOUT_S)
        except Exception:
            returncode, stdout = 1, ''
        GLib.idle_add(self._on_pdf_diff_done, document, entry, returncode, stdout)
        return False

    def _on_pdf_diff_done(self, document, entry, returncode, stdout):
        self._pdf_diff_running = False
        # 查询期间总开关被关掉：不再把结果送进 Diff 档，回到文本 diff。
        if not self.settings.get_value('preferences', 'diff_view_enabled'):
            self._show_text_diff(entry)
            return
        # 先释放 JOB-diff 占位：之后 stop_compare / 新 compare 才能正常工作。
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None) if build_system else None
        if diff_review is not None:
            end = getattr(diff_review, 'end_external_compare', None)
            if callable(end):
                end()
        payload = phitex_compare.parse_compare_json(stdout)
        failed = (payload is None
                  or phitex_compare.compare_failed(payload)
                  or payload.get('pdf') is None)
        changes = (payload.get('changes') or []) if payload is not None else []
        preview = getattr(document, 'preview', None)
        if (failed
                or not changes
                or preview is None
                or getattr(document, 'build_system', None) is None):
            # PDF diff 没排出来 / 排出来无可见差异：报一条说明并兜底文本 diff
            # （文本 diff 一定能呈现该文件的改动，哪怕是纯注释级的）。
            self.show_error(_('Could not render a PDF diff — showing the text diff '
                              'instead.'))
            self._show_text_diff(entry)
            return
        # 与 DiffReview 相同的后处理：移动段落配对 + 块指纹，使 Git 页的
        # PDF diff 也能标「已移动」、逐块接受/撤销。
        if changes:
            from setzer.document.diff_view import blocks
            phitex_compare.pair_moves(changes)
            blocks.fingerprint_changes(changes)
        result = {
            'rectangles': phitex_compare.changes_to_rectangles(changes),
            'changes': changes,
            'pdf': payload.get('pdf'),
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
        }
        preview.set_diff_result(result)
        presenter = getattr(preview, 'presenter', None)
        if presenter is not None:
            presenter.show_diff_view()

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
        dialog.set_heading(_('Discard changes in %s?') % entry['path'])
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
        dialog.connect('response', self.on_discard_confirmed, entry['path'])
        dialog.present(ServiceLocator.get_main_window())

    def on_discard_confirmed(self, dialog, response, path):
        if response != 'discard':
            return
        if not self._is_trusted():
            self._request_trust(self.do_discard, path)
            return
        self.do_discard(path)

    def do_discard(self, path):
        self.show_error(None)
        self.repo.discard(path,
                          lambda error, p=path: self.on_discard_done(error, p))

    def on_discard_done(self, error, path):
        if error:
            self.show_error(error)
            return
        self.repo.refresh()
        # 磁盘已被 git 还原：打开中的文档缓冲区同步重读。
        self._reload_document_for_path(path)
        self._toast(_('Changes discarded'))

    def _reload_document_for_path(self, path):
        '''discard 后同步打开中的文档：磁盘已被 git 还原，编辑器缓冲区必须
        跟着重读，否则显示的是已丢弃的内容且不标记修改，保存即复活。'''
        root_prefix = self.repo.root + os.sep
        target = os.path.realpath(os.path.join(self.repo.root, path))
        for document in self.workspace.get_all_documents():
            filename = document.get_filename()
            if filename is None:
                continue
            if not filename.startswith(root_prefix):
                continue
            if os.path.realpath(filename) == target:
                document.reload_from_disk()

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
                main_window.toast_overlay.add_toast(Adw.Toast.new(message))
        except Exception:
            pass  # toast 失败不影响主流程

    # —— 写操作（pull / push），按仓库显式信任 ———————————————

    def _is_trusted(self):
        return self.repo.root in self.settings.get_value('preferences', 'git_trusted_repos')

    def _request_trust(self, callback, *args):
        '''首次写操作前的仓库信任确认。git hooks 可执行任意命令，
        打开外来项目时这是真实风险，必须显式确认一次。'''
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Trust This Repository?'))
        dialog.set_body(_('Pull, commit and push run git commands in this repository, '
                          'which may execute its hooks:\n\n%s') % self.repo.root)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('trust', _('Trust and Continue'))
        dialog.set_response_appearance('trust', Adw.ResponseAppearance.SUGGESTED)
        # Enter/Esc 默认走 Cancel：信任仓库会放行 hooks 执行，默认须安全侧。
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self.on_trust_response, callback, args)
        dialog.present(ServiceLocator.get_main_window())

    def on_trust_response(self, dialog, response, callback, args):
        if response != 'trust':
            return
        self._trust_repository(self.repo.root)
        callback(*args)

    def _trust_repository(self, root):
        '''把仓库根路径写入信任列表（幂等）。'''
        if root is None:
            return
        trusted = list(self.settings.get_value('preferences', 'git_trusted_repos'))
        if root not in trusted:
            trusted.append(root)
            self.settings.set_value('preferences', 'git_trusted_repos', trusted)

    def on_pull_clicked(self, button):
        if not self._panel_enabled() or self.repo is None or self.repo.state is None:
            return
        if not self._is_trusted():
            self._request_trust(self.do_pull)
            return
        self.do_pull()

    def do_pull(self):
        state = self.repo.state
        # 脏工作区保护：--ff-only 会失败，先给出明确提示，不留困惑状态。
        if state['dirty']:
            self.show_error(_('Working tree has uncommitted changes. Commit them '
                              'first, or use a terminal to stash.'))
            return
        self.show_error(None)
        self.view.button_pull.set_sensitive(False)
        self.repo.pull(self.on_pull_done)

    def on_pull_done(self, error):
        self.view.button_pull.set_sensitive(True)
        if error:
            self.show_error(error)
        else:
            self.show_error(None)
            self.repo.refresh()

    def on_push_clicked(self, button):
        if not self._panel_enabled() or self.repo is None or self.repo.state is None:
            return
        if not self._is_trusted():
            self._request_trust(self.do_push)
            return
        self.do_push()

    def do_push(self):
        state = self.repo.state
        if state['branch'] is None:
            self.show_error(_('Nothing to push: this branch has no commits yet.'))
            return
        self.show_error(None)
        self.view.button_push.set_sensitive(False)
        self.repo.push(self.on_push_done)

    def on_push_done(self, error):
        if error:
            # 失败时 update_view 里重算的敏感度可能仍为 True，这里只需先恢复。
            self.show_error(error)
            self.view.button_push.set_sensitive(True)
        else:
            self.show_error(None)
            self.repo.refresh()

    def show_error(self, text):
        self.view.show_error(text)
