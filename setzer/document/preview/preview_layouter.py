#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import math
from bisect import bisect_right
from collections import namedtuple

from setzer.helpers.observable import Observable


# Synctex 高亮矩形（经 scale_factor 缩放后的绘制坐标）。原用 5-key dict，
# 每矩形 dict 创建 + 5 次键值设置开销高于 namedtuple；draw_synctex_rectangles
# 中属性访问（.x）也快于 dict 查找（['x']）。namedtuple 不可变，避免误改。
SynctexRect = namedtuple('SynctexRect', ['page', 'x', 'y', 'width', 'height'])

# Diff 高亮矩形（diff PDF 视图）：坐标换算同 SynctexRect，多带 kind 供
# presenter 按 add/del/change 着色。
DiffRect = namedtuple('DiffRect', ['page', 'x', 'y', 'width', 'height', 'kind'])

# diff 矩形集合的版本号（进程内单调递增，跨 layout 对象也不重复）。
# presenter 的 overlay 缓存用它当键：原来每帧每页都要把整页矩形重建成一个
# tuple 再比较（改动多时是几百个 5 元组），现在只需比一个整数。
# 用模块级计数器而不是 layout 上的自增值：layout 每次重建都会回到 0，
# 同一 scale 下重建会与旧 layout 撞版本号而误命中缓存。
_diff_rectangles_version = 0


def _next_diff_rectangles_version():
    global _diff_rectangles_version
    _diff_rectangles_version += 1
    return _diff_rectangles_version


class PreviewLayouter(Observable):

    def __init__(self, preview, view):
        Observable.__init__(self)
        self.preview = preview
        self.view = view

    def create_layout(self):
        if self.preview.zoom_manager.get_zoom_level() != None and self.preview.poppler_document != None:
            window_width = self.view.get_viewport_width()

            layout = PreviewLayout(self.view.get_scale_factor())
            # 记录生成布局时的视口宽：视口宽度变化但缩放级别不变时
            # （手动缩放 / 适应页高），需要据此判断画布边距是否已过期。
            layout.viewport_width = window_width
            layout.scale_factor = self.preview.zoom_manager.get_zoom_level() * layout.hidpi_factor

            # Displayed (canvas) page dimensions honor the preview rotation:
            # for 90°/270° the page box is swapped. Rendered textures always use
            # the un-rotated page dimensions, so we keep both around.
            #
            # 历史：layout.page_width / page_height 是单一值（取自首页），假设
            # 所有页等高。任何破坏等高的情形（\enlargethispage、A3 横排插图、
            # paper size 变化）都会算错页号与滚动位置。改 per-page：
            # page_heights / page_y_starts 是关键缓存，bisect 替换整除。
            rotation = self.preview.rotation
            page_widths = []
            page_heights = []
            page_original_sizes = []

            layout.page_gap = layout.hidpi_factor * 10
            # 描边：draw_page_background_and_outline 先填一个略大的
            # border_color 矩形、再用页面底色覆盖中心，留下边缘 border_width
            # 那一圈作描边。值=0 时外/内矩形同尺寸描边被完全覆盖（不可见）。
            # 画布已有 view_bg 背景板后，描边强化"纸浮在桌面上"
            # 的层次感；此前曾因画布与页面同色（纯白）显得突兀而置 0。
            layout.border_width = 3
            # 画布顶/底的缓冲高度：第一页不直接从 canvas y=0 开始、最后一页
            # 也不直接到 canvas_height 结束，而是各留一段 vertical_padding
            # 的"桌面"空白。滚到顶/底时纸张不再贴窗口边缘，与左右水平 margin
            # 形成四周呼吸空间。值取 page_gap 的 3 倍，与页间距视觉协调。
            layout.vertical_padding = layout.page_gap * 1

            n_pages = len(self.preview.page_sizes)
            page_y_starts = []
            cumulative = layout.vertical_padding
            for width, height in self.preview.page_sizes:
                original_width = layout.scale_factor * width
                original_height = layout.scale_factor * height
                if rotation in (90, 270):
                    disp_pw, disp_ph = original_height, original_width
                else:
                    disp_pw, disp_ph = original_width, original_height
                page_widths.append(disp_pw)
                page_heights.append(disp_ph)
                page_original_sizes.append((original_width, original_height))
                page_y_starts.append(cumulative)
                cumulative += disp_ph + layout.page_gap
            # 兼容旧调用：单值字段保留首页几何；新代码使用 per-page API。
            if n_pages > 0:
                layout.page_width = page_widths[0]
                layout.page_height = page_heights[0]
                layout.page_width_original, layout.page_height_original = page_original_sizes[0]
            layout.rotation = rotation
            if getattr(self.preview, 'single_page', False):
                page_y_starts = layout.setup_single_page_slots(
                    page_heights, self.view.content.height)
            # canvas 高度 = 最后一页底 + 底部 vertical_padding（与原公式
            # "n * (h + gap) - gap + 2 * padding" 等价当 per-page 相同时）。
            if n_pages > 0:
                layout.canvas_height = page_y_starts[-1] + page_heights[-1] + layout.vertical_padding
            else:
                layout.canvas_height = 2 * layout.vertical_padding
            if layout.is_single_page() and n_pages > 0:
                layout.canvas_height = layout.slot_starts[-1] + layout.slot_heights[-1]
            layout.page_widths = page_widths
            layout.page_heights = page_heights
            layout.page_original_sizes = page_original_sizes
            layout.page_y_starts = page_y_starts

            max_page_width = max(page_widths, default=0)
            layout.canvas_width = max_page_width + 2 * layout.get_horizontal_margin(window_width)
            self.update_synctex_rectangles(layout)
            self.update_search_rectangles(layout)
            self.update_diff_rectangles(layout)
            return layout
        else:
            return None

    def update_synctex_rectangles(self, layout):
        layout.visible_synctex_rectangles = dict()
        sf = layout.scale_factor
        # SyncTeX v 是包围框底部距页面顶部的距离 (即包围框的下边缘 y 坐标)。
        # 要得到包围框上边缘 (cairo y)，需减去高度：top = v - height。
        for rectangle in self.preview.visible_synctex_rectangles:
            new_rectangle = SynctexRect(
                rectangle['page'],
                rectangle['h'] * sf,
                (rectangle['v'] - rectangle['height']) * sf,
                rectangle['width'] * sf,
                rectangle['height'] * sf,
            )
            layout.visible_synctex_rectangles.setdefault(rectangle['page'] - 1, []).append(new_rectangle)

    def update_search_rectangles(self, layout):
        '''PDF 内查找命中高亮：dict → SynctexRect 换算，按页分组。

        与 synctex 共用同一套坐标约定（v = 框底边距页顶，y 向下），
        只是数据源独立，查找高亮不会随 SyncTeX 淡出或被其覆盖。
        当前导航到的命中单独放 ``search_current_rectangles`` 供绘制层区分。'''
        layout.search_rectangles = dict()
        layout.search_current_rectangles = dict()
        sf = layout.scale_factor
        for rectangle in getattr(self.preview, 'search_rectangles', None) or ():
            new_rectangle = SynctexRect(
                rectangle['page'],
                rectangle['h'] * sf,
                (rectangle['v'] - rectangle['height']) * sf,
                rectangle['width'] * sf,
                rectangle['height'] * sf,
            )
            layout.search_rectangles.setdefault(
                rectangle['page'] - 1, []).append(new_rectangle)
        current = getattr(self.preview, 'search_current_rectangle', None)
        if current:
            new_rectangle = SynctexRect(
                current['page'],
                current['h'] * sf,
                (current['v'] - current['height']) * sf,
                current['width'] * sf,
                current['height'] * sf,
            )
            layout.search_current_rectangles.setdefault(
                current['page'] - 1, []).append(new_rectangle)

    def update_diff_rectangles(self, layout):
        '''Diff 矩形（diff PDF 视图）：dict → DiffRect 换算，按页分组。

        坐标语义与 synctex 一致（v = 底边距页顶，y 轴向上），换算公式完全
        相同——helpers/phitex_compare 已把 compare 的 y 向下 bbox 翻成这套
        惯例。不在 diff 视图时 preview.diff_rectangles 为空，自然清空。

        **只放当前过滤下的矩形**：被过滤掉的改动不绘制、也点不到，导航器
        的下标与绘图内容因此天然一致（不必在每处绘制时再判一次）。
        getattr 兜底：diff 是可选 overlay，测试桩/精简 Preview 可能没有
        这个属性，等价于"无 diff 高亮"。'''
        layout.diff_rectangles = dict()
        sf = layout.scale_factor
        visible = getattr(self.preview, 'visible_diff_rectangles', None)
        rectangles = (visible() if callable(visible)
                      else getattr(self.preview, 'diff_rectangles', None))
        for rectangle in rectangles or ():
            page = rectangle.get('page')
            if (not isinstance(page, int) or isinstance(page, bool)
                    or page < 1):
                continue
            new_rectangle = DiffRect(
                rectangle['page'],
                rectangle['h'] * sf,
                (rectangle['v'] - rectangle['height']) * sf,
                rectangle['width'] * sf,
                rectangle['height'] * sf,
                rectangle.get('kind') or 'change',
            )
            layout.diff_rectangles.setdefault(rectangle['page'] - 1, []).append(new_rectangle)
        # 内容变了就换版本号：presenter 的 overlay 缓存据此失效，不必每帧
        # 把整页矩形重建成 tuple 再比。
        layout.diff_rectangles_version = _next_diff_rectangles_version()


class PreviewLayout(object):

    def __init__(self, hidpi_factor):
        self.hidpi_factor = hidpi_factor
        self.page_width = None
        self.page_height = None
        self.page_width_original = None
        self.page_height_original = None
        self.page_gap = None
        self.border_width = None
        # 画布顶/底缓冲（见 create_layout）。None 表示尚未 layout。
        self.vertical_padding = None
        self.canvas_width = None
        self.canvas_height = None
        # 生成该布局时使用的视口宽（见 create_layout）。
        self.viewport_width = None
        self.scale_factor = None
        self.rotation = None
        self.visible_synctex_rectangles = dict()
        self.search_rectangles = dict()
        self.search_current_rectangles = dict()
        self.diff_rectangles = dict()
        # 见 PreviewLayouter.update_diff_rectangles：overlay 缓存的失效键。
        self.diff_rectangles_version = 0
        # per-page 几何（create_layout 填充）。
        # page_heights[i] 是第 i 页的 canvas 像素高（含 rotation 后的
        # 显示尺寸）；page_y_starts[i] 是第 i 页顶部的 canvas y 坐标。
        # 二者长度 = n_pages，索引 0-based。
        self.page_widths = None
        self.page_heights = None
        self.page_original_sizes = None
        self.page_y_starts = None
        # Single page view (None in the continuous view): the part of the
        # canvas reserved for each page, at least as tall as the viewport.
        self.slot_starts = None
        self.slot_heights = None
        self.viewport_height = None
        # Last scroll offset that belongs to this layout. GTK may clamp the
        # real one during a resize, which could already be another page.
        self.settled_offset = None

    def is_single_page(self):
        return self.slot_starts is not None

    def setup_single_page_slots(self, page_heights, viewport_height):
        '''Reserve a slot per page and return the page tops, centered.'''
        self.viewport_height = max(int(viewport_height or 0), 0)
        self.slot_starts = []
        self.slot_heights = []
        page_tops = []
        start = 0
        border = 2 * self.border_width
        for page_height in page_heights:
            # "Fit to height" makes the page a few pixels taller than the
            # viewport to hide its border; that must not become scrollable.
            if page_height <= self.viewport_height + border:
                slot_height = self.viewport_height
            else:
                slot_height = int(math.ceil(page_height)) + border
            self.slot_starts.append(start)
            self.slot_heights.append(slot_height)
            page_tops.append(start + (slot_height - page_height) / 2)
            start += slot_height + int(math.ceil(self.page_gap))
        return page_tops

    def get_page_scroll_range(self, page):
        '''First and last scroll offset that show only this page.'''
        start = self.slot_starts[page]
        return (start, start + max(self.slot_heights[page] - self.viewport_height, 0))

    def get_page_scroll_top(self, page):
        '''Scroll offset that shows the start of a page (0-based).'''
        if self.is_single_page() and 0 <= page < len(self.slot_starts):
            return self.slot_starts[page]
        return self.get_page_top(page)

    def confine_to_page(self, page, offset):
        '''Limit an offset to the given page; no change in continuous view.'''
        if not self.is_single_page() or not 0 <= page < len(self.slot_starts):
            return offset
        first, last = self.get_page_scroll_range(page)
        return min(max(offset, first), last)

    def confine_offset(self, offset):
        '''Limit an offset to the page in the middle of the viewport.'''
        if not self.is_single_page():
            return offset
        page = self.get_page_by_offset(offset + self.viewport_height / 2) - 1
        return self.confine_to_page(page, offset)

    def get_horizontal_margin(self, window_width):
        page_width = max(self.page_widths, default=self.page_width or 0)
        return int(max((window_width - page_width) / 2, 0))

    def get_page_count(self):
        '''总页数。无 layout 时返回 0。'''
        if self.page_y_starts is None:
            return 0
        return len(self.page_y_starts)

    def get_page_width(self, page):
        """第 page 页旋转后的 canvas 像素宽（0-based）。越界返回 None。"""
        if self.page_widths is None or page < 0 or page >= len(self.page_widths):
            return None
        return self.page_widths[page]

    def get_page_height(self, page):
        '''第 page 页的 canvas 像素高（0-based）。无 layout 或越界返回 None。'''
        if self.page_heights is None or page < 0 or page >= len(self.page_heights):
            return None
        return self.page_heights[page]

    def get_page_original_size(self, page):
        """第 page 页未旋转的 canvas 像素宽高（0-based）。越界返回 None。"""
        if (self.page_original_sizes is None or page < 0
                or page >= len(self.page_original_sizes)):
            return None
        return self.page_original_sizes[page]

    def get_page_top(self, page):
        '''第 page 页顶部的 canvas y 坐标（0-based）。无 layout 或越界返回 None。'''
        if self.page_y_starts is None or page < 0 or page >= len(self.page_y_starts):
            return None
        return self.page_y_starts[page]

    def get_page_by_offset(self, offset):
        '''1-based page number at the given canvas y offset。被
        preview_page_renderer.compute_visible_pages 用于确定当前页。

        per-page 实现：用 bisect_right 在 page_y_starts 上定位。offset
        落在顶部 vertical_padding 区时（滚到最顶）返回第 1 页而非 0 /
        负数；落在最后一页之后 clamp 到最后一页。gap 区段内算前一页
        （与原 // 行为一致：floor）。'''
        n = self.get_page_count()
        if n == 0:
            return 1
        # bisect_right 返回「offset 应插入的位置」；减 1 即为所在页 0-based。
        # offset < page_y_starts[0] 时 bisect_right 返回 0 → -1；clamp 到 0
        # 然后转 1-based。offset >= page_y_starts[-1] 时返回 n → n-1。
        starts = self.slot_starts if self.is_single_page() else self.page_y_starts
        idx = bisect_right(starts, offset) - 1
        if idx < 0:
            return 1
        if idx >= n:
            return n
        return idx + 1

    def get_viewport_anchor(self, scroll_y):
        '''把画布滚动偏移折算成 (页号, 页内比例)，用于几何变化后还原视野。

        scroll_y 允许落在顶部缓冲或页间 gap：仍归到最近的页，ratio 可以为负
        或 > 1，还原时按同一比例映射回新几何，间隙观感保持一致。
        （本方法与 get_offset_for_anchor 互为逆运算，均为纯函数，便于单测。）
        无 layout 时返回 None。
        '''
        n = self.get_page_count()
        if n == 0:
            return None
        idx = self.get_page_by_offset(scroll_y) - 1
        page_height = self.page_heights[idx]
        if not page_height:
            return (idx, 0.0)
        ratio = (scroll_y - self.page_y_starts[idx]) / page_height
        return (idx, ratio)

    def get_offset_for_anchor(self, page, ratio):
        '''get_viewport_anchor 的逆运算：按新几何算回画布滚动偏移。

        页数变少后旧页号可能越界，clamp 到有效范围，让视野停在末尾内容上。
        '''
        n = self.get_page_count()
        if n == 0:
            return 0
        page = max(0, min(int(page), n - 1))
        page_height = self.page_heights[page]
        offset = self.page_y_starts[page] + ratio * page_height
        return max(0, int(self.confine_to_page(page, offset)))

    def get_page_number_and_offsets_by_document_offsets(self, x, y, window_width):
        # 此方法在每次滚动/悬停时经 update_cursor 调用。per-page 实现：
        # 用 bisect 在 page_y_starts 定位所在页，再以该页 height 判 gap。
        # vertical_padding：第一页顶部之前是画布缓冲区，点击该区域（y <
        # vertical_padding）应判为"不在任何页面上"，与页面间 gap 的处理一致。
        n = self.get_page_count()
        if n == 0:
            return None
        if y < self.vertical_padding:
            return None
        # bisect_right 把 y 视作「应在哪个累积起点之后」。page_y_starts[i]
        # 已含 vertical_padding，故直接对 y 搜。y < vertical_padding
        # 已在前面早返挡掉。
        idx = bisect_right(self.page_y_starts, y) - 1
        if idx < 0:
            idx = 0
        if idx >= n:
            idx = n - 1
        page_h = self.page_heights[idx]
        page_w = self.page_widths[idx]
        # gap 判定：y 在「page_y_starts[idx] + page_h」之后（落在页间 gap）
        # 视为不在任何页面上。
        if not 0 <= y - self.page_y_starts[idx] <= page_h:
            return None
        h_margin = self.get_horizontal_margin(window_width)
        if x < h_margin or x > (h_margin + page_w):
            return None

        page_number = idx  # 0-based，保留原 API 语义
        y_offset = y - self.page_y_starts[idx]
        x_offset = x - h_margin

        rotation = self.rotation
        if rotation != 0:
            # x_offset / y_offset are now in displayed box-local coords (CSS,
            # y-down). Invert the rotation transform used when drawing the page
            # to recover the original (un-rotated) page coordinates.
            disp_w = page_w
            disp_h = page_h
            orig_w, orig_h = self.page_original_sizes[idx]
            cx = disp_w / 2.0
            cy = disp_h / 2.0
            ocx = orig_w / 2.0
            ocy = orig_h / 2.0
            theta = math.radians(rotation)
            cos_t = math.cos(theta)
            sin_t = math.sin(theta)
            dx = x_offset - cx
            dy = y_offset - cy
            ox_css = ocx + dx * cos_t + dy * sin_t
            oy_css = ocy - dx * sin_t + dy * cos_t
            x_offset = ox_css / self.scale_factor
            y_offset = oy_css / self.scale_factor
        else:
            x_offset = x_offset / self.scale_factor
            y_offset = y_offset / self.scale_factor

        return (page_number, x_offset, y_offset)
