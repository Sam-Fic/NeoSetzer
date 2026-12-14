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

"""Workspace 级 Agent 会话集合：一个会话对应一个标签页。

单个 AgentSession 仍然负责一个 VTE 终端 + 一个 Agent CLI 子进程；本类只
管理「有哪几个会话、哪个是当前会话」，不做任何 GTK 视图操作。视图层
（AgentTerminalTabs）订阅以下变更码维护 Adw.TabView：

  - session_added(session)：新增会话（追加标签页）
  - session_removed(session)：会话被关闭（移除标签页）
  - active_changed(session)：当前会话变化（选中对应标签页）

设计约束：
  - `ensure_default()` 保证至少有一个会话（首次发送/打开终端时的兜底）。
  - `session_for_cwd()` 是普通发送的路由：同目录接续、不同目录新开标签，
    避免把 B 项目的提示词注入 A 项目目录的活会话。
  - `session_for_commit()` 给 Git AI 提交用：同一仓库固定复用一个
    `purpose='commit'` 标签，避免每次提交堆叠标签和 Agent 进程。
  - `remove()` 先结束子进程再通知视图，避免移除标签后仍有后台进程。
  - 关闭标签页 = 结束该会话；不再提供单独的「结束会话」按钮。

会话在 spawn 时把工具名/可执行文件/argv 绑定到进程。用户之后切换工具，
`send_with_tool_confirmation` / `ensure_started_with_tool_confirmation`
会先弹窗让用户选择「新建会话 / 重启当前会话」，绝不把 prompt 静默注入
旧工具的 TUI。
"""

import builtins
import os

from setzer.helpers.observable import Observable


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入），测试环境回退原文。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


def _same_dir(a, b):
    '''目录等价判断（realpath 归一化符号链接/相对路径）。'''
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    return os.path.realpath(a) == os.path.realpath(b)


def _tool_switch_conflict(session):
    '''安全读取会话的工具切换冲突；测试替身/异常一律视为无冲突。'''
    checker = getattr(session, 'tool_switch_conflict', None)
    if not callable(checker):
        return None
    try:
        conflict = checker()
    except Exception:
        return None
    if isinstance(conflict, (tuple, list)) and len(conflict) == 2:
        return conflict
    return None


def _dialog_parent(session):
    '''确认弹窗的父窗口：优先终端所在窗口（可能在独立窗口里），否则主窗口。'''
    terminal = getattr(session, 'terminal', None)
    get_root = getattr(terminal, 'get_root', None)
    if callable(get_root):
        try:
            parent = get_root()
        except Exception:
            parent = None
        if parent is not None:
            return parent
    try:
        from setzer.app.service_locator import ServiceLocator
        return ServiceLocator.get_main_window()
    except Exception:
        return None


def _notify(on_done, success, message, session):
    if on_done is not None:
        on_done(success, message, session)


def _present_tool_switch_dialog(session, conflict, on_new, on_restart):
    '''工具切换确认弹窗。返回 (是否已弹窗, 失败提示)。

    没有可挂的父窗口时不弹窗、也不静默串用：返回 False + 提示，由调用方
    保留待发内容并告知用户。
    '''
    bound, active = conflict
    message = _('This session is running {bound}, but {active} is selected now. '
                'Restart this session or start a new one.').format(
                    bound=bound, active=active)
    parent = _dialog_parent(session)
    if parent is None:
        return (False, message)
    from gi.repository import Adw
    dialog = Adw.AlertDialog()
    dialog.set_heading(_('Agent Tool Changed'))
    dialog.set_body(message)
    dialog.add_response('cancel', _('Cancel'))
    dialog.add_response('new', _('New Session'))
    dialog.add_response('restart', _('Restart Current Session'))
    dialog.set_response_appearance('restart', Adw.ResponseAppearance.SUGGESTED)
    # 重启会丢弃当前对话：默认/关闭响应都走安全侧。
    dialog.set_default_response('cancel')
    dialog.set_close_response('cancel')

    def on_response(dialog, response):
        if response == 'new':
            on_new()
        elif response == 'restart':
            on_restart()

    dialog.connect('response', on_response)
    dialog.present(parent)
    return (True, None)


def _sessions_for(session):
    '''取会话所在 workspace 的会话集合；测试替身返回 None。'''
    workspace = getattr(session, 'workspace', None)
    getter = getattr(workspace, 'get_agent_sessions', None)
    if not callable(getter):
        return None
    try:
        return getter()
    except Exception:
        return None


def _new_session_for(session):
    sessions = _sessions_for(session)
    if sessions is None:
        return None
    return sessions.new_session(purpose=getattr(session, 'purpose', None))


def send_with_tool_confirmation(session, prompt, cwd, on_done=None):
    '''统一发送入口：工具切换时先请用户选择，再执行发送。

    工具名/可执行文件在 spawn 时绑定到会话；用户之后在偏好设置里换了
    工具，绝不能把 prompt 静默注入旧进程。这里给出「新建会话 / 重启当前
    会话」两种明确选择，避免串用。

    Args:
        on_done: 可选回调 (success, message, session_used)。无冲突时同步
                 调用；需要用户选择时在弹窗响应后调用。

    Returns:
        (success, message)。无冲突时为同步最终结果；已弹窗等待选择时
        返回 (True, None)。
    '''
    conflict = _tool_switch_conflict(session)
    if conflict is None:
        success, message = session.send(prompt, cwd)
        _notify(on_done, success, message, session)
        return (success, message)

    def restart():
        session.end_session()
        success, message = session.send(prompt, cwd)
        _notify(on_done, success, message, session)

    def new_session():
        new = _new_session_for(session)
        if new is None:
            restart()
            return
        success, message = new.send(prompt, cwd)
        _notify(on_done, success, message, new)

    presented, message = _present_tool_switch_dialog(
        session, conflict, new_session, restart)
    if not presented:
        _notify(on_done, False, message, session)
        return (False, message)
    return (True, None)


def ensure_started_with_tool_confirmation(session, cwd, on_done=None):
    '''统一「裸启动」入口：工具切换时先请用户选择，再启动终端。

    参数与语义同 send_with_tool_confirmation，只是把发送换成 ensure_started。
    '''
    conflict = _tool_switch_conflict(session)
    if conflict is None:
        success, message = session.ensure_started(cwd)
        _notify(on_done, success, message, session)
        return (success, message)

    def restart():
        session.end_session()
        success, message = session.ensure_started(cwd)
        _notify(on_done, success, message, session)

    def new_session():
        new = _new_session_for(session)
        if new is None:
            restart()
            return
        success, message = new.ensure_started(cwd)
        _notify(on_done, success, message, new)

    presented, message = _present_tool_switch_dialog(
        session, conflict, new_session, restart)
    if not presented:
        _notify(on_done, False, message, session)
        return (False, message)
    return (True, None)


class AgentSessions(Observable):
    '''单个 workspace 的全部 Agent 会话（标签页的事实之源）。'''

    def __init__(self, workspace):
        Observable.__init__(self)
        self.workspace = workspace
        self.sessions = []
        self.active = None

    # ---- 查询 ----

    def ensure_default(self):
        '''返回当前会话；一个都没有时创建一个（不主动 spawn 子进程）。'''
        if not self.sessions:
            return self.new_session()
        if self.active not in self.sessions:
            self.active = self.sessions[0]
        return self.active

    def is_empty(self):
        return not self.sessions

    # ---- 增删 / 激活 ----

    def new_session(self, purpose=None):
        '''创建一个新会话（空终端，首次 send/ensure_started 才 spawn）。'''
        from setzer.ai_fix.agent_session import AgentSession
        session = AgentSession(self.workspace, purpose=purpose)
        self.sessions.append(session)
        self.active = session
        self.add_change_code('session_added', session)
        self.add_change_code('active_changed', session)
        return session

    def session_for_cwd(self, cwd):
        '''返回接收 cwd 目录发送的会话（普通批注/选区/Build Log/顶栏入口）。

        路由顺序：
          1. 当前会话活着且就是该目录 → 接续；
          2. 其它标签里有同目录的活会话 → 切换过去接续（同项目不并行开两套）；
          3. 同目录的未运行会话（exited / idle）→ 复用该标签从头开；
          4. 当前会话未运行 → 复用（spawn 时写入新 cwd）；
          5. 都没有 → 新建标签。
        commit 专用标签不参与普通发送，避免把批注对话混进提交上下文。
        '''
        if not cwd:
            return self.ensure_default()
        candidates = [s for s in self.sessions if s.purpose != 'commit']
        active = self.active if self.active in candidates else None
        if active is not None and active.is_alive() and _same_dir(active.session_cwd, cwd):
            return active
        for session in candidates:
            if (session is not active and session.is_alive()
                    and _same_dir(session.session_cwd, cwd)):
                self.set_active(session)
                return session
        for session in candidates:
            if not session.is_alive() and _same_dir(session.session_cwd, cwd):
                if session is not active:
                    self.set_active(session)
                return session
        if active is not None and not active.is_alive():
            return active
        return self.new_session()

    def session_for_commit(self, cwd):
        '''Git AI 提交专用会话：同一仓库复用同一个标签。

        复用的标签可能处于 exited（上次提交流程已结束）：下次 send 会在同一
        标签里开新进程，提交 Agent 本来就会重新读仓库状态，上下文不续接是
        可接受的；这样反复提交不会无限增加标签和遗留进程。
        '''
        for session in self.sessions:
            if session.purpose == 'commit' and _same_dir(session.session_cwd, cwd):
                self.set_active(session)
                return session
        return self.new_session(purpose='commit')

    def set_active(self, session):
        '''由标签页选中事件驱动；重复/未知会话直接忽略。'''
        if session is self.active or session not in self.sessions:
            return
        self.active = session
        self.add_change_code('active_changed', session)

    def remove(self, session):
        '''结束会话（杀子进程）并从集合移除；激活相邻会话。'''
        if session not in self.sessions:
            return
        index = self.sessions.index(session)
        self.sessions.remove(session)
        session.end_session()
        if self.active is session:
            if self.sessions:
                self.active = self.sessions[min(index, len(self.sessions) - 1)]
            else:
                self.active = None
            self.add_change_code('active_changed', self.active)
        self.add_change_code('session_removed', session)

    def shutdown_all(self):
        '''应用退出：结束所有子进程（不通知视图）。'''
        for session in list(self.sessions):
            session.shutdown()
