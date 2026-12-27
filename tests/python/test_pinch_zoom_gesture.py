#!/usr/bin/env python3
# coding: utf-8
#
# 触摸板捏合缩放（pinch-to-zoom）的回归门禁。
#
# 历史缺陷：on_zoom_gesture_begin 用 `len(gesture.get_sequences()) < 2`
# 判断"是否双指"，然后直接 return。但触摸板捏合在 GTK 里只登记**一个**
# sequence——Wayland 的 emit_gesture_pinch_event 传
# GDK_SLOT_TO_EVENT_SEQUENCE(...)（单值），X11 的 XI2 分支显式传 NULL
# （源码注释 "FIXME make up sequences"）。GtkGestureZoom 判定识别用的是
# 事件自带的 n_fingers == 2，不是点数。于是该函数对触摸板恒定返回，
# 捏合缩放从未生效，而触摸屏两指才走得通。
#
# 本测试用桩对象复刻 GtkGestureZoom 的契约（一个 sequence + 有效中心点 +
# 递增的 scale delta），断言 begin/update/end 三段都能到达消费方。

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/widgets/scrolling_widget/scrolling_widget.py'


def load_zoom_methods():
    '''把三个手势回调抽出来执行，不 import gi。

    抽出的函数保持原签名（含 self），这里绑定到一个轻量实例上，
    使调用点与生产代码一致：controller.on_zoom_gesture_begin(gesture, n)。
    '''
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'ScrollingWidget')
    names = {'on_zoom_gesture_begin', 'on_zoom_gesture_update', 'on_zoom_gesture_end'}
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return type('ZoomHandlers', (), {node.name: namespace[node.name] for node in methods})


class FakeGesture:
    '''复刻 GtkGestureZoom 在触摸板 pinch 下的行为。

    关键点：get_sequences() 恒返回 1 个元素。旧代码正是在这里被判为
    "不是双指"而丢弃整个手势。
    '''

    def __init__(self, center=(400.0, 300.0), center_ok=True):
        self._center = center
        self._center_ok = center_ok
        self._scale = 1.0

    def get_sequences(self):
        return [object()]

    def get_bounding_box_center(self):
        return (self._center_ok, *self._center)

    def get_scale_delta(self):
        return self._scale

    def set_scale(self, scale):
        self._scale = scale


class FakeController:
    '''收集 add_change_code 的桩控制器（与测试里的 SimpleNamespace 同契约）。'''

    def __init__(self, started=False):
        self.zoom_gesture_started = started
        self.codes = []
        self.animations_cancelled = 0

    def add_change_code(self, name, data=None):
        self.codes.append((name, data))

    def cancel_scroll_animation(self):
        # 缩放会重建布局，进行中的滚动动画目标随之失效，必须中止。
        self.animations_cancelled += 1

    def pinch_phases(self):
        return [data[0] for name, data in self.codes if name == 'pinch_zoom']


class PinchZoomGestureTest(unittest.TestCase):
    '''begin/update/end 三段在手势对象上的行为。'''

    def setUp(self):
        self.handlers = load_zoom_methods()

    def _controller(self, started=False):
        '''被测对象：只提供三个回调需要的两个成员。'''
        return FakeController(started=started)

    def test_begin_fires_with_a_single_sequence(self):
        # 这是缺陷的核心：触摸板只给 1 个 sequence，begin 仍必须发出。
        controller = self._controller()
        gesture = FakeGesture()
        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)

        self.assertTrue(controller.zoom_gesture_started)
        self.assertEqual(controller.pinch_phases(), ['begin'])
        phase, scale, cx, cy = controller.codes[0][1]
        # 消费方在 begin 分支不用 scale（只记基线），给 1.0 是安全值。
        self.assertEqual(scale, 1.0)
        self.assertEqual((cx, cy), (400.0, 300.0))

    def test_full_pinch_produces_begin_update_end(self):
        controller = self._controller()
        gesture = FakeGesture()

        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)
        for scale in (1.1, 1.25, 1.4):
            gesture.set_scale(scale)
            self.handlers.on_zoom_gesture_update(controller, gesture, 1)
        self.handlers.on_zoom_gesture_end(controller, gesture, 1)

        self.assertEqual(controller.pinch_phases(),
                         ['begin', 'update', 'update', 'update', 'end'])
        self.assertFalse(controller.zoom_gesture_started)
        # 每帧的 scale 必须原样透传（消费方靠它算目标缩放级别）。
        self.assertEqual([data[1] for _, data in controller.codes][1:4],
                         [1.1, 1.25, 1.4])

    def test_update_without_begin_is_ignored(self):
        # 手势被拒或中途开始时不应产生孤立的 update。
        controller = self._controller()
        self.handlers.on_zoom_gesture_update(controller, FakeGesture(), 1)
        self.assertEqual(controller.codes, [])

    def test_end_without_begin_is_ignored(self):
        controller = self._controller()
        self.handlers.on_zoom_gesture_end(controller, FakeGesture(), 1)
        self.assertEqual(controller.codes, [])

    def test_begin_is_idempotent(self):
        # 同一次手势里重复的 begin 不应重置基线（消费方会重记基线导致跳变）。
        controller = self._controller()
        gesture = FakeGesture()
        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)
        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)
        self.assertEqual(controller.pinch_phases(), ['begin'])

    def test_begin_requires_a_usable_center(self):
        controller = self._controller()
        self.handlers.on_zoom_gesture_begin(controller, FakeGesture(center_ok=False), 1)
        self.assertEqual(controller.codes, [])
        self.assertFalse(controller.zoom_gesture_started)

    def test_cancel_path_clears_state(self):
        # 'cancel' 与 'end' 连同一个回调：取消后必须能重新开始下一次手势。
        controller = self._controller()
        gesture = FakeGesture()
        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)
        self.handlers.on_zoom_gesture_end(controller, gesture, 1)
        self.assertFalse(controller.zoom_gesture_started)
        self.handlers.on_zoom_gesture_begin(controller, gesture, 1)
        self.assertEqual(controller.pinch_phases(), ['begin', 'end', 'begin'])


class PinchZoomSourceContractTest(unittest.TestCase):
    '''源码层面钉住"不得再用 sequence 数量判断双指"。'''

    def test_no_sequence_count_guard(self):
        # 只看可执行语句：注释里引用这个坏写法是说明性的（记录它为何被删）。
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'ScrollingWidget')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == 'on_zoom_gesture_begin')

        used = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Attribute):
                used.add(node.attr)
            elif isinstance(node, ast.Name):
                used.add(node.id)
        self.assertNotIn('get_sequences', used,
                         'do not gate the pinch gesture on sequence count: '
                         'touchpad pinch only registers one sequence')
        self.assertNotIn('sequences', used)


if __name__ == '__main__':
    unittest.main()
