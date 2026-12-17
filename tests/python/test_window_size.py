#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.window_size.first_run_window_size
#
# 首次启动的窗口尺寸按显示器推导（旧实现写死 1020×550，欢迎页装不下）。
# 这里锁住三条契约：大屏用标称尺寸、小屏收缩且永不溢出屏幕、取不到显示器
# 时退回标称值。

import unittest

from setzer.helpers.window_size import (
    MIN_HEIGHT,
    MIN_WIDTH,
    NOMINAL_HEIGHT,
    NOMINAL_WIDTH,
    first_run_window_size,
    is_saved_window_size,
)


class TestFirstRunWindowSize(unittest.TestCase):

    def test_large_screen_uses_nominal_size(self):
        '''1920×1080 这类大屏就用标称尺寸，不随屏幕线性放大。'''
        self.assertEqual(first_run_window_size(1920, 1080),
                         (NOMINAL_WIDTH, NOMINAL_HEIGHT))

    def test_grows_past_the_old_default(self):
        '''1440×900：必须比旧的 1020×550 大，欢迎页才不会被切。

        欢迎页内容（图标 + 标题 + 操作行 + 最近文档空状态）约 620px 高，
        加上标题栏后 550 不够；这里用一个下限断言防止有人把常量调回去。
        '''
        width, height = first_run_window_size(1440, 900)
        self.assertGreaterEqual(width, 1200)
        self.assertGreaterEqual(height, 700)

    def test_small_screen_shrinks_and_stays_on_screen(self):
        '''1366×768：收缩到屏幕内（留余量），且不小于下限。'''
        width, height = first_run_window_size(1366, 768)
        self.assertLessEqual(width, 1366)
        self.assertLessEqual(height, 768)
        self.assertGreaterEqual(width, MIN_WIDTH)
        self.assertGreaterEqual(height, MIN_HEIGHT)

    def test_screen_smaller_than_minimum_is_not_exceeded(self):
        '''屏幕比下限还小时，宁可贴合屏幕，也不让窗口溢出到屏幕外。'''
        width, height = first_run_window_size(640, 400)
        self.assertLessEqual(width, 640)
        self.assertLessEqual(height, 400)

    def test_unknown_screen_falls_back_to_nominal(self):
        '''取不到显示器信息时退回标称尺寸，不能返回 0×0。'''
        for args in ((None, None), (0, 0), ('1440', 900), (True, True)):
            self.assertEqual(first_run_window_size(*args),
                             (NOMINAL_WIDTH, NOMINAL_HEIGHT))

    def test_fractional_ui_scale_enlarges_first_run_window(self):
        '''Windows 150% 分数缩放：GTK 逻辑像素 = 物理像素，窗口同步放大 1.5×。'''
        # 2520×1680 物理屏 @150%：视觉逻辑 1680×1120 → 标称 1280×800 → ×1.5
        self.assertEqual(first_run_window_size(2520, 1680, ui_scale=1.5),
                         (1920, 1200))

    def test_fractional_ui_scale_still_fits_small_screen(self):
        '''小屏 + 分数缩放：放大后仍不得超出屏幕。'''
        width, height = first_run_window_size(1366, 768, ui_scale=1.5)
        self.assertLessEqual(width, 1366)
        self.assertLessEqual(height, 768)
        self.assertGreaterEqual(width, MIN_WIDTH)

    def test_bad_ui_scale_is_ignored(self):
        '''非法补偿倍率按 1.0 处理，结果与不传时一致。'''
        baseline = first_run_window_size(1920, 1080)
        for bad in (None, '1.5', True, 0, -1.5, 0.5, float('nan'), float('inf')):
            self.assertEqual(first_run_window_size(1920, 1080, ui_scale=bad),
                             baseline, bad)


class TestIsSavedWindowSize(unittest.TestCase):
    '''is_saved_window_size 决定「按保存值还是按显示器推导」。'''

    def test_saved_size_counts(self):
        self.assertTrue(is_saved_window_size(1280, 800))
        self.assertTrue(is_saved_window_size(1020, 600))

    def test_zero_means_never_saved(self):
        '''新版 defaults 是 0：表示这次安装还没保存过尺寸。'''
        self.assertFalse(is_saved_window_size(0, 0))
        self.assertFalse(is_saved_window_size(0, 800))

    def test_legacy_default_pairs_are_not_user_choice(self):
        '''恰好等于旧默认 1020×550 时视同未保存，否则老用户升级后仍被切。'''
        self.assertFalse(is_saved_window_size(1020, 550))
        self.assertFalse(is_saved_window_size(1020.0, 550.0))

    def test_broken_values_are_not_saved(self):
        for width, height in ((None, None), ('1280', 800), (True, True), (-1, 700)):
            self.assertFalse(is_saved_window_size(width, height), (width, height))


if __name__ == '__main__':
    unittest.main()
