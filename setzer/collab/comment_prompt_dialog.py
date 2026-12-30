# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''「Prompt from Comments」弹窗（对应 WebUI Comments 面板的 Prompt 对话框）。

从 Comments & Chat 窗口选中的评论线程生成提示词：可选用项目共享的提示词预设
（Y.Doc commentPrompts）、编辑指令模板、复制、发送到 Chat（@agent），或为每条
评论创建 AI 批注并交给宿主 AI。渲染规则见 comment_prompts.py。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.discuss_merge import accepts_keyword
from setzer.collab.comment_prompts import (
    DEFAULT_PROMPT_TEMPLATE, project_label_for_pair, render_comment_prompt,
    sort_comment_threads, threads_span_projects)
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import toast
from setzer.helpers.text_input_card import create_text_input_card


def _(s):
    import builtins
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


def _call_optional_project(func, *args, project_id=None, **kwargs):
    '''调用预设/聊天 API；旧桩不支持 project_id 关键字时自动省略（不重试已执行函数）。'''
    if project_id and accepts_keyword(func, 'project_id'):
        return func(*args, project_id=project_id, **kwargs)
    return func(*args, **kwargs)


class CommentPromptDialog(DialogView):
    '''选中评论 -> 预制提示词 -> 复制 / 发 Chat / 发 AI 批注。'''

    def __init__(self, main_window, session, threads):
        DialogView.__init__(self, main_window)
        self.set_content_width(UIZoomManager.scale_px(600))
        # 640：预设行、指令卡片、折叠预览与三枚操作按钮的自然高度
        self.set_content_height(UIZoomManager.scale_px(640))
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Prompt from Comments')))

        self._session = session
        self._threads = sort_comment_threads(threads)
        self._project = self._resolve_target_pid()
        self._preset_project_id = self._initial_preset_project_id() or self._project
        self._preset_project_ids = []
        self._syncing_preset_project = False
        self._presets = []
        self._current_preset_id = ''
        self._pending_select_name = None
        self._pending_reset_default = False
        self._syncing_preset = False
        self._loading_template = False
        self._last_preset_template = None
        self._closed = False

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_valign(Gtk.Align.START)
        margin = UIZoomManager.scale_px(12)
        content_box.set_margin_top(margin)
        content_box.set_margin_bottom(margin)
        content_box.set_margin_start(margin)
        content_box.set_margin_end(margin)
        content_box.set_spacing(UIZoomManager.scale_px(12))
        self.content_box = content_box

        intro = Gtk.Label(xalign=0)
        intro.set_wrap(True)
        intro.add_css_class('caption')
        intro.add_css_class('dimmed')
        intro.set_text(_('{count} selected comment(s) · {ids}').format(
            count=len(self._threads),
            ids=', '.join(str(thread.get('id') or '') for thread in self._threads)))
        content_box.append(intro)

        self.preset_group = Adw.PreferencesGroup()
        self.preset_group.set_title(_('Prompt Preset'))
        self.preset_list = self._boxed_list()
        self.preset_row = Adw.ComboRow()
        self.preset_row.set_title(_('Preset'))
        self.preset_row.set_subtitle(_('Shared with everyone in this project'))
        self.preset_row.connect('notify::selected', self._on_preset_row_selected)
        self.preset_list.append(self.preset_row)
        self.preset_project_row = Adw.ComboRow(
            title=_('Project'), subtitle=_('Shared project whose prompt presets are used'))
        self.preset_project_row.connect('notify::selected', self._on_preset_project_row_selected)
        self.preset_project_row.set_visible(False)
        self.preset_list.append(self.preset_project_row)
        self.name_row = Adw.EntryRow(title=_('New Preset Name'))
        self.name_row.connect('notify::text', self._on_name_changed)
        self.preset_list.append(self.name_row)
        self.preset_group.add(self.preset_list)
        content_box.append(self.preset_group)

        preset_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        preset_buttons.set_spacing(UIZoomManager.scale_px(8))
        self.save_preset_btn = Gtk.Button(label=_('Save Preset'))
        self.save_preset_btn.set_hexpand(True)
        self.save_preset_btn.connect('clicked', self._on_save_preset)
        self.delete_preset_btn = Gtk.Button(label=_('Delete Preset'))
        self.delete_preset_btn.set_hexpand(True)
        self.delete_preset_btn.connect('clicked', self._on_delete_preset)
        preset_buttons.append(self.save_preset_btn)
        preset_buttons.append(self.delete_preset_btn)
        content_box.append(preset_buttons)

        instruction_label = Gtk.Label(label=_('Instruction'), xalign=0)
        instruction_label.add_css_class('heading')
        content_box.append(instruction_label)

        self.template_view = Gtk.TextView()
        self.template_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.template_view.set_accepts_tab(False)
        self.template_buffer = self.template_view.get_buffer()
        self.template_buffer.set_text(DEFAULT_PROMPT_TEMPLATE)
        self.template_buffer.connect('changed', self._on_template_changed)
        self.template_card = create_text_input_card(
            self.template_view, min_height=100, max_height=170, hexpand=True)
        content_box.append(self.template_card)

        hint = Gtk.Label(xalign=0)
        hint.set_wrap(True)
        hint.add_css_class('caption')
        hint.add_css_class('dimmed')
        hint.set_text(_('Placeholders: {{comments}} (selected threads), {{project}}, {{count}}, {{ids}}, {{files}}. Without {{comments}}, the threads are appended at the end.'))
        content_box.append(hint)

        preview_group = Adw.PreferencesGroup()
        self.preview_list = self._boxed_list()
        self.preview_row = Adw.ExpanderRow(title=_('Preview Prompt'))
        self.preview_list.append(self.preview_row)
        preview_group.add(self.preview_list)
        content_box.append(preview_group)

        preview_view = Gtk.TextView()
        preview_view.set_editable(False)
        preview_view.set_cursor_visible(False)
        preview_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        preview_view.set_monospace(True)
        self.preview_buffer = preview_view.get_buffer()
        preview_card = create_text_input_card(
            preview_view, min_height=120, max_height=200, hexpand=True)
        preview_holder = Gtk.Box()
        preview_holder.set_hexpand(True)
        holder_margin = UIZoomManager.scale_px(12)
        preview_holder.set_margin_top(holder_margin)
        preview_holder.set_margin_bottom(holder_margin)
        preview_holder.set_margin_start(holder_margin)
        preview_holder.set_margin_end(holder_margin)
        preview_holder.append(preview_card)
        preview_list_row = Gtk.ListBoxRow()
        preview_list_row.set_activatable(False)
        preview_list_row.set_child(preview_holder)
        self.preview_row.add_row(preview_list_row)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        actions.set_spacing(UIZoomManager.scale_px(8))
        self.copy_btn = Gtk.Button(label=_('Copy'))
        self.copy_btn.set_hexpand(True)
        self.copy_btn.set_tooltip_text(_('Copy the prompt to the clipboard'))
        self.copy_btn.connect('clicked', self._on_copy_clicked)
        self.chat_btn = Gtk.Button(label=_('Send to Chat'))
        self.chat_btn.set_hexpand(True)
        self.chat_btn.set_tooltip_text(_('Send the prompt to the project chat, addressed to @agent'))
        self.chat_btn.connect('clicked', self._on_chat_clicked)
        self.ai_btn = Gtk.Button(label=_('Send to AI'))
        self.ai_btn.set_hexpand(True)
        self.ai_btn.add_css_class('suggested-action')
        self.ai_btn.set_tooltip_text(_('Create AI annotations for these comments and send them to the host AI'))
        self.ai_btn.connect('clicked', self._on_ai_clicked)
        actions.append(self.copy_btn)
        actions.append(self.chat_btn)
        actions.append(self.ai_btn)
        content_box.append(actions)

        clamp = Adw.Clamp()
        clamp.set_child(content_box)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(clamp)
        self.topbox.append(scrolled)

        self.connect('closed', self._on_closed)
        self.connect('map', self._on_map)
        session.connect_listener(self._on_session_changed)
        self._refresh_presets()
        self._update_preview()
        self._update_action_states()

    def _boxed_list(self):
        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        list_box.add_css_class('boxed-list')
        return list_box

    def _buffer_text(self):
        start, end = self.template_buffer.get_bounds()
        return self.template_buffer.get_text(start, end, False)

    def _load_template(self, text):
        self._loading_template = True
        try:
            self.template_buffer.set_text(text or '')
        finally:
            self._loading_template = False

    def _current_preset(self):
        for preset in self._presets:
            if preset.get('id') == self._current_preset_id:
                return preset
        return None

    def _shared_pairs(self):
        primary_id = str(getattr(self._session, 'project_id', '') or '') or 'project'
        pairs = [(primary_id, getattr(self._session, 'root_dir', '') or '')]
        for item in (getattr(self._session, 'shared_projects', None) or []):
            if isinstance(item, (tuple, list)) and len(item) >= 2 and item[0]:
                pid = str(item[0])
                if all(pid != p[0] for p in pairs):
                    pairs.append((pid, str(item[1] or '')))
        return pairs

    def _initial_preset_project_id(self):
        pids = {t.get('_project_id') for t in (self._threads or [])
                if isinstance(t, dict) and t.get('_project_id')}
        if len(pids) == 1:
            return next(iter(pids))
        return getattr(self._session, 'project_id', '') or ''

    def _label_map(self):
        return {pid: project_label_for_pair(pid, path) for pid, path in self._shared_pairs()}

    def _render_prompt(self):
        project_arg = self._project
        single_pid = None
        if not threads_span_projects(self._threads):
            pids = {t.get('_project_id') for t in self._threads
                    if isinstance(t, dict) and t.get('_project_id')}
            single_pid = next(iter(pids), None) or self._preset_project_id
        if single_pid:
            for pid_c, path_c in self._shared_pairs():
                if pid_c == single_pid:
                    from setzer.workspace.sidebar.collab_page.panel_helpers import project_label
                    project_arg = project_label(pid_c, path_c)
                    break
        return render_comment_prompt(
            self._buffer_text(), project_arg, self._threads,
            project_labels=self._label_map())

    def _sync_preset_project_row(self):
        pairs = self._shared_pairs()
        ids = [pid for pid, _path in pairs]
        labels = [project_label_for_pair(pid, path) for pid, path in pairs]
        if self._preset_project_id not in ids:
            self._preset_project_id = ids[0] if ids else None
        self._preset_project_ids = ids
        self._syncing_preset_project = True
        try:
            # 仅标签真的变化时才重建 model，避免在 notify::selected 里重建弹层列表（gtk-pitfalls 2.6）。
            if getattr(self, '_preset_project_labels', None) != labels:
                self.preset_project_row.set_model(Gtk.StringList.new(labels))
                self._preset_project_labels = list(labels)
            if self._preset_project_id in ids:
                self.preset_project_row.set_selected(ids.index(self._preset_project_id))
        finally:
            self._syncing_preset_project = False
        self.preset_project_row.set_visible(len(pairs) > 1)

    def _on_preset_project_row_selected(self, *_args):
        if getattr(self, '_syncing_preset_project', False):
            return
        index = self.preset_project_row.get_selected()
        if not (0 <= index < len(self._preset_project_ids)):
            return
        pid = self._preset_project_ids[index]
        if pid == self._preset_project_id:
            return
        self._preset_project_id = pid
        self._current_preset_id = ''
        self._last_preset_template = None
        self._load_template(DEFAULT_PROMPT_TEMPLATE)
        self._refresh_presets()

    def _refresh_presets(self):
        self._sync_preset_project_row()
        session_presets = list(getattr(self._session, 'comment_prompt_presets', []) or [])
        primary_pid = getattr(self._session, 'project_id', '') or ''
        target_pid = self._preset_project_id or primary_pid
        self._presets = [
            preset for preset in session_presets
            if isinstance(preset, dict) and preset.get('id')
            and str(preset.get('name') or '').strip()
            and str(preset.get('template') or '').strip()
            and (not target_pid or (preset.get('_project_id') or primary_pid) == target_pid)]
        self._presets.sort(key=lambda item: str(item.get('name') or '').casefold())
        old_id = self._current_preset_id
        names = [_('Default')] + [str(preset.get('name') or '') for preset in self._presets]
        pending_matched = False
        self._syncing_preset = True
        try:
            self.preset_row.set_model(Gtk.StringList.new(names))
            target_id = old_id
            if self._pending_select_name is not None:
                wanted = self._pending_select_name.strip().casefold()
                for preset in self._presets:
                    if str(preset.get('name') or '').strip().casefold() == wanted:
                        target_id = str(preset.get('id') or '')
                        self._pending_select_name = None
                        pending_matched = True
                        break
            if self._pending_reset_default:
                target_id = ''
                self._pending_reset_default = False
            index = 0
            for position, preset in enumerate(self._presets):
                if preset.get('id') == target_id:
                    index = position + 1
                    break
            if target_id and index == 0:
                target_id = ''
                index = 0
                self._last_preset_template = None
                self._load_template(DEFAULT_PROMPT_TEMPLATE)
            self._current_preset_id = target_id
            self.preset_row.set_selected(index)
        finally:
            self._syncing_preset = False
        if pending_matched:
            self.name_row.set_text('')
        current = self._current_preset()
        self.name_row.set_visible(current is None)
        if current is not None:
            new_template = str(current.get('template') or '')
            if (self._last_preset_template is not None
                    and self._buffer_text() == self._last_preset_template
                    and new_template != self._last_preset_template):
                self._load_template(new_template)
            self._last_preset_template = new_template
        else:
            self._last_preset_template = None
        self._update_preview()
        self._update_action_states()

    def _on_preset_row_selected(self, *_args):
        if self._syncing_preset:
            return
        index = self.preset_row.get_selected()
        if index == 0 or index == Gtk.INVALID_LIST_POSITION:
            self._current_preset_id = ''
            self._last_preset_template = None
            self._load_template(DEFAULT_PROMPT_TEMPLATE)
        else:
            preset = self._presets[index - 1]
            self._current_preset_id = str(preset.get('id') or '')
            self._last_preset_template = str(preset.get('template') or '')
            self._load_template(self._last_preset_template)
        self.name_row.set_visible(self._current_preset_id == '')
        self._update_preview()
        self._update_action_states()

    def _on_template_changed(self, *_args):
        if self._loading_template:
            return
        self._update_preview()
        self._update_action_states()

    def _on_name_changed(self, *_args):
        self._pending_select_name = None
        self._update_action_states()

    def _update_preview(self):
        self.preview_buffer.set_text(self._render_prompt())

    def _update_action_states(self):
        template = self._buffer_text().strip()
        preset = self._current_preset()
        if preset is None:
            self.save_preset_btn.set_label(_('Save Preset'))
            self.save_preset_btn.set_tooltip_text(_('Save the instruction above as a new project preset'))
            self.save_preset_btn.set_sensitive(bool(template and self.name_row.get_text().strip()))
        else:
            self.save_preset_btn.set_label(_('Update Preset'))
            self.save_preset_btn.set_tooltip_text(_('Update this preset with the instruction above'))
            self.save_preset_btn.set_sensitive(bool(template))
        self.delete_preset_btn.set_sensitive(preset is not None)

    def _clear_pending_select(self):
        self._pending_select_name = None
        return False

    def _on_session_changed(self, *_args):
        if self._closed:
            return
        GLib.idle_add(self._refresh_from_signal)

    def _refresh_from_signal(self):
        if self._closed:
            return False
        self._refresh_presets()
        return False

    def _on_map(self, *_args):
        self.template_view.grab_focus()
        return False

    def _on_closed(self, *_args):
        self._closed = True
        try:
            self._session.disconnect_listener(self._on_session_changed)
        except Exception:
            pass

    def _on_save_preset(self, *_args):
        template = self._buffer_text().strip()
        if not template:
            toast.show(_('The instruction cannot be empty.'), timeout=3)
            return
        preset = self._current_preset()
        if preset is not None:
            _call_optional_project(
                self._session.update_prompt_preset,
                str(preset.get('id') or ''), template=template,
                project_id=self._preset_project_id,
                on_success=lambda: toast.show(_('Preset updated'), timeout=3))
            return
        name = self.name_row.get_text().strip()
        if not name:
            toast.show(_('Name the preset first.'), timeout=3)
            return
        self._pending_select_name = name
        created = _call_optional_project(
            self._session.create_prompt_preset,
            name, template,
            project_id=self._preset_project_id,
            on_success=lambda: toast.show(_('Preset saved'), timeout=3),
            on_error=self._clear_pending_select)
        if not created:
            self._pending_select_name = None

    def _on_delete_preset(self, *_args):
        preset = self._current_preset()
        if preset is None:
            return
        name = str(preset.get('name') or '')
        alert = Adw.AlertDialog(
            heading=_('Delete Preset?'),
            body=_('“{name}” will be removed for everyone in this project.').format(name=name))
        alert.add_response('cancel', _('Cancel'))
        alert.add_response('delete', _('Delete'))
        alert.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_close_response('cancel')
        alert.set_default_response('cancel')

        def on_response(dialog, response):
            if response != 'delete':
                return
            self._pending_reset_default = True

            def deleted():
                toast.show(_('Preset deleted'), timeout=3)

            if not _call_optional_project(
                    self._session.delete_prompt_preset,
                    str(preset.get('id') or ''), project_id=self._preset_project_id,
                    on_success=deleted):
                self._pending_reset_default = False

        alert.choose(self, None, on_response)

    def _on_copy_clicked(self, *_args):
        prompt = self._render_prompt()
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(prompt)
        self.copy_btn.set_label(_('Copied'))
        GLib.timeout_add_seconds(2, self._restore_copy_label)

    def _restore_copy_label(self):
        if not self._closed:
            self.copy_btn.set_label(_('Copy'))
        return False

    def _on_chat_clicked(self, *_args):
        prompt = self._render_prompt()
        text = ('@agent\n' + prompt)[:20000]
        from setzer.workspace.sidebar.collab_page.panel_helpers import call_with_pid_kw
        target_pid = self._preset_project_id or self._project or getattr(self._session, 'project_id', None)
        if call_with_pid_kw(
                self._session.send_chat_message, text, mentions=['agent'], pid=target_pid):
            toast.show(_('Sent to chat'), timeout=3)
            self.close()

    def _on_ai_clicked(self, *_args):
        try:
            entries, skipped = self._session.create_ai_annotations_from_comments(
                self._threads, self._buffer_text())
        except Exception as error:
            toast.show(_('Failed to create AI annotations: {reason}').format(
                reason=str(error))[:300], timeout=5)
            return
        if not entries:
            toast.show(_('The commented text of every selected thread was deleted or unavailable.'), timeout=4)
            return
        count = len(entries)

        def report_sent():
            self._reveal_agent_terminal()
            toast.show(_('Sent {count} AI annotation(s) to the agent from NeoSetzer.').format(count=count), timeout=4)

        ok, message = self._session.send_ai_annotations(entries, on_sent=report_sent)
        if not ok:
            toast.show(_('{count} AI annotation(s) added to the AI tab. {reason}').format(
                count=count, reason=message)[:300], timeout=5)
        elif message:
            toast.show(message, timeout=5)
        if skipped:
            toast.show(_('{count} thread(s) skipped: their commented text was deleted or unavailable.').format(
                count=len(skipped)), timeout=4)
        self.close()

    def _reveal_agent_terminal(self):
        '''发送成功后亮出终端：侧栏任一页开着 → 切到 AI 页终端档；侧栏全关
        → 弹出独立终端窗口（与顶栏 Agent 按钮的落点规则一致）。'''
        workspace = getattr(self._session, 'workspace', None)
        if workspace is None:
            return
        try:
            sidebar_open = bool(
                getattr(workspace, 'show_symbols', False)
                or getattr(workspace, 'show_document_structure', False)
                or getattr(workspace, 'show_ai_agent', False)
                or getattr(workspace, 'show_git', False)
                or getattr(workspace, 'show_collab', False))
            if sidebar_open:
                workspace.set_show_ai_agent(True)
                workspace.reveal_agent_terminal()
            else:
                workspace.pop_out_agent_terminal()
        except Exception:
            pass

    def _resolve_target_pid(self):
        from setzer.workspace.sidebar.collab_page.panel_helpers import thread_project_id
        pids = []
        for t in self._threads or []:
            pid = thread_project_id(self._session, t)
            if pid and pid not in pids:
                pids.append(pid)
        primary = getattr(self._session, 'project_id', '') or ''
        if len(pids) == 1:
            return pids[0]
        return primary
