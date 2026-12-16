#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# GPL-3.0-or-later

'''TikzPreview 的请求身份、取消/重入与引擎选择回归测试。'''

import ast
import builtins
import os
from pathlib import Path
import sys
import types
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(TESTS_DIR))
sys.path.insert(0, REPO)
sys.path.insert(0, TESTS_DIR)

builtins._ = lambda message: message

import conftest_stub  # noqa: F401  # 导入即注入伪 gi（无 GTK 环境兜底）

repository = sys.modules.get('gi.repository')
if repository is not None and not hasattr(repository, 'GObject'):
    gobject = types.ModuleType('GObject')
    gobject.timeout_add = lambda delay, callback, *args: 1
    repository.GObject = gobject
    sys.modules['gi.repository.GObject'] = gobject

# ServiceLocator 的真实模块会引入 GtkSource/Adw；本测试只需要注入 settings
# 与 workspace，因此在导入控制器前用轻量替身隔离。
service_locator_module = types.ModuleType('setzer.app.service_locator')


class ServiceLocator:
    settings = None
    workspace = None
    config_folder = None

    @staticmethod
    def get_settings():
        return ServiceLocator.settings

    @staticmethod
    def get_workspace():
        return ServiceLocator.workspace

    @staticmethod
    def get_config_folder():
        return ServiceLocator.config_folder


service_locator_module.ServiceLocator = ServiceLocator
sys.modules['setzer.app.service_locator'] = service_locator_module

from setzer.document.snippet_preview.tikz_preview import TikzPreview
from setzer.helpers.observable import Observable


FIGURE = (
    '\\begin{tikzpicture}\n'
    '\\draw (0,0) -- (1,1);\n'
    '\\end{tikzpicture}'
)

DOCUMENT_TEXT = (
    '\\documentclass{article}\n'
    '\\newcommand{\\foo}{A}\n'
    '\\usepackage{tikz}\n'
    '\\begin{document}\n'
    + FIGURE + '\n'
    '\\end{document}\n'
)


class FakeSettings(Observable):

    def __init__(self):
        Observable.__init__(self)
        self.values = {
            'tikz_live_preview': True,
            'tikz_preview_delay': 0.6,
            'latex_interpreter': 'pdflatex',
        }

    def get_value(self, section, item):
        return self.values[item]


class FakeBuffer:

    def __init__(self, text):
        self.text = text
        self.offset = 0

    def get_start_iter(self):
        return 0

    def get_end_iter(self):
        return len(self.text)

    def get_text(self, start, end, include_hidden_chars):
        return self.text[start:end]

    def get_insert(self):
        return object()

    def get_iter_at_mark(self, mark):
        return types.SimpleNamespace(get_offset=lambda: self.offset)


class FakeParser(Observable):

    def __init__(self):
        Observable.__init__(self)
        self.symbols = {'blocks': []}


class FakeDocument(Observable):

    def __init__(self, text):
        Observable.__init__(self)
        self.filename = '/tmp/neosetzer-tikz-test/main.tex'
        self.source_buffer = FakeBuffer(text)
        self.parser = FakeParser()
        self.build_system = None
        self._loading_from_disk = False
        self.set_text(text)

    def get_filename(self):
        return self.filename

    def set_text(self, text):
        self.source_buffer.text = text
        blocks = []
        stack = []
        import re
        for match in re.finditer(
                r'\\(begin|end)\s*\{([A-Za-z0-9@]+\*?)\}', text):
            kind, environment = match.group(1), match.group(2)
            if environment != 'tikzpicture':
                continue
            if kind == 'begin':
                stack.append(match.start())
            elif stack:
                blocks.append([stack.pop(), match.start(), 0, 0, environment])
        self.parser.symbols['blocks'] = blocks


class FakeEngine:

    def __init__(self):
        self.requests = []
        self.next_request_id = 1
        self.cancel_count = 0
        self.failure_reason = 'LaTeX Error: test failure'

    def get_engine_name(self):
        return 'pdflatex'

    def is_engine_available(self):
        return True

    def request(self, wrapped_text, cwd=None, callback=None, tag=None):
        request_id = self.next_request_id
        self.next_request_id += 1
        self.requests.append({
            'id': request_id,
            'wrapped': wrapped_text,
            'cwd': cwd,
            'callback': callback,
            'tag': tag,
        })
        return request_id

    def cancel_waiting(self, tag=None):
        self.cancel_count += 1

    def get_delivery_failure_reason(self):
        return self.failure_reason


class TikzPreviewControllerTest(unittest.TestCase):

    def setUp(self):
        self.settings = FakeSettings()
        ServiceLocator.settings = self.settings
        ServiceLocator.workspace = types.SimpleNamespace(open_documents=[])
        self.document = FakeDocument(DOCUMENT_TEXT)
        self.document.source_buffer.offset = DOCUMENT_TEXT.index('\\draw') + 8
        self.engine = FakeEngine()
        self.preview = TikzPreview(self.document, self.engine)

    def tearDown(self):
        self.preview.shutdown()

    def start(self):
        self.preview.set_tracking(True)
        self.assertEqual(len(self.engine.requests), 1)
        return self.engine.requests[0]['id']

    def succeed(self, request_id, texture='texture'):
        self.preview._on_texture(request_id, texture)

    def test_equal_length_figure_edit_requests_new_compile(self):
        request_id = self.start()
        self.succeed(request_id)
        self.assertEqual(self.preview.state.kind, 'ready')

        # 与旧值等长、行数相同：旧的 (start, line_count, raw_length) 身份
        # 会误判为未修改。
        new_text = DOCUMENT_TEXT.replace('(0,0)', '(2,2)')
        self.assertEqual(len(new_text), len(DOCUMENT_TEXT))
        self.document.set_text(new_text)
        self.preview._evaluate()

        self.assertEqual(len(self.engine.requests), 2)
        self.assertIn('(2,2)', self.engine.requests[1]['wrapped'])
        self.assertEqual(self.preview.state.kind, 'loading')

    def test_equal_length_preamble_edit_requests_new_compile(self):
        request_id = self.start()
        self.succeed(request_id)

        new_text = DOCUMENT_TEXT.replace('\\newcommand{\\foo}{A}',
                                          '\\newcommand{\\foo}{B}')
        self.assertEqual(len(new_text), len(DOCUMENT_TEXT))
        self.document.set_text(new_text)
        self.preview._evaluate()

        self.assertEqual(len(self.engine.requests), 2)
        self.assertIn('\\newcommand{\\foo}{B}',
                      self.engine.requests[1]['wrapped'])

    def test_reenter_while_loading_reissues_cancelled_request(self):
        first_id = self.start()
        self.assertEqual(self.preview.state.kind, 'loading')

        self.preview.set_tracking(False)
        self.preview.set_tracking(True)

        self.assertEqual(len(self.engine.requests), 2)
        second_id = self.engine.requests[1]['id']
        self.assertNotEqual(second_id, first_id)

        # 旧请求即使后来送达，也不能覆盖新请求的 loading 状态。
        self.succeed(first_id, 'old')
        self.assertEqual(self.preview.state.kind, 'loading')
        self.succeed(second_id, 'new')
        self.assertEqual(self.preview.state.kind, 'ready')
        self.assertEqual(self.preview.state.texture, 'new')

    def test_reenter_after_ready_reuses_existing_frame(self):
        request_id = self.start()
        self.succeed(request_id)

        self.preview.set_tracking(False)
        self.preview.set_tracking(True)

        self.assertEqual(len(self.engine.requests), 1)
        self.assertEqual(self.preview.state.kind, 'ready')

    def assert_disabled_state(self):
        # 视图靠这条专属文案区分「功能没开」与「光标不在图里」，并据此
        # 决定是否给出「去开启」的入口；两条产出路径必须给同一句。
        self.assertEqual(self.preview.state.kind, 'no_picture')
        self.assertIsNone(self.preview.state.texture)
        self.assertEqual(
            self.preview.state.message,
            'TikZ Preview is turned off. Enable it in the Editor preferences.')

    def test_evaluation_while_disabled_reports_disabled_message(self):
        self.settings.values['tikz_live_preview'] = False
        # 开始跟踪会立即评估一次（不经过防抖），此时开关已关。
        self.preview.set_tracking(True)
        self.assertEqual(self.engine.requests, [])
        self.assert_disabled_state()

    def test_turning_preview_off_reports_disabled_message(self):
        request_id = self.start()
        self.succeed(request_id)
        self.settings.values['tikz_live_preview'] = False
        self.settings.add_change_code(
            'settings_changed', ('preferences', 'tikz_live_preview', False))
        self.assert_disabled_state()

    def test_leaving_figure_message_differs_from_disabled(self):
        # 光标不在图里时不应复用「功能关闭」的文案，否则会多出无关入口。
        self.document.source_buffer.offset = DOCUMENT_TEXT.index(
            '\\end{document}')
        self.preview._evaluate()
        self.assertEqual(self.preview.state.kind, 'no_picture')
        self.assertEqual(self.preview.state.message, '')

    def test_leaving_figure_ignores_late_result(self):
        request_id = self.start()
        self.document.source_buffer.offset = DOCUMENT_TEXT.index(
            '\\end{document}')

        self.preview._evaluate()
        self.assertEqual(self.preview.state.kind, 'no_picture')

        self.succeed(request_id, 'late')
        self.assertEqual(self.preview.state.kind, 'no_picture')
        self.assertIsNone(self.preview.state.texture)


class SnippetEngineInterpreterTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        source_path = (Path(REPO) / 'setzer' / 'document' / 'snippet_preview'
                       / 'snippet_engine.py')
        tree = ast.parse(source_path.read_text(encoding='utf-8'))
        engine_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'SnippetEngine')
        method = next(
            node for node in engine_class.body
            if isinstance(node, ast.FunctionDef)
            and node.name == 'get_engine_name')
        module = ast.Module(body=[method], type_ignores=[])
        namespace = {}
        exec(compile(ast.fix_missing_locations(module), str(source_path), 'exec'),
             namespace)
        cls.get_engine_name = staticmethod(namespace['get_engine_name'])

    def make_engine(self, build_system):
        return types.SimpleNamespace(
            document=types.SimpleNamespace(build_system=build_system),
            settings=types.SimpleNamespace(
                get_value=lambda section, item: 'pdflatex'))

    def test_uses_documents_effective_interpreter(self):
        build_system = types.SimpleNamespace(
            get_effective_interpreter=lambda: 'lualatex')
        engine = self.make_engine(build_system)
        self.assertEqual(self.get_engine_name(engine), 'lualatex')

    def test_falls_back_when_toolchain_not_attached(self):
        engine = self.make_engine(None)
        self.assertEqual(self.get_engine_name(engine), 'pdflatex')

    def test_default_marker_falls_back_to_global_preference(self):
        build_system = types.SimpleNamespace(
            get_effective_interpreter=lambda: 'default')
        engine = self.make_engine(build_system)
        self.assertEqual(self.get_engine_name(engine), 'pdflatex')


class SnippetCommandOpensPreviewTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        source_path = (Path(REPO) / 'setzer' / 'workspace' / 'actions'
                       / 'actions.py')
        tree = ast.parse(source_path.read_text(encoding='utf-8'))
        actions_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'Actions')
        method = next(
            node for node in actions_class.body
            if isinstance(node, ast.FunctionDef)
            and node.name == 'toggle_preview_snippet_mode')
        module = ast.Module(body=[method], type_ignores=[])
        namespace = {}
        exec(compile(ast.fix_missing_locations(module), str(source_path), 'exec'),
             namespace)
        cls.toggle = staticmethod(namespace['toggle_preview_snippet_mode'])

    def make_actions(self, preference_visible, split_visible=None):
        calls = []
        workspace = types.SimpleNamespace(
            show_preview=preference_visible,
            set_show_preview=lambda show: calls.append(('show', show)))
        presenter = types.SimpleNamespace(
            toggle_mode=lambda: calls.append(('toggle',)),
            set_mode=lambda mode: calls.append(('set_mode', mode)))
        panel = types.SimpleNamespace(presenter=presenter)
        preview_split = None
        if split_visible is not None:
            preview_split = types.SimpleNamespace(
                get_show_sidebar=lambda: split_visible)
        actions = types.SimpleNamespace(
            workspace=workspace,
            main_window=types.SimpleNamespace(
                preview_panel=panel, preview_split=preview_split))
        return actions, calls

    def test_visible_preview_keeps_toggle_semantics(self):
        actions, calls = self.make_actions(True, True)
        self.toggle(actions)
        self.assertEqual(calls, [('show', True), ('toggle',)])

    def test_hidden_preview_opens_directly_in_snippet_mode(self):
        actions, calls = self.make_actions(False, False)
        self.toggle(actions)
        self.assertEqual(calls, [('show', True),
                                 ('set_mode', 'snippet')])

    def test_auto_collapsed_preview_opens_in_snippet_mode(self):
        # 偏好仍为 True，但未编译文档曾把面板自动收起。
        actions, calls = self.make_actions(True, False)
        self.toggle(actions)
        self.assertEqual(calls, [('show', True),
                                 ('set_mode', 'snippet')])


if __name__ == '__main__':
    unittest.main()
