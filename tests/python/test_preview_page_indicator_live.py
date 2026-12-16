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

'''回归：PDF 预览工具栏的页码指示器必须跟着滚动实时变化。

现场：滚动 PDF 时页码数字纹丝不动，只有滚动完全停下来 150ms 后才跳到
最终页码——观感上像页码指示器坏了。

根因在 PreviewPanelPresenter.update_label_debounced：它是纯 debounce——
每次 position_changed（滚动每帧一次）都 source_remove 掉挂起的定时器再
重排一个 150ms 的。滚动期间定时器一直被重排，一次都不会触发；只有停止
滚动 150ms 后才刷新一次。

修法是改成节流：最短间隔内最多刷新一次，滚动过程中页码跟着走，停下后
补一次尾刷新。这里把方法体经 AST 提取 exec，注入假 GLib 时钟，不依赖
GTK 显示。
'''

import ast
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PRESENTER = (ROOT / 'setzer' / 'workspace' / 'preview_panel'
             / 'preview_panel_presenter.py')

_METHODS = ('update_label_throttled', '_do_update_label')


def _load_methods():
    '''把 presenter 的节流相关方法 exec 到隔离 namespace。'''
    tree = ast.parse(PRESENTER.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'PreviewPanelPresenter')
    functions = [node for node in cls.body
                 if isinstance(node, ast.FunctionDef) and node.name in _METHODS]
    namespace = {}
    exec(compile(ast.Module(body=functions, type_ignores=[]),
                 str(PRESENTER), 'exec'), namespace)
    return namespace


class _FakeGLib:
    '''可手动推进的单调时钟 + 定时器池。'''

    def __init__(self):
        self.now_ms = 0
        self.sources = {}
        self.removed = []
        self._next_id = 1

    def get_monotonic_time(self):
        return self.now_ms * 1000

    def timeout_add(self, delay_ms, callback):
        source_id = self._next_id
        self._next_id += 1
        self.sources[source_id] = {'delay': delay_ms, 'callback': callback}
        return source_id

    def source_remove(self, source_id):
        self.removed.append(source_id)
        self.sources.pop(source_id, None)

    def advance(self, ms):
        '''推进时钟并触发到期的一次性定时器。'''
        self.now_ms += ms
        for source_id in list(self.sources):
            source = self.sources.get(source_id)
            if source is None:
                continue
            source['delay'] -= ms
            if source['delay'] <= 0:
                self.sources.pop(source_id, None)
                source['callback']()


class _FakePresenter:
    '''只保留节流所需的最小状态。'''

    def __init__(self, glib, namespace):
        self._label_update_timeout_id = None
        self._label_update_interval_ms = 100
        self._label_update_last_ms = None
        self.updates = 0
        self.update_label_throttled = types.MethodType(
            namespace['update_label_throttled'], self)
        self._do_update_label = types.MethodType(
            namespace['_do_update_label'], self)

    def update_label(self):
        self.updates += 1


class PageIndicatorFollowsScrollTest(unittest.TestCase):

    def setUp(self):
        self.namespace = _load_methods()
        self.glib = _FakeGLib()
        self.namespace['GLib'] = self.glib
        self.presenter = _FakePresenter(self.glib, self.namespace)

    def test_first_scroll_event_updates_immediately(self):
        # 旧实现要等 150ms 静默期才刷新；新实现首次事件就刷新。
        self.presenter.update_label_throttled()

        self.assertEqual(self.presenter.updates, 1)

    def test_pending_timer_is_never_rescheduled(self):
        # 旧 debounce 的病根：每次事件都 source_remove + 重排定时器。
        for _ in range(10):
            self.glib.advance(10)
            self.presenter.update_label_throttled()

        self.assertEqual(self.glib.removed, [],
                         '节流不应撤销挂起的定时器（那正是 debounce 的行为）')
        self.assertLessEqual(len(self.glib.sources), 1,
                             '同一时刻最多挂一个待刷新定时器')

    def test_label_updates_repeatedly_while_scrolling(self):
        # 持续滚动 1 秒（每 16ms 一帧）：页码必须一路跟着刷新，
        # 而不是全程不动、等停下才更新。
        for _ in range(62):
            self.glib.advance(16)
            self.presenter.update_label_throttled()

        self.assertGreaterEqual(
            self.presenter.updates, 5,
            '滚动过程中应持续刷新页码，实际只刷新了 '
            f'{self.presenter.updates} 次')

    def test_trailing_update_lands_final_page_after_scroll_stops(self):
        # 滚动停下后仍要补一次刷新，落到最终页码。
        # 第一次事件立即刷新；紧接着的第二帧落在节流窗口内被跳过，
        # 必须留一个尾刷新定时器，停止滚动后它把页码补到最终位置。
        self.presenter.update_label_throttled()
        self.glib.advance(16)
        self.presenter.update_label_throttled()
        updates_before_stop = self.presenter.updates
        self.assertEqual(updates_before_stop, 1,
                         '节流窗口内的第二帧不应立刻刷新')
        self.assertEqual(len(self.glib.sources), 1,
                         '被跳过的帧应排一个尾刷新')

        self.glib.advance(200)

        self.assertGreater(self.presenter.updates, updates_before_stop,
                           '停止滚动后应补一次尾刷新')
        self.assertEqual(self.glib.sources, {},
                         '尾刷新后不应残留挂起定时器')

    def test_single_scroll_event_needs_no_trailing_timer(self):
        # 只有一个滚动事件时已经当场刷新过，标签就是最终页码，
        # 不必再排尾刷新（否则会多刷一次）。
        self.presenter.update_label_throttled()

        self.assertEqual(self.presenter.updates, 1)
        self.assertEqual(self.glib.sources, {})

    def test_no_timer_left_pending_when_updates_are_frequent(self):
        # 每次事件间隔都大于节流间隔：直接刷新，不排定时器。
        for _ in range(5):
            self.glib.advance(500)
            self.presenter.update_label_throttled()

        self.assertEqual(self.presenter.updates, 5)
        self.assertEqual(self.glib.sources, {})


if __name__ == '__main__':
    unittest.main()
