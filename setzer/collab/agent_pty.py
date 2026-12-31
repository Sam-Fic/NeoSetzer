#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''外部终端 Agent 的轻量 PTY 会话桥（纯标准库，可被 ``/usr/bin/python3`` 直接执行）。

背景：外部终端模拟器（如 ptyxis）通过 D-Bus 守护进程持有 PTY master，第三方
进程既拿不到 master，也不一定能靠默认 PATH 找到用户装的 Agent CLI。

本模块分两个角色：
- ``--serve <sock> <cwd> -- <agent_argv...>``：在真正的 PTY（``pty.fork``）里
  拉起 Agent 交互式 TUI，并监听 0600 权限的 Unix socket。各 ``--attach`` 客户端
  收到的 PTY 输出实时转发；客户端发来的键入写入同一个 PTY master。
- ``--attach <sock>``：在外部终端窗口里运行，把本地终端置为 raw 模式并双向转发，
  同时同步窗口大小（SIGWINCH）。用户在窗口里看到和直接跑 CLI 完全一样的画面。

NeoSetzer 侧用 ``PtyAgentSession`` 管理 serve 进程，并通过连接同一个 socket
把 Chat 中的 ``@agent`` 消息以 bracketed paste + 回车的形式注入 Agent TUI。
'''

import builtins
import collections
import errno
import fcntl
import os
import pty
import selectors
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tty

FRAME_DATA = 1
FRAME_RESIZE = 2
FRAME_HELLO = 3
FRAME_QUERY = 4
FRAME_STATUS = 5
HEADER = struct.Struct('!BI')
SIZE_STRUCT = struct.Struct('!HH')
WINSIZE_IOCTL_STRUCT = struct.Struct('HHHH')  # 内核 struct winsize：原生字节序 4 个 short
MAX_FRAME = 16 * 1024 * 1024
_BOOT_SETTLE_SEC = 1.2
_INJECT_INTERVAL_SEC = 0.35


def _(s):
    '''本文件会被复制到 .texwerk 并由系统 python3 独立执行，仅用 builtins 取翻译。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


def _same_real_dir(a, b):
    if not a or not b:
        return False
    return os.path.realpath(a) == os.path.realpath(b)


def _format_prompt_for_cwd(prompt, cwd, session_cwd):
    if not cwd or not session_cwd or _same_real_dir(cwd, session_cwd):
        return str(prompt or '')
    return (
        '[Working directory for this task: {cwd} — this shared session was started in '
        '{session_cwd}. Run shell commands for this task inside {cwd} (for example '
        '`cd {cwd} && …`) and use paths under {cwd} for file edits.]\n\n'
    ).format(cwd=cwd, session_cwd=session_cwd) + str(prompt or '')


def pack_frame(frame_type, payload=b''):
    return HEADER.pack(frame_type, len(payload)) + payload


def _set_winsize(fd, rows, cols):
    rows = max(1, min(int(rows) or 24, 500))
    cols = max(1, min(int(cols) or 80, 1000))
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, WINSIZE_IOCTL_STRUCT.pack(rows, cols, 0, 0))
    except OSError:
        pass


def _write_fd(fd, data):
    view = memoryview(data)
    while view:
        try:
            n = os.write(fd, view)
            view = view[n:]
        except OSError as exc:
            if exc.errno == errno.EINTR:
                continue
            if exc.errno == errno.EAGAIN:
                select_write(fd)
                continue
            raise


def select_write(fd):
    import select
    select.select([], [fd], [], 1.0)


def serve_forever(sock_path, cwd, child_argv):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if os.path.exists(sock_path):
        try:
            os.unlink(sock_path)
        except OSError:
            pass
    srv.bind(sock_path)
    os.chmod(sock_path, 0o600)
    srv.listen(16)
    srv.setblocking(False)

    env = dict(os.environ)
    pid, master_fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execvpe(child_argv[0], child_argv, env)
        except BaseException:
            os._exit(127)

    os.set_blocking(master_fd, False)
    _set_winsize(master_fd, 24, 80)

    sel = selectors.DefaultSelector()
    sel.register(srv, selectors.EVENT_READ, 'listen')
    sel.register(master_fd, selectors.EVENT_READ, 'master')
    clients = {}  # socket -> {'in', 'out', 'out_on', 'attach'}
    history = bytearray()  # 首屏/重连回放：TUI 常在客户端连上前先输出初始画面
    stopping = {'flag': False}

    def request_stop(*_args):
        stopping['flag'] = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    def drop_client(conn):
        clients.pop(conn, None)
        try:
            sel.unregister(conn)
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass

    def write_master(data):
        try:
            _write_fd(master_fd, data)
        except OSError:
            stopping['flag'] = True

    def broadcast(payload):
        if not payload:
            return
        frame = pack_frame(FRAME_DATA, payload)
        for conn in list(clients):
            info = clients[conn]
            info['out'].extend(frame)
            if len(info['out']) > 8 * 1024 * 1024:
                drop_client(conn)
                continue
            if not info['out_on']:
                info['out_on'] = True
                try:
                    sel.modify(conn, selectors.EVENT_READ | selectors.EVENT_WRITE, 'client')
                except Exception:
                    drop_client(conn)

    def send_to_client(conn, data):
        if conn not in clients or not data:
            return
        info = clients[conn]
        info['out'].extend(data)
        if not info['out_on']:
            info['out_on'] = True
            try:
                sel.modify(conn, selectors.EVENT_READ | selectors.EVENT_WRITE, 'client')
            except Exception:
                drop_client(conn)

    exit_status = 0
    try:
        while not stopping['flag']:
            try:
                wpid, _status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                wpid, _status = pid, 0
            if wpid == pid:
                break

            try:
                events = sel.select(timeout=0.25)
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                break

            for key, mask in events:
                kind = key.data
                if kind == 'listen':
                    while True:
                        try:
                            conn, _ = srv.accept()
                            conn.setblocking(False)
                        except BlockingIOError:
                            break
                        except OSError:
                            break
                        initial = pack_frame(FRAME_DATA, bytes(history)) if history else b''
                        clients[conn] = {
                            'in': bytearray(), 'out': bytearray(initial),
                            'out_on': False, 'attach': False,
                        }
                        try:
                            if initial:
                                clients[conn]['out_on'] = True
                                sel.register(conn, selectors.EVENT_READ | selectors.EVENT_WRITE, 'client')
                            else:
                                sel.register(conn, selectors.EVENT_READ, 'client')
                        except Exception:
                            conn.close()

                elif kind == 'master':
                    try:
                        data = os.read(master_fd, 65536)
                    except OSError as exc:
                        if exc.errno in (errno.EAGAIN, errno.EINTR):
                            continue
                        data = b''
                    if not data:
                        stopping['flag'] = True
                        break
                    history.extend(data)
                    if len(history) > 262144:
                        del history[:len(history) - 262144]
                    broadcast(data)

                elif kind == 'client':
                    conn = key.fileobj
                    info = clients.get(conn)
                    if info is None:
                        continue
                    if mask & selectors.EVENT_WRITE:
                        if info['out']:
                            try:
                                sent = conn.send(info['out'])
                                del info['out'][:sent]
                            except (BlockingIOError, InterruptedError):
                                sent = 0
                            except OSError:
                                drop_client(conn)
                                continue
                        if not info['out'] and info['out_on']:
                            info['out_on'] = False
                            try:
                                sel.modify(conn, selectors.EVENT_READ, 'client')
                            except Exception:
                                drop_client(conn)
                                continue

                    if mask & selectors.EVENT_READ:
                        try:
                            chunk = conn.recv(65536)
                        except (BlockingIOError, InterruptedError):
                            continue
                        except OSError:
                            drop_client(conn)
                            continue
                        if not chunk:
                            drop_client(conn)
                            continue
                        buf = info['in']
                        buf.extend(chunk)
                        while len(buf) >= HEADER.size:
                            ftype, length = HEADER.unpack(bytes(buf[:HEADER.size]))
                            if length > MAX_FRAME:
                                drop_client(conn)
                                break
                            if len(buf) < HEADER.size + length:
                                break
                            payload = bytes(buf[HEADER.size:HEADER.size + length])
                            del buf[:HEADER.size + length]
                            if ftype == FRAME_DATA:
                                write_master(payload)
                            elif ftype == FRAME_RESIZE and len(payload) >= 4:
                                rows, cols = SIZE_STRUCT.unpack(payload[:4])
                                _set_winsize(master_fd, rows, cols)
                            elif ftype == FRAME_HELLO:
                                info['attach'] = payload.startswith(b'attach')
                            elif ftype == FRAME_QUERY and payload.startswith(b'attach_count'):
                                count = sum(1 for c in clients.values() if c.get('attach'))
                                send_to_client(
                                    conn, pack_frame(FRAME_STATUS, str(count).encode('ascii')))
    finally:
        exit_status = exit_status or 0
        for conn in list(clients):
            drop_client(conn)
        try:
            sel.close()
        except Exception:
            pass
        try:
            srv.close()
        except Exception:
            pass
        try:
            os.unlink(sock_path)
        except OSError:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        # 确保 serve 退出不留下孤儿 Agent 进程（pty.fork 子进程是进程组组长）。
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + 1.5
        reaped = False
        while time.monotonic() < deadline:
            try:
                wpid, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                reaped = True
                break
            if wpid == pid:
                reaped = True
                break
            time.sleep(0.05)
        if not reaped:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
    return exit_status


def _frame_bytes_or_none(buf):
    if len(buf) < HEADER.size:
        return None
    ftype, length = HEADER.unpack(bytes(buf[:HEADER.size]))
    if length > MAX_FRAME:
        raise ValueError('oversized frame')
    if len(buf) < HEADER.size + length:
        return None
    payload = bytes(buf[HEADER.size:HEADER.size + length])
    del buf[:HEADER.size + length]
    return ftype, payload


def _send_resize(sock, fd=0):
    try:
        size = os.get_terminal_size(fd)
        sock.sendall(pack_frame(FRAME_RESIZE, SIZE_STRUCT.pack(size.lines, size.columns)))
    except OSError:
        pass


def attach(sock_path):
    deadline = time.monotonic() + 10
    sock = None
    while time.monotonic() < deadline:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(sock_path)
            sock = s
            break
        except OSError:
            s.close()
            time.sleep(0.2)
    if sock is None:
        sys.stderr.write('Agent session socket is not available: {}\n'.format(sock_path))
        return 1

    fd_in, fd_out = 0, 1
    old_termios = None
    try:
        old_termios = termios.tcgetattr(fd_in)
        tty.setraw(fd_in)
    except termios.error:
        old_termios = None

    resized = {'flag': False}
    old_winch = signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__('flag', True))
    try:
        sock.sendall(pack_frame(FRAME_HELLO, b'attach'))
    except OSError:
        pass
    _send_resize(sock, fd_out if os.isatty(fd_out) else fd_in)

    rbuf = bytearray()
    code = 0
    try:
        import select
        while True:
            if resized['flag']:
                resized['flag'] = False
                _send_resize(sock, fd_out if os.isatty(fd_out) else fd_in)
            try:
                rlist, _, _ = select.select([fd_in, sock], [], [], 0.5)
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                break
            if sock in rlist:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                rbuf.extend(chunk)
                while True:
                    frame = _frame_bytes_or_none(rbuf)
                    if frame is None:
                        break
                    ftype, payload = frame
                    if ftype == FRAME_DATA:
                        _write_fd(fd_out, payload)
            if fd_in in rlist:
                data = os.read(fd_in, 65536)
                if not data:
                    break
                sock.sendall(pack_frame(FRAME_DATA, data))
    except (OSError, ValueError) as exc:
        sys.stderr.write('\n[agent bridge disconnected: {}]\n'.format(exc))
        code = 1
    finally:
        signal.signal(signal.SIGWINCH, old_winch)
        if old_termios is not None:
            try:
                termios.tcsetattr(fd_in, termios.TCSADRAIN, old_termios)
            except termios.error:
                pass
        sock.close()
    return code


def _sanitize_for_terminal(text):
    out = []
    for ch in str(text or ''):
        code = ord(ch)
        if ch in '\n\t' or not (code < 0x20 or code == 0x7f or 0x80 <= code <= 0x9f):
            out.append(ch)
        else:
            out.append(' ')
    return ''.join(out)


class PtyAgentSession(object):
    '''宿主侧管理一个 ``--serve`` 会话，实现与 AgentSession 相同的注入接口。

    支持跨功能复用同一外部 Agent CLI 进程：FIFO 队列串行注入，工具切换冲突
    检测，end_session/ensure_started 原地重启，以及查询当前 attach 终端窗口
    数量（供复用时避免重复开窗口或在窗口关闭后补开窗口）。
    '''

    is_external_pty = True

    def __init__(self, root_dir, tool_name, executable_path, terminal_cmd=None,
                 on_error=None, executable_name=None, settings=None,
                 workspace=None, tool_config_provider=None):
        self.root_dir = os.path.realpath(root_dir)
        self.session_cwd = self.root_dir
        self.tool_name = tool_name or 'agent'
        self.executable_path = executable_path
        self.executable_name = executable_name or os.path.basename(executable_path)
        self.tool_binding = {
            'name': self.tool_name, 'executable': self.executable_name,
            'argv': [executable_path],
        }
        self.terminal_cmd = terminal_cmd
        self.on_error = on_error
        self.settings = settings
        self.workspace = workspace
        self.manager = None
        self.purpose = None
        self._tool_config_provider = tool_config_provider
        self._send_lock = threading.Lock()
        self._queue_cond = threading.Condition()
        self._pending = collections.deque()
        self._worker = None
        self.proc = None
        self._tmpdir = None
        self._closed = False
        self._start_server(self.root_dir)

    def _current_tool_config(self):
        provider = self._tool_config_provider
        if callable(provider):
            try:
                return provider()
            except Exception:
                return None
        settings = self.settings
        getter = getattr(settings, 'get_value', None)
        if not callable(getter):
            return None
        try:
            tools = getter('preferences', 'ai_fix_tools')
            active = getter('preferences', 'ai_fix_active_tool')
            if not tools:
                return None
            from setzer.ai_fix import agent_runner
            return agent_runner.resolve_tool_config(tools, active)
        except Exception:
            return None

    def tool_switch_conflict(self):
        '''与 AgentSession 一致：活进程绑定的 (name, executable) 与当前选择不同。'''
        if not self.is_alive() or not self.tool_binding:
            return None
        current = self._current_tool_config()
        if not isinstance(current, dict):
            return None
        bound_sig = (self.tool_binding.get('name'), self.tool_binding.get('executable'))
        cur_sig = (current.get('name'), current.get('executable'))
        if cur_sig[0] is None or bound_sig == cur_sig:
            return None
        return (bound_sig[0] or 'agent', cur_sig[0] or 'agent')

    def _tool_switch_error(self):
        conflict = self.tool_switch_conflict()
        if conflict is None:
            return None
        bound, active = conflict
        return _('This session is running {bound}, but {active} is selected now. '
                 'Restart this session or start a new one.').format(bound=bound, active=active)

    def _start_server(self, root_dir=None):
        target_cwd = os.path.realpath(root_dir or self.root_dir)
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)

        executable_path = self.executable_path
        self._closed = False
        self._tmpdir = tempfile.mkdtemp(prefix='ns-agent-')
        self.sock_path = os.path.join(self._tmpdir, 'a.sock')
        script_path = self._install_script(target_cwd)

        env = dict(os.environ)
        exe_dir = os.path.dirname(os.path.abspath(executable_path))
        path_entries = env.get('PATH', '').split(os.pathsep)
        if exe_dir not in path_entries:
            env['PATH'] = exe_dir + os.pathsep + env.get('PATH', '')
        self.child_env = env

        python_bin = '/usr/bin/python3' if sandbox_is_flatpak() else sys.executable
        serve_cmd = [python_bin, script_path, '--serve', self.sock_path, target_cwd,
                     '--', executable_path]
        attach_cmd = [python_bin, script_path, '--attach', self.sock_path]
        if sandbox_is_flatpak():
            from setzer.helpers import sandbox
            spawn = sandbox.flatpak_spawn() or 'flatpak-spawn'
            serve_cmd = [spawn, '--host'] + serve_cmd
            self._attach_argv = attach_cmd
        else:
            self._attach_argv = attach_cmd

        self.proc = subprocess.Popen(
            serve_cmd, cwd=target_cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True)
        deadline = time.monotonic() + 6.0
        ready = False
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            if os.path.exists(self.sock_path):
                try:
                    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    probe.settimeout(0.5)
                    probe.connect(self.sock_path)
                    probe.close()
                    ready = True
                    break
                except OSError:
                    pass
            time.sleep(0.05)
        if not ready:
            self.stop()
            raise RuntimeError('Could not start the PTY session for {}'.format(self.tool_name))

        self.root_dir = target_cwd
        self.session_cwd = target_cwd
        self._spawn_ts = time.monotonic()

    @staticmethod
    def _install_script(root_dir):
        meta = os.path.join(root_dir, '.texwerk')
        os.makedirs(meta, exist_ok=True)
        # 自忽略：这个目录在用户项目里，不能让 git 把助手脚本当项目文件。
        ignore = os.path.join(meta, '.gitignore')
        if not os.path.exists(ignore):
            try:
                with open(ignore, 'w', encoding='utf-8') as fh:
                    fh.write('*\n')
            except OSError:
                pass
        src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'agent_pty.py')
        dst_path = os.path.join(meta, 'agent_pty.py')
        with open(src_path, 'rb') as fh:
            content = fh.read()
        try:
            with open(dst_path, 'rb') as fh:
                same = fh.read() == content
        except OSError:
            same = False
        if not same:
            with open(dst_path, 'wb') as fh:
                fh.write(content)
        os.chmod(dst_path, 0o755)
        return os.path.realpath(dst_path)

    @property
    def attach_argv(self):
        return list(self._attach_argv)

    def is_alive(self):
        return (not self._closed and self.proc is not None
                and self.proc.poll() is None)

    def ensure_started(self, cwd=None):
        if self.is_alive():
            error = self._tool_switch_error()
            if error is not None:
                return (False, error)
            return (True, None)
        current = self._current_tool_config()
        if isinstance(current, dict) and current.get('executable'):
            resolved = self._resolve_host_executable(current['executable'])
            if resolved:
                self.executable_path = resolved
                self.executable_name = current['executable']
                self.tool_name = current.get('name') or self.tool_name
        self.tool_binding = {
            'name': self.tool_name, 'executable': self.executable_name,
            'argv': [self.executable_path],
        }
        try:
            self._start_server(cwd or self.root_dir)
        except Exception as error:
            self.tool_binding = None
            return (False, str(error))
        return (True, None)

    @staticmethod
    def _resolve_host_executable(executable):
        try:
            from setzer.ai_fix import agent_runner
            resolved = agent_runner._which_on_host(executable)
            if resolved:
                return resolved
        except Exception:
            pass
        return shutil.which(executable)

    def end_session(self):
        self.stop()
        self.tool_binding = None

    def send(self, prompt, cwd=None):
        '''把 prompt 放入 FIFO 队列异步注入；会话未运行或已结束后原地重启续发。'''
        if not prompt:
            return (False, _('Nothing to send'))
        if self.is_alive():
            error = self._tool_switch_error()
            if error is not None:
                return (False, error)
        else:
            ok, message = self.ensure_started(cwd or self.root_dir)
            if not ok:
                return (False, message)

        text = _format_prompt_for_cwd(prompt, cwd or self.root_dir, self.session_cwd)
        with self._queue_cond:
            self._pending.append(text)
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._drain_queue, daemon=True)
                self._worker.start()
            self._queue_cond.notify_all()
        return (True, _('Prompt delivered to {tool}; waiting for the agent').format(
            tool=self.tool_name))

    def _drain_queue(self):
        while True:
            with self._queue_cond:
                if self._closed or not self._pending:
                    self._worker = None
                    return
                text = self._pending.popleft()
            elapsed = time.monotonic() - getattr(self, '_spawn_ts', 0.0)
            if elapsed < _BOOT_SETTLE_SEC:
                time.sleep(_BOOT_SETTLE_SEC - elapsed)
            self._inject(text)
            time.sleep(_INJECT_INTERVAL_SEC)

    def _inject(self, prompt):
        text = _sanitize_for_terminal(prompt)
        payload = b'\x1b[200~' + text.encode('utf-8') + b'\x1b[201~'
        try:
            with self._send_lock:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                try:
                    sock.connect(self.sock_path)
                    sock.sendall(pack_frame(FRAME_DATA, payload))
                    time.sleep(0.15)
                    sock.sendall(pack_frame(FRAME_DATA, b'\r'))
                finally:
                    sock.close()
        except Exception as error:
            if callable(self.on_error):
                try:
                    self.on_error(str(error))
                except Exception:
                    pass

    def attached_client_count(self, timeout=0.8):
        '''查询当前有多少个 ``--attach`` 终端窗口连在本会话上（0 = 无窗口）。

        查询失败/超时时返回 -1（调用方按「需要补开窗口」处理，安全侧）。
        '''
        if not self.is_alive():
            return 0
        sock = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(self.sock_path)
            sock.sendall(pack_frame(FRAME_QUERY, b'attach_count'))
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                chunk = sock.recv(65536)
                if not chunk:
                    return -1
                buf.extend(chunk)
                if len(buf) < HEADER.size:
                    continue
                ftype, length = HEADER.unpack(bytes(buf[:HEADER.size]))
                if length > MAX_FRAME:
                    return -1
                if len(buf) >= HEADER.size + length:
                    if ftype != FRAME_STATUS:
                        continue
                    return int(bytes(buf[HEADER.size:HEADER.size + length]).decode('ascii'))
            return -1
        except Exception:
            return -1
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def stop(self):
        self._closed = True
        with self._queue_cond:
            self._pending.clear()
            self._queue_cond.notify_all()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)


def sandbox_is_flatpak():
    try:
        from setzer.helpers import sandbox
        return bool(sandbox.is_flatpak())
    except Exception:
        return os.path.exists('/.flatpak-info')


if __name__ == '__main__':
    argv = sys.argv[1:]
    if argv and argv[0] == '--serve':
        sep = argv.index('--') if '--' in argv else len(argv)
        _, sock_arg, cwd_arg = argv[:3]
        child = argv[sep + 1:]
        if not child:
            sys.stderr.write('missing child argv\n')
            sys.exit(2)
        sys.exit(serve_forever(sock_arg, cwd_arg, child))
    if argv and argv[0] == '--attach' and len(argv) == 2:
        sys.exit(attach(argv[1]))
    sys.stderr.write('usage: agent_pty.py --serve <sock> <cwd> -- <cmd...> | --attach <sock>\n')
    sys.exit(2)
