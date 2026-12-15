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

'''Build Log AI Fix 的上下文/语言/根目录/保存范围测试（gi-free）。'''

import ast
import os
import sys
import tempfile
import unittest
from types import MethodType, SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from setzer.ai_fix import prompt_builder as pb
from setzer.helpers import path as path_helpers

CONTROLLER_SRC = os.path.join(
    REPO, 'setzer', 'workspace', 'build_log', 'build_log_controller.py')


class FakeBuffer:
    def __init__(self, text):
        self.text = text

    def get_start_iter(self):
        return 0

    def get_end_iter(self):
        return len(self.text)

    def get_text(self, _start, _end, _include_hidden):
        return self.text


class FakeDoc:
    def __init__(self, filename, text='', language='latex', typst_executable=''):
        self.filename = filename
        self.language = language
        self.source_buffer = FakeBuffer(text)
        self.build_system = SimpleNamespace(
            settings=SimpleNamespace(get_value=lambda section, key:
                                     typst_executable if key == 'typst_executable' else None),
            latex_interpreter=None)
        self.saved = 0

    def get_filename(self):
        return self.filename

    def get_dirname(self):
        return os.path.dirname(self.filename)

    def get_document_type(self):
        return self.language

    def save_to_disk(self):
        self.saved += 1
        return True


def write_file(directory, name, content):
    path = os.path.join(directory, name)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)
    return path


class BuildLogPromptTest(unittest.TestCase):

    def test_open_document_buffers_are_used_instead_of_stale_disk(self):
        with tempfile.TemporaryDirectory() as root:
            main_path = write_file(root, 'main.tex', 'main on disk\n')
            chapter_path = write_file(root, 'chapter.tex', 'stale disk line\n')
            root_doc = FakeDoc(main_path, 'main on disk\n')
            chapter_doc = FakeDoc(chapter_path, 'fresh buffer line\n')
            prompt = pb.build_prompt_for_item(
                root_doc, ('Error', None, chapter_path, 1, 'Undefined control'),
                cwd=root, language='latex', interpreter='xelatex',
                open_documents=[root_doc, chapter_doc])
        self.assertIn('fresh buffer line', prompt)
        self.assertNotIn('stale disk line', prompt)
        self.assertIn('LaTeX engine currently used for this document: xelatex', prompt)
        self.assertIn('```latex', prompt)

    def test_typst_document_uses_typst_preamble_compiler_and_fence(self):
        with tempfile.TemporaryDirectory() as root:
            main_path = write_file(root, 'main.typ', '= Heading\n')
            root_doc = FakeDoc(main_path, '= Heading\n', language='typst',
                               typst_executable='/usr/bin/typst')
            prompt = pb.build_prompt_for_item(
                root_doc, ('Error', None, main_path, 1, 'unknown variable'),
                cwd=root, open_documents=[root_doc])
        self.assertIn('You are fixing a Typst build error.', prompt)
        self.assertIn('Typst compiler currently used for this document: /usr/bin/typst',
                      prompt)
        self.assertIn('```typst', prompt)
        self.assertNotIn('LaTeX build error', prompt)
        self.assertNotIn('```latex', prompt)

    def test_exact_duplicate_diagnostics_are_listed_once(self):
        with tempfile.TemporaryDirectory() as root:
            main_path = write_file(root, 'main.tex', 'line one\nline two\n')
            root_doc = FakeDoc(main_path, 'line one\nline two\n')
            duplicate = ('Error', None, main_path, 1, 'Undefined control sequence')
            distinct = ('Warning', None, main_path, 1, 'Different diagnostic')
            prompt = pb.build_prompt_for_items(
                root_doc, [duplicate, duplicate, distinct], cwd=root,
                open_documents=[root_doc])
        self.assertEqual(prompt.count('Undefined control sequence'), 1)
        self.assertEqual(prompt.count('Different diagnostic'), 1)
        self.assertIn('1 duplicate log entries omitted', prompt)

    def test_same_description_from_different_build_stages_is_not_deduplicated(self):
        with tempfile.TemporaryDirectory() as root:
            main_path = write_file(root, 'main.tex', 'line one\n')
            root_doc = FakeDoc(main_path, 'line one\n')
            latex = ('Error', 'LaTeX', main_path, 1, 'Same text')
            bibtex = ('Error', 'BibTeX', main_path, 1, 'Same text')
            prompt = pb.build_prompt_for_items(
                root_doc, [latex, bibtex], cwd=root, open_documents=[root_doc])
        self.assertEqual(prompt.count('Same text'), 2)
        self.assertIn('stage LaTeX', prompt)
        self.assertIn('stage BibTeX', prompt)
        self.assertNotIn('duplicate log entries omitted', prompt)

    def test_bibtex_document_uses_bibtex_preamble_and_fence(self):
        with tempfile.TemporaryDirectory() as root:
            bib_path = write_file(root, 'refs.bib', '@article{k, title={T}}\n')
            root_doc = FakeDoc(bib_path, '@article{k, title={T}}\n',
                               language='bibtex')
            prompt = pb.build_prompt_for_items(
                root_doc, [('Error', None, bib_path, 1, 'malformed entry')],
                cwd=root, interpreter='biber', open_documents=[root_doc])
        self.assertIn('You are fixing multiple BibTeX build errors.', prompt)
        self.assertIn('LaTeX/BibTeX engine currently used for this document: biber',
                      prompt)
        self.assertIn('```bibtex', prompt)
        self.assertNotIn('LaTeX build errors', prompt)
        self.assertNotIn('```latex', prompt)


def _load_controller_methods(names, extra_ns=None):
    with open(CONTROLLER_SRC, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)
               and node.name == 'BuildLogPanelController')
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'_': lambda text: text, 'os': os,
                 'path_helpers': path_helpers}
    namespace.update(extra_ns or {})
    exec(compile(ast.Module(body=selected, type_ignores=[]),
                 CONTROLLER_SRC, 'exec'), namespace)
    return {name: namespace[name] for name in names}


class _Settings:
    def __init__(self, values):
        self.values = values
        self.saved_values = {}

    def get_value(self, section, key):
        return self.values.get(key)

    def set_value(self, section, key, value):
        self.values[key] = value
        self.saved_values[key] = value

    def pickle(self):
        pass


class BuildLogControllerContextTest(unittest.TestCase):

    def _controller(self, root_doc, active_doc, chapter_doc, settings):
        workspace = mock.Mock()
        workspace.get_active_document.return_value = active_doc
        workspace.get_all_documents.return_value = [root_doc, active_doc, chapter_doc]
        workspace.snapshot_diff_baseline = mock.Mock()
        build_log = SimpleNamespace(workspace=workspace, settings=settings,
                                    document=root_doc)
        controller = SimpleNamespace(build_log=build_log,
                                     _toast=mock.Mock(), _execute=mock.Mock(),
                                     _get_preview_dialog=mock.Mock(),
                                     _get_main_window=mock.Mock())
        methods = _load_controller_methods(
            {'_initiate_ai_fix', '_open_documents', '_documents_to_save'},
            {'agent_runner': SimpleNamespace(
                resolve_tool_config=lambda tools, active: {'name': 'opencode'})})
        for name, fn in methods.items():
            setattr(controller, name, MethodType(fn, controller))
        return controller, workspace

    def test_build_root_cwd_open_buffers_and_save_scope(self):
        with tempfile.TemporaryDirectory() as root:
            other = tempfile.mkdtemp()
            try:
                root_path = write_file(root, 'main.typ', '= Main\n')
                chapter_path = write_file(root, 'chapter.typ', 'stale chapter\n')
                active_path = write_file(other, 'other.tex', 'other\n')
                root_doc = FakeDoc(root_path, '= Main\n', language='typst',
                                   typst_executable='typst')
                chapter_doc = FakeDoc(chapter_path, 'fresh chapter buffer\n',
                                      language='typst')
                active_doc = FakeDoc(active_path, 'other\n')
                settings = _Settings({
                    'ai_fix_enabled': True,
                    'ai_fix_active_tool': 'opencode',
                    'ai_fix_tools': [{'name': 'opencode', 'executable': 'opencode'}],
                    'ai_fix_trusted_dirs': [os.path.realpath(root)],
                })
                controller, workspace = self._controller(
                    root_doc, active_doc, chapter_doc, settings)
                item = ('Error', None, chapter_path, 1, 'bad typst')
                controller._initiate_ai_fix(True, item=item)
            finally:
                import shutil
                shutil.rmtree(other, ignore_errors=True)
        controller._execute.assert_called_once()
        args = controller._execute.call_args.args
        prompt, tool_config, cwd, document, save_documents = args
        self.assertEqual(cwd, root)
        self.assertIs(document, root_doc)
        self.assertIn('Typst build error', prompt)
        self.assertIn('Typst compiler currently used for this document: typst', prompt)
        self.assertIn('fresh chapter buffer', prompt)
        self.assertNotIn('stale chapter', prompt)
        self.assertEqual(tool_config, {'name': 'opencode'})
        self.assertIn(root_doc, save_documents)
        self.assertIn(chapter_doc, save_documents)
        self.assertNotIn(active_doc, save_documents)
        self.assertIs(controller.build_log.workspace.get_active_document(), active_doc)

    def test_legacy_root_trust_covers_chapter_and_records_resolved_root(self):
        with tempfile.TemporaryDirectory() as root:
            chapters = os.path.join(root, 'chapters')
            os.mkdir(chapters)
            root_path = write_file(root, 'main.tex', 'main\n')
            chapter_path = write_file(chapters, 'chapter.tex', 'chapter\n')
            root_doc = FakeDoc(root_path, 'main\n')
            chapter_doc = FakeDoc(chapter_path, 'chapter\n')
            active_doc = FakeDoc(chapter_path, 'chapter\n')
            settings = _Settings({
                'ai_fix_enabled': True,
                'ai_fix_active_tool': 'opencode',
                'ai_fix_tools': [{'name': 'opencode', 'executable': 'opencode'}],
                'ai_fix_trusted_dirs': [os.path.realpath(root)],
            })
            controller, workspace = self._controller(
                root_doc, active_doc, chapter_doc, settings)
            controller.build_log.document = chapter_doc
            workspace.get_trust_project_dir.return_value = os.path.realpath(root)
            item = ('Error', None, chapter_path, 1, 'Undefined control')
            controller._initiate_ai_fix(True, item=item)

        controller._execute.assert_called_once()
        execution_args = controller._execute.call_args.args
        self.assertEqual(execution_args[2], os.path.realpath(chapters))
        self.assertIs(execution_args[3], chapter_doc)
        controller._get_preview_dialog.assert_not_called()

    def test_send_confirmation_records_project_root_not_chapter_dir(self):
        with tempfile.TemporaryDirectory() as root:
            chapters = os.path.join(root, 'chapters')
            os.mkdir(chapters)
            root_path = write_file(root, 'main.tex', 'main\n')
            chapter_path = write_file(chapters, 'chapter.tex', 'chapter\n')
            root_doc = FakeDoc(root_path)
            chapter_doc = FakeDoc(chapter_path)
            settings = _Settings({'ai_fix_trusted_dirs': []})
            build_log = SimpleNamespace(workspace=mock.Mock(), settings=settings)
            fn = _load_controller_methods({'_on_send_confirmed'})['_on_send_confirmed']
            controller = SimpleNamespace(build_log=build_log, _toast=mock.Mock(),
                                         _execute=mock.Mock())
            fn(controller, 'PROMPT', True, {'name': 'opencode'}, chapters,
               root_doc, [chapter_doc], trust_root=os.path.realpath(root))

        trusted = settings.get_value('preferences', 'ai_fix_trusted_dirs')
        self.assertEqual(len(trusted), 1)
        self.assertEqual(trusted[0]['path'], os.path.realpath(root))
        self.assertFalse(trusted[0]['recursive'])
        controller._execute.assert_called_once_with(
            'PROMPT', {'name': 'opencode'}, chapters, root_doc, [chapter_doc])

    def test_execute_saves_all_involved_documents_and_snapshots(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = write_file(root, 'main.tex', 'main\n')
            chapter_path = write_file(root, 'chapter.tex', 'chapter\n')
            root_doc = FakeDoc(root_path, 'main\n')
            chapter_doc = FakeDoc(chapter_path, 'chapter\n')
            workspace = mock.Mock()
            workspace.get_agent_session.return_value = mock.Mock()
            settings = _Settings({
                'ai_fix_embedded_terminal': False,
                'ai_fix_terminal_cmd': None,
            })
            run_headed = mock.Mock(return_value=(True, 'Opened opencode in terminal'))
            agent_runner_ns = SimpleNamespace(run_headed=run_headed)
            fn = _load_controller_methods(
                {'_execute'}, {'agent_runner': agent_runner_ns})['_execute']
            controller = SimpleNamespace(
                build_log=SimpleNamespace(workspace=workspace, settings=settings),
                _toast=mock.Mock())
            with mock.patch('setzer.ai_fix.agent_session.VTE_AVAILABLE', False):
                fn(controller, 'PROMPT', {'name': 'opencode'}, root, root_doc,
                   [root_doc, chapter_doc])
        self.assertEqual(root_doc.saved, 1)
        self.assertEqual(chapter_doc.saved, 1)
        self.assertEqual(workspace.snapshot_diff_baseline.call_count, 2)
        workspace.snapshot_diff_baseline.assert_any_call(root_doc, source='ai')
        workspace.snapshot_diff_baseline.assert_any_call(chapter_doc, source='ai')
        run_headed.assert_called_once_with(
            {'name': 'opencode'}, 'PROMPT', root, root_path, terminal_cmd=None)

    def test_execute_aborts_when_related_document_save_fails(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = write_file(root, 'main.tex', 'main\n')
            chapter_path = write_file(root, 'chapter.tex', 'chapter\n')
            root_doc = FakeDoc(root_path, 'main\n')
            chapter_doc = FakeDoc(chapter_path, 'chapter\n')
            chapter_doc.save_to_disk = mock.Mock(return_value=False)
            workspace = mock.Mock()
            run_headed = mock.Mock()
            settings = _Settings({'ai_fix_embedded_terminal': False,
                                  'ai_fix_terminal_cmd': None})
            fn = _load_controller_methods(
                {'_execute'},
                {'agent_runner': SimpleNamespace(run_headed=run_headed)})['_execute']
            controller = SimpleNamespace(
                build_log=SimpleNamespace(workspace=workspace, settings=settings),
                _toast=mock.Mock())
            with mock.patch('setzer.ai_fix.agent_session.VTE_AVAILABLE', False):
                fn(controller, 'PROMPT', {'name': 'opencode'}, root, root_doc,
                   [root_doc, chapter_doc])
        run_headed.assert_not_called()
        self.assertEqual(root_doc.saved, 1)
        chapter_doc.save_to_disk.assert_called_once()


if __name__ == '__main__':
    unittest.main()
