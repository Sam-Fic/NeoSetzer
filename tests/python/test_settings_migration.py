#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：settings._migrate_presets_bytes
#
# settings.Settings 顶部 import gi（Gtk.TextView 用于默认字体获取）。
# 本测试注入伪 gi 后直接调用真实的 staticmethod，无需实例化 Settings。

import os
import pickle
import tempfile
import unittest
from unittest.mock import Mock

from tests.python import conftest_stub  # noqa: F401  必须先注入伪 gi

from setzer.helpers.persistence import load_json, migrate_pickle_to_json
from setzer.helpers import system_language
from setzer.settings.settings import Settings


def migrate_presets_bytes(data):
    '''调用生产代码，避免测试实现与实际迁移逻辑漂移。'''
    return Settings._migrate_presets_bytes(data)


class TestMigratePresetsBytes(unittest.TestCase):

    def test_migrates_document_wizard_presets(self):
        presets_dict = {'document_class': 'article', 'title': 'Hi'}
        data = {'app_document_wizard': {'presets': pickle.dumps(presets_dict)}}
        result = migrate_presets_bytes(data)
        self.assertEqual(result['app_document_wizard']['presets'], presets_dict)

    def test_migrates_all_three_wizard_sections(self):
        data = {
            'app_document_wizard': {'presets': pickle.dumps({'a': 1})},
            'app_bibtex_wizard': {'presets': pickle.dumps({'b': 2})},
            'app_include_bibtex_file_dialog': {'presets': pickle.dumps({'c': 3})},
        }
        result = migrate_presets_bytes(data)
        self.assertEqual(result['app_document_wizard']['presets'], {'a': 1})
        self.assertEqual(result['app_bibtex_wizard']['presets'], {'b': 2})
        self.assertEqual(result['app_include_bibtex_file_dialog']['presets'], {'c': 3})

    def test_presets_none_left_untouched(self):
        data = {'app_document_wizard': {'presets': None}}
        result = migrate_presets_bytes(data)
        self.assertIsNone(result['app_document_wizard']['presets'])

    def test_presets_missing_section_handled(self):
        # section 整个缺失时 .get(section, {}) 返回 {}，.get('presets') 返回 None
        data = {}
        result = migrate_presets_bytes(data)
        self.assertEqual(result, {})

    def test_presets_already_dict_left_untouched(self):
        # 已迁移的 JSON 数据中 presets 是 dict，不应被 pickle.loads 处理
        data = {'app_document_wizard': {'presets': {'already': 'dict'}}}
        result = migrate_presets_bytes(data)
        self.assertEqual(result['app_document_wizard']['presets'], {'already': 'dict'})

    def test_corrupt_pickle_bytes_become_none(self):
        data = {'app_document_wizard': {'presets': b'not a pickle'}}
        result = migrate_presets_bytes(data)
        self.assertIsNone(result['app_document_wizard']['presets'])

    def test_other_sections_preserved(self):
        data = {
            'preferences': {'tab_width': 4, 'auto_build': False},
            'window_state': {'width': 1020},
            'app_document_wizard': {'presets': pickle.dumps({'x': 1})},
        }
        result = migrate_presets_bytes(data)
        self.assertEqual(result['preferences'], {'tab_width': 4, 'auto_build': False})
        self.assertEqual(result['window_state'], {'width': 1020})


class TestMigrateAutoBuildLogPreference(unittest.TestCase):
    '''旧布尔开关 auto_build_autoshow_errors → 自动构建独立四档阈值。'''

    def _settings(self, preferences):
        settings = Settings.__new__(Settings)
        settings.data = {'preferences': dict(preferences)}
        settings.defaults = {'preferences': {
            'autoshow_build_log': 'errors_warnings',
            'auto_build_autoshow_log': 'errors_warnings',
        }}
        settings.pickle = Mock()
        return settings

    def test_switch_off_maps_to_never(self):
        settings = self._settings({'auto_build_autoshow_errors': False,
                                   'autoshow_build_log': 'all'})
        settings._migrate_auto_build_log_preference()
        prefs = settings.data['preferences']
        self.assertEqual(prefs['auto_build_autoshow_log'], 'never')
        self.assertNotIn('auto_build_autoshow_errors', prefs)
        settings.pickle.assert_called_once()

    def test_switch_on_reuses_manual_threshold(self):
        '''旧开关打开 = 自动构建沿用手动阈值，迁移后行为不变。'''
        settings = self._settings({'auto_build_autoshow_errors': True,
                                   'autoshow_build_log': 'all'})
        settings._migrate_auto_build_log_preference()
        self.assertEqual(settings.data['preferences']['auto_build_autoshow_log'], 'all')
        self.assertNotIn('auto_build_autoshow_errors', settings.data['preferences'])

    def test_manual_threshold_falls_back_to_default_when_absent(self):
        settings = self._settings({'auto_build_autoshow_errors': True})
        settings._migrate_auto_build_log_preference()
        self.assertEqual(settings.data['preferences']['auto_build_autoshow_log'],
                         'errors_warnings')

    def test_new_key_already_present_is_kept(self):
        settings = self._settings({'auto_build_autoshow_errors': True,
                                   'auto_build_autoshow_log': 'errors'})
        settings._migrate_auto_build_log_preference()
        self.assertEqual(settings.data['preferences']['auto_build_autoshow_log'], 'errors')

    def test_log_opens_only_on_errors_by_default(self):
        settings = Settings.__new__(Settings)
        settings.defaults = {}
        settings.set_defaults()
        for key in ('autoshow_build_log', 'auto_build_autoshow_log'):
            self.assertEqual(settings.defaults['preferences'][key], 'errors')

    def test_no_legacy_key_is_noop(self):
        settings = self._settings({'autoshow_build_log': 'all'})
        settings._migrate_auto_build_log_preference()
        self.assertNotIn('auto_build_autoshow_log', settings.data['preferences'])
        settings.pickle.assert_not_called()


class TestMigrateBuildLogState(unittest.TestCase):
    '''旧布尔 show_build_log → 三态 build_log_state。'''

    def _settings(self, window_state):
        settings = Settings.__new__(Settings)
        settings.data = {'window_state': dict(window_state)}
        settings.defaults = {'window_state': {'build_log_state': 'hidden'}}
        settings.pickle = Mock()
        return settings

    def test_legacy_true_maps_to_expanded(self):
        settings = self._settings({'show_build_log': True})
        settings._migrate_build_log_state()
        self.assertEqual(settings.data['window_state']['build_log_state'], 'expanded')
        settings.pickle.assert_called_once()

    def test_legacy_false_maps_to_hidden(self):
        settings = self._settings({'show_build_log': False})
        settings._migrate_build_log_state()
        self.assertEqual(settings.data['window_state']['build_log_state'], 'hidden')

    def test_missing_legacy_key_maps_to_hidden(self):
        settings = self._settings({})
        settings._migrate_build_log_state()
        self.assertEqual(settings.data['window_state']['build_log_state'], 'hidden')

    def test_existing_enum_is_kept(self):
        settings = self._settings({'show_build_log': True, 'build_log_state': 'peek'})
        settings._migrate_build_log_state()
        self.assertEqual(settings.data['window_state']['build_log_state'], 'peek')
        settings.pickle.assert_not_called()

    def test_invalid_enum_falls_back_using_legacy_bool(self):
        settings = self._settings({'show_build_log': True, 'build_log_state': 'bogus'})
        settings._migrate_build_log_state()
        self.assertEqual(settings.data['window_state']['build_log_state'], 'expanded')


class TestMigrateConflictingShortcutDefaults(unittest.TestCase):

    def _settings(self, shortcuts, defaults):
        settings = Settings.__new__(Settings)
        settings.data = {'keyboard_shortcuts': shortcuts}
        settings.defaults = {'keyboard_shortcuts': defaults}
        settings.pickle = Mock()
        return settings

    def test_old_toggle_comment_default_migrates_to_slash(self):
        # 老用户保存的仍是从未生效的 Ctrl+K；Ctrl+/ 在 GtkTextView 里是
        # 内置全选，不迁移就会表现为「没注释，反而全选」。
        settings = self._settings({'toggle_comment': '<Control>k'},
                                  {'toggle_comment': '<Control>slash'})
        settings._migrate_conflicting_shortcut_defaults()
        self.assertEqual(settings.data['keyboard_shortcuts']['toggle_comment'],
                         '<Control>slash')
        settings.pickle.assert_called_once()

    def test_custom_toggle_comment_binding_is_preserved(self):
        settings = self._settings({'toggle_comment': '<Control><Alt>k'},
                                  {'toggle_comment': '<Control>slash'})
        settings._migrate_conflicting_shortcut_defaults()
        self.assertEqual(settings.data['keyboard_shortcuts']['toggle_comment'],
                         '<Control><Alt>k')
        settings.pickle.assert_not_called()

    def test_f_key_reorder_migrates_old_defaults(self):
        '''F8 symbols / F9 diff / F12 context 三代旧默认迁到新键位。'''
        shortcuts = {'symbols': 'F8', 'context_menu': 'F12', 'diff_view': 'F9'}
        defaults = {
            'symbols': 'F12', 'context_menu': 'F8', 'diff_view': '',
            'sidebar_left': 'F9', 'sidebar_right': '<Shift>F9',
        }
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        result = settings.data['keyboard_shortcuts']
        self.assertEqual(result['symbols'], 'F12')
        self.assertEqual(result['context_menu'], 'F8')
        self.assertEqual(result['diff_view'], '')
        # 新增键由缺失补齐逻辑写入。
        self.assertEqual(result['sidebar_left'], 'F9')
        self.assertEqual(result['sidebar_right'], '<Shift>F9')
        settings.pickle.assert_called_once()

    def test_ancient_symbols_default_goes_straight_to_f12(self):
        '''更老的 <Control><Shift>s 默认值不能落在已让给次级菜单的 F8。'''
        shortcuts = {'symbols': '<Control><Shift>s'}
        defaults = {'symbols': 'F12', 'context_menu': 'F8', 'diff_view': '',
                    'sidebar_left': 'F9', 'sidebar_right': '<Shift>F9'}
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        self.assertEqual(settings.data['keyboard_shortcuts']['symbols'], 'F12')

    def test_custom_f_key_bindings_are_preserved(self):
        '''用户手动改过的键不被这次重排覆盖。'''
        shortcuts = {'symbols': '<Control><Alt>s',
                     'context_menu': '<Control><Alt>m',
                     'diff_view': '<Control><Alt>v'}
        defaults = {'symbols': 'F12', 'context_menu': 'F8', 'diff_view': '',
                    'sidebar_left': 'F9', 'sidebar_right': '<Shift>F9'}
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        result = settings.data['keyboard_shortcuts']
        self.assertEqual(result['symbols'], '<Control><Alt>s')
        self.assertEqual(result['context_menu'], '<Control><Alt>m')
        self.assertEqual(result['diff_view'], '<Control><Alt>v')

    def test_ancient_add_cursor_default_goes_straight_to_alt_shift(self):
        '''gen1 的 <Control><Alt>Up/Down 不能停在上一版默认的 Ctrl+Shift+Up/Down：
        那把键是 GtkTextView 内建的按段落扩展选区，抢回去等于让键盘用户失去
        段落选择。'''
        shortcuts = {'add_cursor_above': '<Control><Alt>Up',
                     'add_cursor_below': '<Control><Alt>Down'}
        defaults = {'add_cursor_above': '<Alt><Shift>Up',
                    'add_cursor_below': '<Alt><Shift>Down'}
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        result = settings.data['keyboard_shortcuts']
        self.assertEqual(result['add_cursor_above'], '<Alt><Shift>Up')
        self.assertEqual(result['add_cursor_below'], '<Alt><Shift>Down')

    def test_previous_add_cursor_default_migrates_to_alt_shift(self):
        '''gen2 的 <Control><Shift>Up/Down 走表后的补一步（同 symbols 的 F8→F12）。'''
        shortcuts = {'add_cursor_above': '<Control><Shift>Up',
                     'add_cursor_below': '<Control><Shift>Down'}
        defaults = {'add_cursor_above': '<Alt><Shift>Up',
                    'add_cursor_below': '<Alt><Shift>Down'}
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        result = settings.data['keyboard_shortcuts']
        self.assertEqual(result['add_cursor_above'], '<Alt><Shift>Up')
        self.assertEqual(result['add_cursor_below'], '<Alt><Shift>Down')

    def test_custom_add_cursor_binding_is_preserved_and_idempotent(self):
        '''用户自定义的键位保留；已迁移过的配置二次运行不再改动、也不再落盘。'''
        shortcuts = {'add_cursor_above': '<Alt><Shift>k',
                     'add_cursor_below': '<Control>Page_Up'}
        defaults = {'add_cursor_above': '<Alt><Shift>Up',
                    'add_cursor_below': '<Alt><Shift>Down'}
        settings = self._settings(shortcuts, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        result = settings.data['keyboard_shortcuts']
        self.assertEqual(result['add_cursor_above'], '<Alt><Shift>k')
        self.assertEqual(result['add_cursor_below'], '<Control>Page_Up')
        settings.pickle.assert_not_called()

        settings = self._settings(
            {'add_cursor_above': '<Alt><Shift>Up',
             'add_cursor_below': '<Alt><Shift>Down'}, defaults)
        settings._migrate_conflicting_shortcut_defaults()
        self.assertEqual(settings.data['keyboard_shortcuts'],
                         {'add_cursor_above': '<Alt><Shift>Up',
                          'add_cursor_below': '<Alt><Shift>Down'})
        settings.pickle.assert_not_called()


class TestMigrateLanguageDefaultToSystem(unittest.TestCase):
    '''旧默认界面语言 'en' → 'system'（跟随系统），只跑一次。'''

    def _settings(self, preferences):
        settings = Settings.__new__(Settings)
        settings.data = {'preferences': dict(preferences)}
        settings.defaults = {'preferences': {
            'language': 'system',
            'language_system_migration_done': True,
        }}
        settings.pickle = Mock()
        return settings

    def test_old_default_en_becomes_system(self):
        settings = self._settings({'language': 'en'})
        settings._migrate_language_default_to_system()
        prefs = settings.data['preferences']
        self.assertEqual(prefs['language'], 'system')
        self.assertTrue(prefs['language_system_migration_done'])
        settings.pickle.assert_called_once()

    def test_explicit_other_language_is_preserved(self):
        '''显式选过德语等语言的用户不该被改成跟随系统，只补标记。'''
        settings = self._settings({'language': 'de'})
        settings._migrate_language_default_to_system()
        prefs = settings.data['preferences']
        self.assertEqual(prefs['language'], 'de')
        self.assertTrue(prefs['language_system_migration_done'])
        settings.pickle.assert_called_once()

    def test_missing_language_key_is_left_to_defaults(self):
        settings = self._settings({'tab_width': 2})
        settings._migrate_language_default_to_system()
        prefs = settings.data['preferences']
        self.assertNotIn('language', prefs)
        self.assertTrue(prefs['language_system_migration_done'])

    def test_already_migrated_config_is_noop(self):
        '''迁移过之后显式选回英文，重启不能又被掰成跟随系统。'''
        settings = self._settings({'language': 'en',
                                   'language_system_migration_done': True})
        settings._migrate_language_default_to_system()
        self.assertEqual(settings.data['preferences']['language'], 'en')
        settings.pickle.assert_not_called()

    def test_no_preferences_section_is_noop(self):
        settings = Settings.__new__(Settings)
        settings.data = {}
        settings.defaults = {'preferences': {}}
        settings.pickle = Mock()
        settings._migrate_language_default_to_system()
        settings.pickle.assert_not_called()


class TestLanguageDefaults(unittest.TestCase):
    '''新装用户的默认界面语言就是「跟随系统」。'''

    def test_language_defaults_to_system(self):
        settings = Settings.__new__(Settings)
        settings.data = {}
        settings.defaults = {}
        Settings.set_defaults(settings)
        preferences = settings.defaults['preferences']
        self.assertEqual(preferences['language'], system_language.SYSTEM)
        # 标记默认 True：新装用户不需要迁移，老配置缺这个键才触发。
        self.assertTrue(preferences['language_system_migration_done'])


class TestEndToEndSettingsMigration(unittest.TestCase):

    def test_full_migration_pickle_to_json_with_presets(self):
        # 端到端：旧 settings.pickle 含嵌套 pickle bytes presets，
        # 迁移后应生成 settings.json，presets 字段为 dict
        presets_dict = {'document_class': 'book', 'title': 'My Book'}
        original_data = {
            'preferences': {'tab_width': 4},
            'app_document_wizard': {'presets': pickle.dumps(presets_dict)},
        }
        with tempfile.TemporaryDirectory() as d:
            jp = os.path.join(d, 'settings.json')
            pp = os.path.join(d, 'settings.pickle')
            with open(pp, 'wb') as f:
                pickle.dump(original_data, f)
            result = migrate_pickle_to_json(jp, pp, migrate_value=migrate_presets_bytes)
            self.assertIsNotNone(result)
            self.assertEqual(result['preferences'], {'tab_width': 4})
            self.assertEqual(result['app_document_wizard']['presets'], presets_dict)
            # JSON 文件可正常读取
            self.assertEqual(load_json(jp), result)
            # 旧 pickle 文件保留作备份
            self.assertTrue(os.path.exists(pp))


if __name__ == '__main__':
    unittest.main()
