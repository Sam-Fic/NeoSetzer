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

'''Typst/Tinymist 可执行文件与字体目录的共享处理。'''

import os
import shutil
import subprocess

from setzer.document.build_system.builder.builder_build import popen_no_window
from setzer.helpers import sandbox


VERSION_TIMEOUT_SECONDS = 2


def resolve_executable(configured, command):
    '''返回实际启动路径；自定义路径优先，空配置查 PATH。

    自定义路径不存在时不静默回退到 PATH：用户明确选择了某个文件，回退
    会让“界面里显示的路径”和真正运行的程序不一致。

    找不到时问宿主 PATH（Flatpak 沙盒里宿主装的 typst/tinymist 不在沙盒
    PATH 上）；拿到的宿主路径由调用点交给 sandbox.spawn_argv 启动。
    '''
    if isinstance(configured, str):
        configured = configured.strip()
        if configured:
            return os.path.expanduser(configured)
    path = shutil.which(command)
    if path:
        return path
    return sandbox.which_on_host(command)


def split_font_directories(raw, separator=None):
    '''按平台路径分隔符拆分字体目录，不按空格拆分。'''
    if not isinstance(raw, str):
        return []
    if separator is None:
        separator = os.pathsep
    directories = []
    for value in raw.split(separator):
        value = value.strip()
        if value:
            directories.append(value)
    return directories


def _font_directory_key(directory):
    expanded = os.path.expanduser(directory)
    return os.path.normcase(os.path.normpath(expanded))


def append_font_directories(raw, directories, separator=None):
    '''把新目录追加到已有设置，保留已有 ~ 写法并去重。'''
    if separator is None:
        separator = os.pathsep
    current = split_font_directories(raw, separator)
    seen = {_font_directory_key(directory) for directory in current}
    for directory in directories:
        if not isinstance(directory, str):
            continue
        directory = directory.strip()
        if not directory:
            continue
        key = _font_directory_key(directory)
        if key in seen:
            continue
        current.append(directory)
        seen.add(key)
    return separator.join(current)


def probe_executable(configured, command, timeout=VERSION_TIMEOUT_SECONDS):
    '''后台探测工具版本，返回可供首选项直接使用的状态字典。

    status:
      ok           进程可启动；version 可能为空（例如 --version 输出异常）
      missing      PATH 中没有找到，或自定义文件无法执行
      unavailable  找到路径但没有执行权限/无法启动
      timeout      进程可启动但没有在限时内退出
    '''
    path = resolve_executable(configured, command)
    result = {
        'command': command,
        'path': path,
        'version': '',
        'status': 'missing',
        'detail': '',
    }
    if not path:
        return result

    try:
        process = popen_no_window(
            sandbox.spawn_argv([path, '--version']),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors='replace')
    except FileNotFoundError:
        return result
    except PermissionError:
        result['status'] = 'unavailable'
        return result
    except OSError as error:
        result['status'] = 'unavailable'
        result['detail'] = str(error)
        return result

    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.communicate(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            pass
        result['status'] = 'timeout'
        return result
    except OSError as error:
        result['status'] = 'unavailable'
        result['detail'] = str(error)
        return result

    for line in (output or '').splitlines():
        line = line.strip()
        if line:
            result['version'] = line
            break
    # 即使版本命令返回非零，只要进程能启动，也不能把它误报成“未安装”。
    result['status'] = 'ok'
    return result
