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
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

'''运行环境信息：关于对话框「故障排除」页与日志会话头共用同一份。

只取静态值（平台、库版本、环境变量、Flatpak 标记），不启动子进程，
所以打开对话框或写日志头都没有可感知延迟。TeX 工具链刻意不在这里
探测：它按项目配置，且 Flatpak 下要经 flatpak-spawn 去宿主找，代价远
高于收益，编译出错时引擎名本来就在构建日志里。
'''

import importlib
import os
import platform


def _module_version(module):
    '''取主/次/微版本。

    这些属性会真正调用共享库里的符号：typelib 能加载、但对应 dylib 不在时，
    抛的是 gi.repository.GLib.GError 而不是 AttributeError。诊断信息是尽力
    而为，任何异常都不该把启动流程带走——issue #17 的 macOS 包正是死在这里。
    '''
    try:
        return '{}.{}.{}'.format(module.get_major_version(),
                                 module.get_minor_version(),
                                 module.get_micro_version())
    except Exception:
        return 'unknown'


def _namespace_version(namespace, api_version):
    '''导入一个 GI 命名空间并返回版本；缺失或损坏时返回 unknown。'''
    try:
        import gi
        gi.require_version(namespace, api_version)
        module = importlib.import_module('gi.repository.' + namespace)
    except Exception:
        return 'unknown'
    return _module_version(module)


def _gui_versions():
    '''GTK / libadwaita / GtkSourceView / PyGObject 版本。

    三个命名空间分别探测：其中之一坏掉（典型是 typelib 指向的 dylib 没打进
    包）时，其余版本仍要能报出来，方便定位到底是哪个库缺了。
    '''
    versions = {
        'gtk': _namespace_version('Gtk', '4.0'),
        'libadwaita': _namespace_version('Adw', '1'),
        'gtksourceview': _namespace_version('GtkSource', '5'),
        'pygobject': 'unknown',
    }
    try:
        import gi
        info = getattr(gi, 'version_info', None)
        if info:
            versions['pygobject'] = '.'.join(str(part) for part in info)
    except Exception:
        pass
    return versions


def _package():
    try:
        from setzer.helpers import sandbox
        return 'Flatpak' if sandbox.is_flatpak() else 'native'
    except ImportError:
        return 'unknown'


def _session():
    '''Wayland/X11 与桌面名；非 Linux 会话通常两者皆空，返回 None。'''
    session_type = os.environ.get('XDG_SESSION_TYPE', '').strip()
    desktop = os.environ.get('XDG_CURRENT_DESKTOP', '').strip()
    if not session_type and not desktop:
        return None
    if session_type and desktop:
        return '{} ({})'.format(session_type, desktop)
    return session_type or desktop


def _tildify(path):
    '''把家目录前缀换成 ``~``。

    这份文本会被原样粘进 issue（关于对话框 → 故障排除），带着
    ``/home/<用户名>`` 就等于把提交者的系统账号公开了。``~`` 既是 POSIX
    惯例、用户也看得懂，粘到终端里照样能直接打开。
    '''
    home = os.path.expanduser('~')
    if not home or home == '~':
        return path
    home = home.rstrip(os.sep)
    if path == home:
        return '~'
    prefix = home + os.sep
    if path.startswith(prefix):
        return '~' + os.sep + path[len(prefix):]
    return path


def _locale():
    for name in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        value = os.environ.get(name, '').strip()
        if value:
            return value
    return None


def build(version=None):
    '''返回多行纯文本。标签保持英文，便于在 issue 里检索与粘贴。'''
    lines = [
        'NeoSetzer version: {}'.format(version or 'unknown'),
        'OS: {} {}'.format(platform.system(), platform.release()),
        # 架构必须记：两种轮子的 ABI（numpy cpXXX）、TeX Live 的 bin 目录名
        # 和运行时扩展都按 x86_64 / aarch64 分叉，缺了就分不清是谁的包坏了。
        'Arch: {}'.format(platform.machine() or 'unknown'),
        'Python: {}'.format(platform.python_version()),
    ]
    gui = _gui_versions()
    lines.append('GTK: ' + gui['gtk'])
    lines.append('libadwaita: ' + gui['libadwaita'])
    lines.append('GtkSourceView: ' + gui['gtksourceview'])
    lines.append('PyGObject: ' + gui['pygobject'])
    lines.append('Package: ' + _package())
    session = _session()
    if session:
        lines.append('Session: ' + session)
    locale = _locale()
    if locale:
        lines.append('Locale: ' + locale)
    from setzer.helpers import app_log
    log_path = app_log.get_active_log_path()
    if log_path:
        lines.append('Log: ' + _tildify(log_path))
    return '\n'.join(lines)
