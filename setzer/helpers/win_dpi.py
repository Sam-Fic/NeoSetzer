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

'''Windows 高 DPI 检测与分数缩放补偿计算（gi-free，可脱离 GTK 单测）。

背景：GTK4 的 Win32 后端把显示器 DPI 按整数除法折算成 surface scale：
``max(1, dpix // 96)``（见 gdk/win32/gdkdisplay-win32.c）。于是：

- 125% / 150% / 175% 等分数缩放被 floor 成 1×，GTK 布局固定 1×；
- 200% / 250% / 300% 的整数部分由 GTK 自己的 surface scale（1→2、2→3…）
  以物理像素渲染，是清晰的。

而 Windows 期望应用的视觉比例是 ``dpix / 96``（144 dpi = 1.5×）。
GtkSettings:gtk-xft-dpi 在 Win32 上默认还会返回系统 DPI（144×1024），
若不管它就会「组件 1×、文字 1.5×」错位；入口 setzer.in 因此先把文字
基线压回 96 dpi，使文字与 1× 布局对齐。

本模块补上剩余的小数部分：``system_scale = (dpix / 96) / max(1, floor(dpix / 96))``
落在 [1, 2)（144 dpi → 1.5，120 dpi → 1.25，192 dpi → 1.0 不补偿），
由 setzer/app/ui_zoom.py 乘进 gtk-xft-dpi 与镜像样式表，用应用级缩放
把字体/图标补到与系统一致的视觉比例（padding 等主题几何量仍为 1×，
无法在不重写主题的前提下全局缩放，这是既定取舍）。

注意：GetDpiForSystem 等 API 只在进程已设置 DPI 感知后返回真实值。
GTK 打开 win32 display 时会自行设置，本模块只在 GTK 初始化之后被调用。
'''

import math
import sys

USER_DEFAULT_DPI = 96
# Windows 显示缩放上限 500%；理论补偿倍率恒 < 2（整数部分归 GTK），
# 上界给 4 留冗余，越界夹断防损坏数据把界面放到不可用。
MAX_COMPENSATION = 4.0


def fractional_compensation(dpi, scale_factor=1):
    '''把系统 DPI 折算成 GTK 整数缩放之外的补偿倍率。

    dpi: 系统/显示器 DPI（96 = 100%，144 = 150%）。
    scale_factor: GTK 已采用的整数缩放因子（GdkMonitor.get_scale_factor）。
    返回 1.0 表示无需补偿（非 Windows、整数倍缩放或数据无效）。
    '''
    try:
        dpi_value = float(dpi)
        scale_value = float(scale_factor)
    except (TypeError, ValueError):
        return 1.0
    if not (math.isfinite(dpi_value) and math.isfinite(scale_value)):
        return 1.0
    if dpi_value <= 0 or scale_value <= 0:
        return 1.0
    # GTK 只可能用正整数缩放；异常小数向下取整，最小 1。
    scale_value = max(1.0, float(int(scale_value)))
    factor = (dpi_value / USER_DEFAULT_DPI) / scale_value
    # 容差内视为无补偿：96@1x、192@2x、288@3x 等整数倍缩放。
    if factor <= 1.0 + 1e-6:
        return 1.0
    # 量化到 1/1024 避免浮点尾巴进入 dpi 乘法（144/96 = 1.5 本身精确）。
    return min(MAX_COMPENSATION, round(factor * 1024) / 1024.0)


def system_dpi():
    '''读取当前进程的 Windows 系统 DPI（96/120/144/…）；失败返回 None。

    非 Windows 直接返回 None（调用方回落 1.0，不触碰任何补偿）。
    优先 GetDpiForSystem（Win10 1607+，受进程 DPI 感知影响），
    不可用时回退 GDI GetDeviceCaps(LOGPIXELSX)。
    '''
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        try:
            getter = user32.GetDpiForSystem
            getter.restype = ctypes.c_uint
            getter.argtypes = []
            dpi = int(getter())
            if dpi > 0:
                return dpi
        except (AttributeError, OSError):
            pass

        gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        hdc = user32.GetDC(None)
        if not hdc:
            return None
        try:
            dpi = int(gdi32.GetDeviceCaps(hdc, 88))  # LOGPIXELSX
        finally:
            user32.ReleaseDC(None, hdc)
        return dpi if dpi > 0 else None
    except Exception:
        return None