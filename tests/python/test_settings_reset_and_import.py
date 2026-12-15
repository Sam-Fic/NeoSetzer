#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''设置重置的深拷贝语义与导入校验。

覆盖报告里的两类问题：
1. 首次启动 data 直接别名 defaults、重置使用浅拷贝，导致「恢复默认」失效；
2. 导入只检查键名，非法枚举 / 类型 / 范围 / 列表结构被静默接受。
'''

import tempfile
import unittest
from unittest.mock import patch

from tests.python import conftest_stub  # noqa: F401  无 GTK 环境时提供 Gtk/Pango 桩

from setzer.helpers import file_io
from setzer.settings.settings import Settings


class TestSettingsResetIsolation(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.settings = Settings(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_fresh_settings_are_not_aliased_to_defaults(self):
        self.assertIsNot(self.settings.data, self.settings.defaults)
        self.assertIsNot(self.settings.data['preferences'],
                         self.settings.defaults['preferences'])

        self.settings.set_value('preferences', 'tab_width', 8)
        self.assertEqual(self.settings.defaults['preferences']['tab_width'], 4)

        self.settings.reset_preferences()
        self.assertEqual(self.settings.get_value('preferences', 'tab_width'), 4)

    def test_reset_deep_copies_nested_lists(self):
        default_tools = self.settings.defaults['preferences']['ai_fix_tools']
        tools = self.settings.get_value('preferences', 'ai_fix_tools')
        tools.append({'name': 'my-custom-tool'})
        self.settings.set_value('preferences', 'ai_fix_tools', tools)
        self.settings.reset_preferences()

        # 模拟重置后用户添加自定义工具：只应改到 data，不能污染 defaults。
        self.settings.get_value('preferences', 'ai_fix_tools').append(
            {'name': 'after-reset'})
        names = [tool.get('name') for tool in default_tools]
        self.assertNotIn('my-custom-tool', names)
        self.assertNotIn('after-reset', names)

    def test_reset_deep_copies_annotation_presets(self):
        presets = self.settings.defaults['preferences']['ai_annotation_presets']
        self.settings.reset_preferences()
        self.settings.get_value('preferences', 'ai_annotation_presets').append(
            {'name': 'Custom', 'instruction': 'Do something'})
        self.assertNotIn(
            'Custom', [preset.get('name') for preset in presets])


class TestImportedValueValidation(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.settings = Settings(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def assertValid(self, key, value):
        self.assertTrue(
            self.settings.is_valid_imported_value('preferences', key, value),
            msg='{!r} = {!r} should be accepted'.format(key, value))

    def assertInvalid(self, key, value):
        self.assertFalse(
            self.settings.is_valid_imported_value('preferences', key, value),
            msg='{!r} = {!r} should be rejected'.format(key, value))

    def test_unknown_keys_are_rejected(self):
        self.assertFalse(
            self.settings.is_valid_imported_value(
                'preferences', 'not_a_real_setting', 1))
        self.assertFalse(
            self.settings.is_valid_imported_value(
                'keyboard_shortcuts', 'not_a_real_action', '<Control>q'))

    def test_enum_values_are_checked(self):
        self.assertValid('preview_zoom', 'manual')
        self.assertInvalid('preview_zoom', 'zoom_forever')
        self.assertValid('default_line_ending', '\r\n')
        self.assertInvalid('default_line_ending', '\n\r')
        self.assertValid('app_theme_mode', 'dark')
        self.assertInvalid('app_theme_mode', 'sepia')
        self.assertValid('latex_interpreter', 'lualatex')
        self.assertInvalid('latex_interpreter', 'pdflatex --shell-escape')

    def test_scalar_types_are_checked(self):
        self.assertValid('tab_width', 8)
        self.assertInvalid('tab_width', '8')
        self.assertInvalid('tab_width', True)
        self.assertValid('math_hover_preview', False)
        self.assertInvalid('math_hover_preview', 'yes')
        self.assertValid('font_string', 'Monospace 12')
        self.assertInvalid('font_string', ['Monospace 12'])

    def test_number_ranges_are_checked(self):
        self.assertValid('tab_width', 1)
        self.assertValid('tab_width', 8)
        self.assertInvalid('tab_width', 0)
        self.assertInvalid('tab_width', 99)
        self.assertValid('auto_build_delay', 2.5)
        self.assertInvalid('auto_build_delay', -1)
        self.assertValid('tikz_preview_delay', 0.3)
        self.assertInvalid('tikz_preview_delay', 0.0)

    def test_list_structure_is_checked(self):
        self.assertValid('ai_fix_trusted_dirs', ['/tmp/project'])
        self.assertValid('ai_fix_trusted_dirs', [
            '/tmp/legacy-project',
            {'path': '/tmp/project', 'recursive': False},
            {'path': '/tmp/tree', 'recursive': True},
        ])
        self.assertInvalid('ai_fix_trusted_dirs', [{'recursive': True}])
        self.assertInvalid('ai_fix_trusted_dirs', [{'path': ''}])
        self.assertInvalid('ai_fix_trusted_dirs', [
            {'path': '/tmp/project', 'recursive': 'yes'}])
        self.assertInvalid('ai_fix_trusted_dirs', [
            {'path': '/tmp/project', 'unexpected': True}])
        self.assertInvalid('ai_fix_trusted_dirs', [''])
        self.assertInvalid('ai_fix_trusted_dirs', [42])
        self.assertInvalid('ai_fix_trusted_dirs', 'not-a-list')
        for key in ('ai_fix_annotation_trusted_dirs',
                    'ai_fix_git_trusted_dirs', 'git_trusted_repos'):
            with self.subTest(key=key):
                self.assertValid(key, [
                    '/tmp/legacy', {'path': '/tmp/repo', 'recursive': True}])
                self.assertInvalid(key, [{'path': '/tmp', 'recursive': 1}])

        valid_tools = [{
            'name': 'my-tool',
            'executable': 'my-tool',
            'headed_template': ['my-tool', '{prompt}'],
            'message_template': [],
            'builtin': False,
        }]
        self.assertValid('ai_fix_tools', valid_tools)
        self.assertInvalid('ai_fix_tools', ['my-tool'])
        self.assertInvalid('ai_fix_tools', [{'name': '', 'executable': 'x'}])
        self.assertInvalid('ai_fix_tools', [{
            'name': 'my-tool', 'headed_template': 'my-tool {prompt}'}])

        self.assertValid('ai_annotation_presets', [
            {'name': 'Explain', 'instruction': 'Explain this.'}])
        self.assertInvalid('ai_annotation_presets', [
            {'name': 'Explain', 'instruction': ['Explain this.']}])

    def test_shortcuts_must_be_strings(self):
        self.assertTrue(
            self.settings.is_valid_imported_value(
                'keyboard_shortcuts', 'save', '<Control>s'))
        self.assertTrue(
            self.settings.is_valid_imported_value(
                'keyboard_shortcuts', 'save', ''))
        self.assertFalse(
            self.settings.is_valid_imported_value(
                'keyboard_shortcuts', 'save', 42))


class TestEncodingDetectionFallback(unittest.TestCase):

    def test_final_fallback_is_configurable(self):
        raw = b'\xff\x00\xfe\x00'
        with patch.object(file_io, '_try_chardet', return_value=None), \
                patch.object(file_io, '_detect_by_script', return_value=None), \
                patch.object(file_io, '_locale_fallback', return_value=None):
            encoding, has_bom = file_io.detect_encoding(
                raw, fallback='iso-8859-1')
        self.assertEqual(encoding, 'iso-8859-1')
        self.assertFalse(has_bom)

    def test_invalid_fallback_codec_uses_utf8(self):
        raw = b'\x80\x81'
        with patch.object(file_io, '_try_chardet', return_value=None), \
                patch.object(file_io, '_detect_by_script', return_value=None), \
                patch.object(file_io, '_locale_fallback', return_value=None):
            encoding, _has_bom = file_io.detect_encoding(
                raw, fallback='not-a-codec')
        self.assertEqual(encoding, 'utf-8')


if __name__ == '__main__':
    unittest.main()
