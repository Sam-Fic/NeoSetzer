#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''「Enable AI agent」关闭时各入口消失的回归测试。

契约：总开关关闭后，AI 入口不是置灰/弹提示，而是直接从界面消失——
标题栏 Agent 按钮隐藏、侧栏 AI 面板档位摘除并在必要时回落、Build Log 的
AI 修复按钮隐藏、右键菜单的批注 section 为空。

方法体经 AST 提取 exec（与 test_ai_from_pdf_wiring 同模式），避免构造
完整 GTK 视图；其余为真实模块导入。
'''

import ast
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import builtins
builtins._ = lambda s: s

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.workspace.headerbar.headerbar import HeaderBar

HEADERBAR_SRC = os.path.join(REPO, 'setzer', 'workspace', 'headerbar', 'headerbar.py')
SIDEBAR_SRC = os.path.join(REPO, 'setzer', 'workspace', 'sidebar', 'sidebar.py')
WORKSPACE_SRC = os.path.join(REPO, 'setzer', 'workspace', 'workspace.py')
BUILD_LOG_SRC = os.path.join(REPO, 'setzer', 'workspace', 'build_log',
                            'build_log_controller.py')
CONTEXT_MENU_SRC = os.path.join(REPO, 'setzer', 'popovers', 'context_menu',
                               'context_menu_viewgtk.py')
GIT_SECTION_SRC = os.path.join(REPO, 'setzer', 'workspace', 'sidebar', 'git',
                              'git_section.py')
PREVIEW_SRC = os.path.join(REPO, 'setzer', 'document', 'preview', 'preview.py')
GUTTER_SRC = os.path.join(REPO, 'setzer', 'document', 'gutter', 'gutter.py')
SHORTCUT_ACCELS_SRC = os.path.join(REPO, 'setzer', 'keyboard_shortcuts',
                                   'shortcut_accels.py')
PAGE_SHORTCUTS_SRC = os.path.join(REPO, 'setzer', 'dialogs', 'preferences',
                                  'pages', 'page_shortcuts.py')
ACTIONS_SRC = os.path.join(REPO, 'setzer', 'workspace', 'actions', 'actions.py')


class FakeSettings:
    def __init__(self, enabled, pdf_block_selection=True):
        self.enabled = enabled
        self.pdf_block_selection = pdf_block_selection

    def get_value(self, section, key):
        if key == 'ai_fix_enabled':
            return self.enabled
        if key == 'pdf_block_selection':
            return self.pdf_block_selection
        return None


def _load_method(src, class_name, name, extra_ns=None):
    with open(src, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    cls = next(n for n in ast.walk(tree)
               if isinstance(n, ast.ClassDef) and n.name == class_name)
    fn = next(n for n in cls.body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {'_': lambda s: s}
    ns.update(extra_ns or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]), src, 'exec'), ns)
    return ns[name]


def _load_function(src, name, extra_ns=None):
    with open(src, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {'_': lambda s: s}
    ns.update(extra_ns or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]), src, 'exec'), ns)
    return ns[name]


class AvailabilityTest(unittest.TestCase):

    def test_follows_switch(self):
        self.assertTrue(is_ai_agent_enabled(FakeSettings(True)))
        self.assertFalse(is_ai_agent_enabled(FakeSettings(False)))

    def test_unavailable_settings_defaults_to_enabled(self):
        # 取不到全局设置时按启用处理：宁可多显示入口，也不能把功能误判为关闭。
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                        side_effect=RuntimeError('not initialized')):
            self.assertTrue(is_ai_agent_enabled())


class HeaderBarButtonTest(unittest.TestCase):

    def _bar(self, enabled):
        bar = HeaderBar.__new__(HeaderBar)
        bar.workspace = SimpleNamespace(
            settings=FakeSettings(enabled),
            get_root_or_active_latex_document=lambda: object())
        bar.view = SimpleNamespace(agent_terminal_button=mock.Mock())
        return bar

    def test_hidden_when_disabled(self):
        bar = self._bar(False)
        HeaderBar.update_agent_terminal_button_visibility(bar)
        bar.view.agent_terminal_button.set_visible.assert_called_once_with(False)

    def test_shown_when_enabled(self):
        bar = self._bar(True)
        HeaderBar.update_agent_terminal_button_visibility(bar)
        bar.view.agent_terminal_button.set_visible.assert_called_once_with(True)


class SidebarPanelTest(unittest.TestCase):

    def test_toggle_removed_and_page_falls_back(self):
        update = _load_method(SIDEBAR_SRC, 'Sidebar', 'update_ai_panel_availability')
        workspace = mock.Mock()
        workspace.settings = FakeSettings(False)
        workspace.show_ai_agent = True
        sidebar = SimpleNamespace(workspace=workspace,
                                  view=mock.Mock())
        update(sidebar)
        sidebar.view.set_switch_option_visible.assert_called_once_with('ai_agent', False)
        workspace.set_show_symbols_or_document_structure.assert_called_once_with(False, True)

    def test_no_fallback_when_ai_page_not_active(self):
        update = _load_method(SIDEBAR_SRC, 'Sidebar', 'update_ai_panel_availability')
        workspace = mock.Mock()
        workspace.settings = FakeSettings(False)
        workspace.show_ai_agent = False
        sidebar = SimpleNamespace(workspace=workspace,
                                  view=mock.Mock())
        update(sidebar)
        sidebar.view.set_switch_option_visible.assert_called_once_with('ai_agent', False)
        workspace.set_show_symbols_or_document_structure.assert_not_called()


class WorkspaceGuardTest(unittest.TestCase):

    def test_set_show_ai_agent_is_refused_when_disabled(self):
        set_show = _load_method(WORKSPACE_SRC, 'Workspace', 'set_show_ai_agent',
                                {'is_ai_agent_enabled': is_ai_agent_enabled})
        workspace = mock.Mock()
        workspace.settings = FakeSettings(False)
        workspace.show_ai_agent = False
        set_show(workspace, True)
        self.assertFalse(workspace.show_ai_agent)
        workspace.add_change_code.assert_not_called()


class BuildLogAiButtonTest(unittest.TestCase):

    def test_ai_buttons_hidden_when_disabled(self):
        update = _load_method(BUILD_LOG_SRC, 'BuildLogPanelController',
                              'update_ai_availability',
                              {'is_ai_agent_enabled': is_ai_agent_enabled})
        controller = SimpleNamespace(
            build_log=SimpleNamespace(settings=FakeSettings(False)),
            view=SimpleNamespace(ai_fix_all_button=mock.Mock(),
                                 lists={'Error': SimpleNamespace(ai_fix_enabled=True),
                                        'Warning': SimpleNamespace(ai_fix_enabled=True)}),
            presenter=None)
        update(controller)
        controller.view.ai_fix_all_button.set_visible.assert_called_once_with(False)
        for lst in controller.view.lists.values():
            self.assertFalse(lst.ai_fix_enabled)

    def test_ai_buttons_shown_when_enabled(self):
        update = _load_method(BUILD_LOG_SRC, 'BuildLogPanelController',
                              'update_ai_availability',
                              {'is_ai_agent_enabled': is_ai_agent_enabled})
        controller = SimpleNamespace(
            build_log=SimpleNamespace(settings=FakeSettings(True)),
            view=SimpleNamespace(ai_fix_all_button=mock.Mock(),
                                 lists={'Error': SimpleNamespace(ai_fix_enabled=False)}),
            presenter=None)
        update(controller)
        controller.view.ai_fix_all_button.set_visible.assert_called_once_with(True)
        self.assertTrue(controller.view.lists['Error'].ai_fix_enabled)


class GitAiCommitButtonTest(unittest.TestCase):

    def _update(self, enabled):
        update = _load_method(GIT_SECTION_SRC, 'GitSection',
                              'update_ai_availability',
                              {'is_ai_agent_enabled': is_ai_agent_enabled})
        controller = SimpleNamespace(
            settings=FakeSettings(enabled),
            view=SimpleNamespace(button_ai_commit=mock.Mock()),
            _update_commit_sensitivity=mock.Mock())
        update(controller)
        return controller

    def test_hidden_when_disabled(self):
        controller = self._update(False)
        controller.view.button_ai_commit.set_visible.assert_called_once_with(False)
        controller._update_commit_sensitivity.assert_not_called()

    def test_shown_when_enabled(self):
        controller = self._update(True)
        controller.view.button_ai_commit.set_visible.assert_called_once_with(True)
        controller._update_commit_sensitivity.assert_called_once()


class FakeMenu:
    def __init__(self):
        self.items = []

    def remove_all(self):
        self.items = []

    def append_item(self, item):
        self.items.append(item)


class ContextMenuAiSectionTest(unittest.TestCase):

    def _section(self, enabled, has_selection):
        rebuild = _load_method(
            CONTEXT_MENU_SRC, 'ContextMenuView', 'rebuild_ai_section',
            {'is_ai_agent_enabled': lambda: enabled,
             '_action_item': lambda label, action: (label, action)})
        view = SimpleNamespace(ai_section=FakeMenu())
        rebuild(view, has_selection)
        return view.ai_section

    def test_empty_when_disabled(self):
        self.assertEqual(self._section(False, True).items, [])

    def test_two_items_when_enabled_with_selection(self):
        self.assertEqual(
            [action for _, action in self._section(True, True).items],
            ['win.ai-add-annotation', 'win.ai-send-selection'])

    def test_empty_without_selection(self):
        self.assertEqual(self._section(True, False).items, [])


class BlockSnapGateTest(unittest.TestCase):

    def _allowed(self, enabled, pdf_block_selection=True):
        fn = _load_method(PREVIEW_SRC, 'Preview', '_block_snap_allowed',
                          {'is_ai_agent_enabled': is_ai_agent_enabled})
        obj = SimpleNamespace(
            document=SimpleNamespace(settings=FakeSettings(
                enabled, pdf_block_selection)))
        return fn(obj)

    def test_block_snap_follows_switch(self):
        self.assertFalse(self._allowed(False))
        self.assertTrue(self._allowed(True))

    def test_block_snap_follows_preference(self):
        self.assertFalse(self._allowed(True, False))
        self.assertTrue(self._allowed(True, True))


class PreviewAiStateSyncTest(unittest.TestCase):

    def _sync(self, enabled):
        fn = _load_method(PREVIEW_SRC, 'Preview', '_sync_ai_dependent_state',
                          {'is_ai_agent_enabled': is_ai_agent_enabled})
        obj = SimpleNamespace(
            document=SimpleNamespace(settings=FakeSettings(enabled)),
            _block_request_id=5,
            clear_block_selection=mock.Mock(),
            set_area_select_mode=mock.Mock(),
            annotations=SimpleNamespace(on_ai_enabled_changed=mock.Mock()),
            controller=SimpleNamespace(update_cursor=mock.Mock()),
            view=SimpleNamespace(
                drawing_area=SimpleNamespace(queue_draw=mock.Mock())))
        fn(obj)
        return obj

    def test_disabled_invalidates_and_clears(self):
        obj = self._sync(False)
        self.assertEqual(obj._block_request_id, 6)
        obj.clear_block_selection.assert_called_once_with()
        obj.set_area_select_mode.assert_called_once_with(False)
        obj.annotations.on_ai_enabled_changed.assert_called_once_with()
        obj.controller.update_cursor.assert_called_once_with()

    def test_enabled_only_refreshes(self):
        obj = self._sync(True)
        self.assertEqual(obj._block_request_id, 5)
        obj.clear_block_selection.assert_not_called()
        obj.set_area_select_mode.assert_not_called()
        obj.annotations.on_ai_enabled_changed.assert_called_once_with()


class BlockSelectionSettingSyncTest(unittest.TestCase):

    def _sync(self, allowed):
        fn = _load_method(PREVIEW_SRC, 'Preview',
                          '_sync_block_selection_setting')
        obj = SimpleNamespace(
            _block_request_id=5,
            _block_snap_allowed=mock.Mock(return_value=allowed),
            clear_block_selection=mock.Mock(),
            view=SimpleNamespace(
                drawing_area=SimpleNamespace(queue_draw=mock.Mock())))
        fn(obj)
        return obj

    def test_disabled_preference_clears_and_invalidates(self):
        obj = self._sync(False)
        self.assertEqual(obj._block_request_id, 6)
        obj.clear_block_selection.assert_called_once_with()
        obj.view.drawing_area.queue_draw.assert_called_once_with()

    def test_enabled_preference_keeps_selection(self):
        obj = self._sync(True)
        self.assertEqual(obj._block_request_id, 5)
        obj.clear_block_selection.assert_not_called()
        obj.view.drawing_area.queue_draw.assert_not_called()


class FakeAnnotationModel:

    def __init__(self):
        self.annotations = [{'id': 1, 'number': 1}]

    def get_all(self):
        return self.annotations

    def get_line_range(self, annotation):
        return (3, 4)

    def get_number(self, annotation):
        return annotation['number']


class GutterAnnotationMapTest(unittest.TestCase):

    def _rebuild(self, enabled):
        fn = _load_method(GUTTER_SRC, 'Gutter', '_rebuild_annotation_lines',
                          {'is_ai_agent_enabled': is_ai_agent_enabled})
        model = FakeAnnotationModel()
        obj = SimpleNamespace(
            document=SimpleNamespace(
                ai_annotations=model,
                code_folding=SimpleNamespace(folding_regions={})),
            settings=FakeSettings(enabled),
            _annotations_by_line=None)
        fn(obj)
        return obj, model

    def test_map_empty_and_data_kept_when_disabled(self):
        obj, model = self._rebuild(False)
        self.assertEqual(obj._annotations_by_line, {})
        self.assertEqual(model.annotations, [{'id': 1, 'number': 1}])

    def test_map_restored_when_enabled(self):
        obj, _model = self._rebuild(True)
        self.assertIn(2, obj._annotations_by_line)


class ShortcutFakeSettings(FakeSettings):

    def __init__(self, enabled, shortcuts):
        FakeSettings.__init__(self, enabled)
        self.shortcuts = shortcuts

    def get_value(self, section, key):
        # 与 Settings.get_value 一致：item 为 None 时返回整个分组。
        if section == 'keyboard_shortcuts':
            return self.shortcuts
        return FakeSettings.get_value(self, section, key)


class AiShortcutAccelTest(unittest.TestCase):

    SHORTCUTS = {'ai_add_annotation': '<Control><Alt>a',
                 'ai_send_selection': '<Control><Alt>Return',
                 'save': '<Control>s'}
    MAPPING = {'ai_add_annotation': 'win.ai-add-annotation',
               'ai_send_selection': 'win.ai-send-selection',
               'save': 'win.save'}

    def _load(self, enabled):
        from setzer.keyboard_shortcuts.shortcut_accels import (
            action_accelerators)
        fn = _load_method(
            SHORTCUT_ACCELS_SRC, 'ShortcutAccels', 'load_shortcuts',
            {'SETTINGS_KEY_TO_ACTION': self.MAPPING,
             'ACTION_ALIASES': {},
             'action_accelerators': action_accelerators,
             'FIXED_ACCELS': {}})
        obj = SimpleNamespace(
            settings=ShortcutFakeSettings(enabled, self.SHORTCUTS),
            app=mock.Mock())
        fn(obj)
        return obj

    def test_ai_accels_stay_bound_when_disabled(self):
        '''AI 关闭时不再解绑这两个 accel。

        解绑/重绑会让 GTK 在切换那一刻重建整窗快捷键分派（16000+ 控件实测约
        2 秒），所以改成始终注册、靠动作的 enabled 状态挡住行为。回归防护：
        这里断言关闭状态下依旧是 settings 里的绑定值。
        '''
        obj = self._load(False)
        obj.app.set_accels_for_action.assert_any_call(
            'win.ai-add-annotation', ['<Control><Alt>a'])
        obj.app.set_accels_for_action.assert_any_call(
            'win.ai-send-selection', ['<Control><Alt>Return'])
        obj.app.set_accels_for_action.assert_any_call('win.save', ['<Control>s'])

    def test_ai_accels_restored_when_enabled(self):
        obj = self._load(True)
        obj.app.set_accels_for_action.assert_any_call(
            'win.ai-add-annotation', ['<Control><Alt>a'])
        obj.app.set_accels_for_action.assert_any_call(
            'win.ai-send-selection', ['<Control><Alt>Return'])


class AiShortcutGroupTest(unittest.TestCase):

    def _visible(self, enabled):
        fn = _load_function(PAGE_SHORTCUTS_SRC, '_ai_group_visible',
                            {'is_ai_agent_enabled': is_ai_agent_enabled})
        return fn(FakeSettings(enabled))

    def test_group_hidden_only_when_disabled(self):
        self.assertFalse(self._visible(False))
        self.assertTrue(self._visible(True))


class SourceAiActionsTest(unittest.TestCase):

    def test_sync_follows_switch(self):
        fn = _load_method(ACTIONS_SRC, 'Actions', '_sync_ai_actions')
        obj = SimpleNamespace(actions={
            'ai-add-annotation': mock.Mock(),
            'ai-send-selection': mock.Mock()})
        fn(obj, False)
        obj.actions['ai-add-annotation'].set_enabled.assert_called_once_with(False)
        obj.actions['ai-send-selection'].set_enabled.assert_called_once_with(False)
        obj = SimpleNamespace(actions={
            'ai-add-annotation': mock.Mock(),
            'ai-send-selection': mock.Mock()})
        fn(obj, True)
        obj.actions['ai-add-annotation'].set_enabled.assert_called_once_with(True)

    def test_settings_change_refreshes_actions(self):
        fn = _load_method(ACTIONS_SRC, 'Actions', 'on_recent_setting_changed')
        obj = SimpleNamespace(
            settings=FakeSettings(False),
            actions={'toggle-recent-documents': mock.Mock()},
            update_actions=mock.Mock())
        fn(obj, None, ('preferences', 'ai_fix_enabled', False))
        obj.update_actions.assert_called_once_with()
        obj.actions['toggle-recent-documents'].set_state.assert_not_called()


if __name__ == '__main__':
    unittest.main()
