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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

r'''输入法组字（preedit）状态跟踪。

编辑器各子系统的按键控制器一律挂在 CAPTURE 相位，而这一相位早于
GtkTextView 把自己的 IMContext 过滤器跑一遍：只要规则吃掉了可打印键，
输入法就拿不到这个键。所以每个改文本或吞键的规则都得先问一句「正在
组字吗」，本模块是那唯一的答案来源。

tracker 挂在 DocumentController（document.py 同步构造、与文档类型无关），
而不是挂在 LaTeX 专属、idle 延迟构造的 autocomplete 上——否则 typst /
bibtex 文档以及 idle 未跑完的窗口期完全没有保护。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk


def find_im_context(source_view):
    '''从文本控件的内部控制器取出系统输入法 IMContext。

    GTK4 的 Gtk.TextView/GtkSource.View 没有公开 get_im_context()，也没有
    可读的 im-context 属性；但它在构造时挂了一个 Gtk.EventControllerKey，
    并通过 gtk_event_controller_key_set_im_context() 关联系统输入法。
    这里用 observe_controllers() 枚举，取第一个带 IMContext 的按键控制器
    （GtkSource.View 内部另有一个不带 IMContext 的 CAPTURE 控制器，需跳过）。

    Gtk.SearchEntry / Adw.EntryRow 这类复合控件把 IM 控制器挂在内部子件
    Gtk.Text 上，对控件自身 observe_controllers() 看不到，所以要沿子件树
    继续向下找；先查自身再查子件，对 GtkSource.View 的结果与旧实现一致。

    取不到（旧绑定/非 GTK4）时返回 None，调用方保持降级行为。
    '''
    pending = [source_view]
    while pending:
        widget = pending.pop(0)
        try:
            controllers = widget.observe_controllers()
        except AttributeError:
            controllers = None
        if controllers is not None:
            for index in range(controllers.get_n_items()):
                controller = controllers.get_item(index)
                if not isinstance(controller, Gtk.EventControllerKey):
                    continue
                getter = getattr(controller, 'get_im_context', None)
                if getter is None:
                    continue
                try:
                    im_context = getter()
                except (TypeError, AttributeError):
                    continue
                if im_context is not None:
                    return im_context
        try:
            child = widget.get_first_child()
        except AttributeError:
            child = None
        while child is not None:
            pending.append(child)
            child = child.get_next_sibling()
    return None


class ImePreeditTracker(object):
    '''跟踪 source_view 所用 IMContext 是否正在组字。

    preedit-start / preedit-end 是主信号；preedit-changed 同时接上，因为
    Gtk-4.0.gir 明确说「组字序列结束时它会以空串再发一次」，用它派生
    当前值可以在 preedit-end 丢失（切输入法、外部输入法服务重启）时自愈。
    取不到 IMContext 时恒为 False，等价于「未组字」的旧行为。
    '''

    def __init__(self, source_view):
        self._im_context = find_im_context(source_view)
        self._composing = False
        self._handler_ids = []
        if self._im_context is not None:
            self._handler_ids = [
                self._im_context.connect('preedit-start', self._on_preedit_start),
                self._im_context.connect('preedit-end', self._on_preedit_end),
                self._im_context.connect('preedit-changed', self._on_preedit_changed),
            ]

    @property
    def is_composing(self):
        '''Whether an input method is currently composing text.'''
        return self._composing

    def _on_preedit_start(self, context):
        self._composing = True

    def _on_preedit_end(self, context):
        self._composing = False

    def _on_preedit_changed(self, context):
        self._composing = self._has_active_preedit()

    def _has_active_preedit(self):
        '''当前是否有非空 preedit；查询不了时保留既有判断。'''
        try:
            # 元组首项是 preedit 文本（其余是 attrs 与光标位置）。
            return bool(self._im_context.get_preedit_string()[0])
        except (AttributeError, TypeError, IndexError):
            return self._composing

    def on_focus_out(self):
        '''焦点离开编辑器时的兜底校正：只把「查无 preedit 却仍标记组字」
        的残留清掉，不无条件清零，避免个别引擎不发 preedit-changed 时
        把仍在进行的组字误判为结束。'''
        if self._composing and not self._has_active_preedit():
            self._composing = False

    def shutdown(self):
        '''文档关闭时解绑：IMContext 持有回调引用，不解绑会回调已失效对象。'''
        for handler_id in self._handler_ids:
            try:
                self._im_context.disconnect(handler_id)
            except (TypeError, KeyError, AttributeError):
                pass
        self._handler_ids = []
        self._im_context = None
        self._composing = False


def is_composing(document):
    '''持有 Document 的子系统统一读法。

    假 document / 半构造状态在测试与关闭路径上常见，取不到一律按
    「未组字」降级，行为等价于加闸门之前。
    '''
    controller = getattr(document, 'controller', None)
    tracker = getattr(controller, 'ime_preedit', None)
    return bool(tracker is not None and tracker.is_composing)
