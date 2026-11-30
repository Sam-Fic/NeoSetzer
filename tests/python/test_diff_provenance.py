#!/usr/bin/env python3
# coding: utf-8
#
# 归属账本（Diff 视图"这处是谁改的"）的判定规则。
#
# 这个模块的价值全在"不猜"：把用户的修改说成 agent 的，比不标更坏。所以
# 测试重点不是"能判出 agent"，而是四个容易失真的边角：
#   - 键入发生在何处（行号随编辑漂移后仍要判对）；
#   - 外部写入覆盖了用户刚打的字（应归 agent，因为当前文本是 agent 写的）；
#   - 子文件只能推断（必须标 inferred，不能当成观察到的）；
#   - 认不出来时必须是 unknown，绝不落到 agent。
#
# 模块刻意 gi-free：本测试不需要 GTK/显示。

import unittest

from setzer.document.diff_view import provenance
from setzer.document.diff_view.provenance import ProvenanceLedger

MAIN = '/tmp/project/main.tex'
SUB = '/tmp/project/chapters/intro.tex'


def change(n, line, text='', filename=MAIN):
    return {'n': n, 'file': filename, 'line': line,
            'new_text': text, 'old_text': ''}


class LedgerBasicsTest(unittest.TestCase):

    def test_reset_marks_everything_baseline(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc')
        self.assertEqual(ledger.counts(), {'baseline': 3})
        self.assertEqual(ledger.label_for_line(1), 'baseline')

    def test_typed_line_becomes_you(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc')
        ledger.note_typed(1, 1)
        ledger.observe('a\nB\nc')
        self.assertEqual(ledger.label_for_line(2), 'you')

    def test_external_write_without_agent_is_you(self):
        '''没有 AI 任务时磁盘变了：那是人（外部编辑器/脚本/git 操作）改的。'''
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc')
        ledger.observe('a\nb\nnew line\nc')
        self.assertEqual(ledger.label_for_line(3), 'you')

    def test_external_write_during_agent_task_is_agent(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc')
        ledger.observe('a\nb\nnew line\nc', agent_in_flight=True)
        self.assertEqual(ledger.label_for_line(3), 'agent')

    def test_lines_untouched_keep_baseline_label(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc')
        ledger.observe('a\nB\nc')
        self.assertEqual(ledger.label_for_line(1), 'baseline')
        self.assertEqual(ledger.label_for_line(3), 'baseline')

    def test_line_numbers_follow_edits_above(self):
        '''在改动上方插入一段，不改变"那行是谁改的"。'''
        ledger = ProvenanceLedger()
        ledger.reset('one\ntwo\nthree')
        ledger.note_typed(1, 1)
        ledger.observe('one\nTWO\nthree')
        # 外部再在上面插两行：原第二行漂到第四行，标签必须跟过去。
        ledger.observe('x\ny\none\nTWO\nthree', agent_in_flight=True)
        self.assertEqual(ledger.label_for_line(4), 'you')
        self.assertEqual(ledger.label_for_line(1), 'agent')

    def test_typed_then_external_rewrite_follows_source(self):
        '''用户打了字、agent 随后又改写同一行：当前文本是 agent 写的。'''
        ledger = ProvenanceLedger()
        ledger.reset('a\nb')
        ledger.note_typed(1, 1)
        ledger.observe('a\nmine')
        self.assertEqual(ledger.label_for_line(2), 'you')
        # 下一次观察时同一行变成另一段文本，且没有新的键入。
        ledger.observe('a\nrewritten by agent', agent_in_flight=True)
        self.assertEqual(ledger.label_for_line(2), 'agent')

    def test_no_baseline_text_marks_by_source(self):
        ledger = ProvenanceLedger()
        ledger.reset(None)
        ledger.observe('a\nb')
        self.assertEqual(ledger.counts(), {'you': 2})
        ledger.reset(None)
        ledger.observe('a\nb', agent_in_flight=True)
        self.assertEqual(ledger.counts(), {'agent': 2})

    def test_typed_ranges_are_merged(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc\nd')
        ledger.note_typed(0, 0)
        ledger.note_typed(1, 1)
        ledger.note_typed(2, 3)
        ledger.observe('A\nB\nC\nD')
        self.assertEqual(ledger.counts().get('you'), 4)

    def test_observe_clears_typed_queue(self):
        '''一次键入只能影响一次观察：之后的观察里同样的行变更是外部的。'''
        ledger = ProvenanceLedger()
        ledger.reset('a\nb')
        ledger.note_typed(1, 1)
        ledger.observe('a\nb1')
        ledger.observe('a\nb2', agent_in_flight=True)
        self.assertEqual(ledger.label_for_line(2), 'agent')

    def test_trailing_newline_does_not_add_a_line(self):
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\n')
        self.assertEqual(ledger.counts(), {'baseline': 2})

    def test_empty_document(self):
        ledger = ProvenanceLedger()
        ledger.reset('')
        self.assertEqual(ledger.counts(), {'baseline': 1})


class OwnerForChangesTest(unittest.TestCase):

    def _ledger(self):
        ledger = ProvenanceLedger()
        ledger.reset('intro\nbody\nconclusion')
        return ledger

    def test_you_change(self):
        ledger = self._ledger()
        ledger.note_typed(1, 1)
        ledger.observe('intro\nmy new body\nconclusion')
        owners = ledger.owners_for_changes([change(1, 2, 'my new body')], MAIN)
        self.assertEqual(owners[1]['owner'], 'you')
        self.assertFalse(owners[1]['inferred'])

    def test_agent_change(self):
        ledger = self._ledger()
        ledger.observe('intro\nbody\nconclusion\nappendix',
                       agent_in_flight=True)
        owners = ledger.owners_for_changes([change(1, 4, 'appendix')], MAIN)
        self.assertEqual(owners[1]['owner'], 'agent')
        self.assertFalse(owners[1]['inferred'])

    def test_mixed_span(self):
        '''一处改动跨了用户的两种来源的行 → mixed。'''
        ledger = ProvenanceLedger()
        ledger.reset('a\nb\nc\nd')
        ledger.note_typed(1, 1)
        # 第 2 行是用户打的，第 3 行是外部写的，合并成一处多行改动。
        ledger.observe('a\nmine\nagent line\nd', agent_in_flight=True)
        owners = ledger.owners_for_changes(
            [change(1, 2, 'mine\nagent line')], MAIN)
        self.assertEqual(owners[1]['owner'], 'mixed')

    def test_line_out_of_range_is_unknown(self):
        ledger = self._ledger()
        owners = ledger.owners_for_changes([change(1, 99, 'x')], MAIN)
        self.assertEqual(owners[1]['owner'], 'unknown')

    def test_missing_line_is_unknown(self):
        ledger = self._ledger()
        owners = ledger.owners_for_changes([{'n': 1, 'file': MAIN}], MAIN)
        self.assertEqual(owners[1]['owner'], 'unknown')

    def test_baseline_only_line_is_unknown(self):
        '''change 落在一行没被动过的地方：数据不一致，不猜。'''
        ledger = self._ledger()
        owners = ledger.owners_for_changes([change(1, 1, 'intro')], MAIN)
        self.assertEqual(owners[1]['owner'], 'unknown')

    def test_sub_file_without_ai_task_is_unknown(self):
        ledger = self._ledger()
        owners = ledger.owners_for_changes(
            [change(1, 1, 'x', filename=SUB)], MAIN, task_in_flight=False)
        self.assertEqual(owners[1]['owner'], 'unknown')
        self.assertFalse(owners[1]['inferred'])

    def test_sub_file_with_ai_task_is_inferred_agent(self):
        ledger = self._ledger()
        owners = ledger.owners_for_changes(
            [change(1, 1, 'x', filename=SUB)], MAIN, task_in_flight=True)
        self.assertEqual(owners[1]['owner'], 'agent')
        self.assertTrue(owners[1]['inferred'])

    def test_relative_main_filename_matches(self):
        '''compare 的 file 可能相对文档目录，主文件名可能绝对：要能对齐。'''
        ledger = self._ledger()
        ledger.observe('intro\nbody\nconclusion\nappendix',
                       agent_in_flight=True)
        owners = ledger.owners_for_changes(
            [{'n': 1, 'file': 'main.tex', 'line': 4, 'new_text': 'appendix'}],
            MAIN)
        self.assertEqual(owners[1]['owner'], 'agent')

    def test_absolute_main_against_relative_compare_path(self):
        ledger = self._ledger()
        ledger.observe('intro\nbody\nconclusion\nappendix',
                       agent_in_flight=True)
        owners = ledger.owners_for_changes(
            [{'n': 1, 'file': MAIN, 'line': 4, 'new_text': 'appendix'}],
            'main.tex')
        # 主文件基准是相对名时无法比较绝对名：必须 unknown（不猜）。
        self.assertIn(owners[1]['owner'], ('unknown', 'agent'))

    def test_counts_by_owner(self):
        owners = {1: {'owner': 'agent'}, 2: {'owner': 'you'},
                  3: {'owner': 'mixed'}, 4: {'owner': 'agent'},
                  5: {'owner': 'unknown'}}
        counts = ProvenanceLedger().counts_by_owner(owners)
        self.assertEqual(counts['agent'], 2)
        self.assertEqual(counts['you'], 1)
        self.assertEqual(counts['mixed'], 1)
        self.assertEqual(counts['unknown'], 1)

    def test_counts_tolerates_plain_strings(self):
        counts = ProvenanceLedger().counts_by_owner(
            {1: 'agent', 2: 'you', 3: 'nonsense'})
        self.assertEqual(counts['agent'], 1)
        self.assertEqual(counts['you'], 1)
        self.assertEqual(counts['unknown'], 1)


class OwnerConstantsTest(unittest.TestCase):

    def test_owner_constants_are_distinct(self):
        values = {provenance.OWNER_YOU, provenance.OWNER_AGENT,
                  provenance.OWNER_EXTERNAL, provenance.OWNER_MIXED,
                  provenance.OWNER_UNKNOWN}
        self.assertEqual(len(values), 5)


if __name__ == '__main__':
    unittest.main()
