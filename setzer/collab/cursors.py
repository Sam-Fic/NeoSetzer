#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''TeXWerk 协作者远端光标与选区绘制层（GTK DrawingArea overlay，不进 buffer）。

任何标签都不插入 GtkTextBuffer（避免污染 Y.Text）；只画在 source_view 上方的
Gtk.Overlay 上，坐标计算方式与 multicursor.py 一致。远端协作者颜色统一用与
Adw.Avatar 同款名字哈希对应渐变的上端浅亮色标（与协作者胶囊头像、成员列表头像同色系），
只在 NeoSetzer 本地显示生效，不改 awareness 上报的颜色协议。
'''

import traceback

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk, Pango, PangoCairo

from setzer.app.color_manager import ColorManager

# 名牌胶囊几何（与 annotation_badge.py 的全圆角胶囊一致：radius = height / 2）。
# 水平内边距取 sm 档 6px、垂直内边距 2px，紧贴光标线上方。
LABEL_HORIZONTAL_PADDING = 6
LABEL_VERTICAL_PADDING = 2

_DARK_TEXT_RGB = (0.1, 0.1, 0.12)
_LIGHT_TEXT_RGB = (1.0, 1.0, 1.0)


def _rgba_from_hex(color_hex, fallback=(0.21, 0.52, 0.89)):
    rgba = Gdk.RGBA()
    if isinstance(color_hex, str) and rgba.parse(color_hex):
        return (rgba.red, rgba.green, rgba.blue)
    return fallback


# libadwaita Adw.Avatar（1.9.x）14 组 linear-gradient 的上端浅亮色标（每组第一个色标，
# 取自 styles/gtk.css 中 avatar.color1..color14 的 background-image 起点）。
# 哈希规则与 adw-avatar.c 一致：g_str_hash(完整 text) % 14 + 1（djb2 over UTF-8 字节）。
# 光标竖线/选区/名字胶囊需要纯色，取渐变中最明亮的一端；胶囊头像仍直接用 Adw.Avatar 渐变组件。
_ADW_AVATAR_BRIGHT_HEX = (
    '#83b6ec', '#7ad9f1', '#8de6b1', '#b5e98a', '#f8e359', '#ffcb62', '#ffa95a',
    '#f78773', '#e973ab', '#cb78d4', '#9e91e8', '#e3cf9c', '#be916d', '#c0bfbc',
)


def _g_str_hash(text):
    # GLib g_str_hash 在 x86_64 等 char 默认有符号的平台遍历的是 signed char：
    # UTF-8 多字节字符（中文、全角符号、emoji 等 >= 0x80 的字节）按负数累加。
    # 若按无符号字节算，ASCII 名字一致，但含中文/emoji 的协作者会算错 color1..14，
    # 导致胶囊头像（libadwaita 内部用真 g_str_hash）与远端光标/名牌颜色不一致。
    h = 5381
    for byte in text.encode('utf-8'):
        signed_byte = byte - 256 if byte >= 0x80 else byte
        h = ((h << 5) + h + signed_byte) & 0xFFFFFFFF
    return h


def adw_avatar_color_class(text):
    '''Adw.Avatar 的 color1..color14 编号；空 text 在 libadwaita 里随机，这里固定兜底。'''
    value = text if isinstance(text, str) and text else 'Anonymous'
    return (_g_str_hash(value) % len(_ADW_AVATAR_BRIGHT_HEX)) + 1


def adw_avatar_bright_hex(text):
    return _ADW_AVATAR_BRIGHT_HEX[adw_avatar_color_class(text) - 1]


def adw_avatar_bright_rgb(text):
    return _rgba_from_hex(adw_avatar_bright_hex(text))


def _relative_luminance(rgb):
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(max(0.0, min(1.0, float(v)))) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def label_text_color(cursor_rgb):
    '''按 WCAG 对比度为光标色胶囊挑选白字或深字（谁对比度高用谁）。'''
    bg_lum = _relative_luminance(cursor_rgb)
    candidates = (_LIGHT_TEXT_RGB, _DARK_TEXT_RGB)

    def contrast(rgb):
        fg_lum = _relative_luminance(rgb)
        hi, lo = max(bg_lum, fg_lum), min(bg_lum, fg_lum)
        return (hi + 0.05) / (lo + 0.05)

    return max(candidates, key=contrast)


def _rounded_rect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -1.570796, 0)
    cr.arc(x + w - r, y + h - r, r, 0, 1.570796)
    cr.arc(x + r, y + h - r, r, 1.570796, 3.141592)
    cr.arc(x + r, y + r, r, 3.141592, 4.712389)
    cr.close_path()


class DocCursorOverlay(object):
    '''单个文档的远端光标叠层。'''

    def __init__(self, document):
        self.document = document
        self.buffer = document.source_buffer
        self.view = document.source_view
        self.peers = []

        self.draw_area = Gtk.DrawingArea()
        self.draw_area.set_hexpand(True)
        self.draw_area.set_vexpand(True)
        self.draw_area.set_can_focus(False)
        self.draw_area.set_can_target(False)
        self.draw_area.set_draw_func(self._on_draw, None)

        self.overlay = None
        parent = self.view.get_parent()
        while parent is not None:
            if isinstance(parent, Gtk.Overlay):
                parent.add_overlay(self.draw_area)
                self.overlay = parent
                break
            parent = parent.get_parent()

        self._signals = []
        scrolled = self.view.get_parent()
        if isinstance(scrolled, Gtk.ScrolledWindow):
            for adj in (scrolled.get_hadjustment(), scrolled.get_vadjustment()):
                if adj is not None:
                    self._signals.append((adj, adj.connect('value-changed', self._queue_draw)))
        self._document_view = getattr(document, 'view', None)
        if self._document_view is not None and hasattr(self._document_view, 'add_size_observer'):
            self._document_view.add_size_observer(self._queue_draw)
        self._changed_id = self.buffer.connect('changed', self._queue_draw)
        # 注意：PangoCairo.create_layout 的参数是 cairo_t，不是 Pango.Context！
        # 由 widget 的 Pango.Context 创建 Layout 要用 Pango.Layout.new(...)。
        self._layout = Pango.Layout.new(self.draw_area.get_pango_context())
        font = Pango.FontDescription.from_string('Sans 9')
        font.set_weight(Pango.Weight.BOLD)
        self._layout.set_font_description(font)

    def update_peers(self, peers):
        if self.draw_area is None:
            return
        self.peers = list(peers or [])
        self.draw_area.set_visible(bool(self.peers))
        self.draw_area.queue_draw()

    def _queue_draw(self, *args):
        if self.draw_area is not None:
            self.draw_area.queue_draw()
        return False

    def _rect_to_draw_space(self, cursor_rect):
        try:
            view_x, view_y = self.view.buffer_to_window_coords(
                Gtk.TextWindowType.WIDGET, cursor_rect.x, cursor_rect.y)
            translated = self.view.translate_coordinates(
                self.draw_area, view_x, view_y)
            if translated is None:
                return None
            dx, dy = translated
            return dx, dy, cursor_rect.height
        except Exception:
            return None

    def _on_draw(self, widget, cr, width, height, user_data):
        if not self.peers or self.buffer is None:
            return
        margin = 40
        for peer in self.peers:
            head = peer.get('head')
            anchor = peer.get('anchor')
            if head is None:
                continue
            try:
                head_it = self.buffer.get_iter_at_offset(min(head, self.buffer.get_char_count()))
                head_rect = self.view.get_iter_location(head_it)
            except Exception:
                continue
            head_pos = self._rect_to_draw_space(head_rect)
            if head_pos is None:
                continue
            hx, hy, hh = head_pos
            r, g, b = adw_avatar_bright_rgb(peer.get('name'))
            anchor_pos = None
            if anchor is not None and anchor != head:
                try:
                    start_cp = min(anchor, head)
                    end_cp = max(anchor, head)
                    end_cp = min(end_cp, self.buffer.get_char_count())
                    a_it = self.buffer.get_iter_at_offset(start_cp)
                    b_it = self.buffer.get_iter_at_offset(end_cp)
                    rect_a = self.view.get_iter_location(a_it)
                    rect_b = self.view.get_iter_location(b_it)
                    pa = self._rect_to_draw_space(rect_a)
                    pb = self._rect_to_draw_space(rect_b)
                    if pa is not None and pb is not None:
                        anchor_pos = (pa, pb)
                except Exception:
                    anchor_pos = None

            if anchor_pos is not None:
                (ax, ay, ah), (bx, by, bh) = anchor_pos
                cr.set_source_rgba(r, g, b, ColorManager.OPACITY_AREA_FILL)
                if abs(ay - by) < 2:
                    x0 = min(ax, bx)
                    w0 = max(abs(bx - ax), 2)
                    cr.rectangle(x0, min(ay, by), w0, max(ah, bh))
                    cr.fill()

            if -margin <= hx <= width + margin and -margin <= hy <= height + margin:
                cr.set_source_rgba(r, g, b, 1.0)
                cr.set_line_width(2.0)
                cr.move_to(hx, hy)
                cr.line_to(hx, hy + hh)
                cr.stroke()

                name = (peer.get('name') or '').strip()[:24]
                if name:
                    PangoCairo.update_layout(cr, self._layout)
                    self._layout.set_text(name, -1)
                    ink, logical = self._layout.get_pixel_extents()
                    lw, lh = logical.width, logical.height
                    pill_w = lw + 2 * LABEL_HORIZONTAL_PADDING
                    pill_h = lh + 2 * LABEL_VERTICAL_PADDING
                    lx = max(0, min(hx, max(0, width - pill_w)))
                    ly = hy - pill_h - 2
                    if ly < 0:
                        ly = hy + hh + 2
                    # 光标色实心胶囊（alpha 1 保证文字对比度），文字色按亮度对比自动选黑/白。
                    cr.set_source_rgba(r, g, b, 1.0)
                    _rounded_rect(cr, lx, ly, pill_w, pill_h, min(pill_w, pill_h) / 2.0)
                    cr.fill()
                    tr, tg, tb = label_text_color((r, g, b))
                    cr.set_source_rgba(tr, tg, tb, 1.0)
                    cr.move_to(lx + LABEL_HORIZONTAL_PADDING, ly + LABEL_VERTICAL_PADDING)
                    PangoCairo.show_layout(cr, self._layout)

    def shutdown(self):
        for obj, hid in self._signals:
            try:
                obj.disconnect(hid)
            except Exception:
                pass
        self._signals = []
        try:
            self.buffer.disconnect(self._changed_id)
        except Exception:
            pass
        if (self._document_view is not None
                and hasattr(self._document_view, 'remove_size_observer')):
            self._document_view.remove_size_observer(self._queue_draw)
        self._document_view = None
        if self.overlay is not None and self.draw_area is not None and self.draw_area.get_parent() is self.overlay:
            self.overlay.remove_overlay(self.draw_area)
        self.overlay = None
        self.draw_area = None
        self.document = None


class CursorOverlayManager(object):
    '''按文档维护远端光标叠层，并把同源 peers 分发给各文档 minimap；随会话清理。'''

    def __init__(self):
        self.overlays = {}
        self._minimap_peers = {}

    def get_peers_for_doc(self, doc):
        return list(self._minimap_peers.get(doc, ()))

    def _push_minimap_peers(self, doc, doc_peers):
        overview = getattr(doc, 'overview_map', None)
        if overview is not None:
            try:
                overview.set_collaborator_peers(list(doc_peers))
            except Exception:
                pass
        if doc_peers:
            self._minimap_peers[doc] = list(doc_peers)
        else:
            self._minimap_peers.pop(doc, None)

    def update(self, managed_docs, peers):
        active_docs = set()
        prev_minimap_docs = set(self._minimap_peers.keys())
        for doc, rel_info in managed_docs.items():
            if doc is None or rel_info is None:
                continue
            project_id = None
            if isinstance(rel_info, tuple):
                project_id, rel_path = rel_info
            else:
                rel_path = rel_info
            if rel_path is None:
                continue
            active_docs.add(doc)
            doc_peers = [
                p for p in peers
                if p.get('file') == rel_path and p.get('head') is not None
                and (project_id is None or p.get('_project_id') == project_id)
            ]
            self._push_minimap_peers(doc, doc_peers)
            overlay = self.overlays.get(doc)
            if not doc_peers:
                if overlay is not None:
                    overlay.shutdown()
                    self.overlays.pop(doc, None)
                continue
            if overlay is None:
                overlay = None
                try:
                    overlay = DocCursorOverlay(doc)
                except Exception:
                    traceback.print_exc()
                    if overlay is not None:
                        overlay.shutdown()
                    continue
                if overlay.overlay is None:
                    overlay.shutdown()
                    continue
                self.overlays[doc] = overlay
            try:
                overlay.update_peers(doc_peers)
            except Exception:
                pass
        for doc in prev_minimap_docs - active_docs:
            self._push_minimap_peers(doc, [])
        for doc in list(self.overlays.keys()):
            if doc not in active_docs:
                self.overlays[doc].shutdown()
                self.overlays.pop(doc, None)

    def shutdown(self):
        for doc in list(self._minimap_peers.keys()):
            self._push_minimap_peers(doc, [])
        self._minimap_peers.clear()
        for overlay in list(self.overlays.values()):
            overlay.shutdown()
        self.overlays.clear()
