#!/usr/bin/env python3
# coding: utf-8
#
# PreviewPresenter.show_diff_view 的外部入口落点（Git 页 PDF diff 经
# git_section.py 以 auto_baseline=False 调用；早先也供已移除的 toast 按钮用）。
#
# 这条路径曾经必然崩溃：实现里写成 main_window.workspace，但 workspace
# 挂在 ServiceLocator 上，MainWindow 只管 widget。异常发生在按钮回调里会被
# GTK 吞掉，表现为「点了没反应」。所以这里把真方法抽出来执行，锁住
# 「能跑通且切到 diff」这一行为。
#
# presenter 方法用 ast 抽取到假对象上测（同 test_preview_diff_mode 的范式），
# 不构造真 GTK widget。

import ast
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PRESENTER = 'setzer/document/preview/preview_presenter.py'


def load_method(relative_path, class_name, method_name, namespace):
    '''把类里的单个方法 exec 进 namespace 并返回（供拼装假类使用）。'''
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name == method_name:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'),
                 namespace)
            return namespace[method_name]
    raise AssertionError('missing method: {}'.format(method_name))


class FakeWorkspace:
    def __init__(self):
        self.calls = []

    # 右栏只剩预览一页：显隐只有 set_show_preview 一个入口（帮助已迁到
    # 独立窗口，不再有「预览还是帮助」的二选一）。
    def set_show_preview(self, show_preview):
        self.calls.append(show_preview)


class FakePresenter:
    def __init__(self):
        self.modes = []

    def set_mode(self, mode):
        self.modes.append(mode)


class FakeMainWindow:
    '''真实 MainWindow 的形状：有 preview_panel，**没有** workspace 属性。'''

    def __init__(self):
        self.preview_panel = mock.Mock(presenter=FakePresenter())


class ShowDiffViewTest(unittest.TestCase):

    def setUp(self):
        # 被测方法在函数内 `from setzer.app.service_locator import ServiceLocator`，
        # 这里注入一个只提供两个 getter 的桩模块，避免拖入 gi / GTK 依赖链。
        self.workspace = FakeWorkspace()
        self.main_window = FakeMainWindow()
        self.ServiceLocator = mock.Mock()
        self.ServiceLocator.get_main_window.return_value = self.main_window
        self.ServiceLocator.get_workspace.return_value = self.workspace
        module = types.ModuleType('setzer.app.service_locator')
        module.ServiceLocator = self.ServiceLocator
        self._saved = {name: sys.modules.get(name)
                       for name in ('setzer.app.service_locator',)}
        sys.modules['setzer.app.service_locator'] = module

        # 装进真类里让方法拿到 self 绑定（SimpleNamespace 不会绑定 self）。
        self.subject = type('FakePreviewPresenter', (),
                            {'show_diff_view': load_method(
                                PRESENTER, 'PreviewPresenter', 'show_diff_view', {})})()

    def tearDown(self):
        for name, saved in self._saved.items():
            if saved is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved

    def test_uses_service_locator_workspace_not_main_window(self):
        '''回归：workspace 从 ServiceLocator 取，不从 MainWindow 取。'''
        self.subject.show_diff_view()

        self.ServiceLocator.get_workspace.assert_called_once_with()
        self.assertEqual(self.workspace.calls, [True])
        self.assertEqual(self.main_window.preview_panel.presenter.modes, ['diff'])

    def test_main_window_without_workspace_attribute_still_works(self):
        '''MainWindow 上没有 workspace 属性也不能抛 AttributeError。

        FakeMainWindow 刻意不定义 workspace，正是崩溃现场的形状；
        若实现退回 main_window.workspace，这里会失败。
        '''
        self.assertFalse(hasattr(self.main_window, 'workspace'))
        self.subject.show_diff_view()  # 不抛异常即通过

    def test_missing_workspace_is_a_silent_noop(self):
        '''workspace 尚未注入（bootstrap 早期）时安静返回，不炸。'''
        self.ServiceLocator.get_workspace.return_value = None

        self.subject.show_diff_view()

        self.assertEqual(self.workspace.calls, [])
        self.assertEqual(self.main_window.preview_panel.presenter.modes, [])

    def test_missing_main_window_is_a_silent_noop(self):
        self.ServiceLocator.get_main_window.return_value = None

        self.subject.show_diff_view()

        self.assertEqual(self.workspace.calls, [])


if __name__ == '__main__':
    unittest.main()
