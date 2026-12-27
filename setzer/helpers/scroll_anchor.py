#!/usr/bin/env python3
# coding: utf-8
#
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

'''源码编辑器的滚动位置锚点：行号 + 行文本。

会话恢复过去只存 vadjustment 的**绝对像素偏移**。像素偏移依赖「当时的折行
宽度」：窗口宽度一变（换分辨率、拖动窗口边、编辑器字号变化），同样的像素
落在完全不同的内容上——实测宽度从 1200px 变成 600px 后，偏移对应的字符位置
相差约 1.4 万字符，看起来就是「打开后停在了别的地方」。

行号也不够：文档他处增删行后行号整体平移。这里沿用代码折叠（folded_regions）
与书签（bookmarks）的既有做法——**内容锚点**：行号 + 该行文本。恢复时先看
行号处的文本是否仍一致，一致就直接用；不一致就在全文里找文本相同、且离原
行号最近的那一行。文档被编辑过也停得住。

刻意不 import gi：本模块只处理「行号 ↔ 文本 ↔ 行号」的纯逻辑，缓冲区读写
由调用方（DocumentView）提供，便于直接单测。
'''


class ScrollAnchor:
    '''编辑器视口顶部的位置锚点。

    line: 视口顶部所在行（0-based）。
    text: 该行的文本内容（不含换行符）；None 表示未知（老状态文件）。
    offset_in_line: 顶部字符在其显示行内被卷掉的像素数。
        自动换行下一行可能占多个显示行，纯行号不足以还原「停在行的哪个
        高度」，故一并记录。
    '''

    __slots__ = ('line', 'text', 'offset_in_line')

    def __init__(self, line, text, offset_in_line=0.0):
        self.line = line
        self.text = text
        self.offset_in_line = offset_in_line

    def to_dict(self):
        '''序列化成可写进 JSON 的 dict。'''
        return {
            'line': int(self.line),
            'text': self.text,
            'offset_in_line': float(self.offset_in_line),
        }

    @classmethod
    def from_dict(cls, data):
        '''从持久化 dict 还原；字段缺失或类型不对时返回 None。

        老状态文件只有 scroll_offset，没有锚点——由调用方回退到像素恢复。
        '''
        if not isinstance(data, dict):
            return None
        line = data.get('line')
        if isinstance(line, bool) or not isinstance(line, int) or line < 0:
            return None
        text = data.get('text')
        if text is not None and not isinstance(text, str):
            return None
        offset = data.get('offset_in_line', 0.0)
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            offset = 0.0
        return cls(line, text, float(offset))

    def __eq__(self, other):
        if not isinstance(other, ScrollAnchor):
            return NotImplemented
        return (self.line == other.line and self.text == other.text
                and self.offset_in_line == other.offset_in_line)


def resolve_line(anchor, line_texts):
    '''按内容锚点解析出当前缓冲区里的目标行号。

    line_texts: 行号 -> 文本 的可查询序列（通常是 list）。

    解析顺序：
    1. 行号处的文本与锚点一致 → 直接用该行号（文档没动过，最快路径）；
    2. 行号处的文本已变（文档他处增删行导致平移）→ 在全文里找文本相同、
       且离原行号最近的那一行；
    3. 找不到 → 返回 None，由调用方回退到像素偏移恢复。

    锚点没有文本（老格式）时只能按行号尽力而为。
    '''
    if anchor is None:
        return None
    line = anchor.line
    count = len(line_texts)
    if count == 0:
        return None
    if line >= count:
        line = count - 1
    if anchor.text is None:
        # 只有行号：行号仍在范围内就用它（尽力而为）。
        return line
    if line_texts[line] == anchor.text:
        return line
    # 行号处内容已变：按文本找离原行号最近的匹配行。
    best = None
    best_distance = None
    for index, text in enumerate(line_texts):
        if text != anchor.text:
            continue
        distance = abs(index - anchor.line)
        if best_distance is None or distance < best_distance:
            best = index
            best_distance = distance
    return best
