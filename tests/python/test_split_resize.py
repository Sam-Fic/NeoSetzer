#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''侧栏边缘拖动的宽度换算与范围钳制（无 GTK 依赖）。'''

import unittest

from setzer.helpers.split_widths import (
    SIDEBAR_MIN_FRACTION,
    SIDEBAR_MAX_FRACTION,
    SIDEBAR_NARROW_MAX_WIDTH,
    PREVIEW_MIN_FRACTION,
    PREVIEW_MAX_FRACTION,
    EDITOR_MIN_WIDTH,
    WINDOW_MIN_WIDTH,
    clamp_fraction,
    fraction_from_drag,
    left_sidebar_should_collapse,
    narrow_layout_threshold,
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


class TestWindowMinWidth(unittest.TestCase):
    '''整窗宽度下限：折叠成单栏后编辑器文本区仍不被裁切。'''

    def test_keeps_outside_click_area_for_narrow_drawer(self):
        # 窄窗抽屉限宽 320，整窗下限必须更宽才能点到抽屉外收起。
        self.assertGreater(WINDOW_MIN_WIDTH, SIDEBAR_NARROW_MAX_WIDTH)

    def test_leaves_usable_text_width_after_editor_chrome(self):
        # 卡片左右边距 6px + 正文左右边距 12px = 36px；扣除后应至少
        # 是编辑器绝对列下限的两倍（约 45 列默认等宽字体）。
        self.assertGreaterEqual(
            WINDOW_MIN_WIDTH - 36, EDITOR_MIN_WIDTH * 2)

    def test_editor_column_floor_is_not_the_window_floor(self):
        # EDITOR_MIN_WIDTH 只用于三栏阈值/列下限，不能被当成整窗下限：
        # 那样会回到「文本区被边距与行号槽裁切」的窄窗。
        self.assertGreater(WINDOW_MIN_WIDTH, EDITOR_MIN_WIDTH)


class TestLeftSidebarYield(unittest.TestCase):
    '''右侧内联时左侧栏比右侧更积极让位为覆盖抽屉。'''

    LEFT_MIN = 236
    RIGHT_MIN = 600

    def test_three_column_minimum_always_collapses_left(self):
        width = self.LEFT_MIN + self.RIGHT_MIN + EDITOR_MIN_WIDTH - 1
        self.assertTrue(left_sidebar_should_collapse(
            width, self.LEFT_MIN, self.RIGHT_MIN, True))
        self.assertTrue(left_sidebar_should_collapse(
            width, self.LEFT_MIN, self.RIGHT_MIN, False))

    def test_right_inline_requires_editor_comfort_width(self):
        comfort = self.LEFT_MIN + self.RIGHT_MIN + WINDOW_MIN_WIDTH
        self.assertTrue(left_sidebar_should_collapse(
            comfort - 1, self.LEFT_MIN, self.RIGHT_MIN, True))
        self.assertFalse(left_sidebar_should_collapse(
            comfort + 1, self.LEFT_MIN, self.RIGHT_MIN, True))

    def test_right_hidden_keeps_left_inline(self):
        # 右侧没显示时左侧不需要为编辑器舒适宽度让位，只在三栏最低配置
        # 都放不下时折叠。
        comfort = self.LEFT_MIN + self.RIGHT_MIN + WINDOW_MIN_WIDTH
        self.assertFalse(left_sidebar_should_collapse(
            comfort - 1, self.LEFT_MIN, self.RIGHT_MIN, False))

    def test_uses_user_preferred_left_width_when_wider(self):
        # 用户把左侧拖得比实测最小宽更宽时，按实际偏好宽度计算是否还
        # 容得下编辑器的舒适宽度。
        preferred = 585
        comfort = preferred + self.RIGHT_MIN + WINDOW_MIN_WIDTH
        self.assertTrue(left_sidebar_should_collapse(
            comfort - 1, self.LEFT_MIN, self.RIGHT_MIN, True,
            left_preferred_width=preferred))
        self.assertFalse(left_sidebar_should_collapse(
            comfort + 1, self.LEFT_MIN, self.RIGHT_MIN, True,
            left_preferred_width=preferred))


class TestNarrowLayoutThreshold(unittest.TestCase):
    '''窄窗折叠阈值 = 三栏平铺所需的最小总宽（取代固定 700px）。'''

    def test_sums_left_editor_and_right_minimums(self):
        self.assertEqual(
            narrow_layout_threshold(236, 470),
            236 + 470 + EDITOR_MIN_WIDTH)

    def test_editor_minimum_is_the_document_view_request(self):
        # document_viewgtk 的 size_request 与 workspace_viewgtk 的阈值
        # 共用同一个常量，避免两处各写一个 200。
        self.assertEqual(EDITOR_MIN_WIDTH, 200)

    def test_rounds_to_integer_pixels(self):
        result = narrow_layout_threshold(10.4, 20.4)
        self.assertIsInstance(result, int)
        self.assertEqual(result, round(10.4 + 20.4 + EDITOR_MIN_WIDTH))


if __name__ == '__main__':
    unittest.main()
