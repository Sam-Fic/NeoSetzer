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

'''无障碍名称补全的集中入口。

libadwaita 1.7 起 `Adw.Toggle` 是 **model**（GObject），不是 Widget：
它没有 `update_property`，docs/ui-guidelines.md §4.3 的
`widget.update_property([LABEL], [...])` 写法在它上面会抛 AttributeError。
真正进入无障碍树的是 `Adw.ToggleGroup` 内部生成的私有 `Adw.ToggleButton`
子件——Typelib 未导出该类型，只能按「子件顺序 == model 顺序」对齐后补名。
调用方构建完 ToggleGroup 后调用 :func:`label_toggle_group` 即可。

本模块不 import gi（无显示环境的单元测试可直接使用），GTK 枚举在首次
调用时惰性获取；`update_property` / `update_state` 统一把 GTK 要求的
「属性列表 + 值列表」形状包好，避免单值形式静默抛 TypeError。
'''

_LABEL_PROPERTY = None
_PROPERTY_RESOLVED = False


def _resolve_label_property():
    '''惰性取 Gtk.AccessibleProperty.LABEL；无 GTK 时返回 None。'''
    global _LABEL_PROPERTY, _PROPERTY_RESOLVED
    if not _PROPERTY_RESOLVED:
        _PROPERTY_RESOLVED = True
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gtk
            _LABEL_PROPERTY = Gtk.AccessibleProperty.LABEL
        except Exception:
            _LABEL_PROPERTY = None
    return _LABEL_PROPERTY


def reset_cache():
    '''仅供单测：丢弃惰性解析结果。'''
    global _LABEL_PROPERTY, _PROPERTY_RESOLVED
    _LABEL_PROPERTY = None
    _PROPERTY_RESOLVED = False


def update_property(widget, prop, value):
    '''按 GTK 要求的序列形式设置单个无障碍属性。

    返回是否成功。`prop` 为 None（旧版 GTK 无该属性）或控件没有
    update_property（如 Adw.Toggle model）时静默返回 False。
    '''
    if widget is None or prop is None:
        return False
    update = getattr(widget, 'update_property', None)
    if update is None:
        return False
    try:
        update([prop], [value])
        return True
    except (TypeError, AttributeError):
        return False


def update_state(widget, state, value):
    '''同 :func:`update_property`，用于 Gtk.AccessibleState 状态。

    ``value`` 的类型由状态本身决定：布尔状态（DISABLED、HIDDEN…）传 bool，
    tristate 状态（EXPANDED、CHECKED、SELECTED…）传 int，类型不匹配时 GTK
    会断言失败并刷 ``g_value_get_*`` 警告。
    '''
    if widget is None or state is None:
        return False
    update = getattr(widget, 'update_state', None)
    if update is None:
        return False
    try:
        update([state], [value])
        return True
    except (TypeError, AttributeError):
        return False


def label_widget(widget, text):
    '''给纯图标控件补无障碍名称（LABEL），文案复用已有 tooltip。'''
    if not text:
        return False
    return update_property(widget, _resolve_label_property(), text)


def label_toggle_group(group):
    '''把每个档位的可见文案（label，退回 tooltip）作为无障碍名。

    返回补名成功的档位数。子件遍历是防御式的：libadwaita 若改变内部结构，
    对齐不上就返回已补数量而不是抛异常。同一组重建（增删档位）后需重新
    调用一次。
    '''
    prop = _resolve_label_property()
    if prop is None or group is None:
        return 0

    texts = []
    try:
        for index in range(group.get_n_toggles()):
            toggle = group.get_toggle(index)
            texts.append(toggle.get_label() or toggle.get_tooltip() or '')
    except (AttributeError, TypeError):
        return 0

    labelled = 0
    index = 0
    child = group.get_first_child()
    while child is not None:
        # Adw.ToggleButton 是 Gtk.Button 子类（有 get_label）；同级的
        # Gtk.Separator 没有 get_label。按出现顺序对齐 model 顺序。
        if hasattr(child, 'get_label') and hasattr(child, 'update_property'):
            if index < len(texts) and texts[index]:
                try:
                    child.update_property([prop], [texts[index]])
                    labelled += 1
                except (TypeError, AttributeError):
                    pass
            index += 1
        child = child.get_next_sibling()
    return labelled