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

'''build_status_text 纯逻辑测试：成功判定、状态栏显示门槛、错误/警告组合、
英文回退。

测试环境未注入 builtins._ / builtins.ngettext，走英文回退分支；
翻译本身由 po 校验保障，此处验证结构与单复数逻辑。'''

import unittest

from pathlib import Path

from setzer.helpers.build_status_text import format_build_status, is_clean_build

STATUSBAR = Path(__file__).resolve().parents[2] / 'setzer/document/statusbar/statusbar.py'


class TestStatusbarUsesGate(unittest.TestCase):
    '''状态栏指示必须按该门槛隐藏：干净构建不再在状态栏占一个常驻字段。

    历史：指示曾无条件显示 format_build_status 的结果，于是每次成功构建后
    "Build succeeded" 常驻状态栏，与 PDF 换页/预览栏展开/Log 按钮不变红重复。'''

    def setUp(self):
        body = STATUSBAR.read_text(encoding='utf-8')
        start = body.index('def update_build_status_field')
        self.block = body[start:body.index('def on_build_status_clicked', start)]

    def test_clean_build_hides_indicator(self):
        self.assertIn('if is_clean_build(error_count, warning_count):', self.block)
        gate = self.block.index('is_clean_build(error_count')
        self.assertIn('build_status_button.set_visible(False)', self.block[gate:])

    def test_non_clean_build_shows_counts(self):
        self.assertIn('self.view.build_status_button.set_visible(True)', self.block)
        self.assertIn('format_build_status(error_count, warning_count)', self.block)


class TestIsCleanBuild(unittest.TestCase):
    '''状态栏指示的显示门槛：0 错 0 警时隐藏按钮（成功由 PDF 换页等表达），
    有警告时必须显示（警告唯一的常驻出口）。'''

    def test_zero_and_negative_counts_are_clean(self):
        self.assertTrue(is_clean_build(0, 0))
        self.assertTrue(is_clean_build(-1, 0))
        self.assertTrue(is_clean_build(-1, -1))

    def test_any_error_or_warning_is_not_clean(self):
        self.assertFalse(is_clean_build(1, 0))
        self.assertFalse(is_clean_build(0, 1))
        self.assertFalse(is_clean_build(0, 11))
        self.assertFalse(is_clean_build(2, 3))

    def test_gate_and_success_text_never_drift(self):
        '''「干净」只能有一个定义：隐藏门槛与成功文案必须逐项一致，否则会出现
        状态栏隐藏了却仍有计数、或显示 "Build succeeded" 的窗口。'''
        for errors in (-1, 0, 1, 2):
            for warnings in (-1, 0, 1, 3):
                self.assertEqual(
                    is_clean_build(errors, warnings),
                    format_build_status(errors, warnings) == 'Build succeeded',
                    'errors=%s warnings=%s 两处判定不一致' % (errors, warnings))


class TestFormatBuildStatus(unittest.TestCase):

    def test_zero_and_zero_is_success(self):
        self.assertEqual(format_build_status(0, 0), 'Build succeeded')

    def test_errors_only(self):
        self.assertEqual(format_build_status(1, 0), '1 error')
        self.assertEqual(format_build_status(2, 0), '2 errors')

    def test_warnings_only(self):
        self.assertEqual(format_build_status(0, 1), '1 warning')
        self.assertEqual(format_build_status(0, 3), '3 warnings')

    def test_errors_and_warnings(self):
        self.assertEqual(format_build_status(2, 3), '2 errors, 3 warnings')
        self.assertEqual(format_build_status(1, 1), '1 error, 1 warning')

    def test_negative_counts_treated_as_zero(self):
        self.assertEqual(format_build_status(-1, 0), 'Build succeeded')
        self.assertEqual(format_build_status(-1, -1), 'Build succeeded')


if __name__ == '__main__':
    unittest.main()
