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

'''逐块处置：接受（不再标记）与撤销（写回旧文本）。

Diff 是"相对基线"的持续视图，所以它天然会一直显示同一批改动。反复审阅时
用户真正需要的是两件事：

* **接受**：这一块我看过了、认可了，别再画高亮、别再进导航、别计入未读。
  但**不改文档**——接受是纯显示层的决定。
* **撤销**：这一块我不要，把旧文本写回去。

接受必须能在"同一块内容再次变化"时自动失效，否则用户改了它却还看不到，
会以为功能坏了。所以接受记录的不是序号，而是**内容指纹**：

    指纹 = 归一化(old_text) + 归一化(new_text) + 同指纹的出现序号

归一化只做排版无关的收敛（压空白、统一换行），不做语义处理——过度归一化
会让"两处不同的改动"撞成同一个指纹，导致一处被接受、另一处跟着消失。

撤销是**写文档**的操作，因此宁可拒绝也不猜：只有旧文本在新正文里唯一命中
时才执行，命中多处或零处都返回失败并说明原因，绝不顺手改错地方。
'''

import hashlib
import re

# 归一化：把连续空白压成一个空格、去掉首尾空白。换行在 old_text/new_text
# 里已经是行分隔符，这里统一成 \n 保留结构（块粒度就是按行切的）。
_WHITESPACE = re.compile(r'[ \t\u00a0]+')


def _normalize(text):
    if not text:
        return ''
    lines = [line.strip() for line in (text or '').replace('\r\n', '\n')
             .replace('\r', '\n').split('\n')]
    return '\n'.join(_WHITESPACE.sub(' ', line) for line in lines).strip()


def fingerprint(change, occurrence=0):
    '''一处改动的稳定指纹。

    `occurrence` 是"具有同样的 old/new 文本的第几处"（0-based）：同一段话
    在两处被改成同样的内容时，光靠文本无法区分，得靠出现次序。次序在
    文档结构变化时可能漂移，但那时文本通常也跟着变了，指纹本来就会失效。
    '''
    payload = '\x00'.join((
        change.get('kind') or '',
        _normalize(change.get('old_text')),
        _normalize(change.get('new_text')),
        str(occurrence),
    ))
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def fingerprint_changes(changes):
    '''给一批 changes 标上 block_id（就地写回并返回列表）。

    同指纹的第 N 次出现带 occurrence=N，避免"接受了一处、另一处也消失"。
    '''
    seen = {}
    for change in changes or ():
        if not isinstance(change, dict):
            continue
        base = fingerprint(change, 0)
        occurrence = seen.get(base, 0)
        seen[base] = occurrence + 1
        change['block_id'] = fingerprint(change, occurrence)
    return changes


# ---- 接受 ----

def split_accepted(changes, accepted_ids):
    '''按"是否已被接受"把 changes 分成 (待看, 已接受)。

    已接受的块保留在结果里（用户仍可在弹窗/列表里查看），但不参与绘制、
    导航与计数。这样"接受"是收起而不是删除——想反悔时还有据可查。
    '''
    accepted = set(accepted_ids or ())
    pending = []
    done = []
    for change in changes or ():
        if not isinstance(change, dict):
            continue
        if change.get('block_id') in accepted:
            done.append(change)
        else:
            pending.append(change)
    return pending, done


# ---- 撤销 ----

def locate_change(change, current_text):
    '''在**当前正文**里定位一处改动，返回 (start, end) 或 None。

    为什么不能直接信 `line`：compare 的行号是相对它那次构建时的正文，
    用户可能已经在这之前插删过行。所以按文本定位、行号只作为校验。

    定位规则（宁可不做，也不改错地方）：
    1. `new_text` 非空 → 找它的全部出现位置；必须**唯一**命中才返回。
    2. `new_text` 为空（纯删除块）→ 用 `old_text` 的上下文无法定位，
       此时用行号插入点。
    3. 任何一步不唯一/越界 → None，调用方给失败反馈。
    '''
    new_text = change.get('new_text') or ''
    if new_text:
        needle = new_text
        first = current_text.find(needle)
        if first < 0:
            return None
        if current_text.find(needle, first + 1) >= 0:
            # 多处命中：不敢猜是哪一处。
            return None
        return first, first + len(needle)

    # 纯删除：在当前正文里没有可搜索的新文本，只能按行号插入回旧文本。
    line = change.get('line')
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return None
    lines = current_text.split('\n')
    index = min(line - 1, len(lines))
    offset = 0
    for preceding in lines[:index]:
        offset += len(preceding) + 1
    return offset, offset


def rejection_edit(change, current_text):
    '''算"撤销这一块"要做的文本替换，返回 (start, end, replacement) 或 None。

    replacement 是旧文本；纯新增块（old_text 为空）的 replacement 就是空串
    （删掉这段）。
    '''
    position = locate_change(change, current_text)
    if position is None:
        return None
    start, end = position
    return start, end, change.get('old_text') or ''


# ---- 持久化 ----

def dump_accepted(accepted_ids):
    '''接受集合 → 可写进文档状态的普通列表（去重且排序，避免无谓 diff）。'''
    return sorted(set(str(item) for item in (accepted_ids or ()) if item))


def load_accepted(raw):
    '''从文档状态读回接受集合；类型不对就当空集，绝不让脏数据炸掉恢复。'''
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(item) for item in raw if isinstance(item, str) and item}
