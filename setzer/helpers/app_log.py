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
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

'''会话日志：把 stderr 镜像一份到缓存目录，供故障报告附上。

关于对话框里的调试信息只是静态环境，定位问题真正需要的是运行期输出。
启动时把 ``sys.stderr`` 换成「终端 + 日志文件」的 tee：终端照常显示，
同时写入 ``<cache>/neosetzer/neosetzer.log``；上一次会话轮转为
``neosetzer.log.1``，只保留一份，避免无限增长。日志超过
``MAX_LOG_SIZE`` 后停止写文件（终端输出不受影响并留一行截断提示）。

范围限制：只镜像 Python 层写往 stderr 的内容。GTK/GLib 在 C 层直接写
文件描述符 2 的警告不经过这里，需要那部分时在终端用 ``2>`` 另存。

本模块不依赖 gi，可在无 GTK 的测试环境直接导入（见
tests/python/test_app_log.py）。
'''

import faulthandler
import os
import sys
import time


LOG_FILENAME = 'neosetzer.log'
_PREVIOUS_SUFFIX = '.1'
# 按字符数近似；UTF-8 下实际字节数略多。单个会话的日志足够用。
MAX_LOG_SIZE = 5 * 1024 * 1024

_tee = None
_log_path = None
_logfile = None


def default_log_dir(platform_name=None, env=None, home=None):
    '''按平台惯例选择日志目录。

    Linux 放缓存目录（XDG，Flatpak 下自然落在沙盒的 cache 里）；
    Windows 放 LOCALAPPDATA；macOS 放 ~/Library/Logs。参数可注入，
    便于测试不同平台而不改 process 环境。
    '''
    platform_name = sys.platform if platform_name is None else platform_name
    env = os.environ if env is None else env
    home = os.path.expanduser('~') if home is None else home
    if platform_name == 'win32':
        base = env.get('LOCALAPPDATA') or os.path.join(home, 'AppData', 'Local')
        return os.path.join(base, 'NeoSetzer', 'logs')
    if platform_name == 'darwin':
        return os.path.join(home, 'Library', 'Logs', 'NeoSetzer')
    base = env.get('XDG_CACHE_HOME') or os.path.join(home, '.cache')
    return os.path.join(base, 'neosetzer')


class _Tee:
    '''终端写一份、日志文件写一份。

    任何一侧失败都不影响另一侧：日志盘满/目录被删就放弃文件镜像，
    终端断管则忽略写入异常，保证诊断性输出不会反过来拖垮应用。
    '''

    def __init__(self, terminal, logfile, max_size=MAX_LOG_SIZE):
        self._terminal = terminal
        self._logfile = logfile
        self._max_size = max_size
        self._written = 0
        self._truncated = False

    def write(self, text):
        if not isinstance(text, str):
            text = str(text)
        written = len(text)
        if self._terminal is not None:
            try:
                written = self._terminal.write(text)
            except (OSError, ValueError):
                pass
        self._write_log(text)
        return written

    def _write_log(self, text):
        logfile = self._logfile
        if logfile is None or not text or self._truncated:
            return
        try:
            logfile.write(text)
            self._written += len(text)
            if self._written >= self._max_size:
                self._truncated = True
                logfile.write('\n[log truncated: size limit reached]\n')
            # 每写即刷：崩溃前最后几行也要落盘。
            logfile.flush()
        except (OSError, ValueError):
            self._logfile = None

    def flush(self):
        if self._terminal is not None:
            try:
                self._terminal.flush()
            except (OSError, ValueError):
                pass
        if self._logfile is not None:
            try:
                self._logfile.flush()
            except (OSError, ValueError):
                self._logfile = None

    def fileno(self):
        if self._terminal is None:
            raise OSError('stderr has no fileno')
        return self._terminal.fileno()

    def isatty(self):
        if self._terminal is None:
            return False
        return self._terminal.isatty()

    def __getattr__(self, name):
        # 其余属性（encoding / errors / buffer / closed 等）透传给终端。
        terminal = self.__dict__.get('_terminal')
        if terminal is None:
            raise AttributeError(name)
        return getattr(terminal, name)


def start(log_dir=None):
    '''开始镜像 stderr，返回日志路径；失败返回 None 且应用照常运行。

    重复调用无副作用。上一次的日志先重命名为 ``.1``（覆盖更早的），
    因此磁盘上最多两份。
    '''
    global _tee, _log_path, _logfile
    if _tee is not None:
        return _log_path

    log_dir = log_dir or default_log_dir()
    path = os.path.join(log_dir, LOG_FILENAME)
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError:
        return None
    try:
        os.replace(path, path + _PREVIOUS_SUFFIX)
    except OSError:
        # 没有旧日志（首次运行）或旧文件不可替换，都继续。
        pass
    try:
        logfile = open(path, 'w', encoding='utf-8',
                       errors='backslashreplace', buffering=1)
    except OSError:
        return None

    _tee = _Tee(sys.stderr, logfile)
    _log_path = path
    _logfile = logfile
    sys.stderr = _tee
    # faulthandler 按 fd 直写，段错误等致命信号能留下 Python 栈。
    try:
        faulthandler.enable(file=logfile, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        pass
    return path


def write_session_header(text):
    '''在日志开头写会话分隔行与环境信息；未启动时静默忽略。'''
    if _tee is None or not text:
        return
    _tee.write('=== NeoSetzer session {} ===\n{}\n\n'.format(
        time.strftime('%Y-%m-%d %H:%M:%S'), text.rstrip('\n')))


def get_active_log_path():
    '''当前会话的日志路径；日志未启用时为 None（关于对话框据此决定是否显示）。'''
    return _log_path


def stop():
    '''停止镜像并关闭日志（测试与有序退出用）。'''
    global _tee, _log_path, _logfile
    if _tee is None:
        return
    try:
        faulthandler.disable()
    except (OSError, ValueError, RuntimeError):
        pass
    if sys.stderr is _tee:
        sys.stderr = _tee._terminal
    try:
        _tee.flush()
    finally:
        if _logfile is not None:
            try:
                _logfile.close()
            except OSError:
                pass
    _tee = None
    _logfile = None
    _log_path = None
