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

'''PDF 预览右键菜单：页级图片操作命名、Copy 选区语义与 AI 置灰。'''

import builtins
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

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
        self.document = SimpleNamespace(settings=SimpleNamespace(
            get_value=lambda *args: ai_enabled))

    def copy_selected_text(self):
        self.copied_text = True

    def get_selection_payload(self):
        return self.payload

    def visible_diff_rectangles(self):
        return []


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


if __name__ == '__main__':
    unittest.main()