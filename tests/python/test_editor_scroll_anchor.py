#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''DocumentView 宽度变化时的编辑器滚动锚点（无界面 AST 测试）。

侧栏开合会让编辑区宽度逐帧变化；GtkTextView 自带的锚点是「首个可见逻辑
行 + 段内像素偏移」，自动换行重排后可能逐次累积漂移。真正的分配钩子是
_EditorBoxLayout.do_allocate——Gtk.Box 有 layout manager，GTK4 会跳过
widget 的 do_size_allocate vfunc（docs/dev/gtk-pitfalls.md 3.3）。

这里用假 widget 验证：分配前捕获「顶部字符 + 显示行内偏移」、分配后按同一
字符恢复、跨帧与跨次复用，以及用户滚动后丢弃锚点（分配/校验期间 GTK 自己
的 value-changed 不能被误判为用户滚动）。分配钩子里的恢复早于 GtkTextView
的换行布局校验，所以还要验证一次校验后的收尾对齐。
'''

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]
VIEW = 'setzer/document/document_viewgtk.py'

VIEW_METHODS = [
    '_before_editor_allocate',
    '_after_editor_allocate',
    '_schedule_scroll_anchor_settle',
    '_settle_scroll_anchor',
    '_on_editor_scroll_changed',
    '_capture_scroll_anchor',
    '_restore_scroll_anchor',
    '_clear_scroll_anchor',
]


class FakeRect:
    def __init__(self, y):
        self.y = y


class FakeIter:
    def __init__(self, offset):
        self.offset = offset

    def get_offset(self):
        return self.offset


class FakeBuffer:
    def __init__(self, char_count=100):
        self.char_count = char_count
        self.requested_offsets = []

    def get_char_count(self):
        return self.char_count

    def get_iter_at_offset(self, offset):
        self.requested_offsets.append(offset)
        return FakeIter(offset)


class FakeAdjustment:
    def __init__(self, value=0.0, lower=0.0, upper=1000.0, page_size=600.0):
        self.value = value
        self.lower = lower
        self.upper = upper
        self.page_size = page_size
        self.writes = []
        # set_value 之后被外部（模拟 GTK 校验）改写成的值。
        self.after_set = []

    def get_value(self):
        return self.value

    def get_lower(self):
        return self.lower

    def get_upper(self):
        return self.upper

    def get_page_size(self):
        return self.page_size

    def set_value(self, value):
        self.writes.append(value)
        if self.after_set:
            value = self.after_set.pop(0)
        self.value = value


class FakeSourceView:
    '''按 rect_ys 脚本返回几何；分配时切到 next_width 模拟子项重排。'''

    def __init__(self):
        self.width = 800
        self.height = 600
        self.next_width = 800
        self.rect_ys = []
        self.location_requests = []

    def get_allocated_width(self):
        return self.width

    def get_allocated_height(self):
        return self.height

    def get_iter_at_location(self, x, y):
        self.location_requests.append((x, y))
        return (True, FakeIter(7))

    def get_iter_location(self, text_iter):
        return FakeRect(self.rect_ys.pop(0))

    def apply_width(self, width):
        self.width = width


class FakeBoxLayout:
    '''Gtk.BoxLayout 桩：分配子项时把 source_view 切到脚本宽度。'''

    def do_allocate(self, widget, width, height, baseline):
        widget.source_view.apply_width(widget.source_view.next_width)


def make_view():
    source = ROOT / VIEW
    tree = ast.parse(source.read_text(encoding='utf-8'))
    view_node = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == 'DocumentView')
    view_methods = [node for node in view_node.body
                    if isinstance(node, ast.FunctionDef) and node.name in VIEW_METHODS]
    layout_node = next(node for node in tree.body
                       if isinstance(node, ast.ClassDef) and node.name == '_EditorBoxLayout')

    idles = []

    def idle_add(callback):
        idles.append(callback)
        return len(idles)

    namespace = {'Gtk': SimpleNamespace(BoxLayout=FakeBoxLayout),
                 'GLib': SimpleNamespace(idle_add=idle_add)}
    exec(compile(ast.Module(body=view_methods, type_ignores=[]), str(source), 'exec'),
         namespace)
    exec(compile(ast.Module(body=[layout_node], type_ignores=[]), str(source), 'exec'),
         namespace)

    view = type('DocumentView', (),
                {node.name: namespace[node.name] for node in view_methods})()
    view._scroll_anchor = None
    view._source_width_before = 0
    view._anchor_candidate = None
    view._allocation_last_width = None
    view._anchor_settle_id = None
    view._in_size_allocate = False
    view.idles = idles
    view.source_view = FakeSourceView()
    view.source_buffer = FakeBuffer()
    view.adjustment = FakeAdjustment()
    view.scrolled_window = SimpleNamespace(
        get_vadjustment=lambda: view.adjustment)
    view.layout = namespace['_EditorBoxLayout']()
    return view


def run_idles(view):
    pending = view.idles[:]
    view.idles.clear()
    for callback in pending:
        callback()


def allocate(view, doc_width, source_width, height=600):
    view.source_view.next_width = source_width
    view.layout.do_allocate(view, doc_width, height, -1)


def track(view):
    calls = SimpleNamespace(captures=[], restores=[], settles=[], clears=[])

    def capture():
        calls.captures.append(None)
        return (7, 4)

    view._capture_scroll_anchor = capture
    view._restore_scroll_anchor = lambda anchor: calls.restores.append(anchor)

    real_clear = view._clear_scroll_anchor

    def clear():
        calls.clears.append(True)
        real_clear()

    view._clear_scroll_anchor = clear

    real_schedule = view._schedule_scroll_anchor_settle

    def schedule():
        before = len(view.idles)
        real_schedule()
        if len(view.idles) > before:
            calls.settles.append(True)

    view._schedule_scroll_anchor_settle = schedule
    return calls


class TestCaptureAndRestore(unittest.TestCase):
    def test_capture_uses_visible_top_in_buffer_coords(self):
        view = make_view()
        view.adjustment.value = 140.0
        view.source_view.rect_ys = [100]
        self.assertEqual(view._capture_scroll_anchor(), (7, 40.0))
        # x=0 取行首字符，y 直接是调整值（缓冲坐标）。
        self.assertEqual(view.source_view.location_requests, [(0, 140.0)])

    def test_restore_keeps_character_at_same_clip(self):
        view = make_view()
        view.adjustment.value = 140.0
        view.source_view.rect_ys = [120]
        view._restore_scroll_anchor((7, 40.0))
        self.assertEqual(view.adjustment.value, 160.0)
        self.assertEqual(view.source_buffer.requested_offsets, [7])

    def test_restore_clamps_to_scroll_range(self):
        view = make_view()
        view.adjustment.upper = 650.0
        view.adjustment.page_size = 600.0
        view.source_view.rect_ys = [120]
        view._restore_scroll_anchor((7, 40.0))
        self.assertEqual(view.adjustment.value, 50.0)

    def test_restore_clamps_stale_offset_into_empty_buffer(self):
        view = make_view()
        view.source_buffer.char_count = 0
        view.source_view.rect_ys = [0]
        view._restore_scroll_anchor((999, 0))
        self.assertEqual(view.source_buffer.requested_offsets, [0])

    def test_restore_skips_identical_value(self):
        view = make_view()
        view.adjustment.value = 160.0
        view.source_view.rect_ys = [120]
        view._restore_scroll_anchor((7, 40.0))
        self.assertEqual(view.adjustment.writes, [])

    def test_restore_retries_after_pending_validation_moves_value(self):
        # set_value 会触发 TextView 屏上校验；若校验改了行高、GTK 又按自己
        # 的锚点挪了值，就用校验后的几何重算一次，而不是把位置留在错处。
        view = make_view()
        view.adjustment.after_set = [130.0]
        view.source_view.rect_ys = [120, 150]
        view.adjustment.value = 0.0
        view._restore_scroll_anchor((7, 40.0))
        self.assertEqual(view.adjustment.writes, [160.0, 190.0])
        self.assertEqual(view.adjustment.value, 190.0)


class TestLayoutManagerHook(unittest.TestCase):
    def test_document_view_installs_the_editor_layout_manager(self):
        # Gtk.Box 自带 layout manager，不显式替换的话 do_size_allocate vfunc
        # 永远不执行，锚点会再次变成死代码（docs/dev/gtk-pitfalls.md 3.3）。
        text = (ROOT / VIEW).read_text(encoding='utf-8')
        self.assertIn('self.set_layout_manager(_EditorBoxLayout())', text)

    def test_anchor_is_reused_across_animation_frames(self):
        view = make_view()
        calls = track(view)
        allocate(view, 700, 800)
        allocate(view, 680, 760)
        allocate(view, 660, 740)
        # 只抓一次锚点，之后每帧用同一个字符重新对齐。
        self.assertEqual(len(calls.captures), 1)
        self.assertEqual(calls.restores, [(7, 4), (7, 4)])
        # 校验后的收尾只安排一次，逐帧重复分配不再叠加。
        self.assertEqual(len(calls.settles), 1)
        self.assertEqual(len(view.idles), 1)
        run_idles(view)
        self.assertEqual(calls.restores, [(7, 4), (7, 4), (7, 4)])
        self.assertEqual(calls.clears, [])
        self.assertEqual(view._scroll_anchor, (7, 4))

    def test_returning_to_base_width_keeps_anchor_for_next_toggle(self):
        view = make_view()
        calls = track(view)
        allocate(view, 700, 800)
        allocate(view, 680, 760)
        allocate(view, 700, 800)
        self.assertEqual(calls.restores, [(7, 4), (7, 4)])
        # 同步恢复时布局尚未校验，不在这一帧释放锚点。
        self.assertEqual(calls.clears, [])
        self.assertEqual(view._scroll_anchor, (7, 4))
        run_idles(view)
        self.assertEqual(calls.restores, [(7, 4), (7, 4), (7, 4)])
        # 锚点留到下一次开合继续复用：每次开关都回到同一个字符，
        # 校验带来的微小漂移不会逐次累积。用户滚动才会丢弃。
        self.assertEqual(calls.clears, [])
        self.assertEqual(view._scroll_anchor, (7, 4))

    def test_unchanged_width_does_not_touch_anchor(self):
        view = make_view()
        calls = track(view)
        allocate(view, 700, 800)
        allocate(view, 700, 800)
        self.assertEqual(calls.captures, [])
        self.assertEqual(calls.restores, [])
        self.assertEqual(calls.clears, [])

    def test_new_sequence_after_scroll_captures_fresh_anchor(self):
        view = make_view()
        calls = track(view)
        allocate(view, 700, 800)
        allocate(view, 680, 760)
        # 用户滚动后锚点被丢弃（清掉 track 的桩，直接改字段模拟）。
        view._clear_scroll_anchor = lambda: None
        view._scroll_anchor = None
        allocate(view, 640, 720)
        self.assertEqual(len(calls.captures), 2)

    def test_in_size_allocate_flag_only_covers_allocation(self):
        view = make_view()
        self.assertFalse(view._in_size_allocate)
        view.source_view.next_width = 760
        view.layout.do_allocate(view, 680, 600, -1)
        self.assertFalse(view._in_size_allocate)


class TestSettleAfterValidation(unittest.TestCase):
    '''分配钩子里的恢复早于 GtkTextView 的换行布局校验，校验后需要再对齐一次。'''

    def test_settle_runs_through_default_priority_idle(self):
        # GTK 的 incremental_validate 在 HIGH_IDLE 优先级再跑 update_adjustments；
        # 收尾必须用默认（更低）优先级空闲，才能拿到校验后的几何。
        text = (ROOT / VIEW).read_text(encoding='utf-8')
        self.assertIn('GLib.idle_add(self._settle_scroll_anchor)', text)

    def test_settle_reapplies_after_validation(self):
        view = make_view()
        view._scroll_anchor = (7, 4)
        view.source_view.width = 800
        view.source_view.rect_ys = [120]
        view.adjustment.value = 140.0
        view._settle_scroll_anchor()
        self.assertEqual(view.adjustment.value, 124.0)
        self.assertEqual(view._scroll_anchor, (7, 4))

    def test_settle_without_anchor_does_nothing(self):
        view = make_view()
        view._settle_scroll_anchor()
        self.assertEqual(view.adjustment.writes, [])

    def test_settle_masks_its_own_adjustment_change(self):
        # 收尾里的 set_value 会触发 value-changed；那一帧不能把锚点当成
        # 用户滚动丢掉，否则紧接着的下一帧就失去了对齐基准。
        view = make_view()
        view._scroll_anchor = (7, 4)
        view.source_view.width = 760
        view.source_view.rect_ys = [120]
        seen = []
        real_restore = view._restore_scroll_anchor

        def restore(anchor):
            self.assertTrue(view._in_size_allocate)
            view._on_editor_scroll_changed(view.adjustment)
            seen.append(view._scroll_anchor)
            real_restore(anchor)

        view._restore_scroll_anchor = restore
        view._settle_scroll_anchor()
        self.assertEqual(seen, [(7, 4)])
        self.assertFalse(view._in_size_allocate)

    def test_value_changed_while_settle_pending_keeps_anchor(self):
        # GTK 的换行校验在分配后、收尾空闲前改调整值；那不是用户滚动。
        view = make_view()
        track(view)
        allocate(view, 700, 800)
        allocate(view, 680, 760)
        self.assertEqual(len(view.idles), 1)
        view._on_editor_scroll_changed(view.adjustment)
        self.assertIsNotNone(view._anchor_settle_id)
        self.assertEqual(view._scroll_anchor, (7, 4))
        self.assertEqual(len(view.idles), 1)

    def test_value_changed_after_settle_clears_anchor(self):
        view = make_view()
        view._scroll_anchor = (7, 4)
        view.source_view.width = 760
        view.source_view.rect_ys = [120]
        view._settle_scroll_anchor()
        self.assertIsNone(view._anchor_settle_id)
        view._on_editor_scroll_changed(view.adjustment)
        self.assertIsNone(view._scroll_anchor)


class TestScrollSignalClearsAnchor(unittest.TestCase):
    def test_value_changed_outside_allocation_drops_anchor(self):
        view = make_view()
        view._scroll_anchor = (7, 4)
        view._on_editor_scroll_changed(view.adjustment)
        self.assertIsNone(view._scroll_anchor)

    def test_value_changed_during_allocation_keeps_anchor(self):
        view = make_view()
        view._scroll_anchor = (7, 4)
        view._in_size_allocate = True
        view._on_editor_scroll_changed(view.adjustment)
        self.assertEqual(view._scroll_anchor, (7, 4))


if __name__ == '__main__':
    unittest.main()