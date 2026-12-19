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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''用户数据进 markup 类 API 前必须转义（docs/dev/gtk-pitfalls.md §4.8）。

libadwaita 里**解析** Pango markup 的只有四处：

- ``Adw.ActionRow`` / 所有 ``Adw.PreferencesRow`` 的 title/subtitle；
- ``Adw.PreferencesGroup`` 的 title/description；
- ``Adw.StatusPage`` 的 description（title 反而是纯文本）；
- ``Adw.Toast`` 的 title。

``Adw.WindowTitle``、``Adw.SidebarItem``、``Adw.Dialog`` 标题、``Gtk.Window``
标题、``Gtk.Label.set_text``、tooltip 都是纯文本，不在此列。解析失败不抛异常：
GTK 打一条 ``Failed to set text … from markup`` WARNING，整段文本被丢弃——行
变空、toast 变空，界面看起来像「数据没加载」。

本用例两段：源码/纯函数断言（不需要 GTK），以及有显示时才跑的真实
Adw.ActionRow 往返（锁住「libadwaita 确实按 markup 解析」这个前提本身）。
'''

import os
from pathlib import Path
import unittest

from setzer.widgets.search_highlight import escape_markup


REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))


def source(relative_path):
    return REPO.joinpath(relative_path).read_text(encoding='utf-8')


# (文件, 必须出现的转义调用)：内容来自用户输入 / 磁盘 / 编译器，进 markup 前要转义。
ESCAPED_CALL_SITES = (
    ('setzer/dialogs/insert_snippet/insert_snippet.py',
     'row.set_title(escape_markup(snippet.name))'),
    ('setzer/dialogs/insert_snippet/insert_snippet.py',
     'row.set_subtitle(escape_markup('),
    ('setzer/dialogs/preferences/pages/page_snippets.py',
     'row.set_title(escape_markup(snippet.name))'),
    ('setzer/dialogs/preferences/pages/page_snippets.py',
     'row.set_subtitle(escape_markup('),
    ('setzer/workspace/welcome_screen/welcome_screen_viewgtk.py',
     'row.set_title(escape_markup(os.path.basename(filename)))'),
    ('setzer/workspace/welcome_screen/welcome_screen_viewgtk.py',
     'row.set_subtitle(escape_markup(os.path.dirname(filename)))'),
    ('setzer/workspace/welcome_screen/welcome_screen.py',
     'row.set_subtitle(escape_markup(os.path.dirname(filename)))'),
    ('setzer/workspace/sidebar/document_structure_page/structure_viewgtk.py',
     'row.set_title(escape_markup(text))'),
    ('setzer/workspace/sidebar/git/git_section_viewgtk.py',
     'row.set_title(escape_markup(os.path.basename(display_path)))'),
    ('setzer/workspace/sidebar/git/git_section_viewgtk.py',
     'row.set_subtitle(escape_markup(subtitle or status_label))'),
    ('setzer/workspace/sidebar/git/git_section_viewgtk.py',
     'row.set_subtitle(escape_markup(\n'),
    ('setzer/dialogs/bibliography_manager/bibliography_manager.py',
     'row.set_title(escape_markup(title))'),
    ('setzer/dialogs/bibliography_manager/bibliography_manager.py',
     'row.set_subtitle(escape_markup(byline))'),
    ('setzer/dialogs/bibliography_manager/bibliography_manager.py',
     'row.set_title(escape_markup(entry.key))'),
    ('setzer/dialogs/bibliography_manager/bibliography_manager.py',
     "row.set_subtitle(escape_markup(entry.get('title') or entry.entry_type))"),
    ('setzer/dialogs/preamble_assistant.py',
     'row.set_title(escape_markup(suggestion.insertion))'),
    ('setzer/dialogs/insert_image/insert_image_viewgtk.py',
     'set_subtitle(escape_markup(os.path.basename(file_path)))'),
    ('setzer/dialogs/document_wizard/pages/page_letter_settings.py',
     'set_subtitle(escape_markup(os.path.basename(logo_path)))'),
    ('setzer/dialogs/spellchecking_words/spellchecking_words.py',
     'row.set_title(escape_markup(word))'),
    ('setzer/dialogs/spellchecking_words/spellchecking_words_viewgtk.py',
     'escape_markup(message) if message else'),
    ('setzer/dialogs/preferences/pages/page_snippets.py',
     'escape_markup(message) if message else'),
    ('setzer/command_palette/dialog.py',
     'row.set_title(escape_markup(page.title))'),
    ('setzer/document/search/search_history_popup.py',
     "row.set_title(escape_markup(text.replace('\\n', ' ')))"),
)

# toast 的统一出口：文案里带文件名 / git 输出 / 编译器输出，同样要转义。
ESCAPED_TOAST_SITES = (
    'setzer/helpers/toast.py',
    'setzer/workspace/workspace.py',
    'setzer/workspace/actions/actions.py',
    'setzer/workspace/auto_build/auto_build.py',
    'setzer/workspace/build_log/build_log_controller.py',
    'setzer/workspace/headerbar/headerbar.py',
    'setzer/workspace/sidebar/git/git_section.py',
    'setzer/workspace/sidebar/ai_page/ai_page.py',
    'setzer/example_project/opener.py',
    'setzer/dialogs/building_failed/building_failed.py',
    'setzer/dialogs/preferences/pages/page_build_system.py',
    'setzer/dialogs/preferences/pages/page_appearance.py',
)


class EscapeMarkupTest(unittest.TestCase):

    def test_latex_alignment_ampersand_is_neutralised(self):
        # 崩溃日志里被 markup 解析拒绝的那一行：matrix* 环境的 & 列分隔。
        escaped = escape_markup(r'\begin{matrix*}[l] $1 & \;\text{$2}\;')
        self.assertNotIn('&', escaped.replace('&amp;', ''))
        self.assertIn('&amp;', escaped)

    def test_angle_brackets_are_neutralised(self):
        self.assertEqual(escape_markup('a < b > c'), 'a &lt; b &gt; c')

    def test_every_row_site_escapes(self):
        for path, snippet in ESCAPED_CALL_SITES:
            with self.subTest(path=path, snippet=snippet):
                text = source(path)
                self.assertIn('escape_markup', text,
                              '%s 未导入 escape_markup' % path)
                self.assertIn(snippet, text)

    def test_toast_funnels_escape(self):
        for path in ESCAPED_TOAST_SITES:
            with self.subTest(path=path):
                text = source(path)
                self.assertIn('escape_markup', text)
                self.assertIn('Adw.Toast', text)

    def test_snippet_rows_have_no_unescaped_setters(self):
        for path in ('setzer/dialogs/insert_snippet/insert_snippet.py',
                     'setzer/dialogs/preferences/pages/page_snippets.py'):
            text = source(path)
            with self.subTest(path=path):
                self.assertNotIn('row.set_title(snippet.name)', text)
                self.assertNotIn("row.set_subtitle('  ·  '.join(parts))", text)

    def test_structure_filter_compares_raw_title(self):
        # get_title() 返回转义后的 markup 串（"A &amp; B"）：过滤拿它比对，
        # 标题里带 & / < / > 的章节永远搜不到，搜 "amp" 反而误命中。
        text = source('setzer/workspace/sidebar/document_structure_page/structure_widget.py')
        start = text.index('def filter_rows')
        block = text[start:text.index('def _highlight_row', start)]
        code = '\n'.join(line for line in block.splitlines()
                         if not line.lstrip().startswith('#'))
        self.assertIn("getattr(child, '_title_text', None)", code)
        self.assertIn('title_lower = title_text.lower()', code)
        self.assertNotIn("(child.get_title() or '').lower()", code)


GTK_AVAILABLE = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, Gtk
    Gtk.init()
    # GTK ≥4.14 起 Gtk.init() / init_check() 无显示也能成功，但随后实例化
    # widget 会在 GTK 内部段错误（CI headless 实测），必须查是否真有显示。
    GTK_AVAILABLE = Gdk.Display.get_default() is not None
except Exception:
    GTK_AVAILABLE = False


@unittest.skipUnless(GTK_AVAILABLE, 'GTK display not available')
class ActionRowMarkupRoundTripTest(unittest.TestCase):
    '''真实控件往返：转义后的文本必须原样落在 label 上（不被 markup 吞掉）。'''

    @staticmethod
    def _label_texts(widget):
        texts = []

        def walk(node):
            if isinstance(node, Gtk.Label):
                texts.append(node.get_text())
            child = node.get_first_child()
            while child is not None:
                walk(child)
                child = child.get_next_sibling()

        walk(widget)
        return texts

    def test_escaped_latex_survives_markup_parsing(self):
        body = r'\left\{ \begin{matrix*}[l] $1 & \;\text{$2}\; \end{matrix*} \right.'
        raw = 'dafds  ·  Ctrl+Alt+D  ·  ' + body
        row = Adw.ActionRow()
        row.set_title(escape_markup('name <&> test'))
        row.set_subtitle(escape_markup(raw))
        texts = self._label_texts(row)
        self.assertIn(raw, texts)
        self.assertIn('name <&> test', texts)


if __name__ == '__main__':
    unittest.main()
