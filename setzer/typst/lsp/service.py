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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''Tinymist 语言服务进程：按项目根目录共享、引用计数。

一个 TinymistSession 对应一个 `tinymist lsp` 子进程。多个 Typst 文档
（主文件 + include）共用同一个 root 时共享会话；最后一个文档关闭后停止。
'''

import os

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import sandbox
from setzer.typst import toolchain
from setzer.typst.lsp import protocol
from setzer.typst.lsp.transport import LspTransport


class TinymistSession(object):

    def __init__(self, root_dir):
        self.root_dir = os.path.abspath(root_dir)
        self.transport = None
        self.ready = False
        self.available = False
        self.capabilities = dict()
        self.listeners = set()
        self._pending_requests = list()
        self._pending_notifications = list()
        self._refcount = 0
        self.change_kind = 'incremental'
        # 同一工程只允许一个 Tinymist 预览任务：多个任务会争抢 primary
        # 预览槽，先启动的那个从此收不到 jump 帧（正向同步静默失效）。
        self.preview_task_id = None

    # ---- 生命周期 --------------------------------------------------------

    def _executable(self):
        settings = ServiceLocator.get_settings()
        configured = ''
        if settings is not None:
            configured = settings.get_value('preferences', 'tinymist_executable') or ''
        return toolchain.resolve_executable(configured, 'tinymist')

    def start(self):
        if self.transport is not None:
            return True
        executable = self._executable()
        if not executable:
            self.available = False
            return False
        transport = LspTransport(on_notification=self._on_notification,
                                 on_request=self._on_request)
        transport.on_exit = lambda stopped=transport: self._on_transport_exit(stopped)
        try:
            # Flatpak 下 tinymist 在宿主上，须经 flatpak-spawn --host 启动。
            transport.start(sandbox.spawn_argv([executable, 'lsp']),
                            cwd=self.root_dir)
        except (OSError, ValueError):
            self.available = False
            return False
        self.transport = transport
        transport.send_request('initialize', self._initialize_params(),
                               self._on_initialize)
        return True

    def _initialize_params(self):
        capabilities = {
            'textDocument': {
                'synchronization': {'dynamicRegistration': False,
                                    'didSave': True},
                'completion': {
                    'completionItem': {
                        'snippetSupport': True,
                        'documentationFormat': ['plaintext', 'markdown'],
                    },
                },
                'hover': {'contentFormat': ['plaintext', 'markdown']},
                'definition': {},
            },
            'workspace': {'configuration': True, 'workspaceFolders': True},
            'window': {'showDocument': {'support': True}},
        }
        return {
            'processId': os.getpid(),
            'clientInfo': {'name': 'NeoSetzer'},
            'rootUri': protocol.path_to_uri(self.root_dir),
            'workspaceFolders': [{
                'uri': protocol.path_to_uri(self.root_dir),
                'name': os.path.basename(self.root_dir) or self.root_dir,
            }],
            'capabilities': capabilities,
        }

    def _on_initialize(self, result, error):
        if error is not None or not isinstance(result, dict):
            self.available = False
            return
        self.capabilities = result.get('capabilities') or {}
        sync = self.capabilities.get('textDocumentSync')
        if isinstance(sync, dict):
            change = sync.get('change', 2)
            self.change_kind = 'full' if change == 1 else 'incremental'
        elif isinstance(sync, int):
            self.change_kind = 'full' if sync == 1 else 'incremental'
        self.ready = True
        self.available = True
        transport = self.transport
        if transport is None:
            return
        transport.send_notification('initialized', {})
        transport.send_notification(
            'workspace/didChangeConfiguration',
            {'settings': {}})
        pending = list(self._pending_requests)
        self._pending_requests = list()
        for method, params, callback in pending:
            transport.send_request(method, params, callback)
        pending_notifications = list(self._pending_notifications)
        self._pending_notifications = list()
        for method, params in pending_notifications:
            transport.send_notification(method, params)

    def _on_transport_exit(self, transport=None):
        '''服务进程意外退出后不能继续宣称 ready，否则请求会被静默丢弃。'''
        if transport is not None and self.transport is not transport:
            # 旧进程的退出通知不能清掉后来重启的新会话状态。
            return
        if transport is not None:
            self.transport = None
        self.ready = False
        self.available = False
        self.capabilities = dict()

    def stop(self):
        if self.transport is not None:
            self.transport.stop()
        self.transport = None
        self._on_transport_exit()

    # ---- 文档与请求 ------------------------------------------------------

    def add_listener(self, listener):
        self.listeners.add(listener)

    def remove_listener(self, listener):
        self.listeners.discard(listener)

    def request(self, method, params, callback=None):
        if self.transport is None or not self.ready:
            if callback is not None:
                callback(None, {'message': 'language server not ready'})
            return
        self.transport.send_request(method, params, callback)

    def notify(self, method, params):
        if self.transport is not None and self.ready:
            self.transport.send_notification(method, params)
        elif self.transport is not None:
            # initialize 尚未完成：didOpen/didChange 不能丢，否则服务器永远
            # 不知道文档内容，诊断/补全全部静默失效。就绪后按顺序补发。
            self._pending_notifications.append((method, params))

    def execute_command(self, command, arguments, callback=None):
        self.request('workspace/executeCommand',
                     {'command': command, 'arguments': arguments}, callback)

    def start_preview_task(self, task_id, args, callback=None):
        '''启动预览任务；若本工程已有别的任务，先结束它。'''
        previous = self.preview_task_id
        self.preview_task_id = task_id
        if previous is not None and previous != task_id:
            self.execute_command('tinymist.doKillPreview', [previous],
                                 lambda result, error: None)
        self.execute_command('tinymist.doStartPreview', [args], callback)

    # ---- 服务端消息 ------------------------------------------------------

    def _on_notification(self, message):
        if message.get('method') == 'textDocument/publishDiagnostics':
            params = message.get('params') or {}
            if not isinstance(params, dict):
                return
            for listener in list(self.listeners):
                try:
                    listener.on_diagnostics(params)
                except Exception:
                    pass

    def _on_request(self, message, transport=None):
        if transport is None:
            transport = self.transport
        if transport is None:
            return
        method = message.get('method')
        request_id = message.get('id')
        params = message.get('params') or {}
        if not isinstance(params, dict):
            params = {}
        if method == 'workspace/configuration':
            items = params.get('items') or []
            if not isinstance(items, (list, tuple)):
                items = []
            transport.respond(request_id, result=[{} for _ in items])
        elif method in ('client/registerCapability', 'client/unregisterCapability',
                        'window/workDoneProgress/create'):
            transport.respond(request_id, result=None)
        elif method == 'workspace/applyEdit':
            transport.respond(request_id, result={'applied': False})
        elif method == 'window/showDocument':
            for listener in list(self.listeners):
                handler = getattr(listener, 'on_show_document', None)
                if handler is not None:
                    try:
                        handler(params)
                    except Exception:
                        pass
            transport.respond(request_id, result={'success': True})
        else:
            transport.respond(request_id, result=None)


class TinymistManager(object):
    '''按 root 目录共享会话的进程表。只在主线程使用。'''

    def __init__(self):
        self.sessions = dict()

    def acquire(self, root_dir):
        root_dir = os.path.abspath(root_dir)
        session = self.sessions.get(root_dir)
        if session is None:
            session = TinymistSession(root_dir)
            self.sessions[root_dir] = session
            session.start()
        session._refcount += 1
        return session

    def release(self, session):
        if session is None:
            return
        session._refcount -= 1
        if session._refcount > 0:
            return
        root = session.root_dir
        if self.sessions.get(root) is session:
            del self.sessions[root]
        session.stop()


manager = TinymistManager()
