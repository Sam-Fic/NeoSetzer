#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 批注角标纯几何测试。'''

import math
import unittest

from setzer.document.ai_annotations import annotation_badge
from setzer.document.preview import annotation_geometry as geometry


class _RecordingContext:

    def __init__(self):
        self.arcs = []
        self.closed = False

    def new_sub_path(self):
        pass

    def arc(self, *args):
        self.arcs.append(args)

    def close_path(self):
        self.closed = True


class SharedBadgeStyleTest(unittest.TestCase):

    def test_compact_pill_constants_are_shared(self):
        self.assertEqual(annotation_badge.BADGE_HEIGHT, 16)
        self.assertEqual(annotation_badge.BADGE_MIN_WIDTH, 20)
        self.assertEqual(annotation_badge.BADGE_RADIUS, 8)
        self.assertEqual(annotation_badge.BADGE_HORIZONTAL_PADDING, 6)
        self.assertEqual(annotation_badge.BADGE_GAP, 2)
        self.assertEqual(geometry.DEFAULT_BADGE_SIZE,
                         (annotation_badge.BADGE_MIN_WIDTH,
                          annotation_badge.BADGE_HEIGHT))

    def test_rounded_path_uses_shared_pill_geometry(self):
        ctx = _RecordingContext()
        annotation_badge.rounded_badge_path(ctx, 10, 20, 24, 16)
        self.assertEqual(len(ctx.arcs), 4)
        self.assertTrue(all(arc[2] == 8 for arc in ctx.arcs))
        self.assertTrue(ctx.closed)

    def test_width_grows_for_multi_digit_numbers(self):
        self.assertEqual(annotation_badge.badge_width(8), 20)
        self.assertEqual(annotation_badge.badge_width(24), 36)
        self.assertEqual(annotation_badge.badge_height(14), 16)
        self.assertEqual(annotation_badge.badge_height(28), 28)

    def test_single_digit_is_capsule_not_circle_at_any_font_height(self):
        for text_height in (14, 16, 18, 22):
            width, height = annotation_badge.badge_size(8, text_height)
            self.assertGreater(width, height)
            ctx = _RecordingContext()
            annotation_badge.rounded_badge_path(ctx, 0, 0, width, height)
            self.assertTrue(all(arc[2] == height / 2 for arc in ctx.arcs))


class SynctexConversionTest(unittest.TestCase):

    def test_v_is_bottom_edge_and_top_is_v_minus_height(self):
        rectangle = {'page': 2, 'h': 10.0, 'v': 80.0,
                     'width': 30.0, 'height': 12.0}
        self.assertEqual(geometry.synctex_rectangle_to_topdown(rectangle),
                         (10.0, 68.0, 40.0, 80.0))


class RotationTest(unittest.TestCase):

    def test_all_quarter_turns_keep_point_inside_displayed_page(self):
        expected = {
            0: (20.0, 40.0),
            90: (160.0, 20.0),
            180: (380.0, 160.0),
            270: (40.0, 380.0),
        }
        for rotation, point in expected.items():
            with self.subTest(rotation=rotation):
                actual = geometry.original_point_to_page_local(
                    (10, 20), (200, 100), rotation, 2.0)
                self.assertAlmostEqual(actual[0], point[0])
                self.assertAlmostEqual(actual[1], point[1])

    def test_inverse_round_trip_for_all_quarter_turns_and_mixed_sizes(self):
        for page_size in ((200, 100), (300, 500)):
            for rotation in (0, 90, 180, 270):
                for point in ((0, 0), (10, 20), (page_size[0], page_size[1])):
                    with self.subTest(page_size=page_size, rotation=rotation, point=point):
                        local = geometry.original_point_to_page_local(
                            point, page_size, rotation, 1.75)
                        restored = geometry.page_local_to_original_point(
                            local, page_size, rotation, 1.75)
                        self.assertAlmostEqual(restored[0], point[0])
                        self.assertAlmostEqual(restored[1], point[1])

    def test_mixed_page_size_uses_target_page_not_first_page(self):
        point = geometry.original_point_to_page_local(
            (5, 10), (300, 500), 90, 1.0)
        self.assertAlmostEqual(point[0], 490.0)
        self.assertAlmostEqual(point[1], 5.0)


class BadgeLayoutTest(unittest.TestCase):

    def test_same_anchor_badges_do_not_overlap(self):
        markers = [
            {'page': 0, 'rect': (100, 100, 120, 110),
             'number': 2, 'annotation_id': 2},
            {'page': 0, 'rect': (100, 100, 120, 110),
             'number': 1, 'annotation_id': 1},
        ]
        laid_out = geometry.layout_badges(
            markers, [(300, 400)], 0, 1.0)
        self.assertEqual(len(laid_out), 2)
        first, second = laid_out
        self.assertFalse(geometry._overlaps(
            first['badge_rect'], second['badge_rect']))
        for marker in laid_out:
            self.assertTrue(geometry._inside(
                marker['badge_rect'], 300, 400))

    def test_hit_test_uses_canvas_rect(self):
        marker = {'canvas_rect': (100, 200, 20, 20)}
        self.assertIs(geometry.hit_test_badges([marker], 110, 210), marker)
        self.assertIsNone(geometry.hit_test_badges([marker], 121, 210))

    def test_long_pdf_coordinates_stay_finite_and_inside_page(self):
        marker = {'page': 0, 'rect': (100, 45000, 120, 45010),
                  'number': 12, 'annotation_id': 1}
        laid_out = geometry.layout_badges(
            [marker], [(600, 50000)], 0, 4.0)
        self.assertEqual(len(laid_out), 1)
        left, top, width, height = laid_out[0]['badge_rect']
        self.assertGreater(top, 32767)
        self.assertTrue(all(math.isfinite(value)
                            for value in (left, top, width, height)))
        self.assertTrue(geometry._inside(
            laid_out[0]['badge_rect'], 2400, 200000))

        canvas_marker = {'canvas_rect': (left + 100, top + 40000,
                                         width, height)}
        self.assertIs(geometry.hit_test_badges(
            [canvas_marker], left + width / 2 + 100,
            top + height / 2 + 40000), canvas_marker)

    def test_out_of_page_anchor_is_clamped_into_page(self):
        # compare 的 bbox x1 超页时锚点会在页外：钳回右边界，角标仍贴右侧，
        # 而不是全部候选落空后被兜底扫描堆到页左上。
        markers = [
            {'page': 0, 'rect': (2284.0, 78.0),
             'number': 13, 'annotation_id': 13},
            {'page': 0, 'rect': (1378.0, 120.0),
             'number': 14, 'annotation_id': 14},
        ]
        laid_out = geometry.layout_badges(
            markers, [(595.0, 842.0)], 0, 1.0)
        self.assertEqual(len(laid_out), 2)
        for marker in laid_out:
            self.assertTrue(geometry._inside(
                marker['badge_rect'], 595.0, 842.0))
            self.assertGreater(marker['badge_rect'][0], 595.0 / 2)
        self.assertFalse(geometry._overlaps(
            laid_out[0]['badge_rect'], laid_out[1]['badge_rect']))

    def test_out_of_range_page_is_ignored(self):
        self.assertEqual(geometry.layout_badges(
            [{'page': 3, 'rect': (0, 0, 10, 10)}],
            [(100, 100)], 0, 1.0), [])


if __name__ == '__main__':
    unittest.main()
