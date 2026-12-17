#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# 插入表格弹窗的合并提示残留：LONGtable + 重复表头 + 首行纵向合并会关掉重复
# 表头并报红，但切回普通表格 / 修正合并 / 取消重开之后预览已经恢复，旧提示
# 仍然留在 merge_status 上。这里用 AST 从源码取出相关方法，跑在假视图上：
#   - 渲染成功时清掉旧提示（含渲染校验错误）；
#   - 重复表头冲突解除后清掉「Header repetition was disabled…」；
#   - reset() 清空提示。
# 不导入 GTK：源码方法按原样装载，替换只发生在测试替身上。

import ast
import importlib.util
import os
import unittest
from pathlib import Path

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

CONTROLLER_SOURCE = REPO / 'setzer/dialogs/insert_table/insert_table_controller.py'
VIEW_SOURCE = REPO / 'setzer/dialogs/insert_table/insert_table_viewgtk.py'

CONTROLLER_METHODS = ('_ensure_merge_compatibility', '_clear_merge_error', '_refresh_preview')
VIEW_METHODS = ('set_merge_status', 'set_merge_error', 'set_merge_validation_error',
                'get_merge_error', 'get_merge_error_is_validation_error')


def load_methods(path, class_name, method_names, namespace=None):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    module = ast.Module(body=[
        node for node in class_node.body
        if isinstance(node, ast.FunctionDef) and node.name in method_names
    ], type_ignores=[])
    namespace = dict(namespace or {})
    exec(compile(module, str(path), 'exec'), namespace)
    return namespace


def translate(message):
    return message


def load_cell_merge_class():
    # 走包导入会拉起 __init__ 里的 GTK 控制器，这里直接按文件装载纯逻辑模块。
    path = REPO / 'setzer/dialogs/insert_table/table_generator.py'
    spec = importlib.util.spec_from_file_location('_insert_table_generator', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CellMerge


CellMerge = load_cell_merge_class()

REPEAT_HEADER_MESSAGE = 'Header repetition was disabled because a first-row merge spans multiple rows'


class FakeLabel:
    def __init__(self):
        self.text = ''
        self.visible = False
        self.classes = {'error'}

    def set_text(self, text):
        self.text = text

    def get_text(self):
        return self.text

    def get_visible(self):
        return self.visible

    def set_visible(self, visible):
        self.visible = visible

    def add_css_class(self, name):
        self.classes.add(name)

    def remove_css_class(self, name):
        self.classes.discard(name)


class FakeSwitch:
    def __init__(self, active):
        self.active = active

    def get_active(self):
        return self.active

    def set_active(self, value):
        self.active = value


class FakeRenderSpec:
    def __init__(self, error=None):
        self.error = error

    def render(self):
        if self.error:
            raise ValueError(self.error)
        return 'preview'


VIEW_NAMESPACE = load_methods(VIEW_SOURCE, 'InsertTableView', VIEW_METHODS, {'_': translate})


def make_view():
    view = type('FakeView', (), {name: VIEW_NAMESPACE[name] for name in VIEW_METHODS})()
    view.merge_status = FakeLabel()
    view.merge_error_is_validation_error = False
    view.previews = []

    def set_preview(text):
        view.previews.append(text)

    view.set_preview = set_preview
    return view


def make_controller(view, environment='tabular'):
    namespace = load_methods(
        CONTROLLER_SOURCE, 'InsertTableController', CONTROLLER_METHODS,
        dict(VIEW_NAMESPACE, _=translate))
    controller = type('FakeController', (), {
        name: namespace[name] for name in CONTROLLER_METHODS})()
    controller.view = view
    controller.spec = FakeRenderSpec()
    controller._get_spec = lambda: controller.spec
    controller._preview_error = None
    controller.cell_merges = ()
    view.get_environment = lambda: environment
    view.header_switch = FakeSwitch(True)
    view.repeat_header_switch = FakeSwitch(True)
    return controller


class InsertTableMergeStatusTest(unittest.TestCase):

    def test_successful_refresh_clears_stale_notice(self):
        view = make_view()
        controller = make_controller(view)
        controller.spec = FakeRenderSpec()
        view.set_merge_error(REPEAT_HEADER_MESSAGE)

        controller._refresh_preview()

        self.assertEqual(view.get_merge_error(), '')
        self.assertFalse(view.merge_status.get_visible())

    def test_validation_error_clears_once_render_succeeds(self):
        view = make_view()
        controller = make_controller(view)
        controller.spec = FakeRenderSpec('render failed')

        controller._refresh_preview()
        self.assertEqual(view.get_merge_error(), 'render failed')
        self.assertTrue(view.get_merge_error_is_validation_error())
        self.assertIn('error', view.merge_status.classes)

        controller.spec = FakeRenderSpec()
        controller._refresh_preview()
        self.assertEqual(view.get_merge_error(), '')
        self.assertFalse(view.get_merge_error_is_validation_error())

    def test_successful_refresh_clears_every_notice(self):
        view = make_view()
        controller = make_controller(view)
        controller.spec = FakeRenderSpec()
        view.set_merge_error('some other notice')

        controller._refresh_preview()

        self.assertEqual(view.get_merge_error(), '')
        self.assertEqual(view.previews, ['preview'])

    def test_repeat_header_conflict_reports_and_clears(self):
        view = make_view()
        controller = make_controller(view, environment='longtable')
        controller.cell_merges = (CellMerge(row=0, column=0, row_span=2, column_span=1),)

        self.assertFalse(controller._ensure_merge_compatibility())
        self.assertFalse(view.repeat_header_switch.get_active())
        self.assertEqual(view.get_merge_error(), REPEAT_HEADER_MESSAGE)

        # 冲突解除（例如切回普通表格或移除合并）后提示应消失。
        view.get_environment = lambda: 'tabular'
        self.assertTrue(controller._ensure_merge_compatibility())
        self.assertEqual(view.get_merge_error(), '')

    def test_ensure_merge_compatibility_keeps_other_notices(self):
        view = make_view()
        controller = make_controller(view)

        self.assertTrue(controller._ensure_merge_compatibility())
        self.assertEqual(view.get_merge_error(), '')

        view.set_merge_error('some other notice')
        self.assertTrue(controller._ensure_merge_compatibility())
        self.assertEqual(view.get_merge_error(), 'some other notice')

    def test_reset_clears_merge_status(self):
        source = VIEW_SOURCE.read_text(encoding='utf-8')
        reset_node = next(node for node in ast.walk(ast.parse(source))
                          if isinstance(node, ast.FunctionDef) and node.name == 'reset')
        self.assertIn('self.set_merge_error()', ast.get_source_segment(source, reset_node))


if __name__ == '__main__':
    unittest.main()
