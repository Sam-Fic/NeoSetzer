#!/usr/bin/env python3
# coding: utf-8
#
# 反向同步（Ctrl+点击 PDF -> 源码）的文件名匹配。
#
# synctex 的 Input 会带 `./` 段（`…/Example/./main.tex`），而文档注册的是
# 规整过的绝对路径。原先这里是裸 ==，永远不成立，表现成"点了完全没反应"
# 且界面上没有任何线索——静默 return 的代价就是没法从现象定位。

import ast
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from setzer.helpers.synctex_line_repair import (
    has_matchable_source_text,
    match_pdf_line,
    match_pdf_stream_line,
    normalize,
    repair_line,
    strip_latex,
    visible_source_text,
)

ROOT = Path(__file__).resolve().parents[2]
BUILD_SYSTEM = 'setzer/document/build_system/build_system.py'


def backward_branch_source():
    source = (ROOT / BUILD_SYSTEM).read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    parse_result = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                        and n.name == 'parse_result')
    return ast.dump(parse_result), source


class SameFileMatchTest(unittest.TestCase):

    def compare(self, target, current):
        return (current is not None and target is not None
                and os.path.normpath(target) == os.path.normpath(current))

    def test_dot_segment_matches(self):
        self.assertTrue(self.compare('/p/Ex/./main.tex', '/p/Ex/main.tex'))

    def test_plain_paths_match(self):
        self.assertTrue(self.compare('/p/Ex/main.tex', '/p/Ex/main.tex'))

    def test_other_file_does_not_match(self):
        self.assertFalse(self.compare('/p/Ex/./chapters/a.tex', '/p/Ex/main.tex'))

    def test_none_is_not_a_match(self):
        self.assertFalse(self.compare('/p/Ex/main.tex', None))
        self.assertFalse(self.compare(None, '/p/Ex/main.tex'))

    def test_branch_normalizes_instead_of_bare_equality(self):
        '''源码层面钉住：不许退回裸 ==（回归时现象无迹可寻）。
        重构后 normpath 比较统一在 workspace.jump_to_synctex_position。'''
        source = (ROOT / 'setzer/workspace/workspace.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'jump_to_synctex_position')
        dump = ast.dump(fn)
        self.assertIn('normpath', dump)
        # 裸 == 回归钉住：所有 == 比较都必须包在 normpath 调用里
        # （is not None / != None 这类守卫比较不在此列）。
        for node in ast.walk(fn):
            if isinstance(node, ast.Compare) and any(
                    isinstance(op, ast.Eq) for op in node.ops):
                self.assertTrue(all(isinstance(c, ast.Call) for c in
                                    [node.left] + node.comparators))
        _, bs_source = backward_branch_source()
        index = bs_source.index("elif result_blob['backward_sync'] != None:")
        block = bs_source[index:index + 800]
        self.assertIn('jump_to_synctex_position', block)

    def test_is_root_branch_still_delegates_to_workspace(self):
        '''另一条分支靠 open_document_by_filename 的统一路径查重。'''
        source = (ROOT / 'setzer/workspace/workspace.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'jump_to_synctex_position')
        self.assertIn('open_document_by_filename', ast.dump(fn))


def _get_document_by_filename():
    '''执行真实的 Workspace.get_document_by_filename，无需导入 GTK。'''
    source = (ROOT / 'setzer/workspace/workspace.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
              and n.name == 'get_document_by_filename')
    namespace = {'os': os}
    exec(compile(ast.Module(body=[fn], type_ignores=[]),
                 '<workspace>', 'exec'), namespace)
    return namespace['get_document_by_filename']


class WorkspaceLookupTest(unittest.TestCase):
    '''所有打开入口共用的文件名查重必须识别符号链接别名。'''

    def setUp(self):
        self.lookup = _get_document_by_filename()

    def make_workspace(self, *filenames):
        documents = [
            SimpleNamespace(get_filename=lambda filename=filename: filename)
            for filename in filenames]
        workspace = SimpleNamespace(open_documents=documents)
        return workspace, documents

    def test_symlink_lookup_finds_document_registered_with_realpath(self):
        with tempfile.TemporaryDirectory() as directory:
            real = os.path.join(directory, 'main.tex')
            link = os.path.join(directory, 'main-link.tex')
            Path(real).write_text('content', encoding='utf-8')
            os.symlink(real, link)
            workspace, documents = self.make_workspace(os.path.realpath(real))

            result = self.lookup(workspace, link)

            self.assertIs(result, documents[0])

    def test_realpath_lookup_finds_document_registered_with_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            real = os.path.join(directory, 'main.tex')
            link = os.path.join(directory, 'main-link.tex')
            Path(real).write_text('content', encoding='utf-8')
            os.symlink(real, link)
            workspace, documents = self.make_workspace(link)

            result = self.lookup(workspace, os.path.realpath(link))

            self.assertIs(result, documents[0])

    def test_dot_segments_and_distinct_files(self):
        workspace, documents = self.make_workspace('/p/a/main.tex', '/p/b/main.tex')

        self.assertIs(
            self.lookup(workspace, '/p/a/./main.tex'), documents[0])
        self.assertIs(
            self.lookup(workspace, '/p/b/../b/main.tex'), documents[1])
        self.assertIsNone(self.lookup(workspace, '/p/a/chapter.tex'))
        self.assertIsNone(self.lookup(workspace, None))


class PhitexLineRepairTest(unittest.TestCase):
    '''phitex 的 synctex 行号成片错位，按点击处的 PDF 文本纠正。

    合成示例：列表项在 phitex 的 synctex 里被记成后面的章节标题行号，
    按点击处的 PDF 文本可以把它纠回真正对应的列表项。
    '''

    SOURCE_LINES = [
        '\\documentclass{ctexart}',
        '\\begin{document}',
        '\\section{实验目标}',
        '\\begin{enumerate}',
        '  \\item 说明样本数据的采集流程与预处理步骤。',
        '  \\item 说明各项指标的统计方式与误差范围。',
        '  \\item 比较两种方案在准确率与耗时上的差异。',
        '  \\item 汇总最终结果并给出适用场景与限制条件。',
        '\\end{enumerate}',
        '\\section{实验数据与条件}',
        '\\subsection{数据采集设置}',
    ]

    def test_repairs_list_item_attributed_to_later_heading(self):
        self.assertEqual(
            repair_line(10, '汇总最终结果并给出适用场景与限制条件。',
                        self.SOURCE_LINES),
            7)

    def test_keeps_already_matching_line(self):
        self.assertEqual(
            repair_line(7, '汇总最终结果并给出适用场景与限制条件。',
                        self.SOURCE_LINES),
            7)

    def test_repairs_heading_without_latex_commands(self):
        self.assertEqual(
            repair_line(4, '2.1 数据采集设置', self.SOURCE_LINES), 10)

    def test_short_pdf_text_is_left_alone(self):
        '''页码、图号这类两三个字的文本匹配面太广，改错概率高于改对。'''
        self.assertEqual(repair_line(10, '1', self.SOURCE_LINES), 10)
        self.assertEqual(repair_line(10, '', self.SOURCE_LINES), 10)

    def test_ambiguous_duplicate_lines_are_left_alone(self):
        '''两行文字完全一样时无法判断该跳到哪一行，保持 synctex 的结果。'''
        lines = ['\\section{A}', '相同的正文内容。', '\\section{B}', '相同的正文内容。']
        self.assertEqual(repair_line(0, '相同的正文内容。', lines), 0)

    def test_out_of_range_line_is_returned_unchanged(self):
        self.assertEqual(repair_line(99, '汇总最终结果并给出适用场景。',
                                     self.SOURCE_LINES), 99)

    def test_longtable_cell_shared_prefix_still_repairs_previous_row(self):
        '''长表格的多行单元格共享 `\\multicolumn` 前缀、又带 cite key，且不同行
        会重复出现同一批英文术语。合成数据：无关行靠共享英文片段
        （Alpha-Kit / Gamma-Lib / Beta-Tool）被抬到 0.67 左右，正确行仅约
        0.75，领先不足 0.1 而放弃纠错，反查停在上一行。去掉 LaTeX 标记并按
        最长片段占 PDF 行比例打分后必须纠到真正命中的行。'''
        lines = [
            ' & \\multicolumn{4}{p{10cm}|}{{\\heiti 4）单元测试。}覆盖基础输入与边界条件。',
            ' & \\multicolumn{4}{p{10cm}|}{{\\heiti 5）结果汇总。}统计成功率与耗时分布；对异常样本按原因分类。',
            '% & \\multicolumn{4}{p{10cm}|}{{\\heiti 6）扩展测试。}在更多配置下复核执行流程与耗时。',
            ' & \\multicolumn{4}{p{10cm}|}{{\\heiti 6）方案评估。}工具与组件均已就绪（Alpha-Kit\\cite{alphakit}、Gamma-Lib\\cite{gammalib}、Beta-Tool\\cite{betatool} 均可用）；',
            '% 部分资料已归档；',
            ' 指标口径可直接沿用 Standard。主要风险是精度与耗时；计划通过统一计时、分段检查与回放验证来控制。} \\\\',
            ' & \\multicolumn{4}{p{10cm}|}{{\\heiti 三、实现方案}\\par 终端侧复用既有接口与 Beta-Tool 测试环境，'
            '并以轻量策略作为替代组件；不同条件下参考 Alpha-Kit 与 Gamma-Lib 的公开结果设置对照组，'
            '逐项记录观测结果并复核边界情况，最后统一使用 Standard 口径汇总。',
        ]
        self.assertEqual(
            repair_line(1, '6）方案评估。工具与组件均已就绪（Alpha-Kit [3] 、Gamma-Lib [1] 、',
                        lines),
            3)
        self.assertEqual(
            repair_line(1, 'Beta-Tool [14] 均可用）；指标口径可直接沿用 Standard。主',
                        lines),
            5)
        # 已落在正确行时不改动。
        self.assertEqual(
            repair_line(3, '6）方案评估。工具与组件均已就绪（Alpha-Kit [3] 、Gamma-Lib [1] 、',
                        lines),
            3)

    def test_wiring_repairs_only_for_phitex(self):
        '''纠正只对 phitex 的 synctex 生效，别改坏其它引擎的正确行号。
        重构后修复逻辑在 correct_synctex_line，set_synctex_position 调它。'''
        source = (ROOT / BUILD_SYSTEM).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'correct_synctex_line')
        self.assertIn('repair_line', ast.dump(fn))
        setter = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                      and n.name == 'set_synctex_position')
        self.assertIn('correct_synctex_line', ast.dump(setter))
        gate = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                    and n.name == '_phitex_synctex_lines_unreliable')
        self.assertIn("'phitex'", ast.dump(gate))

    def test_wiring_redirects_boundary_lines_both_directions(self):
        '''公式内点击 synctex 常返回 \\end{equation}、光标停在 \\begin{align}
        上正向查询拿到周围段落盒：两个方向的入口都要经 nearest_content_line
        把边界行重定向到块内内容行。'''
        source = (ROOT / BUILD_SYSTEM).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        for name in ('set_synctex_position', 'set_forward_sync_arguments'):
            fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                      and n.name == name)
            self.assertIn('nearest_content_line', ast.dump(fn), name)


class ForwardSyncMatchTest(unittest.TestCase):
    '''正向同步：源码行 → 页面上的 PDF 文本行。

    行号来自 phitex 的 synctex 时可能指向错误位置，但页面文字是对的，于是
    反过来拿源码行文字找 PDF 行。
    '''

    PDF_LINES = [
        '基于抽样测试的流程评估实验',
        '1 实验目标',
        '说明样本数据的采集流程与预处理步骤。',
        '说明各项指标的统计方式与误差范围。',
        '比较两种方案在准确率与耗时上的差异。',
        '汇总最终结果并给出适用场景与限制条件。',
        '2 实验数据与条件',
        '2.1 数据采集设置',
    ]

    def test_matches_list_item(self):
        self.assertEqual(
            match_pdf_line('  \\item 汇总最终结果并给出适用场景与限制条件。',
                           self.PDF_LINES),
            5)

    def test_matches_heading_with_section_command(self):
        self.assertEqual(
            match_pdf_line('\\subsection{数据采集设置}', self.PDF_LINES), 7)

    def test_line_without_visible_text_is_not_matched(self):
        '''`\\begin{enumerate}` 在 PDF 里没有对应文字，不能乱指一行。'''
        self.assertIsNone(match_pdf_line('\\begin{enumerate}', self.PDF_LINES))

    def test_ambiguous_duplicate_lines_are_left_alone(self):
        lines = ['相同的正文内容。', '相同的正文内容。']
        self.assertIsNone(match_pdf_line('相同的正文内容。', lines))

    def test_unrelated_page_returns_none(self):
        self.assertIsNone(match_pdf_line('\\section{参考文献}', self.PDF_LINES))

    def test_typographic_punctuation_is_ignored(self):
        '''PDF 里是弯引号，源码里是 ASCII 单引号，不该因此匹配不上。'''
        self.assertEqual(
            match_pdf_line("Einstein's famous relation:",
                           ['Einstein’s famous relation:']),
            0)

    def test_shared_fragment_is_not_a_match(self):
        '''只有 "mple" 这类片段相同时不能当成同一行。'''
        self.assertIsNone(match_pdf_line(
            'A simple bullet list:', ['A Appendix Structure Sample']))

    def test_strip_latex_keeps_visible_text(self):
        self.assertEqual(normalize(strip_latex('\\section{实验目标}')), '实验目标')
        self.assertEqual(normalize(strip_latex('  \\item 比较两种方案。')), '比较两种方案。')
        self.assertEqual(normalize(strip_latex('% 注释')), '')

    def test_forward_wiring_uses_text_matching(self):
        '''正向同步的纠正接在预览层：phitex 单盒纠正 + 多盒筛选（align 等
        多行环境 synctex 返回多行的盒），phitex 标志由 build_system 传入。'''
        preview_source = (ROOT / 'setzer/document/preview/preview.py').read_text(
            encoding='utf-8')
        preview_tree = ast.parse(preview_source)
        preview_cls = next(n for n in preview_tree.body
                          if isinstance(n, ast.ClassDef))
        finder = next(n for n in preview_cls.body if isinstance(n, ast.FunctionDef)
                      and n.name == '_find_rectangle_for_source_text')
        self.assertIn('match_pdf_line', ast.dump(finder))

        _, source = backward_branch_source()
        index = source.index("if result_blob['forward_sync'] != None:")
        block = source[index:index + 600]
        self.assertIn('_phitex_synctex_lines_unreliable', block)
        self.assertIn("get('text')", block)



class PdfStreamMatchTest(unittest.TestCase):
    """diff PDF 没有可用 synctex：源码行要在 PDF 文本流里找位置。"""

    def test_visible_source_text_keeps_logo_and_drops_hidden_args(self):
        self.assertEqual(
            normalize(visible_source_text('Welcome to \\LaTeX{}!')),
            'WelcometoLaTeX!')
        self.assertEqual(
            normalize(visible_source_text('\\label{sec:intro}')), '')
        self.assertEqual(
            normalize(visible_source_text('\\begin{itemize}[noitemsep]')), '')
        self.assertFalse(
            has_matchable_source_text('\\label{sec:intro}'))

    def test_short_source_line_inside_long_pdf_line_matches(self):
        texts = [
            'Welcome to LATEX! This guide walks through the most useful '
            'building blocks of a typical document.',
            'NeoSetzer Example Project',
        ]
        self.assertEqual(
            match_pdf_stream_line('Welcome to \\LaTeX{}!', texts), 0)

    def test_source_line_split_across_pdf_lines_matches(self):
        texts = [
            'This document is a compact showcase together with NeoSetzer-',
            'specific features and tips. It is intended as a starting point.',
        ]
        self.assertEqual(
            match_pdf_stream_line(
                'together with NeoSetzer-specific features and tips.', texts),
            0)

    def test_auto_hyphenation_is_tolerated(self):
        texts = [
            'This paragraph is about includ-',
            'ing unmodified text in the diff preview.',
        ]
        self.assertEqual(
            match_pdf_stream_line(
                'This paragraph is about including unmodified text', texts),
            0)

    def test_context_picks_body_heading_over_table_of_contents(self):
        texts = [
            '1 Introduction',
            '2 Getting Started',
            '1 Introduction',
            'Welcome to LATEX! This guide walks through the basics.',
        ]
        self.assertEqual(
            match_pdf_stream_line(
                '\\section{Introduction}', texts,
                next_context='Welcome to \\LaTeX{}!'), 2)

    def test_unrelated_text_returns_none(self):
        self.assertIsNone(match_pdf_stream_line(
            '\\section{References}', ['Introduction', 'Conclusion']))


class ForwardRectangleGatingTest(unittest.TestCase):
    '''set_synctex_rectangles 的文本筛选门控：多盒必筛（align 两行盒污染），
    单盒仅 phitex 筛（其它引擎 synctex 通常是对的，不动）。'''

    @staticmethod
    def _method():
        source = (ROOT / 'setzer/document/preview/preview.py').read_text(
            encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'set_synctex_rectangles')
        namespace = {'_sync_debug': lambda *a: None}
        exec(compile(ast.Module(body=[fn], type_ignores=[]),
                     '<preview>', 'exec'), namespace)
        return namespace['set_synctex_rectangles']

    def _fake_preview(self, matched):
        shown = []
        fake = SimpleNamespace(
            layout=object(),
            show_synctex_rectangles=lambda rects: shown.append(rects),
            _scroll_to_rectangle=lambda rect, **kwargs: True,
            _scroll_to_rectangles=lambda rects, **kwargs: True,
            add_change_code=lambda code: None,
            _find_rectangle_for_source_text=Mock(return_value=matched))
        return fake, shown

    def test_multi_box_filtered_by_source_text(self):
        # align 两行：synctex 返回两行的盒，用光标行文字筛出正确行。
        matched = {'page': 1, 'h': 290, 'v': 243, 'width': 36, 'height': 8}
        fake, shown = self._fake_preview(matched)
        rects = [{'page': 1, 'h': 133, 'v': 230, 'width': 344, 'height': 12},
                 {'page': 1, 'h': 133, 'v': 245, 'width': 344, 'height': 12}]
        self._method()(fake, rects, 'y &= 3 + 4')
        fake._find_rectangle_for_source_text.assert_called_once()
        self.assertEqual(shown, [[matched]])

    def test_single_box_non_phitex_left_alone(self):
        fake, shown = self._fake_preview(None)
        rects = [{'page': 1, 'h': 133, 'v': 230, 'width': 344, 'height': 12}]
        self._method()(fake, rects, 'some source line')
        fake._find_rectangle_for_source_text.assert_not_called()
        self.assertEqual(shown, [rects])

    def test_single_box_phitex_still_corrected(self):
        matched = {'page': 2, 'h': 10, 'v': 100, 'width': 40, 'height': 10}
        fake, shown = self._fake_preview(matched)
        rects = [{'page': 1, 'h': 133, 'v': 230, 'width': 344, 'height': 12}]
        self._method()(fake, rects, 'some source line', phitex=True)
        fake._find_rectangle_for_source_text.assert_called_once()
        self.assertEqual(shown, [[matched]])

    def test_multi_box_without_source_text_left_alone(self):
        fake, shown = self._fake_preview(None)
        rects = [{'page': 1, 'h': 133, 'v': 230, 'width': 344, 'height': 12},
                 {'page': 1, 'h': 133, 'v': 245, 'width': 344, 'height': 12}]
        self._method()(fake, rects)
        fake._find_rectangle_for_source_text.assert_not_called()
        self.assertEqual(shown, [rects])

    def test_multi_box_no_match_keeps_synctex(self):
        fake, shown = self._fake_preview(None)
        rects = [{'page': 1, 'h': 133, 'v': 230, 'width': 344, 'height': 12},
                 {'page': 1, 'h': 133, 'v': 245, 'width': 344, 'height': 12}]
        self._method()(fake, rects, 'y &= 3 + 4')
        self.assertEqual(shown, [rects])


class BackwardBoundaryRedirectTest(unittest.TestCase):
    '''反向跳转落点：公式内点击 synctex 返回 \\end{equation}（0-based 2），
    应重定向到内容行；换行后字符级 offset 精修不再适用，须丢弃。'''

    LINES = '\\begin{equation}\nE = mc^2\n\\end{equation}'

    def _run(self, position):
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gtk
        except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
            raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % error)
        from setzer.ai_fix import source_blocks

        source = (ROOT / BUILD_SYSTEM).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'set_synctex_position')
        namespace = {'source_blocks': source_blocks}
        exec(compile(ast.Module(body=[fn], type_ignores=[]),
                     '<build_system>', 'exec'), namespace)

        buffer = Gtk.TextBuffer()
        buffer.set_text(self.LINES, -1)
        highlighted = []
        document = SimpleNamespace(
            source_buffer=buffer,
            highlight_section=lambda a, b: highlighted.append((a, b)))
        fake = SimpleNamespace(
            correct_synctex_line=lambda line, txt: line,
            get_synctex_word_bounds=lambda text, word, context: None,
            _map_pdf_offset_to_source=Mock(return_value=2))
        namespace['set_synctex_position'](fake, document, position)
        # 必须在 buffer 存活时读光标：PyGObject 的 TextIter 不持有 buffer
        # 引用，函数返回后 buffer 被 GC，带出去的迭代器会悬空读成 0。
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        return cursor.get_line(), cursor.get_line_offset(), fake

    def test_boundary_line_redirects_to_content(self):
        line, _offset, fake = self._run(
            {'line': 2, 'word': 'mc', 'context': 'E = mc2',
             'pdf_line_offset': 3, 'pdf_line_text': 'E = mc2'})
        self.assertEqual(line, 1)
        # 换行后点击处 PDF 行文本不再适用，offset 精修不得参与。
        fake._map_pdf_offset_to_source.assert_not_called()

    def test_content_line_keeps_offset_refinement(self):
        line, offset, fake = self._run(
            {'line': 1, 'word': 'mc', 'context': 'E = mc2',
             'pdf_line_offset': 3, 'pdf_line_text': 'E = mc2'})
        self.assertEqual(line, 1)
        self.assertEqual(offset, 2)
        fake._map_pdf_offset_to_source.assert_called_once()

    def test_whole_line_fallback_returns_end_offset(self):
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gtk
        except (ImportError, ValueError) as error:
            raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % error)
        from setzer.ai_fix import source_blocks

        source = (ROOT / BUILD_SYSTEM).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'set_synctex_position')
        namespace = {'source_blocks': source_blocks}
        exec(compile(ast.Module(body=[fn], type_ignores=[]),
                     '<build_system>', 'exec'), namespace)

        buffer = Gtk.TextBuffer()
        buffer.set_text('  E = mc^2\nnext', -1)
        highlighted = []
        document = SimpleNamespace(
            source_buffer=buffer,
            highlight_section=lambda a, b: highlighted.append(
                (a.get_offset(), b.get_offset())))
        fake = SimpleNamespace(
            correct_synctex_line=lambda line, txt: line,
            get_synctex_word_bounds=lambda text, word, context: None,
            _map_pdf_offset_to_source=Mock(return_value=None))
        returned = namespace['set_synctex_position'](
            fake, document,
            {'line': 0, 'word': None, 'context': None,
             'pdf_line_offset': None, 'pdf_line_text': None})
        end_offset = buffer.get_iter_at_line(0)[1].copy()
        end_offset.forward_to_line_end()
        self.assertEqual(returned, end_offset.get_offset())
        self.assertEqual(highlighted, [(2, end_offset.get_offset())])


def _jump_to_synctex_position(existing=(), realpath_map=None, normcase=None):
    '''取 workspace.jump_to_synctex_position 的真实方法体（不 import GTK 栈）。

    realpath_map/normcase 供 symlink / Windows 大小写用例注入变体。'''
    source = (ROOT / 'setzer/workspace/workspace.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
              and n.name == 'jump_to_synctex_position')
    if realpath_map is None:
        realpath_map = {}
    if normcase is None:
        normcase = os.path.normcase
    fake_os = SimpleNamespace(path=SimpleNamespace(
        normpath=os.path.normpath, normcase=normcase,
        isfile=lambda path: path in existing,
        realpath=lambda path: realpath_map.get(path, path)))
    namespace = {'os': fake_os}
    exec(compile(ast.Module(body=[fn], type_ignores=[]),
                 '<workspace>', 'exec'), namespace)
    return namespace['jump_to_synctex_position']


def _fake_document(filename, with_build_system=True, range_end=None):
    events = []
    document = SimpleNamespace(filename=filename, events=events,
                               get_filename=lambda: filename)
    if with_build_system:
        document.build_system = SimpleNamespace(
            set_synctex_position=lambda target, position: (
                events.append(('position', position['line'])) or range_end))
    # 折叠感知定位漏斗：展开光标所在行后居中（见 Document.reveal_cursor）。
    if range_end is None:
        document.reveal_cursor = lambda mode='center': events.append(('scroll',))
    else:
        document.reveal_cursor = (
            lambda mode='center', end_offset=None:
            events.append(('scroll-range', end_offset)))
    return document


def _fake_workspace(documents, open_documents=None):
    '''documents：open_document_by_filename 能返回的文档（已开或可新建）；
    open_documents：workspace.open_documents 里的存活文档，默认与 documents
    一致。两者分离用于模拟僵尸文档（同文件名但已关闭）。'''
    events = []
    if open_documents is None:
        open_documents = list(documents)
    by_name = {document.filename: document for document in documents}

    def open_document_by_filename(filename):
        events.append(('open', filename))
        return by_name.get(filename)

    return SimpleNamespace(
        events=events,
        open_documents=open_documents,
        set_active_document=lambda document: events.append(
            ('activate', document.filename)),
        open_document_by_filename=open_document_by_filename)


class JumpToSynctexPositionTest(unittest.TestCase):
    '''Ctrl+点击 PDF 的反查落点。

    实测过的坑：
    - 同文件：document 是**预览所属**文档（多文件工程里是 root），用户
      可能正停在子文件标签页。只挪光标不切标签页 = 「点了没反应」。
    - 跨文件：显式设了 root 的工程里，子文件 root_is_set=True / is_root=False，
      旧逻辑据此整条丢弃跳转 —— 「在子文件里点击属于 main 的正文」跳不过去。
    - 竞态：反查在后台线程查 synctex（≤5s 超时）后经 idle 投递，期间预览
      所属文档可能已被关闭——僵尸对象不得被 set_active_document。
    - 路径形态：synctex 1.5 实测 Input 恒为绝对路径但可能带 `./` 段；
      symlink / Windows 大小写变体须 realpath / normcase 兜底，否则同一
      文件会开出第二个标签页。
    '''

    def test_same_file_activates_tab_before_positioning(self):
        main = _fake_document('/p/main.tex')
        workspace = _fake_workspace([main])
        _jump_to_synctex_position()(workspace, main,
                                    {'filename': '/p/main.tex', 'line': 42})
        self.assertEqual(workspace.events, [('activate', '/p/main.tex')])
        self.assertEqual(main.events, [('position', 42), ('scroll',)])

    def test_whole_line_fallback_passes_range_end_to_reveal(self):
        main = _fake_document('/p/main.tex', range_end=321)
        workspace = _fake_workspace([main])
        _jump_to_synctex_position()(workspace, main,
                                    {'filename': '/p/main.tex', 'line': 42})
        self.assertEqual(main.events,
                         [('position', 42), ('scroll-range', 321)])

    def test_dot_slash_input_matches_same_file(self):
        # synctex edit 的 Input 实测带 `./` 段（如 /p/./main.tex）：
        # normpath 清理后必须命中同文件分支，而不是落到重开分支。
        main = _fake_document('/p/main.tex')
        workspace = _fake_workspace([main])
        _jump_to_synctex_position({'/p/./main.tex'})(
            workspace, main, {'filename': '/p/./main.tex', 'line': 8})
        self.assertEqual(workspace.events, [('activate', '/p/main.tex')])
        self.assertEqual(main.events, [('position', 8), ('scroll',)])

    def test_case_insensitive_path_hits_same_file(self):
        # Windows 大小写路径变体（normcase 在 POSIX 上是恒等，注入 lower
        # 模拟）：归一后命中同文件分支，不开重复标签。
        main = _fake_document('/p/main.tex')
        workspace = _fake_workspace([main])
        _jump_to_synctex_position({'/p/MAIN.tex'}, normcase=str.lower)(
            workspace, main, {'filename': '/p/MAIN.tex', 'line': 1})
        self.assertEqual(workspace.events, [('activate', '/p/main.tex')])
        self.assertEqual(main.events, [('position', 1), ('scroll',)])

    def test_same_file_via_realpath_fallback(self):
        # 文档经 symlink 打开（记录链接形式路径），synctex 返回真实路径：
        # normpath/normcase 都不同，realpath 必须兜底命中同文件分支。
        main = _fake_document('/p/link/main.tex')
        workspace = _fake_workspace([main])
        _jump_to_synctex_position(
            {'/p/real/main.tex'},
            realpath_map={'/p/link/main.tex': '/p/real/main.tex'})(
                workspace, main, {'filename': '/p/real/main.tex', 'line': 6})
        self.assertEqual(workspace.events, [('activate', '/p/link/main.tex')])
        self.assertEqual(main.events, [('position', 6), ('scroll',)])

    def test_same_file_without_build_system_still_activates(self):
        # 会话恢复的轻量文档可能尚未挂工具链：仍要切标签页 + 滚动到原
        # 光标，只是不定位（与跨文件分支的无工具链行为对称）。
        main = _fake_document('/p/main.tex', with_build_system=False)
        workspace = _fake_workspace([main])
        _jump_to_synctex_position()(workspace, main,
                                    {'filename': '/p/main.tex', 'line': 9})
        self.assertEqual(workspace.events, [('activate', '/p/main.tex')])
        self.assertEqual(main.events, [('scroll',)])

    def test_closed_document_is_reopened_not_activated(self):
        # 僵尸文档（同文件名但已从 open_documents 移除）：不得 activate，
        # 落到按文件名重开的分支——文件还在就重开标签并定位。
        zombie = _fake_document('/p/main.tex')
        child = _fake_document('/p/chapter.tex')
        reopened = _fake_document('/p/main.tex')
        workspace = _fake_workspace([child, reopened], open_documents=[child])
        _jump_to_synctex_position({'/p/main.tex'})(
            workspace, zombie, {'filename': '/p/main.tex', 'line': 5})
        self.assertEqual(zombie.events, [])
        self.assertEqual(workspace.events,
                         [('open', '/p/main.tex'), ('activate', '/p/main.tex')])
        self.assertEqual(reopened.events, [('position', 5), ('scroll',)])

    def test_child_document_jumps_into_root_source(self):
        child = _fake_document('/p/chapter.tex')
        main = _fake_document('/p/main.tex')
        child.root_is_set = True
        child.is_root = False
        workspace = _fake_workspace([child, main])
        _jump_to_synctex_position({'/p/main.tex'})(
            workspace, child, {'filename': '/p/main.tex', 'line': 7})
        # main 已打开：realpath 扫描命中，直接激活 + 定位（不开新标签）。
        self.assertEqual(workspace.events, [('activate', '/p/main.tex')])
        self.assertEqual(main.events, [('position', 7), ('scroll',)])
        self.assertEqual(child.events, [])

    def test_realpath_target_hits_open_document_without_reopen(self):
        # 反查目标是已打开文档的 symlink 形式路径：realpath 扫描必须命中
        # 已打开文档并激活定位——绝不能再 open 出同一文件的第二个标签页。
        child = _fake_document('/p/chapter.tex')
        main = _fake_document('/p/real/main.tex')
        workspace = _fake_workspace([child, main])
        _jump_to_synctex_position(
            {'/p/link/main.tex'},
            realpath_map={'/p/link/main.tex': '/p/real/main.tex'})(
                workspace, child, {'filename': '/p/link/main.tex', 'line': 3})
        self.assertEqual(workspace.events, [('activate', '/p/real/main.tex')])
        self.assertEqual(main.events, [('position', 3), ('scroll',)])

    def test_missing_target_file_is_ignored(self):
        child = _fake_document('/p/chapter.tex')
        workspace = _fake_workspace([child])
        _jump_to_synctex_position()(workspace, child,
                                    {'filename': '/p/gone.tex', 'line': 3})
        self.assertEqual(workspace.events, [])
        self.assertEqual(child.events, [])

    def test_target_without_toolchain_does_not_crash(self):
        child = _fake_document('/p/chapter.tex')
        bare = SimpleNamespace(filename='/p/other.tex',
                               get_filename=lambda: '/p/other.tex')
        # bare 只在 by_name、不在 open_documents：模拟目标未打开、由
        # open_document_by_filename 新建返回。新建对象可能没有
        # build_system（如 synctex 指向 .bib / \lstinputlisting 的 .py）。
        workspace = _fake_workspace([child, bare], open_documents=[child])
        _jump_to_synctex_position({'/p/other.tex'})(
            workspace, child, {'filename': '/p/other.tex', 'line': 1})
        self.assertEqual(workspace.events,
                         [('open', '/p/other.tex'), ('activate', '/p/other.tex')])


def _deliver_backward_sync(extra_namespace=None):
    '''取 preview._deliver_backward_sync 的真实方法体（不 import GTK 栈）。'''
    source = (ROOT / 'setzer/document/preview/preview.py').read_text(
        encoding='utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
              and n.name == '_deliver_backward_sync')
    namespace = dict(extra_namespace or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]),
                 '<preview>', 'exec'), namespace)
    return namespace['_deliver_backward_sync']


class DeliverBackwardSyncTest(unittest.TestCase):
    '''反查投递门控：synctex 查询失败（position None）时不发
    synctex_backward——独立预览窗口监听该码 present 主窗口，没有落点
    就不该把主窗口抢到前台。失败必须交给提示函数（由它按原因决定静默
    还是 toast），不能在这里直接 return。'''

    def _run(self, position):
        events = []
        workspace = SimpleNamespace(
            jump_to_synctex_position=lambda document, pos: events.append(
                ('jump', pos)))
        preview = SimpleNamespace(
            document=object(),
            add_change_code=lambda code: events.append(('code', code)),
            _notify_backward_sync_failed=lambda reason: events.append(
                ('notify', reason)))
        service_locator = SimpleNamespace(get_workspace=lambda: workspace)
        namespace = {'ServiceLocator': service_locator}
        _deliver_backward_sync(namespace)(preview, position,
                                          ('word', 'ctx', 3, 'pdf line'))
        return events

    def test_success_jumps_and_notifies_detached_window(self):
        events = self._run({'filename': '/p/main.tex', 'line': 43})
        self.assertEqual(events[0], ('jump', {'filename': '/p/main.tex',
                                              'line': 42, 'word': 'word',
                                              'context': 'ctx',
                                              'pdf_line_offset': 3,
                                              'pdf_line_text': 'pdf line'}))
        self.assertIn(('code', 'synctex_backward'), events)

    def test_failure_does_not_raise_main_window(self):
        # 不跳转、不发 synctex_backward，只把失败原因交给提示函数。
        self.assertEqual(self._run(None), [('notify', None)])

    def test_failure_reason_is_forwarded(self):
        events = []
        workspace = SimpleNamespace(jump_to_synctex_position=lambda *a: None)
        preview = SimpleNamespace(
            document=object(),
            add_change_code=lambda code: events.append(('code', code)),
            _notify_backward_sync_failed=lambda reason: events.append(
                ('notify', reason)))
        namespace = {'ServiceLocator': SimpleNamespace(get_workspace=lambda: workspace)}
        _deliver_backward_sync(namespace)(preview, None,
                                          ('word', 'ctx', 3, 'pdf line'),
                                          'no-synctex')
        self.assertEqual(events, [('notify', 'no-synctex')])


class OriginsSynthTest(unittest.TestCase):
    '''synth 字形不能当精确 origins 落点。

    实测 PhiTeX 1.0.5 会把 longtable 某些 multicolumn 整段正文标成 synth，
    其 start 落在前一行末尾的 `\\` 上；旧行为照此跳转稳定偏到上一行，
    且绕过了 synctex 的文本修复链。synth 命中必须返回 None 走回退路径。
    '''

    def load(self, name):
        source = ROOT / BUILD_SYSTEM
        tree = ast.parse(source.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'BuildSystem')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
        from setzer.helpers import viewer_protocol
        namespace = {'viewer_protocol': viewer_protocol}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source),
                     'exec'), namespace)
        return namespace[name]

    def holder(self, glyphs):
        holder = SimpleNamespace(
            _request_origins_sync=lambda page: (glyphs, ['main.tex']),
            _origin_position=lambda glyph, files: {
                'filename': '/p/main.tex', 'name': 'main.tex', 'line': 2},
            _origin_text=lambda name: 'x\nabcdef\n')
        return holder

    def test_synth_glyph_is_rejected(self):
        glyph = {'file': 0, 'start': 14068, 'end': 14070, 'synth': True,
                 'x': 10.0, 'y': 10.0}
        query = self.load('query_origin_position')
        self.assertIsNone(query(self.holder([glyph]), 0, 12.5, 7.0))

    def test_real_glyph_keeps_position_and_column(self):
        glyph = {'file': 0, 'start': 5, 'end': 6, 'synth': False,
                 'x': 10.0, 'y': 10.0}
        query = self.load('query_origin_position')
        position = query(self.holder([glyph]), 0, 12.5, 7.0)
        self.assertEqual(position['line'], 2)
        self.assertEqual(position['column'], 3)
        self.assertEqual(position['line_text'], 'abc')

    def test_rect_query_skips_synth_glyphs(self):
        glyphs = [
            {'file': 0, 'start': 2, 'end': 3, 'synth': False,
             'x': 20.0, 'y': 20.0},
            {'file': 0, 'start': 8, 'end': 9, 'synth': True,
             'x': 30.0, 'y': 30.0},
        ]
        query = self.load('query_origin_positions_in_rect')
        positions = query(self.holder(glyphs), 0, (0, 0, 100, 100))
        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]['line'], 2)
        self.assertEqual(positions[0]['x'], 20.0)


if __name__ == '__main__':
    unittest.main()
