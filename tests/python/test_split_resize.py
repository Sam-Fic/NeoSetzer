#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''侧栏边缘拖动的宽度换算与范围钳制（无 GTK 依赖）。'''

import unittest

from setzer.helpers.split_widths import (
    SIDEBAR_MIN_FRACTION,
    SIDEBAR_MAX_FRACTION,
    PREVIEW_MIN_FRACTION,
    PREVIEW_MAX_FRACTION,
    clamp_fraction,
    fraction_from_drag,
)


class TestSplitResize(unittest.TestCase):

    def test_start_sidebar_drag_right_widens(self):
        fraction = fraction_from_drag(
            200, 100, 1000, True,
            SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION)
        self.assertAlmostEqual(fraction, 0.30)

    def test_end_sidebar_drag_right_narrows(self):
        fraction = fraction_from_drag(
            500, 100, 1000, False,
            PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION)
        self.assertAlmostEqual(fraction, 0.40)

    def test_start_sidebar_clamped_to_configured_range(self):
        maximum = fraction_from_drag(
            200, 1000, 1000, True,
            SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION)
        minimum = fraction_from_drag(
            200, -1000, 1000, True,
            SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION)
        self.assertEqual(maximum, SIDEBAR_MAX_FRACTION)
        self.assertEqual(minimum, SIDEBAR_MIN_FRACTION)

    def test_end_sidebar_clamped_to_configured_range(self):
        maximum = fraction_from_drag(
            500, -1000, 1000, False,
            PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION)
        minimum = fraction_from_drag(
            500, 1000, 1000, False,
            PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION)
        self.assertEqual(maximum, PREVIEW_MAX_FRACTION)
        self.assertEqual(minimum, PREVIEW_MIN_FRACTION)

    def test_uses_actual_start_width_without_jump(self):
        # 保存的 fraction 可能因最小内容宽度而未被实际分配；offset=0 时
        # 应保持当前实际宽度，而不是突然跳回 fraction*total。
        fraction = fraction_from_drag(
            317, 0, 1020, True,
            SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION)
        self.assertAlmostEqual(fraction, 317 / 1020)

    def test_keyboard_step_widens_start_sidebar(self):
        # 方向键一次 10px：200 → 210（总宽 1000）。
        self.assertAlmostEqual(
            fraction_from_drag(
                200, 10, 1000, True,
                SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION),
            0.21)

    def test_keyboard_step_narrows_end_sidebar(self):
        # 右栏在末端：向右 10px 变窄（500 → 490）。
        self.assertAlmostEqual(
            fraction_from_drag(
                500, 10, 1000, False,
                PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION),
            0.49)

    def test_keyboard_step_clamped(self):
        self.assertEqual(
            fraction_from_drag(
                445, 10, 1000, True,
                SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION),
            SIDEBAR_MAX_FRACTION)

    def test_subpixel_delta_snaps_to_allocated_pixels(self):
        # 指针位移带亚像素时按整数像素取整，避免相邻两帧反复取整抖动。
        self.assertAlmostEqual(
            fraction_from_drag(
                300, 0.4, 1000, True,
                SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION),
            0.30)
        self.assertAlmostEqual(
            fraction_from_drag(
                300, 0.6, 1000, True,
                SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION),
            0.301)

    def test_invalid_geometry_returns_none(self):
        for total_width in (0, -1, None):
            self.assertIsNone(fraction_from_drag(
                200, 10, total_width, True, 0.1, 0.45))
        self.assertIsNone(fraction_from_drag(
            -1, 10, 1000, True, 0.1, 0.45))

    def test_clamp_handles_non_finite_values(self):
        self.assertEqual(clamp_fraction(float('nan'), 0.1, 0.45), 0.1)
        self.assertEqual(clamp_fraction(float('inf'), 0.1, 0.45), 0.1)
        self.assertEqual(clamp_fraction('bad', 0.1, 0.45), 0.1)


if __name__ == '__main__':
    unittest.main()
