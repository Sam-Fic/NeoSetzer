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

'''增量编译后，把改动的位置在 PDF 预览里闪一下荧光。

只在 PhiTeX 常驻 session 这条路上启用（build_system.is_phitex_live_build），
其他引擎的构建节奏没有"改动位置"这个概念可对应——它们一次构建覆盖整份文档，
闪哪都一样。

数据链是：Document 记录自上次构建以来被改过的行 → `synctex view` 把行换成
PDF 上的矩形 → Preview.flash_changed_rectangles 画成会淡出的高亮。中间那段
是子进程查询（每个区间一次，约 5-10ms），必须离开主线程；而增量构建之间只隔
十几毫秒，所以还要防住线程堆积。
'''

import threading

from gi.repository import GLib

from setzer.helpers import synctex_query

# 同一行上相邻碎片的合并间隙（PDF pt）。行间距远大于此值，所以用它把
# "同一行的碎片"和"不同行"分开。
_LINE_GAP_TOLERANCE = 2.0


def merge_rectangles(rectangles):
    '''把同一行上的 synctex 碎片并成一条横带。

    synctex 按排版片段返回矩形，实测两处改动就给出 40 个盒子：一行文字会被
    拆成好几个盒子，各自半透明叠加着画，看着既像糊了又像没涂满，每帧还要
    做 40 次填充。

    只并"垂直区间重叠或间隙小于 2pt"的——那是同一行输出的碎片，本来就该
    看起来像荧光笔一笔划过。**不跨行并**：跨行取并集会把行间距和同一区间内
    相邻的未改动文字一起涂进去，反而更像糊了一大块，信息量还丢了。

    坐标：h=x 左，v=框底边距页顶（y 轴向上），所以垂直区间是 [v-height, v]。
    '''
    by_page = {}
    for rectangle in rectangles:
        by_page.setdefault(rectangle['page'], []).append(rectangle)

    merged = []
    for page in sorted(by_page):
        boxes = sorted(by_page[page], key=lambda r: (-(r['v'] + r['height']), r['h']))
        band = None
        for box in boxes:
            top = box['v'] + box['height']      # 区间上沿（y 向上则更大）
            bottom = box['v']
            if band is not None and bottom >= band['bottom'] - _LINE_GAP_TOLERANCE:
                band['bottom'] = min(band['bottom'], bottom)
                band['top'] = max(band['top'], top)
                band['left'] = min(band['left'], box['h'])
                band['right'] = max(band['right'], box['h'] + box['width'])
            else:
                if band is not None:
                    merged.append(_band_to_rectangle(page, band))
                band = {'top': top, 'bottom': bottom,
                        'left': box['h'], 'right': box['h'] + box['width']}
        if band is not None:
            merged.append(_band_to_rectangle(page, band))
    return merged


def _band_to_rectangle(page, band):
    '''把合并后的横带还原成 synctex 矩形的形状（v 仍是底边距页顶）。'''
    height = band['top'] - band['bottom']
    return {'page': page,
            'h': band['left'],
            'v': band['bottom'],
            'width': band['right'] - band['left'],
            'height': height}



class ChangeHighlight(object):
    '''每文档一个；由 BuildSystem 在构建成功后调用。'''

    # 一次高亮最多查询的改动区间数。用户长时间不构建会攒下很多段，
    # 而每段一次子进程调用；超过就只报最近的几段（丢的是最旧的改动）。
    MAX_QUERIES = 6

    def __init__(self, document):
        self.document = document
        self._lock = threading.Lock()
        self._running = False
        # 构建比查询快时，不在跑的查询结束后补一次，用当时最新的改动区间。
        self._stale = False
        self._shutdown = False

    def shutdown(self):
        '''文档关闭时调用：丢弃未处理的改动，并让在途查询不再回主线程。

        查询线程结束时用 GLib.idle_add 投递高亮，而文档可能已经关闭、preview
        已经拆掉；投递本身不会崩，但回调里碰已销毁的 widget 就是段错误级别的
        事故，所以在这里立牌子让回调自己放弃。
        '''
        self._shutdown = True
        self.document._dirty_line_ranges = []

    def highlight_after_build(self, pdf_filename, tex_filename, session=None):
        if self._shutdown or not pdf_filename or not tex_filename:
            return
        with self._lock:
            if self._running:
                self._stale = True
                return
            self._running = True
        # 区间在主线程取（buffer 只能在主线程读），查询在后台线程做。
        ranges = self.document.take_dirty_line_ranges()
        if not ranges:
            with self._lock:
                self._running = False
            return
        ranges = ranges[-self.MAX_QUERIES:]
        threading.Thread(target=self._query_and_show,
                         args=(list(ranges), pdf_filename, tex_filename,
                               session),
                         daemon=True).start()

    def _query_and_show(self, ranges, pdf_filename, tex_filename, session=None):
        rectangles = []
        try:
            directory = None
            for start_line, end_line in ranges:
                # synctex 行号 1-based，TextIter 是 0-based。同一行只查一次
                # （单行区间原先会查两遍）。
                for line in sorted({start_line, end_line}):
                    # PhiTeX live：watch 的 origins 直查这一行排到了哪，
                    # 行号准确；查不到（空行/注释行）再落回 synctex。
                    rectangle = None
                    if session is not None:
                        rectangle = session.where_at(tex_filename, line + 1)
                    if rectangle is not None:
                        rectangles.append(rectangle)
                        continue
                    if directory is None:
                        directory = synctex_query.synctex_directory_for(
                            pdf_filename)
                    for rectangle in synctex_query.query_rectangles(
                            tex_filename, pdf_filename, line + 1, directory):
                        rectangles.append(rectangle)
        finally:
            with self._lock:
                self._running = False
                retry = self._stale
                self._stale = False
        if rectangles:
            GLib.idle_add(self._show, merge_rectangles(rectangles))
        if retry:
            # 期间又完成了一次构建：按最新改动重查一次，否则最后一闪会丢。
            self.highlight_after_build(pdf_filename, tex_filename)

    def _show(self, rectangles):
        if self._shutdown:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        preview.flash_changed_rectangles(rectangles)
        return False
