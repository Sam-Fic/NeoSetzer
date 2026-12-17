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

'''Agent 终端独立窗口（弹出/收回）。

仿 pdf_preview_window 的「整体 reparent」模式：把 AI 页的终端区
（迷你工具栏 + 圆角卡片 + VTE）整体搬进本窗口内容区，VTE 与 PTY 随
widget 搬移不中断会话。

行为：
- set_transient_for(main_window) + 非 modal：仅相对 NeoSetzer 置顶
  （多数 WM 下 transient 窗口保持在父窗口之上），不是系统级置顶。
- 关窗（X）= 收回隐藏，不结束任何会话：会话由标签页自身的关闭按钮
  管理，后台任务（如 AI 提交）不受影响。
- 内容区是 AgentTerminalTabs（标签条 + 终端），标签条上的「收回侧栏」
  按钮 = reparent 回 AI 页且不杀会话。

置顶开关（view-pin）pack_end 在标题栏最右；窗口标题固定为
「Agent Terminal」，具体会话信息由标签条承载。

置顶开关是 best-effort：X11 走 wmctrl 设 _NET_WM_STATE_ABOVE；
Wayland 无通用置顶协议，niri 下用浮动层近似（浮动窗口始终盖在同
工作区的平铺窗口之上，开关关 = 回到平铺布局）；其余环境隐藏按钮。
'''

import json
import os
import shutil
import subprocess

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

from setzer.app.ui_zoom import UIZoomManager

try:
    gi.require_version('GdkX11', '4.0')
    from gi.repository import GdkX11
except (ImportError, ValueError):  # 非 X11 平台（Windows / macOS）无此 typelib
    GdkX11 = None

from setzer.app.service_locator import ServiceLocator
from setzer.dialogs.helpers.dialog_viewgtk import DialogEscapeController
from setzer.helpers import build_info, win_frame


class AgentTerminalWindow(Adw.Window):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()

        Adw.Window.__init__(self)
        build_info.apply_devel_style(self)
        win_frame.attach(self)
        if self.main_window is not None:
            self.set_transient_for(self.main_window)
        self.set_modal(False)
        self.set_title(_('Agent Terminal'))
        # 查看器窗口豁免 §6.5 档位：常规窗口比例（720×520）。
        self.set_default_size(UIZoomManager.scale_px(720), UIZoomManager.scale_px(520))

        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle(title=_('Agent Terminal'))
        self.headerbar.set_title_widget(self.window_title)
        self.toolbar_view.add_top_bar(self.headerbar)

        # 置顶开关：先 pack_end 排在会话按钮右侧（attach_headerbar 后 pack
        # 的按钮栈式插到更左）。平台不支持时直接隐藏。
        self.pin_button = Gtk.ToggleButton(icon_name='view-pin-symbolic')
        self.pin_button.set_tooltip_text(_('Keep This Window on Top'))
        # 工具图标开关（§4.3）：GTK 自动维护 PRESSED 态，这里补 LABEL。
        self.pin_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Keep This Window on Top')])
        self.headerbar.pack_end(self.pin_button)
        self._pin_toggled_id = self.pin_button.connect('toggled', self._on_pin_toggled)
        self._pin_syncing = False
        if not self._keep_above_supported():
            self.pin_button.set_visible(False)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toolbar_view.set_content(self.content_box)
        self.set_content(self.toolbar_view)

        self._panel = None
        # 关窗 = 结束会话 + 收回（不销毁窗口对象，保留几何状态）。
        self.connect('close-request', self._on_close_request)
        # 关闭标签页确认是个 Adw.AlertDialog，弹在本窗口里。与主窗口同理：
        # 焦点不在弹窗子树里时原生 Esc 失效，这里只兜底关闭可见弹窗。
        # Esc 本身归终端进程所有，不拿来关窗口。
        self.dialog_escape_controller = DialogEscapeController(self)
        self.add_controller(self.dialog_escape_controller)

    def set_panel(self, panel):
        self._panel = panel
        self.content_box.append(panel)

    def take_panel(self):
        '''摘下会话标签区并返回它（reparent 前必须无父）。'''
        panel = self._panel
        if panel is not None:
            try:
                self.content_box.remove(panel)
            except Exception:
                pass
            self._panel = None
        return panel

    def _on_close_request(self, window):
        # 关窗只收回、不结束会话：会话由标签页自己的关闭按钮管理，
        # 后台任务（如 AI 提交）不应因为关掉查看窗口而被杀掉。
        self.workspace.pop_in_agent_terminal()
        return True

    # ---- 置顶开关 ----

    def _keep_above_supported(self):
        '''置顶能力探测：X11 走 wmctrl，Wayland 下仅 niri（浮动层近似）。'''
        if GdkX11 is not None and isinstance(
                Gdk.Display.get_default(), GdkX11.X11Display):
            return shutil.which('wmctrl') is not None
        return bool(os.environ.get('NIRI_SOCKET'))

    def _on_pin_toggled(self, button):
        if self._pin_syncing:
            return
        if not self._set_keep_above(button.get_active()):
            # 失败（如 niri IPC 找不到本窗口）：按钮回弹，不保留假状态。
            self._pin_syncing = True
            button.set_active(not button.get_active())
            self._pin_syncing = False

    def _set_keep_above(self, keep):
        '''应用置顶；成功返回 True。'''
        try:
            if GdkX11 is not None:
                surface = self.get_surface()
                if isinstance(surface, GdkX11.X11Surface):
                    state = 'add' if keep else 'remove'
                    subprocess.run(
                        ['wmctrl', '-i', '-r', str(surface.get_xid()),
                         '-b', f'{state},above'],
                        timeout=2, check=True)
                    return True
            return self._niri_set_floating(keep)
        except Exception:
            return False

    def _niri_set_floating(self, floating):
        '''niri 没有运行时置顶 API 也没有对应 window rule，用浮动层近似：
        浮动窗口始终盖在同工作区的平铺窗口之上。按 PID + 标题定位本窗口
        （同进程可能还有主窗口与对话框，标题 'Agent Terminal' 唯一）。'''
        windows = json.loads(subprocess.run(
            ['niri', 'msg', '--json', 'windows'],
            capture_output=True, text=True, timeout=2, check=True).stdout)
        for window in windows:
            if (window.get('pid') == os.getpid()
                    and window.get('title') == self.get_title()):
                if bool(window.get('is_floating')) != floating:
                    subprocess.run(
                        ['niri', 'msg', 'action', 'toggle-window-floating',
                         '--id', str(window['id'])],
                        timeout=2, check=True)
                return True
        return False