#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''Node sidecar 子进程的 JSON-lines 传输桥（不依赖 gi）。

- 读 stdout 的工作线程只做解析并放入 queue.Queue；业务回调可选触发，
  但应用状态到 GTK 的工作一律由会话层通过 GLib.idle_add 或 drain_pending
  在主线程执行。
- drain_pending() 在主线程处理本地按键前把已到达的远端增量清空，使本地
  编辑偏移尽量基于最新文本，避免回声与坐标错位。
'''

import collections
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time

from setzer.collab.server import clean_node_env, resolve_node_executable

DEFAULT_SIDECAR_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'texwerk_sidecar.mjs')


def sidecar_popen_kwargs():
    if sys.platform == 'win32':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        flags |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        return {'creationflags': flags}
    return {'start_new_session': True}


class SidecarBridge(object):
    '''管理单个 texwerk_sidecar.mjs 子进程。'''

    def __init__(self, texwerk_dir, node_path='', sidecar_path=None,
                 on_message=None, on_exit=None):
        self.texwerk_dir = texwerk_dir
        self.node_path = node_path or ''
        self.sidecar_path = sidecar_path or DEFAULT_SIDECAR_PATH
        self.on_message = on_message
        self.on_exit = on_exit
        self.process = None
        self.queue = queue.Queue()
        self._write_lock = threading.Lock()
        self._stopped = False
        self.stderr_tail = collections.deque(maxlen=80)
        self._stderr_thread = None
        self._reader_thread = None

    def start(self):
        if self.process is not None and self.process.poll() is None:
            return
        node_exe = resolve_node_executable(self.node_path)
        if not node_exe:
            raise RuntimeError('node_missing')
        if not os.path.isfile(self.sidecar_path):
            raise RuntimeError('sidecar_script_missing')
        self._stopped = False
        kw = sidecar_popen_kwargs()
        kw.update({
            'stdin': subprocess.PIPE,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.PIPE,
            'text': True,
            'encoding': 'utf-8',
            'errors': 'replace',
            'bufsize': 1,
            'env': clean_node_env(),
        })
        self.process = subprocess.Popen(
            [node_exe, self.sidecar_path, '--texwerk-dir', self.texwerk_dir],
            **kw)
        self._reader_thread = threading.Thread(
            target=self._read_stdout, daemon=True)
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, daemon=True)
        self._stderr_thread.start()

    def _read_stdout(self):
        proc = self.process
        try:
            for line in proc.stdout:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped)
                except ValueError:
                    continue
                self.queue.put(msg)
                if self.on_message is not None and not self._stopped:
                    try:
                        self.on_message(msg)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            code = proc.poll()
            if self.on_exit is not None and not self._stopped:
                try:
                    self.on_exit(code)
                except Exception:
                    pass

    def _read_stderr(self):
        proc = self.process
        try:
            for line in proc.stderr:
                self.stderr_tail.append(line.rstrip())
        except Exception:
            pass

    def send(self, cmd):
        with self._write_lock:
            proc = self.process
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return False
            try:
                proc.stdin.write(json.dumps(cmd, ensure_ascii=False) + '\n')
                proc.stdin.flush()
                return True
            except (BrokenPipeError, ValueError, OSError):
                return False

    def drain_pending(self, handler, max_items=2000):
        '''非阻塞排空队列中已到达的消息（供主线程在本地编辑前调用）。'''
        count = 0
        while count < max_items:
            try:
                msg = self.queue.get_nowait()
            except queue.Empty:
                break
            handler(msg)
            count += 1
        return count

    def stderr_summary(self):
        return '\n'.join(self.stderr_tail)[-1500:]

    def is_running(self):
        return self.process is not None and self.process.poll() is None

    def stop(self, timeout=2.5):
        if self._stopped and self.process is None:
            return
        self._stopped = True
        proc = self.process
        self.process = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                with self._write_lock:
                    if proc.stdin is not None:
                        proc.stdin.write('{"cmd": "close"}\n')
                        proc.stdin.flush()
            except Exception:
                pass
            deadline = time.monotonic() + min(1.2, timeout)
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.03)
        if proc.poll() is None:
            try:
                if sys.platform != 'win32':
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=max(0.5, timeout - 1.0))
            except Exception:
                try:
                    if sys.platform != 'win32':
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
