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

    def test_build_lists_environment(self):
        with _patch_gui(), \
                mock.patch.object(debug_info, '_package', return_value='Flatpak'), \
                mock.patch.object(debug_info, '_session', return_value='wayland (GNOME)'), \
                mock.patch.object(debug_info, '_locale', return_value='zh_CN.UTF-8'), \
                mock.patch.object(debug_info.os.path, 'expanduser',
                                  return_value='/srv/user'), \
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
        self.assertTrue(any(line.startswith('Arch: ') for line in lines))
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

    def test_log_path_is_tildified(self):
        # 这段文本会粘进 issue：家目录里的用户名不能泄露出去。
        with _patch_gui(), \
                mock.patch.object(debug_info, '_package', return_value='native'), \
                mock.patch.object(debug_info, '_session', return_value=None), \
                mock.patch.object(debug_info, '_locale', return_value=None), \
                mock.patch.object(debug_info.os.path, 'expanduser',
                                  return_value='/home/u'), \
                mock.patch.object(app_log, 'get_active_log_path',
                                  return_value='/home/u/.cache/neosetzer/neosetzer.log'):
            text = debug_info.build()

        self.assertIn('Log: ~/.cache/neosetzer/neosetzer.log', text)
        self.assertNotIn('/home/u', text)

    def test_tildify_leaves_foreign_paths_alone(self):
        with mock.patch.object(debug_info.os.path, 'expanduser',
                               return_value='/home/u'):
            self.assertEqual(debug_info._tildify('/home/u'), '~')
            self.assertEqual(debug_info._tildify('/opt/neosetzer/app.log'),
                             '/opt/neosetzer/app.log')
            # 不能把 /home/usr2 误当成 /home/u 的家目录。
            self.assertEqual(debug_info._tildify('/home/usr2/x.log'),
                             '/home/usr2/x.log')

    def test_module_version_survives_broken_library(self):
        # typelib 能找到、dylib 不在时，取版本号抛的是 GLib.GError（issue #17）。
        # 诊断信息必须降级成 unknown，而不是把启动流程带走。
        broken = mock.Mock()
        broken.get_major_version.side_effect = RuntimeError(
            'gi-invoke-error-quark: Could not locate '
            'gtk_source_get_major_version (1)')
        self.assertEqual(debug_info._module_version(broken), 'unknown')

    def test_gui_versions_probes_namespaces_independently(self):
        def fake(namespace, api_version):
            return {'Gtk': '4.20.3', 'Adw': '1.8.0'}.get(namespace, 'unknown')

        with mock.patch.object(debug_info, '_namespace_version',
                               side_effect=fake):
            versions = debug_info._gui_versions()

        self.assertEqual(versions['gtk'], '4.20.3')
        self.assertEqual(versions['libadwaita'], '1.8.0')
        self.assertEqual(versions['gtksourceview'], 'unknown')


if __name__ == '__main__':
    unittest.main()
