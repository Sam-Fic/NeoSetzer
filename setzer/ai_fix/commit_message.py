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

'''AI 生成提交信息所需的纯文本处理。

执行器只负责拿到 stdout；把「diff 截断」和「输出清洗」放在这里，便于
无 GTK 的单元测试直接覆盖，也避免 CLI 日志/围栏污染输入框。
'''

import re


# ANSI CSI 与 OSC 序列（Agent CLI 在非 tty 下通常不输出颜色，但 pi /
# opencode 的日志行可能带转义）。
ANSI_ESCAPE_RE = re.compile(
    r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))')

FENCE_RE = re.compile(r'```[^\n]*\n(.*?)```', re.S)

# 模型常见的开场白：「Here is the commit message:」「提交信息：」。
LEADING_LABEL_RE = re.compile(
    r"^(?:here(?:'s| is| are)?[^\n:]*|commit message|message|"
    r'submitted message)\s*[:：]\s*$', re.IGNORECASE)

TRUNCATION_MARKER = '... [diff truncated]'


def strip_ansi(text):
    '''去掉 ANSI 控制序列；None 当空串。'''
    if not text:
        return ''
    return ANSI_ESCAPE_RE.sub('', text)


def _byte_len(text):
    return len(text.encode('utf-8'))


def _cut_to_bytes(text, limit):
    '''按行累加到不超过 limit 字节；单行本身超限时按字符边界硬切。'''
    if limit <= 0:
        return ''
    lines = text.splitlines(True)
    kept = []
    used = 0
    for line in lines:
        size = _byte_len(line)
        if used + size <= limit:
            kept.append(line)
            used += size
            continue
        remaining = limit - used
        if remaining > 0:
            chunk = line
            while chunk and _byte_len(chunk) > remaining:
                chunk = chunk[:-1]
            if chunk:
                kept.append(chunk)
        break
    return ''.join(kept)


def truncate_diff(text, max_bytes):
    '''按 `diff --git` 文件块截断 unified diff，避免截在块中间。

    超过上限时保留完整文件块，末尾加 TRUNCATION_MARKER；若第一个文件块
    本身就超限，退化为按行截断该块（仍不切在行中间）。
    '''
    text = text or ''
    if max_bytes <= 0:
        return TRUNCATION_MARKER
    if _byte_len(text) <= max_bytes:
        return text

    marker = '\n' + TRUNCATION_MARKER + '\n'
    budget = max_bytes - _byte_len(marker)
    if budget <= 0:
        return TRUNCATION_MARKER

    # split 保留每块的起始位置：preamble（若有）作为第一块的一部分。
    parts = re.split(r'(?m)^(?=diff --git )', text)
    kept = []
    used = 0
    kept_block = False
    for part in parts:
        if not part:
            continue
        size = _byte_len(part)
        if used + size <= budget:
            kept.append(part)
            used += size
            if part.startswith('diff --git '):
                kept_block = True
            continue
        remaining = budget - used
        # 已经有完整文件块时，宁可少一个文件也不留下半截块；只有第一块
        # 本身就超限时才按行硬截。
        if remaining > 0 and not kept_block and part.startswith('diff --git '):
            floor = _cut_to_bytes(part, remaining)
            if floor.strip():
                kept.append(floor.rstrip() + '\n')
        break

    if not kept:
        return TRUNCATION_MARKER
    return ''.join(kept).rstrip() + marker


def clean_commit_message(raw):
    '''把 CLI stdout 清洗成可直接填入输入框的提交信息。

    处理顺序：ANSI → CRLF → 优先取 Markdown 围栏内容 → 去掉包裹引号与
    开场白 → 收掉首尾空白/空行。清洗后为空时由调用方按失败处理。
    '''
    text = strip_ansi(raw).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not text:
        return ''

    fenced = FENCE_RE.search(text)
    if fenced is not None:
        text = fenced.group(1).strip()

    # 整体被引号/反引号包住时去掉一层。
    for quote in ('"""', "'''", '`', '"', "'"):
        if (len(text) > 2 * len(quote)
                and text.startswith(quote) and text.endswith(quote)):
            text = text[len(quote):-len(quote)].strip()
            break

    lines = text.split('\n')
    while lines and (not lines[0].strip()
                     or LEADING_LABEL_RE.match(lines[0].strip())):
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()

    return '\n'.join(lines).strip()