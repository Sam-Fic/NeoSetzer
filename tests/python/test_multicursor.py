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
import contextlib
import pathlib
import unittest
from collections import deque
from types import SimpleNamespace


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

    def forward_line(self):
        newline = self.buffer.text.find('\n', self.offset)
        if newline == -1:
            return False
        self.offset = newline + 1
        return True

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
    '''GtkTextBuffer 的 mark / 选区 / 编辑 / 撤销子集。

    mark 重力语义照 GTK 实现：插入时 right-gravity（left_gravity=False）的
    mark 落到新文本之后，left-gravity 的留在原位；删除时落在 [start, end]
    内的 mark 一律塌到 start。

    撤销栈同样照实测行为建模（本机真实 GtkSource 5.18 探针验证）：undo 只还原
    文本，mark 靠重力自动回位，主 caret 落到编辑点，自定义 mark 的增删不进栈。
    所以这里撤销的是「文本操作」，不会把 MultiCursor 删掉的 anchor 还回来。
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
        self.handlers = {}
        self._next_handler_id = 0
        self.undo_stack = []
        self.redo_stack = []
        self._pending_group = []
        self._action_depth = 0
        self._applying = False

    # --- signals ---

    def connect(self, signal, handler):
        self._next_handler_id += 1
        self.handlers[self._next_handler_id] = (signal, handler)
        return self._next_handler_id

    def disconnect(self, handler_id):
        self.handlers.pop(handler_id, None)

    def _emit(self, signal):
        for name, handler in self.handlers.values():
            if name == signal:
                handler(self)

    # --- undo stack ---

    def _record(self, kind, start, end, text):
        if self._applying:
            return
        op = (kind, start, end, text)
        if self._action_depth == 0:
            # 组外编辑：独立成一个撤销单元（生产里由 Document 的 user-action
            # 分组兜底，摘出来单测的 MultiCursor 不经过那条路径）。
            self.undo_stack.append([op])
            return
        self._pending_group.append(op)

    @staticmethod
    def _inverse(op):
        kind, start, end, text = op
        if kind == 'insert':
            return ('delete', start, end, text)
        return ('insert', start, start, text)

    def undo(self):
        # RUN_LAST：处理器先跑，真正的还原在其后（与 GtkSource 一致）
        self._emit('undo')
        if not self.undo_stack:
            return
        group = self.undo_stack.pop()
        self._applying = True
        try:
            for op in reversed(group):
                self._apply(self._inverse(op))
        finally:
            self._applying = False
        self.redo_stack.append(group)

    def redo(self):
        self._emit('redo')
        if not self.redo_stack:
            return
        group = self.redo_stack.pop()
        self._applying = True
        try:
            for op in group:
                self._apply(op)
        finally:
            self._applying = False
        self.undo_stack.append(group)

    def _apply(self, op):
        kind, start, end, text = op
        if kind == 'insert':
            self.insert(self.get_iter_at_offset(start), text)
        else:
            self.delete(self.get_iter_at_offset(start),
                        self.get_iter_at_offset(end))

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
        self._action_depth += 1

    def end_user_action(self):
        self.end_count += 1
        self._action_depth = max(self._action_depth - 1, 0)
        if self._action_depth == 0 and self._pending_group:
            self.undo_stack.append(self._pending_group)
            self._pending_group = []

    def insert(self, text_iter, text):
        position = text_iter.get_offset()
        self._record('insert', position, position + len(text), text)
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
        self._record('delete', start, end, self.text[start:end])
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


class _Source:
    '''GLib.Source 的 remove：只把 idle 从待执行队列里摘掉。'''

    @staticmethod
    def remove(source_id):
        _FakeGLib.removed.add(source_id)


class _FakeGLib:
    '''GLib 替身：idle_add 只记账，由测试显式 drain。

    这顺带验证了重建确实被推迟——undo 信号是 RUN_LAST，处理器跑的时候撤销还没
    发生，同步重建 mark 会读到旧文本。
    '''

    idles = []
    removed = set()
    _next_id = 1

    Source = _Source

    @classmethod
    def reset(cls):
        cls.idles = []
        cls.removed = set()
        cls._next_id = 1

    @classmethod
    def idle_add(cls, func):
        source_id = cls._next_id
        cls._next_id += 1
        cls.idles.append((source_id, func))
        return source_id

    @classmethod
    def drain(cls):
        pending = [(i, f) for (i, f) in cls.idles if i not in cls.removed]
        cls.idles = []
        cls.removed = set()
        for _source_id, func in pending:
            func()


class _FakeActionRefresher:

    def __init__(self):
        self.refresh_count = 0

    def update_actions(self):
        self.refresh_count += 1


class _FakeServiceLocator:
    '''附加选区变化要能通知 actions 刷新菜单敏感态。'''

    workspace = type('W', (), {'actions': _FakeActionRefresher()})()

    @classmethod
    def get_workspace(cls):
        return cls.workspace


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
    'shutdown',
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
    'has_any_selection',
    '_notify_state_changed',
    '_selection_ranges',
    '_cursor_line_numbers',
    '_line_bounds',
    'get_selection_texts',
    'cut_selections',
    '_delete_line',
    '_record_consumed_selections',
    '_forget_consumed',
    '_on_buffer_undo',
    '_on_buffer_redo',
    '_queue_resync',
    '_resync_after_undo_redo',
    '_cursor_rows',
    '_restore_consumed_selections',
    '_drop_consumed_restorations',
    '_attach_selection',
    '_sync_selection_tags',
)

_MULTICURSOR_METHODS = _load_methods(
    MULTICURSOR_SRC, 'MultiCursor', _MULTICURSOR_METHOD_NAMES,
    {'GtkSource': _FakeGtkSource, 'ColorManager': _FakeColorManager,
     'GLib': _FakeGLib, 'ServiceLocator': _FakeServiceLocator})


class _FakeController:
    '''只暴露 actions 层要读的那一条链：controller.ime_preedit.is_composing。'''

    def __init__(self, ime_composing):
        self.ime_preedit = type('Tracker', (), {'is_composing': ime_composing})()


class _FakeImePreedit:
    '''setzer.document.ime_preedit 的 gi-free 替身。

    读法与真实实现同构（document.controller.ime_preedit.is_composing）；真
    tracker 的状态机由 tests/python/test_ime_preedit.py 覆盖，这里只提供
    actions 层需要的注入点。
    '''

    @staticmethod
    def is_composing(document):
        controller = getattr(document, 'controller', None)
        tracker = getattr(controller, 'ime_preedit', None)
        return bool(tracker is not None and tracker.is_composing)


_ACTION_METHOD_NAMES = (
    '_mc_enabled',
    '_get_active_multicursor',
    'clear_multi_cursor',
    'select_next_occurrence',
    'select_all_occurrences',
    'add_cursor_above',
    'add_cursor_below',
    '_active_multicursor',
    '_multicursor_multiedit',
    'copy',
    'cut',
)

_ACTION_METHODS = _load_methods(
    ACTIONS_SRC, 'Actions', _ACTION_METHOD_NAMES,
    {'ime_preedit': _FakeImePreedit})

_DOCUMENT_CONTROLLER_SRC = ROOT / 'setzer/document/document_controller.py'


class _FakeDocumentSettings:

    @staticmethod
    def get_effective_value(document, settings, key):
        return settings.get_value('preferences', key)


_DOCUMENT_CONTROLLER_METHODS = _load_methods(
    _DOCUMENT_CONTROLLER_SRC, 'DocumentController',
    ('_multi_cursor_indent',),
    {'DocumentSettings': _FakeDocumentSettings})


# --------------------------------------------------------------------------
# 被测对象
# --------------------------------------------------------------------------

class _FakeGroupDocument:
    '''user_action_group 的最小替身：只负责括起 buffer 的 begin/end_user_action。

    真实实现还会先关掉信号版打字组、抑制嵌套并做保存点对账；桩里的
    _FakeBuffer 没有那条链路，一次成组即可维持 begin/end 计数断言。名字与下方
    面向 actions 的 _FakeDocument 分开，两者构造参数不同，不能混用。
    '''

    def __init__(self, buffer):
        self.buffer = buffer

    @contextlib.contextmanager
    def user_action_group(self):
        self.buffer.begin_user_action()
        try:
            yield
        finally:
            self.buffer.end_user_action()


class _MultiCursor:
    '''跳过真正的 __init__（它要挂 overlay / 连信号），只留方法依赖的状态。

    undo / redo 处理器由测试基类显式连到假 buffer，模拟生产里的 connect。
    '''

    def __init__(self, buffer):
        self.buffer = buffer
        # handle_insert / handle_delete / cut_selections 经 document 的
        # user_action_group 成组，桩得给出一个最小替身。
        self.document = _FakeGroupDocument(buffer)
        self.cursors = []
        self._tag_counter = 0
        self._column_mode = False
        self._draw_area = _FakeDrawingArea()
        self._search_context = None
        self._consumed = deque(maxlen=200)
        self._resync_queue = deque()
        self._resync_idle_id = None
        # shutdown() 需要的清理对象：真实 __init__ 会挂 overlay、滚动与尺寸观察器
        self._overlay = None
        self._scroll_handlers = []
        self._document_view = SimpleNamespace(remove_size_observer=lambda cb: None)
        self._changed_handler = None
        self._undo_handler = None
        self._redo_handler = None


for _name in _MULTICURSOR_METHOD_NAMES:
    setattr(_MultiCursor, _name, _MULTICURSOR_METHODS[_name])


class _FakeSettings:

    def __init__(self, values):
        self.values = dict(values)

    def get_value(self, section, key):
        return self.values.get(key, False)


class _FakeMultiCursor:
    '''只记录调用：用于验证 actions 层的设置门控与剪贴板取数。'''

    def __init__(self, multiple=True, column=False, texts=(), cut_text=None,
                 has_selection=True):
        self.multiple = multiple
        self.column = column
        self.calls = []
        self.texts = list(texts)
        self.cut_text = cut_text
        self.selection = has_selection

    def has_multiple_cursors(self):
        return self.multiple

    def is_column_mode(self):
        return self.column

    def has_any_selection(self):
        return self.selection

    def get_selection_texts(self):
        self.calls.append('get_selection_texts')
        return self.texts

    def cut_selections(self):
        self.calls.append('cut_selections')
        return self.cut_text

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


class _FakeClipboard:

    def __init__(self):
        self.set_values = []

    def set(self, text):
        self.set_values.append(text)


class _FakeClipboardSourceView:

    def __init__(self):
        self.clipboard = _FakeClipboard()
        self.emitted = []

    def get_clipboard(self):
        return self.clipboard

    def emit(self, signal_name):
        self.emitted.append(signal_name)


class _FakeDocument:

    def __init__(self, multicursor, ime_composing=False):
        self.multicursor = multicursor
        self.source_view = _FakeClipboardSourceView()
        self.closed_groups = 0
        self.deleted = []
        # DocumentController 同步构造 tracker；测试只需喂它要读的那个布尔。
        self.controller = _FakeController(ime_composing)

    def _close_undo_group(self):
        self.closed_groups += 1

    def delete_selection(self):
        self.deleted.append('delete_selection')

    def get_selected_text(self):
        return None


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

    def setUp(self):
        _FakeGLib.reset()
        _FakeServiceLocator.workspace.actions.refresh_count = 0

    def make(self, text, cursor=0):
        mc = _MultiCursor(_FakeBuffer(text, cursor))
        # 生产里由 MultiCursor.__init__ 连接并保存 handler id，桩跳过了
        # __init__，这里照它那样连并记下 id（shutdown 要靠 id 断开）。
        mc._undo_handler = mc.buffer.connect('undo', mc._on_buffer_undo)
        mc._redo_handler = mc.buffer.connect('redo', mc._on_buffer_redo)
        return mc

    def undo(self, mc):
        '''撤销 + 排空 idle：重建只在 idle 里做，不在信号回调里同步做。'''
        mc.buffer.undo()
        _FakeGLib.drain()

    def redo(self, mc):
        mc.buffer.redo()
        _FakeGLib.drain()

    def selected_ranges(self, mc):
        '''当前挂着选区的光标区间 [(start, end)]，按文档序。'''
        ranges = []
        for _cursor_mark, anchor_mark, _tag in mc.cursors:
            if anchor_mark is None:
                continue
            ranges.append((anchor_mark.offset, _cursor_mark.offset))
        return sorted(ranges)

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

    def test_adjacent_selections_are_not_merged(self):
        mc = self.make('foofoo', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 0), self.iter_at(mc, 3))
        self.assertTrue(mc.select_all_occurrences())
        self.assertTrue(mc.handle_insert('x'))
        self.assertEqual(mc.buffer.text, 'xx')

    def test_caret_on_a_selection_edge_is_merged(self):
        mc = self.make('abcd', cursor=0)
        mc.buffer.select_range(self.iter_at(mc, 1), self.iter_at(mc, 3))
        mc.add_cursor_at_iter(self.iter_at(mc, 3))
        self.assertTrue(mc.handle_insert('X'))
        self.assertEqual(mc.buffer.text, 'aXd')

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


class _IndentDocument(_FakeGroupDocument):

    def __init__(self, buffer, settings, multicursor):
        super().__init__(buffer)
        self.multicursor = multicursor
        self.source_buffer = buffer
        self.settings = settings

    def get_line(self, line_number):
        return self.buffer.text.split('\n')[line_number]


class _IndentController:

    def __init__(self, document):
        self.document = document


_IndentController._multi_cursor_indent = \
    _DOCUMENT_CONTROLLER_METHODS['_multi_cursor_indent']


class MultiCursorIndentLineRangeTest(_MultiCursorTestCase):

    def controller(self, text, start, end):
        mc = self.make(text, cursor=start)
        buffer = mc.buffer
        buffer.select_range(buffer.get_iter_at_offset(end),
                            buffer.get_iter_at_offset(start))
        settings = _FakeSettings({
            'spaces_instead_of_tabs': True,
            'tab_width': 2,
        })
        document = _IndentDocument(buffer, settings, mc)
        return _IndentController(document), buffer

    def test_selection_ending_at_column_zero_does_not_indent_next_line(self):
        controller, buffer = self.controller('abc\ndef\n', 1, 4)

        controller._multi_cursor_indent()

        self.assertEqual(buffer.text, '  abc\ndef\n')

    def test_selection_ending_inside_line_indents_that_line(self):
        controller, buffer = self.controller('abc\ndef\n', 1, 5)

        controller._multi_cursor_indent()

        self.assertEqual(buffer.text, '  abc\n  def\n')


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

    def make_actions(self, multicursor=None, document=_UNSET, ime_composing=False,
                     **overrides):
        values = dict(_DEFAULT_PREFS)
        values.update(overrides)
        if document is _UNSET:
            document = _FakeDocument(
                _FakeMultiCursor() if multicursor is None else multicursor,
                ime_composing=ime_composing)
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

    def test_escape_is_left_to_the_input_method_while_composing(self):
        r'''组字中按 Esc 是「取消组字」。本动作先于 on_keypress 的 IME 闸门
        看到 Escape（同相位挂载逆序），所以让路必须做在这里，光给 on_keypress
        加闸门挡不住。'''
        mc = _FakeMultiCursor()
        actions = self.make_actions(multicursor=mc, ime_composing=True)

        self.assertFalse(actions.clear_multi_cursor())
        self.assertEqual(mc.calls, [])

    def test_chord_actions_are_not_gated_by_composition(self):
        r'''Ctrl 系和弦仍归编辑器：组字中照样能加选区、加列光标。'''
        for method, recorded in (
                ('select_next_occurrence', 'select_next_occurrence'),
                ('add_cursor_above', 'add_cursor_above')):
            with self.subTest(method=method):
                mc = _FakeMultiCursor()
                actions = self.make_actions(multicursor=mc, ime_composing=True)
                self.assertTrue(getattr(actions, method)())
                self.assertEqual(mc.calls, [recorded])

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


# --------------------------------------------------------------------------
# 跨光标剪贴板（MultiCursor 侧取数与剪切）
# --------------------------------------------------------------------------

class ClipboardCopyTest(_MultiCursorTestCase):
    '''Ctrl+C 的取数契约：有选区拼选区，全无选区时取各光标所在整行。'''

    def test_selections_are_joined_in_document_order(self):
        mc = self.make('one two three', cursor=13)
        mc.add_cursor_with_selection(self.iter_at(mc, 0), self.iter_at(mc, 3))
        mc.add_cursor_with_selection(self.iter_at(mc, 8), self.iter_at(mc, 13))
        self.assertEqual(mc.get_selection_texts(), ['one', 'three'])

    def test_overlapping_selections_are_merged_once(self):
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 4))
        mc.add_cursor_with_selection(self.iter_at(mc, 2), self.iter_at(mc, 5))
        self.assertEqual(mc.get_selection_texts(), ['bcde'])

    def test_bare_cursors_copy_their_whole_lines(self):
        mc = self.make('aaa\nbbb\nccc', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 5))
        mc.add_cursor_at_iter(self.iter_at(mc, 9))
        self.assertEqual(mc.get_selection_texts(), ['aaa', 'bbb', 'ccc'])

    def test_two_cursors_on_one_line_copy_that_line_once(self):
        mc = self.make('aaa\nbbb', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 2))
        self.assertEqual(mc.get_selection_texts(), ['aaa'])

    def test_column_mode_skips_the_primary_caret_line(self):
        mc = self.make('aaa\nbbb\nccc', cursor=1)
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 5))
        self.assertEqual(mc.get_selection_texts(), ['a', 'b'])

    def test_has_any_selection_sees_tag_only_selections(self):
        mc = self.make('abcdef', cursor=0)
        self.assertFalse(mc.has_any_selection())
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertTrue(mc.has_any_selection())

    def test_extra_selection_asked_actions_to_refresh(self):
        '''附加选区不发 notify::has-selection，得自己通知，否则菜单一直灰置。'''
        mc = self.make('abcdef', cursor=0)
        mc.add_cursor_with_selection(self.iter_at(mc, 1), self.iter_at(mc, 3))
        self.assertGreater(_FakeServiceLocator.workspace.actions.refresh_count, 0)


class MultiCutTest(_MultiCursorTestCase):
    '''Ctrl+X 与复制对称：一个 user-action 删掉所有区段。'''

    def test_cut_removes_every_selection_and_returns_the_text(self):
        mc = self.make('one two three', cursor=13)
        mc.add_cursor_with_selection(self.iter_at(mc, 0), self.iter_at(mc, 3))
        mc.add_cursor_with_selection(self.iter_at(mc, 8), self.iter_at(mc, 13))
        self.assertEqual(mc.cut_selections(), 'one\nthree')
        self.assertEqual(mc.buffer.text, ' two ')
        self.assert_user_actions_balanced(mc)
        self.assertEqual(self.anchor_offsets(mc), [None, None])

    def test_cut_with_bare_cursors_removes_whole_lines(self):
        mc = self.make('aaa\nbbb\nccc', cursor=1)
        mc.add_cursor_at_iter(self.iter_at(mc, 5))
        self.assertEqual(mc.cut_selections(), 'aaa\nbbb')
        self.assertEqual(mc.buffer.text, 'ccc')

    def test_cutting_the_last_line_swallows_the_preceding_newline(self):
        mc = self.make('aaa\nbbb\nccc', cursor=5)
        mc.add_cursor_at_iter(self.iter_at(mc, 9))
        self.assertEqual(mc.cut_selections(), 'bbb\nccc')
        self.assertEqual(mc.buffer.text, 'aaa')

    def test_cut_without_cursor_state_is_a_no_op(self):
        mc = self.make('abc', cursor=0)
        self.assertIsNone(mc.cut_selections())
        self.assertEqual((mc.buffer.begin_count, mc.buffer.end_count), (0, 0))

    def test_cut_on_empty_lines_keeps_the_text(self):
        """光标全在空行上：没有东西可剪，也不该白清空剪贴板。"""
        mc = self.make('\n', cursor=0)
        mc.add_cursor_at_iter(self.iter_at(mc, 1))
        self.assertIsNone(mc.cut_selections())
        self.assertEqual(mc.buffer.text, '\n')
        self.assertEqual((mc.buffer.begin_count, mc.buffer.end_count), (0, 0))


# --------------------------------------------------------------------------
# 撤销 / 重做后的状态重同步
# --------------------------------------------------------------------------

class UndoResyncTest(_MultiCursorTestCase):
    '''维护者的 repro：多光标打字盖过选区 → Ctrl+Z → 再打字必须替换而非追加。

    GtkSource 的撤销只还原文本：实测 mark 会靠重力自动回位，但
    _consume_selections 删掉的 anchor 回不来，所以回填得由这里做，且只在文本
    确实原样重现时才动（不数撤销步，避免被搜索替换 / 外部重载错位带偏）。
    '''

    def make_selected(self):
        mc = self.make('one two three', cursor=13)
        mc.add_cursor_with_selection(self.iter_at(mc, 4), self.iter_at(mc, 7))
        return mc

    def test_typing_consumes_the_selection(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        self.assertEqual(self.anchor_offsets(mc), [None])
        self.assertEqual(mc.buffer.text, 'one X threeX')

    def test_undo_brings_the_selection_back(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        self.undo(mc)
        self.assertEqual(mc.buffer.text, 'one two three')
        self.assertEqual(self.selected_ranges(mc), [(4, 7)])
        self.assertEqual(mc.buffer.applied_tags[-1][1:], (4, 7))

    def test_typing_after_undo_replaces_instead_of_appending(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        self.undo(mc)
        mc.handle_insert('Y')
        self.assertEqual(mc.buffer.text, 'one Y threeY')

    def test_redo_consumes_the_selection_again(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        self.undo(mc)
        self.redo(mc)
        self.assertEqual(mc.buffer.text, 'one X threeX')
        self.assertEqual(self.anchor_offsets(mc), [None])

    def test_undo_of_an_unrelated_edit_invents_no_selection(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        mc.buffer.begin_user_action()
        mc.buffer.insert(mc.buffer.get_end_iter(), '!')
        mc.buffer.end_user_action()
        self.undo(mc)
        self.assertEqual(mc.buffer.text, 'one X threeX')
        self.assertEqual(self.anchor_offsets(mc), [None])

    def test_restoration_waits_for_the_undo_to_finish(self):
        '''undo 信号是 RUN_LAST：此刻撤销还没发生，必须推到 idle。'''
        mc = self.make_selected()
        mc.handle_insert('X')
        mc.buffer.undo()
        self.assertEqual(self.anchor_offsets(mc), [None])
        _FakeGLib.drain()
        self.assertEqual(self.anchor_offsets(mc), [4])

    def test_cursors_collapsed_onto_one_offset_are_merged(self):
        mc = self.make('abcdef', cursor=0)
        first = mc.buffer.create_mark(None, self.iter_at(mc, 3), False)
        second = mc.buffer.create_mark(None, self.iter_at(mc, 3), False)
        mc.cursors.append((first, None, None))
        mc.cursors.append((second, None, None))
        mc._queue_resync('undo')
        _FakeGLib.drain()
        self.assertEqual(len(mc.cursors), 1)
        self.assertIn(second, mc.buffer.deleted_marks)

    def test_a_cursor_on_the_primary_caret_survives_resync(self):
        '''撤销会把主 caret 放到编辑点，与它重合的附加光标不能因此被吃掉。

        双份插入由 _collect_edit_ranges 的重叠区间合并挡掉，不靠删光标。
        '''
        mc = self.make('abcdef', cursor=2)
        cursor_mark = mc.buffer.create_mark(None, self.iter_at(mc, 2), False)
        mc.cursors.append((cursor_mark, None, None))
        mc._queue_resync('undo')
        _FakeGLib.drain()
        self.assertEqual(self.cursor_offsets(mc), [2])
        mc.handle_insert('X')
        self.assertEqual(mc.buffer.text, 'abXcdef')

    def test_zero_width_anchor_is_dropped_with_its_tag(self):
        mc = self.make('abcdef', cursor=0)
        cursor_mark = mc.buffer.create_mark(None, self.iter_at(mc, 3), False)
        anchor_mark = mc.buffer.create_mark(None, self.iter_at(mc, 3), True)
        tag = mc._add_selection_tag(self.iter_at(mc, 2), self.iter_at(mc, 3))
        mc.cursors.append((cursor_mark, anchor_mark, tag))
        mc._queue_resync('undo')
        _FakeGLib.drain()
        self.assertEqual(self.anchor_offsets(mc), [None])
        self.assertIn(anchor_mark, mc.buffer.deleted_marks)
        self.assertEqual(mc.buffer.tag_table.removed, [tag])

    def test_column_mode_exits_when_the_line_count_changes(self):
        mc = self.make('aaa\nbbb\nccc', cursor=0)
        mc.add_cursors_column(self.iter_at(mc, 0), self.iter_at(mc, 5))
        self.assertTrue(mc.is_column_mode())
        mc._queue_resync('undo')
        mc.buffer.text = 'aaa'
        _FakeGLib.drain()
        self.assertFalse(mc.is_column_mode())

    def test_clearing_cursors_forgets_pending_restorations(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        mc.clear_all()
        self.undo(mc)
        self.assertEqual(mc.cursors, [])

    def test_only_the_latest_record_per_cursor_survives(self):
        mc = self.make_selected()
        mc.handle_insert('X')
        self.undo(mc)
        mc.handle_insert('Y')
        self.assertEqual(len(mc._consumed), 1)
        self.undo(mc)
        self.assertEqual(self.selected_ranges(mc), [(4, 7)])

    def test_unrelated_redo_keeps_the_restored_selection(self):
        """重做的不是那次多光标编辑时，已还原的选区不该被顺手收掉。"""
        mc = self.make_selected()
        mc.handle_insert('X')
        self.undo(mc)
        self.assertEqual(self.anchor_offsets(mc), [4])
        mc._queue_resync('redo')
        _FakeGLib.drain()
        self.assertEqual(self.anchor_offsets(mc), [4])


# --------------------------------------------------------------------------
# 文档关闭
# --------------------------------------------------------------------------

class ShutdownTest(_MultiCursorTestCase):
    '''文档关闭后不得再有撤销回调去动已释放的 mark / tag。'''

    def test_shutdown_detaches_undo_and_redo_handlers(self):
        mc = self.make('one two three', cursor=13)
        mc.add_cursor_with_selection(self.iter_at(mc, 4), self.iter_at(mc, 7))
        mc.handle_insert('X')
        mc.shutdown()
        self.assertEqual(mc.buffer.handlers, {})
        self.assertEqual(mc.cursors, [])
        self.assertEqual(len(mc._consumed), 0)
        self.assertIsNone(mc._resync_idle_id)
        mc.buffer.undo()
        _FakeGLib.drain()
        self.assertEqual(mc.cursors, [])


# --------------------------------------------------------------------------
# actions 层的跨光标剪贴板
# --------------------------------------------------------------------------

class ClipboardActionTest(unittest.TestCase):
    '''win.copy / win.cut 在多光标下取全部光标，而不是只有主选区。'''

    def make_actions(self, multicursor, **overrides):
        values = dict(_DEFAULT_PREFS)
        values.update(overrides)
        document = _FakeDocument(multicursor)
        return _Actions(_FakeSettings(values), _FakeWorkspace(document)), document

    def test_copy_joins_every_selection(self):
        mc = _FakeMultiCursor(texts=['alpha', 'beta'])
        actions, document = self.make_actions(mc)
        actions.copy()
        self.assertEqual(document.source_view.clipboard.set_values, ['alpha\nbeta'])

    def test_copy_without_anything_selected_writes_nothing(self):
        mc = _FakeMultiCursor(texts=[])
        actions, document = self.make_actions(mc)
        actions.copy()
        self.assertEqual(document.source_view.clipboard.set_values, [])

    def test_copy_falls_back_to_the_primary_selection(self):
        mc = _FakeMultiCursor(multiple=False, column=False)
        actions, document = self.make_actions(mc)
        document.get_selected_text = lambda: 'primary-only'
        actions.copy()
        self.assertEqual(document.source_view.clipboard.set_values, ['primary-only'])

    def test_cut_uses_multi_cursor_and_closes_the_undo_group(self):
        mc = _FakeMultiCursor(cut_text='alpha\nbeta')
        actions, document = self.make_actions(mc)
        actions.cut()
        self.assertEqual(mc.calls, ['cut_selections'])
        self.assertEqual(document.source_view.clipboard.set_values, ['alpha\nbeta'])
        self.assertEqual(document.closed_groups, 1)

    def test_cut_without_anything_to_cut_does_nothing(self):
        mc = _FakeMultiCursor(cut_text=None)
        actions, document = self.make_actions(mc)
        actions.cut()
        self.assertEqual(document.source_view.clipboard.set_values, [])
        self.assertEqual(document.closed_groups, 0)

    def test_cut_falls_back_when_multiedit_is_disabled(self):
        mc = _FakeMultiCursor()
        actions, document = self.make_actions(mc, multicursor_multiedit=False)
        # 有主选区时退回删除选区；无选区则复制/剪切整行（另见 test_line_operations）。
        document.get_selected_text = lambda: 'primary-only'
        actions.cut()
        self.assertNotIn('cut_selections', mc.calls)
        self.assertEqual(document.deleted, ['delete_selection'])

    def test_copy_falls_back_when_multiedit_is_disabled(self):
        '''复制与剪切同源分流：关掉多点编辑后两者都退回主选区。'''
        mc = _FakeMultiCursor(texts=['alpha'])
        actions, document = self.make_actions(mc, multicursor_multiedit=False)
        document.get_selected_text = lambda: 'primary-only'
        actions.copy()
        self.assertEqual(mc.calls, [])
        self.assertEqual(document.source_view.clipboard.set_values, ['primary-only'])

    def test_master_switch_disables_the_multi_cursor_clipboard_path(self):
        mc = _FakeMultiCursor(texts=['alpha'])
        actions, document = self.make_actions(mc, multicursor_enabled=False)
        document.get_selected_text = lambda: 'primary-only'
        actions.copy()
        self.assertEqual(mc.calls, [])
        self.assertEqual(document.source_view.clipboard.set_values, ['primary-only'])


if __name__ == '__main__':
    unittest.main()
