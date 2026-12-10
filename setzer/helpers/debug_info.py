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

import os
import platform


def _module_version(module):
    try:
        return '{}.{}.{}'.format(module.get_major_version(),
                                 module.get_minor_version(),
                                 module.get_micro_version())
    except Exception:  # Diagnostic collection must never prevent startup.
        return 'unknown'


def _gui_versions():
    '''GTK / libadwaita / GtkSourceView / PyGObject 版本。'''
    versions = {'gtk': 'unknown', 'libadwaita': 'unknown',
                'gtksourceview': 'unknown', 'pygobject': 'unknown'}
    try:
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        gi.require_version('GtkSource', '5')
        from gi.repository import Adw, Gtk, GtkSource
    except Exception:  # GI may raise GLib.GError while resolving a typelib.
        return versions
    versions['gtk'] = _module_version(Gtk)
    versions['libadwaita'] = _module_version(Adw)
    versions['gtksourceview'] = _module_version(GtkSource)
    info = getattr(gi, 'version_info', None)
    if info:
        versions['pygobject'] = '.'.join(str(part) for part in info)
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
        lines.append('Log: ' + log_path)
    return '\n'.join(lines)
