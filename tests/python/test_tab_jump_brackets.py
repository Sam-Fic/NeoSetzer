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


class _TabNeverChasesBulletsTest(unittest.TestCase):
    r'''Tab 不再在文本里盲搜 ``•``。

    旧 ``on_keypress`` 的 Tab 分支先调 ``document.select_next_placeholder()``：
    从光标往后 5 行找第一个 ``•`` 并选中它。占位符零宽化之后，buffer 里
    出现的 ``•`` 只可能是用户自己写的，而那条路径会把它选中——再打字就是
    静默替换用户内容；``\begin{itemize}\n\t\item •`` 这类片段里更是把
    ``\item`` 后的项目符号当成待填项。

    这些方法已经删掉，Tab 只剩「跳出闭合括号」和「缩进」两个出口。用源码
    断言锁住，防止有人重新接线：删掉方法体却留着调用点，是这次修复里最容易
    回退的一步。
    '''

    CONTROLLER = Path(__file__).parents[2] / 'setzer/document/document_controller.py'
    DOCUMENT = Path(__file__).parents[2] / 'setzer/document/document.py'
    REMOVED = ('select_next_placeholder', 'select_previous_placeholder',
               'dot_selected', 'select_first_dot_around_cursor')

    def test_the_keypress_handler_no_longer_calls_them(self):
        source = self.CONTROLLER.read_text(encoding='utf-8')

        for name in self.REMOVED:
            self.assertNotIn(name, source, name)

    def test_document_no_longer_implements_them(self):
        tree = ast.parse(self.DOCUMENT.read_text(encoding='utf-8'))
        defined = {node.name for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef)}

        for name in self.REMOVED:
            self.assertNotIn(name, defined, name)


if __name__ == '__main__':
    unittest.main()
