#!/usr/bin/env python3
# coding: utf-8
#
# 逐块处置：指纹稳定性、接受后收起、内容变化后重现、撤销定位的唯一性。
#
# 这一组守的是两个"宁可不做也不能做错"的地方：
#   * 接受靠内容指纹而不是序号：同一块内容再被改过，必须重新出现；
#   * 撤销是写文档，只有唯一命中才允许执行，命中 0 处或多处一律失败。

import unittest

from setzer.document.diff_view import blocks


def change(kind='change', old='', new='', line=1, n=1):
    return {'n': n, 'kind': kind, 'line': line,
            'old_text': old, 'new_text': new}


class FingerprintTest(unittest.TestCase):

    def test_same_content_same_fingerprint(self):
        a = change(old='old', new='new')
        b = change(old='old', new='new')
        self.assertEqual(blocks.fingerprint(a), blocks.fingerprint(b))

    def test_whitespace_is_normalized(self):
        a = change(old='old  text', new='new text')
        b = change(old='  old\ttext ', new='new   text')
        self.assertEqual(blocks.fingerprint(a), blocks.fingerprint(b))

    def test_content_change_changes_fingerprint(self):
        '''内容变了就必须换指纹——否则"接受过"会永久吞掉新改动。'''
        a = change(old='old', new='new')
        b = change(old='old', new='newer')
        self.assertNotEqual(blocks.fingerprint(a), blocks.fingerprint(b))

    def test_kind_matters(self):
        self.assertNotEqual(blocks.fingerprint(change(kind='add')),
                            blocks.fingerprint(change(kind='del')))

    def test_occurrence_disambiguates_identical_blocks(self):
        first = change(old='a', new='b')
        second = change(old='a', new='b')
        ids = blocks.fingerprint_changes([first, second])
        self.assertNotEqual(ids[0]['block_id'], ids[1]['block_id'])

    def test_fingerprint_changes_is_stable_across_runs(self):
        build = lambda: [change(old='a', new='b'), change(old='c', new='d')]
        one = [c['block_id'] for c in blocks.fingerprint_changes(build())]
        two = [c['block_id'] for c in blocks.fingerprint_changes(build())]
        self.assertEqual(one, two)


class SplitAcceptedTest(unittest.TestCase):

    def test_accepted_moves_to_done(self):
        first, second = change(old='a', new='b'), change(old='c', new='d')
        blocks.fingerprint_changes([first, second])
        pending, done = blocks.split_accepted(
            [first, second], {first['block_id']})
        self.assertEqual([c['old_text'] for c in pending], ['c'])
        self.assertEqual([c['old_text'] for c in done], ['a'])

    def test_empty_accepted_keeps_everything(self):
        items = blocks.fingerprint_changes([change(old='a', new='b')])
        pending, done = blocks.split_accepted(items, set())
        self.assertEqual(len(pending), 1)
        self.assertEqual(done, [])

    def test_unknown_ids_are_ignored(self):
        items = blocks.fingerprint_changes([change(old='a', new='b')])
        pending, _done = blocks.split_accepted(items, {'not-a-block'})
        self.assertEqual(len(pending), 1)


class CleanLatexdiffTextTest(unittest.TestCase):

    def test_removes_cite_aux_wrapper(self):
        wrapped = (
            '\\mbox{%DIFAUXCMD\n'
            '\\cite{democite} }\\hskip0pt%DIFAUXCMD\n'
        )
        self.assertEqual(blocks.clean_latexdiff_text(wrapped),
                         '\\cite{democite}')

    def test_keeps_surrounding_text_spacing(self):
        wrapped = (
            'DemoTool\\mbox{%DIFAUXCMD\n'
            '\\cite{demoobj} }\\hskip0pt%DIFAUXCMD\n 见'
        )
        self.assertEqual(blocks.clean_latexdiff_text(wrapped),
                         'DemoTool\\cite{demoobj} 见')

    def test_leaves_plain_text_unchanged(self):
        plain = '普通文本 \\cite{a,b} 结束'
        self.assertEqual(blocks.clean_latexdiff_text(plain), plain)


class LocateChangeTest(unittest.TestCase):

    def test_unique_new_text_is_located(self):
        item = change(old='old', new='brand new paragraph')
        text = 'intro\nbrand new paragraph\noutro'
        position = blocks.locate_change(item, text)
        self.assertIsNotNone(position)
        start, end = position
        self.assertEqual(text[start:end], 'brand new paragraph')

    def test_wrapped_citation_change_is_located_in_source(self):
        wrapped = (
            '\\mbox{%DIFAUXCMD\n'
            '\\cite{democite} }\\hskip0pt%DIFAUXCMD\n'
        )
        item = change(old='', new=wrapped)
        text = 'DemoLib\\cite{democite} 给出基线'
        position = blocks.locate_change(item, text)
        self.assertIsNotNone(position)
        start, end = position
        self.assertEqual(text[start:end], '\\cite{democite}')

    def test_missing_new_text_is_not_located(self):
        item = change(old='old', new='not present')
        self.assertIsNone(blocks.locate_change(item, 'something else'))

    def test_duplicate_new_text_is_refused(self):
        '''同一段文字出现两次：不敢猜是哪一处，拒绝执行。'''
        item = change(old='old', new='dup')
        self.assertIsNone(blocks.locate_change(item, 'dup\ndup'))

    def test_pure_delete_of_whole_line_uses_line_insertion_point(self):
        '''整行删除（compare 指向的那一行现在是空的）：可以按行号插回。'''
        item = change(kind='del', old='removed', new='', line=2)
        text = 'one\n\nthree'
        position = blocks.locate_change(item, text)
        self.assertIsNotNone(position)
        start, end = position
        self.assertEqual(start, end)
        self.assertEqual(text[:start], 'one\n')

    def test_pure_delete_of_last_line_appends(self):
        '''文末整行被删（正文以换行收尾，compare 指向的空行就是删除点）。'''
        item = change(kind='del', old='removed', new='', line=2)
        text = 'one\n'
        position = blocks.locate_change(item, text)
        self.assertIsNotNone(position)
        self.assertEqual(position[0], position[1])
        self.assertEqual(text[:position[0]], 'one\n')

    def test_pure_delete_with_multiline_old_text_is_allowed(self):
        '''old_text 以换行收尾（多行被删）：形态自证，按行号插回。'''
        item = change(kind='del', old='a\nb\n', new='', line=2)
        text = 'one\nthree'
        position = blocks.locate_change(item, text)
        self.assertIsNotNone(position)
        self.assertEqual(text[:position[0]], 'one\n')

    def test_pure_delete_inside_a_line_is_refused(self):
        '''行中删除没有列号：插到行首会把旧文本塞进别人的行里，必须拒绝。'''
        item = change(kind='del', old='removed', new='', line=2)
        text = 'one\nthree'
        self.assertIsNone(blocks.locate_change(item, text))

    def test_pure_delete_with_out_of_range_line_is_refused(self):
        '''行号超出当前正文：正文被删改过，行号不可信。'''
        item = change(kind='del', old='removed', new='', line=9)
        text = 'one\nthree'
        self.assertIsNone(blocks.locate_change(item, text))

    def test_pure_delete_past_last_line_is_refused(self):
        '''正文没有结尾换行时，"文末之后"没有可自证的插入点。'''
        item = change(kind='del', old='removed', new='', line=2)
        text = 'one'
        self.assertIsNone(blocks.locate_change(item, text))


class RejectionEditTest(unittest.TestCase):

    def test_change_replaces_new_with_old(self):
        item = change(old='original', new='rewritten')
        text = 'before\nrewritten\nafter'
        edit = blocks.rejection_edit(item, text)
        self.assertIsNotNone(edit)
        start, end, replacement = edit
        self.assertEqual(replacement, 'original')
        self.assertEqual(text[start:end], 'rewritten')

    def test_pure_add_inserts_old_text_instead(self):
        item = change(kind='add', old='should come back', new='added')
        text = 'a\nadded\nb'
        edit = blocks.rejection_edit(item, text)
        self.assertEqual(edit[2], 'should come back')

    def test_wrapped_citation_replaces_with_clean_old_text(self):
        wrapped = (
            '\\mbox{%DIFAUXCMD\n'
            '\\cite{newkey} }\\hskip0pt%DIFAUXCMD\n'
        )
        item = change(old='\\cite{oldkey}', new=wrapped)
        text = '前文 \\cite{newkey} 后文'
        edit = blocks.rejection_edit(item, text)
        self.assertIsNotNone(edit)
        start, end, replacement = edit
        self.assertEqual(text[start:end], '\\cite{newkey}')
        self.assertEqual(replacement, '\\cite{oldkey}')

    def test_refuses_when_new_text_absent(self):
        item = change(old='a', new='gone')
        self.assertIsNone(blocks.rejection_edit(item, 'nothing here'))

    def test_refuses_when_ambiguous(self):
        item = change(old='a', new='same')
        self.assertIsNone(blocks.rejection_edit(item, 'same\nsame'))


class PersistenceTest(unittest.TestCase):

    def test_dump_is_sorted_and_deduplicated(self):
        self.assertEqual(blocks.dump_accepted(['b', 'a', 'b']), ['a', 'b'])

    def test_dump_drops_empty_values(self):
        self.assertEqual(blocks.dump_accepted(['a', '', None]), ['a'])

    def test_load_tolerates_garbage(self):
        self.assertEqual(blocks.load_accepted(None), set())
        self.assertEqual(blocks.load_accepted('nonsense'), set())
        self.assertEqual(blocks.load_accepted([1, 'a', None, 'a']), {'a'})

    def test_round_trip(self):
        original = {'x', 'y'}
        self.assertEqual(blocks.load_accepted(blocks.dump_accepted(original)),
                         original)


if __name__ == '__main__':
    unittest.main()


class AcceptIsProgressTest(unittest.TestCase):
    """产品决策：「接受」表示"这块我看过了"，是**审阅进度**而非最终结论。

    所以块内容一旦再变化，指纹改变，它会重新出现——不会被永久吞掉。
    （备选方案"resolve-like：接受后永不再现"已明确不采用：那样新改动会被
    旧记录遮住，用户看不到自己后来又改了什么。）
    """

    def test_accepted_block_reappears_after_content_change(self):
        original = [{'n': 1, 'kind': 'change', 'line': 1,
                     'old_text': 'a', 'new_text': 'b'}]
        blocks.fingerprint_changes(original)
        accepted = {original[0]['block_id']}

        # 同一块被改成了别的内容：新一轮 compare 得到新的 new_text。
        changed = [{'n': 1, 'kind': 'change', 'line': 1,
                    'old_text': 'a', 'new_text': 'c'}]
        blocks.fingerprint_changes(changed)

        pending, done = blocks.split_accepted(changed, accepted)
        self.assertEqual(len(pending), 1, '改过的块必须重新出现')
        self.assertEqual(done, [])

    def test_accepted_block_stays_hidden_while_unchanged(self):
        build = lambda: [{'n': 1, 'kind': 'change', 'line': 1,
                          'old_text': 'a', 'new_text': 'b'}]
        first = blocks.fingerprint_changes(build())
        accepted = {first[0]['block_id']}

        # 内容一个字都没变：新一轮 compare 的指纹必须一致，仍是已接受。
        again = blocks.fingerprint_changes(build())
        pending, done = blocks.split_accepted(again, accepted)
        self.assertEqual(pending, [])
        self.assertEqual(len(done), 1)

    def test_several_accepted_blocks_only_new_one_reappears(self):
        items = [{'n': i, 'kind': 'change', 'line': i,
                  'old_text': 'o{}'.format(i), 'new_text': 'n{}'.format(i)}
                 for i in range(1, 4)]
        blocks.fingerprint_changes(items)
        accepted = {items[0]['block_id'], items[1]['block_id']}

        # 只有第 3 块被改了。
        items[2]['new_text'] = 'n3-changed'
        blocks.fingerprint_changes(items)
        pending, done = blocks.split_accepted(items, accepted)
        self.assertEqual([c['n'] for c in pending], [3])
        self.assertEqual(len(done), 2)


class SyntheticAcceptedStateTest(unittest.TestCase):
    '''临时已接受预览的定位/批量反向/ID 重绑。'''

    def test_same_text_is_disambiguated_by_line(self):
        text = 'same\nsame\n'
        edit = blocks.synthetic_change_edit(
            change(old='x', new='same', line=2), text)
        self.assertEqual(edit, (5, 9))

    def test_globally_unique_text_falls_back(self):
        edit = blocks.synthetic_change_edit(
            change(old='x', new='only', line=99), 'a only b')
        self.assertEqual(edit, (2, 6))

    def test_mid_line_deletion_without_column_is_refused(self):
        # 纯删除没有列号：行首插回会把 "foo bar" 变成 "barfoo"。
        self.assertIsNone(blocks.synthetic_change_edit(
            change(old=' bar', new='', line=1), 'foo bar\n'))

    def test_whole_line_deletion_is_inserted_at_line_start(self):
        self.assertEqual(blocks.synthetic_change_edit(
            change(old='gone\n', new='', line=1), 'kept\n'), (0, 0))

    def test_reverse_edits_keep_offsets_and_order(self):
        text = 'one two three'
        edits = [
            (0, 3, 'ONE', 0),
            (4, 7, 'TWO', 1),
        ]
        self.assertEqual(blocks.apply_reverse_edits(edits, text),
                         'ONE TWO three')

    def test_rebind_is_strict_and_preserves_full_ids(self):
        full = blocks.fingerprint_changes([
            change(old='a', new='b', line=1),
            change(old='c', new='d', line=2),
        ])
        pending = [full[1]]
        synthetic = [change(old='c', new='d', line=2)]
        self.assertIs(blocks.rebind_block_ids(synthetic, pending), synthetic)
        self.assertEqual(synthetic[0]['block_id'], full[1]['block_id'])

    def test_rebind_refuses_partial_mapping(self):
        full = blocks.fingerprint_changes([change(old='a', new='b', line=1)])
        synthetic = [change(old='a', new='different', line=1)]
        self.assertIsNone(blocks.rebind_block_ids(synthetic, full))
