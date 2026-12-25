#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''TeXWerk 协作者远端光标与选区绘制层（GTK DrawingArea overlay，不进 buffer）。

任何标签都不插入 GtkTextBuffer（避免污染 Y.Text）；只画在 source_view 上方的
Gtk.Overlay 上，坐标计算方式与 multicursor.py 一致。颜色使用 TeXWerk 分配的
协作者主题色 + ColorManager 语义表面色，不写死浅/深色背景。
'''

import traceback

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk, Pango, PangoCairo

from setzer.app.color_manager import ColorManager


def _rgba_from_hex(color_hex, fallback=(0.21, 0.52, 0.89)):
    rgba = Gdk.RGBA()
    if isinstance(color_hex, str) and rgba.parse(color_hex):
        return (rgba.red, rgba.green, rgba.blue)
    return fallback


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
            r, g, b = _rgba_from_hex(peer.get('color'))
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
                    lx = max(0, min(hx, width - lw - 12))
                    ly = hy - lh - 6
                    if ly < 0:
                        ly = hy + hh + 2
                    bg = ColorManager.get_ui_color('popover_bg_color')
                    cr.set_source_rgba(bg.red, bg.green, bg.blue, 0.92)
                    _rounded_rect(cr, lx, ly, lw + 8, lh + 4, 3)
                    cr.fill()
                    cr.set_source_rgba(r, g, b, 1.0)
                    cr.move_to(lx + 4, ly + 2)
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
    '''按文档维护远端光标叠层；随文档开关或会话停止清理。'''

    def __init__(self):
        self.overlays = {}

    def update(self, managed_docs, peers):
        active_docs = set()
        for doc, rel_path in managed_docs.items():
            if doc is None or rel_path is None:
                continue
            active_docs.add(doc)
            doc_peers = [
                p for p in peers
                if p.get('file') == rel_path and p.get('head') is not None
            ]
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
        for doc in list(self.overlays.keys()):
            if doc not in active_docs:
                self.overlays[doc].shutdown()
                self.overlays.pop(doc, None)

    def shutdown(self):
        for overlay in list(self.overlays.values()):
            overlay.shutdown()
        self.overlays.clear()
