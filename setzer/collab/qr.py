#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''系统 libqrencode 二维码编码与 GTK4 矢量绘制（不引入 Python 第三方依赖）。

优先加载 libqrencode.so.4 / libqrencode.so / 系统 ldconfig 解析到的库名；调用
`QRcode_encodeString8bit`（强制 byte mode，URL 含百分号编码时不会误入数字/汉字模式），
把 `QRcode` 矩阵拷成纯 Python 列表后立即 `QRcode_free`，不让 C 指针跨函数存活。

二维码内容区固定白底深模块（不随主题变暗）：深色模式也能被手机摄像头识别，
四周保留规范要求的 4 模块静区（quiet zone）。
'''

import ctypes
import ctypes.util

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.app.ui_zoom import UIZoomManager

_ECLEVEL_M = 1  # QRecLevel: L=0, M=1, Q=2, H=3；M 级纠错率 15%，体积与容错平衡
_QUIET_ZONE_MODULES = 4


class _QRcodeStruct(ctypes.Structure):
    _fields_ = [
        ('version', ctypes.c_int),
        ('width', ctypes.c_int),
        ('data', ctypes.POINTER(ctypes.c_ubyte)),
    ]


_lib_cache = None
_lib_checked = False


def _load_libqrencode():
    global _lib_cache, _lib_checked
    if _lib_checked:
        return _lib_cache
    _lib_checked = True
    candidates = ['libqrencode.so.4', 'libqrencode.so']
    found = ctypes.util.find_library('qrencode')
    if found and found not in candidates:
        candidates.insert(0, found)
    for name in candidates:
        try:
            lib = ctypes.CDLL(name)
            lib.QRcode_encodeString8bit.argtypes = [
                ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
            lib.QRcode_encodeString8bit.restype = ctypes.POINTER(_QRcodeStruct)
            lib.QRcode_free.argtypes = [ctypes.POINTER(_QRcodeStruct)]
            lib.QRcode_free.restype = None
            _lib_cache = lib
            return lib
        except (OSError, AttributeError):
            continue
    _lib_cache = None
    return None


def encode_qr_matrix(text):
    '''把字符串编码为二维 0/1 列表；库不可用或内容为空/超长时返回 None。'''
    if not text:
        return None
    lib = _load_libqrencode()
    if lib is None:
        return None
    try:
        raw = text.encode('utf-8')
    except UnicodeEncodeError:
        return None
    ptr = lib.QRcode_encodeString8bit(raw, 0, _ECLEVEL_M)  # version=0 自动选最小版本
    if not ptr:
        return None
    try:
        width = int(ptr.contents.width)
        if width <= 0 or width > 200:
            return None
        data = ptr.contents.data
        return [[1 if (data[y * width + x] & 1) else 0 for x in range(width)]
                for y in range(width)]
    finally:
        lib.QRcode_free(ptr)


def matrix_to_luminance_bytes(matrix, scale=4, quiet=_QUIET_ZONE_MODULES):
    '''把矩阵渲染成 8bit 灰度字节串（供测试解码或生成位图使用）。返回 (bytes, side_px)。'''
    n = len(matrix)
    side = (n + 2 * quiet) * scale
    buf = bytearray([255] * (side * side))
    for y in range(n):
        for x in range(n):
            if matrix[y][x]:
                for dy in range(scale):
                    off = ((y + quiet) * scale + dy) * side + (x + quiet) * scale
                    for dx in range(scale):
                        buf[off + dx] = 0
    return bytes(buf), side


class QRCodeWidget(Gtk.DrawingArea):
    '''矢量二维码控件：不拉伸，始终居中保持正方形比例，内容不变时跳过重算。'''

    def __init__(self, size_px=192):
        super().__init__()
        self._matrix = None
        self._text = None
        scaled = UIZoomManager.scale_px(size_px)
        self.set_content_width(scaled)
        self.set_content_height(scaled)
        self.set_size_request(scaled, scaled)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.set_visible(False)
        self.set_draw_func(self._on_draw)
        self.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Share link QR code')])

    def set_text(self, text):
        '''设置二维码内容；返回当前是否已生成有效矩阵。'''
        text = text or ''
        if text == self._text and self._matrix is not None:
            return True
        self._text = text
        self._matrix = encode_qr_matrix(text)
        self.set_visible(self._matrix is not None)
        self.queue_draw()
        return self._matrix is not None

    def get_matrix(self):
        return self._matrix

    def _on_draw(self, area, cr, width, height):
        matrix = self._matrix
        if not matrix or width <= 0 or height <= 0:
            return
        n = len(matrix)
        total = n + 2 * _QUIET_ZONE_MODULES
        cell = min(width, height) / float(total)
        ox = (width - total * cell) / 2.0
        oy = (height - total * cell) / 2.0

        # QR 内容必须保持白底深模块，确保深色主题下手机扫码对比度。
        cr.set_source_rgb(1.0, 1.0, 1.0)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        cr.set_source_rgb(0.06, 0.06, 0.06)
        q = _QUIET_ZONE_MODULES
        # 逐行合并连续黑模块为单个矩形，消除模块间纵向抗锯齿白缝；
        # 高度方向轻微重叠 0.5px，消除非整数缩放下的横向亚像素白线。
        for row in range(n):
            cols = matrix[row]
            x = 0
            while x < n:
                if not cols[x]:
                    x += 1
                    continue
                start = x
                while x < n and cols[x]:
                    x += 1
                run = x - start
                cr.rectangle(
                    ox + (q + start) * cell,
                    oy + (q + row) * cell,
                    run * cell,
                    cell + 0.5)
            cr.fill()
