#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Headless tests for ``setzer.helpers.folder_project``.'''

import os
from pathlib import Path
import tempfile
import unittest

from setzer.helpers.folder_project import find_main_documents, is_beamer_source


def write(directory, name, text):
    path = Path(directory) / name
    path.write_text(text, encoding='utf-8')
    return str(path)


class FindMainDocumentsTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_folder_returns_nothing(self):
        self.assertEqual(find_main_documents(self.folder), [])

    def test_single_documentclass_file_wins_and_chapters_are_not_candidates(self):
        main = write(self.folder, 'main.tex', '\\documentclass{article}\n')
        write(self.folder, 'chapter.tex', '\\chapter{One}\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_folder_name_match_wins_between_two_documentclasses(self):
        write(self.folder, 'article.tex', '\\documentclass{article}\n')
        main = write(
            self.folder, os.path.basename(self.folder) + '.tex',
            '\\documentclass{article}\n')
        self.assertEqual(find_main_documents(self.folder)[0], main)

    def test_subfiles_wrapper_is_not_a_candidate(self):
        main = write(self.folder, 'paper.tex', '\\documentclass{article}\n')
        write(
            self.folder, 'chapter.tex',
            '\\documentclass[../paper.tex]{subfiles}\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_commented_documentclass_is_ignored(self):
        write(
            self.folder, 'chapter.tex',
            '% \\documentclass{article}\n\\section{One}\n')
        main = write(self.folder, 'main.tex', '\\documentclass{book}\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_two_standalone_documents_are_both_offered(self):
        first = write(self.folder, 'alpha.tex', '\\documentclass{article}\n')
        second = write(self.folder, 'beta.tex', '\\documentclass{report}\n')
        self.assertEqual(find_main_documents(self.folder), [first, second])

    def test_folder_with_only_chapters_returns_them_as_fallback(self):
        chapter = write(self.folder, 'chapter.tex', '\\section{One}\n')
        self.assertEqual(find_main_documents(self.folder), [chapter])

    def test_class_with_option_is_recognised(self):
        main = write(
            self.folder, 'main.tex',
            '\\documentclass[12pt,a4paper]{scrartcl}\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_only_top_level_tex_files_are_listed(self):
        main = write(self.folder, 'main.tex', '\\documentclass{article}\n')
        os.mkdir(os.path.join(self.folder, 'chapters'))
        write(
            os.path.join(self.folder, 'chapters'), 'one.tex',
            '\\documentclass{article}\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_top_level_typst_document_is_a_candidate(self):
        main = write(self.folder, 'main.typ', '#set text(size: 11pt)\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_nested_latex_main_is_found_when_top_level_has_no_main(self):
        chapter = write(self.folder, 'chapter.tex', '\\section{One}\n')
        os.mkdir(os.path.join(self.folder, 'src'))
        main = write(
            os.path.join(self.folder, 'src'), 'main.tex',
            '\\documentclass{article}\n')
        self.assertEqual(find_main_documents(self.folder), [main])
        self.assertNotEqual(find_main_documents(self.folder), [chapter])

    def test_nested_typst_main_is_found(self):
        os.mkdir(os.path.join(self.folder, 'paper'))
        main = write(
            os.path.join(self.folder, 'paper'), 'main.typ',
            '#set document(title: "Paper")\n')
        self.assertEqual(find_main_documents(self.folder), [main])

    def test_nested_typst_library_is_not_offered_as_a_main(self):
        os.mkdir(os.path.join(self.folder, 'src'))
        write(os.path.join(self.folder, 'src'), 'lib.typ', '#let x = 1\n')
        self.assertEqual(find_main_documents(self.folder), [])

    def test_missing_folder_is_safe(self):
        self.assertEqual(
            find_main_documents(os.path.join(self.folder, 'missing')), [])


class IsBeamerSourceTest(unittest.TestCase):

    def test_plain_beamer(self):
        self.assertTrue(is_beamer_source(
            '\\documentclass{beamer}\n\\begin{document}\n\\end{document}\n'))

    def test_option_class_list(self):
        self.assertTrue(is_beamer_source('\\documentclass[12pt]{beamer,handout}\n'))

    def test_article_is_not_beamer(self):
        self.assertFalse(is_beamer_source('\\documentclass{article}\n'))

    def test_commented_beamer_does_not_count(self):
        # 模板里常见的注释备选行，不能把 article 文档误判成 beamer。
        self.assertFalse(is_beamer_source(
            '% \documentclass{beamer}\n\\documentclass{article}\n'))

    def test_no_documentclass_returns_false(self):
        self.assertFalse(is_beamer_source('\\chapter{One}\n'))
        self.assertFalse(is_beamer_source(''))


if __name__ == '__main__':
    unittest.main()