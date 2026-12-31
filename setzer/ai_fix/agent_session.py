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

"""内嵌 VTE 终端里的 Agent 会话（一个实例 = 一个标签页 = 一个子进程）。

会话接续的核心：Agent CLI 跑在 Setzer 持有的 Vte.Terminal 里，多次发送
通过 bracketed paste 直接注入运行中的 TUI（同一窗口同一会话）；子进程
退出（用户关掉终端窗口 / Agent 自行退出）后状态归零，下次发送自动开
新会话。多个会话的增删与「谁是当前会话」由 AgentSessions 管理。

状态机：idle → starting → running → exited（或 end_session 回 idle）。
  - starting：TUI 启动中，prompt 入队，contents-changed 静默 600ms 判
    就绪（8s 上限兜底）后注入。
  - running：bracketed paste（ESC[200~ … ESC[201~）+ 延迟回车提交，
    opencode 等 TUI 将其作为多行粘贴处理，不会逐行误提交。

剪贴板兜底恒开：每次发送同时复制 prompt 到系统剪贴板。

VTE 为可选依赖（Windows / 未装 typelib 时 VTE_AVAILABLE=False），调用方
回退到 agent_runner.run_headed 外部终端路径。Flatpak 下用
flatpak-spawn --host 在 host 上跑 Agent（PTY 由 flatpak-spawn 转发）。
"""

import os
import signal

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Pango

try:
    # Vte-3.91 是 GTK4 绑定；Vte-2.91 是 GTK3 绑定，与已加载的 GTK4
    # 同进程冲突（ImportError: Requiring namespace 'Gtk' version '3.0'），
    # 故优先 3.91，2.91 仅作未加载 GTK4 环境的理论兜底。
    try:
        gi.require_version('Vte', '3.91')
    except ValueError:
        gi.require_version('Vte', '2.91')
    from gi.repository import Vte
    VTE_AVAILABLE = True
except (ValueError, ImportError):
    Vte = None
    VTE_AVAILABLE = False

from setzer.helpers.observable import Observable
from setzer.ai_fix import agent_runner


# TUI 就绪判定：输出静默多久视为启动完成 / 注入上限等待。
_READY_IDLE_MS = 600
_READY_CAP_MS = 8000
# bracketed paste 与回车之间的间隔：给 TUI 处理粘贴的时间。
_PASTE_SUBMIT_DELAY_MS = 80
# 同一会话连续多条消息：提交后等待 TUI 接收，再粘贴下一条。
_NEXT_PROMPT_DELAY_MS = 300


def sanitize_prompt_for_terminal(text):
    '''移除会被终端解释成控制序列的字符。

    prompt 里包含源码与构建日志，可能夹带 ESC（例如 ``\x1b[201~``）或其他
    C0/C1 控制字符。bracketed paste 的结束标记正是 ESC[201~：若原样喂给
    VTE，恶意文档就能提前结束 paste 并注入按键。这里只保留制表符与换行，
    其余控制字符替换为空格。
    '''
    if not text:
        return ''
    cleaned = []
    for character in text:
        code = ord(character)
        if character in '\n\t' or not (
                code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F):
            cleaned.append(character)
        else:
            cleaned.append(' ')
    return ''.join(cleaned)


class AgentSession(Observable):
    ''' owns one Vte.Terminal + one Agent CLI child process. '''

    def __init__(self, workspace, purpose=None):
        Observable.__init__(self)
        self.workspace = workspace
        self.settings = workspace.settings
        # 'commit'：Git AI 提交专用标签（按仓库复用，不参与普通发送路由）。
        self.purpose = purpose

        self.state = 'idle'
        self.session_cwd = None
        self.last_error = None
        # 启动时绑定的工具快照：{'name', 'executable', 'argv'}。进程活着期间
        # 一律以它为准——用户之后在偏好设置里换工具，不能把 prompt 静默注入
        # 到旧工具的 TUI 里，标签标题/提示也要显示进程实际使用的工具。
        self.tool_binding = None
        self._child_pid = None
        self._generation = 0
        self._exited_handler = None
        self._pending = []
        self._paste_pending = False
        self._ready_idle_id = None
        self._ready_cap_id = None
        self._submit_id = None
        self._next_prompt_id = None

        self.terminal = None
        if VTE_AVAILABLE:
            self.terminal = Vte.Terminal()
            self.terminal.set_scrollback_lines(10000)
            self.terminal.set_mouse_autohide(True)
            self.terminal.set_encoding('UTF-8')
            font_string = self.settings.get_value('preferences', 'font_string')
            if font_string:
                self.terminal.set_font(Pango.FontDescription.from_string(font_string))
            self.terminal.connect('contents-changed', self._on_contents_changed)

    # ---- 状态 ----

    def _set_state(self, state):
        if self.state != state:
            self.state = state
            self.add_change_code('state_changed', state)

    def is_alive(self):
        return self.state in ('starting', 'running')

    def _tool_config(self):
        agent_runner._ = _
        active = self.settings.get_value('preferences', 'ai_fix_active_tool')
        tools = self.settings.get_value('preferences', 'ai_fix_tools')
        return agent_runner.resolve_tool_config(tools, active)

    def _tool_name(self):
        if self.tool_binding is not None:
            return self.tool_binding.get('name') or 'agent'
        return (self._tool_config() or {}).get('name', 'agent')

    def tool_display_name(self):
        '''标签/提示显示用的工具名：优先显示进程实际绑定的工具。

        没有绑定（尚未 spawn 或已主动结束）时退回当前选择的工具名。
        '''
        return self._tool_name()

    def tool_switch_conflict(self):
        '''会话活着的进程与当前选择的工具不一致时返回 (bound, active)。

        比较 name + executable：同一个工具名被改成另一个可执行文件也算
        切换。没有绑定（未启动）或一致时返回 None。
        '''
        if not self.is_alive() or not self.tool_binding:
            return None
        current = self._tool_config()
        if current is None:
            return None
        bound_signature = (self.tool_binding.get('name'),
                           self.tool_binding.get('executable'))
        current_signature = (current.get('name'), current.get('executable'))
        if bound_signature == current_signature:
            return None
        return (self.tool_binding.get('name') or 'agent',
                current.get('name') or 'agent')

    def _tool_switch_error(self):
        '''活会话工具不一致时的统一拒绝文案；无冲突返回 None。'''
        conflict = self.tool_switch_conflict()
        if conflict is None:
            return None
        bound, active = conflict
        return _('This session is running {bound}, but {active} is selected now. '
                 'Restart this session or start a new one.').format(
                     bound=bound, active=active)

    # ---- 生命周期 ----

    def ensure_started(self, cwd):
        '''会话已活着则复用；否则在 cwd 开新会话。返回 (success, message)。'''
        if self.is_alive():
            # 不静默串用：工具已切换时让调用方走「新建 / 重启」确认。
            error = self._tool_switch_error()
            if error is not None:
                return (False, error)
            return (True, None)
        was_exited = self.state == 'exited'
        success, message = self.spawn(cwd)
        if success and was_exited:
            # 子进程自己退出后标签还在，下次发送是全新对话——必须让用户知道
            # 上下文没有接上，不能只报「已就绪」。
            return (True, _('Previous session had ended; started a new session with {tool}')
                    .format(tool=self._tool_name()))
        return (success, message)

    def spawn(self, cwd):
        '''在 cwd 裸启动 Agent CLI（交互 TUI）。返回 (success, message)。'''
        if not VTE_AVAILABLE or self.terminal is None:
            return (False, _('Embedded terminal is not available on this system'))
        tool_config = self._tool_config()
        if tool_config is None:
            return (False, _('No agent tool configured. Add one in Preferences → General → AI Settings.'))
        executable = tool_config.get('executable')
        resolved = agent_runner._which_on_host(executable) if executable else None
        if resolved is None:
            return (False, _('{tool} is not available on this system. '
                             'Check the executable name in Preferences → General → AI Settings.')
                    .format(tool=tool_config.get('name', 'agent')))
        if not cwd:
            return (False, _('Please save the document first'))

        argv = []
        if agent_runner.is_flatpak():
            import shutil
            flatpak_spawn = shutil.which('flatpak-spawn')
            if flatpak_spawn:
                argv.extend([flatpak_spawn, '--host'])
        # VTE spawn_async 直接 execve，不搜 PATH：必须用 which 解析出的
        # 绝对路径（裸名会报 Failed to execve: No such file or directory）。
        argv.append(resolved)

        # SETSID：子进程独立会话/进程组，end_session 可 killpg 整组；
        # DO_NOT_REAP_CHILD：由 GLib.child_watch_add 收尸，child-exited 照常触发。
        spawn_flags = GLib.SpawnFlags.DO_NOT_REAP_CHILD
        setsid = getattr(GLib.SpawnFlags, 'SETSID', None)
        if setsid is not None:
            spawn_flags |= setsid

        self.session_cwd = cwd
        self.last_error = None
        # 绑定本次启动的工具与最终 argv：进程活着期间以快照为准，不再读
        # 偏好设置里的「当前工具」。
        self.tool_binding = {
            'name': tool_config.get('name', 'agent'),
            'executable': executable,
            'argv': list(argv),
        }
        # 代际隔离：同一标签重新 spawn 后旧子进程异步到达的 child-exited
        # 不得踩新会话。
        self._generation += 1
        generation = self._generation
        if self._exited_handler is not None:
            self.terminal.disconnect(self._exited_handler)
        self._exited_handler = self.terminal.connect(
            'child-exited',
            lambda t, status: self._on_child_exited(t, status, generation))
        self._set_state('starting')
        try:
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT, cwd, argv, None, spawn_flags,
                None, None, -1, None, self._on_spawned)
        except Exception as e:
            self.tool_binding = None
            self._set_state('idle')
            return (False, _('Failed to launch agent: {}').format(str(e)))
        # 就绪上限兜底：TUI 一直有输出（如动画）也能在 cap 后注入。
        self._ready_cap_id = GLib.timeout_add(_READY_CAP_MS, self._on_ready_cap)
        return (True, None)

    def _on_spawned(self, terminal, pid, error):
        if error is not None or pid is None or pid <= 0:
            self.last_error = str(error) if error is not None else 'spawn failed'
            self._cancel_ready_timers()
            self._pending.clear()
            self.tool_binding = None
            self._set_state('idle')
            return
        self._child_pid = pid
        GLib.child_watch_add(pid, self._on_child_reaped)

    def _on_child_reaped(self, pid, status):
        # 收尸（DO_NOT_REAP_CHILD）；状态由 child-exited 驱动。
        if self._child_pid == pid:
            self._child_pid = None

    def _on_child_exited(self, terminal, status, generation):
        if generation != self._generation:
            return  # 重新 spawn 遗留的旧子进程退出事件，忽略
        # 主动结束会话后已是 idle：异步 child-exited 不得把状态拉回
        # exited（否则关闭按钮第一下会闪黑屏、需点第二下）。
        ended = self.state == 'idle'
        self._child_pid = None
        self._cancel_ready_timers()
        self._clear_prompt_queue()
        if not ended:
            self._set_state('exited')

    def end_session(self):
        '''主动结束会话（关闭标签页）。
        杀子进程 + 清屏与滚回，恢复未打开状态；下次发送开新会话。'''
        self._kill_child()
        self._cancel_ready_timers()
        self._clear_prompt_queue()
        # 进程已结束，解除工具绑定：标签提示退回当前选择的工具。
        self.tool_binding = None
        if self.terminal is not None:
            self.terminal.reset(True, True)
        self._set_state('idle')

    def _kill_child(self):
        pid = self._child_pid
        if pid is None:
            return
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                pass

    # ---- 就绪检测 ----

    def _on_contents_changed(self, terminal):
        if self.state != 'starting':
            return
        if self._ready_idle_id is not None:
            GLib.source_remove(self._ready_idle_id)
        self._ready_idle_id = GLib.timeout_add(_READY_IDLE_MS, self._on_ready_idle)

    def _on_ready_idle(self):
        self._ready_idle_id = None
        self._mark_running()
        return False

    def _on_ready_cap(self):
        self._ready_cap_id = None
        if self.state == 'starting':
            self._mark_running()
        return False

    def _cancel_ready_timers(self):
        if self._ready_idle_id is not None:
            GLib.source_remove(self._ready_idle_id)
            self._ready_idle_id = None
        if self._ready_cap_id is not None:
            GLib.source_remove(self._ready_cap_id)
            self._ready_cap_id = None

    def _mark_running(self):
        self._cancel_ready_timers()
        self._set_state('running')
        self._drain_prompt_queue()

    def _drain_prompt_queue(self):
        '''空闲时取队首消息；粘贴/提交期间到达的消息保持 FIFO。'''
        if (self.state != 'running' or self._paste_pending
                or self._submit_id is not None or self._next_prompt_id is not None
                or not self._pending):
            return
        prompt = self._pending.pop(0)
        self._inject(prompt)

    def _clear_prompt_queue(self):
        self._pending.clear()
        self._paste_pending = False
        if self._submit_id is not None:
            GLib.source_remove(self._submit_id)
            self._submit_id = None
        if self._next_prompt_id is not None:
            GLib.source_remove(self._next_prompt_id)
            self._next_prompt_id = None

    def _submit(self):
        self._submit_id = None
        if self.terminal is not None and self.state == 'running':
            self.terminal.feed_child(b'\r')
            self._next_prompt_id = GLib.timeout_add(
                _NEXT_PROMPT_DELAY_MS, self._send_next_prompt)
        else:
            self._paste_pending = False
        return False

    def _send_next_prompt(self):
        self._next_prompt_id = None
        self._paste_pending = False
        if self.state == 'running':
            self._drain_prompt_queue()
        return False

    # ---- 发送 ----

    def send(self, prompt, cwd):
        '''把 prompt 注入会话（活着则接续，否则开新会话）。

        剪贴板兜底恒开。活会话的工具绑定与当前选择不一致时拒绝注入并
        返回错误，由 UI 层提供「新建 / 重启」选择。返回 (success, message)
        供调用方 Toast。
        '''
        if not prompt:
            return (False, _('Nothing to send'))
        self._copy_to_clipboard(prompt)

        if not VTE_AVAILABLE or self.terminal is None:
            return (False, _('Embedded terminal is not available on this system'))

        if self.is_alive():
            # 安全兜底：调用方没有处理工具切换时，绝不把 prompt 静默注入
            # 旧工具的 TUI（用户会以为发给了新工具）。
            error = self._tool_switch_error()
            if error is not None:
                return (False, error)

        if self.state in ('running', 'starting'):
            from setzer.ai_fix.agent_sessions import format_prompt_for_cwd
            prompt = format_prompt_for_cwd(prompt, cwd, self.session_cwd)
            self._pending.append(prompt)
            if self.state == 'running':
                self._drain_prompt_queue()
        else:
            was_exited = self.state == 'exited'
            success, message = self.spawn(cwd)
            if not success:
                return (False, message)
            self._pending.append(prompt)
            if was_exited:
                return (True, _('Previous session had ended; started a new conversation '
                                 'with {tool} (prompt copied to clipboard as fallback)')
                        .format(tool=self._tool_name()))

        tool_name = self._tool_name()
        return (True, _('Prompt delivered to {tool}; waiting for the agent (copied to clipboard as fallback)').format(tool=tool_name))

    def _inject(self, prompt):
        '''bracketed paste 多行注入 + 延迟回车提交。'''
        if self.terminal is None:
            self._paste_pending = False
            return
        self._paste_pending = True
        data = (b'\x1b[200~'
                + sanitize_prompt_for_terminal(prompt).encode('utf-8')
                + b'\x1b[201~')
        self.terminal.feed_child(data)
        self._submit_id = GLib.timeout_add(_PASTE_SUBMIT_DELAY_MS, self._submit)

    def _copy_to_clipboard(self, prompt):
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
        except Exception:
            pass  # 剪贴板失败不阻止发送

    def shutdown(self):
        self._kill_child()
        self._cancel_ready_timers()
        self._clear_prompt_queue()


def _(s):
    '''占位 i18n 钩子（与 agent_runner 同范式）：controller 侧注入 gettext。'''
    return s