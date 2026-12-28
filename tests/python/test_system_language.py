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

'''单元测试：helpers/system_language（偏好里「跟随系统」的语言解析）。

被测模块刻意 gi-free，可在无显示环境下直接 import；环境变量用
mock.patch.dict(clear=True) 完全隔离，避免宿主 locale 影响结果。
'''

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from setzer.helpers import system_language


def env(**values):
    '''构造只含给定语言变量的干净环境。'''
    return mock.patch.dict(os.environ, values, clear=True)


class TestToolkitLanguage(unittest.TestCase):
    '''GTK's own texts follow the chosen interface language.'''

    SOURCE = (Path(__file__).resolve().parents[2] / 'setzer.in').read_text(
        encoding='utf-8')

    def test_language_is_set_before_setlocale(self):
        # setlocale() is what makes the C library drop cached lookups.
        self.assertLess(
            self.SOURCE.index("GLib.setenv('LANGUAGE', lang, True)"),
            self.SOURCE.index('locale.setlocale(locale.LC_TIME, lc_time_locale)'))

    def test_restart_uses_the_original_environment(self):
        self.assertNotIn('os.execv(', self.SOURCE)
        self.assertIn('[sys.executable] + sys.argv, os.environ)', self.SOURCE)

    def test_setenv_keeps_the_system_language(self):
        try:
            from gi.repository import GLib
        except ImportError:
            self.skipTest('PyGObject is not available')
        before = GLib.getenv('LANGUAGE')
        with env(LANG='nb_NO.UTF-8'):
            GLib.setenv('LANGUAGE', 'de', True)
            try:
                self.assertEqual(system_language.primary(), 'nb_NO')
            finally:
                if before is None:
                    GLib.unsetenv('LANGUAGE')
                else:
                    GLib.setenv('LANGUAGE', before, True)


class TestSystemTextField(unittest.TestCase):

    def test_system_value_is_not_a_locale_code(self):
        '''存储值 'system' 不能与真实 locale 代码撞车（如 'sys'）。'''
        self.assertEqual(system_language.SYSTEM, 'system')


class TestCandidates(unittest.TestCase):

    def test_language_list_is_split_and_ordered_first(self):
        with env(LANGUAGE='de_DE:fr_FR', LANG='en_US.UTF-8'):
            self.assertEqual(system_language.candidates(),
                             ['de_DE', 'fr_FR', 'en_US.UTF-8'])

    def test_single_value_vars_follow_gettext_priority(self):
        with env(LC_ALL='it_IT.UTF-8', LC_MESSAGES='fr_FR.UTF-8',
                 LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.candidates(),
                             ['it_IT.UTF-8', 'fr_FR.UTF-8', 'de_DE.UTF-8'])

    def test_language_wins_over_single_value_vars(self):
        with env(LANGUAGE='fr', LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.candidates()[0], 'fr')

    def test_empty_variables_are_skipped(self):
        '''空串是「未设置」，不是「C locale」——不能挤进候选表。'''
        with env(LANGUAGE='', LC_ALL='', LC_MESSAGES='', LANG='zh_CN.UTF-8'):
            self.assertEqual(system_language.candidates(), ['zh_CN.UTF-8'])

    def test_c_locale_yields_no_language(self):
        '''原始候选表保留 C（LC_TIME 需要它表示"不本地化"），但归一化后
        没有任何语言可译。'''
        with env(LC_ALL='C', LANG='C'):
            self.assertEqual(system_language.gettext_languages(), [])
            self.assertEqual(system_language.primary(), '')

    def test_posix_locale_yields_no_language(self):
        with env(LANG='POSIX'):
            self.assertEqual(system_language.gettext_languages(), [])
            self.assertEqual(system_language.primary(), '')

    def test_no_env_yields_nothing(self):
        with env():
            self.assertEqual(system_language.candidates(), [])

    def test_c_locale_does_not_discard_other_variables(self):
        '''LC_ALL=C + LANG=de：原始候选表保留两项（glibc 里 LC_ALL 优先，
        归一化阶段才决定谁算语言），不会因为一条 C 就把整份表清空。'''
        with env(LC_ALL='C', LANG='de_DE.UTF-8'):
            self.assertIn('de_DE.UTF-8', system_language.candidates())


class TestGettextLanguages(unittest.TestCase):

    def test_encoding_and_modifier_are_stripped(self):
        with env(LANG='zh_CN.UTF-8@variant'):
            self.assertEqual(system_language.gettext_languages(), ['zh_CN', 'zh'])

    def test_territory_expands_to_language(self):
        '''de_AT 系统上只有 de.po，不展开成两级就永远匹配不到译文。'''
        with env(LANG='de_AT.UTF-8'):
            self.assertEqual(system_language.gettext_languages(), ['de_AT', 'de'])

    def test_plain_language_is_not_duplicated(self):
        with env(LANG='fr_FR.UTF-8'):
            self.assertEqual(system_language.gettext_languages(), ['fr_FR', 'fr'])
        with env(LANG='fr.UTF-8'):
            self.assertEqual(system_language.gettext_languages(), ['fr'])

    def test_duplicates_across_variables_collapse(self):
        with env(LANGUAGE='de:de_DE', LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.gettext_languages(),
                             ['de', 'de_DE'])

    def test_c_locale_yields_empty_list(self):
        with env(LC_ALL='C'):
            self.assertEqual(system_language.gettext_languages(), [])


class TestPrimary(unittest.TestCase):

    def test_returns_first_normalized_code(self):
        with env(LANGUAGE='pt_BR:en', LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.primary(), 'pt_BR')

    def test_returns_empty_string_when_undeterminable(self):
        with env(LC_ALL='C'):
            self.assertEqual(system_language.primary(), '')


class TestWindowsFallback(unittest.TestCase):

    def test_env_wins_over_platform_api(self):
        '''用户在启动脚本里显式给的 LANG 优先于 Win32 语言。'''
        with env(LANG='de_DE.UTF-8'):
            with mock.patch.object(system_language, '_windows_ui_locale',
                                   return_value='zh_CN') as windows:
                self.assertEqual(system_language.primary(), 'de_DE')
                windows.assert_not_called()

    def test_platform_api_used_when_env_is_empty(self):
        '''Windows 便携版没有 LANG/LANGUAGE，必须问 Win32 才有得译。'''
        with env():
            with mock.patch.object(system_language, '_windows_ui_locale',
                                   return_value='zh_CN'):
                self.assertEqual(system_language.primary(), 'zh_CN')

    def test_platform_api_used_when_env_only_has_c_locale(self):
        '''Windows 上残留的 LC_ALL=C（MSYS2 启动环境）不是用户本意，
        仍应回落到系统 UI 语言。'''
        with env(LC_ALL='C'):
            with mock.patch.object(system_language, '_windows_ui_locale',
                                   return_value='zh_CN'):
                self.assertEqual(system_language.primary(), 'zh_CN')

    def test_windows_helper_is_noop_off_windows(self):
        '''非 Windows 平台不得触碰 ctypes.windll（不存在）。'''
        if sys.platform == 'win32':
            self.skipTest('仅验证非 Windows 行为')
        self.assertEqual(system_language._windows_ui_locale(), '')


class TestTimeLocale(unittest.TestCase):
    '''LC_TIME 用的 locale 与消息翻译的优先级不同（LANGUAGE 不参与）。'''

    def test_uses_lang_when_nothing_else_set(self):
        with env(LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.time_locale(), 'de_DE.UTF-8')

    def test_language_env_does_not_affect_dates(self):
        '''LANGUAGE 只影响消息翻译；日期格式仍应跟随 LANG（此处为空）。'''
        with env(LANGUAGE='fr'):
            self.assertEqual(system_language.time_locale(), '')

    def test_lc_messages_wins_over_lang(self):
        with env(LC_MESSAGES='fr_FR.UTF-8', LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.time_locale(), 'fr_FR.UTF-8')

    def test_high_priority_c_locale_stops_the_search(self):
        '''glibc 里 LC_ALL=C 就是整份 C locale，不该再拿 LANG 补日期格式。'''
        with env(LC_ALL='C', LANG='de_DE.UTF-8'):
            self.assertEqual(system_language.time_locale(), '')

    def test_platform_api_used_when_env_is_empty(self):
        with env():
            with mock.patch.object(system_language, '_windows_ui_locale',
                                   return_value='zh_CN'):
                self.assertEqual(system_language.time_locale(), 'zh_CN')


if __name__ == '__main__':
    unittest.main()
