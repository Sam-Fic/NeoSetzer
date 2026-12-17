#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# @string 宏编辑弹窗（_StringsDialog）的未保存改动关闭守卫。
#
# 旧实现只在标题栏 Close 的 `_on_close_requested` 里判 `_dirty`，而搜索框的
# stop-search 与 libadwaita 的原生 Esc 都直接 `close()`：改过宏再按 Esc 就
# 悄悄丢了编辑。修法是 Adw.Dialog 的标准做法（同
# setzer/dialogs/preferences/pages/page_snippets.py 的片段编辑器）：脏缓冲时
# 把 can-close 置 False，所有关闭入口都收敛到 close-attempt，由它统一弹
# 「Discard Unsaved Changes?」。
#
# 三段：逻辑分支用 AST 取出方法、跑在复刻 can-close 语义的替身上（无需显示）；
# 接线用 AST 静态断言（守卫没接上时替身只是在测自己写的语义）；最后在有显示
# 时用真实 _StringsDialog 锁住 libadwaita 前提本身——close() 在 can-close=False
# 时只发 close-attempt、不关弹窗，确认框的 discard 响应才真的关得掉。

import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
sys.path.insert(0, str(REPO))

SOURCE = 'setzer/dialogs/bibliography_manager/bibliography_manager.py'
CLASS = '_StringsDialog'

# 守卫链路上的方法：替身全部按源码原样装载。
GUARDED_METHODS = ('_mark_dirty', '_sync_can_close', '_on_close_requested',
                   '_on_close_attempt', '_on_discard_response',
                   '_on_search_stop', 'refresh_from_store')

gtk_ready = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, GLib, Gtk

    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()


def parse_class():
    tree = ast.parse((REPO / SOURCE).read_text(encoding='utf-8'))
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == CLASS)


def load_method(name, namespace):
    '''单独编译 `_StringsDialog.name`，避免为了取方法 import 整个 GTK 模块。'''
    fn = next(node for node in parse_class().body
              if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(REPO / SOURCE), 'exec'),
         namespace)
    return namespace[name]


class _DialogDouble:
    '''复刻 Adw.Dialog 的 can-close / close-attempt 行为的最小替身。'''

    def __init__(self):
        self._dirty = False
        self._allow_close = False
        self._discard_dialog_open = False
        self.can_close = True
        self.is_closed = False
        self.close_attempt_handlers = []
        self.save_button = mock.Mock()
        self.rebuilds = 0
        self._items = []
        self._original_names = []
        self.parent = types.SimpleNamespace(store=None, loaded_text='',
                                            main_window=None)

    def set_can_close(self, value):
        self.can_close = value

    def connect(self, signal, handler):
        assert signal == 'close-attempt', signal
        self.close_attempt_handlers.append(handler)

    def close(self):
        # libadwaita：can-close=False 时 close() 不关弹窗，只发 close-attempt。
        if not self.can_close:
            for handler in self.close_attempt_handlers:
                handler(self)
            return
        self.is_closed = True

    def _rebuild_rows(self, *args):
        self.rebuilds += 1


class StringsDialogCloseGuardTest(unittest.TestCase):

    def setUp(self):
        # 每个用例一套独立的 Adw mock，便于断言确认框只弹一次。
        self.adw = mock.Mock()
        namespace = {'Adw': self.adw, 'Gtk': mock.Mock(), 'Gdk': mock.Mock(),
                     'BibTeXEntryStore': mock.Mock(), '_': lambda value: value}
        self.dialog = _DialogDouble()
        for name in GUARDED_METHODS:
            setattr(self.dialog, name,
                    types.MethodType(load_method(name, namespace), self.dialog))
        # 替身先自接守卫；真正的 _build_view 接线由 StringsDialogWiringTest 静态核对。
        self.dialog.close_attempt_handlers = [self.dialog._on_close_attempt]

    def alerts(self):
        return self.adw.AlertDialog.call_args_list

    def respond(self, response):
        '''走真实信号路径：确认框回调由 connect('response') 注册。'''
        alert = self.adw.AlertDialog.return_value
        self.assertEqual(alert.connect.call_args[0][0], 'response')
        alert.connect.call_args[0][1](alert, response)

    def test_editing_locks_can_close(self):
        self.dialog._mark_dirty()
        self.assertFalse(self.dialog.can_close)
        self.dialog.save_button.set_sensitive.assert_called_once_with(True)

    def test_clean_dialog_closes_without_confirmation(self):
        self.dialog._on_close_requested(None)
        self.assertTrue(self.dialog.is_closed)
        self.adw.AlertDialog.assert_not_called()

    def test_close_button_with_unsaved_edits_asks_first(self):
        self.dialog._mark_dirty()
        self.dialog._on_close_requested(None)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(len(self.alerts()), 1)

    def test_search_box_escape_uses_the_same_guard(self):
        '''stop-search 只调 close()，靠 can-close 才没绕过确认。'''
        self.dialog._mark_dirty()
        self.dialog._on_search_stop(None)
        self.assertFalse(self.dialog.is_closed)
        self.assertEqual(len(self.alerts()), 1)

    def test_confirmation_marks_discard_destructive_and_defaults_to_cancel(self):
        self.dialog._mark_dirty()
        self.dialog._on_close_attempt(self.dialog)
        alert = self.adw.AlertDialog.return_value
        alert.set_response_appearance.assert_called_once_with(
            'discard', self.adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response.assert_called_once_with('cancel')
        alert.set_close_response.assert_called_once_with('cancel')

    def test_discard_response_closes_the_dialog(self):
        self.dialog._mark_dirty()
        self.dialog._on_close_requested(None)
        self.respond('discard')
        self.assertTrue(self.dialog._allow_close)
        self.assertTrue(self.dialog.can_close)
        self.assertTrue(self.dialog.is_closed)

    def test_cancel_response_keeps_the_dialog_open_and_relocked(self):
        self.dialog._mark_dirty()
        self.dialog._on_close_requested(None)
        self.respond('cancel')
        self.assertFalse(self.dialog.is_closed)
        self.assertFalse(self.dialog.can_close)
        self.assertFalse(self.dialog._discard_dialog_open)
        # 取消后再按 Esc 要重新问一次，而不是因为弹过就直接放行。
        self.dialog._on_close_requested(None)
        self.assertEqual(len(self.alerts()), 2)
        self.assertFalse(self.dialog.is_closed)

    def test_repeated_close_attempts_do_not_stack_confirmations(self):
        self.dialog._mark_dirty()
        self.dialog._on_close_requested(None)
        self.dialog._on_close_attempt(self.dialog)
        self.assertEqual(len(self.alerts()), 1)

    def test_saved_macros_unlock_can_close_again(self):
        '''保存成功走 refresh_from_store：弹窗留在原地，但可以直接关闭。'''
        self.dialog._mark_dirty()
        self.assertFalse(self.dialog.can_close)
        self.dialog.refresh_from_store()
        self.assertFalse(self.dialog._dirty)
        self.assertTrue(self.dialog.can_close)
        self.dialog.save_button.set_sensitive.assert_called_with(False)
        self.assertEqual(self.dialog.rebuilds, 1)


class StringsDialogWiringTest(unittest.TestCase):
    '''守卫必须真的接在弹窗上，否则替身只是在测自己写的语义。'''

    def setUp(self):
        self.methods = {node.name: node for node in parse_class().body
                        if isinstance(node, ast.FunctionDef)}

    def attribute_names(self, node):
        return [child.attr for child in ast.walk(node)
                if isinstance(child, ast.Attribute)]

    def called_attribute_names(self, node):
        return [child.func.attr for child in ast.walk(node)
                if isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)]

    def test_build_view_connects_the_guard(self):
        build = self.methods['_build_view']
        self.assertIn('close-attempt',
                      [child.value for child in ast.walk(build)
                       if isinstance(child, ast.Constant)])
        self.assertIn('_on_close_attempt', self.attribute_names(build))
        self.assertIn('set_can_close', self.called_attribute_names(build))

    def test_no_close_entry_checks_dirty_itself(self):
        '''脏判断只留在守卫里：各入口一律 close()，避免再次分叉。'''
        for name in ('_on_close_requested', '_on_search_stop'):
            self.assertIn('close', self.called_attribute_names(self.methods[name]), name)
            self.assertNotIn('_dirty', self.attribute_names(self.methods[name]), name)

    def test_every_dirty_transition_syncs_can_close(self):
        for name, method in self.methods.items():
            if name == '__init__':
                # 构造期还没 close-attempt 可发，can-close 由随后的
                # refresh_from_store() 同步。
                continue
            for index, statement in enumerate(method.body):
                if not isinstance(statement, ast.Assign):
                    continue
                if not any(isinstance(target, ast.Attribute)
                           and target.attr == '_dirty'
                           for target in statement.targets):
                    continue
                tail = method.body[index + 1:]
                self.assertTrue(
                    any('_sync_can_close' in self.called_attribute_names(node)
                        for node in tail),
                    '{0} 改了 _dirty 却没同步 can-close'.format(name))


def _pump(iterations=300):
    for _ in range(iterations):
        GLib.MainContext.default().iteration(False)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class StringsDialogRealCloseTest(unittest.TestCase):
    '''真实 _StringsDialog：确认 can-close/close-attempt 在 libadwaita 上确实生效。'''

    def setUp(self):
        from setzer.dialogs.bibliography_manager.bibliography_manager import (
            BibliographyManagerDialog, _StringsDialog)
        self.window = Adw.Window()
        self.manager = BibliographyManagerDialog(self.window, None)
        self.manager.main_window = self.window
        self.window.present()
        self.manager.present(self.window)
        self.dialog = _StringsDialog(self.manager)
        self.events = []
        self.dialog.connect('close-attempt', lambda _d: self.events.append('attempt'))
        self.dialog.connect('closed', lambda _d: self.events.append('closed'))

    def tearDown(self):
        self.dialog.force_close()
        self.manager.force_close()
        self.window.destroy()
        _pump(20)

    def confirm_alerts(self):
        return [d for d in self.window.get_dialogs() if isinstance(d, Adw.AlertDialog)]

    def test_dirty_close_asks_instead_of_closing(self):
        self.assertTrue(self.dialog.get_can_close())
        self.dialog._mark_dirty()
        self.assertFalse(self.dialog.get_can_close())

        self.dialog.close()
        _pump()
        self.assertEqual(self.events, ['attempt'])
        self.assertEqual(len(self.confirm_alerts()), 1)

        self.confirm_alerts()[-1].emit('response', 'discard')
        _pump()
        self.assertEqual(self.events, ['attempt', 'closed'])

    def test_cancel_keeps_the_dialog_locked_and_reprompts(self):
        self.dialog._mark_dirty()
        self.dialog._on_search_stop(None)
        _pump()
        self.assertEqual(self.events, ['attempt'])
        # 确认框自身的 Esc 走 close_response = cancel
        self.confirm_alerts()[-1].close()
        _pump()
        self.assertEqual(self.events, ['attempt'])
        self.assertFalse(self.dialog.get_can_close())

        self.dialog._on_search_stop(None)
        _pump()
        self.assertEqual(self.events, ['attempt', 'attempt'])

    def test_clean_dialog_closes_without_a_prompt(self):
        self.dialog._mark_dirty()
        self.dialog.refresh_from_store()
        self.assertTrue(self.dialog.get_can_close())
        self.dialog.close()
        _pump()
        self.assertEqual(self.events, ['closed'])


if __name__ == '__main__':
    unittest.main()
