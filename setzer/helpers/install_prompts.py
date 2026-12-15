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
    '''统一安装契约：自主识别系统，完成用户级安装、PATH 与可用性验证。'''
    return _(
        'Install {tool} from {url} for NeoSetzer. Detect the operating system, '
        'prefer an official package or release, and install for the current user '
        'only: no sudo and no system-wide directories. Make `{executable}` '
        'available on this user\'s PATH, verify that it runs, and report the '
        'installed version and any manual PATH step. If blocked, give the exact '
        'blocker and the single action still required. Do not modify NeoSetzer '
        'itself.{extra}').format(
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


def tinymist():
    return _install_prompt(
        'Tinymist', 'https://github.com/Myriad-Dreamin/tinymist', 'tinymist')
