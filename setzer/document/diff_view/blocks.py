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
# latexdiff 处理 \cite 等命令时会在 \DIFadd/\DIFdel 里包一层
# ``\mbox{%DIFAUXCMD ... }\hskip0pt%DIFAUXCMD``。这是排版辅助宏，
# 不是用户源码的一部分；展示和按文本定位源码前要去掉，否则会显示
# 原始宏，且 Revert/合成预览都找不到对应的正文位置。
_AUX_WRAPPER_RE = re.compile(
    r'\\mbox\s*\{\s*%DIFAUXCMD(?:\r?\n)?\s*(.*?)\s*\}\s*'
    r'\\hskip0pt\s*%DIFAUXCMD(?:\r?\n)?', re.S)
_AUX_COMMENT_RE = re.compile(r'%DIFAUXCMD[^\n]*(?:\n|$)')


def clean_latexdiff_text(text):
    '''去掉 latexdiff 的辅助包裹，恢复用户源码里的写法。'''
    if not text:
        return text
    cleaned = _AUX_WRAPPER_RE.sub(lambda match: match.group(1), text)
    return _AUX_COMMENT_RE.sub('', cleaned)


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
       此时用行号插入点，但只在**整行删除**时才认：old_text 自带换行
       （多行被删），或 compare 指向的那一行现在已经是空的。行中删除
       没有列号，插到行首就是把旧文本塞进别人的行里——直接拒绝，与
       `synthetic_change_edit` 同一把尺子。
    3. 任何一步不唯一/越界/无法确认 → None，调用方给失败反馈。

    行号是 compare 那一刻的坐标，用户在这之后插删过行就会漂移，所以
    纯删除这条路径**只认"能自证"的形态**（整行），其余一律不做。
    '''
    new_text = clean_latexdiff_text(change.get('new_text') or '')
    if new_text:
        needle = new_text
        first = current_text.find(needle)
        if first < 0:
            return None
        if current_text.find(needle, first + 1) >= 0:
            # 多处命中：不敢猜是哪一处。
            return None
        return first, first + len(needle)

    # 纯删除：在当前正文里没有可搜索的新文本，只能按行号插回旧文本。
    # 只认整行删除（见 docstring）：行中删除没有列号，行号又可能已经漂移，
    # 插到行首等于把旧文本塞进别人的行里。
    line = change.get('line')
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return None
    old_text = clean_latexdiff_text(change.get('old_text') or '')
    lines = current_text.split('\n')
    index = line - 1
    if index >= len(lines):
        # 行号已经超出当前正文：正文被删改过，行号不可信（越界插入还会
        # 丢掉行分隔符）。宁可不做。
        return None
    offset = 0
    for preceding in lines[:index]:
        offset += len(preceding) + 1
    # 整行删除有两种自证形态：旧文本自己以换行收尾（多行被删），或
    # compare 指向的那一行现在已经是空的。两者都不成立就是行中删除。
    whole_line = old_text.endswith('\n') or old_text.endswith('\r')
    if not whole_line and lines[index].strip():
        return None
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
    return start, end, clean_latexdiff_text(change.get('old_text') or '')


# ---- 临时预览：合成"已接受状态" ----
#
# 这里的定位器只服务于"生成一份临时 PDF"，绝不用于真正写回文档：
# 写回必须宁可不做（locate_change），生成预览可以在行号限定下多认几种
# 位置，但结果交付前还要做数量/文本自检。两套规则刻意分开，避免为了
# 预览放宽条件而误改用户正文。

def _line_bounds(text, line):
    '''1-based 行号 → 该行内容在 text 里的 [start, end)（不含行尾换行）。'''
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return None
    start = 0
    for _ in range(line - 1):
        newline = text.find('\n', start)
        if newline < 0:
            return None
        start = newline + 1
    end = text.find('\n', start)
    if end < 0:
        end = len(text)
    return start, end


def synthetic_change_edit(change, current_text):
    '''生成临时预览用的反向编辑；比 rejection_edit 多一层行号消歧。

    规则：
      * new_text 非空：只在 change['line'] 那一行内找唯一命中；行内没有
        或有多处时，退回"全文唯一命中"。仍不唯一则返回 None。
      * new_text 为空（纯删除）：只有整行删除（old_text 以换行收尾 /
        目标行为空）才敢在行首插回；行中删除没有列号，直接拒绝——宁可
        不给临时预览，也不合成一份错位的旧稿。
    '''
    new_text = clean_latexdiff_text(change.get('new_text') or '')
    if new_text:
        positions = []
        start = current_text.find(new_text)
        while start >= 0:
            positions.append(start)
            start = current_text.find(new_text, start + 1)
        if not positions:
            return None
        bounds = _line_bounds(current_text, change.get('line'))
        if bounds is not None:
            within = [pos for pos in positions if bounds[0] <= pos <= bounds[1]]
            if len(within) == 1:
                return within[0], within[0] + len(new_text)
        if len(positions) == 1:
            return positions[0], positions[0] + len(new_text)
        return None

    old_text = clean_latexdiff_text(change.get('old_text') or '')
    bounds = _line_bounds(current_text, change.get('line'))
    if not old_text or bounds is None:
        return None
    line_start, line_end = bounds
    whole_line = not current_text[line_start:line_end].strip()
    # 与 locate_change 同一把尺子：old_text 必须以换行收尾（多行被删），或
    # 目标行现在是空的。'a\nb' 这种不含尾换行的"多行"插到行首会把后面的
    # 行接在它尾巴上，同样是错位。
    if old_text.endswith('\n') or old_text.endswith('\r') or whole_line:
        return line_start, line_start
    return None


def apply_reverse_edits(edits, text):
    '''把 (start, end, replacement, order) 倒序应用到 text。

    所有 start/end 都按**原始** text 计算，所以从后往前替换；相同 start 时
    按 order 倒序，保持多段插入的先后关系。
    '''
    ordered = sorted(edits, key=lambda item: (item[0], item[1], item[3]),
                     reverse=True)
    for start, end, replacement, _order in ordered:
        text = text[:start] + replacement + text[end:]
    return text


def rebind_block_ids(changes, references):
    '''把合成 compare 的 changes 指回全量结果里的 block_id（严格 1:1）。

    合成时先撤掉待审块，再 compare；同一块在两次 compare 里的 old/new
    文本通常一致，但 occurrence 是在各自列表内计数的，直接沿用合成指纹
    会把"同文本另一处"的 id 串过去。这里按 (file, line) + 文本对齐，
    任何一边多出/对不上就整体失败——调用方应放弃临时预览，绝不把合成
    指纹写进持久的 accepted 集合。
    '''
    def key(change):
        return (change.get('file'), change.get('line'),
                _normalize(change.get('old_text')),
                _normalize(change.get('new_text')))

    buckets = {}
    for reference in references or ():
        if not reference.get('block_id'):
            return None
        buckets.setdefault(key(reference), []).append(reference)

    assigned = set()
    for change in changes or ():
        bucket = buckets.get(key(change))
        if not bucket:
            return None
        reference = bucket.pop(0)
        block_id = reference['block_id']
        if block_id in assigned:
            return None
        assigned.add(block_id)
        change['block_id'] = block_id

    if any(bucket for bucket in buckets.values()):
        return None
    return changes


# ---- 持久化 ----

def dump_accepted(accepted_ids):
    '''接受集合 → 可写进文档状态的普通列表（去重且排序，避免无谓 diff）。'''
    return sorted(set(str(item) for item in (accepted_ids or ()) if item))


def load_accepted(raw):
    '''从文档状态读回接受集合；类型不对就当空集，绝不让脏数据炸掉恢复。'''
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(item) for item in raw if isinstance(item, str) and item}
