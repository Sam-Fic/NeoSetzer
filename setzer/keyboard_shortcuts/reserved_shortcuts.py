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

'''Collect shortcuts already owned by the application, for snippet conflicts.'''

from setzer.keyboard_shortcuts.shortcut_accels import (
    ACTION_ALIASES, FIXED_ACCELS, SETTINGS_KEY_TO_ACTION)


# 与 page_editor 的补全导航键 / autocomplete_controller 的映射保持同步。
_AUTOCOMPLETE_PREFERENCE_KEYS = (
    'autocomplete_manual_trigger',
    'autocomplete_previous',
    'autocomplete_next',
    'autocomplete_previous_page',
    'autocomplete_next_page',
    'autocomplete_accept',
    'autocomplete_cancel',
)


def _hardcoded_shortcuts():
    '''不来自 settings、也不在 accel 别名表里的固定键位。

    Ctrl+L 已提升为可配置键（go_to_line），由下面的 settings 循环覆盖；
    F3 / Ctrl+= 等别名由 ACTION_ALIASES 循环覆盖；章节导航的 Alt+Up/Down
    与可配置的移动行同键，也由 settings 循环覆盖。'''
    return (
        ('<Control>y', _('Redo')),
        ('Insert', _('Toggle insert / overwrite')),
    )


def collect_reserved_accelerators(settings, app, snippets, ignore_identifier=None):
    '''Return ``(accelerator, owner_label)`` pairs reserved elsewhere.'''
    reserved = list(_hardcoded_shortcuts())

    shortcuts = settings.get_value('keyboard_shortcuts', None)
    if shortcuts is None:
        shortcuts = settings.defaults.get('keyboard_shortcuts', {})
    for action_name, configured in shortcuts.items():
        if not configured:
            continue
        effective = []
        detailed_action = SETTINGS_KEY_TO_ACTION.get(action_name)
        if detailed_action is not None and app is not None:
            try:
                effective = list(app.get_accels_for_action(detailed_action))
            except Exception:
                effective = []
        if not effective:
            effective = [configured]
        for accelerator in effective:
            if accelerator:
                reserved.append((accelerator, _('another NeoSetzer action')))

    for accelerators in ACTION_ALIASES.values():
        for accelerator in accelerators:
            reserved.append((accelerator, _('another NeoSetzer action')))
    for accelerators in FIXED_ACCELS.values():
        for accelerator in accelerators:
            reserved.append((accelerator, _('another NeoSetzer action')))

    for key in _AUTOCOMPLETE_PREFERENCE_KEYS:
        try:
            accelerator = settings.get_value('preferences', key)
        except KeyError:
            continue
        if accelerator:
            reserved.append((accelerator, _('the completion popup')))

    for snippet in snippets:
        if snippet.identifier == ignore_identifier or not snippet.shortcut:
            continue
        reserved.append((
            snippet.shortcut,
            _('the snippet “{}”').format(snippet.name)))
    return reserved