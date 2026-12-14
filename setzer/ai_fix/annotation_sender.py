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

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk

from setzer.app.service_locator import ServiceLocator
from setzer.ai_fix import agent_runner
from setzer.ai_fix import agent_session as agent_session_module
from setzer.ai_fix import annotation_prompt_builder
from setzer.ai_fix.prompt_builder import resolve_interpreter


class AnnotationSender(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.settings = workspace.settings
        self._preview_dialog = None
        # 直发选区时的默认预制提示词（AI 页工具栏下拉同步）。
        self.default_preset = None

    # ---- 公开入口 ----

    def send_annotations(self, entries, on_sent=None):
        '''批量发送批注。entries: [(document, annotation_dict), ...]。

        on_sent: 发送成功后的终端落点回调。顶栏按钮要「侧栏没开就弹独立窗口」，
        与侧栏 Send All 的强开侧栏不同；省略时保持默认落点。'''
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
        data = []
        sent_entries = []
        for document, annotation in entries:
            entry_data = self._annotation_data(document, annotation)
            if entry_data is None:
                continue  # mark 已失效（如外部重载），跳过
            data.append(entry_data)
            sent_entries.append((document, annotation))
        if not data:
            self._toast(_('No annotations to send'))
            return
        self._send_data(data, documents[0], sent_entries, on_sent=on_sent)

    def send_selection(self, document, comment='', preset=None):
        '''单条直发：当前选区作为临时批注发送（不落批注模型）。'''
        if document is None:
            self._toast(_('No active document'))
            return
        if not self._check_enabled():
            return
        bounds = document.source_buffer.get_selection_bounds()
        if not bounds:
            self._toast(_('Select some text first'))
            return
        if not self._save_document(document):
            return
        if preset is None:
            preset = self.default_preset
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
        }]
        self._send_data(data, document)

    def send_mapped(self, document, mapping, comment='', preset=None):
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
        if not self._save_document(document):
            return
        if preset is None:
            preset = self.default_preset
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
        }]
        self._send_data(data, document)

    def copy_prompt(self, entries):
        '''把批注对应的 prompt 复制到剪贴板（不发送、不保存文档、不移除批注）。'''
        data = []
        for document, annotation in entries:
            entry_data = self._annotation_data(document, annotation)
            if entry_data is not None:
                data.append(entry_data)
        if not data:
            self._toast(_('No annotations to send'))
            return
        document = entries[0][0]
        cwd = document.get_dirname()
        if not cwd:
            self._toast(_('Please save the document first'))
            return
        presets = self.settings.get_value('preferences', 'ai_annotation_presets')
        prompt = annotation_prompt_builder.build_prompt_for_annotations(
            data, cwd, interpreter=resolve_interpreter(document), presets=presets)
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
        except Exception:
            pass
        self._toast(_('Copied to clipboard'))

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
        }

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

    def _send_data(self, data, document, sent_entries=None, on_sent=None):
        '''sent_entries: 成功发送后需从批注模型移除的 [(document, annotation)]；
        选区直发（不落模型）传 None。on_sent 见 send_annotations。'''
        cwd = document.get_dirname()
        if not cwd:
            self._toast(_('Please save the document first'))
            return
        presets = self.settings.get_value('preferences', 'ai_annotation_presets')
        prompt = annotation_prompt_builder.build_prompt_for_annotations(
            data, cwd, interpreter=resolve_interpreter(document), presets=presets)

        # 批注发送使用独立授权：编译修复时的“不再询问”不能自动放行这里。
        trusted_dirs = self.settings.get_value(
            'preferences', 'ai_fix_annotation_trusted_dirs') or []
        cwd_real = os.path.realpath(cwd)
        trusted_real = {os.path.realpath(d) for d in trusted_dirs}
        if cwd_real in trusted_real:
            self._execute(prompt, cwd, document, sent_entries, on_sent=on_sent)
            return

        agent_runner._ = _
        tool_config = self._tool_config()
        dialog = self._get_preview_dialog()
        dialog.present_for(
            parent=ServiceLocator.get_main_window(),
            prompt=prompt,
            tool_name=(tool_config or {}).get('name', 'agent'),
            cwd=cwd,
            on_send_cb=lambda edited_prompt, dont_ask: self._on_send_confirmed(
                edited_prompt, dont_ask, cwd, document, sent_entries, on_sent),
        )

    def _on_send_confirmed(self, prompt, dont_ask, cwd, document, sent_entries=None,
                           on_sent=None):
        if dont_ask:
            trusted = self.settings.get_value(
                'preferences', 'ai_fix_annotation_trusted_dirs') or []
            cwd_real = os.path.realpath(cwd)
            trusted_real = {os.path.realpath(d) for d in trusted}
            if cwd_real not in trusted_real:
                trusted = list(trusted) + [cwd_real]
                self.settings.set_value(
                    'preferences', 'ai_fix_annotation_trusted_dirs', trusted)
                self.settings.pickle()
                self._toast(_('Added to trusted directories'))
        self._execute(prompt, cwd, document, sent_entries, on_sent=on_sent)

    def _tool_config(self):
        active = self.settings.get_value('preferences', 'ai_fix_active_tool')
        tools = self.settings.get_value('preferences', 'ai_fix_tools')
        return agent_runner.resolve_tool_config(tools, active)

    def _execute(self, prompt, cwd, document, sent_entries=None, on_sent=None):
        tool_config = self._tool_config()
        if tool_config is None:
            self._toast(_('No agent tool configured. Add one in Preferences → General → AI Settings.'))
            return

        embedded = (agent_session_module.VTE_AVAILABLE
                    and self.settings.get_value('preferences', 'ai_fix_embedded_terminal'))
        if embedded:
            agent_session_module._ = _
            session = self.workspace.get_agent_session(cwd)

            def on_done(success, msg, _session_used):
                if success:
                    # 发送成功：批注已完成使命，从列表移除（annotations_changed
                    # 信号自动触发 AI 页重建）。
                    self._remove_sent(sent_entries)
                    # 让用户看到终端：默认切到侧栏 AI 页并切到终端档；已弹出则抬起
                    # 独立窗口。调用方给了 on_sent 就按它自己的落点规则办（顶栏按钮
                    # 的规则是侧栏没开时弹独立窗口）。
                    if on_sent is not None:
                        on_sent()
                    else:
                        self.workspace.set_show_ai_agent(True)
                        self.workspace.reveal_agent_terminal()
                self._toast(msg)

            from setzer.ai_fix.agent_sessions import send_with_tool_confirmation
            send_with_tool_confirmation(session, prompt, cwd, on_done=on_done)
            return

        # 回退：外部终端（每次新窗）+ 剪贴板兜底（恒开，不依赖模板）。
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
        except Exception:
            pass
        agent_runner._ = _
        terminal_cmd = self.settings.get_value('preferences', 'ai_fix_terminal_cmd') or None
        success, msg = agent_runner.run_headed(
            tool_config, prompt, cwd, document.get_filename(), terminal_cmd=terminal_cmd)
        if success:
            self._remove_sent(sent_entries)
        self._toast(msg)

    def _remove_sent(self, sent_entries):
        '''发送成功后移除已发出的批注；失败/取消则保留供重试。'''
        for document, annotation in (sent_entries or []):
            model = getattr(document, 'ai_annotations', None)
            if model is not None:
                model.remove(annotation['id'])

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