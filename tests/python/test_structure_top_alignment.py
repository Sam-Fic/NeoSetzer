#!/usr/bin/env python3
# coding: utf-8

import ast
import os
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


def _load_method(path, class_name, method_name, namespace=None):
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in class_node.body
                  if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = namespace or {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), path, 'exec'), namespace)
    return namespace[method_name]


_TOP_ALIGN_MARGIN = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', '_top_align_margin_px', {
        'FontManager': type('FontManager', (), {
            'get_line_height': staticmethod(lambda source_view: 28),
        }),
    })
_SCROLL_TO_TOP = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', 'scroll_cursor_to_top')
_SCROLL_TO_CENTER = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', 'scroll_cursor_to_center')
_SCROLL_WITH_CONTEXT = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', 'scroll_cursor_with_context')
_UNFOLD_FOR_REVEAL = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', 'unfold_for_reveal')
_REVEAL_LINE = _load_method(
    os.path.join(REPO, 'setzer/document/document.py'),
    'Document', 'reveal_line')
_STICKY_RESERVED_HEIGHT = _load_method(
    os.path.join(REPO, 'setzer/document/sticky_scroll/sticky_scroll.py'),
    'StickyScroll', 'get_navigation_reserved_height', {
        'FontManager': type('FontManager', (), {
            'get_line_height': staticmethod(lambda source_view: 28),
        }),
    })
_STRUCTURE_ROW_ACTIVATED = _load_method(
    os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/structure.py'),
    'StructureSection', 'on_row_activated')
_LABEL_ROW_ACTIVATED = _load_method(
    os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/labels.py'),
    'LabelsSection', 'on_row_activated')
_TODO_JUMP = _load_method(
    os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/todos.py'),
    'TodosSection', 'jump_to_todo')
_JUMP_TO_DEFINITION = _load_method(
    os.path.join(REPO, 'setzer/workspace/actions/actions.py'),
    'Actions', 'jump_to_definition')
_SECTION_CURSOR_LINE = _load_method(
    os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/structure.py'),
    'StructureSection', '_cursor_line')
_SECTION_VIEW_SCROLL = _load_method(
    os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/structure.py'),
    'StructureSection', 'on_view_scroll')


class _FakeIter:

    def __init__(self, label, calls):
        self.label = label
        self.calls = calls

    def copy(self):
        return _FakeIter(f'{self.label}-copy', self.calls)

    def backward_lines(self, count):
        self.calls.append(('backward-lines', self.label, count))

    def get_line(self):
        return 37


class _ScrolledWindow:

    def __init__(self, calls):
        self.calls = calls

    def set_kinetic_scrolling(self, enabled):
        self.calls.append(('kinetic', enabled))

    def get_allocated_height(self):
        return 700


class _StickyScroll:

    def __init__(self, calls, reserved_height):
        self.calls = calls
        self.reserved_height = reserved_height

    def get_navigation_reserved_height(self, line_number):
        self.calls.append(('sticky-height', line_number))
        return self.reserved_height


class _SourceView:

    def __init__(self, calls):
        self.calls = calls

    def scroll_to_mark(self, mark, within_margin, use_align, xalign, yalign):
        self.calls.append(('scroll-mark', mark, within_margin, use_align, xalign, yalign))

    def scroll_to_iter(self, text_iter, within_margin, use_align, xalign, yalign):
        self.calls.append(('scroll-iter', text_iter.label, within_margin, use_align, xalign, yalign))

    def grab_focus(self):
        self.calls.append(('focus',))


class _SourceBuffer:

    def __init__(self, calls):
        self.calls = calls
        self.cursor_iter = _FakeIter('cursor', calls)

    def get_insert(self):
        return 'insert-mark'

    def get_iter_at_mark(self, mark):
        self.calls.append(('get-iter-at-mark', mark))
        return self.cursor_iter

    def get_iter_at_offset(self, offset):
        self.calls.append(('get-iter-at-offset', offset))
        return _FakeIter('offset', self.calls)


class _Document:

    def __init__(self, calls):
        self.calls = calls
        self.source_view = _SourceView(calls)
        self.view = type('View', (), {
            'scrolled_window': _ScrolledWindow(calls),
            'source_view': self.source_view,
        })()
        self.source_buffer = _SourceBuffer(calls)

    def place_cursor(self, line_number, offset=0):
        self.calls.append(('cursor', line_number))

    # 跳转一律走 Document 上的折叠感知漏斗；假文档没有 code_folding，
    # unfold_for_reveal 直接早退，记录下来的序列仍是「落光标 → 滚动」。
    unfold_for_reveal = _UNFOLD_FOR_REVEAL
    reveal_line = _REVEAL_LINE
    TOP_ALIGN_READING_LINES = 1
    _top_align_margin_px = _TOP_ALIGN_MARGIN
    scroll_cursor_to_top = _SCROLL_TO_TOP
    scroll_cursor_to_center = _SCROLL_TO_CENTER
    scroll_cursor_with_context = _SCROLL_WITH_CONTEXT


class _ReferenceDocument(_Document):

    def __init__(self, calls, text):
        _Document.__init__(self, calls)
        self.text = text

    def is_latex_document(self):
        return True

    def get_all_text(self):
        return self.text


class _Workspace:

    def __init__(self, document, calls):
        self.document = document
        self.active_document = document
        self.calls = calls
        self.open_result = document

    def get_active_document(self):
        return self.active_document

    def set_active_document(self, document):
        self.calls.append(('activate', document))
        self.active_document = document

    def open_document_by_filename(self, filename):
        self.calls.append(('open', filename))
        return self.open_result


def _section(data_provider):
    return type('Section', (), {'data_provider': data_provider})()


class StructureTopAlignmentTest(unittest.TestCase):

    def test_scroll_cursor_to_top_uses_explicit_vertical_top_alignment(self):
        calls = []
        document = _Document(calls)

        document.scroll_cursor_to_top()

        self.assertEqual(calls, [
            ('get-iter-at-mark', 'insert-mark'),
            ('kinetic', False),
            ('scroll-mark', 'insert-mark', 0.0, True, 0.0, 28 / 700),
            ('kinetic', True),
        ])

    def test_scroll_cursor_to_top_reserves_actual_sticky_header_height(self):
        calls = []
        document = _Document(calls)
        document.sticky_scroll = _StickyScroll(calls, 84)
        document.scroll_cursor_to_top()


        self.assertEqual(calls, [
            ('get-iter-at-mark', 'insert-mark'),
            ('sticky-height', 37),
            ('kinetic', False),
            ('scroll-mark', 'insert-mark', 0.0, True, 0.0,
             (84 + 28) / 700),
            ('kinetic', True),
        ])

    def test_sticky_reservation_adds_one_reading_line_after_headers(self):
        sticky_scroll = type('StickyScroll', (), {
            'visible': True,
            'source_view': object(),
            '_find_sections_for_line': lambda self, line: (['chapter', 'section'], None),
        })()

        self.assertEqual(_STICKY_RESERVED_HEIGHT(sticky_scroll, 37), 84)
        self.assertEqual(_STICKY_RESERVED_HEIGHT(sticky_scroll, 37, 2), 112)

    def test_sticky_reservation_is_zero_without_active_headers_or_visibility(self):
        no_headers = type('StickyScroll', (), {
            'visible': True,
            'source_view': object(),
            '_find_sections_for_line': lambda self, line: ([], None),
        })()
        disabled = type('StickyScroll', (), {
            'visible': False,
            'source_view': object(),
            '_find_sections_for_line': lambda self, line: (['section'], None),
        })()

        self.assertEqual(_STICKY_RESERVED_HEIGHT(no_headers, 37), 0)
        self.assertEqual(_STICKY_RESERVED_HEIGHT(disabled, 37), 0)

    def test_scroll_cursor_to_center_uses_explicit_center_alignment(self):
        # xalign=0.5（水平居中），不是 0.0：0.0 会把光标列顶到视口左缘，
        # 光标在行中间时其左侧文字被横向滚出屏幕（反向同步后行首被裁）。
        calls = []
        document = _Document(calls)

        document.scroll_cursor_to_center()

        self.assertEqual(calls, [
            ('kinetic', False),
            ('scroll-mark', 'insert-mark', 0.0, True, 0.5, 0.5),
            ('kinetic', True),
        ])

    def test_scroll_cursor_with_context_anchors_two_lines_before_cursor(self):
        calls = []
        document = _Document(calls)

        document.scroll_cursor_with_context()

        self.assertEqual(calls, [
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.0),
            ('kinetic', True),
        ])

    def test_scroll_cursor_with_context_reserves_sticky_headers_at_anchor(self):
        calls = []
        document = _Document(calls)
        document.sticky_scroll = _StickyScroll(calls, 84)
        document.scroll_cursor_with_context()


        self.assertEqual(calls, [
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('sticky-height', 37),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.12),
            ('kinetic', True),
        ])

    def test_structure_sidebar_formats_titles_from_parser_number_metadata(self):
        with open(
                os.path.join(REPO, 'setzer/workspace/sidebar/document_structure_page/structure.py'),
                encoding='utf-8') as source_file:
            source = source_file.read()
        self.assertIn('from setzer.document.parser.structure_numbering import format_structure_title', source)
        self.assertIn("document.parser.symbols.get('block_metadata', {})", source)
        self.assertIn("metadata.get(section['offset_start'], {}).get('number')", source)
        self.assertIn('format_structure_title(title, number)', source)

    def test_structure_activation_places_cursor_then_aligns_heading_to_top(self):
        calls = []
        document = _Document(calls)
        workspace = _Workspace(document, calls)
        section = _section(type('Provider', (), {'workspace': workspace})())
        row = type('Row', (), {
            'item_data': {'item': [document, 37, 'view-list-symbolic', 'Results']},
        })()

        _STRUCTURE_ROW_ACTIVATED(section, row)

        self.assertEqual(calls, [
            ('activate', document),
            ('cursor', 37),
            ('get-iter-at-mark', 'insert-mark'),
            ('kinetic', False),
            ('scroll-mark', 'insert-mark', 0.0, True, 0.0, 28 / 700),
            ('kinetic', True),
            ('focus',),
        ])

    def test_label_activation_uses_context_scroll(self):
        calls = []
        document = _Document(calls)
        workspace = _Workspace(document, calls)
        section = _section(type('Provider', (), {'workspace': workspace})())
        row = type('Row', (), {'item_data': ['fig:workflow', 123, document]})()

        _LABEL_ROW_ACTIVATED(section, row)

        self.assertEqual(calls, [
            ('get-iter-at-offset', 123),
            ('activate', document),
            ('cursor', 37),
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.0),
            ('kinetic', True),
            ('focus',),
        ])

    def test_todo_activation_uses_context_scroll(self):
        calls = []
        document = _Document(calls)
        workspace = _Workspace(document, calls)
        section = _section(type('Provider', (), {'workspace': workspace})())

        _TODO_JUMP(section, ['Rewrite conclusion', 456, document])

        self.assertEqual(calls, [
            ('get-iter-at-offset', 456),
            ('activate', document),
            ('cursor', 37),
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.0),
            ('kinetic', True),
            ('focus',),
        ])

    def test_reference_jump_uses_context_scroll_in_current_document(self):
        calls = []
        document = _ReferenceDocument(calls, 'Before\n\\label{fig:workflow}\nAfter')
        workspace = _Workspace(document, calls)
        workspace.open_documents = (document,)
        actions = type('Actions', (), {'workspace': workspace})()
        parameter = type('Parameter', (), {
            'get_string': lambda self: 'fig:workflow',
        })()

        _JUMP_TO_DEFINITION(actions, None, parameter)

        self.assertEqual(calls, [
            ('get-iter-at-offset', 7),
            ('cursor', 37),
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.0),
            ('kinetic', True),
            ('focus',),
        ])

    def test_reference_jump_uses_context_scroll_after_switching_document(self):
        calls = []
        source_document = _ReferenceDocument(calls, 'A reference without a definition')
        target_document = _ReferenceDocument(calls, 'Before\n\\label{fig:workflow}\nAfter')
        workspace = _Workspace(source_document, calls)
        workspace.open_documents = (source_document, target_document)
        actions = type('Actions', (), {'workspace': workspace})()
        parameter = type('Parameter', (), {
            'get_string': lambda self: 'fig:workflow',
        })()

        _JUMP_TO_DEFINITION(actions, None, parameter)

        self.assertEqual(calls, [
            ('activate', target_document),
            ('get-iter-at-offset', 7),
            ('cursor', 37),
            ('get-iter-at-mark', 'insert-mark'),
            ('backward-lines', 'cursor-copy', 2),
            ('kinetic', False),
            ('scroll-iter', 'cursor-copy', 0.0, True, 0.0, 0.0),
            ('kinetic', True),
            ('focus',),
        ])

    def _method_calls(self, path, class_name, method_name):
        with open(path, encoding='utf-8') as source_file:
            tree = ast.parse(source_file.read())
        class_node = next(node for node in tree.body
                          if isinstance(node, ast.ClassDef) and node.name == class_name)
        method = next(node for node in class_node.body
                      if isinstance(node, ast.FunctionDef) and node.name == method_name)
        return [node for node in ast.walk(method)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]

    def _attrs(self, calls):
        return [node.func.attr for node in calls]

    def test_jump_to_definition_has_no_onscreen_navigation_branch(self):
        calls = self._method_calls(
            os.path.join(REPO, 'setzer/workspace/actions/actions.py'),
            'Actions', 'jump_to_definition')
        # 三个分支（当前文档 / 已打开的 include / 未打开但磁盘索引命中的
        # include）都收口到漏斗，滚动模式由漏斗内部决定
        self.assertEqual(self._attrs(calls).count('reveal_line'), 3)
        self.assertNotIn('scroll_cursor_with_context', self._attrs(calls))
        self.assertNotIn('scroll_cursor_onscreen', self._attrs(calls))

    def test_go_to_line_and_build_log_use_centered_navigation(self):
        targets = (
            (os.path.join(REPO, 'setzer/workspace/actions/actions.py'),
             'Actions', 'go_to_line_callback'),
            (os.path.join(REPO, 'setzer/workspace/build_log/build_log_controller.py'),
             'BuildLogPanelController', 'on_row_activated'),
        )
        for path, class_name, method_name in targets:
            calls = self._method_calls(path, class_name, method_name)
            centered = [node for node in calls
                        if node.func.attr == 'reveal_line' and
                        any(keyword.arg == 'mode' and
                            isinstance(keyword.value, ast.Constant) and
                            keyword.value.value == 'center' for keyword in node.keywords)]
            self.assertTrue(centered, f'{class_name}.{method_name} 未以居中模式走定位漏斗')
            self.assertNotIn('scroll_cursor_to_center', self._attrs(calls),
                             f'{class_name}.{method_name} 仍手搓滚动')
            self.assertNotIn('scroll_cursor_onscreen', self._attrs(calls),
                             f'{class_name}.{method_name}')

    def test_unopenable_include_stops_before_cursor_or_scroll_access(self):
        calls = []
        document = _Document(calls)
        workspace = _Workspace(document, calls)
        workspace.open_result = None
        section = _section(type('Provider', (), {'workspace': workspace})())
        row = type('Row', (), {
            'item_data': {'item': [None, 0, 'text-x-generic-symbolic', '/missing.tex']},
        })()

        _STRUCTURE_ROW_ACTIVATED(section, row)

        self.assertEqual(calls, [('open', '/missing.tex')])


class _ScrollIter:

    def __init__(self, line):
        self.line = line

    def get_line(self):
        return self.line


class _ScrollBuffer:

    def __init__(self, cursor_line):
        self.cursor_line = cursor_line

    def get_property(self, name):
        return 0

    def get_iter_at_offset(self, offset):
        return _ScrollIter(self.cursor_line)


class _ScrollSourceView:

    def __init__(self, lines_at_y):
        self.lines_at_y = lines_at_y

    def get_line_at_y(self, y):
        return _ScrollIter(self.lines_at_y[y]), 0


class _ScrollAdjustment:

    def __init__(self, value, page_size):
        self.value = value
        self.page_size = page_size

    def get_value(self):
        return self.value

    def get_page_size(self):
        return self.page_size


class _ScrollSection:

    _cursor_line = _SECTION_CURSOR_LINE
    on_view_scroll = _SECTION_VIEW_SCROLL

    def __init__(self, document):
        self._scroll_document = document
        self.highlighted = []

    def highlight_current_section(self, line_number, document):
        self.highlighted.append((line_number, document))


def _scroll_document(cursor_line, lines_at_y):
    source_view = _ScrollSourceView(lines_at_y)
    view = type('View', (), {'source_view': source_view})()
    return type('Document', (), {
        'view': view,
        'source_buffer': _ScrollBuffer(cursor_line),
    })()


class StructureScrollFollowTest(unittest.TestCase):

    def test_scroll_follows_first_visible_line_when_cursor_is_offscreen(self):
        document = _scroll_document(cursor_line=5, lines_at_y={200: 40, 800: 55})
        section = _ScrollSection(document)

        section.on_view_scroll(_ScrollAdjustment(200, 600))

        self.assertEqual(section.highlighted, [(40, document)])

    def test_scroll_keeps_cursor_section_while_cursor_stays_visible(self):
        document = _scroll_document(cursor_line=45, lines_at_y={200: 40, 800: 55})
        section = _ScrollSection(document)

        section.on_view_scroll(_ScrollAdjustment(200, 600))

        self.assertEqual(section.highlighted, [(45, document)])

    def test_scroll_falls_back_to_first_visible_line_without_page_size(self):
        document = _scroll_document(cursor_line=45, lines_at_y={200: 40})
        section = _ScrollSection(document)

        section.on_view_scroll(_ScrollAdjustment(200, 0))

        self.assertEqual(section.highlighted, [(40, document)])


if __name__ == '__main__':
    unittest.main()
