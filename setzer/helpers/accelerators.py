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

'''GTK accelerator string helpers shared by settings, shortcuts and snippets.'''

import re
from collections.abc import Mapping


# 修饰符标准顺序，与 settings 中 keyboard_shortcuts 默认值的书写顺序一致。
# Gtk.accelerator_name 可能返回任意顺序，冲突比较前必须归一。
CANONICAL_MODIFIER_ORDER = ('Control', 'Shift', 'Alt', 'Super')

# 这些键在编辑器里有固定语义（补全导航、取消、缩进等），不能作为片段快捷键。
_RESERVED_KEYS = {
    'Tab', 'ISO_Left_Tab', 'Return', 'KP_Enter', 'Escape',
    'Up', 'Down', 'Left', 'Right', 'Page_Up', 'Page_Down',
    'Home', 'End', 'BackSpace', 'Delete', 'space',
}

_FUNCTION_KEY_RE = re.compile(r'^F(?:[1-9]|1[0-2])$')
_MODIFIER_RE = re.compile(r'<([^>]+)>')

# GDK 4 没有 keyval 级别的 is_modifier（只有需要事件的
# Gdk.KeyEvent.is_modifier），而 key-pressed 回调只给 keyval，
# 所以按 keysym 名字判断单独按下的修饰键。
MODIFIER_KEYVAL_NAMES = frozenset({
    'Control_L', 'Control_R', 'Shift_L', 'Shift_R', 'Alt_L', 'Alt_R',
    'Super_L', 'Super_R', 'Meta_L', 'Meta_R', 'Hyper_L', 'Hyper_R',
    'ISO_Lock', 'ISO_Level3_Shift', 'ISO_Level5_Shift', 'Mode_switch',
    'Num_Lock', 'Caps_Lock', 'Shift_Lock', 'Scroll_Lock',
})


def normalize_accelerator(raw):
    '''Return a GTK accelerator with modifiers in canonical order.'''
    if not isinstance(raw, str):
        return ''
    raw = raw.strip()
    if not raw:
        return ''
    modifiers = _MODIFIER_RE.findall(raw)
    key = _MODIFIER_RE.sub('', raw)
    ordered = [item for item in CANONICAL_MODIFIER_ORDER if item in modifiers]
    ordered += [item for item in modifiers if item not in CANONICAL_MODIFIER_ORDER]
    return ''.join('<{}>'.format(item) for item in ordered) + key


def is_acceptable_shortcut(accelerator):
    '''Reject shortcuts that collide with normal typing or fixed editor keys.'''
    accelerator = normalize_accelerator(accelerator)
    if not accelerator:
        return False
    modifiers = _MODIFIER_RE.findall(accelerator)
    key = _MODIFIER_RE.sub('', accelerator)
    if not key or key in _RESERVED_KEYS:
        return False
    if _FUNCTION_KEY_RE.fullmatch(key):
        return True
    return any(item in ('Control', 'Alt', 'Super') for item in modifiers)


def find_accelerator_conflict(shortcut, reserved):
    '''Return the label of the first reserved accelerator equal to shortcut.'''
    target = normalize_accelerator(shortcut)
    if not target:
        return None
    pairs = reserved.items() if isinstance(reserved, Mapping) else reserved
    for accelerator, label in pairs:
        if normalize_accelerator(accelerator) == target:
            return label
    return None