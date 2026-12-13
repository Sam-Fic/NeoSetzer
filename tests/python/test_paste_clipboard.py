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

'''Ctrl+V 粘贴的文本优先契约：剪贴板含文本时走原生粘贴、不被图片探测劫持，
纯图片仍走纹理探测弹插入图片对话框；多光标时文本改由 handle_insert 逐光标插入。

方法体经 AST 从 setzer/workspace/actions/actions.py 的 ``Actions`` 类提取后 exec
（与 test_files_ctx_copy_path 同模式），用假的 clipboard / source_view / Gdk 替身断言
分支，避免构造完整 GTK 视图。
'''

import ast
import os
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ACTIONS_SRC = os.path.join(REPO, 'setzer', 'workspace', 'actions', 'actions.py')


class FakeFormats:

    def __init__(self, mime_types):
        self._mime_types = mime_types

    def get_mime_types(self):
        return self._mime_types


class FakeClipboard:

    def __init__(self, formats=None, raises=False, text='pasted', text_raises=False):
        self.formats = formats
        self.raises = raises
        self.read_value_async_calls = []
        self.read_text_async_calls = []
        self.text = text
        self.text_raises = text_raises

    def get_formats(self):
        if self.raises:
            raise RuntimeError('clipboard owner unresponsive')
        return self.formats

    def read_value_async(self, gtype, priority, cancellable, callback, user_data):
        self.read_value_async_calls.append((gtype, callback, user_data))

    def read_text_async(self, cancellable, callback, user_data):
        self.read_text_async_calls.append((callback, user_data))

    def read_text_finish(self, result):
        if self.text_raises:
            raise RuntimeError('clipboard owner unresponsive')
        return self.text


class FakeSourceView:

    def __init__(self, clipboard):
        self.clipboard = clipboard
        self.emitted = []

    def get_clipboard(self):
        return self.clipboard

    def emit(self, signal):
        self.emitted.append(signal)


def _load_actions_class(opened):
    '''从源码提取 paste 相关方法，返回一个可实例化的类。

    注入 DialogLocator 桩：插入图片对话框调用记录进 ``opened``。
    '''
    with open(ACTIONS_SRC, encoding='utf-8') as file_object:
        tree = ast.parse(file_object.read())
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef) and node.name == 'Actions')
    wanted = {'paste', '_clipboard_has_text', '_paste_clipboard_read',
              '_on_multicursor_paste_text', '_multicursor_multiedit',
              '_active_multicursor', '_mc_enabled', '_get_active_multicursor'}
    nodes = [fn for fn in cls.body
             if isinstance(fn, ast.FunctionDef) and fn.name in wanted]
    assert {fn.name for fn in nodes} == wanted, 'missing paste-related methods'
    dialog = SimpleNamespace(open=lambda doc, texture=None: opened.append((doc, texture)))
    ns = {
        'Gdk': SimpleNamespace(Texture='TEXTURE_GTYPE'),
        'GLib': SimpleNamespace(PRIORITY_DEFAULT=0),
        'DialogLocator': SimpleNamespace(get_dialog=lambda name: dialog),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), ACTIONS_SRC, 'exec'), ns)
    return type('Actions', (), {fn.name: ns[fn.name] for fn in nodes})


class FakeMultiCursor:

    def __init__(self, multiple=True, column=False, inserted=None):
        self.multiple = multiple
        self.column = column
        self.inserted = [] if inserted is None else inserted

    def has_multiple_cursors(self):
        return self.multiple

    def is_column_mode(self):
        return self.column

    def handle_insert(self, text):
        self.inserted.append(text)
        return True


def _make_controller(actions_cls, clipboard, document_exists=True, multicursor=None,
                     prefs=None):
    source_view = FakeSourceView(clipboard)
    document = SimpleNamespace(source_view=source_view, multicursor=multicursor,
                               closed_groups=[])
    document._close_undo_group = lambda: document.closed_groups.append('close')
    controller = actions_cls()
    values = {'multicursor_enabled': True, 'multicursor_multiedit': True}
    values.update(prefs or {})
    controller.settings = SimpleNamespace(
        get_value=lambda section, key: values.get(key, False))
    controller.workspace = SimpleNamespace(
        get_active_document=lambda: document if document_exists else None)
    return controller, source_view, document


class ClipboardHasTextTest(unittest.TestCase):

    def setUp(self):
        self.actions_cls = _load_actions_class([])
        self.has_text = self.actions_cls._clipboard_has_text

    def test_plain_text_format(self):
        self.assertTrue(self.has_text(None, FakeClipboard(FakeFormats(['text/plain']))))

    def test_text_with_charset_and_html(self):
        self.assertTrue(self.has_text(
            None, FakeClipboard(FakeFormats(['text/html', 'text/plain;charset=utf-8']))))

    def test_legacy_x11_atoms(self):
        for atom in ('UTF8_STRING', 'STRING', 'TEXT'):
            self.assertTrue(self.has_text(None, FakeClipboard(FakeFormats([atom]))), atom)

    def test_image_only_is_not_text(self):
        self.assertFalse(self.has_text(None, FakeClipboard(FakeFormats(['image/png']))))

    def test_none_formats_is_not_text(self):
        self.assertFalse(self.has_text(None, FakeClipboard(None)))

    def test_raising_clipboard_is_not_text(self):
        self.assertFalse(self.has_text(None, FakeClipboard(raises=True)))


class PasteTextPriorityTest(unittest.TestCase):

    def setUp(self):
        self.actions_cls = _load_actions_class([])

    def test_text_pasted_without_touching_texture_probe(self):
        # 图文混合 → 文本优先：走原生粘贴，不做纹理探测
        clipboard = FakeClipboard(FakeFormats(['text/plain', 'image/png']))
        controller, source_view, _document = _make_controller(self.actions_cls, clipboard)
        controller.paste()
        self.assertEqual(source_view.emitted, ['paste-clipboard'])
        self.assertEqual(clipboard.read_value_async_calls, [])

    def test_image_only_falls_back_to_texture_probe(self):
        clipboard = FakeClipboard(FakeFormats(['image/png']))
        controller, source_view, document = _make_controller(self.actions_cls, clipboard)
        controller.paste()
        self.assertEqual(source_view.emitted, [])
        self.assertEqual(len(clipboard.read_value_async_calls), 1)
        gtype, callback, user_data = clipboard.read_value_async_calls[0]
        self.assertEqual(gtype, 'TEXTURE_GTYPE')
        self.assertEqual(callback, controller._paste_clipboard_read)
        self.assertIs(user_data, document)

    def test_unreadable_formats_falls_back_to_texture_probe(self):
        clipboard = FakeClipboard(None)
        controller, source_view, _document = _make_controller(self.actions_cls, clipboard)
        controller.paste()
        self.assertEqual(len(clipboard.read_value_async_calls), 1)

    def test_no_active_document_does_nothing(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard, document_exists=False)
        controller.paste()
        self.assertEqual(source_view.emitted, [])
        self.assertEqual(clipboard.read_value_async_calls, [])


class PasteClipboardReadCallbackTest(unittest.TestCase):

    def setUp(self):
        self.opened = []
        self.actions_cls = _load_actions_class(self.opened)
        self.controller = self.actions_cls()

    def test_texture_opens_insert_image_dialog(self):
        clipboard = SimpleNamespace(read_value_finish=lambda result: 'TEXTURE')
        document = SimpleNamespace(source_view=FakeSourceView(None))
        self.controller._paste_clipboard_read(clipboard, 'result', document)
        self.assertEqual(self.opened, [(document, 'TEXTURE')])
        self.assertEqual(document.source_view.emitted, [])

    def test_missing_texture_pastes_text(self):
        clipboard = SimpleNamespace(read_value_finish=lambda result: None)
        document = SimpleNamespace(source_view=FakeSourceView(None))
        self.controller._paste_clipboard_read(clipboard, 'result', document)
        self.assertEqual(self.opened, [])
        self.assertEqual(document.source_view.emitted, ['paste-clipboard'])

    def test_raising_finish_pastes_text(self):
        def boom(result):
            raise RuntimeError('no texture')
        clipboard = SimpleNamespace(read_value_finish=boom)
        document = SimpleNamespace(source_view=FakeSourceView(None))
        self.controller._paste_clipboard_read(clipboard, 'result', document)
        self.assertEqual(self.opened, [])
        self.assertEqual(document.source_view.emitted, ['paste-clipboard'])


class MultiCursorPasteTest(unittest.TestCase):
    '''多光标时 Ctrl+V 必须逐光标插入。

    ``emit('paste-clipboard')`` 交给 GtkTextView，而它只认主 caret：多光标下
    走那条路等于只在第一个光标处粘贴。因此含文本的剪贴板要自己异步读回来，
    再交给 MultiCursor.handle_insert。
    '''

    def setUp(self):
        self.actions_cls = _load_actions_class([])

    def test_text_is_read_async_instead_of_native_paste(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard, multicursor=FakeMultiCursor())
        controller.paste()
        self.assertEqual(len(clipboard.read_text_async_calls), 1)
        self.assertEqual(source_view.emitted, [])

    def test_callback_inserts_the_text_at_every_cursor(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']), text='snippet')
        mc = FakeMultiCursor()
        controller, _source_view, document = _make_controller(
            self.actions_cls, clipboard, multicursor=mc)
        controller.paste()
        callback, user_data = clipboard.read_text_async_calls[0]
        self.assertIs(user_data, document)
        callback(clipboard, 'result', user_data)
        self.assertEqual(mc.inserted, ['snippet'])
        self.assertEqual(document.closed_groups, ['close'])

    def test_single_caret_still_uses_the_native_paste(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard)
        controller.paste()
        self.assertEqual(source_view.emitted, ['paste-clipboard'])
        self.assertEqual(clipboard.read_text_async_calls, [])

    def test_multiedit_switch_keeps_the_native_paste(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard, multicursor=FakeMultiCursor(),
            prefs={'multicursor_multiedit': False})
        controller.paste()
        self.assertEqual(source_view.emitted, ['paste-clipboard'])
        self.assertEqual(clipboard.read_text_async_calls, [])

    def test_image_only_clipboard_under_multicursor_still_probes_texture(self):
        clipboard = FakeClipboard(FakeFormats(['image/png']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard, multicursor=FakeMultiCursor())
        controller.paste()
        self.assertEqual(clipboard.read_text_async_calls, [])
        self.assertEqual(len(clipboard.read_value_async_calls), 1)
        self.assertEqual(source_view.emitted, [])

    def test_callback_falls_back_when_cursors_were_cleared(self):
        '''异步读取期间用户按了 Esc：别让这次粘贴静默消失。'''
        clipboard = FakeClipboard(FakeFormats(['text/plain']), text='snippet')
        mc = FakeMultiCursor(multiple=False, column=False)
        controller, source_view, document = _make_controller(
            self.actions_cls, clipboard, multicursor=mc)
        controller._on_multicursor_paste_text(clipboard, 'result', document)
        self.assertEqual(mc.inserted, [])
        self.assertEqual(source_view.emitted, ['paste-clipboard'])

    def test_callback_skips_a_closed_document(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']), text='snippet')
        mc = FakeMultiCursor()
        controller, _source_view, document = _make_controller(
            self.actions_cls, clipboard, multicursor=mc)
        document._is_shutdown = True
        controller._on_multicursor_paste_text(clipboard, 'result', document)
        self.assertEqual(mc.inserted, [])

    def test_callback_swallows_an_unreadable_clipboard(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']), text_raises=True)
        mc = FakeMultiCursor()
        controller, source_view, document = _make_controller(
            self.actions_cls, clipboard, multicursor=mc)
        controller._on_multicursor_paste_text(clipboard, 'result', document)
        self.assertEqual(mc.inserted, [])
        self.assertEqual(source_view.emitted, [])

    def test_no_active_document_does_not_touch_multicursor_helpers(self):
        clipboard = FakeClipboard(FakeFormats(['text/plain']))
        controller, source_view, _document = _make_controller(
            self.actions_cls, clipboard, document_exists=False,
            multicursor=FakeMultiCursor())
        controller.paste()
        self.assertEqual(clipboard.read_text_async_calls, [])
        self.assertEqual(source_view.emitted, [])


if __name__ == '__main__':
    unittest.main()
