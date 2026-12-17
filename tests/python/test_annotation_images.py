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

'''annotation_images 存储/校验模块单测（gi-free）。'''

import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from setzer.ai_fix import annotation_images as ai


class NormalizeImagesTest(unittest.TestCase):

    def test_filters_invalid_and_fills_defaults(self):
        result = ai.normalize_images([
            'not-a-dict',
            {'path': ''},
            {'path': '/tmp/a.png'},
            {'path': '/tmp/b.png', 'kind': 'weird', 'name': 'b.png'},
        ])
        self.assertEqual(result, [
            {'path': '/tmp/a.png', 'kind': 'file', 'name': 'a.png'},
            {'path': '/tmp/b.png', 'kind': 'file', 'name': 'b.png'},
        ])

    def test_caps_at_max_images(self):
        items = [{'path': '/tmp/%d.png' % index} for index in range(6)]
        self.assertEqual(len(ai.normalize_images(items)), ai.MAX_IMAGES)

    def test_none_returns_empty_list(self):
        self.assertEqual(ai.normalize_images(None), [])


class StorageTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = os.path.join(self.tmp.name, 'images')

    def test_save_file_copies_into_storage_dir(self):
        source = os.path.join(self.tmp.name, 'figure.png')
        with open(source, 'wb') as handle:
            handle.write(b'png-bytes')
        saved = ai.save_file(source, kind='file', base_dir=self.base)
        self.assertIsNotNone(saved)
        self.assertEqual(saved['kind'], 'file')
        self.assertEqual(saved['name'], 'figure.png')
        self.assertTrue(saved['path'].startswith(self.base))
        self.assertTrue(os.path.isfile(saved['path']))
        with open(saved['path'], 'rb') as handle:
            self.assertEqual(handle.read(), b'png-bytes')

    def test_save_file_rejects_bad_extension_and_missing(self):
        text = os.path.join(self.tmp.name, 'notes.txt')
        with open(text, 'w', encoding='utf-8') as handle:
            handle.write('x')
        self.assertIsNone(ai.save_file(text, base_dir=self.base))
        self.assertIsNone(ai.save_file(
            os.path.join(self.tmp.name, 'missing.png'), base_dir=self.base))

    def test_save_png_bytes_writes_file(self):
        saved = ai.save_png_bytes(
            b'\x89PNG', kind='pdf-region', name='page-1-region.png',
            base_dir=self.base)
        self.assertIsNotNone(saved)
        self.assertEqual(saved['kind'], 'pdf-region')
        self.assertEqual(saved['name'], 'page-1-region.png')
        self.assertTrue(saved['path'].endswith('.png'))
        self.assertTrue(os.path.isfile(saved['path']))

    def test_save_png_bytes_rejects_empty(self):
        self.assertIsNone(ai.save_png_bytes(b'', base_dir=self.base))

    def test_missing_images_lists_only_nonexistent_paths(self):
        existing = os.path.join(self.tmp.name, 'ok.png')
        with open(existing, 'wb') as handle:
            handle.write(b'x')
        missing = os.path.join(self.tmp.name, 'gone.png')
        self.assertEqual(
            ai.missing_images([
                {'path': existing}, {'path': missing}, 'skip']),
            [missing])


if __name__ == '__main__':
    unittest.main()
