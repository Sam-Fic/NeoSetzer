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

'''归属账本：记下"文档的每一行是谁写进去的"，供 Diff 视图逐处标注。

原来的实现只有一个布尔量 `_human_edited`：只要 buffer 里出现过一次键入就
置 True、永不复位，也只喂给通知措辞。它答不了"这 9 处改动里哪几处是我改的"，
而且有四个失真源——闩锁不复位、脏行队列被 ChangeHighlight 每轮消费（只剩
"上一轮以来"）、行号不跟随漂移、区间有上限截断。

本模块换成逐行记账，只用两个互补信号：

* **typed**：用户在本编辑器 buffer 里真的键入（Document 的
  `_mark_dirty_lines` 会转发，`_loading_from_disk` / 撤销期间的写入不算）。
* **external**：两次观察之间正文变了，但那段区间没有被键入覆盖——那是
  磁盘上有别的进程写了文件（agent 的落盘、外部编辑器、脚本）。

每次观察都把"上次观察到的正文 → 当前正文"按行 diff 成若干 hunk，
`equal` 的 hunk 沿用旧标签，`replace`/`insert` 的 hunk 逐行判定：落在
typed 区间内是 you，否则是 agent。这样行号漂移由 diff 自己吸收，不需要
维护偏移量；agent 整段重写时会连同用户刚打的字一起覆盖，标签随之变成
agent——与"当前这一行是谁写的"的语义一致。

关键取舍：**宁可标 unknown，也不猜**。认不出的（change 落在没有观察过的
文件、行号越界、标签缺失）一律 unknown，UI 上按"未标注"呈现。把用户的
修改说成 agent 的，比不标更坏。
'''

import difflib

import threading

# 归属。'you' 与 'agent' 是本视图的主轴；'external' 是"有外部进程写了，
# 但没有 AI 任务在途"（例如先 Compare to HEAD、再用别的编辑器改了一版），
# 与 agent 区分开是为了不把外部工具的改动算到 agent 头上。
OWNER_YOU = 'you'
OWNER_AGENT = 'agent'
OWNER_EXTERNAL = 'external'
# 一处改动跨了双方的行（同一段既被键入又被外部写入覆盖/相邻）。
OWNER_MIXED = 'mixed'
OWNER_UNKNOWN = 'unknown'

# 行标签的内部取值。'baseline' = 自基线以来没被动过（理论上不该出现在
# compare 的 change 里，出现即视为无法判定）。
_LABEL_BASELINE = 'baseline'

# 「这一处改动是推断而非观察到的」——用于在弹窗里如实说明多文件工程里
# 子文件的归属依据（见 owners_for_changes）。
INFERRED = 'inferred'


class ProvenanceLedger(object):
    '''逐行归属账本。所有 public 方法都可在主线程调用；读取侧做了快照。'''

    def __init__(self):
        self._lock = threading.Lock()
        # 基线时刻的正文（仅用于诊断/测试，判定用 observed → 当前）。
        self.baseline_text = None
        # 最近一次观察到的正文与其逐行标签（等长）。
        self.observed_text = None
        self._labels = []
        # 自上次观察以来用户键入过的行区间（0-based 闭区间）。
        self._typed_ranges = []
        # agent 行数缓存：agent_touched() 每次 diff 状态变化都要问一次，
        # 遍历整份标签是 O(行数)；这里在 observe/reset 时顺手算好。
        self._agent_lines = 0

    # ---- 写入侧（主线程） ----

    def reset(self, text):
        '''换基线：所有行回到 baseline，清掉待判定的键入与外部编辑。

        text 为 None 表示彻底清空（解除武装 / 清基线）。'''
        with self._lock:
            self.baseline_text = text
            self.observed_text = text
            self._labels = [_LABEL_BASELINE] * self._line_count(text)
            self._typed_ranges = []
            self._agent_lines = 0

    def note_typed(self, start_line, end_line):
        '''记一次用户键入（0-based 闭区间，坐标为当前 buffer）。

        由 Document 在 `_mark_dirty_lines` 里转发——与改动高亮共用同一个
        判定口径（程序化读盘、撤销/重做都不算用户编辑）。

        这里只记区间不记文本：真正的行文本要等下一次 observe 才能从
        新正文里读出来（键入会让行号漂移，提前读会错位）。
        '''
        start = min(start_line, end_line)
        end = max(start_line, end_line)
        if start < 0:
            start = 0
        with self._lock:
            self._typed_ranges.append((start, end))
            self._merge_typed_locked()

    def observe(self, text, agent_in_flight=False):
        '''把"上次观察到的正文 → text"记进账本，并清空待判定的键入。

        由 DiffReview 在每次构建门控时调用（构建后的正文）。纯 CPU 的
        行级 diff，百 KB 文档在毫秒级。

        `agent_in_flight` 决定"磁盘上冒出来的改动"算谁的：
        * True（有 AI 任务在跑）→ agent：这是模型写文件的结果；
        * False → you：没有 AI 任务时磁盘变了，只可能是人（外部编辑器、
          脚本、git 操作）。

        旧实现把外部写入一律记成 agent。在"基线跟随 HEAD"的语义下那是错的：
        人自己的改动会被算到 agent 头上，正好是用户最初抱怨的那件事。
        '''
        external_owner = OWNER_AGENT if agent_in_flight else OWNER_YOU
        with self._lock:
            previous_text = self.observed_text
            typed = list(self._typed_ranges)
            self._typed_ranges = []

            if previous_text is not None and previous_text == text:
                # 快速路径：正文一个字都没变（构建重跑、只动了 PDF 侧）。
                # 不做全文 difflib——PhiTeX live 的构建间隔只有十几毫秒，
                # 每轮一次 O(n²) 的行级比对会直接吃掉主线程。这里只需要把
                # 键入区间补标进现有标签（与 _relabel 末尾的补标同一语义）。
                labels = self._labels
                if len(labels) == self._line_count(text):
                    for start, end in typed:
                        for index in range(max(0, start), min(end + 1, len(labels))):
                            if labels[index] == _LABEL_BASELINE:
                                labels[index] = OWNER_YOU
                    self._recount_agent_locked()
                return

            previous_labels = list(self._labels)
            new_lines = self._split_lines(text)
            if previous_text is None:
                # 没有基线起点（解除武装后仍在构建）：按来源记外部写入。
                self.observed_text = text
                self._labels = [external_owner] * len(new_lines)
                self._recount_agent_locked()
                return
            new_labels = self._relabel(previous_text, previous_labels, text,
                                       new_lines, typed, external_owner)
            self.observed_text = text
            self._labels = new_labels
            self._recount_agent_locked()

    def _recount_agent_locked(self):
        '''刷新 agent 行数缓存（observe/reset 的收尾，O(行数) 一次）。'''
        self._agent_lines = sum(1 for label in self._labels
                                if label == OWNER_AGENT)

    # ---- 读取侧（工作线程可调） ----

    def owners_for_changes(self, changes, main_filename, project_files=None,
                           task_in_flight=False):
        '''给 compare 的 changes 标注归属。

        返回 {change_n: {'owner': ..., 'inferred': bool}}。

        判定规则：
        * 主文件里的改动：按行标签判定；跨了 you 与 agent/external 的记
          mixed；行号越界或无标签记 unknown。
        * 其它文件（\\input/\\include 子文件）里的改动：本编辑器看不到那些
          文件的 buffer，只能按"当时有没有 AI 任务在途"推断——在途记
          agent 并标 inferred=True，否则记 unknown。UI 必须把 inferred
          如实说出来，不能让用户以为那是观察到的。
        '''
        with self._lock:
            labels = tuple(self._labels)
            observed = self.observed_text
        owners = {}
        main = self._normalize_path(main_filename)
        base_dir = self._document_directory(main)
        for change in changes or ():
            if not isinstance(change, dict):
                continue
            number = change.get('n')
            owner, inferred = self._owner_for_change(change, labels, observed,
                                                     main, base_dir, task_in_flight)
            owners[number] = {'owner': owner, 'inferred': inferred}
        return owners

    def counts_by_owner(self, owners):
        '''把 owners_for_changes 的结果按归属汇总（通知文案用）。

        mixed 与 unknown 单独计数：不并进 agent 或 you，避免"看着像全是我
        改的"或反之。
        '''
        summary = {OWNER_AGENT: 0, OWNER_YOU: 0, OWNER_MIXED: 0,
                   OWNER_EXTERNAL: 0, OWNER_UNKNOWN: 0}
        for entry in (owners or {}).values():
            owner = entry.get('owner') if isinstance(entry, dict) else entry
            if owner not in summary:
                owner = OWNER_UNKNOWN
            summary[owner] += 1
        return summary

    def label_for_line(self, line):
        '''诊断/测试用：按 1-based 行号取标签。'''
        with self._lock:
            index = line - 1
            if 0 <= index < len(self._labels):
                return self._labels[index]
            return OWNER_UNKNOWN

    def agent_touched(self):
        """这一轮改动里有没有 agent 参与。

        只服务一件事：toast 该不该弹。人自己改文档时界面已经有反馈（PDF
        重排、构建状态），再弹一条属于噪音；只有 agent 动过手才值得打断。

        判据是账本里存不存在 agent 行——它由 observe() 时的
        agent_in_flight 决定，所以"发送后时间窗内的磁盘写入"也会让这里
        为真，覆盖"agent 刚写完、结果还没送达"的瞬间。

        读的是 observe/reset 时算好的计数：这条路径每次 diff 状态变化都会
        问一次，遍历整份标签是白花的 O(行数)。
        """
        with self._lock:
            return self._agent_lines > 0

    def counts(self):
        '''当前标签的分布（测试用）。'''
        with self._lock:
            counts = {}
            for label in self._labels:
                counts[label] = counts.get(label, 0) + 1
            return counts

    # ---- 内部 ----

    def _owner_for_change(self, change, labels, observed, main, base_dir,
                          task_in_flight):
        filename = self._resolve_change_path(change.get('file'), base_dir)
        line = change.get('line')
        if main is None or observed is None:
            return OWNER_UNKNOWN, False
        if filename is None or filename != main:
            # 子文件 / 路径对不上：只能推断。
            if task_in_flight:
                return OWNER_AGENT, True
            return OWNER_UNKNOWN, False
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            return OWNER_UNKNOWN, False
        span = self._change_line_span(change)
        end = line - 1 + span
        start = line - 1
        if start >= len(labels):
            return OWNER_UNKNOWN, False
        seen = {labels[index] for index in range(start, min(end, len(labels)))}
        seen.discard(_LABEL_BASELINE)
        if not seen:
            return OWNER_UNKNOWN, False
        if seen == {OWNER_YOU}:
            return OWNER_YOU, False
        if OWNER_YOU in seen:
            # 跨了双方：同一段里既有键入的行又有外部写入的行。
            return OWNER_MIXED, False
        if OWNER_AGENT in seen and OWNER_EXTERNAL in seen:
            return OWNER_MIXED, False
        if OWNER_AGENT in seen:
            return OWNER_AGENT, False
        if OWNER_EXTERNAL in seen:
            return OWNER_EXTERNAL, False
        return OWNER_UNKNOWN, False

    @staticmethod
    def _change_line_span(change):
        '''一处改动在**新正文**里占几行。

        compare 的 line 是改动起始行；new_text 可能含换行（整段插入）。
        取换行数 + 1，至少 1 行。
        '''
        text = change.get('new_text') or ''
        return max(1, text.count('\n') + 1)

    @staticmethod
    def _normalize_path(path):
        if not path:
            return None
        import os
        return os.path.normpath(os.path.abspath(os.path.expanduser(path)))

    @classmethod
    def _resolve_change_path(cls, path, base_dir):
        '''把 compare 的 file 字段解析成绝对路径。

        compare 给的可能是绝对路径，也可能是**相对当前工作目录**的路径
        （PhiTeX 在文档目录里跑，所以 main.tex / chapters/intro.tex 这种
        形态很常见）。只做 abspath 会把相对名拼到 NeoSetzer 的进程 cwd 上，
        与文档目录对不上，结果是主文件的每一处改动都被判成"子文件只能
        推断"——归属整体失效。这里显式按文档目录解析相对路径。
        '''
        if not path:
            return None
        import os
        expanded = os.path.expanduser(path)
        if not os.path.isabs(expanded):
            if base_dir:
                expanded = os.path.join(base_dir, expanded)
        return os.path.normpath(os.path.abspath(expanded))

    @staticmethod
    def _document_directory(main_path):
        if not main_path:
            return None
        import os
        return os.path.dirname(main_path) or None

    @staticmethod
    def _split_lines(text):
        '''与 GtkTextBuffer 的"行"口径一致：按 \\n 切，末尾换行不产生空行。

        GtkTextBuffer.get_line_count() 对 "a\\nb\\n" 给 2 行（末尾换行属于
        第 2 行的行终止符），"a\\nb" 也是 2 行。str.splitlines() 同样如此，
        但会把 \\r 也当行界——这里统一按 \\n 切，避免 CRLF 文档行数对不上。
        '''
        if text is None:
            return []
        if text == '':
            return ['']
        lines = text.split('\n')
        if lines and lines[-1] == '':
            lines.pop()
        return lines

    @classmethod
    def _line_count(cls, text):
        return len(cls._split_lines(text))

    def _merge_typed_locked(self):
        '''合并相邻/重叠的键入区间，避免一次键入攒出几十个单行区间。'''
        if not self._typed_ranges:
            return
        ranges = sorted(self._typed_ranges)
        merged = [list(ranges[0])]
        for start, end in ranges[1:]:
            if start <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        self._typed_ranges = [(start, end) for start, end in merged]

    def _relabel(self, previous_text, previous_labels, text, new_lines, typed,
                 external_owner):
        '''按行 diff 重算标签。

        equal 段沿用旧标签；replace/insert 段逐行看是否落在 typed 区间内，
        不在的就是"磁盘写入"——归属由 external_owner 决定（有 AI 任务时是
        agent，否则是人）。
        typed 区间是"当前 buffer 坐标"，即 text 的坐标——observe 被调用时
        buffer 已经是 text，两者同坐标系。

        PhiTeX live 每次打字停顿（150ms）都可能触发一轮自动构建，diff 模式带
        基线时 build 后都会走到这里。整篇 SequenceMatcher 在每次键入后重跑
        是 O(文档) 的 Python 循环；先把最长公共前后缀行剥掉，只对真正变动的
        中间段跑 diff——对"敲一个字/改一行"的常态几乎退化成 O(1)。
        '''
        old_lines = self._split_lines(previous_text)
        # previous_labels 与 old_lines 应当等长；历史数据异常时按 unknown 补齐，
        # 绝不因长度不齐抛异常（那会让整个 Diff 功能停摆）。
        if len(previous_labels) != len(old_lines):
            previous_labels = list(previous_labels[:len(old_lines)])
            previous_labels += [_LABEL_BASELINE] * (len(old_lines) - len(previous_labels))
        old_count = len(old_lines)
        new_count = len(new_lines)
        prefix = 0
        max_prefix = min(old_count, new_count)
        while prefix < max_prefix and old_lines[prefix] == new_lines[prefix]:
            prefix += 1
        suffix = 0
        max_suffix = min(old_count - prefix, new_count - prefix)
        while (suffix < max_suffix
               and old_lines[old_count - 1 - suffix] == new_lines[new_count - 1 - suffix]):
            suffix += 1
        labels = [OWNER_UNKNOWN] * new_count
        if prefix:
            labels[:prefix] = previous_labels[:prefix]
        if suffix:
            labels[new_count - suffix:] = previous_labels[old_count - suffix:]
        old_middle = old_lines[prefix:old_count - suffix]
        new_middle = new_lines[prefix:new_count - suffix]
        if old_middle or new_middle:
            matcher = difflib.SequenceMatcher(
                None, old_middle, new_middle, autojunk=False)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == 'equal':
                    for offset in range(j2 - j1):
                        labels[prefix + j1 + offset] = previous_labels[prefix + i1 + offset]
                elif tag in ('replace', 'insert'):
                    for index in range(prefix + j1, prefix + j2):
                        labels[index] = (OWNER_YOU if self._line_typed(index, typed)
                                         else external_owner)
                # 'delete'：新正文里没有对应的行，无需标注。
        # 键入但没造成行级差异的行（行内微调后又被外部写回同样内容）：
        # 仍然算用户写的——它们在 equal 段里会被沿用旧标签，这里补一次。
        for start, end in typed:
            for index in range(max(0, start), min(end + 1, len(labels))):
                if labels[index] == _LABEL_BASELINE:
                    labels[index] = OWNER_YOU
        return labels

    @staticmethod
    def _line_typed(index, typed):
        for start, end in typed:
            if start <= index <= end:
                return True
        return False
