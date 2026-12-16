#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''构建按钮在空闲、构建、停止构建之间切换时的无障碍名称与阶段描述。

按钮是纯图标按钮，无障碍名称必须随状态切换：构建中读成“停止构建”，
结束后恢复为“保存并构建”；构建阶段（如 LaTeX · Pass 2）只作为
DESCRIPTION，不替换按钮名称。
'''

import ast
import types
import unittest
from pathlib import Path
from unittest import mock

from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.helpers import a11y

ROOT = Path(__file__).resolve().parents[2]
VIEW = ROOT / 'setzer/document/build_widget/build_widget_viewgtk.py'
WIDGET = ROOT / 'setzer/document/build_widget/build_widget.py'

BUILD_LABEL = 'Save and Build .pdf-file From Document'
STOP_LABEL = 'Stop Building'


class FakeButton:
    '''最小 Gtk.Button 替身：记录 LABEL / DESCRIPTION 与 tooltip。'''

    def __init__(self):
        self.label = None
        self.tooltip = None
        self.properties = []
        self.child = None
        self.action_name = None
        self.css_classes = set()

    def get_label(self):
        return self.label

    def set_tooltip_text(self, text):
        self.tooltip = text

    def update_property(self, props, values):
        self.properties.append((list(props), list(values)))

    def set_child(self, child):
        self.child = child

    def set_action_name(self, name):
        self.action_name = name

    def add_css_class(self, name):
        self.css_classes.add(name)

    def remove_css_class(self, name):
        self.css_classes.discard(name)

    def property_values(self, prop):
        return [values[0] for props, values in self.properties
                if props == [prop]]


class FakeView:
    pass


def load_view_class(namespace):
    tree = ast.parse(VIEW.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'BuildWidgetView')
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef)
               and node.name in (
                   'switch_to_building', 'switch_to_idle', 'set_stage',
                   'clear_stage', '_set_stage_description')]
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(VIEW), 'exec'),
         namespace)


class TestBuildButtonAccessibility(unittest.TestCase):

    def setUp(self):
        self._orig_gtk = shortcut_tooltips.Gtk
        self._orig_settings = shortcut_tooltips._settings
        self._orig_entries = list(shortcut_tooltips._entries)
        shortcut_tooltips._entries.clear()

        class StubSettings:
            def connect(self, *args):
                pass

            def get_value(self, *args):
                return None

        shortcut_tooltips._settings = StubSettings()
        shortcut_tooltips.Gtk = types.SimpleNamespace(
            AccessibleProperty=types.SimpleNamespace(
                LABEL='LABEL', DESCRIPTION='DESCRIPTION'))

        def restore():
            shortcut_tooltips.Gtk = self._orig_gtk
            shortcut_tooltips._settings = self._orig_settings
            shortcut_tooltips._entries[:] = self._orig_entries

        self.addCleanup(restore)

        self.gtk = types.SimpleNamespace(
            AccessibleProperty=types.SimpleNamespace(
                LABEL='LABEL', DESCRIPTION='DESCRIPTION'))
        self.namespace = {
            'Gtk': self.gtk,
            'a11y': a11y,
            'shortcut_tooltips': shortcut_tooltips,
            '_': lambda text: text,
        }
        load_view_class(self.namespace)

        self.view = FakeView()
        self.view.build_button = FakeButton()
        self.view.active_box = object()
        self.view.idle_icon = object()
        self.view._building_tooltip_base = STOP_LABEL
        for name in ('switch_to_building', 'switch_to_idle', 'set_stage',
                     'clear_stage', '_set_stage_description'):
            setattr(self.view, name,
                    types.MethodType(self.namespace[name], self.view))

    def test_switch_to_building_updates_accessible_label(self):
        self.view.switch_to_building()
        button = self.view.build_button
        self.assertEqual(button.property_values('LABEL'), [STOP_LABEL])
        self.assertEqual(button.property_values('DESCRIPTION'), [''])
        self.assertIs(button.child, self.view.active_box)

    def test_stage_is_accessible_description_not_label(self):
        self.view.switch_to_building()
        self.view.set_stage('LaTeX', 2)
        button = self.view.build_button
        self.assertEqual(button.property_values('DESCRIPTION')[-1],
                         'LaTeX · Pass 2')
        self.assertEqual(button.property_values('LABEL'), [STOP_LABEL])
        self.assertEqual(button.tooltip, STOP_LABEL + ' — LaTeX · Pass 2')

    def test_clear_stage_removes_accessible_description(self):
        self.view.switch_to_building()
        self.view.set_stage('LaTeX', 2)
        self.view.clear_stage()
        button = self.view.build_button
        self.assertEqual(button.property_values('DESCRIPTION')[-1], '')
        self.assertEqual(button.property_values('LABEL'), [STOP_LABEL])
        self.assertEqual(button.tooltip, STOP_LABEL)

    def test_switch_to_idle_restores_label_and_clears_stage(self):
        self.view.switch_to_building()
        self.view.set_stage('LaTeX', 2)
        self.view.switch_to_idle()
        button = self.view.build_button
        self.assertEqual(button.property_values('LABEL')[-1], BUILD_LABEL)
        self.assertEqual(button.property_values('DESCRIPTION')[-1], '')
        self.assertEqual(button.action_name, 'win.save-and-build')
        self.assertIs(button.child, self.view.idle_icon)


class TestStoppingTooltipGuard(unittest.TestCase):
    '''“正在停止”仍属于停止构建态，设置变化不能把名称刷回空闲文案。'''

    def setUp(self):
        tree = ast.parse(WIDGET.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'BuildWidget')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == 'update_build_button_tooltip')
        ns = {
            '_': lambda text: text,
            'shortcut_tooltips': mock.Mock(),
        }
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(WIDGET), 'exec'),
             ns)
        self.update_tooltip = ns['update_build_button_tooltip']
        self.tooltips = ns['shortcut_tooltips']

    def test_building_and_stopping_states_do_not_overwrite(self):
        for state in ('building', 'stopping'):
            with self.subTest(state=state):
                obj = mock.Mock()
                obj.build_button_state = (state, 0)
                self.update_tooltip(obj)
                obj._active_interpreter_display.assert_not_called()
                self.tooltips.set_tooltip.assert_not_called()

    def test_idle_state_still_refreshes_tooltip(self):
        obj = mock.Mock()
        obj.build_button_state = ('idle', 0)
        obj._active_interpreter_display.return_value = 'PDFLaTeX'
        obj.document.build_system.get_active_profile_name.return_value = None
        self.update_tooltip(obj)
        obj._active_interpreter_display.assert_called_once()
        self.tooltips.set_tooltip.assert_called_once()


if __name__ == '__main__':
    unittest.main()
