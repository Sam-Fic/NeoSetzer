# Copyright (C) 2026-present Sam-Fic
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''外部可执行工具的安装提示词。

提示词只写意图与约束，不写死命令、URL 校验和与版本号：这些会随上游发版
漂移，过时后反而误导。NeoSetzer 自己不下载、不执行远程脚本，只把提示词
交给用户选择的 AI Agent，或让用户按项目页自行安装。'''


def _install_prompt(tool, url, executable, extra=''):
    '''统一安装契约：自主识别系统，用户级或系统级安装均可；自己跑不了的
    步骤把命令交给用户执行。'''
    return _(
        'Install {tool} from {url} for NeoSetzer. Detect the operating system, '
        'prefer an official package or release, and install it where it fits '
        '(system-wide or for the current user). Make `{executable}` available on '
        'PATH, verify that it runs, and report the installed version. If a step '
        'needs privileges you do not have or interactive confirmation (for '
        'example sudo or an administrator prompt), give the user the exact '
        'command to run. Do not modify NeoSetzer itself.{extra}').format(
            tool=tool, url=url, executable=executable,
            extra=(' ' + extra) if extra else '')


def phitex():
    # PhiTeX 不随 NeoSetzer 打包：AGPL-3.0-only 与 GPL-3 的打包纠缠只是
    # 次要原因，主要成本是单个二进制约 174 MB 与每轮 CI 的 Rust 构建。
    return _install_prompt(
        'PhiTeX', 'https://github.com/accl-kaust/PhiTeX', 'phitex',
        _('Do not compile PhiTeX into NeoSetzer or bundle it in a NeoSetzer package.'))


def typst():
    return _install_prompt(
        'Typst', 'https://github.com/typst/typst', 'typst')


def chktex():
    '''chktex 安装提示词：通常是 TeX 发行版的一部分，也可单独安装。'''
    return _(
        'Install chktex for NeoSetzer. Detect the operating system, prefer an '
        'official package or release, and install it where it fits (system-wide or '
        'for the current user); it is usually included in a TeX distribution '
        '(TeX Live, MiKTeX, MacTeX), or available as a standalone package. Make '
        '`chktex` available on PATH, verify that it runs, and report the installed '
        'version. If a step needs privileges you do not have or interactive '
        'confirmation (for example sudo or an administrator prompt), give the user '
        'the exact command to run. Restart NeoSetzer afterwards. Do not modify '
        'NeoSetzer itself.'
    )


def spellchecking():
    '''拼写检查依赖：pyenchant 库 + hunspell 词典。'''
    return _(
        'Enable spell checking for NeoSetzer by installing the pyenchant library and '
        'hunspell dictionaries. Detect the operating system and the Python '
        'environment NeoSetzer runs with, install pyenchant into that environment '
        '(and the system hunspell libraries it needs), and make sure at least one '
        'hunspell dictionary is available to enchant (for example en_US). Verify '
        'that `import enchant` works and that enchant lists at least one language, '
        'and report what you installed. If a step needs privileges you do not have '
        'or interactive confirmation (for example sudo or an administrator prompt), '
        'give the user the exact command to run. Restart NeoSetzer afterwards. Do '
        'not modify NeoSetzer itself.'
    )


def latex():
    '''TeX 发行版安装提示词：Windows 用 MiKTeX、macOS 用 MacTeX、Linux 用 TeX Live。'''
    return _(
        'Install a LaTeX distribution for NeoSetzer: MiKTeX on Windows, MacTeX on '
        'macOS, or TeX Live from the system package manager on Linux. Detect the '
        'operating system, prefer an official package or release, and install it '
        'where it fits (system-wide or for the current user), including the common '
        'engines (pdflatex, xelatex, lualatex) and latexmk. Make `pdflatex`, '
        '`xelatex`, `lualatex` and `latexmk` available on PATH, verify that each '
        'runs, and report the installed versions. If a step needs privileges you do '
        'not have or interactive confirmation (for example sudo or an administrator '
        'prompt), give the user the exact command to run. Restart NeoSetzer '
        'afterwards. Do not modify NeoSetzer itself.'
    )


def tinymist():
    return _install_prompt(
        'Tinymist', 'https://github.com/Myriad-Dreamin/tinymist', 'tinymist')


TEXWERK_URL = 'https://github.com/Sam-Fic/texwerk'


def texwerk():
    '''TeXWerk 是源码运行服务而非 PATH 命令：请 Agent 克隆、构建并报告目录。

    NeoSetzer 不下载、不安装 TeXWerk；它只启动用户已构建 checkout 里的
    `src/server/main.ts`，并要求网页端产物 `dist/client/index.html` 已生成。
    '''
    return _(
        'Install and build the NeoSetzer fork of TeXWerk from {url} for '
        'NeoSetzer collaboration (this fork lets NeoSetzer own compilation '
        'with PhiTeX while browsers collaborate through TeXWerk). '
        'Detect the operating system and verify Node.js 22.18 or newer (and '
        'bubblewrap on Linux) is available, installing them when missing '
        '(system-wide or per-user; if a step needs privileges you do not have, '
        'give the user the exact command to run). Clone the repository into a '
        'user-owned directory that will not be deleted (not a temporary '
        'folder), run its npm dependencies install and build so that '
        '`dist/client/index.html` exists, and verify `src/server/main.ts`, '
        '`src/server/hostCompile.ts` and `node_modules` are present. Do not '
        'run a permanent daemon and do not expose it to the public internet. '
        'In your final reply, report the absolute path of the built checkout '
        'root and the Node.js version. Do not modify NeoSetzer itself.'
    ).format(url=TEXWERK_URL)
