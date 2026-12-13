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

'''光标所在 LaTeX 命令的识别（纯逻辑，无 GTK 依赖）。

供「光标处命令速查」（Shift+F1）使用：把光标落点解析成一个手册里能查到的
名字。只解析**当前一行**的文本——调用方传行文本 + 行内偏移，所以开销与文件
长度无关，逐次触发也不心虚（不要为此扫描整份缓冲）。

刻意不做的两件事：

- 不解析可选参数/星号形式：``\\section*{...}`` 查的是 ``section`` 那一页，
  手册页本就涵盖星号形式。
- 不跨行找 ``\\begin{``：环境中括号写在同一行是惯例；跨行时退回「无命令」
  并保持安静，比猜错一个页面对用户更有害。
'''

import re


# 控制词：反斜杠 + 连续 ASCII 字母。LaTeX 控制词定义如此（@ 只在宏包内部
# 可取，用户文档里 \\foo@bar 不是合法控制词）。
# 后向断言排除控制符号（\\% \\\\ 之类），它们没有手册页可查。
_CONTROL_WORD = re.compile(r'\\([A-Za-z]+)')

# 环境名：\begin{tabular} / \end{tabular}，允许花括号内侧空白。
_ENVIRONMENT = re.compile(r'\\(?:begin|end)\s*\{([^{}]*)\}')

# 索引标题/章节里的分词（``\neq`` → ['neq']，``tabular environment`` →
# ['tabular', 'environment']）：比较命令名时忽略反斜杠与标点。
_WORD = re.compile(r'[a-z0-9]+')


def command_at_offset(line, offset):
    '''返回光标处的 ``(name, is_environment)``；不在命令上时返回 ``None``。

    命中窗口只覆盖「光标落在名字内部或紧接其后」：

    - ``\\tab|ular``、``\\tabular|`` 命中 ``tabular``；
    - ``\\tabularx|`` 不命中 ``tabular``——控制词必须整体取自同一段字母，
      「前缀相同」不算，否则 ``\\section`` 会把光标停在 ``\\sub`` 处也报
      ``section``；
    - ``\\begin{tab|ular}``、``\\begin{tabular}|`` 命中环境 ``tabular``。
    '''
    if not line:
        return None

    for match in _ENVIRONMENT.finditer(line):
        start, end = match.span(1)
        # 环境按「整个 \begin{...} / \end{...} 构造」命中：光标停在
        # \begin、花括号、环境名或右花括号上都算。环境名本身是 {} 里的
        # 独立记号，没必要让用户在四个字符里对位。
        if match.start() <= offset <= match.end():
            name = match.group(1).strip()
            return (name, True) if name else None

    for match in _CONTROL_WORD.finditer(line):
        start, end = match.span(1)
        if start <= offset <= end:
            return (match.group(1), False)
    return None


def _words(text):
    return _WORD.findall((text or '').lower())


def pick_page(name, rows):
    '''在帮助索引行里挑出与命令名最贴切的一页；无命中返回 ``None``。

    rows 为 ``[[uri_ending, title, section], ...]``（整份索引或其中的一段）。

    为什么不直接用模糊搜索的前几名：``\\tabular`` 的结果里挤满了 "tabular"
    章节下的 ``\\arrayrulewidth``、``&amp;`` 之类条目——它们确实在讲
    tabular，但不是**这条命令**的那一页。速查要的是标题本身就等于命令名
    的那一条，所以这里按「标题整体 / 标题以它开头 / 标题含它 / 章节命中」
    排序，同一档内保持索引顺序（稳定、可预测）。
    '''
    target = _words(name)
    if not target:
        return None
    best = None
    best_score = 0
    for row in rows:
        title = _words(row[1])
        section = _words(row[2])
        if title == target:
            score = 100
        elif title[:len(target)] == target:
            score = 80
        elif all(word in title for word in target):
            score = 60
        elif section == target:
            score = 40
        elif all(word in section for word in target):
            score = 20
        else:
            continue
        if score > best_score:
            best, best_score = row, score
    return best
