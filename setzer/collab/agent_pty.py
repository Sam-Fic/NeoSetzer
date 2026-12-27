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
HEADER = struct.Struct('!BI')
SIZE_STRUCT = struct.Struct('!HH')
WINSIZE_IOCTL_STRUCT = struct.Struct('HHHH')  # 内核 struct winsize：原生字节序 4 个 short
MAX_FRAME = 16 * 1024 * 1024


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
    clients = {}  # socket -> {'in': bytearray, 'out': bytearray, 'out_on': bool}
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
                        clients[conn] = {'in': bytearray(), 'out': bytearray(initial), 'out_on': False}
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
    '''宿主侧管理一个 ``--serve`` 会话，实现与 AgentSession 相同的注入接口。'''

    def __init__(self, root_dir, tool_name, executable_path, terminal_cmd=None,
                 on_error=None):
        self.root_dir = root_dir
        self.tool_name = tool_name or 'agent'
        self.executable_path = executable_path
        self.on_error = on_error
        self._send_lock = threading.Lock()
        self._closed = False
        self._tmpdir = tempfile.mkdtemp(prefix='ns-agent-')
        self.sock_path = os.path.join(self._tmpdir, 'a.sock')
        script_path = self._install_script(root_dir)

        env = dict(os.environ)
        exe_dir = os.path.dirname(os.path.abspath(executable_path))
        path_entries = env.get('PATH', '').split(os.pathsep)
        if exe_dir not in path_entries:
            env['PATH'] = exe_dir + os.pathsep + env.get('PATH', '')
        self.child_env = env

        python_bin = '/usr/bin/python3' if sandbox_is_flatpak() else sys.executable
        script_for_host = script_path
        serve_cmd = [python_bin, script_for_host, '--serve', self.sock_path, root_dir,
                     '--', executable_path]
        attach_cmd = [python_bin, script_for_host, '--attach', self.sock_path]
        if sandbox_is_flatpak():
            from setzer.helpers import sandbox
            spawn = sandbox.flatpak_spawn() or 'flatpak-spawn'
            serve_cmd = [spawn, '--host'] + serve_cmd
            # 外部终端直接在宿主机跑 attach，不经过沙盒 Popen。
            self._attach_argv = [python_bin, script_for_host, '--attach', self.sock_path]
        else:
            self._attach_argv = attach_cmd

        self.proc = subprocess.Popen(
            serve_cmd, cwd=root_dir, stdin=subprocess.DEVNULL,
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

        self.terminal_cmd = terminal_cmd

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
        return not self._closed and self.proc.poll() is None

    def tool_switch_conflict(self):
        return None

    def send(self, prompt, cwd=None):
        if not self.is_alive():
            return (False, '{} terminal session is not running.'.format(self.tool_name))
        thread = threading.Thread(target=self._inject, args=(prompt,), daemon=True)
        thread.start()
        return (True, None)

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

    def stop(self):
        self._closed = True
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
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
