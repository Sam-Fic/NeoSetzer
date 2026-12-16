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

# PDF 常规页面边界（200 英寸见方）。超过后布局坐标和页面几何不再可靠。
# 面积上限需覆盖 A0（约 803 万 pt²）并留余量，否则正常大幅面图纸会被拒绝。
MAX_PAGE_SIDE_PT = 14400.0
MAX_PAGE_AREA_PT2 = 16000000.0

RASTER_BYTES_PER_PIXEL = 4
MAX_RASTER_SIDE_PX = 16384
DISPLAY_MAX_RASTER_BYTES = 64 * 1024 * 1024
SELECTION_MAX_RASTER_BYTES = 16 * 1024 * 1024


def valid_page_size(width, height):
    '''页面尺寸是否可用于布局（PDF points）。'''
    try:
        width = float(width)
        height = float(height)
    except (TypeError, ValueError):
        return False
    return (math.isfinite(width) and math.isfinite(height)
            and 0 < width <= MAX_PAGE_SIDE_PT
            and 0 < height <= MAX_PAGE_SIDE_PT
            and width * height <= MAX_PAGE_AREA_PT2)


def fit_raster_size(logical_width, logical_height, device_scale, max_bytes,
                    max_side=MAX_RASTER_SIDE_PX):
    '''把一张栅格限制在单边与字节预算内，保持宽高比。

    logical_width/height 为逻辑尺寸，device_scale 是逻辑单位到像素的密度。
    返回 (像素宽, 像素高, 实际密度, 是否降级)；输入无效或预算容不下
    1 像素时返回 None。超出预算时统一降低密度，不分别截断宽高。
    '''
    try:
        logical_width = float(logical_width)
        logical_height = float(logical_height)
        device_scale = float(device_scale)
        max_bytes = int(max_bytes)
        max_side = int(max_side)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not math.isfinite(logical_width) or not math.isfinite(logical_height)
            or logical_width <= 0 or logical_height <= 0
            or not math.isfinite(device_scale) or device_scale <= 0
            or max_bytes < RASTER_BYTES_PER_PIXEL
            or max_side < 1):
        return None
    # 极小正数相乘可能下溢为 0，极大数可能溢出为 inf；两者都无法保持
    # 宽高比地估算栅格尺寸（前者还会让下面的 sqrt 除零）。
    area = logical_width * logical_height
    if not math.isfinite(area) or area <= 0:
        return None

    def dimensions(scale):
        width = min(max_side, max(1, int(logical_width * scale)))
        height = min(max_side, max(1, int(logical_height * scale)))
        return width, height

    raw_width_f = logical_width * device_scale
    raw_height_f = logical_height * device_scale
    if math.isfinite(raw_width_f) and math.isfinite(raw_height_f):
        raw_width = max(1, int(raw_width_f))
        raw_height = max(1, int(raw_height_f))
    else:
        # 目标密度下尺寸溢出：必然超过单边上限，按上限降级。
        raw_width = max_side + 1
        raw_height = max_side + 1
    clamped = (raw_width > max_side or raw_height > max_side
               or raw_width * raw_height * RASTER_BYTES_PER_PIXEL > max_bytes)
    max_pixels = max_bytes // RASTER_BYTES_PER_PIXEL
    limit = min(device_scale,
                max_side / logical_width,
                max_side / logical_height,
                math.sqrt(max_pixels / area))
    scale = min(device_scale, limit)
    if not clamped:
        return raw_width, raw_height, device_scale, False

    for _attempt in range(8):
        width, height = dimensions(scale)
        if width * height <= max_pixels:
            return width, height, scale, True
        if width == 1 or height == 1:
            # 一边已到 1 像素下限，乘积随另一边线性变化；用 sqrt 会收敛过慢。
            factor = max_pixels / (width * height)
        else:
            factor = math.sqrt(max_pixels / (width * height))
        scale *= min(0.99, factor)
    return None
