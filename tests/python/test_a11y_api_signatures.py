#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''无障碍 API 调用形状的静态守卫（无 GTK 依赖）。

两类曾经真实发生过的问题：
1. update_property / update_state 传两个单值：GTK 要求「属性列表 + 值列表」，
   单值形式抛 TypeError，被 except 吞掉后属性从未生效；
2. 纯图标 Adw.Toggle 直接调 update_property：Adw.Toggle 是 model 不是
   Widget，必然 AttributeError；正确做法是交给 helpers.a11y.label_toggle_group。
'''

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer'


def iter_python_files():
    for path in SOURCE.rglob('*.py'):
        if '__pycache__' in path.parts:
            continue
        yield path


def parse(path):
    return ast.parse(path.read_text(encoding='utf-8'), filename=str(path))


class TestAccessibleApiShapes(unittest.TestCase):

    def test_property_and_state_calls_pass_lists(self):
        offenders = []
        for path in iter_python_files():
            for node in ast.walk(parse(path)):
                if not isinstance(node, ast.Call):
                    continue
                if not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in ('update_property', 'update_state'):
                    continue
                # a11y.update_property(widget, prop, value) 是本仓库的包装，
                # 不是 GTK 方法调用。
                if (isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'a11y'):
                    continue
                # 无参同名方法（如本仓库组件的 self.update_state()）与
                # Gtk.Accessible 无关。
                if not node.args:
                    continue
                if not isinstance(node.args[0], ast.List):
                    offenders.append(
                        '{}:{}'.format(path.relative_to(ROOT), node.lineno))
        self.assertEqual(
            offenders, [],
            'update_property/update_state 第一个参数必须是列表：'
            + ', '.join(offenders))

    def test_icon_only_toggles_use_label_helper(self):
        offenders = []
        for path in iter_python_files():
            tree = parse(path)
            icon_only = False
            helper_used = False
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if (isinstance(func, ast.Attribute)
                        and func.attr == 'label_toggle_group'):
                    helper_used = True
                if not (isinstance(func, ast.Attribute)
                        and func.attr == 'Toggle'
                        and isinstance(func.value, ast.Name)
                        and func.value.id == 'Adw'):
                    continue
                keywords = {kw.arg for kw in node.keywords if kw.arg}
                if 'icon_name' in keywords and 'label' not in keywords:
                    icon_only = True
            if icon_only and not helper_used:
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(
            offenders, [],
            '纯图标 Adw.Toggle 必须经 helpers.a11y.label_toggle_group 补名：'
            + ', '.join(offenders))


if __name__ == '__main__':
    unittest.main()