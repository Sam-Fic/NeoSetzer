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

"""PDF 选区 → 源码映射（SyncTeX 反查 + 整行/整块扩展）。

预览的块吸附与「PDF 选区 → 批注/直发」共用本模块。所有 synctex subprocess
查询在后台线程跑；poppler 与 Gtk buffer 的读取一律在主线程预提取后传入
（线程里只做 subprocess + 纯逻辑 + 磁盘读）。

契约：
  - 文字拖选 → 首末两点反查取行范围（整行）；任一端点落在块环境/显示数学
    内 → 升级整块。focus 优先用 synctex Column/Offset 截源码子串，退化用
    PDF 提取文本。
  - 块/图片点选 → center 反查 → expand_to_block 整块；focus 为块内 PDF
    渲染文本（图片无文本时 '(image block)'）。
  - 行号经 PhiTeX 修复（correct_synctex_line，传入主线程快照避免跨线程读
    buffer）。
"""

import os
import threading

import gi
gi.require_version('Poppler', '0.18')
from gi.repository import GLib, Poppler

from setzer.helpers import synctex_query
from setzer.ai_fix import source_blocks
from setzer.ai_fix.prompt_builder import _read_file_lines

# 块内正向查询行数上限（跳过空行/注释行后计数），防极端长块卡线程。
_MAX_BLOCK_LINES = 60

# 纯边界行正则与块扩展共用 source_blocks 的定义（双向跳转落点重定向也用它）。
_BOUNDARY_LINE_RE = source_blocks.BOUNDARY_LINE_RE

# 浮动体环境：块矩形需并入 synctex 不记录的整图（\includegraphics 行无
# synctex 记录，图片区域只能从 poppler image mapping 拿）。
_FLOAT_ENVS = {'figure', 'figure*', 'table', 'table*'}

# 图片并入块矩形的垂直间隙容差（points，约一行高）：caption 与图片之间
# 的 \abovecaptionskip 等 glue 实测 ~9pt；取 12pt 覆盖常见排版。
_IMAGE_MERGE_GAP = 12.0

# 点击点命中块矩形的容差（points）：synctex 盒与字形框有少量出入。
_CLICK_TOL = 3.0

# 块吸附接受容差（points）：synctex 盒常比视觉块小（分数上下缘、
# 表格单元格间隙、行距 glue 都不在盒内，实测公式字形 y 166.9..189.3
# 而盒仅 169.5..187.3）。水平放宽到 12；垂直只放 4：块间空隙实测
# ~10pt，垂直容差太大会把间隙里的点击误吸到邻块。
_BLOCK_ACCEPT_PAD_X = 12.0
_BLOCK_ACCEPT_PAD_Y = 4.0

# 表格类环境：synctex 常只记录部分列（实测两列 tabular 只有左列有
# 记录，右列点击反查到块外行），块矩形因此只盖左列。这类环境只要
# 点击点垂直在块内就接受，水平不限（表格通常居中，两侧是页边空白）。
_TABULAR_ENVS = {'tabular', 'tabular*', 'array'}

# 显示数学环境：同表格一样居中排版、两侧是页边空白，且 synctex 盒
# 常比视觉块窄（大括号/编号不在内容行盒内），水平放宽到整行。
_DISPLAY_MATH_ENVS = {
    'equation', 'equation*', 'align', 'align*', 'alignat', 'alignat*',
    'gather', 'gather*', 'multline', 'multline*', 'eqnarray', 'eqnarray*',
    'flalign', 'flalign*', 'displaymath',
}

# 带编号的显示数学环境：编号 (1)/(2) 排在右缘页边处，不在内容行
# synctex 盒内（实测内容盒 x2=372 而编号 x~460-477），但 \end{行} 的
# 记录里有含编号的全宽盒——块矩形需并入它，否则点击编号无法吸附。
_NUMBERED_MATH_ENVS = {
    'equation', 'align', 'alignat', 'gather', 'multline', 'eqnarray', 'flalign',
}

# 空间降级搜索：反查行附近最多考虑的块数与源码行距上限。窗口要足够
# 大：公式间隙点击 synctex 可能返回很远的行（实测返回 \end{document}）。
_FALLBACK_MAX_BLOCKS = 6
_FALLBACK_LINE_WINDOW = 120

# 表格/显示数学视觉矩形：这两类环境的 synctex 正向盒不可靠（实测
# tabular 行盒整体错位、末行记录混入后续段落/标题盒；数学内容无记录，
# 逐行反回前面段落盒）。改用页面字形盒聚行后从点击行按「垂直间隙≤
# 阈值且水平重叠」连通扩展出视觉块；源块归属用「可靠锚行往下源码/
# 页面顺序步进对应」（_visual_block_source）校验，防 edit 反查落邻块。
_GLYPH_ROW_GAP = 10.0
_VISUAL_PAD = 2.0

# 正文段落吸附：逐字形行 edit 反查归属源码段的垂直搜索窗口与行数上限
# （防超长段落卡线程）。
_PARAGRAPH_ROW_WINDOW = 250.0
_PARAGRAPH_MAX_ROWS = 60

# 编号公式逐式拆分：相邻 equation 块的字形行在密集排版下会连通成一个
# band（块隙小于阈值、或根号 Tall 盒与邻式垂直重叠，实测重叠 4.2pt 与
# 式内链式重叠同量级，纯几何聚行/间隙阈值都无法分离）。编号盒（右缘
# 水平隔离的小盒簇）是每式唯一的视觉锚：字形按「盒底到编号中心的垂直
# 距离」归属（根号等 Tall 盒悬在编号上方，盒底离本式编号更近），取点击
# 字形所属组的并集为紧框。仅 equation（一号一块）启用；align/gather 等
# 多号单块环境不拆。编号盒尺寸/隔离阈值实测编号宽 12.7 高 10.9、与内容
# 水平隙≥24.6。
_NUMBER_BOX_MAX_W = 20.0
_NUMBER_BOX_MAX_H = 15.0
_NUMBER_BOX_ISOLATION = 20.0


def _rect_contains(rect, x, y, tol=_CLICK_TOL):
    if len(rect) != 4:
        return False
    x1, y1, x2, y2 = rect
    return x1 - tol <= x <= x2 + tol and y1 - tol <= y <= y2 + tol


def _block_accepts(rect, x, y, env):
    r'''块吸附接受判定：水平 12pt / 垂直 4pt 容差；表格与显示数学环境
    垂直在块内即接受（synctex 盒盖不全整个视觉块，两侧是页边空白）。
    env=None 来自 displaymath 候选（\[...\]/$$...$$，无环境名）。'''
    x1, y1, x2, y2 = rect
    if env in _TABULAR_ENVS or env in _DISPLAY_MATH_ENVS or env is None:
        return y1 - _BLOCK_ACCEPT_PAD_Y <= y <= y2 + _BLOCK_ACCEPT_PAD_Y
    return (x1 - _BLOCK_ACCEPT_PAD_X <= x <= x2 + _BLOCK_ACCEPT_PAD_X
            and y1 - _BLOCK_ACCEPT_PAD_Y <= y <= y2 + _BLOCK_ACCEPT_PAD_Y)


def _lines_for(document, filename, active_lines, active_lines_by_file=None):
    '''已打开文档使用主线程快照；其它文件磁盘读（线程安全）。

    active_lines_by_file 可同时携带 root 与活动子文件的未保存内容；旧调用
    只传 active_lines 时仍按 document 自身路径匹配。
    '''
    if active_lines_by_file and filename:
        lines = active_lines_by_file.get(os.path.realpath(filename))
        if lines is not None:
            return lines
    active_path = document.get_filename() if document is not None else None
    if (active_lines is not None and filename and active_path
            and os.path.realpath(filename) == os.path.realpath(active_path)):
        return active_lines
    return _read_file_lines(filename)


def _document_lines_snapshot(document):
    '''主线程提取一个已打开文档的源码行；无 buffer 的轻量文档跳过。'''
    filename = document.get_filename() if document is not None else None
    buffer = getattr(document, 'source_buffer', None)
    if not filename or buffer is None:
        return None, None
    lines = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(),
                            True).splitlines(keepends=True)
    return filename, lines


def _build_document_for_preview(preview, document):
    '''PDF 所属 root 文档提供 build_system；缺失时回退活动文档。'''
    return getattr(preview, 'document', None) or document


def _corrected_line(document, line1, pdf_line_text, lines):
    '''1-based 行号经 PhiTeX 修复后返回（仍 1-based）。'''
    build_system = getattr(document, 'build_system', None)
    if build_system is None:
        return line1
    plain = [l.rstrip('\n').rstrip('\r') for l in lines]
    return build_system.correct_synctex_line(line1 - 1, pdf_line_text,
                                             source_lines=plain) + 1


def block_pdf_rect(root_tex, pdf_filename, block_tex, page, start, end,
                   lines, directory, env=None, image_rects=()):
    r'''块内逐行 synctex view，取 page（0-based）上矩形并集 bbox。

    返回未旋转 top-down points (x1, y1, x2, y2)；无命中返回 None。
    synctex view 的 v 为 y-up 底边：top-down y1 = v - height。

    纯边界行（\begin/\end/显示数学定界符独占一行）与无可见输出行
    （\label{...} 等）跳过：它们的 synctex 记录常是周围段落盒（实测
    \label 行返回公式上方正文行的整段宽盒），混入并集会让框偏离
    实际内容。带编号数学环境（env ∈ _NUMBERED_MATH_ENVS）额外并入
    \end{行} 记录中与内容区垂直重叠的全宽盒（含右缘公式编号）。
    浮动体（env ∈ _FLOAT_ENVS）额外并入与内容区垂直相邻的整图矩形
    （image_rects 为主线程预提取的 poppler image mapping，top-down points）。
    '''
    x1 = y1 = x2 = y2 = None
    used = 0
    for ln in range(start, end + 1):
        if ln - 1 >= len(lines):
            break
        stripped = lines[ln - 1].strip()
        if not stripped or stripped.startswith('%'):
            continue
        if (_BOUNDARY_LINE_RE.match(stripped)
                or source_blocks.is_no_output_line(stripped)):
            continue
        used += 1
        if used > _MAX_BLOCK_LINES:
            break
        for r in synctex_query.query_rectangles(block_tex, pdf_filename, ln, directory):
            if r['page'] != page + 1:
                continue
            rx1, ry1 = r['h'], r['v'] - r['height']
            rx2, ry2 = r['h'] + r['width'], r['v']
            if x1 is None:
                x1, y1, x2, y2 = rx1, ry1, rx2, ry2
            else:
                x1, y1 = min(x1, rx1), min(y1, ry1)
                x2, y2 = max(x2, rx2), max(y2, ry2)
    if x1 is None:
        return None
    if env in _NUMBERED_MATH_ENVS and end <= len(lines):
        # 公式编号在右缘页边处，内容行盒盖不到；\end{行} 的全宽盒
        # 与公式同高，并入后块矩形覆盖编号区。只取与内容区垂直重叠
        # 的盒，防止 end 行记录混入的上下段落盒污染块矩形。
        for r in synctex_query.query_rectangles(block_tex, pdf_filename, end, directory):
            if r['page'] != page + 1:
                continue
            rx1, ry1 = r['h'], r['v'] - r['height']
            rx2, ry2 = r['h'] + r['width'], r['v']
            if ry2 < y1 - 2.0 or ry1 > y2 + 2.0:
                continue
            x1, y1 = min(x1, rx1), min(y1, ry1)
            x2, y2 = max(x2, rx2), max(y2, ry2)
    if env in _FLOAT_ENVS:
        for ix1, iy1, ix2, iy2 in image_rects:
            # 垂直相邻（含重叠）且水平有交集的整图并入块矩形。
            if iy2 < y1 - _IMAGE_MERGE_GAP or iy1 > y2 + _IMAGE_MERGE_GAP:
                continue
            if ix2 < x1 or ix1 > x2:
                continue
            x1, y1 = min(x1, ix1), min(y1, iy1)
            x2, y2 = max(x2, ix2), max(y2, iy2)
    return (x1, y1, x2, y2)


def _glyph_rows(glyph_rects):
    '''字形盒聚行：垂直重叠（含 0.5pt 容差，吸收零高标点盒）合并为
    行簇 (x1, y1, x2, y2)。返回按 y 排序、垂直不相交的行列表。'''
    rows = []
    for x1, y1, x2, y2 in sorted(glyph_rects, key=lambda r: (r[1], r[0])):
        if x2 <= x1 or y2 < y1:
            continue
        if rows and y1 <= rows[-1][3] + 0.5:
            r = rows[-1]
            rows[-1] = (min(r[0], x1), min(r[1], y1),
                        max(r[2], x2), max(r[3], y2))
        else:
            rows.append((x1, y1, x2, y2))
    return rows


def _glyph_band(glyph_rects, x, y):
    '''点击点种子行 + 连通扩展的视觉块 bbox（含 _VISUAL_PAD 外沿）。

    种子：包含点击点的行（2pt 容差）；否则垂直≤4pt 且水平≤12pt 的
    最近行（公式间隙/居中块两侧小空白）。扩展：垂直间隙≤
    _GLYPH_ROW_GAP 且水平重叠的行并入，直到稳定。块间空隙实测≥10.3pt，
    块内行隙≤9.3pt，阈值 10 分隔两者。无字形/无种子返回 None。'''
    rows = _glyph_rows(glyph_rects)
    seed = None
    for r in rows:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            seed = r
            break
    if seed is None:
        best = None
        for r in rows:
            dy = max(r[1] - y, y - r[3], 0.0)
            dx = max(r[0] - x, x - r[2], 0.0)
            if dy <= 4 and dx <= 12 and (best is None or dy < best[0]):
                best = (dy, r)
        if best is None:
            return None
        seed = best[1]
    band = list(seed)
    changed = True
    while changed:
        changed = False
        for r in rows:
            gap = max(band[1] - r[3], r[1] - band[3])
            if gap <= _GLYPH_ROW_GAP and r[0] < band[2] and r[2] > band[0]:
                nb = [min(band[0], r[0]), min(band[1], r[1]),
                      max(band[2], r[2]), max(band[3], r[3])]
                # 仅当 band 实际扩大才继续迭代（种子行每轮都满足
                # 合并条件，不比较会死循环）。
                if nb != band:
                    band = nb
                    changed = True
    return (band[0] - _VISUAL_PAD, band[1] - _VISUAL_PAD,
            band[2] + _VISUAL_PAD, band[3] + _VISUAL_PAD)


def _is_visual_env(env):
    '''表格/显示数学环境：synctex 盒不可靠，走字形视觉矩形。'''
    return env in _TABULAR_ENVS or env in _DISPLAY_MATH_ENVS or env is None


def _click_seed_row(rows, band, x, y):
    '''点击点落到的字形行（2pt 容差）；不在行内取垂直≤4pt 水平≤12pt
    的最近行（与 _glyph_band 种子同口径）。无则 None。'''
    for r in rows:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            return r
    best = None
    for r in rows:
        dy = max(r[1] - y, y - r[3], 0.0)
        dx = max(r[0] - x, x - r[2], 0.0)
        if dy <= 4 and dx <= 12 and (best is None or dy < best[0]):
            best = (dy, r)
    return best[1] if best is not None else None


def _row_anchor_line(row, lines, page, block_tex, pdf_filename, directory):
    '''字形行 → 源码行（edit 反查 + view 盒几何校验）。

    synctex edit 对「自身盒不在自己 view 记录里」的行会落到邻块
    （实测 "A matrix:" 行反查到定理 label 行），故反查后要求该行
    view 记录里有与字形行几何吻合的盒才认锚。不吻合返回 None。'''
    cx, cy = (row[0] + row[2]) / 2, (row[1] + row[3]) / 2
    pos = synctex_query.query_source_position(pdf_filename, page + 1, cx, cy,
                                              directory)
    if pos is None:
        return None
    ln = pos['line']
    if source_blocks.expand_to_block(lines, ln)[2] != 'line':
        return None
    # 锚必须是段落文本行：\label 等无输出行的 view 记录是周围内容盒
    # （实测含邻块公式盒），几何校验会误认锚导致步进对应脱轨。
    st = lines[ln - 1].strip() if ln <= len(lines) else ''
    if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
            or source_blocks.is_no_output_line(st)):
        return None
    for r in synctex_query.query_rectangles(block_tex, pdf_filename, ln, directory):
        if r['page'] != page + 1:
            continue
        if (abs(r['h'] - row[0]) <= 2.0 and abs(r['v'] - r['height'] - row[1]) <= 2.0
                and abs(r['h'] + r['width'] - row[2]) <= 2.0
                and abs(r['v'] - row[3]) <= 2.0):
            return ln
    return None


def _prose_line_row(ln, rows, pi, page, block_tex, pdf_filename, directory,
                    reverse):
    '''prose 行 ln 的 view 盒 → 几何吻合的字形行索引（半重叠，从 pi
    向已消费一侧搜 4 行）；无吻合返回 None。源码硬换行多行共享一个
    页面行时，行↔行 1:1 消费会脱轨，靠它判定 ln 的输出是否已在
    消费过的行里。'''
    js = (range(pi, min(len(rows), pi + 4)) if reverse
          else range(pi, max(-1, pi - 4), -1))
    for rec in synctex_query.query_rectangles(block_tex, pdf_filename, ln,
                                              directory):
        if rec['page'] != page + 1:
            continue
        ry1 = rec['v'] - rec['height']
        for j in js:
            ox = min(rec['h'] + rec['width'], rows[j][2]) - max(rec['h'], rows[j][0])
            oy = min(rec['v'], rows[j][3]) - max(ry1, rows[j][1])
            if (ox >= 0.5 * min(rec['width'], rows[j][2] - rows[j][0])
                    and oy >= 0.5 * min(rec['height'], rows[j][3] - rows[j][1])):
                return j
    return None


def _visual_block_source(band, glyph_rects, lines, page, block_tex,
                         pdf_filename, directory, x=None, y=None):
    '''band 的源码块归属：从 band 上方最近可靠锚行顺序步进对应。

    synctex edit 对数学内容常返回邻块（实测 cases 公式反查到 matrix
    块、align 首行反查到上一个 equation），仅靠反查行会拿错源块。
    源码与页面同序：从锚行（_row_anchor_line 校验过，失配再试
    _prose_row_line 宽松校验）往下，源码文本行↔页面字形行、源码视觉
    块↔页面 band 逐一对应消费；遇到 band 即返回当前源块。跨式 band
    （相邻 equation 字形重叠聚行）按编号子带逐式消费，点击 y 判归属
    哪一式。对应失配（段落换行等）返回 None 交回反查行兜底。'''
    rows = _glyph_rows(glyph_rects)
    first = None
    for i, r in enumerate(rows):
        if r[3] > band[1] and r[1] < band[3]:
            first = i
            break
    if first is None or first == 0:
        return None
    anchor = None
    pi = first
    for i in range(first - 1, max(-1, first - 11), -1):
        ln = _row_anchor_line(rows[i], lines, page, block_tex,
                              pdf_filename, directory)
        if ln is None:
            ln = _prose_row_line(rows[i], lines, page, block_tex,
                                 pdf_filename, directory)
        if ln is not None:
            anchor = ln
            pi = i + 1
            break
    if anchor is None:
        return None
    ln = anchor + 1
    sub_other, sub_k = None, 0
    while ln <= len(lines) and ln <= anchor + 80 and pi < len(rows):
        st = lines[ln - 1].strip()
        if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
                or source_blocks.is_no_output_line(st)):
            ln += 1
            continue
        start, end, kind, env = source_blocks.expand_to_block(lines, ln)
        if kind != 'line':
            if not _is_visual_env(env) or pi > first:
                return None
            r = rows[pi]
            other = _glyph_band(glyph_rects, (r[0] + r[2]) / 2, (r[1] + r[3]) / 2)
            if other is None:
                return None
            # equation 跨式 band：编号子带按源码顺序逐式消费；
            # align 等多号单块环境不拆。
            subs = (_equation_sub_bands(glyph_rects, other)
                    if env == 'equation' else []) or []
            if other != sub_other:
                sub_other, sub_k = other, 0
            if other == band:
                if len(subs) < 2 or y is None:
                    return (start, end, kind, env)
                sub = subs[sub_k] if sub_k < len(subs) else None
                if sub is not None and _sub_band_at_click(
                        sub, band, glyph_rects, x, y, lines, page,
                        block_tex, pdf_filename, directory):
                    return (start, end, kind, env)
            match = other
            if len(subs) >= 2 and sub_k < len(subs):
                match = subs[sub_k]
                sub_k += 1
            while pi < len(rows) and rows[pi][3] > match[1] and rows[pi][1] < match[3]:
                # merged 行还有未消费子带：留给下一式，不整行吞掉。
                if any(rows[pi][3] > s[1] and rows[pi][1] < s[3]
                       for s in subs[sub_k:]):
                    break
                pi += 1
            ln = end + 1
            continue
        j = _prose_line_row(ln, rows, pi, page, block_tex, pdf_filename,
                            directory, False)
        if j is not None and j < pi:
            ln += 1  # 换行共享行：输出已在上方消费过的行里
            continue
        if pi >= first:
            return None
        pi += 1
        ln += 1
    return None


def _visual_block_source_reverse(band, glyph_rects, lines, page, block_tex,
                                 pdf_filename, directory, x=None, y=None):
    '''band 的源码块归属（反向）：从 band 下方最近可靠锚行向上步进对应。

    phitex 把 align 等多行数学环境的盒整体记到上方正文行（公式自身行
    零记录且错页），上方锚同样失真，_visual_block_source 无从认锚；
    下方正文归属通常正确。源码与页面同序，逆序消费即反向对应：从下方
    锚行（_row_anchor_line 严格校验，失配再试 _prose_row_line 宽松校验）
    往上，源码文本行↔页面字形行、源码视觉块↔页面 band 逐一对应，遇到
    band 即返回当前源块。跨式 band 按编号子带逆序逐式消费（同
    _visual_block_source）。对应失配返回 None 交回反查行兜底。'''
    rows = _glyph_rows(glyph_rects)
    first = None
    for i, r in enumerate(rows):
        if r[3] > band[1] and r[1] < band[3]:
            first = i
            break
    if first is None:
        return None
    last = first
    while (last + 1 < len(rows) and rows[last + 1][3] > band[1]
           and rows[last + 1][1] < band[3]):
        last += 1
    anchor = None
    anchor_i = None
    pi = last
    prose_rows = set()
    # 从 band 顶行起搜：band 内混入的正文行也需校验登记（供 prose
    # 消费守卫放行）；数学行 edit 落块内被拒，不会误认锚。
    for i in range(first, min(len(rows), last + 11)):
        ln = _row_anchor_line(rows[i], lines, page, block_tex,
                              pdf_filename, directory)
        if ln is None:
            ln = _prose_row_line(rows[i], lines, page, block_tex,
                                 pdf_filename, directory)
        if ln is not None:
            prose_rows.add(i)
            if anchor is None:
                anchor = ln
                anchor_i = i
                pi = i - 1
    if anchor is None:
        return None
    ln = anchor - 1
    sub_other, sub_k = None, 0
    while ln >= 1 and ln >= anchor - 80 and pi >= 0:
        st = lines[ln - 1].strip()
        if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
                or source_blocks.is_no_output_line(st)):
            ln -= 1
            continue
        start, end, kind, env = source_blocks.expand_to_block(lines, ln)
        if kind != 'line':
            # band 内混入的正文行会被 prose 消费合法吃掉，守卫只看
            # 是否已越过 band 顶部。
            if not _is_visual_env(env) or pi < first:
                return None
            r = rows[pi]
            other = _glyph_band(glyph_rects, (r[0] + r[2]) / 2, (r[1] + r[3]) / 2)
            if other is None:
                return None
            subs = (_equation_sub_bands(glyph_rects, other)
                    if env == 'equation' else []) or []
            # 锚下方的式不在反向消费路径上（实测锚在两式之间的正文），
            # 只保留与锚上方字形行相交的子带，防顺序错位。
            subs = [s for s in subs
                    if any(rows[j][3] > s[1] and rows[j][1] < s[3]
                           for j in range(anchor_i))]
            if other != sub_other:
                sub_other, sub_k = other, 0
            if other == band:
                if len(subs) < 2 or y is None:
                    return (start, end, kind, env)
                k = len(subs) - 1 - sub_k
                sub = subs[k] if k >= 0 else None
                if sub is not None and _sub_band_at_click(
                        sub, band, glyph_rects, x, y, lines, page,
                        block_tex, pdf_filename, directory):
                    return (start, end, kind, env)
            match = other
            if len(subs) >= 2 and sub_k < len(subs):
                match = subs[len(subs) - 1 - sub_k]
                sub_k += 1
            while pi >= 0 and rows[pi][3] > match[1] and rows[pi][1] < match[3]:
                # merged 行还有未消费子带：留给下一式，不整行吞掉。
                if any(rows[pi][3] > s[1] and rows[pi][1] < s[3]
                       for s in subs[:len(subs) - sub_k]):
                    break
                pi -= 1
            ln = start - 1
            continue
        j = _prose_line_row(ln, rows, pi, page, block_tex, pdf_filename,
                            directory, True)
        if j is not None and j > pi:
            ln -= 1  # 换行共享行：输出已在下方消费过的行里
            continue
        # band 内混入的正文行（锚搜索校验过）可被 prose 合法消费；
        # 其余行被 prose 吞掉即行↔行对应脱轨，不猜。
        if pi <= last and pi not in prose_rows:
            return None
        pi -= 1
        ln -= 1
    return None


def _paragraph_range(lines, line):
    r'''包含 line 的源码段落区间（极大连续非空/非注释/非纯边界/非无输出行）。

    无输出行（\label 等）必须排除：edit 失真恰常落到这类行，若计入
    段落会把反查失真的公式/标题行误并入段落矩形。
    返回 (start, end) 1-based 闭区间；line 本身不是段落文本行返回 None。'''
    def is_para(ln):
        if ln < 1 or ln > len(lines):
            return False
        st = lines[ln - 1].strip()
        return (bool(st) and not st.startswith('%')
                and not _BOUNDARY_LINE_RE.match(st)
                and not source_blocks.is_no_output_line(st))
    if not is_para(line):
        return None
    start = line
    while is_para(start - 1):
        start -= 1
    end = line
    while is_para(end + 1):
        end += 1
    return (start, end)


def _row_source_by_geometry(row, lines, pos_line, page, block_tex,
                            pdf_filename, directory):
    '''字形行 → 源码行（扫描附近行的 view 记录找几何吻合盒）。

    edit 反查失真且该行自身盒不在自己记录里时的兜底：盒总会在某个
    邻近行的记录里（synctex view 返回相邻内容盒集合）。只认块外文本行。'''
    for ln in range(max(1, pos_line - 60), min(len(lines), pos_line + 60) + 1):
        if source_blocks.expand_to_block(lines, ln)[2] != 'line':
            continue
        st = lines[ln - 1].strip()
        if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
                or source_blocks.is_no_output_line(st)):
            continue
        for r in synctex_query.query_rectangles(block_tex, pdf_filename, ln, directory):
            if r['page'] != page + 1:
                continue
            if (abs(r['h'] - row[0]) <= 2.0 and abs(r['v'] - r['height'] - row[1]) <= 2.0
                    and abs(r['h'] + r['width'] - row[2]) <= 2.0
                    and abs(r['v'] - row[3]) <= 2.0):
                return ln
    return None


def _paragraph_pdf_rect(glyph_rects, x, y, para, page, block_tex,
                        pdf_filename, directory):
    '''段落视觉矩形：点击种子行附近逐字形行 edit 反查，取归属源码段
    的行；反查失真的行（自身盒缺失落邻块）留洞，用匹配行的垂直跨度
    夹逼补洞（段落行垂直连续）。无种子/无匹配行返回 None。'''
    rows = _glyph_rows(glyph_rects)
    seed = None
    for r in rows:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            seed = r
            break
    if seed is None:
        return None
    lo, hi = para
    matched = []
    for r in rows:
        if (r[3] < seed[1] - _PARAGRAPH_ROW_WINDOW
                or r[1] > seed[3] + _PARAGRAPH_ROW_WINDOW):
            continue
        cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
        pos = synctex_query.query_source_position(pdf_filename, page + 1, cx, cy,
                                                  directory)
        if pos is not None and lo <= pos['line'] <= hi:
            matched.append(r)
            if len(matched) >= _PARAGRAPH_MAX_ROWS:
                break
    if not matched:
        return None
    y1 = min(r[1] for r in matched)
    y2 = max(r[3] for r in matched)
    span = [r for r in rows if r[1] >= y1 - 0.5 and r[3] <= y2 + 0.5]
    x1 = min(r[0] for r in span)
    x2 = max(r[2] for r in span)
    return (x1 - _VISUAL_PAD, y1 - _VISUAL_PAD, x2 + _VISUAL_PAD, y2 + _VISUAL_PAD)


def _prose_row_line(row, lines, page, block_tex, pdf_filename, directory):
    '''字形行 → 可靠正文文本行（edit 反查 + view 盒宽松几何匹配）。

    全宽正文行的字形并集与 synctex 盒右缘常差数 pt（_row_anchor_line 的
    2pt 全边匹配会漏认），故只要求水平/垂直双向半重叠。数学行反查落块
    内（kind!='line'）或几何不吻合，不会被误认成正文。'''
    cx, cy = (row[0] + row[2]) / 2, (row[1] + row[3]) / 2
    pos = synctex_query.query_source_position(pdf_filename, page + 1, cx, cy,
                                              directory)
    if pos is None:
        return None
    ln = pos['line']
    if source_blocks.expand_to_block(lines, ln)[2] != 'line':
        return None
    st = lines[ln - 1].strip() if ln <= len(lines) else ''
    if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
            or source_blocks.is_no_output_line(st)):
        return None
    for r in synctex_query.query_rectangles(block_tex, pdf_filename, ln, directory):
        if r['page'] != page + 1:
            continue
        ry1 = r['v'] - r['height']
        ox = min(r['h'] + r['width'], row[2]) - max(r['h'], row[0])
        oy = min(r['v'], row[3]) - max(ry1, row[1])
        if (ox >= 0.5 * min(r['width'], row[2] - row[0])
                and oy >= 0.5 * min(r['height'], row[3] - row[1])):
            return ln
    return None


def _equation_glyphs(glyph_rects, run, prose):
    '''run 内的公式字形（中心落在正文行内的剔除）。'''
    glyphs = []
    for g in glyph_rects:
        if g[2] <= g[0] or g[3] < g[1]:
            continue
        if not (run[0] <= g[0] and g[2] <= run[2]
                and run[1] <= g[1] and g[3] <= run[3]):
            continue
        cx, cy = (g[0] + g[2]) / 2, (g[1] + g[3]) / 2
        if any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in prose):
            continue
        glyphs.append(g)
    return glyphs


def _number_boxes(glyphs):
    '''右缘编号盒簇（水平隔离≥阈值）：每式唯一的视觉锚。'''
    if not glyphs:
        return []
    right = max(g[2] for g in glyphs)
    # 编号盒整体落在右缘一个编号宽度的 zone 内（逐 glyph 右缘过滤会
    # 只收进编号最右一个字，隔离隙误判 0）；zone 内再按尺寸筛。
    cands = [g for g in glyphs
             if g[0] >= right - (_NUMBER_BOX_MAX_W + 2.0) and g[2] <= right + 0.1
             and 0 < g[2] - g[0] <= _NUMBER_BOX_MAX_W
             and 0 < g[3] - g[1] <= _NUMBER_BOX_MAX_H]
    clusters = []
    for g in sorted(cands, key=lambda r: (r[1], r[0])):
        if (clusters and g[1] <= clusters[-1][3] + 0.5
                and g[0] <= clusters[-1][2] + 1.0):
            c = clusters[-1]
            clusters[-1] = (min(c[0], g[0]), min(c[1], g[1]),
                            max(c[2], g[2]), max(c[3], g[3]))
        else:
            clusters.append(g)
    numbers = []
    for c in clusters:
        if c[2] < right - 2.5:
            continue
        gap = min((c[0] - o[2] for o in glyphs
                   if o[2] <= c[0] + 0.1 and o[3] > c[1] and o[1] < c[3]
                   and not (o[0] >= c[0] - 0.1 and o[2] <= c[2] + 0.1)),
                  default=999.0)
        if gap >= _NUMBER_BOX_ISOLATION:
            numbers.append(c)
    return numbers


def _equation_sub_bands(glyph_rects, band):
    '''band 含≥2 个编号盒时按「字形盒底到编号中心距离」逐式拆成子带
    （含 _VISUAL_PAD 外沿）；单式/无编号返回 None。相邻 equation 的字形
    行垂直重叠聚成一行时（实测根号/分式 Tall 盒悬到邻式），band 跨式，
    锚步进需按子带消费才能保持源码↔页面对应。'''
    rows = _glyph_rows(glyph_rects)
    run = None
    for r in rows:
        if r[3] > band[1] and r[1] < band[3] and r[0] < band[2] and r[2] > band[0]:
            run = list(r) if run is None else [
                min(run[0], r[0]), min(run[1], r[1]),
                max(run[2], r[2]), max(run[3], r[3])]
    if run is None:
        return None
    glyphs = _equation_glyphs(glyph_rects, run, [])
    numbers = _number_boxes(glyphs)
    if len(numbers) < 2:
        return None
    centers = [(c[1] + c[3]) / 2 for c in numbers]
    groups = [[] for _ in numbers]
    for g in glyphs:
        i = min(range(len(numbers)), key=lambda k: abs(g[3] - centers[k]))
        groups[i].append(g)
    bands = []
    for group in groups:
        if not group:
            continue
        bands.append((min(g[0] for g in group) - _VISUAL_PAD,
                      min(g[1] for g in group) - _VISUAL_PAD,
                      max(g[2] for g in group) + _VISUAL_PAD,
                      max(g[3] for g in group) + _VISUAL_PAD))
    return bands or None


def _numbered_equation_rect(band, glyph_rects, x, y, lines, page, block_tex,
                            pdf_filename, directory):
    '''equation 连通 band 的紧框：剔除正文行 + 编号盒逐式拆分。

    正文行认定双 cue：synctex 锚（_prose_row_line）或行比点击种子行窄
    且左缘明显更靠左（居中公式左缘内缩、散文贴左边界且更宽）。左缘
    cue 必须附加「更窄」条件：多行公式（pmatrix 等）的宽内容行左缘
    可比窄种子行左数十 pt，仅比左缘会误剔公式主体。剔除后从点击种子
    行按间隙/水平重叠连通扩展出公式 run；run 内编号盒簇≥2 时再按
    「盒底到编号中心距离」逐式分组取点击组，否则返回 run 并集
    （单式/无编号但 band 混入正文的情形）。无公式种子返回 None 交回
    band。返回含 _VISUAL_PAD 外沿的矩形。'''
    rows = _glyph_rows(glyph_rects)
    if not rows:
        return None
    seed0 = None
    for r in rows:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            seed0 = r
            break
    if seed0 is None:
        best = None
        for r in rows:
            dy = max(r[1] - y, y - r[3], 0.0)
            dx = max(r[0] - x, x - r[2], 0.0)
            if dy <= 4 and dx <= 12 and (best is None or dy < best[0]):
                best = (dy, r)
        if best is None:
            return None
        seed0 = best[1]
    prose = []
    kept = []
    for r in rows:
        if r[3] <= band[1] or r[1] >= band[3] or r[2] <= band[0] or r[0] >= band[2]:
            continue
        if ((r[2] - r[0] < seed0[2] - seed0[0] and r[0] < seed0[0] - 10.0)
                or _prose_row_line(r, lines, page, block_tex,
                                   pdf_filename, directory) is not None):
            prose.append(r)
        else:
            kept.append(r)
    seed = None
    for r in kept:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            seed = r
            break
    if seed is None:
        best = None
        for r in kept:
            dy = max(r[1] - y, y - r[3], 0.0)
            dx = max(r[0] - x, x - r[2], 0.0)
            if dy <= 4 and dx <= 12 and (best is None or dy < best[0]):
                best = (dy, r)
        if best is None:
            return None
        seed = best[1]
    run = list(seed)
    changed = True
    while changed:
        changed = False
        for r in kept:
            gap = max(run[1] - r[3], r[1] - run[3])
            if gap <= _GLYPH_ROW_GAP and r[0] < run[2] and r[2] > run[0]:
                nb = [min(run[0], r[0]), min(run[1], r[1]),
                      max(run[2], r[2]), max(run[3], r[3])]
                if nb != run:
                    run = nb
                    changed = True
    glyphs = _equation_glyphs(glyph_rects, run, prose)
    if not glyphs:
        return None
    numbers = _number_boxes(glyphs)
    if len(numbers) < 2:
        return (run[0] - _VISUAL_PAD, run[1] - _VISUAL_PAD,
                run[2] + _VISUAL_PAD, run[3] + _VISUAL_PAD)
    centers = [(c[1] + c[3]) / 2 for c in numbers]

    def group_of(g):
        return min(range(len(numbers)), key=lambda i: abs(g[3] - centers[i]))

    seed = next((g for g in glyphs
                 if g[0] - 2 <= x <= g[2] + 2 and g[1] - 2 <= y <= g[3] + 2), None)
    target = (group_of(seed) if seed is not None
              else min(range(len(numbers)), key=lambda i: abs(y - centers[i])))
    group = [g for g in glyphs if group_of(g) == target]
    x1 = min(g[0] for g in group)
    y1 = min(g[1] for g in group)
    x2 = max(g[2] for g in group)
    y2 = max(g[3] for g in group)
    return (x1 - _VISUAL_PAD, y1 - _VISUAL_PAD, x2 + _VISUAL_PAD, y2 + _VISUAL_PAD)


def _sub_band_at_click(sub, band, glyph_rects, x, y, lines, page, block_tex,
                       pdf_filename, directory):
    '''点击是否归属该子带：优先用编号分组紧框（与
    _numbered_equation_rect 同口径，垂直重叠≥较小高度一半）——相邻
    式 Tall 盒重叠时子带 y 范围互相侵入，仅按 y 容差会把重叠区
    点击误判给上一式（实测与紧框分组不一致）。无紧框时退回 y 容差。'''
    tight = _numbered_equation_rect(band, glyph_rects, x, y, lines, page,
                                    block_tex, pdf_filename, directory)
    if tight is not None:
        oy = min(sub[3], tight[3]) - max(sub[1], tight[1])
        return oy >= 0.5 * min(sub[3] - sub[1], tight[3] - tight[1])
    return sub[1] - _BLOCK_ACCEPT_PAD_Y <= y <= sub[3] + _BLOCK_ACCEPT_PAD_Y


def _fallback_block_at(lines, pos_line, page, x, y, block_tex, pdf_filename,
                       directory, image_rects, glyph_rects=()):
    '''空间降级：反查行不在块内（或块矩形不含点击点）时，在附近源码块中
    找 PDF 矩形真正覆盖点击点的最小块。synctex 对无记录区域（图片内部、
    公式间隙）会返回最近的**块外**行，仅靠 expand_to_block 会静默失败。

    block_tex 为反查命中的文件（块所在文件，可能是 include 子文件）。
    返回 (start, end, kind, env, rect) 或 None。后台线程调用。
    '''
    ranges = source_blocks.compute_block_ranges(lines)
    band = _glyph_band(glyph_rects, x, y) if glyph_rects else None
    prose_click = False
    if band is not None:
        seed = _click_seed_row(_glyph_rows(glyph_rects), band, x, y)
        prose_click = (seed is not None
                       and _prose_row_line(seed, lines, page, block_tex,
                                           pdf_filename, directory) is not None)
    if band is not None and not prose_click:
        # 点击在正文行（公式+正文聚成同一 band 等）时不做视觉块
        # 归属，免得整 band 被归给其中的公式块。
        src = _visual_block_source(band, glyph_rects, lines, page,
                                   block_tex, pdf_filename, directory, x, y)
        if src is None:
            src = _visual_block_source_reverse(band, glyph_rects, lines, page,
                                               block_tex, pdf_filename,
                                               directory, x, y)
        if src is not None:
            start, end, kind, env = src
            rect = band
            if env == 'equation':
                tight = _numbered_equation_rect(
                    band, glyph_rects, x, y, lines, page, block_tex,
                    pdf_filename, directory)
                if tight is not None:
                    rect = tight
            if rect is not None and _block_accepts(rect, x, y, env):
                return (start, end, kind, env, rect)
    candidates = []
    for start, end, kind, env in ranges:
        dist = min(abs(start - pos_line), abs(end - pos_line))
        if dist <= _FALLBACK_LINE_WINDOW:
            candidates.append((dist, start, end, kind, env))
    candidates.sort(key=lambda c: (c[0], c[2] - c[1]))
    best = None
    for _dist, start, end, kind, env in candidates[:_FALLBACK_MAX_BLOCKS]:
        if band is not None and _is_visual_env(env):
            # 视觉块归属只认步进对应（上方已优先判定）；失配时不猜
            # （实测文本行 band 会被猜成邻块，框与源码全错）。
            continue
        rect = block_pdf_rect(block_tex, pdf_filename, block_tex,
                              page, start, end, lines, directory,
                              env=env, image_rects=image_rects)
        if rect is None or not _block_accepts(rect, x, y, env):
            continue
        area = (rect[2] - rect[0]) * (rect[3] - rect[1])
        if best is None or area < best[0]:
            best = (area, start, end, kind, env, rect)
    if best is None:
        return None
    _area, start, end, kind, env, rect = best
    return (start, end, kind, env, rect)


def resolve_block(document, pdf_filename, page, x, y, active_lines=None,
                  image_rects=(), glyph_rects=(), active_lines_by_file=None):
    '''单击块吸附：反查点击点 → 源码块 → 正向并集矩形（本页）。

    page 0-based，x/y 未旋转 PDF points。返回
    {'filename', 'start_line', 'end_line', 'kind', 'env', 'rect'}；
    点击不在块内（kind='line'）或查不到返回 None。后台线程调用。

    image_rects 为主线程预提取的本页 poppler image mapping 矩形列表
    （线程里不读 poppler）；glyph_rects 同为本页字形盒列表（表格/
    显示数学视觉矩形用）。反查行不在块内或块矩形不含点击点时，
    先试正文段落吸附（kind='paragraph'），再走空间降级搜索（图片
    内部等 synctex 无记录区域的典型情形）。
    '''
    tex_filename = document.get_filename()
    if not tex_filename or not pdf_filename:
        return None
    directory = synctex_query.synctex_directory_for_source(tex_filename, pdf_filename)
    pos = synctex_query.query_source_position(pdf_filename, page + 1, x, y, directory)
    if pos is None:
        return None
    lines = _lines_for(document, pos['filename'], active_lines,
                       active_lines_by_file)
    if not lines:
        return None
    start, end, kind, env = source_blocks.expand_to_block(lines, pos['line'])
    rect = None
    band = _glyph_band(glyph_rects, x, y) if glyph_rects else None
    prose_click = False
    if band is not None:
        # 点击落在经校验的正文行（公式+正文聚成同一 band、页码等）：
        # 不做视觉块归属，交回段落吸附，免得整 band 被归给其中的
        # 公式块（实测公式下方正文点击被误归公式）。
        seed = _click_seed_row(_glyph_rows(glyph_rects), band, x, y)
        prose_click = (seed is not None
                       and _prose_row_line(seed, lines, page, pos['filename'],
                                           pdf_filename, directory) is not None)
    src = (_visual_block_source(band, glyph_rects, lines, page,
                                pos['filename'], pdf_filename, directory, x, y)
           if band is not None and not prose_click else None)
    if (src is None and band is not None and not prose_click
            and kind != 'line' and _is_visual_env(env)):
        # 上方锚也失真（phitex 把数学盒记到上方正文行、公式自身行零
        # 记录）时，从 band 下方可靠锚反向步进归属，防直接接受 edit
        # 反查到的邻块。
        src = _visual_block_source_reverse(band, glyph_rects, lines, page,
                                           pos['filename'], pdf_filename,
                                           directory, x, y)
    if kind != 'line':
        if band is not None and _is_visual_env(env):
            if not prose_click:
                if src is not None:
                    start, end, kind, env = src
                rect = band
                if env == 'equation':
                    tight = _numbered_equation_rect(
                        band, glyph_rects, x, y, lines, page, pos['filename'],
                        pdf_filename, directory)
                    if tight is not None:
                        rect = tight
        else:
            rect = block_pdf_rect(tex_filename, pdf_filename, pos['filename'],
                                  page, start, end, lines, directory,
                                  env=env, image_rects=image_rects)
        # 反查行已在块内：synctex 盒比视觉块小是常态，盒外沿宽容差内
        # 直接接受（源块映射是对的，高亮盒尽力而为）；只有点击点远离
        # 块矩形时才怀疑反查失真，走空间降级。
        if rect is not None and _block_accepts(rect, x, y, env):
            return {'filename': pos['filename'], 'start_line': start, 'end_line': end,
                    'kind': kind, 'env': env, 'rect': rect}
    if src is None and glyph_rects and band is not None:
        # band 不归属任何视觉块 → 普通正文点击：吸附到源码段落（连续
        # 非空行），高亮该段在 PDF 上的字形行并集；点击不在段落矩形内
        # （图片/公式间隙）不吸附。反查落块内但块矩形不含点击点时
        # （实测文本行 edit 落定理 label），用点击行几何扫描找回真实
        # 源码文本行再试。
        if kind == 'line':
            para_line = pos['line']
        else:
            rows = _glyph_rows(glyph_rects)
            seed = next((r for r in rows if r[3] > band[1] and r[1] < band[3]), None)
            para_line = (_row_source_by_geometry(seed, lines, pos['line'], page,
                                                 pos['filename'], pdf_filename,
                                                 directory)
                         if seed is not None else None)
        if para_line is not None:
            para = _paragraph_range(lines, para_line)
            if para is not None:
                rect = _paragraph_pdf_rect(glyph_rects, x, y, para, page,
                                           pos['filename'], pdf_filename, directory)
                if rect is not None and _rect_contains(rect, x, y):
                    return {'filename': pos['filename'], 'start_line': para[0],
                            'end_line': para[1], 'kind': 'paragraph', 'env': None,
                            'rect': rect}
    fallback = _fallback_block_at(lines, pos['line'], page, x, y,
                                  pos['filename'], pdf_filename,
                                  directory, image_rects, glyph_rects=glyph_rects)
    if fallback is None:
        return None
    start, end, kind, env, rect = fallback
    return {'filename': pos['filename'], 'start_line': start, 'end_line': end,
            'kind': kind, 'env': env, 'rect': rect}


def backward_math_redirect(document, pdf_filename, page, x, y, position,
                           active_lines, glyph_rects, directory):
    '''反向跳转（Ctrl+点击）数学区兜底：返回重定向后的 1-based 行号或 None。

    phitex 把 align 等数学环境的盒记到上方正文行，点击公式反查落 prose，
    文本修复（repair_line）对数学行无可匹配文字救不回。用与块吸附一致
    的视觉归属（上方/下方锚步进）判定点击 band 的源块：反查行不在归属
    块内时重定向到块内首个内容行。仅 phitex 启用（其它引擎反查准确，
    不该二次纠正）；点击行经校验为正文时直接放行（交回文本修复路径，
    避免每次正文点击都付出步进查询开销）。position['line'] 为 helper
    约定的 1-based。后台线程调用。
    '''
    if position is None or not glyph_rects:
        return None
    build_system = getattr(document, 'build_system', None)
    unreliable = getattr(build_system, '_phitex_synctex_lines_unreliable', None)
    if unreliable is None or not unreliable():
        return None
    band = _glyph_band(glyph_rects, x, y)
    if band is None:
        return None
    lines = _lines_for(document, position['filename'], active_lines)
    if not lines:
        return None
    rows = _glyph_rows(glyph_rects)
    seed = _click_seed_row(rows, band, x, y)
    if seed is not None and _prose_row_line(seed, lines, page,
                                            position['filename'],
                                            pdf_filename, directory) is not None:
        return None
    src = _visual_block_source(band, glyph_rects, lines, page,
                               position['filename'], pdf_filename, directory,
                               x, y)
    if src is None:
        src = _visual_block_source_reverse(band, glyph_rects, lines, page,
                                           position['filename'], pdf_filename,
                                           directory, x, y)
    if src is None:
        return None
    start, end, _kind, _env = src
    if start <= position['line'] <= end:
        return None
    return source_blocks.nearest_content_line(lines, start)


def _line_text_at(poppler_document, page, x, y):
    '''点击点所在 PDF 行文本（PhiTeX 行修复用）。'''
    try:
        poppler_page = poppler_document.get_page(page)
        rect = Poppler.Rectangle()
        rect.x1, rect.y1 = x - 1, y - 1
        rect.x2, rect.y2 = x + 1, y + 1
        return poppler_page.get_selected_text(Poppler.SelectionStyle.LINE, rect) or ''
    except Exception:
        return ''


def map_selection(preview, document, payload, on_done):
    '''PDF 选区 → 源码映射入口。主线程预提取 poppler/buffer，后台线程查询，
    idle 回调 on_done(mapping | None)。

    mapping: {'filename', 'start_line', 'end_line', 'focus_text', 'focus_kind'}。
    '''
    if payload is None or preview.pdf_filename is None or preview.poppler_document is None:
        GLib.idle_add(on_done, None)
        return
    # 影子 synctex 新鲜度与行号修复都属于 PDF 所属 root build system。
    build_document = _build_document_for_preview(preview, document)
    if build_document is not document:
        build_system = getattr(build_document, 'build_system', None)
    else:
        build_system = getattr(document, 'build_system', None)
    if build_system is not None and not build_system.synctex_is_fresh():
        GLib.idle_add(on_done, None)
        return
    pdf_filename = preview.pdf_filename
    tex_filename = build_document.get_filename() or document.get_filename()
    active_lines_by_file = {}
    for source_document in (build_document, document):
        filename, lines = _document_lines_snapshot(source_document)
        if filename is not None and lines is not None:
            active_lines_by_file[os.path.realpath(filename)] = lines
    active_path = document.get_filename()
    active_lines = active_lines_by_file.get(os.path.realpath(active_path)) \
        if active_path else None

    extra = {}
    poppler_document = preview.poppler_document
    if payload['kind'] == 'area':
        page = payload['page']
        poppler_page = poppler_document.get_page(page)
        try:
            ok, glyphs = poppler_page.get_text_layout()
            extra['glyph_rects'] = [(g.x1, g.y1, g.x2, g.y2) for g in glyphs] if ok else []
        except Exception:
            extra['glyph_rects'] = []
        try:
            extra['image_rects'] = [
                (m.area.x1, m.area.y1, m.area.x2, m.area.y2)
                for m in (poppler_page.get_image_mapping() or [])]
        except Exception:
            extra['image_rects'] = []
        extra['line_texts'] = []
        for rect in payload.get('line_rects') or ():
            x1, y1, x2, y2 = rect
            line_rect = Poppler.Rectangle()
            line_rect.x1, line_rect.y1 = x1, y1
            line_rect.x2, line_rect.y2 = x2, y2
            extra['line_texts'].append(
                poppler_page.get_selected_text(Poppler.SelectionStyle.LINE, line_rect) or '')
        extra['area_text'] = payload.get('text') or ''
    elif payload['kind'] in ('block', 'image'):
        poppler_page = poppler_document.get_page(payload['page'])
        x1, y1, x2, y2 = payload['rect']
        rect = Poppler.Rectangle()
        rect.x1, rect.y1, rect.x2, rect.y2 = x1, y1, x2, y2
        text = (poppler_page.get_selected_text(Poppler.SelectionStyle.GLYPH, rect) or '').strip()
        if not text and payload['kind'] == 'image':
            text = '(image block)'
        extra['focus_text'] = text
        extra['pdf_line_text'] = poppler_page.get_selected_text(Poppler.SelectionStyle.LINE, rect) or ''
        # 主线程预提取本页整图矩形，供后台线程的空间降级搜索用。
        try:
            extra['image_rects'] = [
                (m.area.x1, m.area.y1, m.area.x2, m.area.y2)
                for m in (poppler_page.get_image_mapping() or [])]
        except Exception:
            extra['image_rects'] = []
        try:
            ok, glyphs = poppler_page.get_text_layout()
            extra['glyph_rects'] = [(g.x1, g.y1, g.x2, g.y2) for g in glyphs] if ok else []
        except Exception:
            extra['glyph_rects'] = []
    else:
        rects = payload['rects']
        first, last = min(rects), max(rects)
        ra, rb = rects[first], rects[last]
        extra['point_a'] = (first, ra.x1, ra.y1)
        extra['point_b'] = (last, rb.x2, rb.y2)
        extra['line_text_a'] = _line_text_at(poppler_document, first, ra.x1, ra.y1)
        extra['line_text_b'] = _line_text_at(poppler_document, last, rb.x2, rb.y2)

    def _run():
        mapping = _map_sync(build_document, payload, extra, pdf_filename,
                            tex_filename, active_lines, active_lines_by_file)
        GLib.idle_add(on_done, mapping)

    threading.Thread(target=_run, daemon=True).start()


def _area_point(rect):
    x1, y1, x2, y2 = rect
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def _map_area_sync(document, payload, extra, pdf_filename, tex_filename,
                  active_lines, directory, active_lines_by_file=None):
    '''单页区域 → 首末文字/图片锚点，合并同一文件的源码范围。

    每个命中只反查实际元素盒中心，不用选择框的空白角落。文字端点落在
    块内时扩展到完整块；图片走一次块解析/空间降级。所有结果必须属于
    同一源文件，否则返回 None，避免跨 include 文件写错批注。
    '''
    page = payload['page']
    text_rects = list(payload.get('line_rects') or ())
    image_rects = list(payload.get('image_rects') or ())[:8]
    anchors = []
    if text_rects:
        anchors.append(('text-first', text_rects[0]))
        if text_rects[-1] != text_rects[0]:
            anchors.append(('text-last', text_rects[-1]))
    # 图片按选择框交集面积降序（Preview 已排序；此处对外部/测试 payload
    # 同样确定性排序），最多反查 8 张，避免异常 PDF 产生进程风暴。
    def _intersection_area(rect):
        x1, y1, x2, y2 = rect
        ix1, iy1 = max(x1, payload['rect'][0]), max(y1, payload['rect'][1])
        ix2, iy2 = min(x2, payload['rect'][2]), min(y2, payload['rect'][3])
        return max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)

    for image_rect in sorted(image_rects, key=_intersection_area, reverse=True)[:8]:
        anchors.append(('image', image_rect))
    if not anchors:
        # 矢量图/公式等没有文字或图片 mapping 时，只对区域中心做一次
        # 块解析兜底；不扫描附近段落，不猜邻近内容。
        center = payload.get('center') or _area_point(payload['rect'])
        anchors.append(('vector', None, center))

    filename = None
    lines = None
    start = end = None
    for anchor in anchors:
        kind = anchor[0]
        rect = anchor[1]
        cx, cy = anchor[2] if kind == 'vector' else _area_point(rect)
        pos = synctex_query.query_source_position(
            pdf_filename, page + 1, cx, cy, directory)
        if pos is None:
            if kind == 'vector':
                # 没有源文件线索时无法安全处理 include 工程；不跨文件
                # 搜索邻近块，避免把空白区域写到别的子 tex。
                return None
            continue
        anchor_filename = pos.get('filename')
        if not anchor_filename:
            if kind == 'vector':
                return None
            continue
        if filename is None:
            filename = anchor_filename
            lines = _lines_for(document, filename, active_lines,
                               active_lines_by_file)
            if not lines:
                return None
        elif os.path.realpath(anchor_filename) != os.path.realpath(filename):
            return None

        if kind == 'image' or kind == 'vector':
            resolved = resolve_block(
                document, pdf_filename, page, cx, cy, active_lines=lines,
                image_rects=extra.get('image_rects', ()),
                glyph_rects=extra.get('glyph_rects', ()),
                active_lines_by_file=active_lines_by_file)
            if resolved is None:
                if kind == 'vector':
                    return None
                continue
            if os.path.realpath(resolved['filename']) != os.path.realpath(filename):
                return None
            if kind == 'vector':
                # resolve_block 对数学/表格只按纵向容差接受两侧空白；纯矢量
                # 区域不能借此把页边空白猜成公式。只接受实际解析矩形内的
                # 中心点，普通段落/行候选也不作为矢量内容证据。
                if resolved.get('kind') in ('line', 'paragraph'):
                    return None
                if not _rect_contains(resolved.get('rect') or (), cx, cy, tol=0.0):
                    return None
            if start is None:
                start, end = resolved['start_line'], resolved['end_line']
            else:
                start, end = min(start, resolved['start_line']), max(end, resolved['end_line'])
            continue

        line_index = max(1, min(int(pos.get('line') or 1), len(lines)))
        line_text = ''
        if kind == 'text-first' and extra.get('line_texts'):
            line_text = extra['line_texts'][0]
        elif kind == 'text-last' and extra.get('line_texts'):
            line_text = extra['line_texts'][-1]
        corrected = _corrected_line(document, line_index, line_text, lines)
        block_start, block_end, block_kind, _env = source_blocks.expand_to_block(
            lines, corrected)
        if block_kind != 'line':
            corrected_start, corrected_end = block_start, block_end
        else:
            corrected_start = corrected_end = corrected
        if start is None:
            start, end = corrected_start, corrected_end
        else:
            start, end = min(start, corrected_start), max(end, corrected_end)

    if filename is None or start is None or end is None:
        return None
    focus_text = extra.get('area_text') or ''
    focus_kind = 'pdf-text'
    if not focus_text and image_rects:
        focus_text = '(image block)'
        focus_kind = 'block'
    return {
        'filename': filename,
        'start_line': start,
        'end_line': end,
        'focus_text': focus_text,
        'focus_kind': focus_kind,
    }


def _map_sync(document, payload, extra, pdf_filename, tex_filename, active_lines,
              active_lines_by_file=None):
    directory = (synctex_query.synctex_directory_for_source(tex_filename, pdf_filename)
                 if tex_filename else synctex_query.synctex_directory_for(pdf_filename))

    if payload['kind'] == 'area':
        return _map_area_sync(document, payload, extra, pdf_filename,
                              tex_filename, active_lines, directory,
                              active_lines_by_file)

    if payload['kind'] in ('block', 'image'):
        # 块吸附已解析出源码块时直接复用（避免二次反查，且与高亮框
        # 对应的块严格一致）；整图同步命中路径无源码信息，走反查。
        if (payload.get('filename') and payload.get('start_line')
                and payload.get('end_line')):
            return {'filename': payload['filename'],
                    'start_line': payload['start_line'],
                    'end_line': payload['end_line'],
                    'focus_text': extra.get('focus_text') or '',
                    'focus_kind': 'block'}
        cx, cy = payload['center']
        pos = synctex_query.query_source_position(
            pdf_filename, payload['page'] + 1, cx, cy, directory)
        if pos is None:
            return None
        lines = _lines_for(document, pos['filename'], active_lines,
                           active_lines_by_file)
        if not lines:
            return None
        start, end, kind, _env = source_blocks.expand_to_block(lines, pos['line'])
        if kind == 'line':
            # 反查落在块外行（图片内部等无 synctex 记录区域）：空间降级。
            fallback = _fallback_block_at(
                lines, pos['line'], payload['page'], cx, cy,
                pos['filename'], pdf_filename, directory,
                extra.get('image_rects', ()),
                glyph_rects=extra.get('glyph_rects', ()))
            if fallback is None:
                return None
            start, end, kind, _env, _rect = fallback
        return {'filename': pos['filename'], 'start_line': start, 'end_line': end,
                'focus_text': extra.get('focus_text') or '', 'focus_kind': 'block'}

    # 文字拖选：首末两点反查。
    page_a, xa, ya = extra['point_a']
    page_b, xb, yb = extra['point_b']
    pos_a = synctex_query.query_source_position(pdf_filename, page_a + 1, xa, ya, directory)
    pos_b = synctex_query.query_source_position(pdf_filename, page_b + 1, xb, yb, directory)
    if pos_a is None and pos_b is None:
        return None
    if pos_a is None:
        pos_a = pos_b
    if pos_b is None:
        pos_b = pos_a
    same_file = pos_a['filename'] == pos_b['filename']
    filename = pos_a['filename']
    lines = _lines_for(document, filename, active_lines, active_lines_by_file)
    if not lines:
        return None
    la = _corrected_line(document, pos_a['line'], extra.get('line_text_a'), lines)
    lb = (_corrected_line(document, pos_b['line'], extra.get('line_text_b'), lines)
          if same_file else la)
    start, end = min(la, lb), max(la, lb)
    # 任一端点落在块内 → 升级整块（拖选公式/表格一部分 → 整块上下文）。
    for ln in (la, lb):
        s, e, kind, _env = source_blocks.expand_to_block(lines, ln)
        if kind != 'line':
            start, end = s, e
            break

    focus_text = None
    focus_kind = 'pdf-text'
    if (same_file and pos_a.get('offset') is not None
            and pos_b.get('offset') is not None):
        oa, ob = pos_a['offset'], pos_b['offset']
        if la == lb:
            focus_text = lines[la - 1].rstrip('\n')[oa:ob + 1]
        else:
            parts = [lines[la - 1].rstrip('\n')[oa:]]
            parts.extend(l.rstrip('\n') for l in lines[la:lb - 1])
            parts.append(lines[lb - 1].rstrip('\n')[:ob + 1])
            focus_text = '\n'.join(parts)
        if focus_text and focus_text.strip():
            focus_kind = 'source'
        else:
            focus_text = None
    if focus_text is None:
        focus_text = payload.get('text') or ''
        focus_kind = 'pdf-text'
    return {'filename': filename, 'start_line': start, 'end_line': end,
            'focus_text': focus_text, 'focus_kind': focus_kind}