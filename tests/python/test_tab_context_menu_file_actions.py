#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''标签条右键菜单文件路径动作的契约测试（无 gi / 无显示环境可跑）。

方法体经 AST 提取后 exec（与 test_files_ctx_copy_path / test_tab_pin 同模式），
用假的 Gio.Menu / GLib / Gdk 替身断言菜单结构、setup-menu 启停与剪贴板写入。
'''

import ast
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from setzer.helpers import path as path_helpers

REPO = Path(__file__).resolve().parents[2]
MENU_SRC = REPO / 'setzer' / 'workspace' / 'tab_context_menu.py'
ACTIONS_SRC = REPO / 'setzer' / 'workspace' / 'actions' / 'actions.py'

FILE_ACTIONS = (
    'tab-copy-path', 'tab-copy-relative-path',
    'tab-open-folder', 'tab-open-terminal',
)


def _load_methods(source_path, class_name, names, extra_ns):
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('methods missing in {}: {}'.format(class_name, missing))
    ns = {'_': lambda s: s, 'os': os, 'path_helpers': path_helpers}
    ns.update(extra_ns)
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])),
                 str(source_path), 'exec'), ns)
    return {name: ns[name] for name in names}


# ---- 假的 Gio / GLib / Gdk ----

class FakeVariant:

    def __init__(self, value):
        self.value = value

    @classmethod
    def new_string(cls, value):
        return cls(value)

    @classmethod
    def new_boolean(cls, value):
        return cls(value)


class FakeMenuItem:

    def __init__(self, label, action):
        self.label = label
        self.action = action
        self.attributes = {}

    @classmethod
    def new(cls, label, action):
        return cls(label, action)

    def set_attribute_value(self, name, value):
        self.attributes[name] = value.value


class FakeMenu:

    def __init__(self):
        self.items = []
        self.sections = []

    def append_item(self, item):
        self.items.append(item)

    def append_section(self, label, section):
        self.sections.append(section)


class FakeTabView:

    def __init__(self):
        self.handlers = {}
        self.menu_model = None

    def connect(self, signal, callback):
        self.handlers[signal] = callback

    def set_menu_model(self, model):
        self.menu_model = model


class FakeAction:

    def __init__(self):
        self.enabled = None
        self.state = None

    def set_enabled(self, enabled):
        self.enabled = enabled

    def set_state(self, state):
        self.state = state


class FakeClipboard:

    def __init__(self):
        self.text = None

    def set(self, text):
        self.text = text


def _make_document(filename):
    document = Mock()
    document.get_filename.return_value = filename
    document.get_dirname.return_value = os.path.dirname(filename) if filename else None
    return document


def _build_menu(target_doc=None, active_doc=None, pinned=False):
    tab_view = FakeTabView()
    actions_map = {name: FakeAction() for name in (
        'pin-tab', 'close-tab', 'close-others') + FILE_ACTIONS}
    workspace = SimpleNamespace(
        presenter=SimpleNamespace(_page_to_doc={'page-a': target_doc}),
        is_document_pinned=lambda doc: pinned,
        actions=SimpleNamespace(actions=actions_map, update_actions=Mock()),
    )
    methods = _load_methods(
        MENU_SRC, 'TabContextMenu',
        ('__init__', 'get_target_document', 'on_setup_menu'),
        {
            'Gio': SimpleNamespace(Menu=FakeMenu, MenuItem=FakeMenuItem),
            'GLib': SimpleNamespace(Variant=FakeVariant),
            'ServiceLocator': SimpleNamespace(
                get_main_window=lambda: SimpleNamespace(document_stack=tab_view)),
        })
    menu = SimpleNamespace(workspace=workspace)
    menu.get_target_document = lambda: methods['get_target_document'](menu)
    menu.on_setup_menu = (
        lambda tab_view, page: methods['on_setup_menu'](menu, tab_view, page))
    methods['__init__'](menu, workspace)
    return menu, tab_view, workspace, actions_map, methods


def _action_harness(target_doc, active_doc=None, root_doc=None, per_doc_root=None):
    clipboard = FakeClipboard()
    display = SimpleNamespace(get_clipboard=lambda: clipboard)
    opened_uris = []

    def fake_uri_to(filename):
        return 'file://' + filename

    extra_ns = {
        'Gdk': SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display)),
        'GLib': SimpleNamespace(filename_to_uri=fake_uri_to),
        'uri_launcher': SimpleNamespace(
            open_uri=lambda uri, parent=None: opened_uris.append((uri, parent))),
        'toast': SimpleNamespace(show=lambda *a, **k: None),
    }
    names = (
        '_pin_or_close_target_document', 'tab_copy_path', 'tab_copy_relative_path',
        'tab_open_containing_folder', 'tab_open_terminal',
        '_open_folder_for_filename', '_open_terminal_for_filename',
    )
    methods = _load_methods(ACTIONS_SRC, 'Actions', names, extra_ns)
    tab_menu = SimpleNamespace(get_target_document=lambda: target_doc)
    workspace = SimpleNamespace(
        tab_context_menu=tab_menu,
        get_active_document=lambda: active_doc,
        root_document=root_doc,
        get_root_for_document=lambda doc: per_doc_root or root_doc,
    )
    sentinel = SimpleNamespace(
        workspace=workspace,
        main_window=object(),
        settings=SimpleNamespace(get_value=lambda *a: None),
    )
    sentinel._pin_or_close_target_document = (
        lambda: methods['_pin_or_close_target_document'](sentinel))
    for name in ('_open_folder_for_filename', '_open_terminal_for_filename'):
        setattr(sentinel, name, lambda filename, n=name: methods[n](sentinel, filename))
    return sentinel, methods, clipboard, opened_uris


class TabMenuModelTests(unittest.TestCase):

    def test_file_section_sits_between_pin_and_close_sections(self):
        _menu, _tv, _ws, _actions, _m = _build_menu(_make_document('/tmp/a.tex'))
        _menu2, tab_view, _ws2, _a2, _m2 = _build_menu(_make_document('/tmp/a.tex'))
        labels = [[item.label for item in section.items]
                  for section in tab_view.menu_model.sections]
        self.assertEqual(labels, [
            ['Pin Tab', 'Close Tab'],
            ['Copy Path', 'Copy Relative Path',
             'Open Containing Folder', 'Open Terminal'],
            ['Close Others'],
        ])

    def test_file_items_use_win_actions_and_hide_when_disabled(self):
        _menu, tab_view, _ws, _actions, _m = _build_menu(_make_document('/tmp/a.tex'))
        file_section = tab_view.menu_model.sections[1]
        self.assertEqual([item.action for item in file_section.items], [
            'win.tab-copy-path', 'win.tab-copy-relative-path',
            'win.tab-open-folder', 'win.tab-open-terminal',
        ])
        for item in file_section.items:
            self.assertEqual(item.attributes.get('hidden-when'), 'action-disabled')


class TabMenuSetupMenuTests(unittest.TestCase):

    def test_named_target_enables_file_actions(self):
        doc = _make_document('/tmp/proj/chapters/intro.tex')
        menu, _tv, ws, actions_map, methods = _build_menu(doc)
        methods['on_setup_menu'](menu, SimpleNamespace(), 'page-a')
        self.assertIs(menu.get_target_document(), doc)
        for name in FILE_ACTIONS:
            self.assertTrue(actions_map[name].enabled, name)

    def test_untitled_target_disables_file_actions(self):
        doc = _make_document(None)
        menu, _tv, ws, actions_map, methods = _build_menu(doc)
        methods['on_setup_menu'](menu, SimpleNamespace(), 'page-a')
        self.assertIs(menu.get_target_document(), doc)
        for name in FILE_ACTIONS:
            self.assertFalse(actions_map[name].enabled, name)

    def test_setup_menu_reset_clears_target_and_restores_actions(self):
        doc = _make_document(None)
        menu, _tv, ws, actions_map, methods = _build_menu(doc)
        methods['on_setup_menu'](menu, SimpleNamespace(), 'page-a')
        methods['on_setup_menu'](menu, SimpleNamespace(), None)
        self.assertIsNone(menu.get_target_document())
        ws.actions.update_actions.assert_called_once()


class TabCopyPathTests(unittest.TestCase):

    def test_copy_path_copies_target_absolute_path_not_active(self):
        target = _make_document('/tmp/proj/target.tex')
        active = _make_document('/tmp/proj/active.tex')
        sentinel, m, clipboard, _uris = _action_harness(target, active, target)
        m['tab_copy_path'](sentinel)
        self.assertEqual(clipboard.text, '/tmp/proj/target.tex')

    def test_copy_path_falls_back_to_active_when_menu_closed(self):
        active = _make_document('/tmp/proj/active.tex')
        sentinel, m, clipboard, _uris = _action_harness(None, active, active)
        m['tab_copy_path'](sentinel)
        self.assertEqual(clipboard.text, '/tmp/proj/active.tex')

    def test_copy_path_untitled_is_noop(self):
        untitled = _make_document(None)
        sentinel, m, clipboard, _uris = _action_harness(untitled, untitled, untitled)
        m['tab_copy_path'](sentinel)
        self.assertIsNone(clipboard.text)


class TabCopyRelativePathTests(unittest.TestCase):

    def test_relative_to_root_document_directory(self):
        root_doc = _make_document('/tmp/proj/main.tex')
        target = _make_document('/tmp/proj/chapters/intro.tex')
        sentinel, m, clipboard, _uris = _action_harness(target, root_doc, root_doc)
        m['tab_copy_relative_path'](sentinel)
        self.assertEqual(clipboard.text, os.path.join('chapters', 'intro.tex'))

    def test_per_document_root_wins_over_workspace_root(self):
        root_doc = _make_document('/tmp/proj/main.tex')
        sub_root = _make_document('/tmp/proj/sub/main.tex')
        target = _make_document('/tmp/proj/sub/sec/intro.tex')
        sentinel, m, clipboard, _uris = _action_harness(
            target, root_doc, root_doc, per_doc_root=sub_root)
        m['tab_copy_relative_path'](sentinel)
        self.assertEqual(clipboard.text, os.path.join('sec', 'intro.tex'))

    def test_untitled_root_falls_back_to_document_dir(self):
        untitled_root = _make_document(None)
        target = _make_document('/tmp/proj/refs.bib')
        sentinel, m, clipboard, _uris = _action_harness(
            target, target, untitled_root)
        m['tab_copy_relative_path'](sentinel)
        # 与文档切换器一致：无可用 Root 目录时退回目标文档自身目录。
        self.assertEqual(clipboard.text, 'refs.bib')

    def test_cross_drive_relpath_falls_back_to_absolute(self):
        root_doc = _make_document('/tmp/proj/main.tex')
        target = _make_document('/tmp/other/a.tex')
        sentinel, m, clipboard, _uris = _action_harness(target, root_doc, root_doc)
        with patch('os.path.relpath', side_effect=ValueError('different drives')):
            m['tab_copy_relative_path'](sentinel)
        self.assertEqual(clipboard.text, '/tmp/other/a.tex')


class TabOpenFolderTests(unittest.TestCase):

    def test_open_folder_opens_target_directory_uri(self):
        target = _make_document('/tmp/proj/chapters/intro.tex')
        active = _make_document('/tmp/proj/main.tex')
        sentinel, m, _clipboard, uris = _action_harness(target, active, active)
        with patch('os.path.isdir', return_value=True):
            m['tab_open_containing_folder'](sentinel)
        self.assertEqual(len(uris), 1)
        self.assertEqual(uris[0][0], 'file:///tmp/proj/chapters/')

    def test_open_terminal_delegates_to_shared_terminal_helper(self):
        target = _make_document('/tmp/proj/chapters/intro.tex')
        sentinel, m, _clipboard, _uris = _action_harness(target, target, target)
        calls = []
        sentinel._open_terminal_for_filename = lambda filename: calls.append(filename)
        m['tab_open_terminal'](sentinel)
        self.assertEqual(calls, ['/tmp/proj/chapters/intro.tex'])


if __name__ == '__main__':
    unittest.main()
