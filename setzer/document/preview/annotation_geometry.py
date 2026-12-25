#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 批注角标的纯几何计算，不依赖 GTK。'''

import math

from setzer.document.ai_annotations.annotation_badge import (
    BADGE_GAP,
    BADGE_HEIGHT,
    BADGE_MIN_WIDTH,
)


PAGE_PADDING = 2
DEFAULT_BADGE_SIZE = (BADGE_MIN_WIDTH, BADGE_HEIGHT)

# 区域框选的“实质相交”：窄边至少覆盖较小元素对应边长的 20%，
# 且大元素最多只要求 4pt，避免巨图/长行需要过大的交集。
AREA_INTERSECTION_RATIO = 0.20
AREA_MAX_EDGE_REQUIREMENT = 4.0
FLOAT_EPSILON = 1e-9


def normalize_rect(rect):
    '''任意拖动方向的四角矩形 → (x1, y1, x2, y2)。'''
    x1, y1, x2, y2 = rect
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def clamp_rect_to_page(rect, page_width, page_height):
    '''把未旋转 points 矩形裁进当前页；完全在页外时返回 None。'''
    x1, y1, x2, y2 = normalize_rect(rect)
    x1, y1 = max(0.0, x1), max(0.0, y1)
    x2, y2 = min(float(page_width), x2), min(float(page_height), y2)
    if x2 - x1 <= FLOAT_EPSILON or y2 - y1 <= FLOAT_EPSILON:
        return None
    return (x1, y1, x2, y2)


def rect_intersection(first, second):
    '''正面积交集；仅边线/点接触返回 None。'''
    ax1, ay1, ax2, ay2 = normalize_rect(first)
    bx1, by1, bx2, by2 = normalize_rect(second)
    x1, y1 = max(ax1, bx1), max(ay1, by1)
    x2, y2 = min(ax2, bx2), min(ay2, by2)
    if x2 - x1 <= FLOAT_EPSILON or y2 - y1 <= FLOAT_EPSILON:
        return None
    return (x1, y1, x2, y2)


def substantial_intersection(selection_rect, element_rect):
    '''选择框是否实质选中文字行/图片等元素。

    阈值取 ``min(4pt, 20% × min(选择框边长, 元素边长))``。小选择框完整
    位于大元素内时由选择框决定阈值；大框擦过大元素边缘时，4pt 封顶。
    '''
    selection = normalize_rect(selection_rect)
    element = normalize_rect(element_rect)
    intersection = rect_intersection(selection, element)
    if intersection is None:
        return False
    selection_w = selection[2] - selection[0]
    selection_h = selection[3] - selection[1]
    element_w = element[2] - element[0]
    element_h = element[3] - element[1]
    if min(selection_w, selection_h, element_w, element_h) <= FLOAT_EPSILON:
        return False
    ix1, iy1, ix2, iy2 = intersection
    intersection_w = ix2 - ix1
    intersection_h = iy2 - iy1
    required_w = min(AREA_MAX_EDGE_REQUIREMENT,
                     AREA_INTERSECTION_RATIO * min(selection_w, element_w))
    required_h = min(AREA_MAX_EDGE_REQUIREMENT,
                     AREA_INTERSECTION_RATIO * min(selection_h, element_h))
    return (intersection_w + FLOAT_EPSILON >= required_w
            and intersection_h + FLOAT_EPSILON >= required_h)


def synctex_rectangle_to_topdown(rectangle):
    '''SyncTeX 的 v 是框底边距页顶；转成 Poppler/Cairo 的 top-down 矩形。'''
    left = rectangle['h']
    top = rectangle['v'] - rectangle['height']
    return (left, top, left + rectangle['width'], rectangle['v'])


def original_point_to_page_local(point, page_size, rotation, scale):
    '''未旋转 PDF points（y-down）→ 未旋转 page-local 画布 CSS 坐标。

    返回值已经包含当前缩放和页面旋转，但不含水平 margin 与页顶偏移；
    因此可直接在 presenter 恢复旋转后的 page-local 上下文里绘制 upright
    徽标，也便于 overlay widget 定位。
    '''
    x_pt, y_pt = point
    page_width, page_height = page_size
    rotation = rotation % 360
    if rotation == 0:
        return x_pt * scale, y_pt * scale

    original_width = page_width * scale
    original_height = page_height * scale
    if rotation in (90, 270):
        displayed_width, displayed_height = original_height, original_width
    else:
        displayed_width, displayed_height = original_width, original_height

    original_cx = original_width / 2.0
    original_cy = original_height / 2.0
    displayed_cx = displayed_width / 2.0
    displayed_cy = displayed_height / 2.0
    theta = math.radians(rotation)
    cosine = math.cos(theta)
    sine = math.sin(theta)
    dx = x_pt * scale - original_cx
    dy = y_pt * scale - original_cy
    return (displayed_cx + dx * cosine - dy * sine,
            displayed_cy + dx * sine + dy * cosine)


def page_local_to_original_point(point, page_size, rotation, scale):
    """未旋转 page-local 画布 CSS 坐标 → 未旋转 PDF points（y-down）。

    与 ``original_point_to_page_local`` 互为逆变换；选择、链接命中和反向
    SyncTeX 共用同一旋转中心定义。"""
    x_css, y_css = point
    page_width, page_height = page_size
    rotation = rotation % 360
    if rotation == 0:
        return x_css / scale, y_css / scale

    original_width = page_width * scale
    original_height = page_height * scale
    if rotation in (90, 270):
        displayed_width, displayed_height = original_height, original_width
    else:
        displayed_width, displayed_height = original_width, original_height

    dx = x_css - displayed_width / 2.0
    dy = y_css - displayed_height / 2.0
    theta = math.radians(rotation)
    cosine = math.cos(theta)
    sine = math.sin(theta)
    return ((original_width / 2.0 + dx * cosine + dy * sine) / scale,
            (original_height / 2.0 - dx * sine + dy * cosine) / scale)


def _displayed_page_size(page_size, rotation, scale):
    width, height = page_size
    if rotation % 360 in (90, 270):
        width, height = height, width
    return width * scale, height * scale


def _overlaps(first, second, gap=BADGE_GAP):
    left, top, width, height = first
    other_left, other_top, other_width, other_height = second
    return not (left + width + gap <= other_left
                or other_left + other_width + gap <= left
                or top + height + gap <= other_top
                or other_top + other_height + gap <= top)


def _inside(rect, page_width, page_height):
    left, top, width, height = rect
    return (PAGE_PADDING <= left
            and PAGE_PADDING <= top
            and left + width <= page_width - PAGE_PADDING
            and top + height <= page_height - PAGE_PADDING)


def _candidate_positions(anchor_x, anchor_y, width, height):
    '''锚点左上外侧优先，再按确定顺序向四周扩展。'''
    positions = [
        (anchor_x - width, anchor_y - height),
        (anchor_x + BADGE_GAP, anchor_y - height),
        (anchor_x - width, anchor_y + BADGE_GAP),
        (anchor_x + BADGE_GAP, anchor_y + BADGE_GAP),
    ]
    for distance in range(1, 7):
        vertical = distance * (height + BADGE_GAP)
        horizontal = distance * (width + BADGE_GAP)
        positions.extend([
            (anchor_x - width, anchor_y - height - vertical),
            (anchor_x + BADGE_GAP, anchor_y - height - vertical),
            (anchor_x - width - horizontal, anchor_y - height),
        ])
    return positions


def layout_badges(markers, page_sizes, rotation, scale):
    '''为批注锚点布置不重叠的 upright 徽标。

    markers: [{'page', 'rect', 'badge_size', ...}]，rect 为未旋转
    top-down points。返回原 marker 的拷贝，并附加 page-local
    ``badge_rect=(x, y, width, height)``。
    '''
    ordered = sorted(markers, key=lambda marker: (
        marker['page'], marker['rect'][1], marker['rect'][0],
        marker.get('number', 0), marker.get('annotation_id', 0)))
    occupied = {}
    result = []
    for marker in ordered:
        page = marker['page']
        if page < 0 or page >= len(page_sizes):
            continue
        page_size = page_sizes[page]
        page_width, page_height = _displayed_page_size(
            page_size, rotation, scale)
        width, height = marker.get('badge_size', DEFAULT_BADGE_SIZE)
        if width > page_width - 2 * PAGE_PADDING:
            width = max(1, page_width - 2 * PAGE_PADDING)
        if height > page_height - 2 * PAGE_PADDING:
            height = max(1, page_height - 2 * PAGE_PADDING)
        anchor_x, anchor_y = original_point_to_page_local(
            (marker['rect'][0], marker['rect'][1]),
            page_size, rotation, scale)
        # 超页锚点（如排版溢出导致的 bbox x1 远超页宽）钳回页边界：候选位置
        # 才能仍在页内，而不是全部落空后被兜底扫描堆到页左上。
        anchor_x = min(max(anchor_x, 0.0), page_width)
        anchor_y = min(max(anchor_y, 0.0), page_height)
        page_occupied = occupied.setdefault(page, [])
        chosen = None
        for candidate_x, candidate_y in _candidate_positions(
                anchor_x, anchor_y, width, height):
            candidate = (candidate_x, candidate_y, width, height)
            if (_inside(candidate, page_width, page_height)
                    and not any(_overlaps(candidate, other)
                                for other in page_occupied)):
                chosen = candidate
                break
        if chosen is None:
            # 极端密集锚点：在页内按固定间隙扫描第一个空位，仍保证确定性。
            step = max(BADGE_GAP, 4)
            for candidate_y in range(PAGE_PADDING,
                                     max(PAGE_PADDING,
                                         int(page_height - height - PAGE_PADDING) + 1),
                                     step):
                for candidate_x in range(PAGE_PADDING,
                                         max(PAGE_PADDING,
                                             int(page_width - width - PAGE_PADDING) + 1),
                                         step):
                    candidate = (candidate_x, candidate_y, width, height)
                    if not any(_overlaps(candidate, other)
                               for other in page_occupied):
                        chosen = candidate
                        break
                if chosen is not None:
                    break
        if chosen is None:
            # 页面本身小于徽标时保底显示，避免角标完全消失。
            chosen = (PAGE_PADDING, PAGE_PADDING, width, height)
        page_occupied.append(chosen)
        laid_out = dict(marker)
        laid_out['badge_rect'] = chosen
        result.append(laid_out)
    return result


def hit_test_badges(markers, x, y):
    '''命中测试使用与 widget 定位完全相同的画布矩形。'''
    for marker in reversed(markers):
        left, top, width, height = marker['canvas_rect']
        if left <= x <= left + width and top <= y <= top + height:
            return marker
    return None
