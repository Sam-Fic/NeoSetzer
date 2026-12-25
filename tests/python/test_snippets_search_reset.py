#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''偏好设置「片段库」二级页的搜索态复位。

PreferencesDialog 是 DialogLocator 里的长生命周期单例，二级页控件不随对话框
关闭销毁：查询词若不清，重开设置列表仍是筛着的。项目惯例是「入口即清」——
命令面板（present）、文档切换器/选择器、Insert Snippet、拼写词表页、文献管理
器都做了。本用例锁住片段库这条入口，并顺带锁住「框已为空时不重建行」，否则每
次进入都会白丢一次列表滚动位置。
'''

import builtins
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
if not hasattr(builtins, 'ngettext'):
    builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural
builtins._ngettext = builtins.ngettext

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.app.service_locator import ServiceLocator
    from setzer.dialogs.preferences.pages.page_snippets import PageSnippets


class FakePreferences:
    '''只记录 push_subpage 的 preferences 替身。'''

    def __init__(self):
        self.pushed = []

        def push_subpage(page):
            self.pushed.append(page)
            return True

        self.view = types.SimpleNamespace(
            push_subpage=push_subpage,
            add_toast=lambda toast: None)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SnippetsSearchResetTest(unittest.TestCase):

    def setUp(self):
        self.config_dir = tempfile.mkdtemp(prefix='neosetzer-snippets-')
        self.addCleanup(shutil.rmtree, self.config_dir, True)
        patcher = mock.patch.object(
            ServiceLocator, 'get_config_folder', return_value=self.config_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.controller = PageSnippets(FakePreferences(), None)
        self.controller.store.create('Environment', 'env', '\\begin{env}')
        self.controller.store.create('Greek tau', 'ta', '\\tau')
        self.controller.refresh()
        self.group = self.controller.list_view
        self.search_entry = self.group.search_entry

    def titles(self):
        return [row.get_title() for row in self.group.rows]

    def test_entering_library_page_drops_previous_filter(self):
        self.search_entry.set_text('greek')
        self.group.on_search_changed(self.search_entry)
        # 命中词以 <b> 加粗（get_title 返回 markup 串，标签内文本仍是原文）。
        self.assertEqual(self.titles(), ['<b>Greek</b> tau'])

        self.controller.on_manage_clicked(None)

        self.assertEqual(self.search_entry.get_text(), '')
        self.assertEqual(self.controller.preferences.pushed,
                         [self.controller.list_page])
        self.assertEqual(self.titles(), ['Environment', 'Greek tau'])

    def test_no_match_placeholder_leaves_when_page_reentered(self):
        self.search_entry.set_text('zzz')
        self.group.on_search_changed(self.search_entry)
        self.assertEqual(self.titles(), [])
        self.assertTrue(self.group.empty_row.get_visible())
        self.assertEqual(self.group.empty_row.get_title(), 'No Matching Snippets')

        self.controller.on_manage_clicked(None)

        self.assertEqual(self.titles(), ['Environment', 'Greek tau'])
        self.assertFalse(self.group.empty_row.get_visible())

    def test_empty_entry_does_not_rebuild_rows(self):
        rows = list(self.group.rows)
        self.controller.on_manage_clicked(None)
        self.assertEqual(self.group.rows, rows)

    def test_insert_snippet_dialog_row_bolds_terms_and_escapes_latex(self):
        from types import SimpleNamespace
        from setzer.dialogs.insert_snippet.insert_snippet import (
            InsertSnippetDialog)

        dialog = InsertSnippetDialog.__new__(InsertSnippetDialog)
        snippet = SimpleNamespace(
            name='Math & Env', trigger='env', body=r'\begin{a} & b', shortcut='')
        row = dialog._create_row(snippet, 'env math')
        self.assertTrue(row.get_use_markup())
        self.assertEqual(row.get_title(), '<b>Math</b> &amp; <b>Env</b>')
        self.assertIn('<b>env</b>', row.get_subtitle())
        self.assertIn('&amp;', row.get_subtitle())

        cleared = dialog._create_row(snippet)
        self.assertEqual(cleared.get_title(), 'Math &amp; Env')


if __name__ == '__main__':
    unittest.main()
