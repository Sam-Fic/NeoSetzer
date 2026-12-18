#!/usr/bin/env python3
# coding: utf-8
#
# 增量编译的改动高亮：脏行记录、视口判断、并发与关闭守卫。
#
# 手感上的两条硬约束：
#   - 每半秒就会走一次，绝不能无条件跳页（那等于每次停顿都把用户视野拽走）；
#     但改动全在视口外时必须跳，否则高亮画在看不见的地方等于没反馈。
#   - 程序化读盘（会话恢复 / 外部重载）与撤销/重做不是"用户刚改的地方"，
#     记进脏行就会在打开文档或按一次 Ctrl+Z 时闪出无关的荧光。

import ast
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load_method(relative_path, class_name, method_name, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


class Iter:
    def __init__(self, line):
        self._line = line

    def get_line(self):
        return self._line


class FakeDocument:
    def __init__(self):
        self._dirty_line_ranges = []
        self._is_shutdown = False
        self._loading_from_disk = False
        self._in_undo = False
        self.MAX_DIRTY_LINE_RANGES = 32
        self.recorded = []
        # _mark_dirty_lines 现在会把键入广播给 Diff 的归属账本
        # （'diff_typed_lines'）。高亮侧不关心，但桩必须接得住这条通知。
        self.broadcasts = []

    def add_change_code(self, code, parameter=None):
        self.broadcasts.append((code, parameter))


class DirtyLinesTest(unittest.TestCase):

    def setUp(self):
        ns = {}
        self.mark = load_method('setzer/document/document.py', 'Document',
                                '_mark_dirty_lines', ns)
        self.take = load_method('setzer/document/document.py', 'Document',
                                'take_dirty_line_ranges', ns)
        self.records = load_method('setzer/document/document.py', 'Document',
                                   '_records_user_edits', ns)

    def test_adjacent_ranges_merge(self):
        doc = FakeDocument()
        for start, end in ((10, 10), (11, 11), (12, 12)):
            self.mark(doc, start, end)
        self.assertEqual(doc._dirty_line_ranges, [(10, 12)])

    def test_distant_ranges_stay_separate(self):
        doc = FakeDocument()
        self.mark(doc, 5, 6)
        self.mark(doc, 200, 201)
        self.assertEqual(doc._dirty_line_ranges, [(5, 6), (200, 201)])

    def test_reversed_arguments_are_normalized(self):
        doc = FakeDocument()
        self.mark(doc, 9, 3)
        self.assertEqual(doc._dirty_line_ranges, [(3, 9)])

    def test_count_is_capped_keeping_the_most_recent(self):
        doc = FakeDocument()
        for i in range(200):
            self.mark(doc, i * 100, i * 100)
        self.assertLessEqual(len(doc._dirty_line_ranges), doc.MAX_DIRTY_LINE_RANGES)
        self.assertEqual(doc._dirty_line_ranges[-1], (19900, 19900))

    def test_take_clears(self):
        doc = FakeDocument()
        self.mark(doc, 1, 2)
        self.assertEqual(self.take(doc), [(1, 2)])
        self.assertEqual(self.take(doc), [])

    def test_programmatic_and_undo_changes_are_not_recorded(self):
        doc = FakeDocument()
        self.assertTrue(self.records(doc))
        for flag in ('_loading_from_disk', '_in_undo', '_is_shutdown'):
            setattr(doc, flag, True)
            self.assertFalse(self.records(doc), flag)
            setattr(doc, flag, False)


class FlashViewportTest(unittest.TestCase):
    '''flash_changed_rectangles 只闪高亮，任何情况都不移动视野。'''

    def setUp(self):
        ns = {'GLib': mock.Mock(get_monotonic_time=lambda: 0)}
        self.flash = load_method('setzer/document/preview/preview.py', 'Preview',
                                 'flash_changed_rectangles', ns)
        self.show = load_method('setzer/document/preview/preview.py', 'Preview',
                                'show_synctex_rectangles', ns)
        self.scroll = load_method('setzer/document/preview/preview.py', 'Preview',
                                  '_scroll_to_rectangle', ns)

    def preview(self):
        preview = mock.Mock()
        preview.layout = mock.Mock()
        preview.show_synctex_rectangles = mock.Mock()
        preview._scroll_to_rectangle = mock.Mock(return_value=True)
        return preview

    def test_never_scrolls_when_a_changed_page_is_visible(self):
        preview = self.preview()
        self.flash(preview, [{'page': 14, 'h': 1, 'v': 2, 'width': 3, 'height': 4}])
        preview.show_synctex_rectangles.assert_called_once()
        preview._scroll_to_rectangle.assert_not_called()

    def test_never_scrolls_even_when_changes_are_offscreen(self):
        '''改动在视口外也只闪高亮：持续输入时自动滚走视野是最烦的打断。'''
        preview = self.preview()
        self.flash(preview, [{'page': 44, 'h': 1, 'v': 2, 'width': 3, 'height': 4}])
        preview.show_synctex_rectangles.assert_called_once()
        preview._scroll_to_rectangle.assert_not_called()

    def test_diff_view_never_flashes_formal_pdf_rectangles(self):
        preview = self.preview()
        preview.showing_diff_pdf = True
        self.assertFalse(self.flash(preview, [{'page': 14, 'h': 1, 'v': 2,
                                               'width': 3, 'height': 4}]))
        preview.show_synctex_rectangles.assert_not_called()

    def test_returns_false_without_rectangles_or_layout(self):
        preview = self.preview()
        self.assertFalse(self.flash(preview, []))
        preview.layout = None
        self.assertFalse(self.flash(preview, [{'page': 3}]))

    def test_out_of_range_page_does_not_scroll(self):
        '''get_page_top 越界时不动视野，也别把这一帧当成跳转成功。'''
        preview = mock.Mock()
        preview.layout = mock.Mock()
        preview.layout.get_page_top.return_value = None
        preview.layout.scale_factor = 1.0
        self.assertFalse(self.scroll(preview, {'page': 999, 'h': 0, 'v': 0,
                                              'width': 1, 'height': 1}))
        preview.view.content.scroll_to_position.assert_not_called()


class ChangeHighlightGuardTest(unittest.TestCase):
    '''查询在后台线程跑，构建却可能比它更快。'''

    def setUp(self):
        from setzer.document.change_highlight.change_highlight import ChangeHighlight
        self.ChangeHighlight = ChangeHighlight

    def document(self, ranges):
        doc = mock.Mock()
        doc.take_dirty_line_ranges.return_value = ranges
        return doc

    def test_concurrent_call_does_not_spawn_a_second_thread(self):
        change_highlight = self.ChangeHighlight(self.document([(1, 2)]))
        with change_highlight._lock:
            change_highlight._running = True
        started = []
        with mock.patch('setzer.document.change_highlight.change_highlight.threading.Thread') as thread:
            thread.side_effect = lambda **kw: started.append(kw) or mock.Mock()
            change_highlight.highlight_after_build('/p.pdf', '/p.tex')
        self.assertEqual(started, [])
        self.assertTrue(change_highlight._stale)

    def test_ranges_are_dropped_only_for_an_actual_query(self):
        '''空产物/空源文件时不该白吃掉已攒下的脏行。'''
        change_highlight = self.ChangeHighlight(self.document([(1, 2)]))
        doc = change_highlight.document
        change_highlight.highlight_after_build(None, '/p.tex')
        doc.take_dirty_line_ranges.assert_not_called()

    def test_shutdown_stops_delivery_to_a_destroyed_preview(self):
        doc = self.document([(1, 2)])
        doc.preview = mock.Mock()
        change_highlight = self.ChangeHighlight(doc)
        change_highlight.shutdown()
        change_highlight._show([{'page': 1}])
        doc.preview.flash_changed_rectangles.assert_not_called()

    def test_queries_are_capped(self):
        '''脏行区间再多，也只查最近的 MAX_QUERIES 段（每段都是子进程调用）。'''
        change_highlight = self.ChangeHighlight(
            self.document([(i, i) for i in range(100)]))
        with mock.patch('setzer.document.change_highlight.change_highlight.threading.Thread') as thread:
            thread.return_value = mock.Mock()
            change_highlight.highlight_after_build('/p.pdf', '/p.tex')
        ranges = thread.call_args.kwargs['args'][0]
        self.assertEqual(len(ranges), self.ChangeHighlight.MAX_QUERIES)
        # 留的是最近的段落，不是最旧的。
        self.assertEqual(ranges[-1], (99, 99))


class OriginsQueryTest(unittest.TestCase):
    '''PhiTeX live：改动行用 watch origins 查盒，查不到再回退 synctex。'''

    def setUp(self):
        from setzer.document.change_highlight.change_highlight import ChangeHighlight
        self.ChangeHighlight = ChangeHighlight

    def document(self):
        return mock.Mock()

    def test_where_at_is_used_for_each_endpoint(self):
        change_highlight = self.ChangeHighlight(self.document())
        session = mock.Mock()
        session.where_at.side_effect = lambda filename, line: {
            'page': line, 'h': 1.0, 'v': 10.0, 'width': 2.0, 'height': 3.0}
        with mock.patch('setzer.document.change_highlight.change_highlight.GLib.idle_add') as idle:
            change_highlight._query_and_show(
                [(2, 4)], '/p.pdf', '/p.tex', session)
        self.assertEqual(session.where_at.call_args_list,
                         [mock.call('/p.tex', 3), mock.call('/p.tex', 5)])
        idle.assert_called_once()
        self.assertEqual(len(idle.call_args.args[1]), 2)

    def test_synctex_is_the_per_line_fallback(self):
        change_highlight = self.ChangeHighlight(self.document())
        session = mock.Mock()
        session.where_at.return_value = None
        rectangle = {'page': 1, 'h': 1.0, 'v': 10.0,
                     'width': 2.0, 'height': 3.0}
        with mock.patch('setzer.document.change_highlight.change_highlight.synctex_query') as synctex, \
                mock.patch('setzer.document.change_highlight.change_highlight.GLib.idle_add'):
            synctex.synctex_directory_for.return_value = '/d'
            synctex.query_rectangles.return_value = [rectangle]
            change_highlight._query_and_show(
                [(1, 1)], '/p.pdf', '/p.tex', session)
        session.where_at.assert_called_once_with('/p.tex', 2)
        synctex.query_rectangles.assert_called_once()


class LivePathOnlyTest(unittest.TestCase):
    '''不许污染其他引擎的手感。'''

    def test_wired_behind_the_phitex_live_gate(self):
        source = (ROOT / 'setzer/document/build_system/build_system.py').read_text(encoding='utf-8')
        index = source.index('self.change_highlight.highlight_after_build')
        window = source[index - 700:index]
        self.assertIn('is_phitex_live_build()', window)


class MergeRectanglesTest(unittest.TestCase):
    '''synctex 按排版片段返回盒子，两处改动实测给 40 个；合并只该在同一行内。

    注意"合并后不得垂直重叠"是错的不变量：真实文本里小字号、下标、行内的
    数学盒子本来就会与相邻行的垂直区间轻微交叠。真正的护栏是**不得跨行并**
    ——所以断言看的是行高没有膨胀、不同行仍是独立横带。
    '''

    def setUp(self):
        from setzer.document.change_highlight.change_highlight import merge_rectangles
        self.merge = merge_rectangles

    def box(self, page, x, v_bottom, w=100.0, h=9.0):
        return {'page': page, 'h': x, 'v': v_bottom, 'width': w, 'height': h}

    def test_same_line_fragments_merge(self):
        rects = [self.box(14, 10, 400), self.box(14, 115, 400), self.box(14, 220, 400)]
        merged = self.merge(rects)
        self.assertEqual(len(merged), 1)
        self.assertAlmostEqual(merged[0]['h'], 10)
        self.assertAlmostEqual(merged[0]['width'], 220 + 100 - 10)

    def test_distinct_lines_stay_separate(self):
        '''12pt 行距的两行绝不能并成一条，否则就糊掉了未改动的文字。'''
        rects = [self.box(14, 10, 400), self.box(14, 10, 412)]
        merged = self.merge(rects)
        self.assertEqual(len(merged), 2)

    def test_pages_never_merge(self):
        rects = [self.box(3, 10, 400), self.box(4, 10, 400)]
        merged = self.merge(rects)
        self.assertEqual({r['page'] for r in merged}, {3, 4})
        self.assertEqual(len(merged), 2)

    def test_band_height_does_not_bloat_across_lines(self):
        merged = self.merge([self.box(14, 10, base) for base in (400, 412, 424, 436)])
        self.assertEqual(len(merged), 4)
        for band in merged:
            self.assertLessEqual(band['height'], 9.1)

    def test_every_input_is_covered(self):
        '''合并不许丢盒子：每个原始盒子都要落在某条横带里。'''
        rects = ([self.box(14, 10, 400), self.box(14, 115, 400),
                  self.box(14, 10, 412), self.box(22, 50, 593)]
                 + [self.box(14, 300, 424)])
        merged = self.merge(rects)
        for r in rects:
            covered = any(
                m['page'] == r['page']
                and m['v'] - 2 <= r['v'] and r['v'] <= m['v'] + m['height'] + 2
                and m['h'] - 2 <= r['h'] and r['h'] + r['width'] <= m['h'] + m['width'] + 2
                for m in merged)
            self.assertTrue(covered, r)

    def test_real_world_scale_reduction(self):
        '''每行两个片段该并成一条：40 个盒子收到 20 条带量级。

        不是"越少越好"——并成一两条就意味着跨行糊掉了。
        '''
        rects = []
        for line in range(20):
            for frag in range(2):
                rects.append(self.box(14 + line % 2, 10 + frag * 50, 400 + line * 12))
        merged = self.merge(rects)
        self.assertEqual(len(rects), 40)
        self.assertEqual(len(merged), 20)

    def test_empty_input(self):
        self.assertEqual(self.merge([]), [])


if __name__ == '__main__':
    unittest.main()
