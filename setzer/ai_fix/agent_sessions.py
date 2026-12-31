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
  - `session_for_cwd()` 是全局统一复用路由（批注 / Build Log AI Fix / 顶栏 /
    Git AI 提交共用）：只要还有兼容的 Agent CLI 活会话（工具未切换），就尽可能
    继续同一个会话，跨目录任务通过提示词里的目标目录说明交接，而不是另开进程；
    没有可复用的活会话时才接续同目录未运行会话或当前空标签。
  - `session_for_commit()` 保留为 Git AI 提交的入口别名，同样走统一复用。
  - `ExternalAgentSessions` 为外部终端提供同策略的 PTY 会话池：跨功能复用
    同一个外部 Agent CLI 进程，终端窗口关掉后仍可重新 attach 而无需重启 CLI。
  - `remove()` 先结束子进程再通知视图，避免移除标签后仍有后台进程。
  - 关闭标签页 = 结束该会话；不再提供单独的「结束会话」按钮。

会话在 spawn 时把工具名/可执行文件/argv 绑定到进程。用户之后切换工具，
`send_with_tool_confirmation` / `ensure_started_with_tool_confirmation`
会先弹窗让用户选择「新建会话 / 重启当前会话」，绝不把 prompt 静默注入
旧工具的 TUI。
"""

import builtins
import os
import threading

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


def _related_dir(a, b):
    '''两个目录是否相同或互为祖先/后代（同一项目树）。'''
    if not _same_dir(a, b) and (not isinstance(a, str) or not isinstance(b, str)
                                or not a or not b):
        return False
    ra = os.path.realpath(a)
    rb = os.path.realpath(b)
    if ra == rb:
        return True
    try:
        return os.path.commonpath([ra, rb]) in (ra, rb)
    except ValueError:
        return False


def format_prompt_for_cwd(prompt, cwd, session_cwd):
    '''会话 shell 工作目录与本次任务目录不同时，在提示词前附目录说明。

    复用同一 Agent 会话处理另一个项目的任务时，TUI 的进程 cwd 不会变；
    明确写出本次任务的目录与当前会话 cwd，避免 Agent 在旧目录里改文件。
    '''
    prompt = str(prompt or '')
    if not cwd or not session_cwd or _same_dir(cwd, session_cwd):
        return prompt
    return (
        '[Working directory for this task: {cwd} — this shared session was started in '
        '{session_cwd}. Run shell commands for this task inside {cwd} (for example '
        '`cd {cwd} && …`) and use paths under {cwd} for file edits.]\n\n'
    ).format(cwd=cwd, session_cwd=session_cwd) + prompt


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
    # 外部 PTY 会话的「New Session」必须新建另一个外部 PTY 会话，而不是内嵌标签。
    manager = getattr(session, 'manager', None)
    if (getattr(session, 'is_external_pty', False) is True and manager is not None
            and callable(getattr(manager, 'create_fresh_for_session', None))):
        try:
            return manager.create_fresh_for_session(session)
        except Exception:
            return None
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
        '''统一会话路由：只要还有工具匹配的活会话，就尽可能继续同一个会话。

        路由顺序：
          1. 活会话（工具未切换）且 cwd 相同（优先非 commit 专用标签）；
          2. 活会话（工具未切换）且与 cwd 在同一目录树（互为父子目录）；
          3. 其余工具未切换的活会话（优先当前 active，再优先非 commit 标签）；
          4. 同 cwd 的未运行会话（复用该标签重新启动）；
          5. 当前未运行的 active 会话，或任一未运行的非 commit 会话（原地重启）；
          6. 仅剩工具已切换的活会话 → 返回同 cwd / active 的冲突会话，交给
             send_with_tool_confirmation 让用户选择「重启当前会话 / 新建会话」；
          7. 一个会话都没有时才新建。
        不同 cwd 的任务接续到活会话时，AgentSession.send 会在提示词里写明
        目标工作目录，避免改错目录。
        '''
        if not cwd:
            return self.ensure_default()
        alive_clean = [
            s for s in self.sessions
            if s.is_alive() and _tool_switch_conflict(s) is None
        ]

        def pick(candidates):
            non_commit = [s for s in candidates if getattr(s, 'purpose', None) != 'commit']
            pool = non_commit or list(candidates)
            if self.active in pool:
                return self.active
            return pool[0]

        chosen = None
        if alive_clean:
            same = [s for s in alive_clean if _same_dir(s.session_cwd, cwd)]
            related = [s for s in alive_clean if _related_dir(s.session_cwd, cwd)]
            if same:
                chosen = pick(same)
            elif related:
                chosen = pick(related)
            else:
                chosen = pick(alive_clean)
        else:
            inactive = [s for s in self.sessions if not s.is_alive()]
            same_inactive = [s for s in inactive if _same_dir(s.session_cwd, cwd)]
            if same_inactive:
                chosen = pick(same_inactive)
            elif self.active in inactive:
                chosen = self.active
            elif inactive:
                chosen = pick(inactive)
            else:
                # 所有活会话都有工具切换冲突：交给上层弹「重启 / 新建」选择。
                alive_conflicting = [s for s in self.sessions if s.is_alive()]
                if alive_conflicting:
                    conflicting_same = [
                        s for s in alive_conflicting if _same_dir(s.session_cwd, cwd)]
                    chosen = (conflicting_same or alive_conflicting)[0]
                    if self.active in alive_conflicting and not conflicting_same:
                        chosen = self.active
        if chosen is not None:
            self.set_active(chosen)
            return chosen
        return self.new_session()

    def session_for_commit(self, cwd):
        '''Git AI 提交会话入口：与普通 Agent 功能共用同一套会话复用策略。'''
        return self.session_for_cwd(cwd)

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


def _supports_pty_reuse(tool_config):
    '''内置工具（或有裸启动模板的自定义工具）可由持久 PTY TUI 会话承载。'''
    if not isinstance(tool_config, dict):
        return False
    exe = tool_config.get('executable')
    if not exe or not isinstance(exe, str):
        return False
    from setzer.ai_fix.presets import builtin_names
    if tool_config.get('builtin') or tool_config.get('name') in builtin_names():
        return True
    template = tool_config.get('headed_template') or []
    return list(template) in ([], [exe])


def _session_signature(session):
    binding = getattr(session, 'tool_binding', None) or {}
    exe = binding.get('executable') or getattr(session, 'executable_name', None)
    name = binding.get('name') or getattr(session, 'tool_name', None) or 'agent'
    return (name, exe)


def _copy_prompt_to_clipboard(prompt):
    try:
        from gi.repository import Gdk
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(prompt or '')
    except Exception:
        pass


def get_workspace_external_sessions(workspace):
    '''取 workspace 的外部 PTY 会话池；测试替身 / 不支持平台返回 None。'''
    if workspace is None:
        return None
    getter = getattr(workspace, 'get_external_agent_sessions', None)
    if not callable(getter):
        return None
    try:
        manager = getter()
    except Exception:
        return None
    return manager if isinstance(manager, ExternalAgentSessions) else None


class ExternalAgentSessions(object):
    '''Workspace 级外部终端 PTY 会话池（与内嵌 AgentSessions 平行）。

    AI 批注、Build Log AI Fix、顶栏 Agent 按钮、Git AI 提交、协作 Chat @agent
    共用同一个池：只要 CLI 进程未退出且工具未切换，就跨功能、跨项目目录复用
    同一个交互会话；外部终端窗口关闭后 PTY 仍在，下次发送会重新 attach 窗口
    或直接投递到已有窗口，不重启 CLI。
    '''

    def __init__(self, workspace=None):
        self.workspace = workspace
        self.sessions = []  # MRU 在前
        self._lock = threading.RLock()

    def available(self):
        if os.name != 'posix':
            return False
        try:
            from setzer.collab import agent_pty  # noqa: F401
        except Exception:
            return False
        return True

    def _settings(self, settings=None):
        if settings is not None:
            return settings
        return getattr(self.workspace, 'settings', None)

    def _tool_provider(self, settings=None):
        settings = self._settings(settings)

        def provider():
            getter = getattr(settings, 'get_value', None)
            if not callable(getter):
                return None
            try:
                tools = getter('preferences', 'ai_fix_tools')
                active = getter('preferences', 'ai_fix_active_tool')
            except Exception:
                return None
            from setzer.ai_fix import agent_runner
            return agent_runner.resolve_tool_config(tools, active)
        return provider

    def _create(self, tool_config, cwd, settings=None, terminal_cmd=None, on_error=None):
        from setzer.ai_fix import agent_runner
        from setzer.collab.agent_pty import PtyAgentSession
        exe = tool_config.get('executable')
        resolved_exe = agent_runner._which_on_host(exe)
        if not resolved_exe:
            raise RuntimeError('Agent executable is not available: {}'.format(exe))
        label = tool_config.get('name') or 'agent'
        real_cwd = os.path.realpath(cwd)

        def _err(err_text):
            if callable(on_error):
                try:
                    on_error(err_text)
                except Exception:
                    pass

        session = PtyAgentSession(
            real_cwd, label, resolved_exe, terminal_cmd=terminal_cmd,
            on_error=_err if on_error else None,
            executable_name=exe, settings=self._settings(settings),
            workspace=self.workspace,
            tool_config_provider=self._tool_provider(settings))
        session.manager = self
        return session

    def session_for(self, tool_config, cwd, settings=None, terminal_cmd=None,
                    on_error=None, create=True):
        '''为任务选取可复用的外部 PTY 会话，返回 ``(session, created_new)``。

        选取顺序（列表按 MRU 排列）：
          1. 活会话、工具一致、同 cwd；
          2. 活会话、工具一致、同项目目录树（父子目录）；
          3. 其余工具一致的活会话（跨目录继续同一对话）；
          4. 活会话但工具已切换（同 cwd 优先）——交给上层弹「重启 / 新建」确认；
          5. 无活会话且 create=True 时新建持久 PTY 会话。
        外部 PTY 不可用、自定义模板不适合 TUI 注入或新建失败时返回 ``(None, False)``。
        '''
        if not cwd or not self.available() or not _supports_pty_reuse(tool_config):
            return (None, False)
        from setzer.ai_fix import agent_runner
        exe = tool_config.get('executable')
        if not exe or not agent_runner._which_on_host(exe):
            return (None, False)
        sig = (tool_config.get('name') or 'agent', exe)
        real_cwd = os.path.realpath(cwd)

        with self._lock:
            alive = []
            for s in list(self.sessions):
                try:
                    ok = bool(s.is_alive())
                except Exception:
                    ok = False
                if ok:
                    alive.append(s)
                else:
                    self.sessions.remove(s)
                    try:
                        s.stop()
                    except Exception:
                        pass

            matching = [
                s for s in alive
                if _session_signature(s) == sig and _tool_switch_conflict(s) is None
            ]
            chosen = None
            for candidates in (
                [s for s in matching if _same_dir(s.root_dir, real_cwd)],
                [s for s in matching if _related_dir(s.root_dir, real_cwd)],
                matching,
            ):
                if candidates:
                    chosen = candidates[0]
                    break
            if chosen is None and alive:
                for s in alive:
                    if _same_dir(s.root_dir, real_cwd):
                        chosen = s
                        break
                if chosen is None:
                    chosen = alive[0]
            if chosen is not None:
                self.sessions.remove(chosen)
                self.sessions.insert(0, chosen)
                return (chosen, False)

            if not create:
                return (None, False)
            try:
                session = self._create(
                    tool_config, real_cwd, settings=settings,
                    terminal_cmd=terminal_cmd, on_error=on_error)
            except Exception:
                return (None, False)
            self.sessions.insert(0, session)
            return (session, True)

    def create_fresh_for_session(self, session):
        '''工具冲突弹窗里用户显式选「New Session」：另开一个外部 PTY 会话。'''
        tool_config = None
        getter = getattr(session, '_current_tool_config', None)
        if callable(getter):
            try:
                tool_config = getter()
            except Exception:
                tool_config = None
        if not _supports_pty_reuse(tool_config):
            tool_config = {
                'name': getattr(session, 'tool_name', None) or 'agent',
                'executable': getattr(session, 'executable_name', None),
                'builtin': True,
            }
        cwd = getattr(session, 'session_cwd', None) or getattr(session, 'root_dir', None)
        settings = getattr(session, 'settings', None)
        terminal_cmd = getattr(session, 'terminal_cmd', None)
        created = self._create(
            tool_config, cwd, settings=settings, terminal_cmd=terminal_cmd,
            on_error=getattr(session, 'on_error', None))
        with self._lock:
            self.sessions.insert(0, created)
        # 新会话尚未打开窗口，确保立即可见。
        ok, msg = self.open_window(created, cwd)
        if not ok:
            try:
                created.stop()
            except Exception:
                pass
            with self._lock:
                if created in self.sessions:
                    self.sessions.remove(created)
            raise RuntimeError(msg or 'Failed to open terminal window')
        return created

    def remove(self, session):
        with self._lock:
            if session in self.sessions:
                self.sessions.remove(session)
        try:
            session.stop()
        except Exception:
            pass

    def open_window(self, session, cwd=None):
        '''为外部 PTY 会话打开一个 attach 终端窗口（显示同一个会话画面）。'''
        from setzer.ai_fix import agent_runner
        target_cwd = cwd or getattr(session, 'root_dir', '')
        if not target_cwd or not os.path.isdir(target_cwd):
            target_cwd = getattr(session, 'root_dir', '') or os.path.expanduser('~')
        ok, msg = agent_runner.launch_argv_in_terminal(
            session.attach_argv, target_cwd,
            terminal_cmd=getattr(session, 'terminal_cmd', None))
        if ok:
            import time
            session._last_window_open_ts = time.monotonic()
        return (ok, msg)

    def shutdown_all(self):
        with self._lock:
            items = list(self.sessions)
            self.sessions = []
        for session in items:
            try:
                session.stop()
            except Exception:
                pass


def ensure_external_window_open(pty_session, cwd=None, force=False):
    '''确保会话至少有一个可见的外部终端窗口；返回 (ok, message)。

    - 已有 attach 终端窗口连着时不重复开窗（继续原会话）；
    - 窗口全关（attached_client_count()==0）且最近未刚发起开窗时补开 attach 窗口；
    - 计数查询异常（<0）时按安全侧补开窗口（除非刚发起过开窗）。
    '''
    import time
    n_attached = pty_session.attached_client_count()
    last_open = getattr(pty_session, '_last_window_open_ts', 0.0) or 0.0
    recently_opened = (time.monotonic() - last_open) < 3.0
    if not force and recently_opened:
        return (True, None)
    if not force and n_attached > 0:
        return (True, None)
    target_cwd = cwd or getattr(pty_session, 'root_dir', '') or os.path.expanduser('~')
    if not os.path.isdir(target_cwd):
        target_cwd = getattr(pty_session, 'root_dir', '') or target_cwd
    pool = getattr(pty_session, 'manager', None)
    if isinstance(pool, ExternalAgentSessions):
        return pool.open_window(pty_session, target_cwd)
    from setzer.ai_fix import agent_runner
    ok, msg = agent_runner.launch_argv_in_terminal(
        pty_session.attach_argv, target_cwd,
        terminal_cmd=getattr(pty_session, 'terminal_cmd', None))
    if ok:
        pty_session._last_window_open_ts = time.monotonic()
    return (ok, msg)


def send_external_prompt(workspace, tool_config, prompt, cwd, filename=None,
                         settings=None, terminal_cmd=None, on_done=None):
    '''在外部持久会话里复用/发送 prompt（与内嵌 send_with_tool_confirmation 同语义）。

    返回 True 表示已由外部持久会话路径接管（同步或弹窗异步完成后调用
    ``on_done(success, msg, session_used)``，调用方应立即 return，不要再走旧
    ``run_headed``）；返回 False 表示外部持久会话不适用，由调用方走原回退。
    '''
    pool = get_workspace_external_sessions(workspace)
    if pool is None or not prompt or not cwd:
        return False
    try:
        pty_session, created = pool.session_for(
            tool_config, cwd, settings=settings, terminal_cmd=terminal_cmd)
    except Exception:
        return False
    if pty_session is None:
        return False

    _copy_prompt_to_clipboard(prompt)

    from setzer.ai_fix import agent_runner
    agent_runner._ = _

    def deliver(_prompt=prompt, _session=pty_session):
        return send_with_tool_confirmation(
            _session, _prompt, cwd, on_done=on_done)

    if _tool_switch_conflict(pty_session) is not None:
        # 交给统一确认对话框；在重启/新建完成后由 send 内部懒启动 PTY，再确保窗口。
        def on_switch_done(success, msg, session_used):
            if success:
                ok_win, win_msg = ensure_external_window_open(session_used, cwd)
                if not ok_win:
                    _notify(on_done, False, win_msg, session_used)
                    return
            _notify(on_done, success, msg, session_used)

        # 对“Restart Current Session”路径，session.send 会重启 PTY；这里包一层
        # 先保证 PTY 就绪再确认窗口。create_fresh_for_session 已自行打开窗口。
        send_with_tool_confirmation(
            pty_session, prompt, cwd, on_done=on_switch_done)
        return True

    ok_win, win_msg = ensure_external_window_open(pty_session, cwd, force=created)
    if not ok_win:
        if created:
            pool.remove(pty_session)
        _notify(on_done, False, win_msg, pty_session)
        return True
    deliver()
    return True


def open_external_terminal_bare(workspace, tool_config, cwd, settings=None,
                               terminal_cmd=None, on_done=None):
    '''外部模式下「打开 Agent 终端」按钮：复用/启动持久 PTY 会话并露出窗口。

    返回 True 表示已接管（回调 on_done）；False 表示调用方走原 run_headed_bare。
    '''
    pool = get_workspace_external_sessions(workspace)
    if pool is None or not cwd or not _supports_pty_reuse(tool_config):
        return False
    try:
        pty_session, created = pool.session_for(
            tool_config, cwd, settings=settings, terminal_cmd=terminal_cmd)
    except Exception:
        return False
    if pty_session is None:
        return False

    def on_switch_done(success, message, session_used):
        if success:
            ok_win, win_msg = ensure_external_window_open(session_used, cwd)
            if not ok_win:
                _notify(on_done, False, win_msg, session_used)
                return
            if message is None:
                message = _('Opened {} in terminal').format(
                    getattr(session_used, 'tool_name', None) or 'agent')
        _notify(on_done, success, message, session_used)

    ensure_started_with_tool_confirmation(pty_session, cwd, on_done=on_switch_done)
    return True
