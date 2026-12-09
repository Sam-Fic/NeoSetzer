#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Esc 关闭弹窗的兜底。
#
# libadwaita 的 Esc 关闭是挂在 floating / bottom sheet 的 sheet_bin 上的
# LOCAL shortcut，只有焦点在弹窗子树里时才生效。承载窗口的
# DialogEscapeController 在冒泡阶段补一次：只在没人消费 Esc、且窗口里确实
# 有可见 Adw.Dialog 时才关闭它。PDF 预览独立窗口另有窗口级 Esc：先取消
# 框选/选区，再退出全屏，非全屏时才收回侧边栏。

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
DIALOG_ESCAPE_SOURCE = 'setzer/dialogs/helpers/dialog_viewgtk.py'
PDF_PREVIEW_SOURCE = 'setzer/workspace/pdf_preview_window/pdf_preview_window.py'
KEY_ESCAPE = 0xff1b
MOD_MASK = 0x0f


def load_method(source_path, class_name, method_name, namespace):
    source = ROOT / source_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


def load_function(source_path, function_name, namespace):
    source = ROOT / source_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    fn = next(node for node in tree.body
              if isinstance(node, ast.FunctionDef) and node.name == function_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[function_name]


class DialogEscapeControllerTest(unittest.TestCase):

    def setUp(self):
        gtk = mock.Mock()
        gtk.accelerator_get_default_mod_mask.return_value = MOD_MASK
        gdk = mock.Mock()
        gdk.KEY_Escape = KEY_ESCAPE
        self.on_key_pressed = load_method(DIALOG_ESCAPE_SOURCE,
                                          'DialogEscapeController', 'on_key_pressed',
                                          {'Gtk': gtk, 'Gdk': gdk})
        self.controller = mock.Mock()
        self.dialog = mock.Mock()

    def make_controller(self, visible_dialog):
        obj = mock.Mock()
        obj.window.get_visible_dialog.return_value = visible_dialog
        return obj

    def test_escape_closes_the_visible_dialog(self):
        obj = self.make_controller(self.dialog)
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        self.dialog.close.assert_called_once_with()

    def test_escape_without_a_dialog_is_left_alone(self):
        obj = self.make_controller(None)
        self.assertFalse(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))

    def test_modified_escape_is_left_alone(self):
        obj = self.make_controller(self.dialog)
        self.assertFalse(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 1))
        self.dialog.close.assert_not_called()

    def test_other_keys_are_left_alone(self):
        obj = self.make_controller(self.dialog)
        self.assertFalse(self.on_key_pressed(obj, self.controller, 0x20, 0, 0))
        self.dialog.close.assert_not_called()


class PdfPreviewWindowEscapeTest(unittest.TestCase):

    def setUp(self):
        gtk = mock.Mock()
        gtk.accelerator_get_default_mod_mask.return_value = MOD_MASK
        gdk = mock.Mock()
        gdk.KEY_Escape = KEY_ESCAPE
        self.on_key_pressed = load_method(PDF_PREVIEW_SOURCE, 'PdfPreviewWindow',
                                          '_on_key_pressed', {'Gtk': gtk, 'Gdk': gdk})
        self.controller = mock.Mock()

    def make_window(self, dialog=None, preview=None, fullscreen=False):
        obj = mock.Mock()
        obj.get_visible_dialog.return_value = dialog
        obj.is_fullscreen.return_value = fullscreen
        doc = mock.Mock() if preview is not None else None
        if doc is not None:
            doc.preview = preview
        obj.workspace.get_preview_target_document.return_value = doc
        return obj

    def test_escape_closes_the_window_when_nothing_is_active(self):
        preview = mock.Mock()
        preview.controller.on_key_pressed.return_value = False
        obj = self.make_window(preview=preview)
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        obj.close.assert_called_once_with()

    def test_escape_cancels_preview_state_before_closing(self):
        preview = mock.Mock()
        preview.controller.on_key_pressed.return_value = True
        obj = self.make_window(preview=preview)
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        preview.controller.on_key_pressed.assert_called_once_with(
            self.controller, KEY_ESCAPE, 0, 0)
        obj.unfullscreen.assert_not_called()
        obj.close.assert_not_called()

    def test_escape_exits_fullscreen_before_closing_the_window(self):
        preview = mock.Mock()
        preview.controller.on_key_pressed.return_value = False
        obj = self.make_window(preview=preview, fullscreen=True)
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        obj.unfullscreen.assert_called_once_with()
        obj.close.assert_not_called()

    def test_escape_closes_a_visible_dialog_first(self):
        dialog = mock.Mock()
        obj = self.make_window(dialog=dialog)
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        dialog.close.assert_called_once_with()
        obj.close.assert_not_called()

    def test_modified_escape_is_left_alone(self):
        obj = self.make_window()
        self.assertFalse(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 1))
        obj.close.assert_not_called()

    def test_other_keys_are_left_alone(self):
        obj = self.make_window()
        self.assertFalse(self.on_key_pressed(obj, self.controller, 0x20, 0, 0))
        obj.close.assert_not_called()

    def test_escape_without_a_document_still_pops_the_window_in(self):
        obj = self.make_window()
        self.assertTrue(self.on_key_pressed(obj, self.controller, KEY_ESCAPE, 0, 0))
        obj.close.assert_called_once_with()


class CloseDialogOnStopSearchTest(unittest.TestCase):
    '''常驻过滤框：stop-search 应还原为关闭宿主弹窗。'''

    def setUp(self):
        self.dialog_class = type('FakeDialog', (), {})
        adw = SimpleNamespace(Dialog=self.dialog_class)
        self.connect_helper = load_function(DIALOG_ESCAPE_SOURCE,
                                            'close_dialog_on_stop_search',
                                            {'Adw': adw})
        self.entry = mock.Mock()

    def capture_callback(self):
        self.connect_helper(self.entry)
        handler = self.entry.connect.call_args[0]
        self.assertEqual(handler[0], 'stop-search')
        return handler[1]

    def test_stop_search_closes_the_host_dialog(self):
        dialog = self.dialog_class()
        dialog.close = mock.Mock()
        middle = mock.Mock()
        middle.get_parent.return_value = dialog
        self.entry.get_parent.return_value = middle
        self.capture_callback()(self.entry)
        dialog.close.assert_called_once_with()

    def test_stop_search_outside_a_dialog_does_nothing(self):
        self.entry.get_parent.return_value = None
        self.capture_callback()(self.entry)


class PersistentSearchEntryWiringTest(unittest.TestCase):
    '''拿到焦点就吞掉 Esc 的常驻搜索框，必须显式接管 stop-search。'''

    SOURCES = [
        'setzer/command_palette/dialog.py',
        'setzer/dialogs/bibliography_manager/bibliography_manager.py',
        'setzer/dialogs/document_wizard/pages/page_beamer_settings.py',
        'setzer/dialogs/document_wizard/pages/page_general_settings.py',
        'setzer/document/preview/context_menu/context_menu.py',
        'setzer/popovers/document_switcher/document_switcher.py',
        'setzer/popovers/document_chooser/document_chooser.py',
    ]

    def test_each_search_entry_stop_is_handled(self):
        for relative_path in self.SOURCES:
            tree = ast.parse((ROOT / relative_path).read_text(encoding='utf-8'))
            handled = any(
                (isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute)
                 and node.func.attr == 'connect'
                 and node.args
                 and isinstance(node.args[0], ast.Constant)
                 and node.args[0].value == 'stop-search')
                or (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == 'close_dialog_on_stop_search')
                for node in ast.walk(tree))
            self.assertTrue(handled, relative_path)


if __name__ == '__main__':
    unittest.main()