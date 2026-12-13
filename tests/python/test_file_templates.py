#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Tests for user-directory file templates (#279).'''

import json
import os
import stat
import tempfile
import unittest

from setzer.dialogs.document_wizard.file_templates import (
    FileTemplateError,
    MAX_TEMPLATE_BYTES,
    copy_file_template,
    list_file_templates,
    migrate_legacy_template_store,
    read_file_template,
    save_file_template,
)


class TestFileTemplates(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.templates_dir = os.path.join(self.tempdir.name, 'Templates')
        self.destination_dir = os.path.join(self.tempdir.name, 'documents')
        os.mkdir(self.templates_dir)
        os.mkdir(self.destination_dir)

    def tearDown(self):
        self.tempdir.cleanup()

    def write_template(self, name, content=b''):
        path = os.path.join(self.templates_dir, name)
        with open(path, 'wb') as output_file:
            output_file.write(content)
        return path

    def test_lists_only_top_level_regular_tex_files_in_sorted_order(self):
        self.write_template('Zebra.tex')
        self.write_template('alpha.TEX')
        self.write_template('.hidden.tex')
        self.write_template('notes.txt')
        os.mkdir(os.path.join(self.templates_dir, 'nested'))
        with open(os.path.join(self.templates_dir, 'nested', 'nested.tex'), 'wb') as output_file:
            output_file.write(b'nested')

        templates = list_file_templates(self.templates_dir)

        self.assertEqual([template.name for template in templates], ['alpha.TEX', 'Zebra.tex'])
        self.assertEqual(
            [template.path for template in templates],
            [
                os.path.join(self.templates_dir, 'alpha.TEX'),
                os.path.join(self.templates_dir, 'Zebra.tex'),
            ],
        )

    def test_ignores_oversized_files_and_missing_directory(self):
        too_large = self.write_template('large.tex')
        with open(too_large, 'r+b') as output_file:
            output_file.truncate(MAX_TEMPLATE_BYTES + 1)

        self.assertEqual(list_file_templates(self.templates_dir), [])
        self.assertEqual(list_file_templates(os.path.join(self.tempdir.name, 'missing')), [])

    def test_copy_preserves_template_bytes_and_creates_destination(self):
        source = self.write_template('article.tex', b'\\documentclass{article}\r\n\xff')
        os.chmod(source, 0o640)
        destination = os.path.join(self.destination_dir, 'paper.tex')

        created = copy_file_template(source, destination)

        self.assertEqual(created, destination)
        with open(destination, 'rb') as created_file:
            self.assertEqual(created_file.read(), b'\\documentclass{article}\r\n\xff')
        self.assertEqual(stat.S_IMODE(os.stat(destination).st_mode), 0o640)
        self.assertFalse(os.path.exists(destination + '.tmp'))

    def test_copy_refuses_existing_destination(self):
        source = self.write_template('article.tex', b'source')
        destination = os.path.join(self.destination_dir, 'paper.tex')
        with open(destination, 'wb') as existing_file:
            existing_file.write(b'existing')

        with self.assertRaises(FileTemplateError):
            copy_file_template(source, destination)

        with open(destination, 'rb') as existing_file:
            self.assertEqual(existing_file.read(), b'existing')

    def test_copy_requires_tex_source_and_destination(self):
        source = self.write_template('article.tex', b'source')

        with self.assertRaises(FileTemplateError):
            copy_file_template(source, os.path.join(self.destination_dir, 'paper.txt'))
        with self.assertRaises(FileTemplateError):
            copy_file_template(os.path.join(self.templates_dir, 'missing.tex'),
                               os.path.join(self.destination_dir, 'paper.tex'))


class TestTemplateLibrary(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.templates_dir = os.path.join(self.tempdir.name, 'Templates')
        self.store_dir = os.path.join(self.tempdir.name, 'data')
        os.mkdir(self.templates_dir)
        os.mkdir(self.store_dir)

    def tearDown(self):
        self.tempdir.cleanup()

    def write_template(self, name, content=b''):
        path = os.path.join(self.templates_dir, name)
        with open(path, 'wb') as output_file:
            output_file.write(content)
        return path

    def test_read_returns_source_text(self):
        path = self.write_template('article.tex', '\\documentclass{article}\n'.encode('utf-8'))

        self.assertEqual(read_file_template(path), '\\documentclass{article}\n')

    def test_read_rejects_non_utf8_and_missing_files(self):
        path = self.write_template('broken.tex', b'\xff\xfe')

        with self.assertRaises(FileTemplateError):
            read_file_template(path)
        with self.assertRaises(FileTemplateError):
            read_file_template(os.path.join(self.templates_dir, 'missing.tex'))

    def test_save_writes_named_tex_file(self):
        saved = save_file_template(self.templates_dir, '  Thesis  ', '\\section{Intro}')

        self.assertEqual(saved, os.path.join(self.templates_dir, 'Thesis.tex'))
        with open(saved, 'r', encoding='utf-8') as saved_file:
            self.assertEqual(saved_file.read(), '\\section{Intro}')

    def test_save_never_overwrites_an_existing_template(self):
        path = self.write_template('Thesis.tex', b'hand-edited')

        with self.assertRaises(FileTemplateError):
            save_file_template(self.templates_dir, 'Thesis', 'new content')

        with open(path, 'rb') as existing:
            self.assertEqual(existing.read(), b'hand-edited')

    def test_save_does_not_double_the_tex_suffix(self):
        saved = save_file_template(self.templates_dir, 'Thesis.tex', 'content')

        self.assertEqual(os.path.basename(saved), 'Thesis.tex')
        self.assertEqual(list_file_templates(self.templates_dir)[0].name, 'Thesis.tex')

    def test_save_rejects_path_like_and_empty_names(self):
        for name in ('../escape', 'nested/name', '.hidden', '', '   ', None):
            with self.subTest(name=name):
                with self.assertRaises(FileTemplateError):
                    save_file_template(self.templates_dir, name, 'content')

    def test_save_rejects_empty_source(self):
        with self.assertRaises(FileTemplateError):
            save_file_template(self.templates_dir, 'Empty', '   \n')

    def test_legacy_store_is_exported_into_the_templates_folder(self):
        identifier = '11111111-2222-3333-4444-555555555555'
        store = os.path.join(self.store_dir, 'document-templates')
        os.makedirs(store)
        with open(os.path.join(store, identifier + '.tex'), 'w', encoding='utf-8') as snapshot:
            snapshot.write('\\documentclass{article}\n')
        with open(os.path.join(store, 'index.json'), 'w', encoding='utf-8') as index:
            json.dump({'version': 1, 'templates': [{
                'id': identifier,
                'filename': identifier + '.tex',
                'name': 'University report',
                'created_at': '2026-01-01T00:00:00+00:00',
                'updated_at': '2026-01-01T00:00:00+00:00',
                'character_count': 26,
            }]}, index)

        exported = migrate_legacy_template_store(self.store_dir, self.templates_dir)

        self.assertEqual(exported, 1)
        target = os.path.join(self.templates_dir, 'University report.tex')
        with open(target, 'r', encoding='utf-8') as exported_file:
            self.assertEqual(exported_file.read(), '\\documentclass{article}\n')
        self.assertFalse(os.path.exists(os.path.join(store, 'index.json')))
        self.assertTrue(os.path.exists(os.path.join(store, 'index.json.migrated')))

    def test_legacy_migration_keeps_existing_templates_and_is_idempotent(self):
        self.write_template('University report.tex', b'mine')
        identifier = '11111111-2222-3333-4444-555555555555'
        store = os.path.join(self.store_dir, 'document-templates')
        os.makedirs(store)
        with open(os.path.join(store, identifier + '.tex'), 'w', encoding='utf-8') as snapshot:
            snapshot.write('legacy')
        with open(os.path.join(store, 'index.json'), 'w', encoding='utf-8') as index:
            json.dump({'version': 1, 'templates': [{
                'id': identifier,
                'filename': identifier + '.tex',
                'name': 'University report',
                'created_at': '2026-01-01T00:00:00+00:00',
                'updated_at': '2026-01-01T00:00:00+00:00',
                'character_count': 6,
            }]}, index)

        migrate_legacy_template_store(self.store_dir, self.templates_dir)
        second_run = migrate_legacy_template_store(self.store_dir, self.templates_dir)

        with open(os.path.join(self.templates_dir, 'University report.tex'), 'rb') as mine:
            self.assertEqual(mine.read(), b'mine')
        with open(os.path.join(self.templates_dir, 'University report (2).tex'), 'r',
                  encoding='utf-8') as migrated:
            self.assertEqual(migrated.read(), 'legacy')
        self.assertEqual(second_run, 0)

    def test_legacy_migration_skips_a_missing_store(self):
        self.assertEqual(
            migrate_legacy_template_store(self.store_dir, self.templates_dir), 0)


if __name__ == '__main__':
    unittest.main()
