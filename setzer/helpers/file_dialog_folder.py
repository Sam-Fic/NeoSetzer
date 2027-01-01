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

'''文件对话框「记忆上次文件夹」。

GTK4 的 Gtk.FileDialog 没有内建的位置记忆：每次不设 initial_folder 就回
主页（或门户默认值）。本模块把最近一次用户通过文件选择器**选中**文件所在
的文件夹持久化到 settings（app_file_dialogs.last_folder），各文件对话框
打开前用它作初始目录。

注意：对话框被用户取消时 GTK4 不暴露用户浏览到了哪个文件夹，所以「上次
位置」的粒度是上一次成功选中的文件所在目录——与多数桌面应用一致。

本模块顶层不 import gi / ServiceLocator（前者无法 headless 导入会拖累
gi-free 测试约定，后者构造 Settings 需要 config 目录）。settings 通过
_get_settings() 惰性获取；测试直接传入假 settings 对象即可。
'''

import os.path

_SETTINGS_SECTION = 'app_file_dialogs'
_SETTINGS_KEY = 'last_folder'


def _get_settings():
    from setzer.app.service_locator import ServiceLocator
    return ServiceLocator.get_settings()


def get_last_folder(settings=None):
    '''返回上次文件对话框用过的文件夹路径；未记录或已失效返回 None。'''
    if settings is None:
        settings = _get_settings()
    path = settings.get_value(_SETTINGS_SECTION, _SETTINGS_KEY)
    if isinstance(path, str) and path and os.path.isdir(path):
        return path
    return None


def remember_last_folder(path, settings=None):
    '''记录文件对话框用过的文件夹。path 可为文件或目录路径；无效则忽略。'''
    if not isinstance(path, str) or not path:
        return
    folder = path
    if not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    if not folder or not os.path.isdir(folder):
        return
    if settings is None:
        settings = _get_settings()
    settings.set_value(_SETTINGS_SECTION, _SETTINGS_KEY, folder)
