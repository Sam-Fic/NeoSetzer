#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''协作评论与聊天独立非模态窗口（与 TeXWerk WebUI 实时双向同步）。

为什么不塞进左侧栏做第五档：
- 左栏四档（结构 / 符号 / Git / AI）由 show_symbols / show_git 等互斥状态与
  window_state 持久化严格绑定；评论与聊天只在协作会话期间有意义，不该污染
  持久窗口布局。
- 与 HelpWindow 同理：讨论面板需要长时间开着、随意拖动到主窗口旁边对照源码，
  非模态单例窗口（关窗只隐藏）正好满足。

数据来源：
- 读：CollabSession.comment_threads / comment_prompt_presets / chat_messages
  （sidecar 从本地 Y.Doc 实时快照推送，偏移已换算为 Python/GTK 码点偏移）。
- 写：session.create_comment / reply_comment / set_comment_resolved /
  send_chat_message / create_prompt_preset / update_prompt_preset /
  delete_prompt_preset（走 TeXWerk 服务端 API，由服务端写 Y.Doc 并持久化到原目录
  .texwerk/comments.json、prompt-presets.json 与 chat.jsonl，再经 Yjs 广播回所有端）。
'''

import os
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk, Pango

from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import toast
from setzer.helpers.text_input_card import create_text_input_card
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    ProjectFilterMixin, call_with_supported_kwargs, chat_for_project, confirm_recall_chat,
    extract_mentions,
    make_icon_button,
    message_project_id, project_id_for_filename, project_label, send_chat_for,
    session_usable, shared_project_pairs, thread_project_id, threads_for_project,
    project_root_for_id)

def _format_time(ts_ms):
    if not ts_ms:
        return ''
    return time.strftime('%H:%M', time.localtime(ts_ms / 1000.0))


def _quote_preview(text, limit=240):
    clean = ' '.join((text or '').split())
    if len(clean) > limit:
        return '“' + clean[:limit] + '…”'
    return '“' + clean + '”' if clean else ''


class _ThreadCard(Gtk.Box):
    '''单个评论线程卡片：原地更新正文与状态，回复输入框复用不重建（保住草稿）。'''

    def __init__(self, thread, on_jump, on_resolve, on_reply, on_select, is_selected=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class('card')
        self.set_margin_start(2)
        self.set_margin_end(2)
        for setter in (self.set_margin_top, self.set_margin_bottom):
            setter(UIZoomManager.scale_px(4))
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for setter in (inner.set_margin_start, inner.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        for setter in (inner.set_margin_top, inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(10))
        self.append(inner)
        self.inner = inner

        self.thread_id = thread.get('id')
        self._sig = None
        self._on_jump = on_jump
        self._on_resolve = on_resolve
        self._on_reply = on_reply
        self._on_select = on_select
        self._updating_select = False

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.select_check = Gtk.CheckButton()
        self.select_check.set_valign(Gtk.Align.CENTER)
        self.select_check.set_active(bool(is_selected))
        self.select_check.set_tooltip_text(_('Select this comment for a prompt'))
        self.select_check.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Select comment {id}').format(id=self.thread_id or '')])
        self.select_check.connect('toggled', self._on_select_toggled)
        head.append(self.select_check)
        self.loc_btn = Gtk.Button()
        self.loc_btn.set_halign(Gtk.Align.START)
        self.loc_btn.set_hexpand(True)
        self.loc_btn.connect('clicked', self._on_loc_clicked)
        head.append(self.loc_btn)

        self.author_label = Gtk.Label(xalign=1)
        self.author_label.add_css_class('caption')
        self.author_label.add_css_class('dimmed')
        head.append(self.author_label)

        self.resolve_btn = Gtk.Button()
        self.resolve_btn.connect('clicked', self._on_resolve_clicked)
        head.append(self.resolve_btn)
        inner.append(head)

        self.quote_label = Gtk.Label(xalign=0)
        self.quote_label.set_wrap(True)
        self.quote_label.set_selectable(True)
        self.quote_label.add_css_class('caption')
        self.quote_label.add_css_class('dimmed')
        inner.append(self.quote_label)

        self.messages_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        inner.append(self.messages_box)

        reply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.reply_entry = Gtk.Entry()
        self.reply_entry.set_placeholder_text(_('Write a reply…'))
        self.reply_entry.set_hexpand(True)
        self.reply_entry.connect('activate', self._on_reply_activate)
        reply_row.append(self.reply_entry)
        send_btn = Gtk.Button(label=_('Reply'))
        send_btn.connect('clicked', self._on_reply_clicked)
        reply_row.append(send_btn)
        self.send_btn = send_btn
        inner.append(reply_row)

        self._thread = thread

    def _on_loc_clicked(self, *_args):
        self._on_jump(self._thread)

    def _on_select_toggled(self, *_args):
        if self._updating_select:
            return
        self._on_select(self.thread_id, self.select_check.get_active())

    def set_selected(self, selected):
        selected = bool(selected)
        if self.select_check.get_active() == selected:
            return
        self._updating_select = True
        try:
            self.select_check.set_active(selected)
        finally:
            self._updating_select = False

    def _on_resolve_clicked(self, *_args):
        self._on_resolve(self.thread_id, not bool(self._thread.get('resolved')))

    def _submit_reply(self):
        text = self.reply_entry.get_text().strip()
        if not text:
            return
        if self._on_reply(self.thread_id, text):
            self.reply_entry.set_text('')

    def _on_reply_clicked(self, *_args):
        self._submit_reply()

    def _on_reply_activate(self, *_args):
        self._submit_reply()

    def update_from(self, thread):
        self._thread = thread
        path = thread.get('path') or ''
        line = thread.get('line')
        label = '{path}:{line}'.format(path=path, line=line) if line else path
        self.loc_btn.set_label(label)
        self.loc_btn.set_tooltip_text(label)
        self.author_label.set_label(thread.get('author') or '')
        resolved = bool(thread.get('resolved'))
        self.resolve_btn.set_label(_('Reopen') if resolved else _('Resolve'))
        self.quote_label.set_label(_quote_preview(thread.get('quote')))
        self.quote_label.set_visible(bool(thread.get('quote')))
        self.author_label.set_label(
            '{author} · {time}'.format(
                author=thread.get('author') or '',
                time=_format_time(thread.get('createdAt'))))

        msgs = thread.get('messages') or []
        sig = (resolved, thread.get('from'), thread.get('to'), line,
               tuple((m.get('id'), m.get('text'), m.get('author'), m.get('ts'))
                     for m in msgs))
        if sig == self._sig:
            return
        self._sig = sig
        for child in list(self.messages_box):
            self.messages_box.remove(child)
        for m in msgs:
            m_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            meta = Gtk.Label(xalign=0)
            meta.set_label('{author} · {time}'.format(
                author=m.get('author') or '?', time=_format_time(m.get('ts'))))
            meta.add_css_class('caption')
            meta.add_css_class('dimmed')
            m_box.append(meta)
            body = Gtk.Label(label=m.get('text') or '', xalign=0)
            body.set_wrap(True)
            body.set_selectable(True)
            m_box.append(body)
            self.messages_box.append(m_box)


class CollabDiscussWindow(ProjectFilterMixin, Adw.Window):

    def __init__(self, workspace):
        self._pf_state()
        self.workspace = workspace
        self.main_window = getattr(workspace, 'main_window', None)
        if self.main_window is None:
            self.main_window = ServiceLocator.get_main_window()

        Adw.Window.__init__(self)
        from setzer.helpers import build_info
        build_info.apply_devel_style(self)
        if self.main_window is not None:
            self.set_transient_for(self.main_window)
        self.set_modal(False)
        self.set_title(_('Comments & Chat'))
        # §6.5 Adw.Window 查看器豁免档位：讨论卡片 + 回复框纵向流式布局，
        # 560×700 保证单行代码引用与回复框舒适可读。
        self.set_default_size(UIZoomManager.scale_px(560), UIZoomManager.scale_px(700))

        self._session = None
        self._comment_filter = 'open'
        self._cards = {}             # thread_id -> _ThreadCard
        self._selected_ids = set()   # 勾选用于 Prompt 的评论线程
        self._prompt_dialog = None
        self._chat_rows = {}         # msg_id -> Gtk.Widget
        self._chat_row_order = []
        self._anchor = None
        self._anchor_pid = None
        self._reply_target = None
        self._hint_project_id = None
        self._launching_agent = False
        self._pf_eff_pid = None

        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        self.headerbar.add_css_class('setzer-headerbar')
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(True)
        self.set_content(self.toolbar_view)

        self.stack = Adw.ViewStack()
        self.switcher = Adw.ViewSwitcher()
        # 与设置页 Adw.PreferencesDialog 的 wide 页签一致：图标与文字同一行（扁平）。
        self.switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        self.switcher.set_stack(self.stack)
        self.headerbar.set_title_widget(self.switcher)
        self.toolbar_view.add_top_bar(self.headerbar)
        self._project_filter_row = self._build_project_filter_row(show_label=False)
        self._project_filter_row.set_margin_top(0)
        self._project_filter_row.set_margin_bottom(0)
        self._project_filter_row.set_margin_start(UIZoomManager.scale_px(4))
        self._project_filter_row.set_margin_end(UIZoomManager.scale_px(4))
        self.headerbar.pack_start(self._project_filter_row)

        # ---- Comments 页 ----
        comments_tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        comments_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for setter in (top_bar.set_margin_start, top_bar.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        top_bar.set_margin_top(UIZoomManager.scale_px(8))
        top_bar.set_margin_bottom(UIZoomManager.scale_px(4))

        self.filter_group = Adw.ToggleGroup()
        # 两档紧凑过滤用 libadwaita 内置 .round 胶囊底槽（同 Git/AI 页的
        # 两档视图切换器），与多档或撑满宽度的常规分段控件区分。
        self.filter_group.add_css_class('round')
        for name, label in (('open', _('Open')), ('all', _('All'))):
            self.filter_group.add(Adw.Toggle(name=name, label=label))
        self.filter_group.set_active_name('open')
        self.filter_group.connect('notify::active', self._on_filter_changed)
        top_bar.append(self.filter_group)

        spring = Gtk.Box()
        spring.set_hexpand(True)
        top_bar.append(spring)

        self.prompt_btn = Gtk.Button(label=_('Prompt'))
        self.prompt_btn.set_tooltip_text(_('Select comments below to build a prompt'))
        self.prompt_btn.connect('clicked', lambda *_args: self.open_prompt_dialog())
        top_bar.append(self.prompt_btn)

        self.new_comment_btn = Gtk.Button(label=_('Comment on Selection'))
        self.new_comment_btn.add_css_class('suggested-action')
        self.new_comment_btn.connect('clicked', lambda *_args: self.start_comment_composer())
        top_bar.append(self.new_comment_btn)
        comments_inner.append(top_bar)

        # 新建评论内联输入卡片（仅点击按钮时展开）
        self.composer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.composer_box.add_css_class('card')
        for setter in (self.composer_box.set_margin_start, self.composer_box.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        self.composer_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for setter in (self.composer_inner.set_margin_start, self.composer_inner.set_margin_end,
                       self.composer_inner.set_margin_top, self.composer_inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(10))
        self.composer_box.append(self.composer_inner)

        self.composer_anchor_label = Gtk.Label(xalign=0)
        self.composer_anchor_label.add_css_class('caption')
        self.composer_anchor_label.add_css_class('dimmed')
        self.composer_anchor_label.set_wrap(True)
        self.composer_inner.append(self.composer_anchor_label)

        self.composer_view = Gtk.TextView()
        self.composer_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        card = create_text_input_card(
            self.composer_view, min_height=64, max_height=140, text_margin=9)
        self.composer_inner.append(card)

        comp_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        comp_sp = Gtk.Box()
        comp_sp.set_hexpand(True)
        comp_btns.append(comp_sp)
        comp_cancel = Gtk.Button(label=_('Cancel'))
        comp_cancel.connect('clicked', lambda *_args: self._hide_composer())
        comp_btns.append(comp_cancel)
        comp_send = Gtk.Button(label=_('Post Comment'))
        comp_send.add_css_class('suggested-action')
        comp_send.connect('clicked', self._on_composer_post)
        comp_btns.append(comp_send)
        self.composer_inner.append(comp_btns)
        self.composer_box.set_visible(False)
        comments_inner.append(self.composer_box)

        self.comments_scroller = Gtk.ScrolledWindow()
        self.comments_scroller.set_vexpand(True)
        self.comments_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.cards_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for setter in (self.cards_box.set_margin_start, self.cards_box.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        for setter in (self.cards_box.set_margin_top, self.cards_box.set_margin_bottom):
            setter(UIZoomManager.scale_px(8))
        self.comments_scroller.set_child(self.cards_box)
        self._no_threads_hint = Gtk.Label(xalign=0.5)
        self._no_threads_hint.set_wrap(True)
        self._no_threads_hint.set_max_width_chars(44)
        self._no_threads_hint.add_css_class('dimmed')
        self._no_threads_hint.set_margin_top(UIZoomManager.scale_px(40))
        self.cards_box.append(self._no_threads_hint)
        comments_inner.append(self.comments_scroller)
        comments_inner.set_vexpand(True)
        comments_tab.append(comments_inner)

        comments_stack_page = self.stack.add_titled_with_icon(
            comments_tab, 'comments', _('Comments'), 'comment-symbolic')
        self._comments_page = comments_stack_page

        # ---- Chat 页 ----
        chat_tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.chat_scroller = Gtk.ScrolledWindow()
        self.chat_scroller.set_vexpand(True)
        self.chat_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for setter in (self.chat_list_box.set_margin_start, self.chat_list_box.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        for setter in (self.chat_list_box.set_margin_top, self.chat_list_box.set_margin_bottom):
            setter(UIZoomManager.scale_px(8))
        self.chat_scroller.set_child(self.chat_list_box)
        chat_tab.append(self.chat_scroller)

        compose_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for setter in (compose_wrap.set_margin_start, compose_wrap.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        compose_wrap.set_margin_bottom(UIZoomManager.scale_px(10))
        self.attach_btn = Gtk.ToggleButton(label=_('Link current file and line'))
        self.attach_btn.set_halign(Gtk.Align.START)
        self.attach_btn.set_tooltip_text(
            _('Include the current cursor location in your message so others can jump to it'))
        compose_wrap.append(self.attach_btn)

        input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.chat_entry = Gtk.Entry()
        self.chat_entry.set_placeholder_text(_('Message… (@name to mention, Enter to send)'))
        self.chat_entry.set_hexpand(True)
        self.chat_entry.connect('activate', self._on_chat_activate)
        input_row.append(self.chat_entry)
        chat_send = Gtk.Button(label=_('Send'))
        chat_send.add_css_class('suggested-action')
        chat_send.connect('clicked', self._on_chat_send_clicked)
        input_row.append(chat_send)
        self.reply_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.reply_bar.add_css_class('card')
        self.reply_label = Gtk.Label(xalign=0)
        self.reply_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.reply_label.add_css_class('caption')
        self.reply_label.set_hexpand(True)
        self.reply_label.set_margin_start(UIZoomManager.scale_px(8))
        self.reply_bar.append(self.reply_label)
        reply_close = make_icon_button('window-close-symbolic', _('Cancel reply'))
        reply_close.connect('clicked', lambda *_a: self._set_reply_target(None))
        self.reply_bar.append(reply_close)
        self.reply_bar.set_visible(False)
        compose_wrap.prepend(self.reply_bar)
        compose_wrap.append(input_row)
        chat_tab.append(compose_wrap)

        self.agent_hint_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        for setter in (self.agent_hint_box.set_margin_start, self.agent_hint_box.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        self.agent_hint_box.set_margin_bottom(UIZoomManager.scale_px(8))
        self.agent_hint_label = Gtk.Label(xalign=0)
        self.agent_hint_label.set_wrap(True)
        self.agent_hint_label.add_css_class('caption')
        self.agent_hint_label.add_css_class('dimmed')
        self.agent_hint_label.set_hexpand(True)
        self.agent_hint_box.append(self.agent_hint_label)
        self.agent_launch_btn = Gtk.Button(label=_('Launch Agent…'))
        self.agent_launch_btn.add_css_class('flat')
        self.agent_launch_btn.add_css_class('caption')
        self.agent_launch_btn.connect('clicked', self._on_launch_agent_clicked)
        self.agent_hint_box.append(self.agent_launch_btn)
        self.agent_hint_box.set_visible(False)
        chat_tab.append(self.agent_hint_box)

        chat_stack_page = self.stack.add_titled_with_icon(
            chat_tab, 'chat', _('Chat'), 'chat-message-new-symbolic')
        self._chat_page = chat_stack_page

        self.toolbar_view.set_content(self.stack)
        self.stack.connect('notify::visible-child-name', self._on_tab_changed)
        self.connect('close-request', self._on_close_request)
        self.connect('map', lambda *_args: self.refresh())

        self.refresh()

    # ---------- 生命周期与页签 ----------

    def _on_close_request(self, window):
        self.set_visible(False)
        return True

    def current_tab(self):
        name = self.stack.get_visible_child_name()
        return 'chat' if name == 'chat' else 'comments'

    def show_tab(self, tab):
        if tab in ('comments', 'chat'):
            self.stack.set_visible_child_name(tab)
            self.refresh()

    def focus_comment(self, thread_id, project_id=None):
        session = self._current_session()
        multi = len(shared_project_pairs(session)) > 1
        target_pid = str(project_id) if project_id and project_id != 'all' else None
        if target_pid is None and multi:
            for t in threads_for_project(session, 'all'):
                if t.get('id') == thread_id:
                    tpid = thread_project_id(session, t)
                    target_pid = str(tpid) if tpid else None
                    break
        if (target_pid and multi and self.effective_project_id() != target_pid
                and target_pid in self._project_ids):
            self.select_project_filter(target_pid)
        self._comment_filter = 'all'
        self.filter_group.set_active_name('all')
        self.show_tab('comments')
        self.refresh()
        card = self._cards.get(thread_id)
        if card is not None:
            card.loc_btn.grab_focus()

    def open_comment_on_selection(self):
        self.show_tab('comments')
        self.present()
        self.start_comment_composer()

    # ---------- 刷新与同步 ----------

    def _current_session(self):
        return (getattr(self.workspace, '_collab_session', None)
                or self._session)

    def refresh(self):
        session = self._current_session()
        prev_session = self._session
        if session is not prev_session:
            if prev_session is not None:
                try:
                    prev_session.disconnect_listener(self._on_session_changed)
                except Exception:
                    pass
            self._session = session
            if self._session is not None and callable(getattr(self._session, 'connect_listener', None)):
                try:
                    self._session.connect_listener(self._on_session_changed)
                except Exception:
                    pass
            self._clear_chat_rows()
            self._set_reply_target(None)
            self._pf_last_eff_pid = None

        active = session_usable(session)
        eff_pid, _changed = self._sync_project_dropdown()
        if getattr(self, '_pf_eff_pid', None) is not None and eff_pid != self._pf_eff_pid:
            self._clear_chat_rows()
        self._pf_eff_pid = eff_pid

        self._comments_page.set_badge_number(getattr(session, 'open_comment_count', 0) if (active and session) else 0)
        self._chat_page.set_badge_number(getattr(session, 'unread_mention_count', 0) if (active and session) else 0)
        for w in (self.filter_group, self.prompt_btn, self.new_comment_btn, self.chat_entry):
            w.set_sensitive(active)

        if not active:
            self._selected_ids.clear()
            self._update_prompt_button()
            for tid in list(self._cards.keys()):
                widget = self._cards.pop(tid)
                try:
                    self.cards_box.remove(widget)
                except Exception:
                    pass
            self._no_threads_hint.set_label(
                _('Start live collaboration to sync comments and chat here.'))
            self._no_threads_hint.set_visible(True)
            self.composer_box.set_visible(False)
            self._anchor = None
            self._anchor_pid = None
            self._set_reply_target(None)
            self._clear_chat_rows()
            self.agent_hint_box.set_visible(False)
            return

        self._render_comments(session, eff_pid)
        self._render_chat(session, eff_pid)
        self._sync_agent_hint(session, eff_pid)

        if self.get_visible() and self.is_active() and self.current_tab() == 'chat':
            self._mark_chat_read_for_view(session, eff_pid)

    def _on_session_changed(self, session):
        GLib.idle_add(self._refresh_from_signal)

    def _refresh_from_signal(self):
        self.refresh()
        return False

    def _on_tab_changed(self, stack, pspec=None):
        if self.current_tab() == 'chat':
            session = self._current_session()
            if session is not None and self.get_visible() and self.is_active():
                self._mark_chat_read_for_view(session, self.effective_project_id())

    # ---------- Comments 渲染与交互 ----------

    def _on_filter_changed(self, group, pspec):
        name = group.get_active_name()
        if name in ('open', 'all') and name != self._comment_filter:
            self._comment_filter = name
            self.refresh()

    def _render_comments(self, session, eff_pid=None):
        if eff_pid is None:
            eff_pid = self.effective_project_id()
        source_threads = threads_for_project(session, eff_pid)
        multi_all = (eff_pid == 'all' and len(shared_project_pairs(session)) > 1)
        threads = []
        for t in source_threads:
            if self._comment_filter == 'open' and t.get('resolved'):
                continue
            threads.append(t)
        threads.sort(key=lambda t: (
            bool(t.get('resolved')),
            t.get('path') or '',
            t.get('from') if t.get('from') is not None else 10 ** 15))

        desired_ids = [t.get('id') for t in threads]
        all_ids = {t.get('id') for t in source_threads}
        self._selected_ids.intersection_update(all_ids)
        for tid in list(self._cards.keys()):
            if tid not in desired_ids:
                widget = self._cards.pop(tid)
                try:
                    self.cards_box.remove(widget)
                except Exception:
                    pass

        prev = None
        current_first = self.cards_box.get_first_child()
        existing_order = []
        child = current_first
        while child is not None:
            existing_order.append(getattr(child, 'thread_id', None))
            child = child.get_next_sibling()
        need_reorder = [i for i in existing_order if i in desired_ids] != desired_ids
        for t in threads:
            tid = t.get('id')
            card = self._cards.get(tid)
            if card is None:
                card = _ThreadCard(
                    t, self._jump_to_thread, self._resolve_thread,
                    self._reply_thread, self._on_thread_selected,
                    is_selected=tid in self._selected_ids)
                self._cards[tid] = card
            card.update_from(t)
            if multi_all:
                tpid = thread_project_id(session, t)
                root_dir = self._project_root_for(tpid) if tpid else None
                ptag = project_label(tpid, root_dir) if tpid else ''
                if ptag:
                    card.loc_btn.set_tooltip_text('{loc}\n{proj}'.format(
                        loc=card.loc_btn.get_label() or '', proj=ptag))
            card.set_selected(tid in self._selected_ids)
            if need_reorder:
                if card.get_parent() is not None:
                    self.cards_box.remove(card)
                self.cards_box.insert_child_after(card, prev)
            prev = card

        has_cards = bool(threads)
        hint_text = (
            _('No open comments. Switch to “All” to see resolved threads.')
            if self._comment_filter == 'open' and source_threads
            else _('No comments yet. Select text in a project file and click “Comment on Selection”.'))
        self._no_threads_hint.set_label(hint_text)
        self._no_threads_hint.set_visible(not has_cards)
        if not has_cards and self._no_threads_hint.get_parent() is None:
            self.cards_box.append(self._no_threads_hint)
        self._update_prompt_button()

    def _on_thread_selected(self, thread_id, selected):
        if selected:
            self._selected_ids.add(thread_id)
        else:
            self._selected_ids.discard(thread_id)
        self._update_prompt_button()

    def _update_prompt_button(self):
        session = self._current_session()
        active = session_usable(session)
        count = len(self._selected_ids)
        self.prompt_btn.set_label(
            _('Prompt ({count})').format(count=count) if count else _('Prompt'))
        self.prompt_btn.set_tooltip_text(
            _('Compose a prompt from the selected comments for an AI') if count
            else _('Select comments below to build a prompt'))
        self.prompt_btn.set_sensitive(active and count > 0)

    def open_prompt_dialog(self):
        session = self._current_session()
        if session is None:
            return
        selected = [t for t in threads_for_project(session, self.effective_project_id())
                    if t.get('id') in self._selected_ids]
        if not selected:
            toast.show(_('Select some comments first.'), timeout=3)
            return
        from setzer.collab.comment_prompt_dialog import CommentPromptDialog
        dialog = CommentPromptDialog(self.main_window, session, selected)
        self._prompt_dialog = dialog
        dialog.connect('closed', lambda *_args: setattr(self, '_prompt_dialog', None))
        dialog.present(self.main_window)

    def _jump_to_thread(self, thread):
        session = self._current_session()
        from_off = thread.get('from')
        to_off = thread.get('to')
        self.open_project_location(
            thread.get('path'), from_cp=from_off, to_cp=to_off, line_1=thread.get('line'),
            project_id=thread_project_id(session, thread))

    def open_project_location(self, rel_path, from_cp=None, to_cp=None, line_1=None, project_id=None):
        session = self._current_session()
        if session is None or not rel_path:
            return
        if project_id and project_id != 'all':
            root = project_root_for_id(session, project_id) or self._project_root_for(project_id)
            candidates = [os.path.join(root, rel_path)] if root else []
        else:
            candidates = []
            primary_root = getattr(session, 'root_dir', None)
            if primary_root:
                candidates.append(os.path.join(primary_root, rel_path))
            primary_real = os.path.realpath(primary_root) if primary_root else ''
            for _pid, directory in shared_project_pairs(session):
                if not directory:
                    continue
                if primary_real and os.path.realpath(directory) == primary_real:
                    continue
                cand = os.path.join(directory, rel_path)
                if cand not in candidates:
                    candidates.append(cand)
        if not candidates:
            return
        abs_path = next((p for p in candidates if os.path.isfile(p)), None)
        if abs_path is None:
            toast.show(_('File not found: {path}').format(path=rel_path), timeout=4)
            return
        doc = self.workspace.open_document_by_filename(abs_path)
        if doc is None or getattr(doc, 'source_buffer', None) is None:
            return
        buffer = doc.source_buffer
        char_count = buffer.get_char_count()
        if from_cp is not None:
            a = max(0, min(int(from_cp), char_count))
            b = max(a, min(int(to_cp if to_cp is not None else a), char_count))
            start_it = buffer.get_iter_at_offset(a)
            line0 = start_it.get_line()
            line_off = start_it.get_line_offset()
            end_it = buffer.get_iter_at_offset(b)
            if hasattr(doc, 'reveal_line'):
                doc.reveal_line(line0, line_off, mode='onscreen', grab_focus=True)
            if b > a:
                try:
                    buffer.select_range(start_it, end_it)
                    if hasattr(doc, 'highlight_section'):
                        doc.highlight_section(start_it, end_it)
                    if hasattr(doc, 'scroll_range_to_center_by_mark'):
                        doc.scroll_range_to_center_by_mark(start_it, end_it)
                    elif hasattr(doc, 'scroll_range_to_center'):
                        doc.scroll_range_to_center(start_it, end_it)
                except Exception:
                    pass
        elif line_1 is not None:
            line0 = max(0, int(line_1) - 1)
            if hasattr(doc, 'reveal_line'):
                doc.reveal_line(line0, 0, mode='center', grab_focus=True)
        if self.main_window is not None:
            self.main_window.present()
        self.present()

    def _resolve_thread(self, thread_id, resolved):
        session = self._current_session()
        if session is not None:
            session.set_comment_resolved(thread_id, resolved)

    def _reply_thread(self, thread_id, text):
        session = self._current_session()
        if session is not None:
            return session.reply_comment(thread_id, text)
        return False

    # ---------- 新建评论输入卡片 ----------

    def start_comment_composer(self):
        session = self._current_session()
        if session is None:
            return
        eff_pid = self.effective_project_id()
        pid = None if eff_pid in (None, 'all') else eff_pid
        getter = getattr(session, 'get_active_selection_anchor', None)
        anchor = call_with_supported_kwargs(getter, pid=pid) if callable(getter) else None
        if anchor is None and pid is not None and callable(getter):
            anchor = call_with_supported_kwargs(getter, pid=None)
        if anchor is None:
            toast.show(_('Open a project file before adding a comment.'), timeout=4)
            return
        self._anchor = anchor
        self._anchor_pid = self._pid_for_anchor(session, anchor, fallback_pid=pid)
        rel, a, b, line_1, quote, _doc = anchor
        if a != b:
            loc_text = _('{path} (line {line}, selected text): {quote}').format(
                path=rel, line=line_1, quote=_quote_preview(quote, limit=80))
        else:
            loc_text = _('{path}, line {line}').format(path=rel, line=line_1)
        self.composer_anchor_label.set_label(loc_text)
        self.composer_box.set_visible(True)
        self.composer_view.grab_focus()

    def _hide_composer(self):
        self.composer_box.set_visible(False)
        self._anchor = None
        self._anchor_pid = None

    def _on_composer_post(self, *_args):
        session = self._current_session()
        if session is None or self._anchor is None:
            self._hide_composer()
            return
        buf = self.composer_view.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        if not text:
            toast.show(_('Write a comment first.'), timeout=3)
            return
        rel, a, b, line_1, _quote, _doc = self._anchor
        ok = call_with_supported_kwargs(
            session.create_comment,
            rel, a if a < b else None, b if a < b else None, text,
            line=line_1 if a == b else None, pid=self._anchor_pid)
        if ok:
            buf.set_text('', 0)
            self._hide_composer()

    # ---------- Chat 渲染与交互 ----------

    def _render_chat(self, session, eff_pid=None):
        if eff_pid is None:
            eff_pid = self.effective_project_id()
        raw = chat_for_project(session, eff_pid)
        if eff_pid == 'all' and len(shared_project_pairs(session)) > 1:
            raw = sorted(raw, key=lambda m: m.get('ts') or 0)
        messages = list(raw[-400:])
        new_ids = [m.get('id') for m in messages]
        prev_ids = list(self._chat_row_order)
        common_prefix = 0
        for a, b in zip(prev_ids, new_ids):
            if a != b:
                break
            common_prefix += 1

        vadj = self.chat_scroller.get_vadjustment()
        near_bottom = True
        if vadj is not None:
            near_bottom = (vadj.get_value() + vadj.get_page_size()
                           >= vadj.get_upper() - 80)

        if common_prefix < len(prev_ids):
            keep = set(new_ids)
            for mid in list(self._chat_rows.keys()):
                if mid not in keep:
                    self._chat_rows.pop(mid)
            for child in list(self.chat_list_box):
                self.chat_list_box.remove(child)
            self._chat_row_order = []
            common_prefix = 0

        added_any = False
        my_name = (getattr(session, 'user_name', None) or '').strip().lower()
        for m in messages[common_prefix if common_prefix >= len(prev_ids) else 0:]:
            mid = m.get('id')
            if mid in self._chat_rows and mid in self._chat_row_order:
                continue
            row = self._chat_rows.get(mid) or self._make_chat_row(m, my_name)
            self._chat_rows[mid] = row
            self.chat_list_box.append(row)
            self._chat_row_order.append(mid)
            added_any = True

        if added_any and near_bottom:
            GLib.idle_add(self._scroll_chat_to_bottom)

    def _scroll_chat_to_bottom(self):
        vadj = self.chat_scroller.get_vadjustment()
        if vadj is not None:
            vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size()))
        return False

    def _make_chat_row(self, m, my_name):
        session = self._current_session()
        msg_pid = message_project_id(session, m)
        msg_pid = str(msg_pid) if msg_pid else None
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        row.add_css_class('card')
        row.set_focusable(True)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for setter in (inner.set_margin_start, inner.set_margin_end,
                       inner.set_margin_top, inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(8))
        row.append(inner)

        meta_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        author = (m.get('author') or '?')
        is_mine = bool(my_name and author.strip().lower() == my_name)
        meta = Gtk.Label(xalign=0)
        meta.set_label('{author}{agent_tag} · {time}'.format(
            author=author, agent_tag=' (agent)' if m.get('agent') else '',
            time=_format_time(m.get('ts'))))
        meta.add_css_class('caption')
        meta.add_css_class('dimmed')
        if is_mine:
            meta.add_css_class('accent')
        meta.set_hexpand(True)
        meta_box.append(meta)
        eff_pid = self.effective_project_id()
        if msg_pid and eff_pid == 'all' and len(shared_project_pairs(session)) > 1:
            proj_lbl = Gtk.Label(label=project_label(msg_pid, self._project_root_for(msg_pid)))
            proj_lbl.add_css_class('caption')
            proj_lbl.add_css_class('dimmed')
            proj_lbl.set_valign(Gtk.Align.CENTER)
            meta_box.append(proj_lbl)
        reply_btn = make_icon_button('mail-reply-sender-symbolic', _('Reply to this message'))
        reply_btn.connect('clicked', lambda *_args, msg=m: self.start_reply(msg))
        meta_box.append(reply_btn)
        if is_mine:
            recall_btn = make_icon_button('chat-bubble-x-symbolic', _('Recall this message for everyone'))
            recall_btn.connect('clicked', lambda *_args, msg=m: self._recall_chat(msg))
            meta_box.append(recall_btn)
        inner.append(meta_box)

        reply_to_id = m.get('replyTo')
        if reply_to_id:
            target = self._find_chat_message(session, reply_to_id)
            if target is not None:
                quote_text = '↪ {}: {}'.format(
                    target.get('author') or '?', ' '.join((target.get('text') or '').split())[:80])
            else:
                quote_text = _('↪ Original message (not loaded)')
            quote_btn = Gtk.Button(label=quote_text)
            quote_btn.set_halign(Gtk.Align.START)
            quote_btn.add_css_class('flat')
            quote_btn.add_css_class('caption')
            quote_btn.connect(
                'clicked', lambda *_args, rid=reply_to_id, p=msg_pid: self.focus_chat_message(rid, project_id=p))
            inner.append(quote_btn)

        body = Gtk.Label(label=m.get('text') or '', xalign=0)
        body.set_wrap(True)
        body.set_selectable(True)
        inner.append(body)

        ref = m.get('ref')
        if isinstance(ref, dict) and (ref.get('commentId') or ref.get('file')):
            ref_btn = Gtk.Button()
            ref_btn.set_halign(Gtk.Align.START)
            if ref.get('commentId'):
                cid = str(ref['commentId'])
                ref_btn.set_label('comment ' + cid)
                ref_btn.connect(
                    'clicked', lambda *_args, c=cid, p=msg_pid: self.focus_comment(c, project_id=p))
            else:
                fname = str(ref.get('file'))
                lno = int(ref.get('line') or 1)
                ref_btn.set_label('{file}:{line}'.format(file=fname, line=lno))
                ref_btn.connect(
                    'clicked',
                    lambda *_args, f=fname, ln=lno, p=msg_pid: self.open_project_location(f, line_1=ln, project_id=p))
            inner.append(ref_btn)
        return row

    def _on_chat_activate(self, entry):
        self._send_chat_from_entry()

    def _recall_chat(self, message):
        """撤回自己的聊天消息：先确认，再对所有人生效。"""
        session = self._current_session()
        if not session_usable(session) or not hasattr(session, 'recall_chat_message'):
            return
        message_id = message.get('id') if isinstance(message, dict) else message
        if not message_id:
            return
        text = message.get('text') or '' if isinstance(message, dict) else ''
        confirm_recall_chat(self, text, lambda: session.recall_chat_message(message_id))

    def _on_chat_send_clicked(self, button):
        self._send_chat_from_entry()

    def _send_chat_from_entry(self):
        session = self._current_session()
        if not session_usable(session):
            return
        text = self.chat_entry.get_text().strip()
        if not text:
            return
        eff_pid = self.effective_project_id()
        target_pid = None if eff_pid in (None, 'all') else eff_pid
        ref = None
        if self.attach_btn.get_active():
            getter = getattr(session, 'get_active_selection_anchor', None)
            anchor = call_with_supported_kwargs(getter, pid=target_pid) if callable(getter) else None
            if anchor is not None:
                rel, _a, _b, line_1, _q, _d = anchor
                ref = {'file': rel, 'line': line_1}
        reply_to = (self._reply_target.get('id')
                    if isinstance(self._reply_target, dict) else None)
        candidates = ['agent', 'all']
        getter = getattr(session, 'get_presence_for_project', None)
        peers = None
        if callable(getter):
            try:
                peers = getter(target_pid) if target_pid else getter()
            except Exception:
                peers = None
        if peers is None:
            peers = getattr(session, 'peers', None)
        for peer in peers or []:
            name = str((peer or {}).get('name') or '').strip()
            if name and name not in candidates:
                candidates.append(name)
        mentions = extract_mentions(text, candidates) or None
        if send_chat_for(session, text, ref=ref, mentions=mentions, pid=target_pid, reply_to=reply_to):
            self.chat_entry.set_text('')
            self._set_reply_target(None)
            self._mark_chat_read_for_view(session, target_pid)
            GLib.idle_add(self._scroll_chat_to_bottom)
            GLib.timeout_add(1200, self._delayed_agent_hint_refresh)

    def _mark_chat_read_for_view(self, session, eff_pid):
        markers = getattr(session, '_project_read_markers', None)
        pids = ([p for p, _path in shared_project_pairs(session)] if eff_pid == 'all' else [eff_pid])
        for pid in pids:
            if isinstance(markers, dict) and len(getattr(session, '_project_chat', {}) or {}) > 1:
                chat = chat_for_project(session, pid)
                last = chat[-1] if chat else None
                marker = (last.get('id'), last.get('ts', 0)) if last else None
                if markers.get(pid) == marker:
                    continue
            elif (getattr(session, 'unread_chat_count', 0) or 0) <= 0:
                continue
            call_with_supported_kwargs(getattr(session, 'mark_chat_read', None), pid=pid)

    def _on_project_filter_changed(self, eff_pid):
        self._clear_chat_rows()
        self._set_reply_target(None)
        self.refresh()
        session = self._current_session()
        if session_usable(session):
            self._mark_chat_read_for_view(session, eff_pid)

    def _clear_chat_rows(self):
        self._chat_rows = {}
        self._chat_row_order = []
        for child in list(self.chat_list_box):
            self.chat_list_box.remove(child)

    def _set_reply_target(self, message):
        self._reply_target = message if isinstance(message, dict) else None
        if self._reply_target is None:
            self.reply_bar.set_visible(False)
            return
        author = self._reply_target.get('author') or '?'
        preview = ' '.join((self._reply_target.get('text') or '').split())[:120]
        self.reply_label.set_label(_('Reply to {author}: {preview}').format(
            author=author, preview=preview))
        self.reply_bar.set_visible(True)
        if hasattr(self.reply_label, 'set_ellipsize'):
            from gi.repository import Pango
            self.reply_label.set_ellipsize(Pango.EllipsizeMode.END)

    def start_reply(self, message):
        """开始回复某条聊天消息（发送时带上服务端 replyTo 字段）。"""
        self._set_reply_target(message)
        self.chat_entry.grab_focus()

    def _find_chat_message(self, session, mid):
        if not mid or session is None:
            return None
        getter = getattr(session, 'get_chat_for_project', None)
        candidates = None
        if callable(getter):
            try:
                candidates = list(getter(None) or [])
            except Exception:
                candidates = None
        if not candidates:
            candidates = list(getattr(session, 'chat_messages', None) or [])
        for m in candidates:
            if isinstance(m, dict) and m.get('id') == mid:
                return m
        return None

    def focus_chat_message(self, message_id, project_id=None):
        if not message_id:
            return
        session = self._current_session()
        multi = len(shared_project_pairs(session)) > 1
        target_pid = str(project_id) if project_id and project_id != 'all' else None
        if target_pid is None and multi:
            target = self._find_chat_message(session, message_id)
            if target is not None:
                tpid = message_project_id(session, target)
                target_pid = str(tpid) if tpid else None
        if target_pid and multi and self.effective_project_id() != target_pid:
            self.select_project_filter(target_pid)
        self.show_tab('chat')
        self.refresh()
        row = self._chat_rows.get(message_id)
        if row is not None:
            row.grab_focus()

    def _pid_for_anchor(self, session, anchor, fallback_pid=None):
        if anchor and len(anchor) > 5 and anchor[5] is not None:
            doc = anchor[5]
            if hasattr(doc, 'get_filename'):
                try:
                    filename = doc.get_filename()
                except Exception:
                    filename = None
                pid = project_id_for_filename(session, filename)
                if pid:
                    return pid
        return fallback_pid or getattr(session, 'project_id', None)

    def _sync_agent_hint(self, session=None, eff_pid=None):
        if session is None:
            session = self._current_session()
        if eff_pid is None and session is not None:
            eff_pid = self.effective_project_id()
        self._hint_project_id = None
        if session is None or not session_usable(session) or eff_pid in (None, 'all'):
            self.agent_hint_box.set_visible(False)
            return
        self.agent_hint_label.remove_css_class('accent')
        self.agent_hint_label.add_css_class('dimmed')
        busy = None
        try:
            from setzer.collab.agent_mirror import get_agent_chat_busy
            busy = get_agent_chat_busy(session, eff_pid)
        except Exception:
            busy = None
        if busy:
            askers = [str(a) for a in (busy.get('askers') or []) if a]
            names = ', '.join(askers[:2]) + ('…' if len(askers) > 2 else '')
            self.agent_hint_label.set_label(
                _('Agent is replying to {names}…').format(names=names) if names
                else _('Agent is replying to @agent message…'))
            self.agent_hint_label.remove_css_class('dimmed')
            self.agent_hint_label.add_css_class('accent')
            self.agent_launch_btn.set_visible(False)
            self.agent_hint_box.set_visible(True)
            return

        bound = False
        try:
            from setzer.collab.agent_mirror import get_agent_target_for_project
            bound = get_agent_target_for_project(session, eff_pid) is not None
        except Exception:
            pass
        if not bound and self.current_tab() == 'chat':
            self.agent_hint_label.set_label(_(
                'To talk to @agent, launch an Agent in this project first.'))
            self.agent_launch_btn.set_visible(not self._launching_agent)
            self._hint_project_id = eff_pid
            self.agent_hint_box.set_visible(True)
        else:
            self.agent_hint_box.set_visible(False)

    def _delayed_agent_hint_refresh(self):
        try:
            self._sync_agent_hint()
        except Exception:
            pass
        return False

    def _on_launch_agent_clicked(self, *_a):
        if self._launching_agent:
            return
        session = self._current_session()
        if session is None:
            return
        pid = self._hint_project_id or self.effective_project_id()
        if pid in (None, 'all'):
            pid = getattr(session, 'project_id', None)
        root_dir = self._project_root_for(pid) if pid else getattr(session, 'root_dir', None)
        self._launching_agent = True
        self.agent_launch_btn.set_sensitive(False)
        self.agent_launch_btn.set_visible(False)

        def done(ok, message, info=None):
            def apply_result():
                self._launching_agent = False
                self.agent_launch_btn.set_sensitive(True)
                self._sync_agent_hint()
                if not ok and message:
                    toast.show(message, timeout=5)
                return False
            GLib.idle_add(apply_result)

        try:
            from setzer.collab.agent_mirror import launch_direct_collab_agent
            launch_direct_collab_agent(
                session, workspace=self.workspace, on_done=done,
                target_dir=root_dir, target_project_id=pid)
        except Exception as error:
            self._launching_agent = False
            self.agent_launch_btn.set_sensitive(True)
            self._sync_agent_hint()
            toast.show(str(error), timeout=5)
