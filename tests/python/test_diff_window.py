#!/usr/bin/env python3
# coding: utf-8
#
# Git 侧栏并排 diff 窗口：行号映射 + 外观/窗口接线的守护。
#
# 纯函数（align_lines / line_numbers / inline_diff_spans）用 ast 抽出来在
# 隔离命名空间 exec，不 import 模块本体——模块顶层 `import gi`，headless CI
# 下不允许。
# 窗口接线（Adw.Window、自动换行、卡片、标准关闭按钮）用源码断言，
# 与 test_git_pdf_diff_wiring 的写法一致。

import ast
import difflib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIFF_DIALOG = 'setzer/workspace/sidebar/git/diff_dialog.py'
GIT_SECTION = 'setzer/workspace/sidebar/git/git_section.py'


def load_functions(relative_path, names):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    namespace = {'difflib': difflib}
    found = {}
    for node in tree.body:
        # 纯函数引用的模块级常量（如 MAX_INLINE_DIFF_CHARS / _DIFF_COLORS）
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    try:
                        namespace[target.id] = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError):
                        pass
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(source), 'exec'), namespace)
            found[node.name] = namespace[node.name]
    missing = set(names) - set(found)
    if missing:
        raise AssertionError('missing functions: {}'.format(sorted(missing)))
    return found


_FUNCTIONS = load_functions(
    DIFF_DIALOG,
    ['align_lines', 'line_numbers', 'shared_gutter_digits',
     'row_padding', 'inline_diff_spans'])
align_lines = _FUNCTIONS['align_lines']
line_numbers = _FUNCTIONS['line_numbers']
shared_gutter_digits = _FUNCTIONS['shared_gutter_digits']
row_padding = _FUNCTIONS['row_padding']
inline_diff_spans = _FUNCTIONS['inline_diff_spans']


class AlignLinesTest(unittest.TestCase):

    def test_aligns_equal_change_delete_insert(self):
        rows = align_lines('a\nb\nc\nd', 'a\nB\nc\nd\ne')
        kinds = [kind for _, _, kind in rows]
        self.assertEqual(kinds[:2], ['equal', 'change'])
        self.assertIn('insert', kinds)
        # 两栏行数恒等，且同一行在两栏里指同一对齐行。
        self.assertTrue(all(len(row) == 3 for row in rows))
        self.assertEqual(rows[1], ('b', 'B', 'change'))
        self.assertEqual(rows[-1], (None, 'e', 'insert'))

    def test_missing_side_is_none(self):
        rows = align_lines('only-old', '')
        self.assertEqual(rows, [('only-old', None, 'delete')])


class LineNumbersTest(unittest.TestCase):

    def test_real_file_line_numbers_skip_missing_side(self):
        rows = align_lines('a\nb\nc', 'a\nc')
        # 旧侧三行齐全；新侧删掉了一行，缺失处留空但行号不跳号。
        self.assertEqual(line_numbers(rows, 'old'), [1, 2, 3])
        self.assertEqual(line_numbers(rows, 'new'), [1, None, 2])

    def test_insert_side_numbering(self):
        rows = align_lines('a\nc', 'a\nb\nc')
        self.assertEqual(line_numbers(rows, 'old'), [1, None, 2])
        self.assertEqual(line_numbers(rows, 'new'), [1, 2, 3])

    def test_both_sides_have_same_length(self):
        rows = align_lines('a\nb\nc\nd\ne', 'a\nx\ne\nf')
        self.assertEqual(len(line_numbers(rows, 'old')),
                         len(line_numbers(rows, 'new')))


class SharedGutterDigitsTest(unittest.TestCase):

    def test_takes_widest_digits_of_both_sides(self):
        '''旧侧 3 行、新侧 12 行时两栏都按 2 位留行号列，正文左缘等宽。'''
        rows = align_lines('a\nb\nc', 'a\nb\nc\nd\ne\nf\ng\nh\ni\nj\nk\nl')
        self.assertEqual(shared_gutter_digits(rows), 2)

    def test_uses_per_side_line_counts_not_alignment_rows(self):
        rows = align_lines('a\nb', 'x\ny\nz')
        self.assertEqual(shared_gutter_digits(rows), 1)
        self.assertEqual(shared_gutter_digits(align_lines('', '')), 1)


class RowPaddingTest(unittest.TestCase):

    def test_equal_heights_need_no_padding(self):
        old, new, changed = row_padding([22, 44], [22, 44], [0, 0], [0, 0])
        self.assertEqual(old, [0, 0])
        self.assertEqual(new, [0, 0])
        self.assertFalse(changed)

    def test_taller_old_line_pads_new_side(self):
        '''旧侧同一对齐行换行更多：新侧底部补差出的像素。'''
        old, new, changed = row_padding([100, 22], [60, 22], [0, 0], [0, 0])
        self.assertEqual(old, [0, 0])
        self.assertEqual(new, [40, 0])
        self.assertTrue(changed)

    def test_taller_new_line_pads_old_side(self):
        old, new, changed = row_padding([22], [66], [0], [0])
        self.assertEqual(old, [44])
        self.assertEqual(new, [0])
        self.assertTrue(changed)

    def test_uses_base_height_so_stale_padding_shrinks(self):
        '''实测高度含旧留白：先减回基准再补，旧留白不会越拖越大。'''
        # 基准 100/70，新侧旧留白 30 -> 实测 100/100。
        old, new, changed = row_padding([100], [100], [0], [30])
        self.assertEqual((old, new, changed), ([0], [30], False))
        # 窗口变化后基准变为 90/100（新侧仍带旧留白 30 -> 实测 130）。
        old, new, changed = row_padding([90], [130], [0], [30])
        self.assertEqual((old, new), ([10], [0]))
        self.assertTrue(changed)

    def test_length_mismatch_only_compares_common_rows(self):
        old, new, changed = row_padding([50, 22], [70], [0, 0], [0])
        self.assertEqual(old, [20, 0])
        self.assertEqual(new, [0])
        self.assertTrue(changed)


class InlineDiffSpansTest(unittest.TestCase):

    def test_equal_lines_have_no_spans(self):
        self.assertEqual(inline_diff_spans('same', 'same'), ([], []))

    def test_marks_only_changed_characters(self):
        old_spans, new_spans = inline_diff_spans('abc def ghi', 'abc Xef ghi')
        self.assertEqual(old_spans, [(4, 5)])
        self.assertEqual(new_spans, [(4, 5)])

    def test_inserted_characters_only_on_new_side(self):
        old_spans, new_spans = inline_diff_spans('abc', 'abXYZc')
        self.assertEqual(old_spans, [])
        self.assertEqual(new_spans, [(2, 5)])

    def test_deleted_characters_only_on_old_side(self):
        old_spans, new_spans = inline_diff_spans('abXYZc', 'abc')
        self.assertEqual(old_spans, [(2, 5)])
        self.assertEqual(new_spans, [])

    def test_unicode_offsets_are_character_indices(self):
        old_spans, new_spans = inline_diff_spans('中文测试', '中文字试')
        self.assertEqual(old_spans, [(2, 3)])
        self.assertEqual(new_spans, [(2, 3)])

    def test_very_long_lines_fall_back_to_line_highlight(self):
        old_line = 'a' * 2000 + 'x'
        new_line = 'a' * 2000 + 'y'
        self.assertEqual(inline_diff_spans(old_line, new_line), ([], []))


class WindowWiringTest(unittest.TestCase):

    def setUp(self):
        self.source = (ROOT / DIFF_DIALOG).read_text(encoding='utf-8')

    def test_is_standard_window(self):
        '''标准窗口（Adw.Window），不是模态 Adw.Dialog。'''
        self.assertIn('class DiffWindow(Adw.Window):', self.source)
        self.assertNotIn('class DiffWindow(Adw.Dialog)', self.source)
        self.assertNotIn('set_show_end_title_buttons(False)', self.source)
        self.assertIn('Adw.HeaderBar()', self.source)

    def test_follows_line_wrapping_preference(self):
        '''自动换行跟随 preferences/enable_line_wrapping，且实时响应。'''
        self.assertIn("'enable_line_wrapping'", self.source)
        self.assertIn("'settings_changed'", self.source)
        self.assertIn('Gtk.WrapMode.WORD_CHAR', self.source)

    def test_uses_rounded_card(self):
        self.assertIn("add_css_class('diff-card')", self.source)
        self.assertIn('Gtk.Overflow.HIDDEN', self.source)

    def test_draws_gutter_and_monospace_source_view(self):
        '''行号自绘、正文用 GtkSource.View（与主编辑器同源外观）。'''
        self.assertIn('GtkSource.View.new_with_buffer', self.source)
        self.assertIn('set_show_line_numbers(False)', self.source)
        self.assertIn('Gtk.DrawingArea()', self.source)

    def test_line_numbers_compensate_view_top_margin(self):
        '''get_iter_location 是缓冲坐标，行号必须补上 view 的 top-margin，
        否则整列行号会比正文高一截。'''
        start = self.source.index('def _draw_numbers')
        end = self.source.index('\n    def ', start + 1)
        block = self.source[start:end]
        self.assertIn('get_top_margin()', block)
        self.assertIn('location.y - scroll_top + top_margin', block)

    def test_wrapped_rows_show_newline_symbol(self):
        '''自动换行的续行画 newline-symbolic（与主编辑器 gutter 一致）。'''
        self.assertIn("'newline-symbolic'", self.source)
        self.assertIn('forward_display_line', self.source)
        self.assertIn('_draw_newline_symbol', self.source)

    def test_uses_vscode_colors_with_inline_text_highlight(self):
        '''行底色用 VSCode 的柔和红/绿，逐字底色用同色相更深一级。'''
        self.assertIn("'#f85149'", self.source)
        self.assertIn("'#2ea043'", self.source)
        self.assertIn("'removed-line'", self.source)
        self.assertIn("'removed-text'", self.source)
        self.assertIn("'added-line'", self.source)
        self.assertIn("'added-text'", self.source)
        self.assertIn("'diff-removed-text'", self.source)
        self.assertIn("'diff-added-text'", self.source)

    def test_applies_character_level_diff_for_changed_rows(self):
        '''成对改写行调用 inline_diff_spans，按字符偏移叠更深的底色。'''
        self.assertIn('inline_diff_spans(old_line, new_line)', self.source)
        self.assertIn('forward_chars(start)', self.source)
        self.assertIn('forward_chars(end)', self.source)

    def test_panes_split_equally_without_fixed_position(self):
        '''不再写死 set_position(480)：交给 Gtk.Paned 默认 -1 等分，
        窗口缩放时两栏同宽，相同文字换行行数才一致。'''
        self.assertNotIn('set_position(480)', self.source)
        self.assertNotIn('set_position(', self.source)

    def test_aligns_rows_across_wrapped_lines(self):
        '''按两栏实测渲染高度逐行补齐底部留白（VSCode 的 view zone）。'''
        self.assertIn('shared_gutter_digits(', self.source)
        self.assertIn('Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)', self.source)
        self.assertIn('def measure_row_heights', self.source)
        self.assertIn('get_line_yrange', self.source)
        self.assertIn('def apply_row_padding', self.source)
        self.assertIn('row_padding(', self.source)
        self.assertIn('pixels_below_lines', self.source)
        self.assertIn('pixels_above_lines', self.source)
        self.assertIn('diff-align-', self.source)
        self.assertIn('self._schedule_alignment(', self.source)
        self.assertIn("column.scrolled.get_vadjustment().connect(\n                'changed'", self.source)

    def test_padding_covers_empty_placeholder_rows(self):
        '''空占位行没有字面内容，标签必须盖住 \\n 才能生效；末行补换行
        后删除块落在文件末尾时也能保留段落属性。'''
        self.assertIn('forward_char()', self.source)
        self.assertIn("'\\n'.join(text_lines) + '\\n'", self.source)

    def test_scroll_syncing_mirrors_aligned_heights(self):
        '''行高配平后两栏 y 坐标一致，直接镜像调整值，不再按行号重算。'''
        self.assertIn('target.get_vadjustment().set_value(', self.source)
        self.assertNotIn('get_line_at_y(y)', self.source)

    def test_git_section_presents_window(self):
        source = (ROOT / GIT_SECTION).read_text(encoding='utf-8')
        self.assertIn('DiffWindow(', source)
        self.assertNotIn('DiffDialog(', source)


if __name__ == '__main__':
    unittest.main()
