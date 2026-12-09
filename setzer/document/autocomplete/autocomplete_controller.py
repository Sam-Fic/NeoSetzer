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
from gi.repository import Gtk, Gdk

from setzer.app.service_locator import ServiceLocator


# on_keypress 在 autocomplete 激活时每次按键都跑，原实现每次调
# Gdk.keyval_from_name 做 C 查表。模块级预计算为整数常量后热路径只做整数比较。
_KEYVAL_TAB = Gdk.keyval_from_name('Tab')
_KEYVAL_ISO_LEFT_TAB = Gdk.keyval_from_name('ISO_Left_Tab')
_KEYVAL_RETURN = Gdk.keyval_from_name('Return')
_KEYVAL_ESCAPE = Gdk.keyval_from_name('Escape')
_KEYVAL_DOWN = Gdk.keyval_from_name('Down')
_KEYVAL_UP = Gdk.keyval_from_name('Up')
_KEYVAL_PAGE_DOWN = Gdk.keyval_from_name('Page_Down')
_KEYVAL_PAGE_UP = Gdk.keyval_from_name('Page_Up')

# 补全弹窗内的导航键 → preferences 区设置项名（报告 #6 遗留项：登记为可配置项）。
_NAV_KEY_SETTINGS = {
    'previous': 'autocomplete_previous',
    'next': 'autocomplete_next',
    'previous_page': 'autocomplete_previous_page',
    'next_page': 'autocomplete_next_page',
    'accept': 'autocomplete_accept',
    'cancel': 'autocomplete_cancel',
}


def find_im_context(source_view):
    '''从视图内部控制器取出系统输入法 IMContext。

    GTK4 的 Gtk.TextView/GtkSource.View 没有公开 get_im_context()，也没有
    可读的 im-context 属性；但它在构造时挂了一个 Gtk.EventControllerKey，
    并通过 gtk_event_controller_key_set_im_context() 关联系统输入法。
    这里用 observe_controllers() 枚举，取第一个带 IMContext 的按键控制器
    （GtkSource.View 内部另有一个不带 IMContext 的 CAPTURE 控制器，需跳过）。

    取不到（旧绑定/非 GTK4）时返回 None，调用方保持降级行为。
    '''
    try:
        controllers = source_view.observe_controllers()
    except AttributeError:
        return None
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
    return None


class AutocompleteController(object):

    def __init__(self, autocomplete, document):
        self.autocomplete = autocomplete
        self.document = document

        # 可配置的手动触发键（默认 Ctrl+Space），由 Autocomplete 解析偏好后下发。
        self.trigger_keyval = 0
        self.trigger_mods = 0
        # 可配置的补全弹窗导航键（报告 #6 遗留项），由 Autocomplete 解析偏好后下发。
        self.nav_keys = self._parse_nav_keys()
        # IME 组字状态：组字期间不抢 Ctrl+Space，把按键让给输入法（报告 #6/A）。
        self._ime_composing = False

        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self.on_keypress)
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.document.view.source_view.add_controller(key_controller)
        self._key_controller = key_controller

        # 监听输入法组字信号：preedit-start/end 标记是否正在组字。组字期间
        # 触发键与导航键都让给输入法（报告 #6/A）。IMContext 从 GtkSourceView
        # 内部的 EventControllerKey 取得；取不到时降级为不跟踪组字，不影响
        # 补全主功能，仅组字期间的按键闸门失效。
        self._im_context = find_im_context(self.document.view.source_view)
        self._im_preedit_handler_ids = []
        if self._im_context is not None:
            self._im_preedit_handler_ids = [
                self._im_context.connect('preedit-start', self._on_im_preedit_start),
                self._im_context.connect('preedit-end', self._on_im_preedit_end),
            ]

    def on_keypress(self, controller, keyval, keycode, state):
        modifiers = Gtk.accelerator_get_default_mod_mask()

        if keyval in [_KEYVAL_TAB, _KEYVAL_ISO_LEFT_TAB]:
            # 仅当补全激活时 Tab 才被接管（接受补全）。未激活时不再自动开补全，
            # 让事件落到 document_controller：用于占位符跳转 / 方括号跳转 / 缩进，
            # 避免 Tab 语义过载（报告 #6）。
            # 无候选（只有「标签数据库不可用」提示行）时不吞 Tab，否则用户既
            # 不能缩进也不能跳转占位符，键盘看起来「失灵」。
            if (state & modifiers == 0 and self.autocomplete.is_active and
                    self.autocomplete.items):
                self.autocomplete.tab()
                return True

        # 可配置的手动触发键（默认 Ctrl+Space）。输入法正在组字时把按键让给输入法，
        # 绝不抢键；否则触发补全并吞掉按键，避免 Linux 上 Ctrl+Space 意外切换输入法
        # 开关（IME 闸门，报告 #6/A）。
        if (self.trigger_keyval != 0 and keyval == self.trigger_keyval and
                (state & modifiers) == self.trigger_mods):
            if self._ime_composing:
                return False
            self.autocomplete.activate_if_possible(manual=True)
            if self.autocomplete.is_active:
                return True
            return False

        if not self.autocomplete.is_active:
            return False

        # 组字期间不抢导航键，把按键让给输入法（报告 #6/A）。
        if self._ime_composing:
            return False

        # 可配置的弹窗导航键（报告 #6 遗留项：上/下一条、上一页/下一页、接受、取消）。
        # 任意键若被改绑为空字符串（禁用），其 keyval 为 0，跳过即可。
        # 无候选时只保留取消键：把 Enter/方向键让给编辑器，避免提示行状态下
        # Return 既不能换行、方向键也不能移动光标（事件被静默吞掉）。
        has_items = bool(self.autocomplete.items)
        for action, (kv, mods) in self.nav_keys.items():
            if kv == 0:
                continue
            if not has_items and action != 'cancel':
                continue
            if keyval == kv and (state & modifiers) == mods:
                self._apply_nav(action)
                return True

        return False

    def refresh_nav_keys(self):
        '''偏好变更后由 Autocomplete.on_settings_changed 调用，刷新导航键缓存。'''
        self.nav_keys = self._parse_nav_keys()

    def _apply_nav(self, action):
        ac = self.autocomplete
        if action == 'previous':
            ac.select_previous()
        elif action == 'next':
            ac.select_next()
        elif action == 'previous_page':
            ac.page_up()
        elif action == 'next_page':
            ac.page_down()
        elif action == 'accept':
            ac.submit()
        elif action == 'cancel':
            ac.deactivate()

    @staticmethod
    def _parse_nav_key(settings, setting_name):
        accel = settings.get_value('preferences', setting_name)
        if not isinstance(accel, str) or accel == '':
            return (0, 0)
        _success, keyval, mods = Gtk.accelerator_parse(accel)
        return (keyval, mods)

    def _parse_nav_keys(self):
        settings = ServiceLocator.get_settings()
        return {action: self._parse_nav_key(settings, name)
                for action, name in _NAV_KEY_SETTINGS.items()}

    def set_trigger(self, keyval, mods):
        '''由 Autocomplete 解析偏好后下发手动触发键（报告 #6/B）。'''
        self.trigger_keyval = keyval
        self.trigger_mods = mods

    @property
    def ime_composing(self):
        '''Whether an input method is currently composing text.'''
        return self._ime_composing

    def shutdown(self):
        '''文档关闭时解绑 IME 信号与按键控制器。

        IME 信号由视图的 IMContext 持有回调引用；不解绑会在文档销毁后
        继续调用已失效的 AutocompleteController。remove_controller 在
        视图先被销毁时可能失败，静默忽略即可。
        '''
        for handler_id in self._im_preedit_handler_ids:
            try:
                self._im_context.disconnect(handler_id)
            except (TypeError, KeyError, AttributeError):
                pass
        self._im_preedit_handler_ids = []
        self._im_context = None
        self._ime_composing = False
        try:
            self.document.view.source_view.remove_controller(self._key_controller)
        except (AttributeError, TypeError):
            pass
        self._key_controller = None

    def _on_im_preedit_start(self, context):
        self._ime_composing = True

    def _on_im_preedit_end(self, context):
        self._ime_composing = False


