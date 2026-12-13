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
    from gi.repository import Gdk, Gtk, GtkSource

    from setzer.app.latex_db import LaTeXDB
    from setzer.document import snippet_session
    from setzer.document.autocomplete.autocomplete import Autocomplete
    from setzer.document.autocomplete.autocomplete_controller import (
        AutocompleteController, find_im_context)
    from setzer.document.bracket_completion.bracket_completion import (
        BracketCompletion)
    from setzer.snippets.placeholders import parse_template_body
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gdk = Gtk = GtkSource = LaTeXDB = Autocomplete = AutocompleteController = None
    BracketCompletion = None
    snippet_session = parse_template_body = None
    find_im_context = None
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


class _FakeDocument(object):
    '''Autocomplete 用到的最小 Document 接口，line 文本直接读真实 buffer。'''

    def __init__(self, buffer):
        self.source_buffer = buffer
        self.snippet_session = None
        self._suppress_auto_indent = False
        # BracketCompletion 接受提案后会调 autocomplete.deactivate()。
        self.autocomplete = SimpleNamespace(deactivate=lambda: None)

    def get_chars_at_cursor(self, number_of_chars):
        # 与真 Document 同义：取光标处往后 number_of_chars 个字符。
        start = self.source_buffer.get_iter_at_mark(
            self.source_buffer.get_insert())
        end = start.copy()
        end.forward_chars(number_of_chars)
        return self.source_buffer.get_text(start, end, False)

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
        _document_insert_parsed_body()(self, text, parse_template_body,
                                       start_offset, activate_session)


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


class ImeTrackingTest(unittest.TestCase):

    @unittest.skipUnless(_display_ready, 'needs a GDK display')
    def test_find_im_context_from_source_view(self):
        context = find_im_context(GtkSource.View())

        self.assertIsNotNone(context)
        self.assertIsInstance(context, Gtk.IMContext)

    def test_preedit_signals_toggle_composing(self):
        controller = AutocompleteController.__new__(AutocompleteController)
        controller._ime_composing = False

        controller._on_im_preedit_start(None)
        self.assertTrue(controller.ime_composing)

        controller._on_im_preedit_end(None)
        self.assertFalse(controller.ime_composing)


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


if __name__ == '__main__':
    unittest.main()
