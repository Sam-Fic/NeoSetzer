#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''折叠感知定位的接线回归（无界面源码测试）。

背景：折叠由 CodeFolding 给 buffer 打 invisible tag 实现，落在折叠区内的
目标行不可见；GTK 又把隐藏字符塌缩到折叠头行，`scroll_cursor_onscreen` 的
可见性短路据此判定"已在视口内"直接返回——表现为搜索计数在涨、视图不动。
历史上只有构建日志先展开折叠，其余跳转（书签 / 跳行 / 大纲 / TODO / 标签 /
synctex / Typst LSP / AI 批注 / PDF 选区）全部漏掉。

本文件锁住：
1. Document 上的统一定位漏斗存在，且顺序是「展开 → 落光标 → 滚动」
   （place_cursor 会同步触发自动滚动，折叠未解开时那一步用的是塌缩几何）；
2. 所有用户主动跳转的路径都走漏斗，不再有手搓的 place_cursor + scroll 组合；
3. 搜索两个揭示点都先展开，选区模式仍保持「只滚动、不动光标」不变量；
4. Replace All 语义不变（照旧替换折叠内容），但计数发生在改 buffer 之前，
   并且提示只有一个出口；
5. 负向钉桩：构建/反查的 set_synctex_position 不做滚动（见 §7.3 与
   test_preview_build_no_scroll.py）；
6. sticky scroll 侧：folding_state_changed 同步置空可见性缓存与首行记忆，
   展开后紧接着计算的保留高度基于展开后的布局。
'''

from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]
SETZER = ROOT / 'setzer'


def _source(relative_path):
    return (SETZER / relative_path).read_text(encoding='utf-8')


def _load_method(relative_path, class_name, method_name, namespace=None):
    '''取出真实方法体单独执行（不 import GTK 栈，也不构造整个 Actions）。'''
    import ast
    path = SETZER / relative_path
    tree = ast.parse(path.read_text(encoding='utf-8'))
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in class_node.body
                  if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = namespace or {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'),
         namespace)
    return namespace[method_name]


def _block(source, function_name):
    '''从 `def function_name` 截到下一个 `def `（方法体近似）。'''
    start = source.index('def ' + function_name + '(')
    end = source.find('\n    def ', start + 1)
    if end == -1:
        end = len(source)
    return source[start:end]


class TestRevealFunnel(unittest.TestCase):
    '''Document 上的漏斗本身。'''

    def setUp(self):
        self.body = _source('document/document.py')

    def test_funnel_methods_exist(self):
        for name in ('unfold_for_reveal', 'reveal_line', 'reveal_cursor'):
            self.assertIn('def ' + name + '(', self.body)

    def test_reveal_line_unfolds_before_placing_cursor(self):
        block = _block(self.body, 'reveal_line')
        self.assertLess(block.index('unfold_for_reveal('),
                        block.index('self.place_cursor('))
        self.assertLess(block.index('self.place_cursor('),
                        block.index('scroll_cursor_to_center('))
        # 四种滚动模式复用既有方法，漏斗不自己写滚动
        for scroll in ('scroll_cursor_to_center(', 'scroll_cursor_to_top(',
                       'scroll_cursor_with_context(', 'scroll_cursor_onscreen('):
            self.assertIn(scroll, block)

    def test_reveal_cursor_does_not_move_cursor(self):
        block = _block(self.body, 'reveal_cursor')
        self.assertIn('unfold_for_reveal(', block)
        self.assertNotIn('place_cursor(', block)

    def test_unfold_for_reveal_has_fast_path(self):
        block = _block(self.body, 'unfold_for_reveal')
        self.assertIn('has_folded_regions()', block)

    def test_onscreen_short_circuit_excludes_hidden_cursor(self):
        '''折叠区内的光标几何是塌缩的，可见性短路不得据此跳过滚动。'''
        block = _block(self.body, 'scroll_cursor_onscreen')
        self.assertIn('has_tag(', block)
        self.assertIn('not cursor_hidden', block)


class RangeCenteringTest(unittest.TestCase):
    '''整行/整段兜底高亮时要居中整段，而不是只居中起点。'''

    def _method(self, name):
        return _load_method('document/document.py', 'Document', name)

    def test_reveal_cursor_centers_highlighted_range(self):
        events = []

        class FakeIter:
            def __init__(self, offset, line):
                self._offset = offset
                self._line = line

            def get_offset(self):
                return self._offset

            def get_line(self):
                return self._line

        class FakeDocument:
            def __init__(self):
                self.cursor = FakeIter(12, 3)
                self.end = FakeIter(80, 3)
                self.source_buffer = self
                self.view = SimpleNamespace(scrolled_window=SimpleNamespace(
                    get_allocated_height=lambda: 500))

            def get_insert(self):
                return 'insert-mark'

            def get_iter_at_mark(self, mark):
                return self.cursor

            def get_iter_at_offset(self, offset):
                self.offsets = getattr(self, 'offsets', [])
                self.offsets.append(offset)
                return self.end

            def unfold_for_reveal(self, start, end=None):
                events.append(('unfold', start, end))

            def scroll_cursor_to_center(self):
                events.append(('center-cursor',))

            def scroll_cursor_onscreen(self):
                events.append(('onscreen',))

            def scroll_range_to_center(self, start, end):
                events.append(('center-range', start.get_offset(),
                               end.get_offset()))

        doc = FakeDocument()
        self._method('reveal_cursor')(doc, mode='center', end_offset=80)
        self.assertEqual(events, [('unfold', 3, 3),
                                  ('center-range', 12, 80)])

    def test_scroll_range_to_center_uses_whole_range_midpoint(self):
        events = []

        class FakeIter:
            def __init__(self, offset, line=7):
                self._offset = offset
                self.line = line

            def copy(self):
                return FakeIter(self._offset, self.line)

            def backward_char(self):
                self._offset -= 1

            def get_offset(self):
                return self._offset

        class FakeSourceView:
            def get_iter_location(self, text_iter):
                loc = type('Rect', (), {})()
                loc.x = 0
                loc.width = 10
                loc.height = 20
                loc.y = 300 if text_iter.get_offset() < 20 else 700
                return loc

            def get_visible_rect(self):
                return type('Rect', (), {'x': 0, 'y': 100,
                                         'width': 500, 'height': 500})()

        class FakeAdjustment:
            def __init__(self):
                self.value = 100

            def get_lower(self):
                return 0

            def get_upper(self):
                return 2000

            def get_page_size(self):
                return 500

            def set_value(self, value):
                self.value = value
                events.append(('value', value))

        adjustment = FakeAdjustment()
        doc = type('Doc', (), {})()
        doc.source_view = FakeSourceView()
        doc.view = type('View', (), {
            'scrolled_window': type('Scrolled', (), {
                'set_kinetic_scrolling': lambda self, enabled:
                    events.append(('kinetic', enabled)),
                'get_vadjustment': lambda self: adjustment,
            })(),
        })()
        self._method('scroll_range_to_center')(
            doc, FakeIter(10), FakeIter(30))
        # 顶 300，底 720，中心 510；视口高 500 → 顶部目标 510-250 = 260。
        self.assertEqual(events, [('kinetic', False), ('value', 260.0),
                                  ('kinetic', True)])

    def test_scroll_range_to_center_by_mark_uses_midpoint_mark(self):
        events = []

        class FakeIter:
            def __init__(self, offset):
                self._offset = offset

            def get_offset(self):
                return self._offset

            def copy(self):
                return FakeIter(self._offset)

            def backward_char(self):
                self._offset -= 1

        class FakeBuffer:
            def __init__(self):
                self.marks = {}

            def get_mark(self, name):
                return self.marks.get(name)

            def delete_mark(self, mark):
                events.append(('delete-mark', mark))
                self.marks.pop(mark, None)

            def get_iter_at_offset(self, offset):
                events.append(('iter', offset))
                return FakeIter(offset)

            def create_mark(self, name, it, left_gravity):
                events.append(('create-mark', name, it.get_offset()))
                self.marks[name] = 'mark:' + name
                return 'mark:' + name

        class FakeSourceView:
            def get_iter_location(self, text_iter):
                loc = type('Rect', (), {})()
                loc.x = 0
                loc.width = 10
                loc.height = 20
                loc.y = 300 if text_iter.get_offset() < 20 else 700
                return loc

            def get_visible_rect(self):
                return type('Rect', (), {'x': 0, 'y': 100,
                                         'width': 500, 'height': 500})()

            def scroll_to_mark(self, mark, within_margin, use_align,
                               xalign, yalign):
                events.append(('scroll-to-mark', mark, xalign, yalign))

        buffer = FakeBuffer()
        doc = type('Doc', (), {})()
        doc.source_view = FakeSourceView()
        doc.source_buffer = buffer
        doc.view = type('View', (), {
            'scrolled_window': type('Scrolled', (), {
                'set_kinetic_scrolling': lambda self, enabled:
                    events.append(('kinetic', enabled)),
            })(),
        })()
        # 被调方法依赖的文档级助手（真实实现，不复制逻辑）。
        import types
        doc.range_height_exceeds_viewport = types.MethodType(
            self._method('range_height_exceeds_viewport'), doc)
        doc._top_align_margin_px = types.MethodType(
            self._method('_top_align_margin_px'), doc)
        self._method('scroll_range_to_center_by_mark')(
            doc, FakeIter(10), FakeIter(30))
        # 中点 = (10+30)//2 = 20，xalign/y-align 与光标居中一致（0.5）。
        # 区间高度 420 < 视口 500，走居中分支。
        self.assertEqual(events, [
            ('iter', 20),
            ('create-mark', 'range-center-anchor', 20),
            ('kinetic', False),
            ('scroll-to-mark', 'mark:range-center-anchor', 0.5, 0.5),
            ('kinetic', True),
            ('delete-mark', 'mark:range-center-anchor'),
        ])

    def test_scroll_range_to_center_by_mark_tops_when_range_taller_than_viewport(self):
        '''区间达到或超过一屏时不居中：锚点取区间起点，yalign=0 贴视窗顶。'''
        events = []

        class FakeIter:
            def __init__(self, offset):
                self._offset = offset

            def get_offset(self):
                return self._offset

            def copy(self):
                return FakeIter(self._offset)

            def backward_char(self):
                self._offset -= 1

        class FakeBuffer:
            def __init__(self):
                self.marks = {}

            def get_mark(self, name):
                return self.marks.get(name)

            def delete_mark(self, mark):
                events.append(('delete-mark', mark))
                self.marks.pop(mark, None)

            def get_iter_at_offset(self, offset):
                events.append(('iter', offset))
                return FakeIter(offset)

            def create_mark(self, name, it, left_gravity):
                events.append(('create-mark', name, it.get_offset()))
                self.marks[name] = 'mark:' + name
                return 'mark:' + name

        class FakeSourceView:
            def get_iter_location(self, text_iter):
                loc = type('Rect', (), {})()
                loc.x = 0
                loc.width = 10
                loc.height = 20
                # 起点 0，终点 1200：区间高度远超视口 500
                loc.y = 0 if text_iter.get_offset() < 20 else 1200
                return loc

            def get_visible_rect(self):
                return type('Rect', (), {'x': 0, 'y': 100,
                                         'width': 500, 'height': 500})()

            def scroll_to_mark(self, mark, within_margin, use_align,
                               xalign, yalign):
                events.append(('scroll-to-mark', mark, xalign, yalign))

        buffer = FakeBuffer()
        doc = type('Doc', (), {})()
        doc.source_view = FakeSourceView()
        doc.source_buffer = buffer
        doc.view = type('View', (), {
            'scrolled_window': type('Scrolled', (), {
                'set_kinetic_scrolling': lambda self, enabled:
                    events.append(('kinetic', enabled)),
            })(),
        })()
        # 被调方法依赖的文档级助手（真实实现，不复制逻辑）。
        import types
        doc.range_height_exceeds_viewport = types.MethodType(
            self._method('range_height_exceeds_viewport'), doc)
        doc._top_align_margin_px = types.MethodType(
            self._method('_top_align_margin_px'), doc)
        self._method('scroll_range_to_center_by_mark')(
            doc, FakeIter(10), FakeIter(30))
        self.assertEqual(events, [
            ('create-mark', 'range-center-anchor', 10),
            ('kinetic', False),
            ('scroll-to-mark', 'mark:range-center-anchor', 0.5, 0.0),
            ('kinetic', True),
            ('delete-mark', 'mark:range-center-anchor'),
        ])


class TestCodeFoldingPrimitives(unittest.TestCase):
    '''折叠侧原语：区间展开 + 只读计数，旧的单行入口不得残留。'''

    def setUp(self):
        self.body = _source('document/code_folding/code_folding.py')

    def test_range_condition_matches_hidden_line_set(self):
        block = _block(self.body, 'unfold_regions_overlapping')
        self.assertIn("region['starting_line'] < end_line", block)
        self.assertIn("region['ending_line'] >= start_line", block)
        self.assertIn("self.add_change_code('folding_state_changed')", block)

    def test_read_only_helper_present(self):
        self.assertIn('def has_folded_regions(', self.body)
        # 逐命中统计折叠归属的 helper 已删：搜索命中不可能落在隐藏文本里
        self.assertNotIn('count_matches_in_folded_regions', self.body)

    def test_legacy_single_line_entry_is_gone(self):
        self.assertNotIn('unfold_region_containing_line', self.body)
        for path in SETZER.rglob('*.py'):
            self.assertNotIn('unfold_region_containing_line',
                             path.read_text(encoding='utf-8'),
                             '%s 仍在调用旧的单行展开入口' % path)


class TestSearchRevealIsFoldAware(unittest.TestCase):

    def setUp(self):
        self.body = _source('document/search/search.py')

    def test_search_path_does_not_unfold(self):
        '''搜索侧不接展开：命中不可能落在隐藏文本里（GtkSource 按 invisible tag
        跳过），留着只会掩盖 SearchContext 的行为变化。'''
        for name in ('_select_match', '_show_scope_current_match'):
            self.assertNotIn('unfold_for_reveal(', _block(self.body, name))

    def test_scope_match_still_does_not_move_cursor(self):
        block = _block(self.body, '_show_scope_current_match')
        self.assertNotIn('select_range(', block)
        self.assertNotIn('place_cursor(', block)

    def test_counter_states_the_visible_only_scope(self):
        '''有折叠时把口径挂到计数器 tooltip，无折叠时必须清掉。'''
        helper = _block(self.body, '_set_folding_caveat')
        self.assertIn('has_folded_regions()', helper)
        self.assertIn('set_tooltip_text(None)', helper)
        self.assertIn('neither counted nor replaced', helper)
        counter = _block(self.body, 'set_match_counter')
        self.assertIn('_set_folding_caveat(search_bar, error_message is None)', counter)
        self.assertIn('set_tooltip_text(None)',
                      _block(self.body, '_clear_match_counter'))

    def test_replace_all_has_no_folding_branch(self):
        '''Replace All 语义与实现都不变：隐藏内容本来就不在作用域内。'''
        block = _block(self.body, 'on_replace_all_button_click')
        self.assertNotIn('code_folding', block)
        self.assertNotIn('hidden', block)
        self.assertIn('on_confirm=do_replace', block)
        native = _block(self.body, '_replace_all_whole_document')
        self.assertIn('_suppress_scope_capture', native)


class TestJumpCallSitesUseFunnel(unittest.TestCase):

    def test_go_to_line_and_bookmarks(self):
        body = _source('workspace/actions/actions.py')
        for name in ('go_to_line_callback', 'next_bookmark',
                     'previous_bookmark', 'jump_to_definition'):
            block = _block(body, name)
            self.assertIn('reveal_line(', block, name)
            self.assertNotIn('scroll_cursor_to_', block, name)

    def test_sidebar_jumps(self):
        for path, name in (('workspace/sidebar/document_structure_page/structure.py',
                            'on_row_activated'),
                           ('workspace/sidebar/document_structure_page/todos.py',
                            'jump_to_todo'),
                           ('workspace/sidebar/document_structure_page/labels.py',
                            'on_row_activated')):
            block = _block(_source(path), name)
            self.assertIn('reveal_line(', block, path)
            self.assertNotIn('place_cursor(', block, path)

    def test_file_panel_reveals_existing_cursor(self):
        '''文件面板双击是"用户主动跳过去看"：该文档光标可能停在折叠区内，
        裸 scroll_cursor_onscreen 只会滚到塌缩点，必须先展开。'''
        block = _block(_source('workspace/sidebar/document_structure_page/files.py'),
                       'on_row_activated')
        self.assertIn("reveal_cursor(mode='onscreen')", block)
        self.assertNotIn('scroll_cursor_onscreen(', block)

    def test_build_log_uses_funnel(self):
        block = _block(_source('workspace/build_log/build_log_controller.py'),
                       'on_row_activated')
        self.assertIn('reveal_line(line_number, mode=', block)
        self.assertNotIn('code_folding.', block)
        # 命中高亮仍留在调用方
        self.assertIn('highlight_section(', block)

    def test_synctex_reverse_sync_reveals_cursor(self):
        body = _source('workspace/workspace.py')
        block = _block(body, 'jump_to_synctex_position')
        self.assertEqual(block.count('reveal_cursor(mode='), 2,
                         '同文件与跨文件两个分支都要走漏斗')
        self.assertNotIn('scroll_cursor_to_center()', block)

    def test_synctex_position_itself_does_not_scroll(self):
        '''§7.3：构建/反查的落点方法只放光标，滚动归调用方。'''
        block = _block(_source('document/build_system/build_system.py'),
                       'set_synctex_position')
        self.assertNotIn('reveal_', block)
        self.assertNotIn('scroll_cursor_to_center(', block)

    def test_environment_pair_jump_uses_funnel(self):
        self.assertIn('reveal_line(', _source('document/document_controller.py'))

    def test_pdf_selection_expands_before_selecting_mapped_range(self):
        '''PDF 选区映射：先展开、再 select_range（锚点参数顺序不得改动）。'''
        block = _source('workspace/actions/actions.py')
        self.assertLess(block.index('unfold_for_reveal(start.get_line(), end.get_line())'),
                        block.index('buffer.select_range(end, start)'))

    def test_custom_alignment_paths_unfold(self):
        '''自带 scroll_to_iter 对齐的三条路径只补展开，不套漏斗改滚动语义。'''
        for path in ('workspace/sidebar/ai_page/ai_page.py',
                     'typst/lsp/client.py',
                     'typst/lsp/ui.py'):
            self.assertIn('unfold_for_reveal(', _source(path), path)


class TestJumpMethodsExecuted(unittest.TestCase):
    '''真的执行书签 / 跳行的方法体，而不只是读源码。

    书签跳转是用户点名的原始症状（折叠后跳过去看不见），这里用记录型假文档跑
    真实方法体。书签跳转统一按 center 居中显示；F2 快捷键跳转不额外抢焦点，
    这一历史行为保留。'''

    def _load(self, method_name):
        return _load_method('workspace/actions/actions.py', 'Actions', method_name)

    def _document(self, calls, next_line=None, prev_line=None):
        cursor = type('Iter', (), {'get_line': lambda self: 3})()
        buffer = type('Buffer', (), {
            'get_insert': lambda self: 'insert-mark',
            'get_iter_at_mark': lambda self, mark: cursor,
            'get_line_count': lambda self: 100,
            'place_cursor': lambda self, text_iter: calls.append(('raw-place-cursor',)),
        })()
        bookmarks = type('Bookmarks', (), {
            'get_next_bookmark_line': lambda self, line: (
                calls.append(('next-from', line)), next_line)[1],
            'get_previous_bookmark_line': lambda self, line: (
                calls.append(('prev-from', line)), prev_line)[1],
        })()
        document = type('Document', (), {
            'source_buffer': buffer,
            'bookmarks': bookmarks,
            'reveal_line': lambda self, line, offset=0, mode='onscreen',
                           margin_lines=5, grab_focus=False: calls.append(
                               ('reveal_line', line, mode, margin_lines, grab_focus)),
        })()
        return type('Workspace', (), {'get_active_document': lambda self: document})()


class TestBookmarkJumpsExecuted(TestJumpMethodsExecuted):

    def test_next_bookmark_reveals_centered_and_no_focus(self):
        calls = []
        actions = type('Actions', (), {'workspace': self._document(
            calls, next_line=42)})()
        self._load('next_bookmark')(actions)
        self.assertEqual(calls, [('next-from', 3),
                                 ('reveal_line', 42, 'center', 5, False)])

    def test_previous_bookmark_reveals_centered(self):
        calls = []
        actions = type('Actions', (), {'workspace': self._document(
            calls, prev_line=7)})()
        self._load('previous_bookmark')(actions)
        self.assertEqual(calls, [('prev-from', 3),
                                 ('reveal_line', 7, 'center', 5, False)])

    def test_no_bookmark_moves_nothing(self):
        for name in ('next_bookmark', 'previous_bookmark'):
            calls = []
            actions = type('Actions', (), {'workspace': self._document(calls)})()
            self._load(name)(actions)
            self.assertEqual([call for call in calls if call[0] == 'reveal_line'], [])


class TestGoToLineExecuted(TestJumpMethodsExecuted):

    def test_line_number_converted_to_zero_based_center_reveal(self):
        calls = []
        actions = type('Actions', (), {'workspace': self._document(calls)})()
        self._load('go_to_line_callback')(actions, 10)
        self.assertEqual(calls, [('reveal_line', 9, 'center', 5, True)])

    def test_out_of_range_line_does_not_reveal(self):
        calls = []
        actions = type('Actions', (), {'workspace': self._document(calls)})()
        for line in (0, 101):
            self._load('go_to_line_callback')(actions, line)
        self.assertEqual([call for call in calls if call[0] == 'reveal_line'], [])


class TestStickyScrollFoldInvalidation(unittest.TestCase):
    '''sticky scroll 侧：展开折叠后保留高度必须读到展开后的结果。

    这是计划里"开启 sticky scroll 时从侧栏跳转"那条目检项可自动化的部分——
    真正的像素对齐需要人工目检，但交互的错误模式有明确代码契约：如果
    on_folding_state_changed 把缓存置空推迟到 idle 里，reveal_line 之后紧接着
    算出的 reserved-height 就还基于塌缩布局，标题条会盖住目标行。'''

    def _sticky(self, events):
        return type('Sticky', (), {
            '_visibility_cache': [('a', 'b')],
            '_last_first_line': 12,
            '_schedule_refresh': lambda self: events.append('refresh'),
            'on_folding_state_changed': _load_method(
                'document/sticky_scroll/sticky_scroll.py', 'StickyScroll',
                'on_folding_state_changed'),
        })()

    def test_both_caches_cleared_synchronously(self):
        events = []
        sticky = self._sticky(events)
        sticky.on_folding_state_changed('code_folding')
        self.assertIsNone(sticky._visibility_cache)
        self.assertIsNone(sticky._last_first_line)
        # 失效同步完成，只有重绘被推迟到 idle
        self.assertEqual(events, ['refresh'])

    def test_clearing_precedes_scheduling(self):
        '''顺序契约：先置空再通知重绘，否则重绘可能带着旧缓存跑。'''
        block = _block(_source('document/sticky_scroll/sticky_scroll.py'),
                       'on_folding_state_changed')
        self.assertLess(block.index('_visibility_cache = None'),
                        block.index('_schedule_refresh()'))

    def test_connected_to_folding_signal(self):
        body = _source('document/sticky_scroll/sticky_scroll.py')
        self.assertIn("code_folding.connect('folding_state_changed'", body)


if __name__ == '__main__':
    unittest.main()
