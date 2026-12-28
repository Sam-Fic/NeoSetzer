#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''供 WebUI「一键启动 Agent」调用的 NeoSetzer 本机回环桥。

只监听 ``127.0.0.1`` 的随机空闲端口，并校验启动时生成的随机 Bearer token。
TeXWerk 服务端持有 URL 与 token（由 bwrap ``--setenv`` 注入，不暴露给浏览器），
在收到浏览器带编辑权限的 ``/api/agent/launch`` 请求后转发到这里；这里切回 GTK
主线程，直接在原项目目录准备 ``tw`` 助手并复用 ``AgentSessions`` 拉起内置 CLI。
'''

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import gettext

from setzer.collab.agent_mirror import (
    collab_tool_available,
    launch_direct_collab_agent,
    resolve_collab_tool,
)
from gi.repository import GLib

_ = gettext.gettext

LAUNCH_WAIT_TIMEOUT_SEC = 55.0


def _resolve_shared_project(session, project):
    '''把请求里的 project id 映射到 (pid, 原目录)，仅允许主项目或 shared_projects。'''
    primary_pid = str(getattr(session, 'project_id', '') or '')
    primary_dir = getattr(session, 'root_dir', '') or ''
    pairs = [(primary_pid, primary_dir)]
    for pid, path in (getattr(session, 'shared_projects', None) or []):
        pair = (str(pid), path)
        if pair[0] and all(pair[0] != p[0] for p in pairs):
            pairs.append(pair)
    wanted = str(project or '') or primary_pid
    for pid, path in pairs:
        if pid == wanted and path:
            return pid, path
    return None


class CollabAgentBridge(object):
    '''一个 ``CollabSession`` 对应一个回环 HTTP 监听，随会话停止而关闭。'''

    def __init__(self, session):
        self.session = session
        self.token = secrets.token_hex(24)
        self.url = ''
        self._closed = False
        self._lock = threading.Lock()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, fmt, *args):
                pass

            def _send_json(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def _authorized(self):
                header = self.headers.get('Authorization') or ''
                if not header.startswith('Bearer '):
                    return False
                given = header[7:].encode('utf-8')
                expected = bridge.token.encode('utf-8')
                return hmac.compare_digest(given, expected)

            def do_GET(self):
                parsed = urlsplit(self.path or '')
                if parsed.path != '/status' or not self._authorized():
                    self._send_json(403 if not self._authorized() else 404, {'ok': False})
                    return
                qs = parse_qs(parsed.query or '')
                project = (qs.get('project') or [''])[0]
                resolved = _resolve_shared_project(bridge.session, project)
                if resolved is None:
                    self._send_json(404, {'ok': False, 'error': 'unknown project'})
                    return
                settings = getattr(bridge.session, 'settings', None)
                try:
                    tool = resolve_collab_tool(settings)
                    tool_name = (tool or {}).get('name') or ''
                    available = collab_tool_available(tool)
                except Exception:
                    tool_name, available = '', False
                self._send_json(200, {
                    'ok': True,
                    'project': resolved[0],
                    'tool': tool_name,
                    'tool_available': bool(available),
                    'policy': getattr(bridge.session, 'web_compile_policy', 'auto') or 'auto',
                    'chat_relay': True,
                    'label': 'NeoSetzer',
                })

            def do_POST(self):
                parsed = urlsplit(self.path or '')
                if not self._authorized():
                    self._send_json(403, {'ok': False, 'error': _('Unauthorized host request.')})
                    return
                is_sync_path = parsed.path.startswith('/synctex/')
                if parsed.path not in ('/launch', '/compile-request') and not is_sync_path:
                    self._send_json(404, {'ok': False})
                    return
                try:
                    length = int(self.headers.get('Content-Length') or '0')
                except ValueError:
                    length = 0
                max_bytes = 256 * 1024 if is_sync_path else 64 * 1024
                if length > max_bytes:
                    self._send_json(413, {'ok': False, 'error': 'payload too large'})
                    return
                try:
                    raw = self.rfile.read(max(0, length)) if length else b'{}'
                    body = json.loads(raw.decode('utf-8') or '{}')
                except Exception:
                    self._send_json(400, {'ok': False, 'error': 'invalid JSON body'})
                    return
                if is_sync_path:
                    if bridge._closed or getattr(bridge.session, 'state', None) not in ('active', 'connecting'):
                        self._send_json(503, {'ok': False, 'error': 'live sharing is not active'})
                        return
                    from setzer.collab import sync_bridge
                    status, payload = sync_bridge.handle_synctex_request(
                        bridge.session, parsed.path, body)
                    self._send_json(status, payload)
                    return
                if parsed.path == '/compile-request':
                    # 不阻塞 HTTP 线程等待完整编译：排到 GTK 主线程后立即确认收到。
                    project_id = str(body.get('project') or getattr(bridge.session, 'project_id', ''))
                    req = {
                        'id': str(body.get('id') or ''),
                        'by': str(body.get('by') or 'A collaborator'),
                        'clean': bool(body.get('clean')),
                    }
                    bridge._dispatch_compile_request(project_id, req)
                    self._send_json(200, {'ok': True})
                    return
                resolved = _resolve_shared_project(bridge.session, body.get('project'))
                if resolved is None:
                    self._send_json(400, {'ok': False, 'error': _('Project does not match this session.')})
                    return
                status, payload = bridge._launch_on_main_thread(
                    tool_name=body.get('tool') or None,
                    requested_by=body.get('requestedBy') or None,
                    target_dir=resolved[1],
                    target_project_id=resolved[0])
                self._send_json(status, payload)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._httpd.daemon_threads = True
        port = self._httpd.server_address[1]
        self.url = 'http://127.0.0.1:{}'.format(port)
        self._thread = threading.Thread(
            target=lambda: self._httpd.serve_forever(poll_interval=0.2), name='collab-agent-bridge', daemon=True)
        self._thread.start()

    def _launch_on_main_thread(self, tool_name=None, requested_by=None,
                               target_dir=None, target_project_id=None):
        session = self.session
        done = threading.Event()
        result = {}

        def finish(ok, message, info):
            result.update(ok=ok, message=message, info=info or {})
            done.set()

        def run():
            if self._closed or getattr(session, 'state', None) != 'active':
                finish(False, _('Live Sharing is not active right now.'), {})
                return False
            try:
                launch_direct_collab_agent(
                    session,
                    workspace=getattr(session, 'workspace', None),
                    tool_name=tool_name,
                    on_done=finish,
                    target_dir=target_dir,
                    target_project_id=target_project_id,
                )
            except Exception as error:
                finish(False, _('Failed to launch agent: {}').format(error), {})
            return False

        GLib.idle_add(run)
        if not done.wait(timeout=LAUNCH_WAIT_TIMEOUT_SEC):
            return 504, {'ok': False, 'error': _(
                'Timed out waiting for the agent to start (a confirmation dialog in NeoSetzer may still be open).')}
        info = result.get('info') or {}
        if result.get('ok'):
            msg = _('Agent ({}) started on the host in the project folder.').format(info.get('tool') or '')
            self._toast_on_main(_('{} started an agent from the browser.').format(requested_by) if requested_by
                               else _('Started an agent from the browser.'))
            return 200, {
                'ok': True,
                'tool': info.get('tool') or '',
                'folder': info.get('folder') or '',
                'chat_relay': bool(info.get('chat_relay')),
                'message': msg,
            }
        return 400, {'ok': False, 'error': result.get('message') or _('Could not launch the agent.')}

    def _dispatch_compile_request(self, project_id, req):
        session = self.session

        def run():
            if (self._closed
                    or getattr(session, 'state', None) not in ('active', 'connecting')
                    or not getattr(session, 'external_compile', False)):
                return False
            try:
                session._get_host_build().handle_remote_compile_request(project_id, req)
            except Exception:
                pass
            return False

        GLib.idle_add(run)

    def _toast_on_main(self, message):
        def show():
            try:
                from setzer.app.service_locator import ServiceLocator
                mw = ServiceLocator.get_main_window()
                overlay = getattr(mw, 'toast_overlay', None) if mw is not None else None
                if overlay is not None:
                    from gi.repository import Adw
                    overlay.add_toast(Adw.Toast.new(GLib.markup_escape_text(str(message), -1)))
            except Exception:
                pass
            return False
        GLib.idle_add(show)

    def stop(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
