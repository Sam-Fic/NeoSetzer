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

'''顶栏「Open AI agent in terminal」按钮落点测试。

契约：内嵌终端路径下，侧栏开启 → 侧栏 AI 页启动/复用会话；
侧栏未开 → 默认弹出独立窗口，不强行展开侧栏。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

from setzer.ai_fix import agent_runner, agent_session
from setzer.workspace.headerbar.headerbar import HeaderBar


class FakeSettings:
    def get_value(self, section, key):
        return {
            'ai_fix_enabled': True,
            'ai_fix_embedded_terminal': True,
            'ai_fix_active_tool': 'opencode',
            'ai_fix_tools': [{'name': 'opencode', 'executable': 'opencode'}],
        }.get(key)


class FakeDocument:
    def get_dirname(self):
        return '/tmp'


def make_headerbar(sidebar_open, entries=()):
    bar = HeaderBar.__new__(HeaderBar)  # 绕过重构造，直测 handler
    workspace = mock.Mock()
    workspace.settings = FakeSettings()
    workspace.show_symbols = False
    workspace.show_document_structure = sidebar_open
    workspace.show_ai_agent = False
    # 第 4 个侧栏页布尔：不显式置 False 的话，MagicMock 会自动生成一个
    # 恒真的 Mock 属性，让 headerbar 的 sidebar_open 判断恒为 True。
    workspace.show_git = False
    # 第 5 个侧栏页布尔（Collaboration）：同理必须显式置 False。
    workspace.show_collab = False
    # 同理，批注条目必须显式给空列表：否则 MagicMock 的返回值既真值又不可
    # 迭代，两条落点用例会掉进发送分支、在 len() 上炸。
    workspace.get_annotation_entries.return_value = list(entries)
    workspace.get_active_document.return_value = FakeDocument()
    workspace.agent_terminal_window = None
    session = mock.Mock()
    session.ensure_started.return_value = (True, None)
    workspace.get_agent_session.return_value = session
    bar.workspace = workspace
    bar._toast = mock.Mock()
    return bar, workspace


class AgentTerminalPlacementTest(unittest.TestCase):

    def _click(self, bar):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True), \
                mock.patch.object(agent_runner, 'resolve_tool_config',
                                  return_value={'name': 'opencode'}):
            bar.on_agent_terminal_clicked(None)

    def test_sidebar_closed_pops_out_window(self):
        bar, workspace = make_headerbar(sidebar_open=False)
        self._click(bar)
        workspace.pop_out_agent_terminal.assert_called_once()
        workspace.set_show_ai_agent.assert_not_called()

    def test_sidebar_open_stays_in_sidebar(self):
        bar, workspace = make_headerbar(sidebar_open=True)
        self._click(bar)
        workspace.set_show_ai_agent.assert_called_once_with(True)
        workspace.pop_out_agent_terminal.assert_not_called()

    def test_routes_by_active_document_directory(self):
        '''顶栏裸开按活动文档目录取会话，交给目录路由决定接续还是新开。'''
        bar, workspace = make_headerbar(sidebar_open=True)
        self._click(bar)
        workspace.get_agent_session.assert_called_once_with('/tmp')


class AnnotationSendModeTest(unittest.TestCase):
    '''有批注时按钮不再开终端，而是把全部批注交给统一发送器。'''

    def _click(self, bar):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True), \
                mock.patch.object(agent_runner, 'resolve_tool_config',
                                  return_value={'name': 'opencode'}):
            bar.on_agent_terminal_clicked(None)

    def test_all_entries_are_handed_to_the_sender(self):
        entries = [('doc', {'id': 1}), ('doc', {'id': 2})]
        bar, workspace = make_headerbar(sidebar_open=False, entries=entries)
        bar.on_agent_terminal_clicked(None)

        sender = workspace.get_annotation_sender.return_value
        sender.send_annotations.assert_called_once()
        self.assertEqual(sender.send_annotations.call_args.args[0], entries)
        self.assertTrue(callable(sender.send_annotations.call_args.kwargs['on_sent']))
        workspace.get_agent_session.assert_not_called()
        workspace.pop_out_agent_terminal.assert_not_called()

    def test_sent_history_entries_are_not_resent(self):
        '''只剩已发送（History）批注时，顶栏按钮回到裸开终端，不再走发送。'''
        entries = [('doc', {'id': 1, 'sent': True})]
        bar, workspace = make_headerbar(sidebar_open=True, entries=entries)
        self._click(bar)
        workspace.get_annotation_sender.assert_not_called()
        workspace.get_agent_session.assert_called_once_with('/tmp')

    def test_headerbar_does_not_duplicate_the_sender_preamble(self):
        '''启用门 / 保存 / Diff 基线 / 工具解析都在 AnnotationSender 里，标题栏
        发送态不得再自己做一遍（否则两处逻辑会漂移）。'''
        bar, workspace = make_headerbar(sidebar_open=False, entries=[('doc', {'id': 1})])
        bar.on_agent_terminal_clicked(None)

        workspace.snapshot_diff_baseline.assert_not_called()
        workspace.get_active_document.assert_not_called()

    def test_on_sent_callback_keeps_the_button_placement_rule(self):
        '''落点规则归本按钮，不跟侧栏 Send All 的「强开侧栏」：侧栏全关 → 弹独立
        窗口；侧栏开着 → 回侧栏 AI 页。'''
        bar, workspace = make_headerbar(sidebar_open=False, entries=[('doc', {'id': 1})])
        bar.on_agent_terminal_clicked(None)
        on_sent = workspace.get_annotation_sender.return_value.send_annotations.call_args.kwargs['on_sent']

        on_sent()
        workspace.pop_out_agent_terminal.assert_called_once_with()
        workspace.set_show_ai_agent.assert_not_called()

        bar2, workspace2 = make_headerbar(sidebar_open=True, entries=[('doc', {'id': 1})])
        bar2.on_agent_terminal_clicked(None)
        on_sent2 = workspace2.get_annotation_sender.return_value.send_annotations.call_args.kwargs['on_sent']

        on_sent2()
        workspace2.set_show_ai_agent.assert_called_once_with(True)
        workspace2.reveal_agent_terminal.assert_called_once_with()
        workspace2.pop_out_agent_terminal.assert_not_called()


if __name__ == '__main__':
    unittest.main()