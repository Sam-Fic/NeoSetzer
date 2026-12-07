#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''链接目标提示条 TargetBarRevealer 的缓动调度（无界面 AST 测试）。

被测方法从 preview_viewgtk.TargetBarRevealer 里摘出单独 exec（项目既有
约定），避免 import gi 与构造真实控件。契约：
  - 减弱动画打开时直接跳末值，不创建 Adw 动画；
  - 目标未变化时早退，不重启动画；
  - 快速反向时新动画从当前 progress 续播，不从 0/1 重来；
  - 过期动画迟到的 done 不得改写当前状态。
'''

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/document/preview/preview_viewgtk.py'
METHODS = ('set_reveal_child', '_animate_to', '_on_animation_done', '_set_progress')


class FakePrefs:
    def __init__(self, reduced=False):
        self.reduced = reduced

    def is_reduced(self):
        return self.reduced


class FakeAnimation:
    created = []

    def __init__(self, widget, start, end, duration, target):
        self.widget = widget
        self.start = start
        self.end = end
        self.duration = duration
        self.target = target
        self.easing = None
        self.handlers = {}
        self.paused = 0
        self.played = 0

    def set_easing(self, easing):
        self.easing = easing

    def connect(self, signal, callback):
        self.handlers[signal] = callback

    def play(self):
        self.played += 1

    def pause(self):
        self.paused += 1

    def emit_done(self):
        callback = self.handlers.get('done')
        if callback is not None:
            callback(self)


class FakeAdw:
    class Easing:
        EASE_OUT_QUAD = 'ease-out-quad'

    class CallbackAnimationTarget:
        @staticmethod
        def new(callback):
            return callback

    class TimedAnimation:
        @staticmethod
        def new(widget, start, end, duration, target):
            animation = FakeAnimation(widget, start, end, duration, target)
            FakeAnimation.created.append(animation)
            return animation


class Bar:
    _DURATION_MS = 180
    _EASING = FakeAdw.Easing.EASE_OUT_QUAD

    def __init__(self):
        self._progress = 0.0
        self._target = 0.0
        self._animation = None
        self._child = None
        self._progress_handler = None
        self.resize_count = 0

    def queue_resize(self):
        self.resize_count += 1


def load_methods(names, namespace):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)
               and node.name == 'TargetBarRevealer')
    functions = [node for node in cls.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    found = {node.name for node in functions}
    missing = set(names) - found
    assert not missing, 'missing methods in {}: {}'.format(SOURCE, missing)
    module = ast.Module(body=functions, type_ignores=[])
    exec(compile(module, str(SOURCE), 'exec'), namespace)
    return namespace


def make_bar(reduced=False):
    FakeAnimation.created = []
    namespace = {'Adw': FakeAdw, 'animation_prefs': FakePrefs(reduced)}
    load_methods(METHODS, namespace)

    class EasedBar(Bar):
        pass

    for name in METHODS:
        setattr(EasedBar, name, namespace[name])
    return EasedBar()


class TargetBarRevealerTestCase(unittest.TestCase):

    def test_reduced_jumps_to_end_without_animation(self):
        bar = make_bar(reduced=True)
        seen = []
        bar._progress_handler = seen.append
        bar.set_reveal_child(True)
        self.assertEqual((bar._progress, bar._target), (1.0, 1.0))
        self.assertEqual(seen, [1.0])
        self.assertIsNone(bar._animation)
        self.assertEqual(FakeAnimation.created, [])

    def test_repeated_target_does_not_restart(self):
        bar = make_bar()
        bar.set_reveal_child(True)
        bar.set_reveal_child(True)
        self.assertEqual(len(FakeAnimation.created), 1)

    def test_progress_handler_receives_frame_values(self):
        bar = make_bar()
        seen = []
        bar._progress_handler = seen.append
        bar._set_progress(0.25)
        bar._set_progress(0.75)
        self.assertEqual(seen, [0.25, 0.75])

    def test_reverse_starts_from_current_progress(self):
        bar = make_bar()
        bar.set_reveal_child(True)
        first = FakeAnimation.created[-1]
        bar._set_progress(0.4)
        bar.set_reveal_child(False)
        second = FakeAnimation.created[-1]
        self.assertIsNot(second, first)
        self.assertEqual(first.paused, 1)
        self.assertEqual((second.start, second.end), (0.4, 0.0))
        self.assertEqual(second.easing, FakeAdw.Easing.EASE_OUT_QUAD)
        self.assertEqual(second.duration, 180)

    def test_done_lands_on_exact_target(self):
        bar = make_bar()
        bar.set_reveal_child(True)
        animation = FakeAnimation.created[-1]
        bar._set_progress(0.9)
        animation.emit_done()
        self.assertEqual(bar._progress, 1.0)
        self.assertIsNone(bar._animation)

    def test_stale_done_is_ignored(self):
        bar = make_bar()
        bar.set_reveal_child(True)
        animation = FakeAnimation.created[-1]
        bar._set_progress(0.4)
        stale = FakeAnimation(bar, 0.0, 1.0, 150, None)
        bar._on_animation_done(stale)
        self.assertEqual(bar._progress, 0.4)
        self.assertIs(bar._animation, animation)


if __name__ == '__main__':
    unittest.main()