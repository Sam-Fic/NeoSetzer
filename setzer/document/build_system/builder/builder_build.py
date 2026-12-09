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
import signal
import sys
import subprocess
import threading

from setzer.app.service_locator import ServiceLocator


def popen_no_window(args, **kwargs):
    '''跨平台 subprocess.Popen 包装：Windows 上设 CREATE_NO_WINDOW
    避免每次调用 LaTeX 工具链时弹出控制台窗口；Unix 上透传。
    '''
    if sys.platform == 'win32':
        kwargs.setdefault('creationflags', subprocess.CREATE_NO_WINDOW)
    return subprocess.Popen(args, **kwargs)


def group_popen_kwargs():
    '''让构建进程脱离 Setzer 自己的进程组/会话。

    latexmk、makeglossaries 等会再 spawn 子进程（pdflatex、makeindex），
    只对父进程发 terminate 会留下继续写 .aux/.pdf 的孤儿。独立会话后
    Unix 可用 killpg 整树终止；Windows 侧配合 taskkill /T 杀进程树。
    '''
    if sys.platform == 'win32':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        flags |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        return {'creationflags': flags}
    return {'start_new_session': True}


def popen_group(args, **kwargs):
    '''带独立进程组的 Popen 包装（见 group_popen_kwargs）。'''
    kwargs.update(group_popen_kwargs())
    return subprocess.Popen(args, **kwargs)


def terminate_process_tree(process, timeout=3.0):
    '''终止一个经 popen_group 启动的进程及其全部子进程。

    只对独立会话/进程组的进程调用；对普通 Popen 使用 killpg 会误伤
    Setzer 自己的进程组。Unix 先 SIGTERM 整组，超时再 SIGKILL；Windows
    用 taskkill /T 杀树。本函数会阻塞至多 timeout 秒左右，请勿在主线程
    直接调用（builder 的 stop_running 走 _terminate_async 放到后台）。
    '''
    if process is None:
        return
    # 已退出并已被回收的进程直接跳过：避免 pid 被复用时误杀别的进程组。
    try:
        if process.poll() is not None:
            return
    except OSError:
        return
    if sys.platform == 'win32':
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(process.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                timeout=5)
        except (OSError, subprocess.SubprocessError):
            try: process.kill()
            except OSError: pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try: process.kill()
            except OSError: pass
        return

    try:
        pgid = os.getpgid(process.pid)
    except (ProcessLookupError, OSError):
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try: process.terminate()
        except OSError: pass
    try:
        process.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try: process.kill()
        except OSError: pass
    try:
        process.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def build_env():
    '''构建子进程环境（上游 issue #182）：保证个人 TeX 树可见。

    kpathsea 靠 TEXMFHOME 定位用户的 .cls/.sty/.bst 等文件。从终端启动时
    该变量继承自 shell，一切正常；从桌面菜单/Flatpak 启动时不经过 shell，
    环境里没有它 → 个人宏包"命令行能编译、Setzer 里找不到"。优先级：

    1. 偏好 texmf_home 非空 → 注入（用户显式指定，~ 会展开）
    2. 环境已有 TEXMFHOME（终端启动）→ 原样沿用
    3. 都没有 → 注入 TeX Live 默认值 ~/texmf

    返回 os.environ 的拷贝，绝不原地修改父进程环境。
    '''
    env = os.environ.copy()
    texmf_home = ''
    try:
        settings = ServiceLocator.get_settings()
        if settings is not None:
            value = settings.get_value('preferences', 'texmf_home')
            if isinstance(value, str):
                texmf_home = value.strip()
    except Exception:
        # 设置系统尚未初始化（极端时序）→ 退回纯继承行为
        pass
    if texmf_home:
        env['TEXMFHOME'] = os.path.expanduser(texmf_home)
    elif 'TEXMFHOME' not in env:
        env['TEXMFHOME'] = os.path.expanduser('~/texmf')
    return env


class BuilderBuild(object):

    def __init__(self):
        self.process = None
        # 正在后台终止的进程。新构建的 worker 在 spawn 前等它们退出，避免
        # 新旧 TeX 同时写同一批中间文件（stop_running 不能阻塞 GTK 主线程，
        # 只能把收尾放到后台，于是留下这个短暂窗口）。
        self._terminating_lock = threading.Lock()
        self._terminating = list()

    def _terminate_async(self, process, timeout=3.0):
        '''后台终止进程树，并登记到 _terminating 供下一轮构建等待。'''
        if process is None:
            return
        with self._terminating_lock:
            self._terminating.append(process)

        def _reap():
            try:
                terminate_process_tree(process, timeout=timeout)
            finally:
                with self._terminating_lock:
                    if process in self._terminating:
                        self._terminating.remove(process)

        threading.Thread(target=_reap, daemon=True).start()

    def _wait_for_terminating(self, timeout=5.0):
        '''worker 线程里等上一轮停止收尾（不阻塞 UI）。'''
        with self._terminating_lock:
            processes = list(self._terminating)
        for process in processes:
            try:
                process.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, OSError):
                pass

    def throw_build_error(self, query, error, error_arg):
        with query.build_result_lock:
            query.build_result = {'error': error,
                                 'error_arg': error_arg}

    def get_output_directory(self, query):
        '''Return the validated project output directory or the source folder.'''
        output_directory = query.build_data.get('output_directory')
        if isinstance(output_directory, str) and output_directory:
            project_root = query.build_data.get('project_root')
            if project_root and not self._is_within(project_root,
                                                    output_directory):
                # 构建期间输出目录被换成指向项目外的符号链接：退回源文件
                # 目录，避免后续清理按固定后缀删除项目外的同名文件。
                return os.path.dirname(query.tex_filename)
            return output_directory
        return os.path.dirname(query.tex_filename)

    @staticmethod
    def _is_within(root, path):
        '''realpath 后 path 是否仍位于 root 内（拒绝符号链接逃逸）。'''
        try:
            root_real = os.path.realpath(root)
            return os.path.commonpath(
                (root_real, os.path.realpath(path))) == root_real
        except (OSError, ValueError):
            return False

    def get_output_filename(self, query, ending):
        basename = os.path.splitext(os.path.basename(query.tex_filename))[0]
        return os.path.join(self.get_output_directory(query), basename + ending)

    def cleanup_files(self, query):
        if query.build_data['do_cleanup']:
            self.cleanup_build_files(query)
            self.cleanup_glossaries_files(query)

    def cleanup_build_files(self, query):
        file_endings = ['.aux', '.blg', '.bbl', '.dvi', '.xdv', '.fdb_latexmk', '.fls', '.idx' , '.ilg',
                        '.ind', '.log', '.nav', '.out', '.snm', '.synctex.gz', '.toc',
                        '.ist', '.glo', '.glg', '.acn', '.alg',
                        '.bcf', '.run.xml', '.out.ps',
                        # latexmk -pdfps（issue #223）在输出目录留下 jobname.ps
                        # （.out.ps 是 hyperref 的，覆盖不到它）
                        '.ps']
        for ending in file_endings:
            try: os.remove(self.get_output_filename(query, ending))
            except FileNotFoundError: pass

    def cleanup_glossaries_files(self, query):
        for ending in ['.gls', '.acr']:
            try: os.remove(self.get_output_filename(query, ending))
            except FileNotFoundError: pass


