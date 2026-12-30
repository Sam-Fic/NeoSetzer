#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

from gi.repository import GLib

import bisect
import heapq
import re

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.observable import Observable
from setzer.document.snippet_preview.math_region_finder import find_math_regions
from setzer.document.parser.beamer_frames import extract_beamer_frame_titles
from setzer.document.parser.latex_braces import scan_balanced_braced_argument
from setzer.document.parser.structure_numbering import (
    AppendixStart,
    CounterChange,
    SectioningCommand,
    SecnumDepthChange,
    calculate_structure_numbers,
)


# 文档级符号正则：label/include/input/subfile/subimport/bibliography/
# addbibresource/todo/usepackage/bibitem。原实现在 on_insert_text 与
# on_text_deleted 两处各写一份相同字面量，每次按键都经
# ServiceLocator.get_regex_object(...) 哈希查表（compiled 对象虽被缓存，
# 但每次按键查表本身也是无谓开销）。提到模块级一次性查表，热路径只取
# 已编译对象直接 finditer。
_OTHER_SYMBOLS_REGEX_PATTERN = (r'\\(label|include|input|subfile|bibliography|addbibresource|todo)(?:\[[^\{\[]*\]){0,1}\{((?:\s|\w|\:|\.|,|\/|\\|\'|-|\"|\(|\))*)\}|\\(usepackage)(?:\[[^\{\[]*\]){0,1}\{((?:\s|\w|\:|,)*)\}|\\(bibitem)(?:\[.*\]){0,1}\{((?:\s|\w|\:)*)\}')

# 两参数导入命令：\subimport{chapters/}{intro}、\import{dir}{file} 等。
# 旧实现把第一个花括号参数（目录）当成文件名并补 .tex，既漏掉真正的子文档，
# 又在依赖列表里留下一个不存在的 chapters.tex。
_TWO_ARG_IMPORT_REGEX_PATTERN = r'\\(subimport|subincludefrom|import|inputfrom|includefrom)\*?\s*\{([^{}]*)\}\s*\{([^{}]*)\}'

# 保存范围扫描专用的依赖正则：与 _OTHER_SYMBOLS_REGEX_PATTERN 使用同一套
# 路径字符集，但只匹配 include/input/subfile 与 bibliography/addbibresource。
# 自动构建每 150ms 一轮，每轮只需知道"哪些已打开文档要被先保存"，
# 不值得为此跑一次全文 blocks/labels/math 解析（还会 emit finished_parsing
# 把侧栏、sticky scroll 等下游全部叫醒）。
_SOURCE_DEPENDENCY_REGEX = re.compile(
    r"""\\(include|input|subfile)(?:\[[^\{\[]*\])?\{((?:\s|\w|\:|\.|,|\/|\\|'|-|"|\(|\))*)\}"""
    r"""|\\(bibliography|addbibresource)(?:\[[^\{\[]*\])?\{((?:\s|\w|\:|,)*)\}"""
)

# 注释与字面环境屏蔽用的扫描正则。屏蔽后文本与原文等长（只把内容换成空格、
# 保留换行），因此 match 偏移可直接用于结构/引用定位。
_MASK_TOKEN_REGEX = re.compile(r'[\\%]')
_MASK_VERBATIM_ENV_REGEX = re.compile(
    r'\\(?:begin)\{(verbatim\*?|Verbatim\*?|lstlisting|minted|comment|alltt)\}')
_MASK_VERB_REGEX = re.compile(r'\\verb\*?(?![A-Za-z])')

# 供 LaTeXDB / 项目依赖扫描复用的已编译提取器（与 parser 的符号正则同源，
# 保证「已打开文档按缓冲区解析」与「未打开文件按磁盘解析」结果一致）。
_SOURCE_SYMBOLS_REGEX = re.compile(_OTHER_SYMBOLS_REGEX_PATTERN)
_SOURCE_TWO_ARG_IMPORTS = re.compile(_TWO_ARG_IMPORT_REGEX_PATTERN)

# 项目级配置依赖：KOMA 信件选项（.lco/.loc）与自定义文档类（.cls）。
# 该规则与 _OTHER_SYMBOLS_REGEX_PATTERN 分离，以保持后者的 group 编号稳定。
_PROJECT_DEPENDENCIES_REGEX_PATTERN = r'\\(LoadLetterOption|documentclass)\s*(?:\[[^\[\]]*\]\s*)?\{([^{}\s]+)\}'

# 引用命令正则：\ref/\eqref/\pageref/\autoref/\cref/\Cref/\vref/\nameref/
# \cpageref/\Cpageref，含 hyperref 星号形式与可选参数；键支持逗号分隔的
# 多引用（cleveref）。参数前的硬性 \{ 天然排除 \refstepcounter 等以 ref
# 开头的更长命令名；(?<!\\) 排除换行 \\ 之后紧跟 "ref" 文本的罕见情形。
# 与 _OTHER_SYMBOLS_REGEX_PATTERN 分离以保持二者的 group 编号稳定。
_REF_COMMANDS_REGEX_PATTERN = r'(?<!\\)\\(ref|eqref|pageref|autoref|cref|Cref|vref|nameref|cpageref|Cpageref)\*?(?:\[[^\{\[]*\])?\{((?:\s|\w|\:|\.|,|\/|-|\(|\))*)\}'

# \ref 族提取器的共享编译副本（LaTeXDB / 项目扫描使用，见 extract_source_symbols）。
_SOURCE_REFS = re.compile(_REF_COMMANDS_REGEX_PATTERN)

# 块级符号正则只处理换行和环境边界。章节标题由轻量定位正则配合
# 平衡花括号扫描器读取，以支持 \textit{...} 等嵌套 LaTeX 命令。
_BLOCK_SYMBOLS_REGEX_PATTERN = r'\n|\\(begin|end)\{((?:\w|•|\*)+)\}'
_SECTION_COMMAND_REGEX_PATTERN = r'\\(part|chapter|section|subsection|subsubsection|paragraph|subparagraph)(\*)?\s*\{'
_SECTION_NUMBERING_REGEX_PATTERN = r'\\(setcounter|addtocounter)\s*\{\s*(secnumdepth|part|chapter|section|subsection|subsubsection|paragraph|subparagraph)\s*\}\s*\{\s*(-?\d+)\s*\}'
_APPENDIX_REGEX_PATTERN = r'\\appendix(?![A-Za-z@])'
_DOCUMENT_CLASS_REGEX_PATTERN = r'\\documentclass\s*(?:\[[^\[\]]*\]\s*)?\{\s*([^,}\s]+)'
_CHAPTER_DOCUMENT_CLASSES = frozenset(('book', 'report', 'memoir', 'scrbook', 'scrreprt'))


class ParserLaTeX(Observable):

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.text_length = 0
        self.number_of_lines = 0
        self.block_symbol_matches = {'begin_or_end': list(), 'others': list()}
        self.other_symbols = list()
        self.two_arg_import_matches = list()
        self.project_dependency_matches = list()

        self.symbols = dict()
        self.symbols['bibitems'] = set()
        self.symbols['labels'] = set()
        self.symbols['labels_with_offset'] = list()
        # \ref 族引用目标：(键, 引用命令 offset)，逗号分隔的多键已拆开。
        # 供 label 未使用/重复检查与侧栏徽章消费。
        self.symbols['refs_with_offset'] = list()
        self.symbols['todos'] = set()
        self.symbols['todos_with_offset'] = set()
        self.symbols['included_latex_files'] = set()
        # 本地 Letter Option（.lco/.loc）和 document class（.cls）依赖。
        self.symbols['included_project_files'] = list()
        self.symbols['bibliographies'] = set()
        self.symbols['packages'] = set()
        self.symbols['packages_detailed'] = dict()
        self.symbols['blocks'] = list()
        # 数学区域（$..$ / \(..\) / $$..$$ / \[..\] / equation|align|... 环境，
        # 含定界符本身），供公式 hover 预览按 offset 查询。见
        # setzer/document/snippet_preview/math_region_finder.py。
        self.symbols['math_regions'] = list()
        # 以结构 block 的起始 offset 为键，保存不改变既有 block list 索引的
        # 章节编号/星号元数据。侧栏、折叠和导航仍可使用旧 block 形状。
        self.symbols['block_metadata'] = dict()

        self.last_edit = None

        # 解析防抖：连续输入期间不跑增量解析，停止输入 ~DEBOUNCE_MS 后再刷新。
        # 打字流畅性的主要瓶颈不是增量解析本身（它只算修改区），而是每次按键
        # 都 emit 'finished_parsing' 触发的下游连锁——尤其 sticky_scroll 的 O(n²)
        # 重算（见 sticky_scroll.py 注释）。防抖把「每键一次」降到「每停一次」。
        self._parse_timer = None
        # 防抖窗口内最早编辑起点（行/偏移最小），_flush 时以它为界重算其后整段。
        self._pending_first = None
        self._DEBOUNCE_MS = 200

        # 模块加载时一次性解析的正则对象，避免热路径里每次 finditer 都查表。
        self._other_symbols_regex = ServiceLocator.get_regex_object(_OTHER_SYMBOLS_REGEX_PATTERN)
        self._two_arg_import_regex = ServiceLocator.get_regex_object(_TWO_ARG_IMPORT_REGEX_PATTERN)
        self._project_dependencies_regex = ServiceLocator.get_regex_object(_PROJECT_DEPENDENCIES_REGEX_PATTERN)
        self._refs_regex = ServiceLocator.get_regex_object(_REF_COMMANDS_REGEX_PATTERN)
        self._block_symbols_regex = ServiceLocator.get_regex_object(_BLOCK_SYMBOLS_REGEX_PATTERN)
        self._section_command_regex = ServiceLocator.get_regex_object(_SECTION_COMMAND_REGEX_PATTERN)
        self._section_numbering_regex = ServiceLocator.get_regex_object(_SECTION_NUMBERING_REGEX_PATTERN)
        self._appendix_regex = ServiceLocator.get_regex_object(_APPENDIX_REGEX_PATTERN)
        self._document_class_regex = ServiceLocator.get_regex_object(_DOCUMENT_CLASS_REGEX_PATTERN)

        self.document.source_buffer.connect('insert-text', self.on_insert_text)
        self.document.source_buffer.connect('delete-range', self.on_text_deleted)

    def _is_loading_from_disk(self):
        '''程序化读盘（打开文件 / 会话恢复 / 懒加载）期间为 True。'''
        return getattr(self.document, '_loading_from_disk', False)

    #@timer
    def on_text_deleted(self, buffer, start_iter, end_iter):
        if self._is_loading_from_disk():
            return
        # 立即把位置固化为整数 offset：Gtk.TextIter 在 buffer 被后续编辑修改后
        # 即失效，跨信号持有 iter 会在之后读取时触发
        # "Invalid text buffer iterator" 警告并返回过期数值。
        self.last_edit = ('delete', start_iter.get_offset(), end_iter.get_offset())
        self._schedule_parsing(start_iter.get_line(), start_iter.get_offset())

    #@timer
    def on_insert_text(self, buffer, location_iter, text, text_length):
        if self._is_loading_from_disk():
            return
        self.last_edit = ('insert', location_iter.get_offset(), text, text_length)
        self._schedule_parsing(location_iter.get_line(), location_iter.get_offset())

    def stop(self):
        '''文档关闭时取消挂起的防抖定时器，避免对已销毁的 buffer 触发解析。'''
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
            self._parse_timer = None
        self._pending_first = None

    def _schedule_parsing(self, line_start, offset_start):
        '''防抖：记录窗口内最早编辑起点，重启动时器。连续输入（间隔 <
        _DEBOUNCE_MS）只保留最后一次定时器，停止输入后才真正解析一次。'''

        if self._pending_first is None or (line_start, offset_start) < self._pending_first:
            self._pending_first = (line_start, offset_start)
        if self._parse_timer is not None:
            GLib.source_remove(self._parse_timer)
        self._parse_timer = GLib.timeout_add(self._DEBOUNCE_MS, self._flush_parsing)

    def _flush_parsing(self):
        '''防抖到期：对当前 buffer 全文重算一次并统一 emit 一次
        'finished_parsing'。连续输入期间不发通知，停止输入后才跑一次全量
        解析——把「每键一次 O(全文档) 解析 + 下游 O(n²) 刷新」降到「每停一次」，
        这正是 GNOME Text Editor 等主流编辑器采用的策略。全量重算保证与
        initial_parse 完全一致的正确性，不依赖旧状态做增量合并（后者在多
        次编辑下坐标系易漂移出错）。'''

        self._parse_timer = None
        if self._pending_first is None:
            return
        self._pending_first = None

        buffer = self.document.source_buffer
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        self.initial_parse(text)

    def parse_for_blocks(self, text, line_start, offset_line_start, masked_text=None):
        # 被注释掉或写在 verbatim 里的标题不是结构：除环境边界（注释环境
        # 本身仍要可折叠）外，一律扫描等长的屏蔽文本，偏移保持不变。
        if masked_text is None:
            masked_text = self.mask_comments_and_verbatim(text)
        block_symbol_matches = {
            'begin_or_end': list(),
            'others': list(),
            'beamer_frames': list(),
            'secnumdepth': list(),
            'counter_changes': list(),
            'appendices': list(),
        }
        counter = line_start
        for match in self._block_symbols_regex.finditer(text):
            if match.group(1) != None:
                block_symbol_matches['begin_or_end'].append((match, counter, match.start() + offset_line_start))
            if match.group(0) == '\n':
                counter += 1

        # Standard regexes cannot select an arbitrary matching closing brace.
        # Locate just the command/opening brace, then consume its literal braced
        # title in a single balanced scan. Advancing to argument_end skips any
        # section-like command nested inside the title itself.
        title_ranges = list()
        search_offset = 0
        # 行号递增统计：原实现每个 section 命令都调 text.count('\n', 0, command_start)，
        # 每次 O(全文) 重扫，M 个节 → O(M·n) 二次复杂度（大文档/章节多时拖慢打开与
        # 每次防抖全文重算）。search_offset 只增不减，故各节 command_start 单调不减，
        # 改成逐段统计上一节到本节的换行增量，全程合计一次 O(n)。
        running_line = 0
        prev_command_start = 0
        while True:
            match = self._section_command_regex.search(masked_text, search_offset)
            if match is None:
                break
            title_start = match.end() - 1
            scanned_title = scan_balanced_braced_argument(masked_text, title_start)
            if scanned_title is None:
                # The document may be mid-edit with an unfinished outer title.
                # Its remaining text is ambiguous, so do not let a literal
                # section-like command inside it become a false structure node.
                break
            argument_end = scanned_title[1]
            # 标题取自原文，\verb 等被屏蔽的内容仍照常显示。
            title = text[title_start + 1:argument_end - 1]
            command_start = match.start()
            running_line += text.count('\n', prev_command_start, command_start)
            prev_command_start = command_start
            block_symbol_matches['others'].append((
                match.group(1),
                match.group(2) is not None,
                title,
                line_start + running_line,
                command_start + offset_line_start,
            ))
            title_ranges.append((command_start, argument_end))
            search_offset = argument_end

        # title_ranges 按 command_start 递增且互不重叠（search 只前移），
        # 可用二分在 O(log M) 内判断 offset 是否落在某个标题内，替代对每个
        # 编号匹配遍历全部 title_ranges 的 O(K×M) 二次查询。
        title_starts = [range_start for range_start, _ in title_ranges]
        title_ends = [range_end for _, range_end in title_ranges]

        def is_inside_section_title(offset):
            index = bisect.bisect_right(title_starts, offset) - 1
            return index >= 0 and offset < title_ends[index]

        for match in self._section_numbering_regex.finditer(masked_text):
            if is_inside_section_title(match.start()):
                continue
            operation = match.group(1)
            counter_name = match.group(2)
            value_text = match.group(3)
            if len(value_text.lstrip('-')) > 9:
                # 超长数字没有实际排版意义，也可能触发 int() 的安全位数限制。
                continue
            try:
                value = int(value_text)
            except ValueError:
                continue
            offset = match.start() + offset_line_start
            if counter_name == 'secnumdepth' and operation == 'setcounter':
                block_symbol_matches['secnumdepth'].append((offset, value))
            elif counter_name != 'secnumdepth':
                block_symbol_matches['counter_changes'].append((
                    offset,
                    counter_name,
                    value,
                    operation == 'addtocounter',
                ))
        document_class_match = self._document_class_regex.search(masked_text)
        document_class = document_class_match.group(1) if document_class_match else ''
        appendix_root = 'chapter' if document_class in _CHAPTER_DOCUMENT_CLASSES else 'section'
        for match in self._appendix_regex.finditer(masked_text):
            if is_inside_section_title(match.start()):
                continue
            block_symbol_matches['appendices'].append((
                match.start() + offset_line_start,
                appendix_root,
            ))
        # Frame titles are parsed separately from generic begin/end blocks so
        # their optional overlay/options syntax does not complicate the hot
        # block-symbol regex.  Keep absolute source offsets and line numbers
        # to match the tuple shape used by normal structure blocks.
        # 与章节命令相同：帧标题按 offset 递增，换行计数只向前扫描。此前
        # 每帧都 text.count('\n', 0, offset)，M 帧时为 O(M·n)。
        frame_running_line = 0
        previous_frame_offset = 0
        for frame in extract_beamer_frame_titles(masked_text):
            frame_running_line += text.count('\n', previous_frame_offset, frame.offset)
            previous_frame_offset = frame.offset
            block_symbol_matches['beamer_frames'].append((
                frame.offset + offset_line_start,
                line_start + frame_running_line,
                frame.title,
            ))
        return block_symbol_matches

    #@timer
    def parse_blocks(self):
        blocks = dict()

        add_preamble_folding = True
        end_document_offset = None
        end_document_line = None
        begin_document_offset = None
        begin_document_line = None
        blocks_list = list()
        for (match, line_number, offset) in self.block_symbol_matches['begin_or_end']:
            if line_number == 0:
                add_preamble_folding = False

            # group(2) 原本每轮调用 2-4 次（strip 比较 + dict key + append），
            # 缓存原始值与 strip 后值避免重复 C 边界调用和字符串操作。
            group2 = match.group(2)
            group2_stripped = group2.strip()
            if match.group(1) == 'begin':
                if group2_stripped == 'document':
                    begin_document_offset = offset
                    begin_document_line = line_number
                # setdefault 替代原 try/except KeyError 控制流：原实现依赖
                # 异常路径做 dict 初始化，每次新增 key 都付出异常构造开销。
                # setdefault 一次属性查找完成「取或建」语义。
                blocks.setdefault(group2, []).append([offset, None, line_number, None])
            else:
                if group2_stripped == 'document':
                    end_document_offset = offset
                    end_document_line = line_number
                # 原实现用 try/except KeyError + try/except IndexError 两层异常
                # 控制流。改用 dict.get（key 不存在返回 None）+ truthy 检查
                # （空列表为 falsy，自动覆盖「key 存在但列表已 pop 空」的分支）。
                blocks_begin = blocks.get(group2)
                if blocks_begin:
                    block_begin = blocks_begin.pop()
                    block_begin[1] = offset
                    block_begin[3] = line_number
                    block_begin.append(group2)
                    blocks_list.append(block_begin)

        # 将有标题的 Beamer frame 关联到它们已经配对的 begin/end block。
        # 无标题 frame 保持普通环境块，不出现在导航中；标题采用 `\\begin`
        # 的位置作为跳转目标，即使标题由环境内的 `\\frametitle` 给出也是如此。
        # 原实现每个标题扫描全部 blocks；帧较多时为 O(F·B)。frame 按 begin
        # offset 递增加入最小堆（宽度优先），堆顶过期后惰性删除，总复杂度
        # 降为 O((F+B) log B)，选择规则仍是包含标题的最窄 frame block。
        frame_blocks = sorted(
            (block for block in blocks_list if block[4] == 'frame'),
            key=lambda block: block[0])
        frame_block_index = 0
        frame_heap = []
        for frame_offset, _, frame_title in self.block_symbol_matches.get('beamer_frames', []):
            while (frame_block_index < len(frame_blocks)
                   and frame_blocks[frame_block_index][0] <= frame_offset):
                block = frame_blocks[frame_block_index]
                end_offset = block[1] if block[1] is not None else self.text_length
                heapq.heappush(
                    frame_heap,
                    (end_offset - block[0], end_offset, frame_block_index, block))
                frame_block_index += 1
            while frame_heap and frame_heap[0][1] < frame_offset:
                heapq.heappop(frame_heap)
            if frame_heap:
                frame_block = frame_heap[0][3]
                if len(frame_block) == 5:
                    frame_block.append(frame_title)
                else:
                    frame_block[5] = frame_title

        # levels 定义先于 relevant_following_blocks：用 len(levels) 派生
        # 列表容量，避免「7 个 list()」与 levels 条目数耦合。新增层级
        # （如 subsubparagraph）时只改 levels 一处即可。
        levels = {'part': 0, 'chapter': 1, 'section': 2, 'subsection': 3, 'subsubsection': 4, 'paragraph': 5, 'subparagraph': 6}
        relevant_following_blocks = [list() for _ in range(len(levels))]
        for command, starred, title, line_number, offset in reversed(self.block_symbol_matches['others']):
            if line_number == 0:
                add_preamble_folding = False

            level = levels[command]
            block = [offset, None, line_number, None]

            if len(relevant_following_blocks[level]) >= 1:
                # - 1 to go one line up
                block[1] = relevant_following_blocks[level][-1][0] - 1
                block[3] = relevant_following_blocks[level][-1][2] - 1
            else:
                if end_document_offset != None and block[0] < end_document_offset:
                    # - 1 to go one line up
                    block[1] = end_document_offset - 1
                    block[3] = end_document_line - 1
                else:
                    block[1] = self.text_length
                    block[3] = self.number_of_lines

            block.append(command)
            block.append(title)
            blocks_list.append(block)
            # range 上界用 len(levels) 替代硬编码 7：与 levels 字典长度
            # 绑定，未来新增层级无需同步修改此循环。
            for i in range(level, len(levels)):
                relevant_following_blocks[i].append(block)

        if add_preamble_folding and begin_document_offset and begin_document_line:
            blocks_list.append([0, begin_document_offset - 1, 0, begin_document_line - 1, 'preamble'])

        sectioning_commands = [
            SectioningCommand(
                offset=offset,
                command=command,
                starred=starred,
            )
            for command, starred, _, _, offset in self.block_symbol_matches['others']
        ]
        secnumdepth_changes = [
            SecnumDepthChange(offset=offset, value=value)
            for offset, value in self.block_symbol_matches.get('secnumdepth', [])
        ]
        appendix_starts = [
            AppendixStart(offset=offset, root_command=root_command)
            for offset, root_command in self.block_symbol_matches.get('appendices', [])
        ]
        counter_changes = [
            CounterChange(
                offset=offset,
                counter=counter,
                value=value,
                relative=relative,
            )
            for offset, counter, value, relative
            in self.block_symbol_matches.get('counter_changes', [])
        ]
        numbers = calculate_structure_numbers(
            sectioning_commands,
            secnumdepth_changes,
            appendix_starts=appendix_starts,
            counter_changes=counter_changes,
        )
        self.symbols['block_metadata'] = {
            command.offset: {
                'number': numbers[command.offset],
                'starred': command.starred,
            }
            for command in sectioning_commands
        }
        self.symbols['blocks'] = sorted(blocks_list, key=lambda block: block[0])

    #@timer
    def parse_symbols(self):
        labels = set()
        labels_with_offset = list()
        todos = set()
        todos_with_offset = list()
        included_latex_files = list()
        bibliographies = set()
        bibitems = set()
        packages = set()
        packages_detailed = dict()
        # 缓存 group() 结果：match.group(N) 每次调用都经 C 边界查正则 capture group，
        # 原实现在 if/elif 链中对 group(1) 调用 5+ 次、对 group(2).strip() 调用 2-3 次。
        # 该函数在每次按键（on_insert_text/on_text_deleted 末尾）都执行，对大文档
        # （数百 other_symbols）累计开销可观。缓存到局部变量后每项仅查一次。
        for match in self.other_symbols:
            offset = match[1]
            match = match[0]
            group1 = match.group(1)
            if group1 == 'label':
                label = match.group(2).strip()
                labels.add(label)
                labels_with_offset.append([label, offset])
            elif group1 == 'include' or group1 == 'input' or group1 == 'subfile':
                filename = match.group(2).strip()
                if not filename.endswith('.tex'):
                    filename += '.tex'
                included_latex_files.append((filename, offset))
            elif group1 == 'bibliography':
                bibfiles = match.group(2).strip().split(',')
                for entry in bibfiles:
                    bibliographies.add(entry.strip() + '.bib')
            elif group1 == 'addbibresource':
                bibfiles = match.group(2).strip().split(',')
                for entry in bibfiles:
                    bibliographies.add(entry.strip())
            elif group1 == 'todo':
                todo = match.group(2).strip()
                todos.add(todo)
                todos_with_offset.append([todo, offset])
            elif match.group(3) == 'usepackage':
                package_name = match.group(4).strip()
                packages.add(package_name)
                if package_name not in packages_detailed:
                    packages_detailed[package_name] = []
                packages_detailed[package_name].append([offset, match])
            elif match.group(5) == 'bibitem':
                bibitems.add(match.group(6).strip())

        # 两参数导入：目录 + 文件名必须拼成一个路径，否则多文件工程的
        # 保存范围 / 引用数据库 / 侧栏依赖都会指错文件。
        for match, offset in self.two_arg_import_matches:
            filename = ParserLaTeX._join_two_arg_import(
                match.group(2).strip(), match.group(3).strip())
            if filename is not None:
                included_latex_files.append((filename, offset))
        included_latex_files.sort(key=lambda item: item[1])

        # #366: 将 KOMA 的 \\LoadLetterOption 与自定义 \\documentclass 记录为
        # 项目配置依赖。DataProvider 会以主文档目录解析这些相对路径，并仅把
        # 本地可访问的文件加入项目侧栏。
        included_project_files = list()
        for match, offset in self.project_dependency_matches:
            command = match.group(1)
            filename = match.group(2).strip()
            if command == 'LoadLetterOption':
                if not filename.endswith(('.lco', '.loc')):
                    filename += '.lco'
            elif command == 'documentclass' and not filename.endswith('.cls'):
                filename += '.cls'
            included_project_files.append((filename, offset))

        self.symbols['labels'] = labels
        self.symbols['labels_with_offset'] = labels_with_offset
        self.symbols['included_latex_files'] = included_latex_files
        self.symbols['included_project_files'] = included_project_files
        self.symbols['todos'] = todos
        self.symbols['todos_with_offset'] = todos_with_offset
        self.symbols['bibliographies'] = bibliographies
        self.symbols['bibitems'] = bibitems
        self.symbols['packages'] = packages
        self.symbols['packages_detailed'] = packages_detailed

    def _parse_refs(self, text):
        r'''提取 \ref 族的引用目标，返回 (键, 引用命令 offset) 列表。

        逗号分隔的多引用（cleveref）按 key 拆开；位于注释中（同一行前方
        存在未转义的 %）的引用不计入——被注释掉的 \ref 不应让仍存活的
        label 误报「未使用」。同一目标被多次引用时保留多条（次数即使用
        频度，后续功能可用）。
        '''
        refs = list()
        for match in self._refs_regex.finditer(text):
            offset = match.start()
            if self._is_in_comment(text, offset):
                continue
            for key in match.group(2).split(','):
                key = key.strip()
                if key:
                    refs.append((key, offset))
        return refs

    @staticmethod
    def _is_in_comment(text, pos):
        r'''pos 前方（同一行）是否存在未转义的 %。

        \% 是字面百分号；\\% 是换行命令 \\ 后接真正的注释，因此按 % 前连续
        反斜杠数的奇偶判定：偶数个反斜杠成对转义，% 未被转义。
        '''
        line_start = text.rfind('\n', 0, pos) + 1
        search_start = line_start
        while True:
            percent = text.find('%', search_start, pos)
            if percent == -1:
                return False
            backslashes = 0
            cursor = percent - 1
            while cursor >= line_start and text[cursor] == '\\':
                backslashes += 1
                cursor -= 1
            if backslashes % 2 == 0:
                return True
            search_start = percent + 1

    @staticmethod
    def _join_two_arg_import(directory, filename):
        r'''把 \subimport{目录}{文件} 组合成带 .tex 的相对路径。'''
        if not filename:
            return None
        if directory:
            combined = directory.rstrip('/') + '/' + filename.lstrip('/')
        else:
            combined = filename
        if not combined.endswith('.tex'):
            combined += '.tex'
        return combined

    @staticmethod
    def mask_comments_and_verbatim(text):
        r'''把注释、\verb 与 verbatim 类环境体替换成空格（长度与换行不变）。

        label/include 提取、LaTeXDB 的 \ref/\cite 数据库与项目依赖扫描共用
        这一入口：被注释掉的 \label 不该进入补全，verbatim/lstlisting 里的
        示例命令也不该制造「缺失文件」诊断。返回值与原文等长，offset 因此
        仍然有效。
        '''
        if not text:
            return ''

        spans = list()
        length = len(text)
        position = 0
        while True:
            match = _MASK_TOKEN_REGEX.search(text, position)
            if match is None:
                break
            start = match.start()

            if match.group() == '%':
                end = text.find('\n', start)
                if end == -1:
                    end = length
                spans.append((start, end))
                position = end
                continue

            verbatim = _MASK_VERBATIM_ENV_REGEX.match(text, start)
            if verbatim is not None:
                end_marker = '\\end{' + verbatim.group(1) + '}'
                end = text.find(end_marker, verbatim.end())
                end = length if end == -1 else end + len(end_marker)
                spans.append((start, end))
                position = end
                continue

            verb = _MASK_VERB_REGEX.match(text, start)
            if verb is not None:
                delimiter_index = verb.end()
                if delimiter_index < length and text[delimiter_index] not in ' \n':
                    delimiter = text[delimiter_index]
                    closing = text.find(delimiter, delimiter_index + 1)
                    line_end = text.find('\n', delimiter_index)
                    if closing != -1 and (line_end == -1 or closing < line_end):
                        spans.append((delimiter_index, closing + 1))
                        position = closing + 1
                        continue

            # 反斜杠后的字符可能被转义（\% 是字面百分号）：成对跳过，
            # 避免把转义百分号误判成注释起点。
            position = start + 2

        if not spans:
            return text

        characters = list(text)
        for start, end in spans:
            for index in range(start, end):
                if characters[index] != '\n':
                    characters[index] = ' '
        return ''.join(characters)

    @staticmethod
    def extract_include_dependencies(text):
        '''只抽 include/input/subfile、bibliography 与两参数导入。

        给自动构建决定"哪些已打开的脏依赖需要先存盘"用：结果口径与
        parse_symbols 一致（文件名补 .tex、多参数拼接、注释内命令忽略），
        但不构建 blocks/labels/math，也不发 finished_parsing——自动构建
        在 PhiTeX live 下每 150ms 一轮，每轮跑完整 initial_parse 会把
        主线程和下游 UI 全部拖住。
        '''
        dependencies = {'included_latex_files': list(), 'bibliographies': set()}
        if not text:
            return dependencies
        included = dependencies['included_latex_files']
        bibliographies = dependencies['bibliographies']
        # 典型文档没有字面环境/\verb，此时直接扫原文（比整篇 mask 快一个
        # 数量级）；命中这些关键字时才走等长屏蔽，避免把示例里的 \input
        # 误当成真依赖。
        scan_text = text
        if ('\\verb' in text or 'verbatim' in text
                or 'lstlisting' in text or 'minted' in text
                or '\\begin{comment}' in text
                or '\\begin{alltt}' in text):
            scan_text = ParserLaTeX.mask_comments_and_verbatim(text)
        for match in _SOURCE_DEPENDENCY_REGEX.finditer(scan_text):
            if ParserLaTeX._is_in_comment(scan_text, match.start()):
                continue
            command = match.group(1)
            if command is not None:
                filename = match.group(2).strip()
                if filename:
                    if not filename.endswith('.tex'):
                        filename += '.tex'
                    included.append((filename, match.start()))
                continue
            entries = match.group(4) or ''
            for entry in entries.split(','):
                entry = entry.strip()
                if not entry:
                    continue
                if match.group(3) == 'bibliography':
                    bibliographies.add(entry + '.bib')
                else:
                    bibliographies.add(entry)
        for match in _SOURCE_TWO_ARG_IMPORTS.finditer(scan_text):
            if ParserLaTeX._is_in_comment(scan_text, match.start()):
                continue
            filename = ParserLaTeX._join_two_arg_import(
                match.group(2).strip(), match.group(3).strip())
            if filename is not None:
                included.append((filename, match.start()))
        included.sort(key=lambda item: item[1])
        return dependencies

    @staticmethod
    def extract_source_symbols(text):
        r'''从源码提取 label/bibitem/reference/include/bibliography。

        与 parse_symbols 共用同一组正则，并先做注释 / 字面环境屏蔽。供
        LaTeXDB（已打开文档按缓冲区、未打开文件按磁盘）与项目依赖扫描复用，
        避免三处各写一份、行为逐渐分叉。
        '''
        masked = ParserLaTeX.mask_comments_and_verbatim(text)
        symbols = {
            'labels': set(),
            'bibitems': set(),
            'references': set(),
            'includes': list(),
            'bibliographies': set(),
        }
        for match in _SOURCE_SYMBOLS_REGEX.finditer(masked):
            group1 = match.group(1)
            if group1 == 'label':
                label = match.group(2).strip()
                if label:
                    symbols['labels'].add(label)
            elif group1 == 'include' or group1 == 'input' or group1 == 'subfile':
                filename = match.group(2).strip()
                if filename:
                    if not filename.endswith('.tex'):
                        filename += '.tex'
                    symbols['includes'].append(filename)
            elif group1 == 'bibliography':
                for entry in match.group(2).split(','):
                    entry = entry.strip()
                    if entry:
                        symbols['bibliographies'].add(entry + '.bib')
            elif group1 == 'addbibresource':
                for entry in match.group(2).split(','):
                    entry = entry.strip()
                    if entry:
                        symbols['bibliographies'].add(entry)
            elif match.group(5) == 'bibitem':
                key = match.group(6).strip()
                if key:
                    symbols['bibitems'].add(key)

        for match in _SOURCE_TWO_ARG_IMPORTS.finditer(masked):
            filename = ParserLaTeX._join_two_arg_import(
                match.group(2).strip(), match.group(3).strip())
            if filename is not None:
                symbols['includes'].append(filename)

        for match in _SOURCE_REFS.finditer(masked):
            for entry in match.group(2).split(','):
                entry = entry.strip()
                if entry:
                    symbols['references'].add(entry)
        return symbols

    def initial_parse(self, text):
        '''文档初次加载（set_text）后一次性全量解析。

        文档通过 Gtk.TextBuffer.set_text() 加载时不会逐段发射 insert-text 信号，
        而 on_insert_text/on_text_deleted 是 blocks/符号的唯一增量解析入口，导致
        打开后、首次编辑前 symbols['blocks'] 始终为空。这会让 sticky scroll、文档
        结构侧边栏、代码折叠在"刚打开还没改过字"的文档上完全不显示内容。

        此方法对全文跑一次完整解析路径（与编辑触发的增量解析一致），并触发
        finished_parsing，使所有依赖 symbols 的功能在文档打开后即可用。
        幂等：重复调用只会基于当前文本重新计算，不会重复叠加。
        '''
        # 注释与 verbatim 内的 \section/\label/\input 不是真命令：结构与符号
        # 提取只看屏蔽后的等长文本，match 偏移保持不变。
        masked_text = self.mask_comments_and_verbatim(text)
        self.block_symbol_matches = self.parse_for_blocks(text, 0, 0, masked_text)
        # 当前解析流程在防抖后对全文重算；同时重建普通符号与项目配置依赖的
        # 匹配列表，保证初次打开与后续编辑具有一致的解析结果。
        self.other_symbols = [(match, match.start()) for match in self._other_symbols_regex.finditer(masked_text)]
        self.two_arg_import_matches = [
            (match, match.start()) for match in self._two_arg_import_regex.finditer(masked_text)
        ]
        self.project_dependency_matches = [
            (match, match.start()) for match in self._project_dependencies_regex.finditer(masked_text)
        ]
        self.text_length = len(text)
        self.number_of_lines = text.count('\n') + 1
        self.symbols['math_regions'] = find_math_regions(text)
        self.parse_blocks()
        self.parse_symbols()
        self.symbols['refs_with_offset'] = self._parse_refs(masked_text)
        self.add_change_code('finished_parsing')


