#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''纯 Python 文本偏移与编辑换算（不依赖 gi，可无头测试）。

约定：NeoSetzer / GTK TextBuffer 的偏移是 Unicode code point 数（Python
字符串下标），Yjs 的偏移是 UTF-16 code unit 数。跨进程协议里统一传
code-point 偏移，由 sidecar 在 Y.Text 边界换算为 UTF-16。
'''

import difflib


def clamp_cp(text, offset):
    if offset is None or offset < 0:
        return 0
    if offset > len(text):
        return len(text)
    return int(offset)


def cp_to_utf16(text, cp_offset):
    '''code-point 下标 → UTF-16 code unit 下标（越界自动夹取）。'''
    cp_offset = clamp_cp(text, cp_offset)
    if cp_offset == len(text):
        extra = 0
        for ch in text:
            extra += 2 if ord(ch) > 0xFFFF else 1
        return extra
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text[:cp_offset])


def utf16_to_cp(text, u16_offset):
    '''UTF-16 code unit 下标 → code-point 下标（落在代理对中间时取字符前）。'''
    if u16_offset is None or u16_offset <= 0:
        return 0
    u16 = 0
    for index, ch in enumerate(text):
        nxt = u16 + (2 if ord(ch) > 0xFFFF else 1)
        if nxt > u16_offset:
            return index
        u16 = nxt
    return len(text)


def compute_edits(old_text, new_text):
    '''计算把 old_text 变成 new_text 的非重叠最小编辑列表。

    返回按 from 升序排列的 dict 列表：{'from': cp, 'to': cp, 'text': str}。
    应用在 old_text 坐标系下，因此调用方若要原地替换缓冲区，应按 from
    从大到小（reversed）应用，或者使用 apply_edits。
    '''
    if old_text == new_text:
        return []
    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    edits = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        edits.append({'from': i1, 'to': i2, 'text': new_text[j1:j2]})
    return edits


def diff_single_span(old_text, new_text):
    '''用二分公共前后缀快速求出单个连续替换区间（C 级切片比较，~O(log N) 次比较）。

    返回 {'from', 'to', 'text'} 或 None（两串相等时）。用于把缓冲区的最终
    文本与 sidecar 影子文本对齐（保存/编译前兜底同步）。
    '''
    if old_text == new_text:
        return None
    lo, hi = 0, min(len(old_text), len(new_text))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if old_text[:mid] == new_text[:mid]:
            lo = mid
        else:
            hi = mid - 1
    prefix = lo
    max_suffix = min(len(old_text), len(new_text)) - prefix
    slo, shi = 0, max_suffix
    while slo < shi:
        mid = (slo + shi + 1) // 2
        if old_text[len(old_text) - mid:] == new_text[len(new_text) - mid:]:
            slo = mid
        else:
            shi = mid - 1
    suffix = slo
    return {
        'from': prefix,
        'to': len(old_text) - suffix,
        'text': new_text[prefix:len(new_text) - suffix],
    }


def apply_edits(text, edits):
    '''把 code-point 坐标系下非重叠的编辑列表应用到字符串。'''
    pieces = []
    cursor = 0
    for edit in sorted(edits, key=lambda item: item['from']):
        start = clamp_cp(text, edit['from'])
        end = max(start, clamp_cp(text, edit['to']))
        if start < cursor:
            # 重叠区间按防御策略跳过，避免重复插入导致正文翻倍。
            continue
        pieces.append(text[cursor:start])
        pieces.append(edit.get('text', ''))
        cursor = end
    pieces.append(text[cursor:])
    return ''.join(pieces)
