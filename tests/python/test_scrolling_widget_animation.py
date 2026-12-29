#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''源码→PDF 跳转的平滑滚动动画（ScrollingWidget.scroll_to_position_animated）。

方法体经 AST 提取 exec，注入 time / animation_prefs 桩，不依赖 GTK 显示。
'''

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer' / 'widgets' / 'scrolling_widget' / 'scrolling_widget.py'

METHODS = ('scroll_to_position_animated', 'cancel_scroll_animation',
           '_scroll_anim_tick', '_scroll_anim_watchdog', 'scroll_to_position')


class FakeTime:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeGLib:
    '''记录 timeout 的登记与移除（看门狗用）。'''

    def __init__(self):
        self.timeouts = {}
        self.removed = []
        self._next_id = 1

    def timeout_add(self, interval, callback):
        handler_id = self._next_id
        self._next_id += 1
        self.timeouts[handler_id] = (interval, callback)
        return handler_id

    def source_remove(self, handler_id):
        self.removed.append(handler_id)
        self.timeouts.pop(handler_id, None)


class FakeAnimationPrefs:
    def __init__(self, reduced=False):
        self.reduced = reduced

    def is_reduced(self):
        return self.reduced


class FakeAdjustment:
    def __init__(self, value=0.0, page_size=800.0):
        self.value = value
        self.page_size = page_size

    def get_value(self):
        return self.value

    def set_value(self, value):
        self.value = value

    def get_page_size(self):
        # 视口高度：动画按它算单帧位移上限。
        return self.page_size


class FakeContent:
    '''记录 tick callback 的登记与移除。'''

    def __init__(self):
        self.callbacks = []
        self.removed = []

    def add_tick_callback(self, callback):
        self.callbacks.append(callback)
        return len(self.callbacks)

    def remove_tick_callback(self, handler_id):
        self.removed.append(handler_id)


class FakeWidget:
    '''被测对象：只提供动画路径真正用到的成员。'''

    def __init__(self, x=0.0, y=0.0):
        self.adjustment_x = FakeAdjustment(x)
        self.adjustment_y = FakeAdjustment(y)
        self.content = FakeContent()
        self.scroll_policy = None
        self._scroll_anim = None
        self._scroll_anim_id = None
        self._scroll_anim_watchdog_id = None
        self.deceleration_cancelled = False

    def cancel_deceleration(self):
        self.deceleration_cancelled = True

    def scroll_now(self, position):
        self.adjustment_x.set_value(position[0])
        self.adjustment_y.set_value(position[1])


def load_methods(namespace):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'ScrollingWidget')
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name in METHODS]
    ns = dict(namespace)
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(SOURCE), 'exec'), ns)
    return {node.name: ns[node.name] for node in methods}


class ScrollAnimationTest(unittest.TestCase):

    def setUp(self):
        self.time = FakeTime()
        self.prefs = FakeAnimationPrefs()
        self.glib = FakeGLib()
        self.methods = load_methods({'time': self.time,
                                      'animation_prefs': self.prefs,
                                      'GLib': self.glib})

    def _widget(self, x=0.0, y=0.0):
        widget = FakeWidget(x, y)
        for name, method in self.methods.items():
            setattr(widget, name, method.__get__(widget))
        return widget

    def test_nearby_target_jumps_without_animation(self):
        '''目标已在原地：不启动动画，直接落位。'''
        widget = self._widget(100.0, 200.0)
        widget.scroll_to_position_animated([100.0, 200.5])
        self.assertEqual(widget.content.callbacks, [])
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 200.5)

    def test_reduced_motion_jumps_without_animation(self):
        '''「减弱动画」开启：直接落位，不播放滚动动画。'''
        self.prefs.reduced = True
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 3000.0])
        self.assertEqual(widget.content.callbacks, [])
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 3000.0)

    def test_animation_moves_towards_target_and_lands_exactly(self):
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        self.assertEqual(len(widget.content.callbacks), 1)
        # 惯性减速必须让位：两者都写 adjustment 会互相拉扯。
        self.assertTrue(widget.deceleration_cancelled)
        anim = widget._scroll_anim
        self.assertIsNotNone(anim)
        self.assertAlmostEqual(anim['start'][1], 0.0)
        self.assertAlmostEqual(anim['target'][1], 1000.0)
        self.assertLess(anim['duration'], 0.31)
        # 途中：位置在起点与终点之间，且尚未到终点。
        self.time.advance(anim['duration'] / 2)
        self.assertTrue(widget._scroll_anim_tick(widget.content, None))
        mid = widget.adjustment_y.get_value()
        self.assertGreater(mid, 0.0)
        self.assertLess(mid, 1000.0)

    def test_each_frame_step_is_bounded(self):
        '''单帧位移有上限：不超过曲线理论峰值，不会一帧跨过大半屏。'''
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 6000.0])
        anim = widget._scroll_anim
        # ease-out 的峰值速度 = 3 × 距离 / 时长；时长被上限截断时以实际值为准。
        theoretical_peak = 3.0 * 6000.0 / (anim['duration'] * 60.0)
        previous = 0.0
        steps = []
        for _ in range(200):
            self.time.advance(anim['duration'] / 60)
            if not widget._scroll_anim_tick(widget.content, None):
                break
            current = widget.adjustment_y.get_value()
            steps.append(current - previous)
            previous = current
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 6000.0)
        self.assertLessEqual(max(steps), theoretical_peak * 1.05)
        # 位移单调向前：没有来回抖动。
        self.assertTrue(all(step >= -0.01 for step in steps))

    def test_duration_stays_brisk(self):
        '''时长夹在 0.14s~0.45s：跳转要利索，别拖成慢动作。'''
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 800.0])
        self.assertLessEqual(widget._scroll_anim['duration'], 0.2)
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 60000.0])
        self.assertLessEqual(widget._scroll_anim['duration'], 0.45)
        self.assertGreaterEqual(widget._scroll_anim['duration'], 0.14)

    def test_motion_decelerates_instead_of_constant_speed(self):
        '''曲线是 ease-out：起步快、收尾慢，不该是中段恒速的直线滑轨。'''
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 3000.0])
        anim = widget._scroll_anim
        steps = []
        previous = 0.0
        for _ in range(200):
            self.time.advance(anim['duration'] / 60)
            if not widget._scroll_anim_tick(widget.content, None):
                break
            current = widget.adjustment_y.get_value()
            steps.append(current - previous)
            previous = current
        steps = [s for s in steps if s > 0.01]
        self.assertGreater(len(steps), 4)
        # 前段明显快于后段：减速收尾，而不是匀速。
        head = sum(steps[:max(1, len(steps) // 3)]) / max(1, len(steps) // 3)
        tail = sum(steps[-max(1, len(steps) // 3):]) / max(1, len(steps) // 3)
        self.assertGreater(head, tail * 1.5)

    def test_animation_lands_exactly_on_target(self):
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        anim = widget._scroll_anim
        for _ in range(200):
            self.time.advance(anim['duration'] / 30)
            if not widget._scroll_anim_tick(widget.content, None):
                break
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 1000.0)
        self.assertIsNone(widget._scroll_anim)
        self.assertIsNone(widget._scroll_anim_id)

    def test_new_animation_replaces_the_running_one(self):
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        first_id = widget._scroll_anim_id
        widget.scroll_to_position_animated([0.0, 200.0])
        self.assertIn(first_id, widget.content.removed)
        self.assertAlmostEqual(widget._scroll_anim['target'][1], 200.0)

    def test_watchdog_lands_on_target_when_frames_never_arrive(self):
        '''帧回调没跑起来时，看门狗兜底直接落到目标，不把用户留在半路。'''
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        self.assertEqual(len(self.glib.timeouts), 1)
        _interval, callback = next(iter(self.glib.timeouts.values()))
        self.assertFalse(callback())
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 1000.0)
        self.assertIsNone(widget._scroll_anim)

    def test_watchdog_is_removed_when_animation_finishes(self):
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        watchdog_id = widget._scroll_anim_watchdog_id
        self.assertIsNotNone(watchdog_id)
        anim = widget._scroll_anim
        for _ in range(200):
            self.time.advance(anim['duration'] / 30)
            if not widget._scroll_anim_tick(widget.content, None):
                break
        self.assertIn(watchdog_id, self.glib.removed)
        self.assertIsNone(widget._scroll_anim_watchdog_id)

    def test_instant_scroll_cancels_running_animation(self):
        '''瞬时定位必须中止动画，否则两套位移同时生效。'''
        widget = self._widget(0.0, 0.0)
        widget.scroll_to_position_animated([0.0, 1000.0])
        widget.scroll_to_position([0.0, 50.0])
        self.assertIsNone(widget._scroll_anim)
        self.assertAlmostEqual(widget.adjustment_y.get_value(), 50.0)


if __name__ == '__main__':
    unittest.main()
