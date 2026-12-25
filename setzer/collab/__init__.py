# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''NeoSetzer 实时协作（由外部 TeXWerk 服务端提供浏览器端协作）。

设计边界：
- TeXWerk 由用户自行克隆、构建并配置目录；NeoSetzer 不下载、不安装它。
- 共享项目目录保持原路径不动：本机服务端在隔离挂载命名空间里通过
  bind-mount 读取/写回原目录。
- 文本同步直连 TeXWerk 原生 Yjs WebSocket（非 bridge 模式，避免被标记为
  「agent」光标），并通过 sidecar 做 UTF-16/code-point 换算与撤销隔离。
'''
