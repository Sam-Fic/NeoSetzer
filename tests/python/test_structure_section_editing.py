#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''结构侧栏的章节/标签编辑不能破坏正文。

这些用例直接调用真实 Gtk.TextBuffer 与生产方法（AST 抽取，避免构造整棵
侧栏控件树），覆盖标题整组替换、同名 label 的偏移顺序，以及删除确认期间
文档被重载后的旧 offset 防护。
'''

import ast
from contextlib import contextmanager
from pathlib import Path
import types
import unittest

try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk
    GTK_READY = True
except (ImportError, ValueError):
    GTK_READY = False


ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / 'setzer/workspace/sidebar/document_structure_page/structure.py')


def _load_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'StructureSection')
    wanted = {
        '_find_braced_argument', '_update_section_title',
        '_rename_label_in_document', '_update_label_references',
        '_section_at_offset_matches', '_find_section_delete_end',
        '_on_delete_response',
    }
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name in wanted]
    found = {node.name for node in methods}
    assert found == wanted, 'missing: {}'.format(wanted - found)
    namespace = {'Gtk': Gtk}
    module = ast.Module(body=methods, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), 'exec'),
         namespace)
    return {name: value for name, value in namespace.items()
            if name in wanted}


class _Buffer:
    def __init__(self, text):
        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text(text)

    def __getattr__(self, name):
        return getattr(self.buffer, name)


class _Document:
    def __init__(self, text, labels=()):
        self.source_buffer = _Buffer(text)
        self.parser = types.SimpleNamespace(symbols={
            'labels_with_offset': [[name, offset] for name, offset in labels],
            'blocks': [],
        })

    def get_all_text(self):
        buffer = self.source_buffer
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    @contextmanager
    def user_action_group(self):
        self.source_buffer.begin_user_action()
        try:
            yield
        finally:
            self.source_buffer.end_user_action()


@unittest.skipUnless(GTK_READY, 'GTK 4 unavailable')
class StructureEditingTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        methods = _load_methods()
        cls.methods = methods

    def setUp(self):
        model_class = type('_StructureModel', (), self.methods)
        self.model = model_class()

    def test_rename_replaces_whole_braced_title(self):
        document = _Document('\\section{Old Title}\nbody\n')

        self.model._update_section_title(document, [0], 'New Title')

        self.assertEqual(document.get_all_text(),
                         '\\section{New Title}\nbody\n')

    def test_rename_nested_title_keeps_balanced_braces(self):
        document = _Document('\\section{A \\textit{nested} title}\n')

        self.model._update_section_title(document, [0], 'Replacement')

        self.assertEqual(document.get_all_text(),
                         '\\section{Replacement}\n')

    def test_duplicate_labels_are_renamed_from_latest_offset(self):
        text = '\\label{old}\nmiddle\n\\label{old}\nend\n'
        first = text.index('\\label')
        second = text.index('\\label', first + 1)
        document = _Document(text, labels=[('old', first), ('old', second)])

        self.model._rename_label_in_document(document, 'old', 'much-longer')

        self.assertEqual(
            document.get_all_text(),
            '\\label{much-longer}\nmiddle\n\\label{much-longer}\nend\n')

    def test_label_references_include_eq_pageref_autoref(self):
        text = '\\ref{old} \\eqref{old} \\pageref{old} \\autoref{old}\n'
        document = _Document(text)
        self.model.data_provider = types.SimpleNamespace(
            workspace=types.SimpleNamespace(open_documents=[document]))

        self.model._update_label_references('old', 'new')

        self.assertEqual(
            document.get_all_text(),
            '\\ref{new} \\eqref{new} \\pageref{new} \\autoref{new}\n')

    def test_delete_confirmation_deletes_matching_current_section(self):
        text = ('preface\n\\section{Old}\nbody\n'
                '\\subsection{Child}\nchild\n'
                '\\section{Next}\nkeep\n')
        document = _Document(text)
        offset = text.index('\\section{Old}')
        self.model.levels = {'section': 2, 'subsection': 3}
        document.parser._section_command_regex = __import__('re').compile(
            r'\\(part|chapter|section|subsection|subsubsection|paragraph|subparagraph)(\*)?\s*\{')

        class Dialog:
            def choose_finish(self, result):
                return 'delete'

        self.model._on_delete_response(
            Dialog(), None, document, offset, 'section', 'Old')

        self.assertEqual(
            document.get_all_text(),
            'preface\n\\section{Next}\nkeep\n')

    def test_delete_confirmation_rejects_reloaded_text_at_same_offset(self):
        document = _Document('preface\n\\section{Old}\nbody\n')
        old_offset = document.get_all_text().index('\\section')
        # 模拟确认框打开后外部变更触发重载：同一位置已是另一章节。
        document.source_buffer.set_text(
            'preface\n\\section{Different}\nnew body\n')

        class Dialog:
            def choose_finish(self, result):
                return 'delete'

        self.model._on_delete_response(
            Dialog(), None, document, old_offset, 'section', 'Old')

        self.assertEqual(
            document.get_all_text(),
            'preface\n\\section{Different}\nnew body\n')


if __name__ == '__main__':
    unittest.main()
