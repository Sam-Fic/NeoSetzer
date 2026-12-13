#!/usr/bin/env python3
# coding: utf-8

'''Tab 跳出闭合括号：括号是谁插入的不再是条件。

旧实现在 `on_keypress` 里要求括号带 BracketCompletion 的 completion mark，
于是用户手打 `\\frac{1}{2}` 后按 Tab 只会插入缩进。这里锁定新语义：光标紧邻
`}` `)` `]` `\\}` `\\)` `\\]` 时一律移过去。
'''

import ast
from pathlib import Path
import unittest


_METHOD_NAMES = ('jump_over_closing_bracket',)


def _load_controller_methods():
    source_path = Path(__file__).parents[2] / 'setzer/document/document_controller.py'
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    controller_class = next(
        node for node in tree.body if isinstance(node, ast.ClassDef)
        and node.name == 'DocumentController')
    methods = [
        node for node in controller_class.body
        if isinstance(node, ast.FunctionDef) and node.name in _METHOD_NAMES
    ]
    missing = set(_METHOD_NAMES) - {node.name for node in methods}
    if missing:
        raise AssertionError(f'methods not found in document_controller.py: {missing}')
    module = ast.Module(body=methods, type_ignores=[])
    namespace = {}
    exec(compile(module, str(source_path), 'exec'), namespace)
    return {name: namespace[name] for name in _METHOD_NAMES}


_METHODS = _load_controller_methods()


class _FakeIter(object):

    def __init__(self, buffer, offset):
        self.buffer = buffer
        self.offset = offset

    def get_offset(self):
        return self.offset

    def forward_chars(self, count):
        self.offset = min(self.offset + count, len(self.buffer.text))


class _FakeMark(object):

    def __init__(self, buffer):
        self.buffer = buffer


class _FakeBuffer(object):

    def __init__(self, text, cursor):
        self.text = text
        self.cursor = cursor
        self._insert = _FakeMark(self)

    def get_insert(self):
        return self._insert

    def get_iter_at_mark(self, mark):
        return _FakeIter(self, self.cursor)

    def place_cursor(self, iter_at_cursor):
        self.cursor = iter_at_cursor.get_offset()


class _FakeDocument(object):

    def __init__(self, text, cursor):
        self.source_buffer = _FakeBuffer(text, cursor)

    def get_chars_at_cursor(self, number_of_chars):
        return self.source_buffer.text[
            self.source_buffer.cursor:
            self.source_buffer.cursor + number_of_chars]


class _TabJumpTests(unittest.TestCase):

    def make_controller(self, text, cursor):
        controller = type('Controller', (), dict(_METHODS))()
        controller.document = _FakeDocument(text, cursor)
        return controller

    def test_hand_typed_closing_brace_is_jumped(self):
        text = '\\frac{1}{2}'
        controller = self.make_controller(text, cursor=10)

        self.assertTrue(controller.jump_over_closing_bracket())
        self.assertEqual(controller.document.source_buffer.cursor, 11)

    def test_auto_inserted_brace_still_jumps(self):
        controller = self.make_controller('x^{2}', cursor=4)

        self.assertTrue(controller.jump_over_closing_bracket())
        self.assertEqual(controller.document.source_buffer.cursor, 5)

    def test_escaped_closing_brackets_advance_two_chars(self):
        for text, cursor in (('a\\}', 1), ('a\\)', 1), ('a\\]', 1)):
            controller = self.make_controller(text, cursor)

            self.assertTrue(controller.jump_over_closing_bracket(), text)
            self.assertEqual(controller.document.source_buffer.cursor, 3, text)

    def test_plain_closing_brackets_advance_one_char(self):
        for text, cursor in (('a}', 1), ('a)', 1), ('a]', 1)):
            controller = self.make_controller(text, cursor)

            self.assertTrue(controller.jump_over_closing_bracket(), text)
            self.assertEqual(controller.document.source_buffer.cursor, 2, text)

    def test_cursor_elsewhere_is_left_to_indentation(self):
        for text, cursor in (('abc', 1), ('ab}', 1), ('abc', 0), ('a', 1)):
            controller = self.make_controller(text, cursor)

            self.assertFalse(controller.jump_over_closing_bracket(), (text, cursor))
            self.assertEqual(controller.document.source_buffer.cursor, cursor)


if __name__ == '__main__':
    unittest.main()
