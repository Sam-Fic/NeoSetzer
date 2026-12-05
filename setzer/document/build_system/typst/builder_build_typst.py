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

'''Typst 构建器：调用 ``typst compile`` 产出与源文件同名的 PDF。

和 LaTeX 构建器保持相同的外部接口（``run(query)`` 写 ``query.build_result``），
但只做一次编译，没有多遍/参考文献编排。诊断来自 ``--diagnostic-format short``。
'''

import os
import shlex
import subprocess
import threading

from setzer.app.service_locator import ServiceLocator
from setzer.document.build_system.builder.builder_build import popen_no_window
from setzer.helpers import sandbox
from setzer.document.build_system.typst import typst_log_parser
from setzer.typst import toolchain


class BuilderBuildTypst(object):

    def __init__(self):
        self.process = None
        # 已 kill、尚在等内核回收的进程。新一轮构建等它们退出再 spawn，
        # 避免两次 typst compile 同时写同一个 PDF。
        self._stopping_lock = threading.Lock()
        self._stopping = list()

    # ---- 命令拼装（可单测） ---------------------------------------------

    def _executable(self):
        settings = ServiceLocator.get_settings()
        configured = ''
        if settings is not None:
            configured = settings.get_value('preferences', 'typst_executable') or ''
        # 保留原有降级值：命令缺失时由 run() 的 OSError 转成专用缺失提示。
        return toolchain.resolve_executable(configured, 'typst') or 'typst'

    def _extra_arguments(self):
        settings = ServiceLocator.get_settings()
        if settings is None:
            return []
        raw = settings.get_value('preferences', 'typst_arguments') or ''
        if not isinstance(raw, str):
            return []
        try:
            return shlex.split(raw)
        except ValueError:
            return []

    def _font_arguments(self):
        settings = ServiceLocator.get_settings()
        if settings is None:
            return []
        raw = settings.get_value('preferences', 'typst_font_paths') or ''
        if not isinstance(raw, str) or not raw.strip():
            return []
        arguments = []
        for path in toolchain.split_font_directories(raw):
            arguments.extend(['--font-path', os.path.expanduser(path)])
        return arguments

    def get_output_filename(self, query):
        basename = os.path.splitext(os.path.basename(query.tex_filename))[0]
        return os.path.join(os.path.dirname(query.tex_filename), basename + '.pdf')

    def get_build_command(self, query):
        '''返回 (argv, cwd)。cwd 固定为源文件目录，保证相对 include 可解析。'''
        source = os.path.abspath(query.tex_filename)
        output = self.get_output_filename(query)
        argv = [self._executable(), 'compile', '--diagnostic-format', 'short']
        argv.extend(self._font_arguments())
        argv.extend(self._extra_arguments())
        argv.extend([source, output])
        # Flatpak 下 typst 在宿主上，需要 flatpak-spawn --host 转出去；
        # 沙盒内可见的路径（随包捆绑的 typst）原样返回。
        return sandbox.spawn_argv(argv), os.path.dirname(source)

    # ---- 执行 ------------------------------------------------------------

    def _kill(self):
        process = self.process
        self.process = None
        if process is None:
            return
        with self._stopping_lock:
            self._stopping.append(process)
        try:
            process.kill()
        except OSError:
            pass

        def _reap():
            try:
                process.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                pass
            finally:
                with self._stopping_lock:
                    if process in self._stopping:
                        self._stopping.remove(process)

        threading.Thread(target=_reap, daemon=True).start()

    def _wait_for_stopping(self, timeout=5):
        with self._stopping_lock:
            processes = list(self._stopping)
        for process in processes:
            try:
                process.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, OSError):
                pass

    def stop_running(self):
        self._kill()

    def run(self, query):
        self._wait_for_stopping()
        argv, cwd = self.get_build_command(query)
        env = os.environ.copy()
        # 避免诊断里混入 ANSI 颜色，解析器只认纯文本。
        env['NO_COLOR'] = '1'
        try:
            process = popen_no_window(
                argv, cwd=cwd, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors='replace')
        except (FileNotFoundError, OSError):
            with query.build_result_lock:
                query.build_result = {
                    'error': 'interpreter_missing',
                    'error_arg': 'typst',
                }
            return
        self.process = process

        output, _ = process.communicate()
        returncode = process.returncode
        # 用局部引用判断：停止/被新构建取代时 _kill 已把 self.process 置
        # None 或换成了新进程。若这里无条件写 None，会把新构建的进程引用
        # 清掉（新一轮从此杀不掉），旧代码读 self.process.returncode 还会
        # 在竞态里 AttributeError 并被误报成"Typst could not be started"。
        if self.process is process:
            self.process = None
        output = output or ''

        log_messages, error_count, warning_count = typst_log_parser.parse_short_diagnostics(
            output, query.tex_filename)
        pdf_filename = self.get_output_filename(query)

        # 退出码 0 但 PDF 不存在/为空：合成一条错误，避免 UI 误报成功。
        if returncode == 0 and not self._is_valid_pdf(pdf_filename):
            log_messages.setdefault(
                os.path.abspath(query.tex_filename),
                {'error': list(), 'warning': list(), 'badbox': list()}
            )['error'].append((None, -1, 'typst did not produce a PDF'))
            error_count += 1

        if error_count > 0:
            pdf_filename = None

        with query.build_result_lock:
            query.build_result = {
                'pdf_filename': pdf_filename if returncode == 0 else None,
                'tex_filename': query.tex_filename,
                'has_synctex_file': False,
                'log_messages': log_messages,
                'bibtex_log_messages': {'error': list(), 'warning': list(), 'badbox': list()},
                'error_count': error_count,
                'warning_count': warning_count,
            }

    @staticmethod
    def _is_valid_pdf(filename):
        try:
            if not os.path.isfile(filename) or os.path.getsize(filename) < 5:
                return False
            with open(filename, 'rb') as pdf:
                return pdf.read(5) == b'%PDF-'
        except OSError:
            return False
