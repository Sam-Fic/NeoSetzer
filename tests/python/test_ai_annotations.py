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

'''AiAnnotations 批注模型测试（真实 GtkSource.Buffer）。

覆盖：选区登记 / 1-based 行号 / marks 随编辑跟随 / 选区删空自动清除 /
update 的 preset=None 哨兵语义 / remove 清理 marks 与高亮。
无显示环境（Gtk.init 失败）时整体跳过。
'''

import os
import sys
import unittest
from unittest.mock import patch

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import Gtk, GtkSource, GLib, Gdk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.document.ai_annotations.ai_annotations import AiAnnotations


class FakeSettings:
    def __init__(self, presets):
        self.presets = presets
        self.handlers = []

    def get_value(self, section, key):
        assert (section, key) == ('preferences', 'ai_annotation_presets')
        return self.presets

    def connect(self, signal, callback):
        assert signal == 'settings_changed'
        self.handlers.append(callback)

    def disconnect(self, signal, callback):
        self.handlers.remove(callback)

    def emit_presets_changed(self):
        parameter = ('preferences', 'ai_annotation_presets', self.presets)
        for handler in list(self.handlers):
            handler(self, parameter)


class FakeDocument:
    def __init__(self, buffer, settings=None):
        self.source_buffer = buffer
        if settings is not None:
            self.settings = settings


def pump():
    '''跑空主循环挂起事件（delete-range 的 idle 清扫等）。'''
    context = GLib.MainContext.default()
    while context.iteration(False):
        pass


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class AiAnnotationsTest(unittest.TestCase):

    def setUp(self):
        self.buffer = GtkSource.Buffer()
        self.buffer.set_text('one\ntwo\nthree\nfour\nfive\n')
        self.document = FakeDocument(self.buffer)
        self.model = AiAnnotations(self.document)
        self.events = []
        self.model.connect('annotations_changed',
                           lambda model: self.events.append('changed'))

    def tearDown(self):
        self.model.shutdown()

    def iter_at(self, line, offset):
        # 部分 PyGObject 版本返回 (bool, iter) 结果元组，兼容两种形态。
        result = self.buffer.get_iter_at_line_offset(line, offset)
        return result[1] if isinstance(result, tuple) else result

    def select(self, start_line, start_offset, end_line, end_offset):
        start = self.iter_at(start_line, start_offset)
        end = self.iter_at(end_line, end_offset)
        self.buffer.select_range(start, end)

    def test_add_from_selection(self):
        self.select(1, 0, 2, 5)  # "two\nthree"
        annotation = self.model.add_from_selection('fix this', 'Explain')
        self.assertIsNotNone(annotation)
        self.assertEqual(self.model.get_line_range(annotation), (2, 3))
        self.assertEqual(self.model.get_text(annotation), 'two\nthree')
        self.assertEqual(annotation['comment'], 'fix this')
        self.assertEqual(annotation['preset'], 'Explain')
        self.assertEqual(len(self.model.get_all()), 1)
        self.assertTrue(self.events)

    def test_no_selection_returns_none(self):
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.assertIsNone(self.model.add_from_selection('x'))
        self.assertEqual(self.model.get_all(), [])

    def test_add_from_range_registers_without_prior_selection(self):
        # PDF 反向映射入口：offset 区间 select_range 后复用选区登记主体。
        self.buffer.place_cursor(self.buffer.get_start_iter())
        annotation = self.model.add_from_range(
            4, 13, 'fix', 'Explain', focus={'text': 'two', 'kind': 'source'})
        self.assertIsNotNone(annotation)
        self.assertEqual(self.model.get_line_range(annotation), (2, 3))
        self.assertEqual(self.model.get_text(annotation), 'two\nthree')
        self.assertEqual(annotation['comment'], 'fix')
        self.assertEqual(annotation['preset'], 'Explain')
        self.assertEqual(annotation['focus'], {'text': 'two', 'kind': 'source'})
        self.assertTrue(self.events)

    def test_add_from_range_focus_defaults_none(self):
        annotation = self.model.add_from_range(0, 3)
        self.assertEqual(self.model.get_text(annotation), 'one')
        self.assertIsNone(annotation['focus'])

    def test_add_from_selection_focus_defaults_none(self):
        self.select(0, 0, 0, 3)
        annotation = self.model.add_from_selection()
        self.assertIsNone(annotation['focus'])

    def test_whole_line_selection_excludes_next_line(self):
        # 选中第 2 行整行（含换行符）：end 落在第 3 行行首，不应计入第 3 行
        self.select(1, 0, 2, 0)
        annotation = self.model.add_from_selection()
        self.assertEqual(self.model.get_line_range(annotation), (2, 2))

    def test_marks_follow_insertion_above(self):
        self.select(2, 0, 2, 5)  # "three"
        annotation = self.model.add_from_selection()
        self.assertEqual(self.model.get_line_range(annotation), (3, 3))
        # 在批注上方插入两行 → 行号下移，文本不变
        self.buffer.insert(self.buffer.get_start_iter(), 'new\nlines\n')
        self.assertEqual(self.model.get_line_range(annotation), (5, 5))
        self.assertEqual(self.model.get_text(annotation), 'three')

    def test_typing_at_end_extends_annotation(self):
        self.select(1, 0, 1, 3)  # "two"
        annotation = self.model.add_from_selection()
        # end mark 右重力：在选区末尾输入会扩展批注
        end_iter = self.iter_at(1, 3)
        self.buffer.insert(end_iter, '!!')
        self.assertEqual(self.model.get_text(annotation), 'two!!')

    def test_deleting_selection_removes_annotation(self):
        self.select(1, 0, 2, 5)
        annotation = self.model.add_from_selection()
        start, end = self.model.get_iters(annotation)
        self.buffer.delete(start, end)
        pump()  # delete-range → idle 清扫
        self.assertEqual(self.model.get_all(), [])
        self.assertIsNone(self.model.get_by_id(annotation['id']))

    def test_partial_delete_keeps_annotation(self):
        self.select(1, 0, 1, 3)  # "two"
        annotation = self.model.add_from_selection()
        start = self.iter_at(1, 0)
        end = self.iter_at(1, 1)
        self.buffer.delete(start, end)
        pump()
        self.assertEqual(len(self.model.get_all()), 1)
        self.assertEqual(self.model.get_text(annotation), 'wo')

    def test_update_preset_none_clears_preset(self):
        self.select(0, 0, 0, 3)
        annotation = self.model.add_from_selection('c', 'Explain')
        # preset=None 是合法值（自定义），必须能清掉原 preset
        self.model.update(annotation['id'], comment='new', preset=None)
        self.assertEqual(annotation['comment'], 'new')
        self.assertIsNone(annotation['preset'])
        # 不传 preset 则保持不变
        self.model.update(annotation['id'], preset='Refactor')
        self.model.update(annotation['id'], comment='again')
        self.assertEqual(annotation['preset'], 'Refactor')

    def test_remove_cleans_marks_and_tag(self):
        self.select(1, 0, 1, 3)
        annotation = self.model.add_from_selection()
        start_mark = annotation['start_mark']
        self.model.remove(annotation['id'])
        self.assertEqual(self.model.get_all(), [])
        self.assertTrue(start_mark.get_deleted())

    def test_workspace_number_allocator_is_shared_and_not_reused(self):
        other_buffer = GtkSource.Buffer()
        other_buffer.set_text('other\n')
        other_model = AiAnnotations(FakeDocument(other_buffer))
        self.addCleanup(other_model.shutdown)
        next_number = iter((4, 9, 12))
        allocator = lambda: next(next_number)
        self.model.set_number_allocator(allocator)
        other_model.set_number_allocator(allocator)

        self.select(0, 0, 0, 3)
        first = self.model.add_from_selection()
        self.select(1, 0, 1, 3)
        second = self.model.add_from_selection()
        other_buffer.select_range(other_buffer.get_start_iter(),
                                  other_buffer.get_iter_at_offset(5))
        third = other_model.add_from_selection()

        self.assertEqual((first['number'], second['number'], third['number']),
                         (4, 9, 12))
        self.assertEqual((first['id'], second['id'], third['id']), (1, 2, 1))
        self.model.remove(first['id'])
        self.assertEqual((second['number'], third['number']), (9, 12))
        self.model.clear()
        self.assertEqual(self.model._next_number, 10)

    def test_allocated_number_is_visible_in_change_notification(self):
        self.model.set_number_allocator(lambda: 7)
        observed = []
        self.model.connect('annotations_changed',
                           lambda model: observed.append(model.get_number(model.get_all()[0])))
        self.select(0, 0, 0, 3)
        annotation = self.model.add_from_selection()
        self.assertEqual(annotation['number'], 7)
        self.assertEqual(observed, [7])

    def test_remove_does_not_renumber_remaining_annotations(self):
        annotations = []
        for line in range(3):
            self.select(line, 0, line, 3)
            annotations.append(self.model.add_from_selection())

        self.model.remove(annotations[0]['id'])

        self.assertEqual([item['number'] for item in self.model.get_all()], [2, 3])
        self.assertEqual([item['number'] for item in annotations[1:]], [2, 3])

    def test_tooltip_contains_number_request_lines_and_snippet(self):
        self.model.set_number_allocator(lambda: 7)
        self.select(1, 0, 1, 3)
        annotation = self.model.add_from_selection('make it clear', 'Explain')
        with patch('builtins._', lambda text: text, create=True):
            tooltip = self.model.get_tooltip_text(annotation)
        self.assertIn('AI Annotation 7', tooltip)
        self.assertIn('lines 2', tooltip)
        self.assertIn('Explain · make it clear', tooltip)
        self.assertIn('two', tooltip)

    def test_images_are_stored_updated_and_persisted(self):
        self.select(1, 0, 1, 3)
        images = [{'path': '/tmp/a.png', 'kind': 'file', 'name': 'a.png'}]
        annotation = self.model.add_from_selection(
            'look', 'Explain', images=images)
        self.assertEqual(annotation['images'], images)
        with patch('builtins._', lambda text: text, create=True):
            tooltip = self.model.get_tooltip_text(annotation)
        self.assertIn('1 attached image', tooltip)
        self.model.update(annotation['id'], images=[])
        self.assertEqual(annotation['images'], [])
        self.model.update(annotation['id'], images=images)
        data = self.model.get_data_for_persistence()
        self.assertEqual(data[0]['images'], images)
        snapshot = self.model.snapshot_for_undo(annotation['id'])
        self.assertEqual(snapshot['images'], images)
        self.model.remove(annotation['id'])
        restored = self.model.restore(snapshot)
        self.assertEqual(restored['images'], images)

    def test_pdf_anchor_is_copied_into_annotation(self):
        self.select(0, 0, 0, 3)
        anchor = {'filename': '/p/main.pdf', 'pdf_version': 3,
                  'page': 0, 'rect': (10.0, 20.0, 30.0, 40.0)}
        annotation = self.model.add_from_selection(pdf_anchor=anchor)
        anchor['page'] = 9
        self.assertEqual(annotation['pdf_anchor']['page'], 0)
        self.assertEqual(annotation['pdf_anchor']['rect'],
                         (10.0, 20.0, 30.0, 40.0))

    def test_badge_label_uses_passthrough_and_compact_css_size(self):
        display = Gdk.Display.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_path(os.path.join(REPO, 'data/resources/style_gtk.css'))
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display,
                        display, provider)
        label = Gtk.Label(label='7')
        label.add_css_class('ai-annotation-badge')
        label.set_can_target(False)
        label.set_size_request(20, 20)
        with patch('builtins._', lambda text: text, create=True):
            label.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('AI Annotation {number}').format(number=7)])
        width = label.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        self.assertFalse(label.get_can_target())
        self.assertGreaterEqual(width, 20)
        self.assertEqual(label.get_size_request()[1], 20)

    def test_mark_sent_sets_visible_waiting_state(self):
        self.select(1, 0, 1, 3)
        annotation = self.model.add_from_selection('make clear', 'Explain')
        self.events.clear()
        self.model.mark_sent(annotation['id'])
        self.assertTrue(annotation['sent'])
        self.assertEqual(self.events, ['changed'])
        # 已发送批注进入 History：源码高亮随之移除。
        self.assertFalse(
            self.iter_at(1, 0).has_tag(self.model._tag))
        with patch('builtins._', lambda text: text, create=True):
            tooltip = self.model.get_tooltip_text(annotation)
        self.assertIn('Sent', tooltip)
        self.assertIn('waiting for the agent', tooltip)
        # 重复标记同一状态不重复发通知
        self.model.mark_sent(annotation['id'])
        self.assertEqual(self.events, ['changed'])

    def test_unsent_restores_annotation_highlight(self):
        self.select(1, 0, 1, 3)
        annotation = self.model.add_from_selection('note', 'Explain')
        self.model.mark_sent(annotation['id'], True)
        self.assertFalse(
            self.iter_at(1, 0).has_tag(self.model._tag))
        self.model.mark_sent(annotation['id'], False)
        self.assertTrue(
            self.iter_at(1, 0).has_tag(self.model._tag))

    def test_snapshot_restore_preserves_state_and_renumbers_anchor(self):
        self.model.set_number_allocator(lambda: 7)
        self.select(1, 0, 1, 3)  # "two"
        annotation = self.model.add_from_selection('keep', 'Improve writing')
        self.model.mark_sent(annotation['id'])
        snapshot = self.model.snapshot_for_undo(annotation['id'])
        self.assertIsNotNone(snapshot)
        self.model.remove(annotation['id'])
        self.assertEqual(self.model.get_all(), [])
        # 删除后在原位置上方插入一行：偏移失效，但文本仍唯一可重新定位。
        self.buffer.insert(self.buffer.get_start_iter(), 'inserted\n')
        restored = self.model.restore(snapshot)
        self.assertIsNotNone(restored)
        self.assertEqual(restored['number'], 7)
        self.assertEqual(restored['comment'], 'keep')
        self.assertEqual(restored['preset'], 'Improve writing')
        self.assertTrue(restored['sent'])
        # 恢复的 History 批注不重新高亮源码。
        self.assertFalse(
            self.iter_at(2, 0).has_tag(self.model._tag))
        self.assertEqual(self.model.get_line_range(restored), (3, 3))
        self.assertEqual(self.model.get_text(restored), 'two')

    def test_snapshot_missing_or_invalid_returns_none(self):
        self.assertIsNone(self.model.snapshot_for_undo(999))
        self.select(1, 0, 1, 3)
        annotation = self.model.add_from_selection()
        self.model.remove(annotation['id'])
        self.assertIsNone(self.model.snapshot_for_undo(annotation['id']))

    def test_persistence_roundtrip_restores_annotations(self):
        self.model.set_number_allocator(lambda: 5)
        self.select(1, 0, 2, 5)
        annotation = self.model.add_from_selection('note', 'Explain')
        self.model.mark_sent(annotation['id'])
        data = self.model.get_data_for_persistence()
        self.assertEqual(len(data), 1)
        entry = data[0]
        self.assertEqual(entry['number'], 5)
        self.assertEqual(entry['text'], 'two\nthree')
        self.assertEqual(entry['comment'], 'note')
        self.assertEqual(entry['preset'], 'Explain')
        self.assertTrue(entry['sent'])

        new_buffer = GtkSource.Buffer()
        new_buffer.set_text(self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), True))
        other = AiAnnotations(FakeDocument(new_buffer))
        self.addCleanup(other.shutdown)
        other.load_from_data(data)
        restored = other.get_all()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]['number'], 5)
        self.assertEqual(restored[0]['comment'], 'note')
        self.assertEqual(restored[0]['preset'], 'Explain')
        self.assertTrue(restored[0]['sent'])
        self.assertEqual(other.get_line_range(restored[0]), (2, 3))
        self.assertEqual(other.get_text(restored[0]), 'two\nthree')

    def test_persistence_waits_for_lazy_content_before_restore(self):
        new_buffer = GtkSource.Buffer()
        other_document = FakeDocument(new_buffer)
        other = AiAnnotations(other_document)
        self.addCleanup(other.shutdown)
        other_document._content_pending = True
        data = [{
            'number': 4, 'comment': 'later', 'preset': None, 'focus': None,
            'pdf_anchor': None, 'text': 'alpha', 'start_offset': 0,
            'end_offset': 5, 'sent': False,
        }]
        other.load_from_data(data)
        self.assertTrue(other.has_pending_restore())
        self.assertEqual(other.get_all(), [])
        # 编辑区尚未加载时保存，必须保留待恢复数据而不是写空列表。
        self.assertEqual(other.get_data_for_persistence()[0]['text'], 'alpha')
        new_buffer.set_text('alpha\nbeta\n')
        other.apply_pending_restore()
        self.assertFalse(other.has_pending_restore())
        restored = other.get_all()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]['comment'], 'later')
        self.assertEqual(other.get_line_range(restored[0]), (1, 1))

    def test_restore_rejects_stale_nonunique_text(self):
        snapshot = {
            'start_offset': 1, 'end_offset': 4, 'text': 'two',
            'comment': '', 'preset': None, 'focus': None, 'pdf_anchor': None,
            'number': 2, 'sent': False,
        }
        self.buffer.set_text('two\ntwo\n')
        self.assertIsNone(self.model.restore(snapshot))
        self.assertEqual(self.model.get_all(), [])

    def test_shutdown_clears_everything(self):
        self.select(0, 0, 0, 3)
        self.model.add_from_selection()
        self.model.shutdown()
        self.assertEqual(self.model.get_all(), [])
        # shutdown 后编辑不再触发清扫回调
        self.buffer.set_text('')
        pump()

    def test_deleted_preset_clears_reference_but_keeps_comment(self):
        presets = [{
            'id': 'preset-1', 'name': 'Review', 'instruction': 'Review.',
            'legacy_names': ['Review']}]
        settings = FakeSettings(presets)
        document = FakeDocument(self.buffer, settings)
        model = AiAnnotations(document)
        self.addCleanup(model.shutdown)
        self.select(1, 0, 1, 3)
        annotation = model.add_from_selection('keep this comment', 'preset-1')

        settings.presets = []
        settings.emit_presets_changed()

        self.assertIsNone(annotation['preset'])
        self.assertEqual(annotation['comment'], 'keep this comment')
        self.assertEqual(model.get_text(annotation), 'two')

    def test_renamed_preset_normalizes_legacy_reference_and_refreshes(self):
        presets = [{
            'id': 'preset-1', 'name': 'Review', 'instruction': 'Review.',
            'legacy_names': ['Review']}]
        settings = FakeSettings(presets)
        document = FakeDocument(self.buffer, settings)
        model = AiAnnotations(document)
        self.addCleanup(model.shutdown)
        self.select(1, 0, 1, 3)
        annotation = model.add_from_selection('', 'Review')

        presets[0]['name'] = 'Localized review'
        settings.emit_presets_changed()

        self.assertEqual(annotation['preset'], 'preset-1')
        with patch('builtins._', lambda text: text, create=True):
            tooltip = model.get_tooltip_text(annotation)
        self.assertIn('Localized review', tooltip)

    def test_pending_restore_uses_current_presets(self):
        settings = FakeSettings([])
        document = FakeDocument(self.buffer, settings)
        document._content_pending = True
        model = AiAnnotations(document)
        self.addCleanup(model.shutdown)
        model.load_from_data([{
            'number': 1, 'comment': 'pending', 'preset': 'gone',
            'text': 'two', 'start_offset': 4, 'end_offset': 7,
        }])
        self.assertEqual(model._pending_restore[0]['preset'], None)
        self.assertEqual(model._pending_restore[0]['comment'], 'pending')


if __name__ == '__main__':
    unittest.main()