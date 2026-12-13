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

'''状态栏「片段占位符进度」字段的回归测试。

占位符零宽化（见 setzer/snippets/placeholders.py）之后，buffer 里没有任何
字形再提示「这里有一个有顺序的填写序列」。光标能指出当前待填位置，但说不
出「第几个、还有几个、按什么键走下一个」——状态栏的 ``Tab Stop n/m`` 是这
部分信息的唯一出口。显示/隐藏条件一旦错，用户要么在打环境名时看到假进度，
要么按完 Esc 之后还被吊在一个已经不存在的序列里。

测试用 AST 抽出 ``StatusBar.update_tabstop_field`` 的方法体，在伪 self 上执行，
不 import gi：CI 没有显示环境（同 test_tab_jump_brackets 的取法）。视图侧的
接线（标签确实挂上、且不参与折叠）用静态断言钉住。
'''

import ast
import os
from types import SimpleNamespace
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PRESENTER_SOURCE = os.path.join(
    REPO, 'setzer', 'document', 'statusbar', 'statusbar.py')
VIEW_SOURCE = os.path.join(
    REPO, 'setzer', 'document', 'statusbar', 'statusbar_viewgtk.py')


def _module(path):
    with open(path, encoding='utf-8') as handle:
        return ast.parse(handle.read(), filename=path)


def _class_node(tree, name):
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError('{} 里找不到类 {}'.format(PRESENTER_SOURCE, name))


def load_update_tabstop_field():
    '''把 StatusBar.update_tabstop_field 抽出来，配一份最小全局命名空间。'''
    node = _class_node(_module(PRESENTER_SOURCE), 'StatusBar')
    for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name == 'update_tabstop_field':
            module = ast.Module(body=[item], type_ignores=[])
            # gettext 的 `_` 在测试里等价于恒等函数：断言的就是 msgid 本身。
            namespace = {'_': lambda text: text}
            exec(compile(module, PRESENTER_SOURCE, 'exec'), namespace)
            return namespace['update_tabstop_field']
    raise AssertionError('StatusBar 里找不到 update_tabstop_field')


class _FakeLabel(object):

    def __init__(self):
        self.text = ''
        self.visible = False
        self.tooltip = None

    def set_text(self, text):
        self.text = text

    def set_visible(self, visible):
        self.visible = visible

    def set_tooltip_text(self, text):
        self.tooltip = text


class _FakeSession(object):

    def __init__(self, progress):
        self._progress = progress

    def progress(self):
        return self._progress


class TabstopFieldTest(unittest.TestCase):

    def setUp(self):
        self.update = load_update_tabstop_field()
        self.label = _FakeLabel()
        self.view = SimpleNamespace(tabstop_label=self.label)

    def refresh(self, session):
        self.update(SimpleNamespace(
            document=SimpleNamespace(snippet_session=session),
            view=self.view))

    def test_hidden_when_no_snippet_is_being_filled(self):
        self.refresh(None)

        self.assertFalse(self.label.visible)

    def test_shows_the_active_stop_and_the_total(self):
        self.refresh(_FakeSession((2, 3)))

        self.assertTrue(self.label.visible)
        self.assertEqual(self.label.text, 'Tab Stop 2/3')

    def test_hidden_again_when_the_session_finishes(self):
        self.refresh(_FakeSession((1, 2)))
        self.assertTrue(self.label.visible)

        self.refresh(None)

        self.assertFalse(self.label.visible)

    def test_hidden_while_the_session_has_no_active_stop(self):
        # activate=False 的 \begin{} 尾巴：用户还在打环境名，没有序列可报。
        self.refresh(_FakeSession(None))

        self.assertFalse(self.label.visible)

    def test_tooltip_names_the_keys_that_drive_the_sequence(self):
        self.refresh(_FakeSession((1, 2)))

        # 省略号之后仍要能读到全文（docs/ui-guidelines.md 3.6），再加上按键。
        self.assertIn('Tab Stop 1/2', self.label.tooltip)
        for key in ('Tab', 'Shift+Tab', 'Esc'):
            self.assertIn(key, self.label.tooltip)


class TabstopFieldWiringTest(unittest.TestCase):
    r'''视图侧接线：标签挂进状态栏，且不受窄宽度折叠影响。

    折叠会在窗口变窄时隐藏左侧字段（``_COLLAPSE_ORDER``）。占位符进度是
    会话存活期间唯一的位置提示，被折叠掉就等于没有——所以它必须走右侧
    「固定项」通道（与选区行数、构建结果同一档）。
    '''

    def setUp(self):
        self.view = _class_node(_module(VIEW_SOURCE), 'StatusBarView')

    def _init_body(self):
        for item in self.view.body:
            if isinstance(item, ast.FunctionDef) and item.name == '__init__':
                return ast.walk(item)
        raise AssertionError('StatusBarView 里找不到 __init__')

    def test_the_label_is_appended_to_the_bar(self):
        appended = [
            node for node in self._init_body()
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'append'
            and node.args
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == 'tabstop_label']
        self.assertEqual(len(appended), 1)

    def test_the_label_is_a_fixed_right_item(self):
        fixed = [
            node for node in self._init_body()
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Attribute)
                    and target.attr == '_fixed_right_items'
                    for target in node.targets)]
        self.assertEqual(len(fixed), 1)
        names = [element.attr for element in ast.walk(fixed[0].value)
                 if isinstance(element, ast.Attribute)]
        self.assertIn('tabstop_label', names)

    def test_the_label_is_not_collapsible(self):
        order = [
            node for node in self.view.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == '_COLLAPSE_ORDER'
                    for target in node.targets)]
        self.assertEqual(len(order), 1)
        collapsible = [element.value for element in ast.walk(order[0].value)
                       if isinstance(element, ast.Constant)]
        self.assertNotIn('tabstop_label', collapsible)


if __name__ == '__main__':
    unittest.main()
