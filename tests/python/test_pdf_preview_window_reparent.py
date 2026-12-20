#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''PDF 预览弹出窗口的面板 reparent 契约。

面板带父控件时 Gtk.Box.append / Gtk.Stack.add_named 只会打一条警告并
静默丢弃 —— 独立窗口就整片空白。本测试锁住：
- set_panel 无论面板是否已有父控件，都要真正挂到窗口内容区并可见/可扩展；
- take_panel 之后面板完全脱离父控件，可被侧栏重新 add_named；
- 合并标题栏时工具与状态文本在左、档位切换与 More 在右，主窗口专属控件不迁移，收回顺序不变。
无显示环境整体跳过（GTK 无 display 时实例化自定义子类会段错误）。
'''

import builtins
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
builtins.ngettext = lambda s, p, n: s if n == 1 else p

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Pango', '1.0')
from gi.repository import Adw, Gdk, Gtk, Pango

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.workspace.pdf_preview_window import pdf_preview_window


class FakeWorkspace:
    def __init__(self, main_window):
        self.main_window = main_window

    def connect(self, *args):
        pass

    def get_preview_target_document(self):
        return None

    def is_preview_popped_out(self):
        return False


@unittest.skipUnless(gtk_ready, 'needs a real GDK display')
class PanelReparentTest(unittest.TestCase):

    def setUp(self):
        self.parent_window = Adw.Window()
        self.workspace = FakeWorkspace(self.parent_window)
        self.window = pdf_preview_window.PdfPreviewWindow(self.workspace)

    def tearDown(self):
        self.window.destroy()
        self.parent_window.destroy()

    def test_set_panel_reparents_from_stack(self):
        stack = Gtk.Stack()
        panel = Gtk.Box()
        stack.add_named(panel, 'preview')
        self.window.set_panel(panel)

        self.assertIs(panel.get_parent(), self.window.content_box)
        self.assertTrue(panel.get_visible())
        self.assertTrue(panel.get_vexpand())

    def test_set_panel_handles_widget_that_still_has_a_parent(self):
        holder = Gtk.Box()
        panel = Gtk.Box()
        holder.append(panel)

        self.window.set_panel(panel)

        self.assertIs(panel.get_parent(), self.window.content_box)
        self.assertIsNone(holder.get_first_child())

    def test_take_panel_unparents_for_sidebar_reuse(self):
        panel = Gtk.Box()
        self.window.set_panel(panel)
        returned = self.window.take_panel()

        self.assertIs(returned, panel)
        self.assertIsNone(panel.get_parent())
        # 侧栏可以重新挂载（父控件残留时 add_named 会被静默丢弃）。
        stack = Gtk.Stack()
        stack.add_named(panel, 'preview')
        self.assertIs(panel.get_parent(), stack)

    def test_toolbar_merges_into_headerbar_and_restores_order(self):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        # 真实面板把工具栏包在 Gtk.WindowHandle 里；handle 在子件 unparent()
        # 后会残留旧 child 指针，必须覆盖这条真实结构。
        handle = Gtk.WindowHandle()
        handle.set_child(toolbar)
        panel.toolbar = toolbar
        panel.toolbar_handle = handle
        page_spin = Gtk.SpinButton.new_with_range(1, 1, 1)
        paging_label = Gtk.Label(label='of 1')
        stale_label = Gtk.Label(label='Build failed')
        stale_label.set_hexpand(True)
        diff_count_label = Gtk.Label(label='98 changes')
        diff_count_label.set_hexpand(True)
        mode_switch = Gtk.Button(label='Modes')
        more_button = Gtk.Button(label='More')
        back_button = Gtk.Button(label='Back')
        window_controls = Gtk.WindowControls()
        panel.page_spin = page_spin
        panel.paging_of_label = paging_label
        panel.stale_label = stale_label
        panel.diff_count_label = diff_count_label
        panel.mode_switch_overlay = mode_switch
        panel.more_button = more_button
        original_children = [
            back_button, page_spin, paging_label, stale_label,
            diff_count_label, mode_switch, more_button, window_controls,
        ]
        for child in original_children:
            toolbar.append(child)
        panel.append(handle)
        self.parent_window.preview_back_button = back_button
        self.parent_window.preview_window_controls = window_controls

        self.window.set_panel(panel)

        # 常驻工具与状态文本进 HeaderBar 左组，档位切换与 More 收纳进右组。
        for child in (page_spin, paging_label, stale_label, diff_count_label):
            self.assertIs(child.get_parent(), self.window.toolbar_start)
        for child in (mode_switch, more_button):
            self.assertIs(child.get_parent(), self.window.toolbar_end)
        # 主窗口专属控件不迁入独立窗口，也不会丢失。
        self.assertIsNone(back_button.get_parent())
        self.assertIsNone(window_controls.get_parent())
        self.assertIsNone(toolbar.get_parent())
        self.assertFalse(stale_label.get_hexpand())
        self.assertFalse(diff_count_label.get_hexpand())

        self.window.take_panel()

        restored = []
        child = toolbar.get_first_child()
        while child is not None:
            restored.append(child)
            child = child.get_next_sibling()
        self.assertEqual(restored, original_children)
        # 收回后必须真正挂回 handle；只比较 handle.get_child() 不够——
        # GTK 会保留旧指针，父级却可能仍是 None。
        self.assertIs(toolbar.get_parent(), handle)
        self.assertIs(handle.get_child(), toolbar)
        self.assertIs(panel.get_first_child(), handle)
        self.assertTrue(stale_label.get_hexpand())
        self.assertTrue(diff_count_label.get_hexpand())

        # 同一窗口对象会在下次弹出时复用，必须能完整再迁移一次。
        if panel.get_parent() is not None:
            panel.unparent()
        self.window.set_panel(panel)
        self.assertIs(stale_label.get_parent(), self.window.toolbar_start)
        self.assertIs(mode_switch.get_parent(), self.window.toolbar_end)
        self.window.take_panel()
        self.assertIs(toolbar.get_parent(), handle)
        self.assertEqual(self.window._toolbar_connections, [])

    def test_document_title_ellipsizes_instead_of_widening_window(self):
        label = self.window.document_title
        self.assertEqual(label.get_ellipsize(), Pango.EllipsizeMode.MIDDLE)
        self.assertEqual(label.get_width_chars(), 16)
        self.assertGreaterEqual(label.get_max_width_chars(), label.get_width_chars())


if __name__ == '__main__':
    unittest.main()
