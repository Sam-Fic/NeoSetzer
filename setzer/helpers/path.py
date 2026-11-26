#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import os.path


def get_abspath(filename, dirname):

    if os.path.isabs(filename):
        return filename
    else:
        return os.path.normpath(os.path.join(dirname, filename))


def get_relative_path(filename, base_dir):
    '''把 filename 表示成相对 base_dir 的路径。

    调用方（各右键菜单的「复制相对路径」）需要的是「能直接粘进文档的文本」，
    因此无可用的基准目录、或路径跨盘无法相对化（Windows 上 os.path.relpath
    抛 ValueError）时，回退成原样的绝对路径，而不是报错或给出空串。
    '''

    if not filename or not base_dir:
        return filename
    try:
        return os.path.relpath(filename, base_dir)
    except ValueError:
        return filename


