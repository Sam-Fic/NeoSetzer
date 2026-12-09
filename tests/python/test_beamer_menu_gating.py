#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''「更多」里的 Beamer 子菜单只对着 beamer 文档显示（issue #10）。

判定在控制器侧（root-or-active 链的文本），视图只接收布尔；重建触发点是
文档切换 / 解释器变更 / 项目根变更，菜单开着时换模型的坑已由整段换新
Gio.Menu 规避（见 shortcutsbar_viewgtk 的注释）。
'''

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIEW = ROOT / 'setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py'
CONTROLLER = ROOT / 'setzer/workspace/shortcutsbar/shortcutsbar.py'


class ViewGatingTest(unittest.TestCase):

    def setUp(self):
        self.body = VIEW.read_text(encoding='utf-8')

    def test_rebuild_accepts_the_flag(self):
        self.assertIn('def rebuild_static_more_menu(self, document=None, is_beamer=True):',
                      self.body)

    def test_beamer_submenu_is_guarded(self):
        start = self.body.index('def rebuild_static_more_menu')
        block = self.body[start:]
        guarded = block[block.index('if is_beamer:'):block.index('if is_beamer:') + 200]
        self.assertIn("builders.append((_('Beamer'), BeamerMenu()))", guarded)


class ControllerWiringTest(unittest.TestCase):

    def setUp(self):
        self.body = CONTROLLER.read_text(encoding='utf-8')

    def test_detection_uses_the_shared_helper(self):
        self.assertIn('from setzer.helpers.folder_project import is_beamer_source',
                      self.body)
        self.assertIn('is_beamer_source(target.get_all_text())', self.body)

    def test_every_rebuild_passes_the_flag(self):
        # 不允许残留不带 flag 的旧调用（会绕开门控）。
        self.assertNotIn('rebuild_static_more_menu(self.document)', self.body)

    def test_root_state_change_rebuilds(self):
        start = self.body.index('def on_root_state_change')
        block = self.body[start:self.body.index('def ', start + 10)]
        self.assertIn('rebuild_static_more_menu', block)


if __name__ == '__main__':
    unittest.main()
