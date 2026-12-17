#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Adw


class DialogEscapeController(Gtk.EventControllerKey):
    '''Esc 关闭窗口内可见 Adw.Dialog 的兜底。

    libadwaita 的 Esc 关闭由 floating / bottom sheet 挂在 `sheet_bin` 上的
    LOCAL shortcut 完成，只有该 widget 在焦点链上（焦点在弹窗子树里）时才
    生效。弹窗由后台事件弹出时（例如自动构建失败自动打开构建日志），焦点
    可能仍停在编辑器或为空：事件到不了那条 shortcut，弹窗看起来 Esc 关不掉。

    本控制器挂在承载弹窗的窗口的冒泡阶段。弹窗内的 Gtk.SearchEntry、快捷键
    捕获按钮等先处理并消费 Esc 时这里收不到事件；只有没人消费时才落到这里
    关闭 visible-dialog。因此不改变「Esc 有其它语义」的场景，只补上原本无人
    处理的那一种。
    '''

    def __init__(self, window):
        Gtk.EventControllerKey.__init__(self)
        self.window = window
        self.connect('key-pressed', self.on_key_pressed)

    def on_key_pressed(self, controller, keyval, keycode, state):
        if keyval != Gdk.KEY_Escape:
            return False
        # 带修饰键的 Esc（Shift+Esc 等）不是关闭语义，放行。
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        dialog = self.window.get_visible_dialog()
        if dialog is None:
            return False
        # close() 尊重 can-close：不可关闭时只发 close-attempt，与内建一致。
        dialog.close()
        return True


def close_dialog_on_stop_search(search_entry):
    '''让常驻过滤框里的 Esc 仍等于「关闭所在弹窗」。

    Gtk.SearchEntry 的 Escape 类绑定会发 stop-search 并消费事件，冒泡阶段的
    原生弹窗 Esc（sheet_bin 上的 LOCAL shortcut）和 DialogEscapeController
    都收不到。可收起的搜索栏靠 stop-search 退出搜索态；常驻过滤框没有这个
    中间态，Esc 的语义应与弹窗其它位置一致 = Cancel。
    '''
    def on_stop_search(entry):
        parent = entry.get_parent()
        while parent is not None:
            if isinstance(parent, Adw.Dialog):
                parent.close()
                return
            parent = parent.get_parent()

    search_entry.connect('stop-search', on_stop_search)


class DialogView(Adw.Dialog):

    def __init__(self, main_window):
        Adw.Dialog.__init__(self)

        # 暴露给子类的真实顶层窗口：FilechooserButton 等子组件需要 Gtk.Window
        # 作为 FileDialog.open() 的 parent 形参，而 self 是 Adw.Dialog（继承
        # Gtk.Widget 而非 Gtk.Window），传 self 会在运行期触发
        # "Expected Gtk.Window, but got ..."。在基类保存主窗口引用，
        # 子类用 self.main_window 透传，避免各处自己再去 root 找。
        self.main_window = main_window

        self.headerbar = Adw.HeaderBar()
        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.add_top_bar(self.headerbar)

        self.topbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toolbar_view.set_content(self.topbox)
        self.set_child(self.toolbar_view)
        self.connect('map', self._scale_clamps_on_map)

        # Esc 关闭依赖 libadwaita 内建逻辑：floating / bottom sheet 在 sheet_bin
        # 上挂 LOCAL shortcut，只有焦点在弹窗子树里时才生效。焦点在弹窗外
        # （例如自动构建在后台弹日志）由承载窗口上的 DialogEscapeController
        # 兜底（本模块）。这里不要自行拦截：曾在本类上加 CAPTURE 阶段的
        # EventControllerKey 调 close()，抢先于内建关闭流程，弹窗第二次
        # present 后 Esc 失效。

    def _scale_clamps_on_map(self, *_args):
        '''子类 __init__ 完成后（首次 map 时）把内建/手写 Adw.Clamp 限宽同比缩放。'''
        from setzer.helpers.clamp import scale_adw_clamps
        scale_adw_clamps(self.get_child())


