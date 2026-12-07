#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.config_dir_migration
#
# 覆盖：
# - 旧配置目录 ~/.config/setzer/ 的内容被迁移到 ~/.config/neosetzer/
# - 旧目录保留（复制而非移动），用户可自行清理
# - 新目录已存在时不合并、不覆盖用户数据
# - 只搬运当前版本仍在读取的条目（旧的 .pickle 不搬）
# - 用户数据目录随 app id 改名（上游 .Setzer / v92 .NeoSetzer → io.github）
# - 缺失旧目录时是 no-op，不抛异常

import os
import shutil
import tempfile
import unittest

from setzer.helpers import config_dir_migration as migration


class TestConfigDirMigration(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config_root = os.path.join(self.tmp, 'config')
        self.data_root = os.path.join(self.tmp, 'data')
        os.makedirs(self.config_root)
        os.makedirs(self.data_root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_legacy_config(self, *entries):
        '''在旧配置目录里写入若干 (文件名, 内容)。'''
        legacy = migration.legacy_config_path(self.config_root)
        os.makedirs(legacy, exist_ok=True)
        for name, content in entries:
            path = os.path.join(legacy, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(content)
        return legacy

    # ---- 基础迁移 ----

    def test_migrates_settings_json(self):
        self._make_legacy_config(('settings.json', '{"a": 1}'))
        migrated = migration.migrate_config_dir(self.config_root)
        self.assertIn('settings.json', migrated)
        target = os.path.join(
            migration.config_path(self.config_root), 'settings.json')
        self.assertTrue(os.path.isfile(target))
        with open(target, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '{"a": 1}')

    def test_migrates_workspace_json(self):
        self._make_legacy_config(('workspace.json', '{"docs": []}'))
        migration.migrate_config_dir(self.config_root)
        target = os.path.join(
            migration.config_path(self.config_root), 'workspace.json')
        self.assertTrue(os.path.isfile(target))

    def test_migrates_user_dictionary(self):
        # 用户拼写词典是用户自己攒的词，丢了就是真丢。
        self._make_legacy_config(('spellchecking_pwl.txt', 'hello\n'))
        migrated = migration.migrate_config_dir(self.config_root)
        self.assertIn('spellchecking_pwl.txt', migrated)

    def test_migrates_subdirectory_recursively(self):
        legacy = self._make_legacy_config()
        os.makedirs(os.path.join(legacy, 'snippets', 'nested'))
        with open(os.path.join(legacy, 'snippets', 'nested', 'a.json'),
                  'w', encoding='utf-8') as handle:
            handle.write('{}')
        migration.migrate_config_dir(self.config_root)
        target = os.path.join(
            migration.config_path(self.config_root), 'snippets', 'nested',
            'a.json')
        self.assertTrue(os.path.isfile(target))

    # ---- 不破坏性约束 ----

    def test_legacy_directory_is_preserved(self):
        # 复制而非移动：旧版本仍要能读到自己的配置。
        legacy = self._make_legacy_config(('settings.json', '{"a": 1}'))
        migration.migrate_config_dir(self.config_root)
        self.assertTrue(os.path.isdir(legacy))
        self.assertTrue(os.path.isfile(
            os.path.join(legacy, 'settings.json')))

    def test_does_not_migrate_obsolete_pickle_files(self):
        # 旧 .pickle 已被 JSON 取代，是历史备份，不该搬过去。
        legacy = self._make_legacy_config()
        with open(os.path.join(legacy, 'settings.pickle'), 'wb') as handle:
            handle.write(b'\x80\x04')
        migrated = migration.migrate_config_dir(self.config_root)
        self.assertNotIn('settings.pickle', migrated)
        self.assertFalse(os.path.exists(os.path.join(
            migration.config_path(self.config_root), 'settings.pickle')))

    def test_existing_target_is_not_overwritten(self):
        # 新目录已存在说明用户已在新路径上使用过：不能覆盖其数据。
        self._make_legacy_config(('settings.json', '{"old": true}'))
        target = migration.config_path(self.config_root)
        os.makedirs(target)
        with open(os.path.join(target, 'settings.json'), 'w',
                  encoding='utf-8') as handle:
            handle.write('{"new": true}')

        migrated = migration.migrate_config_dir(self.config_root)
        self.assertEqual(migrated, [])
        with open(os.path.join(target, 'settings.json'), encoding='utf-8') as f:
            self.assertEqual(f.read(), '{"new": true}')

    def test_missing_legacy_directory_is_noop(self):
        self.assertEqual(migration.migrate_config_dir(self.config_root), [])

    def test_migration_is_idempotent(self):
        # 第二次运行不应重复搬运，也不应报错。
        self._make_legacy_config(('settings.json', '{"a": 1}'))
        first = migration.migrate_config_dir(self.config_root)
        second = migration.migrate_config_dir(self.config_root)
        self.assertIn('settings.json', first)
        self.assertEqual(second, [])

    # ---- 路径解析 ----

    def test_config_path_uses_new_name(self):
        self.assertEqual(
            migration.config_path(self.config_root),
            os.path.join(self.config_root, 'neosetzer'))

    def test_legacy_config_path_uses_old_name(self):
        self.assertEqual(
            migration.legacy_config_path(self.config_root),
            os.path.join(self.config_root, 'setzer'))

    def test_resolve_returns_new_path(self):
        self._make_legacy_config(('settings.json', '{"a": 1}'))
        resolved = migration.migrate_or_resolve_config_folder(
            self.config_root)
        self.assertEqual(resolved, migration.config_path(self.config_root))
        self.assertTrue(os.path.isfile(os.path.join(resolved, 'settings.json')))

    def test_resolve_creates_nothing_when_no_legacy(self):
        resolved = migration.migrate_or_resolve_config_folder(
            self.config_root)
        self.assertEqual(resolved, migration.config_path(self.config_root))


class TestUserDataDirMigration(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data_root = os.path.join(self.tmp, 'data')
        os.makedirs(self.data_root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_migrates_document_templates(self):
        legacy = migration.legacy_user_data_path(self.data_root)
        os.makedirs(os.path.join(legacy, 'document-templates'))
        with open(os.path.join(legacy, 'document-templates', 'index.json'),
                  'w', encoding='utf-8') as handle:
            handle.write('{"templates": []}')

        migrated = migration.migrate_user_data_dir(self.data_root)
        self.assertIn('document-templates', migrated)
        target = os.path.join(
            migration.user_data_path(self.data_root),
            'document-templates', 'index.json')
        self.assertTrue(os.path.isfile(target))

    def test_legacy_user_data_is_preserved(self):
        legacy = migration.legacy_user_data_path(self.data_root)
        os.makedirs(os.path.join(legacy, 'document-templates'))
        migration.migrate_user_data_dir(self.data_root)
        self.assertTrue(os.path.isdir(os.path.join(legacy, 'document-templates')))

    def test_existing_target_is_not_overwritten(self):
        legacy = migration.legacy_user_data_path(self.data_root)
        os.makedirs(os.path.join(legacy, 'document-templates'))
        target = migration.user_data_path(self.data_root)
        os.makedirs(os.path.join(target, 'document-templates'))
        with open(os.path.join(target, 'document-templates', 'index.json'),
                  'w', encoding='utf-8') as handle:
            handle.write('{"templates": ["mine"]}')

        migrated = migration.migrate_user_data_dir(self.data_root)
        self.assertEqual(migrated, [])
        with open(os.path.join(target, 'document-templates', 'index.json'),
                  encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '{"templates": ["mine"]}')

    def test_falls_back_to_upstream_legacy_dir(self):
        # 没跑过 v92、直接从上游 Setzer 升级的用户：只有 .Setzer 目录。
        upstream = os.path.join(self.data_root, 'org.cvfosammmm.Setzer')
        os.makedirs(os.path.join(upstream, 'document-templates'))
        with open(os.path.join(upstream, 'document-templates', 'index.json'),
                  'w', encoding='utf-8') as handle:
            handle.write('{"templates": ["upstream"]}')

        migrated = migration.migrate_user_data_dir(self.data_root)
        self.assertIn('document-templates', migrated)
        target = os.path.join(
            migration.user_data_path(self.data_root),
            'document-templates', 'index.json')
        self.assertTrue(os.path.isfile(target))

    def test_prefers_most_recent_legacy_dir(self):
        # 两个历史目录都存在时，优先搬 v92 的 .NeoSetzer，不碰上游的 .Setzer。
        for legacy_id, marker in (
                ('org.cvfosammmm.Setzer', 'upstream'),
                ('org.cvfosammmm.NeoSetzer', 'v92')):
            folder = os.path.join(
                self.data_root, legacy_id, 'document-templates')
            os.makedirs(folder)
            with open(os.path.join(folder, 'index.json'),
                      'w', encoding='utf-8') as handle:
                handle.write('{{"templates": ["{}"]}}'.format(marker))

        migration.migrate_user_data_dir(self.data_root)
        target = os.path.join(
            migration.user_data_path(self.data_root),
            'document-templates', 'index.json')
        with open(target, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '{"templates": ["v92"]}')

    def test_user_data_paths_follow_app_id(self):
        self.assertEqual(
            [os.path.basename(path) for path in
             migration.legacy_user_data_paths(self.data_root)],
            ['org.cvfosammmm.NeoSetzer', 'org.cvfosammmm.Setzer'])
        self.assertTrue(
            migration.user_data_path(self.data_root).endswith(
                'io.github.Sam_Fic.NeoSetzer'))


if __name__ == '__main__':
    unittest.main()
