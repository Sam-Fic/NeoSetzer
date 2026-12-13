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

'''宿主系统界面语言的解析。

偏好设置里的「跟随系统」（preferences.language == SYSTEM）需要把
「系统语言」翻译成 gettext 能用的候选列表。两个平台的来源不同：

* glibc 系（Linux/macOS）：gettext 自己按 ``LANGUAGE`` > ``LC_ALL`` >
  ``LC_MESSAGES`` > ``LANG`` 的顺序读环境变量。这里复用同一顺序，让显式
  指定语言与「跟随系统」落到同一份候选表上，而不是各写一套规则。
* Windows：便携版从桌面快捷方式启动时通常没有任何 ``LANG`` / ``LANGUAGE``
  （GUI 进程不经过 shell），环境变量为空，只能问 Win32 的 UI 语言 API。
  不处理这一条，Windows 用户选「跟随系统」等于永远英文。

本模块刻意不依赖 gi / GLib：``setzer.in`` 在 GTK 窗口建立之前就要用它
决定界面语言，测试也要能在无显示环境下直接 import。
'''

import os
import sys

# 偏好设置里表示「跟随系统」的存储值。与具体语言代码同处一个命名空间
# （preferences.language），因此不能与任何真实 locale 代码冲突。
SYSTEM = 'system'

# 单值环境变量：GNU gettext 在 LANGUAGE 之外依次回退到这三项。
_SINGLE_VARS = ('LC_ALL', 'LC_MESSAGES', 'LANG')

# 不表示任何自然语言的 locale 值：C/POSIX 就是「不翻译」。
_NON_LANGUAGES = ('C', 'POSIX')


def _normalize(locale_value):
    '''把 ``zh_CN.UTF-8@mod`` 归一化为 ``zh_CN``；C/POSIX 返回空串。'''
    code = locale_value.strip()
    code = code.split('@', 1)[0].split('.', 1)[0]
    if not code or code in _NON_LANGUAGES:
        return ''
    return code


def _expand(code):
    '''按 gettext 的回退顺序展开语言代码。

    ``de_AT`` → ``['de_AT', 'de']``：翻译文件通常只按语言代码（``de.po``）
    存在，不展开成两级就永远匹配不到。
    '''
    normalized = _normalize(code)
    if not normalized:
        return []
    expanded = [normalized]
    language = normalized.split('_', 1)[0]
    if language and language != normalized:
        expanded.append(language)
    return expanded


def _windows_ui_locale():
    '''Windows 的界面语言代码（如 ``zh_CN``）；非 Windows 或失败返回空串。

    优先 GetUserDefaultUILanguage（用户为自己选的语言），其次
    GetSystemDefaultLCID（系统安装语言）。locale.windows_locale 把 LCID
    映射成 gettext 认识的 ``lang_COUNTRY`` 形式。
    '''
    if sys.platform != 'win32':
        return ''
    try:
        import ctypes
        import locale as locale_module
        kernel32 = ctypes.windll.kernel32
        for getter_name in ('GetUserDefaultUILanguage', 'GetSystemDefaultLCID'):
            getter = getattr(kernel32, getter_name, None)
            if getter is None:
                continue
            code = locale_module.windows_locale.get(getter())
            if code:
                return code
    except Exception:
        # 缺 ctypes / 未知 LCID / 被策略拦住都只是「无法判定」，
        # 上层会回退英文原文，不值得让启动失败。
        return ''
    return ''


def candidates():
    '''系统界面语言的原始候选值，按 gettext 的查找优先级排列。

    返回 ``['zh_CN.UTF-8', 'en_US.UTF-8']`` 这类未归一化的字符串：日期
    本地化（``locale.setlocale(LC_TIME, ...)``）需要带编码的原值。

    环境变量里没有任何真实语言时（Windows 便携版通常为空，也可能残留
    MSYS2 的 ``LC_ALL=C``）回落到平台 API——Windows 上「C locale」不是
    用户的本意，只是启动环境的残留，此时跟系统 UI 语言才是用户要的。
    '''
    values = []
    language_list = os.environ.get('LANGUAGE', '')
    if language_list:
        values.extend(part for part in language_list.split(':') if part.strip())
    for name in _SINGLE_VARS:
        value = os.environ.get(name, '')
        if value.strip():
            values.append(value)
    if not any(_normalize(value) for value in values):
        windows_locale = _windows_ui_locale()
        if windows_locale:
            values = [windows_locale]
    return values


def gettext_languages():
    '''gettext.translation(languages=...) 用的候选列表；无法判定返回空表。

    空表交给调用方转成 ``None``（跟随 gettext 自己的环境变量解析）。
    '''
    languages = []
    for value in candidates():
        for code in _expand(value):
            if code not in languages:
                languages.append(code)
    return languages


def primary():
    '''首选界面语言代码（如 ``zh_CN``）；无法判定返回空串。'''
    languages = gettext_languages()
    return languages[0] if languages else ''


def time_locale():
    '''日期/时间本地化（LC_TIME）用的 locale 值；'' 表示不本地化。

    与消息翻译的查找顺序不同：``LANGUAGE`` 只影响消息、不影响日期格式，
    所以这里只看 ``LC_ALL`` > ``LC_MESSAGES`` > ``LANG``，并且遵循 glibc
    的「高优先级项即使写着 C 也生效」规则（``LC_ALL=C`` 就是整份 C
    locale，不再往下找 LANG）。三项都没设时才问平台 API——典型是
    Windows 便携版，环境里什么都没有。
    '''
    for name in _SINGLE_VARS:
        value = os.environ.get(name, '')
        if not value.strip():
            continue
        return value if _normalize(value) else ''
    return _windows_ui_locale()
