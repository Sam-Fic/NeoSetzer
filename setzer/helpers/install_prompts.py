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


def phitex():
    # PhiTeX 不随 NeoSetzer 打包：AGPL-3.0-only 与 GPL-3 的打包纠缠只是
    # 次要原因，主要成本是单个二进制约 174 MB 与每轮 CI 的 Rust 构建。
    return _(
        'Install PhiTeX on this computer for me: https://github.com/accl-kaust/PhiTeX '
        '— a separately built TeX engine I want to use as the LaTeX interpreter in '
        'NeoSetzer. Choose whatever is appropriate for this operating system, verify '
        'what you download, and install it so that `phitex` is on PATH for my user '
        'account without sudo and without writing into system directories. Then check '
        'it works and show me what you did. Do not compile PhiTeX into NeoSetzer or '
        'bundle it in a NeoSetzer package.')


def typst():
    return _(
        'Install Typst on this computer for me: https://github.com/typst/typst '
        '— the compiler NeoSetzer uses to build Typst documents. Choose whatever '
        'is appropriate for this operating system, verify what you download, and '
        'install it so that `typst` is on PATH for my user account without sudo '
        'and without writing into system directories. Then check it works and '
        'show me what you did.')


def tinymist():
    return _(
        'Install Tinymist on this computer for me: '
        'https://github.com/Myriad-Dreamin/tinymist — the language server '
        'NeoSetzer uses for Typst completion, live diagnostics and live preview. '
        'Choose whatever is appropriate for this operating system, verify what '
        'you download, and install it so that `tinymist` is on PATH for my user '
        'account without sudo and without writing into system directories. Then '
        'check it works and show me what you did.')