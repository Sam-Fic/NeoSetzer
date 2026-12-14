#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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
# along with this program. If not, see <http://www.gnu.org/licenses/>

import os
import os.path
import re
import subprocess

import setzer.document.build_system.builder.builder_build as builder_build
from setzer.helpers import sandbox


# biber 的 .blg 与终端输出都是 "LEVEL - message" 格式。这里只收
# ERROR/WARN/FATAL；末尾的 "INFO - ERRORS: 1" 是汇总，不能再算一条消息。
_BIBER_LOG_ITEM_REGEX = re.compile(r'^(ERROR|WARN|FATAL)\s*-\s*(.*)$')
_ANSI_ESCAPE_REGEX = re.compile(r'\x1b\[[0-9;]*m')


class BuilderBuildBiber(builder_build.BuilderBuild):

    def __init__(self):
        builder_build.BuilderBuild.__init__(self)

    def run(self, query):
        self._wait_for_terminating()
        tex_filename = query.tex_filename
        filename = os.path.splitext(os.path.basename(tex_filename))[0]

        arguments = ['biber']
        arguments.append(filename)

        query.biber_data['ran_on_files'].append(filename)

        custom_env = builder_build.build_env()
        source_directory = os.path.dirname(tex_filename)
        custom_env['BIBINPUTS'] = source_directory + os.pathsep + custom_env.get('BIBINPUTS', '')
        log_filename = self.get_output_filename(query, '.blg')
        # 不把上一轮的 .blg 留给本轮：biber 在写出日志前就失败（缺 Perl
        # 模块、包装脚本损坏）时，旧日志会被当成这次构建的证据。
        try: os.remove(log_filename)
        except OSError: pass
        try:
            process = builder_build.popen_group(
                sandbox.host_fallback_argv(arguments),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=self.get_output_directory(query), env=custom_env)
        except FileNotFoundError:
            self.cleanup_files(query)
            self.throw_build_error(query, 'interpreter_not_working', 'biber missing')
            return
        self.process = process
        if query.force_building_to_stop:
            self.stop_running()
            return
        # 必须读走子进程输出：biber 启动期失败时不会写 .blg，真正原因只
        # 在输出里；只 wait() 在输出超过管道缓冲区时还会把构建卡死。
        output, _ = process.communicate()
        returncode = process.returncode
        if self.process is process:
            self.process = None
        if query.force_building_to_stop:
            return

        self.parse_biber_log(query, log_filename)
        if returncode not in (0, None) and not query.biber_log_messages['error']:
            # .blg 没有 ERROR 行却以非零状态退出时补一条：否则后续 LaTeX
            # 可能照样产出 PDF，整次构建被误报为成功。
            query.biber_log_messages['error'].append(
                ('Error', -1, self._describe_biber_failure(returncode, output)))

        query.jobs.insert(0, 'build_latex')

    def stop_running(self):
        process = self.process
        self.process = None
        if process is not None:
            self._terminate_async(process)

    def parse_biber_log(self, query, log_filename):
        query.biber_log_messages = {'error': list(), 'warning': list(), 'badbox': list()}
        try:
            with open(log_filename, 'rb') as log_file:
                text = log_file.read().decode('utf-8', errors='replace')
        except OSError:
            return

        for line in text.lstrip('\ufeff').splitlines():
            match = _BIBER_LOG_ITEM_REGEX.match(line)
            if match is None:
                continue
            message = match.group(2).strip()
            if not message:
                continue
            if match.group(1) == 'WARN':
                query.biber_log_messages['warning'].append(('Warning', -1, message))
            else:
                query.biber_log_messages['error'].append(('Error', -1, message))

    @staticmethod
    def _describe_biber_failure(returncode, output):
        if isinstance(output, bytes):
            output = output.decode('utf-8', errors='replace')
        output = _ANSI_ESCAPE_REGEX.sub('', output or '')
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        # 启动期崩溃（缺 Perl 模块等）的输出往往夹着大量普通行；优先保留
        # 带诊断线索的行，避免最后三行只剩 "END failed..." 这类收尾噪音。
        markers = ('error', 'fatal', "can't locate", 'failed', 'not found')
        interesting = [line for line in lines
                       if any(marker in line.lower() for marker in markers)]
        details = ' '.join((interesting or lines)[-3:])[:500]
        if details:
            return 'Biber exited with status {}: {}'.format(returncode, details)
        return 'Biber exited with status {} without reporting an error.'.format(returncode)


