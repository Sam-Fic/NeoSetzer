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

"""TeXWerk 实时协作功能开关的单一查询点。

`preferences.collab_enabled`（Preferences → General → TeXWerk Live
Collaboration → Enable Live Collaboration）是协作相关全部入口的总开关：
关闭时标题栏分享按钮、侧栏 Collaboration 面板档位、汉堡菜单 Share Project、
命令面板条目、协作者胶囊与讨论窗口都应从界面消失，并停止正在运行的会话。

本模块只做布尔查询，不依赖 GTK；取不到设置或旧配置缺少该键时按「启用」
处理，避免把功能误判为关闭而让入口意外消失。
"""


def is_collab_enabled(settings=None):
    '''返回实时协作功能是否启用。settings 省略时从 ServiceLocator 取全局设置。'''
    if settings is None:
        try:
            from setzer.app.service_locator import ServiceLocator
            settings = ServiceLocator.get_settings()
        except Exception:
            settings = None
    if settings is None:
        return True
    try:
        value = settings.get_value('preferences', 'collab_enabled')
    except Exception:
        return True
    if value is None:
        return True
    return bool(value)
