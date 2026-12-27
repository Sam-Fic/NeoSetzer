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

import builtins


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试（本模块有纯解析函数单测）。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gio

import codecs
import os
import stat
import subprocess
import sys
import threading
import time

from setzer.helpers import sandbox
from setzer.helpers.observable import Observable

# 单文件超过该行数时不做逐行 diff 映射（性能降级，见上游 #216 讨论）。
DIFF_LINE_LIMIT = 5000
# diff 变更行数超过该值时同样降级（超大 rename/重排场景）。
DIFF_CHANGED_LIMIT = 2000
# 侧栏线性历史列表显示的提交条数上限（一次 `git log -n` 取回，避免分页）。
HISTORY_LIMIT = 12
# 生成提交信息时附带的未跟踪文本内容上限（按字节）。
UNTRACKED_CONTENT_LIMIT = 4096
UNTRACKED_TOTAL_LIMIT = 12000


def _read_untracked_context(root, path, max_bytes):
    '''读取单个未跟踪文件的有限文本上下文，返回可序列化元数据。

    只接受仓库根内的普通文件；二进制、符号链接、特殊文件、缺失文件都只
    返回类型/大小元数据，不把原始字节塞进提示词。max_bytes <= 0 表示总量
    额度耗尽，不再读取内容。
    '''
    result = {'path': path, 'kind': 'missing', 'size': None,
              'content': '', 'truncated': False}
    try:
        root_abs = os.path.abspath(root)
        full_path = os.path.abspath(os.path.join(root_abs, path))
        if os.path.commonpath([root_abs, full_path]) != root_abs:
            result['kind'] = 'unavailable'
            return result
        info = os.lstat(full_path)
    except (OSError, ValueError):
        return result
    result['size'] = info.st_size
    if stat.S_ISLNK(info.st_mode):
        result['kind'] = 'symlink'
        return result
    if not stat.S_ISREG(info.st_mode):
        result['kind'] = 'binary'
        return result
    if max_bytes <= 0:
        result['kind'] = 'omitted'
        result['truncated'] = True
        return result
    try:
        with open(full_path, 'rb') as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        result['kind'] = 'unavailable'
        return result
    truncated = len(data) > max_bytes or info.st_size > max_bytes
    if truncated:
        data = data[:max_bytes]
    if b'\x00' in data:
        result['kind'] = 'binary'
        return result
    decoder = codecs.getincrementaldecoder('utf-8')()
    try:
        text = decoder.decode(data, final=not truncated)
    except UnicodeDecodeError:
        result['kind'] = 'binary'
        return result
    result['kind'] = 'text'
    result['content'] = text
    result['truncated'] = truncated
    return result


def message_diff_args(files, staged_only, stat=False):
    '''构造「生成提交信息」用的 diff 命令。

    staged_only=True 只看 index；否则看 HEAD 到工作区的全部改动。
    --no-ext-diff/--no-textconv 必须保留：仓库配置里的 external diff 与
    textconv 都能执行外部程序，而这个流程只应该读文本。
    '''
    args = ['diff', '--cached' if staged_only else 'HEAD']
    if stat:
        args.append('--stat')
    args.extend(['--no-color', '--no-ext-diff', '--no-textconv', '-M',
                 '-U3', '--'])
    args.extend(list(files or []))
    return args


def git_available():
    # Flatpak 沙盒里 git 装在宿主上，GLib.find_program_in_path 只看沙盒 PATH。
    if sandbox.which_on_host('git') is not None:
        return True
    return GLib.find_program_in_path('git') is not None


def _run_git_cancellable(final_cmd, popen_kwargs, timeout, cancel_event):
    '''在后台调用线程中等待 git，并响应本次生成任务的取消事件。'''
    from setzer.document.build_system.builder.builder_build import (
        popen_group, terminate_process_tree)

    if cancel_event.is_set():
        return None, ''
    kwargs = dict(popen_kwargs)
    kwargs.pop('timeout', None)
    try:
        process = popen_group(final_cmd, **kwargs)
    except (FileNotFoundError, OSError):
        return None, ''

    deadline = time.monotonic() + timeout
    completed = False
    stdout = ''
    try:
        while not cancel_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                stdout, _stderr = process.communicate(
                    timeout=min(0.2, remaining))
                completed = True
                break
            except subprocess.TimeoutExpired:
                continue

        if not completed or cancel_event.is_set():
            # 取消与 deadline 到期都不采用部分输出；terminate 后再 communicate
            # 回收管道和子进程，避免僵尸进程与泄漏的文件描述符。
            terminate_process_tree(process)
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            return None, ''
        return process.returncode, os.fsdecode(stdout or '')
    except (OSError, subprocess.SubprocessError):
        return None, ''


def run_git(args, cwd, timeout=15, cancel_event=None):
    '''同步执行 git 子进程，返回 (returncode, combined_output)。

    stdout/stderr 合并返回，与 document_stats 的 texcount 模式一致。
    任何启动失败/超时都返回 (None, '')，调用方按失败处理。传入
    cancel_event 时启用独立进程组与短间隔轮询，供可取消的只读上下文
    生成使用；其它调用保持原有 subprocess.run 路径。'''
    popen_kwargs = dict(
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        env=dict(os.environ, GIT_TERMINAL_PROMPT='0',
                 GIT_LITERAL_PATHSPECS='1'),
    )
    if sys.platform == 'win32':
        popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    # 自动刷新会在打开文档后立刻跑 status/diff/log/rev-parse，此时仓库还
    # 没经过用户的信任确认。本地 .git/config 可以指定 core.fsmonitor 等
    # 「命令型」配置，让只读命令顺带执行任意程序；命令行 -c 优先级最高，
    # 逐项压掉这些入口。--no-pager 防止 pager 配置起外部进程。
    # --literal-pathspecs 同样写在命令行上：flatpak-spawn --host 不转发环境变量。
    harden_args = [
        '--literal-pathspecs',
        '-c', 'core.fsmonitor=false',
        '-c', 'log.showSignature=false',
        '--no-pager',
    ]
    final_cmd = sandbox.host_command('git', harden_args + list(args))
    # Folders opened through the document portal have another path on the host.
    final_cmd, popen_kwargs['cwd'] = sandbox.spawn_in_directory(final_cmd, cwd)
    if cancel_event is not None:
        return _run_git_cancellable(
            final_cmd, popen_kwargs, timeout, cancel_event)
    try:
        # Flatpak 下 git 在宿主上：命令经 flatpak-spawn --host 转出去。
        result = subprocess.run(final_cmd, **popen_kwargs)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None, ''
    # 文件名在 Unix 上是字节串，不一定是合法 UTF-8。surrogateescape 与
    # os.fsencode 配套，能把原始字节原样传回后续 git 参数；若用 replace，
    # 路径会变成 U+FFFD，add/discard/open 都会指向不存在的文件。
    return result.returncode, os.fsdecode(result.stdout)


def display_git_text(text):
    '''把可能含 surrogateescape 字节的 Git 输出转成 GTK 可显示的 UTF-8。'''
    if text is None:
        return ''
    return text.encode('utf-8', errors='replace').decode('utf-8')


def _parse_branch_status(line):
    branch = None
    upstream = None
    ahead = 0
    behind = 0
    branch_line = line[3:]
    # 尚无 commit 的仓库：`## No commits yet on main`
    if branch_line.startswith('No commits yet on '):
        return branch_line[len('No commits yet on '):], None, 0, 0
    if branch_line.startswith(('HEAD (no branch)', 'HEAD detached')):
        # 分离头指针没有可推送的同名分支，不能把说明文字当成分支名；
        # 即使后面带 ...upstream 也必须先于 '...' 分支判断。
        return None, None, 0, 0
    if '...' in branch_line:
        branch_part, rest = branch_line.split('...', 1)
        branch = branch_part
        if ' [' in rest:
            up, info = rest.split(' [', 1)
            upstream = up or None
            for part in info.rstrip(']').split(','):
                part = part.strip()
                try:
                    if part.startswith('ahead '):
                        ahead = int(part[6:])
                    elif part.startswith('behind '):
                        behind = int(part[7:])
                except ValueError:
                    pass
        else:
            upstream = rest or None
    else:
        branch = branch_line
    return branch, upstream, ahead, behind


def parse_status_porcelain(output):
    '''解析 `git status --porcelain=v1 -b -z` 的 NUL 分隔输出。

    返回 (branch, upstream, ahead, behind, changed_files)：
    - branch/upstream: 字符串或 None（空仓库 / 无 upstream / 分离头指针）
    - ahead/behind: int
    - changed_files: [{'status': 'XY', 'path': 工作区/新路径,
      'index_path': 暂存区/旧路径（仅重命名/复制）, 'untracked': bool}, ...]

    -z 不转义引号、空格、换行和非 ASCII 文件名。重命名条目的字段顺序是
    “状态 + 新路径 NUL 旧路径 NUL”，旧路径必须单独保留：提交新路径会
    丢失删除旧路径这一半，unstage/discard 也需要同时处理两侧。

    为兼容旧调用方和测试，非 NUL 输入仍按普通文本格式解析。
    '''
    if '\x00' in output:
        return _parse_status_porcelain_z(output)

    branch = None
    upstream = None
    ahead = 0
    behind = 0
    files = []

    for line in output.splitlines():
        if line.startswith('## '):
            branch, upstream, ahead, behind = _parse_branch_status(line)
        elif len(line) >= 4 and line[2] == ' ':
            status = line[:2]
            path = line[3:]
            old_path = None
            # 仅兼容手工构造/旧版输出；真实命令走 -z，文件名中的 " -> "
            # 不会被误当成重命名箭头。
            if status[0] in ('R', 'C') and ' -> ' in path:
                old_path, path = path.split(' -> ', 1)
            entry = {'status': status, 'path': path,
                     'untracked': status == '??'}
            if old_path is not None:
                entry['index_path'] = old_path
            files.append(entry)

    return branch, upstream, ahead, behind, files


def _parse_status_porcelain_z(output):
    tokens = output.split('\x00')
    branch = upstream = None
    ahead = behind = 0
    files = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if token.startswith('## '):
            branch, upstream, ahead, behind = _parse_branch_status(token)
            continue
        if len(token) < 4 or token[2] != ' ':
            continue
        status = token[:2]
        path = token[3:]
        old_path = None
        # R/C 后多跟一个 NUL 字段（原路径），其他状态不能多吃一个字段。
        if status[0] in ('R', 'C') and index < len(tokens):
            old_path = tokens[index]
            index += 1
        entry = {'status': status, 'path': path,
                 'untracked': status == '??'}
        if old_path is not None:
            entry['index_path'] = old_path
        files.append(entry)
    return branch, upstream, ahead, behind, files


def entry_index_paths(entry):
    '''返回写入/还原 index 时需要的路径。

    只有重命名（R）必须同时带旧、新路径；复制（C）的源文件仍独立存在，
    把源路径传给 add/restore 会误暂存或丢弃它自身的无关改动。'''
    status = entry.get('status') or ''
    include_source = 'R' in status[:2]
    paths = [entry.get('index_path') if include_source else None,
             entry.get('path')]
    return list(dict.fromkeys(path for path in paths if path))


def entry_worktree_paths(entry):
    '''返回工作区还原需要的路径；重命名的旧路径不能因“磁盘上不存在”漏掉。'''
    return entry_index_paths(entry)


def is_staged_status(status):
    '''porcelain XY 的 X 位表示暂存区状态。

    `' M'`（仅工作区改动）/ `'??'`（未跟踪）视为未暂存；其余
    （`'M '`、`'A '`、`'D '`、`'R '` 等）视为已暂存。
    '''
    return bool(status) and status[0] not in (' ', '?')


def parse_log_history(output):
    '''解析 `git log --pretty=format:%h%x1f%s%x1f%an%x1f%ct` 输出。

    返回 [{'hash': 短哈希, 'subject': 标题, 'author': 作者,
    'timestamp': int}, ...]，顺序与 git log 一致（新 → 旧）。
    字段数不符（作者名里混入分隔符、空行等）的条目直接跳过。
    '''
    commits = list()
    for line in output.splitlines():
        parts = line.split('\x1f')
        if len(parts) != 4:
            continue
        short_hash, subject, author, stamp = parts
        subject = display_git_text(subject)
        author = display_git_text(author)
        try:
            timestamp = int(stamp)
        except ValueError:
            timestamp = 0
        commits.append({
            'hash': short_hash,
            'subject': subject,
            'author': author,
            'timestamp': timestamp,
        })
    return commits


def parse_num_diff(output):
    '''解析 `git diff HEAD -U0 -- file` 输出为行级标记。

    返回 dict：
    - 'added': set(1-based 行号) — HEAD 中不存在的新增行
    - 'modified': set(1-based 行号) — HEAD 中存在且有改动的行
    - 'deleted_after': set(1-based 行号) — 该行之前有 N 行被删除（红三角标记位置）
    - 'changed_count': int
    - 'degraded': bool — 变更量超过阈值，调用方应放弃逐行映射
    '''
    added = set()
    modified = set()
    deleted_after = set()
    changed = 0

    for line in output.splitlines():
        if not line.startswith('@@'):
            continue
        try:
            header = line[line.index('@@') + 2:line.rindex('@@')].split()
            old = header[0][1:]
            new = header[1][1:]
            old_parts = old.split(',')
            new_parts = new.split(',')
            old_count = int(old_parts[1]) if len(old_parts) > 1 else 1
            new_start = int(new_parts[0])
            new_count = int(new_parts[1]) if len(new_parts) > 1 else 1
        except (ValueError, IndexError):
            continue

        changed += old_count + new_count
        if new_count > 0:
            kind = added if old_count == 0 else modified
            for ln in range(new_start, new_start + new_count):
                kind.add(ln)
        elif old_count > 0:
            # `+0,0`（文件开头删行）时 new_start 为 0，标记落在第 1 行。
            deleted_after.add(max(new_start, 1))

        if changed > DIFF_CHANGED_LIMIT:
            break

    return {
        'added': added,
        'modified': modified,
        'deleted_after': deleted_after,
        'changed_count': changed,
        'degraded': changed > DIFF_CHANGED_LIMIT,
    }


def _missing_head(output):
    '''判断 git diff 失败是否只是「仓库还没有首个提交」。'''
    text = (output or '').lower()
    return 'head' in text and (
        'ambiguous argument' in text
        or 'unknown revision' in text
        or 'bad revision' in text)


class GitRepository(Observable):
    '''单个 git 仓库的共享状态层：gutter diff 与侧栏 Git 面板共用。

    - 按仓库根路径缓存实例（多文档同仓库只跑一份 git 命令）。
    - 状态刷新在后台线程执行，结果经 GLib.idle_add 回到主线程后 emit：
      'state_changed'(repo) / 'diff_changed'(repo, filename)。
    - .git/index 与 .git/HEAD 挂 Gio.FileMonitor：终端里的 commit/pull/
      stash 等操作自动触发刷新，无需轮询。
    - 工作区根目录同样挂目录监控（顶层条目增删/改名），覆盖文件管理器
      新建/删除文件这类不改 .git/ 元数据的变更。
    '''

    _cache = dict()          # repo_root -> GitRepository
    _negative_cache = set()  # 已探测、确认不在任何 repo 内的目录
    _negative_cache_max = 512

    def __init__(self, root):
        Observable.__init__(self)
        self.root = root
        self.state = None
        self._state_inflight = False
        self._state_dirty = False
        self._refresh_after_write_pending = False
        self._diffs = dict()          # filename -> diff marks dict
        self._diff_inflight = {}      # filename -> 请求 generation
        self._diff_generation = 0
        self._generation = 0
        self._monitors = []
        self._monitor_debounce_id = None
        # 暂存区写操作串行队列：git add / git restore 都会写 .git/index，
        # 并发执行会互相抢 .git/index.lock 而失败。连续快速勾选/取消时
        # 由单个 worker 顺序消化。
        self._stage_queue = []
        self._stage_lock = threading.Lock()
        self._stage_worker = False
        self._setup_monitors()
        self.refresh()

    @classmethod
    def get_for_path(cls, path):
        '''返回 path（文件或目录）所属仓库的 GitRepository；不在 repo 内
        或 git 不可用时返回 None。首次探测同步执行（git rev-parse 本地
        约 5ms，带超时保护），结果按仓库根缓存。'''
        if path is None or not git_available():
            return None
        directory = path if os.path.isdir(path) else os.path.dirname(path)
        if not directory:
            return None
        directory = os.path.realpath(directory)

        # 只复用“目录本身就是仓库根”的缓存。不能因目录位于已知父仓库内
        # 就直接返回父实例：嵌套仓库 / submodule 的 toplevel 可能不同。
        cached = cls._cache.get(directory)
        if cached is not None:
            return cached
        if directory in cls._negative_cache:
            # .git 可以是目录、worktree 的文件，也可能出现在任一祖先目录。
            # 任一祖先新出现/存在 .git 都重新探测，兼顾祖先 git init 与
            # “仓库损坏/所有权可疑”等 rev-parse 暂时失败的情况。
            if not cls._git_marker_in_ancestors(directory):
                return None
            cls._negative_cache.discard(directory)

        root = cls._find_root(directory)
        if not root:
            # 浏览大量互不相关的目录时，负缓存不能随路径数无限增长。
            # 超限淘汰任意旧项；下次访问只是重新执行一次本地 rev-parse。
            if (directory not in cls._negative_cache
                    and len(cls._negative_cache) >= cls._negative_cache_max):
                cls._negative_cache.discard(next(iter(cls._negative_cache)))
            cls._negative_cache.add(directory)
            return None
        cls._negative_cache.discard(directory)
        root = os.path.realpath(root)

        repo = cls._cache.get(root)
        if repo is None:
            repo = GitRepository(root)
            cls._cache[root] = repo
        return repo

    @staticmethod
    def _find_root(directory):
        if sandbox.document_portal_host_path(directory) is None:
            code, out = run_git(['rev-parse', '--show-toplevel'], directory, timeout=5)
            return out.strip() if code == 0 else None
        # Git reports host paths here, which the sandbox cannot open. Ask for
        # the way up to the root instead and follow it on our side.
        code, out = run_git(['rev-parse', '--show-cdup'], directory, timeout=5)
        if code != 0:
            return None
        root = os.path.normpath(os.path.join(directory, out.strip()))
        # The root can lie above the folder that was opened.
        return root if os.path.exists(os.path.join(root, '.git')) else None

    @staticmethod
    def _git_marker_in_ancestors(directory):
        current = os.path.abspath(directory)
        while True:
            if os.path.exists(os.path.join(current, '.git')):
                return True
            parent = os.path.dirname(current)
            if parent == current:
                return False
            current = parent

    @classmethod
    def init_repository(cls, directory, callback):
        '''在 directory 下执行 `git init`，完成后在主线程回调
        callback(error_message 或 None, repo 或 None)。

        不需要仓库信任确认：此刻仓库还不存在，不可能有预置的 hooks。'''
        threading.Thread(target=cls._init_thread, args=(directory, callback), daemon=True).start()

    @classmethod
    def _init_thread(cls, directory, callback):
        code, out = run_git(['init'], directory, timeout=60)
        if code != 0:
            error = out.strip() or _('Could not initialize the git repository')
            GLib.idle_add(callback, error, None)
            return False
        # 探测时记下的「不在仓库内」负缓存会挡住刚建好的仓库，必须清掉
        # （realpath 与原始路径都清，避免调用方传入符号链接路径）。
        cls._negative_cache.discard(directory)
        cls._negative_cache.discard(os.path.realpath(directory))
        repo = cls.get_for_path(directory)
        error = None if repo is not None else _('Repository created but could not be opened')
        GLib.idle_add(callback, error, repo)
        return False

    def _setup_monitors(self):
        # .git 在 worktree/submodule 中可能只是一个指向真实 gitdir 的文件；
        # 只监视 root/.git/index 会完全收不到外部变更。logs/HEAD 覆盖
        # commit/reset/checkout/rebase，packed-refs/config 覆盖部分无 reflog
        # 的引用更新与 upstream 配置变化。
        # --git-dir 在仓库根下通常是相对的 .git，portal 路径下也能直接使用。
        code, out = run_git(['rev-parse', '--git-dir'], self.root, timeout=5)
        if code != 0 or not out.strip():
            git_dir = os.path.join(self.root, '.git')
        else:
            git_dir = os.path.join(self.root, out.strip().splitlines()[0])
        code, common_out = run_git(['rev-parse', '--git-common-dir'], self.root, timeout=5)
        if code == 0 and common_out.strip():
            common_dir = common_out.strip().splitlines()[0]
            if not os.path.isabs(common_dir):
                common_dir = os.path.join(self.root, common_dir)
            common_dir = os.path.realpath(common_dir)
        else:
            common_dir = git_dir
        targets = [
            os.path.join(git_dir, 'index'),
            os.path.join(git_dir, 'HEAD'),
            os.path.join(git_dir, 'logs', 'HEAD'),
            os.path.join(common_dir, 'packed-refs'),
            os.path.join(common_dir, 'config'),
        ]
        for target in dict.fromkeys(targets):
            git_file = Gio.File.new_for_path(target)
            try:
                monitor = git_file.monitor_file(Gio.FileMonitorFlags.NONE, None)
            except GLib.Error:
                continue
            monitor.connect('changed', self.on_git_file_changed)
            self._monitors.append(monitor)

        # 工作区根目录：条目新建/删除/改名不改 .git/ 元数据，只监控 .git/
        # 里的文件看不到（文件管理器删文件、构建产物落盘、终端 touch/rm）。
        # 只监控顶层目录，不递归子目录，避免大仓库事件风暴；.git/ 内条目
        # 由上面的元数据监控负责，在回调里过滤掉。
        try:
            root_monitor = Gio.File.new_for_path(self.root).monitor_directory(
                Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error:
            root_monitor = None
        if root_monitor is not None:
            root_monitor.connect('changed', self.on_worktree_dir_changed)
            self._monitors.append(root_monitor)

    def on_git_file_changed(self, monitor, git_file, other_file, event_type):
        self._schedule_refresh()

    def on_worktree_dir_changed(self, monitor, worktree_file, other_file, event_type):
        # .git/ 内条目已有元数据监控（共用同一个去抖入口），这里忽略避免
        # 重复触发；其余顶层条目变化都意味着 status 可能变了。
        if self._is_git_dir_path(worktree_file, other_file):
            return
        self._schedule_refresh()

    def _is_git_dir_path(self, *files):
        for git_file in files:
            if git_file is None:
                continue
            path = git_file.get_path()
            if not path:
                continue
            relative = os.path.relpath(path, self.root)
            if relative == '.git' or relative.startswith('.git' + os.sep):
                return True
        return False

    def _schedule_refresh(self):
        # .git 操作期间 index/HEAD 会连续变化，500ms 去抖合并为一次刷新。
        if self._monitor_debounce_id is not None:
            return
        self._monitor_debounce_id = GLib.timeout_add(500, self.on_monitor_debounce)

    def on_monitor_debounce(self):
        self._monitor_debounce_id = None
        self.refresh()
        return False

    def refresh(self):
        '''异步刷新分支/提交/改动状态。并发请求合并为一次。'''
        if self._state_inflight:
            self._state_dirty = True
            return
        self._state_inflight = True
        threading.Thread(target=self.refresh_thread, daemon=True).start()

    def refresh_thread(self):
        generation = self._generation
        # --no-optional-locks 是全局选项：默认情况下 git status 会回写 index 的
        # stat 缓存，而改写 index 会触发仓库自带的 post-index-change hook。刷新
        # 在打开外来项目后自动运行，那时还没有任何信任确认，必须零副作用。
        code, out = run_git(
            ['--no-optional-locks', 'status', '--porcelain=v1', '-b', '-z',
             '--untracked-files=all'],
            self.root)
        if code != 0:
            # 保留原始 Git 诊断；空输出时不额外制造一条无法翻译/定位的错误。
            GLib.idle_add(self.refresh_failed, generation, out.strip())
            return False
        branch, upstream, ahead, behind, files = parse_status_porcelain(out)
        history = []
        remotes = []
        # 一次取回历史，最新一条同时充当「最近提交」摘要（原来单独跑 log -1）。
        log_code, log_out = run_git(
            ['log', '-n', str(HISTORY_LIMIT),
             '--pretty=format:%h%x1f%s%x1f%an%x1f%ct'], self.root)
        if log_code == 0:
            history = parse_log_history(log_out)
        # 没有远程仓库的项目（纯本地版本管理）同样要能用：push 需据此禁用。
        remote_code, remote_out = run_git(['remote'], self.root)
        if remote_code == 0:
            remotes = [line.strip() for line in remote_out.splitlines() if line.strip()]

        latest = history[0] if history else None
        state = {
            'branch': branch,
            'upstream': upstream,
            'ahead': ahead,
            'behind': behind,
            'commit_hash': latest['hash'] if latest else None,
            'commit_subject': latest['subject'] if latest else None,
            'commit_timestamp': latest['timestamp'] if latest else 0,
            'history': history,
            'remotes': remotes,
            'changed_files': files,
            'dirty': bool(files),
        }
        GLib.idle_add(self.refresh_done, state, generation)
        return False

    def refresh_failed(self, generation, error):
        self._state_inflight = False
        if generation != self._generation:
            return False
        # 保留上次有效状态，绝不能把一次 status 临时失败渲染成“工作区干净”。
        self.add_change_code('state_error', error)
        if self._state_dirty:
            self._state_dirty = False
            self.refresh()
        else:
            self._refresh_after_write_pending = False
        return False

    def refresh_done(self, state, generation):
        self._state_inflight = False
        # 仓库在刷新期间被移除/替换时丢弃迟到结果；正常缓存实例不会重建，
        # generation 主要防止测试注入或未来重载造成旧线程回写。
        if generation != getattr(self, '_generation', 0):
            return False
        self.state = state
        # 若合并期间又有一次刷新排队，当前结果可能仍早于最新写操作；
        # 等最后一次刷新完成后再开放提交范围选择。
        if not self._state_dirty:
            self._refresh_after_write_pending = False
        # HEAD/index 可能已变化，旧 diff 全部失效；消费者收到 state_changed
        # 后重新请求。正在运行的 diff 也必须允许重算，否则会永久缓存旧结果。
        self._diffs.clear()
        # 旧请求仍要占用“在途”直到回调，但 generation 已失效；不能清空
        # 映射，否则 state_changed 后同一文件会并发跑出多个旧/新 diff。
        self._diff_generation = getattr(self, '_diff_generation', 0) + 1
        self.add_change_code('state_changed')
        if self._state_dirty:
            self._state_dirty = False
            self.refresh()
        return False

    def request_file_diff(self, filename):
        '''异步计算 filename 相对 HEAD 的 diff，完成后 emit
        'diff_changed'(repo, filename)。已缓存/进行中的请求直接跳过。'''
        if filename is None or not os.path.isabs(filename):
            return
        if filename in self._diffs or filename in self._diff_inflight:
            return
        generation = self._diff_generation
        self._diff_inflight[filename] = generation
        threading.Thread(
            target=self.diff_thread, args=(filename, generation), daemon=True).start()

    def _diff_paths_for_filename(self, filename):
        '''重命名条目同时传旧、新路径，并启用 rename 检测；否则只看新
        路径会把它当成全新文件，gutter 整篇误标为新增。'''
        paths = [os.path.relpath(filename, self.root).replace(os.sep, '/')]
        state = self.state
        if state is not None:
            target = os.path.realpath(filename)
            for entry in state['changed_files']:
                if os.path.realpath(os.path.join(self.root, entry['path'])) != target:
                    continue
                if entry.get('index_path') and 'R' in entry['status'][:2]:
                    paths.insert(0, entry['index_path'])
                break
        return list(dict.fromkeys(paths))

    def diff_thread(self, filename, generation):
        paths = self._diff_paths_for_filename(filename)
        # --no-ext-diff/--no-textconv：仓库配置里的 external diff 或
        # textconv 驱动同样能在 diff 时执行外部命令，这里一律关掉。
        code, out = run_git(
            ['diff', 'HEAD', '-M', '-U0', '--no-ext-diff', '--no-textconv',
             '--'] + paths, self.root)
        marks = parse_num_diff(out) if code == 0 else None
        GLib.idle_add(self.diff_done, filename, marks, generation)
        return False

    def diff_done(self, filename, marks, generation):
        # 只移除自己这一代的登记；不能误删刷新后新请求的在途标记。
        if self._diff_inflight.get(filename) == generation:
            del self._diff_inflight[filename]
        if generation != self._diff_generation:
            # state_changed 已让消费者重算过，但当时旧请求尚未结束、无法
            # 发起新请求；现在发一次失效通知，让 gutter 启动新一代 diff。
            self.add_change_code('diff_changed', filename)
            return False
        self._diffs[filename] = marks
        self.add_change_code('diff_changed', filename)
        return False

    def get_file_diff(self, filename):
        if filename is None:
            return None
        return self._diffs.get(filename)

    def is_file_untracked(self, filename):
        '''工作区相对 HEAD 不存在的新文件：未跟踪、首次暂存的 A/AM，以及
        空仓库中的所有文件。gutter 对这些文件整文件画新增，而不是执行
        必然失败的 `git diff HEAD` 后显示为空。'''
        state = self.state
        if filename is None:
            return False
        if state is None:
            return False
        target = os.path.realpath(filename)
        for entry in state['changed_files']:
            absolute = os.path.realpath(os.path.join(self.root, entry['path']))
            if absolute != target:
                continue
            status = entry['status']
            return bool(entry['untracked'] or status.startswith('A'))
        return False

    def message_context(self, files, staged_only, cancel_event=None):
        '''读取生成提交信息所需的 diff 文本（同步，供后台线程调用）。

        返回 {'diff', 'stat', 'untracked', 'untracked_files', 'history',
        'error'}。untracked 保留路径列表；untracked_files 附带每个未跟踪
        文件的有界文本内容或二进制/缺失元数据。出错时 diff/stat 为空串、
        error 为可展示文本。cancel_event 置位时终止当前 git 读取并尽快返回。
        '''
        code, diff = run_git(
            message_diff_args(files, staged_only), self.root, timeout=30,
            cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return {'cancelled': True, 'error': None}
        effective_staged = staged_only
        if code != 0 and not staged_only and _missing_head(diff):
            # 新仓库还没有首个提交：`git diff HEAD` 必然失败。退回 index，
            # 文件清单仍由调用方提供，足以描述一次初始提交。
            effective_staged = True
            code, diff = run_git(
                message_diff_args(files, True), self.root, timeout=30,
                cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                return {'cancelled': True, 'error': None}
        if code != 0:
            return {
                'diff': '', 'stat': '', 'untracked': [],
                'history': [],
                'error': (diff or '').strip() or _('git diff failed'),
            }
        _stat_code, stat = run_git(
            message_diff_args(files, effective_staged, stat=True), self.root,
            timeout=30, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return {'cancelled': True, 'error': None}
        state = self.state or {}
        in_scope = set(files or [])
        untracked = [entry['path'] for entry in state.get('changed_files', [])
                     if entry.get('untracked')
                     and entry['path'] in in_scope]
        untracked_files = []
        remaining = UNTRACKED_TOTAL_LIMIT
        for path in untracked:
            if cancel_event is not None and cancel_event.is_set():
                return {'cancelled': True, 'error': None}
            metadata = _read_untracked_context(
                self.root, path, min(UNTRACKED_CONTENT_LIMIT, remaining))
            if metadata['kind'] == 'text':
                remaining -= len(metadata['content'].encode('utf-8'))
            untracked_files.append(metadata)
        return {
            'diff': diff or '',
            'stat': stat or '',
            'untracked': untracked,
            'untracked_files': untracked_files,
            'history': list(state.get('history') or []),
            'error': None,
        }

    def pull(self, callback):
        '''git pull --ff-only。callback(error_message 或 None) 在主线程回调。'''
        threading.Thread(target=self.pull_thread, args=(callback,), daemon=True).start()

    def pull_thread(self, callback):
        code, out = run_git(['pull', '--ff-only'], self.root, timeout=120)
        error = None
        if code != 0:
            error = classify_git_error(out, 'pull') or out.strip() or _('git pull failed')
        GLib.idle_add(callback, error)
        return False

    def commit(self, files, message, callback, stage=False):
        '''提交当前 index；stage=True 时先把 files 的工作区内容加入 index。

        files 为 porcelain 输出的仓库相对路径。调用方负责在 stage=False
        时只提交已暂存内容，不能再无条件 `git add`：`MM` 文件的暂存块和
        工作区块必须保持分离。callback(error_message 或 None) 主线程回调。

        commit 与 stage_paths 共用 _stage_queue，防止用户刚勾选就提交时
        两个 git 进程争抢 index.lock。'''
        with self._stage_lock:
            self._stage_queue.append(
                ('__commit__', (list(files or []), message, stage), callback))
            if self._stage_worker:
                return
            self._stage_worker = True
        threading.Thread(target=self._stage_worker_thread, daemon=True).start()

    def is_write_busy(self):
        '''索引队列未排空，或写操作后的状态尚未刷新完成。

        控制器据此暂时禁用“依据当前勾选状态决定提交范围”的提交按钮，
        防止旧 state 与新 index 不一致时误走 smart commit。'''
        with self._stage_lock:
            if self._stage_worker or self._stage_queue:
                return True
        return self._refresh_after_write_pending

    def stage_paths(self, paths, staged, callback=None):
        '''把 paths 加入（staged=True）或移出（False）暂存区。

        写 index 的操作严格串行：连续勾选时排队由同一个 worker 顺序执行，
        回调在主线程拿到 error（或 None）。完成后自动 refresh。
        '''
        paths = [path for path in (paths or []) if path]
        if not paths:
            if callback is not None:
                GLib.idle_add(callback, None)
            return
        with self._stage_lock:
            self._stage_queue.append((staged, paths, callback))
            if self._stage_worker:
                return
            self._stage_worker = True
        threading.Thread(target=self._stage_worker_thread, daemon=True).start()

    def _stage_worker_thread(self):
        while True:
            with self._stage_lock:
                if not self._stage_queue:
                    self._stage_worker = False
                    return False
                operation, payload, callback = self._stage_queue.pop(0)
            extra = ()
            try:
                if operation == '__commit__':
                    files, message, stage = payload
                    error = self._commit_worker(files, message, stage)
                elif operation == '__discard__':
                    path, entry = payload
                    error, exists_after = self._discard_worker(path, entry)
                    extra = (exists_after,)
                else:
                    paths = payload
                    if operation:
                        code, out = run_git(['add', '-A', '--'] + paths, self.root)
                        error = None
                        if code != 0:
                            error = (classify_git_error(out, 'add') or out.strip()
                                     or _('Staging files failed'))
                    else:
                        # git reset [<tree-ish>] -- <paths> 在 unborn HEAD（首次
                        # commit 前）也能把新增条目移出 index；restore --staged
                        # 默认解析 HEAD，会在空仓库中失败。
                        code, out = run_git(
                            ['reset', '-q', '--'] + paths, self.root)
                        error = None
                        if code != 0:
                            error = (classify_git_error(out, 'reset') or out.strip()
                                     or _('Unstaging files failed'))
            except Exception as exception:
                # 任何路径编码/文件系统异常都不能杀死唯一的 index worker，
                # 否则后续勾选和提交会永久停在“进行中”。
                error = str(exception) or _('Commit failed')
                if operation == '__discard__':
                    extra = (os.path.exists(os.path.join(self.root, payload[0])),)
            self._refresh_after_write_pending = True
            GLib.idle_add(self._stage_done, error, callback, *extra)
        return False

    def _commit_worker(self, files, message, stage):
        if stage and files:
            # -A 同时记录删除；普通 `git add -- path` 在部分 Git 版本/配置下
            # 不会移除已删除路径。重命名须传旧、新两侧路径。
            code, out = run_git(['add', '-A', '--'] + files, self.root)
            if code != 0:
                return (classify_git_error(out, 'add') or out.strip()
                        or _('Staging files failed'))
        # 只提交 index，不用 -a，也不把未勾选的文件带进来。
        code, out = run_git(['commit', '-m', message], self.root, timeout=120)
        if code != 0:
            return (classify_git_error(out, 'commit') or out.strip()
                    or _('Commit failed'))
        return None

    def _stage_done(self, error, callback, *args):
        self._refresh_after_write_pending = True
        self.refresh()
        if callback is not None:
            callback(error, *args)
        return False

    def push(self, callback):
        '''git push（无 upstream 时自动 --set-upstream origin <branch>）。'''
        threading.Thread(target=self.push_thread, args=(callback,), daemon=True).start()

    def push_thread(self, callback):
        error = None
        state = self.state
        branch = state['branch'] if state else None
        remotes = state['remotes'] if state else []
        args = ['push']
        if state is not None and state['upstream'] is None and branch and remotes:
            # 首次推送建立 upstream。远程不一定叫 origin，优先用它、否则取第一个。
            remote = 'origin' if 'origin' in remotes else remotes[0]
            args = ['push', '--set-upstream', remote, branch]
        code, out = run_git(args, self.root, timeout=120)
        if code != 0:
            error = (classify_git_error(out, 'push') or out.strip()
                     or _('Push failed'))
        GLib.idle_add(callback, error)
        return False

    def file_versions(self, path, callback, old_path=None):
        '''单个文件的「HEAD 版本 / 工作区版本」全文，供并排（VSCode 式）diff。
        callback(error_message 或 None, old_text, new_text) 在主线程回调。

        旧版走 `git show HEAD:<path>`（文件不在 HEAD 里——untracked / 刚
        staged 的新文件——旧版为空串）；重命名时 old_path 指向旧文件。
        新版直接读工作区，文件已删除（D）时新版为空串。二进制（含 NUL）
        不尝试展示，报错让调用方提示。'''
        if old_path is None and self.state is not None:
            for entry in self.state['changed_files']:
                if (entry['path'] == path and entry.get('index_path')
                        and 'R' in entry['status'][:2]):
                    old_path = entry['index_path']
                    break
        threading.Thread(target=self._file_versions_thread,
                          args=(path, callback, old_path), daemon=True).start()

    def _file_versions_thread(self, path, callback, old_path=None):
        # path 来自仓库根相对的 status；使用 ./ 前缀避免 Git 将以冒号等
        # 特殊字符开头的文件名误解析为 revision/path 语法。
        old_path = old_path or path
        old_code, old_text = run_git(
            ['show', 'HEAD:./' + old_path], self.root, timeout=60)
        if old_code != 0:
            old_text = ''
        absolute = os.path.join(self.root, path)
        new_text = ''
        if os.path.isfile(absolute):
            try:
                with open(absolute, 'rb') as f:
                    raw = f.read()
                if raw.startswith(b'\xff\xfe') or raw.startswith(b'\xfe\xff'):
                    # UTF-16 源文件不能按 UTF-8 强制替换后展示。
                    new_text = raw.decode('utf-16', errors='replace')
                else:
                    new_text = raw.decode('utf-8', errors='replace')
            except OSError:
                new_text = ''
        old_text = display_git_text(old_text)
        if '\x00' in old_text or '\x00' in new_text:
            error = _('Binary files cannot be displayed as text')
        else:
            error = None
        GLib.idle_add(callback, error, old_text, new_text)
        return False

    def discard(self, path, callback, entry=None):
        '''丢弃单个文件的全部未提交改动（包括 index 与 worktree）。

        callback(error_message 或 None, existed_before) 在主线程回调；
        existed_before 表示丢弃后工作区是否仍有该文件，供控制器决定重读还是
        关闭已删除文档。untracked 文件用 clean 永久删除；其余文件统一
        `restore --staged --worktree --source=HEAD`，因此已暂存的新增/删除、
        重命名也能完整回退，而 checkout -- <path> 对这些状态无效。

        调用方必须先弹确认框并过信任门。discard 也走 index 写队列，避免与
        连续勾选/提交争抢 index.lock。'''
        with self._stage_lock:
            self._stage_queue.append(
                ('__discard__', (path, entry), callback))
            if self._stage_worker:
                return
            self._stage_worker = True
        threading.Thread(target=self._stage_worker_thread, daemon=True).start()

    def _discard_worker(self, path, entry):
        if entry is None and self.state is not None:
            for candidate in self.state['changed_files']:
                if candidate['path'] == path:
                    entry = candidate
                    break
        entry = entry or {'path': path, 'status': ' M', 'untracked': False}
        untracked = bool(entry.get('untracked'))
        paths = entry_worktree_paths(entry)

        def failed(out, operation):
            return (classify_git_error(out, operation) or out.strip()
                    or _('Discard failed')), os.path.exists(
                        os.path.join(self.root, path))

        if untracked:
            code, out = run_git(
                ['clean', '-f', '-d', '--', path], self.root, timeout=60)
            if code != 0:
                return failed(out, 'discard-untracked')
        else:
            # 首次新增（A / ?? 后又有修改）不在 HEAD：不能 restore --source=HEAD。
            # 先把这些路径移出 index，再删除工作区文件；HEAD 中存在的路径则
            # 同时恢复 index 与 worktree。重命名的旧、新路径分别判断。
            code, tree_out = run_git(
                ['ls-tree', '-r', '-z', '--name-only', 'HEAD', '--'] + paths,
                self.root, timeout=30)
            if code != 0:
                # 空仓库没有 HEAD：所有暂存路径都是首次新增。其他读取失败
                # 必须中止，不能据此把用户文件当成新文件删掉。
                head_code, _head_out = run_git(
                    ['rev-parse', '--verify', '--quiet', 'HEAD'], self.root, timeout=15)
                if head_code == 0:
                    return (tree_out.strip() or _('Discard failed')), os.path.exists(
                        os.path.join(self.root, path))
                head_paths = []
                new_paths = list(paths)
            else:
                tracked = {item for item in tree_out.split('\x00') if item}
                head_paths = [item for item in paths if item in tracked]
                new_paths = [item for item in paths if item not in tracked]
            if new_paths:
                code, out = run_git(
                    ['reset', '-q', '--'] + new_paths, self.root, timeout=60)
                if code != 0:
                    return failed(out, 'discard')
                for candidate in new_paths:
                    absolute = os.path.join(self.root, candidate)
                    try:
                        if os.path.isdir(absolute) and not os.path.islink(absolute):
                            import shutil
                            shutil.rmtree(absolute)
                        elif os.path.lexists(absolute):
                            os.remove(absolute)
                    except OSError as error:
                        return str(error), os.path.exists(absolute)
            if head_paths:
                code, out = run_git(
                    ['restore', '--source=HEAD', '--staged', '--worktree', '--']
                    + head_paths, self.root, timeout=60)
                if code != 0:
                    return failed(out, 'discard')
        exists_after = os.path.exists(os.path.join(self.root, path))
        return None, exists_after


def classify_git_error(output, operation):
    '''把常见 git 失败翻译成用户可操作的提示；无法识别返回 None（调用方
    回退到显示原始输出）。凭据问题绝不落盘，提示用户在终端配置
    credential helper。'''
    if not output:
        return None
    text = output.strip()
    lowered = text.lower()
    if operation == 'pull':
        if 'not possible to fast-forward' in lowered or 'divergent' in lowered:
            return _('Local and remote histories diverged. NeoSetzer only '
                     'supports fast-forward pulls — please resolve this in a '
                     'terminal (git pull / rebase).')
        if 'your local changes' in lowered or 'would be overwritten' in lowered:
            return _('Working tree has uncommitted changes. Commit them first '
                     'or use a terminal to stash.')
        if 'cannot lock ref' in lowered or 'unable to access' in lowered:
            return _('Could not reach the remote repository. Check your '
                     'network connection.')
    if operation == 'push':
        # 先判「没有远程」：缺远程时 git 也会报 "Could not read from remote
        # repository"，若先判凭据会把用户引向错误的排查方向。
        if ('no configured push destination' in lowered
                or 'does not appear to be a git repository' in lowered
                or 'no such remote' in lowered):
            return _('No remote repository is set up for this project. Add one '
                     'in a terminal: git remote add origin <url>')
        if 'authentication' in lowered or 'could not read from remote' in lowered or 'terminal prompts disabled' in lowered:
            return _('Push failed: no stored credentials for this remote. '
                     'Please configure a credential helper in a terminal '
                     '(git config credential.helper). NeoSetzer never stores '
                     'tokens or passwords.')
        if 'rejected' in lowered and 'fetch first' in lowered:
            return _('Push rejected: the remote has new commits. Pull first.')
    if operation == 'commit':
        if 'please tell me who you are' in lowered:
            return _('Git user name and email are not configured. Set them '
                     'with: git config --global user.name / user.email')
        if 'nothing to commit' in lowered:
            return _('Nothing to commit: no files were selected')
    return None
