#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''PDF 预览布局状态的跨会话持久化契约。

覆盖：window_state 三个新键的默认值；启动恢复（分离 / 独立窗口全屏 /
全窗口演示）的分支；状态变更时写入、弹出期间不污染 show_preview。

Workspace 导入完整 GTK 依赖，这里沿用 test_workspace_realtime_persistence
的 AST 提取手法，只执行需要断言的小方法，不要求显示环境。
'''

import ast
from pathlib import Path
import unittest
from unittest.mock import Mock

from tests.python import conftest_stub  # noqa: F401  必须先注入伪 gi

from setzer.settings.settings import Settings


REPO = Path(__file__).resolve().parents[2]
WORKSPACE_SOURCE = REPO / 'setzer' / 'workspace' / 'workspace.py'
PDF_WINDOW_SOURCE = (REPO / 'setzer' / 'workspace' / 'pdf_preview_window'
                     / 'pdf_preview_window.py')
SETZER_ENTRY = REPO / 'setzer.in'

PREVIEW_KEYS = ('preview_popped_out', 'preview_fullscreen',
                'preview_presentation')


def _workspace_methods(*names):
    '''从生产源码提取 Workspace 方法，并返回可直接以 fake self 调用的函数。'''
    tree = ast.parse(WORKSPACE_SOURCE.read_text(encoding='utf-8'))
    workspace = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'Workspace'
    )
    selected = [
        node for node in workspace.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('Workspace methods missing: ' + repr(missing))
    module = ast.Module(body=selected, type_ignores=[])
    namespace = {}
    exec(compile(ast.fix_missing_locations(module), str(WORKSPACE_SOURCE),
                 'exec'), namespace)
    return {name: namespace[name] for name in names}


class TestPreviewStateDefaults(unittest.TestCase):

    def setUp(self):
        self.settings = Settings.__new__(Settings)
        self.settings.defaults = {}
        self.settings.set_defaults()

    def test_new_window_state_keys_default_to_false(self):
        for key in PREVIEW_KEYS:
            self.assertIs(self.settings.defaults['window_state'][key], False)

    def test_missing_keys_fall_back_to_defaults(self):
        self.settings.data = {'window_state': {}}
        for key in PREVIEW_KEYS:
            self.assertIs(self.settings.get_value('window_state', key), False)


class TestRestorePreviewState(unittest.TestCase):

    def setUp(self):
        self.restore = _workspace_methods('restore_preview_state')[
            'restore_preview_state']

    def _fake(self, values, popped=False, presenting=False,
              pop_out_succeeds=True):
        settings = Mock()
        settings.get_value.side_effect = lambda section, item: values.get(item)
        fake = Mock()
        fake.preview_popped_out = popped
        fake.preview_presentation = presenting
        fake.settings = settings
        fake.set_preview_fullscreen = Mock()
        fake.set_preview_presentation = Mock()

        def _pop_out():
            if pop_out_succeeds:
                fake.preview_popped_out = True

        fake.pop_out_preview = Mock(side_effect=_pop_out)
        return fake

    def test_detached_state_is_restored(self):
        fake = self._fake({'preview_popped_out': True,
                           'preview_fullscreen': False})
        self.restore(fake)
        fake.pop_out_preview.assert_called_once_with()
        fake.set_preview_fullscreen.assert_not_called()
        fake.set_preview_presentation.assert_not_called()

    def test_detached_fullscreen_is_restored_after_pop_out(self):
        fake = self._fake({'preview_popped_out': True,
                           'preview_fullscreen': True})
        self.restore(fake)
        fake.pop_out_preview.assert_called_once_with()
        fake.set_preview_fullscreen.assert_called_once_with(True)

    def test_fullscreen_not_restored_when_pop_out_failed(self):
        fake = self._fake({'preview_popped_out': True,
                           'preview_fullscreen': True},
                          pop_out_succeeds=False)
        self.restore(fake)
        fake.set_preview_fullscreen.assert_not_called()

    def test_presentation_state_is_restored(self):
        fake = self._fake({'preview_popped_out': False,
                           'preview_presentation': True})
        self.restore(fake)
        fake.pop_out_preview.assert_not_called()
        fake.set_preview_presentation.assert_called_once_with(True)

    def test_already_detached_or_presenting_is_noop(self):
        for kwargs in ({'popped': True}, {'presenting': True}):
            fake = self._fake({'preview_popped_out': True,
                               'preview_presentation': True}, **kwargs)
            self.restore(fake)
            fake.pop_out_preview.assert_not_called()
            fake.set_preview_fullscreen.assert_not_called()
            fake.set_preview_presentation.assert_not_called()


class TestPreviewStateWrites(unittest.TestCase):

    def setUp(self):
        methods = _workspace_methods(
            'set_preview_presentation', 'set_preview_fullscreen',
            '_persist_pane_state')
        self.set_presentation = methods['set_preview_presentation']
        self.set_fullscreen = methods['set_preview_fullscreen']
        self.persist_pane = methods['_persist_pane_state']

    def test_entering_presentation_persists_state(self):
        fake = Mock()
        fake.preview_presentation = False
        fake.preview_popped_out = False
        fake._can_start_preview_presentation = Mock(return_value=True)
        self.set_presentation(fake, True)
        fake.settings.set_value.assert_called_once_with(
            'window_state', 'preview_presentation', True)

    def test_leaving_presentation_persists_state(self):
        fake = Mock()
        fake.preview_presentation = True
        fake.preview_popped_out = False
        self.set_presentation(fake, False)
        fake.settings.set_value.assert_called_once_with(
            'window_state', 'preview_presentation', False)

    def test_blocked_presentation_does_not_persist(self):
        fake = Mock()
        fake.preview_presentation = False
        fake._can_start_preview_presentation = Mock(return_value=False)
        self.set_presentation(fake, True)
        fake.settings.set_value.assert_not_called()

    def test_fullscreen_request_persists_state(self):
        window = Mock()
        fake = Mock()
        fake.preview_popped_out = True
        fake.pdf_preview_window = window
        self.set_fullscreen(fake, True)
        window.fullscreen.assert_called_once_with()
        fake.settings.set_value.assert_called_once_with(
            'window_state', 'preview_fullscreen', True)

        fake.settings.reset_mock()
        self.set_fullscreen(fake, False)
        window.unfullscreen.assert_called_once_with()
        fake.settings.set_value.assert_called_once_with(
            'window_state', 'preview_fullscreen', False)

    def test_fullscreen_write_skipped_when_not_detached(self):
        fake = Mock()
        fake.preview_popped_out = False
        self.set_fullscreen(fake, True)
        fake.settings.set_value.assert_not_called()

    def test_popped_out_does_not_persist_pane_visibility(self):
        fake = Mock()
        fake.preview_popped_out = True
        fake._pane_state_transient = {'sidebar': False, 'preview': False}
        # 自动收栏与弹出期间的 help 切换都是临时状态，pop_in 会按快照恢复。
        for item in ('show_preview', 'show_help'):
            self.persist_pane(fake, item, False)
        fake.settings.set_value.assert_not_called()

    def test_embedded_show_preview_is_persisted(self):
        fake = Mock()
        fake.preview_popped_out = False
        fake._pane_state_transient = {'sidebar': False, 'preview': False}
        self.persist_pane(fake, 'show_preview', True)
        fake.settings.set_value.assert_called_once_with(
            'window_state', 'show_preview', True)


class TestPersistenceCallSites(unittest.TestCase):

    def test_pop_out_and_pop_in_persist_popped_state(self):
        source = WORKSPACE_SOURCE.read_text(encoding='utf-8')
        pop_out_start = source.index('def pop_out_preview(')
        pop_in_start = source.index('def pop_in_preview(')
        pop_in_end = source.index('def get_agent_sessions(', pop_in_start)
        pop_out = source[pop_out_start:pop_in_start]
        pop_in = source[pop_in_start:pop_in_end]
        self.assertIn(
            "set_value('window_state', 'preview_popped_out', True)", pop_out)
        # 早退分支与正常收回都要写 False，且全屏状态随 detach 结束失效。
        self.assertEqual(
            pop_in.count(
                "set_value('window_state', 'preview_popped_out', False)"), 2)
        self.assertEqual(
            pop_in.count(
                "set_value('window_state', 'preview_fullscreen', False)"), 2)

    def test_window_fullscreen_changes_are_persisted(self):
        source = PDF_WINDOW_SOURCE.read_text(encoding='utf-8')
        start = source.index('def _on_fullscreened_changed(')
        end = source.index('def _main_window_toolbar_controls(', start)
        block = source[start:end]
        self.assertIn(
            "set_value('window_state', 'preview_fullscreen', fullscreen)",
            block)

    def test_quit_save_keeps_pre_preview_preference_values(self):
        source = SETZER_ENTRY.read_text(encoding='utf-8')
        start = source.index('def save_window_state(')
        end = source.index('def on_window_close(', start)
        block = source[start:end]
        self.assertIn('popped_out = self.workspace.is_preview_popped_out()',
                      block)
        self.assertIn('if not popped_out:', block)
        for key in PREVIEW_KEYS:
            self.assertIn("set_value('window_state', '%s'" % key, block)


if __name__ == '__main__':
    unittest.main()