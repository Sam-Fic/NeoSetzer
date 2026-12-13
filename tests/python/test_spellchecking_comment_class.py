#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

r'''项目自带 latex.lang 注释上下文语法 class 的回归测试。

`%` 行注释里的词曾被拼写检查标红，而 \begin{comment} 环境里的不会——
检查器以 no-spell-check 语法 class 为跳过判据（spellchecking.py
_check_line_range 的 iter_has_context_class 查询），该 class 此前只标在
comment-env 上，漏了 end-line-comment。本用例用真实 GtkSource.Buffer
验证两类注释同担 no-spell-check / code-context，正文不受影响。
'''

import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LANGUAGE_SPECS = os.path.join(REPO, 'data', 'resources', 'language-specs')

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import Gtk, GtkSource
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gtk = GtkSource = None
    _IMPORT_ERROR = error


def setUpModule():
    if GtkSource is None:
        raise unittest.SkipTest('PyGObject/GtkSource unavailable: %s' % _IMPORT_ERROR)
    try:
        Gtk.init()
    except Exception:
        pass
    # 项目 latex.lang 需排在系统 language-specs 之前才是被测对象。
    manager = GtkSource.LanguageManager.get_default()
    search_path = list(manager.get_search_path())
    if _LANGUAGE_SPECS not in search_path:
        manager.set_search_path([_LANGUAGE_SPECS] + search_path)


def latex_buffer(text):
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


class TestCommentContextClasses(unittest.TestCase):
    def has_class_on_word(self, buffer, text, needle, syntax_class):
        '''与检查器同口径：词首与词尾（含）两个 iter 都带该 class 才算命中。'''
        start = text.index(needle)
        start_iter = buffer.get_iter_at_offset(start)
        end_iter = buffer.get_iter_at_offset(start + len(needle) - 1)
        return (buffer.iter_has_context_class(start_iter, syntax_class)
                and buffer.iter_has_context_class(end_iter, syntax_class))

    def test_line_comment_words_skip_spellcheck(self):
        text = 'Hello world % mispld zebra\nplain prose here\n'
        buffer = latex_buffer(text)
        for needle in ('mispld', 'zebra'):
            with self.subTest(needle=needle):
                self.assertTrue(
                    self.has_class_on_word(buffer, text, needle,
                                           'no-spell-check'))

    def test_prose_around_line_comment_still_checked(self):
        text = 'Hello world % mispld word\nplain prose here\n'
        buffer = latex_buffer(text)
        self.assertFalse(
            self.has_class_on_word(buffer, text, 'Hello', 'no-spell-check'))
        self.assertFalse(
            self.has_class_on_word(buffer, text, 'prose', 'no-spell-check'))

    def test_line_comment_matches_comment_env(self):
        comment_env = '\\begin{comment}\nmispld text\n\\end{comment}\n'
        line_comment = 'x % mispld text\n'
        env_buffer = latex_buffer(comment_env)
        line_buffer = latex_buffer(line_comment)
        for syntax_class in ('no-spell-check', 'code-context'):
            with self.subTest(syntax_class=syntax_class):
                self.assertTrue(
                    self.has_class_on_word(env_buffer, comment_env,
                                           'mispld', syntax_class))
                self.assertTrue(
                    self.has_class_on_word(line_buffer, line_comment,
                                           'mispld', syntax_class))


if __name__ == '__main__':
    unittest.main()
