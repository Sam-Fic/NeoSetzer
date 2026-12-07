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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''构建类型开关与夜间构建的窗口标记。

meson 在配置时按 -Dnightly 生成 setzer/_build_info.py（NIGHTLY = True/False）
并随包安装；源码树与 scripts/dev 的入口没有这个模块，按正式版处理。

libadwaita 只在 window 带 "devel" 样式类时才会把标题栏画成斜纹水印
（Adwaita 样式表的 window.devel 规则）；把图标换成 Devel 版不会自动带上
这个类，必须由应用自己加。GNOME 自己的夜间应用也是这么做的。
'''

try:
    from setzer._build_info import NIGHTLY
except ImportError:
    NIGHTLY = False


def apply_devel_style(window):
    '''夜间构建给窗口挂 "devel" 类；正式版不动。'''
    if NIGHTLY:
        window.add_css_class('devel')
