#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''本地 Agent 支持逻辑：原目录直启（默认）与跨机/独立镜像（手动选项）。

本机 Agent 直接在原项目目录工作（``prepare_direct_agent_files`` 在已有
``.texwerk/`` 内写入 ``tw`` 与 ``AGENT.md``，不复制项目、不起镜像进程），依赖
TeXWerk 服务端自带的磁盘监听（``watchTree``/``reconcile``）与 Yjs 落盘实现实时
双向同步。只有跨电脑接入或外部编辑器想单独镜像一份时才用 ``LocalMirrorManager``。
复用 TeXWerk 自带的 ``texwerk-connect.mjs`` 单文件桥接脚本：启动时把它复制进
镜像目录的 ``.texwerk/`` 下运行，因此镜像目录自包含、不依赖 TeXWerk checkout
路径本身对宿主进程的可见性。在 NeoSetzer 外部编译（PhiTeX 宿主编译）模式下，
新版脚本的 ``tw compile`` 会按宿主策略等待或拒绝。
'''

import gettext
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit

from setzer.collab.server import (
    clean_node_env, project_web_url, resolve_node_executable)
from setzer.helpers import sandbox

_ = gettext.gettext


def mirror_folder_name(project_id):
    '''镜像目录名：保留 Unicode 字母/数字与 ``_ . -``，绝不退化成 ``-`` 或空串。

    与 TeXWerk 端 ``projectFolderName()``（``\\p{L}\\p{N}``）保持一致，避免中文
    项目名（如 ``示例项目``）被 ASCII ``\\w`` 清洗成 ``./-``。
    '''
    out = []
    dash = False
    for ch in str(project_id or ''):
        if ch.isalnum() or ch in ('_', '.', '-'):
            out.append(ch)
            dash = False
        elif not dash:
            out.append('-')
            dash = True
    cleaned = ''.join(out).strip('-.')[:60].rstrip('-.')
    return cleaned or 'project'


def default_mirror_root(flatpak=None):
    '''自动管理的镜像根目录（无需用户选路径）。

    普通安装放 XDG cache（``~/.cache/neosetzer/collab-mirrors``），不污染
    主目录也不出现在文件管理器常见目录里。Flatpak 沙盒的 cache 是沙盒私有的，
    宿主 node 与宿主 Agent CLI 看不到，因此改放已声明 ``--filesystem=xdg-download``
    权限的下载目录下隐藏子目录（宿主与沙盒内路径一致）。
    '''
    if flatpak is None:
        flatpak = sandbox.is_flatpak()
    if flatpak:
        downloads = None
        try:
            from gi.repository import GLib
            downloads = GLib.get_user_special_dir(
                GLib.UserDirectory.DIRECTORY_DOWNLOADS)
        except Exception:
            downloads = None
        return os.path.join(downloads or os.path.join(
            os.path.expanduser('~'), 'Downloads'), '.neosetzer-collab')
    cache_home = os.environ.get('XDG_CACHE_HOME') or os.path.join(
        os.path.expanduser('~'), '.cache')
    return os.path.join(cache_home, 'neosetzer', 'collab-mirrors')


def default_mirror_folder(project_id, session_url=''):
    '''为某次会话推导默认镜像目录；若目录已被另一来源的镜像占用则自动加短后缀。'''
    base = os.path.join(default_mirror_root(), mirror_folder_name(project_id))
    origin = origin_of(session_url)
    marker = os.path.join(base, '.texwerk', 'mirror.json')
    try:
        with open(marker, encoding='utf-8') as fh:
            existing_origin = (json.load(fh) or {}).get('origin') or ''
    except (OSError, ValueError):
        existing_origin = ''
    if origin and existing_origin and existing_origin != origin:
        digest = hashlib.sha1(session_url.encode('utf-8')).hexdigest()[:6]
        return '{}-{}'.format(base, digest)
    return base


def origin_of(url):
    '''从 ``http://host:port/?project=...`` 提取 ``scheme://netloc`` 源站地址。'''
    parsed = urlsplit(url or '')
    if parsed.scheme and parsed.netloc:
        return '{}://{}'.format(parsed.scheme, parsed.netloc)
    return (url or '').rstrip('/')


def ensure_self_ignoring_dir(directory):
    '''在应用自用目录里放一个自忽略的 .gitignore（内容为 ``*``）。

    ``.texwerk/`` 会写进用户项目目录，放一个 ``*`` 让整个目录（连同这个
    .gitignore 自己）对用户仓库不可见：``git status`` 不冒出未跟踪目录，
    ``git add -A`` 也不会把助手脚本与构建产物提交上去。已存在则不动。
    '''
    ignore = os.path.join(directory, '.gitignore')
    if os.path.exists(ignore):
        return
    try:
        with open(ignore, 'w', encoding='utf-8') as handle:
            handle.write('*\n')
    except OSError:
        pass


def session_url_for_mirror(base_url, project_id, user_name=None):
    '''供桥接脚本连接的会话页面 URL（含 ``?project=`` 与可选 ``&name=``）。'''
    origin = origin_of(base_url)
    if not origin:
        return ''
    return project_web_url(origin, project_id, user_name=user_name)


def build_remote_command(share_url, project_id, folder=None, user_name=None):
    '''另一台电脑（或本机终端）手动运行镜像的命令（curl 下载桥接脚本 + node 运行）。'''
    origin = origin_of(share_url)
    session_url = session_url_for_mirror(origin, project_id, user_name=user_name)
    folder = folder or mirror_folder_name(project_id)
    script_url = origin + '/texwerk-connect.mjs'
    return (
        'curl -fsSL {} -o texwerk-connect.mjs && '
        'node texwerk-connect.mjs {} {}'
    ).format(shlex.quote(script_url), shlex.quote(session_url), shlex.quote(folder))


def set_agent_chat_target(session, agent_sess, root_dir):
    '''登记内嵌 Agent 会话为 Chat `@agent` 接收目标，已有消息不重放。'''
    seen = {m.get('id') for m in (getattr(session, 'chat_messages', None) or [])
            if m.get('id')}
    session._agent_chat_target = (agent_sess, root_dir)
    session._agent_chat_seen_ids = seen


def relay_agent_chat_mentions(session, prev_chat_ids):
    '''把用户在 Chat 里新发的 `@agent` 消息转给已裸启动的内嵌 Agent 会话。

    启动时不发任何预置提示词；只有用户主动 `@agent` 时才投递该条消息，并附上
    用 ``tw say`` 回复到项目聊天的简短指引（仅随用户消息附带，非启动注入）。
    '''
    target = getattr(session, '_agent_chat_target', None)
    if not target or getattr(session, 'state', None) != 'active':
        return
    agent_sess, root_dir = target
    is_alive = getattr(agent_sess, 'is_alive', None)
    if callable(is_alive) and not is_alive():
        return
    conflict = getattr(agent_sess, 'tool_switch_conflict', None)
    if callable(conflict):
        try:
            if conflict() is not None:
                return
        except Exception:
            return
    seen = getattr(session, '_agent_chat_seen_ids', None)
    if seen is None:
        seen = set()
        session._agent_chat_seen_ids = seen
    for m in session.chat_messages:
        mid = m.get('id')
        if mid and mid in seen:
            continue
        if mid:
            seen.add(mid)
        if prev_chat_ids and mid and mid in prev_chat_ids:
            continue
        if m.get('agent'):
            continue
        author = str(m.get('author') or '')
        if author.endswith(' · agent'):
            continue
        mentions = [str(x).lower() for x in (m.get('mentions') or [])]
        text = str(m.get('text') or '')
        if 'agent' not in mentions and '@agent' not in text.lower():
            continue
        prompt = (
            '[Project Chat] {author}: {text}\n'
            '(Reply to the project chat with `node .texwerk/tw say "…"`; '
            'see `.texwerk/AGENT.md` for project rules.)'
        ).format(author=author, text=text)
        try:
            ok, msg = agent_sess.send(prompt, root_dir)
            if not ok:
                _notify_agent_chat_error(session, msg or _('Could not deliver the chat message to the agent.'))
        except Exception as error:
            import traceback
            traceback.print_exc()
            _notify_agent_chat_error(session, _('Failed to forward the chat message: {}').format(error))


def _notify_agent_chat_error(session, message):
    '''转发失败时给本机用户一个 toast，不再静默无反应。'''
    def show():
        try:
            from gi.repository import Adw, GLib
            from setzer.app.service_locator import ServiceLocator
            mw = ServiceLocator.get_main_window()
            overlay = getattr(mw, 'toast_overlay', None) if mw is not None else None
            if overlay is not None:
                overlay.add_toast(Adw.Toast.new(GLib.markup_escape_text(str(message), -1)))
        except Exception:
            pass
        return False
    try:
        from gi.repository import GLib
        GLib.idle_add(show)
    except Exception:
        pass


def direct_agent_guide(project_id, base_url, user_name=None, policy='auto'):
    '''原目录直启模式写入 ``.texwerk/AGENT.md`` 的说明文本（英文，给 Agent 读）。'''
    return (
        '# Live collaboration with NeoSetzer / TeXWerk\n\n'
        'You are in the **original project directory** on the host computer '
        '(`{project}`). There is **no mirror folder**: TeXWerk watches this folder '
        'on disk (150 ms debounce) and folds your saves straight into the live '
        'collaborative document for everyone in the browser. Conversely, browser '
        'edits are persisted to these files automatically (120 ms debounce).\n\n'
        '## Working here\n\n'
        '- Edit the real `.tex` files in place. Make **small edits** and **re-read '
        'a file before editing** — people may be typing in it at the same time.\n'
        '- Do NOT delete `.texwerk/` and do NOT run `pdflatex` / `latexmk` yourself.\n'
        '- Do NOT run `texwerk-connect.mjs` in this directory: the server already '
        'shares it, running a mirror bridge here would duplicate sync.\n\n'
        '## Compiling (via NeoSetzer on this machine, policy: {policy})\n\n'
        '- `node .texwerk/tw compile` — request a build and wait for the fresh result; '
        'saves the new PDF to `.texwerk/output.pdf` and the full log to '
        '`.texwerk/output.log`.\n'
        '- Policy `auto`: builds immediately. Policy `ask`: waits for the user to '
        'approve in NeoSetzer. Policy `deny`: refuses; ask the user to build in NeoSetzer.\n'
        '- `node .texwerk/tw log` — full log of the last compile.\n'
        '- `node .texwerk/tw status` — main file and last build summary.\n\n'
        '## Chat and comments\n\n'
        'You were started bare (no startup prompt). To message you, people can '
        'either type in your terminal directly or write `@agent` in the project '
        'chat. For terminals launched by NeoSetzer (embedded VTE or external '
        'terminal via its PTY bridge), `@agent` messages are forwarded to you '
        'automatically; answer them with `tw say`. For a manually started agent '
        'process, run `node .texwerk/tw chat --wait` in a shell to watch chat.\n\n'
        '- `node .texwerk/tw chat` — recent chat messages.\n'
        '- `node .texwerk/tw chat --wait` — block until someone mentions `@agent` '
        '(`--all` for any human message).\n'
        '- `node .texwerk/tw say "message"` — post to project chat (shows up in '
        'NeoSetzer Discuss and the web Chat tab).\n'
        '- `node .texwerk/tw comments` — open inline comments; '
        '`reply <id> "..."`, `resolve <id>`, `comment <file> <line> "text"`.\n\n'
        'Helper endpoint: `{origin}` (server talks to NeoSetzer on this machine).\n'
    ).format(project=project_id or 'project', policy=policy or 'auto',
             origin=origin_of(base_url))


def prepare_direct_agent_files(root_dir, base_url, project_id, user_name=None,
                               policy='auto'):
    '''在原项目目录已有的 ``.texwerk/`` 内准备好 ``tw``、配置与 ``AGENT.md``。

    不复制任何项目文件，也不启动镜像桥接进程。返回 ``.texwerk`` 路径。
    '''
    import urllib.request
    root_dir = os.path.realpath(os.path.abspath(root_dir))
    if not os.path.isdir(root_dir):
        raise ValueError('project directory does not exist: ' + root_dir)
    origin = origin_of(base_url).replace('://0.0.0.0', '://127.0.0.1')
    meta_dir = os.path.join(root_dir, '.texwerk')
    os.makedirs(meta_dir, exist_ok=True)
    ensure_self_ignoring_dir(meta_dir)
    cfg = {'project': project_id or 'project', 'origin': origin}
    if user_name:
        cfg['name'] = user_name
    with open(os.path.join(meta_dir, 'mirror.json'), 'w', encoding='utf-8') as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=1)
    with urllib.request.urlopen(origin + '/texwerk-tw', timeout=8) as resp:
        tw_source = resp.read()
    tw_path = os.path.join(meta_dir, 'tw')
    with open(tw_path, 'wb') as fh:
        fh.write(tw_source)
    os.chmod(tw_path, 0o755)
    guide = direct_agent_guide(project_id, origin, user_name=user_name, policy=policy)
    with open(os.path.join(meta_dir, 'AGENT.md'), 'w', encoding='utf-8') as fh:
        fh.write(guide)
    return meta_dir


def resolve_collab_tool(settings, tool_name=None):
    '''按名称或当前 ``ai_fix_active_tool`` 解析 Agent CLI 配置。'''
    from setzer.ai_fix import agent_runner
    if settings is None:
        return None
    tools = settings.get_value('preferences', 'ai_fix_tools')
    active = tool_name or settings.get_value('preferences', 'ai_fix_active_tool')
    return agent_runner.resolve_tool_config(tools, active)


def collab_tool_available(tool_config):
    from setzer.ai_fix import agent_runner
    return bool(tool_config and agent_runner.check_tool_available(tool_config))


def reveal_agent_terminal(workspace):
    '''与顶栏 Agent 按钮一致：侧栏已开则切到 AI 终端页，否则弹独立窗口。'''
    if workspace is None:
        return
    sidebar_open = bool(
        getattr(workspace, 'show_symbols', False)
        or getattr(workspace, 'show_document_structure', False)
        or getattr(workspace, 'show_ai_agent', False)
        or getattr(workspace, 'show_git', False))
    if sidebar_open and hasattr(workspace, 'set_show_ai_agent'):
        workspace.set_show_ai_agent(True)
    if sidebar_open and hasattr(workspace, 'reveal_agent_terminal'):
        workspace.reveal_agent_terminal()
    elif hasattr(workspace, 'pop_out_agent_terminal'):
        workspace.pop_out_agent_terminal()
    elif hasattr(workspace, 'reveal_agent_terminal'):
        workspace.reveal_agent_terminal()


def launch_direct_collab_agent(session, workspace=None, tool_name=None,
                               on_done=None, target_dir=None,
                               target_project_id=None):
    '''在 GTK 主线程执行：在原项目目录直接拉起 NeoSetzer 内置 Agent CLI。

    ``on_done(ok: bool, message: str, info: dict)`` 在最终结果确定时调用（内嵌会话
    可能因工具确认/冲突确认对话框而异步完成）。不复制项目、不启动镜像进程。
    指定 ``target_dir`` 时在该已共享项目目录启动（由调用方先做白名单校验）。
    '''  # noqa: D401
    from setzer.ai_fix import agent_runner
    from setzer.ai_fix import agent_session as agent_session_module

    root_dir = target_dir or getattr(session, 'root_dir', '') or ''
    root_dir = os.path.realpath(root_dir) if root_dir else ''

    def finish(ok, message, extra=None):
        info = {'folder': root_dir, 'direct': True}
        if extra:
            info.update(extra)
        if callable(on_done):
            on_done(bool(ok), str(message or ''), info)

    if not os.path.isdir(root_dir):
        finish(False, 'Project folder is missing on this computer.')
        return
    settings = getattr(session, 'settings', None)
    if settings is None and workspace is not None:
        settings = getattr(workspace, 'settings', None)
    tool_config = resolve_collab_tool(settings, tool_name)
    if not collab_tool_available(tool_config):
        name = (tool_config or {}).get('name') or tool_name or 'agent'
        finish(False, 'Selected agent CLI ({}) was not found on this computer. '
               'Choose an installed agent in NeoSetzer Preferences → AI Settings.'.format(name),
               {'tool': name})
        return

    base_url = getattr(session, 'base_url', '') or origin_of(getattr(session, 'share_url', ''))
    project_id = target_project_id or getattr(session, 'project_id', '') or 'project'
    user_name = getattr(session, 'user_name', None)
    policy = getattr(session, 'web_compile_policy', None) or 'auto'
    try:
        prepare_direct_agent_files(root_dir, base_url, project_id, user_name, policy)
    except Exception as error:
        finish(False, 'Could not write agent helpers in .texwerk: {}'.format(error))
        return

    label = (tool_config or {}).get('name') or 'agent'
    embedded = bool(
        agent_session_module.VTE_AVAILABLE
        and settings is not None
        and settings.get_value('preferences', 'ai_fix_embedded_terminal')
        and workspace is not None
        and hasattr(workspace, 'get_agent_session'))

    if embedded:
        from setzer.ai_fix.agent_sessions import ensure_started_with_tool_confirmation
        agent_runner._ = _
        agent_session_module._ = _
        agent_sess = workspace.get_agent_session(root_dir)

        def on_embedded_done(success, msg, session_used):
            used = session_used or agent_sess
            if success:
                set_agent_chat_target(session, used, root_dir)
                reveal_agent_terminal(workspace)
            finish(success, msg or ('' if success else 'Could not launch the agent CLI.'),
                   {'tool': label, 'terminal': 'embedded', 'chat_relay': bool(success)})

        ensure_started_with_tool_confirmation(agent_sess, root_dir, on_done=on_embedded_done)
        return

    terminal_cmd = None
    if settings is not None:
        try:
            terminal_cmd = settings.get_value('preferences', 'ai_fix_terminal_cmd') or None
        except Exception:
            terminal_cmd = None
    agent_runner._ = _
    from setzer.collab.agent_pty import PtyAgentSession

    pty_pool = getattr(session, '_agent_pty_sessions', None)
    if pty_pool is None:
        pty_pool = {}
        session._agent_pty_sessions = pty_pool
    existing_host = pty_pool.get(root_dir)
    reuse = bool(
        existing_host is not None
        and existing_host.is_alive()
        and existing_host.root_dir == os.path.realpath(root_dir)
        and existing_host.tool_name == label)

    def on_pty_error(err_text):
        _notify_agent_chat_error(
            session, _('Could not deliver message to {} terminal: {}').format(label, err_text))

    if reuse:
        pty_session = existing_host
    else:
        if existing_host is not None:
            try:
                existing_host.stop()
            except Exception:
                pass
        resolved_exe = agent_runner._which_on_host(tool_config.get('executable') or '')
        if not resolved_exe:
            finish(False, _('{tool} is not available on this system.').format(tool=label))
            return
        try:
            pty_session = PtyAgentSession(
                os.path.realpath(root_dir), label, resolved_exe,
                terminal_cmd=terminal_cmd, on_error=on_pty_error)
        except Exception as error:
            finish(False, _('Failed to start {} session: {}').format(label, error))
            return
        pty_pool[root_dir] = pty_session
    session._agent_pty_session = pty_session

    success, msg = agent_runner.launch_argv_in_terminal(
        pty_session.attach_argv, root_dir, terminal_cmd=terminal_cmd)
    if not success:
        if not reuse:
            pty_session.stop()
            pty_pool.pop(root_dir, None)
            session._agent_pty_session = None
        finish(False, msg or _('Failed to open a terminal window for the agent.'))
        return

    set_agent_chat_target(session, pty_session, root_dir)
    finish(True, _('Opened {} in terminal').format(label),
           {'tool': label, 'terminal': 'external', 'chat_relay': True})


class LocalMirrorManager(object):
    '''跟踪由 NeoSetzer 本机弹窗启动的 ``texwerk-connect.mjs`` 子进程。

    关闭弹窗不会停止镜像；再次打开弹窗时按目录路径找回同一管理器中的进程状态。
    ``start()`` 非阻塞返回结果 dict，不抛异常；``stop()`` 立即发送 SIGTERM，由
    守护线程等待退出并在超时后兜底 kill，绝不卡住 GTK 主线程。
    '''

    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    @staticmethod
    def normalize_folder(folder):
        return os.path.abspath(os.path.expanduser((folder or '').strip()))

    def start(self, folder, texwerk_dir, node_path, session_url):
        key = self.normalize_folder(folder)
        if not key:
            return {'ok': False, 'error': 'invalid_folder'}
        with self._lock:
            item = self._items.get(key)
            if item is not None and item['proc'].poll() is None:
                return {'ok': False, 'error': 'already_running',
                        'pid': item['proc'].pid}
            self._reap_locked(key, close_handle=True)

        src_script = os.path.join(texwerk_dir or '', 'dist', 'texwerk-connect.mjs')
        if not os.path.isfile(src_script):
            return {'ok': False, 'error': 'bridge_missing'}

        flatpak = sandbox.is_flatpak()
        if flatpak:
            node_exe = sandbox.which_on_host('node')
        else:
            node_exe = resolve_node_executable(node_path)
        if not node_exe:
            return {'ok': False, 'error': 'node_missing'}

        try:
            state_dir = os.path.join(key, '.texwerk')
            os.makedirs(state_dir, exist_ok=True)
            ensure_self_ignoring_dir(state_dir)
            # 自包含复制：运行目录内脚本，避免 checkout 或 portal 路径对宿主不可见。
            local_script = os.path.join(state_dir, 'texwerk-connect.mjs')
            shutil.copyfile(src_script, local_script)
            log_path = os.path.join(state_dir, 'mirror.log')
            handle = open(log_path, 'ab')
            log_start = handle.tell()
        except OSError as exc:
            return {'ok': False, 'error': str(exc)}

        env = clean_node_env()
        if flatpak:
            env.pop('LD_LIBRARY_PATH', None)
            spawn = sandbox.flatpak_spawn() or 'flatpak-spawn'
            argv = [spawn, '--host', '--directory=' + key,
                    node_exe, local_script, session_url, key]
        else:
            argv = [node_exe, local_script, session_url, key]

        try:
            proc = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=handle,
                stderr=subprocess.STDOUT, cwd=key, start_new_session=True,
                env=env)
        except Exception as exc:
            handle.close()
            return {'ok': False, 'error': str(exc)}
        with self._lock:
            self._items[key] = {
                'proc': proc, 'handle': handle, 'handle_closed': False,
                'url': session_url, 'stopping': False,
                'log_start': log_start, 'started_at': time.monotonic(),
            }
        return {'ok': True, 'pid': proc.pid}

    def is_ready(self, folder):
        '''镜像进程在跑，且本轮启动已完成首轮同步（``in sync:`` 且辅助文件已写出）。'''
        key = self.normalize_folder(folder)
        with self._lock:
            item = self._items.get(key)
            if item is None or item['proc'].poll() is not None:
                return False
            log_start = item.get('log_start', 0)
        if not os.path.isfile(os.path.join(key, '.texwerk', 'AGENT.md')):
            return False
        if not os.path.isfile(os.path.join(key, '.texwerk', 'tw')):
            return False
        try:
            with open(os.path.join(key, '.texwerk', 'mirror.log'), 'rb') as fh:
                fh.seek(log_start)
                chunk = fh.read(65536)
            return b'in sync:' in chunk
        except OSError:
            return False

    def status(self, folder):
        key = self.normalize_folder(folder)
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return {'running': False, 'pid': None, 'returncode': None,
                        'stopping': False, 'log_tail': ''}
            code = item['proc'].poll()
            running = code is None
            self._reap_locked(key, close_handle=not running)
            stopping = bool(item.get('stopping'))
        tail = ''
        if not running and code not in (0, -signal.SIGTERM, 15) and not stopping:
            try:
                log_path = os.path.join(key, '.texwerk', 'mirror.log')
                with open(log_path, 'rb') as fh:
                    fh.seek(0, os.SEEK_END)
                    size = max(0, fh.tell() - 1500)
                    fh.seek(size, os.SEEK_SET)
                    tail = fh.read().decode('utf-8', 'replace').strip()
            except OSError:
                pass
        return {'running': running, 'pid': item['proc'].pid if running else None,
                'returncode': code, 'stopping': stopping, 'log_tail': tail}

    def stop(self, folder):
        key = self.normalize_folder(folder)
        with self._lock:
            item = self._items.get(key)
            if item is None or item['proc'].poll() is not None:
                return False
            item['stopping'] = True
            proc = item['proc']
        try:
            proc.terminate()
        except Exception:
            return False
        thread = threading.Thread(target=self._wait_and_kill, args=(key, proc),
                                  daemon=True)
        thread.start()
        return True

    def stop_for_session(self, session_url):
        '''停止连接某个会话 URL 的全部镜像（会话停止共享时清理孤儿进程）。'''
        with self._lock:
            keys = [k for k, item in self._items.items()
                    if item.get('url') == session_url]
        stopped = 0
        for key in keys:
            if self.stop(key):
                stopped += 1
        return stopped

    def _wait_and_kill(self, key, proc):
        try:
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        with self._lock:
            self._reap_locked(key, close_handle=True)

    def _reap_locked(self, key, close_handle=False):
        item = self._items.get(key)
        if item is None:
            return
        if close_handle and not item.get('handle_closed'):
            try:
                item['handle'].close()
            except Exception:
                pass
            item['handle_closed'] = True


_MANAGER = None
_MANAGER_LOCK = threading.Lock()


def get_mirror_manager():
    '''全局共享管理器（弹窗开关之间共享同一个进程表）。'''
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = LocalMirrorManager()
        return _MANAGER
