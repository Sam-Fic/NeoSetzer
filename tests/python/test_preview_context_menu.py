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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''PDF 预览右键菜单：页级图片操作命名、Copy 选区语义、AI 置灰与查找复位。'''

import ast
import builtins
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
builtins._ = lambda text: text

_IMPORT_ERROR = None
try:
    from gi.repository import Gio

    from setzer.document.preview.context_menu.context_menu import ContextMenu
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gio = ContextMenu = None
    _IMPORT_ERROR = error


def setUpModule():
    if ContextMenu is None:
        raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)


def _sections(model):
    '''每个 section 的 (label, action, has_target) 列表。'''
    out = []
    for index in range(model.get_n_items()):
        section = model.get_item_link(index, Gio.MENU_LINK_SECTION)
        if section is None:
            continue
        items = []
        for i in range(section.get_n_items()):
            label = section.get_item_attribute_value(i, 'label', None)
            action = section.get_item_attribute_value(i, 'action', None)
            target = section.get_item_attribute_value(i, 'target', None)
            items.append((label.get_string() if label else None,
                          action.get_string() if action else None,
                          target is not None))
        out.append(items)
    return out


class FakePreview:

    showing_diff_pdf = False

    def __init__(self, text='', payload=None, ai_enabled=False):
        self.text_selection_text = text
        self.payload = payload
        self.copied_text = False
        self.search_resets = 0
        self.document = SimpleNamespace(settings=SimpleNamespace(
            get_value=lambda *args: ai_enabled))

    def copy_selected_text(self):
        self.copied_text = True

    def get_selection_payload(self):
        return self.payload

    def visible_diff_rectangles(self):
        return []

    def reset_search(self):
        self.search_resets += 1


def _menu(preview):
    menu = ContextMenu.__new__(ContextMenu)
    menu.preview = preview
    menu._context_actions = ContextMenu._create_context_actions(menu)[1]
    return menu


class PageSectionModelTest(unittest.TestCase):

    def test_page_section_uses_local_copy_and_page_level_image_labels(self):
        sections = _sections(_menu(FakePreview())._build_model(2, None))
        page = next(section for section in sections
                    if section and section[0][0] == 'Copy')
        self.assertEqual([item[0] for item in page],
                         ['Copy', 'Copy Page as Image', 'Save Page as Image…'])
        self.assertEqual(page[0][1], 'preview-context.copy-text')
        self.assertFalse(page[0][2])
        self.assertEqual(page[1][1], 'win.preview-copy-image')
        self.assertTrue(page[1][2])
        self.assertEqual(page[2][1], 'win.preview-save-image')
        self.assertTrue(page[2][2])

    def test_diff_copy_uses_local_selection_action(self):
        preview = FakePreview()
        preview.showing_diff_pdf = True
        sections = _sections(_menu(preview)._build_model(2, None, None))
        page = next(section for section in sections
                    if section and section[0][0] == 'Copy')
        self.assertEqual(page, [('Copy', 'preview-context.copy-text', False)])


class ContextActionStateTest(unittest.TestCase):

    def test_copy_and_ai_are_disabled_without_selection(self):
        menu = _menu(FakePreview())
        menu._sync_context_actions()
        self.assertFalse(menu._context_actions['copy-text'].get_enabled())
        self.assertFalse(menu._context_actions['ai-annotate'].get_enabled())
        self.assertFalse(menu._context_actions['ai-send'].get_enabled())

    def test_copy_enabled_with_text_selection_only(self):
        menu = _menu(FakePreview(text='hello'))
        menu._sync_context_actions()
        self.assertTrue(menu._context_actions['copy-text'].get_enabled())
        self.assertFalse(menu._context_actions['ai-annotate'].get_enabled())

    def test_ai_enabled_with_selection_payload(self):
        menu = _menu(FakePreview(text='hello', payload={'kind': 'text'}))
        menu._sync_context_actions()
        self.assertTrue(menu._context_actions['ai-annotate'].get_enabled())
        self.assertTrue(menu._context_actions['ai-send'].get_enabled())

    def test_copy_action_activation_matches_activate_signal_signature(self):
        preview = FakePreview(text='hello')
        menu = _menu(preview)
        menu._context_actions['copy-text'].activate(None)
        self.assertTrue(preview.copied_text)


PREVIEW_PY = REPO / 'setzer' / 'document' / 'preview' / 'preview.py'


def _load_preview_method(method_name):
    '''把 Preview 的单个方法 exec 到隔离 namespace，绕开真实 Preview 构造。'''
    tree = ast.parse(PREVIEW_PY.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Preview')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(PREVIEW_PY), 'exec'),
         namespace)
    return namespace[method_name]


class SearchStateResetTest(unittest.TestCase):
    '''Preview.reset_search：命中高亮与查询游标必须一起消失。

    命中高亮写进 ``visible_synctex_rectangles``——和 SyncTeX 定位高亮同一条
    绘制通道。不清掉的话，关掉查找框后页面上还留着一个来源不明的定位框。
    '''

    def setUp(self):
        self.reset = _load_preview_method('reset_search')

    def _preview(self, rectangles):
        return SimpleNamespace(
            _search_query='omega',
            _search_page=4,
            visible_synctex_rectangles=rectangles,
            presenter=SimpleNamespace(cancel_fade_loop=mock.Mock()),
            set_synctex_rectangles=mock.Mock(),
            view=SimpleNamespace(drawing_area=SimpleNamespace(
                queue_draw=mock.Mock())))

    def test_leftover_highlight_is_cleared_and_redrawn(self):
        highlight = [{'page': 2, 'h': 1.0, 'v': 2.0, 'width': 3.0, 'height': 4.0}]
        model = self._preview(highlight)
        self.reset(model)
        self.assertEqual(model._search_query, '')
        self.assertEqual(model._search_page, 0)
        # 淡出循环还在跑的话，会把已清掉的高亮又画回来。
        model.presenter.cancel_fade_loop.assert_called_once_with()
        model.set_synctex_rectangles.assert_called_once_with([])
        model.view.drawing_area.queue_draw.assert_called_once_with()

    def test_without_highlight_no_redundant_redraw(self):
        model = self._preview([])
        self.reset(model)
        self.assertEqual(model._search_query, '')
        self.assertEqual(model._search_page, 0)
        model.set_synctex_rectangles.assert_not_called()
        model.view.drawing_area.queue_draw.assert_not_called()


class SearchPopoverCloseTest(unittest.TestCase):
    '''关掉查找框：旧查询词与活动导航态不能留到下次打开。'''

    def _menu(self, preview):
        menu = ContextMenu.__new__(ContextMenu)
        menu.preview = preview
        menu.current_page_number = 3
        menu.search_popover = object()
        menu.search_entry = SimpleNamespace(set_text=mock.Mock())
        return menu

    def test_closing_clears_entry_and_resets_preview(self):
        preview = FakePreview()
        menu = self._menu(preview)
        ContextMenu._on_search_closed(menu, None)
        menu.search_entry.set_text.assert_called_once_with('')
        self.assertIsNone(menu.current_page_number)
        self.assertEqual(preview.search_resets, 1)

    def test_closing_without_entry_still_resets_preview(self):
        preview = FakePreview()
        menu = self._menu(preview)
        menu.search_entry = None
        ContextMenu._on_search_closed(menu, None)
        self.assertIsNone(menu.current_page_number)
        self.assertEqual(preview.search_resets, 1)


if __name__ == '__main__':
    unittest.main()