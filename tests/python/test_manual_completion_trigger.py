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
# along with this program. If not, see <http://www.gnu.org/licenses/>

r'''手动触发补全（Ctrl+Space）在普通单词前缀上的替换行为（issue #16）。

用户输入的是普通单词（如 al、a、beg），而提案带反斜杠（\alpha、\begin{...}）。
此时不能按「同一前缀追加后缀」处理，否则会得到 alpha / allpha 这类缺反斜杠
或重复字符的残文；环境提案还会因缓冲区里没有 \begin{ 结构而什么都不做。
'''

import builtins
import contextlib
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import Gdk, Gtk, GtkSource, GLib

    from setzer.app.latex_db import LaTeXDB
    from setzer.document import snippet_session
    from setzer.document.autocomplete.autocomplete import Autocomplete
    from setzer.document.bracket_completion.bracket_completion import (
        BracketCompletion)
    from setzer.document.snippet_expansion_controller import (
        SnippetExpansionController)
    from setzer.document.update_matching_blocks.update_matching_blocks import (
        UpdateMatchingBlocks)
    from setzer.snippets.placeholders import (
        parse_snippet_body_with_selected_text, parse_template_body)
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gdk = Gtk = GtkSource = GLib = LaTeXDB = Autocomplete = None
    BracketCompletion = None
    SnippetExpansionController = None
    UpdateMatchingBlocks = None
    snippet_session = parse_template_body = None
    parse_snippet_body_with_selected_text = None
    _IMPORT_ERROR = error


def _display_available():
    '''GtkSource.View() 之类的控件在无显示环境（CI）里实例化会 SIGSEGV，
    这类用例必须显式跳过。buffer 类用例不依赖显示，仍照常跑。'''
    if Gtk is None:
        return False
    try:
        Gtk.init()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


_display_ready = _display_available()


_LANGUAGE_SPECS = os.path.join(REPO, 'data', 'resources', 'language-specs')


def setUpModule():
    if Autocomplete is None:
        raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)
    # 项目 latex.lang 里才有 math context class；必须在任何 get_language('latex')
    # 之前把项目 language-specs 放到搜索路径最前面。
    manager = GtkSource.LanguageManager.get_default()
    search_path = list(manager.get_search_path())
    if _LANGUAGE_SPECS not in search_path:
        manager.set_search_path([_LANGUAGE_SPECS] + search_path)


def math_buffer(text):
    r'''构造一个带 latex 语法高亮的 buffer，供数学模式判断测试使用。'''
    manager = GtkSource.LanguageManager.get_default()
    language = manager.get_language('latex')
    if language is None:
        raise unittest.SkipTest('latex language spec unavailable')
    buffer = GtkSource.Buffer()
    buffer.set_language(language)
    buffer.set_highlight_syntax(True)
    buffer.set_text(text)
    buffer.ensure_highlight(buffer.get_start_iter(), buffer.get_end_iter())
    return buffer


DOCUMENT_SOURCE = os.path.join('setzer', 'document', 'document.py')
_INSERT_PARSED_BODY = None


def _document_insert_parsed_body():
    r'''取出真实的 Document._insert_parsed_body，绑到假 document 上。

    环境补全现在走 Document.insert_template_text（• 变 tabstop、建
    SnippetSession）。在这里另写一遍插入逻辑只会测到假货，所以跟
    test_template_insert_tabstops 一样从源码里取出该方法直接用。
    '''
    global _INSERT_PARSED_BODY
    if _INSERT_PARSED_BODY is not None:
        return _INSERT_PARSED_BODY
    import ast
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
    _INSERT_PARSED_BODY = namespace['_insert_parsed_body']
    return _INSERT_PARSED_BODY


_CONTROLLER_SOURCE = os.path.join('setzer', 'document', 'document_controller.py')
_HAS_SYNTAX_CLASS = None


def _controller_has_syntax_class():
    r'''取出真实的 DocumentController._has_syntax_class 绑到假 document 上。

    字面上下文判据（ensure_highlight 加行末借前一字符 class 的回退）必须在
    测试里用真实现，另写一遍只会测到假货。
    '''
    global _HAS_SYNTAX_CLASS
    if _HAS_SYNTAX_CLASS is not None:
        return _HAS_SYNTAX_CLASS
    import ast
    path = os.path.join(REPO, _CONTROLLER_SOURCE)
    with open(path, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'DocumentController')
    function = next(node for node in cls.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == '_has_syntax_class')
    module = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, path, 'exec'), namespace)
    _HAS_SYNTAX_CLASS = namespace['_has_syntax_class']
    return _HAS_SYNTAX_CLASS


class _FakeDocument(object):
    '''Autocomplete 用到的最小 Document 接口，line 文本直接读真实 buffer。'''

    def __init__(self, buffer):
        self.source_buffer = buffer
        self.snippet_session = None
        self._suppress_auto_indent = False
        # BracketCompletion 接受提案后会调 autocomplete.deactivate()。
        # is_active 让 on_keypress 的弹窗闸门在假 document 上也能跑通。
        self.autocomplete = SimpleNamespace(deactivate=lambda: None, is_active=False)

    def get_chars_at_cursor(self, number_of_chars):
        return self.get_chars_at_iter(self.source_buffer.get_iter_at_mark(
            self.source_buffer.get_insert()), number_of_chars)

    def get_chars_at_iter(self, start_iter, number_of_chars):
        # 与真 Document.get_chars_at_iter 同义：负数往回取。
        end_iter = start_iter.copy()
        end_iter.forward_chars(number_of_chars)
        return self.source_buffer.get_text(start_iter, end_iter, False)

    def get_selected_text(self):
        bounds = self.source_buffer.get_selection_bounds()
        if len(bounds) == 2:
            return self.source_buffer.get_text(bounds[0], bounds[1], True)
        return None

    def get_line_after_offset(self, offset):
        start = self.source_buffer.get_iter_at_offset(offset)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        return self.source_buffer.get_text(start, end, False)

    def get_line(self, line):
        # PyGObject 的 get_iter_at_line 返回 (success, iter) 二元组。
        result = self.source_buffer.get_iter_at_line(line)
        start = result[1] if isinstance(result, tuple) else result
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        return self.source_buffer.get_text(start, end, False)

    def has_syntax_class(self, text_iter, syntax_class):
        return _controller_has_syntax_class()(
            SimpleNamespace(document=self), text_iter, syntax_class)

    def replace_tabs_with_spaces_if_set(self, text):
        return text

    def indent_text_with_whitespace_at_iter(self, text, start_iter):
        return text

    def scroll_cursor_onscreen(self):
        pass

    def finish_snippet_session(self):
        session = self.snippet_session
        if session is not None:
            session.finish()
            self.snippet_session = None

    def insert_template_text(self, text, start_offset=None, activate_session=True):
        prepare = self._snippet_source_preparer(start_offset)
        _document_insert_parsed_body()(
            self, text,
            lambda body: parse_template_body(body, prepare),
            start_offset, activate_session)

    def insert_snippet_text(self, text, start_offset=None):
        # 与真 Document.insert_snippet_text 一致：片段体按 $1/• 解析，
        # 选区作为原文插入。
        bounds = self.source_buffer.get_selection_bounds()
        selected_text = ''
        if len(bounds) > 1:
            selected_text = self.source_buffer.get_text(
                bounds[0], bounds[1], False)
        prepare = self._snippet_source_preparer(start_offset)
        _document_insert_parsed_body()(
            self, text,
            lambda body: parse_snippet_body_with_selected_text(
                body, selected_text, prepare),
            start_offset)

    def _snippet_source_preparer(self, start_offset):
        def prepare(source):
            source = self.replace_tabs_with_spaces_if_set(source)
            bounds = self.source_buffer.get_selection_bounds()
            if len(bounds) > 1:
                offset = bounds[0].get_offset()
            elif start_offset is not None:
                offset = start_offset
            else:
                offset = self.source_buffer.get_iter_at_mark(
                    self.source_buffer.get_insert()).get_offset()
            return self.indent_text_with_whitespace_at_iter(
                source, self.source_buffer.get_iter_at_offset(offset))
        return prepare

    @contextlib.contextmanager
    def user_action_group(self):
        '''真 Document 同名助手的假件：只保留 begin/end_user_action 这一层。

        关闭既有打字组（_close_undo_group）、嵌套计数与保存点对账
        （_reconcile_save_point）都是 DocumentController 的内部状态，本文件的用例
        只看缓冲区结果，不需要它们。
        '''
        self.source_buffer.begin_user_action()
        try:
            yield
        finally:
            self.source_buffer.end_user_action()


class _AutoTailSentinel(object):
    r'''占位符零宽后，手写的空环境与自动插入的尾巴同形。

    实现靠「会话区间覆盖这段尾巴」区分二者（只有 insert_template_text 建
    会话）。那些以「已有自动尾巴」为前置条件的用例需要这段证据；这里用一个
    覆盖任意 offset 的哨兵补上，而不是把真实的 BracketCompletion 也搬进来。
    '''

    def finish(self):
        pass

    def covers(self, offset):
        return True


class _SessionElsewhere(object):
    r'''区间不覆盖当前 ``\begin`` 的会话：只证明「别处插入过片段」。'''

    def finish(self):
        pass

    def covers(self, offset):
        return False


def make_autocomplete(text, cursor_offset, word_offset, current_word,
                      auto_tail=False):
    buffer = Gtk.TextBuffer()
    buffer.set_text(text)
    buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
    autocomplete = Autocomplete.__new__(Autocomplete)
    autocomplete.source_buffer = buffer
    autocomplete.document = _FakeDocument(buffer)
    if auto_tail:
        autocomplete.document.snippet_session = _AutoTailSentinel()
    autocomplete.current_word_offset = word_offset
    autocomplete.current_word = current_word
    return autocomplete, buffer


def buffer_text(buffer):
    return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)


def rendered(template):
    r'''把含 ``•`` 的模板渲染成实际写进 buffer 的零宽文本。

    ``•`` 是源文件语法，不进入文档正文（见 placeholders.parse_template_body）。
    断言因此写成 ``rendered('...•...')``：模板本身保持可读，期望值自动跟随
    零宽语义，不用在每处硬编码 ``\t\n`` 这种看不出意图的空行。
    '''
    return parse_template_body(template).text


class ReplacePlainWordTest(unittest.TestCase):

    def test_plain_word_is_replaced_by_full_command(self):
        ac, buffer = make_autocomplete('al', 2, 0, 'al')

        ac.replace_current_word_in_buffer('\\alpha')

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_single_letter_completion_keeps_backslash(self):
        ac, buffer = make_autocomplete('a', 1, 0, 'a')

        ac.replace_current_word_in_buffer('\\alpha')

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_typed_backslash_command_still_appends_suffix(self):
        ac, buffer = make_autocomplete('\\alph', 5, 0, '\\alph')

        ac.replace_current_word_in_buffer('\\alpha')

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_command_accepted_in_the_middle_replaces_the_tail(self):
        ac, buffer = make_autocomplete('\\alph', 3, 0, '\\al')

        ac.replace_current_word_in_buffer('\\alpha')

        self.assertEqual(buffer_text(buffer), '\\alpha')

    def test_fuzzy_proposal_replaces_typed_word(self):
        r'''模糊兜底提案与输入不是前缀关系（\sction → \section{•}）时不能追加后缀。'''
        ac, buffer = make_autocomplete('\\sction', 7, 0, '\\sction')

        ac.replace_current_word_in_buffer('\\section{•}')

        # 提案里的 • 是零宽 tabstop，不再以字形写进正文。
        self.assertEqual(buffer_text(buffer), '\\section{}')

    def test_deactivation_during_delete_does_not_crash(self):
        r'''删除已输入单词时缓冲区同步触发 changed/cursor-position，可能
        触发 deactivate() 把 current_word_offset 置 None；替换逻辑必须用
        事先记下的偏移，否则 get_iter_at_offset(None) 直接崩溃。'''
        ac, buffer = make_autocomplete('al', 2, 0, 'al')
        ac.widget = SimpleNamespace(queue_draw=lambda: None)
        ac._update_suggestions_idle_id = None
        ac._last_suggestions_key = None
        buffer.connect('changed', lambda buf: ac.deactivate())

        ac.replace_current_word_in_buffer('\\alpha')

        self.assertEqual(buffer_text(buffer), '\\alpha')
        self.assertFalse(ac.is_active)


class MatchCommandWithBufferTest(unittest.TestCase):
    r'''缓冲区已含完整命令时的接受路径（• 占位符 → 已输入实参）。'''

    def _match(self, buffer_text_input, command, cursor_offset):
        ac, buffer = make_autocomplete(buffer_text_input, cursor_offset, 0, '')
        ac.items = [{'command': command}]
        ac.selected_item_index = 0
        return ac.match_current_command_with_buffer()

    def test_brace_placeholder_matches_typed_argument(self):
        match = self._match('\\section{Intro}', '\\section{•}', 15)

        self.assertEqual(match, (0, 15))

    def test_bare_placeholder_matches_typed_argument(self):
        match = self._match('\\Big(x\\Big)', '\\Big(•\\Big)', 11)

        self.assertEqual(match, (0, 11))

    def test_environment_placeholder_matches_typed_name(self):
        match = self._match('\\begin{figure}', '\\begin{•}', 14)

        self.assertEqual(match, (0, 14))


class EnvironmentFromPlainWordTest(unittest.TestCase):

    def test_plain_word_environment_expands_full_template(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        self.assertTrue(ac._complete_begin_environment('array'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{array}{•}\n\t•\n\\end{array}'))

    def test_generic_environment_template_from_plain_word(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        self.assertTrue(ac._complete_begin_environment('•'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{•}\n\t•\n\\end{•}'))

    def test_begin_context_still_rewrites_existing_name(self):
        ac, buffer = make_autocomplete('\\begin{arra', 11, 0, '\\begin{arra')

        self.assertTrue(ac._complete_begin_environment('array'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{array}{•}\n\t•\n\\end{array}'))


class EnvironmentTabstopsTest(unittest.TestCase):
    r'''环境补全走 SnippetSession：Tab 能依次走过参数与正文再跳出 \end。

    旧实现只 select 单个 •（最后没有停靠点，Tab 落空），并且 figure 这类
    环境的必填参数根本不插；用户接受补全后拿不到任何 Tab 序列。
    '''

    def session(self, ac):
        return ac.document.snippet_session

    def selection(self, buffer):
        bounds = buffer.get_selection_bounds()
        if len(bounds) != 2:
            return None
        return (bounds[0].get_offset(), bounds[1].get_offset())

    def cursor(self, buffer):
        # 零宽停靠点用 place_cursor 激活，没有选区；断言看光标。
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_completion_starts_a_tab_session_on_the_first_argument(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        ac._complete_begin_environment('tabularx')

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{tabularx}{•}{•}\n\t•\n\\end{tabularx}'))
        self.assertIsNotNone(self.session(ac))
        # 第一个停靠点是最靠前的必填参数（宽度），不是正文。
        first_arg = text.index('{}') + 1
        self.assertEqual(self.cursor(buffer), first_arg)

    def test_tab_walks_arguments_then_body_then_leaves_the_environment(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')
        ac._complete_begin_environment('tabularx')
        session = self.session(ac)
        text = buffer_text(buffer)
        second_arg = text.index('{}', text.index('{}') + 1) + 1
        body = text.index('\n\t\n') + 2

        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), second_arg)
        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), body)
        # 正文之后是隐式 $0：Tab 跳出插入文本，光标不再被关在 \end 前。
        self.assertTrue(session.next_stop())
        self.assertIsNone(self.selection(buffer))
        self.assertEqual(buffer.get_iter_at_mark(buffer.get_insert()).get_offset(),
                         len(text))

    def test_existing_auto_tail_is_renamed_not_duplicated(self):
        r'''光标还在环境名里时，必须复用已有的 \end{}（issue #5）。'''
        ac, buffer = make_autocomplete(
            rendered('\\begin{fig}\n\t•\n\\end{}'), 7, 0,
            '\\begin{fig', auto_tail=True)

        self.assertTrue(ac._complete_begin_environment('figure'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}'))

    def test_arguments_are_added_to_an_existing_auto_tail(self):
        ac, buffer = make_autocomplete(
            rendered('\\begin{tab}\n\t•\n\\end{}'), 7, 0,
            '\\begin{tab', auto_tail=True)

        self.assertTrue(ac._complete_begin_environment('tabular'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}'))

    def test_hand_written_begin_and_end_are_rewritten_once(self):
        ac, buffer = make_autocomplete('\\begin{fig}\\end{fig}', 7, 0,
                                       '\\begin{fig')

        self.assertTrue(ac._complete_begin_environment('figure'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}'))

    def test_unrelated_end_is_left_alone(self):
        r'''紧邻的是别的环境（\end{document} 之类）时不能吞掉。'''
        ac, buffer = make_autocomplete('\\begin{fig}\n\\end{document}', 7, 0,
                                       '\\begin{fig')

        self.assertTrue(ac._complete_begin_environment('figure'))

        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}\n\\end{document}'))

    def test_environment_without_required_arguments_starts_on_the_body(self):
        ac, buffer = make_autocomplete('beg', 3, 0, 'beg')

        ac._complete_begin_environment('equation')

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{equation}\n\t•\n\\end{equation}'))
        body = text.index('\n\t\n') + 2
        self.assertEqual(self.cursor(buffer), body)


class EnvironmentTabAcceptTest(unittest.TestCase):
    r'''从 Tab 接受提案的完整路径：\begin{ 的自动尾巴不能被重复插入。'''

    def _ready(self, text, cursor, word, items, auto_tail=False):
        ac, buffer = make_autocomplete(text, cursor, 0, word, auto_tail)
        ac.widget = SimpleNamespace(queue_draw=lambda: None)
        ac.is_active = True
        ac._update_suggestions_idle_id = None
        ac._last_suggestions_key = None
        ac.items = [{'command': command} for command in items]
        ac.selected_item_index = 0
        ac.first_item_index = 0
        return ac, buffer

    def cursor(self, buffer):
        # 零宽停靠点用 place_cursor 激活，没有选区；断言看光标。
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_two_tabs_complete_the_name_and_sync_the_end(self):
        r'''第一次 Tab 补全名字，第二次 Tab 接受：\end{} 必须跟着改名。'''
        ac, buffer = self._ready(
            rendered('\\begin{fig}\n\t•\n\\end{}'), 10,
            '\\begin{fig}',
            ['\\begin{figure}', '\\begin{figure*}'], auto_tail=True)

        ac.tab()
        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{}'))

        ac.current_word = '\\begin{figure}'
        ac.items = [{'command': '\\begin{figure}'}]
        ac.last_tabbed_item = '\\begin{figure}'
        ac.tab()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}'))
        self.assertIsNotNone(ac.document.snippet_session)

    def test_accepting_a_finished_environment_still_hands_out_a_tab_sequence(self):
        r'''名字已经输完、尾巴已在，Tab 也要把 • 变停靠点（issue #16 后续）。'''
        ac, buffer = self._ready(
            rendered('\\begin{figure}\n\t•\n\\end{figure}'), 14,
            '\\begin{figure}', ['\\begin{figure}'], auto_tail=True)

        ac.tab()

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{figure}\n\t•\n\\end{figure}'))
        session = ac.document.snippet_session
        self.assertIsNotNone(session)
        # 正文停靠点零宽：断言光标停在缩进之后，而不是有选区。
        body = text.index('\n\t\n') + 2
        self.assertEqual(self.cursor(buffer), body)
        # Tab 之后直接跳出 \end，光标落在文本末尾。
        self.assertTrue(session.next_stop())
        self.assertEqual(
            buffer.get_iter_at_mark(buffer.get_insert()).get_offset(), len(text))

    def test_optional_argument_of_the_accepted_proposal_is_inserted(self):
        r'''弹窗显示 \begin{array}[pos]{cols}，插入却只有 {cols}（截图问题）。'''
        ac, buffer = self._ready('\\begin{arra', 11, '\\begin{arra',
                                 ['\\begin{array}[•]{•}'])

        ac.submit()

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{array}[•]{•}\n\t•\n\\end{array}'))
        # 第一个停靠点是可选参数 [•]（\begin{array} 占 13 字符），不是列格式。
        # 零宽停靠点不产生选区，光标就是它的位置。
        self.assertEqual(self.cursor(buffer), 14)

    def test_every_argument_group_of_the_proposal_is_kept(self):
        ac, buffer = self._ready('\\begin{mini', 11, '\\begin{mini',
                                 ['\\begin{minipage}[•][•]{•}'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{minipage}[•][•]{•}\n\t•\n\\end{minipage}'))

    def test_overlay_spec_stays_on_the_begin_line(self):
        r'''beamer 的 <2-> 是参数，不能落到正文行（\begin{proof}<•><•>）。'''
        ac, buffer = self._ready('\\begin{proo', 11, '\\begin{proo',
                                 ['\\begin{proof}<•><•>'])

        ac.submit()

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{proof}<•><•>\n\t•\n\\end{proof}'))
        # 两个 overlay 各是一个停靠点，正文最后。
        self.assertEqual(self.cursor(buffer), 14)

    def test_parenthesis_arguments_stay_on_the_begin_line(self):
        r'''picture 的 (w,h) 同样是参数，旧实现会把它塞进正文行。'''
        ac, buffer = self._ready('\\begin{pictur', 13, '\\begin{pictur',
                                 ['\\begin{picture}(•,•)'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{picture}(•,•)\n\t•\n\\end{picture}'))

    def test_overlay_tail_is_not_inserted_twice(self):
        r'''带 <2-> 的自动尾巴要被认成尾巴：只改名，不再插一份 \end。'''
        ac, buffer = self._ready(
            rendered('\\begin{proof}<2->\n\t•\n\\end{proof}'), 13,
            '\\begin{proof}',
            ['\\begin{proof}<•><•>'], auto_tail=True)

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{proof}<2->\n\t•\n\\end{proof}'))

    def test_list_proposal_gets_exactly_one_item(self):
        r'''\begin{enumerate}\item 的正文前缀与默认 \item 不能叠加。'''
        ac, buffer = self._ready('\\begin{enum', 11, '\\begin{enum',
                                 ['\\begin{enumerate}\\item'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{enumerate}\n\t\\item •\n\\end{enumerate}'))

    def test_bare_proposal_still_gets_the_required_argument(self):
        r'''环境列表项只有 \begin{tabular}，必填参数表要补上 {•}。'''
        ac, buffer = self._ready('\\begin{tabu', 11, '\\begin{tabu',
                                 ['\\begin{tabular}'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}'))

    def test_typed_arguments_survive_accepting_a_placeholdered_proposal(self):
        r'''用户已写 {cc}，补全不能把它换回 •。'''
        ac, buffer = self._ready('\\begin{array}{cc}', 18, '\\begin{array}',
                                 ['\\begin{array}[•]{•}'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{array}{cc}\n\t•\n\\end{array}'))

    def test_match_path_also_keeps_typed_arguments(self):
        r'''缓冲区已带实参且与提案匹配（走 _selected_begin_environment）时同理。'''
        ac, buffer = self._ready('\\begin{array}[t]{cc}', 21, '\\begin{array}',
                                 ['\\begin{array}[•]{•}'])

        ac.submit()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{array}[t]{cc}\n\t•\n\\end{array}'))


class SnippetTabAcceptTest(unittest.TestCase):
    r'''补全弹窗里的片段触发器：第一次 Tab 就展开，与 Enter 一致。

    触发器常与普通 LaTeX 命令同名（\tau、\frac）。旧 tab() 走普通命令路径，
    只把光标移到已输入文本末尾并关闭弹窗，必须再按一次 Tab 才由
    SnippetExpansionController 展开。
    '''

    def _ready(self, text, current_word, items):
        ac, buffer = make_autocomplete(text, len(text), 0, current_word)
        ac.widget = SimpleNamespace(queue_draw=lambda: None)
        ac.is_active = True
        ac._update_suggestions_idle_id = None
        ac._last_suggestions_key = None
        ac.items = items
        ac.selected_item_index = 0
        ac.first_item_index = 0
        return ac, buffer

    def test_complete_trigger_expands_on_first_tab(self):
        body = '\\tau_{•}'
        ac, buffer = self._ready('\\tau', '\\tau', [
            {'command': '\\tau', 'insert_text': body, 'is_snippet': True},
            {'command': '\\tau'}])

        ac.tab()

        self.assertEqual(buffer_text(buffer), rendered(body))
        self.assertIsNotNone(ac.document.snippet_session)
        self.assertFalse(ac.is_active)

    def test_tab_that_completes_the_trigger_expands_it(self):
        body = '\\frac{•}{•}'
        ac, buffer = self._ready('\\fra', '\\fra', [
            {'command': '\\frac', 'insert_text': body, 'is_snippet': True}])

        ac.tab()

        self.assertEqual(buffer_text(buffer), rendered(body))
        self.assertFalse(ac.is_active)

    def test_static_command_tab_still_just_moves_over_typed_text(self):
        ac, buffer = self._ready('\\alpha', '\\alpha', [
            {'command': '\\alpha'}])

        ac.tab()

        self.assertEqual(buffer_text(buffer), '\\alpha')
        self.assertFalse(ac.is_active)


class EnvironmentOnOpenTabstopsTest(unittest.TestCase):
    r'''手动打字的路径：输入 \begin{ 自动补出的尾巴同样要有 Tab 序列。

    补全弹窗那条路径由 EnvironmentTabstopsTest 覆盖；这里测用户自己敲
    \begin{ 触发的 BracketCompletion 自动补全。旧实现把正文 • 当字符选中，
    正文之后没有停靠点，Tab 只能当缩进，光标被关在 \end 里出不来（#16）。
    '''

    def bracket(self, text):
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.place_cursor(buffer.get_iter_at_offset(len(text)))
        document = _FakeDocument(buffer)
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = document
        bracket.source_buffer = buffer
        bracket.autoclose_enabled = False
        bracket.environment_autocomplete_enabled = True
        bracket.completion_marks = []
        return bracket, buffer

    def type_name(self, buffer, name):
        r'''模拟用户在 \begin{} 里敲环境名：每次按键后都不会有 active stop。'''
        buffer.insert_at_cursor(name)

    def selection(self, buffer):
        bounds = buffer.get_selection_bounds()
        if len(bounds) != 2:
            return None
        return (bounds[0].get_offset(), bounds[1].get_offset())

    def cursor(self, buffer):
        # 零宽停靠点用 place_cursor 激活，没有选区；断言看光标。
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_open_inserts_the_tail_and_keeps_the_cursor_in_the_braces(self):
        r'''buffer 里此时只有 \begin（{ 那一下被本函数吞掉）。'''
        bracket, buffer = self.bracket('\\begin')

        bracket.complete_environment_on_open()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{}\n\t•\n\\end{}'))
        self.assertEqual(
            buffer.get_iter_at_mark(buffer.get_insert()).get_offset(), 7)
        self.assertIsNotNone(bracket.document.snippet_session)

    def test_first_tab_goes_to_the_body_not_out_of_the_environment(self):
        r'''光标还在环境名里时，第一个 Tab 必须落到正文，不能直接跳出。'''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        session = bracket.document.snippet_session
        self.type_name(buffer, 'figure')

        self.assertTrue(session.next_stop())

        text = buffer_text(buffer)
        body = text.index('\n\t\n') + 2
        self.assertEqual(self.cursor(buffer), body)

    def test_tab_after_the_body_leaves_the_end(self):
        r'''正文填完再 Tab，光标越过 \end{figure}，而不是缩进一格。'''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        session = bracket.document.snippet_session
        self.type_name(buffer, 'figure')
        bracket._sync_env_name_at_cursor()

        self.assertTrue(session.next_stop())
        # 零宽停靠点：光标已落在正文位置，直接写字即可。
        buffer.insert_at_cursor('hello')

        self.assertTrue(session.next_stop())
        text = buffer_text(buffer)
        self.assertEqual(text, '\\begin{figure}\n\thello\n\\end{figure}')
        self.assertIsNone(self.selection(buffer))
        self.assertEqual(
            buffer.get_iter_at_mark(buffer.get_insert()).get_offset(), len(text))
        self.assertIsNone(bracket.document.snippet_session)


    def test_list_environment_body_gets_an_item(self):
        r'''打字补全：\begin{itemize} 的正文必须带 \item，否则编译失败。'''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        self.type_name(buffer, 'itemize')

        bracket._sync_env_name_at_cursor()

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{itemize}\n\t\\item •\n\\end{itemize}'))
        # 重写整条模板后 session 仍是活的（光标在环境名里，第一个 Tab 落正文）。
        session = bracket.document.snippet_session
        self.assertIsNotNone(session)
        self.assertTrue(session.next_stop())
        body = text.index('\\item ') + len('\\item ')
        self.assertEqual(self.cursor(buffer), body)

    def test_non_list_environment_body_stays_plain(self):
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        self.type_name(buffer, 'figure')

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}'))

    def test_item_is_not_inserted_twice(self):
        r'''_sync_env_name_at_cursor 在 idle 里反复跑，不能每跑一次加一个 \item。'''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        self.type_name(buffer, 'enumerate')
        bracket._sync_env_name_at_cursor()

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), rendered('\\begin{enumerate}\n\t\\item •\n\\end{enumerate}'))

    def test_a_hand_typed_tail_is_never_renamed(self):
        r'''手写的空环境与自动尾巴同形：没有会话就不许改名。

        正文停靠点零宽之后，``\begin{fig}\n\n\end{document}`` 与自动补出的
        ``\begin{fig}\n\t\n\end{fig}`` 在文本上分不开。旧判据「文本里有 •」
        已经失效，只剩「活着的 SnippetSession」——没有它时必须原地不动，
        否则用户手写的 ``\end{document}`` 会被改成 ``\end{fig}``。
        '''
        bracket, buffer = self.bracket('\\begin{fig}\n\n\\end{document}')
        buffer.place_cursor(buffer.get_iter_at_offset(10))

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), '\\begin{fig}\n\n\\end{document}')
        self.assertIsNone(bracket.document.snippet_session)

    def test_typing_the_closing_brace_syncs_the_end_name(self):
        r'''敲下自动补出环境的闭合 '}' 时，\\end{} 的名字必须同步上。

        这条路径走 BracketCompletion.handle_autoclosing_bracket_overwrite：
        它要问「这个自动尾巴是不是本程序写的」，判据是会话区间是否覆盖
        \\begin{…} 的闭合花括号。判据函数曾被调用时漏传 offset 参数，
        每敲一次 '}' 就抛 TypeError，名字永远同步不上。
        '''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        self.type_name(buffer, 'figure')
        # 光标停在 '}' 之前，右边就是自动补出的那个 '}'。
        buffer.place_cursor(buffer.get_iter_at_offset(13))

        bracket.handle_autoclosing_bracket_overwrite('}')

        self.assertEqual(
            buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{figure}'))

    def test_typing_the_closing_brace_leaves_a_foreign_tail_alone(self):
        r'''归属判据要真的被问：会话不覆盖这段尾巴时不得改名。'''
        bracket, buffer = self.bracket('\\begin')
        bracket.complete_environment_on_open()
        self.type_name(buffer, 'figure')
        buffer.place_cursor(buffer.get_iter_at_offset(13))
        bracket.document.snippet_session = _SessionElsewhere()

        bracket.handle_autoclosing_bracket_overwrite('}')

        self.assertEqual(
            buffer_text(buffer), rendered('\\begin{figure}\n\t•\n\\end{}'))

    def test_a_session_elsewhere_does_not_claim_a_hand_typed_tail(self):
        r'''别处的活跃会话不是「这段尾巴是我写的」的证据。

        ``_auto_tail_is_ours`` 以前只问「有没有会话」。光标离开区间会结束
        会话，所以两者通常等价——但那是不相干的规则，会话生命周期一变就会
        误改手写的 ``\end``。判据应该是「会话区间覆盖这个 ``\begin``」。
        '''
        bracket, buffer = self.bracket('\\begin{fig}\n\n\\end{document}')
        buffer.place_cursor(buffer.get_iter_at_offset(10))
        bracket.document.snippet_session = _SessionElsewhere()

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), '\\begin{fig}\n\n\\end{document}')


class BackspaceDeletionTest(unittest.TestCase):
    r'''退格成对删除自动补全的括号对：只吃空的、由本编辑器补出的配对。

    mark 几何直接由 add_completion_marks 造出来，与 autoclose_brackets 落下的
    start/end 一致，避免把 code-context 判断等无关依赖搬进用例。
    '''

    def bracket(self, text, cursor_offset, len_before, len_after, marks=True):
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = _FakeDocument(buffer)
        bracket.source_buffer = buffer
        bracket.autoclose_enabled = True
        bracket.environment_autocomplete_enabled = False
        bracket.completion_marks = []
        if marks:
            insert_iter = buffer.get_iter_at_mark(buffer.get_insert())
            bracket.add_completion_marks(insert_iter, len_before, len_after)
        return bracket, buffer

    def buffer_text(self, buffer):
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def cursor(self, buffer):
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_empty_paren_pair_deletes_both(self):
        bracket, buffer = self.bracket('()', 1, 1, 1)

        self.assertTrue(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '')
        self.assertEqual(self.cursor(buffer), 0)
        self.assertEqual(bracket.completion_marks, [])

    def test_empty_brace_pair_deletes_both(self):
        bracket, buffer = self.bracket('{}', 1, 1, 1)

        self.assertTrue(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '')
        self.assertEqual(self.cursor(buffer), 0)

    def test_empty_dollar_pair_deletes_both(self):
        bracket, buffer = self.bracket('$$', 1, 1, 1)

        self.assertTrue(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '')
        self.assertEqual(self.cursor(buffer), 0)

    def test_escaped_pair_keeps_the_typed_backslash(self):
        r'''\{|}（前导反斜杠是用户自己打的）只删自动补出的 { 与 \}。'''
        bracket, buffer = self.bracket('\\{\\}', 2, 2, 2)

        self.assertTrue(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '\\')
        self.assertEqual(self.cursor(buffer), 1)

    def test_content_inside_falls_through(self):
        r'''光标前是内容而非开括号时，交回普通单字符退格，mark 不动。'''
        bracket, buffer = self.bracket('(a)', 2, 1, 1)

        self.assertFalse(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '(a)')
        self.assertEqual(len(bracket.completion_marks), 1)

    def test_hand_typed_pair_without_mark_is_left_alone(self):
        bracket, buffer = self.bracket('()', 1, 1, 1, marks=False)

        self.assertFalse(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '()')
        self.assertEqual(self.cursor(buffer), 1)

    def test_disabled_setting_deletes_nothing(self):
        bracket, buffer = self.bracket('()', 1, 1, 1)
        bracket.autoclose_enabled = False

        self.assertFalse(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '()')

    def test_selection_is_left_to_the_user(self):
        bracket, buffer = self.bracket('()', 1, 1, 1)
        buffer.select_range(buffer.get_start_iter(), buffer.get_end_iter())

        self.assertFalse(bracket.handle_autoclosing_bracket_backspace())

        self.assertEqual(self.buffer_text(buffer), '()')


class BracketSelectionTest(unittest.TestCase):
    r'''选区包裹定界符：前导反斜杠时闭合侧一起转义。

    判据是产物两侧的定界符同形。漏掉 ``$`` 时 ``\x`` 选中 ``x`` 按 ``$``
    得到 ``\$x$``——左侧被反斜杠吃成字面美元、右侧是真数学定界符，编译报
    数学不闭合（autoclose 路径早已对 4 个字符都补偿，见 autoclose_brackets）。
    '''

    def wrap(self, text, sel_start, sel_end, char):
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.select_range(buffer.get_iter_at_offset(sel_start),
                            buffer.get_iter_at_offset(sel_end))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = _FakeDocument(buffer)
        bracket.source_buffer = buffer
        bracket.bracket_selection_enabled = True
        # 只验包裹文本，不把 code-context（需真实语法高亮与 controller）搬进来。
        bracket._in_code_context = lambda: False

        self.assertTrue(bracket.bracket_selection(char))
        return buffer

    def text(self, buffer):
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def selection(self, buffer):
        bounds = buffer.get_selection_bounds()
        return (bounds[0].get_offset(), bounds[1].get_offset())

    def test_dollar_after_backslash_escapes_both_sides(self):
        r'''回归用例：前导 ``\`` 与闭合侧一起成对，产出 ``\$x\$`` 而非 ``\$x$``。'''
        buffer = self.wrap('\\x', 1, 2, '$')

        self.assertEqual(self.text(buffer), '\\$x\\$')
        self.assertEqual(self.selection(buffer), (2, 3))

    def test_dollar_without_leading_backslash_stays_plain(self):
        buffer = self.wrap('ab', 1, 2, '$')

        self.assertEqual(self.text(buffer), 'a$b$')
        self.assertEqual(self.selection(buffer), (2, 3))

    def test_brackets_after_backslash_still_escape_their_closing(self):
        for char, opening, closing in (('{', '\\{', '\\}'),
                                       ('[', '\\[', '\\]'),
                                       ('(', '\\(', '\\)')):
            with self.subTest(char=char):
                buffer = self.wrap('\\x', 1, 2, char)

                self.assertEqual(self.text(buffer), opening + 'x' + closing)
                self.assertEqual(self.selection(buffer), (2, 3))

    def test_even_backslashes_do_not_escape_selection_closing(self):
        buffer = self.wrap('\\\\x', 2, 3, '{')

        self.assertEqual(self.text(buffer), '\\\\{x}')
        self.assertEqual(self.selection(buffer), (3, 4))

    def test_backslash_key_only_prefixes_the_selection(self):
        r'''按 ``\`` 包裹没有闭合侧，补偿不适用于它（否则多出游离反斜杠）。'''
        buffer = self.wrap('\\x', 1, 2, '\\')

        self.assertEqual(self.text(buffer), '\\\\x')
        self.assertEqual(self.selection(buffer), (2, 3))

    def test_disabled_setting_leaves_selection(self):
        buffer = Gtk.TextBuffer()
        buffer.set_text('\\x')
        buffer.select_range(buffer.get_iter_at_offset(1),
                            buffer.get_iter_at_offset(2))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = _FakeDocument(buffer)
        bracket.source_buffer = buffer
        bracket.bracket_selection_enabled = False

        self.assertFalse(bracket.bracket_selection('$'))

        self.assertEqual(self.text(buffer), '\\x')


class AutocloseBackslashParityTest(unittest.TestCase):
    r'''自动闭合的转义判断按连续反斜杠奇偶，不看紧邻的一个字符。'''

    def press_brace(self, text):
        buffer = math_buffer(text)
        buffer.set_text(text)
        buffer.place_cursor(buffer.get_iter_at_offset(len(text)))
        document = _FakeDocument(buffer)
        document.multicursor = None
        document.controller = SimpleNamespace(
            ime_preedit=SimpleNamespace(is_composing=False))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = document
        bracket.source_buffer = buffer
        bracket.autoclose_enabled = True
        bracket.environment_autocomplete_enabled = False
        bracket.bracket_selection_enabled = True
        bracket.completion_marks = []
        bracket._reconsider_idle_id = None
        self.assertTrue(bracket.on_keypress(None, Gdk.KEY_braceleft, 0, 0))
        return buffer_text(buffer)

    def test_one_backslash_escapes_the_closing_brace(self):
        self.assertEqual(self.press_brace('\\'), '\\{\\}')

    def test_two_backslashes_leave_a_plain_group(self):
        self.assertEqual(self.press_brace('\\\\'), '\\\\{}')


class MathModeDetectionTest(unittest.TestCase):
    r'''数学模式判断改以 GtkSource 的 math context class 为准（回退 $ 奇偶）。'''

    def _in_math(self, text, offset):
        buffer = math_buffer(text)
        autocomplete = Autocomplete.__new__(Autocomplete)
        autocomplete.source_buffer = buffer
        autocomplete.document = _FakeDocument(buffer)
        return autocomplete._cursor_in_math_mode(buffer.get_iter_at_offset(offset))

    def test_inline_math(self):
        self.assertTrue(self._in_math('$a$', 1))

    def test_display_math(self):
        self.assertTrue(self._in_math('$$a$$', 2))

    def test_display_math_at_line_end(self):
        self.assertTrue(self._in_math('$$a', 3))

    def test_bracket_math(self):
        self.assertTrue(self._in_math('\\[a\\]', 2))
        self.assertTrue(self._in_math('\\(a\\)', 2))

    def test_equation_environment(self):
        self.assertTrue(self._in_math('\\begin{equation}a\\end{equation}', 16))

    def test_escaped_dollar_is_not_math(self):
        self.assertFalse(self._in_math('\\$a', 2))

    def test_verbatim_is_not_math(self):
        self.assertFalse(self._in_math('\\begin{verbatim}a\\end{verbatim}', 19))


class LiteralContextActivationTest(unittest.TestCase):
    r'''注释与 verbatim 等字面上下文里不弹补全：接受候选会把模板写进原文。

    用真 GtkSource.Buffer + 项目自带 latex.lang（setUpModule 已把 language-specs
    放到搜索路径最前），这样 code-context 判据走的是发行版实际生效的那份 spec。
    '''

    def autocomplete(self, text, cursor_offset=None):
        buffer = math_buffer(text)
        if cursor_offset is None:
            cursor_offset = len(buffer_text(buffer))
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        ac = Autocomplete.__new__(Autocomplete)
        ac.source_buffer = buffer
        ac.document = _FakeDocument(buffer)
        ac.is_enabled = True
        ac.is_active = False
        ac.context = None
        ac.current_word_offset = 0
        ac.current_word = None
        ac.items = []
        ac.selected_item_index = None
        ac.first_item_index = None
        ac.last_tabbed_item = None
        ac.db_error = False
        ac._manual_completion = False
        ac._last_suggestions_key = None
        ac._update_suggestions_idle_id = None
        ac.widget = SimpleNamespace(queue_draw=lambda: None)
        # 候选内容不是本用例关心的部分（那需要 LaTeXDB），只看是否激活。
        ac.update_suggestions = lambda: None
        return ac, buffer

    def activate(self, text, cursor_offset=None, manual=False):
        ac, buffer = self.autocomplete(text, cursor_offset)
        ac.activate_if_possible(manual=manual)
        return ac

    def test_command_in_line_comment_does_not_activate(self):
        self.assertFalse(self.activate('Some text % \\se').is_active)

    def test_command_in_plain_text_still_activates(self):
        self.assertTrue(self.activate('Some text \\se').is_active)

    def test_escaped_percent_is_not_a_comment(self):
        self.assertTrue(self.activate('50\\% \\se').is_active)

    def test_begin_braces_in_comment_do_not_activate(self):
        self.assertFalse(self.activate('% \\begin{do').is_active)

    def test_manual_trigger_in_comment_does_not_activate(self):
        self.assertFalse(self.activate('% wor', manual=True).is_active)

    def test_manual_trigger_in_plain_text_still_activates(self):
        self.assertTrue(self.activate('wor', manual=True).is_active)

    def test_verbatim_body_does_not_activate(self):
        text = '\\begin{verbatim}\n\\se\n\\end{verbatim}'
        self.assertFalse(self.activate(text, cursor_offset=20).is_active)

    def test_verb_inline_does_not_activate(self):
        self.assertFalse(self.activate('\\verb|\\se|', cursor_offset=9).is_active)

    def test_url_argument_does_not_activate(self):
        self.assertFalse(self.activate('\\url{a \\se}', cursor_offset=10).is_active)

    def test_math_body_still_activates(self):
        self.assertTrue(self.activate('$\\se$', cursor_offset=3).is_active)

    def test_percent_typed_after_an_activated_word_closes_the_popup(self):
        r'''弹窗存活时补一个 %：前缀已不再是命令，继续悬着只会被接受成原文。'''
        ac, buffer = self.autocomplete('\\foo%')
        ac.is_active = True
        ac.current_word_offset = 0
        ac.current_word = '\\foo'

        ac.deactivate_if_necessary()

        self.assertFalse(ac.is_active)

    def test_active_popup_in_plain_text_stays_open(self):
        ac, buffer = self.autocomplete('\\foo')
        ac.is_active = True
        ac.current_word_offset = 0
        ac.current_word = '\\foo'

        ac.deactivate_if_necessary()

        self.assertTrue(ac.is_active)


class MatchingBlocksLiteralContextTest(unittest.TestCase):
    r'''verbatim 等字面环境里的伪 \end 不能顶替外层的真实配对。'''

    def matcher(self, text, cursor_offset):
        buffer = math_buffer(text)
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        document = _FakeDocument(buffer)
        document.multicursor = None
        document.controller = SimpleNamespace(
            ime_preedit=SimpleNamespace(is_composing=False))
        module = UpdateMatchingBlocks.__new__(UpdateMatchingBlocks)
        module.document = document
        module.source_buffer = buffer
        module.is_enabled = True
        return module, buffer

    def test_verbatim_end_does_not_steal_the_outer_pair(self):
        text = ('\\begin{foo}\n'
                '\\begin{verbatim}\n'
                '\\end{foo}\n'
                '\\end{verbatim}\n'
                '\\end{foo}')
        cursor = text.index('\\begin{foo}') + len('\\begin{')
        matcher, buffer = self.matcher(text, cursor)

        self.assertTrue(matcher.handle_keypress_inside_begin_or_end(
            Gdk.KEY_a, 'a'))

        self.assertEqual(buffer_text(buffer), (
            '\\begin{afoo}\n'
            '\\begin{verbatim}\n'
            '\\end{foo}\n'
            '\\end{verbatim}\n'
            '\\end{afoo}'))


class ImeGateTest(unittest.TestCase):
    r'''组字期间括号配对与 begin/end 名字同步都必须让路。

    两个入口的闸门都在第一行，因此只需假 document 带上
    controller.ime_preedit；不组字时的行为由本文件其余用例覆盖。
    '''

    def editing(self, cls, text, composing, cursor_offset=None):
        # GtkSource.Buffer：BracketCompletion 的 code-context 判据要
        # ensure_highlight / iter_has_context_class，纯 Gtk.TextBuffer 没有。
        buffer = math_buffer(text)
        buffer.set_text(text)
        if cursor_offset is None:
            cursor_offset = len(text)
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        document = _FakeDocument(buffer)
        document.multicursor = None
        document.autocomplete = SimpleNamespace(
            is_active=False, deactivate=lambda: None)
        document.controller = SimpleNamespace(
            ime_preedit=SimpleNamespace(is_composing=composing))
        module = cls.__new__(cls)
        module.document = document
        module.source_buffer = buffer
        module.autoclose_enabled = True
        module.environment_autocomplete_enabled = False
        module.bracket_selection_enabled = True
        module.completion_marks = []
        module._reconsider_idle_id = None
        module.is_enabled = True
        return module, buffer

    def test_bracket_pairing_yields_while_composing(self):
        bracket, buffer = self.editing(BracketCompletion, 'x', True)

        handled = bracket.on_keypress(None, Gdk.KEY_parenleft, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), 'x')

    def test_bracket_paired_backspace_yields_while_composing(self):
        bracket, buffer = self.editing(
            BracketCompletion, '()', True, cursor_offset=1)

        handled = bracket.on_keypress(None, Gdk.KEY_BackSpace, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), '()')

    def test_begin_end_sync_yields_while_composing(self):
        matcher, buffer = self.editing(
            UpdateMatchingBlocks, '\\begin{doc}', True)

        handled = matcher.on_keypress(None, Gdk.KEY_e, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), '\\begin{doc}')

    def test_bracket_pairing_still_works_when_not_composing(self):
        bracket, buffer = self.editing(BracketCompletion, 'x', False)

        handled = bracket.on_keypress(None, Gdk.KEY_parenleft, 0, 0)

        self.assertTrue(handled)
        self.assertEqual(buffer_text(buffer), 'x()')


class PopupJumpOutTest(unittest.TestCase):
    r'''补全弹窗激活时，按闭合括号仍要能跳出自动补出的括号对。

    is_active 守卫曾坐在 on_keypress 所有分支之前，一并屏蔽了跳出判据：打完
    ``{\textbf``（候选列表出现）再按 ``}`` 被按字面插入，得到 ``{\textbf}}``。
    跳出判据只问「光标后正好是这个闭合字符」+「配对由本编辑器补出（completion_marks
    覆盖）」，与弹窗无关，所以移到守卫之前；退格与开括号仍留在守卫之后——它们会改动
    候选的查询串，这里一并锁住，防止守卫被整段删掉。
    '''

    def scene(self, opening, typed='', before=''):
        r'''按真实打字顺序搭现场：（手打 before）→ 开括号触发自动补全 → 续写 typed。

        开括号那一刻弹窗还没出现（命令名才是查询串），补完才置 is_active，与线上
        一致。mark 几何因此由 autoclose_brackets 自己落下，end_mark 随后续插入自动
        后移，不用在用例里手摆。
        '''
        buffer = math_buffer('x')
        buffer.set_text('x')
        buffer.place_cursor(buffer.get_iter_at_offset(1))
        document = _FakeDocument(buffer)
        document.multicursor = None
        deactivated = []
        document.autocomplete = SimpleNamespace(
            is_active=False, deactivate=lambda: deactivated.append(True))
        document.controller = SimpleNamespace(
            ime_preedit=SimpleNamespace(is_composing=False))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = document
        bracket.source_buffer = buffer
        bracket.autoclose_enabled = True
        bracket.environment_autocomplete_enabled = False
        bracket.bracket_selection_enabled = True
        bracket.completion_marks = []
        bracket._reconsider_idle_id = None

        if before:
            buffer.insert_at_cursor(before)
        opening_keyval = {'[': Gdk.KEY_bracketleft, '{': Gdk.KEY_braceleft,
                          '(': Gdk.KEY_parenleft, '$': Gdk.KEY_dollar}[opening]
        self.assertTrue(bracket.on_keypress(None, opening_keyval, 0, 0))
        if typed:
            buffer.insert_at_cursor(typed)
        document.autocomplete.is_active = True
        return bracket, buffer, deactivated

    def cursor(self, buffer):
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_closing_brace_jumps_out_of_the_autoclosed_pair(self):
        r'''用户报的那条链路：``{|}`` 打完 \textbf 按 } 要跳出，不是插第二个 }。'''
        bracket, buffer, deactivated = self.scene('{', '\\textbf')
        self.assertEqual(buffer_text(buffer), 'x{\\textbf}')

        handled = bracket.on_keypress(None, Gdk.KEY_braceright, 0, 0)

        self.assertTrue(handled)
        self.assertEqual(buffer_text(buffer), 'x{\\textbf}')
        self.assertEqual(self.cursor(buffer), 10)
        # 光标已移出括号，残留候选按 Enter 会把命令插到括号外，所以必须关掉。
        self.assertEqual(deactivated, [True])
        self.assertEqual(bracket.completion_marks, [])

    def test_every_paired_key_jumps_out_with_popup_active(self):
        for opening, closing_keyval, closing in [
                ('[', Gdk.KEY_bracketright, ']'),
                ('{', Gdk.KEY_braceright, '}'),
                ('(', Gdk.KEY_parenright, ')'),
                # $ 无独立开/闭键，跳出走同一张表：$x$ 里按 $ 是收尾，不是第三个 $。
                ('$', Gdk.KEY_dollar, '$')]:
            with self.subTest(closing=closing):
                bracket, buffer, deactivated = self.scene(opening, '\\alpha')
                before = buffer_text(buffer)

                handled = bracket.on_keypress(None, closing_keyval, 0, 0)

                self.assertTrue(handled)
                self.assertEqual(buffer_text(buffer), before)
                self.assertEqual(deactivated, [True])

    def test_backspace_still_defers_to_the_popup(self):
        r'''弹窗激活时退格删的是查询串里的字符，成对删除必须让路。'''
        bracket, buffer, deactivated = self.scene('{')

        handled = bracket.on_keypress(None, Gdk.KEY_BackSpace, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), 'x{}')
        self.assertEqual(deactivated, [])

    def test_opening_bracket_still_defers_to_the_popup(self):
        r'''弹窗激活时不插新的成对括号：闭合侧凭空多出来会污染候选的查询串。'''
        bracket, buffer, deactivated = self.scene('{')

        handled = bracket.on_keypress(None, Gdk.KEY_braceleft, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), 'x{}')

    def test_backslash_still_defers_to_the_popup(self):
        r'''\ 是命令补全的主要查询字符，即便夹在自动补出的 \{\} 里也不抢。'''
        bracket, buffer, deactivated = self.scene('{', before='\\')
        self.assertEqual(buffer_text(buffer), 'x\\{\\}')
        self.assertEqual(self.cursor(buffer), 3)

        handled = bracket.on_keypress(None, Gdk.KEY_backslash, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(self.cursor(buffer), 3)
        self.assertEqual(deactivated, [])

    def test_pair_without_mark_is_left_to_the_view(self):
        r'''没有 completion mark 的闭合括号不是本编辑器补出的，不抢键。

        手打 \frac{1}{2} 后光标紧邻 } 再按 } 仍按字面插入（Tab 跳括号不看 mark，
        是另一条规则，见 test_tab_jump_brackets）。
        '''
        bracket, buffer, deactivated = self.scene('{', '\\textbf')
        bracket.completion_marks = []

        handled = bracket.on_keypress(None, Gdk.KEY_braceright, 0, 0)

        self.assertFalse(handled)
        self.assertEqual(buffer_text(buffer), 'x{\\textbf}')
        self.assertEqual(deactivated, [])


class EscapedClosingJumpTest(unittest.TestCase):
    r'''按闭合键要越过转义形态的闭合串 ``\}` ``\)`` ``\]`` ``\$``。

    ``autoclose_brackets`` 在前一个字符是 ``\`` 时把闭合侧写成 LaTeX 命令形式，
    退格成对删除（``handle_autoclosing_bracket_backspace``）与 Tab 跳括号
    （``DocumentController.jump_over_closing_bracket``）都认这两种形态，唯独打字跳过
    只比对单个闭合字符：``\{\textbf\}`` 里按 ``}`` 会插出 ``\{\textbf}\}``。
    mark 几何由 add_completion_marks 直接摆成 autoclose_brackets 落下的样子
    （转义形态前移 2、后移 2），因此不需要真实视图，纯 buffer 就能跑。
    '''

    def bracket(self, text, cursor_offset, len_before=2, len_after=2,
                marks=True, active=False):
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        document = _FakeDocument(buffer)
        deactivated = []
        document.autocomplete = SimpleNamespace(
            is_active=active, deactivate=lambda: deactivated.append(True))
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = document
        bracket.source_buffer = buffer
        bracket.autoclose_enabled = True
        bracket.environment_autocomplete_enabled = False
        bracket.completion_marks = []
        if marks:
            bracket.add_completion_marks(
                buffer.get_iter_at_mark(buffer.get_insert()), len_before, len_after)
        return bracket, buffer, deactivated

    def cursor(self, buffer):
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()

    def test_closing_key_jumps_over_the_escaped_closing(self):
        for opening, closing, closing_keyval in [
                ('{', '}', Gdk.KEY_braceright),
                ('(', ')', Gdk.KEY_parenright),
                ('[', ']', Gdk.KEY_bracketright),
                ('$', '$', Gdk.KEY_dollar)]:
            with self.subTest(closing=closing):
                # x \ <open> a <cursor> \ <close> —— 光标夹在内容与转义闭合串之间。
                text = 'x\\' + opening + 'a\\' + closing
                bracket, buffer, deactivated = self.bracket(text, 4)

                jumped = bracket.handle_autoclosing_bracket_overwrite(closing)

                self.assertTrue(jumped)
                self.assertEqual(buffer_text(buffer), text)
                self.assertEqual(self.cursor(buffer), 6)

    def test_closing_key_still_jumps_over_the_plain_closing(self):
        r'''单字符闭合侧（未转义那对）仍是跳 1 格，不能被新判据带偏。'''
        bracket, buffer, deactivated = self.bracket('x{a}', 3, 1, 1)

        self.assertTrue(bracket.handle_autoclosing_bracket_overwrite('}'))

        self.assertEqual(buffer_text(buffer), 'x{a}')
        self.assertEqual(self.cursor(buffer), 4)

    def test_backslash_still_lands_inside_the_escaped_closing(self):
        r'''\ 仍按原语义复用已有反斜杠：光标落到 '\' 与 '}' 之间，不是越过去。'''
        bracket, buffer, deactivated = self.bracket('x\\{a\\}', 4)

        self.assertTrue(bracket.handle_autoclosing_bracket_overwrite('\\'))

        self.assertEqual(buffer_text(buffer), 'x\\{a\\}')
        self.assertEqual(self.cursor(buffer), 5)

    def test_escaped_closing_without_mark_is_left_to_the_view(self):
        r'''没有 mark 覆盖就不是本编辑器补出的对，不抢键。'''
        bracket, buffer, deactivated = self.bracket('x\\{a\\}', 4, marks=False)

        self.assertFalse(bracket.handle_autoclosing_bracket_overwrite('}'))

        self.assertEqual(buffer_text(buffer), 'x\\{a\\}')
        self.assertEqual(self.cursor(buffer), 4)

    def test_escaped_closing_jumps_with_popup_active(self):
        r'''整条链路：\{\textbf|\} 且候选列表开着，按 } 要跳出而不是插字面 }。'''
        bracket, buffer, deactivated = self.bracket(
            'x\\{\\textbf\\}', 10, len_before=9, active=True)

        handled = bracket.on_keypress(None, Gdk.KEY_braceright, 0, 0)

        self.assertTrue(handled)
        self.assertEqual(buffer_text(buffer), 'x\\{\\textbf\\}')
        self.assertEqual(self.cursor(buffer), 12)
        self.assertEqual(deactivated, [True])


class DataRevisionTest(unittest.TestCase):

    def setUp(self):
        self.saved_files = LaTeXDB.files
        LaTeXDB.files = {}

    def tearDown(self):
        LaTeXDB.files = self.saved_files

    def test_bump_increments(self):
        before = LaTeXDB.data_revision

        LaTeXDB._bump_data_revision()

        self.assertEqual(LaTeXDB.data_revision, before + 1)

    def test_parse_latex_file_bumps_revision(self):
        handle, path = tempfile.mkstemp(suffix='.tex', dir='/tmp')
        os.close(handle)
        try:
            with open(path, 'w', encoding='utf-8') as file:
                file.write('\\label{sec:one}\n')
            before = LaTeXDB.data_revision

            LaTeXDB.parse_latex_file(path)

            self.assertGreater(LaTeXDB.data_revision, before)
            self.assertIn('sec:one', LaTeXDB.files[path]['labels'])
        finally:
            os.unlink(path)


def pump_idle():
    context = GLib.MainContext.default()
    while context.iteration(False):
        pass


class _RealBufferTestBase(unittest.TestCase):
    r'''在真实 GtkSource.Buffer 上驱动 Autocomplete / BracketCompletion / Session。'''

    def make_document(self, text='', cursor_offset=None):
        buffer = GtkSource.Buffer()
        buffer.set_text(text)
        if cursor_offset is None:
            cursor_offset = len(text)
        buffer.place_cursor(buffer.get_iter_at_offset(cursor_offset))
        document = _FakeDocument(buffer)
        document.controller = SimpleNamespace(
            ime_preedit=SimpleNamespace(is_composing=False))
        self.addCleanup(self._finish_session, document)
        return document, buffer

    @staticmethod
    def _finish_session(document):
        session = getattr(document, 'snippet_session', None)
        if session is not None:
            session.finish()
        pump_idle()

    def make_autocomplete(self, document, current_word, word_offset=0,
                          items=None, selected=0):
        ac = Autocomplete.__new__(Autocomplete)
        ac.source_buffer = document.source_buffer
        ac.document = document
        ac.widget = SimpleNamespace(queue_draw=lambda: None)
        ac.is_active = True
        ac._update_suggestions_idle_id = None
        ac._last_suggestions_key = None
        ac.current_word_offset = word_offset
        ac.current_word = current_word
        ac.items = items if items is not None else [{'command': '\\begin{•}'}]
        ac.selected_item_index = selected
        ac.first_item_index = 0
        ac.last_tabbed_item = None
        return ac

    def make_bracket(self, document, enabled=True):
        bracket = BracketCompletion.__new__(BracketCompletion)
        bracket.document = document
        bracket.source_buffer = document.source_buffer
        bracket.autoclose_enabled = False
        bracket.environment_autocomplete_enabled = enabled
        bracket.bracket_selection_enabled = False
        bracket.completion_marks = []
        bracket._reconsider_idle_id = None
        return bracket

    def make_key_controller(self, document):
        document.view = SimpleNamespace(
            source_view=SimpleNamespace(has_focus=lambda: True))
        controller = SnippetExpansionController.__new__(
            SnippetExpansionController)
        controller.document = document
        return controller

    def press_tab(self, controller, shift=False):
        if shift:
            return controller.on_key_pressed(
                None, Gdk.KEY_ISO_Left_Tab, 0, Gdk.ModifierType.SHIFT_MASK)
        return controller.on_key_pressed(None, Gdk.KEY_Tab, 0, 0)

    @staticmethod
    def cursor(buffer):
        return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()


class GenericBeginMirrorTest(_RealBufferTestBase):
    r'''接受通用 \begin{•}：环境名镜像到 \end{}，Tab 序列不停进空 \end{}。'''

    def setUp(self):
        self._had_gettext = hasattr(builtins, '_')
        self._saved_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text
        self._missing = object()
        self._saved_db = {
            key: getattr(LaTeXDB, key, self._missing)
            for key in ('resources_path', 'static_proposals', 'all_commands')}
        LaTeXDB.resources_path = os.path.join(REPO, 'data', 'resources')
        LaTeXDB.generate_static_proposals()

    def tearDown(self):
        for key, value in self._saved_db.items():
            if value is self._missing:
                delattr(LaTeXDB, key)
            else:
                setattr(LaTeXDB, key, value)
        if self._had_gettext:
            builtins._ = self._saved_gettext
        else:
            del builtins._

    def accept_generic(self, document):
        ac = self.make_autocomplete(document, 'beg', 0)
        self.assertTrue(ac._complete_begin_environment('•'))

    def test_real_beg_manual_candidates_item0_is_generic_begin(self):
        items = LaTeXDB.get_items('beg', None)

        self.assertGreater(len(items), 0)
        self.assertEqual(items[0]['command'], '\\begin{•}')

        document, buffer = self.make_document('beg', 3)
        ac = self.make_autocomplete(document, 'beg', 0, items=items, selected=0)

        ac.submit()

        self.assertEqual(buffer_text(buffer), '\\begin{}\n\t\n\\end{}')
        self.assertEqual(self.cursor(buffer), len('\\begin{'))
        self.assertIsNotNone(document.snippet_session)
        self.assertEqual(document.snippet_session.progress(), (1, 2))
        self.assertFalse(ac.is_active)

    def test_name_mirrors_live_and_tab_walks_body_then_outside_end(self):
        document, buffer = self.make_document('beg', 3)
        self.accept_generic(document)
        session = document.snippet_session
        controller = self.make_key_controller(document)

        typed = ''
        for index, char in enumerate('figure', start=1):
            typed += char
            buffer.insert_at_cursor(char)
            pump_idle()
            with self.subTest(typed=typed):
                self.assertEqual(
                    buffer_text(buffer),
                    '\\begin{' + typed + '}\n\t\n\\end{' + typed + '}')
                self.assertEqual(self.cursor(buffer), 7 + index)

        self.assertEqual(session.progress(), (1, 2))
        self.assertTrue(self.press_tab(controller))

        text = buffer_text(buffer)
        body = text.index('\n\t\n') + 2
        self.assertEqual(self.cursor(buffer), body)
        self.assertEqual(session.progress(), (2, 2))
        self.assertIs(document.snippet_session, session)

        buffer.insert_at_cursor('hello')
        pump_idle()

        self.assertTrue(self.press_tab(controller))
        expected = '\\begin{figure}\n\thello\n\\end{figure}'
        self.assertEqual(buffer_text(buffer), expected)
        self.assertEqual(self.cursor(buffer), len(expected))
        self.assertIsNone(document.snippet_session)
        self.assertFalse(session.next_stop())

    def test_shift_tab_from_body_returns_to_name_and_remirror_on_retype(self):
        document, buffer = self.make_document('beg', 3)
        self.accept_generic(document)
        controller = self.make_key_controller(document)

        buffer.insert_at_cursor('figure')
        pump_idle()
        self.assertTrue(self.press_tab(controller))
        self.assertTrue(self.press_tab(controller, shift=True))

        bounds = buffer.get_selection_bounds()
        self.assertEqual(len(bounds), 2)
        self.assertEqual(
            buffer.get_text(bounds[0], bounds[1], False), 'figure')
        self.assertEqual(bounds[0].get_offset(), len('\\begin{'))

        buffer.delete_selection(True, True)
        buffer.insert_at_cursor('table')
        pump_idle()
        self.assertEqual(buffer_text(buffer), '\\begin{table}\n\t\n\\end{table}')

        self.assertTrue(self.press_tab(controller))
        text = buffer_text(buffer)
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)
        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), len(text))
        self.assertIsNone(document.snippet_session)

    def test_tab_flushes_pending_mirror_before_leaving_name(self):
        document, buffer = self.make_document('beg', 3)
        self.accept_generic(document)

        buffer.insert_at_cursor('figure')

        self.assertTrue(document.snippet_session.next_stop())
        self.assertEqual(
            buffer_text(buffer), '\\begin{figure}\n\t\n\\end{figure}')
        self.assertEqual(
            self.cursor(buffer),
            buffer_text(buffer).index('\n\t\n') + 2)

    def test_existing_filled_arguments_kept_on_generic_accept(self):
        document, buffer = self.make_document('\\begin{array}{cc}', 13)
        ac = self.make_autocomplete(
            document, '\\begin{array', 0)

        self.assertTrue(ac._complete_begin_environment('•'))

        text = buffer_text(buffer)
        self.assertEqual(text, '\\begin{}{cc}\n\t\n\\end{}')
        self.assertTrue(document.snippet_session.next_stop())
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)
        self.assertTrue(document.snippet_session.next_stop())
        self.assertEqual(self.cursor(buffer), len(text))
        self.assertIsNone(document.snippet_session)

    def test_bracket_sync_does_not_clobber_mirrored_session(self):
        document, buffer = self.make_document('beg', 3)
        self.accept_generic(document)
        session = document.snippet_session
        bracket = self.make_bracket(document, enabled=True)

        buffer.insert_at_cursor('tabular')
        pump_idle()
        bracket._sync_env_name_at_cursor()

        self.assertEqual(
            buffer_text(buffer), '\\begin{tabular}\n\t\n\\end{tabular}')
        self.assertTrue(session.has_mirrors())
        self.assertIs(document.snippet_session, session)

        self.assertTrue(session.next_stop())
        self.assertEqual(
            self.cursor(buffer),
            buffer_text(buffer).index('\n\t\n') + 2)

    def test_tab_accept_path_for_generic_begin_also_mirrors(self):
        text = '\\begin{'
        document, buffer = self.make_document(text, len(text))
        ac = self.make_autocomplete(document, text, 0, items=[
            {'command': '\\begin{•}'}, {'command': '\\begin{•}'}])
        ac.selected_item_index = 0

        ac.tab()

        self.assertEqual(buffer_text(buffer), '\\begin{}\n\t\n\\end{}')
        self.assertEqual(self.cursor(buffer), len('\\begin{'))
        self.assertIsNotNone(document.snippet_session)
        self.assertTrue(document.snippet_session.has_mirrors())

    def test_name_mirror_handles_backspace_and_star(self):
        document, buffer = self.make_document('beg', 3)
        self.accept_generic(document)
        session = document.snippet_session

        buffer.insert_at_cursor('figure')
        pump_idle()
        cursor = self.cursor(buffer)
        buffer.delete(buffer.get_iter_at_offset(cursor - 1),
                      buffer.get_iter_at_offset(cursor))
        pump_idle()
        self.assertEqual(buffer_text(buffer), '\\begin{figur}\n\t\n\\end{figur}')

        buffer.insert_at_cursor('e*')
        pump_idle()
        self.assertEqual(
            buffer_text(buffer), '\\begin{figure*}\n\t\n\\end{figure*}')
        self.assertEqual(self.cursor(buffer), len('\\begin{figure*'))
        self.assertIs(document.snippet_session, session)

        self.assertTrue(session.next_stop())
        self.assertTrue(session.previous_stop())
        bounds = buffer.get_selection_bounds()
        self.assertEqual(len(bounds), 2)
        self.assertEqual(
            buffer.get_text(bounds[0], bounds[1], False), 'figure*')

    def test_mirrored_offsets_survive_source_indentation_transform(self):
        document, buffer = self.make_document('  beg', 5)

        def indent(text, start_iter):
            lines = text.split('\n')
            return '\n'.join([lines[0]] + ['  ' + line for line in lines[1:]])

        document.indent_text_with_whitespace_at_iter = indent
        ac = self.make_autocomplete(document, 'beg', 2)

        self.assertTrue(ac._complete_begin_environment('•'))

        session = document.snippet_session
        self.assertEqual(self.cursor(buffer), 2 + len('\\begin{'))
        buffer.insert_at_cursor('figure')
        pump_idle()
        text = buffer_text(buffer)
        self.assertEqual(text, '  \\begin{figure}\n  \t\n  \\end{figure}')

        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), text.index('\t') + 1)
        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), len(text))
        self.assertIsNone(document.snippet_session)

    def test_concrete_environment_keeps_literal_name_and_body_stop_only(self):
        document, buffer = self.make_document('\\begin{fig', 10)
        ac = self.make_autocomplete(document, '\\begin{fig', 0)

        self.assertTrue(ac._complete_begin_environment('figure'))

        session = document.snippet_session
        text = buffer_text(buffer)
        self.assertEqual(text, '\\begin{figure}\n\t\n\\end{figure}')
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)
        self.assertFalse(session.has_mirrors())
        self.assertEqual(session.progress(), (1, 1))
        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), len(text))
        self.assertIsNone(document.snippet_session)


class EnvironmentRequiredArgumentsOnOpenTest(_RealBufferTestBase):
    r'''打字 \begin{ 路径：必填参数 {} 幂等补齐、防重复、光标稳定与 Tab 顺序。'''

    def open_begin(self, enabled=True):
        document, buffer = self.make_document('\\begin')
        bracket = self.make_bracket(document, enabled=enabled)
        bracket.complete_environment_on_open()
        return bracket, document, buffer

    def type_name(self, bracket, name, sync_each=True):
        buffer = bracket.source_buffer
        for char in name:
            buffer.insert_at_cursor(char)
            if sync_each:
                bracket._sync_env_name_at_cursor()
        bracket._sync_env_name_at_cursor()

    def test_partial_names_never_insert_argument_braces(self):
        bracket, document, buffer = self.open_begin()

        self.type_name(bracket, 'ta')

        self.assertEqual(buffer_text(buffer), '\\begin{ta}\n\t\n\\end{ta}')
        self.assertEqual(self.cursor(buffer), len('\\begin{ta'))

    def test_tabular_argument_stop_and_full_tab_sequence(self):
        bracket, document, buffer = self.open_begin()
        controller = self.make_key_controller(document)

        self.type_name(bracket, 'tabula')
        self.assertEqual(
            buffer_text(buffer), '\\begin{tabula}\n\t\n\\end{tabula}')

        self.type_name(bracket, 'r')

        expected = rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}')
        self.assertEqual(buffer_text(buffer), expected)
        self.assertEqual(self.cursor(buffer), len('\\begin{tabular'))
        session = document.snippet_session
        self.assertIsNotNone(session)
        self.assertIsNone(session.progress())

        bracket._sync_env_name_at_cursor()
        bracket._sync_env_name_at_cursor()
        self.assertEqual(buffer_text(buffer), expected)
        self.assertIs(document.snippet_session, session)
        self.assertEqual(self.cursor(buffer), len('\\begin{tabular'))

        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), expected.index('{}') + 1)
        self.assertEqual(session.progress(), (1, 2))

        buffer.insert_at_cursor('cc')
        self.assertEqual(
            buffer_text(buffer), rendered('\\begin{tabular}{cc}\n\t•\n\\end{tabular}'))
        # 光标在参数里而非环境名里：同步不得改动参数区或光标。
        bracket._sync_env_name_at_cursor()
        self.assertEqual(self.cursor(buffer),
                         expected.index('{}') + 3)

        self.assertTrue(self.press_tab(controller))
        text = buffer_text(buffer)
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)
        self.assertEqual(session.progress(), (2, 2))

        self.assertTrue(self.press_tab(controller))
        final_text = '\\begin{tabular}{cc}\n\t\n\\end{tabular}'
        self.assertEqual(buffer_text(buffer), final_text)
        self.assertEqual(self.cursor(buffer), len(final_text))
        self.assertIsNone(document.snippet_session)
        self.assertFalse(session.next_stop())

    def test_tabularx_grows_from_tabular_without_stealing_x_into_arg(self):
        bracket, document, buffer = self.open_begin()
        controller = self.make_key_controller(document)

        self.type_name(bracket, 'tabular')
        self.assertEqual(
            buffer_text(buffer), rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}'))

        self.type_name(bracket, 'x')

        text = buffer_text(buffer)
        self.assertEqual(
            text, rendered('\\begin{tabularx}{•}{•}\n\t•\n\\end{tabularx}'))
        self.assertEqual(self.cursor(buffer), len('\\begin{tabularx'))

        first_arg = text.index('{}') + 1

        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), first_arg)
        buffer.insert_at_cursor('w')
        self.assertTrue(self.press_tab(controller))
        text = buffer_text(buffer)
        self.assertEqual(self.cursor(buffer), text.index('{}', first_arg) + 1)
        buffer.insert_at_cursor('l')
        self.assertTrue(self.press_tab(controller))
        self.assertEqual(
            self.cursor(buffer), buffer_text(buffer).index('\n\t\n') + 2)
        self.assertTrue(self.press_tab(controller))

        self.assertEqual(
            buffer_text(buffer), '\\begin{tabularx}{w}{l}\n\t\n\\end{tabularx}')
        self.assertEqual(self.cursor(buffer), len(buffer_text(buffer)))
        self.assertIsNone(document.snippet_session)

    def test_tabular_star_typed_after_tabular_gets_second_argument(self):
        bracket, document, buffer = self.open_begin()

        self.type_name(bracket, 'tabular*')

        self.assertEqual(
            buffer_text(buffer),
            rendered('\\begin{tabular*}{•}{•}\n\t•\n\\end{tabular*}'))

    def test_closing_brace_enters_first_required_argument(self):
        bracket, document, buffer = self.open_begin()
        controller = self.make_key_controller(document)
        self.type_name(bracket, 'tabular')

        cursor_before = self.cursor(buffer)
        self.assertEqual(cursor_before, len('\\begin{tabular'))
        self.assertTrue(bracket.handle_autoclosing_bracket_overwrite('}'))

        text = buffer_text(buffer)
        self.assertEqual(text, rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}'))
        self.assertEqual(self.cursor(buffer), text.index('{}') + 1)

        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)
        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), len(text))
        self.assertIsNone(document.snippet_session)

    def test_closing_brace_after_filled_argument_goes_to_body(self):
        bracket, document, buffer = self.open_begin()
        self.type_name(bracket, 'tabular')
        first_inner = buffer_text(buffer).index('{}') + 1
        buffer.place_cursor(buffer.get_iter_at_offset(first_inner))
        buffer.insert_at_cursor('cc')

        # 光标回到环境名里再敲 } 跳出：参数已填实参，直接到正文。
        text_before = buffer_text(buffer)
        close_brace = text_before.index('}')
        buffer.place_cursor(buffer.get_iter_at_offset(close_brace))
        bracket._sync_env_name_at_cursor()

        self.assertTrue(bracket.handle_autoclosing_bracket_overwrite('}'))
        text = buffer_text(buffer)
        self.assertIn('{cc}', text)
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)

    def test_preexisting_filled_arguments_never_get_extra_braces(self):
        document, buffer = self.make_document('\\begin')
        bracket = self.make_bracket(document)
        bracket.complete_environment_on_open()
        buffer.insert_at_cursor('tabular')
        after_name = len('\\begin{tabular}')
        buffer.insert(buffer.get_iter_at_offset(after_name), '{cc}')
        buffer.place_cursor(buffer.get_iter_at_offset(len('\\begin{tabular')))

        bracket._sync_env_name_at_cursor()
        bracket._sync_env_name_at_cursor()

        expected = rendered('\\begin{tabular}{cc}\n\t•\n\\end{tabular}')
        self.assertEqual(buffer_text(buffer), expected)
        self.assertEqual(self.cursor(buffer), len('\\begin{tabular'))
        session = document.snippet_session
        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), expected.index('\n\t\n') + 2)
        self.assertTrue(session.next_stop())
        self.assertEqual(self.cursor(buffer), len(expected))

    def test_user_columns_typed_into_auto_argument_survive_name_resync(self):
        bracket, document, buffer = self.open_begin()
        self.type_name(bracket, 'tabular')
        inner = buffer_text(buffer).index('{}') + 1
        buffer.place_cursor(buffer.get_iter_at_offset(inner))
        buffer.insert_at_cursor('c')

        buffer.place_cursor(buffer.get_iter_at_offset(10))
        bracket._sync_env_name_at_cursor()

        expected = rendered('\\begin{tabular}{c}\n\t•\n\\end{tabular}')
        self.assertEqual(buffer_text(buffer), expected)
        self.assertEqual(self.cursor(buffer), 10)

    def test_unclosed_user_argument_text_is_never_doubled(self):
        document, buffer = self.make_document('\\begin')
        bracket = self.make_bracket(document)
        bracket.complete_environment_on_open()
        buffer.insert_at_cursor('tabular')
        buffer.insert(buffer.get_iter_at_offset(len('\\begin{tabular}')), '{cc')
        before_sync = buffer_text(buffer)

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), before_sync)
        self.assertEqual(self.cursor(buffer), len('\\begin{tabular'))

    def test_shrinking_name_removes_only_empty_auto_arguments(self):
        bracket, document, buffer = self.open_begin()
        self.type_name(bracket, 'tabularx')
        self.assertIn('{}{}', buffer_text(buffer))

        cursor = self.cursor(buffer)
        buffer.delete(buffer.get_iter_at_offset(cursor - 1),
                      buffer.get_iter_at_offset(cursor))
        bracket._sync_env_name_at_cursor()

        self.assertEqual(
            buffer_text(buffer), rendered('\\begin{tabular}{•}\n\t•\n\\end{tabular}'))
        self.assertEqual(self.cursor(buffer), len('\\begin{tabular'))

        cursor = self.cursor(buffer)
        buffer.delete(buffer.get_iter_at_offset(cursor - 1),
                      buffer.get_iter_at_offset(cursor))
        bracket._sync_env_name_at_cursor()

        self.assertEqual(
            buffer_text(buffer), '\\begin{tabula}\n\t\n\\end{tabula}')
        self.assertEqual(self.cursor(buffer), len('\\begin{tabula'))
        session = document.snippet_session
        self.assertTrue(session.next_stop())
        self.assertEqual(
            self.cursor(buffer), buffer_text(buffer).index('\n\t\n') + 2)

    def test_nested_braces_in_typed_argument_keep_marks_and_tab_order(self):
        bracket, document, buffer = self.open_begin()
        controller = self.make_key_controller(document)
        self.type_name(bracket, 'tabularx')
        arg1_inner = buffer_text(buffer).index('{}') + 1
        buffer.place_cursor(buffer.get_iter_at_offset(arg1_inner))

        buffer.insert_at_cursor('p{2cm}')
        self.assertEqual(
            buffer_text(buffer), '\\begin{tabularx}{p{2cm}}{}\n\t\n\\end{tabularx}')

        # 参数里嵌套 {} 时 match_environment_tail 不再匹配，同步直接让路，
        # 不增删任何 {}；会话 marks 仍追踪停靠位置。
        before_sync = buffer_text(buffer)
        bracket._sync_env_name_at_cursor()
        self.assertEqual(buffer_text(buffer), before_sync)

        arg1_end = buffer_text(buffer).index('p{2cm}') + len('p{2cm}')
        buffer.place_cursor(buffer.get_iter_at_offset(arg1_end))
        self.assertTrue(self.press_tab(controller))
        text = buffer_text(buffer)
        second_inner = text.index('{}') + 1
        self.assertEqual(self.cursor(buffer), second_inner)
        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), text.index('\n\t\n') + 2)

    def test_list_environment_still_gets_one_item_and_no_brace_args(self):
        bracket, document, buffer = self.open_begin()
        controller = self.make_key_controller(document)

        self.type_name(bracket, 'itemize')
        bracket._sync_env_name_at_cursor()

        expected = rendered('\\begin{itemize}\n\t\\item •\n\\end{itemize}')
        self.assertEqual(buffer_text(buffer), expected)

        self.assertTrue(self.press_tab(controller))
        self.assertEqual(
            self.cursor(buffer), expected.index('\\item ') + len('\\item '))
        self.assertTrue(self.press_tab(controller))
        self.assertEqual(self.cursor(buffer), len(expected))
        self.assertIsNone(document.snippet_session)

    def test_disabled_environment_autocomplete_leaves_arguments_alone(self):
        text = '\\begin{tabular}\n\t\n\\end{tabular}'
        document, buffer = self.make_document(text, len('\\begin{tabular'))
        session = snippet_session.SnippetSession(
            document, parse_template_body('\\begin{tabular}\n\t•\n\\end{tabular}'),
            0, activate=False)
        document.snippet_session = session
        bracket = self.make_bracket(document, enabled=False)

        bracket._sync_env_name_at_cursor()

        self.assertEqual(buffer_text(buffer), text)


class RealKeyPipelineEnvironmentTest(_RealBufferTestBase):
    r'''按真实 CAPTURE 顺序串起三个控制器与默认插入，跑完整敲键链路。

    顺序：scrolled_window 上的 SnippetExpansionController → source_view 上
    后挂载的 BracketCompletion → 先挂载的 UpdateMatchingBlocks → GtkTextView
    默认插入；每个按键后冲刷 idle（名字同步 / 会话镜像）。
    '''

    def setUp(self):
        self.document, self.buffer = self.make_document('')
        manager = GtkSource.LanguageManager.get_default()
        language = manager.get_language('latex')
        if language is None:
            self.skipTest('latex language spec unavailable')
        self.buffer.set_language(language)
        self.buffer.set_highlight_syntax(True)
        self.document.multicursor = None

        self.bracket = BracketCompletion.__new__(BracketCompletion)
        self.bracket.document = self.document
        self.bracket.source_buffer = self.buffer
        self.bracket.autoclose_enabled = True
        self.bracket.environment_autocomplete_enabled = True
        self.bracket.bracket_selection_enabled = True
        self.bracket.completion_marks = []
        self.bracket._reconsider_idle_id = None
        # _FakeDocument 没有 Observable 信号；BracketCompletion.__init__ 原本
        # 监听 document 的 changed / cursor_position_changed 去抖到 idle，这里
        # 直接桥接真实 buffer 信号，让 idle 同步链路与真机一致。
        self.buffer.connect(
            'changed',
            lambda b: self.bracket.on_buffer_changed(self.document))
        self.buffer.connect(
            'notify::cursor-position',
            lambda b, pspec: self.bracket.on_cursor_position_changed(
                self.document))
        self.addCleanup(self._cancel_reconsider)

        self.umb = UpdateMatchingBlocks.__new__(UpdateMatchingBlocks)
        self.umb.document = self.document
        self.umb.source_buffer = self.buffer
        self.umb.is_enabled = True

        self.key_controller = self.make_key_controller(self.document)

    def _cancel_reconsider(self):
        if self.bracket._reconsider_idle_id is not None:
            GLib.Source.remove(self.bracket._reconsider_idle_id)
            self.bracket._reconsider_idle_id = None

    def press_key(self, keyval, char=None, state=0):
        if self.key_controller.on_key_pressed(None, keyval, 0, state):
            pump_idle()
            return
        if self.bracket.on_keypress(None, keyval, 0, state):
            pump_idle()
            return
        if self.umb.on_keypress(None, keyval, 0, state):
            pump_idle()
            return
        if keyval == Gdk.KEY_BackSpace:
            cursor = self.cursor(self.buffer)
            if cursor > 0:
                self.buffer.delete(
                    self.buffer.get_iter_at_offset(cursor - 1),
                    self.buffer.get_iter_at_offset(cursor))
        elif char is not None:
            if self.buffer.get_has_selection():
                self.buffer.delete_selection(True, True)
            self.buffer.insert_at_cursor(char)
        pump_idle()

    def type_text(self, text):
        for char in text:
            keyval = Gdk.unicode_to_keyval(ord(char))
            self.press_key(keyval, char)

    def test_typed_tabular_full_key_flow_to_columns_body_and_exit(self):
        self.type_text('\\begin')
        self.press_key(Gdk.KEY_braceleft)

        self.assertEqual(buffer_text(self.buffer), '\\begin{}\n\t\n\\end{}')

        self.type_text('tabular')
        text = self.buffer_text()
        self.assertEqual(text, '\\begin{tabular}{}\n\t\n\\end{tabular}')
        self.assertEqual(self.cursor(self.buffer), len('\\begin{tabular'))

        self.press_key(Gdk.KEY_braceright)
        self.assertEqual(self.cursor(self.buffer), text.index('{}') + 1)

        self.type_text('cc')
        self.assertIn('{cc}', self.buffer_text())

        self.press_key(Gdk.KEY_Tab)
        text = self.buffer_text()
        self.assertEqual(self.cursor(self.buffer), text.index('\n\t\n') + 2)

        self.type_text('x')
        self.press_key(Gdk.KEY_Tab)

        final_text = '\\begin{tabular}{cc}\n\tx\n\\end{tabular}'
        self.assertEqual(self.buffer_text(), final_text)
        self.assertEqual(self.cursor(self.buffer), len(final_text))
        self.assertIsNone(self.document.snippet_session)

    def test_generic_accept_name_flow_with_update_matching_blocks(self):
        self.type_text('beg')
        ac = self.make_autocomplete(self.document, 'beg', 0)
        self.assertTrue(ac._complete_begin_environment('•'))
        self.document.autocomplete.is_active = False

        self.type_text('figure')

        self.assertEqual(
            self.buffer_text(), '\\begin{figure}\n\t\n\\end{figure}')
        session = self.document.snippet_session
        self.assertIsNotNone(session)

        self.press_key(Gdk.KEY_Tab)
        self.press_key(Gdk.KEY_ISO_Left_Tab, state=Gdk.ModifierType.SHIFT_MASK)
        bounds = self.buffer.get_selection_bounds()
        self.assertEqual(len(bounds), 2)
        self.assertEqual(
            self.buffer.get_text(bounds[0], bounds[1], False), 'figure')

        self.press_key(Gdk.KEY_Tab)
        self.type_text('hi')
        self.press_key(Gdk.KEY_Tab)

        final_text = '\\begin{figure}\n\thi\n\\end{figure}'
        self.assertEqual(self.buffer_text(), final_text)
        self.assertEqual(self.cursor(self.buffer), len(final_text))
        self.assertIsNone(self.document.snippet_session)

    def buffer_text(self):
        return buffer_text(self.buffer)


if __name__ == '__main__':
    unittest.main()
