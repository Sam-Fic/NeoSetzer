#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''编辑器侧 SyncTeX 高亮的淡出曲线（无界面 AST 测试）。

回归点：统一降低高亮浓度的那次改动把 tag 的**创建**浓度降到 0.20，却没
同步**淡出**公式——淡出仍按 accent 的原始 alpha（1.0）乘满 20 档，于是淡出
第一帧 alpha 从 0.20 突跳到 1.0。视觉表现是「淡橙 → 闪一下特别浓的纯橙 →
消失」。

本测试锁定两条性质：
  1. 淡出全程 alpha 不超过 tag 创建时的浓度（无闪跳）；
  2. 淡出单调不增，且窗口结束后 tag 被摘除。
'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]

DOCUMENT = 'setzer/document/document.py'
FADE_METHOD = 'remove_or_color_highlight_tags'
EASE_METHOD = 'ease'
MAX_ALPHA_CONST = '_HIGHLIGHT_SECTION_MAX_ALPHA'


def load_document_methods(names, namespace):
    '''从 Document 类里摘出指定方法，exec 进给定的命名空间后返回它。

    项目既有约定：被测方法用 AST 单独 exec，避免 import gi 与构造真实控件。
    '''
    source = (ROOT / DOCUMENT).read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef) and node.name == 'Document')
    wanted = [node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name in names]
    found = {node.name for node in wanted}
    missing = set(names) - found
    assert not missing, 'missing methods in {}: {}'.format(DOCUMENT, missing)
    module = ast.Module(body=wanted, type_ignores=[])
    exec(compile(module, DOCUMENT, 'exec'), namespace)
    return namespace


def read_max_alpha():
    '''从源码读出 tag 创建时的浓度常量（不写死数值，跟随源码改动）。'''
    source = (ROOT / DOCUMENT).read_text(encoding='utf-8')
    tree = ast.parse(source)
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == MAX_ALPHA_CONST:
                return ast.literal_eval(node.value)
    raise AssertionError('constant not found: ' + MAX_ALPHA_CONST)


class FakeRGBA:
    def __init__(self):
        self.red = 0.0
        self.green = 0.0
        self.blue = 0.0
        self.alpha = 0.0


class FakeAccent:
    '''accent 语义色：RGB 是橙调，alpha 全不透明（1.0）。

    1.0 的原始 alpha 正是旧公式会乘满的那个值——回归测试必须能抓住它。
    '''
    def __init__(self):
        self.red = 0.90
        self.green = 0.40
        self.blue = 0.10
        self.alpha = 1.0


class FakeTag:
    def __init__(self):
        self.alphas = []

    def set_property(self, name, value):
        if name == 'background-rgba':
            self.alphas.append(value.alpha)


class FakeBuffer:
    def __init__(self):
        self.removed = []

    def get_start_iter(self):
        return 'start'

    def get_end_iter(self):
        return 'end'

    def remove_tag(self, tag, start, end):
        self.removed.append(tag)

    def get_tag_table(self):
        return SimpleNamespace(remove=lambda tag: None)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now


class TestEditorHighlightFade(unittest.TestCase):
    '''反向 SyncTeX：编辑器里的高亮淡出曲线。'''

    def make(self):
        clock = FakeClock()
        namespace = {
            'Gdk': SimpleNamespace(RGBA=FakeRGBA),
            'ColorManager': SimpleNamespace(
                get_ui_color=lambda name: FakeAccent()),
            'time': clock,
            MAX_ALPHA_CONST: read_max_alpha(),
        }
        load_document_methods({FADE_METHOD, EASE_METHOD}, namespace)

        class Doc:
            pass

        Doc.remove_or_color_highlight_tags = namespace[FADE_METHOD]
        Doc.ease = namespace[EASE_METHOD]

        doc = Doc()
        doc.source_buffer = FakeBuffer()
        doc._highlight_timeout_id = 1234
        doc.highlight_tags = {}
        return doc, clock

    def test_fade_alpha_never_jumps_above_creation_alpha(self):
        doc, clock = self.make()
        tag = FakeTag()
        doc.highlight_tags = {1: {'tag': tag, 'time': 100.0}}
        max_alpha = read_max_alpha()

        alphas = []
        # 采样整个淡出窗口（1.5s 起算，0.25s 淡完）。
        for step in range(13):
            clock.now = 100.0 + 1.5 + step * 0.02
            doc.remove_or_color_highlight_tags()
            if tag.alphas:
                alphas.append(tag.alphas[-1])

        self.assertTrue(alphas, '淡出窗口内没有取到 alpha')
        # 旧公式会让第一帧直接跳到 1.0（纯橙闪一下）。
        self.assertLessEqual(max(alphas), max_alpha + 1e-9)
        # 淡出必须与 tag 创建时的浓度连续，不闪跳。
        self.assertGreaterEqual(alphas[0], max_alpha * 0.95)

    def test_fade_is_monotonic_and_ends_with_removal(self):
        doc, clock = self.make()
        tag = FakeTag()
        doc.highlight_tags = {1: {'tag': tag, 'time': 100.0}}

        alphas = []
        for step in range(13):
            clock.now = 100.0 + 1.5 + step * 0.02
            doc.remove_or_color_highlight_tags()
            if tag.alphas:
                alphas.append(tag.alphas[-1])

        for previous, current in zip(alphas, alphas[1:]):
            self.assertLessEqual(current, previous + 1e-9)
        self.assertGreaterEqual(alphas[-1], 0.0)

        # 窗口结束后 tag 被摘除，循环返回 False 交还 timeout。
        clock.now = 100.0 + 1.8
        self.assertFalse(doc.remove_or_color_highlight_tags())
        self.assertEqual(doc.highlight_tags, {})
        self.assertEqual(len(doc.source_buffer.removed), 1)


if __name__ == '__main__':
    unittest.main()
