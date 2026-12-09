#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''一次构建只许切一次构建按钮外观（issue #10 闪烁）。

结果事件（build_state）先于状态事件（build_state_change）到达。两条路径都
切外观的话，结果落地那一帧按钮会连闪两下（视频逐帧可见 red→blue→blue）。
现在外观切换与计时器收尾都由 on_build_state_change 驱动；show_message 只
保留计时器清理，结果消息留作失败红/黄态的接入口。
'''

import ast
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
WIDGET = 'setzer/document/build_widget/build_widget.py'


def load_widget_method(method_name, namespace=None):
    source = ROOT / WIDGET
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'BuildWidget')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    ns = {'time': time, 'GLib': mock.Mock()}
    if namespace:
        ns.update(namespace)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
    return ns[method_name]


class ShowMessageTest(unittest.TestCase):

    def test_show_message_does_not_switch_the_button(self):
        show = load_widget_method('show_message')
        obj = mock.Mock()
        show(obj, 'success')
        obj.view.switch_to_idle.assert_not_called()
        obj.view.stop_timer.assert_called_once()
        obj.cancel_timer_reveal.assert_called_once()


class StateChangeOwnershipTest(unittest.TestCase):
    '''外观切换的唯一驱动者还要负责计时器收尾。'''

    def setUp(self):
        self.source = (ROOT / WIDGET).read_text(encoding='utf-8')

    def test_idle_branch_stops_the_timer(self):
        start = self.source.index("if build_button_state[0] == 'idle':")
        end = self.source.index("elif build_button_state[0] == 'stopping':", start)
        self.assertIn('stop_timer', self.source[start:end])

    def test_non_build_mode_branch_stops_the_timer(self):
        start = self.source.index('self.cancel_timer_reveal()\n            self.view.stop_timer()')
        end = self.source.index('self.set_clean_button_state()', start)
        self.assertIn('switch_to_idle', self.source[start:end])

    def test_idle_branch_stops_before_switchable_calls(self):
        '''stop 必须排在 switch_to_idle/tooltip 之前：Observable 会吞掉回调
        异常，任何一次抛错都不能让计时器躲过收尾（"编译结束按钮还在走秒"）。'''
        start = self.source.index("if build_button_state[0] == 'idle':")
        end = self.source.index("elif build_button_state[0] == 'stopping':", start)
        branch = self.source[start:end]
        self.assertLess(branch.index('stop_timer'), branch.index('switch_to_idle'))

    def test_build_state_result_stops_before_markup(self):
        start = self.source.index('def on_build_state(')
        end = self.source.index('def on_build_button_click', start)
        body = self.source[start:end]
        self.assertLess(body.index('stop_timer'), body.index('markup_escape_text'))


class RevealGuardTest(unittest.TestCase):
    '''现身回调要以 build_system 真实状态为准：widget 侧状态可能因异常滞后，
    只看它会补出一个再也没人收的计时器。'''

    def test_reveal_refuses_when_actual_state_is_idle(self):
        reveal = load_widget_method('_reveal_timer')
        obj = mock.Mock()
        obj.build_button_state = ('building', 0)
        obj.view.timer_active = False
        obj.document.build_system.get_build_state.return_value = 'idle'
        reveal(obj)
        obj.view.start_timer.assert_not_called()

    def test_reveal_starts_when_actual_state_is_building(self):
        reveal = load_widget_method('_reveal_timer')
        obj = mock.Mock()
        obj.build_button_state = ('building', 0)
        obj.view.timer_active = False
        obj.document.build_system.get_build_state.return_value = 'building_in_progress'
        reveal(obj)
        obj.view.start_timer.assert_called_once()


if __name__ == '__main__':
    unittest.main()
