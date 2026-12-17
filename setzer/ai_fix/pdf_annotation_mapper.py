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
    渲染文本（图片无文本时 '(image block)'）。反查/空间降级全落空时按图片
    矩形逐级兜底（图片不在浮动体环境内的写法，如 minipage + \captionof）：
    PhiTeX origins 字形 → 已反查行向上认图 → 图下方 caption 文本行反查 →
    \includegraphics 行盒几何。每级都不跨环境边界猜（\end{ 即停）。
  - 行号经 PhiTeX 修复（correct_synctex_line，传入主线程快照避免跨线程读
    buffer）。
"""

import collections
import concurrent.futures
import contextlib
import os
import threading

import gi
gi.require_version('Poppler', '0.18')
from gi.repository import GLib, Poppler

from setzer.helpers import synctex_query
from setzer.helpers.sync_debug import sync_debug as _sync_debug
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

# ---- 性能：查询去重 / 并发 / 索引缓存 ------------------------------------
# 一次点击选区要发几十上百次 synctex CLI，每次调用都重新解压整份
# .synctex.gz（大文档单次几十到上百毫秒）。三层削减：
#   1. 进程级结果缓存（synctex_query 内，键带 gz 指纹，重编译自动失效）；
#   2. 请求级去重（query_scope：同一次点击内同参数只打一次 subprocess）；
#   3. 批量查询点小线程池并发（上限 _PARALLEL_MAX_WORKERS）。
# 另把整页字形聚行与源码块区间表按对象 id 缓存（它们原被同一次点击
# 重复计算十几次，每次都是全页排序 / 全文件正则扫描）。
_PARALLEL_MAX_WORKERS = 4

# 几何扫描（edit 失真兜底）的源码行窗口与分批大小。
_GEOMETRY_SCAN_WINDOW = 60
_GEOMETRY_BATCH = 8

_SCOPE_STATE = threading.local()
_UNSET = object()


class _QueryScope:
    '''一次点击内的查询去重表（同参数只打一次 subprocess）。'''

    def __init__(self):
        self.lock = threading.Lock()
        self.view = dict()
        self.edit = dict()


@contextlib.contextmanager
def query_scope():
    '''在当前线程建立查询去重作用域。

    已存在外层作用域时复用同一张去重表：嵌套调用（如 _map_sync 里的
    resolve_block）共享同一次选区的全部查询；退出时恢复外层。'''
    previous = getattr(_SCOPE_STATE, 'scope', None)
    if previous is None:
        _SCOPE_STATE.scope = _QueryScope()
    try:
        yield
    finally:
        _SCOPE_STATE.scope = previous


def _view(tex_filename, pdf_filename, line, directory):
    '''synctex view 包装：作用域内同参数去重。仍走模块属性以便测试打桩。'''
    scope = getattr(_SCOPE_STATE, 'scope', None)
    if scope is None:
        return synctex_query.query_rectangles(tex_filename, pdf_filename, line,
                                              directory)
    key = (os.path.normpath(tex_filename), pdf_filename, directory, line)
    with scope.lock:
        if key in scope.view:
            return scope.view[key]
    result = synctex_query.query_rectangles(tex_filename, pdf_filename, line,
                                            directory)
    with scope.lock:
        scope.view.setdefault(key, result)
    return scope.view[key]


def _edit(pdf_filename, page, x, y, directory):
    '''synctex edit 包装：作用域内同参数去重。仍走模块属性以便测试打桩。

    反查失败时 query_source_position 返回只带 `reason` 的 dict：对 mapper
    而言等同于查不到，统一收敛成 None（失败原因由预览层的提示负责）。
    '''
    scope = getattr(_SCOPE_STATE, 'scope', None)
    if scope is None:
        return _edit_position(pdf_filename, page, x, y, directory)
    key = (pdf_filename, directory, page, round(x, 2), round(y, 2))
    with scope.lock:
        if key in scope.edit:
            return scope.edit[key]
    result = _edit_position(pdf_filename, page, x, y, directory)
    with scope.lock:
        scope.edit.setdefault(key, result)
    return scope.edit[key]


def _edit_position(pdf_filename, page, x, y, directory):
    '''反查结果 → 位置 dict 或 None（失败原因不外传，但会进同步诊断日志）。'''
    result = synctex_query.query_source_position(pdf_filename, page, x, y,
                                                 directory)
    if result is not None and result.get('reason') is not None:
        _sync_debug('选区映射反查失败 reason=%s page=%s x=%.2f y=%.2f' % (
            result.get('reason'), page, x, y))
        return None
    return result


def _guarded(func, item):
    '''单个查询的异常兜底：任何失败都当作查不到，不让一次点击整体失败。'''
    try:
        return func(item)
    except Exception:
        return None


def _parallel_map(func, items, max_workers=_PARALLEL_MAX_WORKERS):
    '''对 items 并发执行 func，按原顺序返回结果列表。

    单元素直接串行（免线程池开销）；每个查询异常按 None 兜底。'''
    items = list(items)
    if not items:
        return []
    if len(items) == 1:
        return [_guarded(func, items[0])]
    scope = getattr(_SCOPE_STATE, 'scope', None)
    workers = min(max_workers, len(items))

    def _worker(item):
        # 线程池线程不继承 threading.local：显式带上发起线程的作用域，
        # 让并发查询与主线程共享同一张去重表。
        if scope is not None:
            _SCOPE_STATE.scope = scope
        return _guarded(func, item)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_worker, items))


# 整页字形聚行按 id(glyph_rects) 缓存（持有引用保证 id 不被复用）。
_ROWS_CACHE = collections.OrderedDict()
_ROWS_CACHE_MAX = 4

# 源码块区间表按 id(lines) 缓存：expand_to_block 原本每次调用都全文件重扫。
_BLOCK_INDEX_CACHE = collections.OrderedDict()
_BLOCK_INDEX_CACHE_MAX = 4


def _block_ranges(lines):
    '''源码块区间表 (ranges, owner)；owner 为 行号 → 最内层块 的 O(1) 索引。'''
    key = id(lines)
    cached = _BLOCK_INDEX_CACHE.get(key)
    if cached is not None and cached[0] is lines:
        _BLOCK_INDEX_CACHE.move_to_end(key)
        return cached[1]
    ranges = source_blocks.compute_block_ranges(lines)
    owner = dict()
    for entry in ranges:
        start, end = entry[0], entry[1]
        for ln in range(start, min(end, len(lines)) + 1):
            current = owner.get(ln)
            if (current is None or start > current[0]
                    or (start == current[0] and end < current[1])):
                owner[ln] = entry
    value = (ranges, owner)
    _BLOCK_INDEX_CACHE[key] = (lines, value)
    while len(_BLOCK_INDEX_CACHE) > _BLOCK_INDEX_CACHE_MAX:
        _BLOCK_INDEX_CACHE.popitem(last=False)
    return value


def _expand_to_block(lines, line):
    '''同 source_blocks.expand_to_block，但复用缓存的块区间索引（O(1)）。'''
    if not lines:
        return (line, line, 'line', None)
    line = max(1, min(line, len(lines)))
    entry = _block_ranges(lines)[1].get(line)
    return entry if entry is not None else (line, line, 'line', None)

# 图片行几何兜底：图片不在 figure/table 环境内（minipage + \captionof、
# \IEEEaftertitletext 等写法）时源码侧根本没有可归属的块，反查与空间降级
# 都会落空（实测首页 teaser 图报「无法映射」）。\includegraphics 行自身的
# synctex 盒就是这张图的排版盒，用「行盒与 poppler 图片矩形的交集占图片
# 面积比」直接认图，不依赖源码块存在。
_IMAGE_LINE_OVERLAP = 0.5

# 候选 \includegraphics 行上限：每行一次 synctex view 子进程，防极端文档
# （上百张图）的进程风暴。
_MAX_IMAGE_LINE_CANDIDATES = 40

# 图片矩形内 edit 反查采样点（相对坐标）：中心 + 四象限，覆盖图片内部
# synctex 记录稀疏或 view 盒缺失的情形。
_IMAGE_EDIT_SAMPLES = ((0.5, 0.5), (0.25, 0.25), (0.75, 0.25),
                       (0.25, 0.75), (0.75, 0.75))

# origins 查询向下扩展的高度（points）：图片下方的 \caption/\captionof 是
# 图的可靠同块锚（PhiTeX 的 origins 只记文本字形，图本身常无字形）。
_CAPTION_BAND = 80.0

# 从 caption 行向上找 \includegraphics 的行数上限与下方候选行数上限。
_CAPTION_SEARCH_LINES = 40
_CAPTION_CANDIDATES = 8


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


def _same_source_path(a, b):
    '''两个源文件路径是否指同一文件。

    Windows 上 synctex 的 Input 常写成小写盘符 + 正斜杠
    （c:/Users/...），而文档注册的是 C:\\Users\\...；裸 == 会让同一文件
    的首末端点被误判为跨文件。normcase + normpath 与 workspace 查重一致。
    '''
    if not a or not b:
        return False
    return (os.path.normcase(os.path.normpath(a))
            == os.path.normcase(os.path.normpath(b)))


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

    块内各行的 view 查询并发执行（上限 _PARALLEL_MAX_WORKERS）：一行一个
    subprocess 是本函数的主要开销，串行时大块要几十次。
    '''
    query_lines = []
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
        query_lines.append(ln)
    x1 = y1 = x2 = y2 = None
    records = _parallel_map(
        lambda ln: _view(block_tex, pdf_filename, ln, directory), query_lines)
    for rects in records:
        for r in rects or ():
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
        for r in _view(block_tex, pdf_filename, end, directory) or ():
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
    行簇 (x1, y1, x2, y2)。返回按 y 排序、垂直不相交的行列表。

    结果按 glyph_rects 对象缓存：一次点击内本函数被调用十几次，每次都
    对整页几千个字形重新排序。返回的列表是共享对象，调用方只读。'''
    key = id(glyph_rects)
    cached = _ROWS_CACHE.get(key)
    if cached is not None and cached[0] is glyph_rects:
        _ROWS_CACHE.move_to_end(key)
        return cached[1]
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
    _ROWS_CACHE[key] = (glyph_rects, rows)
    while len(_ROWS_CACHE) > _ROWS_CACHE_MAX:
        _ROWS_CACHE.popitem(last=False)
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
    '''表格/浮动体/显示数学环境：synctex 盒不可靠，走字形视觉矩形。

    table/figure 的 \\caption 行常无自身记录，反查会落前后正文（caption
    被误判成段落）；纳入视觉归属后 caption/表格/图体按字形 band 定位，
    源块归属正确且矩形贴点击元素。
    '''
    return (env in _TABULAR_ENVS or env in _DISPLAY_MATH_ENVS
            or env in _FLOAT_ENVS or env is None)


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
    pos = _edit(pdf_filename, page + 1, cx, cy, directory)
    if pos is None:
        return None
    ln = pos['line']
    if _expand_to_block(lines, ln)[2] != 'line':
        return None
    # 锚必须是段落文本行：\label 等无输出行的 view 记录是周围内容盒
    # （实测含邻块公式盒），几何校验会误认锚导致步进对应脱轨。
    st = lines[ln - 1].strip() if ln <= len(lines) else ''
    if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
            or source_blocks.is_no_output_line(st)):
        return None
    for r in _view(block_tex, pdf_filename, ln, directory) or ():
        if r['page'] != page + 1:
            continue
        if (abs(r['h'] - row[0]) <= 2.0 and abs(r['v'] - r['height'] - row[1]) <= 2.0
                and abs(r['h'] + r['width'] - row[2]) <= 2.0
                and abs(r['v'] - row[3]) <= 2.0):
            return ln
    return None


def _rect_half_overlaps_row(rec, row):
    '''synctex view 盒与字形行双向半重叠（宽松几何吻合）。'''
    ry1 = rec['v'] - rec['height']
    ox = min(rec['h'] + rec['width'], row[2]) - max(rec['h'], row[0])
    oy = min(rec['v'], row[3]) - max(ry1, row[1])
    return (ox >= 0.5 * min(rec['width'], row[2] - row[0])
            and oy >= 0.5 * min(rec['height'], row[3] - row[1]))


def _prose_line_row(ln, rows, pi, page, block_tex, pdf_filename, directory,
                    reverse):
    '''prose 行 ln 的 view 盒 → 几何吻合的字形行索引（半重叠，从 pi
    相邻的已消费行起向该侧搜 4 行）；无吻合返回 None。源码硬换行多行
    共享一个页面行时，行↔行 1:1 消费会脱轨，靠它判定 ln 的输出是否
    已在消费过的行里。

    搜索范围不含 pi 自身：band 内的行/当前待消费行常带邻块污染的 view
    盒（实测 caption 行的 view 含下方正文盒），先匹配 pi 会遮蔽真正已
    消费的上/下一行，顺序步进随即失配。'''
    js = (range(pi + 1, min(len(rows), pi + 5)) if reverse
          else range(pi - 1, max(-1, pi - 5), -1))
    for rec in _view(block_tex, pdf_filename, ln, directory) or ():
        if rec['page'] != page + 1:
            continue
        for j in js:
            if _rect_half_overlaps_row(rec, rows[j]):
                return j
    return None


def _line_output_outside_click(ln, seed, rows, page, block_tex,
                               pdf_filename, directory, expected_above):
    '''行 ln 的 view 盒是否在点击行上/下方吻合另一个字形行。

    synctex 常把邻块显示数学/标题/caption 的盒塞进正文行的 view 记录，
    使公式行反查也落正文行（_prose_row_line 仅凭几何吻合会误认）。
    源码与页面同序：若反查行 ln 位于视觉归属块之前（expected_above），
    它真正的输出行应在点击行上方；反之在下方。检查 ln 的 view 盒是否
    在对应一侧半重叠某个非种子字形行——有则点击行只是被污染盒误匹配，
    真正的正文输出在别处；没有则是换行共享/正文点击，维持 prose 判定。'''
    for rec in _view(block_tex, pdf_filename, ln, directory) or ():
        if rec['page'] != page + 1:
            continue
        ry1 = rec['v'] - rec['height']
        if expected_above:
            if rec['v'] > seed[1] + 1.0:
                continue
        elif ry1 < seed[3] - 1.0:
            continue
        for row in rows:
            if row == seed:
                continue
            if _rect_half_overlaps_row(rec, row):
                return True
    return False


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
        start, end, kind, env = _expand_to_block(lines, ln)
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
        start, end, kind, env = _expand_to_block(lines, ln)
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
    邻近行的记录里（synctex view 返回相邻内容盒集合）。只认块外文本行。

    按离 pos_line 的距离由近到远分批查询。原实现按行号升序扫到第一个
    吻合行就返回，拿到的是窗口内行号最小的吻合行而非最近的（与反查行
    相邻的那个才是真正来源）；距离序同时让常见情形在前一两批就命中。'''
    candidates = []
    for ln in range(max(1, pos_line - _GEOMETRY_SCAN_WINDOW),
                    min(len(lines), pos_line + _GEOMETRY_SCAN_WINDOW) + 1):
        if _expand_to_block(lines, ln)[2] != 'line':
            continue
        st = lines[ln - 1].strip()
        if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
                or source_blocks.is_no_output_line(st)):
            continue
        candidates.append(ln)
    candidates.sort(key=lambda ln: (abs(ln - pos_line), ln))
    for offset in range(0, len(candidates), _GEOMETRY_BATCH):
        batch = candidates[offset:offset + _GEOMETRY_BATCH]
        records = _parallel_map(
            lambda ln: _view(block_tex, pdf_filename, ln, directory), batch)
        for ln, rects in zip(batch, records):
            for r in rects or ():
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
    夹逼补洞（段落行垂直连续）。无种子/无匹配行返回 None。

    窗口内全部字形行都反查（并发），不做「连续失真即停」：反查失真
    常连续好几行，中途停止会连一个匹配行都收不到，点击直接出不了框
    ——出框优先于收紧矩形。'''
    rows = _glyph_rows(glyph_rects)
    seed = None
    for r in rows:
        if r[1] - 2 <= y <= r[3] + 2 and r[0] - 2 <= x <= r[2] + 2:
            seed = r
            break
    if seed is None:
        return None
    try:
        seed_index = next(i for i, r in enumerate(rows) if r is seed)
    except StopIteration:
        return None
    lo, hi = para

    def in_para(r):
        cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
        pos = _edit(pdf_filename, page + 1, cx, cy, directory)
        return pos is not None and lo <= pos['line'] <= hi

    # 只在种子行所在的垂直连续字形行簇内取窗口：段落行距≤_GLYPH_ROW_GAP，
    # 页眉/标题/邻块 caption 与段落间空隙更大，排除后 edit 失真（页眉、
    # 标题反查到段落行）不会把块外行算进段落矩形。簇内未匹配的洞仍保留
    # 在 span 里（由匹配行垂直跨度夹逼补齐）。
    lo_idx = seed_index
    while (lo_idx > 0
           and rows[lo_idx][1] - rows[lo_idx - 1][3] <= _GLYPH_ROW_GAP):
        lo_idx -= 1
    hi_idx = seed_index
    while (hi_idx + 1 < len(rows)
           and rows[hi_idx + 1][1] - rows[hi_idx][3] <= _GLYPH_ROW_GAP):
        hi_idx += 1
    # 按离种子行的距离由近到远取窗口内前 _PARAGRAPH_MAX_ROWS 行：rows
    # 按 y 升序而种子行在窗口中部，直接切片会偏向窗口顶部。
    indexes = [i for i in range(lo_idx, hi_idx + 1)
               if rows[i][3] >= seed[1] - _PARAGRAPH_ROW_WINDOW
               and rows[i][1] <= seed[3] + _PARAGRAPH_ROW_WINDOW]
    indexes.sort(key=lambda i: (abs(i - seed_index), i))
    window = [rows[i] for i in indexes[:_PARAGRAPH_MAX_ROWS]]
    matched = [r for r, hit in zip(window, _parallel_map(in_para, window)) if hit]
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
    pos = _edit(pdf_filename, page + 1, cx, cy, directory)
    if pos is None:
        return None
    ln = pos['line']
    if _expand_to_block(lines, ln)[2] != 'line':
        return None
    st = lines[ln - 1].strip() if ln <= len(lines) else ''
    if (not st or st.startswith('%') or _BOUNDARY_LINE_RE.match(st)
            or source_blocks.is_no_output_line(st)):
        return None
    for r in _view(block_tex, pdf_filename, ln, directory) or ():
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
    candidates = []
    for r in rows:
        if r[3] <= band[1] or r[1] >= band[3] or r[2] <= band[0] or r[0] >= band[2]:
            continue
        if (r[2] - r[0] < seed0[2] - seed0[0] and r[0] < seed0[0] - 10.0):
            prose.append(r)
        else:
            candidates.append(r)
    # 几何 cue 判不了的行并发做 synctex 校验（每行 edit + view 两个
    # 子进程，band 行数多时串行要十几轮）。
    anchors = _parallel_map(
        lambda r: _prose_row_line(r, lines, page, block_tex, pdf_filename,
                                  directory),
        candidates)
    for r, anchor in zip(candidates, anchors):
        if anchor is not None:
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
                       directory, image_rects, glyph_rects=(), band=_UNSET,
                       prose_click=_UNSET, src=_UNSET, reverse_done=False):
    '''空间降级：反查行不在块内（或块矩形不含点击点）时，在附近源码块中
    找 PDF 矩形真正覆盖点击点的最小块。synctex 对无记录区域（图片内部、
    公式间隙）会返回最近的**块外**行，仅靠 expand_to_block 会静默失败。

    block_tex 为反查命中的文件（块所在文件，可能是 include 子文件）。
    返回 (start, end, kind, env, rect) 或 None。后台线程调用。

    band / prose_click / src / reverse_done 由 resolve_block 传入已算好的
    视觉归属中间结果（不传时本函数自行计算，行为一致）：resolve_block 在
    末尾调用本函数时已经把 _visual_block_source 跑过一遍，重算等于把最贵
    的锚搜索再做一次。
    '''
    ranges = _block_ranges(lines)[0]
    if band is _UNSET:
        band = _glyph_band(glyph_rects, x, y) if glyph_rects else None
    if prose_click is _UNSET:
        prose_click = False
        if band is not None:
            seed = _click_seed_row(_glyph_rows(glyph_rects), band, x, y)
            prose_click = (seed is not None
                           and _prose_row_line(seed, lines, page, block_tex,
                                               pdf_filename, directory) is not None)
    if band is not None and not prose_click:
        # 点击在正文行（公式+正文聚成同一 band 等）时不做视觉块
        # 归属，免得整 band 被归给其中的公式块。
        if src is _UNSET:
            src = _visual_block_source(band, glyph_rects, lines, page,
                                       block_tex, pdf_filename, directory, x, y)
        if src is None and not reverse_done:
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


def _image_source_line(image_rect, lines, page, block_tex, pdf_filename,
                       directory):
    r'''图片矩形（top-down points）→ 源码 \includegraphics 行（1-based）。

    图片不在浮动体环境内（minipage + \captionof 等）时源码侧没有可归属的
    块，edit 反查与 _fallback_block_at 空间降级都会落空；而该行自身的
    synctex view 盒就是这张图的排版盒。

    两级判定：
      1) view 几何：行盒与图片矩形的交集面积 ≥ 图片面积的
         _IMAGE_LINE_OVERLAP，或图片中心落在行盒内（容差 _CLICK_TOL）；
         多个候选行取交集占比最高者。
      2) edit 采样（view 不给图片行盒的引擎）：矩形内多点反查，只认落在
         本文件 \includegraphics 行上的落点，文件不同则不猜。

    无命中返回 None。后台线程调用。
    '''
    if (not lines or not isinstance(image_rect, (tuple, list))
            or len(image_rect) != 4):
        return None
    ix1, iy1, ix2, iy2 = image_rect
    area = (ix2 - ix1) * (iy2 - iy1)
    if area <= 0:
        return None
    cx, cy = (ix1 + ix2) / 2.0, (iy1 + iy2) / 2.0
    best = None
    checked = 0
    for ln, raw in enumerate(lines, start=1):
        if '\\includegraphics' not in raw or raw.strip().startswith('%'):
            continue
        checked += 1
        if checked > _MAX_IMAGE_LINE_CANDIDATES:
            break
        for r in _view(block_tex, pdf_filename, ln, directory) or ():
            if r['page'] != page + 1:
                continue
            rx1, ry1 = r['h'], r['v'] - r['height']
            rx2, ry2 = r['h'] + r['width'], r['v']
            ox = min(ix2, rx2) - max(ix1, rx1)
            oy = min(iy2, ry2) - max(iy1, ry1)
            if ox <= 0 or oy <= 0:
                continue
            ratio = (ox * oy) / area
            inside = (rx1 - _CLICK_TOL <= cx <= rx2 + _CLICK_TOL
                      and ry1 - _CLICK_TOL <= cy <= ry2 + _CLICK_TOL)
            if ratio < _IMAGE_LINE_OVERLAP and not inside:
                continue
            if best is None or ratio > best[0]:
                best = (ratio, ln)
    if best is not None:
        return best[1]
    # view 记录缺失：矩形内多点 edit 反查（与 Ctrl+点击反查同源），只认
    # 落在本文件 \includegraphics 行上的落点。
    width, height = ix2 - ix1, iy2 - iy1
    for fx, fy in _IMAGE_EDIT_SAMPLES:
        pos = _edit(pdf_filename, page + 1, ix1 + width * fx, iy1 + height * fy,
                    directory)
        if pos is None:
            continue
        filename = pos.get('filename')
        if (filename and block_tex
                and os.path.realpath(filename) != os.path.realpath(block_tex)):
            continue
        ln = pos.get('line')
        if not isinstance(ln, int) or not 1 <= ln <= len(lines):
            continue
        raw = lines[ln - 1]
        if '\\includegraphics' in raw and not raw.strip().startswith('%'):
            return ln
    return None


def _is_includegraphics_line(raw):
    '''整行是否含有效 \\includegraphics（注释行不算）。'''
    return '\\includegraphics' in raw and not raw.strip().startswith('%')


def _is_caption_line(raw):
    '''整行是否含 \\caption / \\captionof（注释行不算）。'''
    return '\\caption' in raw and not raw.strip().startswith('%')


def _nearest_includegraphics_above(lines, line):
    r'''从 line 向上找最近的 \includegraphics 行（1-based）或 None。

    caption 与图必然在同一 minipage/figure/table 内，故向上搜时遇到非这类
    环境的 \begin 就停；遇到任何 \end{ 也停——那说明已经离开本块，再往上
    找到的是上一张图（实测首页 teaser 图下方正文若反查到图外，会被误认成
    上一张图）。
    '''
    for ln in range(line - 1, max(0, line - _CAPTION_SEARCH_LINES) - 1, -1):
        raw = lines[ln - 1]
        stripped = raw.strip()
        if _is_includegraphics_line(raw):
            return ln
        if stripped.startswith('%'):
            continue
        if stripped.startswith('\\end{'):
            return None
        if (stripped.startswith('\\begin{')
                and not any(env in stripped
                            for env in ('minipage', 'figure', 'table'))):
            return None
    return None


def _image_line_mapping(filename, lines, ln, focus_text):
    '''图片源码行 → 映射 dict（在浮动体块内则扩展整块）。'''
    start, end, kind, _env = _expand_to_block(lines, ln)
    if kind == 'line':
        start = end = ln
    return {'filename': filename, 'start_line': start, 'end_line': end,
            'focus_text': focus_text or '', 'focus_kind': 'block'}


def _image_line_above_mapping(filename, lines, line, focus_text):
    r'''已反查到的源码行 → 向上找同块最近的 \includegraphics。

    图片内部 synctex 无记录时反查会落到图下方 caption/说明文字行（图片
    矩形中心最近的记录），该行与 \includegraphics 同处一个 minipage/
    figure，直接向上认图即可。不跨环境边界（见 _nearest_includegraphics_above）。
    '''
    if not lines or not filename or not isinstance(line, int):
        return None
    if not 1 <= line <= len(lines):
        return None
    if _is_includegraphics_line(lines[line - 1]):
        return _image_line_mapping(filename, lines, line, focus_text)
    target = _nearest_includegraphics_above(lines, line)
    if target is None:
        return None
    return _image_line_mapping(filename, lines, target, focus_text)


def _image_caption_mapping(image_rect, glyph_rects, page, filename, lines,
                           pdf_filename, directory, focus_text):
    r'''图片下方最近的字形行 → 源码行 → 向上找同块 \includegraphics。

    兜底顺序里的「文本行 synctex」一级：不依赖图片行自身的 synctex 记录
    （PhiTeX 影子 gz 不给图片行盒，view 几何与图内 edit 采样都落空），也不
    依赖 origins 通道（一次性 phitex 构建没有 viewer WS），只要求图下方的
    caption/说明文字行能被反查——文本行的 synctex 记录任何引擎都有。

    只取图片下缘之下 _CAPTION_BAND 内、且横向与图片有重叠的字形行（页眉
    页脚/旁栏不参与，避免认到别的块），按 y 升序逐行尝试，最近的优先。
    '''
    if (not lines or not glyph_rects
            or not isinstance(image_rect, (tuple, list))
            or len(image_rect) != 4):
        return None
    ix1, iy1, ix2, iy2 = image_rect
    rows = [r for r in _glyph_rows(glyph_rects)
            if iy2 - 2 <= r[1] <= iy2 + _CAPTION_BAND
            and r[0] < ix2 and r[2] > ix1]
    for row in rows[:_CAPTION_CANDIDATES]:
        cx = (row[0] + row[2]) / 2.0
        cy = (row[1] + row[3]) / 2.0
        pos = _edit(pdf_filename, page + 1, cx, cy, directory)
        if pos is None:
            continue
        pos_filename = pos.get('filename')
        if (filename and pos_filename
                and os.path.realpath(pos_filename) != os.path.realpath(filename)):
            continue
        ln = pos.get('line')
        if not isinstance(ln, int) or not 1 <= ln <= len(lines):
            continue
        target = _nearest_includegraphics_above(lines, ln)
        if target is None:
            continue
        return _image_line_mapping(pos_filename or filename, lines, target,
                                   focus_text)
    return None


def _image_block_mapping(image_rect, page, filename, lines, pdf_filename,
                         directory, focus_text=''):
    '''整图选区的源码兜底映射（与 _map_sync 的 block/image 返回同构）。

    行落在 figure/table 等块内时扩展为整块；否则只给 \includegraphics 行。
    '''
    if not filename:
        return None
    ln = _image_source_line(image_rect, lines, page, filename, pdf_filename,
                            directory)
    if ln is None:
        return None
    return _image_line_mapping(filename, lines, ln, focus_text)


def _image_origin_mapping(image_rect, origin_positions, document, active_lines,
                          active_lines_by_file, focus_text):
    r'''origins 字形 → 图片源码映射（PhiTeX 无图片 synctex 记录时）。

    两级归属：
      1) 图片矩形内的字形直接落在 \includegraphics 行 → 用它。
      2) 图片下缘之下最近的 \caption/\captionof 行 → 向上找同块最近的
         \includegraphics（origins 只记文本字形时图本身无字形，caption 是
         图的可靠同块锚）。
    只认 \includegraphics 行：图片内部若混入文字字形（图中标注）不该把
    批注带到那些行。后台线程调用（positions 是主线程预取的纯数据）。
    '''
    if not origin_positions or not isinstance(image_rect, (tuple, list)):
        return None
    positions = origin_positions.get(tuple(image_rect)) or ()
    if not positions:
        return None
    ix1, iy1, ix2, iy2 = image_rect
    inside = []
    below = []
    for position in positions:
        filename = position.get('filename')
        ln = position.get('line')
        if not filename or not isinstance(ln, int):
            continue
        lines = _lines_for(document, filename, active_lines,
                           active_lines_by_file)
        if not lines or not 1 <= ln <= len(lines):
            continue
        x = position.get('x')
        y = position.get('y')
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            continue
        if ix1 - 3 <= x <= ix2 + 3 and iy1 - 3 <= y <= iy2 + 3:
            inside.append((y, filename, ln, lines))
        elif y > iy2:
            below.append((y, filename, ln, lines))
    for _y, filename, ln, lines in sorted(inside, key=lambda entry: entry[0]):
        if _is_includegraphics_line(lines[ln - 1]):
            return _image_line_mapping(filename, lines, ln, focus_text)
    for _y, filename, ln, lines in sorted(below, key=lambda entry: entry[0])[
            :_CAPTION_CANDIDATES]:
        if not _is_caption_line(lines[ln - 1]):
            continue
        target = _nearest_includegraphics_above(lines, ln)
        if target is not None:
            return _image_line_mapping(filename, lines, target, focus_text)
    return None


def _origin_image_positions(document, payload):
    r'''payload 内各图片矩形 → PhiTeX origins 源码位置（**主线程**调用）。

    origins 查询要泵主上下文（build_system.query_origin_positions_in_rect
    同步 ≤1s），不能放进后台线程；结果是纯数据 dict，随 extra 传给后台
    线程判定。非 PhiTeX live / 未连接 / 无该接口返回 None（退回 synctex
    链）。返回 {rect: [{'filename', 'line', ...}]}，矩形内无字形的键不出现。
    '''
    build_system = getattr(document, 'build_system', None)
    query = getattr(build_system, 'query_origin_positions_in_rect', None)
    if not callable(query):
        return None
    try:
        if not build_system.is_phitex_live_build():
            return None
    except Exception:
        return None
    client = getattr(build_system, 'viewer_client', None)
    if not getattr(client, 'connected', False):
        return None
    page = payload.get('page')
    if not isinstance(page, int) or page < 0:
        return None
    kind = payload.get('kind')
    if kind in ('block', 'image'):
        rects = [payload.get('rect')]
    elif kind == 'area':
        rects = list(payload.get('image_rects') or ())[:4]
    else:
        return None
    result = {}
    for rect in rects:
        if not isinstance(rect, (tuple, list)) or len(rect) != 4:
            continue
        # 向下扩展 caption 带：图本身常无 origins 字形，下方 caption 是同块锚。
        query_rect = (rect[0], rect[1], rect[2], rect[3] + _CAPTION_BAND)
        try:
            positions = query(page, query_rect)
        except Exception:
            continue
        if positions:
            result[tuple(rect)] = positions
    return result or None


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

    整个解析在 query_scope 内进行：同一次点击里重复的 synctex 查询
    （锚搜索、步进、紧框、空间降级高度重叠）只打一次子进程。
    '''
    with query_scope():
        return _resolve_block(document, pdf_filename, page, x, y, active_lines,
                              image_rects, glyph_rects, active_lines_by_file)


def _resolve_block(document, pdf_filename, page, x, y, active_lines,
                   image_rects, glyph_rects, active_lines_by_file):
    tex_filename = document.get_filename()
    if not tex_filename or not pdf_filename:
        return None
    directory = synctex_query.synctex_directory_for_source(tex_filename, pdf_filename)
    pos = _edit(pdf_filename, page + 1, x, y, directory)
    if pos is None:
        return None
    lines = _lines_for(document, pos['filename'], active_lines,
                       active_lines_by_file)
    if not lines:
        return None
    start, end, kind, env = _expand_to_block(lines, pos['line'])
    rect = None
    band = _glyph_band(glyph_rects, x, y) if glyph_rects else None
    rows = _glyph_rows(glyph_rects) if glyph_rects else []
    seed = (_click_seed_row(rows, band, x, y)
            if band is not None else None)
    # 点击落在经校验的正文行（公式+正文聚成同一 band、页码等）时默认
    # 交回段落吸附，免得整 band 被归给其中的公式块（实测公式下方正文
    # 点击被误归公式）。但正文行的 view 记录常混入邻块公式盒，公式行
    # 反查也会被 _prose_row_line 误认成 prose；故仍算一次视觉归属，
    # 由源码顺序 + 反查行真实输出位置判定是否推翻误判。
    prose_click = (seed is not None
                   and _prose_row_line(seed, lines, page, pos['filename'],
                                       pdf_filename, directory) is not None)
    src = (_visual_block_source(band, glyph_rects, lines, page,
                                pos['filename'], pdf_filename, directory, x, y)
           if band is not None else None)
    if src is not None and prose_click:
        src_line = pos['line']
        if seed is not None and src_line < src[0]:
            polluted = _line_output_outside_click(
                src_line, seed, rows, page, pos['filename'], pdf_filename,
                directory, True)
        elif seed is not None and src_line > src[1]:
            polluted = _line_output_outside_click(
                src_line, seed, rows, page, pos['filename'], pdf_filename,
                directory, False)
        else:
            polluted = False
        if polluted:
            prose_click = False
        else:
            src = None
    reverse_done = False
    if (src is None and band is not None and not prose_click
            and kind != 'line' and _is_visual_env(env)):
        # 上方锚也失真（phitex 把数学盒记到上方正文行、公式自身行零
        # 记录）时，从 band 下方可靠锚反向步进归属，防直接接受 edit
        # 反查到的邻块。
        src = _visual_block_source_reverse(band, glyph_rects, lines, page,
                                           pos['filename'], pdf_filename,
                                           directory, x, y)
        reverse_done = True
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
                                  directory, image_rects, glyph_rects=glyph_rects,
                                  band=band, prose_click=prose_click, src=src,
                                  reverse_done=reverse_done)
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
    约定的 1-based。后台线程调用。整个判定在 query_scope 内：上方/下方
    锚步进高度重叠的查询只打一次子进程。
    '''
    with query_scope():
        return _backward_math_redirect(document, pdf_filename, page, x, y,
                                       position, active_lines, glyph_rects,
                                       directory)


def _backward_math_redirect(document, pdf_filename, page, x, y, position,
                            active_lines, glyph_rects, directory):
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

    # PhiTeX origins（主线程同步 ≤1s）：图片本身常无 synctex 记录（影子 gz
    # 不给图片行盒，view 几何与 edit 采样都落空），页上的图可能自带 origins
    # 字形；按图片矩形取字形，结果是纯数据，随 extra 交给后台线程判定。
    extra['origin_image_positions'] = _origin_image_positions(build_document,
                                                              payload)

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
    origin_positions = extra.get('origin_image_positions')

    def _image_anchor_mapping(rect):
        r'''图片锚点兜底：PhiTeX origins 字形优先，其次图下方 caption 文本行
        反查，最后 \includegraphics 行盒几何。

        只在源文件已由先前锚点确定后启用，避免把图片写到别的 include 子
        文件（跨文件直接跳过，不猜）。
        '''
        if filename is None or not lines:
            return None
        for mapped in (
                _image_origin_mapping(rect, origin_positions, document,
                                      active_lines, active_lines_by_file,
                                      extra.get('area_text')),
                _image_caption_mapping(rect, extra.get('glyph_rects'), page,
                                       filename, lines, pdf_filename,
                                       directory, extra.get('area_text')),
                _image_block_mapping(rect, page, filename, lines,
                                     pdf_filename, directory,
                                     extra.get('area_text'))):
            if mapped is None:
                continue
            if (os.path.realpath(mapped['filename'])
                    != os.path.realpath(filename)):
                continue
            return mapped
        return None

    for anchor in anchors:
        kind = anchor[0]
        rect = anchor[1]
        cx, cy = anchor[2] if kind == 'vector' else _area_point(rect)
        pos = _edit(pdf_filename, page + 1, cx, cy, directory)
        if pos is None:
            if kind == 'vector':
                # 没有源文件线索时无法安全处理 include 工程；不跨文件
                # 搜索邻近块，避免把空白区域写到别的子 tex。
                return None
            if kind == 'image' and filename is not None and lines:
                # 图片内部 synctex 无记录：origins 字形 / \includegraphics 行盒
                # 几何兜底（源文件已由先前锚点确定，不跨文件猜）。
                mapped = _image_anchor_mapping(rect)
                if mapped is not None:
                    if start is None:
                        start, end = mapped['start_line'], mapped['end_line']
                    else:
                        start = min(start, mapped['start_line'])
                        end = max(end, mapped['end_line'])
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
                # 图片不在浮动体环境内（minipage + \captionof 等）：源码侧
                # 无块可归属。先用已反查到的行向上认图（图片内部无记录时反查
                # 会落到图下方 caption 行），再走 origins / caption / 行盒几何。
                resolved = _image_line_above_mapping(
                    filename, lines, pos.get('line'), extra.get('area_text'))
                if resolved is None:
                    resolved = _image_anchor_mapping(rect)
                if resolved is None:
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
        block_start, block_end, block_kind, _env = _expand_to_block(lines, corrected)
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
    '''PDF 选区 → 源码映射（同步）。整个映射在 query_scope 内进行：同一次
    选区里重复的 synctex 查询（多锚点、块解析、空间降级高度重叠）只打一次
    子进程。后台线程调用。'''
    with query_scope():
        return _map_sync_inner(document, payload, extra, pdf_filename,
                               tex_filename, active_lines, active_lines_by_file)


def _map_sync_inner(document, payload, extra, pdf_filename, tex_filename,
                    active_lines, active_lines_by_file):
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
        pos = _edit(pdf_filename, payload['page'] + 1, cx, cy, directory)
        if pos is None:
            # 图片内部 synctex 常无记录，反查直接落空；整图选区改走 PhiTeX
            # origins 字形、图下方 caption 文本行反查与 \includegraphics
            # 行盒几何兜底。
            if payload['kind'] != 'image' or not tex_filename:
                return None
            root_lines = _lines_for(document, tex_filename, active_lines,
                                    active_lines_by_file)
            # 逐级尝试，命中即停：写成元组会在循环前把每个兜底都算一遍，
            # caption 命中时仍会白跑一次 \includegraphics 行盒几何扫描
            # （最多 40 行 view 查询 + 图内 edit 采样）。
            mapped = _image_origin_mapping(
                payload.get('rect'),
                extra.get('origin_image_positions'), document,
                active_lines, active_lines_by_file,
                extra.get('focus_text'))
            if mapped is not None:
                return mapped
            mapped = _image_caption_mapping(
                payload.get('rect'), extra.get('glyph_rects'),
                payload['page'], tex_filename, root_lines,
                pdf_filename, directory, extra.get('focus_text'))
            if mapped is not None:
                return mapped
            return _image_block_mapping(
                payload.get('rect'), payload['page'], tex_filename,
                root_lines, pdf_filename, directory,
                extra.get('focus_text'))
        lines = _lines_for(document, pos['filename'], active_lines,
                           active_lines_by_file)
        if not lines:
            return None
        start, end, kind, _env = _expand_to_block(lines, pos['line'])
        if kind == 'line':
            # 反查落在块外行（图片内部等无 synctex 记录区域）：空间降级。
            fallback = _fallback_block_at(
                lines, pos['line'], payload['page'], cx, cy,
                pos['filename'], pdf_filename, directory,
                extra.get('image_rects', ()),
                glyph_rects=extra.get('glyph_rects', ()))
            if fallback is None:
                # 空间降级也找不到覆盖图片的块（源码侧无 figure/table
                # 环境）：整图选区改走 origins 字形、已反查行向上认图、
                # 图下方 caption 文本行反查与 \includegraphics 行盒几何。
                if payload['kind'] == 'image':
                    # 同上：逐级兜底，命中即停，避免 caption 命中后仍
                    # 白跑 \includegraphics 行盒几何扫描。
                    mapped = _image_origin_mapping(
                        payload.get('rect'),
                        extra.get('origin_image_positions'), document,
                        active_lines, active_lines_by_file,
                        extra.get('focus_text'))
                    if mapped is not None:
                        return mapped
                    mapped = _image_line_above_mapping(
                        pos['filename'], lines, pos.get('line'),
                        extra.get('focus_text'))
                    if mapped is not None:
                        return mapped
                    mapped = _image_caption_mapping(
                        payload.get('rect'),
                        extra.get('glyph_rects'), payload['page'],
                        pos['filename'], lines, pdf_filename,
                        directory, extra.get('focus_text'))
                    if mapped is not None:
                        return mapped
                    return _image_block_mapping(
                        payload.get('rect'), payload['page'],
                        pos['filename'], lines, pdf_filename,
                        directory, extra.get('focus_text'))
                return None
            start, end, kind, _env, _rect = fallback
        return {'filename': pos['filename'], 'start_line': start, 'end_line': end,
                'focus_text': extra.get('focus_text') or '', 'focus_kind': 'block'}

    # 文字拖选：首末两点反查。
    page_a, xa, ya = extra['point_a']
    page_b, xb, yb = extra['point_b']
    pos_a = _edit(pdf_filename, page_a + 1, xa, ya, directory)
    pos_b = _edit(pdf_filename, page_b + 1, xb, yb, directory)
    if pos_a is None and pos_b is None:
        return None
    if pos_a is None:
        pos_a = pos_b
    if pos_b is None:
        pos_b = pos_a
    same_file = _same_source_path(pos_a['filename'], pos_b['filename'])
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
        s, e, kind, _env = _expand_to_block(lines, ln)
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