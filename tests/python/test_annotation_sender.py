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

'''AnnotationSender 发送后批注移除测试。

契约：发送成功（内嵌会话 / 外部终端）→ 已发出的批注从模型移除；
发送失败 / 预览取消 → 保留供重试。mark 失效的批注不进入发送集合，
也不得被移除。
'''

import builtins
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

from setzer.ai_fix import annotation_sender as sender_module
from setzer.ai_fix.annotation_sender import AnnotationSender


class FakeSettings:
    def __init__(self, values):
        self.values = values

    def get_value(self, section, key):
        return self.values.get(key)

    def set_value(self, section, key, value):
        self.values[key] = value

    def pickle(self):
        pass


class FakeModel:
    def __init__(self, annotations, invalid_ids=()):
        self.annotations = annotations
        self.invalid_ids = set(invalid_ids)
        self.removed = []
        self.marked = []

    def get_line_range(self, annotation):
        if annotation['id'] in self.invalid_ids:
            return None
        return (1, 2)

    def get_text(self, annotation):
        return 'snippet'

    def get_by_id(self, annotation_id):
        for annotation in self.annotations:
            if annotation.get('id') == annotation_id:
                return annotation
        return None

    def mark_sent(self, annotation_id, sent=True):
        self.marked.append((annotation_id, sent))
        annotation = self.get_by_id(annotation_id)
        if annotation is not None:
            annotation['sent'] = sent

    def remove(self, annotation_id):
        self.removed.append(annotation_id)


class FakeDocument:
    def __init__(self, model, directory='/tmp', filename=None, language='latex'):
        self.ai_annotations = model
        self.saved = 0
        self.directory = directory
        self.filename = filename or (directory.rstrip('/') + '/doc.tex')
        self.language = language

    def get_filename(self):
        return self.filename

    def get_dirname(self):
        return self.directory

    def save_to_disk(self):
        self.saved += 1
        return True


def make_sender(embedded=True, send_success=True, trusted=None):
    from setzer.ai_fix.presets import default_annotation_presets
    session = mock.Mock()
    session.send.return_value = (send_success, 'msg')
    workspace = mock.Mock()
    workspace.settings = FakeSettings({
        'ai_fix_enabled': True,
        'ai_fix_embedded_terminal': embedded,
        # 批注直发的信任键独立于编译修复（报告 #9）：本用例只覆盖批注路径。
        'ai_fix_annotation_trusted_dirs': ['/tmp'] if trusted is None else trusted,
        'ai_annotation_presets': default_annotation_presets(),
        'language': 'en',
        'ai_fix_active_tool': 'opencode',
        'ai_fix_tools': [{'name': 'opencode', 'executable': 'opencode'}],
    })
    workspace.get_agent_session.return_value = session
    workspace.get_trust_project_dir.side_effect = (
        lambda document, build_document=None: document.directory)
    sender = AnnotationSender(workspace)
    sender._toast = mock.Mock()
    return sender, session


class MarkSentTest(unittest.TestCase):

    def test_mark_sent_marks_each_entry_without_removing(self):
        sender, _session = make_sender()
        model = FakeModel([])
        document = FakeDocument(model)
        sender._mark_sent([(document, {'id': 'a'}), (document, {'id': 'b'})])
        self.assertEqual(model.marked, [('a', True), ('b', True)])
        self.assertEqual(model.removed, [])

    def test_mark_sent_none_is_noop(self):
        sender, _session = make_sender()
        sender._mark_sent(None)  # 选区直发路径：无批注可标记


class ExecuteSentStateTest(unittest.TestCase):

    def test_embedded_success_marks_sent(self):
        sender, session = make_sender(embedded=True, send_success=True)
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender._execute('prompt', '/tmp', document, [(document, model.annotations[0])])
        session.send.assert_called_once()
        self.assertEqual(model.marked, [('a', True)])
        self.assertTrue(model.annotations[0]['sent'])
        self.assertEqual(model.removed, [])

    def test_embedded_failure_keeps_unsent(self):
        sender, _session = make_sender(embedded=True, send_success=False)
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender._execute('prompt', '/tmp', document, [(document, model.annotations[0])])
        self.assertEqual(model.marked, [])
        self.assertFalse(model.annotations[0].get('sent', False))

    def test_external_success_marks_sent(self):
        sender, _session = make_sender(embedded=False)
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', False), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}), \
                mock.patch.object(sender_module.agent_runner, 'run_headed',
                                  return_value=(True, 'ok')):
            sender._execute('prompt', '/tmp', document, [(document, model.annotations[0])])
        self.assertEqual(model.marked, [('a', True)])
        self.assertEqual(model.removed, [])

    def test_external_failure_keeps_unsent(self):
        sender, _session = make_sender(embedded=False)
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', False), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}), \
                mock.patch.object(sender_module.agent_runner, 'run_headed',
                                  return_value=(False, 'fail')):
            sender._execute('prompt', '/tmp', document, [(document, model.annotations[0])])
        self.assertEqual(model.marked, [])
        self.assertEqual(model.removed, [])


class CopyPromptTest(unittest.TestCase):

    def test_copy_prompt_copies_without_sending_or_removing(self):
        '''复制 prompt：上剪贴板，但不发送、不保存文档、不移除批注。'''
        model = FakeModel([{'id': 'a', 'comment': '', 'preset': None}])
        document = MappedDocument(model, ['unsaved editor line'])
        sender, session = make_sender()
        clipboard = mock.Mock()
        display = mock.Mock()
        display.get_clipboard.return_value = clipboard
        with mock.patch.object(sender_module, 'Gdk') as gdk, \
                mock.patch.object(sender_module, 'resolve_interpreter', return_value='pdflatex'):
            gdk.Display.get_default.return_value = display
            sender.copy_prompt([(document, {'id': 'a', 'comment': '', 'preset': None})])
        clipboard.set.assert_called_once()
        prompt = clipboard.set.call_args[0][0]
        self.assertIn('snippet', prompt)
        # 未保存场景：上下文来自编辑器缓冲区，preamble 不再声称磁盘内容。
        self.assertIn('unsaved editor line', prompt)
        self.assertIn('current editor contents', prompt)
        self.assertNotIn('saved immediately before', prompt)
        self.assertEqual(model.removed, [])
        self.assertEqual(model.marked, [])
        self.assertEqual(document.saved, 0)
        session.send.assert_not_called()

    def test_copy_prompt_invalid_mark_noop(self):
        model = FakeModel([{'id': 'dead'}], invalid_ids=('dead',))
        document = FakeDocument(model)
        sender, _session = make_sender()
        sender.copy_prompt([(document, {'id': 'dead'})])
        self.assertEqual(model.removed, [])


class SendAnnotationsPlumbingTest(unittest.TestCase):

    def test_sent_entries_exclude_invalid_marks(self):
        '''mark 失效的批注不发送也不移除；有效批注随路传到 _send_data。'''
        model = FakeModel([{'id': 'ok'}, {'id': 'dead'}], invalid_ids=('dead',))
        document = FakeDocument(model)
        sender, _session = make_sender()
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_annotations([(document, {'id': 'ok'}), (document, {'id': 'dead'})])
        send_data.assert_called_once()
        _data, _doc, sent_entries = send_data.call_args[0]
        self.assertEqual([ann['id'] for _d, ann in sent_entries], ['ok'])


class FakeIter:
    def __init__(self, buffer, line):
        self.buffer = buffer
        self.line = line

    def forward_to_line_end(self):
        pass  # get_text 按整行拼接，无需偏移


class FakeBuffer:
    '''get_iter_at_line/get_text 的最小替身（行内容不带换行符）。'''

    def __init__(self, lines):
        self.lines = lines

    def get_iter_at_line(self, line):
        if 0 <= line < len(self.lines):
            return True, FakeIter(self, line)
        return False, None

    def get_start_iter(self):
        return FakeIter(self, 0)

    def get_end_iter(self):
        return FakeIter(self, len(self.lines) - 1)

    def get_text(self, start, end, include_hidden):
        return '\n'.join(self.lines[start.line:end.line + 1])


class MappedDocument(FakeDocument):
    def __init__(self, model, lines):
        super().__init__(model)
        self.source_buffer = FakeBuffer(lines)


MAPPING = {'filename': '/tmp/doc.tex', 'start_line': 1, 'end_line': 2,
           'focus_text': 'beta', 'focus_kind': 'source'}


class SendMappedTest(unittest.TestCase):
    '''PDF 选区映射直发：整行/整块 verbatim + focus 透传，不落批注模型。'''

    def test_data_covers_whole_range_with_focus(self):
        model = FakeModel([])
        document = MappedDocument(model, ['alpha beta', 'second line', 'third'])
        sender, _session = make_sender()
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(document, MAPPING, comment='fix', preset='Explain')
        send_data.assert_called_once()
        data, doc = send_data.call_args[0]
        self.assertEqual(len(send_data.call_args[0]), 2)  # 无 sent_entries
        self.assertIs(doc, document)
        self.assertEqual(data[0]['text'], 'alpha beta\nsecond line')
        self.assertEqual(data[0]['start_line'], 1)
        self.assertEqual(data[0]['end_line'], 2)
        self.assertEqual(data[0]['focus_text'], 'beta')
        self.assertEqual(data[0]['focus_kind'], 'source')
        self.assertEqual(data[0]['comment'], 'fix')
        self.assertEqual(data[0]['preset'], 'explain')
        self.assertEqual(document.saved, 1)
        self.assertEqual(model.removed, [])

    def test_explicit_preset_and_merged_catalog_are_passed_to_prompt(self):
        from setzer.ai_fix.presets import default_annotation_presets
        document = MappedDocument(FakeModel([]), ['alpha beta', 'second line'])
        sender, _session = make_sender()
        sender.settings.values['ai_annotation_presets'] = default_annotation_presets()
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(document, MAPPING, preset='Explain')
        self.assertEqual(send_data.call_args[0][0][0]['preset'], 'explain')
        presets = send_data.call_args.kwargs['presets']
        names = [preset['name'] for preset in presets]
        self.assertEqual(names[:4], [
            'Improve writing', 'Explain', 'Translate', 'Check only'])

    def test_disabled_does_not_send(self):
        document = MappedDocument(FakeModel([]), ['alpha beta'])
        sender, _session = make_sender()
        sender.settings.values['ai_fix_enabled'] = False
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(document, MAPPING, preset='Explain')
        send_data.assert_not_called()
        self.assertEqual(document.saved, 0)

    def test_out_of_range_lines_do_not_send(self):
        document = MappedDocument(FakeModel([]), ['alpha beta'])
        sender, _session = make_sender()
        mapping = dict(MAPPING, end_line=99)
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(document, mapping, preset='Explain')
        send_data.assert_not_called()

    def test_none_document_does_not_send(self):
        sender, _session = make_sender()
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(None, MAPPING, preset='Explain')
        send_data.assert_not_called()

    def test_missing_or_unknown_preset_aborts_before_save_and_send(self):
        for preset in (None, '', 'Deleted task'):
            with self.subTest(preset=preset):
                document = MappedDocument(FakeModel([]), ['alpha beta'])
                sender, _session = make_sender()
                with mock.patch.object(sender, '_send_data') as send_data:
                    sender.send_mapped(document, MAPPING, preset=preset)
                send_data.assert_not_called()
                self.assertEqual(document.saved, 0)
                sender._toast.assert_called_once_with(
                    'The selected task is no longer available. '
                    'Choose another task and try again.')

    def test_legacy_name_is_canonicalized_before_sending(self):
        document = MappedDocument(FakeModel([]), ['alpha beta', 'second line'])
        sender, _session = make_sender()
        sender.settings.values['ai_annotation_presets'] = [{
            'id': 'stable-explain', 'name': 'Explanation',
            'legacy_names': ['Explain'],
            'instruction': 'Explain in chat only.', 'read_only': True}]
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_mapped(document, MAPPING, preset='Explain')
        self.assertEqual(
            send_data.call_args[0][0][0]['preset'], 'stable-explain')

    def test_success_sends_without_model_removal(self):
        '''直发不落模型：成功/失败都不存在批注移除。'''
        model = FakeModel([])
        document = MappedDocument(model, ['alpha beta', 'second line'])
        sender, session = make_sender(embedded=True, send_success=True)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}), \
                mock.patch.object(sender_module, 'resolve_interpreter', return_value='pdflatex'):
            sender.send_mapped(document, MAPPING, preset='Improve writing')
        session.send.assert_called_once()
        prompt = session.send.call_args[0][0]
        self.assertIn('    1: alpha beta\n    2: second line', prompt)
        self.assertIn('Specifically highlighted:', prompt)
        self.assertEqual(model.removed, [])

    def test_failure_keeps_model_untouched(self):
        model = FakeModel([])
        document = MappedDocument(model, ['alpha beta', 'second line'])
        sender, _session = make_sender(embedded=True, send_success=False)
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}), \
                mock.patch.object(sender_module, 'resolve_interpreter', return_value='pdflatex'):
            sender.send_mapped(document, MAPPING, preset='Improve writing')
        self.assertEqual(model.removed, [])


class SendSelectionValidationTest(unittest.TestCase):

    def test_invalid_preset_aborts_before_reading_selection_or_saving(self):
        document = MappedDocument(FakeModel([]), ['alpha beta'])
        document.source_buffer.get_selection_bounds = mock.Mock(return_value=())
        sender, _session = make_sender()
        with mock.patch.object(sender, '_send_data') as send_data:
            sender.send_selection(document, preset=None)
        document.source_buffer.get_selection_bounds.assert_not_called()
        self.assertEqual(document.saved, 0)
        send_data.assert_not_called()


class DirectSendCatalogTest(unittest.TestCase):

    def test_explicit_interface_language_is_used_for_translation(self):
        sender, _session = make_sender()
        sender.settings.values['language'] = 'zh_CN'
        presets = sender._direct_send_presets()
        translate = next(preset for preset in presets if preset['name'] == 'Translate')
        self.assertIn('into Simplified Chinese.', translate['instruction'])

    def test_system_language_is_used_for_translation(self):
        sender, _session = make_sender()
        sender.settings.values['language'] = 'system'
        with mock.patch.object(sender_module.system_language, 'primary',
                               return_value='de_DE'):
            presets = sender._direct_send_presets()
        translate = next(preset for preset in presets if preset['name'] == 'Translate')
        self.assertIn('into German.', translate['instruction'])


class BatchDispatchTest(unittest.TestCase):
    '''跨目录/跨语言拆分发送：失败不继续，全部失败保留未发送。'''

    def _sync_idle(self):
        return mock.patch.object(
            sender_module.GLib, 'idle_add',
            side_effect=lambda fn, *args: (fn(*args), False)[1])

    def test_cross_directory_batches_are_separate_and_marked_on_success(self):
        sender, session = make_sender(
            embedded=True, send_success=True, trusted=['/tmp/a', '/tmp/b'])
        model_a = FakeModel([{'id': 'a'}])
        model_b = FakeModel([{'id': 'b'}])
        doc_a = FakeDocument(model_a, directory='/tmp/a')
        doc_b = FakeDocument(model_b, directory='/tmp/b')
        with self._sync_idle(), \
                mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender.send_annotations([
                (doc_a, model_a.annotations[0]),
                (doc_b, model_b.annotations[0]),
            ])
        self.assertEqual(session.send.call_count, 2)
        cwds = [call.args[0] for call in sender.workspace.get_agent_session.call_args_list]
        self.assertEqual(cwds, ['/tmp/a', '/tmp/b'])
        self.assertEqual(model_a.marked, [('a', True)])
        self.assertEqual(model_b.marked, [('b', True)])
        self.assertEqual(model_a.removed, [])
        self.assertEqual(model_b.removed, [])

    def test_multibatch_on_sent_first_batch_and_all_done_last_batch(self):
        sender, _session = make_sender(
            embedded=True, send_success=True, trusted=['/tmp/a', '/tmp/b'])
        model_a = FakeModel([{'id': 'a'}])
        model_b = FakeModel([{'id': 'b'}])
        doc_a = FakeDocument(model_a, directory='/tmp/a')
        doc_b = FakeDocument(model_b, directory='/tmp/b')
        events = []
        with self._sync_idle(), \
                mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender.send_annotations(
                [(doc_a, model_a.annotations[0]), (doc_b, model_b.annotations[0])],
                on_sent=lambda: events.append(('on_sent', list(model_b.marked))),
                all_done=lambda: events.append(('all_done', list(model_b.marked))))
        self.assertEqual(events[0], ('on_sent', []))
        self.assertEqual(events[-1], ('all_done', [('b', True)]))

    def test_multibatch_all_done_not_called_when_later_batch_fails(self):
        sender, _session = make_sender(
            embedded=True, send_success=True, trusted=['/tmp/a', '/tmp/b'])
        model_a = FakeModel([{'id': 'a'}])
        model_b = FakeModel([{'id': 'b'}])
        doc_a = FakeDocument(model_a, directory='/tmp/a')
        doc_b = FakeDocument(model_b, directory='/tmp/b')
        tool_calls = {'n': 0}

        def tool_config(*_args, **_kwargs):
            tool_calls['n'] += 1
            return {'name': 'opencode'} if tool_calls['n'] == 1 else None

        with self._sync_idle(), \
                mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', side_effect=tool_config):
            # 第一批成功，第二批通过 _tool_config=None 失败（不触发 on_complete）。
            sender.send_annotations(
                [(doc_a, model_a.annotations[0]), (doc_b, model_b.annotations[0])],
                all_done=lambda: self.fail('all_done must not fire on failed second batch'))
        self.assertGreaterEqual(tool_calls['n'], 2)
        self.assertEqual(model_a.marked, [('a', True)])
        self.assertEqual(model_b.marked, [])

    def test_failure_stops_before_next_batch(self):
        sender, session = make_sender(
            embedded=True, send_success=False, trusted=['/tmp/a', '/tmp/b'])
        model_a = FakeModel([{'id': 'a'}])
        model_b = FakeModel([{'id': 'b'}])
        doc_a = FakeDocument(model_a, directory='/tmp/a')
        doc_b = FakeDocument(model_b, directory='/tmp/b')
        with self._sync_idle(), \
                mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender.send_annotations([
                (doc_a, model_a.annotations[0]),
                (doc_b, model_b.annotations[0]),
            ])
        self.assertEqual(session.send.call_count, 1)
        self.assertEqual(model_a.marked, [])
        self.assertEqual(model_b.marked, [])

    def test_legacy_root_trust_skips_preview_for_chapter(self):
        sender, _session = make_sender(trusted=['/tmp/project'])
        sender.workspace.get_trust_project_dir.side_effect = None
        sender.workspace.get_trust_project_dir.return_value = '/tmp/project'
        preview = mock.Mock()
        sender._get_preview_dialog = lambda: preview
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model, directory='/tmp/project/chapters')
        with mock.patch.object(sender, '_execute') as execute, \
                mock.patch.object(
                    sender_module.annotation_prompt_builder,
                    'build_prompt_for_annotations', return_value='prompt'):
            sender._send_data([{'text': 'snippet'}], document)
        execute.assert_called_once()
        preview.present_for.assert_not_called()

    def test_confirm_records_project_root_without_changing_execution_cwd(self):
        sender, _session = make_sender(trusted=[])
        document = FakeDocument(FakeModel([]), directory='/tmp/project/chapters')
        with mock.patch.object(sender, '_execute') as execute:
            sender._on_send_confirmed(
                'prompt', True, '/tmp/project/chapters', document,
                trust_root='/tmp/project')
        trusted = sender.settings.get_value(
            'preferences', 'ai_fix_annotation_trusted_dirs')
        self.assertEqual(trusted, [{
            'path': os.path.realpath('/tmp/project'), 'recursive': False}])
        execute.assert_called_once_with(
            'prompt', '/tmp/project/chapters', document, None,
            on_sent=None, on_complete=None)

    def test_preview_cancel_does_not_mark_or_dispatch_next_batch(self):
        sender, session = make_sender(
            embedded=True, send_success=True, trusted=[])
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        preview = mock.Mock()
        sender._get_preview_dialog = lambda: preview
        with mock.patch.object(sender_module, 'ServiceLocator') as locator:
            locator.get_main_window.return_value = None
            sender.send_annotations([(document, model.annotations[0])])
        preview.present_for.assert_called_once()
        session.send.assert_not_called()
        self.assertEqual(model.marked, [])
        self.assertEqual(model.removed, [])

    def test_same_dir_different_language_splits_batches(self):
        sender, session = make_sender(embedded=True, send_success=True)
        model_tex = FakeModel([{'id': 'tex'}])
        model_typ = FakeModel([{'id': 'typ'}])
        doc_tex = FakeDocument(model_tex, language='latex')
        doc_typ = FakeDocument(model_typ, language='typst',
                               filename='/tmp/doc.typ')
        with self._sync_idle(), \
                mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}):
            sender.send_annotations([
                (doc_tex, model_tex.annotations[0]),
                (doc_typ, model_typ.annotations[0]),
            ])
        self.assertEqual(session.send.call_count, 2)
        self.assertEqual(model_tex.marked, [('tex', True)])
        self.assertEqual(model_typ.marked, [('typ', True)])


class LastPromptResendTest(unittest.TestCase):

    def test_success_records_prompt_and_resend_uses_current_content(self):
        sender, session = make_sender(embedded=True, send_success=True)
        model = FakeModel([{'id': 'a', 'comment': '', 'preset': None}])
        document = MappedDocument(model, ['alpha beta'])
        with mock.patch.object(sender_module.agent_session_module, 'VTE_AVAILABLE', True), \
                mock.patch.object(sender, '_tool_config', return_value={'name': 'opencode'}), \
                mock.patch.object(sender_module, 'resolve_interpreter', return_value='pdflatex'):
            sender.send_annotations([(document, model.annotations[0])])
        self.assertTrue(sender.has_last_prompt())
        self.assertIn('snippet', sender.last_prompt())
        self.assertTrue(sender.can_resend())
        model.get_text = lambda annotation: 'new snippet'
        with mock.patch.object(sender, 'send_annotations') as send:
            sender.resend_last()
        send.assert_called_once()
        entries = send.call_args.args[0]
        self.assertEqual(len(entries), 1)
        self.assertIs(entries[0][0], document)
        self.assertIs(entries[0][1], model.annotations[0])

    def test_invalid_last_entry_cannot_resend(self):
        sender, _session = make_sender()
        model = FakeModel([{'id': 'dead'}], invalid_ids=('dead',))
        document = FakeDocument(model)
        sender._last_entries = [(document, 'dead')]
        self.assertFalse(sender.can_resend())
        sender.resend_last()
        self.assertFalse(sender.has_last_prompt())


class AnnotationDataFocusTest(unittest.TestCase):

    def test_focus_passed_through(self):
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        sender, _session = make_sender()
        annotation = {'id': 'a', 'number': 7, 'comment': 'c', 'preset': None,
                      'focus': {'text': 'E=mc^2', 'kind': 'source'}}
        data = sender._annotation_data(document, annotation)
        self.assertEqual(data['number'], 7)
        self.assertEqual(data['focus_text'], 'E=mc^2')
        self.assertEqual(data['focus_kind'], 'source')

    def test_missing_focus_defaults_empty_pdf_text(self):
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        sender, _session = make_sender()
        data = sender._annotation_data(document, {'id': 'a'})
        self.assertEqual(data['focus_text'], '')
        self.assertEqual(data['focus_kind'], 'pdf-text')

    def test_annotation_data_includes_attached_image_paths(self):
        model = FakeModel([{'id': 'a'}])
        document = FakeDocument(model)
        sender, _session = make_sender()
        annotation = {'id': 'a', 'images': [
            {'path': '/tmp/a.png', 'kind': 'file', 'name': 'a.png'},
            {'path': '/tmp/b.png', 'kind': 'pdf-region', 'name': 'b.png'},
        ]}
        data = sender._annotation_data(document, annotation)
        self.assertEqual(data['images'], ['/tmp/a.png', '/tmp/b.png'])

    def test_image_paths_accept_dicts_and_deduplicates(self):
        self.assertEqual(
            AnnotationSender._image_paths([
                {'path': '/tmp/a.png'}, '/tmp/a.png', '/tmp/b.png', None]),
            ['/tmp/a.png', '/tmp/b.png'])


if __name__ == '__main__':
    unittest.main()