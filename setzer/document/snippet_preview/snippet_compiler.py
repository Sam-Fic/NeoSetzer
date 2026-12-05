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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''snippet 编译（纯逻辑，无 gi 依赖，runner 可注入 headless 测试）。

把包装好的完整 LaTeX 文档用用户配置的引擎单遍编译成单页 PDF。公式
hover 预览与 TikZ 侧栏预览共用本模块（见 snippet_engine.py）。

刻意不走 latexmk：单个片段没有引用/交叉编译需求，latexmk 的多遍逻辑与
perl 启动开销对预览场景完全不可接受。

子进程细节仿 builder_build_latex._spawn_process：Windows 用
CREATE_NO_WINDOW 防控制台闪现；超时强杀防引擎卡死拖垮预览体验。
stdout/stderr 合并捕获但**不**向上抛整份日志——只在失败时用
extract_failure_reason 抠出首条错误给预览面板显示（缺宏包这类硬失败
必须让用户看到原因，否则只有一圈转完的空白）。
'''

import os
import re
import subprocess
import sys

from setzer.helpers import sandbox

# 单次片段编译超时（秒）。普通片段 <1s；重 preamble（大量宏包）可能数秒；
# tectonic 首次运行还要解包 bundle，统一放宽到 30s。
_COMPILE_TIMEOUT = 30.0

# LaTeX 的错误块以行首 ``!`` 开始（``! LaTeX Error: File `x.sty' not
# found.``、``! Package pgf Error: ...``、``! Undefined control sequence.``）。
_ERROR_MARKER_REGEX = re.compile(r'^!\s*(.+)$', re.MULTILINE)


def extract_failure_reason(output):
    '''从编译器输出里抠出首条可读错误；找不到返回 ''。

    只取第一行错误：-halt-on-error 下首条即根因，后续多为连带噪音。
    tectonic 等非 TeX 引擎没有 ``!`` 前缀，退化为首个含 error 的行。
    '''
    if not output:
        return ''
    match = _ERROR_MARKER_REGEX.search(output)
    if match is not None:
        return match.group(1).strip()
    for line in output.splitlines():
        line = line.strip()
        if 'error' in line.lower():
            return line
    return ''


def build_compile_command(engine, tex_filename, out_dir):
    '''构造编译命令（参数列表形态，不经过 shell）。

    xelatex / pdflatex / lualatex 共用参数形态；tectonic 是单二进制
    工作流，用 --outdir；phitex 是子命令 + 位置参数，输出目录用 -o。
    返回列表便于测试断言，也避免 shell 注入。
    '''
    if engine == 'tectonic':
        return ['tectonic', '--outdir', out_dir, tex_filename]
    if engine == 'phitex':
        return ['phitex', 'build', '-o', out_dir, tex_filename]
    return [
        engine,
        '-interaction=nonstopmode',
        '-halt-on-error',
        '-output-directory=' + out_dir,
        tex_filename,
    ]


def _run(cmd, cwd, timeout):
    kwargs = dict(
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors='replace',
        timeout=timeout,
    )
    if sys.platform == 'win32':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    # Flatpak 下沙盒里没有的引擎（tectonic）要转到宿主。
    return subprocess.run(sandbox.host_fallback_argv(cmd), **kwargs)


def compile_snippet(wrapped_text, engine, work_dir, cache, key,
                    runner=None, timeout=_COMPILE_TIMEOUT, cwd=None,
                    diagnostics=None):
    '''编译 wrapped_text，成功则把 PDF 移入缓存并返回其路径；失败返回 None。

    work_dir 为会话级临时目录（控制器持有，刻意不在文档目录内——避免
    触发文档目录的文件监视/重建逻辑）。cwd 为子进程工作目录，None 时
    用 work_dir：多文件项目里片段内的 \\includegraphics{figs/x.png} 是
    相对 root 文件解析的，必须传 root 所在目录。产物与中间文件始终落在
    work_dir，不污染文档目录。runner 可注入用于测试，签名同
    _run(cmd, cwd, timeout)。

    diagnostics 为可选的 dict；失败时写入 ``reason``（编译器首条错误，
    可能为空串）。返回类型保持「路径或 None」，既有调用方与测试不受影响。
    '''
    run = runner or _run
    try:
        os.makedirs(work_dir, exist_ok=True)
        tex_path = os.path.join(work_dir, key + '.tex')
        with open(tex_path, 'w', encoding='utf-8') as f:
            f.write(wrapped_text)
        cmd = build_compile_command(engine, tex_path, work_dir)
        completed = run(cmd, cwd or work_dir, timeout)
        pdf_tmp = os.path.join(work_dir, key + '.pdf')
        if not os.path.isfile(pdf_tmp):
            if diagnostics is not None:
                diagnostics['reason'] = extract_failure_reason(
                    getattr(completed, 'stdout', None))
            return None
        target = cache.store_pdf(pdf_tmp, key)
        try:
            os.remove(tex_path)
        except OSError:
            pass
        return target
    except (subprocess.TimeoutExpired, OSError) as exception:
        # 这里不做本地化：本模块须能在无 gettext 的 headless 测试里跑。
        # 引擎负责在空 reason 时兜底成用户可读文案。
        if diagnostics is not None:
            diagnostics['reason'] = str(exception)
        return None
