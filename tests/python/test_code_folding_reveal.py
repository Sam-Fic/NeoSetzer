#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''折叠感知定位原语与真实滚动几何回归。

背景：折叠是项目自研的——CodeFolding 给 buffer 打 invisible=1 的 tag 隐藏区块，
而 _hide_region 从**起始行的行尾**开始打 tag，所以隐藏行集合恰为
(starting_line, ending_line]，折叠头行始终可见。历史上只有构建日志在跳转前
展开折叠，其余路径把光标放到看不见的正文上。

本文件锁住：
1. 隐藏集合口径（头行可见、末行隐藏）；
2. unfold_regions_overlapping 与旧的单行判据逐字等价，区间版能处理跨边界命中；
3. 展开外层折叠时嵌套的内层折叠仍保持隐藏（_show_region 的既有语义）；
4. 一次区间展开只发一次 folding_state_changed（下游 sticky_scroll 全量重算）；
5. 真布局几何：隐藏段塌缩到同一个点（所以几何不能当可见性判据），而
   Document.reveal_line 之后目标确实落进可见区、视口确实移动；
6. GtkSource.SearchContext 会跳过 invisible tag 覆盖的文本——折叠区内的匹配
   既不会成为命中，也不会被 replace_all 改写（实测 GtkSource 5.18）。因此
   搜索路径无需展开， Replace All 也不存在"静默改写隐藏正文"。

需要 GTK 环境；无显示环境（CI headless）自动跳过。
'''

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')

from gi.repository import Gdk, Gtk, GtkSource, GLib

gtk_ready = False
try:
    Gtk.init()
    # GTK ≥4.14 起 Gtk.init() 无显示也能成功，但随后实例化 widget 会在 GTK
    # 内部段错误（CI headless 实测），必须查是否真有显示。
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False


class _FakeSettings:
    def get_value(self, *a):
        return True

    def connect(self, *a):
        return None


class _FakeParser:
    '''只提供 CodeFolding.__init__ 需要的 connect 与 on_parser_update 入口字段。'''
    last_edit = None
    symbols = {'blocks': []}

    def connect(self, *a):
        return 0


def _load_method(path, class_name, method_name, namespace=None):
    '''取真实方法体绑到探针类上（不构造整个 Document / Search 栈）。'''
    import ast
    with open(path, encoding='utf-8') as source_file:
        tree = ast.parse(source_file.read())
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in class_node.body
                  if isinstance(node, ast.FunctionDef) and node.name == method_name)
    namespace = namespace or {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), path, 'exec'), namespace)
    return namespace[method_name]


DOCUMENT_PY = os.path.join(REPO, 'setzer', 'document', 'document.py')
SEARCH_PY = os.path.join(REPO, 'setzer', 'document', 'search', 'search.py')
# scroll_cursor_onscreen 用 FontManager.get_line_height 换算 margin：夹具里按
# 真布局量出来的行高喂给它。
_LINE_HEIGHT = {'value': 20}
_FONT_MANAGER = type('FontManager', (), {
    'get_line_height': staticmethod(lambda source_view: _LINE_HEIGHT['value'])})


def _pump(ms=60):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _pump_until(predicate, max_ms=2500, step_ms=30):
    '''滚动偏移要等 frame clock 跑到布局相位才落到几何上，必须轮询等待
    （同 test_git_sidebar_scroll.py 的教训：固定时长 pump 会间歇性赶不上）。'''
    elapsed = 0
    while elapsed < max_ms:
        _pump(step_ms)
        elapsed += step_ms
        if predicate():
            return True
    return False


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class TestCodeFoldingReveal(unittest.TestCase):

    LINES = ['\\documentclass{article}', '\\begin{document}', '\\section{Head}',
             'body one', 'body two', 'body three', 'body four', 'body five',
             'body six', 'body seven', '\\section{Next}', 'tail',
             '\\end{document}']

    def _build(self, region_lines=None):
        import setzer.app.service_locator as sl
        from setzer.document.code_folding.code_folding import CodeFolding
        from setzer.helpers.observable import Observable

        sl.ServiceLocator.settings = _FakeSettings()

        class Doc(Observable):
            def __init__(self):
                Observable.__init__(self)
                self.source_buffer = GtkSource.Buffer()
                self.parser = _FakeParser()

        doc = Doc()
        doc.source_buffer.set_text('\n'.join(self.LINES))
        folding = CodeFolding(doc)
        for start_line, end_line in (region_lines or []):
            folding.folding_regions[start_line * 100] = self._region(
                doc.source_buffer, start_line, end_line)
        return doc, folding

    @staticmethod
    def _region(buffer, start_line, end_line):
        '''按行区间造折叠区域，偏移口径与 _hide_region 的输入一致。'''
        start = buffer.get_iter_at_line(start_line)[1].get_offset()
        end = buffer.get_iter_at_line(end_line)[1]
        if not end.ends_line():
            end.forward_to_line_end()
        return {'is_folded': False, 'offset_start': start, 'offset_end': end.get_offset(),
                'starting_line': start_line, 'ending_line': end_line}

    def _line_hidden(self, folding, line):
        return folding.source_buffer.get_iter_at_line(line)[1].has_tag(folding.tag)

    def _fold(self, folding, start_line, end_line):
        region = folding.folding_regions[start_line * 100]
        folding.fold(region)
        return region

    # ---- 隐藏集合口径 ----------------------------------------------------

    def test_fold_hides_line_range_excluding_header(self):
        '''隐藏集合恰为 (starting_line, ending_line]：头行可见，末行被藏。'''
        doc, folding = self._build([(2, 9)])
        self._fold(folding, 2, 9)
        self.assertFalse(self._line_hidden(folding, 2), '折叠头行不该被隐藏')
        for line in range(3, 10):
            self.assertTrue(self._line_hidden(folding, line))
        self.assertFalse(self._line_hidden(folding, 10))

    # ---- 单行判据等价与区间展开 ------------------------------------------

    def test_unfold_single_line_matches_legacy_condition(self):
        '''start == end 时区间判据与旧的 starting < line <= ending 逐字等价。'''
        for line, expect_changed in ((2, False), (3, True), (9, True), (10, False)):
            doc, folding = self._build([(2, 9)])
            self._fold(folding, 2, 9)
            changed = folding.unfold_regions_overlapping(line, line)
            self.assertEqual(changed, expect_changed, 'line %d 展开判定变了' % line)
            self.assertEqual(folding.folding_regions[200]['is_folded'],
                             not expect_changed)

    def test_unfold_range_across_fold_boundary(self):
        '''跨边界区间（起点在头行之前、尾部伸进隐藏行）必须展开。'''
        doc, folding = self._build([(2, 9)])
        self._fold(folding, 2, 9)
        self.assertTrue(folding.unfold_regions_overlapping(0, 3))

        doc, folding = self._build([(2, 9)])
        self._fold(folding, 2, 9)
        self.assertFalse(folding.unfold_regions_overlapping(0, 2),
                         '只覆盖到头行及以前的区间不该展开')

    def test_unfold_region_between_two_folds_is_noop(self):
        doc, folding = self._build([(2, 4), (7, 9)])
        self._fold(folding, 2, 4)
        self._fold(folding, 7, 9)
        self.assertFalse(folding.unfold_regions_overlapping(5, 6))
        self.assertTrue(folding.folding_regions[200]['is_folded'])
        self.assertTrue(folding.folding_regions[700]['is_folded'])

    # ---- 嵌套与批量通知 --------------------------------------------------

    def test_unfolding_outer_keeps_nested_fold_hidden(self):
        doc, folding = self._build([(2, 9), (4, 6)])
        self._fold(folding, 2, 9)
        self._fold(folding, 4, 6)
        self.assertTrue(folding.unfold_regions_overlapping(3, 3))
        self.assertFalse(self._line_hidden(folding, 3), '外层已展开，3 行应可见')
        self.assertTrue(self._line_hidden(folding, 5), '内层折叠必须保持隐藏')

    def test_batched_folding_state_changed_emission(self):
        '''一次区间覆盖两个区域时只发一次通知（下游 sticky_scroll 全量重算）。'''
        doc, folding = self._build([(2, 4), (5, 9)])
        self._fold(folding, 2, 4)
        self._fold(folding, 5, 9)
        emissions = []
        folding.connect('folding_state_changed',
                        lambda observable: emissions.append(1))
        folding.unfold_regions_overlapping(3, 6)
        self.assertEqual(emissions, [1])

    def test_noop_unfold_emits_nothing(self):
        doc, folding = self._build([(2, 4)])
        self._fold(folding, 2, 4)
        emissions = []
        folding.connect('folding_state_changed',
                        lambda observable: emissions.append(1))
        folding.unfold_regions_overlapping(9, 9)
        self.assertEqual(emissions, [])

    # ---- has_folded_regions 快速路径 -------------------------------------

    def test_has_folded_regions_tracks_all_paths(self):
        doc, folding = self._build([(2, 4), (5, 6)])
        self.assertFalse(folding.has_folded_regions())
        self._fold(folding, 2, 4)
        self.assertTrue(folding.has_folded_regions())
        folding.unfold_all()
        self.assertFalse(folding.has_folded_regions())
        folding.fold_all()
        self.assertTrue(folding.has_folded_regions())
        # 关闭偏好：全部展开，判定随之翻转
        folding.on_settings_changed(None, ('preferences', 'enable_code_folding', False))
        self.assertFalse(folding.has_folded_regions())

    def test_legacy_single_line_helper_is_gone(self):
        '''旧的单行入口不得并存（避免两条口径漂移）。'''
        self.assertFalse(hasattr(self._build()[1], 'unfold_region_containing_line'))


class _ViewFixture:
    '''真 GtkSource.View + 真 buffer + 真 CodeFolding 的公共夹具。

    纯 tag / 计数层面的断言覆盖不到用户报的症状本身，需要真布局才能证明
    「跳过去看得见」。这里准备窗口、折叠与可见区判定，各 TestCase 只写断言。'''

    FOLD_START = 10
    FOLD_END = 20
    TARGET = 15
    DOC_LINES = 60
    VIEWPORT_HEIGHT = 220

    class _ProbeDocument:
        '''只绑探针需要的真实方法，buffer / view / scrolled 全是真控件。'''
        unfold_for_reveal = _load_method(DOCUMENT_PY, 'Document', 'unfold_for_reveal')
        reveal_line = _load_method(DOCUMENT_PY, 'Document', 'reveal_line')
        place_cursor = _load_method(DOCUMENT_PY, 'Document', 'place_cursor')
        scroll_cursor_to_center = _load_method(
            DOCUMENT_PY, 'Document', 'scroll_cursor_to_center')
        scroll_cursor_onscreen = _load_method(
            DOCUMENT_PY, 'Document', 'scroll_cursor_onscreen',
            {'FontManager': _FONT_MANAGER})
        scroll_cursor_to_top = _load_method(
            DOCUMENT_PY, 'Document', 'scroll_cursor_to_top',
            {'FontManager': _FONT_MANAGER})
        _top_align_margin_px = _load_method(
            DOCUMENT_PY, 'Document', '_top_align_margin_px',
            {'FontManager': _FONT_MANAGER})
        apply_restored_cursor = _load_method(
            DOCUMENT_PY, 'Document', 'apply_restored_cursor')
        TOP_ALIGN_READING_LINES = 1

    def setUp(self):
        import setzer.app.service_locator as sl
        from setzer.document.code_folding.code_folding import CodeFolding

        sl.ServiceLocator.settings = _FakeSettings()

        self.source_buffer = GtkSource.Buffer()
        self.source_buffer.set_text('\n'.join(
            'line %02d // filler text keeps the row height stable' % index
            for index in range(self.DOC_LINES)))
        self.source_view = GtkSource.View.new_with_buffer(self.source_buffer)
        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
        # 无窗口管理器时 toplevel 按内容自然高度分配，set_default_size 会被忽略，
        # 于是整篇文档都装得下、滚动本来就不该发生。max_content_height 需要
        # propagate_natural_height 才生效，两者一起把视口钉在固定高度。
        self.scrolled_window.set_propagate_natural_height(True)
        self.scrolled_window.set_max_content_height(self.VIEWPORT_HEIGHT)
        self.scrolled_window.set_child(self.source_view)
        self.window = Gtk.Window()
        self.window.set_default_size(480, self.VIEWPORT_HEIGHT)
        # 无窗口管理器时 toplevel 直接铺满屏幕（子控件 natural 被忽略），视口高度
        # 随之变成屏幕高——整篇文档都装得下，滚动自然不该发生。包一层不纵向扩展的
        # Box，让视口稳定拿到 max_content_height，断言与运行环境无关。
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scrolled_window.set_vexpand(False)
        self.scrolled_window.set_valign(Gtk.Align.START)
        container.append(self.scrolled_window)
        self.window.set_child(container)
        self.window.present()
        self.assertTrue(_pump_until(
            lambda: self.source_view.get_visible_rect().height > 0 and
            self._line_y(1) > 0))
        _LINE_HEIGHT['value'] = max(1, int(round((self._line_y(5) - self._line_y(1)) / 4)))

        self.document = self._ProbeDocument()
        self.document.source_buffer = self.source_buffer
        self.document.source_view = self.source_view
        self.document.view = type('View', (), {
            'scrolled_window': self.scrolled_window,
            'source_view': self.source_view,
        })()
        self.document.parser = _FakeParser()
        self.code_folding = CodeFolding(self.document)
        self.document.code_folding = self.code_folding

    def tearDown(self):
        self.window.destroy()

    def _line_y(self, line):
        return self.source_view.get_iter_location(
            self.source_buffer.get_iter_at_line(line)[1]).y

    def _iter(self, line):
        return self.source_buffer.get_iter_at_line(line)[1]

    def _is_hidden(self, line):
        return self._iter(line).has_tag(self.code_folding.tag)

    @staticmethod
    def _in_rect(rect, location):
        '''Gdk.Rectangle 在这个绑定里没有 contains()，只能手算。'''
        return rect.y <= location.y and location.y + location.height <= rect.y + rect.height

    def _fold_middle_block(self):
        buffer = self.source_buffer
        start = buffer.get_iter_at_line(self.FOLD_START)[1]
        end = buffer.get_iter_at_line(self.FOLD_END)[1]
        if not end.ends_line():
            end.forward_to_line_end()
        region = {'is_folded': False, 'offset_start': start.get_offset(),
                  'offset_end': end.get_offset(), 'starting_line': self.FOLD_START,
                  'ending_line': self.FOLD_END}
        self.code_folding.folding_regions[start.get_offset()] = region
        self.code_folding.fold(region)
        self.assertTrue(_pump_until(lambda: self._is_hidden(self.TARGET)))


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class TestRevealGeometry(_ViewFixture, unittest.TestCase):
    '''Document.reveal_line 的净效果：目标真的进了视口。'''

    def test_hidden_lines_collapse_to_a_single_geometry_point(self):
        '''整段隐藏行返回同一个 y：几何不能当可见性判据，只能问 tag。

        实测（Xvfb + GtkSource 5.18）：折叠 11..20 后这些行的 get_iter_location
        全部相等（塌缩到隐藏段末端），而不是各行自己的位置；未折叠行之间仍按
        行高等距推进。这正是可见性短路会把隐藏光标当成"已在视口内"的原因。'''
        self._fold_middle_block()
        collapsed = {self._line_y(line) for line in
                     range(self.FOLD_START + 1, self.FOLD_END + 1)}
        self.assertEqual(len(collapsed), 1, '隐藏行的几何应当塌缩到同一点')
        visible = self.source_view.get_visible_rect()
        self.assertTrue(self._in_rect(visible, self.source_view.get_iter_location(
                            self._iter(self.TARGET))),
                        '折叠段在视口内时，隐藏目标看起来是"可见"的')
        self.assertAlmostEqual(self._line_y(25) - self._line_y(24),
                               self._line_y(24) - self._line_y(23), delta=1)

    def test_reveal_line_makes_target_genuinely_visible(self):
        '''漏斗的净效果：目标解除隐藏、视口确实移动、目标最终落在可见区内。'''
        self._fold_middle_block()
        vadjustment = self.scrolled_window.get_vadjustment()
        vadjustment.set_value(0.0)
        self.assertTrue(_pump_until(lambda: abs(vadjustment.get_value()) < 1))
        before = vadjustment.get_value()

        self.document.reveal_line(self.TARGET, mode='center')

        self.assertFalse(self._is_hidden(self.TARGET), '目标行仍被折叠隐藏')
        self.assertTrue(_pump_until(lambda: self._in_rect(
            self.source_view.get_visible_rect(),
            self.source_view.get_iter_location(self._iter(self.TARGET)))),
            'reveal_line 之后目标行仍未进入视口（症状：跳过去却看不见）')
        self.assertGreater(vadjustment.get_value(), before, '视口没有移动')


    def test_top_alignment_asks_sticky_after_unfolding(self):
        '''大纲跳转用 mode='top'：`scroll_cursor_to_top` 会向 sticky scroll 索取
        保留高度换算 vertical_alignment。若询问时目标行仍被隐藏，那个对齐就基于
        塌缩几何，sticky 标题条会盖住目标行。这里钉住"先展开、后询问"。'''
        self._fold_middle_block()
        is_hidden = self._is_hidden
        queries = []

        class _RecordingSticky:
            def get_navigation_reserved_height(self, line, extra_margin_lines=1):
                queries.append((line, is_hidden(line)))
                return 0

        self.document.sticky_scroll = _RecordingSticky()

        self.document.reveal_line(self.TARGET, mode='top')

        self.assertTrue(queries, 'scroll_cursor_to_top 根本没有询问保留高度')
        self.assertEqual(queries[0][0], self.TARGET)
        self.assertTrue(all(not hidden for _, hidden in queries),
                        'sticky 被询问时目标行仍隐藏，对齐基于塌缩几何')

    def test_restored_cursor_inside_fold_gets_unfolded(self):
        '''会话恢复的光标落在折叠区内：不展开的话，用户看到的是文档停在别处。'''
        self._fold_middle_block()
        offset = self._iter(self.TARGET).get_offset() + 4
        self.document._restore_cursor_offset = offset
        self.document._restore_selection_bound_offset = None

        self.document.apply_restored_cursor()

        self.assertFalse(self._is_hidden(self.TARGET), '恢复位置仍被折叠隐藏')
        restored = self.source_buffer.get_iter_at_mark(
            self.source_buffer.get_insert()).get_line()
        self.assertEqual(restored, self.TARGET)

    def test_restored_selection_spanning_fold_gets_unfolded(self):
        '''跨折叠边的恢复选区：按区间展开，两端都可见。'''
        self._fold_middle_block()
        self.document._restore_cursor_offset = self._iter(self.FOLD_END).get_offset() + 2
        self.document._restore_selection_bound_offset = self._iter(5).get_offset()

        self.document.apply_restored_cursor()

        self.assertFalse(self._is_hidden(self.FOLD_END))
        self.assertFalse(self._is_hidden(self.TARGET))


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class TestSearchSkipsFoldedText(_ViewFixture, unittest.TestCase):
    '''搜索/替换与折叠的真实关系（决定搜索侧为什么不需要展开）。

    GtkSource.SearchContext 按 invisible tag 跳过隐藏文本：折叠区内的匹配不会
    成为命中，replace_all 也碰不到它。所以计数口径是"可见区内 N 处"，搜索路径
    不存在"跳到看不见的地方"。这条测试同时是反证：若哪天 GtkSource 改了行为，
    这里会先红，搜索侧就得重新接展开。'''

    HIDDEN_TERM = 'line 15'
    VISIBLE_TERM = 'line 45'

    class _ProbeSearch:
        '''_select_match 需要的最小宿主：document / search_context / 抑制位。'''
        _select_match = _load_method(SEARCH_PY, 'Search', '_select_match')

    def setUp(self):
        _ViewFixture.setUp(self)
        self.search_settings = GtkSource.SearchSettings()
        self.search_settings.set_wrap_around(False)
        self.search_context = GtkSource.SearchContext.new(self.source_buffer,
                                                          self.search_settings)
        self.search_context.set_highlight(True)
        self.counters = []
        self.search = self._ProbeSearch()
        self.search.document = self.document
        self.search.search_context = self.search_context
        self.search._suppress_scope_capture = False
        self.search._pending_match_no = None
        self.search.set_match_counter = lambda *args: self.counters.append(args)

    def _search(self, term):
        '''设词 + 交一次主循环，让 SearchContext 采纳新的 settings。'''
        self.search_settings.set_search_text(term)
        _pump(120)
        return self.search_context.forward(self.source_buffer.get_start_iter())

    def test_unfolded_baseline_finds_both_terms(self):
        self.assertTrue(self._search(self.HIDDEN_TERM)[0])
        self.assertTrue(self._search(self.VISIBLE_TERM)[0])

    def test_matches_inside_folds_are_neither_found_nor_replaced(self):
        self._fold_middle_block()
        self.assertFalse(self._search(self.HIDDEN_TERM)[0],
                         '折叠区内的匹配竟被命中，搜索侧需要重新接展开')
        # 命中都不存在，replace_all 自然碰不到隐藏正文：用户担心的「静默改写」
        # 方向是反的，真实风险是静默「跳过」。
        self.search_context.replace_all('REPLACED-BEHIND-FOLD', -1)
        self.code_folding.unfold_all()
        text = self.source_buffer.get_text(self.source_buffer.get_start_iter(),
                                           self.source_buffer.get_end_iter(), False)
        self.assertNotIn('REPLACED-BEHIND-FOLD', text)
        self.assertIn('line 15 // filler', text)

    def test_visible_match_is_found_and_revealed_with_folds_active(self):
        '''折叠不影响可见命中的定位：选中后目标确实进了视口。'''
        self._fold_middle_block()
        result = self._search(self.VISIBLE_TERM)
        self.assertTrue(result[0])
        self.assertEqual(result[1].get_line(), 45)

        self.search._select_match(self.source_buffer, result)

        line_45 = self._iter(45)
        self.assertFalse(line_45.has_tag(self.code_folding.tag))
        self.assertTrue(_pump_until(lambda: self._in_rect(
            self.source_view.get_visible_rect(),
            self.source_view.get_iter_location(line_45))),
            'F3 之后可见命中没有落进视口')
        self.assertTrue(self.counters, '未更新匹配计数')


if __name__ == '__main__':
    unittest.main()
