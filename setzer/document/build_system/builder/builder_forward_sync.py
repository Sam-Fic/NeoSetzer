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


class BuilderForwardSync(builder_build.BuilderBuild):

    def __init__(self):
        builder_build.BuilderBuild.__init__(self)

        self.config_folder = ServiceLocator.get_config_folder()

        self.process = None

    def run(self, query):
        if getattr(query, 'force_building_to_stop', False):
            return
        query.forward_sync_origins = False
        # PhiTeX live：优先用 watch 自己的 glyph origins（`session where
        # --at`）。它与内置 viewer 的 follow 同源，行号准确，且不需要
        # synctex。查不到（空行/注释行、子文件在 watch root 外、watch 已
        # 死）再落回下面的 synctex CLI + 修复链。
        session = getattr(query, 'phitex_session', None)
        if session is not None:
            rectangle = session.where_at(
                query.forward_sync_data['filename'],
                int(query.forward_sync_data['line']))
            if rectangle is not None:
                query.forward_sync_origins = True
                query.forward_sync_result = [rectangle]
                return

        if not query.can_sync:
            query.forward_sync_result = None
            return

        synctex_dir = synctex_folder(self.config_folder, query.tex_filename)
        arguments = ['synctex', 'view', '-i']
        arguments.append(str(query.forward_sync_data['line']) + ':' + str(query.forward_sync_data['line_offset']) + ':' + query.forward_sync_data['filename'])
        arguments.append('-o')
        # PDF 路径映射进查询目录：synctex CLI 优先读 PDF 旁边的 gz，输出
        # 目录与源码目录重合时影子 gz 会被 phitex 粗记录遮蔽（见 query_pdf_path）。
        arguments.append(synctex_query.query_pdf_path(
            os.path.splitext(query.tex_filename)[0] + '.pdf', synctex_dir))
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
        rectangles = list()
        if process != None:
            # communicate 同时排空 stdout/stderr。外部 synctex 挂起时不能无限
            # 占住唯一的 build worker；超时后杀进程并放弃本次查询。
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
            # 解析交给 synctex_query.parse_view_output：增量编译的改动高亮
            # 要做同一次查询，两处各存一份输出正则迟早漂移。
            rectangles = synctex_query.parse_view_output(raw)

        if len(rectangles) > 0:
            query.forward_sync_result = rectangles
        else:
            query.forward_sync_result = None

    def stop_running(self):
        if self.process != None:
            self.process.kill()
            self.process = None


