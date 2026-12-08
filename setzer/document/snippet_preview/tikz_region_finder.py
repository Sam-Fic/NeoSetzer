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

'''TikZ 图片段扫描（纯逻辑，无 gi 依赖，headless 可测）。

从 parser 已配对的 block 列表里找「offset 所在的 tikzpicture 环境」，
供侧栏实时预览按光标位置取片段。

数据源是 parser_latex 的 symbols['blocks']：每条为
``[begin_offset, end_offset, begin_line, end_line, env_name(, title)]``，
按 begin_offset 排序，end_offset 为 None 表示未闭合。配对是按环境名
各自 LIFO 做的，因此 tikzpicture 内嵌的 scope / axis 等环境不影响外层
tikzpicture 的配对结果。

与数学区域扫描一致地排除 verbatim/lstlisting 内的示例代码：blocks 是
纯正则产物，文档里贴一段 ``\\begin{tikzpicture}`` 示例同样会被配对。
'''

from bisect import bisect_right
import re
from typing import NamedTuple, List, Optional

from setzer.document.snippet_preview.math_region_finder import (
    scan_comment_spans, scan_verbatim_spans)

# 支持光标跟随预览的环境。pgfplots 的 axis 等同类环境理论可用同一条
# 编译路径，但它们的 preamble 依赖更重（\\pgfplotsset 等），暂不纳入。
_TIKZ_ENVIRONMENTS = frozenset((
    'tikzpicture',
))

_BEGIN_OR_END_RE = re.compile(
    r'\\(begin|end)\s*\{(?P<env>[A-Za-z0-9@]+\*?)\}')


class TikzRegion(NamedTuple):
    start: int   # 环境起点（\begin 的反斜杠 offset）
    end: int     # 环境终点（\end{tikzpicture} 的 } 后一位，Python 切片语义）
    raw: str     # 区域源文本 text[start:end]，含 \begin/\end 与可选参数
    env: str     # 环境名（保留星号等原始形态）


def _in_spans(starts, spans, offset):
    '''有序、互不重叠的 [start, end) 区间是否覆盖 offset。'''
    index = bisect_right(starts, offset) - 1
    return index >= 0 and offset < spans[index][1]


def _valid_tikz_blocks(text, inactive):
    '''按有效 begin/end 重新配对 tikzpicture。

    parser 的 blocks 是不识别注释的 LIFO 结果。注释示例里的 end 可能
    提前关掉真实外层图，因此只要文档存在注释或 verbatim，就以同一套
    注释/字面文本规则重扫这些标记，而不直接信任原配对。
    '''
    stack = []
    blocks = []
    for match in _BEGIN_OR_END_RE.finditer(text):
        if match.group('env') not in _TIKZ_ENVIRONMENTS:
            continue
        position = match.start()
        if inactive(position):
            continue
        if match.group(1) == 'begin':
            stack.append(position)
        elif stack:
            begin = stack.pop()
            blocks.append([begin, position, 0, 0, match.group('env')])
    return blocks


def find_tikzpicture_at(blocks: List[list], text: str, offset: int) -> Optional[TikzRegion]:
    '''offset 所在的 tikzpicture 区域；不在任何图内返回 None。

    blocks 须为 parser 的 symbols['blocks']。多命中时取跨度最小者
    （内层优先），未闭合或环境名后缺 ``}`` 的块直接丢弃——宁可不出图，
    不给错误区域。
    '''
    verbatim_spans = scan_verbatim_spans(text)
    verbatim_starts = [span[0] for span in verbatim_spans]
    comment_spans = scan_comment_spans(text)
    comment_starts = [span[0] for span in comment_spans]

    def inactive(position):
        return (_in_spans(verbatim_starts, verbatim_spans, position)
                or _in_spans(comment_starts, comment_spans, position))

    # 光标本身在注释/verbatim 里时，即使位置落在某个有效外层图的字符
    # 区间内，也不预览那段源码中的示例。
    if inactive(offset):
        return None

    if comment_spans or verbatim_spans:
        blocks = _valid_tikz_blocks(text, inactive)

    best = None
    for block in blocks:
        if len(block) < 5:
            continue
        env = block[4]
        if env not in _TIKZ_ENVIRONMENTS:
            continue
        begin = block[0]
        end_keyword = block[1]
        if begin is None or end_keyword is None:
            continue
        # 注释掉的 \begin 不能开启候选；注释掉的 \end 也不能闭合候选。
        if inactive(begin) or inactive(end_keyword):
            continue
        # block[1] 指向 \end 的反斜杠，区域的真实终点是环境名的右花括号。
        close_brace = text.find('}', end_keyword)
        if close_brace == -1:
            continue
        end = close_brace + 1
        if not (begin <= offset < end):
            continue
        if best is None or (end - begin) < (best[1] - best[0]):
            best = (begin, end, env)

    if best is None:
        return None

    start, end, env = best
    return TikzRegion(start, end, text[start:end], env)
