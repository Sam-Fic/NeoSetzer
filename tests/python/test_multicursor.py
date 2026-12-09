#!/usr/bin/env python3
# coding: utf-8

# 多光标编辑的无显示环境单测（不 import gi）。
#
# multicursor.py 与 actions.py 都在模块顶部 import gi，无法在 headless 的
# meson test 里直接导入。这里沿用 test_smart_typing_controller.py 的做法：
# 用 ast 把目标方法从源码里摘出来，编译进一个注入了假 GtkSource /
# ColorManager 的命名空间，再挂到一个裸对象上。假 buffer 完整实现
# GtkTextBuffer 的 mark 重力语义（插入时 right-gravity 右移、删除时区间内
# 的 mark 塌到起点），因此 handle_insert / handle_delete 的偏移计算是真实
# 被验证的，而不是只看调用次数。
#
# 覆盖偏好设置「Multi-Cursor」分组下的 8 个子开关各自的执行点。

import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
MULTICURSOR_SRC = ROOT / 'setzer/document/multicursor/multicursor.py'
ACTIONS_SRC = ROOT / 'setzer/workspace/actions/actions.py'


# --------------------------------------------------------------------------
# 假 GtkSource / ColorManager
# --------------------------------------------------------------------------

class _FakeSearchSettings:
    '''GtkSource.SearchSettings 的相关子集。

    wrap_around 默认 True（与 GTK 源码一致）——生产代码必须显式关掉它，
    测试因此能抓住「没关就死循环」这类回归。
    '''

    def __init__(self):
        self.search_text = ''
        self.case_sensitive = False
        self.at_word_boundaries = False
        self.regex_enabled = False
        self.wrap_around = True

    def set_search_text(self, text):
        self.search_text = text

    def get_search_text(self):
        return self.search_text

    def set_case_sensitive(self, value):
        self.case_sensitive = value

    def get_case_sensitive(self):
        return self.case_sensitive

    def get_at_word_boundaries(self):
        return self.at_word_boundaries

    def get_regex_enabled(self):
        return self.regex_enabled

    def set_at_word_boundaries(self, value):
        self.at_word_boundaries = value

    def set_regex_enabled(self, value):
        self.regex_enabled = value

    def set_wrap_around(self, value):
        self.wrap_around = value

    def get_wrap_around(self):
        return self.wrap_around


class _FakeSearchContext:
    '''GtkSource.SearchContext.forward 的子集。

    forward() 有调用上限：一旦调用方在原地打转（最典型的就是 wrap-around
    未关闭时 select_all_occurrences 反复拿到同一个匹配），这里直接抛断言
    失败，而不是让整个测试进程挂死。
    '''

    MAX_FORWARD_CALLS = 500

    def __init__(self, buffer, settings):
        self.buffer = buffer
        self._settings = settings
        self.highlight = True
        self.forward_calls = 0

    @staticmethod
    def new(buffer, settings):
        return _FakeSearchContext(buffer, settings)

    def set_highlight(self, value):
        self.highlight = value

    def get_settings(self):
        return self._settings

    def forward(self, text_iter):
        self.forward_calls += 1
        if self.forward_calls > self.MAX_FORWARD_CALLS:
            raise AssertionError(
                'forward() called more than {} times — the caller loops without '
                'making progress'.format(self.MAX_FORWARD_CALLS))

        needle = self._settings.get_search_text()
        if not needle:
            return False, None, None, False

        haystack = self.buffer.text
        if not self._settings.case_sensitive:
            haystack = haystack.lower()
            needle = needle.lower()

        start = text_iter.get_offset()
        index = haystack.find(needle, start)
        wrapped = False
        if index == -1 and self._settings.get_wrap_around():
            index = haystack.find(needle, 0)
            wrapped = index != -1
        if index == -1:
            return False, None, None, False
        return (True,
                _FakeIter(self.buffer, index),
                _FakeIter(self.buffer, index + len(needle)),
                wrapped)


class _FakeGtkSource:
    SearchSettings = _FakeSearchSettings
    SearchContext = _FakeSearchContext


class _FakeColorManager:

    @staticmethod
    def get_ui_color_string(name):
        return '#3584e4'


# --------------------------------------------------------------------------
# 假 GtkTextBuffer / TextIter / TextMark
# --------------------------------------------------------------------------

class _FakeMark:

    def __init__(self, name, offset, left_gravity):
        self.name = name
        self.offset = offset
        self.left_gravity = left_gravity


class _FakeIter:

    def __init__(self, buffer, offset):
        self.buffer = buffer
        self.offset = offset

    def get_offset(self):
        return self.offset

    def copy(self):
        return _FakeIter(self.buffer, self.offset)

    def get_char(self):
        text = self.buffer.text
        return text[self.offset] if self.offset < len(text) else ''

    def forward_char(self):
        if self.offset < len(self.buffer.text):
            self.offset += 1
            return True
        return False

    def backward_char(self):
        if self.offset > 0:
            self.offset -= 1
            return True
        return False

    def forward_chars(self, count):
        for _ in range(count):
            if not self.forward_char():
                return False
        return True

    def get_line(self):
        return self.buffer.text.count('\n', 0, self.offset)

    def get_line_offset(self):
        last_newline = self.buffer.text.rfind('\n', 0, self.offset)
        return self.offset if last_newline == -1 else self.offset - last_newline - 1

    def set_line_offset(self, line_offset):
        line_start = self.buffer.text.rfind('\n', 0, self.offset) + 1
        line_end = self.buffer.text.find('\n', line_start)
        if line_end == -1:
            line_end = len(self.buffer.text)
        self.offset = min(line_start + line_offset, line_end)

    def ends_line(self):
        text = self.buffer.text
        if self.offset >= len(text):
            return True
        return text[self.offset] == '\n'

    def forward_to_line_end(self):
        newline = self.buffer.text.find('\n', self.offset)
        self.offset = len(self.buffer.text) if newline == -1 else newline

    def compare(self, other):
        if self.offset < other.offset:
            return -1
        if self.offset > other.offset:
            return 1
        return 0


class _FakeTag:

    def __init__(self, name, **props):
        self.name = name
        self.props = props


class _FakeTagTable:

    def __init__(self):
        self.removed = []

    def remove(self, tag):
        self.removed.append(tag)


class _FakeBuffer:
    '''GtkTextBuffer 的 mark / 选区 / 编辑子集。

    mark 重力语义照 GTK 实现：插入时 right-gravity（left_gravity=False）的
    mark 落到新文本之后，left-gravity 的留在原位；删除时落在 [start, end]
    内的 mark 一律塌到 start。
    '''

    def __init__(self, text='', cursor=0):
        self.text = text
        self.insert_mark = _FakeMark('insert', cursor, False)
        self.selection_bound_mark = _FakeMark('selection_bound', cursor, False)
        self.marks = []
        self.deleted_marks = []
        self.tag_table = _FakeTagTable()
        self.applied_tags = []
        self.begin_count = 0
        self.end_count = 0

    # --- marks ---

    def get_insert(self):
        return self.insert_mark

    def get_selection_bound(self):
        return self.selection_bound_mark

    def get_iter_at_mark(self, mark):
        return _FakeIter(self, mark.offset)

    def create_mark(self, name, text_iter, left_gravity):
        mark = _FakeMark(name, text_iter.get_offset(), left_gravity)
        self.marks.append(mark)
        return mark

    def delete_mark(self, mark):
        self.deleted_marks.append(mark)
        if mark in self.marks:
            self.marks.remove(mark)

    def _all_marks(self):
        return [self.insert_mark, self.selection_bound_mark] + list(self.marks)

    # --- iters ---

    def get_start_iter(self):
        return _FakeIter(self, 0)

    def get_end_iter(self):
        return _FakeIter(self, len(self.text))

    def get_iter_at_offset(self, offset):
        return _FakeIter(self, offset)

    def get_iter_at_line(self, line_number):
        if line_number < 0:
            return False, None
        offset = 0
        for _ in range(line_number):
            newline = self.text.find('\n', offset)
            if newline == -1:
                return False, None
            offset = newline + 1
        return True, _FakeIter(self, offset)

    def get_line_count(self):
        return self.text.count('\n') + 1

    # --- selection ---

    def get_has_selection(self):
        return self.insert_mark.offset != self.selection_bound_mark.offset

    def get_selection_bounds(self):
        a, b = self.insert_mark.offset, self.selection_bound_mark.offset
        return _FakeIter(self, min(a, b)), _FakeIter(self, max(a, b))

    def select_range(self, insert_iter, anchor_iter):
        self.insert_mark.offset = insert_iter.get_offset()
        self.selection_bound_mark.offset = anchor_iter.get_offset()

    def place_cursor(self, text_iter):
        self.insert_mark.offset = text_iter.get_offset()
        self.selection_bound_mark.offset = text_iter.get_offset()

    def get_text(self, start_iter, end_iter, include_hidden=False):
        return self.text[start_iter.get_offset():end_iter.get_offset()]

    # --- edits ---

    def begin_user_action(self):
        self.begin_count += 1

    def end_user_action(self):
        self.end_count += 1

    def insert(self, text_iter, text):
        position = text_iter.get_offset()
        for mark in self._all_marks():
            if mark.offset > position or (mark.offset == position and not mark.left_gravity):
                mark.offset += len(text)
        self.text = self.text[:position] + text + self.text[position:]

    def delete(self, start_iter, end_iter):
        start = start_iter.get_offset()
        end = end_iter.get_offset()
        if start > end:
            start, end = end, start
        if start == end:
            return
        for mark in self._all_marks():
            if mark.offset > end:
                mark.offset -= end - start
            elif mark.offset >= start:
                mark.offset = start
        self.text = self.text[:start] + self.text[end:]

    # --- tags ---

    def create_tag(self, name, **props):
        return _FakeTag(name, **props)

    def apply_tag(self, tag, start_iter, end_iter):
        self.applied_tags.append((tag, start_iter.get_offset(), end_iter.get_offset()))

    def remove_tag(self, tag, start_iter, end_iter):
        self.applied_tags = [entry for entry in self.applied_tags if entry[0] is not tag]

    def get_tag_table(self):
        return self.tag_table


class _FakeDrawingArea:

    def __init__(self):
        self.draw_count = 0

    def queue_draw(self):
        self.draw_count += 1


# --------------------------------------------------------------------------
# AST 摘取
# --------------------------------------------------------------------------

def _load_methods(source_path, class_name, method_names, namespace):
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    class_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name)
    methods = [
        node for node in class_node.body
        if isinstance(node, ast.FunctionDef) and node.name in method_names
    ]
    missing = set(method_names) - {node.name for node in methods}
    if missing:
        raise AssertionError(
            '{}: methods not found: {}'.format(class_name, sorted(missing)))
    module = ast.Module(body=methods, type_ignores=[])
    exec(compile(module, str(source_path), 'exec'), namespace)
    return {name: namespace[name] for name in method_names}


_MULTICURSOR_METHOD_NAMES = (
    'get_cursor_count',
    'has_multiple_cursors',
    'is_column_mode',
    'clear_all',
    '_clear_all_cursors',
    '_cursor_offsets',
    'add_cursor_at_iter',
    'add_cursor_with_selection',
    'remove_last_cursor',
    'remove_cursor_at_offset',
    'add_cursors_column',
    'add_cursor_above',
    'add_cursor_below',
    '_add_cursor_vertical',
    '_ensure_search_context',
    'select_next_occurrence',
    'select_all_occurrences',
    '_is_range_selected',
    '_get_word_bounds_at_iter',
    '_get_word_at_iter',
    '_collect_edit_ranges',
    '_consume_selections',
    'handle_insert',
    'handle_delete',
    '_adjacent_char_range',
    '_queue_draw',
    '_add_selection_tag',
    '_remove_tag',
)

_MULTICURSOR_METHODS = _load_methods(
    MULTICURSOR_SRC, 'MultiCursor', _MULTICURSOR_METHOD_NAMES,
    {'GtkSource': _FakeGtkSource, 'ColorManager': _FakeColorManager})


_ACTION_METHOD_NAMES = (
    '_mc_enabled',
    '_get_active_multicursor',
    'clear_multi_cursor',
    'select_next_occurrence',
    'select_all_occurrences',
    'add_cursor_above',
    'add_cursor_below',
)

_ACTION_METHODS = _load_methods(
    ACTIONS_SRC, 'Actions', _ACTION_METHOD_NAMES, {})


# --------------------------------------------------------------------------
# 被测对象
# --------------------------------------------------------------------------

class _MultiCursor:
    '''跳过真正的 __init__（它要挂 overlay / 连信号），只留方法依赖的状态。'''

    def __init__(self, buffer):
        self.buffer = buffer
        self.cursors = []
        self._tag_counter = 0
        self._column_mode = False
        self._draw_area = _FakeDrawingArea()
        self._search_context = None
        self._suppress_handlers = False


for _name in _MULTICURSOR_METHOD_NAMES:
    setattr(_MultiCursor, _name, _MULTICURSOR_METHODS[_name])


class _FakeSettings:

    def __init__(self, values):
        self.values = dict(values)

    def get_value(self, section, key):
        return self.values.get(key, False)


class _FakeMultiCursor:
    '''只记录调用：用于验证 actions 层的设置门控。'''

    def __init__(self, multiple=True, column=False):
        self.multiple = multiple
        self.column = column
        self.calls = []

    def has_multiple_cursors(self):
        return self.multiple

    def is_column_mode(self):
        return self.column

    def clear_all(self):
        self.calls.append('clear_all')

    def select_next_occurrence(self):
        self.calls.append('select_next_occurrence')

    def select_all_occurrences(self):
        self.calls.append('select_all_occurrences')

    def add_cursor_above(self):
        self.calls.append('add_cursor_above')

    def add_cursor_below(self):
        self.calls.append('add_cursor_below')


class _FakeDocument:

    def __init__(self, multicursor):
        self.multicursor = multicursor


class _FakeWorkspace:

    def __init__(self, document):
        self.document = document

    def get_active_document(self):
        return self.document


class _Actions:

    def __init__(self, settings, workspace):
        self.settings = settings
        self.workspace = workspace


for _name in _ACTION_METHOD_NAMES:
    setattr(_Actions, _name, _ACTION_METHODS[_name])


# --------------------------------------------------------------------------
# 测试基类
# --------------------------------------------------------------------------

class _MultiCursorTestCase(unittest.TestCase):

    def make(self, text, cursor=0):
        return _MultiCursor(_FakeBuffer(text, cursor))

    def iter_at(self, mc, offset):
        return mc.buffer.get_iter_at_offset(offset)

    def cursor_offsets(self, mc):
        return [mc.buffer.get_iter_at_mark(cursor_mark).get_offset()
                for cursor_mark, _anchor, _tag in mc.cursors]

    def anchor_offsets(self, mc):
        return [None if anchor is None else mc.buffer.get_iter_at_mark(anchor).get_offset()
                for _cursor, anchor, _tag in mc.cursors]

    def assert_user_actions_balanced(self, mc):
        self.assertEqual((mc.buffer.begin_count, mc.buffer.end_count), (1, 1))


# --------------------------------------------------------------------------
# Alt+Click to add or remove a cursor
# --------------------------------------------------------------------------

class AltClickTest(_MultiCursorTestCase):

    def test_add_cursor_creates_a_right_gravity_mark(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertEqual(mc.get_cursor_count(), 2)
        cursor_mark, anchor_mark, tag = mc.cursors[0]
        self.assertIsNone(anchor_mark)
        self.assertIsNone(tag)
        self.assertFalse(cursor_mark.left_gravity)
        self.assertEqual(cursor_mark.offset, 3)

    def test_add_cursor_refuses_to_duplicate_an_existing_cursor(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertEqual(len(mc.cursors), 1)

    def test_add_cursor_refuses_to_overlap_the_primary_caret(self):
        mc = self.make('abcdef', cursor=3)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertEqual(mc.cursors, [])

    def test_column_mode_is_allowed_to_overlap_the_primary_caret(self):
        mc = self.make('abcdef', cursor=3)
        mc.add_cursor_at_iter(self.iter_at(mc, 3), _allow_primary_overlap=True)
        self.assertEqual(len(mc.cursors), 1)

    def test_remove_cursor_at_offset_removes_the_nearest_within_tolerance(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        mc.remove_cursor_at_offset(4)
        self.assertEqual(mc.cursors, [])
        self.assertEqual(len(mc.buffer.deleted_marks), 1)
        self.assertEqual(mc.buffer.marks, [])

    def test_remove_cursor_at_offset_leaves_far_cursors_alone(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 1))
        mc.remove_cursor_at_offset(5)
        self.assertEqual(len(mc.cursors), 1)

    def test_remove_cursor_at_offset_drops_the_selection_tag_too(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertEqual(len(mc.buffer.applied_tags), 1)
        mc.remove_cursor_at_offset(3)
        self.assertEqual(mc.buffer.applied_tags, [])
        self.assertEqual(len(mc.buffer.tag_table.removed), 1)

    def test_remove_last_cursor_drops_the_newest(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 1))
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        mc.remove_last_cursor()
        self.assertEqual(self.cursor_offsets(mc), [1])

    def test_add_cursor_with_selection_orders_and_tags_the_range(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 4), self.iter_at(mc, 1))
        cursor_mark, anchor_mark, tag = mc.cursors[0]
        self.assertEqual(cursor_mark.offset, 4)
        self.assertEqual(anchor_mark.offset, 1)
        self.assertTrue(anchor_mark.left_gravity)
        self.assertIsNotNone(tag)
        self.assertEqual(mc.buffer.applied_tags, [(tag, 1, 4)])

    def test_empty_selection_degrades_to_a_plain_cursor(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 2), self.iter_at(mc, 2))
        cursor_mark, anchor_mark, tag = mc.cursors[0]
        self.assertEqual(cursor_mark.offset, 2)
        self.assertIsNone(anchor_mark)
        self.assertIsNone(tag)


# --------------------------------------------------------------------------
# Alt+Drag column selection
# --------------------------------------------------------------------------

class ColumnSelectionTest(_MultiCursorTestCase):

    def test_one_selection_per_line_in_range(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 12))
        self.assertTrue(mc.is_column_mode())
        self.assertEqual(mc.get_cursor_count(), 4)
        self.assertEqual(self.cursor_offsets(mc), [2, 7, 12])
        self.assertEqual(self.anchor_offsets(mc), [0, 5, 10])

    def test_short_lines_are_clamped_to_their_own_length(self):
        # 中间那行只有 1 个字符：列选宽度 1（col 2..3）落不进去，退化成一个
        # 停在行尾的普通光标，而不是越界或丢掉该行。
        mc = self.make('abcd\ne\nijkl', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 2), self.iter_at(mc, 10))
        self.assertEqual(self.cursor_offsets(mc), [3, 6, 10])
        self.assertEqual(self.anchor_offsets(mc), [2, None, 9])

    def test_zero_width_drag_gives_one_plain_cursor_per_line(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 2), self.iter_at(mc, 12))
        self.assertEqual(self.cursor_offsets(mc), [2, 7, 12])
        self.assertEqual(self.anchor_offsets(mc), [None, None, None])
        self.assertEqual(mc.buffer.applied_tags, [])

    def test_reversed_drag_produces_the_same_rectangle(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 12), self.iter_at(mc, 0))
        self.assertEqual(self.cursor_offsets(mc), [2, 7, 12])
        self.assertEqual(self.anchor_offsets(mc), [0, 5, 10])

    def test_non_additive_drag_clears_previous_cursors(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 12))
        self.assertEqual(len(mc.cursors), 3)

    def test_additive_drag_keeps_previous_cursors(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 12),
                              additive=True)
        self.assertEqual(len(mc.cursors), 4)

    def test_column_mode_survives_until_cleared(self):
        mc = self.make('abcd\nefgh', cursor=0)
        self.assertFalse(mc.is_column_mode())
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 8))
        self.assertTrue(mc.is_column_mode())
        mc.clear_all()
        self.assertFalse(mc.is_column_mode())


# --------------------------------------------------------------------------
# Select next occurrence
# --------------------------------------------------------------------------

class SelectNextOccurrenceTest(_MultiCursorTestCase):

    def test_first_invocation_selects_the_word_under_the_caret(self):
        mc = self.make('foo bar foo', cursor=1)
        self.assertTrue(mc.select_next_occurrence())
        self.assertEqual(mc.cursors, [])
        self.assertTrue(mc.buffer.get_has_selection())
        self.assertEqual(
            [iter_.get_offset() for iter_ in mc.buffer.get_selection_bounds()],
            [0, 3])

    def test_second_invocation_adds_the_next_match(self):
        mc = self.make('foo bar foo baz foo', cursor=1)
        mc.select_next_occurrence()
        self.assertTrue(mc.select_next_occurrence())
        self.assertEqual(self.cursor_offsets(mc), [11])
        self.assertEqual(self.anchor_offsets(mc), [8])

    def test_repeated_invocations_walk_every_match(self):
        mc = self.make('foo bar foo baz foo', cursor=1)
        self.assertTrue(mc.select_next_occurrence())
        self.assertTrue(mc.select_next_occurrence())
        self.assertTrue(mc.select_next_occurrence())
        self.assertEqual(self.cursor_offsets(mc), [11, 19])

    def test_returns_false_once_every_match_is_selected(self):
        mc = self.make('foo bar foo baz foo', cursor=1)
        for _ in range(3):
            mc.select_next_occurrence()
        self.assertFalse(mc.select_next_occurrence())
        self.assertEqual(len(mc.cursors), 2)

    def test_wraps_around_when_the_caret_starts_in_the_last_match(self):
        mc = self.make('foo bar foo', cursor=10)
        self.assertTrue(mc.select_next_occurrence())
        self.assertEqual(
            [iter_.get_offset() for iter_ in mc.buffer.get_selection_bounds()],
            [8, 11])
        self.assertTrue(mc.select_next_occurrence())
        self.assertEqual(self.cursor_offsets(mc), [3])
        self.assertEqual(self.anchor_offsets(mc), [0])

    def test_returns_false_when_the_caret_is_not_on_a_word(self):
        mc = self.make('  x', cursor=0)
        self.assertFalse(mc.select_next_occurrence())
        self.assertFalse(mc.buffer.get_has_selection())

    def test_returns_false_for_a_whitespace_only_selection(self):
        mc = self.make('a b', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 2), self.iter_at(mc, 1))
        self.assertFalse(mc.select_next_occurrence())

    def test_search_context_disables_wrap_around(self):
        # forward() 的 wrap-around 若没关掉，select_all_occurrences 的
        # while True 会反复拿到已经建过光标的匹配，永远不结束。
        mc = self.make('foo', cursor=0)
        settings = mc._ensure_search_context().get_settings()
        self.assertFalse(settings.get_wrap_around())
        self.assertFalse(settings.get_case_sensitive())
        self.assertFalse(settings.get_at_word_boundaries())
        self.assertFalse(settings.get_regex_enabled())


# --------------------------------------------------------------------------
# Select all occurrences
# --------------------------------------------------------------------------

class SelectAllOccurrencesTest(_MultiCursorTestCase):

    def test_uses_the_word_under_the_caret(self):
        mc = self.make('foo bar foo', cursor=1)
        self.assertTrue(mc.select_all_occurrences())
        self.assertEqual(
            [iter_.get_offset() for iter_ in mc.buffer.get_selection_bounds()],
            [0, 3])
        self.assertEqual(self.cursor_offsets(mc), [11])
        self.assertEqual(self.anchor_offsets(mc), [8])

    def test_uses_the_selected_text(self):
        mc = self.make('xx ab xx ab', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 5), self.iter_at(mc, 3))
        self.assertTrue(mc.select_all_occurrences())
        self.assertEqual(
            [iter_.get_offset() for iter_ in mc.buffer.get_selection_bounds()],
            [3, 5])
        self.assertEqual(self.cursor_offsets(mc), [11])
        self.assertEqual(self.anchor_offsets(mc), [9])

    def test_finds_occurrences_that_start_where_the_previous_one_ended(self):
        # "ababab" 里三个 "ab" 首尾相接：必须从 match_end 继续搜索，
        # 多跳一个字符就会漏掉后两个。
        mc = self.make('ababab', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 2), self.iter_at(mc, 0))
        self.assertTrue(mc.select_all_occurrences())
        self.assertEqual(self.cursor_offsets(mc), [4, 6])
        self.assertEqual(self.anchor_offsets(mc), [2, 4])

    def test_terminates_when_matches_are_followed_by_other_text(self):
        # 最后一个匹配之后还有字符（真实文档必然以换行结尾）：wrap-around
        # 关闭后 forward() 必须返回 not-found 并让循环退出。
        mc = self.make('foo bar foo\n', cursor=1)
        self.assertTrue(mc.select_all_occurrences())
        self.assertEqual(len(mc.cursors), 1)

    def test_clears_previously_added_cursors(self):
        mc = self.make('foo bar foo', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 5))
        self.assertTrue(mc.select_all_occurrences())
        self.assertEqual(self.cursor_offsets(mc), [11])

    def test_returns_false_for_a_whitespace_only_selection(self):
        mc = self.make('a b', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 2), self.iter_at(mc, 1))
        self.assertFalse(mc.select_all_occurrences())

    def test_returns_false_when_the_caret_is_not_on_a_word(self):
        mc = self.make('  x', cursor=0)
        self.assertFalse(mc.select_all_occurrences())


# --------------------------------------------------------------------------
# Add cursor above / below
# --------------------------------------------------------------------------

class AddCursorVerticalTest(_MultiCursorTestCase):

    def test_below_clones_the_column_one_line_down(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=1)
        mc.add_cursor_below()
        self.assertEqual(self.cursor_offsets(mc), [6])

    def test_repeated_below_walks_down_the_column(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=1)
        mc.add_cursor_below()
        mc.add_cursor_below()
        self.assertEqual(self.cursor_offsets(mc), [6, 11])
        self.assertEqual(mc.get_cursor_count(), 3)

    def test_below_does_not_duplicate_an_existing_cursor(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=1)
        mc.add_cursor_below()
        mc.add_cursor_below()
        mc.add_cursor_below()
        self.assertEqual(self.cursor_offsets(mc), [6, 11])

    def test_below_clamps_to_a_shorter_line(self):
        mc = self.make('abcd\nx\nijkl', cursor=1)
        mc.add_cursor_below()
        self.assertEqual(self.cursor_offsets(mc), [6])

    def test_below_stops_at_the_last_line(self):
        mc = self.make('abcd\nefgh', cursor=1)
        mc.add_cursor_below()
        mc.add_cursor_below()
        self.assertEqual(self.cursor_offsets(mc), [6])

    def test_above_stops_at_the_first_line(self):
        mc = self.make('abcd\nefgh', cursor=1)
        mc.add_cursor_above()
        self.assertEqual(mc.cursors, [])

    def test_above_clones_the_column_one_line_up(self):
        mc = self.make('abcd\nefgh\nijkl', cursor=11)
        mc.add_cursor_above()
        self.assertEqual(self.cursor_offsets(mc), [6])
        mc.add_cursor_above()
        self.assertEqual(self.cursor_offsets(mc), [6, 1])

    def test_above_and_below_leave_selections_alone(self):
        mc = self.make('abcd\nefgh', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        mc.add_cursor_below()
        # 主光标（col 0）与带选区的光标（col 3）各在下一行补一个普通光标，
        # 原有选区的 anchor 与 tag 都保留。
        self.assertEqual(self.cursor_offsets(mc), [3, 5, 8])
        self.assertEqual(self.anchor_offsets(mc), [1, None, None])


# --------------------------------------------------------------------------
# Escape clears extra cursors
# --------------------------------------------------------------------------

class ClearAllTest(_MultiCursorTestCase):

    def test_clear_all_deletes_marks_tags_and_resets_column_mode(self):
        mc = self.make('abcd\nefgh', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 8))
        self.assertEqual(len(mc.buffer.applied_tags), 2)
        mc.clear_all()
        self.assertEqual(mc.cursors, [])
        self.assertFalse(mc.has_multiple_cursors())
        self.assertFalse(mc.is_column_mode())
        self.assertEqual(mc.get_cursor_count(), 1)
        self.assertEqual(mc.buffer.marks, [])
        self.assertEqual(mc.buffer.applied_tags, [])
        self.assertEqual(len(mc.buffer.tag_table.removed), 2)

    def test_clear_all_is_idempotent(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        mc.clear_all()
        mc.clear_all()
        self.assertEqual(mc.cursors, [])
        self.assertEqual(mc.buffer.marks, [])

    def test_clear_all_drops_selections_but_keeps_the_primary_caret(self):
        mc = self.make('abcdef', cursor=3)
        mc.add_cursor_with_selection(self.iter_at(mc, 0), self.iter_at(mc, 2))
        mc.clear_all()
        self.assertFalse(mc.buffer.get_has_selection())
        self.assertEqual(mc.buffer.get_iter_at_mark(mc.buffer.get_insert()).get_offset(), 3)


# --------------------------------------------------------------------------
# Edit at all cursors
# --------------------------------------------------------------------------

class MultiEditTest(_MultiCursorTestCase):

    def test_insert_returns_false_without_extra_cursors(self):
        mc = self.make('abcd', cursor=0)
        self.assertFalse(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'abcd')
        self.assertEqual(mc.buffer.begin_count, 0)

    def test_delete_returns_false_without_extra_cursors(self):
        mc = self.make('abcd', cursor=0)
        self.assertFalse(mc.handle_delete('backspace'))
        self.assertEqual(mc.buffer.text, 'abcd')

    def test_insert_at_every_cursor(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        self.assertTrue(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'XabXcd')
        self.assertEqual(self.cursor_offsets(mc), [4])
        self.assertEqual(mc.buffer.get_iter_at_mark(mc.buffer.get_insert()).get_offset(), 1)
        self.assert_user_actions_balanced(mc)

    def test_insert_replaces_selections_and_keeps_the_cursors(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertTrue(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'XaXd')
        self.assertEqual(self.cursor_offsets(mc), [3])
        self.assertEqual(self.anchor_offsets(mc), [None])

    def test_typing_over_a_selection_drops_its_tag(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertEqual(len(mc.buffer.applied_tags), 1)
        mc.handle_insert('X')
        self.assertEqual(mc.buffer.applied_tags, [])
        self.assertEqual(len(mc.buffer.deleted_marks), 1)

    def test_identical_ranges_are_merged_into_one_edit(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertEqual(len(mc.cursors), 2)
        self.assertTrue(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'XaXd')

    def test_newline_is_inserted_at_every_cursor(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        self.assertTrue(mc.handle_insert('\n'))
        self.assertEqual(mc.buffer.text, '\nab\ncd')

    def test_column_mode_does_not_edit_the_primary_caret_twice(self):
        mc = self.make('abcd\nefgh', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 5))
        self.assertTrue(mc.is_column_mode())
        self.assertEqual(self.cursor_offsets(mc), [0, 5])
        self.assertTrue(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'Xabcd\nXefgh')

    def test_backspace_at_every_cursor(self):
        mc = self.make('abcd', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertTrue(mc.handle_delete('backspace'))
        self.assertEqual(mc.buffer.text, 'bd')
        self.assertEqual(self.cursor_offsets(mc), [1])
        self.assertEqual(mc.buffer.get_iter_at_mark(mc.buffer.get_insert()).get_offset(), 0)
        self.assert_user_actions_balanced(mc)

    def test_delete_at_every_cursor(self):
        mc = self.make('abcd', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertTrue(mc.handle_delete('delete'))
        self.assertEqual(mc.buffer.text, 'ac')
        self.assertEqual(self.cursor_offsets(mc), [2])
        self.assertEqual(mc.buffer.get_iter_at_mark(mc.buffer.get_insert()).get_offset(), 1)

    def test_backspace_at_the_buffer_start_is_a_no_op_for_that_cursor(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        self.assertTrue(mc.handle_delete('backspace'))
        self.assertEqual(mc.buffer.text, 'acd')
        self.assertEqual(mc.buffer.get_iter_at_mark(mc.buffer.get_insert()).get_offset(), 0)
        self.assertEqual(self.cursor_offsets(mc), [1])

    def test_delete_at_the_buffer_end_is_a_no_op_for_that_cursor(self):
        mc = self.make('abcd', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 4))
        self.assertTrue(mc.handle_delete('delete'))
        self.assertEqual(mc.buffer.text, 'acd')
        self.assertEqual(self.cursor_offsets(mc), [3])

    def test_backspace_over_a_selection_removes_the_whole_range(self):
        mc = self.make('abcd', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertTrue(mc.handle_delete('backspace'))
        self.assertEqual(mc.buffer.text, 'ad')

    def test_column_mode_delete_skips_the_primary_caret(self):
        mc = self.make('abcd\nefgh', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 1), self.iter_at(mc, 6))
        self.assertTrue(mc.handle_delete('backspace'))
        self.assertEqual(mc.buffer.text, 'bcd\nfgh')


# --------------------------------------------------------------------------
# 偏好设置门控（actions 层）
# --------------------------------------------------------------------------

_DEFAULT_PREFS = {
    'multicursor_enabled': True,
    'multicursor_alt_click': True,
    'multicursor_alt_drag': True,
    'multicursor_select_next': True,
    'multicursor_select_all': True,
    'multicursor_add_above': True,
    'multicursor_add_below': True,
    'multicursor_escape_clear': True,
    'multicursor_multiedit': True,
}

# make_actions(document=...) 的哨兵：None 是「没有活动文档」的有效取值，
# 不能与「未传参」混同。
_UNSET = object()


class ActionGatingTest(unittest.TestCase):
    '''每个多光标动作都必须先过总开关 + 自己的子开关。

    Escape 这条尤其重要：ShortcutControllerDocument 与 document_controller
    的 key_controller 同为 source_view 上的 CAPTURE 控制器且前者挂载更晚，
    同相位按挂载逆序执行，actions.clear_multi_cursor 先于 on_keypress 看到
    Escape——它不门控，「Escape clears extra cursors」开关就会被架空。
    '''

    # (actions 方法, 它门控的子开关, 多光标对象上被记录下来的调用名)
    GATED_ACTIONS = (
        ('select_next_occurrence', 'multicursor_select_next',
         'select_next_occurrence'),
        ('select_all_occurrences', 'multicursor_select_all',
         'select_all_occurrences'),
        ('add_cursor_above', 'multicursor_add_above', 'add_cursor_above'),
        ('add_cursor_below', 'multicursor_add_below', 'add_cursor_below'),
        ('clear_multi_cursor', 'multicursor_escape_clear', 'clear_all'),
    )

    def make_actions(self, multicursor=None, document=_UNSET, **overrides):
        values = dict(_DEFAULT_PREFS)
        values.update(overrides)
        if document is _UNSET:
            document = _FakeDocument(
                _FakeMultiCursor() if multicursor is None else multicursor)
        return _Actions(_FakeSettings(values), _FakeWorkspace(document))

    def test_each_action_honours_its_own_switch(self):
        for method, switch, recorded in self.GATED_ACTIONS:
            for enabled in (True, False):
                with self.subTest(method=method, switch=switch, enabled=enabled):
                    mc = _FakeMultiCursor()
                    actions = self.make_actions(multicursor=mc, **{switch: enabled})
                    self.assertEqual(getattr(actions, method)(), enabled)
                    self.assertEqual(mc.calls, [recorded] if enabled else [])

    def test_each_action_honours_the_master_switch(self):
        for method, _switch, _recorded in self.GATED_ACTIONS:
            with self.subTest(method=method):
                mc = _FakeMultiCursor()
                actions = self.make_actions(multicursor=mc, multicursor_enabled=False)
                self.assertFalse(getattr(actions, method)())
                self.assertEqual(mc.calls, [])

    def test_escape_clears_in_column_mode_without_extra_cursors(self):
        mc = _FakeMultiCursor(multiple=False, column=True)
        actions = self.make_actions(multicursor=mc)
        self.assertTrue(actions.clear_multi_cursor())
        self.assertEqual(mc.calls, ['clear_all'])

    def test_escape_is_left_alone_without_any_extra_cursor(self):
        mc = _FakeMultiCursor(multiple=False, column=False)
        actions = self.make_actions(multicursor=mc)
        self.assertFalse(actions.clear_multi_cursor())
        self.assertEqual(mc.calls, [])

    def test_returns_false_without_an_active_document(self):
        actions = self.make_actions(document=None)
        for method, _switch, _recorded in self.GATED_ACTIONS:
            with self.subTest(method=method):
                self.assertFalse(getattr(actions, method)())

    def test_returns_false_before_multicursor_is_constructed(self):
        actions = self.make_actions(document=_FakeDocument(None))
        for method, _switch, _recorded in self.GATED_ACTIONS:
            with self.subTest(method=method):
                self.assertFalse(getattr(actions, method)())


if __name__ == '__main__':
    unittest.main()
