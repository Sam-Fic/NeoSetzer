#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏 Chat 子面板：与 TeXWerk Web UI Chat 对齐。

支持：实时消息流、@提及补全（在线成员 + @agent + @all）、提及高亮、
链接当前文件与行号、文件行号/评论引用按钮跳转、内文 ``path:line`` 链接点击、
未读计数与切到 Chat 时自动已读（与 NeoSetzer toast 通知联动）。
"""

import re

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.history_timeline import chat_mention_names, mention_suggestions
from setzer.helpers import a11y
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    make_icon_button, make_square_icon_toggle, session_usable)


LINK_RE = re.compile(r'([\w./-]+\.(?:tex|sty|cls|bib|typ|md|txt|json|py)):([1-9]\d*)|(comment:)([\w-]+)')


class CollabChatView(Gtk.Box):

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.workspace = workspace
        self.session = None
        self._listened_session = None
        self._active = False
        self._chat_rows = {}
        self._chat_row_order = []
        self._chat_empty_hint = None
        self._mention_start = None
        self._choices = []
        self._syncing_picker = False

        # 顶部不再单独放一行提示工具条，保持最小高度与最小宽度；提及与引用按钮统一放在输入行。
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
        self.session = session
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
            self._listened_session = session
            if session is not None:
                session.connect_listener(self._on_session_changed)
        self.session = session
        active = session_usable(session)
        target = 'active' if active else 'inactive'
        if self.stack.get_visible_child_name() != target:
            self.stack.set_visible_child_name(target)
        if not active:
            return
        self._render_chat(session)
        if self._active and self.get_visible():
            if hasattr(session, 'mark_chat_read'):
                session.mark_chat_read()

    def _on_session_changed(self, session):
        GLib.idle_add(self._refresh_idle)

    def _refresh_idle(self):
        self.refresh()
        return False

    # ------------------------------------------------------------------ 消息渲染

    def _render_chat(self, session):
        # session.chat_messages 按旧→新追加，_chat_row_order 同步保存这个顺序（便于前缀复用）；
        # 界面展示则反向，最新消息挂在列表最上方（ui-guidelines §5.8）。
        messages = list(session.chat_messages[-400:])
        new_ids = [m.get('id') for m in messages]
        prev_ids = list(self._chat_row_order)
        common_prefix = 0
        for a, b in zip(prev_ids, new_ids):
            if a != b:
                break
            common_prefix += 1

        # 用户停在顶部（正看着最新消息）时，新消息到达自动跟回顶部。
        vadj = self.chat_scroller.get_vadjustment()
        near_top = True
        if vadj is not None:
            near_top = vadj.get_value() <= 80

        rebuild = common_prefix < len(prev_ids)
        if rebuild:
            for child in list(self.chat_list_box):
                self.chat_list_box.remove(child)
            self._chat_rows = {mid: row for mid, row in self._chat_rows.items() if mid in new_ids}
            self._chat_row_order = []

        # 有消息后撤掉空态提示；原先提示会一直留在首条消息下方。
        if messages and self._chat_empty_hint is not None:
            if self._chat_empty_hint.get_parent() is self.chat_list_box:
                self.chat_list_box.remove(self._chat_empty_hint)
            self._chat_empty_hint = None

        my_name = (session.user_name or '').strip().lower()
        added = False
        for m in messages[0 if rebuild else common_prefix:]:
            mid = m.get('id')
            if mid in self._chat_rows and mid in self._chat_row_order:
                continue
            row = self._chat_rows.get(mid) or self._make_chat_row(m, my_name)
            self._chat_rows[mid] = row
            # 逐条置顶：messages 旧→新，后挂的更新，最终顺序为新→旧。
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
                hint.set_label(_('No messages yet. Write to everyone working on this project, or mention @agent to talk to your AI agent.'))
                self._chat_empty_hint = hint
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
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        row.add_css_class('card')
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
        if is_mine:
            # 只在自己的消息上给撤回入口；服务端按登录身份二次校验归属。
            recall_btn = Gtk.Button(label=_('Recall'))
            recall_btn.add_css_class('flat')
            recall_btn.add_css_class('caption')
            recall_btn.set_valign(Gtk.Align.CENTER)
            recall_btn.set_tooltip_text(_('Recall this message for everyone'))
            a11y.label_widget(recall_btn, _('Recall this message for everyone'))
            recall_btn.connect('clicked', lambda *_a, mid=m.get('id'): self._recall_chat(mid))
            meta_box.append(recall_btn)
        inner.append(meta_box)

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
                ref_btn.connect('clicked', lambda *_a, c=cid: self._open_comment(c))
            else:
                fname = str(ref.get('file'))
                lno = int(ref.get('line') or 1)
                ref_label.set_label('{file}:{line}'.format(file=fname, line=lno))
                ref_btn.set_tooltip_text(_('Go to this line'))
                ref_btn.connect('clicked', lambda *_a, f=fname, ln=lno: self._open_file(f, ln))
            inner.append(ref_btn)
        return row

    def _open_comment(self, cid):
        opener = getattr(self.workspace, 'open_collab_sidebar', None)
        if callable(opener):
            opener('comments')
        sidebar = getattr(self.workspace, 'sidebar', None)
        collab_page = getattr(sidebar, 'collab_page', None) if sidebar is not None else None
        if collab_page is not None:
            comments_view = getattr(collab_page, 'views', {}).get('comments')
            if comments_view is not None and hasattr(comments_view, 'focus_comment'):
                comments_view.focus_comment(cid)

    def _open_file(self, rel_path, line):
        comments_view = None
        sidebar = getattr(self.workspace, 'sidebar', None)
        collab_page = getattr(sidebar, 'collab_page', None) if sidebar is not None else None
        if collab_page is not None:
            comments_view = getattr(collab_page, 'views', {}).get('comments')
        if comments_view is not None:
            comments_view.open_project_location(rel_path, line_1=line)
        else:
            session = self._current_session()
            if session is not None:
                import os
                abs_path = os.path.join(session.root_dir, rel_path)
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

    def _update_suggestions(self):
        session = self._current_session()
        if session is None:
            self.suggest_box.set_visible(False)
            return
        text, caret = self._entry_text_and_caret()
        result = mention_suggestions(text, caret, chat_mention_names(session))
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

    def _recall_chat(self, message_id):
        session = self._current_session()
        if session is not None and hasattr(session, 'recall_chat_message'):
            session.recall_chat_message(message_id)

    def _send_chat(self):
        session = self._current_session()
        if not session_usable(session):
            return
        text = self.chat_entry.get_text().strip()
        if not text:
            return
        ref = None
        if self.attach_btn.get_active():
            anchor = session.get_active_selection_anchor()
            if anchor is not None:
                rel, _a, _b, line_1, _q, _d = anchor
                ref = {'file': rel, 'line': line_1}
        candidates = chat_mention_names(session)
        mentions = [name for name in candidates if ('@' + name).lower() in text.lower()]
        if session.send_chat_message(text, ref=ref, mentions=mentions):
            self.chat_entry.set_text('')
            if hasattr(session, 'mark_chat_read'):
                session.mark_chat_read()
            GLib.idle_add(self._scroll_to_top)
