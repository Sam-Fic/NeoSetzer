# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''评论提示词渲染、筛选与宿主 AI 批注创建的无显示单元测试。'''

import os
import tempfile
import unittest

from setzer.collab.comment_prompts import (
    DEFAULT_PROMPT_TEMPLATE, render_comment_prompt, select_comment_threads,
    sort_comment_threads, thread_markdown_lines)


def make_thread(thread_id, path='main.tex', line=1, resolved=False, **extra):
    thread = {
        'id': thread_id,
        'path': path,
        'from': 0,
        'to': 5,
        'line': line,
        'quote': 'Hello',
        'author': 'Ann',
        'createdAt': 1700000000000,
        'resolved': resolved,
        'messages': [
            {'id': thread_id + 'm', 'author': 'Ann', 'ts': 1700000000000,
             'text': 'fix ' + thread_id},
        ],
    }
    thread.update(extra)
    return thread


class CommentPromptRenderingTests(unittest.TestCase):

    def test_default_prompt_includes_thread_digest(self):
        thread = make_thread('aa')
        prompt = render_comment_prompt(DEFAULT_PROMPT_TEMPLATE, 'Paper', [thread])
        self.assertIn('### [aa] main.tex:1', prompt)
        self.assertIn('> Hello', prompt)
        self.assertIn('- **Ann** (2023-11-14 22:13): fix aa', prompt)
        self.assertNotIn('{{comments}}', prompt)

    def test_placeholders_and_append_when_missing(self):
        first = make_thread('aa', path='main.tex', line=2)
        second = make_thread('bb', path='sec.tex', line=1)
        custom = render_comment_prompt(
            'Project {{project}}: {{count}} thread(s) {{ids}} in {{files}}\n{{comments}}',
            'Paper', [first, second])
        self.assertTrue(custom.startswith(
            'Project Paper: 2 thread(s) aa, bb in main.tex, sec.tex'))
        self.assertIn('### [aa] main.tex:2', custom)
        self.assertIn('### [bb] sec.tex:1', custom)

        appended = render_comment_prompt('Fix these:', 'Paper', [first])
        self.assertTrue(appended.startswith('Fix these:\n\n### [aa]'))

    def test_resolved_and_deleted_text_markers(self):
        resolved = make_thread('aa', resolved=True, resolvedBy='Bob')
        lines = thread_markdown_lines(resolved)
        self.assertIn('### [aa] main.tex:1 — resolved by Bob', lines[0])
        deleted = make_thread('bb', line=None)
        self.assertIn('### [bb] main.tex (commented text was deleted)',
                      thread_markdown_lines(deleted)[0])

    def test_selection_rules(self):
        open_a = make_thread('aa', path='main.tex', line=1)
        resolved_b = make_thread('bb', path='main.tex', line=3, resolved=True,
                                 resolvedAt=1700000005000)
        open_c = make_thread('cc', path='sec.tex', line=1)
        threads = [resolved_b, open_c, open_a]
        self.assertEqual([t['id'] for t in select_comment_threads(threads)],
                         ['aa', 'cc'])
        self.assertEqual([t['id'] for t in select_comment_threads(
            threads, include_all=True)], ['aa', 'cc', 'bb'])
        self.assertEqual([t['id'] for t in select_comment_threads(
            threads, file='main.tex', include_all=True)], ['aa', 'bb'])
        self.assertEqual([t['id'] for t in select_comment_threads(
            threads, ids=['bb', 'cc'])], ['cc', 'bb'])
        with self.assertRaises(ValueError):
            select_comment_threads(threads, ids=['nope'])

    def test_sort_matches_webui_order(self):
        open_a = make_thread('aa', path='main.tex', **{'from': 0})
        open_b = make_thread('bb', path='main.tex', **{'from': 10})
        open_c = make_thread('cc', path='app.tex', **{'from': 0})
        resolved = make_thread('dd', resolved=True, resolvedAt=5)
        ordered = sort_comment_threads([resolved, open_b, open_c, open_a])
        self.assertEqual([t['id'] for t in ordered], ['cc', 'aa', 'bb', 'dd'])


class FakeBuffer:
    def __init__(self, length):
        self._length = length

    def get_end_iter(self):
        return self

    def get_offset(self):
        return self._length


class FakeModel:
    def __init__(self):
        self.calls = []

    def add_at_range(self, start, end, comment=None, preset=None):
        self.calls.append((start, end, comment, preset))
        return {'annotation': len(self.calls)}


class FakeDocument:
    def __init__(self, length):
        self.source_buffer = FakeBuffer(length)
        self.ai_annotations = FakeModel()


class FakeWorkspace:
    def __init__(self, documents):
        self.documents = documents
        self.opened = []

    def get_document_by_filename(self, filename):
        return self.documents.get(filename)

    def open_document_by_filename(self, filename):
        self.opened.append(filename)
        document = FakeDocument(100)
        self.documents[filename] = document
        return document


class CreateAiAnnotationsTests(unittest.TestCase):

    def test_creates_one_annotation_per_anchored_thread_and_skips_deleted(self):
        from setzer.collab.session import CollabSession
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, 'main.tex'), 'w') as handle:
                handle.write('Hello world!\nSecond line\n')
            document = FakeDocument(100)
            workspace = FakeWorkspace({os.path.realpath(os.path.join(root, 'main.tex')): document})
            session = object.__new__(CollabSession)
            session.root_dir = root
            session.project_id = 'Paper'
            session.workspace = workspace

            valid = make_thread('aa', line=1)
            deleted = make_thread('bb', line=None, **{'from': None, 'to': None})
            missing = make_thread('cc', path='missing.tex')
            entries, skipped = session.create_ai_annotations_from_comments(
                [valid, deleted, missing], 'Fix {{project}}: {{comments}}')

            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0][0], document)
            self.assertEqual(len(skipped), 2)
            self.assertEqual(len(document.ai_annotations.calls), 1)
            start, end, comment, preset = document.ai_annotations.calls[0]
            self.assertEqual((start, end), (0, 5))
            self.assertIsNone(preset)
            self.assertTrue(comment.startswith('Fix Paper:'))
            self.assertIn('### [aa] main.tex:1', comment)


class CommentPromptAiRevealTests(unittest.TestCase):
    '''「Send to AI」成功后要把终端亮出来，而不是只弹 toast。'''

    def _dialog_module(self):
        try:
            from setzer.collab import comment_prompt_dialog
        except Exception as error:  # GTK 不可用时跳过
            self.skipTest('GTK unavailable: {}'.format(error))
        return comment_prompt_dialog

    def test_sidebar_open_reveals_terminal_in_ai_page(self):
        module = self._dialog_module()
        workspace = FakeRevealWorkspace(show_collab=True)
        session = type('Session', (), {'workspace': workspace})()
        dialog = type('Dialog', (), {'_session': session})()
        module.CommentPromptDialog._reveal_agent_terminal(dialog)
        self.assertEqual(workspace.ai_calls, [True])
        self.assertEqual(workspace.revealed, 1)
        self.assertEqual(workspace.popped_out, 0)

    def test_sidebar_closed_pops_out_terminal_window(self):
        module = self._dialog_module()
        workspace = FakeRevealWorkspace()
        session = type('Session', (), {'workspace': workspace})()
        dialog = type('Dialog', (), {'_session': session})()
        module.CommentPromptDialog._reveal_agent_terminal(dialog)
        self.assertEqual(workspace.ai_calls, [])
        self.assertEqual(workspace.revealed, 0)
        self.assertEqual(workspace.popped_out, 1)

    def test_send_success_callback_reveals_terminal(self):
        from unittest import mock
        module = self._dialog_module()
        workspace = FakeRevealWorkspace(show_collab=True)
        from types import SimpleNamespace
        session = SimpleNamespace(
            workspace=workspace,
            create_ai_annotations_from_comments=lambda threads, template: ([('doc', {'id': 'a1'})], []))

        def send_ai_annotations(entries, on_sent=None):
            if on_sent is not None:
                on_sent()
            return True, ''

        session.send_ai_annotations = send_ai_annotations

        def reveal(self):
            module.CommentPromptDialog._reveal_agent_terminal(self)

        dialog = type('Dialog', (), {
            '_session': session,
            '_threads': [{'id': 't1'}],
            '_buffer_text': lambda self: '{{comments}}',
            '_reveal_agent_terminal': reveal,
            'close': lambda self: None,
        })()
        with mock.patch.object(module.toast, 'show'):
            module.CommentPromptDialog._on_ai_clicked(dialog)
        self.assertEqual(workspace.ai_calls, [True])
        self.assertEqual(workspace.revealed, 1)


class MultiProjectPromptSelectionTests(unittest.TestCase):
    '''多共享项目下按项目隔离选评论、路径加项目标签消歧。'''

    def _threads(self):
        return [
            {'id': 't1', '_project_id': 'proj-a', 'path': 'main.tex', 'line': 3,
             'author': 'A', 'messages': [{'id': 'm1', 'author': 'A', 'text': 'from A'}]},
            {'id': 't1', '_project_id': 'proj-b', 'path': 'main.tex', 'line': 9,
             'author': 'B', 'messages': [{'id': 'm2', 'author': 'B', 'text': 'from B'}]},
            {'id': 't2', '_project_id': 'proj-b', 'path': 'chap.tex', 'line': 1,
             'author': 'C', 'messages': [{'id': 'm3', 'author': 'C', 'text': 'chap'}]},
        ]

    def test_select_threads_scoped_by_project_id(self):
        from setzer.collab.comment_prompts import select_comment_threads
        threads = self._threads()
        picked = select_comment_threads(
            threads, ids={'t1'}, include_all=True, project_id='proj-b')
        self.assertEqual([(t['id'], t['_project_id']) for t in picked],
                         [('t1', 'proj-b')])
        by_file = select_comment_threads(
            threads, file='main.tex', project_id='proj-a')
        self.assertEqual([(t['id'], t['_project_id']) for t in by_file],
                         [('t1', 'proj-a')])
        by_tuples = select_comment_threads(
            threads, ids={('proj-b', 't1'), ('proj-a', 't1')})
        self.assertEqual({t['_project_id'] for t in by_tuples}, {'proj-a', 'proj-b'})

    def test_render_prompt_disambiguates_duplicate_basenames_across_projects(self):
        from setzer.collab.comment_prompts import render_comment_prompt
        threads = [self._threads()[0], self._threads()[1]]
        labels = {'proj-a': 'projalpha', 'proj-b': 'projbeta'}
        rendered = render_comment_prompt(
            '{{project}}|{{files}}\n{{comments}}', 'projalpha', threads,
            project_labels=labels)
        self.assertIn('projalpha/main.tex', rendered)
        self.assertIn('projbeta/main.tex', rendered)
        self.assertIn('projalpha', rendered)
        self.assertIn('projbeta', rendered)


class FakeRevealWorkspace:
    def __init__(self, **flags):
        self.show_symbols = flags.get('show_symbols', False)
        self.show_document_structure = flags.get('show_document_structure', False)
        self.show_ai_agent = flags.get('show_ai_agent', False)
        self.show_git = flags.get('show_git', False)
        self.show_collab = flags.get('show_collab', False)
        self.ai_calls = []
        self.revealed = 0
        self.popped_out = 0

    def set_show_ai_agent(self, value):
        self.ai_calls.append(value)

    def reveal_agent_terminal(self):
        self.revealed += 1

    def pop_out_agent_terminal(self):
        self.popped_out += 1


if __name__ == '__main__':
    unittest.main()
