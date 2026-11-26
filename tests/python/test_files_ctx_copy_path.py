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

'''Files 侧栏右键菜单「复制路径 / 复制相对路径」的契约测试。

方法体经 AST 提取后 exec（与 test_ai_agent_disabled_entries 同模式），
用假的 Gio.Menu / MenuItem / Gdk 替身断言菜单结构与剪贴板写入，
避免构造完整 GTK 视图。
'''

import ast
import os
import unittest
from types import SimpleNamespace

import setzer.helpers.path as path_helpers

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FILES_VIEW_SRC = os.path.join(
    REPO, 'setzer', 'workspace', 'sidebar', 'document_structure_page', 'files_viewgtk.py')


# ---- 假的 Gio / GLib / Gdk ----

class FakeMenuItem:

    def __init__(self, label, action):
        self.label = label
        self.action = action
        self.attributes = dict()

    @classmethod
    def new(cls, label, action):
        return cls(label, action)

    def set_attribute_value(self, name, value):
        self.attributes[name] = value


class FakeMenu:

    def __init__(self):
        self.items = list()
        self.sections = list()

    def append_item(self, item):
        self.items.append(item)

    def append_section(self, label, section):
        self.sections.append(section)


class FakeVariant:

    def __init__(self, value, payload=None):
        self.value = payload if payload is not None else value


FakeGio = SimpleNamespace(Menu=FakeMenu, MenuItem=FakeMenuItem)
FakeGLib = SimpleNamespace(Variant=FakeVariant)


class FakeClipboard:

    def __init__(self):
        self.text = None

    def set(self, text):
        self.text = text


class FakeDisplay:

    def __init__(self, clipboard):
        self.clipboard = clipboard

    def get_clipboard(self):
        return self.clipboard


def _load_method(name, extra_ns=None):
    with open(FILES_VIEW_SRC, encoding='utf-8') as file_object:
        tree = ast.parse(file_object.read())
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef) and node.name == 'FilesSectionView')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == name)
    ns = {'_': lambda s: s, 'os': os, 'path_helpers': path_helpers}
    ns.update(extra_ns or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]), FILES_VIEW_SRC, 'exec'), ns)
    return ns[name]


def _labels(section):
    return [item.label for item in section.items]


class BuildMenuModelTest(unittest.TestCase):

    def setUp(self):
        self.build = _load_method('_build_menu_model', {'Gio': FakeGio, 'GLib': FakeGLib})
        self.view = SimpleNamespace()
        self.menu = self.build(self.view)

    def test_copy_entries_are_in_the_first_section(self):
        file_section = self.menu.sections[0]
        self.assertEqual(_labels(file_section), [
            'Copy Path', 'Copy Relative Path', 'Open Containing Folder', 'Open Terminal'])

    def test_copy_entries_use_file_context_actions(self):
        actions = [item.action for item in self.menu.sections[0].items]
        self.assertEqual(actions, [
            'win.file-ctx-copy-path',
            'win.file-ctx-copy-relative-path',
            'win.file-ctx-open-folder',
            'win.file-ctx-open-terminal'])

    def test_copy_entries_hide_themselves_when_disabled(self):
        # 未命名文档（filename 为 None）时 action 被禁用，条目应整条隐藏，
        # 而不是留一行灰掉的「复制路径」。
        for item in self.menu.sections[0].items:
            self.assertEqual(item.attributes['hidden-when'].value, 'action-disabled')


class CopyRelativePathTest(unittest.TestCase):

    def _run(self, ctx_filename, main_filename):
        copy = _load_method('_copy_relative_path_to_clipboard', {
            'Gdk': SimpleNamespace(Display=SimpleNamespace(
                get_default=lambda: self.display)),
        })
        data_provider = SimpleNamespace(
            get_files_main=lambda: {'filename': main_filename, 'document': None})
        view = SimpleNamespace(model=SimpleNamespace(data_provider=data_provider))
        copy(view, ctx_filename)
        return self.clipboard.text

    def setUp(self):
        self.clipboard = FakeClipboard()
        self.display = FakeDisplay(self.clipboard)

    def test_relative_to_main_document_directory(self):
        text = self._run('/tmp/proj/chapters/intro.tex', '/tmp/proj/main.tex')
        self.assertEqual(text, os.path.join('chapters', 'intro.tex'))

    def test_include_and_bib_entries_share_the_main_document_base(self):
        text = self._run('/tmp/proj/refs.bib', '/tmp/proj/chapters/main.tex')
        self.assertEqual(text, os.path.join(os.pardir, 'refs.bib'))

    def test_unnamed_main_document_falls_back_to_absolute_path(self):
        text = self._run('/tmp/proj/refs.bib', None)
        self.assertEqual(text, '/tmp/proj/refs.bib')

    def test_unnamed_entry_writes_nothing(self):
        text = self._run(None, '/tmp/proj/main.tex')
        self.assertIsNone(text)


class CopyPathTest(unittest.TestCase):

    def setUp(self):
        self.clipboard = FakeClipboard()
        display = FakeDisplay(self.clipboard)
        self.copy = _load_method('_copy_path_to_clipboard', {
            'Gdk': SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display)),
        })

    def test_absolute_path_is_copied_verbatim(self):
        self.copy(SimpleNamespace(), '/tmp/proj/main.tex')
        self.assertEqual(self.clipboard.text, '/tmp/proj/main.tex')

    def test_unnamed_entry_writes_nothing(self):
        self.copy(SimpleNamespace(), None)
        self.assertIsNone(self.clipboard.text)


class UpdateCtxActionsTest(unittest.TestCase):

    def _run(self, ctx_item):
        states = dict()

        class FakeAction:

            def set_enabled(self, enabled):
                self.enabled = enabled

        actions = {name: FakeAction() for name in (
            'file-ctx-copy-path', 'file-ctx-copy-relative-path',
            'file-ctx-open-folder', 'file-ctx-open-terminal',
            'file-ctx-save-as', 'file-ctx-close',
            'file-ctx-set-root', 'file-ctx-unset-root')}
        main_window = SimpleNamespace(
            lookup_action=lambda name: actions.get(name))

        update = _load_method('_update_ctx_actions', {
            'ServiceLocator': SimpleNamespace(get_main_window=lambda: main_window),
        })
        workspace = SimpleNamespace(get_document_by_filename=lambda f: None,
                                    get_root_document=lambda: None)
        view = SimpleNamespace(
            _ctx_item=ctx_item,
            _ctx_filename=lambda: None if ctx_item is None else ctx_item[1]['filename'],
            _ctx_document=lambda: None,
            model=SimpleNamespace(data_provider=SimpleNamespace(workspace=workspace)),
        )
        update(view)
        for name, action in actions.items():
            states[name] = getattr(action, 'enabled', None)
        return states

    def test_entries_enabled_for_a_named_file(self):
        states = self._run(('include', {'filename': '/tmp/proj/a.tex', 'document': None}))
        self.assertTrue(states['file-ctx-copy-path'])
        self.assertTrue(states['file-ctx-copy-relative-path'])
        self.assertTrue(states['file-ctx-open-terminal'])

    def test_entries_disabled_for_an_unnamed_main_document(self):
        states = self._run(('main', {'filename': None, 'document': None}))
        self.assertFalse(states['file-ctx-copy-path'])
        self.assertFalse(states['file-ctx-copy-relative-path'])
        self.assertFalse(states['file-ctx-open-terminal'])

    def test_entries_disabled_when_no_row_is_targeted(self):
        states = self._run(None)
        self.assertFalse(states['file-ctx-copy-path'])
        self.assertFalse(states['file-ctx-copy-relative-path'])
        self.assertFalse(states['file-ctx-open-terminal'])


if __name__ == '__main__':
    unittest.main()
