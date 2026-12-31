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

"""批注 / 选区直发的统一发送控制器（AI 页与 win action 共用）。

流程与 build_log AI fix 一致：
  1. 全局开关检查；
  2. 涉及文档 save_to_disk（缓冲区=磁盘，行号才精确）；
  3. 发送时刻从批注 marks 现算行区间，组装 prompt（精度契约）；
  4. 信任目录门：未信任 → PreviewDialog 预览确认；已信任 → 直发；
  5. 执行：VTE 可用且偏好开启 → AgentSession.send（同一会话接续）；
     否则回退 agent_runner.run_headed 外部终端。剪贴板兜底恒开。
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib

from setzer.app.service_locator import ServiceLocator
from setzer.ai_fix import agent_runner
from setzer.ai_fix import agent_session as agent_session_module
from setzer.ai_fix import annotation_prompt_builder
from setzer.ai_fix.presets import (
    annotation_preset_instruction,
    canonical_annotation_preset_reference,
    direct_send_presets,
)
from setzer.ai_fix.prompt_builder import resolve_interpreter
from setzer.helpers import path as path_helpers, system_language


class AnnotationSender(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.settings = workspace.settings
        self._preview_dialog = None
        # 最近一次真正派发的 prompt 与对应批注入口，供「查看上次 prompt」
        # 与「重新发送」使用。
        self._last_prompt = None
        self._last_entries = []

    # ---- 公开入口 ----

    def send_annotations(self, entries, on_sent=None, all_done=None):
        '''批量发送批注。entries: [(document, annotation_dict), ...]。

        不同工作目录（或不同文档语言）的批注拆成独立批次依次发送，
        避免把 A 项目的摘录提到 B 项目的会话/工作目录里执行；前一批成功
        后才派发下一批，取消/失败则剩余批注保持待发送。

        on_sent: 首批发送成功后的终端落点回调。顶栏按钮要「侧栏没开就弹
        独立窗口」，与侧栏 Send All 的强开侧栏不同；省略时保持默认落点。
        all_done: 可选，全部批次成功投递并完成标记后的回调（用于跨项目
        同步已发送状态；部分批次失败/取消则不触发）。'''
        if not entries:
            self._toast(_('No annotations to send'))
            return
        if not self._check_enabled():
            return
        # 先保存所有涉及文档（去重），再提取行号——保证摘录与磁盘一致。
        documents = []
        for document, _ann in entries:
            if document not in documents:
                documents.append(document)
        for document in documents:
            if not self._save_document(document):
                return
        batches = []
        batch_by_key = {}
        for document, annotation in entries:
            entry_data = self._annotation_data(document, annotation)
            if entry_data is None:
                continue  # mark 已失效（如外部重载），跳过
            key = (document.get_dirname(), entry_data.get('language', 'latex'))
            batch = batch_by_key.get(key)
            if batch is None:
                batch = {
                    'document': document,
                    'data': [],
                    'entries': [],
                }
                batch_by_key[key] = batch
                batches.append(batch)
            batch['data'].append(entry_data)
            batch['entries'].append((document, annotation))
        if not batches:
            self._toast(_('No annotations to send'))
            return
        self._dispatch_batches(batches, 0, on_sent, all_done=all_done)

    def _dispatch_batches(self, batches, index, on_sent, all_done=None):
        '''发送第 index 批；成功后在空闲回调里接续下一批，末批成功调用 all_done。'''
        if index >= len(batches):
            return
        batch = batches[index]
        on_complete = None
        if index + 1 < len(batches):
            def on_complete():
                GLib.idle_add(self._next_batch_idle, batches, index + 1, on_sent, all_done)
        elif all_done is not None:
            on_complete = all_done
        self._send_data(
            batch['data'], batch['document'], batch['entries'],
            on_sent=on_sent if index == 0 else None,
            on_complete=on_complete)

    def _next_batch_idle(self, batches, index, on_sent, all_done=None):
        self._dispatch_batches(batches, index, on_sent, all_done=all_done)
        return False

    def send_selection(self, document, preset, comment='', images=None):
        '''单条直发：当前选区作为临时批注发送（不落批注模型）。'''
        if document is None:
            self._toast(_('No active document'))
            return
        if not self._check_enabled():
            return
        presets = self._direct_send_presets()
        preset = self._validated_direct_preset(presets, preset)
        if preset is None:
            return
        bounds = document.source_buffer.get_selection_bounds()
        if not bounds:
            self._toast(_('Select some text first'))
            return
        if not self._save_document(document):
            return
        start, end = bounds
        start_line = start.get_line()
        end_line = end.get_line()
        if end.get_line_offset() == 0 and end_line > start_line:
            end_line -= 1
        data = [{
            'filename': document.get_filename(),
            'start_line': start_line + 1,
            'end_line': end_line + 1,
            'text': document.source_buffer.get_text(start, end, False),
            'comment': comment,
            'preset': preset,
            'images': self._image_paths(images),
            'language': self._document_language(document),
        }]
        self._send_data(data, document, presets=presets)

    def send_mapped(self, document, mapping, preset, comment='', images=None):
        '''PDF 选区反查映射直发：整行/整块范围 + focus（不落批注模型）。

        mapping: {'filename', 'start_line', 'end_line', 'focus_text',
        'focus_kind'}（1-based）。document 须为映射目标文档（调用方已
        打开/激活）。
        '''
        if document is None:
            self._toast(_('No active document'))
            return
        if not self._check_enabled():
            return
        presets = self._direct_send_presets()
        preset = self._validated_direct_preset(presets, preset)
        if preset is None:
            return
        if not self._save_document(document):
            return
        buffer = document.source_buffer
        found_start, start = buffer.get_iter_at_line(mapping['start_line'] - 1)
        found_end, end = buffer.get_iter_at_line(mapping['end_line'] - 1)
        if not found_start or not found_end:
            self._toast(_('No annotations to send'))
            return
        end.forward_to_line_end()
        data = [{
            'filename': mapping['filename'],
            'start_line': mapping['start_line'],
            'end_line': mapping['end_line'],
            'text': buffer.get_text(start, end, False),
            'comment': comment,
            'preset': preset,
            'focus_text': mapping.get('focus_text', ''),
            'focus_kind': mapping.get('focus_kind', 'pdf-text'),
            'images': self._image_paths(images),
            'language': self._document_language(document),
        }]
        self._send_data(data, document, presets=presets)

    def _validated_direct_preset(self, presets, preset):
        '''直发必须解析到带指令的有效任务，绝不能回退成默认审阅改进。

        返回规范化后的稳定引用；普通批注的 None 不经过这里，仍表示
        Custom (No Preset)。只有用户额外 comment 也不能替代明确任务，
        避免调用方漏传 preset 时静默改变执行模式。
        '''
        reference = canonical_annotation_preset_reference(presets, preset)
        if (reference is None
                or not annotation_preset_instruction(presets, reference)):
            self._toast(_('The selected task is no longer available. Choose another task and try again.'))
            return None
        return reference

    def _direct_send_presets(self):
        '''直发任务目录：旧配置也补齐 Translate / Check only。'''
        saved = self.settings.get_value(
            'preferences', 'ai_annotation_presets') or []
        language = self.settings.get_value('preferences', 'language')
        if not language or language == system_language.SYSTEM:
            language = system_language.primary() or 'en'
        language_names = {
            'en': 'English',
            'zh': 'Chinese',
            'zh_CN': 'Simplified Chinese',
            'zh_TW': 'Traditional Chinese',
            'de': 'German',
            'es': 'Spanish',
            'fr': 'French',
            'it': 'Italian',
            'pt': 'Portuguese',
            'pt_BR': 'Brazilian Portuguese',
        }
        interface_language = language_names.get(language)
        if interface_language is None:
            base = language.split('_', 1)[0]
            interface_language = language_names.get(base, language)
        return direct_send_presets(
            saved, interface_language, include_missing_primary=False)

    def copy_prompt(self, entries):
        '''把批注对应的 prompt 复制到剪贴板（不发送、不保存文档、不移除批注）。

        不保存文档时摘录可能含未保存改动：上下文直接取各文档的编辑器
        缓冲区，preamble 也改称「当前编辑器内容」而不是「磁盘内容」。'''
        data = []
        document = None
        for document_entry, annotation in entries:
            entry_data = self._annotation_data(document_entry, annotation)
            if entry_data is not None:
                data.append(entry_data)
                if document is None:
                    document = document_entry
        if not data or document is None:
            self._toast(_('No annotations to send'))
            return
        cwd = document.get_dirname()
        if not cwd:
            self._toast(_('Please save the document first'))
            return
        presets = self.settings.get_value('preferences', 'ai_annotation_presets')
        language = data[0].get('language', self._document_language(document))
        prompt = annotation_prompt_builder.build_prompt_for_annotations(
            data, cwd,
            interpreter=self._resolve_engine(document, language),
            presets=presets, language=language, saved=False,
            source_lines=self._buffer_source_lines(entries))
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
        except Exception:
            pass
        self._toast(_('Copied to clipboard'))

    # ---- 上次发送 / 重发 ----

    def last_prompt(self):
        '''最近一次派发的 prompt；尚未发送过返回 None。'''
        return self._last_prompt

    def has_last_prompt(self):
        return bool(self._last_prompt)

    def can_resend(self):
        return bool(self._valid_last_entries())

    def resend_last(self):
        '''用当前批注内容重新发送上一次派发过的批注（mark 失效的跳过）。'''
        entries = self._valid_last_entries()
        if not entries:
            self._toast(_('No annotations to resend'))
            return
        self.send_annotations(entries)

    def _valid_last_entries(self):
        entries = []
        for document, annotation_id in self._last_entries:
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            getter = getattr(model, 'get_by_id', None)
            annotation = getter(annotation_id) if callable(getter) else None
            if annotation is None:
                continue
            if model.get_line_range(annotation) is None:
                continue
            entries.append((document, annotation))
        return entries

    # ---- 内部 ----

    def _annotation_data(self, document, annotation):
        '''单条批注 → prompt 数据块；模型缺失或 mark 失效返回 None。'''
        model = getattr(document, 'ai_annotations', None)
        if model is None:
            return None
        line_range = model.get_line_range(annotation)
        if line_range is None:
            return None
        return {
            'filename': document.get_filename(),
            'number': annotation.get('number', annotation.get('id')),
            'start_line': line_range[0],
            'end_line': line_range[1],
            'text': model.get_text(annotation),
            'comment': annotation.get('comment', ''),
            'preset': annotation.get('preset'),
            'focus_text': (annotation.get('focus') or {}).get('text', ''),
            'focus_kind': (annotation.get('focus') or {}).get('kind', 'pdf-text'),
            'images': self._image_paths(annotation.get('images')),
            'language': self._document_language(document),
        }

    @staticmethod
    def _image_paths(images):
        paths = []
        for item in images or ():
            if isinstance(item, dict):
                path = item.get('path')
            elif isinstance(item, str):
                path = item
            else:
                path = None
            if not isinstance(path, str) or not path or path in paths:
                continue
            paths.append(path)
            if len(paths) >= 4:
                break
        return paths

    def _document_language(self, document):
        language = getattr(document, 'language', None)
        if language == 'typst':
            return 'typst'
        if language == 'bibtex':
            return 'bibtex'
        return 'latex'

    def _resolve_engine(self, document, language):
        if language == 'typst':
            try:
                configured = self.settings.get_value('preferences', 'typst_executable')
            except Exception:
                configured = None
            return configured or 'typst'
        return resolve_interpreter(document)

    def _buffer_source_lines(self, entries):
        '''从各文档编辑器缓冲区取源码行（不读盘），键为绝对路径。'''
        lines = {}
        for document, _annotation in entries:
            filename = document.get_filename()
            if not filename or filename in lines:
                continue
            buffer = getattr(document, 'source_buffer', None)
            if buffer is None:
                continue
            try:
                start, end = buffer.get_start_iter(), buffer.get_end_iter()
                text = buffer.get_text(start, end, True)
                lines[filename] = text.splitlines(keepends=True)
            except Exception:
                continue
        return lines

    def _check_enabled(self):
        if not self.settings.get_value('preferences', 'ai_fix_enabled'):
            self._toast(_('AI agent is disabled. Enable it in Preferences → General → AI Settings.'))
            return False
        return True

    def _save_document(self, document):
        if document.get_filename() is None:
            self._toast(_('Please save the document first'))
            return False
        saved = bool(document.save_to_disk())
        # Diff 基线：发送前快照正文（保存成功才有意义——行号/内容一致）。
        # 失败（非 LaTeX / 开关关 / 快照写不了）不影响发送流程。
        if saved:
            self.workspace.snapshot_diff_baseline(document, source='ai')
        return saved

    def _send_data(self, data, document, sent_entries=None, on_sent=None,
                   on_complete=None, presets=None):
        '''sent_entries: 发送成功后标记为已发送的 [(document, annotation)]；
        选区直发（不落模型）传 None。on_sent 见 send_annotations；
        on_complete 在本批成功派发后调用（多目录批次接续）。
        presets 仅由直发传入合并后的任务目录，批注批次仍读常规设置。'''
        cwd = document.get_dirname()
        if not cwd:
            self._toast(_('Please save the document first'))
            return
        if presets is None:
            presets = self.settings.get_value(
                'preferences', 'ai_annotation_presets')
        language = (data[0].get('language') if data else None) \
            or self._document_language(document)
        prompt = annotation_prompt_builder.build_prompt_for_annotations(
            data, cwd, interpreter=self._resolve_engine(document, language),
            presets=presets, language=language)

        # 批注发送使用独立授权：编译修复时的“不再询问”不能自动放行这里。
        # 项目根只用于信任记录；Agent 仍在该批注文档所在目录执行。
        trust_root = cwd
        resolver = getattr(self.workspace, 'get_trust_project_dir', None)
        if callable(resolver):
            build_log = getattr(self.workspace, 'build_log', None)
            build_document = getattr(build_log, 'document', None)
            resolved_root = resolver(
                document, build_document=build_document)
            if isinstance(resolved_root, str) and resolved_root:
                trust_root = resolved_root
        trusted_dirs = self.settings.get_value(
            'preferences', 'ai_fix_annotation_trusted_dirs') or []
        if path_helpers.is_location_trusted(trusted_dirs, cwd, trust_root):
            self._execute(prompt, cwd, document, sent_entries, on_sent=on_sent,
                          on_complete=on_complete)
            return

        agent_runner._ = _
        tool_config = self._tool_config()
        dialog = self._get_preview_dialog()
        dialog.present_for(
            parent=ServiceLocator.get_main_window(),
            prompt=prompt,
            tool_name=(tool_config or {}).get('name', 'agent'),
            cwd=cwd,
            trust_root=trust_root,
            on_send_cb=lambda edited_prompt, dont_ask: self._on_send_confirmed(
                edited_prompt, dont_ask, cwd, document, sent_entries, on_sent,
                on_complete, trust_root=trust_root),
        )

    def _on_send_confirmed(self, prompt, dont_ask, cwd, document, sent_entries=None,
                           on_sent=None, on_complete=None, trust_root=None):
        if dont_ask:
            trusted = self.settings.get_value(
                'preferences', 'ai_fix_annotation_trusted_dirs') or []
            updated = path_helpers.add_trusted_location(
                trusted, trust_root or cwd)
            if updated != list(trusted):
                self.settings.set_value(
                    'preferences', 'ai_fix_annotation_trusted_dirs', updated)
                self.settings.pickle()
                self._toast(_('Added to trusted projects'))
        self._execute(prompt, cwd, document, sent_entries, on_sent=on_sent,
                      on_complete=on_complete)

    def _tool_config(self):
        active = self.settings.get_value('preferences', 'ai_fix_active_tool')
        tools = self.settings.get_value('preferences', 'ai_fix_tools')
        return agent_runner.resolve_tool_config(tools, active)

    def _execute(self, prompt, cwd, document, sent_entries=None, on_sent=None,
                 on_complete=None):
        tool_config = self._tool_config()
        if tool_config is None:
            self._toast(_('No agent tool configured. Add one in Preferences → General → AI Settings.'))
            return

        self._last_prompt = prompt
        self._last_entries = [
            (entry_document, annotation['id'])
            for entry_document, annotation in (sent_entries or [])
        ]

        embedded = (agent_session_module.VTE_AVAILABLE
                    and self.settings.get_value('preferences', 'ai_fix_embedded_terminal'))
        if embedded:
            agent_session_module._ = _
            session = self.workspace.get_agent_session(cwd)

            def on_done(success, msg, _session_used):
                if success:
                    # 已投递≠已完成：保留批注并标记为已发送/等待处理，不再发送即删除。
                    self._mark_sent(sent_entries)
                    # 让用户看到终端：默认切到侧栏 AI 页并切到终端档；已弹出则抬起
                    # 独立窗口。调用方给了 on_sent 就按它自己的落点规则办（顶栏按钮
                    # 的规则是侧栏没开时弹独立窗口）。
                    if on_sent is not None:
                        on_sent()
                    else:
                        self.workspace.set_show_ai_agent(True)
                        self.workspace.reveal_agent_terminal()
                    if on_complete is not None:
                        on_complete()
                self._toast(msg)

            from setzer.ai_fix.agent_sessions import send_with_tool_confirmation
            send_with_tool_confirmation(session, prompt, cwd, on_done=on_done)
            return

        # 外部终端：优先复用 workspace 级持久 PTY Agent 会话（跨入口共用同一 CLI）。
        terminal_cmd = self.settings.get_value('preferences', 'ai_fix_terminal_cmd') or None
        from setzer.ai_fix.agent_sessions import send_external_prompt

        def on_external_done(success, msg, _session_used):
            if success:
                self._mark_sent(sent_entries)
                if on_complete is not None:
                    on_complete()
            self._toast(msg)

        if send_external_prompt(
                self.workspace, tool_config, prompt, cwd,
                filename=document.get_filename(), settings=self.settings,
                terminal_cmd=terminal_cmd, on_done=on_external_done):
            return

        # 回退：外部终端（每次新窗）+ 剪贴板兜底（恒开，不依赖模板）。
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
        except Exception:
            pass
        agent_runner._ = _
        success, msg = agent_runner.run_headed(
            tool_config, prompt, cwd, document.get_filename(), terminal_cmd=terminal_cmd)
        if success:
            self._mark_sent(sent_entries)
            if on_complete is not None:
                on_complete()
        self._toast(msg)

    def _mark_sent(self, sent_entries):
        '''发送成功：标记为已发送/等待处理；失败/取消则保持未发送。'''
        for document, annotation in (sent_entries or []):
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            mark_sent = getattr(model, 'mark_sent', None)
            if callable(mark_sent):
                mark_sent(annotation['id'], True)
                continue
            if isinstance(annotation, dict):
                annotation['sent'] = True
            notify = getattr(model, '_notify_annotations_changed', None)
            if callable(notify):
                notify()

    def _get_preview_dialog(self):
        if self._preview_dialog is None:
            from setzer.ai_fix.preview_dialog import PreviewDialog
            self._preview_dialog = PreviewDialog(ServiceLocator.get_main_window())
        return self._preview_dialog

    def _toast(self, message):
        if not message:
            return
        try:
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'toast_overlay'):
                main_window.toast_overlay.add_toast(Adw.Toast.new(message))
        except Exception:
            pass