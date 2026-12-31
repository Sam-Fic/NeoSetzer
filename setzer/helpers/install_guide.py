#!/usr/bin/env python3
# coding: utf-8
#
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

'''按宿主系统生成「工具缺失」的用户可见安装指引。

只产出文案，不下载、不执行任何远程脚本。平台判定用 sys.platform，
并通过可选参数注入，便于在无 GUI 的单元测试里覆盖三套系统分支。

文案在函数调用时构造：_() 由 setzer.in 注入 builtins，模块导入阶段
不能调用。Flatpak 的分支由调用方保留（它的指南讲的是沙盒，不是宿主
发行版），本模块只覆盖原生 Windows / macOS / Linux。

Linux 分支的 msgid 与拆分前逐字相同，旧译文原样保留；新增的只是
Windows / macOS 两套文案。
'''

import sys


WINDOWS = 'windows'
MACOS = 'macos'
LINUX = 'linux'


def host_system(platform_name=None):
    '''返回 windows / macos / linux；未知平台按 Linux 处理。

    MSYS2 / UCRT64 下的 Python 仍是 win32，Darwin 是 darwin。
    可选参数用于测试注入，避免 mock 整个 sys 模块。
    '''
    platform_name = sys.platform if platform_name is None else platform_name
    if platform_name == 'win32':
        return WINDOWS
    if platform_name == 'darwin':
        return MACOS
    return LINUX


def is_windows(platform_name=None):
    return host_system(platform_name) == WINDOWS


def is_macos(platform_name=None):
    return host_system(platform_name) == MACOS


def is_linux(platform_name=None):
    return host_system(platform_name) == LINUX


def interpreter_missing_body(interpreter_name, platform_name=None):
    '''「LaTeX 解释器缺失」弹窗正文；调用方负责 Flatpak 分支。

    latexmk 在 TeX Live / MiKTeX / MacTeX 里都随发行版提供，所以缺它时
    也是装发行版，只是结尾改成「在偏好里关掉 latexmk」。
    '''
    system = host_system(platform_name)
    if interpreter_name == 'latexmk':
        if system == WINDOWS:
            return _('''NeoSetzer is configured to run builds through "latexmk", which seems to be missing on this system.

Install a TeX distribution for Windows:
• winget install -e --id MiKTeX.MiKTeX
• or download MiKTeX from https://miktex.org/download

MiKTeX includes latexmk. Restart NeoSetzer afterwards, or turn off latexmk in Preferences ▸ Build System.''')
        if system == MACOS:
            return _('''NeoSetzer is configured to run builds through "latexmk", which seems to be missing on this system.

Install a TeX distribution for macOS:
• brew install --cask mactex
• or download MacTeX from https://tug.org/mactex/

MacTeX includes latexmk. Restart NeoSetzer afterwards, or turn off latexmk in Preferences ▸ Build System.''')
        # 原文案逐字保留：msgid 不变，旧译文继续生效。
        return _('''NeoSetzer is configured to run builds through "latexmk", which seems to be missing on this system.

You can install it with:
• Ubuntu/Debian: sudo apt install latexmk
• Fedora: sudo dnf install latexmk
• Arch Linux: sudo pacman -S latexmk

Or turn off latexmk in Preferences ▸ Build System.''')

    if system == WINDOWS:
        return _('''NeoSetzer is configured to use "{interpreter}" which seems to be missing on this system.

Install a TeX distribution for Windows:
• winget install -e --id MiKTeX.MiKTeX
• or download MiKTeX from https://miktex.org/download

Restart NeoSetzer afterwards, or choose a different interpreter in Preferences.''').format(
            interpreter=interpreter_name)
    if system == MACOS:
        return _('''NeoSetzer is configured to use "{interpreter}" which seems to be missing on this system.

Install a TeX distribution for macOS:
• brew install --cask mactex
• or download MacTeX from https://tug.org/mactex/

Restart NeoSetzer afterwards, or choose a different interpreter in Preferences.''').format(
            interpreter=interpreter_name)
    return _('''NeoSetzer is configured to use "{interpreter}" which seems to be missing on this system.

You can install it with:
• Ubuntu/Debian: sudo apt install texlive-latex-base
• Fedora: sudo dnf install texlive-scheme-medium
• Arch Linux: sudo pacman -S texlive-core

Or choose a different interpreter in Preferences.''').format(interpreter=interpreter_name)


def missing_latex_note(platform_name=None):
    '''偏好页「没有解释器」的提示，Flatpak 分支由调用方保留。'''
    system = host_system(platform_name)
    if system == WINDOWS:
        return _('No LaTeX interpreter found. Install a TeX distribution with '
                 '"winget install -e --id MiKTeX.MiKTeX", or download MiKTeX from '
                 'https://miktex.org/download')
    if system == MACOS:
        return _('No LaTeX interpreter found. Install a TeX distribution with '
                 '"brew install --cask mactex", or download MacTeX from '
                 'https://tug.org/mactex/')
    return _('No LaTeX interpreter found. For instructions on installing LaTeX see <a href="https://en.wikibooks.org/wiki/LaTeX/Installation">https://en.wikibooks.org/wiki/LaTeX/Installation</a>')


def latex_download_link(platform_name=None):
    '''偏好页「未找到解释器」行的手动安装入口：(按钮文案, 官方下载页)。

    与 missing_latex_note 里的下载地址保持一致；Flatpak 分支由调用方保留。
    '''
    system = host_system(platform_name)
    if system == WINDOWS:
        return _('Download MiKTeX'), 'https://miktex.org/download'
    if system == MACOS:
        return _('Download MacTeX'), 'https://tug.org/mactex/'
    return _('Get LaTeX'), 'https://www.latex-project.org/get/'


def missing_webkit_message(platform_name=None):
    '''Typst 预览缺 WebKit 时的说明；gir 包名只在 Linux 发行版里有意义。'''
    if host_system(platform_name) == LINUX:
        return _('WebKit is not installed, so the Typst preview opens in your '
                 'browser. Install gir1.2-webkit-6.0 to embed it.')
    # 与 Flatpak 分支复用同一条已译 msgid。
    return _('This build has no embedded WebKit. The Typst preview opens in your browser.')


def missing_terminal_message(platform_name=None):
    '''外部终端缺失时的报错；gnome-terminal / xterm 是 Linux 软件。'''
    system = host_system(platform_name)
    if system == WINDOWS:
        return _('No terminal emulator available. Set a custom terminal in Preferences '
                 '(for example wt.exe or cmd.exe).')
    if system == MACOS:
        return _('No terminal emulator available. Install iTerm2 or set a custom '
                 'terminal in Preferences.')
    return _('No terminal emulator available. Install gnome-terminal / xterm or '
             'set a custom terminal in Preferences.')


def terminal_command_tooltip(platform_name=None):
    '''偏好页「终端命令」输入框的提示。'''
    system = host_system(platform_name)
    if system == WINDOWS:
        return _('Leave empty to detect automatically (wt.exe / cmd.exe).')
    if system == MACOS:
        return _('Leave empty to detect automatically (iTerm2 / Terminal).')
    return _('Leave empty to detect automatically (gnome-terminal / xterm / '
             'konsole / …). Under Flatpak, flatpak-spawn --host is added automatically.')
