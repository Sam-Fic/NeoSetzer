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
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

'''会话日志：把 stderr 与 GLib 的 C 层日志镜像到缓存目录，供故障报告附上。

关于对话框里的调试信息只是静态环境，定位问题真正需要的是运行期输出。
启动时把 ``sys.stderr`` 换成「终端 + 日志文件」的 tee：终端照常显示，
同时写入 ``<cache>/neosetzer/neosetzer.log``。历史会话按 ``.1`` … ``.3``
轮转（最多四份，见 ``MAX_ARCHIVES``）——崩溃后连着重启几次，出事那次的
日志仍在。单份日志超过 ``MAX_LOG_SIZE`` 后停止写文件（终端输出不受影响
并留一行截断提示）。

覆盖范围：

- Python 层写往 ``sys.stderr`` 的内容：未捕获异常、``warnings``、各模块的
  ``print(..., file=sys.stderr)`` 诊断。
- GLib / GTK 在 C 层产生的日志。它们不经过 ``sys.stderr``，而是由
  ``install_glib_log_writer()`` 安装的 ``GLogWriterFunc`` 格式化后并入同一份
  日志。GTK 的 critical 常常是崩溃前唯一的征兆，漏掉它们等于丢掉最有用的
  那几行。
- 段错误等致命信号：``faulthandler`` 按 fd 直写日志文件，留下全线程栈。
  注意这部分**不进终端**，只在文件里——从桌面启动且终端一片空白时，日志
  仍可能有完整栈。

不在范围内：

- ``sys.stderr.buffer`` 之类的二进制直写。本项目未使用；需要时按
  ``_Tee.__getattr__`` 透传的终端 fd 处理，不会进日志。
- 子进程自身的输出。构建日志由构建系统单独收集；本项目所有 ``Popen`` 的
  stderr 都是 ``PIPE`` / ``STDOUT`` / ``DEVNULL``，不存在 ``stderr=sys.stderr``
  这种绕过 tee 的写法。

本模块不依赖 gi，可在无 GTK 的测试环境直接导入（见
tests/python/test_app_log.py）。
'''

import ctypes
import faulthandler
import os
import shlex
import sys
import threading
import time


LOG_FILENAME = 'neosetzer.log'
_PREVIOUS_SUFFIX = '.1'
# 保留的历史会话份数（不含当前）。3 份足够覆盖「崩溃 → 重启 → 重启 →
# 想起来报 issue」的常见节奏，总量仍然很小（单份上限 5 MB）。
MAX_ARCHIVES = 3
# 按字符数近似；UTF-8 下实际字节数略多。单个会话的日志足够用。
MAX_LOG_SIZE = 5 * 1024 * 1024
# 会话头里的命令行截断长度。启动参数里可能带很长的文件路径。
COMMAND_LINE_LIMIT = 500

_tee = None
_log_path = None
_logfile = None
# 所有写入共用一把锁：GLib 的日志写入器可能在任意线程被调用（GDK worker、
# portal 回调），faulthandler 也会从崩溃线程抢着写。不加锁时多线程输出会
# 交错成半行，正好毁掉栈帧这种需要连续性的内容。
_LOCK = threading.RLock()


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

    写入按行聚合成单次操作：``print(x, file=sys.stderr)`` 会对流调用两次
    ``write``（正文 + 换行），中间可能被另一个线程插入，于是日志里出现
    「半行 + 半行」的错位，多线程 traceback 会彻底读不出来。这里按线程各攒
    一份缓冲（共享缓冲会把两个线程的半行拼成一行，更糟），凑到换行才一次
    性写给终端和文件，行级原子性由 _LOCK 保证。代价是不带换行的写入要等到
    flush 才可见——本项目没有这种用法。
    '''

    def __init__(self, terminal, logfile, max_size=MAX_LOG_SIZE):
        self._terminal = terminal
        self._logfile = logfile
        self._max_size = max_size
        self._written = 0
        self._truncated = False
        # thread id -> 未凑满一行的尾部。按线程隔离，见类文档。
        self._pending = {}

    def write(self, text):
        if not isinstance(text, str):
            text = str(text)
        with _LOCK:
            key = threading.get_ident()
            buffered = self._pending.get(key, '') + text
            if '\n' not in buffered:
                self._pending[key] = buffered
                return len(text)
            head, _, tail = buffered.rpartition('\n')
            if tail:
                self._pending[key] = tail
            else:
                self._pending.pop(key, None)
            self._emit(head + '\n')
            return len(text)

    def _emit(self, text):
        if self._terminal is not None:
            try:
                self._terminal.write(text)
            except (OSError, ValueError):
                pass
        self._write_log(text)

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
        with _LOCK:
            for value in self._pending.values():
                if value:
                    self._emit(value)
            self._pending.clear()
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


def _rotate_logs(path):
    '''把当前日志与既有备份依次后移，只保留 MAX_ARCHIVES 份历史。

    原实现只 rename 成 ``.1``，覆盖更早的会话：崩溃后重启两次就再也找不回
    出事那次的日志，而这恰好是报 issue 时最需要的那份。
    '''
    oldest = '{}.{}'.format(path, MAX_ARCHIVES)
    try:
        os.remove(oldest)
    except OSError:
        pass
    for index in range(MAX_ARCHIVES - 1, 0, -1):
        source = '{}.{}'.format(path, index)
        target = '{}.{}'.format(path, index + 1)
        try:
            os.replace(source, target)
        except OSError:
            pass
    try:
        os.replace(path, path + _PREVIOUS_SUFFIX)
    except OSError:
        # 没有旧日志（首次运行）或旧文件不可替换，都继续。
        pass


def start(log_dir=None):
    '''开始镜像 stderr，返回日志路径；失败返回 None 且应用照常运行。

    重复调用无副作用。上一份日志轮转为 ``.1``，更早的依次后移，
    磁盘上最多 MAX_ARCHIVES + 1 份。
    '''
    global _tee, _log_path, _logfile
    if _tee is not None:
        return _log_path

    log_dir = log_dir or default_log_dir()
    path = os.path.join(log_dir, LOG_FILENAME)
    with _LOCK:
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError:
            return None
        _rotate_logs(path)
        try:
            logfile = open(path, 'w', encoding='utf-8',
                           errors='backslashreplace', buffering=1)
        except OSError:
            return None

        _tee = _Tee(sys.stderr, logfile)
        _log_path = path
        _logfile = logfile
        sys.stderr = _tee
        # Windows 包以 GUI 子系统启动（setzer.exe 链接 --subsystem,windows），
        # 没有控制台，sys.stdout 为 None——任何 print() 都会抛 AttributeError，
        # 而这类 print 几乎都在 except 块里，等于在错误处理路径上再炸一次。
        # 日志接管后把 stdout 并到 tee：setzer.in 启动早期可能已把它兜成
        # /dev/null，这里一并换掉，诊断输出从此终端与文件都有。
        stdout = sys.stdout
        if stdout is None or getattr(stdout, 'name', None) == os.devnull:
            sys.stdout = _tee
    # faulthandler 按 fd 直写，段错误等致命信号能留下 Python 栈。
    try:
        faulthandler.enable(file=logfile, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        pass
    # GLib / GTK 的 C 层日志并入同一份文件。放在这里只是兜底：正常启动流程
    # 在 GTK 初始化前就调用过（见 setzer.in），否则 display / 主题阶段的
    # 警告会漏掉。
    install_glib_log_writer()
    return path


def write_raw(text):
    '''只写日志文件、不写终端。

    供 C 层日志与其它已经自行输出过的内容使用，避免在终端重复一遍。
    未启用日志或已超限时静默忽略。
    '''
    tee = _tee
    if tee is None or not text:
        return
    with _LOCK:
        tee._write_log(text)


def write_session_header(text):
    '''在日志开头写会话分隔行、环境信息与命令行；未启动时静默忽略。

    命令行是复现的关键：从文件管理器双击打开、带 ``--new-document``、
    或者在项目目录里用相对路径启动，走的是完全不同的代码路径。
    '''
    if _tee is None or not text:
        return
    header = '=== NeoSetzer session {} (pid {}) ===\n{}\n'.format(
        time.strftime('%Y-%m-%d %H:%M:%S'), os.getpid(), text.rstrip('\n'))
    command = _command_line()
    if command:
        header += '\nCommand line: {}\n'.format(command)
    _tee.write(header + '\n')


def _command_line():
    '''当前进程命令行，带 shell 引用并截断。取不到时返回空串。'''
    try:
        argv = list(sys.argv)
    except Exception:
        return ''
    if not argv:
        return ''
    text = ' '.join(shlex.quote(str(arg)) for arg in argv)
    if len(text) > COMMAND_LINE_LIMIT:
        text = text[:COMMAND_LINE_LIMIT] + '…'
    return text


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
    # stdout 可能在上面的 start() 里被并到了 tee；还原时不能落回 None
    # （Windows GUI 子系统下那就是 print 崩溃），没有终端就给 /dev/null。
    if sys.stdout is _tee:
        sys.stdout = _tee._terminal
        if sys.stdout is None:
            sys.stdout = open(os.devnull, 'w')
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


# --- GLib / GTK 的 C 层日志 -------------------------------------------------
#
# 下面这些消息由 GTK、GDK、GtkSourceView、libadwaita 在 C 里产生，默认写
# 文件描述符 2，不经过 Python 的 sys.stderr，所以 tee 抓不到。典型样例：
#
#   (setzer:1234): Gtk-CRITICAL **: 12:00:00.001: gtk_widget_get_width:
#       assertion 'GTK_IS_WIDGET (widget)' failed
#
# 这类 assertion 往往就是崩溃的前一步，必须进日志。

# GLogLevelFlags 的级别位。注意这是位掩码不是序号，判断必须按位与。
_GLIB_LEVEL_NAMES = (
    (4, 'ERROR'),       # G_LOG_LEVEL_ERROR
    (8, 'CRITICAL'),    # G_LOG_LEVEL_CRITICAL
    (16, 'WARNING'),    # G_LOG_LEVEL_WARNING
    (32, 'MESSAGE'),    # G_LOG_LEVEL_MESSAGE
    (64, 'INFO'),       # G_LOG_LEVEL_INFO
    (128, 'DEBUG'),     # G_LOG_LEVEL_DEBUG
)
# 只记 WARNING 及以上和 MESSAGE。DEBUG / INFO 会被 g_log_structured 在未设
# G_MESSAGES_DEBUG 时丢弃，但 writer func 在过滤**之前**就被调用——GDK 读
# portal 设置时逐条产生 DEBUG 消息，全收进来会把真正的问题淹没。
_GLIB_RECORD_LEVELS = 4 | 8 | 16 | 32

_GLIB_WRITER_INSTALLED = False
_in_glib_writer = threading.local()


def _decode_glib_value(value):
    '''把 GLogField.value 解成字符串。

    PyGObject 没有把 ``GLogField.value``（``gconstpointer``）转成 str，实测
    拿到的是地址整数，必须用 ``ctypes.string_at`` 读出 NUL 结尾字符串。
    项目里 ``tools/diagnose_invalid_iter.py`` 直接比较 ``field.value`` 与字符
    串，因此永远不命中——同一个坑，别照抄那份写法。
    '''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'backslashreplace')
    if isinstance(value, int):
        if not value:
            return ''
        try:
            return ctypes.string_at(value).decode('utf-8', 'backslashreplace')
        except (ValueError, OSError, ctypes.ArgumentError):
            return ''
    if value is None:
        return ''
    return str(value)


def _glib_level_name(level):
    for flag, name in _GLIB_LEVEL_NAMES:
        if level & flag:
            return name
    return 'LOG'


def _format_glib_record(level, fields):
    '''把一条 GLib 结构化日志格式化成单行；该级别不记录时返回 None。

    fields 是 ``GLib.LogField`` 序列（有 ``key`` / ``value`` 属性）。
    '''
    try:
        level = int(level or 0)
    except (TypeError, ValueError):
        level = 0
    if not level & _GLIB_RECORD_LEVELS:
        return None
    data = {}
    for field in fields or ():
        try:
            key = getattr(field, 'key', None)
            if not key:
                continue
            data[key] = _decode_glib_value(getattr(field, 'value', None))
        except Exception:
            continue
    message = (data.get('MESSAGE') or '').rstrip('\n')
    domain = data.get('GLIB_DOMAIN') or 'GLib'
    line = '[{}] {}: {}'.format(domain, _glib_level_name(level), message)
    location = data.get('CODE_FILE')
    if location:
        line += ' ({}:{}'.format(location, data.get('CODE_LINE') or '?')
        function = data.get('CODE_FUNC')
        if function:
            line += ', ' + function
        line += ')'
    stamp = time.strftime('%H:%M:%S') + '.{:03d}'.format(
        int((time.time() % 1) * 1000))
    return '{} {}\n'.format(stamp, line)


def _emit_glib_record(text):
    '''写一条 C 层日志：优先走当前 sys.stderr（启用日志时即 tee），
    失败或流不可用时退回直接写日志文件。'''
    stream = sys.stderr
    if stream is not None:
        try:
            stream.write(text)
            stream.flush()
            if _tee is not None:
                return
        except (OSError, ValueError, AttributeError):
            pass
    write_raw(text)


def install_glib_log_writer():
    '''接管 GLib 的结构化日志，把 C 层输出并入会话日志。

    必须在 GTK 初始化**之前**调用才能不漏掉 display / 主题 / portal 阶段的
    消息，所以 ``setzer.in`` 在 GTK 启动前调一次；``start()`` 再调一次幂等
    覆盖其它入口。

    为什么自己格式化并返回 ``HANDLED``，而不是返回 ``UNHANDLED`` 交给默认
    writer：本机实测（PyGObject 3.56 / GLib 2.8x）返回 UNHANDLED 后默认
    writer 并不接管，消息直接在终端消失。那会让原本可见的 GTK 警告变成
    不可见，比不装还糟。所以这里自己写回 stderr，终端与日志各得一份。
    '''
    global _GLIB_WRITER_INSTALLED
    if _GLIB_WRITER_INSTALLED:
        return True
    try:
        import gi  # noqa: F401  (只需确认 PyGObject 可用)
        from gi.repository import GLib
    except Exception:
        return False

    def _writer(log_level, fields, n_fields, user_data):
        # 防重入：写日志本身失败（磁盘满、fd 已关）可能再触发一条 GLib 日志，
        # 递归下去会把栈打穿。同线程重入时直接认领，不再往下写。
        if getattr(_in_glib_writer, 'active', False):
            return GLib.LogWriterOutput.HANDLED
        _in_glib_writer.active = True
        try:
            line = _format_glib_record(log_level, fields)
            if line is not None:
                _emit_glib_record(line)
        except Exception:
            pass
        finally:
            _in_glib_writer.active = False
        return GLib.LogWriterOutput.HANDLED

    try:
        GLib.log_set_writer_func(_writer, None)
    except Exception:
        return False
    _GLIB_WRITER_INSTALLED = True
    return True
