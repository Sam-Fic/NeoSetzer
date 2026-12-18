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

'''顶栏 AI 按钮两态刷新测试。

契约：图标、tooltip、无障碍名三者随批注条数原子切换；条数没变不重绘；按钮
不该显示时（无 latex 文档 / AI 关闭）一个字都不写。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural

from setzer.workspace.headerbar.headerbar import HeaderBar


class FakeSettings:

    def __init__(self, ai_enabled=True):
        self.ai_enabled = ai_enabled

    def get_value(self, section, key):
        if key == 'ai_fix_enabled':
            return self.ai_enabled
        return None


def make_headerbar(entries, has_latex_doc=True, ai_enabled=True):
    bar = HeaderBar.__new__(HeaderBar)  # 绕过重构造，直测刷新方法
    workspace = mock.Mock()
    workspace.settings = FakeSettings(ai_enabled)
    workspace.get_annotation_entries.return_value = list(entries)
    workspace.get_root_or_active_latex_document.return_value = (
        object() if has_latex_doc else None)
    bar.workspace = workspace
    bar.view = mock.Mock()
    bar._agent_button_count = None
    return bar, workspace


def annotations(count):
    return [('doc', {'id': index}) for index in range(1, count + 1)]


def applied_icon(bar):
    calls = bar.view.agent_terminal_icon.set_from_icon_name.call_args_list
    return [call.args[0] for call in calls]


def applied_tooltips(bar):
    calls = bar.view.agent_terminal_button.set_tooltip_text.call_args_list
    return [call.args[0] for call in calls]


class ButtonModeTest(unittest.TestCase):

    def test_zero_annotations_keeps_terminal_mode(self):
        bar, _workspace = make_headerbar(annotations(0))
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar), ['ai-slop-symbolic'])
        self.assertEqual(applied_tooltips(bar), ['Open AI Agent in Terminal'])

    def test_annotations_switch_icon_tooltip_and_a11y_label(self):
        bar, _workspace = make_headerbar(annotations(2))
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar), ['mail-send-symbolic'])
        self.assertEqual(applied_tooltips(bar), ['Send 2 annotations'])
        label = bar.view.agent_terminal_button.update_property.call_args.args[1]
        self.assertEqual(label, ['Send 2 annotations'])

    def test_single_annotation_uses_singular(self):
        bar, _workspace = make_headerbar(annotations(1))
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_tooltips(bar), ['Send 1 annotation'])

    def test_sent_annotations_do_not_count(self):
        '''已发送进入 History 的批注不再参与发送态：全部发完后按钮回到裸开终端。'''
        entries = [('doc', {'id': 1, 'sent': True}),
                   ('doc', {'id': 2, 'sent': True})]
        bar, _workspace = make_headerbar(entries)
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar), ['ai-slop-symbolic'])
        self.assertEqual(applied_tooltips(bar), ['Open AI Agent in Terminal'])

    def test_only_pending_annotations_are_counted(self):
        entries = [('doc', {'id': 1, 'sent': True}),
                   ('doc', {'id': 2, 'sent': False}),
                   ('doc', {'id': 3})]
        bar, _workspace = make_headerbar(entries)
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar), ['mail-send-symbolic'])
        self.assertEqual(applied_tooltips(bar), ['Send 2 annotations'])

    def test_marking_last_annotation_sent_reverts_mode(self):
        entries = [('doc', {'id': 1, 'sent': False})]
        bar, workspace = make_headerbar(entries)
        bar.update_agent_terminal_button_mode()
        entries[0][1]['sent'] = True
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar),
                         ['mail-send-symbolic', 'ai-slop-symbolic'])
        self.assertEqual(applied_tooltips(bar),
                         ['Send 1 annotation', 'Open AI Agent in Terminal'])

    def test_same_count_does_not_repaint(self):
        '''编辑文档每 300ms 触发一次纯空转的 ai_annotations_changed：条数没变，
        重写 tooltip 只会让正悬停的提示闪一下。'''
        bar, _workspace = make_headerbar(annotations(3))
        bar.update_agent_terminal_button_mode()
        bar.update_agent_terminal_button_mode()
        bar.update_agent_terminal_button_mode()
        self.assertEqual(len(applied_icon(bar)), 1)
        self.assertEqual(len(applied_tooltips(bar)), 1)

    def test_count_change_repaints(self):
        bar, workspace = make_headerbar(annotations(1))
        bar.update_agent_terminal_button_mode()
        workspace.get_annotation_entries.return_value = annotations(0)
        bar.update_agent_terminal_button_mode()
        self.assertEqual(applied_icon(bar), ['mail-send-symbolic', 'ai-slop-symbolic'])
        self.assertEqual(applied_tooltips(bar),
                         ['Send 1 annotation', 'Open AI Agent in Terminal'])

    def test_no_latex_document_writes_nothing(self):
        bar, _workspace = make_headerbar(annotations(2), has_latex_doc=False)
        bar.update_agent_terminal_button_mode()
        bar.view.agent_terminal_icon.set_from_icon_name.assert_not_called()
        bar.view.agent_terminal_button.set_tooltip_text.assert_not_called()
        bar.view.agent_terminal_button.update_property.assert_not_called()

    def test_ai_disabled_writes_nothing(self):
        bar, _workspace = make_headerbar(annotations(2), ai_enabled=False)
        bar.update_agent_terminal_button_mode()
        bar.view.agent_terminal_icon.set_from_icon_name.assert_not_called()
        bar.view.agent_terminal_button.set_tooltip_text.assert_not_called()

    def test_signal_handler_refreshes_mode(self):
        bar, _workspace = make_headerbar(annotations(2))
        bar.update_agent_terminal_button_mode = mock.Mock()
        bar.on_ai_annotations_changed(bar.workspace, object())
        bar.update_agent_terminal_button_mode.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
