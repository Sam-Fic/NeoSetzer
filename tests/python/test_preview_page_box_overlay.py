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

'''页面底色/描边与纹理同映射回归测试。

分数缩放下矢量页框与纹理/浮层存在约 0.1% 相对偏差并随页码累积，
表现为页码徽章逐页上浮、正文贴近页顶。修复后页框栅格化进与纹理同尺寸
同映射的 device surface，页面矩形边界（含 border_width 外扩）必须与
draw_rendered_page 映射的 int(css) 页面矩形逐像素一致。
'''

import ast
import os
import sys
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import cairo

SRC = os.path.join(REPO, 'setzer', 'document', 'preview', 'preview_presenter.py')
_METHODS = ('draw_page_background_and_outline', '_draw_page_box_device',
            'draw_rendered_page', 'on_layout_changed')


def _load_methods():
    tree = ast.parse(open(SRC, encoding='utf-8').read())
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == 'PreviewPresenter')
    ns = {'cairo': cairo}
    for name in _METHODS:
        fn = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef) and n.name == name)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), SRC, 'exec'), ns)
    return ns


_NS = _load_methods()

CSS_W, CSS_H = 612.99, 792.99
HIDPI = 2
SW, SH = int(CSS_W) * HIDPI, int(CSS_H) * HIDPI
BORDER = 3
BORDER_RGBA = (0.8, 0.1, 0.1, 1.0)
BG_RGBA = (0.1, 0.6, 0.2, 1.0)
OFFSET = 10


def _color(rgba):
    return SimpleNamespace(red=rgba[0], green=rgba[1], blue=rgba[2], alpha=rgba[3])


def _layout(rotation=0):
    return SimpleNamespace(border_width=BORDER, rotation=rotation,
                           get_page_original_size=lambda page: (CSS_W, CSS_H))


def _texture():
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, SW, SH)
    ctx = cairo.Context(surf)
    ctx.set_source_rgba(1, 1, 1, 1)
    ctx.paint()
    ctx.set_source_rgba(0, 0, 0, 1)
    ctx.rectangle(0, 0, 4, 4)
    ctx.fill()
    return surf


def _presenter(textures, cache=None):
    pres = SimpleNamespace(
        preview=SimpleNamespace(layout=_layout()),
        page_renderer=SimpleNamespace(rendered_pages=textures),
        _page_box_cache={} if cache is None else cache)
    for name in _METHODS:
        setattr(pres, name, _NS[name].__get__(pres))
    return pres


def _target(width=700, height=850):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surf)
    ctx.set_source_rgba(0.25, 0.25, 0.25, 1)
    ctx.paint()
    ctx.translate(OFFSET, OFFSET)
    return surf, ctx


def _pixel(surf, x, y):
    data = surf.get_data()
    stride = surf.get_stride()
    b, g, r, a = data[y * stride + x * 4: y * stride + x * 4 + 4]
    return (round(r / 255.0, 2), round(g / 255.0, 2),
            round(b / 255.0, 2), a / 255.0)


class PageBoxDeviceMappingTest(unittest.TestCase):

    def test_page_box_uses_texture_device_mapping(self):
        tex = _texture()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        layout = pres.preview.layout
        surf, ctx = _target()
        before = tuple(ctx.get_matrix())
        pres.draw_page_background_and_outline(
            ctx, layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_W, CSS_H, 0)
        self.assertEqual(tuple(ctx.get_matrix()), before)
        self.assertEqual(ctx.get_operator(), cairo.Operator.OVER)
        # 页内矩形 = int(css) CSS（与纹理同映射），描边向外扩 border_width。
        self.assertEqual(_pixel(surf, OFFSET - BORDER, 100)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET - 1, 100)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET, 100)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET + int(CSS_W) - 1, 100)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET + int(CSS_W), 100)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET + int(CSS_W) + BORDER - 1, 100)[:3],
                         BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET + int(CSS_W) + BORDER, 100)[:3],
                         (0.25, 0.25, 0.25))
        self.assertEqual(_pixel(surf, 100, OFFSET - BORDER)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + int(CSS_H) - 1)[:3],
                         BG_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + int(CSS_H))[:3],
                         BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + int(CSS_H) + BORDER)[:3],
                         (0.25, 0.25, 0.25))

    def test_texture_and_box_edges_align_after_draw(self):
        tex = _texture()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        layout = pres.preview.layout
        surf, ctx = _target()
        pres.draw_page_background_and_outline(
            ctx, layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_W, CSS_H, 0)
        pres.draw_rendered_page(ctx, 0, layout)
        # 纹理左上角标记落在页内第一个设备像素，紧贴描边内侧。
        self.assertEqual(_pixel(surf, OFFSET, OFFSET)[:3], (0.0, 0.0, 0.0))
        self.assertEqual(_pixel(surf, OFFSET - 1, OFFSET)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET, OFFSET - 1)[:3], BORDER_RGBA[:3])

    def test_falls_back_to_vector_when_texture_missing(self):
        pres = _presenter({})
        layout = pres.preview.layout
        surf, ctx = _target()
        pres.draw_page_background_and_outline(
            ctx, layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_W, CSS_H, 0)
        self.assertEqual(_pixel(surf, OFFSET - 1, 100)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET, 100)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + int(CSS_H) - 1)[:3],
                         BG_RGBA[:3])
        self.assertEqual(pres._page_box_cache, {})

    def test_rotation_90_swaps_displayed_box_dimensions(self):
        tex = _texture()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None]})
        pres.preview.layout = _layout(rotation=90)
        surf, ctx = _target(width=850, height=700)
        pres.draw_page_background_and_outline(
            ctx, pres.preview.layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_H, CSS_W, 0)
        width = int(CSS_H)
        height = int(CSS_W)
        self.assertEqual(_pixel(surf, OFFSET + width - 1, 100)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, OFFSET + width, 100)[:3], BORDER_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + height - 1)[:3], BG_RGBA[:3])
        self.assertEqual(_pixel(surf, 100, OFFSET + height)[:3], BORDER_RGBA[:3])

    def test_cache_shared_across_pages_and_invalidated_by_color(self):
        tex = _texture()
        pres = _presenter({0: [tex, int(CSS_W), int(CSS_H), 1, None],
                           1: [tex, int(CSS_W), int(CSS_H), 1, None]})
        layout = pres.preview.layout
        _, ctx = _target()
        pres.draw_page_background_and_outline(
            ctx, layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_W, CSS_H, 0)
        pres.draw_page_background_and_outline(
            ctx, layout, _color(BORDER_RGBA), _color(BG_RGBA),
            CSS_W, CSS_H, 1)
        self.assertEqual(len(pres._page_box_cache), 1)
        surf2, ctx2 = _target()
        new_border = (0.1, 0.2, 0.9, 1.0)
        pres.draw_page_background_and_outline(
            ctx2, layout, _color(new_border), _color(BG_RGBA),
            CSS_W, CSS_H, 0)
        self.assertEqual(len(pres._page_box_cache), 2)
        self.assertEqual(_pixel(surf2, OFFSET - 1, 100)[:3], new_border[:3])

    def test_layout_change_clears_page_box_cache(self):
        pres = _presenter({})
        pres.preview.layout = None
        pres._page_box_cache = {'stale': object()}
        pres.view = SimpleNamespace(drawing_area=SimpleNamespace(
            set_content_width=lambda w: None,
            set_content_height=lambda h: None,
            queue_draw=lambda: None))
        pres.on_layout_changed(pres.preview)
        self.assertEqual(pres._page_box_cache, {})


if __name__ == '__main__':
    unittest.main()
