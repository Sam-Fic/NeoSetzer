#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''AI 批注编号角标的共享外观常量与纯几何路径。'''

import math


BADGE_HEIGHT = 20
BADGE_HORIZONTAL_PADDING = 4
BADGE_RADIUS = 10
BADGE_GAP = 2
BADGE_LINE_NUMBER_GAP = 6
BADGE_STYLE_CLASS = 'ai-annotation-badge'


def badge_width(text_width, scale=1.0):
    '''数字自然宽度加两侧留白，最短为 20px（随 UI 倍率缩放）。'''
    return max(math.ceil(BADGE_HEIGHT * scale),
               math.ceil(text_width + 2 * BADGE_HORIZONTAL_PADDING * scale))


def badge_height(text_height, scale=1.0):
    '''默认最小 20px（随 UI 倍率缩放）；文字自然高度更大时随之增长。'''
    return max(math.ceil(BADGE_HEIGHT * scale), math.ceil(text_height))


def badge_size(text_width, text_height, scale=1.0):
    return badge_width(text_width, scale), badge_height(text_height, scale)


def rounded_badge_path(ctx, x, y, width, height, scale=1.0):
    '''绘制与 CSS pill 外观一致的圆角矩形路径。'''
    radius = min(BADGE_RADIUS * scale, width / 2, height / 2)
    ctx.new_sub_path()
    ctx.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    ctx.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    ctx.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    ctx.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    ctx.close_path()
