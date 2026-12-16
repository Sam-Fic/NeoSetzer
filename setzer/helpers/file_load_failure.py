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
# along with this program. If not, see <https://www.gnu.org/licenses/>.

'''读盘失败的原因分类与用户可见文案。

独立成模块而不是挂在 document.py 上：document → document_controller →
dialog_locator → open_document 这条导入链里，open_document 需要这些常量，
放在 document.py 会造成循环导入。本模块只依赖 os 与注入的翻译函数，可以
被任何层安全引用。
'''

import os

# populate_from_filename 失败原因：由用户显式打开的入口区分反馈文案。
# NO_FILENAME 只出现在内部误用路径，不对用户负责。
LOAD_FAILURE_NO_FILENAME = 'no_filename'
LOAD_FAILURE_MISSING = 'missing'
LOAD_FAILURE_UNREADABLE = 'unreadable'


def describe_file_load_failure(filename, reason, error=None, full_path=False):
    '''把读盘失败原因变成可直接放进 toast 的文案（不含 markup）。

    调用方负责转义。无法访问与存在但不可读分开说明，但都不推断文件已被
    删除：未挂载的卷和断开的网络目录同样会访问失败，重试可能在恢复后成功。
    默认只显示文件名（toast 空间有限）；批量入口传 full_path=True，同名文件
    才分得清是哪一个。
    '''
    name = filename if full_path else (os.path.basename(filename) if filename else '')
    if reason == LOAD_FAILURE_UNREADABLE:
        message = _('Could not read {filename}').format(filename=name)
        if isinstance(error, PermissionError):
            message = _('Permission denied: {filename}').format(filename=name)
    else:
        message = _('File is currently unavailable: {filename}').format(filename=name)
    return message
