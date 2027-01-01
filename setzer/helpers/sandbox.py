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

import glob
import os
import shlex
import shutil
import subprocess
import sys
import time


# flatpak 自己在沙盒根上挂的标记文件，与 FLATPAK_ID 环境变量互为冗余。
_FLATPAK_INFO_PATH = '/.flatpak-info'

# 应用 id 的静态兜底值；运行时以 FLATPAK_ID 为准（构建/调试环境可能没有）。
APP_ID = 'io.github.sam_fic.NeoSetzer'

_cache = {'flatpak': None}

# 宿主工具探测结果：name -> (path|None, checked_at)。命中缓存后 snippet
# hover、字数统计这类高频调用不再每次 fork 一个 flatpak-spawn。未找到的
# 结果只缓存几秒：用户可能在应用运行期间安装 chktex/texcount，不能要求
# 重启才能发现。找到的路径缓存到进程结束（工具被卸载/移动是罕见事件）。
_HOST_PATH_CACHE_TTL_SECONDS = 5.0
_host_path_cache = {}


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
    _host_path_cache.clear()


def app_id():
    '''当前运行的 Flatpak 应用 id；沙盒外退回本 fork 的固定 id。'''
    return os.environ.get('FLATPAK_ID') or APP_ID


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

    结果按 ``_HOST_PATH_CACHE_TTL_SECONDS`` 缓存（命中路径永久缓存，未命中
    5 秒后重试）：snippet 预览与字数统计会在每次输入/每秒调用，不能每次都
    fork 一个 flatpak-spawn。
    '''
    if not name:
        return None
    if not is_flatpak():
        return shutil.which(name)

    cached = _host_path_cache.get(name)
    if cached is not None:
        path, checked_at = cached
        if (path is not None or
                time.monotonic() - checked_at < _HOST_PATH_CACHE_TTL_SECONDS):
            return path

    path = _probe_host_path(name, timeout)
    _host_path_cache[name] = (path, time.monotonic())
    return path


def _probe_host_path(name, timeout):
    '''which_on_host 的未缓存实现。'''
    spawn = flatpak_spawn()
    if spawn is not None:
        # 先走登录 shell：`flatpak-spawn --host` 不带沙盒的环境变量，宿主
        # 进程默认拿 session-helper 自己的环境（只有 `--env` 显式传的变量
        # 才会被覆盖过去），其中的 PATH 未必包含 ~/.local/bin——而 phitex /
        # typst / tinymist 常装在 ~/.local/bin（cargo install 的默认落点）
        # 或 /usr/local/bin，直接 `which` 会漏，结果就是「装了却显示未安装」。
        # sh -lc 读宿主 profile，拿到的才是用户真实的 PATH。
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
    宿主路径（宿主 /usr/bin 不在沙盒的挂载里，名字解析不到），经
    `flatpak-spawn --host` 转到宿主。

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


def host_command(name, args=(), env=None):
    '''启动一个「宿主优先」的工具，返回 Popen 用的 argv。

    非 Flatpak 下与 `[name, *args]` 完全等价（裸命令名走 PATH），因此
    所有调用点在 deb / Windows / macOS 上的行为一个字都没变。

    env holds variables the command depends on. flatpak-spawn --host does not
    pass its own environment on, so they have to be named on its command line.
    Callers still set them for Popen, which covers every other case.
    '''
    if not is_flatpak():
        return [name] + list(args)
    argv = spawn_argv([which_on_host(name) or name] + list(args))
    if env and argv[1:2] == ['--host']:
        argv[2:2] = ['--env={}={}'.format(*item) for item in env.items()]
    return argv


_TEXLIVE_ROOT = '/app/texlive'


def _texlive_perl_paths(root):
    '''按扩展里的实际目录发现 perl 的库目录与 @INC 目录。

    perl 小版本随扩展分支走，写死版本号会在扩展更新后失效，所以遍历
    `lib/perl5/<版本>/<arch>-linux`。返回 (LD_LIBRARY_PATH 段, PERL5LIB
    段)；扩展未安装时两者都为空。
    '''
    library_dirs = [os.path.join(root, 'lib')]
    include_dirs = []
    perl_root = os.path.join(root, 'lib', 'perl5')
    try:
        entries = sorted(os.listdir(perl_root))
    except OSError:
        return [], []

    for name in entries:
        version_dir = os.path.join(perl_root, name)
        if name == 'site_perl' or not name[:1].isdigit():
            continue
        if not os.path.isdir(version_dir):
            continue
        include_dirs.append(version_dir)
        for arch_dir in sorted(glob.glob(os.path.join(version_dir, '*-linux'))):
            include_dirs.append(arch_dir)
            core_dir = os.path.join(arch_dir, 'CORE')
            if os.path.isdir(core_dir):
                library_dirs.append(core_dir)
        site_dir = os.path.join(perl_root, 'site_perl', name)
        if os.path.isdir(site_dir):
            include_dirs.append(site_dir)
            include_dirs.extend(
                sorted(glob.glob(os.path.join(site_dir, '*-linux'))))
    return library_dirs, include_dirs


def _prepend_env_paths(env, name, paths):
    '''把 paths 去重前置到 env[name]，保留调用方已有的值（如终端的配置）。'''
    merged = []
    for path in list(paths) + [p for p in env.get(name, '').split(os.pathsep) if p]:
        if path not in merged:
            merged.append(path)
    if merged:
        env[name] = os.pathsep.join(merged)


def apply_texlive_perl_env(env=None, root=_TEXLIVE_ROOT):
    '''补齐 texlive 扩展里 perl 脚本的运行时搜索路径（原地修改 env）。

    扩展的 perl 在构建时把 RPATH 与 @INC 写死成 /usr/lib/sdk/texlive/...；
    作为应用扩展挂载后真实路径是 /app/texlive，两个目录都不存在 →
    `libperl.so: cannot open shared object file` 或找不到 core 模块。
    texcount / latexmk / biber 全是 perl 进程，一挂全挂；texcount 尤其
    隐蔽：进程能启动并留下错误文本，统计面板只会一直显示问号。

    deb / Windows / macOS 上没有 /app/texlive，函数直接返回，不做任何事。
    '''
    if env is None:
        env = os.environ
    library_dirs, include_dirs = _texlive_perl_paths(root)
    if not include_dirs:
        return env
    _prepend_env_paths(env, 'LD_LIBRARY_PATH', library_dirs)
    _prepend_env_paths(env, 'PERL5LIB', include_dirs)
    return env


def is_document_portal_path(path, runtime_dir=None):
    '''路径是否位于 Flatpak document portal 的挂载树下。

    portal 把单个文件或整个目录映射到 ``$XDG_RUNTIME_DIR/doc/<id>/...``；
    宿主机上直接可见的路径（Documents、override 授权的目录）不在此列。
    '''
    if not isinstance(path, str) or not path:
        return False
    roots = []
    runtime = runtime_dir if runtime_dir is not None else os.environ.get('XDG_RUNTIME_DIR')
    if runtime:
        roots.append(os.path.join(runtime, 'doc'))
    # Windows 的 os 没有 getuid；那里也没有 document portal。
    if hasattr(os, 'getuid'):
        roots.append(os.path.join('/run/user', str(os.getuid()), 'doc'))
    try:
        real = os.path.realpath(os.path.abspath(path))
    except OSError:
        return False
    for root in roots:
        try:
            if os.path.commonpath((real, os.path.realpath(root))) == os.path.realpath(root):
                return True
        except ValueError:
            continue
    return False


def document_portal_host_path(path):
    '''Real host path of a file or folder in the document portal, or None.'''
    if not is_document_portal_path(path) or not hasattr(os, 'getxattr'):
        return None
    try:
        value = os.getxattr(path, 'user.document-portal.host-path')
    except OSError:
        return None
    return os.fsdecode(value).rstrip('\0') or None


def spawn_in_directory(argv, cwd):
    '''Return (argv, cwd) so that a host command starts in the right folder.

    flatpak-spawn passes its own working directory on, but the portal mount
    (/run/flatpak/doc) does not exist on the host. The host's view of it under
    /run/user is no substitute: git loses its working directory there. So start
    the command in the real folder. Any other command is returned unchanged.
    '''
    argv = list(argv)
    if len(argv) < 2 or argv[1] != '--host' or cwd is None:
        return argv, cwd
    host_path = document_portal_host_path(cwd)
    if host_path is None:
        return argv, cwd
    return argv[:2] + ['--directory=' + host_path] + argv[2:], '/'
