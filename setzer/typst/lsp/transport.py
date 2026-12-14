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

'''LSP over stdio 传输层。

职责只有三件：按 Content-Length 收发 JSON-RPC、把响应/通知投递回主线程、
把 stderr 持续排空（不排空会让 tinymist 在日志量大时阻塞在写管道）。
所有 GTK 操作都由调用方在回调里做，本层不碰 widget。
'''

import subprocess
import threading

from gi.repository import GLib

from setzer.document.build_system.builder.builder_build import popen_no_window
from setzer.typst.lsp import protocol


class LspTransport(object):

    def __init__(self, on_notification=None, on_request=None, on_exit=None):
        self.process = None
        self.on_notification = on_notification
        self.on_request = on_request
        self.on_exit = on_exit
        self._next_id = 1
        self._pending = dict()
        self._lock = threading.Lock()
        self._closed = False
        self._reader = None
        self._stderr_reader = None
        self.stderr_tail = list()

    def start(self, argv, cwd=None, env=None):
        self.process = popen_no_window(
            argv, cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_reader.start()

    def is_alive(self):
        return self.process is not None and self.process.poll() is None

    # ---- 发送 ------------------------------------------------------------

    def send_request(self, method, params, callback=None):
        with self._lock:
            if self.process is None or self._closed:
                return None
            request_id = self._next_id
            self._next_id += 1
            if callback is not None:
                self._pending[request_id] = callback
        self._write({'jsonrpc': '2.0', 'id': request_id,
                     'method': method, 'params': params})
        return request_id

    def send_notification(self, method, params=None):
        message = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            message['params'] = params
        self._write(message)

    def respond(self, request_id, result=None, error=None):
        message = {'jsonrpc': '2.0', 'id': request_id}
        if error is not None:
            message['error'] = error
        else:
            message['result'] = result
        self._write(message)

    def _write(self, message):
        try:
            with self._lock:
                if self.process is None or self._closed:
                    return
                self.process.stdin.write(protocol.encode_message(message))
                self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            self._closed = True

    # ---- 读取 ------------------------------------------------------------

    def _read_loop(self):
        stream = self.process.stdout
        try:
            while not self._closed:
                length = None
                while True:
                    header = stream.readline()
                    if not header:
                        raise EOFError
                    header = header.decode('ascii', 'replace').strip()
                    if not header:
                        break
                    if header.lower().startswith('content-length:'):
                        try:
                            length = int(header.split(':', 1)[1].strip())
                        except ValueError:
                            length = None
                if length is None:
                    continue
                body = stream.read(length)
                if not body:
                    raise EOFError
                try:
                    import json
                    message = json.loads(body.decode('utf-8', 'replace'))
                except ValueError:
                    continue
                self._dispatch(message)
        except (EOFError, OSError, ValueError):
            pass
        finally:
            self._closed = True
            with self._lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for callback in pending:
                GLib.idle_add(callback, None, {'message': 'language server exited'})
            if self.on_exit is not None:
                GLib.idle_add(self.on_exit)

    def _dispatch(self, message):
        # JSON-RPC 消息可能是 null、数字或数组；不能让畸形消息终止读取线程。
        if not isinstance(message, dict):
            return
        if 'id' in message and ('result' in message or 'error' in message):
            request_id = message['id']
            if isinstance(request_id, (dict, list)):
                return
            with self._lock:
                callback = self._pending.pop(request_id, None)
            if callback is not None:
                GLib.idle_add(callback, message.get('result'), message.get('error'))
            return
        if 'id' in message and 'method' in message:
            if self.on_request is not None:
                # on_request 会打开文档、操作 GTK；读取线程只负责投递。
                # 捕获 transport，避免排队期间 stop() 清空 service.transport。
                GLib.idle_add(self.on_request, message, self)
            else:
                self.respond(message['id'], result=None)
            return
        if 'method' in message and self.on_notification is not None:
            GLib.idle_add(self.on_notification, message)

    def _drain_stderr(self):
        try:
            for line in self.process.stderr:
                text = line.decode('utf-8', 'replace').rstrip()
                self.stderr_tail.append(text)
                if len(self.stderr_tail) > 80:
                    del self.stderr_tail[:len(self.stderr_tail) - 80]
        except (OSError, ValueError):
            pass

    # ---- 停止 ------------------------------------------------------------

    def stop(self):
        if self.process is None:
            return
        try:
            self.send_request('shutdown', None)
            self.send_notification('exit')
        except Exception:
            pass
        self._closed = True
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
            except OSError:
                pass
        try:
            if self.process.stdout is not None:
                self.process.stdout.close()
            if self.process.stderr is not None:
                self.process.stderr.close()
        except (OSError, ValueError):
            pass
        self.process = None
