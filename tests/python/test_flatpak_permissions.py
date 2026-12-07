#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Guard the Flatpak file-access policy.

The default used to be ``--filesystem=host``. It was replaced by the three
XDG folders plus the read-only TeX/Templates paths, with arbitrary projects
opened through the folder picker. These assertions keep that policy from
silently regressing while the manifest is edited for unrelated reasons.
'''

import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'io.github.sam_fic.NeoSetzer.json'


class FlatpakFilesystemTest(unittest.TestCase):

    def setUp(self):
        self.finish_args = json.loads(
            MANIFEST.read_text(encoding='utf-8'))['finish-args']

    def test_host_filesystem_is_not_granted(self):
        self.assertNotIn('--filesystem=host', self.finish_args)

    def test_common_xdg_folders_are_writable(self):
        for value in ('xdg-documents', 'xdg-download', 'xdg-desktop'):
            self.assertIn('--filesystem=' + value, self.finish_args)

    def test_texmf_and_templates_are_read_only(self):
        self.assertIn('--filesystem=~/texmf:ro', self.finish_args)
        self.assertIn('--filesystem=xdg-templates:ro', self.finish_args)

    def test_in_app_override_hint_targets_the_manifest_id(self):
        # 首次引导里的可复制命令必须指向本 manifest 的 app id，改 id 时
        # 不能只改 manifest。命令按目录放行，默认不把整个 host 交给沙盒。
        app_id = json.loads(
            MANIFEST.read_text(encoding='utf-8'))['id']
        tutorial = (ROOT / 'setzer/dialogs/first_run_tutorial/first_run_tutorial.py'
                    ).read_text(encoding='utf-8')
        self.assertIn('--filesystem=/path/to/folder ', tutorial)
        self.assertIn('sandbox.app_id()', tutorial)
        self.assertNotIn('--filesystem=host ', tutorial)
        sandbox = (ROOT / 'setzer/helpers/sandbox.py').read_text(encoding='utf-8')
        self.assertIn("APP_ID = '{}'".format(app_id), sandbox)


if __name__ == '__main__':
    unittest.main()