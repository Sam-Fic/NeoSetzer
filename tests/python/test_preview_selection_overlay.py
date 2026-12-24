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

'''分数缩放高亮叠层单测（preview_presenter 的 device 空间同映射路径）。

系统分数缩放（如 1.664X）下高亮条与文字错位、且随页码漂移的修复：
高亮不再画矢量矩形，而是栅格化进与页面纹理同尺寸的 device surface，
再用与 draw_rendered_page 逐字相同的 int(css)/surface scale 绘制；
draw_rendered_page 本身也改用 int(css) 精确映射消除 int 截断拉伸 δ。

两条高亮路径同一机制，坐标空间不同：
- 文字选择：points 空间，密度 scale×hidpi/divisor；
- synctex 正向同步（源码 → PDF 跳转）：已含 scale_factor 的 css 空间，
  密度 hidpi/divisor。

方法体经 AST 提取 exec（与 test_preview_resize_drawing 同模式），
注入 cairo 与 ColorManager 桩，不依赖 GTK 真实渲染。
'''

import ast
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import cairo

SRC = os.path.join(REPO, 'setzer', 'document', 'preview', 'preview_presenter.py')
_METHODS = ('draw_rendered_page', 'draw_text_selection_rectangles',
            'draw_synctex_rectangles', 'draw_search_rectangles',
            'draw_block_selection',
            '_paint_device_overlay', '_get_highlight_overlay',
            '_get_selection_overlay', '_get_synctex_overlay',
            '_get_search_overlay', '_get_block_overlay',
            '_get_area_overlay', 'draw_area_selection',
            'on_layout_changed', 'on_pdf_changed', 'on_rendered_pages_changed')


class _Color:
    red, green, blue, alpha = 0.0, 0.0, 1.0, 1.0


class _ColorManager:
    OPACITY_AREA_FILL = 0.16
    OPACITY_AREA_HIT = 0.30
    OPACITY_AREA_STROKE = 0.80

    @staticmethod
    def get_ui_color(name):
        return _Color()


def _load_methods():
    tree = ast.parse(open(SRC, encoding='utf-8').read())
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == 'PreviewPresenter')
    ns = {'cairo': cairo, 'ColorManager': _ColorManager}
    # 模块级常量（淡出 alpha 上限）也要注入，否则 exec 后的方法体 NameError。
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and getattr(node.targets[0], 'id', None) in (
                    '_SYNCTEX_HIGHLIGHT_MAX_ALPHA',
                    '_SEARCH_HIGHLIGHT_ALPHA',
                    '_SEARCH_CURRENT_HIGHLIGHT_ALPHA',
                    '_SEARCH_CURRENT_STROKE_ALPHA',
                    '_SEARCH_HIGHLIGHT_ALPHA_HC',
                    '_SEARCH_CURRENT_HIGHLIGHT_ALPHA_HC',
                    '_SEARCH_CURRENT_STROKE_ALPHA_HC',
                    '_SELECTION_HIGHLIGHT_ALPHA',
                    '_BLOCK_HIGHLIGHT_FILL_ALPHA',
                    '_BLOCK_HIGHLIGHT_STROKE_ALPHA')):
            ns[node.targets[0].id] = ast.literal_eval(node.value)
        if (isinstance(node, ast.FunctionDef)
                and node.name == '_search_highlight_alphas'):
            exec(compile(ast.Module(body=[node], type_ignores=[]), SRC, 'exec'), ns)
    for name in _METHODS:
        fn = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef) and n.name == name)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), SRC, 'exec'), ns)
    return ns


_NS = _load_methods()

# 分数 css 尺寸：int 截断 δ 显著（δ≈0.00125），放大旧映射误差便于断言。
CSS_W, CSS_H = 612.99, 792.99
SCALE = 2.0
HIDPI = 2
SW, SH = int(CSS_W) * HIDPI, int(CSS_H) * HIDPI  # 1224 × 1584，与真实渲染器一致
RECT = (50.0, 350.0, 150.0, 356.0)  # points（页高≈396pt），页底附近（δ 误差最大处）
# synctex 矩形同一区域，但坐标空间是已乘 scale_factor 的 canvas css。
SYNCTEX_RECT = SimpleNamespace(x=RECT[0] * SCALE, y=RECT[1] * SCALE,
                               width=(RECT[2] - RECT[0]) * SCALE,
                               height=(RECT[3] - RECT[1]) * SCALE)


def _layout():
    return SimpleNamespace(page_width_original=CSS_W, page_height_original=CSS_H,
                           scale_factor=SCALE, hidpi_factor=HIDPI,
                           visible_synctex_rectangles={},
                           get_page_original_size=lambda page: (CSS_W, CSS_H))


def _texture_with_marker():
    '''复刻 render_page_loop：白底 + 密度 scale×hidpi，RECT 处画黑标记。'''
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, SW, SH)
    ctx = cairo.Context(surf)
    ctx.set_source_rgba(1, 1, 1, 1)
    ctx.paint()
    ctx.scale(SCALE * HIDPI, SCALE * HIDPI)
    ctx.set_source_rgba(0, 0, 0, 1)
    ctx.rectangle(RECT[0], RECT[1], RECT[2] - RECT[0], RECT[3] - RECT[1])
    ctx.fill()
    return surf


def _presenter(textures):
    pres = SimpleNamespace(preview=SimpleNamespace(layout=_layout(),
                                                   text_selection_regions={0: [RECT]},
                                                   block_selection=None,
                           area_selection=None,
                           area_drag=None,
                           search_rectangles=[],
                           search_current_rectangle=None,
                           get_area_draw_data=lambda: None),
                           page_renderer=SimpleNamespace(rendered_pages=textures),
                           _selection_overlay_cache={},
                           _synctex_overlay_cache={},
                           _search_overlay_cache={},
                           _block_overlay_cache={},
                           _area_overlay_cache={},
                           _diff_overlay_cache={},
                           _current_time_factor=1.0)
    for name in _METHODS:
        setattr(pres, name, _NS[name].__get__(pres))
    return pres


def _target():
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, int(CSS_W) + 4, int(CSS_H) + 4)
    ctx = cairo.Context(surf)
    ctx.set_source_rgba(1, 1, 1, 1)
    ctx.paint()
    return surf, ctx


def _rows(surf, kind, y0, y1):
    '''在 x∈[RECT.x1×scale, RECT.x2×scale] 窗口内扫描首/末命中行。'''
    data = surf.get_data()
    stride = surf.get_stride()
    px0, px1 = int(RECT[0] * SCALE), int(RECT[2] * SCALE)
    top = bot = None
    for py in range(y0, y1):
        row = data[py * stride: py * stride + surf.get_width() * 4]
        hit = False
        for px in range(px0, px1):
            b, g, r, a = row[px * 4: px * 4 + 4]
            if kind == 'ink' and r < 200 and g < 200 and b < 200:
                hit = True
                break
            if kind == 'hl' and (r < 250 or g < 250) and b > 200:
                hit = True
                break
        if hit:
            if top is None:
                top = py
            bot = py + 1
    return top, bot


class SelectionOverlayMappingTest(unittest.TestCase):

    def test_highlight_aligns_with_texture_marker_at_fractional_css(self):
        '''核心契约：高亮与纹理文字逐像素同坐标（含 int 截断 δ 消除）。'''
        tex = _texture_with_marker()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        surf, ctx = _target()
        pres.draw_rendered_page(ctx, 0, pres.preview.layout)
        ink_t, ink_b = _rows(surf, 'ink', int(RECT[1] * SCALE) - 6,
                             int(RECT[3] * SCALE) + 6)
        surf2, ctx2 = _target()
        pres.draw_text_selection_rectangles(ctx2, 0, _Color())
        hl_t, hl_b = _rows(surf2, 'hl', int(RECT[1] * SCALE) - 6,
                           int(RECT[3] * SCALE) + 6)
        exact = int(RECT[1] * SCALE)  # 700，净映射 = points×scale 精确
        self.assertEqual(ink_t, exact)
        self.assertEqual(hl_t, exact)
        self.assertEqual(ink_t, hl_t)
        self.assertEqual(ink_b, hl_b)

    def test_overlay_same_size_as_texture(self):
        tex = _texture_with_marker()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        overlay = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        self.assertEqual((overlay.get_width(), overlay.get_height()), (SW, SH))

    def test_draw_restores_matrix(self):
        tex = _texture_with_marker()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        for method, args in (('draw_rendered_page', (0, pres.preview.layout)),
                             ('draw_text_selection_rectangles', (0, _Color()))):
            surf, ctx = _target()
            ctx.translate(17.5, 23.25)
            before = tuple(ctx.get_matrix())
            getattr(pres, method)(ctx, *args)
            self.assertEqual(tuple(ctx.get_matrix()), before)

    def test_fallback_vector_when_texture_missing(self):
        pres = _presenter({})
        surf, ctx = _target()
        pres.draw_text_selection_rectangles(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', int(RECT[1] * SCALE) - 6,
                        int(RECT[3] * SCALE) + 6)
        self.assertEqual(hl_t, int(RECT[1] * SCALE))
        self.assertEqual(pres._selection_overlay_cache, {})

    def test_no_color_or_no_regions_draws_nothing(self):
        tex = _texture_with_marker()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        surf, ctx = _target()
        pres.draw_text_selection_rectangles(ctx, 0, None)
        pres.preview.text_selection_regions = {}
        pres.draw_text_selection_rectangles(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', 0, surf.get_height())
        self.assertIsNone(hl_t)


class AreaOverlayTest(unittest.TestCase):

    def test_area_overlay_has_texture_size_and_reuses_cache(self):
        pres = _presenter({})
        selection = {'page': 0, 'rect': RECT,
                      'line_rects': [RECT], 'image_rects': []}
        a = pres._get_area_overlay(0, selection, pres.preview.layout, SW, SH)
        b = pres._get_area_overlay(0, selection, pres.preview.layout, SW, SH)
        self.assertIs(a, b)
        self.assertEqual((a.get_width(), a.get_height()), (SW, SH))

    def test_area_overlay_repaint_clears_old_bounds(self):
        pres = _presenter({})
        layout = pres.preview.layout
        first = {'page': 0, 'rect': RECT, 'line_rects': [RECT],
                 'image_rects': []}
        a = pres._get_area_overlay(0, first, layout, SW, SH)
        moved = (RECT[0], RECT[1] + 40, RECT[2], RECT[3] + 40)
        second = {'page': 0, 'rect': moved, 'line_rects': [moved],
                  'image_rects': []}
        b = pres._get_area_overlay(0, second, layout, SW, SH)
        self.assertIs(a, b)
        data = b.get_data()
        stride = b.get_stride()
        px = int((RECT[0] + 10) * SCALE * HIDPI)
        old_row = int((RECT[1] + 2) * SCALE * HIDPI)
        new_row = int((moved[1] + 2) * SCALE * HIDPI)
        old_pixel = bytes(data[old_row * stride + px * 4:
                               old_row * stride + px * 4 + 3])
        new_pixel = bytes(data[new_row * stride + px * 4:
                               new_row * stride + px * 4 + 3])
        self.assertEqual(old_pixel, b'\x00\x00\x00')
        self.assertNotEqual(new_pixel, b'\x00\x00\x00')

    def test_area_draw_only_for_own_page(self):
        pres = _presenter({})
        selection = {'page': 1, 'rect': RECT,
                      'line_rects': [RECT], 'image_rects': []}
        pres.preview.get_area_draw_data = lambda: selection
        surf, ctx = _target()
        pres.draw_area_selection(ctx, 0, _Color())
        self.assertEqual(pres._area_overlay_cache, {})


class SelectionOverlayCacheTest(unittest.TestCase):

    def test_same_key_reuses_surface(self):
        pres = _presenter({})
        a = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        b = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        self.assertIs(a, b)

    def test_changed_rects_reuses_surface_but_repaints(self):
        pres = _presenter({})
        a = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        moved = (RECT[0], RECT[1] + 20, RECT[2], RECT[3] + 20)
        b = pres._get_selection_overlay(0, [moved], pres.preview.layout, SW, SH)
        self.assertIs(a, b)  # 尺寸不变复用同一 surface，仅重绘
        data = b.get_data()
        stride = b.get_stride()
        old_row = int(RECT[1] * SCALE * HIDPI)
        new_row = int((RECT[1] + 20) * SCALE * HIDPI)
        px = int(RECT[0] * SCALE * HIDPI) + 4
        self.assertEqual(bytes(data[old_row * stride + px * 4: old_row * stride + px * 4 + 3]),
                         b'\x00\x00\x00')  # CLEAR 后旧位置透明
        self.assertNotEqual(bytes(data[new_row * stride + px * 4: new_row * stride + px * 4 + 3]),
                            b'\x00\x00\x00')

    def test_changed_size_allocates_new_surface(self):
        pres = _presenter({})
        a = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        b = pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW // 4, SH // 4)
        self.assertIsNot(a, b)
        self.assertEqual((b.get_width(), b.get_height()), (SW // 4, SH // 4))

    def test_layout_changed_clears_cache(self):
        pres = _presenter({})
        pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        pres._get_synctex_overlay(0, [SYNCTEX_RECT], pres.preview.layout, SW, SH)
        pres._get_search_overlay(0, [SYNCTEX_RECT], [], pres.preview.layout, SW, SH)
        pres._get_block_overlay(0, RECT, pres.preview.layout, SW, SH)
        area = {'page': 0, 'rect': RECT, 'line_rects': [RECT], 'image_rects': []}
        pres._get_area_overlay(0, area, pres.preview.layout, SW, SH)
        pres.preview.layout = None
        pres.view = SimpleNamespace(
            drawing_area=SimpleNamespace(set_content_width=lambda v: None,
                                         set_content_height=lambda v: None),
            content=SimpleNamespace(queue_draw=lambda: None))
        pres.on_layout_changed(pres.preview)
        self.assertEqual(pres._selection_overlay_cache, {})
        self.assertEqual(pres._synctex_overlay_cache, {})
        self.assertEqual(pres._search_overlay_cache, {})
        self.assertEqual(pres._block_overlay_cache, {})
        self.assertEqual(pres._area_overlay_cache, {})

    def test_pdf_changed_clears_cache(self):
        pres = _presenter({})
        pres._get_selection_overlay(0, [RECT], pres.preview.layout, SW, SH)
        pres._get_synctex_overlay(0, [SYNCTEX_RECT], pres.preview.layout, SW, SH)
        pres._get_search_overlay(0, [SYNCTEX_RECT], [], pres.preview.layout, SW, SH)
        pres._get_block_overlay(0, RECT, pres.preview.layout, SW, SH)
        pres.preview.poppler_document = None
        pres.show_blank_slate = lambda: None
        pres.view = SimpleNamespace(hide_pdf_load_failed=lambda: None,
                                    cancel_page_indicator_timer=lambda: None,
                                    is_page_indicator_visible=lambda: False)
        pres.on_pdf_changed(pres.preview)
        self.assertEqual(pres._selection_overlay_cache, {})
        self.assertEqual(pres._area_overlay_cache, {})
        self.assertEqual(pres._synctex_overlay_cache, {})
        self.assertEqual(pres._search_overlay_cache, {})
        self.assertEqual(pres._block_overlay_cache, {})
        self.assertEqual(pres._area_overlay_cache, {})


class OverlayEvictionTest(unittest.TestCase):

    def test_overlays_follow_rendered_page_eviction(self):
        pres = _presenter({})
        pres.view = SimpleNamespace(drawing_area=SimpleNamespace(queue_draw=lambda: None))
        cache_names = (
            '_selection_overlay_cache', '_synctex_overlay_cache',
            '_search_overlay_cache', '_block_overlay_cache',
            '_area_overlay_cache', '_diff_overlay_cache')
        for name in cache_names:
            cache = getattr(pres, name)
            cache[0] = ('old-page-0',)
            cache[1] = ('current-page-1',)

        renderer = SimpleNamespace(
            rendered_pages={1: ['texture']},
            visible_pages=[1, 1],
            visible_pages_additional=[1, 1],
            _pending_page_renders={})
        pres.on_rendered_pages_changed(renderer)

        for name in cache_names:
            cache = getattr(pres, name)
            self.assertNotIn(0, cache, name)
            self.assertIn(1, cache, name)

    def test_visible_and_pending_pages_keep_overlay_before_texture_arrives(self):
        pres = _presenter({})
        pres.view = SimpleNamespace(drawing_area=SimpleNamespace(queue_draw=lambda: None))
        cache_names = (
            '_selection_overlay_cache', '_synctex_overlay_cache',
            '_search_overlay_cache', '_block_overlay_cache',
            '_area_overlay_cache', '_diff_overlay_cache')
        for name in cache_names:
            cache = getattr(pres, name)
            cache[0] = ('far-away-page',)
            cache[5] = ('visible-page-without-texture',)
            cache[9] = ('pending-page-without-texture',)

        renderer = SimpleNamespace(
            rendered_pages={},
            visible_pages=[5, 5],
            visible_pages_additional=[5, 6],
            _pending_page_renders={9: ('target', True)})
        pres.on_rendered_pages_changed(renderer)

        for name in cache_names:
            cache = getattr(pres, name)
            self.assertNotIn(0, cache, name)
            self.assertIn(5, cache, name)
            self.assertIn(9, cache, name)


class SynctexOverlayMappingTest(unittest.TestCase):
    '''正向同步（源码 → PDF 跳转）高亮与文字纹理逐像素对齐。'''

    def _pres(self):
        tex = _texture_with_marker()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        pres.preview.layout.visible_synctex_rectangles = {0: [SYNCTEX_RECT]}
        return pres

    def test_synctex_highlight_aligns_with_texture_marker(self):
        pres = self._pres()
        y0 = int(SYNCTEX_RECT.y) - 6
        y1 = int(SYNCTEX_RECT.y + SYNCTEX_RECT.height) + 6

        surf, ctx = _target()
        pres.draw_rendered_page(ctx, 0, pres.preview.layout)
        ink_t, ink_b = _rows(surf, 'ink', y0, y1)

        surf2, ctx2 = _target()
        pres.draw_synctex_rectangles(ctx2, 0, _Color())
        hl_t, hl_b = _rows(surf2, 'hl', y0, y1)

        self.assertIsNotNone(ink_t)
        self.assertEqual(ink_t, hl_t)
        self.assertEqual(ink_b, hl_b)

    def test_synctex_draw_restores_matrix_and_operator(self):
        pres = self._pres()
        surf, ctx = _target()
        ctx.translate(17.5, 23.25)
        before = tuple(ctx.get_matrix())
        pres.draw_synctex_rectangles(ctx, 0, _Color())
        self.assertEqual(tuple(ctx.get_matrix()), before)
        self.assertEqual(ctx.get_operator(), cairo.Operator.OVER)

    def test_synctex_no_draw_when_faded_out(self):
        pres = self._pres()
        pres._current_time_factor = 0.0
        surf, ctx = _target()
        pres.draw_synctex_rectangles(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', 0, surf.get_height())
        self.assertIsNone(hl_t)
        self.assertEqual(pres._synctex_overlay_cache, {})

    def test_synctex_fallback_vector_when_texture_missing(self):
        pres = _presenter({})
        pres.preview.layout.visible_synctex_rectangles = {0: [SYNCTEX_RECT]}
        surf, ctx = _target()
        pres.draw_synctex_rectangles(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', int(SYNCTEX_RECT.y) - 6,
                        int(SYNCTEX_RECT.y + SYNCTEX_RECT.height) + 6)
        self.assertEqual(hl_t, int(SYNCTEX_RECT.y))
        self.assertEqual(pres._synctex_overlay_cache, {})

    def test_synctex_overlay_cache_ignores_time_factor(self):
        pres = self._pres()
        layout = pres.preview.layout
        a = pres._get_synctex_overlay(0, [SYNCTEX_RECT], layout, SW, SH)
        pres._current_time_factor = 0.4
        b = pres._get_synctex_overlay(0, [SYNCTEX_RECT], layout, SW, SH)
        self.assertIs(a, b)

    def test_synctex_overlay_same_size_as_texture(self):
        pres = self._pres()
        overlay = pres._get_synctex_overlay(0, [SYNCTEX_RECT], pres.preview.layout, SW, SH)
        self.assertEqual((overlay.get_width(), overlay.get_height()), (SW, SH))

    def test_overlay_caches_are_independent(self):
        '''同页文字选择与 synctex 高亮各用一份缓存，互不覆盖。'''
        pres = _presenter({})
        layout = pres.preview.layout
        sel = pres._get_selection_overlay(0, [RECT], layout, SW, SH)
        syn = pres._get_synctex_overlay(0, [SYNCTEX_RECT], layout, SW, SH)
        self.assertIsNot(sel, syn)
        self.assertIs(pres._get_selection_overlay(0, [RECT], layout, SW, SH), sel)
        self.assertIs(pres._get_synctex_overlay(0, [SYNCTEX_RECT], layout, SW, SH), syn)


class SearchOverlayMappingTest(unittest.TestCase):
    '''PDF 内查找命中高亮与文字纹理逐像素对齐，且独立于 SyncTeX 淡出。'''

    def _pres(self, with_texture=True):
        pres = _presenter({})
        if with_texture:
            tex = _texture_with_marker()
            pres.page_renderer.rendered_pages = {
                0: [tex, int(CSS_W), int(CSS_H), 1, None]}
        pres.preview.layout.search_rectangles = {0: [SYNCTEX_RECT]}
        pres.preview.layout.search_current_rectangles = {}
        pres.preview.search_rectangles = [{'page': 1}]
        return pres

    def test_search_highlight_aligns_with_texture_marker(self):
        pres = self._pres()
        y0 = int(SYNCTEX_RECT.y) - 6
        y1 = int(SYNCTEX_RECT.y + SYNCTEX_RECT.height) + 6

        surf, ctx = _target()
        pres.draw_rendered_page(ctx, 0, pres.preview.layout)
        ink_t, ink_b = _rows(surf, 'ink', y0, y1)

        surf2, ctx2 = _target()
        pres.draw_search_rectangles(ctx2, 0, _Color())
        hl_t, hl_b = _rows(surf2, 'hl', y0, y1)

        self.assertIsNotNone(ink_t)
        self.assertEqual(ink_t, hl_t)
        self.assertEqual(ink_b, hl_b)

    def test_search_fallback_vector_when_texture_missing(self):
        pres = self._pres(with_texture=False)
        surf, ctx = _target()
        pres.draw_search_rectangles(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', int(SYNCTEX_RECT.y) - 6,
                        int(SYNCTEX_RECT.y + SYNCTEX_RECT.height) + 6)
        self.assertEqual(hl_t, int(SYNCTEX_RECT.y))
        self.assertEqual(pres._search_overlay_cache, {})

    def test_search_overlay_independent_from_synctex(self):
        pres = self._pres()
        layout = pres.preview.layout
        syn = pres._get_synctex_overlay(0, [SYNCTEX_RECT], layout, SW, SH)
        search = pres._get_search_overlay(0, [SYNCTEX_RECT], [], layout, SW, SH)
        self.assertIsNot(syn, search)
        self.assertIs(pres._get_search_overlay(
            0, [SYNCTEX_RECT], [], layout, SW, SH), search)

    def test_current_search_match_is_distinct_from_other_matches(self):
        pres = self._pres()
        surf, ctx = _target()
        pres.draw_search_rectangles(ctx, 0, _Color())
        center = (int(SYNCTEX_RECT.x + SYNCTEX_RECT.width / 2),
                  int(SYNCTEX_RECT.y + SYNCTEX_RECT.height / 2))
        data = surf.get_data()
        offset = center[1] * surf.get_stride() + center[0] * 4
        base_pixel = tuple(data[offset:offset + 3])

        pres.preview.layout.search_current_rectangles = {0: [SYNCTEX_RECT]}
        pres._search_overlay_cache = {}
        surf2, ctx2 = _target()
        pres.draw_search_rectangles(ctx2, 0, _Color())
        data2 = surf2.get_data()
        offset2 = center[1] * surf2.get_stride() + center[0] * 4
        current_pixel = tuple(data2[offset2:offset2 + 3])
        self.assertNotEqual(base_pixel, current_pixel)


class BlockOverlayMappingTest(unittest.TestCase):
    '''块选择高亮（AI 批注块吸附）同样走 device 叠层，含 1px 描边。'''

    def _pres(self, with_texture=True):
        pres = _presenter({})
        if with_texture:
            tex = _texture_with_marker()
            pres.page_renderer.rendered_pages = {0: [tex, int(CSS_W), int(CSS_H), 1, None]}
        pres.preview.block_selection = {'page': 0, 'rect': RECT, 'kind': 'block'}
        return pres

    def test_block_highlight_aligns_with_texture_marker(self):
        pres = self._pres()
        y0 = int(RECT[1] * SCALE) - 6
        y1 = int(RECT[3] * SCALE) + 6

        surf, ctx = _target()
        pres.draw_rendered_page(ctx, 0, pres.preview.layout)
        ink_t, ink_b = _rows(surf, 'ink', y0, y1)

        surf2, ctx2 = _target()
        pres.draw_block_selection(ctx2, 0, _Color())
        hl_t, hl_b = _rows(surf2, 'hl', y0, y1)

        # 描边中线落在矩形边界上（1 css px = 4 device px），上下各溢 2px。
        self.assertLessEqual(abs(hl_t - ink_t), 3)
        self.assertLessEqual(abs(hl_b - ink_b), 3)
        self.assertNotEqual(pres._block_overlay_cache, {})

    def test_block_draw_restores_matrix_and_operator(self):
        pres = self._pres()
        surf, ctx = _target()
        ctx.translate(11.25, 7.5)
        before = tuple(ctx.get_matrix())
        pres.draw_block_selection(ctx, 0, _Color())
        self.assertEqual(tuple(ctx.get_matrix()), before)
        self.assertEqual(ctx.get_operator(), cairo.Operator.OVER)

    def test_block_fallback_vector_when_texture_missing(self):
        pres = self._pres(with_texture=False)
        surf, ctx = _target()
        pres.draw_block_selection(ctx, 0, _Color())
        hl_t, hl_b = _rows(surf, 'hl', int(RECT[1] * SCALE) - 6,
                           int(RECT[3] * SCALE) + 6)
        # 矢量描边以边界为中心，1px 线宽向上溢 ≤1px。
        self.assertLessEqual(abs(hl_t - int(RECT[1] * SCALE)), 1)
        self.assertEqual(pres._block_overlay_cache, {})
        self.assertEqual(pres._area_overlay_cache, {})

    def test_block_overlay_same_size_as_texture_and_cached(self):
        pres = self._pres()
        layout = pres.preview.layout
        a = pres._get_block_overlay(0, RECT, layout, SW, SH)
        b = pres._get_block_overlay(0, RECT, layout, SW, SH)
        self.assertEqual((a.get_width(), a.get_height()), (SW, SH))
        self.assertIs(a, b)

    def test_block_overlay_cache_key_tracks_theme_color(self):
        pres = self._pres(with_texture=False)
        layout = pres.preview.layout
        red = SimpleNamespace(red=1.0, green=0.0, blue=0.0, alpha=1.0)
        blue = SimpleNamespace(red=0.0, green=0.0, blue=1.0, alpha=1.0)
        with mock.patch.object(_ColorManager, 'get_ui_color', return_value=red):
            pres._get_block_overlay(0, RECT, layout, SW, SH)
            red_key = pres._block_overlay_cache[0][1]
        with mock.patch.object(_ColorManager, 'get_ui_color', return_value=blue):
            pres._get_block_overlay(0, RECT, layout, SW, SH)
            blue_key = pres._block_overlay_cache[0][1]
        self.assertNotEqual(red_key, blue_key)
        self.assertIn((1.0, 0.0, 0.0), red_key)
        self.assertIn((0.0, 0.0, 1.0), blue_key)

    def test_block_not_drawn_for_other_page(self):
        pres = self._pres()
        pres.preview.block_selection = {'page': 1, 'rect': RECT, 'kind': 'block'}
        surf, ctx = _target()
        pres.draw_block_selection(ctx, 0, _Color())
        hl_t, _ = _rows(surf, 'hl', 0, surf.get_height())
        self.assertIsNone(hl_t)


if __name__ == '__main__':
    unittest.main()