#!/usr/bin/env python3
# coding: utf-8
#
# diff 改动详情弹窗的尺寸守卫（ui-guidelines §6.5）。
#
# 踩过的坑：弹窗写了 set_content_width(480) / set_content_height(360)，但
# 同时开了 set_follows_content_size(True)。Adw 会把窗口收到内容的 natural
# size，那两个值退化成上限——只有一行改动的 change 会缩成一条细横带，
# 表现为「点 diff 块弹出的窗口太小」。§6.5 要求弹窗分配固定宽高、高度按
# 内容定值而不是跟随内容，所以这里把三条都钉住：
#   1. 宽度取 480（§6.5 已登记的特例，预览浮层）；
#   2. 高度是正数定值（-1 表示内容驱动，属回退）；
#   3. 不出现 follows_content_size，且回填裁剪图后不再重设高度。
#
# 本模块顶层 import gi/Adw，本机无 GTK 时无法实例化，故按仓库既有范式
# （test_git_pdf_diff_wiring）做 AST 结构断言。

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIALOG = 'setzer/document/preview/diff_change_dialog.py'


def _class_node(tree):
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == 'DiffChangeDialog')


def _method_node(cls, name):
    return next(node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name == name)


def _int_value(node):
    '''取整数定值，允许外面包一层 UIZoomManager.scale_px(<int>)。'''
    if (isinstance(node, ast.Constant)
            and isinstance(node.value, int)):
        return node.value
    if (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'scale_px'
            and len(node.args) == 1):
        return _int_value(node.args[0])
    return None


def _call_args(node, attr):
    '''收集 node 子树里 `<x>.<attr>(<int|scale_px(int)>)` 形式的调用实参，返回整数列表。'''
    found = []
    for child in ast.walk(node):
        if (isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == attr
                and child.args):
            value = _int_value(child.args[0])
            if value is not None:
                found.append(value)
    return found


class DiffChangeDialogSizeTest(unittest.TestCase):

    def setUp(self):
        self.tree = ast.parse((ROOT / DIALOG).read_text(encoding='utf-8'))
        self.cls = _class_node(self.tree)
        self.init = _method_node(self.cls, '__init__')

    def test_width_is_registered_special_case(self):
        '''宽度固定 480：§6.5 档位外特例（预览浮层），改值须同步规范表。'''
        self.assertEqual(_call_args(self.init, 'set_content_width'), [480])

    def test_height_is_a_fixed_positive_value(self):
        '''高度必须是正数定值；-1 是「内容驱动」的回退写法。'''
        heights = _call_args(self.init, 'set_content_height')
        self.assertEqual(len(heights), 1)
        self.assertGreater(heights[0], 0, '弹窗高度须为定值，不能是 -1（内容驱动）')

    def test_does_not_follow_content_size(self):
        '''不能开 follows_content_size：它会把固定宽高降级成上限。'''
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                self.assertNotEqual(
                    getattr(node.func, 'attr', None), 'set_follows_content_size',
                    'follows_content_size 会让弹窗缩到内容自然尺寸')

    def test_crop_load_does_not_resize_dialog(self):
        '''裁剪图异步回填后不得重设高度，否则弹窗加载完会跳动。'''
        crop = _method_node(self.cls, '_apply_crop')
        self.assertEqual(_call_args(crop, 'set_content_height'), [])


class DiffChangeDialogMeasureTest(unittest.TestCase):
    '''长改动文本不得撑大弹窗：最小宽度必须留在 480 内容宽以内。'''

    def test_long_text_min_width_fits_content_width(self):
        import sys
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gdk, Gtk
        Gtk.init()
        if Gdk.Display.get_default() is None:
            self.skipTest('no display')
        Adw.init()
        sys.path.insert(0, str(ROOT))
        from setzer.document.preview.diff_change_dialog import DiffChangeDialog
        change = {
            'n': 10,
            'kind': 'change',
            'file': '开题报告_基于视觉语言交互的无人机与机器狗协同导航.tex',
            'line': 67,
            'old_text': '，且每一次升空都可追溯到明确的困境与明确的观测需求',
            'new_text': ('；框架由任务定制的 Agent 驱动，工具设计为路径规划、'
                         '设备行为等优化，每一次升空都可追溯到明确的困境、'
                         '明确的观测需求与可计算的能量收支'),
        }
        dialog = DiffChangeDialog(change, on_accept=lambda: None,
                                  on_revert=lambda: None,
                                  on_undecided=lambda active: None,
                                  revert_info={'available': True})
        child = dialog.get_child()
        min_width, _natural, _min_baseline, _nat_baseline = (
            child.measure(Gtk.Orientation.HORIZONTAL, -1))
        self.assertLessEqual(min_width, dialog.get_content_width(),
                             '长文本最小宽度超过弹窗内容宽，弹窗会被撑开')


if __name__ == '__main__':
    unittest.main()
