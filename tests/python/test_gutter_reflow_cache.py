#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''gutter 离屏缓存在编辑器重排期间的正确性（无界面 AST 测试）。

侧栏开合动画每帧改变编辑器列宽，开启自动换行时 GtkTextView 会把整篇文档的
显示行失效重排，正文行的文档 y 全部改变。gutter 是覆盖在 source_view 上的
DrawingArea，自身尺寸不变，若不显式处理就会拿旧 surface 画在新位置上：
表现即「行号慢正文一拍」乃至「行号消失一小段时间」。'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]
GUTTER = 'setzer/document/gutter/gutter.py'
GUTTER_WIDTH = 60
VIEWPORT_HEIGHT = 600
LINE_HEIGHT = 20
MARGIN_LINES = 15


class FakeCairo:
    '''cairo 替身：只记录 surface/context 的创建，供断言命中与重建路径。'''

    def __init__(self):
        self.Format = SimpleNamespace(ARGB32='ARGB32')
        self.surfaces = []
        self.contexts = []
        outer = self

        class ImageSurface:
            def __init__(self, fmt, w, h):
                self.size = (w, h)
                outer.surfaces.append(self)

        class Context:
            def __init__(self, surface):
                self.surface = surface
                self.source_calls = []
                outer.contexts.append(self)

            def save(self):
                pass

            def restore(self):
                pass

            def scale(self, x, y):
                pass

            def rectangle(self, *args):
                pass

            def clip(self):
                pass

            def set_source_surface(self, source, x, y):
                self.source_calls.append((source, x, y))

            def paint(self):
                pass

        self.ImageSurface = ImageSurface
        self.Context = Context


class GutterHarness:
    '''按 _draw_cached_gutter 实际读取的属性构造最小 gutter 实例。'''

    def __init__(self, editor_width=800, upper=10000, scroll_top=5000,
                 band_top_y=None, scale_factor=1):
        self.cairo = FakeCairo()
        self.gutter = self._load()
        self.editor_width = editor_width
        self.upper = upper
        self.scroll_top = scroll_top
        # band 顶文档 y：默认对齐到 scroll_top 上移一个 margin（重排后的正常值）。
        self.band_top_y = (band_top_y if band_top_y is not None
                           else scroll_top - MARGIN_LINES * LINE_HEIGHT)

        text_iter = SimpleNamespace(get_line=lambda: 250)
        self.gutter.source_view = SimpleNamespace(
            get_scale_factor=lambda: scale_factor,
            get_allocated_width=lambda: self.editor_width,
            get_line_at_y=lambda y: (text_iter, True),
            get_line_yrange=lambda it: SimpleNamespace(y=self.band_top_y,
                                                       height=LINE_HEIGHT),
        )
        self.gutter.adjustment = SimpleNamespace(
            get_value=lambda: self.scroll_top,
            get_upper=lambda: self.upper,
        )
        self.ctx = self._make_ctx()

    @staticmethod
    def _make_ctx():
        return SimpleNamespace(
            save=Mock(), restore=Mock(), translate=Mock(), scale=Mock(),
            set_source_surface=Mock(), paint=Mock())

    def reset_ctx(self):
        '''换一组全新的 ctx mock，用于断言「本帧画了什么」。'''
        self.ctx = self._make_ctx()

    def _load(self):
        source = ROOT / GUTTER
        tree = ast.parse(source.read_text(encoding='utf-8'))
        cls_node = next(node for node in tree.body
                        if isinstance(node, ast.ClassDef) and node.name == 'Gutter')
        names = {'_draw_cached_gutter', '_paint_stale_cache',
                 'on_editor_size_changed'}
        methods = [node for node in cls_node.body
                   if isinstance(node, ast.FunctionDef) and node.name in names]
        namespace = {'cairo': self.cairo}
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'),
             namespace)
        cls = type('Gutter', (), {node.name: namespace[node.name] for node in methods})

        gutter = cls()
        gutter.line_height = LINE_HEIGHT
        gutter._GUTTER_MARGIN = MARGIN_LINES
        gutter._gutter_cache = None
        gutter.drawing_area = SimpleNamespace(queue_draw=Mock())
        gutter._paint_line_region = Mock()
        return gutter

    def draw(self):
        self.gutter._draw_cached_gutter(self.ctx, GUTTER_WIDTH,
                                        VIEWPORT_HEIGHT, self.scroll_top)

    def painted_surface(self):
        '''最近一次 paint 到主 ctx 的 surface。'''
        return self.ctx.set_source_surface.call_args[0][0]


class TestGeometryFingerprint(unittest.TestCase):
    def test_first_draw_builds_and_publishes_surface(self):
        h = GutterHarness()
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 1)
        cache = h.gutter._gutter_cache
        self.assertIs(cache[3], h.cairo.surfaces[0])
        self.assertEqual(cache[6], (800, 10000))
        self.assertIs(h.painted_surface(), cache[3])

    def test_small_scroll_hits_cache_without_rebuilding(self):
        h = GutterHarness()
        h.draw()
        first = h.gutter._gutter_cache[3]
        h.gutter._paint_line_region.reset_mock()

        # 几何未变、可视区仍落在缓冲带内 → 纯平移命中，不新建 surface 不重排。
        h.scroll_top = 5040
        h.band_top_y = 5040 - MARGIN_LINES * LINE_HEIGHT
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 1)
        self.assertIs(h.painted_surface(), first)
        h.gutter._paint_line_region.assert_not_called()

    def test_editor_width_change_forces_full_rebuild(self):
        h = GutterHarness()
        h.draw()
        stale = h.gutter._gutter_cache[3]
        h.gutter._paint_line_region.reset_mock()

        # 侧栏开合动画的一帧：列宽变了，自动换行把整篇文档重排，
        # 旧 surface 里的行号 y 已失效，必须整块重建而不是平移。
        h.editor_width = 780
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 2)
        self.assertIsNot(h.gutter._gutter_cache[3], stale)
        self.assertEqual(h.gutter._gutter_cache[6], (780, 10000))
        self.assertIs(h.painted_surface(), h.gutter._gutter_cache[3])
        h.gutter._paint_line_region.assert_called_once()

    def test_document_height_change_forces_full_rebuild(self):
        h = GutterHarness()
        h.draw()
        h.upper = 10400
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 2)
        self.assertEqual(h.gutter._gutter_cache[6], (800, 10400))


class _LineIter:

    def __init__(self, line):
        self.line = line

    def get_line(self):
        return self.line

    def copy(self):
        return _LineIter(self.line)

    def has_tag(self, tag):
        return False


def _load_paint_line_region():
    source = ROOT / GUTTER
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls_node = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'Gutter')
    method = next(node for node in cls_node.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == '_paint_line_region')
    namespace = {'Gdk': Mock()}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'),
         namespace)
    return type('Gutter', (), {
        '_paint_line_region': namespace['_paint_line_region']})


class TestPaintedLines(unittest.TestCase):
    '''Only lines on the surface are drawn, also far down in the file.'''

    LINES = 5000

    def painted(self, start_line, region_height):
        gutter = _load_paint_line_region()()
        gutter.draw_background_and_border = Mock()
        gutter._get_scheme_colors = Mock(return_value=(Mock(), Mock()))
        gutter.draw_line = Mock()
        gutter.line_numbers_visible = True
        gutter.document = SimpleNamespace(code_folding=SimpleNamespace(tag=None))
        gutter.source_buffer = SimpleNamespace(
            get_insert=lambda: None,
            get_iter_at_mark=lambda mark: _LineIter(0),
            get_end_iter=lambda: _LineIter(self.LINES - 1),
            get_iter_at_line=lambda line: (True, _LineIter(line)))
        gutter.source_view = SimpleNamespace(
            get_iter_location=lambda it: SimpleNamespace(
                y=it.line * LINE_HEIGHT, height=LINE_HEIGHT),
            forward_display_line=lambda it: False)
        top = start_line * LINE_HEIGHT
        gutter._paint_line_region(
            Mock(), 40, start_line, top, region_height, top)
        return [call.args[1] for call in gutter.draw_line.call_args_list]

    def test_number_of_lines_does_not_depend_on_the_position(self):
        height = 30 * LINE_HEIGHT
        for start in (0, 600, 3000):
            self.assertEqual(self.painted(start, height),
                             list(range(start, start + 31)))

    def test_stops_at_the_end_of_the_file(self):
        self.assertEqual(self.painted(self.LINES - 5, 30 * LINE_HEIGHT),
                         list(range(self.LINES - 5, self.LINES)))


class TestCoverageGuard(unittest.TestCase):
    def test_bogus_band_top_falls_back_to_direct_paint(self):
        # 重排进行中 get_line_yrange 可能返回基于未验证布局的估计值：带顶远远
        # 高于可视区，缓冲带盖不住当前视口。此时必须直绘且不写缓存。
        h = GutterHarness(scroll_top=5000, band_top_y=0)
        h.draw()
        self.assertIsNone(h.gutter._gutter_cache)
        self.assertEqual(len(h.cairo.surfaces), 0)
        h.gutter._paint_line_region.assert_called_once_with(
            h.ctx, GUTTER_WIDTH, None, 5000, VIEWPORT_HEIGHT, 5000)

    def test_band_bottom_above_viewport_falls_back_to_direct_paint(self):
        # 带顶低于 scroll_top（合法方向）但带底 3000+1200=4200 够不到视口底
        # 5000+600=5600：整块 surface 落在可视区之外，照它平移就是一片空白。
        h = GutterHarness(scroll_top=5000, band_top_y=3000)
        h.draw()
        self.assertIsNone(h.gutter._gutter_cache)
        h.gutter._paint_line_region.assert_called_once_with(
            h.ctx, GUTTER_WIDTH, None, 5000, VIEWPORT_HEIGHT, 5000)

    def test_missing_band_top_falls_back_to_direct_paint(self):
        h = GutterHarness()

        def boom(y):
            raise RuntimeError('buffer changed')

        h.gutter.source_view = SimpleNamespace(
            get_scale_factor=lambda: 1,
            get_allocated_width=lambda: 800,
            get_line_at_y=boom,
            get_line_yrange=lambda it: SimpleNamespace(y=0, height=LINE_HEIGHT),
        )
        h.draw()
        self.assertIsNone(h.gutter._gutter_cache)
        h.gutter._paint_line_region.assert_called_once_with(
            h.ctx, GUTTER_WIDTH, None, 5000, VIEWPORT_HEIGHT, 5000)


class TestPublishAfterPaint(unittest.TestCase):
    def test_paint_failure_leaves_no_cache_and_repaints_directly(self):
        h = GutterHarness()
        h.gutter._paint_line_region = Mock(side_effect=RuntimeError('concurrent edit'))
        h.draw()
        # 关键：绘制失败时不能把半张 surface 当成有效缓存（否则后续帧命中它，
        # 行号整段时间空白）；应先对主 ctx 直绘一次兜底。
        # 本例没有任何先前缓存，故无处可退，缓存仍应为空。
        self.assertIsNone(h.gutter._gutter_cache)
        self.assertEqual(h.gutter._paint_line_region.call_count, 2)
        self.assertEqual(h.gutter._paint_line_region.call_args[0][0], h.ctx)

    def test_paint_failure_with_prior_cache_paints_stale_surface(self):
        '''快速滚动时 buffer 并发修改会让离屏绘制抛异常。此时绝不能留一帧空白
        ——必须把上一张完好的 surface 画出来兜底（行号晚一拍远好于整条消失）。'''
        h = GutterHarness()
        h.draw()                       # 先成功一次，建立一张完好的缓存
        stale = h.gutter._gutter_cache
        self.assertIsNotNone(stale)
        h.upper = 20000                # 几何指纹变化 → 强制走整块重建
        h.reset_ctx()
        h.gutter._paint_line_region = Mock(side_effect=RuntimeError('concurrent edit'))
        h.draw()
        # 离屏绘制与直绘都失败后，仍须把旧 surface 画到主 ctx。
        h.ctx.set_source_surface.assert_called_once_with(stale[3], 0, 0)
        h.ctx.paint.assert_called_once_with()
        # 缓存只在完整画完后才登记，故留下的是完好 surface，不算「半张缓存」。
        self.assertIs(h.gutter._gutter_cache, stale)

    def test_success_paints_offscreen_before_publishing(self):
        h = GutterHarness()
        h.draw()
        # 行号先画在离屏 surface 的 ctx 上，成功后才写缓存并 paint 到主 ctx。
        self.assertEqual(h.gutter._paint_line_region.call_args[0][0],
                         h.cairo.contexts[0])
        h.ctx.paint.assert_called_once_with()


class TestIncrementalPatchShift(unittest.TestCase):
    '''跨带滚动时旧 surface 的平移方向。

    cairo 的 set_source_surface(surface, 0, +d) 把旧内容向下移 d；新缓冲带顶
    new_surf_top = old_surf_top + delta，旧内容在 tmp 中应位于「旧 y - delta」，
    故偏移必须是 -delta*scale（物理像素）。符号写反时旧行号整体错位，露出带
    还会补到另一侧，表现为行号错乱和大片空白。'''

    def test_scrolling_down_shifts_old_content_up(self):
        # 向下滚 delta=+340：旧内容在 tmp 中上移 340 逻辑像素。
        h = GutterHarness()
        h.draw()
        old_surface = h.gutter._gutter_cache[3]
        h.scroll_top = 5340
        h.band_top_y = 5040
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 2)
        tctx = h.cairo.contexts[1]
        self.assertEqual(tctx.source_calls, [(old_surface, 0, -340)])

    def test_scrolling_up_shifts_old_content_down(self):
        # 向上滚 delta=-340：旧内容在 tmp 中下移 340 逻辑像素。
        h = GutterHarness()
        h.draw()
        old_surface = h.gutter._gutter_cache[3]
        h.scroll_top = 4660
        h.band_top_y = 4360
        h.draw()
        self.assertEqual(len(h.cairo.surfaces), 2)
        tctx = h.cairo.contexts[1]
        self.assertEqual(tctx.source_calls, [(old_surface, 0, 340)])

    def test_shift_uses_physical_pixels_on_hidpi(self):
        h = GutterHarness(scale_factor=2)
        h.draw()
        old_surface = h.gutter._gutter_cache[3]
        h.scroll_top = 5340
        h.band_top_y = 5040
        h.draw()
        tctx = h.cairo.contexts[1]
        self.assertEqual(tctx.source_calls, [(old_surface, 0, -680)])


class TestGeometrySignalRedraw(unittest.TestCase):
    def test_editor_geometry_change_queues_draw(self):
        h = GutterHarness()
        h.gutter.on_editor_size_changed(780, 600)
        h.gutter.drawing_area.queue_draw.assert_called_once_with()

    def test_geometry_change_does_not_drop_cache(self):
        # 缓存是否可用交给指纹判定；信号处理只负责标脏，不能顺手清缓存
        # （否则动画每帧都退化成整块重建）。
        h = GutterHarness()
        h.draw()
        cached = h.gutter._gutter_cache
        h.gutter.on_editor_size_changed(780, 600)
        self.assertIs(h.gutter._gutter_cache, cached)


if __name__ == '__main__':
    unittest.main()
