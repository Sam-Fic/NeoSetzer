#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.win_dpi.fractional_compensation
#
# GTK4 Win32 后端的 surface scale = floor(dpi / 96)（至少 1），125%/150%/175%
# 的小数部分被丢掉。这里锁住补偿倍率的折算契约：
# - 150% (144 dpi) @ scale_factor 1 → 1.5；125% → 1.25；175% → 1.75；
# - 整数倍缩放（96@1、192@2、288@3）返回 1.0，不重复放大；
# - 250% (240 dpi @ 2) 只补小数 1.25；
# - 无效数据不抛异常，一律回落 1.0。

import unittest

from setzer.helpers import win_dpi


class TestFractionalCompensation(unittest.TestCase):

    def test_fractional_windows_scales(self):
        self.assertEqual(win_dpi.fractional_compensation(144, 1), 1.5)
        self.assertEqual(win_dpi.fractional_compensation(120, 1), 1.25)
        self.assertEqual(win_dpi.fractional_compensation(168, 1), 1.75)
        self.assertEqual(win_dpi.fractional_compensation(144, 1.0), 1.5)

    def test_integer_scales_need_no_compensation(self):
        for dpi, scale_factor in ((96, 1), (192, 2), (288, 3), (384, 4)):
            self.assertEqual(
                win_dpi.fractional_compensation(dpi, scale_factor), 1.0,
                (dpi, scale_factor))

    def test_fractional_part_at_integer_gtk_scale(self):
        # 250%：GTK 以 2× 渲染，剩余 2.5/2 = 1.25 由应用补偿
        self.assertEqual(win_dpi.fractional_compensation(240, 2), 1.25)
        # 225%：216/96/2 = 1.125
        self.assertEqual(win_dpi.fractional_compensation(216, 2), 1.125)

    def test_sub_100_dpi_not_boosted(self):
        # 低于 96 dpi（罕见/虚拟机）不缩小界面
        self.assertEqual(win_dpi.fractional_compensation(72, 1), 1.0)

    def test_invalid_inputs_fall_back_to_one(self):
        for dpi, scale_factor in ((None, 1), (0, 1), (-120, 1), (144, 0),
                                  ('abc', 1), (float('nan'), 1),
                                  (float('inf'), 1), (144, float('nan'))):
            self.assertEqual(
                win_dpi.fractional_compensation(dpi, scale_factor), 1.0,
                (dpi, scale_factor))

    def test_huge_values_are_capped(self):
        self.assertEqual(win_dpi.fractional_compensation(96 * 100, 1),
                         win_dpi.MAX_COMPENSATION)

    def test_quantized_to_avoid_float_tail(self):
        # 110% 之类的非 1/4 档位：结果量化到 1/1024，写 dpi 不拖长尾
        factor = win_dpi.fractional_compensation(105.6, 1)  # 1.1
        self.assertAlmostEqual(factor, 1.1, places=3)
        self.assertEqual(factor, round(factor * 1024) / 1024.0)


if __name__ == '__main__':
    unittest.main()