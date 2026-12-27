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

r'''latexdiff 通用 compare 后端：不依赖 PhiTeX，产出与
`phitex session compare --json` 同形的 payload。

流程（全部在临时影子目录里做，不碰用户输出目录）：
1. reference 是 git rev 时用 `git archive` 取基线树；是绝对路径时按
   旧主文件副本处理（只替换主文件，与现有文件通道语义一致）。
2. 复制主文件所在目录到影子目录，把每个内容有变的 .tex 换成
   `latexdiff old new` 的输出；主文件永远走 latexdiff（即使内容没变，
   它的 preamble 里带着 \DIFadd/\DIFdel 的定义，子文件里的标记要靠它）。
3. 扫描 diff 源里的 \DIFadd{...}/\DIFdel{...} 得到 change 列表，并在每个
   改动两端插入 `\NSDmark{id}{a|b}`（zref-savepos，记录位置/绝对页码/
   字号/版心几何到 .aux）。
4. 用用户选定的 LaTeX 引擎在影子目录编译（--output-directory 指向独立
   产物目录），读 .aux 把每处改动换算成 diff PDF 上的 [x0,y0,x1,y1]
   （points、页左上原点、y 向下，与 phitex_compare 的 bbox 惯例一致）。

刻意不做的事：
* 非实时——只在手动 Refresh / 取基线时跑一次；
* 不做排版裁剪缩略图（png --compare 的等价物）；
* 多行改动是块级包络（首尾基线 + 版心宽度），跨页改动 bbox 为 null。
'''

import difflib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

from setzer.helpers import sandbox
from setzer.helpers.synctex_line_repair import normalize, visible_source_text

# 构建临时目录的护栏：畸形项目不该把整棵大树拷进临时目录。
MAX_PROJECT_FILES = 2000
MAX_ARCHIVE_FILE_BYTES = 5 * 1024 * 1024
BIG_FILE_SYMLINK_THRESHOLD = 20 * 1024 * 1024
# 引擎单遍超时与遍数（两遍给交叉引用收敛，第三遍确认 aux 稳定）。
PASS_TIMEOUT_S = 180
MAX_PASSES = 3

_SKIP_DIRS = ('.git', '.neosetzer', '.phitex', '.texwerk', '__pycache__',
              'node_modules', '.hg', '.svn')
_SKIP_SUFFIXES = ('.aux', '.log', '.out', '.toc', '.fls', '.fdb_latexmk',
                  '.synctex.gz', '.synctex', '.blg', '.bcf', '.run.xml',
                  '.pyc', '.pyo')
_MACRO_RE = re.compile(r'\\(DIFadd|DIFdel)(?:FL)?\s*\{')
_MERGE_NOISE_RE = re.compile(
    r'\\DIF(?:add|del)(?:begin|end)(?:FL)?(?![A-Za-z])')
_SECTION_RE = re.compile(
    r'\\(?:part|chapter|section|subsection|subsubsection)\*?\s*\{([^{}]*)\}')
_LABEL_RE = re.compile(
    r'^\\zref@newlabel\{nsd:(\d+):([abz])\}\{(((?:\\[a-zA-Z@]+\{[^{}]*\})|[^{}])*)\}')
_PROP_RE = re.compile(r'\\(posx|posy|abspage|nsdph|nsdpw|nsdlm|nsdtw|nsdfs)'
                      r'\{([^{}]*)\}')

# 注入到主 diff 文档 preamble 的定位宏。`\NSDmark{0}{z}` 在文末记最后一页
# 的绝对页码（pages）；其余属性挂在 savepos 列表上随每个标记一起写入 aux。
MARKER_PREAMBLE = r'''
\usepackage{zref-savepos}
\usepackage{zref-abspage}
\makeatletter
\zref@newprop*{nsdph}{\the\paperheight}
\zref@newprop*{nsdpw}{\the\paperwidth}
\zref@newprop*{nsdlm}{\the\oddsidemargin}
\zref@newprop*{nsdtw}{\the\textwidth}
\zref@newprop*{nsdfs}{\f@size}
\zref@addprops{savepos}{nsdph,nsdpw,nsdlm,nsdtw,nsdfs,abspage}
\providecommand{\NSDmark}[2]{\zsavepos{nsd:#1:#2}}
\AtEndDocument{\NSDmark{0}{z}}
\makeatother
'''


def tool_available(name):
    '''工具在当前运行环境里能不能起（沙盒里有就用沙盒，否则看宿主）。'''
    if not name:
        return False
    if shutil.which(name):
        return True
    try:
        return sandbox.which_on_host(name) is not None
    except Exception:
        return False


def _sibling_latexdiff(engine):
    '''沿引擎可执行文件（含软链解析后的真实路径）同目录找 latexdiff。

    TinyTeX 等发行版的 bin 目录常被部分软链进 ~/.local/bin（pdflatex 有、
    latexdiff 不一定有）；此时 latexdiff 与引擎在同一个发行版 bin 里，
    按引擎位置找比要求 PATH 里再补一条更可靠。
    '''
    if not engine:
        return None
    paths = []
    for finder in (shutil.which, sandbox.which_on_host):
        try:
            found = finder(engine)
        except Exception:
            found = None
        if found:
            paths.append(found)
    for base in list(paths):
        try:
            paths.append(os.path.realpath(base))
        except OSError:
            pass
    for path in paths:
        candidate = os.path.join(os.path.dirname(path), 'latexdiff')
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def latexdiff_executable(engine=None):
    found = shutil.which('latexdiff')
    if found:
        return found
    try:
        host = sandbox.which_on_host('latexdiff')
    except Exception:
        host = None
    if host:
        return host
    return _sibling_latexdiff(engine)


def latexdiff_available(engine=None):
    return latexdiff_executable(engine) is not None


# ---- latexdiff 输出扫描 ----

def _mask_comments(text):
    '''把 TeX `%` 注释（含转义判断）替换成等长空格，保留字符下标。'''
    characters = list(text)
    length = len(characters)
    index = 0
    while index < length:
        if characters[index] == '%':
            slashes = 0
            cursor = index - 1
            while cursor >= 0 and characters[cursor] == '\\':
                slashes += 1
                cursor -= 1
            if slashes % 2 == 0:
                while index < length and characters[index] != '\n':
                    characters[index] = ' '
                    index += 1
                continue
        index += 1
    return ''.join(characters)


def parse_dif_occurrences(text):
    '''扫描 `\\DIFadd{...}` / `\\DIFdel{...}`（含 FL 变体）及其文本区间。

    返回按出现顺序排列的 dict 列表：{start, end, kind, text}，start/end 是
    **整个宏调用**（`\\DIFadd{...}`）在 text 里的字符区间，text 是花括号
    参数的原始内容。括号按嵌套深度配对，跳过反斜杠转义的 `\\{` / `\\}`；
    `%` 注释里的伪调用不参与。嵌套的同名宏（理论不该出现）会被整个外层
    跳过参数扫描，不会重复记账。
    '''
    occurrences = []
    masked = _mask_comments(text or '')
    position = 0
    length = len(text or '')
    while position < length:
        match = _MACRO_RE.search(masked, position)
        if match is None:
            break
        brace = match.end() - 1
        depth = 0
        index = brace
        while index < length:
            char = masked[index]
            if char == '\\':
                index += 2
                continue
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0:
                    break
            index += 1
        if index >= length:
            break
        kind = 'add' if match.group(1) == 'DIFadd' else 'del'
        occurrences.append({
            'start': match.start(),
            'end': index + 1,
            'kind': kind,
            'text': text[brace + 1:index],
        })
        position = index + 1
    return occurrences


def _gap_is_mergeable(gap):
    '''两处改动之间只有 begin/end 标记与空白 → 同一处的 del+add。'''
    cleaned = _MERGE_NOISE_RE.sub('', gap or '')
    cleaned = cleaned.replace('{}', '').replace('~', '')
    return not cleaned.strip()


def group_file_changes(occurrences, rel_path):
    '''把一文件的 occurrences 合并成界面要的 changes。

    相邻的 del+add（或 add+del）合成一条 kind='change'，old_text 取
    del、new_text 取 add；孤立的保持 add/del。返回的每条带 `occ_ids`
    （按文本顺序的 marker id）供 bbox 取首尾位置，以及 file/line/
    section/old_text/new_text/kind。
    '''
    changes = []
    index = 0
    count = len(occurrences)
    while index < count:
        current = occurrences[index]
        following = occurrences[index + 1] if index + 1 < count else None
        paired = False
        if (following is not None and following['kind'] != current['kind']
                and _gap_is_mergeable(
                    following.get('gap_before', ''))):
            first = current if current['start'] <= following['start'] else following
            last = following if first is current else current
            deletion = current if current['kind'] == 'del' else following
            addition = current if current['kind'] == 'add' else following
            changes.append({
                'kind': 'change',
                'old_text': deletion['text'],
                'new_text': addition['text'],
                'file': rel_path,
                'line': addition.get('line') or current.get('line') or 1,
                'section': addition.get('section') or current.get('section'),
                'occ_ids': [first['id'], last['id']],
            })
            paired = True
            index += 2
        if paired:
            continue
        addition = current['kind'] == 'add'
        changes.append({
            'kind': 'add' if addition else 'del',
            'old_text': '' if addition else current['text'],
            'new_text': current['text'] if addition else '',
            'file': rel_path,
            'line': current.get('line') or 1,
            'section': current.get('section'),
            'occ_ids': [current['id']],
        })
        index += 1
    return changes


def mark_diff_text(text, occurrences):
    '''在每个 occurrence 两侧插入 `\\NSDmark{id}{a|b}`。'''
    parts = []
    last = 0
    for occurrence in occurrences:
        parts.append(text[last:occurrence['start']])
        parts.append('\\NSDmark{%d}{a}' % occurrence['id'])
        parts.append(text[occurrence['start']:occurrence['end']])
        parts.append('\\NSDmark{%d}{b}' % occurrence['id'])
        last = occurrence['end']
    parts.append(text[last:])
    return ''.join(parts)


def inject_preamble(text):
    '''把定位宏插到 `\\begin{document}` 之前。'''
    index = text.find('\\begin{document}')
    if index < 0:
        return MARKER_PREAMBLE + '\n' + text
    return text[:index] + MARKER_PREAMBLE + '\n' + text[index:]


def _strip_diff_for_alignment(text):
    '''剥掉 latexdiff 的外壳，保留行数，供行对齐比较可见文字。

    不能简单删 `\\DIFdel{...}` 连同换行：行号映射必须与 diff 源逐行对齐。
    删除内容替换成等量换行；`\\DIFadd{...}` 拆壳保留内容；`%DIF...` 注释
    清成空格。这样一条改动行洗完后基本就是新文件对应行。
    '''
    characters = list(text or '')
    length = len(characters)
    index = 0
    while index < length:
        if characters[index] == '%':
            slashes = 0
            cursor = index - 1
            while cursor >= 0 and characters[cursor] == '\\':
                slashes += 1
                cursor -= 1
            if slashes % 2 == 0:
                while index < length and characters[index] != '\n':
                    characters[index] = ' '
                    index += 1
                continue
        index += 1
    result = ''.join(characters)
    result = re.sub(
        r'\\NSDmark\s*\{[^{}]*\}\s*\{[^{}]*\}', ' ', result)
    pattern = re.compile(r'\\(DIFdel|DIFadd)(?:FL)?\s*\{')

    def find_end(source, opening):
        depth = 0
        cursor = opening
        while cursor < len(source):
            char = source[cursor]
            if char in '{}':
                slashes = 0
                probe = cursor - 1
                while probe >= 0 and source[probe] == '\\':
                    slashes += 1
                    probe -= 1
                if slashes % 2 == 0:
                    if char == '{':
                        depth += 1
                    else:
                        depth -= 1
                        if depth == 0:
                            return cursor
            cursor += 1
        return len(source) - 1

    # 由内向外反复拆（上限防异常输入死循环）：DIFdel 整段丢弃，
    # DIFadd 拆壳保留内容。
    for _ in range(64):
        parts = []
        last = 0
        updated = False
        search_from = 0
        while True:
            match = pattern.search(result, search_from)
            if match is None:
                break
            updated = True
            opening = match.end() - 1
            closing = find_end(result, opening)
            parts.append(result[last:match.start()])
            if match.group(1) == 'DIFadd':
                parts.append(result[opening + 1:closing])
            else:
                parts.append(''.join(
                    '\n' if char == '\n' else ' '
                    for char in result[match.start():closing + 1]))
            last = closing + 1
            search_from = last
        if not updated:
            break
        parts.append(result[last:])
        result = ''.join(parts)
    result = re.sub(
        r'\\DIF(?:add|del)(?:begin|end)(?:FL)?(?![A-Za-z])', '', result)
    return result


def _line_similarity(left, right):
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right,
                                   autojunk=False).ratio()


def _align_change_hunk(diff_norms, new_norms, anchor):
    '''把一段改动 hunk 内的 diff 行对齐到新文件行（允许一对多）。'''
    m = len(diff_norms)
    n = len(new_norms)
    if m <= 0:
        return []
    if n <= 0:
        return [None] * m
    if m * n > 250000:
        return [None] * m
    gap = 0.25
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    back = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = -i * gap
        back[i][0] = 1
    for j in range(1, n + 1):
        dp[0][j] = -j * gap
        back[0][j] = 2
    for i in range(1, m + 1):
        left = diff_norms[i - 1]
        row = dp[i]
        prev_row = dp[i - 1]
        back_row = back[i]
        for j in range(1, n + 1):
            right = new_norms[j - 1]
            if not left and not right:
                score = 0.35
            elif left and right:
                if left == right:
                    score = 0.875
                else:
                    ratio = difflib.SequenceMatcher(
                        None, left, right, autojunk=False).ratio()
                    score = ratio - 0.125
            else:
                score = -0.75
            diagonal = prev_row[j - 1] + score
            skip_diff = prev_row[j] - gap
            skip_new = row[j - 1] - gap
            if diagonal >= skip_diff and diagonal >= skip_new:
                row[j] = diagonal
                back_row[j] = 3
            elif skip_diff >= skip_new:
                row[j] = skip_diff
                back_row[j] = 1
            else:
                row[j] = skip_new
                back_row[j] = 2
    mapping = [None] * m
    i, j = m, n
    while i > 0 or j > 0:
        direction = back[i][j]
        if i > 0 and j > 0 and direction == 3:
            mapping[i - 1] = j - 1
            i -= 1
            j -= 1
        elif i > 0 and (j == 0 or direction == 1):
            i -= 1
        elif j > 0:
            j -= 1
        else:
            break
    return mapping


def map_diff_lines_to_new(diff_text, new_text):
    '''diff 输出第 k 行 → 当前文件第 j 行（0-based）的映射。

    未改动行仍用 SequenceMatcher 精确锁定；改动 hunk 里不能再整块塞到
    起始行——latexdiff 往往一对多/多对一地保留新文件行，必须剥掉
    `\\DIFadd`/`\\DIFdel` 后按行内容重新对齐，否则整块修改的表格点击
    任意一行都会跳回第一行。
    '''
    diff_lines = diff_text.split('\n')
    new_lines = new_text.split('\n')
    stripped = _strip_diff_for_alignment(diff_text).split('\n')
    if len(stripped) < len(diff_lines):
        stripped.extend([''] * (len(diff_lines) - len(stripped)))
    elif len(stripped) > len(diff_lines):
        stripped = stripped[:len(diff_lines)]
    diff_norms = [normalize(visible_source_text(line)) for line in stripped]
    new_norms = [normalize(visible_source_text(line)) for line in new_lines]
    mapping = [0] * len(diff_lines)
    matcher = difflib.SequenceMatcher(None, diff_lines, new_lines,
                                      autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for offset in range(i2 - i1):
                mapping[i1 + offset] = j1 + offset
            continue
        anchor = min(j1, max(0, len(new_lines) - 1))
        hunk_diff = diff_norms[i1:i2]
        hunk_new = new_norms[j1:j2]
        aligned = _align_change_hunk(hunk_diff, hunk_new, anchor)
        resolved = list(aligned)
        # 未对齐的续行（latexdiff 把一条源码行的引用拆到多行）归到内容
        # 最接近的前/后已对齐行，而不是盲目标 hunk 起点或上一行。
        for index, value in enumerate(resolved):
            if value is not None:
                continue
            before = None
            for cursor in range(index - 1, -1, -1):
                if resolved[cursor] is not None:
                    before = resolved[cursor]
                    break
            after = None
            for cursor in range(index + 1, len(aligned)):
                if aligned[cursor] is not None:
                    after = aligned[cursor]
                    break
            text = hunk_diff[index]
            if (before is not None and after is not None
                    and len(text) >= 4):
                left_text = hunk_new[before] if before < len(hunk_new) else ''
                right_text = hunk_new[after] if after < len(hunk_new) else ''
                left_score = _line_similarity(text, left_text)
                right_score = _line_similarity(text, right_text)
                resolved[index] = before if left_score >= right_score else after
            elif before is not None:
                resolved[index] = before
            elif after is not None:
                resolved[index] = after
            else:
                resolved[index] = 0
        for offset, value in enumerate(resolved):
            mapping[i1 + offset] = min(
                max(j1 + value, 0), max(0, len(new_lines) - 1))
    return mapping, new_lines


def _relative_inside(path, root):
    if not path or not root:
        return None
    path = os.path.normpath(os.path.abspath(path))
    root = os.path.normpath(os.path.abspath(root))
    try:
        relative = os.path.relpath(path, root)
    except ValueError:
        return None
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return None
    return relative


def synctex_forward_targets(meta, source_filename, line):
    '''源码（原文件, 1-based 行）→ [(diff 影子文件, marked 行 1-based)]。

    latexdiff 后端会保存 marked 源的行号映射；未改动子文件在影子目录里
    行号不变，直接查影子副本。
    '''
    if not isinstance(meta, dict) or not source_filename:
        return []
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return []
    project_dir = meta.get('project_dir')
    shadow_root = meta.get('shadow_root')
    relative = _relative_inside(source_filename, project_dir)
    if relative is None:
        return []
    relative = relative.replace(os.sep, '/')
    entries = meta.get('files') or {}
    entry = entries.get(relative)
    if isinstance(entry, dict):
        shadow_path = entry.get('shadow') or os.path.join(shadow_root, relative)
        line_map = entry.get('line_map') or []
        targets = []
        wanted = line - 1
        for index, mapped in enumerate(line_map):
            if mapped == wanted:
                targets.append((shadow_path, index + 1))
        return targets
    shadow_path = os.path.join(shadow_root, relative) if shadow_root else ''
    if not shadow_path or not os.path.isfile(shadow_path):
        shadow_path = source_filename
    return [(shadow_path, line)]


def synctex_backward_position(meta, position):
    '''synctex edit 给出的影子位置 → 原工程文件位置（均为 1-based 行）。'''
    if not isinstance(meta, dict) or not isinstance(position, dict):
        return None
    filename = position.get('filename')
    line = position.get('line')
    if not filename or not isinstance(line, int) or line < 1:
        return None
    project_dir = meta.get('project_dir')
    shadow_root = meta.get('shadow_root')
    if not os.path.isabs(filename):
        # synctex 里的相对路径以编译 cwd（影子目录）为基准，不能按
        # NeoSetzer 进程 cwd 解析。
        shadow_candidate = (os.path.normpath(
            os.path.join(shadow_root, filename)) if shadow_root else None)
        if (shadow_candidate
                and _relative_inside(shadow_candidate, shadow_root) is not None):
            normalized = shadow_candidate
        elif project_dir:
            normalized = os.path.normpath(os.path.join(project_dir, filename))
        else:
            normalized = os.path.normpath(os.path.abspath(filename))
    else:
        normalized = os.path.normpath(os.path.abspath(filename))
    relative = _relative_inside(normalized, shadow_root)
    if relative is None:
        relative = _relative_inside(normalized, project_dir)
        if relative is None:
            return None
        relative = relative.replace(os.sep, '/')
        return dict(position, filename=os.path.join(
            project_dir, relative), line=line)
    relative = relative.replace(os.sep, '/')
    entries = meta.get('files') or {}
    entry = entries.get(relative)
    mapped_line = line
    if isinstance(entry, dict):
        line_map = entry.get('line_map') or []
        index = line - 1
        if index < 0 or index >= len(line_map):
            return None
        mapped = line_map[index]
        if mapped is None:
            return None
        mapped_line = mapped + 1
    original = os.path.join(project_dir, relative)
    if not os.path.isfile(original):
        return None
    return dict(position, filename=original, line=mapped_line,
                column=None, offset=None)


def section_for_line(new_lines, line_number):
    '''改动所在位置之前最近的 sectioning 标题（找不到返回 None）。'''
    title = None
    end = max(0, min(int(line_number or 1), len(new_lines)))
    for line in new_lines[:end]:
        for match in _SECTION_RE.finditer(line):
            value = match.group(1).strip()
            if value:
                title = value
    return title


def scan_file_changes(rel_path, diff_text, new_text, id_start):
    '''解析一个文件的 diff 输出，返回 (changes, occurrences, next_id)。

    occurrences 已补全 id/line/section/gap_before（供合并与行号）。
    '''
    occurrences = parse_dif_occurrences(diff_text)
    # 主文档的 preamble 不参与正文 diff：latexdiff 的定义区不该被当成
    # 改动（定义行里的 `\DIFadd{...}` 形态虽不常见，注释里也可能出现）。
    body_start = diff_text.find('\\begin{document}')
    if body_start > 0:
        occurrences = [occurrence for occurrence in occurrences
                       if occurrence['start'] >= body_start]
    mapping, new_lines = map_diff_lines_to_new(diff_text, new_text)
    next_id = id_start
    previous_end = -1
    for occurrence in occurrences:
        occurrence['id'] = next_id
        next_id += 1
        diff_line = diff_text.count('\n', 0, occurrence['start'])
        mapped = mapping[diff_line] if diff_line < len(mapping) else 0
        occurrence['line'] = mapped + 1
        occurrence['section'] = section_for_line(new_lines, mapped + 1)
        gap = (diff_text[previous_end:occurrence['start']]
               if previous_end >= 0 else '')
        occurrence['gap_before'] = gap
        previous_end = occurrence['end']
    changes = group_file_changes(occurrences, rel_path)
    return changes, occurrences, next_id


# ---- aux 解析与坐标换算 ----

def parse_aux_labels(aux_text):
    '''解析 `\\zref@newlabel{nsd:<id>:<a|b|z>}` → {(id, tag): props}。'''
    labels = {}
    for line in (aux_text or '').splitlines():
        line = line.strip()
        if not line.startswith('\\zref@newlabel{nsd:'):
            continue
        match = _LABEL_RE.match(line)
        if match is None:
            continue
        properties = {}
        for prop in _PROP_RE.finditer(match.group(3)):
            properties[prop.group(1)] = prop.group(2)
        labels[(int(match.group(1)), match.group(2))] = properties
    return labels


def _pt_to_bp(value):
    try:
        return float(str(value).replace('pt', '').strip()) * 72.0 / 72.27
    except (TypeError, ValueError):
        return None


def _sp_to_bp(value):
    try:
        return float(value) * 72.0 / (65536.0 * 72.27)
    except (TypeError, ValueError):
        return None


def marker_bbox(start_props, end_props):
    '''起止标记属性 → (page, bbox_topdown) 或 (None, None)。

    zref-savepos 的 posx/posy 单位是 sp、原点在页面左下（y 向上）；这里
    换页高翻成页左上原点 y 向下、单位 points（phitex_compare 的 bbox
    惯例）。跨页、缺关键属性一律退化为 None。
    '''
    if not start_props or not end_props:
        return None, None
    page = start_props.get('abspage')
    if not page or page != end_props.get('abspage'):
        return None, None
    xa = _sp_to_bp(start_props.get('posx'))
    ya = _sp_to_bp(start_props.get('posy'))
    xb = _sp_to_bp(end_props.get('posx'))
    yb = _sp_to_bp(end_props.get('posy'))
    page_height = _pt_to_bp(start_props.get('nsdph'))
    font_size = _pt_to_bp(start_props.get('nsdfs'))
    text_width = _pt_to_bp(start_props.get('nsdtw'))
    left_margin = _pt_to_bp(start_props.get('nsdlm'))
    if None in (xa, ya, xb, yb, page_height, font_size):
        return None, None
    if font_size <= 0:
        font_size = 10.0
    ascent = 0.78 * font_size
    descent = 0.25 * font_size
    if abs(ya - yb) < 0.5 * font_size:
        x0, x1 = min(xa, xb), max(xa, xb)
    else:
        if text_width is None or text_width <= 0:
            return None, None
        margin = 72.0 + (left_margin or 0.0)
        x0, x1 = margin, margin + text_width
    y_top = max(ya, yb) + ascent
    y_bottom = min(ya, yb) - descent
    bbox = [x0, page_height - y_top, x1, page_height - y_bottom]
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        return None, None
    try:
        page_number = int(str(page))
    except (TypeError, ValueError):
        return None, None
    return page_number, bbox


def _clean_number(value):
    return round(float(value), 3)


# ---- 基线树 / 影子目录 ----

def _decode(data):
    return data.decode('utf-8', errors='replace')


def _strip_prefix(name, prefix):
    if prefix and prefix != '.':
        prefix = prefix.strip('/')
        if not prefix:
            return name
        if not name.startswith(prefix + '/'):
            return None
        return name[len(prefix) + 1:]
    return name


def git_archive_texts(directory, rev):
    '''`git archive rev` → {相对 directory 的路径: 文本}；失败返回 None。'''
    try:
        toplevel_proc = subprocess.run(
            sandbox.host_command('git', ['-C', directory, 'rev-parse',
                                         '--show-toplevel']),
            capture_output=True, text=True, timeout=15)
        if toplevel_proc.returncode != 0:
            return None
        toplevel = toplevel_proc.stdout.strip()
        if not toplevel:
            return None
        prefix = os.path.relpath(os.path.abspath(directory),
                                 os.path.abspath(toplevel))
        archive = subprocess.run(
            sandbox.host_command('git', ['-C', directory, 'archive',
                                         '--format=tar', rev]),
            capture_output=True, timeout=60)
        if archive.returncode != 0 or not archive.stdout:
            return None
        texts = {}
        with tarfile.open(fileobj=io.BytesIO(archive.stdout),
                          mode='r:') as bundle:
            members = [member for member in bundle.getmembers()
                       if member.isfile()]
            names = [member.name.replace('\\', '/') for member in members]
            stripped_prefix = prefix.strip('/') if prefix else ''
            rooted = bool(stripped_prefix and stripped_prefix != '.'
                          and any(name.startswith(stripped_prefix + '/')
                                  for name in names))
            for member, name in zip(members, names):
                if name.startswith('/') or '..' in name.split('/'):
                    continue
                if rooted:
                    relative = _strip_prefix(name, prefix)
                    if not relative:
                        # 仓库根前缀模式下的目录外文件（如仓库根的
                        # README）：不属于本文档目录，不能收进基线。
                        continue
                elif prefix and prefix != '.':
                    # `git -C <子目录> archive` 的成员名已相对该目录。
                    relative = name
                else:
                    relative = name
                if any(part == '..' for part in relative.split('/')):
                    continue
                if member.size > MAX_ARCHIVE_FILE_BYTES:
                    continue
                handle = bundle.extractfile(member)
                if handle is None:
                    continue
                texts[relative] = _decode(handle.read())
        return texts
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        return None


def empty_body_old(new_text):
    '''新文件（基线里不存在）的旧版骨架：保留 preamble、正文清空。

    这样 latexdiff 会把整篇正文标成新增，而不是因 old 缺失直接失败。
    '''
    index = new_text.find('\\begin{document}')
    if index < 0:
        return new_text
    return new_text[:index] + '\\begin{document}\n\n\\end{document}\n'


def empty_old_for_missing_file(new_text):
    '''基线树里不存在的新文件旧版。

    主文件/独立文档带 preamble 时保留骨架；\\input 子文件通常没有
    \\begin{document}，回空串让 latexdiff 把整份内容标成新增。
    '''
    if not new_text:
        return ''
    if '\\begin{document}' not in new_text:
        return ''
    return empty_body_old(new_text)


def list_project_files(root, suffix=None):
    '''影子目录里的文件相对路径（跳过隐藏 VCS/缓存目录与产物）。'''
    collected = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs
                         if name not in _SKIP_DIRS
                         and not os.path.islink(os.path.join(current, name)))
        for name in sorted(files):
            if name.endswith(_SKIP_SUFFIXES):
                continue
            if suffix and not name.endswith(suffix):
                continue
            relative = os.path.relpath(os.path.join(current, name), root)
            collected.append(relative.replace(os.sep, '/'))
    return collected


def copy_project_tree(source, destination, skip_output=None):
    '''把工程目录复制到临时影子目录（大文件用软链，限制文件数）。'''
    os.makedirs(destination, exist_ok=True)
    skip_abs = os.path.abspath(skip_output) if skip_output else None
    count = 0
    for current, dirs, files in os.walk(source):
        dirs[:] = sorted(name for name in dirs
                         if name not in _SKIP_DIRS
                         and os.path.abspath(os.path.join(current, name))
                         != skip_abs
                         and not os.path.islink(os.path.join(current, name)))
        relative_root = os.path.relpath(current, source)
        target_root = (destination if relative_root == '.'
                       else os.path.join(destination, relative_root))
        try:
            os.makedirs(target_root, exist_ok=True)
        except OSError:
            continue
        for name in sorted(files):
            if count >= MAX_PROJECT_FILES:
                return
            if name.endswith(_SKIP_SUFFIXES):
                continue
            source_path = os.path.join(current, name)
            target_path = os.path.join(target_root, name)
            try:
                if (os.path.getsize(source_path)
                        > BIG_FILE_SYMLINK_THRESHOLD):
                    os.symlink(os.path.abspath(source_path), target_path)
                else:
                    shutil.copy2(source_path, target_path)
            except OSError:
                continue
            count += 1


# ---- 编译器调用 ----

def _no_window_kwargs():
    if sys.platform == 'win32':
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    return {}


def _build_env():
    env = os.environ.copy()
    if 'TEXMFHOME' not in env:
        env['TEXMFHOME'] = os.path.join(os.path.expanduser('~'), 'texmf')
    return env


def parse_log_errors(log_text):
    '''从 emTeX/TeX 日志抓出前几条 `!` 错误。'''
    errors = []
    lines = (log_text or '').splitlines()
    for index, line in enumerate(lines):
        if not line.startswith('!'):
            continue
        message = line.lstrip('!').strip()
        if index + 1 < len(lines) and lines[index + 1].startswith('l.'):
            message = '{} ({})'.format(message, lines[index + 1].strip())
        if message:
            errors.append(message)
        if len(errors) >= 5:
            break
    return errors


class LatexdiffComparator(object):
    '''一次 latexdiff 对比的完整实现；每次 compare() 产出一个独立临时目录。'''

    def __init__(self, tex_filename, engine='pdflatex', extra_arguments=(),
                 timeout=600, output_directory=None):
        self.tex_filename = tex_filename
        self.engine = engine or 'pdflatex'
        self.extra_arguments = tuple(extra_arguments or ())
        self.timeout = timeout
        self.output_directory = output_directory
        self._lock = threading.Lock()
        self._process = None
        self._stopped = False
        self._workdirs = []

    def available(self):
        return (latexdiff_available(self.engine)
                and tool_available(self.engine)
                and bool(self.tex_filename))

    # -- 生命周期 --

    def stop(self):
        with self._lock:
            self._stopped = True
            process = self._process
        self._kill(process)

    def cleanup(self):
        with self._lock:
            workdirs = list(self._workdirs)
            self._workdirs = []
        for path in workdirs:
            shutil.rmtree(path, ignore_errors=True)

    def _remember_workdir(self, path):
        old = []
        with self._lock:
            self._workdirs.append(path)
            while len(self._workdirs) > 2:
                old.append(self._workdirs.pop(0))
        for stale in old:
            shutil.rmtree(stale, ignore_errors=True)

    @staticmethod
    def _kill(process):
        if process is None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        except OSError:
            pass

    def _run(self, argv, cwd=None, timeout=120, binary=False):
        '''跑子进程，返回 (returncode, stdout, stderr)；超时/启动失败返回 None。

        stdout 与 stderr 必须分开收：latexdiff 的 diff 源只走 stdout，而它
        在遇到非标准写法时会把大批 WARNING 写到 stderr。两者混进同一管道
        会把警告写进 .tex 副本，编译立刻报 Missing \\begin{document}。
        '''
        with self._lock:
            if self._stopped:
                return None
            try:
                process = subprocess.Popen(
                    sandbox.host_fallback_argv(argv), cwd=cwd,
                    env=_build_env(), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, **_no_window_kwargs())
            except OSError:
                return None
            self._process = process
        try:
            output, error_output = process.communicate(
                timeout=max(1, timeout))
        except subprocess.TimeoutExpired:
            self._kill(process)
            return None
        finally:
            with self._lock:
                if self._process is process:
                    self._process = None
        text = output or b''
        error_text = error_output or b''
        if not binary:
            text = _decode(text)
            error_text = _decode(error_text)
        return process.returncode, text, error_text

    # -- 主流程 --

    def compare(self, reference, timeout=None):
        self._stopped = False
        deadline = time.monotonic() + (timeout or self.timeout)
        main_abs = os.path.abspath(self.tex_filename)
        directory = os.path.dirname(main_abs) or '.'
        main_rel = os.path.basename(main_abs)
        workdir = tempfile.mkdtemp(prefix='neosetzer-latexdiff-')
        self._remember_workdir(workdir)
        shadow = os.path.join(workdir, 'project')
        old_dir = os.path.join(workdir, 'old')
        out_dir = os.path.join(workdir, 'out')
        errors = []
        try:
            os.makedirs(old_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            copy_project_tree(directory, shadow, self.output_directory)
            if self.output_directory:
                stem = _stem(main_rel)
                for ending in ('.bbl', '.ind', '.toc'):
                    helper = os.path.join(self.output_directory,
                                          stem + ending)
                    if os.path.isfile(helper):
                        try:
                            shutil.copyfile(
                                helper, os.path.join(shadow, stem + ending))
                        except OSError:
                            pass
            old_texts = self._load_old_texts(directory, main_rel, reference)
            if old_texts is None:
                return {'error': 'could not read baseline tree',
                        'status': 4, 'changes': None, 'pdf': None}
            new_main_path = os.path.join(shadow, main_rel)
            try:
                with open(new_main_path, 'r', encoding='utf-8',
                          errors='replace') as handle:
                    new_main = handle.read()
            except OSError:
                return {'error': 'could not read main document',
                        'status': 4, 'changes': None, 'pdf': None}
            if main_rel not in old_texts:
                old_texts[main_rel] = empty_old_for_missing_file(new_main)
            tex_files = list_project_files(shadow, suffix='.tex')
            tex_files.sort(key=lambda rel: (rel != main_rel, rel))
            latexdiff_command = (latexdiff_executable(self.engine)
                                 or 'latexdiff')
            # 只有 git rev 的基线树是完整工程；绝对路径基线只替换主文件，
            # 子文件读当前版（缺失的子文件必须跳过，不能当成新增）。
            complete_tree = not (reference and os.path.isabs(reference))

            changes = []
            occurrences_by_file = {}
            raw_texts = {}
            marked_texts = {}
            raw_line_maps = {}
            marked_line_maps = {}
            next_id = 1
            latexdiff_failed = False
            timed_out = False
            for rel in tex_files:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    errors.append('latexdiff timed out before {}'.format(rel))
                    break
                if self._stopped:
                    break
                new_path = os.path.join(shadow, rel)
                try:
                    with open(new_path, 'r', encoding='utf-8',
                              errors='replace') as handle:
                        new_text = handle.read()
                except OSError:
                    continue
                old_text = old_texts.get(rel)
                if old_text is None:
                    if rel != main_rel and not complete_tree:
                        continue
                    old_text = empty_old_for_missing_file(new_text)
                if rel != main_rel and old_text == new_text:
                    continue
                old_path = os.path.join(old_dir, rel)
                try:
                    os.makedirs(os.path.dirname(old_path), exist_ok=True)
                    with open(old_path, 'w', encoding='utf-8',
                              newline='') as handle:
                        handle.write(old_text)
                except OSError:
                    errors.append('could not stage baseline for {}'.format(rel))
                    latexdiff_failed = True
                    continue
                # --graphics-markup=none：默认的图片高亮会往 preamble 里
                # 注入 \RequirePackage{settobox}，该宏包不在每个发行版里
                # （TinyTeX 默认就没有），会让整篇 diff 编译失败。文本级
                # diff 本来就不标图片，关掉它既省依赖也避开表格里的
                # Misplaced \noalign。
                result = self._run([latexdiff_command, old_path, new_path,
                                    '--graphics-markup=none'],
                                   timeout=min(120, max(1, remaining)))
                diff_text = None
                if result is not None and result[0] == 0 and result[1].strip():
                    # 只用 stdout：latexdiff 的 stderr 是警告，混进来会被
                    # 当成正文写进 .tex，编译报 Missing \begin{document}。
                    diff_text = result[1]
                else:
                    detail = ''
                    if result is not None:
                        detail = (result[2] or '').strip().splitlines()
                        detail = detail[0] if detail else ''
                    errors.append('latexdiff failed for {}{}'.format(
                        rel, ': ' + detail if detail else ''))
                    latexdiff_failed = True
                    if rel == main_rel:
                        diff_text = new_text
                    else:
                        continue
                file_changes, occurrences, next_id = scan_file_changes(
                    rel, diff_text, new_text, next_id)
                changes.extend(file_changes)
                occurrences_by_file[rel] = occurrences
                raw_texts[rel] = diff_text
                line_map, _ = map_diff_lines_to_new(diff_text, new_text)
                raw_line_maps[rel] = line_map
                marked = mark_diff_text(diff_text, occurrences)
                marked_map = line_map
                if rel == main_rel:
                    marked = inject_preamble(marked)
                    # inject_preamble 在 \begin{document} 前插入多行标记宏，
                    # 正文行号整体下移；把行映射同步平移过去。找不到
                    # \begin{document} 时宏插在文件开头，正文同样整体下移。
                    added_lines = (marked.count('\n')
                                   - diff_text.count('\n'))
                    begin = diff_text.find('\\begin{document}')
                    if added_lines > 0:
                        insert_line = (diff_text.count('\n', 0, begin)
                                       if begin >= 0 else 0)
                        shifted = [0] * (marked.count('\n') + 1)
                        for old_index, original in enumerate(line_map):
                            new_index = (old_index + added_lines
                                         if old_index >= insert_line
                                         else old_index)
                            if 0 <= new_index < len(shifted):
                                shifted[new_index] = original
                        marked_map = shifted
                marked_texts[rel] = marked
                marked_line_maps[rel] = marked_map

            if self._stopped:
                return {'error': 'cancelled', 'status': 4,
                        'changes': None, 'pdf': None, 'errors': errors}
            if timed_out:
                return {'error': 'latexdiff timed out', 'status': 4,
                        'changes': None, 'pdf': None, 'errors': errors}
            if not changes:
                if latexdiff_failed:
                    # 进程失败/超时是请求级失败，不能伪装成"成功但零改动"。
                    return {'error': 'latexdiff failed', 'status': 4,
                            'changes': None, 'pdf': None, 'errors': errors}
                return {'rev': reference, 'label': '',
                        'pdf': None, 'pages': None, 'tex': None,
                        'changes': [], 'errors': errors,
                        'backend': 'latexdiff'}

            for rel, text in marked_texts.items():
                self._write_text(os.path.join(shadow, rel), text)

            pdf_path, log_text = self._compile(shadow, out_dir, main_rel,
                                               deadline)
            if self._stopped:
                # 取消发生在编译期间：哪怕已经写出（可能不完整的）PDF，
                # 也不能当成成功结果交付。
                return {'error': 'cancelled', 'status': 4,
                        'changes': None, 'pdf': None}
            synctex_maps = marked_line_maps
            labels = {}
            aux_path = os.path.join(out_dir, _stem(main_rel) + '.aux')
            if pdf_path is None:
                if errors:
                    pass
                if self._stopped:
                    return {'error': 'cancelled', 'status': 4,
                            'changes': None, 'pdf': None}
                # 带标记编译失败：退回不带标记的 latexdiff 源再试一次，
                # 至少把纯 diff PDF 交出去（定位全部 null）。
                for rel, text in raw_texts.items():
                    self._write_text(os.path.join(shadow, rel), text)
                pdf_path, log_text = self._compile(shadow, out_dir, main_rel,
                                                   deadline)
                if self._stopped:
                    return {'error': 'cancelled', 'status': 4,
                            'changes': None, 'pdf': None}
                synctex_maps = raw_line_maps
                if pdf_path is None:
                    errors.extend(parse_log_errors(log_text))
                    return self._payload(reference, None, None, changes,
                                         labels, occurrences_by_file, errors)
            try:
                with open(aux_path, 'r', encoding='utf-8',
                          errors='replace') as handle:
                    labels = parse_aux_labels(handle.read())
            except OSError:
                labels = {}
            pages = None
            end_label = labels.get((0, 'z'))
            if end_label:
                try:
                    pages = int(str(end_label.get('abspage')))
                except (TypeError, ValueError):
                    pages = None
            synctex_meta = None
            if pdf_path:
                synctex_files = {}
                for rel, mapping in synctex_maps.items():
                    synctex_files[rel] = {
                        'shadow': os.path.join(shadow, rel),
                        'line_map': list(mapping),
                    }
                synctex_meta = {
                    'pdf': pdf_path,
                    'directory': out_dir,
                    'project_dir': directory,
                    'shadow_root': shadow,
                    'files': synctex_files,
                }
            return self._payload(reference, pdf_path, pages, changes, labels,
                                 occurrences_by_file, errors,
                                 synctex=synctex_meta)
        finally:
            if self._stopped:
                shutil.rmtree(workdir, ignore_errors=True)

    def _load_old_texts(self, directory, main_rel, reference):
        if reference and os.path.isabs(reference):
            try:
                with open(reference, 'r', encoding='utf-8',
                          errors='replace') as handle:
                    return {main_rel: handle.read()}
            except OSError:
                return None
        if not reference:
            return None
        return git_archive_texts(directory, reference)

    @staticmethod
    def _write_text(path, text):
        try:
            with open(path, 'w', encoding='utf-8', newline='') as handle:
                handle.write(text)
        except OSError:
            pass

    def _compile(self, shadow, out_dir, main_rel, deadline):
        stem = _stem(main_rel)
        command = [self.engine, '-interaction=nonstopmode']
        command += list(self.extra_arguments)
        command += ['-synctex=1', '-output-directory=' + out_dir, main_rel]
        aux_path = os.path.join(out_dir, stem + '.aux')
        log_path = os.path.join(out_dir, stem + '.log')
        pdf_path = os.path.join(out_dir, stem + '.pdf')
        previous_aux = None
        for pass_index in range(MAX_PASSES):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self._stopped:
                break
            result = self._run(command, cwd=shadow,
                               timeout=min(PASS_TIMEOUT_S, max(10, remaining)))
            if result is None:
                break
            # 第一遍建 aux，第二遍让引用收敛；aux 连续不变即停。
            try:
                with open(aux_path, 'rb') as handle:
                    current_aux = handle.read()
            except OSError:
                current_aux = None
            if pass_index >= 1 and current_aux == previous_aux:
                break
            previous_aux = current_aux
        log_text = ''
        try:
            with open(log_path, 'r', encoding='utf-8',
                      errors='replace') as handle:
                log_text = handle.read()
        except OSError:
            pass
        if os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 0:
            return pdf_path, log_text
        return None, log_text

    def _payload(self, reference, pdf_path, pages, changes, labels,
                 occurrences_by_file, errors, synctex=None):
        for change in changes:
            start_id = change.get('occ_ids', [None])[0]
            end_id = change.get('occ_ids', [None])[-1]
            page, bbox = None, None
            if start_id is not None and end_id is not None:
                page, bbox = marker_bbox(labels.get((start_id, 'a')),
                                         labels.get((end_id, 'b')))
            change['page'] = page
            change['bbox'] = [_clean_number(value) for value in bbox] \
                if bbox else None
            change.pop('occ_ids', None)
        for number, change in enumerate(changes, start=1):
            change['n'] = number
        for change in changes:
            change.setdefault('kind', 'change')
            change.setdefault('file', '')
            change.setdefault('line', 1)
            change.setdefault('old_text', '')
            change.setdefault('new_text', '')
            change.setdefault('section', None)
        return {
            'rev': reference,
            'label': '',
            'pdf': pdf_path,
            'pages': pages,
            'tex': None,
            'changes': changes,
            'errors': errors,
            'backend': 'latexdiff',
            'synctex': synctex,
        }


def _stem(relative_path):
    return os.path.splitext(os.path.basename(relative_path))[0]
