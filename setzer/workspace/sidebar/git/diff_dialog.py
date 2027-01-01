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

'''单文件并排 diff（VSCode 式），非 LaTeX 文件与 PDF diff 兜底路径共用。

左右两栏分别是 HEAD 版与工作区版全文，行按 difflib 对齐（同一行在两栏里
指同一行，空出来的一侧留空）。改动行整行着色：左栏红（旧）、右栏绿（新），
配色取 VSCode 默认主题的 diff 色；成对改写的行再叠加逐字 diff，只把真正
不同的字符标得更深（与 VSCode 的行内高亮一致）。

自动换行下的行对齐（VSCode 的 view zone 效果）：
- 两栏共用同一行号位数（行号列等宽），Gtk.Paned 保持默认的 -1 等分，
  未拖动分隔条时相同文本在两栏里按完全相同的宽度换行；
- 仍可能有换行行数不同的行（成对改写行、另一侧缺行的占位行、或拖动
  分隔条后宽度不同），因此每次布局变化后逐行比较两栏的渲染高度，
  给较矮的一行叠 pixels-below-lines 标签补齐底部留白。同一对齐行在
  两栏占完全相同的纵向高度，滚动镜像与行号才不会累积漂移。

外观与主编辑器一致：
- 两栏都是 GtkSource.View + 用户配色方案（等宽、行距、颜色与源码区同源）；
- 行号由自绘 gutter 列绘制（与 document/gutter 同一套坐标换算），
  右侧对齐、本侧不存在的行留空；
- 两栏包在一张 8px 圆角的卡片里（css .diff-card），与 .editor-card 同规范；
- 自动换行跟随 preferences/enable_line_wrapping，且实时响应设置变更。

窗口是标准的 Adw.Window（右上角窗口关闭按钮、Esc 关闭），而非模态
Adw.Dialog：正文可能很长，用户往往要一边看 diff 一边操作主窗口。
'''

import builtins
import difflib


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GtkSource', '5')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gtk, Adw, Gdk, GLib, Pango, PangoCairo, GtkSource

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.color_manager import ColorManager
from setzer.app.font_manager import FontManager
from setzer.app.service_locator import ServiceLocator
from setzer.helpers import build_info
from setzer.helpers import path as path_helpers
from setzer.helpers.drawing import NEWLINE_SYMBOL_X_SHIFT, NEWLINE_SYMBOL_Y_SHIFT
from setzer.helpers.ellipsize import ellipsize_window_title


# 超过这个行数就不做并排渲染（两侧各建一个上万行的 Buffer 会卡）。
MAX_DIFF_LINES = 5000

# 超过这个长度的行不做逐字 diff（SequenceMatcher 在超长行上代价高，
# 这类行只保留整行底色）。
MAX_INLINE_DIFF_CHARS = 1200

# VSCode 默认主题的 diff 配色（半透明叠在编辑器背景上）：
# - 行底色：新增 #2ea043 15%，删除 #f85149 10%（与 Dark+ 相同；
#   叠在浅色背景上就是 Light+ 的 #e6ffec / #ffebe9 观感）；
# - 行内逐字底色：同色相 40%，突出真正改动的字符；
# - 高对比度模式提高不透明度，避免低对比底上看不清。
# 每项 (色值, 常规 alpha, 高对比度 alpha)。
_DIFF_COLORS = {
    'removed-line': ('#f85149', 0.10, 0.20),
    'removed-text': ('#f85149', 0.40, 0.60),
    'added-line': ('#2ea043', 0.15, 0.25),
    'added-text': ('#2ea043', 0.40, 0.60),
}


def _diff_tag_rgba(key):
    '''按 VSCode 配色生成 diff 标签的 Gdk.RGBA。'''
    color, alpha, alpha_hc = _DIFF_COLORS[key]
    rgba = _parse_hex_color(color)
    if rgba is None:
        rgba = Gdk.RGBA(0, 0, 0, 1)
    rgba.alpha = alpha_hc if ColorManager.is_high_contrast() else alpha
    return rgba

# 行号列左右留白（与正文之间的呼吸空间）。
_GUTTER_PAD_START = 6
_GUTTER_PAD_END = 10
# view realize 前拿不到可靠字体度量时的兜底左内缩；之后由
# update_gutter_width 按行号位数精确设置。
_VIEW_LEFT_MARGIN = 6

# 打开中的窗口：Adw.Window 在 presented 期间虽由 GTK 持有，但 Python 侧
# 没有任何引用时析构时机不确定（信号回调里的 self 会成悬空引用），显式
# 留一份引用，close-request 时移除。
_open_windows = set()


def align_lines(old_text, new_text):
    '''把两侧全文对齐成 [(old_line 或 None, new_line 或 None, kind), ...]。

    kind ∈ equal / change / delete / insert：change 两侧都有（对位改写），
    delete 只有旧侧，insert 只有新侧。返回行序即渲染行序，两栏行数恒等。'''
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    rows = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for offset in range(i2 - i1):
                rows.append((old_lines[i1 + offset], new_lines[j1 + offset], 'equal'))
        elif tag == 'replace':
            for offset in range(max(i2 - i1, j2 - j1)):
                old_line = old_lines[i1 + offset] if i1 + offset < i2 else None
                new_line = new_lines[j1 + offset] if j1 + offset < j2 else None
                rows.append((old_line, new_line, 'change'))
        elif tag == 'delete':
            for index in range(i1, i2):
                rows.append((old_lines[index], None, 'delete'))
        elif tag == 'insert':
            for index in range(j1, j2):
                rows.append((None, new_lines[index], 'insert'))
    return rows


def line_numbers(rows, side):
    '''给对齐后的每一行分配原始文件行号（本侧缺失的行给 None）。

    rows 保持各自文件的原始行序（equal/change/delete/insert 顺序拼接），
    所以「逐行累加本侧非空行」得到的就是真实行号，而不是显示行下标。
    对齐行的两栏行数恒等，因此两侧列表长度一致，滚动映射可以直接按下标。'''
    numbers = []
    number = 0
    for old_line, new_line, kind in rows:
        line = old_line if side == 'old' else new_line
        if line is None:
            numbers.append(None)
        else:
            number += 1
            numbers.append(number)
    return numbers


def shared_gutter_digits(rows):
    '''两栏共用的行号位数（取两侧最长行号的位数）。

    若各栏按本侧位数独立算宽度，旧侧 2 位数、新侧 3 位数时左内缩差一个
    字符宽，相同文本的换行宽度不同，未改动段落也会逐行错开。'''
    digits = 1
    for side in ('old', 'new'):
        for number in line_numbers(rows, side):
            if number is not None:
                digits = max(digits, len(str(number)))
    return digits


def row_padding(old_heights, new_heights, old_extras, new_extras):
    '''按两栏各对齐行的当前渲染高度计算目标底部留白（像素）。

    heights 是含现有留白的实测高度，extras 是各栏当前已加的留白：
    先减回不含留白的基准高度，再各自补到两者中的较大值。用基准高度
    而不是在现有留白上做增量，窗口缩放后不再需要的留白会被收回，
    不会越拖越大。返回 (old_extras, new_extras, changed)，changed 为
    False 表示两栏已经逐行等高且无需改动标签。'''
    old_result = list(old_extras)
    new_result = list(new_extras)
    changed = False
    count = min(len(old_heights), len(new_heights),
                len(old_extras), len(new_extras))
    for index in range(count):
        old_base = old_heights[index] - old_extras[index]
        new_base = new_heights[index] - new_extras[index]
        target = max(old_base, new_base)
        old_extra = target - old_base
        new_extra = target - new_base
        if old_extra != old_result[index]:
            old_result[index] = old_extra
            changed = True
        if new_extra != new_result[index]:
            new_result[index] = new_extra
            changed = True
    return old_result, new_result, changed


def inline_diff_spans(old_line, new_line):
    '''返回一对成对改写的行里逐字不同的区间：(old_spans, new_spans)。

    每个区间是 (start, end) 字符下标（Python 码点，与 Gtk.TextBuffer 的
    字符偏移一致），只覆盖不相等的字符。超长行直接返回空列表，由调用方
    退回整行着色。
    '''
    if old_line == new_line:
        return [], []
    if (len(old_line) > MAX_INLINE_DIFF_CHARS
            or len(new_line) > MAX_INLINE_DIFF_CHARS):
        return [], []
    matcher = difflib.SequenceMatcher(None, old_line, new_line, autojunk=False)
    old_spans = []
    new_spans = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        if i1 < i2:
            old_spans.append((i1, i2))
        if j1 < j2:
            new_spans.append((j1, j2))
    return old_spans, new_spans


def _parse_hex_color(value):
    '''把样式方案里的 '#rrggbb' / '#rrggbbaa' 解析成 Gdk.RGBA。'''
    if not value:
        return None
    value = value.strip().lstrip('#')
    try:
        if len(value) == 6:
            return Gdk.RGBA(red=int(value[0:2], 16) / 255.0,
                            green=int(value[2:4], 16) / 255.0,
                            blue=int(value[4:6], 16) / 255.0, alpha=1.0)
        if len(value) == 8:
            return Gdk.RGBA(red=int(value[0:2], 16) / 255.0,
                            green=int(value[2:4], 16) / 255.0,
                            blue=int(value[4:6], 16) / 255.0,
                            alpha=int(value[6:8], 16) / 255.0)
    except ValueError:
        return None
    return None


class _DiffColumn(object):
    '''并排 diff 的一栏：只读 GtkSourceView + 自绘行号 gutter。'''

    def __init__(self, rows, side, settings, gutter_digits=None):
        self.side = side
        self.numbers = line_numbers(rows, side)
        # 两栏共用同一行号位数，保证行号列宽、正文左缘与换行宽度都一致。
        self._gutter_digits = gutter_digits
        self._foreground_color = None
        self._gutter_width = 0
        self._char_width = 0
        self._gutter_icon_size = 0
        # 换行符号的 Gsk.RenderNode 缓存，key = (尺寸, 设备缩放)。
        self._newline_icon_nodes = dict()
        # (tag, 语义色名, 固定色回退)：主题切换时用它刷新行底色。
        self._diff_tags = ()
        # 对齐留白：每对齐行当前追加的底部像素、已应用的 (tag, start, end)，
        # 以及按留白像素值缓存的 GtkTextTag。
        self._pad_extras = [0] * len(rows)
        self._pad_ranges = [None] * len(rows)
        self._pad_tags = dict()
        self.wrap_enabled = True

        self.buffer = GtkSource.Buffer()
        self.buffer.set_style_scheme(ServiceLocator.get_style_scheme())
        self.buffer.connect('notify::style-scheme', self._on_scheme_changed)

        self.view = GtkSource.View.new_with_buffer(self.buffer)
        self.view.set_editable(False)
        self.view.set_cursor_visible(False)
        self.view.set_monospace(True)
        # 行号由下面的自绘列负责；GtkSourceView 内置 gutter 必须关掉，
        # 否则会出现两套行号（内置的按 buffer 行号、且无法跳过空行）。
        self.view.set_show_line_numbers(False)
        self.view.set_left_margin(UIZoomManager.scale_px(_VIEW_LEFT_MARGIN))
        self.view.set_right_margin(UIZoomManager.scale_px(12))
        self.view.set_top_margin(UIZoomManager.scale_px(6))
        self.view.set_bottom_margin(UIZoomManager.scale_px(6))

        # 行距与源码区同一套设置：pixels_above/below 均分，换行续行同间距。
        spacing = max(0, int(UIZoomManager.scale_px(
            settings.get_value('preferences', 'line_spacing'))))
        self._space_above = spacing // 2
        self._space_below = spacing - spacing // 2
        self.view.set_pixels_above_lines(self._space_above)
        self.view.set_pixels_below_lines(self._space_below)
        self.view.set_pixels_inside_wrap(spacing)

        self._fill_buffer(rows)

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_child(self.view)
        self.scrolled.set_hexpand(True)
        self.scrolled.set_vexpand(True)

        # 行号直接画在 view 的左内缩里（document/gutter 同款做法）：
        # 不另立行号列、不画任何背景，所以行号与正文之间不会出现色差或
        # 视图边界描边形成的竖线。内缩宽度由 update_gutter_width 按字体
        # 与行号位数设置。
        self.drawing_area = Gtk.DrawingArea()
        self.drawing_area.set_halign(Gtk.Align.START)
        self.drawing_area.set_valign(Gtk.Align.FILL)
        self.drawing_area.set_size_request(0, -1)
        # 不拦截输入：滚轮/点击穿透到下面的滚动区。
        self.drawing_area.set_can_target(False)
        self.drawing_area.set_draw_func(self._draw_numbers)

        self.overlay = Gtk.Overlay()
        self.overlay.set_child(self.scrolled)
        self.overlay.set_vexpand(True)
        self.overlay.add_overlay(self.drawing_area)

        self.scrolled.get_vadjustment().connect(
            'value-changed', lambda adjustment: self.drawing_area.queue_draw())
        # 自动换行开关 / 窗口宽度变化会让整篇文档重排（adjustment changed），
        # 行号位置随之全变，必须同帧重绘。
        self.scrolled.get_vadjustment().connect(
            'changed', lambda adjustment: self.drawing_area.queue_draw())

        self.update_gutter_width()
        self.apply_wrap_mode(settings.get_value('preferences', 'enable_line_wrapping'))

    def _fill_buffer(self, rows):
        text_lines = []
        for old_line, new_line, kind in rows:
            line = old_line if self.side == 'old' else new_line
            text_lines.append('' if line is None else line)
        # 末尾补一个换行：最后一行若是空占位行（删除块落在文件末尾），
        # 它是唯一没有段落分隔符的行，padding 标签盖不住它；补换行后
        # 每个真实行都有 \n 可承载段落属性，两侧也各多出同样的空尾行。
        self.buffer.set_text('\n'.join(text_lines) + '\n')

        tag_removed = self.buffer.create_tag(
            'diff-removed',
            background_rgba=_diff_tag_rgba('removed-line'))
        tag_added = self.buffer.create_tag(
            'diff-added',
            background_rgba=_diff_tag_rgba('added-line'))
        # 逐字底色标签后创建：GtkTextTag 后加入标签表的优先级更高，会盖在
        # 整行底色之上，只让真正不同的字符更深。
        tag_removed_text = self.buffer.create_tag(
            'diff-removed-text',
            background_rgba=_diff_tag_rgba('removed-text'))
        tag_added_text = self.buffer.create_tag(
            'diff-added-text',
            background_rgba=_diff_tag_rgba('added-text'))
        self._diff_tags = (
            (tag_removed, 'removed-line'),
            (tag_added, 'added-line'),
            (tag_removed_text, 'removed-text'),
            (tag_added_text, 'added-text'),
        )
        for offset, (old_line, new_line, kind) in enumerate(rows):
            if self.side == 'old' and kind in ('change', 'delete') and old_line is not None:
                tag = tag_removed
                text_tag = tag_removed_text
            elif self.side == 'new' and kind in ('change', 'insert') and new_line is not None:
                tag = tag_added
                text_tag = tag_added_text
            else:
                continue
            # get_iter_at_line 返回 (found, iter) 元组，不是迭代器本身。
            _, line_start = self.buffer.get_iter_at_line(offset)
            line_end = line_start.copy()
            if not line_end.ends_line():
                line_end.forward_to_line_end()
            self.buffer.apply_tag(tag, line_start, line_end)
            if kind != 'change' or old_line is None or new_line is None:
                continue
            # 成对改写的行再跑一次字符级 diff：只在真正不同的字符上叠
            # 更深的底色，相同字符保持整行浅色底（VSCode 的 inline diff）。
            old_spans, new_spans = inline_diff_spans(old_line, new_line)
            spans = old_spans if self.side == 'old' else new_spans
            for start, end in spans:
                start_iter = line_start.copy()
                start_iter.forward_chars(start)
                end_iter = line_start.copy()
                end_iter.forward_chars(end)
                self.buffer.apply_tag(text_tag, start_iter, end_iter)

    def refresh_diff_tag_colors(self):
        '''主题 / 高对比度切换后按当前 VSCode 配色刷新行底色与逐字底色。'''
        for tag, key in self._diff_tags:
            tag.set_property('background-rgba', _diff_tag_rgba(key))

    def apply_wrap_mode(self, wrap):
        '''跟随偏好设置里的自动换行：开启时按词换行并关掉横向滚动。'''
        self.wrap_enabled = bool(wrap)
        if wrap:
            self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        else:
            self.view.set_wrap_mode(Gtk.WrapMode.NONE)
            self.scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

    @property
    def pad_extras(self):
        '''每个对齐行当前追加的底部留白像素（只读副本的语义，勿原地改）。'''
        return self._pad_extras

    def measure_row_heights(self):
        '''返回每个对齐行的渲染高度（含自动换行产生的全部续行、行距与
        已有的对齐留白）。需在布局完成、view 有实际宽度后调用。

        缓冲末尾补了一个空尾行来承载末行占位行的段落属性，它不是对齐
        行，不计入高度列表。'''
        heights = []
        count = min(self.buffer.get_line_count(), len(self._pad_extras))
        for line in range(count):
            found, line_iter = self.buffer.get_iter_at_line(line)
            if not found:
                break
            _y, height = self.view.get_line_yrange(line_iter)
            heights.append(height)
        return heights

    def apply_row_padding(self, extras):
        '''按对齐行的底部留白像素列表（与 rows 同序）更新 padding 标签。

        只动留白有变化的行：拖动窗口/分隔条时大部分行不变，避免每帧把
        几千行标签全部摘掉重贴。'''
        count = max(len(extras), len(self._pad_extras))
        if count > len(self._pad_extras):
            self._pad_extras.extend([0] * (count - len(self._pad_extras)))
            self._pad_ranges.extend([None] * (count - len(self._pad_ranges)))
        for line in range(count):
            extra = extras[line] if line < len(extras) else 0
            if extra == self._pad_extras[line]:
                continue
            self._remove_row_padding(line)
            if extra > 0:
                self._apply_row_padding(line, extra)
            self._pad_extras[line] = extra

    def clear_row_padding(self):
        '''撤掉全部对齐留白（关闭自动换行时行高天然一致，无需补齐）。'''
        if any(self._pad_extras):
            self.apply_row_padding([0] * len(self._pad_extras))

    def _padding_tag(self, extra):
        tag = self._pad_tags.get(extra)
        if tag is None:
            # pixels-above/below 标签属性会覆盖 view 的默认行距，所以必须
            # 把基准行距一起写进去，只在下边追加 extra。
            tag = self.buffer.create_tag(
                'diff-align-{}'.format(extra),
                pixels_above_lines=self._space_above,
                pixels_below_lines=self._space_below + extra)
            self._pad_tags[extra] = tag
        return tag

    def _row_tag_range(self, line):
        '''返回能承载段落级属性的区间：非空行到行尾，空行必须盖住 \n
        （GtkTextBuffer 的段落属性挂在段落分隔符上，空区间不上效）。'''
        found, start = self.buffer.get_iter_at_line(line)
        if not found:
            return None
        end = start.copy()
        if start.ends_line():
            # forward_char 移到缓冲区末尾时返回 False 但偏移已经前进，
            # 不能用返回值判断是否成功，下面按偏移是否变化来决定。
            end.forward_char()
        else:
            end.forward_to_line_end()
        if start.get_offset() == end.get_offset():
            return None
        return start, end

    def _apply_row_padding(self, line, extra):
        span = self._row_tag_range(line)
        if span is None:
            return
        start, end = span
        tag = self._padding_tag(extra)
        self.buffer.apply_tag(tag, start, end)
        self._pad_ranges[line] = (tag, start.get_offset(), end.get_offset())

    def _remove_row_padding(self, line):
        applied = self._pad_ranges[line]
        if applied is None:
            return
        tag, start_offset, end_offset = applied
        start = self.buffer.get_iter_at_offset(start_offset)
        end = self.buffer.get_iter_at_offset(end_offset)
        self.buffer.remove_tag(tag, start, end)
        self._pad_ranges[line] = None

    def update_gutter_width(self):
        '''按最长行号位数与当前字体宽度重算行号列宽。

        字体度量在 view realize 前可能还是系统默认值（见 document/gutter
        的同款注释），因此绘制时还会再调一次，宽度有变化才重排。'''
        char_width = FontManager.get_char_width(self.view)
        if char_width <= 0:
            return
        # 换行符号的水平定位与主编辑器 gutter 一样需要字符宽（右边缘让出
        # 一个字符），所以即使列宽没变也要记住最新度量。
        self._char_width = char_width
        # 行号区小图标档位：字号档（em × 0.9，ui-guidelines §3.3），与主编辑器一致。
        self._gutter_icon_size = FontManager.get_gutter_icon_size(self.view)
        if self._gutter_digits is not None:
            digits = self._gutter_digits
        else:
            digits = max((len(str(n)) for n in self.numbers if n is not None), default=1)
        width = (digits * char_width
                 + UIZoomManager.scale_px(_GUTTER_PAD_START)
                 + UIZoomManager.scale_px(_GUTTER_PAD_END))
        if width == self._gutter_width:
            return
        self._gutter_width = width
        # 行号占用的就是 view 的左内缩：正文自动从行号右侧开始，
        # 两者之间不存在另一个控件的边界。
        self.view.set_left_margin(width)
        self.drawing_area.set_size_request(width, -1)

    def _on_scheme_changed(self, buffer, pspec):
        self._foreground_color = None
        self.drawing_area.queue_draw()

    def _foreground(self):
        '''行号颜色：用正文前景色，与主编辑器 gutter 一致。'''
        if self._foreground_color is not None:
            return self._foreground_color
        scheme = self.buffer.get_style_scheme()
        style = scheme.get_style('text') if scheme is not None else None
        fg = _parse_hex_color(style.props.foreground) if style is not None else None
        if fg is None:
            fg = ColorManager.get_ui_color('view_fg_color')
        self._foreground_color = fg
        return self._foreground_color

    def _draw_numbers(self, area, ctx, width, height):
        self.update_gutter_width()
        # 只画数字，不铺底色：背景就是 textview 自己的背景，任何色差都
        # 无处产生。
        Gdk.cairo_set_source_rgba(ctx, self._foreground())

        adjustment = self.scrolled.get_vadjustment()
        scroll_top = adjustment.get_value()
        # get_iter_location 给的是缓冲坐标（不含 view 的 top-margin），而
        # 正文实际绘制在 top-margin 之下，因此换算到控件坐标时要补上它，
        # 否则行号会比正文高出一截。
        top_margin = self.view.get_top_margin()
        total_lines = self.buffer.get_line_count()
        layout = Pango.Layout(self.view.get_pango_context())
        # 行号右对齐到「内缩宽 - 右侧留白」处，即紧贴正文左缘。
        layout.set_width(max(self._gutter_width
                             - UIZoomManager.scale_px(_GUTTER_PAD_END),
                             1) * Pango.SCALE)
        layout.set_alignment(Pango.Alignment.RIGHT)

        # 视口顶所在行；行号 y 用该行首个视觉行的位置（自动换行的续行不重复
        # 编号，与主编辑器一致：续行位置画换行符号，见 draw_newline_symbol）。
        start = self.view.get_line_at_y(scroll_top).target_iter
        line = start.get_line()
        while line < total_lines:
            # 缓冲末尾多补了一个空尾行（承载末行占位行的段落属性），
            # 它不对应任何对齐行，行号留空。
            number = self.numbers[line] if line < len(self.numbers) else None
            _, line_iter = self.buffer.get_iter_at_line(line)
            current = line_iter.copy()
            first_display_line = True
            past_bottom = False
            while True:
                location = self.view.get_iter_location(current)
                y = location.y - scroll_top + top_margin
                if y > height:
                    past_bottom = True
                    break
                if y + location.height >= 0:
                    if first_display_line:
                        if number is not None:
                            layout.set_text(str(number), -1)
                            _, text_height = layout.get_pixel_size()
                            ctx.move_to(0, y + (location.height - text_height) / 2)
                            PangoCairo.show_layout(ctx, layout)
                    else:
                        self._draw_newline_symbol(ctx, y, location.height)
                first_display_line = False
                # 同一逻辑行的下一个视觉行；跨行（换到下一逻辑行）即停。
                if not self.view.forward_display_line(current):
                    break
                if current.get_line() != line:
                    break
            if past_bottom:
                break
            line += 1

    def _draw_newline_symbol(self, ctx, y, line_height):
        '''自动换行产生的续行：在行号位置画 newline-symbolic（同主编辑器）。'''
        size = self._gutter_icon_size or FontManager.get_gutter_icon_size(self.view)
        node = self._get_newline_icon_node(size)
        if node is None:
            return
        # 与 document/gutter.draw_newline_symbol 完全同位：行号右边缘再
        # 让出一个字符宽，符号紧贴数字左侧，不越过数字右缘；再按
        # NEWLINE_SYMBOL_*_SHIFT 右移/上移，让符号在字形框内视觉居中。
        char_width = self._char_width or size
        x = round(self._gutter_width - UIZoomManager.scale_px(_GUTTER_PAD_END)
                  - char_width - size + NEWLINE_SYMBOL_X_SHIFT)
        scale = self.view.get_scale_factor() or 1
        ctx.save()
        ctx.translate(x, round(y + (line_height - size) / 3
                               + NEWLINE_SYMBOL_Y_SHIFT))
        ctx.scale(1.0 / scale, 1.0 / scale)
        node.draw(ctx)
        ctx.restore()

    def _get_newline_icon_node(self, size):
        '''把 symbolic 图标渲染成 Gsk.RenderNode 并按 (尺寸, 缩放) 缓存。

        与 document/gutter 的同名方法一致：按设备缩放倍数渲染纹理，
        HiDPI/分数缩放下不发虚；图标未安装时返回 None（不画符号）。'''
        scale_factor = self.view.get_scale_factor() or 1
        key = (size, scale_factor)
        node = self._newline_icon_nodes.get(key)
        if node is not None:
            return node
        display = self.view.get_display()
        theme = Gtk.IconTheme.get_for_display(display)
        paintable = theme.lookup_icon('newline-symbolic', None, size, scale_factor,
                                      Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
        if paintable is None:
            return None
        pixel_size = size * scale_factor
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, pixel_size, pixel_size)
        node = snapshot.to_node()
        self._newline_icon_nodes[key] = node
        return node


class DiffWindow(Adw.Window):
    '''单文件并排 diff 窗口（标准窗口，右上角关闭按钮）。'''

    def __init__(self, path, old_text, new_text, parent=None):
        super().__init__()
        build_info.apply_devel_style(self)
        self.set_title(os.path.basename(path))
        # 查看器窗口豁免 §6.5 档位：代码审阅横向空间优先（980×620）。
        self.set_default_size(UIZoomManager.scale_px(980), UIZoomManager.scale_px(620))
        if parent is not None:
            self.set_transient_for(parent)
            # 主窗口关闭时一并关掉，避免留下孤儿窗口。
            self.set_destroy_with_parent(True)

        self._settings = ServiceLocator.get_settings()
        self._settings_callback = None
        self._syncing = False
        self._align_id = None

        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle(
            title=os.path.basename(path), subtitle=path)
        # 标题是文件名、副标题是完整路径：中间省略保留扩展名与路径末端。
        ellipsize_window_title(self.window_title)
        self.window_title.set_tooltip_text(path_helpers.collapse_home(path))
        self.headerbar.set_title_widget(self.window_title)
        self.toolbar_view.add_top_bar(self.headerbar)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        # 顶部不留白：正文卡片直接顶到标题栏下沿。
        self.content.set_margin_top(0)
        self.content.set_margin_bottom(UIZoomManager.scale_px(12))
        self.content.set_margin_start(UIZoomManager.scale_px(12))
        self.content.set_margin_end(UIZoomManager.scale_px(12))
        self.toolbar_view.set_content(self.content)
        self.set_content(self.toolbar_view)

        rows = align_lines(old_text, new_text)
        truncated = len(rows) > MAX_DIFF_LINES
        if truncated:
            rows = rows[:MAX_DIFF_LINES]

        if not rows:
            empty = Gtk.Label(label=_('No changes in this file'))
            empty.add_css_class('dimmed')
            empty.set_vexpand(True)
            empty.set_valign(Gtk.Align.CENTER)
            self.content.append(empty)
        else:
            self._build_columns(rows)
            if truncated:
                note = Gtk.Label(label=_('Diff truncated: too many lines to display'))
                note.add_css_class('dimmed')
                note.add_css_class('caption')
                note.set_halign(Gtk.Align.START)
                self.content.append(note)

        # Esc 关闭：标准窗口没有 Adw.Dialog 的默认 Esc 处理。
        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self._on_key_pressed)
        self.add_controller(key_controller)

        self._settings_callback = self.on_settings_changed
        self._settings.connect('settings_changed', self._settings_callback)
        self.connect('close-request', self._on_close_request)
        # 明暗 / 高对比度切换要同步刷新改动行底色（语义色随主题变化）。
        style_manager = Adw.StyleManager.get_default()
        self._theme_handlers = [
            style_manager.connect('notify::dark', self._on_theme_changed),
            style_manager.connect('notify::high-contrast', self._on_theme_changed),
        ]

        _open_windows.add(self)

    def set_files(self, files, heading=None, selected_index=0):
        """可选多文件切换：``files`` 为 ``[(path, old_text, new_text), ...]``。

        多于 1 个文件时在标题栏右侧放文件下拉框，切换时原地重载并排 diff
        内容并同步标题；``heading`` 非空时作为标题前缀保留上下文。
        ``selected_index`` 指定下拉框初始选中项（默认 0，Git 页行为不变）；
        调用方需用同一项的内容构造窗口正文。
        单文件或空列表不显示下拉框。
        """
        self._file_entries = list(files or [])
        self._diff_heading = heading
        if not self._file_entries:
            return
        index = selected_index if 0 <= selected_index < len(self._file_entries) else 0
        if heading:
            first_path = self._file_entries[index][0]
            title = '{} — {}'.format(heading, os.path.basename(first_path))
            self.set_title(title)
            self.window_title.set_title(title)
            self.window_title.set_tooltip_text('{} ({})'.format(first_path, heading))
        if len(self._file_entries) <= 1:
            return
        store = Gtk.StringList()
        for path, _old, _new in self._file_entries:
            store.append(path)
        self._file_dropdown = Gtk.DropDown(model=store)
        self._file_dropdown.set_tooltip_text(_('Select changed file'))
        # 先定好选中项再接线：窗口正文已由调用方按该文件构造，无需重载。
        self._file_dropdown.set_selected(index)
        self.headerbar.pack_end(self._file_dropdown)
        self._file_dropdown.connect('notify::selected', self._on_file_selected)

    def _on_file_selected(self, dropdown, _pspec):
        index = dropdown.get_selected()
        if index < 0 or index >= len(getattr(self, '_file_entries', [])):
            return
        path, old_text, new_text = self._file_entries[index]
        title = '{} — {}'.format(self._diff_heading, os.path.basename(path)) if getattr(self, '_diff_heading', None) else os.path.basename(path)
        self.set_title(title)
        self.window_title.set_title(title)
        self.window_title.set_subtitle(path_helpers.collapse_home(path))
        self.window_title.set_tooltip_text(path_helpers.collapse_home(path))
        rows = align_lines(old_text, new_text)
        if len(rows) > MAX_DIFF_LINES:
            rows = rows[:MAX_DIFF_LINES]
        self._install_columns(rows)

    def _build_columns(self, rows):
        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.add_css_class('diff-card')
        # GTK4 没有 overflow 属性，圆角裁剪靠 set_overflow(HIDDEN)
        # （与 .editor-card / .preview-card 同一做法）。
        self.card.set_overflow(Gtk.Overflow.HIDDEN)
        self.card.set_vexpand(True)

        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.paned.set_wide_handle(True)
        self.paned.set_vexpand(True)
        # 不调 set_position：让 Gtk.Paned 保持默认的 -1（两栏等分），
        # 窗口缩放时也持续等分；写死 480 会让窗口变宽后左宽右窄，同一段
        # 未改动文字在两栏换行行数不同，整篇 diff 立即错位。
        self.card.append(self.paned)
        self.content.append(self.card)

        self._install_columns(rows)

    def _install_columns(self, rows):
        '''创建（或替换）栏并接好滚动、对齐接线。

        单侧内容为空（整文件新增 / 删除、首个标签等）时只显示有内容的一栏
        并铺满窗口：另一侧若仍占去半幅，正文看起来像从窗口中线才开始。
        '''
        digits = shared_gutter_digits(rows)
        show_old = any(old_line for old_line, _new_line, _kind in rows)
        show_new = any(new_line for _old_line, new_line, _kind in rows)
        if not show_old and not show_new:
            show_old = show_new = True
        old_column = _DiffColumn(rows, 'old', self._settings, digits) if show_old else None
        new_column = _DiffColumn(rows, 'new', self._settings, digits) if show_new else None
        # 切换文件可能把原来挂在 end 栏的控件改挂到 start，先摘下旧子件。
        self.paned.set_start_child(None)
        self.paned.set_end_child(None)
        self.old_column = old_column
        self.new_column = new_column
        if old_column is not None and new_column is not None:
            self.paned.set_start_child(old_column.overlay)
            self.paned.set_end_child(new_column.overlay)
            self._sync_scrolling(old_column.scrolled, new_column.scrolled)
        elif old_column is not None:
            self.paned.set_start_child(old_column.overlay)
        elif new_column is not None:
            self.paned.set_start_child(new_column.overlay)
        # 换行宽度/窗口尺寸/字号变化会让整篇重排（adjustment changed），
        # 届时逐行重算两栏渲染高度并补齐留白。
        for column in (old_column, new_column):
            if column is None:
                continue
            column.scrolled.get_vadjustment().connect(
                'changed', lambda adjustment: self._schedule_alignment())
            column.view.connect('map', lambda view: self._schedule_alignment())
        self._schedule_alignment()

    def _schedule_alignment(self, delay_ms=0):
        '''合并同一轮布局里的多次触发，在主循环空闲（或延迟后）
        重算行对齐。'''
        if self._align_id is not None:
            return
        if delay_ms > 0:
            self._align_id = GLib.timeout_add(delay_ms, self._run_alignment)
        else:
            self._align_id = GLib.idle_add(self._run_alignment)

    def _run_alignment(self):
        '''逐行比较两栏渲染高度，给较矮的一行追加底部留白（VSCode 的
        view zone 对齐）。标签落盘后要等下一轮布局刷新才量得到新高度，
        所以每改一轮就再排一次校验，直到两栏逐行等高为止。'''
        self._align_id = None
        columns = self._columns()
        if len(columns) != 2:
            return False
        old_column, new_column = columns
        if not (old_column.wrap_enabled and new_column.wrap_enabled):
            # 不换行时每行都是单视觉行，两栏行高天然一致。
            for column in columns:
                column.clear_row_padding()
            return False
        if old_column.view.get_width() <= 0 or new_column.view.get_width() <= 0:
            return False
        old_heights = old_column.measure_row_heights()
        new_heights = new_column.measure_row_heights()
        if len(old_heights) != len(new_heights):
            return False
        old_extras, new_extras, changed = row_padding(
            old_heights, new_heights,
            old_column.pad_extras, new_column.pad_extras)
        if changed:
            old_column.apply_row_padding(old_extras)
            new_column.apply_row_padding(new_extras)
            # 新留白要等下一轮布局刷新后才量得到新高度：隔一小段时间
            # 校验一次（合并掉本次 apply 触发的 changed 空闲回调），
            # 确认两栏逐行等高才停。
            if self._align_id is not None:
                GLib.source_remove(self._align_id)
                self._align_id = None
            self._schedule_alignment(delay_ms=16)
        return False

    def _sync_scrolling(self, first, second):
        '''两栏纵向滚动互跟随。

        行高已经逐行配平（见 _run_alignment），同一对齐行在两栏里的 y 与
        内容总高度完全相同，直接镜像调整值即可，不再按行号重新换算——
        那样在两侧换行行数不同时反而会引入偏移。
        重入保护：set_value 会再发 value-changed，不拦就会两栏互相推。'''

        def follow(source, target):
            if self._syncing:
                return
            self._syncing = True
            try:
                target.get_vadjustment().set_value(
                    source.get_vadjustment().get_value())
            finally:
                self._syncing = False

        first.get_vadjustment().connect(
            'value-changed', lambda adjustment: follow(first, second))
        second.get_vadjustment().connect(
            'value-changed', lambda adjustment: follow(second, first))

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section != 'preferences':
            return
        if item == 'enable_line_wrapping':
            for column in self._columns():
                column.apply_wrap_mode(value)
            self._schedule_alignment()
        elif item == 'editor_style_scheme':
            scheme = ServiceLocator.get_style_scheme()
            for column in self._columns():
                column.buffer.set_style_scheme(scheme)

    def _columns(self):
        return [column for column in
                (getattr(self, 'old_column', None), getattr(self, 'new_column', None))
                if column is not None]

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def _on_close_request(self, window):
        self._teardown()
        return False

    def _on_theme_changed(self, *_args):
        for column in (getattr(self, 'old_column', None),
                       getattr(self, 'new_column', None)):
            if column is not None:
                column.refresh_diff_tag_colors()

    def _teardown(self):
        if self._align_id is not None:
            GLib.source_remove(self._align_id)
            self._align_id = None
        for handler_id in getattr(self, '_theme_handlers', ()):
            try:
                Adw.StyleManager.get_default().disconnect(handler_id)
            except (TypeError, ValueError):
                pass
        self._theme_handlers = []
        if self._settings_callback is not None:
            try:
                self._settings.disconnect('settings_changed', self._settings_callback)
            except (TypeError, KeyError, AttributeError):
                pass
            self._settings_callback = None
        _open_windows.discard(self)
