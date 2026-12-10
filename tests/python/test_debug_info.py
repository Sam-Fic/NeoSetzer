#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''debug_info：关于对话框与日志头共用的环境信息格式（不构造 GTK）。'''

import unittest
from unittest import mock

from setzer.helpers import app_log, debug_info


def _patch_gui(gtk='4.20.3', libadwaita='1.8.0',
               gtksourceview='5.16.0', pygobject='3.54.1'):
    return mock.patch.object(debug_info, '_gui_versions', return_value={
        'gtk': gtk,
        'libadwaita': libadwaita,
        'gtksourceview': gtksourceview,
        'pygobject': pygobject,
    })


class TestDebugInfo(unittest.TestCase):

    def test_lazy_library_resolution_failure_is_nonfatal(self):
        module = mock.Mock()
        module.get_major_version.side_effect = RuntimeError('missing shared library')
        self.assertEqual(debug_info._module_version(module), 'unknown')

    def test_gui_import_failure_is_nonfatal(self):
        gi = mock.Mock()
        gi.require_version.side_effect = RuntimeError('typelib load failed')
        with mock.patch.dict('sys.modules', {'gi': gi}):
            versions = debug_info._gui_versions()
        self.assertTrue(all(value == 'unknown' for value in versions.values()))

    def test_build_lists_environment(self):
        with _patch_gui(), \
                mock.patch.object(debug_info, '_package', return_value='Flatpak'), \
                mock.patch.object(debug_info, '_session', return_value='wayland (GNOME)'), \
                mock.patch.object(debug_info, '_locale', return_value='zh_CN.UTF-8'), \
                mock.patch.object(app_log, 'get_active_log_path',
                                  return_value='/home/u/.cache/neosetzer/neosetzer.log'):
            text = debug_info.build('92')

        lines = text.splitlines()
        self.assertEqual(lines[0], 'NeoSetzer version: 92')
        self.assertIn('GTK: 4.20.3', lines)
        self.assertIn('libadwaita: 1.8.0', lines)
        self.assertIn('GtkSourceView: 5.16.0', lines)
        self.assertIn('PyGObject: 3.54.1', lines)
        self.assertIn('Package: Flatpak', lines)
        self.assertIn('Session: wayland (GNOME)', lines)
        self.assertIn('Locale: zh_CN.UTF-8', lines)
        self.assertIn('Log: /home/u/.cache/neosetzer/neosetzer.log', lines)
        self.assertTrue(any(line.startswith('OS: ') for line in lines))
        self.assertTrue(any(line.startswith('Python: ') for line in lines))

    def test_optional_fields_and_unknown_version(self):
        with _patch_gui(), \
                mock.patch.object(debug_info, '_package', return_value='native'), \
                mock.patch.object(debug_info, '_session', return_value=None), \
                mock.patch.object(debug_info, '_locale', return_value=None), \
                mock.patch.object(app_log, 'get_active_log_path', return_value=None):
            text = debug_info.build()

        self.assertIn('NeoSetzer version: unknown', text)
        self.assertNotIn('Session:', text)
        self.assertNotIn('Locale:', text)
        self.assertNotIn('Log:', text)


if __name__ == '__main__':
    unittest.main()
