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
import sys
import shutil
import subprocess
import threading
import time
from operator import itemgetter

import setzer.document.build_system.builder.builder_build as builder_build
import setzer.helpers.sandbox as sandbox
import setzer.document.build_system.latex_log_parser.latex_log_parser as latex_log_parser
import setzer.document.build_system.phitex_session.phitex_session as phitex_session
import setzer.document.build_system.shadow_synctex.shadow_synctex as shadow_synctex
from setzer.app.service_locator import ServiceLocator
from setzer.helpers.synctex_folder import synctex_folder


class BuilderBuildLaTeX(builder_build.BuilderBuild):

    def __init__(self):
        builder_build.BuilderBuild.__init__(self)

        self.config_folder = ServiceLocator.get_config_folder()
        self.latex_log_parser = latex_log_parser.LaTeXLogParser()
        # PhiTeX 的增量图活在常驻 watch 进程里，builder 与文档同生命周期，
        # 故 session 挂在 builder 实例上天然做到每文档一个。
        self.phitex_session = None
        # 影子 synctex 运行器（phitex 呈现 + 原生引擎后台精确定位），
        # 与 session 同生命周期；最近一次构建的输出目录供开关切换时重建。
        self.shadow_runner = None
        self.last_output_directory = None

    def get_build_command(self, query, output_directory):
        '''按引擎拼装完整构建命令 argv（含 tex 文件名）。

        返回参数列表而不是 shell 字符串：文件名与输出目录都可能包含空格、
        &、|、^ 等字符，只有不经过 shell 才能保证它们始终是路径而不是命令
        分隔符（Windows 的 cmd.exe 尤其如此）。

        从 run() 抽出，使各引擎的参数形态可被单测逐一断言而不必真起子进程。
        '''
        build_command_defaults = dict()
        enable_synctex = query.build_data.get('enable_synctex', True)
        if enable_synctex:
            build_command_defaults['pdflatex'] = ['pdflatex', '-synctex=1', '-interaction=nonstopmode']
            build_command_defaults['xelatex'] = ['xelatex', '-synctex=1', '-interaction=nonstopmode']
            build_command_defaults['lualatex'] = ['lualatex', '--synctex=1', '--interaction=nonstopmode']
            build_command_defaults['tectonic'] = ['tectonic', '--synctex', '--keep-logs']
        else:
            build_command_defaults['pdflatex'] = ['pdflatex', '-interaction=nonstopmode']
            build_command_defaults['xelatex'] = ['xelatex', '-interaction=nonstopmode']
            build_command_defaults['lualatex'] = ['lualatex', '--interaction=nonstopmode']
            build_command_defaults['tectonic'] = ['tectonic', '--keep-logs']

        # 项目额外参数在 build_system 里已拆成 token；旧的字符串形式仍被
        # 现有调用方/测试使用，这里兼容拆一次（不再交给 shell 解释）。
        extra_arguments = query.build_data.get('additional_arguments') or ()
        if isinstance(extra_arguments, str):
            extra_arguments = extra_arguments.split()
        else:
            extra_arguments = list(extra_arguments)

        latex_interpreter = query.build_data['latex_interpreter']
        if latex_interpreter == 'tectonic':
            build_command = list(build_command_defaults[latex_interpreter])
            build_command += ['--outdir', output_directory, query.tex_filename]
        elif latex_interpreter == 'phitex':
            # PhiTeX 一次调用就完成 latexmk 的全部编排（重跑到不动点、BibTeX、
            # biber、makeindex 全部在进程内跑），且 PDF 与 pdflatex 逐字节一致，
            # 因此既不套 latexmk（否则双重编排）也不拆多遍 job。参数形态与
            # texlive 引擎不同：输出目录是 -o/--output-dir、SynTeX 是 --synctex
            # 开关、文件名是位置参数。引擎默认由文档自行决定（fontspec →
            # xelatex），也可由 % !TEX program 注释或 phitex.toml 指定；
            # NeoSetzer 显式选择了引擎（pdflatex/xelatex）时以 --engine 覆盖。
            # lualatex 尚不支持。
            build_command = ['phitex', 'build'] + extra_arguments
            phitex_engine = query.build_data.get('phitex_engine', 'auto')
            if phitex_engine in ('pdflatex', 'xelatex'):
                build_command += ['--engine', phitex_engine]
            build_command += ['-o', output_directory]
            if enable_synctex:
                build_command += ['--synctex']
            build_command += [query.tex_filename]
        elif query.build_data['use_latexmk'] and sandbox.which_on_host('latexmk') is not None:
            # 构建时再探测一次 latexmk 是否可用：use_latexmk 默认开启后，
            # 未安装 latexmk 的用户第一次编译不应撞上报错——原实现里
            # latexmk 引发的 FileNotFoundError 会以用户所选引擎的名字弹
            # 「解释器缺失」对话框，误导用户去排查本已可用的引擎。此处
            # 条件不满足即静默回退到下方 else 的直连引擎路线（仅本次构建）；
            # latexmk 可用性探测与偏好开关回写仍由 Preferences 页的异步
            # 检测负责（page_build_system._detect_interpreters）。
            if query.build_data.get('output_chain') == 'pdfps':
                # PS 路线（上游 issue #223）：latex → dvips → ps2pdf。
                # PSTricks/psfrag 等宏包的作图/文字替换代码以 \special{ps:...}
                # 形式只在 PostScript 阶段被 dvips/ghostscript 解释，直出 PDF
                # 引擎会静默丢弃它们。此时用户选的引擎被忽略：PS 路线只能从
                # DVI 出发，latexmk 底层固定用 latex（-pdfps 隐含该编排）。
                # 最终产物仍是 jobname.pdf（ps2pdf 输出），下游预览/SyncTeX/
                # 产物校验逻辑无需改动。
                interpreter_option = 'pdfps'
            elif latex_interpreter == 'pdflatex':
                interpreter_option = 'pdf'
            else:
                interpreter_option = latex_interpreter
            build_command = ['latexmk', '-' + interpreter_option]
            if enable_synctex:
                build_command += ['-synctex=1']
            build_command += ['-interaction=nonstopmode'] + extra_arguments
            build_command += ['-output-directory=' + output_directory,
                              query.tex_filename]
        else:
            build_command = list(build_command_defaults[latex_interpreter])
            build_command += extra_arguments
            build_command += ['-output-directory=' + output_directory,
                              query.tex_filename]
        return build_command

    def run(self, query):
        # 停止/被新构建取代后 worker 可能才排到执行：直接退出，别起进程。
        if query.force_building_to_stop:
            return
        # 上一轮停止的进程可能还在后台终止：等它退出再 spawn，避免并发写
        # 同一批 .aux/.pdf（等待发生在 worker 线程，不影响 UI）。
        self._wait_for_terminating()
        enable_synctex = query.build_data.get('enable_synctex', True)
        latex_interpreter = query.build_data['latex_interpreter']
        output_directory = self.get_output_directory(query)
        self.last_output_directory = output_directory
        # 本轮构建开始前磁盘上 PDF 的指纹（mtime_ns + 大小）。失败时据此
        # 区分"本轮写出/写坏的残骸"与"上一次成功、这轮根本没动过"的旧产物。
        previous_pdf_signature = self._pdf_signature(
            self.get_output_filename(query, '.pdf'))
        # 换到非 phitex 引擎：影子运行器不再有用（原生 gz 由下方 copy 链
        # 直接覆盖活动位置），收掉避免后台继续跑无谓的原生编译。
        if latex_interpreter != 'phitex' and self.shadow_runner is not None:
            self.shadow_runner.stop()
            self.shadow_runner = None
        try:
            os.makedirs(output_directory, exist_ok=True)
        except OSError:
            self.throw_build_error(query, 'interpreter_not_working',
                                   'output directory unavailable')
            return

        # PhiTeX 走常驻 watch：增量图在进程内存里，每轮构建只做 wait + 取产物。
        # session 起不来（没装 phitex、权限、超时）时静默退回一次性
        # `phitex build`——它同样产出正确 PDF，只是每次冷启动、慢一个量级。
        # 注意能走到下面这行的只有"引擎不可用"：文档有错（wait 退出码 1）会在
        # run_via_phitex_session 里当正常结果返回，不会拆掉 session。
        if latex_interpreter == 'phitex':
            if self._live_build_enabled():
                if self.run_via_phitex_session(query, output_directory, enable_synctex):
                    return
                # 停止恰好发生在 run_via 返回前：别再拆 session、更别退回
                # 一次性冷启动（那正是用户点停止时最不该启动的东西）。
                if query.force_building_to_stop:
                    return
                self.stop_phitex_session()
            else:
                # 用户关掉 live build：已有的 watch 不再有用，收掉再走冷启动路线。
                self.stop_phitex_session()

        if query.force_building_to_stop:
            return

        build_command = self.get_build_command(query, output_directory)

        try:
            self.process = self._spawn_process(build_command, os.path.dirname(query.tex_filename))
        except (FileNotFoundError, OSError):
            self.cleanup_files(query)
            # exec 的是 argv 首项：latexmk 路线缺失的是 latexmk 本身（引擎由
            # latexmk 内部调用，不经 PATH spawn），报 latexmk 而非用户所选
            # 引擎，避免误导（配合上方 which 回退，此分支仅在 which 与 spawn
            # 之间 latexmk 恰好消失的竞态下触达）。
            missing_command = ('latexmk' if build_command and build_command[0] == 'latexmk'
                               else latex_interpreter)
            self.throw_build_error(query, 'interpreter_missing', missing_command)
            return

        # 停止发生在 spawn 之前/之中：进程刚起来也立刻收掉，不能让它写文件。
        if query.force_building_to_stop:
            self.stop_running()
            return

        self._watch_process()

        # 被停止的进程会 poll 退出，不能拿它留下的旧日志当本次结果，更不能
        # 继续复制 synctex / 唤醒影子重编（否则"点了停止又在后台编一次"）。
        if query.force_building_to_stop:
            return

        # parse results
        try:
            if self.parse_build_log(query):
                return
        except FileNotFoundError:
            self.cleanup_files(query)
            self.throw_build_error(query, 'interpreter_not_working', 'log file missing')
            return

        if query.force_building_to_stop:
            return

        if enable_synctex:
            try:
                query.can_sync = self.copy_synctex_file(query)
            except OSError as e:
                # synctex 缓存复制失败（如长文件名导致 OSError: [Errno 36]
                # File name too long）不得中断构建或让 UI 卡死：synctex 仅用于
                # 正向/反向同步，PDF 本身已成功。吞掉异常并标记不可同步，让
                # 构建结果照常返回主线程（否则 _on_query_done 永不被调度，
                # 编译计数器无限增长 = soft-hang）。
                print('NeoSetzer: failed to copy synctex file ({}); sync disabled for this build.'.format(e), file=sys.stderr)
                query.can_sync = False
            if query.can_sync:
                self._after_synctex_copy(query, output_directory, latex_interpreter)
        else:
            query.can_sync = False

        if query.force_building_to_stop:
            return

        self.cleanup_files(query)

        pdf_filename = self.get_output_filename(query, '.pdf')
        if query.error_count > 0:
            # 只清理本轮确实动过的产物。编译在写出 PDF 之前就失败（引擎
            # 启动失败、日志缺失、被中止）时，磁盘上那份仍是上一次成功编译
            # 的结果，删掉会让重载/重启后的预览变成空白，违背"失败时保留
            # 上一次成功 PDF"。
            if (os.path.isfile(pdf_filename)
                    and self._pdf_signature(pdf_filename) != previous_pdf_signature):
                try: os.remove(pdf_filename)
                except OSError: pass
            pdf_filename = None
        # 修复：LaTeX 日志解析器只匹配 `!` 错误行，但 xelatex 的 xdvipdfmx
        # / lualatex 的 fontloader 等子工具链 fatal 错误不会写 `!` 错误
        # （只在 stdout 写 "fatal: ..." 之类），导致 error_count==0 但 PDF
        # 实际没生成/损坏，setzer 误报"成功"。两种 edge case 都覆盖：
        #   1) PDF 文件不存在
        #   2) PDF 文件存在但是空 / 不是合法 PDF（被中断留下的残骸
        #      如 2910 字节无 trailer dictionary）
        # 都合成一个 error 让上层走 Build failed 路径，否则会出现
        # "PDF 预览区提示 build failed" 与 "按钮区 Success!" 互相矛盾的情况。
        elif not self._is_pdf_valid(pdf_filename):
            # 清理残骸，避免下次 build 之前被 Poppler 当成有效 PDF 读
            if os.path.isfile(pdf_filename):
                try: os.remove(pdf_filename)
                except OSError: pass
            query.error_count = 1
            synthesized_msg = self._extract_silent_failure_reason(query)
            # log_messages 项的格式必须与 latex_log_parser.parse_build_log
            # 输出一致：error/warning/badbox 列表中的元素是
            # (error_type_or_None, line_number, text) tuple。set_build_log_items
            # 会读 item[1] (line_number) / item[2] (text)。之前写成 dict
            # 导致 set_build_log_items 在 item[1] 处抛 KeyError: 1。
            query.log_messages = {
                query.tex_filename: {
                    'error': [(None, -1, synthesized_msg)],
                    'warning': [],
                    'badbox': [],
                }
            }
            pdf_filename = None

        with query.build_result_lock:
            query.build_result = {'pdf_filename': pdf_filename, 
                                  'tex_filename': query.tex_filename,
                                  'has_synctex_file': query.can_sync,
                                  'log_messages': query.log_messages,
                                  'bibtex_log_messages': query.bibtex_log_messages,
                                  'biber_log_messages': getattr(query, 'biber_log_messages', None),
                                  'error': None,
                                  'error_arg': None}

    def _live_build_enabled(self):
        '''偏好 phitex_live_build（默认开）：是否用常驻 watch 构建。'''
        try:
            settings = ServiceLocator.get_settings()
            if settings is None:
                return True
            return bool(settings.get_value('preferences', 'phitex_live_build'))
        except Exception:
            return True

    # problems 必须与 status 同构建（见 run_via_phitex_session 的说明）。watch 有
    # "编辑停顿"防抖：内容改回旧字节后要过一阵才会为当前字节重编，这期间
    # `session problems` 报的仍是上一次构建。重问 wait 等它追上，最多几次、每次
    # 很短——绝大多数错配在第一次重问时就对齐了。
    _PROBLEMS_ALIGN_ATTEMPTS = 3
    _PROBLEMS_ALIGN_SLEEP_S = 0.12

    @staticmethod
    def _phitex_status_problems(status):
        '''status 自带的问题列表（与 pdf / errors 同属一次构建），没有则 None。

        它只有 message + severity，没有 file / line，驱动不了波浪线与跳转，所以
        只作兜底；带行号的那份仍要向 `session problems` 要。
        '''
        if not isinstance(status, dict):
            return None
        problems = status.get('problems')
        return problems if isinstance(problems, list) else None

    def _phitex_problems_for_status(self, session, status, query):
        '''返回 (status, problems, stale)。

        problems 只在确认与 status 同构建时才取自 `session problems`；错配时重问
        wait 等 watch 追上，仍对不上就退回 status 自己的列表（宁可丢行号，也
        不能把另一次构建的问题当本次结果）。stale=True 表示这次结果与 session
        最新状态不同步，交给上层补一次重查。
        '''
        if not isinstance(status, dict):
            # `wait --json` 没给出可用对象：只能退回 `session status`，可那是
            # "最后一次构建"，无从证明它读过当前字节——标 stale 让上层补一次重查。
            if query.force_building_to_stop:
                return status, None, False
            status = session.status()
            if query.force_building_to_stop:
                return status, None, False
        status_problems = self._phitex_status_problems(status)
        status_build = status.get('build') if isinstance(status, dict) else None
        payload_getter = getattr(session, 'problems_payload', None)
        attempts = 0
        while True:
            if query.force_building_to_stop:
                return status, status_problems, False
            payload = payload_getter() if callable(payload_getter) else None
            if query.force_building_to_stop:
                return status, status_problems, False
            if not isinstance(payload, dict):
                # 读不到：交给调用方用 status 兜底（同构建，不算不同步）。
                return status, status_problems, False
            problems = payload.get('problems')
            if not isinstance(problems, list):
                return status, status_problems, False
            payload_build = payload.get('build')
            if status_build is None or payload_build is None:
                # 有一边不带 build 号，无从校验：优先用 status 自己的列表（同构建），
                # 它没有时才用这条。无法证明不同步，故不标 stale——否则在读不到
                # build 号的旧版 phitex 上每次编辑都会白排几轮重查。
                if status_problems is not None:
                    return status, status_problems, False
                return status, problems, False
            if payload_build == status_build:
                return status, problems, False
            # 不同构建：watch 可能还没为当前字节重编。重问 wait，等它追上。
            attempts += 1
            if attempts > self._PROBLEMS_ALIGN_ATTEMPTS:
                return status, status_problems, True
            time.sleep(self._PROBLEMS_ALIGN_SLEEP_S)
            waited, new_status = session.build()
            if query.force_building_to_stop:
                return status, status_problems, False
            if not waited or not isinstance(new_status, dict):
                return status, status_problems, True
            status = new_status
            status_problems = self._phitex_status_problems(status)
            status_build = status.get('build')

    def run_via_phitex_session(self, query, output_directory, enable_synctex):
        '''经常驻 watch 跑一轮构建。

        返回 True 表示本次结果已写好；False 表示拿不到 session，调用方退回
        一次性 `phitex build`。

        分寸在于「文档报错」与「引擎不可用」必须分开：wait 的 0 与 1 都表示
        构建已完成（1 只是文档有错——PhiTeX 的日常状态，用户敲了半个
        `\textbf{` 就是这样），只有 2/3 才是 PhiTeX 自己没跑起来。前者按正常
        结果走完、绝不拆 session；后者才重启一次，仍不行才让调用方回退冷启动。
        '''
        if query.force_building_to_stop:
            return True
        session = self.phitex_session
        candidate = phitex_session.PhitexSession(
            query.tex_filename, output_directory, enable_synctex,
            query.build_data['additional_arguments'],
            phitex_engine=query.build_data.get('phitex_engine', 'auto'))
        # 启动期参数变了就必须换一个 watch：正在跑的 session 不会重新读这些
        # 设置，继续复用会表现为"改了没反应"。指纹见 PhitexSession.config_signature。
        if (session is None or session.pid is None
                or session.config_signature != candidate.config_signature):
            self.stop_phitex_session()
            # 先登记再 start：start 最长等 10 分钟，这期间用户点停止必须能
            # 找到在途子命令（stop_running → cancel_active_call）。
            self.phitex_session = candidate
            if not candidate.start():
                self.phitex_session = None
                # start 是被停止打断的 → 当作本轮已处理，别让 run() 去
                # stop_phitex_session（那会连正在冷启动的 watch 一起收掉）。
                return True if query.force_building_to_stop else False
            session = candidate

        # start 可能刚被 stop_building 取消（watch 冷启动最长 10 分钟）：把
        # "本轮已处理"返回给 run()，避免它继续走冷启动或在停顿后再拉起一轮。
        if query.force_building_to_stop:
            return True

        waited, status = session.build()
        if query.force_building_to_stop:
            return True
        if not waited:
            session = self._revive_phitex_session(
                query, output_directory, enable_synctex, session)
            if query.force_building_to_stop:
                return True
            if session is None:
                return False
            waited, status = session.build()
            if query.force_building_to_stop:
                return True
            if not waited:
                return False

        # 单一事实来源：status 就是"读过当前磁盘字节的那次构建"。problems 必须与
        # 它同构建才能用——`wait` 按内容 hash 命中旧构建（把写坏的那行删掉、内容
        # 回到曾经编译成功的字节时就是如此），而 `session problems` 永远报"最后
        # 一次构建"且没有任何选项能锁定 build 号。混用会让 error_count 来自另一次
        # 构建：改对后仍报旧错误（自动编译看起来"没重编"），或对有错的文档报成功
        # 并交付旧 PDF。
        status, problems, stale = self._phitex_problems_for_status(
            session, status, query)
        if query.force_building_to_stop:
            return True
        succeeded = phitex_session.build_succeeded(status)
        if problems is None:
            # `session problems` 与 status 的问题列表都读不到时用同一次构建的
            # status 兜底（它本来就带 errors / ok，实测 phitex 1.0.2 起）。这里
            # 绝不能 return False——调用方会据此停掉 session、退回一次性冷启动，
            # 而报错后的下一键又要全量重编，实时预览就此断档，正是要修的症状。
            if succeeded is True:
                problems = []
            else:
                # 连错误数都读不到时按失败处理：宁可让预览停在上一版，
                # 也不要把一份可能残缺的 PDF 当成本次成功的结果。
                problems = [{'kind': 'error', 'severity': 'error',
                             'message': 'PhiTeX reported a failed build '
                                        'without a problem list.'}]

        root = status.get('root') if isinstance(status, dict) else None
        query.log_messages = phitex_session.to_log_messages(
            problems, root, query.tex_filename)
        query.error_count = sum(len(items['error'])
                                for items in query.log_messages.values())
        # status 自己说这次构建有错、问题列表里却一条错误都没有时绝不能当成功：
        # 列表可能被摘要化，或来自无法校验的通道。
        if succeeded is False and query.error_count == 0:
            query.error_count = 1
            query.log_messages = {
                query.tex_filename: {
                    'error': [(None, -1, 'PhiTeX reported errors for this '
                                         'build without an error entry.')],
                    'warning': [],
                    'badbox': [],
                }
            }

        # 记下本次结果对应的构建号，以及它是否与 session 最新状态不同步：后者由
        # BuildSystem 交给 AutoBuild 补一次重查（自动编译只由用户编辑触发，一次
        # 不同步的结果会一直停在那儿，直到用户手动 F5）。
        query.phitex_build_number = (status.get('build')
                                     if isinstance(status, dict) else None)
        query.phitex_result_stale = bool(stale)

        # 有错误时不把 PDF 交给预览（与其它引擎一致，由上层标为 stale）。
        # 与直连路线的差别是这里绝不删文件：那是 watch 自己维护的产物，删掉
        # 只会让下一个增量构建多做一轮无谓的完整写出。
        pdf_filename = None
        if query.error_count == 0:
            # status['pdf'] 显式为 null = 这次构建没产出 PDF：此时不许退到
            # `session pdf`，它物化的是输出目录里上一次成功的旧 PDF。
            materialize = not (isinstance(status, dict)
                               and 'pdf' in status
                               and status.get('pdf') is None)
            pdf_filename = session.pdf_path(status, materialize=materialize)
            if query.force_building_to_stop:
                return True
            if not self._is_pdf_valid(pdf_filename):
                synthesized_msg = self._extract_silent_failure_reason(query)
                query.error_count = 1
                query.log_messages = {
                    query.tex_filename: {
                        'error': [(None, -1, synthesized_msg)],
                        'warning': [],
                        'badbox': [],
                    }
                }
                pdf_filename = None

        # 本次构建的 PDF 交给预览时，记下 live session：随后的 forward_sync
        # job 用 `session where --at`（glyph origins）定位，不再走 synctex。
        # 有错误时 PDF 不交给预览，也就没有可同步的目标。
        query.phitex_session = session if pdf_filename is not None else None

        query.can_sync = False
        if enable_synctex and pdf_filename is not None:
            try:
                query.can_sync = self.copy_synctex_file(query)
            except OSError as e:
                print('NeoSetzer: failed to copy synctex file ({}); sync disabled for this build.'.format(e), file=sys.stderr)
                query.can_sync = False
            if query.can_sync:
                # gz 仍保留给批注锚定/选区映射；但 live 模式下同步已改走
                # origins，影子重编（原生引擎后台重跑）不再需要。顺手收掉
                # 一次性模式可能遗留的运行器。
                if self.shadow_runner is not None:
                    self.shadow_runner.stop()
                    self.shadow_runner = None
                self._after_synctex_copy(query, output_directory, 'phitex',
                                         run_shadow=False)

        if query.force_building_to_stop:
            return True

        # do_cleanup 在 live 模式下故意不执行：watch 的增量图依赖输出目录里的
        # .aux/.toc/.bbl，删掉等于下一轮必然完整重跑，正好丢掉本模式的意义。
        with query.build_result_lock:
            query.build_result = {'pdf_filename': pdf_filename,
                                  'tex_filename': query.tex_filename,
                                  'has_synctex_file': query.can_sync,
                                  'log_messages': query.log_messages,
                                  'bibtex_log_messages': query.bibtex_log_messages,
                                  'biber_log_messages': getattr(query, 'biber_log_messages', None),
                                  'error': None,
                                  'error_arg': None}
        return True

    def _revive_phitex_session(self, query, output_directory, enable_synctex,
                               session):
        '''wait 失败（退出码 2/3）后尽力救回常驻 watch，返回可用的 session 或 None。

        先分辨它是不是真的死了：`session status` 返回 0/1 说明 watch 活着，
        wait 只是没等到（超时）——此时重启等于白丢整张增量图，交给调用方在
        同一个 session 上再等一次即可。真死了才重建：重建要走一次全量，但
        至少保住了"之后每键都是增量"的节奏；直接回退一次性 `phitex build`
        会让每一键都冷启动，那才是用户感知到的"报错后变慢/停摆"。
        '''
        if query.force_building_to_stop:
            return None
        if session.alive():
            return session
        # alive() 在途时被停止打断：别再重建 watch。
        if query.force_building_to_stop:
            return None
        self.stop_phitex_session()
        candidate = phitex_session.PhitexSession(
            query.tex_filename, output_directory, enable_synctex,
            query.build_data['additional_arguments'],
            phitex_engine=query.build_data.get('phitex_engine', 'auto'))
        # 同 run_via_phitex_session：start 期间也要能被停止打断。
        self.phitex_session = candidate
        if not candidate.start():
            self.phitex_session = None
            return None
        return candidate

    def stop_phitex_session(self):
        '''结束本文档的常驻 watch（文档关闭、换引擎时调用）。'''
        if self.phitex_session is not None:
            self.phitex_session.stop()
            self.phitex_session = None
        if self.shadow_runner is not None:
            self.shadow_runner.stop()
            self.shadow_runner = None

    def _after_synctex_copy(self, query, output_directory, interpreter,
                            run_shadow=True, engine=None):
        '''synctex 复制成功后的影子链路：标记活动 gz 来源并唤醒运行器。

        mark_phitex_source 与开关无关每次都调——上次会话留下的 shadow
        sidecar 若不被本次覆盖，会把 phitex/原生 gz 误标成精确数据。

        live 模式传 run_shadow=False：同步已走 origins，不再需要原生引擎
        后台重编；gz 只留给仍读 synctex 的批注/选区映射。
        engine 是本次主构建的显式 PhiTeX 引擎；缺省从 query 的构建数据取。
        '''
        folder = synctex_folder(self.config_folder, query.tex_filename)
        shadow_synctex.mark_phitex_source(folder, query.tex_filename)
        if (run_shadow and interpreter == 'phitex'
                and shadow_synctex.setting_enabled()):
            self._shadow_runner_for(query, output_directory,
                                    engine).notify_dirty()

    def _shadow_runner_for(self, query, output_directory, engine=None):
        output_directory = output_directory or os.path.dirname(query.tex_filename)
        if engine is None:
            engine = query.build_data.get('phitex_engine', 'auto')
        override_engine = engine if engine in ('pdflatex', 'xelatex') else None
        runner = self.shadow_runner
        if (runner is None or runner.stopped
                or runner.tex_filename != query.tex_filename
                or runner.output_directory != output_directory
                or runner.engine != override_engine):
            if runner is not None:
                runner.stop()
            folder = synctex_folder(self.config_folder, query.tex_filename)
            runner = shadow_synctex.ShadowSynctexRunner(
                query.tex_filename, output_directory, folder,
                on_installed=self._on_shadow_synctex_installed,
                engine=override_engine)
            self.shadow_runner = runner
        return runner

    def _on_shadow_synctex_installed(self):
        '''影子 gz 安装完成（GLib.idle_add 回主线程）：重算各打开文档的
        can_sync——新鲜度门控随 sidecar 翻转，按钮/跳转即时恢复。'''
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            for document in workspace.open_latex_documents:
                build_system = getattr(document, 'build_system', None)
                if build_system is not None:
                    build_system.update_can_sync()
        return False

    def _spawn_process(self, build_command, cwd):
        '''跨平台启动 LaTeX 构建进程。

        build_command 是参数列表，直接交给 Popen：不经 shell（Windows 上
        也不再用 shell=True/cmd.exe），文件名或输出目录里的 &、|、^ 等字符
        不会被解释成命令分隔符。Windows 仍设 CREATE_NO_WINDOW 避免弹出
        控制台窗口。
        env 经 build_env 注入 TEXMFHOME（issue #182），其余继承父进程。

        一律放进独立进程组（见 builder_build.group_popen_kwargs）：
        latexmk 会 spawn pdflatex，只 terminate 父进程会留下继续写文件的
        孤儿；进程组/进程树才能被 terminate_process_tree 整体收掉。
        '''
        if sys.platform == 'win32':
            return subprocess.Popen(
                build_command, cwd=cwd, env=builder_build.build_env(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=1, text=True, encoding='utf-8',
                errors='replace', **builder_build.group_popen_kwargs())
        else:
            # 沙盒内优先（latexmk / pdflatex 来自 texlive 扩展），沙盒里没有的
            # 引擎（tectonic）才经 flatpak-spawn --host 去宿主跑。
            return subprocess.Popen(
                sandbox.host_fallback_argv(build_command),
                cwd=cwd, env=builder_build.build_env(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=1, text=True, encoding='utf-8', errors='replace',
                **builder_build.group_popen_kwargs())

    def _watch_process(self):
        '''监控构建进程输出，复刻原 pexpect 逻辑：
        - 正常输出（逐行到达）→ 继续
        - 20 秒无新输出且已出现 `!` 错误行 → 终止进程（LaTeX 卡死）
        - 进程结束（EOF）→ 退出循环

        用守护线程逐行读取 stdout，主线程轮询检测停滞。

        进程对象绑定到局部变量 process，全程不再读 self.process：
        stop_running（主线程）会把 self.process 置 None，若此处仍用
        self.process.poll() 会触发 AttributeError: 'NoneType' object
        has no attribute 'poll'。局部引用指向同一进程对象，stop_running
        的 terminate() 会让 process.poll() 返回退出码，循环正常退出。'''
        process = self.process
        if process is None:
            return

        output_lines = []
        error_detected = False

        def reader():
            try:
                for line in process.stdout:
                    output_lines.append(line)
            except Exception:
                pass

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()

        last_line_count = 0
        last_change_time = time.time()
        stall_timeout = 20  # 与原 pexpect timeout 一致

        while True:
            if process.poll() is not None:
                reader_thread.join(timeout=2)
                break

            time.sleep(0.5)

            current_count = len(output_lines)
            if current_count > last_line_count:
                last_line_count = current_count
                last_change_time = time.time()
                if not error_detected:
                    for line in output_lines:
                        if line.startswith('!'):
                            error_detected = True
                            break
            elif time.time() - last_change_time > stall_timeout:
                if error_detected:
                    builder_build.terminate_process_tree(process, timeout=5)
                    break
                # 无错误但停滞：重置计时器继续等（大文档编译可能较慢）
                last_change_time = time.time()

        # 确保进程结束 + 管道关闭
        try:
            process.wait(timeout=5)
        except Exception:
            builder_build.terminate_process_tree(process)
        try: process.stdout.close()
        except Exception: pass

    def stop_running(self):
        '''中止当前构建，且不阻塞 GTK 主线程。

        传统引擎/一次性 phitex 的进程树交给后台线程收尾（terminate 后
        wait 最多 3 秒，直接在主线程做会冻结 UI）。PhiTeX live 在途的不是
        self.process，而是 session 里的 `phitex session wait` 子进程，交给
        cancel_active_call；否则 worker 要等 wait 自己返回（增量数十毫秒，
        冷启动/全量可能数分钟），按钮会一直停在"正在停止"。
        '''
        process = self.process
        self.process = None
        if process is not None:
            self._terminate_async(process)
        session = self.phitex_session
        if session is not None:
            session.cancel_active_call()

    def parse_build_log(self, query):
        query.log_messages = list()
        query.error_count = 0

        log_items = self.latex_log_parser.parse_build_log(
            query.tex_filename, self.get_output_directory(query))
        additional_jobs = self.latex_log_parser.get_additional_jobs(log_items, query)

        for job in additional_jobs:
            query.jobs.insert(0, job)
            return True

        for filename, items in log_items.items():
            query.error_count += len(items['error'])
            items['error'].sort(key=itemgetter(1))
            items['warning'].sort(key=itemgetter(1))
            items['badbox'].sort(key=itemgetter(1))
        query.log_messages = log_items

        return False

    def copy_synctex_file(self, query):
        move_from = self.get_output_filename(query, '.synctex.gz')
        folder = synctex_folder(self.config_folder, query.tex_filename)
        move_to = os.path.join(folder, os.path.splitext(os.path.basename(query.tex_filename))[0] + '.synctex.gz')

        if not os.path.exists(folder):
            os.makedirs(folder)

        if self.phitex_session is not None:
            # PhiTeX 的 watch 先落 PDF，约 30ms 后才写 .synctex.gz。等待
            # 返回后立刻 copy 会拿到上一轮编译的 synctex（跳转位置整体
            # 偏移一次编译），或者文件还没生成而 copy 失败——can_sync
            # 变 False，Ctrl+点击完全没反应。等它追平 PDF 的 mtime 再复制。
            pdf_filename = self.get_output_filename(query, '.pdf')
            deadline = time.time() + 0.5
            while time.time() < deadline:
                try:
                    if os.path.getmtime(move_from) >= os.path.getmtime(pdf_filename):
                        break
                except OSError:
                    pass
                time.sleep(0.01)

        try: shutil.copyfile(move_from, move_to)
        except (FileNotFoundError, OSError): return False
        else: return True

    @staticmethod
    def _pdf_signature(pdf_filename):
        '''PDF 文件的 (mtime_ns, size) 指纹；不存在或不可读返回 None。

        只用于判断"本轮构建是否动过这个文件"，不承担有效性校验。'''
        try:
            stat = os.stat(pdf_filename)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _is_pdf_valid(self, pdf_filename):
        '''轻量级 PDF 有效性检查：文件存在 + 非空 + 头部 %PDF- + 末尾 %%EOF。

        单看 %PDF- 头会被 xdvipdfmx "写完头部就崩" 的残骸骗过（实测
        2910 字节：头是 %PDF-1.7 但无 trailer dictionary）。两个标记
        一起检查，覆盖正常 PDF 必然满足的"有头有尾"。比 Poppler
        解析便宜得多（stat + read head/tail）。'''
        if not isinstance(pdf_filename, str) or not pdf_filename:
            return False
        if not os.path.isfile(pdf_filename):
            return False
        try:
            size = os.path.getsize(pdf_filename)
            # 合法 PDF 至少几十字节（%PDF-1.7\n...%%EOF\n），低于 32 字节
            # 几乎肯定是残骸。
            if size < 32:
                return False
            with open(pdf_filename, 'rb') as f:
                head = f.read(5)
                # 末尾 1KB 内必须能找到 %%EOF（PDF spec 允许 EOF marker
                # 前有若干空白，但不会在 1KB 之外）。这样既不读全文件，
                # 又能可靠识别"写到一半被中断"的截断文件。
                f.seek(max(0, size - 1024))
                tail = f.read()
            return head == b'%PDF-' and b'%%EOF' in tail
        except OSError:
            return False

    def _extract_silent_failure_reason(self, query):
        '''engine 退出 0 但 PDF 没生成时，从 .log 末尾 / stdout 抓取错误线索。

        xelatex 的 xdvipdfmx 致命错误不会出现在 LaTeX 日志的 `!` 错误里，
        但会写进 .log 末尾（"xdvipdfmx:fatal: ..."）。在无 .log 或
        无匹配时回落到通用提示，避免用户面对一个空错误。'''
        log_path = self.get_output_filename(query, '.log')
        try:
            with open(log_path, 'rb') as f:
                # 只读末尾 8KB 避免大日志拖累
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 8192))
                tail = f.read().decode('utf-8', errors='replace')
        except (OSError, FileNotFoundError):
            return _('No PDF file was produced. The LaTeX engine exited with code 0 but no output file was written. This usually indicates a toolchain failure, such as xdvipdfmx or the fontloader, that the LaTeX log parser cannot detect.')

        # 优先级匹配：xdvipdfmx fatal > 任何 fatal > kpathsea 严重警告
        for pattern in ('xdvipdfmx:fatal', 'dvipdfmx:fatal',
                        'fatal:', 'luaotfload', 'kpathsea'):
            idx = tail.lower().rfind(pattern)
            if idx != -1:
                # 截取错误行（去首尾空白）
                line_end = tail.find('\n', idx)
                snippet = tail[idx:line_end if line_end != -1 else len(tail)].strip()
                if len(snippet) > 200:
                    snippet = snippet[:200] + '…'
                return snippet

        return _('No PDF file was produced. The LaTeX engine exited with code 0 but no output file was written. Check the build log for toolchain-level errors (xdvipdfmx, fontloader, kpathsea).')


