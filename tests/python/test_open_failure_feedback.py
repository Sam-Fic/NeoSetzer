#!/usr/bin/env python3
# coding: utf-8
#
# 用户显式打开文件失败时的反馈。
#
# 修复前：Document.populate_from_filename 只写日志并返回 False，
# create_document_from_filename 返回 None，而所有用户入口都不看返回值——
# 文件选择器只捕获异常、最近文档入口只查 isfile、单文件入口直接返回 None。
# 结果是「点了没反应」：文件不存在/不可读、最近文档条目消失都没有任何说明。
#
# 规则：只有用户显式打开才提示，且区分「当前无法访问」与「存在但读不了」；
# 两者都可重试。最近文档打开失败不删除历史或置顶，只有显式移除才清理；
# 编程式跳转仍静默。
# 与 test_open_already_open_toast.py 同范式：按 AST 从生产源码提取方法执行。

import ast
import os
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = 'setzer/workspace/workspace.py'
DOCUMENT = 'setzer/document/document.py'
FAILURE = 'setzer/helpers/file_load_failure.py'
ACTIONS = 'setzer/workspace/actions/actions.py'
OPEN_DIALOG = 'setzer/dialogs/open_document/open_document.py'

FAILURE_CONSTANTS = {
    'LOAD_FAILURE_NO_FILENAME': 'no_filename',
    'LOAD_FAILURE_MISSING': 'missing',
    'LOAD_FAILURE_UNREADABLE': 'unreadable',
}


def _module_tree(relative_path):
    return ast.parse((ROOT / relative_path).read_text(encoding='utf-8'))


def _class_methods(relative_path, class_name):
    tree = _module_tree(relative_path)
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}


def _load_functions(relative_path, names, extra_namespace=None):
    '''提取模块级函数，返回 {name: 函数}。'''
    tree = _module_tree(relative_path)
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    missing = set(names) - {n.name for n in nodes}
    if missing:
        raise AssertionError('functions not found: %s' % sorted(missing))
    namespace = {
        'os': os,
        '_': lambda text: text,
        'describe_file_load_failure': None,
    }
    for name, value in FAILURE_CONSTANTS.items():
        namespace[name] = value
    if extra_namespace:
        namespace.update(extra_namespace)
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=nodes, type_ignores=[])), str(relative_path), 'exec'),
        namespace)
    return {name: namespace[name] for name in names}


def _load_methods(relative_path, class_name, names, extra_namespace=None):
    tree = _module_tree(relative_path)
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == class_name)
    nodes = [n for n in cls.body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    missing = set(names) - {n.name for n in nodes}
    if missing:
        raise AssertionError('methods not found: %s' % sorted(missing))
    namespace = {'os': os, '_': lambda text: text}
    if extra_namespace:
        namespace.update(extra_namespace)
    exec(compile(ast.fix_missing_locations(
        ast.Module(body=nodes, type_ignores=[])), str(relative_path), 'exec'),
        namespace)
    return {name: namespace[name] for name in names}


class _GLib:

    idle_add = staticmethod(lambda callback, *args: (callback(*args), 0)[1])


class _ServiceLocator:

    main_window = None

    @classmethod
    def get_main_window(cls):
        return cls.main_window


class _Clipboard:

    def __init__(self):
        self.text = None

    def set(self, text):
        self.text = text


class _Gdk:

    clipboard = _Clipboard()

    class Display:

        @staticmethod
        def get_default():
            return _ServiceLocator.main_window.display


def _toast_module(seen):
    '''只记录调用参数的 toast 替身。'''
    def show(message, timeout=3, throttle_ms=None, key=None, overlay=None,
             button_label=None, on_button_clicked=None):
        seen.append(SimpleNamespace(
            message=message, timeout=timeout, key=key,
            button_label=button_label, on_button_clicked=on_button_clicked,
            overlay=overlay))
        return True
    return SimpleNamespace(show=show)


class DescribeFailureTest(unittest.TestCase):

    def setUp(self):
        self.describe = _load_functions(
            FAILURE, ['describe_file_load_failure'])['describe_file_load_failure']

    def test_missing_and_unreadable_are_distinct(self):
        missing = self.describe('/p/chapter.tex', 'missing')
        unreadable = self.describe('/p/chapter.tex', 'unreadable')
        self.assertIn('chapter.tex', missing)
        self.assertIn('chapter.tex', unreadable)
        self.assertNotEqual(missing, unreadable)

    def test_permission_denied_is_named(self):
        message = self.describe(
            '/p/chapter.tex', 'unreadable', PermissionError(13, 'denied'))
        self.assertIn('chapter.tex', message)
        self.assertIn('Permission', message)
        self.assertNotEqual(
            message, self.describe('/p/chapter.tex', 'unreadable'))


class OpenDocumentForUserTest(unittest.TestCase):

    def setUp(self):
        self.toasts = []
        self.main_window = SimpleNamespace(
            toast_overlay=SimpleNamespace(add_toast=self.toasts.append),
            display=SimpleNamespace(get_clipboard=lambda: _Gdk.clipboard))
        _ServiceLocator.main_window = self.main_window
        _Gdk.clipboard = _Clipboard()
        self.document = SimpleNamespace()
        self.activated = []
        # 真实 create_document_from_filename 返回 document（失败为 None），
        # 并通过 failure 参数回填原因；替身必须同形，否则元组解包会掩盖
        # 生产代码里的解包错误。
        self.create_result = None
        self.create_failure = None
        self.spinner_calls = []
        self.failure_toasts = []
        methods = _load_methods(
            WORKSPACE, 'Workspace',
            ['open_document_for_user', 'open_document_by_filename',
             '_notify_open_failure', 'open_files_from_user'],
            {
                'GLib': _GLib,
                'Gdk': _Gdk,
                'ServiceLocator': _ServiceLocator,
                'toast': _toast_module(self.failure_toasts),
                'LOAD_FAILURE_NO_FILENAME': 'no_filename',
                'LOAD_FAILURE_MISSING': 'missing',
                'LOAD_FAILURE_UNREADABLE': 'unreadable',
                'describe_file_load_failure': self._describe,
            })
        self.methods = methods
        self.workspace = SimpleNamespace(
            get_document_by_filename=lambda filename: None,
            set_active_document=self.activated.append,
            create_document_from_filename=self._create_document,
            open_document_by_filename_with_spinner=self.spinner_calls.append,
            open_document_for_user=lambda filename: (
                methods['open_document_for_user'](self.workspace, filename)),
        )
        self.workspace._notify_open_failure = (
            lambda filename, failure: methods['_notify_open_failure'](
                self.workspace, filename, failure))

    def _create_document(self, filename, failure=None, **kwargs):
        if self.create_failure is not None and failure is not None:
            failure.update(self.create_failure)
        return self.create_result

    def _describe(self, filename, reason, error=None):
        return _load_functions(
            FAILURE, ['describe_file_load_failure'])['describe_file_load_failure'](
                filename, reason, error)

    def tearDown(self):
        _ServiceLocator.main_window = None

    def test_success_activates_and_returns_document(self):
        self.create_result = self.document
        document, failure = self.methods['open_document_for_user'](
            self.workspace, '/p/chapter.tex')
        self.assertIs(document, self.document)
        self.assertIsNone(failure)
        self.assertEqual(self.activated, [self.document])
        self.assertEqual(self.failure_toasts, [])

    def test_failure_returns_reason(self):
        failure = {'reason': 'unreadable', 'error': PermissionError(13, 'x')}
        self.create_result = None
        self.create_failure = failure
        document, returned = self.methods['open_document_for_user'](
            self.workspace, '/p/chapter.tex')
        self.assertIsNone(document)
        self.assertEqual(returned, failure)
        self.assertEqual(self.activated, [])

    def test_unavailable_file_offers_retry_and_does_not_claim_deletion(self):
        self.create_result = None
        self.create_failure = {'reason': 'missing', 'error': None}
        result = self.methods['open_document_by_filename'](
            self.workspace, '/p/chapter.tex', notify_on_failure=True)
        self.assertIsNone(result)
        self.assertEqual(len(self.failure_toasts), 1)
        shown = self.failure_toasts[0]
        self.assertEqual(shown.button_label, 'Retry')
        self.assertEqual(shown.key, '/p/chapter.tex')
        self.assertNotIn('no longer exists', shown.message)
        shown.on_button_clicked()
        self.assertEqual(self.spinner_calls, ['/p/chapter.tex'])

    def test_unreadable_file_offers_retry(self):
        self.create_result = None
        self.create_failure = {'reason': 'unreadable',
                               'error': PermissionError(13, 'x')}
        self.methods['open_document_by_filename'](
            self.workspace, '/p/chapter.tex', notify_on_failure=True)
        shown = self.failure_toasts[0]
        self.assertEqual(shown.button_label, 'Retry')
        self.assertEqual(shown.timeout, 0,
                         '需要用户重试的错误不能几秒就消失')
        shown.on_button_clicked()
        self.assertEqual(self.spinner_calls, ['/p/chapter.tex'])

    def test_programmatic_open_stays_silent(self):
        '''编程式跳转失败仍只返回 None，不弹任何提示。'''
        self.create_result = None
        self.create_failure = {'reason': 'missing', 'error': None}
        result = self.methods['open_document_by_filename'](
            self.workspace, '/p/chapter.tex')
        self.assertIsNone(result)
        self.assertEqual(self.failure_toasts, [])

    def test_batch_collects_failures_and_activates_first_success(self):
        other = SimpleNamespace()
        results = {
            '/p/gone.tex': (None, {'reason': 'missing', 'error': None}),
            '/p/ok.tex': (other, None),
            '/p/locked.tex': (None, {'reason': 'unreadable',
                                     'error': PermissionError(13, 'x')}),
        }
        self.workspace.open_document_for_user = lambda filename: results[filename]
        failed = self.methods['open_files_from_user'](
            self.workspace, list(results))
        self.assertEqual([path for path, failure in failed],
                         ['/p/gone.tex', '/p/locked.tex'])
        self.assertEqual(self.activated, [other])


class SpinnerEntryTest(unittest.TestCase):
    """用户入口的 spinner 回调必须同时打开「已打开」与「读盘失败」两种提示。

    UI 目检时发现这里只传了 notify_if_already_open，读盘失败的文档从
    最近文档 / 欢迎页 / 重开已关闭文档进入时仍然静默。
    """

    def setUp(self):
        self.calls = []
        self.hide_spinner_calls = []
        self.main_window = SimpleNamespace(
            hide_loading_spinner=lambda: self.hide_spinner_calls.append(True))
        _ServiceLocator.main_window = self.main_window
        self.methods = _load_methods(
            WORKSPACE, 'Workspace',
            ['_do_open_document_by_filename', 'open_document_for_user',
             'open_document_by_filename', '_notify_open_failure',
             'open_files_from_user'],
            {
                'GLib': _GLib,
                'Gdk': _Gdk,
                'ServiceLocator': _ServiceLocator,
                'toast': _toast_module([]),
                'LOAD_FAILURE_NO_FILENAME': 'no_filename',
                'LOAD_FAILURE_MISSING': 'missing',
                'LOAD_FAILURE_UNREADABLE': 'unreadable',
                'describe_file_load_failure': lambda *a, **k: 'x',
            })
        self.active_document = SimpleNamespace(name='active')
        self.open_result = None
        self.open_error = None
        self.workspace = SimpleNamespace(
            active_document=self.active_document,
            open_document_by_filename=self._open_document)

    def tearDown(self):
        _ServiceLocator.main_window = None

    def _open_document(self, filename, **kwargs):
        self.calls.append((filename, kwargs))
        if self.open_error is not None:
            raise self.open_error
        return self.open_result

    def _do_open(self):
        return self.methods['_do_open_document_by_filename'](
            self.workspace, '/p/chapter.tex')

    def test_spinner_callback_reports_failure(self):
        self.assertFalse(self._do_open())
        self.assertEqual(self.calls, [('/p/chapter.tex', {
            'notify_if_already_open': True,
            'notify_on_failure': True,
        })])

    def test_failed_open_hides_spinner(self):
        self.open_result = None
        self._do_open()
        self.assertEqual(self.hide_spinner_calls, [True])

    def test_reopening_active_document_hides_spinner(self):
        self.open_result = self.active_document
        self._do_open()
        self.assertEqual(self.hide_spinner_calls, [True])

    def test_successful_document_switch_keeps_deferred_activation_hide(self):
        self.open_result = SimpleNamespace(name='other')
        self._do_open()
        self.assertEqual(self.hide_spinner_calls, [])

    def test_exception_still_hides_spinner(self):
        self.open_error = RuntimeError('open failed')
        with self.assertRaisesRegex(RuntimeError, 'open failed'):
            self._do_open()
        self.assertEqual(self.hide_spinner_calls, [True])


class BatchMessageTest(unittest.TestCase):
    """批量单文件失败的 toast 要给完整路径，且不能把文件名拼两遍。"""

    def _show(self, failed):
        self.toasts = []

        class _ToastObj:
            def __init__(self, title):
                self.title = title

            def set_timeout(self, value):
                self.timeout = value

        # _show_open_errors 内部 `from setzer.app.service_locator import ...`：
        # 注入名字无效，执行前把这一行换成测试替身。
        source = (ROOT / OPEN_DIALOG).read_text(encoding='utf-8')
        method_src = source.split('    def _show_open_errors', 1)[1]
        method_src = 'def _show_open_errors' + method_src.split(
            '\n\n\n', 1)[0]
        method_src = method_src.replace(
            'from setzer.app.service_locator import ServiceLocator',
            '')
        tree = ast.parse(method_src)
        fn = tree.body[0]
        namespace = {
            'Adw': SimpleNamespace(Toast=SimpleNamespace(new=_ToastObj)),
            'escape_markup': lambda text: text,
            'LOAD_FAILURE_UNREADABLE': 'unreadable',
            'ServiceLocator': SimpleNamespace(
                get_main_window=lambda: SimpleNamespace(
                    toast_overlay=SimpleNamespace(
                        add_toast=self.toasts.append))),
            'describe_file_load_failure': _load_functions(
                FAILURE, ['describe_file_load_failure'])[
                    'describe_file_load_failure'],
            '_': lambda text: text,
        }
        exec(compile(ast.fix_missing_locations(
            ast.Module(body=[fn], type_ignores=[])), str(OPEN_DIALOG), 'exec'),
            namespace)
        namespace['_show_open_errors'](SimpleNamespace(), failed)
        return self.toasts[0].title

    def test_single_failure_shows_full_path_once(self):
        message = self._show([(
            '/p/deep/dir/paper.tex', {'reason': 'missing', 'error': None})])
        self.assertEqual(message.count('/p/deep/dir/paper.tex'), 1)
        self.assertIn('/p/deep/dir/paper.tex', message)

    def test_mixed_batch_counts_by_reason(self):
        message = self._show([
            ('/p/a.tex', {'reason': 'missing', 'error': None}),
            ('/p/b.tex', {'reason': 'unreadable', 'error': PermissionError()}),
        ])
        self.assertIn('2', message)
        self.assertIn('1', message)


class _Toast:
    def __init__(self, title):
        self.title = title
        self.timeout = None

    def set_timeout(self, value):
        self.timeout = value


class RecentDocumentEntryPointTest(unittest.TestCase):
    '''不可达只表示这次打不开，入口不能借机删除历史或置顶。'''

    def setUp(self):
        self.removed = []
        self.opened = []
        self.closed = []
        self.workspace = SimpleNamespace(
            remove_recently_opened_document=lambda filename, notify=False:
                self.removed.append((filename, notify)),
            open_document_by_filename_with_spinner=self.opened.append)
        self.filename = '/p/offline/gone.tex'
        self.parameter = SimpleNamespace(get_string=lambda: self.filename)

    def test_action_attempts_open_without_removing(self):
        methods = _load_methods(ACTIONS, 'Actions', ['open_recent_document'])
        methods['open_recent_document'](
            SimpleNamespace(workspace=self.workspace), parameter=self.parameter)
        self.assertEqual(self.opened, [self.filename])
        self.assertEqual(self.removed, [])

    def test_welcome_row_attempts_open_without_removing(self):
        methods = _load_methods(
            'setzer/workspace/welcome_screen/welcome_screen.py',
            'WelcomeScreen', ['on_recent_row_activated'])
        methods['on_recent_row_activated'](
            SimpleNamespace(workspace=self.workspace),
            None, SimpleNamespace(filename=self.filename))
        self.assertEqual(self.opened, [self.filename])
        self.assertEqual(self.removed, [])

    def test_switcher_row_attempts_open_without_removing(self):
        methods = _load_methods(
            'setzer/popovers/document_switcher/document_switcher.py',
            'DocumentSwitcher', ['on_recent_row_activated'])
        presenter = SimpleNamespace(
            workspace=self.workspace,
            view=SimpleNamespace(dialog=SimpleNamespace(
                close=lambda: self.closed.append(True))))
        methods['on_recent_row_activated'](
            presenter, SimpleNamespace(filename=self.filename))
        self.assertEqual(self.opened, [self.filename])
        self.assertEqual(self.removed, [])
        self.assertEqual(self.closed, [True])


class BatchOpenDialogTest(unittest.TestCase):

    def test_do_open_files_uses_workspace_batch_entry(self):
        '''对话框只负责收集与汇总，逐文件打开逻辑收敛在 workspace。'''
        methods = _load_methods(
            OPEN_DIALOG, 'OpenDocumentDialog', ['_do_open_files'])
        calls = []
        dialog = SimpleNamespace(
            workspace=SimpleNamespace(
                open_files_from_user=lambda paths: calls.append(paths) or []),
            _show_open_errors=lambda failed: None)
        methods['_do_open_files'](dialog, ['/p/a.tex', '/p/b.tex'])
        self.assertEqual(calls, [['/p/a.tex', '/p/b.tex']])


if __name__ == '__main__':
    unittest.main()
