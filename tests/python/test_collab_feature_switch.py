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

'''实时协作总开关（collab_enabled）关闭时入口消失的回归测试。'''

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

from setzer.collab.availability import is_collab_enabled

SIDEBAR_SRC = os.path.join(REPO, 'setzer', 'workspace', 'sidebar', 'sidebar.py')
WORKSPACE_SRC = os.path.join(REPO, 'setzer', 'workspace', 'workspace.py')
PRESENTER_SRC = os.path.join(REPO, 'setzer', 'workspace', 'workspace_presenter.py')
SETTINGS_SRC = os.path.join(REPO, 'setzer', 'settings', 'settings.py')


class FakeSettings:
    def __init__(self, enabled):
        self.enabled = enabled

    def get_value(self, section, key):
        if key == 'collab_enabled':
            return self.enabled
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


class CollabAvailabilityTest(unittest.TestCase):

    def test_follows_switch_and_defaults_disabled_when_missing(self):
        self.assertTrue(is_collab_enabled(FakeSettings(True)))
        self.assertFalse(is_collab_enabled(FakeSettings(False)))
        self.assertFalse(is_collab_enabled(SimpleNamespace(
            get_value=lambda *a: None)))

    def test_unavailable_settings_defaults_to_disabled(self):
        with mock.patch('setzer.app.service_locator.ServiceLocator.get_settings',
                        side_effect=RuntimeError('not initialized')):
            self.assertFalse(is_collab_enabled())


class SidebarCollabPanelTest(unittest.TestCase):

    def test_toggle_removed_and_page_falls_back(self):
        update = _load_method(SIDEBAR_SRC, 'Sidebar',
                              'update_collab_panel_availability')
        workspace = mock.Mock()
        workspace.settings = FakeSettings(False)
        workspace.show_collab = True
        sidebar = SimpleNamespace(workspace=workspace, view=mock.Mock())
        update(sidebar)
        sidebar.view.set_switch_option_visible.assert_called_once_with(
            'collaboration', False)
        workspace.set_show_symbols_or_document_structure.assert_called_once_with(
            False, True)

    def test_toggle_shown_when_enabled(self):
        update = _load_method(SIDEBAR_SRC, 'Sidebar',
                              'update_collab_panel_availability')
        workspace = mock.Mock()
        workspace.settings = FakeSettings(True)
        workspace.show_collab = False
        sidebar = SimpleNamespace(workspace=workspace, view=mock.Mock())
        update(sidebar)
        sidebar.view.set_switch_option_visible.assert_called_once_with(
            'collaboration', True)
        workspace.set_show_symbols_or_document_structure.assert_not_called()


class WorkspaceGuardTest(unittest.TestCase):

    def test_set_show_collab_refused_when_disabled(self):
        fn = _load_method(WORKSPACE_SRC, 'Workspace', 'set_show_collab',
                          {'is_collab_enabled': is_collab_enabled})
        workspace = mock.Mock()
        workspace.settings = FakeSettings(False)
        workspace.show_collab = False
        fn(workspace, True)
        self.assertFalse(workspace.show_collab)
        workspace.add_change_code.assert_not_called()

    def test_start_session_refused_when_disabled(self):
        fn = _load_method(WORKSPACE_SRC, 'Workspace', 'start_collab_session',
                          {'is_collab_enabled': is_collab_enabled})
        workspace = SimpleNamespace(settings=FakeSettings(False),
                                    _collab_session=None)
        self.assertIsNone(fn(workspace, '/tmp'))
        self.assertIsNone(workspace._collab_session)

    def test_open_share_dialog_refused_when_disabled(self):
        fn = _load_method(WORKSPACE_SRC, 'Workspace', 'open_collab_share_dialog',
                          {'is_collab_enabled': is_collab_enabled})
        controller = mock.Mock()
        workspace = SimpleNamespace(
            settings=FakeSettings(False),
            headerbar=SimpleNamespace(collab_controller=controller))
        fn(workspace)
        controller.open_dialog.assert_not_called()


class PresenterCleanupTest(unittest.TestCase):

    def test_disabling_stops_session_and_closes_discuss_window(self):
        fn = _load_method(PRESENTER_SRC, 'WorkspacePresenter',
                          'on_settings_changed',
                          {'is_collab_enabled': is_collab_enabled,
                           'is_ai_agent_enabled': lambda *a: True})
        settings = FakeSettings(False)
        workspace = mock.Mock()
        workspace.show_collab = True
        presenter = SimpleNamespace(workspace=workspace, settings=settings)
        fn(presenter, settings, ('preferences', 'collab_enabled', False))
        workspace.stop_collab_session.assert_called_once_with()
        workspace.close_collab_discuss_window.assert_called_once_with()
        workspace.set_show_symbols_or_document_structure.assert_called_once_with(
            False, True)


class SettingsMigrationTest(unittest.TestCase):

    def _migrate(self, saved):
        fn = _load_method(SETTINGS_SRC, 'Settings', '_migrate_collab_enabled')
        obj = SimpleNamespace(data={'preferences': saved},
                              pickle=mock.Mock())
        fn(obj)
        return obj

    def test_old_header_switch_true_enables_feature(self):
        obj = self._migrate({'show_collab_share_button': True})
        prefs = obj.data['preferences']
        self.assertIs(prefs['collab_enabled'], True)
        self.assertNotIn('show_collab_share_button', prefs)
        obj.pickle.assert_called_once_with()

    def test_old_header_switch_false_disables_feature(self):
        obj = self._migrate({'show_collab_share_button': False})
        prefs = obj.data['preferences']
        self.assertIs(prefs['collab_enabled'], False)
        self.assertNotIn('show_collab_share_button', prefs)

    def test_existing_new_key_is_not_overwritten(self):
        obj = self._migrate({'show_collab_share_button': False,
                             'collab_enabled': True})
        self.assertIs(obj.data['preferences']['collab_enabled'], True)


class CommandPaletteVisibilityTest(unittest.TestCase):

    def _catalog(self, enabled):
        from setzer.command_palette.catalog import (
            COMMANDS, CommandCatalog)
        command = next(c for c in COMMANDS if c.identifier == 'collab-panel')
        action = SimpleNamespace(enabled=True,
                                 get_enabled=lambda: True,
                                 activate=lambda _p: None)
        actions = SimpleNamespace(actions={command.action_name: action},
                                  settings=FakeSettings(enabled))
        return CommandCatalog(actions, (command,)), command

    def test_hidden_when_disabled(self):
        catalog, _command = self._catalog(False)
        self.assertEqual(catalog.available(), [])
        self.assertEqual(catalog.search_groups('collaboration'), ())

    def test_listed_when_enabled(self):
        catalog, command = self._catalog(True)
        self.assertEqual(catalog.available(), [command])
        self.assertEqual(catalog.search('collaboration'), [command])


class ActionsAndMenuSourceTest(unittest.TestCase):

    def test_collab_actions_are_gated(self):
        with open(os.path.join(REPO, 'setzer', 'workspace', 'actions',
                               'actions.py'), encoding='utf-8') as handle:
            source = handle.read()
        self.assertIn("'share-project'].set_enabled(\n", source)
        self.assertIn("is_collab_enabled(self.settings))", source)
        self.assertIn("'toggle-collab-panel': is_collab_enabled(self.settings)",
                      source)

    def test_menu_item_hidden_when_action_disabled(self):
        with open(os.path.join(REPO, 'setzer', 'popovers', 'hamburger_menu',
                               'hamburger_menu.py'), encoding='utf-8') as handle:
            source = handle.read()
        self.assertIn("'Share Project…'", source)
        self.assertIn("'hidden-when'", source)


class CollabAutoStartTest(unittest.TestCase):
    '''collab_auto_start：启动时自动开始共享。'''

    def _load(self):
        return _load_method(WORKSPACE_SRC, 'Workspace', 'auto_start_collab_session',
                            {'is_collab_enabled': is_collab_enabled, 'os': os})

    def _make(self, enabled=True, auto_start=True, doc=None):
        settings = SimpleNamespace(get_value=lambda section, key: {
            'collab_enabled': enabled,
            'collab_auto_start': auto_start,
        }.get(key))
        started = mock.Mock(return_value='session')
        controller = mock.Mock()
        workspace = SimpleNamespace(
            settings=settings,
            _collab_session=None,
            get_active_document=lambda: doc,
            start_collab_session=started,
            headerbar=SimpleNamespace(collab_controller=controller))
        return workspace, started, controller

    def test_default_is_off(self):
        from setzer.settings.settings import Settings
        s = Settings.__new__(Settings)
        s.defaults = {}
        s.set_defaults()
        self.assertIs(s.defaults['preferences']['collab_auto_start'], False)

    def test_requires_master_switch(self):
        workspace, started, controller = self._make(
            enabled=False, doc=SimpleNamespace(get_filename=lambda: '/tmp/a.tex'))
        self.assertIsNone(self._load()(workspace))
        started.assert_not_called()
        controller.update_visibility.assert_not_called()

    def test_requires_preference(self):
        workspace, started, _ = self._make(
            auto_start=False, doc=SimpleNamespace(get_filename=lambda: '/tmp/a.tex'))
        self.assertIsNone(self._load()(workspace))
        started.assert_not_called()

    def test_skips_unsaved_document(self):
        workspace, started, _ = self._make(doc=None)
        self.assertIsNone(self._load()(workspace))
        started.assert_not_called()

    def test_starts_once_and_refreshes_header(self):
        workspace, started, controller = self._make(
            doc=SimpleNamespace(get_filename=lambda: '/tmp/a.tex'))
        fn = self._load()
        self.assertEqual(fn(workspace), 'session')
        started.assert_called_once_with('/tmp')
        controller.update_visibility.assert_called_once_with()
        # 第二次调用（例如文档切换）不再重复拉起。
        self.assertIsNone(fn(workspace))
        started.assert_called_once_with('/tmp')

    def test_controller_and_page_wire_the_setting(self):
        controller_src = os.path.join(REPO, 'setzer', 'workspace',
                                      'workspace_controller.py')
        with open(controller_src, encoding='utf-8') as handle:
            self.assertIn('self.workspace.auto_start_collab_session()',
                          handle.read())
        page_src = os.path.join(REPO, 'setzer', 'dialogs', 'preferences',
                                'pages', 'page_appearance.py')
        with open(page_src, encoding='utf-8') as handle:
            source = handle.read()
        self.assertIn('option_collab_auto_start', source)
        self.assertIn("'collab_auto_start'", source)


if __name__ == '__main__':
    unittest.main()
