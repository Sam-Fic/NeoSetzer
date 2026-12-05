# Copyright (C) 2026-present Sam-Fic
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Flatpak 沙盒探测与「宿主工具」启动的公共实现。

沙盒里的 /usr 是运行时那一套：宿主装的 typst / tinymist / phitex / git /
终端模拟器既看不见也跑不起来，必须经 `flatpak-spawn --host` 转到宿主命名
空间执行。沙盒内自带的工具（latexmk、pdflatex 来自 texlive 扩展）则直接
起——绕一层只会多出进程与权限依赖。

整个模块不碰 gi，因此无 GTK 的单元测试可以直接 import（见
tests/python/test_sandbox_host_command.py）。'''

import os
import shlex
import shutil
import subprocess
import sys


# flatpak 自己在沙盒根上挂的标记文件，与 FLATPAK_ID 环境变量互为冗余。
_FLATPAK_INFO_PATH = '/.flatpak-info'

_cache = {'flatpak': None}


def is_flatpak():
    '''是否运行在 Flatpak 沙盒内。结果进程级缓存。

    只看两个信号：`FLATPAK_ID` 环境变量与 `/.flatpak-info`。两者都由运行时
    在沙盒里写入，比 portal introspection 更可靠也更便宜——后者要碰 session
    bus，在无 bus 的测试环境里还会拖出超时。构建系统、终端、Typst、Git、
    PhiTeX 全部走这一份判断。'''
    if _cache['flatpak'] is not None:
        return _cache['flatpak']

    result = bool(os.environ.get('FLATPAK_ID')) or os.path.exists(_FLATPAK_INFO_PATH)
    _cache['flatpak'] = result
    return result


def reset_cache():
    '''清空缓存（测试与「运行中环境变了」的极端场景用）。'''
    _cache['flatpak'] = None


def flatpak_spawn():
    '''flatpak-spawn 的绝对路径，没有则 None。'''
    path = shutil.which('flatpak-spawn')
    if path:
        return path
    for candidate in ('/usr/bin/flatpak-spawn', '/app/bin/flatpak-spawn'):
        if os.path.isfile(candidate):
            return candidate
    return None


def which_on_host(name, timeout=3):
    '''跨沙盒 which：非 Flatpak 等同 shutil.which，Flatpak 下问宿主。

    Flatpak 里 `shutil.which` 只看沙盒 PATH，宿主装在 /usr/bin 的 typst
    完全不可见，所以用 `flatpak-spawn --host which` 探测宿主。部分宿主没
    有 `which` 二进制的极端情形，退回常见绝对路径试探。
    '''
    if not name:
        return None
    if not is_flatpak():
        return shutil.which(name)

    spawn = flatpak_spawn()
    if spawn is not None:
        # 先走登录 shell：`flatpak-spawn --host` 会把沙盒的环境原样带过去，
        # 其中的 PATH 是 /app/bin:/usr/bin:/app/texlive/bin…——宿主上根本没
        # 有 /app 前缀，而 phitex / typst / tinymist 常装在 ~/.local/bin
        # （cargo install 的默认落点）或 /usr/local/bin，直接 `which` 会漏，
        # 结果就是「装了却显示未安装」。sh -lc 读宿主 profile，拿到的才是
        # 用户真实的 PATH。
        quoted = shlex.quote(name)
        attempts = (
            ['sh', '-lc', 'command -v %s' % quoted],
            ['which', name],
        )
        for command in attempts:
            try:
                result = subprocess.run(
                    [spawn, '--host'] + command,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=timeout, text=True)
            except Exception:
                continue
            if result.returncode != 0:
                continue
            # profile 可能在 stdout 里留别的东西，取最后一行非空输出。
            lines = [line.strip() for line in (result.stdout or '').splitlines()
                     if line.strip()]
            # 从后往前找第一个绝对路径：profile 可能先打印欢迎语，而
            # `command -v` 对别名/函数会回显定义而不是路径。
            for candidate in reversed(lines):
                if os.path.isabs(candidate):
                    return candidate

    if sys.platform == 'win32':
        program_files = os.environ.get('ProgramFiles', r'C:\Program Files')
        program_files_x86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
        local_app_data = os.environ.get('LOCALAPPDATA', '')
        prefixes = [
            os.path.join(program_files, name),
            os.path.join(program_files_x86, name),
        ]
        if local_app_data:
            prefixes.append(os.path.join(local_app_data, name))
        for candidate in prefixes:
            if os.path.isfile(candidate):
                return candidate
            if os.path.isfile(candidate + '.exe'):
                return candidate + '.exe'
        return None

    # 沙盒内的 /app/bin 也一起试：捆绑进包里的工具走这条路。
    for prefix in ('/app/bin', '/usr/bin', '/usr/local/bin', '/bin'):
        candidate = os.path.join(prefix, name)
        if os.path.isfile(candidate):
            return candidate
    return None


def spawn_argv(argv, flatpak=None):
    '''把 argv 转成真正交给 Popen 的形式。

    判据只有一条：`argv[0]` 在沙盒文件系统里存不存在。存在就是沙盒内工具
    （texlive 扩展的 latexmk、随包捆绑的 git），原样执行；不存在就必然是
    宿主路径（`--filesystem=host` 不覆盖 /usr，宿主 /usr/bin 在沙盒里是
    空的名字），经 `flatpak-spawn --host` 转到宿主。

    裸命令名（不含 `/`）原样返回：交给沙盒 PATH 解析，找不到就让 Popen
    抛 FileNotFoundError，由调用方按「工具缺失」处理——与 deb 包的行为
    一致，不在这一层替用户猜宿主路径。
    '''
    argv = list(argv)
    if not argv:
        return argv
    if flatpak is None:
        flatpak = is_flatpak()
    if not flatpak:
        return argv

    executable = argv[0]
    if not executable or '/' not in executable:
        return argv
    if os.path.exists(executable):
        return argv

    spawn = flatpak_spawn()
    if spawn is None:
        return argv
    return [spawn, '--host'] + argv


def host_fallback_argv(argv):
    '''「沙盒内优先，宿主兜底」：沙盒里找不到 argv[0] 才换成宿主同名工具。

    与 `spawn_argv` 的分工：`spawn_argv` 用于调用点已经知道那是宿主工具的
    场景（typst / tinymist / phitex / git），只看路径在不在沙盒里；这里是
    **同一个命令名**、沙盒优先的场景——典型的构建命令：沙盒里有 latexmk 就
    用 texlive 扩展那份，没有 tectonic 才去宿主找。

    裸命令名先查沙盒 PATH；查到就原样返回（扩展里的 TeX 优先于宿主，避免
    用户装了两套 TeX 时行为漂移）。
    '''
    argv = list(argv)
    if not argv or not is_flatpak():
        return argv

    name = argv[0]
    if os.path.sep in name:
        return spawn_argv(argv)
    if shutil.which(name) is not None:
        return argv
    host_path = which_on_host(name)
    if host_path is None:
        return argv
    return spawn_argv([host_path] + argv[1:])


def host_command(name, args=()):
    '''启动一个「宿主优先」的工具，返回 Popen 用的 argv。

    非 Flatpak 下与 `[name, *args]` 完全等价（裸命令名走 PATH），因此
    所有调用点在 deb / Windows / macOS 上的行为一个字都没变。
    '''
    if not is_flatpak():
        return [name] + list(args)
    return spawn_argv([which_on_host(name) or name] + list(args))
