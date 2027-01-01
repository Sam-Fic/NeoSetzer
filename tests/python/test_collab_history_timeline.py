#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""协作历史时间线纯数据逻辑与第五档 Collaboration 侧栏聚合的契约测试。"""

import builtins
import os
import sys
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

if not getattr(builtins, '_', None):
    builtins._ = lambda s: s

from setzer.collab.history_timeline import (
    align_diff_rows, build_timeline, chat_mention_names, default_file_index,
    format_time_range, group_file_versions, label_virtual_group,
    large_files_from_error, mention_suggestions)


def entry(eid, ts, path='main.tex', authors=('alice',), op='edit', blob='h1'):
    return {'id': eid, 'ts': ts, 'path': path, 'authors': list(authors), 'op': op, 'hash': blob}


class TimelineGroupingTest(unittest.TestCase):
    def test_nearby_entries_grouped_and_label_sits_above_them(self):
        entries = [
            entry(1, 0, 'a.tex'),
            entry(2, 60_000, 'b.tex', ('bob',)),
            entry(3, 120_000, 'a.tex'),
        ]
        labels = [{'message': 'v1', 'commit': 'abc12345', 'historyId': 3, 'ts': 150_000}]
        items = build_timeline(entries, labels)
        self.assertEqual(items[0]['kind'], 'label')
        self.assertEqual(items[1]['kind'], 'group')
        self.assertEqual(items[1]['files'], ['a.tex', 'b.tex'])
        self.assertEqual(items[1]['authors'], ['alice', 'bob'])

    def test_gap_over_ten_minutes_splits_groups(self):
        entries = [entry(1, 0), entry(2, 11 * 60_000)]
        items = build_timeline(entries, [])
        self.assertEqual([i['kind'] for i in items], ['group', 'group'])

    def test_label_between_entries_breaks_group(self):
        entries = [entry(1, 0), entry(3, 10_000)]
        labels = [{'message': 'mid', 'commit': 'deadbeef', 'historyId': 2, 'ts': 5_000}]
        kinds = [i['kind'] for i in build_timeline(entries, labels)]
        self.assertEqual(kinds, ['group', 'label', 'group'])

    def test_label_without_history_id_falls_back_to_timestamp(self):
        entries = [entry(1, 1000)]
        labels = [{'message': 'old', 'commit': 'cafe', 'historyId': None, 'ts': 500}]
        items = build_timeline(entries, labels)
        self.assertEqual([i['kind'] for i in items], ['group', 'label'])

    def test_format_time_range(self):
        text = format_time_range(1_700_000_000_000, 1_700_000_120_000)
        self.assertIn('–', text)
        self.assertEqual(format_time_range(0, 0), '')


class HistoryDetailLogicTest(unittest.TestCase):
    def test_group_file_versions_restores_and_add_delete(self):
        entries = [
            entry(1, 0, 'a.tex', op='add', blob='h1'),
            entry(2, 10, 'a.tex', op='edit', blob='h2'),
            entry(3, 20, 'a.tex', op='delete', blob=None),
        ]
        group = {'first': entry(2, 10), 'last': entries[2], 'entries': entries[1:]}
        before, last, op, file_hash = group_file_versions(entries, group, 'a.tex')
        self.assertEqual(before['hash'], 'h1')
        self.assertEqual(op, 'delete')
        self.assertIsNone(file_hash)

        added_deleted = {'first': entries[0], 'last': entries[2], 'entries': entries[:3]}
        _b, _l, op2, hash2 = group_file_versions(entries, added_deleted, 'a.tex')
        self.assertEqual(op2, 'add+delete')
        self.assertIsNone(hash2)

    def test_label_virtual_group_computes_range_since_previous_label(self):
        entries = [
            {'id': 1, 'path': 'a.tex', 'ts': 10, 'op': 'edit', 'hash': 'h1', 'authors': ['A']},
            {'id': 2, 'path': 'a.tex', 'ts': 20, 'op': 'edit', 'hash': 'h2', 'authors': ['A']},
            {'id': 3, 'path': 'b.tex', 'ts': 30, 'op': 'add', 'hash': 'b3', 'authors': ['B']},
            {'id': 4, 'path': 'a.tex', 'ts': 40, 'op': 'edit', 'hash': 'h4', 'authors': ['B']},
        ]
        labels = [
            {'message': 'v1', 'historyId': 2, 'ts': 20},
            {'message': 'v2', 'historyId': 4, 'ts': 40},
        ]
        vg1 = label_virtual_group(entries, labels, labels[0])
        self.assertEqual(vg1['files'], ['a.tex'])
        before, last, op, _h = group_file_versions(entries, vg1, 'a.tex')
        self.assertIsNone(before)
        self.assertEqual((last['hash'], op), ('h2', 'add'))

        vg2 = label_virtual_group(entries, labels, labels[1])
        self.assertEqual(vg2['files'], ['b.tex', 'a.tex'])
        before, last, op, _h = group_file_versions(entries, vg2, 'a.tex')
        self.assertEqual((before['hash'], last['hash'], op), ('h2', 'h4', 'edit'))
        before, _last, op, _h = group_file_versions(entries, vg2, 'b.tex')
        self.assertIsNone(before)
        self.assertEqual(op, 'add')

    def test_label_virtual_group_without_history_id_returns_none(self):
        self.assertIsNone(label_virtual_group([], [], {'message': 'external'}))

    def test_align_diff_rows_and_large_files(self):
        rows = align_diff_rows('one\ntwo\nthree', 'one\nTWO\nthree\nfour')
        kinds = [r[0] for r in rows]
        self.assertIn('del', kinds)
        self.assertIn('add', kinds)
        self.assertIn('equal', kinds)
        from setzer.collab.server import TexwerkError
        err = TexwerkError('http_409', status=409, payload={'largeFiles': ['big.pdf']})
        self.assertEqual(large_files_from_error(err), ['big.pdf'])
        self.assertEqual(large_files_from_error(ValueError('x')), [])


class DefaultDiffFileTest(unittest.TestCase):
    """标签详情窗口默认打开的源文件：main.tex > 第一个 .tex > 0。"""

    def test_main_tex_wins_over_build_artifact_listed_first(self):
        files = ['/home/user/example/main.aux', '/home/user/example/main.tex',
                 '/home/user/example/main.pdf']
        self.assertEqual(default_file_index(files), 1)

    def test_main_tex_wins_over_an_earlier_other_tex_file(self):
        files = ['/home/user/example/appendix.tex', '/home/user/example/main.aux',
                 '/home/user/example/main.tex']
        self.assertEqual(default_file_index(files), 2)

    def test_first_tex_file_when_main_tex_absent(self):
        files = ['/home/user/example/main.aux', '/home/user/example/appendix.tex',
                 '/home/user/example/chapter.tex']
        self.assertEqual(default_file_index(files), 1)

    def test_falls_back_to_first_entry_without_tex(self):
        self.assertEqual(default_file_index(['main.aux', 'main.pdf']), 0)
        self.assertEqual(default_file_index([]), 0)
        self.assertEqual(default_file_index(None), 0)


class ChatMentionLogicTest(unittest.TestCase):
    def test_mention_suggestions_and_names(self):
        session = type('S', (), {
            'user_name': 'Host',
            'peers': [{'name': 'Alice'}, {'name': 'Bob Chen'}, {'name': 'Host'}, {'name': 'Alice · agent'}],
        })()
        names = chat_mention_names(session)
        self.assertEqual(names, ['Alice', 'Bob Chen', 'agent', 'all'])
        start, query, matches = mention_suggestions('hi @bo', 6, names)
        self.assertEqual((start, query), (3, 'bo'))
        self.assertIn('Bob Chen', matches)
        self.assertIsNone(mention_suggestions('email@a', 7, names))


class HistoryFileListRenderingTest(unittest.TestCase):
    def test_file_list_ellipsizes_each_file_independently(self):
        '''文件列表不得整串 join 后 MIDDLE 省略：那会把中间文件名从中间切碎
        （如 main.toc → in.toc）。每个文件名单独成标签、各自单行中间省略并带
        tooltip，行 tooltip 仍列出全部文件（主目录缩写为 ~）。

        文件标签竖排（每个文件一行），避免横排时所有文件名自然宽度累加把
        左侧栏撑大（经 Adw.OverlaySplitView 宽度封顶级联后覆盖整个屏幕）。
        '''
        src = Path(REPO, 'setzer/workspace/sidebar/collab_page/history_panel.py').read_text(
            encoding='utf-8')
        self.assertNotIn("label=' · '.join(item['files'])", src)
        self.assertIn('for path in item[\'files\']:', src)
        self.assertIn('ellipsize_middle(file_label)', src)
        self.assertIn('file_label.set_tooltip_text(path_helpers.collapse_home(path))', src)
        self.assertIn("row.set_tooltip_text('\\n'.join(", src)
        self.assertIn(
            "path_helpers.collapse_home(path)\n"
            "                    for path in item['files']", src)
        # files_box 竖排：从 files_box 定义到 for 循环之间必须是 VERTICAL。
        files_box_def = src.index('files_box = Gtk.Box(')
        loop_start = src.index('for path in item[\'files\']:', files_box_def)
        self.assertIn('orientation=Gtk.Orientation.VERTICAL',
                      src[files_box_def:loop_start])


class FifthPanelContractTest(unittest.TestCase):
    def test_panel_switch_options_include_collaboration_entry(self):
        from setzer.workspace.sidebar.sidebar_viewgtk import PANEL_SWITCH_OPTIONS
        names = [opt[0] for opt in PANEL_SWITCH_OPTIONS]
        self.assertEqual(names, ['document_structure', 'git', 'ai_agent', 'collaboration'])

    def test_git_page_has_no_embedded_collab_source_toggle(self):
        src = Path(REPO, 'setzer/workspace/sidebar/git/git_page_viewgtk.py').read_text(encoding='utf-8')
        self.assertNotIn('source_toggle', src)
        self.assertNotIn('CollabHistoryPanel', src)

    def test_collab_page_declares_four_collab_subpanels(self):
        from setzer.workspace.sidebar.collab_page.collab_page import SUBVIEW_OPTIONS
        self.assertEqual([opt[0] for opt in SUBVIEW_OPTIONS],
                         ['history', 'git', 'comments', 'chat'])

    def test_share_dialog_stays_separate_window(self):
        ui_src = Path(REPO, 'setzer/collab/ui.py').read_text(encoding='utf-8')
        self.assertIn('self.dialog.present(parent)', ui_src)
        self.assertFalse(Path(REPO, 'setzer/workspace/sidebar/collab_page/overview_panel.py').exists())


if __name__ == '__main__':
    unittest.main()
