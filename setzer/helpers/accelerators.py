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

# 与主绑定一起注册的额外加速器。每个别名在 keyboard_shortcuts 中拥有独立的
# 隐藏设置项，因此冲突重分配可以只移走被夺走的那个键，而不清空整个动作。
ACTION_ALIASES = {
    'win.find-next': ['F3'],
    'win.find-previous': ['<Shift>F3'],
    # 美式键盘的未缩放 plus 键产生 equal；小键盘则使用独立的 KP_* keysym。
    'win.zoom-in': ['<Control>equal', '<Control>KP_Add'],
    'win.zoom-out': ['<Control>KP_Subtract'],
}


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


def alias_setting_key(detailed_action, accelerator):
    '''Return the hidden settings ID for one independently removable alias.'''
    action_name = detailed_action.split('.', 1)[-1].replace('-', '_')
    normalized = normalize_accelerator(accelerator).lower()
    key_name = re.sub(r'[^a-z0-9]+', '_', normalized).strip('_')
    return '{}_alias_{}'.format(action_name, key_name)


# Hidden keyboard_shortcuts entries -> their default accelerator.  These are
# deliberately not part of defaults['keyboard_shortcuts']: absence means the
# default should be used, while an explicit empty string means the alias was
# removed by conflict reassignment.  They also stay out of the preferences
# page's ordinary action rows.
ACTION_ALIAS_DEFAULTS = {
    alias_setting_key(detailed_action, accelerator): accelerator
    for detailed_action, accelerators in ACTION_ALIASES.items()
    for accelerator in accelerators
}


def alias_owner_action(binding_id, action_names):
    '''Resolve a hidden alias settings ID to its owning settings action.'''
    for detailed_action, accelerators in ACTION_ALIASES.items():
        owner = action_names.get(detailed_action)
        if owner is None:
            continue
        for accelerator in accelerators:
            if alias_setting_key(detailed_action, accelerator) == binding_id:
                return owner
    return binding_id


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


def canonicalize_accelerator(accelerator):
    '''Return GTK's canonical spelling of ``accelerator``.

    Three outcomes, because this helper is also used from gi-free modules:

    - ``''`` when GTK cannot parse the string (``<Control>/``,
      ``<Control>f2``, unknown keysyms). Such a shortcut would be stored and
      then never fire, so the store rejects it.
    - ``None`` when GTK is unavailable (headless unit tests): callers keep the
      syntax-checked value instead of failing the whole library.
    - otherwise the canonical form from ``Gtk.accelerator_name``, which
      lowercases letters and orders modifiers the way conflict detection
      compares them (``<Control>S`` -> ``<Control>s``).
    '''
    accelerator = normalize_accelerator(accelerator)
    if not accelerator:
        return ''
    try:
        import gi
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
    except (ImportError, ValueError):
        return None
    success, keyval, modifiers = Gtk.accelerator_parse(accelerator)
    if not success or not keyval:
        return ''
    # GTK 的 modifier 顺序与项目内的 CANONICAL_MODIFIER_ORDER 不同
    # （Control+Shift 会写成 <Shift><Control>），再归一一次，保证存储串与
    # 冲突比较、偏好页展示用的是同一种写法。
    return normalize_accelerator(Gtk.accelerator_name(keyval, modifiers))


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