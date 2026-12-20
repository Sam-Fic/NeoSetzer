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
    '''Preview.reset_search：查找命中高亮与查询游标必须一起消失。'''

    def setUp(self):
        self.reset = _load_preview_method('reset_search')
        self.clear = _load_preview_method('clear_search_highlights')
        self.sync_layout = _load_preview_method('_sync_search_layout')

    def _preview(self, rectangles):
        model = SimpleNamespace(
            _search_query='omega',
            _search_page=4,
            _search_current_index=0,
            search_rectangles=rectangles,
            search_current_rectangle=None,
            layout=object(),
            layouter=SimpleNamespace(update_search_rectangles=mock.Mock()),
            view=SimpleNamespace(drawing_area=SimpleNamespace(
                queue_draw=mock.Mock())))
        model.clear_search_highlights = self.clear.__get__(model)
        model._sync_search_layout = self.sync_layout.__get__(model)
        return model

    def test_leftover_highlight_is_cleared_and_redrawn(self):
        highlight = [{'page': 2, 'h': 1.0, 'v': 2.0, 'width': 3.0, 'height': 4.0}]
        model = self._preview(highlight)
        self.reset(model)
        self.assertEqual(model._search_query, '')
        self.assertEqual(model._search_page, 0)
        self.assertEqual(model.search_rectangles, [])
        model.layouter.update_search_rectangles.assert_called_once_with(
            model.layout)
        model.view.drawing_area.queue_draw.assert_called_once_with()

    def test_without_highlight_no_redundant_redraw(self):
        model = self._preview([])
        self.reset(model)
        self.assertEqual(model._search_query, '')
        self.assertEqual(model._search_page, 0)
        model.layouter.update_search_rectangles.assert_not_called()
        model.view.drawing_area.queue_draw.assert_not_called()


class SearchPopoverCloseTest(unittest.TestCase):
    '''关掉查找胶囊：旧查询词与活动导航态不能留到下次打开。'''

    def _menu(self, preview):
        menu = ContextMenu.__new__(ContextMenu)
        menu.preview = preview
        menu.current_page_number = 3
        menu.search_capsule = SimpleNamespace(
            set_visible=mock.Mock(), get_visible=lambda: True)
        menu.search_entry = SimpleNamespace(set_text=mock.Mock())
        menu.search_count_label = None
        return menu

    def test_closing_clears_entry_and_resets_preview(self):
        preview = FakePreview()
        menu = self._menu(preview)
        ContextMenu.close_search(menu)
        menu.search_capsule.set_visible.assert_called_once_with(False)
        menu.search_entry.set_text.assert_called_once_with('')
        self.assertIsNone(menu.current_page_number)
        self.assertEqual(preview.search_resets, 1)

    def test_closing_without_entry_still_resets_preview(self):
        preview = FakePreview()
        menu = self._menu(preview)
        menu.search_entry = None
        ContextMenu.close_search(menu)
        self.assertIsNone(menu.current_page_number)
        self.assertEqual(preview.search_resets, 1)


class SearchHighlightAlignmentTest(unittest.TestCase):
    '''查找命中高亮的坐标换算：Poppler y-up → 页面 top-down 框。'''

    def setUp(self):
        self.convert = _load_preview_method('_convert_search_rectangles')

    def test_poppler_rect_maps_to_topdown_bottom_edge(self):
        # 页面高 800pt；文字框在 y-up 坐标 y1=686（底）、y2=714（顶），
        # 换算到 top-down 应为 top=86、bottom=114。
        item = SimpleNamespace(x1=100.0, y1=686.0, x2=200.0, y2=714.0)
        model = SimpleNamespace(get_page_height=lambda page: 800.0)
        highlights = self.convert(model, 0, [item])
        self.assertEqual(highlights, [{
            'page': 1, 'h': 100.0, 'v': 114.0,
            'width': 100.0, 'height': 28.0,
        }])

    def test_layouter_subtracts_height_for_draw_top(self):
        from setzer.document.preview.preview_layouter import PreviewLayouter

        layout = SimpleNamespace(
            scale_factor=2.0, search_rectangles=None,
            search_current_rectangles=None)
        preview = SimpleNamespace(search_rectangles=[{
            'page': 1, 'h': 100.0, 'v': 114.0,
            'width': 100.0, 'height': 28.0,
        }], search_current_rectangle={
            'page': 1, 'h': 100.0, 'v': 114.0,
            'width': 100.0, 'height': 28.0,
        })
        layouter = PreviewLayouter.__new__(PreviewLayouter)
        layouter.preview = preview
        layouter.update_search_rectangles(layout)
        rect = layout.search_rectangles[0][0]
        self.assertEqual((rect.x, rect.y, rect.width, rect.height),
                         (200.0, 172.0, 200.0, 56.0))
        self.assertEqual(rect.y + rect.height, 228.0)
        # 与页面 top-down 的 y2 对应：800 - 686 = 114 → ×2 = 228。
        current = layout.search_current_rectangles[0][0]
        self.assertEqual((current.x, current.y), (200.0, 172.0))


class SearchNavigationTest(unittest.TestCase):
    '''上一处 / 下一处按全文档命中列表逐条移动，并支持循环。'''

    def setUp(self):
        self.next = _load_preview_method('search_next')
        self.prev = _load_preview_method('search_previous')
        self.position = _load_preview_method('get_search_position')

    def _model(self, index):
        model = SimpleNamespace(
            search_rectangles=[{'page': 1}, {'page': 2}, {'page': 2}],
            _search_current_index=index,
            _set_search_current=mock.Mock())
        model.search_next = self.next.__get__(model)
        model.search_previous = self.prev.__get__(model)
        model.get_search_position = self.position.__get__(model)
        return model

    def test_next_and_previous_wrap_through_all_matches(self):
        model = self._model(0)
        self.assertTrue(model.search_next())
        self.assertEqual(model._set_search_current.call_args,
                         mock.call(1, scroll=True))
        model._search_current_index = 2
        self.assertTrue(model.search_next())
        self.assertEqual(model._set_search_current.call_args,
                         mock.call(0, scroll=True))
        model._search_current_index = 0
        self.assertTrue(model.search_previous())
        self.assertEqual(model._set_search_current.call_args,
                         mock.call(2, scroll=True))

    def test_position_reports_one_based_current_and_total(self):
        self.assertEqual(self._model(1).get_search_position(), (2, 3))
        self.assertEqual(self._model(None).get_search_position(), (0, 3))
        empty = SimpleNamespace(search_rectangles=[], _search_current_index=None)
        empty.get_search_position = self.position.__get__(empty)
        self.assertEqual(empty.get_search_position(), (0, 0))


class SearchCounterAndNavigationWiringTest(unittest.TestCase):
    '''胶囊计数显示当前第几条 / 总条数，按钮接真正的逐条导航。'''

    def _menu(self, preview, text='foo'):
        menu = ContextMenu.__new__(ContextMenu)
        menu.preview = preview
        menu.current_page_number = None
        menu.search_entry = SimpleNamespace(get_text=lambda: text)
        menu.search_count_label = SimpleNamespace(
            set_text=mock.Mock(), set_visible=mock.Mock())
        return menu

    def test_counter_shows_current_of_total(self):
        preview = SimpleNamespace(get_search_position=lambda: (2, 7))
        menu = self._menu(preview)
        ContextMenu._update_search_counter(menu)
        menu.search_count_label.set_text.assert_called_once_with('2 of 7')
        menu.search_count_label.set_visible.assert_called_once_with(True)

    def test_counter_hidden_for_empty_query(self):
        preview = SimpleNamespace(get_search_position=lambda: (0, 0))
        menu = self._menu(preview, text='   ')
        ContextMenu._update_search_counter(menu)
        menu.search_count_label.set_text.assert_called_once_with('')
        menu.search_count_label.set_visible.assert_called_once_with(False)

    def test_next_and_previous_call_preview_navigation(self):
        preview = SimpleNamespace(
            search_next=mock.Mock(), search_previous=mock.Mock(),
            get_search_position=lambda: (1, 3))
        menu = self._menu(preview)
        ContextMenu._on_search_next(menu)
        preview.search_next.assert_called_once_with()
        ContextMenu._on_search_prev(menu)
        preview.search_previous.assert_called_once_with()
        self.assertEqual(
            menu.search_count_label.set_text.call_args_list[-1],
            mock.call('1 of 3'))

    def test_changed_query_starts_from_visible_page(self):
        preview = SimpleNamespace(
            search=mock.Mock(),
            clear_search_highlights=mock.Mock(),
            get_search_position=lambda: (1, 2))
        menu = self._menu(preview)
        ContextMenu._on_search_changed(menu, menu.search_entry)
        preview.search.assert_called_once_with('foo', start_page=0)


class SearchSessionTest(unittest.TestCase):
    '''全文档命中收集、逐条上一处/下一处与计数位置。'''

    _METHODS = (
        'search', '_collect_search_matches', '_convert_search_rectangles',
        '_visible_page_index', '_sync_search_layout', '_set_search_current',
        'search_next', 'search_previous', 'get_search_position',
        'clear_search_highlights',
    )

    def _page(self, rects):
        return SimpleNamespace(
            find_text=lambda query: list(rects) if query == 'alpha' else [])

    def _preview(self):
        def rect(x, y1, x2, y2):
            return SimpleNamespace(x1=x, y1=y1, x2=x2, y2=y2)
        pages = [
            self._page([rect(10, 700, 60, 714), rect(80, 700, 130, 714)]),
            self._page([rect(10, 500, 60, 514)]),
        ]
        model = SimpleNamespace(
            poppler_document=SimpleNamespace(
                get_n_pages=lambda: len(pages),
                get_page=lambda index: pages[index]),
            _search_query='',
            _search_page=0,
            search_rectangles=[],
            _search_current_index=None,
            search_current_rectangle=None,
            layout=SimpleNamespace(get_page_by_offset=lambda offset: 1),
            layouter=SimpleNamespace(update_search_rectangles=mock.Mock()),
            view=SimpleNamespace(
                content=SimpleNamespace(scrolling_offset_y=0),
                drawing_area=SimpleNamespace(queue_draw=mock.Mock())),
            get_page_height=lambda page: 800.0,
            _scroll_to_rectangle=mock.Mock(return_value=True))
        for name in self._METHODS:
            setattr(model, name,
                    _load_preview_method(name).__get__(model))
        return model

    def test_collects_all_pages_and_navigates_each_match(self):
        model = self._preview()
        self.assertTrue(model.search('alpha'))
        self.assertEqual(len(model.search_rectangles), 3)
        self.assertEqual(model.get_search_position(), (1, 3))
        self.assertEqual(model.search_current_rectangle['page'], 1)

        self.assertTrue(model.search_next())
        self.assertEqual(model.get_search_position(), (2, 3))
        self.assertTrue(model.search_next())
        self.assertEqual(model.get_search_position(), (3, 3))
        self.assertEqual(model.search_current_rectangle['page'], 2)
        self.assertTrue(model.search_next())
        self.assertEqual(model.get_search_position(), (1, 3))

        self.assertTrue(model.search_previous())
        self.assertEqual(model.get_search_position(), (3, 3))

    def test_start_page_prefers_first_match_on_or_after_page(self):
        model = self._preview()
        self.assertTrue(model.search('alpha', start_page=1))
        self.assertEqual(model.get_search_position(), (3, 3))

    def test_no_match_clears_previous_highlights(self):
        model = self._preview()
        self.assertTrue(model.search('alpha'))
        self.assertFalse(model.search('zzz'))
        self.assertEqual(model.search_rectangles, [])
        self.assertEqual(model.get_search_position(), (0, 0))
        self.assertIsNone(model.search_current_rectangle)


if __name__ == '__main__':
    unittest.main()