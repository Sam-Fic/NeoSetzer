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

'''pdf_annotation_mapper 单测（mock synctex 查询，不跑 subprocess）。

契约：
  - 文字拖选 → 首末反查行范围（整行）；任一端点在块内 → 升级整块；
    focus 优先 Column/Offset 源码子串（kind='source'），退化 PDF 文本
    （kind='pdf-text'）。
  - 块/图片 → center 反查 → 整块；focus 为块内渲染文本。
  - 跨文件（被 include 的子文件）磁盘读；反查全失败 → None。
  - block_pdf_rect：synctex view 的 v 为 y-up 底边 → top-down y1=v-height；
    只取本页矩形并集，跳过空行/注释行/纯边界行；浮动体并入相邻整图。
  - resolve_block：块矩形须覆盖点击点，否则空间降级搜索附近块
    （图片内部等 synctex 无记录区域反查会落在块外行）。
  - 表格/显示数学视觉矩形：字形聚行 + 点击种子连通扩展出 band；
    源块归属用可靠锚行（edit 反查 + view 盒几何校验）往下源码/页面
    顺序步进对应，防 edit 反查落邻块（实测 cases 反查到 matrix）。
'''

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    from setzer.ai_fix import pdf_annotation_mapper as mapper
    from setzer.ai_fix import source_blocks
except (ImportError, ValueError) as error:  # pdf_annotation_mapper 依赖 Poppler
    mapper = source_blocks = None
    _IMPORT_ERROR = error


def setUpModule():
    if mapper is None:
        raise unittest.SkipTest('PyGObject/Poppler unavailable: %s' % _IMPORT_ERROR)


class FakeBuildSystem:
    def correct_synctex_line(self, line0, pdf_line_text, source_lines=None):
        return line0  # 非 PhiTeX：恒等


class FakePhitexBuildSystem(FakeBuildSystem):
    def _phitex_synctex_lines_unreliable(self):
        return True


class FakeDocument:
    def __init__(self, filename='/p/main.tex'):
        self.filename = filename
        self.build_system = FakeBuildSystem()

    def get_filename(self):
        return self.filename


def pos(filename='/p/main.tex', line=1, column=None, offset=None):
    return {'filename': filename, 'line': line, 'column': column, 'offset': offset}


def text_extra(point_a=(0, 10, 20), point_b=(0, 50, 20),
               line_text_a='', line_text_b=''):
    return {'point_a': point_a, 'point_b': point_b,
            'line_text_a': line_text_a, 'line_text_b': line_text_b}


def run_map(document, payload, extra, positions, lines=None,
            pdf='/p/main.pdf', tex='/p/main.tex'):
    '''_map_sync + mock 反查。positions 为逐次 query_source_position 返回值。'''
    with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                           return_value='/cache'), \
            mock.patch.object(mapper.synctex_query, 'synctex_directory_for',
                              return_value='/cache'), \
            mock.patch.object(mapper.synctex_query, 'query_source_position',
                              side_effect=positions), \
            mock.patch.object(mapper, '_read_file_lines',
                              return_value=lines or []):
        return mapper._map_sync(document, payload, extra, pdf, tex, lines)


class TextSelectionTest(unittest.TestCase):

    LINES = ['alpha beta gamma\n', 'second line\n']

    def test_whole_line_with_source_focus_substring(self):
        payload = {'kind': 'text', 'text': 'beta'}
        result = run_map(FakeDocument(), payload, text_extra(),
                         [pos(line=1, offset=6), pos(line=1, offset=9)],
                         lines=self.LINES)
        self.assertEqual(result['start_line'], 1)
        self.assertEqual(result['end_line'], 1)
        self.assertEqual(result['focus_text'], 'beta')
        self.assertEqual(result['focus_kind'], 'source')
        self.assertEqual(result['filename'], '/p/main.tex')

    def test_multiline_focus_joins_source_lines(self):
        payload = {'kind': 'text', 'text': 'beta gamma second'}
        result = run_map(FakeDocument(), payload, text_extra(),
                         [pos(line=1, offset=6), pos(line=2, offset=5)],
                         lines=self.LINES)
        self.assertEqual((result['start_line'], result['end_line']), (1, 2))
        self.assertEqual(result['focus_text'], 'beta gamma\nsecond')
        self.assertEqual(result['focus_kind'], 'source')

    def test_endpoint_inside_block_upgrades_to_whole_block(self):
        lines = ['intro\n', '\\begin{equation}\n', 'E = mc^2\n',
                 '\\end{equation}\n', 'outro\n']
        payload = {'kind': 'text', 'text': 'mc'}
        result = run_map(FakeDocument(), payload, text_extra(),
                         [pos(line=3, offset=4), pos(line=3, offset=5)],
                         lines=lines)
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        self.assertEqual(result['focus_text'], 'mc')

    def test_missing_offsets_fall_back_to_pdf_text(self):
        payload = {'kind': 'text', 'text': 'rendered words'}
        result = run_map(FakeDocument(), payload, text_extra(),
                         [pos(line=1), pos(line=1)], lines=self.LINES)
        self.assertEqual(result['focus_text'], 'rendered words')
        self.assertEqual(result['focus_kind'], 'pdf-text')

    def test_one_endpoint_missing_uses_the_other(self):
        payload = {'kind': 'text', 'text': 'x'}
        result = run_map(FakeDocument(), payload, text_extra(),
                         [None, pos(line=2, offset=0)], lines=self.LINES)
        self.assertEqual((result['start_line'], result['end_line']), (2, 2))

    def test_both_endpoints_missing_returns_none(self):
        payload = {'kind': 'text', 'text': 'x'}
        self.assertIsNone(run_map(FakeDocument(), payload, text_extra(),
                                  [None, None], lines=self.LINES))

    def test_cross_file_reads_from_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            child = os.path.join(tmp, 'child.tex')
            with open(child, 'w', encoding='utf-8') as f:
                f.write('child line one\nchild line two\n')
            payload = {'kind': 'text', 'text': 'one'}
            # 活动文档是 main.tex，反查落在子文件 → 磁盘读而非活动快照
            # （不 mock _read_file_lines，走真实磁盘读）。
            with mock.patch.object(mapper.synctex_query,
                                   'synctex_directory_for_source',
                                   return_value='/cache'), \
                    mock.patch.object(mapper.synctex_query,
                                      'query_source_position',
                                      side_effect=[pos(filename=child, line=1, offset=11),
                                                   pos(filename=child, line=1, offset=13)]):
                result = mapper._map_sync(FakeDocument('/p/main.tex'), payload,
                                          text_extra(), '/p/main.pdf',
                                          '/p/main.tex', ['main snapshot\n'])
        self.assertEqual(result['filename'], child)
        self.assertEqual(result['focus_text'], 'one')
        self.assertEqual(result['focus_kind'], 'source')

    def test_phitex_line_correction_is_applied(self):
        document = FakeDocument()
        document.build_system = mock.Mock()
        document.build_system.correct_synctex_line.return_value = 1  # 0-based
        payload = {'kind': 'text', 'text': 'x'}
        result = run_map(document, payload,
                         text_extra(line_text_a='second line',
                                    line_text_b='second line'),
                         [pos(line=5), pos(line=5)], lines=self.LINES)
        self.assertEqual((result['start_line'], result['end_line']), (2, 2))
        document.build_system.correct_synctex_line.assert_called()


class AreaSelectionTest(unittest.TestCase):

    def test_text_uses_first_and_last_rect_centers_and_focus(self):
        payload = {
            'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
            'center': (50, 50),
            'line_rects': [(10, 10, 30, 20), (10, 60, 40, 70)],
            'image_rects': [], 'text': 'first second',
        }
        extra = {'line_texts': ['first', 'second'], 'area_text': 'first second',
                 'glyph_rects': [], 'image_rects': []}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=[pos(line=2), pos(line=4)]) as query, \
                mock.patch.object(mapper, '_read_file_lines',
                                  return_value=['one\n', 'two\n', 'three\n', 'four\n']):
            result = mapper._map_sync(
                FakeDocument(), payload, extra, '/p/main.pdf', '/p/main.tex', None)
        points = [(call.args[1], call.args[2], call.args[3])
                  for call in query.call_args_list]
        self.assertEqual(points[0], (1, 20.0, 15.0))
        self.assertEqual(points[1], (1, 25.0, 65.0))
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        self.assertEqual(result['focus_text'], 'first second')
        self.assertEqual(result['focus_kind'], 'pdf-text')

    def test_text_endpoint_expands_to_whole_block(self):
        lines = ['intro\n', '\\begin{equation}\n', 'E=mc^2\n',
                 '\\end{equation}\n', 'outro\n']
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 50, 50),
                   'center': (25, 25), 'line_rects': [(5, 5, 20, 15)],
                   'image_rects': [], 'text': 'E=mc^2'}
        result = run_map(FakeDocument(), payload,
                         {'line_texts': ['E=mc^2'], 'area_text': 'E=mc^2'},
                         [pos(line=3)], lines=lines)
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))

    def test_mixed_text_and_image_merges_source_ranges(self):
        lines = ['\\begin{figure}\n', '\\includegraphics{x}\n',
                 '\\end{figure}\n', 'paragraph\n']
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
                   'center': (50, 50), 'line_rects': [(10, 10, 30, 20)],
                   'image_rects': [(10, 40, 80, 90)], 'text': 'caption'}
        resolved = {'filename': '/p/main.tex', 'start_line': 1, 'end_line': 3,
                    'kind': 'block', 'env': 'figure', 'rect': (10, 40, 80, 90)}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=[pos(line=4), pos(line=2)]), \
                mock.patch.object(mapper, '_read_file_lines', return_value=lines), \
                mock.patch.object(mapper, 'resolve_block', return_value=resolved):
            result = mapper._map_sync(
                FakeDocument(), payload, {'area_text': 'caption'},
                '/p/main.pdf', '/p/main.tex', None)
        self.assertEqual((result['start_line'], result['end_line']), (1, 4))

    def test_cross_file_hits_fail_instead_of_writing_wrong_annotation(self):
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
                   'center': (50, 50),
                   'line_rects': [(10, 10, 30, 20), (10, 60, 30, 70)],
                   'image_rects': [], 'text': 'x'}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=[pos(filename='/p/a.tex', line=1),
                                            pos(filename='/p/b.tex', line=1)]), \
                mock.patch.object(mapper, '_read_file_lines',
                                  return_value=['a\n']):
            result = mapper._map_sync(
                FakeDocument(), payload, {'area_text': 'x'},
                '/p/main.pdf', '/p/main.tex', None)
        self.assertIsNone(result)

    def test_empty_area_uses_single_vector_center_fallback(self):
        payload = {'kind': 'area', 'page': 2, 'rect': (10, 20, 50, 80),
                   'center': (30, 50), 'line_rects': [], 'image_rects': []}
        resolved = {'filename': '/p/main.tex', 'start_line': 2, 'end_line': 4,
                    'kind': 'environment', 'env': 'tikzpicture',
                    'rect': (10, 20, 80, 90)}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=3)) as query, \
                mock.patch.object(mapper, 'resolve_block', return_value=resolved):
            result = mapper._map_sync(
                FakeDocument(), payload, {}, '/p/main.pdf', '/p/main.tex', ['x\n'])
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        query.assert_called_once_with('/p/main.pdf', 3, 30.0, 50.0, mock.ANY)

    def test_vector_without_source_hint_does_not_guess(self):
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
                   'center': (30, 50), 'line_rects': [], 'image_rects': []}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=None), \
                mock.patch.object(mapper, 'resolve_block') as resolve:
            result = mapper._map_sync(
                FakeDocument(), payload, {}, '/p/main.pdf', '/p/main.tex', ['x\n'])
        self.assertIsNone(result)
        resolve.assert_not_called()

    def test_vector_center_outside_resolved_block_is_rejected(self):
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
                   'center': (30, 50), 'line_rects': [], 'image_rects': []}
        resolved = {'filename': '/p/main.tex', 'start_line': 2, 'end_line': 4,
                    'kind': 'environment', 'env': 'equation',
                    'rect': (100, 200, 180, 240)}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=3)), \
                mock.patch.object(mapper, 'resolve_block', return_value=resolved):
            result = mapper._map_sync(
                FakeDocument(), payload, {}, '/p/main.pdf', '/p/main.tex', ['x\n'])
        self.assertIsNone(result)

    def test_vector_fallback_never_accepts_prose_paragraph(self):
        payload = {'kind': 'area', 'page': 0, 'rect': (0, 0, 100, 100),
                   'center': (30, 50), 'line_rects': [], 'image_rects': []}
        resolved = {'filename': '/p/main.tex', 'start_line': 1, 'end_line': 1,
                    'kind': 'paragraph', 'env': None,
                    'rect': (10, 20, 180, 240)}
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=1)), \
                mock.patch.object(mapper, 'resolve_block', return_value=resolved):
            result = mapper._map_sync(
                FakeDocument(), payload, {}, '/p/main.pdf', '/p/main.tex', ['x\n'])
        self.assertIsNone(result)


class BlockSelectionTest(unittest.TestCase):

    LINES = ['\\begin{figure}\n', '\\includegraphics{a}\n', '\\end{figure}\n']

    def test_block_center_maps_to_whole_environment(self):
        payload = {'kind': 'block', 'page': 0, 'rect': (10, 20, 100, 80),
                   'center': (55, 50)}
        extra = {'focus_text': 'rendered block text', 'pdf_line_text': ''}
        result = run_map(FakeDocument(), payload, extra,
                         [pos(line=2)], lines=self.LINES)
        self.assertEqual((result['start_line'], result['end_line']), (1, 3))
        self.assertEqual(result['focus_text'], 'rendered block text')
        self.assertEqual(result['focus_kind'], 'block')

    def test_image_without_text_uses_placeholder(self):
        payload = {'kind': 'image', 'page': 0, 'rect': (10, 20, 100, 80),
                   'center': (55, 50)}
        extra = {'focus_text': '(image block)', 'pdf_line_text': ''}
        result = run_map(FakeDocument(), payload, extra,
                         [pos(line=2)], lines=self.LINES)
        self.assertEqual(result['focus_text'], '(image block)')
        self.assertEqual(result['focus_kind'], 'block')

    def test_block_query_failure_returns_none(self):
        payload = {'kind': 'block', 'page': 0, 'rect': (0, 0, 1, 1),
                   'center': (0.5, 0.5)}
        self.assertIsNone(run_map(FakeDocument(), payload, {}, [None],
                                  lines=self.LINES))

    def test_payload_with_source_block_reused_without_query(self):
        # 块吸附已解析出源码块 → 直接复用，不再二次反查（与高亮框
        # 对应的块严格一致）。
        payload = {'kind': 'block', 'page': 0, 'rect': (10, 20, 100, 80),
                   'center': (55, 50), 'filename': '/p/chapter.tex',
                   'start_line': 4, 'end_line': 9}
        extra = {'focus_text': 'block text'}
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position') as query:
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', None)
        query.assert_not_called()
        self.assertEqual(result['filename'], '/p/chapter.tex')
        self.assertEqual((result['start_line'], result['end_line']), (4, 9))
        self.assertEqual(result['focus_kind'], 'block')

    def test_line_hit_falls_back_spatially(self):
        # 整图同步命中路径（payload 无源码信息）：反查落在块外行 →
        # 空间降级搜索覆盖点击点的附近块。
        lines = ['text\n', '\\begin{figure}\n', '\\includegraphics{a}\n',
                 '\\caption{cap}\n', '\\end{figure}\n', 'more\n']
        payload = {'kind': 'image', 'page': 0, 'rect': (90, 30, 190, 100),
                   'center': (140, 60)}
        extra = {'focus_text': '(image block)',
                 'image_rects': [(90, 30, 190, 88)]}
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=6)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[caption]):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', lines)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 5))
        self.assertEqual(result['focus_kind'], 'block')


class ImageLineFallbackTest(unittest.TestCase):
    '''图片不在浮动体环境内（minipage + \\captionof 等）：源码侧无块可
    归属，反查与空间降级全落空，按图片矩形几何认 \\includegraphics 行。'''

    LINES = ['text\n',
             '\\begin{minipage}{\\textwidth}\n',
             '\\includegraphics[width=0.99\\textwidth]{figures/f1.png}\n',
             '\\captionof{figure}{cap}\n',
             '\\end{minipage}\n',
             'more\n']

    IMAGE_RECT = (100, 200, 500, 600)

    @staticmethod
    def _image_box():
        # synctex view 盒：v 为 top-down 底边（y2），top-down y1 = v-height。
        return {'page': 1, 'h': 100, 'v': 600, 'width': 400, 'height': 400}

    def _rects_for_image_line(self, tex, pdf, ln, directory):
        return [self._image_box()] if ln == 3 else []

    def test_image_in_minipage_maps_to_includegraphics_line(self):
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        extra = {'focus_text': '(image block)'}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=3)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self._rects_for_image_line):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))
        self.assertEqual(result['filename'], '/p/main.tex')
        self.assertEqual(result['focus_text'], '(image block)')
        self.assertEqual(result['focus_kind'], 'block')

    def test_image_query_failure_uses_image_geometry(self):
        # 图片内部 synctex 无记录：反查直接落空，仍按几何认行。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        extra = {'focus_text': '(image block)'}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=None), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self._rects_for_image_line):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))

    def test_image_geometry_mismatch_returns_none(self):
        # 行盒与图片矩形不吻合（同一行记录的是别处的小盒）→ 不猜。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        elsewhere = {'page': 1, 'h': 0, 'v': 100, 'width': 50, 'height': 50}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=None), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[elsewhere]):
            result = mapper._map_sync(FakeDocument(), payload, {},
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNone(result)

    def test_block_kind_query_failure_still_returns_none(self):
        # kind='block' 的矩形可能是公式/表格，不按图片几何猜。
        payload = {'kind': 'block', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=None), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self._rects_for_image_line):
            result = mapper._map_sync(FakeDocument(), payload, {},
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNone(result)

    def test_image_edit_sampling_used_when_view_boxes_missing(self):
        # view 不给图片行盒（个别引擎）：矩形内 edit 采样认行。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        extra = {'focus_text': '(image block)'}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=3)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))

    def test_image_edit_sampling_ignores_other_file_hits(self):
        # 反查落在别的文件（图片在 include 子文件）：不拿本文件行号硬套。
        lines = ['text\n', '\\includegraphics{a.png}\n']
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(filename='/p/child.tex',
                                                   line=2)):
            ln = mapper._image_source_line(self.IMAGE_RECT, lines, 0,
                                           '/p/main.tex', '/p/main.pdf',
                                           '/cache')
        self.assertIsNone(ln)

    def test_image_line_inside_figure_expands_to_block(self):
        lines = ['\\begin{figure}\n', '\\includegraphics{a.png}\n',
                 '\\caption{cap}\n', '\\end{figure}\n']
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[self._image_box()]):
            mapped = mapper._image_block_mapping(
                self.IMAGE_RECT, 0, '/p/main.tex', lines, '/p/main.pdf',
                '/cache')
        self.assertEqual((mapped['start_line'], mapped['end_line']), (1, 4))

    def test_commented_includegraphics_is_skipped(self):
        lines = ['% \\includegraphics{old.png}\n',
                 '\\includegraphics{new.png}\n']
        queried = []

        def fake(tex, pdf, ln, directory):
            queried.append(ln)
            return [self._image_box()]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake):
            ln = mapper._image_source_line(self.IMAGE_RECT, lines, 0,
                                           '/p/main.tex', '/p/main.pdf',
                                           '/cache')
        self.assertEqual(ln, 2)
        self.assertEqual(queried, [2])

    def test_caption_line_hit_maps_to_includegraphics_above(self):
        # PhiTeX：图片行无 synctex 记录，反查落到图下方 caption 行 → 向上认图。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        extra = {'focus_text': '(image block)', 'glyph_rects': []}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=4)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))

    def test_caption_glyph_row_used_when_edit_lands_inside_image(self):
        # 图片内部反查落空（None）：图下方字形行反查到 caption → 向上认图。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        # 图片下缘 600 之下的一行 caption 字形（横向与图片重叠）。
        extra = {'focus_text': '(image block)',
                 'glyph_rects': [(100, 610, 400, 620)]}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=[None, pos(line=4)]), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))

    def test_line_above_stops_at_environment_end(self):
        # 反查落在 minipage 之后（\end{ 之上）→ 不跨环境认到上一张图。
        payload = {'kind': 'image', 'page': 0, 'rect': self.IMAGE_RECT,
                   'center': (300, 400)}
        extra = {'focus_text': '(image block)', 'glyph_rects': []}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=6)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNone(result)

    def test_area_image_anchor_falls_back_to_includegraphics_line(self):
        payload = {'kind': 'area', 'page': 0, 'rect': (90, 190, 510, 610),
                   'center': (300, 400), 'line_rects': [],
                   'image_rects': [self.IMAGE_RECT], 'text': ''}
        extra = {'line_texts': [], 'area_text': '', 'glyph_rects': [],
                 'image_rects': [self.IMAGE_RECT]}
        with mock.patch.object(mapper.synctex_query,
                               'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=3)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self._rects_for_image_line):
            result = mapper._map_sync(FakeDocument(), payload, extra,
                                      '/p/main.pdf', '/p/main.tex', self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 3))
        self.assertEqual(result['focus_kind'], 'block')


class BlockPdfRectTest(unittest.TestCase):

    def test_union_bbox_top_down_and_page_filter(self):
        lines = ['a\n', 'b\n']
        rects = [
            {'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10},
            {'page': 1, 'h': 30, 'v': 90, 'width': 40, 'height': 10},
            {'page': 2, 'h': 0, 'v': 500, 'width': 10, 'height': 10},  # 它页忽略
        ]
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=rects):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 2, lines, '/cache')
        # v 为 y-up 底边：top-down y1 = v - height。
        self.assertEqual(rect, (10, 80, 70, 100))

    def test_skips_blank_and_comment_lines(self):
        lines = ['\n', '% comment\n', 'real\n']
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]) as query:
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines, '/cache')
        self.assertIsNone(rect)
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args[0][2], 3)  # 只查了第 3 行

    def test_no_rectangles_returns_none(self):
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]):
            self.assertIsNone(mapper.block_pdf_rect(
                '/p/main.tex', '/p/main.pdf', '/p/main.tex', 0, 1, 1,
                ['x\n'], '/cache'))

    def test_skips_pure_boundary_lines(self):
        # 纯边界行的 synctex 记录常是周围段落盒，不得混入并集。
        lines = ['\\begin{figure}[h]\n', '\\centering\n',
                 '\\caption{cap}\n', '\\end{figure}\n']
        paragraph = {'page': 1, 'h': 0, 'v': 500, 'width': 340, 'height': 20}
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}

        def fake_query(tex, pdf, ln, directory):
            return [paragraph] if ln in (1, 4) else [caption]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake_query) as query:
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 4, lines,
                                         '/cache', env='figure')
        self.assertEqual(rect, (100, 90, 180, 100))
        queried = [c[0][2] for c in query.call_args_list]
        self.assertNotIn(1, queried)
        self.assertNotIn(4, queried)

    def test_inline_boundary_content_not_skipped(self):
        # 行内混有正文内容（单行 tabular）不属纯边界行，照常查询。
        lines = ['\\begin{tabular}{ll} a & b \\end{tabular}\n']
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=rects) as query:
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 1, lines,
                                         '/cache', env='tabular')
        self.assertEqual(rect, (10, 90, 50, 100))
        self.assertEqual(query.call_count, 1)

    def test_float_env_merges_adjacent_image(self):
        lines = ['\\begin{figure}\n', '\\includegraphics{a}\n',
                 '\\caption{cap}\n', '\\end{figure}\n']
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        image = (90, 30, 190, 88)  # caption 上方 2pt，水平有交集
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[caption]):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 4, lines,
                                         '/cache', env='figure',
                                         image_rects=[image])
        self.assertEqual(rect, (90, 30, 190, 100))

    def test_float_env_ignores_distant_image(self):
        lines = ['\\begin{figure}\n', '\\caption{cap}\n', '\\end{figure}\n']
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        far_image = (90, 300, 190, 380)  # 垂直相距远超容差
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[caption]):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines,
                                         '/cache', env='figure',
                                         image_rects=[far_image])
        self.assertEqual(rect, (100, 90, 180, 100))

    def test_non_float_env_does_not_merge_image(self):
        lines = ['\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']
        box = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[box]):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines,
                                         '/cache', env='equation',
                                         image_rects=[(90, 30, 190, 88)])
        self.assertEqual(rect, (100, 90, 180, 100))

    def test_skips_label_lines(self):
        # \label 行的 synctex 记录是公式上方正文行的整段宽盒（实测），
        # 混入并集会把块矩形拉到上方正文行，导致正文点击误吸到公式。
        lines = ['\\begin{equation}\n', '\\label{eq:x}\n', 'x=1\n',
                 '\\end{equation}\n']
        paragraph = {'page': 1, 'h': 0, 'v': 500, 'width': 340, 'height': 20}
        content = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}

        def fake_query(tex, pdf, ln, directory):
            return [paragraph] if ln == 2 else [content]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake_query) as query:
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 4, lines,
                                         '/cache', env='equation')
        self.assertEqual(rect, (100, 90, 180, 100))
        queried = [c[0][2] for c in query.call_args_list]
        self.assertNotIn(2, queried)

    def test_numbered_math_merges_end_line_number_box(self):
        # 公式编号在右缘页边处，内容行盒盖不到；\end{行} 的全宽盒
        # （含编号）与内容区同高，并入后块矩形覆盖编号区。
        lines = ['\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']
        content = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        full_width = {'page': 1, 'h': 50, 'v': 100, 'width': 290, 'height': 10}
        paragraph = {'page': 1, 'h': 0, 'v': 500, 'width': 340, 'height': 20}

        def fake_query(tex, pdf, ln, directory):
            if ln == 3:
                return [full_width, paragraph]
            return [content]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake_query):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines,
                                         '/cache', env='equation')
        # 全宽盒并入（x 扩到 50..340）；远处段落盒不垂直重叠，排除。
        self.assertEqual(rect, (50, 90, 340, 100))

    def test_numbered_math_ignores_non_overlapping_end_boxes(self):
        lines = ['\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']
        content = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        above = {'page': 1, 'h': 0, 'v': 500, 'width': 340, 'height': 20}

        def fake_query(tex, pdf, ln, directory):
            return [above] if ln == 3 else [content]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake_query):
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines,
                                         '/cache', env='equation')
        self.assertEqual(rect, (100, 90, 180, 100))

    def test_starred_math_does_not_merge_number_box(self):
        # equation* 无编号：不查 end 行全宽盒，避免无谓放宽块矩形。
        lines = ['\\begin{equation*}\n', 'x=1\n', '\\end{equation*}\n']
        content = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        full_width = {'page': 1, 'h': 50, 'v': 100, 'width': 290, 'height': 10}

        def fake_query(tex, pdf, ln, directory):
            return [full_width] if ln == 3 else [content]

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=fake_query) as query:
            rect = mapper.block_pdf_rect('/p/main.tex', '/p/main.pdf',
                                         '/p/main.tex', 0, 1, 3, lines,
                                         '/cache', env='equation*')
        self.assertEqual(rect, (100, 90, 180, 100))
        queried = [c[0][2] for c in query.call_args_list]
        self.assertNotIn(3, queried)


class ResolveBlockTest(unittest.TestCase):

    LINES = ['\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']

    def resolve(self, positions, rects, document=None, x=30, y=95,
                image_rects=()):
        document = document or FakeDocument()
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=positions), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=rects):
            return mapper.resolve_block(document, '/p/main.pdf', 0, x, y,
                                        active_lines=self.LINES,
                                        image_rects=image_rects)

    def test_resolves_block_with_union_rect(self):
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        result = self.resolve([pos(line=2)], rects)
        self.assertEqual(result['filename'], '/p/main.tex')
        self.assertEqual((result['start_line'], result['end_line']), (1, 3))
        self.assertEqual(result['kind'], 'environment')
        self.assertEqual(result['env'], 'equation')
        self.assertEqual(result['rect'], (10, 90, 50, 100))

    def test_click_below_box_within_vertical_pad_accepted(self):
        # synctex 盒比视觉块小（分数下缘/glue 不在盒内）：盒下沿 4pt 内接受。
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=30, y=103)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (1, 3))

    def test_click_in_gap_between_blocks_not_snapped(self):
        # 块间空隙实测 ~10pt：垂直容差只放 4pt，间隙点击不误吸邻块。
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=30, y=108)
        self.assertIsNone(result)

    def test_click_horizontally_outside_within_pad_accepted(self):
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=60, y=95)
        self.assertIsNotNone(result)

    def test_tabular_right_column_click_accepted(self):
        # synctex 只记录部分列（实测两列 tabular 只有左列有记录）：
        # 右列点击反查到块外行，降级搜索的块矩形只盖左列，
        # 表格类环境垂直在块内即接受。
        lines = ['\\begin{tabular}{|c|c|}\n', '\\hline\n',
                 'alpha & beta \\\\\n', '\\hline\n', '\\end{tabular}\n']
        left_col = {'page': 1, 'h': 236, 'v': 281, 'width': 78, 'height': 24}
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=6)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[left_col]):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          400, 270, active_lines=lines)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (1, 5))
        self.assertEqual(result['env'], 'tabular')

    def test_tabular_click_below_block_not_accepted(self):
        # 表格特例只放宽水平：垂直远离块仍不吸附。
        lines = ['\\begin{tabular}{|c|c|}\n', 'alpha & beta \\\\\n',
                 '\\end{tabular}\n']
        left_col = {'page': 1, 'h': 236, 'v': 281, 'width': 78, 'height': 24}
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=4)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[left_col]):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          400, 320, active_lines=lines)
        self.assertIsNone(result)

    def test_equation_number_region_click_accepted(self):
        # 点击右缘公式编号：反查返回 \end{equation}（块内），但内容行
        # 盒盖不到编号区；end 行全宽盒并入后接受。
        content = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        full_width = {'page': 1, 'h': 50, 'v': 100, 'width': 290, 'height': 10}

        def fake_query(tex, pdf, ln, directory):
            return [full_width] if ln == 3 else [content]

        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=3)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=fake_query):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          300, 95, active_lines=self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (1, 3))
        self.assertEqual(result['rect'], (50, 90, 340, 100))

    def test_math_env_left_margin_click_accepted(self):
        # 显示数学居中排版、两侧是页边空白：水平放宽，左边距点击
        # （反查命中块内行）也吸附。
        rects = [{'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=20, y=95)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (1, 3))

    def test_math_env_vertical_outside_not_accepted(self):
        # 水平放宽不改变垂直判定：远离块的点击不吸附。
        rects = [{'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=20, y=108)
        self.assertIsNone(result)

    def test_displaymath_env_none_horizontally_relaxed(self):
        # displaymath（\[...\]/$$...$$）无环境名，env=None 同样放宽。
        self.assertTrue(mapper._block_accepts((10, 90, 50, 100), 300, 95, None))
        self.assertFalse(mapper._block_accepts((10, 90, 50, 100), 300, 108, None))

    def test_fallback_window_covers_distant_return_line(self):
        # 公式间隙点击 synctex 可能返回很远的行（实测 \end{document}）：
        # 降级窗口要能盖到近百行外的块。
        lines = self.LINES + ['text\n'] * 110
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=rects):
            fallback = mapper._fallback_block_at(
                lines, 100, 0, 30, 95, '/p/main.tex', '/p/main.pdf',
                '/cache', ())
        self.assertIsNotNone(fallback)
        self.assertEqual((fallback[0], fallback[1]), (1, 3))

    def test_click_outside_block_rect_falls_back_spatially(self):
        # 反查命中块 A 但 A 的 synctex 盒不含点击点（实测：公式间隙
        # 反查到的行，其盒是别处段落）：降级搜索真正覆盖点击点的块 B。
        lines = ['\\begin{equation}\n', 'x=1\n', '\\end{equation}\n',
                 'text\n', '\\begin{figure}\n', '\\caption{cap}\n',
                 '\\end{figure}\n']
        equation = {'page': 1, 'h': 10, 'v': 410, 'width': 40, 'height': 10}
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}

        def fake_query(tex, pdf, ln, directory):
            if ln == 2:
                return [equation]
            if ln == 6:
                return [caption]
            return []

        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=2)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=fake_query):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          140, 95, active_lines=lines)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (5, 7))
        self.assertEqual(result['env'], 'figure')
        self.assertEqual(result['rect'], (100, 90, 180, 100))

    def test_click_on_line_outside_block_falls_back_to_nearby_block(self):
        # 图片内部点击：synctex 返回块外行（expand 得 'line'），降级
        # 搜索附近块；figure 块矩形并入整图后覆盖点击点。
        lines = ['text\n', '\\begin{figure}\n', '\\includegraphics{a}\n',
                 '\\caption{cap}\n', '\\end{figure}\n', 'more\n']
        caption = {'page': 1, 'h': 100, 'v': 100, 'width': 80, 'height': 10}
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=6)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[caption]):
            result = mapper.resolve_block(
                FakeDocument(), '/p/main.pdf', 0, 140, 60,
                active_lines=lines, image_rects=[(90, 30, 190, 88)])
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 5))
        self.assertEqual(result['env'], 'figure')
        self.assertEqual(result['rect'], (90, 30, 190, 100))

    def test_fallback_no_covering_block_returns_none(self):
        # 降级候选块矩形都不含点击点 → 不吸附（纯文本点击）。
        rects = [{'page': 1, 'h': 10, 'v': 100, 'width': 40, 'height': 10}]
        result = self.resolve([pos(line=2)], rects, x=500, y=500)
        self.assertIsNone(result)

    def test_plain_line_click_returns_none(self):
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=1)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          5, 5, active_lines=['plain text\n'])
        self.assertIsNone(result)

    def test_query_failure_returns_none(self):
        self.assertIsNone(self.resolve([None], []))


class GlyphRowsTest(unittest.TestCase):

    def test_merge_overlapping_rows(self):
        rects = [(10, 10, 20, 20), (15, 12, 30, 22), (40, 30, 50, 40)]
        self.assertEqual(mapper._glyph_rows(rects),
                         [(10, 10, 30, 22), (40, 30, 50, 40)])

    def test_zero_height_and_inverted_boxes_skipped(self):
        # 倒置盒跳过；零高标点盒保留为独立行（聚行时靠 0.5 容差并入）。
        rects = [(5, 30, 8, 30), (0, 5, 1, 4), (10, 10, 20, 20)]
        self.assertEqual(mapper._glyph_rows(rects),
                         [(10, 10, 20, 20), (5, 30, 8, 30)])

    def test_unsorted_input_sorted_by_y(self):
        rects = [(40, 30, 50, 40), (10, 10, 20, 20)]
        self.assertEqual(mapper._glyph_rows(rects),
                         [(10, 10, 20, 20), (40, 30, 50, 40)])


class GlyphBandTest(unittest.TestCase):

    RECTS = [(10, 10, 100, 20),          # 上文文本行
             (50, 32, 150, 42), (60, 46, 140, 56),   # 公式两行（隙 4）
             (200, 58, 260, 68),         # 垂直隙 2 但水平不重叠的旁行
             (50, 80, 150, 90)]          # 隙 24 的下一块

    def test_seed_expands_connected_rows_only(self):
        band = mapper._glyph_band(self.RECTS, 100, 37)
        self.assertEqual(band, (48, 30, 152, 58))

    def test_large_gap_stops_expansion(self):
        band = mapper._glyph_band(self.RECTS, 100, 85)
        self.assertEqual(band, (48, 78, 152, 92))

    def test_nearest_seed_within_small_gap(self):
        # 公式行隙点击（dy=4）吸到最近行。
        band = mapper._glyph_band(self.RECTS, 100, 60)
        self.assertEqual(band, (48, 30, 152, 58))

    def test_far_click_returns_none(self):
        self.assertIsNone(mapper._glyph_band(self.RECTS, 100, 62))
        self.assertIsNone(mapper._glyph_band(self.RECTS, 500, 500))
        self.assertIsNone(mapper._glyph_band([], 10, 10))

    def test_single_row_terminates(self):
        # 回归：种子行每轮都满足合并条件，不比较 band 变化会死循环。
        band = mapper._glyph_band([(10, 10, 20, 20)], 15, 15)
        self.assertEqual(band, (8, 8, 22, 22))


def vbox(x1, y1, x2, y2, page=1):
    '''top-down 矩形 → synctex view 记录（v 为 y-up 底边）。'''
    return {'page': page, 'h': x1, 'v': y2, 'width': x2 - x1, 'height': y2 - y1}


class RowAnchorLineTest(unittest.TestCase):

    LINES = ['intro\n', '\\begin{equation}\n', 'x=1\n',
             '\\end{equation}\n', 'outro\n']
    ROW = (10, 10, 100, 20)

    def run_anchor(self, position, rects):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=position), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=rects):
            return mapper._row_anchor_line(self.ROW, self.LINES, 0,
                                           '/p/main.tex', '/p/main.pdf', '/cache')

    def test_geometry_verified_anchor(self):
        self.assertEqual(self.run_anchor(pos(line=1), [vbox(10, 10, 100, 20)]), 1)

    def test_geometry_mismatch_rejected(self):
        # edit 落到邻块：view 盒与字形行不吻合 → 不认锚。
        self.assertIsNone(self.run_anchor(pos(line=1), [vbox(10, 60, 100, 70)]))

    def test_block_line_rejected(self):
        self.assertIsNone(self.run_anchor(pos(line=2), [vbox(10, 10, 100, 20)]))

    def test_query_failure_rejected(self):
        self.assertIsNone(self.run_anchor(None, []))

    def test_no_output_line_rejected_even_if_geometry_matches(self):
        # 回归：\label 行的 view 记录是周围内容盒集合（实测全页 mega
        # 盒含邻块公式盒），几何校验会误认锚导致步进对应脱轨。
        lines = ['intro\n', '\\label{eq:x}\n', 'outro\n']
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=2)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[vbox(10, 10, 100, 20)]):
            result = mapper._row_anchor_line(self.ROW, lines, 0,
                                             '/p/main.tex', '/p/main.pdf',
                                             '/cache')
        self.assertIsNone(result)


class VisualBlockSourceTest(unittest.TestCase):
    '''页面：intro 行 / equation 两行 band / mid 行 / align 行 band。'''

    LINES = ['intro\n', '\\begin{equation}\n', 'x=1\n', '\\end{equation}\n',
             'mid\n', '\\begin{align}\n', 'y=2\n', '\\end{align}\n', 'outro\n']
    RECTS = [(10, 10, 100, 20), (50, 32, 150, 42), (60, 46, 140, 56),
             (10, 70, 60, 80), (50, 92, 150, 102), (10, 120, 100, 130)]
    EQ_BAND = (48, 30, 152, 58)
    ALIGN_BAND = (48, 90, 152, 104)

    def edit(self, pdf, page, x, y, directory):
        return pos(line=1 if y < 25 else (5 if y < 85 else 3))

    def view(self, tex, pdf, ln, directory):
        if ln == 1:
            return [vbox(10, 10, 100, 20)]
        if ln == 5:
            return [vbox(10, 70, 60, 80)]
        return []

    def run_source(self, band, view=None):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view or self.view):
            return mapper._visual_block_source(band, self.RECTS, self.LINES, 0,
                                               '/p/main.tex', '/p/main.pdf',
                                               '/cache')

    def test_band_maps_to_own_block(self):
        self.assertEqual(self.run_source(self.EQ_BAND),
                         (2, 4, 'environment', 'equation'))
        self.assertEqual(self.run_source(self.ALIGN_BAND),
                         (6, 8, 'environment', 'align'))

    def test_walk_skips_intermediate_band(self):
        # mid 行锚不可靠（view 无自身盒）：从 intro 锚步进，跳过
        # equation band 与 mid 行后对应到 align band。
        def view(tex, pdf, ln, directory):
            return [vbox(10, 10, 100, 20)] if ln == 1 else []
        self.assertEqual(self.run_source(self.ALIGN_BAND, view=view),
                         (6, 8, 'environment', 'align'))

    def test_source_page_mismatch_returns_none(self):
        # 源码多出一行文本（页面换行等失配）→ 交回反查行兜底。
        lines = self.LINES[:1] + ['extra\n'] + self.LINES[1:]
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self.view):
            result = mapper._visual_block_source(self.EQ_BAND, self.RECTS,
                                                 lines, 0, '/p/main.tex',
                                                 '/p/main.pdf', '/cache')
        self.assertIsNone(result)

    def test_no_verified_anchor_returns_none(self):
        self.assertIsNone(self.run_source(self.EQ_BAND, view=lambda *a: []))


class ResolveBlockVisualTest(unittest.TestCase):

    LINES = VisualBlockSourceTest.LINES
    RECTS = VisualBlockSourceTest.RECTS
    EQ_BAND = VisualBlockSourceTest.EQ_BAND

    def resolve(self, edit, x=100, y=37):
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=VisualBlockSourceTest().view):
            return mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0, x, y,
                                        active_lines=self.LINES,
                                        glyph_rects=self.RECTS)

    def test_wrong_pos_block_corrected_by_order(self):
        # 实测：公式内容 edit 反查落邻块（align 行）；顺序步进对应
        # 纠正为点击 band 真正所属的 equation 块。点击行守卫的 edit
        # 也落块内（非 prose），不拦截。
        def edit(pdf, page, x, y, directory):
            return pos(line=1 if y < 25 else (7 if y < 85 else 3))
        result = self.resolve(edit)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        self.assertEqual(result['rect'], self.EQ_BAND)

    def test_pos_line_fallback_uses_order(self):
        # 反查落块外文本行：降级搜索优先用步进对应的块（点击行
        # 守卫的 edit 落 intro，view 盒与公式行不重叠，不认 prose）。
        def edit(pdf, page, x, y, directory):
            return pos(line=1 if y < 85 else 3)
        result = self.resolve(edit)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        self.assertEqual(result['rect'], self.EQ_BAND)

    def test_prose_click_in_merged_band_snaps_paragraph(self):
        # 实测：公式与下方正文行隙≤10pt 聚成同一 band，点击正文行
        # 被步进归给公式块。点击行经校验为 prose 时不做视觉归属，
        # 吸附到源码段落。
        rects = [(10, 10, 100, 20), (50, 32, 150, 42), (10, 46, 200, 56)]

        def edit(pdf, page, x, y, directory):
            return pos(line=1 if y < 25 else (3 if y < 44 else 5))

        def view(tex, pdf, ln, directory):
            if ln == 1:
                return [vbox(10, 10, 100, 20)]
            if ln == 5:
                return [vbox(10, 46, 200, 56)]
            return []
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          100, 51, active_lines=self.LINES,
                                          glyph_rects=rects)
        self.assertIsNotNone(result)
        self.assertEqual(result['kind'], 'paragraph')
        self.assertEqual((result['start_line'], result['end_line']), (5, 5))

    def test_without_glyphs_keeps_synctex_path(self):
        # 无字形预提取（旧调用方）：仍走 synctex 并集路径。
        content = vbox(100, 90, 180, 100)
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=3)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[content]):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          140, 95, active_lines=self.LINES)
        self.assertIsNotNone(result)
        self.assertEqual(result['rect'], (100, 90, 180, 100))


class ResolveBlockPollutedProseTest(unittest.TestCase):
    '''正文行 view 盒污染导致公式/caption 行误判 prose 的纠正。'''

    def test_formula_click_not_prose_when_prose_output_is_above(self):
        # 公式行反查落上方正文行 1，且行 1 的 view 记录混入公式盒，
        # _prose_row_line 几何上也吻合公式行；源码顺序显示行 1 在公式
        # 块之前，且行 1 的 view 盒在点击行上方匹配真正的正文行 0，
        # 说明点击行只是污染盒误匹配，应归属公式块。
        lines = ['intro text\n', '\\begin{equation}\n', 'x=1\n',
                 '\\end{equation}\n']
        rects = [(10, 10, 100, 20), (50, 32, 150, 42)]

        def view(tex, pdf, ln, directory):
            if ln == 1:
                # 污染：正文行记录同时含自己的盒与下方公式盒。
                return [vbox(50, 32, 150, 42), vbox(10, 10, 100, 20)]
            return []
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=1)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          100, 37, active_lines=lines,
                                          glyph_rects=rects)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 4))
        self.assertEqual(result['kind'], 'environment')
        self.assertEqual(result['env'], 'equation')
        self.assertEqual(result['rect'], (48, 30, 152, 44))

    def test_float_caption_click_attributes_table_block(self):
        # table caption 行无自身 synctex 记录，反查落上方正文行 1，且该
        # 正文行的 view 记录含 caption 盒；源码顺序把点击行归属 table
        # 块，矩形取点击 caption 字形 band（而非把正文段落变成框）。
        lines = ['intro text\n', '\\begin{table}[H]\n',
                 '    \\caption{Cap}\n', '    \\label{tab:x}\n',
                 '    \\begin{tabular}{ll}\n', '    a & b \\\\\n',
                 '    \\end{tabular}\n', '\\end{table}\n', 'outro\n']
        rects = [(10, 10, 100, 20), (50, 32, 150, 42)]

        def view(tex, pdf, ln, directory):
            if ln == 1:
                return [vbox(50, 32, 150, 42), vbox(10, 10, 100, 20)]
            return []
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  return_value=pos(line=1)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          100, 37, active_lines=lines,
                                          glyph_rects=rects)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 8))
        self.assertEqual(result['env'], 'table')
        self.assertEqual(result['rect'], (48, 30, 152, 44))


class SubBandAtClickTest(unittest.TestCase):
    '''子带归属与紧框编号分组同口径（重叠区仅按 y 容差会误判）。'''

    BAND = (48, 30, 152, 120)

    def run_check(self, sub, tight, y=50):
        with mock.patch.object(mapper, '_numbered_equation_rect',
                               return_value=tight):
            return mapper._sub_band_at_click(sub, self.BAND, [], 100, y,
                                             [], 0, '/p/main.tex',
                                             '/p/main.pdf', '/cache')

    def test_tight_rect_overlap_decides(self):
        # 两子带 y 范围互相侵入（Tall 盒重叠）：点击紧框属后式，
        # 前子带仅小重叠不认；后子带完全覆盖认。
        self.assertFalse(self.run_check((48, 30, 152, 62), (48, 55, 152, 110)))
        self.assertTrue(self.run_check((48, 55, 152, 112), (48, 55, 152, 110)))

    def test_no_tight_falls_back_to_y_pad(self):
        self.assertTrue(self.run_check((48, 30, 152, 62), None, y=65))
        self.assertFalse(self.run_check((48, 30, 152, 62), None, y=90))


class ParagraphRangeTest(unittest.TestCase):

    LINES = ['para one\n', 'para two\n', '\n', '% comment\n', 'other\n',
             '\\label{eq:x}\n', 'after\n', '\\begin{equation}\n', 'x=1\n',
             '\\end{equation}\n']

    def test_consecutive_text_lines(self):
        self.assertEqual(mapper._paragraph_range(self.LINES, 2), (1, 2))

    def test_blank_comment_and_label_break_paragraph(self):
        # 空行/注释/\label（无输出行）都断开段落：label 若计入会把
        # edit 失真落它的公式/标题行误并入段落矩形。
        self.assertEqual(mapper._paragraph_range(self.LINES, 5), (5, 5))
        self.assertEqual(mapper._paragraph_range(self.LINES, 7), (7, 7))

    def test_non_paragraph_line_returns_none(self):
        for ln in (3, 4, 6, 8, 10):
            self.assertIsNone(mapper._paragraph_range(self.LINES, ln))


class RowSourceByGeometryTest(unittest.TestCase):
    '''edit 失真且自身盒缺失时：扫描附近行 view 记录找几何吻合盒。'''

    LINES = ['text one\n', '\\label{eq:x}\n', 'text two\n',
             '\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']
    ROW = (10, 10, 100, 20)

    def run_scan(self, pos_line, view, lines=None):
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=view):
            return mapper._row_source_by_geometry(
                self.ROW, lines or self.LINES, pos_line, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')

    def test_finds_line_whose_view_record_matches(self):
        # edit 失真落 label 行（2）：行盒在邻近文本行 3 的记录里。
        def view(tex, pdf, ln, directory):
            return [vbox(10, 10, 100, 20)] if ln == 3 else []
        self.assertEqual(self.run_scan(2, view), 3)

    def test_no_output_and_block_lines_skipped(self):
        # label 行（2）与公式内容行（5）即使盒吻合也不认。
        def view(tex, pdf, ln, directory):
            return [vbox(10, 10, 100, 20)] if ln in (2, 5) else []
        self.assertIsNone(self.run_scan(2, view))

    def test_no_match_returns_none(self):
        self.assertIsNone(self.run_scan(2, lambda *a: []))

    def test_outside_window_not_scanned(self):
        lines = ['t%d\n' % i for i in range(200)]

        def view(tex, pdf, ln, directory):
            return [vbox(10, 10, 100, 20)] if ln == 150 else []
        self.assertIsNone(self.run_scan(10, view, lines=lines))


class ParagraphPdfRectTest(unittest.TestCase):

    RECTS = [(10, 10, 100, 20), (10, 24, 120, 34), (10, 38, 90, 48),
             (50, 80, 150, 90)]   # 末行为段外公式行

    def edit(self, pdf, page, x, y, directory):
        if y < 22:
            return pos(line=1)
        if y < 36:
            return pos(line=99)   # 中间行反查失真（落邻块）
        if y < 60:
            return pos(line=3)
        return pos(line=6)

    def run_rect(self, x=50, y=15, para=(1, 3)):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit):
            return mapper._paragraph_pdf_rect(self.RECTS, x, y, para, 0,
                                              '/p/main.tex', '/p/main.pdf',
                                              '/cache')

    def test_hole_filled_by_matched_span(self):
        # 中间行反查失真留洞：匹配行垂直跨度夹逼补洞，x 取跨度内行并集。
        self.assertEqual(self.run_rect(), (8, 8, 122, 50))

    def test_no_seed_returns_none(self):
        self.assertIsNone(self.run_rect(x=500, y=500))

    def test_no_matched_rows_returns_none(self):
        self.assertIsNone(self.run_rect(para=(20, 30)))

    def test_header_and_heading_rows_outside_cluster_excluded(self):
        # 页眉/标题与段落垂直间隙>阈值：即使 edit 失真都反查到段落行，
        # 也只取种子行所在的连续字形行簇，不把页眉/标题并进段落框。
        rects = [(10, 10, 500, 20), (10, 34, 120, 44),
                 (10, 58, 200, 68)]
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=5)):
            rect = mapper._paragraph_pdf_rect(rects, 50, 63, (5, 5), 0,
                                              '/p/main.tex', '/p/main.pdf',
                                              '/cache')
        self.assertEqual(rect, (8, 56, 202, 70))


class VisualBlockSourceReverseTest(unittest.TestCase):
    '''phitex 场景：align 盒记到下方 equation 行（自身行零记录），
    上方 prose 锚同样失真；下方 outro 锚可靠，反向步进归属。'''

    LINES = ['prose above\n', '\\begin{align}\n', 'a=1 \\\\\n', 'b=2\n',
             '\\end{align}\n', '\\begin{equation}\n', 'c=3\n',
             '\\end{equation}\n', 'outro below\n']
    RECTS = [(10, 10, 100, 20), (50, 32, 150, 42), (60, 46, 140, 56),
             (55, 70, 145, 80), (10, 94, 100, 104)]
    ALIGN_BAND = (48, 30, 152, 58)
    EQ_BAND = (53, 68, 147, 82)

    def edit(self, pdf, page, x, y, directory):
        # 上方 prose 与 align 区全落 equation 内容行；outro 归属正确。
        return pos(line=7 if y < 90 else 9)

    def view(self, tex, pdf, ln, directory):
        return [vbox(10, 94, 100, 104)] if ln == 9 else []

    def run_reverse(self, band, edit=None, view=None, lines=None):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=edit or self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view or self.view):
            return mapper._visual_block_source_reverse(
                band, self.RECTS, lines or self.LINES, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')

    def test_align_band_attributed_from_below_anchor(self):
        self.assertEqual(self.run_reverse(self.ALIGN_BAND),
                         (2, 5, 'environment', 'align'))

    def test_equation_band_attributed_from_below_anchor(self):
        self.assertEqual(self.run_reverse(self.EQ_BAND),
                         (6, 8, 'environment', 'equation'))

    def test_loose_prose_anchor_accepted(self):
        # 严格 2pt 全边失配（phitex 盒右缘常差数 pt）：宽松半重叠
        # 校验（_prose_row_line）仍认锚。
        def view(tex, pdf, ln, directory):
            return [vbox(10, 94, 108, 104)] if ln == 9 else []
        self.assertEqual(self.run_reverse(self.ALIGN_BAND, view=view),
                         (2, 5, 'environment', 'align'))

    def test_source_page_mismatch_returns_none(self):
        # 锚与块之间源码多出一行文本（页面换行等失配）→ 不猜。
        # extra 插在 align 与 equation 之间：反向消费到它时页面已
        # 进入目标 band，行↔行对应失配。
        lines = self.LINES[:5] + ['extra\n'] + self.LINES[5:]

        def edit(pdf, page, x, y, directory):
            return pos(line=8 if y < 90 else 10)

        def view(tex, pdf, ln, directory):
            return [vbox(10, 94, 100, 104)] if ln == 10 else []
        self.assertIsNone(self.run_reverse(self.ALIGN_BAND, edit=edit,
                                           view=view, lines=lines))

    def test_no_verified_anchor_below_returns_none(self):
        self.assertIsNone(self.run_reverse(self.ALIGN_BAND, view=lambda *a: []))

    def test_band_at_page_bottom_returns_none(self):
        rects = self.RECTS[:4]
        band = mapper._glyph_band(rects, 100, 75)
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self.view):
            result = mapper._visual_block_source_reverse(
                band, rects, self.LINES, 0, '/p/main.tex', '/p/main.pdf',
                '/cache')
        self.assertIsNone(result)


class ResolveBlockReverseTest(unittest.TestCase):
    '''resolve_block 端到端：上方锚失真时反向步进纠正 edit 邻块。'''

    LINES = VisualBlockSourceReverseTest.LINES
    RECTS = VisualBlockSourceReverseTest.RECTS

    def test_align_click_corrected_to_own_block(self):
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=VisualBlockSourceReverseTest().edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=VisualBlockSourceReverseTest().view):
            result = mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0,
                                          100, 37, active_lines=self.LINES,
                                          glyph_rects=self.RECTS)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (2, 5))
        self.assertEqual(result['env'], 'align')
        self.assertEqual(result['rect'], VisualBlockSourceReverseTest.ALIGN_BAND)


class ResolveParagraphTest(unittest.TestCase):
    '''普通正文点击：band 不归属视觉块 → 吸附源码段落而非邻块。'''

    LINES = ['intro one\n', 'intro two\n', '\\begin{equation}\n', 'x=1\n',
             '\\end{equation}\n', 'tail\n']
    RECTS = [(10, 10, 100, 20), (10, 24, 120, 34),
             (50, 60, 150, 70), (60, 74, 140, 84), (10, 120, 100, 130)]

    def edit(self, pdf, page, x, y, directory):
        if y < 22:
            return pos(line=1)
        if y < 40:
            return pos(line=2)
        if y < 100:
            return pos(line=4)
        return pos(line=6)

    def resolve(self, x, y):
        with mock.patch.object(mapper.synctex_query, 'synctex_directory_for_source',
                               return_value='/cache'), \
                mock.patch.object(mapper.synctex_query, 'query_source_position',
                                  side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            return mapper.resolve_block(FakeDocument(), '/p/main.pdf', 0, x, y,
                                        active_lines=self.LINES,
                                        glyph_rects=self.RECTS)

    def test_body_click_selects_paragraph(self):
        result = self.resolve(50, 29)
        self.assertIsNotNone(result)
        self.assertEqual(result['kind'], 'paragraph')
        self.assertEqual((result['start_line'], result['end_line']), (1, 2))
        self.assertEqual(result['rect'], (8, 8, 122, 36))

    def test_block_click_still_wins_over_paragraph(self):
        # 块归属优先：公式 band 点击不得被段落路径抢占。
        result = self.resolve(100, 65)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (3, 5))
        self.assertNotEqual(result['kind'], 'paragraph')


class FallbackNoGuessTest(unittest.TestCase):
    '''band 不归属视觉块时不空间猜邻块（实测文本行 band 会被猜错）。'''

    LINES = ['text\n', '\\begin{equation}\n', 'x=1\n', '\\end{equation}\n']
    RECTS = [(10, 10, 100, 20), (50, 34, 150, 44), (60, 48, 140, 58)]

    def test_text_band_not_guessed_to_visual_block(self):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=None), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]), \
                mock.patch.object(mapper, 'block_pdf_rect',
                                  return_value=(8, 8, 102, 22)) as rect_fn:
            result = mapper._fallback_block_at(self.LINES, 1, 0, 50, 15,
                                               '/p/main.tex', '/p/main.pdf',
                                               '/cache', (),
                                               glyph_rects=self.RECTS)
        self.assertIsNone(result)
        rect_fn.assert_not_called()

    def test_without_band_spatial_search_still_works(self):
        # 无字形预提取（band=None）：空间降级搜索保持原行为。
        with mock.patch.object(mapper, 'block_pdf_rect',
                               return_value=(8, 8, 102, 22)):
            result = mapper._fallback_block_at(self.LINES, 1, 0, 50, 15,
                                               '/p/main.tex', '/p/main.pdf',
                                               '/cache', ())
        self.assertEqual(result[:4], (2, 4, 'environment', 'equation'))


class MapSelectionEntryTest(unittest.TestCase):

    def test_preview_root_document_and_all_open_buffers_are_used(self):
        try:
            import gi
            gi.require_version('Gtk', '4.0')
            from gi.repository import Gtk
        except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
            raise unittest.SkipTest('PyGObject/GTK unavailable: %s' % error)

        root = FakeDocument('/p/root.tex')
        child = FakeDocument('/p/chapter.tex')
        root_buffer = Gtk.TextBuffer()
        root_buffer.set_text('\\input{chapter}\n', -1)
        child_buffer = Gtk.TextBuffer()
        child_buffer.set_text('x=1\n', -1)
        root.source_buffer = root_buffer
        child.source_buffer = child_buffer
        root.build_system = mock.Mock()
        root.build_system.synctex_is_fresh.return_value = True
        preview = SimpleNamespace(
            pdf_filename='/p/main.pdf', poppler_document=mock.Mock(),
            document=root)
        payload = {'kind': 'block', 'page': 0, 'rect': (1, 2, 3, 4)}
        captured = {}

        def fake_map_sync(document, selection, extra, pdf_filename,
                          tex_filename, active_lines, lines_by_file=None):
            captured.update(
                document=document, tex_filename=tex_filename,
                active_lines=active_lines, lines_by_file=lines_by_file)
            return {'filename': '/p/chapter.tex'}

        def run_thread(target, **kwargs):
            return SimpleNamespace(start=target)

        with mock.patch.object(mapper, '_map_sync', side_effect=fake_map_sync), \
                mock.patch.object(mapper.GLib, 'idle_add',
                                  side_effect=lambda fn, *args: fn(*args)), \
                mock.patch.object(mapper.threading, 'Thread', side_effect=run_thread):
            mapper.map_selection(preview, child, payload, lambda result: None)

        self.assertIs(captured['document'], root)
        self.assertEqual(captured['tex_filename'], '/p/root.tex')
        self.assertEqual(captured['active_lines'], ['x=1\n'])
        self.assertEqual(captured['lines_by_file'][
            os.path.realpath('/p/root.tex')], ['\\input{chapter}\n'])
        self.assertEqual(captured['lines_by_file'][
            os.path.realpath('/p/chapter.tex')], ['x=1\n'])

    def test_none_payload_calls_back_none(self):
        preview = SimpleNamespace(pdf_filename='/p/main.pdf',
                                  poppler_document=mock.Mock())
        results = []
        with mock.patch.object(mapper.GLib, 'idle_add',
                               side_effect=lambda fn, *a: fn(*a)):
            mapper.map_selection(preview, FakeDocument(), None, results.append)
        self.assertEqual(results, [None])

    def test_missing_pdf_calls_back_none(self):
        preview = SimpleNamespace(pdf_filename=None, poppler_document=None)
        results = []
        with mock.patch.object(mapper.GLib, 'idle_add',
                               side_effect=lambda fn, *a: fn(*a)):
            mapper.map_selection(preview, FakeDocument(),
                                 {'kind': 'text', 'rects': {}, 'text': ''},
                                 results.append)
        self.assertEqual(results, [None])


class ProseRowLineTest(unittest.TestCase):
    '''宽松几何匹配的正文行认定（全宽行右缘差数 pt 仍认）。'''

    LINES = ['intro\n', '\\begin{equation}\n', 'x=1\n',
             '\\end{equation}\n', 'outro\n']
    ROW = (10, 10, 100, 20)

    def run_prose(self, position, rects, lines=None):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=position), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=rects):
            return mapper._prose_row_line(self.ROW, lines or self.LINES, 0,
                                          '/p/main.tex', '/p/main.pdf', '/cache')

    def test_loose_geometry_accepts_wider_view_box(self):
        # view 盒右缘比字形并集宽 10pt（2pt 全边匹配会漏认）→ 半重叠仍认。
        self.assertEqual(self.run_prose(pos(line=1), [vbox(10, 10, 110, 20)]), 1)

    def test_vertical_mismatch_rejected(self):
        self.assertIsNone(self.run_prose(pos(line=1), [vbox(10, 60, 100, 70)]))

    def test_block_line_rejected(self):
        self.assertIsNone(self.run_prose(pos(line=2), [vbox(10, 10, 100, 20)]))

    def test_no_output_line_rejected(self):
        lines = ['intro\n', '\\label{eq:x}\n', 'outro\n']
        self.assertIsNone(self.run_prose(pos(line=2), [vbox(10, 10, 100, 20)],
                                         lines=lines))


class ProseLineRowSearchTest(unittest.TestCase):
    '''换行共享行判定：搜索范围不能包含当前待消费行。'''

    LINES = ['intro\n', 'wrapped\n', 'outro\n']
    ROWS = [(10, 10, 100, 20), (10, 24, 200, 34)]

    def test_current_row_polluted_box_does_not_mask_consumed_row(self):
        # 当前行（pi=1）与已消费行 0 同在 view 记录里；当前行盒排在
        # 前面。旧实现从 pi 自身开始搜会返回 1（随后 j<pi 不成立，
        # 顺序步进失配）；应跳过当前行匹配已消费的行 0。
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[vbox(10, 24, 200, 34),
                                             vbox(10, 10, 100, 20)]):
            result = mapper._prose_line_row(
                'wrapped', self.ROWS, 1, 0, '/p/main.tex', '/p/main.pdf',
                '/cache', False)
        self.assertEqual(result, 0)

    def test_reverse_search_skips_current_row(self):
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[vbox(10, 10, 100, 20),
                                             vbox(10, 24, 200, 34)]):
            result = mapper._prose_line_row(
                'wrapped', self.ROWS, 0, 0, '/p/main.tex', '/p/main.pdf',
                '/cache', True)
        self.assertEqual(result, 1)


class NumberedEquationRectTest(unittest.TestCase):
    '''相邻 equation 连通 band 的编号盒逐式拆分。'''

    LINES = ['\\begin{equation}\n', 'a=1\n', '\\end{equation}\n',
             '\\begin{equation}\n', 'b=2\n', '\\end{equation}\n', 'tail\n']
    # 两式 Tall 盒垂直重叠聚成一行；编号盒右缘隔离；正文行隙 8 连通。
    RECTS = [(60, 30, 70, 44), (50, 32, 150, 42),
             (200, 34, 204, 44), (204, 34, 208, 44), (208, 34, 212, 44),
             (60, 43, 70, 57), (50, 46, 150, 56),
             (200, 48, 204, 58), (204, 48, 208, 58), (208, 48, 212, 58),
             (10, 66, 212, 76)]

    def edit(self, pdf, page, x, y, directory):
        return pos(line=2 if y < 60 else 7)

    def view(self, tex, pdf, ln, directory):
        return [vbox(10, 66, 212, 76)] if ln == 7 else []

    def run_rect(self, x, y, view=None):
        band = mapper._glyph_band(self.RECTS, x, y)
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view or self.view):
            return mapper._numbered_equation_rect(
                band, self.RECTS, x, y, self.LINES, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')

    def test_click_second_equation_tight(self):
        self.assertEqual(self.run_rect(100, 50), (48, 41, 214, 60))

    def test_click_first_equation_tight(self):
        self.assertEqual(self.run_rect(100, 36), (48, 28, 214, 46))

    def test_click_tall_box_uses_glyph_group(self):
        # 根号 Tall 盒点击：按命中字形归属（盒底离本式编号近）。
        self.assertEqual(self.run_rect(65, 47), (48, 41, 214, 60))

    def test_prose_row_excluded_from_group(self):
        # 正文行虽连通进 band，但不得混入公式组（y2 止于 58+2）。
        self.assertEqual(self.run_rect(100, 50)[3], 60)

    def test_single_number_returns_run(self):
        # 单式无正文混入：run == band，返回 band 同框（不拆）。
        rects = self.RECTS[:5]
        band = mapper._glyph_band(rects, 100, 36)
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=self.edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=self.view):
            self.assertEqual(mapper._numbered_equation_rect(
                band, rects, 100, 36, self.LINES, 0,
                '/p/main.tex', '/p/main.pdf', '/cache'), band)

    def test_single_number_with_prose_trimmed(self):
        # 单式 + 下方正文连通进 band：正文比公式宽，左缘 cue 不触发，
        # 由 synctex 锚认定剔除；run 仅公式（y2 止于 44+2）。
        rects = self.RECTS[:5] + [(10, 52, 212, 62)]
        band = mapper._glyph_band(rects, 100, 36)

        def edit(pdf, page, x, y, directory):
            return pos(line=2 if y < 50 else 7)

        def view(tex, pdf, ln, directory):
            return [vbox(10, 52, 212, 62)] if ln == 7 else []

        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view):
            rect = mapper._numbered_equation_rect(
                band, rects, 100, 36, self.LINES, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')
        self.assertEqual(rect, (48, 28, 214, 46))

    def test_wide_matrix_row_not_trimmed_as_prose(self):
        # 回归：pmatrix 宽内容行左缘比窄种子行左 20+pt，仅比左缘会
        # 误剔公式主体；「更窄」条件保住宽行，run 覆盖全部三行。
        rects = [(60, 30, 100, 40), (40, 44, 212, 60), (65, 64, 95, 74),
                 (200, 46, 212, 56)]
        band = mapper._glyph_band(rects, 80, 35)
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=2)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            rect = mapper._numbered_equation_rect(
                band, rects, 80, 35, self.LINES, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')
        self.assertEqual(rect, (38, 28, 214, 76))


class ResolveNumberedSplitTest(unittest.TestCase):
    '''resolve_block 端到端：连通 band 的 equation 点击返回逐式紧框。'''

    LINES = NumberedEquationRectTest.LINES
    RECTS = NumberedEquationRectTest.RECTS[:10]

    def test_equation_click_rect_tight_and_source_own_block(self):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=5)), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  return_value=[]):
            result = mapper.resolve_block(
                FakeDocument(), '/p/main.pdf', 0, 100, 50,
                active_lines=self.LINES, glyph_rects=self.RECTS)
        self.assertIsNotNone(result)
        self.assertEqual((result['start_line'], result['end_line']), (4, 6))
        self.assertEqual(result['env'], 'equation')
        self.assertEqual(result['rect'], (48, 41, 214, 60))


class BackwardMathRedirectTest(unittest.TestCase):
    '''反向跳转数学区兜底：phitex 反查落 prose/邻块时视觉归属重定向。'''

    LINES = VisualBlockSourceReverseTest.LINES
    RECTS = VisualBlockSourceReverseTest.RECTS

    def setUp(self):
        self.document = SimpleNamespace(
            filename='/p/main.tex', build_system=FakePhitexBuildSystem(),
            get_filename=lambda: '/p/main.tex')

    def run_redirect(self, position, x=100, y=37, document=None,
                     glyph_rects=None, edit=None, view=None):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               side_effect=edit or VisualBlockSourceReverseTest().edit), \
                mock.patch.object(mapper.synctex_query, 'query_rectangles',
                                  side_effect=view or VisualBlockSourceReverseTest().view):
            return mapper.backward_math_redirect(
                document or self.document, '/p/main.pdf', 0, x, y, position,
                self.LINES,
                self.RECTS if glyph_rects is None else glyph_rects, '/cache')

    def test_prose_landing_redirected_to_align_content(self):
        # 点击 align 反查落上方 prose（line 1）→ 重定向到块内首个
        # 内容行（\begin{align} 为边界行，nearest_content_line 跳过）。
        self.assertEqual(self.run_redirect(pos(line=1)), 3)

    def test_wrong_block_landing_redirected(self):
        # 反查落邻块 equation（line 7）：同样不在归属块内 → 重定向。
        self.assertEqual(self.run_redirect(pos(line=7)), 3)

    def test_non_phitex_not_redirected(self):
        document = SimpleNamespace(filename='/p/main.tex',
                                   build_system=FakeBuildSystem(),
                                   get_filename=lambda: '/p/main.tex')
        with mock.patch.object(mapper.synctex_query, 'query_source_position') as query:
            result = self.run_redirect(pos(line=1), document=document)
        self.assertIsNone(result)
        query.assert_not_called()

    def test_verified_prose_click_left_to_text_repair(self):
        # 点击行经校验为正文 → 放行（交回 repair_line），不走步进。
        def edit(pdf, page, x, y, directory):
            return pos(line=9)

        def view(tex, pdf, ln, directory):
            return [vbox(10, 94, 100, 104)] if ln == 9 else []
        with mock.patch.object(mapper, '_visual_block_source') as fwd, \
                mock.patch.object(mapper, '_visual_block_source_reverse') as rev:
            result = self.run_redirect(pos(line=9), x=50, y=99,
                                       edit=edit, view=view)
        self.assertIsNone(result)
        fwd.assert_not_called()
        rev.assert_not_called()

    def test_position_inside_attributed_block_not_redirected(self):
        # 反查已在归属块内（原生引擎正常情形）：不二次纠正。
        self.assertIsNone(self.run_redirect(pos(line=3)))

    def test_without_glyphs_returns_none(self):
        self.assertIsNone(self.run_redirect(pos(line=1), glyph_rects=[]))

    def test_none_position_returns_none(self):
        self.assertIsNone(self.run_redirect(None))


class QueryScopeTest(unittest.TestCase):
    '''查询去重作用域：同参数只打一次 synctex 子进程。'''

    def test_same_view_args_queried_once(self):
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]) as query:
            with mapper.query_scope():
                mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
                mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
                mapper._view('/p/main.tex', '/p/main.pdf', 4, '/cache')
        self.assertEqual(query.call_count, 2)

    def test_same_edit_args_queried_once(self):
        with mock.patch.object(mapper.synctex_query, 'query_source_position',
                               return_value=pos(line=1)) as query:
            with mapper.query_scope():
                mapper._edit('/p/main.pdf', 1, 10.0, 20.0, '/cache')
                # 坐标按 0.01pt 量化：10.004 与 10.0 同一查询。
                mapper._edit('/p/main.pdf', 1, 10.004, 20.0, '/cache')
                mapper._edit('/p/main.pdf', 1, 10.0, 21.0, '/cache')
        self.assertEqual(query.call_count, 2)

    def test_without_scope_every_call_queries(self):
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]) as query:
            mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
            mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
        self.assertEqual(query.call_count, 2)

    def test_nested_scope_shares_dedup_table(self):
        # _map_sync 里的 resolve_block 嵌套：共享同一张去重表。
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]) as query:
            with mapper.query_scope():
                mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
                with mapper.query_scope():
                    mapper._view('/p/main.tex', '/p/main.pdf', 3, '/cache')
        self.assertEqual(query.call_count, 1)

    def test_scope_is_restored_after_exit(self):
        before = getattr(mapper._SCOPE_STATE, 'scope', None)
        with mapper.query_scope():
            self.assertIsNotNone(getattr(mapper._SCOPE_STATE, 'scope', None))
        self.assertIs(getattr(mapper._SCOPE_STATE, 'scope', None), before)

    def test_parallel_map_shares_caller_scope(self):
        # 线程池线程不继承 threading.local：并发查询也要去重。
        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               return_value=[]) as query:
            with mapper.query_scope():
                mapper._parallel_map(
                    lambda ln: mapper._view('/p/main.tex', '/p/main.pdf', ln,
                                            '/cache'),
                    [1, 2, 3, 4, 5])
        self.assertEqual(query.call_count, 5)


class BlockIndexCacheTest(unittest.TestCase):
    '''块区间索引：结果与 source_blocks.expand_to_block 逐项一致，且一次
    点击内不再全文件重扫。'''

    LINES = ['intro\n', '\\begin{figure}\n', '\\includegraphics{a}\n',
             '\\begin{minipage}{1cm}\n', 'x\n', '\\end{minipage}\n',
             '\\caption{cap}\n', '\\end{figure}\n', 'outro\n']

    def test_matches_reference_implementation(self):
        for ln in list(range(1, len(self.LINES) + 1)) + [0, 999]:
            self.assertEqual(mapper._expand_to_block(self.LINES, ln),
                             source_blocks.expand_to_block(self.LINES, ln))

    def test_empty_lines_returns_single_line(self):
        self.assertEqual(mapper._expand_to_block([], 3), (3, 3, 'line', None))

    def test_ranges_scanned_once_per_lines_object(self):
        lines = list(self.LINES)
        with mock.patch.object(mapper.source_blocks, 'compute_block_ranges',
                               wraps=source_blocks.compute_block_ranges) as scan:
            mapper._block_ranges(lines)
            mapper._block_ranges(lines)
            mapper._expand_to_block(lines, 5)
        self.assertEqual(scan.call_count, 1)

    def test_distinct_lines_objects_scanned_separately(self):
        with mock.patch.object(mapper.source_blocks, 'compute_block_ranges',
                               wraps=source_blocks.compute_block_ranges) as scan:
            mapper._block_ranges(list(self.LINES))
            mapper._block_ranges(list(self.LINES))
        self.assertEqual(scan.call_count, 2)


class GlyphRowsCacheTest(unittest.TestCase):
    '''整页字形聚行按对象缓存（一次点击内被重复调用十几次）。'''

    def test_same_glyph_list_reuses_rows(self):
        rects = [(10, 10, 20, 20), (15, 12, 30, 22), (40, 30, 50, 40)]
        self.assertIs(mapper._glyph_rows(rects), mapper._glyph_rows(rects))


class RowSourceByGeometryOrderTest(unittest.TestCase):
    '''按离反查行的距离由近到远扫描：取最近吻合行（原来取行号最小的）。'''

    LINES = ['t1\n', 't2\n', 't3\n', 't4\n', 't5\n']
    ROW = (10, 10, 100, 20)

    def run_scan(self, pos_line, matching):
        def view(tex, pdf, ln, directory):
            return [vbox(10, 10, 100, 20)] if ln in matching else []

        with mock.patch.object(mapper.synctex_query, 'query_rectangles',
                               side_effect=view):
            return mapper._row_source_by_geometry(
                self.ROW, self.LINES, pos_line, 0,
                '/p/main.tex', '/p/main.pdf', '/cache')

    def test_nearest_matching_line_wins(self):
        # 行 1 与行 4 的盒都吻合：离反查行 3 更近的是 4（行号升序会拿 1）。
        self.assertEqual(self.run_scan(3, (1, 4)), 4)

    def test_tie_prefers_lower_line_number(self):
        self.assertEqual(self.run_scan(3, (2, 4)), 2)

    def test_no_match_returns_none(self):
        self.assertIsNone(self.run_scan(3, ()))


if __name__ == '__main__':
    unittest.main()