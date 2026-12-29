#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''一个项目的实时协作会话：连接本机 TeXWerk 服务端、绑定打开的文档、
隔离本地写入与撤销、接收远端光标/评论/编译事件并刷新预览。

所有 GTK / GtkTextBuffer 操作只在主线程发生；sidecar 的 reader 线程回调
一律经 GLib.idle_add 切回主线程。本地编辑挂在 buffer 'changed'（插入/删除
完成之后）而不是 'insert-text' 前信号，避免在信号默认处理前改 buffer。
'''

import os
import threading
import traceback
from urllib.parse import quote

from gi.repository import GLib

from setzer.collab import offsets
from setzer.collab.ai_sync import AiAnnotationSync
from setzer.collab.bridge import SidecarBridge
from setzer.collab.cursors import CursorOverlayManager
from setzer.collab.server import (
    TexwerkServer, api_request, clean_project_id, default_user_name,
    project_web_url, share_root_url, supports_host_compile)
from setzer.helpers import toast

BINARY_EXTENSIONS = {
    '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.svgz', '.eps',
    '.zip', '.tar', '.gz', '.bz2', '.xz', '.7z', '.rar', '.aux', '.fls',
    '.fdb_latexmk', '.synctex', '.blg', '.out', '.toc', '.lof', '.lot',
}

TEXT_EXTENSIONS = {
    '.tex', '.ltx', '.bib', '.sty', '.cls', '.txt', '.md', '.markdown', '.bbl',
    '.tikz', '.pgf', '.def', '.cfg', '.ini', '.json', '.toml', '.yaml', '.yml',
    '.csv', '.xml', '.html', '.htm', '.css', '.js', '.ts', '.py', '.sh',
}


def is_shareable_text_file(abs_path):
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in BINARY_EXTENSIONS:
        return False
    if ext in TEXT_EXTENSIONS:
        return True
    try:
        if os.path.getsize(abs_path) > 2 * 1024 * 1024:
            return False
        with open(abs_path, 'rb') as handle:
            data = handle.read()
        if b'\x00' in data:
            return False
        data.decode('utf-8')
        return True
    except OSError:
        return False


def project_directory_for_document(workspace, document):
    '''确定要共享的原项目目录（绝不移动或复制它）。'''
    if document is None or not document.get_filename():
        return None
    filename = os.path.realpath(document.get_filename())
    directories = [os.path.realpath(p) for p in getattr(workspace, 'project_directories', []) or []]
    inside = [d for d in directories if filename.startswith(d.rstrip(os.sep) + os.sep)]
    if inside:
        return max(inside, key=len)
    try:
        root_doc = workspace.get_root_or_active_latex_document(document)
        if root_doc is not None and root_doc.get_filename():
            root_dir = os.path.dirname(os.path.realpath(root_doc.get_filename()))
            if filename.startswith(root_dir.rstrip(os.sep) + os.sep):
                return root_dir
    except Exception:
        pass
    return os.path.dirname(filename)


def _path_is_within(child_real, parent_real):
    if child_real == parent_real:
        return True
    prefix = parent_real.rstrip(os.sep) + os.sep
    return child_real.startswith(prefix)


def collect_shared_project_dirs(workspace, primary_root_dir, primary_project_id=None):
    '''汇总开启共享时要一起暴露给 TeXWerk 的项目目录，返回 [(project_id, abs_dir)]。

    顺序：主项目（primary_root_dir）在最前并保留指定 project_id；其后依次是
    workspace.project_directories 与其余已打开已保存文档所属的项目目录。
    全部取 realpath 并去重、跳过非目录，且跳过落在已选根目录内部的嵌套目录，
    避免同一目录被当作多个项目重复挂载。共享范围是调用时的快照。
    '''
    primary_real = os.path.realpath(os.path.expanduser(primary_root_dir)) if primary_root_dir else ''
    candidates = []
    if primary_real:
        candidates.append(primary_real)
    for d in (getattr(workspace, 'project_directories', None) or []):
        if d:
            candidates.append(os.path.realpath(os.path.expanduser(d)))
    for doc in (getattr(workspace, 'open_documents', None) or []):
        try:
            if doc is None or not doc.get_filename():
                continue
            root = project_directory_for_document(workspace, doc)
        except Exception:
            root = None
        if root:
            candidates.append(os.path.realpath(os.path.expanduser(root)))

    roots = []
    for cand in candidates:
        if not cand or not os.path.isdir(cand):
            continue
        if any(_path_is_within(cand, chosen) for chosen in roots):
            continue
        roots.append(cand)
    if primary_real and primary_real not in roots:
        # 极端情况下主目录不可访问时仍把调用方传入的主项目放首位，交由启动流程报错。
        roots.insert(0, primary_real)

    result = []
    used_ids = set()
    for index, root in enumerate(roots):
        if index == 0:
            base_id = clean_project_id(
                primary_project_id or os.path.basename(root.rstrip(os.sep)) or 'project')
        else:
            base_id = clean_project_id(os.path.basename(root.rstrip(os.sep)) or 'project')
        pid = base_id
        counter = 2
        while pid in used_ids:
            suffix = '-' + str(counter)
            pid = base_id[:max(1, 120 - len(suffix))] + suffix
            counter += 1
        used_ids.add(pid)
        result.append((pid, root))
    return result


class _ProjectChannel(object):
    '''非主共享项目的独立 sidecar 连接与文档绑定表；文本同步与主项目一致。'''

    def __init__(self, project_id, root_dir):
        self.project_id = project_id
        self.root_dir = os.path.realpath(os.path.expanduser(root_dir))
        self.bridge = None
        self.bindings = {}
        self.synced = False
        self.peers = []
        self.presence_active = False


class _DocBinding(object):

    def __init__(self, document, rel_path, channel=None):
        self.document = document
        self.rel_path = rel_path
        self.channel = channel      # None = primary project
        self.attached = False
        self.uploading = False
        self.shadow_text = ''
        self.handlers = []          # [(gobject, handler_id)]
        self.baseline_timeout = None
        self.cursor_timeout = None
        self.baseline_attempts = 0
        self.undo_was_enabled = None
        self.can_undo = False
        self.can_redo = False


class CollabSession(object):
    '''host 模式实时协作会话：本机拉起 TeXWerk 服务端并直连其 /ws。'''

    def __init__(self, workspace, root_dir, project_id=None):
        self.workspace = workspace
        self.settings = workspace.settings
        self.root_dir = os.path.realpath(os.path.expanduser(root_dir))
        self.project_id = clean_project_id(
            project_id or os.path.basename(self.root_dir.rstrip(os.sep)) or 'project')
        self.shared_projects = []
        self._extra_channels = {}   # project_id -> _ProjectChannel
        self.state = 'idle'          # idle / starting / connecting / active / stopping / stopped / error
        self.state_detail = ''
        self.share_url = None
        self.base_url = None
        self.server = None
        self.bridge = None
        self.agent_bridge = None
        self._agent_chat_target = None  # (AgentSession, root_dir) 接收 Chat @agent 转发
        self._agent_chat_seen_ids = set()
        self.bindings = {}           # rel_path -> _DocBinding
        self._filename_watchers = []  # [(document, callback)] 监听另存为/首次保存
        self.peers = []              # 远端 awareness 列表（不含自己，跨所有共享项目）
        # 断线期间展示的是掉线前的成员快照：服务端重连后要等一次 sync 才重推
        # awareness，若此时清空列表，用户会看到成员"凭空消失"再"凭空回来"。
        self.peers_stale = False     # 当前 peers 是否为掉线前的快照（可能已过期）
        self._stale_peers = []       # 最近一次在线时收到的非空 peers
        self._primary_peers = []
        self._primary_presence_active = False
        self.open_comment_count = 0
        self.comment_threads = []      # 由 sidecar discuss 快照实时更新（码点偏移）
        self.comment_prompt_presets = []  # Y.Doc commentPrompts 映射快照
        self.chat_messages = []
        self.unread_chat_count = 0
        self.unread_mention_count = 0
        self._chat_read_marker = None  # (last_read_msg_id, last_read_ts)
        self._chat_initial_loaded = False
        self._highlight_buffers = {}   # id(buffer) -> [buffer, tag, [(a, b)]]
        self.compile_info = {}
        self._last_preview_pdf_token = None
        # fork 外部编译模式：编译由本机 NeoSetzer（PhiTeX）原生执行并发布 PDF。
        self.external_compile = False
        self.control_token = None
        policy = self.settings.get_value('preferences', 'texwerk_web_compile') or 'auto'
        self.web_compile_policy = policy if policy in ('auto', 'ask', 'deny') else 'auto'
        self.remote_host_control = {}
        self.collaborator_roles = {}     # device_id -> 'edit' | 'view'（宿主可管理的访客权限）
        self.host_roles_supported = False
        self._host_build = None
        self._ai_sync = AiAnnotationSync(self)
        self.server_settings = {}
        self.hello_event = None
        self.cursor_overlays = CursorOverlayManager()
        self._listeners = []
        self._ws_handlers = []
        self._bridge_pump_timeout = None
        self._stopping = False
        self._stop_thread = None
        self._active_main_rel = None
        self._cursor_report_pending = False
        self._compute_user_and_urls()

    def _compute_user_and_urls(self):
        configured_name = (self.settings.get_value('preferences', 'texwerk_user_name') or '').strip()
        self.user_name = configured_name or default_user_name()

    @property
    def browser_url(self):
        '''本机从 NeoSetzer 打开的 WebUI 地址：附带协作名，免去首次输入名字。

        对外的分享链接/二维码仍用不含 name 的 share_url，避免访客全部继承主机名字。
        '''
        if not self.base_url:
            return self.share_url
        return project_web_url(
            self.base_url, self.project_id, user_name=self.user_name)

    # ---------- 观察者 / UI ----------

    def connect_listener(self, callback):
        if callback not in self._listeners:
            self._listeners.append(callback)

    def disconnect_listener(self, callback):
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _notify_listeners(self):
        for cb in list(self._listeners):
            try:
                cb(self)
            except Exception:
                pass

    def _set_state(self, state, detail=''):
        previous = self.state
        self.state = state
        self.state_detail = detail
        if previous == 'active' and state != 'active' and self.peers:
            self._stale_peers = [dict(peer) for peer in self.peers
                                 if isinstance(peer, dict)]
            self.peers_stale = True
        self._notify_listeners()

    # ---------- 生命周期 ----------

    def start(self):
        if self.state in ('starting', 'connecting', 'active', 'stopping'):
            return False
        texwerk_dir = (self.settings.get_value('preferences', 'texwerk_directory') or '').strip()
        node_path = (self.settings.get_value('preferences', 'texwerk_node_path') or '').strip()
        share_scope = self.settings.get_value('preferences', 'texwerk_share_scope') or 'lan'
        share_port = self.settings.get_value('preferences', 'texwerk_share_port') or 0
        shared_projects = collect_shared_project_dirs(
            self.workspace, self.root_dir, primary_project_id=self.project_id)
        self.shared_projects = shared_projects
        extra_projects = [(pid, path) for pid, path in shared_projects
                          if os.path.realpath(path) != self.root_dir]
        self._extra_channels = {}
        for pid, path in extra_projects:
            if pid and pid != self.project_id:
                self._extra_channels[pid] = _ProjectChannel(pid, path)
        extra_channels = list(self._extra_channels.values())
        self._set_state('starting')
        # Workspace 继承的是 Setzer 自家 Observable：disconnect(code, callback)
        # 需要原始回调引用；回调签名是 callback(observable, parameter)。
        self._ws_handlers = [
            ('new_document', self._on_workspace_new_document),
            ('document_removed', self._on_workspace_document_removed),
            ('new_active_document', self._on_workspace_active_changed),
        ]
        for code, callback in self._ws_handlers:
            self.workspace.connect(code, callback)

        def worker():
            try:
                want_ext = supports_host_compile(texwerk_dir)
                agent_bridge = None
                if want_ext:
                    from setzer.collab.agent_bridge import CollabAgentBridge
                    agent_bridge = CollabAgentBridge(self)
                try:
                    server = TexwerkServer(
                        texwerk_dir, self.root_dir, self.project_id,
                        node_path=node_path, share_scope=share_scope,
                        external_compile=want_ext, compiler_label='NeoSetzer',
                        agent_bridge_url=agent_bridge.url if agent_bridge else None,
                        agent_bridge_token=agent_bridge.token if agent_bridge else None,
                        share_port=share_port, extra_projects=extra_projects)
                    server.start()
                except Exception:
                    if agent_bridge is not None:
                        agent_bridge.stop()
                    raise
                self.external_compile = bool(server.external_compile)
                self.control_token = server.control_token
                self.host_roles_supported = bool(server.control_token)
                self.server = server
                if self._stopping and agent_bridge is not None:
                    agent_bridge.stop()
                    agent_bridge = None
                self.agent_bridge = agent_bridge
                self.base_url = server.base_url
                self.share_url = server.web_url()
                # 统一走 queue + 主线程定时泵（及本地编辑前 drain_pending）：
                # 若同时用 on_message->idle_add 和 drain_pending，同一条远端增量
                # 会被消费两次，导致插入文本翻倍或旧编辑重复应用。
                bridge = SidecarBridge(
                    server.texwerk_dir, node_path=node_path,
                    on_message=None,
                    on_exit=self._on_bridge_exit_from_thread)
                bridge.start()
                self.bridge = bridge
                ws_url = (server.base_url.replace('http://', 'ws://', 1)
                          + '/ws?project=' + quote(self.project_id, safe='')
                          + '&name=' + quote(self.user_name, safe=''))
                bridge.send({'cmd': 'connect', 'url': ws_url})
                # 非主共享项目各自连一个 sidecar，编辑器里的本地改动同样同步到
                # 对应 project 的 Y.Doc（浏览器按 ?project= 分别打开这些项目）。
                for channel in extra_channels:
                    if self._stopping:
                        break
                    extra_bridge = SidecarBridge(
                        server.texwerk_dir, node_path=node_path,
                        on_message=None,
                        on_exit=(lambda code, ch=channel:
                                 self._on_extra_bridge_exit_from_thread(ch, code)))
                    extra_bridge.start()
                    channel.bridge = extra_bridge
                    extra_ws = (server.base_url.replace('http://', 'ws://', 1)
                                + '/ws?project=' + quote(channel.project_id, safe='')
                                + '&name=' + quote(self.user_name, safe=''))
                    extra_bridge.send({'cmd': 'connect', 'url': extra_ws})
                GLib.idle_add(self._enter_connecting)
            except Exception as error:
                for channel in extra_channels:
                    extra_bridge, channel.bridge = channel.bridge, None
                    if extra_bridge is not None:
                        try:
                            extra_bridge.stop()
                        except Exception:
                            pass
                GLib.idle_add(self._fail_start, str(error))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _enter_connecting(self):
        if self._stopping or self.server is None:
            return False
        if self._bridge_pump_timeout is None and self.bridge is not None:
            self._bridge_pump_timeout = GLib.timeout_add(25, self._pump_bridge_queue)
        self._set_state('connecting')
        return False

    def _pump_bridge_queue(self):
        if self._stopping or self.bridge is None:
            self._bridge_pump_timeout = None
            return False
        self.bridge.drain_pending(self._handle_bridge_message)
        for channel in list(self._extra_channels.values()):
            extra_bridge = channel.bridge
            if extra_bridge is None:
                continue
            extra_bridge.drain_pending(
                lambda msg, ch=channel: self._handle_extra_bridge_message(ch, msg))
        return True

    def _fail_start(self, detail):
        bridge, server = self.bridge, self.server
        extra_bridges = self._take_extra_bridges()
        self.bridge = None
        self.server = None
        self.base_url = None
        self.share_url = None
        self._teardown_local_state()

        def worker():
            for extra_bridge in extra_bridges:
                try:
                    extra_bridge.stop()
                except Exception:
                    pass
            self._stop_pair_sync(bridge, server)

        threading.Thread(target=worker, daemon=True).start()
        self._set_state('error', detail)
        return False

    def _on_bridge_exit_from_thread(self, code):
        if self._stopping:
            return
        GLib.idle_add(self._handle_bridge_exit, code)

    def _handle_bridge_exit(self, code):
        if self._stopping or self.state in ('stopped', 'stopping'):
            return False
        # 服务端还在但 sidecar 意外退出：收尾并报告，避免静默失去同步。
        self.state_detail = f'sidecar_exit_{code}'
        self._set_state('error', self.state_detail)
        self._unwatch_all_document_filenames()
        self._detach_all_documents()
        self._stop_extra_bridges_async()
        return False

    def _on_extra_bridge_exit_from_thread(self, channel, code):
        if self._stopping:
            return
        GLib.idle_add(self._handle_extra_bridge_exit, channel, code)

    def _handle_extra_bridge_exit(self, channel, code):
        if self._stopping or channel not in self._extra_channels.values():
            return False
        if channel.bridge is not None:
            try:
                channel.bridge.stop()
            except Exception:
                pass
            channel.bridge = None
        channel.synced = False
        for binding in list(channel.bindings.values()):
            self._unbind_document(binding, keep_dirty=False)
        self._refresh_visible_peers()
        return False

    def _take_extra_bridges(self):
        bridges = []
        for channel in list(self._extra_channels.values()):
            extra_bridge, channel.bridge = channel.bridge, None
            if extra_bridge is not None:
                bridges.append(extra_bridge)
            channel.synced = False
        return bridges

    def _stop_extra_bridges_async(self):
        bridges = self._take_extra_bridges()
        if not bridges:
            return

        def worker():
            for extra_bridge in bridges:
                try:
                    extra_bridge.stop()
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def stop(self, block=False):
        if self._stopping:
            thread = self._stop_thread
            if block and thread is not None and thread is not threading.current_thread():
                thread.join(timeout=8.0)
                if self.state == 'stopping':
                    self.state = 'stopped'
                    self._notify_listeners()
            return
        self._stopping = True
        bridge, server = self.bridge, self.server
        extra_bridges = self._take_extra_bridges()
        self.bridge = None
        self.server = None
        self.base_url = None
        self.share_url = None
        self._teardown_local_state()
        self.state = 'stopping'
        self._notify_listeners()

        if block:
            for extra_bridge in extra_bridges:
                try:
                    extra_bridge.stop()
                except Exception:
                    pass
            self._stop_pair_sync(bridge, server)
            self.state = 'stopped'
            self._notify_listeners()
            return

        def worker():
            for extra_bridge in extra_bridges:
                try:
                    extra_bridge.stop()
                except Exception:
                    pass
            self._stop_pair_sync(bridge, server)
            GLib.idle_add(self._finish_async_stop)

        self._stop_thread = threading.Thread(target=worker, daemon=True)
        self._stop_thread.start()

    def shutdown_sync(self):
        '''应用退出时同步确保 sidecar 与服务端全部退出（有界等待）。'''
        self.stop(block=True)

    def _finish_async_stop(self):
        if self.state == 'stopping':
            self.state = 'stopped'
            self._notify_listeners()
        return False

    @staticmethod
    def _stop_pair_sync(bridge, server):
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:
                pass
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass

    def _get_host_build(self):
        if self._host_build is None:
            from setzer.collab.host_build import HostBuildCoordinator
            self._host_build = HostBuildCoordinator(self)
        return self._host_build

    def _notify_collab_auto_build(self, document):
        if self.external_compile:
            self._get_host_build().notify_document_changed(document)

    def set_web_compile_policy(self, policy):
        '''修改网页端编译请求策略（auto/ask/deny），立即生效并同步给 fork 服务端。'''
        if policy not in ('auto', 'ask', 'deny'):
            return False
        self.web_compile_policy = policy
        self.settings.set_value('preferences', 'texwerk_web_compile', policy)
        self._get_host_build().set_web_policy(policy, sync_remote=self.external_compile)
        self._notify_listeners()
        return True

    def get_pending_compile_requests(self):
        if self._host_build is None:
            return []
        return list(self._host_build.pending_requests)

    def approve_compile_requests(self):
        if self._host_build is not None:
            self._host_build.approve_requests()

    def dismiss_compile_requests(self):
        if self._host_build is not None:
            self._host_build.dismiss_requests()

    def _teardown_local_state(self):
        self._agent_chat_target = None
        self._agent_chat_seen_ids = set()
        agent_bridge = getattr(self, 'agent_bridge', None)
        self.agent_bridge = None
        if agent_bridge is not None:
            try:
                agent_bridge.stop()
            except Exception:
                pass
        if self._host_build is not None:
            self._host_build.shutdown()
            self._host_build = None
        if getattr(self, '_ai_sync', None) is not None:
            self._ai_sync.shutdown()
        self._ai_sync = AiAnnotationSync(self)
        self.external_compile = False
        self.control_token = None
        self.host_roles_supported = False
        self.collaborator_roles = {}
        self.remote_host_control = {}
        self._unwatch_all_document_filenames()
        self._detach_all_documents()
        self._last_preview_pdf_token = None
        self.cursor_overlays.shutdown()
        for code, callback in self._ws_handlers:
            try:
                self.workspace.disconnect(code, callback)
            except Exception:
                pass
        self._ws_handlers = []
        self._clear_comment_highlights()
        self.comment_threads = []
        self.comment_prompt_presets = []
        self.chat_messages = []
        self.open_comment_count = 0
        self.unread_chat_count = 0
        self.unread_mention_count = 0
        self._chat_read_marker = None
        self._chat_initial_loaded = False
        if self._bridge_pump_timeout is not None:
            GLib.Source.remove(self._bridge_pump_timeout)
            self._bridge_pump_timeout = None
        self.peers = []
        self.peers_stale = False
        self._stale_peers = []
        self._primary_peers = []
        self._primary_presence_active = False
        for channel in self._extra_channels.values():
            channel.peers = []
            channel.presence_active = False
            channel.synced = False
        self._compute_user_and_urls()

    # ---------- bridge 消息处理（主线程） ----------

    def _handle_bridge_message(self, msg):
        if self._stopping:
            return False
        mtype = msg.get('type')
        if mtype == 'status':
            status = msg.get('status')
            if status in ('connecting', 'connected', 'disconnected'):
                if self.state in ('connecting', 'active'):
                    self._set_state('connecting', msg.get('detail') or '')
            elif status == 'closed':
                bridge, server = self.bridge, self.server
                extra_bridges = self._take_extra_bridges()
                self.bridge = None
                self.server = None
                detail = msg.get('detail') or 'closed'
                self._teardown_local_state()
                self.base_url = None
                self.share_url = None

                def worker():
                    for extra_bridge in extra_bridges:
                        try:
                            extra_bridge.stop()
                        except Exception:
                            pass
                    self._stop_pair_sync(bridge, server)

                threading.Thread(target=worker, daemon=True).start()
                self._set_state('error', detail)
        elif mtype == 'hello':
            event = msg.get('event') or {}
            self.hello_event = event
            self.server_settings = event.get('settings') or {}
            if event.get('compile'):
                self.compile_info = event['compile']
            self._configure_main_file_async()
            if self.bridge is not None:
                self.bridge.send({'cmd': 'request_discuss'})
            self._notify_listeners()
        elif mtype == 'synced':
            first = self.state != 'active'
            # 先同步建好所有已打开文档的绑定并开启保护（_collab_managed / undo 重定向），
            # 再对外进入 active 状态，避免 UI 显示共享中但文档尚未受保护的空窗。
            self._attach_open_documents()
            self._schedule_cursor_report()
            if first and self.base_url:
                self.share_url = share_root_url(self.base_url)
            if self.external_compile:
                self._get_host_build().push_remote_policy()
                self._get_host_build().seed_existing_pdf()
                self._get_host_build().seed_extra_projects_pdfs()
            self._set_state('active')
            self._refresh_collaborator_roles()
            self._ai_sync.on_session_active()
        elif mtype == 'attached':
            self._on_attached(msg)
        elif mtype == 'attach_missing':
            self._upload_missing_file(msg.get('path'))
        elif mtype == 'text_edits':
            self._on_text_edits(msg)
        elif mtype == 'undo_state':
            self._apply_undo_state(msg)
        elif mtype == 'awareness':
            self._primary_peers = msg.get('peers') or []
            self._refresh_visible_peers()
        elif mtype == 'comments_changed':
            if self.bridge is not None:
                self.bridge.send({'cmd': 'request_discuss'})
        elif mtype == 'discuss':
            self._on_discuss(msg)
        elif mtype == 'ai_annotations':
            self._ai_sync.on_annotations_snapshot(msg)
        elif mtype == 'ai_command':
            self._ai_sync.on_command(msg)
        elif mtype == 'ai_publish_skipped':
            self._ai_sync.on_publish_skipped(msg)
        elif mtype == 'files_changed':
            for added in msg.get('added') or []:
                for document in self.workspace.open_documents:
                    if self.rel_path_for_filename(document.get_filename()) == added:
                        self._attach_document(document)
            for removed in msg.get('removed') or []:
                # 文件在浏览器端被删：不再绑到不存在的 Y.Text，但保留本地 buffer 交给用户。
                binding = self.bindings.pop(removed, None)
                if binding is not None:
                    self._unbind_document(binding, keep_dirty=True)
        elif mtype == 'barrier':
            if self._host_build is not None:
                self._host_build.handle_bridge_message(msg)
        elif mtype == 'event':
            self._on_server_event(msg.get('event') or {})
        return False

    def _handle_extra_bridge_message(self, channel, msg):
        if self._stopping:
            return False
        mtype = msg.get('type')
        if mtype == 'status':
            status = msg.get('status')
            if status == 'closed':
                self._handle_extra_bridge_exit(channel, msg.get('detail') or 'closed')
            elif status == 'disconnected' and channel.synced:
                # 该项目 ws 掉线：重连后要等一次 sync 才重推 awareness。
                channel.synced = False
                self._refresh_visible_peers()
            return False
        if mtype == 'synced':
            channel.synced = True
            self._attach_open_documents()
            for rel, binding in list(channel.bindings.items()):
                if (not binding.attached and channel.bridge is not None
                        and channel.bridge.is_running()):
                    channel.bridge.send({'cmd': 'attach', 'path': rel})
        elif mtype == 'attached':
            self._on_attached(msg, channel=channel)
        elif mtype == 'attach_missing':
            self._upload_missing_file(msg.get('path'), channel=channel)
        elif mtype == 'text_edits':
            self._on_text_edits(msg, channel=channel)
        elif mtype == 'undo_state':
            self._apply_undo_state(msg, channel=channel)
        elif mtype == 'awareness':
            channel.peers = msg.get('peers') or []
            self._refresh_visible_peers()
        elif mtype == 'files_changed':
            for added in msg.get('added') or []:
                for document in self.workspace.open_documents:
                    doc_channel, rel = self._channel_and_rel_for_filename(
                        document.get_filename())
                    if doc_channel is channel and rel == added:
                        self._attach_document(document)
            for removed in msg.get('removed') or []:
                binding = channel.bindings.pop(removed, None)
                if binding is not None:
                    self._unbind_document(binding, keep_dirty=True)
        elif mtype == 'barrier':
            if self._host_build is not None:
                self._host_build.handle_bridge_message(msg)
        elif mtype == 'event':
            self._on_server_event(msg.get('event') or {}, channel=channel)
        return False

    def _apply_undo_state(self, msg, channel=None):
        bindings = channel.bindings if channel is not None else self.bindings
        binding = bindings.get(msg.get('path'))
        if binding is None:
            return
        changed = (binding.can_undo != bool(msg.get('can_undo'))
                   or binding.can_redo != bool(msg.get('can_redo')))
        binding.can_undo = bool(msg.get('can_undo'))
        binding.can_redo = bool(msg.get('can_redo'))
        if changed:
            workspace_actions = getattr(self.workspace, 'actions', None)
            if workspace_actions is not None and hasattr(workspace_actions, 'update_actions'):
                try:
                    workspace_actions.update_actions()
                except Exception:
                    pass

    def _presence_synced(self):
        """所有活着的连接都完成了 sync：此刻收到的空 awareness 才是真实状态。"""
        if self.state != 'active':
            return False
        for channel in self._extra_channels.values():
            if channel.bridge is not None and not channel.synced:
                return False
        return True

    def refresh_awareness(self):
        '''向各 sidecar 立即索取一次 awareness 快照（不等待 debounce）。'''
        if self._stopping:
            return
        bridges = []
        if self.bridge is not None:
            bridges.append(self.bridge)
        for channel in list(self._extra_channels.values()):
            if channel.bridge is not None:
                bridges.append(channel.bridge)
        for bridge in bridges:
            try:
                bridge.send({'cmd': 'request_awareness'})
            except Exception:
                pass

    def _refresh_visible_peers(self):
        peers = []
        for raw in self._primary_peers:
            if isinstance(raw, dict):
                peer = dict(raw)
                peer['_project_id'] = self.project_id
                peers.append(peer)
        for channel in self._extra_channels.values():
            for raw in channel.peers:
                if isinstance(raw, dict):
                    peer = dict(raw)
                    peer['_project_id'] = channel.project_id
                    peers.append(peer)
        if peers:
            self.peers = peers
            self.peers_stale = False
            self._stale_peers = [dict(peer) for peer in peers]
        elif self._stale_peers and not self._presence_synced():
            # 断线时 sidecar 会清掉远端 awareness：保留掉线前的列表并标记为
            # 可能过期，重连收到新快照后再恢复；从未连上过则仍显示等待提示。
            self.peers = [dict(peer) for peer in self._stale_peers]
            self.peers_stale = True
        else:
            self.peers = []
            self.peers_stale = False
            self._stale_peers = []
        try:
            # 断线快照只用于成员列表展示，不给编辑器画过期的远端光标。
            self.cursor_overlays.update(self._managed_doc_map(), peers)
        except Exception:
            traceback.print_exc()
        self._notify_listeners()

    def _configure_main_file_async(self):
        rel = self._active_main_rel
        if not rel:
            try:
                doc = (self.workspace.get_root_or_active_latex_document()
                       or self.workspace.get_active_document())
                rel = self.rel_path_for_filename(doc.get_filename() if doc else None)
            except Exception:
                rel = None
        if not rel or not rel.endswith('.tex') or not self.base_url:
            return

        def worker():
            try:
                api_request(self.base_url, self.project_id, 'POST', '/api/settings',
                            user_name=self.user_name, body={'mainFile': rel}, timeout=10)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    # ---------- 文档绑定 ----------

    @staticmethod
    def _rel_path_in_root(filename, root_dir):
        if not filename or not root_dir:
            return None
        real = os.path.realpath(filename)
        root = os.path.realpath(root_dir)
        if real != root and not real.startswith(root.rstrip(os.sep) + os.sep):
            return None
        if real == root:
            return None
        rel = os.path.relpath(real, root).replace(os.sep, '/')
        parts = rel.split('/')
        if not parts or parts[0] in ('.git', '.texwerk'):
            return None
        if parts[-1].startswith('.texwerk-tmp-'):
            return None
        return rel

    def rel_path_for_filename(self, filename):
        return self._rel_path_in_root(filename, self.root_dir)

    def _channel_and_rel_for_filename(self, filename):
        '''返回 (channel, rel_path)：channel=None 表示主项目；都不匹配返回 (None, None)。'''
        rel = self.rel_path_for_filename(filename)
        if rel is not None:
            return None, rel
        if not filename:
            return None, None
        real = os.path.realpath(filename)
        for channel in self._extra_channels.values():
            root = channel.root_dir
            if real != root and not real.startswith(root.rstrip(os.sep) + os.sep):
                continue
            rel = self._rel_path_in_root(real, root)
            return (channel, rel) if rel is not None else (None, None)
        return None, None

    def is_filename_in_shared_scope(self, filename):
        channel, rel = self._channel_and_rel_for_filename(filename)
        if rel is not None:
            return True
        if channel is not None:
            return True
        if not filename:
            return False
        real = os.path.realpath(filename)
        for _pid, path in (self.shared_projects or []):
            root = os.path.realpath(os.path.expanduser(path))
            if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
                return True
        return False

    def get_project_id_for_filename(self, filename):
        channel, rel = self._channel_and_rel_for_filename(filename)
        if rel is not None:
            return channel.project_id if channel is not None else self.project_id
        return None

    def get_project_bridge(self, project_id):
        if not project_id or project_id == self.project_id:
            return self.bridge
        channel = self._extra_channels.get(project_id)
        return channel.bridge if channel is not None else None

    def get_extra_channel(self, project_id):
        return self._extra_channels.get(project_id)

    def iter_bindings(self):
        for binding in self.bindings.values():
            yield binding
        for channel in self._extra_channels.values():
            for binding in channel.bindings.values():
                yield binding

    def is_document_managed(self, document):
        binding = self.get_binding_for_document(document)
        return bool(binding is not None and getattr(document, '_collab_managed', False)
                    and self.state in ('active', 'connecting'))

    def handles_document(self, document):
        return self.get_binding_for_document(document) is not None

    def can_undo(self, document):
        binding = self.get_binding_for_document(document)
        return bool(binding and binding.can_undo)

    def can_redo(self, document):
        binding = self.get_binding_for_document(document)
        return bool(binding and binding.can_redo)

    def get_binding_for_document(self, document):
        if document is None:
            return None
        for binding in self.bindings.values():
            if binding.document is document:
                return binding
        for channel in self._extra_channels.values():
            for binding in channel.bindings.values():
                if binding.document is document:
                    return binding
        rel = self.rel_path_for_filename(getattr(document, 'filename', None))
        if rel is not None:
            return self.bindings.get(rel)
        return None

    def _managed_doc_map(self):
        result = {}
        for binding in self.bindings.values():
            if binding.attached:
                result[binding.document] = binding.rel_path
        for channel in self._extra_channels.values():
            for binding in channel.bindings.values():
                if binding.attached:
                    result[binding.document] = (channel.project_id, binding.rel_path)
        return result

    def _attach_open_documents(self):
        for document in list(self.workspace.open_documents):
            self._attach_document(document)

    def _attach_document(self, document):
        # 未命名文档此时没有路径，先监听 filename_change：用户保存进共享目录后
        # 立即补绑，而不只是为已打开的有名文件建立绑定。
        self._watch_document_filename(document)
        filename = document.get_filename()
        channel, rel = self._channel_and_rel_for_filename(filename)
        if rel is None or filename is None:
            return
        bindings = channel.bindings if channel is not None else self.bindings
        bridge = channel.bridge if channel is not None else self.bridge
        if rel in bindings:
            binding = bindings[rel]
            if (not binding.attached and bridge is not None
                    and (channel is None or channel.synced)):
                bridge.send({'cmd': 'attach', 'path': rel})
            return
        if not is_shareable_text_file(filename):
            return
        binding = _DocBinding(document, rel, channel=channel)
        binding.shadow_text = document.get_all_text() or ''
        bindings[rel] = binding
        self._enable_managed_doc(binding)
        if channel is None:
            self._ai_sync.attach_binding(binding)
        if bridge is not None and (channel is None or channel.synced):
            bridge.send({'cmd': 'attach', 'path': rel})

    def _upload_missing_file(self, rel, channel=None):
        if not rel:
            return
        bindings = channel.bindings if channel is not None else self.bindings
        binding = bindings.get(rel)
        if binding is None or binding.uploading or not self.base_url:
            return
        binding.uploading = True
        root_dir = channel.root_dir if channel is not None else self.root_dir
        project_id = channel.project_id if channel is not None else self.project_id
        abs_path = os.path.join(root_dir, rel)
        try:
            with open(abs_path, 'rb') as handle:
                data = handle.read()
        except OSError:
            binding.uploading = False
            return

        def worker():
            try:
                api_request(self.base_url, project_id, 'PUT', '/api/file',
                            user_name=self.user_name, query={'path': rel},
                            body=data, timeout=30)
            except Exception as error:
                GLib.idle_add(self._on_upload_error, rel, str(error), channel)
                return
            GLib.idle_add(self._on_upload_done, rel, channel)

        threading.Thread(target=worker, daemon=True).start()

    def _on_upload_error(self, rel, detail, channel=None):
        bindings = channel.bindings if channel is not None else self.bindings
        binding = bindings.get(rel)
        if binding is not None:
            binding.uploading = False
        toast.show(_('Could not add file to the shared session: {reason}').format(reason=detail), timeout=5)
        return False

    def _on_upload_done(self, rel, channel=None):
        bindings = channel.bindings if channel is not None else self.bindings
        bridge = channel.bridge if channel is not None else self.bridge
        binding = bindings.get(rel)
        if binding is not None:
            binding.uploading = False
        if binding is not None and bridge is not None and self.state in ('active', 'connecting'):
            bridge.send({'cmd': 'attach', 'path': rel})
        return False

    def _on_attached(self, msg, channel=None):
        rel = msg.get('path')
        bindings = channel.bindings if channel is not None else self.bindings
        bridge = channel.bridge if channel is not None else self.bridge
        binding = bindings.get(rel)
        if binding is None:
            if bridge is not None:
                bridge.send({'cmd': 'detach', 'path': rel})
            return
        ytext_str = msg.get('text') or ''
        buf_text = binding.document.get_all_text() or ''
        binding.shadow_text = ytext_str
        binding.attached = True
        if ytext_str != buf_text:
            # 本地有内容（含未保存修改）时合并进 Y.Text；本地为空、远端非空时拉取远端。
            if buf_text:
                edits = offsets.compute_edits(ytext_str, buf_text)
                if edits and bridge is not None:
                    bridge.send({'cmd': 'local_batch', 'path': rel, 'edits': edits})
                binding.shadow_text = buf_text
            else:
                self._apply_edits_to_buffer(binding, [{'from': 0, 'to': 0, 'text': ytext_str}])
                binding.shadow_text = ytext_str
        self._schedule_baseline(binding.document)
        if channel is None:
            self._sync_comment_highlights()

    def _enable_managed_doc(self, binding):
        if binding.handlers:
            return
        document = binding.document
        buffer = document.source_buffer
        document._collab_managed = True
        document._collab_applying_remote = False
        if binding.undo_was_enabled is None:
            binding.undo_was_enabled = buffer.get_enable_undo()
        buffer.set_enable_undo(False)
        binding.handlers.append((
            buffer, buffer.connect('changed', self._on_buffer_changed, binding)))
        binding.handlers.append((
            buffer, buffer.connect('notify::cursor-position', self._on_cursor_signal, binding)))
        binding.handlers.append((
            buffer, buffer.connect('notify::selection-bound', self._on_cursor_signal, binding)))
        controller = getattr(document, 'controller', None)
        if controller is not None:
            timeout_id = getattr(controller, '_auto_reload_timeout_id', None)
            if timeout_id is not None:
                try:
                    GLib.Source.remove(timeout_id)
                except Exception:
                    pass
                controller._auto_reload_timeout_id = None
            controller.changed_on_disk_dialog_shown_after_last_change = False
        document.update_save_date()

    def _unbind_document(self, binding, keep_dirty=False):
        document = binding.document
        self._ai_sync.detach_binding(binding)
        for obj, hid in binding.handlers:
            try:
                obj.disconnect(hid)
            except Exception:
                pass
        binding.handlers = []
        for timeout_attr in ('baseline_timeout', 'cursor_timeout'):
            tid = getattr(binding, timeout_attr)
            if tid is not None:
                try:
                    GLib.Source.remove(tid)
                except Exception:
                    pass
                setattr(binding, timeout_attr, None)
        self._clear_comment_highlight_for_buffer(document.source_buffer)
        channel = getattr(binding, 'channel', None)
        bindings = channel.bindings if channel is not None else self.bindings
        bridge = channel.bridge if channel is not None else self.bridge
        if bindings.get(binding.rel_path) is binding:
            bindings.pop(binding.rel_path, None)
            if bridge is not None and bridge.is_running():
                bridge.send({'cmd': 'detach', 'path': binding.rel_path})
        try:
            document._collab_managed = False
            document._collab_applying_remote = False
            if binding.undo_was_enabled is not None:
                document.source_buffer.set_enable_undo(binding.undo_was_enabled)
            document.update_save_date()
            if not keep_dirty:
                document.capture_disk_signature()
        except Exception:
            pass

    def _detach_all_documents(self):
        for channel in self._extra_channels.values():
            for binding in list(channel.bindings.values()):
                self._unbind_document(binding, keep_dirty=False)
            channel.bindings = {}
        for binding in list(self.bindings.values()):
            self._unbind_document(binding, keep_dirty=False)
        self.bindings = {}
        self.peers = []
        self.peers_stale = False
        self._stale_peers = []
        self._primary_peers = []
        for channel in self._extra_channels.values():
            channel.peers = []

    def _watch_document_filename(self, document):
        if document is None:
            return
        if any(watched is document for watched, _cb in self._filename_watchers):
            return
        connect = getattr(document, 'connect', None)
        if not callable(connect):
            return
        callback = self._on_document_filename_changed
        try:
            connect('filename_change', callback)
        except Exception:
            return
        self._filename_watchers.append((document, callback))

    def _unwatch_document_filename(self, document):
        remaining = []
        for watched, callback in self._filename_watchers:
            if watched is document:
                try:
                    watched.disconnect('filename_change', callback)
                except Exception:
                    pass
            else:
                remaining.append((watched, callback))
        self._filename_watchers = remaining

    def _unwatch_all_document_filenames(self):
        for document, callback in self._filename_watchers:
            try:
                document.disconnect('filename_change', callback)
            except Exception:
                pass
        self._filename_watchers = []

    def _on_document_filename_changed(self, document, filename=None):
        # 只在协作状态监听；文档被另存为/首次保存后重新计算绑定。
        if self._stopping or self.state not in ('active', 'connecting'):
            return
        old_binding = self.get_binding_for_document(document)
        new_channel, new_rel = self._channel_and_rel_for_filename(document.get_filename())
        if old_binding is not None:
            old_channel = getattr(old_binding, 'channel', None)
            if old_binding.rel_path == new_rel and old_channel is new_channel:
                return
            self._unbind_document(old_binding, keep_dirty=False)
        new_bindings = (new_channel.bindings if new_channel is not None
                        else self.bindings)
        if new_rel is not None and new_rel not in new_bindings:
            self._attach_document(document)

    def _on_workspace_new_document(self, workspace, document=None):
        if document is not None:
            if self.state in ('starting', 'connecting', 'active'):
                self._watch_document_filename(document)
            if self.state in ('active', 'connecting'):
                self._attach_document(document)
        return False

    def _on_workspace_document_removed(self, workspace, document=None):
        self._unwatch_document_filename(document)
        binding = self.get_binding_for_document(document)
        if binding is not None:
            self._unbind_document(binding, keep_dirty=False)
        self._schedule_cursor_report()
        return False

    def _on_workspace_active_changed(self, workspace, document=None):
        self._schedule_cursor_report()
        return False

    # ---------- 本地 ↔ 远端增量 ----------

    def _drain_channel_pending(self, channel):
        bridge = channel.bridge if channel is not None else self.bridge
        if bridge is None:
            return
        if channel is None:
            bridge.drain_pending(self._handle_bridge_message)
        else:
            bridge.drain_pending(
                lambda msg, ch=channel: self._handle_extra_bridge_message(ch, msg))

    def _on_buffer_changed(self, buffer, binding):
        channel = getattr(binding, 'channel', None)
        bindings = channel.bindings if channel is not None else self.bindings
        bridge = channel.bridge if channel is not None else self.bridge
        if (self._stopping or bindings.get(binding.rel_path) is not binding
                or not binding.attached or bridge is None):
            return
        document = binding.document
        if (getattr(document, '_collab_applying_remote', False)
                or getattr(document, '_loading_from_disk', False)
                or getattr(document, '_is_shutdown', False)):
            return
        # 先处理 sidecar 已经发来的远端增量（buffer 当前已完成本地插入/删除，
        # 此时改 buffer 不会再破坏 GTK 尚未执行的插入迭代器），再算本地增量。
        self._drain_channel_pending(channel)
        new_text = document.get_all_text()
        diff = offsets.diff_single_span(binding.shadow_text, new_text)
        if diff is None:
            return
        binding.shadow_text = new_text
        bridge.send({
            'cmd': 'local_replace',
            'path': binding.rel_path,
            'from': diff['from'],
            'to': diff['to'],
            'text': diff['text'],
        })
        self._schedule_baseline(document)
        self._notify_collab_auto_build(document)
        if channel is None:
            self._ai_sync.on_buffer_changed(binding)

    def _on_text_edits(self, msg, channel=None):
        bindings = channel.bindings if channel is not None else self.bindings
        binding = bindings.get(msg.get('path'))
        if binding is None or not binding.attached:
            return
        edits = msg.get('edits') or []
        if not edits:
            return
        binding.shadow_text = offsets.apply_edits(binding.shadow_text, edits)
        self._apply_edits_to_buffer(binding, edits)
        self._schedule_baseline(binding.document)
        self._notify_collab_auto_build(binding.document)

    def _apply_edits_to_buffer(self, binding, edits):
        document = binding.document
        buffer = document.source_buffer
        document._collab_applying_remote = True
        try:
            for edit in sorted(edits, key=lambda item: item['from'], reverse=True):
                count = buffer.get_char_count()
                start = min(max(0, edit['from']), count)
                end = min(max(start, edit['to']), count)
                it_start = buffer.get_iter_at_offset(start)
                it_end = buffer.get_iter_at_offset(end)
                buffer.delete(it_start, it_end)
                text = edit.get('text') or ''
                if text:
                    it_insert = buffer.get_iter_at_offset(start)
                    buffer.insert(it_insert, text)
        except Exception:
            pass
        finally:
            document._collab_applying_remote = False

    def _schedule_baseline(self, document):
        binding = self.get_binding_for_document(document)
        if binding is None:
            return
        if binding.baseline_timeout is not None:
            GLib.Source.remove(binding.baseline_timeout)
        binding.baseline_attempts = 0
        binding.baseline_timeout = GLib.timeout_add(700, self._sync_disk_baseline, binding)

    def _sync_disk_baseline(self, target):
        if isinstance(target, str):
            binding = self.bindings.get(target)
        else:
            binding = target
        if binding is None or self._stopping:
            return False
        binding.baseline_timeout = None
        document = binding.document
        filename = document.get_filename()
        if not filename or document._is_shutdown:
            return False
        buffer = document.source_buffer
        buf_text = document.get_all_text()
        disk_matches = False
        try:
            with open(filename, 'rb') as handle:
                disk_text = handle.read().decode('utf-8')
            disk_matches = (disk_text == buf_text)
        except (OSError, UnicodeDecodeError):
            disk_matches = False
        if disk_matches:
            buffer.set_modified(False)
            document.update_save_date()
            document.capture_disk_signature()
            controller = getattr(document, 'controller', None)
            if controller is not None:
                controller.changed_on_disk_dialog_shown_after_last_change = False
                controller.deleted_on_disk_dialog_shown_after_last_save = False
            return False
        binding.baseline_attempts += 1
        document.update_save_date()
        if binding.baseline_attempts < 10:
            binding.baseline_timeout = GLib.timeout_add(400, self._sync_disk_baseline, binding)
        return False

    # ---------- 撤销 / 重做 / 编译 / 光标 ----------

    def undo(self, document):
        binding = self.get_binding_for_document(document)
        if binding is not None:
            channel = getattr(binding, 'channel', None)
            bridge = channel.bridge if channel is not None else self.bridge
            if bridge is not None:
                self._drain_channel_pending(channel)
                bridge.send({'cmd': 'undo', 'path': binding.rel_path})

    def redo(self, document):
        binding = self.get_binding_for_document(document)
        if binding is not None:
            channel = getattr(binding, 'channel', None)
            bridge = channel.bridge if channel is not None else self.bridge
            if bridge is not None:
                self._drain_channel_pending(channel)
                bridge.send({'cmd': 'redo', 'path': binding.rel_path})

    def flush_document(self, document):
        binding = self.get_binding_for_document(document)
        if binding is None:
            return
        channel = getattr(binding, 'channel', None)
        bridge = channel.bridge if channel is not None else self.bridge
        if bridge is None:
            return
        self._drain_channel_pending(channel)
        diff = offsets.diff_single_span(binding.shadow_text, document.get_all_text())
        if diff is not None:
            bridge.send({
                'cmd': 'local_replace', 'path': binding.rel_path,
                'from': diff['from'], 'to': diff['to'], 'text': diff['text'],
            })
            binding.shadow_text = document.get_all_text()

    def save(self, document):
        '''协作模式下保存等价于让服务端强制落盘并触发一次编译。'''
        self.flush_document(document)
        self.compile()

    def compile(self):
        if self.external_compile:
            if self._stopping or self.state not in ('active', 'connecting'):
                return False
            return self._get_host_build().request_compile(is_auto=False)
        if not self.base_url or self.state not in ('active', 'connecting'):
            return False
        base_url = self.base_url
        user_name = self.user_name
        project_id = self.project_id
        doc = self.workspace.get_active_document()
        for candidate in (doc, self.workspace.get_root_or_active_latex_document()):
            if candidate is not None:
                self.flush_document(candidate)

        def worker():
            try:
                api_request(base_url, project_id, 'POST', '/api/compile',
                            user_name=user_name, timeout=20)
            except Exception as error:
                GLib.idle_add(self._on_compile_request_error, str(error))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_compile_request_error(self, detail):
        if not self._stopping:
            toast.show(_('Shared compile request failed: {reason}').format(reason=detail), timeout=5)
        return False

    def _on_server_event(self, event, channel=None):
        etype = event.get('t')
        if channel is not None:
            if etype in ('compile_request', 'host_control') and self.external_compile:
                self._get_host_build().handle_server_event(
                    event, project_id=channel.project_id)
            return
        if etype == 'compile':
            compile_info = event.get('compile') or {}
            self.compile_info = compile_info
            self._notify_listeners()
            # 外部编译模式下本地 Poppler 已由原生 build_system 直接更新，
            # 避免又切到 .texwerk/build 下的副本导致二次加载或丢失影子 SyncTeX。
            if (not self.external_compile
                    and compile_info.get('state') == 'done'
                    and compile_info.get('hasPdf')):
                self._refresh_preview_pdf(compile_info)
        elif etype in ('compile_request', 'host_control') and self.external_compile:
            self._get_host_build().handle_server_event(event)
        elif etype == 'settings':
            self.server_settings = event.get('settings') or self.server_settings
        elif etype == 'renamed':
            target = event.get('to') or event.get('name')
            if target:
                self.project_id = clean_project_id(str(target).split('/')[-1])

    def _refresh_preview_pdf(self, compile_info):
        main_rel = compile_info.get('mainFile') or self.server_settings.get('mainFile') or ''
        if not main_rel or not self.root_dir:
            return
        stem = os.path.splitext(os.path.basename(main_rel))[0]
        pdf_path = os.path.join(self.root_dir, '.texwerk', 'build', stem + '.pdf')
        if not os.path.isfile(pdf_path):
            return
        target_doc = None
        try:
            target_doc = self.workspace.get_preview_target_document()
        except Exception:
            target_doc = None
        if target_doc is None:
            target_doc = self.workspace.get_root_or_active_buildable_document()
        preview = getattr(target_doc, 'preview', None) if target_doc is not None else None
        if preview is None:
            return
        try:
            st = os.stat(pdf_path)
            token = (pdf_path, st.st_mtime_ns, st.st_size)
            if token == self._last_preview_pdf_token:
                return
            self._last_preview_pdf_token = token
            preview.set_pdf_filename(pdf_path)
            preview.load_pdf(external_reload=True)
        except Exception:
            pass

    def _on_cursor_signal(self, buffer, pspec, binding):
        self._schedule_cursor_report()

    def _schedule_cursor_report(self):
        if self._cursor_report_pending:
            return
        self._cursor_report_pending = True
        GLib.timeout_add(60, self._send_cursor_report)

    def _send_cursor_report(self):
        self._cursor_report_pending = False
        if self._stopping or self.state not in ('active', 'connecting'):
            return False
        active = self.workspace.get_active_document()
        binding = self.get_binding_for_document(active) if active is not None else None
        active_channel = getattr(binding, 'channel', None) if binding is not None else None
        payload = {'cmd': 'awareness', 'path': None, 'head': None, 'anchor': None}
        if active is not None and binding is not None:
            buffer = active.source_buffer
            insert_it = buffer.get_iter_at_mark(buffer.get_insert())
            head = insert_it.get_offset()
            anchor = head
            if buffer.get_has_selection():
                anchor = buffer.get_iter_at_mark(buffer.get_selection_bound()).get_offset()
            payload = {
                'cmd': 'awareness', 'path': binding.rel_path,
                'head': head, 'anchor': anchor,
            }
        # 主项目
        if self.bridge is not None:
            if active_channel is None and payload['path'] is not None:
                self.bridge.send(payload)
                self._primary_presence_active = True
            elif self._primary_presence_active:
                self.bridge.send({'cmd': 'awareness', 'path': None, 'head': None, 'anchor': None})
                self._primary_presence_active = False
        for channel in list(self._extra_channels.values()):
            bridge = channel.bridge
            if bridge is None:
                continue
            if active_channel is channel and payload['path'] is not None:
                bridge.send(payload)
                channel.presence_active = True
            elif channel.presence_active:
                bridge.send({'cmd': 'awareness', 'path': None, 'head': None, 'anchor': None})
                channel.presence_active = False
        return False

    # ---------- 评论与聊天（实时同步自 sidecar 的 Y.Doc 快照） ----------

    def _on_discuss(self, msg):
        if self._stopping:
            return False
        prev_chat_ids = {m.get('id') for m in self.chat_messages}
        prev_msg_keys = set()
        for t in self.comment_threads:
            prev_msg_keys.update((t.get('id'), m.get('id')) for m in t.get('messages') or [])
        was_chat_loaded = self._chat_initial_loaded
        synced = self.state == 'active'

        threads = msg.get('comments') if isinstance(msg.get('comments'), list) else []
        chat = msg.get('chat') if isinstance(msg.get('chat'), list) else []
        self.comment_threads = threads
        if isinstance(msg.get('promptPresets'), list):
            self.comment_prompt_presets = [
                preset for preset in msg['promptPresets'] if isinstance(preset, dict)]
        self.chat_messages = chat[-2000:]
        self.open_comment_count = sum(1 for t in threads if not t.get('resolved'))

        if was_chat_loaded and self._agent_chat_target is not None:
            from setzer.collab.agent_mirror import relay_agent_chat_mentions
            relay_agent_chat_mentions(self, prev_chat_ids)

        if not self._chat_initial_loaded:
            # 同步完成前的快照不可信（hello 后立即 request_discuss 拿到的还是未同步的
            # Y.Doc，内容为空或停在上次连接），不能拿它当"已读过"基线，否则随后
            # 带全部历史评论的同步快照会把老评论当成新消息弹 toast。等进入 active
            # （sidecar 收到 sync step2）后的第一个快照再建立基线。
            if synced:
                self._chat_initial_loaded = True
                last = self.chat_messages[-1] if self.chat_messages else None
                self._chat_read_marker = (last.get('id'), last.get('ts', 0)) if last else None
                self.unread_chat_count = 0
                self.unread_mention_count = 0
        else:
            self._recompute_chat_unread()

        if synced and was_chat_loaded:
            self._notify_discuss_toasts(threads, prev_chat_ids, prev_msg_keys)
        self._sync_comment_highlights()
        self._notify_listeners()
        return False

    def _recompute_chat_unread(self):
        unread = 0
        mentions = 0
        idx = 0
        if self._chat_read_marker is not None:
            marker_id, marker_ts = self._chat_read_marker
            found_idx = None
            if marker_id:
                for i, m in enumerate(self.chat_messages):
                    if m.get('id') == marker_id:
                        found_idx = i
                        break
            if found_idx is not None:
                idx = found_idx + 1
            else:
                while (idx < len(self.chat_messages)
                       and self.chat_messages[idx].get('ts', 0) <= (marker_ts or 0)):
                    idx += 1
        my_name = (self.user_name or '').strip().lower()
        for m in self.chat_messages[idx:]:
            author = (m.get('author') or '').strip().lower()
            if my_name and author == my_name:
                continue
            unread += 1
            m_mentions = [str(x).lower() for x in (m.get('mentions') or [])]
            if my_name in m_mentions or 'all' in m_mentions or 'everyone' in m_mentions:
                mentions += 1
        self.unread_chat_count = unread
        self.unread_mention_count = mentions

    def mark_chat_read(self):
        last = self.chat_messages[-1] if self.chat_messages else None
        self._chat_read_marker = (last.get('id'), last.get('ts', 0)) if last else None
        if self.unread_chat_count or self.unread_mention_count:
            self.unread_chat_count = 0
            self.unread_mention_count = 0
            self._notify_listeners()

    def _is_viewing_discuss(self, tab):
        is_in_sidebar = getattr(self.workspace, 'is_collab_sidebar_tab_visible', None)
        if callable(is_in_sidebar) and is_in_sidebar(tab):
            return True
        is_open = getattr(self.workspace, 'is_collab_discuss_window_open', None)
        if not callable(is_open) or not is_open():
            return False
        win = getattr(self.workspace, 'collab_discuss_window', None)
        return win is not None and win.current_tab() == tab and win.is_active()

    def _notify_discuss_toasts(self, threads, prev_chat_ids, prev_msg_keys):
        opener = getattr(self.workspace, 'open_collab_discuss_window', None)
        if not callable(opener):
            return
        new_chat = [m for m in self.chat_messages
                    if m.get('id') not in prev_chat_ids
                    and (m.get('author') or '').strip().lower() != (self.user_name or '').strip().lower()]
        if new_chat and not self._is_viewing_discuss('chat'):
            m = new_chat[-1]
            preview = (m.get('text') or '').replace('\n', ' ')[:80]
            toast.show(
                '{author}: {preview}'.format(author=m.get('author') or '?', preview=preview),
                timeout=6, throttle_ms=8000, key='collab-chat-msg',
                button_label=_('Open'), on_button_clicked=lambda: opener('chat'))

        if not self._is_viewing_discuss('comments'):
            new_msgs = []
            for t in threads:
                for m in t.get('messages') or []:
                    if (t.get('id'), m.get('id')) not in prev_msg_keys:
                        if (m.get('author') or '').strip().lower() != (self.user_name or '').strip().lower():
                            new_msgs.append(m)
            if new_msgs:
                m = new_msgs[-1]
                preview = (m.get('text') or '').replace('\n', ' ')[:60]
                toast.show(
                    _('New comment from {author}: {preview}').format(
                        author=m.get('author') or '?', preview=preview),
                    timeout=6, throttle_ms=10000, key='collab-new-comment',
                    button_label=_('Open'), on_button_clicked=lambda: opener('comments'))

    # ---------- 评论 / 聊天写操作（走服务端 API，服务端写 Y.Doc 并广播） ----------

    def _post_discuss(self, api_path, body, error_context, on_success=None, on_error=None):
        if self._stopping or not self.base_url or not self.project_id:
            toast.show(_('Live collaboration is not active.'), timeout=4)
            return False
        base_url, project_id, user_name = self.base_url, self.project_id, self.user_name

        def worker():
            err = None
            try:
                api_request(base_url, project_id, 'POST', api_path,
                            user_name=user_name, body=body, timeout=15)
            except Exception as error:
                err = str(error)
            if err is not None:
                GLib.idle_add(self._on_post_error, error_context, err, on_error)
            else:
                if self.bridge is not None:
                    # 服务端已写 Y.Doc；立即请 sidecar 快照一次，随后 WS 帧到达还会再推一次。
                    self.bridge.send({'cmd': 'request_discuss'})
                if on_success is not None:
                    GLib.idle_add(self._run_post_success, on_success)
            return True

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_post_error(self, context, reason, on_error=None):
        if not self._stopping:
            toast.show('{ctx}: {reason}'.format(ctx=context, reason=reason)[:300], timeout=6)
            if on_error is not None:
                try:
                    on_error()
                except Exception:
                    pass
        return False

    def _run_post_success(self, callback):
        if not self._stopping:
            try:
                callback()
            except Exception:
                pass
        return False

    def create_comment(self, rel_path, from_off, to_off, text, line=None):
        text = (text or '').strip()
        if not text or not rel_path:
            return False
        body = {'op': 'create', 'path': rel_path, 'text': text}
        if from_off is not None and to_off is not None and to_off > from_off:
            # 服务端 ytext.toString().slice(from, to) 按 UTF-16 码元切字符串，
            # 本地码点偏移必须先换算，否则 emoji 等非 BMP 字符后范围错位。
            full_text = self._text_for_rel(rel_path)
            if full_text is not None:
                body['from'] = offsets.cp_to_utf16(full_text, int(from_off))
                body['to'] = offsets.cp_to_utf16(full_text, int(to_off))
            elif line is not None and int(line) > 0:
                body['line'] = int(line)
            else:
                return False
        elif line is not None and int(line) > 0:
            body['line'] = int(line)
        else:
            return False
        return self._post_discuss('/api/comments', body, _('Failed to post comment'))

    def get_active_selection_anchor(self):
        '''当前活动文档选区/光标所在行：(rel_path, from_cp, to_cp, line_1based, quote, doc) 或 None。'''
        active = self.workspace.get_active_document()
        if active is None or not active.get_filename():
            return None
        rel = self.rel_path_for_filename(active.get_filename())
        if rel is None:
            return None
        buffer = active.source_buffer
        insert_it = buffer.get_iter_at_mark(buffer.get_insert())
        if buffer.get_has_selection():
            sel_it = buffer.get_iter_at_mark(buffer.get_selection_bound())
            a = min(insert_it.get_offset(), sel_it.get_offset())
            b = max(insert_it.get_offset(), sel_it.get_offset())
        else:
            a = b = insert_it.get_offset()
        line_1 = insert_it.get_line() + 1
        text = active.get_all_text() or ''
        return (rel, a, b, line_1, text[a:b], active)

    def _text_for_rel(self, rel_path):
        binding = self.bindings.get(rel_path)
        if binding is not None:
            return binding.document.get_all_text() or ''
        for doc in getattr(self.workspace, 'open_documents', []) or []:
            try:
                if self.rel_path_for_filename(doc.get_filename()) == rel_path:
                    return doc.get_all_text() or ''
            except Exception:
                continue
        return None

    def reply_comment(self, thread_id, text):
        text = (text or '').strip()
        if not text or not thread_id:
            return False
        return self._post_discuss(
            '/api/comments', {'op': 'reply', 'id': thread_id, 'text': text},
            _('Failed to reply to comment'))

    def set_comment_resolved(self, thread_id, resolved):
        return self._post_discuss(
            '/api/comments',
            {'op': 'resolve' if resolved else 'reopen', 'id': thread_id},
            _('Failed to update comment'))

    def edit_comment_message(self, thread_id, message_id, text, on_success=None):
        text = (text or '').strip()
        if not text or not thread_id or not message_id:
            return False
        return self._post_discuss(
            '/api/comments',
            {'op': 'edit', 'id': thread_id, 'messageId': message_id, 'text': text},
            _('Failed to edit comment'), on_success=on_success)

    def delete_comment_message(self, thread_id, message_id, on_success=None):
        if not thread_id or not message_id:
            return False
        return self._post_discuss(
            '/api/comments',
            {'op': 'delete', 'id': thread_id, 'messageId': message_id},
            _('Failed to delete comment'), on_success=on_success)

    def send_chat_message(self, text, ref=None, mentions=None):
        text = (text or '').strip()
        if not text:
            return False
        body = {'text': text}
        if isinstance(ref, dict) and ref:
            body['ref'] = ref
        if mentions:
            body['mentions'] = list(mentions)
        return self._post_discuss('/api/chat', body, _('Failed to send chat message'))

    def recall_chat_message(self, message_id):
        if not message_id:
            return False
        return self._post_discuss(
            '/api/chat', {'op': 'delete', 'id': message_id},
            _('Failed to recall message'))

    # ---------- 评论提示词预设（项目共享，Y.Doc commentPrompts 映射） ----------

    def create_prompt_preset(self, name, template, on_success=None, on_error=None):
        name = (name or '').strip()
        template = (template or '').strip()
        if not name or not template:
            return False
        return self._post_discuss(
            '/api/prompt-presets',
            {'op': 'create', 'name': name, 'template': template},
            _('Failed to save prompt preset'), on_success=on_success, on_error=on_error)

    def update_prompt_preset(self, preset_id, template=None, name=None, on_success=None):
        if not preset_id:
            return False
        body = {'op': 'update', 'id': preset_id}
        if name is not None:
            clean_name = (name or '').strip()
            if not clean_name:
                return False
            body['name'] = clean_name
        if template is not None:
            clean_template = (template or '').strip()
            if not clean_template:
                return False
            body['template'] = clean_template
        return self._post_discuss(
            '/api/prompt-presets', body,
            _('Failed to update prompt preset'), on_success=on_success)

    def delete_prompt_preset(self, preset_id, on_success=None):
        if not preset_id:
            return False
        return self._post_discuss(
            '/api/prompt-presets', {'op': 'delete', 'id': preset_id},
            _('Failed to delete prompt preset'), on_success=on_success)

    def create_ai_annotations_from_comments(self, threads, template):
        '''为选中的评论线程各创建一条本地 AI 批注（未发送）。

        返回 (entries, skipped)，entries 为 [(document, annotation), ...]；
        批注会经 AiAnnotationSync 自动发布到 WebUI，也可交给
        send_ai_annotations() 立即派发给宿主 AI。
        '''
        from setzer.collab.comment_prompts import render_comment_prompt

        entries = []
        skipped = []
        root_real = os.path.realpath(self.root_dir) if self.root_dir else ''
        for thread in threads or []:
            rel = thread.get('path') or ''
            from_cp = thread.get('from')
            to_cp = thread.get('to')
            if (not rel or from_cp is None or to_cp is None
                    or int(to_cp) <= int(from_cp)):
                skipped.append(thread)
                continue
            abs_path = os.path.realpath(os.path.join(root_real, rel))
            if (not root_real or not _path_is_within(abs_path, root_real)
                    or not os.path.isfile(abs_path)):
                skipped.append(thread)
                continue
            document = self.workspace.get_document_by_filename(abs_path)
            if document is None:
                try:
                    document = self.workspace.open_document_by_filename(abs_path)
                except Exception:
                    document = None
            if document is None or getattr(document, 'source_buffer', None) is None:
                skipped.append(thread)
                continue
            if getattr(document, '_loading_from_disk', False):
                skipped.append(thread)
                continue
            buffer_end = document.source_buffer.get_end_iter().get_offset()
            start = int(from_cp)
            end = int(to_cp)
            if start < 0 or end > buffer_end:
                skipped.append(thread)
                continue
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                skipped.append(thread)
                continue
            comment = render_comment_prompt(template, self.project_id, [thread])
            annotation = model.add_at_range(start, end, comment=comment, preset=None)
            if annotation is None:
                skipped.append(thread)
                continue
            entries.append((document, annotation))
        return entries, skipped

    def send_ai_annotations(self, entries, on_sent=None):
        '''把本地创建的 AI 批注交给宿主 AI 派发；返回 (ok, message)。'''
        if self._ai_sync is None:
            return False, _('Live collaboration is not active.')
        return self._ai_sync.send_local_annotations(entries, on_sent=on_sent)

    # ---------- 编辑器内未关闭评论范围高亮（只加 tag，不改文本、不进 Y.Text） ----------

    def _comment_tag_rgba(self):
        from gi.repository import Gdk
        from setzer.app.color_manager import ColorManager
        if ColorManager.main_window is not None:
            return ColorManager.get_ui_color_copy('warning_color', 0.18)
        rgba = Gdk.RGBA()
        rgba.parse('#e5a50a')
        rgba.alpha = 0.18
        return rgba

    def _clear_comment_highlight_for_buffer(self, buffer):
        entry = self._highlight_buffers.pop(id(buffer), None)
        if entry is None:
            return
        tag, ranges = entry[1], entry[2]
        try:
            char_count = buffer.get_char_count()
            for a, b in ranges:
                if b > a and a < char_count:
                    buffer.remove_tag(
                        tag, buffer.get_iter_at_offset(a),
                        buffer.get_iter_at_offset(min(b, char_count)))
        except Exception:
            pass

    def _clear_comment_highlights(self):
        for entry in list(self._highlight_buffers.values()):
            self._clear_comment_highlight_for_buffer(entry[0])
        self._highlight_buffers.clear()

    def _sync_comment_highlights(self):
        open_by_path = {}
        for t in self.comment_threads:
            if t.get('resolved') or t.get('from') is None or t.get('to') is None:
                continue
            if t.get('to') <= t.get('from'):
                continue
            open_by_path.setdefault(t.get('path'), []).append((t['from'], t['to']))

        active_ids = set()
        for rel, binding in list(self.bindings.items()):
            if not binding.attached:
                continue
            doc = binding.document
            if getattr(doc, '_is_shutdown', False):
                continue
            buffer = doc.source_buffer
            active_ids.add(id(buffer))
            entry = self._highlight_buffers.get(id(buffer))
            if entry is None:
                try:
                    tag = buffer.create_tag(None, background_rgba=self._comment_tag_rgba())
                except Exception:
                    continue
                entry = [buffer, tag, []]
                self._highlight_buffers[id(buffer)] = entry
            tag, old_ranges = entry[1], entry[2]
            try:
                char_count = buffer.get_char_count()
                for a, b in old_ranges:
                    if b > a and a < char_count:
                        buffer.remove_tag(
                            tag, buffer.get_iter_at_offset(a),
                            buffer.get_iter_at_offset(min(b, char_count)))
                new_ranges = []
                for a, b in open_by_path.get(rel, []):
                    a2, b2 = max(0, min(a, char_count)), max(0, min(b, char_count))
                    if b2 > a2:
                        buffer.apply_tag(tag, buffer.get_iter_at_offset(a2),
                                         buffer.get_iter_at_offset(b2))
                        new_ranges.append((a2, b2))
                entry[2] = new_ranges
            except Exception:
                pass

        for key in list(self._highlight_buffers.keys()):
            if key not in active_ids:
                entry = self._highlight_buffers.get(key)
                if entry is not None:
                    self._clear_comment_highlight_for_buffer(entry[0])

    # ---------- 宿主管理的协作者权限（按浏览器设备 ID） ----------

    def role_for_device(self, device_id):
        if not device_id:
            return 'edit'
        return 'view' if self.collaborator_roles.get(device_id) == 'view' else 'edit'

    def _apply_collaborator_roles(self, roles):
        if not isinstance(roles, dict):
            return
        self.collaborator_roles = {
            device: ('view' if role == 'view' else 'edit')
            for device, role in roles.items()
            if isinstance(device, str) and role in ('edit', 'view')
        }

    def _refresh_collaborator_roles(self):
        if not self.host_roles_supported or not self.base_url or not self.control_token:
            return False
        base_url, project_id, token = self.base_url, self.project_id, self.control_token

        def worker():
            try:
                data = api_request(base_url, project_id, 'GET', '/api/host/roles',
                                   token=token, timeout=10)
            except Exception as error:
                GLib.idle_add(self._on_roles_fetch_error, str(error))
                return
            GLib.idle_add(self._on_roles_fetched, data if isinstance(data, dict) else {})

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_roles_fetched(self, data):
        if self._stopping:
            return False
        self._apply_collaborator_roles(data.get('roles') if isinstance(data, dict) else None)
        self._notify_listeners()
        return False

    def _on_roles_fetch_error(self, detail):
        if self._stopping:
            return False
        if (detail or '').split(':', 1)[0] in ('http_403', 'http_404'):
            self.host_roles_supported = False
            self._notify_listeners()
        return False

    def set_collaborator_role(self, device_id, role):
        if role not in ('edit', 'view') or not isinstance(device_id, str) or not device_id:
            return False
        if (self._stopping or not self.host_roles_supported or not self.base_url
                or not self.control_token or self.state not in ('active', 'connecting')):
            toast.show(_('Live collaboration is not active.'), timeout=4)
            return False
        base_url, project_id, token = self.base_url, self.project_id, self.control_token

        def worker():
            try:
                data = api_request(base_url, project_id, 'PUT', '/api/host/roles',
                                   token=token, body={'device': device_id, 'role': role},
                                   timeout=15)
            except Exception as error:
                GLib.idle_add(self._on_role_update_error, str(error))
                return
            GLib.idle_add(self._on_role_updated, data if isinstance(data, dict) else {})

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_role_updated(self, data):
        if self._stopping:
            return False
        self._apply_collaborator_roles(data.get('roles') if isinstance(data, dict) else None)
        self._notify_listeners()
        return False

    def _on_role_update_error(self, reason):
        if not self._stopping:
            toast.show(_('Failed to update collaborator permission: {reason}').format(
                reason=reason)[:300], timeout=6)
            self._notify_listeners()
        return False

    def get_member_names(self):
        seen = []
        for peer in self.peers:
            name = (peer.get('name') or '').strip()
            if name and name not in seen:
                seen.append(name)
        return seen
