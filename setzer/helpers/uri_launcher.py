# Copyright (C) 2026-present Sam-Fic
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''用系统默认处理器打开 URI，沙盒内也有效。

`Gio.AppInfo.launch_default_for_uri` 在 Flatpak 沙盒里查的是沙盒内的
`.desktop` 数据库——只有本应用自己那一条，宿主装的 Evince / Firefox 一概
看不见，调用直接失败（返回 False 或干脆没反应）。GTK4 的 `Gtk.UriLauncher`
走 XDG Desktop Portal 的 OpenURI，沙盒内外都对。

因此顺序是：先走 Gio（非沙盒下能拿到真实的成功/失败，也尊重用户的默认
应用设置），失败再走 portal。六个「打开 PDF / 打开文件夹 / 打开链接」的
入口统一走 `open_uri()`，别再直接调 Gio。'''

import gi

gi.require_version('Gtk', '4.0')

from gi.repository import Gio
from gi.repository import Gtk


def _on_launched(launcher, result):
    '''portal 的异步回调：只负责吞掉取消/无处理器造成的异常。'''
    try:
        launcher.launch_finish(result)
    except Exception:
        # 用户取消选择、宿主没有可用处理器都属于正常路径，调用方已按
        # 「请求已发出」处理，这里打 traceback 只会污染日志。
        pass


def open_uri(uri, parent=None):
    '''打开 URI；成功发出请求返回 True，两种通路都失败返回 False。

    parent 只接受 Gtk.Window（portal 用它做对话框的父窗口）；传别的类型
    时按 None 处理，避免 Gtk 侧的类型断言崩溃。
    '''
    if not uri:
        return False

    try:
        if Gio.AppInfo.launch_default_for_uri(uri, None):
            return True
    except Exception:
        pass

    try:
        launcher = Gtk.UriLauncher.new(uri)
        launcher.launch(_window_for(parent), None, _on_launched, None)
        return True
    except Exception:
        return False


def _window_for(parent):
    '''把调用点给的 parent 收窄成 portal 能用的 Gtk.Window 或 None。

    portal 只认 Gtk.Window 做父窗口。调用点有的传窗口、有的传对话框
    （Adw.Dialog 不是 Gtk.Window），后者取它的 root window，取不到就退化成
    无父窗口——portal 对话框照样弹，只是不居中。
    '''
    if isinstance(parent, Gtk.Window):
        return parent
    if parent is None:
        return None
    try:
        root = parent.get_root()
    except Exception:
        return None
    return root if isinstance(root, Gtk.Window) else None
