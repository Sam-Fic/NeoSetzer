#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 主题配色：灰阶随主题翻转，彩色内容保留色相。'''

import colorsys
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk

from setzer.document.preview.preview_page_renderer import PreviewPageRenderer


def _rgba(red, green, blue, alpha=1):
    # Older PyGObject versions ignore the arguments of Gdk.RGBA().
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = red, green, blue, alpha
    return color


DARK = (_rgba(1, 1, 1), _rgba(30 / 255, 30 / 255, 30 / 255))
LIGHT = (_rgba(0, 0, 0, 0.8), _rgba(1, 1, 1))


def _recolor(rgb, colors=DARK):
    '''单色 surface 重新着色并合成到底色上，返回最终可见的 RGB。'''
    # 高 40 行：跨越 32 行的分块边界。
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 5, 40)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(*(c / 255 for c in rgb))
    ctx.paint()
    surface.flush()
    renderer = object.__new__(PreviewPageRenderer)
    page = renderer._apply_theme_recolor(surface, colors)

    target = cairo.ImageSurface(cairo.FORMAT_ARGB32, 5, 40)
    ctx = cairo.Context(target)
    ctx.set_source_rgb(colors[1].red, colors[1].green, colors[1].blue)
    ctx.paint()
    ctx.set_source_surface(page, 0, 0)
    ctx.paint()
    target.flush()
    data = bytes(target.get_data())
    pixels = {data[i:i + 4] for i in range(0, len(data), 4)}
    assert len(pixels) == 1, pixels
    blue, green, red, _alpha = pixels.pop()
    return red, green, blue


def _hue(rgb):
    return colorsys.rgb_to_hls(*(c / 255 for c in rgb))[0]


class PreviewRecolorTest(unittest.TestCase):

    def _assert_close(self, actual, expected, delta=2):
        for a, b in zip(actual, expected):
            self.assertAlmostEqual(a, b, delta=delta)

    def test_paper_and_text_follow_theme(self):
        self._assert_close(_recolor((255, 255, 255)), (30, 30, 30))
        self._assert_close(_recolor((0, 0, 0)), (255, 255, 255))
        self._assert_close(_recolor((0, 0, 0), LIGHT), (51, 51, 51))

    def test_plot_colors_keep_their_hue(self):
        for rgb in ((31, 119, 180), (255, 127, 14), (44, 160, 44),
                    (214, 39, 40), (148, 103, 189)):
            with self.subTest(rgb):
                result = _recolor(rgb)
                self.assertGreater(max(result) - min(result), 60)
                self.assertAlmostEqual(_hue(result), _hue(rgb), delta=0.05)

    def test_brightness_is_flipped(self):
        self.assertGreater(sum(_recolor((0, 0, 128))), 3 * 128)
        self.assertLess(sum(_recolor((255, 255, 200))), 3 * 128)

    def test_nearly_gray_matches_gray(self):
        # 抗锯齿边缘会从灰阶过渡到彩色，两条路径不能有可见跳变。
        for level in range(0, 255, 15):
            with self.subTest(level):
                self._assert_close(_recolor((level, level, level + 1)),
                                   _recolor((level, level, level)), delta=3)


if __name__ == '__main__':
    unittest.main()
