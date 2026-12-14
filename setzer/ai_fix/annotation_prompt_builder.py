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

"""把选区批注组装成给 Agent CLI 的 prompt（替代 read 工具的精度契约）。

纯逻辑模块（不依赖 GTK），便于单测。输入是控制器在发送时刻从批注模型
提取的纯数据（文件路径 + 1-based 行区间 + 选区原文 + 用户要求），
发送前调用方已 save_to_disk，保证缓冲区=磁盘、行号精确。

设计要点：
  - 上下文契约 preamble：声明摘录与磁盘逐字一致、行号精确，要求模型
    不要为定位所引文本而重新 read 文件，直接按行号推理和执行。
  - 按文件分组；小文件（≤ WHOLE_FILE_MAX_LINES 行）直接贴全文件带行号，
    大文件贴各批注区间 ±CONTEXT_RADIUS 的并集（重叠区间合并去重）。
  - 每条批注：行区间 + 选区 verbatim 代码块 + 预制指令 + 用户批注。
  - 只读预设（如 Explain）显式标记 response mode，结尾禁止编辑/写入；
    混合批次按批注区分只读项与可编辑项，不能用统一的「直接修改」收尾。
  - 多条批注共用同一条预制指令时（典型场景：全部批注用同一个预设），
    指令上提为「Shared instructions」只写一遍，各批注按预设名引用，
    避免同一段文字在 prompt 里重复 N 次。
"""

import os

from setzer.ai_fix.presets import (
    annotation_preset_instruction,
    annotation_preset_is_read_only,
)
from setzer.ai_fix.prompt_builder import _read_file_lines, MAX_SOURCE_CHARS

# 批注上下文窗口半径（行）：批注区间两端各外扩 RADIUS 行。
CONTEXT_RADIUS = 10

# 小文件阈值：不超过该行数直接贴全文件（最强免读保证）。
WHOLE_FILE_MAX_LINES = 200

# 无预制指令且无用户批注时的默认要求（同样参与「共用只写一遍」去重）。
DEFAULT_REVIEW_INSTRUCTION = (
    'Review the annotated passage and improve it where appropriate.')

READ_ONLY_REQUEST = (
    'Response mode for this annotation: READ-ONLY. Explain in the chat only. '
    'Do not edit, create, delete or write any files, and do not use tools or '
    'shell commands that modify files. Reading and search tools are allowed '
    'only when additional context is necessary.')

EDIT_REQUEST = (
    'Response mode for this annotation: EDIT. Make only the requested changes, '
    'using the given file paths and line numbers.')

FINAL_READ_ONLY_INSTRUCTION = (
    'All requests above are READ-ONLY. Do not call any editing, file-writing, '
    'or command tool that could modify files. Explain the annotated passages '
    'in the chat only, and do not claim that you changed any files.')

FINAL_MIXED_INSTRUCTION = (
    'Obey the response mode of each individual annotation. For READ-ONLY '
    'annotations, do not edit or write files; explain them in the chat only. '
    'For EDIT annotations, carry out only their requested changes, keep them '
    'minimal and focused, and briefly summarize the edits afterwards. Never '
    'apply an EDIT request to a READ-ONLY annotation or an unrelated passage.')

FINAL_EDIT_INSTRUCTION = (
    'Carry out the requests above on the annotated passages. Keep changes '
    'minimal and focused; briefly summarize what you changed afterwards.')


def _normalize_language(language):
    value = (language or 'latex').lower()
    if value in ('bib', 'bibtex'):
        return 'bibtex'
    if value == 'typst':
        return 'typst'
    return 'latex'


def _fence_language(language):
    return _normalize_language(language)


def _context_preamble(cwd, interpreter, language='latex', saved=True):
    '''上下文契约：让模型跳过重复定位，直接开始推理/执行。'''
    norm = _normalize_language(language)
    if norm == 'typst':
        project_line = (
            'You are working on a Typst project. Working directory: {}. '
            'Typst compiler: {}.'.format(cwd or '(unsaved)', interpreter))
    elif norm == 'bibtex':
        project_line = (
            'You are working on a BibTeX project. Working directory: {}. '
            'LaTeX/BibTeX engine used for this document: {}.'.format(
                cwd or '(unsaved)', interpreter))
    else:
        project_line = (
            'You are working on a LaTeX project. Working directory: {}. '
            'LaTeX engine used for this document: {}.'.format(
                cwd or '(unsaved)', interpreter))
    if saved:
        source_line = (
            '- The files below were saved immediately before this message; the '
            'excerpts are verbatim copies of the current on-disk content.')
        line_number_line = (
            '- Line numbers are exact, 1-based, and refer to the current on-disk files.')
    else:
        source_line = (
            '- The excerpts below are verbatim copies of the current editor '
            'contents, including unsaved changes; they may differ from the files on disk.')
        line_number_line = (
            '- Line numbers are exact, 1-based, and refer to the current editor '
            'contents (not necessarily the on-disk files).')
    return '\n'.join([
        project_line,
        '',
        'Context contract (important):',
        source_line,
        line_number_line,
        '- Do NOT re-read these files merely to locate the quoted passages: the '
        'excerpts already contain what you need. Start reasoning directly using '
        'the given file paths and line numbers.',
        '- Only read a file if you genuinely need content outside the provided '
        'excerpts (e.g. the preamble or another section).',
        '- Follow the response mode stated for each annotation. READ-ONLY '
        'annotations never permit file edits; EDIT annotations permit only '
        'their requested changes.',
        '- The editor auto-reloads files after edits; do not ask the user to '
        'save or reload.',
    ])


def _format_numbered_lines(source_lines, start, end, markers=None,
                           language='latex'):
    '''把 [start, end]（1-based 闭区间）格式化为带行号的代码块。

    markers: {line_no: marker_text}，附加在行尾（如批注起点标记）。
    '''
    markers = markers or {}
    lines = ['```{}'.format(_fence_language(language))]
    for ln in range(start, end + 1):
        text = source_lines[ln - 1].rstrip('\n').rstrip('\r')
        marker = markers.get(ln, '')
        lines.append('{:>5}: {}{}'.format(ln, text, marker))
    lines.append('```')
    return '\n'.join(lines)


def _merged_context_ranges(group, total):
    '''各批注区间 ±RADIUS 的并集，合并重叠/相邻区间。

    返回 [(start, end, {annotation_index, ...}), ...]（1-based）。
    '''
    wanted = []
    for idx, ann in enumerate(group):
        s = max(1, ann['start_line'] - CONTEXT_RADIUS)
        e = min(total, ann['end_line'] + CONTEXT_RADIUS)
        wanted.append((s, e, idx))
    wanted.sort()
    merged = []
    for s, e, idx in wanted:
        if merged and s <= merged[-1][1] + 1:
            ps, pe, pidx = merged[-1]
            merged[-1] = (ps, max(pe, e), pidx | {idx})
        else:
            merged.append((s, e, {idx}))
    return merged


def _annotation_number(annotation, fallback):
    '''可见编号优先；旧调用方未提供 number 时保持原枚举行为。'''
    number = annotation.get('number')
    return number if isinstance(number, int) and number > 0 else fallback


def _annotation_marker(annotation, fallback):
    return 'annotation {} starts here'.format(
        _annotation_number(annotation, fallback))


def _group_by_file(annotations):
    '''按 filename 分组，保持原始顺序。'''
    groups = {}
    for ann in annotations:
        groups.setdefault(ann.get('filename'), []).append(ann)
    return groups


def _resolved_request(ann, presets):
    '''解析单条批注的 (预制指令, 去空白后的用户批注)。'''
    return (annotation_preset_instruction(presets, ann.get('preset')),
            (ann.get('comment') or '').strip())


def _shared_instructions(annotations, presets):
    '''找出一条以上批注共用的指令，返回 [(显示标签, 指令文本)]（首次出现顺序）。

    同一段指令只保留一条，标签聚合所有使用它的预设名；无预设且无用户批注
    的默认要求也按同一规则聚合（标签为 Default）。仅被一条批注使用的指令
    不上提——照旧内联在该批注下，避免单条批注多一层引用。
    '''
    entries = []  # [(指令文本, 预设名或 None)]
    for ann in annotations:
        instruction, comment = _resolved_request(ann, presets)
        if instruction:
            entries.append((instruction, ann.get('preset')))
        elif not comment:
            entries.append((DEFAULT_REVIEW_INSTRUCTION, None))

    counts = {}
    names = {}
    order = []
    for text, name in entries:
        counts[text] = counts.get(text, 0) + 1
        if text not in names:
            names[text] = []
            order.append(text)
        if name and name not in names[text]:
            names[text].append(name)

    shared = []
    for text in order:
        if counts[text] < 2:
            continue
        if names[text]:
            label = 'Preset ' + ' / '.join('"{}"'.format(n) for n in names[text])
        else:
            label = 'Default (annotations without a preset)'
        shared.append((label, text))
    return shared


def _annotation_request(ann, presets, shared_texts):
    '''单条批注的要求文本：预制指令 + 用户批注。

    已上提为共用说明的指令只写引用，不重复正文。
    '''
    instruction, comment = _resolved_request(ann, presets)
    if instruction:
        if instruction in shared_texts:
            request = 'Apply preset "{}" (see shared instructions).'.format(
                ann.get('preset'))
        else:
            request = instruction
        if comment:
            request += ' Additional user request: {}'.format(comment)
        return request
    if comment:
        return comment
    if DEFAULT_REVIEW_INSTRUCTION in shared_texts:
        return 'Apply the default review instruction (see shared instructions).'
    return DEFAULT_REVIEW_INSTRUCTION


def build_prompt_for_annotations(annotations, cwd, interpreter='default',
                                 presets=None, language='latex', saved=True,
                                 source_lines=None):
    '''批量批注的 prompt。

    Args:
        annotations: list[dict]，每条含 filename / start_line / end_line /
            text（选区原文）/ comment / preset。行号 1-based，发送时刻现算。
            可选 language 字段覆盖单条批注的代码围栏语言。
        cwd: str，工作目录（绝对路径）。
        interpreter: str，构建器/引擎名（LaTeX 解释器或 Typst 编译器）。
        presets: 预制提示词列表（settings.ai_annotation_presets），None 用内置。
        language: 'latex' / 'typst' / 'bibtex'，项目语言。
        saved: False 表示摘录取自编辑器缓冲区（可能含未保存改动）。
        source_lines: 可选 {filename: list[str]}，直接提供源码行，替代读盘。

    Returns:
        str: 完整 prompt。annotations 为空返回空串。
    '''
    if not annotations:
        return ''
    if presets is None:
        from setzer.ai_fix.presets import ANNOTATION_PRESETS
        presets = ANNOTATION_PRESETS

    parts = [_context_preamble(cwd, interpreter, language, saved), '']

    shared = _shared_instructions(annotations, presets)
    shared_texts = {text for _label, text in shared}
    if shared:
        parts.append('## Shared instructions')
        parts.append('The following requests apply to more than one annotation; each '
                     'is stated once here and referenced by name below.')
        parts.append('')
        for label, text in shared:
            parts.append('- {}: {}'.format(label, text))
        parts.append('')

    total_chars = 0
    truncated = False

    for filename, group in _group_by_file(annotations).items():
        rel_path = os.path.relpath(filename, cwd) if (filename and cwd) else (filename or '(unknown file)')
        parts.append('## File: {}'.format(rel_path))
        if filename:
            parts.append('Absolute path: {}'.format(filename))
        parts.append('')

        group_language = _normalize_language(
            group[0].get('language') or language)
        fence = _fence_language(group_language)

        # 各批注：行区间 + 要求 + 选区 verbatim
        for idx, ann in enumerate(group, start=1):
            number = _annotation_number(ann, idx)
            line_range = '{}-{}'.format(ann['start_line'], ann['end_line']) \
                if ann['end_line'] != ann['start_line'] else str(ann['start_line'])
            parts.append('### Annotation {} (lines {})'.format(number, line_range))
            parts.append('Request: {}'.format(
                _annotation_request(ann, presets, shared_texts)))
            if annotation_preset_is_read_only(presets, ann.get('preset')):
                parts.append(READ_ONLY_REQUEST)
            else:
                parts.append(EDIT_REQUEST)
            parts.append('Annotated passage (verbatim):')
            selection = (ann.get('text') or '').rstrip('\n')
            parts.append('```{}\n{}\n```'.format(fence, selection))
            focus_text = (ann.get('focus_text') or '').strip()
            if focus_text:
                # PDF 派生批注：整行/整块仅作上下文，单独强调用户实际选中部分。
                parts.append('The passage above is the full line/block, provided as '
                             'context. The user specifically highlighted:')
                if ann.get('focus_kind') == 'pdf-text':
                    parts.append('(rendered PDF text; may differ from the source)')
                parts.append('```{}\n{}\n```'.format(fence, focus_text))
            parts.append('')

        # 上下文：小文件全贴，大文件合并区间摘录
        if source_lines is not None and filename in source_lines:
            file_lines = source_lines[filename]
        else:
            file_lines = _read_file_lines(filename) if filename else None
        if not file_lines:
            parts.append('(source context unavailable — read the file if needed)')
            parts.append('')
            continue
        total = len(file_lines)

        if total <= WHOLE_FILE_MAX_LINES:
            marker_lists = {}
            for idx, ann in enumerate(group, start=1):
                marker_lists.setdefault(ann['start_line'], []).append(
                    _annotation_marker(ann, idx))
            markers = {line: '  <-- ' + '; '.join(items)
                       for line, items in marker_lists.items()}
            block = _format_numbered_lines(file_lines, 1, total, markers,
                                           language=group_language)
            if total_chars + len(block) <= MAX_SOURCE_CHARS:
                parts.append('Full file content (with exact line numbers):')
                parts.append(block)
                total_chars += len(block)
            else:
                truncated = True
                parts.append('(file content omitted: prompt length limit reached)')
        else:
            parts.append('Relevant source context (with exact line numbers):')
            for s, e, idx_set in _merged_context_ranges(group, total):
                markers = {}
                for idx in sorted(idx_set):
                    ann = group[idx]
                    marker = _annotation_marker(ann, idx + 1)
                    if ann['start_line'] in markers:
                        markers[ann['start_line']] += '; ' + marker
                    else:
                        markers[ann['start_line']] = '  <-- ' + marker
                block = _format_numbered_lines(file_lines, s, e, markers,
                                               language=group_language)
                if total_chars + len(block) > MAX_SOURCE_CHARS:
                    truncated = True
                    parts.append('(further context truncated to avoid prompt length limit)')
                    break
                parts.append(block)
                total_chars += len(block)
        parts.append('')

    if truncated:
        parts.append('Note: some context was truncated; read those files only if the '
                     'provided excerpts are insufficient.')
        parts.append('')
    read_only_flags = [
        annotation_preset_is_read_only(presets, ann.get('preset'))
        for ann in annotations
    ]
    if all(read_only_flags):
        parts.append(FINAL_READ_ONLY_INSTRUCTION)
    elif any(read_only_flags):
        parts.append(FINAL_MIXED_INSTRUCTION)
    else:
        parts.append(FINAL_EDIT_INSTRUCTION)
    return '\n'.join(parts)


def build_prompt_for_selection(filename, start_line, end_line, text, cwd,
                               comment='', preset=None, interpreter='default',
                               presets=None, language='latex', saved=True,
                               source_lines=None):
    '''单条直发（右键「Send Selection to Agent」）：同格式包一条临时批注。'''
    return build_prompt_for_annotations(
        [{'filename': filename, 'start_line': start_line, 'end_line': end_line,
          'text': text, 'comment': comment, 'preset': preset,
          'language': language}],
        cwd, interpreter=interpreter, presets=presets, language=language,
        saved=saved, source_lines=source_lines)