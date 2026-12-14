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

import os.path
import subprocess

import setzer.document.build_system.builder.builder_build as builder_build
from setzer.app.service_locator import ServiceLocator
from setzer.helpers.decode_output import decode_process_output
from setzer.helpers import sandbox, synctex_query
from setzer.helpers.synctex_folder import synctex_folder


class BuilderBackwardSync(builder_build.BuilderBuild):

    def __init__(self):
        builder_build.BuilderBuild.__init__(self)

        self.config_folder = ServiceLocator.get_config_folder()
        # Input 不限于 .tex：\lstinputlisting 等引入的 .m/.py 文件、bbl/bib
        # 也会出现在 synctex 记录里，限定 .tex 会让点击这些内容毫无反应。
        self.backward_synctex_regex = ServiceLocator.get_regex_object(r'\nOutput:.*\nInput:(.*)\nLine:([0-9]+)\nColumn:(?:[0-9]|-)+\nOffset:(?:[0-9]|-)+\nContext:.*\n')

        self.process = None

    def run(self, query):
        if getattr(query, 'force_building_to_stop', False):
            return
        if not query.can_sync:
            query.backward_sync_result = None
            return

        synctex_dir = synctex_folder(self.config_folder, query.tex_filename)
        arguments = ['synctex', 'edit', '-o']
        # PDF 路径映射进查询目录：synctex CLI 优先读 PDF 旁边的 gz，输出
        # 目录与源码目录重合时影子 gz 会被 phitex 粗记录遮蔽（见 query_pdf_path）。
        pdf_path = synctex_query.query_pdf_path(
            os.path.splitext(query.tex_filename)[0] + '.pdf', synctex_dir)
        arguments.append(str(query.backward_sync_data['page']) + ':' + str(query.backward_sync_data['x']) + ':' + str(query.backward_sync_data['y']) + ':' + pdf_path)
        arguments.append('-d')
        arguments.append(synctex_dir)
        arguments = sandbox.host_fallback_argv(arguments)
        try:
            process = builder_build.popen_no_window(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            self.cleanup_files(query)
            self.throw_build_error(query, 'interpreter_not_working', 'synctex missing')
            return
        # 暴露给 stop_running 以便外部中止；本方法用局部 process 操作，
        # 避免 stop_running 置 self.process=None 后 wait/communicate 崩。
        self.process = process
        if getattr(query, 'force_building_to_stop', False):
            self.stop_running()
            return

        result = None
        if process != None:
            # 与正向查询一致：无超时 wait/communicate 会让挂起的 synctex
            # 永久占住构建 worker。超时后终止并返回无结果。
            try:
                stdout = process.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    stdout = process.communicate(timeout=2)[0]
                except (OSError, subprocess.TimeoutExpired):
                    stdout = b''
            # 三级容错解码（UTF-8 → 系统代码页 → replace）：synctex 出错时
            # 在中文 Windows 上输出 GBK 文本，硬按 UTF-8 解码会抛
            # UnicodeDecodeError 使后台线程崩溃（Windows 用户实测报告）。
            raw = decode_process_output(stdout)
            self.process = None

            match = self.backward_synctex_regex.search(raw)
            if match != None and match.group(1):
                result = dict()
                result['filename'] = match.group(1)
                result['line'] = max(int(match.group(2)) - 1, 0)
                result['word'] = query.backward_sync_data['word']
                result['context'] = query.backward_sync_data['context']
                result['pdf_line_offset'] = query.backward_sync_data.get('pdf_line_offset')
                result['pdf_line_text'] = query.backward_sync_data.get('pdf_line_text')

        query.backward_sync_result = result

    def stop_running(self):
        if self.process != None:
            self.process.kill()
            self.process = None
