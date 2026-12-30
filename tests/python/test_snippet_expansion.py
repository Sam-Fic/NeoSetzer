# coding: utf-8

import contextlib
import os
from types import MethodType, SimpleNamespace
import unittest

from setzer.snippets.snippet_expansion import (
    find_trigger_at_cursor, should_expand_on_tab, should_expand_shortcut)
from setzer.snippets.user_snippets import UserSnippet

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import Gdk, GLib, Gtk, GtkSource

    from setzer.document.document import Document
    from setzer.document.document_controller import DocumentController
    from setzer.document.document_viewgtk import DocumentView
    from setzer.document.snippet_expansion_controller import (
        SnippetExpansionController)
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gdk = GLib = Gtk = GtkSource = None
    Document = DocumentController = DocumentView = None
    SnippetExpansionController = None
    _IMPORT_ERROR = error


def make_snippet(trigger, body='body', shortcut=''):
    return UserSnippet(
        identifier='00000000-0000-0000-0000-000000000000',
        name=trigger,
        trigger=trigger,
        body=body,
        created_at='2026-12-06T00:00:00+00:00',
        updated_at='2026-12-06T00:00:00+00:00',
        shortcut=shortcut)


class FindTriggerTest(unittest.TestCase):

    def test_matches_trigger_at_line_start(self):
        match = find_trigger_at_cursor('ta', [make_snippet('ta')])

        self.assertIsNotNone(match)
        self.assertEqual(match.start_index, 0)
        self.assertEqual(match.snippet.trigger, 'ta')

    def test_matches_trigger_after_whitespace_or_open_punctuation(self):
        snippet = make_snippet('ta')

        for line, start in (('type ta', 5), ('(ta', 1), ('[ta', 1), ('{ta', 1), (',ta', 1)):
            with self.subTest(line=line):
                self.assertEqual(find_trigger_at_cursor(line, [snippet]).start_index, start)

    def test_rejects_trigger_inside_a_word(self):
        snippet = make_snippet('ta')

        for line in ('data', 'secta', 'x_ta', 'foo@ta', '2ta'):
            with self.subTest(line=line):
                self.assertIsNone(find_trigger_at_cursor(line, [snippet]))

    def test_cjk_text_counts_as_a_boundary(self):
        snippets = [make_snippet('ta'), make_snippet('\\tau')]

        # CJK 等非拉丁文字不参与拉丁单词构词，中文里直接敲 ta 就该展开。
        for line, start in (('中文ta', 2), ('日本語ta', 3), ('한국어ta', 3)):
            with self.subTest(line=line):
                self.assertEqual(
                    find_trigger_at_cursor(line, snippets).start_index, start)
        self.assertEqual(
            find_trigger_at_cursor('中文\\tau', snippets).snippet.trigger,
            '\\tau')

    def test_accented_latin_letters_still_block(self):
        self.assertIsNone(find_trigger_at_cursor('áta', [make_snippet('ta')]))

    def test_plain_trigger_does_not_hijack_a_command(self):
        self.assertIsNone(find_trigger_at_cursor('\\ta', [make_snippet('ta')]))

    def test_backslash_trigger_matches_as_a_whole(self):
        match = find_trigger_at_cursor('a \\tau', [make_snippet('\\tau')])

        self.assertIsNotNone(match)
        self.assertEqual(match.start_index, 2)

    def test_prefers_longest_trigger(self):
        snippets = [make_snippet('ta'), make_snippet('tau')]

        match = find_trigger_at_cursor('tau', snippets)

        self.assertIsNotNone(match)
        self.assertEqual(match.snippet.trigger, 'tau')
        self.assertEqual(match.start_index, 0)

    def test_trigger_matching_is_case_sensitive(self):
        snippets = [make_snippet('ta'), make_snippet('tau')]

        # LaTeX 里 \pi / \Pi、\tau / \Tau 都能是真实命令，大小写不能折叠。
        self.assertIsNone(find_trigger_at_cursor('TAU', snippets))
        self.assertIsNone(find_trigger_at_cursor('Ta', [make_snippet('ta')]))

    def test_case_variants_are_distinct_triggers(self):
        snippets = [make_snippet('pi', '\\pi'), make_snippet('Pi', '\\Pi')]

        self.assertEqual(find_trigger_at_cursor('pi', snippets).snippet.body, '\\pi')
        self.assertEqual(find_trigger_at_cursor('Pi', snippets).snippet.body, '\\Pi')
        self.assertIsNone(find_trigger_at_cursor('PI', snippets))

    def test_no_match_for_empty_or_too_short_text(self):
        self.assertIsNone(find_trigger_at_cursor('', [make_snippet('ta')]))
        self.assertIsNone(find_trigger_at_cursor('t', [make_snippet('ta')]))


class TabPrecedenceTest(unittest.TestCase):

    def test_expands_when_every_precondition_holds(self):
        self.assertTrue(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True))

    def test_any_blocker_prevents_expansion(self):
        cases = (
            {'enabled': False, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': False, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': True,
             'has_selection': False, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': True, 'multicursor_active': False, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': True, 'editable': True},
            {'enabled': True, 'has_match': True, 'defer_to_completion': False,
             'has_selection': False, 'multicursor_active': False, 'editable': False},
        )
        for case in cases:
            with self.subTest(case=case):
                self.assertFalse(should_expand_on_tab(**case))

    def test_ime_composition_blocks_expansion(self):
        self.assertFalse(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True,
            ime_composing=True))

    def test_literal_context_blocks_tab_expansion(self):
        # verbatim / lstlisting 里的 \tau 只是文本；Tab 不能把它展开成模板。
        self.assertFalse(should_expand_on_tab(
            enabled=True, has_match=True, defer_to_completion=False,
            has_selection=False, multicursor_active=False, editable=True,
            in_literal_context=True))

    def test_shortcut_expansion_ignores_autocomplete_and_switch(self):
        self.assertTrue(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=True, multicursor_active=False, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=True, editable=True))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=False))
        self.assertFalse(should_expand_shortcut(
            has_selection=False, multicursor_active=False, editable=True,
            ime_composing=True))


EQ_GUMMI_BODY = (
    '\\begin{equation*}\n'
    '\\begin{split}\n'
    '$1\n'
    '= \\; &\n'
    '$2\n'
    '\\end{split}\n'
    '\\end{equation*}\n'
    '$0')


def _display_available():
    if Gtk is None:
        return False
    try:
        Gtk.init()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


_DISPLAY_AVAILABLE = _display_available()


def _make_latex_buffer(text=''):
    manager = GtkSource.LanguageManager.get_default()
    specs = os.path.join(REPO_ROOT, 'data', 'resources', 'language-specs')
    search_path = list(manager.get_search_path())
    if specs not in search_path:
        manager.set_search_path([specs] + search_path)
    language = manager.get_language('latex')
    if language is None:
        raise unittest.SkipTest('latex language spec unavailable')
    buffer = GtkSource.Buffer()
    buffer.set_language(language)
    buffer.set_highlight_syntax(True)
    buffer.set_text(text)
    buffer.ensure_highlight(buffer.get_start_iter(), buffer.get_end_iter())
    return buffer


def _buffer_text(buffer):
    return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)


def _pump_main_context(rounds=200):
    if GLib is None:
        return
    context = GLib.MainContext.default()
    for _iteration in range(rounds):
        context.iteration(False)


def _pump_until(predicate):
    context = GLib.MainContext.default()
    for _iteration in range(500):
        if predicate():
            return True
        context.iteration(False)
    return predicate()


@contextlib.contextmanager
def _user_action_group(buffer):
    buffer.begin_user_action()
    try:
        yield
    finally:
        buffer.end_user_action()


class _MemorySettings:

    def __init__(self, overrides=None):
        self._values = {
            'spaces_instead_of_tabs': True,
            'tab_width': 4,
            'enable_snippet_tab_expansion': True,
            'tab_jump_brackets': False,
        }
        if overrides:
            self._values.update(overrides)

    def get_value(self, section, item):
        return self._values.get(item)


class _ViewAutoIndentAdapter:
    '''真实 buffer + 真实 DocumentView insert-text 自动缩进方法（不建控件树）。'''

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer
        self._indent_anchor_seq = 0
        for name in ('on_insert_text', '_reindent_inserted_block',
                     '_adjust_latex_indent', '_set_line_indent'):
            setattr(self, name, MethodType(
                getattr(DocumentView, name), self))
        self.source_buffer.connect('insert-text', self.on_insert_text)


def _make_document(buffer, settings_overrides=None):
    document = SimpleNamespace(
        source_buffer=buffer,
        filename=None,
        settings=_MemorySettings(settings_overrides),
        snippet_session=None,
        _suppress_auto_indent=False,
        _loading_from_disk=False,
        _is_shutdown=False,
        is_latex_document=lambda: True,
        scroll_cursor_onscreen=lambda *args, **kwargs: None,
        view=SimpleNamespace(source_view=None, scrolled_window=None))
    controller_shim = SimpleNamespace(document=document)
    document.has_syntax_class = lambda text_iter, syntax_class: (
        DocumentController._has_syntax_class(
            controller_shim, text_iter, syntax_class))
    for name in ('insert_snippet_text', 'insert_template_text',
                 '_insert_parsed_body', '_make_snippet_source_transformer',
                 'replace_tabs_with_spaces_if_set',
                 'indent_text_with_whitespace_at_iter', 'finish_snippet_session',
                 'get_line', 'is_in_literal_context'):
        setattr(document, name, MethodType(getattr(Document, name), document))
    for name in ('_indent_snippet_environments',
                 '_snippet_environment_indent_unit'):
        if hasattr(Document, name):
            setattr(document, name, MethodType(
                getattr(Document, name), document))
    document.user_action_group = lambda: _user_action_group(buffer)
    view_adapter = _ViewAutoIndentAdapter(document)
    return document, view_adapter


def _make_expansion_controller(document, snippets=()):
    controller = object.__new__(SnippetExpansionController)
    controller.document = document
    snippet_tuple = tuple(snippets)
    controller.store = SimpleNamespace(
        revision=1, list_snippets=lambda: list(snippet_tuple))
    controller._revision = None
    controller._snippets = ()
    controller._shortcut_map = {}
    return controller


@unittest.skipIf(GtkSource is None, f'无法导入 PyGObject/GTK：{_IMPORT_ERROR}')
class SnippetEnvironmentIndentBufferTest(unittest.TestCase):
    '''真实 GtkSource.Buffer + 真实 insert_snippet_text + 视图 insert-text 信号。'''

    def tearDown(self):
        _pump_main_context()

    def test_eq_gummi_body_indents_by_depth_at_column_zero(self):
        buffer = _make_latex_buffer('\n')
        document, _view = _make_document(buffer)
        buffer.place_cursor(buffer.get_start_iter())

        document.insert_snippet_text(EQ_GUMMI_BODY)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation*}\n'
            '    \\begin{split}\n'
            '        \n'
            '        = \\; &\n'
            '        \n'
            '    \\end{split}\n'
            '\\end{equation*}\n'
            '\n'))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (2, 8))

    def test_eq_gummi_body_indents_on_four_space_base_indent_line(self):
        buffer = _make_latex_buffer('    \n')
        document, _view = _make_document(buffer)
        start = buffer.get_iter_at_offset(4)
        buffer.place_cursor(start)

        document.insert_snippet_text(EQ_GUMMI_BODY)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '    \\begin{equation*}\n'
            '        \\begin{split}\n'
            '            \n'
            '            = \\; &\n'
            '            \n'
            '        \\end{split}\n'
            '    \\end{equation*}\n'
            '    \n'))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (2, 12))

    def test_start_offset_replaces_only_typed_trigger(self):
        buffer = _make_latex_buffer('    eq\n')
        document, _view = _make_document(buffer)
        cursor = buffer.get_iter_at_offset(6)
        buffer.place_cursor(cursor)

        document.insert_snippet_text(EQ_GUMMI_BODY, start_offset=4)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '    \\begin{equation*}\n'
            '        \\begin{split}\n'
            '            \n'
            '            = \\; &\n'
            '            \n'
            '        \\end{split}\n'
            '    \\end{equation*}\n'
            '    \n'))

    def test_body_with_space_relative_indent_is_not_reindented(self):
        body = (
            '\\begin{itemize}\n'
            '    \\item $1\n'
            '  aligned & $2\n'
            '\\end{itemize}\n'
            '$0')
        buffer = _make_latex_buffer('  \n')
        document, _view = _make_document(buffer)
        cursor = buffer.get_iter_at_offset(2)
        buffer.place_cursor(cursor)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '  \\begin{itemize}\n'
            '      \\item \n'
            '    aligned & \n'
            '  \\end{itemize}\n'
            '  \n'))

    def test_body_with_tab_relative_indent_is_not_reindented(self):
        body = (
            '\\begin{equation*}\n'
            '\t\\begin{split}\n'
            '\t$1\n'
            '\t\\end{split}\n'
            '\\end{equation*}\n'
            '$0')
        buffer = _make_latex_buffer('')
        document, _view = _make_document(buffer)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation*}\n'
            '    \\begin{split}\n'
            '    \n'
            '    \\end{split}\n'
            '\\end{equation*}\n'))

    def test_single_line_environment_and_inline_pair_do_not_drift(self):
        body = (
            '\\begin{equation}\n'
            '\\begin{pmatrix}a & b\\end{pmatrix}\n'
            'z\n'
            '\\end{equation}\n'
            'tail')
        buffer = _make_latex_buffer('')
        document, _view = _make_document(buffer)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation}\n'
            '    \\begin{pmatrix}a & b\\end{pmatrix}\n'
            '    z\n'
            '\\end{equation}\n'
            'tail'))

    def test_comment_begin_and_end_do_not_change_depth(self):
        body = (
            '\\begin{itemize}\n'
            '% \\begin{verbatim}\n'
            '% \\end{itemize}\n'
            'body % \\end{itemize}\n'
            '\\item x\n'
            '\\end{itemize}\n'
            '$0')
        buffer = _make_latex_buffer('')
        document, _view = _make_document(buffer)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{itemize}\n'
            '% \\begin{verbatim}\n'
            '% \\end{itemize}\n'
            '    body % \\end{itemize}\n'
            '    \\item x\n'
            '\\end{itemize}\n'))

    def test_verbatim_block_inner_lines_and_depth_stay_literal(self):
        body = (
            '\\begin{verbatim}\n'
            '\\begin{a}\n'
            'raw \\begin{b}\n'
            '\\end{a}\n'
            '\\end{verbatim}\n'
            '\\begin{equation}\n'
            'x\n'
            '\\end{equation}')
        buffer = _make_latex_buffer('')
        document, _view = _make_document(buffer)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{verbatim}\n'
            '\\begin{a}\n'
            'raw \\begin{b}\n'
            '\\end{a}\n'
            '\\end{verbatim}\n'
            '\\begin{equation}\n'
            '    x\n'
            '\\end{equation}'))

    def test_inline_verb_and_lstlisting_are_literal_protected(self):
        body = (
            '\\begin{itemize}\n'
            'text \\verb|\\end{itemize}| more\n'
            '\\begin{lstlisting}\n'
            '\\begin{fake}\n'
            '\\end{lstlisting}\n'
            'after lst\n'
            '\\end{itemize}')
        buffer = _make_latex_buffer('')
        document, _view = _make_document(buffer)

        document.insert_snippet_text(body)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{itemize}\n'
            '    text \\verb|\\end{itemize}| more\n'
            '\\begin{lstlisting}\n'
            '\\begin{fake}\n'
            '\\end{lstlisting}\n'
            '    after lst\n'
            '\\end{itemize}'))

    def test_insertion_point_inside_verbatim_keeps_flat_body_unreindented(self):
        buffer = _make_latex_buffer(
            '\\begin{verbatim}\n\n\\end{verbatim}\n')
        document, _view = _make_document(buffer)
        found, cursor = buffer.get_iter_at_line(1)
        self.assertTrue(found)
        buffer.place_cursor(cursor)

        document.insert_snippet_text(
            '\\begin{a}\n$1\n\\end{a}\n$0')
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{verbatim}\n'
            '\\begin{a}\n'
            '\n'
            '\\end{a}\n'
            '\n'
            '\\end{verbatim}\n'))

    def test_tab_mode_uses_tab_unit(self):
        buffer = _make_latex_buffer('')
        document, _view = _make_document(
            buffer, {'spaces_instead_of_tabs': False})

        document.insert_snippet_text(EQ_GUMMI_BODY)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation*}\n'
            '\t\\begin{split}\n'
            '\t\t\n'
            '\t\t= \\; &\n'
            '\t\t\n'
            '\t\\end{split}\n'
            '\\end{equation*}\n'))

    def test_tab_width_setting_controls_relative_unit(self):
        buffer = _make_latex_buffer('')
        document, _view = _make_document(
            buffer, {'spaces_instead_of_tabs': True, 'tab_width': 2})

        document.insert_snippet_text(EQ_GUMMI_BODY)
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation*}\n'
            '  \\begin{split}\n'
            '    \n'
            '    = \\; &\n'
            '    \n'
            '  \\end{split}\n'
            '\\end{equation*}\n'))

    def test_selected_text_is_inserted_verbatim_without_reindent(self):
        selection_text = 'a\tb\n\\begin{inner}\n$1 •\n\\end{inner}'
        buffer = _make_latex_buffer(selection_text)
        document, _view = _make_document(
            buffer, {'spaces_instead_of_tabs': True, 'tab_width': 4})
        start = buffer.get_start_iter()
        end = buffer.get_end_iter()
        buffer.select_range(start, end)

        document.insert_snippet_text(
            '\\begin{itemize}\n$SELECTED_TEXT\n\\end{itemize}\n$0')
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '\\begin{itemize}\n'
            '    ' + selection_text + '\n'
            '\\end{itemize}\n'))

    def test_builtin_template_indentation_is_unchanged(self):
        buffer = _make_latex_buffer('    \n')
        document, _view = _make_document(buffer)
        cursor = buffer.get_iter_at_offset(4)
        buffer.place_cursor(cursor)

        document.insert_template_text('\\begin{itemize}\n\t•\n\\end{itemize}')
        _pump_main_context()

        self.assertEqual(
            _buffer_text(buffer),
            '    \\begin{itemize}\n        \n    \\end{itemize}\n')
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (1, 8))


@unittest.skipUnless(
    _DISPLAY_AVAILABLE, '需要真实显示环境（Gdk.Display 非空）才能实例化 GtkSource.View')
class SnippetEnvironmentIndentViewTabTest(unittest.TestCase):
    '''真实 GtkSource.View + 视图自动缩进信号 + SnippetExpansionController 按键链路。'''

    def setUp(self):
        self.window = Gtk.Window()
        self.window.set_default_size(640, 480)

    def tearDown(self):
        _pump_main_context()
        self.window.destroy()
        _pump_main_context()

    def _make_view_document(self, text, cursor_offset, settings_overrides=None):
        buffer = _make_latex_buffer(text)
        source_view = GtkSource.View.new_with_buffer(buffer)
        self.window.set_child(source_view)
        self.window.present()
        _pump_until(lambda: source_view.get_mapped())
        source_view.grab_focus()
        _pump_until(source_view.has_focus)
        self.assertTrue(source_view.has_focus())

        document, _view = _make_document(buffer, settings_overrides)
        document.view.source_view = source_view
        document.view.scrolled_window = source_view
        cursor = buffer.get_iter_at_offset(cursor_offset)
        buffer.place_cursor(cursor)
        return document, source_view

    def test_tab_sequence_columns_and_session_end_at_zero_indent(self):
        document, source_view = self._make_view_document('\n', 0)
        controller = _make_expansion_controller(document)

        document.insert_snippet_text(EQ_GUMMI_BODY)
        buffer = document.source_buffer
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (2, 8))

        self.assertTrue(controller.on_key_pressed(None, Gdk.KEY_Tab, 0, 0))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (4, 8))
        self.assertIsNotNone(document.snippet_session)

        self.assertTrue(controller.on_key_pressed(None, Gdk.KEY_Tab, 0, 0))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (7, 0))
        self.assertIsNone(document.snippet_session)

        _pump_main_context()
        self.assertEqual(_buffer_text(buffer), (
            '\\begin{equation*}\n'
            '    \\begin{split}\n'
            '        \n'
            '        = \\; &\n'
            '        \n'
            '    \\end{split}\n'
            '\\end{equation*}\n'
            '\n'))
        self.assertTrue(source_view.get_editable())

    def test_shift_tab_moves_backwards_through_stops(self):
        document, _source_view = self._make_view_document('    \n', 4)
        controller = _make_expansion_controller(document)
        buffer = document.source_buffer

        document.insert_snippet_text(EQ_GUMMI_BODY)
        self.assertTrue(controller.on_key_pressed(None, Gdk.KEY_Tab, 0, 0))
        self.assertTrue(controller.on_key_pressed(
            None, Gdk.KEY_ISO_Left_Tab, 0, Gdk.ModifierType.SHIFT_MASK))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (2, 12))

    def test_tab_trigger_expansion_and_shortcut_expansion_use_snippet_path(self):
        snippet = UserSnippet(
            identifier='00000000-0000-0000-0000-000000000000',
            name='eq',
            trigger='eq',
            body=EQ_GUMMI_BODY,
            created_at='2026-12-06T00:00:00+00:00',
            updated_at='2026-12-06T00:00:00+00:00',
            shortcut='<Control><Alt>e')
        document, _source_view = self._make_view_document('    eq\n', 6)
        controller = _make_expansion_controller(document, [snippet])
        buffer = document.source_buffer

        self.assertTrue(controller.on_key_pressed(None, Gdk.KEY_Tab, 0, 0))
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual((cursor.get_line(), cursor.get_line_offset()), (2, 12))
        self.assertTrue(_buffer_text(buffer).startswith(
            '    \\begin{equation*}\n        \\begin{split}\n'))

        document.finish_snippet_session()
        buffer.set_text('    \n')
        cursor = buffer.get_iter_at_offset(4)
        buffer.place_cursor(cursor)

        ctrl_mask = Gdk.ModifierType.CONTROL_MASK
        alt_mask = Gdk.ModifierType.ALT_MASK
        self.assertTrue(controller.on_key_pressed(
            None, Gdk.KEY_e, 0, ctrl_mask | alt_mask))
        self.assertTrue(_buffer_text(buffer).startswith(
            '    \\begin{equation*}\n        \\begin{split}\n'))

    def test_builtin_template_via_view_has_no_extra_environment_indent(self):
        document, _source_view = self._make_view_document('    \n', 4)
        buffer = document.source_buffer

        document.insert_template_text('\\begin{equation}\n\t•\n\\end{equation}')
        _pump_main_context()

        self.assertEqual(_buffer_text(buffer), (
            '    \\begin{equation}\n'
            '        \n'
            '    \\end{equation}\n'))