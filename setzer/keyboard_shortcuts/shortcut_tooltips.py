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

'''带快捷键提示的 tooltip 统一注册处。

以前各视图把快捷键直接写死在 tooltip 字符串里（如 "Bold (Ctrl+B)"），
用户在偏好设置里重绑按键后 tooltip 不会跟着变，与真实快捷键脱节。

现在视图通过 set_tooltip(widget, base_text, *action_names) 注册：
- tooltip 文本由 settings 中该动作当前的快捷键实时渲染；
- 监听 settings 的 'settings_changed'（keyboard_shortcuts 段），
  用户改键后所有已注册控件的 tooltip 立即刷新；
- 通过弱引用持有控件，随文档关闭等场景自动失效，不产生泄漏。

顺带补无障碍名：纯图标按钮只有 tooltip，屏幕阅读器读不出用途
（docs/ui-guidelines.md §4.3）。_apply 统一给「无可见文字」的控件
设置 LABEL = base_text——与 tooltip 复用同一 msgid，不新增翻译条目；
改键刷新路径（_on_settings_changed → _apply）同样覆盖。
'''

import weakref

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk


_entries = list()
_settings = None


def set_tooltip(widget, base_text, *action_names):
    '''注册并立即应用形如 "base_text (快捷键1 / 快捷键2)" 的 tooltip。

    action_names 为 settings['keyboard_shortcuts'] 中的动作名；传空则为
    纯文本 tooltip（同时会覆盖该控件之前注册的带快捷键条目，适用于
    "Stop building" 这类临时状态文案）。'''

    _prune()
    for entry in _entries:
        if entry[0]() is widget:
            _entries.remove(entry)
            break
    _entries.append((weakref.ref(widget), base_text, action_names))
    _apply(widget, base_text, action_names)


def format_shortcut(trigger):
    '''把 '<Control><Shift>s' 之类的 trigger 串渲染成 "Ctrl+Shift+S"。'''

    if not trigger:
        return ''
    parsed = Gtk.accelerator_parse(trigger)
    # PyGObject 对 gtk_accelerator_parse 返回 (ok, keyval, mods)
    if parsed[0] and parsed[1]:
        return Gtk.accelerator_get_label(parsed[1], parsed[2])
    # 解析失败时（如 '<Control>f2' 这类小写 keysym 或录制存下的非标准串）
    # 退回手工拼接。注意 '>' 是修饰符与键名的分隔符，须分别处理。
    mod_names = {'Control': _('Ctrl'), 'Shift': _('Shift'), 'Alt': _('Alt')}
    parts = list()
    for chunk in trigger.split('<'):
        if not chunk:
            continue
        mod, sep, key = chunk.partition('>')
        if sep:
            parts.append(mod_names.get(mod, mod))
        else:
            key = mod
        if key:
            parts.append(key.upper() if len(key) <= 3 else key)
    return '+'.join(parts)


def get_action_accelerator(action_name):
    '''返回动作当前快捷键的 accelerator 串；未绑定时返回空串。'''

    shortcuts = _get_settings().get_value('keyboard_shortcuts', None)
    if not isinstance(shortcuts, dict):
        return ''
    accelerator = shortcuts.get(action_name, '')
    return accelerator if isinstance(accelerator, str) else ''


def get_action_label(action_name):
    '''返回动作当前快捷键的显示文本；未绑定时返回空串。'''

    return format_shortcut(get_action_accelerator(action_name))


def get_detailed_action_accelerator(detailed_action, settings_key=None):
    '''返回某个 GAction 当前的 accelerator 串，覆盖不在 settings 里的固定键。

    与 get_detailed_action_label 同源的查找顺序：先查 settings 键（含显式
    shortcut_key），未命中的再回落到固定加速器表。供 Adw.ShortcutLabel 这类
    需要原始 accelerator 串的组件使用。
    '''

    if settings_key:
        accelerator = get_action_accelerator(settings_key)
        if accelerator:
            return accelerator
    try:
        from setzer.keyboard_shortcuts.shortcut_accels import FIXED_ACCELS
    except ImportError:
        return ''
    for accel in FIXED_ACCELS.get(detailed_action, ()):
        if accel:
            return accel
    return ''


def get_detailed_action_label(detailed_action, settings_key=None):
    '''返回某个 GAction 的快捷键显示文本，覆盖"不在 settings 里的固定键"。

    命令面板按 action_name 推断 settings 键，但有些动作的键根本不来自
    settings：Ctrl+L（跳转行）只登记在 shortcut_accels.FIXED_ACCELS 里。
    只查 settings 会把这类动作显示成"无快捷键"。这里先查 settings，
    未命中的再回落到固定加速器表。

    shortcut_accels 在应用启动时即已载入（shortcuts.py），此处的惰性导入
    不会引入循环导入。
    '''

    accelerator = get_detailed_action_accelerator(detailed_action, settings_key)
    return format_shortcut(accelerator) if accelerator else ''


def _apply(widget, base_text, action_names):
    labels = [label for label in (get_action_label(name) for name in action_names) if label]
    if labels:
        widget.set_tooltip_text(base_text + ' (' + ' / '.join(labels) + ')')
    else:
        widget.set_tooltip_text(base_text)
    # 纯图标按钮补无障碍名（§4.3）：LABEL 复用同一 base_text，避免新增
    # msgid。有可见文字的按钮以可见文字为准，不覆盖——get_label() 非空
    # 即文字按钮；get_label() 为 None/''（icon 按钮）或方法不存在
    # （Gtk.MenuButton 没有 label 属性）时按 icon-only 处理。
    get_label = getattr(widget, 'get_label', None)
    if get_label is None or not get_label():
        widget.update_property([Gtk.AccessibleProperty.LABEL], [base_text])


def _prune():
    _entries[:] = [entry for entry in _entries if entry[0]() is not None]


def _get_settings():
    global _settings
    if _settings is None:
        from setzer.app.service_locator import ServiceLocator
        _settings = ServiceLocator.get_settings()
        _settings.connect('settings_changed', _on_settings_changed)
    return _settings


def _on_settings_changed(settings, parameter):
    section, item, value = parameter
    if section != 'keyboard_shortcuts':
        return
    _prune()
    for ref, base_text, action_names in _entries:
        widget = ref()
        if widget is not None:
            _apply(widget, base_text, action_names)
