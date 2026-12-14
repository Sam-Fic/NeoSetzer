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

'''One registry for every shortcut owner in the editor.

Application actions, completion-popup keys and user snippets used to be
checked by separate ad-hoc scans: the snippet editor knew about all three,
while the shortcuts page only compared application actions with each other.
That asymmetry let a user bind the same key to an application action and a
snippet, leaving the winner to focus and event propagation order.  Every
conflict check should now ask this module who already owns a key.
'''

from dataclasses import dataclass

from setzer.helpers.accelerators import normalize_accelerator
from setzer.keyboard_shortcuts.shortcut_accels import (
    ACTION_ALIASES, FIXED_ACCELS, SETTINGS_KEY_TO_ACTION)


ACTION = 'action'
COMPLETION = 'completion'
SNIPPET = 'snippet'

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


@dataclass(frozen=True)
class ShortcutOwner:
    '''One accelerator and the action, completion key or snippet owning it.'''

    accelerator: str
    label: str
    kind: str
    # settings 动作名 / 补全 preference 键 / 片段 UUID；固定键为空串，
    # 表示这个占用无法通过改绑界面挪走。
    identifier: str = ''


def _hardcoded_shortcuts():
    '''不来自 settings、也不在 accel 别名表里的固定键位。

    Ctrl+L 已提升为可配置键（go_to_line），由 settings 循环覆盖；
    F3 / Ctrl+= 等别名由 ACTION_ALIASES 循环覆盖；章节导航的 Alt+Up/Down
    与可配置的移动行同键，也由 settings 循环覆盖。'''
    return (
        ('<Control>y', _('Redo')),
        ('Insert', _('Toggle insert / overwrite')),
    )


def _configured_shortcuts(settings):
    shortcuts = settings.get_value('keyboard_shortcuts', None)
    if shortcuts is None:
        shortcuts = settings.defaults.get('keyboard_shortcuts', {})
    return shortcuts


def action_owners(settings, app, label_resolver=None):
    '''Return every accelerator owned by an application action.

    ``app.get_accels_for_action`` is authoritative for migrated actions
    because it also exposes fixed aliases such as F3; settings remain the
    fallback for the keys still handled by document-level controllers.
    ``label_resolver`` lets a preferences page substitute translated action
    titles for the generic owner label.
    '''
    owners = [
        ShortcutOwner(accelerator, label, ACTION)
        for accelerator, label in _hardcoded_shortcuts()
    ]

    for action_name, configured in _configured_shortcuts(settings).items():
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
        label = (_('another NeoSetzer action') if label_resolver is None
                 else label_resolver(action_name))
        for accelerator in effective:
            if accelerator:
                owners.append(
                    ShortcutOwner(accelerator, label, ACTION, action_name))

    for accelerators in ACTION_ALIASES.values():
        for accelerator in accelerators:
            owners.append(ShortcutOwner(
                accelerator, _('another NeoSetzer action'), ACTION))
    for accelerators in FIXED_ACCELS.values():
        for accelerator in accelerators:
            owners.append(ShortcutOwner(
                accelerator, _('another NeoSetzer action'), ACTION))
    return owners


def completion_owners(settings, label_resolver=None):
    '''Return every accelerator owned by a completion-popup key.'''
    owners = []
    for key in _AUTOCOMPLETE_PREFERENCE_KEYS:
        try:
            accelerator = settings.get_value('preferences', key)
        except KeyError:
            continue
        if not accelerator:
            continue
        label = (_('the completion popup') if label_resolver is None
                 else label_resolver(key))
        owners.append(ShortcutOwner(accelerator, label, COMPLETION, key))
    return owners


def snippet_owners(snippets):
    '''Return every accelerator owned by a user snippet.'''
    return [
        ShortcutOwner(
            snippet.shortcut,
            _('the snippet “{}”').format(snippet.name),
            SNIPPET,
            snippet.identifier)
        for snippet in snippets
        if snippet.shortcut
    ]


def find_shortcut_owner(shortcut, owners, ignore_kind=None,
                        ignore_identifier=None):
    '''Return the first owner of ``shortcut``, or ``None``.

    ``ignore_kind`` / ``ignore_identifier`` exempt the entry currently being
    edited, so re-confirming its own key is not reported as a conflict.
    '''
    target = normalize_accelerator(shortcut)
    if not target:
        return None
    for owner in owners:
        if (ignore_kind is not None and owner.kind == ignore_kind
                and owner.identifier == ignore_identifier):
            continue
        if normalize_accelerator(owner.accelerator) == target:
            return owner
    return None


def collect_reserved_accelerators(settings, app, snippets,
                                  ignore_identifier=None):
    '''Return ``(accelerator, owner_label)`` pairs reserved elsewhere.

    Kept as the flat tuple API used by the snippet import preview; the
    underlying ownership data is the same registry the shortcuts page reads.
    '''
    owners = action_owners(settings, app)
    owners += completion_owners(settings)
    owners += snippet_owners(snippets)
    return [
        (owner.accelerator, owner.label)
        for owner in owners
        if not (owner.kind == SNIPPET
                and owner.identifier == ignore_identifier)
    ]
