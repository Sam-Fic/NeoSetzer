#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''sticky scroll 标题条命中判定与点击跳转（无界面 AST 测试）。

标题条 DrawingArea 挂在编辑器 overlay 上且保持 targetable：点击某一节标题条
必须跳到该章节源码行（claim 阻止 press 落到被遮行），未命中则放行事件。
_section_at_y 的行布局必须与 draw 的 y_cursor 推进一致。'''

import ast
from pathlib import Path
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]
STICKY = 'setzer/document/sticky_scroll/sticky_scroll.py'

METHOD_NAMES = {'_section_at_y', '_on_pressed'}


def make_sticky(current_sections=None, next_section=None, offset=0,
                section_height=20):
    source = ROOT / STICKY
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls_node = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'StickyScroll')
    methods = [node for node in cls_node.body
               if isinstance(node, ast.FunctionDef) and node.name in METHOD_NAMES]
    namespace = {}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'),
         namespace)
    attrs = {node.name: namespace[node.name] for node in methods}
    # _on_pressed 按属性名访问 self.document / self.source_view，并调用
    # self._section_at_y，因此类上必须同时挂两个方法。
    cls = type('StickyScroll', (), attrs)
    sticky = cls()
    sticky.current_sections = current_sections if current_sections is not None else []
    sticky._next_section = next_section
    sticky._offset = offset
    sticky._section_height = section_height
    sticky.document = Mock()
    return sticky


def section(name, start_line, level):
    return ('section', name, start_line, start_line + 10, level)


class TestSectionAtY(unittest.TestCase):
    def test_hits_current_section_by_index(self):
        sections = [section('A', 1, 1), section('B', 20, 2), section('C', 40, 3)]
        sticky = make_sticky(current_sections=sections)
        self.assertIs(sticky._section_at_y(5), sections[0])
        self.assertIs(sticky._section_at_y(25), sections[1])
        self.assertIs(sticky._section_at_y(45), sections[2])

    def test_row_boundaries_take_next_row(self):
        sections = [section('A', 1, 1), section('B', 20, 2)]
        sticky = make_sticky(current_sections=sections)
        self.assertIs(sticky._section_at_y(0), sections[0])
        self.assertIs(sticky._section_at_y(19.9), sections[0])
        self.assertIs(sticky._section_at_y(20), sections[1])

    def test_partial_next_section_hits_within_offset(self):
        sections = [section('A', 1, 1)]
        nxt = section('B', 20, 2)
        sticky = make_sticky(current_sections=sections, next_section=nxt, offset=8)
        # A 行占 [0, 20)，B 部分带占 [20, 28)。
        self.assertIs(sticky._section_at_y(24), nxt)
        self.assertIsNone(sticky._section_at_y(28))

    def test_next_section_not_hit_when_fully_offscreen(self):
        sections = [section('A', 1, 1)]
        nxt = section('B', 20, 2)
        sticky = make_sticky(current_sections=sections, next_section=nxt, offset=0)
        self.assertIsNone(sticky._section_at_y(24))

    def test_next_section_hits_without_current_rows(self):
        nxt = section('B', 20, 2)
        sticky = make_sticky(next_section=nxt, offset=10)
        self.assertIs(sticky._section_at_y(0), nxt)
        self.assertIsNone(sticky._section_at_y(12))

    def test_out_of_range_returns_none(self):
        sections = [section('A', 1, 1)]
        sticky = make_sticky(current_sections=sections)
        self.assertIsNone(sticky._section_at_y(-1))
        self.assertIsNone(sticky._section_at_y(20))

    def test_no_rows_returns_none(self):
        sticky = make_sticky()
        self.assertIsNone(sticky._section_at_y(0))

    def test_zero_line_height_returns_none(self):
        sticky = make_sticky(current_sections=[section('A', 1, 1)],
                             section_height=0)
        self.assertIsNone(sticky._section_at_y(0))


class TestOnPressed(unittest.TestCase):
    def test_hit_navigates_and_claims(self):
        sections = [section('A', 1, 1), section('B', 20, 2)]
        sticky = make_sticky(current_sections=sections)
        gesture = Mock()
        sticky._on_pressed(gesture, 1, 100, 25)
        gesture.claim.assert_called_once_with()
        sticky.document.reveal_line.assert_called_once_with(20, mode='top',
                                                            grab_focus=True)

    def test_hit_next_section_navigates_to_its_line(self):
        sections = [section('A', 1, 1)]
        nxt = section('B', 20, 2)
        sticky = make_sticky(current_sections=sections, next_section=nxt, offset=8)
        gesture = Mock()
        sticky._on_pressed(gesture, 1, 100, 24)
        gesture.claim.assert_called_once_with()
        sticky.document.reveal_line.assert_called_once_with(20, mode='top',
                                                            grab_focus=True)

    def test_miss_does_not_claim_or_navigate(self):
        # 未命中（如节集合已空但尺寸尚未更新时收到旧坐标的 press）必须放行，
        # 让事件下传给 source_view 正常点选。
        sticky = make_sticky()
        gesture = Mock()
        sticky._on_pressed(gesture, 1, 100, 5)
        gesture.claim.assert_not_called()
        sticky.document.reveal_line.assert_not_called()


if __name__ == '__main__':
    unittest.main()
