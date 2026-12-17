# coding: utf-8

import os
from pathlib import Path
import unittest

from setzer.workspace import document_capabilities


REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))


class DummyDocument:
    def __init__(self, kind):
        self.kind = kind

    def is_buildable_document(self):
        return self.kind in ('latex', 'typst')

    def is_latex_document(self):
        return self.kind == 'latex'

    def is_typst_document(self):
        return self.kind == 'typst'


def source(*parts):
    return REPO.joinpath(*parts).read_text(encoding='utf-8')


class DocumentCapabilitiesTests(unittest.TestCase):

    def test_buildable_documents_can_preview_and_show_structure(self):
        for kind in ('latex', 'typst'):
            document = DummyDocument(kind)
            self.assertTrue(document_capabilities.is_root_candidate(document))
            self.assertTrue(document_capabilities.can_show_preview(document))
            self.assertTrue(
                document_capabilities.can_show_document_structure(document))
            self.assertTrue(
                document_capabilities.can_toggle_left_sidebar(document))

    def test_symbols_remain_latex_only(self):
        self.assertTrue(
            document_capabilities.can_show_symbols(DummyDocument('latex')))
        self.assertFalse(
            document_capabilities.can_show_symbols(DummyDocument('typst')))
        self.assertFalse(
            document_capabilities.can_show_symbols(DummyDocument('bibtex')))

    def test_non_buildable_and_missing_documents_have_no_build_views(self):
        for document in (DummyDocument('bibtex'), DummyDocument('other'), None):
            self.assertFalse(document_capabilities.is_root_candidate(document))
            self.assertFalse(document_capabilities.can_show_preview(document))
            self.assertFalse(
                document_capabilities.can_show_document_structure(document))
            self.assertFalse(
                document_capabilities.can_toggle_left_sidebar(document))


class TypstEntryPointSourceTests(unittest.TestCase):

    def test_root_selection_lists_buildable_documents(self):
        view = source('setzer/popovers/document_switcher',
                      'document_switcher_viewgtk.py')
        self.assertIn('document_capabilities.is_root_candidate(d)', view)
        self.assertNotIn('d.is_latex_document()', view)

    def test_unset_uses_the_active_projects_root(self):
        switcher = source('setzer/popovers/document_switcher',
                          'document_switcher.py')
        self.assertIn('unset_explicit_root_document()', switcher)
        self.assertNotIn("root_document = self.workspace.root_document", switcher)

    def test_headerbar_uses_shared_capabilities(self):
        headerbar = source('setzer/workspace/headerbar/headerbar.py')
        self.assertIn('can_toggle_left_sidebar(', headerbar)
        self.assertIn('can_show_preview(', headerbar)

    def test_view_toggle_actions_gate_on_document_object(self):
        '''Actions 门控必须传文档对象，而不是 document_active 布尔。

        document_active 只是 document != None；把它传给只接受文档对象的
        能力判断会让 getattr 永远返回 None，导致 F9 / F12 / Ctrl+Shift+B
        对应的窗口动作恒为 disabled、application accel 永不触发。
        '''
        actions = source('setzer/workspace/actions/actions.py')
        for call in ('can_toggle_left_sidebar(document)',
                     'can_show_document_structure(document)',
                     'can_show_symbols(document)'):
            self.assertIn(call, actions)
            self.assertNotIn(call.replace('(document)', '(document_active)'),
                             actions)

    def test_typst_help_page_and_entries_exist(self):
        guide = REPO.joinpath('data', 'resources', 'help',
                              'typst_neosetzer.html')
        self.assertTrue(guide.is_file())
        actions = source('setzer/workspace/actions/actions.py')
        self.assertIn("add_action('show-typst-help'", actions)
        self.assertIn("TYPST_HELP_PAGE = 'typst_neosetzer.html'", actions)
        menu = source('setzer/popovers/hamburger_menu/hamburger_menu.py')
        self.assertIn('win.show-help', menu)
        self.assertNotIn('win.show-typst-help', menu)
        self.assertIn("'open-typst-help'", source(
            'setzer/command_palette/catalog.py'))

    def test_tutorial_does_not_limit_starting_documents_to_latex(self):
        tutorial = source('setzer/dialogs/first_run_tutorial',
                          'tutorial_content.py')
        self.assertNotIn('Use Open or New LaTeX', tutorial)
        self.assertIn('LaTeX or Typst document', tutorial)


if __name__ == '__main__':
    unittest.main()
