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

'''annotation_prompt_builder 单测（纯逻辑，gi-free）。

覆盖精度契约的关键承诺：
  - preamble 声明 verbatim / 精确 1-based 行号 / 不要重读定位；
  - 小文件（≤ WHOLE_FILE_MAX_LINES）全贴带行号 + 批注起点标记；
  - 大文件贴 ±CONTEXT_RADIUS 并集（重叠合并、 distant 分段）；
  - MAX_SOURCE_CHARS 截断保护；
  - 单条直发与批量同格式；多文件按文件分组。
'''

import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from setzer.ai_fix import annotation_prompt_builder as apb
from setzer.ai_fix.presets import (
    ANNOTATION_PRESETS,
    annotation_preset_is_read_only,
    default_annotation_presets,
)


def make_file(directory, name, lines):
    path = os.path.join(directory, name)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return path


def ann(filename, start, end, text='selected text', comment='', preset=None,
        number=None):
    result = {'filename': filename, 'start_line': start, 'end_line': end,
              'text': text, 'comment': comment, 'preset': preset}
    if number is not None:
        result['number'] = number
    return result


class PreambleTest(unittest.TestCase):

    def test_empty_annotations_returns_empty_string(self):
        self.assertEqual(apb.build_prompt_for_annotations([], '/tmp'), '')

    def test_preamble_contains_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1)], tmp, interpreter='xelatex')
        self.assertIn('Working directory: {}'.format(tmp), prompt)
        self.assertIn('xelatex', prompt)
        self.assertIn('verbatim', prompt)
        self.assertIn('1-based', prompt)
        self.assertIn('Do NOT re-read', prompt)
        self.assertIn('Absolute path: {}'.format(path), prompt)


class SmallFileTest(unittest.TestCase):

    def test_whole_file_posted_with_line_numbers_and_marker(self):
        lines = ['line {}'.format(i) for i in range(1, 31)]
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', lines)
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 5, 6, text='line 5\nline 6')], tmp)
        self.assertIn('Full file content (with exact line numbers):', prompt)
        # 全文件 30 行都带行号出现
        self.assertIn('    1: line 1', prompt)
        self.assertIn('   30: line 30', prompt)
        self.assertIn('    5: line 5  <-- annotation 1 starts here', prompt)
        # 选区 verbatim 块
        self.assertIn('Annotated passage (verbatim):', prompt)
        self.assertIn('```latex\nline 5\nline 6\n```', prompt)
        self.assertIn('### Annotation 1 (lines 5-6)', prompt)

    def test_threshold_boundary_inclusive(self):
        lines = ['x'] * apb.WHOLE_FILE_MAX_LINES
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', lines)
            prompt = apb.build_prompt_for_annotations([ann(path, 1, 1)], tmp)
        self.assertIn('Full file content', prompt)

    def test_request_combines_preset_and_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, comment='make it shorter', preset='Improve writing')], tmp)
        instruction = ANNOTATION_PRESETS[0]['instruction']
        self.assertIn(instruction, prompt)
        self.assertIn('Additional user request: make it shorter', prompt)

    def test_no_preset_no_comment_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations([ann(path, 1, 1)], tmp)
        self.assertIn('Review the annotated passage', prompt)

    def test_custom_presets_are_used(self):
        presets = [{'name': 'Translate', 'instruction': 'Translate to English.'}]
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['bonjour'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Translate')], tmp, presets=presets)
        self.assertIn('Translate to English.', prompt)
        # 内置预设不应混入
        self.assertNotIn(ANNOTATION_PRESETS[0]['instruction'], prompt)


class VisibleNumberTest(unittest.TestCase):

    def test_workspace_numbers_are_used_in_headings_and_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['alpha', 'beta'])
            prompt = apb.build_prompt_for_annotations([
                ann(path, 1, 1, number=3),
                ann(path, 2, 2, number=8),
            ], tmp)
        self.assertIn('### Annotation 3 (lines 1)', prompt)
        self.assertIn('### Annotation 8 (lines 2)', prompt)
        self.assertIn('<-- annotation 3 starts here', prompt)
        self.assertIn('<-- annotation 8 starts here', prompt)

    def test_same_line_annotations_keep_both_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['alpha'])
            prompt = apb.build_prompt_for_annotations([
                ann(path, 1, 1, number=4),
                ann(path, 1, 1, number=6),
            ], tmp)
        self.assertIn('<-- annotation 4 starts here; annotation 6 starts here',
                      prompt)


class LargeFileTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lines = ['line {}'.format(i) for i in range(1, 501)]
        self.path = make_file(self.tmp.name, 'big.tex', self.lines)

    def tearDown(self):
        self.tmp.cleanup()

    def test_context_radius_applied(self):
        prompt = apb.build_prompt_for_annotations(
            [ann(self.path, 100, 102)], self.tmp.name)
        self.assertIn('Relevant source context', prompt)
        start = 100 - apb.CONTEXT_RADIUS
        end = 102 + apb.CONTEXT_RADIUS
        self.assertIn('{:>5}: line {}'.format(start, start), prompt)
        self.assertIn('{:>5}: line {}'.format(end, end), prompt)
        # 区间外的行不出现（带行号前缀精确匹配）
        self.assertNotIn('{:>5}: line {}'.format(start - 1, start - 1), prompt)
        self.assertNotIn('{:>5}: line {}'.format(end + 1, end + 1), prompt)

    def test_overlapping_ranges_merged(self):
        prompt = apb.build_prompt_for_annotations(
            [ann(self.path, 100, 101), ann(self.path, 110, 111)], self.tmp.name)
        # 两个 ±10 窗口重叠 → 只有一个上下文代码块
        context_part = prompt.split('Relevant source context')[1]
        self.assertEqual(context_part.count('```latex'), 1)
        self.assertIn('<-- annotation 1 starts here', context_part)
        self.assertIn('<-- annotation 2 starts here', context_part)

    def test_distant_ranges_stay_separate(self):
        prompt = apb.build_prompt_for_annotations(
            [ann(self.path, 50, 51), ann(self.path, 400, 401)], self.tmp.name)
        context_part = prompt.split('Relevant source context')[1]
        self.assertEqual(context_part.count('```latex'), 2)

    def test_truncation_guard(self):
        # 长行 + 大量远距批注 → 上下文超 MAX_SOURCE_CHARS，出现截断说明
        long_lines = ['line {} '.format(i) + 'x' * 60 for i in range(1, 501)]
        path = make_file(self.tmp.name, 'long.tex', long_lines)
        annotations = [ann(path, i, i) for i in range(30, 500, 25)]
        prompt = apb.build_prompt_for_annotations(annotations, self.tmp.name)
        self.assertIn('truncated', prompt)
        context_part = prompt.split('Relevant source context')[1]
        self.assertLess(len(context_part), apb.MAX_SOURCE_CHARS + 2000)

    def test_missing_file_falls_back_gracefully(self):
        prompt = apb.build_prompt_for_annotations(
            [ann(os.path.join(self.tmp.name, 'gone.tex'), 1, 2)], self.tmp.name)
        self.assertIn('source context unavailable', prompt)


class GroupingAndSelectionTest(unittest.TestCase):

    def test_multiple_files_grouped(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make_file(tmp, 'a.tex', ['alpha'])
            b = make_file(tmp, 'b.tex', ['beta'])
            prompt = apb.build_prompt_for_annotations(
                [ann(a, 1, 1), ann(b, 1, 1), ann(a, 1, 1)], tmp)
        self.assertEqual(prompt.count('## File: a.tex'), 1)
        self.assertEqual(prompt.count('## File: b.tex'), 1)
        # a.tex 两条批注编号连续
        self.assertIn('### Annotation 2', prompt)

    def test_single_selection_same_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello world'])
            single = apb.build_prompt_for_selection(
                path, 1, 1, 'hello world', tmp, comment='fix', preset='Explain')
            batch = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, text='hello world', comment='fix', preset='Explain')], tmp)
        self.assertEqual(single, batch)

    def test_single_line_range_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_selection(path, 1, 1, 'hello', tmp)
        self.assertIn('### Annotation 1 (lines 1)', prompt)


class PresetsTest(unittest.TestCase):

    def test_default_presets_deep_copy(self):
        presets = default_annotation_presets()
        presets[0]['name'] = 'mutated'
        self.assertNotEqual(ANNOTATION_PRESETS[0]['name'], 'mutated')


class ReadOnlyModeTest(unittest.TestCase):
    '''Explain 等只读预设不能被通用的「直接编辑」结尾覆盖。'''

    def test_explain_uses_read_only_preamble_and_final_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Explain')], tmp)
        self.assertIn('Request: Explain the annotated passages.', prompt)
        self.assertEqual(prompt.count(apb.READ_ONLY_REQUEST), 1)
        self.assertIn(apb.FINAL_READ_ONLY_INSTRUCTION, prompt)
        self.assertNotIn(apb.EDIT_REQUEST, prompt)
        self.assertNotIn(apb.FINAL_EDIT_INSTRUCTION, prompt)
        self.assertNotIn('Start reasoning and edit directly', prompt)

    def test_edit_preset_keeps_minimal_edit_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Improve writing')], tmp)
        self.assertIn(apb.EDIT_REQUEST, prompt)
        self.assertIn(apb.FINAL_EDIT_INSTRUCTION, prompt)
        self.assertNotIn(apb.READ_ONLY_REQUEST, prompt)
        self.assertNotIn(apb.FINAL_READ_ONLY_INSTRUCTION, prompt)

    def test_mixed_batch_constrains_each_annotation_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['alpha', 'beta'])
            prompt = apb.build_prompt_for_annotations([
                ann(path, 1, 1, preset='Explain'),
                ann(path, 2, 2, preset='Improve writing'),
            ], tmp)
        self.assertEqual(prompt.count(apb.READ_ONLY_REQUEST), 1)
        self.assertEqual(prompt.count(apb.EDIT_REQUEST), 1)
        self.assertIn(apb.FINAL_MIXED_INSTRUCTION, prompt)
        self.assertNotIn(apb.FINAL_READ_ONLY_INSTRUCTION, prompt)
        self.assertNotIn(apb.FINAL_EDIT_INSTRUCTION, prompt)

    def test_legacy_explain_without_flag_is_still_read_only(self):
        legacy_presets = [{
            'name': 'Explain',
            'instruction': 'Explain the annotated passages. Do not modify any '
                           'files; answer in the chat only.',
        }]
        self.assertTrue(annotation_preset_is_read_only(legacy_presets, 'Explain'))
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Explain')], tmp,
                presets=legacy_presets)
        self.assertIn(apb.FINAL_READ_ONLY_INSTRUCTION, prompt)

    def test_custom_read_only_preset_is_supported(self):
        presets = [{
            'name': 'Summarize',
            'instruction': 'Summarize the annotated passage.',
            'read_only': True,
        }]
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Summarize')], tmp, presets=presets)
        self.assertIn(apb.READ_ONLY_REQUEST, prompt)
        self.assertIn(apb.FINAL_READ_ONLY_INSTRUCTION, prompt)


class SharedInstructionTest(unittest.TestCase):
    '''多条批注共用同一指令时只陈述一次，各批注按预设名引用。'''

    def test_repeated_preset_instruction_stated_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['x', 'y', 'z'])
            annotations = [ann(path, i, i, text='x', preset='Improve writing')
                           for i in (1, 2, 3)]
            prompt = apb.build_prompt_for_annotations(annotations, tmp)
        instruction = ANNOTATION_PRESETS[0]['instruction']
        self.assertEqual(prompt.count(instruction), 1)
        self.assertIn('## Shared instructions', prompt)
        self.assertEqual(prompt.count('Apply preset "Improve writing"'), 3)

    def test_single_use_preset_stays_inline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['x'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, preset='Explain')], tmp)
        self.assertNotIn('## Shared instructions', prompt)
        self.assertIn('Request: Explain the annotated passages.', prompt)

    def test_mixed_presets_hoist_only_repeated_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['x', 'y', 'z'])
            annotations = [ann(path, 1, 1, preset='Improve writing'),
                           ann(path, 2, 2, preset='Improve writing'),
                           ann(path, 3, 3, preset='Explain')]
            prompt = apb.build_prompt_for_annotations(annotations, tmp)
        self.assertEqual(prompt.count(ANNOTATION_PRESETS[0]['instruction']), 1)
        self.assertEqual(prompt.count(ANNOTATION_PRESETS[2]['instruction']), 1)
        # 只出现一次的 Explain 保持内联，不进共享区
        shared_part = prompt.split('## File:')[0]
        self.assertNotIn(ANNOTATION_PRESETS[2]['instruction'], shared_part)
        self.assertIn(ANNOTATION_PRESETS[0]['instruction'], shared_part)

    def test_comment_attached_to_referenced_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['x', 'y'])
            annotations = [ann(path, 1, 1, preset='Improve writing'),
                           ann(path, 2, 2, preset='Improve writing',
                               comment='keep the example')]
            prompt = apb.build_prompt_for_annotations(annotations, tmp)
        self.assertIn('Apply preset "Improve writing" (see shared instructions). '
                      'Additional user request: keep the example', prompt)

    def test_repeated_default_review_stated_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['x', 'y'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1), ann(path, 2, 2)], tmp)
        self.assertEqual(prompt.count(apb.DEFAULT_REVIEW_INSTRUCTION), 1)
        self.assertIn('Apply the default review instruction (see shared instructions).',
                      prompt)


class FocusTest(unittest.TestCase):
    '''PDF 派生批注：整行/整块仅作上下文，单独强调用户实际选中部分。'''

    def prompt_with_focus(self, focus_text, focus_kind):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['alpha beta gamma'])
            a = ann(path, 1, 1, text='alpha beta gamma')
            a['focus_text'] = focus_text
            a['focus_kind'] = focus_kind
            return apb.build_prompt_for_annotations([a], tmp)

    def test_source_focus_rendered_after_verbatim(self):
        prompt = self.prompt_with_focus('beta', 'source')
        self.assertIn('The passage above is the full line/block, provided as '
                      'context. The user specifically highlighted:', prompt)
        self.assertIn('```latex\nbeta\n```', prompt)
        self.assertNotIn('rendered PDF text', prompt)
        # focus 块必须排在整行/整块 verbatim 块之后
        self.assertLess(prompt.index('Annotated passage (verbatim):'),
                        prompt.index('The user specifically highlighted:'))

    def test_pdf_text_focus_notes_rendered_difference(self):
        prompt = self.prompt_with_focus('β rendered', 'pdf-text')
        self.assertIn('(rendered PDF text; may differ from the source)', prompt)
        self.assertIn('```latex\nβ rendered\n```', prompt)

    def test_no_focus_keeps_original_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['hello'])
            prompt = apb.build_prompt_for_annotations([ann(path, 1, 1)], tmp)
        self.assertNotIn('specifically highlighted', prompt)

    def test_blank_focus_is_ignored(self):
        prompt = self.prompt_with_focus('   ', 'source')
        self.assertNotIn('specifically highlighted', prompt)



class LanguageAndUnsavedTest(unittest.TestCase):
    '''Typst/BibTeX 项目声明与围栏；复制 prompt 未保存契约。'''

    def test_typst_language_preamble_and_fence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'main.typ', ['= Heading', 'Body text'])
            prompt = apb.build_prompt_for_annotations(
                [dict(ann(path, 1, 1, text='= Heading'), language='typst')],
                tmp, interpreter='typst', language='typst')
        self.assertIn('You are working on a Typst project.', prompt)
        self.assertIn('Typst compiler: typst.', prompt)
        self.assertIn('```typst', prompt)
        self.assertNotIn('LaTeX project', prompt)
        self.assertNotIn('```latex', prompt)

    def test_bibtex_language_preamble_and_fence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'refs.bib', ['@article{key, title={T}}'])
            prompt = apb.build_prompt_for_annotations(
                [dict(ann(path, 1, 1, text='@article{key, title={T}}'),
                      language='bibtex')],
                tmp, interpreter='pdflatex', language='bibtex')
        self.assertIn('You are working on a BibTeX project.', prompt)
        self.assertIn('```bibtex', prompt)
        self.assertNotIn('```latex', prompt)

    def test_saved_false_does_not_claim_disk_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['disk old'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, text='buffer new')], tmp, saved=False,
                source_lines={path: ['buffer new\n']})
        self.assertIn('current editor contents', prompt)
        self.assertIn('buffer new', prompt)
        self.assertNotIn('disk old', prompt)
        self.assertNotIn('saved immediately before', prompt)

    def test_source_lines_override_disk_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_file(tmp, 'a.tex', ['disk old'])
            prompt = apb.build_prompt_for_annotations(
                [ann(path, 1, 1, text='buffer new')], tmp,
                source_lines={path: ['buffer new\n']})
        self.assertIn('buffer new', prompt)
        self.assertNotIn('disk old', prompt)

if __name__ == '__main__':
    unittest.main()