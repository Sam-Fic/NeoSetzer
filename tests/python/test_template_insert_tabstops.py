#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''内置插入模板的 Tab 序列回归测试。

内置插入动作（Insert 菜单、Alt+Shift+F、符号面板、表格/矩阵对话框、
beamer 菜单）以前只把 `•` 插进正文，Tab 由 document.select_next_placeholder
在光标前后 5 行内盲搜 `•`：最后一个 `•` 之后没有停靠点，Tab 落空，光标被
关在闭合花括号里（\frac{•}{•} 填完分母无法跳出）。

现在这些插入走 parse_template_body + SnippetSession：`•` 是零宽 tabstop，
不再以字形进入正文，末尾补隐式 $0，Tab 能一路走到插入文本之外。零宽停靠点
靠 place_cursor 激活，因此断言用 cursor 而不是 selection。

测试用假 buffer + 假 GLib，不依赖 GTK 显示环境。
'''

from types import SimpleNamespace
import ast
import contextlib
import unittest

from tests.python import conftest_stub  # noqa: F401  必须先注入伪 gi
from setzer.document import snippet_session
from setzer.snippets.placeholders import parse_snippet_body, parse_template_body


class _FakeIter:

    def __init__(self, buffer, offset):
        self.buffer = buffer
        self.offset = offset

    def get_offset(self):
        return self.offset

    def copy(self):
        return _FakeIter(self.buffer, self.offset)

    def equal(self, other):
        return self.offset == other.get_offset()


class _FakeMark:

    def __init__(self, offset, left_gravity):
        self.offset = offset
        self.left_gravity = left_gravity
        self.deleted = False

    def get_deleted(self):
        return self.deleted


class _FakeBuffer:
    '''Only what SnippetSession touches: marks, cursor and selection.'''

    def __init__(self):
        self.text = ''
        self.selection = None
        self.marks = []
        self._next_handler_id = 0
        self._handlers = {}
        # 插入时回调：用来在插入那一刻观察文档状态（如 _suppress_auto_indent）。
        self.on_insert = None
        self._insert_mark = self.create_mark(None, self.get_iter_at_offset(0), True)

    @property
    def cursor(self):
        return self._insert_mark.offset

    def insert_at_cursor(self, text):
        if self.on_insert is not None:
            self.on_insert(text)
        offset = self.cursor
        self.text = self.text[:offset] + text + self.text[offset:]
        self._shift_marks(offset, len(text))
        self._insert_mark.offset = offset + len(text)
        self.selection = None

    def begin_user_action(self):
        pass

    def end_user_action(self):
        pass

    def get_selection_bounds(self):
        if self.selection is None:
            return ()
        return (self.get_iter_at_offset(self.selection[0]),
                self.get_iter_at_offset(self.selection[1]))

    def delete(self, start_iter, end_iter):
        start = start_iter.get_offset()
        end = end_iter.get_offset()
        if end <= start:
            return
        delta = end - start
        self.text = self.text[:start] + self.text[end:]
        for mark in self.marks:
            if mark.offset > end:
                mark.offset -= delta
            elif mark.offset > start:
                mark.offset = start
        if self._insert_mark.offset > end:
            self._insert_mark.offset -= delta
        elif self._insert_mark.offset > start:
            self._insert_mark.offset = start
        self.selection = None


    def _shift_marks(self, offset, delta):
        for mark in self.marks:
            if mark.offset > offset or (mark.offset == offset and not mark.left_gravity):
                mark.offset += delta

    def create_mark(self, name, text_iter, left_gravity):
        mark = _FakeMark(text_iter.get_offset(), left_gravity)
        self.marks.append(mark)
        return mark

    def delete_mark(self, mark):
        mark.deleted = True
        if mark in self.marks:
            self.marks.remove(mark)

    def get_insert(self):
        return self._insert_mark

    def get_iter_at_offset(self, offset):
        return _FakeIter(self, max(0, min(offset, len(self.text))))

    def get_iter_at_mark(self, mark):
        return _FakeIter(self, mark.offset)

    def get_text(self, start_iter, end_iter, include_hidden_chars=False):
        return self.text[start_iter.get_offset():end_iter.get_offset()]

    def place_cursor(self, text_iter):
        self._insert_mark.offset = text_iter.get_offset()
        self.selection = None

    def select_range(self, start_iter, end_iter):
        self.selection = (start_iter.get_offset(), end_iter.get_offset())
        self._insert_mark.offset = end_iter.get_offset()

    def connect(self, signal, handler):
        self._next_handler_id += 1
        self._handlers[self._next_handler_id] = (signal, handler)
        return self._next_handler_id

    def disconnect(self, handler_id):
        self._handlers.pop(handler_id, None)


class _TemplateTabstopTest(unittest.TestCase):

    def setUp(self):
        self.buffer = _FakeBuffer()
        self.document = SimpleNamespace(
            source_buffer=self.buffer,
            scroll_cursor_onscreen=lambda: None,
            snippet_session=None,
        )
        # SnippetSession 只在 buffer 变化时用 idle_add 冲刷镜像字段；
        # 本测试不触发 changed 信号，桩缺 idle_add 也不影响。
        self.session = None

    def insert(self, text):
        parsed = parse_template_body(text)
        self.buffer.insert_at_cursor(parsed.text)
        self.session = snippet_session.SnippetSession(self.document, parsed, 0)
        self.document.snippet_session = self.session
        return parsed

    def test_fraction_tabs_out_of_the_denominator(self):
        parsed = self.insert('\\frac{•}{•}')

        self.assertEqual(parsed.text, '\\frac{}{}')
        self.assertIsNone(self.buffer.selection)
        self.assertEqual(self.buffer.cursor, 6)

        self.assertTrue(self.session.next_stop())
        self.assertEqual(self.buffer.cursor, 8)

        self.assertTrue(self.session.next_stop())
        self.assertIsNone(self.buffer.selection)
        self.assertEqual(self.buffer.cursor, len(parsed.text))
        self.assertIsNone(self.document.snippet_session)

    def test_progress_counts_the_stop_being_edited(self):
        '''状态栏的「第几个/共几个」：零宽停靠点唯一的可见性出口。'''
        self.insert('\\frac{•}{•}')

        self.assertEqual(self.session.progress(), (1, 2))
        self.assertTrue(self.session.next_stop())
        self.assertEqual(self.session.progress(), (2, 2))
        self.assertTrue(self.session.next_stop())
        self.assertIsNone(self.session.progress())

    def test_progress_counts_stops_not_mirror_copies(self):
        '''镜像字段（同一编号多处出现）是一步，不是多步。'''
        parsed = parse_snippet_body('${1:alpha} and $1')
        self.buffer.insert_at_cursor(parsed.text)
        self.session = snippet_session.SnippetSession(self.document, parsed, 0)

        self.assertEqual(self.session.progress(), (1, 1))

    def test_a_session_without_an_active_stop_reports_no_progress(self):
        '''activate=False 的尾巴：用户按第一次 Tab 之前没有活跃停靠点。'''
        parsed = parse_template_body('\\begin{•}\n•\n\\end{•}')
        self.session = snippet_session.SnippetSession(
            self.document, parsed, 0, activate=False)

        self.assertIsNone(self.session.progress())

    def test_finished_template_hands_tab_back_to_indentation(self):
        self.insert('\\left •')
        self.assertTrue(self.session.next_stop())

        self.assertFalse(self.session.next_stop())

    def test_ordered_placeholders_follow_the_template(self):
        self.insert('\\begin{enumerate}\n\t•\n\\end{enumerate}')

        self.assertEqual(self.buffer.cursor, 19)
        self.assertTrue(self.session.next_stop())
        self.assertEqual(self.buffer.cursor, len(self.buffer.text))

    def test_math_dollars_stay_literal_in_a_template(self):
        parsed = self.insert('$ • $')

        self.assertEqual(parsed.text, '$  $')
        self.assertEqual(self.buffer.cursor, 2)
        self.assertTrue(self.session.next_stop())
        self.assertEqual(self.buffer.cursor, 4)

    def test_a_template_without_placeholders_has_no_occurrences(self):
        parsed = parse_template_body('\\usepackage{amsmath}')

        self.assertEqual(parsed.text, '\\usepackage{amsmath}')
        self.assertEqual(parsed.occurrences, ())


class _TemplateParseTest(unittest.TestCase):

    def test_dollar_placeholders_are_literal_text(self):
        parsed = parse_template_body('\\frac{$1}{$2}')

        self.assertEqual(parsed.text, '\\frac{$1}{$2}')
        self.assertEqual(parsed.occurrences, ())

    def test_math_with_a_number_is_not_swallowed(self):
        parsed = parse_template_body('$1$ •')

        self.assertEqual(parsed.text, '$1$ ')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 4, 4)])

    def test_bullets_are_numbered_in_order(self):
        parsed = parse_template_body('a•b•c')

        self.assertEqual(parsed.text, 'abc')
        self.assertEqual(
            [(item.number, item.start, item.end) for item in parsed.occurrences],
            [(1, 1, 1), (2, 2, 2)])


class _DeadStopTest(unittest.TestCase):
    '''失效的 tabstop 必须跳过并把 Tab 交还，不能静默吞键。

    只吞键不移动时用户看到的是「按 Tab 什么都没发生」，再把同一个键按十次
    也没反应——比不处理更糟。mark 失效（被删或被外部删除）是唯一能走到这条
    分支的现实路径，这里直接构造它。
    '''

    def setUp(self):
        self.buffer = _FakeBuffer()
        self.document = SimpleNamespace(
            source_buffer=self.buffer,
            scroll_cursor_onscreen=lambda: None,
            snippet_session=None)
        parsed = parse_template_body('\\frac{•}{•}')
        self.buffer.insert_at_cursor(parsed.text)
        self.session = snippet_session.SnippetSession(self.document, parsed, 0)

    def test_a_stop_with_dead_marks_is_skipped(self):
        dead_start, dead_end = self.session._groups[1][0]
        self.buffer.delete_mark(dead_start)
        self.buffer.delete_mark(dead_end)

        self.assertTrue(self.session.next_stop())
        self.assertEqual(self.buffer.cursor, 8)

    def test_a_session_without_reachable_stops_hands_tab_back(self):
        for mark in list(self.session._marks):
            self.buffer.delete_mark(mark)

        self.assertFalse(self.session.next_stop())


DOCUMENT_SOURCE = 'setzer/document/document.py'


@contextlib.contextmanager
def _buffer_group(buffer):
    buffer.begin_user_action()
    try:
        yield
    finally:
        buffer.end_user_action()


def _load_insert_parsed_body():
    '''取出 Document._insert_parsed_body，用假 document 驱动它。'''
    with open(DOCUMENT_SOURCE, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'Document')
    function = next(node for node in cls.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == '_insert_parsed_body')
    module = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {'snippet_session': snippet_session}
    exec(compile(module, DOCUMENT_SOURCE, 'exec'), namespace)
    return namespace['_insert_parsed_body']


class _SuppressViewAutoIndentTest(unittest.TestCase):
    '''插入片段时不能顺手触发文档视图的 ``\\begin`` 自动缩进。

    DocumentView.on_insert_text 会对插入块内每一行链式校正缩进：片段插入时
    已自己按当前行对齐过（indent_text_with_whitespace_at_iter），再叠一层
    \\begin +1 会把正文整体多缩一级（\\begin{equation*} 下的 \\begin{split}
    起全部偏深），正文相对缩进全被打乱。
    '''

    def test_snippet_insert_keeps_the_view_auto_indent_off(self):
        buffer = _FakeBuffer()
        auto_indent_seen = []
        document = SimpleNamespace(
            source_buffer=buffer,
            settings=None,
            snippet_session=None,
            user_action_group=lambda: _buffer_group(buffer),
            scroll_cursor_onscreen=lambda: None,
            finish_snippet_session=lambda: None,
            replace_tabs_with_spaces_if_set=lambda text: text,
            indent_text_with_whitespace_at_iter=lambda text, start_iter: text,
            _suppress_auto_indent=False)
        buffer.on_insert = lambda text: auto_indent_seen.append(
            document._suppress_auto_indent)

        _load_insert_parsed_body()(document, '\\frac{•}{•}',
                                  parse_template_body, None)

        self.assertEqual(auto_indent_seen, [True])
        self.assertFalse(document._suppress_auto_indent)


class _SelectionReplaceTest(unittest.TestCase):
    r'''有选区时 ``insert_template_text`` 是「替换选区」，不是「再插一份」。

    ``_FakeBuffer.get_selection_bounds`` 以前恒返回空元组，这条分支等于没测。
    零宽化之后它仍是唯一「先删后插」的路径，而且 session 的 ``insert_start``
    必须落在替换后的起点——偏一格，Tab 序列就会跳到错位的位置。
    '''

    def make_document(self, text, selection):
        buffer = _FakeBuffer()
        buffer.text = text
        buffer.selection = selection
        buffer._insert_mark.offset = selection[1] if selection else len(text)
        document = SimpleNamespace(
            source_buffer=buffer,
            snippet_session=None,
            user_action_group=lambda: _buffer_group(buffer),
            scroll_cursor_onscreen=lambda: None,
            finish_snippet_session=lambda: None,
            replace_tabs_with_spaces_if_set=lambda value: value,
            indent_text_with_whitespace_at_iter=lambda value, start: value,
            _suppress_auto_indent=False)
        return document, buffer

    def insert(self, document, template):
        _load_insert_parsed_body()(document, template, parse_template_body, None)

    def test_selection_is_replaced_by_the_template(self):
        document, buffer = self.make_document('abc', (0, 3))
        self.insert(document, '\\textbf{•}')

        self.assertEqual(buffer.text, '\\textbf{}')
        self.assertIsNone(buffer.selection)
        # 零宽停靠点用 place_cursor 激活，光标落在 { 之后。
        self.assertEqual(buffer.cursor, len('\\textbf{'))
        self.assertEqual(document.snippet_session.progress(), (1, 1))

    def test_replacement_starts_where_the_selection_started(self):
        document, buffer = self.make_document('xxabcxx', (2, 5))
        self.insert(document, '\\section{•}')

        self.assertEqual(buffer.text, 'xx\\section{}xx')
        self.assertEqual(buffer.cursor, 2 + len('\\section{'))

    def test_template_without_a_stop_leaves_no_session(self):
        document, buffer = self.make_document('abc', (0, 3))
        self.insert(document, '\\textbf{x}')

        self.assertEqual(buffer.text, '\\textbf{x}')
        self.assertIsNone(document.snippet_session)

    def test_no_selection_inserts_at_the_cursor(self):
        document, buffer = self.make_document('abc', None)
        buffer.place_cursor(buffer.get_iter_at_offset(3))
        self.insert(document, '\\frac{•}{•}')

        self.assertEqual(buffer.text, 'abc\\frac{}{}')
        self.assertEqual(buffer.cursor, 3 + len('\\frac{'))
