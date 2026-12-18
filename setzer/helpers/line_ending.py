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

'''换行符判定：多数表决，而不是"见着 CRLF 就算 CRLF 文件"。

刻意不 import gi，可直接单测。文档加载、保存还原、崩溃恢复、项目搜索替换、
bib 字段渲染五处共用这一条规则，任何一处自成一套都会让用户看到互相矛盾的
判定结果。

判定用**计数**而非存在性：一个 2002 行 LF + 1 行 CRLF 的文件按存在性会被判成
CRLF，保存时整篇改写成 CRLF，在 git 管理的工程里造成 2003 行 diff 与全篇
blame 漂移——而这只是文件里偶然混进的一行 Windows 换行。多数表决把影响面
压到那一行，并把"平票取 LF"作为固定次序（LF 是新建文档的默认，也是最不会
让 LaTeX 工具链抱怨的目标）。
'''

import re
from collections import namedtuple


class LineEndingCounts(namedtuple('LineEndingCounts', ('crlf', 'cr', 'lf'))):
    '''一个文件里三类终止符的计数，附带"是否混合"的判定。'''

    def total(self):
        return self.crlf + self.cr + self.lf

    @property
    def minority_count(self):
        return self.total() - max(self.crlf, self.cr, self.lf)

    @property
    def is_mixed(self):
        # 无阈值：1/2003 与 980/1970 都是混合，差别由 UI 报出的数字表达。
        return self.minority_count > 0


# 交替式的顺序决定匹配优先级：\r\n 必须在 \r 与 \n 之前，否则会被拆成两个。
_TERMINATORS = re.compile(r'\r\n|\r|\n')


VALID_LINE_ENDINGS = ('\n', '\r\n', '\r')


def normalize_line_ending(value, fallback='\n'):
    '''把任意来源的换行符取值收敛到三种合法值之一。

    ``Document.line_ending`` 会经由会话恢复 / 对话框 / 恢复副本几条路径写入，
    传进来一个非法值不该让保存整条链路抛异常。
    '''
    return value if value in VALID_LINE_ENDINGS else fallback


def count_line_endings(data):
    '''数出三类终止符各有多少：``crlf`` / 裸 ``cr`` / 裸 ``lf``。

    ``data`` 可以是 bytes 或 str，但 bytes 只适用于 ASCII 兼容编码；
    UTF-16/32 必须先解码再传 str，否则多字节编码中的 0D/0A 会被拆散误计。
    CRLF 成对计数，剩下的 \\r 与 \\n 才是各自单独的终止符。
    '''
    if isinstance(data, bytes):
        crlf, cr_total, lf_total = (data.count(b'\r\n'), data.count(b'\r'),
                                    data.count(b'\n'))
    else:
        crlf, cr_total, lf_total = (data.count('\r\n'), data.count('\r'),
                                    data.count('\n'))
    return LineEndingCounts(crlf=crlf, cr=cr_total - crlf, lf=lf_total - crlf)


def dominant_line_ending(data):
    '''返回该文件应使用的换行符：出现次数最多者，平票 LF > CRLF > CR。

    没有任何终止符（空文件、单行无换行）返回 LF。
    '''
    counts = data if isinstance(data, LineEndingCounts) else count_line_endings(data)
    if counts.total() == 0:
        return '\n'
    best = max(counts.crlf, counts.cr, counts.lf)
    # LF 优先：真正 Windows  authored 的文件 crlf >> lf，平票几乎只出现在
    # 混合文件里，此时 LF 是更安全的统一目标（不会给半篇文件添字节）。
    if counts.lf == best:
        return '\n'
    if counts.crlf == best:
        return '\r\n'
    return '\r'


def mismatched_terminators(text, ending):
    '''列出 ``text`` 里与 ``ending`` 不一致的终止符区间 ``[(start, end), ...]``。

    偏移按 ``text`` 计，供缓冲区就地替换使用：只动终止符本身，不整篇重写，
    书签 / 折叠 / 批注这些观察者才能继续跟着增量编辑平移。
    '''
    return [(match.start(), match.end())
            for match in _TERMINATORS.finditer(text) if match.group() != ending]


def convert_line_endings(text, ending):
    '''把所有终止符统一成 ``ending``，一趟完成且不会叠出 ``\\r\\r\\n``。'''
    if ending not in ('\n', '\r\n', '\r'):
        raise ValueError('unknown line ending: {ending!r}'.format(ending=ending))
    if ending == '\n' and '\r' not in text:
        # LF 文件（Linux 常态）本来就符合目标格式：免掉整篇正则替换。
        # 自动构建每 150ms 一轮都会走保存，大文档上这趟扫描省下来很划算。
        return text
    return _TERMINATORS.sub(ending, text)
