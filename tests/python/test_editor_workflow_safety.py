#!/usr/bin/env python3
# coding: utf-8

'''Static contracts for unsaved-document safety and VS Code-style tab MRU.

These tests deliberately avoid GTK and a running main loop. They inspect the
real method bodies with AST and execute small stateful helpers with stubs.
'''

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
ACTIONS = ROOT / 'setzer/workspace/actions/actions.py'
WORKSPACE = ROOT / 'setzer/workspace/workspace.py'
SETTINGS = ROOT / 'setzer/settings/settings.py'
ACCELS = ROOT / 'setzer/keyboard_shortcuts/shortcut_accels.py'
DOCUMENT = ROOT / 'setzer/document/document.py'


def class_methods(path, class_name, *names):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('missing methods in {}: {}'.format(path, missing))
    module = ast.Module(body=selected, type_ignores=[])
    namespace = {}
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'),
         namespace)
    return {name: namespace[name] for name in names}


def bind(method, self):
    def bound(*args, **kwargs):
        return method(self, *args, **kwargs)
    return bound


class _Buffer:
    def __init__(self, modified):
        self.modified = modified

    def get_modified(self):
        return self.modified


class _Document:
    def __init__(self, name, modified=True, filename=None):
        self.name = name
        self.source_buffer = _Buffer(modified)
        self.filename = filename

    def get_filename(self):
        return self.filename


class SaveQueueTests(unittest.TestCase):

    def _actions(self, documents):
        methods = class_methods(
            ACTIONS, 'Actions', '_save_documents_sequentially')
        actions = type('ActionsStub', (), {})()
        actions.workspace = type('WorkspaceStub', (), {})()
        actions.workspace.open_documents = list(documents)
        actions.workspace.set_active_document = lambda document: None
        dialog = type('SaveDialogStub', (), {})()
        self.save_calls = []

        def run(document, callback, arguments):
            self.save_calls.append((document, callback, arguments))

        dialog.run = run
        dialog.save_named = run
        locator = type('LocatorStub', (), {})()
        locator.get_dialog = lambda name: dialog
        actions._save_documents_sequentially = bind(
            methods['_save_documents_sequentially'], actions)
        return actions, locator

    def test_cancelled_save_stops_queue_and_reports_failure(self):
        first = _Document('first')
        second = _Document('second')
        actions, locator = self._actions([first, second])
        finished = []
        # The extracted method resolves DialogLocator from its defining global
        # namespace. Re-extract with a controlled namespace for this test.
        methods = class_methods(
            ACTIONS, 'Actions', '_save_documents_sequentially')
        function = methods['_save_documents_sequentially']
        function.__globals__['DialogLocator'] = locator
        actions._save_documents_sequentially = bind(function, actions)

        actions._save_documents_sequentially(
            [first, second], finished.append)
        self.assertEqual(len(self.save_calls), 1)
        document, callback, arguments = self.save_calls[0]
        self.assertIs(document, first)
        arguments['_track_save_result'] = True
        arguments['save_success'] = False
        callback(arguments)

        self.assertEqual(finished, [False])
        self.assertEqual(len(self.save_calls), 1)

    def test_untitled_unmodified_document_is_still_named(self):
        document = _Document('new', modified=False, filename=None)
        actions, locator = self._actions([document])
        methods = class_methods(
            ACTIONS, 'Actions', '_save_documents_sequentially')
        function = methods['_save_documents_sequentially']
        function.__globals__['DialogLocator'] = locator
        actions._save_documents_sequentially = bind(function, actions)

        actions._save_documents_sequentially([document], lambda ok: None)
        self.assertEqual(len(self.save_calls), 1)
        self.assertIs(self.save_calls[0][0], document)


class DocumentMruTests(unittest.TestCase):

    def setUp(self):
        methods = class_methods(
            WORKSPACE, 'Workspace', 'switch_document_mru',
            'confirm_document_switch', '_note_document_activated')
        self.workspace = type('WorkspaceStub', (), {})()
        self.workspace.open_documents = []
        self.workspace.active_document = None
        self.workspace._document_mru = []
        self.workspace._document_switch_cycling = False

        def set_active_document(document, _mru_cycle=False):
            self.workspace.active_document = document

        self.workspace.set_active_document = set_active_document
        for name, method in methods.items():
            setattr(self.workspace, name, bind(method, self.workspace))

    def _activate(self, document):
        self.workspace.active_document = document
        self.workspace._note_document_activated(document)

    def test_ctrl_tab_cycles_toward_older_tabs_without_rewriting_mru(self):
        a, b, c = (_Document(name, modified=False) for name in 'abc')
        self.workspace.open_documents = [a, b, c]
        for document in (a, b, c):
            self._activate(document)
        self.workspace.active_document = c

        self.workspace.switch_document_mru(1)
        self.assertIs(self.workspace.active_document, b)
        self.assertEqual(self.workspace._document_mru, [a, b, c])
        self.workspace.switch_document_mru(1)
        self.assertIs(self.workspace.active_document, a)
        self.workspace.confirm_document_switch()
        self.assertEqual(self.workspace._document_mru, [b, c, a])

    def test_reverse_and_ordinary_activation_update_order(self):
        a, b, c = (_Document(name, modified=False) for name in 'abc')
        self.workspace.open_documents = [a, b, c]
        for document in (a, b, c):
            self._activate(document)
        self.workspace.active_document = c

        self.workspace.switch_document_mru(-1)
        self.assertIs(self.workspace.active_document, a)
        self.workspace.confirm_document_switch()
        self.assertEqual(self.workspace._document_mru, [b, c, a])

        self._activate(b)
        self.assertEqual(self.workspace._document_mru, [c, a, b])


class ShortcutAndEncodingContractTests(unittest.TestCase):

    def test_f7_is_view_pdf_and_forward_sync_is_shift_f7(self):
        source = SETTINGS.read_text(encoding='utf-8')
        self.assertIn("['view_pdf'] = 'F7'", source)
        self.assertIn("['forward_sync'] = '<Shift>F7'", source)
        self.assertIn("'forward_sync': ('F7', '<Shift>F7')", source)
        self.assertIn("migrating_f7 = 'view_pdf' not in shortcuts", source)
        self.assertIn("if action == 'forward_sync' and not migrating_f7:", source)
        self.assertIn("['switch_document_reverse'] = '<Control><Shift>Tab'", source)

        accels = ACCELS.read_text(encoding='utf-8')
        self.assertIn("'view_pdf': 'win.view-pdf'", accels)
        self.assertIn("'switch_document_reverse': 'win.switch-document-reverse'", accels)

    def test_magnifier_factory_defaults_off(self):
        source = SETTINGS.read_text(encoding='utf-8')
        self.assertIn("self.defaults['preferences']['use_magnifier'] = False", source)

    def test_encoding_error_never_falls_back_to_replace(self):
        tree = ast.parse(DOCUMENT.read_text(encoding='utf-8'))
        save = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == 'save_to_disk')
        source = ast.get_source_segment(DOCUMENT.read_text(encoding='utf-8'), save)
        # 注释里允许提到 errors='replace'（说明为什么禁用），只检查可执行代码。
        code = '\n'.join(line for line in source.splitlines()
                         if not line.lstrip().startswith('#'))
        self.assertNotIn("errors='replace'", code)
        self.assertNotIn("text.encode('utf-8'", code)
        self.assertIn('return False', source)



class LabelHitRangeTest(unittest.TestCase):

    def test_click_after_closed_cite_is_not_a_citation_hit(self):
        from types import SimpleNamespace

        text = (' & \\multicolumn{4}{p{10cm}|}{DemoTool\\cite{demotool} '
                '给出了一种通用的基线方法。}')
        method = class_methods(DOCUMENT, 'Document', 'get_label_at_iter')[
            'get_label_at_iter']

        class DocumentStub:
            _REF_COMMANDS = frozenset(['cite'])
            source_buffer = SimpleNamespace(get_iter_at_line=lambda line: (
                True, SimpleNamespace(get_offset=lambda: 0)))

            def is_latex_document(self):
                return True

            def get_line(self, line):
                return text

            def label_at(self, col):
                click = SimpleNamespace(get_offset=lambda: col,
                                        get_line=lambda: 0)
                return method(self, click)

        document = DocumentStub()
        command = text.index('\cite')
        inside = text.index('demotool')
        after = text.index('给出了一种通用')
        self.assertEqual(document.label_at(command + 2), 'demotool')
        self.assertEqual(document.label_at(inside + 2), 'demotool')
        self.assertIsNone(document.label_at(after + 2))
        self.assertIsNone(document.label_at(len(text) - 1))


if __name__ == '__main__':
    unittest.main()
