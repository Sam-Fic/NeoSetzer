#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏 Chat 子面板：与 TeXWerk Web UI Chat 对齐。

支持：实时消息流、@提及补全（在线成员 + @agent + @all）、提及高亮、
链接当前文件与行号、文件行号/评论引用按钮跳转、内文 ``path:line`` 链接点击、
未读计数与切到 Chat 时自动已读（与 NeoSetzer toast 通知联动）。
"""

import os
import re

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.history_timeline import chat_mention_names, mention_suggestions
from setzer.helpers import a11y
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    ProjectFilterMixin, call_with_supported_kwargs, call_with_pid_kw, chat_for_project,
    clear_box, confirm_recall_chat, extract_mentions, make_icon_button, make_square_icon_toggle,
    mark_chat_read_for, message_project_id, project_label, project_id_for_filename,
    session_usable, shared_project_pairs, show_toast, ProjectItemDict)


LINK_RE = re.compile(r'([\w./-]+\.(?:tex|sty|cls|bib|typ|md|txt|json|py)):([1-9]\d*)|(comment:)([\w-]+)')
AGENT_MENTION_RE = re.compile(r'@agent(?![\w])', re.IGNORECASE)


class CollabChatView(ProjectFilterMixin, Gtk.Box):

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._pf_state()
        self.workspace = workspace
        self.session = None
        self._listened_session = None
        self._active = False
        self._chat_rows = ProjectItemDict()
        self._chat_row_order = []
        self._chat_empty_hint = None
        self._mention_start = None
        self._choices = []
        self._syncing_picker = False
        self._reply_target = None
        self._last_read_tail = None
        self._hint_project_id = None
        self._launching_agent = False

        # 顶部不再单独放一行提示工具条，保持最小高度与最小宽度；提及与引用按钮统一放在输入行。
        # 共享项目过滤行（多共享项目时可见；默认跟随当前活动文档所属项目，可选 All projects）。
        # 放在子页 stack 外侧，保持 chat_page 内仅 [compose, chat_scroller] 的 §5.8 结构不变。
        self._project_filter_row = self._build_project_filter_row(show_label=False)
        self._project_filter_row.set_margin_top(0)
        self._project_filter_row.set_margin_bottom(UIZoomManager.scale_px(6))
        self.append(self._project_filter_row)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vexpand(True)
        self.append(self.stack)

        # 活跃聊天页：输入区固定在消息列表上方，消息按最新在最上排列（ui-guidelines §5.8）。
        # 输入区与消息列表的间距只由 chat_page 的 sm(6px) 档统一承担，compose 不再叠底距（§2.2）。
        chat_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))

        compose = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        for setter in (compose.set_margin_start, compose.set_margin_end):
            setter(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        compose.set_margin_top(0)  # 顶距归零：与子视图切换器行的间距由工具栏 6px 底距承担（§5.5）

        # 回复某条消息时的引用预览条（对应服务端 replyTo 字段）。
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

        input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        # Link current file and line 与提及成员：34×34 方形图标控件放在输入行左端
        self.attach_btn = make_square_icon_toggle('insert-link-symbolic', _('Link current file and line'))
        input_row.append(self.attach_btn)
        # 图标用应用自有名 own-mention-symbolic：同名 system-users-symbolic
        # 会被系统 Adwaita 主题优先命中，本地文件不生效。
        mention_btn = make_icon_button('own-mention-symbolic', _('Mention someone'))
        mention_btn.connect('clicked', self._on_mention_button)
        input_row.append(mention_btn)
        # 原生 Gtk.Entry：沿用 Adwaita 标准输入框外观、聚焦环与交互（ui-guidelines §4.1），
        # 与 Git Remote URL 等标准输入框一致；回车触发 activate 直接发送。
        self.chat_entry = Gtk.Entry()
        self.chat_entry.set_hexpand(True)
        self.chat_entry.set_placeholder_text(_('Message… (@name to mention, Enter to send)'))
        a11y.label_widget(self.chat_entry, _('Message… (@name to mention, Enter to send)'))
        self.chat_entry.set_tooltip_text(_('Message… (@name to mention, Enter to send)'))
        self.chat_entry.connect('changed', self._on_input_changed)
        self.chat_entry.connect('activate', self._on_chat_activate)
        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self._on_chat_key_pressed)
        self.chat_entry.add_controller(key_controller)
        input_row.append(self.chat_entry)
        # 发送是本页唯一的主操作：带强调底色（suggested-action），与左侧
        # 两个 flat 的辅助图标按钮区分开。
        chat_send = make_icon_button('paper-plane-symbolic', _('Send'), suggested=True)
        chat_send.connect('clicked', self._on_chat_send_clicked)
        input_row.append(chat_send)
        compose.append(input_row)

        # @agent 上下文包投递状态 / 未绑定 Agent 时的启动引导（纯本地展示，不进共享聊天）。
        self.agent_hint_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.agent_hint_label = Gtk.Label(xalign=0)
        self.agent_hint_label.set_wrap(True)
        self.agent_hint_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.agent_hint_label.add_css_class('caption')
        self.agent_hint_label.set_hexpand(True)
        self.agent_hint_box.append(self.agent_hint_label)
        self.agent_launch_btn = Gtk.Button(label=_('Launch Agent…'))
        self.agent_launch_btn.add_css_class('flat')
        self.agent_launch_btn.add_css_class('caption')
        self.agent_launch_btn.set_valign(Gtk.Align.CENTER)
        self.agent_launch_btn.connect('clicked', self._on_launch_agent_clicked)
        self.agent_hint_box.append(self.agent_launch_btn)
        self.agent_hint_box.set_visible(False)
        footer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        footer_box.append(self.reply_bar)
        footer_box.append(self.agent_hint_box)
        for setter in (footer_box.set_margin_start, footer_box.set_margin_end):
            setter(UIZoomManager.scale_px(10))
        footer_box.set_margin_top(UIZoomManager.scale_px(4))
        footer_box.set_margin_bottom(UIZoomManager.scale_px(6))
        self.append(footer_box)
        # @ 补全列表（内嵌在输入行下方：输入区已在页面顶部，补全弹层从输入框下沿展开，
        # 输入框位置不随补全出现而跳动；内嵌排布同时避免 Popover 抓焦点问题）。
        # 外观沿用编辑器代码补全弹层（.autocomplete-widget）：浮层底色 + 14px 圆角
        # + 6px 内边距 + 软阴影，选中行是卡片内缩的 8px 圆角强调块，而不是
        # boxed-list 那种贴边整行铺色的卡片。
        self.suggest_box = Gtk.ListBox()
        self.suggest_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.suggest_box.add_css_class('autocomplete-widget')
        self.suggest_box.connect('row-activated', self._on_suggest_activated)
        self.suggest_box.set_visible(False)
        self.suggest_box.set_margin_start(UIZoomManager.scale_px(10))
        self.suggest_box.set_margin_end(UIZoomManager.scale_px(10))
        compose.append(self.suggest_box)

        chat_page.append(compose)

        self.chat_scroller = Gtk.ScrolledWindow()
        self.chat_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_scroller.set_vexpand(True)
        self.chat_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        for setter in (self.chat_list_box.set_margin_start, self.chat_list_box.set_margin_end):
            setter(UIZoomManager.scale_px(10))
        self.chat_list_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.chat_scroller.set_child(self.chat_list_box)
        chat_page.append(self.chat_scroller)
        self.stack.add_named(chat_page, 'active')

        inactive_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.inactive_status = Adw.StatusPage()
        self.inactive_status.add_css_class('compact')
        self.inactive_status.add_css_class('sidebar-empty-state')
        self.inactive_status.set_icon_name('chat-message-new-symbolic')
        self.inactive_status.set_title(_('Chat'))
        self.inactive_status.set_description(_('Start live collaboration to chat with collaborators or talk to @agent.'))
        self.inactive_status.set_vexpand(True)
        open_btn = Gtk.Button(label=_('Live Collaboration…'))
        open_btn.add_css_class('suggested-action')
        open_btn.set_halign(Gtk.Align.CENTER)
        open_btn.connect('clicked', lambda *_a: self._open_overview())
        self.inactive_status.set_child(open_btn)
        inactive_page.append(self.inactive_status)
        self.stack.add_named(inactive_page, 'inactive')
        self.stack.set_visible_child_name('inactive')

    def _open_overview(self):
        opener = getattr(self.workspace, 'open_collab_share_dialog', None)
        if callable(opener):
            opener()

    # ------------------------------------------------------------------ 生命周期

    def _current_session(self):
        session = getattr(self.workspace, '_collab_session', None)
        return session if session is not None else self.session

    def set_session(self, session):
        previous = getattr(self, 'session', None)
        if previous is not session:
            self._selected_pid = None
            if previous is not None:
                try:
                    previous.disconnect_listener(self._on_session_changed)
                except Exception:
                    pass
            # 让 refresh() 为新 session 重新连接 listener（若提供 connect_listener）。
            self._listened_session = None
            self._clear_chat_rows()
            self._set_reply_target(None)
        self.session = session
        self._pf_last_eff_pid = None
        self.refresh()

    def set_active(self, active):
        self._active = bool(active)
        self.refresh()

    def current_tab(self):
        return 'chat'

    def show_tab(self, tab):
        if tab == 'chat':
            self.refresh()

    def focus_input(self):
        self.chat_entry.grab_focus()

    def refresh(self):
        # 与 Comments 面板同理：set_session() 先赋值 self.session 再调用 refresh()，
        # 用 self.session 判断是否迁移监听会漏掉晚于面板创建的会话，聊天消息无法实时刷新。
        session = self._current_session()
        if session is not self._listened_session:
            if self._listened_session is not None:
                try:
                    self._listened_session.disconnect_listener(self._on_session_changed)
                except Exception:
                    pass
            self._listened_session = session if callable(getattr(session, 'connect_listener', None)) else None
            if self._listened_session is not None:
                try:
                    self._listened_session.connect_listener(self._on_session_changed)
                except Exception:
                    self._listened_session = None
        self.session = session
        active = session_usable(session)
        target = 'active' if active else 'inactive'
        if self.stack.get_visible_child_name() != target:
            self.stack.set_visible_child_name(target)
        eff_pid, _changed = self._sync_project_dropdown()
        if not active:
            self._set_reply_target(None)
            self._sync_agent_hint(None, eff_pid)
            return
        self._render_chat(session, eff_pid)
        self._sync_agent_hint(session, eff_pid)
        if self._active and self.get_visible():
            self._mark_viewed_chat_read(session, eff_pid)

    def _on_session_changed(self, session):
        GLib.idle_add(self._refresh_idle)

    def _refresh_idle(self):
        self.refresh()
        return False

    # ------------------------------------------------------------------ 消息渲染

    def _render_chat(self, session, eff_pid=None):
        # session.chat_messages 按旧→新追加，_chat_row_order 同步保存这个顺序（便于前缀复用）；
        # 界面展示则反向，最新消息挂在列表最上方（ui-guidelines §5.8）。
        if eff_pid is None:
            eff_pid = self.effective_project_id()
        raw = chat_for_project(session, eff_pid)
        if eff_pid == 'all' and len(shared_project_pairs(session)) > 1:
            raw = sorted(raw, key=lambda m: m.get('ts') or 0)
        messages = list(raw[-400:])
        primary_pid = getattr(session, 'project_id', None)
        def row_key(m):
            mpid = m.get('_project_id') or m.get('projectId') or (eff_pid if eff_pid not in (None, 'all') else primary_pid)
            if eff_pid not in (None, 'all'):
                mpid = eff_pid
            return (mpid, m.get('id'))
        new_ids = [row_key(m) for m in messages]
        prev_ids = list(self._chat_row_order)
        common_prefix = 0
        for a, b in zip(prev_ids, new_ids):
            if a != b:
                break
            common_prefix += 1

        vadj = self.chat_scroller.get_vadjustment()
        near_top = True
        if vadj is not None:
            near_top = vadj.get_value() <= 80

        rebuild = common_prefix < len(prev_ids)
        if rebuild:
            clear_box(self.chat_list_box)
            self._chat_empty_hint = None
            keep_keys = set(new_ids)
            self._chat_rows = ProjectItemDict(
                {k: row for k, row in self._chat_rows.items() if k in keep_keys})
            self._chat_row_order = []

        if messages and self._chat_empty_hint is not None:
            if self._chat_empty_hint.get_parent() is self.chat_list_box:
                self.chat_list_box.remove(self._chat_empty_hint)
            self._chat_empty_hint = None

        my_name = (getattr(session, 'user_name', None) or '').strip().lower()
        added = False
        for m in messages[0 if rebuild else common_prefix:]:
            mid = row_key(m)
            if mid in self._chat_rows and mid in self._chat_row_order:
                continue
            row = self._chat_rows.get(mid) or self._make_chat_row(m, my_name)
            self._chat_rows[mid] = row
            self.chat_list_box.prepend(row)
            self._chat_row_order.append(mid)
            added = True

        if not messages and self.chat_list_box.get_first_child() is None:
            if self._chat_empty_hint is None:
                hint = Gtk.Label(xalign=0)
                hint.set_wrap(True)
                hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                hint.set_max_width_chars(36)
                hint.add_css_class('dimmed')
                if eff_pid == 'all':
                    hint.set_label(_('No messages yet. Write to everyone across all shared projects, or mention @agent.'))
                else:
                    hint.set_label(_('No messages yet. Write to everyone working on this project, or mention @agent to talk to your AI agent.'))
                self._chat_empty_hint = hint
            if self._chat_empty_hint.get_parent() is not self.chat_list_box:
                self.chat_list_box.append(self._chat_empty_hint)
        if added and near_top:
            GLib.idle_add(self._scroll_to_top)

    def _scroll_to_top(self):
        vadj = self.chat_scroller.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0.0)
        return False

    def _make_chat_row(self, m, my_name):
        import time
        session = self._current_session()
        msg_pid = message_project_id(session, m)
        msg_pid = str(msg_pid) if msg_pid else None
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        row.add_css_class('card')
        row.set_focusable(True)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        for setter in (inner.set_margin_start, inner.set_margin_end,
                       inner.set_margin_top, inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(10))
        row.append(inner)

        author = m.get('author') or '?'
        is_mine = bool(my_name and author.strip().lower() == my_name)
        meta_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        meta = Gtk.Label(xalign=0)
        stamp = time.strftime('%H:%M', time.localtime((m.get('ts') or 0) / 1000.0)) if m.get('ts') else ''
        meta.set_label('{author}{agent_tag} · {time}'.format(
            author=author, agent_tag=' (agent)' if m.get('agent') else '', time=stamp))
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
        reply_btn.connect('clicked', lambda *_a, msg=m: self.start_reply(msg))
        meta_box.append(reply_btn)
        if is_mine:
            # 只在自己的消息上给撤回入口；服务端按登录身份二次校验归属。
            recall_btn = make_icon_button('chat-bubble-x-symbolic', _('Recall this message for everyone'))
            recall_btn.connect('clicked', lambda *_a, msg=m: self._recall_chat(msg))
            meta_box.append(recall_btn)
        inner.append(meta_box)

        reply_to_id = m.get('replyTo')
        if reply_to_id:
            target = self._find_chat_message(session, reply_to_id)
            if target is not None:
                t_author = target.get('author') or '?'
                t_preview = ' '.join((target.get('text') or '').split())[:80]
                quote_text = f'↪ {t_author}: {t_preview}'
            else:
                quote_text = _('↪ Original message (not loaded)')
            quote_btn = Gtk.Button()
            quote_btn.set_halign(Gtk.Align.START)
            quote_btn.add_css_class('flat')
            quote_btn.add_css_class('caption')
            qlabel = Gtk.Label(label=quote_text, xalign=0)
            qlabel.set_ellipsize(Pango.EllipsizeMode.END)
            qlabel.set_max_width_chars(34)
            qlabel.add_css_class('dimmed')
            quote_btn.set_child(qlabel)
            quote_btn.set_tooltip_text(_('Jump to the replied message'))
            quote_btn.connect(
                'clicked', lambda *_a, rid=reply_to_id, rpid=msg_pid: self._focus_chat_message(rid, rpid))
            inner.append(quote_btn)

        text = m.get('text') or ''
        mentioned_me = bool(my_name and (f'@{my_name}' in text.lower() or '@all' in text.lower()))
        body = Gtk.Label(label=text, xalign=0)
        body.set_wrap(True)
        body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        body.set_max_width_chars(36)
        body.set_selectable(True)
        if mentioned_me:
            body.add_css_class('accent')
        inner.append(body)

        # 引用与内文 path:line / comment:id 链接
        refs = []
        if isinstance(m.get('ref'), dict) and (m['ref'].get('commentId') or m['ref'].get('file')):
            refs.append(m['ref'])
        for match in LINK_RE.finditer(text):
            if match.group(1):
                refs.append({'file': match.group(1), 'line': int(match.group(2))})
            else:
                refs.append({'commentId': match.group(4)})
        for ref in refs[:6]:
            ref_btn = Gtk.Button()
            ref_btn.set_halign(Gtk.Align.START)
            ref_btn.add_css_class('caption')
            ref_label = Gtk.Label(xalign=0)
            ref_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            ref_label.set_max_width_chars(24)
            ref_btn.set_child(ref_label)
            if ref.get('commentId'):
                cid = str(ref['commentId'])
                ref_label.set_label('comment ' + cid)
                ref_btn.set_tooltip_text(_('Open the comment thread'))
                ref_btn.connect(
                    'clicked', lambda *_a, c=cid, p=msg_pid: self._open_comment(c, pid=p))
            else:
                fname = str(ref.get('file'))
                lno = int(ref.get('line') or 1)
                ref_label.set_label('{file}:{line}'.format(file=fname, line=lno))
                ref_btn.set_tooltip_text(_('Go to this line'))
                ref_btn.connect(
                    'clicked', lambda *_a, f=fname, ln=lno, p=msg_pid: self._open_file(f, ln, pid=p))
            inner.append(ref_btn)
        return row

    def _open_comment(self, cid, pid=None):
        opener = getattr(self.workspace, 'open_collab_sidebar', None)
        collab_page = opener('comments') if callable(opener) else None
        sidebar = getattr(self.workspace, 'sidebar', None)
        if collab_page is None and sidebar is not None:
            collab_page = getattr(sidebar, 'collab_page', None)
        if collab_page is None:
            collab_page = getattr(self.workspace, 'collab_page', None)
        if collab_page is not None:
            comments_view = getattr(collab_page, 'views', {}).get('comments')
            if comments_view is not None and hasattr(comments_view, 'focus_comment'):
                call_with_supported_kwargs(comments_view.focus_comment, cid, project_id=pid)

    def _open_file(self, rel_path, line, pid=None):
        opener = getattr(self.workspace, 'open_collab_sidebar', None)
        collab_page = opener('comments') if callable(opener) else None
        sidebar = getattr(self.workspace, 'sidebar', None)
        if collab_page is None and sidebar is not None:
            collab_page = getattr(sidebar, 'collab_page', None)
        if collab_page is None:
            collab_page = getattr(self.workspace, 'collab_page', None)
        comments_view = (getattr(collab_page, 'views', {}) or {}).get('comments') if collab_page is not None else None
        if comments_view is not None:
            call_with_supported_kwargs(
                comments_view.open_project_location, rel_path, line_1=line, project_id=pid)
        else:
            session = self._current_session()
            if session is not None:
                root = self._project_root_for(pid) if pid else getattr(session, 'root_dir', None)
                if not root:
                    return
                abs_path = os.path.join(root, rel_path)
                doc = self.workspace.open_document_by_filename(abs_path)
                if doc is not None and hasattr(doc, 'reveal_line'):
                    doc.reveal_line(max(0, line - 1), 0, mode='center', grab_focus=True)

    # ------------------------------------------------------------------ 提及补全与发送

    def _entry_text_and_caret(self):
        text = self.chat_entry.get_text()
        caret = self.chat_entry.get_position()
        # GtkEditable 的 position 为 -1 时表示末尾，越界时钳制到文本长度。
        if caret < 0 or caret > len(text):
            caret = len(text)
        return text, caret

    def _set_entry_text_and_cursor(self, text, cursor_offset):
        """替换输入框文本并把光标放到 cursor_offset，返回钳制后的光标位置。

        Gtk.Entry 覆写的 grab_focus vfunc 会全选内容（gtkentry.c 里即
        gtk_editable_select_region(0, -1)），补全后若用 grab_focus() 聚焦，
        选区会把整段文本选中，接着输入就整段替换。调用方应改用
        grab_focus_without_selecting() 再用这里返回的位置收拢光标。
        """
        self.chat_entry.set_text(text)
        pos = max(0, min(cursor_offset, len(text)))
        self.chat_entry.set_position(pos)
        return pos

    def _on_input_changed(self, *_a):
        self._update_suggestions()
        self._sync_agent_hint()

    def _update_suggestions(self):
        session = self._current_session()
        if session is None:
            self.suggest_box.set_visible(False)
            return
        text, caret = self._entry_text_and_caret()
        result = mention_suggestions(text, caret, self._mention_names(session))
        for child in list(self.suggest_box):
            self.suggest_box.remove(child)
        if result is None:
            self._choices = []
            self.suggest_box.set_visible(False)
            return
        start, query, matches = result
        self._mention_start = start
        self._choices = matches
        for name in matches:
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label='@' + name, xalign=0)
            # 行内密度对齐自动补全行：内容上下 2px、左右 6px（卡片 padding 由 CSS 提供）。
            label.set_margin_top(UIZoomManager.scale_px(2))
            label.set_margin_bottom(UIZoomManager.scale_px(2))
            label.set_margin_start(UIZoomManager.scale_px(6))
            label.set_margin_end(UIZoomManager.scale_px(6))
            row.set_child(label)
            self.suggest_box.append(row)
        self.suggest_box.select_row(self.suggest_box.get_row_at_index(0))
        self.suggest_box.set_visible(True)

    def _accept_suggestion(self):
        if not self._choices or not self.suggest_box.get_visible():
            return False
        selected = self.suggest_box.get_selected_row()
        index = selected.get_index() if selected is not None else 0
        index = max(0, min(index, len(self._choices) - 1))
        name = self._choices[index]
        text, caret = self._entry_text_and_caret()
        start = self._mention_start if self._mention_start is not None else max(0, caret - 1)
        replacement = '@' + name + ' '
        new_text = text[:start] + replacement + text[caret:]
        pos = self._set_entry_text_and_cursor(new_text, start + len(replacement))
        self.suggest_box.set_visible(False)
        self.chat_entry.grab_focus_without_selecting()
        self.chat_entry.select_region(pos, pos)
        return True

    def _on_suggest_activated(self, *_a):
        self._accept_suggestion()

    def _on_mention_button(self, *_a):
        text, caret = self._entry_text_and_caret()
        prefix = '' if (caret == 0 or text[caret - 1].isspace()) else ' '
        insert = prefix + '@'
        new_text = text[:caret] + insert + text[caret:]
        pos = self._set_entry_text_and_cursor(new_text, caret + len(insert))
        self._update_suggestions()
        self.chat_entry.grab_focus_without_selecting()
        self.chat_entry.select_region(pos, pos)

    def _on_chat_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape and self.suggest_box.get_visible():
            self.suggest_box.set_visible(False)
            return True
        if self.suggest_box.get_visible():
            if keyval == Gdk.KEY_Down:
                sel = self.suggest_box.get_selected_row()
                nxt = self.suggest_box.get_row_at_index(min(len(self._choices) - 1, (sel.get_index() if sel else 0) + 1))
                if nxt is not None:
                    self.suggest_box.select_row(nxt)
                return True
            if keyval == Gdk.KEY_Up:
                sel = self.suggest_box.get_selected_row()
                nxt = self.suggest_box.get_row_at_index(max(0, (sel.get_index() if sel else 1) - 1))
                if nxt is not None:
                    self.suggest_box.select_row(nxt)
                return True
            if keyval in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab):
                return self._accept_suggestion()
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not (state & Gdk.ModifierType.CONTROL_MASK):
                # 仅当光标仍紧贴正在输入的 @query 时拦截回车做补全
                _text, caret = self._entry_text_and_caret()
                if self._mention_start is not None and caret > self._mention_start + 1:
                    if self._accept_suggestion():
                        return True
        # 普通回车交给 Gtk.Entry 的 activate 信号发送（原生行为一致）。
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and (state & Gdk.ModifierType.CONTROL_MASK):
            self._send_chat()
            return True
        return False

    def _on_chat_activate(self, *_a):
        # 若补全列表正展开且光标仍在 @query 上，回车先补全提及；否则直接发送。
        if self.suggest_box.get_visible() and self._choices:
            _text, caret = self._entry_text_and_caret()
            if self._mention_start is not None and caret > self._mention_start + 1:
                if self._accept_suggestion():
                    return
        self._send_chat()

    def _on_chat_send_clicked(self, *_a):
        self._send_chat()

    def _recall_chat(self, message, project_id=None):
        """撤回自己的聊天消息：先确认，再对所有人生效。"""
        session = self._current_session()
        if not session_usable(session) or not hasattr(session, 'recall_chat_message'):
            return
        mid = message.get('id') if isinstance(message, dict) else message
        if not mid:
            return
        text = (message.get('text') or '') if isinstance(message, dict) else ''
        pid = project_id
        if pid is None and isinstance(message, dict):
            pid = message.get('_project_id') or message.get('projectId')
        confirm_recall_chat(
            self, text,
            lambda: call_with_pid_kw(session.recall_chat_message, mid, pid=pid))

    def _send_chat(self):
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
            anchor = call_with_supported_kwargs(
                getattr(session, 'get_active_selection_anchor', None), pid=target_pid) \
                if callable(getattr(session, 'get_active_selection_anchor', None)) else None
            if anchor is not None:
                rel, _a, _b, line_1 = anchor[:4]
                doc = anchor[5] if len(anchor) > 5 else None
                anchor_pid = anchor[6] if len(anchor) > 6 else None
                if not anchor_pid and doc is not None and hasattr(doc, 'get_filename'):
                    anchor_pid = project_id_for_filename(session, doc.get_filename())
                # 附加引用仅在选区文件属于当前聊天项目时附带（当前未选具体项目时用 anchor_pid）
                if target_pid is None or not anchor_pid or anchor_pid == target_pid:
                    ref = {'file': rel, 'line': line_1}
                    if target_pid is None and anchor_pid:
                        target_pid = anchor_pid
        candidates = self._mention_names(session)
        mentions = extract_mentions(text, candidates) or None
        reply_to = (self._reply_target.get('id')
                    if isinstance(self._reply_target, dict) else None)
        send_kw = {}
        import inspect
        try:
            params = inspect.signature(session.send_chat_message).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except Exception:
            params, has_varkw = {}, True
        if reply_to is not None and ('reply_to' in params or has_varkw):
            send_kw['reply_to'] = reply_to
        send_ok = call_with_pid_kw(
            session.send_chat_message, text, ref=ref, mentions=mentions, pid=target_pid, **send_kw)
        if send_ok:
            self.chat_entry.set_text('')
            self._set_reply_target(None)
            mark_chat_read_for(session, target_pid)
            GLib.idle_add(self._scroll_to_top)
            GLib.timeout_add(1200, self._delayed_agent_hint_refresh)

    def _clear_chat_rows(self):
        self._chat_rows = ProjectItemDict()
        self._chat_row_order = []
        self._chat_empty_hint = None
        clear_box(self.chat_list_box)

    def _on_project_filter_changed(self, eff_pid):
        self._clear_chat_rows()
        self._set_reply_target(None)
        self.refresh()
        if self._active and self.get_visible():
            session = self._current_session()
            if session_usable(session):
                self._mark_viewed_chat_read(session, eff_pid)

    def _mark_viewed_chat_read(self, session, eff_pid):
        if eff_pid == 'all':
            for pid, _path in shared_project_pairs(session):
                self._mark_pid_read_if_unread(session, pid)
        else:
            self._mark_pid_read_if_unread(session, eff_pid)

    def _mark_pid_read_if_unread(self, session, pid):
        # 仅在有未读时标记已读：mark_chat_read 会触发 listener -> refresh，
        # 无条件标记会形成 idle 自循环。
        unread = getattr(session, 'unread_chat_count', 0) or 0
        chat = chat_for_project(session, pid)
        markers = getattr(session, '_project_read_markers', None)
        if isinstance(markers, dict) and len(getattr(session, '_project_chat', {}) or {}) > 1:
            last = chat[-1] if chat else None
            marker = (last.get('id'), last.get('ts', 0)) if last else None
            if markers.get(pid) == marker:
                return
        elif unread <= 0 and chat:
            if self._last_read_tail == chat[-1].get('id'):
                return
        if chat:
            self._last_read_tail = chat[-1].get('id')
        mark_chat_read_for(session, pid)

    def set_reply_target(self, message):
        self._set_reply_target(message)
        self.chat_entry.grab_focus()

    def start_reply(self, message):
        """开始回复某条聊天消息（发送时带上服务端 replyTo 字段）。"""
        self.set_reply_target(message)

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

    def _find_chat_message(self, session, mid):
        if not mid or session is None:
            return None
        candidates = chat_for_project(session, 'all')
        for m in candidates:
            if isinstance(m, dict) and m.get('id') == mid:
                return m
        return None

    def _focus_chat_message(self, mid, pid=None):
        if not mid:
            return
        row = self._chat_rows.get((pid, mid)) or self._chat_rows.get(mid)
        if row is None:
            session = self._current_session()
            target = self._find_chat_message(session, mid)
            target_pid = (message_project_id(session, target) if target is not None else pid) or pid
            if target_pid and len(shared_project_pairs(session)) > 1 \
                    and self.effective_project_id() != str(target_pid):
                self.select_project_filter(str(target_pid))
                row = self._chat_rows.get((str(target_pid), mid)) or self._chat_rows.get(mid)
        if row is not None:
            if row.get_parent() is not self.chat_list_box:
                self._clear_chat_rows()
                self.refresh()
            row.grab_focus()

    def focus_chat_message(self, message_id, project_id=None):
        if project_id and project_id != 'all' and len(shared_project_pairs(self._current_session())) > 1:
            if self.effective_project_id() != project_id:
                self.select_project_filter(str(project_id))
        self._focus_chat_message(message_id, project_id)

    def _mention_names(self, session):
        eff_pid = self.effective_project_id()
        getter = getattr(session, 'get_presence_for_project', None)
        if eff_pid and eff_pid != 'all' and callable(getter):
            try:
                peers = getter(eff_pid)
            except Exception:
                peers = None
            if peers is not None:
                my_name = (getattr(session, 'user_name', None) or '').strip()
                names = []
                for peer in peers or []:
                    name = str((peer or {}).get('name') or '').strip()
                    if (name and name != my_name and not name.endswith(' · agent')
                            and name not in names):
                        names.append(name)
                for extra in ('agent', 'all'):
                    if extra not in names:
                        names.append(extra)
                return names
        return chat_mention_names(session)

    def _sync_agent_hint(self, session=None, eff_pid=None):
        if session is None:
            session = self._current_session()
        if eff_pid is None and session is not None:
            try:
                eff_pid = self.effective_project_id()
            except Exception:
                eff_pid = getattr(session, 'project_id', None)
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
            targets = getattr(session, '_agent_chat_targets', None)
            if isinstance(targets, dict):
                bound = eff_pid in targets
            elif targets is None:
                # 测试 mock / 旧 session 无 targets 字段时，仅看文本提示与目标查询结果。
                bound = False
        text = self.chat_entry.get_text()
        if not bound and AGENT_MENTION_RE.search(text or ''):
            self.agent_hint_label.set_label(_(
                'No Agent is listening in this project yet. Launch one so @agent can read context and reply.'))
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
                    show_toast(self, message)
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
            show_toast(self, str(error))
