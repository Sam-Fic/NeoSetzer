#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''The setting for where the build log opens reaches the placement.'''

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from setzer.settings.settings import Settings, _IMPORT_ENUM_VALUES
from setzer.workspace.build_log.build_log_placement import BuildLogPlacement


class BuildLogPositionTest(unittest.TestCase):

    def placement(self, position, preview_visible=True):
        placement = BuildLogPlacement.__new__(BuildLogPlacement)
        placement.main_window = SimpleNamespace(
            mode_stack=SimpleNamespace(
                get_visible_child_name=lambda: 'documents'),
            preview_split=SimpleNamespace(
                get_show_sidebar=lambda: preview_visible))
        placement._schedule_refresh = mock.Mock()
        self.workspace = SimpleNamespace(
            is_preview_presentation=lambda: False,
            is_preview_popped_out=lambda: False,
            get_root_or_active_buildable_document=lambda: object(),
            settings=SimpleNamespace(get_value=lambda section, item: {
                'build_log_position': position}[item]))
        return placement

    def kind(self, position, **kwargs):
        placement = self.placement(position, **kwargs)
        return placement._choose_host_kind(self.workspace)

    def test_automatic_follows_the_preview(self):
        self.assertEqual(self.kind('automatic'), 'preview')
        self.assertEqual(self.kind('automatic', preview_visible=False), 'editor')

    def test_editor_ignores_the_preview(self):
        self.assertEqual(self.kind('editor'), 'editor')

    def test_open_log_moves_when_the_setting_changes(self):
        placement = self.placement('editor')
        for item, moves in (('build_log_position', True),
                            (None, True),  # all settings reset or imported
                            ('autoshow_build_log', False)):
            placement._schedule_refresh.reset_mock()
            placement._on_settings_changed(None, ('preferences', item, None))
            self.assertEqual(placement._schedule_refresh.called, moves, item)

    def test_default_keeps_the_old_behavior(self):
        settings = Settings.__new__(Settings)
        settings.defaults = {}
        settings.set_defaults()
        value = settings.defaults['preferences']['build_log_position']
        self.assertEqual(value, 'automatic')
        self.assertIn(value, _IMPORT_ENUM_VALUES['build_log_position'])


if __name__ == '__main__':
    unittest.main()
