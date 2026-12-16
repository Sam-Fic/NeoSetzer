#!/usr/bin/env python3
# coding: utf-8

'''栅格预算：页面几何验收、降级尺寸与分配前拒绝。'''

import ast
import math
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from setzer.document.preview.preview_limits import (
    DISPLAY_MAX_RASTER_BYTES,
    MAX_PAGE_AREA_PT2,
    MAX_PAGE_SIDE_PT,
    RASTER_BYTES_PER_PIXEL,
    SELECTION_MAX_RASTER_BYTES,
    fit_raster_size,
    valid_page_size,
)


def _extract_function(relative_path, name, namespace):
    path = os.path.join(REPO, relative_path)
    tree = ast.parse(open(path, encoding='utf-8').read())
    function = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[function], type_ignores=[]), path, 'exec'),
         namespace)
    return namespace[name]


class PageSizeTest(unittest.TestCase):

    def test_accepts_normal_and_limit_pages(self):
        self.assertTrue(valid_page_size(595.28, 841.89))
        self.assertTrue(valid_page_size(MAX_PAGE_SIDE_PT, 1.0))
        self.assertTrue(valid_page_size(1800.0, 1440.0))
        # A1 / A0 是正常大幅面图纸，不能被面积上限误杀。
        self.assertTrue(valid_page_size(1683.78, 2383.94))
        self.assertTrue(valid_page_size(2383.94, 3370.39))

    def test_rejects_invalid_or_oversized_pages(self):
        self.assertFalse(valid_page_size(0, 10))
        self.assertFalse(valid_page_size(10, -1))
        self.assertFalse(valid_page_size(math.nan, 10))
        self.assertFalse(valid_page_size(10, math.inf))
        self.assertFalse(valid_page_size(MAX_PAGE_SIDE_PT + 1, 10))
        self.assertFalse(valid_page_size(MAX_PAGE_SIDE_PT, 2000.0))
        self.assertFalse(
            valid_page_size(MAX_PAGE_SIDE_PT, MAX_PAGE_SIDE_PT))
        self.assertLessEqual(2383.94 * 3370.39, MAX_PAGE_AREA_PT2)


class FitRasterSizeTest(unittest.TestCase):

    def test_fitting_raster_is_unchanged(self):
        width, height, scale, clamped = fit_raster_size(
            595.28, 841.89, 2.0, SELECTION_MAX_RASTER_BYTES)
        self.assertFalse(clamped)
        self.assertEqual((width, height, scale), (1190, 1683, 2.0))

    def test_oversized_raster_is_scaled_within_budget(self):
        width, height, scale, clamped = fit_raster_size(
            20000.0, 20000.0, 2.0, DISPLAY_MAX_RASTER_BYTES)
        self.assertTrue(clamped)
        self.assertLess(scale, 2.0)
        self.assertLessEqual(width * height * RASTER_BYTES_PER_PIXEL,
                             DISPLAY_MAX_RASTER_BYTES)
        self.assertAlmostEqual(width / height, 1.0, delta=0.001)

    def test_side_limit_applies_even_when_byte_budget_is_ample(self):
        width, height, scale, clamped = fit_raster_size(
            10000.0, 100.0, 2.0, 1024 * 1024 * 1024)
        self.assertTrue(clamped)
        self.assertLessEqual(max(width, height), 16384)
        self.assertLess(scale, 2.0)
        self.assertAlmostEqual(width / height, 100.0, delta=0.7)

    def test_invalid_inputs_return_none(self):
        self.assertIsNone(fit_raster_size(math.nan, 10, 2, 1024))
        self.assertIsNone(fit_raster_size(10, 10, 0, 1024))
        self.assertIsNone(fit_raster_size(10, 10, 2, 3))
        self.assertIsNone(fit_raster_size(-1, 10, 2, 1024))
        # 极小正数面积下溢 / 极大数面积溢出：返回 None，而不是除零或溢出。
        self.assertIsNone(fit_raster_size(1e-200, 1e-200, 2.0, 1024))
        self.assertIsNone(fit_raster_size(1e308, 1e308, 2.0, 1024))

    def test_extreme_finite_dimensions_do_not_raise(self):
        # 单边极大而面积仍有限：不能因 int(inf) 溢出。
        result = fit_raster_size(1e308, 1.0, 2.0, 1024)
        self.assertIsNotNone(result)
        width, height, scale, clamped = result
        self.assertTrue(clamped)
        self.assertLessEqual(width * height * RASTER_BYTES_PER_PIXEL, 1024)
        self.assertLess(scale, 2.0)
        # 极端宽高比但面积有限：保持返回有效栅格。
        result = fit_raster_size(1e300, 1e-300, 2.0, 1024)
        self.assertIsNotNone(result)
        width, height, scale, clamped = result
        self.assertTrue(clamped)
        self.assertLessEqual(width * height * RASTER_BYTES_PER_PIXEL, 1024)


class RenderLimitIntegrationTest(unittest.TestCase):

    def test_renderer_target_width_uses_bounded_size(self):
        source = 'setzer/document/preview/preview_page_renderer.py'
        namespace = {
            'fit_raster_size': fit_raster_size,
            'DISPLAY_MAX_RASTER_BYTES': DISPLAY_MAX_RASTER_BYTES,
        }
        _extract_function(source, 'page_render_size', namespace)
        function = _extract_function(source, 'bounded_page_width', namespace)
        expected = fit_raster_size(20000, 20000, 2, DISPLAY_MAX_RASTER_BYTES)[0]
        self.assertEqual(function(20000, 20000, 2), expected)
        self.assertLess(function(20000, 20000, 2), 20000 * 2)

    def test_render_geometry_uses_same_density_for_size_and_drawing(self):
        source = 'setzer/document/preview/preview_page_renderer.py'
        function = _extract_function(source, 'page_render_size', {
            'fit_raster_size': fit_raster_size,
            'DISPLAY_MAX_RASTER_BYTES': DISPLAY_MAX_RASTER_BYTES,
        })
        width, height, density = function(20000, 20000, 2, divisor=1)
        self.assertLess(density, 2)
        self.assertEqual(width, int(20000 * density))
        self.assertEqual(height, int(20000 * density))
        draft_width, _draft_height, draft_density = function(
            20000, 20000, 2, divisor=4)
        self.assertLessEqual(draft_width, width)
        self.assertLessEqual(draft_density, density)

    def test_export_refuses_before_allocating_surface(self):
        source = 'setzer/document/preview/preview_presenter.py'
        fake_cairo = mock.Mock()
        function = _extract_function(source, '_render_page_surface', {
            'cairo': fake_cairo,
            'math': math,
            'fit_raster_size': fit_raster_size,
            'DISPLAY_MAX_RASTER_BYTES': DISPLAY_MAX_RASTER_BYTES,
        })
        page = mock.Mock()
        page.get_size.return_value = (20000.0, 20000.0)
        document = SimpleNamespace(get_page=lambda number: page)
        presenter = SimpleNamespace(
            preview=SimpleNamespace(
                poppler_document=document, rotation=0, layout=None))
        self.assertEqual(function(presenter, 0, scale=100.0), (None, 0, 0))
        fake_cairo.ImageSurface.assert_not_called()
        page.render.assert_not_called()


if __name__ == '__main__':
    unittest.main()
