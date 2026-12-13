#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
#
# 门禁测试：文档属性里「行尾格式」下拉的**视图选项顺序**必须与控制器
# `_line_ending_values` 一一对应——两边各写一份顺序，错一位就会把 CRLF 文件
# 显示成 LF 并把用户的选择不落盘。同类先例：test_command_palette_catalog 用
# 源码断言守住跨文件契约。

import ast
import re
import sys
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

VIEW = REPO / 'setzer/dialogs/document_properties/document_properties_viewgtk.py'
CONTROLLER = REPO / 'setzer/dialogs/document_properties/document_properties.py'


def _view_line_ending_labels():
    source = VIEW.read_text(encoding='utf-8')
    block = re.search(r'line_ending_row = Adw\.ComboRow\(\).*?StringList\.new\(\[(.*?)\]\)',
                      source, re.S)
    assert block, '视图里找不到 line_ending_row 的选项列表'
    return re.findall(r"'([^']*)'", block.group(1))


class TestLineEndingRowContract(unittest.TestCase):

    def test_option_order_matches_controller(self):
        source = CONTROLLER.read_text(encoding='utf-8')
        declared = re.search(r'self\._line_ending_values = (\[.*?\])', source)
        assert declared, '控制器里找不到 _line_ending_values'
        values = ast.literal_eval(declared.group(1))
        labels = _view_line_ending_labels()
        self.assertEqual(len(labels), len(values))
        # 标签文案里的 LF / CRLF / CR 顺序必须与值数组同序。
        self.assertEqual([label.split(' ')[0] for label in labels],
                         ['LF', 'CRLF', 'CR'])
        self.assertEqual(values, ['\n', '\r\n', '\r'])

    def test_row_is_not_a_document_setting_override(self):
        # 换行符是文件属性：不进 DocumentSettings，否则切文件会带上别处的选择。
        controller = CONTROLLER.read_text(encoding='utf-8')
        apply_body = controller[controller.index('def _on_apply'):]
        self.assertIn('set_line_ending(', apply_body)
        self.assertNotIn("set_document_override(doc, 'line_ending'", apply_body)

    def test_sync_reports_disk_composition(self):
        controller = CONTROLLER.read_text(encoding='utf-8')
        self.assertIn('_line_ending_counts', controller)
        self.assertIn('is_mixed', controller)

    def test_apply_only_converts_when_selection_changed(self):
        # 打开对话框只为改别的属性就点保存时，不能顺手把混合行尾的缓冲区
        # 改写并置脏——那会冒出一个来源不明的 `*`。
        controller = CONTROLLER.read_text(encoding='utf-8')
        apply_body = controller[controller.index('def _on_apply'):]
        code = '\n'.join(line for line in apply_body.splitlines()
                         if not line.lstrip().startswith('#'))
        self.assertIn('if ending != current:', code)
        self.assertIn('normalize_line_ending', code)
        self.assertIn('doc.set_line_ending(ending)', code)
        self.assertNotIn('doc.set_line_ending(self._line_ending_values[', code)


if __name__ == '__main__':
    unittest.main()
