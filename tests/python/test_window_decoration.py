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

'''窗口外框装饰（libadwaita window.csd 的投影 / 圆角 / 描边）的回归约束。

背景（docs/dev/gtk-pitfalls.md 第 10 节）：GTK4 Win32 后端和 Linux 一样会渲染
window.csd 的 box-shadow / outline / border-radius，并按 box-shadow 的范围给
CSD surface 让出透明边距；Windows 上不需要任何 DWM 调用。唯一会破坏它的是
style_gtk.css 里清分隔线的「核弹规则」——一旦选择器里带上裸 window，窗口的
阴影、圆角和描边就全被清零。

全部为源码断言，不构造 GTK 控件，可在 headless 直接跑。
'''

import os
from pathlib import Path
import unittest


REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))


def source(*parts):
    return REPO.joinpath(*parts).read_text(encoding='utf-8')


def css_blocks(text):
    '''把 CSS 拆成 depth-0 的 (选择器列表, 声明串)；@media 等嵌套块跳过。'''
    out = []
    depth = 0
    head = []
    body = []
    for ch in text:
        if ch == '{':
            depth += 1
            if depth == 1:
                body = []
        elif ch == '}':
            depth -= 1
            if depth == 0:
                out.append((''.join(head).strip(), ''.join(body)))
                head = []
            elif depth < 0:
                depth = 0
        elif depth == 0:
            head.append(ch)
        else:
            body.append(ch)
    return out


def strip_comments(css):
    out = []
    i = 0
    while i < len(css):
        start = css.find('/*', i)
        if start < 0:
            out.append(css[i:])
            break
        out.append(css[i:start])
        end = css.find('*/', start + 2)
        if end < 0:
            break
        i = end + 2
    return ''.join(out)


def selectors(sel):
    return [s.strip() for s in sel.split(',') if s.strip()]


class WindowDecorationCss(unittest.TestCase):

    def setUp(self):
        self.blocks = css_blocks(strip_comments(source('data', 'resources', 'style_gtk.css')))

    def test_no_rule_clears_decoration_on_bare_window(self):
        '''任何以裸 window 为选择器的规则都不许清 box-shadow / outline / border-radius。

        这三项正是 libadwaita window.csd 画阴影、描边与 15px 圆角用的属性；
        清掉之后 Windows 上只剩一块光板，只能靠 DWM 另画一套对不上的外观。
        '''
        offenders = []
        for sel, body in self.blocks:
            if 'window' not in selectors(sel):
                continue
            for prop in ('box-shadow', 'outline', 'border-radius'):
                if prop in body:
                    offenders.append((sel, prop))
        self.assertEqual(offenders, [])

    def test_bare_window_rule_only_defines_tokens(self):
        '''裸 window 规则还存在（间距 / 不透明度令牌），但只允许声明自定义属性。'''
        found = [(sel, body) for sel, body in self.blocks if 'window' in selectors(sel)]
        self.assertTrue(found)
        for sel, body in found:
            for decl in body.split(';'):
                decl = decl.strip()
                if decl:
                    self.assertTrue(decl.startswith('--'),
                                    'window 规则只能声明 CSS 变量: %r' % decl)

    def test_separator_rule_still_covers_headerbar_and_toolbarview(self):
        '''清分隔线的核弹规则保留 headerbar / toolbarview 各层，且不含裸 window。'''
        target = None
        for sel, body in self.blocks:
            if 'toolbarview > * > * > *' in selectors(sel):
                target = (sel, body)
        self.assertIsNotNone(target)
        sel, body = target
        sels = selectors(sel)
        self.assertIn('window > headerbar', sels)
        self.assertIn('headerbar', sels)
        self.assertIn('toolbarview', sels)
        self.assertNotIn('window', sels)
        self.assertIn('box-shadow: none', body)
        self.assertIn('outline: none', body)


class SaveWindowStateGeometry(unittest.TestCase):

    def _block(self):
        entry = source('setzer.in')
        start = entry.index('def save_window_state(')
        end = entry.index('def on_window_close(', start)
        return '\n'.join(
            line for line in entry[start:end].splitlines()
            if not line.lstrip().startswith('#'))

    def test_saves_widget_size_not_surface_size(self):
        '''存窗口自身宽高（与 set_default_size 互逆），不存含 CSD 阴影边距的 surface。

        surface.get_width() 含 window.csd 投影边距（1× 时四周各 25px），再交给
        set_default_size 恢复会让窗口每次启动长大一圈。
        '''
        block = self._block()
        self.assertNotIn('surface.get_width', block)
        self.assertNotIn('surface.get_height', block)
        self.assertIn('main_window.get_width()', block)
        self.assertIn('main_window.get_height()', block)

    def test_still_persists_maximized_flag(self):
        self.assertIn("set_value('window_state', 'is_maximized'",
                      self._block())


if __name__ == '__main__':
    unittest.main()